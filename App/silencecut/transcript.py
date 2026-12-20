"""認識原文 → 編集上の語 → 表示字幕。音声を変更するのは plan_cut の確定時のみ。"""

import unicodedata
from bisect import bisect_left, bisect_right
from copy import deepcopy
from dataclasses import dataclass, replace
from fractions import Fraction

from . import captions
from . import model as m

CLOSE = "、。，．？！?!・：；）」』】〉》ーぁぃぅぇぉゃゅょっァィゥェォャュョッ"
OPEN = "（「『【〈《"
MANUAL = "対応を確定できません。タイムラインで手動調整してください。"


@dataclass(frozen=True)
class Word:
    clip: str
    doc: str
    segment: str
    key: str
    text: str
    start: Fraction
    stop: Fraction
    reasons: tuple
    safe: bool

    @property
    def ref(self):
        return f"{self.clip}/{self.doc}/{self.key}"


def units(seg):
    """不一致を捏造しない。区間時刻だけの本文は閲覧専用にする。"""
    words = seg["words"]
    if words and "".join(w["text"] for w in words) == seg["text"]:
        return words
    return [dict(id=seg["id"] + ".raw", text=seg["text"], start=None, end=None)]


def words(p):
    s = m.active(p)
    src = s.get("speech", {})
    docs = {}
    for key in src.get("documents", []):
        doc = p["transcripts"][key]
        asset = p["assets"].get(doc["asset_id"])
        if asset is None:
            continue
        if "sha256" in doc:
            stream = asset["audio"][doc["ordinal"]]
            if (doc["sha256"], doc["stream"], doc["delay"]) != (
                asset["sha256"],
                stream["index"],
                stream["delay"],
            ):
                raise ValueError("原本と認識時の音声情報が異なります。字幕を再生成してください。")
        docs[doc["asset_id"], doc["ordinal"]] = key, doc
    result, previous = [], None
    rate = m.rate(s)
    indices = {}
    for c in sorted(s["clips"], key=lambda c: c["at"]):
        if c["track"] != src.get("track") or (c["asset"], c["audio"]) not in docs:
            continue
        key, doc = docs[c["asset"], c["audio"]]
        left = c["in_sample"]
        right = left + c["sample_count"]
        if key not in indices:
            segments = doc["segments"]
            ends = [seg["end"] for seg in segments]
            indices[key] = ends if all(x is not None for x in ends) and ends == sorted(ends) else []
        offset = bisect_right(indices[key], left)
        for i in range(offset, len(doc["segments"])):
            seg = doc["segments"][i]
            if seg["start"] is not None and seg["start"] >= right:
                break
            if seg["end"] is not None and seg["end"] <= left:
                continue
            parts = units(seg)
            for j, w in enumerate(parts):
                a, b = w.get("start"), w.get("end")
                missing = a is None or b is None or b <= a
                reasons = []
                if missing:
                    reasons.append("語の時刻なし")
                    # 区間内の順序は維持。欠測語を単独でカットしない。
                    a = next(
                        (x["end"] for x in reversed(parts[:j]) if x.get("end") is not None), seg["start"]
                    )
                    b = next(
                        (x["start"] for x in parts[j + 1 :] if x.get("start") is not None), seg["end"]
                    )
                    if a is None or b is None or b <= a:
                        a, b = seg["start"], seg["end"]
                unknown = a is None or b is None or b <= a
                if unknown:
                    a, b = left, left
                    reasons.append("区間時刻なし")
                elif b <= left or a >= right:
                    continue
                split = a < left or b > right
                if split:
                    reasons.append("カット境界で分断")
                confidence = w.get("confidence")
                if confidence is not None and confidence < 0.6:
                    reasons.append("認識信頼度 60% 未満")
                if b - a > m.SR and len(w["text"]) <= 2:
                    reasons.append("短い語の時刻幅が1秒超")

                def frame(sample, left=left, right=right, c=c):
                    if sample >= right:
                        return Fraction(m.end(c))
                    return c["at"] + Fraction(max(0, sample - left), m.SR) * rate

                row = Word(
                    c["id"],
                    key,
                    seg["id"],
                    w["id"],
                    w["text"],
                    frame(a),
                    frame(b),
                    tuple(reasons),
                    not missing and not split,
                )
                # 前から順に同じ原本を切り出した場合のみ、分断語の後半を重複させない。
                # 巻き戻して再利用したクリップは独立。
                if (
                    result
                    and previous
                    and previous["id"] != c["id"]
                    and result[-1].doc == key
                    and result[-1].key == row.key
                    and previous["in"] < c["in"]
                    and previous["in"] + previous["length"] <= c["in"]
                    and (split or missing)
                ):
                    result[-1] = replace(
                        result[-1],
                        safe=False,
                        reasons=tuple(dict.fromkeys((*result[-1].reasons, "カット境界で分断"))),
                    )
                    continue
                result.append(row)
        previous = c
    return result


def original(rows):
    text, ranges, offset, prev = [], [], 0, None
    for w in rows:
        group = (w.clip, w.segment)
        if prev and prev != group:
            text.append("\n")
            offset += 1
        size = captions.utf16_offsets(w.text)[-1]
        ranges.append((offset, offset + size))
        text.append(w.text)
        offset += size
        prev = group
    return "".join(text), ranges


def selected(ranges, start, stop):
    if start >= stop:
        return []
    return [i for i, (a, b) in enumerate(ranges) if a < stop and start < b]


def width(text):
    return sum(2 if unicodedata.east_asian_width(x) in "WFA" else 1 for x in text)


def wrap(text, limit):
    lines, line = [], ""
    for char in text:
        if width(line + char) > limit and char not in CLOSE and line:
            pos = max(
                (n + 1 for n, c in enumerate(line) if c in "、。！？" and n >= len(line) // 2),
                default=len(line),
            )
            while pos > 1 and (line[pos - 1] in OPEN or line[pos : pos + 1] and line[pos] in CLOSE):
                pos -= 1
            lines.append(line[:pos])
            line = line[pos:]
        line += char
    return "\n".join([*lines, line])


def groups(rows, fps):
    batch, size = [], 0
    for w in rows:
        if batch:
            prev = batch[-1]
            hard = prev.clip != w.clip or prev.segment != w.segment
            gap = w.start - prev.stop
            pause = gap >= fps or (gap >= fps / 2 and prev.stop - batch[0].start >= fps)
            full = size + width(w.text) > 56 or w.stop - batch[0].start > fps * 6
            punct = prev.text.endswith(("。", "？", "！")) or (prev.text.endswith("、") and size >= 20)
            if hard or (
                w.start >= prev.stop
                and (
                    pause or ((full or punct) and w.text[:1] not in CLOSE and prev.text[-1:] not in OPEN)
                )
            ):
                yield batch
                batch, size = [], 0
        batch.append(w)
        size += width(w.text)
    if batch:
        yield batch


def lane(s, name):
    for k in captions.LANES[: int(name[1])]:
        s["tracks"].setdefault(k, dict(lock=False, off=False, solo=False, db=0.0))


def generate(p, track, docs, target=None, *, font=None):
    # 失敗・無音でも原文とレーンを含めてロールバックする。
    s = m.active(p)
    staged = dict(p, sequences=list(p["sequences"]), transcripts=dict(p.get("transcripts", {})))
    staged["sequences"][p["active"]] = deepcopy(s)
    counts = _place(staged, track, docs, target, font)
    s.update(m.active(staged))
    p.update(version=staged["version"], transcripts=staged["transcripts"])
    return counts


def _place(p, track, docs, target, font):
    """履歴の作業コピーに一括反映。手動字幕・修正済み・ロック中を保護。"""
    if not docs:
        raise ValueError("認識結果がありません。")
    s = m.active(p)
    if target and target not in captions.LANES:
        raise ValueError("字幕トラックを指定してください。")
    if target and target in s["tracks"]:
        m.unlocked(s, target)
    p.setdefault("transcripts", {}).update(docs)
    s["speech"] = dict(track=track, documents=list(docs))
    rows = words(p)
    if not any(w.stop > w.start and w.text.strip() for w in rows):
        raise ValueError("配置できる発話がありません。音声と選択トラックを確認してください。")
    lane(s, "T2")
    p["version"] = max(4, p["version"])
    lanes = (target,) if target else captions.LANES
    protected_spans = []
    kept, protected, intervals = [], set(), {k: [] for k in captions.LANES}
    protected.update(s.get("hidden_words", []))
    for c in s["clips"]:
        k = c["track"]
        if k in captions.LANES:
            meta = c.get("speech", {})
            if meta.get("track") == track:
                if not meta.get("edited") and not s["tracks"][k]["lock"] and k in lanes:
                    continue
                protected.update(meta["refs"])
                protected_spans.append((c["at"], m.end(c)))
            intervals[k].append((c["at"], m.end(c)))
        kept.append(c)
    for items in intervals.values():
        items.sort()
    placed, skip = [], 0
    for group in groups(rows, m.rate(s)):
        text = "".join(w.text for w in group).strip()
        if not text:
            continue
        at = round(min(w.start for w in group))
        stop = round(max(w.stop for w in group))
        if (
            stop <= at
            or any(a < stop and at < b for a, b in protected_spans)
            or any(w.ref in protected or "区間時刻なし" in w.reasons for w in group)
        ):
            skip += 1
            continue
        for k in lanes:
            if s["tracks"].get(k, {}).get("lock"):
                continue
            spans = intervals[k]
            pos = bisect_left(spans, (at,))
            if pos and spans[pos - 1][1] > at or pos < len(spans) and spans[pos][0] < stop:
                continue
            lane(s, k)
            spans.insert(pos, (at, stop))
            body = wrap(text, 40)
            # 横・縦とも本文は共通。縦では Qt の組版がさらに幅を調整する。
            y = {"T1": 87, "T2": 13, "T3": 68}[k]
            cap = dict(captions.defaults(), text=body, y=y)
            if font:
                cap["font"] = dict(font)
            vertical = dict(cap, y={"T1": 78, "T2": 14, "T3": 57}[k], size=48)
            meta = dict(track=track, refs=[w.ref for w in group], edited=False)
            placed.append(
                dict(
                    id=m.uid(),
                    track=k,
                    link=None,
                    at=at,
                    length=stop - at,
                    caption=cap,
                    portrait=vertical,
                    speech=meta,
                    **{"in": 0},
                )
            )
            break
        else:
            skip += 1
    if not placed:
        raise ValueError(
            f"配置なし（{skip} 区間を保護または保留）。既存字幕・ロック・語の時刻を確認してください。"
        )
    s["clips"] = kept + placed
    m.check(s, p["assets"])
    return len(placed), skip


@dataclass
class Cut:
    before: dict
    after: dict
    start: int
    stop: int
    text: str
    tracks: list

    def commit(self, p):
        if p != self.before:
            raise ValueError("編集が変わったため、原文から選択し直してください。")
        p["sequences"][p["active"]] = deepcopy(self.after)


def plan_cut(p, chosen):
    """提案だけを作成し、確定までは既存シーケンスを一切変更しない。"""
    s = m.active(p)
    if not chosen or len({w.clip for w in chosen}) != 1 or not all(w.safe for w in chosen):
        raise ValueError("クリップ境界または語の時刻を確認してください。" + MANUAL)
    rows = words(p)
    if chosen[0] not in rows:
        raise ValueError(MANUAL)
    i = rows.index(chosen[0])
    if rows[i : i + len(chosen)] != chosen or any(a.stop > b.start for a, b in zip(chosen, chosen[1:])):
        raise ValueError(MANUAL)
    c = m.clip(s, chosen[0].clip)
    lo, hi = round(chosen[0].start), round(chosen[-1].stop)
    if not c["at"] <= lo < hi <= m.end(c):
        raise ValueError(MANUAL)
    selected_refs = {w.ref for w in chosen}
    for item in s["clips"]:
        meta = item.get("speech")
        if meta and meta["edited"] and selected_refs.intersection(meta["refs"]):
            raise ValueError("手直しした字幕に対応する語です。" + MANUAL)
    if any(
        w.clip == c["id"]
        and w.ref not in selected_refs
        and w.start < chosen[-1].stop
        and chosen[0].start < w.stop
        for w in rows
    ):
        raise ValueError(MANUAL)
    new = deepcopy(s)
    old = {x["id"]: x for x in s["clips"]}
    right = m.edit_range(new, p["assets"], c["id"], lo, hi, "ripple")
    tracks = {x["track"] for x in m.group(s, c)}
    tail = None
    if hi < m.end(c):
        tail = m.clip(new, right)
    lookup = {w.ref: w for w in rows}
    result = []
    for x in new["clips"]:
        k = x["track"]
        if k not in captions.LANES:
            if old.get(x["id"]) != x:
                tracks.add(k)
            result.append(x)
            continue
        if m.end(x) <= lo:
            result.append(x)
            continue
        m.unlocked(s, k)
        meta = x.get("speech")
        hit = x["at"] < hi
        if hit and x.get("masks"):
            raise ValueError("マスクを設定した字幕と重なっています。" + MANUAL)
        if (
            meta
            and (hit or selected_refs.intersection(meta["refs"]))
            and (
                meta.get("edited")
                or not set(meta["refs"]).issubset(lookup)
                or not hit
                or not selected_refs.intersection(meta["refs"])
            )
        ):
            raise ValueError("手直しした字幕と重なっています。" + MANUAL)
        if hit and not meta and lo <= x["at"] and m.end(x) <= hi:
            raise ValueError("手動字幕全体が消える範囲です。" + MANUAL)
        tracks.add(k)

        def shift(n):
            return n if n <= lo else max(lo, n - (hi - lo))

        start, stop = shift(x["at"]), shift(m.end(x))
        if meta:
            refs = [r for r in meta["refs"] if r not in selected_refs]
            if hit:
                if not refs:
                    continue
                if any(not lookup[r].safe for r in refs):
                    raise ValueError(MANUAL)
                text = wrap("".join(lookup[r].text for r in refs).strip(), 40)
                if not text:
                    continue
                start = shift(round(lookup[refs[0]].start))
                stop = shift(round(lookup[refs[-1]].stop))
                for key in ("caption", "portrait"):
                    if key in x:
                        x[key]["text"] = text
            if tail:
                refs = [
                    tail["id"] + r[len(c["id"]) :]
                    if r in lookup and lookup[r].clip == c["id"] and round(lookup[r].start) >= hi
                    else r
                    for r in refs
                ]
            meta["refs"] = refs
        if stop <= start:
            raise ValueError(MANUAL)
        x.update(at=start, length=stop - start)
        result.append(x)
    new["clips"] = result
    m.check(new, p["assets"])
    return Cut(deepcopy(p), new, lo, hi, "".join(w.text for w in chosen), sorted(tracks))
