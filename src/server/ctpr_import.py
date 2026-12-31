"""One-way Comic Translate v2 import. The editor never opens the input container."""
from contextlib import closing
from pathlib import Path
import re
from uuid import uuid4
from app.projects.pages import encode
import sqlite3
from tempfile import TemporaryDirectory

import msgpack
from fastapi import HTTPException

from app.projects import archive
from .schema import check


def convert_ctpr(source: Path, destination: Path, audit):
    check(source.suffix.lower() == ".ctpr" and source.is_file(), "Expected a .ctpr input", 422)
    check(destination.suffix.lower() == ".mi18n" and not destination.exists(), "Expected a new .mi18n")
    uri = source.resolve().as_uri() + "?mode=ro&immutable=1"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as db, TemporaryDirectory() as temp:
            db.execute("PRAGMA trusted_schema=OFF")
            row = db.execute("SELECT manifest_blob FROM project_manifest WHERE id=1").fetchone()
            check(row and row[0], "Missing CTPR manifest", 422)
            manifest = msgpack.unpackb(row[0], raw=False)
            pages = dict(db.execute("SELECT page_path, row_blob FROM page_state"))
            files = manifest["original_image_files"]
            images = manifest["unique_images"]
            check(files and all(path in pages for path in files), "Incomplete CTPR pages", 422)
            check(all(isinstance(meta["name"], str) for meta in images.values()), "Invalid CTPR page name", 422)
            hashes = {meta["hash"] for meta in images.values()}
            def import_path(obj):
                if obj.get("type") == "qpainterpath":
                    obj["fill_rule"] = 0  # Comic Translate uses Qt.OddEvenFill on read.
                return obj

            for path in files:
                page = msgpack.unpackb(pages[path], raw=False, object_hook=import_path)
                page["image_state"]["page_id"] = uuid4().hex
                pages[path] = msgpack.packb(page, use_bin_type=True)
                check(str(page["image_file_ref"]) in images, "Missing CTPR page image", 422)
                hashes.update(p["png_hash"] for p in page.get("patches", []))
            objects = {}
            for digest in hashes:
                check(re.fullmatch("[0-9a-f]{64}", digest), "Invalid CTPR image key", 422)
                blob = db.execute("SELECT data FROM blobs WHERE hash=?", (digest,)).fetchone()
                check(blob and blob[0], "Missing CTPR image", 422)
                obj = Path(temp)/digest
                obj.write_bytes(blob[0])
                objects[digest] = obj
            manifest.pop("webtoon_mode", None)
            manifest.pop("webtoon_view_state", None)
            state = encode(manifest, pages)
            archive.rewrite(destination, state=state, audit=audit, blobs=objects, expected=None)
    except (sqlite3.Error, KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
        raise HTTPException(422, "Invalid Comic Translate v2 .ctpr input") from exc
