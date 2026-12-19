"""再生ヘッドに同期するキーフレーム編集パネル。1回のドラッグで1履歴。"""

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QCheckBox, QComboBox, QGridLayout, QWidget

from . import keyframes as kf
from . import model as m
from .widgets import box, button, label, spin

FIELDS = {"sx": "横幅 X", "sy": "高さ Y", "x": "位置 X", "y": "位置 Y", "db": "音量差"}
AXES = {"sx": (0, 200), "sy": (0, 200), "x": (-50, 50), "y": (-50, 50), "db": (-36, 12)}


class Curve(QWidget):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.drag = None
        self.setMouseTracking(True)
        self.setMinimumHeight(84)
        self.setMaximumHeight(170)
        self.setToolTip(
            "クリックで移動、ダブルクリックで追加。◆をドラッグして時間と値を変更、右クリックで削除。"
        )

    def plot(self):
        return QRectF(39, 11, max(1, self.width() - 50), self.height() - 22)

    def point(self, frame, value):
        r = self.plot()
        return QPointF(
            r.left() + r.width() * frame / max(1, self.panel.clip["length"] - 1),
            r.bottom() - (value - self.low) * r.height() / (self.high - self.low),
        )

    def read(self, pos):
        r = self.plot()
        k = self.panel.field.currentData()
        lo, hi = kf.LIMITS[k]
        n = self.panel.clip["length"] - 1
        f = round((pos.x() - r.left()) * n / r.width())
        val = self.low + (r.bottom() - pos.y()) * (self.high - self.low) / r.height()
        return max(0, min(n, f)), round(max(lo, min(hi, val)), 1)

    def hit(self, pos):
        c = self.panel.clip
        k = self.panel.field.currentData()
        if c and k and hasattr(self, "low"):
            candidates = [
                ((pos - self.point(p["frame"], p[k])).manhattanLength(), p["frame"]) for p in kf.visible(c)
            ]
            d, f = min(candidates, default=(100, None))
            if d < 11:
                return f
        return None

    def paintEvent(self, event):
        panel, r = self.panel, self.plot()
        c, k = panel.clip, panel.field.currentData()
        with QPainter(self) as p:
            p.fillRect(self.rect(), QColor("#191b1e"))
            if not c or not k:
                return
            if not self.drag:
                lo, hi = AXES[k]
                values = [v[k] for v in kf.visible(c)] + [kf.values(c, f)[k] for f in (0, c["length"] - 1)]
                self.low, self.high = min(lo, *values), max(hi, *values)
            else:
                src, dest, val, _ = self.drag
                c = dict(c)
                kf.edit(c, dest, panel.changes(k, val, src), move_from=src)
            color = "#7ce3bb" if k == "db" else "#72bcff"
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            font = p.font()
            font.setPixelSize(10)
            p.setFont(font)
            for i in range(5):
                y = r.top() + i * r.height() / 4
                p.setPen(QColor("#30353b"))
                p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
                if i % 2 == 0:
                    p.setPen(QColor("#adb6c3"))
                    p.drawText(
                        QRectF(0, y - 9, 34, 18),
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                        f"{self.high - i * (self.high - self.low) / 4:g}"[:6],
                    )
            path = QPainterPath()
            last = c["length"] - 1
            steps = max(1, min(int(r.width()), last))
            frames = {i * last / steps for i in range(steps + 1)}
            frames.update(v["frame"] for v in kf.visible(c))
            for i, f in enumerate(sorted(frames)):
                pt = self.point(f, kf.values(c, f)[k])
                (path.lineTo if i else path.moveTo)(pt)
            p.setPen(QPen(QColor(color), 1.8))
            p.drawPath(path)
            now = self.drag[1] if self.drag else panel.frame
            x = self.point(now, 0).x()
            p.setPen(QPen(QColor("#f7be69"), 1.3))
            p.drawLine(QPointF(x, r.top() - 5), QPointF(x, r.bottom() + 5))
            for point in kf.visible(c):
                pos = self.point(point["frame"], point[k])
                p.setPen(QPen(QColor("#151a21"), 1))
                p.setBrush(QColor("#ffca70" if point["frame"] == now else color))
                p.drawPolygon(
                    QPolygonF([pos + QPointF(x, y) for x, y in ((0, -6), (6, 0), (0, 6), (-6, 0))])
                )

    def mousePressEvent(self, event):
        if not self.panel.clip:
            return
        f = self.hit(event.position())
        if event.button() == Qt.MouseButton.RightButton:
            if f is not None and self.panel.editable:
                self.panel.apply(f, remove=True)
            return
        if f is None:
            self.panel.jump(self.read(event.position())[0])
            return
        self.panel.jump(f)
        if self.panel.editable:
            value = kf.values(self.panel.clip, f)[self.panel.field.currentData()]
            self.drag = (f, f, value, event.position())

    def mouseDoubleClickEvent(self, event):
        if (
            self.panel.editable
            and self.hit(event.position()) is None
            and event.button() == Qt.MouseButton.LeftButton
        ):
            self.drag = None
            f, val = self.read(event.position())
            self.panel.apply(f, self.panel.changes(self.panel.field.currentData(), val, f))

    def mouseMoveEvent(self, event):
        if not self.drag:
            self.setCursor(
                Qt.CursorShape.SizeAllCursor
                if self.hit(event.position()) is not None
                else Qt.CursorShape.CrossCursor
            )
            return
        src, _, _, start = self.drag
        k = self.panel.field.currentData()
        original = kf.values(self.panel.clip, src)[k]
        delta = event.position() - start
        r = self.plot()
        f = (
            src + round(delta.x() * (self.panel.clip["length"] - 1) / r.width())
            if abs(delta.x()) >= 2
            else src
        )
        f = kf.bounded_frame(self.panel.clip, src, f)
        lo, hi = kf.LIMITS[k]
        val = original - delta.y() * (self.high - self.low) / r.height()
        val = round(max(lo, min(hi, val)), 1) if abs(delta.y()) >= 2 else original
        self.drag = (src, f, val, start)
        self.panel.info.setText(f"{f} f    {FIELDS[k]}   {val:g}" + (" dB" if k == "db" else " %"))
        self.update()

    def mouseReleaseEvent(self, event):
        if self.drag:
            src, f, val, _ = self.drag
            self.drag = None
            k = self.panel.field.currentData()
            if src != f or val != kf.values(self.panel.clip, src)[k]:
                self.panel.apply(f, self.panel.changes(k, val, src), move_from=src)
            self.panel.refresh()


class KeyPanel(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.clip = None
        self.frame = 0
        self.editable = self.syncing = False
        self.info = label("映像・音声を選択", "time")
        self.info.setMinimumWidth(0)
        self.video = button("映像", lambda: self.choose("V"))
        self.audio = button("音量", lambda: self.choose("A"))
        for b in (self.video, self.audio):
            b.setCheckable(True)
        self.prev = button("◀", lambda: self.navigate(-1), "flat", "前のキーフレーム")
        self.next = button("▶", lambda: self.navigate(1), "flat", "次のキーフレーム")
        self.toggle = button("◇ 追加", self.toggle_key, "primary", "再生ヘッドの位置で追加・削除")
        self.field = QComboBox()
        self.graph = Curve(self)
        self.field.currentIndexChanged.connect(lambda: self.graph.update())
        self.mode = QComboBox()
        for code, title in kf.MODES.items():
            self.mode.addItem(title, code)
        self.mode.activated.connect(self.change_mode)
        self.link = QCheckBox("縦横比を固定")
        self.link.setChecked(True)
        self.fields = {}
        self.grid_widget = QWidget()
        self.grid_widget.setMinimumWidth(0)
        grid = QGridLayout(self.grid_widget)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(4)
        for i, (k, name) in enumerate(FIELDS.items()):
            w = spin(0.0, *kf.LIMITS[k], 0.5, 2, " dB" if k == "db" else " %")
            w.setMinimumWidth(74)
            w.valueChanged.connect(lambda val, key=k: self.change_value(key, val))
            title = label(name, "hint")
            self.fields[k] = (title, w)
            grid.addWidget(title, 2 * (i // 2), i % 2)
            grid.addWidget(w, 2 * (i // 2) + 1, i % 2)
        self.adjust = button("画面で調整…", owner.adjust, "", "枠をドラッグして位置・倍率を記録")
        self.clear = button(
            "すべて解除", self.clear_keys, "flat", "選択中の映像または音量のキーをすべて削除"
        )
        self.hint = label("", "hint")
        self.hint.setWordWrap(True)
        self.setLayout(
            box(
                box((self.info, 1), self.video, self.audio, space=3),
                (self.graph, 1),
                box(self.field, self.prev, (self.toggle, 1), self.next, space=2),
                box(label("次の点まで", "hint"), (self.mode, 1)),
                self.grid_widget,
                box(self.link, 1, self.adjust, space=2),
                self.hint,
                box(1, self.clear),
                vertical=True,
                margin=6,
                space=4,
            )
        )

    def bind(self, selected):
        self.group = {}
        if selected and selected["track"][0] in "VA":
            self.group = {x["track"][0]: x for x in m.group(self.owner.s, selected)}
        prev = self.clip
        kind = selected["track"][0] if self.group else None
        if (
            prev
            and self.group.get(prev["track"][0], {}).get("id") == prev["id"]
            and self.selected == selected["id"]
        ):
            kind = prev["track"][0]
        self.selected = selected["id"] if selected else None
        self.choose(kind)

    def choose(self, kind):
        self.clip = self.group.get(kind)
        self.video.setEnabled("V" in self.group)
        self.audio.setEnabled("A" in self.group)
        self.video.setChecked(kind == "V")
        self.audio.setChecked(kind == "A")
        self.graph.drag = None
        if kind:
            prev = self.field.currentData()
            self.field.clear()
            for k in kf.fields(self.clip):
                self.field.addItem(FIELDS[k], k)
            self.field.setCurrentIndex(max(0, self.field.findData(prev)))
        self.link.setVisible(kind == "V")
        self.adjust.setVisible(kind == "V")
        for k, widgets in self.fields.items():
            for w in widgets:
                w.setVisible(bool(kind and k in kf.fields(self.clip)))
        self.refresh()

    def refresh(self):
        c = self.clip
        self.syncing = True
        self.editable = bool(c and not self.owner.s["tracks"][c["track"]]["lock"])
        for w in (self.grid_widget, self.toggle, self.adjust, self.link):
            w.setEnabled(self.editable)
        if c:
            self.frame = max(0, min(c["length"] - 1, self.owner.head - c["at"]))
            points = kf.visible(c)
            exact = next((p for p in points if p["frame"] == self.frame), None)
            self.info.setText(f"{c['track']}  {self.frame} f  / {len(points)} 点")
            self.info.setToolTip(self.info.text())
            self.toggle.setText("◆ 削除" if exact else "◇ 追加")
            self.prev.setEnabled(any(p["frame"] < self.frame for p in points))
            self.next.setEnabled(any(p["frame"] > self.frame for p in points))
            self.clear.setEnabled(self.editable and bool(c.get("keyframes")))
            self.mode.setEnabled(self.editable and bool(exact))
            mode = kf.segment(c["keyframes"], self.frame)[0]["ease"] if c.get("keyframes") else "linear"
            self.mode.setCurrentIndex(self.mode.findData(mode))
            for k, value in kf.values(c, self.frame).items():
                self.fields[k][1].setValue(value)
            if not self.editable:
                text = "トラックがロックされています。"
            elif not c["at"] <= self.owner.head < m.end(c):
                text = "再生ヘッドが範囲外です。最寄りの端で編集します。"
            elif c["track"].startswith("A"):
                text = "クリップ音量への加算値です。グラフをダブルクリックで追加、◆をドラッグで調整。"
            else:
                text = "数値を変えると現在位置に◆を記録。グラフの◆はドラッグで調整できます。"
        else:
            self.info.setText("クリップ未選択")
            self.toggle.setText("◇ 追加")
            for w in (self.prev, self.next, self.clear, self.mode):
                w.setEnabled(False)
            text = "タイムライン上の映像・画像または音声を選択してください。"
        self.hint.setText(text)
        self.syncing = False
        self.graph.update()

    def jump(self, f):
        self.owner.seek(self.clip["at"] + f)

    def navigate(self, direction):
        frames = [p["frame"] for p in kf.visible(self.clip) if (p["frame"] - self.frame) * direction > 0]
        if frames:
            self.jump((min if direction > 0 else max)(frames))

    def apply(self, f, changes=None, **options):
        if self.editable:
            self.owner.key_action(self.clip["id"], f, changes, options)

    def toggle_key(self):
        self.apply(self.frame, remove=any(p["frame"] == self.frame for p in kf.visible(self.clip)))

    def clear_keys(self):
        self.apply(self.frame, clear=True)

    def change_mode(self, index):
        if not self.syncing:
            self.apply(self.frame, {"ease": self.mode.itemData(index)})

    def changes(self, key, val, frame):
        result = {key: val}
        if key in ("sx", "sy") and self.link.isChecked():
            old = kf.values(self.clip, frame)
            other = "sy" if key == "sx" else "sx"
            if old["sx"] == old["sy"]:
                result[other] = val
            else:
                ratio = max(
                    1 / min(old["sx"], old["sy"]), min(800 / max(old["sx"], old["sy"]), val / old[key])
                )
                result = {k: max(1, min(800, old[k] * ratio)) for k in ("sx", "sy")}
        return result

    def change_value(self, key, val):
        if not self.syncing and self.editable:
            self.field.setCurrentIndex(self.field.findData(key))
            self.apply(self.frame, self.changes(key, val, self.frame))
