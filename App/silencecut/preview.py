"""原本から局所的にデコード。Qt の描画・音声出力とは独立して読み進める。"""

import threading
from bisect import bisect_right
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from fractions import Fraction
from math import ceil

import av
import numpy as np
from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QImage, QImageReader, QPainter

from . import captions, geometry, keyframes, masks, render
from . import model as m
from .media import Cancelled, filepath

CACHE_BYTES = 96 * 1024**2
CHANNELS = 2
STRIDE = CHANNELS * 2  # Int16 stereo


class Index:
    """半開区間を開始位置で検索。トラック内では区間同士が重ならない。"""

    def __init__(self, items):
        self.items = sorted(items, key=lambda x: x[0])
        self.starts = [item[0] for item in self.items]

    def at(self, n):
        i = bisect_right(self.starts, n) - 1
        if i >= 0 and n < self.items[i][1]:
            return self.items[i][2]
        return None


class Plan:
    """変更操作のたびに一度だけ作成。時刻の丸めは書き出しと同じ絶対位置で行う。"""

    def __init__(self, root, assets, sequence, spec):
        render.validate(spec)
        self.root, self.assets, self.spec = root, assets, dict(spec)
        self.fps = m.rate(sequence)
        self.count = m.length(sequence)
        self.style = tuple(spec[k] for k in ("width", "height", "fit", "x", "y"))
        self.video = Index((lo, hi, layers) for layers, lo, hi in render.video_spans(sequence, assets))
        titles = captions.visible(sequence, spec)
        self.titles = {
            k: Index((c["at"], m.end(c), c) for c in titles if c["track"] == k) for k in captions.LANES
        }
        self.layers = {}
        lanes = {}
        for c in sequence["clips"]:
            if not c["track"].startswith("A") or not m.audible(sequence, c):
                continue
            audio = assets[c["asset"]]["audio"][c["audio"]]
            at = self.sample(c["at"])
            offset = self.sample(c["in"]) - at - audio["delay"]
            factor = 10.0 ** (m.gain(sequence, c) / 20.0)
            desc = (c["asset"], audio["index"], offset, factor, at, keyframes.audio_curve(c, self.sample))
            lanes.setdefault(c["track"], []).append((c["at"], m.end(c), desc))
        self.lanes = {track: Index(parts) for track, parts in lanes.items()}

    def sample(self, frame):
        return round(frame * m.SR / self.fps)


@dataclass
class Packet:
    n: int
    start: int
    image: QImage
    pcm: bytes
    peak: tuple


@dataclass(eq=False)
class Session:
    plan: Plan
    first: int
    stop: int
    cancelled: threading.Event = field(default_factory=threading.Event)
    queue: deque = field(default_factory=deque)
    playing: bool = False
    volume: float = 1.0
    dropped: int = 0
    underruns: int = 0
    audio_device: bool = False
    sent: int = 0
    played: int = 0

    def __post_init__(self):
        self.base = self.plan.sample(self.first)
        self.total = self.plan.sample(self.stop) - self.base
        # Full HD 等のプレビューサイズ変更時にもメモリに上限を設ける。
        bytes_per_frame = self.plan.spec["width"] * self.plan.spec["height"] * 4
        self.capacity = min(
            max(5, ceil(float(self.plan.fps) * 0.9)), max(5, 48 * 1024**2 // bytes_per_frame)
        )

    def check(self):
        if self.cancelled.is_set():
            raise Cancelled()


class Input:
    """ストリームごとに独立したシーク位置を持つ。"""

    def __init__(self, path, index):
        self.file = av.open(str(path), mode="r", options={"protocol_whitelist": "file"})
        self.stream = self.file.streams[index]
        self.origin = self.stream.start_time or 0
        self.timebase = self.stream.time_base
        self.frames = None
        self.last = None

    def seek(self, seconds):
        ts = self.origin + int(seconds / self.timebase)
        if self.frames is not None or seconds > 0:
            self.file.seek(ts, stream=self.stream, backward=True)
        self.frames = iter(self.file.decode(self.stream))
        self.last = None

    def close(self):
        self.frames = None
        self.gen = None
        self.last = None
        self.file.close()


def bgra(frame, **options):
    # BT.709 の原本は FFmpeg の RGB 変換と同じ入力行列を明示する。
    if frame.colorspace == 1:
        options.update(src_colorspace="ITU709", dst_colorspace="ITU601")
    return frame.to_ndarray(format="bgra", **options)


def original(frame, divisor=1):
    """原画を表示方向へ回す。切り抜き前の画素はユーザーが再調整できる。"""
    options = {} if divisor == 1 else dict(
        width=frame.width // divisor, height=frame.height // divisor, interpolation="BILINEAR"
    )
    pixels = bgra(frame, **options)
    angle = round((frame.rotation or 0) / 90) % 4
    pixels = np.ascontiguousarray(np.rot90(pixels, angle))
    return QImage(
        pixels.data, pixels.shape[1], pixels.shape[0], pixels.strides[0], QImage.Format.Format_RGB32
    ).copy()


def read_still(path):
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    image = reader.read()
    if image.isNull():
        raise ValueError("静止画を読み取れません。 " + reader.errorString())
    return image


def playback_divisor(asset, spec, visual):
    """再生中だけデコード後の色変換とマスク処理を表示サイズに近づける。"""
    if asset.get("still"):
        return 1
    w, h = geometry.dimensions(asset)
    _, _, bw, bh = geometry.base(asset, spec)
    limit = min(w * 100 / (bw * visual["sx"]), h * 100 / (bh * visual["sy"]))
    mask = visual.get("mask")
    for factor in (8, 6, 5, 4, 3, 2):
        if factor > limit or w % factor or h % factor:
            continue
        if mask and mask["mode"] != "cutout":
            # 粒の境界をずらさず、弱い効果が消える縮小も避ける。
            if mask["strength"] < 2 * factor or mask["strength"] % factor:
                continue
        return factor
    return 1


def overlay(painter, image, asset, spec, visual, *, masked=False, opacity=100, divisor=1):
    region = geometry.raster(asset, spec, visual)
    if region:
        src, dest = region
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if not masked:
            mask = visual.get("mask")
            if mask and divisor > 1 and mask["mode"] != "cutout":
                mask = dict(mask, strength=mask["strength"] // divisor)
            image = masks.apply(image, mask)
        painter.setOpacity(opacity/100)
        if divisor > 1:
            painter.drawImage(QRectF(*dest), image, QRectF(*(v / divisor for v in src)))
        else:
            painter.drawImage(QRect(*dest), image, QRect(*src))


class Video(Input):
    def __init__(self, path, index):
        super().__init__(path, index)
        self.stream.thread_count = 4
        self.stream.thread_type = "AUTO"
        self.frame_time = None
        self.interval = 1 / (self.stream.average_rate or Fraction(30))

    def get(self, t, session):
        # 連続再生はデコーダーを維持。遠い位置は直前のキーフレームから読む。
        eps = min(self.interval / 4, max(self.timebase / 2, Fraction(1, 1000000)))
        if (
            self.frames is None
            or self.frame_time is None
            or t < self.frame_time - self.interval + eps
            or t > self.frame_time + max(10 * self.interval, Fraction(1, 3))
        ):
            self.seek(t)
            self.frame_time = None
        while self.frame_time is None or self.frame_time + eps < t:
            session.check()
            frame = next(self.frames, None)
            if frame is None:
                if self.last is None:
                    # コンテナの末尾に映像のない短い余りがある場合。
                    if t > 0:
                        self.seek(max(Fraction(0), t - 1))
                        frame = next(self.frames, None)
                    if frame is None:
                        raise ValueError("指定位置の映像を読み取れません。")
                else:
                    break
            self.last = frame
            self.frame_time = (
                (frame.pts - self.origin) * self.timebase
                if frame.pts is not None
                else (self.frame_time + self.interval if self.frame_time is not None else t)
            )
        return self.last

    def image(self, t, session):
        frame = self.get(t, session)
        session.check()
        w, h, fit, x, y = session.plan.style
        sar = float(self.stream.sample_aspect_ratio or 1)
        angle = (round((frame.rotation or 0) / 90)) % 4
        sw, sh = frame.width * sar, frame.height
        if angle % 2:
            sw, sh = sh, sw
        crop = fit == "crop"
        scale = (max if crop else min)(w / sw, h / sh)
        # 余白とクロップ位置は書き出しと同じ配置規則に合わせる。
        quant = ceil if crop else int
        tw, th = max(2, quant(sw * scale / 2) * 2), max(2, quant(sh * scale / 2) * 2)
        if tw * th > 16 * 1024 * 1024:
            raise ValueError("プレビュー用のアスペクト比が極端です。全体表示を選んでください。")
        vw, vh = (th, tw) if angle % 2 else (tw, th)
        pixels = bgra(frame, width=vw, height=vh, interpolation="BILINEAR")
        if angle:
            pixels = np.ascontiguousarray(np.rot90(pixels, angle))
        image = QImage(pixels.data, tw, th, pixels.strides[0], QImage.Format.Format_RGB32)
        if (tw, th) == (w, h):
            return image.copy()
        result = QImage(w, h, QImage.Format.Format_RGB32)
        result.fill(Qt.GlobalColor.black)
        painter = QPainter(result)
        left = round((w - tw) * (float(x) / 100 if crop else 0.5))
        top = round((h - th) * (float(y) / 100 if crop else 0.5))
        painter.drawImage(left, top, image)
        painter.end()
        return result


class Audio(Input):
    def chunks(self, pos):
        # AAC などのデコーダーとリサンプラーにプリロールを与える。
        lead = max(0, pos - m.SR // 8)
        self.seek(Fraction(lead, m.SR))
        resample = av.AudioResampler(format="flt", layout="stereo", rate=m.SR)
        fallback = lead
        base = round(self.origin * self.timebase * m.SR)
        for frame in self.frames:
            for block in resample.resample(frame):
                start = (
                    round(block.pts * block.time_base * m.SR) - base if block.pts is not None else fallback
                )
                data = block.to_ndarray().reshape(-1, CHANNELS)
                yield start, data
                fallback = start + len(data)
        for block in resample.resample(None):
            data = block.to_ndarray().reshape(-1, CHANNELS)
            yield fallback, data
            fallback += len(data)

    def mix(self, dest, start, volume, session):
        stop = start + len(dest)
        if stop <= 0:
            return
        pos = max(start, 0)
        if self.last is None or pos < self.last[0] or pos > self.last[0] + len(self.last[1]) + m.SR // 4:
            self.gen = self.chunks(pos)
            self.last = None
        while pos < stop:
            session.check()
            if self.last is None or self.last[0] + len(self.last[1]) <= pos:
                self.last = next(self.gen, None)
                if self.last is None:
                    # 保持する空白。次フレームごとに同じ EOF を再シークしない。
                    self.last = (pos, np.zeros((m.SR, 2), np.float32))
                    return
            lo, chunk = self.last
            if lo >= stop:
                return
            pos = max(pos, lo)
            right = min(lo + len(chunk), stop)
            if right > pos:
                section = slice(pos - start, right - start)
                gain = volume[section] if isinstance(volume, np.ndarray) else volume
                dest[section] += chunk[pos - lo : right - lo] * gain
                pos = right


class DecoderPool:
    """原本とビデオ時刻でキャッシュ。音量変更・分割後も変わらない映像を共有する。"""

    def __init__(self, budget=CACHE_BYTES):
        self.readers = OrderedDict()
        self.cache = OrderedDict()
        self.budget = budget
        self.size = 0
        self.hits = 0
        self.misses = 0
        self.black = {}
        self.session = None
        self.paths = {}

    def key(self, session, key):
        if session is not self.session:
            self.session = session
            self.paths.clear()
        if key not in self.paths:
            asset = session.plan.assets[key]
            path = filepath(session.plan.root, asset)
            info = path.stat()
            self.paths[key] = (path, asset["sha256"], info.st_size, info.st_mtime_ns)
        return self.paths[key]

    def reader(self, kind, token, index, lane=""):
        name = (kind, token, index, lane)
        if name not in self.readers:
            limit = 5 if kind is Video else 6
            same = [k for k in self.readers if k[0] is kind]
            if len(same) >= limit:
                self.readers.pop(same[0]).close()
            self.readers[name] = kind(token[0], index)
        self.readers.move_to_end(name)
        return self.readers[name]

    def picture(self, session, n):
        plan = session.plan
        base = self.background(session, n)
        for key, index in plan.titles.items():
            if title := index.at(n):
                if key not in plan.layers or plan.layers[key].clip is not title:
                    plan.layers[key] = captions.Layer(title, *plan.style[:2])
                base = captions.composite(base, plan.layers[key].at(n))
        return base

    def background(self, session, n):
        plan = session.plan
        layers = plan.video.at(n) or ()
        dims = plan.style[:2]
        if not layers:
            if dims not in self.black:
                img = QImage(*dims, QImage.Format.Format_RGB32)
                img.fill(Qt.GlobalColor.black)
                self.black = {dims: img}
            return self.black[dims]
        canvas = None
        for c in layers:
            session.check()
            a = plan.assets[c["asset"]]
            raw = bool(c.get("visual") or c.get("keyframes") or a.get("still") or c.get("opacity",100) < 100)
            if not raw:
                canvas = QImage(self.layer(session, n, c, False))
                continue
            visual = keyframes.visual(c, n)
            factor = playback_divisor(a, plan.spec, visual) if session.playing else 1
            img = self.layer(session, n, c, divisor=factor)
            if canvas is None:
                canvas = QImage(*dims, QImage.Format.Format_RGB32)
                canvas.fill(Qt.GlobalColor.black)
            with QPainter(canvas) as painter:
                overlay(painter, img, a, plan.spec, visual, opacity=c.get("opacity", 100), divisor=factor)
        return canvas

    def layer(self, session, n, c, raw=True, divisor=1):
        plan = session.plan
        key = c["asset"]
        token = self.key(session, key)
        a = plan.assets[key]
        index = a["video_index"]
        t = 0 if a.get("still") else (n + c["in"] - c["at"]) / plan.fps
        ck = (token, index, divisor if raw else plan.style, t)
        if ck in self.cache:
            self.hits += 1
            self.cache.move_to_end(ck)
            return self.cache[ck]
        self.misses += 1
        if a.get("still"):
            img = read_still(token[0])
        else:
            reader = self.reader(Video, token, index, c["track"])
            img = original(reader.get(t, session), divisor) if raw else reader.image(t, session)
        self.cache[ck] = img
        self.size += img.sizeInBytes()
        while self.size > self.budget and self.cache:
            self.size -= self.cache.popitem(last=False)[1].sizeInBytes()
        return img

    def packet(self, session, n):
        session.check()
        plan = session.plan
        image = self.picture(session, n)
        start = plan.sample(n)
        mix = np.zeros((plan.sample(n + 1) - start, 2), dtype=np.float32)
        for lane, index in plan.lanes.items():
            part = index.at(n)
            if part is not None:
                key, stream, offset, volume, at, curve = part
                if curve:
                    volume = volume * keyframes.audio_factors(curve, start - at, len(mix))
                token = self.key(session, key)
                self.reader(Audio, token, stream, lane).mix(mix, start + offset, volume, session)
        peak = tuple(map(float, np.max(np.abs(mix), axis=0)))
        pcm = (np.clip(mix, -1, 1) * 32767).astype("<i2").tobytes()
        return Packet(n, start - session.base, image, pcm, peak)

    def close(self):
        for reader in self.readers.values():
            reader.close()
        self.readers.clear()
        self.cache.clear()
        self.black.clear()
        self.paths.clear()
        self.size = 0
        self.session = None


def backdrop(root, assets, sequence, spec, clip):
    if clip["track"] in captions.LANES:
        below = [c for c in sequence["clips"] if c["track"].startswith("V")
                 or c["track"] in captions.LANES and c["track"] < clip["track"]]
        spec = dict(spec, burn=True)
    else:
        below = [c for c in sequence["clips"] if c["track"].startswith("V") and c["track"] < clip["track"]]
    return Plan(root, assets, dict(sequence, clips=below), spec)


def capture(root, assets, sequence, spec, clip, n, job):
    """ドラッグ開始前に背面と選択素材を一度だけ読む。選択より上のトラックは一時的に隠す。"""
    plan = backdrop(root, assets, sequence, spec, clip)
    session = Session(plan, n, n + 1, cancelled=job.stop)
    pool = DecoderPool()
    try:
        job.check()
        back = pool.picture(session, n)
        job.check()
        if clip["track"] in captions.LANES:
            return back, captions.paint(captions.display(clip), spec["width"], spec["height"])
        return back, pool.layer(session, n, clip)
    finally:
        pool.close()


class Feeder:
    """デコード専用スレッド。古い要求は破棄し、最新の要求を優先する。"""

    def __init__(self, ready, error):
        self.pool = DecoderPool()
        self.ready = ready
        self.error = error
        self.current = None
        self.cv = threading.Condition()
        self.closed = False
        self.reset = False
        self.thread = threading.Thread(target=self.run, name="SilenceCut preview", daemon=True)
        self.thread.start()

    def replace(self, session=None, reset=False):
        with self.cv:
            if self.current:
                self.current.cancelled.set()
                self.current.queue.clear()
            self.current = session
            self.reset |= reset
            self.cv.notify()

    def wake(self):
        with self.cv:
            self.cv.notify()

    def run(self):
        previous = None
        try:
            while True:
                with self.cv:
                    if self.closed:
                        break
                    if self.reset:
                        self.reset = False
                        flush = True
                    else:
                        flush = False
                    req = self.current
                    if req is not previous:
                        previous = req
                        cursor = req.first if req else 0
                    if not flush and (
                        not req
                        or cursor >= req.stop
                        or len(req.queue) >= (req.capacity if req.playing else 4)
                    ):
                        self.cv.wait()
                        continue
                if flush:
                    self.pool.close()
                    continue
                try:
                    packet = self.pool.packet(req, cursor)
                    req.check()
                    req.queue.append(packet)
                    if cursor == req.first:
                        self.ready(req, packet)
                    cursor += 1
                except Cancelled:
                    continue
                except Exception as exc:
                    cursor = req.stop
                    if not req.cancelled.is_set():
                        self.error(req, str(exc))
        finally:
            self.pool.close()

    def close(self):
        with self.cv:
            self.closed = True
            if self.current:
                self.current.cancelled.set()
            self.cv.notify()
        self.thread.join()
