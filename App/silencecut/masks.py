"""原画を基準にしたマスク。位置・サイズの補間は映像本体の変形とは独立。"""

from fractions import Fraction
from threading import local

import av
import numpy as np
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QPainterPath

from . import keyframes as kf

MODES = {"mosaic": "モザイク", "blur": "ぼかし", "cutout": "切り抜き"}
SHAPES = {"rect": "長方形", "ellipse": "楕円"}
_cache = local()


def defaults():
    return dict(mode="mosaic", shape="rect", strength=24, rect=[0.25, 0.25, 0.75, 0.75], keys=[])


def validate(mask):
    bad = ValueError("マスクの範囲、種類、強さ、またはキーフレームが不正です。")

    def valid_rect(rect):
        return (
            isinstance(rect, list)
            and len(rect) == 4
            and all(type(v) in (int, float) and 0 <= v <= 1 for v in rect)
            and rect[0] < rect[2]
            and rect[1] < rect[3]
        )

    if (
        not isinstance(mask, dict)
        or set(mask) - {"opacity"} != set(defaults())
        or type(mask.get("opacity", 100)) is not int
        or not 0 <= mask.get("opacity", 100) <= 100
        or not isinstance(mask["mode"], str)
        or mask["mode"] not in MODES
        or not isinstance(mask["shape"], str)
        or mask["shape"] not in SHAPES
        or type(mask["strength"]) is not int
        or not 2 <= mask["strength"] <= 200
        or not valid_rect(mask["rect"])
        or not isinstance(mask["keys"], list)
    ):
        raise bad
    last = -(2**31)
    for p in mask["keys"]:
        if (
            not isinstance(p, dict)
            or set(p) != {"frame", "rect", "ease"}
            or type(p["frame"]) is not int
            or not last < p["frame"] < 2**31
            or not isinstance(p["ease"], str)
            or p["ease"] not in kf.MODES
            or not valid_rect(p["rect"])
        ):
            raise bad
        last = p["frame"]


def at(mask, frame):
    """キーの外側は最寄りの値を維持する。分割時に非表示になったキーも使う。"""
    if not mask["keys"]:
        return mask
    a, b = kf.segment(mask["keys"], frame)
    if a is b or frame == a["frame"]:
        rect = a["rect"]
    else:
        u = kf.ease((frame - a["frame"]) / (b["frame"] - a["frame"]), a["ease"])
        rect = [x + (y - x) * u for x, y in zip(a["rect"], b["rect"])]
    return dict(mask, rect=rect)


def edit(mask, frame, rect=None, *, ease=None, remove=False, clear=False):
    """変更前のデータを共有しても安全なよう、新しいリストに置換する。"""
    if rect is None:
        rect = at(mask, frame)["rect"]
    keys = [] if clear else [p for p in mask["keys"] if p["frame"] != frame]
    if not (remove or clear):
        old = next((p for p in mask["keys"] if p["frame"] == frame), None)
        mode = ease or (old["ease"] if old else "linear")
        keys.append(dict(frame=frame, rect=rect, ease=mode))
        keys.sort(key=kf.frame_of)
    return dict(mask, keys=keys, rect=keys[0]["rect"] if keys else rect)


def pixels(mask, width, height):
    left, top, right, bottom = mask["rect"]
    x = min(width - 1, int(left * width + 0.5))
    y = min(height - 1, int(top * height + 0.5))
    return x, y, max(1, int(right * width + 0.5) - x), max(1, int(bottom * height + 0.5) - y)


def effect(mask, alpha=False):
    strength = mask["strength"]
    planes = 15 if alpha else 7
    if mask["mode"] == "mosaic":
        return "pixelize", f"width={strength}:height={strength}:planes={planes}"
    return "gblur", f"sigma={strength}:planes={planes}"


def filtered(image, mask, alpha=False, region=None):
    """PyAV の同じフィルタを再利用。ドラッグ中は範囲だけを再合成する。"""
    name, args = effect(mask, alpha)
    stamp = image.cacheKey(), name, args, region
    if getattr(_cache, "stamp", None) == stamp:
        return _cache.image
    if region:
        image = image.copy(*region)
    signature = image.width(), image.height(), name, args
    # 透明な字幕は乗算済みの色と不透明度を一緒に加工し、白い字の輪郭も隠す。
    fmt = QImage.Format.Format_RGBA8888_Premultiplied if alpha else QImage.Format.Format_RGBA8888
    source = image.convertToFormat(fmt)
    array = np.frombuffer(source.constBits(), np.uint8).reshape(source.height(), source.width(), 4)
    frame = av.VideoFrame.from_ndarray(array, format="rgba")
    frame.time_base = Fraction(1, 30)
    if getattr(_cache, "signature", None) != signature:
        graph = av.filter.Graph()
        graph.link_nodes(
            graph.add_buffer(template=frame),
            graph.add("format", "pix_fmts=gbrap"),
            graph.add(name, args),
            graph.add("format", "pix_fmts=rgba"),
            graph.add("buffersink"),
        )
        graph.configure()
        _cache.graph, _cache.signature = graph, signature
    _cache.graph.push(frame)
    out = _cache.graph.pull().to_ndarray(format="rgba")
    _cache.image = QImage(
        out.data, out.shape[1], out.shape[0], out.strides[0], fmt
    ).copy()
    _cache.stamp = stamp
    return _cache.image


def faded(image, opacity):
    if opacity == 100:
        return image
    result = QImage(image.size(), QImage.Format.Format_ARGB32_Premultiplied)
    result.fill(Qt.GlobalColor.transparent)
    if opacity:
        with QPainter(result) as painter:
            painter.setOpacity(opacity/100)
            painter.drawImage(0, 0, image)
    return result


def mosaic_region(mask, width, height):
    """原画の左上をブロックの原点に保ち、マスクに触れるブロックだけ処理。"""
    x, y, w, h = pixels(mask, width, height)
    size = mask["strength"]
    left, top = x - x % size, y - y % size
    right = min(width, (x + w + size - 1) // size * size)
    bottom = min(height, (y + h + size - 1) // size * size)
    return left, top, right - left, bottom - top


def apply(image, mask, *, alpha=False):
    if not mask or mask.get("opacity") == 0:
        return image
    opacity = mask.get("opacity", 100)
    path = QPainterPath()
    bounds = QRectF(*pixels(mask, image.width(), image.height()))
    if mask["shape"] == "ellipse":
        path.addEllipse(bounds)
    else:
        path.addRect(bounds)
    fmt = QImage.Format.Format_ARGB32_Premultiplied if alpha else QImage.Format.Format_ARGB32
    x = y = 0
    if mask["mode"] == "cutout":
        result = faded(image, 100-opacity)
        layer = image
    else:
        result = QImage(image).convertToFormat(fmt)
        region = None
        if mask["mode"] == "mosaic":
            bounds_px = mosaic_region(mask, image.width(), image.height())
            # 小さな字幕や全面に近い範囲ではコピーを増やさない。
            if bounds_px[2] * bounds_px[3] < image.width() * image.height() * 0.75:
                region = bounds_px
                x, y = region[:2]
        layer = filtered(image, mask, alpha, region)
    with QPainter(result) as painter:
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        if mask["mode"] != "cutout":
            painter.setOpacity(opacity/100)
        painter.setClipPath(path)
        painter.drawImage(x, y, layer)
    return result


def coverage(mask, offset, count):
    """FFmpeg のグレー画像用。各走査線の先頭でだけ、時刻 N に対する四辺を計算。"""
    edges = []
    for i, bound in enumerate(("W", "H", "W", "H")):
        keys = [dict(frame=p["frame"], ease=p["ease"], edge=p["rect"][i]) for p in mask["keys"]]
        value = kf.expression(keys, "edge", offset, count, "N") if keys else f"{mask['rect'][i]:.15g}"
        edge = f"floor({bound}*({value})+0.5)"
        edge = f"min({bound}-1,{edge})" if i < 2 else f"max(ld({i - 2})+1,{edge})"
        edges.append(f"st({i},{edge})")
    if mask["shape"] == "rect":
        edges.append("st(4,between(Y,ld(1),ld(3)-1))")
        test = "ld(4)*between(X,ld(0),ld(2)-1)"
    else:
        edges += [
            "st(4,ld(0)+ld(2)-1)",
            "st(5,(ld(2)-ld(0))^2)",
            "st(6,1-((2*Y+1-ld(1)-ld(3))/(ld(3)-ld(1)))^2)",
        ]
        test = "lte((2*X-ld(4))^2,ld(5)*ld(6))"
    return "if(eq(X,0)," + ";".join(edges) + ");" + test


def fill_matte(plane, shape, rect, value):
    """画素中心での内外判定。楕円の左右端だけを行ごとに求める。"""
    x, y, w, h = rect
    plane.fill(0)
    if shape == "rect":
        plane[y:y + h, x:x + w] = value
        return
    distance = (2 * np.arange(h, dtype=np.float64) + 1 - h) / h
    span = np.sqrt(w * w * (1 - distance * distance)).astype(np.int32)
    for row, inset in enumerate(((w - span) // 2).tolist(), y):
        plane[row, x + inset:x + w - inset] = value


def matte_file(path, size, mask, offset, count, job, limit):
    """原寸の白黒マスクを1枚ずつ圧縮する。動きがなければ1枚のみ。"""
    w, h = size
    strength = round(255 * mask.get("opacity", 100) / 100)
    encoder = av.CodecContext.create("png", "w")
    encoder.width, encoder.height = size
    encoder.pix_fmt = "gray"
    encoder.thread_count = 1
    encoder.options = {"compression_level": "1"}
    encoder.time_base = Fraction(1, 30)
    plane = np.empty((h, w), dtype=np.uint8)
    last = None
    with path.open("xb") as f:
        for frame in range(count):
            job.check()
            if count > 90 and frame % 30 == 0:
                job.progress(0, f"マスクの準備中　{frame + 1} / {count}")
            bounds = pixels(at(mask, offset + frame), w, h)
            if bounds != last:
                fill_matte(plane, mask["shape"], bounds, strength)
                packets = encoder.encode(av.VideoFrame.from_ndarray(plane, format="gray"))
                if len(packets) != 1:
                    return False
                packed = bytes(packets[0])
                last = bounds
            if f.tell() + len(packed) > limit:
                return False
            f.write(packed)
    return True


def filters(lines, source, mask, label, offset, count, *, prepared=None):
    """原本の向きで合成してからクロップ・倍率・レーン合成を適用。元の透過も保持する。"""
    validate(mask)
    opacity = mask.get("opacity", 100)
    if not opacity:
        return source
    base, matte, fx = (f"[{label}{k}]" for k in ("base", "matte", "fx"))
    if mask["mode"] == "cutout":
        test = coverage(mask, offset, count)
        lines.append(f"{source},format=gbrap,split=2{base}[{label}alpha]")
        weight = f"(1-{opacity}/100+({test})*{opacity}/100)" if opacity < 100 else f"({test})"
        lines.append(f"[{label}alpha]alphaextract,geq=lum='{weight}*p(X,Y)':i=nearest{matte}")
        return f"{base}{matte}alphamerge"
    name, args = effect(mask)
    if prepared:
        lines.append(f"{source},format=gbrap,split=2{base}[{label}input]")
        lines.append(f"{prepared}format=gbrap{matte}")
    else:
        test = coverage(mask, offset, count)
        lines.append(f"{source},format=gbrap,split=3{base}[{label}input][{label}gray]")
        lines.append(f"[{label}gray]alphaextract,geq=lum='({test})*{round(255*opacity/100)}',format=gbrap{matte}")
    lines.append(f"[{label}input]{name}={args}{fx}")
    return f"{base}{fx}{matte}maskedmerge=planes=7"
