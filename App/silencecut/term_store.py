"""字幕再編専用の外部辞書。既存のファイルを読み取るだけで、作成や更新はしない。"""

import os
from pathlib import Path

from . import asr, local_files, subtitle_files


def destination(folder):
    return (Path(folder) if folder else local_files.HOME / "辞書") / "dictionary.tsv"


def busy(path):
    return ValueError(f"辞書を使用中のため、読み込みを中止しました。\n{path.name}\n"
                      "編集中の内容を保存してファイルを閉じ、もう一度実行してください。")


def read_bytes(path):
    """Windows では読み取りの間だけ共有を拒否し、編集中の内容を取り込まない。"""
    if (path.with_name("~$" + path.name).exists() or
            path.with_name(".~lock." + path.name + "#").exists()):
        raise busy(path)
    if os.name != "nt":
        return path.read_bytes()
    import ctypes
    import msvcrt
    from ctypes import wintypes as wt
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = (wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE)
    open_file.restype = wt.HANDLE
    handle = open_file(str(path), 0x80000000, 0, None, 3, 0x80, None)  # GENERIC_READ, OPEN_EXISTING
    if handle == wt.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except Exception:
        kernel.CloseHandle(wt.HANDLE(handle))
        raise
    with os.fdopen(fd, "rb") as stream:
        return stream.read()


def load(folder):
    # 作品専用があれば共通辞書と混ぜない。使用中のときも別の辞書に切り替えない。
    common = destination(None)
    paths = [common, asr.DATA / "dictionary.yml"]
    if folder:
        paths[:0] = [destination(folder), Path(folder) / "dictionary.yml"]
    for path in paths:
        try:
            return path, entries(path, read_bytes(path))
        except FileNotFoundError:
            continue
        except OSError as exc:
            if getattr(exc, "winerror", None) in (32, 33):
                raise busy(path) from exc
            raise ValueError(f"辞書を開けませんでした。\n{path}\n{exc}") from exc
    raise ValueError("字幕辞書が見つかりません。適用済みの書式と伏字は変更しません。\n"
                     f"共通辞書を次の場所に置いてください。\n{common}\n"
                     "作品専用の辞書は project.json と同じ場所に dictionary.tsv として置けます。")


def entries(path, data):
    try:
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = data.decode("utf-16")  # Excel の「Unicode テキスト」
        elif data.startswith(b"\xef\xbb\xbf"):
            text = data.decode("utf-8-sig")
        else:
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                text = data.decode("cp932")  # 日本語版 Excel の「テキスト（タブ区切り）」
    except UnicodeDecodeError as exc:
        raise ValueError(f"辞書を UTF-8 のタブ区切りで保存し直してください。\n{path}") from exc
    return subtitle_files.terms(text) if path.suffix == ".yml" else subtitle_files.read_tsv(text)


