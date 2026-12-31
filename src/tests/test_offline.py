"""Offline settings, routing and model integrity regression tests."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from app.catalog import TARGET_LANGUAGES
from app.ui.messages import Messages
from app.ui.settings.settings_page import SettingsPage
from modules.ocr.factory import OCRFactory
from modules.translation.factory import TranslationFactory
from modules.translation.llm.custom import local_base_url
from modules.translation.processor import Translator
from modules.utils.download import ModelDownloader, ModelID, ModelSpec
from modules.utils.pipeline_config import validate_ocr, validate_settings, validate_translator
from modules.utils.translator_utils import set_texts_from_json


class OfflineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.store = QSettings(str(Path(directory) / "settings.ini"), QSettings.IniFormat)
        self.enterContext(patch("app.ui.settings.settings_page.QSettings", return_value=self.store))
        self.connect = self.enterContext(patch("socket.socket.connect", side_effect=AssertionError))
        self.page = SettingsPage()
        self.addCleanup(self.page.close)
        self.page.load_settings()
        self.main = SimpleNamespace(
            settings_page=self.page, lang_mapping={},
            render_settings=lambda: SimpleNamespace(font_family="Test"),
        )

    def tearDown(self):
        self.connect.assert_not_called()

    def test_local_defaults_and_persistence(self):
        ui = self.page.ui
        self.assertEqual(len(ui.nav_cards), ui.stacked_widget.count())
        for index, card in enumerate(ui.nav_cards):
            ui.on_nav_clicked(index, card)
            self.assertEqual(ui.stacked_widget.currentIndex(), index)
        self.assertEqual(self.page.get_tool_selection("ocr"), "Default")
        self.assertTrue(validate_ocr(self.main))
        self.assertEqual(self.page.get_tool_selection("translator"), "Custom")
        with patch.object(Messages, "show_custom_not_configured_error"):
            self.assertFalse(validate_translator(self.main, "English"))
        ui.llms_page.model.setText("translator-A")
        ui.llms_page.api_url.setText("http://localhost:8080/v1")
        ui.ocr_combo.setCurrentIndex(ui.ocr_combo.findData("Pororo"))
        self.page.save_settings()
        ui.llms_page.model.clear()
        self.page.load_settings()
        self.assertEqual(self.page.get_tool_selection("ocr"), "Pororo")
        self.assertEqual(self.page.get_llm_settings()["model"], "translator-A")
        self.assertTrue(validate_settings(self.main, "English"))
        self.assertNotIn("credentials", self.page.get_all_settings())

    def test_retired_engines_cannot_be_selected(self):
        for tool in ("ocr", "translator"):
            self.store.setValue("tools/" + tool, "retired")
        self.page.load_settings()
        self.assertEqual(self.page.get_tool_selection("ocr"), "Default")
        self.assertEqual(self.page.get_tool_selection("translator"), "Custom")
        with self.assertRaises(ValueError):
            OCRFactory.create_engine(self.page, "Japanese", "retired")
        with self.assertRaises(ValueError):
            TranslationFactory.create_engine(self.page, "Japanese", "English", "retired")

    def test_target_language_metadata(self):
        languages = {item["value"]: item for item in TARGET_LANGUAGES}
        self.assertEqual(len(languages), 27)
        self.assertEqual(languages["Arabic"]["rendering"]["direction"], "rtl")
        self.assertTrue(languages["Japanese"]["rendering"]["vertical"])
        self.assertEqual(languages["Simplified Chinese"]["code"], "zh-CN")

    def test_only_local_endpoints(self):
        self.assertEqual(local_base_url("http://localhost:9000/v1/"), "http://127.0.0.1:9000/v1")
        self.assertEqual(local_base_url("http://[::1]:9000/v1"), "http://[::1]:9000/v1")
        for url in ("", "file:///test", "https://example.com", "http://localhost:99999",
                    "http://127.0.0.1.example.org", "http://user@localhost", "http://localhost?x=y"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                local_base_url(url)

    def test_translation_request_image_option_and_cache(self):
        self.page.ui.llms_page.model.setText("translator-A")
        first = Translator(self.main, "Japanese", "English")
        block = SimpleNamespace(text="こんにちは", translation="")
        image = np.zeros((8, 8, 3), dtype=np.uint8)
        with patch("requests.Session") as session:
            client = session.return_value.__enter__.return_value
            response = client.post.return_value
            response.status_code = 200
            response.json.return_value = {"choices": [{"message": {
                "content": json.dumps({"block_0": "Hello"})
            }}]}
            first.translate([block], image, "context")
            self.assertEqual(block.translation, "Hello")
            self.assertFalse(client.trust_env)
            url, = client.post.call_args.args
            self.assertEqual(url, "http://127.0.0.1:1234/v1/chat/completions")
            args = client.post.call_args.kwargs
            self.assertFalse(args["allow_redirects"])
            self.assertIsInstance(args["json"]["messages"][1]["content"], str)
            self.page.ui.image_checkbox.setChecked(True)
            second = Translator(self.main, "Japanese", "English")
            self.assertNotEqual(first.cache_key, second.cache_key)
            second.translate([block], image)
            content = client.post.call_args.kwargs["json"]["messages"][1]["content"]
            self.assertEqual(content[1]["type"], "image_url")
            self.page.ui.llms_page.model.setText("translator-B")
            self.assertNotEqual(second.cache_key, Translator(self.main, "Japanese", "English").cache_key)
            response.status_code = 307
            with self.assertRaises(RuntimeError):
                first.translate([block], image)

    def test_incomplete_reply_does_not_change_existing_text(self):
        blocks = [SimpleNamespace(translation="old") for _ in range(2)]
        with self.assertRaises(ValueError):
            set_texts_from_json(blocks, '{"block_0":"new"}')
        self.assertEqual([b.translation for b in blocks], ["old", "old"])

    def test_missing_or_invalid_weights_do_not_download(self):
        with tempfile.TemporaryDirectory() as folder, patch("modules.utils.download._download_spec") as install:
            spec = ModelSpec(ModelID.AOT_ONNX, "", ["a.onnx"], ["0" * 64], folder)
            with self.assertRaises(FileNotFoundError):
                ModelDownloader.get(spec)
            Path(folder, "a.onnx").write_bytes(b"invalid")
            with self.assertRaises(FileNotFoundError):
                ModelDownloader.get(spec)
            install.assert_not_called()


class LoopbackTests(unittest.TestCase):
    def test_chat_completions_over_real_local_http(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                received.append((self.path, data["model"], self.headers.get("Authorization")))
                content = json.dumps({"block_0": "Hello"})
                body = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            options = {"model": "local", "api_url": f"http://localhost:{server.server_port}/v1"}
            settings = SimpleNamespace(get_llm_settings=lambda: options)
            engine = TranslationFactory.create_engine(settings, "Japanese", "English", "Custom")
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                block = SimpleNamespace(text="こんにちは", translation="")
                engine.translate([block], None, "")
            finally:
                server.shutdown()
                worker.join()
            self.assertEqual(block.translation, "Hello")
            self.assertEqual(received, [("/v1/chat/completions", "local", None)])
