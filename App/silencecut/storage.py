import hashlib
import json
from copy import deepcopy
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import yaml

from . import clip_masks, fonts
from .media import digest, filepath, files, ensure_input
from .model import active, check

IGNORE = """# SilenceCut
*
!.gitignore
!project.json
!assets.yml
"""


def used(p):
    return {c["asset"] for s in p["sequences"] for c in s["clips"] if not c["track"].startswith("T")}


def manifest(p):
    rows = []
    for a in sorted((p["assets"][k] for k in used(p)), key=lambda a: a["file"]):
        row = dict(file=a["file"], source_url=a["source_url"])
        if a["video"] and not a.get("still"):
            row["color"] = {
                k: a["color"][k]
                for k in ("primaries", "transfer", "matrix", "range", "bit_depth", "palette")
            }
        rows.append(row)
    doc = dict(assets=rows)
    if faces := fonts.used(p):
        doc["fonts"] = faces
    return yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=2048)


def atomic(path, raw):
    payload = raw.encode("utf-8")
    if path.is_file() and path.read_bytes() == payload:
        return
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(payload)
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def save(folder, p, root, bank=None):
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    clip_masks.validate_pool(p)
    for s in p["sequences"]:
        check(s, p["assets"])
    paths = [p["assets"][k]["file"] for k in used(p)]
    if len(set(paths)) != len(paths):
        raise ValueError("同じ相対パスに異なる版の素材があります。原本を別名で復元してください。")
    public = p
    if "transcripts" in p:
        public = deepcopy(p)
        private = dict(schema=1, transcripts=public.pop("transcripts"), titles=[])
        for seq in public["sequences"]:
            for clip in seq["clips"]:
                if "speech" in clip:
                    private["titles"].append(clip["caption"].pop("text"))
                    if "portrait" in clip:
                        clip["portrait"].pop("text")
        raw = json.dumps(private, sort_keys=True, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
        key = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        directory = folder / "transcripts"
        directory.mkdir(exist_ok=True)
        if not (directory / ".gitignore").exists():
            atomic(directory / ".gitignore", "*\n")
        atomic(directory / (key + ".json"), raw)
        public["private_transcript"] = key
    data = json.dumps(public, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"
    yml = manifest(p)
    fonts.write_used(folder, p, bank)
    target = folder / "project.json"
    prev = target.read_text(encoding="utf-8") if target.exists() else None
    if not (folder / ".gitignore").exists() and not target.exists():
        atomic(folder / ".gitignore", IGNORE)
    atomic(target, data)
    try:
        atomic(folder / "assets.yml", yml)
    except Exception:
        if prev is not None:
            atomic(target, prev)
        else:
            target.unlink(missing_ok=True)
        raise
    if root:
        atomic(
            folder / ".silencecut-local.json",
            json.dumps(dict(root=str(Path(root).resolve())), ensure_ascii=False) + "\n",
        )


def load(folder, notices=None):
    p = json.loads((Path(folder) / "project.json").read_text(encoding="utf-8"))
    if p.get("version") not in (1, 2, 3, 4, 5, 6, 7):
        raise ValueError("対応していないプロジェクトの版です。")
    clip_masks.validate_pool(p)
    if "private_transcript" in p:
        key = p.pop("private_transcript")
        if not isinstance(key, str) or len(key) != 64 or any(x not in "0123456789abcdef" for x in key):
            raise ValueError("認識原文の参照が不正です。")
        raw = (Path(folder) / "transcripts" / (key + ".json")).read_bytes()
        if hashlib.sha256(raw).hexdigest() != key:
            raise ValueError("認識原文の照合に失敗しました。transcripts フォルダを復元してください。")
        private = json.loads(raw)
        if private.get("schema") != 1:
            raise ValueError("認識原文の版に対応していません。")
        p["transcripts"] = private["transcripts"]
        titles = iter(private["titles"])
        for seq in p["sequences"]:
            for clip in seq["clips"]:
                if "speech" in clip:
                    text = next(titles)
                    clip["caption"]["text"] = text
                    if "portrait" in clip:
                        clip["portrait"]["text"] = text
    if p.get("export"):
        from .render import presets, validate

        if len(p["export"]) != len(presets()):
            raise ValueError("プリセットの数が一致しません。")
        for i, spec in enumerate(p["export"]):
            if spec["codec"] == "ProRes 422 HQ":
                spec.update(codec="FFV1", audio="PCM 24")
                p["checked"] = [idx for idx in p.get("checked", [0]) if idx != i]
                if notices is not None:
                    notices.append(f"「{spec['name']}」を ProRes から FFV1（MKV）に変更しました。書き出し前に形式を確認してください。")
            validate(spec)
    if not all(type(index) is int and 0 <= index < len(p["export"]) for index in p.get("checked", [])):
        raise ValueError("書き出しプリセットを読み込めません。")
    active(p)
    for s in p["sequences"]:
        check(s, p["assets"])
    for a in p["assets"].values():
        filepath(folder, a, inspect_file=False)
    return p


def verify(root, p, job, keys=None, relocate=False):
    """一致する相対パスを優先。同名の別内容を自動で採用しない。"""
    keys = list(used(p) if keys is None else keys)
    unmatched, changes, seen = [], {}, {}
    for i, key in enumerate(sorted(keys)):
        a = p["assets"][key]
        path = filepath(root, a, inspect_file=False)
        job.progress(round(100 * i / max(len(keys), 1)), "原本照合　" + a["file"])
        if path.is_file():
            seen[path] = digest(path, job)
        if seen.get(path) != a["sha256"]:
            unmatched.append(key)
        else:
            ensure_input(path, job)
    if relocate and unmatched:
        by_hash = {}
        for path in files(root):
            sha = seen[path] if path in seen else digest(path, job)
            by_hash.setdefault(sha, []).append(path)
        for key in list(unmatched):
            paths = by_hash.get(p["assets"][key]["sha256"], [])
            if len(paths) == 1:
                ensure_input(paths[0], job)
                changes[key] = paths[0].relative_to(Path(root).resolve()).as_posix()
                unmatched.remove(key)
    return changes, unmatched
