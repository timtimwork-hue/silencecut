"""大きな編集画面で移動・伸縮、ピクセル単位の切り抜きを行う。"""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter, QShortcut
from PySide6.QtWidgets import QCheckBox, QDialog, QGridLayout, QStackedWidget, QWidget

from . import geometry as geo
from . import masks
from .canvas import Canvas, clamp
from .preview import overlay
from .widgets import Screen, box, button, label, panel, spin


class Transform(QDialog):
    def __init__(self, owner, asset, spec, clip, timecode, back, source, warning=""):
        super().__init__(owner)
        self.setWindowTitle("伸縮・切り抜き　 — 　" + Path(asset["file"]).name)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setSizeGripEnabled(True)
        self.asset, self.spec = asset, spec
        self.sw, self.sh = geo.dimensions(asset)
        self.history, self.future = [], []
        self.syncing = False
        visual = clip.get("visual") or geo.defaults()
        self.canvas = Canvas(asset, spec, visual, back, masks.apply(source, visual.get("mask")))
        self.canvas.opacity = clip.get("opacity", 100)
        self.canvas.changed.connect(self.refresh)
        self.canvas.committed.connect(self.remember)
        self.zoom = button("100 %", lambda: self.canvas.set_zoom(1), "flat", "表示倍率を戻す")
        self.canvas.zoomed.connect(lambda: self.zoom.setText(f"{self.canvas.zoom * 100:.0f} %"))
        self.move_button = button("移動・伸縮", lambda: self.mode(False))
        self.crop = button("切り抜き", lambda: self.mode(True))
        for b in (self.move_button, self.crop):
            b.setCheckable(True)
            b.setMinimumWidth(100)
        self.undo = button("元に戻す", self.step, "flat", "Ctrl+Z")
        self.redo = button("やり直し", lambda: self.step(True), "flat", "Ctrl+Shift+Z")
        QShortcut("Ctrl+Z", self, activated=self.step)
        QShortcut("Ctrl+Shift+Z", self, activated=lambda: self.step(True))
        self.guide = label("", "hint")
        self.guide.setWordWrap(True)
        self.heading = label("", "title")
        self.crop_size = label("", "time")
        self.lock = QCheckBox("四隅では縦横比を固定")
        self.lock.setChecked(True)
        self.lock.toggled.connect(self.set_lock)
        self.values = {}
        self.pages = QStackedWidget()
        move = QWidget()
        move.setLayout(
            box(
                self.grid([("横幅 X", "sx"), ("高さ Y", "sy"), ("位置 X", "x"), ("位置 Y", "y")]),
                self.lock,
                box(button("中央に配置", self.center), button("画面に合わせる", self.fit)),
                label("位置は画面の幅と高さに対する移動量です。", "hint"),
                1,
                vertical=True,
                space=9,
            )
        )
        crop = QWidget()
        crop.setLayout(
            box(
                self.grid([("左", "left"), ("右", "right"), ("上", "top"), ("下", "bottom")], True),
                box(
                    *[
                        button(name, lambda r=r: self.ratio(r))
                        for name, r in [("16：9", 16 / 9), ("1：1", 1.0), ("9：16", 9 / 16)]
                    ]
                ),
                box(button("切り抜き解除", self.uncrop), button("画面に合わせる", self.fit)),
                1,
                vertical=True,
                space=9,
            )
        )
        self.pages.addWidget(move)
        self.pages.addWidget(crop)
        self.result = Screen()
        self.result.setMaximumHeight(173)
        self.result.setMinimumHeight(82)
        side = panel(
            box(self.heading, 1),
            self.pages,
            box(label("残す範囲", "hint"), 1, self.crop_size),
            box(label("仕上がり", "title"), 1, label(clip["track"] + " と背面", "hint")),
            (self.result, 1),
            margin=15,
            space=12,
        )
        side.setFixedWidth(313)
        left = panel(
            box(self.move_button, self.crop, 1, self.undo, self.redo),
            (self.canvas, 1),
            box(
                (self.guide, 1),
                button("−", lambda: self.canvas.set_zoom(self.canvas.zoom / 1.2), "flat"),
                self.zoom,
                button("＋", lambda: self.canvas.set_zoom(self.canvas.zoom * 1.2), "flat"),
                button("全体", self.canvas.show_all, "flat", "枠全体を表示（ホイールで表示倍率を調整）"),
                space=3,
            ),
            margin=10,
            space=9,
        )
        self.apply_button = button("適用", self.accept, "primary")
        self.apply_button.setDefault(True)
        self.apply_button.setMinimumWidth(98)
        self.cancel_button = button("キャンセル", self.reject)
        self.reset_button = button("すべてリセット", self.reset, "flat")
        self.key_record = QCheckBox("◆ この時刻に位置・倍率を記録")
        self.key_record.setToolTip("切り抜きは全フレームに共通です。記録したキーは「◆ キーフレーム」から解除できます。")
        filename = label(Path(asset["file"]).name)
        filename.setToolTip(asset["file"])
        self.setLayout(
            box(
                box(
                    label(clip["track"], "tag"),
                    (filename, 1),
                    self.key_record,
                    label("切り抜きは全体に適用", "hint"),
                    label(f"{self.sw} × {self.sh} px", "hint"),
                    label(timecode, "time"),
                    space=15,
                ),
                box((left, 1), side, space=8),
                box(self.reset_button, label(warning, "hint"), 1, self.cancel_button, self.apply_button),
                vertical=True,
                margin=14,
                space=11,
            )
        )
        area = owner.screen().availableGeometry()
        self.resize(min(1220, area.width() - 54), min(710, area.height() - 65))
        self.mode(False)

    def grid(self, fields, crop=False):
        widget = QWidget()
        grid = QGridLayout(widget)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(9)
        grid.setVerticalSpacing(6)
        for i, (name, key) in enumerate(fields):
            if crop:
                w = spin(0, 0, (self.sw if i < 2 else self.sh) - 1, 1, 0, " px")
            elif key in ("sx", "sy"):
                w = spin(100, 1, 800, 1, 2, " %")
            else:
                w = spin(0, -2000, 2000, 0.5, 2, " %")
            w.valueChanged.connect(lambda n, k=key: self.field(k, n))
            w.setMinimumWidth(110)
            self.values[key] = w
            grid.addWidget(label(name, "hint"), 2 * (i // 2), i % 2)
            grid.addWidget(w, 2 * (i // 2) + 1, i % 2)
        return widget

    @property
    def visual(self):
        return self.canvas.visual

    def set_lock(self, state):
        self.canvas.lock = state

    def mode(self, crop):
        self.canvas.cropping = crop
        self.move_button.setChecked(not crop)
        self.crop.setChecked(crop)
        self.pages.setCurrentIndex(int(crop))
        self.heading.setText("切り落とす幅" if crop else "サイズと位置")
        self.guide.setText(
            "ドラッグで範囲指定　／　枠で調整　／　中央の十字で移動"
            if crop
            else "内側で移動　／　四隅で伸縮　／　辺で横幅・高さを個別に調整"
        )
        self.canvas.show_all()
        self.refresh()

    def refresh(self):
        self.syncing = True
        l, t, w, h = geo.source_rect(self.asset, self.visual)
        self.crop_size.setText(f"{w} × {h} px")
        margins = dict(left=l, top=t, right=self.sw - l - w, bottom=self.sh - t - h)
        for key, field in self.values.items():
            if key in margins:
                field.setMaximum(margins[key] + (w if key in ("left", "right") else h) - 1)
                field.setValue(margins[key])
            else:
                field.setValue(self.visual[key])
        self.syncing = False
        self.undo.setEnabled(bool(self.history))
        self.redo.setEnabled(bool(self.future))
        self.canvas.update()
        image = QImage(self.canvas.back)
        with QPainter(image) as painter:
            overlay(painter, self.canvas.source, self.asset, self.spec, self.visual, masked=True,
                    opacity=self.canvas.opacity)
        self.result.put(image)

    def remember(self, previous):
        if previous != self.visual:
            self.history = self.history[-79:] + [previous]
            self.future.clear()
            self.refresh()

    def set_visual(self, value):
        previous = self.visual
        self.canvas.visual = value
        self.remember(previous)

    def step(self, redo=False):
        source, target = (self.future, self.history) if redo else (self.history, self.future)
        if source and not self.canvas.drag:
            target.append(self.visual)
            self.canvas.visual = source.pop()
            self.refresh()

    def field(self, key, value):
        if self.syncing:
            return
        if key in self.visual:
            self.set_visual(dict(self.visual, **{key: value}))
        else:
            l, t, r, b = (self.values[k].value() for k in ("left", "top", "right", "bottom"))
            self.set_visual(
                geo.recrop(self.asset, self.spec, self.visual, (l, t, self.sw - l - r, self.sh - t - b))
            )

    def center(self):
        self.set_visual(geo.place(self.asset, self.spec, self.visual, self.canvas.w / 2, self.canvas.h / 2))
        self.canvas.show_all()

    def fit(self):
        normal = dict(self.visual, sx=100.0, sy=100.0)
        _, _, w, h = geo.destination(self.asset, self.spec, normal)
        scale = clamp(min(self.canvas.w / w, self.canvas.h / h) * 100, 1, 800)
        v = dict(normal, sx=scale, sy=scale)
        self.set_visual(geo.place(self.asset, self.spec, v, self.canvas.w / 2, self.canvas.h / 2))
        self.mode(False)

    def ratio(self, ratio):
        _, _, bw, bh = geo.base(self.asset, self.spec)
        w = max(1, round(self.sw * min(1, ratio * bh / bw)))
        h = max(1, round(self.sh * min(1, bw / (ratio * bh))))
        rect = ((self.sw - w) // 2, (self.sh - h) // 2, w, h)
        self.set_visual(geo.recrop(self.asset, self.spec, self.visual, rect))

    def uncrop(self):
        self.set_visual(geo.recrop(self.asset, self.spec, self.visual, (0, 0, self.sw, self.sh)))

    def reset(self):
        value = geo.defaults()
        if "mask" in self.visual:
            value["mask"] = self.visual["mask"]
        self.set_visual(value)
        self.canvas.show_all()
