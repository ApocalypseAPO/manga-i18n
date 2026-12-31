from __future__ import annotations

import os
from uuid import uuid4
from weakref import WeakKeyDictionary
from typing import TYPE_CHECKING

from PySide6 import QtCore
from PySide6.QtGui import QColor
from app.ui.canvas.text.editing import apply_text_delta

from app.ui.commands.textformat import TextFormatCommand
from app.ui.commands.box import AddTextItemCommand, ResizeBlocksCommand
from app.ui.commands.text_edit import TextEditCommand
from app.ui.commands.page import LanguageCommand, ProcessingPages
from app.ui.canvas.text_item import TextBlockItem
from app.ui.canvas.text.text_item_properties import TextItemProperties

from modules.utils.textblock import TextBlock
from modules.rendering.render import TextRenderingSettings, is_vertical_block, pyside_word_wrap
from modules.utils.pipeline_config import font_selected
from modules.utils.language_utils import get_language_code, get_layout_direction, is_no_space_lang
from modules.utils.language_utils import to_canonical_language_name
from modules.utils.image_utils import get_smart_text_color
from modules.utils.common_utils import is_close
from modules.utils.translator_utils import format_translations, is_renderable_translation

if TYPE_CHECKING:
    from controller import MangaI18n

class TextController:
    def __init__(self, main: MangaI18n):
        self.main = main

        # List of widgets to block signals for during manual rendering
        self.widgets_to_block = [
            self.main.font_dropdown,
            self.main.font_size_dropdown,
            self.main.line_spacing_dropdown,
            self.main.block_font_color_button,
            self.main.outline_font_color_button,
            self.main.outline_width_dropdown,
            self.main.outline_checkbox
        ]
        self.edit_group = 0
        self._last_item_text = WeakKeyDictionary()
        self._last_item_html = WeakKeyDictionary()
        self._suspend_text_command = False
        self._is_updating_from_edit = False

    def connect_text_item_signals(self, text_item: TextBlockItem, force_reconnect: bool = False):
        if getattr(text_item, "_mi18n_signals_connected", False) and not force_reconnect:
            return

        if force_reconnect:
            try:
                text_item.item_selected.disconnect(self.on_text_item_selected)
            except (TypeError, RuntimeError):
                pass
            try:
                text_item.item_deselected.disconnect(self.on_text_item_deselected)
            except (TypeError, RuntimeError):
                pass
            if hasattr(text_item, "_mi18n_text_changed_slot"):
                try:
                    text_item.text_changed.disconnect(text_item._mi18n_text_changed_slot)
                except (TypeError, RuntimeError):
                    pass
            try:
                text_item.text_highlighted.disconnect(self.set_values_from_highlight)
            except (TypeError, RuntimeError):
                pass
            try:
                text_item.change_undo.disconnect(self.main.rect_item_ctrl.rect_change_undo)
            except (TypeError, RuntimeError):
                pass

        if not hasattr(text_item, "_mi18n_text_changed_slot"):
            text_item._mi18n_text_changed_slot = (
                lambda text, ti=text_item: self.update_text_block_from_item(ti, text)
            )

        text_item.item_selected.connect(self.on_text_item_selected)
        text_item.item_deselected.connect(self.on_text_item_deselected)
        text_item.text_changed.connect(text_item._mi18n_text_changed_slot)
        text_item.text_highlighted.connect(self.set_values_from_highlight)
        text_item.change_undo.connect(self.main.rect_item_ctrl.rect_change_undo)
        self._last_item_text[text_item] = text_item.toPlainText()
        self._last_item_html[text_item] = text_item.document().toHtml()
        text_item._mi18n_signals_connected = True
        self._find_text_block_for_item(text_item)

    def clear_text_edits(self):
        self._commit_pending_text_command()
        self.main.curr_tblock = None
        self.main.curr_tblock_item = None
        self.main.s_text_edit.clear()
        self.main.t_text_edit.clear()

    def on_blk_rendered(self, text: str, font_size: int, blk: TextBlock, image_path: str):
        if self.main.curr_img_idx < 0 or self.main.curr_img_idx >= len(self.main.image_files):
            return
        current_file = self.main.image_files[self.main.curr_img_idx]
        if os.path.normcase(current_file) != os.path.normcase(image_path):
            return

        if not self.main.image_viewer.hasPhoto():
            print("No main image to add to.")
            return

        target_lang = self.main.lang_mapping.get(self.main.t_combo.currentText(), None)
        trg_lng_cd = get_language_code(target_lang)

        render_settings = self.render_settings()
        font_family = render_settings.font_family
        text_color_str = render_settings.color
        text_color = QColor(text_color_str)

        # Smart Color Override
        text_color = get_smart_text_color(blk.font_color, text_color)

        id = render_settings.alignment_id
        alignment = self.main.button_to_alignment[id]
        line_spacing = float(render_settings.line_spacing)
        outline_color_str = render_settings.outline_color
        outline_color = QColor(outline_color_str) if self.main.outline_checkbox.isChecked() else None
        outline_width = float(render_settings.outline_width)
        bold = render_settings.bold
        italic = render_settings.italic
        underline = render_settings.underline
        direction = render_settings.direction
        vertical = is_vertical_block(blk, trg_lng_cd)

        properties = TextItemProperties(
            text=text,
            font_family=font_family,
            font_size=font_size,
            text_color=text_color,
            alignment=alignment,
            line_spacing=line_spacing,
            outline_color=outline_color,
            outline_width=outline_width,
            bold=bold,
            italic=italic,
            underline=underline,
            direction=direction,
            position=(blk.xyxy[0], blk.xyxy[1]),
            rotation=blk.angle,
            vertical=vertical,
        )
        
        text_item = self.main.image_viewer.add_text_item(properties)
        text_item.set_plain_text(text)

        # Update or append the block in the main controller's blk_list
        existing_idx = next(
            (
                i for i, b in enumerate(self.main.blk_list)
                if is_close(b.xyxy[0], blk.xyxy[0], 5) and is_close(b.xyxy[1], blk.xyxy[1], 5)
                and is_close(b.angle, blk.angle, 1)
            ),
            None
        )
        if existing_idx is not None:
            self.main.blk_list[existing_idx] = blk
        else:
            self.main.blk_list.append(blk)

        command = AddTextItemCommand(self.main, text_item)
        self.main.push_command(command)

    def on_text_item_selected(self, text_item: TextBlockItem):
        self._commit_pending_text_command()
        self.main.curr_tblock_item = text_item
        self._last_item_text[text_item] = text_item.toPlainText()
        self._last_item_html[text_item] = text_item.document().toHtml()

        self.main.curr_tblock = self._find_text_block_for_item(text_item)

        # Update both s_text_edit and t_text_edit
        if self.main.curr_tblock:
            self.main.s_text_edit.blockSignals(True)
            self.main.s_text_edit.setPlainText(self.main.curr_tblock.text)
            self.main.s_text_edit.blockSignals(False)

        self.main.t_text_edit.blockSignals(True)
        # Display the manuscript consistently, regardless of how this block was selected.
        self.main.t_text_edit.setPlainText(
            self.main.curr_tblock.translation if self.main.curr_tblock else text_item.toPlainText())
        self.main.t_text_edit.blockSignals(False)

        self.set_values_for_blk_item(text_item)

    def on_text_item_deselected(self):
        self._commit_pending_text_command()
        selected_items = self.main.image_viewer.get_selected_text_items()
        if selected_items:
            if self.main.curr_tblock_item not in selected_items:
                self.on_text_item_selected(selected_items[-1])
            return
        self.clear_text_edits()

    def _selected_text_items(self) -> list[TextBlockItem]:
        selected_items = self.main.image_viewer.get_selected_text_items()
        if selected_items:
            return selected_items
        return [self.main.curr_tblock_item] if self.main.curr_tblock_item else []

    def _apply_format_to_selected(self, macro_name: str, apply_fn):
        items = self._selected_text_items()
        if not items:
            return

        commands = []
        for item in items:
            command = TextFormatCommand(self.main.image_viewer, item)
            apply_fn(item)
            command.finalize_new_state()
            commands.append(command)

        stack = self.main.undo_group.activeStack()
        if stack is None:
            return

        if len(commands) > 1:
            stack.beginMacro(macro_name)
        try:
            for command in commands:
                stack.push(command)
        finally:
            if len(commands) > 1:
                stack.endMacro()

        if self.main.curr_tblock_item in items:
            self.set_values_for_blk_item(self.main.curr_tblock_item)

    def update_text_block(self):
        blk = self.main.curr_tblock
        if blk is not None:
            before = (blk.text, None)
            blk.text = self.main.s_text_edit.toPlainText()
            self._record_edit(blk, "text", before, (blk.text, None))

    def update_text_block_from_edit(self):
        blk = self.main.curr_tblock
        item = self.main.curr_tblock_item
        if not blk and not item:
            return
        new = self.main.t_text_edit.toPlainText()
        if item is not None and item in self.main.image_viewer.text_items:
            before = (blk.translation if blk else item.toPlainText(), item.toHtml())
            self._is_updating_from_edit = True
            try:
                apply_text_delta(item.document(), new)
            finally:
                self._is_updating_from_edit = False
            self._remember(item)
            after = (new, item.toHtml())
        else:
            if blk is None:
                return
            item = None
            before, after = (blk.translation, None), (new, None)
        if blk is not None:
            blk.translation = new
        self._record_edit(blk, "translation", before, after, item)

    def _remember(self, item):
        self._last_item_text[item] = item.toPlainText()
        self._last_item_html[item] = item.toHtml()

    def update_text_block_from_item(self, text_item: TextBlockItem, new_text: str):
        if (self._suspend_text_command or self._is_updating_from_edit
                or text_item not in self.main.image_viewer.text_items):
            return
        old = self._last_item_text.get(text_item, new_text)
        old_html = self._last_item_html.get(text_item)
        self._remember(text_item)
        if old == new_text:
            return  # A font/style change has its own command.
        blk = self._find_text_block_for_item(text_item)
        before = (blk.translation if blk else old, old_html)
        if blk:
            blk.translation = new_text
        if self.main.curr_tblock_item == text_item:
            self.main.curr_tblock = blk
            self._set_field(self.main.t_text_edit, new_text)
        self._record_edit(blk, "translation", before, (new_text, text_item.toHtml()), text_item)

    def save_src_trg(self):
        source_lang = to_canonical_language_name(self.main.s_combo.currentText(), self.main.lang_mapping)
        target_lang = to_canonical_language_name(self.main.t_combo.currentText(), self.main.lang_mapping)
        
        if self.main.curr_img_idx >= 0:
            path = self.main.image_files[self.main.curr_img_idx]
            self._change_language(path, (source_lang, target_lang))
        else:
            self.update_text_direction(target_lang)

    def _change_language(self, path, values):
        state = self.main.image_states[path]
        before = state.get("source_lang", "Auto"), state.get("target_lang", "English")
        if before == values:
            return
        command = LanguageCommand(self.main, path, before, values)
        stack = self.main.undo_stacks.get(path)
        if stack is not None:
            stack.push(command)
        else:
            command.redo()
            self.main.mark_project_dirty()

    def update_text_direction(self, target_lang):
        target_en = self.main.lang_mapping.get(target_lang, target_lang)
        t_direction = get_layout_direction(target_en)
        t_text_option = self.main.t_text_edit.document().defaultTextOption()
        t_text_option.setTextDirection(t_direction)
        self.main.t_text_edit.document().setDefaultTextOption(t_text_option)

    def set_src_trg_all(self):
        if getattr(self.main, "dsh_editing_page", False):
            return
        values = tuple(to_canonical_language_name(combo.currentText(), self.main.lang_mapping)
                       for combo in (self.main.s_combo, self.main.t_combo))
        for path in self.main.image_files:
            self._change_language(path, values)

    def change_all_blocks_size(self, diff: int):
        if len(self.main.blk_list) == 0:
            return
        command = ResizeBlocksCommand(self.main, self.main.blk_list, diff)
        stack = self.main.undo_group.activeStack()
        if stack:
            stack.push(command)
        else:
            command.redo()
            self.main.mark_project_dirty()

    @staticmethod
    def block_id(blk):
        if not getattr(blk, "dsh_id", None):
            blk.dsh_id = uuid4().hex
        return blk.dsh_id

    def _find_text_block_for_item(self, text_item):
        if text_item is None:
            return None
        uid = getattr(text_item, "block_id", None)
        if uid:
            return next((b for b in self.main.blk_list if getattr(b, "dsh_id", None) == uid), None)
        # Bind once on creation, including items created by the renderer.
        x, y = int(text_item.pos().x()), int(text_item.pos().y())
        blk = next((b for b in self.main.blk_list
                    if is_close(b.xyxy[0], x, 5) and is_close(b.xyxy[1], y, 5)
                    and is_close(b.angle, text_item.rotation(), 1)), None)
        if blk is not None:
            text_item.block_id = self.block_id(blk)
        return blk

    def _commit_pending_text_command(self):
        # Edits are pushed synchronously. End the merge window on save, navigation or undo.
        self.edit_group += 1

    def _record_edit(self, blk, field, before, after, item=None):
        m = self.main
        if before == after or self._suspend_text_command or m.curr_img_idx < 0:
            return
        path = m.image_files[m.curr_img_idx]
        state = m.image_states[path]
        if blk is not None:
            uid = self.block_id(blk)
        else:
            uid = getattr(item, "block_id", None) or uuid4().hex
        if item is not None:
            item.block_id = uid
        stack = m.undo_stacks.get(path)
        if stack is None:
            m.mark_project_dirty()
            return
        stack.push(TextEditCommand(self, state["page_id"], uid, field, before, after))

    @staticmethod
    def _set_field(widget, value):
        if widget.toPlainText() != value:
            with QtCore.QSignalBlocker(widget):
                widget.setPlainText(value or "")

    def restore_edit(self, key, value):
        m = self.main
        page_id, uid, field = key
        text, html = value
        if m.curr_img_idx < 0 or m.image_states[m.image_files[m.curr_img_idx]]["page_id"] != page_id:
            return
        blk = next((b for b in m.blk_list if getattr(b, "dsh_id", None) == uid), None)
        if field == "text":
            if blk is not None:
                blk.text = text
                if m.curr_tblock is blk:
                    self._set_field(m.s_text_edit, text)
            return
        item = next((i for i in m.image_viewer.text_items if getattr(i, "block_id", None) == uid), None)
        self.apply_text_from_command(item, text, html=html, blk=blk)
        if blk is not None and m.curr_tblock is blk:
            self._set_field(m.t_text_edit, text)

    def apply_text_from_command(self, text_item: TextBlockItem, text: str,
                                html: str | None = None, blk: TextBlock | None = None):
        self._suspend_text_command = True
        try:
            if text_item and text_item in self.main.image_viewer._scene.items():
                if html is not None:
                    if text_item.document().toHtml() != html:
                        text_item.document().setHtml(html)
                elif text_item.toPlainText() != text:
                    text_item.set_plain_text(text)
            if blk is None:
                blk = self._find_text_block_for_item(text_item)
            if blk:
                blk.translation = text
            if text_item is not None and self.main.curr_tblock_item == text_item:
                self.main.curr_tblock = blk
                # Only update if the text is actually different to avoid cursor reset
                if self.main.t_text_edit.toPlainText() != text:
                    self.main.t_text_edit.blockSignals(True)
                    self.main.t_text_edit.setPlainText(text)
                    self.main.t_text_edit.blockSignals(False)
        finally:
            self._suspend_text_command = False
        if text_item:
            self._remember(text_item)

    # Formatting actions
    def on_font_dropdown_change(self, font_family: str):
        if self._selected_text_items() and font_family:
            font_size = int(self.main.font_size_dropdown.currentText())
            self._apply_format_to_selected(
                "change_text_font",
                lambda item: item.set_font(font_family, font_size),
            )

    def on_font_size_change(self, font_size: str):
        if self._selected_text_items() and font_size:
            font_size = float(font_size)
            self._apply_format_to_selected(
                "change_text_font_size",
                lambda item: item.set_font_size(font_size),
            )

    def on_line_spacing_change(self, line_spacing: str):
        if self.main.curr_tblock_item and line_spacing:
            item = self.main.curr_tblock_item
            command = TextFormatCommand(self.main.image_viewer, item)
            spacing = float(line_spacing)
            item.set_line_spacing(spacing)
            command.finalize_new_state()
            self.main.push_command(command)

    def on_font_color_change(self):
        font_color = self.main.get_color()
        if font_color and font_color.isValid():
            self.main.block_font_color_button.setStyleSheet(
                f"background-color: {font_color.name()}; border: none; border-radius: 5px;"
            )
            self.main.block_font_color_button.setProperty('selected_color', font_color.name())
            if self._selected_text_items():
                self._apply_format_to_selected(
                    "change_text_color",
                    lambda item: item.set_color(font_color),
                )

    def left_align(self):
        if self.main.curr_tblock_item:
            item = self.main.curr_tblock_item
            command = TextFormatCommand(self.main.image_viewer, item)
            item.set_alignment(QtCore.Qt.AlignmentFlag.AlignLeft)
            command.finalize_new_state()
            self.main.push_command(command)

    def center_align(self):
        if self.main.curr_tblock_item:
            item = self.main.curr_tblock_item
            command = TextFormatCommand(self.main.image_viewer, item)
            item.set_alignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            command.finalize_new_state()
            self.main.push_command(command)

    def right_align(self):
        if self.main.curr_tblock_item:
            item = self.main.curr_tblock_item
            command = TextFormatCommand(self.main.image_viewer, item)
            item.set_alignment(QtCore.Qt.AlignmentFlag.AlignRight)
            command.finalize_new_state()
            self.main.push_command(command)

    def bold(self):
        if self.main.curr_tblock_item:
            item = self.main.curr_tblock_item
            command = TextFormatCommand(self.main.image_viewer, item)
            state = self.main.bold_button.isChecked()
            item.set_bold(state)
            command.finalize_new_state()
            self.main.push_command(command)

    def italic(self):
        if self.main.curr_tblock_item:
            item = self.main.curr_tblock_item
            command = TextFormatCommand(self.main.image_viewer, item)
            state = self.main.italic_button.isChecked()
            item.set_italic(state)
            command.finalize_new_state()
            self.main.push_command(command)

    def underline(self):
        if self.main.curr_tblock_item:
            item = self.main.curr_tblock_item
            command = TextFormatCommand(self.main.image_viewer, item)
            state = self.main.underline_button.isChecked()
            item.set_underline(state)
            command.finalize_new_state()
            self.main.push_command(command)

    def on_outline_color_change(self):
        outline_color = self.main.get_color()
        if outline_color and outline_color.isValid():
            self.main.outline_font_color_button.setStyleSheet(
                f"background-color: {outline_color.name()}; border: none; border-radius: 5px;"
            )
            self.main.outline_font_color_button.setProperty('selected_color', outline_color.name())
            outline_width = float(self.main.outline_width_dropdown.currentText())

            if self.main.curr_tblock_item and self.main.outline_checkbox.isChecked():
                item = self.main.curr_tblock_item
                command = TextFormatCommand(self.main.image_viewer, item)
                item.set_outline(outline_color, outline_width)
                command.finalize_new_state()
                self.main.push_command(command)

    def on_outline_width_change(self, outline_width):
        if self.main.curr_tblock_item and self.main.outline_checkbox.isChecked():
            item = self.main.curr_tblock_item
            command = TextFormatCommand(self.main.image_viewer, item)
            outline_width = float(self.main.outline_width_dropdown.currentText())
            color_str = self.main.outline_font_color_button.property('selected_color')
            color = QColor(color_str)
            item.set_outline(color, outline_width)
            command.finalize_new_state()
            self.main.push_command(command)

    def toggle_outline_settings(self, state):
        enabled = True if state == 2 else False
        if self.main.curr_tblock_item:
            item = self.main.curr_tblock_item
            command = TextFormatCommand(self.main.image_viewer, item)
            if not enabled:
                item.set_outline(None, None)
            else:
                outline_width = float(self.main.outline_width_dropdown.currentText())
                color_str = self.main.outline_font_color_button.property('selected_color')
                color = QColor(color_str)
                item.set_outline(color, outline_width)
            command.finalize_new_state()
            self.main.push_command(command)

    # Widget helpers
    def block_text_item_widgets(self, widgets):
        # Block signals
        for widget in widgets:
            widget.blockSignals(True)

        # Block Signals is buggy for these, so use disconnect/connect
        self.main.bold_button.clicked.disconnect(self.bold)
        self.main.italic_button.clicked.disconnect(self.italic)
        self.main.underline_button.clicked.disconnect(self.underline)

        self.main.alignment_tool_group.get_button_group().buttons()[0].clicked.disconnect(self.left_align)
        self.main.alignment_tool_group.get_button_group().buttons()[1].clicked.disconnect(self.center_align)
        self.main.alignment_tool_group.get_button_group().buttons()[2].clicked.disconnect(self.right_align)

    def unblock_text_item_widgets(self, widgets):
        # Unblock signals
        for widget in widgets:
            widget.blockSignals(False)

        self.main.bold_button.clicked.connect(self.bold)
        self.main.italic_button.clicked.connect(self.italic)
        self.main.underline_button.clicked.connect(self.underline)

        self.main.alignment_tool_group.get_button_group().buttons()[0].clicked.connect(self.left_align)
        self.main.alignment_tool_group.get_button_group().buttons()[1].clicked.connect(self.center_align)
        self.main.alignment_tool_group.get_button_group().buttons()[2].clicked.connect(self.right_align)

    def set_values_for_blk_item(self, text_item: TextBlockItem):

        self.block_text_item_widgets(self.widgets_to_block)

        try:
            # Set values
            self.main.set_font(text_item.font_family)
            self.main.font_size_dropdown.setCurrentText(str(int(text_item.font_size)))

            self.main.line_spacing_dropdown.setCurrentText(str(text_item.line_spacing))

            self.main.block_font_color_button.setStyleSheet(
                f"background-color: {text_item.text_color.name()}; border: none; border-radius: 5px;"
            )
            self.main.block_font_color_button.setProperty('selected_color', text_item.text_color.name())

            if text_item.outline_color is not None:
                self.main.outline_font_color_button.setStyleSheet(
                    f"background-color: {text_item.outline_color.name()}; border: none; border-radius: 5px;"
                )
                self.main.outline_font_color_button.setProperty('selected_color', text_item.outline_color.name())
            else:
                self.main.outline_font_color_button.setStyleSheet(
                    "background-color: white; border: none; border-radius: 5px;"
                )
                self.main.outline_font_color_button.setProperty('selected_color', '#ffffff')

            self.main.outline_width_dropdown.setCurrentText(str(text_item.outline_width))
            self.main.outline_checkbox.setChecked(text_item.outline)

            self.main.bold_button.setChecked(text_item.bold)
            self.main.italic_button.setChecked(text_item.italic)
            self.main.underline_button.setChecked(text_item.underline)

            alignment_to_button = {
                QtCore.Qt.AlignmentFlag.AlignLeft: 0,
                QtCore.Qt.AlignmentFlag.AlignCenter: 1,
                QtCore.Qt.AlignmentFlag.AlignRight: 2,
            }

            alignment = text_item.alignment
            button_group = self.main.alignment_tool_group.get_button_group()

            if alignment in alignment_to_button:
                button_index = alignment_to_button[alignment]
                button_group.buttons()[button_index].setChecked(True)

        finally:
            self.unblock_text_item_widgets(self.widgets_to_block)

    def set_values_from_highlight(self, item_highlighted = None):

        self.block_text_item_widgets(self.widgets_to_block)

        # Attributes
        font_family = item_highlighted['font_family']
        font_size = item_highlighted['font_size']
        text_color =  item_highlighted['text_color']

        outline_color = item_highlighted['outline_color']
        outline_width =  item_highlighted['outline_width']
        outline = item_highlighted['outline']

        bold = item_highlighted['bold']
        italic =  item_highlighted['italic']
        underline = item_highlighted['underline']

        alignment = item_highlighted['alignment']

        try:
            # Set values
            self.main.set_font(font_family) if font_family else None
            self.main.font_size_dropdown.setCurrentText(str(int(font_size))) if font_size else None

            if text_color is not None:
                self.main.block_font_color_button.setStyleSheet(
                    f"background-color: {text_color}; border: none; border-radius: 5px;"
                )
                self.main.block_font_color_button.setProperty('selected_color', text_color)

            if outline_color is not None:
                self.main.outline_font_color_button.setStyleSheet(
                    f"background-color: {outline_color}; border: none; border-radius: 5px;"
                )
                self.main.outline_font_color_button.setProperty('selected_color', outline_color)
            else:
                self.main.outline_font_color_button.setStyleSheet(
                    "background-color: white; border: none; border-radius: 5px;"
                )
                self.main.outline_font_color_button.setProperty('selected_color', '#ffffff')

            self.main.outline_width_dropdown.setCurrentText(str(outline_width)) if outline_width else None
            self.main.outline_checkbox.setChecked(outline)

            self.main.bold_button.setChecked(bold)
            self.main.italic_button.setChecked(italic)
            self.main.underline_button.setChecked(underline)

            alignment_to_button = {
                QtCore.Qt.AlignmentFlag.AlignLeft: 0,
                QtCore.Qt.AlignmentFlag.AlignCenter: 1,
                QtCore.Qt.AlignmentFlag.AlignRight: 2,
            }

            button_group = self.main.alignment_tool_group.get_button_group()

            if alignment in alignment_to_button:
                button_index = alignment_to_button[alignment]
                button_group.buttons()[button_index].setChecked(True)

        finally:
            self.unblock_text_item_widgets(self.widgets_to_block)

    # Rendering
    def render_text(self):
        selected_paths = self.main.manual_workflow_ctrl._paths()
        if self.main.image_viewer.hasPhoto() and selected_paths:
            self.main.set_tool(None)
            if not font_selected(self.main):
                return
            self.clear_text_edits()
            self.main.loading.setVisible(True)
            self.main.disable_hbutton_group()

            work = ProcessingPages(self.main, selected_paths)
            render_settings = self.render_settings()
            upper = render_settings.upper_case
            line_spacing = float(self.main.line_spacing_dropdown.currentText())
            font_family = self.main.font_dropdown.currentText()
            outline_width = float(self.main.outline_width_dropdown.currentText())
            bold = self.main.bold_button.isChecked()
            italic = self.main.italic_button.isChecked()
            underline = self.main.underline_button.isChecked()
            align_id = self.main.alignment_tool_group.get_dayu_checked()
            alignment = self.main.button_to_alignment[align_id]
            direction = render_settings.direction
            max_font_size = self.main.settings_page.get_max_font_size()
            min_font_size = self.main.settings_page.get_min_font_size()
            setting_font_color = QColor(render_settings.color)
            outline_color = (
                QColor(render_settings.outline_color)
                if render_settings.outline
                else None
            )

            def render_selected_pages() -> set[str]:
                updated_paths: set[str] = set()
                for file_path in selected_paths:
                    state = work.pages[file_path]
                    blk_list = state.get("blk_list", [])
                    if not blk_list:
                        continue

                    trg_lng_cd = get_language_code(state["target_lang"])
                    viewer_state = state.setdefault("viewer_state", {})
                    existing_text_items = list(viewer_state.get("text_items_state", []))
                    existing_keys = {
                        (
                            int(item.get("position", (0, 0))[0]),
                            int(item.get("position", (0, 0))[1]),
                            float(item.get("rotation", 0)),
                        )
                        for item in existing_text_items
                    }

                    existing_ids = {i.get("block_id") for i in existing_text_items}
                    new_text_items_state = []
                    for blk in blk_list:
                        blk_key = (int(blk.xyxy[0]), int(blk.xyxy[1]), float(blk.angle))
                        if blk.dsh_id in existing_ids or blk_key in existing_keys:
                            continue
                        format_translations([blk], trg_lng_cd, upper_case=upper)

                        x1, y1, block_width, block_height = blk.xywh
                        translation = blk.translation
                        if not is_renderable_translation(translation):
                            continue

                        vertical = is_vertical_block(blk, trg_lng_cd)
                        wrapped, font_size, rendered_width, rendered_height = pyside_word_wrap(
                            translation,
                            font_family,
                            block_width,
                            block_height,
                            line_spacing,
                            outline_width,
                            bold,
                            italic,
                            underline,
                            alignment,
                            direction,
                            max_font_size,
                            min_font_size,
                            vertical,
                            is_no_space_lang(trg_lng_cd),
                            return_metrics=True,
                        )

                        font_color = get_smart_text_color(blk.font_color, setting_font_color)
                        text_props = TextItemProperties(
                            text=wrapped, block_id=blk.dsh_id,
                            font_family=font_family,
                            font_size=font_size,
                            text_color=font_color,
                            alignment=alignment,
                            line_spacing=line_spacing,
                            outline_color=outline_color,
                            outline_width=outline_width,
                            bold=bold,
                            italic=italic,
                            underline=underline,
                            direction=direction,
                            position=(x1, y1),
                            rotation=blk.angle,
                            scale=1.0,
                            transform_origin=blk.tr_origin_point if blk.tr_origin_point else (0, 0),
                            width=rendered_width,
                            height=rendered_height,
                            vertical=vertical,
                        )
                        new_text_items_state.append(text_props.to_dict())

                    if new_text_items_state:
                        viewer_state["text_items_state"] = existing_text_items + new_text_items_state
                        viewer_state["rectangles"] = []
                        state["blk_list"] = blk_list
                        updated_paths.add(file_path)

                return updated_paths

            def on_selected_render_ready(updated_paths: set[str]) -> None:
                for path in updated_paths:
                    work.publish(path, "渲染译文")
                if self.main.layers.file in updated_paths:
                    self.main.layers.open_layer("text")

            self.main.run_threaded(
                render_selected_pages,
                on_selected_render_ready,
                self.main.default_error_handler,
                self.main.on_manual_finished,
            )
            return

    def render_settings(self) -> TextRenderingSettings:
        target_lang = self.main.lang_mapping.get(self.main.t_combo.currentText(), None)
        direction = get_layout_direction(target_lang)

        return TextRenderingSettings(
            alignment_id = self.main.alignment_tool_group.get_dayu_checked(),
            font_family = self.main.font_dropdown.currentText(),
            min_font_size = int(self.main.settings_page.ui.min_font_spinbox.value()),
            max_font_size = int(self.main.settings_page.ui.max_font_spinbox.value()),
            color = self.main.block_font_color_button.property('selected_color'),
            upper_case = self.main.settings_page.ui.uppercase_checkbox.isChecked(),
            outline = self.main.outline_checkbox.isChecked(),
            outline_color = self.main.outline_font_color_button.property('selected_color'),
            outline_width = self.main.outline_width_dropdown.currentText(),
            bold = self.main.bold_button.isChecked(),
            italic = self.main.italic_button.isChecked(),
            underline = self.main.underline_button.isChecked(),
            line_spacing = self.main.line_spacing_dropdown.currentText(),
            direction = direction
        )
