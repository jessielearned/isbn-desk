import csv
import io

import pytest

from isbndesk import exporters

HOMEBASE_HEADER = (
    "Book ID,ISBN,Listing Type,Title,Author,Illustrator,Keywords,Book Condition,Jacket Condition,"
    "Binding Type,Language,Signature Type,Edition,Printing,Volume,Publisher,Publisher Year,"
    "Publisher Place,Size,Weight,Weight Units,Page Count,Inventory Location,Quantity,Status,Price,"
    "Cost,Description,Synopsis,Private Notes,Categories,Catalogs,")


def book(**fields):
    base = {"sku": "N000001", "title": "A Book", "author": "Doe, Jane", "price": "12.5",
            "condition": "Good", "binding": "Hardcover", "description": "Clean copy", "quantity": "1"}
    return {"id": 1, "isbn": "9780140328721", "status": "found", "covers": [], "exported": {},
            "fields": {**base, **fields}}


def rows(data, enc, delimiter=","):
    return list(csv.DictReader(io.StringIO(data.decode(enc), newline=""), delimiter=delimiter))


def test_homebase_matches_native_layout():
    data = exporters.export([book(title='Say "Hi", café', weight="1.25", edition="1st Edition")], "homebase")
    head, line, end = data.split(b"\r\n")
    assert head.decode() == HOMEBASE_HEADER and end == b""
    assert line.startswith(b'"N000001","9780140328721","Book","Say ""Hi"", caf\xe9"')
    assert line.endswith(b'"Clean copy","","","","",')
    r = rows(data, "cp1252")[0]
    assert (r["Price"], r["Status"], r["Weight Units"], r["Edition"]) == ("12.50", "For Sale", "lb", "1st Edition")


def test_homebase_transliterates_what_1252_lacks():
    r = rows(exporters.export([book(author="Dvořák, Ōe")], "homebase"), "cp1252")[0]
    assert r["Author"] == "Dvorák, Oe"


def test_biblio_layout_and_flags():
    data = exporters.export([book(edition="1st Edition", signed="Signed by Author(s)",
                                  description="Tab\there\nand line")], "biblio").decode()
    lines = data.split("\r\n")
    head, vals = lines[0].split("\t"), lines[1].split("\t")
    assert head[:8] == ["Book ID", "Status (A=add)", "Price", "Author", "Title", "Condition",
                        "First Edition (1=True)", "Format"]
    r = dict(zip(head, vals, strict=True))
    assert (r["Status (A=add)"], r["First Edition (1=True)"], r["Signed (1=True)"]) == ("A", "1", "1")
    assert r["Description"] == "Tab here and line"


def test_biblio_falls_back_to_basic_description_and_marks_sold():
    data = exporters.export([book(description="", quantity="0")], "biblio").decode().split("\r\n")
    r = dict(zip(data[0].split("\t"), data[1].split("\t")))
    assert r["Description"] == "Hardcover. Good." and r["Status (A=add)"] == "delete"


def test_images_prefer_own_photos_and_stock_is_opt_in():
    item = book()
    item["covers"] = [{"thumb": "https://x/t.jpg", "large": "https://x/l.jpg"}]
    get = lambda opts: rows(exporters.export([item], "csv", opts), "utf-8-sig")[0]["image"]
    assert get({}) == "" and get({"stock_covers": True}) == "https://x/l.jpg"
    item["fields"]["photos"] = "https://me/1.jpg\nhttps://me/2.jpg"
    assert get({"stock_covers": True}) == "https://me/1.jpg https://me/2.jpg"


@pytest.mark.parametrize("fmt,enc,sep", [("csv", "utf-8-sig", ","), ("tsv", "utf-8", "\t")])
def test_plain_formats_round_trip(fmt, enc, sep):
    r = rows(exporters.export([book(title='東京, "x"')], fmt), enc, sep)[0]
    assert r["title"] == '東京, "x"' and r["isbn"] == "9780140328721"


@pytest.mark.parametrize("raw,want", [("$1,234.5", "1234.50"), ("", ""), ("5", "5.00"),
                                      ("12,50", None), ("abc", None), ("-3", None), ("1.234", None)])
def test_money(raw, want):
    assert exporters.money(raw) == want


def test_check_flags_blocking_problems():
    a, b = book(), book(price="", title="")
    b["id"] = 2
    errors = {(p["id"], p["text"]) for p in exporters.check([a, b], "homebase") if p["level"] == "error"}
    assert errors == {(2, "Item ID N000001 is used more than once"), (2, "No title"), (2, "No price")}
    assert exporters.check([book()], "homebase") == exporters.check([book()], "biblio") == []


def test_plain_export_allows_unpriced_books():
    assert exporters.check([book(price="", sku="")], "csv") == []
