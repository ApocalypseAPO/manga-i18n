from __future__ import annotations

from typing import TYPE_CHECKING

from app.ui.commands.page import ProcessingPages, PageProcessingCommand
from app.projects.native_state import copy_page
from app.ui.canvas.text.text_item_properties import TextItemProperties
from modules.detection.processor import TextBlockDetector

from modules.rendering.render import pyside_word_wrap, is_vertical_block, get_best_render_area
from modules.utils.common_utils import is_close
from modules.utils.language_utils import get_language_code, is_no_space_lang
from modules.detection.utils.geometry import do_rectangles_overlap
from modules.utils.pipeline_config import validate_ocr, validate_translator
from modules.utils.textblock import sort_blk_list
from modules.utils.translator_utils import is_there_text, format_translations

if TYPE_CHECKING:
    from controller import MangaI18n
    from modules.utils.textblock import TextBlock


class ManualWorkflowController:
    def __init__(self, main: MangaI18n) -> None:
        self.main = main

    def _current_file_path(self) -> str | None:
        if 0 <= self.main.curr_img_idx < len(self.main.image_files):
            return self.main.image_files[self.main.curr_img_idx]
        return None

    def _selected_page_paths(self) -> list[str]:
        return self.main.get_selected_page_paths()

    def _paths(self, single_block=False):
        current = self._current_file_path()
        if not current:
            return []
        selected = self._selected_page_paths()
        return selected if len(selected) > 1 and not single_block else [current]

    def _process(self, title, paths, process, finished=None):
        """Workers edit private copies. Publish each successful page on its own stack."""
        m = self.main
        work = ProcessingPages(m, paths)
        m.loading.show()
        m.disable_hbutton_group()

        def run():
            return [path for path in paths if process(work.pages[path], work.image(path))]

        def ready(changed):
            for path in changed:
                work.publish(path, title)
            if finished and self._current_file_path() in changed:
                finished()

        m.run_threaded(run, ready, m.default_error_handler, m.on_manual_finished)

    def _serialize_rectangles_from_blocks(self, blk_list: list[TextBlock]) -> list[dict]:
        rects: list[dict] = []
        for blk in blk_list:
            x1, y1, x2, y2 = blk.xyxy
            rects.append(
                {
                    "rect": (float(x1), float(y1), float(x2 - x1), float(y2 - y1)),
                    "rotation": float(getattr(blk, "angle", 0)),
                    "transform_origin": tuple(blk.tr_origin_point) if getattr(blk, "tr_origin_point", None) else (0.0, 0.0),
                }
            )
        return rects

    def _serialize_segmentation_strokes(self, blk_list: list[TextBlock], image=None) -> list[dict]:
        strokes: list[dict] = []
        build_stroke = self.main.image_viewer.drawing_manager.make_segmentation_stroke_data
        for blk in blk_list:
            if blk.xyxy is None or len(blk.xyxy) < 4:
                continue
            stroke = build_stroke(blk, image)
            if stroke is not None:
                strokes.append(stroke)
        return strokes

    def _detect(self, state, image):
        handler = self.main.pipeline.block_detection
        if handler.block_detector_cache is None:
            handler.block_detector_cache = TextBlockDetector(self.main.settings_page)
        blocks = handler.block_detector_cache.detect(image)
        if blocks:
            get_best_render_area(blocks, image)
        source = state.get("source_lang", "Auto")
        handler.annotate_language_if_auto(image, blocks, source)
        # Keep translated blocks and their existing layout when detecting missing boxes.
        rendered = {item.get("block_id") for item in state["viewer_state"].get("text_items_state", [])}
        keep = [b for b in state["blk_list"] if b.translation or b.dsh_id in rendered]
        additions = [b for b in blocks if not any(
            do_rectangles_overlap(b.xyxy, old.xyxy, 0.5) for old in keep)]
        state["blk_list"] = sort_blk_list(keep + additions, source == "Japanese")

    def block_detect(self, load_rects=True):
        def detect(state, image):
            if image is None:
                return False
            self._detect(state, image)
            state["viewer_state"]["rectangles"] = (
                self._serialize_rectangles_from_blocks(state["blk_list"]) if load_rects else [])
            return True

        self._process("检测文本框", self._paths(), detect,
                      (lambda: self.main.set_tool("box")) if load_rects else None)

    def finish_ocr_translate(self, single_block=False):
        m = self.main
        if m.blk_list:
            blk = m.curr_tblock if single_block and m.curr_tblock else m.blk_list[0]
            rect = m.rect_item_ctrl.find_corresponding_rect(blk, 0.5)
            if rect:
                m.image_viewer.select_rectangle(rect)
        m.set_tool("box")
        m.on_manual_finished()

    def ocr(self, single_block=False):
        if validate_ocr(self.main):
            self._process_text(False, single_block)

    def translate_image(self, single_block=False):
        self._process_text(True, single_block)

    def _process_text(self, translate, single_block):
        m = self.main
        paths = self._paths(single_block)
        if not paths:
            return
        m.image_ctrl.save_current_image_state()
        if translate:
            if not any(is_there_text(m.image_states[p]["blk_list"]) for p in paths):
                return
            if not all(validate_translator(m, m.image_states[p]["target_lang"]) for p in paths):
                return
        selected = m.pipeline.get_selected_block() if single_block else None
        if single_block and not selected:
            return
        uid = m.text_ctrl.block_id(selected) if selected else None
        settings = m.render_settings() if translate else None

        def process(page, image):
            blocks = page["blk_list"]
            if not blocks or image is None:
                return False
            target = next((b for b in blocks if b.dsh_id == uid), None)
            if single_block and target is None:
                return False
            attr = "translation" if translate else "text"
            old = [getattr(b, attr) for b in blocks]
            action = m.pipeline.translate_image if translate else m.pipeline.OCR_image
            action(single_block, page=page, image=image, selected=target)
            if translate:
                self._layout_translations(page, settings, uid)
            return old != [getattr(b, attr) for b in blocks]

        def select():
            if uid:
                m.curr_tblock = next((b for b in m.blk_list if b.dsh_id == uid), None)
            self.finish_ocr_translate(single_block)

        self._process("翻译" if translate else "识别原文", paths, process, select)

    @staticmethod
    def _layout_translations(page, settings, only_id):
        blocks = [b for b in page["blk_list"] if not only_id or b.dsh_id == only_id]
        lang = get_language_code(page["target_lang"])
        format_translations(blocks, lang, upper_case=settings.upper_case)
        for item in page["viewer_state"].get("text_items_state", []):
            props = TextItemProperties.from_dict(item)
            block = next((b for b in blocks if (
                b.dsh_id == props.block_id if props.block_id else
                is_close(b.xyxy[0], props.position[0], 5) and is_close(b.xyxy[1], props.position[1], 5)
                and is_close(b.angle, props.rotation, 1))), None)
            if not block:
                continue
            item["block_id"] = block.dsh_id
            if not block.translation:
                item["text"] = ""
                continue
            item["text"], item["font_size"] = pyside_word_wrap(
                block.translation, props.font_family, *block.xywh[2:], props.line_spacing,
                props.outline_width, props.bold, props.italic, props.underline, props.alignment,
                props.direction, settings.max_font_size, settings.min_font_size,
                is_vertical_block(block, lang), is_no_space_lang(lang))

    def inpaint_and_set(self):
        m = self.main
        if not m.image_viewer.hasPhoto():
            return
        paths = self._paths()
        work = ProcessingPages(m, paths)
        m.loading.show()
        m.disable_hbutton_group()

        def run():
            results = {}
            for path, page in work.pages.items():
                if page["brush_strokes"]:
                    results[path] = m.pipeline.inpainting.inpaint_page_from_saved_strokes(
                        work.image(path), page["brush_strokes"], page["blk_list"])
            return results

        def ready(results):
            for path, patches in results.items():
                if not patches or not work.valid(path):
                    continue
                stack = m.undo_stacks[path]
                before = work.pages[path]
                after = copy_page(before)
                after["brush_strokes"] = []
                stack.beginMacro("清除原文")
                try:
                    m.image_ctrl.on_inpaint_patches_processed(patches, path, before["brush_strokes"])
                    stack.push(PageProcessingCommand(m, path, "清除掩膜", before, after))
                finally:
                    stack.endMacro()
            if results.get(self._current_file_path()):
                m.layers.open_layer("patches")

        m.run_threaded(run, ready, m.default_error_handler, m.on_manual_finished)

    def load_segmentation_points(self):
        if not self.main.image_viewer.hasPhoto():
            return

        def segment(state, image):
            if image is None:
                return False
            if not state["blk_list"]:
                self._detect(state, image)
            strokes = self._serialize_segmentation_strokes(state["blk_list"], image)
            if not strokes:
                return False
            state["viewer_state"]["rectangles"] = []
            state["brush_strokes"].extend(strokes)
            return True

        self._process("生成掩膜", self._paths(), segment, lambda: self.main.set_tool("brush"))
