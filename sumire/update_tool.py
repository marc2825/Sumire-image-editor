"""``sumire-update.exe``: replaces the app folder's files after Sumīre exits, or puts them back.

Built separately from the app (standard library only, no Qt), and always run from a copy in
``update\\tool``, so neither it nor what it needs is among the files it moves.

    sumire-update.exe --apply <plan.json>        what the app asked for (update or rollback)
    sumire-update.exe --recover [--wait-pid N]   finish or undo an operation that stopped
    sumire-update.exe                            the same, asked first (when Sumīre will not start)

Messages are short and in the app's language; details stay in ``update\\result.json``.
"""
from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

from . import update_core as core
from .update_core import Operation, UpdateError

TEXTS = {
    "ja": {
        "title": "Sumīre の更新",
        "ask_recover": "前回の更新（{from_version} → {to_version}）が途中で止まっています。\n更新前の状態に戻しますか？",
        "ask_rollback": "前の版（{version}）に戻しますか？\n今の版（{current}）は update\\previous に残ります。設定と記録はそのまま使います。",
        "nothing": "戻せる状態はありません。\nSumīre が起動しないときは、リリースページから ZIP をダウンロードして展開し直してください（設定と記録は残っています）。",
        "recovered": "更新前の状態に戻しました。",
        "finished": "前回の更新を最後まで済ませました。",
        "rolled_back": "前の版（{version}）に戻しました。",
        "failed": "更新できませんでした。\n{reason}",
        "data_format": "前の版（{version}）は、今の設定・記録の形式を読めないため、戻せません。",
        "running": "Sumīre がまだ動いています。すべてのウィンドウを閉じてから、もう一度お試しください。",
        "busy": "ほかの更新の処理が動いています。終わるまでお待ちください。",
        "locked": "使用中のファイルがあるため、入れ替えられませんでした（ほかのアプリ・ウイルス対策ソフトが開いている可能性があります）。元の状態に戻しました。",
        "space": "空き容量が足りません。",
        "permission": "このフォルダーに書き込めません。",
        "conflict": "新しい版のファイルと同じ名前のファイルがあります。移動してからお試しください：\n{paths}",
        "corrupt": "ファイルが壊れているか、足りません：\n{paths}",
        "manifest": "このフォルダーのファイル一覧（SHA256SUMS.txt）を読めません。",
        "interrupted": "前回の更新が途中で止まっています。先に元に戻してください。",
        "start_failed": "新しい版を起動できなかったため、元の版に戻しました。",
        "broken": "自動では元に戻せませんでした。update フォルダーを残したまま、ZIP を別の場所に展開し直してください。",
        "plan": "更新の指示を読めません。",
        "other": "予期しない理由で止まりました（{code}）。",
    },
    "en": {
        "title": "Updating Sumīre",
        "ask_recover": "The last update ({from_version} → {to_version}) stopped halfway.\nPut everything back as it was before the update?",
        "ask_rollback": "Go back to the previous version ({version})?\nThis version ({current}) is kept in update\\previous. Settings and records stay as they are.",
        "nothing": "There is nothing to put back.\nIf Sumīre does not start, download the ZIP from the releases page and extract it again (settings and records are kept).",
        "recovered": "Everything is back as it was before the update.",
        "finished": "The last update was completed.",
        "rolled_back": "Back to the previous version ({version}).",
        "failed": "The update did not complete.\n{reason}",
        "data_format": "The previous version ({version}) cannot read the current settings and records, so it cannot be restored.",
        "running": "Sumīre is still running. Close all its windows and try again.",
        "busy": "Another update is running. Wait until it finishes.",
        "locked": "Some files were in use (another app or antivirus software may have them open). Everything was put back.",
        "space": "There is not enough free space.",
        "permission": "This folder cannot be written to.",
        "conflict": "Files with the same names as files of the new version are in the way. Move them and try again:\n{paths}",
        "corrupt": "Files are damaged or missing:\n{paths}",
        "manifest": "The file list of this folder (SHA256SUMS.txt) cannot be read.",
        "interrupted": "The last update stopped halfway. Put it back first.",
        "start_failed": "The new version did not start, so the previous version was put back.",
        "broken": "It could not be put back automatically. Leave the update folder as it is and extract the ZIP somewhere else.",
        "plan": "The update instructions cannot be read.",
        "other": "It stopped for an unexpected reason ({code}).",
    },
    "zh_CN": {
        "title": "更新 Sumīre",
        "ask_recover": "上次更新（{from_version} → {to_version}）中途停止。\n是否恢复到更新前的状态？",
        "ask_rollback": "是否返回上一版本（{version}）？\n当前版本（{current}）会保留在 update\\previous 中。设置和记录保持不变。",
        "nothing": "没有可以恢复的内容。\n如果 Sumīre 无法启动，请从发布页面下载 ZIP 并重新解压（设置和记录会保留）。",
        "recovered": "已恢复到更新前的状态。",
        "finished": "已完成上次的更新。",
        "rolled_back": "已返回上一版本（{version}）。",
        "failed": "更新未完成。\n{reason}",
        "data_format": "上一版本（{version}）无法读取当前的设置和记录格式，因此无法返回。",
        "running": "Sumīre 仍在运行。请关闭所有窗口后重试。",
        "busy": "另一个更新正在进行。请等待其完成。",
        "locked": "部分文件正在使用中（可能被其他应用或杀毒软件打开）。已全部恢复原状。",
        "space": "可用空间不足。",
        "permission": "无法写入此文件夹。",
        "conflict": "存在与新版本文件同名的文件。请移走后重试：\n{paths}",
        "corrupt": "文件已损坏或缺失：\n{paths}",
        "manifest": "无法读取此文件夹的文件列表（SHA256SUMS.txt）。",
        "interrupted": "上次更新中途停止。请先恢复原状。",
        "start_failed": "新版本无法启动，已恢复为原来的版本。",
        "broken": "无法自动恢复。请保留 update 文件夹，并将 ZIP 解压到其他位置。",
        "plan": "无法读取更新指令。",
        "other": "因意外原因停止（{code}）。",
    },
}


def language(requested: str | None) -> str:
    if requested in TEXTS:
        return requested
    if sys.platform == "win32":
        import ctypes
        primary = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF
        return {0x11: "ja", 0x04: "zh_CN"}.get(primary, "en")
    return "ja"


def text(lang: str, name: str, **values) -> str:
    template = TEXTS[lang].get(name) or TEXTS[lang]["other"]
    try:
        return template.format(**values)
    except (KeyError, IndexError):
        return template


def reason_text(lang: str, error: UpdateError) -> str:
    paths = "\n".join(error.paths[:8]) or "-"
    return text(lang, error.code if error.code in TEXTS[lang] else "other", paths=paths, code=error.code,
                version="", current="")


class Ui:
    """Message boxes on Windows; plain text elsewhere (tests, development)."""

    def __init__(self, lang: str, answer: bool | None = None):
        self.lang = lang
        self.answer = answer
        self.shown: list[str] = []
        # scripts/verify_distribution.py runs the built updater unattended; messages go to update\result.json only.
        self.quiet = os.environ.get("SUMIRE_UPDATER_QUIET") == "1"

    def tell(self, message: str, error=False) -> None:
        self.shown.append(message)
        if self.quiet:
            return
        if sys.platform == "win32":
            if getattr(sys, "frozen", False):
                import ctypes
                ctypes.windll.user32.MessageBoxW(None, message, text(self.lang, "title"), 0x10 if error else 0x40)
                return
        if sys.stderr is not None:
            print(message, file=sys.stderr)

    def ask(self, message: str) -> bool:
        self.shown.append(message)
        if self.answer is not None:
            return self.answer
        if self.quiet:
            return False
        if sys.platform == "win32":
            if getattr(sys, "frozen", False):
                import ctypes
                return ctypes.windll.user32.MessageBoxW(None, message, text(self.lang, "title"), 0x24) == 6  # Yes
        return False


def app_folder(exe: Path) -> Path | None:
    """The app folder of an updater in ``<app>\\updater``, ``<app>\\update\\tool`` or any other copy
    inside ``<app>\\update`` (such as ``update\\previous\\updater`` when the app folder is damaged)."""
    def named(folder: Path, name: str) -> bool:
        return folder.name.casefold() == name
    parent = exe.parent
    if named(parent, "tool") and named(parent.parent, core.UPDATE_DIR):
        return parent.parent.parent
    if named(parent, core.TOOL_DIR):
        version = parent.parent  # the app folder, or update\previous or update\incoming in it
        inside = version.name.casefold() in ("previous", "incoming") and named(version.parent, core.UPDATE_DIR)
        return version.parent.parent if inside else version
    return None


def from_copy(exe: Path, app_dir: Path, arguments: list[str], system=None) -> bool:
    """Run from ``update\\tool``: copy the shipped updater there first and start that copy."""
    tool = app_dir / core.UPDATE_DIR / "tool"
    if exe.parent.resolve() == tool.resolve():
        return False
    if core.OperationLock(app_dir / core.UPDATE_DIR, system or core.System()).busy():
        raise UpdateError("busy")  # the running operation's own copy is in update\\tool: leave it alone
    partial = tool.with_name("tool.partial")
    core.remove_tree(partial)
    shutil.copytree(exe.parent, partial)
    core.remove_tree(tool)
    os.rename(partial, tool)
    core.start_detached([str(tool / exe.name), *arguments, "--app-dir", str(app_dir)], tool)
    return True


def start_app(app_dir: Path) -> bool:
    try:
        core.start_detached([str(app_dir / core.APP_EXE)], app_dir)
        return True
    except OSError:
        return False


def apply(app_dir: Path, plan_path: Path, ui: Ui, system=None) -> int:
    """Run the plan the app wrote. Whatever happens, the user ends up with a version that starts."""
    plan = core.read_json(plan_path) or {}
    operation = Operation(app_dir, system)
    result = app_dir / core.UPDATE_DIR / "result.json"
    began = time.time()
    try:
        operation.apply(plan)
        return 0  # the new version shows that it was updated
    except UpdateError as error:
        if error.code == "start_failed":
            return 1  # undone and the version that was there before started; it tells the user
        state = (core.journal(app_dir) or {}).get("state")
        if state == core.COMMITTING:
            return 0  # the new version runs; tidying up is finished at its next start
        finished = (core.read_json(result) or {}).get("finished")
        undone = isinstance(finished, (int, float)) and finished >= began  # not a result of an earlier operation
        if not undone and error.code != "busy":  # stopped before anything moved
            operation.result({key: plan.get(key) for key in ("operation", "from_version", "to_version")}
                             | {"reason": error.code}, "failed")
        if core.interrupted(app_dir) is not None or error.code in ("running", "busy", "broken"):
            ui.tell(text(ui.lang, "failed", reason=reason_text(ui.lang, error)), error=True)
        elif not start_app(app_dir):  # the version that is there tells the user why (result.json)
            ui.tell(text(ui.lang, "failed", reason=reason_text(ui.lang, error)), error=True)
        return 1


def recover(app_dir: Path, ui: Ui, *, ask: bool, wait_pid=None, system=None) -> int:
    operation = Operation(app_dir, system)
    record = core.interrupted(app_dir)
    try:
        if record is not None:
            if ask and not ui.ask(text(ui.lang, "ask_recover", from_version=record.get("old_version") or "?",
                                       to_version=record.get("to_version") or "?")):
                return 1
            outcome = operation.recover(wait_pid)
            core.take_result(app_dir)
            if core.interrupted(app_dir) is not None:  # the journal could not be closed: do not loop
                raise UpdateError("broken")
            ui.tell(text(ui.lang, "recovered" if outcome is None or outcome.get("state") != core.DONE else "finished"))
            start_app(app_dir)
            return 0
        if not ask:
            start_app(app_dir)
            return 0
        previous = app_dir / core.UPDATE_DIR / "previous"
        version = core.version_of(previous)
        if version is None:
            ui.tell(text(ui.lang, "nothing"))
            return 1
        if core.data_format_of(previous) < core.data_format_of(app_dir):
            ui.tell(text(ui.lang, "data_format", version=version), error=True)
            return 1
        if not ui.ask(text(ui.lang, "ask_rollback", version=version, current=core.version_of(app_dir) or "?")):
            return 1
        plan = core.new_plan("rollback", "previous", core.version_of(app_dir) or "", version,
                             core.file_digest(previous / core.MANIFEST), language=ui.lang)
        operation.apply(plan)
        return 0
    except UpdateError as error:
        ui.tell(text(ui.lang, "failed", reason=reason_text(ui.lang, error)), error=True)
        return 1


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    options: dict[str, str] = {}
    flags = set()
    index = 0
    while index < len(arguments):
        name = arguments[index]
        if name in ("--apply", "--wait-pid", "--lang", "--app-dir") and index + 1 < len(arguments):
            options[name] = arguments[index + 1]
            index += 2
        elif name == "--recover":
            flags.add(name)
            index += 1
        else:
            return 2
    ui = Ui(language(options.get("--lang")))
    exe = Path(sys.executable).resolve()
    app_dir = Path(options["--app-dir"]).resolve() if "--app-dir" in options else app_folder(exe)
    if app_dir is None or not app_dir.is_dir():
        ui.tell(text(ui.lang, "plan"), error=True)
        return 2
    try:
        if getattr(sys, "frozen", False) and from_copy(exe, app_dir, arguments):
            return 0
    except UpdateError as error:
        ui.tell(text(ui.lang, "failed", reason=reason_text(ui.lang, error)), error=True)
        return 1
    except OSError:
        ui.tell(text(ui.lang, "failed", reason=text(ui.lang, "permission")), error=True)
        return 1
    if "--apply" in options:
        return apply(app_dir, Path(options["--apply"]), ui)
    wait = options.get("--wait-pid")
    return recover(app_dir, ui, ask="--recover" not in flags, wait_pid=int(wait) if wait and wait.isdigit() else None)


if __name__ == "__main__":
    raise SystemExit(main())
