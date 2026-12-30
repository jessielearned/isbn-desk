import pytest

from isbndesk import providers


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Every test gets its own data folder, no real keys and no network."""
    monkeypatch.setenv("ISBN_DESK_DATA", str(tmp_path))
    monkeypatch.delenv("GOOGLE_BOOKS_API_KEY", raising=False)
    monkeypatch.delenv("ISBNDB_API_KEY", raising=False)

    def blocked(*a, **k):
        raise AssertionError("tests must not use the network")
    monkeypatch.setattr("urllib.request.urlopen", blocked)
    for source in providers.SOURCES.values():
        monkeypatch.setitem(source, "fetch", lambda isbns: {})
