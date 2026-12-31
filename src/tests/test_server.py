"""Local HTTP only. Use an ephemeral socket so a running editor is never targeted."""
import json
import os
import socket
import tempfile
import time
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread
from types import SimpleNamespace as NS
from unittest.mock import patch
from uuid import uuid4

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import uvicorn
from PIL import Image
from PySide6.QtCore import QSettings
from PySide6.QtGui import QShortcut
from PySide6.QtWidgets import QApplication

from app.ui.main_window.window import MangaI18nUI

from app.projects.project_state import load_state_from_proj_file, save_state_to_proj_file
from app.projects import archive
from server.api import build_api
from server.desktop import Desktop
from server.journal import fingerprint
from server.service import Service


class LocalAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.target = self.tmp/"project.mi18n"
        self.img = self.tmp/"01.png"
        Image.new("RGB", (260, 320), "white").save(self.img)
        self.actor = uuid4().hex
        self.batch = None
        settings = QSettings(str(self.tmp/"ui.ini"), QSettings.IniFormat)
        with patch("app.ui.settings.settings_page.QSettings", return_value=settings, create=True), \
             patch("app.ui.main_window.builders.workspace.QSettings", return_value=settings):
            self.main = MangaI18nUI()
        self.main.dsh_locked = False
        self.main.project_file = None
        self.main.image_files = []
        self.main.text_ctrl = NS(_commit_pending_text_command=lambda: None)
        self.main.task_runner_ctrl = NS(is_processing_queue=False)
        self.main.threadpool = NS(activeThreadCount=lambda: 0)
        self.main.has_unsaved_changes = lambda: False
        self.main.project_ctrl = NS(_autosave_save_pending=False, _active_save_workers=[],
                                    thread_load_project=lambda path, **kw: setattr(self.main, "project_file", path),
                                    remove_recent_project=lambda path: None)
        self.main.image_ctrl = NS(clear_state=lambda: setattr(self.main, "project_file", None))
        self.ui = Desktop(self.main)
        self.ui.confirm_undo = lambda *args: True
        self.ui.service = self.server = Service(self.tmp/"private", self.ui)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        self.port = sock.getsockname()[1]
        self.http = uvicorn.Server(uvicorn.Config(build_api(self.server), log_config=None, access_log=False,
                                                  lifespan="off", ws="none"))
        self.thread = Thread(target=self.http.run, kwargs={"sockets": [sock]}, daemon=True)
        self.thread.start()
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(self.stop)

    def stop(self):
        self.http.should_exit = True
        self.thread.join(timeout=3)
        self.pool.shutdown(wait=False)
        if self.main.dsh_locked:
            self.ui.unlock(None)
        self.main.close()
        self.main.deleteLater()
        self.app.processEvents()

    def req(self, action, body=None, code=200, **headers):
        def send():
            h = {"X-Conversation-Id": self.actor, "Host": "127.0.0.1:18181", "Content-Type": "application/json"}
            if self.batch:
                h["X-Batch-Id"] = self.batch
            conn = HTTPConnection("127.0.0.1", self.port, timeout=15)
            try:
                conn.request("GET" if body is None else "POST", "/v1/"+action,
                             None if body is None else json.dumps(body), h | headers)
                resp = conn.getresponse()
                raw = resp.read()
                self.assertEqual(resp.status, code, raw[:300])
                return raw if resp.getheader("Content-Type") == "image/jpeg" else json.loads(raw)
            finally:
                conn.close()
        task = self.pool.submit(send)
        while not task.done():
            self.app.processEvents()
            time.sleep(.001)
        return task.result()

    def create(self, *inputs):
        return self.req("import", dict(path=str(self.target), inputs=list(map(str, inputs or [self.img]))))

    def start(self, pages=None):
        if not self.target.exists():
            self.create()
        self.ids = self.server.inspect(self.target)["page_ids"]
        self.batch = self.req("begin", dict(path=str(self.target), page_ids=pages or self.ids))["batch_id"]

    def decide(self, decision, service=None):
        panel = self.main.dsh_panel
        if not panel.selected_ids:
            panel.pick(panel.pending_cards[0].uid)
        (service or self.server).human(decision, token=panel.token, selected=panel.selected_ids)

    def assertLocked(self):
        m = self.main
        self.assertTrue(m.dsh_locked)
        self.assertTrue(m.isEnabled())
        self.assertTrue(m.dsh_panel.isEnabled())
        self.assertFalse(m.dsh_panel.isHidden())
        self.assertFalse(m.dsh_panel.isWindow())
        self.assertIs(m.workspace_splitter.widget(m.workspace_splitter.count() - 1), m.dsh_panel)
        self.assertIs(m._center_stack.currentWidget(), m.main_content_widget)
        self.assertIs(m.central_stack.currentWidget(), m.image_viewer)
        self.assertIsNone(self.app.activeModalWidget())
        for tool in (m.edit_tools, m.save_project_button, m.title_bar.autosave_switch,
                     m.undo_tool_group, m.insert_button, m.hbutton_group, m.page_list):
            self.assertFalse(tool.isEnabled())

    def test_inline_review_preserves_editor_on_rejection(self):
        m = self.main
        shortcut = QShortcut("Ctrl+S", m)
        m.show_main_page()
        m.s_text_edit.setPlainText("Original")
        m.image_viewer.scale(1.5, 1.5)
        original = m.image_viewer.scene()
        transform = m.image_viewer.transform()
        self.start()
        self.assertLocked()
        self.app.processEvents()
        self.assertIn("1 次请求", m.dsh_panel.summary.toolTip())
        self.req("pages")
        self.app.processEvents()
        self.assertIn("2 次请求", m.dsh_panel.summary.toolTip())
        self.assertFalse(shortcut.isEnabled())
        self.assertFalse(m.dsh_panel.accept_button.isEnabled())
        self.assertIsNot(m.image_viewer.scene(), original)
        self.assertEqual(len(m.image_viewer.scene().items()), 1)
        self.req("blocks", dict(items=[dict(page=1, box=[10, 10, 40, 40],
                                            source_text="Source", translation="Draft")]))
        self.req("end", {"summary":"审核本批修改"})
        self.assertLocked()
        self.assertFalse(m.dsh_panel.accept_button.isEnabled())
        self.assertFalse(m.dsh_panel.decline.isEnabled())
        self.assertTrue(m.dsh_panel.all_button.isEnabled())
        self.assertTrue(m.dsh_panel.rest.isEnabled())
        self.assertTrue(m.view_toggle.isEnabled())
        m.dsh_panel.pick(m.dsh_panel.pending_cards[0].uid)
        self.assertTrue(m.dsh_panel.accept_button.isEnabled())
        self.assertIn("Draft", m.review_fields[1].toPlainText())
        self.assertTrue(m.review_fields[1].isReadOnly())
        self.decide("reject")
        self.assertFalse(m.dsh_locked)
        self.assertTrue(shortcut.isEnabled())
        self.assertTrue(m.edit_tools.isEnabled())
        self.assertTrue(m.dsh_panel.isHidden())
        self.assertIs(m.image_viewer.scene(), original)
        self.assertEqual(m.image_viewer.transform(), transform)
        self.assertEqual(m.s_text_edit.toPlainText(), "Original")
        m.dsh_panel.project_changed(self.target)
        self.assertFalse(m.dsh_panel.isHidden())
        self.assertIn(self.actor, m.dsh_panel.actor.toolTip())
        self.assertTrue(m.dsh_panel.accept_button.isHidden())

    def commit(self):
        self.req("end", {"summary":"审核本批修改"})
        self.assertLocked()
        self.server.human("approve_all")
        self.assertFalse(self.main.dsh_locked)
        prev, self.batch = self.batch, None
        return prev

    def test_import_is_direct_exclusive_and_unaudited(self):
        with patch.object(self.server.journal, "start", side_effect=AssertionError("Import was audited")):
            created = self.create()
        self.assertTrue(created["created"])
        self.assertFalse(created["processed"])
        self.assertFalse(self.main.dsh_locked)
        self.assertTrue(self.main.dsh_panel.isHidden())
        self.assertFalse(self.server.journal.draft.exists())
        self.assertEqual(archive.ledger(self.target), {"batches": [], "operations": [], "reviews": []})
        original = fingerprint(self.target)
        self.req("import", dict(path=str(self.target), inputs=[str(self.img)]), 409)
        self.assertEqual(original, fingerprint(self.target))
        self.start()
        self.req("import", dict(path=str(self.tmp/"alt.mi18n"), inputs=[str(self.img)]), 422)
        self.assertFalse((self.tmp/"alt.mi18n").exists())
        self.commit()
        self.assertEqual([r["action"] for r in archive.ledger(self.target)["operations"]],
                         ["POST /v1/begin", "POST /v1/end"])

    def test_canonical_identifiers(self):
        for invalid in (str(uuid4()), "0"*32, "a"*32, uuid4().hex.upper(), uuid4().hex[:31]):
            self.req("options", code=401, **{"X-Conversation-Id": invalid})
            self.req("progress", code=422, **{"X-Batch-Id": invalid})
            self.req("audit?batch_id="+invalid, code=422)
        self.start()
        [block] = self.req("blocks", dict(items=[dict(page=1, box=[3, 3, 60, 60])]))["ids"]
        self.assertEqual(self.req("pages")["pages"][0]["blocks"][0]["id"], block)
        for identifier in [self.batch, block, self.actor, self.req("audit")["operations"][0]["id"]]:
            self.assertRegex(identifier, r"^[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}$")
        self.req("translations", dict(items=[dict(page=1, id="p1b1", translation="hi")]), 422)
        self.commit()

    def test_preprocess_resets_every_page_from_original_and_keeps_undo(self):
        import io
        second = self.tmp/"02.png"
        Image.new("RGB", (260, 320), "black").save(second)
        self.create(self.img, second)
        with self.server.workspace(self.target) as w:
            w.load()
            key = w.key(1)
            w.state.image_history[key] = [key, str(second)]
            w.state.current_history_index[key] = 1
            w.context = "prior context"
            w.save()
        self.start()
        self.req("settings", dict(pages=[2], skip=True))
        self.req("blocks", dict(items=[dict(page=2, box=[5, 5, 70, 80], source_text="old",
                                           translation="before", style=dict(bold=True))], render=True))
        self.req("brush", dict(page=1, mode="paint", points=[[6, 7]]))
        self.commit()
        before = archive.version(self.target)
        self.start()
        self.assertTrue(self.req("status")["requires_approval"])
        for flag, pixel in (("false", 0), ("true", 255)):
            jpeg = self.req("preview?page=1&original="+flag)
            with Image.open(io.BytesIO(jpeg)) as image:
                self.assertEqual(image.getpixel((1, 1))[0], pixel)
        self.req("preprocess", dict(pages=[1]), 422)
        self.req("preprocess", dict(skip=True), 422)
        seen = []
        with patch("server.workspace.TextBlockDetector.detect",
                   side_effect=lambda img: seen.append(int(img[0, 0, 0])) or []):
            result = self.req("preprocess", {})
        self.assertEqual(seen, [255, 0])
        self.assertEqual(result["processed_pages"], 2)
        self.assertFalse(any(result[k] for k in ("translated", "masks", "rendered", "patches", "detected")))
        self.assertFalse(self.req("pages")["pages"][1]["skip"])
        with self.server.workspace(self.server.journal.draft) as w:
            w.load()
            self.assertFalse(w.context)
            self.assertFalse(w.state.image_history)
        self.assertEqual(archive.version(self.target), before)
        batch = self.commit()
        self.req("undo", dict(path=str(self.target), page_id=self.ids[0], batch_id=batch))
        with self.server.workspace(self.target) as w:
            w.load()
            self.assertEqual(w.state.current_history_index[w.key(1)], 1)
            self.assertFalse(w.page(2)["skip"])

    def test_lock_audit_permissions_and_recovery(self):
        self.req("progress", code=401, **{"X-Conversation-Id": ""})
        self.req("progress", code=403, Origin="https://example.invalid")
        self.req("begin", dict(page_ids=[uuid4().hex], path="relative.mi18n"), 422)
        self.req("begin", dict(page_ids=[uuid4().hex], path=str(self.tmp/"no.ctpr")), 422)
        self.start()
        self.assertLocked()
        self.assertTrue(self.target.exists())
        self.assertFalse(self.req("status")["processed"])
        self.req("end", {"summary":"审核本批修改"}, 403, **{"X-Conversation-Id": uuid4().hex})
        self.req("begin", dict(page_ids=[uuid4().hex], path=str(self.target)), 422)
        self.req("approve", {}, 404)
        self.req("delete", {}, 404)
        self.req("blocks", dict(items=[dict(page=1, box=[1, 1, 40, 45])]))
        self.assertTrue(self.req("status")["requires_approval"])
        with patch("server.workspace.TextBlockDetector.detect", return_value=[]):
            self.req("preprocess", dict(pages=[1]), 422)
            self.assertTrue(self.req("preprocess", {})["processed"])
            self.assertTrue(self.req("preprocess", {})["processed"])
        self.req("end", {"summary":"审核本批修改"})
        self.req("render", {}, 409)
        report = self.req("audit")
        self.assertEqual(report["total"], 14)
        self.assertEqual(report["total"], sum(r["count"] for r in report["counts"]))
        self.assertEqual(report["batches"][0]["state"], "review")
        recovered = Service(self.tmp/"private", self.ui)
        self.assertEqual(recovered.batch["id"], self.batch)
        recovered.preview()
        while recovered.batch:
            self.decide("reject", recovered)
        self.assertFalse(self.main.dsh_locked)
        self.assertTrue(self.target.exists())

    def test_edits_and_exports(self):
        self.start()
        self.req("settings", dict(source="English", target="Simplified Chinese"))
        [bid] = self.req("blocks", dict(items=[dict(page=1, box=[10, 10, 200, 105],
                     angle=3, source_text="Hello", style=dict(bold=True, size=20))]))["ids"]
        self.req("brush", dict(page=1, points=[[12, 15], [70, 69]], mode="paint"))
        self.req("brush", dict(page=1, points=[[23, 25]], mode="erase"))
        self.assertEqual(self.req("status")["masks"], 1)
        self.req("brush", dict(page=1, mode="clear"))
        self.req("translations", dict(items=[dict(page=1, id=bid, translation="A"),
                                             dict(page=2, id="missing", translation="B")]), 422)
        self.assertEqual(self.req("status")["translated"], 0)
        self.req("translations", dict(items=[dict(page=1, id=bid, translation="Hi", expected_source="Hello")]))
        self.assertEqual(self.req("manuscript?missing=true")["pages"][0]["blocks"], [])
        self.assertTrue(self.req("preview?page=1&size=128").startswith(b"\xff\xd8"))
        self.assertEqual(self.req("pages?pages=1")["pages"][0]["rendered"], 1)
        cbz, pdf = self.tmp/"out.cbz", self.tmp/"out.pdf"
        for path in (cbz, pdf):
            self.req("export", dict(path=str(path)))
            self.assertTrue(path.exists())
        self.req("clear_boxes", {}, 409)
        first = self.commit()
        with zipfile.ZipFile(cbz) as z:
            self.assertEqual(z.namelist(), ["000001.png"])
            with z.open(z.namelist()[0]) as page, Image.open(page) as im:
                self.assertLess(im.convert("L").getextrema()[0], 200)
        self.assertTrue(pdf.read_bytes().startswith(b"%PDF"))
        before = archive.ledger(self.target)
        self.req("undo", dict(path=str(self.target), page_id=self.ids[0], batch_id=first))
        self.assertTrue(self.target.exists())
        self.assertEqual(archive.ledger(self.target), before)
        for path in (cbz, pdf):
            self.assertTrue(path.exists())  # Page undo never renames published books.

    def test_latest_batch_only_and_external_changes(self):
        self.start()
        first = self.commit()
        original = archive.version(self.target)
        self.start()
        self.req("settings", dict(source="Japanese"))
        second = self.commit()
        self.req("undo", dict(path=str(self.target), page_id=self.ids[0], batch_id=first), 409)
        before = archive.ledger(self.target)
        self.req("undo", dict(path=str(self.target), page_id=self.ids[0], batch_id=second))
        self.assertEqual(archive.version(self.target), original)
        self.assertEqual(archive.ledger(self.target), before)
        self.assertIsNone(archive.entry(self.target, archive.UNDO))
        self.req("undo", dict(path=str(self.target), page_id=self.ids[0], batch_id=first), 409)
        self.req("undo", dict(path=str(self.target), page_id=self.ids[0], batch_id=second), 409)
        self.start()
        self.req("end", {"summary":"审核本批修改"})
        self.target.write_bytes(b"external edit")
        with self.assertRaisesRegex(Exception, "File changed"):
            self.decide("approve")
        self.assertLocked()
        self.decide("reject")
        self.assertEqual(self.target.read_bytes(), b"external edit")

    def test_interrupt_and_append(self):
        self.assertIn("arrange", self.req("options")["actions"])
        self.req("begin", dict(page_ids=[uuid4().hex], path=str(self.target)), 404)
        self.req("import", dict(path=str(self.target), inputs=[str(self.tmp/"nonexistent.cbz")]), 422)
        self.assertFalse(self.target.exists())
        self.start()
        self.assertEqual(self.req("arrange", dict(action="insert", confirmed=True, inputs=[str(self.img)]))["page_count"], 2)
        self.req("blocks", dict(items=[dict(page=2, box=[1, 2, 25, 70], source_text="text")]), 409)
        self.assertEqual(len(self.req("pages")["pages"]), 2)
        self.server.human("interrupt")
        self.assertLocked()
        self.req("render", {}, 409)
        self.decide("reject")
        self.assertFalse(self.main.dsh_locked)
        self.assertTrue(self.target.exists())

    def test_portable_audit_undo_and_no_database(self):
        from server.schema import Undo
        import shutil
        import sqlite3
        with patch.object(sqlite3, "connect", side_effect=AssertionError("Unexpected database")):
            self.start()
            self.req("blocks", dict(items=[dict(page=1, box=[10, 10, 120, 100], source_text="first")]))
            self.commit()
            original = archive.version(self.target)
            self.start()
            self.req("replace", dict(field="source_text", find="first", replacement="second"))
            output = self.tmp/"sample.cbz"
            self.req("export", dict(path=str(output), allow_missing=True))
            self.assertEqual(list((self.tmp/"private").iterdir()), [self.server.journal.draft])
            with zipfile.ZipFile(self.server.journal.draft) as draft:
                self.assertFalse(any(k.startswith("outputs/") for k in draft.namelist()))
            second = self.commit()
            self.assertFalse(list((self.tmp/"private").iterdir()))
            with zipfile.ZipFile(self.target) as project:
                self.assertEqual(project.comment, archive.MAGIC)
                self.assertIn(archive.UNDO, project.namelist())
                self.assertEqual(sum(k.startswith("blobs/") for k in project.namelist()), 1)
                self.assertFalse(any(k.startswith("outputs/") for k in project.namelist()))
                log = json.loads(project.read("audit.json"))
                self.assertEqual(len(log["batches"]), 2)
                self.assertEqual(log["operations"][-1]["action"], "POST /v1/end")
                self.assertTrue(all(o["status"] == 200 for o in log["operations"]))
            copy = self.tmp/"moved.mi18n"
            shutil.copyfile(self.target, copy)
            fresh = Service(self.tmp/"other-machine", self.ui)
            self.assertEqual(fresh.journal.audit(second, copy)["total"], 4)
            fresh.revert(copy, self.ids[0], second, self.actor)
            self.assertEqual(archive.version(copy), original)
            self.assertNotEqual(archive.version(self.target), original)
            self.assertTrue(output.is_file())
            self.assertEqual(fresh.journal.latest(copy)["state"], "approved")
            with fresh.workspace(copy) as w:
                w.load()
                self.assertEqual(w.page(1)["blk_list"][0].text, "first")
                saved_as = self.tmp/"desktop-save-as.mi18n"
                save_state_to_proj_file(w.state, str(saved_as))
                self.assertEqual(archive.ledger(copy), archive.ledger(saved_as))
            self.assertFalse(list(self.tmp.rglob("*.sqlite")))

    def test_rejection_keeps_project_state_and_embeds_decision(self):
        self.start()
        self.commit()
        original = archive.version(self.target)
        self.start()
        self.req("settings", dict(source="Japanese"))
        self.req("end", {"summary":"审核本批修改"})
        self.decide("reject")
        self.assertEqual(archive.version(self.target), original)
        self.assertEqual(archive.ledger(self.target)["reviews"][-1]["decision"], "rejected")
        self.assertFalse(self.server.journal.draft.exists())

    def test_export_no_review_or_checkpoint(self):
        self.start()
        output = self.tmp/"book.cbz"
        self.req("export", dict(path=str(output)))
        self.assertTrue(zipfile.is_zipfile(output))
        self.req("export", dict(path=str(output)), 409)
        response = self.req("end", {"summary":"仅打包"})
        self.assertEqual(response["state"], "exported")
        self.assertFalse(self.main.dsh_locked)
        self.assertIsNone(Service(self.tmp/"private", self.ui).batch)
        self.assertIsNone(archive.entry(self.target, archive.UNDO))
        ledger = archive.ledger(self.target)
        self.assertEqual(ledger["reviews"], [])
        self.assertEqual(ledger["operations"][-1]["status"], 200)

    def test_paint_erase_reload_and_export(self):
        self.start()
        self.req("patch", dict(page=1, mode="paint", points=[[260, 4]]), 422)
        self.req("patch", dict(page=1, mode="rect", points=[[1,1]]), 422)
        self.req("patch", dict(page=1, mode="rect", color="#314159", points=[[4,5],[16,18]]))
        result = self.req("patch", dict(page=1, mode="paint", sample=[6,6], width=5, points=[[32,40],[60,40]]))
        self.assertEqual(result["color"], "#314159")
        self.req("patch", dict(page=1, mode="erase", width=3, points=[[40,40]]))
        self.commit()
        with self.server.workspace(self.target) as w:
            w.load()
            self.assertEqual(tuple(w.original(1)[40,35]), (255,255,255))
            self.assertEqual(tuple(w.composite(1)[40,35]), (49,65,89))
            self.assertEqual(tuple(w.composite(1)[40,40]), (255,255,255))
        self.start()
        out = self.tmp/"paint.cbz"
        self.req("export", dict(path=str(out)))
        self.req("end", dict(summary="打包"))
        with zipfile.ZipFile(out) as book, book.open("000001.png") as page, Image.open(page) as im:
            self.assertEqual(im.convert("RGB").getpixel((32,40)), (49,65,89))
            self.assertEqual(im.convert("RGB").getpixel((40,40)), (255,255,255))

    def test_whole_batch_confirmation_and_no_undo_audit(self):
        other = self.tmp/"other.png"
        other.write_bytes(self.img.read_bytes())
        self.create(self.img, other)
        self.start()
        self.req("settings", dict(source="Japanese"))
        self.commit()
        before = archive.ledger(self.target)
        self.main.project_file = str(self.target)
        from server.desktop import QMessageBox
        del self.ui.confirm_undo
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No) as confirm:
            with self.assertRaisesRegex(Exception, "取消"):
                self.server.human("undo_batch", self.ids[0])
            self.assertIn("整批 2 页", confirm.call_args.args[2])
            self.assertEqual(confirm.call_args.args[-1], QMessageBox.No)
        self.assertEqual(set(self.req("status")["undo_by_page"]), set(self.ids))
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            self.server.human("undo_batch", self.ids[0])
        self.assertFalse(self.req("status")["undo_by_page"])
        self.assertEqual(archive.ledger(self.target), before)

    def test_partial_undo_invalidates_whole_batch(self):
        other = self.tmp/"other.png"
        other.write_bytes(self.img.read_bytes())
        self.create(self.img, other)
        self.start()
        self.req("settings", dict(source="Japanese"))
        batch = self.commit()
        a, b = self.ids
        request = dict(path=str(self.target), page_id=a, batch_id=batch)
        with patch.object(self.ui, "confirm_undo", return_value=False):
            self.req("undo", request, 409)
        self.assertEqual(set(self.req("status")["undo_by_page"]), {a,b})
        self.req("undo", request)
        self.main.project_file = str(self.target)
        with self.assertRaisesRegex(Exception, "无法完整撤回"):
            self.server.human("undo_batch", b)
        self.assertEqual(self.req("status")["undo_by_page"], {b:batch})

    def test_drain_rejects_requests(self):
        self.server.closing = True
        self.req("options", code=503)
        self.assertFalse(self.server.inflight)

    def test_failed_save_keeps_entire_container(self):
        self.start()
        self.commit()
        before = fingerprint(self.target)
        with self.server.workspace(self.target) as w:
            w.load()
            w.page(1)["source_lang"] = "Japanese"
            with patch("app.projects.archive._copy", side_effect=OSError("no space")):
                with self.assertRaisesRegex(OSError, "no space"):
                    w.save()
        self.assertEqual(fingerprint(self.target), before)
        self.assertFalse(list(self.tmp.glob(".mi18n-*.tmp")))

    def test_cbz_import_and_false_ctpr_extension(self):
        archive = self.tmp/"two.cbz"
        with zipfile.ZipFile(archive, "w") as out:
            out.write(self.img, "1.png")
            out.write(self.img, "2.png")
        result = self.create(archive)
        self.assertEqual(result["page_count"], 2)
        self.assertFalse(result["processed"])
        legacy = self.target.with_suffix(".ctpr")
        self.target.rename(legacy)
        before = fingerprint(legacy)
        self.req("import", dict(path=str(self.target), inputs=[str(legacy)]), 422)
        self.req("import", dict(path=str(self.target), inputs=[str(legacy), str(self.img)]), 422)
        self.assertFalse(self.target.exists())
        self.start()
        self.req("arrange", dict(action="insert", confirmed=True, inputs=[str(legacy)]), 422)
        self.commit()
        with self.assertRaises(ValueError):
            load_state_from_proj_file(NS(), str(legacy))
        with self.assertRaises(ValueError):
            save_state_to_proj_file(None, str(legacy))
        self.assertEqual(fingerprint(legacy), before)

    def test_no_old_format_fallback(self):
        from urllib.parse import urlencode
        for name in ("old.ctpr", "renamed.mi18n", "archive.mi18n"):
            path = self.tmp/name
            if name == "archive.mi18n":
                with zipfile.ZipFile(path, "w") as z:
                    z.writestr("state.msgpack", b"old")
            else:
                path.write_bytes(b"SQLite format 3\\x00")
            before = fingerprint(path)
            query = urlencode(dict(path=str(path)))
            with patch("sqlite3.connect", side_effect=AssertionError("Unexpected database")):
                self.req("status?"+query, code=422)
                self.req("audit?"+query, code=422)
                self.req("begin", dict(page_ids=[uuid4().hex], path=str(path)), 422)
                self.req("undo", dict(path=str(path), batch_id="a"*32), 422)
                with self.assertRaises(ValueError):
                    load_state_from_proj_file(NS(), str(path))
            self.assertFalse(self.main.dsh_locked)
            self.assertFalse(self.server.journal.draft.exists())
            self.assertEqual(fingerprint(path), before)

    def test_ctpr_is_import_only(self):
        import shutil
        sample = Path(__file__).resolve().parents[2]/"data/projects/02_pepper_e06_en.ctpr"
        if not sample.is_file():
            self.skipTest("Comic Translate fixture unavailable")
        source = self.tmp/sample.name
        shutil.copyfile(sample, source)
        before = fingerprint(source)
        result = self.create(source)
        self.assertEqual(result["page_count"], 9)
        self.assertEqual(fingerprint(source), before)
        source.rename(self.tmp/"offline.ctpr")
        with patch("sqlite3.connect", side_effect=AssertionError("Import must be self-contained")):
            self.start()
            self.req("select", dict(pages=[2]))
            self.commit()
            self.assertEqual(self.req("status")["current_page"], 2)
            self.start()
            self.assertEqual(len(self.req("pages")["pages"]), 9)
            self.commit()
        self.assertTrue(archive.native(self.target))

    def test_page_decisions_scope_replay_and_recovery(self):
        second = self.tmp/"02.png"
        Image.new("RGB", (260, 320), "black").save(second)
        a, b = self.create(self.img, second)["page_ids"]
        self.start()
        self.req("end", {}, 422)
        self.req("end", {"summary":"   "}, 422)
        self.req("settings", dict(pages=[1, 2], source="Japanese"))
        self.req("blocks", dict(items=[dict(page=1, box=[1, 2, 25, 70], source_text="text")]))
        self.req("replace", dict(pages=[1], field="source_text", find="text", replacement="fixed"))
        self.req("end", {"summary":"语言和文本校订"})
        self.assertEqual(self.main.dsh_panel.note.toPlainText(), "语言和文本校订")
        self.assertIn("fixed", self.main.review_fields[0].toPlainText())
        self.main.dsh_panel.pick(self.main.dsh_panel.pending_cards[0].uid)
        self.assertNotIn("fixed", self.main.review_fields[0].toPlainText())
        token = self.main.dsh_panel.token
        self.server.human("reject", token=token, selected=self.main.dsh_panel.selected_ids)
        with self.assertRaisesRegex(Exception, "审核内容已改变"):
            self.server.human("approve", token=token)
        self.assertIn("fixed", self.main.review_fields[0].toPlainText())
        self.main.dsh_panel.pick(self.main.dsh_panel.pending_cards[0].uid)
        self.assertIn("text", self.main.review_fields[0].toPlainText())
        recovered = Service(self.tmp/"private", self.ui)
        recovered.preview()
        recovered.human("page_rest")
        self.assertEqual(list(recovered.locks(self.target)), [b])
        with recovered.workspace(self.target) as w:
            w.load()
            self.assertEqual(w.page(1)["source_lang"], "Auto")
            self.assertEqual(w.page(1)["blk_list"][0].text, "fixed")
            self.assertEqual(w.page(2)["source_lang"], "Auto")
        recovered.human("approve_all")
        with recovered.workspace(self.target) as w:
            w.load()
            self.assertEqual(w.page(2)["source_lang"], "Japanese")
        last = archive.ledger(self.target)["batches"][-1]
        self.assertEqual([op["decision"] for op in last["decisions"][a]], ["reject", "accept", "accept"])

    def test_disjoint_sessions_and_stable_order(self):
        second = self.tmp/"02.png"
        Image.new("RGB", (260, 320), "black").save(second)
        a, b = self.create(self.img, second)["page_ids"]
        self.start([a])
        self.req("settings", dict(pages=[2], skip=True), 409)
        self.req("settings", dict(pages=[1], source="Japanese"))
        self.req("end", {"summary":"第一页日文"})
        self.req("settings", dict(pages=[1], skip=True), 409)
        first, self.batch = self.batch, None
        self.actor = uuid4().hex
        self.req("begin", dict(path=str(self.target), page_ids=[a]), 409)
        self.start([b])
        self.req("settings", dict(pages=[2], source="English"))
        self.commit_other()
        self.server.human("approve_all")
        self.start([b])
        self.req("arrange", dict(action="move", page_id=b, before=a, confirmed=False), 422)
        self.req("arrange", dict(action="move", page_id=b, before=a, confirmed=True))
        self.commit()
        with self.server.workspace(self.target) as w:
            w.load()
            self.assertEqual(w.status()["page_ids"], [b, a])
            self.assertEqual(w.page(1)["source_lang"], "English")
            self.assertEqual(w.page(2)["source_lang"], "Japanese")
        self.assertEqual(self.req("status")["undo_by_page"][a], first)
        self.start([a])
        self.req("arrange", dict(action="remove", page_id=a, confirmed=True))
        deleted = self.commit()
        self.assertEqual(self.req("status")["page_ids"], [b])
        self.req("undo", dict(path=str(self.target), page_id=a, batch_id=deleted))
        self.assertEqual(self.req("status")["page_ids"], [b, a])
        self.start([a])
        self.req("arrange", dict(action="insert", before=a, inputs=[str(self.img)], confirmed=True))
        self.commit()
        order = self.req("status")["page_ids"]
        self.assertEqual(len(set(order)), 3)
        self.assertEqual((order[0], order[2]), (b, a))
        self.server.human("reset", a)
        with self.server.workspace(self.target) as w:
            w.load()
            self.assertFalse(w.info(3)["processed"])
            self.assertTrue(w.info(1)["processed"])

    def commit_other(self):
        self.req("end", {"summary":"第二页英文"})
        self.server.human("approve_all")
        self.batch = None
        self.assertTrue(self.main.dsh_locked)

    def test_rejected_creation_cannot_return_through_translation(self):
        self.start()
        [block] = self.req("blocks", dict(items=[dict(page=1, box=[10, 10, 200, 100], source_text="a")]))["ids"]
        self.req("translations", dict(items=[dict(page=1, id=block, translation="b")]))
        self.req("settings", dict(skip=True))
        self.req("end", dict(summary="添加文字并跳过"))
        self.decide("reject")
        self.server.human("approve_all")
        with self.server.workspace(self.target) as w:
            w.load()
            self.assertTrue(w.page(1)["skip"])
            self.assertFalse(w.page(1)["blk_list"])
            self.assertFalse(w.info(1)["rendered"])

    def test_reverse_approval_of_insert_and_immediate_export(self):
        self.start()
        extra = self.tmp/"two.png"
        Image.new("RGB", (301, 400), "gray").save(extra)
        result = self.req("arrange", dict(action="insert", inputs=[str(self.img), str(extra)],
                                         before=self.ids[0], confirmed=True))
        self.req("end", dict(summary="在封面前插入两页"))
        self.server.human("page", 2)
        self.decide("approve")
        self.server.human("approve_all")
        self.batch = None
        self.assertEqual(self.req("status")["page_ids"], result["page_ids"])
        self.start()
        self.req("settings", dict(pages=[1], source="English"))
        out = self.tmp/"not-approved.cbz"
        self.req("export", dict(path=str(out)))
        self.req("end", dict(summary="设置英语并打包"))
        self.decide("reject")
        self.assertTrue(zipfile.is_zipfile(out))
        self.assertFalse(self.main.dsh_locked)

    def test_reject_with_earlier_accept_and_later_independent_change(self):
        self.start()
        self.req("settings", dict(source="English"))
        self.req("settings", dict(target="Japanese"))
        self.req("settings", dict(skip=True))
        self.req("end", dict(summary="语言和跳过设置"))
        self.decide("approve")
        self.decide("reject")
        self.server.human("page_rest")
        with self.server.workspace(self.target) as w:
            w.load()
            self.assertEqual(w.page(1)["source_lang"], "English")
            self.assertEqual(w.page(1)["target_lang"], "Simplified Chinese")
            self.assertTrue(w.page(1)["skip"])

    def test_switch_while_http_worker_processes_a_private_draft(self):
        other = self.tmp/"other.mi18n"
        self.req("import", dict(path=str(other), inputs=[str(self.img)]))
        self.start()
        original = fingerprint(self.target)
        change = self.server.change

        def switch_during_processing(*args):
            self.server.progress(1, 2, "processing")
            def switch():
                self.assertFalse(self.ui.switch_project(other))
                self.main.project_ctrl.thread_load_project(str(other))
            self.ui.call(switch)
            self.server.progress(2, 2, "processing")
            return change(*args)

        with patch.object(self.server, "change", side_effect=switch_during_processing):
            self.req("settings", dict(skip=True))
        self.assertFalse(self.main.dsh_locked)
        self.req("end", {"summary": "background"})
        self.assertFalse(self.main.dsh_locked)
        self.assertEqual(fingerprint(self.target), original)
        self.assertEqual(self.req("progress")["state"], "review")
        bid, self.batch = self.batch, None
        self.assertEqual(Path(self.req("status")["path"]), other)
        self.assertFalse(self.req("audit")["batches"])
        self.assertTrue(self.ui.switch_project(self.target))
        self.assertEqual(self.main.dsh_panel.batch_id, bid)
        self.assertLocked()
        self.server.human("approve_all")
        with self.server.workspace(self.target) as work:
            work.load()
            self.assertTrue(work.page(1)["skip"])

    def test_locked_views_and_range_decisions(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QGraphicsRectItem, QGraphicsTextItem
        from app.ui.main_window.review_canvas import ACCEPTED, SELECTED
        self.start()
        m = self.main
        panel = m.dsh_panel
        scene = self.ui.review.scene

        def click(index):
            QTest.mouseClick(panel.pending_cards[index], Qt.LeftButton)

        def colored(color):
            return [i for i in scene.items() if isinstance(i, QGraphicsRectItem)
                    and i.pen().color().name() == color]

        def insert(x, word):
            self.req("blocks", dict(items=[dict(page=1, source_text=word, translation=word,
                          box=[x, 8, x+55, 99], style=dict(color="#123789", size=12))], render=True))

        insert(4, "A")
        self.req("brush", dict(page=1, mode="paint", points=[[15, 210], [30, 240]]))
        m.view_toggle.click()
        m.layer_buttons["mask"].click()
        self.assertFalse(m.layer_bar.isHidden())
        self.assertEqual(m.view_toggle.text(), "视图：编辑")
        self.assertEqual(len(scene.hits), 2)
        self.assertEqual(set(m.visible_layers), {"original", "boxes", "mask"})
        m.layer_buttons["boxes"].click()
        self.assertEqual(len(scene.hits), 1)
        self.assertFalse(m.image_viewer.isInteractive())
        insert(73, "B")
        insert(138, "C")
        insert(201, "D")
        self.req("end", dict(summary="四处文本，一处画笔"))
        self.assertEqual(panel.selected_ids, ())
        self.assertFalse(panel.accept_button.isEnabled())
        self.assertFalse(panel.decline.isEnabled())
        self.assertTrue(panel.rest.isEnabled() and panel.all_button.isEnabled())
        with self.assertRaisesRegex(Exception, "连续范围"):
            self.server.human("approve", selected=[])
        with self.assertRaisesRegex(Exception, "连续范围"):
            self.server.human("reject", selected=[panel.pending_cards[1].uid])
        click(0)
        self.decide("approve")
        click(0)
        self.decide("reject")
        self.assertEqual(len(scene.hits), 0)
        self.assertEqual(panel.selected_ids, ())
        self.assertIn("D", m.review_fields[1].toPlainText())
        before = fingerprint(self.server.journal.draft)
        click(1)
        chosen = tuple(card.uid for card in panel.pending_cards[:2])
        self.assertEqual(panel.selected_ids, chosen)
        self.assertTrue(all(SELECTED in card.styleSheet() for card in panel.pending_cards[:2]))
        self.assertNotIn(SELECTED, panel.pending_cards[2].styleSheet())
        self.assertNotIn("D", m.review_fields[1].toPlainText())
        self.assertEqual(len(colored(ACCEPTED)), 1)
        self.assertEqual(len(colored(SELECTED)), 2)
        for key in ("original", "patches", "mask", "boxes", "text"):
            m.layer_buttons[key].click()
            self.assertEqual(m.layer_buttons[key].isChecked(), key in m.visible_layers)
            self.assertFalse(m.edit_tools.isEnabled())
            self.assertEqual(panel.selected_ids, chosen)
        self.assertEqual(set(m.visible_layers), {"patches", "boxes", "text"})
        self.assertEqual(len(scene.hits), 6)
        m.view_toggle.click()
        self.assertEqual(m.view_toggle.text(), "视图：渲染")
        text = [i for i in scene.items() if isinstance(i, QGraphicsTextItem)]
        self.assertEqual(len(text), 3)
        self.assertTrue(all(t.zValue() > colored(SELECTED)[0].zValue() for t in text))
        self.assertTrue(all(i.brush().style() == Qt.NoBrush for i in colored(SELECTED)))
        click(1)
        self.assertFalse(panel.selected_ids)
        self.assertEqual(len(colored(SELECTED)), 0)
        self.assertFalse(panel.accept_button.isEnabled())
        self.assertIn("D", m.review_fields[1].toPlainText())
        self.assertEqual(fingerprint(self.server.journal.draft), before)
        click(1)
        self.decide("reject")
        self.assertEqual(panel.selected_ids, ())
        self.assertNotIn("B", m.review_fields[1].toPlainText())
        self.assertNotIn("C", m.review_fields[1].toPlainText())
        self.assertIn("D", m.review_fields[1].toPlainText())
        self.server.human("page_rest")
        self.assertEqual(m.visible_layers, ("original", "boxes"))
        with self.server.workspace(self.target) as w:
            w.load()
            self.assertEqual([x.text for x in w.page(1)["blk_list"]], ["A", "D"])
            self.assertFalse(w.page(1)["brush_strokes"])
        reviews = archive.ledger(self.target)["reviews"]
        self.assertTrue(any(r.get("operations") == list(chosen) and r["decision"] == "reject" for r in reviews))

    def test_accept_prefix_and_reset_selection_on_page_switch(self):
        path = self.tmp/"next.png"
        Image.new("RGB", (260, 320), "white").save(path)
        self.create(self.img, path)
        self.start()
        self.req("settings", dict(source="English"))
        self.req("settings", dict(pages=[1], target="Japanese"))
        self.req("settings", dict(pages=[1], skip=True))
        self.req("end", dict(summary="按页设置语言"))
        panel = self.main.dsh_panel
        panel.pick(panel.pending_cards[1].uid)
        self.server.human("page", 2)
        self.assertEqual(panel.selected_ids, ())
        self.server.human("page", 1)
        panel.pick(panel.pending_cards[1].uid)
        self.decide("approve")
        self.assertFalse(panel.selected_ids)
        self.assertEqual(len(panel.pending_cards), 1)
        self.decide("reject")
        self.server.human("approve_all")
        with self.server.workspace(self.target) as w:
            w.load()
            self.assertEqual(w.page(1)["source_lang"], "English")
            self.assertEqual(w.page(1)["target_lang"], "Japanese")
            self.assertFalse(w.page(1)["skip"])
