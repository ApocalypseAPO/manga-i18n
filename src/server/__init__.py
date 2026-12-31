"""In-process loopback service. Only the application entry point binds the socket."""
import socket
from pathlib import Path
from threading import Thread

import uvicorn
from PySide6.QtWidgets import QApplication, QMessageBox

from modules.utils.paths import get_user_data_dir
from .api import build_api
from .desktop import Desktop
from .service import Service


def start_server(main, root=None, *, port=18181):
    ui = Desktop(main)
    ui.service = service = Service(root or Path(get_user_data_dir())/"server", ui)
    if service.batch:
        ui.lock(recovery=True)
        ui.run("page")

    address = ("127.0.0.1", port)
    sock = socket.socket()
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind(address)
        sock.listen()
        service.address = sock.getsockname()
    except OSError as e:
        sock.close()
        QMessageBox.warning(main, "DSH", f"服务未启动，无法监听 127.0.0.1:{port}\n{e}")
        return service

    cfg = uvicorn.Config(build_api(service), host=address[0], port=address[1],
                         log_config=None, access_log=False, proxy_headers=False,
                         ws="none", lifespan="off", timeout_graceful_shutdown=2)
    server = uvicorn.Server(cfg)
    thread = Thread(target=server.run, kwargs={"sockets": [sock]}, name="DSH HTTP", daemon=True)
    service.thread = thread
    thread.start()

    def stop():
        if ui.stopped.is_set():
            return
        service.closing = True
        service.cancel.set()
        ui.stopped.set()
        server.should_exit = True
        thread.join(timeout=3)
        if thread.is_alive():
            server.force_exit = True
            thread.join(timeout=0.5)
        sock.close()

    service.stop = stop
    QApplication.instance().aboutToQuit.connect(stop)
    return service
