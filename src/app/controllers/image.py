from __future__ import annotations

import os
from app.projects.patches import pixels as patch_pixels
import imkit as imk
import numpy as np
from typing import TYPE_CHECKING, List
from PySide6 import QtCore, QtWidgets, QtGui

from app.ui.dayu_widgets.message import MMessage
from app.ui.commands.image import SetImageCommand, ToggleSkipImagesCommand
from app.ui.commands.inpaint import PatchInsertCommand
from app.ui.commands.inpaint import PatchCommandBase
from app.ui.commands.box import AddTextItemCommand
from app.ui.list_view_image_loader import ListViewImageLoader
from app.thread_worker import GenericWorker
from app.path_materialization import ensure_path_materialized
from app.controllers.psd_importer import ImportedPsdPage, import_psd_files, prepare_psd_font_catalog
from app.controllers.psd_support import require_photoshopapi
from modules.utils.language_utils import to_canonical_language_name, to_ui_language_label

if TYPE_CHECKING:
    from controller import MangaI18n


class ImageStateController:
    def __init__(self, main: MangaI18n):
        self.main = main
        self._nav_request_id = 0
        self._nav_worker: GenericWorker | None = None
        self._active_transient_skip_message: MMessage | None = None
        
        # Initialize lazy image loader for list view
        self.page_list_loader = ListViewImageLoader(
            self.main.page_list,
            avatar_size=(35, 50)
        )

    def _default_export_group_name(self, file_path: str) -> str:
        source_label = None
        try:
            source_label = self.main.file_handler.get_prepared_source_label(file_path)
        except Exception:
            source_label = None

        if source_label:
            return source_label

        project_ctrl = getattr(self.main, "project_ctrl", None)
        if project_ctrl is not None:
            try:
                bundle_name = project_ctrl._get_export_bundle_name()
            except Exception:
                bundle_name = ""
            if bundle_name:
                return bundle_name

        return "manga_i18n_export"

    def _build_image_state(
        self,
        file_path: str,
        viewer_state: dict,
        brush_strokes: list,
        blk_list: list,
        skip_status: bool,
        existing_state: dict | None = None,
    ) -> dict:
        state = dict(existing_state or self.main.image_states.get(file_path, {}) or {})
        if "page_id" not in state:
            from uuid import uuid4
            state["page_id"] = uuid4().hex
        state.update({
            "viewer_state": viewer_state,
            "source_lang": to_canonical_language_name(
                self.main.s_combo.currentText(),
                self.main.lang_mapping,
            ),
            "target_lang": to_canonical_language_name(
                self.main.t_combo.currentText(),
                self.main.lang_mapping,
            ),
            "brush_strokes": brush_strokes,
            "blk_list": blk_list,
            "skip": skip_status,
            "export_group_name": str(
                state.get("export_group_name") or self._default_export_group_name(file_path)
            ),
        })
        return state

    def _close_transient_skip_notice(self):
        msg = self._active_transient_skip_message
        if msg is None:
            return
        try:
            msg.close()
        except Exception:
            pass
        self._active_transient_skip_message = None

    def _show_transient_skip_notice(self, text: str, dayu_type: str):
        self._close_transient_skip_notice()
        show_func = {
            MMessage.InfoType: MMessage.info,
            MMessage.WarningType: MMessage.warning,
            MMessage.ErrorType: MMessage.error,
        }.get(dayu_type, MMessage.warning)
        self._active_transient_skip_message = show_func(
            text=text,
            parent=self.main,
            duration=6,
            closable=True,
        )

    def _current_file_path(self) -> str | None:
        if 0 <= self.main.curr_img_idx < len(self.main.image_files):
            return self.main.image_files[self.main.curr_img_idx]
        return None

    def load_initial_image(self, file_paths: List[str]):
        file_paths = self.main.file_handler.prepare_files(file_paths)
        self.main.image_files = file_paths

        if file_paths:
            return self.load_image(file_paths[0])
        return None

    def load_image(self, file_path: str) -> np.ndarray:
        if file_path in self.main.image_data and self.main.image_data[file_path] is not None:
            return self.main.image_data[file_path]

        # Check if the image has been displayed before
        if file_path in self.main.image_history:
            # Get the current index from the history
            current_index = self.main.current_history_index[file_path]
            
            # Get the temp file path at the current index
            current_temp_path = self.main.image_history[file_path][current_index]
            ensure_path_materialized(current_temp_path)
            
            # Load the image from the temp file
            rgb_image = imk.read_image(current_temp_path)
            
            if rgb_image is not None:
                return rgb_image

        # If not in memory and not in history (or failed to load from temp),
        # load from the original file path
        ensure_path_materialized(file_path)
        rgb_image = imk.read_image(file_path)
        return rgb_image


    def clear_state(self):
        # Discard pending navigation and detach editors before discarding their page.
        self._nav_request_id += 1
        self.main.text_ctrl.clear_text_edits()
        self.main.layers.reset()
        self.main._mi18n_source = None
        self.main.setWindowTitle("Project1.mi18n[*]")
        self._close_transient_skip_notice()
        self.main.image_files = []
        self.main.image_states.clear()
        self.main.image_data.clear()
        self.main.image_history.clear()
        self.main.current_history_index.clear()
        self.main.blk_list = []
        self.main.displayed_images.clear()
        self.main.image_viewer.clear_rectangles(page_switch=True)
        self.main.image_viewer.clear_brush_strokes(page_switch=True)
        self.main.image_viewer.clear_text_items()
        self.main.loaded_images = []
        self.main.in_memory_history.clear()
        self.main.undo_group.setActiveStack(None)
        for stack in self.main.undo_stacks.values():
            self.main.undo_group.removeStack(stack)
            stack.deleteLater()
        self.main.undo_stacks.clear()
        self.main.image_patches.clear()
        self.main.in_memory_patches.clear()
        self.main.project_file = None
        self.main.page_list.blockSignals(True)
        self.main.page_list.clear()
        self.main.page_list.blockSignals(False)
        self.page_list_loader.clear()

        # Reset current_image_index
        self.main.curr_img_idx = -1
        self.main.set_project_clean()

    def thread_load_images(self, paths: List[str]):
        if paths and paths[0].lower().endswith('.mi18n'):
            self.main.project_ctrl.thread_load_project(paths[0])
            return

        # If autosave is active and a project file is already chosen, preserve
        # the association so the title and autosave target survive the state reset.
        try:
            autosave_enabled = bool(
                hasattr(self.main, 'title_bar')
                and self.main.title_bar.autosave_switch.isChecked()
            )
        except Exception:
            autosave_enabled = False
        prev_project_file = self.main.project_file if autosave_enabled else None

        psd_paths = [p for p in (paths or []) if isinstance(p, str) and p.lower().endswith(".psd")]
        if psd_paths:
            if len(psd_paths) != len(paths):
                self.main.default_error_handler(
                    (
                        ValueError,
                        ValueError("PSD import does not support mixing PSD files with other file types in one load request."),
                        "",
                    )
                )
                return
            try:
                require_photoshopapi()
                prepare_psd_font_catalog()
            except Exception as exc:
                self.main.default_error_handler((type(exc), exc, ''))
                return
            self.main.project_ctrl.clear_recovery_checkpoint()
            self.clear_state()
            if prev_project_file:
                self.main.project_file = prev_project_file
                self.main.setWindowTitle(f"{os.path.basename(prev_project_file)}[*]")
            self.main.run_threaded(
                self._import_psd_files,
                self.on_psd_imported,
                self.main.default_error_handler,
                None,
                psd_paths,
            )
            return

        self.main.project_ctrl.clear_recovery_checkpoint()
        self.clear_state()
        if prev_project_file:
            self.main.project_file = prev_project_file
            self.main.setWindowTitle(f"{os.path.basename(prev_project_file)}[*]")
        self.main.run_threaded(self.load_initial_image, self.on_initial_image_loaded, self.main.default_error_handler, None, paths)

    def _import_psd_files(self, psd_paths: List[str]) -> list[ImportedPsdPage]:
        return import_psd_files(psd_paths)

    def on_psd_imported(self, pages: list[ImportedPsdPage]):
        if not pages:
            self.main.image_viewer.clear_scene()
            return

        warnings: list[str] = []

        for page in pages:
            file_path = page.image_path
            rgb_image = page.rgb_image
            if page.warning:
                warnings.append(f"{os.path.basename(page.source_path)}: {page.warning}")

            self.main.image_files.append(file_path)
            self.main.image_data[file_path] = rgb_image
            self.main.image_history[file_path] = [file_path]
            self.main.in_memory_history[file_path] = [rgb_image.copy()]
            self.main.current_history_index[file_path] = 0
            self.main.image_states[file_path] = self._build_image_state(
                file_path,
                page.viewer_state,
                [],
                [],
                False,
            )

            stack = QtGui.QUndoStack(self.main)
            stack.cleanChanged.connect(self.main._update_window_modified)
            stack.indexChanged.connect(self.main._bump_dirty_revision)
            try:
                if hasattr(self.main, "search_ctrl") and self.main.search_ctrl is not None:
                    stack.indexChanged.connect(self.main.search_ctrl.on_undo_redo)
            except Exception:
                pass
            self.main.undo_stacks[file_path] = stack
            self.main.undo_group.addStack(stack)

        self.main.page_list.blockSignals(True)
        self.refresh_page_list()
        self.main.page_list.blockSignals(False)
        self.main.page_list.setCurrentRow(0)
        self.main.loaded_images.append(self.main.image_files[0])
        self.main.image_viewer.resetTransform()
        self.main.image_viewer.fitInView()
        self.main.mark_project_dirty()
        unique_warnings = list(dict.fromkeys(warnings))
        if unique_warnings:
            self._show_transient_skip_notice(unique_warnings[0], MMessage.WarningType)

    def thread_insert(self, paths: List[str]):
        if self.main.image_files:
            def on_files_prepared(prepared_files):
                if not prepared_files:
                    return
                # Save current state and determine insert position
                self.save_current_image_state()
                
                # Insert at the end of the list
                insert_position = len(self.main.image_files)
                
                # Insert files into the main image_files list
                for i, file_path in enumerate(prepared_files):
                    self.main.image_files.insert(insert_position + i, file_path)
                    
                    # Initialize image state for new files
                    self.main.image_data[file_path] = None
                    self.main.image_history[file_path] = [file_path]
                    self.main.in_memory_history[file_path] = []
                    self.main.current_history_index[file_path] = 0
                    
                    # Initialize empty image state for new files
                    skip_status = False
                    self.main.image_states[file_path] = self._build_image_state(
                        file_path,
                        {},
                        [],
                        [],
                        skip_status,
                    )
                    
                    # Create undo stack for new file
                    stack = QtGui.QUndoStack(self.main)
                    stack.cleanChanged.connect(self.main._update_window_modified)
                    stack.indexChanged.connect(self.main._bump_dirty_revision)
                    self.main.undo_stacks[file_path] = stack
                    self.main.undo_group.addStack(stack)
                
                self.refresh_page_list()
                self.main.page_list.setCurrentRow(insert_position)
                
                # Load and display the first inserted image
                path = prepared_files[0]
                new_index = self.main.image_files.index(path)
                im = self.load_image(path)
                self.display_image_from_loaded(im, new_index, False)
                self.main.mark_project_dirty()

            self.main.run_threaded(
                lambda: self.main.file_handler.prepare_files(paths, True),
                on_files_prepared,
                self.main.default_error_handler)
        else:
            self.thread_load_images(paths)

    def on_initial_image_loaded(self, rgb_image: np.ndarray):
        if rgb_image is not None:
            self.main.image_data[self.main.image_files[0]] = rgb_image
            self.main.image_history[self.main.image_files[0]] = [self.main.image_files[0]]
            self.main.in_memory_history[self.main.image_files[0]] = [rgb_image.copy()]
            self.main.current_history_index[self.main.image_files[0]] = 0
            self.save_image_state(self.main.image_files[0])

        for file in self.main.image_files:
            self.save_image_state(file)
            stack = QtGui.QUndoStack(self.main)
            stack.cleanChanged.connect(self.main._update_window_modified)
            stack.indexChanged.connect(self.main._bump_dirty_revision)
            try:
                if hasattr(self.main, "search_ctrl") and self.main.search_ctrl is not None:
                    stack.indexChanged.connect(self.main.search_ctrl.on_undo_redo)
            except Exception:
                pass
            self.main.undo_stacks[file] = stack
            self.main.undo_group.addStack(stack)

        if self.main.image_files:
            self.main.page_list.blockSignals(True)
            self.refresh_page_list()
            self.main.page_list.blockSignals(False)
            self.main.page_list.setCurrentRow(0)
            self.main.loaded_images.append(self.main.image_files[0])
        else:
            self.main.image_viewer.clear_scene()

        self.main.image_viewer.resetTransform()
        self.main.image_viewer.fitInView()
        if self.main.image_files:
            self.main.mark_project_dirty()

    def refresh_page_list(self):
        page_list = self.main.page_list
        page_list.setUpdatesEnabled(False)
        try:
            page_list.clear()

            for file_path in self.main.image_files:
                file_name = os.path.basename(file_path)
                list_item = QtWidgets.QListWidgetItem(file_name)
                list_item.setData(QtCore.Qt.ItemDataRole.UserRole, file_path)
                if self.main.image_states.get(file_path, {}).get('skip'):
                    font = list_item.font()
                    font.setStrikeOut(True)
                    list_item.setFont(font)
                page_list.addItem(list_item)

            self.page_list_loader.set_file_paths(self.main.image_files)
        finally:
            page_list.setUpdatesEnabled(True)
            page_list.viewport().update()

    def remove_page_list_rows(self, removed_indices: list[int]):
        """Remove list rows in place to avoid rebuilding the entire sidebar."""
        if not removed_indices:
            return

        page_list = self.main.page_list
        ordered_indices = sorted(set(removed_indices), reverse=True)
        page_list.blockSignals(True)
        page_list.setUpdatesEnabled(False)
        try:
            for index in ordered_indices:
                if 0 <= index < page_list.count():
                    page_list.takeItem(index)

            self.page_list_loader.remove_indices(ordered_indices, self.main.image_files)
        finally:
            page_list.setUpdatesEnabled(True)
            page_list.blockSignals(False)
            page_list.viewport().update()

    def _resolve_reordered_paths(self, ordered_items: list[str]) -> list[str] | None:
        current_files = self.main.image_files
        if len(ordered_items) != len(current_files):
            return None

        current_set = set(current_files)
        name_to_paths: dict[str, list[str]] = {}
        for path in current_files:
            name_to_paths.setdefault(os.path.basename(path), []).append(path)

        resolved: list[str] = []
        used: set[str] = set()

        for token in ordered_items:
            chosen = None

            if token in current_set and token not in used:
                chosen = token
            else:
                candidates = name_to_paths.get(token, [])
                while candidates and candidates[0] in used:
                    candidates.pop(0)
                if candidates:
                    chosen = candidates.pop(0)

            if not chosen:
                return None

            used.add(chosen)
            resolved.append(chosen)

            chosen_name = os.path.basename(chosen)
            remaining = name_to_paths.get(chosen_name, [])
            if chosen in remaining:
                remaining.remove(chosen)

        if set(resolved) != current_set:
            return None
        return resolved

    def handle_image_reorder(self, ordered_items: list[str]):
        if not self.main.image_files:
            return

        new_order = self._resolve_reordered_paths(ordered_items)
        if not new_order or new_order == self.main.image_files:
            return

        current_file = self._current_file_path()
        if current_file:
            self.save_current_image_state()

        self.main.image_files = new_order

        if current_file in self.main.image_files:
            self.main.curr_img_idx = self.main.image_files.index(current_file)
        elif self.main.image_files:
            self.main.curr_img_idx = 0
        else:
            self.main.curr_img_idx = -1


        self.main.page_list.blockSignals(True)
        self.refresh_page_list()
        if 0 <= self.main.curr_img_idx < len(self.main.image_files):
            self.set_page_list_current_row(self.main.curr_img_idx, emit_signal=False)
            self.page_list_loader.force_load_image(self.main.curr_img_idx)
            current_path = self.main.image_files[self.main.curr_img_idx]
            if current_path in self.main.undo_stacks:
                self.main.undo_group.setActiveStack(self.main.undo_stacks[current_path])
        self.main.page_list.blockSignals(False)

        self.main.mark_project_dirty()

    def on_page_list_current_item_changed(self, current, previous):
        if not current:
            return

        index = self.main.page_list.row(current)
        if not (0 <= index < len(self.main.image_files)):
            file_path = current.data(QtCore.Qt.ItemDataRole.UserRole)
            if isinstance(file_path, str) and file_path in self.main.image_files:
                index = self.main.image_files.index(file_path)
            else:
                return
        self.main.text_ctrl._commit_pending_text_command()
        # Keep the current scene bound while the requested image is loading.
        # Force load the selected image thumbnail
        self.page_list_loader.force_load_image(index)

        self._run_async_nav_load(index)


    def navigate_images(self, direction: int):
        if self.main.image_files:
            new_index = self.main.curr_img_idx + direction
            if 0 <= new_index < len(self.main.image_files):
                item = self.main.page_list.item(new_index)
                self.main.page_list.setCurrentItem(item)

    def _run_async_nav_load(self, index: int):
        """Load the selected image independently of the processing queue."""
        if not (0 <= index < len(self.main.image_files)):
            return

        self._nav_request_id += 1
        req_id = self._nav_request_id
        file_path = self.main.image_files[index]

        def _bg_load():
            img = self.load_image(file_path)
            # Preload inpaint patches into memory so that load_patch_state
            # doesn't hit disk on the main thread.
            if req_id == self._nav_request_id:
                self._preload_patches(file_path, request_id=req_id)
            return img

        worker = GenericWorker(_bg_load)

        def _on_result(result):
            # Ignore stale loads when user switched pages rapidly.
            if req_id != self._nav_request_id or file_path not in self.main.image_files:
                return
            self.display_image_from_loaded(result, self.main.image_files.index(file_path))

        worker.signals.result.connect(
            lambda result: QtCore.QTimer.singleShot(0, self.main, lambda: _on_result(result))
        )
        worker.signals.error.connect(
            lambda error: QtCore.QTimer.singleShot(
                0, self.main, lambda: self.main.default_error_handler(error)
            )
        )
        self._nav_worker = worker
        self.main.threadpool.start(worker)

    def _preload_patches(self, file_path: str, request_id: int | None = None):
        """Read patch images from disk into in_memory_patches on a worker thread.

        This prevents load_patch_state from blocking the main thread with
        synchronous disk reads when the user switches pages.
        """
        saved_patches = self.main.image_patches.get(file_path)
        if not saved_patches:
            return
        mem_list = self.main.in_memory_patches.get(file_path, [])
        mem_hashes = {m['hash'] for m in mem_list}
        loaded = []
        for saved in saved_patches:
            # Stop stale preload work when user already switched to another page.
            if request_id is not None and request_id != self._nav_request_id:
                return
            if saved['hash'] not in mem_hashes:
                ensure_path_materialized(saved['png_path'])
                rgb_img = patch_pixels(saved)
                if rgb_img is not None:
                    loaded.append({
                        'bbox': saved['bbox'],
                        'image': rgb_img,
                        'hash': saved['hash'],
                    })
        if loaded:
            self.main.in_memory_patches.setdefault(file_path, []).extend(loaded)

    def set_page_list_current_row(self, row: int, *, emit_signal: bool) -> None:
        """Update the real list selection, optionally suppressing currentItemChanged side effects."""
        if not (0 <= row < self.main.page_list.count()):
            return

        page_list = self.main.page_list
        if emit_signal:
            page_list.setCurrentRow(row)
        else:
            was_blocked = page_list.signalsBlocked()
            page_list.blockSignals(True)
            try:
                page_list.setCurrentRow(row)
            finally:
                page_list.blockSignals(was_blocked)
            page_list.viewport().update()

    def handle_image_deletion(self, file_names: list[str]):
        """Handles the deletion of images based on the provided file names."""

        self.save_current_image_state()
        removed_any = False
        removed_file_paths: list[str] = []
        path_to_index = {path: idx for idx, path in enumerate(self.main.image_files)}
        removed_indices: list[int] = []
        
        # Delete the files first.
        for file_name in file_names:
            file_path = file_name if file_name in path_to_index else next(
                (f for f in self.main.image_files if os.path.basename(f) == file_name),
                None,
            )
            
            if file_path:
                # Remove from the image_files list
                removed_file_paths.append(file_path)
                if file_path in path_to_index:
                    removed_indices.append(path_to_index[file_path])
                self.main.image_files.remove(file_path)
                removed_any = True
                
                # Remove associated data
                self.main.image_data.pop(file_path, None)
                self.main.image_history.pop(file_path, None)
                self.main.in_memory_history.pop(file_path, None)
                self.main.current_history_index.pop(file_path, None)
                self.main.image_states.pop(file_path, None)  
                self.main.image_patches.pop(file_path, None)  
                self.main.in_memory_patches.pop(file_path, None)  

                if file_path in self.main.undo_stacks:
                    stack = self.main.undo_stacks[file_path]
                    self.main.undo_group.removeStack(stack)
                
                # Remove from other collections
                self.main.undo_stacks.pop(file_path, None)
                    
                if file_path in self.main.displayed_images:
                    self.main.displayed_images.remove(file_path)
                    
                if file_path in self.main.loaded_images:
                    self.main.loaded_images.remove(file_path)

        if self.main.image_files:
            if self.main.curr_img_idx >= len(self.main.image_files):
                self.main.curr_img_idx = len(self.main.image_files) - 1

            new_index = max(0, self.main.curr_img_idx - 1)
            file = self.main.image_files[new_index]
            im = self.load_image(file)
            self.display_image_from_loaded(im, new_index, False)
            self.remove_page_list_rows(removed_indices)
            self.set_page_list_current_row(new_index, emit_signal=False)
        else:
            # If no images remain, reset the view to the drag browser.
            self.main.curr_img_idx = -1
            self.main.central_stack.setCurrentWidget(self.main.drag_browser)
            try:
                self.main.show_home_screen()
            except Exception:
                pass
            self.refresh_page_list()

        # If the project has been emptied via deletion, drop stale crash recovery data.
        if not self.main.image_files:
            self.main.project_ctrl.clear_recovery_checkpoint()

        if removed_any:
            self.main.mark_project_dirty()

    def handle_toggle_skip_images(self, file_paths: list[str], skip_status: bool):
        """
        Handle toggling skip status for images
        
        Args:
            file_paths: List of image paths to update. A uniquely matching
                filename is accepted for compatibility with legacy callers.
            skip_status: If True, mark as skipped; if False, mark as not skipped
        """
        resolved_paths = []
        seen_paths = set()
        for identifier in file_paths:
            if identifier in self.main.image_files:
                path = identifier
            else:
                matches = [
                    image_path
                    for image_path in self.main.image_files
                    if os.path.basename(image_path) == identifier
                ]
                # An ambiguous filename must not silently toggle a different
                # page. The page list now always supplies the full path.
                path = matches[0] if len(matches) == 1 else None

            if path and path not in seen_paths:
                resolved_paths.append(path)
                seen_paths.add(path)

        if not resolved_paths:
            return

        for path in resolved_paths:
            if self.main.image_states[path].get("skip", False) == skip_status:
                continue
            stack = self.main.undo_stacks.get(path)
            if stack is not None:
                stack.push(ToggleSkipImagesCommand(self.main, [path], skip_status))

    def display_image_from_loaded(self, rgb_image, index: int, switch_page: bool = True):
        file_path = self.main.image_files[index]
        self.main.image_data[file_path] = rgb_image
        
        # Initialize history for new images
        if file_path not in self.main.image_history:
            self.main.image_history[file_path] = [file_path]
            self.main.in_memory_history[file_path] = [rgb_image.copy()]
            self.main.current_history_index[file_path] = 0

        self.display_image(index, switch_page)

        # Manage loaded images
        if file_path not in self.main.loaded_images:
            self.main.loaded_images.append(file_path)
            if len(self.main.loaded_images) > self.main.max_images_in_memory:
                oldest_image = self.main.loaded_images.pop(0)
                del self.main.image_data[oldest_image]
                self.main.in_memory_history[oldest_image] = []

                self.main.in_memory_patches.pop(oldest_image, None)

    def set_image(self, rgb_img: np.ndarray, push: bool = True):
        if self.main.curr_img_idx >= 0:
            file_path = self.main.image_files[self.main.curr_img_idx]
            
            # Push the command to the appropriate stack
            command = SetImageCommand(self.main, file_path, rgb_img)
            if push:
                self.main.undo_group.activeStack().push(command)
            else:
                command.redo()

    def load_patch_state(self, file_path: str):
        # for every patch in the persistent store:
        mem_list = self.main.in_memory_patches.setdefault(file_path, [])
        for saved in self.main.image_patches.get(file_path, []):
            match = next((m for m in mem_list if m['hash'] == saved['hash']), None)
            if match:
                prop = {
                    'bbox': saved['bbox'],
                    'image': match['image'],
                    'hash': saved['hash']
                }
            else:
                # load into memory
                ensure_path_materialized(saved['png_path'])
                rgb_img = patch_pixels(saved)
                prop = {
                    'bbox': saved['bbox'],
                    'image': rgb_img,
                    'hash': saved['hash']
                }
                self.main.in_memory_patches[file_path].append(prop)
            
            # draw it
            if not PatchCommandBase.find_matching_item(self.main.image_viewer._scene, prop):   
                PatchCommandBase.create_patch_item(prop, self.main.image_viewer)

    def save_current_image(self, file_path: str):
        from app.ui.canvas.save_renderer import ImageSaveRenderer
        viewer = self.main.image_viewer
        renderer = ImageSaveRenderer(viewer.get_image_array(include_patches=False))
        renderer.apply_patches(self.main.image_patches.get(self.main.image_files[self.main.curr_img_idx], []))
        renderer.add_state_to_image(viewer.save_state())
        final_rgb = renderer.render_to_image()

        imk.write_image(file_path, final_rgb)

    def save_image_state(self, file: str):
        skip_status = self.main.image_states.get(file, {}).get('skip', False)
        self.main.image_states[file] = self._build_image_state(
            file,
            self.main.image_viewer.save_state(),
            self.main.image_viewer.save_brush_strokes(),
            self.main.blk_list.copy(),
            skip_status,
        )

    def save_current_image_state(self):
        self.main.text_ctrl._commit_pending_text_command()
        if self.main.curr_img_idx >= 0:
            current_file = self.main.image_files[self.main.curr_img_idx]
            self.save_image_state(current_file)

    def load_image_state(self, file_path: str):
        rgb_image = self.main.image_data[file_path]
        viewer = self.main.image_viewer
        needs_default_fit = False

        # Avoid repeated repaints while restoring many items during page switches.
        viewer.setUpdatesEnabled(False)
        try:
            # Display the image directly instead of going through SetImageCommand.
            # Page switching doesn't modify the image, so we skip the
            # update_image_history overhead (load_image + np.array_equal + potential
            # temp-file write that runs in SetImageCommand.__init__).
            # Always skip fitInView here: for revisited pages load_state restores
            # the saved transform, and for first-time pages display_image calls
            # fitInView after this method returns.
            viewer.display_image_array(rgb_image, fit=False)

            if file_path in self.main.image_states:
                state = self.main.image_states[file_path]
                state["source_lang"] = to_canonical_language_name(
                    state.get("source_lang", self.main.s_combo.currentText()),
                    self.main.lang_mapping,
                )
                state["target_lang"] = to_canonical_language_name(
                    state.get("target_lang", self.main.t_combo.currentText()),
                    self.main.lang_mapping,
                )

                # A fresh page may already have strokes or patches before its first viewport save.
                view = state['viewer_state']
                needs_default_fit = needs_default_fit or not view
                push_to_stack = view.get('push_to_stack', False)
                self.main.blk_list = state['blk_list'].copy()
                if state['viewer_state']:
                    viewer.load_state(state['viewer_state'])
                # Block signals to prevent triggering save when loading state
                self.main.s_combo.blockSignals(True)
                self.main.t_combo.blockSignals(True)
                self.main.s_combo.setCurrentText(
                    to_ui_language_label(state['source_lang'], self.main.reverse_lang_mapping)
                )
                self.main.t_combo.setCurrentText(
                    to_ui_language_label(state['target_lang'], self.main.reverse_lang_mapping)
                )
                self.main.s_combo.blockSignals(False)
                self.main.t_combo.blockSignals(False)
                viewer.load_brush_strokes(state['brush_strokes'])
                # add_text_item/add_rectangle used by load_state already emit the
                # viewer's connect_* signals, so no extra signal wiring is needed here.
                if push_to_stack:
                    self.main.undo_stacks[file_path].beginMacro('text_items_rendered')
                    for text_item in viewer.text_items:
                        command = AddTextItemCommand(self.main, text_item)
                        self.main.undo_stacks[file_path].push(command)
                    self.main.undo_stacks[file_path].endMacro()
                    state['viewer_state'].update({'push_to_stack': False})
                self.load_patch_state(file_path)
            else:
                self.main.blk_list = []
                needs_default_fit = True

            self.main.text_ctrl.clear_text_edits()
            self.main.layers.page_loaded()
            if not getattr(self.main, "dsh_locked", False):
                self.main.dsh_panel.page_changed(self.main.image_states.get(file_path, {}).get("page_id"))
        finally:
            viewer.setUpdatesEnabled(True)
            viewer.viewport().update()

        if needs_default_fit:
            viewer.resetTransform()
            viewer.fitInView()

    def display_image(self, index: int, switch_page: bool = True):
        if 0 <= index < len(self.main.image_files):
            if switch_page:
                self.save_current_image_state()
            self.main.curr_img_idx = index
            file_path = self.main.image_files[index]

            # Set the active stack for the current image
            file_path = self.main.image_files[index]
            if file_path in self.main.undo_stacks:
                self.main.undo_group.setActiveStack(self.main.undo_stacks[file_path])
            
            # Check if this image has been displayed before
            first_time_display = file_path not in self.main.displayed_images
            
            self.load_image_state(file_path)
            
            self.main.central_stack.setCurrentWidget(self.main.image_viewer)

            # If the outer stack is still on the home screen, transition to the editor
            try:
                if self.main._center_stack.currentWidget() is self.main.startup_home:
                    self.main.show_main_page()
            except Exception:
                pass

            self.main.central_stack.layout().activate()
            
            if first_time_display:
                self.main.image_viewer.fitInView()
                self.main.displayed_images.add(file_path)  # Mark this image as displayed

    def on_render_state_ready(self, file_path: str):
        """Refresh text and patches if the rendered page is still on screen."""
        if self.main.curr_img_idx < 0 or self.main.curr_img_idx >= len(self.main.image_files):
            return
        current_file = self.main.image_files[self.main.curr_img_idx]
        if current_file != file_path:
            return

        viewer_state = self.main.image_states.get(file_path, {}).get('viewer_state', {})
        if not viewer_state or not viewer_state.get('text_items_state'):
            return

        # Cancel pending async nav loads so stale callbacks can't overwrite this refresh.
        self._nav_request_id += 1

        # Only refresh text items; do not call display_image/load_state because that
        # reapplies saved transform and causes visible zoom/pan jumps.
        viewer = self.main.image_viewer
        viewer.setUpdatesEnabled(False)
        try:
            viewer.clear_text_items()
            self.main.curr_tblock_item = None
            self.main.curr_tblock = None
            self.main.text_ctrl.clear_text_edits()

            # Reload blk_list so that clicking a text item can find the
            # corresponding TextBlock (with OCR text) for s_text_edit.
            stored_blk_list = self.main.image_states.get(file_path, {}).get('blk_list', [])
            self.main.blk_list = stored_blk_list.copy() if stored_blk_list else []

            for data in viewer_state.get('text_items_state', []):
                viewer.add_text_item(data)

            if viewer_state.get('push_to_stack', False):
                stack = self.main.undo_stacks.get(file_path)
                if stack:
                    stack.beginMacro('text_items_rendered')
                    for text_item in viewer.text_items:
                        command = AddTextItemCommand(self.main, text_item)
                        stack.push(command)
                    stack.endMacro()
                viewer_state['push_to_stack'] = False
            self.main.layers.refresh()
        finally:
            viewer.setUpdatesEnabled(True)
            viewer.viewport().update()

    def on_inpaint_patches_processed(self, patches: list, file_path: str, strokes=None):
        target_stack = self.main.undo_stacks[file_path]

        # Only apply patches to the scene if navigation has finished on the target page.
        current_row = self.main.page_list.currentRow()
        nav_stable = current_row == self.main.curr_img_idx
        file_on_display = (
            self.main.image_files[self.main.curr_img_idx]
            if (0 <= self.main.curr_img_idx < len(self.main.image_files))
            else None
        )
        should_display = (
            nav_stable and
            file_path == file_on_display and
            self.main.central_stack.currentWidget() == self.main.image_viewer and
            self.main.image_viewer.hasPhoto()
        )

        # Create the command for the specific page
        command = PatchInsertCommand(self.main, patches, file_path, display=should_display, strokes=strokes)
        target_stack.push(command)

    def apply_inpaint_patches(self, patches):
        command = PatchInsertCommand(self.main, patches, self.main.image_files[self.main.curr_img_idx],
                                     strokes=self.main.image_viewer.save_brush_strokes() if patches else None)
        self.main.undo_group.activeStack().push(command)
        self.main.layers.open_layer("patches")

    def cleanup(self):
        """Clean up resources, including the lazy loader."""
        self._close_transient_skip_notice()
        if hasattr(self, 'page_list_loader'):
            self.page_list_loader.shutdown()
