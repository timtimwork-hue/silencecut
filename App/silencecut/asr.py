"""ローカルファイルの照合と、素材の原本に対するオフライン認識。"""

import hashlib
import json
import sys
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol

from . import asr_setup, media, storage, external, local_files
from . import model as m
from .asr_models import MODELS

ENGINE = {"faster-whisper": "1.2.1", "ctranslate2": "4.6.2"}
DATA = external.DATA
PACKAGES = DATA / "asr-1.2.1-py313"
DEFAULT_MODELS = local_files.HOME / "models"
CACHE = DATA / "cache" / "asr"
WORKER = Path(__file__).with_name("asr_worker.py")


class Recognizer(Protocol):
    def __call__(self, pcm: Path, model: Path, settings: dict, job: media.Job) -> list[dict]: ...


class Proofreader(Protocol):
    def suggest(self, text: str, terms: list[dict]) -> list[dict]: ...


def command(arg, packages=PACKAGES):
    if getattr(sys, "frozen", False) or not (packages / "faster_whisper").is_dir():
        raise RuntimeError("「導入手順」で必要なファイルを揃えてから「導入・照合」を押してください。")
    python = Path(sys.executable).with_name("python.exe") if asr_setup.EMBEDDED else sys.executable
    return [str(python), "-I", "-B", "-X", "utf8", WORKER, packages, arg]


def install_engine(job):
    def verify(path):
        job.progress(99, "認識エンジンを確認中")
        if job.run(command("--check", path))[0].strip() != b"OK":
            raise RuntimeError("認識エンジンを確認できません。")

    asr_setup.install(PACKAGES, job, verify)


def gpu(job):
    return job.run(command("--probe"))[0].strip() == b"cuda"


def model_id(name):
    return "Systran/faster-whisper-" + name


def verify_model(folder, name, job):
    for file, (size, sha) in MODELS[name]["files"].items():
        path = folder / name / file
        if not path.is_file() or path.stat().st_size != size or media.digest(path, job) != sha:
            raise ValueError(
                f"モデルが見つからないか、内容が異なります。手順に沿って保存してください。\n{path}"
            )
    return folder / name


def local(pcm, model, settings, job):
    request = pcm.parent / "request.json"
    req = dict(settings, versions=list(ENGINE.values()), model=str(model.resolve()), input=str(pcm))
    request.write_text(json.dumps(req), encoding="utf-8")
    rows = []
    with (pcm.parent / "stderr").open("w+b") as err, job.start(command(request), err) as proc:
        try:
            for line in proc.stdout:
                job.check()
                row = json.loads(line)
                rows.append(row)
                n = row.get("end") or 0
                job.progress(
                    min(99, int(n * 6400000 / max(1, pcm.stat().st_size))), f"日本語を認識中　{n:.1f} 秒"
                )
            proc.wait()
            job.check()
            if proc.returncode:
                err.seek(0)
                raise RuntimeError(
                    "認識ワーカーが停止しました。\n" + err.read().decode("utf-8", "replace")[-550:]
                )
        finally:
            if proc.poll() is None:
                proc.kill()
    return rows


def selection(s, track):
    clips = sorted((c for c in s["clips"] if c["track"] == track), key=lambda c: c["at"])
    if not track.startswith("A") or not clips:
        raise ValueError("会話を収録した音声トラックを選んでください。")
    return dict.fromkeys((c["asset"], c["audio"]) for c in clips)


def identity(header):
    return hashlib.sha256(json.dumps(header, sort_keys=True).encode()).hexdigest()


def to_source(rows, delay):
    for seg in rows:
        for item in [seg, *seg["words"]]:
            for key in ("start", "end"):
                val = item.get(key)
                item[key] = None if val is None else round(Fraction(str(val)) * m.SR) + delay
        for word in seg["words"]:
            word.setdefault("confidence", None)
    return rows


def recognize(
    p,
    root,
    track,
    folder,
    job,
    *,
    name="small",
    device="cpu",
    channel=None,
    hints="",
    backend: Recognizer = local,
    cache=CACHE,
):
    """No changes to the project. The UI commits a complete batch in one history step."""
    sources = selection(m.active(p), track)
    settings = dict(
        language="ja",
        word_timestamps=True,
        vad_filter=False,
        beam_size=5,
        condition_on_previous_text=False,
        channel=channel,
        device=device,
        compute_type="int8" if device == "cpu" else "float16",
        hints=hints,
    )
    documents, checked = {}, None
    for i, (key, ordinal) in enumerate(sources):
        job.check()
        asset = p["assets"][key]
        audio = asset["audio"][ordinal]
        job.progress(0, f"{i + 1}/{len(sources)}　原本を照合　{asset['file']}")
        source = media.filepath(root, asset)
        if media.digest(source, job) != asset["sha256"]:
            raise ValueError("原本が変更されています。再リンクしてください。")
        if channel is not None and not 0 <= channel < audio["channels"]:
            raise ValueError("指定したチャンネルがない素材があります。")
        header = dict(
            schema=1,
            sha256=asset["sha256"],
            stream=audio["index"],
            delay=audio["delay"],
            time_base="1/48000",
            origin="source",
            engine=ENGINE,
            model=model_id(name),
            revision=MODELS[name]["sha"],
            settings=settings,
        )
        digest = identity(header)
        path = cache / (digest + ".json")
        doc_key = identity(dict(header, asset_id=key))
        doc = p.get("transcripts", {}).get(doc_key)
        if doc is None and path.exists():
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                doc = None
        if (
            not isinstance(doc, dict)
            or any(doc.get(k) != v for k, v in header.items())
            or "segments" not in doc
        ):
            if checked is None:
                job.progress(0, "モデルを照合中")
                checked = verify_model(folder, name, job)
            with TemporaryDirectory(prefix="sc-asr-") as tmp:
                pcm = Path(tmp) / "voice.f32"
                job.progress(0, "原本の会話音声をデコード中")
                pan = [] if channel is None else ["-af", f"pan=mono|c0=c{channel}"]
                job.run(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-nostdin",
                        "-protocol_whitelist",
                        "file",
                        "-i",
                        source,
                        "-map",
                        f"0:{audio['index']}",
                        "-vn",
                        "-sn",
                        "-dn",
                        *pan,
                        "-ac",
                        "1",
                        "-ar",
                        "16000",
                        "-f",
                        "f32le",
                        pcm,
                    ]
                )
                rows = backend(pcm, checked, settings, job)
                job.check()
                doc = dict(
                    header, asset_id=key, ordinal=ordinal, segments=to_source(rows, audio["delay"])
                )
                cache.mkdir(exist_ok=True, parents=True)
                storage.atomic(path, json.dumps(doc, ensure_ascii=False, allow_nan=False))
        documents[doc_key] = dict(doc, asset_id=key, ordinal=ordinal)
    job.check()
    return documents
