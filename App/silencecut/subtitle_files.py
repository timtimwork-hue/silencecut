"""字幕の手直しと、動画とは独立したテキスト書き出し。"""

import re
from copy import deepcopy
from html import escape

import yaml

from . import captions
from . import model as m


def edit_text(clip, text, start=0):
    for style in ("caption", "portrait"):
        if style not in clip:
            continue
        v = clip[style]
        for key in ("size_ranges", "color_ranges"):
            spans = [
                dict(r, start=max(0, r["start"] - start), end=min(len(text), r["end"] - start))
                for r in v.pop(key, [])
                if start < r["end"] and r["start"] < start + len(text)
            ]
            if spans:
                v[key] = spans
        v["text"] = text
    if "speech" in clip:
        clip["speech"]["edited"] = True


def split(p, ident, char, frame):
    s = m.active(p)
    c = m.clip(s, ident)
    text = c["caption"]["text"]
    if not text[:char].strip() or not text[char:].strip():
        raise ValueError("本文の途中にカーソルを置いてください。")
    result = m.edit(s, p["assets"], ident, "split", frame)
    edit_text(m.clip(s, ident), text[:char])
    edit_text(m.clip(s, result), text[char:], char)
    m.check(s, p["assets"])
    return result


def following(s, c):
    later = [x for x in s["clips"] if x["track"] == c["track"] and x["at"] >= m.end(c)]
    if not later:
        raise ValueError("同じレーンに次の字幕がありません。")
    return min(later, key=lambda x: x["at"])


def merge(p, ident):
    s = m.active(p)
    c = m.clip(s, ident)
    m.unlocked(s, c["track"])
    other = following(s, c)
    if "portrait" in other and "portrait" not in c:
        c["portrait"] = deepcopy(c["caption"])
    for k in ("caption", "portrait"):
        if k not in c:
            continue
        first, second = c[k], other.get(k, other["caption"])
        delta = len(first["text"]) + 1
        first["text"] += "\n" + second["text"]
        for r in second.get("size_ranges", []):
            first.setdefault("size_ranges", []).append(
                dict(r, start=r["start"] + delta, end=r["end"] + delta)
            )
        for lo, hi, color in captions.color_runs(second):
            if color.lower() != first["color"].lower():
                first.setdefault("color_ranges", []).append(dict(start=lo + delta, end=hi + delta, color=color))
                p["version"] = max(6, p["version"])
    if "speech" in c or "speech" in other:
        meta = deepcopy(c.get("speech") or other["speech"])
        meta["refs"] = list(
            dict.fromkeys(x for item in [c, other] for x in item.get("speech", {}).get("refs", []))
        )
        meta["edited"] = True
        c["speech"] = meta
    c["length"] = m.end(other) - c["at"]
    s["clips"].remove(other)
    m.check(s, p["assets"])
    return ident


def terms(raw):
    data = yaml.safe_load(raw) or {}
    if not isinstance(data, dict) or set(data) - {"terms"} or not isinstance(data.get("terms", []), list):
        raise ValueError("dictionary.yml の terms に用語のリストを指定してください。")
    items = data.get("terms", [])
    for item in items:
        if (
            not isinstance(item, dict)
            or set(item) - {"word", "reading", "from"}
            or not isinstance(item.get("word"), str)
            or not item["word"].strip()
            or any(not isinstance(v, str) or len(v) > 120 or "\n" in v for v in item.values())
        ):
            raise ValueError("用語には word と任意の reading、from を文字列で指定してください。")
    return items


def hints(items):
    return "、".join(x["word"] + (f"（{x['reading']}）" if x.get("reading") else "") for x in items)[:240]


def corrections(s, items):
    mapping = {}
    for item in items:
        for pattern in [item.get("from"), item.get("reading")]:
            if pattern and pattern != item["word"]:
                if pattern in mapping and mapping[pattern] != item["word"]:
                    raise ValueError(f"「{pattern}」の置換先が複数あります。辞書を確認してください。")
                mapping[pattern] = item["word"]
    if not mapping:
        return {}
    rx = re.compile("|".join(map(re.escape, sorted(mapping, key=len, reverse=True))))
    changes = {}
    for c in s["clips"]:
        if c["track"] in captions.LANES and not s["tracks"][c["track"]]["lock"]:
            old = c["caption"]["text"]
            new = rx.sub(lambda match: mapping[match.group()], old)
            if new != old:
                changes[c["id"]] = (old, new)
    return changes


def apply_corrections(p, changes):
    s = m.active(p)
    for ident, (old, new) in changes.items():
        c = m.clip(s, ident)
        m.unlocked(s, c["track"])
        if c["caption"]["text"] != old:
            raise ValueError("字幕が変更されています。")
        for style in ("caption", "portrait"):
            if style in c:
                c[style].pop("size_ranges", None)
                if "color_ranges" in c[style]:
                    c[style]["color_ranges"] = captions.remap_colors(c[style], new)
        edit_text(c, new)
    m.check(s, p["assets"])


def stamp(s, n, fmt):
    if fmt == "ass":
        t = round(n * 100 / m.rate(s))
        return f"{t // 360000}:{t // 6000 % 60:02}:{t // 100 % 60:02}.{t % 100:02}"
    return m.timecode(n, s).replace(".", "," if fmt == "srt" else ".")


def ass_text(v):
    body = []
    previous = "#ffffff"
    for lo, hi, color in captions.color_runs(v):
        if color.lower() != previous.lower():
            body.append(r"{\1c&H" + (color[5:7] + color[3:5] + color[1:3]).upper() + "&}")
            previous = color
        chunk = v["text"][lo:hi].replace("\r", "")
        body.append(chunk.replace("\\", "＼").replace("{", "｛").replace("}", "｝").replace("\n", r"\N"))
    return "".join(body)


def export_text(s, lane, fmt):
    if fmt not in ("srt", "vtt", "ass", "txt"):
        raise ValueError("字幕ファイルの形式が不正です。")
    items = sorted(
        (c for c in s["clips"] if c["track"] == lane or (lane is None and "speech" in c)),
        key=lambda c: (c["at"], c["track"]),
    )
    if not items:
        raise ValueError("書き出す字幕がありません。")
    output = []
    if fmt == "vtt":
        output.extend(["WEBVTT", ""])
    elif fmt == "ass":
        output.extend(
            [
                "[Script Info]",
                "ScriptType: v4.00+",
                "PlayResX: 1920",
                "PlayResY: 1080",
                "",
                "[V4+ Styles]",
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
                "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
                "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
                "Style: Default,Yu Gothic UI,60,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,"
                "-1,0,0,0,100,100,0,0,1,3,0,2,40,40,75,1",
                "",
                "[Events]",
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
            ]
        )
    for i, c in enumerate(items, 1):
        a, b = stamp(s, c["at"], fmt), stamp(s, m.end(c), fmt)
        text = c["caption"]["text"].replace("\r", "")
        if fmt == "txt":
            output.append(text)
        elif fmt == "ass":
            body = ass_text(c["caption"])
            output.append(f"Dialogue: 0,{a},{b},Default,,0,0,0,,{body}")
        else:
            body = "\n".join(line for line in text.splitlines() if line.strip())
            if fmt == "srt":
                output.append(str(i))
            output.extend([f"{a} --> {b}", escape(body, quote=False), ""])
    return "\n".join(output) + "\n"
