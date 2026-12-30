"""SQLite storage. An item's listing fields are one JSON object."""
import json
import re
import sqlite3
import time
from contextlib import contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS batches(id INTEGER PRIMARY KEY, name TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS items(
  id INTEGER PRIMARY KEY, batch_id INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
  isbn TEXT NOT NULL, status TEXT NOT NULL, fields TEXT NOT NULL,
  sources TEXT NOT NULL DEFAULT '{}', covers TEXT NOT NULL DEFAULT '[]',
  errors TEXT NOT NULL DEFAULT '{}', rev INTEGER NOT NULL DEFAULT 1, exported TEXT NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS items_batch ON items(batch_id);
CREATE TABLE IF NOT EXISTS photos(
  id INTEGER PRIMARY KEY AUTOINCREMENT, item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  pos INTEGER NOT NULL, rotate INTEGER NOT NULL, crop TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS photos_item ON photos(item_id);
CREATE TABLE IF NOT EXISTS stock(sku TEXT PRIMARY KEY COLLATE NOCASE, isbn TEXT, title TEXT, title_key TEXT,
  author TEXT, condition TEXT, price TEXT, location TEXT, quantity TEXT, sold INTEGER);
CREATE INDEX IF NOT EXISTS stock_isbn ON stock(isbn);
CREATE INDEX IF NOT EXISTS stock_title ON stock(title_key);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value REAL);
CREATE TABLE IF NOT EXISTS cache(source TEXT, isbn TEXT, at REAL, record TEXT, PRIMARY KEY(source, isbn));
"""
FIELDS = ("sku", "title", "author", "illustrator", "publisher", "place", "year", "binding",
          "condition", "jacket", "edition", "printing", "signed", "volume", "language", "pages",
          "size", "weight", "keywords", "catalog", "description", "synopsis", "notes", "quantity",
          "price", "cost", "location", "type", "photos", "cover")
CACHE_SECONDS = 30 * 86400
JSON_COLS = ("fields", "sources", "covers", "errors", "exported")


@contextmanager
def connect():
    con = sqlite3.connect(config.data_dir() / "library.sqlite", timeout=20, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    try:
        con.execute("BEGIN IMMEDIATE")
        yield con
        con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def init():
    con = sqlite3.connect(config.data_dir() / "library.sqlite")
    con.executescript("PRAGMA journal_mode=WAL;" + SCHEMA)
    # Work interrupted by a shutdown goes back in the queue.
    con.execute("UPDATE items SET status='queued', rev=rev+1 WHERE status='looking'")
    con.commit()
    con.close()


def as_item(row):
    d = dict(row)
    for k in JSON_COLS:
        d[k] = json.loads(d[k])
    return d


def batches():
    with connect() as c:
        return [dict(r) for r in c.execute(
            "SELECT b.id, b.name, COUNT(i.id) AS count, "
            "COALESCE(SUM(i.status IN ('queued','looking')),0) AS waiting "
            "FROM batches b LEFT JOIN items i ON i.batch_id=b.id GROUP BY b.id ORDER BY b.id DESC")]


def items(batch_id, ids=None):
    with connect() as c:
        rows = c.execute("SELECT * FROM items WHERE batch_id=? ORDER BY id", (batch_id,)).fetchall()
        scans = {}
        for p in c.execute("SELECT p.id, p.item_id, p.rev FROM photos p JOIN items i ON i.id=p.item_id "
                           "WHERE i.batch_id=? ORDER BY p.pos", (batch_id,)):
            scans.setdefault(p["item_id"], []).append({"id": p["id"], "rev": p["rev"]})
    return [{**as_item(r), "scans": scans.get(r["id"], [])} for r in rows if ids is None or r["id"] in ids]


def add_item(batch_id, isbn, fields, status):
    with connect() as c:
        return c.execute("INSERT INTO items(batch_id,isbn,status,fields) VALUES(?,?,?,?)",
                         (batch_id, isbn, status, json.dumps(fields))).lastrowid


def clean(changes):
    return {k: str(v if v is not None else "").strip() for k, v in changes.items() if k in FIELDS}


def update_fields(ids, changes):
    changes = clean(changes)
    with connect() as c:
        for i in ids:
            row = c.execute("SELECT fields FROM items WHERE id=?", (i,)).fetchone()
            if row:
                c.execute("UPDATE items SET fields=?, rev=rev+1 WHERE id=?",
                          (json.dumps({**json.loads(row["fields"]), **changes}), i))


def add_phrase(text, phrase):
    """Append a phrase as its own sentence unless the text already has that sentence."""
    text = text.rstrip()
    if re.search(rf"(^|[.!?]\s+|\n\s*){re.escape(phrase)}([.!?]+(?=\s|$)|$)", text, re.I):
        return text
    if text and text[-1] not in ".!?":
        text += "."
    return f"{text} {phrase}{'' if phrase[-1] in '.!?' else '.'}".strip()


def describe(ids, phrases):
    with connect() as c:
        for i in ids:
            row = c.execute("SELECT fields FROM items WHERE id=?", (i,)).fetchone()
            if row:
                fields = json.loads(row["fields"])
                for p in phrases:
                    fields["description"] = add_phrase(fields.get("description", ""), p)
                c.execute("UPDATE items SET fields=?, rev=rev+1 WHERE id=?", (json.dumps(fields), i))


def take_sku():
    """Next free item ID, skipping any used in HomeBase or in another batch."""
    with config.lock:
        cfg = config.load()
        number = cfg["sku_next"]
        with connect() as c:
            while True:
                sku = f"{cfg['sku_prefix']}{number:0{cfg['sku_width']}d}"
                number += 1
                if not c.execute("SELECT 1 FROM stock WHERE sku=? UNION ALL SELECT 1 FROM items "
                                 "WHERE json_extract(fields,'$.sku')=? COLLATE NOCASE", (sku, sku)).fetchone():
                    break
        cfg["sku_next"] = number
        config.save(cfg)
        return sku


def claim(limit):
    with connect() as c:
        rows = c.execute("SELECT id, isbn FROM items WHERE status='queued' ORDER BY id LIMIT ?",
                         (limit,)).fetchall()
        c.executemany("UPDATE items SET status='looking', rev=rev+1 WHERE id=?",
                      [(r["id"],) for r in rows])
    return [(r["id"], r["isbn"]) for r in rows]


def finish(item_id, result, defaults=None):
    """Store a lookup. Typed values are kept; blanks get looked-up values, then defaults."""
    with connect() as c:
        row = c.execute("SELECT fields FROM items WHERE id=?", (item_id,)).fetchone()
        if not row:
            return
        fields = json.loads(row["fields"])
        for k, v in [*result["fields"].items(), *(defaults or {}).items()]:
            if not fields.get(k):
                fields[k] = v
        status = "found" if result["sources"] else "failed" if result["errors"] else "missing"
        c.execute("UPDATE items SET fields=?,sources=?,covers=?,errors=?,status=?,rev=rev+1 WHERE id=?",
                  (json.dumps(fields), json.dumps(result["sources"]), json.dumps(result["covers"]),
                   json.dumps(result["errors"]), status, item_id))


def cache_get(source, isbns):
    if not isbns:
        return {}
    with connect() as c:
        marks = ",".join("?" * len(isbns))
        rows = c.execute(f"SELECT isbn, record FROM cache WHERE source=? AND at>? AND isbn IN ({marks})",
                         (source, time.time() - CACHE_SECONDS, *isbns)).fetchall()
    return {r["isbn"]: json.loads(r["record"]) for r in rows}


def cache_put(source, records):
    with connect() as c:
        c.executemany("INSERT OR REPLACE INTO cache VALUES(?,?,?,?)",
                      [(source, i, time.time(), json.dumps(r)) for i, r in records.items()])
