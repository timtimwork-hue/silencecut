"""日本語認識、原文選択、字幕の手直し。"""

from copy import deepcopy
from pathlib import Path

import yaml
from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHeaderView,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QWidget,
)

from . import asr, external, captions, storage
from . import model as m
from . import subtitle_files as files
from . import transcript as tr
from .playback import LiveMonitor
from .widgets import Worker, box, button, error, label, spin

YES, NO = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No


def dictionary(owner):
    return (owner.folder or asr.DATA) / "dictionary.yml"


def read_dictionary(owner):
    path = dictionary(owner)
    if not path.is_file():
        path = asr.DATA / "dictionary.yml"
    return path.read_text(encoding="utf-8-sig") if path.is_file() else "terms: []\n"


class Generate(QDialog):
    """モデルの照合と認識は独立。編集中のスナップショットと一致するときだけ反映。"""

    def __init__(self, owner):
        super().__init__(owner)
        self.owner, self.worker, self.probe = owner, None, None
        self.setWindowTitle("自動字幕を生成")
        self.resize(610, 435)
        self.prefs = QSettings(str(asr.DATA / "captions.ini"), QSettings.Format.IniFormat)
        self.path = QLineEdit(str(self.prefs.value("models", str(asr.DEFAULT_MODELS))))
        self.path.setCursorPosition(0)
        self.path.setToolTip(self.path.text())
        self.path.textChanged.connect(self.path.setToolTip)
        self.track, self.channel, self.target = QComboBox(), QComboBox(), QComboBox()
        self.target.addItem("自動配置　T1 → T2 → T3", None)
        for k in captions.LANES:
            self.target.addItem(k + " のみ", k)
        self.model, self.device = QComboBox(), QComboBox()
        self.model.addItem("small　軽量 ・ 486 MB", "small")
        self.model.addItem("large-v3　高精度 ・ 3.09 GB", "large-v3")
        self.device.addItem("CPU ・ int8", "cpu")
        self.status = label("認識はこのPC内で行います。", "hint")
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(42)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.form = QWidget()
        form = QFormLayout(self.form)
        form.setSpacing(11)
        form.addRow("会話の音声", box((self.track, 1), (self.channel, 1)))
        form.addRow("字幕レーン", self.target)
        form.addRow("日本語モデル", box((self.model, 3), (self.device, 2)))
        form.addRow("モデル保存先", box((self.path, 1), button("参照…", self.browse)))
        form.addRow(
            "",
            box(
                label("Systran  /  Hugging Face  /  MIT", "hint"),
                1,
                button("導入手順", lambda: external.guide("captions")),
                button("導入・照合", self.prepare),
            ),
        )
        self.start_button = button("自動字幕を生成", self.generate, "primary")
        self.cancel = button("閉じる", self.reject)
        self.review = button("原文・カットを開く", self.open_transcript)
        self.review.setEnabled(False)
        self.setLayout(
            box(
                label("日本語の自動字幕", "title"),
                label("選んだトラックの原本を認識します。映像と音声の長さは変わりません。", "hint"),
                self.form,
                label(
                    "手動字幕と手直し済みの字幕は保持します。再生成では未修正の自動字幕を更新します。",
                    "hint",
                ),
                self.progress,
                self.status,
                1,
                box(self.review, 1, self.cancel, self.start_button),
                vertical=True,
                margin=16,
                space=9,
            )
        )
        for k in sorted(owner.s["tracks"]):
            if k.startswith("A") and any(c["track"] == k for c in owner.s["clips"]):
                self.track.addItem(k)
        self.track.currentIndexChanged.connect(self.channels)
        self.channels()
        self.review.setEnabled(bool(owner.s.get("speech")))
        if not (asr.PACKAGES / "faster_whisper").is_dir():
            self.status.setText("初回は「導入手順」で必要なファイルを揃えてから、「導入・照合」を押してください。")
        else:
            self.probe = Worker(asr.gpu, self)
            self.probe.finished.connect(self.probed)
            self.probe.start()

    def probed(self):
        if self.probe and self.probe.value:
            self.device.addItem("GPU ・ CUDA FP16", "cuda")

    def channels(self):
        self.channel.clear()
        self.channel.addItem("全チャンネルをモノラル化", None)
        p = self.owner.p
        try:
            sources = asr.selection(m.active(p), self.track.currentText())
        except ValueError:
            return
        count = min(p["assets"][k]["audio"][n]["channels"] for k, n in sources)
        for i in range(count):
            self.channel.addItem(f"チャンネル {i + 1} のみ", i)

    def browse(self):
        path = QFileDialog.getExistingDirectory(self, "モデルの保存先", self.path.text())
        if path:
            self.path.setText(path)

    def folder(self):
        folder = Path(self.path.text().strip())
        if not folder.is_absolute() or str(folder).startswith("\\\\"):
            raise ValueError("PC内の保存先をフルパスで指定してください。")
        self.prefs.setValue("models", str(folder))
        return folder

    def prepare(self):
        try:
            name, folder = self.model.currentData(), self.folder()

            def install(job):
                job.progress(0, "認識モデルのファイルを照合中")
                asr.verify_model(folder, name, job)
                asr.install_engine(job)

            self.launch(install, None)
        except Exception as exc:
            error(self, exc)

    def generate(self):
        try:
            owner = self.owner
            snapshot = deepcopy(owner.p)
            root, track = owner.root, self.track.currentText()
            folder, target = self.folder(), self.target.currentData()
            options = dict(
                name=self.model.currentData(),
                channel=self.channel.currentData(),
                device=self.device.currentData(),
                hints=files.hints(files.terms(read_dictionary(owner))),
            )
            self.launch(
                lambda job: asr.recognize(snapshot, root, track, folder, job, **options),
                (snapshot, root, track, target),
            )
        except Exception as exc:
            error(self, exc)

    def launch(self, fn, state):
        if self.worker:
            return
        self.state = state
        self.progress.setValue(0)
        self.form.setEnabled(False)
        self.start_button.setEnabled(False)
        self.review.setEnabled(False)
        self.cancel.setText("中止")
        self.status.setText("準備中…　処理中も編集できます。変更があれば自動反映を見送ります。")
        self.worker = Worker(fn, self)
        self.worker.report.connect(self.report)
        self.worker.finished.connect(self.finish)
        self.worker.start()

    def report(self, n, text):
        self.progress.setValue(n)
        self.status.setText(text)

    def finish(self):
        w, self.worker = self.worker, None
        if w is None:
            return
        w.deleteLater()
        self.form.setEnabled(True)
        self.cancel.setText("閉じる")
        self.cancel.setEnabled(True)
        self.start_button.setEnabled(True)
        self.review.setEnabled(bool(self.owner.s.get("speech")))
        try:
            w.job.check()
            if w.error:
                raise w.error
            if self.state is None:
                if self.probe is None and (asr.PACKAGES / "faster_whisper").is_dir():
                    self.probe = Worker(asr.gpu, self)
                    self.probe.finished.connect(self.probed)
                    self.probe.start()
                self.report(100, "導入・照合が完了しました。オフラインで使用できます。")
                return
            snapshot, root, track, target = self.state
            owner = self.owner
            if (
                snapshot != owner.p
                or root != owner.root
                or owner.busy
                or owner.sync
                or QApplication.activeModalWidget()
            ):
                raise ValueError(
                    "編集中のため反映を保留しました。編集後に再度生成してください。認識結果は再利用できます。"
                )
            count, skipped = tr.generate(snapshot, track, w.value, target, font=owner.font_library.default)
            owner.change(lambda p: p.update(snapshot))
            if owner.p != snapshot:
                raise ValueError("編集中のため反映できませんでした。")
            self.review.setEnabled(True)
            owner.timeline.verticalScrollBar().setValue(0)
            owner.tabs.setCurrentWidget(owner.subtitle_panel)
            msg = f"{count} 件を配置しました。保護・空き不足などで見送った区間は {skipped} 件です。"
            self.report(100, msg)
            owner.note(msg)
        except Exception as exc:
            self.report(0, str(exc))

    def open_transcript(self):
        self.reject()
        self.owner.transcript_view()

    def shutdown(self):
        for thread in [self.worker, self.probe]:
            if thread and thread.isRunning():
                thread.job.cancel()
                thread.wait()
        self.worker = self.probe = None

    def reject(self):
        if self.worker:
            self.worker.job.cancel()
            self.cancel.setEnabled(False)
            self.status.setText("中止しています…")
            return
        self.shutdown()
        self.owner.auto_dialog = None
        super().reject()
        self.deleteLater()


def show_range(monitor, owner, sequence, start, stop, title):
    monitor.title.setText(title)
    if not m.length(sequence):
        monitor.clear("カット後は空になります")
        return
    at = min(max(0, start), m.length(sequence) - 1)
    monitor.load(
        owner.root,
        owner.p["assets"],
        sequence,
        owner.preview_spec(),
        at,
        max(at + 1, stop),
        autoplay=True,
    )


class CompareCut(QDialog):
    def __init__(self, parent, owner, plan):
        super().__init__(parent)
        self.owner, self.plan = owner, plan
        s = owner.s
        self.setWindowTitle("選択範囲をカット　／　確認")
        self.resize(740, 490)
        self.monitor = LiveMonitor("カット前とカット後を確認してください")
        self.monitor.failed.connect(lambda msg: error(self, msg))
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText(plan.text)
        text.setMaximumHeight(72)
        a, b = plan.start, plan.stop
        duration = m.length(s) - m.length(plan.after)
        self.confirm = button("カットを確定", self.accept, "primary")
        self.confirm.setEnabled(False)
        self.played = set()
        self.mode = None
        self.monitor.displayed.connect(self.heard)
        self.setLayout(
            box(
                label("実際にカットする語", "title"),
                text,
                label(
                    f"{m.timecode(a, s)}  →  {m.timecode(b, s)}　　対象 {b - a} フレーム（{m.sec(b - a, s):.3f} 秒）"
                ),
                label(
                    f"変更対象　{' ・ '.join(plan.tracks)}　　全体の短縮　{m.sec(duration, s):.3f} 秒",
                    "tag",
                ),
                (self.monitor, 1),
                box(
                    button("カット前を試聴", lambda: self.play(False)),
                    button("カット後を試聴", lambda: self.play(True)),
                    1,
                    button("キャンセル", self.reject),
                    self.confirm,
                ),
                vertical=True,
                margin=14,
                space=9,
            )
        )

    def play(self, after):
        s = self.plan.after if after else self.owner.s
        margin = round(2 * m.rate(s))
        n = self.plan.start if after else self.plan.stop
        self.mode = after
        show_range(
            self.monitor,
            self.owner,
            s,
            self.plan.start - margin,
            n + margin,
            "カット後" if after else "カット前",
        )
        if not m.length(s):
            self.heard(0)

    def heard(self, frame):
        self.played.add(self.mode)
        self.confirm.setEnabled(len(self.played) == 2)

    def done(self, result):
        self.monitor.shutdown()
        super().done(result)


class Transcript(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner, self.snapshot = owner, deepcopy(owner.p)
        self.rows = tr.words(self.snapshot)
        self.setWindowTitle("認識原文　／　確認と手動カット")
        self.resize(950, 630)
        text, self.ranges = tr.original(self.rows)
        self.source = QTextEdit()
        self.source.setReadOnly(True)
        self.source.setPlainText(text)
        self.source.setStyleSheet(
            "QTextEdit {background:#16181b;color:#edeff4;padding:10px;font-size:17px;selection-background-color:#225d90;selection-color:white;}"
        )
        self.source.selectionChanged.connect(self.highlight)
        self.monitor = LiveMonitor("試聴")
        self.monitor.failed.connect(lambda msg: error(self, msg))
        self.reasons = QListWidget()
        self.flags = []
        for i, w in enumerate(self.rows):
            if w.reasons:
                self.flags.append(i)
                self.reasons.addItem(
                    m.timecode(w.start, owner.s) + "　" + w.text + "　" + "・".join(w.reasons)
                )
        self.reasons.currentRowChanged.connect(self.review)
        self.note = label(
            "原文をドラッグして語を選びます。文字の削除キーでは映像は変わりません。", "hint"
        )
        self.note.setWordWrap(True)
        self.note.setMinimumHeight(39)
        self.cut = button("選択範囲をカット…", self.propose, "primary")
        self.cut.setEnabled(False)
        self.setLayout(
            box(
                label("認識原文　／　" + owner.s["speech"]["track"], "title"),
                box((self.source, 5), (self.monitor, 6)),
                self.note,
                label(f"要確認　{len(self.flags)} 件　　選択して試聴", "tag"),
                self.reasons,
                box(button("選択を試聴", self.listen), self.cut, 1, button("閉じる", self.reject)),
                vertical=True,
                margin=14,
                space=8,
            )
        )
        self.reasons.setMaximumHeight(128)
        self.indexes = []

    def cursor(self, a, b):
        c = self.source.textCursor()
        c.setPosition(self.ranges[a][0])
        c.setPosition(self.ranges[b][1], QTextCursor.MoveMode.KeepAnchor)
        return c

    def review(self, index):
        if index >= 0:
            i = self.flags[index]
            self.source.setTextCursor(self.cursor(i, i))
            self.listen()

    def highlight(self):
        c = self.source.textCursor()
        idx = self.indexes = tr.selected(self.ranges, c.selectionStart(), c.selectionEnd())
        self.source.setExtraSelections([])
        self.cut.setEnabled(bool(idx))
        if not idx:
            self.note.setText("カットしたい原文を選択してください。")
            return
        extra = QTextEdit.ExtraSelection()
        extra.cursor = self.cursor(idx[0], idx[-1])
        extra.format.setBackground(QColor("#965624"))
        extra.format.setFontUnderline(True)
        extra.format.setUnderlineColor(QColor("#ffb45e"))
        self.source.setExtraSelections([extra])
        a, b = self.rows[idx[0]], self.rows[idx[-1]]
        why = list(dict.fromkeys(r for i in idx for r in self.rows[i].reasons))
        text = extra.cursor.selectedText().replace("\u2029", " ")
        self.note.setText(
            f"対象語　{text[:55]}　　{m.timecode(a.start, self.owner.s)} – "
            f"{m.timecode(b.stop, self.owner.s)}　{'・'.join(why)}"
        )

    def listen(self):
        if self.indexes:
            s = self.owner.s
            a, b = self.rows[self.indexes[0]], self.rows[self.indexes[-1]]
            margin = round(m.rate(s))
            show_range(
                self.monitor,
                self.owner,
                s,
                round(a.start) - margin,
                round(b.stop) + margin,
                "選択範囲の前後",
            )

    def propose(self):
        try:
            if self.owner.p != self.snapshot:
                raise ValueError("編集が変わりました。原文を開き直してください。")
            plan = tr.plan_cut(self.snapshot, [self.rows[i] for i in self.indexes])
            self.source.setTextCursor(self.cursor(self.indexes[0], self.indexes[-1]))
            self.monitor.pause()
            dlg = CompareCut(self, self.owner, plan)
            ok = dlg.exec()
            dlg.deleteLater()
            if ok and self.owner.p == self.snapshot:
                self.owner.change(plan.commit, fit=True, select=True)
                self.owner.seek(max(0, min(plan.start, m.length(self.owner.s) - 1)))
                self.accept()
        except Exception as exc:
            error(self, exc)

    def done(self, result):
        self.monitor.shutdown()
        super().done(result)


def export_file(owner):
    dlg = QDialog(owner)
    dlg.setWindowTitle("字幕ファイルを書き出す")
    lane, fmt = QComboBox(), QComboBox()
    for k in captions.LANES:
        if any(c["track"] == k for c in owner.s["clips"]):
            lane.addItem(k, k)
    if any("speech" in c for c in owner.s["clips"]):
        lane.insertItem(0, "自動字幕をまとめて出力", None)
        lane.setCurrentIndex(0)
    if not lane.count():
        raise ValueError("タイムラインに字幕がありません。")
    for title, ext in [
        ("SubRip (.srt)", "srt"),
        ("WebVTT (.vtt)", "vtt"),
        ("ASS (.ass)", "ass"),
        ("本文のみ (.txt)", "txt"),
    ]:
        fmt.addItem(title, ext)
    dlg.setLayout(
        box(
            label("編集後の時刻と本文を UTF-8 で保存", "title"),
            lane,
            fmt,
            label("非表示のレーンも指定できます。書式の再現には焼き込みを使ってください。", "hint"),
            box(1, button("閉じる", dlg.reject), button("保存先を選ぶ…", dlg.accept, "primary")),
            vertical=True,
            margin=14,
        )
    )
    if dlg.exec():
        ext = fmt.currentData()
        text = files.export_text(owner.s, lane.currentData(), ext)
        path = (owner.folder or Path.home() / "Videos") / ("字幕." + ext)
        dest, _ = QFileDialog.getSaveFileName(owner, "字幕の保存", str(path), f"{ext.upper()} (*.{ext})")
        if dest:
            if Path(dest).suffix.lower() != "." + ext:
                raise ValueError(f".{ext} で保存してください。")
            storage.atomic(Path(dest), text)
            owner.note(f"字幕を書き出しました。　{dest}")
    dlg.deleteLater()


def dictionary_dialog(owner):
    dlg = QDialog(owner)
    dlg.setWindowTitle("認識用の辞書と字幕の一括修正")
    dlg.resize(630, 445)
    path = dictionary(owner)
    entries = files.terms(read_dictionary(owner))
    fields = ("word", "reading", "from")
    code = QTableWidget(0, len(fields))
    code.setHorizontalHeaderLabels(["正しい表記", "読み（任意）", "誤認識の例（任意）"])
    code.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)

    def add_row(item=None):
        row = code.rowCount()
        code.insertRow(row)
        for j, field in enumerate(fields):
            code.setItem(row, j, QTableWidgetItem((item or {}).get(field, "")))
        code.setCurrentCell(row, 0)

    for entry in entries:
        add_row(entry)
    add_row()
    place = label(str(path), "hint")
    place.setWordWrap(True)

    def save(replace=False):
        try:
            entries = []
            for i in range(code.rowCount()):
                entry = {
                    field: code.item(i, j).text().strip()
                    for j, field in enumerate(fields)
                    if code.item(i, j).text().strip()
                }
                if entry:
                    entries.append(entry)
            raw = yaml.safe_dump({"terms": entries}, allow_unicode=True, sort_keys=False)
            items = files.terms(raw)
            changes = files.corrections(owner.s, items)
            path.parent.mkdir(parents=True, exist_ok=True)
            storage.atomic(path, raw)
            owner.note("辞書を保存しました。")
            if replace:
                if not changes:
                    return QMessageBox.information(dlg, "修正候補", "置換対象がありません。")
                check = QDialog(dlg)
                check.setWindowTitle("字幕の修正候補")
                body = QPlainTextEdit()
                body.setReadOnly(True)
                body.setPlainText("\n\n".join(a + "\n→ " + b for a, b in changes.values()))
                check.setLayout(
                    box(
                        label(f"{len(changes)} 件を置換します。対象の部分文字サイズはリセットされます。"),
                        body,
                        box(
                            1,
                            button("やめる", check.reject),
                            button("置換を確定", check.accept, "primary"),
                        ),
                        vertical=True,
                        margin=14,
                    )
                )
                check.resize(600, 430)
                if not check.exec():
                    return
                owner.change(lambda p: files.apply_corrections(p, changes))
            dlg.accept()
        except Exception as exc:
            error(dlg, exc)

    dlg.setLayout(
        box(
            label("人名・専門用語", "title"),
            place,
            label("表記と読みを認識のヒントに使い、読み・誤認識の例から修正候補を作ります。", "hint"),
            box(
                button("行を追加", add_row),
                button("選択行を削除", lambda: code.removeRow(code.currentRow())),
                1,
            ),
            (code, 1),
            box(
                button("閉じる", dlg.reject),
                1,
                button("保存して置換候補を見る…", lambda: save(True)),
                button("辞書を保存", save, "primary"),
            ),
            vertical=True,
            margin=14,
        )
    )
    dlg.exec()
    dlg.deleteLater()


def caption_tool(owner, action):
    if action == "export":
        return export_file(owner)
    if action == "dictionary":
        return dictionary_dialog(owner)
    c = m.clip(owner.s, owner.selected[-1] if owner.selected else None)
    if c["track"] not in captions.LANES:
        raise ValueError("字幕レーンのクリップを選んでください。")
    ident = c["id"]
    m.unlocked(owner.s, c["track"])
    if action == "merge":
        next_clip = files.following(owner.s, c)
        msg = (
            "先頭の書式で結合しますか？\n\n" + c["caption"]["text"] + "\n" + next_clip["caption"]["text"]
        )
        if QMessageBox.question(owner, "次の字幕と結合", msg, YES | NO, NO) == YES:
            owner.change(lambda p: files.merge(p, ident), select=True)
        return
    text = c["caption"]["text"]
    if len(text) < 2 or c["length"] < 2:
        raise ValueError("分割には2文字・2フレーム以上が必要です。")
    dlg = QDialog(owner)
    dlg.setWindowTitle("字幕を文字位置で分割")
    cut = QPlainTextEdit()
    cut.setReadOnly(True)
    cut.setPlainText(text)
    offsets = captions.utf16_offsets(text)
    cursor = cut.textCursor()
    cursor.setPosition(offsets[len(text) // 2])
    cut.setTextCursor(cursor)
    frame = owner.head if c["at"] < owner.head < m.end(c) else c["at"] + c["length"] // 2
    at = spin(frame, c["at"] + 1, m.end(c) - 1, 1, 0)
    dlg.setLayout(
        box(
            label("後半の先頭にカーソルを置いてください。"),
            cut,
            box(
                label("分割位置（フレーム）"),
                at,
                1,
                button("やめる", dlg.reject),
                button("字幕を分割", dlg.accept, "primary"),
            ),
            vertical=True,
            margin=14,
        )
    )
    dlg.resize(490, 210)
    if dlg.exec():
        char = offsets.index(cut.textCursor().position())
        owner.change(lambda p: files.split(p, ident, char, at.value()), select=True)
    dlg.deleteLater()
