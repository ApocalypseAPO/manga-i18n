"""Isolate long-running editor operations from the mutable current page."""
from PySide6.QtCore import QSignalBlocker
from PySide6.QtGui import QUndoCommand

from app.projects.native_state import copy_page, ensure_block_ids
from app.ui.dayu_widgets.message import MMessage
from modules.utils.language_utils import to_ui_language_label


class LanguageCommand(QUndoCommand):
    def __init__(self, main, path, before, after):
        super().__init__("修改页面语言")
        self.main, self.path = main, path
        self.before, self.after = before, after

    def apply(self, values):
        m = self.main
        state = m.image_states[self.path]
        state["source_lang"], state["target_lang"] = values
        if m.curr_img_idx >= 0 and m.image_files[m.curr_img_idx] == self.path:
            with QSignalBlocker(m.s_combo), QSignalBlocker(m.t_combo):
                for combo, lang in zip((m.s_combo, m.t_combo), values):
                    combo.setCurrentText(to_ui_language_label(lang, m.reverse_lang_mapping))
            m.text_ctrl.update_text_direction(values[1])

    def redo(self):
        self.apply(self.after)

    def undo(self):
        self.apply(self.before)


class PageProcessingCommand(QUndoCommand):
    """Store just the editable content, never image pixels, navigation or other pages."""
    def __init__(self, main, path, title, before, after):
        super().__init__(title)
        self.main, self.path = main, path
        self.before, self.after = before, after

    def apply(self, snapshot):
        m = self.main
        state = m.image_states[self.path]
        data = copy_page(snapshot)
        state["blk_list"] = data["blk_list"]
        state["brush_strokes"] = data["brush_strokes"]
        view = state.setdefault("viewer_state", {})
        for key in ("text_items_state", "rectangles"):
            view[key] = data["viewer_state"].get(key, [])
        view.pop("push_to_stack", None)
        if m.curr_img_idx >= 0 and m.image_files[m.curr_img_idx] == self.path:
            v = m.image_viewer
            transform, center = v.transform(), v.mapToScene(v.viewport().rect().center())
            m.image_ctrl.load_image_state(self.path)
            v.setTransform(transform)
            v.centerOn(center)

    def redo(self):
        self.apply(self.after)

    def undo(self):
        self.apply(self.before)


class ProcessingPages:
    def __init__(self, main, paths):
        self.main = main
        main.image_ctrl.save_current_image_state()
        ensure_block_ids(main.image_states)
        self.pages = {}
        self.owners = {}
        for path in paths:
            state = main.image_states[path]
            stack = main.undo_stacks[path]
            self.owners[path] = (state["page_id"], stack, getattr(stack, "revision", 0))
            self.pages[path] = copy_page(state)
        self.patches = {path: list(main.image_patches.get(path, [])) for path in paths}

    def image(self, path):
        from app.projects.patches import composite
        image = self.main.image_ctrl.load_image(path)
        return composite(image.copy(), self.patches[path]) if image is not None else None

    def valid(self, path):
        m = self.main
        stack = m.undo_stacks.get(path)
        if (m.image_states.get(path, {}).get("page_id"), stack, getattr(stack, "revision", 0)) != self.owners[path]:
            MMessage.warning("页面已更改，已跳过该页的后台结果", parent=m)
            return False
        return True

    def publish(self, path, title):
        if not self.valid(path):
            return
        m = self.main
        after = self.pages[path]
        ensure_block_ids({path: after})
        before = copy_page(m.image_states[path])
        m.undo_stacks[path].push(PageProcessingCommand(m, path, title, before, after))
