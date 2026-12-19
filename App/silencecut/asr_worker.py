"""Standalone local child. No GUI imports, URLs, authentication or model lookup."""

import ctypes
import json
import os
import sys
from pathlib import Path


def cuda_ok(ct):
    if not ct.get_cuda_device_count():
        return False
    if os.name == "nt":
        ctypes.WinDLL("cublas64_12.dll")
        ctypes.WinDLL("cudnn64_9.dll")
    return "float16" in ct.get_supported_compute_types("cuda", 0)


def run(packages, request):
    os.environ.update(
        HF_HUB_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        DO_NOT_TRACK="1",
        HF_HUB_DISABLE_PROGRESS_BARS="1",
        TRANSFORMERS_OFFLINE="1",
    )
    sys.path.insert(0, packages)
    import ctranslate2 as ct

    if request == "--probe":
        try:
            print("cuda" if cuda_ok(ct) else "cpu")
        except Exception:
            print("cpu")
        return

    import faster_whisper as fw
    import numpy as np

    if request == "--check":
        if fw.__version__ != "1.2.1" or ct.__version__ != "4.6.2":
            raise RuntimeError("音声認識ライブラリのバージョンが一致しません。")
        print("OK")
        return

    req = json.loads(Path(request).read_text(encoding="utf-8"))
    if [fw.__version__, ct.__version__] != req["versions"]:
        raise RuntimeError("音声認識ライブラリのバージョンが一致しません。")
    device = req["device"]
    if device == "cuda" and not cuda_ok(ct):
        raise RuntimeError("CUDA を使用できません。CPU を選択してください。")
    samples = Path(req["input"])
    if not samples.stat().st_size:
        return
    pcm = np.memmap(samples, dtype="<f4", mode="r")
    if not pcm.any():
        return
    model = fw.WhisperModel(
        req["model"],
        device=device,
        compute_type=req["compute_type"],
        local_files_only=True,
        cpu_threads=min(6, max(1, (os.cpu_count() or 2) // 2)),
    )
    segments, _ = model.transcribe(
        pcm,
        language="ja",
        word_timestamps=True,
        vad_filter=False,
        condition_on_previous_text=False,
        beam_size=5,
        hotwords=req["hints"] or None,
    )
    for i, seg in enumerate(segments):
        words = [
            dict(id=f"{i}.{j}", text=w.word, start=w.start, end=w.end, confidence=w.probability)
            for j, w in enumerate(seg.words or [])
        ]
        record = dict(id=str(i), text=seg.text, start=seg.start, end=seg.end, words=words)
        print(json.dumps(record, ensure_ascii=False, allow_nan=False), flush=True)


if __name__ == "__main__":
    run(*sys.argv[1:])
