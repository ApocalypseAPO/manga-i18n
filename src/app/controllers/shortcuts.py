from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import QSettings

from app.shortcuts import get_default_shortcuts, get_shortcut_definitions

if TYPE_CHECKING:
    from controller import MangaI18n


class ShortcutController(QtCore.QObject):
    SETTINGS_GROUP = "shortcuts"

    def __init__(self, main: "MangaI18n"):
        super().__init__(main)
        self.main = main
        self._shortcuts: dict[str, QtGui.QShortcut] = {}
        self._register_shortcuts()
        QtWidgets.QApplication.instance().installEventFilter(self)
        main.undo_group.indexChanged.connect(self.refresh_history)
        main.undo_group.activeStackChanged.connect(self.refresh_history)
        self.refresh_history()

    @property
    def page_shortcuts(self):
        return tuple(self._shortcuts[key] for key in ("save_project", "undo", "redo"))

    def eventFilter(self, obj, event):
        # Text editors, spin boxes and QGraphicsTextItem otherwise consume native undo
        # before a WindowShortcut can run. Do not intercept dialogs or other windows.
        if event.type() not in (QtCore.QEvent.ShortcutOverride, QtCore.QEvent.KeyPress):
            return False
        if (not isinstance(obj, QtWidgets.QWidget) or obj.window() is not self.main
                or not self._workspace_is_active() or getattr(self.main, "dsh_locked", False)
                or QtWidgets.QApplication.activeModalWidget() is not None):
            return False
        for shortcut in self.page_shortcuts:
            key = shortcut.key()
            if shortcut.isEnabled() and key.count() == 1 and key[0] == event.keyCombination():
                event.accept()
                if event.type() == QtCore.QEvent.KeyPress:
                    shortcut.activated.emit()
                return True
        return False

    def refresh_history(self, *_):
        stack = self.main.undo_group.activeStack()
        buttons = self.main.undo_tool_group.get_button_group().buttons()
        for i, (verb, key) in enumerate((("撤销", "undo"), ("重做", "redo"))):
            index = (stack.index() - (i == 0)) if stack is not None else -1
            command = stack.command(index) if stack is not None and 0 <= index < stack.count() else None
            title = self._command_title(command) if command is not None else ""
            combo = self._shortcuts[key].key().toString()
            buttons[i].setToolTip(verb + ("：" + title if title else "") + (f" ({combo})" if combo else ""))
            buttons[i].setEnabled(bool(stack and (stack.canUndo() if i == 0 else stack.canRedo())))

    @staticmethod
    def _command_title(cmd):
        labels = {
            "BrushStrokeCommand": "绘制掩膜", "EraseUndoCommand": "擦除掩膜",
            "ClearBrushStrokesCommand": "清空掩膜", "SegmentBoxesCommand": "生成掩膜",
            "AddRectangleCommand": "绘制文本框", "DeleteBoxesCommand": "删除文本框",
            "BoxesChangeCommand": "调整文本框", "ResizeBlocksCommand": "调整文本框尺寸",
            "ClearRectsCommand": "清空文本框", "AddTextItemCommand": "添加译文",
            "ReplaceDetectedBlocksCommand": "检测文本框", "ToggleSkipImagesCommand": "切换跳过本页",
            "TextFormatCommand": "调整文字样式", "PatchInsertCommand": "添加修复补丁",
            "ReplaceBlocksCommand": "替换文字", "SetImageCommand": "编辑图像",
            "inpaint": "清除原文", "draw_segmentation_boxes": "生成掩膜",
            "text_items_rendered": "渲染译文", "render_text": "渲染译文",
            "delete_selected_boxes": "删除文本框",
        }
        name = type(cmd).__name__
        if name in labels:
            return labels[name]
        if cmd.childCount() and cmd.text() not in labels:
            return ShortcutController._command_title(cmd.child(0))
        return labels.get(cmd.text(), cmd.text() or "本页操作")

    def _register_shortcuts(self) -> None:
        for definition in get_shortcut_definitions():
            shortcut = QtGui.QShortcut(self.main)
            shortcut.setContext(QtCore.Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(
                lambda shortcut_id=definition.id: self._activate_shortcut(shortcut_id)
            )
            self._shortcuts[definition.id] = shortcut

        self.apply_shortcuts()

    def apply_shortcuts(self) -> None:
        current_shortcuts = self.get_current_shortcuts()
        for shortcut_id, shortcut in self._shortcuts.items():
            shortcut.setKey(QtGui.QKeySequence(current_shortcuts.get(shortcut_id, "")))

    def get_current_shortcuts(self) -> dict[str, str]:
        shortcuts = get_default_shortcuts()
        settings = QSettings("MangaI18n", "MangaI18n")
        settings.beginGroup(self.SETTINGS_GROUP)
        for definition in get_shortcut_definitions():
            shortcuts[definition.id] = settings.value(
                definition.id,
                shortcuts[definition.id],
                type=str,
            )
        settings.endGroup()
        return shortcuts

    def _activate_shortcut(self, shortcut_id: str) -> None:
        handlers = {
            "save_project": self._save_project,
            "save_current_image": self._save_current_image,
            "undo": self._undo,
            "redo": self._redo,
            "delete_selected_box": self._delete_selected_box,
            "restore_text_blocks": self._restore_text_blocks,
            "toggle_brush_strokes": self._toggle_brush_strokes,
        }
        handler = handlers.get(shortcut_id)
        if handler is not None:
            handler()

    def _workspace_is_active(self) -> bool:
        try:
            return self.main._center_stack.currentWidget() is self.main.main_content_widget
        except Exception:
            return False

    def _is_text_input_focused(self) -> bool:
        focus_widget = QtWidgets.QApplication.focusWidget()
        editable_types = (
            QtWidgets.QLineEdit,
            QtWidgets.QTextEdit,
            QtWidgets.QPlainTextEdit,
            QtWidgets.QAbstractSpinBox,
            QtWidgets.QKeySequenceEdit,
        )
        return isinstance(focus_widget, editable_types)

    def _history(self, redo):
        m = self.main
        if not self._workspace_is_active() or getattr(m, "dsh_locked", False) or m.curr_img_idx < 0:
            return
        stack = m.undo_group.activeStack()
        if stack is None or stack is not m.undo_stacks.get(m.image_files[m.curr_img_idx]):
            return
        m.text_ctrl._commit_pending_text_command()
        if redo and stack.canRedo():
            stack.redo()
        elif not redo and stack.canUndo():
            stack.undo()
        self.refresh_history()

    def _undo(self):
        self._history(False)

    def _redo(self):
        self._history(True)

    def _save_project(self):
        if self._workspace_is_active() and not getattr(self.main, "dsh_locked", False):
            self.main.project_ctrl.thread_save_project()

    def _save_current_image(self) -> None:
        if not self._workspace_is_active():
            return
        self.main.save_browser.click()

    def _delete_selected_box(self) -> None:
        if not self._workspace_is_active() or self._is_text_input_focused():
            return
        self.main.delete_selected_box()

    def _restore_text_blocks(self) -> None:
        if not self._workspace_is_active() or self._is_text_input_focused():
            return
        self.main.restore_text_blocks()

    def _toggle_brush_strokes(self) -> None:
        if not self._workspace_is_active() or self._is_text_input_focused():
            return
        self.main.brush_button.click()
