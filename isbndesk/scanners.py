"""USB scanners: Windows through WIA, Linux through SANE.

Under WSL both are tried. WSL cannot see USB devices itself, but it can start
Windows PowerShell, which reaches any scanner whose Windows driver is installed.
"""
import base64
import json
import os
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor

RESOLUTIONS = (150, 200, 300, 600)
LIST_SECONDS = 40
SCAN_SECONDS = 240
_busy = threading.Lock()


class ScanError(Exception):
    """A message that can be shown to the user."""


# --- Windows (WIA) -----------------------------------------------------------

PS_COMMON = """
$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
function Out-Result($r) { [Console]::Out.Write((ConvertTo-Json -Compress -Depth 4 $r)) }
function To-Jpeg($image) {
  $p = New-Object -ComObject WIA.ImageProcess
  $p.Filters.Add($p.FilterInfos.Item('Convert').FilterID)
  $p.Filters.Item(1).Properties.Item('FormatID').Value = '{B96B3CAE-0728-11D3-9D7B-0000F81EF32E}'
  $p.Filters.Item(1).Properties.Item('Quality').Value = 95
  return $p.Apply($image)
}
"""

PS_LIST = PS_COMMON + """
try {
  $found = @()
  foreach ($d in (New-Object -ComObject WIA.DeviceManager).DeviceInfos) {
    if ($d.Type -eq 1) { $found += @{ id = $d.DeviceID; name = [string]$d.Properties.Item('Name').Value } }
  }
  Out-Result @{ scanners = $found }
} catch { Out-Result @{ error = $_.Exception.Message; code = $_.Exception.HResult } }
"""

# Resolution must be set before the scan area, which drivers measure in pixels.
PS_SCAN = PS_COMMON + """
$id = '@ID@'; $dpi = @DPI@
function Set-Prop($props, $key, $value) {
  foreach ($p in $props) { if ($p.PropertyID -eq $key) { try { $p.Value = $value } catch {} } }
}
function Get-Prop($props, $key) {
  foreach ($p in $props) { if ($p.PropertyID -eq $key) { return $p.Value } }
}
try {
  $info = $null
  foreach ($d in (New-Object -ComObject WIA.DeviceManager).DeviceInfos) { if ($d.DeviceID -eq $id) { $info = $d } }
  if (-not $info) { Out-Result @{ error = 'missing' }; exit }
  $device = $info.Connect()
  Set-Prop $device.Properties 3088 2
  $item = $device.Items.Item(1)
  Set-Prop $item.Properties 6146 1
  Set-Prop $item.Properties 6147 $dpi
  Set-Prop $item.Properties 6148 $dpi
  $actual = Get-Prop $item.Properties 6147
  $w = Get-Prop $device.Properties 3074; $h = Get-Prop $device.Properties 3075
  Set-Prop $item.Properties 6149 0
  Set-Prop $item.Properties 6150 0
  if ($w -and $h -and $actual) {
    Set-Prop $item.Properties 6151 ([int][math]::Floor($w * $actual / 1000))
    Set-Prop $item.Properties 6152 ([int][math]::Floor($h * $actual / 1000))
  }
  $image = $item.Transfer('{B96B3CAB-0728-11D3-9D7B-0000F81EF32E}')
  $jpeg = To-Jpeg $image
  Out-Result @{ image = [Convert]::ToBase64String([byte[]]$jpeg.FileData.BinaryData) }
} catch {
  $e = $_.Exception; while ($e.InnerException) { $e = $e.InnerException }
  Out-Result @{ error = $e.Message; code = $e.HResult }
}
"""

WIA_ERRORS = {
    0x80210002: "The scanner reports a paper jam.",
    0x80210003: "The scanner is trying to use its paper feeder, which is empty.",
    0x80210005: "The scanner is offline. Check that it is switched on.",
    0x80210006: "The scanner is busy. Close other scanning programs and try again.",
    0x80210007: "The scanner is still warming up. Try again in a moment.",
    0x80210008: "The scanner needs attention. Check its display or lights.",
    0x8021000A: "Lost contact with the scanner. Check the USB cable.",
    0x8021000D: "The scanner is locked by another program.",
    0x80210016: "The scanner's cover is open.",
}


def powershell():
    found = shutil.which("powershell.exe")
    fallback = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
    return found or (fallback if os.path.exists(fallback) else None)


def run_ps(script, seconds):
    encoded = base64.b64encode(script.encode("utf-16-le")).decode()
    try:
        r = subprocess.run([powershell(), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=seconds)
        return json.loads(r.stdout.decode("utf-8-sig"))
    except subprocess.TimeoutExpired:
        raise ScanError("The scanner did not answer in time.") from None
    except (OSError, ValueError):
        raise ScanError("Could not reach the Windows scanner service.") from None


def wia_error(result):
    code = (result.get("code") or 0) & 0xFFFFFFFF
    if result["error"] == "missing":
        return "That scanner is no longer connected. Check the USB cable and its power."
    if code in WIA_ERRORS:
        return WIA_ERRORS[code]
    return f"Windows could not scan: {result['error'].strip()} (code {code:#010x})"


def wia_list():
    result = run_ps(PS_LIST, LIST_SECONDS)
    if result.get("error"):
        raise ScanError(wia_error(result))
    found = result.get("scanners") or []
    found = [found] if isinstance(found, dict) else found
    return [{"id": "wia:" + d["id"], "name": d["name"]} for d in found]


def wia_scan(device, dpi):
    script = PS_SCAN.replace("@DPI@", str(int(dpi))).replace("@ID@", device.replace("'", "''"))
    result = run_ps(script, SCAN_SECONDS)
    if result.get("error"):
        raise ScanError(wia_error(result))
    return base64.b64decode(result["image"])


# --- Linux (SANE) ------------------------------------------------------------

def sane_list():
    try:
        r = subprocess.run(["scanimage", "-f", "%d|%v %m%n"], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=LIST_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        raise ScanError("Could not search for scanners with SANE.") from None
    found = []
    for line in r.stdout.splitlines():
        device, _, name = line.partition("|")
        # SANE also reports webcams, which are not scanners.
        if name and not device.startswith("v4l:"):
            found.append({"id": "sane:" + device, "name": name.replace("_", " ").strip()})
    if os.environ.get("ISBN_DESK_TEST_SCANNER"):
        found.append({"id": "sane:test:0", "name": "Simulated scanner"})
    return found


def sane_scan(device, dpi):
    base = ["scanimage", "--device-name=" + device, "--format=png", f"--resolution={int(dpi)}"]
    if device.startswith("test:"):
        base.append("--test-picture=Color pattern")
    # Some drivers name their colour mode differently, so fall back to their default.
    for extra in (["--mode=Color"], []):
        try:
            r = subprocess.run(base + extra, capture_output=True, stdin=subprocess.DEVNULL,
                               timeout=SCAN_SECONDS)
        except subprocess.TimeoutExpired:
            raise ScanError("The scanner did not answer in time.") from None
        except OSError:
            raise ScanError("Could not start the SANE scanning program.") from None
        if r.returncode == 0 and r.stdout:
            return r.stdout
        message = r.stderr.decode(errors="replace")
        if "--mode" not in message:
            break
    low = message.lower()
    if "busy" in low:
        raise ScanError("The scanner is busy. Close other scanning programs and try again.")
    if "access" in low and "denied" in low:
        raise ScanError("Linux denied access to the scanner. Add your user to the scanner group.")
    if "open of device" in low or "invalid argument" in low:
        raise ScanError("That scanner is no longer connected. Check the USB cable and its power.")
    lines = [x for x in message.splitlines() if x.startswith("scanimage:")]
    raise ScanError("The scan failed. " + (lines[-1][11:].strip() if lines else "Try again."))


# --- shared ------------------------------------------------------------------

def backends():
    out = {}
    if powershell():
        out["wia"] = (wia_list, wia_scan)
    if shutil.which("scanimage"):
        out["sane"] = (sane_list, sane_scan)
    return out


def find():
    """Return (scanners, messages). One failing system does not hide the other's scanners."""
    systems = backends()
    if not systems:
        return [], ["No scanning support was found. On Linux, install the sane-utils package."]

    def ask(pair):
        try:
            return pair[0](), None
        except ScanError as e:
            return [], str(e)
    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(ask, systems.values()))
    return [d for found, _ in answers for d in found], [m for _, m in answers if m]


def scan(device, dpi):
    system, _, name = device.partition(":")
    systems = backends()
    if system not in systems or not name:
        raise ScanError("Choose a scanner first.")
    if dpi not in RESOLUTIONS:
        raise ScanError("Choose one of the listed resolutions.")
    if not _busy.acquire(blocking=False):
        raise ScanError("A scan is already running. Wait for it to finish.")
    try:
        return systems[system][1](name, dpi)
    finally:
        _busy.release()
