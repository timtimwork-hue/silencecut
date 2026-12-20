"""字幕のレイアウト。プレビューと書き出しは同じ Qt の描画結果を使用する。"""

import math
import re
from bisect import bisect_right
from difflib import SequenceMatcher

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QFontMetricsF,
    QGuiApplication,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QTextCharFormat,
    QTextFormat,
    QTextLayout,
    QTextOption,
)

from . import caption_actions, clip_masks, fonts, masks

OUTLINE_COLOR = "#0a0b0e"
OPTIONAL = {"size_ranges", "color_ranges", "outline_color"}


def defaults():
    return dict(
        text="",
        font=fonts.system_font("Yu Gothic UI", "Bold"),
        size=60,
        color="#ffffff",
        outline=4,
        box=True,
        x=50.0,
        y=87.0,
        align="center",
    )


def validate(v):
    if not isinstance(v, dict) or set(v) - OPTIONAL != set(defaults()):
        raise ValueError("字幕の設定が不正です。")
    if not isinstance(v["text"], str) or not v["text"].strip() or len(v["text"]) > 4000:
        raise ValueError("字幕は1～4000文字で入力してください。")
    for color in (v["color"], v.get("outline_color", OUTLINE_COLOR)):
        if not isinstance(color, str) or not re.fullmatch("#[0-9a-fA-F]{6}", color):
            raise ValueError("字幕の色が不正です。")
    for key in ("size", "color"):
        ranges = v.get(key + "_ranges", [])
        if not isinstance(ranges, list):
            raise ValueError("字幕の選択書式が不正です。")
        last = 0
        for r in ranges:
            if (
                not isinstance(r, dict) or set(r) != {"start", "end", key}
                or type(r["start"]) is not int or type(r["end"]) is not int
                or not last <= r["start"] < r["end"] <= len(v["text"])
            ):
                raise ValueError("字幕の選択範囲が不正です。")
            if key == "size" and (type(r[key]) is not int or not 12 <= r[key] <= 220):
                raise ValueError("字幕の文字サイズが不正です。")
            if key == "color" and (not isinstance(r[key], str) or not re.fullmatch("#[0-9a-fA-F]{6}", r[key])):
                raise ValueError("字幕の文字色が不正です。")
            last = r["end"]
    if v["align"] not in ("left", "center", "right") or not isinstance(v["box"], bool):
        raise ValueError("字幕の配置が不正です。")
    for k, low, high in (("size", 12, 220), ("outline", 0, 20), ("x", 0, 100), ("y", 0, 100)):
        if type(v[k]) not in (float, int) or not low <= v[k] <= high:
            raise ValueError("字幕の大きさ・位置が範囲外です。")
    fonts.validate(v["font"])


LANES = ("T1", "T2", "T3")


def visible(s, spec=None):
    if spec and not spec.get("burn", True):
        return []
    portrait = spec and spec["height"] > spec["width"]
    items = []
    for c in s["clips"]:
        lane = c["track"]
        if lane in LANES and not s["tracks"][lane]["off"]:
            if portrait and "portrait" in c:
                c = dict(c, caption=c["portrait"])
            items.append(c)
    return sorted(items, key=lambda c: (c["at"], c["track"]))


def display(clip):
    return caption_actions.effective(clip["caption"], clip.get("actions"))


def next_style(v):
    """連続入力では直前の字幕の基本書式だけを引き継ぐ。"""
    result = dict(v, text="")
    result.pop("size_ranges", None)
    result.pop("color_ranges", None)
    return result


def utf16_offsets(text):
    """保存時の文字位置を Qt が使う UTF-16 コード単位の位置へ写す。"""
    positions = [0]
    for char in text:
        positions.append(positions[-1] + 1 + (ord(char) > 0xFFFF))
    return positions


def color_runs(v):
    """基本色も含めた連続区間。位置は Python の文字単位。"""
    offset = 0
    for r in v.get("color_ranges", ()):
        if offset < r["start"]:
            yield offset, r["start"], v["color"]
        yield r["start"], r["end"], r["color"]
        offset = r["end"]
    if offset < len(v["text"]):
        yield offset, len(v["text"]), v["color"]


def remap_colors(v, text):
    """別向きの字幕や辞書修正で、変更箇所に続く文字の色がずれないようにする。"""
    if not v.get("color_ranges"):
        return []
    old = [color for lo, hi, color in color_runs(v) for _ in range(hi - lo)]
    result = []
    for action, i, j, a, b in SequenceMatcher(None, v["text"], text, autojunk=False).get_opcodes():
        if action == "equal":
            colors = old[i:j]
        elif action == "replace" and len(set(old[i:j])) == 1:
            colors = [old[i]] * (b - a)
        else:
            continue
        for n, color in enumerate(colors, a):
            if color == v["color"]:
                continue
            if result and result[-1]["end"] == n and result[-1]["color"] == color:
                result[-1]["end"] = n + 1
            else:
                result.append(dict(start=n, end=n + 1, color=color))
    return result


def styled_path(v, font, width):
    """行内のベースライン、折り返し、代替書体を Qt の組版結果から得る。"""
    opts = QTextOption()
    opts.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    factor = {"left": 0, "center": 0.5, "right": 1}[v["align"]]
    lines = []
    start = 0
    y = 0.0
    ranges = v.get("size_ranges", [])
    colors = [color for lo, hi, color in color_runs(v) for _ in range(hi - lo)]
    flags = QTextLayout.GlyphRunRetrievalFlag
    index = 0
    for paragraph in v["text"].split("\n"):
        end = start + len(paragraph)
        offsets = utf16_offsets(paragraph)
        layout = QTextLayout(paragraph, font)
        layout.setTextOption(opts)
        formats = []
        while index < len(ranges) and ranges[index]["end"] <= start:
            index += 1
        for j in range(index, len(ranges)):
            r = ranges[j]
            if r["start"] >= end:
                break
            item = QTextLayout.FormatRange()
            item.start = offsets[max(0, r["start"] - start)]
            item.length = offsets[min(len(paragraph), r["end"] - start)] - item.start
            fmt = QTextCharFormat()
            fmt.setProperty(QTextFormat.Property.FontPixelSize, r["size"])
            item.format = fmt
            formats.append(item)
        layout.setFormats(formats)
        layout.beginLayout()
        rows_here = []
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            line.setPosition(QPointF(0, y))
            y += line.height() + max(0.0, line.leading())
            rows_here.append(line)
        layout.endLayout()
        for line in rows_here:
            outlines = {}
            for run in layout.glyphRuns(line.textStart(), line.textLength(),
                                        flags.DefaultRetrievalFlags | flags.RetrieveStringIndexes):
                raw = run.rawFont()
                for glyph, position, pos in zip(run.glyphIndexes(), run.positions(), run.stringIndexes()):
                    color = colors[start + bisect_right(offsets, pos) - 1]
                    if color not in outlines:
                        outlines[color] = QPainterPath()
                    outline = outlines[color]
                    outline.addPath(raw.pathForGlyph(glyph).translated(position))
            lines.append((line.naturalTextWidth(), outlines))
        start = end + 1
    maximum = max((w for w, _ in lines), default=0)
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.WindingFill)
    fills = {}
    for wide, outlines in lines:
        for color, outline in outlines.items():
            if color not in fills:
                fills[color] = QPainterPath()
                fills[color].setFillRule(Qt.FillRule.WindingFill)
            fills[color].addPath(outline.translated((maximum - wide) * factor, 0))
    for fill in fills.values():
        path.addPath(fill)
    return path, fills


def rows(text, font, max_width):
    """Qt の禁則・改行処理を使う。手入力の改行と空行を保持する。"""
    opt = QTextOption()
    opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    for paragraph in text.split("\n"):
        if not paragraph:
            yield ""
            continue
        layout = QTextLayout(paragraph, font)
        layout.setTextOption(opt)
        layout.beginLayout()
        utf16 = paragraph.encode("utf-16-le")
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(max_width)
            start = line.textStart() * 2
            yield utf16[start : start + line.textLength() * 2].decode("utf-16-le").rstrip()
        layout.endLayout()


def paint(v, w, h):
    """短辺1080px相当で組版し、出力解像度に合わせた透過画像と描画位置を返す。"""
    if not isinstance(QGuiApplication.instance(), QGuiApplication):
        raise RuntimeError("字幕を描画するにはアプリの起動が必要です。")
    validate(v)
    face = v["font"]
    font = QFontDatabase.font(face["family"], face["style"], 12)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    font.setPixelSize(round(v["size"]))
    scale = min(w, h) / 1080
    pad = max(v["outline"] + 3, v["size"] * (0.36 if v["box"] else 0.12))
    width = w * 0.92 / scale - 2 * pad
    if v.get("size_ranges") or v.get("color_ranges"):
        path, fills = styled_path(v, font, width)
    else:
        # 従来のプロジェクトは既存の行送りと字間を維持する。
        metrics = QFontMetricsF(font)
        lines = list(rows(v["text"], font, width))
        widths = [metrics.horizontalAdvance(t) for t in lines]
        maximum = max(widths)
        path = QPainterPath()
        path.setFillRule(Qt.FillRule.WindingFill)
        factor = {"left": 0, "center": 0.5, "right": 1}[v["align"]]
        for i, (text, wide) in enumerate(zip(lines, widths)):
            path.addText(QPointF((maximum - wide) * factor, i * metrics.lineSpacing()), font, text)
        fills = {v["color"]: path}
    bounds = path.boundingRect()
    if bounds.isEmpty():
        raise ValueError("表示できる文字を入力してください。")
    # 太いエッジでも透明画像の上下端で切れないようにする。
    vertical = max(pad * 0.65, v["outline"] + 2)
    area = bounds.adjusted(-pad, -vertical, pad, vertical)
    scale = min(scale, w * 0.95 / area.width(), h * 0.93 / area.height())
    tw, th = min(w, math.ceil(area.width() * scale)), min(h, math.ceil(area.height() * scale))
    image = QImage(tw, th, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(scale, scale)
        painter.translate(-area.left(), -area.top())
        if v["box"]:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(9, 12, 19, 178))
            painter.drawRoundedRect(area, v["size"] * 0.16, v["size"] * 0.16)
        if v["outline"]:
            pen = QPen(QColor(v.get("outline_color", OUTLINE_COLOR)), 2 * v["outline"])
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.strokePath(path, pen)
        for color, fill in fills.items():
            painter.fillPath(fill, QColor(color))
    x = max(0, min(w - tw, round(w * v["x"] / 100 - tw / 2)))
    y = max(0, min(h - th, round(h * v["y"] / 100 - th / 2)))
    return image, x, y


def masked_image(image, mask, w, h):
    if not mask:
        return image
    # 強さはフォントサイズと同じく短辺1080pxを基準にする。
    strength = max(2, round(mask["strength"] * min(w, h) / 1080))
    return masks.apply(image, dict(mask, strength=strength), alpha=True)


class Layer:
    """字幕の組版は1回。選択中のマスクが動いたときだけ透過画像を作り直す。"""

    def __init__(self, clip, w, h):
        self.clip, self.width, self.height = clip, w, h
        self.source = paint(display(clip), w, h)
        self.opacity = clip.get("opacity", 100)
        self.plain = masks.faded(self.source[0], self.opacity), *self.source[1:]
        self.last = self.result = None

    def at(self, n):
        frame = n - self.clip["at"]
        part = clip_masks.active(self.clip, frame)
        if part is None:
            return self.plain
        image, x, y = self.source
        mask = masks.at(part["mask"], frame - part["at"])
        stamp = part["id"], masks.pixels(mask, image.width(), image.height())
        if stamp != self.last:
            self.result = masks.faded(masked_image(image, mask, self.width, self.height), self.opacity), x, y
            self.last = stamp
        return self.result


def composite(background, layer):
    image, x, y = layer
    result = QImage(background)
    with QPainter(result) as p:
        p.drawImage(x, y, image)
    return result


def stream(clips, spec, fps, total, directory, job):
    """変化点のみを透明 PNG で渡す。フィルター文字列に字幕本文は入れない。"""
    w, h = spec["width"], spec["height"]
    events = {0: "blank.png", total: "blank.png"}
    clear = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    clear.fill(Qt.GlobalColor.transparent)
    if not clear.save(str(directory / "blank.png")):
        raise OSError("字幕用の一時ファイルを保存できません。")
    starts, active, layers = {}, {}, {}
    for c in clips:
        starts.setdefault(c["at"], []).append(c)
        events[c["at"]] = events[c["at"] + c["length"]] = "blank.png"
        for part in c.get("masks", ()):
            t = c["at"] + part["at"]
            events[t] = events[t + part["length"]] = "blank.png"
            keys = part["mask"]["keys"]
            for left, right in zip(keys, keys[1:]):
                if left["rect"] == right["rect"]:
                    continue
                for f in range(max(0, left["frame"]), min(part["length"], right["frame"] + 1)):
                    events[t + f] = "blank.png"
    previous = None
    for i, n in enumerate(sorted(events)):
        job.check()
        active = {k: v for k, v in active.items() if v["at"] + v["length"] > n}
        active.update((c["track"], c) for c in starts.get(n, []))
        layers = {k: v for k, v in layers.items() if k in active and active[k] is v.clip}
        if not active:
            previous = None
            continue
        for lane in active:
            if lane not in layers:
                layers[lane] = Layer(active[lane], w, h)
        current = [layers[lane].at(n) for lane in sorted(active)]
        stamp = tuple((img.cacheKey(), x, y) for img, x, y in current)
        if previous == stamp:
            del events[n]
            continue
        previous = stamp
        name = f"title{i:06d}.png"
        image = clear
        for layer in current:
            image = composite(image, layer)
        if not image.save(str(directory / name), "PNG", 85):
            raise OSError("字幕用の一時ファイルを保存できません。")
        events[n] = name
    script = ["ffconcat version 1.0"]
    times = sorted(events)
    for i, n in enumerate(times):
        # # を含む出力先でも相対 URL として誤解釈されないよう絶対パスにする。
        filename = (directory / events[n]).resolve().as_posix().replace("'", "'\\''")
        script.extend([f"file 'file:{filename}'", f"option framerate {fps}"])
        if n < total:
            # 絶対位置をマイクロ秒へ丸め、長いシーケンスでの累積ずれを避ける。
            duration = round(times[i + 1] * 1000000 / fps) - round(n * 1000000 / fps)
            script.append(f"duration {duration / 1000000:.6f}")
    target = directory / "captions.ffconcat"
    target.write_text("\n".join(script) + "\n", encoding="utf-8", newline="\n")
    return target
