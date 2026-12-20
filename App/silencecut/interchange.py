"""OTIO は原本参照のみを受け渡す。アプリ固有値は metadata で補足。"""

from pathlib import Path

from .media import filepath
from .model import end, frames, length, rate

LIMITS = (
    "字幕の描画とフォント（独自メタデータに記録）",
    "音量・ラウドネス補正・ミックス",
    "キーフレーム（独自メタデータに記録）",
    "表示・ミュート・ソロ・ロック",
    "映像と音声のリンク、複数音声の選択と開始差",
    "位置・XY 倍率・切り抜き・マスク・不透明度・静止画の透過合成・余白・色変換・出力形式",
    "無音候補・取り消し履歴・非選択シーケンス",
)


def write_otio(root, assets, s, target):
    import opentimelineio as otio

    target = Path(target)
    if target.exists():
        raise FileExistsError("同じ名前のファイルがあります。")
    if target.suffix.lower() != ".otio":
        raise ValueError("拡張子 .otio を指定してください。")

    def span(start, count, fps=None):
        fps = float(fps or rate(s))
        return otio.opentime.TimeRange(
            otio.opentime.RationalTime(start, fps), otio.opentime.RationalTime(count, fps)
        )

    timeline = otio.schema.Timeline(name=s["name"])
    timeline.metadata["SilenceCut"] = {"fps": s["fps"], "limitations": list(LIMITS)}
    if any(t.startswith("T") for t in s["tracks"]):
        timeline.metadata["SilenceCut"]["captions"] = [c for c in s["clips"] if c["track"].startswith("T")]
    names = [key for key in s["tracks"] if not key.startswith("T")]
    for name in sorted(names, key=lambda k: (k[0] == "A", int(k[1:]))):
        track = otio.schema.Track(
            name=name, kind=otio.schema.TrackKind.Video if name[0] == "V" else otio.schema.TrackKind.Audio
        )
        track.metadata["SilenceCut"] = s["tracks"][name]
        cursor = 0
        for c in sorted((x for x in s["clips"] if x["track"] == name), key=lambda c: c["at"]):
            a = assets[c["asset"]]
            if c["at"] > cursor:
                track.append(otio.schema.Gap(source_range=span(0, c["at"] - cursor)))
            path = filepath(root, a)
            ref = otio.schema.ExternalReference(
                target_url=path.as_uri(),
                available_range=span(0, c["length"] if a.get("still") else frames(a, s)),
            )
            item = otio.schema.Clip(
                name=a["file"], media_reference=ref, source_range=span(c["in"], c["length"])
            )
            item.metadata["SilenceCut"] = {"sha256": a["sha256"], "audio": c["audio"], "link": c["link"]}
            if "visual" in c:
                item.metadata["SilenceCut"]["visual"] = c["visual"]
            for key in ("opacity", "masks"):
                if key in c:
                    item.metadata["SilenceCut"][key] = c[key]
            if "keyframes" in c:
                item.metadata["SilenceCut"]["keyframes"] = c["keyframes"]
            track.append(item)
            cursor = end(c)
        if cursor < length(s):
            track.append(otio.schema.Gap(source_range=span(0, length(s) - cursor)))
        timeline.tracks.append(track)
    content = otio.adapters.write_to_string(timeline, adapter_name="otio_json")
    check = otio.adapters.read_from_string(content, adapter_name="otio_json")
    if len(check.tracks) != len(names) or abs(check.duration().value - length(s)) > 0.01:
        raise ValueError("OTIO の読み戻しで差異を検出しました。")
    with target.open("x", encoding="utf-8", newline="\n") as f:
        f.write(content)
