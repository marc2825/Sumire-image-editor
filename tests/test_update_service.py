"""「更新を確認」 and 「ダウンロードして更新」 up to the hand-over to the updater, without the network.

A fake GitHub serves a signed release built in the test. Every failure must leave the app folder as
it was (the app keeps working) and must not keep half-done files; trying again must work.
"""
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import threading
import time
import warnings
import zipfile

import pytest

from sumire import update_core as core
from sumire import update_keys
from sumire import update_net as net
from sumire import update_service as service
from sumire import update_signing as signing
from sumire.preferences import settings_path
from sumire.update_core import Operation, UpdateError
from update_support import contents, new_key, sign, write_version

CURRENT, NEXT = "1.8.0", "1.8.1"
APP = {"_internal/a.dll": b"a 1.8.0", "updater/sumire-update.exe": b"tool 1.8.0", "updater/_internal/t.dll": b"tool lib"}
NEW = {"_internal/a.dll": b"a 1.8.1", "_internal/new.dll": b"new in 1.8.1", "updater/sumire-update.exe": b"tool 1.8.1",
       "updater/_internal/t.dll": b"tool lib"}
USER = {"my notes.txt": b"mine"}


class Response(io.BytesIO):
    def __init__(self, data, fail_after=None):
        super().__init__(data)
        self.fail_after = fail_after

    def read(self, size=-1):
        if self.fail_after is not None and self.tell() >= self.fail_after:
            raise ConnectionResetError("dropped")
        return super().read(size)


class GitHub:
    """Answers the API and the release files; counts what was asked for."""

    def __init__(self):
        self.files = {}
        self.broken = {}
        self.requests = []
        self.version = NEXT
        self.release_changes = {}

    def url(self, name):
        return f"{net.DOWNLOADS}v{self.version}/{name}"

    def release(self):
        assets = [{"name": name, "size": len(data), "browser_download_url": self.url(name),
                   "digest": "sha256:" + hashlib.sha256(data).hexdigest()} for name, data in self.files.items()]
        return {"tag_name": f"v{self.version}", "html_url": f"{net.RELEASES}/tag/v{self.version}", "draft": False,
                "prerelease": False, "body": "notes", "published_at": "2026-12-20T00:00:00Z", "assets": assets,
                **self.release_changes}

    def open(self, request, timeout=None):
        url = request.full_url
        self.requests.append(url)
        name = url.rsplit("/", 1)[-1]
        if url in self.broken:
            answer = self.broken[url]
            if isinstance(answer, BaseException):
                raise answer
            return answer()
        if url == net.LATEST:
            return Response(json.dumps(self.release()).encode())
        return Response(self.files[name])

    def count(self, name):
        return sum(1 for url in self.requests if url.endswith("/" + name))


def zip_folder(folder, *, extra=(), prefix="Sumire/", symlink=None):
    buffer = io.BytesIO()
    with warnings.catch_warnings(), zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        warnings.simplefilter("ignore")  # the duplicate name is the point of one test
        bundle.writestr(prefix, b"")  # a folder entry, as zip tools write them
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                bundle.writestr(prefix + path.relative_to(folder).as_posix(), path.read_bytes())
        for name, data in extra:
            bundle.writestr(name, data)
        if symlink:
            info = zipfile.ZipInfo(prefix + symlink)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            bundle.writestr(info, "../../outside")
    return buffer.getvalue()


def zip_totals(data):
    if not zipfile.is_zipfile(io.BytesIO(data)):
        return 1, 1
    with zipfile.ZipFile(io.BytesIO(data)) as bundle:
        entries = [entry for entry in bundle.infolist() if not entry.is_dir()]
        return sum(entry.file_size for entry in entries), len(entries)


@pytest.fixture
def keys(monkeypatch):
    found = {"signing": new_key(), "recovery": new_key(), "other": new_key()}
    monkeypatch.setattr(update_keys, "SIGNING_KEYS", (signing.key_line(found["signing"][1]),))
    monkeypatch.setattr(update_keys, "RECOVERY_KEYS", (signing.key_line(found["recovery"][1]),))
    return found


@pytest.fixture
def github(monkeypatch):
    server = GitHub()
    monkeypatch.setattr(net, "opener", lambda: server)
    return server


@pytest.fixture
def world(tmp_path, keys, github):
    app = tmp_path / "Sumire"
    write_version(app, CURRENT, APP)
    for name, data in USER.items():
        (app / name).write_bytes(data)
    built = tmp_path / "built"
    write_version(built, NEXT, NEW)
    env = service.Environment(app, CURRENT, settings_path().parent, "ja")
    settings_path().write_text('{"language": "ja"}', encoding="utf-8")
    tests = []

    def self_test(exe, folder, cancel=None):
        assert exe.is_file() and exe.parent.name == "incoming.partial"
        tests.append(exe)

    world = type("World", (), {})()
    world.app, world.built, world.env, world.github, world.keys, world.self_tests = app, built, env, github, keys, tests
    world.self_test = self_test
    world.before = contents(app)
    world.publish = lambda **options: publish(world, **options)
    world.publish()
    return world


def publish(world, *, archive=None, signer="signing", changes=None, version=NEXT):
    """Put a release on the fake GitHub: the ZIP and its signed description."""
    archive = zip_folder(world.built) if archive is None else archive
    unpacked, files = zip_totals(archive)
    document = signing.manifest_document(version, len(archive), hashlib.sha256(archive).hexdigest(), unpacked, files)
    if changes:
        document = json.dumps({**json.loads(document), **changes}).encode()
    world.github.version = version
    world.github.files = {signing.zip_name(version): archive, service.UPDATE_MANIFEST: document,
                          service.UPDATE_MANIFEST + ".sig": sign(world.keys[signer][0], document, signing.UPDATE_NAMESPACE).encode(),
                          f"Sumire-v{version}-qt-pyside6-source.zip": b"qt sources"}
    return archive


def leftovers(app):
    folder = app / core.UPDATE_DIR
    return sorted(path.name for path in folder.iterdir()) if folder.exists() else []


def prepare(world, **options):
    found = service.check(world.env)
    return service.prepare(world.env, found, self_test=options.pop("self_test", world.self_test), **options)


# --- 「更新を確認」 -----------------------------------------------------------------------------------------

def test_a_check_is_one_request_and_tells_what_it_found(world):
    found = service.check(world.env)
    assert world.github.requests == [net.LATEST]
    assert found.newer and found.reason is None and found.release.version == NEXT
    assert found.size == len(world.github.files[signing.zip_name(NEXT)])
    assert found.changed == ()
    assert contents(world.app) == world.before


def test_the_same_or_an_older_version_is_not_offered(world):
    world.github.version = CURRENT
    assert not service.check(world.env).newer
    world.github.version = "1.7.9"
    assert not service.check(world.env).newer


def test_a_release_without_a_signed_description_cannot_be_installed(world):
    del world.github.files[service.UPDATE_MANIFEST + ".sig"]
    found = service.check(world.env)
    assert found.newer and found.reason == "unsigned"


def test_a_build_without_keys_only_checks(world, monkeypatch):
    monkeypatch.setattr(update_keys, "SIGNING_KEYS", ())
    monkeypatch.setattr(update_keys, "RECOVERY_KEYS", ())
    found = service.check(world.env)
    assert found.newer and found.reason == "no_keys"
    with pytest.raises(UpdateError) as error:
        service.prepare(world.env, found, self_test=world.self_test)
    assert error.value.code == "no_keys"
    assert leftovers(world.app) == []


def test_running_from_python_only_checks(world):
    env = service.Environment(None, CURRENT, world.env.profile)
    found = service.check(env)
    assert found.newer and found.reason == "development"


def test_replaced_qt_files_are_reported_before_updating(world):
    (world.app / "_internal/a.dll").write_bytes(b"a replaced by the user")
    assert service.check(world.env).changed == ("_internal/a.dll",)


@pytest.mark.parametrize("problem, code", [("offline", "offline"), ("rate", "rate_limited")])
def test_a_check_that_fails_changes_nothing(world, problem, code):
    import urllib.error
    world.github.broken[net.LATEST] = (urllib.error.URLError("no network") if problem == "offline"
                                       else urllib.error.HTTPError(net.LATEST, 403, "limit", {}, None))
    with pytest.raises(UpdateError) as error:
        service.check(world.env)
    assert error.value.code == code
    assert contents(world.app) == world.before and leftovers(world.app) == []


# --- 「ダウンロードして更新」 --------------------------------------------------------------------------------

def test_preparing_downloads_checks_unpacks_and_tests_without_touching_the_app(world):
    stages = []
    prepared = prepare(world, report=lambda stage, done, total: stages.append((stage, done, total)))
    incoming = world.app / "update/incoming"
    assert prepared.version == NEXT
    assert contents(incoming) == contents(world.built)
    assert prepared.source_manifest == core.file_digest(incoming / core.MANIFEST)
    assert len(world.self_tests) == 1
    assert contents(world.app) == world.before
    assert leftovers(world.app) == ["incoming", "prepared.json"]
    names = [stage for stage, _, _ in stages]
    assert names[0] == "verify" and "download" in names and names[-1] == "self_test"
    size = len(world.github.files[signing.zip_name(NEXT)])
    assert ("download", size, size) in stages


def test_a_prepared_version_is_used_again(world):
    prepare(world)
    prepare(world)
    assert world.github.count(signing.zip_name(NEXT)) == 1 and len(world.self_tests) == 1


def test_a_prepared_version_that_changed_is_downloaded_again(world):
    prepare(world)
    (world.app / "update/incoming/_internal/new.dll").write_bytes(b"changed")
    prepare(world)
    assert world.github.count(signing.zip_name(NEXT)) == 2
    assert contents(world.app / "update/incoming") == contents(world.built)


@pytest.mark.parametrize("problem", ["untrusted", "recovery_key", "tampered", "bigger", "older", "other_app",
                                     "other_platform", "wrong_file", "github_digest", "zip_changed"])
def test_releases_whose_signature_or_description_do_not_match(world, problem):
    archive = world.github.files[signing.zip_name(NEXT)]
    if problem == "untrusted":
        world.publish(signer="other")
    elif problem == "recovery_key":
        world.publish(signer="recovery")  # a recovery key signs key lists, not releases
    elif problem == "tampered":
        world.github.files[service.UPDATE_MANIFEST] = world.github.files[service.UPDATE_MANIFEST].replace(b'"1.8.1"', b'"1.8.2"')
    elif problem == "bigger":
        world.publish(changes={"size": len(archive) + 1})
    elif problem == "older":
        world.publish(version="1.7.5")
        world.github.version = NEXT  # offered as 1.8.1, signed as 1.7.5
    elif problem == "other_app":
        world.publish(changes={"app": "Other"})
    elif problem == "other_platform":
        world.publish(changes={"platform": "linux64"})
    elif problem == "wrong_file":
        world.publish(changes={"file": "Sumire-v1.8.1-win64-other.zip"})
    elif problem == "github_digest":
        original = world.github.release
        world.github.release = lambda: {**original(), "assets": [
            {**asset, "digest": "sha256:" + "0" * 64} if asset["name"].endswith(".zip") else asset
            for asset in original()["assets"]]}
    elif problem == "zip_changed":
        world.github.files[signing.zip_name(NEXT)] = archive[:-1] + bytes([archive[-1] ^ 1])
        original = world.github.release
        world.github.release = lambda: {**original(), "assets": [{key: value for key, value in asset.items() if key != "digest"}
                                                                for asset in original()["assets"]]}
    found = service.check(world.env)
    with pytest.raises(UpdateError) as error:
        service.prepare(world.env, found, self_test=world.self_test)
    assert error.value.code in ("signature", "untrusted", "manifest", "not_newer")
    assert world.self_tests == []
    assert contents(world.app) == world.before
    assert "incoming" not in leftovers(world.app) and "downloads" not in leftovers(world.app)


def test_a_downgrade_offered_as_the_latest_release_is_refused(world):
    world.publish(version="1.7.5")
    found = service.check(world.env)
    assert not found.newer
    with pytest.raises(UpdateError) as error:
        service.prepare(world.env, found, self_test=world.self_test)
    assert error.value.code == "not_newer"


@pytest.mark.parametrize("problem", ["outside", "traversal", "symlink", "unlisted", "missing", "changed",
                                     "duplicate", "backslash", "no_updater", "wrong_version", "not_a_zip"])
def test_archives_that_are_not_unpacked(world, problem):
    built = world.built
    if problem == "outside":
        archive = zip_folder(built, extra=[("README-elsewhere.txt", b"x")])
    elif problem == "traversal":
        archive = zip_folder(built, extra=[("Sumire/../evil.txt", b"x")])
    elif problem == "symlink":
        archive = zip_folder(built, symlink="link")
    elif problem == "unlisted":
        archive = zip_folder(built, extra=[("Sumire/_internal/unlisted.dll", b"x")])
    elif problem == "missing":
        (built / "_internal/new.dll").unlink()
        archive = zip_folder(built)
    elif problem == "changed":
        (built / "_internal/new.dll").write_bytes(b"not what the listing says")
        archive = zip_folder(built)
    elif problem == "duplicate":
        archive = zip_folder(built, extra=[("Sumire/_internal/a.dll", b"again")])
    elif problem == "backslash":
        archive = zip_folder(built, extra=[("Sumire/_internal\\x.dll", b"x")])
    elif problem == "no_updater":
        write_version(built, NEXT, {name: data for name, data in NEW.items() if not name.startswith("updater/")})
        for path in (built / "updater").rglob("*"):
            if path.is_file():
                path.unlink()
        archive = zip_folder(built)
    elif problem == "wrong_version":
        write_version(built, "1.9.9", NEW)
        archive = zip_folder(built)
    else:
        archive = b"PK not really a zip" * 10
    world.publish(archive=archive)
    with pytest.raises(UpdateError) as error:
        prepare(world)
    assert error.value.code == "corrupt"
    assert world.self_tests == []
    assert contents(world.app) == world.before
    assert leftovers(world.app) == []
    assert not (world.app.parent / "evil.txt").exists()


def test_the_unpacked_size_is_the_signed_size(world):
    archive = world.github.files[signing.zip_name(NEXT)]
    unpacked, files = zip_totals(archive)
    world.publish(archive=archive, changes={"unpacked_size": unpacked - 1})
    with pytest.raises(UpdateError) as error:
        prepare(world)
    assert error.value.code == "corrupt" and leftovers(world.app) == []
    world.publish(archive=archive, changes={"files": files + 1})
    with pytest.raises(UpdateError):
        prepare(world)
    assert leftovers(world.app) == []


STAGES = ["keys", "manifest", "signature", "download", "dropped", "space", "self_test", "cancel_download",
          "cancel_self_test", "unpack_permission", "rename"]


@pytest.mark.parametrize("stage", STAGES)
def test_a_failure_at_any_stage_leaves_the_app_as_it_was_and_can_be_tried_again(world, stage, monkeypatch):
    import urllib.error
    zip_url = world.github.url(signing.zip_name(NEXT))
    cancel = threading.Event()
    self_test = world.self_test
    restore = []
    found = service.check(world.env)
    if stage == "keys":
        key_list(world, 2, [world.keys["signing"][1]])
        found = service.check(world.env)
        world.github.broken[world.github.url(service.KEYS_DOCUMENT)] = urllib.error.URLError("down")
    elif stage == "manifest":
        world.github.broken[world.github.url(service.UPDATE_MANIFEST)] = urllib.error.HTTPError(zip_url, 500, "x", {}, None)
    elif stage == "signature":
        world.github.broken[world.github.url(service.UPDATE_MANIFEST + ".sig")] = TimeoutError("slow")
    elif stage == "download":
        world.github.broken[zip_url] = urllib.error.URLError("gone")
    elif stage == "dropped":
        archive = world.github.files[signing.zip_name(NEXT)]
        world.github.broken[zip_url] = lambda: Response(archive, fail_after=len(archive) // 2)
    elif stage == "space":
        usage = shutil.disk_usage
        monkeypatch.setattr(core.shutil, "disk_usage", lambda path: type("U", (), {"free": 10})())
        restore.append(lambda: monkeypatch.setattr(core.shutil, "disk_usage", usage))
    elif stage == "self_test":
        def self_test(exe, folder, cancel=None):
            raise UpdateError("self_test")
    elif stage == "cancel_download":
        original = net.download

        def download(asset, target, size, cancel_event=None, progress=None):
            cancel.set()
            return original(asset, target, size, cancel_event, progress)
        monkeypatch.setattr(net, "download", download)
        restore.append(lambda: monkeypatch.setattr(net, "download", original))
    elif stage == "cancel_self_test":
        def self_test(exe, folder, cancel=None):
            raise UpdateError("cancelled")
    elif stage == "unpack_permission":
        original_open = open

        def refusing_open(path, mode="r", *args, **kwargs):
            if mode == "xb":
                raise PermissionError(13, "Access is denied")
            return original_open(path, mode, *args, **kwargs)
        monkeypatch.setattr(service, "open", refusing_open, raising=False)
        restore.append(lambda: monkeypatch.delattr(service, "open"))
    elif stage == "rename":
        original_rename = os.rename

        def refusing_rename(source, target):
            if str(target).endswith("incoming"):
                raise PermissionError(13, "Access is denied")
            return original_rename(source, target)
        monkeypatch.setattr(core.System, "retry_delay", 0)
        monkeypatch.setattr(service.os, "rename", refusing_rename)
        restore.append(lambda: monkeypatch.setattr(service.os, "rename", original_rename))
    with pytest.raises((UpdateError, OSError)):
        service.prepare(world.env, found, cancel=cancel, self_test=self_test)
    assert contents(world.app) == world.before
    assert leftovers(world.app) == []
    assert not world.env.trust_path.exists()
    world.github.broken.clear()
    for undo in restore:
        undo()
    prepared = service.prepare(world.env, service.check(world.env), self_test=world.self_test)
    assert prepared.version == NEXT and leftovers(world.app) == ["incoming", "prepared.json"]


def test_leftovers_of_an_attempt_that_was_cut_off_are_cleared(world):
    folder = world.app / "update"
    for name in ("downloads", "incoming.partial", "self-test", "tool.partial", "trash-0123"):
        (folder / name / "x").mkdir(parents=True)
        (folder / name / "x" / "file").write_bytes(b"half")
    prepare(world)
    assert leftovers(world.app) == ["incoming", "prepared.json"]


def test_the_app_folder_must_be_writable(world, monkeypatch):
    def refuse(app_dir):
        raise UpdateError("permission", [app_dir])
    monkeypatch.setattr(core, "check_writable", refuse)
    assert service.check(world.env).reason == "permission"
    with pytest.raises(UpdateError) as error:
        prepare(world)
    assert error.value.code == "permission"


def test_a_copy_started_from_the_update_folder_does_not_update(world):
    env = service.Environment(world.app / "update" / "previous", CURRENT, world.env.profile)
    assert service.unavailable(env) == "inside_update"


def test_an_interrupted_operation_blocks_new_ones(world):
    core.write_json(world.app / "update/journal.json", {"state": core.MOVING_IN})
    assert service.unavailable(world.env) == "interrupted"


# --- replacing and revoking keys, as a release carries them -------------------------------------------------

def key_list(world, serial, signing_keys, revoked=(), signer="recovery"):
    document = json.dumps({"format": 1, "app": "Sumire", "serial": serial,
                           "signing_keys": [signing.key_line(key) for key in signing_keys],
                           "revoked": [signing.key_line(key) for key in revoked]}).encode()
    world.github.files[service.KEYS_DOCUMENT] = document
    world.github.files[service.KEYS_DOCUMENT + ".sig"] = sign(world.keys[signer][0], document, signing.KEYS_NAMESPACE).encode()


def test_a_new_signing_key_is_adopted_from_a_list_the_recovery_key_signed(world):
    new_private, new_raw = world.keys["other"]
    world.publish(signer="other")
    key_list(world, 2, [new_raw], revoked=[world.keys["signing"][1]])
    prepare(world)
    kept = signing.current_trust(world.env.trust_path)
    assert kept.serial == 2 and kept.signing_keys() == (new_raw,)
    assert world.keys["signing"][1] in kept.revoked
    # A later release signed with the revoked key is refused, even by a copy started again.
    world.publish(signer="signing", version="1.8.2")
    key_list(world, 2, [new_raw], revoked=[world.keys["signing"][1]])
    with pytest.raises(UpdateError) as error:
        service.prepare(world.env, service.check(world.env), self_test=world.self_test)
    assert error.value.code == "untrusted"


def test_a_key_list_signed_with_the_signing_key_is_refused(world):
    key_list(world, 2, [world.keys["other"][1]], signer="signing")
    with pytest.raises(UpdateError) as error:
        prepare(world)
    assert error.value.code == "untrusted"
    assert not world.env.trust_path.exists() and leftovers(world.app) == []


# --- running the new version's self-test ---------------------------------------------------------------------

FAKE_EXE = """
import json, os, pathlib, subprocess, sys, time
mode = os.environ["FAKE_SELF_TEST"]
folder = pathlib.Path(sys.argv[2])
if mode == "hang":
    time.sleep(60)
if mode == "hang-with-child":  # like the per-language interface checks the real self-test starts
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    (folder.parent / "child.pid").write_text(str(child.pid))
    time.sleep(60)
if mode in ("pass", "fail"):
    (folder / "self-test.json").write_text(json.dumps({"passed": mode == "pass"}))
sys.exit(0 if mode in ("pass", "silent") else 1)
"""


@pytest.fixture
def fake_exe(tmp_path, monkeypatch):
    script = tmp_path / "fake_exe.py"
    script.write_text(FAKE_EXE, encoding="utf-8")
    real = subprocess.Popen
    exe = tmp_path / "incoming.partial" / "sumire.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"")

    def popen(arguments, **options):  # only the new version's exe; taskkill and the like run for real
        if arguments and arguments[0] == str(exe):
            return real([sys.executable, str(script), *arguments[1:]], **options)
        return real(arguments, **options)
    monkeypatch.setattr(service.subprocess, "Popen", popen)
    return exe


def run(fake_exe, monkeypatch, mode, cancel=None):
    monkeypatch.setenv("FAKE_SELF_TEST", mode)
    folder = fake_exe.parent.parent / "self-test"
    try:
        service.run_self_test(fake_exe, folder, cancel)
    finally:
        assert not folder.exists()


def test_a_self_test_that_passes(fake_exe, monkeypatch):
    run(fake_exe, monkeypatch, "pass")


@pytest.mark.parametrize("mode", ["fail", "silent", "crash"])
def test_a_self_test_that_fails_or_reports_nothing(fake_exe, monkeypatch, mode):
    with pytest.raises(UpdateError) as error:
        run(fake_exe, monkeypatch, mode)
    assert error.value.code == "self_test"


def test_a_self_test_that_hangs_is_stopped(fake_exe, monkeypatch):
    monkeypatch.setattr(service, "SELF_TEST_TIMEOUT", 1.0)
    with pytest.raises(UpdateError) as error:
        run(fake_exe, monkeypatch, "hang")
    assert error.value.code == "self_test"


def test_a_self_test_can_be_cancelled(fake_exe, monkeypatch):
    cancel = threading.Event()
    threading.Timer(0.5, cancel.set).start()
    with pytest.raises(UpdateError) as error:
        run(fake_exe, monkeypatch, "hang", cancel)
    assert error.value.code == "cancelled"


def test_cancelling_the_self_test_also_ends_what_it_started(fake_exe, monkeypatch):
    cancel = threading.Event()
    pid_file = fake_exe.parent.parent / "child.pid"

    def cancel_once_the_child_runs():
        deadline = time.monotonic() + 20
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        cancel.set()
    threading.Thread(target=cancel_once_the_child_runs, daemon=True).start()
    with pytest.raises(UpdateError) as error:
        run(fake_exe, monkeypatch, "hang-with-child", cancel)
    assert error.value.code == "cancelled"
    child = int(pid_file.read_text())
    deadline = time.monotonic() + 10
    while core.System().alive(child) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not core.System().alive(child)


def test_a_self_test_that_cannot_start(tmp_path):
    with pytest.raises(UpdateError) as error:
        service.run_self_test(tmp_path / "missing.exe", tmp_path / "self-test")
    assert error.value.code == "self_test" and not (tmp_path / "self-test").exists()


# --- handing over to the updater -------------------------------------------------------------------------

def test_handing_over_copies_the_new_updater_and_writes_the_plan(world):
    prepared = prepare(world)
    plan = service.hand_over(world.env, "update", prepared)
    tool = world.app / "update/tool"
    assert (tool / "sumire-update.exe").read_bytes() == b"tool 1.8.1"
    assert (tool / "_internal/t.dll").read_bytes() == b"tool lib"
    assert core.read_json(world.app / "update/plan.json") == plan
    assert plan["operation"] == "update" and plan["wait_pid"] == os.getpid() and plan["to_version"] == NEXT
    assert core.checked_plan(plan) == plan
    assert contents(world.app) == world.before


def test_a_version_changed_after_it_was_prepared_is_not_handed_over(world):
    prepared = prepare(world)
    (world.app / "update/incoming" / core.MANIFEST).write_text("changed", encoding="utf-8")
    with pytest.raises(UpdateError) as error:
        service.hand_over(world.env, "update", prepared)
    assert error.value.code == "corrupt" and not (world.app / "update/plan.json").exists()


def test_a_damaged_updater_is_not_copied(world):
    prepare(world)
    (world.app / "update/incoming/updater/sumire-update.exe").write_bytes(b"damaged")
    (world.app / "update/tool").mkdir()
    (world.app / "update/tool/sumire-update.exe").write_bytes(b"earlier copy")
    with pytest.raises(UpdateError) as error:
        service.copy_tool(world.app / "update/incoming", world.app / "update/tool")
    assert error.value.code == "corrupt"
    assert not (world.app / "update/tool.partial").exists()
    assert (world.app / "update/tool/sumire-update.exe").read_bytes() == b"earlier copy"


def test_settings_are_copied_before_the_version_changes_and_three_copies_are_kept(world, monkeypatch):
    stamps = iter(f"20261220-00000{index}" for index in range(5))
    monkeypatch.setattr(service, "stamp", lambda: next(stamps))
    for _ in range(5):
        service.keep_settings(world.env, NEXT)
    backups = sorted(path.name for path in (world.env.profile / "update-backups").iterdir())
    assert backups == [f"20261220-00000{index}-{CURRENT}-to-{NEXT}" for index in (2, 3, 4)]
    copy = world.env.profile / "update-backups" / backups[-1] / settings_path().name
    assert copy.read_text(encoding="utf-8") == '{"language": "ja"}'


# --- the whole way, with the real updater steps (no restart) -----------------------------------------------

def test_update_and_go_back_keep_the_users_files_and_the_settings(world):
    prepared = prepare(world)
    plan = service.hand_over(world.env, "update", prepared)
    plan["launch"] = False  # the test does not start sumire.exe
    Operation(world.app).apply(plan)
    assert contents(world.app) == {**contents(world.built), **USER}
    assert contents(world.app / "update/previous") == {name: data for name, data in world.before.items() if name not in USER}
    assert core.take_result(world.app)["status"] == "ok"

    env = service.Environment(world.app, NEXT, world.env.profile)
    assert service.previous(env) == service.Previous(CURRENT, None)
    plan = service.hand_over(env, "rollback")
    assert (world.app / "update/tool/sumire-update.exe").read_bytes() == b"tool 1.8.1"  # the newer updater
    plan["launch"] = False
    Operation(world.app).apply(plan)
    assert contents(world.app) == world.before
    assert settings_path().read_text(encoding="utf-8") == '{"language": "ja"}'


def test_going_back_to_a_version_that_cannot_read_the_data_is_refused(world, monkeypatch):
    previous = world.app / "update/previous"
    write_version(previous, "1.7.0", {})
    assert service.previous(world.env) == service.Previous("1.7.0", None)
    monkeypatch.setattr(service, "DATA_FORMAT", 2)
    assert service.previous(world.env) == service.Previous("1.7.0", "data_format")
    with pytest.raises(UpdateError) as error:
        service.hand_over(world.env, "rollback")
    assert error.value.code == "data_format"


def test_there_is_nothing_to_go_back_to_at_first(world):
    assert service.previous(world.env) is None
    with pytest.raises(UpdateError) as error:
        service.hand_over(world.env, "rollback")
    assert error.value.code == "no_previous"


# --- at start -------------------------------------------------------------------------------------------------

def test_what_the_app_does_at_start(world, monkeypatch):
    assert service.startup(world.env, None) == "continue"
    assert service.startup(service.Environment(None, CURRENT, world.env.profile), None) == "continue"
    core.write_json(world.app / "update/journal.json", {"state": core.STARTING, "token": "a" * 32})
    assert service.startup(world.env, "a" * 32) == "continue"   # the new version the updater waits for
    assert service.startup(world.env, None) == "recover"
    assert service.startup(world.env, "b" * 32) == "recover"
    core.write_json(world.app / "update/lock", {"pid": 4242, "started": 0})
    monkeypatch.setattr(core, "process_alive", lambda pid: pid == 4242)
    assert service.startup(world.env, None) == "busy"
    core.write_json(world.app / "update/journal.json", {"state": core.DONE, "token": "a" * 32})
    assert service.startup(world.env, None) == "continue"
