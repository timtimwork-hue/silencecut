"""書き出し時だけハードウェアを確認する。判定結果をプロジェクトには保存しない。"""
import subprocess
from fractions import Fraction
from tempfile import TemporaryFile
from time import monotonic

from . import external

MODES = {
    "auto": "自動（GPU優先・低負荷）",
    "standard": "自動（GPU優先・標準）",
    "cpu_low": "CPU（低負荷）",
    "cpu": "CPU（従来）",
}
CHIPS = {"qsv": "Intel QSV", "nvenc": "NVIDIA NVENC", "amf": "AMD AMF"}
PREFIX = {"H.264": "h264", "H.265": "hevc"}
_verified = {}


def mode(spec, preview=False):
    if preview or spec["codec"] not in PREFIX:
        return "cpu"
    return spec.get("encoder", "auto")


def quiet(spec, preview=False):
    return mode(spec, preview) in ("auto", "cpu_low")


def options(spec, chip):
    """簡易試験と実出力で同じエンコーダー、色形式、レート制御を使う。"""
    codec = PREFIX[spec["codec"]] + "_" + chip
    params = ["-c:v", codec, "-pix_fmt", "nv12"]
    if chip == "qsv":
        params += ["-preset", "veryfast", "-async_depth", "2"]
        # ストリームを限定しないと AAC の 192 kb/s まで品質指定で上書きされる。
        quality = ["-global_quality:v", "18"]
    elif chip == "nvenc":
        params += ["-preset", "p4", "-rc", "vbr", "-rc-lookahead", "0"]
        quality = ["-cq", "18", "-b:v", "0"]
    else:
        params += ["-quality", "balanced"]
        quality = ["-rc", "cqp", "-qp_i", "17", "-qp_p", "19"]
    if spec["kbps"]:
        return params + ["-b:v", str(int(spec["kbps"])) + "k"]
    return params + quality


def probe(job, spec, chip, fps):
    """FFmpeg が対応していても、ドライバーやデバイスが使えない場合がある。"""
    job.check()
    cmd = [
        "ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-filter_threads", "1",
        "-f", "lavfi", "-i", f"color=s=320x240:r={Fraction(fps)}", "-frames:v", "2",
        "-an", *options(spec, chip), "-f", "null", "-",
    ]
    with job.start(cmd) as proc:
        try:
            proc.communicate(timeout=6)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            job.check()
            return False
        job.check()
        return proc.returncode == 0


def select(job, spec, fps, preview=False):
    if mode(spec, preview) not in ("auto", "standard"):
        return None
    job.check()
    # 同じ FFmpeg で続けて出力するときにドライバーを再起動しない。
    # 本出力で使えなくなった場合は直ちに破棄する。
    cached = _verified.get(spec["codec"])
    if cached and cached[0] is external._active and cached[1] > monotonic():
        if cached[2] is None or external.supports(PREFIX[spec["codec"]] + "_" + cached[2]):
            return cached[2]
    for chip, name in CHIPS.items():
        if not external.supports(PREFIX[spec["codec"]] + "_" + chip):
            continue
        job.progress(0, name + " の動作を確認中")
        job.check()
        if probe(job, spec, chip, fps):
            _verified[spec["codec"]] = external._active, monotonic() + 300, chip
            return chip
    _verified[spec["codec"]] = external._active, monotonic() + 30, None
    return None


def forget(spec):
    _verified.pop(spec["codec"], None)


class Failed(RuntimeError):
    """FFmpeg の変換失敗。キャンセルや保存先の異常とは区別する。"""


def complete(spec, streams, duration, fps):
    try:
        v = next(s for s in streams if s["codec_type"] == "video")
        a = next(s for s in streams if s["codec_type"] == "audio")
        return (
            v["codec_name"] == PREFIX[spec["codec"]] and a["codec_name"] == "aac"
            and (v["width"], v["height"]) == (spec["width"], spec["height"])
            and int(v["nb_frames"]) > 0
            and abs(int(v["nb_frames"]) - duration * float(fps)) <= 1.01
            and abs(float(a["duration"]) - duration) < 0.06
        )
    except (KeyError, StopIteration, ValueError, TypeError):
        return False


def run(job, args, path, duration, label, filename):
    job.check()
    with TemporaryFile() as err, job.start([*args, path], err=err) as proc:
        for line in proc.stdout:
            if line.startswith(b"out_time_us="):
                try:
                    progress = int(line.split(b"=")[1]) / (duration * 1e6)
                except ValueError:
                    continue
                job.progress(max(0, min(99, round(progress * 100))), f"{label}　{filename}")
        status = proc.wait()
        job.check()
        if status:
            err.seek(0)
            detail = err.read().decode("utf-8", "replace")[-1600:] or "エンコード失敗"
            if any(msg in detail.lower() for msg in (
                "no space left", "permission denied", "read-only file system",
                "no such file", "error opening input", "invalid data found when processing input",
                "error submitting packet to muxer", "error writing trailer",
            )):
                raise RuntimeError(detail)
            raise Failed(detail)
