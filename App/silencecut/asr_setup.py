"""User-supplied pinned wheels for the embedded Windows x64 Python 3.13 runtime."""

import hashlib
import json
import os
import sys
import zipfile
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from . import local_files

LOCK = Path(__file__).with_name("asr-win-py313.json")
EMBEDDED = sys.version_info[:2] == (3, 13) and (Path(sys.executable).parent / "python313._pth").is_file()


def extract(file, root, job):
    # These particular wheels install in site-packages without scripts, postinstall or .pth processing.
    with zipfile.ZipFile(file) as archive:
        for item in archive.infolist():
            job.check()
            name = item.filename
            p = PurePosixPath(name)
            if (
                not p.parts
                or p.is_absolute()
                or ".." in p.parts
                or ":" in name
                or "\\" in name
                or (item.external_attr >> 16) & 0o170000 == 0o120000
            ):
                raise ValueError("認識エンジンのアーカイブ内のパスが不正です。")
            if item.is_dir() or p.suffix.lower() in (".exe", ".pth"):
                # No Windows console-script helpers or site initialization in the isolated worker.
                continue
            if p.parts[0].endswith(".data"):
                if p.parts[1] in ("scripts", "data") and p.parts[0].startswith("sympy-"):
                    # isympy and its man page are not imported by the worker.
                    continue
                if p.parts[1] not in ("purelib", "platlib"):
                    raise ValueError("未対応の wheel 配置です。")
                p = PurePosixPath(*p.parts[2:])
            out = root.joinpath(*p.parts)
            out.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(item) as source, out.open("xb") as dest:
                while chunk := source.read(1024 * 1024):
                    job.check()
                    dest.write(chunk)


def install(target, job, verify):
    if not EMBEDDED:
        raise RuntimeError("setup.bat で手動導入版を準備してから実行してください。")
    data = LOCK.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    files = json.loads(data)
    mark = target / "requirements.sha256"
    if target.exists():
        if mark.is_file() and mark.read_text(encoding="ascii") == digest:
            verify(target)
            return
        raise ValueError(
            f"既存のフォルダを保護しました。内容を確認し、別の場所に退避してください。\n{target}"
        )
    target.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=target.parent) as tmp:
        root = Path(tmp) / "packages"
        paths = local_files.required(files, limit=5)
        for i, (item, path) in enumerate(zip(files, paths)):
            job.check()
            job.progress(i * 100 // len(files), f"認識エンジン {i + 1}/{len(files)}　{path.name.split('-')[0]}")
            with path.open("rb") as source:
                local_files.verify(source, item, job.check)
                extract(source, root, job)
        verify(root)
        job.check()
        (root / mark.name).write_text(digest, encoding="ascii")
        os.rename(root, target)
