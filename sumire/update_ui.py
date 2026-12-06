"""The 「更新」 page of the settings, and what the app does about updates when it starts and exits.

Two buttons: 「更新を確認」 (one request to GitHub) and 「ダウンロードして更新」 (download, check the
signature and SHA-256, unpack, run the new version's self-test, then close Sumīre and let the updater
replace the files). Nothing happens on the network without one of them. Going back to the version
kept in ``update\\previous`` uses no network at all.
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

import shiboken6
from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from . import update_core as core
from . import update_service as service
from .i18n import language, tr
from .update_core import UpdateError


def reason_text(code: str) -> str:
    """Why something about updating did not happen, for the person using the app."""
    texts = {
        "offline": tr("インターネットに接続できませんでした。接続を確認してから、もう一度お試しください。"),
        "rate_limited": tr("GitHubへの問い合わせが一時的に制限されています。しばらく待ってからお試しください。"),
        "no_release": tr("公開されている版が見つかりませんでした。"),
        "network": tr("GitHubから正しい応答がありませんでした。しばらく待ってからお試しください。"),
        "bad_response": tr("GitHubからの応答を読めませんでした。"),
        "cancelled": tr("取り消しました。"),
        "unsigned": tr("この版には、アプリ内で更新するための署名がありません。リリースページからダウンロードしてください。"),
        "no_keys": tr("このSumīreには署名を確かめる公開鍵が入っていないため、アプリ内では更新できません。リリースページからダウンロードしてください。"),
        "signature": tr("署名を確かめられませんでした。ダウンロードしたファイルは使わずに削除しました。"),
        "untrusted": tr("信頼している鍵による署名ではありません。ダウンロードしたファイルは使わずに削除しました。"),
        "manifest": tr("ダウンロードしたファイルが、署名された内容と一致しません。使わずに削除しました。"),
        "keys": tr("署名の鍵の一覧を確かめられませんでした。"),
        "not_newer": tr("今の版より新しくないため、更新しません。"),
        "corrupt": tr("ファイルが壊れているか、足りません。使わずに削除しました。"),
        "self_test": tr("新しい版の自己診断が通らなかったため、更新を中止しました。"),
        "space": tr("空き容量が足りません。"),
        "permission": tr("Sumīreのフォルダーに書き込めません。書き込める場所（例：ドキュメントの中）に置くと、アプリ内で更新できます。"),
        "development": tr("Pythonから起動しているため、アプリ内では更新できません。"),
        "inside_update": tr("updateフォルダーの中のSumīreからは更新できません。"),
        "interrupted": tr("前回の更新が途中で止まっています。Sumīreを起動し直すと、使える状態に戻します。"),
        "listing": tr("このフォルダーにはファイルの一覧（SHA256SUMS.txt）がないため、アプリ内では更新できません。"),
        "data_format": tr("前の版は今の設定・管理記録の形式を読めないため、戻せません。"),
        "no_previous": tr("戻せる前の版がありません。"),
        "tool": tr("更新用のプログラム（sumire-update.exe）を起動できませんでした。"),
        "running": tr("ほかのSumīreが動いています。すべて閉じてからお試しください。"),
        "busy": tr("ほかの更新の処理が動いています。終わるまでお待ちください。"),
        "locked": tr("使用中のファイルがあったため、入れ替えられませんでした（ほかのアプリやウイルス対策ソフトが開いている可能性があります）。"),
        "conflict": tr("新しい版のファイルと同じ名前のファイルが、Sumīreのフォルダーにあります。移動してからお試しください。"),
        "start_failed": tr("新しい版を起動できなかったため、元の版に戻しました。"),
        "broken": tr("自動では元に戻せませんでした。updateフォルダーは残したまま、ZIPを別の場所に展開し直してください。"),
        "plan": tr("更新の指示を読めませんでした。"),
    }
    return texts.get(code) or tr("予期しない理由で止まりました（{code}）。").format(code=code)


def environment() -> service.Environment:
    return service.environment(language())


def size_text(size: int) -> str:
    return tr("{size} MB").format(size=f"{size / 1_000_000:.1f}")


# --- background work ------------------------------------------------------------------------------------

class JobSignals(QObject):
    done = Signal(object)
    failed = Signal(str)
    stage = Signal(str, int, int)


class UpdateJob(QRunnable):
    """Runs ``function(cancel, report)`` off the interface thread; the code of an UpdateError comes back."""

    def __init__(self, function):
        super().__init__()
        self.function = function
        self.cancel = threading.Event()
        self.signals = JobSignals()

    @Slot()
    def run(self):
        try:
            result = self.function(self.cancel, self.signals.stage.emit)
        except UpdateError as error:
            self.signals.failed.emit(error.code)
        except Exception:  # an update problem must never take the app down
            self.signals.failed.emit("unexpected")
        else:
            self.signals.done.emit(result)


# --- the settings page ----------------------------------------------------------------------------------------

class UpdatePanel(QWidget):
    """The contents of the 「更新」 page."""

    def __init__(self, window, dialog, env: service.Environment | None = None):
        super().__init__()
        self.window = window  # type: ignore[method-assign]  # the main window; QWidget.window() is not used here
        self.dialog = dialog
        self.env = env or environment()
        self.found: service.Check | None = None
        self.job: UpdateJob | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.version = QLabel(tr("今の版：{version}").format(version=self.env.version))
        layout.addWidget(self.version)
        row = QHBoxLayout()
        self.check_button = QPushButton(tr("更新を確認"))
        self.check_button.setToolTip(tr("GitHubで公開されている最新の版を1回だけ問い合わせます。"))
        self.check_button.clicked.connect(self.check)
        row.addWidget(self.check_button)
        self.update_button = QPushButton(tr("ダウンロードして更新"))
        self.update_button.setToolTip(tr("ダウンロードして署名・SHA-256・自己診断で確かめたあと、Sumīreを閉じて入れ替え、新しい版を起動します。"))
        self.update_button.clicked.connect(self.download)
        self.update_button.hide()
        row.addWidget(self.update_button)
        self.page_button = QPushButton(tr("リリースページを開く"))
        self.page_button.clicked.connect(self.open_page)
        self.page_button.hide()
        row.addWidget(self.page_button)
        row.addStretch(1)
        layout.addLayout(row)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status)
        progress_row = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setTextVisible(True)
        progress_row.addWidget(self.progress, 1)
        self.cancel_button = QPushButton(tr("キャンセル"))
        self.cancel_button.clicked.connect(self.cancel)
        progress_row.addWidget(self.cancel_button)
        self.progress_widgets = (self.progress, self.cancel_button)
        layout.addLayout(progress_row)
        for widget in self.progress_widgets:
            widget.hide()
        self.notes = QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setMaximumHeight(150)
        self.notes.hide()
        layout.addWidget(self.notes)
        self.flow_note = self.faint(tr("「ダウンロードして更新」を押すと、確認が済みしだいSumīreを閉じて入れ替え、新しい版を起動します。"
                                       "開いているタブは次回も開きます。途中で失敗したときは、元の版のまま使えます。"))
        layout.addWidget(self.flow_note)
        self.previous_heading = dialog.heading(layout, tr("前の版")) if dialog is not None else None
        self.previous_label = QLabel()
        self.previous_label.setWordWrap(True)
        layout.addWidget(self.previous_label)
        self.rollback_button = QPushButton()
        self.rollback_button.clicked.connect(self.rollback)
        layout.addWidget(self.rollback_button, 0)
        if dialog is not None:
            dialog.heading(layout, tr("通信について"))
        layout.addWidget(self.faint(tr("通信するのは「更新を確認」「ダウンロードして更新」を押したときだけです。接続先はGitHub"
                                       "（api.github.comと、リリースのファイルの配布元）だけで、画像・作業記録・設定・個人情報は送りません。"
                                       "起動時の自動確認やバックグラウンドの通信はしません。")))
        self.show_previous()

    @staticmethod
    def faint(text):
        label = QLabel(text)
        label.setObjectName("faint")
        label.setWordWrap(True)
        return label

    # --- state -------------------------------------------------------------------------------------
    def alive(self) -> bool:
        return shiboken6.isValid(self)

    def set_busy(self, busy: bool) -> None:
        self.check_button.setEnabled(not busy)
        self.update_button.setEnabled(not busy and self.can_update())
        self.rollback_button.setEnabled(not busy and self.rollback_button.property("available") is True)
        for widget in self.progress_widgets:
            widget.setVisible(busy)
        self.cancel_button.setEnabled(busy)

    def can_update(self) -> bool:
        return self.found is not None and self.found.newer and self.found.reason is None

    def show_previous(self) -> None:
        found = service.previous(self.env)
        if found is None:
            self.previous_label.setText(tr("前の版はありません（アプリ内で更新すると、更新前の版をupdateフォルダーに残します）。"))
            self.rollback_button.hide()
            self.rollback_button.setProperty("available", False)
            return
        self.previous_label.setText(tr("{version}がupdateフォルダーに残っています。通信せずに、その版へ入れ替えられます。"
                                       "設定と管理記録はそのまま使います。").format(version=found.version))
        self.rollback_button.setText(tr("{version}に戻す…").format(version=found.version))
        self.rollback_button.show()
        self.rollback_button.setProperty("available", found.reason is None)
        self.rollback_button.setEnabled(found.reason is None)
        if found.reason is not None:
            self.rollback_button.setToolTip(reason_text(found.reason))
            self.previous_label.setText(self.previous_label.text() + "\n" + reason_text(found.reason))

    def run(self, function, done) -> None:
        job = self.job = UpdateJob(function)
        job.signals.stage.connect(self.stage)
        job.signals.done.connect(lambda result: self.settle(job, done, result))
        job.signals.failed.connect(lambda code: self.settle(job, self.failed, code))
        self.set_busy(True)
        self.progress.setRange(0, 0)
        QThreadPool.globalInstance().start(job)

    def settle(self, job, then, value) -> None:
        """A job's outcome; ignored once the page is gone or the job was cancelled by closing it."""
        if not self.alive() or job is not self.job:
            return
        self.job = None
        self.set_busy(False)
        then(value)

    def cancel(self) -> None:
        if self.job is not None:
            self.job.cancel.set()
            self.cancel_button.setEnabled(False)
            self.status.setText(tr("取り消しています…"))

    def stop(self) -> None:
        """The dialog closes: a running download or check is cancelled (nothing is kept half done)."""
        if self.job is not None:
            self.job.cancel.set()
            self.job = None

    def stage(self, name: str, done: int, total: int) -> None:
        if not self.alive() or self.job is None:
            return
        texts = {"verify": tr("署名を確かめています…"), "download": tr("ダウンロードしています…"),
                 "unpack": tr("展開しています…"), "self_test": tr("新しい版の自己診断をしています…")}
        self.status.setText(texts.get(name, ""))
        if name == "download" and total > 0:
            self.progress.setRange(0, 1000)
            self.progress.setValue(int(done * 1000 / total))
            self.progress.setFormat(tr("{done} / {total}").format(done=size_text(done), total=size_text(total)))
        else:
            self.progress.setRange(0, 0)

    def failed(self, code: str) -> None:
        self.status.setText(reason_text(code))
        self.page_button.setVisible(self.found is not None)

    # --- 「更新を確認」 --------------------------------------------------------------------------------
    def check(self) -> None:
        self.status.setText(tr("確認しています…"))
        env = self.env
        self.run(lambda cancel, report: service.check(env, cancel), self.checked)

    def checked(self, found: service.Check) -> None:
        self.found = found
        release = found.release
        self.page_button.show()
        if not found.newer:
            self.status.setText(tr("最新の版です（公開されている最新：{version}）。").format(version=release.version))
            self.update_button.hide()
            self.notes.hide()
            return
        lines = [tr("新しい版 {version} があります（{date}公開、{size}）。").format(
            version=release.version, date=release.published[:10], size=size_text(found.size))]
        if found.reason is not None:
            lines.append(reason_text(found.reason))
        if found.changed:
            lines.append(tr("差し替えたファイル（{count}個、Qtなど）は、更新すると同梱のものに戻ります。"
                            "差し替えたものはupdate\\previousに残ります。").format(count=len(found.changed)))
        self.status.setText("\n".join(lines))
        self.notes.setPlainText(release.notes)
        self.notes.setVisible(bool(release.notes.strip()))
        self.update_button.setVisible(found.reason is None)
        self.update_button.setEnabled(self.can_update())

    def open_page(self) -> None:
        from .update_net import RELEASES
        page = self.found.release.page if self.found is not None else RELEASES
        QDesktopServices.openUrl(QUrl(page))

    # --- 「ダウンロードして更新」 ------------------------------------------------------------------------
    def download(self) -> None:
        if not self.can_update():
            return
        env, found = self.env, self.found
        assert found is not None
        self.status.setText(tr("署名を確かめています…"))

        def work(cancel, report):
            prepared = service.prepare(env, found, cancel, report)
            return service.hand_over(env, "update", prepared)
        self.run(work, self.handed_over)

    def handed_over(self, plan: dict) -> None:
        self.status.setText(tr("準備ができました。Sumīreを閉じて更新します…"))
        request_update(self.window, self.dialog, plan)

    # --- 前の版に戻す ------------------------------------------------------------------------------------
    def rollback(self) -> None:
        found = service.previous(self.env)
        if found is None or found.reason is not None:
            self.show_previous()
            return
        box = QMessageBox(QMessageBox.Icon.Question, tr("前の版に戻す"),
                          tr("{version}に戻しますか？").format(version=found.version),
                          QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel, self)
        box.setInformativeText(tr("Sumīreを閉じて入れ替え、{version}を起動します。今の版（{current}）はupdateフォルダーに残り、"
                                  "あとで同じ操作で戻せます。設定と管理記録はそのまま使います。").format(
            version=found.version, current=self.env.version))
        box.button(QMessageBox.StandardButton.Ok).setText(tr("戻す"))
        box.button(QMessageBox.StandardButton.Cancel).setText(tr("キャンセル"))
        if box.exec() != QMessageBox.StandardButton.Ok:
            return
        try:
            plan = service.hand_over(self.env, "rollback")
        except UpdateError as error:
            self.status.setText(reason_text(error.code))
            return
        request_update(self.window, self.dialog, plan)


def request_update(window, dialog, plan: dict) -> None:
    """Close Sumīre the usual way (unsaved work is asked about); the updater starts once it has exited."""
    host = getattr(window, "workspace_host", None) or window
    host.pending_update = plan
    if dialog is not None:
        dialog.accept()
    QTimer.singleShot(0, host.close)


# --- at start and at exit ----------------------------------------------------------------------------------------

def at_start(env: service.Environment, after_update: str | None) -> bool:
    """Before the window opens. ``False``: this copy should exit (the updater works on the folder)."""
    action = service.startup(env, after_update)
    if action == "continue":
        return True
    title = tr("Sumīreの更新")
    if action == "busy":
        QMessageBox.information(None, title, tr("Sumīreを更新しています。終わると新しい版が起動します。"))
        return False
    QMessageBox.information(None, title, tr("前回の更新が途中で止まっています。更新用のプログラムで、使える状態に戻します。"))
    try:
        service.start_recovery(env)
    except UpdateError as error:
        QMessageBox.warning(None, title, tr("{reason}\nupdater\\sumire-update.exe を直接実行して、元に戻してください。").format(
            reason=reason_text(error.code)))
        return True
    return False


def after_show(window, env: service.Environment, after_update: str | None) -> None:
    """Once the window is shown: tell the updater this version started, then show how the last operation ended."""
    if env.app_dir is None:
        return
    if after_update is not None:
        core.mark_started(env.app_dir, after_update)
    attempts = [40 if after_update is not None else 1]  # the updater writes the result a moment later

    def poll():
        if not shiboken6.isValid(window):
            return
        result = core.take_result(env.app_dir)
        if result is not None:
            show_result(window, result)
            return
        attempts[0] -= 1
        if attempts[0] > 0:
            QTimer.singleShot(250, poll)
    poll()


def result_text(result: dict) -> tuple[bool, str]:
    """(succeeded, message) for the outcome the updater left in ``update\\result.json``."""
    status, operation = result.get("status"), result.get("operation")
    target = str(result.get("to_version") or "")
    reason = str(result.get("reason") or "")
    if status == "ok" and operation == "rollback":
        return True, tr("{version}に戻しました。設定の「更新」から、もう一度入れ替えられます。").format(version=target)
    if status == "ok":
        return True, tr("Sumīre {version}に更新しました。").format(version=target)
    if status == "undone":
        return False, tr("{version}への入れ替えを中止し、元の版に戻しました。\n{reason}").format(
            version=target, reason=reason_text(reason) if reason != "interrupted" else tr("前回の処理が途中で止まっていました。"))
    return False, tr("{version}への入れ替えを始められませんでした。元の版のままです。\n{reason}").format(
        version=target, reason=reason_text(reason))


def show_result(window, result: dict) -> None:
    succeeded, message = result_text(result)
    if succeeded:
        QMessageBox.information(window, tr("Sumīreの更新"), message)
    else:
        QMessageBox.warning(window, tr("Sumīreの更新"), message)


def after_exit(env: service.Environment, plan: dict) -> None:
    """The window has closed: keep a copy of the settings and start the updater."""
    if env.app_dir is None:
        return
    try:
        service.keep_settings(env, str(plan.get("to_version", "")))
        service.start_tool(env, ["--apply", str(env.app_dir / core.UPDATE_DIR / "plan.json"), "--lang", env.language])
    except UpdateError as error:
        QMessageBox.warning(None, tr("Sumīreの更新"), tr("更新を始められませんでした。元の版のまま起動し直します。\n{reason}").format(
            reason=reason_text(error.code)))
        try:
            core.start_detached([sys.executable], Path(sys.executable).parent)
        except OSError:
            pass
