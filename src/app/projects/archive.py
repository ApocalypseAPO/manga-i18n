"""Portable Manga I18n container. All updates replace a complete ZIP64 atomically."""
from collections import Counter
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from threading import RLock
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED

import msgpack

MAGIC = b"MangaI18n/2"
STATE = "project.msgpack"
REVIEW = "review.msgpack"
UNDO = "undo.msgpack"
AUDIT = "audit.json"
LOCK = RLock()
KEEP = object()


def native(path):
    if not path or Path(path).suffix.lower() != ".mi18n" or not Path(path).is_file():
        return False
    try:
        with ZipFile(path) as z:
            return z.comment == MAGIC and AUDIT in z.NameToInfo
    except (BadZipFile, OSError):
        return False


def entry(path, key):
    if Path(path).suffix.lower() != ".mi18n":
        raise ValueError("Expected a native .mi18n project")
    with LOCK, ZipFile(path) as z:
        if z.comment != MAGIC or AUDIT not in z.NameToInfo:
            raise ValueError("Unknown Manga I18n format")
        return z.read(key) if key in z.NameToInfo else None


def ledger(path):
    if not native(path):
        return {"batches": [], "operations": [], "reviews": []}
    return json.loads(entry(path, AUDIT))


def operation_counts(rows, batch=None):
    stats = Counter((row["action"], row["status"]) for row in rows
                    if batch is None or row.get("batch") == batch)
    return [dict(action=a, status=s, count=c) for (a, s), c in stats.items()]


def version(path):
    if not native(path):
        return None
    payload = entry(path, STATE)
    return hashlib.sha256(payload).hexdigest() if payload else None


def file_hash(path):
    if not path or not Path(path).exists():
        return None
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _copy(z, name, stream):
    with z.open(name, "w", force_zip64=True) as out:
        shutil.copyfileobj(stream, out, 1024*1024)


def rewrite(destination, *, source=None, state=KEEP, undo=KEEP, review=KEEP, audit=KEEP, supplemental=None,
            blobs=None, expected=KEEP):
    """Keep only blobs referenced by current/undo snapshots. Never nest old project files."""
    dest = Path(destination)
    if dest.suffix.lower() != ".mi18n" or (source and not native(source)):
        raise ValueError("Expected a native .mi18n project")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with LOCK, ExitStack() as cleanup:
        fd, name = tempfile.mkstemp(dir=dest.parent, prefix=".mi18n-", suffix=".tmp")
        os.close(fd)
        staging = Path(name)
        cleanup.callback(staging.unlink, missing_ok=True)
        with ExitStack() as handles:
            src = handles.enter_context(ZipFile(source)) if source and native(source) else None
            if audit is KEEP:
                audit = ledger(source)
            out = handles.enter_context(ZipFile(staging, "w", allowZip64=True))
            out.comment = MAGIC
            out.writestr(AUDIT, json.dumps(audit, ensure_ascii=False).encode(), ZIP_DEFLATED)
            required = set()
            for key, data in ((STATE, state), (UNDO, undo), (REVIEW, review)):
                if data is KEEP:
                    data = src.read(key) if src and key in src.NameToInfo else None
                if data:
                    required.update(msgpack.unpackb(data, raw=False)["blobs"])
                    out.writestr(key, data, ZIP_DEFLATED)
            extra = handles.enter_context(ZipFile(supplemental)) if supplemental else None
            for digest in sorted(required):
                key = "blobs/"+digest
                if src and key in src.NameToInfo:
                    with src.open(key) as fh:
                        _copy(out, key, fh)
                else:
                    if extra and key in extra.NameToInfo:
                        with extra.open(key) as fh:
                            _copy(out, key, fh)
                        continue
                    path = (blobs or {}).get(digest)
                    if not path:
                        raise ValueError(f"Missing project object {digest}")
                    with open(path, "rb") as fh:
                        payload = fh.read()
                    if hashlib.sha256(payload).hexdigest() != digest:
                        raise ValueError("Image was modified during save")
                    out.writestr(key, payload)
        with staging.open("rb+") as f:
            os.fsync(f.fileno())
        if expected is not KEEP and file_hash(dest) != expected:
            raise ValueError("File changed during save")
        if expected is None and os.name != "nt":
            os.link(staging, dest)
        elif expected is None:
            os.rename(staging, dest)
        else:
            os.replace(staging, dest)
