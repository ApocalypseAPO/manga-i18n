from PySide6.QtCore import QSignalBlocker
from PySide6.QtGui import QUndoCommand

from .base import RectCommandBase


class TextFormatCommand(QUndoCommand, RectCommandBase):
    def __init__(self, viewer, item):
        super().__init__("调整文字样式")
        self.viewer = viewer
        self.item = item
        self.before = self.save_txt_item_properties(item)
        self.after = None
        self.first = True

    def finalize_new_state(self):
        self.after = self.save_txt_item_properties(self.item)
        self.item = None

    def _apply(self, old, new):
        item = self.find_matching_txt_item(self.viewer._scene, old)
        if item is None:
            return
        # Replaying an old __dict__ would resurrect a deleted scene's signal handlers.
        with QSignalBlocker(item):
            for name in ("font_family", "font_size", "text_color", "alignment", "line_spacing",
                         "outline_color", "outline_width", "outline", "bold", "italic",
                         "underline", "direction"):
                setattr(item, name, getattr(new, name))
            item.selection_outlines = list(new.selection_outlines)
            item.set_text(new.text, new.width)
            item.update()
        controller = self.viewer.layers.main.text_ctrl
        controller._remember(item)
        if controller.main.curr_tblock_item is item:
            controller.set_values_for_blk_item(item)

    def redo(self):
        if self.first:
            self.first = False
            return
        self._apply(self.before, self.after)

    def undo(self):
        self._apply(self.after, self.before)
