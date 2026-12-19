"""Qt プレイヤー。音声デバイスが消費したサンプル数で映像とヘッドを進める。"""

from collections import deque
from time import perf_counter

from PySide6.QtCore import QMetaObject, QObject, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QImage
from PySide6.QtMultimedia import QAudio, QAudioFormat, QAudioSink, QMediaDevices

from .model import SR
from .preview import STRIDE, Feeder, Plan, Session
from .widgets import Monitor, label


class Output(QObject):
    """描画が重い時も音が途切れないように別の Qt イベントループから PCM を供給。"""

    present = Signal(object, object)
    done = Signal(object)
    problem = Signal(object, str)
    silent = Signal(object)

    def __init__(self, feeder):
        super().__init__()
        self.feeder = feeder
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setInterval(5)
        self.timer.timeout.connect(self.tick)
        self.req = self.sink = self.io = None
        self.pending = deque()
        self.tail = None

    @Slot()
    def stop(self):
        self.timer.stop()
        self.req = None
        self.pending.clear()
        self.tail = None
        self.io = None
        if self.sink:
            self.sink.reset()
            self.sink.deleteLater()
            self.sink = None

    @Slot(object)
    def start(self, req):
        self.stop()
        if not req or req.cancelled.is_set():
            return
        self.req = req
        self.started = False
        self.starving = False
        self.last_progress = perf_counter()
        fmt = QAudioFormat()
        fmt.setSampleRate(SR)
        fmt.setChannelCount(2)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        device = QMediaDevices.defaultAudioOutput()
        if not device.isNull() and device.isFormatSupported(fmt):
            self.sink = QAudioSink(device, fmt, self)
            self.sink.setVolume(req.volume)
            self.sink.setBufferSize(round(0.14 * SR) * STRIDE)
            self.io = self.sink.start()
        req.audio_device = self.io is not None
        if not req.audio_device:
            self.silent.emit(req)
        self.timer.start()
        self.tick()

    def feed(self, req):
        if req.audio_device:
            free = self.sink.bytesFree() // STRIDE
        else:
            free = SR // 8 - (req.sent - req.played)
        while free > 0 and not req.cancelled.is_set():
            if self.tail is None:
                if not req.queue:
                    break
                pkt = req.queue.popleft()
                self.feeder.wake()
                self.pending.append(pkt)
                self.tail = pkt.pcm
            chunk = self.tail[: free * STRIDE]
            n = self.io.write(chunk) if req.audio_device else len(chunk)
            if n < 0:
                raise RuntimeError("音声デバイスに書き込めませんでした。")
            if not n:
                break
            req.sent += n // STRIDE
            free -= n // STRIDE
            self.tail = self.tail[n:] or None

    @Slot()
    def tick(self):
        req = self.req
        if not req or req.cancelled.is_set():
            self.stop()
            return
        try:
            if not self.started:
                if len(req.queue) < min(3, req.stop - req.first):
                    return
                self.started = True
                self.origin = self.last_progress = perf_counter()
                self.feed(req)
            now = perf_counter()
            if req.audio_device:
                if self.sink.state() == QAudio.State.StoppedState:
                    raise RuntimeError("音声出力が停止しました。出力先を確認して再生してください。")
                at = round(self.sink.processedUSecs() * SR / 1000000)
                if (
                    self.sink.state() == QAudio.State.IdleState
                    and self.sink.bytesFree() >= self.sink.bufferSize()
                ):
                    at = req.sent
            else:
                at = round((now - self.origin) * SR)
            if req.played < min(at, req.sent):
                self.last_progress = now
                req.played = min(at, req.sent)
            if at >= req.sent and req.sent < req.total:
                if not req.audio_device:
                    self.origin = now - req.played / SR
                if not self.starving and not req.queue and now - self.last_progress > 0.02:
                    req.underruns += 1
                    self.starving = True
            else:
                self.starving = False
            self.feed(req)
            shown = None
            while self.pending and self.pending[0].start <= req.played:
                if shown is not None:
                    req.dropped += 1
                shown = self.pending.popleft()
            if shown is not None:
                self.present.emit(req, shown)
            if req.played >= req.total:
                self.stop()
                self.done.emit(req)
            elif req.sent > req.played and now - self.last_progress > 2:
                raise RuntimeError("音声出力が応答しません。出力先を確認してください。")
        except Exception as exc:
            self.stop()
            self.problem.emit(req, str(exc))


class LiveMonitor(Monitor):
    """タイムライン、一次編集、音量比較の共通モニター。"""

    moved = Signal(int)
    started = Signal()
    displayed = Signal(int)
    _run = Signal(object)
    _ready = Signal(object, object)
    _error = Signal(object, str)

    def __init__(self, name):
        super().__init__(name, True)
        self.plan = self.session = self.feeder = None
        self.thread = self.driver = None
        self.frame = 0
        self.until_frame = 0
        self.running = False
        self.latest = None
        self.step.connect(lambda n: self.seek(self.frame + n))
        self.scrub.connect(self.by_ms)
        self._ready.connect(self.ready, Qt.ConnectionType.QueuedConnection)
        self._error.connect(self.failed_job, Qt.ConnectionType.QueuedConnection)
        self.indicator = label("", "hint")
        self.indicator.setToolTip("編集用画質で原本を直接再生。画質変更は書き出しに影響しません。")
        self.layout().itemAt(0).layout().addWidget(self.indicator)

    def ensure_worker(self):
        if self.feeder:
            return
        self.feeder = Feeder(self._ready.emit, self._error.emit)
        self.thread = QThread(self)
        self.thread.setObjectName("SilenceCut audio")
        self.driver = Output(self.feeder)
        self.driver.moveToThread(self.thread)
        self._run.connect(self.driver.start)
        self.driver.present.connect(self.present)
        self.driver.problem.connect(self.failed_job)
        self.driver.silent.connect(self.no_audio)
        self.driver.done.connect(self.finished)
        self.thread.finished.connect(self.driver.deleteLater)
        self.thread.start()

    def load(self, root, assets, s, spec, at=0, until=None, autoplay=False):
        self.cancel()
        if not s["clips"] or not root:
            self.clear("タイムラインに素材を配置")
            return
        self.ensure_worker()
        self.plan = Plan(root, assets, s, spec)
        self.screen.ratio = spec["width"] / spec["height"]
        self.until_frame = min(self.plan.count, until or self.plan.count)
        self.seek(at, keep_stop=True)
        if autoplay:
            self.start()

    def cancel(self, reset=False):
        if self.feeder:
            self.feeder.replace(None, reset)
        if self.running:
            self._run.emit(None)
        self.running = False
        self.play.setText("▶")
        self.session = None
        self.latest = None

    def clear(self, text=""):
        self.cancel(True)
        self.plan = None
        self.frame = 0
        self.indicator.clear()
        self.screen.put(QImage(), text)
        self.show_time(0, 0)

    def shutdown(self):
        self.clear()
        if self.thread:
            QMetaObject.invokeMethod(self.driver, "stop", Qt.ConnectionType.BlockingQueuedConnection)
            self.thread.quit()
            self.thread.wait()
            self.feeder.close()
            self.feeder = None
            self.thread.deleteLater()
            self.thread = self.driver = None

    def update_position(self, n):
        self.frame = n
        ms = round(n * 1000 / self.plan.fps)
        self.show_time(ms, round(self.plan.count * 1000 / self.plan.fps))
        self.position.emit(ms)
        self.moved.emit(n)

    def by_ms(self, ms):
        if self.plan:
            self.seek(round(ms * self.plan.fps / 1000))

    def seek(self, n, keep_stop=False):
        if not self.plan:
            return
        self.cancel()
        if not keep_stop:
            self.until_frame = self.plan.count
        n = max(0, min(n, self.until_frame))
        self.update_position(n)
        self.indicator.setText("準備中")
        self.session = Session(self.plan, min(n, self.until_frame - 1), self.until_frame)
        self.feeder.replace(self.session)

    @Slot(object, object)
    def ready(self, req, pkt):
        if req is not self.session or self.latest is not None:
            return
        self.latest = pkt
        self.screen.put(pkt.image)
        self.displayed.emit(pkt.n)
        if not self.running:
            self.indicator.setText("再生可")

    @Slot(object, object)
    def present(self, req, pkt):
        if req is not self.session or not self.running:
            return
        if self.latest is not pkt:
            self.latest = pkt
            self.screen.put(pkt.image, direct=True)
            self.displayed.emit(pkt.n)
        if pkt.n == req.first:
            self.indicator.setText("再生中" if req.audio_device else "音声出力なし")
        self.level.emit(*pkt.peak)
        self.update_position(pkt.n)

    @Slot(object)
    def no_audio(self, req):
        if req is self.session:
            self.indicator.setText("音声出力なし")

    @Slot(object, str)
    def failed_job(self, req, detail):
        if req is not self.session:
            return
        self.cancel()
        self.indicator.setText("再生エラー")
        self.screen.put(QImage(), "プレビューできません")
        self.failed.emit("プレビュー　" + detail)

    @Slot(object)
    def finished(self, req):
        if req is not self.session:
            return
        self.running = False
        self.play.setText("▶")
        self.indicator.setText("再生終了")
        self.update_position(req.stop)
        self.ended.emit()

    def playing(self):
        return self.running

    def start(self):
        if not self.plan or self.running:
            return
        if not self.session or self.frame >= self.until_frame:
            self.seek(0 if self.frame >= self.until_frame else self.frame)
        req = self.session
        req.volume = 0.0 if self.out.isMuted() else self.out.volume()
        self.running = True
        req.playing = True
        self.play.setText("Ⅱ")
        self.indicator.setText("準備中")
        self.started.emit()
        self.feeder.wake()
        self._run.emit(req)

    def pause(self):
        if self.running:
            self.seek(self.frame, keep_stop=True)

    def toggle(self):
        if self.running:
            self.pause()
        else:
            self.start()
