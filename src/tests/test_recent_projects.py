"""Recent projects follow successful opens, independently of file timestamps."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QWidget

from app.controllers.projects import ProjectController
from app.ui.startup_home import StartupHomeScreen


class RecentProjectTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch(
            "app.controllers.projects.QSettings",
            side_effect=lambda *_: QSettings(str(self.root / "recent.ini"), QSettings.IniFormat),
        ))
        self.main = QWidget()
        self.main.startup_home = StartupHomeScreen(self.main)
        self.ctrl = ProjectController(self.main)
        self.addCleanup(self.main.close)

    def test_reopen_old_project_then_evict_least_recently_opened(self):
        paths = [self.root / f"{i}.mi18n" for i in range(self.ctrl.MAX_RECENT + 1)]
        for i, path in enumerate(paths):
            path.touch()
            os.utime(path, (1600000000 + i,) * 2)
        for path in paths[:-1]:
            self.ctrl.add_recent_project(str(path))
        self.ctrl.toggle_pin_project(str(paths[0]), True)
        self.ctrl.add_recent_project(str(paths[0]))
        self.ctrl.add_recent_project(str(paths[-1]))
        paths[2].touch()

        # Read through a fresh controller, as on the next application launch.
        ctrl = ProjectController(self.main)
        ctrl._refresh_home_screen()
        rows = self.main.startup_home._all_entries
        expected = [paths[-1], paths[0], *reversed(paths[2:-1])]
        self.assertEqual([Path(row["path"]) for row in rows], expected)
        self.assertTrue(rows[1]["pinned"])
        self.assertEqual(rows[-1]["mtime"], paths[2].stat().st_mtime)

    def test_failed_load_does_not_promote_project(self):
        path = self.root / "broken.mi18n"
        path.touch()
        self.main.project_file = None
        self.main.image_ctrl = Mock()
        self.main.default_error_handler = Mock()
        self.main.run_threaded = Mock()
        success = Mock()
        with patch("app.controllers.projects.archive.native", return_value=True):
            self.ctrl.thread_load_project(str(path), clear_recovery=False, on_success=success)
        _, _, error, finished, _ = self.main.run_threaded.call_args.args
        error((ValueError, ValueError("corrupt data"), ""))
        if finished:
            finished()
        success.assert_not_called()
        self.assertEqual(self.ctrl.get_recent_projects(), [])

    def test_save_completion_does_not_promote_an_older_open(self):
        path = self.root / "a.mi18n"
        other = self.root / "b.mi18n"
        path.touch()
        other.touch()
        self.ctrl.add_recent_project(str(path))
        self.main.project_file = str(path)
        self.main._dirty_revision = 0
        self.main.loading = Mock()
        self.main.disable_hbutton_group = Mock()
        self.main.on_manual_finished = Mock()
        self.main.set_project_clean = Mock()
        self.main.run_threaded = Mock()
        with patch("app.controllers.projects.freeze_project", return_value=object()):
            self.ctrl.run_save_proj(str(path))
        self.ctrl.add_recent_project(str(other))
        with patch.object(self.ctrl, "clear_recovery_checkpoint"):
            self.main.run_threaded.call_args.args[3]()
        self.assertEqual([Path(e["path"]) for e in self.ctrl.get_recent_projects()], [other, path])
