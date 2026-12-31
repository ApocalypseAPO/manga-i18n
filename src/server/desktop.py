"""Qt bridge. No UI object or QPixmap is accessed by the HTTP worker."""
from concurrent.futures import Future
from contextlib import ExitStack
from app.projects import archive
from . import review
from pathlib import Path
from threading import Event, Thread

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtWidgets import QApplication, QMessageBox

from app.ui.main_window.dsh_review import WorkspaceReview
from .schema import check


class Desktop(QObject):
    invoke = Signal(object, object)
    counts_changed = Signal(str, object)

    def __init__(self, main):
        super().__init__(main)
        self.main = main
        main.dsh_desktop = self
        self.epoch = 0
        self.stopped = Event()
        self.review = WorkspaceReview(main)
        self.free = None
        self.manual_id = None
        self._save_request = None
        self.panel = main.dsh_panel
        self.counts_changed.connect(self.panel.show_counts, Qt.QueuedConnection)
        self.panel.decision.connect(self.run)
        self.panel.restore_deleted.connect(lambda pid: self.run("undo", pid))
        self.panel.page_requested.connect(lambda n: self.run("page", n))
        self.panel.cancel.connect(self.cancel_current)
        self.invoke.connect(self.execute, Qt.QueuedConnection)

    @Slot(object, object)
    def execute(self, fn, future):
        if future.set_running_or_notify_cancel():
            try:
                future.set_result(fn())
            except Exception as exc:
                future.set_exception(exc)

    def call(self, fn):
        if QThread.currentThread() == self.thread():
            return fn()
        future = Future()
        self.invoke.emit(fn, future)
        while not self.stopped.is_set():
            try:
                return future.result(timeout=0.1)
            except TimeoutError:
                if future.done():
                    return future.result()
        future.cancel()
        raise RuntimeError("Desktop is closing")

    def current(self):
        def path():
            if (self.review.restore or self.free) and self.service.foreground:
                return str(self.service.foreground)
            return self.main.project_file
        return self.call(path)

    def cancel_current(self):
        s = self.service
        if s.batch and s.batch["id"] == self.panel.batch_id and self.review.restore:
            s.cancel.set()

    def pending_projects(self):
        return {Path(j.active["path"]) for j in list(self.service.jobs.values()) if j.active}

    def switch_project(self, target):
        """Called on the GUI thread. True means the native loader must not run."""
        s, m = self.service, self.main
        path = Path(target).resolve() if target else None
        current = s.foreground
        if path and path.is_relative_to(s.root):
            self.error("审核草稿由应用管理，请打开原工程。")
            return True
        if not current and path not in self.pending_projects():
            return False
        if current == path:
            m.show_main_page()
            return True
        # Never wait on a worker that may itself be waiting for the Qt thread.
        acquired = s.busy.acquire(False)
        try:
            jobs = s.book_jobs(path)
            # Long-running inference touches its private draft only. We may leave
            # that preview, but cannot attach a second journal until it finishes.
            check(acquired or (s.processing_draft and s.step and self.review.restore and not jobs),
                  "正在提交或读取审核记录，请稍后再切换工程")
            check(not (m.threadpool.activeThreadCount() or m.task_runner_ctrl.is_processing_queue
                       or m.project_ctrl._active_save_workers or m.project_ctrl._autosave_save_pending),
                  "请等待当前编辑或保存完成再切换工程")
            if jobs:
                expected = archive.file_hash(path)
                check(all(j.active["expected"] == expected for j in jobs),
                      "待审工程在应用外已改变，已保留审核草稿，未覆盖文件")
            if current:
                self._park(current)
            if jobs:
                try:
                    self._restore_review(path, jobs)
                except Exception:
                    if current:
                        self._restore_review(current, s.book_jobs(current))
                    raise
                return True
            return False
        except Exception as exc:
            self.error(getattr(exc, "detail", str(exc)))
            return True
        finally:
            if acquired:
                s.busy.release()

    def _park(self, path):
        s, m = self.service, self.main
        check(all(j.draft.is_file() for j in s.book_jobs(path)), "找不到审核草稿，未切换工程")
        if self.free:
            self.resume()  # Includes saving just the editable page and checking its version.
        check(self.review.restore, "审核尚未就绪")
        # Decisions and page revisions are already in pending-*.mi18n. Remember
        # only UI state here, never a mutable scene or a position in the page list.
        s.bookmarks[path] = (s.displayed, self.panel.token, self.panel.selected_ids,
                             m.view_toggle.isChecked(), m.visible_layers)
        self.epoch += 1
        s.foreground = s.displayed = s.reload_target = None
        s.order = []
        self.review.leave()
        m.show_main_page()

    def _restore_review(self, path, jobs):
        s, m = self.service, self.main
        bookmark = s.bookmarks.get(path)
        pid = bookmark[0] if bookmark else None
        s.use(s.locks(path).get(pid, jobs[0]))
        if pid in s.batch["locked"]:
            s.batch["focus"] = pid
        self.epoch += 1
        s.foreground = s.reload_target = path
        try:
            self.lock(recovery=True)
            if bookmark:
                _, token, selection, editing, visible = bookmark
                m.set_visible_layers(visible)
                m.view_toggle.setChecked(editing)
            s.preview()
            if bookmark and token == self.panel.token and selection:
                self.panel.pick(selection[-1])
        except Exception:
            if self.review.restore:
                self.review.leave()
            s.foreground = s.reload_target = s.displayed = None
            s.order = []
            raise

    def confirm_undo(self, path, pages, whole, batch):
        def confirm():
            scope = f"整批 {len(pages)} 页" if whole else "本页"
            shown = "、".join(pages[:12]) + ("…" if len(pages) > 12 else "")
            message = (f"确认撤回《{path.name}》的{scope}修改？\n涉及页码：{shown}\n"
                       f"批次 {batch['id'][:8]} · {batch['summary'][:160]}\n\n"
                       "将恢复至该批修改前，之后的手动修改也会丢失。此操作无法撤销。")
            return QMessageBox.question(self.main, "确认撤回", message,
                                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes
        return self.call(confirm)

    def ensure_saved(self):
        def verify():
            m = self.main
            m.text_ctrl._commit_pending_text_command()
            check(not (m.has_unsaved_changes() or m.project_ctrl._active_save_workers or
                       m.threadpool.activeThreadCount() or m.task_runner_ctrl.is_processing_queue),
                  "请先保存修改并等待当前操作完成")
        self.call(verify)

    def reload_page(self, path, pid):
        def reload():
            m = self.main
            if self.free:
                self._load(path, pid)
                self._free_panel(path, pid)
            else:
                m.project_ctrl.thread_load_project(str(path), on_success=m.show_main_page)
        self.call(reload)

    def _load(self, path, pid):
        from PySide6.QtGui import QUndoStack
        m = self.main
        m.image_ctrl.clear_state()
        m.project_ctrl.load_state_to_ui(m.project_ctrl.load_project(str(path)))
        m.setWindowTitle(f"{path.name}[*]")
        index = next(i for i,k in enumerate(m.image_files) if m.image_states[k]["page_id"] == pid)
        m.image_ctrl.refresh_page_list()
        m.image_ctrl.set_page_list_current_row(index, emit_signal=False)
        for key in m.image_files:
            stack = m.undo_stacks[key] = QUndoStack(m)
            stack.cleanChanged.connect(m._update_window_modified)
            stack.indexChanged.connect(m._bump_dirty_revision)
            m.undo_group.addStack(stack)
        m.image_ctrl.display_image_from_loaded(m.load_image(m.image_files[index]), index, switch_page=False)
        m.show_main_page()
        m.set_project_clean()

    def _free_panel(self, path, pid):
        self.panel.project_changed(path)
        self.panel._mode("free")
        self.panel.status.setText("本页可编辑 · 切页时保存")
        self.main.review_pages.show()
        self.main.page_list.hide()
        self.review.page = self.service.order.index(pid)+1
        self.review.restore_selection()
        self.panel.zoom.hide()
        self.panel.page_changed(pid)

    def edit_page(self, path, pid, order):
        def edit():
            m = self.main
            self.review.leave(keep_pages=True)
            try:
                self._load(path, pid)
            except Exception:
                self.review.enter()
                raise
            self.free = ExitStack()
            self.manual_id = pid
            m.dsh_editing_page = True
            self.free.callback(setattr, m, "dsh_editing_page", False)
            self.free.callback(m.setAcceptDrops, m.acceptDrops())
            m.setAcceptDrops(False)
            for widget in (m.page_list, m.review_pages):
                self.free.callback(widget.setVisible, not widget.isHidden())
            m.page_list.hide()
            m.review_pages.show()
            tools = [m.title_bar.project_chip, m.title_bar.autosave_switch,
                     m.set_all_button, m.search_panel]
            tools.extend(s for s in m.findChildren(QShortcut) if s not in m.shortcut_ctrl.page_shortcuts)
            tools.extend(m.locked_navigation_tools())
            for tool in tools:
                if tool is not None and tool.isEnabled():
                    self.free.callback(tool.setEnabled, True)
                    tool.setEnabled(False)
            self._free_panel(path, pid)
        from PySide6.QtGui import QShortcut
        self.call(edit)

    def save_manual(self):
        from app.projects.native_state import save_archive
        m = self.main
        check(not (m.threadpool.activeThreadCount() or m.task_runner_ctrl.is_processing_queue), "请等待本页操作结束")
        m.text_ctrl._commit_pending_text_command()
        if m.has_unsaved_changes():
            path = Path(m.project_file)
            expected = archive.file_hash(path)
            check(all(j.active["expected"] == expected for j in self.service.book_jobs(path)),
                  "工程在应用外被修改，请先保留本页内容")
            m.project_ctrl.save_current_state()
            save_archive(m, str(path), only_page=self.manual_id, expected=expected)
            m.set_project_clean()
            self.service.sync_versions(path)
            self._free_panel(path, self.manual_id)

    def resume(self):
        def enter():
            self.save_manual()
            self.free.close()
            self.free = self.manual_id = None
            self.panel.zoom.show()
            self.review.enter()
        self.call(enter)

    def lock(self, recovery=False):
        def enter():
            m = self.main
            if not recovery:
                m.text_ctrl._commit_pending_text_command()
                check(not m.project_ctrl._active_save_workers, "Wait for save to finish")
                check(not (m.has_unsaved_changes() or m.task_runner_ctrl.is_processing_queue
                           or m.project_ctrl._autosave_save_pending or QApplication.activeModalWidget()
                           or QApplication.activePopupWidget()
                           or (m.image_files and not m.project_file) or m.threadpool.activeThreadCount()),
                      "Save unsaved work and wait for editor tasks/dialogs to finish")
            self.review.enter()
        self.call(enter)

    def unlock(self, path):
        def leave():
            m = self.main
            self.review.leave()
            if path and path.exists():
                m.project_ctrl.thread_load_project(str(path), on_success=m.show_main_page)
            elif path and m.project_file and Path(m.project_file).resolve() == path:
                m.image_ctrl.clear_state()
                m.project_ctrl.remove_recent_project(str(path))
                m.show_home_screen()
        self.call(leave)

    def _save_editable(self):
        service, m = self.service, self.main
        if (not self.free or service.closing or
                self._save_request != (self.epoch, service.foreground, self.manual_id)):
            self._save_request = None
            return
        if (m.threadpool.activeThreadCount() or m.task_runner_ctrl.is_processing_queue
                or not service.busy.acquire(False)):
            QTimer.singleShot(75, self, self._save_editable)
            return
        self._save_request = None
        try:
            self.save_manual()
        except Exception as exc:
            self.error(getattr(exc, "detail", str(exc)))
        finally:
            service.busy.release()

    def run(self, decision, page=None):
        if self.service.closing:
            return
        if decision == "save_page":
            if self.free and self._save_request is None:
                self._save_request = (self.epoch, self.service.foreground, self.manual_id)
                self._save_editable()
            return
        epoch = self.epoch
        token = self.panel.token
        selected = self.panel.selected_ids
        if decision in ("approve", "reject") and not selected:
            return
        if decision in ("approve", "reject", "page_rest", "approve_all") and not token:
            return
        if (decision == "page" and page and self.review.restore and self.service.step
                and self.service.busy.locked() and self.panel.active):
            # Inference operates on a private draft. Opening an independent original
            # here must not wait for the HTTP worker to finish that computation.
            order = self.service.order
            if 1 <= page <= len(order):
                path = self.service.foreground
                pid = order[page-1]
                if pid not in self.service.locks(path):
                    self.edit_page(path, pid, order)
                    return
        if decision in ("reset", "undo", "undo_batch"):
            m = self.main
            if not m.image_files or m.curr_img_idx < 0:
                return
            page = page or m.image_states[m.image_files[m.curr_img_idx]]["page_id"]
            if decision == "reset":
                answer = QMessageBox.question(m, "重做本页",
                    f"将第 {m.curr_img_idx+1} 页恢复为原稿？本页的文本框、译文、掩膜、补丁和回退记录将被清除，无法撤销。其他页不受影响。",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
                if answer != QMessageBox.Yes:
                    return
        def work():
            try:
                self.service.human(decision, page, token, selected, epoch=epoch)
            except Exception as exc:
                if getattr(exc, "detail", "") != "用户已取消撤回":
                    self.error(str(exc))
        Thread(target=work, daemon=True).start()

    def update(self, info):
        self.call(lambda: self.review.display(info) if not self.free else None)

    def error(self, message):
        def report():
            if self.review.restore:
                self.review.restore_selection()
                self.panel.status.setText(message)
                self.panel.details.setPlainText(message + "\n" + self.panel.details.toPlainText())
            else:
                QMessageBox.warning(self.main, "DSH", message)
        self.call(report)

    def progress(self, step):
        if not self.free:
            bid = self.service.batch["id"]
            self.call(lambda: self.panel.show_progress(step)
                      if self.review.restore and self.panel.batch_id == bid else None)

    def show_page(self, info, pages, preview, draft):
        def display():
            if self.review.restore and not self.free:
                self.review.display(info)
                self.review.show_page(info, pages, preview, draft)
        self.call(display)
