"""字幕内のサイズ・色を Qt の文字書式として保持し、編集や取り消しに追従させる。"""

from bisect import bisect_left

from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor, QTextFormat
from PySide6.QtWidgets import QPlainTextEdit

from .captions import utf16_offsets

SIZE = QTextFormat.Property.UserProperty
COLOR = SIZE.value + 1


def editor_size(px):
    # 入力欄は読みやすい大きさに収める。実際の倍率は映像上で確認できる。
    return min(38, max(12, round(px / 4)))


def char_format(px, color):
    fmt = QTextCharFormat()
    if px is not None:
        fmt.setProperty(SIZE, int(px))
        fmt.setProperty(QTextFormat.Property.FontPixelSize, editor_size(px))
        fmt.setForeground(QColor("#9bd4ff"))
    if color:
        fmt.setProperty(COLOR, color)
        ink = QColor(color)
        fmt.setForeground(ink)
        if ink.lightness() < 95:
            fmt.setBackground(QColor("#e5e7ec"))
    return fmt


class CaptionText(QPlainTextEdit):
    def __init__(self, v):
        super().__init__()
        self.setPlaceholderText("字幕を入力　／　文字を選ぶとサイズや色を変更できます")
        self.setFixedHeight(100)
        self.base_size = None
        self.set_base(v["size"])
        self.setUndoRedoEnabled(False)
        self.setPlainText(v["text"])
        offsets = utf16_offsets(v["text"])
        cursor = QTextCursor(self.document())
        for key in ("size", "color"):
            for r in v.get(key + "_ranges", []):
                cursor.setPosition(offsets[r["start"]])
                cursor.setPosition(offsets[r["end"]], QTextCursor.MoveMode.KeepAnchor)
                cursor.mergeCharFormat(char_format(r.get("size"), r.get("color")))
        self.setUndoRedoEnabled(True)

    def set_base(self, px):
        size = editor_size(px)
        if size == self.base_size:
            return
        self.base_size = size
        self.setStyleSheet(
            "QPlainTextEdit {background:#161719; border:1px solid #484b4f; padding:6px; border-radius:4px;"
            f"font-size:{size}px;"
            "selection-background-color:#2c638d; selection-color:white;}"
            "QPlainTextEdit:focus {border:1px solid #509be3;}"
        )

    def fragments(self):
        block = self.document().firstBlock()
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                fragment = it.fragment()
                if fragment.isValid():
                    start = fragment.position()
                    fmt = fragment.charFormat()
                    yield start, start + fragment.length(), fmt.property(SIZE), fmt.property(COLOR)
                it += 1
            block = block.next()

    def ranges(self, key):
        """プロジェクト内の位置は Python の文字単位。改行は1文字として扱う。"""
        offsets = utf16_offsets(self.toPlainText())
        result = []
        for start, stop, size, color in self.fragments():
            value = size if key == "size" else color
            if value is None:
                continue
            left = bisect_left(offsets, start)
            right = bisect_left(offsets, stop)
            if result and result[-1]["end"] == left and result[-1][key] == value:
                result[-1]["end"] = right
            elif right > left:
                result.append({"start": left, "end": right, key: value})
        return result

    def sizes(self):
        return self.ranges("size")

    def selection_values(self, key, base):
        cursor = self.textCursor()
        if not cursor.hasSelection():
            return set()
        lo, hi = cursor.selectionStart(), cursor.selectionEnd()
        return {
            (size if key == "size" else color) or base
            for start, stop, size, color in self.fragments() if start < hi and stop > lo
        }

    def selection_sizes(self, base):
        return self.selection_values("size", base)

    def style_selection(self, key, value):
        cursor = self.textCursor()
        if not cursor.hasSelection():
            cursor.select(QTextCursor.SelectionType.Document)
        lo, hi = cursor.selectionStart(), cursor.selectionEnd()
        cursor.beginEditBlock()
        try:
            for start, stop, size, color in list(self.fragments()):
                if start >= hi or stop <= lo:
                    continue
                cursor.setPosition(max(lo, start))
                cursor.setPosition(min(hi, stop), QTextCursor.MoveMode.KeepAnchor)
                cursor.setCharFormat(char_format(
                    value if key == "size" else size, value if key == "color" else color
                ))
        finally:
            cursor.endEditBlock()

    def resize_selection(self, px):
        if self.textCursor().hasSelection():
            self.style_selection("size", px)

    def reset_sizes(self):
        self.style_selection("size", None)
