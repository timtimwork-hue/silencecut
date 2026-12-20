"""手動導入版のローカル更新。実行環境は再利用し、配布対象だけを差し替える。"""

from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parent
VERSIONS = ("0.8.1", "0.8.2", "0.9.0", "0.9.1")
NEW = VERSIONS[-1]
OLD_INDEX = {
    "0.8.1": None,
    "0.8.2": "6f5ae7ac5a815d1377c9746e982fd22d3bf5dd376aac3778eea40153a3a0c37d",
    "0.9.0": "d532db7fa0ffd96d01560a15ba68f00e84e2bb62adb25452c3622c3b94fee3c3",
}
MARKER = "App/Runtime/SilenceCut.manual"
INDEX = "update_files.json"
FIXED = {
    "README.md",
    "README.txt",
    "インストール手順.md",
    "インストール手順.txt",
    "Install.html",
    "LICENSE",
    "THIRD_PARTY.md",
    "setup.bat",
    "setup_local.py",
    "SilenceCut.bat",
    "requirements.json",
    "update.bat",
    "update_local.py",
    "App/main.py",
    "App/prepare_local.py",
    "App/ZenMaruGothic-OFL.txt",
    "App/icon.ico",
    "App/silencecut/asr-win-py313.json",
}


def checked(root, name):
    path = root / name
    if (
        not path.is_relative_to(root)
        or path.resolve() != path
        or path.is_symlink()
        or path.is_junction()
    ):
        raise ValueError(f"リンクまたは不正なパスを検出しました。{path}")
    return path


def write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temporary = Path(tmp.name)
        tmp.write(data)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def smoke(root):
    cmd = (
        "import sys;sys.path.insert(0,sys.argv[1]);"
        "from silencecut import __version__,masks,captions,caption_actions,clip_masks,term_store,encoding;"
        "assert 'auto' in encoding.MODES and 'cpu' in encoding.MODES;"
        "from silencecut.editor import Editor;from silencecut.speech_ui import reorganize;"
        "from PySide6.QtWidgets import QApplication;import av,numpy,yaml,opentimelineio;"
        "assert __version__==sys.argv[2] and 'color_ranges' in captions.OPTIONAL;"
        "assert {'pixelize','gblur'} <= av.filter.filters_available;"
        "app=QApplication([]);masks.validate(masks.defaults())"
    )
    subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", "-c", cmd, str(root / "App"), NEW],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        cwd=root,
        timeout=90,
        check=True,
    )


def plan(root, version):
    raw = checked(SOURCE, INDEX).read_bytes()
    files = json.loads(raw)
    if not FIXED <= files.keys() or "App/silencecut/__init__.py" not in files:
        raise ValueError("更新一覧が不完全です。")
    changes = {}
    for name, hashes in files.items():
        if not isinstance(hashes, list) or len(hashes) != len(VERSIONS):
            raise ValueError("更新一覧の形式が一致しません。")
        new = hashes[-1]
        if name not in FIXED and not re.fullmatch(r"App/silencecut/[a-z_][a-z0-9_]*\.py", name):
            raise ValueError(f"更新対象外のファイルです。{name}")
        data = checked(SOURCE, name).read_bytes()
        if sha256(data).hexdigest() != new:
            raise ValueError(f"展開したファイルが一致しません。ZIP をもう一度展開してください。{name}")
        dest = checked(root, name)
        current = dest.read_bytes() if dest.exists() else None
        expected = hashes[VERSIONS.index(version)]
        digest = sha256(current).hexdigest() if current is not None else None
        if digest != expected:
            raise ValueError(f"標準の {version} と内容が異なるため上書きしません。{dest}")
        if current != data:
            changes[name] = (current, data)
    index = checked(root, INDEX)
    if version != NEW:
        before = index.read_bytes() if index.exists() else None
        if (sha256(before).hexdigest() if before is not None else None) != OLD_INDEX[version]:
            raise ValueError(f"既存ファイルを保護しました。{index}")
        changes[INDEX] = (before, raw)
        changes[MARKER] = (checked(root, MARKER).read_bytes(), (NEW + "\r\n").encode("ascii"))
    elif index.read_bytes() != raw:
        raise ValueError("インストール済みの更新一覧が一致しません。")
    return changes


def update(root):
    root = root.resolve(strict=True)
    if SOURCE.is_relative_to(root) or root.is_relative_to(SOURCE) or str(root).startswith("\\\\"):
        raise ValueError("ZIP は旧版の外側の別フォルダに展開し、PC 内の旧版を選択してください。")
    if checked(root, "App/Runtime/python.exe") != Path(sys.executable).resolve():
        raise ValueError("新しい ZIP の update.bat から実行してください。")
    marker = checked(root, MARKER)
    version = marker.read_text("ascii").strip()
    if version not in VERSIONS:
        raise ValueError("この手動導入版は更新対象外です。")
    print(f"更新先　{root}\n現在のバージョン　{version}", flush=True)
    changes = plan(root, version)
    if not changes:
        smoke(root)
        ensure_dictionary(root)
        print(f"すでに {NEW} です。起動検査に合格しました。")
        return
    smoke(SOURCE)
    parent = checked(root, "バックアップ")
    parent.mkdir(exist_ok=True)
    backup = parent / (version + "-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    backup.mkdir()
    added = []
    for name, (before, _) in changes.items():
        if before is None:
            added.append(name)
        else:
            target = checked(backup, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(before)
            if target.read_bytes() != before:
                raise OSError(f"退避に失敗しました。{target}")
    (backup / "added.json").write_text(json.dumps(added, ensure_ascii=False, indent=2), "utf8")
    print(f"旧版の退避先　{backup}", flush=True)
    applied = []
    try:
        for name, (before, after) in changes.items():
            target = checked(root, name)
            if (target.read_bytes() if target.exists() else None) != before:
                raise RuntimeError(f"検査中に変更されました。{target}")
            write(target, after)
            applied.append(name)
        plan(root, NEW)
        if marker.read_text("ascii").strip() != NEW:
            raise RuntimeError("更新後の版を確認できませんでした。")
        smoke(root)
        ensure_dictionary(root)
    except BaseException:
        failed = []
        for name in reversed(applied):
            try:
                target = checked(root, name)
                before, after = changes[name]
                if target.read_bytes() != after:
                    raise OSError("更新後に別の変更がありました。")
                if before is None:
                    target.unlink()
                else:
                    write(target, before)
            except (OSError, ValueError):
                failed.append(name)
        if failed:
            raise RuntimeError(f"復元できなかったファイル　{failed}\n退避先　{backup}")
        print("更新に失敗したため変更を元に戻しました。", file=sys.stderr)
        raise
    print(
        f"{NEW} に更新しました。変更 {len(changes)} 件。起動検査に合格しました。\n{root / 'SilenceCut.bat'}"
    )


def ensure_dictionary(root):
    """書き込み対象は新規ひな形のみ。既存の辞書は使用中でも開かない。"""
    folder = checked(root, "辞書")
    folder.mkdir(exist_ok=True)
    path = checked(folder, "dictionary.tsv")
    legacy = Path(os.getenv("LOCALAPPDATA", Path.home())) / "SilenceCut-Manual" / "dictionary.yml"
    if path.exists() or legacy.exists():
        return
    try:
        with path.open("xb") as stream:
            stream.write("原文\t文字色\tサイズ増減\tマスク\t伏字\r\n".encode("utf-8-sig"))
    except FileExistsError:
        pass


if __name__ == "__main__":
    try:
        update(Path(sys.argv[1]))
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
