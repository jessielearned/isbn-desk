"""Metadata sources.

Each source takes a list of ISBN-13s and returns {isbn: record}. A record holds
listing fields plus "authors" (list) and "covers" (thumb/large URL pairs).
Library of Congress and Wikipedia go through isbnlib's own service registry.
"""
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import isbnlib

from . import config

USER_AGENT = "isbn-desk/0.1 (personal desktop tool)"


class SourceError(Exception):
    """A message that is safe to show; never includes URLs, which can hold keys."""


class Throttle:
    def __init__(self, gap):
        self.gap, self.next, self.lock = gap, 0.0, threading.Lock()

    def wait(self):
        with self.lock:
            now = time.monotonic()
            start = max(now, self.next)
            self.next = start + self.gap
        time.sleep(start - now)


def get_json(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        reason = {400: "request or API key rejected", 401: "API key rejected",
                  403: "API key rejected or access denied",
                  429: "rate limit or daily quota reached"}.get(e.code, "service error")
        raise SourceError(f"{reason} (HTTP {e.code})") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise SourceError("could not connect") from None
    except ValueError:
        raise SourceError("unreadable response") from None


def year(value):
    m = re.search(r"\b(1[4-9]\d\d|20\d\d)\b", str(value or ""))
    return m.group(1) if m else ""


def text(value):
    if isinstance(value, dict):
        value = value.get("value")
    value = re.sub(r"<br\s*/?>|</p>", " ", str(value or ""), flags=re.I)
    return re.sub(r"\s+", " ", re.sub(r"</?[a-zA-Z][^>]*>", "", value)).strip()


def binding(value):
    v = str(value or "").lower()
    if "mass market" in v:
        return "Mass Market Paperback"
    if "spiral" in v or "comb" in v:
        return "Spiral Bound"
    if "audio" in v or "cd" in v.split():
        return "Audio Book (CD)"
    if re.search(r"paper|soft", v):
        return "Soft cover"
    if re.search(r"hard|cloth|library binding|board", v):
        return "Hardcover"
    return ""


LB = {"lb": 1, "lbs": 1, "pound": 1, "pounds": 1, "oz": 1 / 16, "ounce": 1 / 16,
      "ounces": 1 / 16, "g": 1 / 453.592, "gram": 1 / 453.592, "grams": 1 / 453.592,
      "kg": 2.20462, "kilogram": 2.20462, "kilograms": 2.20462}


def pounds(value):
    m = re.match(r"\s*([\d.]+)\s*([a-zA-Z]+)", str(value or ""))
    try:
        return f"{float(m.group(1)) * LB[m.group(2).lower()]:.2f}" if m else ""
    except (KeyError, ValueError):
        return ""


LANGS = {"eng": "English", "en": "English", "fre": "French", "fra": "French", "fr": "French",
         "ger": "German", "deu": "German", "de": "German", "spa": "Spanish", "es": "Spanish",
         "ita": "Italian", "it": "Italian", "jpn": "Japanese", "ja": "Japanese",
         "por": "Portuguese", "pt": "Portuguese", "rus": "Russian", "ru": "Russian",
         "lat": "Latin", "la": "Latin", "dut": "Dutch", "nld": "Dutch", "nl": "Dutch",
         "chi": "Chinese", "zho": "Chinese", "zh": "Chinese", "swe": "Swedish", "sv": "Swedish",
         "dan": "Danish", "da": "Danish", "nor": "Norwegian", "no": "Norwegian",
         "pol": "Polish", "pl": "Polish", "kor": "Korean", "ko": "Korean"}


def language(value):
    v = str(value or "").split("-")[0].split("_")[0].strip()
    return LANGS.get(v.lower(), v if len(v) > 3 else "")


def first(values):
    return str(values[0]) if values else ""


# --- Open Library ------------------------------------------------------------

_ol = Throttle(1.0)


def parse_openlibrary(d):
    title = d.get("title", "")
    if d.get("subtitle") and d["subtitle"].lower() not in title.lower():
        title += ": " + d["subtitle"]
    illustrator = ""
    for c in d.get("contributions") or []:
        if "illustrat" in str(c).lower():
            illustrator = re.sub(r"\s*\(.*?\)\s*", "", str(c)).strip()
            break
    edition = str(d.get("edition_name") or "")
    langs = d.get("languages") or []
    covers = [{"thumb": f"https://covers.openlibrary.org/b/id/{c}-M.jpg",
               "large": f"https://covers.openlibrary.org/b/id/{c}-L.jpg"}
              for c in d.get("covers") or [] if isinstance(c, int) and c > 0][:4]
    return {
        "title": text(title),
        "authors": [a["name"] for a in d.get("authors") or [] if a.get("name")],
        "illustrator": illustrator,
        "publisher": first(d.get("publishers")),
        "place": first(d.get("publish_places")),
        "year": year(d.get("publish_date")),
        "binding": binding(d.get("physical_format")),
        "pages": str(d.get("number_of_pages") or ""),
        "weight": pounds(d.get("weight")),
        "language": language(langs[0].get("key", "").rsplit("/", 1)[-1]) if langs else "",
        "edition_note": edition,
        "synopsis": text(d.get("description")),
        "covers": covers,
    }


def openlibrary(isbns):
    _ol.wait()
    q = urllib.parse.urlencode({"bibkeys": ",".join("ISBN:" + i for i in isbns),
                                "jscmd": "details", "format": "json"})
    data = get_json("https://openlibrary.org/api/books?" + q) or {}
    out = {k[5:]: parse_openlibrary(v.get("details") or {}) for k, v in data.items()}
    # Many editions leave the author on the parent work, which only this view includes.
    missing = [i for i, r in out.items() if not r["authors"]]
    if missing:
        _ol.wait()
        q = urllib.parse.urlencode({"bibkeys": ",".join("ISBN:" + i for i in missing),
                                    "jscmd": "data", "format": "json"})
        for k, v in (get_json("https://openlibrary.org/api/books?" + q) or {}).items():
            out[k[5:]]["authors"] = [a["name"] for a in v.get("authors") or [] if a.get("name")]
    return out


def search_titles(words):
    """Find ISBNs by title or author, for books whose barcode is missing."""
    _ol.wait()
    q = urllib.parse.urlencode({
        "q": words, "limit": 12,
        "fields": "title,author_name,first_publish_year,isbn,cover_i"})
    out = []
    for d in (get_json("https://openlibrary.org/search.json?" + q) or {}).get("docs", []):
        isbns = list(dict.fromkeys(filter(None, map(isbnlib.to_isbn13, d.get("isbn") or []))))
        if isbns:
            cover = d.get("cover_i")
            out.append({"title": d.get("title", ""), "authors": d.get("author_name") or [],
                        "year": d.get("first_publish_year") or "", "isbns": isbns[:12],
                        "cover": f"https://covers.openlibrary.org/b/id/{cover}-S.jpg" if cover else ""})
    return out


# --- Google Books ------------------------------------------------------------

_google = Throttle(0.3)


def parse_google(volume):
    v = volume.get("volumeInfo") or {}
    title = v.get("title", "")
    if v.get("subtitle"):
        title += ": " + v["subtitle"]
    covers = []
    links = v.get("imageLinks") or {}
    thumb = links.get("thumbnail") or links.get("smallThumbnail")
    if thumb:
        thumb = thumb.replace("http://", "https://").replace("&edge=curl", "")
        large = next((links[s] for s in ("extraLarge", "large", "medium") if links.get(s)), "")
        large = (large or thumb + "&fife=w1000").replace("http://", "https://").replace("&edge=curl", "")
        covers = [{"thumb": thumb, "large": large}]
    return {
        "title": text(title), "authors": v.get("authors") or [],
        "publisher": v.get("publisher", ""), "year": year(v.get("publishedDate")),
        "pages": str(v.get("pageCount") or ""), "language": language(v.get("language")),
        "synopsis": text(v.get("description")), "covers": covers,
    }


def google(isbns):
    out = {}
    for isbn in isbns:
        _google.wait()
        q = urllib.parse.urlencode({"q": "isbn:" + isbn, "key": config.key("google")})
        data = get_json("https://www.googleapis.com/books/v1/volumes?" + q) or {}
        for item in data.get("items") or []:
            ids = {isbnlib.to_isbn13(i.get("identifier", ""))
                   for i in (item.get("volumeInfo") or {}).get("industryIdentifiers") or []}
            if isbn in ids:  # Google sometimes returns near matches
                out[isbn] = parse_google(item)
                break
    return out


# --- ISBNdb ------------------------------------------------------------------

_isbndb = Throttle(1.0)


def parse_isbndb(b):
    covers = []
    if b.get("image"):
        covers = [{"thumb": b["image"], "large": b.get("image_original") or b["image"]}]
    w = (b.get("dimensions_structured") or {}).get("weight") or {}
    return {
        "title": text(b.get("title_long") or b.get("title")),
        "authors": [a for a in b.get("authors") or [] if a],
        "publisher": b.get("publisher") or "", "year": year(b.get("date_published")),
        "binding": binding(b.get("binding")), "pages": str(b.get("pages") or ""),
        "language": language(b.get("language")),
        "weight": pounds(f"{w.get('value')} {w.get('unit')}") if w else "",
        "edition_note": str(b.get("edition") or ""),
        "synopsis": text(b.get("synopsis") or b.get("overview")), "covers": covers,
    }


def isbndb(isbns):
    out = {}
    for isbn in isbns:
        _isbndb.wait()
        data = get_json("https://api2.isbndb.com/book/" + isbn,
                        {"Authorization": config.key("isbndb")})
        if data and data.get("book"):
            out[isbn] = parse_isbndb(data["book"])
    return out


# --- isbnlib services --------------------------------------------------------

def via_isbnlib(service):
    throttle = Throttle(1.0)

    def fetch(isbns):
        out = {}
        for isbn in isbns:
            throttle.wait()
            try:
                m = isbnlib.meta(isbn, service)
            except isbnlib.NotValidISBNError:
                continue
            except Exception as e:  # isbnlib plugins raise many unrelated types
                if type(e).__name__ in ("NoDataForSelectorError", "DataNotFoundAtServiceError",
                                        "RecordMappingError"):
                    continue
                raise SourceError("service unavailable") from None
            if m and m.get("Title"):
                out[isbn] = {"title": m["Title"], "authors": [a for a in m.get("Authors") or [] if a],
                             "publisher": m.get("Publisher", ""), "year": year(m.get("Year")),
                             "language": language(m.get("Language")), "covers": []}
        return out
    return fetch


SOURCES = {
    "isbndb": {"name": "ISBNdb", "needs_key": True, "fetch": isbndb,
               "about": "Paid subscription. Broad coverage with bindings, weights and covers.",
               "url": "https://isbndb.com/isbn-database"},
    "google": {"name": "Google Books", "needs_key": True, "fetch": google,
               "about": "Free key. Good descriptions and covers.",
               "url": "https://developers.google.com/books/docs/v1/using#APIKey"},
    "openlibrary": {"name": "Open Library", "needs_key": False, "fetch": openlibrary,
                    "about": "No key. Up to 20 ISBNs per request, with several cover sizes.",
                    "url": "https://openlibrary.org/developers/api"},
    "loc": {"name": "Library of Congress", "needs_key": False, "fetch": via_isbnlib("loc"),
            "about": "No key. Used through isbnlib. Strong on US titles.",
            "url": "https://pypi.org/project/isbnlib-loc/"},
    "wikipedia": {"name": "Wikipedia citations", "needs_key": False, "fetch": via_isbnlib("wiki"),
                  "about": "No key. Used through isbnlib. Slow, and often unavailable.",
                  "url": "https://pypi.org/project/isbnlib/"},
}
