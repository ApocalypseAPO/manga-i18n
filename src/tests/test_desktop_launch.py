"""Desktop entry point, project forwarding and branding resources."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTranslator
from PySide6.QtWidgets import QApplication

from app.branding import APP_NAME, ICONS
from app.ui.splash_screen import SplashScreen
from manga_i18n import OpenRequestRouter, _encode_ipc_message, _extract_project_file, _read_requests
from register_mi18n import open_command


class DesktopLaunchTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_quoted_unicode_path_is_absolute_before_forwarding(self):
        with TemporaryDirectory(dir=".") as folder:
            project = Path(folder, "第 1 卷.MI18N")
            project.touch()
            relative = os.path.relpath(project)
            self.assertEqual(_extract_project_file(["app", f'"{relative}"']), str(project.resolve()))
            self.assertIsNone(_extract_project_file(["app", "missing.mi18n"]))
            project.unlink()
            project.mkdir()
            self.assertIsNone(_extract_project_file(["app", relative]))

    def test_windows_command_quotes_each_path(self):
        command = open_command(r"C:\My Env\pythonw.exe", r"D:\项目 A\manga_i18n.py")
        self.assertEqual(command, r'"C:\My Env\pythonw.exe" -B "D:\项目 A\manga_i18n.py" "%1"')

    def test_forwarding_waits_for_complete_path(self):
        from PySide6.QtCore import QByteArray
        from unittest.mock import Mock

        path = "D:/作品/第一 卷.mi18n"
        frame = _encode_ipc_message({"type": "open", "path": path})
        router = OpenRequestRouter()
        received = []
        router.open_project_requested.connect(received.append)
        socket = Mock()
        socket.canReadLine.side_effect = [False, True, False]
        socket.readLine.return_value = QByteArray(frame)
        _read_requests(socket, router)
        socket.readLine.assert_not_called()
        socket.write.assert_not_called()
        _read_requests(socket, router)
        self.assertEqual(received, [path])
        socket.write.assert_called_once_with(b"received\n")

    def test_cover_and_translations(self):
        splash = SplashScreen()
        self.assertEqual(splash.windowTitle(), APP_NAME)
        self.assertTrue(splash.cover.isValid() and splash.mark.isValid())
        splash.close()
        catalogs = ICONS.parent / "translations/compiled"
        translator = QTranslator()
        for source in catalogs.parent.glob("mi18n_*.ts"):
            self.assertTrue(translator.load(str(catalogs / (source.stem + ".qm"))))
        self.assertTrue(translator.load(str(catalogs / "mi18n_zh-CN.qm")))
        self.assertEqual(translator.translate("MangaI18nUI", "Auto"), "自动")
        self.assertEqual(translator.translate("MangaI18n", "Save"), "保存")
