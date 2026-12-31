import os
import hashlib
import uuid
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QBitmap, QImage, QPainterPath, QRegion, QUndoCommand
from PySide6.QtWidgets import QGraphicsPixmapItem
from .base import PatchCommandBase
import imkit as imk


def patch_stroke(patch):
    """Convert an automatic raster mask into an editable page-local path on the GUI thread."""
    x, y, w, h = patch["bbox"]
    packed = np.packbits(patch["mask"] > 0, axis=1)
    bitmap = QImage(packed.data, w, h, packed.strides[0], QImage.Format_Mono)
    bitmap.setColorTable([0xffffffff, 0xff000000])
    path = QPainterPath()
    path.addRegion(QRegion(QBitmap.fromImage(bitmap)))
    path.setFillRule(Qt.WindingFill)
    path.translate(x, y)
    return dict(path=path, pen="#ffff0000", brush="#80ff0000", width=2)


class SetPatchesCommand(QUndoCommand):
    """Retain original ordering, including overlapping repairs, for undo/redo."""
    def __init__(self, main, path, after, title):
        super().__init__(title)
        self.main = main
        self.path = path
        self.before = list(main.image_patches.get(path, []))
        self.after = after

    def _set(self, patches):
        main = self.main
        main.image_patches[self.path] = list(patches)
        main.in_memory_patches.pop(self.path, None)
        if main.layers.file == self.path:
            scene = main.image_viewer._scene
            for item in scene.items():
                if isinstance(item, QGraphicsPixmapItem) and item.data(PatchCommandBase.HASH_KEY) is not None:
                    scene.removeItem(item)
            main.image_ctrl.load_patch_state(self.path)

    def redo(self):
        self._set(self.after)

    def undo(self):
        self._set(self.before)

class RemovePatchesCommand(SetPatchesCommand):
    def __init__(self, main, path, index):
        patches = main.image_patches[path]
        after = [] if index is None else patches[:index] + patches[index+1:]
        super().__init__(main, path, after, "移除修复补丁")


class PatchInsertCommand(QUndoCommand, PatchCommandBase):
    """
    A single command that inserts **one patch-group** (the patches created by a
    single inpaint call) and is fully undo/redo-able and serialisable.
    """
    def __init__(self, main_window, patches, file_path, display=True, strokes=None):
        super().__init__("Insert patches")
        self.main_window = main_window
        self.viewer = main_window.image_viewer
        self.scene = self.viewer._scene
        self.file_path = file_path     # page the patches belong to
        self.display = display
        self.strokes = strokes or [patch_stroke(p) for p in patches if "mask" in p]
        self.previous_strokes = main_window.image_states.get(file_path, {}).get("last_clean_strokes")

        # prepare lists of patch properties with composite hashes for deduplication
        self.properties_list = []
        for idx, patch in enumerate(patches):
            # Extract data from patch dictionary
            bbox = patch['bbox']
            patch_img = patch['image']

            # spill every image patch to a temp PNG (if not already on disk)
            sub_dir = os.path.join(main_window.temp_dir,
                                   "inpaint_patches",
                                   os.path.basename(file_path))
            os.makedirs(sub_dir, exist_ok=True)
            png_path = os.path.join(sub_dir, f"patch_{uuid.uuid4().hex[:8]}_{idx}.png")
            imk.write_image(png_path, patch_img)

            # compute a composite hash of the image and its bounding box for deduplication
            with open(png_path, 'rb') as f:
                img_bytes = f.read()
            bbox_bytes = str(bbox).encode('utf-8')
            img_hash = hashlib.sha256(img_bytes + bbox_bytes).hexdigest()

            prop = {
                'bbox': bbox,
                'png_path': png_path,
                'hash': img_hash
            }
            
                
            self.properties_list.append(prop)

    def _register_patches(self):
        # Ensure top-level storage exists
        patches_list = self.main_window.image_patches.setdefault(self.file_path, [])
        if self.display:
            mem_list = self.main_window.in_memory_patches.setdefault(self.file_path, [])

        for prop in self.properties_list:
            # skip duplicates by composite hash
            if any(p['hash'] == prop['hash'] for p in patches_list):
                continue

            # add to persistent store
            patch_entry = {
                'bbox': prop['bbox'],
                'png_path': prop['png_path'],
                'hash': prop['hash']
            }
            patches_list.append(patch_entry)

            # only load into memory if being displayed
            if self.display:
                img_data = imk.read_image(prop['png_path'])
                mem_list.append({
                    'bbox': prop['bbox'],
                    'image': img_data,
                    'hash': prop['hash']
                })

    def _unregister_patches(self):
        patches_list = self.main_window.image_patches.get(self.file_path, [])
        if self.display:
            mem_list = self.main_window.in_memory_patches.get(self.file_path, [])

        for prop in self.properties_list:
            patches_list[:] = [p for p in patches_list if p['hash'] != prop['hash']]
            if self.display:
                mem_list[:] = [p for p in mem_list if p['hash'] != prop['hash']]

    def _draw_pixmaps(self):
        # only draw when display=True
        if not self.display:
            return
        
        # add new patch items
        for prop in self.properties_list:
            item = self.find_matching_item(self.scene, prop)
            if item is None:
                item = self.create_patch_item(prop, self.viewer)
    def _remove_pixmaps(self):
        # only remove when display=True
        if not self.display:
            return
        # remove items matching each prop
        for prop in self.properties_list:
            existing = self.find_matching_item(self.scene, prop)
            if existing:
                self.scene.removeItem(existing)

    def redo(self):
        if self.strokes:
            self.main_window.image_states[self.file_path]["last_clean_strokes"] = self.strokes
        self._register_patches()
        self._draw_pixmaps()
        self.display = True

    def undo(self):
        if self.strokes:
            state = self.main_window.image_states[self.file_path]
            if self.previous_strokes:
                state["last_clean_strokes"] = self.previous_strokes
            else:
                state.pop("last_clean_strokes", None)
        self._remove_pixmaps()
        self._unregister_patches()
