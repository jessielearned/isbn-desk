"""A copy of the seller's HomeBase listings, used to spot clashes and duplicates."""
import csv
import io
import re
import time

from isbntools.app import get_canonical_isbn, to_isbn13

from . import db, exporters

COLUMNS = {"Book ID": "sku", "ISBN": "isbn", "Title": "title", "Author": "author",
           "Book Condition": "condition", "Price": "price", "Quantity": "quantity",
           "Status": "status", "Inventory Location": "location"}


class InventoryError(Exception):
    """A message that can be shown to the user."""


def title_key(title):
    """Compare titles without case, punctuation, subtitle or a leading article."""
    t = re.split(r"[:;(]", title or "")[0].lower()
    return re.sub(r"^(the|a|an) ", "", re.sub(r"[\W_]+", " ", t).strip())


def parse(text):
    text = text.lstrip("\ufeff")
    head = text.split("\n", 1)[0]
    csv.field_size_limit(10_000_000)
    rows = csv.reader(io.StringIO(text, newline=""), delimiter="\t" if "\t" in head else ",")
    names = {k.lower(): v for k, v in COLUMNS.items()}
    fields = [names.get(h.strip().lower()) for h in next(rows, [])]
    if "sku" not in fields or "title" not in fields:
        raise InventoryError("This is not a HomeBase listings export. It needs Book ID and Title columns.")
    out = {}
    for row in rows:
        r = {f: v.strip() for f, v in zip(fields, row) if f}
        if not r.get("sku") or r["sku"].lower() in out:
            continue
        isbn = get_canonical_isbn(r.get("isbn", "")) if r.get("isbn") else None
        sold = r.get("status", "").lower() == "sold out" or r.get("quantity") == "0"
        out[r["sku"].lower()] = {
            "sku": r["sku"], "isbn": (to_isbn13(isbn) or "") if isbn else "",
            "title": r.get("title", ""), "title_key": title_key(r.get("title")),
            "author": r.get("author", ""), "condition": r.get("condition", ""),
            "price": exporters.money(r.get("price")) or "", "location": r.get("location", ""),
            "quantity": r.get("quantity") or "1", "sold": int(sold)}
    if not out:
        raise InventoryError("That file has no listings in it.")
    return list(out.values())


def load(text):
    """Replace the stored inventory in one step, so a bad file leaves the old one alone."""
    rows = parse(text)
    with db.connect() as c:
        c.execute("DELETE FROM stock")
        c.executemany("INSERT INTO stock VALUES(:sku,:isbn,:title,:title_key,:author,:condition,"
                      ":price,:location,:quantity,:sold)", rows)
        c.execute("INSERT OR REPLACE INTO meta VALUES('inventory_at',?)", (time.time(),))
        c.execute("UPDATE items SET rev=rev+1")
    return summary()


def clear():
    with db.connect() as c:
        c.execute("DELETE FROM stock")
        c.execute("DELETE FROM meta WHERE key='inventory_at'")
        c.execute("UPDATE items SET rev=rev+1")


def summary():
    with db.connect() as c:
        at = c.execute("SELECT value FROM meta WHERE key='inventory_at'").fetchone()
        n, sold = c.execute("SELECT COUNT(*), COALESCE(SUM(sold),0) FROM stock").fetchone()
    return {"at": at["value"], "count": n, "for_sale": n - sold} if at else None


def annotate(items):
    """Add "stock" (same book) and "sku_owner" (listing already using the ID) to each item."""
    with db.connect() as c:
        for i in items:
            f = i["fields"]
            if i["isbn"]:
                where, value = "isbn=?", i["isbn"]
            else:
                where, value = "title_key=?", title_key(f.get("title"))
            i["stock"] = [dict(r) for r in c.execute(
                f"SELECT * FROM stock WHERE {where} ORDER BY sold, sku LIMIT 12", (value,))] if value else []
            owner = c.execute("SELECT * FROM stock WHERE sku=? COLLATE NOCASE", (f.get("sku", ""),)).fetchone()
            i["sku_owner"] = dict(owner) if owner else None
            # Only a book exported from here can be the listing itself. Otherwise a second
            # copy that happens to share the ID would overwrite the first one.
            i["sku_same"] = (bool(owner) and "homebase" in i["exported"]
                             and any(s["sku"] == owner["sku"] for s in i["stock"]))
    return items
