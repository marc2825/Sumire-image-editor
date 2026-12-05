"""The steps of 「更新を確認」 and 「ダウンロードして更新」, and what the app does at start.

No Qt: the settings page runs these in a worker thread. The network is used only by ``check``
and ``prepare``; everything else works on files in the app folder. Nothing here changes the app
folder's own files: that is the updater's work (``update_core.Operation``), after the app exits.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from . import DATA_FORMAT, DISPLAY_VERSION
from . import update_core as core
from . import update_signing as signing
from .update_core import UpdateError

if TYPE_CHECKING:  # imported when a button is pressed, not at start
    from . import update_net as net

UPDATE_MANIFEST = "sumire-update.json"
KEYS_DOCUMENT = "sumire-keys.json"
TOP_FOLDER = "Sumire"
SELF_TEST_TIMEOUT = 900
KEEP_SETTINGS_COPIES = 3


@dataclass(frozen=True)
class Environment:
    app_dir: Path | None      # the folder of sumire.exe; None when run from Python (development)
    version: str
    profile: Path             # the settings folder (settings, records, the kept key list)
    language: str = "ja"

    @property
    def trust_path(self) -> Path:
        return self.profile / "update-trust.json"


def environment(language: str = "ja") -> Environment:
    from .preferences import settings_path
    app_dir = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else None
    return Environment(app_dir, DISPLAY_VERSION, settings_path().parent, language)


def unavailable(env: Environment) -> str | None:
    """Why this copy cannot install updates itself (it can still check for them)."""
    if env.app_dir is None:
        return "development"
    if core.UPDATE_DIR in [part.casefold() for part in env.app_dir.parts]:
        return "inside_update"
    if core.interrupted(env.app_dir) is not None:
        return "interrupted"
    if not (env.app_dir / core.MANIFEST).is_file():
        return "listing"
    try:
        core.check_writable(env.app_dir)
    except UpdateError as error:
        return error.code
    return None


# --- 1. 「更新を確認」 -----------------------------------------------------------------------------

@dataclass(frozen=True)
class Check:
    release: net.Release
    newer: bool
    reason: str | None         # why it cannot be installed from the app (None: it can)
    size: int                  # of the ZIP, as GitHub reports it
    changed: tuple[str, ...]   # files of this version that differ from its listing (replaced Qt DLLs)


def check(env: Environment, cancel=None) -> Check:
    from . import update_net as net
    release = net.latest_release(cancel)
    newer = core.version_tuple(release.version) > core.version_tuple(env.version)
    zip_asset = release.assets.get(signing.zip_name(release.version))
    reason = unavailable(env)
    if reason is None and newer:
        if zip_asset is None or UPDATE_MANIFEST not in release.assets or UPDATE_MANIFEST + ".sig" not in release.assets:
            reason = "unsigned"
        elif not signing.current_trust(env.trust_path).signing_keys():
            reason = "no_keys"
    changed: tuple[str, ...] = ()
    if newer and reason is None and env.app_dir is not None:
        try:
            changed = tuple(core.changed_files(env.app_dir, core.read_manifest(env.app_dir)))
        except (UpdateError, OSError):
            changed = ()
    return Check(release, newer, reason, zip_asset.size if zip_asset else 0, changed)


# --- 2. 「ダウンロードして更新」: download, check, unpack, self-test --------------------------------

@dataclass(frozen=True)
class Prepared:
    version: str
    source_manifest: str      # SHA-256 of incoming/SHA256SUMS.txt


def report_stage(report, stage: str, done: int = 0, total: int = 0) -> None:
    if report is not None:
        report(stage, done, total)


def prepare(env: Environment, found: Check, cancel=None, report=None, self_test=None) -> Prepared:
    """Everything that can be done while the app keeps running. The app folder is not touched."""
    from . import update_net as net
    reason = unavailable(env)
    if reason is not None:
        raise UpdateError(reason)
    assert env.app_dir is not None
    folder = env.app_dir / core.UPDATE_DIR
    release = found.release
    report_stage(report, "verify")
    trust = signing.current_trust(env.trust_path)
    keys = release.assets.get(KEYS_DOCUMENT)
    if keys is not None and KEYS_DOCUMENT + ".sig" in release.assets:
        document = net.fetch_small(keys, cancel)
        signature = net.fetch_small(release.assets[KEYS_DOCUMENT + ".sig"], cancel).decode("utf-8", "replace")
        adopted = signing.adopt_keys(document, signature, trust)
        if adopted != trust:
            signing.save_trust(env.trust_path, adopted)
            trust = adopted
    try:
        document = net.fetch_small(release.assets[UPDATE_MANIFEST], cancel)
        signature = net.fetch_small(release.assets[UPDATE_MANIFEST + ".sig"], cancel).decode("utf-8", "replace")
    except KeyError as error:
        raise UpdateError("unsigned") from error
    manifest = signing.check_manifest(document, signature, trust, release_version=release.version,
                                      current_version=env.version)
    asset = release.assets.get(manifest.file)
    if asset is None or asset.size != manifest.size or asset.digest is not None and asset.digest != manifest.sha256:
        raise signing.SignatureError("manifest")
    reused = reuse_prepared(env, manifest)
    if reused is not None:
        return reused
    core.check_space(env.app_dir, manifest.size + manifest.unpacked_size)
    clean_leftovers(env)
    downloads = folder / "downloads"
    archive = downloads / manifest.file
    staging = folder / "incoming.partial"
    try:
        report_stage(report, "download", 0, manifest.size)
        net.download(asset, archive, manifest.size, cancel,
                     lambda done, total: report_stage(report, "download", done, total))
        report_stage(report, "verify")
        if core.file_digest(archive, cancel) != manifest.sha256:
            raise signing.SignatureError("manifest")
        report_stage(report, "unpack")
        unpack(archive, staging, manifest, cancel)
        files = core.read_manifest(staging)
        listed = {core.key(name) for name in files}
        present = {core.key(path.relative_to(staging).as_posix()) for path in staging.rglob("*") if path.is_file()}
        if listed != present:
            raise UpdateError("corrupt", sorted(present ^ listed))
        core.verify_folder(staging, files, cancel=cancel)
        if core.version_of(staging) != manifest.version or not (staging / core.TOOL_DIR / core.TOOL_EXE).is_file():
            raise UpdateError("corrupt", [core.BUILD_INFO])
        report_stage(report, "self_test")
        (self_test or run_self_test)(staging / core.APP_EXE, folder / "self-test", cancel)
        incoming = folder / "incoming"
        core.remove_tree(folder / "prepared.json")
        core.remove_tree(incoming)
        core.System().move(staging, incoming)  # tried again while a virus scanner reads the new files
    except BaseException:
        core.remove_tree(staging)
        raise
    finally:
        core.remove_tree(downloads)
    prepared = Prepared(manifest.version, core.file_digest(incoming / core.MANIFEST))
    core.write_json(folder / "prepared.json", {"format": core.FORMAT, "version": prepared.version,
                                               "zip_sha256": manifest.sha256,
                                               "source_manifest": prepared.source_manifest})
    return prepared


def reuse_prepared(env: Environment, manifest: signing.Manifest) -> Prepared | None:
    """The same release, already checked and tested (the user cancelled when the app was closing)."""
    assert env.app_dir is not None
    folder = env.app_dir / core.UPDATE_DIR
    value = core.read_json(folder / "prepared.json")
    incoming = folder / "incoming"
    if not value or value.get("version") != manifest.version or value.get("zip_sha256") != manifest.sha256:
        return None
    try:
        if core.file_digest(incoming / core.MANIFEST) != value.get("source_manifest"):
            return None
        core.verify_folder(incoming, core.read_manifest(incoming))
    except (UpdateError, OSError):
        return None
    return Prepared(manifest.version, value["source_manifest"])


def unpack(archive: Path, target: Path, manifest: signing.Manifest, cancel=None) -> None:
    """Only ``Sumire/…`` files, no links, no names outside the folder, exactly the signed size."""
    prefix = TOP_FOLDER + "/"
    try:
        with zipfile.ZipFile(archive) as bundle:
            entries = [entry for entry in bundle.infolist() if not entry.is_dir()]
            if len(entries) != manifest.files or sum(entry.file_size for entry in entries) != manifest.unpacked_size:
                raise UpdateError("corrupt", [archive.name])
            seen = set()
            for entry in entries:
                if not entry.filename.startswith(prefix) or stat.S_ISLNK(entry.external_attr >> 16):
                    raise UpdateError("corrupt", [entry.filename])
                try:
                    name = core.safe_relative(entry.filename[len(prefix):])
                except UpdateError as error:
                    raise UpdateError("corrupt", [entry.filename]) from error
                if core.key(name) in seen:
                    raise UpdateError("corrupt", [entry.filename])
                seen.add(core.key(name))
                path = target / name
                path.parent.mkdir(parents=True, exist_ok=True)
                written = 0
                with bundle.open(entry) as source, open(path, "xb") as destination:
                    while chunk := source.read(1024 * 1024):
                        if cancel is not None and cancel.is_set():
                            raise UpdateError("cancelled")
                        written += len(chunk)
                        if written > entry.file_size:
                            raise UpdateError("corrupt", [entry.filename])
                        destination.write(chunk)
    except zipfile.BadZipFile as error:
        raise UpdateError("corrupt", [archive.name]) from error
    except OSError as error:
        raise UpdateError("space" if error.errno == 28 else "permission", [target]) from error


def stop_tree(process: subprocess.Popen) -> None:
    """End the self-test and the processes it started (one per interface language, in the same folder)."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], creationflags=0x08000000, timeout=30,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            os.killpg(process.pid, 9)  # its own process group (start_new_session)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        process.kill()
    except OSError:
        pass


def run_self_test(exe: Path, folder: Path, cancel=None) -> None:
    """The new version's own self-test (``--self-test``), in its own temporary settings."""
    core.remove_tree(folder)
    folder.mkdir(parents=True)
    flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    try:
        process = subprocess.Popen([str(exe), "--self-test", str(folder)], cwd=str(exe.parent), creationflags=flags,
                                   start_new_session=os.name != "nt", stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as error:
        core.remove_tree(folder)
        raise UpdateError("self_test", detail=type(error).__name__) from error
    try:
        deadline = time.monotonic() + SELF_TEST_TIMEOUT
        while process.poll() is None:
            if cancel is not None and cancel.is_set():
                raise UpdateError("cancelled")
            if time.monotonic() > deadline:
                raise UpdateError("self_test", detail="timeout")
            time.sleep(0.2)
        result = core.read_json(folder / "self-test.json")
        if process.returncode != 0 or not result or result.get("passed") is not True:
            raise UpdateError("self_test")
    finally:
        if process.poll() is None:
            stop_tree(process)
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                pass
        core.remove_tree(folder)


def clean_leftovers(env: Environment) -> None:
    """Files of an earlier attempt that stopped (never the app's or the user's files)."""
    assert env.app_dir is not None
    folder = env.app_dir / core.UPDATE_DIR
    for name in ("downloads", "incoming.partial", "self-test", "tool.partial"):
        core.remove_tree(folder / name)
    for path in folder.glob("trash-*"):
        core.remove_tree(path)


# --- 3. the updater takes over -------------------------------------------------------------------------

@dataclass(frozen=True)
class Previous:
    version: str
    reason: str | None     # why the app cannot go back to it (None: it can)


def previous(env: Environment) -> Previous | None:
    """The version kept by the last update, if any."""
    if env.app_dir is None:
        return None
    folder = env.app_dir / core.UPDATE_DIR / "previous"
    version = core.version_of(folder)
    if version is None or not (folder / core.APP_EXE).is_file():
        return None
    reason = unavailable(env)
    if reason is None and core.data_format_of(folder) < DATA_FORMAT:
        reason = "data_format"  # it cannot read the settings and records this version keeps
    return Previous(version, reason)


def hand_over(env: Environment, operation: str, prepared: Prepared | None = None) -> dict:
    """Copy the updater out of the files it replaces and write the plan (the settings are copied at exit)."""
    reason = unavailable(env)
    if reason is not None:
        raise UpdateError(reason)
    assert env.app_dir is not None
    folder = env.app_dir / core.UPDATE_DIR
    if operation == "update":
        if prepared is None:
            raise UpdateError("plan")
        source, version, tool_from = "incoming", prepared.version, folder / "incoming"
        source_manifest = prepared.source_manifest
        if core.file_digest(folder / "incoming" / core.MANIFEST) != source_manifest:
            raise UpdateError("corrupt", ["incoming"])
    else:
        found = previous(env)
        if found is None:
            raise UpdateError("no_previous")
        if found.reason is not None:
            raise UpdateError(found.reason)
        source, version, tool_from = "previous", found.version, env.app_dir  # the newer updater
        source_manifest = core.file_digest(folder / "previous" / core.MANIFEST)
    copy_tool(tool_from, folder / "tool")
    plan = core.new_plan(operation, source, env.version, version, source_manifest, wait_pid=os.getpid(),
                         language=env.language)
    core.write_json(folder / "plan.json", plan)
    return plan


def copy_tool(version_folder: Path, target: Path) -> None:
    """The updater of a checked version, copied and checked again."""
    files = {name: digest for name, digest in core.read_manifest(version_folder).items()
             if name.startswith(core.TOOL_DIR + "/")}
    if f"{core.TOOL_DIR}/{core.TOOL_EXE}" not in files:
        raise UpdateError("corrupt", [core.TOOL_EXE])
    partial = target.with_name("tool.partial")
    core.remove_tree(partial)
    try:
        for name, digest in files.items():
            path = partial / name[len(core.TOOL_DIR) + 1:]
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(version_folder / name, path)
            if core.file_digest(path) != digest:
                raise UpdateError("corrupt", [name])
        core.remove_tree(target)
        os.rename(partial, target)
    except OSError as error:
        core.remove_tree(partial)
        raise UpdateError("space" if error.errno == 28 else "permission", [target]) from error
    except BaseException:
        core.remove_tree(partial)
        raise


def stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def keep_settings(env: Environment, to_version: str) -> None:
    """A copy of the settings before the version changes (the last three are kept)."""
    from .preferences import settings_path
    source = settings_path()
    if not source.is_file():
        return
    backups = env.profile / "update-backups"
    target = backups / f"{stamp()}-{env.version}-to-{to_version}"
    try:
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target / source.name)
        if env.trust_path.is_file():
            shutil.copy2(env.trust_path, target / env.trust_path.name)
        for old in sorted(path for path in backups.iterdir() if path.is_dir())[:-KEEP_SETTINGS_COPIES]:
            core.remove_tree(old)
    except OSError as error:
        raise UpdateError("space" if error.errno == 28 else "permission", [backups]) from error


def start_tool(env: Environment, arguments: list[str], wait_for_lock=True) -> None:
    """Start the copied updater and make sure it is running before the app ends."""
    assert env.app_dir is not None
    folder = env.app_dir / core.UPDATE_DIR
    exe = folder / "tool" / core.TOOL_EXE
    if not exe.is_file():
        raise UpdateError("tool")
    try:
        process = core.start_detached([str(exe), *arguments], exe.parent)
    except OSError as error:
        raise UpdateError("tool", detail=type(error).__name__) from error
    if not wait_for_lock:
        return
    lock = core.OperationLock(folder, core.System())
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if lock.holder() == process.pid:
            return
        if process.poll() is not None:
            raise UpdateError("tool", detail=str(process.returncode))
        time.sleep(0.1)
    raise UpdateError("tool", detail="timeout")


# --- at start ----------------------------------------------------------------------------------------

def startup(env: Environment, after_update: str | None) -> str:
    """``continue``; ``busy`` (the updater is working); ``recover`` (an operation stopped halfway)."""
    if env.app_dir is None:
        return "continue"
    record = core.interrupted(env.app_dir)
    if record is None:
        return "continue"
    if after_update is not None and record.get("token") == after_update:
        return "continue"  # this is the new version the updater is waiting for
    if core.OperationLock(env.app_dir / core.UPDATE_DIR, core.System()).busy():
        return "busy"
    return "recover"


def start_recovery(env: Environment) -> None:
    """Let the updater finish or undo the stopped operation once this app has exited."""
    assert env.app_dir is not None
    tool = env.app_dir / core.UPDATE_DIR / "tool" / core.TOOL_EXE
    if not tool.is_file():
        copy_tool(env.app_dir, tool.parent)
    start_tool(env, ["--recover", "--wait-pid", str(os.getpid()), "--lang", env.language], wait_for_lock=False)
