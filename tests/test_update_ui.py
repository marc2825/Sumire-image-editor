"""The 「更新」 page and what the app does about updates at start and exit (the steps themselves are faked)."""
import threading

import pytest
from PySide6.QtWidgets import QMessageBox

from sumire import DISPLAY_VERSION
from sumire import update_core as core
from sumire import update_service as service
from sumire import update_ui
from sumire import workspace_tabs
from sumire.update_core import UpdateError
from sumire.update_net import Release
from sumire.window import Window
from sumire.workspace_tabs import WorkspaceWindow

RELEASE = Release("1.8.1", "https://github.com/marc2825/Sumire-image-editor/releases/tag/v1.8.1", "- ペンを追加",
                  "2026-12-20T00:00:00Z", {})


@pytest.fixture
def window(qtbot):
    window = Window()
    qtbot.addWidget(window)
    return window


@pytest.fixture
def env(tmp_path):
    return service.Environment(tmp_path / "Sumire", "1.8.0", tmp_path / "profile", "ja")


@pytest.fixture
def panel(qtbot, window, env, monkeypatch):
    monkeypatch.setattr(service, "previous", lambda environment: None)
    panel = update_ui.UpdatePanel(window, None, env)
    qtbot.addWidget(panel)
    return panel


def found(newer=True, reason=None, changed=()):
    return service.Check(RELEASE, newer, reason, 49_000_000, changed)


def settle(qtbot, panel):
    qtbot.waitUntil(lambda: panel.job is None, timeout=5000)


def test_the_settings_have_an_update_page(qtbot, window):
    from sumire.settings_dialog import SettingsDialog
    dialog = SettingsDialog(window)
    qtbot.addWidget(dialog)
    assert "更新" in dialog.PAGES and dialog.PAGES[-1] == "情報"
    assert dialog.update_panel.check_button.text() == "更新を確認"
    assert dialog.update_panel.update_button.isHidden()
    assert DISPLAY_VERSION in dialog.update_panel.version.text()
    dialog.done(0)


def test_nothing_is_sent_before_a_button_is_pressed(qtbot, window, monkeypatch):
    from sumire import update_net
    monkeypatch.setattr(update_net, "opener", lambda: pytest.fail("no request may be made"))
    from sumire.settings_dialog import SettingsDialog
    dialog = SettingsDialog(window)
    qtbot.addWidget(dialog)
    dialog.open_page("更新")
    dialog.done(0)


def test_a_newer_version_is_shown_with_its_notes(qtbot, panel, monkeypatch):
    monkeypatch.setattr(service, "check", lambda environment, cancel=None: found(changed=("_internal/Qt6Core.dll",)))
    panel.check_button.click()
    settle(qtbot, panel)
    assert "1.8.1" in panel.status.text() and "49.0 MB" in panel.status.text() and "2026-12-20" in panel.status.text()
    assert "差し替えたファイル（1個" in panel.status.text()
    assert not panel.update_button.isHidden() and panel.update_button.isEnabled()
    assert not panel.notes.isHidden() and "ペン" in panel.notes.toPlainText()
    assert not panel.page_button.isHidden()


def test_the_latest_version_needs_nothing(qtbot, panel, monkeypatch):
    monkeypatch.setattr(service, "check", lambda environment, cancel=None: found(newer=False))
    panel.check_button.click()
    settle(qtbot, panel)
    assert "最新の版です" in panel.status.text() and panel.update_button.isHidden()


@pytest.mark.parametrize("reason", ["unsigned", "no_keys", "permission", "development"])
def test_a_version_that_cannot_be_installed_from_the_app_points_to_the_release_page(qtbot, panel, monkeypatch, reason):
    monkeypatch.setattr(service, "check", lambda environment, cancel=None: found(reason=reason))
    panel.check_button.click()
    settle(qtbot, panel)
    assert update_ui.reason_text(reason) in panel.status.text()
    assert panel.update_button.isHidden() and not panel.page_button.isHidden()


@pytest.mark.parametrize("code", ["offline", "rate_limited", "bad_response", "unexpected"])
def test_a_check_that_fails_says_why_and_can_be_repeated(qtbot, panel, monkeypatch, code):
    def fail(environment, cancel=None):
        if code == "unexpected":
            raise RuntimeError("a bug")
        raise UpdateError(code)
    monkeypatch.setattr(service, "check", fail)
    panel.check_button.click()
    settle(qtbot, panel)
    assert panel.status.text() == update_ui.reason_text(code)
    assert panel.check_button.isEnabled() and panel.progress.isHidden()


def test_download_and_update_shows_progress_then_closes_sumire(qtbot, panel, window, monkeypatch):
    monkeypatch.setattr(service, "check", lambda environment, cancel=None: found())
    release_download = threading.Event()
    seen = []

    def prepare(environment, check, cancel=None, report=None):
        report("download", 25_000_000, 49_000_000)
        release_download.wait(5)
        report("self_test", 0, 0)
        return service.Prepared("1.8.1", "a" * 64)
    plan = {"operation": "update", "to_version": "1.8.1"}
    monkeypatch.setattr(service, "prepare", prepare)
    monkeypatch.setattr(service, "hand_over", lambda environment, operation, prepared=None: seen.append((operation, prepared)) or plan)
    closed = []
    monkeypatch.setattr(window, "close", lambda: closed.append(True))
    panel.check_button.click()
    settle(qtbot, panel)
    panel.update_button.click()
    qtbot.waitUntil(lambda: panel.progress.maximum() == 1000)
    assert panel.progress.value() == 510 and "25.0 MB / 49.0 MB" in panel.progress.format()
    assert not panel.cancel_button.isHidden() and not panel.check_button.isEnabled()
    release_download.set()
    settle(qtbot, panel)
    qtbot.waitUntil(lambda: closed == [True])
    assert window.pending_update == plan and seen == [("update", service.Prepared("1.8.1", "a" * 64))]


def test_a_download_can_be_cancelled(qtbot, panel, window, monkeypatch):
    monkeypatch.setattr(service, "check", lambda environment, cancel=None: found())
    started = threading.Event()

    def prepare(environment, check, cancel=None, report=None):
        started.set()
        if cancel.wait(5):
            raise UpdateError("cancelled")
        return service.Prepared("1.8.1", "a" * 64)
    monkeypatch.setattr(service, "prepare", prepare)
    monkeypatch.setattr(service, "hand_over", lambda *args, **kwargs: pytest.fail("not after cancelling"))
    panel.check_button.click()
    settle(qtbot, panel)
    panel.update_button.click()
    assert started.wait(5)
    panel.cancel_button.click()
    settle(qtbot, panel)
    assert panel.status.text() == "取り消しました。"
    assert getattr(window, "pending_update", None) is None
    assert panel.update_button.isEnabled()  # it can be started again


def test_closing_the_settings_cancels_a_download(qtbot, window, monkeypatch):
    from sumire.settings_dialog import SettingsDialog
    monkeypatch.setattr(service, "check", lambda environment, cancel=None: found())
    stopped = threading.Event()

    def prepare(environment, check, cancel=None, report=None):
        if cancel.wait(5):
            stopped.set()
            raise UpdateError("cancelled")
        return service.Prepared("1.8.1", "a" * 64)
    monkeypatch.setattr(service, "prepare", prepare)
    monkeypatch.setattr(service, "unavailable", lambda environment: None)
    dialog = SettingsDialog(window)
    qtbot.addWidget(dialog)
    panel = dialog.update_panel
    panel.check_button.click()
    settle(qtbot, panel)
    panel.update_button.click()
    dialog.done(0)
    assert stopped.wait(5)
    qtbot.wait(50)  # the late result reaches nothing that was deleted
    assert getattr(window, "pending_update", None) is None


def test_going_back_asks_once_and_closes_sumire(qtbot, window, env, monkeypatch):
    monkeypatch.setattr(service, "previous", lambda environment: service.Previous("1.7.0", None))
    panel = update_ui.UpdatePanel(window, None, env)
    qtbot.addWidget(panel)
    assert panel.rollback_button.text() == "1.7.0に戻す…" and panel.rollback_button.isEnabled()
    asked = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: asked.append(box.text()) or QMessageBox.StandardButton.Ok)
    plan = {"operation": "rollback", "to_version": "1.7.0"}
    monkeypatch.setattr(service, "hand_over", lambda environment, operation, prepared=None: plan if operation == "rollback" else None)
    closed = []
    monkeypatch.setattr(window, "close", lambda: closed.append(True))
    panel.rollback_button.click()
    qtbot.waitUntil(lambda: closed == [True])
    assert asked == ["1.7.0に戻しますか？"] and window.pending_update == plan


def test_going_back_is_offered_only_when_the_data_can_be_read(qtbot, window, env, monkeypatch):
    monkeypatch.setattr(service, "previous", lambda environment: service.Previous("1.7.0", "data_format"))
    panel = update_ui.UpdatePanel(window, None, env)
    qtbot.addWidget(panel)
    assert not panel.rollback_button.isEnabled()
    assert update_ui.reason_text("data_format") in panel.previous_label.text()


# --- closing to update -------------------------------------------------------------------------------------

def test_closing_to_update_skips_the_quit_question_when_nothing_is_lost(qtbot, monkeypatch):
    monkeypatch.setitem(workspace_tabs.QUIT_CONFIRMATION, "enabled", True)
    host = WorkspaceWindow()
    qtbot.addWidget(host)
    asked = []
    monkeypatch.setattr(host, "confirm_quit", lambda: asked.append(True) or False)
    host.pending_update = {"operation": "update"}
    assert host.close()
    assert asked == [] and host.pending_update == {"operation": "update"}


def test_closing_to_update_asks_when_something_would_be_lost_and_cancelling_keeps_sumire(qtbot, monkeypatch):
    monkeypatch.setitem(workspace_tabs.QUIT_CONFIRMATION, "enabled", True)
    host = WorkspaceWindow()
    qtbot.addWidget(host)
    monkeypatch.setattr(host, "nothing_lost_on_quit", lambda: False)
    monkeypatch.setattr(host, "confirm_quit", lambda: False)
    host.pending_update = {"operation": "update"}
    assert not host.close()
    assert host.pending_update is None


def test_a_cancelled_close_forgets_the_update(qtbot):
    host = WorkspaceWindow()
    qtbot.addWidget(host)
    host.pending_update = {"operation": "update"}
    host.cancel_close()
    assert host.pending_update is None


# --- at start and at exit --------------------------------------------------------------------------------------

@pytest.fixture
def messages(monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda parent, title, text: shown.append(("info", text)))
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text: shown.append(("warning", text)))
    return shown


def test_at_start(env, messages, monkeypatch):
    actions = iter(["continue", "busy", "recover", "recover"])
    monkeypatch.setattr(service, "startup", lambda environment, after: next(actions))
    recoveries = []

    def start_recovery(environment):
        recoveries.append(environment)
        if len(recoveries) == 2:
            raise UpdateError("tool")
    monkeypatch.setattr(service, "start_recovery", start_recovery)
    assert update_ui.at_start(env, None) is True and messages == []
    assert update_ui.at_start(env, None) is False and messages[-1][0] == "info"
    assert update_ui.at_start(env, None) is False and recoveries == [env]
    assert update_ui.at_start(env, None) is True  # the updater could not start: this copy keeps running
    assert messages[-1][0] == "warning" and "sumire-update.exe" in messages[-1][1]


def test_the_new_version_reports_that_it_started_and_then_shows_the_result(qtbot, window, env, messages):
    (env.app_dir / "update").mkdir(parents=True)
    token = "c" * 32
    update_ui.after_show(window, env, token)
    assert core.started_marker(env.app_dir, token).exists()
    qtbot.wait(300)
    assert messages == []
    core.write_json(env.app_dir / "update/result.json", {"status": "ok", "operation": "update", "to_version": "1.8.1"})
    qtbot.waitUntil(lambda: messages != [], timeout=3000)
    assert messages == [("info", "Sumīre 1.8.1に更新しました。")]
    assert not (env.app_dir / "update/result.json").exists()


def test_a_result_waiting_from_an_undone_update_is_shown_once(qtbot, window, env, messages):
    core.write_json(env.app_dir / "update/result.json", {"status": "undone", "operation": "update",
                                                         "to_version": "1.8.1", "reason": "locked"})
    update_ui.after_show(window, env, None)
    assert messages and messages[0][0] == "warning" and update_ui.reason_text("locked") in messages[0][1]
    update_ui.after_show(window, env, None)
    assert len(messages) == 1


@pytest.mark.parametrize("result, succeeded, words", [
    ({"status": "ok", "operation": "update", "to_version": "1.8.1"}, True, "1.8.1に更新しました"),
    ({"status": "ok", "operation": "rollback", "to_version": "1.7.0"}, True, "1.7.0に戻しました"),
    ({"status": "undone", "to_version": "1.8.1", "reason": "start_failed"}, False, "元の版に戻しました"),
    ({"status": "undone", "to_version": "1.8.1", "reason": "interrupted"}, False, "途中で止まっていました"),
    ({"status": "failed", "to_version": "1.8.1", "reason": "running"}, False, "元の版のままです"),
])
def test_result_texts(result, succeeded, words):
    ok, text = update_ui.result_text(result)
    assert ok is succeeded and words in text


def test_after_exit_starts_the_updater_with_the_plan(env, messages, monkeypatch):
    calls = []
    monkeypatch.setattr(service, "keep_settings", lambda environment, version: calls.append(("keep", version)))
    monkeypatch.setattr(service, "start_tool", lambda environment, arguments: calls.append(("tool", arguments)))
    update_ui.after_exit(env, {"to_version": "1.8.1"})
    assert calls == [("keep", "1.8.1"), ("tool", ["--apply", str(env.app_dir / "update/plan.json"), "--lang", "ja"])]
    assert messages == []


def test_after_exit_starts_sumire_again_when_the_updater_cannot_start(env, messages, monkeypatch):
    monkeypatch.setattr(service, "keep_settings", lambda environment, version: None)

    def refuse(environment, arguments):
        raise UpdateError("tool")
    monkeypatch.setattr(service, "start_tool", refuse)
    restarted = []
    monkeypatch.setattr(core, "start_detached", lambda command, cwd: restarted.append(command))
    update_ui.after_exit(env, {"to_version": "1.8.1"})
    assert messages[0][0] == "warning" and update_ui.reason_text("tool") in messages[0][1]
    assert len(restarted) == 1


def test_every_reason_has_its_own_text():
    codes = ["offline", "rate_limited", "no_release", "network", "bad_response", "cancelled", "unsigned", "no_keys",
             "signature", "untrusted", "manifest", "keys", "not_newer", "corrupt", "self_test", "space", "permission",
             "development", "inside_update", "interrupted", "listing", "data_format", "no_previous", "tool", "running",
             "busy", "locked", "conflict", "start_failed", "broken", "plan"]
    texts = [update_ui.reason_text(code) for code in codes]
    assert len(set(texts)) == len(codes)
    assert "something_new" in update_ui.reason_text("something_new")
