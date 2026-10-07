"""One ShutStart per logon session; a second launch surfaces the first window.

Detection uses a session-local named mutex (race-free even when two copies
start in the same instant). Activation goes over a QLocalServer pipe: the new
instance grants foreground rights (AllowSetForegroundWindow) and pings the old
one, which raises its window. The pipe is opened with WorldAccessOption so a
non-elevated launch can still reach an elevated (admin-mode) instance.
"""
from __future__ import annotations

import logging
import os

from PyQt5.QtCore import QObject, pyqtSignal
from PyQt5.QtNetwork import QLocalServer, QLocalSocket

from . import winutil

log = logging.getLogger(__name__)


def _key() -> str:
    user = os.environ.get("USERNAME", "user")
    return f"ShutStart-{user}-{winutil.session_id()}"


class SingleInstance(QObject):
    activation_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._name = _key()
        self._mutex = winutil.NamedMutex(f"Local\\{self._name}")
        self._server: QLocalServer | None = None

    @property
    def is_primary(self) -> bool:
        return not self._mutex.already_existed

    def notify_primary(self, attempts: int = 10) -> bool:
        """Ask the running instance to come to the front. True if it answered."""
        winutil.allow_any_foreground()
        for _ in range(max(1, attempts)):
            sock = QLocalSocket()
            sock.connectToServer(self._name)
            # The primary may still be starting up — retry for ~1.5 s.
            if sock.waitForConnected(150):
                sock.write(b"activate")
                sock.flush()
                sock.waitForBytesWritten(300)
                sock.disconnectFromServer()
                return True
        log.info("Primary instance did not answer the activation ping")
        return False

    def listen(self) -> None:
        server = QLocalServer(self)
        server.setSocketOptions(QLocalServer.WorldAccessOption)
        if not server.listen(self._name):
            log.warning("Single-instance listen failed: %s", server.errorString())
            return
        server.newConnection.connect(self._on_connection)
        self._server = server

    def _on_connection(self) -> None:
        if self._server is None:
            return
        while self._server.hasPendingConnections():
            conn = self._server.nextPendingConnection()
            conn.disconnected.connect(conn.deleteLater)
        log.info("Second instance launched; bringing window to front")
        self.activation_requested.emit()

    def close(self) -> None:
        if self._server is not None:
            self._server.close()
            self._server = None
        self._mutex.close()
