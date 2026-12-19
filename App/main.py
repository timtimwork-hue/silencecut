import os
import sys
from pathlib import Path

os.environ.setdefault("QT_MEDIA_BACKEND", "ffmpeg")
os.environ.setdefault("QT_LOGGING_RULES", "qt.multimedia.ffmpeg.*=false")
from PySide6.QtCore import QLibraryInfo, QTimer, QTranslator
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from silencecut import external
from silencecut.editor import Editor
from silencecut.media import ROOT
from silencecut.widgets import STYLE


def main():
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SilenceCut.Manual.Desktop")
    app = QApplication(sys.argv)
    app.setApplicationName("SilenceCut")
    app.setStyle("Fusion")
    app.setFont(QFont("Yu Gothic UI", 10))
    app.setStyleSheet(STYLE)
    translator = QTranslator()
    translator.load("qtbase_ja", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
    app.installTranslator(translator)
    if (ROOT / "icon.ico").is_file():
        app.setWindowIcon(QIcon(str(ROOT / "icon.ico")))
    warning = external.restore()
    if not external._active:
        try:
            if not external.configure(warning=warning):
                return 0
            if problem := external.restore():
                raise RuntimeError(problem)
        except Exception as exc:
            QMessageBox.warning(None, "FFmpeg の設定", str(exc))
            return 1
    window = Editor()
    window.show()
    if "--subtitles" in sys.argv:
        QTimer.singleShot(160, lambda: window.demo_project(True))
    elif "--demo" in sys.argv:
        QTimer.singleShot(160, window.demo_project)
    elif len(sys.argv) > 1 and Path(sys.argv[1]).name == "project.json":
        QTimer.singleShot(160, lambda: window.open_project(Path(sys.argv[1]).resolve().parent))
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
