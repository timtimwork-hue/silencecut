"""字幕用のフォントをプロジェクトの範囲で管理する。OS へのインストールは行わない。"""

import hashlib
import re
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

import yaml
from PySide6.QtCore import QByteArray
from PySide6.QtGui import QFontDatabase, QRawFont

EXTENSIONS = {".ttf", ".otf", ".ttc", ".otc"}
DEMO_HASH = "3cfdb98a13571ede17fcc769f5093a97c38b80a7b9b2ab754a26b4d822092b3b"


def system_font(family="Yu Gothic UI", style="Regular"):
    return dict(source="system", family=family, style=style)


def validate(font):
    if not isinstance(font, dict) or not all(
        isinstance(font.get(k), str) and font[k].strip() for k in ("family", "style")
    ):
        raise ValueError("字幕フォントの名前と書体を確認してください。")
    if font.get("source") == "system" and set(font) == {"source", "family", "style"}:
        return
    if font.get("source") != "project" or set(font) != {"source", "family", "style", "file", "sha256"}:
        raise ValueError("字幕フォントの参照が不正です。")
    name = font["file"]
    if (
        not isinstance(name, str)
        or not isinstance(font["sha256"], str)
        or not re.fullmatch("[0-9a-f]{64}", font["sha256"])
    ):
        raise ValueError("字幕フォントの識別情報が不正です。")
    parts = name.split("/")
    if (
        len(parts) < 2
        or parts[0] != "fonts"
        or "\\" in name
        or ":" in name
        or "\0" in name
        or any(part in ("", ".", "..") or part != part.rstrip(". ") for part in parts)
        or PureWindowsPath(name).drive
        or PurePosixPath(name).suffix.lower() not in EXTENSIONS
    ):
        raise ValueError("フォントのパスはプロジェクトの fonts/ 配下を指定してください。")


def location(folder, font):
    validate(font)
    base = Path(folder).resolve()
    path = base / font["file"]
    if not path.resolve().is_relative_to(base / "fonts") or (base / "fonts").resolve() != base / "fonts":
        raise ValueError("プロジェクトの fonts/ の外を参照しています。")
    return path


def used(project):
    unique = {}
    for s in project["sequences"]:
        for c in s["clips"]:
            for key in ("caption", "portrait"):
                if key not in c:
                    continue
                f = c[key]["font"]
                validate(f)
                key = (f["source"], f["family"], f["style"], f.get("file", ""), f.get("sha256", ""))
                unique[key] = f
    return [
        {k: unique[key][k] for k in ("source", "family", "style", "file", "sha256") if k in unique[key]}
        for key in sorted(unique)
    ]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_used(folder, project, bank=None):
    """既存ファイルを置換しない。別名保存でも使用中のフォントだけを複製する。"""
    directory = Path(folder).resolve() / "fonts"
    if directory.resolve() != directory:
        raise ValueError("fonts にはプロジェクト内の通常のフォルダを使ってください。")
    directory.mkdir(exist_ok=True)
    for font in used(project):
        if font["source"] == "system":
            continue
        target = location(folder, font)
        sha = font["sha256"]
        if sha == DEMO_HASH:
            root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
            notice = "ZenMaruGothic-OFL.txt"
            if not (directory / notice).exists():
                data = (root / notice).read_bytes()
                with (directory / notice).open("xb") as license_file:
                    license_file.write(data)
        if target.exists():
            if digest(target.read_bytes()) != sha:
                raise ValueError(
                    f"{font['file']} は別の内容です。元のフォントを戻すか字幕の書体を選び直してください。"
                )
            continue
        if not bank or sha not in bank.data:
            raise ValueError(f"{font['file']} がありません。字幕の編集画面から読み込んでください。")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as out:
            out.write(bank.data[sha])


class FontBank:
    def __init__(self):
        self.system = sorted(
            (name for name in QFontDatabase.families() if not name.startswith("@")), key=str.casefold
        )
        self.system_styles = {name: QFontDatabase.styles(name) for name in self.system}
        self.handles = {}
        self.data = {}
        self.faces = []
        self.folder = None

    def clear(self):
        for handle in self.handles.values():
            QFontDatabase.removeApplicationFont(handle)
        self.handles.clear()
        self.data.clear()
        self.faces.clear()
        self.folder = None

    def register(self, path, expected=None):
        path = Path(path).resolve()
        if path.suffix.lower() not in EXTENSIONS or not path.is_file():
            raise ValueError(f"フォントが見つかりません。{path.name}")
        data = path.read_bytes()
        sha = digest(data)
        if expected and expected != sha:
            raise ValueError(f"フォントの内容が記録と異なります。{path.name}")
        if sha in self.handles:
            return [f for f in self.faces if f["sha256"] == sha]
        if self.folder and path.is_relative_to(self.folder / "fonts"):
            rel = path.relative_to(self.folder).as_posix()
        else:
            stem = path.stem.removesuffix("-" + sha[:12])
            rel = f"fonts/{stem}-{sha[:12]}{path.suffix.lower()}"
        handle = QFontDatabase.addApplicationFontFromData(QByteArray(data))
        if handle < 0:
            raise ValueError(f"フォントを読み取れません。{path.name}")
        try:
            faces = []
            for family in dict.fromkeys(QFontDatabase.applicationFontFamilies(handle)):
                # Windows の既存の同名ファミリーの別ウェイトを選ばない。
                for style in QFontDatabase.styles(family):
                    raw = QRawFont.fromFont(QFontDatabase.font(family, style, 12))
                    header = bytes(raw.fontTable("head"))
                    if not header or header not in data:
                        continue
                    face = dict(source="project", family=family, style=style, file=rel, sha256=sha)
                    validate(face)
                    faces.append(face)
            if not faces:
                raise ValueError(f"使用できる書体を識別できません。{path.name}")
        except Exception:
            QFontDatabase.removeApplicationFont(handle)
            raise
        self.handles[sha] = handle
        self.data[sha] = data
        self.faces.extend(faces)
        return faces

    def scan(self, directory):
        directory = Path(directory)
        found, errors = [], []
        if directory.is_dir():
            for path in sorted(directory.rglob("*")):
                if path.suffix.lower() not in EXTENSIONS or not path.is_file():
                    continue
                if not path.resolve().is_relative_to(directory.resolve()):
                    continue
                try:
                    found.extend(self.register(path))
                except (OSError, ValueError) as exc:
                    errors.append(str(exc))
        return found, errors

    def read_list(self, manifest):
        """他のプロジェクトの素材一覧からフォントだけを取り込む。"""
        path = Path(manifest)
        doc = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
        if not isinstance(doc, dict) or not isinstance(doc.get("fonts"), list):
            raise ValueError("この素材一覧には fonts 欄がありません。")
        found = []
        for f in doc["fonts"]:
            validate(f)
            if f["source"] == "system":
                if self.available(f):
                    found.append(f)
                continue
            faces = self.register(location(path.parent, f), f["sha256"])
            match = next((item for item in faces if self.same_face(item, f)), None)
            if not match:
                raise ValueError(f"{f['family']} を識別できません。")
            found.append(match)
        return found

    @staticmethod
    def same_face(a, b):
        return all(a.get(k) == b.get(k) for k in ("family", "style", "source", "sha256"))

    def available(self, f):
        if f["source"] == "system":
            return f["style"] in self.system_styles.get(f["family"], [])
        return any(self.same_face(face, f) for face in self.faces)

    def missing(self, project):
        return [f for f in used(project) if not self.available(f)]

    def load_project(self, folder, project):
        self.clear()
        if not folder:
            return []
        self.folder = Path(folder).resolve()
        directory = self.folder / "fonts"
        if directory.resolve() != directory:
            return ["fonts はプロジェクト直下の通常のフォルダを使用してください。"]
        errors = []
        for f in used(project):
            if f["source"] != "project":
                continue
            try:
                self.register(location(self.folder, f), f["sha256"])
            except (OSError, ValueError) as exc:
                errors.append(str(exc))
        _, extra = self.scan(directory)
        return errors + extra
