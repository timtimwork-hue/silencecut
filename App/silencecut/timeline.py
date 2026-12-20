"""タイムライン。ヘッダと目盛りを固定して、フレーム単位で操作する。"""

import math
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QPolygon
from PySide6.QtWidgets import QAbstractScrollArea, QToolTip

from . import clip_masks, captions, masks
from . import keyframes as kf
from .model import end, group, length, rate, timecode

BLUE = "#56acff"
MIME = "application/x-silencecut-asset"
LEFT, RULER = 143, 31
CENTER = Qt.AlignmentFlag.AlignCenter


def wave(painter, rect, data, begin, span, color, boost=1.0):
    if not data or not span or rect.width() < 2:
        return
    painter.save()
    painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)
    painter.setPen(QColor(color))
    mid = rect.center().y()
    x0 = max(0, -rect.left())
    x1 = min(rect.width(), painter.viewport().width() - rect.left())
    step = span / rect.width()
    for x in range(x0, x1):
        idx = max(0, int(begin + x * step))
        if idx >= len(data):
            break
        last = max(idx + 1, int(begin + (x + 1) * step))
        amp = min(1, max(data[idx:last], default=0) * boost)
        dy = int(amp * (rect.height() / 2 - 1))
        painter.drawLine(rect.x() + x, mid - dy, rect.x() + x, mid + dy)
    painter.restore()


def lock_icon(p, x, y, locked):
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor("#ffca82" if locked else "#9ca2a9"), 1.4))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(x - 5, y - 1, 10, 7, 1, 1)
    p.drawArc(x - (3 if locked else 0), y - 7, 7, 10, 0, 180 * 16)
    p.restore()


def eye_icon(p, x, y, off):
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor("#ffb966" if off else "#b6bac2"), 1.3))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(x - 7, y - 4, 14, 8)
    p.drawEllipse(x - 2, y - 2, 4, 4)
    if off:
        p.drawLine(x - 7, y + 6, x + 7, y - 6)
    p.restore()


class Timeline(QAbstractScrollArea):
    seek = Signal(int)
    keyEdit = Signal(str, int, object, object)
    picked = Signal(list)
    adjust = Signal(str, int)
    caption = Signal(str, int)
    maskPicked = Signal(str, str)
    maskOpen = Signal(str, str, int)
    maskOperation = Signal(str, str, str, int)
    rangeChanged = Signal()
    operation = Signal(str, str, int, str)
    switch = Signal(str, str)
    dropped = Signal(str, str, int)
    zoomed = Signal(int)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.setMinimumHeight(180)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.s = None
        self.ppf, self.row = 3.0, 30
        self.head, self.selected = 0, []
        self.mask_key = None
        self.overlays = []
        self.drag, self.ghost, self.drop = None, None, None
        self.background = self.background_key = None
        self.razor = False
        self.ranging = False
        self.key_mode = False
        self.key_drag = None
        self.span = None
        self.viewport().setToolTip("Alt＋クリックでキー追加　◆をドラッグで調整　右クリックで削除　Shift＋ドラッグで範囲選択")

    def bind(self, s, assets, waves, selected, head):
        self.clear_range()
        self.key_drag = None
        self.s, self.assets, self.waves = s, assets, waves
        self.selected, self.head = selected, head
        self.names = sorted(
            s["tracks"],
            key=lambda t: (-1, int(t[1:])) if t.startswith("T") else (0, -int(t[1:])) if t[0] == "V" else (1, int(t[1:])),
        )
        self.overlays = [clip_masks.layer(c, part) for c in s["clips"] for part in clip_masks.parts(c)]
        self.layout_view()

    def layout_view(self):
        self.background_key = None
        if not self.s:
            return
        w, h = self.viewport().width() - LEFT, self.viewport().height() - RULER
        self.row = max(25, min(52, h // len(self.names)))
        for bar, avail, size in [
            (self.horizontalScrollBar(), w, int(length(self.s) * self.ppf + w * 0.4)),
            (self.verticalScrollBar(), h, self.row * len(self.names)),
        ]:
            bar.setPageStep(max(1, avail))
            bar.setRange(0, max(0, size - avail))
        self.viewport().update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.layout_view()

    def scrollContentsBy(self, dx, dy):
        self.viewport().update()

    def show_frame(self, n):
        before = self.xpos(self.head)
        self.head = n
        if self.xpos(n) < LEFT or self.xpos(n) >= self.viewport().width() - 4:
            self.horizontalScrollBar().setValue(
                max(0, int(n * self.ppf - (self.viewport().width() - LEFT) * 0.2))
            )
        self.viewport().update(0, 0, LEFT, RULER)
        for x in (before, self.xpos(n)):
            self.viewport().update(x - 9, 0, 19, self.viewport().height())

    def zset(self, value):
        old = self.xpos(self.head)
        self.ppf = 2 ** (value / 10) / 30
        self.layout_view()
        self.horizontalScrollBar().setValue(round(LEFT + self.head * self.ppf - old))

    def fit(self):
        if self.s:
            factor = max(0.0001, (self.viewport().width() - LEFT - 16) * 0.9 / max(1, length(self.s)))
            self.zoomed.emit(max(-110, min(110, round(10 * math.log2(factor * 30)))))
            self.horizontalScrollBar().setValue(0)

    def xpos(self, n):
        return LEFT + round(n * self.ppf) - self.horizontalScrollBar().value()

    def frame_at(self, x):
        return max(0, round((x - LEFT + self.horizontalScrollBar().value()) / self.ppf))

    def ytop(self, idx):
        return RULER + idx * self.row - self.verticalScrollBar().value()

    def track_at(self, y):
        idx = (y - RULER + self.verticalScrollBar().value()) // self.row
        return self.names[idx] if y >= RULER and 0 <= idx < len(self.names) else None

    def box(self, c):
        x = self.xpos(c["at"])
        height = min(12, max(7, self.row // 3)) if "owner" in c else self.row - 3
        return QRect(x, self.ytop(self.names.index(c["track"])) + 2,
                     max(2, self.xpos(end(c)) - x - 1), height)

    def hit(self, pos):
        if pos.x() < LEFT or pos.y() < RULER:
            return None, None
        lane = self.track_at(pos.y())
        if not lane:
            return None, None
        if lane.startswith(("V", "T")) and not self.ranging:
            for part in self.overlays:
                if part["track"] != lane:
                    continue
                box = self.box(part)
                if box.contains(pos):
                    margin = min(7, box.width()//4)
                    return part, ("left" if pos.x()-box.left() < margin else
                                  "right" if box.right()-pos.x() < margin else "move")
        for c in reversed(self.s["clips"]):
            if c["track"] != lane:
                continue
            rect = self.box(c)
            if rect.contains(pos):
                margin = min(6, rect.width() // 4)
                return c, (
                    "left"
                    if pos.x() - rect.left() < margin
                    else "right"
                    if rect.right() - pos.x() < margin
                    else "move"
                )
        return None, None

    @staticmethod
    def gain_y(rect, db):
        # 0 dB 付近に広くスペースを取り、下端まで下げると -96 dB。
        ratio = (24-db)/64 if db >= -24 else .75+(-24-db)/288
        return round(rect.top() + 5 + ratio*(rect.height()-11))

    def key_pos(self, c, point):
        rect = self.box(c)
        y = self.gain_y(rect, point["db"]) if "db" in point else rect.bottom()-6
        x = self.xpos(c["at"] + point["frame"])
        return QPoint(max(rect.left()+4, min(rect.right()-4, x)), y)

    def key_hit(self, c, pos):
        if not c or not c.get("keyframes") or self.box(c).width() < 11:
            return None
        d, f = min((((pos-self.key_pos(c, p)).manhattanLength(), p["frame"])
                    for p in kf.visible(c)), default=(100, None))
        return f if d <= 7 else None

    def draw_keys(self, p, c, rect, w):
        if rect.width() < 11:
            return
        if self.key_drag and self.key_drag[0] is c:
            _, src, dest, values, _, new = self.key_drag
            c = dict(c)
            kf.edit(c, dest, values, move_from=None if new else src)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if c["track"][0] == "A":
            # 画面内だけサンプリングする。短い変化も正確に表示するためキーを必ず含める。
            lo, hi = max(LEFT, rect.left()), min(w, rect.right())
            frames = {max(0, min(c["length"]-1, self.frame_at(x)-c["at"])) for x in range(lo, hi+4, 4)}
            frames.update(pt["frame"] for pt in kf.visible(c))
            line = QPolygon([QPoint(self.xpos(c["at"]+f), self.gain_y(rect, kf.values(c, f)["db"]))
                             for f in sorted(frames)])
            p.setPen(QPen(QColor("#10332d"), 3))
            p.drawPolyline(line)
            p.setPen(QPen(QColor("#ffdf92"), 1.5))
            p.drawPolyline(line)
        p.setPen(QPen(QColor("#25272a"), 1))
        p.setBrush(QColor("#ffe096"))
        for point in kf.visible(c):
            pos = self.key_pos(c, point)
            p.drawPolygon(QPolygon([pos + QPoint(x,y) for x,y in ((0,-5),(5,0),(0,5),(-5,0))]))

    def paintEvent(self, event):
        if not self.s:
            return
        view = self.viewport()
        w, h = view.width(), view.height()
        dpr = view.devicePixelRatioF()
        key = (
            w,
            h,
            dpr,
            self.horizontalScrollBar().value(),
            self.verticalScrollBar().value(),
            tuple(self.selected),
            self.mask_key,
            len(self.waves),
            self.drop,
            self.ghost.getRect() if self.ghost else None,
        )
        if self.background_key != key:
            self.background = QPixmap(round(w * dpr), round(h * dpr))
            self.background.setDevicePixelRatio(dpr)
            self.draw_background(w, h)
            self.background_key = key
        p = QPainter(view)
        p.drawPixmap(0, 0, self.background)
        if self.span:
            c, lo, hi = self.span
            p.save()
            p.setClipRect(LEFT, RULER, w - LEFT, h - RULER)
            for peer in group(self.s, c):
                rect = self.box(peer)
                rect.setLeft(self.xpos(lo))
                rect.setRight(max(self.xpos(lo) + 1, self.xpos(hi) - 1))
                p.fillRect(rect, QColor(255, 188, 69, 132))
                p.setPen(QPen(QColor("#ffdd8b"), 2))
                p.drawRect(rect.adjusted(0, 1, 0, -1))
            p.restore()
        p.setFont(QFont("Consolas", 9))
        p.setPen(QColor(BLUE))
        p.drawText(QRect(0, 0, LEFT, RULER), CENTER, timecode(self.head, self.s))
        p.setClipRect(LEFT, 0, w - LEFT, h)
        x = self.xpos(self.head)
        p.setBrush(QColor(BLUE))
        p.drawLine(x, 0, x, h)
        p.drawPolygon(
            QPolygon(
                [QPoint(x - 6, 1), QPoint(x + 6, 1), QPoint(x + 6, 8), QPoint(x, 14), QPoint(x - 6, 8)]
            )
        )
        p.end()

    def draw_background(self, w, h):
        # 長い波形と全レーンは内容が変わったときだけ描画する。
        p = QPainter(self.background)
        p.fillRect(0, 0, w, h, QColor("#191a1c"))
        p.setFont(QFont("Yu Gothic UI", 9))
        p.save()
        p.setClipRect(0, RULER, w, h)
        for i, tr in enumerate(self.names):
            y = self.ytop(i)
            if y + self.row < RULER or y > h:
                continue
            state = self.s["tracks"][tr]
            p.fillRect(0, y, LEFT - 1, self.row - 1, QColor("#303236"))
            p.fillRect(
                LEFT, y, w - LEFT, self.row - 1, QColor("#242628" if not state["lock"] else "#262425")
            )
            mid = y + self.row // 2
            lock_icon(p, 15, mid, state["lock"])
            p.fillRect(
                32,
                y + 3,
                33,
                self.row - 6,
                QColor("#97582b" if tr.startswith("T") else "#396890" if tr.startswith("V") else "#2d6655"),
            )
            p.setPen(QColor("#eff5ff"))
            p.drawText(QRect(32, y, 33, self.row), CENTER, tr)
            if tr.startswith(("V", "T")):
                eye_icon(p, 85, mid, state["off"])
                if tr.startswith("T"):
                    p.drawText(QRect(103, y, 36, self.row), CENTER, "字幕")
            else:
                for j, (key, txt) in enumerate([("off", "M"), ("solo", "S")]):
                    x = 74 + 30 * j
                    if state[key]:
                        p.fillRect(x, y + 3, 24, self.row - 6, QColor("#bd6b39" if not j else "#ab852f"))
                    p.setPen(QColor("#f0f2f5" if state[key] else "#bec4c9"))
                    p.drawText(QRect(x, y, 24, self.row), CENTER, txt)
            if tr == "A1":
                p.fillRect(0, y - 1, w, 2, QColor("#666971"))
        p.setClipRect(LEFT, RULER, w - LEFT, h)
        linked = {c["link"] for c in self.s["clips"] if c["link"] and c["id"] in self.selected}
        for c in self.s["clips"]:
            rect = self.box(c)
            if rect.right() < LEFT or rect.x() > w:
                continue
            state = self.s["tracks"][c["track"]]
            subtitle = c["track"].startswith("T")
            video = c["track"].startswith("V") or subtitle
            chosen = c["id"] in self.selected or c["link"] in linked
            p.save()
            p.setClipRect(rect, Qt.ClipOperation.IntersectClip)
            if state["off"] or state["lock"]:
                p.setOpacity(0.49)
            base = ("#6698c1" if c["track"] == "V1" else "#9485be") if video else "#4c957a"
            if subtitle:
                base = "#e6a56e"
            p.fillRect(rect, QColor(base))
            p.fillRect(rect.left(), rect.top(), rect.width(), 2, QColor("#bddafd" if video else "#80d3ac"))
            if not video:
                wave(
                    p,
                    rect.adjusted(1, 2, -1, -2),
                    self.waves.get((c["asset"], c["audio"])),
                    float(c["in"] * 100 / rate(self.s)),
                    float(c["length"] * 100 / rate(self.s)),
                    "#153e32",
                    2.5 * 10 ** ((c["db"] + c["correction_db"]) / 20),
                )
                p.fillRect(rect.x(), rect.center().y(), rect.width(), 1, QColor("#9fe2c1"))
            if video or rect.height() >= 39:
                p.setPen(QColor("#0a1c29"))
                label = (
                    ("マスク  " if c.get("masks") else "") +
                    ("辞書  " if c.get("actions") else "") + captions.display(c)["text"].replace("\n", "  ")
                    if subtitle
                    else (
                        ("∞  " if c["link"] else "")
                        + ("マスク  " if clip_masks.parts(c) else "fx  " if c.get("visual") else "")
                        + Path(self.assets[c["asset"]]["file"]).name
                    )
                )
                top = min(12, max(7, self.row // 3)) if clip_masks.parts(c) else 1
                # 小さい行でも文字の下端と選択枠を重ねない。
                if top > 1 and rect.height() - top < 18:
                    font = p.font()
                    font.setPixelSize(max(10, rect.height() - top - 4))
                    p.setFont(font)
                p.drawText(rect.adjusted(7, top-1, -4, -2), Qt.AlignmentFlag.AlignVCenter, label)
            if chosen:
                p.setPen(QPen(QColor("#ffffff"), 2))
                p.drawRect(rect.adjusted(1, 1, -1, -1))
            if not subtitle and (c.get("keyframes") or chosen and self.key_mode):
                self.draw_keys(p, c, rect, w)
            p.restore()
        for layer in self.overlays:
            rect = self.box(layer)
            if rect.right() < LEFT or rect.x() > w:
                continue
            c, part = layer["owner"], layer["part"]
            state = self.s["tracks"][c["track"]]
            chosen = self.mask_key == (c["id"], part["id"])
            mask = part["mask"]
            p.save()
            p.setClipRect(rect, Qt.ClipOperation.IntersectClip)
            if state["off"] or state["lock"]:
                p.setOpacity(0.48)
            p.fillRect(rect, QColor("#146961"))
            p.fillRect(rect.adjusted(1, 1, -1, -1), QColor("#6cf9df" if chosen else "#4ed6c0"))
            p.setPen(QColor("#133433"))
            p.setBrush(QColor("#fff0a0"))
            for point in mask["keys"]:
                if 0 <= point["frame"] < part["length"]:
                    x = max(rect.left()+4, min(rect.right()-4, self.xpos(layer["at"]+point["frame"])))
                    y = rect.center().y()
                    p.drawPolygon(QPolygon([QPoint(x+dx, y+dy) for dx, dy in ((0,-3),(3,0),(0,3),(-3,0))]))
            if chosen:
                for x in (rect.left(), rect.right()-2):
                    p.fillRect(x, rect.y(), 3, rect.height(), QColor("#ffffff"))
            p.restore()
        if self.ghost:
            p.setPen(QPen(QColor("#f8faff"), 2, Qt.PenStyle.DashLine))
            p.drawRect(self.ghost)
        if self.drop:
            tr, n = self.drop
            p.fillRect(
                self.xpos(n), self.ytop(self.names.index(tr)) + 1, 90, self.row - 2, QColor("#9955acff")
            )
        p.restore()
        p.fillRect(0, 0, w, RULER - 1, QColor("#292b2e"))
        p.setFont(QFont("Consolas", 9))
        p.setClipRect(LEFT, 0, w - LEFT, h)
        fps = float(rate(self.s))
        step = next(
            (
                f
                for f in (
                    1,
                    2,
                    5,
                    10,
                    15,
                    30,
                    60,
                    120,
                    300,
                    600,
                    900,
                    1800,
                    3600,
                    7200,
                    14400,
                    36000,
                    72000,
                    180000,
                    360000,
                    720000,
                    1800000,
                )
                if f * self.ppf >= 103
            ),
            3600000,
        )
        if step >= 30:
            step = max(1, round(fps * step / 30))
        for i in range(self.frame_at(LEFT) // step * step, self.frame_at(w) + step, step):
            x = self.xpos(i)
            p.setPen(QColor("#babdc1"))
            p.drawText(x + 5, 15, timecode(i, self.s))
            p.setPen(QColor("#777c82"))
            p.drawLine(x, 18, x, RULER)
            for j in range(1, 5):
                xx = x + round(j * self.ppf * step / 5)
                p.drawLine(xx, 25, xx, 30)
        if length(self.s):
            p.fillRect(LEFT, RULER - 2, self.xpos(length(self.s)) - LEFT, 2, QColor("#d0a342"))
        if not self.s["clips"]:
            p.setPen(QColor("#a1a6ac"))
            p.setFont(QFont("Yu Gothic UI", 10))
            p.drawText(
                QRect(LEFT, self.ytop(4), w - LEFT, self.row),
                CENTER,
                "ここに動画・画像をドラッグ  ／  動画を選んで「一次編集」",
            )
        p.end()

    def clear_range(self):
        if self.span:
            self.span = None
            self.rangeChanged.emit()
            self.viewport().update()
        if self.drag and self.drag[1] == "range":
            self.drag = None

    def select_range(self, c, start, stop):
        lo, hi = sorted(max(c["at"], min(end(c), n)) for n in (start, stop))
        if hi == lo:
            lo = min(lo, end(c) - 1)
            hi = lo + 1
        self.span = (c, lo, hi)
        self.rangeChanged.emit()
        self.viewport().update()

    def mousePressEvent(self, event):
        self.clear_range()
        pos = event.position().toPoint()
        x, y = pos.x(), pos.y()
        tr = self.track_at(y)
        if x < LEFT:
            if tr:
                if x < 30:
                    self.switch.emit(tr, "lock")
                elif 71 <= x < 101:
                    self.switch.emit(tr, "off")
                elif x >= 101 and tr[0] == "A":
                    self.switch.emit(tr, "solo")
            return
        c, op = self.hit(pos)
        n = self.frame_at(x)
        if c and "owner" in c and not self.razor and event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            c = c["owner"]
        if c and "owner" in c:
            owner = c["owner"]["id"]
            self.maskPicked.emit(owner, c["id"])
            if self.razor:
                self.maskOperation.emit(owner, c["id"], "split", n)
            elif event.button() == Qt.MouseButton.LeftButton:
                self.drag = (c, op, pos, n)
        elif c and (self.ranging or event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.picked.emit([c["id"]])
            self.drag = (c, "range", pos, n)
            self.select_range(c, n, n)
        elif c and self.razor:
            self.operation.emit(c["id"], "split", n, "")
        elif c and c["track"][0] in "VA" and (
            self.key_hit(c, pos) is not None or event.modifiers() & Qt.KeyboardModifier.AltModifier
            or (self.key_mode and tr.startswith("A") and op == "move" and c["id"] in self.selected
                and abs(y-self.gain_y(self.box(c), kf.values(c, n-c["at"])["db"])) <= 3)
        ):
            f = self.key_hit(c, pos)
            if self.s["tracks"][tr]["lock"]:
                return
            if event.button() == Qt.MouseButton.RightButton:
                if f is not None:
                    self.keyEdit.emit(c["id"], f, {}, {"remove": True})
            elif event.button() == Qt.MouseButton.LeftButton:
                if f is None:
                    f = max(0, min(n-c["at"], c["length"]-1))
                new = not any(p["frame"] == f for p in kf.visible(c))
                self.picked.emit([c["id"]])
                self.seek.emit(c["at"]+f)
                self.key_drag = (c, f, f, {}, pos, new)
        elif c:
            ids = self.selected[:] if not self.mask_key and event.modifiers() & Qt.KeyboardModifier.ControlModifier else []
            if c["id"] in ids:
                ids.remove(c["id"])
            else:
                ids.append(c["id"])
            self.picked.emit(ids)
            self.drag = (c, op, pos, n)
        else:
            if y >= RULER:
                self.picked.emit([])
            self.drag = (None, "seek", pos, n)
            self.seek.emit(n)

    def mouseDoubleClickEvent(self, event):
        if not self.razor and not self.ranging and event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            c, _ = self.hit(pos)
            if self.key_hit(c, pos) is not None:
                return
            if c and "owner" in c:
                self.drag = self.ghost = None
                self.maskOpen.emit(c["owner"]["id"], c["id"], self.frame_at(pos.x()))
            elif (lane := self.track_at(pos.y())) and lane.startswith("T") and pos.x() >= LEFT:
                self.drag = self.ghost = None
                self.caption.emit(c["id"] if c else lane, self.frame_at(pos.x()))
            elif c and c["track"].startswith("V"):
                self.drag = self.ghost = None
                self.adjust.emit(c["id"], self.frame_at(pos.x()))

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint()
        x, y = pos.x(), pos.y()
        if self.key_drag:
            c, src, _, _, start, new = self.key_drag
            diff = pos - start
            f = kf.bounded_frame(c, src, src+round(diff.x()/self.ppf))
            values = {}
            tip = timecode(c["at"]+f, self.s)
            if c["track"][0] == "A" and abs(diff.y()) >= 2:
                db = kf.values(c, src)["db"]
                ratio = (24-db)/64 if db >= -24 else .75+(-24-db)/288
                ratio += diff.y() / (self.box(c).height()-11)
                db = 24-64*ratio if ratio <= .75 else -24-288*(ratio-.75)
                values["db"] = max(-96, min(24, round(db, 1)))
                tip += f"   {values['db']:+.1f} dB"
            self.key_drag = (c, src, f, values, start, new)
            self.background_key = None
            QToolTip.showText(event.globalPosition().toPoint(), tip, self.viewport())
            self.viewport().update()
            return
        if self.drag:
            c, op, start, n = self.drag
            if op == "range":
                self.select_range(c, n, self.frame_at(x))
            elif op == "seek":
                self.seek.emit(self.frame_at(x))
            elif (pos - start).manhattanLength() >= 4:
                if "owner" in c:
                    owner, part = c["owner"], c["part"]
                    pos = self.frame_at(x) - owner["at"]
                    if op == "move":
                        pos += c["at"] - n
                    lo, hi = clip_masks.placement(part, op, pos, *clip_masks.bounds(owner, part))
                    self.ghost = self.box(dict(c, at=owner["at"]+lo, length=hi-lo))
                    self.viewport().update()
                    return
                self.ghost = self.box(c)
                if op == "left":
                    self.ghost.setLeft(x)
                elif op == "right":
                    self.ghost.setRight(x)
                else:
                    self.ghost.translate(x - start.x(), 0)
                    if tr := self.track_at(y):
                        self.ghost.moveTop(self.ytop(self.names.index(tr)) + 2)
                self.viewport().update()
        else:
            c, op = self.hit(pos)
            self.viewport().setToolTip(
                masks.MODES[c["part"]["mask"]["mode"]] +
                "　／　ダブルクリックで編集　／　帯を選んでドッキング解除　／　Delete でマスクのみ削除"
                if c and "owner" in c else
                "Alt＋クリックでキー追加　◆をドラッグで調整　右クリックで削除　Shift＋ドラッグで範囲選択")
            self.viewport().setCursor(
                Qt.CursorShape.CrossCursor
                if self.razor or self.ranging or event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                else Qt.CursorShape.SizeAllCursor
                if self.key_hit(c, pos) is not None
                else Qt.CursorShape.SizeHorCursor
                if op in ("left", "right")
                else Qt.CursorShape.OpenHandCursor
                if c
                else Qt.CursorShape.ArrowCursor
            )

    def mouseReleaseEvent(self, event):
        if self.key_drag:
            c, src, f, values, _, new = self.key_drag
            self.key_drag = self.background_key = None
            QToolTip.hideText()
            self.keyEdit.emit(c["id"], f, values, {"move_from": None if new else src})
            self.viewport().update()
            return
        if self.drag and self.drag[1] == "range":
            c, _, _, n = self.drag
            self.select_range(c, n, self.frame_at(event.position().toPoint().x()))
        elif self.drag and self.ghost:
            pos = event.position().toPoint()
            c, op, _, n = self.drag
            target = self.frame_at(pos.x())
            if op == "move":
                target = max(0, c["at"] + target - n)
            if "owner" in c:
                self.maskOperation.emit(c["owner"]["id"], c["id"], op, target)
            else:
                self.operation.emit(c["id"], op, target, self.track_at(pos.y()) or "")
        self.ghost = self.drag = None
        self.viewport().update()

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(MIME):
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        pos = event.position().toPoint()
        if (tr := self.track_at(pos.y())) and not tr.startswith("T") and pos.x() >= LEFT:
            self.drop = (tr, self.frame_at(pos.x()))
            event.acceptProposedAction()
        else:
            self.drop = None
            event.ignore()
        self.viewport().update()

    def dragLeaveEvent(self, event):
        self.drop = None
        self.viewport().update()

    def dropEvent(self, event):
        if self.drop and event.mimeData().hasFormat(MIME):
            tr, n = self.drop
            self.dropped.emit(bytes(event.mimeData().data(MIME)).decode(), tr, n)
            event.acceptProposedAction()
        self.drop = None
        self.viewport().update()

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoomed.emit(
                round(10 * math.log2(self.ppf * 30)) + (4 if event.angleDelta().y() > 0 else -4)
            )
        elif (
            event.modifiers() & Qt.KeyboardModifier.ShiftModifier or self.verticalScrollBar().maximum() == 0
        ):
            bar = self.horizontalScrollBar()
            bar.setValue(bar.value() - event.angleDelta().y())
        else:
            super().wheelEvent(event)
