from __future__ import annotations

import hashlib
import re
from uuid import uuid4
import os
from pathlib import Path
from . import archive, pages as page_store
from .pages import UUID4_PATTERN
import tempfile
import threading
from typing import TYPE_CHECKING

import msgpack

from .parsers import ProjectDecoder, ProjectEncoder, ensure_string_keys
from modules.utils.file_handler import ensure_prepared_path_materialized

if TYPE_CHECKING:
    from controller import MangaI18n



def copy_page(state):
    """Clone mutable metadata without copying image buffers or pickling QPainterPath."""
    from copy import deepcopy
    from PySide6.QtGui import QPainterPath
    memo = {}
    for key in ("brush_strokes", "last_clean_strokes"):
        for stroke in state.get(key) or ():
            path = stroke["path"]
            memo[id(path)] = QPainterPath(path)
    return deepcopy(state, memo)


def freeze_project(main):
    """Capture one GUI revision. Archive hashing and compression stay on the worker."""
    from types import SimpleNamespace
    from copy import deepcopy
    ensure_block_ids(main.image_states)
    return SimpleNamespace(
        image_states={key: copy_page(page) for key, page in main.image_states.items()},
        image_files=list(main.image_files), curr_img_idx=main.curr_img_idx,
        displayed_images=list(main.displayed_images), loaded_images=list(main.loaded_images),
        current_history_index=dict(main.current_history_index),
        image_history=deepcopy(main.image_history),
        in_memory_history={key: range(len(images)) for key, images in main.in_memory_history.items()},
        image_patches=deepcopy(main.image_patches),
        llm_extra_context=main.settings_page.get_llm_settings().get("extra_context", ""),
        _mi18n_source=getattr(main, "_mi18n_source", None),
    )


def ensure_block_ids(states):
    """Maintain unique, persistent identifiers for hand-drawn and imported blocks as well."""
    seen = set()
    changed = False
    for page in states.values():
        for block in page.get("blk_list", []):
            value = getattr(block, "dsh_id", None)
            if not isinstance(value, str) or not re.fullmatch(UUID4_PATTERN, value) or value in seen:
                block.dsh_id = uuid4().hex
                changed = True
            seen.add(block.dsh_id)
    return changed


_LAZY_BLOB_LOCK = threading.RLock()
_LAZY_BLOBS_BY_PATH: dict[str, tuple[str, str]] = {}


def release_blob_paths(file_name: str | None = None, *, temp_dir=None) -> None:
    """Release lazy image mappings for the requested project or workspace."""
    with _LAZY_BLOB_LOCK:
        if file_name is None:
            _LAZY_BLOBS_BY_PATH.clear()
        else:
            key = os.path.abspath(file_name)
            for path, (source, _) in list(_LAZY_BLOBS_BY_PATH.items()):
                if source == key and (temp_dir is None or Path(path).is_relative_to(temp_dir)):
                    del _LAZY_BLOBS_BY_PATH[path]


def remap_project_file_path(old_file_name: str, new_file_name: str) -> None:
    old_key = os.path.abspath(old_file_name)
    new_key = os.path.abspath(new_file_name)
    if old_key == new_key:
        return

    with _LAZY_BLOB_LOCK:
        remapped_entries = [
            (path, blob_hash)
            for path, (mapped_file, blob_hash) in _LAZY_BLOBS_BY_PATH.items()
            if mapped_file == old_key
        ]

    release_blob_paths(old_key)

    with _LAZY_BLOB_LOCK:
        for path, blob_hash in remapped_entries:
            _LAZY_BLOBS_BY_PATH[path] = (new_key, blob_hash)


def register_lazy_blob_path(project_file: str, output_path: str, blob_hash: str) -> None:
    if not output_path or not blob_hash:
        return
    abs_path = os.path.abspath(output_path)
    project_path = os.path.abspath(project_file)
    # Avoid stale collisions when loading multiple projects into the same temp_dir.
    if os.path.isfile(abs_path):
        try:
            os.remove(abs_path)
        except OSError:
            pass
    with _LAZY_BLOB_LOCK:
        _LAZY_BLOBS_BY_PATH[abs_path] = (project_path, str(blob_hash))


def lazy_blob_hash(path: str) -> str:
    """Identify an original page independently of the temporary workspace path."""
    with _LAZY_BLOB_LOCK:
        return _LAZY_BLOBS_BY_PATH[os.path.abspath(path)][1]


def ensure_lazy_blob_materialized(path: str) -> bool:
    if not path:
        return False
    abs_path = os.path.abspath(path)
    with _LAZY_BLOB_LOCK:
        # The thumbnail worker and the canvas can open the same page after approval.
        # Check inside the lock so the second reader never replaces an open file.
        if os.path.isfile(abs_path) and os.path.getsize(abs_path) > 0:
            return True
        mapped = _LAZY_BLOBS_BY_PATH.get(abs_path)
        if mapped is None:
            return os.path.isfile(abs_path)
        project_path, blob_hash = mapped
        payload = archive.entry(project_path, "blobs/" + blob_hash)
        if payload is None or hashlib.sha256(payload).hexdigest() != blob_hash:
            raise ValueError("Invalid or missing project image")

        target_dir = os.path.dirname(abs_path)
        if target_dir:
            os.makedirs(target_dir, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(prefix=".blob_tmp_", dir=target_dir or None)
        os.close(fd)
        try:
            with open(temp_path, "wb") as fh:
                fh.write(payload)
            os.replace(temp_path, abs_path)
        finally:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
    return True


def save_archive(main_window: "MangaI18n", file_name: str, *, only_page=None, expected=archive.KEEP) -> None:
    encoder = ProjectEncoder()
    ensure_block_ids(main_window.image_states)

    source = getattr(main_window, "_mi18n_source", None)
    if not archive.native(source):
        source = None
    blobs = {}
    image_id_counter = 0
    image_path_to_id: dict[str, int] = {}
    unique_images: dict[int, dict[str, str]] = {}

    image_data_references: dict[str, int] = {}
    image_files_references: dict[str, int] = {}
    in_memory_history_references: dict[str, list[int]] = {}
    image_history_references: dict[str, list[int]] = {}
    image_patches_references: dict[str, list[dict]] = {}

    def add_blob_if_needed(path: str) -> str:
        with _LAZY_BLOB_LOCK:
            lazy = _LAZY_BLOBS_BY_PATH.get(os.path.abspath(path))
        if lazy and not os.path.isfile(path) and source and Path(lazy[0]) == Path(source):
            digest = lazy[1]
        else:
            if not ensure_lazy_blob_materialized(path):
                ensure_prepared_path_materialized(path)
            digest = archive.file_hash(path)
            if digest is None:
                raise FileNotFoundError(path)
        blobs[digest] = path
        return digest

    def assign_image_id(path: str) -> int:
        nonlocal image_id_counter
        if path in image_path_to_id:
            return image_path_to_id[path]

        image_id = image_id_counter
        image_id_counter += 1
        image_path_to_id[path] = image_id
        blob_hash = add_blob_if_needed(path)
        unique_images[image_id] = {"hash": blob_hash, "name": os.path.basename(path)}
        return image_id

    for file_path, history in main_window.in_memory_history.items():
        in_memory_history_references[file_path] = []
        for idx, _img in enumerate(history):
            path = main_window.image_history[file_path][idx]
            image_id = assign_image_id(path)
            if idx == main_window.current_history_index.get(file_path, 0):
                image_data_references[file_path] = image_id
            in_memory_history_references[file_path].append(image_id)

    for file_path in main_window.image_files:
        image_id = assign_image_id(file_path)
        image_files_references[file_path] = image_id

        if file_path in main_window.image_history:
            image_history_references[file_path] = []
            for history_path in main_window.image_history[file_path]:
                hist_id = assign_image_id(history_path)
                image_history_references[file_path].append(hist_id)

    for page_path, patch_list in main_window.image_patches.items():
        image_patches_references[page_path] = []
        for patch in patch_list:
            src_png = patch["png_path"]
            blob_hash = add_blob_if_needed(src_png)
            image_patches_references[page_path].append(
                {"bbox": patch["bbox"], "png_hash": blob_hash, "hash": patch["hash"], "paint": bool(patch.get("paint"))}
            )

    page_paths = list(
        dict.fromkeys(
            list(main_window.image_files)
            + list(main_window.image_states.keys())
            + list(image_history_references.keys())
            + list(in_memory_history_references.keys())
            + list(image_patches_references.keys())
        )
    )

    page_rows: dict[str, bytes] = {}
    for page_path in page_paths:
        row_payload = {
            "image_state": main_window.image_states.get(page_path, {}),
            "image_file_ref": image_files_references.get(page_path),
            "image_data_ref": image_data_references.get(page_path),
            "image_history_refs": image_history_references.get(page_path, []),
            "in_memory_history_refs": in_memory_history_references.get(page_path, []),
            "patches": image_patches_references.get(page_path, []),
        }
        page_rows[page_path] = msgpack.packb(row_payload, default=encoder.encode, use_bin_type=True)

    manifest = {
        "current_image_index": main_window.curr_img_idx,
        "original_image_files": main_window.image_files,
        "current_history_index": main_window.current_history_index,
        "displayed_images": list(main_window.displayed_images),
        "loaded_images": main_window.loaded_images,
        "llm_extra_context": (main_window.llm_extra_context if hasattr(main_window, "llm_extra_context")
                              else main_window.settings_page.get_llm_settings().get("extra_context", "")),
        "unique_images": ensure_string_keys(unique_images),
    }
    manifest_blob = msgpack.packb(manifest, default=encoder.encode, use_bin_type=True)

    snapshot = page_store.encode(page_store.unpack(manifest_blob), page_rows)
    if only_page:
        # While sibling pages are being reviewed, never serialize incidental UI changes to them.
        manifest, rows = page_store.records(archive.entry(file_name, archive.STATE))
        rows[only_page] = page_store.records(snapshot)[1][only_page]
        snapshot = page_store.snapshot(manifest, rows)
    review = archive.KEEP
    if hasattr(main_window, "_save_review"):
        review = main_window._save_review(snapshot)
    archive.rewrite(file_name, source=source, state=snapshot, blobs=blobs, review=review, expected=expected,
                    audit=getattr(main_window, "_mi18n_audit", archive.KEEP))


def load_archive(main_window, file_name):
    payload = archive.entry(file_name, archive.STATE)
    if not payload:
        raise ValueError("Project has no pages yet")
    snapshot = msgpack.unpackb(payload, raw=False)
    decoder = ProjectDecoder()
    def decode(data):
        return msgpack.unpackb(data, object_hook=decoder.decode, strict_map_key=True)
    manifest = decode(snapshot["manifest"])
    pages = {key: decode(data) for key, data in snapshot["pages"].items()}
    for number, key in enumerate(manifest["original_image_files"], 1):
        state = pages[key]["image_state"]
        if not (isinstance(state.get("viewer_state"), dict)
                and isinstance(state.get("blk_list"), list)
                and isinstance(state.get("brush_strokes"), list)):
            raise ValueError(f"第 {number} 页缺少有效的视图、文本块或画笔数据")
    page_store.expand(manifest, pages)
    context = _materialize_from_manifest_and_pages(main_window, file_name, manifest, pages)
    main_window._mi18n_source = str(file_name)
    return context


def _materialize_from_manifest_and_pages(
    main_window: "MangaI18n",
    project_file: str,
    manifest: dict,
    page_rows: dict[str, dict],
):
    if not hasattr(main_window, "temp_dir"):
        main_window.temp_dir = tempfile.mkdtemp()

    image_data = main_window.image_data
    temp_dir = main_window.temp_dir
    in_memory_history = main_window.in_memory_history
    image_history = main_window.image_history
    original_to_temp: dict[str, str] = {}

    os.makedirs(temp_dir, exist_ok=True)
    unique_images_dir = os.path.join(temp_dir, "unique_images")
    unique_patches_dir = os.path.join(temp_dir, "unique_patches")
    os.makedirs(unique_images_dir, exist_ok=True)
    os.makedirs(unique_patches_dir, exist_ok=True)

    unique_images = manifest.get("unique_images", {})

    img_id_to_usage: dict[int, list[tuple]] = {}
    for page_path, row in page_rows.items():
        img_data_ref = row.get("image_data_ref")
        if img_data_ref is not None:
            img_id_to_usage.setdefault(int(img_data_ref), []).append(("image_data", page_path))

        img_file_ref = row.get("image_file_ref")
        if img_file_ref is not None:
            img_id_to_usage.setdefault(int(img_file_ref), []).append(("image_files", page_path))

        for idx, img_id in enumerate(row.get("in_memory_history_refs", []) or []):
            img_id_to_usage.setdefault(int(img_id), []).append(("in_memory_history", page_path, idx))

        for idx, img_id in enumerate(row.get("image_history_refs", []) or []):
            img_id_to_usage.setdefault(int(img_id), []).append(("image_history", page_path, idx))

    for img_id_str, meta in unique_images.items():
        img_id = int(img_id_str)
        if img_id not in img_id_to_usage:
            continue

        blob_hash = meta["hash"]
        file_name_hint = meta["name"]

        # Preserve user-facing base names (no numeric prefix) while avoiding collisions
        # by isolating each materialized image into its own id-specific subdirectory.
        safe_name = os.path.basename(file_name_hint) or f"{img_id}.img"
        img_dir = os.path.join(unique_images_dir, str(img_id))
        os.makedirs(img_dir, exist_ok=True)
        img_disk_path = os.path.join(img_dir, safe_name)
        register_lazy_blob_path(project_file, img_disk_path, blob_hash)

        for usage in img_id_to_usage[img_id]:
            usage_type = usage[0]
            if usage_type == "image_data":
                file_path = usage[1]
                # Keep image_data lazy on project load; load_image() reads from
                # image_history/current path when needed.
                image_data[file_path] = None
            elif usage_type == "image_files":
                file_path = usage[1]
                original_to_temp[file_path] = img_disk_path
            elif usage_type == "in_memory_history":
                file_path, idx = usage[1], usage[2]
                in_memory_history.setdefault(file_path, [])
                history = in_memory_history[file_path]
                while len(history) <= idx:
                    history.append(None)
                # Keep history cache lazy (None placeholders). Undo/redo already
                # falls back to reading from image_history paths on demand.
                history[idx] = None
            elif usage_type == "image_history":
                file_path, idx = usage[1], usage[2]
                image_history.setdefault(file_path, [])
                history = image_history[file_path]
                while len(history) <= idx:
                    history.append(None)
                history[idx] = img_disk_path

    main_window.curr_img_idx = manifest.get("current_image_index", 0)

    original_image_files = manifest.get("original_image_files", [])
    main_window.image_files = [original_to_temp[file] for file in original_image_files]

    main_window.image_states = {
        original_to_temp.get(page, page): row["image_state"]
        for page, row in page_rows.items()
    }

    current_history_index = manifest.get("current_history_index", {})
    main_window.current_history_index = {
        original_to_temp.get(file, file): index for file, index in current_history_index.items()
    }

    displayed_images = manifest.get("displayed_images", [])
    main_window.displayed_images = set(original_to_temp.get(i, i) for i in displayed_images)

    loaded_images = manifest.get("loaded_images", [])
    main_window.loaded_images = [original_to_temp.get(file, file) for file in loaded_images]

    main_window.image_data = {
        original_to_temp.get(file, file): img for file, img in image_data.items()
    }

    main_window.in_memory_history = {
        original_to_temp.get(file, file): imgs for file, imgs in in_memory_history.items()
    }

    main_window.image_history = {
        original_to_temp.get(file_path, file_path): history_list
        for file_path, history_list in image_history.items()
    }

    reconstructed: dict[str, list[dict]] = {}
    for page_path, row in page_rows.items():
        patch_list = row.get("patches") or []
        if not patch_list:
            continue

        new_list: list[dict] = []
        page_folder = os.path.join(unique_patches_dir, os.path.basename(page_path))
        os.makedirs(page_folder, exist_ok=True)
        for idx, patch in enumerate(patch_list):
            png_hash = patch.get("png_hash")
            if not png_hash:
                continue

            ext = ".png"
            if not str(ext).startswith("."):
                ext = f".{ext}"
            patch_disk_path = os.path.join(page_folder, f"{idx}_{png_hash[:12]}{ext}")
            register_lazy_blob_path(project_file, patch_disk_path, str(png_hash))

            new_list.append({"bbox": patch["bbox"], "png_path": patch_disk_path, "hash": patch["hash"], "paint": bool(patch.get("paint"))})

        if new_list:
            reconstructed[page_path] = new_list

    main_window.image_patches = {
        original_to_temp.get(page, page): plist for page, plist in reconstructed.items()
    }

    return manifest.get("llm_extra_context", "")
