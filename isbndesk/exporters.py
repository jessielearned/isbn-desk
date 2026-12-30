"""Export formats and the checks that run before a file is written."""
import csv
import io
import re
import unicodedata

VOCAB = {
    # Labels as HomeBase spells them, so its importer can match its own lists.
    "condition": ["New", "As New", "Fine", "Near Fine", "Very Good", "Good", "Fair", "Poor"],
    "jacket": ["New", "As New", "Fine", "Very Good", "Good", "Fair", "Poor", "No Jacket",
               "Dust Jacket Included"],
    "binding": ["Hardcover", "Soft cover", "Mass Market Paperback", "Spiral Bound",
                "Audio Book (CD)", "Audio Book (Cassette)", "Audio Book (DVD)", "No Binding"],
    "edition": ["1st Edition", "2nd Edition", "3rd Edition", "4th Edition",
                "5th or later Edition", "Book Club Edition"],
    "printing": ["1st Printing", "2nd Printing", "3rd Printing", "4th Printing",
                 "5th or later Printing", "Printing Unknown"],
    "signed": ["Signed by Author(s)", "Inscribed by Author(s)", "Signed by Illustrator(s)",
               "Inscribed by Illustrator(s)"],
    "type": ["Book", "Magazine", "Audio Book", "Comic", "Map", "Sheet music", "Ephemera"],
}

# Column names and order copied from a HomeBase 3 listings export, including the
# unnamed last column.
HOMEBASE = [
    ("Book ID", "sku"), ("ISBN", "isbn"), ("Listing Type", "type"), ("Title", "title"),
    ("Author", "author"), ("Illustrator", "illustrator"), ("Keywords", "keywords"),
    ("Book Condition", "condition"), ("Jacket Condition", "jacket"), ("Binding Type", "binding"),
    ("Language", "language"), ("Signature Type", "signed"), ("Edition", "edition"),
    ("Printing", "printing"), ("Volume", "volume"), ("Publisher", "publisher"),
    ("Publisher Year", "year"), ("Publisher Place", "place"), ("Size", "size"),
    ("Weight", "weight"), ("Weight Units", "weight_unit"), ("Page Count", "pages"),
    ("Inventory Location", "location"), ("Quantity", "quantity"), ("Status", "hb_status"),
    ("Price", "price"), ("Cost", "cost"), ("Description", "description"),
    ("Synopsis", "synopsis"), ("Private Notes", "notes"), ("Categories", ""),
    ("Catalogs", "catalog"), ("", ""),
]

# Biblio lets sellers define columns through the header line. The first group uses
# the spelling in Biblio's sample file, the rest its list of recommended fields.
BIBLIO = [
    ("Book ID", "sku"), ("Status (A=add)", "bib_status"), ("Price", "price"),
    ("Author", "author"), ("Title", "title"), ("Condition", "condition"),
    ("First Edition (1=True)", "is_first"), ("Format", "binding"),
    ("Description", "bib_description"), ("ISBN", "isbn"), ("Publisher", "publisher"),
    ("Publication Place", "place"), ("Publication Date", "year"), ("Edition", "edition"),
    ("Jacket Condition", "jacket"), ("Signed (1=True)", "is_signed"),
    ("Illustrator", "illustrator"), ("Language", "language"), ("Pages", "pages"),
    ("Weight", "weight"), ("Quantity", "quantity"), ("Catalog", "catalog"),
    ("Keywords", "keywords"), ("Image URL", "image"),
]

PLAIN = [(k, k) for k in (
    "sku", "isbn", "title", "author", "illustrator", "publisher", "place", "year", "binding",
    "condition", "jacket", "edition", "printing", "signed", "volume", "type", "language", "pages",
    "size", "weight", "weight_unit", "quantity", "price", "cost", "location", "catalog", "keywords",
    "description", "synopsis", "notes", "image", "cover_thumb", "cover_large")]

FORMATS = {
    "homebase": {"name": "HomeBase import (AbeBooks)", "ext": "csv", "columns": HOMEBASE},
    "biblio": {"name": "Biblio upload", "ext": "txt", "columns": BIBLIO},
    "csv": {"name": "CSV", "ext": "csv", "columns": PLAIN},
    "tsv": {"name": "TSV", "ext": "tsv", "columns": PLAIN},
}
LIMITS = {"sku": 40, "title": 750, "author": 750, "illustrator": 255, "publisher": 750,
          "place": 80, "keywords": 2000, "description": 4000, "volume": 50}
_PUNCT = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2015": "-",
                        "\u2212": "-", "\u02bc": "'", "\u2032": "'", "\u2033": '"'})


def money(value):
    """Return a plain two-decimal amount, "" for blank, or None if unreadable."""
    v = re.sub(r"[$\s]", "", str(value or ""))
    if not v:
        return ""
    if not re.fullmatch(r"(\d+|\d{1,3}(,\d{3})+)(\.\d{1,2})?", v):
        return None
    return f"{float(v.replace(',', '')):.2f}"


def photo_urls(item):
    return re.findall(r"https?://\S+", item["fields"].get("photos", ""))


def chosen_cover(item):
    covers = item.get("covers") or []
    pick = item["fields"].get("cover", "")
    return next((c for c in covers if c["large"] == pick), covers[0] if covers else None)


def to_1252(value):
    """Convert to what Windows-1252 can hold, dropping accents only where it must."""
    out = []
    for ch in value.translate(_PUNCT):
        try:
            ch.encode("cp1252")
            out.append(ch)
        except UnicodeEncodeError:
            plain = unicodedata.normalize("NFKD", ch).encode("ascii", "ignore").decode()
            out.append(plain or ("" if unicodedata.combining(ch) else "?"))
    return "".join(out)


def row_values(item, options):
    f = item["fields"]
    v = {k: re.sub(r"\s+", " ", str(x)).strip() for k, x in f.items()}
    cover = chosen_cover(item)
    photos = photo_urls(item)
    v["isbn"] = item["isbn"]
    v["price"], v["cost"] = money(f.get("price")) or "", money(f.get("cost")) or ""
    v["quantity"] = v.get("quantity") or "1"
    v["type"] = v.get("type") or "Book"
    v["weight_unit"] = "lb" if v.get("weight") else ""
    sold = v["quantity"] == "0"
    v["hb_status"] = "Sold Out" if sold else "For Sale"
    v["bib_status"] = "delete" if sold else "A"
    v["is_first"] = "1" if v.get("edition") == "1st Edition" else "0"
    v["is_signed"] = "1" if v.get("signed") else "0"
    # Biblio requires a description and accepts a simple format and condition note.
    basic = ". ".join(x for x in (v.get("binding"), v.get("condition")) if x)
    desc = v.get("description") or (basic + "." if basic else "")
    if options.get("synopsis") and v.get("synopsis"):
        desc = f"{desc} {v['synopsis']}".strip()
    v["bib_description"] = desc
    if not photos and options.get("stock_covers") and cover:
        photos = [cover["large"]]
    v["image"] = " ".join(photos)
    v["cover_thumb"] = cover["thumb"] if cover else ""
    v["cover_large"] = cover["large"] if cover else ""
    return v


def check(items, fmt):
    """List problems as {id, level, text}. Errors stop the export; warnings do not."""
    out, seen = [], {}

    def add(item, level, msg, kind=""):
        out.append({"id": item["id"], "level": level, "text": msg, "kind": kind,
                    "title": item["fields"].get("title") or item["isbn"] or "Untitled"})

    selling = fmt in ("homebase", "biblio")
    for item in items:
        f = item["fields"]
        for k in ("price", "cost"):
            if money(f.get(k)) is None:
                add(item, "error", f"{k.capitalize()} is not a number: {f[k]}")
        if f.get("quantity") and not re.fullmatch(r"\d{1,3}", f["quantity"]):
            add(item, "error", "Quantity must be a whole number from 0 to 999")
        if f.get("weight") and not re.fullmatch(r"\d*\.?\d+", f["weight"]):
            add(item, "error", "Weight must be a number, in pounds")
        if not selling:
            continue
        if item["status"] in ("queued", "looking"):
            add(item, "error", "Lookup has not finished")
        sku = f.get("sku", "")
        if not sku:
            add(item, "error", "No item ID")
        elif sku.lower() in seen:
            add(item, "error", f"Item ID {sku} is used more than once")
        seen[sku.lower()] = True
        owner = item.get("sku_owner")
        if owner and not item.get("sku_same"):
            add(item, "error" if fmt == "homebase" else "warning",
                f"Item ID {sku} already belongs to another listing in HomeBase: {owner['title']}", "clash")
        elif owner:
            add(item, "warning", f"Already in HomeBase as {sku}. Importing it again could change that listing")
        have = [s for s in item.get("stock") or [] if not s["sold"] and s["sku"].lower() != sku.lower()]
        if have:
            same = "this book" if item["isbn"] else "a book with this title"
            add(item, "warning", f"You already have {same} for sale: {', '.join(s['sku'] for s in have[:4])}"
                + (" and more" if len(have) > 4 else ""))
        if not f.get("title"):
            add(item, "error", "No title")
        price = money(f.get("price"))
        if price == "" or price == "0.00":
            add(item, "error", "No price")
        elif fmt == "homebase" and price and float(price) < 1:
            add(item, "warning", "AbeBooks raises prices under $1.00 to its minimum")
        for k in ("condition", "binding"):
            if not f.get(k):
                add(item, "warning", f"No {k}")
        if fmt == "biblio" and not (f.get("description") or f.get("binding") or f.get("condition")):
            add(item, "error", "Biblio needs a description, binding or condition")
        if fmt == "biblio" and not f.get("author"):
            add(item, "warning", "No author, which Biblio lists as a required field")
        if fmt == "homebase":
            if not f.get("description"):
                add(item, "warning", "No description, which AbeBooks requires")
            if f.get("year") and not re.fullmatch(r"\d{4}", f["year"]):
                add(item, "warning", "AbeBooks accepts only a 4-digit year")
            if any("?" in to_1252(str(v)) and "?" not in str(v) for v in f.values()):
                add(item, "warning", "Some characters cannot be stored by HomeBase and become ?")
        for k, limit in LIMITS.items():
            if len(f.get(k, "")) > limit:
                add(item, "warning", f"{k.capitalize()} is longer than {limit} characters")
    return out


def export(items, fmt, options=None):
    """Return the finished file as bytes."""
    columns = FORMATS[fmt]["columns"]
    rows = [[row.get(k, "") if k else "" for _, k in columns]
            for row in (row_values(i, options or {}) for i in items)]
    header = [h for h, _ in columns]
    buf = io.StringIO(newline="")
    if fmt == "homebase":
        # HomeBase writes a bare header, quotes every value, and uses Windows-1252.
        # Its unnamed last column is a bare trailing comma rather than a quoted blank.
        lines = [",".join(header)]
        for r in rows:
            lines.append("".join('"' + to_1252(v).replace('"', '""') + '",' for v in r[:-1]))
        return ("\r\n".join(lines) + "\r\n").encode("cp1252")
    if fmt == "biblio":
        # Plain tabs without quoting; row_values has already removed tabs and newlines.
        buf.write("".join("\t".join(r) + "\r\n" for r in [header, *rows]))
        return buf.getvalue().encode("utf-8")
    csv.writer(buf, delimiter="\t" if fmt == "tsv" else ",", lineterminator="\r\n").writerows(
        [header, *rows])
    # The byte-order mark makes Excel read accents in a CSV correctly.
    return buf.getvalue().encode("utf-8-sig" if fmt == "csv" else "utf-8")
