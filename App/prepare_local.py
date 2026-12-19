"""Local setup tasks for the AI installation guide. No built-in network client."""
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import zipfile

from silencecut import asr, asr_setup, external, local_files, media

HOME = local_files.HOME
BUILD = "ffmpeg-9.1-essentials_build"
ZIP = BUILD + ".zip"
FF = {
    "url": "https://github.com/GyanD/codexffmpeg/releases/download/9.1/" + ZIP,
    "fallback": "https://www.gyan.dev/ffmpeg/builds/packages/" + ZIP,
    "size": 119467219,
    "sha256": "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd",
}
BINARIES = {
    "ffmpeg": "ed8f66cb877087a96f5bbb40a2944f0e764f2ad8870d5cb647360d912e62bc07",
    "ffprobe": "df0199f606faa88e9ad192732a7c3987acfb647663534c297772e17730611a08",
}


def local_target(relative):
    path = HOME / relative
    if path.resolve() != path or not path.is_relative_to(HOME):
        raise ValueError(f"本体フォルダ内の通常のパスを指定してください。{path}")
    return path


def checked_bin(directory):
    pair = directory / "bin"
    if pair.resolve() != pair or external.identity(pair) != BINARIES:
        raise ValueError(f"確認済みの FFmpeg 9.1 と一致しません。既存のフォルダは変更しません。{pair}")
    return pair


def requirements(model):
    """Report exact URLs for absent files. Existing mismatches always stop setup."""
    missing = []

    def need(item, relative, downloads=True):
        dest = local_target(relative)
        found = local_files.locate(dest.name) if downloads else dest if dest.is_file() else None
        if found:
            with found.open("rb") as stream:
                local_files.verify(stream, item)
        elif dest.exists():
            raise ValueError(f"保存先を確認してください。{dest}")
        else:
            missing.append(dict(item, destination=str(dest)))

    if problem := external.restore():
        raise ValueError(problem)
    if not external.SETTINGS.exists():
        folder = local_target(BUILD)
        if folder.exists():
            checked_bin(folder)
        else:
            need(FF, Path("downloads") / ZIP)

    if model:
        if not asr.PACKAGES.exists():
            for item in json.loads(asr_setup.LOCK.read_text("utf8")):
                need(item, Path("downloads") / item["url"].rsplit("/", 1)[-1])
        meta = asr.MODELS[model]
        for file, (size, sha) in meta["files"].items():
            url = f"https://huggingface.co/{asr.model_id(model)}/resolve/{meta['sha']}/{file}?download=true"
            need(dict(url=url, size=size, sha256=sha), Path("models") / model / file, False)
    return missing


def configure():
    if external.SETTINGS.exists():
        if problem := external.restore():
            raise ValueError(problem)
        return external.inspect(Path(external.binary("ffmpeg")).parent)
    target = local_target(BUILD)
    if not target.exists():
        path = local_files.locate(ZIP)
        if not path:
            raise FileNotFoundError(ZIP)
        with path.open("rb") as stream, TemporaryDirectory(dir=HOME) as tmp:
            local_files.verify(stream, FF)
            with zipfile.ZipFile(stream) as archive:
                for name in archive.namelist():
                    if not (Path(tmp) / name).resolve().is_relative_to(Path(tmp) / BUILD):
                        raise ValueError("FFmpeg ZIP の展開先が不正です。")
                archive.extractall(tmp)
            checked_bin(Path(tmp) / BUILD)
            (Path(tmp) / BUILD).rename(target)
    info = external.inspect(checked_bin(target))
    if info["sha256"] != BINARIES:
        raise ValueError("実行ファイルが変更されています。")
    # A manual selection made in another window takes priority.
    external.DATA.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=external.DATA) as tmp:
        record = Path(tmp) / "ffmpeg.json"
        record.write_text(json.dumps(info, ensure_ascii=False), "utf8")
        record.rename(external.SETTINGS)  # Windows refuses an existing destination.
    if problem := external.restore():
        raise ValueError(problem)
    return info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--captions", choices=sorted(asr.MODELS))
    args = parser.parse_args()
    runtime = HOME / "App/Runtime"
    if Path(sys.executable).resolve().parent != runtime or not (runtime / "SilenceCut.manual").is_file():
        raise RuntimeError("setup.bat の成功後、App\\Runtime\\python.exe で実行してください。")
    missing = requirements(args.captions)
    if args.plan or missing:
        print(json.dumps(dict(missing=missing), ensure_ascii=False, indent=2))
        return 0 if args.plan else 2
    info = configure()
    if args.captions:
        job = media.Job()
        asr.verify_model(asr.DEFAULT_MODELS, args.captions, job)
        asr.install_engine(job)
    print(json.dumps(dict(status="ready", ffmpeg=info["version"], bin=info["path"],
                          captions=args.captions, launcher=str(HOME / "SilenceCut.bat")),
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
