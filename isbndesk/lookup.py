"""Turn pasted text into ISBNs, ask the enabled sources, and merge their answers."""
import re
from concurrent.futures import ThreadPoolExecutor

from isbntools.app import get_canonical_isbn, get_isbnlike, mask, to_isbn10, to_isbn13

from . import config, db, providers

LOOKUP_FIELDS = ("title", "author", "illustrator", "publisher", "place", "year", "binding",
                 "pages", "weight", "language", "edition", "synopsis")
_ORG = re.compile(r"\b(books|press|staff|editors?|inc|ltd|society|association|institute|museum|"
                  r"university|company|committee|department|magazine|publications?|the|of|and)\b|&", re.I)
_SUFFIX = re.compile(r"^(jr|sr|ii|iii|iv|ph\.?d|m\.?d)\.?$", re.I)


def extract(text):
    """Return (valid ISBN-13s in order, rejected tokens). Repeats are kept: each is a copy."""
    good, bad = [], []
    for line in re.split(r"[\r\n]+", text):
        tokens = get_isbnlike(line) or []
        found = False
        for token in tokens:
            isbn = to_isbn13(get_canonical_isbn(token) or "")
            if isbn:
                good.append(isbn)
                found = True
            else:
                bad.append(token)
                found = True
        if not found and re.search(r"\d{6,}", line):
            bad.append(line.strip()[:60])
    return good, bad


def last_first(name):
    name = name.strip()
    if "," in name or " " not in name or _ORG.search(name):
        return name
    parts = name.split()
    suffix = parts.pop() if len(parts) > 2 and _SUFFIX.match(parts[-1]) else ""
    out = f"{parts[-1]}, {' '.join(parts[:-1])}"
    return f"{out}, {suffix}" if suffix else out


def edition(note):
    """Map a free-text edition note to HomeBase's list; anything unclear stays blank."""
    n = note.lower()
    if "book club" in n:
        return "Book Club Edition"
    if re.search(r"revised|abridged|printing|thus|american|u\.?s\.?", n):
        return ""
    for pat, label in ((r"\b(1st|first)\b", "1st Edition"), (r"\b(2nd|second)\b", "2nd Edition"),
                       (r"\b(3rd|third)\b", "3rd Edition"), (r"\b(4th|fourth)\b", "4th Edition"),
                       (r"\b([5-9]|1\d)th\b", "5th or later Edition")):
        if re.search(pat, n):
            return label
    return ""


def normalise(record, flip):
    out = {f: record.get(f, "") for f in LOOKUP_FIELDS if record.get(f)}
    names = [last_first(a) if flip else a for a in record.get("authors") or []]
    if names:
        out["author"] = "; ".join(names)
    if flip and out.get("illustrator"):
        out["illustrator"] = last_first(out["illustrator"])
    ed = edition(record.get("edition_note", ""))
    # A "first edition" claim affects value, so it is never filled in automatically.
    if ed and ed != "1st Edition":
        out["edition"] = ed
    return out


def active_sources(cfg):
    return [s["id"] for s in cfg["sources"] if s["on"]
            and (not providers.SOURCES[s["id"]]["needs_key"] or config.key(s["id"]))]


def lookup_many(isbns, fresh=False):
    """Look up several ISBN-13s; returns {isbn: {fields, sources, covers, errors}}."""
    cfg = config.load()
    ids = active_sources(cfg)
    isbns = list(dict.fromkeys(isbns))

    def ask(sid):
        cached = {} if fresh else db.cache_get(sid, isbns)
        missing = [i for i in isbns if i not in cached]
        if not missing:
            return cached, ""
        try:
            got = providers.SOURCES[sid]["fetch"](missing)
        except providers.SourceError as e:
            return cached, str(e)
        except Exception:  # one odd record must not take down the whole batch
            return cached, "unexpected data from this source"
        db.cache_put(sid, got)
        return {**cached, **got}, ""

    with ThreadPoolExecutor(max_workers=max(1, len(ids))) as pool:
        answers = dict(zip(ids, pool.map(ask, ids)))

    results = {}
    for isbn in isbns:
        fields, sources, covers = {}, {}, []
        for sid in ids:
            record = answers[sid][0].get(isbn)
            if not record:
                continue
            values = normalise(record, cfg["author_last_first"])
            sources[sid] = values
            for k, v in values.items():
                fields.setdefault(k, v)
            covers += [{**c, "source": sid} for c in record.get("covers") or []]
        results[isbn] = {"fields": fields, "sources": sources, "covers": covers,
                         "errors": {s: answers[s][1] for s in ids if answers[s][1]}}
    return results


def describe(isbn):
    return {"isbn13": isbn, "isbn10": to_isbn10(isbn) or "", "masked": mask(isbn) or isbn}
