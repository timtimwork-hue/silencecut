"""動画・画像・字幕に重ねるマスク。時刻は本体先頭、キーはマスク先頭からのフレーム数。"""

from bisect import bisect_right
from copy import deepcopy
from operator import itemgetter
from uuid import uuid4

from . import masks

start = itemgetter("at")


def end(part):
    return part["at"] + part["length"]


def parts(c):
    if "masks" in c:
        return c["masks"]
    if mask := c.get("visual", {}).get("mask"):
        # 旧形式のマスクは編集するまでそのまま維持する。
        return [dict(id=c["id"]+"-mask", at=0, length=c["length"], mask=mask)]
    return ()


def visual_clip(c, n):
    """マスク境界で分けた区間を従来の映像合成へ渡す。キーの起点だけを本体に合わせる。"""
    if not c.get("masks"):
        return c
    from . import geometry

    view = dict(c)
    del view["masks"]
    part = active(c, n-c["at"])
    if part:
        mask = part["mask"]
        if part["at"] and mask["keys"]:
            mask = dict(mask, keys=[dict(k, frame=k["frame"] + part["at"]) for k in mask["keys"]])
        view["visual"] = dict(c.get("visual") or geometry.defaults(), mask=mask)
    return view


def validate(c):
    if "masks" not in c:
        return
    parts = c["masks"]
    if (not isinstance(parts, list) or not parts or not c["track"].startswith(("V","T"))
            or c.get("visual", {}).get("mask")):
        raise ValueError("マスクの一覧または適用先が不正です。")
    last = 0
    ids = set()
    for part in parts:
        if (
            not isinstance(part, dict)
            or set(part) != {"id", "at", "length", "mask"}
            or not isinstance(part["id"], str) or not part["id"] or part["id"] in ids
            or type(part["at"]) is not int or type(part["length"]) is not int
            or not last <= part["at"] < end(part) <= c["length"]
        ):
            raise ValueError("マスクの区間はクリップの内側で、互いに重ならないようにしてください。")
        ids.add(part["id"])
        masks.validate(part["mask"])
        last = end(part)


def find(c, ident):
    for part in parts(c):
        if part["id"] == ident:
            return part
    raise ValueError("マスクを選択してください。")


def active(c, frame):
    parts = c.get("masks", ())
    i = bisect_right(parts, frame, key=start) - 1
    return parts[i] if i >= 0 and frame < end(parts[i]) else None


def slot(c, frame):
    """既存のマスク、または再生ヘッドを含む空き区間を返す。"""
    items = parts(c)
    i = bisect_right(items, frame, key=start)
    if i and frame < end(items[i-1]):
        part = items[i-1]
        return part["at"], end(part), part["id"]
    return end(items[i-1]) if i else 0, items[i]["at"] if i < len(items) else c["length"], None


def store(c, parts):
    if parts:
        parts = sorted(parts, key=start)
        validate(dict(c, masks=parts))
        c["masks"] = parts
    else:
        c.pop("masks", None)


def put(c, lo, hi, mask, ident=None):
    if ident:
        find(c, ident)
    parts = [p for p in c.get("masks", ()) if p["id"] != ident]
    if mask is not None:
        ident = ident or uuid4().hex[:12]
        parts.append(dict(id=ident, at=lo, length=hi-lo, mask=deepcopy(mask)))
    store(c, parts)
    return ident if mask is not None else None


def section(part, lo, hi, origin=0, *, new=False):
    """先頭を切っても、非表示の前後のキーを含めて同じ補間曲線を保つ。"""
    value = part["mask"]
    delta = lo - part["at"]
    if delta:
        value = dict(value, keys=[dict(k, frame=k["frame"] - delta) for k in value["keys"]])
    return dict(part, id=uuid4().hex[:12] if new else part["id"], at=lo-origin, length=hi-lo, mask=value)


def retain(c, source, offset):
    parts = []
    for part in source.get("masks", ()):
        lo, hi = max(part["at"], offset), min(end(part), offset + c["length"])
        # 本体全体を覆うマスクは、本体を延ばした部分にも効かせる。
        # 分割時と、範囲を指定したマスクは既存の時刻を維持する。
        if c is not source and c["id"] == source["id"] and part["length"] == source["length"]:
            lo, hi = offset, offset + c["length"]
        if lo < hi:
            parts.append(section(part, lo, hi, offset, new=c["id"] != source["id"]))
    store(c, parts)


def bounds(c, part):
    items = parts(c)
    i = items.index(part)
    return end(items[i-1]) if i else 0, items[i+1]["at"] if i+1 < len(items) else c["length"]


def placement(part, op, pos, low, high):
    a, b = part["at"], end(part)
    if op == "move":
        a = max(low, min(high - part["length"], pos))
        return a, a + part["length"]
    if op == "left":
        return max(low, min(b - 1, pos)), b
    if op == "right":
        return a, min(high, max(a + 1, pos))
    raise ValueError("マスクを移動するか、端をドラッグして長さを変更してください。")


def edit(c, ident, op, pos):
    part = find(c, ident)
    parts = [p for p in c["masks"] if p is not part]
    if op in ("delete", "ripple"):
        ident = None
    elif op == "split":
        if not part["at"] < pos < end(part):
            raise ValueError("マスクの内側に再生ヘッドを移動してください。")
        right = section(part, pos, end(part), new=True)
        parts.extend([section(part, part["at"], pos), right])
        ident = right["id"]
    else:
        a, b = placement(part, op, pos, *bounds(c, part))
        parts.append(dict(part, at=a) if op == "move" else section(part, a, b))
    store(c, parts)
    return ident


def layer(clip, part):
    """タイムライン表示用。素材・発話・音声のクリップ一覧には追加しない。"""
    return dict(id=part["id"], track=clip["track"], at=clip["at"] + part["at"],
                length=part["length"], owner=clip, part=part)


def validate_pool(p):
    pool = p.get("undocked_masks", [])
    if not isinstance(pool, list):
        raise ValueError("未接続マスクの一覧が不正です。")
    seen = set()
    for item in pool:
        if (not isinstance(item, dict) or set(item) != {"id", "length", "mask"}
                or not isinstance(item["id"], str) or not item["id"] or item["id"] in seen
                or type(item["length"]) is not int or not 1 <= item["length"] < 2**31):
            raise ValueError("未接続マスクの内容が不正です。")
        masks.validate(item["mask"])
        seen.add(item["id"])


def fit(item, length):
    """付け替え先の両端にキーの時刻を合わせる。同じフレームに重なるキーは統合。"""
    value = item["mask"]
    if not value["keys"] or length == item["length"]:
        return value
    if min(length, item["length"]) == 1:
        return masks.edit(value, 0, clear=True)
    keys = {}
    scale = (length-1) / (item["length"]-1)
    for point in value["keys"]:
        x = point["frame"]
        frame = round(x*scale)
        if x < 0:
            frame = min(-1, frame)
        elif x >= item["length"]:
            frame = max(length, frame)
        keys[frame] = dict(point, frame=frame)
    return dict(value, keys=list(keys.values()), rect=next(iter(keys.values()))["rect"])
