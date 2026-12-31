"""Exercise real Qt shortcuts and persisted pages, with no external model or DSH."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import numpy as np
from PIL import Image
from PySide6.QtCore import Qt, QSettings, QEvent
from PySide6.QtGui import QTextDocument
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from controller import MangaI18n
from app.controllers.search_replace import SearchOptions
from app.ui.commands.page import ProcessingPages
from server.schema import Create, Edit
from server.workspace import Workspace


class PageHistoryTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        settings = QSettings(str(root/"test.ini"), QSettings.IniFormat)
        for module in ("app.ui.settings.settings_page", "app.controllers.projects",
                       "app.controllers.shortcuts", "app.ui.main_window.builders.workspace"):
            self.enterContext(patch(module+".QSettings", return_value=settings, create=True))
        self.path = root/"test.mi18n"
        files = [str(root/name) for name in ("1.png", "2.png")]
        for f in files:
            Image.new("RGB", (320, 400), "white").save(f)
        with self.open() as w:
            w.create(Create(path=str(self.path), inputs=files), root/"private")
            w.edit(Edit(items=[dict(page=i, box=[40,60,120,150], source_text="source",
                                    translation="test") for i in [1,2]], render=True))
            w.save()
        self.m = m = MangaI18n()
        self.addCleanup(self.dispose)
        self.project = p = m.project_ctrl
        m.default_error_handler = lambda err: self.fail(str(err))
        p._recovery_project_path = lambda: str(root/"recovery.mi18n")
        m.resize(1440, 850)
        m.show()
        m.activateWindow()
        p.load_project(str(self.path))
        m.show_main_page()
        p.update_ui_from_project()
        self.wait()
        self.viewer = m.image_viewer
        self.s, self.t = m.s_text_edit, m.t_text_edit
        self.undo, self.redo = m.undo_tool_group.get_button_group().buttons()
        m.view_toggle.click()
        self.viewer.select_rectangle(self.viewer.rectangles[0])
        self.paths = m.image_files[:]
        self.stacks = [m.undo_stacks[f] for f in self.paths]

    def wait(self):
        for _ in range(300):
            QTest.qWait(10)
            if not self.m.threadpool.activeThreadCount() and not self.m.task_runner_ctrl.is_processing_queue:
                return
        self.fail("editor queue did not drain")

    def dispose(self):
        self.wait()
        self.m.set_project_clean()
        self.m.close()
        self.m.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def open(self):
        return Workspace(self.path, lambda f:f(), lambda *args:None)

    def disk(self, page=1):
        with self.open() as w:
            w.load()
            state = w.page(page)
            blk = state["blk_list"][0]
            doc = QTextDocument()
            text = state["viewer_state"]["text_items_state"][0]["text"]
            if "<html" in text:
                doc.setHtml(text)
            else:
                doc.setPlainText(text)
            return blk.text, blk.translation, doc.toPlainText()

    def ctrl(self, key, widget=None):
        widget = widget or self.viewer
        widget.setFocus()
        self.app.processEvents()
        QTest.keyClick(widget, key, Qt.ControlModifier)
        self.app.processEvents()

    def type(self, widget, text):
        widget.setFocus()
        widget.selectAll()
        QTest.keyClicks(widget, text)

    def turn(self, index):
        pages = self.m.page_list
        QTest.mouseClick(pages.viewport(), Qt.LeftButton, pos=pages.visualItemRect(pages.item(index)).center())
        for _ in range(150):
            QTest.qWait(10)
            if self.m.curr_img_idx == index:
                break
        self.assertEqual(self.m.curr_img_idx, index)

    def test_fast_switch_restore_original_render_and_raw_translation(self):
        initial = self.disk()
        self.type(self.t, "sample")
        self.turn(1)
        self.ctrl(Qt.Key_Z)
        self.assertEqual([st.count() for st in self.stacks], [1,0])
        self.turn(0)
        self.ctrl(Qt.Key_Z, self.m.paint_width)
        self.assertEqual(self.m.blk_list[0].translation, initial[1])
        self.assertEqual(self.viewer.text_items[0].toPlainText(), initial[2])
        self.assertFalse(self.m.has_unsaved_changes())
        self.ctrl(Qt.Key_S)
        self.wait()
        self.assertEqual(self.disk(), initial)
        self.redo.click()
        self.assertEqual(self.viewer.text_items[0].toPlainText(), "sample")

    def test_immediate_save_text_field_and_toolbar_share_history(self):
        self.type(self.t, "changed")
        self.ctrl(Qt.Key_S, self.t)
        self.wait()
        self.assertFalse(self.m.has_unsaved_changes())
        self.assertEqual(self.disk(), ("source", "changed", "changed"))
        self.assertIn("修改译文", self.undo.toolTip())
        self.ctrl(Qt.Key_Z, self.t)
        self.assertEqual(self.t.toPlainText(), "test")
        self.assertTrue(self.m.has_unsaved_changes())
        self.assertEqual(self.stacks[0].index(), 0)
        self.redo.click()
        self.assertFalse(self.m.has_unsaved_changes())
        self.type(self.s, "ocr")
        self.undo.click()
        self.assertEqual(self.s.toPlainText(), "source")
        self.ctrl(Qt.Key_Y, self.s)
        self.assertEqual(self.m.blk_list[0].text, "ocr")
        self.ctrl(Qt.Key_Z, self.s)
        self.assertFalse(self.m.has_unsaved_changes())

    def test_canvas_and_unrendered_text(self):
        self.m.set_layer_visible("text", True)
        self.m.layers.apply_selection()
        item = self.viewer.text_items[0]
        self.viewer.setFocus()
        item.setSelected(True)
        item.enter_editing_mode()
        item.setFocus()
        original = item.toPlainText()
        QTest.keyClicks(self.viewer, "X")
        self.ctrl(Qt.Key_Z)
        QTest.qWait(450)
        self.assertEqual(item.toPlainText(), original)
        self.assertEqual(self.stacks[0].index(), 0)
        self.assertEqual(self.m.blk_list[0].translation, "test")
        item.exit_editing_mode()
        self.viewer.clear_text_items()
        self.viewer.select_rectangle(self.viewer.rectangles[0])
        self.type(self.t, "draft")
        self.ctrl(Qt.Key_Z, self.t)
        self.assertEqual(self.m.blk_list[0].translation, "test")
        self.ctrl(Qt.Key_Y, self.t)
        self.assertEqual(self.m.blk_list[0].translation, "draft")

    def test_automatic_and_manual_failures_keep_recovery(self):
        self.type(self.s, "unsaved")
        recovery = Path(self.project._recovery_project_path())
        recovery.write_bytes(b"backup")
        with patch.object(self.m.settings_page, "get_export_settings", return_value={"project_autosave_enabled":True}), \
             patch.object(self.project, "save_project", side_effect=OSError("simulated failure")), \
             patch.object(self.m, "default_error_handler"), patch("app.controllers.projects.MMessage.warning"):
            self.project.autosave_project()
            self.wait()
            self.assertTrue(self.m.has_unsaved_changes())
            self.ctrl(Qt.Key_S)
            self.wait()
            self.assertTrue(self.m.has_unsaved_changes())
        self.assertEqual(recovery.read_bytes(), b"backup")
        self.assertEqual(self.disk()[0], "source")

    def test_save_coalescing_and_frozen_revision(self):
        release = Event()
        captured = []
        save = self.project.save_project
        def delayed(path, snapshot):
            release.wait(3)
            captured.append(snapshot.image_states[self.paths[0]]["blk_list"][0].translation)
            save(path, snapshot)
        with patch.object(self.project, "save_project", side_effect=delayed):
            self.type(self.t, "one")
            self.ctrl(Qt.Key_S)
            self.type(self.t, "two")
            self.ctrl(Qt.Key_S)
            self.type(self.t, "three")
            self.ctrl(Qt.Key_S)
            release.set()
            self.wait()
        self.assertEqual(captured, ["one", "three"])
        self.assertEqual(self.disk()[1:], ("three", "three"))
        self.assertFalse(self.m.has_unsaved_changes())

    def test_skip_and_replace_all_are_local(self):
        self.m.image_ctrl.handle_toggle_skip_images(self.paths, True)
        self.ctrl(Qt.Key_Z)
        self.assertEqual([self.m.image_states[k]["skip"] for k in self.paths], [False,True])
        opts = SearchOptions("source", "changed", scope_all_images=True, in_target=False)
        with patch.object(self.m.search_ctrl, "_gather_options", return_value=opts), \
             patch.object(self.m.search_ctrl, "search"):
            self.m.search_ctrl.replace_all()
        self.ctrl(Qt.Key_Z)
        self.assertEqual([self.m.image_states[k]["blk_list"][0].text for k in self.paths], ["source","changed"])
        self.turn(1)
        self.ctrl(Qt.Key_Z)
        self.assertEqual(self.m.blk_list[0].text, "source")
        self.ctrl(Qt.Key_Z)
        self.assertFalse(self.m.has_unsaved_changes())

    def test_multi_page_ocr_and_translation(self):
        def recognize(single, *, page, **kwargs):
            page["blk_list"][0].text = "OCR"
        def translate(single, *, page, **kwargs):
            page["blk_list"][0].translation = "word"
        with patch.object(self.m, "get_selected_page_paths", return_value=self.paths), \
             patch("app.controllers.manual_workflow.validate_ocr",return_value=True), \
             patch("app.controllers.manual_workflow.validate_translator",return_value=True), \
             patch.object(self.m.pipeline, "OCR_image",side_effect=recognize), \
             patch.object(self.m.pipeline, "translate_image",side_effect=translate), \
             patch("app.controllers.manual_workflow.pyside_word_wrap", return_value=("word",12)):
            self.m.ocr()
            self.wait()
            self.m.translate_image()
            self.wait()
        self.assertEqual([s.count() for s in self.stacks], [2,2])
        self.ctrl(Qt.Key_Z)
        self.ctrl(Qt.Key_Z)
        self.ctrl(Qt.Key_S)
        self.wait()
        self.assertEqual(self.disk()[:2], ("source", "test"))
        self.assertEqual(self.disk(2)[0], "OCR")
        self.assertEqual(self.disk(2)[1].lower(), "word")
        self.assertEqual(self.disk(2)[2], "word")

    def test_processing_result_cannot_overwrite_a_later_edit(self):
        work = ProcessingPages(self.m, self.paths)
        self.type(self.s, "later")
        with patch("app.ui.commands.page.MMessage.warning"):
            work.publish(self.paths[0], "stale")
        self.assertEqual(self.m.blk_list[0].text,"later")

    def test_multi_segmentation_cleanup_and_reload(self):
        from PySide6.QtGui import QPainterPath
        mask = QPainterPath()
        mask.addRect(10, 20, 16, 18)
        stroke = dict(path=mask, pen="#ffff0000", brush="#80ff0000", width=2)
        patches = [dict(bbox=[10,20,16,18], image=np.zeros((18,16,3), np.uint8))]
        with patch.object(self.m, "get_selected_page_paths", return_value=self.paths), \
             patch.object(self.viewer.drawing_manager, "make_segmentation_stroke_data",return_value=stroke), \
             patch.object(self.m.pipeline.inpainting, "inpaint_page_from_saved_strokes",return_value=patches):
            self.m.load_segmentation_points()
            self.wait()
            self.assertEqual([s.count() for s in self.stacks], [1,1])
            self.m.inpaint_and_set()
            self.wait()
        self.assertEqual([s.count() for s in self.stacks], [2,2])
        self.ctrl(Qt.Key_Z)
        self.ctrl(Qt.Key_S)
        self.wait()
        with self.open() as w:
            w.load()
            self.assertEqual([w.info(i)["masks"] for i in (1,2)], [1,0])
            self.assertEqual([w.info(i)["patches"] for i in (1,2)], [0,1])
        self.turn(1)
        self.ctrl(Qt.Key_Z)
        self.assertEqual(len(self.viewer.save_brush_strokes()),1)
        self.ctrl(Qt.Key_Y)
        self.assertEqual(len(self.m.layers.patches),1)

    def test_resize_delete_after_switch(self):
        original = tuple(self.m.blk_list[0].xyxy)
        self.m.text_ctrl.change_all_blocks_size(3)
        self.turn(1)
        self.turn(0)
        self.ctrl(Qt.Key_Z)
        self.assertEqual(tuple(self.m.blk_list[0].xyxy),original)
        self.viewer.select_rectangle(self.viewer.rectangles[0])
        self.m.delete_selected_box()
        self.assertFalse(self.m.blk_list)
        self.turn(1)
        self.turn(0)
        self.ctrl(Qt.Key_Z)
        self.assertEqual(self.m.blk_list[0].translation,"test")
        self.assertEqual(len(self.viewer.text_items),1)

    def test_format_rebinds_to_current_scene(self):
        self.m.set_layer_visible("text",True)
        self.m.layers.apply_selection()
        item = self.viewer.text_items[0]
        self.m.text_ctrl.on_text_item_selected(item)
        item.selected = True
        old = item.bold
        self.m.bold_button.click()
        self.assertNotEqual(item.bold, old)
        self.turn(1)
        self.turn(0)
        self.ctrl(Qt.Key_Z)
        self.assertEqual(self.viewer.text_items[0].bold,old)
        self.ctrl(Qt.Key_Y)
        self.assertNotEqual(self.viewer.text_items[0].bold,old)

    def test_language_and_multiple_saves_during_worker(self):
        old = self.m.s_combo.currentText()
        self.m.s_combo.setCurrentIndex((self.m.s_combo.currentIndex()+1)%self.m.s_combo.count())
        self.m.text_ctrl.set_src_trg_all()
        self.ctrl(Qt.Key_Z)
        self.assertEqual(self.m.s_combo.currentText(),old)
        done = Event()
        self.m.run_threaded(lambda:done.wait(2), lambda _: self.s.setPlainText("latest"))
        self.ctrl(Qt.Key_S)
        self.ctrl(Qt.Key_S)
        done.set()
        self.wait()
        self.assertEqual(self.disk()[0], "latest")
        self.assertFalse(self.m.has_unsaved_changes())

    def test_unicode_text_and_disk(self):
        self.t.setPlainText("甲😺乙")
        self.ctrl(Qt.Key_S)
        self.wait()
        self.t.setPlainText("甲😺丙")
        self.assertEqual(self.viewer.text_items[0].toPlainText(), "甲😺丙")
        self.ctrl(Qt.Key_Z, self.t)
        self.assertEqual(self.viewer.text_items[0].toPlainText(), "甲😺乙")
        self.ctrl(Qt.Key_Y)
        self.ctrl(Qt.Key_S)
        self.wait()
        self.assertEqual(self.disk()[1:], ("甲😺丙", "甲😺丙"))

    def test_detection_preserves_translation(self):
        from modules.utils.textblock import TextBlock
        handler = self.m.pipeline.block_detection
        old_id = self.m.blk_list[0].dsh_id
        with patch.object(handler, "block_detector_cache") as detector, \
             patch.object(handler, "annotate_language_if_auto"), \
             patch("app.controllers.manual_workflow.get_best_render_area"):
            detector.detect.return_value = [TextBlock(text_bbox=np.array(x)) for x in (
                [40,60,120,150], [180,230,250,280])]
            self.m.block_detect()
            self.wait()
        self.assertEqual(len(self.m.blk_list), 2)
        self.assertEqual(self.viewer.text_items[0].block_id, old_id)
        self.ctrl(Qt.Key_Z)
        self.assertEqual(len(self.m.blk_list),1)
        self.assertEqual(self.m.blk_list[0].translation,"test")

    def test_render_and_undo_after_navigation(self):
        self.viewer.clear_text_items()
        with patch("app.controllers.text.font_selected", return_value=True), \
             patch("app.controllers.text.pyside_word_wrap", return_value=("te\nst",12,80,90)):
            self.m.text_ctrl.render_text()
            self.wait()
        self.assertEqual(self.viewer.text_items[0].toPlainText(),"te\nst")
        self.turn(1)
        self.turn(0)
        self.ctrl(Qt.Key_Z)
        self.assertFalse(self.viewer.text_items)
        self.assertEqual(self.m.blk_list[0].translation,"test")
        self.ctrl(Qt.Key_Y)
        self.ctrl(Qt.Key_S)
        self.wait()
        self.assertEqual(self.disk()[2],"te\nst")

    def test_replace_across_rendered_line_break(self):
        item = self.viewer.text_items[0]
        self.m.text_ctrl.apply_text_from_command(
            item, "test", html="<b>te<br>st</b>", blk=self.m.blk_list[0])
        self.m.text_ctrl.on_text_item_selected(item)
        self.assertEqual(self.t.toPlainText(), "test")
        opts = SearchOptions("test", "found")
        with patch.object(self.m.search_ctrl, "_gather_options", return_value=opts), \
             patch.object(self.m.search_ctrl, "search"):
            self.m.search_ctrl.replace_all()
        self.assertEqual(self.t.toPlainText(), "found")
        self.assertEqual(item.toPlainText(), "found")
        self.ctrl(Qt.Key_Z)
        self.assertEqual(item.toPlainText(), "te\nst")
        self.assertEqual(self.t.toPlainText(), "test")
        self.ctrl(Qt.Key_S)
        self.wait()
        self.assertEqual(self.disk()[1:], ("test", "te\nst"))

    def test_edit_while_next_image_is_loading(self):
        release = Event()
        load = self.m.image_ctrl.load_image
        def wait_for_image(path):
            release.wait(2)
            return load(path)
        with patch.object(self.m.image_ctrl, "load_image", side_effect=wait_for_image):
            try:
                self.m.page_list.setCurrentItem(self.m.page_list.item(1))
                self.type(self.t, "late")
                self.assertEqual(self.viewer.text_items[0].toPlainText(), "late")
            finally:
                release.set()
            self.wait()
        self.assertEqual(self.m.curr_img_idx, 1)
        self.ctrl(Qt.Key_S)
        self.wait()
        self.assertEqual(self.disk()[1:], ("late", "late"))
        self.assertEqual(self.disk(2)[1], "test")
        self.turn(0)
        self.ctrl(Qt.Key_Z)
        self.assertEqual(self.m.blk_list[0].translation, "test")
