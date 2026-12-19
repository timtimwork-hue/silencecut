"""外部ファイルのドロップ・貼り付け時に格納先だけを案内する。"""

import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication, QLineEdit, QMessageBox

from . import media
from .timeline import MIME


def installed_root():
    """セットアップ版だけが App と並ぶ素材フォルダを初期値にする。"""
    app = Path(sys.executable).resolve().parent
    embedded = app.name == "Runtime" and app.parent == media.ROOT
    if embedded:
        app = app.parent
    if (
        (embedded or getattr(sys, "frozen", False))
        and app.name == "App"
        and (app / "Runtime" / "SilenceCut.manual").is_file()
    ):
        return app.parent / "素材"
    return None


def local_files(data):
    # Explorer からのファイルに限定。内部のドラッグ、文字列や Web URL は通す。
    return (
        data is not None
        and not data.hasFormat(MIME)
        and data.hasUrls()
        and any(url.isLocalFile() for url in data.urls())
    )


class MaterialNotice(QObject):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        editor.setAcceptDrops(True)
        editor.installEventFilter(self)
        # 検索欄等がファイルを文字列として挿入する前にも判定する。
        for field in editor.findChildren(QLineEdit):
            field.installEventFilter(self)
        self.dialog = QMessageBox(editor)
        self.dialog.setOption(QMessageBox.Option.DontUseNativeDialog, True)
        self.dialog.setWindowTitle("素材の格納先")
        self.dialog.setIcon(QMessageBox.Icon.Warning)
        self.dialog.setStandardButtons(QMessageBox.StandardButton.Ok)
        self.dialog.setTextFormat(Qt.TextFormat.PlainText)
        self.dialog.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind == QEvent.Type.KeyPress and event.matches(QKeySequence.StandardKey.Paste):
            if not local_files(QApplication.clipboard().mimeData()):
                return False
            event.accept()
            if not event.isAutoRepeat():
                self.show_notice()
            return True
        if kind in (QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.Drop):
            if not local_files(event.mimeData()):
                return False
            if kind == QEvent.Type.Drop:
                # Explorer に成功を通知しない。ドラッグ終了後に警告を一度だけ開く。
                event.setDropAction(Qt.DropAction.IgnoreAction)
                event.ignore()
                QTimer.singleShot(0, self, self.show_notice)
            else:
                event.setDropAction(Qt.DropAction.CopyAction)
                event.accept()
            return True
        return False

    def show_notice(self):
        box = self.dialog
        if box.isVisible():
            return
        root = self.editor.root
        demo = root == media.ROOT / "体験用" / "素材" and self.editor.default_root is not None
        if demo:
            root = self.editor.default_root
        if root is None:
            box.setText("素材フォルダが未指定です。")
            box.setInformativeText("画面左上の「素材フォルダ」（Ctrl+I）で格納先を選んでください。")
        else:
            box.setText("素材ファイルは以下のフォルダに格納してください。")
            hint = (
                "新規作成（Ctrl+N）後に「更新」（F5）を押してください。"
                if demo
                else "格納後は「更新」（F5）を押してください。"
            )
            box.setInformativeText(f"{root.absolute()}\n\n{hint}")
        box.open()
