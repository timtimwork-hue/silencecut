"""マスク専用のクリップ内シークと、原本上での範囲指定。適用まで作品を変更しない。"""

from pathlib import Path

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPolygon, QShortcut
from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog, QListWidget, QSlider

from . import captions, clip_masks, geometry, keyframes, masks, model, preview
from .canvas import Canvas
from .widgets import Screen, box, button, error, label, panel, spin


def dock_dialog(owner):
    items = owner.p.get("undocked_masks", [])
    if not items:
        return owner.note("未接続のマスクはありません。帯を選んで「ドッキング解除」で保管できます。")
    c = model.clip(owner.s, owner.selected[-1]) if len(owner.selected) == 1 else None
    available = bool(c and c["track"].startswith(("T","V")))
    detail = "タイムラインで接続先の動画・画像・字幕を1つ選んでください。"
    if available:
        lane = c["track"]
        name = (captions.display(c)["text"].replace("\n", "  ") if lane in captions.LANES else
                Path(owner.p["assets"][c["asset"]]["file"]).name)
        span = owner.timeline.span
        if span and span[0]["id"] == c["id"]:
            _, start, stop = span
        else:
            frame = owner.head-c["at"] if c["at"] <= owner.head < model.end(c) else 0
            lo, hi, _ = clip_masks.slot(c, frame)
            start, stop = c["at"] + lo, c["at"] + hi
        detail = f"接続先　{lane}　{name[:26]}　　{model.timecode(start, owner.s)} 〜 {model.timecode(stop, owner.s)}"
        if owner.s["tracks"][lane]["lock"]:
            detail, available = lane+" はロックされています。", False
        elif any(c["at"]+a["at"] < stop and start < c["at"]+clip_masks.end(a) for a in clip_masks.parts(c)):
            detail, available = "既存のマスクと重なります。空き区間を範囲選択してください。", False
    dlg = QDialog(owner)
    dlg.setWindowTitle("未接続マスク")
    dlg.resize(585, 335)
    listing = QListWidget()
    for i, item in enumerate(items, 1):
        mask = item["mask"]
        listing.addItem(f'{i:02d}　{masks.MODES[mask["mode"]]}　／　{masks.SHAPES[mask["shape"]]}　　'
                        f'{item["length"]} f　　キー {len(mask["keys"])} 個')
    listing.setCurrentRow(0)
    fit = QCheckBox("接続先の長さに合わせてキーフレームの時刻を調整")
    fit.setChecked(True)
    fit.setEnabled(available)
    apply = button("ドッキング", dlg.accept, "primary")
    apply.setEnabled(available)
    dlg.setLayout(box(
        label("未接続マスク", "title"),
        label("未接続の間はプレビュー・書き出しに反映されません。作品と一緒に保存します。", "hint"),
        (listing, 1), label(detail, "tag"), fit,
        label("区間を指定する場合は、接続先を Shift ＋ ドラッグで選んでください。", "hint"),
        box(button("未接続から削除", lambda: dlg.done(2), "flat", "Ctrl+Z で元に戻せます"),
            1, button("キャンセル", dlg.reject), apply),
        vertical=True, margin=16, space=10))
    try:
        result = dlg.exec()
        key = items[listing.currentRow()]["id"]
        if result == 2:
            owner.change(lambda p: model.forget_mask(p, key))
        elif result and available:
            ident = c["id"]
            attached = []
            owner.change(lambda p: attached.append(model.dock_mask(p, ident, key, start, stop, fit.isChecked())))
            if attached:
                owner.selection_mode()
                owner.pick_mask(ident, attached[0])
                owner.seek(start)
                owner.note("マスクをドッキングしました。水色の帯をダブルクリックで編集できます。")
    finally:
        dlg.deleteLater()


class KeySlider(QSlider):
    def __init__(self, length):
        super().__init__(Qt.Orientation.Horizontal)
        self.setRange(0, length - 1)
        self.setTracking(False)
        self.setMinimumHeight(34)
        self.keys = []

    def key_x(self, frame):
        return 6 + round(frame / max(self.maximum(), 1) * (self.width() - 12))

    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as painter:
            painter.setPen(Qt.PenStyle.NoPen)
            for key in self.keys:
                x = self.key_x(key)
                painter.setBrush(QColor("#ffcc65" if self.value() == key else "#66beff"))
                painter.drawPolygon(
                    QPolygon([QPoint(x, 0), QPoint(x + 5, 5), QPoint(x, 10), QPoint(x - 5, 5)])
                )

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            x = event.position().x()
            if event.position().y() <= 12 and self.keys:
                key = min(self.keys, key=lambda f: abs(self.key_x(f) - x))
                if abs(self.key_x(key) - x) < 7:
                    self.setValue(key)
                    return
            if abs(self.key_x(self.value()) - x) > 6:
                self.setValue(round((x - 6) / max(1, self.width() - 12) * self.maximum()))
                return
        super().mousePressEvent(event)


def choices(names):
    combo = QComboBox()
    for key, name in names.items():
        combo.addItem(name, key)
    return combo


class MaskEditor(QDialog):
    def __init__(self, owner, clip, spec, n, back, source, warning=""):
        super().__init__(owner)
        self.clip, self.spec, self.sequence = clip, spec, owner.s
        self.title_mask = clip["track"] in captions.LANES
        if self.title_mask:
            source, self.left, self.top = source
            self.asset = dict(width=source.width(), height=source.height())
            name = captions.display(clip)["text"].replace("\n", "  ")[:36]
        else:
            self.asset = owner.p["assets"][clip["asset"]]
            name = Path(self.asset["file"]).name
        self.frame = n - clip["at"]
        self.mask = clip.get("visual", {}).get("mask")
        self.history, self.future = [], []
        self.syncing = False
        self.setWindowTitle(("字幕マスク" if self.title_mask else "マスク") + "　 — 　" + name)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setSizeGripEnabled(True)
        self.plan = preview.backdrop(owner.root, owner.p["assets"], owner.s, spec, clip)
        self.pool = preview.DecoderPool()
        self.finished.connect(self.pool.close)
        self.canvas = Canvas(self.asset, spec, geometry.defaults(), back, source)
        self.canvas.masking = self.canvas.cropping = True
        if self.title_mask:
            self.canvas.mask_template.update(mode="cutout")
        self.canvas.changed.connect(self.preview)
        self.canvas.committed.connect(self.commit_drag)
        self.result = Screen()
        self.result.setMinimumHeight(95)
        self.result.setMaximumHeight(192)
        self.size_label = label("", "time")
        self.time = label("", "time")
        self.mode = choices(masks.MODES)
        self.shape = choices(masks.SHAPES)
        self.strength = spin(24, 2, 200, 1, 0, " px")
        self.strength.setToolTip(("短辺 1080 px 基準の" if self.title_mask else "原本上の") +
                                 "モザイクのブロック幅、またはぼかしの強さ")
        self.strength.valueChanged.connect(self.change_options)
        self.opacity = spin(100, 0, 100, 1, 0, " %")
        self.opacity.valueChanged.connect(self.change_options)
        self.mode.currentIndexChanged.connect(self.change_options)
        self.shape.currentIndexChanged.connect(self.change_options)
        self.ease = choices(keyframes.MODES)
        self.ease.setToolTip("選んだキーから次のキーまでの動き方")
        self.ease.currentIndexChanged.connect(self.change_ease)
        self.slider = KeySlider(clip["length"])
        self.slider.valueChanged.connect(self.seek)
        self.position = spin(self.frame, 0, clip["length"] - 1, 1, 0, " f")
        self.position.setToolTip("クリップ先頭を 0 としたフレーム番号")
        self.position.valueChanged.connect(self.seek)
        self.prev_key = button("◀", lambda: self.jump(-1), "", "前のキー")
        self.next_key = button("▶", lambda: self.jump(1), "", "次のキー")
        self.key = button("", self.toggle_key)
        self.key.setMinimumWidth(110)
        self.clear_keys = button("動きを解除", self.freeze, "flat", "すべてのキーを消し、現在の範囲に固定")
        self.clear = button("マスクを解除", lambda: self.change(None), "flat")
        self.center = button("中央に作成", self.create)
        self.undo = button("元に戻す", self.step, "flat", "Ctrl+Z")
        self.redo = button("やり直し", lambda: self.step(True), "flat", "Ctrl+Shift+Z")
        QShortcut("Ctrl+Z", self, activated=self.step)
        QShortcut("Ctrl+Shift+Z", self, activated=lambda: self.step(True))
        self.hint = label("", "hint")
        self.hint.setWordWrap(True)
        self.hint.setMinimumHeight(48)
        self.apply_button = button("適用", self.accept, "primary")
        self.apply_button.setMinimumWidth(100)
        self.apply_button.setDefault(True)
        left = panel(
            box(
                label("字幕で範囲を指定" if self.title_mask else "原本で範囲を指定", "title"),
                1,
                self.undo,
                self.redo,
                button("全体表示", self.canvas.show_all, "flat", "マウスホイールで拡大・縮小"),
            ),
            (self.canvas, 1),
            box(label("枠内で移動　／　辺や角で伸縮　／　枠外で描き直し", "hint"), 1, self.size_label),
            self.slider,
            box(
                button("◀ 1 f", lambda: self.seek(self.frame - 1)),
                self.position,
                button("1 f ▶", lambda: self.seek(self.frame + 1)),
                1,
                self.prev_key,
                self.key,
                self.next_key,
            ),
            margin=11,
        )
        right = panel(
            label("字幕マスク" if self.title_mask else "マスク", "title"),
            box(label("効果"), (self.mode, 1)),
            box(label("形状"), (self.shape, 1)),
            box(label("強さ"), (self.strength, 1)),
            box(label("マスクの不透明度"), (self.opacity, 1)),
            box(self.center, 1, self.clear),
            label("位置と大きさのキーフレーム", "title"),
            self.hint,
            box((self.ease, 1), self.clear_keys),
            box(label("仕上がり", "title"), 1, label(clip["track"] + " と背面", "hint")),
            (self.result, 1),
            margin=14,
            space=10,
        )
        right.setFixedWidth(294)
        self.setLayout(
            box(
                box(label(clip["track"], "tag"), (label(name), 1), self.time),
                box((left, 1), right, space=8),
                box((label(warning, "hint"), 1), button("キャンセル", self.reject), self.apply_button),
                margin=14,
                space=10,
                vertical=True,
            )
        )
        area = owner.screen().availableGeometry()
        self.resize(min(1210, area.width() - 50), min(735, area.height() - 56))
        self.refresh()

    def seek(self, frame):
        if self.syncing or self.canvas.drag:
            return
        frame = max(0, min(self.clip["length"] - 1, frame))
        if self.frame != frame:
            n = self.clip["at"] + frame
            session = preview.Session(self.plan, n, n + 1)
            try:
                back = self.pool.picture(session, n)
                source = self.canvas.source if self.title_mask else self.pool.layer(session, n, self.clip)
            except Exception as exc:
                self.refresh()
                return error(self, exc)
            self.canvas.back, self.canvas.source = back, source
            self.frame = frame
        self.refresh()

    def change(self, value):
        if value != self.mask:
            self.history = self.history[-79:] + [(self.frame, self.mask)]
            self.future.clear()
            self.mask = value
        self.refresh()

    def step(self, redo=False):
        source, dest = (self.future, self.history) if redo else (self.history, self.future)
        if source and not self.canvas.drag:
            dest.append((self.frame, self.mask))
            frame, self.mask = source.pop()
            self.seek(frame)

    def create(self):
        self.change(self.canvas.mask_template)

    def commit_drag(self, previous):
        value = self.canvas.visual.get("mask")
        if value and self.canvas.visual != previous:
            if value["keys"]:
                value = masks.edit(value, self.frame, value["rect"])
            self.change(value)

    def change_options(self):
        if self.syncing:
            return
        options = dict(
            mode=self.mode.currentData(), shape=self.shape.currentData(), strength=self.strength.value()
        )
        if self.opacity.value() != 100:
            options["opacity"] = self.opacity.value()
        self.canvas.mask_template = dict(masks.defaults(), **options)
        self.strength.setEnabled(options["mode"] != "cutout")
        if self.mask:
            value = dict(self.mask, **options)
            if "opacity" not in options:
                value.pop("opacity", None)
            self.change(value)

    def jump(self, direction):
        keys = [t for t in self.slider.keys if (t - self.frame) * direction > 0]
        if keys:
            self.seek(min(keys) if direction > 0 else max(keys))

    def change_ease(self):
        if not self.syncing and self.mask and self.frame in self.slider.keys:
            self.change(masks.edit(self.mask, self.frame, ease=self.ease.currentData()))

    def toggle_key(self):
        if self.mask:
            self.change(masks.edit(self.mask, self.frame, remove=self.frame in self.slider.keys))

    def freeze(self):
        if self.mask:
            self.change(masks.edit(self.mask, self.frame, clear=True))

    def refresh(self):
        self.syncing = True
        current = masks.at(self.mask, self.frame) if self.mask else None
        self.canvas.visual = dict(geometry.defaults(), mask=current)
        if current:
            self.canvas.mask_template = dict(current, rect=masks.defaults()["rect"], keys=[])
        options = current or self.canvas.mask_template
        self.mode.setCurrentIndex(self.mode.findData(options["mode"]))
        self.shape.setCurrentIndex(self.shape.findData(options["shape"]))
        self.strength.setValue(options["strength"])
        self.opacity.setValue(options.get("opacity", 100))
        self.strength.setEnabled(options["mode"] != "cutout")
        self.center.setEnabled(not current)
        self.clear.setEnabled(bool(current))
        self.undo.setEnabled(bool(self.history))
        self.redo.setEnabled(bool(self.future))
        self.slider.setValue(self.frame)
        self.position.setValue(self.frame)
        self.time.setText(model.timecode(self.clip["at"] + self.frame, self.sequence))
        points = options["keys"]
        self.slider.keys = [p["frame"] for p in points if 0 <= p["frame"] < self.clip["length"]]
        self.slider.update()
        self.prev_key.setEnabled(any(t < self.frame for t in self.slider.keys))
        self.next_key.setEnabled(any(t > self.frame for t in self.slider.keys))
        on_key = self.frame in self.slider.keys
        self.key.setText("◆ キーを削除" if on_key else "◇ キーを追加")
        self.key.setEnabled(bool(current))
        self.clear_keys.setEnabled(bool(points))
        self.ease.setEnabled(on_key)
        mode = keyframes.segment(points, self.frame)[0]["ease"] if points else "linear"
        self.ease.setCurrentIndex(self.ease.findData(mode))
        self.hint.setText(
            "別の時刻で枠を動かすとキーが追加されます。◆ から次のキーまでの動き方を選べます。"
            if points
            else "現在は固定です。動かすには「◇ キーを追加」を押し、別の時刻で枠を調整します。"
            if current
            else ("字幕" if self.title_mask else "原本") + "をドラッグして範囲を囲むか、「中央に作成」を押してください。"
        )
        self.syncing = False
        self.preview()

    def preview(self):
        c = self.canvas
        mask = c.visual.get("mask")
        self.apply_button.setEnabled(bool(mask or self.clip.get("visual", {}).get("mask")))
        if mask:
            x, y, w, h = c.source_box(c.visual)
            self.size_label.setText(f"{x}, {y}   {w} × {h} px")
        else:
            self.size_label.setText("")
        try:
            if self.title_mask:
                c.mask_image = captions.masked_image(c.source, mask, self.spec["width"], self.spec["height"])
            else:
                c.mask_image = masks.apply(c.source, mask)
        except Exception as exc:
            self.apply_button.setEnabled(False)
            self.hint.setText("マスクを描画できません。 " + str(exc))
            return
        c.update()
        if self.title_mask:
            image = masks.faded(c.mask_image, self.clip.get("opacity", 100))
            self.result.put(captions.composite(c.back, (image, self.left, self.top)))
            return
        visual = keyframes.visual(self.clip, self.clip["at"] + self.frame)
        image = QImage(c.back)
        with QPainter(image) as painter:
            preview.overlay(painter, c.mask_image, self.asset, self.spec, visual, masked=True,
                            opacity=self.clip.get("opacity", 100))
        self.result.put(image)
