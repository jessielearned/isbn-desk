import io
import urllib.error

import pytest

from isbndesk import config, db, lookup, providers

ISBN = "9780140328721"


def test_extract_mixed_input():
    good, bad = lookup.extract("ISBN 978-0-14-032872-1\n0140328726, 9780306406157\n9780140328722\nhello")
    assert good == [ISBN, ISBN, "9780306406157"]
    assert bad == ["9780140328722"]


def test_extract_same_line_and_x_check_digit():
    good, _ = lookup.extract("9780140328721 9780306406157\n080442957X")
    assert good == [ISBN, "9780306406157", "9780804429573"]


@pytest.mark.parametrize("name,want", [
    ("Roald Dahl", "Dahl, Roald"), ("Dahl, Roald", "Dahl, Roald"), ("Plato", "Plato"),
    ("Martin Luther King Jr.", "King, Martin Luther, Jr."), ("Time-Life Books", "Time-Life Books")])
def test_last_first(name, want):
    assert lookup.last_first(name) == want


def test_first_edition_is_never_claimed_automatically():
    assert "edition" not in lookup.normalise({"edition_note": "1st ed."}, True)
    assert lookup.normalise({"edition_note": "3rd ed."}, True)["edition"] == "3rd Edition"


def test_merge_uses_priority_and_survives_a_failing_source(monkeypatch):
    db.init()
    config.update({"keys": {"google": "k"}})

    def broken(isbns):
        raise providers.SourceError("rate limit")
    monkeypatch.setitem(providers.SOURCES["google"], "fetch", broken)
    monkeypatch.setitem(providers.SOURCES["openlibrary"], "fetch",
                        lambda i: {ISBN: {"title": "OL", "covers": [{"thumb": "t", "large": "l"}]}})
    monkeypatch.setitem(providers.SOURCES["loc"], "fetch",
                        lambda i: {ISBN: {"title": "LoC", "publisher": "Puffin"}})
    r = lookup.lookup_many([ISBN])[ISBN]
    assert r["fields"] == {"title": "OL", "publisher": "Puffin"}
    assert r["errors"] == {"google": "rate limit"} and r["covers"][0]["source"] == "openlibrary"


def test_keyed_sources_are_skipped_without_a_key():
    assert lookup.active_sources(config.load()) == ["openlibrary", "loc"]


def test_parsers():
    ol = providers.parse_openlibrary({
        "title": "T", "subtitle": "S", "authors": [{"name": "A B"}], "publish_date": "October 1, 1988",
        "physical_format": "Mass Market Paperback", "weight": "8 ounces", "covers": [5, -1],
        "languages": [{"key": "/languages/eng"}], "contributions": ["Tony Ross (Illustrator)"]})
    assert (ol["title"], ol["year"], ol["binding"], ol["weight"], ol["language"], ol["illustrator"]) == \
        ("T: S", "1988", "Mass Market Paperback", "0.50", "English", "Tony Ross")
    assert len(ol["covers"]) == 1 and ol["covers"][0]["large"].endswith("/5-L.jpg")
    g = providers.parse_google({"volumeInfo": {"title": "G", "description": "<p>a<br>b</p>",
                                               "imageLinks": {"thumbnail": "http://b/c?id=1&edge=curl"}}})
    assert g["synopsis"] == "a b" and g["covers"][0]["thumb"] == "https://b/c?id=1"
    d = providers.parse_isbndb({"title": "D", "image": "i", "image_original": "o", "binding": "Paperback",
                                "dimensions_structured": {"weight": {"unit": "pounds", "value": 1.5}}})
    assert (d["binding"], d["weight"], d["covers"]) == ("Soft cover", "1.50", [{"thumb": "i", "large": "o"}])


def test_http_errors_never_reveal_the_key(monkeypatch):
    def fail(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 403, "no", {}, io.BytesIO())
    monkeypatch.setattr("urllib.request.urlopen", fail)
    with pytest.raises(providers.SourceError) as e:
        providers.get_json("https://example.org/?key=SECRET")
    assert "SECRET" not in str(e.value) and "403" in str(e.value)


def test_openlibrary_takes_missing_authors_from_the_work(monkeypatch):
    def fake(url, headers=None):
        if "jscmd=details" in url:
            return {"ISBN:" + ISBN: {"details": {"title": "1984"}}}
        return {"ISBN:" + ISBN: {"authors": [{"name": "George Orwell"}]}}
    monkeypatch.setattr(providers, "get_json", fake)
    monkeypatch.setattr(providers._ol, "gap", 0)
    assert providers.openlibrary([ISBN])[ISBN]["authors"] == ["George Orwell"]
