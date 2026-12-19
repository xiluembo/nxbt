from __future__ import annotations

import sys
import traceback


def start_qt_app():
    from pathlib import Path

    from PyQt6.QtCore import QStandardPaths
    from PyQt6.QtWidgets import QApplication, QMessageBox

    from .. import diagnostics
    from ..backend_manager import resolve_backend_name
    from .controller_manager import ControllerManager
    from .input_backends.manager import InputBackendManager
    from .widgets.main_window import MainWindow

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("NXBT Desktop")

    stop_diagnostics = lambda: None
    try:
        path = Path(QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.AppLocalDataLocation
        ))
        path.mkdir(parents=True, exist_ok=True)
        stop_diagnostics = diagnostics.start(
            path / "nxbt-qt-diagnostics.log", resolve_backend_name()
        )
    except (OSError, ValueError):
        pass

    diagnostics.heartbeat()
    try:
        with diagnostics.phase("qt.startup", gui=True):
            controller_manager = ControllerManager()
        input_manager = InputBackendManager()
        window = MainWindow(
            controller_manager=controller_manager,
            input_manager=input_manager,
        )
    except Exception as exc:
        QMessageBox.critical(
            None,
            "NXBT Desktop Startup Failed",
            f"{exc}\n\n{traceback.format_exc()}",
        )
        stop_diagnostics()
        raise

    window.show()
    try:
        return app.exec()
    finally:
        stop_diagnostics()
