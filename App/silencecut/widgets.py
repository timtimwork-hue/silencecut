import math
from pathlib import Path

import numpy as np
from PySide6.QtCore import QMimeData, QRect, QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDrag, QFont, QImage, QLinearGradient, QPainter
from PySide6.QtMultimedia import (
    QAudioBufferOutput,
    QAudioFormat,
    QAudioOutput,
    QMediaPlayer,
    QVideoSink,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .media import Cancelled, Job
from .timeline import CENTER, MIME

STYLE = """
* {color:#e2e4e7; font-family:"Yu Gothic UI"; font-size:13px;}
QMainWindow,QDialog,QWidget {background:#232426;}
QMenuBar,QMenuBar::item,QMenu {background:#242527;}
QMenu::item:selected,QMenuBar::item:selected {background:#43566d;}
QMenu::item {padding:5px 22px;}
QSplitter {background:#101113;} QSplitter::handle {background:#101113;}
QWidget#panel {background:#232426;border:1px solid #343538;}
QLabel#title {font-size:13px;font-weight:600;color:#f5f5f6;padding:1px 0 5px;border-bottom:2px solid #bbbbbd;}
QLabel#hint {color:#a5aab1;font-size:12px;}
QLabel#time {font-family:"Consolas";font-size:14px;color:#64b4ff;}
QLabel#active {padding:7px 8px;border-bottom:2px solid #59aaff;font-weight:600;}
QLabel#tag {color:#95ccff;background:#2b4054;padding:3px 6px;border-radius:3px;}
QPushButton {border:1px solid transparent;padding:4px 9px;background:#3a3b3e;border-radius:4px;min-height:17px;}
QPushButton:hover {background:#505256;color:#fff;}
QPushButton:pressed,QPushButton:checked {background:#345a80;color:#99d4ff;}
QPushButton:disabled {color:#74777b;background:#2e2f32;}
QPushButton#primary {background:#2985e1;color:#ffffff;font-weight:600;padding:5px 13px;}
QPushButton#primary:hover {background:#4098ef;}
QPushButton#primary:disabled {background:#37526a;color:#9eaab6;}
QPushButton#flat {background:transparent;color:#d6d8dc;padding:3px 6px;}
QPushButton#flat:hover,QPushButton#flat:checked {background:#394554;color:#8ecbff;}
QPushButton#transport {font-family:"Segoe UI Symbol"; font-size:15px;background:transparent;padding:2px 6px;}
QPushButton#transport:hover {background:#3d4148;color:#72baff;}
QLineEdit,QSpinBox,QDoubleSpinBox,QComboBox {background:#17181a;border:1px solid #434549;border-radius:3px;padding:4px;selection-background-color:#307bba;min-height:17px;}
QLineEdit:focus,QComboBox:focus,QSpinBox:focus,QDoubleSpinBox:focus {border-color:#509be3;}
QSpinBox,QDoubleSpinBox {color:#67baff;}
QListWidget,QTableWidget,QTreeWidget,QAbstractItemView {background:#1c1d1f;border:0;alternate-background-color:#252629;outline:0;selection-background-color:#354d66;selection-color:#ffffff;gridline-color:#383a3f;}
QListWidget::item {padding:4px;border-bottom:1px solid #2b2c2e;}
QListWidget::item:selected {background:#394e64;}
QHeaderView::section {background:#323438;border:0;border-right:1px solid #222;padding:4px;}
QScrollArea,QAbstractScrollArea {border:0;}
QScrollBar:horizontal {height:12px;background:#191a1b;} QScrollBar:vertical {width:11px;background:#191a1b;}
QScrollBar::handle {background:#505357;border-radius:4px;min-width:23px;min-height:18px;}
QScrollBar::add-line,QScrollBar::sub-line {border:0;width:0;height:0;}
QScrollBar::add-page,QScrollBar::sub-page {background:none;}
QSlider::groove:horizontal {height:3px;background:#505357;border-radius:1px;}
QSlider::handle:horizontal {width:11px;height:11px;margin:-4px 0;background:#bfc6cf;border-radius:5px;}
QSlider::sub-page:horizontal {background:#5198d8;}
QTabWidget::pane {border:0;border-top:1px solid #424447;}
QTabBar::tab {background:#232426;color:#aeb3bb;padding:6px 9px;}
QTabBar::tab:selected {color:white;border-bottom:2px solid #b7bec5;}
QGroupBox {border:1px solid #404247;border-radius:4px;margin-top:11px;padding-top:10px;}
QGroupBox::title {subcontrol-origin:margin;left:8px;padding:0 4px;}
QToolTip {background:#33373b;color:#fff;padding:4px;border:1px solid #52565b;}
QProgressBar {background:#151618;border:0;text-align:center;min-height:17px;}
QProgressBar::chunk {background:#2e78bf;}
"""


def label(text="", name=None):
    w = QLabel(text)
    w.setTextFormat(Qt.TextFormat.PlainText)
    if name:
        w.setObjectName(name)
    w.setMinimumWidth(0)
    return w


def button(text, slot=None, style="", tip=""):
    b = QPushButton(text)
    b.setObjectName(style)
    b.setAutoDefault(False)
    b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    if slot:
        b.clicked.connect(lambda checked=False: slot())
    if tip:
        b.setToolTip(tip)
    return b


def box(*items, vertical=False, margin=0, space=6):
    layout = QVBoxLayout() if vertical else QHBoxLayout()
    layout.setContentsMargins(margin, margin, margin, margin)
    layout.setSpacing(space)
    for obj in items:
        if isinstance(obj, int):
            layout.addStretch(obj)
        elif isinstance(obj, (QVBoxLayout, QHBoxLayout)):
            layout.addLayout(obj)
        elif isinstance(obj, tuple):
            layout.addWidget(*obj)
        else:
            layout.addWidget(obj)
    return layout


def panel(*items, margin=9, space=7):
    w = QWidget()
    w.setObjectName("panel")
    w.setLayout(box(*items, vertical=True, margin=margin, space=space))
    return w


def spin(value, low, high, step=1, digits=1, suffix=""):
    w = QDoubleSpinBox() if digits else QSpinBox()
    if digits:
        w.setDecimals(digits)
    w.setRange(low, high)
    w.setSingleStep(step)
    w.setValue(value)
    w.setKeyboardTracking(False)
    w.setSuffix(suffix)
    return w


class Worker(QThread):
    report = Signal(int, str)

    def __init__(self, fn, owner):
        super().__init__(owner)
        self.fn = fn
        self.job = Job(self.report.emit)
        self.error = self.value = None

    def run(self):
        try:
            self.value = self.fn(self.job)
        except Exception as exc:
            self.error = exc


def run_job(owner, title, fn):
    """モーダルの進捗表示中もイベント処理を継続する。"""
    dlg = QProgressDialog(title, "キャンセル", 0, 100, owner)
    dlg.setWindowTitle("SilenceCut　／　" + title)
    dlg.setMinimumWidth(460)
    dlg.setAutoClose(False)
    dlg.setAutoReset(False)
    dlg.setMinimumDuration(0)
    dlg.setWindowModality(Qt.WindowModality.ApplicationModal)
    dlg.setValue(0)
    worker = Worker(fn, dlg)

    def update(n, text):
        dlg.setLabelText(title + "\n" + text)
        dlg.setValue(n)

    worker.report.connect(update)
    dlg.canceled.connect(worker.job.cancel)
    worker.finished.connect(dlg.accept)
    worker.start()
    dlg.exec()
    if worker.isRunning():
        worker.job.cancel()
    worker.wait()
    dlg.deleteLater()
    if worker.error:
        raise worker.error
    worker.job.check()
    return worker.value


def error(owner, exc):
    if not isinstance(exc, Cancelled):
        QMessageBox.warning(owner, "SilenceCut", str(exc))


class Bin(QListWidget):
    def __init__(self):
        super().__init__()
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)
        self.setIconSize(QSize(65, 38))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTextElideMode(Qt.TextElideMode.ElideMiddle)

    def startDrag(self, actions):
        if not self.currentItem():
            return
        d = QDrag(self)
        m = QMimeData()
        m.setData(MIME, self.currentItem().data(Qt.ItemDataRole.UserRole).encode())
        d.setMimeData(m)
        d.setPixmap(self.currentItem().icon().pixmap(65, 38))
        d.exec(Qt.DropAction.CopyAction)


class Screen(QWidget):
    painted = Signal()
    activated = Signal(float, float)

    def __init__(self):
        super().__init__()
        self.img = QImage()
        self.message = ""
        self.setMinimumSize(92, 70)
        self.ratio = 16 / 9

    def put(self, img, text="", *, direct=False):
        self.img, self.message = img, text
        if direct:
            self.repaint()
        else:
            self.update()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self.img.isNull():
            rect = self.rect()
            rect.setSize(self.img.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio))
            rect.moveCenter(self.rect().center())
            if rect.contains(event.position().toPoint()):
                self.activated.emit(
                    (event.position().x() - rect.x()) / rect.width(),
                    (event.position().y() - rect.y()) / rect.height(),
                )

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#17181a"))
        rect = self.rect()
        if not self.img.isNull():
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            size = self.img.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
            rect.setSize(size)
            rect.moveCenter(self.rect().center())
            p.drawImage(rect, self.img)
        else:
            sz = QSize(round(900 * self.ratio), 900).scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
            rect.setSize(sz)
            rect.moveCenter(self.rect().center())
            p.fillRect(rect, QColor("#0d0e10"))
            p.setPen(QColor("#81858e"))
            p.drawText(rect, CENTER, self.message)
        p.end()
        self.painted.emit()


class Monitor(QWidget):
    askPlay = Signal()
    scrub = Signal(int)
    step = Signal(int)
    position = Signal(int)
    level = Signal(float, float)
    ended = Signal()
    failed = Signal(str)

    def __init__(self, name, controlled=False):
        super().__init__()
        self.setObjectName("panel")
        self.title = label(name, "title")
        self.title.setMaximumHeight(25)
        self.screen = Screen()
        self.controlled = controlled
        self.out = QAudioOutput(self)
        self.out.setVolume(1.0)
        self.player = QMediaPlayer(self)
        self.sink = QVideoSink(self)
        self.player.setVideoSink(self.sink)
        self.player.setAudioOutput(self.out)
        self.buffer = QAudioBufferOutput(self)
        self.player.setAudioBufferOutput(self.buffer)
        self.buffer.audioBufferReceived.connect(self.buffers)
        self.sink.videoFrameChanged.connect(self.display)
        self.player.errorOccurred.connect(lambda *_: self.failed.emit(self.player.errorString()))
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.sliderMoved.connect(self.slide)
        self.slider.sliderReleased.connect(lambda: self.slide(self.slider.value()))
        self.slider.actionTriggered.connect(self.jump)
        self.clock = label("00:00:00.000", "time")
        self.total = label("00:00:00.000", "hint")
        self.total.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.play = button("▶", self.toggle, "transport", "再生 / 一時停止")
        self.player.positionChanged.connect(self.progress)
        self.player.durationChanged.connect(self.duration)
        self.player.playbackStateChanged.connect(
            lambda *_: self.play.setText("Ⅱ" if self.playing() else "▶")
        )
        self.pending = None
        self.until = None
        self.player.mediaStatusChanged.connect(self.loaded)
        controls = box(
            1,
            button("│◀", lambda: self.slide(0), "transport", "先頭"),
            button("◀", lambda: self.delta(-1), "transport", "1 フレーム戻る"),
            self.play,
            button("▶", lambda: self.delta(1), "transport", "1 フレーム進む"),
            button("▶│", lambda: self.slide(self.slider.maximum()), "transport", "末尾"),
            1,
            space=5,
        )
        self.setLayout(
            box(
                box(self.title, 1),
                (self.screen, 1),
                box(self.clock, 1, self.total),
                self.slider,
                controls,
                vertical=True,
                margin=9,
                space=4,
            )
        )

    def buffers(self, buf):
        if not buf.isValid():
            return
        fmt = buf.format()
        dtype = {
            QAudioFormat.SampleFormat.Float: np.float32,
            QAudioFormat.SampleFormat.Int16: np.int16,
            QAudioFormat.SampleFormat.Int32: np.int32,
        }.get(fmt.sampleFormat())
        if dtype:
            v = np.frombuffer(buf.constData(), dtype=dtype).reshape(-1, fmt.channelCount())
            if len(v):
                peak = np.max(np.abs(v.astype(np.float32)), axis=0)
                if dtype != np.float32:
                    peak /= float(np.iinfo(dtype).max)
                self.level.emit(float(peak[0]), float(peak[-1]))

    def loaded(self, status):
        if status == QMediaPlayer.MediaStatus.LoadedMedia and self.pending is not None:
            pos, play = self.pending
            self.pending = None
            self.player.setPosition(pos)
            if play:
                self.player.play()
            else:
                self.player.pause()
        elif status == QMediaPlayer.MediaStatus.EndOfMedia:
            self.ended.emit()

    def display(self, frame):
        if frame.isValid() and not self.player.source().isEmpty():
            self.screen.put(frame.toImage())

    def jump(self, action):
        if not self.slider.isSliderDown() and action != 7:
            QTimer.singleShot(0, lambda: self.slide(self.slider.value()))

    def delta(self, n):
        if self.controlled:
            self.step.emit(n)
        else:
            self.slide(
                max(
                    0,
                    self.player.position()
                    + round(
                        1000
                        * n
                        / max(
                            1, self.player.metaData().value(self.player.metaData().Key.VideoFrameRate) or 30
                        )
                    ),
                )
            )

    def show_time(self, pos, duration):
        def stamp(t):
            return f"{t // 3600000:02}:{t // 60000 % 60:02}:{t // 1000 % 60:02}.{t % 1000:03}"

        self.clock.setText(stamp(pos))
        self.total.setText(stamp(duration))
        self.slider.setRange(0, max(0, duration))
        if not self.slider.isSliderDown():
            self.slider.setValue(pos)

    def duration(self, total):
        if not self.controlled:
            self.show_time(self.player.position(), total)

    def progress(self, ms):
        if self.until is not None and ms >= self.until:
            self.player.pause()
            self.until = None
        if self.controlled:
            if self.playing():
                self.position.emit(ms)
        else:
            self.show_time(ms, self.player.duration())

    def slide(self, n):
        self.player.pause()
        if self.controlled:
            self.scrub.emit(n)
        else:
            self.player.setPosition(n)

    def playing(self):
        return self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def toggle(self):
        if self.playing():
            self.player.pause()
        elif self.controlled:
            self.askPlay.emit()
        elif not self.player.source().isEmpty():
            self.player.play()

    def open(self, path, ms=0, autoplay=False, until=None):
        self.until = until
        url = QUrl.fromLocalFile(str(Path(path).resolve()))
        if self.player.source() == url:
            self.player.pause()
            self.player.setPosition(ms)
            if autoplay:
                self.player.play()
        else:
            self.pending = (ms, autoplay)
            self.player.setSource(url)

    def clear(self, text=""):
        self.until = self.pending = None
        self.player.stop()
        self.player.setSource(QUrl())
        self.screen.put(QImage(), text)
        self.show_time(0, 0)


class Meter(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedWidth(72)
        self.values = [0.0, 0.0]
        self.peak = False
        self.setToolTip("最終ミックスの再生レベル（dBFS）\n赤はピーク警告。クリックで解除")
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.decay)
        self.timer.start(80)

    def feed(self, l, r):
        self.values = [max(x, y) for x, y in zip(self.values, [l, r])]
        self.peak |= max(l, r) >= 0.999
        self.update()

    def decay(self):
        if max(self.values) > 0.0001:
            self.values = [x * 0.72 for x in self.values]
            self.update()

    def mousePressEvent(self, e):
        self.peak = False
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#222326"))
        p.setFont(QFont("Consolas", 8))
        h = self.height() - 47
        grad = QLinearGradient(0, 24, 0, 24 + h)
        for key, col in [
            (0, "#ff564b"),
            (0.09, "#f5ba43"),
            (0.23, "#a9cd51"),
            (0.65, "#3cbd83"),
            (1, "#238054"),
        ]:
            grad.setColorAt(key, QColor(col))
        p.setPen(QColor("#a9afb6"))
        for n in (0, 3, 6, 9, 12, 18, 24, 30, 36, 42, 48, 54, 60):
            y = round(24 + n * h / 60)
            p.drawText(QRect(0, y - 9, 23, 18), CENTER, str(-n))
            p.fillRect(24, y, 43, 1, QColor("#44474a"))
        for i, x in enumerate((28, 48)):
            p.fillRect(x, 10, 15, 7, QColor("#f14f4f" if self.peak else "#473132"))
            p.fillRect(x, 24, 15, h, QColor("#131516"))
            db = max(-60, min(0, 20 * math.log10(max(0.0001, self.values[i]))))
            top = round(-db * h / 60)
            p.fillRect(x, 24 + top, 15, h - top, grad)
            p.drawText(QRect(x, 25 + h, 15, 20), CENTER, "LR"[i])
        p.end()
