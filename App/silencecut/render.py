"""プレビュー・本番・ラウドネス実測の共通レンダラー。"""

import json
import math
import os
import re
import shutil
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from . import captions, clip_masks, encoding, geometry, keyframes, external, masks
from .media import Job, filepath, probe
from .model import SR, audible, end, gain, length, rate, samples, sec

CODECS = {
    "H.264": ("mp4", "libx264", "yuv420p", "AAC"),
    "H.265": ("mp4", "libx265", "yuv420p", "AAC"),
    "RAW BGR24": ("avi", "rawvideo", "bgr24", "PCM 24"),
    "FFV1": ("mkv", "ffv1", "yuv444p10le", "PCM 24"),
}
AUDIO = {"AAC": "aac", "PCM 24": "pcm_s24le", "PCM 16": "pcm_s16le"}


def preset(name, w=1920, h=1080, codec="H.264"):
    return dict(
        name=name,
        width=w,
        height=h,
        codec=codec,
        audio=CODECS[codec][3],
        fps="",
        kbps=0,
        fit="pad",
        x=50,
        y=50,
    )


def presets():
    return [
        preset("YouTube 横動画"),
        preset("Instagram リール", 1080, 1920),
        preset("Instagram フィード", 1080, 1350),
        preset("無圧縮", codec="RAW BGR24"),
        preset("高品質 中間", codec="FFV1"),
        preset("カスタム", 1280, 720),
    ]


def check_encoder(spec):
    if not external.supports(CODECS[spec["codec"]][1]):
        raise ValueError(f"設定中の FFmpeg では {spec['codec']} を書き出せません。別の形式を選んでください。")


def validate(spec):
    if spec["codec"] not in CODECS or spec["audio"] not in AUDIO:
        raise ValueError("未対応のコーデックです。")
    if "encoder" in spec and (not isinstance(spec["encoder"], str) or spec["encoder"] not in encoding.MODES):
        raise ValueError("書き出しの処理方式が不正です。")
    for k in ("width", "height"):
        if type(spec[k]) is not int or not 16 <= spec[k] <= 8192 or spec[k] % 2:
            raise ValueError("幅・高さには 16～8192 の偶数を指定してください。")
    if spec["fps"] and not 1 <= Fraction(spec["fps"]) <= 240:
        raise ValueError("fps は 1～240 または 30000/1001 などの分数で指定してください。")
    if CODECS[spec["codec"]][0] == "mp4" and spec["audio"] != "AAC":
        raise ValueError("MP4 では音声に AAC を選択してください。")
    if spec["codec"] == "RAW BGR24" and not spec["audio"].startswith("PCM"):
        raise ValueError("無圧縮ではリニア PCM を選択してください。")
    if not all(0 <= float(spec[k]) <= 100 for k in ("x", "y")):
        raise ValueError("クロップ位置は 0～100% です。")


def small(spec, maxsize=800):
    ratio = min(1, maxsize / max(spec["width"], spec["height"]))
    return dict(
        spec,
        width=max(16, round(spec["width"] * ratio / 2) * 2),
        height=max(16, round(spec["height"] * ratio / 2) * 2),
        codec="H.264",
        audio="AAC",
        kbps=0,
    )


def estimate(s, spec):
    pixels = spec["width"] * spec["height"] * float(Fraction(spec["fps"]) if spec["fps"] else rate(s))
    bpp = {"RAW BGR24": 24, "FFV1": 16}.get(spec["codec"], 0.24)
    bps = spec["kbps"] * 1000 if spec["kbps"] and spec["codec"] in ("H.264", "H.265") else pixels * bpp
    audio = {"AAC": 192000, "PCM 24": 2304000, "PCM 16": 1536000}[spec["audio"]]
    return round((bps + audio) * sec(length(s), s) / 8 * 1.03)


def scale_filter(spec):
    w, h = spec["width"], spec["height"]
    crop = spec["fit"] == "crop"
    mode = "increase" if crop else "decrease"
    scale = f"scale={w}:{h}:force_original_aspect_ratio={mode}:force_divisible_by=2:reset_sar=1"
    if crop:
        return (
            scale
            + f",crop={w}:{h}:(iw-ow)*{float(spec['x']) / 100}:(ih-oh)*{float(spec['y']) / 100},setsar=1"
        )
    return scale + f",pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black,setsar=1"


def video_spans(s, assets):
    """レーンごとに高々1クリップが有効。全境界での全件再走査を避ける。"""
    starts = {}
    edges = {0, length(s)}
    for c in s["clips"]:
        track = c["track"]
        if track.startswith("V") and not s["tracks"][track]["off"]:
            starts.setdefault(c["at"], []).append(c)
            edges.update((c["at"], end(c)))
            for part in c.get("masks", ()):
                edges.update((c["at"]+part["at"], c["at"]+clip_masks.end(part)))
    edges = sorted(edges)
    live = {}
    spans = []
    for left, right in zip(edges, edges[1:]):
        live = {k: c for k, c in live.items() if end(c) > left}
        for c in starts.get(left, ()):
            live[int(c["track"][1:])] = c
        visible = []
        for k in sorted(live, reverse=True):
            item = clip_masks.visual_clip(live[k], left)
            if item.get("opacity") == 0:
                continue
            visible.append(item)
            # 既存の無加工動画は余白も含めて不透明。他のレイヤーは背面も描く。
            if (not item.get("visual") and not item.get("keyframes") and item.get("opacity", 100) == 100
                    and not assets[item["asset"]].get("still")):
                break
        layers = tuple(reversed(visible))
        if spans and spans[-1][0] == layers:
            spans[-1][2] = right
        else:
            spans.append([layers, left, right])
    return spans


def frame(root, assets, s, n, spec, job):
    """書き出しダイアログの見本にも、プログラムと同じ合成を使用する。"""
    from PySide6.QtCore import QBuffer, QIODevice

    from .preview import DecoderPool, Plan, Session

    session = Session(Plan(root, assets, s, spec), n, n + 1, cancelled=job.stop)
    pool = DecoderPool()
    try:
        job.check()
        image = pool.picture(session, n)
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(buf, "PNG"):
            raise ValueError("プレビューを作成できませんでした。")
        return bytes(buf.data())
    finally:
        pool.close()


def motion_spans(layers, lo, hi, assets, spec):
    """大きなズームでは画面に入る原画の範囲だけを拡大する。

    位置と倍率は同じ補間係数の一次式。画面端を原画へ逆変換した座標は
    点と点の間で単調なため、両端とキーを調べれば区間全体を覆える。
    """
    regions = {}
    for c in layers:
        if not c.get("keyframes"):
            continue
        a = assets[c["asset"]]
        frames = [lo, hi-1]
        frames.extend(c["at"]+p["frame"] for p in c["keyframes"] if lo < c["at"]+p["frame"] < hi-1)
        rects = [geometry.destination(a, spec, keyframes.visual(c, n)) for n in frames]
        _, _, cw, ch = geometry.source_rect(a, c.get("visual") or geometry.defaults())
        region = []
        for axis, (bound, count) in enumerate(((spec["width"], cw), (spec["height"], ch))):
            peak = max(r[axis+2] for r in rects)
            left, right = 0, count
            if peak > bound*2:
                start = min(-r[axis]*count/r[axis+2] for r in rects)
                stop = max((bound-r[axis])*count/r[axis+2] for r in rects)
                left = max(0, min(count-1, math.floor(start)-2))
                right = min(count, max(left+1, math.ceil(stop)+2))
                if hi-lo > 1 and peak*max(0, right-left-5)/count > 2.4*bound:
                    mid = (lo+hi)//2
                    yield from motion_spans(layers, lo, mid, assets, spec)
                    yield from motion_spans(layers, mid, hi, assets, spec)
                    return
            region.append((left, right-left))
        regions[c["id"]] = region
    yield layers, lo, hi, regions


def motion_filters(c, a, spec, lo, count, fps, region):
    """時刻をレイヤー境界でリセットしても、補間はクリップの先頭基準で継続。"""
    points = c["keyframes"]
    v = c.get("visual") or geometry.defaults()
    l, t, cw, ch = geometry.source_rect(a, v)
    cx, cy, bw, bh = geometry.base(a, spec)
    sw, sh = geometry.dimensions(a)
    w, h = spec["width"], spec["height"]
    start = lo - c["at"]
    # scale・overlay のフレーム番号の起点に依存しないよう、共通の描画時刻を使用。
    clock = f"round(t*({fps}))"
    sx, sy, x, y = (keyframes.expression(points, k, start, count, clock) for k in keyframes.VIDEO)
    (dx, width), (dy, height) = region
    size = (
        f"scale=w='max(1,round({bw*width/sw/100:.14g}*{sx}))':"
        f"h='max(1,round({bh*height/sh/100:.14g}*{sy}))':eval=frame,setsar=1"
    )
    shift_x = f"({(dx-cw/2)*bw/sw/100:.14g})*{sx}" if width != cw else "-overlay_w/2"
    shift_y = f"({(dy-ch/2)*bh/sh/100:.14g})*{sy}" if height != ch else "-overlay_h/2"
    offset = (
        f"x='round({cx:.14g}+{w}*{x}/100+({shift_x}))':"
        f"y='round({cy:.14g}+{h}*{y}/100+({shift_y}))'"
    )
    return f"crop={width}:{height}:{l+dx}:{t+dy}:exact=1", size, offset


def gain_filter(s, c, start, actual, stop):
    base = f"volume={float(gain(s, c)):.5f}dB"
    if not c.get("keyframes"):
        return base
    curve = keyframes.audio_curve(c, lambda n: samples(n, s))
    db = keyframes.expression(curve, "db", actual - start, stop - actual)
    factor = f"pow(10,({db})/20)"
    return f"{base},aeval=exprs='val(0)*{factor}|val(1)*{factor}':c=stereo,aformat=sample_fmts=fltp"


def graph(root, assets, s, spec=None, title_stream=None, *, quiet=False, work=None, job=None):
    """1 本の原本につき 1 入力。合成映像とステレオ PCM のグラフを構成する。"""
    n = length(s)
    if not n:
        raise ValueError("タイムラインにクリップがありません。")
    args, lines, indexes = [], [], {}
    fps = rate(s)
    # 複雑な編集でも作業ファイル・入力数を増やし続けない。超過分は従来の式で描く。
    room = 0 if work is None else min(64 * 1024**2, shutil.disk_usage(work).free - estimate(s, spec) - 8 * 1024**2)
    prepared_count = 0

    def prepare_mask(a, mask, label, offset, count):
        nonlocal room, prepared_count
        if (room < 65536 or prepared_count >= 8 or mask["mode"] == "cutout"
                or not mask.get("opacity", 100)):
            return None
        size = geometry.dimensions(a)
        if size[0] * size[1] > 4096 * 2160:
            return None
        keys = mask["keys"]
        moving = len(keys) >= 2 and keys[0]["frame"] < offset + count - 1 and keys[-1]["frame"] > offset
        total = count if moving else 1
        if total > 18000:
            return None
        path = work / (label + ".pngs")
        if not masks.matte_file(path, size, mask, offset, total, job, room):
            path.unlink(missing_ok=True)
            room = 0
            return None
        room -= path.stat().st_size
        idx = len(indexes)
        indexes[("mask", label)] = idx
        prepared_count += 1
        args.extend(["-threads", "1", "-protocol_whitelist", "file", "-f", "image2pipe",
                     "-framerate", str(fps), "-c:v", "png", "-i", path])
        repeat = "" if moving else f"tpad=stop_mode=clone:stop={count - 1},"
        return f"[{idx}:v]{repeat}setpts=PTS-STARTPTS,"

    def source(c, video):
        key = c["asset"]
        a = assets[key]
        if key not in indexes:
            indexes[key] = len(indexes)
            if a.get("still"):
                args.extend(["-f", "image2", "-pattern_type", "none", "-framerate", str(fps)])
            args.extend(["-threads", "1" if quiet else "2", "-protocol_whitelist", "file", "-i", filepath(root, a)])
        idx = a["video_index"] if video else a["audio"][c["audio"]]["index"]
        return f"[{indexes[key]}:{int(idx)}]"

    if spec is not None:
        validate(spec)
        w, h = spec["width"], spec["height"]
        fmt = CODECS[spec["codec"]][2]
        spans = [
            span for layers, lo, hi in video_spans(s, assets)
            for span in motion_spans(layers, lo, hi, assets, spec)
        ]
        deep = "10le" in fmt
        overlay_fmt = "yuv444p10" if deep else "rgb"
        canvas_fmt, layer_fmt = ("yuv444p10le", "yuva444p10le") if deep else ("rgb24", "rgba")
        for i, (layers, lo, hi, regions) in enumerate(spans):
            count = hi - lo
            tail = f"trim=end_frame={count},setpts=PTS-STARTPTS"
            pad = f"tpad=stop_mode=clone:stop={count},{tail}"
            line = f"color=black:s={w}x{h}:r={fps},{tail}"
            for j, c in enumerate(layers):
                a = assets[c["asset"]]
                at = sec(c["in"] + lo - c["at"], s)
                timing = (
                    "trim=end_frame=1,setpts=PTS-STARTPTS"
                    if a.get("still")
                    else (
                        f"setpts=PTS-STARTPTS,trim=start={at:.10f}:duration={sec(count + 2, s):.10f},"
                        f"setpts=PTS-STARTPTS,fps={fps}:start_time=0:round=near"
                    )
                )
                def layer_source():
                    stream = f"{source(c, True)}{timing}"
                    mask = c.get("visual", {}).get("mask")
                    if mask:
                        if mask["keys"]:
                            stream += "," + pad
                        label = f"mask{i}_{j}"
                        offset = lo - c["at"]
                        matte = prepare_mask(a, mask, label, offset, count)
                        stream = masks.filters(lines, stream, mask, label, offset, count, prepared=matte)
                    if c.get("opacity", 100) < 100:
                        stream += f',format=rgba,colorchannelmixer=aa={c["opacity"]/100:.2f}'
                    return stream

                if c.get("keyframes"):
                    crop, scale, pos = motion_filters(c, a, spec, lo, count, fps, regions[c["id"]])
                    label = f"motion{i}_{j}"
                    lines.append(f"{line},format={canvas_fmt}[base{label}]")
                    # 静止画の複製を先に行い、拡大率をフレームごとに再評価する。
                    lines.append(
                        f"{layer_source()},{crop},{pad},format={layer_fmt},{scale}[{label}]"
                    )
                    line = f"[base{label}][{label}]overlay={pos}:format={overlay_fmt}:shortest=1:alpha=straight"
                    continue
                if not c.get("visual") and not a.get("still") and c.get("opacity", 100) == 100:
                    line = f"{source(c, True)}{timing},{scale_filter(spec)},{pad}"
                    continue
                region = geometry.raster(a, spec, c.get("visual") or geometry.defaults())
                if region is None:
                    continue
                (l, t, cw, ch), (x, y, tw, th) = region
                label = f"layer{i}_{j}"
                lines.append(f"{line},format={canvas_fmt}[base{label}]")
                # 原本の表示方向で先にクロップし、透明度を保ったまま合成する。
                lines.append(
                    f"{layer_source()},crop={cw}:{ch}:{l}:{t}:exact=1,"
                    f"scale={tw}:{th},setsar=1,format={layer_fmt},{pad}[{label}]"
                )
                line = f"[base{label}][{label}]overlay=x={x}:y={y}:format={overlay_fmt}:shortest=1:alpha=straight"
            lines.append(f"{line},format={fmt},{tail}[v{i}]")
        merge = "".join(f"[v{i}]" for i in range(len(spans)))
        target = Fraction(spec["fps"]) if spec["fps"] else fps
        convert = f",fps={target}:round=near" if target != fps else ""
        video = merge + f"concat=n={len(spans)}:v=1:a=0,settb=AVTB,setpts=N/({fps}*TB)"
        if title_stream:
            index = len(indexes)
            indexes[None] = index
            args.extend(
                [
                    "-threads",
                    "1",
                    "-protocol_whitelist",
                    "file",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    title_stream,
                ]
            )
            # 映像と字幕の時刻を同じフレーム単位にそろえてから合成する。
            clock = f"settb=expr=1/({fps}),setpts=N"
            lines.append(video + f",{clock},format={canvas_fmt}[movie]")
            lines.append(
                f"[{index}:v]fps={fps}:start_time=0:round=near,trim=end_frame={n},{clock},format={layer_fmt}[titles]"
            )
            video = f"[movie][titles]overlay=0:0:format={overlay_fmt}:alpha=straight:eof_action=pass,format={fmt}"
        lines.append(video + f"{convert}[video]")
    total = samples(n, s)
    lines.append(f"anullsrc=r={SR}:cl=stereo,atrim=end_sample={total},aformat=sample_fmts=fltp[a0]")
    # 各クリップを先頭から遅延させると、長尺・多カット時に遅延バッファが膨らむ。
    # 同じトラックの音と空白を先に連結し、トラック数分だけミックスする。
    tracks = {}
    streams = {}
    for c in s["clips"]:
        if c["track"].startswith("A") and audible(s, c):
            tracks.setdefault(c["track"], []).append(c)
            streams.setdefault(source(c, False), []).append(c)
    inputs = {}
    for src, parts in streams.items():
        labels = []
        for c in parts:
            inputs[c["id"]] = f"[src{len(inputs)}]"
            labels.append(inputs[c["id"]])
        lines.append(
            src
            + f"aresample={SR},aformat=sample_fmts=fltp:channel_layouts=stereo,"
            + f"asplit={len(labels)}"
            + "".join(labels)
        )
    for lane, clips in enumerate(tracks.values(), 1):
        parts = []
        cursor = 0
        for c in sorted(clips, key=lambda x: x["at"]):
            first = samples(c["in"], s) - assets[c["asset"]]["audio"][c["audio"]]["delay"]
            start, stop = samples(c["at"], s), samples(end(c), s)
            actual = min(stop, start + max(0, -first))
            if actual > cursor:
                name = f"[silence{lane}_{len(parts)}]"
                lines.append(
                    f"anullsrc=r={SR}:cl=stereo,atrim=end_sample={actual - cursor},aformat=sample_fmts=fltp"
                    + name
                )
                parts.append(name)
            src = inputs[c["id"]]
            if stop > actual:
                name = f"[part{lane}_{len(parts)}]"
                lines.append(
                    src
                    + f"atrim=start_sample={max(0, first)}:end_sample={first + stop - start},asetpts=N/SR/TB,"
                    f"{gain_filter(s, c, start, actual, stop)},apad=whole_len={stop - actual}" + name
                )
                parts.append(name)
            else:
                lines.append(src + "anullsink")
            cursor = stop
        lines.append("".join(parts) + f"concat=n={len(parts)}:v=0:a=1,asetpts=N/SR/TB[a{lane}]")
    mix = "".join(f"[a{i}]" for i in range(len(tracks) + 1))
    lines.append(
        mix + f"amix=inputs={len(tracks) + 1}:duration=first:normalize=0,atrim=end_sample={total}[mix]"
    )
    return args, lines


def render(root, assets, s, spec, dest, job=None, preview=False):
    job = job or Job()
    job.encoder_label = ""
    job.check()
    dest = Path(dest).resolve()
    validate(spec)
    check_encoder(spec)
    ext, video, pix, _ = CODECS[spec["codec"]]
    if dest.exists():
        raise FileExistsError(f"上書きできません。{dest.name}")
    if dest.suffix.lower() != "." + ext:
        raise ValueError(f"この形式の拡張子は .{ext} です。")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(dest.parent).free < estimate(s, spec) + 8 * 1024**2:
        raise OSError("空き容量が不足しています。")
    fps = Fraction(spec["fps"]) if spec["fps"] else rate(s)
    quiet = encoding.quiet(spec, preview)
    chip = encoding.select(job, spec, fps, preview)
    automatic = encoding.mode(spec, preview) in ("auto", "standard")
    with TemporaryDirectory(prefix=".sc-", dir=dest.parent) as td:
        titles = captions.visible(s, spec)
        title_stream = captions.stream(titles, spec, rate(s), length(s), Path(td), job) if titles else None
        args, lines = graph(root, assets, s, spec, title_stream, quiet=quiet, work=Path(td), job=job)
        tmp = Path(td) / ("render." + ext)
        filters = Path(td) / "filters.txt"
        filters.write_text(";\n".join(lines), encoding="utf-8")
        cmd = [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-n",
            "-progress",
            "pipe:1",
            "-filter_complex_threads",
            "2" if quiet else "4",
            *args,
            "-/filter_complex",
            filters,
            "-map",
            "[video]",
            "-map",
            "[mix]",
            "-r",
            str(fps),
            "-fps_mode",
            "cfr",
            "-threads:v",
            "2" if quiet else "4",
        ]
        cpu = ["-c:v", video, "-pix_fmt", pix]
        if video in ("libx264", "libx265"):
            cmd += ["-movflags", "+faststart"]
            cpu += ["-preset", "ultrafast" if preview else "veryfast"]
            if quiet and video == "libx265":
                cpu += ["-x265-params", "pools=2:frame-threads=1"]
            if spec["kbps"]:
                cpu += ["-b:v", str(int(spec["kbps"])) + "k"]
            else:
                cpu += ["-crf", "21" if preview else "17"]
            if preview:
                cpu += ["-g", "12"]
        cmd += ["-c:a", AUDIO[spec["audio"]], "-ar", str(SR)]
        if spec["audio"] == "AAC":
            cmd += ["-b:a", "192k"]
        duration = sec(length(s), s)
        label = "CPU（GPU使用不可）" if automatic else "CPU"
        if chip:
            label = "GPU / " + encoding.CHIPS[chip]
            job.progress(0, label + " で書き出し中")
            try:
                encoding.run(job, cmd + encoding.options(spec, chip), tmp, duration, label, dest.name)
                # 実際の解像度では初期化に失敗する環境や不完全な MP4 を検出する。
                if not tmp.is_file():
                    raise encoding.Failed("GPU出力を取得できませんでした。")
                try:
                    streams = probe(tmp, job)["streams"]
                except RuntimeError as exc:
                    job.check()
                    raise encoding.Failed(str(exc)) from exc
                if not encoding.complete(spec, streams, duration, fps):
                    raise encoding.Failed("GPU出力の映像または音声が不完全です。")
            except encoding.Failed:
                job.check()
                encoding.forget(spec)
                tmp.unlink(missing_ok=True)
                label = f"CPU（{encoding.CHIPS[chip]} から切替）"
                chip = None
        if not chip:
            job.check()
            job.progress(0, label + " で書き出し中")
            encoding.run(job, cmd + cpu, tmp, duration, label, dest.name)
        job.check()
        if os.name == "nt":
            os.rename(tmp, dest)  # Windows では同名ファイルがあれば失敗
        else:
            os.link(tmp, dest)
    job.encoder_label = label + ("・低負荷" if quiet else "")
    job.progress(100, f"{job.encoder_label}　{dest.name}")
    return dest


def measure(root, assets, s, job):
    args, lines = graph(root, assets, s)
    lines.append("[mix]loudnorm=I=-16:LRA=11:TP=-1:print_format=json[m]")
    with TemporaryDirectory() as td:
        script = Path(td) / "filters.txt"
        script.write_text(";\n".join(lines), encoding="utf-8")
        _, stderr = job.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-nostats",
                *args,
                "-/filter_complex",
                script,
                "-map",
                "[m]",
                "-f",
                "null",
                "-",
            ]
        )
    block = re.search(rb'\{\s*"input_i"[^}]+\}', stderr)
    if not block:
        raise ValueError("ラウドネスを測定できませんでした。")
    data = json.loads(block[0])
    return float(data["input_i"]), float(data["input_tp"])


def normalize(root, assets, s, selection, target, peak, job):
    """selection=None は全編。会話モードでは選択済みの音声のみ個別測定。"""
    result = deepcopy(s)
    if selection is None:
        targets = [result]
    else:
        targets = [c for c in result["clips"] if c["id"] in selection and c["track"].startswith("A")]
        if not targets:
            raise ValueError("会話の音声クリップを選んでください。")
    report = []
    for i, obj in enumerate(targets):
        label = "全編" if obj is result else obj["track"] + " ／ " + assets[obj["asset"]]["file"]
        job.progress(round(i / len(targets) * 100), "測定中　" + label)
        obj["correction_db"] = 0.0

        def isolated(obj=obj):
            if obj is result:
                return result
            part = deepcopy(result)
            part["clips"] = [dict(obj, at=0)]
            for t in part["tracks"].values():
                t.update(solo=False, off=False)
            return part

        before, tp = measure(root, assets, isolated(), job)
        limited = ""
        if (
            not math.isfinite(before)
            or not math.isfinite(tp)
            or sec(length(isolated()), s) < 0.4
            or before < -65
        ):
            after, post_tp, limited = before, tp, "短尺または無音のため補正なし"
        else:
            adj = min(18.0, target - before, peak - tp)
            obj["correction_db"] = round(adj, 3)
            after, post_tp = measure(root, assets, isolated(), job)
            if post_tp > peak:
                obj["correction_db"] = round(adj - (post_tp - peak) - 0.05, 3)
                after, post_tp = measure(root, assets, isolated(), job)
            if abs(after - target) > 0.3:
                limited = "ピーク上限・増幅制限などにより目標未達"
        report.append(
            f"{label}　{before:.1f} → {after:.1f} LUFS　{tp:.1f} → {post_tp:.1f} dBTP　"
            f"{obj['correction_db']:+.2f} dB　{limited}"
        )
    return result, report
