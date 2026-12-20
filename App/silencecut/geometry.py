"""画面内の座標を原本と出力の比率で保持し、表示と書き出しで共有する。"""

import math


def defaults():
    return dict(x=0.0, y=0.0, sx=100.0, sy=100.0, crop=[0.0, 0.0, 1.0, 1.0])


def dimensions(a):
    w, h = a["width"], a["height"]
    return (h, w) if a.get("rotation", 0) % 180 else (w, h)


def source_rect(a, visual):
    w, h = dimensions(a)
    left, top, right, bottom = visual["crop"]
    l, t = round(w * left), round(h * top)
    return l, t, round(w * right) - l, round(h * bottom) - t


def validate(a, v):
    try:
        if set(v) - {"mask"} != set(defaults()) or not isinstance(v["crop"], list):
            raise ValueError
        if not all(
            type(n) in (int, float) and math.isfinite(n)
            for n in (*v["crop"], v["x"], v["y"], v["sx"], v["sy"])
        ):
            raise ValueError
        if not (1 <= v["sx"] <= 800 and 1 <= v["sy"] <= 800):
            raise ValueError
        if max(abs(v["x"]), abs(v["y"])) > 2000:
            raise ValueError
        if any(n < 0 or n > 1 for n in v["crop"]) or min(source_rect(a, v)[2:]) < 1:
            raise ValueError
    except (TypeError, KeyError, ValueError, OverflowError) as exc:
        raise ValueError("位置、倍率または切り抜き範囲が不正です。") from exc
    if "mask" in v:
        from .masks import validate as validate_mask

        validate_mask(v["mask"])


def base(a, spec):
    """全体のフィット設定から、変形前の中心座標とサイズを求める。"""
    w, h = spec["width"], spec["height"]
    sw, sh = dimensions(a)
    sar = a.get("sar", 1)
    if a.get("rotation", 0) % 180:
        sh *= sar
    else:
        sw *= sar
    crop = spec["fit"] == "crop"
    scale = (max if crop else min)(w / sw, h / sh)
    quant = math.ceil if crop else int
    tw, th = max(2, quant(sw * scale / 2) * 2), max(2, quant(sh * scale / 2) * 2)
    x = w / 2 + ((w - tw) * (spec["x"] / 100 - 0.5) if crop else 0)
    y = h / 2 + ((h - th) * (spec["y"] / 100 - 0.5) if crop else 0)
    return x, y, tw, th


def destination(a, spec, v):
    """切り抜き後の中心を移動し、XY の倍率を独立に適用する。"""
    cx, cy, bw, bh = base(a, spec)
    sw, sh = dimensions(a)
    _, _, cw, ch = source_rect(a, v)
    w = bw * cw / sw * v["sx"] / 100
    h = bh * ch / sh * v["sy"] / 100
    return cx + v["x"] * spec["width"] / 100 - w / 2, cy + v["y"] * spec["height"] / 100 - h / 2, w, h


def place(a, spec, v, cx, cy):
    x, y, _, _ = base(a, spec)
    return dict(
        v,
        x=max(-2000, min(2000, (cx - x) * 100 / spec["width"])),
        y=max(-2000, min(2000, (cy - y) * 100 / spec["height"])),
    )


def recrop(a, spec, v, rect):
    """切り抜きで残った部分の画面上の位置を変えない。rect は原本座標。"""
    sw, sh = dimensions(a)
    l, t, cw, ch = source_rect(a, v)
    x, y, w, h = destination(a, spec, v)
    left, top, width, height = rect
    cx = x + (left - l + width / 2) * w / cw
    cy = y + (top - t + height / 2) * h / ch
    crop = [left / sw, top / sh, (left + width) / sw, (top + height) / sh]
    return place(a, spec, dict(v, crop=crop), cx, cy)


def raster(a, spec, v):
    """描画直前に一度だけ整数化。大きな拡大時は画面外の原画を先に除外。"""
    src = list(source_rect(a, v))
    dst = list(destination(a, spec, v))
    for i, bound in enumerate((spec["width"], spec["height"])):
        start, size, count = dst[i], dst[i + 2], src[i + 2]
        if start >= bound or start + size <= 0:
            return None
        # 端の画素も含めて切り出し、最後の端数は合成時にクリップする。
        step = size / count
        lo = max(0, math.floor(-start / step))
        hi = min(count, math.ceil((bound - start) / step))
        src[i] += lo
        src[i + 2] = hi - lo
        dst[i] = round(start + lo * step)
        dst[i + 2] = max(1, round(start + hi * step) - dst[i])
    return tuple(src), tuple(dst)
