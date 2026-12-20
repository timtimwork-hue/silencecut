"""編集区間はすべて [start, end)。音声の境界は絶対フレームから丸める。"""

from copy import deepcopy
from fractions import Fraction
from uuid import uuid4

from . import caption_actions, clip_masks, captions, geometry, keyframes

SR = 48000
DEFAULTS = dict(db=-45.0, minimum=0.6, before=0.1, after=0.1)


def rate(s):
    return Fraction(s["fps"])


def sec(n, s):
    return float(n / rate(s))


def samples(n, s):
    return round(n * SR / rate(s))


def timecode(n, s):
    ms = round(n * 1000 / rate(s))
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02}.{ms % 1000:03}"


def sequence(name="シーケンス 1", fps="30"):
    tracks = {}
    for kind in ("V", "A"):
        for i in range(1, 6):
            tracks[f"{kind}{i}"] = dict(lock=False, off=False, solo=False, db=0.0)
    return dict(
        name=name,
        fps=str(fps),
        sample_rate=SR,
        tracks=tracks,
        clips=[],
        master_db=0.0,
        correction_db=0.0,
        primary=None,
    )


def project():
    return dict(
        version=1,
        assets={},
        active=0,
        sequences=[sequence()],
        silence=DEFAULTS.copy(),
        loudness=dict(target=-16.0, peak=-1.0),
        export=[],
        outputs=[],
    )


def active(p):
    return p["sequences"][p["active"]]


def end(c):
    return c["at"] + c["length"]


def length(s):
    return max((end(c) for c in s["clips"]), default=0)


def frames(a, s):
    return max(1, round(Fraction(str(a["seconds"])) * rate(s)))


def set_sample(c, s):
    if c["track"].startswith("A"):
        c["in_sample"] = samples(c["in"], s)
        c["sample_count"] = samples(end(c), s) - samples(c["at"], s)


def uid():
    return uuid4().hex[:12]


def add(s, assets, key, track, at, start=0, size=None, audio=0, pair=True, *, batch=False):
    if track in captions.LANES:
        raise ValueError("字幕レーンには「字幕」ボタンから文字を追加します。")
    a = assets[key]
    movie = track.startswith("V")
    if movie and not a["video"]:
        raise ValueError("音声素材は A トラックに配置してください。")
    if not movie and not a["audio"]:
        raise ValueError("この素材に音声はありません。")
    tracks = [track]
    if pair and movie and a["audio"]:
        tracks.append("A" + track[1:])
    link = uid() if len(tracks) > 1 else None
    size = frames(a, s) - start if size is None else size
    placed = []
    for tr in tracks:
        unlocked(s, tr)
        c = dict(
            id=uid(),
            asset=key,
            track=tr,
            at=at,
            length=size,
            link=link,
            audio=audio,
            db=0.0,
            correction_db=0.0,
            **{"in": start},
        )
        set_sample(c, s)
        placed.append(c)
    if not batch:
        check(s, assets, s["clips"] + placed)
    s["clips"].extend(placed)
    return placed[0]["id"]


def unlocked(s, tr):
    if s["tracks"][tr]["lock"]:
        raise ValueError(tr + " はロックされています。")


def check(s, assets, clips=None):
    if not 0 < rate(s) <= 240:
        raise ValueError("フレームレートが範囲外です。")
    tails, ids = {}, set()
    for c in sorted(s["clips"] if clips is None else clips, key=lambda x: x["at"]):
        t = c["track"]
        title = t in captions.LANES
        a = None if title else assets[c["asset"]]
        if t not in s["tracks"] or c["id"] in ids:
            raise ValueError("クリップの識別子またはトラックが不正です。")
        ids.add(c["id"])
        keyframes.validate(c)
        if "opacity" in c and (not t.startswith(("V", "T")) or type(c["opacity"]) is not int
                               or not 0 <= c["opacity"] <= 100):
            raise ValueError("不透明度を 0〜100% で指定してください。")
        clip_masks.validate(c)
        if (
            c["length"] < 1
            or min(c["in"], c["at"]) < 0
            or (not title and not a.get("still") and c["in"] + c["length"] > frames(a, s))
        ):
            raise ValueError("素材の範囲またはタイムラインの先頭を越えています。")
        if tails.get(t, 0) > c["at"]:
            raise ValueError(t + " に他のクリップがあります。空いている場所を選んでください。")
        if title:
            if c["link"] or c["in"] != 0 or type(c["at"]) is not int or type(c["length"]) is not int:
                raise ValueError("字幕の区間が不正です。")
            captions.validate(c["caption"])
            caption_actions.validate(c)
            if "portrait" in c:
                captions.validate(c["portrait"])
                if c["portrait"]["text"] != c["caption"]["text"]:
                    raise ValueError("横・縦の字幕本文が一致しません。")
        elif t.startswith("A"):
            if not 0 <= c["audio"] < len(a["audio"]):
                raise ValueError("音声ストリームが見つかりません。")
            set_sample(c, s)
        elif not a["video"]:
            raise ValueError("映像ストリームが見つかりません。")
        elif "visual" in c:
            geometry.validate(a, c["visual"])
        tails[t] = end(c)


def clip(s, ident):
    for c in s["clips"]:
        if c["id"] == ident:
            return c
    raise ValueError("クリップを選択してください。")


def group(s, c):
    return [x for x in s["clips"] if x["id"] == c["id"] or (c["link"] and x["link"] == c["link"])]


def set_caption(p, at, stop, settings, ident=None, lane=None, portrait=False):
    """字幕レーンは最初に字幕を置いたときに作成する。"""
    s = active(p)
    prev = clip(s, ident) if ident else None
    lane = lane or (prev["track"] if prev else "T1")
    if lane in s["tracks"]:
        unlocked(s, lane)
    if lane not in captions.LANES or (prev and prev["track"] != lane):
        raise ValueError("字幕クリップを選択してください。")
    captions.validate(settings)
    c = dict(
        id=ident or uid(),
        track=lane,
        link=None,
        at=at,
        length=stop - at,
        caption=deepcopy(settings),
        **{"in": 0},
    )
    if prev and "speech" in prev:
        c["speech"] = dict(prev["speech"], edited=True)
    if prev and "masks" in prev:
        clip_masks.retain(c, prev, 0 if c["length"] == prev["length"] else at - prev["at"])
    if prev:
        caption_actions.remap(c, prev, settings["text"])
        if "opacity" in prev:
            c["opacity"] = prev["opacity"]
    if prev and (portrait or "portrait" in prev):
        old = prev["caption"]
        other = old if portrait else prev["portrait"]
        other = dict(other)
        if old["text"] != settings["text"]:
            other.pop("size_ranges", None)
            remapped = captions.remap_colors(other, settings["text"])
            other.pop("color_ranges", None)
            if remapped:
                other["color_ranges"] = remapped
        other["text"] = settings["text"]
        c["portrait" if portrait else "caption"] = deepcopy(settings)
        c["caption" if portrait else "portrait"] = other
    tracks = dict(s["tracks"])
    for name in captions.LANES[:int(lane[1])]:
        tracks.setdefault(name, dict(off=False, lock=False, solo=False, db=0.0))
    clips = [c if x["id"] == ident else x for x in s["clips"]]
    if not ident:
        clips.append(c)
    check(dict(s, tracks=tracks), p["assets"], clips)
    s.update(tracks=tracks, clips=clips)
    p["version"] = max(p["version"], 4 if lane != "T1" or "portrait" in c else 3 if captions.OPTIONAL.intersection(settings) else 2)
    if "color_ranges" in settings:
        p["version"] = max(6, p["version"])
    return c["id"]


def edit_key(p, ident, frame, changes=None, **options):
    s = active(p)
    c = clip(s, ident)
    unlocked(s, c["track"])
    if c["track"][0] not in ("V", "A"):
        raise ValueError("映像または音声クリップを選択してください。")
    keyframes.edit(c, frame, changes, **options)
    if c.get("keyframes"):
        p["version"] = max(5, p["version"])
    return ident


def edit_mask(p, ident, part, op, pos=0, *, stop=None, mask=None):
    """本体の編集履歴とロックを共有。既存のマスクを初めて編集したときに新形式に変換。"""
    s = active(p)
    original = clip(s, ident)
    c = deepcopy(original)
    if not c["track"].startswith(("V", "T")):
        raise ValueError("マスクを重ねる動画・画像・字幕を選択してください。")
    unlocked(s, c["track"])
    if c.get("visual", {}).get("mask"):
        c["masks"] = clip_masks.parts(c)
        c["visual"].pop("mask")
        if c["visual"] == geometry.defaults():
            del c["visual"]
    if op == "put":
        selected = clip_masks.put(c, pos - c["at"], stop - c["at"], mask, part)
    else:
        selected = clip_masks.edit(c, part, op, pos - c["at"])
    if "speech" in c:
        c["speech"]["edited"] = True
    if c != original:
        original.clear()
        original.update(c)
        p["version"] = max(7, p["version"])
    return selected


def set_opacity(p, ident, value, part=None):
    s = active(p)
    c = clip(s, ident)
    unlocked(s, c["track"])
    if not c["track"].startswith(("V", "T")) or type(value) is not int or not 0 <= value <= 100:
        raise ValueError("動画・画像・字幕またはマスクの不透明度を 0〜100% で指定してください。")
    item = clip_masks.find(c, part) if part else None
    obj = dict(item["mask"]) if item else c
    if value == obj.get("opacity", 100):
        return
    if value == 100:
        obj.pop("opacity", None)
    else:
        obj["opacity"] = value
    if item:
        edit_mask(p, ident, part, "put", c["at"] + item["at"], stop=c["at"]+clip_masks.end(item), mask=obj)
    if "speech" in c:
        c["speech"]["edited"] = True
    p["version"] = max(7, p["version"])


def undock_mask(p, ident, part):
    item = clip_masks.find(clip(active(p), ident), part)
    saved = dict(id=uid(), length=item["length"], mask=deepcopy(item["mask"]))
    edit_mask(p, ident, part, "delete")
    p.setdefault("undocked_masks", []).append(saved)
    return saved["id"]


def stored_mask(p, key):
    for item in p.get("undocked_masks", ()):
        if item["id"] == key:
            return item
    raise ValueError("未接続のマスクを選択してください。")


def forget_mask(p, key):
    item = stored_mask(p, key)
    p["undocked_masks"].remove(item)
    if not p["undocked_masks"]:
        del p["undocked_masks"]


def dock_mask(p, ident, key, start, stop, fit=True):
    item = stored_mask(p, key)
    if stop <= start or (not fit and item["length"] > stop-start):
        raise ValueError("マスクが収まりません。適用区間を広げるか、長さを合わせてください。")
    if not fit:
        stop = start + item["length"]
    part = edit_mask(p, ident, None, "put", start, stop=stop, mask=clip_masks.fit(item, stop-start))
    forget_mask(p, key)
    return part


def set_mask(p, ident, mask):
    s = active(p)
    c = clip(s, ident)
    if c["track"] in captions.LANES or c.get("masks"):
        if len(c.get("masks", ())) > 1:
            raise ValueError("編集するマスククリップを選択してください。")
        part = next(iter(c.get("masks", ())), None)
        start = c["at"] + part["at"] if part else c["at"]
        edit_mask(p, ident, part and part["id"], "put", start,
                          stop=start + (part or c)["length"], mask=mask)
        return ident
    visual = dict(c.get("visual") or geometry.defaults())
    if mask is None:
        visual.pop("mask", None)
    else:
        visual["mask"] = mask
    set_visual(s, p["assets"], ident, visual)
    if mask is not None:
        p["version"] = max(6, p["version"])
    return ident


def set_visual(s, assets, ident, visual):
    c = clip(s, ident)
    if not c["track"].startswith("V"):
        raise ValueError("映像または画像のクリップを選択してください。")
    unlocked(s, c["track"])
    geometry.validate(assets[c["asset"]], visual)
    if visual == geometry.defaults():
        c.pop("visual", None)
    else:
        c["visual"] = deepcopy(visual)
    return ident


def edit(s, assets, ident, op, pos=0, dest=None, partner=None):
    """ロック・重複で操作が失敗した場合も元データを保つ。"""
    new = deepcopy(s)
    c = clip(new, ident)
    peers = group(new, c)
    for x in peers:
        unlocked(new, x["track"])
    if "speech" in c:
        c["speech"]["edited"] = True
    result = ident
    if op == "link":
        if c["track"] in captions.LANES:
            raise ValueError("字幕は独立したレーンで編集します。")
        if c["link"]:
            for x in peers:
                x["link"] = None
        else:
            choices = [
                x
                for x in new["clips"]
                if x["at"] == c["at"]
                and x["length"] == c["length"]
                and x["track"][0] != c["track"][0]
                and x["track"] not in captions.LANES
                and not x["link"]
                and (not partner or x["id"] == partner)
            ]
            if len(choices) != 1:
                raise ValueError("同じ位置・長さの映像と音声を Ctrl キーで2つ選んでください。")
            unlocked(new, choices[0]["track"])
            c["link"] = choices[0]["link"] = uid()
    elif op == "split":
        if not c["at"] < pos < end(c):
            raise ValueError("選択クリップの内側へ再生ヘッドを移動してください。")
        link = uid() if c["link"] else None
        for x in peers:
            tail = dict(deepcopy(x), id=uid(), link=link, at=pos, length=end(x) - pos)
            x["length"] = pos - x["at"]
            keyframes.shift_start(tail, x["length"])
            if "masks" in x:
                clip_masks.retain(tail, x, x["length"])
                clip_masks.retain(x, x, 0)
            if x["track"] not in captions.LANES and not assets[x["asset"]].get("still"):
                tail["in"] += x["length"]
            new["clips"].append(tail)
            if x == c:
                result = tail["id"]
    elif op in ("delete", "ripple"):
        if "speech" in c:
            # 手動で取り除いた字幕は、同じ原文の再配置でも復活させない。
            new["hidden_words"] = sorted(set(new.get("hidden_words", [])) | set(c["speech"]["refs"]))
        lanes = {x["track"] for x in peers}
        new["clips"] = [x for x in new["clips"] if x not in peers]
        if op == "ripple":
            affected = {
                y["id"]
                for x in new["clips"]
                if x["track"] in lanes and x["at"] >= end(c)
                for y in group(new, x)
            }
            for x in new["clips"]:
                if x["id"] in affected:
                    unlocked(new, x["track"])
                    x["at"] -= c["length"]
                    if "speech" in x:
                        x["speech"]["edited"] = True
        result = None
    elif op in ("left", "right", "move"):
        delta = pos - c["at"]
        for x in peers:
            original = dict(x) if "masks" in x else None
            if op == "right":
                x["length"] = pos - x["at"]
                if original:
                    clip_masks.retain(x, original, 0)
            elif op == "left":
                keyframes.shift_start(x, delta)
                if x["track"] not in captions.LANES and not assets[x["asset"]].get("still"):
                    x["in"] += delta
                x["length"] -= delta
                x["at"] = pos
                if original:
                    clip_masks.retain(x, original, delta)
            else:
                x["at"] += delta
                if dest:
                    if dest[0] != c["track"][0]:
                        raise ValueError("映像と音声は同じ種類のレーン間で移動してください。")
                    x["track"] = x["track"][0] + dest[1:]
                    unlocked(new, x["track"])
    else:
        raise ValueError(op)
    check(new, assets)
    s.update(new)
    return result


def edit_range(s, assets, ident, lo, hi, action):
    """選択区間をリンク先と一緒に処理。失敗時に途中の分割を残さない。"""
    c = clip(s, ident)
    if not c["at"] <= lo < hi <= end(c) or action not in ("keep", "delete", "ripple"):
        raise ValueError("クリップ内でカットする範囲を選択してください。")
    new = deepcopy(s)
    if action == "keep":
        edit(new, assets, ident, "right", hi)
        edit(new, assets, ident, "left", lo)
        selected = ident
    else:
        middle, selected = ident, None
        if lo > c["at"]:
            middle = edit(new, assets, ident, "split", lo)
            selected = ident
        if hi < end(c):
            selected = edit(new, assets, middle, "split", hi)
        edit(new, assets, middle, action)
    s.update(new)
    return selected


def intervals(total, choices):
    cursor = 0
    for item in choices:
        if item["cut"]:
            if cursor < item["start"]:
                yield cursor, item["start"]
            cursor = item["stop"]
    if cursor < total:
        yield cursor, total


def assemble(p, analysis, keep_all=False):
    s = sequence(f"一次編集 {len(p['sequences']) + int(bool(active(p)['clips']))}", analysis["fps"])
    s["primary"] = deepcopy(analysis)
    at = 0
    for row in analysis["items"]:
        for left, right in intervals(row["total"], [] if keep_all else row["choices"]):
            add(s, p["assets"], row["key"], "V1", at, left, right - left, row["audio"], batch=True)
            at += right - left
    check(s, p["assets"])
    return s


def confirm(p, analysis):
    s = assemble(p, analysis)
    if active(p)["clips"] or active(p)["primary"]:
        p["sequences"].append(s)
        p["active"] = len(p["sequences"]) - 1
    else:
        p["sequences"][p["active"]] = s
    p["silence"] = analysis["settings"].copy()


def audible(s, c):
    tr = s["tracks"][c["track"]]
    solo = any(t["solo"] for k, t in s["tracks"].items() if k.startswith("A"))
    return not tr["off"] and (not solo or tr["solo"])


def gain(s, c):
    return (
        c["db"] + c["correction_db"] + s["tracks"][c["track"]]["db"] + s["master_db"] + s["correction_db"]
    )


class History:
    def __init__(self, p):
        self.p = p
        self.past, self.future = [], []

    def apply(self, fn):
        p = deepcopy(self.p)
        result = fn(p)
        if p != self.p:
            self.past = self.past[-79:] + [self.p]
            self.future.clear()
            self.p = p
        return result

    def undo(self, redo=False):
        source, target = (self.future, self.past) if redo else (self.past, self.future)
        if source:
            target.append(self.p)
            self.p = source.pop()
