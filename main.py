"""PitchDeck · 音准台桌面程序启动入口。"""

from __future__ import annotations

import ctypes
from pathlib import Path
import sys
import traceback

from PySide6.QtWidgets import QApplication

from iems.ui.main_window import MainWindow
from iems.ui.theme import APP_STYLESHEET


def _app_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _show_fatal_error(exc_text: str) -> None:
    """在 pythonw 或独立 exe 无控制台模式下，将致命异常写入日志并弹窗告知用户。"""
    log_path = _app_base_dir() / "iems_error.log"
    try:
        log_path.write_text(exc_text, encoding="utf-8")
    except Exception:
        pass
    try:
        ctypes.windll.user32.MessageBoxW(
            None,
            f"PitchDeck 启动或运行遇到异常，详细信息已写入：\n{log_path}\n\n{exc_text[-800:]}",
            "PitchDeck 启动错误",
            0x10,  # MB_ICONERROR
        )
    except Exception:
        sys.stderr.write(exc_text)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("PitchDeck")
    app.setStyleSheet(APP_STYLESHEET)

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        _show_fatal_error(traceback.format_exc())
        raise SystemExit(1)
