"""FFmpeg is selected by the user. Never execute a PATH candidate implicitly."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import NamedTemporaryFile, TemporaryDirectory

from .local_files import HOME

DATA = Path(os.getenv("LOCALAPPDATA", Path.home())) / "SilenceCut-Manual"
SETTINGS = DATA / "ffmpeg.json"
OFFICIAL = "https://ffmpeg.org/download.html"
TOOLS = ("ffmpeg", "ffprobe")
_active = None


def guide(section="ffmpeg"):
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices

    url = QUrl.fromLocalFile(str(HOME / "Install.html"))
    url.setFragment(section)
    return QDesktopServices.openUrl(url)


def folder(value):
    path = Path(str(value).strip().strip('"'))
    if not path.is_absolute() or str(path).startswith("\\\\"):
        raise ValueError("この PC 内のフォルダをフルパスで指定してください。")
    path = path.resolve()
    for candidate in (path, path / "bin"):
        if all((candidate / (name + ".exe")).is_file() for name in TOOLS):
            return candidate
    raise ValueError("ffmpeg.exe と ffprobe.exe の両方が入った bin フォルダを選んでください。")


def identity(path):
    result = {}
    for name in TOOLS:
        exe = path / (name + ".exe")
        if exe.resolve().parent != path or str(exe.resolve()).startswith("\\\\"):
            raise ValueError("同じローカルフォルダにある実行ファイルを選んでください。")
        with exe.open("rb") as src:
            result[name] = hashlib.file_digest(src, "sha256").hexdigest()
    return result


def inspect(value, job=None):
    path = folder(value)
    hashes = identity(path)

    def run(name, *args):
        if job:
            job.check()
        proc = subprocess.run([str(path / (name + ".exe")), "-hide_banner", *args],
                              cwd=path, stdin=subprocess.DEVNULL, capture_output=True, timeout=12,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if proc.returncode:
            detail = proc.stderr.decode("utf8", "replace")[-250:]
            raise ValueError(f"{name} の動作確認に失敗しました。9.1 essentials を推奨します。\n{detail}")
        return proc.stdout.decode("utf8", "replace")

    versions = [run(name, "-version").splitlines()[0].split()[2] for name in TOOLS]
    if versions[0] != versions[1]:
        raise ValueError("ffmpeg と ffprobe は同じ ZIP から展開した組み合わせを指定してください。")
    if job:
        job.progress(40, "映像・音声の形式を確認中")
    enc = set(re.findall(r"^\s*[VAS][A-Z.]{5}\s+(\S+)", run("ffmpeg", "-encoders"), re.M))
    dec = set(re.findall(r"^\s*[VAS][A-Z.]{5}\s+(\S+)", run("ffmpeg", "-decoders"), re.M))
    missing = {"libx264", "aac", "rawvideo", "pcm_s24le", "pcm_s16le", "ffv1", "png"} - enc
    if missing or not {"h264", "aac"} <= dec:
        raise ValueError("編集に必要な形式が不足しています。9.1 essentials をお試しください。\n"
                         + ", ".join(sorted(missing | ({"h264", "aac"} - dec))))
    if job:
        job.progress(70, "テスト動画を作成・解析中")
    with TemporaryDirectory() as td:
        movie = str(Path(td) / "test.mp4")
        graph = Path(td) / "test.txt"
        graph.write_text("color=s=64x48:d=0.2[v];anullsrc=d=0.2[a]", "ascii")
        run("ffmpeg", "-v", "error", "-nostdin", "-/filter_complex", str(graph),
            "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-c:a", "aac", movie)
        streams = json.loads(run("ffprobe", "-v", "error", "-show_streams", "-of", "json", movie))
        if {s["codec_name"] for s in streams["streams"]} != {"h264", "aac"}:
            raise ValueError("テスト動画の映像・音声を確認できませんでした。")
    return dict(path=str(path), sha256=hashes, version=versions[0], encoders=sorted(enc))


def save(info):
    DATA.mkdir(exist_ok=True, parents=True)
    with NamedTemporaryFile(mode="w", dir=DATA, encoding="utf8", delete=False) as out:
        json.dump(info, out, ensure_ascii=False)
    Path(out.name).replace(SETTINGS)


def restore():
    global _active
    _active = None
    if not SETTINGS.exists():
        return ""
    try:
        info = json.loads(SETTINGS.read_text("utf8"))
        path = folder(info["path"])
        if info["sha256"] != identity(path):
            raise ValueError("実行ファイルが変わりました。入手元を確認し、再度「動作確認」を押してください。")
        if str(path) != info["path"] or not isinstance(info["encoders"], list) or not info["version"]:
            raise ValueError("保存済みの設定を再確認してください。")
        _active = info
        return ""
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return f"保存した FFmpeg を使用できません。\n{exc}"


def binary(name):
    if not _active or name not in TOOLS:
        raise RuntimeError("編集 → 環境設定（FFmpeg）で使用するフォルダを登録してください。")
    exe = Path(_active["path"]) / (name + ".exe")
    if not exe.is_file():
        raise FileNotFoundError(f"{exe} がありません。編集 → 環境設定（FFmpeg）で再指定してください。")
    return str(exe)


def supports(encoder):
    return _active is None or encoder in _active["encoders"]


def suggest():
    if _active:
        return _active["path"]
    on_path = shutil.which("ffmpeg.exe")
    for candidate in [HOME / "ffmpeg", *HOME.glob("ffmpeg-*-essentials_build"),
                      *([Path(on_path).parent] if on_path else [])]:
        try:
            return str(folder(candidate))
        except (ValueError, OSError):
            pass
    return ""


def configure(parent=None, warning=""):
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QDialog, QLineEdit, QFileDialog
    from .widgets import box, button, label, run_job

    dialog = QDialog(parent)
    dialog.setWindowTitle("SilenceCut　／　環境設定（FFmpeg）")
    dialog.setMinimumWidth(605)
    path = QLineEdit(suggest())
    path.setToolTip(path.text())
    path.textChanged.connect(path.setToolTip)
    path.setPlaceholderText("展開したフォルダ内の bin を選択")
    status = label("", "hint")
    status.setWordWrap(True)
    status.setMinimumHeight(48)
    confirmed = None
    ok = button("保存して起動" if parent is None else "保存（次回起動時に反映）", dialog.accept, "primary")

    def reset():
        nonlocal confirmed
        ok.setEnabled(False)
        confirmed = None
        status.setText("「動作確認」で選択した2つのプログラムを実行します。入手元を確認してください。")

    def browse():
        picked = QFileDialog.getExistingDirectory(dialog, "FFmpeg の bin フォルダ", path.text())
        if picked:
            path.setText(picked)

    def test():
        nonlocal confirmed
        reset()
        value = path.text()
        try:
            info = run_job(dialog, "FFmpeg の動作確認", lambda job: inspect(value, job))
            path.setText(info["path"])
            confirmed = info
            formats = "H.264 / AAC ・ FFV1 ・ RAW / PCM"
            if "libx265" in info["encoders"]:
                formats += " ・ H.265"
            status.setText(f"確認済み　FFmpeg {info['version']}\n書き出し　{formats}")
            ok.setEnabled(True)
        except Exception as exc:
            status.setText(str(exc))

    reset()
    if warning:
        status.setText(warning)
    path.textChanged.connect(reset)
    dialog.setLayout(box(
        label("動画編集に使う FFmpeg を設定", "title"),
        label("1　導入手順から Windows 用の ZIP を入手し、PC 内にすべて展開します。"),
        box(button("導入手順を見る", lambda: guide()),
            button("FFmpeg 公式サイト", lambda: QDesktopServices.openUrl(QUrl(OFFICIAL))), 1),
        label("2　ffmpeg.exe と ffprobe.exe が入ったフォルダを選びます。"),
        box((path, 1), button("参照…", browse)), status,
        box(button("動作確認", test), 1, button("キャンセル", dialog.reject), ok),
        vertical=True, margin=20, space=13))
    if not dialog.exec() or not confirmed:
        return False
    save(confirmed)
    return True
