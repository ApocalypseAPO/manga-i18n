"""Text history stores identities and values, never a transient scene object."""
from time import monotonic

from PySide6.QtGui import QUndoCommand


class TextEditCommand(QUndoCommand):
    def __init__(self, controller, page_id, block_id, field, before, after):
        super().__init__("修改原文" if field == "text" else "修改译文")
        self.controller = controller
        self.key = (page_id, block_id, field)
        self.group = controller.edit_group
        self.timestamp = monotonic()
        self.before = before
        self.after = after
        self.first = True

    def id(self):
        return 0x54455854

    def mergeWith(self, other):
        if (not isinstance(other, TextEditCommand) or other.key != self.key
                or self.group != other.group or other.timestamp - self.timestamp > 0.4):
            return False
        self.after = other.after
        self.timestamp = other.timestamp
        self.setObsolete(self.before == self.after)
        return True

    def redo(self):
        # The initiating edit is already visible. Reapplying HTML would reset the caret.
        if self.first:
            self.first = False
            return
        self.controller.restore_edit(self.key, self.after)

    def undo(self):
        self.controller.restore_edit(self.key, self.before)
