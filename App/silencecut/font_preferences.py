"""Windows ユーザー別の字幕フォント。作品には従来の fonts/ 参照だけを保存する。"""

import json
import os
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QComboBox, QDialog, QFileDialog, QLineEdit, QListWidget

from . import captions, fonts, storage
from .widgets import box, button, error, label, panel


class FontLibrary:
    def __init__(self, bank, root=None):
        self.bank = bank
        self.root = Path(root) if root else Path(os.getenv("LOCALAPPDATA", Path.home())) / "SilenceCut-Manual"
        self.directory = self.root / "fonts"
        self.pref = self.root / "default-font.json"
        self.reload()

    def reload(self):
        self.installed = {}
        self.default = None
        self.errors = []
        if self.directory.is_dir():
            try:
                for file in sorted(self.directory.iterdir()):
                    if file.suffix.lower() not in fonts.EXTENSIONS or not file.is_file():
                        continue
                    if file.resolve().parent != self.directory.resolve():
                        continue
                    try:
                        faces = self.bank.register(file)
                        self.installed[faces[0]["sha256"]] = file
                    except (ValueError, OSError) as exc:
                        self.errors.append(str(exc))
            except OSError as exc:
                self.errors.append(str(exc))
        if self.pref.is_file():
            try:
                saved = json.loads(self.pref.read_text(encoding="utf-8"))
                self.default = self.resolve(saved)
            except (ValueError, OSError) as exc:
                self.errors.append(f"既定のフォントを確認してください。{exc}")

    def resolve(self, face):
        if face is None:
            return None
        fonts.validate(face)
        if face["source"] == "system" and self.bank.available(face):
            return dict(face)
        if face.get("sha256") in self.installed:
            for f in self.bank.faces:
                if self.bank.same_face(face, f):
                    return dict(f)
        raise ValueError(f"{face['family']} の {face['style']} が見つかりません。")

    def save(self, face):
        value = self.resolve(face)
        self.root.mkdir(parents=True, exist_ok=True)
        storage.atomic(self.pref, json.dumps(value, ensure_ascii=False, indent=2) + "\n")
        self.default = value

    def install(self, path):
        """内容が同じファイルは1つだけ登録。元ファイルは変更しない。"""
        path = Path(path)
        faces = self.bank.register(path)
        sha = faces[0]["sha256"]
        if sha not in self.installed or not self.installed[sha].is_file():
            self.directory.mkdir(parents=True, exist_ok=True)
            stem = path.stem.removesuffix("-" + sha[:12])[:72]
            dest = self.directory / f"{stem}-{sha[:12]}{path.suffix.lower()}"
            if dest.exists():
                if fonts.digest(dest.read_bytes()) != sha:
                    raise ValueError(f"{dest.name} は別の内容です。別名を使用してください。")
            else:
                with dest.open("xb") as file:
                    file.write(self.bank.data[sha])
            self.installed[sha] = dest
        return faces


def new_style(library, lane, prior=None):
    style = captions.next_style(prior["caption"]) if prior else captions.defaults()
    if not prior:
        style["y"] = {"T1": 87, "T2": 13, "T3": 68}[lane]
    if library.default:
        style["font"] = dict(library.default)
    return style


class FontPreferences(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.setWindowTitle("環境設定　／　字幕フォント")
        self.resize(835, 510)
        self.library = owner.font_library
        self.search = QLineEdit()
        self.search.setPlaceholderText("フォント名で検索")
        self.search.setClearButtonEnabled(True)
        self.list = QListWidget()
        self.list.setMinimumWidth(245)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setAlternatingRowColors(True)
        self.style_box = QComboBox()
        self.style_box.setMinimumContentsLength(6)
        self.style_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.name = label("", "tag")
        self.sample = QLineEdit("字幕のプレビュー　Aa 123")
        self.sample.setMaxLength(60)
        self.preview = label()
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setFixedHeight(136)
        self.preview.setStyleSheet("background:#16191e;border:1px solid #383e44;border-radius:5px")
        self.path = label("", "hint")
        self.path.setWordWrap(True)
        self.path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.path.setMaximumHeight(62)
        self.status = label("", "hint")
        self.status.setWordWrap(True)
        self.status.setMaximumHeight(60)
        self.add_button = button(
            "＋ フォントをインストール…", self.install, "", "TTF / OTF / TTC / OTC を複数選択できます"
        )
        self.save_button = button("設定を保存", self.accept, "primary")
        self.restore = button("標準に戻す", lambda: self.populate(None), "flat")
        intro = label("新しく作る字幕と自動字幕に使用します。作成済みの字幕はそのまま残ります。", "hint")
        intro.setWordWrap(True)
        left = panel(self.search, (self.list, 1), self.add_button, margin=9)
        right = panel(
            label("既定の字幕フォント", "title"),
            intro,
            self.name,
            box(label("書体"), (self.style_box, 1)),
            self.preview,
            self.sample,
            self.path,
            1,
            self.status,
            margin=12,
            space=9,
        )
        self.setLayout(
            box(
                box(label("字幕フォント", "title"), 1, self.restore),
                box((left, 2), (right, 3), space=10),
                box(
                    label("追加したフォントはこのPCの SilenceCut 専用です。", "hint"),
                    1,
                    button("キャンセル", self.reject),
                    self.save_button,
                ),
                margin=15,
                vertical=True,
                space=10,
            )
        )
        self.list.currentRowChanged.connect(self.select)
        self.search.textChanged.connect(self.filter_list)
        self.style_box.currentIndexChanged.connect(self.refresh)
        self.sample.textChanged.connect(self.refresh)
        self.populate(self.library.default)
        if self.library.errors:
            self.status.setText(self.library.errors[0])

    def populate(self, face):
        bank = self.library.bank
        self.search.clear()
        groups = {}
        for f in bank.faces:
            if f["sha256"] in self.library.installed:
                groups.setdefault((f["family"], f["sha256"]), []).append(f)
        self.groups = [("標準設定を使用", [None])]
        for (family, sha), options in sorted(groups.items()):
            duplicates = sum(name == family for name, _ in groups) > 1
            suffix = "  " + self.library.installed[sha].name if duplicates else ""
            self.groups.append(("［追加］" + family + suffix, options))
        for family in bank.system:
            options = [fonts.system_font(family, s) for s in bank.system_styles[family]]
            if options:
                self.groups.append((family, options))
        row = 0
        with QSignalBlocker(self.list):
            self.list.clear()
            for i, (name, options) in enumerate(self.groups):
                self.list.addItem(name)
                self.list.item(i).setToolTip(name)
                if face and any(f and bank.same_face(face, f) for f in options):
                    row = i
            self.list.setCurrentRow(row)
            self.list.scrollToItem(self.list.item(row))
        self.select(row, face["style"] if face else None)

    def filter_list(self, text):
        first = None
        for i, (name, _) in enumerate(self.groups):
            match = text.strip().casefold() in name.casefold()
            self.list.item(i).setHidden(not match)
            if match and first is None:
                first = i
        if first is None:
            self.list.setCurrentRow(-1)
        elif not self.list.currentItem() or self.list.currentItem().isHidden():
            self.list.setCurrentRow(first)

    def select(self, row, style=None):
        with QSignalBlocker(self.style_box):
            self.style_box.clear()
            if row >= 0:
                for f in self.groups[row][1]:
                    self.style_box.addItem(f["style"] if f else "自動", f)
                index = self.style_box.findText(style or "Regular")
                self.style_box.setCurrentIndex(max(index, 0))
        self.style_box.setEnabled(row > 0)
        self.refresh()

    def refresh(self, *_):
        self.preview.clear()
        self.status.clear()
        self.save_button.setEnabled(False)
        if self.list.currentRow() < 0:
            self.name.setText("該当するフォントがありません")
            self.path.clear()
            return
        face = self.style_box.currentData()
        current = face or captions.defaults()["font"]
        self.name.setText(current["family"] + "   /   " + current["style"])
        if not face:
            self.path.setText(
                "手入力では直前の字幕の書体を引き継ぎます。最初の字幕と自動字幕には標準書体を使います。"
            )
        elif face["source"] == "system":
            self.path.setText("Windows のインストール済みフォント。作品には書体名を記録します。")
        else:
            self.path.setText(str(self.library.installed[face["sha256"]]))
        self.path.setToolTip(self.path.text())
        try:
            style = dict(
                captions.defaults(),
                font=current,
                text=self.sample.text().strip() or "日本語 Aa",
                size=75,
                box=False,
            )
            img, _, _ = captions.paint(style, 1080, 540)
            self.preview.setPixmap(
                QPixmap.fromImage(img).scaled(
                    392, 126, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                )
            )
            self.save_button.setEnabled(True)
        except (ValueError, RuntimeError) as exc:
            self.status.setText(str(exc))

    def install(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "字幕フォントを追加", "", "フォント (*.ttf *.otf *.ttc *.otc)"
        )
        if not paths:
            return
        added = []
        errors = []
        for path in paths:
            try:
                added.append(self.library.install(path)[0])
            except (OSError, ValueError) as exc:
                errors.append(str(exc))
        if added:
            self.populate(added[0])
            self.status.setText(
                "登録済み。既定にするには「設定を保存」を押してください。使用したファイルは作品の fonts に保存します。"
            )
        if errors:
            error(self, "\n".join(errors[:5]))

    def accept(self):
        if self.save_button.isEnabled():
            try:
                self.library.save(self.style_box.currentData())
            except (OSError, ValueError) as exc:
                return error(self, exc)
            super().accept()
