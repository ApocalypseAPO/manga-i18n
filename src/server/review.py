"""Page-local draft checkpoints. Only the desktop can decide on these operations."""
from pathlib import Path
from app.projects import archive
from app.projects.pages import pack, unpack, records, snapshot, hashes
from .journal import now, fingerprint
from .schema import check


def read(path):
    return records(archive.entry(path, archive.STATE))


def history(path):
    raw = archive.entry(path, archive.UNDO)
    return unpack(raw)["pages"] if raw else {}


def history_bytes(pages):
    if not pages:
        return None
    blobs = {h for p in pages.values() for h in hashes(p["row"])}
    return pack(dict(pages=pages, blobs=sorted(blobs)))


def checkpoints(path):
    raw = archive.entry(path, archive.REVIEW)
    return unpack(raw)["pages"] if raw else {}


def encode(steps):
    blobs = {h for ops in steps.values() for op in ops for h in hashes(op["row"])}
    return pack(dict(pages=steps, blobs=sorted(blobs)))


def pending(ops):
    return next((op for op in ops if not op["decision"]), None)


def next_id(order, pid):
    i = order.index(pid) + 1
    return order[i] if i < len(order) else None


def place(order, pid, before):
    if pid in order:
        order.remove(pid)
    order.insert(order.index(before) if before in order else len(order), pid)


def compose(manifest, rows, focus):
    order = manifest["original_image_files"]
    index = order.index(focus) if focus in order else 0
    manifest["current_image_index"] = index
    for key in ("loaded_images", "displayed_images"):
        manifest[key] = [p for p in manifest[key] if p in rows]
    return snapshot(manifest, rows)


def isolate(path, pid, row, dest, supplemental=None):
    """Render or replay just one revision, with its own local image references."""
    manifest = dict(original_image_files=[pid], current_image_index=0,
                    loaded_images=[], displayed_images=[], llm_extra_context="")
    archive.rewrite(dest, source=path, state=snapshot(manifest, {pid: row}),
                    review=None, undo=None, audit=archive.ledger(None), supplemental=supplemental)


def merge_log(journal, b, target, terminal):
    journal._update(b, terminal=terminal)
    ledger = archive.ledger(target)
    for key in ("operations", "batches", "reviews"):
        field = "id" if key == "batches" else "batch"
        ledger[key] = ([r for r in ledger[key] if r[field] != b["id"]]
                       + [r for r in journal.data[key] if r[field] == b["id"]])
    return ledger


def revert(target, batch_id, ids, expected):
    """Consume only current checkpoints. The original decision history is immutable."""
    with archive.LOCK:
        manifest, rows = read(target)
        order = manifest["original_image_files"]
        undo = history(target)
        check(all(undo.get(pid, {}).get("batch_id") == batch_id for pid in ids),
              "部分页面已有新修改或已撤回，无法完整撤回")
        # Structural anchors describe the order immediately before each publish.
        for pid in reversed(list(undo)):
            if pid not in ids:
                continue
            item = undo.pop(pid)
            if item["row"] is None:
                order.remove(pid)
                del rows[pid]
            else:
                rows[pid] = item["row"]
                if item["structure"]:
                    place(order, pid, item["before"])
        check(order, "Cannot remove the only page")
        focus = ids[0] if ids[0] in order else order[0]
        archive.rewrite(target, source=target, state=compose(manifest, rows, focus),
                        undo=history_bytes(undo), expected=expected)
        return focus


def publish(journal, batch, steps, completed):
    """Apply only newly decided pages to the latest committed book, retaining sibling edits."""
    b = batch
    target = Path(b["path"])
    with archive.LOCK:
        check(not any(r["status"] is None and r["action"].startswith("POST ")
                      for r in journal.data["operations"] if r["batch"] == b["id"]), "Request finishing")
        check(target.resolve() == target and fingerprint(target) == b["expected"], "File changed outside batch")
        manifest, rows = read(target)
        order = manifest["original_image_files"]
        undo = history(target)
        changed = False
        for pid in completed:
            ops = steps[pid]
            accepted = [op for op in ops if op["decision"] == "accept"]
            b["decisions"][pid] = [{k: op[k] for k in ("id", "action", "decision", "label")} for op in ops]
            b["locked"].remove(pid)
            if not accepted:
                continue
            action = accepted[-1]["action"]
            if action == "visit":
                changed = True
                continue
            changed = True
            old = rows.get(pid)
            anchor = next_id(order, pid) if old else None
            undo.pop(pid, None)
            structural = action in ("insert", "move", "remove")
            undo[pid] = dict(batch_id=b["id"], row=old, before=anchor, structure=structural, removed=action == "remove")
            if action == "remove":
                check(len(order) > 1, "Cannot remove the only page")
                order.remove(pid)
                del rows[pid]
            else:
                rows[pid] = accepted[-1]["row"]
                if structural:
                    anchor = accepted[-1]["before"]
                    if action == "insert":
                        # Approving inserted pages in reverse order must not reverse the book.
                        proposed = accepted[-1]["insert_order"]
                        anchor = next((key for key in proposed[proposed.index(pid)+1:] if key in order), anchor)
                    place(order, pid, anchor)
            if any(op["action"] == "preprocess" for op in accepted):
                manifest["llm_extra_context"] = ""
        terminal = not b["locked"]
        if terminal:
            decisions = [d for ops in b["decisions"].values() for d in ops]
            b["state"] = "approved" if any(d["decision"] == "accept" for d in decisions) else "rejected"
            journal.data["reviews"].append(dict(batch=b["id"], decision=b["state"], at=now()))
        state = compose(manifest, rows, b["focus"]) if changed else archive.KEEP
        audit = merge_log(journal, b, target, terminal)
        archive.rewrite(target, source=target, supplemental=journal.draft, audit=audit,
                        state=state, undo=history_bytes(undo), expected=b["expected"])
        if terminal:
            journal._complete(target, b)
        return terminal
