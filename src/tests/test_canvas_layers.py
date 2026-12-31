"""Exercise a real editor with isolated settings and a synthetic .mi18n page."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import msgpack
import numpy as np
from PIL import Image
from PySide6.QtCore import QEvent, QPointF, QSettings, Qt
from PySide6.QtGui import QUndoStack
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QGraphicsPixmapItem

from app.projects import archive
from app.projects.native_state import load_archive
from app.projects.project_state import save_state_to_proj_file
from app.ui.commands.inpaint import patch_stroke
from controller import MangaI18n
from pipeline.inpainting import InpaintingHandler
from server.schema import Brush, Create, Edit, Tools
from server.workspace import Workspace


class CanvasLayerTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_missing_layer_fields_are_rejected(self):
        for field in ("viewer_state", "blk_list", "brush_strokes"):
            with self.subTest(field=field):
                state = dict(viewer_state={}, blk_list=[], brush_strokes=[])
                del state[field]
                payload = msgpack.packb({
                    "manifest": msgpack.packb({"original_image_files": ["page"]}),
                    "pages": {"page": msgpack.packb({"image_state": state})},
                })
                with patch.object(archive, "entry", return_value=payload):
                    with self.assertRaisesRegex(ValueError, "第 1 页"):
                        load_archive(None, "invalid.mi18n")

    def test_binary_mask_preserves_holes_and_offset(self):
        mask = np.zeros((19, 31), np.uint8)
        mask[2:14, 3:27] = 255
        mask[4:9, 6:17] = 0
        stroke = patch_stroke(dict(mask=mask, bbox=[3, 4, 31, 19]))
        expected = np.pad(mask, ((4, 4), (3, 14)))
        actual = InpaintingHandler(None)._generate_mask_from_saved_strokes(
            [stroke], np.zeros((*expected.shape, 3), np.uint8))
        np.testing.assert_array_equal(expected, actual)

    def test_single_page_workspace_and_retired_preferences(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        settings = QSettings(str(root/"workspace.ini"), QSettings.IniFormat)
        settings.setValue("main_page/mode", "automatic")
        retired = ("export_raw_text", "export_translated_text", "export_inpainted_image")
        for key in retired:
            settings.setValue("export/" + key, True)
        settings.setValue("export/project_autosave_interval_min", 7)
        for module in ("app.ui.settings.settings_page", "app.controllers.projects",
                       "app.controllers.shortcuts", "app.ui.main_window.builders.workspace"):
            self.enterContext(patch(module+".QSettings", return_value=settings, create=True))
        files = [root/"one.png", root/"two.png"]
        sizes = [(173, 267), (221, 309)]
        for file, size in zip(files, sizes):
            Image.new("RGB", size, "white").save(file)
        path = root/"book.mi18n"
        with Workspace(path, lambda f: f(), lambda *args: None) as work:
            work.create(Create(path=str(path), inputs=list(map(str, files))), root/"private")
            work.save()
        snapshot = msgpack.unpackb(archive.entry(path, archive.STATE), raw=False)
        self.assertNotIn("report", snapshot)
        manifest = msgpack.unpackb(snapshot["manifest"], raw=False)
        self.assertFalse({"webtoon_mode", "webtoon_view_state"}.intersection(manifest))

        m = MangaI18n()
        try:
            self.assertFalse(settings.contains("main_page/mode"))
            self.assertFalse(any(settings.contains("export/" + key) for key in retired))
            ui = m.settings_page.ui
            self.assertEqual(ui.project_autosave_interval_spinbox.value(), 7)
            self.assertFalse(hasattr(ui, "export_page"))
            self.assertIs(ui.stacked_widget.widget(5), ui.shortcuts_page)
            self.assertIs(ui.stacked_widget.widget(6), ui.about_page)
            for name in ("webtoon_toggle", "manual_radio", "automatic_radio", "translate_button",
                         "cancel_button", "batch_report_button", "start_batch_process"):
                self.assertFalse(hasattr(m, name), name)
            self.assertFalse(hasattr(m.image_viewer, "webtoon_manager"))
            self.assertFalse(hasattr(m.pipeline, "batch_processor"))
            m.show()
            m.project_ctrl.load_project(str(path))
            m.show_main_page()
            for i in (0, 1, 0):
                m.image_ctrl.display_image_from_loaded(m.load_image(m.image_files[i]), i, switch_page=False)
                self.app.processEvents()
                rect = m.image_viewer.photo.boundingRect()
                self.assertEqual((rect.width(), rect.height()), sizes[i])
                self.assertTrue(m.view_toggle.isEnabled())
            tools = m.hbutton_group.get_button_group().buttons()
            self.assertEqual(len(tools), 6)
            self.assertTrue(all(button.isEnabled() for button in tools))
            m.settings_page.save_settings()
            m.project_ctrl.save_main_page_settings()
            self.assertFalse(settings.contains("main_page/mode"))
            self.assertFalse(any(settings.contains("export/" + key) for key in retired))
            self.assertEqual(settings.value("export/project_autosave_interval_min", type=int), 7)
        finally:
            m.set_project_clean()
            m.close()
            m.shutdown()
            QTest.qWait(30)
            m.deleteLater()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_paint_tools_on_canvas_and_close_during_review(self):
        from uuid import uuid4
        import socket
        from server import start_server
        from server.schema import Begin, End
        from server.service import Service
        root = Path(self.enterContext(TemporaryDirectory()))
        settings = QSettings(str(root/"test.ini"), QSettings.IniFormat)
        for module in ("app.ui.settings.settings_page", "app.controllers.projects",
                       "app.controllers.shortcuts", "app.ui.main_window.builders.workspace"):
            self.enterContext(patch(module+".QSettings", return_value=settings, create=True))
        path = root/"page.mi18n"
        source = root/"page.png"
        Image.new("RGB", (300, 400), "#abcdef").save(source)
        with Workspace(path, lambda f: f(), lambda *args: None) as work:
            work.create(Create(path=str(path), inputs=[str(source)]), root/"private")
            work.save()
        m = MangaI18n()
        server = start_server(m, root/"private", port=0)
        try:
            m.resize(1280, 800)
            m.show()
            m.project_ctrl.load_project(str(path))
            m.show_main_page()
            key = m.image_files[0]
            m.undo_stacks[key] = QUndoStack(m)
            m.undo_group.addStack(m.undo_stacks[key])
            m.image_ctrl.display_image_from_loaded(m.load_image(key), 0, switch_page=False)
            QTest.qWait(80)
            viewer = m.image_viewer
            def click(tool, x, y):
                m.tool_buttons["patch_"+tool].click()
                self.app.processEvents()
                QTest.mouseClick(viewer.viewport(), Qt.LeftButton, pos=viewer.mapFromScene(QPointF(x,y)))
            click("paint", 40, 65)
            self.assertEqual(len(m.layers.patches), 1)
            self.assertEqual(tuple(viewer.get_image_array()[65,40]), (255,255,255))
            click("pick", 70, 80)
            self.assertEqual(m.paint_color.text(), "#ABCDEF")
            click("erase", 40, 65)
            self.assertEqual(len(m.layers.patches), 0)
            m.undo_group.undo()
            self.assertEqual(len(m.layers.patches), 1)
            m.undo_group.undo()
            m.set_project_clean()
            actor = uuid4().hex
            ids = server.inspect(path)["page_ids"]
            bid = server.request("begin", Begin(path=str(path),page_ids=ids), actor, None)["batch_id"]
            server.request("end", End(summary="查看"), actor, bid)
            self.assertTrue(m.dsh_locked)
            self.assertTrue(server.thread.is_alive())
            server.busy.acquire()
            self.assertFalse(m.close())
            server.busy.release()
            QTest.qWait(350)
            self.assertFalse(m.isVisible())
            self.assertFalse(server.thread.is_alive())
            with socket.socket() as sock:
                sock.settimeout(1)
                self.assertNotEqual(sock.connect_ex(server.address), 0)
            self.assertEqual(Service(root/"private", server.ui).batch["id"], bid)
        finally:
            server.stop()
            m.set_project_clean()
            m.close()
            m.shutdown()
            m.deleteLater()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_reopen_preview_edit_export_and_undo(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        settings = QSettings(str(root/"test.ini"), QSettings.IniFormat)
        for module in ("app.ui.settings.settings_page", "app.controllers.projects",
                       "app.controllers.shortcuts", "app.ui.main_window.builders.workspace"):
            self.enterContext(patch(module+".QSettings", return_value=settings, create=True))
        path = root/"page.mi18n"
        source = root/"page.jpg"
        Image.new("RGB", (301, 400), "white").save(source)
        with Workspace(path, lambda f: f(), lambda *args: None) as work:
            work.create(Create(path=str(path), inputs=[str(source)]), root/"private")
            work.edit(Edit(items=[dict(page=1, box=[40, 60, 120, 150], source_text="source",
                                       translation="test")], render=True))
            work.brush(Brush(page=1, mode="paint", points=[(50, 65), (90, 80)], width=9))
            patches = [dict(bbox=[40, 60, 80, 90], image=np.zeros((90, 80, 3), np.uint8))]
            with patch.object(InpaintingHandler, "inpaint_page_from_saved_strokes", return_value=patches):
                work.process("clean", Tools(pages=[1]))
            self.assertFalse(work.page(1)["brush_strokes"])
            self.assertTrue(np.any(work.composite(1, guides=True) != work.composite(1)))
            work.save()

        m = MangaI18n()
        try:
            m.resize(1280, 800)
            m.show()
            m.project_ctrl.load_project(str(path))
            m.show_main_page()
            key = m.image_files[0]
            m.undo_stacks[key] = QUndoStack(m)
            m.undo_group.addStack(m.undo_stacks[key])
            m.image_ctrl.display_image_from_loaded(m.load_image(key), 0, switch_page=False)
            self.app.processEvents()
            m.set_project_clean()
            viewer = m.image_viewer
            panel = m.layers
            self.assertTrue(viewer.text_items[0].isVisible())
            self.assertFalse(viewer.has_drawn_elements())
            m.image_ctrl.save_current_image(str(root/"result.png"))
            self.assertEqual(m.view_toggle.text(), "视图：渲染")
            self.assertAlmostEqual(m.view_toggle.geometry().center().x(),
                                   m.workspace_header.geometry().center().x(), delta=1)
            m.view_toggle.click()
            self.assertEqual(m.view_toggle.text(), "视图：编辑")

            def check_layer_alignment():
                self.app.processEvents()
                row = panel.buttons["original"].geometry().united(panel.buttons["text"].geometry())
                toggle = m.view_toggle
                self.assertAlmostEqual(m.layer_bar.mapTo(m, row.center()).x(),
                                       toggle.mapTo(m, toggle.rect().center()).x(), delta=1)
                self.assertGreater(m.layer_bar.mapTo(m, row.topLeft()).y(),
                                   toggle.mapTo(m, toggle.rect().bottomLeft()).y())

            check_layer_alignment()
            self.assertTrue(viewer.rectangles[0].isVisible())
            self.assertFalse(viewer.text_items[0].isVisible())
            m.image_ctrl.save_current_image(str(root/"edit.png"))
            self.assertEqual((root/"result.png").read_bytes(), (root/"edit.png").read_bytes())
            panel.buttons["text"].click()
            self.assertTrue(viewer.text_items[0].isVisible())
            self.assertTrue(viewer.rectangles[0].isVisible())
            panel.buttons["original"].click()
            self.assertFalse(viewer.photo.isVisible())
            self.assertTrue(viewer.rectangles[0].isVisible())
            m.image_ctrl.save_current_image(str(root/"overlays.png"))
            self.assertEqual((root/"result.png").read_bytes(), (root/"overlays.png").read_bytes())
            panel.buttons["original"].click()
            panel.buttons["boxes"].click()
            self.assertFalse(viewer.rectangles[0].isVisible())
            self.assertTrue(viewer.text_items[0].isVisible())
            panel.buttons["patches"].click()
            check_layer_alignment()
            self.assertTrue(viewer.text_items[0].isVisible())
            m.view_toggle.click()
            m.view_toggle.click()
            self.assertEqual(set(m.visible_layers), {"original", "patches", "text"})
            QTest.mouseClick(viewer.viewport(), Qt.LeftButton, pos=viewer.mapFromScene(QPointF(70, 80)))
            self.assertTrue(panel.remove.isEnabled())
            self.assertFalse(m.has_unsaved_changes())
            panel.remove.click()
            self.assertFalse(panel.patches)
            m.undo_group.undo()
            self.assertEqual(len(panel.patches), 1)
            panel.buttons["mask"].click()
            check_layer_alignment()
            self.assertTrue(panel.mask_preview)
            self.assertFalse(m.has_unsaved_changes())
            panel.load_mask.click()
            self.assertTrue(viewer.has_drawn_elements())
            self.assertTrue(np.any(viewer.get_mask_for_inpainting()))
            before = viewer.get_mask_for_inpainting().copy()
            previous_hash = panel.patches[0]["hash"]
            replacement = dict(bbox=[50, 70, 40, 20], image=np.zeros((20, 40, 3), np.uint8))
            with patch.object(m, "run_threaded") as worker:
                panel.repair.click()
                _, apply, _, finish, *_ = worker.call_args.args
                apply([replacement])
                finish()
            self.assertEqual([p["bbox"] for p in panel.patches], [replacement["bbox"]])
            self.assertFalse(viewer.has_drawn_elements())
            m.undo_group.undo()
            self.assertEqual([p["hash"] for p in panel.patches], [previous_hash])
            np.testing.assert_array_equal(viewer.get_mask_for_inpainting(), before)
            panel.buttons["boxes"].click()
            viewer.select_rectangle(viewer.rectangles[0])
            m.t_text_edit.setPlainText("changed")
            m.view_toggle.click()
            self.assertEqual(viewer.text_items[0].toPlainText(), "changed")
            self.assertFalse(viewer.rectangles[0].isVisible())
            self.assertTrue(all(i.isVisible() for i in viewer._scene.items()
                                if isinstance(i, QGraphicsPixmapItem)))
            m.image_ctrl.save_current_image_state()
            saved = root/"saved.mi18n"
            save_state_to_proj_file(m, str(saved))
            with Workspace(saved, lambda f: f(), lambda *args: None) as work:
                work.load()
                page = work.info(1, True)
                self.assertEqual(page["blocks"][0]["translation"], "changed")
                self.assertEqual((page["masks"], page["patches"], page["rendered"]), (1, 1, 1))
        finally:
            m.set_project_clean()
            m.close()
            m.shutdown()
            QTest.qWait(30)
            m.deleteLater()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_park_review_and_switch_books_with_identical_page_ids(self):
        from shutil import copyfile
        from uuid import uuid4
        from PySide6.QtWidgets import QMessageBox
        from server.desktop import Desktop
        from server.service import Service
        from server.schema import Begin, End
        from server import review
        root = Path(self.enterContext(TemporaryDirectory()))
        settings = QSettings(str(root/"switch.ini"), QSettings.IniFormat)
        for module in ("app.ui.settings.settings_page", "app.controllers.projects",
                       "app.controllers.shortcuts", "app.ui.main_window.builders.workspace"):
            self.enterContext(patch(module+".QSettings", return_value=settings, create=True))
        a, b = root/"a"/"book.mi18n", root/"b"/"book.mi18n"
        a.parent.mkdir()
        b.parent.mkdir()
        files = [str(root/name) for name in ("a.png", "b.png")]
        for name in files:
            Image.new("RGB", (301, 400), "white").save(name)
        m = MangaI18n()
        ui = Desktop(m)
        ui.service = s = Service(root/"private", ui)
        actor = uuid4().hex

        def wait_loaded(path):
            for _ in range(300):
                QTest.qWait(10)
                if (m.project_file and Path(m.project_file) == path and m.curr_img_idx >= 0
                        and not m.threadpool.activeThreadCount() and not m.task_runner_ctrl.is_processing_queue):
                    return
            self.fail(f"Did not load {path}")

        def add(bid, text, page=2):
            s.request("blocks", Edit(items=[dict(page=page, box=[10, 15, 120, 90],
                                                source_text=text)]), actor, bid)

        try:
            m.show()
            QTest.qWait(60)
            ids = s.create(Create(path=str(a), inputs=files))["page_ids"]
            copyfile(a, b)
            original = archive.file_hash(a)
            first = s.request("begin", Begin(path=str(a), page_ids=ids), actor, None)["batch_id"]
            for text in ("kept", "rejected", "pending"):
                add(first, text)
            add(first, "first page", 1)
            s.request("end", End(summary="book A"), actor, first)
            s.human("page", 2)
            for decision in ("approve", "reject"):
                m.dsh_panel.pick(m.dsh_panel.pending_cards[0].uid)
                s.human(decision, selected=m.dsh_panel.selected_ids)
            m.dsh_panel.pick(m.dsh_panel.pending_cards[0].uid)
            selected = m.dsh_panel.selected_ids
            m.view_toggle.click()
            m.layer_buttons["mask"].click()
            self.assertTrue(m.tool_browser.isEnabled())
            self.assertTrue(m.startup_nav_button.isEnabled())
            self.assertFalse(m.save_project_button.isEnabled())
            from app.ui.dayu_widgets.menu import MMenu
            actions = []
            with patch.object(MMenu, "exec_", lambda menu, pos: actions.extend(menu.actions())):
                m.tool_browser.click()
                self.assertTrue(any("打开其他工程" in action.text() for action in actions))
            m.project_browser_button.sig_file_changed.emit(str(b))
            wait_loaded(b)
            self.assertEqual(Path(m.project_ctrl.get_recent_projects()[0]["path"]), b)
            self.assertFalse(m.dsh_locked)
            self.assertTrue(m.edit_tools.isEnabled())
            self.assertTrue(m.save_project_button.isEnabled())
            self.assertEqual(archive.file_hash(a), original)
            self.assertEqual(set(s.locks(a)), set(ids))
            with patch.object(QMessageBox, "warning") as warning:
                self.assertFalse(m.project_ctrl.run_save_proj(str(a)))
                warning.assert_called_once()
            second = s.request("begin", Begin(path=str(b), page_ids=ids[:1]), actor, None)["batch_id"]
            add(second, "only B", 1)
            actions = []
            with patch.object(MMenu, "exec_", lambda menu, pos: actions.extend(menu.actions())):
                m.tool_browser.click()
                next(action for action in actions if "继续审核" in action.text()).trigger()
            self.assertEqual([Path(e["path"]) for e in m.startup_home._all_entries], [a, b])
            self.assertTrue(m.dsh_locked)
            self.assertEqual(ui.review.page, 2)
            self.assertEqual(m.dsh_panel.selected_ids, selected)
            self.assertTrue(m.layer_buttons["mask"].isChecked())
            ops = review.checkpoints(s.jobs[first].draft)[ids[1]]
            self.assertEqual([op["decision"] for op in ops], ["accept", "reject", None])
            s.request("end", End(summary="book B"), actor, second)
            self.assertEqual(m.dsh_panel.batch_id, first)
            self.assertEqual(Path(ui.current()), a)
            self.assertEqual(m.dsh_panel.selected_ids, selected)
            s.human("approve_all")
            wait_loaded(a)
            self.assertFalse(m.dsh_locked)
            self.assertEqual(set(s.locks(b)), {ids[0]})
            self.assertEqual(archive.file_hash(b), original)
            with s.workspace(a) as work:
                work.load()
                self.assertEqual([x.text for x in work.page(2)["blk_list"]], ["kept", "pending"])
            m.project_ctrl.thread_load_project(str(b))
            self.assertEqual(m.dsh_panel.batch_id, second)
            self.assertEqual([Path(e["path"]) for e in m.startup_home._all_entries], [b, a])
            self.assertEqual(m.dsh_panel.note.toPlainText(), "book B")
            s.human("approve_all")
            wait_loaded(b)
            self.assertEqual([x.text for x in m.blk_list], ["only B"])
            self.assertFalse(s.jobs)

            # Save an unlocked page before leaving a different page to DSH.
            third = s.request("begin", Begin(path=str(a), page_ids=ids[1:]), actor, None)["batch_id"]
            s.human("page", 1)
            self.assertTrue(m.tool_browser.isEnabled())
            m.view_toggle.click()
            m.image_viewer.select_rectangle(m.image_viewer.rectangles[0])
            m.t_text_edit.setPlainText("manual A")
            with patch.object(ui, "error") as error, patch(
                    "app.projects.native_state.save_archive", side_effect=OSError("write failed")):
                m.project_ctrl.thread_load_project(str(b))
                error.assert_called_once()
            self.assertTrue(ui.free)
            self.assertEqual(s.foreground, a)
            self.assertTrue(m.has_unsaved_changes())
            m._open_project_from_home(str(b))
            wait_loaded(b)
            self.assertIsNone(s.foreground)
            add(third, "background")
            s.request("end", End(summary="third"), actor, third)
            self.assertFalse(m.dsh_locked)
            self.assertEqual([x.text for x in m.blk_list], ["only B"])
            with s.workspace(a) as work:
                work.load()
                self.assertEqual(work.page(1)["blk_list"][0].translation, "manual A")
            m._open_project_from_home(str(a))
            self.assertEqual(m.dsh_panel.batch_id, third)
            self.assertEqual([Path(e["path"]) for e in m.startup_home._all_entries], [a, b])
            s.human("approve_all")
            wait_loaded(a)
            self.assertFalse(s.jobs)
        finally:
            if ui.free:
                ui.resume()
            if ui.review.restore:
                ui.unlock(None)
            m.set_project_clean()
            m.close()
            m.shutdown()
            QTest.qWait(30)
            m.deleteLater()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_manual_edit_of_unlocked_page_and_reset_confirmation(self):
        from uuid import uuid4
        from PySide6.QtWidgets import QMessageBox
        from server.desktop import Desktop
        from server.service import Service
        from server.schema import Begin, End
        root = Path(self.enterContext(TemporaryDirectory()))
        settings = QSettings(str(root/"page.ini"), QSettings.IniFormat)
        for module in ("app.ui.settings.settings_page", "app.controllers.projects",
                       "app.controllers.shortcuts", "app.ui.main_window.builders.workspace"):
            self.enterContext(patch(module+".QSettings", return_value=settings, create=True))
        path = root/"book.mi18n"
        files = [str(root/name) for name in ("one.png", "two.png")]
        for name in files:
            Image.new("RGB", (301, 400), "white").save(name)
        m = MangaI18n()
        ui = Desktop(m)
        ui.service = service = Service(root/"private", ui)
        try:
            m.show()
            QTest.qWait(70)
            ids = service.create(Create(path=str(path), inputs=files))["page_ids"]
            actor = uuid4().hex
            bid = service.request("begin", Begin(path=str(path), page_ids=ids), actor, None)["batch_id"]
            service.request("blocks", Edit(items=[dict(page=n, box=[10, 15, 120, 90],
                            source_text="Hello", translation="A") for n in (1, 2)], render=True), actor, bid)
            service.request("end", End(summary="两页各增加一块"), actor, bid)
            m.dsh_panel.pick(m.dsh_panel.pending_cards[0].uid)
            service.human("approve", selected=m.dsh_panel.selected_ids)
            service.human("page", 1)
            self.assertFalse(m.dsh_locked)
            self.assertTrue(m.edit_tools.isEnabled())
            self.assertTrue(m.dsh_panel.save_page.isVisible())
            m.view_toggle.click()
            m.image_viewer.select_rectangle(m.image_viewer.rectangles[0])
            m.t_text_edit.setFocus()
            m.t_text_edit.setPlainText("manual")
            QTest.keyClick(m.t_text_edit, Qt.Key_Z, Qt.ControlModifier)
            self.assertEqual(m.blk_list[0].translation, "A")
            m.undo_tool_group.get_button_group().buttons()[1].click()
            self.assertEqual(m.blk_list[0].translation, "manual")
            QTest.keyClick(m.t_text_edit, Qt.Key_S, Qt.ControlModifier)
            self.assertFalse(m.has_unsaved_changes())
            self.assertTrue(m.dsh_panel.save_page.isVisible())
            with patch.object(QMessageBox, "question", return_value=QMessageBox.No) as prompt:
                m.dsh_panel.redo_page.click()
                prompt.assert_called_once()
            with service.workspace(path) as work:
                work.load()
                self.assertEqual(work.page(1)["blk_list"][0].translation, "manual")
                self.assertFalse(work.page(2)["blk_list"])
            service.human("page", 2)
            self.assertTrue(m.dsh_locked)
            self.assertTrue(all(not s.isEnabled() for s in m.shortcut_ctrl.page_shortcuts))
            with patch.object(m.project_ctrl, "thread_load_project"):
                service.human("approve_all")
                service.human("reset", ids[0])
            with service.workspace(path) as work:
                work.load()
                self.assertEqual(work.status()["page_ids"], ids)
                self.assertFalse(work.page(1)["blk_list"])
                self.assertEqual(work.page(2)["blk_list"][0].translation, "A")
        finally:
            if ui.free:
                ui.resume()
            if ui.review.restore:
                ui.unlock(None)
            m.set_project_clean()
            m.close()
            m.shutdown()
            QTest.qWait(30)
            m.deleteLater()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)
