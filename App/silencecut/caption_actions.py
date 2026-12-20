"""明示的に実行した辞書の効果。原文・手動の書式は変更せず、作品には範囲と効果だけを保存。"""

import re
from collections import Counter
from difflib import SequenceMatcher


FIELDS = {"color", "size_delta", "mask", "replacement"}


def options(item):
    result = {}
    if "color" in item:
        color = item["color"]
        if not isinstance(color, str) or not re.fullmatch("#[0-9a-fA-F]{6}", color):
            raise ValueError("文字色は #ff8a00 のような6桁の色で指定してください。")
        result["color"] = color.lower()
    delta = item.get("size_delta", 0)
    if type(delta) is not int or not -208 <= delta <= 208:
        raise ValueError("文字サイズの増減は −208〜＋208 の整数で指定してください。")
    if delta:
        result["size_delta"] = delta
    if type(item.get("mask", False)) is not bool:
        raise ValueError("単語のマスクはオンまたはオフで指定してください。")
    if "replacement" in item:
        text = item["replacement"]
        if (not isinstance(text, str) or not text.strip() or len(text) > 120
                or any(ch in text for ch in "\r\n\0")):
            raise ValueError("伏字を1〜120文字、改行なしで指定してください。")
        result["replacement"] = text
    if item.get("mask") or "replacement" in item:
        result["mask"] = True
    return result


def validate(c):
    actions = c.get("actions", [])
    if not isinstance(actions, list):
        raise ValueError("字幕アクションの一覧が不正です。")
    last = 0
    for r in actions:
        if (not isinstance(r, dict) or set(r) - FIELDS != {"start", "end"}
                or type(r["start"]) is not int or type(r["end"]) is not int
                or not last <= r["start"] < r["end"] <= len(c["caption"]["text"])
                or not options(r)):
            raise ValueError("字幕アクションの範囲または内容が不正です。")
        last = r["end"]


def rules(entries):
    settings = {}
    for item in entries:
        value = options(item)
        if not value:
            continue
        word = item["word"]
        if value.get("replacement") == word:
            raise ValueError("伏字は原文と異なる表記にしてください。")
        if word in settings and settings[word] != value:
            raise ValueError(f"「{word}」に異なるアクションが複数あります。1行にまとめてください。")
        settings[word] = value
    return settings


def describe(value):
    labels = []
    if value.get("color"):
        labels.append("オレンジ" if value["color"] == "#ff8a00" else value["color"])
    if value.get("size_delta"):
        labels.append(f"{value['size_delta']:+d} px")
    if value.get("mask"):
        labels.append("→ " + value.get("replacement", "■ × 文字数"))
    return "　".join(labels)


def matcher(settings):
    """固定文字列で長い表記を優先。改行をまたぐ認識語や他の語と重なる禁止語も隠す。"""
    # 字幕の1文字ごとに辞書全件を探さず、一致する接頭辞だけをたどる。
    cover, style = {}, {}
    for word, effect in settings.items():
        node = cover if effect.get("mask") else style
        for ch in word:
            node = node.setdefault(ch, {})
        node[None] = word

    def matches(index, line):
        for start, ch in enumerate(line):
            node = index.get(ch)
            if not node:
                continue
            word = node.get(None)
            pos = start + 1
            while pos < len(line) and (node := node.get(line[pos])):
                word = node.get(None, word)
                pos += 1
            if word:
                yield start, word

    def match(text, counts):
        indices = [i for i, ch in enumerate(text) if ch not in "\r\n"]
        line = "".join(text[i] for i in indices)
        marks = [None] * len(text)
        for index in (cover, style):
            if not index:
                continue
            for start, word in matches(index, line):
                effect = settings[word]
                lo, hi = indices[start], indices[start+len(word)-1]+1
                if not effect.get("mask") and any(marks[lo:hi]):
                    continue
                if marks[lo]:
                    if marks[hi-1]:
                        continue
                    # 重なる禁止語の末尾にも原文を残さない。
                    while marks[lo]:
                        lo += 1
                    effect = {"mask": True}
                counts[word] += 1
                marks[lo:hi] = [dict(effect)] * (hi-lo)
        return compress(marks)

    return match


def compress(marks):
    result = []
    for i, value in enumerate(marks):
        if value:
            if i and (value is marks[i-1] or ("replacement" not in value and value == marks[i-1])):
                result[-1]["end"] = i+1
            else:
                result.append(dict(value, start=i, end=i+1))
    return result


def replace(c, actions):
    if actions:
        c["actions"] = actions
    else:
        c.pop("actions", None)


def remap(c, source, text, start=None):
    """手動修正時は元の文字に追従。文字位置による分割では同じ文字列の重複にも対応。"""
    if not source.get("actions"):
        return
    old = source["caption"]["text"]
    original = [None] * len(old)
    for r in source["actions"]:
        original[r["start"]:r["end"]] = [options(r)] * (r["end"]-r["start"])
    if start is not None:
        result = original[start:start+len(text)]
    elif text == old:
        result = original
    else:
        result = [None] * len(text)
        for op, a, b, x, y in SequenceMatcher(None, old, text, autojunk=False).get_opcodes():
            if op == "equal":
                result[x:y] = original[a:b]
            elif op == "replace" and any(v and v.get("mask") for v in original[a:b]):
                result[x:y] = [{"mask": True}] * (y-x)
            elif op == "insert" and 0 < a < len(old) and original[a] == original[a-1]:
                result[x:y] = [original[a]] * (y-x)
    replace(c, compress(result))


def effective(v, actions):
    if not actions:
        return v
    rendered = dict(v)
    chars = []
    origins = []
    pos = 0
    for r in actions:
        if not r.get("mask") and "replacement" not in r:
            continue
        a, b = r["start"], r["end"]
        chars.append(v["text"][pos:a])
        origins.extend(range(pos, a))
        if "replacement" in r:
            chars.append(r["replacement"])
            origins.extend([a] * len(r["replacement"]))
        else:
            chars.append("".join(c if c in "\r\n" else "■" for c in v["text"][a:b]))
            origins.extend(range(a, b))
        pos = b
    chars.append(v["text"][pos:])
    origins.extend(range(pos, len(v["text"])))
    rendered["text"] = "".join(chars)
    if len(origins) > 4000:
        raise ValueError("伏字を反映すると字幕が4000文字を超えます。伏字を短くしてください。")
    for field, option in (("size", "size_delta"), ("color", "color")):
        if not v.get(field + "_ranges") and not any(option in r for r in actions):
            continue
        values = [None] * len(v["text"])
        for r in v.get(field + "_ranges", []):
            values[r["start"]:r["end"]] = [{field: r[field]}] * (r["end"]-r["start"])
        for r in actions:
            if option not in r:
                continue
            for i in range(r["start"], r["end"]):
                value = r[option]
                if field == "size":
                    value = min(220, max(12, round((values[i] or v)[field]) + value))
                values[i] = {field: value}
        rendered[field + "_ranges"] = compress([values[i] for i in origins])
    return rendered


def plan(s, entries):
    settings = rules(entries)
    match = matcher(settings)
    changes, counts, locked = {}, Counter(), 0
    for c in s["clips"]:
        if not c["track"].startswith("T"):
            continue
        if s["tracks"][c["track"]]["lock"]:
            locked += 1
            continue
        text = c["caption"]["text"]
        actions = match(text, counts)
        if actions != c.get("actions", []):
            effective(c["caption"], actions)
            changes[c["id"]] = (text, actions)
    return changes, counts, locked


def apply(p, changes):
    from . import model as m

    s = m.active(p)
    targets = {c["id"]: c for c in s["clips"]}
    for ident, (text, actions) in changes.items():
        c = targets.get(ident)
        if c is None or c.get("caption", {}).get("text") != text:
            raise ValueError("字幕が変更されました。「字幕再編」を開き直してください。")
        m.unlocked(s, c["track"])
        validate(dict(c, actions=actions))
    for ident, (_, actions) in changes.items():
        c = targets[ident]
        replace(c, actions)
        if "speech" in c:
            c["speech"]["edited"] = True
    if changes:
        p["version"] = max(7, p["version"])
