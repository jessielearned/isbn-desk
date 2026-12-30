import json
import stat

import pytest

from isbndesk import config, providers
from isbndesk.app import create_app

ISBN = "9780140328721"


@pytest.fixture
def app():
    return create_app(start_worker=False)


@pytest.fixture
def c(app):
    return app.test_client()


@pytest.fixture
def batch(c):
    return c.post("/api/batches", json={"name": "Box 1"}).json["id"]


def items(c, batch):
    return c.get(f"/api/batches/{batch}/items").json


def test_full_workflow(app, c, batch, monkeypatch):
    monkeypatch.setitem(providers.SOURCES["openlibrary"], "fetch",
                        lambda i: {ISBN: {"title": "Fox", "authors": ["Roald Dahl"], "covers": []}})
    r = c.post(f"/api/batches/{batch}/items", json={"text": f"{ISBN}\n{ISBN}\n9780140328722"}).json
    assert len(r["added"]) == 2 and r["rejected"] == ["9780140328722"]
    first = r["added"][0]
    c.patch(f"/api/items/{first}", json={"title": "My title"})  # typed before the lookup finishes
    assert app.worker.step() and not app.worker.step()
    got = items(c, batch)
    assert [i["fields"]["title"] for i in got] == ["My title", "Fox"]
    assert [i["fields"]["sku"] for i in got] == ["N000001", "N000002"]
    assert got[1]["fields"]["author"] == "Dahl, Roald"

    assert c.post("/api/export", json={"batch": batch, "format": "homebase"}).status_code == 409
    c.post("/api/items/bulk", json={"ids": [first], "action": "set", "fields": {"price": "9", "sku": "X"}})
    r = c.post("/api/export", json={"batch": batch, "format": "homebase", "skip": True})
    assert r.status_code == 200 and r.headers["X-Item-Count"] == "1"
    assert b'"N000001"' in r.data and b"N000002" not in r.data
    assert "homebase" in items(c, batch)[0]["exported"]


def test_bulk_copy_retry_delete(app, c, batch):
    iid = c.post(f"/api/batches/{batch}/items", json={"text": ISBN}).json["added"][0]
    app.worker.step()
    assert items(c, batch)[0]["status"] == "missing"
    c.post("/api/items/bulk", json={"ids": [iid], "action": "copy"})
    assert len({i["fields"]["sku"] for i in items(c, batch)}) == 2
    c.post("/api/items/bulk", json={"ids": [iid], "action": "retry"})
    assert items(c, batch)[0]["status"] == "queued"
    c.post("/api/items/bulk", json={"ids": [iid], "action": "delete"})
    assert len(items(c, batch)) == 1
    c.delete(f"/api/batches/{batch}", json={})
    assert items(c, batch) == []


def test_unexpected_provider_failure_still_finishes_items(app, c, batch, monkeypatch):
    def boom(isbns):
        raise KeyError("x")
    monkeypatch.setitem(providers.SOURCES["openlibrary"], "fetch", boom)
    c.post(f"/api/batches/{batch}/items", json={"text": ISBN})
    app.worker.step()
    assert items(c, batch)[0]["status"] == "failed"


def test_keys_are_stored_privately_and_never_returned(c):
    c.put("/api/settings", json={"keys": {"google": "SECRET"}})
    r = c.get("/api/state")
    assert r.json["settings"]["keys"]["google"] == "saved" and b"SECRET" not in r.data
    path = config.data_dir() / "config.json"
    assert json.loads(path.read_text())["keys"]["google"] == "SECRET"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_other_websites_are_refused(c):
    assert c.get("/api/state", headers={"Host": "evil.example"}).status_code == 403
    assert c.post("/api/batches", json={}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.post("/api/batches", data="x", content_type="text/plain").status_code == 415


def test_bad_isbn_lookup(c):
    assert c.get("/api/lookup?isbn=123").status_code == 400


def test_defaults_fill_new_books_but_lookups_win(app, c, batch, monkeypatch):
    other = "9780306406157"
    monkeypatch.setitem(providers.SOURCES["openlibrary"], "fetch",
                        lambda i: {ISBN: {"title": "Fox", "binding": "Soft cover"}, other: {"title": "Codes"}})
    c.put("/api/settings", json={"defaults": {"condition": "Good", "jacket": "No Jacket",
                                              "binding": "Hardcover", "unknown": "x"}})
    assert "unknown" not in c.get("/api/state").json["settings"]["defaults"]
    c.post(f"/api/batches/{batch}/items", json={"text": f"{ISBN} {other}"})
    c.post(f"/api/batches/{batch}/items", json={"blank": True})
    app.worker.step()
    got = [i["fields"] for i in items(c, batch)]
    assert {(f["condition"], f["jacket"]) for f in got} == {("Good", "No Jacket")}
    assert [f["binding"] for f in got] == ["Soft cover", "Hardcover", "Hardcover"]


def test_removed_defaults_in_an_old_config_are_ignored(c, batch):
    path = config.data_dir() / "config.json"
    path.write_text(json.dumps({"defaults": {"signed": "Signed by Author(s)", "edition": "1st Edition",
                                             "printing": "1st Printing", "condition": "Good"}}))
    c.post(f"/api/batches/{batch}/items", json={"blank": True})
    fields = items(c, batch)[0]["fields"]
    assert fields["condition"] == "Good" and not {"signed", "edition", "printing"} & set(fields)
