"""Settings live in a data folder outside the source tree, so keys never reach git."""
import json
import os
import threading
from pathlib import Path

PHRASES = [
    {"group": "Overall", "phrases": [
        "Clean, tight copy", "Appears unread", "Light shelf wear", "Moderate shelf wear",
        "Heavy wear", "Reading copy only"]},
    {"group": "Cover and spine", "phrases": [
        "Light edge wear", "Corners bumped", "Corners rubbed", "Cover creased", "Small tear to cover",
        "Sticker residue on cover", "Spine creased", "Spine faded", "Spine leans slightly"]},
    {"group": "Pages and binding", "phrases": [
        "Pages clean and unmarked", "Pages yellowed with age", "Light foxing",
        "Underlining or highlighting in text", "Notes in margins", "Dog-eared pages",
        "Water stain, not affecting text", "Binding tight", "Binding loose", "Hinge cracked"]},
    {"group": "Jacket", "phrases": [
        "Jacket has light edge wear", "Jacket has small tears", "Jacket faded on spine",
        "Jacket is price-clipped", "Jacket is not price-clipped", "Jacket in protective cover",
        "Jacket missing"]},
    {"group": "Marks and history", "phrases": [
        "Ex-library with usual stamps and labels", "Remainder mark on edge",
        "Previous owner's name inside", "Gift inscription inside", "Bookplate inside"]},
]

DEFAULTS = {
    "phrases": PHRASES,
    "keys": {"google": "", "isbndb": ""},
    # Order is priority: the first source with a value for a field wins.
    "sources": [
        {"id": "isbndb", "on": True},
        {"id": "google", "on": True},
        {"id": "openlibrary", "on": True},
        {"id": "loc", "on": True},
        {"id": "wikipedia", "on": False},
    ],
    # The prefix keeps new IDs from colliding with listings already in HomeBase.
    "sku_prefix": "N",
    "sku_width": 6,
    "sku_next": 1,
    "author_last_first": True,
    # Starting values for new books. Looked-up details win over these.
    "defaults": {"condition": "", "jacket": "", "binding": "", "type": "", "language": "",
                 "quantity": "1", "price": "", "cost": "", "location": "", "catalog": "",
                 "description": "", "notes": ""},
}
ENV_KEYS = {"google": "GOOGLE_BOOKS_API_KEY", "isbndb": "ISBNDB_API_KEY"}
_lock = threading.RLock()


def data_dir() -> Path:
    default = Path.home() / ".local" / "share" / "isbn-desk"
    path = Path(os.environ.get("ISBN_DESK_DATA") or default)
    path.mkdir(parents=True, exist_ok=True)
    return path


def load() -> dict:
    with _lock:
        cfg = json.loads(json.dumps(DEFAULTS))
        path = data_dir() / "config.json"
        if path.exists():
            saved = json.loads(path.read_text(encoding="utf-8"))
            for k, v in saved.items():
                if k in ("keys", "defaults"):
                    # Ignore names this version does not use, such as removed defaults.
                    cfg[k].update({n: x for n, x in v.items() if n in cfg[k]})
                elif k in cfg:
                    cfg[k] = v
        known = [s["id"] for s in cfg["sources"]]
        cfg["sources"] += [s for s in DEFAULTS["sources"] if s["id"] not in known]
        return cfg


def save(cfg: dict) -> None:
    with _lock:
        path = data_dir() / "config.json"
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        os.replace(tmp, path)


def key(name: str) -> str:
    return os.environ.get(ENV_KEYS[name], "") or load()["keys"].get(name, "")


def public() -> dict:
    """Settings for the browser: reports which keys are set, never their values."""
    cfg = load()
    cfg["keys"] = {
        k: "environment" if os.environ.get(env) else "saved" if cfg["keys"].get(k) else ""
        for k, env in ENV_KEYS.items()
    }
    return cfg


def update(changes: dict) -> None:
    with _lock:
        cfg = load()
        for k, v in (changes.get("keys") or {}).items():
            if k in ENV_KEYS and isinstance(v, str):
                cfg["keys"][k] = v.strip()
        if "sources" in changes:
            known = {s["id"] for s in DEFAULTS["sources"]}
            cfg["sources"] = [{"id": s["id"], "on": bool(s["on"])}
                              for s in changes["sources"] if s.get("id") in known]
        if "phrases" in changes:
            cfg["phrases"] = clean_phrases(changes["phrases"])
        if "sku_prefix" in changes:
            cfg["sku_prefix"] = str(changes["sku_prefix"]).strip()[:20]
        for k, low, high in (("sku_width", 1, 12), ("sku_next", 1, 10**12)):
            if k in changes:
                cfg[k] = min(high, max(low, int(changes[k])))
        if "author_last_first" in changes:
            cfg["author_last_first"] = bool(changes["author_last_first"])
        for k, v in (changes.get("defaults") or {}).items():
            if k in cfg["defaults"]:
                cfg["defaults"][k] = str(v).strip()
        save(cfg)


def clean_phrases(groups):
    """Tidy an edited phrase list, dropping blanks, repeats and closing full stops."""
    out, seen = [], set()
    for g in groups:
        phrases = []
        for p in g["phrases"]:
            p = " ".join(str(p).split()).rstrip(".")[:300]
            if p and p.lower() not in seen:
                seen.add(p.lower())
                phrases.append(p)
        if phrases:
            out.append({"group": " ".join(str(g["group"]).split())[:60] or "Other", "phrases": phrases[:100]})
    return out[:30]


def take_sku() -> str:
    with _lock:
        cfg = load()
        number = cfg["sku_next"]
        cfg["sku_next"] = number + 1
        save(cfg)
        return f"{cfg['sku_prefix']}{number:0{cfg['sku_width']}d}"
