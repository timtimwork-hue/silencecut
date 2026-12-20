"""1枚の映像上で字幕の位置と書体を確認しながら編集する。"""

from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QListWidget,
    QListWidgetItem,
    QSizePolicy,
    QWidget,
)

from . import caption_actions, clip_masks, captions, fonts
from . import model as m
from .caption_text import CaptionText
from .widgets import box, button, error, label, panel, spin


class SubtitlePanel(QWidget):
    """字幕一覧の選択とタイムラインを同期する。"""

    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.sequence = None
        self.list = QListWidget()
        self.list.setMinimumHeight(68)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.itemClicked.connect(self.select_title)
        self.list.itemDoubleClicked.connect(self.edit_title)
        self.count = label("", "hint")
        self.face = label("", "tag")
        self.path = label("", "hint")
        self.path.setWordWrap(True)
        self.path.setMaximumHeight(46)
        self.path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.edit = button("選択した字幕を編集", self.edit_title, "primary")
        self.mask = button("マスク", lambda: owner.adjust(mask=True), "", "選択した字幕だけにマスクを適用・編集")
        self.setLayout(
            box(
                box(label("字幕一覧", "title"), 1, self.count),
                (self.list, 1),
                box(label("使用フォント", "hint"), 1, label("assets.yml", "hint")),
                self.face,
                self.path,
                box((self.edit, 1), self.mask),
                button("字幕再編", lambda: owner.caption_tool("actions"), "",
                       "保存済みの外部辞書を読み込み、適用前に確認します"),
                box(button("自動字幕", owner.auto_captions), button("原文・カット", owner.transcript_view)),
                vertical=True,
                margin=8,
                space=7,
            )
        )

    def bind(self, s, c):
        if s is not self.sequence:
            self.sequence = s
            self.list.clear()
            self.by_id = {}
            for clip in sorted((x for x in s["clips"] if x["track"] in captions.LANES), key=lambda x: x["at"]):
                text = captions.display(clip)["text"]
                timing = m.timecode(clip["at"], s) + "  –  " + m.timecode(m.end(clip), s)
                item = QListWidgetItem(clip["track"] + "　" + timing + "\n" + text.replace("\n", "  "))
                item.setToolTip(text)
                item.setData(Qt.ItemDataRole.UserRole, clip["id"])
                self.list.addItem(item)
                self.by_id[clip["id"]] = self.list.count() - 1
            self.count.setText(f"{self.list.count()} 件")
        self.list.setCurrentRow(self.by_id.get(c["id"], -1) if c else -1)
        self.edit.setEnabled(bool(c))
        self.mask.setEnabled(bool(c))
        if c:
            face = c["caption"]["font"]
            name = face["family"] + "   /   " + face["style"]
            if not self.owner.font_bank.available(face):
                name = "未照合　" + name
            self.face.setText(name)
            self.path.setText(face.get("file", "Windows にインストール済み"))
        else:
            self.face.setText("字幕を選択してください")
            self.path.setText("T キーで字幕を追加・編集できます。")
        self.face.setToolTip(self.face.text())
        self.path.setToolTip(self.path.text())

    def select_title(self, item):
        ident = item.data(Qt.ItemDataRole.UserRole)
        self.owner.timeline.clear_range()
        self.owner.pick([ident], False)
        self.owner.seek(m.clip(self.sequence, ident)["at"])

    def edit_title(self, item=None):
        item = item or self.list.currentItem()
        if item:
            self.owner.subtitle(item.data(Qt.ItemDataRole.UserRole))


class CaptionStage(QWidget):
    moved = Signal(float, float)

    def __init__(self, background):
        super().__init__()
        self.background = background
        self.layer = None
        self.drag = None
        self.setMinimumSize(360, 216)
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.setToolTip("字幕をドラッグして移動。映像の中をクリックして配置。")

    def frame(self):
        w, h = self.background.width(), self.background.height()
        ratio = min((self.width() - 12) / w, (self.height() - 12) / h)
        return QRectF((self.width() - w * ratio) / 2, (self.height() - h * ratio) / 2, w * ratio, h * ratio)

    def bounds(self):
        if not self.layer:
            return QRectF()
        img, x, y = self.layer
        r = self.frame()
        ratio = r.width() / self.background.width()
        return QRectF(r.x() + x * ratio, r.y() + y * ratio, img.width() * ratio, img.height() * ratio)

    def paintEvent(self, e):
        with QPainter(self) as p:
            p.fillRect(self.rect(), QColor("#111214"))
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            r = self.frame()
            p.drawImage(r, self.background)
            if self.layer:
                p.drawImage(self.bounds(), self.layer[0])
            if self.drag is not None:
                p.setPen(QPen(QColor("#febc7a"), 1, Qt.PenStyle.DashLine))
                p.drawRect(self.bounds())
                p.drawLine(QPointF(r.center().x(), r.top()), QPointF(r.center().x(), r.bottom()))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.frame().contains(event.position()):
            b = self.bounds()
            self.drag = event.position() - b.center() if b.contains(event.position()) else QPointF()
            self.mouseMoveEvent(event)

    def mouseMoveEvent(self, event):
        if self.drag is not None:
            p = event.position() - self.drag
            r = self.frame()
            x = 100 * (p.x() - r.x()) / r.width()
            y = 100 * (p.y() - r.y()) / r.height()
            self.moved.emit(50 if abs(x - 50) < 1.2 else max(0, min(100, x)), max(0, min(100, y)))
            self.update()

    def mouseReleaseEvent(self, event):
        if self.drag is not None:
            self.mouseMoveEvent(event)
            self.drag = None
            self.update()


def combo():
    item = QComboBox()
    item.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    item.setMinimumContentsLength(5)
    item.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    item.setMaxVisibleItems(15)
    return item


class SubtitleEditor(QDialog):
    def __init__(self, owner, settings, at, stop, background, ident=None, lane="T1"):
        super().__init__(owner)
        self.setWindowTitle("字幕を編集" if ident else "字幕を追加")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setSizeGripEnabled(True)
        self.bank = owner.font_bank
        self.sequence = owner.s
        self.ident = ident
        self.original = m.clip(self.sequence, ident) if ident else None
        self.head = getattr(owner, "head", at)
        self.lane = lane
        self.sync = True
        self.settings = deepcopy(settings)
        self.stage = CaptionStage(background)
        self.stage.moved.connect(self.place)
        self.text = CaptionText(settings)
        self.count = label("", "hint")
        self.family = combo()
        self.face_style = combo()
        self.font_file = label("", "hint")
        self.font_file.setWordWrap(True)
        self.font_file.setMaximumHeight(40)
        self.font_file.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.folder_button = button(
            "フォルダ読込", self.pick_folder, "", "フォルダの中にあるフォントを一覧に追加"
        )
        self.file_button = button(
            "フォント追加…", self.pick_files, "", "TTF / OTF / TTC / OTC または別プロジェクトの assets.yml"
        )
        self.family.currentIndexChanged.connect(self.family_changed)
        self.face_style.currentIndexChanged.connect(self.refresh)
        self.size_field = spin(settings["size"], 12, 220, 1, 0, " px")
        self.size_field.setToolTip("個別に指定していない文字のサイズ。短辺 1080 px 換算。")
        self.selection_size = spin(settings["size"], 12, 220, 1, 0, " px")
        self.selection_size.setFixedWidth(92)
        self.selection_size.setToolTip("本文で選んだ文字だけに適用。短辺 1080 px 換算。")
        self.selection_size.valueChanged.connect(self.text.resize_selection)
        self.reset_size = button(
            "標準に戻す",
            self.text.reset_sizes,
            "",
            "選択中の文字を基本サイズに戻す。選択がなければ全文が対象。",
        )
        self.text.selectionChanged.connect(self.sync_selection)
        self.undo_text = button("↶", self.text.undo, "flat", "本文・選択書式を元に戻す（Ctrl＋Z）")
        self.redo_text = button("↷", self.text.redo, "flat", "本文・選択書式をやり直す（Ctrl＋Y）")
        self.undo_text.setEnabled(False)
        self.redo_text.setEnabled(False)
        self.text.undoAvailable.connect(self.undo_text.setEnabled)
        self.text.redoAvailable.connect(self.redo_text.setEnabled)
        self.edge = spin(settings["outline"], 0, 20, 1, 0, " px")
        self.last_edge = settings["outline"] or 4
        self.edge_toggle = QCheckBox("エッジ（縁取り）")
        self.edge_toggle.setChecked(bool(settings["outline"]))
        self.edge_toggle.toggled.connect(lambda on: self.edge.setValue(self.last_edge if on else 0))
        self.edge.setToolTip("文字の外側の線幅。0 px でエッジを非表示にします。")
        self.edge_colour = button("エッジ色", lambda: self.pick_color(True))
        self.colour = button("文字色", self.pick_color)
        self.colour.setToolTip("選択した文字だけに適用。選択がなければ字幕全体を同じ色にします。")
        self.box = QCheckBox("背景をつける")
        self.box.setChecked(settings["box"])
        self.align = combo()
        self.align.addItems(["左揃え", "中央揃え", "右揃え"])
        self.align.setCurrentIndex(["left", "center", "right"].index(settings["align"]))
        self.x = spin(settings["x"], 0, 100, 0.5, 1, " %")
        self.y = spin(settings["y"], 0, 100, 0.5, 1, " %")
        self.start = spin(at, 0, 2147483600, 1, 0, " f")
        self.stop = spin(stop, 1, 2147483600, 1, 0, " f")
        self.time = label("", "time")
        self.status = label("", "hint")
        self.status.setWordWrap(True)
        self.apply_button = button("適用" if ident else "字幕を追加", self.accept, "primary")
        self.next_button = button("確定して次へ", self.next_caption, "", "終了位置から次の字幕を入力")
        self.advance = False
        self.apply_button.setMinimumWidth(110)
        QShortcut("Ctrl+Return", self, activated=self.accept)
        for spinbox in (self.start, self.stop, self.size_field, self.edge, self.x, self.y):
            spinbox.valueChanged.connect(self.refresh)
        self.text.textChanged.connect(self.refresh)
        self.box.toggled.connect(self.refresh)
        self.align.currentIndexChanged.connect(self.refresh)
        left = panel(
            box(label(lane + "　字幕", "tag"), label("映像上でドラッグして配置", "hint"), 1, self.time),
            (self.stage, 1),
            box(label("字幕テキスト", "title"), self.undo_text, self.redo_text, 1, self.count),
            self.text,
            box(
                label("選択サイズ"),
                self.selection_size,
                self.reset_size,
                1,
                label("文字を選んでサイズ・文字色を変更", "hint"),
            ),
            box(
                label("開始"),
                (self.start, 1),
                label("終了"),
                (self.stop, 1),
                label("終了フレームは含まない", "hint"),
            ),
            margin=13,
            space=10,
        )
        right = panel(
            box(
                label("フォント", "title"),
                1,
                button("再読込", self.rescan, "flat", "保存先の fonts/ を再読込"),
            ),
            self.family,
            self.face_style,
            box((self.file_button, 1), (self.folder_button, 1)),
            self.font_file,
            label("使用したファイルは保存時に fonts/ へコピー", "hint"),
            box(label("スタイル", "title"), 1, self.box),
            box(label("基本サイズ"), (self.size_field, 1)),
            box(self.edge_toggle, (self.edge, 1)),
            box((self.colour, 1), (self.edge_colour, 1)),
            self.align,
            box(
                label("配置", "title"),
                1,
                button("上", lambda: self.place(50, 13)),
                button("中央", lambda: self.place(50, 50)),
                button("下", lambda: self.place(50, 87)),
            ),
            box(label("X"), (self.x, 1), label("Y"), (self.y, 1)),
            1,
            margin=15,
            space=9,
        )
        right.setFixedWidth(326)
        self.setLayout(
            box(
                box((left, 1), right, space=8),
                box(
                    (self.status, 1), button("キャンセル", self.reject), self.next_button, self.apply_button
                ),
                vertical=True,
                margin=12,
                space=11,
            )
        )
        area = owner.screen().availableGeometry()
        self.resize(min(1180, area.width() - 50), min(695, area.height() - 60))
        self.populate(settings["font"])
        self.text.setFocus()

    def sync_selection(self):
        if self.sync:
            return
        base = self.size_field.value()
        sizes = self.text.selection_sizes(base)
        length = len(self.text.textCursor().selectedText().replace("\u2029", ""))
        message = f"{length} 文字を選択" if sizes else f"{len(self.text.toPlainText())} 文字"
        if len(sizes) > 1:
            message += "　サイズ混在"
        self.count.setText(message)
        self.selection_size.setEnabled(bool(sizes))
        with QSignalBlocker(self.selection_size):
            self.selection_size.setValue(next(iter(sizes)) if len(sizes) == 1 else base)
        self.reset_size.setText("選択を標準に" if sizes else "全体を標準に")
        self.reset_size.setEnabled(bool(self.settings.get("size_ranges")))
        colors = self.text.selection_values("color", self.settings["color"])
        self.selected_color = next(iter(colors)) if len(colors) == 1 else self.settings["color"]
        if len(colors) > 1:
            self.colour.setStyleSheet("")
            self.colour.setText("選択色  混在")
        else:
            self.swatch(self.colour, "選択色" if colors else "文字色", self.selected_color)

    @staticmethod
    def swatch(widget, name, value):
        color = QColor(value)
        ink = "#17181a" if color.lightness() > 135 else "white"
        widget.setStyleSheet(
            f"QPushButton:enabled {{background:{color.name()};color:{ink};border:1px solid #707277;}}"
        )
        widget.setText(name + "  " + color.name().upper())

    def populate(self, preferred):
        self.sync = True
        self.family.clear()
        self.options = []
        groups = {}
        for f in self.bank.faces:
            groups.setdefault((f["family"], f["file"]), []).append(f)
        index = -1
        for (family, file), faces in sorted(groups.items()):
            if any(self.bank.same_face(f, preferred) for f in faces):
                index = len(self.options)
            suffix = "  /  " + Path(file).name if sum(key[0] == family for key in groups) > 1 else ""
            self.family.addItem(f"［追加］ {family}" + suffix)
            self.options.append((family, faces))
        for name in self.bank.system:
            if preferred["source"] == "system" and preferred["family"] == name:
                index = len(self.options)
            self.family.addItem(name)
            self.options.append((name, None))
        if index < 0 or not self.bank.available(preferred):
            index = len(self.options)
            self.options.append((preferred["family"], [preferred]))
            self.family.addItem("［未照合］ " + preferred["family"])
        self.family.setCurrentIndex(index)
        self.sync = False
        self.family_changed(index, preferred["style"])

    def family_changed(self, index, style=None):
        if self.sync or index < 0:
            return
        self.sync = True
        name, faces = self.options[index]
        self.styles = faces or [fonts.system_font(name, s) for s in self.bank.system_styles.get(name, [])]
        previous = style or self.face_style.currentText()
        self.face_style.clear()
        self.face_style.addItems([f["style"] for f in self.styles])
        ix = self.face_style.findText(previous)
        self.face_style.setCurrentIndex(ix if ix >= 0 else max(0, self.face_style.findText("Regular")))
        self.sync = False
        self.refresh()

    def place(self, x, y):
        self.sync = True
        self.x.setValue(x)
        self.y.setValue(y)
        self.sync = False
        self.refresh()

    def pick_color(self, edge=False):
        key = "outline_color" if edge else "color"
        selection = self.text.textCursor().hasSelection()
        c = QColorDialog.getColor(
            QColor(self.settings.get(key, captions.OUTLINE_COLOR) if edge else self.selected_color),
            self,
            "エッジの色" if edge else "選択した文字の色" if selection else "字幕全体の文字色",
        )
        if c.isValid():
            if not edge and selection:
                self.text.style_selection("color", c.name() if c.name() != self.settings["color"].lower() else None)
            elif edge and c.name() == captions.OUTLINE_COLOR:
                self.settings.pop(key, None)
            else:
                self.settings[key] = c.name()
                if not edge and self.settings.get("color_ranges"):
                    self.text.style_selection("color", None)
            self.refresh()

    def pick_files(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "字幕フォントまたは素材一覧を選択",
            str(self.bank.folder or ""),
            "フォント・素材一覧 (*.ttf *.otf *.ttc *.otc *.yml *.yaml)",
        )
        if paths:
            self.add_paths(paths)

    def add_paths(self, paths):
        found, errors = [], []
        for path in paths:
            try:
                if Path(path).suffix.lower() in (".yml", ".yaml"):
                    found.extend(self.bank.read_list(path))
                else:
                    found.extend(self.bank.register(path))
            except Exception as exc:
                errors.append(str(exc))
        self.imported(found, errors)

    def pick_folder(self):
        path = QFileDialog.getExistingDirectory(
            self, "フォントを含むフォルダを選択", str(self.bank.folder or "")
        )
        if path:
            self.imported(*self.bank.scan(path))

    def rescan(self):
        if not self.bank.folder:
            return self.pick_folder()
        self.imported(*self.bank.scan(self.bank.folder / "fonts"), preserve=True)

    def imported(self, found, errors, preserve=False):
        if found:
            choice = next(
                (f for f in found if f["family"] == found[0]["family"] and f["style"] == "Regular"),
                found[0],
            )
            self.populate(self.settings["font"] if preserve else choice)
        if errors:
            error(self, "\n".join(errors[:5]))
        elif not found:
            error(self, "読み込めるフォントが見つかりませんでした。")
        else:
            self.status.setText(f"{len(found)} 書体を読み込みました。")

    def refresh(self, *args):
        if self.sync or self.face_style.currentIndex() < 0:
            return
        face = self.styles[self.face_style.currentIndex()]
        text = self.text.toPlainText()
        self.settings.update(
            text=text,
            font=face,
            x=self.x.value(),
            y=self.y.value(),
            size=self.size_field.value(),
            outline=self.edge.value(),
            align=["left", "center", "right"][self.align.currentIndex()],
            box=self.box.isChecked(),
        )
        self.text.set_base(self.size_field.value())
        for key in ("size", "color"):
            if text.strip() and (ranges := self.text.ranges(key)):
                self.settings[key + "_ranges"] = ranges
            else:
                self.settings.pop(key + "_ranges", None)
        self.sync_selection()
        self.font_file.setText(face.get("file", "Windows のフォントを使用"))
        self.font_file.setToolTip(self.font_file.text())
        if self.edge.value():
            self.last_edge = self.edge.value()
        with QSignalBlocker(self.edge_toggle):
            self.edge_toggle.setChecked(bool(self.edge.value()))
        self.edge_colour.setEnabled(bool(self.edge.value()))
        self.swatch(self.edge_colour, "エッジ色", self.settings.get("outline_color", captions.OUTLINE_COLOR))
        at, stop = self.start.value(), self.stop.value()
        self.time.setText(m.timecode(at, self.sequence) + " – " + m.timecode(stop, self.sequence))
        reason = ""
        try:
            b = self.stage.background
            current = dict(self.settings, text=text if text.strip() else "字幕を入力してください")
            shown = dict(caption=current, at=at, length=stop-at)
            if self.original and text.strip() and stop > at:
                caption_actions.remap(shown, self.original, text)
                shown["opacity"] = self.original.get("opacity", 100)
                if self.original.get("masks"):
                    shown["id"] = self.ident
                    shown["track"] = self.original["track"]
                    offset = 0 if stop-at == self.original["length"] else at-self.original["at"]
                    clip_masks.retain(shown, self.original, offset)
            self.stage.layer = captions.Layer(shown, b.width(), b.height()).at(max(at, min(stop-1, self.head)))
        except ValueError as exc:
            reason = str(exc)
            self.stage.layer = None
        self.stage.update()
        if not self.bank.available(face):
            reason = "フォントを照合できません。ファイルを追加するか、別の書体を選んでください。"
        elif stop <= at:
            reason = "終了位置は開始位置より後に設定してください。"
        elif any(
            c["track"] == self.lane and c["id"] != self.ident and c["at"] < stop and m.end(c) > at
            for c in self.sequence["clips"]
        ):
            reason = "他の字幕と重なります。開始・終了位置を調整してください。"
        hint = "Enter で改行　／　Ctrl＋Enter で確定"
        if self.original and self.original.get("actions"):
            hint = "原文を編集中です。辞書の効果はプレビューに反映します。"
        self.status.setText(reason or hint)
        ok = bool(text.strip()) and not reason
        self.apply_button.setEnabled(ok)
        self.next_button.setEnabled(ok and stop < m.length(self.sequence))

    def next_caption(self):
        self.advance = True
        self.accept()

    def accept(self):
        # Enter を押さず直接「適用」を押した数値も、フォーカスの移動に依存せず確定する。
        for field in (
            self.selection_size,
            self.start,
            self.stop,
            self.size_field,
            self.edge,
            self.x,
            self.y,
        ):
            if field.lineEdit().isModified():
                field.interpretText()
        self.refresh()
        if self.apply_button.isEnabled():
            super().accept()
