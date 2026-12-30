"""HTTP API and the background lookup worker."""
import csv
import json
import sqlite3
import tempfile
import threading
import time
from datetime import datetime
from urllib.parse import urlsplit

from flask import Flask, Response, abort, jsonify, request, send_file

from . import config, db, exporters, inventory, lookup, photos, providers, scanners

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
CHUNK = 20
MAX_ADD = 2000


def new_book_defaults():
    return {k: v for k, v in config.load()["defaults"].items() if v}


class Worker:
    def __init__(self):
        self.wake = threading.Event()

    def start(self):
        threading.Thread(target=self.run, daemon=True, name="lookup").start()

    def run(self):
        while True:
            try:
                if self.step():
                    continue
            except Exception as e:
                print(f"Lookup worker error: {type(e).__name__}")
                time.sleep(2)
            self.wake.wait(30)
            self.wake.clear()

    def step(self):
        todo = db.claim(CHUNK)
        if not todo:
            return False
        try:
            results = lookup.lookup_many([isbn for _, isbn in todo])
        except Exception:
            results = {}
        failed = {"fields": {}, "sources": {}, "covers": [], "errors": {"lookup": "failed unexpectedly"}}
        defaults = {k: v for k, v in new_book_defaults().items() if k in lookup.LOOKUP_FIELDS}
        for item_id, isbn in todo:
            db.finish(item_id, results.get(isbn, failed), defaults)
        return True


def create_app(start_worker=True):
    db.init()
    app = Flask(__name__, static_url_path="/static")
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024  # large inventories
    app.json.sort_keys = False  # keep formats and sources in their listed order
    worker = Worker()
    if start_worker:
        worker.start()

    @app.before_request
    def local_only():
        # Other websites must not be able to reach this server through the browser.
        if urlsplit("//" + request.host).hostname not in LOCAL_HOSTS:
            abort(403)
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("Origin")
            if origin and urlsplit(origin).netloc != request.host:
                abort(403)
            if not request.is_json:
                abort(415)

    @app.after_request
    def headers(r):
        r.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' https: data:; frame-ancestors 'none'")
        r.headers["Referrer-Policy"] = "no-referrer"
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Cache-Control"] = "no-store"
        return r

    @app.errorhandler(ValueError)
    @app.errorhandler(TypeError)
    def bad_value(_):
        return jsonify(error="That request was not understood."), 400

    def body():
        data = request.get_json()
        if not isinstance(data, dict):
            abort(400)
        return data

    @app.get("/")
    def index():
        return app.send_static_file("index.html")

    @app.get("/api/state")
    def state():
        return jsonify(
            batches=db.batches(), inventory=inventory.summary(), settings=config.public(), standard_phrases=config.PHRASES, vocab=exporters.VOCAB,
            formats={k: v["name"] for k, v in exporters.FORMATS.items()},
            sources={k: {n: v[n] for n in ("name", "needs_key", "about", "url")}
                     for k, v in providers.SOURCES.items()})

    @app.put("/api/settings")
    def settings():
        config.update(body())
        return jsonify(config.public())

    @app.post("/api/batches")
    def new_batch():
        name = str(body().get("name") or "").strip()[:80] or datetime.now().strftime("Batch %Y-%m-%d")
        with db.connect() as c:
            bid = c.execute("INSERT INTO batches(name,created) VALUES(?,?)", (name, time.time())).lastrowid
        return jsonify(id=bid, name=name)

    @app.patch("/api/batches/<int:bid>")
    def rename_batch(bid):
        name = str(body().get("name") or "").strip()[:80]
        if name:
            with db.connect() as c:
                c.execute("UPDATE batches SET name=? WHERE id=?", (name, bid))
        return jsonify(ok=True)

    @app.delete("/api/batches/<int:bid>")
    def delete_batch(bid):
        with db.connect() as c:
            gone = [r["id"] for r in c.execute("SELECT p.id FROM photos p JOIN items i ON i.id=p.item_id "
                                               "WHERE i.batch_id=?", (bid,))]
            c.execute("DELETE FROM batches WHERE id=?", (bid,))
        photos.delete_files(gone)
        return jsonify(ok=True)

    @app.get("/api/batches/<int:bid>/items")
    def items(bid):
        return jsonify(inventory.annotate(db.items(bid)))

    @app.post("/api/batches/<int:bid>/items")
    def add(bid):
        data = body()
        if bid not in [b["id"] for b in db.batches()]:
            abort(404)
        defaults = new_book_defaults()
        if data.get("blank"):
            iid = db.add_item(bid, "", {**defaults, "sku": db.take_sku()}, "manual")
            return jsonify(added=[iid], rejected=[])
        good, bad = lookup.extract(str(data.get("text") or ""))
        if len(good) > MAX_ADD:
            return jsonify(error=f"Add at most {MAX_ADD} ISBNs at a time."), 400
        # Defaults a lookup might also supply, such as binding, wait until it has finished.
        defaults = {k: v for k, v in defaults.items() if k not in lookup.LOOKUP_FIELDS}
        added = [db.add_item(bid, i, {**defaults, "sku": db.take_sku()}, "queued") for i in good]
        worker.wake.set()
        return jsonify(added=added, rejected=bad)

    @app.patch("/api/items/<int:iid>")
    def edit(iid):
        db.update_fields([iid], body())
        return jsonify(ok=True)

    @app.post("/api/items/bulk")
    def bulk():
        data = body()
        ids = [int(i) for i in data.get("ids") or []]
        action = data.get("action")
        if action == "set":
            changes = dict(data.get("fields") or {})
            changes.pop("sku", None)  # item IDs must stay unique
            db.update_fields(ids, changes)
        elif action == "describe":
            db.describe(ids, [p for p in (str(x).strip() for x in data.get("phrases") or []) if p])
        elif action == "newid":
            for i in ids:
                db.update_fields([i], {"sku": db.take_sku()})
        elif action == "delete":
            with db.connect() as c:
                gone = [r["id"] for i in ids for r in c.execute("SELECT id FROM photos WHERE item_id=?", (i,))]
                c.executemany("DELETE FROM items WHERE id=?", [(i,) for i in ids])
            photos.delete_files(gone)
        elif action == "retry":
            with db.connect() as c:
                rows = [c.execute("SELECT id,isbn FROM items WHERE id=?", (i,)).fetchone() for i in ids]
                rows = [r for r in rows if r and r["isbn"]]
                c.executemany("DELETE FROM cache WHERE isbn=?", [(r["isbn"],) for r in rows])
                c.executemany("UPDATE items SET status='queued', rev=rev+1 WHERE id=?",
                              [(r["id"],) for r in rows])
            worker.wake.set()
        elif action == "copy":
            for i in ids:
                with db.connect() as c:
                    row = c.execute("SELECT * FROM items WHERE id=?", (i,)).fetchone()
                if row:
                    fields = {**json.loads(row["fields"]), "sku": db.take_sku()}
                    status = "queued" if row["status"] == "looking" else row["status"]
                    with db.connect() as c:
                        c.execute("INSERT INTO items(batch_id,isbn,status,fields,sources,covers,errors) "
                                  "VALUES(?,?,?,?,?,?,?)",
                                  (row["batch_id"], row["isbn"], status, json.dumps(fields),
                                   row["sources"], row["covers"], row["errors"]))
            worker.wake.set()
        else:
            abort(400)
        return jsonify(ok=True)

    @app.put("/api/inventory")
    def load_inventory():
        try:
            return jsonify(inventory.load(str(body().get("text") or "")))
        except (inventory.InventoryError, csv.Error) as e:
            known = isinstance(e, inventory.InventoryError)
            return jsonify(error=str(e) if known else "That file could not be read as a listings export."), 400

    @app.delete("/api/inventory")
    def clear_inventory():
        inventory.clear()
        return jsonify(ok=True)

    @app.get("/api/lookup")
    def one():
        good, _ = lookup.extract(request.args.get("isbn", ""))
        if not good:
            return jsonify(error="That is not a valid ISBN. Check the digits and try again."), 400
        result = lookup.lookup_many(good[:1])[good[0]]
        return jsonify(isbn=good[0], **lookup.describe(good[0]), **result)

    @app.get("/api/search")
    def search():
        words = request.args.get("q", "").strip()
        if not words:
            return jsonify([])
        try:
            return jsonify(providers.search_titles(words[:200]))
        except providers.SourceError as e:
            return jsonify(error=f"Open Library search failed: {e}"), 502

    def chosen(data):
        ids = data.get("ids")
        fmt = data.get("format")
        if fmt not in exporters.FORMATS:
            abort(400)
        found = db.items(int(data["batch"]), {int(i) for i in ids} if ids else None)
        return inventory.annotate(found), fmt

    @app.post("/api/export/check")
    def export_check():
        found, fmt = chosen(body())
        return jsonify(count=len(found), problems=exporters.check(found, fmt),
                       inventory=inventory.summary())

    @app.post("/api/export")
    def export():
        data = body()
        found, fmt = chosen(data)
        problems = [p for p in exporters.check(found, fmt) if p["level"] == "error"]
        if data.get("skip"):  # leave out the books that have errors
            bad = {p["id"] for p in problems}
            found = [i for i in found if i["id"] not in bad]
            problems = []
        if problems or not found:
            return jsonify(error="Nothing to export." if not found else "Fix the errors first.",
                           problems=problems), 409
        payload = exporters.export(found, fmt, data.get("options") or {})
        stamp = datetime.now()
        with db.connect() as c:
            for i in found:
                done = {**i["exported"], fmt: stamp.isoformat(timespec="minutes")}
                c.execute("UPDATE items SET exported=?, rev=rev+1 WHERE id=?", (json.dumps(done), i["id"]))
        name = f"{fmt}-{stamp:%Y%m%d-%H%M%S}.{exporters.FORMATS[fmt]['ext']}"
        return Response(payload, mimetype="application/octet-stream", headers={
            "Content-Disposition": f'attachment; filename="{name}"', "X-Item-Count": str(len(found))})

    @app.get("/api/scanners")
    def list_scanners():
        found, messages = scanners.find()
        return jsonify(scanners=found, messages=messages, resolutions=scanners.RESOLUTIONS)

    @app.post("/api/items/<int:iid>/scan")
    def scan(iid):
        data = body()
        with db.connect() as c:
            if not c.execute("SELECT 1 FROM items WHERE id=?", (iid,)).fetchone():
                abort(404)
        try:
            image = scanners.scan(str(data.get("scanner") or ""), int(data.get("dpi") or 0))
        except scanners.ScanError as e:
            return jsonify(error=str(e)), 502
        try:
            return jsonify(id=photos.add(iid, image))
        except OSError:
            return jsonify(error="The scanner sent an image that could not be read or saved."), 502
        except sqlite3.IntegrityError:
            return jsonify(error="That book was removed while it was being scanned."), 409

    @app.get("/photos/<int:pid>/<kind>")
    def photo_file(pid, kind):
        photo = photos.get(pid)
        if not photo or kind not in ("thumb", "full", "whole"):
            abort(404)
        if kind == "whole":
            return Response(photos.whole(photo), mimetype="image/jpeg")
        return send_file(photos.file(pid, kind), mimetype="image/jpeg")

    @app.patch("/api/photos/<int:pid>")
    def photo_edit(pid):
        if not photos.edit(pid, body()):
            abort(404)
        return jsonify(ok=True)

    @app.delete("/api/photos/<int:pid>")
    def photo_delete(pid):
        photos.remove(pid)
        return jsonify(ok=True)

    @app.post("/api/photos/zip")
    def photo_zip():
        data = body()
        ids = {int(i) for i in data.get("ids") or []} or None
        found = [i for i in db.items(int(data["batch"]), ids) if i["scans"]]
        if not found:
            return jsonify(error="These books have no scanned photos."), 409
        out = tempfile.TemporaryFile()
        photos.write_zip(found, out)
        out.seek(0)
        return send_file(out, mimetype="application/zip", as_attachment=True,
                         download_name=f"photos-{datetime.now():%Y%m%d-%H%M%S}.zip")

    app.worker = worker
    return app
