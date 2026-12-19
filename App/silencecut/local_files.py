"""The manual edition reads only named local archives. Nothing is fetched here."""
import hashlib
import os
from pathlib import Path

HOME = Path(__file__).resolve().parents[2]


def locate(name):
    if not name or Path(name).name != name or ":" in name:
        raise ValueError("不正なファイル名です。")
    for folder in (HOME / "downloads", Path(os.environ.get("USERPROFILE", Path.home())) / "Downloads"):
        path = (folder / name).resolve()
        if not str(path).startswith("\\\\") and path.is_file():
            return path
    return None


def required(items, *, limit=None):
    paths = [locate(x["url"].rsplit("/", 1)[-1]) for x in items]
    missing = [x["url"].rsplit("/", 1)[-1] for x, p in zip(items, paths) if not p]
    if missing:
        suffix = f"\nほか {len(missing) - limit} 件" if limit and len(missing) > limit else ""
        raise FileNotFoundError(
            f"Install.html のリンクから次のファイルを保存してください。\n保存先　{HOME / 'downloads'}\n"
            + "\n".join(missing[:limit]) + suffix
        )
    return paths


def verify(stream, item, check=lambda: None):
    h = hashlib.sha256()
    while chunk := stream.read(1024 * 1024):
        check()
        h.update(chunk)
    if h.hexdigest() != item["sha256"] or stream.tell() != item.get("size", stream.tell()):
        raise ValueError(f"SHA-256 が一致しません。入手元と内容を確認してください。\n{stream.name}")
    stream.seek(0)
