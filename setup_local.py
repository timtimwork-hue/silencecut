"""SilenceCut manual setup. Stage locally, publish only a tested runtime."""
import json
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import zipfile

BASE = Path(__file__).resolve().parent
APP = BASE / "App"
RUNTIME = APP / "Runtime"
sys.path.insert(0, str(APP))
from silencecut import local_files

QT_MODULES = {"Core", "Gui", "Widgets", "Multimedia", "MultimediaWidgets", "Network"}
QT_PLUGINS = {
    "platforms/qwindows.dll",
    "platforms/qoffscreen.dll",
    "styles/qmodernwindowsstyle.dll",
    "multimedia/ffmpegmediaplugin.dll",
    "multimedia/windowsmediaplugin.dll",
    "imageformats/qjpeg.dll",
    "imageformats/qwebp.dll",
    "imageformats/qico.dll",
    "imageformats/qgif.dll",
}
QT_FILES = (
    {
        "__init__.py",
        "_config.py",
        "_git_pyside_version.py",
        "pyside6.abi3.dll",
        "translations/qtbase_ja.qm",
        "support/deprecated.py",
        "support/__init__.py",
        "msvcp140.dll",
        "msvcp140_1.dll",
        "msvcp140_2.dll",
        "opengl32sw.dll",
        "avcodec-61.dll",
        "avformat-61.dll",
        "avutil-59.dll",
        "swresample-5.dll",
        "swscale-8.dll",
    }
    | {f"Qt6{n}.dll" for n in QT_MODULES}
    | {f"Qt{n}.pyd" for n in QT_MODULES}
    | {"plugins/" + n for n in QT_PLUGINS}
)


def target(archive, member):
    p = PurePosixPath(member)
    if p.is_absolute() or ".." in member or any(c in member for c in "\\:\t\n\r") or not p.parts:
        raise ValueError(f"不正な ZIP エントリ {member}")
    if member.endswith("/") or "__pycache__" in p.parts or p.suffix == ".pyc":
        return None
    if archive.startswith("python-"):
        return None if p.suffix == "._pth" else "Runtime/" + member
    if p.parts[0] == "PySide6":
        if member.removeprefix("PySide6/") not in QT_FILES:
            return None
        if archive.startswith("pyside6_addons-") and p.suffix == ".py":
            return None
    if "tests" in p.parts or p.suffix in {".pyi", ".pyx", ".pxd", ".exe"}:
        return None
    if ".data/" in member:
        raise ValueError(f"wheel の配置規則を確認してください {member}")
    return "Runtime/packages/" + member


def check(runtime):
    smoke = (
        "import sys;sys.path.insert(0,sys.argv[1]);"
        "import numpy, yaml, av, opentimelineio, PySide6.QtMultimedia, PySide6.QtWidgets;"
        "from silencecut.editor import Editor;from silencecut import demo, external;"
        "from PySide6.QtCore import QLibraryInfo;"
        "import pathlib;assert (pathlib.Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.PluginsPath))"
        "/'platforms'/'qwindows.dll').is_file()"
    )
    child = subprocess.run([str(runtime / "python.exe"), "-I", "-B", "-X", "utf8",
                            "-c", smoke, str(APP)], cwd=APP, timeout=90)
    if child.returncode:
        raise RuntimeError("起動検査に失敗しました。「インストール手順.txt」の「起動できないとき」を確認してください。")


def setup():
    if sys.version_info[:2] != (3, 13) or sys.maxsize <= 2**32 or sys.platform != "win32":
        raise RuntimeError("Windows x64 用の setup.bat から実行してください。")
    if str(BASE).startswith("\\\\"):
        raise ValueError("PC内の書き込み可能なフォルダに展開してください。")
    for name in ("素材", "プロジェクト", "models/small", "models/large-v3", "downloads"):
        (BASE / name).mkdir(exist_ok=True, parents=True)
    if RUNTIME.exists():
        if sys.argv[1:] != ["--check"] or not (RUNTIME / "SilenceCut.manual").is_file():
            raise FileExistsError("既存の App\\Runtime を保護しました。新しいフォルダへ展開してください。")
        check(RUNTIME)
        return
    items = json.loads((BASE / "requirements.json").read_text("utf-8"))
    paths = local_files.required(items)
    with TemporaryDirectory(dir=APP) as tmp:
        root = Path(tmp)
        stage = root / "Runtime"
        for i, (item, path) in enumerate(zip(items, paths), 1):
            print(f"[{i}/{len(items)}]  {path.name}", flush=True)
            with path.open("rb") as source:
                local_files.verify(source, item)
                with zipfile.ZipFile(source) as archive:
                    for entry in archive.infolist():
                        dest = target(path.name, entry.filename)
                        if not dest:
                            continue
                        out = root / dest
                        if not out.resolve().is_relative_to(stage.resolve()):
                            raise ValueError("配置先のパスが不正です。")
                        out.parent.mkdir(exist_ok=True, parents=True)
                        with archive.open(entry) as src, out.open("xb") as dst:
                            shutil.copyfileobj(src, dst)
        (stage / "python313._pth").write_text("python313.zip\n.\npackages\n..\n", encoding="ascii")
        print("起動に必要なライブラリを確認中…", flush=True)
        check(stage)
        (stage / "SilenceCut.manual").write_text("0.9.1\n", encoding="ascii")
        stage.rename(RUNTIME)


if __name__ == "__main__":
    try:
        setup()
    except Exception as exc:
        print(f"\n{exc}", file=sys.stderr)
        sys.exit(1)
