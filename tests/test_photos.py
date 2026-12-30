import base64
import io
import json
import subprocess
import zipfile

import pytest
from PIL import Image, ImageDraw

from isbndesk import config, photos, scanners
from isbndesk.app import create_app


def page(book=(60, 40, 360, 520), color=(120, 30, 40), lid=(250, 250, 248)):
    im = Image.new("RGB", (850, 1170), lid)
    if book:
        ImageDraw.Draw(im).rectangle(book, fill=color)
    return im


def png(im):
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def c():
    return create_app(start_worker=False).test_client()


@pytest.fixture
def item(c):
    bid = c.post("/api/batches", json={"name": "B"}).json["id"]
    return bid, c.post(f"/api/batches/{bid}/items", json={"blank": True}).json["added"][0]


@pytest.fixture
def scanner(monkeypatch):
    monkeypatch.setattr(scanners, "backends", lambda: {
        "sane": (lambda: [{"id": "sane:x", "name": "X"}], lambda name, dpi: png(page()))})


def scan(c, iid, dpi=200):
    return c.post(f"/api/items/{iid}/scan", json={"scanner": "sane:x", "dpi": dpi})


@pytest.mark.parametrize("book", [(60, 40, 360, 520), (0, 0, 400, 600), (300, 500, 849, 1169)])
def test_finds_book_edges(book):
    found = photos.find_book(page(book))
    want = [book[0] / 850, book[1] / 1170, book[2] / 850, book[3] / 1170]
    assert found == pytest.approx(want, abs=0.012)


def test_blank_page_is_not_cropped():
    assert photos.find_book(page(None)) == photos.FULL


def test_scan_edit_zip_and_delete(c, item, scanner):
    bid, iid = item
    first, second = scan(c, iid).json["id"], scan(c, iid).json["id"]
    size = lambda pid, kind="full": Image.open(io.BytesIO(c.get(f"/photos/{pid}/{kind}").data)).size
    w, h = size(first)
    assert (w, h) == (pytest.approx(300, abs=20), pytest.approx(480, abs=20))
    assert max(size(first, "thumb")) == 400 and size(first, "whole") == (850, 1170)

    c.patch(f"/api/photos/{first}", json={"turn": 90})
    assert size(first) == (h, w) and size(first, "whole") == (1170, 850)
    c.patch(f"/api/photos/{first}", json={"turn": -90})
    assert size(first) == (w, h)
    c.patch(f"/api/photos/{first}", json={"crop": [0, 0, 0.5, 0.5]})
    assert size(first) == (425, 585)
    assert c.patch(f"/api/photos/{first}", json={"crop": [0.5, 0, 0.5, 1]}).status_code == 400
    c.patch(f"/api/photos/{first}", json={"crop": "none"})
    assert size(first) == (850, 1170)

    c.patch(f"/api/photos/{second}", json={"first": True})
    order = [p["id"] for p in c.get(f"/api/batches/{bid}/items").json[0]["scans"]]
    assert order == [second, first]
    z = zipfile.ZipFile(io.BytesIO(c.post("/api/photos/zip", json={"batch": bid}).data))
    assert z.namelist() == ["N000001.jpg", "N000001_1.jpg"]

    c.delete(f"/api/photos/{second}", json={})
    assert len(list(photos.folder().iterdir())) == 3
    c.post("/api/items/bulk", json={"ids": [iid], "action": "delete"})
    assert list(photos.folder().iterdir()) == []


def test_deleting_a_batch_deletes_its_photo_files(c, item, scanner):
    scan(c, item[1])
    c.delete(f"/api/batches/{item[0]}", json={})
    assert list(photos.folder().iterdir()) == []


def test_zip_names_are_safe_and_unique():
    book = lambda i, sku: {"id": i, "fields": {"sku": sku}, "scans": [{"id": i}]}
    names = [n for _, n in photos.zip_names([book(1, "../a/b"), book(2, "X"), book(3, "x"), book(4, "")])]
    assert names == ["a-b.jpg", "X.jpg", "x-book-3.jpg", "book-4.jpg"]


def test_scan_errors_are_explained(c, item, scanner, monkeypatch):
    iid = item[1]
    assert scan(c, iid, dpi=77).status_code == 502
    assert "Choose a scanner" in c.post(f"/api/items/{iid}/scan", json={"scanner": "x", "dpi": 200}).json["error"]
    assert scan(c, 999).status_code == 404
    with scanners._busy:
        assert "already running" in scan(c, iid).json["error"]
    monkeypatch.setattr(scanners, "backends", lambda: {"sane": (None, lambda n, d: b"not an image")})
    assert "could not be read" in scan(c, iid).json["error"]


def test_wia_list_scan_and_errors(monkeypatch):
    replies, scripts = [], []

    def fake(cmd, **kw):
        scripts.append(base64.b64decode(cmd[-1]).decode("utf-16-le"))
        return subprocess.CompletedProcess(cmd, 0, json.dumps(replies.pop(0)).encode(), b"")
    monkeypatch.setattr(scanners, "powershell", lambda: "powershell.exe")
    monkeypatch.setattr(scanners.subprocess, "run", fake)
    replies.append({"scanners": [{"id": "{a}\\0", "name": "Flatbed"}]})
    assert scanners.wia_list() == [{"id": "wia:{a}\\0", "name": "Flatbed"}]
    replies.append({"image": base64.b64encode(b"jpg").decode()})
    assert scanners.wia_scan("a'; calc; '", 300) == b"jpg"
    assert "$id = 'a''; calc; '''; $dpi = 300" in scripts[-1]
    replies.append({"error": "x", "code": 0x80210006 - 2**32})
    with pytest.raises(scanners.ScanError, match="busy"):
        scanners.wia_scan("a", 300)


def test_sane_list_skips_webcams_and_retries_without_mode(monkeypatch):
    calls = []

    def fake(cmd, **kw):
        calls.append(cmd)
        if "-f" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "epson2:usb|Epson V600\nv4l:/dev/video0|Cam\n", "")
        bad = "--mode=Color" in cmd
        return subprocess.CompletedProcess(cmd, 1 if bad else 0, b"" if bad else b"img",
                                           b"scanimage: setting of option --mode failed" if bad else b"")
    monkeypatch.setattr(scanners.subprocess, "run", fake)
    monkeypatch.delenv("ISBN_DESK_TEST_SCANNER", raising=False)
    assert scanners.sane_list() == [{"id": "sane:epson2:usb", "name": "Epson V600"}]
    assert scanners.sane_scan("epson2:usb", 300) == b"img" and len(calls) == 3
