"""Per-request native project adapter. Only save after all requested pages succeed."""
import hashlib
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace as NS
from uuid import uuid4

import imkit as imk
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainterPath, QPainterPathStroker
from PIL import Image

from app.controllers.image import ImageStateController
from app.controllers.manual_workflow import ManualWorkflowController
from app.projects.project_state import load_state_from_proj_file, save_state_to_proj_file
from app.projects import archive
from app.projects.native_state import ensure_block_ids, release_blob_paths
from app.path_materialization import ensure_path_materialized
from app.ui.canvas.drawing_manager import DrawingManager
from app.ui.canvas.save_renderer import ImageSaveRenderer
from app.ui.canvas.text.text_item_properties import TextItemProperties
from app.ui.canvas.text_item import OutlineInfo, OutlineType
from modules.detection.processor import TextBlockDetector
from modules.ocr.processor import OCRProcessor
from modules.rendering.render import is_vertical_block, pyside_word_wrap
from modules.utils.archives import make_pdf, natural_sort_key
from modules.utils.file_handler import FileHandler
from modules.utils.language_utils import language_codes, is_no_space_lang
from modules.utils.textblock import TextBlock, sort_blk_list
from pipeline.block_detection import BlockDetectionHandler
from pipeline.inpainting import InpaintingHandler
from .schema import check, Style, IMAGES, COMICS, local_path


def typeset(block, target, style):
    x, y, w, h = map(int, block.xywh)
    align = {"left": Qt.AlignLeft, "center": Qt.AlignCenter, "right": Qt.AlignRight}[style.align]
    direction = Qt.RightToLeft if style.rtl else Qt.LeftToRight
    code = language_codes.get(target, "en")
    vertical = style.vertical if style.vertical is not None else is_vertical_block(block, code)
    outline = QColor(style.outline) if style.outline else None
    width = style.width if outline else 0
    text, size, rw, rh = pyside_word_wrap(
        block.translation, style.font, w, h, style.spacing, width, style.bold, style.italic,
        style.underline, align, direction, style.size, min(style.minimum, style.size),
        vertical, is_no_space_lang(code), return_metrics=True)
    return TextItemProperties(
        text=text, block_id=block.dsh_id, font_family=style.font, font_size=size, text_color=QColor(style.color),
        alignment=align, line_spacing=style.spacing, outline_color=outline, outline_width=width,
        bold=style.bold, italic=style.italic, underline=style.underline, direction=direction,
        position=(x, y), rotation=float(block.angle), transform_origin=block.tr_origin_point,
        width=rw, height=rh, vertical=vertical, selection_outlines=[
            OutlineInfo(0, len(text), outline, width, OutlineType.Full_Document)
        ] if outline else []).to_dict()


class Workspace:
    def __init__(self, path, gui, progress):
        self.path, self.gui, self.progress = path, gui, progress
        self.tmp = tempfile.TemporaryDirectory()
        self.handler = FileHandler()
        self.tools = {"detector": "RT-DETR-v2", "ocr": "Default", "inpainter": "AOT"}
        self.context = ""
        settings = NS(get_llm_settings=lambda: {"extra_context": self.context},
                      get_tool_selection=self.tools.get, is_gpu_enabled=lambda: False,
                      ui=NS(tr=str), get_hd_strategy_settings=lambda: {"strategy": "Resize", "resize_limit": 960})
        self.state = NS(
            temp_dir=self.tmp.name, image_files=[], image_data={}, image_history={}, in_memory_history={},
            image_states={}, settings_page=settings,
            displayed_images=set(), loaded_images=[], lang_mapping={},
            image_patches={}, current_history_index={}, curr_img_idx=0)
        self.controller = NS(main=self.state)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        release_blob_paths(str(self.path), temp_dir=self.tmp.name)
        self.handler.prepare_files([])
        self.tmp.cleanup()

    def load(self):
        check(archive.native(self.path), "Expected a native .mi18n project", 422)
        self.context = load_state_from_proj_file(self.state, str(self.path)) or ""
        check(self.state.image_files, "Empty project")
        return ensure_block_ids(self.state.image_states)

    def save(self):
        if archive.native(self.path):
            self.state._mi18n_source = str(self.path)
        save_state_to_proj_file(self.state, str(self.path))

    def create(self, data, private):
        paths = []
        for raw in data.inputs:
            p = local_path(raw, IMAGES | COMICS, private, directory=True)
            check(p.exists(), "Input does not exist", 422)
            if p.is_dir():
                files = sorted((f for f in p.iterdir() if f.suffix.lower() in IMAGES),
                               key=lambda f: natural_sort_key(f.name))
            else:
                files = [p]
            paths.extend(str(local_path(str(f), IMAGES | COMICS, private)) for f in files)
        files = self.handler.prepare_files(paths)
        check(files and len(files) == len(set(files)), "No images or duplicate input", 422)
        self.handler.pre_materialize()
        self.state.image_files = [*self.state.image_files, *files]
        for n, path in enumerate(files, 1):
            self.progress(n, len(files), "import")
            with Image.open(path) as image:
                size = image.size
                image.verify()
            self.state.image_states[path] = dict(
                page_id=uuid4().hex, viewer_state={}, blk_list=[], brush_strokes=[], skip=False, dsh_size=size,
                source_lang=data.source or "Auto", target_lang=data.target or "Simplified Chinese",
                export_group_name=Path(paths[0]).stem)

    def numbers(self, selection=None):
        total = len(self.state.image_files)
        nums = selection or list(range(1, total+1))
        check(len(set(nums)) == len(nums) and all(1 <= n <= total for n in nums), "Invalid page list", 422)
        return nums

    def key(self, n):
        self.numbers([n])
        return self.state.image_files[n-1]

    def page(self, n):
        return self.state.image_states[self.key(n)]

    def info(self, n, detail=False):
        page = self.page(n)
        key = self.key(n)
        blocks = page["blk_list"]
        view = page["viewer_state"]
        result = dict(page=n, page_id=page["page_id"], name=Path(key).name, source=page.get("source_lang"), target=page.get("target_lang"),
                      skip=page.get("skip", False), detected=len(blocks),
                      recognized=sum(bool(b.text) for b in blocks), translated=sum(bool(b.translation) for b in blocks),
                      masks=len(page["brush_strokes"]), patches=len(self.state.image_patches.get(key, [])),
                      rendered=len(view.get("text_items_state", [])))
        result["processed"] = bool(page.get("dsh_processed") or blocks or result["masks"] or result["patches"]
                                   or page.get("last_clean_strokes")
                                   or result["rendered"] or view.get("rectangles") or result["skip"]
                                   or page.get("dsh_style") or self.state.current_history_index.get(key, 0)
                                   or len(self.state.image_history.get(key, [])) > 1
                                   or (self.state.image_history.get(key) and self.state.image_history[key][0] != key))
        if detail:
            size = page.get("dsh_size")
            if not size:
                ensure_path_materialized(key)
                with Image.open(key) as image:
                    size = image.size
            result["width"], result["height"] = size
            result["blocks"] = [dict(id=b.dsh_id, box=list(map(int, b.xyxy)), angle=float(b.angle),
                                     source_text=b.text, translation=b.translation,
                                     style=getattr(b, "dsh_style", None)) for b in blocks]
            result["style"] = page.get("dsh_style")
        return result

    def status(self):
        pages = [self.info(n) for n in self.numbers()]
        processed = sum(p["processed"] for p in pages)
        has_work = bool(processed or self.context)
        return dict(page_ids=[p["page_id"] for p in pages], page_names=[p["name"] for p in pages], page_count=len(pages), processed_pages=processed, processed=has_work,
                    requires_approval=has_work, current_page=self.state.curr_img_idx+1,
                    **{k: sum(p[k] for p in pages) for k in
                       ("detected", "recognized", "translated", "masks", "patches", "rendered")})

    def image(self, n):
        img = ImageStateController.load_image(self.controller, self.key(n))
        check(img is not None, f"Unreadable image on page {n}")
        return img

    def original(self, n):
        path = self.key(n)
        ensure_path_materialized(path)
        img = imk.read_image(path)
        check(img is not None, f"Unreadable original on page {n}")
        return img

    def composite(self, n, guides=False):
        img = self.image(n)
        page = self.page(n)
        def draw():
            renderer = ImageSaveRenderer(img)
            renderer.apply_patches(self.state.image_patches.get(self.key(n), []))
            renderer.add_state_to_image(page["viewer_state"])
            if guides:
                from PySide6.QtGui import QPen
                # Clean consumes the active strokes. Keep its last mask available for residual checks.
                for stroke in page["brush_strokes"] or page.get("last_clean_strokes") or []:
                    color = QColor(255, 0, 0, 100)
                    if stroke["brush"] == "#80ff0000":
                        item = renderer.scene.addPath(stroke["path"], QPen(Qt.NoPen), color)
                    else:
                        pen = QPen(color, stroke["width"], Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
                        item = renderer.scene.addPath(stroke["path"], pen)
                    item.setZValue(50)
                if page["viewer_state"].get("rectangles"):
                    for block in page["blk_list"]:
                        renderer.scene.addRect(*map(float, block.xywh), QPen(QColor("#00aec9"), 2)).setZValue(51)
            return renderer.render_to_image().copy()
        return self.gui(draw)

    def sync_boxes(self, n):
        page = self.page(n)
        page["viewer_state"]["rectangles"] = ManualWorkflowController._serialize_rectangles_from_blocks(
            None, page["blk_list"])

    def reset_processing(self):
        # The working project keeps the embedded undo snapshot and ledger. Rebuild the
        # editable state solely from original page files and their language selections.
        state = self.state
        for key in state.image_files:
            old = state.image_states[key]
            state.image_states[key] = dict(
                page_id=old["page_id"], source_lang=old.get("source_lang", "Auto"),
                target_lang=old.get("target_lang", "Simplified Chinese"),
                export_group_name=old.get("export_group_name", Path(key).stem),
                blk_list=[], viewer_state={}, brush_strokes=[], skip=False)
        state.image_states = {key: state.image_states[key] for key in state.image_files}
        for data in (state.image_data, state.image_history, state.in_memory_history,
                     state.current_history_index, state.image_patches, state.displayed_images,
                     state.loaded_images):
            data.clear()
        state.curr_img_idx = 0
        self.context = ""

    def process(self, action, data):
        if action == "preprocess":
            self.reset_processing()
            nums = self.numbers()
        else:
            nums = self.numbers(data.pages)
        self.tools.update(ocr=data.ocr, inpainter=data.inpainter)
        detector = TextBlockDetector(self.state.settings_page)
        language = BlockDetectionHandler(self.state)
        cleaner = InpaintingHandler(self.state)
        drawing = NS()
        for index, n in enumerate(nums, 1):
            page = self.page(n)
            for field in ("source", "target", "skip"):
                value = getattr(data, field, None)
                if value is not None:
                    page[field if field == "skip" else field+"_lang"] = value
            if action == "settings":
                if any(field in data.model_fields_set for field in ("source", "target", "skip")):
                    page["dsh_processed"] = True
                continue
            source = page.get("source_lang", "Auto")
            blocks = page["blk_list"]
            view = page["viewer_state"]
            img = self.image(n)
            page["dsh_size"] = (img.shape[1], img.shape[0])
            if action == "clean" and self.state.image_patches.get(self.key(n)):
                # Include earlier repair layers without burning text into the new patch.
                from app.projects.patches import composite
                img = composite(img.copy(), self.state.image_patches[self.key(n)])
            for step in (["detect", "ocr", "segment", "clean"] if action == "preprocess" else [action]):
                self.progress(index, len(nums), step)
                if step == "detect":
                    blocks = sort_blk_list(detector.detect(img), source == "Japanese")
                    for b in blocks:
                        b.dsh_id = uuid4().hex
                    page["blk_list"] = blocks
                    page["brush_strokes"] = []
                    view["text_items_state"] = []
                    self.sync_boxes(n)
                elif step == "ocr" and blocks:
                    language.annotate_language_if_auto(img, blocks, source)
                    processor = OCRProcessor()
                    processor.initialize(self.state, source)
                    processor.process(img, blocks)
                elif step == "segment":
                    strokes = [DrawingManager.make_segmentation_stroke_data(drawing, b, img) for b in blocks]
                    page["brush_strokes"] = [s for s in strokes if s]
                    view["rectangles"] = []
                elif step == "clean":
                    patches = cleaner.inpaint_page_from_saved_strokes(img, page["brush_strokes"], blocks)
                    if patches:
                        page["last_clean_strokes"] = page["brush_strokes"]
                    for patch in patches:
                        name = Path(self.tmp.name) / (uuid4().hex+".png")
                        imk.write_image(str(name), patch["image"])
                        box = list(map(int, patch["bbox"]))
                        digest = hashlib.sha256(name.read_bytes()+str(box).encode()).hexdigest()
                        self.state.image_patches.setdefault(self.key(n), []).append(
                            dict(bbox=box, png_path=str(name), hash=digest))
                    page["brush_strokes"] = []
                elif step == "reset_clean":
                    self.state.image_patches.pop(self.key(n), None)
                elif step == "clear_boxes":
                    blocks.clear()
                    view.update(rectangles=[], text_items_state=[])
            page["dsh_processed"] = True
        return nums

    def edit(self, data, translations=False):
        ids = []
        nums = []
        for item in data.items:
            n = item.page
            page = self.page(n)
            blocks = page["blk_list"]
            b = next((b for b in blocks if b.dsh_id == item.id), None)
            if item.id is None and not translations:
                check(item.box and not item.remove, "New block requires box", 422)
                b = TextBlock(text_class="text_free")
                b.dsh_id = uuid4().hex
                blocks.append(b)
            check(b is not None and b.dsh_id not in ids, "Unknown or duplicate block")
            ids.append(b.dsh_id)
            if n not in nums:
                nums.append(n)
            if translations:
                check(item.expected_source in (None, b.text), "Source text changed")
                b.translation = item.translation
            elif item.remove:
                blocks.remove(b)
            else:
                if item.box:
                    x, y, r, bot = item.box
                    h, w = self.image(n).shape[:2]
                    check(0 <= x < r <= w and 0 <= y < bot <= h, "Invalid box", 422)
                    b.xyxy = np.array(item.box, dtype=np.int32)
                    b.lines = b.segm_pts = b.bubble_xyxy = None
                if item.angle is not None:
                    b.angle = item.angle
                if item.source_text is not None:
                    b.text, b.texts = item.source_text, []
                if item.translation is not None:
                    b.translation = item.translation
                if item.style:
                    b.dsh_style = item.style.model_dump(exclude_unset=True)
        for n in nums:
            self.page(n)["viewer_state"]["text_items_state"] = []
            self.sync_boxes(n)
        if data.render:
            self.render(nums)
        return nums, ids

    def patch(self, data):
        from app.projects.patches import paint, sample_color
        img = self.image(data.page)
        h, w = img.shape[:2]
        key = self.key(data.page)
        patches = self.state.image_patches.get(key, [])
        check(not (data.color and data.sample), "Choose color or sample", 422)
        check(data.mode != "erase" or not (data.color or data.sample), "Erase takes no color", 422)
        rgb = tuple(bytes.fromhex((data.color or "#FFFFFF")[1:]))
        if data.sample:
            x, y = data.sample
            check(0 <= x < w and 0 <= y < h, "Sample outside page", 422)
            rgb = sample_color(img, patches, x, y)
        try:
            result = paint(patches, self.tmp.name, (w, h), data.mode, data.points, data.width, rgb)
        except ValueError as e:
            check(False, str(e), 422)
        self.state.image_patches[key] = result
        return dict(color=None if data.mode == "erase" else "#%02X%02X%02X" % rgb,
                    patch_count=len(result))

    def brush(self, data):
        n = data.page
        page = self.page(n)
        if data.mode == "clear":
            page["brush_strokes"] = []
            return
        h, w = self.image(n).shape[:2]
        check(data.points and all(0 <= x < w and 0 <= y < h for x, y in data.points), "Invalid points", 422)
        line = QPainterPath()
        line.moveTo(*data.points[0])
        for point in data.points[1:]:
            line.lineTo(*point)
        if line.isEmpty():
            x, y = data.points[0]
            line.lineTo(x+0.01, y)
        pen = QPainterPathStroker()
        pen.setWidth(data.width)
        pen.setCapStyle(Qt.RoundCap)
        shape = pen.createStroke(line)
        strokes = page["brush_strokes"]
        if data.mode == "paint":
            strokes.append(dict(path=shape, pen="#ffff0000", brush="#80ff0000", width=2))
        else:
            for s in strokes:
                path = s["path"]
                if s.get("brush") != "#80ff0000":
                    pen.setWidth(s.get("width", 25))
                    path = pen.createStroke(path)
                    s.update(brush="#80ff0000", width=2)
                s["path"] = path.subtracted(shape)
            strokes[:] = [s for s in strokes if not s["path"].isEmpty()]

    def render(self, nums, style=None):
        for i, n in enumerate(nums, 1):
            self.progress(i, len(nums), "render")
            page = self.page(n)
            if style:
                page.setdefault("dsh_style", {}).update(style.model_dump(exclude_unset=True))
            def layout():
                result = []
                for b in page["blk_list"]:
                    if b.translation.strip():
                        effective = Style(**(page.get("dsh_style", {}) | getattr(b, "dsh_style", {})))
                        result.append(typeset(b, page["target_lang"], effective))
                return result
            page["viewer_state"].update(text_items_state=self.gui(layout), rectangles=[])

    def package(self, data, dest):
        nums = self.numbers(data.pages)
        if data.rerender:
            self.render([n for n in nums if not self.page(n).get("skip")], data.style)
        folder = Path(self.tmp.name) / "export"
        folder.mkdir()
        for i, n in enumerate(nums, 1):
            page = self.page(n)
            self.progress(i, len(nums), "export")
            if not page.get("skip") and not data.allow_missing:
                check(not any(b.text.strip() and not b.translation.strip() for b in page["blk_list"]),
                      f"Missing translations on page {n}")
            imk.write_image(str(folder/f"{i:06d}.png"), self.composite(n))
        if dest.suffix.lower() == ".pdf":
            make_pdf(str(folder), output_path=str(dest))
        else:
            with zipfile.ZipFile(dest, "x") as archive:
                for path in sorted(folder.iterdir()):
                    archive.write(path, path.name)
        return nums
