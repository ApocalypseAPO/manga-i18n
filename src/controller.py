import os
import requests
import numpy as np
import shutil
import tempfile
from typing import Callable, Tuple

from PySide6 import QtCore, QtWidgets
from PySide6.QtCore import QThreadPool
from PySide6.QtGui import QUndoGroup, QUndoStack

from app.ui.main_window import MangaI18nUI
from app.ui.messages import Messages

from app.ui.canvas.text_item import TextBlockItem
from app.ui.commands.box import DeleteBoxesCommand

from modules.utils.textblock import TextBlock
from modules.utils.file_handler import FileHandler
from pipeline.main_pipeline import MangaI18nPipeline

from app.controllers.image import ImageStateController
from app.controllers.rect_item import RectItemController
from app.controllers.projects import ProjectController
from app.controllers.text import TextController
from app.controllers.search_replace import SearchReplaceController
from app.controllers.shortcuts import ShortcutController
from app.controllers.canvas_layers import CanvasLayers
from app.controllers.task_runner import TaskRunnerController
from app.controllers.manual_workflow import ManualWorkflowController


# Toggle memory logging.
ENABLE_MEMLOGGER = False

class MangaI18n(MangaI18nUI):
    blk_rendered = QtCore.Signal(str, int, object, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Project1.mi18n[*]")

        # Memory logging toggle for local diagnostics.
        # Start as early as possible after QWidget init so we can attribute idle RSS.
        self._memlogger = None
        if ENABLE_MEMLOGGER:
            try:
                from modules.utils.memlog import MemLogger

                self._memlogger = MemLogger(self)
                self._memlogger.start()
                self._memlogger.emit("after_super_init")
            except Exception:
                self._memlogger = None

        self.blk_list: list[TextBlock] = []   
        self.curr_tblock: TextBlock = None
        self.curr_tblock_item: TextBlockItem = None     

        self.image_files = []
        self.curr_img_idx = -1
        self.image_states = {}
        self.image_data = {}  # Store the latest version of each image
        self.image_history = {}  # Store file path history for all images
        self.in_memory_history = {}  # Store image history for recent images
        self.current_history_index = {}  # Current position in the history for each image
        self.displayed_images = set()  # Set to track displayed images
        self.image_patches = {}  # Store patches for each image
        self.in_memory_patches = {}  # Store patches in memory for each image
        self.max_images_in_memory = 5
        self.loaded_images = []

        self.undo_group = QUndoGroup(self)
        self.undo_stacks: dict[str, QUndoStack] = {}
        self.project_file = None
        self.temp_dir = tempfile.mkdtemp()
        self._manual_dirty = False
        self._dirty_revision = 0
        self._skip_close_prompt = False

        self.pipeline = MangaI18nPipeline(self)
        try:
            if self._memlogger is not None:
                self._memlogger.emit("after_pipeline_init")
        except Exception:
            pass
        self.file_handler = FileHandler()
        self.threadpool = QThreadPool()
        self.current_worker = None

        self.image_ctrl = ImageStateController(self)
        self.rect_item_ctrl = RectItemController(self)
        self.project_ctrl = ProjectController(self)
        self.text_ctrl = TextController(self)
        self.search_ctrl = SearchReplaceController(self)
        self.shortcut_ctrl = ShortcutController(self)
        self.task_runner_ctrl = TaskRunnerController(self)
        self.manual_workflow_ctrl = ManualWorkflowController(self)
        self.layers = CanvasLayers(self)
        try:
            if self._memlogger is not None:
                self._memlogger.emit("after_controllers_init")
        except Exception:
            pass

        self.blk_rendered.connect(self.text_ctrl.on_blk_rendered)

        self.connect_ui_elements()
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)

        self.project_ctrl.load_main_page_settings()
        self.settings_page.load_settings()
        self.project_ctrl.initialize_autosave()

        # Populate the home screen with any previously-saved recent projects
        self.startup_home.populate(self.project_ctrl.get_recent_projects())
        

    def connect_ui_elements(self):
        # Browsers
        self.image_browser_button.sig_files_changed.connect(self.image_ctrl.thread_load_images)
        self.document_browser_button.sig_files_changed.connect(self.image_ctrl.thread_load_images)
        self.archive_browser_button.sig_files_changed.connect(self.image_ctrl.thread_load_images)
        self.comic_browser_button.sig_files_changed.connect(self.image_ctrl.thread_load_images)
        self.project_browser_button.sig_file_changed.connect(self.project_ctrl.thread_load_project)
        self.insert_browser_button.sig_files_changed.connect(self.image_ctrl.thread_insert)

        self.save_browser.sig_file_changed.connect(self.image_ctrl.save_current_image)
        self.save_all_browser.sig_file_changed.connect(self.project_ctrl.save_and_make)
        self.save_project_button.clicked.connect(self.shortcut_ctrl._save_project)
        self.save_as_project_button.clicked.connect(lambda: self.project_ctrl.thread_save_as_project())
        self.title_bar.project_target_requested.connect(self.project_ctrl.thread_change_project_file)
        self.drag_browser.sig_files_changed.connect(self._guarded_thread_load_images)
       
        # Connect buttons from button_groups
        self.hbutton_group.get_button_group().buttons()[0].clicked.connect(lambda: self.block_detect())
        self.hbutton_group.get_button_group().buttons()[1].clicked.connect(self.ocr)
        self.hbutton_group.get_button_group().buttons()[2].clicked.connect(self.translate_image)
        self.hbutton_group.get_button_group().buttons()[3].clicked.connect(self.load_segmentation_points)
        self.hbutton_group.get_button_group().buttons()[4].clicked.connect(self.inpaint_and_set)
        self.hbutton_group.get_button_group().buttons()[5].clicked.connect(self.text_ctrl.render_text)

        self.undo_tool_group.get_button_group().buttons()[0].clicked.connect(self.shortcut_ctrl._undo)
        self.undo_tool_group.get_button_group().buttons()[1].clicked.connect(self.shortcut_ctrl._redo)

        # Connect other buttons and widgets
        self.set_all_button.clicked.connect(self.text_ctrl.set_src_trg_all)
        self.clear_rectangles_button.clicked.connect(self.image_viewer.clear_rectangles)
        self.clear_brush_strokes_button.clicked.connect(self.image_viewer.clear_brush_strokes)
        self.draw_blklist_blks.clicked.connect(self.restore_text_blocks)
        self.change_all_blocks_size_dec.clicked.connect(lambda: self.text_ctrl.change_all_blocks_size(-int(self.change_all_blocks_size_diff.text())))
        self.change_all_blocks_size_inc.clicked.connect(lambda: self.text_ctrl.change_all_blocks_size(int(self.change_all_blocks_size_diff.text())))
        self.delete_button.clicked.connect(self.delete_selected_box)

        # Connect text edit widgets
        self.s_text_edit.textChanged.connect(self.text_ctrl.update_text_block)
        self.t_text_edit.textChanged.connect(self.text_ctrl.update_text_block_from_edit)

        self.s_combo.currentTextChanged.connect(self.text_ctrl.save_src_trg)
        self.t_combo.currentTextChanged.connect(self.text_ctrl.save_src_trg)

        # Connect image viewer signals
        self.image_viewer.rectangle_selected.connect(self.rect_item_ctrl.handle_rectangle_selection)
        self.image_viewer.rectangle_created.connect(self.rect_item_ctrl.handle_rectangle_creation)
        self.image_viewer.rectangle_deleted.connect(self.rect_item_ctrl.handle_rectangle_deletion)
        self.image_viewer.command_emitted.connect(self.push_command)
        self.image_viewer.connect_rect_item.connect(self.rect_item_ctrl.connect_rect_item_signals)
        self.image_viewer.connect_text_item.connect(self.text_ctrl.connect_text_item_signals)
        self.image_viewer.clear_text_edits.connect(self.text_ctrl.clear_text_edits)

        try:
            if self._memlogger is not None:
                self._memlogger.emit("after_signal_wiring")
        except Exception:
            pass

        # Rendering
        self.font_dropdown.currentTextChanged.connect(self.text_ctrl.on_font_dropdown_change)
        self.font_size_dropdown.currentTextChanged.connect(self.text_ctrl.on_font_size_change)
        self.line_spacing_dropdown.currentTextChanged.connect(self.text_ctrl.on_line_spacing_change)
        self.block_font_color_button.clicked.connect(self.text_ctrl.on_font_color_change)
        self.alignment_tool_group.get_button_group().buttons()[0].clicked.connect(self.text_ctrl.left_align)
        self.alignment_tool_group.get_button_group().buttons()[1].clicked.connect(self.text_ctrl.center_align)
        self.alignment_tool_group.get_button_group().buttons()[2].clicked.connect(self.text_ctrl.right_align)
        self.bold_button.clicked.connect(self.text_ctrl.bold)
        self.italic_button.clicked.connect(self.text_ctrl.italic)
        self.underline_button.clicked.connect(self.text_ctrl.underline)
        self.outline_font_color_button.clicked.connect(self.text_ctrl.on_outline_color_change)
        self.outline_width_dropdown.currentTextChanged.connect(self.text_ctrl.on_outline_width_change)
        self.outline_checkbox.stateChanged.connect(self.text_ctrl.toggle_outline_settings)

        # Page List
        self.page_list.currentItemChanged.connect(self.image_ctrl.on_page_list_current_item_changed)
        self.page_list.order_changed.connect(self.image_ctrl.handle_image_reorder)
        self.page_list.del_img.connect(self.image_ctrl.handle_image_deletion)
        self.page_list.insert_browser.sig_files_changed.connect(self.image_ctrl.thread_insert)
        self.page_list.toggle_skip_img.connect(self.image_ctrl.handle_toggle_skip_images)

        # New project and safety confirmations
        self.new_project_button.clicked.connect(self._on_new_project_clicked)

        # Home screen signals
        self.startup_home.sig_open_files.connect(self._guarded_thread_load_images)
        self.startup_home.sig_open_project.connect(self._open_project_from_home)
        self.startup_home._sig_remove_one.connect(self._on_home_remove_recent)
        self.startup_home._sig_clear_all.connect(self._on_home_clear_recent)
        self.startup_home._sig_pin.connect(
            lambda path, pinned: self.project_ctrl.toggle_pin_project(path, pinned)
        )

    def _guarded_thread_load_images(self, paths: list[str]):
        """Wrap thread_load_images with unsaved-project confirmation and clear state."""
        if not paths:
            # Empty list = "New Project" action from the home screen
            self._on_new_project_clicked()
            return
        if not self._confirm_start_new_project():
            return
        if not paths[0].lower().endswith(".mi18n") and not self._leave_review_for_new_project():
            return
        self.image_ctrl.thread_load_images(paths)

    def _leave_review_for_new_project(self):
        desktop = getattr(self, "dsh_desktop", None)
        if desktop and desktop.service.foreground:
            if desktop.switch_project(None):
                return False
            self.image_ctrl.clear_state()
        return True

    def _on_new_project_clicked(self):
        """Clear the app to initial state after confirmation."""
        if not self._confirm_start_new_project():
            return
        if not self._leave_review_for_new_project():
            return
        self.project_ctrl.clear_recovery_checkpoint()
        # Clear state and switch to the main editor showing the drag area
        self.image_ctrl.clear_state()
        self.central_stack.setCurrentWidget(self.drag_browser)
        self.show_main_page()
        self.project_ctrl.ensure_autosave_project_file_for_new_project()

    # Home screen helper methods

    def _open_project_from_home(self, path: str):
        """Load a .mi18n project selected on the home screen."""
        if not self._confirm_start_new_project():
            return
        if not path or not path.lower().endswith(".mi18n"):
            # Treat as generic files
            self._guarded_thread_load_images([path])
            return
        self.project_ctrl.thread_load_project(path, on_success=self.show_main_page)

    def _on_home_remove_recent(self, path: str):
        """Persist removal of one entry from the recent list."""
        self.project_ctrl.remove_recent_project(path)

    def _on_home_clear_recent(self):
        """Persist clearing of the entire recent list."""
        self.project_ctrl.clear_recent_projects()

    def connect_rect_item_signals(self, rect_item, force_reconnect: bool = False): return self.rect_item_ctrl.connect_rect_item_signals(rect_item, force_reconnect=force_reconnect)
    def apply_inpaint_patches(self, patches): return self.image_ctrl.apply_inpaint_patches(patches)
    def render_settings(self): return self.text_ctrl.render_settings()
    def load_image(self, file_path: str) -> np.ndarray: return self.image_ctrl.load_image(file_path)
    def get_selected_page_paths(self) -> list[str]:
        if getattr(self, "dsh_editing_page", False):
            return [self.image_files[self.curr_img_idx]]
        selected_paths: list[str] = []
        seen: set[str] = set()
        for item in self.page_list.selectedItems():
            path = item.data(QtCore.Qt.ItemDataRole.UserRole)
            if not isinstance(path, str) or path not in self.image_files:
                idx = self.page_list.row(item)
                if 0 <= idx < len(self.image_files):
                    path = self.image_files[idx]
            if isinstance(path, str) and path in self.image_files and path not in seen:
                selected_paths.append(path)
                seen.add(path)
        return selected_paths

    def restore_text_blocks(self):
        if self.blk_list:
            self.pipeline.load_box_coords(self.blk_list)

    def _any_undo_dirty(self) -> bool:
        for stack in self.undo_stacks.values():
            try:
                if stack and not stack.isClean():
                    return True
            except Exception:
                continue
        return False

    def has_unsaved_changes(self) -> bool:
        return bool(self._manual_dirty) or self._any_undo_dirty()

    def _bump_dirty_revision(self, *_):
        stack = self.sender()
        if isinstance(stack, QUndoStack):
            stack.revision = getattr(stack, "revision", 0) + 1
        self._dirty_revision += 1
        try:
            self.project_ctrl.notify_project_dirty_revision_changed()
        except Exception:
            pass

    def mark_project_dirty(self):
        self._bump_dirty_revision()
        self._manual_dirty = True
        self._update_window_modified()

    def set_project_clean(self):
        if not getattr(self, "dsh_locked", False):
            self.dsh_panel.project_changed(self.project_file)
        self._manual_dirty = False
        for stack in self.undo_stacks.values():
            try:
                stack.setClean()
            except Exception:
                continue
        self._update_window_modified()

    def _update_window_modified(self):
        try:
            self.setWindowModified(self.has_unsaved_changes())
        except Exception:
            pass

    def _finish_close_after_save(self):
        self._skip_close_prompt = True
        self.close()

    def push_command(self, command):
        if self.undo_group.activeStack():
            self.undo_group.activeStack().push(command)

    def _selected_delete_targets(self):
        targets = []
        seen = set()

        for rect_item in self.image_viewer.get_selected_rectangles():
            rect_coords = rect_item.mapRectToScene(rect_item.rect()).getCoords()
            blk = self.rect_item_ctrl.find_corresponding_text_block(rect_coords, 0.5)
            text_item = None
            for candidate in self.image_viewer.text_items:
                if self.text_ctrl._find_text_block_for_item(candidate) is blk:
                    text_item = candidate
                    break

            key = ("blk", id(blk)) if blk is not None else ("rect", id(rect_item))
            if key in seen:
                continue
            seen.add(key)
            targets.append((rect_item, text_item, blk))

        for text_item in self.image_viewer.get_selected_text_items():
            blk = self.text_ctrl._find_text_block_for_item(text_item)
            rect_item = self.rect_item_ctrl.find_corresponding_rect(blk, 0.5) if blk else None
            key = ("blk", id(blk)) if blk is not None else ("text", id(text_item))
            if key in seen:
                continue
            seen.add(key)
            targets.append((rect_item, text_item, blk))

        if not targets and self.curr_tblock:
            targets.append((
                self.image_viewer.selected_rect,
                self.curr_tblock_item,
                self.curr_tblock,
            ))

        return targets

    def delete_selected_box(self):
        targets = [target for target in self._selected_delete_targets() if target[2] is not None]
        if not targets:
            return

        stack = self.undo_group.activeStack()
        if stack is None:
            return

        if len(targets) > 1:
            stack.beginMacro("delete_selected_boxes")
        try:
            for rect_item, text_item, blk in targets:
                command = DeleteBoxesCommand(
                    self,
                    rect_item,
                    text_item,
                    blk,
                )
                stack.push(command)
        finally:
            if len(targets) > 1:
                stack.endMacro()

    def on_manual_finished(self):
        self.loading.setVisible(False)
        self.enable_hbutton_group()

    def run_threaded(self, callback: Callable, result_callback: Callable=None,
                    error_callback: Callable=None, finished_callback: Callable=None,
                    *args, **kwargs):
        return self.task_runner_ctrl.run_threaded(
            callback, result_callback, error_callback, finished_callback, *args, **kwargs
        )

    def run_threaded_immediate(self, callback: Callable, result_callback: Callable=None,
                              error_callback: Callable=None, finished_callback: Callable=None,
                              *args, **kwargs):
        return self.task_runner_ctrl.run_threaded_immediate(
            callback, result_callback, error_callback, finished_callback, *args, **kwargs
        )

    def clear_operation_queue(self):
        self.task_runner_ctrl.clear_operation_queue()

    def cancel_current_task(self):
        self.task_runner_ctrl.cancel_current_task()

    def run_finish_only(self, finished_callback: Callable, error_callback: Callable = None):
        self.task_runner_ctrl.run_finish_only(finished_callback, error_callback)

    def default_error_handler(self, error_tuple: Tuple):
        exctype, value, traceback_str = error_tuple
        
        if issubclass(exctype, requests.exceptions.ConnectionError):
            Messages.show_network_error(self)
        else:
            error_msg = f"An error occurred:\n{exctype.__name__}: {value}"
            Messages.show_error_with_copy(self, self.tr("Error"), error_msg,
                                          f"{error_msg}\n\nTraceback:\n{traceback_str}")

        self.loading.setVisible(False)
        self.enable_hbutton_group()

    def disable_hbutton_group(self):
        for button in self.hbutton_group.get_button_group().buttons():
            button.setEnabled(False)

    def enable_hbutton_group(self):
        for button in self.hbutton_group.get_button_group().buttons():
            button.setEnabled(True)

    def block_detect(self, load_rects: bool = True):
        self.manual_workflow_ctrl.block_detect(load_rects)

    def finish_ocr_translate(self, single_block=False):
        self.manual_workflow_ctrl.finish_ocr_translate(single_block)

    def ocr(self, single_block=False):
        self.manual_workflow_ctrl.ocr(single_block)

    def translate_image(self, single_block=False):
        self.manual_workflow_ctrl.translate_image(single_block)

    def inpaint_and_set(self):
        self.manual_workflow_ctrl.inpaint_and_set()

    def load_segmentation_points(self):
        self.manual_workflow_ctrl.load_segmentation_points()
                
    def keyPressEvent(self, event):
        if getattr(self, "dsh_locked", False) or getattr(self, "dsh_editing_page", False):
            event.accept()
            return
        if event.key() == QtCore.Qt.Key_Left:
            self.image_ctrl.navigate_images(-1)
        elif event.key() == QtCore.Qt.Key_Right:
            self.image_ctrl.navigate_images(1)
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event):
        if getattr(self, "_is_shutting_down", False):
            event.accept()
            return
        if getattr(self, "_close_pending", False):
            event.ignore()
            return
        desktop = getattr(self, "dsh_desktop", None)
        service = getattr(desktop, "service", None)
        if service:
            service.closing = True
            service.cancel.set()
        # Drain on the event loop: an HTTP worker may still need a queued GUI callback.
        if ((service and (service.inflight or service.busy.locked())) or
                self.project_ctrl._active_save_workers or self.project_ctrl._autosave_save_pending or
                self.threadpool.activeThreadCount() or self.task_runner_ctrl.is_processing_queue):
            event.ignore()
            self._close_pending = True
            def retry():
                self._close_pending = False
                self.close()
            QtCore.QTimer.singleShot(100, self, retry)
            return
        if service and service.foreground and desktop.switch_project(None):
            service.closing = False
            event.ignore()
            return
        try:
            self.text_ctrl._commit_pending_text_command()
        except Exception:
            pass
        if not getattr(self, "_skip_close_prompt", False):
            if self.has_unsaved_changes():
                msg_box = QtWidgets.QMessageBox(self)
                msg_box.setIcon(QtWidgets.QMessageBox.Question)
                msg_box.setWindowTitle(self.tr("Unsaved Changes"))
                msg_box.setText(self.tr("Save changes to this file?"))
                save_btn = msg_box.addButton(self.tr("Save"), QtWidgets.QMessageBox.ButtonRole.AcceptRole)
                msg_box.addButton(self.tr("Don't Save"), QtWidgets.QMessageBox.ButtonRole.DestructiveRole)
                cancel_btn = msg_box.addButton(self.tr("Cancel"), QtWidgets.QMessageBox.ButtonRole.RejectRole)
                msg_box.setDefaultButton(save_btn)
                msg_box.exec()
                clicked = msg_box.clickedButton()

                if service:
                    service.closing = False
                if clicked == save_btn:
                    self.project_ctrl.thread_save_project(
                        post_save_callback=self._finish_close_after_save
                    )
                    event.ignore()
                    return
                if clicked == cancel_btn or clicked is None:
                    event.ignore()
                    return
        else:
            self._skip_close_prompt = False

        self.project_ctrl.shutdown_autosave(clear_recovery=True)
        self.shutdown()

        # Save all settings when the application is closed
        self.settings_page.save_settings()
        self.project_ctrl.save_main_page_settings()
        self.image_ctrl.cleanup()
        
        # Delete temp archive folders
        for archive in self.file_handler.archive_info:
            temp_dir = archive['temp_dir']
            shutil.rmtree(temp_dir, ignore_errors=True)
        shutil.rmtree(self.temp_dir, ignore_errors=True)

        super().closeEvent(event)

    def shutdown(self):
        if getattr(self, "_is_shutting_down", False):
            return
        self._is_shutting_down = True
        desktop = getattr(self, "dsh_desktop", None)
        service = getattr(desktop, "service", None)
        if service and hasattr(service, "stop"):
            service.stop()

        try:
            self.cancel_current_task()
        except Exception:
            pass

        try:
            self.threadpool.clear()
            self.threadpool.waitForDone(2000)
        except Exception:
            pass
        if self.project_file and not self.threadpool.activeThreadCount():
            from app.projects.project_state import close_state_store
            close_state_store(self.project_file)
