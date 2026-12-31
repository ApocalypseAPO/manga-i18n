import os, sys
import logging
import hashlib
import json
import threading
from PySide6.QtGui import QIcon
from PySide6.QtCore import QSettings, QTranslator, QLocale, \
    Qt, QTimer, QThread, QObject, Signal, Slot, QEvent
from PySide6.QtCore import QLibraryInfo
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication
from app.branding import APP_NAME, MARK
from app.ui.splash_screen import SplashScreen
from modules.utils.runtime import configure_runtime


def _extract_project_file(argv: list[str]) -> str | None:
    for arg in argv[1:]:
        candidate = arg.strip('"')
        if candidate.lower().endswith(".mi18n") and os.path.isfile(candidate):
            return os.path.abspath(candidate)
    return None


def _single_instance_server_name() -> str:
    # A one-file build extracts __file__ to a different folder on every launch.
    entry = sys.executable if getattr(sys, "frozen", False) else __file__
    seed = os.path.abspath(entry).lower().encode("utf-8", errors="ignore")
    digest = hashlib.sha1(seed).hexdigest()[:12]
    return f"MangaI18n-{digest}"


def _encode_ipc_message(payload: dict) -> bytes:
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8", errors="ignore")


def _read_requests(socket, router):
    # A path may include non-ASCII characters split across multiple reads.
    while socket.canReadLine():
        try:
            msg = json.loads(socket.readLine().data())
        except (ValueError, UnicodeError):
            continue
        if not isinstance(msg, dict):
            continue
        socket.write(b"received\n")
        socket.flush()
        if msg.get("type") == "activate":
            router.activate_requested.emit()
        elif msg.get("type") == "open" and isinstance(msg.get("path"), str):
            router.open_project_requested.emit(msg["path"])


def _try_forward_to_existing_instance(server_name: str, project_file: str | None) -> bool:
    socket = QLocalSocket()
    socket.connectToServer(server_name)
    if not socket.waitForConnected(200):
        socket.abort()
        return False

    if project_file:
        socket.write(_encode_ipc_message({"type": "open", "path": project_file}))
    else:
        socket.write(_encode_ipc_message({"type": "activate"}))

    socket.flush()
    if socket.bytesToWrite():
        socket.waitForBytesWritten(500)
    # Keep the Windows pipe open until the GUI has read the request, even
    # when the first instance is still building its widgets.
    if not socket.bytesAvailable():
        socket.waitForReadyRead(5000)
    socket.disconnectFromServer()
    if socket.state() != QLocalSocket.UnconnectedState:
        socket.waitForDisconnected(200)
    return True


class OpenRequestRouter(QObject):
    open_project_requested = Signal(str)
    activate_requested = Signal()


class FileOpenEventFilter(QObject):
    def __init__(self, router: OpenRequestRouter):
        super().__init__()
        self._router = router

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.FileOpen:
            try:
                path = event.file()
            except Exception:
                path = None
            if path:
                self._router.open_project_requested.emit(path)
            return True
        return False


class LoadingWorker(QObject):
    """Worker to load the application in a background thread."""
    finished = Signal()
    failed = Signal()  # Signal when loading fails or is cancelled
    
    def __init__(self):
        super().__init__()
        self.cancelled = False
        
    @Slot()
    def run(self):
        """Do the heavy loading in background thread."""
        try:
            if self.cancelled or QThread.currentThread().isInterruptionRequested():
                self.failed.emit()
                return

            # Pre-import heavy modules while the splash stays interactive.
            # IMPORTANT: don't create any QWidget/QObject instances here.
            try:
                import importlib
                importlib.import_module("controller")
            except Exception as e:
                logging.error(f"Error preloading modules: {e}")
                self.failed.emit()
                return

            if self.cancelled or QThread.currentThread().isInterruptionRequested():
                self.failed.emit()
                return
             
            # Signal completion
            self.finished.emit()
             
        except Exception as e:
            logging.error(f"Error during loading: {e}")
            self.failed.emit()


def main():
    # Must run before model downloaders or archive readers are imported.
    configure_runtime()
    
    # Configure logging
    logging.basicConfig(
        level=logging.INFO,
    )
    
    if sys.platform == "win32":
        # Necessary Workaround to set Taskbar Icon on Windows
        import ctypes
        myappid = u'MangaI18n.Desktop' # arbitrary string
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)

    # Create QApplication directly instead of using the context manager
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)

    router = OpenRequestRouter()
    file_open_event_filter = FileOpenEventFilter(router)
    app.installEventFilter(file_open_event_filter)

    # Single-instance behavior (Windows/Linux). macOS typically routes file opens to the
    # existing instance via QFileOpenEvent, which we also handle above.
    server_name = _single_instance_server_name()
    startup_project_file = _extract_project_file(sys.argv)

    # If another instance is already running, forward open/activate then exit.
    if _try_forward_to_existing_instance(server_name, startup_project_file):
        sys.exit(0)

    # Become the primary instance: start an IPC server for subsequent launches.
    server = QLocalServer(app)
    if not server.listen(server_name):
        # Likely a stale server (crash). Remove and retry.
        QLocalServer.removeServer(server_name)
        server.listen(server_name)
     
    app.setWindowIcon(QIcon(MARK))

    splash = SplashScreen()
    
    # Get language settings
    settings = QSettings("MangaI18n", "MangaI18n")
    selected_language = settings.value('language', get_system_language())
    if not settings.contains('language'):
        settings.setValue('language', selected_language)
    
    # Create worker and thread
    thread = QThread()
    worker = LoadingWorker()
    worker.moveToThread(thread)
    worker.finished.connect(worker.deleteLater)
    worker.failed.connect(worker.deleteLater)
    worker.finished.connect(thread.quit)
    worker.failed.connect(thread.quit)
    # thread.finished.connect(thread.deleteLater) # Removed to avoid RuntimeError on exit check
    
    # Connect signals
    class LoadingCoordinator(QObject):
        def __init__(self):
            super().__init__()
            self._window = None
            self._pending_project_file = startup_project_file

        @Slot(str)
        def request_open_project(self, path: str):
            if not path:
                return
            if not path.lower().endswith(".mi18n"):
                return
            if not os.path.isfile(path):
                return
            norm = os.path.abspath(path)
            if self._window is not None:
                self.request_activate()
                self._window._open_project_from_home(norm)
            else:
                self._pending_project_file = norm

        @Slot()
        def request_activate(self):
            window = self._window or splash
            if window.isMinimized():
                window.setWindowState(window.windowState() & ~Qt.WindowMinimized)
            window.show()
            window.raise_()
            window.activateWindow()

        @Slot()
        def on_cancel(self):
            worker.cancelled = True
            thread.requestInterruption()
            thread.quit()
            splash.close()
            app.quit()

        @Slot()
        def on_finished(self):
            if worker.cancelled:
                return
            try:
                # Apply translation before creating any translated widgets.
                if selected_language != 'English':
                    load_translation(app, selected_language)

                from controller import MangaI18n
                self._window = MangaI18n()

                try:
                    app.aboutToQuit.connect(self._window.shutdown)
                except Exception:
                    pass

                splash.finish(self._window)

                from server import start_server
                self._window.dsh_server = start_server(self._window)
                if self._pending_project_file:
                    self.request_open_project(self._pending_project_file)
                elif not getattr(self._window, "dsh_locked", False):
                    # Offer recovery only on plain startup (no explicit project open request).
                    self._window.project_ctrl.prompt_restore_recovery_if_available()
            except Exception as e:
                logging.error(f"Error during UI initialization: {e}")
                splash.close()
                app.quit()

        @Slot()
        def on_failed(self):
            splash.close()
            app.quit()

    coordinator = LoadingCoordinator()
    router.open_project_requested.connect(coordinator.request_open_project)
    router.activate_requested.connect(coordinator.request_activate)

    def _on_ipc_new_connection():
        while server.hasPendingConnections():
            sock = server.nextPendingConnection()

            sock.readyRead.connect(lambda s=sock: _read_requests(s, router))
            sock.disconnected.connect(sock.deleteLater)
            _read_requests(sock, router)

    server.newConnection.connect(_on_ipc_new_connection)
    splash.cancelled.connect(coordinator.on_cancel)
    worker.finished.connect(coordinator.on_finished, Qt.ConnectionType.QueuedConnection)
    worker.failed.connect(coordinator.on_failed, Qt.ConnectionType.QueuedConnection)
    thread.started.connect(worker.run)
    
    # Show splash and start loading thread
    splash.show()
    # Defer starting work until the event loop is running so the splash remains clickable.
    QTimer.singleShot(0, thread.start)
    
    # Start the event loop
    exec_return = app.exec()

    # Clean up loading thread explicitly to avoid "QThread: Destroyed while thread is still running"
    if thread.isRunning():
        thread.quit()
        if not thread.wait(5000):
            # No editor or project exists during cancelled imports. Never destroy a running QThread.
            print("Startup worker did not stop after cancellation", file=sys.stderr, flush=True)
            os._exit(int(exec_return))

    # Best-effort IPC cleanup (avoids stale local server entries after crashes).
    try:
        server.close()
        QLocalServer.removeServer(server_name)
    except Exception:
        pass

    # Prefer a graceful shutdown (lets Qt clean up thread-local storage).
    # Some 3rd-party libs can leave non-daemon Python threads running, which can
    # keep the process alive after sys.exit(). Use a watchdog as a last resort.
    def _hard_exit():
        try:
            os._exit(int(exec_return))
        except Exception:
            os._exit(0)

    watchdog = threading.Timer(5.0, _hard_exit)
    watchdog.daemon = True
    watchdog.start()

    raise SystemExit(exec_return)


def get_system_language():
    locale = QLocale.system().name()  # Returns something like "en_US" or "zh_CN"
    
    if locale.startswith('zh_'):
        return '简体中文'

    lang_code = locale.split('_')[0]
    
    lang_map = {
        'ko': '한국어',
        'fr': 'Français',
        'ru': 'русский',
        'ja': '日本語',
        'de': 'Deutsch',
        'es': 'Español',
        'it': 'Italiano',
        'tr': 'Türkçe',
    }
    
    return lang_map.get(lang_code, 'English')  # Default to English if not found

def load_translation(app, language: str):
    translator = QTranslator(app)
    lang_code = {
        '한국어': 'ko',
        'Français': 'fr',
        '简体中文': 'zh-CN',
        'русский': 'ru',
        '日本語': 'ja',
        'Deutsch': 'de',
        'Español': 'es',
        'Italiano': 'it',
        'Türkçe': 'tr',
    }.get(language)

    if not lang_code:
        return

    # Load the translation file
    current_file_dir = os.path.dirname(os.path.abspath(__file__))
    tr_dir = os.path.join(current_file_dir, 'resources', 'translations', 'compiled')
    if translator.load(f"mi18n_{lang_code}", tr_dir):
        app.installTranslator(translator)
    else:
        print(f"Failed to load translation for {language}")

    # Load standard Qt translations
    qt_translator = QTranslator(app)
    # qtbase uses underscores (e.g. qtbase_zh_CN.qm, qtbase_fr.qm)
    qt_lang_code = lang_code.replace('-', '_')
    qt_tr_path = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    
    # Try loading from the local directory first (if bundled)
    if not qt_translator.load(f"qtbase_{qt_lang_code}", current_file_dir):
        # Try loading from the standard Qt installation path
        if not qt_translator.load(f"qtbase_{qt_lang_code}", qt_tr_path):
            print(f"Failed to load Qt translation for {language}")
        else:
            app.installTranslator(qt_translator)
    else:
        app.installTranslator(qt_translator)

if __name__ == "__main__":
    main()
