import shutil
from copy import deepcopy
from pathlib import Path, PureWindowsPath

from PySide6.QtCore import QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHeaderView,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from . import render
from .model import active, assemble, clip, group, length, rate, sec, timecode, unlocked
from .playback import LiveMonitor
from .timeline import wave
from .widgets import Screen, Worker, box, button, error, label, panel, spin

USER = Qt.ItemDataRole.UserRole
CHECKED = Qt.CheckState.Checked


def controls(dialog, ok="確定"):
    return box(1, button("キャンセル", dialog.reject), button(ok, dialog.accept, "primary"))


def available_project_folder(path):
    """新規保存には未作成の場所、空の場所、または fonts/ だけの場所を使う。"""
    if path.is_symlink() or path.is_junction():
        return False
    return not path.exists() or (
        path.is_dir() and all(item.name == "fonts" and item.is_dir() for item in path.iterdir())
    )


class SaveProject(QDialog):
    """インストール先のプロジェクトフォルダ内に作品ごとの保存先を作る。"""

    def __init__(self, owner, directory):
        super().__init__(owner)
        self.setWindowTitle("プロジェクトを別名で保存" if owner.folder else "プロジェクトを保存")
        self.setMinimumWidth(490)
        self.directory = directory
        self.folder = None
        base = owner.folder.name + " のコピー" if owner.folder else "新規プロジェクト"
        name = base
        i = 2
        while (directory / name).exists():
            name = f"{base} {i}"
            i += 1
        self.name = QLineEdit(name)
        self.name.setMaxLength(255)
        self.name.setAccessibleName("プロジェクト名")
        self.name.textChanged.connect(self.validate)
        self.location = QLineEdit()
        self.location.setReadOnly(True)
        self.location.setAccessibleName("保存先")
        self.hint = label("", "hint")
        self.change_button = button("親フォルダを変更…", self.change_directory, "flat")
        self.save_button = button("保存", self.accept, "primary")
        self.save_button.setDefault(True)
        self.setLayout(
            box(
                box(label("プロジェクト名", "title"), 1),
                self.name,
                box(label("保存先"), 1, self.change_button),
                self.location,
                self.hint,
                box(1, button("キャンセル", self.reject), self.save_button),
                vertical=True,
                margin=16,
                space=10,
            )
        )
        self.validate()
        self.name.selectAll()
        self.name.setFocus()

    def change_directory(self):
        parent = QFileDialog.getExistingDirectory(
            self, "プロジェクトを保存する親フォルダを選択", str(self.directory)
        )
        if parent:
            self.directory = Path(parent)
            self.validate()

    def validate(self):
        name = self.name.text()
        issue = ""
        self.folder = None
        if not name.strip():
            issue = "プロジェクト名を入力してください。"
        elif (
            any(c in '<>:"/\\|?*' or ord(c) < 32 for c in name)
            or name.endswith((" ", "."))
            or PureWindowsPath(name).is_reserved()
        ):
            issue = "Windows のフォルダ名に使える名前を入力してください。"
        else:
            self.folder = self.directory / name
            try:
                if not available_project_folder(self.folder):
                    issue = "同名のフォルダが使用中です。別の名前を入力してください。"
            except OSError:
                issue = "保存先を確認できません。名前か親フォルダを変更してください。"
        self.location.setText(str(self.folder or self.directory))
        self.location.setToolTip(self.location.text())
        self.save_button.setEnabled(not issue)
        self.hint.setStyleSheet("color:#ffbd84;" if issue else "")
        self.hint.setText(issue or "このフォルダに project.json と assets.yml を保存します。")

    def accept(self):
        self.validate()
        if self.save_button.isEnabled():
            super().accept()


class Setup(QDialog):
    def __init__(self, owner, keys):
        super().__init__(owner)
        self.setWindowTitle("一次編集　／　素材の順序と無音の判定")
        self.resize(660, 440)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["処理する順番（上から）", "判定する音声"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(1, 170)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.assets = owner.p["assets"]
        self.update_rows([(key, 0) for key in keys], 0)
        settings = owner.p["silence"]
        self.fields = dict(
            db=spin(settings["db"], -100, 0, 1, 1, " dBFS"),
            minimum=spin(settings["minimum"], 0.01, 3600, 0.1, 2, " 秒"),
            before=spin(settings["before"], 0, 60, 0.05, 2, " 秒"),
            after=spin(settings["after"], 0, 60, 0.05, 2, " 秒"),
        )
        self.setLayout(
            box(
                box(
                    label("解析する動画", "title"),
                    1,
                    button("↑ 上へ", lambda: self.move(-1)),
                    button("↓ 下へ", lambda: self.move(1)),
                ),
                (self.table, 1),
                label("各動画の指定音声だけを解析。全チャンネルが基準未満の区間を抽出します。", "hint"),
                box(
                    label("しきい値"),
                    (self.fields["db"], 1),
                    label("最低継続"),
                    (self.fields["minimum"], 1),
                ),
                box(
                    label("前に残す"),
                    (self.fields["before"], 1),
                    label("後に残す"),
                    (self.fields["after"], 1),
                ),
                controls(self, "解析して確認"),
                vertical=True,
                margin=16,
                space=12,
            )
        )

    def update_rows(self, pairs, cur):
        self.table.setRowCount(0)
        for i, (key, index) in enumerate(pairs):
            self.table.insertRow(i)
            a = self.assets[key]
            item = QTableWidgetItem(a["file"])
            item.setData(USER, key)
            self.table.setItem(i, 0, item)
            menu = QComboBox()
            menu.addItems(
                [f"音声 {j + 1}  /  {au['channels']} ch  {au['codec']}" for j, au in enumerate(a["audio"])]
                or ["音声なし"]
            )
            menu.setCurrentIndex(index)
            self.table.setCellWidget(i, 1, menu)
        self.table.selectRow(cur)

    def pairs(self):
        return [
            (self.table.item(i, 0).data(USER), self.table.cellWidget(i, 1).currentIndex())
            for i in range(self.table.rowCount())
        ]

    def move(self, delta):
        cur = self.table.currentRow()
        rows = self.pairs()
        if 0 <= cur + delta < len(rows):
            rows[cur], rows[cur + delta] = rows[cur + delta], rows[cur]
            self.update_rows(rows, cur + delta)


class Waveform(QWidget):
    clicked = Signal(int)

    def __init__(self, data, waves):
        super().__init__()
        self.data, self.waves = data, waves
        self.total = sum(row["total"] for row in data["items"])
        self.setMinimumHeight(85)
        self.n = 0

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#14191c"))
        cursor = 0
        unit = self.width() / self.total
        for row in self.data["items"]:
            rect = QRect(round(cursor * unit), 0, max(1, round(row["total"] * unit)), self.height())
            wave(
                p,
                rect,
                self.waves.get((row["key"], row["audio"])),
                0,
                sec(row["total"], self.data) * 100,
                "#68c4aa",
                3,
            )
            for cut in row["choices"]:
                x = round((cursor + cut["start"]) * unit)
                p.fillRect(
                    x,
                    0,
                    max(2, round((cut["stop"] - cut["start"]) * unit)),
                    self.height(),
                    QColor("#99cc5858" if cut["cut"] else "#6652aa73"),
                )
            cursor += row["total"]
            p.fillRect(round(cursor * unit) - 1, 0, 1, self.height(), QColor("#90999f"))
        p.fillRect(round(unit * self.n), 0, 2, self.height(), QColor("#62b9ff"))
        p.end()

    def mousePressEvent(self, e):
        self.clicked.emit(round(self.total * e.position().x() / self.width()))


class Review(QDialog):
    def __init__(self, owner, data, waves):
        super().__init__(owner)
        self.owner, self.data = owner, data
        self.setWindowTitle("一次編集　／　無音候補を確認")
        self.resize(930, 570)
        self.items = QListWidget()
        self.monitor = LiveMonitor("試聴　／　オリジナルと仮編集")
        self.monitor.position.connect(self.mark)
        self.monitor.failed.connect(lambda msg: error(self, msg))
        self.wave = Waveform(data, waves)
        self.wave.clicked.connect(lambda n: self.audition(True, n))
        self.summary = label("", "tag")
        self.markers = []
        self.original = True
        self.cache = {}
        start = 0
        for row in data["items"]:
            a = owner.p["assets"][row["key"]]
            name = QListWidgetItem(a["file"] + ("　" + row["reason"] if row["reason"] else ""))
            name.setForeground(QColor("#a9ccee"))
            self.items.addItem(name)
            for cut in row["choices"]:
                item = QListWidgetItem(
                    f"  {timecode(cut['start'], data)}   –   {timecode(cut['stop'], data)}"
                    f"    {sec(cut['stop'] - cut['start'], data):.2f} 秒"
                )
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(CHECKED if cut["cut"] else Qt.CheckState.Unchecked)
                self.items.addItem(item)
                self.markers.append((item, cut, start))
            start += row["total"]
        if self.markers:
            self.items.setCurrentItem(self.markers[0][0])
        self.items.itemChanged.connect(self.update_data)
        self.items.itemDoubleClicked.connect(lambda *_: self.listen())
        self.update_data()
        note = (
            "確定すると新しいシーケンスを追加します。"
            if active(owner.p)["clips"]
            else "確定すると V1 / A1 に配置します。"
        )
        self.setLayout(
            box(
                box(label("赤い範囲をカット　／　チェックを外すと保持", "title"), 1, self.summary),
                self.wave,
                box(
                    (
                        panel(
                            (self.items, 1),
                            box(
                                button("全てカット", lambda: self.all(True)),
                                button("全て保持", lambda: self.all(False)),
                                button("候補を試聴", self.listen),
                            ),
                        ),
                        4,
                    ),
                    (self.monitor, 5),
                ),
                box(
                    label(note, "hint"),
                    1,
                    button("元を再生", lambda: self.audition(True)),
                    button("カット後を再生", lambda: self.audition(False)),
                ),
                controls(self, "タイムラインに確定"),
                vertical=True,
                margin=14,
                space=10,
            )
        )

    def update_data(self, *_):
        for item, c, _ in self.markers:
            c["cut"] = item.checkState() == CHECKED
        short = sum(c["stop"] - c["start"] for item, c, _ in self.markers if c["cut"])
        self.wave.update()
        self.summary.setText(
            f"{sec(self.wave.total, self.data):.2f} 秒 → {sec(self.wave.total - short, self.data):.2f} 秒"
            f"   /   {sec(short, self.data):.2f} 秒短縮"
        )
        self.cache.pop(False, None)
        if not self.original:
            self.monitor.clear()

    def all(self, on):
        self.items.blockSignals(True)
        for item, _, _ in self.markers:
            item.setCheckState(CHECKED if on else Qt.CheckState.Unchecked)
        self.items.blockSignals(False)
        self.update_data()

    def listen(self):
        for item, c, base in self.markers:
            if item == self.items.currentItem():
                pad = round(rate(self.data))
                self.audition(True, max(0, base + c["start"] - pad), base + c["stop"] + pad)
                return
        error(self, "試聴したい区間を選択してください。")

    def mark(self, ms):
        n = round(ms * rate(self.data) / 1000)
        if not self.original:
            for _, c, start in self.markers:
                if c["cut"] and n >= start + c["start"]:
                    n += c["stop"] - c["start"]
        self.wave.n = n
        self.wave.update()

    def audition(self, original, begin=0, stop=None):
        try:
            if original not in self.cache:
                self.cache[original] = assemble(self.owner.p, self.data, original)
            self.original = original
            self.monitor.title.setText("試聴　／　" + ("オリジナル" if original else "カット後"))
            self.monitor.load(
                self.owner.root,
                self.owner.p["assets"],
                self.cache[original],
                self.owner.preview_spec(),
                begin,
                stop,
                True,
            )
        except Exception as exc:
            error(self, exc)

    def done(self, result):
        self.monitor.shutdown()
        super().done(result)


class Loudness(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.setWindowTitle("音量をそろえる")
        self.resize(600, 430)
        self.owner = owner
        self.s = active(owner.p)
        self.mode = QComboBox()
        self.mode.addItems(["選択した会話のクリップ間", "全編の最終ミックス"])
        self.list = QListWidget()
        selected = {x["id"] for cid in owner.selected for x in group(self.s, clip(self.s, cid))}
        for c in sorted(self.s["clips"], key=lambda x: (x["track"], x["at"])):
            if c["track"][0] != "A":
                continue
            name = owner.p["assets"][c["asset"]]["file"]
            item = QListWidgetItem(f"{c['track']}   {timecode(c['at'], self.s)}    {name}")
            item.setData(USER, c["id"])
            item.setCheckState(CHECKED if c["id"] in selected else Qt.CheckState.Unchecked)
            self.list.addItem(item)
        self.mode.currentIndexChanged.connect(lambda i: self.list.setEnabled(i == 0))
        if not selected:
            self.mode.setCurrentIndex(1)
        goals = owner.p["loudness"]
        self.target = spin(goals["target"], -50, -5, 0.5, 1, " LUFS")
        self.peak = spin(goals["peak"], -12, 0, 0.1, 1, " dBTP")
        self.setLayout(
            box(
                self.mode,
                label("会話モードでは BGM や効果音のチェックを外してください。", "hint"),
                (self.list, 1),
                box(label("目標"), (self.target, 1), label("ピーク上限"), (self.peak, 1)),
                label("手動ゲインを保持し、自動補正だけを再計算します。増幅は最大 18 dB。", "hint"),
                controls(self, "測定して比較"),
                vertical=True,
                margin=14,
                space=10,
            )
        )

    def selection(self):
        if self.mode.currentIndex() == 1:
            return None
        ids = [
            self.list.item(i).data(USER)
            for i in range(self.list.count())
            if self.list.item(i).checkState() == CHECKED
        ]
        for ident in ids:
            unlocked(self.s, clip(self.s, ident)["track"])
        return ids


class Compare(QDialog):
    def __init__(self, owner, result, report):
        super().__init__(owner)
        self.owner, self.result = owner, result
        self.setWindowTitle("補正の比較")
        self.resize(790, 540)
        self.monitor = LiveMonitor("最終ミックス")
        self.monitor.failed.connect(lambda msg: error(self, msg))
        details = QListWidget()
        details.addItems(report)
        self.setLayout(
            box(
                label("測定結果　／　補正なし → 補正後", "title"),
                (details, 1),
                (self.monitor, 2),
                box(
                    button("現在の編集を試聴", lambda: self.play(False)),
                    button("補正後を試聴", lambda: self.play(True)),
                    controls(self, "適用"),
                ),
                vertical=True,
                margin=12,
            )
        )

    def play(self, after):
        try:
            s = self.result if after else active(self.owner.p)
            pos = self.monitor.frame if self.monitor.frame < length(s) else 0
            self.monitor.title.setText("最終ミックス　／　" + ("補正後" if after else "現在の編集"))
            self.monitor.load(
                self.owner.root, self.owner.p["assets"], s, self.owner.preview_spec(), pos, autoplay=True
            )
        except Exception as exc:
            error(self, exc)

    def done(self, result):
        self.monitor.shutdown()
        super().done(result)


class Export(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.setWindowTitle("書き出し　／　メディア")
        self.resize(1020, 644)
        self.owner = owner
        self.s = active(owner.p)
        self.specs = deepcopy(owner.p["export"] or render.presets())
        self.current = -1
        self.worker = None
        self.revision = 0
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.picture)
        self.screen = Screen()
        self.screen.setMinimumSize(230, 180)
        self.list = QListWidget()
        for i, spec in enumerate(self.specs):
            row = QListWidgetItem(spec["name"])
            row.setCheckState(CHECKED if i in owner.checked else Qt.CheckState.Unchecked)
            self.list.addItem(row)
        self.widthbox, self.heightbox = (spin(1920, 16, 8192, 2, 0), spin(1080, 16, 8192, 2, 0))
        self.fps = QComboBox()
        self.fps.setEditable(True)
        self.fps.addItems(
            ["シーケンスに合わせる", "24", "25", "30", "50", "60", "24000/1001", "30000/1001", "60000/1001"]
        )
        self.video, self.audio = QComboBox(), QComboBox()
        self.video.addItems(list(render.CODECS))
        for i, spec in enumerate(render.CODECS.values()):
            if not render.external.supports(spec[1]):
                self.video.model().item(i).setEnabled(False)
                self.video.model().item(i).setToolTip("設定中の FFmpeg では使用できません")
        self.audio.addItems(list(render.AUDIO))
        self.bitrate = spin(0, 0, 1000000, 500, 0, " kb/s")
        self.bitrate.setSpecialValueText("品質指定（自動）")
        self.fit = QComboBox()
        self.fit.addItems(["全体を表示（余白）", "画面を埋める（クロップ）"])
        self.x, self.y = [spin(50, 0, 100, 2, 0, " %") for i in range(2)]
        self.dest = QLineEdit(str(owner.outdir or ((owner.folder or Path.home() / "Videos") / "書き出し")))
        self.stem = QLineEdit("シーケンス")
        self.status = label("", "tag")
        self.notice = label("", "hint")
        self.notice.setWordWrap(True)
        self.notice.setMinimumHeight(44)
        form = QFormLayout()
        form.setSpacing(9)
        form.addRow("映像", self.video)
        self.encoder = QComboBox()
        for key, title in render.encoding.MODES.items():
            self.encoder.addItem(title, key)
        self.encoder.setToolTip(
            "自動では Intel QSV → NVIDIA NVENC → AMD AMF の順に確認し、\n"
            "使えない場合は CPU に切り替えます。低負荷は同時に処理する数を抑えます。"
        )
        form.addRow("処理方式", self.encoder)
        form.addRow("サイズ", box(self.widthbox, label("×"), self.heightbox))
        form.addRow("fps", self.fps)
        form.addRow("ビットレート", self.bitrate)
        self.burn = QComboBox()
        self.burn.addItems(["表示中の字幕を焼き込む", "字幕なし"])
        form.addRow("音声", self.audio)
        form.addRow("字幕", self.burn)
        form.addRow("フレーム", self.fit)
        form.addRow("位置 X / Y", box(self.x, self.y))
        settings = QWidget()
        settings.setLayout(form)
        self.setLayout(
            box(
                box(
                    label("書き出す形式をチェック", "title"),
                    1,
                    label("複数選択可　／　上から順に処理", "hint"),
                ),
                box((self.list, 3), (settings, 5), (self.screen, 5)),
                self.notice,
                box(label("保存先"), (self.dest, 1), button("参照…", self.directory)),
                box(label("ファイル名の先頭"), (self.stem, 1), label("＋ プリセット名 ＋ 拡張子", "hint")),
                self.status,
                box(
                    button("初期値に戻す", self.restore),
                    1,
                    button("キャンセル", self.reject),
                    button("設定を保存", self.save_only),
                    button("書き出し", self.accept, "primary"),
                ),
                vertical=True,
                margin=15,
                space=10,
            )
        )
        self.list.currentRowChanged.connect(self.choose)
        self.list.itemChanged.connect(self.change)
        self.video.currentTextChanged.connect(self.codec_changed)
        for b in (self.widthbox, self.heightbox, self.x, self.y, self.bitrate):
            b.valueChanged.connect(self.change)
        for b in (self.audio, self.fps, self.fit, self.burn, self.encoder):
            b.currentTextChanged.connect(self.change)
        self.dest.textChanged.connect(self.change)
        self.only = False
        self.list.setCurrentRow(owner.checked[0] if owner.checked else 0)

    def codec_changed(self, txt):
        if self.current >= 0:
            was_compressed = self.specs[self.current]["codec"] in render.encoding.PREFIX
            self.audio.setCurrentText(render.CODECS[txt][3])
            if txt not in render.encoding.PREFIX:
                self.encoder.setCurrentIndex(self.encoder.findData("cpu"))
            elif not was_compressed:
                self.encoder.setCurrentIndex(self.encoder.findData("auto"))
            self.change()

    def choose(self, i):
        self.current = -1
        spec = self.specs[i]
        self.burn.setCurrentIndex(int(not spec.get("burn", True)))
        self.video.setCurrentText(spec["codec"])
        self.encoder.setCurrentIndex(self.encoder.findData(render.encoding.mode(spec)))
        self.audio.setCurrentText(spec["audio"])
        self.widthbox.setValue(spec["width"])
        self.heightbox.setValue(spec["height"])
        self.fps.setCurrentText(spec["fps"] or self.fps.itemText(0))
        self.bitrate.setValue(spec["kbps"])
        self.fit.setCurrentIndex(int(spec["fit"] == "crop"))
        self.x.setValue(spec["x"])
        self.y.setValue(spec["y"])
        self.current = i
        self.change()

    def restore(self):
        self.specs[self.current] = render.presets()[self.current]
        self.choose(self.current)

    def directory(self):
        name = QFileDialog.getExistingDirectory(self, "保存先を選択", self.dest.text())
        if name:
            self.dest.setText(name)

    def selected(self):
        return [i for i in range(len(self.specs)) if self.list.item(i).checkState() == CHECKED]

    def change(self, *args):
        if self.current < 0:
            return
        spec = self.specs[self.current]
        fps = self.fps.currentText().strip()
        spec.update(
            width=self.widthbox.value(),
            height=self.heightbox.value(),
            codec=self.video.currentText(),
            audio=self.audio.currentText(),
            kbps=self.bitrate.value(),
            fps="" if fps == self.fps.itemText(0) else fps,
            fit="crop" if self.fit.currentIndex() else "pad",
            x=self.x.value(),
            y=self.y.value(),
        )
        if self.burn.currentIndex():
            spec["burn"] = False
        else:
            spec.pop("burn", None)
        self.x.setEnabled(bool(self.fit.currentIndex()))
        self.y.setEnabled(bool(self.fit.currentIndex()))
        compressed = spec["codec"] in render.encoding.PREFIX
        self.bitrate.setEnabled(compressed)
        self.encoder.setEnabled(compressed)
        if compressed and self.encoder.currentData() != "auto":
            spec["encoder"] = self.encoder.currentData()
        else:
            spec.pop("encoder", None)
        hint = ""
        if compressed:
            if render.encoding.mode(spec) in ("auto", "standard"):
                hint = "GPU が使えない場合は自動で CPU に切り替えます。"
            if render.encoding.quiet(spec):
                hint += "低負荷では同時処理を減らします。"
        if spec["codec"] == "RAW BGR24":
            hint = "無圧縮 BGR24 は 8 bit RGB です。色変換による変化があります。"
        self.notice.setText((hint or "CPU のみで書き出します。")
                            + "\n全形式で HDR・元の色域やビット深度の保持は保証されません。")
        try:
            selected = self.selected()
            total = sum(render.estimate(self.s, self.specs[i]) for i in selected)
            path = Path(self.dest.text())
            while not path.exists() and path.parent != path:
                path = path.parent
            free = shutil.disk_usage(path).free
            self.status.setText(
                f"{len(selected)} 件　概算 {total / 1024**2:,.1f} MB　／　空き {free / 1024**3:,.1f} GB　"
                f"　現在の形式　.{render.CODECS[spec['codec']][0]}　　プレビューは再生ヘッド位置"
            )
        except Exception:
            self.status.setText("出力設定と保存先を確認してください。")
        self.revision += 1
        self.timer.start(230)

    def picture(self):
        if self.worker:
            self.worker.job.cancel()
            self.timer.start(120)
            return
        spec = render.small(self.specs[self.current], 480)
        spec["fps"] = ""
        n = min(self.owner.head, max(0, length(self.s) - 1))
        root, assets = self.owner.root, self.owner.p["assets"]
        rev = self.revision
        w = Worker(lambda j: render.frame(root, assets, self.s, n, spec, j), self)

        def finish():
            self.worker = None
            if rev == self.revision:
                self.screen.ratio = spec["width"] / spec["height"]
                self.screen.put(QImage.fromData(w.value or b""), "フレームなし" if w.error else "")
            w.deleteLater()

        w.finished.connect(finish)
        self.worker = w
        w.start()

    def save_only(self):
        self.only = True
        self.accept()

    def accept(self):
        try:
            if not self.selected() and not self.only:
                raise ValueError("1つ以上の形式をチェックしてください。")
            if not self.dest.text().strip() or not Path(self.dest.text()).is_absolute():
                raise ValueError("保存先を選んでください。")
            if not self.stem.text().strip() or any(x in self.stem.text() for x in '<>:"/\\|?*'):
                raise ValueError("ファイル名を確認してください。")
            for spec in self.specs:
                render.validate(spec)
            self.targets = []
            for i in self.selected():
                spec = self.specs[i]
                if not self.only:
                    render.check_encoder(spec)
                name = self.stem.text().strip() + "_" + spec["name"] + "." + render.CODECS[spec["codec"]][0]
                if Path(name).name != name:
                    raise ValueError("ファイル名にパスは使えません。")
                path = Path(self.dest.text()) / name
                if not self.only and path.exists():
                    raise ValueError(name + " は既にあります。別名を指定してください。")
                self.targets.append((spec, path))
            super().accept()
        except Exception as exc:
            self.only = False
            error(self, exc)

    def done(self, result):
        self.timer.stop()
        if self.worker:
            self.worker.job.cancel()
            self.worker.wait()
        super().done(result)
