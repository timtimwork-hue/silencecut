"""日本語認識、原文選択、字幕の手直し。"""

from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import QSettings, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QImage, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QAbstractItemView,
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

from . import asr, caption_actions, external, captions, storage, term_store
from . import model as m
from . import subtitle_files as files
from . import transcript as tr
from .playback import LiveMonitor
from .widgets import Screen, Worker, box, button, error, label, spin

YES, NO = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No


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
            label("時刻と本文を UTF-8 で保存。辞書の伏字を反映します。", "title"),
            lane,
            fmt,
            label("手描きの範囲マスクは動画専用です。非表示レーンも選べます。", "hint"),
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


def correct_names(owner, dlg, items):
    """従来の読み・誤認識の置換だけは、原文を修正するため個別に確認する。"""
    try:
        changes = files.corrections(owner.s, items)
        if not changes:
            return QMessageBox.information(dlg, "表記修正", "置換対象がありません。")
        check = QDialog(dlg)
        check.setWindowTitle("字幕の修正候補")
        body = QPlainTextEdit()
        body.setReadOnly(True)
        body.setPlainText("\n\n".join(a + "\n→ " + b for a, b in changes.values()))
        check.setLayout(box(
            label(f"{len(changes)} 件の字幕本文を修正します。対象の部分文字サイズはリセットされます。"),
            body, box(1, button("やめる", check.reject), button("置換を確定", check.accept, "primary")),
            vertical=True, margin=14))
        check.resize(600, 430)
        if check.exec():
            dlg.reject()
            owner.change(lambda p: files.apply_corrections(p, changes))
            owner.note("字幕本文を修正しました。書式と伏字の適用には、もう一度「字幕再編」を押してください。")
    except Exception as exc:
        error(dlg, exc)


def reorganize(owner):
    # このボタンを押した時点で一度だけ読む。確認後の反映にも同じ内容を使用する。
    path, entries = term_store.load(owner.folder)
    dlg = QDialog(owner)
    dlg.setWindowTitle("字幕再編")
    dlg.resize(880, 600)
    summary = label("", "title")
    notes = label("", "hint")
    notes.setWordWrap(True)
    results = QPlainTextEdit()
    results.setReadOnly(True)
    results.setMaximumHeight(94)
    results.setStyleSheet("QPlainTextEdit {background: #1a1b1e; padding: 6px; border: none;}")
    table = QTableWidget(0, 3)
    table.setHorizontalHeaderLabels(["レーン・開始", "変更前", "変更後"])
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.verticalHeader().hide()
    table.setColumnWidth(0, 160)
    for col in (1, 2):
        table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
    sample = Screen()
    sample.setFixedHeight(108)
    previews = []

    def show_example(row, *_):
        if 0 <= row < len(previews):
            try:
                sample.put(captions.paint(previews[row], 1920, 1080)[0])
            except ValueError as exc:
                sample.put(QImage(), str(exc))

    table.currentCellChanged.connect(show_example)
    commit = button("一括適用", dlg.accept, "primary")
    changes = {}

    def refresh():
        nonlocal changes
        settings = caption_actions.rules(entries)
        changes, counts, locked = caption_actions.plan(owner.s, entries)
        affected = sum(counts.values())
        summary.setText(f"字幕再編　　{affected} か所が一致　／　{len(changes)} 件を変更" +
                        (f"　／　ロック中 {locked} 件を除外" if locked else ""))
        rows = [f"{word}　× {counts[word]}　　{caption_actions.describe(value)}"
                for word, value in settings.items() if counts[word]]
        table.setRowCount(0)
        previews.clear()
        if not settings:
            rows.append("外部の dictionary.tsv に原文・文字色・サイズ増減・マスク・伏字を入力し、"
                        "保存して閉じた後にもう一度「字幕再編」を押してください。")
        elif not affected:
            rows.append("登録した表記に一致する語がありません。")
        elif not changes:
            rows.append("すべて反映済みです。")
        if changes:
            for c in sorted(owner.s["clips"], key=lambda item: (item["at"], item["track"])):
                if c["id"] not in changes:
                    continue
                _, actions = changes[c["id"]]
                before = captions.display(c)["text"]
                style = caption_actions.effective(c["caption"], actions)
                after = style["text"]
                row = len(previews)
                previews.append(style)
                table.insertRow(row)
                timing = f'{c["track"]}　{m.timecode(c["at"], owner.s)}'
                for col, value in enumerate((timing, before, after + ("　（書式変更）" if before == after else ""))):
                    item = QTableWidgetItem(value.replace("\n", "　"))
                    item.setToolTip(value)
                    table.setItem(row, col, item)
            table.setCurrentCell(0, 0)
        sample.setVisible(bool(changes))
        table.setVisible(bool(changes))
        results.setPlainText("\n".join(rows))
        commit.setEnabled(bool(changes))
        commit.setText("一括適用" if settings else "辞書の効果を解除")
        notes.setText("現在のシーケンスの全字幕を原文から再計算します。辞書から外した効果や伏字も解除されます。"
                      "手動の書式は保持し、Ctrl＋Z でまとめて戻せます。")

    def open_folder():
        folder = path.parent
        if not folder.is_dir() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            error(dlg, f"辞書フォルダが見つかりません。\n{folder}\nこの場所に dictionary.tsv を置いてください。")

    location = label(("作品専用　" if owner.folder == path.parent else "共通辞書　") + path.name, "hint")
    location.setToolTip(str(path))
    correct = button("表記の修正候補…", lambda: correct_names(owner, dlg, entries))
    correct.setVisible(any((e.get("reading") or e.get("from")) and not e.get("mask") and
                           not e.get("replacement") for e in entries))

    dlg.setLayout(box(
        box(summary, 1, location, button("辞書フォルダを開く", open_folder)),
        label("大文字・小文字を区別して一致する部分に適用。重なるときは伏字を優先します。", "hint"),
        results, (table, 1), sample, notes,
        label("伏字は動画と字幕ファイルに反映します。音声、認識原文、編集用データには元の内容が残ります。", "hint"),
        box(button("キャンセル", dlg.reject), correct, 1, commit),
        vertical=True, margin=16, space=10,
    ))
    try:
        refresh()
        if dlg.exec() and changes:
            owner.change(lambda p: caption_actions.apply(p, changes))
            owner.note(f"字幕再編　{len(changes)} 件を反映しました。Ctrl＋Z で元に戻せます。")
    finally:
        dlg.deleteLater()


def caption_tool(owner, action):
    if action == "export":
        return export_file(owner)
    if action == "actions":
        return reorganize(owner)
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
