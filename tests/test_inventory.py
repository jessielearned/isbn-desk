import pytest

from isbndesk import config, db, exporters, inventory
from isbndesk.app import create_app

ISBN = "9780140328721"


def export(*rows):
    """Build a file with the app's own HomeBase writer, which mirrors HomeBase's."""
    items = [{"id": n, "isbn": r.pop("isbn", ""), "covers": [], "status": "found", "fields": r}
             for n, r in enumerate(rows)]
    return exporters.export(items, "homebase").decode("cp1252")


@pytest.fixture
def c():
    return create_app(start_worker=False).test_client()


@pytest.fixture
def bid(c):
    return c.post("/api/batches", json={"name": "B"}).json["id"]


def get(c, bid):
    return c.get(f"/api/batches/{bid}/items").json


def test_load_match_and_clash(c, bid):
    a, b = c.post(f"/api/batches/{bid}/items", json={"text": f"{ISBN}\n9780306406157"}).json["added"]
    for i in (a, b):
        c.patch(f"/api/items/{i}", json={"title": "T", "price": "5"})
    text = export({"sku": "n000001", "title": "Other, \"book\"", "price": "9"},
                  {"sku": "X1", "isbn": "0-14-032872-6", "title": "Fox", "price": "12", "condition": "Good"},
                  {"sku": "X2", "isbn": ISBN, "title": "Fox", "quantity": "0", "price": "20"})
    r = c.put("/api/inventory", json={"text": text}).json
    assert (r["count"], r["for_sale"]) == (3, 2)

    first, second = get(c, bid)
    assert [(s["sku"], s["sold"]) for s in first["stock"]] == [("X1", 0), ("X2", 1)]
    assert first["sku_owner"]["sku"] == "n000001" and not first["sku_same"]
    assert second["stock"] == [] and second["sku_owner"] is None

    db.finish(a, {"fields": {}, "sources": {}, "covers": [], "errors": {}})
    check = lambda f: c.post("/api/export/check", json={"batch": bid, "ids": [a], "format": f}).json["problems"]
    assert [p["level"] for p in check("homebase") if p["kind"] == "clash"] == ["error"]
    assert [p["level"] for p in check("biblio") if p["kind"] == "clash"] == ["warning"]
    assert any("already have this book for sale: X1" in p["text"] for p in check("homebase"))
    c.post("/api/items/bulk", json={"ids": [a], "action": "newid"})
    assert get(c, bid)[0]["fields"]["sku"] == "N000003"
    assert not [p for p in check("homebase") if p["kind"] == "clash"]

    c.delete("/api/inventory", json={})
    assert get(c, bid)[0]["stock"] == [] and c.get("/api/state").json["inventory"] is None


def test_new_ids_skip_inventory_and_other_batches(c, bid):
    c.put("/api/inventory", json={"text": export({"sku": "000001", "title": "a"}, {"sku": "000002", "title": "b"})})
    config.update({"sku_prefix": "", "sku_next": 1})
    assert db.take_sku() == "000003"
    iid = c.post(f"/api/batches/{bid}/items", json={"blank": True}).json["added"][0]
    c.patch(f"/api/items/{iid}", json={"sku": "000005"})
    assert db.take_sku() == "000006"


def test_a_book_already_imported_is_a_warning_not_a_clash(c, bid):
    c.post(f"/api/batches/{bid}/items", json={"text": ISBN})
    c.put("/api/inventory", json={"text": export({"sku": "N000001", "isbn": ISBN, "title": "Fox"})})
    item = get(c, bid)[0]
    assert not item["sku_same"]  # never exported, so this is a second copy with a taken ID
    assert [p["level"] for p in exporters.check([item], "homebase") if p["kind"] == "clash"] == ["error"]
    with db.connect() as con:
        con.execute("UPDATE items SET exported='{\"homebase\": \"2026-01-01T00:00\"}'")
    item = get(c, bid)[0]
    assert item["sku_same"]
    texts = [p for p in exporters.check([item], "homebase") if "HomeBase" in p["text"]]
    assert len(texts) == 1 and texts[0]["level"] == "warning" and "Already in HomeBase" in texts[0]["text"]
    assert not [p for p in exporters.check([item], "homebase") if "for sale" in p["text"]]


def test_books_without_isbn_match_on_title(c, bid):
    iid = c.post(f"/api/batches/{bid}/items", json={"blank": True}).json["added"][0]
    c.put("/api/inventory", json={"text": export({"sku": "Z", "title": "The Old Diary: A Life"}, {"sku": "Y", "title": ""})})
    assert get(c, bid)[0]["stock"] == []
    c.patch(f"/api/items/{iid}", json={"title": "Old diary"})
    assert [s["sku"] for s in get(c, bid)[0]["stock"]] == ["Z"]


def test_bad_file_keeps_the_old_inventory(c):
    c.put("/api/inventory", json={"text": "Book ID\tTitle\r\n1\tTabbed\r\n"})
    for bad in ("", "name,price\nx,1\n", "Book ID,Title\n"):
        assert c.put("/api/inventory", json={"text": bad}).status_code == 400
    assert inventory.summary()["count"] == 1
