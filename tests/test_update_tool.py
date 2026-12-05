"""``sumire-update.exe``: what it does with the app's plan, after a stop, and when the app will not start.

It is built without Qt, Pillow or cryptography and must stay that way: it has to run when the app's
own files are damaged or half replaced.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from sumire import update_core as core
from sumire import update_tool as tool
from sumire.update_core import Operation
from update_support import Crash, FakeSystem, contents, write_version

OLD = {"_internal/a.dll": b"old a", "updater/sumire-update.exe": b"tool old"}
NEW = {"_internal/a.dll": b"new a", "_internal/n.dll": b"new", "updater/sumire-update.exe": b"tool new"}
USER = {"mine.txt": b"the user's"}


class AppFolder(type(Path())):
    """The app folder, and the times the updater started the app (``started``)."""


@pytest.fixture
def app(tmp_path, monkeypatch):
    folder = AppFolder(tmp_path / "Sumire")
    write_version(folder, "1.8.0", OLD)
    (folder / "mine.txt").write_bytes(USER["mine.txt"])
    write_version(folder / "update/incoming", "1.8.1", NEW)
    started = []
    monkeypatch.setattr(tool, "start_app", lambda app_dir: started.append(app_dir) or True)
    folder.started = started
    return folder


def plan_for(app, operation="update", source="incoming", **changes):
    digest = core.file_digest(app / "update" / source / core.MANIFEST)
    value = core.new_plan(operation, source, "1.8.0", "1.8.1", digest, wait_pid=None, **changes)
    core.write_json(app / "update/plan.json", value)
    return app / "update/plan.json"


def ui(answer=None):
    return tool.Ui("ja", answer)


def test_the_updater_needs_nothing_but_the_standard_library():
    code = ("import sys; import sumire.update_tool; "
            "bad = sorted(m for m in sys.modules if m.split('.')[0] in ('PySide6', 'shiboken6', 'PIL', 'cryptography')); "
            "print(bad)")
    output = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                            cwd=Path(__file__).resolve().parents[1]).stdout
    assert output.strip() == "[]"


@pytest.mark.parametrize("path, expected", [
    ("Sumire/update/tool/sumire-update.exe", "Sumire"),
    ("Sumire/updater/sumire-update.exe", "Sumire"),
    ("Sumire/update/previous/updater/sumire-update.exe", "Sumire"),
    ("update/Sumire/updater/sumire-update.exe", "update/Sumire"),   # a folder above that happens to be named update
    ("Sumire/other/sumire-update.exe", None),
])
def test_the_app_folder_is_found_from_where_the_updater_is(tmp_path, path, expected):
    found = tool.app_folder(tmp_path / path)
    assert found == (tmp_path / expected if expected else None)


def test_every_message_exists_in_every_language():
    names = set(tool.TEXTS["ja"])
    for lang, texts in tool.TEXTS.items():
        assert set(texts) == names, lang
        for name, value in texts.items():
            assert value.strip(), (lang, name)


# --- --apply -------------------------------------------------------------------------------------------

def test_applying_the_plan(app):
    system = FakeSystem()
    before, new = contents(app), contents(app / "update/incoming")
    assert tool.apply(app, plan_for(app), ui(), system) == 0
    assert contents(app) == {**new, **USER}
    assert contents(app / "update/previous") == {k: v for k, v in before.items() if k not in USER}
    assert app.started == []  # the updater started the new version itself (with --after-update)
    assert system.started[0][1][0] == "--after-update"


@pytest.mark.parametrize("problem, shown", [("conflict", False), ("running", True), ("plan", False), ("busy", True)])
def test_when_nothing_could_move_the_app_starts_again_and_says_why(app, problem, shown, monkeypatch):
    system = FakeSystem()
    plan = plan_for(app)
    if problem == "conflict":
        (app / "_internal/n.dll").write_bytes(b"a file of the user's in the way")
    elif problem == "running":
        system.running_pids = [4321]
    elif problem == "plan":
        plan.write_text("{damaged", encoding="utf-8")
    elif problem == "busy":
        core.write_json(app / "update/lock", {"pid": 999, "started": 0})
        system.alive_pids = {999}
    before = contents(app)
    shown_before = ui()
    assert tool.apply(app, plan, shown_before, system) == 1
    assert contents(app) == before
    result = core.read_json(app / "update/result.json")
    if problem == "busy":
        assert result is None  # the result of the operation that runs is its own
    else:
        assert result["status"] == "failed" and result["reason"] == problem
    assert bool(shown_before.shown) is shown
    assert (app.started == []) is shown  # either the user is told now, or the app starts and tells them


def test_a_failure_after_files_moved_is_undone_and_the_old_version_starts(app):
    before = contents(app)
    system = FakeSystem(fail_move={6: core.UpdateError("locked", ["x"])})
    shown = ui()
    assert tool.apply(app, plan_for(app), shown, system) == 1
    assert contents(app) == before
    assert core.read_json(app / "update/result.json")["status"] == "undone"
    assert app.started == [app] and shown.shown == []


def test_a_new_version_that_does_not_start_is_undone_by_the_operation(app):
    before = contents(app)
    system = FakeSystem(start="crash")
    assert tool.apply(app, plan_for(app), ui(), system) == 1
    assert contents(app) == before
    assert system.started[-1] == ("sumire.exe", [])  # the old version, started again
    assert app.started == []


def test_a_result_of_an_earlier_operation_is_not_mistaken_for_this_one(app):
    core.write_json(app / "update/result.json", {"status": "undone", "reason": "old"})
    system = FakeSystem(running=[1])
    tool.apply(app, plan_for(app), ui(), system)
    assert core.read_json(app / "update/result.json")["reason"] == "running"


def test_tidying_up_that_fails_after_the_new_version_started_is_left_for_its_next_start(app):
    system = FakeSystem()
    plan = plan_for(app)
    moves = len(OLD) + 3 + len(NEW) + 3
    system.fail_move = {moves + 1: core.UpdateError("locked", ["update/previous"])}
    shown = ui()
    core.write_json(app / "update/previous/build-info.json", {"package_version": "1.7.0"})  # makes commit move it
    assert tool.apply(app, plan, shown, system) == 0
    assert shown.shown == []
    assert core.interrupted(app)["state"] == core.COMMITTING
    assert Operation(app, FakeSystem()).recover()["state"] == core.DONE
    assert (app / "_internal/n.dll").read_bytes() == b"new"


# --- --recover and the updater started by hand ------------------------------------------------------------

def stopped(app, at_move):
    """An update cut off (power cut) at one of its moves."""
    system = FakeSystem(fail_move={at_move: Crash()})
    with pytest.raises(Crash):
        Operation(app, system).apply(core.read_json(plan_for(app)))


def test_recovery_after_a_stop_puts_the_old_version_back_and_starts_it(app):
    before = contents(app)
    stopped(app, 5)
    assert core.interrupted(app) is not None
    shown = ui()
    assert tool.recover(app, shown, ask=False, system=FakeSystem()) == 0
    assert contents(app) == before and core.interrupted(app) is None
    assert app.started == [app]
    assert shown.shown == [tool.text("ja", "recovered")]


def test_recovery_by_hand_asks_first(app):
    before = contents(app)
    stopped(app, 3)
    after_stop = contents(app)
    assert tool.recover(app, ui(answer=False), ask=True, system=FakeSystem()) == 1
    assert contents(app) == after_stop and core.interrupted(app) is not None
    assert tool.recover(app, ui(answer=True), ask=True, system=FakeSystem()) == 0
    assert contents(app) == before


def test_recovery_that_cannot_close_the_journal_does_not_start_the_app_again_and_again(app):
    stopped(app, 4)

    class FullDisk(FakeSystem):
        def write_journal(self, folder, value):
            if value["state"] == core.ROLLED_BACK:
                raise core.UpdateError("space")
            super().write_journal(folder, value)
    shown = ui()
    assert tool.recover(app, shown, ask=False, system=FullDisk()) == 1
    assert app.started == []
    assert shown.shown and tool.text("ja", "broken") in shown.shown[0]


def test_recovery_with_nothing_to_do_just_starts_the_app(app):
    assert tool.recover(app, ui(), ask=False, system=FakeSystem()) == 0
    assert app.started == [app]


def test_by_hand_with_nothing_kept_it_explains_what_to_do(app):
    shown = ui(answer=True)
    assert tool.recover(app, shown, ask=True, system=FakeSystem()) == 1
    assert shown.shown == [tool.text("ja", "nothing")]


def test_by_hand_it_goes_back_to_the_previous_version(app):
    tool.apply(app, plan_for(app), ui(), FakeSystem())
    updated = contents(app)
    shown = ui(answer=True)
    assert tool.recover(app, shown, ask=True, system=FakeSystem()) == 0
    assert (app / "_internal/a.dll").read_bytes() == b"old a" and not (app / "_internal/n.dll").exists()
    assert (app / "mine.txt").read_bytes() == USER["mine.txt"]
    assert contents(app / "update/previous") == {k: v for k, v in updated.items() if k not in USER}
    assert "1.8.0" in shown.shown[0]


def test_by_hand_it_works_when_the_apps_own_files_are_damaged(app):
    tool.apply(app, plan_for(app), ui(), FakeSystem())
    (app / "_internal/a.dll").unlink()           # a virus scanner removed a file of the new version
    (app / "sumire.exe").write_bytes(b"broken")
    assert tool.recover(app, ui(answer=True), ask=True, system=FakeSystem()) == 0
    assert (app / "_internal/a.dll").read_bytes() == b"old a"
    assert (app / "sumire.exe").read_bytes() == b"exe 1.8.0"


def test_by_hand_it_refuses_a_version_that_cannot_read_the_data(app):
    tool.apply(app, plan_for(app), ui(), FakeSystem())
    info = json.loads((app / "build-info.json").read_text(encoding="utf-8"))
    info["data_format"] = 2
    (app / "build-info.json").write_text(json.dumps(info), encoding="utf-8")
    shown = ui(answer=True)
    assert tool.recover(app, shown, ask=True, system=FakeSystem()) == 1
    assert (app / "_internal/n.dll").exists()
    assert shown.shown == [tool.text("ja", "data_format", version="1.8.0")]


def test_by_hand_going_back_is_refused_while_sumire_runs(app):
    tool.apply(app, plan_for(app), ui(), FakeSystem())
    before = contents(app)
    shown = ui(answer=True)
    assert tool.recover(app, shown, ask=True, system=FakeSystem(running=[55])) == 1
    assert contents(app) == before
    assert tool.text("ja", "running") in shown.shown[-1]


# --- the command line --------------------------------------------------------------------------------------

def test_unknown_arguments_are_refused():
    assert tool.main(["--delete-everything"]) == 2
    assert tool.main(["--apply"]) == 2


def test_the_command_line_runs_a_plan(app, monkeypatch):
    calls = []
    monkeypatch.setattr(tool, "apply", lambda app_dir, plan, shown: calls.append(("apply", app_dir, plan)) or 0)
    monkeypatch.setattr(tool, "recover", lambda app_dir, shown, ask, wait_pid: calls.append(("recover", ask, wait_pid)) or 0)
    assert tool.main(["--apply", "p.json", "--app-dir", str(app), "--lang", "en"]) == 0
    assert tool.main(["--recover", "--wait-pid", "77", "--app-dir", str(app)]) == 0
    assert tool.main(["--app-dir", str(app)]) == 0
    assert calls == [("apply", app.resolve(), Path("p.json")), ("recover", False, 77), ("recover", True, None)]


def test_the_shipped_updater_copies_itself_to_update_tool_and_starts_the_copy(app, monkeypatch):
    started = []
    monkeypatch.setattr(core, "start_detached", lambda command, cwd: started.append((command, cwd)))
    exe = app / "updater" / "sumire-update.exe"
    (app / "update/tool").mkdir(parents=True)
    (app / "update/tool/stale.dll").write_bytes(b"an older copy")
    assert tool.from_copy(exe, app, ["--recover"]) is True
    assert (app / "update/tool/sumire-update.exe").read_bytes() == b"tool old"
    assert not (app / "update/tool/stale.dll").exists() and not (app / "update/tool.partial").exists()
    assert started == [([str(app / "update/tool/sumire-update.exe"), "--recover", "--app-dir", str(app)], app / "update/tool")]
    assert tool.from_copy(app / "update/tool/sumire-update.exe", app, []) is False  # already the copy


def test_the_copy_in_use_by_a_running_operation_is_left_alone(app, monkeypatch):
    started = []
    monkeypatch.setattr(core, "start_detached", lambda command, cwd: started.append(command))
    (app / "update/tool").mkdir(parents=True)
    (app / "update/tool/sumire-update.exe").write_bytes(b"running copy")
    core.write_json(app / "update/lock", {"pid": 4242, "started": 0})
    with pytest.raises(core.UpdateError) as error:
        tool.from_copy(app / "updater" / "sumire-update.exe", app, [], FakeSystem(alive={4242}))
    assert error.value.code == "busy" and started == []
    assert (app / "update/tool/sumire-update.exe").read_bytes() == b"running copy"


def test_double_clicking_during_an_update_says_another_update_is_running(app, monkeypatch):
    monkeypatch.setattr(tool.sys, "frozen", True, raising=False)
    monkeypatch.setattr(tool.sys, "executable", str(app / "updater" / "sumire-update.exe"))
    monkeypatch.setattr(core.System, "alive", lambda self, pid: pid == 4242)
    core.write_json(app / "update/lock", {"pid": 4242, "started": 0})
    shown = []
    monkeypatch.setattr(tool.Ui, "tell", lambda self, message, error=False: shown.append(message))
    assert tool.main(["--lang", "en"]) == 1
    assert shown == [tool.text("en", "failed", reason=tool.text("en", "busy"))]
    assert not (app / "update/tool").exists()
