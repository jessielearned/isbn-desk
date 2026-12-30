"""Scanned photos. The full scan is kept, so cropping and rotating can be redone."""
import io
import json
import re
import zipfile

from PIL import Image, ImageChops, ImageFilter, ImageStat

from . import config, db

FULL = [0.0, 0.0, 1.0, 1.0]


def folder():
    path = config.data_dir() / "photos"
    path.mkdir(exist_ok=True)
    return path


def file(photo_id, kind):
    return folder() / f"{int(photo_id)}-{kind}.jpg"


def find_book(image):
    """Guess the book's edges against the scanner lid, as fractions of the page.

    The lid is taken to be the brightest corner. Returns the whole page if the
    result looks implausible, for example when a white book lies on a white lid.
    """
    small = image.convert("RGB")
    small.thumbnail((500, 500))
    w, h = small.size
    s = max(4, min(w, h) // 25)
    corners = [small.crop(b) for b in ((0, 0, s, s), (w - s, 0, w, s), (0, h - s, s, h), (w - s, h - s, w, h))]
    lid = max((tuple(int(x) for x in ImageStat.Stat(c).median) for c in corners), key=sum)
    r, g, b = ImageChops.difference(small, Image.new("RGB", small.size, lid)).split()
    mask = ImageChops.lighter(ImageChops.lighter(r, g), b).point(lambda v: 255 if v > 30 else 0)
    mask = mask.filter(ImageFilter.MedianFilter(5))

    def span(line):
        hits = [i for i, v in enumerate(line) if v > 255 * 0.06]
        return (hits[0], hits[-1] + 1) if hits else (0, len(line))
    left, right = span(list(mask.resize((w, 1), Image.Resampling.BOX).tobytes()))
    top, bottom = span(list(mask.resize((1, h), Image.Resampling.BOX).tobytes()))
    area = (right - left) * (bottom - top) / (w * h)
    if area < 0.05:
        return list(FULL)
    return [left / w, top / h, right / w, bottom / h]


def rotated(photo):
    with Image.open(file(photo["id"], "scan")) as im:
        im = im.convert("RGB")
    turn = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180,
            270: Image.Transpose.ROTATE_90}.get(photo["rotate"])
    return im.transpose(turn) if turn else im


def render(photo):
    im = rotated(photo)
    w, h = im.size
    l, t, r, b = photo["crop"]
    im = im.crop((round(l * w), round(t * h), max(round(l * w) + 1, round(r * w)),
                  max(round(t * h) + 1, round(b * h))))
    im.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
    im.save(file(photo["id"], "full"), quality=88)
    im.thumbnail((400, 400), Image.Resampling.LANCZOS)
    im.save(file(photo["id"], "thumb"), quality=82)


def whole(photo):
    """The uncropped page, for choosing a crop by hand."""
    im = rotated(photo)
    im.thumbnail((1400, 1400))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=80)
    return out.getvalue()


def as_photo(row):
    return {**dict(row), "crop": json.loads(row["crop"])}


def get(photo_id):
    with db.connect() as c:
        row = c.execute("SELECT * FROM photos WHERE id=?", (photo_id,)).fetchone()
    return as_photo(row) if row else None


def add(item_id, data):
    with Image.open(io.BytesIO(data)) as im:
        im = im.convert("RGB")
    crop = find_book(im)
    with db.connect() as c:
        pid = c.execute(
            "INSERT INTO photos(item_id,pos,rotate,crop) SELECT ?,COALESCE(MAX(pos),0)+1,0,? "
            "FROM photos WHERE item_id=?", (item_id, json.dumps(crop), item_id)).lastrowid
    try:
        im.save(file(pid, "scan"), quality=92)
        render(get(pid))
    except BaseException:
        remove(pid)
        raise
    touch(item_id)
    return pid


def touch(item_id):
    with db.connect() as c:
        c.execute("UPDATE items SET rev=rev+1 WHERE id=?", (item_id,))


def edit(photo_id, changes):
    photo = get(photo_id)
    if not photo:
        return False
    if changes.get("turn") in (90, -90):
        l, t, r, b = photo["crop"]
        photo["crop"] = [1 - b, l, 1 - t, r] if changes["turn"] == 90 else [t, 1 - r, b, 1 - l]
        photo["rotate"] = (photo["rotate"] + changes["turn"]) % 360
    if changes.get("crop") == "auto":
        photo["crop"] = find_book(rotated(photo))
    elif changes.get("crop") == "none":
        photo["crop"] = list(FULL)
    elif "crop" in changes:
        l, t, r, b = (min(1.0, max(0.0, float(x))) for x in changes["crop"])
        if r - l < 0.01 or b - t < 0.01:
            raise ValueError("crop is too small")
        photo["crop"] = [l, t, r, b]
    render(photo)
    with db.connect() as c:
        if changes.get("first"):
            c.execute("UPDATE photos SET pos=(SELECT MIN(pos)-1 FROM photos WHERE item_id=?) WHERE id=?",
                      (photo["item_id"], photo_id))
        c.execute("UPDATE photos SET rotate=?, crop=?, rev=rev+1 WHERE id=?",
                  (photo["rotate"], json.dumps(photo["crop"]), photo_id))
    touch(photo["item_id"])
    return True


def remove(photo_id):
    photo = get(photo_id)
    if photo:
        with db.connect() as c:
            c.execute("DELETE FROM photos WHERE id=?", (photo_id,))
        delete_files([photo_id])
        touch(photo["item_id"])


def delete_files(ids):
    for i in ids:
        for kind in ("scan", "full", "thumb"):
            file(i, kind).unlink(missing_ok=True)


def zip_names(items):
    """Pair photos with names Biblio recognises: ID.jpg, ID_1.jpg, ID_2.jpg."""
    out, used = [], set()
    for item in items:
        base = re.sub(r'[\\/:*?"<>|\s]+', "-", item["fields"].get("sku") or "").strip(".-") or f"book-{item['id']}"
        if base.lower() in used:
            base = f"{base}-book-{item['id']}"
        used.add(base.lower())
        for n, photo in enumerate(item["scans"]):
            out.append((photo["id"], f"{base}{f'_{n}' if n else ''}.jpg"))
    return out


def write_zip(items, target):
    with zipfile.ZipFile(target, "w", zipfile.ZIP_STORED) as z:
        for photo_id, name in zip_names(items):
            z.write(file(photo_id, "full"), name)
