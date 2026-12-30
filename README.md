# ISBN Desk

A web app you run on your own computer to look up books by ISBN, prepare listings in batches, and export files for bulk upload. It is built on [isbnlib](https://github.com/xlcnd/isbnlib) and [isbntools](https://github.com/xlcnd/isbntools).

- Scan, type, paste or load a file of ISBNs. ISBN-10s, hyphens and surrounding text are handled, and check digits are verified.
- Look up one ISBN without saving it, or find a book by title or author.
- Metadata from several sources, merged in the order you choose. You can pick a different source's value for any field.
- Cover thumbnails in three sizes, with a large version of each.
- Choose default values for new books, such as condition and jacket condition.
- Set condition, price, location and other fields for many books at once.
- Export for HomeBase (AbeBooks), Biblio, CSV or TSV, with a check for missing prices, duplicate IDs and similar problems first.

## Install and run

Needs Python 3.10 or newer.

```sh
git clone <this repository's URL>
cd isbn-desk
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/isbn-desk
```

On Windows, use `.venv\Scripts\pip` and `.venv\Scripts\isbn-desk`.

The app opens at <http://localhost:5057>. Options: `--port 8080`, `--no-browser`. It only accepts connections from the computer it runs on.

## Metadata sources

| Source | API key | Notes |
| --- | --- | --- |
| Open Library | No | Up to 20 ISBNs per request |
| Library of Congress | No | Through `isbnlib-loc` |
| Wikipedia citations | No | Through isbnlib. Off by default because it is often unavailable |
| Google Books | Yes, free | Requests without a key are now refused with a zero quota |
| ISBNdb | Yes, paid | |

Add keys under **Sources and settings**, or set `GOOGLE_BOOKS_API_KEY` and `ISBNDB_API_KEY` in the environment. A source without its key is skipped.

## Where your data lives

Batches, settings and keys are stored in `~/.local/share/isbn-desk`, outside this repository. Set `ISBN_DESK_DATA` to use another folder. Keys are saved in plain text in `config.json`, readable only by your user account on Linux and macOS. The browser is never sent a saved key.

## Exporting

### HomeBase, for AbeBooks

The file has the same columns, quoting and Windows-1252 encoding as HomeBase 3's own CSV listings export. In HomeBase, choose **File > Import**, then the option to import from a different file type. Then send the listings to AbeBooks from HomeBase as usual.

- **Back up HomeBase and try one or two books first.**
- Item IDs start at `N000001`. Choose a prefix HomeBase does not already use, because importing an existing ID could change that listing.
- HomeBase's CSV has no image column, so photos are not included.
- Terms missing from your HomeBase lists, such as Near Fine or Mass Market Paperback, may need to be added under **Tools > Manage Lookup Lists**.

### Biblio

Biblio has no fixed template. It reads a tab-delimited file whose header line names the columns. This export uses the spelling in [Biblio's sample file and field list](https://help.biblio.co.uk/en/support/solutions/articles/70000344401). True/false columns use `1` for true, and weights are in pounds.

- Biblio says a new file layout takes about 24 hours to set up the first time.
- The file is UTF-8. Biblio does not document an encoding, so check accented characters after your first upload.

### CSV and TSV

Every field, including both cover links.

## Cover images

Covers load from the source's website. They may be under copyright, and a stock cover may not match your copy. They are left out of Biblio exports unless you turn them on. Links to your own photos are always used first.

## Tests

```sh
.venv/bin/pip install -e '.[test]'
.venv/bin/pytest
```
