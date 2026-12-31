"""Page records on disk use UUIDs. Only the order vector has positions."""
import re

import msgpack

UUID4_PATTERN = r"^[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}$"


def pack(data):
    return msgpack.packb(data, use_bin_type=True)


def unpack(data):
    return msgpack.unpackb(data, raw=False)


def hashes(row):
    if row:
        yield from (meta["hash"] for meta in row["images"].values())
        yield from (patch["png_hash"] for patch in row["patches"])


def encode(manifest, pages):
    """Localize image references so one page can move between revisions independently."""
    ids, rows = {}, {}
    images = manifest.pop("unique_images")
    for path in manifest["original_image_files"]:
        row = unpack(pages[path])
        pid = row["image_state"]["page_id"]
        if pid in rows or not re.fullmatch(UUID4_PATTERN, pid):
            raise ValueError("Invalid or duplicate page ID")
        ids[path] = pid
        refs = [row["image_file_ref"], row["image_data_ref"],
                *row["image_history_refs"], *row["in_memory_history_refs"]]
        row["images"] = {str(i): images[str(i)] for i in refs if i is not None}
        row["history_index"] = manifest["current_history_index"].get(path, 0)
        rows[pid] = row
    for key in ("loaded_images", "displayed_images"):
        manifest[key] = [ids[p] for p in manifest[key] if p in ids]
    manifest.pop("current_history_index")
    manifest["original_image_files"] = list(rows)
    return snapshot(manifest, rows)


def snapshot(manifest, rows):
    order = manifest["original_image_files"]
    if not order or len(set(order)) != len(order) or set(rows) != set(order):
        raise ValueError("Invalid page order")
    return pack(dict(manifest=pack(manifest), pages={k: pack(rows[k]) for k in order},
                     blobs=sorted({h for r in rows.values() for h in hashes(r)})))


def records(payload):
    data = unpack(payload)
    return unpack(data["manifest"]), {k: unpack(v) for k, v in data["pages"].items()}


def expand(manifest, pages):
    images, indices = {}, {}
    order = manifest["original_image_files"]
    if not order or len(set(order)) != len(order) or set(order) != set(pages):
        raise ValueError("Invalid page order")
    for pid in order:
        row = pages[pid]
        if not re.fullmatch(UUID4_PATTERN, pid) or row["image_state"]["page_id"] != pid:
            raise ValueError("Invalid page identity")
        indices[pid] = row.pop("history_index")
        mapping = {}
        for ref, meta in row.pop("images").items():
            mapping[int(ref)] = len(images)
            images[str(len(images))] = meta
        for field in ("image_data_ref", "image_file_ref"):
            if row[field] is not None:
                row[field] = mapping[row[field]]
        for field in ("in_memory_history_refs", "image_history_refs"):
            row[field] = [mapping[i] for i in row[field]]
    manifest.update(unique_images=images, current_history_index=indices)


def blank(old):
    return dict(page_id=old["page_id"], source_lang=old.get("source_lang", "Auto"),
                target_lang=old.get("target_lang", "Simplified Chinese"),
                export_group_name=old.get("export_group_name", ""),
                viewer_state={}, blk_list=[], brush_strokes=[], skip=False)


def reset(row):
    row["image_state"] = blank(row["image_state"])
    ref = str(row["image_file_ref"])
    row.update(images={ref: row["images"][ref]}, image_data_ref=None, history_index=0,
               image_history_refs=[], in_memory_history_refs=[], patches=[])
