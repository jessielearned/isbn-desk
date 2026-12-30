import pytest

from isbndesk import config, db
from isbndesk.app import create_app


@pytest.mark.parametrize("text,want", [
    ("", "Light wear."), ("Signed", "Signed. Light wear."), ("Nice! ", "Nice! Light wear."),
    ("Clean. light wear.", "Clean. light wear."), ("Light wear", "Light wear"),
    ("Light wear to edges.", "Light wear to edges. Light wear.")])
def test_add_phrase(text, want):
    assert db.add_phrase(text, "Light wear") == want


def test_phrases_with_punctuation_are_matched_literally():
    once = db.add_phrase("", "Ex-library (stamps, labels)")
    assert db.add_phrase(once, "Ex-library (stamps, labels)") == once


def test_bulk_describe_and_saved_phrases():
    c = create_app(start_worker=False).test_client()
    bid = c.post("/api/batches", json={"name": "B"}).json["id"]
    ids = [c.post(f"/api/batches/{bid}/items", json={"blank": True}).json["added"][0] for _ in range(2)]
    c.patch(f"/api/items/{ids[0]}", json={"description": "Hinge cracked"})
    c.post("/api/items/bulk", json={"ids": ids, "action": "describe", "phrases": ["Hinge cracked", "Light foxing"]})
    got = [i["fields"]["description"] for i in c.get(f"/api/batches/{bid}/items").json]
    assert got == ["Hinge cracked. Light foxing.", "Hinge cracked. Light foxing."]

    assert c.get("/api/state").json["settings"]["phrases"] == config.PHRASES
    c.put("/api/settings", json={"phrases": [
        {"group": " Mine ", "phrases": ["Nice  copy.", "", "nice copy"]}, {"group": "Gone", "phrases": [""]}]})
    assert c.get("/api/state").json["settings"]["phrases"] == [{"group": "Mine", "phrases": ["Nice copy"]}]
