"""SilenceCut のメインウィンドウ。"""

import json
import tempfile
from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QIcon,
    QImage,
    QKeySequence,
    QPainter,
    QPixmap,
)
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QInputDialog,
    QLineEdit,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QScrollArea,
    QSlider,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QWidget,
)

from . import __version__, clip_masks, captions, fonts, geometry, keyframes, media, preview, render, storage
from . import model as m
from . import masks
from .dialogs import (
    USER,
    Compare,
    Export,
    Loudness,
    Review,
    SaveProject,
    Setup,
    available_project_folder,
    controls,
)
from .font_preferences import FontLibrary, FontPreferences, new_style
from .interchange import LIMITS, write_otio
from .key_panel import KeyPanel
from .mask_editor import MaskEditor, dock_dialog
from .material_notice import MaterialNotice, installed_root
from .playback import LiveMonitor
from .subtitle_editor import SubtitleEditor, SubtitlePanel
from .timeline import CENTER, Timeline
from .transform import Transform
from .widgets import (
    Bin,
    Meter,
    Monitor,
    Worker,
    box,
    button,
    error,
    label,
    panel,
    run_job,
    spin,
)

HORIZONTAL = Qt.Orientation.Horizontal
VERTICAL = Qt.Orientation.Vertical


def fit_text(text, n):
    return text if len(text) <= n else "…" + text[-n:]


class Editor(QMainWindow):
    def __init__(self):
        super().__init__()
        self.history = m.History(m.project())
        self.folder = self.outdir = None
        self.default_root = self.root = installed_root()
        self.project_home = self.default_root.parent / "プロジェクト" if self.default_root else None
        self.checked = [0]
        self.waves = {}
        self.thumbs = {}
        self.selected = []
        self.missing = set()
        self.font_bank = fonts.FontBank()
        self.font_library = FontLibrary(self.font_bank)
        self.head = 0
        self.dirty = False
        self.busy = False
        self.sync = False
        self.temp = tempfile.TemporaryDirectory(prefix="SilenceCut-", ignore_cleanup_errors=True)
        self.auto_dialog = None
        self.wave_worker = None
        self.reverse = QTimer(self)
        self.reverse.timeout.connect(self.backwards)
        self.setMinimumSize(1050, 660)
        area = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1580, area.width() - 30), min(906, area.height() - 35))
        self.make_ui()
        self.make_menus()
        self.material_notice = MaterialNotice(self)
        self.refresh(True)
        self.timeline.setFocus()
        self.start_note()

    def start_note(self):
        if self.root:
            self.note(f"素材の格納先　{self.root}　　ファイルを置いたら「更新」（F5）を押してください。")
        else:
            self.note("「素材フォルダ」で動画を取り込むか、「体験用を開く」で編集を試せます。")

    @property
    def p(self):
        return self.history.p

    @property
    def s(self):
        return m.active(self.p)

    def make_ui(self):
        self.bin = Bin()
        self.bin.itemSelectionChanged.connect(self.bin_changed)
        self.bin.itemDoubleClicked.connect(
            lambda *_: self.source.toggle() if self.source.play.isEnabled() else None
        )
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("素材を検索")
        self.search.textChanged.connect(self.filter_bin)
        self.count = label("0 件", "hint")
        self.path = label("フォルダ未選択", "hint")
        self.path.setMaximumHeight(22)
        self.path.setMinimumWidth(1)
        self.source = Monitor("ソース")
        self.program = LiveMonitor("プログラム")
        self.program.screen.activated.connect(self.adjust_at)
        self.program.screen.setToolTip("映像をダブルクリックして移動・伸縮・切り抜き")
        self.program.moved.connect(self.playing_at)
        self.program.started.connect(self.change_play)
        self.quality = QComboBox()
        self.quality.addItems(["高画質", "標準", "軽量"])
        self.quality.setCurrentIndex(1)
        self.quality.setToolTip(
            "プレビューの長辺　高画質 1280 / 標準 800 / 軽量 480 px。書き出し画質はそのまま。"
        )
        self.quality.currentIndexChanged.connect(self.change_quality)
        self.program.layout().itemAt(0).layout().addWidget(self.quality)
        self.source.player.playbackStateChanged.connect(self.change_source)
        self.source.failed.connect(self.note)
        self.program.failed.connect(self.note)
        self.first = button("一次編集", self.primary, "primary", "動画を選択して無音を解析")
        self.addbutton = button(
            "末尾に追加", self.append_clip, "", "映像は V1、音声素材は空き A トラックへ"
        )
        self.binpanel = panel(
            box(
                label("プロジェクト", "title"),
                1,
                self.count,
                button("更新", self.rescan, "flat", "再スキャン"),
            ),
            box((self.search, 1)),
            self.path,
            (self.bin, 1),
            box((self.first, 1), self.addbutton),
            space=5,
        )
        self.binpanel.setMinimumWidth(221)
        self.details = self.make_inspector()
        self.upper = QSplitter(HORIZONTAL)
        self.upper.setChildrenCollapsible(False)
        for w in (self.binpanel, self.source, self.program, self.details):
            self.upper.addWidget(w)
        self.upper.setHandleWidth(4)
        self.upper.setSizes([270, 395, 505, 290])
        self.upper.setStretchFactor(2, 1)
        self.timeline = Timeline()
        self.timeline.seek.connect(self.seek)
        self.timeline.picked.connect(self.pick)
        self.timeline.adjust.connect(self.adjust)
        self.timeline.keyEdit.connect(self.key_action)
        self.timeline.caption.connect(self.subtitle)
        self.timeline.maskPicked.connect(self.pick_mask)
        self.timeline.maskOpen.connect(self.open_mask)
        self.timeline.maskOperation.connect(self.change_mask)
        self.timeline.rangeChanged.connect(self.show_range)
        self.timeline.dropped.connect(self.place)
        self.timeline.operation.connect(self.operation)
        self.timeline.switch.connect(self.switch)
        self.zoom = QSlider(HORIZONTAL)
        self.zoom.setRange(-110, 110)
        self.zoom.setValue(64)
        self.zoom.setMaximumWidth(145)
        self.zoom.valueChanged.connect(self.timeline.zset)
        self.timeline.zoomed.connect(self.zoom.setValue)
        self.meter = Meter()
        self.program.level.connect(self.meter.feed)
        self.seqmenu = QComboBox()
        self.seqmenu.setMinimumWidth(125)
        self.seqmenu.setMaximumWidth(224)
        self.seqmenu.currentIndexChanged.connect(self.change_sequence)
        self.razor = button(
            "レーザー  C", self.razor_mode, "flat", "レーザーツールでクリックした位置を分割（C）"
        )
        self.razor.setCheckable(True)
        self.pointer = button("選択  V", self.selection_mode, "flat")
        self.pointer.setCheckable(True)
        self.pointer.setChecked(True)
        self.range_button = button(
            "範囲  R",
            self.range_mode,
            "flat",
            "クリップの中をドラッグして区間を指定（Shift＋ドラッグでも可）",
        )
        self.range_button.setCheckable(True)
        self.duration = label("", "hint")
        self.duration.setMinimumWidth(40)
        self.pair = QCheckBox("映像と音声")
        self.pair.setToolTip("オフで映像だけを上位トラックに配置。音声だけなら A トラックへドラッグ")
        self.pair.setChecked(True)
        self.transform_button = button(
            "伸縮・切り抜き", self.adjust, "", "位置・XY 倍率・切り抜き範囲を編集（Ctrl+T）"
        )
        self.mask_button = button("マスク", lambda: self.adjust(mask=True), "",
                                  "動画・画像・字幕のモザイク、ぼかし、切り抜きとキーフレーム（Ctrl+Shift+M）")
        self.detach_button = button("ドッキング解除", self.detach_mask, "", "このマスクの効果を止め、未接続マスクに保管")
        self.pool_button = button("未接続マスク", self.attach_mask, "", "移動先を選んで再利用")
        self.detach_button.hide()
        self.pool_button.hide()
        self.title_button = button("字幕  T", self.subtitle, "", "再生ヘッドに字幕を追加・編集（T）")
        tools = box(
            self.seqmenu,
            button("＋", self.new_sequence, "flat", "空のシーケンスを追加"),
            self.pointer,
            self.razor,
            self.range_button,
            self.title_button,
            self.transform_button,
            self.mask_button,
            self.detach_button,
            self.pool_button,
            button("分割", lambda: self.do("split"), "flat", "Ctrl+K"),
            button("削除", lambda: self.do("delete"), "flat", "Delete"),
            button("詰めて削除", lambda: self.do("ripple"), "flat", "Shift+Delete"),
            button("リンク / 解除", lambda: self.do("link"), "flat", "Ctrl+L"),
            self.pair,
            1,
            self.duration,
            button("−", lambda: self.zoom.setValue(self.zoom.value() - 5), "flat"),
            self.zoom,
            button("＋", lambda: self.zoom.setValue(self.zoom.value() + 5), "flat"),
            button("全体", self.timeline.fit, "flat", "タイムライン全体を表示（\\）"),
            space=3,
        )
        self.range_text = label("", "tag")
        self.range_mask = button("範囲にマスク", lambda: self.adjust(mask=True), "", "選択した区間だけ加工")
        self.range_dock = button("範囲にドッキング", self.attach_mask)
        self.range_dock.hide()
        self.keep_range = button(
            "選択範囲だけ残す",
            lambda: self.cut_range("keep"),
            "",
            "前後を取り除き、選択区間の位置を保ちます",
        )
        self.tool_pages = QStackedWidget()
        normal, selected = QWidget(), QWidget()
        normal.setLayout(tools)
        selected.setLayout(
            box(
                self.range_text,
                button("範囲に字幕", self.subtitle, "", "選択区間に字幕を追加"),
                self.range_mask,
                self.range_dock,
                self.keep_range,
                button("範囲を削除", lambda: self.cut_range("delete"), "", "空白を残す（Delete）"),
                button(
                    "詰めて削除",
                    lambda: self.cut_range("ripple"),
                    "",
                    "同じレーンの後続クリップを前に詰める（Shift+Delete）",
                ),
                button("解除  Esc", self.selection_mode, "flat"),
                1,
            )
        )
        self.tool_pages.addWidget(normal)
        self.tool_pages.addWidget(selected)
        self.tool_pages.setFixedHeight(self.tool_pages.sizeHint().height())
        bottom = panel(self.tool_pages, box((self.timeline, 1), self.meter, space=4), margin=5, space=4)
        self.vertical = QSplitter(VERTICAL)
        self.vertical.setHandleWidth(4)
        self.vertical.setChildrenCollapsible(False)
        self.vertical.addWidget(self.upper)
        self.vertical.addWidget(bottom)
        self.vertical.setSizes([409, 390])
        self.status = label("", "hint")
        self.status.setFixedHeight(22)
        self.status.setMinimumWidth(10)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.title = label("名称未設定")
        self.title.setMaximumWidth(255)
        self.undo = button("元に戻す", lambda: self.history_step(False), "flat", "Ctrl+Z")
        self.redo = button("やり直し", lambda: self.history_step(True), "flat", "Ctrl+Shift+Z")
        self.export_button = button("書き出し…", self.export, "primary", "Ctrl+M")
        self.demo = button("体験用を開く", self.demo_project, "flat")
        self.logo = label()
        self.logo.setFixedSize(35, 35)
        self.logo.setAlignment(CENTER)
        logo = QIcon(str(media.ROOT / "icon.ico"))
        self.setWindowIcon(logo)
        self.logo.setPixmap(logo.pixmap(32, 32))
        self.logo.setToolTip("SilenceCut")
        self.reorganize = button("字幕再編", lambda: self.caption_tool("actions"), "flat",
                                 "辞書の文字色・サイズ増減・伏字を確認してまとめて反映")
        nav = box(
            self.logo,
            button("素材フォルダ", self.choose_root, "flat"),
            label("編集", "active"),
            button("自動字幕", self.auto_captions, "flat", "会話トラックから日本語字幕を生成"),
            self.reorganize,
            button("書き出し", self.export, "flat"),
            1,
            self.title,
            1,
            self.demo,
            self.undo,
            self.redo,
            button("開く", self.open_dialog),
            button("保存", self.save),
            self.export_button,
            space=8,
        )
        central = QWidget()
        central.setLayout(
            box(
                nav,
                (self.vertical, 1),
                box(self.status, 1, label("Space  再生    J K L  シャトル    Ctrl+K  分割", "hint")),
                vertical=True,
                margin=7,
                space=4,
            )
        )
        self.setCentralWidget(central)

    def make_inspector(self):
        tabs = QTabWidget()
        self.tabs = tabs
        self.selected_name = label("クリップ未選択", "tag")
        self.selected_name.setWordWrap(True)
        self.selected_name.setMaximumHeight(48)
        self.inbox = spin(0, 0, 2147483600, 1, 0)
        self.outbox = spin(0, 0, 2147483600, 1, 0)
        self.atbox = spin(0, 0, 2147483600, 1, 0)
        self.clip_db = spin(0.0, -96, 24, 0.5, 1, " dB")
        self.lane_db = spin(0.0, -96, 24, 0.5, 1, " dB")
        self.master_db = spin(0.0, -96, 24, 0.5, 1, " dB")
        self.audio_lane = QComboBox()
        self.audio_lane.addItems(["A1", "A2", "A3", "A4", "A5"])
        self.audio_lane.currentTextChanged.connect(self.track_value)
        self.auto = label("", "hint")
        self.auto.setWordWrap(True)
        self.clip_db.editingFinished.connect(lambda: self.set_gain("clip"))
        self.lane_db.editingFinished.connect(lambda: self.set_gain("lane"))
        self.master_db.editingFinished.connect(lambda: self.set_gain("master"))
        self.inbox.editingFinished.connect(lambda: self.trim_input("left"))
        self.outbox.editingFinished.connect(lambda: self.trim_input("right"))
        self.atbox.editingFinished.connect(lambda: self.trim_input("move"))
        editform = QFormLayout()
        editform.setSpacing(6)
        for name, w in [
            ("配置", self.atbox),
            ("素材 In", self.inbox),
            ("素材 Out", self.outbox),
            ("クリップ", self.clip_db),
            ("トラック", box(self.audio_lane, self.lane_db)),
            ("マスター", self.master_db),
        ]:
            editform.addRow(name, w)
        content = QWidget()
        content.setLayout(editform)
        prop = panel(
            self.selected_name,
            button("◇  キーフレーム", self.open_keys, "", "位置・倍率・音量を時間で変化させる（Shift+K）"),
            label("位置はフレーム単位  ／  Out は含まない", "hint"),
            content,
            self.auto,
            box(button("リセット", self.reset_gains), button("音量をそろえる", self.loudness)),
            1,
            margin=5,
            space=5,
        )
        self.metadata = label("素材を選択してください。")
        self.metadata.setWordWrap(True)
        self.metadata.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.colors = label("")
        self.colors.setWordWrap(True)
        self.colors.setTextFormat(Qt.TextFormat.RichText)
        self.url = QComboBox()
        self.url.setEditable(True)
        self.url.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.url.lineEdit().setPlaceholderText("不明（空欄）")
        self.url.lineEdit().setClearButtonEnabled(True)
        self.asset_note = label("", "hint")
        self.asset_note.setWordWrap(True)
        info = panel(
            self.metadata,
            self.colors,
            label("取得元 URL", "title"),
            self.url,
            button("URL を反映", self.correct_url),
            self.asset_note,
            1,
            margin=9,
        )
        for widget, title in [(prop, "プロパティ"), (info, "素材情報")]:
            area = QScrollArea()
            area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            area.setWidgetResizable(True)
            area.setWidget(widget)
            tabs.addTab(area, title)
        self.subtitle_panel = SubtitlePanel(self)
        tabs.addTab(self.subtitle_panel, "字幕")
        self.keys = KeyPanel(self)
        self.key_area = QScrollArea()
        self.key_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.key_area.setWidgetResizable(True)
        self.key_area.setWidget(self.keys)
        tabs.addTab(self.key_area, "◆ キーフレーム")
        tabs.tabBar().setStyleSheet("QTabBar::tab { padding: 6px 4px; } QTabBar::tab:selected { border-bottom: 2px solid #59aaff; }")
        tabs.currentChanged.connect(self.key_tab_changed)
        tabs.setMinimumWidth(263)
        self.opacity_label = label("不透明度", "tag")
        self.opacity = spin(100, 0, 100, 1, 0, " %")
        self.opacity.setFixedWidth(74)
        self.opacity_slider = QSlider(HORIZONTAL)
        self.opacity_slider.setRange(0, 100)
        self.opacity_slider.setTracking(False)
        self.opacity_slider.sliderMoved.connect(self.opacity_preview)
        self.opacity_slider.sliderReleased.connect(self.opacity_release)
        self.opacity_slider.valueChanged.connect(self.opacity_set)
        self.opacity.valueChanged.connect(self.opacity_set)
        self.opacity_bar = panel(box(self.opacity_label, (self.opacity_slider, 1), self.opacity),
                                 margin=5, space=3)
        return panel(self.opacity_bar, (tabs, 1), margin=0, space=2)

    def opacity_preview(self, value):
        if self.sync or self.busy or not self.selected:
            return
        with QSignalBlocker(self.opacity):
            self.opacity.setValue(value)
        # 選択中のクリップだけ複製し、ドラッグ中は取り消し履歴を増やさない。
        self.pause()
        c = m.clip(self.s, self.selected[-1])
        seq = dict(self.s, clips=[deepcopy(x) if x is c else x for x in self.s["clips"]])
        temp = dict(self.p, sequences=[seq], active=0)
        m.set_opacity(temp, c["id"], value, self.timeline.mask_key[1] if self.timeline.mask_key else None)
        self.program.load(self.root, self.p["assets"], seq, self.preview_spec(), self.head)

    def opacity_release(self):
        if self.opacity_slider.sliderPosition() == self.opacity_slider.value():
            self.schedule_frame()

    def opacity_set(self, value):
        if not self.sync and not self.busy and self.selected:
            part = self.timeline.mask_key[1] if self.timeline.mask_key else None
            self.change(lambda p: m.set_opacity(p, self.selected[-1], value, part))

    def make_menus(self):
        def menu(title, entries):
            obj = self.menuBar().addMenu(title)
            for text, seq, fn in entries:
                act = QAction(text, self)
                if seq:
                    act.setShortcut(QKeySequence(seq))
                act.triggered.connect(lambda checked=False, f=fn: f())
                obj.addAction(act)

        menu(
            "ファイル",
            [
                ("新規プロジェクト", "Ctrl+N", self.reset),
                ("素材フォルダを指定…", "Ctrl+I", self.choose_root),
                ("再スキャン", "F5", self.rescan),
                ("開く…", "Ctrl+O", self.open_dialog),
                ("保存", "Ctrl+S", self.save),
                ("別のフォルダに保存…", "Ctrl+Shift+S", lambda: self.save(True)),
                ("原本を再リンク…", "", self.relink),
                ("体験用プロジェクトを開く", "", self.demo_project),
                ("字幕付きの見本を開く", "", lambda: self.demo_project(True)),
                ("メディアを書き出す…", "Ctrl+M", self.export),
                ("原本参照 OTIO を出力…", "", self.otio),
                ("終了", "Ctrl+Q", self.close),
            ],
        )
        menu(
            "字幕",
            [
                ("自動字幕を生成…", "Ctrl+Shift+T", self.auto_captions),
                ("認識原文を確認・選択範囲をカット…", "", self.transcript_view),
                ("T1 に追加・編集…", "", lambda: self.subtitle("T1")),
                ("T2 に追加・編集…", "", lambda: self.subtitle("T2")),
                ("T3 に追加・編集…", "", lambda: self.subtitle("T3")),
                ("選択字幕を文字位置で分割…", "", lambda: self.caption_tool("split")),
                ("選択字幕と次の字幕を結合…", "", lambda: self.caption_tool("merge")),
                ("字幕再編…", "", lambda: self.caption_tool("actions")),
                ("字幕ファイルを書き出す…", "", lambda: self.caption_tool("export")),
                ("字幕フォントの環境設定…", "", self.preferences),
            ],
        )
        menu(
            "編集",
            [
                ("元に戻す", "Ctrl+Z", lambda: self.history_step(False)),
                ("やり直し", "Ctrl+Shift+Z", lambda: self.history_step(True)),
                ("一次編集…", "", self.primary),
                ("字幕を追加・編集…", "T", self.subtitle),
                ("伸縮・切り抜き…", "Ctrl+T", self.adjust),
                ("マスク…", "Ctrl+Shift+M", lambda: self.adjust(mask=True)),
                ("マスクのドッキング解除", "", self.detach_mask),
                ("未接続マスクをドッキング…", "", self.attach_mask),
                ("キーフレーム", "Shift+K", self.open_keys),
                ("分割", "Ctrl+K", lambda: self.do("split")),
                ("削除", "Delete", lambda: self.do("delete")),
                ("詰めて削除", "Shift+Delete", lambda: self.do("ripple")),
                ("リンク / 解除", "Ctrl+L", lambda: self.do("link")),
                ("選択ツール", "V", self.selection_mode),
                ("レーザーツール", "C", self.razor_mode),
                ("範囲ツール", "R", self.range_mode),
                ("範囲解除", "Escape", self.selection_mode),
                ("新規シーケンス", "", self.new_sequence),
                ("音量をそろえる…", "", self.loudness),
                ("環境設定…", "Ctrl+,", self.preferences),
                ("環境設定（FFmpeg）…", "", self.configure_tools),
            ],
        )
        menu(
            "再生",
            [
                ("再生 / 一時停止", "Space", self.play),
                ("逆方向に移動", "J", self.reverse_play),
                ("停止", "K", self.pause),
                ("正方向に再生", "L", lambda: self.play(True)),
                ("1 フレーム戻る", "Left", lambda: self.seek(self.head - 1)),
                ("1 フレーム進む", "Right", lambda: self.seek(self.head + 1)),
                ("先頭へ", "Home", lambda: self.seek(0)),
                ("末尾へ", "End", lambda: self.seek(m.length(self.s))),
                ("全体を表示", "\\", self.timeline.fit),
            ],
        )
        menu("ヘルプ", [("使い方", "F1", self.help), ("SilenceCut について", "", self.about)])

    def note(self, text):
        self.status.setText(str(text).replace("\n", " ")[:116])
        self.status.setToolTip(str(text))

    def help(self):
        QMessageBox.information(
            self,
            "SilenceCut の使い方",
            "1. 素材フォルダを選択。Ctrl キーで複数の動画を選び、一次編集で順番と無音を確認します。\n\n"
            "2. タイムラインに動画・画像をドラッグ。V5 が最前面。音声は A レーンへ。クリップ端をドラッグして長さを調整します。\n\n"
            "映像をダブルクリックして伸縮・切り抜き。四隅で拡大縮小、辺で横幅や高さを変更。切り抜きでは残す範囲を囲みます。\n\n"
            "動画・画像を選んで「マスク」で範囲を囲むと、モザイク・ぼかし・切り抜きができます。◇ で最初のキーを追加し、別の時刻で枠を動かすと位置と大きさが変化します。\n\n"
            "動画・画像・字幕のマスクはクリップ内の水色の帯で操作します。帯の両端で長さを調整、ダブルクリックで編集、帯を選んで Delete でマスクのみ削除します。\n\n"
            "「ドッキング解除」で効果を止めて作品に保管します。移動先を選んで「未接続マスク」から付け替えられます。\n\n"
            "外部の dictionary.tsv を保存して閉じ、「字幕再編」で文字色・サイズ増減・伏字を確認して適用します。音声や編集用の原文は変わりません。\n\n"
            "動画・画像・字幕を選ぶと右上で不透明度を変更できます。水色の帯を選ぶとマスクだけを調整できます。\n\n"
            "Shift+K でキーフレーム。◇で現在の値を記録し、別の時刻で倍率・位置・音量を変更。Alt＋クリックでも追加できます。\n\n"
            "T で字幕を追加。文字を選ぶと選択部分の文字色とサイズを変更できます。編集 → 環境設定で既定のフォントを選択できます。追加した書体は使用した作品の fonts/ に保存し、assets.yml に記録します。\n\n"
            "時間の範囲指定は R または Shift＋ドラッグ。上のボタンで、選んだ区間だけを残すか削除します。Esc で解除。\n\n"
            "3. 目盛りをクリックでシーク。Space で再生。重い素材はプログラム右上で「軽量」に切り替えます。Ctrl+K で分割、Shift+Delete で詰めて削除。\n\n"
            "4. 鍵はロック、目は表示、M はミュート、S はソロ。音量はプロパティで設定。Ctrl+S で保存します。セットアップ版の初回保存では作品名を指定できます。\n\n"
            "5. Ctrl+M で書き出し。原本参照の受け渡しは「ファイル」から OTIO を選択してください。",
        )

    def about(self):
        QMessageBox.information(
            self,
            f"SilenceCut {__version__}",
            "ローカル非破壊動画編集　／　Windows x64\n"
            "本体は GNU GPL v3.0 のもとで再配布・改変できます。無保証です。\n"
            "使用技術　Qt for Python ・ PyAV ・ FFmpeg ・ NumPy ・ OpenTimelineIO\n"
            "利用条件と著作権表示は LICENSE と THIRD_PARTY.md を参照してください。",
        )

    def change_play(self):
        self.reverse.stop()
        self.source.player.pause()

    def change_quality(self, *_):
        playing = self.program.playing()
        self.schedule_frame()
        if playing:
            self.program.start()

    def change_source(self, state):
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self.pause()

    def selection_mode(self):
        self.timeline.clear_range()
        self.timeline.ranging = False
        self.timeline.razor = False
        self.range_button.setChecked(False)
        self.razor.setChecked(False)
        self.pointer.setChecked(True)

    def razor_mode(self):
        self.selection_mode()
        self.timeline.razor = True
        self.razor.setChecked(True)
        self.pointer.setChecked(False)

    def range_mode(self):
        self.selection_mode()
        self.timeline.ranging = True
        self.pointer.setChecked(False)
        self.range_button.setChecked(True)
        self.note("クリップ上を左右にドラッグして、残す・削除する範囲を選んでください。")

    def show_range(self):
        span = self.timeline.span
        self.tool_pages.setCurrentIndex(1 if span else 0)
        if span:
            c, lo, hi = span
            self.range_mask.setVisible(c["track"].startswith(("T", "V")))
            self.range_dock.setVisible(bool(self.p.get("undocked_masks")) and c["track"].startswith(("T","V")))
            edge = lo if self.timeline.drag and lo < self.timeline.drag[3] else hi - 1
            if self.head != edge or self.program.playing():
                self.seek(edge)
            tracks = " + ".join(x["track"] for x in m.group(self.s, c))
            self.range_text.setText(
                f"{tracks}    {m.timecode(lo, self.s)}  –  {m.timecode(hi, self.s)}    {hi - lo} f"
            )

    def cut_range(self, action):
        if not self.timeline.span:
            return
        c, lo, hi = self.timeline.span
        self.selection_mode()
        self.seek(lo)
        self.change(lambda p: m.edit_range(m.active(p), p["assets"], c["id"], lo, hi, action), select=True)

    def refresh(self, rebuild=False, fit=False):
        self.sync = True
        seq = self.s
        self.seqmenu.clear()
        self.seqmenu.addItems([x["name"] for x in self.p["sequences"]])
        self.seqmenu.setCurrentIndex(self.p["active"])
        self.head = min(self.head, m.length(seq))
        self.selected = [i for i in self.selected if any(c["id"] == i for c in seq["clips"])]
        self.title.setText(
            (self.folder.name if self.folder else seq["name"] if seq["clips"] else "名称未設定")
            + ("  •" if self.dirty else "")
        )
        self.setWindowTitle("SilenceCut 手動導入版    —    " + self.title.text())
        self.undo.setEnabled(bool(self.history.past))
        self.redo.setEnabled(bool(self.history.future))
        self.export_button.setEnabled(bool(seq["clips"]))
        self.title_button.setEnabled(bool(seq["clips"]))
        self.transform_button.setEnabled(any(c["track"].startswith("V") for c in seq["clips"]))
        self.mask_button.setEnabled(self.transform_button.isEnabled() or any("caption" in c for c in seq["clips"]))
        self.demo.setVisible(not self.p["assets"])
        self.timeline.bind(seq, self.p["assets"], self.waves, self.selected, self.head)
        if fit and seq["clips"]:
            QTimer.singleShot(0, self.timeline.fit)
        self.duration.setText(f"{float(m.rate(seq)):.3f} fps   /   {m.length(seq)} f")
        self.program.title.setText("プログラム   " + fit_text(seq["name"], 22))
        if rebuild:
            self.fill_bin()
        self.sync = False
        key = self.timeline.mask_key
        if key and self.selected == [key[0]] and not any(
            part["id"] == key[1] for part in clip_masks.parts(m.clip(self.s, key[0]))
        ):
            # マスクの取り消し直後に Delete で本体が削除されることを防ぐ。
            self.selected = []
        self.pick(self.selected, False, key if key and self.selected == [key[0]] else None)
        self.schedule_frame()
        self.load_wave()

    def change(self, fn, fit=False, rebuild=False, select=False):
        if self.sync:
            return
        try:
            self.pause()
            old = self.p
            out = self.history.apply(fn)
            if old is self.p:
                return
            self.invalidate()
            if select:
                self.selected = [out] if out else []
            self.dirty = True
            self.refresh(rebuild, fit)
        except Exception as exc:
            self.pick(self.selected, False)
            error(self, exc)

    def history_step(self, redo):
        if self.busy:
            return
        self.invalidate()
        self.history.undo(redo)
        self.dirty = True
        self.refresh(True)
        self.note("やり直しました。" if redo else "元に戻しました。")

    def change_sequence(self, i):
        if not self.sync and i >= 0 and i != self.p["active"]:
            self.head = 0
            self.change(lambda p: p.update(active=i), fit=True)

    def new_sequence(self):
        name, ok = QInputDialog.getText(
            self, "シーケンス", "名前", text=f"シーケンス {len(self.p['sequences']) + 1}"
        )
        if ok and name.strip():

            def create(p):
                p["sequences"].append(m.sequence(name.strip(), self.s["fps"]))
                p["active"] = len(p["sequences"]) - 1

            self.head = 0
            self.change(create)

    def pick(self, ids, focus=True, mask_key=None):
        self.timeline.mask_key = None
        self.selected = ids[:]
        self.timeline.selected = self.selected
        self.timeline.viewport().update()
        if focus and ids:
            if self.tabs.currentWidget() is not self.key_area:
                self.tabs.setCurrentIndex(0)
            self.timeline.setFocus()
        self.sync = True
        c = m.clip(self.s, ids[-1]) if ids else None
        audio = self.audio_clip()
        title = bool(c and c["track"] in captions.LANES)
        if c and mask_key and any(part["id"] == mask_key[1] for part in clip_masks.parts(c)):
            self.timeline.mask_key = mask_key
        self.detach_button.setVisible(bool(self.timeline.mask_key))
        count = len(self.p.get("undocked_masks", ()))
        self.pool_button.setText(f"未接続マスク  {count}")
        self.pool_button.setVisible(bool(count))
        visible = bool(c and c["track"].startswith(("V","T")) and len(ids) == 1)
        self.opacity_bar.setVisible(visible)
        if visible:
            item = clip_masks.find(c, mask_key[1])["mask"] if self.timeline.mask_key else c
            who = "マスク" if self.timeline.mask_key else "字幕" if title else (
                "画像" if self.p["assets"][c["asset"]].get("still") else "動画")
            self.opacity_label.setText(who + " 不透明度")
            self.opacity_bar.setEnabled(not self.s["tracks"][c["track"]]["lock"])
            self.opacity_slider.setValue(item.get("opacity", 100))
            self.opacity.setValue(item.get("opacity", 100))
        self.keys.bind(c)
        self.subtitle_panel.bind(self.s, c if title else None)
        if title:
            self.tabs.setCurrentWidget(self.subtitle_panel)
            self.selected_name.setText(c["track"] + "    " + captions.display(c)["text"].replace("\n", " ")[:30])
        else:
            self.selected_name.setText(
                (c["track"] + "    " + fit_text(self.p["assets"][c["asset"]]["file"], 30))
                if c
                else "クリップ未選択"
            )
        for w, val in [
            (self.inbox, c["in"] if c else 0),
            (self.outbox, c["in"] + c["length"] if c else 0),
            (self.atbox, c["at"] if c else 0),
        ]:
            w.setEnabled(c is not None)
            w.setValue(val)
        self.clip_db.setEnabled(audio is not None)
        if self.timeline.mask_key:
            self.atbox.setEnabled(False)
            self.inbox.setEnabled(False)
            self.outbox.setEnabled(False)
            audio = None
            self.clip_db.setEnabled(False)
            part = clip_masks.find(c, mask_key[1])
            self.selected_name.setText(c["track"] + "　" + masks.MODES[part["mask"]["mode"]] + "　ドッキング中")
        if c and (title or self.p["assets"][c["asset"]].get("still")):
            self.inbox.setEnabled(False)
        self.clip_db.setValue(audio["db"] if audio else 0.0)
        if audio:
            self.audio_lane.setCurrentText(audio["track"])
        self.track_value()
        self.master_db.setValue(self.s["master_db"])
        self.auto.setText(
            f"自動補正　クリップ {audio['correction_db'] if audio else 0:+.1f}  ／  全編 {self.s['correction_db']:+.1f} dB"
        )
        self.sync = False

    def key_tab_changed(self, *_):
        if hasattr(self, "timeline"):
            self.timeline.key_mode = self.tabs.currentWidget() is self.key_area
            self.timeline.background_key = None
            self.timeline.viewport().update()
            if self.timeline.key_mode:
                self.keys.refresh()

    def open_keys(self):
        self.selection_mode()
        self.tabs.setCurrentWidget(self.key_area)
        self.note("◇ で記録。別の位置で値を変更します。Alt＋クリックで追加、◆を右クリックで削除。")

    def key_action(self, ident, frame, changes, options):
        if self.busy or self.sync:
            return
        c = m.clip(self.s, ident)
        if self.s["tracks"][c["track"]]["lock"]:
            return self.note(c["track"] + " はロックされています。")
        if not self.keys.clip or self.keys.clip["id"] != ident:
            self.pick([ident], False)
            self.keys.choose(c["track"][0])
        self.open_keys()
        self.seek(c["at"] + frame)
        self.change(lambda p: m.edit_key(p, ident, frame, changes, **options))
        self.note(f"{c['track']}　キーフレーム　{m.timecode(self.head, self.s)}　Space で再生　／　Ctrl+Z で元に戻す")

    def track_value(self, *args):
        self.lane_db.setValue(self.s["tracks"][self.audio_lane.currentText()]["db"])

    def audio_clip(self):
        if self.selected:
            return next(
                (x for x in m.group(self.s, m.clip(self.s, self.selected[-1])) if x["track"][0] == "A"),
                None,
            )

    def set_gain(self, kind):
        if self.sync:
            return
        audio = self.audio_clip()

        def change(p):
            s = m.active(p)
            if kind == "master":
                s["master_db"] = self.master_db.value()
            elif kind == "lane":
                tr = self.audio_lane.currentText()
                m.unlocked(s, tr)
                s["tracks"][tr]["db"] = self.lane_db.value()
            elif audio:
                m.unlocked(s, audio["track"])
                m.clip(s, audio["id"])["db"] = self.clip_db.value()

        self.change(change)

    def reset_gains(self):
        def reset(p):
            s = m.active(p)
            tr = self.audio_lane.currentText()
            m.unlocked(s, tr)
            s["tracks"][tr]["db"] = 0.0
            s.update(master_db=0.0, correction_db=0.0)
            if a := self.audio_clip():
                m.unlocked(s, a["track"])
                m.clip(s, a["id"]).update(db=0.0, correction_db=0.0)

        self.change(reset)

    def configure_tools(self):
        from . import external

        if self.busy:
            return
        self.pause()
        self.source.player.pause()
        try:
            if external.configure(self):
                self.note("FFmpeg の設定を保存しました。次回起動時から使用します。")
        except Exception as exc:
            error(self, exc)

    def preferences(self):
        if self.busy:
            return
        self.pause()
        self.source.player.pause()
        dlg = FontPreferences(self)
        try:
            if dlg.exec():
                face = self.font_library.default
                name = face["family"] + "  " + face["style"] if face else "標準設定"
                self.note("新しい字幕の既定フォントを保存しました。　" + name)
        finally:
            dlg.deleteLater()

    def auto_captions(self):
        from .speech_ui import Generate

        if self.busy or not self.root or not any(c["track"].startswith("A") for c in self.s["clips"]):
            return self.note("会話の音声をタイムラインに置いてください。")
        if self.auto_dialog is None:
            self.auto_dialog = Generate(self)
        self.auto_dialog.show()
        self.auto_dialog.raise_()
        self.auto_dialog.activateWindow()

    def transcript_view(self):
        from .speech_ui import Transcript

        if self.busy or not self.root or not self.s.get("speech"):
            return self.note("先に「自動字幕を生成」を実行してください。")
        self.pause()
        self.source.player.pause()
        try:
            dlg = Transcript(self)
            dlg.exec()
            dlg.deleteLater()
        except Exception as exc:
            error(self, exc)

    def caption_tool(self, action):
        from .speech_ui import caption_tool

        if not self.busy:
            self.pause()
            try:
                caption_tool(self, action)
            except Exception as exc:
                error(self, exc)

    def subtitle(self, ident=None, n=None):
        if self.busy or not self.root or not self.s["clips"]:
            return self.note("動画または画像をタイムラインに置いてから字幕を追加してください。")
        lane = ident if ident in captions.LANES else "T1"
        if ident in captions.LANES:
            ident = None
        elif ident:
            lane = m.clip(self.s, ident)["track"]
        elif n is None and self.selected:
            selected = m.clip(self.s, self.selected[-1])
            if selected["track"] in captions.LANES:
                lane = selected["track"]
        if self.s["tracks"].get(lane, {}).get("lock"):
            return self.note(f"字幕レーン {lane} のロックを解除してください。")
        self.pause()
        if self.source.playing():
            self.source.player.pause()
        span = self.timeline.span if n is None else None
        self.selection_mode()
        n = self.head if n is None else n
        try:
            while True:
                sequence = self.s
                total = m.length(sequence)
                n = max(0, min(n, total - 1))
                items = sorted((c for c in sequence["clips"] if c["track"] == lane), key=lambda c: c["at"])
                current = (
                    m.clip(sequence, ident)
                    if ident
                    else next((c for c in items if c["at"] <= n < m.end(c)), None)
                )
                if span and span[0]["track"] == lane:
                    current = span[0]
                elif span:
                    current = None
                if current:
                    at, stop = current["at"], m.end(current)
                    settings = current["caption"]
                    if not at <= n < stop:
                        n = at
                else:
                    if span:
                        _, at, stop = span
                        n = at
                    else:
                        at = n
                        stop = min(
                            total,
                            n + max(1, round(3 * m.rate(sequence))),
                            next((c["at"] for c in items if c["at"] > n), total),
                        )
                    prior = next((c for c in reversed(items) if m.end(c) <= at), None)
                    settings = new_style(self.font_library, lane, prior)
                cid = current["id"] if current else None
                self.seek(n)
                spec = render.small(
                    (self.p["export"] or render.presets())[self.checked[0] if self.checked else 0], 1280
                )

                def background(job, sequence=sequence, n=n, spec=spec, cid=cid):
                    pool = preview.DecoderPool()
                    try:
                        other = dict(sequence, clips=[x for x in sequence["clips"] if x["id"] != cid])
                        plan = preview.Plan(self.root, self.p["assets"], other, dict(spec, burn=True))
                        return pool.picture(preview.Session(plan, n, n + 1, cancelled=job.stop), n)
                    finally:
                        pool.close()

                base = run_job(self, "字幕の背景を準備中", background)
                portrait = spec["height"] > spec["width"]
                if current and portrait:
                    settings = current.get("portrait", settings)
                dlg = SubtitleEditor(self, settings, at, stop, base, cid, lane)
                dlg.setWindowTitle(dlg.windowTitle() + ("　／　縦向き" if portrait else "　／　横向き"))
                try:
                    if not dlg.exec():
                        return
                    at, stop = dlg.start.value(), dlg.stop.value()
                    value = dlg.settings
                    advance = dlg.advance
                finally:
                    dlg.deleteLater()
                self.change(lambda p, params=(at, stop, value, cid, lane, portrait): m.set_caption(p, *params), select=True)
                if lane not in self.s["tracks"]:
                    return
                self.timeline.verticalScrollBar().setValue(0)
                self.seek(at)
                self.note(
                    f"{lane} は非表示です。目のボタンで表示できます。"
                    if self.s["tracks"][lane]["off"]
                    else "字幕を反映しました。字幕をダブルクリックで再編集、両端のドラッグで長さを変更できます。"
                )
                if not advance or stop >= m.length(self.s):
                    return
                ident, span, n = None, None, stop
        except Exception as exc:
            error(self, exc)

    def adjust_at(self, x, y):
        spec = self.preview_spec()
        n = min(self.head, m.length(self.s) - 1)
        for c in reversed(captions.visible(self.s, spec)):
            if c["at"] <= n < m.end(c):
                img, l, t = captions.paint(captions.display(c), spec["width"], spec["height"])
                if l <= x * spec["width"] < l + img.width() and t <= y * spec["height"] < t + img.height():
                    return self.subtitle(c["id"], n)
        for c in sorted(self.s["clips"], key=lambda c: c["track"], reverse=True):
            if (
                not c["track"].startswith("V")
                or self.s["tracks"][c["track"]]["off"]
                or not c["at"] <= n < m.end(c)
            ):
                continue
            a = self.p["assets"][c["asset"]]
            l, t, w, h = geometry.destination(a, spec, keyframes.visual(c, n))
            if (l <= x * spec["width"] < l + w and t <= y * spec["height"] < t + h) or (
                not c.get("visual") and not c.get("keyframes") and not a.get("still")
            ):
                return self.adjust(c["id"], n)
        self.note("編集する動画・画像の上をダブルクリックしてください。")

    def pick_mask(self, ident, part):
        self.pick([ident], True, (ident, part))
        self.note("マスク単体　帯の両端で長さを調整　／　帯をダブルクリックで編集　／　Delete でマスクのみ削除")

    def detach_mask(self):
        if self.busy:
            return
        key = self.timeline.mask_key
        if not key:
            return self.note("クリップ内の水色の帯を選択してから「ドッキング解除」を押してください。")
        old = self.p
        self.change(lambda p: m.undock_mask(p, *key))
        if old is not self.p:
            self.pick([])
            self.note("ドッキングを解除しました。効果は停止中です。移動先を選び「未接続マスク」から再利用できます。")

    def attach_mask(self):
        if not self.busy:
            self.pause()
            dock_dialog(self)

    def change_mask(self, ident, part, op, pos, **kw):
        result = []
        def run(p):
            result.append(m.edit_mask(p, ident, part, op, pos, **kw))
        self.change(run)
        if not result:
            return
        if result[0]:
            self.pick_mask(ident, result[0])
            tr = m.clip(self.s, ident)["track"]
            bar = self.timeline.verticalScrollBar()
            y = self.timeline.ytop(self.timeline.names.index(tr))
            if y < 32 or y + self.timeline.row > self.timeline.viewport().height():
                bar.setValue(bar.value() + y - 32)
        else:
            self.pick([])
            self.note("マスクのみ削除しました。Ctrl＋Z で元に戻せます。")

    def open_mask(self, ident, part=None, n=None):
        if self.busy or not self.root:
            return
        self.pause()
        self.source.player.pause()
        try:
            c = m.clip(self.s, ident)
            m.unlocked(self.s, c["track"])
            span = self.timeline.span
            n = self.head if n is None else n
            if not c["at"] <= n < m.end(c):
                n = c["at"]
            if part:
                entry = clip_masks.find(c, part)
                lo, hi = entry["at"], clip_masks.end(entry)
            elif span and span[0]["id"] == ident:
                lo, hi = span[1]-c["at"], span[2]-c["at"]
                if any(a["at"] < hi and lo < clip_masks.end(a) for a in clip_masks.parts(c)):
                    return self.note("既存のマスクと重なります。クリップ内の帯をダブルクリックで編集できます。")
            else:
                lo, hi, part = clip_masks.slot(c, n-c["at"])
            mask = clip_masks.find(c, part)["mask"] if part else None
            start = c["at"] + lo
            n = max(start, min(n, c["at"] + hi - 1))
            spec = render.small((self.p["export"] or render.presets())[self.checked[0] if self.checked else 0], 1280)
            title = c["track"] in captions.LANES
            clip = dict(c, at=start, length=hi-lo)
            clip.pop("masks", None)
            clip["visual"] = dict(c.get("visual") or geometry.defaults())
            if title:
                if spec["height"] > spec["width"]:
                    clip["caption"] = c.get("portrait", c["caption"])
            else:
                if c["asset"] in self.missing:
                    raise ValueError("原本を再リンクしてください。")
                if not self.p["assets"][c["asset"]].get("still"):
                    clip["in"] += lo
                if c.get("keyframes"):
                    clip["keyframes"] = [dict(point, frame=point["frame"]-lo) for point in c["keyframes"]]
            if mask:
                clip["visual"]["mask"] = mask
            back, source = run_job(self, "字幕を準備中" if title else "映像を準備中",
                lambda j: preview.capture(self.root, self.p["assets"], self.s, spec, clip, n, j))
            lane = self.s["tracks"][c["track"]]
            warning = "選択した字幕だけを加工します。" if title else "選択した映像だけを加工します。"
            warning += "上のレーンは一時的に隠しています。"
            if lane["off"] or (title and not spec.get("burn", True)):
                warning = "このクリップは非表示です。ここでは表示して編集します。"
            dialog = MaskEditor(self, clip, spec, n, back, source, warning)
            try:
                if dialog.exec():
                    self.selection_mode()
                    self.change_mask(ident, part, "put", start, stop=c["at"]+hi, mask=dialog.mask)
                    self.seek(start + dialog.frame)
            finally:
                dialog.deleteLater()
        except Exception as exc:
            error(self, exc)

    def adjust(self, ident=None, n=None, *, mask=False):
        if self.busy or not self.root:
            return
        if not ident:
            if self.selected:
                selected = m.clip(self.s, self.selected[-1])
                ident = selected["id"] if mask and selected["track"] in captions.LANES else next(
                    (c["id"] for c in m.group(self.s, selected) if c["track"].startswith("V")), None
                )
            elif mask:
                n = min(self.head, m.length(self.s) - 1)
                layers = [c for c in self.s["clips"] if c["track"].startswith("V")
                          and not self.s["tracks"][c["track"]]["off"] and c["at"] <= n < m.end(c)]
                if layers:
                    ident = max(layers, key=lambda c: int(c["track"][1:]))["id"]
                else:
                    return self.note("マスクを重ねる字幕・動画・画像を選択してください。")
            else:
                return self.adjust_at(0.5, 0.5)
        if not ident:
            return self.note("タイムラインから動画・画像を選択してください。")
        if mask:
            key = self.timeline.mask_key
            return self.open_mask(ident, key[1] if key and key[0] == ident else None, n)
        self.pause()
        self.source.player.pause()
        try:
            c = m.clip(self.s, ident)
            m.unlocked(self.s, c["track"])
            if c["asset"] in self.missing:
                raise ValueError("原本を再リンクしてください。")
            if n is None:
                n = max(c["at"], min(self.head, m.end(c) - 1)) if self.tabs.currentWidget() is self.key_area else (
                    self.head if c["at"] <= self.head < m.end(c) else c["at"]
                )
            n = max(c["at"], min(n, m.end(c) - 1))
            self.pick([ident])
            self.seek(n)
            spec = render.small(
                (self.p["export"] or render.presets())[self.checked[0] if self.checked else 0], 1280
            )
            a = self.p["assets"][c["asset"]]
            back, source = run_job(
                self,
                "映像を準備中",
                lambda j: preview.capture(self.root, self.p["assets"], self.s, spec, c, n, j),
            )
            warning = ""
            if self.s["tracks"][c["track"]]["off"]:
                warning = "このトラックはタイムラインで非表示です。"
            elif any(
                item["track"] > c["track"]
                and not self.s["tracks"][item["track"]]["off"]
                and item["at"] <= n < m.end(item)
                for item in self.s["clips"]
            ):
                warning = "編集画面では上のトラックを一時的に隠しています。"
            animated = bool(c.get("keyframes") or self.tabs.currentWidget() is self.key_area)
            current = dict(c, visual=keyframes.visual(c, n))
            dlg = Transform(self, a, spec, current, m.timecode(n, self.s), back, source, warning)
            dlg.key_record.setChecked(animated)
            dlg.key_record.setEnabled(not c.get("keyframes"))
            try:
                if dlg.exec():
                    def apply(p):
                        if dlg.key_record.isChecked():
                            base = dict(c.get("visual") or geometry.defaults(), crop=dlg.visual["crop"])
                            m.set_visual(m.active(p), p["assets"], ident, base)
                            return m.edit_key(p, ident, n-c["at"], {k: dlg.visual[k] for k in keyframes.VIDEO})
                        visual = dict(dlg.visual)
                        if "mask" in visual and "masks" in c:
                            visual.pop("mask")
                        elif "mask" in visual:
                            visual["mask"] = c["visual"]["mask"]
                        return m.set_visual(m.active(p), p["assets"], ident, visual)

                    self.change(apply, select=True)
                    if dlg.key_record.isChecked():
                        self.open_keys()
                    self.note("映像を調整しました。Space で再生　／　Ctrl+Z で元に戻す")
            finally:
                dlg.deleteLater()
        except Exception as exc:
            error(self, exc)

    def trim_input(self, op):
        if self.sync or not self.selected:
            return
        c = m.clip(self.s, self.selected[-1])
        target = (
            self.atbox.value()
            if op == "move"
            else c["at"] - c["in"] + (self.inbox if op == "left" else self.outbox).value()
        )
        self.operation(c["id"], op, target, "")

    def do(self, op):
        if self.timeline.mask_key:
            if op in ("split", "delete", "ripple"):
                return self.change_mask(*self.timeline.mask_key, op, self.head)
            return self.note("マスクを編集するには帯をダブルクリックしてください。")
        if self.timeline.span and op in ("delete", "ripple"):
            return self.cut_range(op)
        if self.selected:
            self.operation(self.selected[-1], op, self.head, "")
        elif op == "split":
            options = [
                x
                for x in self.s["clips"]
                if x["at"] < self.head < m.end(x) and not self.s["tracks"][x["track"]]["lock"]
            ]
            if options:
                self.operation(options[0]["id"], op, self.head, "")
        else:
            self.note("タイムラインでクリップを選択してください。")

    def operation(self, ident, op, pos, dest):
        partner = self.selected[-2] if len(self.selected) == 2 else None

        def run(p):
            s = m.active(p)
            if op in ("delete", "ripple", "split") and len(self.selected) > 1 and ident in self.selected:
                targets = sorted((m.clip(s, i) for i in self.selected), key=lambda x: -x["at"])
                done = set()
                for c in targets:
                    if c["id"] in done:
                        continue
                    done.update(x["id"] for x in m.group(s, c))
                    if op != "split" or c["at"] < pos < m.end(c):
                        m.edit(s, p["assets"], c["id"], op, pos)
                return None
            return m.edit(s, p["assets"], ident, op, pos, dest, partner)

        self.change(run, select=True)

    def switch(self, tr, key):
        def toggle(p):
            lane = m.active(p)["tracks"][tr]
            lane[key] = not lane[key]

        self.change(toggle)
        if tr[0] == "A":
            self.audio_lane.setCurrentText(tr)

    def place(self, key, tr, n):
        if key in self.missing:
            return error(self, "原本を再リンクしてください。")

        def put(p):
            s = m.active(p)
            if not s["clips"] and p["assets"][key]["video"] and not p["assets"][key].get("still"):
                s["fps"] = p["assets"][key]["fps"]
            return m.add(s, p["assets"], key, tr, n, pair=self.pair.isChecked())

        self.change(put, fit=not self.s["clips"], select=True)

    def append_clip(self):
        key = self.current_key()
        if not key:
            return
        if self.p["assets"][key]["video"]:
            self.place(key, "V1", m.length(self.s))
        else:
            used = {x["track"] for x in self.s["clips"]}
            lane = next(
                (
                    k
                    for k in self.s["tracks"]
                    if k[0] == "A" and k not in used and not self.s["tracks"][k]["lock"]
                ),
                None,
            )
            self.place(key, lane or "A1", 0 if lane else m.length(self.s))

    def current_key(self):
        item = self.bin.currentItem()
        return item.data(USER) if item else None

    def filter_bin(self, txt):
        for i in range(self.bin.count()):
            item = self.bin.item(i)
            item.setHidden(txt.lower() not in item.text().lower())

    def icon(self, key, a):
        if key in self.thumbs:
            return self.thumbs[key]
        pix = QPixmap(130, 76)
        colors = a.get("color", {}).get("palette") or ["#32536a" if a["video"] else "#265748"]
        pix.fill(QColor(colors[0]))
        painter = QPainter(pix)
        for i, col in enumerate(colors):
            painter.fillRect(i * 26, 68, 26, 8, QColor(col))
        painter.setPen(QColor("#f2f4f8"))
        painter.setFont(QFont("Segoe UI Symbol", 16))
        painter.drawText(pix.rect(), CENTER, "▶" if a["video"] else "♫")
        painter.end()
        return QIcon(pix)

    def fill_bin(self):
        prev = self.current_key()
        self.bin.blockSignals(True)
        self.bin.clear()
        self.path.setText(fit_text(str(self.root), 35) if self.root else "フォルダ未選択")
        self.path.setToolTip(str(self.root or ""))
        self.count.setText(str(len(self.p["assets"])) + " 件")
        keys = sorted(
            self.p["assets"], key=lambda k: (not self.p["assets"][k]["video"], self.p["assets"][k]["file"])
        )
        for key in keys:
            a = self.p["assets"][key]
            note = "要再リンク" if key in self.missing else "要確認" if a["warnings"] else ""
            detail = " × ".join(map(str, geometry.dimensions(a))) if a["video"] else "オーディオ"
            duration = "静止画" if a.get("still") else f"{a['seconds']:.2f} 秒"
            line = f"{a['file']}\n{detail}    {duration}   {note}"
            item = QListWidgetItem(self.icon(key, a), line)
            item.setData(USER, key)
            item.setToolTip(a["file"] + "\n" + "\n".join(a["warnings"]))
            if note:
                item.setForeground(QColor("#ffc982"))
            self.bin.addItem(item)
        if keys:
            self.bin.setCurrentRow(keys.index(prev) if prev in keys else 0)
        self.bin.blockSignals(False)
        self.filter_bin(self.search.text())
        self.bin_changed()

    def bin_changed(self):
        key = self.current_key()
        a = self.p["assets"].get(key)
        self.first.setEnabled(
            any(
                a0["video"] and not a0.get("still")
                for a0 in (self.p["assets"][it.data(USER)] for it in self.bin.selectedItems())
            )
        )
        self.addbutton.setEnabled(bool(a))
        self.source.clear("素材を選択")
        self.source.play.setEnabled(not (a and a.get("still")))
        self.source.title.setText("ソース")
        self.url.clear()
        self.colors.clear()
        self.metadata.setText("素材を選択してください。")
        self.asset_note.clear()
        if not a:
            return
        self.source.title.setText("ソース   " + fit_text(Path(a["file"]).name, 22))
        desc = fit_text(a["file"], 40) + f"\n{a['seconds']:.3f} 秒　音声 {len(a['audio'])} 本"
        if a.get("still"):
            width, height = geometry.dimensions(a)
            desc = (
                fit_text(a["file"], 40)
                + f"\n静止画　{width} × {height} px\n初期の長さ 5 秒　両端をドラッグして変更"
            )
        elif a["video"]:
            col = a["color"]
            desc += f"\n{a['width']} × {a['height']}　{a['fps']} fps\n"
            desc += " / ".join(str(col[k] or "不明") for k in ("primaries", "transfer", "matrix", "range"))
            desc += f"　{col['bit_depth'] or '不明'} bit"
            self.colors.setText(
                " ".join(
                    f'<span style="color:{x};font-size:19px">■</span>'
                    for x in col["palette"]
                    if len(x) == 7 and x.startswith("#")
                )
            )
            self.colors.setToolTip(" ".join(col["palette"]))
        self.url.addItems(a["candidates"])
        self.url.setCurrentText(a["source_url"] or "")
        self.asset_note.setText(
            "\n".join(a["warnings"])
            or ("取得元を選択してください。" if len(a["candidates"]) > 1 else "原本の内容は変更しません。")
        )
        self.metadata.setText(desc)
        if key in self.missing:
            self.source.clear("要再リンク")
        elif self.root and a.get("still"):
            try:
                self.source.screen.put(preview.read_still(media.filepath(self.root, a)))
            except Exception as exc:
                self.source.clear("画像を読み取れません")
                self.note(exc)
        elif self.root:
            if not a["video"]:
                self.source.screen.message = "オーディオ"
            self.source.open(media.filepath(self.root, a))

    def correct_url(self):
        key = self.current_key()
        if key:
            url = self.url.currentText().strip() or None
            try:
                valid = not url or (
                    url.startswith(("http://", "https://"))
                    and media.urlsplit(url).netloc
                    and not any(ch.isspace() for ch in url)
                )
            except ValueError:
                valid = False
            if not valid:
                return error(self, "http または https の URL を指定してください。")
            self.change(lambda p: p["assets"][key].update(source_url=url, manual=True))
            self.note("取得元を反映しました。プロジェクト保存時に使用素材一覧を更新します。")

    def choose_root(self):
        path = QFileDialog.getExistingDirectory(self, "素材フォルダを指定", str(self.root or ""))
        if not path:
            return
        path = Path(path).resolve()
        if self.root and self.root != path and self.p["assets"]:
            if storage.used(self.p):
                self.link_to(path)
                return
            if not self.confirm_leave():
                return
            self.replace(m.project(), None, None)
        self.rescan(path)

    def rescan(self, path=None):
        path = path or self.root
        if not path:
            return self.choose_root()
        try:
            self.pause()
            self.stop_workers()
            found, errs = run_job(
                self,
                "素材を読み込み中",
                lambda j: media.scan(
                    path,
                    self.p["assets"],
                    j,
                    [self.outdir] if self.outdir and self.outdir != path else [],
                    self.p["outputs"],
                ),
            )
            if not found and not self.p["assets"]:
                if errs or not Path(path).is_dir():
                    return error(self, "動画・画像・音声が見つかりません。\n" + "\n".join(errs[:4]))
                # ファイルを置く前に選んだ空のフォルダも、案内先と F5 の対象にする。
                self.root = Path(path).absolute()
                self.fill_bin()
                self.note("素材フォルダにファイルを格納して「更新」（F5）を押してください。")
                return
            keep = storage.used(self.p)
            for s in self.p["sequences"]:
                if s.get("primary"):
                    keep.update(x["key"] for x in s["primary"]["items"])
            missing = keep - set(found)
            for k in missing:
                found[k] = self.p["assets"][k]
            self.root = Path(path)
            self.missing = missing
            self.history.past.clear()
            self.history.future.clear()
            self.p["assets"] = found
            self.dirty = True
            self.refresh(True)
            warnings = [a["file"] + "　" + w for a in found.values() for w in a["warnings"]]
            self.note(
                f"{len(found) - len(missing)} 件を読み込みました。素材をタイムラインにドラッグ。動画は「一次編集」で無音を確認できます。"
            )
            if errs or warnings or missing:
                QMessageBox.warning(
                    self,
                    "取り込み結果",
                    f"要再リンク {len(missing)} 件　読み込み失敗 {len(errs)} 件\n"
                    + "\n".join((warnings + errs)[:10]),
                )
        except Exception as exc:
            error(self, exc)

    def primary(self):
        keys = [
            self.bin.item(i).data(USER)
            for i in range(self.bin.count())
            if self.bin.item(i).isSelected() and not self.bin.item(i).isHidden()
        ]
        keys = [
            k
            for k in keys
            if self.p["assets"][k]["video"]
            and not self.p["assets"][k].get("still")
            and k not in self.missing
        ]
        if not keys:
            return error(self, "解析する動画を選択してください。")
        self.pause()
        self.source.player.pause()
        setup = Setup(self, keys)
        if not setup.exec():
            return
        pairs = setup.pairs()
        settings = {k: v.value() for k, v in setup.fields.items()}
        try:
            data, waves = run_job(
                self, "一次編集", lambda j: media.primary(self.root, self.p, pairs, settings, j)
            )
            self.waves.update(waves)
            dlg = Review(self, data, waves)
            if dlg.exec():
                self.head = 0
                self.change(lambda p: m.confirm(p, data), fit=True)
                self.note(
                    f"一次編集を確定しました。{m.length(self.s)} フレーム　／　{m.sec(m.length(self.s), self.s):.3f} 秒　／　「自動字幕」から会話を文字にできます。"
                )
            dlg.deleteLater()
        except Exception as exc:
            error(self, exc)

    def loudness(self):
        if not self.s["clips"]:
            return self.note("音声クリップを配置してください。")
        self.pause()
        self.source.player.pause()
        dlg = Loudness(self)
        if not dlg.exec():
            return
        try:
            selection = dlg.selection()
            goals = dict(target=dlg.target.value(), peak=dlg.peak.value())
            new, report = run_job(
                self,
                "音量を測定",
                lambda j: render.normalize(
                    self.root, self.p["assets"], self.s, selection, goals["target"], goals["peak"], j
                ),
            )
            compare = Compare(self, new, report)
            if compare.exec():

                def accept(p):
                    m.active(p).update(new)
                    p["loudness"] = goals

                self.change(accept)
                self.note("補正を適用しました。" + "　".join(report))
            compare.deleteLater()
        except Exception as exc:
            error(self, exc)

    def pause(self):
        self.reverse.stop()
        self.program.pause()

    def backwards(self):
        if self.head <= 0:
            self.reverse.stop()
            return
        self.seek(self.head - max(1, round(m.rate(self.s) / 6)), False)

    def reverse_play(self):
        self.pause()
        self.reverse.start(165)

    def invalidate(self):
        self.reverse.stop()
        self.program.cancel()

    def schedule_frame(self):
        self.program.load(self.root, self.p["assets"], self.s, self.preview_spec(), self.head)
        if not self.s["clips"]:
            self.timeline.show_frame(0)

    def load_wave(self):
        if self.wave_worker or not self.root:
            return
        p = self.p
        tasks = []
        for key, a in p["assets"].items():
            if key not in self.missing and key not in self.thumbs and a["video"]:
                tasks.append((key, -1))
        for s in [self.s]:
            for c in s["clips"]:
                if not c["track"].startswith("A"):
                    continue
                ident = (c["asset"], c["audio"])
                if ident not in self.waves and ident[0] not in self.missing:
                    tasks.append(ident)
        if not tasks:
            return
        key, index = tasks[0]
        a = p["assets"][key]
        root, s = self.root, self.s

        def work(j):
            path = media.filepath(root, a)
            if index == -1:
                return j.run(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-ss",
                        "0" if a.get("still") else str(min(a["seconds"] * 0.25, 1)),
                        "-protocol_whitelist",
                        "file",
                        "-i",
                        path,
                        "-map",
                        f"0:{a['video_index']}",
                        "-frames:v",
                        "1",
                        "-vf",
                        "scale=130:76:force_original_aspect_ratio=decrease,pad=130:76:(ow-iw)/2:(oh-ih)/2",
                        "-c:v",
                        "png",
                        "-f",
                        "image2pipe",
                        "pipe:1",
                    ]
                )[0]
            return media.analyse_audio(path, a, index, s, p["silence"], j)[2]

        w = Worker(work, self)
        self.wave_worker = w

        def ready():
            self.wave_worker = None
            if not w.job.stop.is_set() and root == self.root and key in self.p["assets"]:
                if index == -1:
                    icon = self.icon(key, a)
                    if w.value:
                        icon = QIcon(QPixmap.fromImage(QImage.fromData(w.value)))
                    self.thumbs[key] = icon
                    for i in range(self.bin.count()):
                        if self.bin.item(i).data(USER) == key:
                            self.bin.item(i).setIcon(icon)
                else:
                    self.waves[key, index] = w.value or []
                    self.timeline.viewport().update()
            w.deleteLater()
            if not self.busy:
                self.load_wave()

        w.finished.connect(ready)
        w.start()

    def seek(self, n, pause=True):
        if pause:
            self.reverse.stop()
        self.program.seek(n)

    def playing_at(self, frame):
        self.head = frame
        self.timeline.show_frame(frame)
        if self.tabs.currentWidget() is self.key_area:
            self.keys.refresh()

    def preview_spec(self):
        spec = (self.p["export"] or render.presets())[self.checked[0] if self.checked else 0]
        return render.small(spec, (1280, 800, 480)[self.quality.currentIndex()])

    def play(self, forward=False):
        if not self.s["clips"]:
            return self.note("タイムラインに素材を配置してください。")
        if self.program.playing() and not forward:
            return self.pause()
        self.program.start()
        self.note("原本からプレビュー　／　Space または K で停止。動きが重いときは右上で「軽量」を選択。")

    def stop_workers(self):
        self.busy = True
        if self.wave_worker:
            self.wave_worker.job.cancel()
            self.wave_worker.wait()
        self.busy = False

    def confirm_leave(self):
        if not self.dirty:
            return True
        ask = QMessageBox(self)
        ask.setWindowTitle("SilenceCut")
        ask.setText("変更を保存しますか？")
        yes = ask.addButton("保存", QMessageBox.ButtonRole.AcceptRole)
        no = ask.addButton("保存せず続行", QMessageBox.ButtonRole.DestructiveRole)
        cancel = ask.addButton("キャンセル", QMessageBox.ButtonRole.RejectRole)
        ask.setDefaultButton(yes)
        ask.setEscapeButton(cancel)
        ask.exec()
        return ask.clickedButton() is no or (ask.clickedButton() is yes and self.save())

    def reset(self):
        if self.confirm_leave():
            self.replace(m.project(), self.default_root, None)
            self.start_note()

    def replace(self, p, root, folder, missing=(), font_folder=None):
        if self.auto_dialog:
            self.auto_dialog.shutdown()
            self.auto_dialog.reject()
        self.program.clear()
        self.stop_workers()
        self.source.clear()
        self.folder, self.root = folder, root
        self.outdir = None
        self.checked = p.get("checked", [0])
        self.history = m.History(p)
        font_errors = self.font_bank.load_project(font_folder or folder, p)
        self.font_library.reload()
        self.waves, self.thumbs = {}, {}
        self.head = 0
        self.selected = []
        self.missing = set(missing)
        self.dirty = False
        self.refresh(True, True)
        self.timeline.setFocus()
        missing_fonts = self.font_bank.missing(p)
        if missing_fonts or font_errors:
            error(
                self,
                "字幕フォントを確認してください。未照合の字幕は仮の書体で表示します。\n"
                + "\n".join(
                    [f["family"] + "　" + f.get("file", "") for f in missing_fonts] + font_errors[:4]
                ),
            )

    def new_project_folder(self):
        if self.project_home:
            dlg = SaveProject(self, self.project_home)
            try:
                return dlg.folder if dlg.exec() else None
            finally:
                dlg.deleteLater()
        path = QFileDialog.getExistingDirectory(
            self, "編集データ専用の空フォルダを選択（新規作成可）", str(self.folder or self.root or "")
        )
        return Path(path) if path else None

    def save(self, as_new=False):
        try:
            folder = self.folder
            if not folder or as_new:
                folder = self.new_project_folder()
                if not folder:
                    return False
                if not available_project_folder(folder):
                    error(
                        self,
                        "新しい保存先には空の専用フォルダか、fonts フォルダだけの場所を指定してください。",
                    )
                    return False
            storage.save(folder, self.p, self.root, self.font_bank)
            if folder != self.folder:
                self.font_bank.folder = folder.resolve()
                self.font_bank.scan(folder / "fonts")
            self.folder = folder
            self.dirty = False
            self.refresh()
            self.note("保存しました　" + str(folder / "project.json"))
            return True
        except Exception as exc:
            error(self, exc)
            return False

    def open_dialog(self):
        filename, _ = QFileDialog.getOpenFileName(
            self, "プロジェクトを開く", str(self.project_home or ""), "編集プロジェクト (project.json)"
        )
        if filename and self.confirm_leave():
            self.open_project(Path(filename).parent)

    def demo_project(self, with_titles=False):
        if not self.confirm_leave():
            return
        demo = media.ROOT / "体験用"
        if not (demo / "編集" / "project.json").is_file():
            from .demo import prepare
            self.pause()
            try:
                run_job(self, "初回のみ　体験用の映像を作成", lambda job: prepare(demo, job))
            except Exception as exc:
                return error(self, exc)
        self.open_project(demo / ("字幕見本" if with_titles else "編集"), demo / "素材", True)
        if with_titles and (items := captions.visible(self.s)):
            self.pick([items[0]["id"]])

    def open_project(self, folder, root=None, demo=False):
        try:
            notices = []
            p = storage.load(folder, notices)
            if not root:
                local = folder / ".silencecut-local.json"
                if local.is_file():
                    guess = Path(json.loads(local.read_text(encoding="utf-8"))["root"])
                    if guess.is_dir():
                        root = guess
            if not root:
                path = QFileDialog.getExistingDirectory(
                    self, "プロジェクトに対応する素材ルートを選択", str(folder)
                )
                if not path:
                    return
                root = Path(path)
            changes, missing = run_job(
                self, "原本を SHA-256 で照合", lambda j: storage.verify(root, p, j, p["assets"], True)
            )
            for key, path in changes.items():
                p["assets"][key]["file"] = path
            self.replace(p, root, None if demo else folder, missing, font_folder=folder)
            if notices:
                QMessageBox.information(self, "旧版の書き出し設定", "\n".join(notices))
            if changes or notices:
                self.dirty = True
            if missing:
                error(self, f"{len(missing)} 件が未照合です。「ファイル」から再リンクしてください。")
            self.note(
                "体験用　T で字幕を追加。映像をダブルクリックで伸縮・切り抜き。Space で再生。"
                if demo
                else "プロジェクトを開きました。"
            )
        except Exception as exc:
            error(self, exc)

    def relink(self):
        path = QFileDialog.getExistingDirectory(self, "新しい素材フォルダを選択", str(self.root or ""))
        if path:
            self.link_to(Path(path))

    def link_to(self, path):
        try:
            p = deepcopy(self.p)
            changes, missing = run_job(
                self, "原本を照合", lambda j: storage.verify(path, p, j, p["assets"], True)
            )
            if storage.used(p).intersection(missing):
                return error(
                    self,
                    "使用中の原本が不一致、未検出、または候補が複数あります。\n"
                    + "\n".join(p["assets"][k]["file"] for k in missing[:10]),
                )
            for key, value in changes.items():
                p["assets"][key]["file"] = value
            self.replace(p, path, self.folder, missing)
            self.dirty = True
            self.refresh()
            self.note(f"使用素材を照合しました。相対パス変更 {len(changes)} 件。保存で確定します。")
        except Exception as exc:
            error(self, exc)

    def verify_active(self, job):
        keys = {c["asset"] for c in self.s["clips"] if c["track"] not in captions.LANES}
        _, missing = storage.verify(self.root, self.p, job, keys)
        if missing:
            raise ValueError(
                "原本の変更または欠落があります。再リンクしてください。\n"
                + "\n".join(self.p["assets"][k]["file"] for k in missing[:8])
            )

    def export(self):
        if not self.s["clips"]:
            return self.note("書き出すクリップがありません。")
        self.pause()
        self.source.player.pause()
        dlg = Export(self)
        if not dlg.exec():
            dlg.deleteLater()
            return
        self.outdir = Path(dlg.dest.text()).resolve()
        self.checked = dlg.selected()
        self.change(lambda p: p.update(export=dlg.specs, checked=self.checked))
        targets = dlg.targets
        only = dlg.only
        dlg.deleteLater()
        if only:
            self.invalidate()
            self.schedule_frame()
            self.note("出力設定を反映しました。先頭の選択形式でプレビューします。")
            return
        try:
            self.batch(targets)
        except Exception as exc:
            error(self, exc)

    def batch(self, targets):
        missing = [
            c["caption"]["font"]["family"]
            for spec, _ in targets
            for c in captions.visible(self.s, spec)
            if not self.font_bank.available(c["caption"]["font"])
        ]
        if missing:
            raise ValueError(
                "字幕フォントが未照合です。字幕の編集画面で追加または変更してください。\n"
                + "\n".join(sorted(set(missing)))
            )
        written = []
        methods = []

        def encode(job):
            self.verify_active(job)
            notify = job.progress
            for i, (spec, path) in enumerate(targets):
                job.check()
                job.progress = lambda n, t, i=i: notify(
                    round((i * 100 + n) / len(targets)), f"{i + 1} / {len(targets)}　{t}"
                )
                render.render(self.root, self.p["assets"], self.s, spec, path, job)
                written.append(path.resolve())
                methods.append(job.encoder_label)

        try:
            run_job(self, "メディアを書き出しています", encode)
        finally:
            for path in written:
                if path.is_relative_to(self.root):
                    rel = path.relative_to(self.root).as_posix()
                    if rel not in self.p["outputs"]:
                        self.p["outputs"].append(rel)
                        self.dirty = True
            self.note(f"書き出し完了 {len(written)} / {len(targets)} 件")
        QMessageBox.information(self, "書き出し完了", "\n\n".join(
            f"{path}\n処理方式　{method}" for path, method in zip(written, methods)
        ))

    def otio(self):
        if not self.s["clips"]:
            return self.note("書き出すクリップがありません。")
        dlg = QDialog(self)
        dlg.setWindowTitle("原本参照の受け渡し　／　OTIO")
        dlg.setLayout(
            box(
                label("原本を参照する編集データを出力します。映像・音声の実体は含みません。"),
                label("受け渡しには原本も必要です。OTIO 内に原本のフルパスが入ります。"),
                label("受け側で再現を保証できない項目", "title"),
                *[label("・" + x) for x in LIMITS],
                controls(dlg, "出力先を選択"),
                vertical=True,
                margin=14,
            )
        )
        if not dlg.exec():
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "OTIO に保存", "Timeline.otio", "OpenTimelineIO (*.otio)"
        )
        if path:
            try:
                run_job(self, "原本を照合", self.verify_active)
                write_otio(self.root, self.p["assets"], self.s, Path(path))
                self.note("OTIO の保存と読み戻しが完了しました。　" + path)
            except Exception as exc:
                error(self, exc)

    def closeEvent(self, event):
        self.pause()
        self.source.player.pause()
        if not self.confirm_leave():
            event.ignore()
            return
        if self.auto_dialog:
            self.auto_dialog.shutdown()
        self.invalidate()
        self.stop_workers()
        self.busy = True
        self.source.clear()
        self.program.shutdown()
        self.font_bank.clear()
        self.temp.cleanup()
        event.accept()
