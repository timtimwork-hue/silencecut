"""ローカル素材の読み込み。外部コマンドは引数列で渡し、ネットワーク入力は許可しない。"""

import hashlib
import json
import re
import subprocess as sp
import sys
import threading
from fractions import Fraction
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np

from . import external
from .model import SR, frames, rate, samples

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
STILLS = {"png", "jpg", "jpeg", "webp", "bmp"}
EXT = STILLS | set(
    "mp4 mov m4v mkv avi mts m2ts ts mxf webm ogv wmv flv 3gp mpg mpeg wav flac mp3 m4a aac ogg opus aiff aif wma caf".split()
)
HIDE = getattr(sp, "CREATE_NO_WINDOW", 0)


class Cancelled(Exception):
    pass


def binary(name):
    if str(name) == str(Path(sys.executable).with_name("python.exe")):
        return str(name)
    return external.binary(name)


# All playback paths (Qt, PyAV and the command line) use the same decision.
# Never trust project metadata to describe the streams of an existing file.
_checked = {}
_prores_tags = {"apch", "apcn", "apco", "apcs", "ap4h", "ap4x", "aprn", "aprh"}


def reject_unsupported(data):
    for stream in data.get("streams", []):
        codec = str(stream.get("codec_name", "")).lower()
        tag = str(stream.get("codec_tag_string", "")).lower()
        if codec.startswith("prores") or tag in _prores_tags:
            raise ValueError("この版は Apple ProRes の読み込みに対応していません。別の形式の素材を選んでください。")


def stamp(path):
    stat = path.stat()
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def ensure_input(path, job=None):
    if _checked.get(path) != stamp(path):
        probe(path, job or Job())


class Job:
    def __init__(self, progress=lambda percent, text: None):
        self.progress = progress
        self.stop = threading.Event()
        self.proc = None

    def cancel(self):
        self.stop.set()
        proc = self.proc
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass

    def check(self):
        if self.stop.is_set():
            raise Cancelled("処理を中止しました。")

    def start(self, args, err=sp.PIPE):
        self.check()
        self.proc = sp.Popen(
            [binary(args[0]), *map(str, args[1:])],
            stdin=sp.DEVNULL,
            stdout=sp.PIPE,
            stderr=err,
            creationflags=HIDE,
        )
        if self.stop.is_set():
            self.cancel()
        return self.proc

    def run(self, args):
        with self.start(args) as proc:
            out, err = proc.communicate()
            self.check()
            if proc.returncode:
                raise RuntimeError(
                    err.decode("utf-8", "replace")[-1400:] or "メディアの処理に失敗しました。"
                )
            return out, err


def filepath(root, a, *, inspect_file=True):
    base = Path(root).resolve()
    rel = Path(a["file"])
    path = (base / rel).resolve()
    if rel.is_absolute() or rel.drive or ".." in rel.parts or not path.is_relative_to(base):
        raise ValueError("素材フォルダの外を参照しています。")
    if inspect_file and path.is_file():
        ensure_input(path)
    return path


def digest(path, job):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(2**20):
            job.check()
            h.update(chunk)
    return h.hexdigest()


def probe(path, job):
    path = Path(path).resolve()
    before = stamp(path)
    extra = ["-show_frames", "-read_intervals", "%+#1"] if Path(path).suffix[1:].lower() in STILLS else []
    out, _ = job.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-show_format",
            "-show_streams",
            *extra,
            "-of",
            "json",
            path,
        ]
    )
    data = json.loads(out)
    reject_unsupported(data)
    if before != stamp(path):
        raise ValueError("読込中に素材が変更されました。もう一度更新してください。")
    if len(_checked) > 4096:
        _checked.clear()
    _checked[path] = before
    return data


def urls(path, data):
    values = []
    for obj in [data["format"], *data.get("streams", [])]:
        values.extend(str(v) for v in obj.get("tags", {}).values())
    if sys.platform == "win32":
        try:
            from .winprops import values as shell_values

            values.extend(shell_values(path))
        except (OSError, AttributeError, ValueError):
            pass
        try:
            with open(str(path) + ":Zone.Identifier", "rb") as f:
                raw = f.read(65536)
            values.append(raw.decode("utf-16" if raw.startswith(b"\xff\xfe") else "utf-8", "ignore"))
        except OSError:
            pass
    found = set()
    for v in values:
        for u in re.findall(r"""https?://[^\s"'<>]+""", v, re.I):
            try:
                if urlsplit(u).netloc:
                    found.add(u)
            except ValueError:
                continue
    return sorted(found)


def number(value, default=0):
    try:
        return float(value)
    except (ValueError, TypeError):
        return default


def ratio(value):
    try:
        return Fraction(value or 0)
    except (ValueError, ZeroDivisionError):
        return Fraction(0)


def colorinfo(v):
    def info(name):
        val = v.get(name)
        return None if val in (None, "", "unknown", "unspecified", "reserved", "N/A") else val

    depth = int(number(v.get("bits_per_raw_sample"))) or None
    fmt = v.get("pix_fmt", "")
    if depth is None:
        match = re.search(r"(?:p|gray|p0|p2|p4)(9|10|12|14|16)(?:le|be)$", fmt)
        if match:
            depth = int(match[1])
        elif fmt in (
            "rgb24",
            "bgr24",
            "rgba",
            "bgra",
            "gray",
            "nv12",
            "nv21",
            "yuyv422",
            "uyvy422",
        ) or re.fullmatch(r"yuva?j?\d{3}p", fmt):
            depth = 8
    return dict(
        primaries=info("color_primaries"),
        transfer=info("color_transfer"),
        matrix=info("color_space"),
        range=info("color_range"),
        bit_depth=depth,
        palette=[],
    )


def palette(path, a, job):
    # タグのない SDR はデコーダの標準 RGB 表示を利用。元メタデータは書き換えない。
    c = a["color"]
    if c["transfer"] in ("smpte2084", "arib-std-b67"):
        return []
    transform = ""
    if all(c[k] for k in ("primaries", "transfer", "matrix")) and c["matrix"] != "gbr":
        transform = "zscale=p=709:t=iec61966-2-1:m=gbr:r=full,format=gbrp,"
    pixels = []
    for i in range(5):
        when = max(0, min(a["seconds"] * (i + 0.5) / 5, a["seconds"] - 1 / float(ratio(a["fps"]))))
        try:
            out, _ = job.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-ss",
                    f"{when:.8f}",
                    "-protocol_whitelist",
                    "file",
                    "-i",
                    path,
                    "-map",
                    f"0:{a['video_index']}",
                    "-frames:v",
                    "1",
                    "-vf",
                    transform + "scale=64:36:flags=area,format=rgb24",
                    "-f",
                    "rawvideo",
                    "pipe:1",
                ]
            )
            if out:
                pixels.append(np.frombuffer(out, dtype=np.uint8).reshape(-1, 3))
        except RuntimeError:
            return []
    if not pixels:
        return []
    rgb = np.vstack(pixels).astype(np.int32)
    codes = (rgb // 32) @ np.array([64, 8, 1])
    counts = np.bincount(codes)
    result = []
    for key in np.argsort(-counts, kind="stable")[:5]:
        if counts[key]:
            result.append("#%02X%02X%02X" % tuple(np.rint(rgb[codes == key].mean(axis=0)).astype(int)))
    return result


def inspect(path, rel, sha, job):
    d = probe(path, job)
    v = next(
        (
            x
            for x in d["streams"]
            if x["codec_type"] == "video" and not x.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    audio = [x for x in d["streams"] if x["codec_type"] == "audio"]
    if not v and not audio:
        raise ValueError("映像・音声ストリームなし")
    main = v or audio[0]
    still = bool(v) and Path(path).suffix[1:].lower() in STILLS
    duration = 5.0 if still else number(main.get("duration")) or number(d["format"].get("duration"))
    if duration <= 0:
        raise ValueError("長さが不明です。固定フレームレートへ変換してください。")
    start = number(main.get("start_time"))
    names = urls(path, d)
    a = dict(
        file=rel,
        sha256=sha,
        video=bool(v),
        seconds=duration,
        audio=[],
        warnings=[],
        candidates=names,
        source_url=names[0] if len(names) == 1 else None,
        manual=False,
    )
    for x in audio:
        delta = round((number(x.get("start_time"), start) - start) * SR)
        a["audio"].append(
            dict(
                index=x["index"],
                channels=x.get("channels", 1),
                delay=delta,
                codec=x["codec_name"],
                sample_rate=int(x["sample_rate"]),
            )
        )
        if abs(delta) > 1:
            a["warnings"].append(f"音声開始差 {delta / SR:+.4f} 秒を補正。同期を確認してください。")
    if v:
        side_data = list(v.get("side_data_list", []))
        if still:
            for frame in d.get("frames", []):
                side_data.extend(frame.get("side_data_list", []))
        rotation = next((data["rotation"] for data in side_data if "rotation" in data), 0)
        if rotation:
            a["rotation"] = round(rotation / 90) * 90 % 360
        aspect = ratio(v.get("sample_aspect_ratio", "").replace(":", "/"))
        if aspect > 0 and aspect != 1:
            a["sar"] = float(aspect)
        if still:
            a.update(still=True, video_index=v["index"], width=v["width"], height=v["height"], fps="30")
            return a
        avg, nominal = ratio(v.get("avg_frame_rate")), ratio(v.get("r_frame_rate"))
        fps = avg or nominal
        if not 1 <= fps <= 240:
            fps = Fraction(30)
            a["warnings"].append("fps 不明。30 fps として扱います。")
        variable = abs(avg - nominal) > Fraction(1, 1000)
        try:
            pts, _ = job.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-protocol_whitelist",
                    "file",
                    "-select_streams",
                    str(v["index"]),
                    "-read_intervals",
                    "%+#240",
                    "-show_entries",
                    "packet=pts_time",
                    "-of",
                    "csv=p=0",
                    path,
                ]
            )
            stamps = sorted(
                float(line.split(",")[0])
                for line in pts.decode().splitlines()
                if re.match(r"^-?\d+\.\d+", line)
            )
            # B フレームの途中で packet 数の上限に達すると末尾だけ時刻が飛ぶ。
            # デコード順で未取得の末尾を検査範囲から外す。
            if len(stamps) >= 240:
                stamps = stamps[: -(int(v.get("has_b_frames", 0)) + 2)]
            variable |= any(abs(b - a0 - 1 / float(fps)) > 0.002 for a0, b in zip(stamps, stamps[1:]))
        except (RuntimeError, ValueError):
            a["warnings"].append("フレーム間隔を検査できませんでした。")
        if variable:
            a["warnings"].append("可変 fps の可能性あり。正確な編集には先に固定 fps に変換してください。")
            fps = min(
                [Fraction(i) for i in (24, 25, 30, 50, 60, 120)]
                + [Fraction(i, 1001) for i in (24000, 30000, 60000)],
                key=lambda f: abs(fps - f),
            )
        a.update(
            video_index=v["index"], width=v["width"], height=v["height"], fps=str(fps), color=colorinfo(v)
        )
        a["color"]["palette"] = palette(path, a, job)
    return a


def files(root, exclude=()):
    root = Path(root).resolve()
    skip = {Path(e).resolve() for e in exclude if e}
    for base, dirs, names in root.walk():
        dirs[:] = sorted(
            x
            for x in dirs
            if x.lower() not in (".git", ".cache", ".silencecut", "exports", "書き出し", "__pycache__")
            and not (base / x).is_symlink()
            and (base / x).resolve() not in skip
            and not (base / x / ".silencecut-output").exists()
        )
        for name in sorted(names):
            path = base / name
            if (
                path.suffix[1:].lower() in EXT
                and not path.is_symlink()
                and path.resolve().is_relative_to(root)
            ):
                yield path


def scan(root, old, job, exclude=(), outputs=()):
    root = Path(root).resolve()
    paths = [p for p in files(root, exclude) if p.relative_to(root).as_posix() not in outputs]
    found, errors = {}, []
    known = {(a["file"], a["sha256"]): key for key, a in old.items()}
    for i, path in enumerate(paths):
        job.check()
        rel = path.relative_to(root).as_posix()
        job.progress(round(100 * i / len(paths)), f"素材 {i + 1}/{len(paths)}　{rel}")
        try:
            sha = digest(path, job)
            key = known.get((rel, sha)) or hashlib.sha256((rel + "\0" + sha).encode()).hexdigest()[:20]
            if key in old and old[key]["file"] != rel:
                key = hashlib.sha256((rel + "\0" + sha + "\0" + key).encode()).hexdigest()[:20]
            if key in old:
                item = dict(old[key])
                item["candidates"] = urls(path, probe(path, job))
                names = item["candidates"]
                if not item["manual"]:
                    item["source_url"] = names[0] if len(names) == 1 else None
            else:
                item = inspect(path, rel, sha, job)
            found[key] = item
        except (ValueError, RuntimeError, OSError, KeyError) as exc:
            errors.append(f"{rel}　{exc}")
    return found, errors


def analyse_audio(path, a, stream, s, settings, job):
    """48 kHz PCM をブロック処理し、全チャンネルがしきい値未満の区間を抽出。"""
    meta = a["audio"][stream]
    channels = meta["channels"]
    total = samples(frames(a, s), s)
    delay = meta["delay"]
    filters = f"aresample={SR},atrim=start_sample={max(0, -delay)},asetpts=PTS-STARTPTS"
    filters += f",adelay={max(0, delay)}S:all=1,apad=whole_len={total},atrim=end_sample={total}"
    args = [
        "ffmpeg",
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-i",
        path,
        "-map",
        f"0:{meta['index']}",
        "-af",
        filters,
        "-f",
        "f32le",
        "pipe:1",
    ]
    threshold = 10 ** (settings["db"] / 20)
    min_samples = round(settings["minimum"] * SR)
    cursor, opened, silences, peaks = 0, None, [], []
    with job.start(args) as proc:
        try:
            while raw := proc.stdout.read(SR * channels * 4):
                job.check()
                pcm = np.frombuffer(raw, dtype="<f4").reshape(-1, channels)
                levels = np.abs(pcm).max(axis=1)
                peaks.extend(np.maximum.reduceat(levels, np.arange(0, len(levels), 480)).tolist())
                quiet = levels < threshold
                edges = np.flatnonzero(np.diff(quiet, prepend=opened is not None))
                for offset in edges:
                    i = cursor + int(offset)
                    if quiet[offset]:
                        opened = i
                    else:
                        if opened is not None and i - opened >= min_samples:
                            silences.append((opened, i))
                        opened = None
                cursor += len(levels)
            err = proc.stderr.read()
            job.check()
            if proc.wait():
                raise RuntimeError(err.decode("utf-8", "replace")[-1000:])
        finally:
            if proc.poll() is None:
                proc.kill()
    if opened is not None and cursor - opened >= min_samples:
        silences.append((opened, cursor))
    choices, reason = [], ""
    if not peaks or max(peaks) < threshold:
        reason = "全編が無音基準以下のため保持"
    else:
        for i, j in silences:
            left = round((i + round(SR * settings["before"])) * rate(s) / SR)
            right = round((j - round(SR * settings["after"])) * rate(s) / SR)
            right = min(right, frames(a, s))
            if right > left:
                choices.append(dict(start=left, stop=right, cut=True))
        if not choices:
            reason = "削除対象の無音なし"
    return choices, reason, peaks


def primary(root, p, selection, settings, job):
    if not selection:
        raise ValueError("動画を選択してください。")
    assets = p["assets"]
    analysis = dict(fps=assets[selection[0][0]]["fps"], settings=dict(settings), items=[])
    waves = {}
    for i, (key, stream) in enumerate(selection):
        a = assets[key]
        path = filepath(root, a)
        job.progress(round(100 * i / len(selection)), f"音声を解析　{a['file']}")
        if digest(path, job) != a["sha256"]:
            raise ValueError(a["file"] + " が変更されました。再スキャンしてください。")
        if a["audio"]:
            cuts, reason, waves[key, stream] = analyse_audio(path, a, stream, analysis, settings, job)
        else:
            cuts, reason = [], "音声なしのため保持"
        if a["fps"] != analysis["fps"]:
            reason += "　先頭動画の fps に変換"
        analysis["items"].append(
            dict(key=key, audio=stream, total=frames(a, analysis), choices=cuts, reason=reason.strip())
        )
    return analysis, waves
