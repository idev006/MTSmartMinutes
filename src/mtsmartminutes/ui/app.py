"""Start the desktop program."""

from __future__ import annotations

import logging
import sys

from PySide6.QtCore import QLocale
from PySide6.QtWidgets import QApplication, QMessageBox

from mtsmartminutes.core.config import ConfigError, load_config
from mtsmartminutes.core.contracts import EngineError
from mtsmartminutes.core.jobs import CoreEngine
from mtsmartminutes.core.worker import safe_trace

from .messages import error_text
from .window import MainWindow


def _log_crash(_kind, error, _trace) -> None:
    logging.getLogger("mtsmartminutes").error("window: %s", safe_trace(error))


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("MTSmartMinutes")
    app.setStyle("Fusion")
    QLocale.setDefault(QLocale(QLocale.Language.English))  # numbers always use the digits 0-9
    sys.excepthook = _log_crash
    try:
        config = load_config()
        window = MainWindow(lambda on_event: CoreEngine(config, on_event))
    except ConfigError as error:
        QMessageBox.critical(None, "MTSmartMinutes", f"ค่าใน config ไม่ถูกต้อง: {error}")
        return 1
    except EngineError as error:
        QMessageBox.critical(None, "MTSmartMinutes", error_text(error.code))
        return 1
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
