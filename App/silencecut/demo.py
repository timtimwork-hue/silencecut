"""初めて体験用を開く時に、映像と音源をローカルで作成。"""

import math
import random
import tempfile
import wave
from copy import deepcopy
from pathlib import Path

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QLinearGradient,
    QPainter,
    QPen,
    QPolygonF,
)


from silencecut import captions, media, storage
from silencecut import model as m
from silencecut.render import presets


def title_style(i, text):
    word, size = (("家路", 116), ("月", 124), ("明日", 106))[i]
    start = text.index(word)
    style = dict(
        captions.defaults(),
        text=text,
        size=66,
        box=i == 2,
        outline=6,
        outline_color=("#112639", "#211630", "#0d192a")[i],
        size_ranges=[dict(start=start, end=start + len(word), size=size)],
    )
    return style


def with_subtitles(out, p):
    titled = deepcopy(p)
    m.active(titled)["name"] = "湖畔の一日　字幕付き"
    folder = out / "字幕見本"
    for i, (start, stop, text) in enumerate(
        ((0, 49, "鳥たちが家路につく。"), (49, 100, "静かな湖に、月が昇る。"), (100, 126, "また、明日。"))
    ):
        m.set_caption(titled, start, stop, title_style(i, text))
    storage.save(folder, titled, None)


def scene(n, night):
    w, h = 960, 540
    t = n / 180
    rng = random.Random(26 + int(night))
    im = QImage(w, h, QImage.Format.Format_RGB888)
    p = QPainter(im)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    grad = QLinearGradient(0, 0, 0, 390)
    cols = ("#0b183b", "#564e94", "#fb9c95") if night else ("#3d7391", "#fab283", "#ffda99")
    for frac, col in zip([0, 0.60, 1], cols):
        grad.setColorAt(frac, QColor(col))
    p.fillRect(im.rect(), grad)
    if night:
        for _ in range(130):
            x, y = rng.randint(0, 960), rng.randint(0, 255)
            p.setBrush(QColor(239, 244, 255, round(150 + 90 * math.sin(x + n * 0.07))))
            p.drawEllipse(QPointF(x, y), 1, 1)
    x, y = (656 - 45 * t, 137 + 30 * t) if night else (712 - 58 * t, 173 + 45 * t)
    for i in range(10, 0, -1):
        p.setBrush(QColor(255, 221, 159, 5))
        p.drawEllipse(QPointF(x, y), 70 + i * 8, 70 + i * 8)
    p.setBrush(QColor("#ffe9bc" if not night else "#fffbed"))
    p.drawEllipse(QPointF(x, y), 66 if not night else 44, 66 if not night else 44)
    for i in range(20):
        x = rng.randint(0, 1000) - t * (30 + i)
        y = rng.randint(120, 315)
        p.fillRect(QRectF(x, y, rng.randint(40, 155), rng.randint(1, 4)), QColor(255, 235, 193, 49))
    mountain = (
        ["#65578d", "#3a3968", "#23254b", "#131933"]
        if night
        else ["#c47e6d", "#85586a", "#3f495e", "#1a3446"]
    )
    for i, col in enumerate(mountain):
        pts = [QPointF(0, 408)]
        offset = 28 * t * (i + 1)
        for k in range(-2, 70):
            xx = k * 18
            yy = (
                320
                + i * 20
                - 71 * math.sin(xx * 0.007 + 0.7 * i)
                - 23 * math.sin(xx * 0.023 + i)
                - rng.randrange(0, 21)
            )
            pts.append(QPointF(xx - offset, yy))
        pts.append(QPointF(990, 408))
        p.setBrush(QColor(col))
        p.drawPolygon(QPolygonF(pts))
    water = QLinearGradient(0, 380, 0, 540)
    water.setColorAt(0, QColor("#b47d95" if night else "#e79a75"))
    water.setColorAt(1, QColor("#141e3e" if night else "#20435a"))
    p.fillRect(0, 378, w, 162, water)
    for i in range(500):
        xx = rng.randrange(960)
        yy = rng.randrange(378, 540)
        alpha = round(50 + 45 * math.sin(i + n * 0.2))
        p.fillRect(
            QRectF(xx + math.cos(i + n * 0.08) * 15, yy, rng.randrange(9, 65), rng.randrange(1, 4)),
            QColor(255, 210, 139, alpha) if abs(xx - 650) < 115 else QColor(24, 39, 67, alpha),
        )
    for i in range(5):
        x = 310 + i * 26 + n * 0.8
        y = 121 + math.sin(i * 2 + t) * 14
        p.setPen(QPen(QColor("#152840"), 2.1))
        dy = math.cos(n * 0.18 + i) * 3
        p.drawPolyline(QPolygonF([QPointF(x - 6, y - 3 - dy), QPointF(x, y), QPointF(x + 6, y - 3 - dy)]))
    p.setPen(QColor("#f9f5e8"))
    p.setFont(QFont("Yu Gothic UI", 32, QFont.Weight.DemiBold))
    p.drawText(56, 285, "月の出" if night else "夕暮れの湖")
    p.setFont(QFont("Segoe UI", 10, QFont.Weight.DemiBold))
    p.drawText(59, 316, "0 2     /     M O O N R I S E" if night else "0 1     /     A F T E R G L O W")
    p.end()
    return im.constBits().tobytes()


def audio(path, mode):
    t = np.arange(6 * 48000) / 48000
    step = 0.25 if mode == 0 else 0.75
    phrase = np.array([60, 64, 67, 74, 69, 67, 64, 62, 57, 60, 64, 69, 67, 64, 62, 60])
    pitch = phrase[((t / step).astype(int)) % 16] - (12 if mode else 0)
    phase = 2 * np.pi * 440 * 2 ** ((pitch - 69) / 12) * (t % step)
    env = np.minimum(1, (t % step) * 300) * np.exp(-(t % step) * 3) * np.minimum(1, (step - t % step) * 90)
    values = 0.32 * env * (np.sin(phase) + 0.2 * np.sin(2 * phase) + 0.09 * np.sin(3 * phase))
    if not mode:
        values[(t >= 2) & (t < 4)] = 0
    with wave.open(str(path), "wb") as f:
        f.setparams((1, 2, 48000, 0, "NONE", ""))
        f.writeframes((values * 32767).astype("<i2").tobytes())


def create(out, job):
    root = out / "素材"
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        tune = Path(td) / "tune.wav"
        audio(tune, 0)
        audio(root / "03 ピアノ.wav", 1)
        for i, name in enumerate(["01 夕暮れ.mov", "02 月の出.mov"]):
            cmd = [
                "ffmpeg",
                "-v",
                "error",
                "-n",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "-s",
                "960x540",
                "-r",
                "30",
                "-i",
                "pipe:0",
            ]
            if not i:
                cmd += ["-i", str(tune), "-c:a", "pcm_s16le"]
            cmd += [
                "-c:v",
                "libx264",
                "-threads",
                "4",
                "-preset",
                "veryfast",
                "-crf",
                "17",
                "-pix_fmt",
                "yuv420p",
                "-x264-params",
                "colorprim=bt709:transfer=bt709:colormatrix=bt709",
                str(root / name),
            ]
            import subprocess

            cmd[0] = media.binary("ffmpeg")
            with subprocess.Popen(cmd, stdin=subprocess.PIPE, creationflags=media.HIDE) as proc:
                for frame in range(180 if i == 0 else 90):
                    job.check()
                    if frame % 12 == 0:
                        job.progress((180*i+frame)*80//270, "湖畔の映像と音声を作成中")
                    proc.stdin.write(scene(frame, i))
                proc.stdin.close()
                if proc.wait():
                    raise RuntimeError("デモ生成失敗")
    p = m.project()
    p["assets"], errors = media.scan(root, {}, job)
    if errors:
        raise ValueError(str(errors))
    v, b, music = sorted(p["assets"], key=lambda k: p["assets"][k]["file"])
    a, _ = media.primary(root, p, [(v, 0)], m.DEFAULTS, job)
    m.confirm(p, a)
    s = m.active(p)
    if m.length(s) != 126:
        raise ValueError("体験用の音声を確認できません。")
    s["name"] = "湖畔の一日"
    m.add(s, p["assets"], b, "V2", 49, 8, 51)
    m.add(s, p["assets"], music, "A2", 0, 0, 126)
    s["tracks"]["A2"]["db"] = -12.0
    p["export"] = presets()
    storage.save(out / "編集", p, None)
    with_subtitles(out, p)


def prepare(directory, job):
    if directory.exists():
        raise FileExistsError(f"既存フォルダを保護しました。内容を確認してください。\n{directory}")
    with tempfile.TemporaryDirectory(dir=directory.parent) as temp:
        stage = Path(temp) / "demo"
        create(stage, job)
        job.check()
        stage.rename(directory)
