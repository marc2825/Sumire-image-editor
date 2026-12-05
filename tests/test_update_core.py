"""In-place updates: the operation, and recovery when any step fails or is cut off.

Every test compares the whole app folder before and after: the user's files must never change,
and the app folder must hold exactly one version (the old or the new one), never a mix.
"""
import errno
import json
import os
import sys

import pytest

from sumire import update_core as core
from sumire.update_core import Operation, System, UpdateError
from update_support import Crash, FakeSystem, contents, folders, write_version

OLD = {
    "_internal/a.dll": b"old a",
    "_internal/sub/b.pyd": b"same b",
    "_internal/oldonly/c.dll": b"old only c",
    "docs/x.md": b"old docs",
    "README.txt": b"readme",
    "only_old.txt": b"only in the old version",
}
NEW = {
    "_internal/a.dll": b"new a",
    "_internal/sub/b.pyd": b"same b",
    "_internal/newonly/d.dll": b"new only d",
    "docs/x.md": b"new docs",
    "README.txt": b"readme",
    "only_new.txt": b"only in the new version",
    "updater/sumire-update.exe": b"updater",
}
USER = {
    "my notes.txt": b"the user's file",
    "_internal/user-plugin.dll": b"a file the user added inside",
    "mine/sub/data.bin": b"\x00\x01",
}


@pytest.fixture
def setup(tmp_path):
    app = tmp_path / "Sumire"
    old = write_version(app, "1.8.0", OLD)
    for name, data in USER.items():
        (app / name).parent.mkdir(parents=True, exist_ok=True)
        (app / name).write_bytes(data)
    (app / "empty folder of the user").mkdir()
    incoming = app / core.UPDATE_DIR / "incoming"
    new = write_version(incoming, "1.8.1", NEW)
    old_state = contents(app)
    plan = core.new_plan("update", "incoming", "1.8.0", "1.8.1", core.file_digest(incoming / core.MANIFEST))
    return app, plan, old_state, {**old, core.MANIFEST: (app / core.MANIFEST).read_bytes()}, \
        {**new, core.MANIFEST: (incoming / core.MANIFEST).read_bytes()}


def new_state(new_files):
    return {**new_files, **USER}


def assert_old(app, old_state, new_files):
    """Exactly as before, and the checked version still waiting in incoming for another try."""
    assert contents(app) == old_state
    assert contents(app / core.UPDATE_DIR / "incoming", skip_update=False) == new_files
    assert not (app / core.UPDATE_DIR / "swap").exists() or not any((app / core.UPDATE_DIR / "swap").rglob("*.*"))
    assert (app / "empty folder of the user").is_dir()
    assert core.interrupted(app) is None


def assert_new(app, old_files, new_files):
    assert contents(app) == new_state(new_files)
    assert contents(app / core.UPDATE_DIR / "previous", skip_update=False) == old_files
    assert not (app / core.UPDATE_DIR / "incoming").exists()
    assert not (app / core.UPDATE_DIR / "swap").exists()
    assert (app / "empty folder of the user").is_dir()
    assert core.interrupted(app) is None


# --- the normal operation --------------------------------------------------------------------------

def test_update_moves_only_the_versions_files_and_keeps_the_users(setup):
    app, plan, old_state, old_files, new_files = setup
    system = FakeSystem()
    record = Operation(app, system).apply(plan)
    assert record["state"] == core.DONE
    assert_new(app, old_files, new_files)
    assert not (app / "_internal/oldonly").exists()  # emptied folders of the old version are removed
    assert system.started == [("sumire.exe", ["--after-update", plan["token"]])]
    result = core.take_result(app)
    assert result["status"] == "ok" and result["from_version"] == "1.8.0" and result["to_version"] == "1.8.1"
    assert core.take_result(app) is None  # shown once
    assert not (app / core.UPDATE_DIR / "lock").exists()


def test_rollback_and_forward_again_keep_both_versions(setup):
    app, plan, old_state, old_files, new_files = setup
    Operation(app, FakeSystem()).apply(plan)
    previous = app / core.UPDATE_DIR / "previous"
    back = core.new_plan("rollback", "previous", "1.8.1", "1.8.0", core.file_digest(previous / core.MANIFEST))
    Operation(app, FakeSystem()).apply(back)
    assert contents(app) == old_state
    assert contents(previous, skip_update=False) == new_files
    forward = core.new_plan("rollback", "previous", "1.8.0", "1.8.1", core.file_digest(previous / core.MANIFEST))
    Operation(app, FakeSystem()).apply(forward)
    assert contents(app) == new_state(new_files)


def test_a_slow_start_is_not_a_failure(setup):
    app, plan, _old_state, old_files, new_files = setup
    Operation(app, FakeSystem(start="slow")).apply(plan)
    assert_new(app, old_files, new_files)


@pytest.mark.parametrize("mode", ["crash", "missing"])
def test_a_new_version_that_cannot_start_is_undone_and_the_old_one_started(setup, mode):
    app, plan, old_state, _old_files, new_files = setup
    system = FakeSystem(start=mode)
    with pytest.raises(UpdateError) as error:
        Operation(app, system).apply(plan)
    assert error.value.code == "start_failed"
    assert_old(app, old_state, new_files)
    assert system.started[-1] == ("sumire.exe", [])  # the old version again
    result = core.take_result(app)
    assert result["status"] == "undone" and result["reason"] == "start_failed"


# --- failures before anything moves ----------------------------------------------------------------

def test_other_running_copies_stop_the_update_before_anything_moves(setup):
    app, plan, old_state, _old_files, new_files = setup
    system = FakeSystem(running=[4242])
    with pytest.raises(UpdateError) as error:
        Operation(app, system).apply(plan)
    assert error.value.code == "running" and system.moves == 0 and system.journals == 0
    assert_old(app, old_state, new_files)


def test_the_app_that_does_not_exit_stops_the_update(setup, monkeypatch):
    app, plan, old_state, _old_files, new_files = setup
    monkeypatch.setattr(core, "EXIT_TIMEOUT", 0.05)
    system = FakeSystem(alive={777})
    system.wait_exit = System.wait_exit.__get__(system)
    plan["wait_pid"] = 777
    with pytest.raises(UpdateError) as error:
        Operation(app, system).apply(plan)
    assert error.value.code == "running" and system.moves == 0
    assert_old(app, old_state, new_files)


def test_a_file_of_the_user_where_the_new_version_puts_one_stops_the_update(setup):
    app, plan, old_state, _old_files, new_files = setup
    (app / "only_new.txt").write_bytes(b"mine")
    with pytest.raises(UpdateError) as error:
        Operation(app, FakeSystem()).apply(plan)
    assert error.value.code == "conflict" and error.value.paths == ["only_new.txt"]
    assert contents(app) == {**old_state, "only_new.txt": b"mine"}


def test_a_file_of_the_user_where_the_new_version_needs_a_folder_stops_the_update(setup):
    app, plan, old_state, _old_files, _new_files = setup
    (app / "_internal/newonly").write_bytes(b"mine")
    with pytest.raises(UpdateError) as error:
        Operation(app, FakeSystem()).apply(plan)
    assert error.value.code == "conflict" and "_internal/newonly" in error.value.paths


def test_a_damaged_download_stops_the_update(setup):
    app, plan, old_state, _old_files, _new_files = setup
    (app / core.UPDATE_DIR / "incoming/_internal/a.dll").write_bytes(b"changed on disk")
    with pytest.raises(UpdateError) as error:
        Operation(app, FakeSystem()).apply(plan)
    assert error.value.code == "corrupt" and "_internal/a.dll" in error.value.paths
    assert contents(app) == old_state


def test_a_listing_that_does_not_match_the_plan_stops_the_update(setup):
    app, plan, old_state, _old_files, _new_files = setup
    plan["source_manifest"] = "0" * 64
    with pytest.raises(UpdateError) as error:
        Operation(app, FakeSystem()).apply(plan)
    assert error.value.code == "corrupt"


@pytest.mark.parametrize("name", ["../outside.txt", "update/x.txt", "C:/x.txt", "a\\b.txt", "/abs.txt", "a/./b", ""])
def test_listings_cannot_reach_outside_the_folder(tmp_path, name):
    write_version(tmp_path, "1.8.0", {})
    with open(tmp_path / core.MANIFEST, "a", encoding="utf-8") as stream:
        stream.write(f"{'0' * 64}  {name}\n")
    with pytest.raises(UpdateError) as error:
        core.read_manifest(tmp_path)
    assert error.value.code == "manifest"


def test_a_folder_without_its_listing_is_not_updated(setup):
    app, plan, old_state, _old_files, _new_files = setup
    (app / core.MANIFEST).unlink()
    with pytest.raises(UpdateError) as error:
        Operation(app, FakeSystem()).apply(plan)
    assert error.value.code == "manifest"


def test_one_operation_at_a_time_and_a_lock_left_by_an_ended_process_is_taken_over(setup):
    app, plan, old_state, old_files, new_files = setup
    lock = app / core.UPDATE_DIR / "lock"
    lock.write_text(json.dumps({"pid": 999}), encoding="utf-8")
    with pytest.raises(UpdateError) as error:
        Operation(app, FakeSystem(alive={999})).apply(plan)
    assert error.value.code == "busy"
    assert_old(app, old_state, new_files)
    Operation(app, FakeSystem()).apply(plan)  # 999 has ended: its lock is stale
    assert_new(app, old_files, new_files)


def test_an_interrupted_operation_must_be_recovered_first(setup):
    app, plan, old_state, _old_files, new_files = setup
    with pytest.raises(Crash):
        Operation(app, FakeSystem(fail_move={3: Crash()})).apply(plan)
    with pytest.raises(UpdateError) as error:
        Operation(app, FakeSystem()).apply(plan)
    assert error.value.code == "interrupted"
    Operation(app, FakeSystem()).recover()
    assert_old(app, old_state, new_files)


# --- failures while files move: undone at once ---------------------------------------------------------

def fresh(tmp_path, index):
    folder = tmp_path / f"run{index}"
    folder.mkdir()
    return folder


def make(tmp_path):
    app = tmp_path / "Sumire"
    old = write_version(app, "1.8.0", OLD)
    for name, data in USER.items():
        (app / name).parent.mkdir(parents=True, exist_ok=True)
        (app / name).write_bytes(data)
    (app / "empty folder of the user").mkdir()
    incoming = app / core.UPDATE_DIR / "incoming"
    new = write_version(incoming, "1.8.1", NEW)
    plan = core.new_plan("update", "incoming", "1.8.0", "1.8.1", core.file_digest(incoming / core.MANIFEST))
    return app, plan, contents(app), {**old, core.MANIFEST: (app / core.MANIFEST).read_bytes()}, \
        {**new, core.MANIFEST: (incoming / core.MANIFEST).read_bytes()}


def totals(tmp_path):
    app, plan, *_ = make(fresh(tmp_path, "count"))
    system = FakeSystem()
    Operation(app, system).apply(plan)
    return system.moves, system.journals


@pytest.mark.parametrize("failure", [UpdateError("locked"), OSError(errno.EIO, "I/O error"),
                                     UpdateError("space"), FileNotFoundError("gone")])
def test_a_failed_move_at_any_point_puts_everything_back(tmp_path, failure):
    moves, _journals = totals(tmp_path)
    swap_moves = len(OLD) + 3 + len(NEW) + 3  # files out and in (with sumire.exe, build-info, listing)
    assert moves == swap_moves + 1  # and swap becomes previous (there is no older previous yet)
    for index in range(1, swap_moves + 1):
        app, plan, old_state, _old_files, new_files = make(fresh(tmp_path, index))
        with pytest.raises(UpdateError):
            Operation(app, FakeSystem(fail_move={index: failure})).apply(plan)
        assert_old(app, old_state, new_files)
        assert core.take_result(app)["status"] == "undone"


def test_a_file_held_for_a_moment_is_tried_again(setup, monkeypatch):
    app, plan, _old_state, old_files, new_files = setup
    system = FakeSystem()
    system.retries = 3
    calls = {"n": 0}
    real = os.rename

    def flaky(source, target):
        calls["n"] += 1
        if calls["n"] in (2, 3):
            raise PermissionError(errno.EACCES, "held by a scanner")
        real(source, target)
    monkeypatch.setattr(core.os, "rename", flaky)
    Operation(app, system).apply(plan)
    monkeypatch.setattr(core.os, "rename", real)
    assert_new(app, old_files, new_files)


def test_a_file_that_stays_locked_undoes_the_update(setup, monkeypatch):
    app, plan, old_state, _old_files, new_files = setup
    real = os.rename
    held = str(app.resolve() / "_internal" / "a.dll")

    def locked(source, target):
        if str(source) == held:
            raise PermissionError(errno.EACCES, "in use")
        real(source, target)
    monkeypatch.setattr(core.os, "rename", locked)
    with pytest.raises(UpdateError) as error:
        Operation(app, FakeSystem()).apply(plan)
    monkeypatch.setattr(core.os, "rename", real)
    assert error.value.code == "locked" and error.value.paths == [held]
    assert_old(app, old_state, new_files)


@pytest.mark.parametrize("failure", [UpdateError("space"), UpdateError("permission")])
def test_a_journal_that_cannot_be_written_stops_or_undoes_the_update(tmp_path, failure):
    _moves, journals = totals(tmp_path)
    for index in range(1, journals + 1):
        app, plan, old_state, old_files, new_files = make(fresh(tmp_path, index))
        system = FakeSystem(fail_journal={index: failure})
        try:
            Operation(app, system).apply(plan)
        except UpdateError:
            pass
        if core.journal(app) and core.journal(app)["state"] == core.DONE or (app / core.UPDATE_DIR / "previous").exists():
            assert contents(app) == new_state(new_files)
        else:
            assert contents(app) == old_state
        Operation(app, FakeSystem()).recover()  # whatever was left, nothing is half done
        state = contents(app)
        assert state in (old_state, new_state(new_files))


# --- power cuts: nothing runs after the cut; the next start recovers ---------------------------------------

def test_a_power_cut_at_any_move_is_recovered(tmp_path):
    moves, _journals = totals(tmp_path)
    for index in range(1, moves + 1):
        app, plan, old_state, old_files, new_files = make(fresh(tmp_path, index))
        system = FakeSystem(fail_move={index: Crash()})
        with pytest.raises(Crash):
            Operation(app, system).apply(plan)
        reached = system.states[-1]
        Operation(app, FakeSystem()).recover()
        if reached in (core.COMMITTING, core.STARTING):  # the new version had shown its window
            assert_new(app, old_files, new_files)
        else:
            assert_old(app, old_state, new_files)


def test_a_power_cut_at_any_journal_write_is_recovered(tmp_path):
    _moves, journals = totals(tmp_path)
    for index in range(1, journals + 1):
        app, plan, old_state, old_files, new_files = make(fresh(tmp_path, index))
        system = FakeSystem(fail_journal={index: Crash()})
        with pytest.raises(Crash):
            Operation(app, system).apply(plan)
        Operation(app, FakeSystem()).recover()
        assert contents(app) in (old_state, new_state(new_files))
        if contents(app) == old_state:
            assert_old(app, old_state, new_files)
        else:
            assert_new(app, old_files, new_files)


def test_a_power_cut_while_recovering_is_recovered_again(tmp_path):
    moves, _journals = totals(tmp_path)
    for first in range(2, moves - 2):
        for second in (1, 2, 3):
            app, plan, old_state, old_files, new_files = make(fresh(tmp_path, f"{first}-{second}"))
            with pytest.raises(Crash):
                Operation(app, FakeSystem(fail_move={first: Crash()})).apply(plan)
            try:
                Operation(app, FakeSystem(fail_move={second: Crash()})).recover()
            except Crash:
                pass
            Operation(app, FakeSystem()).recover()
            assert contents(app) in (old_state, new_state(new_files))
            assert core.interrupted(app) is None


def test_a_power_cut_while_the_new_version_starts(setup):
    app, plan, old_state, old_files, new_files = setup

    class CutAfterStart(FakeSystem):
        def start(self, exe, arguments):
            super().start(exe, arguments)
            raise Crash()
    with pytest.raises(Crash):
        Operation(app, CutAfterStart()).apply(plan)
    Operation(app, FakeSystem()).recover()  # its window had appeared: keep it
    assert_new(app, old_files, new_files)


def test_a_power_cut_before_the_new_version_showed_its_window(setup):
    app, plan, old_state, _old_files, new_files = setup

    class CutAtStart(FakeSystem):
        def start(self, exe, arguments):
            raise Crash()
    with pytest.raises(Crash):
        Operation(app, CutAtStart()).apply(plan)
    Operation(app, FakeSystem()).recover()
    assert_old(app, old_state, new_files)


def test_recovery_waits_for_running_copies(setup):
    app, plan, old_state, _old_files, new_files = setup
    with pytest.raises(Crash):
        Operation(app, FakeSystem(fail_move={4: Crash()})).apply(plan)
    with pytest.raises(UpdateError) as error:
        Operation(app, FakeSystem(running=[55])).recover()
    assert error.value.code == "running"
    assert core.interrupted(app) is not None
    Operation(app, FakeSystem()).recover()
    assert_old(app, old_state, new_files)


def test_nothing_to_recover(setup):
    app, *_ = setup
    assert Operation(app, FakeSystem()).recover() is None


# --- checks on the folder ------------------------------------------------------------------------------

@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="POSIX permissions")
def test_a_folder_that_cannot_be_written_is_reported(tmp_path):
    (tmp_path / "Sumire").mkdir()
    os.chmod(tmp_path / "Sumire", 0o555)
    try:
        with pytest.raises(UpdateError) as error:
            core.check_writable(tmp_path / "Sumire")
        assert error.value.code == "permission"
    finally:
        os.chmod(tmp_path / "Sumire", 0o755)


@pytest.mark.skipif(os.name != "nt", reason="Windows access control lists")
def test_a_folder_that_cannot_be_written_is_reported_on_windows(tmp_path):
    """Like Program Files for a normal user: writing is denied by the folder's access rules."""
    import subprocess
    folder = tmp_path / "Sumire"
    folder.mkdir()
    user = subprocess.run(["whoami"], check=True, capture_output=True, text=True).stdout.strip()
    subprocess.run(["icacls", str(folder), "/deny", f"{user}:(OI)(CI)(W,D,DC)"], check=True, capture_output=True)
    try:
        with pytest.raises(UpdateError) as error:
            core.check_writable(folder)
        assert error.value.code == "permission"
    finally:
        subprocess.run(["icacls", str(folder), "/remove:d", user], check=True, capture_output=True)
    core.check_writable(folder)  # and once allowed again, it passes and leaves nothing behind
    assert [path.name for path in (folder / "update").iterdir()] == []


def test_space_is_checked_before_anything_is_written(tmp_path, monkeypatch):
    class Usage:
        free = 10 * 1024 * 1024
    monkeypatch.setattr(core.shutil, "disk_usage", lambda _path: Usage())
    with pytest.raises(UpdateError) as error:
        core.check_space(tmp_path, 50 * 1024 * 1024)
    assert error.value.code == "space"
    Usage.free = 10 * 1024 * 1024 * 1024
    core.check_space(tmp_path, 50 * 1024 * 1024)


def test_journal_writes_report_a_full_disk(tmp_path, monkeypatch):
    def full(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(core.os, "fsync", full)
    with pytest.raises(UpdateError) as error:
        core.write_json(tmp_path / "journal.json", {"a": 1})
    assert error.value.code == "space"
    assert list(tmp_path.iterdir()) == []  # no temporary file left


def test_versions_are_three_plain_numbers():
    assert core.version_tuple("1.10.0") > core.version_tuple("1.9.9")
    for text in ("1.8", "1.8.0.1", "v1.8.0", "1.8.x", "1.8.-1", "１.8.0"):
        with pytest.raises(ValueError):
            core.version_tuple(text)


def test_plans_are_checked(setup):
    _app, plan, *_ = setup
    assert core.checked_plan(dict(plan)) == plan
    for change in ({"format": 99}, {"operation": "delete"}, {"source": "../x"}, {"token": "x"}, {"to_version": None}):
        with pytest.raises(UpdateError):
            core.checked_plan({**plan, **change})


def test_process_checks_on_this_system():
    assert core.process_alive(os.getpid())
    assert not core.process_alive(0)
    assert core.processes_in(core.Path(sys.executable).parent, {os.getpid()}) == [] or os.name == "nt"
