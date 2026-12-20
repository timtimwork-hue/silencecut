"""クリップ先頭からのフレームで補間。トリム範囲外の点も曲線の復元に使う。"""

from bisect import bisect_right
from math import isfinite
from operator import itemgetter

from . import geometry

VIDEO = ("sx", "sy", "x", "y")
AUDIO = ("db",)
MODES = {"linear": "線形", "in": "イーズイン", "out": "イーズアウト", "smooth": "イーズイン・アウト"}
LIMITS = {"sx": (1, 800), "sy": (1, 800), "x": (-2000, 2000), "y": (-2000, 2000), "db": (-96, 24)}
frame_of = itemgetter("frame")


def fields(c):
    return VIDEO if c["track"].startswith("V") else AUDIO


def validate(c):
    if "keyframes" not in c:
        return
    points = c["keyframes"]
    bad = ValueError("キーフレームの時刻、値または補間方法が不正です。")
    if not c["track"].startswith(("V", "A")) or not isinstance(points, list) or not points:
        raise bad
    names = fields(c)
    last = -(2**31)
    for point in points:
        if not isinstance(point, dict) or set(point) != {"frame", "ease", *names}:
            raise bad
        f = point["frame"]
        if type(f) is not int or not last < f < 2**31:
            raise bad
        if not isinstance(point["ease"], str) or point["ease"] not in MODES:
            raise bad
        for k in names:
            v = point[k]
            low, high = LIMITS[k]
            if type(v) not in (int, float) or not low <= v <= high or not isfinite(v):
                raise bad
        last = f


def shift_start(c, delta):
    for point in c.get("keyframes", ()):
        point["frame"] -= delta
    for point in c.get("visual", {}).get("mask", {}).get("keys", ()):
        point["frame"] -= delta


def visible(c):
    return [p for p in c.get("keyframes", ()) if 0 <= p["frame"] < c["length"]]


def bounded_frame(c, src, target):
    lo, hi = 0, c["length"] - 1
    for p in visible(c):
        if p["frame"] < src:
            lo = p["frame"] + 1
        if p["frame"] > src:
            hi = p["frame"] - 1
            break
    return max(lo, min(hi, target))


def segment(points, frame):
    i = bisect_right(points, frame, key=frame_of)
    return points[max(0, i - 1)], points[min(i, len(points) - 1)]


def ease(u, mode):
    if mode == "in":
        return u * u
    if mode == "out":
        return u * (2 - u)
    if mode == "smooth":
        return u * u * (3 - 2 * u)
    return u


def values(c, frame):
    points = c.get("keyframes")
    if not points:
        if c["track"].startswith("A"):
            return {"db": 0.0}
        v = c.get("visual") or geometry.defaults()
        return {k: v[k] for k in VIDEO}
    left, right = segment(points, frame)
    if left is right or left["frame"] == frame:
        return {k: left[k] for k in fields(c)}
    u = (frame - left["frame"]) / (right["frame"] - left["frame"])
    t = ease(u, left["ease"])
    return {k: left[k] + (right[k] - left[k]) * t for k in fields(c)}


def visual(c, n):
    if c.get("masks"):
        from .clip_masks import visual_clip
        c = visual_clip(c, n)
    v = c.get("visual") or geometry.defaults()
    if v.get("mask", {}).get("keys"):
        from .masks import at

        v = dict(v, mask=at(v["mask"], n - c["at"]))
    return dict(v, **values(c, n - c["at"])) if c.get("keyframes") else v


def edit(c, frame, changes=None, *, move_from=None, remove=False, clear=False):
    """同じ時刻の変更は上書き。移動先に別の点があれば元の点を残して拒否。"""
    if clear:
        c.pop("keyframes", None)
        return
    if type(frame) is not int or not 0 <= frame < c["length"]:
        raise ValueError("再生ヘッドをクリップ内に移動してください。")
    points = c.get("keyframes", [])
    source = frame if move_from is None else move_from
    old = next((p for p in points if p["frame"] == source), None)
    if move_from is not None and not old:
        raise ValueError("移動元のキーフレームがありません。")
    remaining = [p for p in points if p is not old]
    if not remove:
        if any(p["frame"] == frame for p in remaining):
            raise ValueError("そこにはすでにキーフレームがあります。")
        if changes and set(changes) - {*fields(c), "ease"}:
            raise ValueError("キーフレームの項目が不正です。")
        point = dict(old or dict(values(c, frame), ease="linear"), frame=frame)
        point.update(changes or {})
        remaining.append(point)
        remaining.sort(key=frame_of)
    if remaining:
        validate(dict(c, keyframes=remaining))
        c["keyframes"] = remaining
    else:
        c.pop("keyframes", None)


def audio_curve(c, sample):
    """丸めた絶対サンプル時刻をプレビューとエンコードで共用。"""
    return [dict(p, frame=sample(c["at"] + p["frame"]) - sample(c["at"])) for p in c.get("keyframes", ())]


def audio_factors(points, first, count):
    # プレビューは1フレームずつ処理。次の点は早くてもこのブロックの直後。
    import numpy as np

    left, right = segment(points, first)
    if left is right or left["db"] == right["db"]:
        return 10 ** (left["db"] / 20)
    u = (np.arange(count) + first - left["frame"]) / (right["frame"] - left["frame"])
    db = left["db"] + (right["db"] - left["db"]) * ease(u, left["ease"])
    return np.power(10.0, db / 20).astype(np.float32)[:, None]


def expression(points, field, offset, count, counter="n"):
    """音声はサンプル番号、映像は PTS から得たフレーム番号で補間する。
    区間を二分して条件の深さを抑える。式には検証済みの数値だけを使う。
    """

    def num(value):
        return format(float(value), ".15g")

    def part(first):
        left, right = segment(points, first)
        if left is right or left[field] == right[field]:
            return num(left[field])
        u = f"(({counter}-({left['frame'] - offset}))/{right['frame'] - left['frame']})"
        t = {
            "linear": u,
            "in": f"({u}*{u})",
            "out": f"({u}*(2-{u}))",
            "smooth": f"({u}*{u}*(3-2*{u}))",
        }[left["ease"]]
        return f"({num(left[field])}+({num(right[field] - left[field])})*{t})"

    def branch(first, lo, hi):
        if lo >= hi:
            return part(first)
        mid = (lo + hi) // 2
        frame = points[mid]["frame"]
        a = branch(first, lo, mid)
        b = branch(frame, mid + 1, hi)
        return a if a == b else f"if(lt({counter},{frame - offset}),{a},{b})"

    return branch(
        offset,
        bisect_right(points, offset, key=frame_of),
        bisect_right(points, offset + count - 1, key=frame_of),
    )
