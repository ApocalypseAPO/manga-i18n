"""Read-only page revisions for the desktop. Selection never runs the pipeline."""
from dataclasses import dataclass
from hashlib import sha256
from zipfile import ZipFile

import imkit as imk
import msgpack
import numpy as np
from PySide6.QtCore import QRectF
from PySide6.QtGui import QTransform

from app.projects import archive
from app.projects.pages import pack
from app.projects.parsers import ProjectDecoder


def block_rect(block):
    x, y, w, h = map(float, block.xywh)
    rect = QRectF(x, y, w, h)
    if block.angle:
        dx, dy = block.tr_origin_point or (w/2, h/2)
        rect = QTransform().translate(x+dx, y+dy).rotate(block.angle).translate(-dx, -dy).mapRect(
            QRectF(0, 0, w, h))
    return rect.getRect()


@dataclass
class Revision:
    state: dict
    original: str
    base: str
    patches: list

    @classmethod
    def decode(cls, row):
        state = msgpack.unpackb(pack(row["image_state"]), object_hook=ProjectDecoder().decode)
        original = row["image_file_ref"]
        refs = row["image_history_refs"]
        base = refs[row["history_index"]] if refs else original
        return cls(state, row["images"][str(original)]["hash"],
                   row["images"][str(base)]["hash"], row["patches"])


def affected(prev, row, old, new, op):
    """Compare adjacent surviving checkpoints, including both sides of moves and removals."""
    action = op["action"]
    if action in ("move", "remove", "insert", "settings", "export", "undo"):
        return {None}  # Page-wide outline.
    if action == "visit":
        return set()
    areas = set()
    if old.base != new.base:
        areas.add(None)
    def blocks(record, frame):
        return {block.dsh_id: (raw, block_rect(block)) for block, raw in zip(
            frame.state["blk_list"], record["image_state"]["blk_list"])}
    left, right = blocks(prev, old), blocks(row, new)
    for uid in left.keys() | right.keys():
        if left.get(uid) != right.get(uid):
            for side in (left, right):
                if uid in side:
                    areas.add(side[uid][1])
    if action == "render":
        areas.update(block_rect(b) for b in new.state["blk_list"] if b.translation.strip())
    def patches(frame):
        return {(p["hash"], tuple(p["bbox"])) for p in frame.patches}
    areas.update(box for _, box in patches(old) ^ patches(new))
    if action == "brush" and op["body"].get("points"):
        xs, ys = zip(*op["body"]["points"])
        width = op["body"].get("width", 25)
        areas.add((min(xs)-width/2, min(ys)-width/2, max(xs)-min(xs)+width, max(ys)-min(ys)+width))
    else:
        def strokes(record, frame):
            return {pack(raw): stroke for raw, stroke in zip(
                record["image_state"]["brush_strokes"], frame.state["brush_strokes"])}
        a, b = strokes(prev, old), strokes(row, new)
        for key in a.keys() ^ b.keys():
            stroke = a.get(key) or b[key]
            pad = stroke["width"]/2
            areas.add(stroke["path"].boundingRect().adjusted(-pad, -pad, pad, pad).getRect())
    return areas


class PagePreview:
    """One page only. Rejected steps are absent, later steps already reflect replay."""
    def __init__(self, draft, original, latest, ops, reviewing):
        self.pending = {}
        self.accepted = set()
        self.images = {}
        if reviewing:
            prev = original or latest
            self.full = Revision.decode(prev)
            for op in ops:
                if op["decision"] == "reject":
                    continue
                frame = Revision.decode(op["row"])
                regions = affected(prev, op["row"], self.full, frame, op)
                if op["decision"] == "accept":
                    self.accepted.update(regions)
                else:
                    self.pending[op["id"]] = frame, regions
                prev, self.full = op["row"], frame
        else:
            self.full = Revision.decode(latest)
        # Decode each distinct original/patch once on the worker. No disk reads on card clicks.
        with archive.LOCK, ZipFile(draft) as z:
            for frame in [self.full, *(f for f, _ in self.pending.values())]:
                for digest in (frame.original, frame.base, *(p["png_hash"] for p in frame.patches)):
                    if digest in self.images:
                        continue
                    data = z.read("blobs/"+digest)
                    if sha256(data).hexdigest() != digest:
                        raise ValueError("Invalid preview image")
                    if any(p.get("paint") and p["png_hash"] == digest for p in frame.patches):
                        from io import BytesIO
                        from PIL import Image
                        with Image.open(BytesIO(data)) as layer:
                            rgb = np.array(layer.convert("RGBA"))
                    else:
                        rgb = imk.decode_image(data)
                    if rgb.ndim == 2:
                        rgb = np.repeat(rgb[:, :, None], 3, axis=2)
                    self.images[digest] = np.ascontiguousarray(rgb)

    def select(self, ids):
        if not ids:
            return self.full, set()
        areas = set()
        for key in ids:
            frame, regions = self.pending[key]
            areas.update(regions)
        return frame, areas
