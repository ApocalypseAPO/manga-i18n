"""The working project is the only durable journal. Final projects carry their own history."""
from collections import deque
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import tempfile
from uuid import uuid4

from app.projects import archive
from app.projects.archive import file_hash as fingerprint
from .schema import check


def now():
    return datetime.now(timezone.utc).isoformat()


def install(source, destination, expected):
    # Copy to the destination filesystem first. Never replace a new/unrelated file.
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as f:
        stage = Path(f.name)
        try:
            with source.open("rb") as src:
                shutil.copyfileobj(src, f)
            f.flush()
            os.fsync(f.fileno())
        except Exception:
            f.close()
            stage.unlink(missing_ok=True)
            raise
    try:
        if expected is None:
            if os.name == "nt":
                os.rename(stage, destination)  # exclusive on Windows
            else:
                os.link(stage, destination)
        else:
            check(fingerprint(destination) == expected, "Project changed outside this batch")
            os.replace(stage, destination)
    finally:
        stage.unlink(missing_ok=True)


class Journal:
    def __init__(self, root, on_counts=None, draft=None):
        self.on_counts = on_counts
        self.root = root.resolve()
        self.draft = draft or self.root/("pending-"+uuid4().hex+".mi18n")
        self.paths = {}
        self.recent = None
        self.transient = deque(maxlen=1000)
        self.data = archive.ledger(self.draft)
        self.active = self.data.get("pending")
        if self.active:
            for op in self.data["operations"]:
                if op["status"] is None:
                    op.update(status=503, finished=now())

    def pending(self):
        return deepcopy(self.active)

    def start(self, actor, batch, action):
        op = dict(id=uuid4().hex, actor=actor, batch=batch, action=action,
                  status=None, started=now(), finished=None, detail=None)
        with archive.LOCK:
            self.transient.append(op)
            if self.active and batch == self.active["id"]:
                self.data["operations"].append(op)
        return op

    def finish(self, op, batch, status, detail):
        with archive.LOCK:
            op.update(batch=batch, status=status, detail=json.dumps(detail, ensure_ascii=False), finished=now())
            if self.active and batch == self.active["id"]:
                if op not in self.data["operations"]:
                    self.data["operations"].append(op)
                # Polls during long inference are flushed with the running request.
                if op["action"] != "GET /v1/progress" or not any(
                        r["status"] is None for r in self.data["operations"]):
                    self._flush()
                if self.on_counts:
                    self.on_counts(batch, archive.operation_counts(self.data["operations"], batch))

    def _flush(self):
        archive.rewrite(self.draft, source=self.draft, audit=self.data)

    def _update(self, batch, decision=None, *, terminal=False):
        rows = self.data["batches"]
        row = next((r for r in rows if r["id"] == batch["id"]), None)
        if row is None:
            row = dict(started=now())
            rows.append(row)
        row.update(deepcopy(batch), updated=now())
        if decision:
            self.data["reviews"].append(dict(batch=batch["id"], decision=decision, at=now()))
        if terminal:
            self.data.pop("pending", None)
        else:
            self.active = self.data["pending"] = deepcopy(batch)

    def record(self, batch, decision=None):
        with archive.LOCK:
            self._update(batch, decision)
            self._flush()

    def prepare(self, b, source):
        with archive.LOCK:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.data = archive.ledger(source)
            self._update(b)
            archive.rewrite(self.draft, source=source, audit=self.data, expected=None)

    def latest(self, path):
        rows = archive.ledger(path)["batches"]
        return next((r for r in reversed(rows) if r["state"] == "approved"), None)

    def audit(self, batch=None, path=None, offset=0):
        with archive.LOCK:
            current = Path(self.active["path"]) if self.active else None
            path = path or (self.paths.get(batch) if batch else None) or current or self.recent
            data = self.data if current and path == current else archive.ledger(path)
            def selected(rows, key="batch"):
                return [r.copy() for r in reversed(rows) if not batch or r.get(key) == batch]
            rows = selected(data["operations"])
            if not path:
                rows = selected(self.transient)
            batches = [dict(batch=r["id"], summary=r["summary"], pages=r["decisions"], exports=[e["path"] for e in r["exports"]], **{k:r[k] for k in ("actor","path","state","started","updated")})
                       for r in selected(data["batches"], "id")[:100]]
            return dict(total=len(rows), counts=archive.operation_counts(rows),
                        operations=rows[offset:offset+100], reviews=selected(data["reviews"])[:100], batches=batches)

    def _complete(self, path, batch):
        self.recent = path
        if path:
            self.paths[batch["id"]] = path
        self.active = None
        self.data = archive.ledger(None)
        # Only the private, superseded staging file is released.
        self.draft.unlink(missing_ok=True)
