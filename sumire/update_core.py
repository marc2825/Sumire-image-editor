"""Replacing the portable folder with another version, safely and recoverably.

Standard library only: the updater (``sumire-update.exe``, ``update_tool.py``) is built from this
module without Qt, Pillow or cryptography, and is copied out of the files it replaces before use.

The folder the user extracted (the *app folder*) keeps its path, so shortcuts, taskbar pins and
the right-click entry keep working. Inside it, ``update\\`` holds everything the updater uses::

    downloads\\   the ZIP and the signed manifest while they are checked
    incoming\\    a checked version, ready to move in
    swap\\        files moved out of the app folder during an operation
    previous\\    the version before the last update or rollback (it can be started as it is)
    tool\\        the copy of the updater that runs the operation and any recovery
    journal.json  the step an operation reached; any interrupted step can be undone
    lock          the running operation (its process id)

Only files listed in a version's ``SHA256SUMS.txt`` belong to it. Anything else in the app folder
is the user's and is never moved, changed or deleted. Every move is a rename on the same drive, so
a file is always either in its old or its new place; the journal is written before each phase.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import sys
import time
import uuid
from pathlib import Path

FORMAT = 1                       # plans, journals and results; readers accept FORMAT and older
UPDATE_DIR = "update"
APP_EXE = "sumire.exe"
MANIFEST = "SHA256SUMS.txt"      # in every version folder: each file and its SHA-256
BUILD_INFO = "build-info.json"
TOOL_DIR = "updater"             # the updater inside a version
TOOL_EXE = "sumire-update.exe"
START_TIMEOUT = 120.0            # seconds the new version has to show its window
EXIT_TIMEOUT = 120.0             # seconds the old version has to exit
MAX_FILES = 20000
MIN_FREE = 64 * 1024 * 1024      # kept free besides what an operation needs

# Journal states. An operation stops in DONE or ROLLED_BACK; anything else is interrupted.
MOVING_OUT, MOVING_IN, CHECKING, STARTING = "moving_out", "moving_in", "checking", "starting"
ROLLING_BACK, COMMITTING, DONE, ROLLED_BACK = "rolling_back", "committing", "done", "rolled_back"
FINISHED = {DONE, ROLLED_BACK}


class UpdateError(Exception):
    """A reason an operation could not run or was undone; ``code`` selects the message shown."""

    def __init__(self, code: str, paths=(), detail: str = ""):
        super().__init__(code)
        self.code = code
        self.paths = [str(path) for path in paths][:20]
        self.detail = detail


# --- small helpers ---------------------------------------------------------------------------

def file_digest(path: Path, cancel=None) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while chunk := stream.read(1024 * 1024):
            if cancel is not None and cancel.is_set():
                raise UpdateError("cancelled")
            digest.update(chunk)
    return digest.hexdigest()


def safe_relative(name: str) -> str:
    """A manifest path: relative, forward slashes, no ``..``, not inside ``update/``."""
    if not name or "\\" in name or "\0" in name or ":" in name or name.startswith("/"):
        raise UpdateError("manifest", [name])
    parts = name.split("/")
    if any(part in ("", ".", "..") or part != part.strip() for part in parts) or parts[0].casefold() == UPDATE_DIR:
        raise UpdateError("manifest", [name])
    return name


def key(name: str) -> str:
    """Windows treats names without regard to case."""
    return name.casefold() if os.name == "nt" else name


def read_manifest(folder: Path) -> dict[str, str]:
    """Each file of the version in ``folder`` and its SHA-256 (``SHA256SUMS.txt`` included)."""
    path = folder / MANIFEST
    try:
        if path.stat().st_size > 8 * 1024 * 1024:
            raise UpdateError("manifest", [path])
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise UpdateError("manifest", [path]) from error
    files: dict[str, str] = {}
    seen: set[str] = set()
    for line in text.splitlines():
        if not line.strip():
            continue
        digest, separator, name = line.partition("  ")
        if not separator or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise UpdateError("manifest", [path])
        name = safe_relative(name)
        if key(name) in seen or key(name) == key(MANIFEST):
            raise UpdateError("manifest", [path])
        seen.add(key(name))
        files[name] = digest
    if not files or len(files) > MAX_FILES or key(APP_EXE) not in seen:
        raise UpdateError("manifest", [path])
    files[MANIFEST] = ""  # listed by itself: it belongs to the version, its digest is checked elsewhere
    return files


def verify_folder(folder: Path, files: dict[str, str], *, strict=True, cancel=None) -> None:
    """Every listed file is there; with ``strict``, each has the listed SHA-256."""
    missing, changed = [], []
    for name, digest in files.items():
        path = folder / name
        if not path.is_file() or path.is_symlink():
            missing.append(name)
        elif strict and digest and file_digest(path, cancel) != digest:
            changed.append(name)
    if missing or changed:
        raise UpdateError("corrupt", missing + changed)


def changed_files(folder: Path, files: dict[str, str]) -> list[str]:
    """Listed files that differ from the listing (for example Qt DLLs the user replaced)."""
    result = []
    for name, digest in files.items():
        path = folder / name
        if digest and path.is_file() and file_digest(path) != digest:
            result.append(name)
    return result


def read_json(path: Path, limit=1024 * 1024):
    try:
        if path.stat().st_size > limit:
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return value if isinstance(value, dict) else None


def write_json(path: Path, value) -> None:
    """Atomic: a temporary file on the same drive, flushed to disk, then renamed over."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(temporary, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=1)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError as error:
        temporary.unlink(missing_ok=True)
        raise UpdateError("space" if error.errno == errno.ENOSPC else "permission", [path]) from error


def version_tuple(text: str) -> tuple[int, int, int]:
    """``1.8.0`` → (1, 8, 0). Only three plain numbers are versions."""
    parts = text.split(".")
    if len(parts) != 3 or not all(part.isascii() and part.isdigit() and len(part) <= 6 for part in parts):
        raise ValueError(text)
    major, minor, patch = (int(part) for part in parts)
    return major, minor, patch


def version_of(folder: Path) -> str | None:
    info = read_json(folder / BUILD_INFO)
    value = info.get("package_version") if info else None
    try:
        return value if isinstance(value, str) and version_tuple(value) else None
    except ValueError:
        return None


def data_format_of(folder: Path) -> int:
    """The user-data format a version reads (``build-info.json``); 1 before it was recorded."""
    info = read_json(folder / BUILD_INFO)
    value = info.get("data_format", 1) if info else 1
    return value if type(value) is int and value >= 1 else 1


# --- the system: processes, moves, space ------------------------------------------------------

class System:
    """What an operation needs from the system. Tests replace parts of it to make steps fail."""

    retries = 12          # a file an antivirus scanner holds for a moment is tried again
    retry_delay = 0.25

    def move(self, source: Path, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() or target.is_symlink():  # os.rename replaces files on Linux and macOS
            raise UpdateError("conflict", [target])
        for attempt in range(self.retries):
            try:
                os.rename(source, target)  # never replaces: the target must not exist
                return
            except FileNotFoundError:
                raise
            except PermissionError as error:
                if attempt == self.retries - 1:
                    raise UpdateError("locked", [source]) from error
            except OSError as error:
                if error.errno == errno.ENOSPC:
                    raise UpdateError("space", [source]) from error
                if error.errno == errno.EEXIST or getattr(error, "winerror", None) in (80, 183):
                    raise UpdateError("conflict", [target]) from error
                if getattr(error, "winerror", None) not in (5, 32, 33) or attempt == self.retries - 1:
                    raise UpdateError("locked", [source]) from error
            time.sleep(self.retry_delay * (attempt + 1))

    def write_journal(self, folder: Path, value) -> None:
        write_json(folder / "journal.json", value)

    def alive(self, pid: int) -> bool:
        return process_alive(pid)

    def wait_exit(self, pid: int, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while self.alive(pid):
            if time.monotonic() > deadline:
                return False
            time.sleep(0.2)
        return True

    def running(self, app_dir: Path, exclude: set[int]) -> list[int]:
        """Processes started from the app folder (outside ``update\\``)."""
        return processes_in(app_dir, exclude)

    def start(self, exe: Path, arguments: list[str]):
        return start_detached([str(exe), *arguments], exe.parent)

    def now(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # access denied: it exists
        try:
            code = wintypes.DWORD()
            return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def processes_in(app_dir: Path, exclude: set[int]) -> list[int]:
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes
    psapi = ctypes.WinDLL("psapi")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                    ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    pids = (wintypes.DWORD * 8192)()
    needed = wintypes.DWORD()
    if not psapi.EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(needed)):
        return []
    folder = os.path.normcase(str(app_dir.resolve())) + os.sep
    updates = folder + UPDATE_DIR + os.sep
    found = []
    for pid in pids[:needed.value // ctypes.sizeof(wintypes.DWORD)]:
        if not pid or pid in exclude:
            continue
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            continue
        try:
            size = wintypes.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(32768)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                path = os.path.normcase(buffer.value)
                if path.startswith(folder) and not path.startswith(updates):
                    found.append(int(pid))
        finally:
            kernel32.CloseHandle(handle)
    return found


def start_detached(command: list[str], cwd: Path):
    import subprocess
    flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    return subprocess.Popen(command, cwd=str(cwd), close_fds=True, creationflags=flags,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def check_writable(app_dir: Path) -> None:
    """The app folder accepts new files and renames (not Program Files, not read-only)."""
    folder = app_dir / UPDATE_DIR
    probe = folder / f".write-test-{uuid.uuid4().hex}"
    try:
        folder.mkdir(exist_ok=True)
        probe.write_bytes(b"")
        os.rename(probe, probe.with_suffix(".renamed"))
        probe.with_suffix(".renamed").unlink()
    except OSError as error:
        for path in (probe, probe.with_suffix(".renamed")):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise UpdateError("space" if error.errno == errno.ENOSPC else "permission", [app_dir]) from error


def check_space(folder: Path, needed: int) -> None:
    try:
        free = shutil.disk_usage(folder).free
    except OSError as error:
        raise UpdateError("permission", [folder]) from error
    if free < needed + MIN_FREE:
        raise UpdateError("space", [folder], detail=str(needed + MIN_FREE - free))


def remove_tree(path: Path) -> None:
    """Delete a folder the updater made; read-only files too. Leftovers are removed next time."""
    def retry(function, name, _info):
        try:
            os.chmod(name, 0o700)
            function(name)
        except OSError:
            pass
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, onexc=retry) if sys.version_info >= (3, 12) else shutil.rmtree(path, onerror=retry)
    elif path.exists() or path.is_symlink():
        try:
            path.unlink()
        except OSError:
            pass


# --- the operation lock -------------------------------------------------------------------------

class OperationLock:
    """One operation at a time per app folder; a lock left by a process that ended is taken over."""

    def __init__(self, folder: Path, system: System, pid: int | None = None):
        self.path = folder / "lock"
        self.system = system
        self.pid = pid or os.getpid()
        self.held = False

    def holder(self) -> int | None:
        value = read_json(self.path)
        pid = value.get("pid") if value else None
        return pid if type(pid) is int and pid > 0 else None

    def busy(self) -> bool:
        pid = self.holder()
        return pid is not None and pid != self.pid and self.system.alive(pid)

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                if self.busy():
                    raise UpdateError("busy") from None
                try:
                    self.path.unlink()  # left by an operation that stopped
                except OSError as error:
                    raise UpdateError("busy") from error
                continue
            except OSError as error:
                raise UpdateError("space" if error.errno == errno.ENOSPC else "permission", [self.path]) from error
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump({"pid": self.pid, "started": time.time()}, stream)
            self.held = True
            return self
        raise UpdateError("busy")

    def __exit__(self, *_exc):
        if self.held:
            try:
                self.path.unlink()
            except OSError:
                pass
            self.held = False
        return False


# --- plans ----------------------------------------------------------------------------------------

def new_plan(operation: str, source: str, from_version: str, to_version: str, source_manifest: str,
             *, wait_pid: int | None = None, language: str = "ja", launch: bool = True) -> dict:
    """What the app asks the updater to do. ``source`` is ``incoming`` (update) or ``previous`` (rollback)."""
    if operation not in ("update", "rollback") or source not in ("incoming", "previous"):
        raise ValueError(operation)
    return {"format": FORMAT, "operation": operation, "source": source, "token": uuid.uuid4().hex,
            "from_version": from_version, "to_version": to_version, "source_manifest": source_manifest,
            "wait_pid": wait_pid, "language": language, "launch": launch}


def checked_plan(value) -> dict:
    if not isinstance(value, dict) or type(value.get("format")) is not int or not 1 <= value["format"] <= FORMAT:
        raise UpdateError("plan")
    if value.get("operation") not in ("update", "rollback") or value.get("source") not in ("incoming", "previous"):
        raise UpdateError("plan")
    token = value.get("token")
    if not isinstance(token, str) or len(token) != 32 or any(c not in "0123456789abcdef" for c in token):
        raise UpdateError("plan")
    if not isinstance(value.get("source_manifest"), str) or not isinstance(value.get("to_version"), str):
        raise UpdateError("plan")
    return value


def journal(app_dir: Path) -> dict | None:
    return read_json(app_dir / UPDATE_DIR / "journal.json", limit=16 * 1024 * 1024)


def interrupted(app_dir: Path) -> dict | None:
    """The journal of an operation that did not finish, if there is one."""
    value = journal(app_dir)
    return value if value is not None and value.get("state") not in FINISHED else None


def started_marker(app_dir: Path, token: str) -> Path:
    return app_dir / UPDATE_DIR / f"started-{token}"


def mark_started(app_dir: Path, token: str) -> None:
    """Called by the new version once its window is shown (``--after-update <token>``)."""
    if len(token) == 32 and all(c in "0123456789abcdef" for c in token):
        try:
            started_marker(app_dir, token).write_bytes(b"")
        except OSError:
            pass


def take_result(app_dir: Path) -> dict | None:
    """The outcome of the last operation, once (the app shows it after starting)."""
    path = app_dir / UPDATE_DIR / "result.json"
    value = read_json(path)
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
    return value


# --- the operation ----------------------------------------------------------------------------------

class Operation:
    """Moves a checked version into the app folder, the replaced one into ``previous``.

    ``apply`` runs the whole operation; ``recover`` finishes or undoes an interrupted one. Both may
    be stopped at any point (power cut, the process killed) and run again.
    """

    def __init__(self, app_dir: Path, system: System | None = None):
        self.app_dir = app_dir.resolve()
        self.folder = self.app_dir / UPDATE_DIR
        self.system = system or System()

    # The journal is the plan plus what has been done.
    def write(self, record: dict, state: str, *, required=True, **changes) -> dict:
        record = {**record, **changes, "state": state, "updated": time.time()}
        try:
            self.system.write_journal(self.folder, record)
        except UpdateError:
            if required:
                raise
        return record

    def wait_for(self, pid) -> None:
        if type(pid) is int and pid > 0 and pid != os.getpid() and not self.system.wait_exit(pid, EXIT_TIMEOUT):
            raise UpdateError("running")
        if self.system.running(self.app_dir, {os.getpid()}):
            raise UpdateError("running")

    def apply(self, plan: dict) -> dict:
        plan = checked_plan(plan)
        with OperationLock(self.folder, self.system):
            if interrupted(self.app_dir) is not None:
                raise UpdateError("interrupted")
            self.wait_for(plan.get("wait_pid"))
            record = self.prepare(plan)
            record = self.swap(record)
            if plan.get("launch", True):
                record = self.start(record)
            return self.commit(record)

    def prepare(self, plan: dict) -> dict:
        """Checks that change nothing: the source, the files of both versions, the user's files."""
        source = self.folder / plan["source"]
        swap = self.folder / "swap"
        if swap.exists():
            if any(path.is_file() for path in swap.rglob("*")):
                raise UpdateError("interrupted")
            remove_tree(swap)
        try:
            if file_digest(source / MANIFEST) != plan["source_manifest"]:
                raise UpdateError("corrupt", [source / MANIFEST])
        except OSError as error:
            raise UpdateError("corrupt", [source / MANIFEST]) from error
        new = read_manifest(source)
        verify_folder(source, new, strict=plan["operation"] == "update")
        old = read_manifest(self.app_dir)
        old_keys = {key(name) for name in old}
        # A file the user put where the new version has one: stop before anything moves.
        conflicts = [name for name in new if key(name) not in old_keys and (self.app_dir / name).exists()]
        for name in new:
            for parent in parents(name):
                if (self.app_dir / parent).is_file() and key(parent) not in old_keys:
                    conflicts.append(parent)
        if conflicts:
            raise UpdateError("conflict", sorted(set(conflicts)))
        present = [name for name in old if (self.app_dir / name).is_file()]
        # sumire.exe leaves first and arrives last, so the app cannot start half moved.
        present.sort(key=lambda name: (name != APP_EXE, name))
        incoming = sorted(new, key=lambda name: (name == APP_EXE, name))
        existing = sorted({parent for name in new for parent in parents(name) if (self.app_dir / parent).is_dir()})
        return self.write(plan, MOVING_OUT, old_files=present, new_files=incoming, existing_dirs=existing,
                          old_version=version_of(self.app_dir))

    def swap(self, record: dict) -> dict:
        source = self.folder / record["source"]
        swap = self.folder / "swap"
        try:
            for name in record["old_files"]:
                self.system.move(self.app_dir / name, swap / name)
            record = self.write(record, MOVING_IN)
            for name in record["new_files"]:
                self.system.move(source / name, self.app_dir / name)
            self.remove_empty_parents(record["old_files"], keep=record["new_files"])
            record = self.write(record, CHECKING)
            verify_folder(self.app_dir, read_manifest(self.app_dir), strict=record["operation"] == "update")
            return self.write(record, STARTING if record.get("launch", True) else COMMITTING)
        except UpdateError as error:
            self.undo(record, error.code)
            raise
        except OSError as error:
            self.undo(record, "locked")
            raise UpdateError("locked", detail=str(error)) from error

    def start(self, record: dict) -> dict:
        """The new version must show its window; if it ends first, everything is undone."""
        marker = started_marker(self.app_dir, record["token"])
        try:
            process = self.system.start(self.app_dir / APP_EXE, ["--after-update", record["token"]])
        except OSError:
            process = None
        deadline = self.system.now() + START_TIMEOUT
        while process is not None and not marker.exists():
            if process.poll() is not None:
                process = None if not marker.exists() else process
                break
            if self.system.now() > deadline:
                break  # still running: slow, not failed
            self.system.sleep(0.25)
        if process is None and not marker.exists():
            self.undo(record, "start_failed")
            try:
                self.system.start(self.app_dir / APP_EXE, [])  # the version that was there before
            except OSError:
                pass
            raise UpdateError("start_failed")
        return self.write(record, COMMITTING, required=False)

    def commit(self, record: dict) -> dict:
        """The new version stays; the replaced one becomes ``previous``. Safe to run again."""
        swap, previous = self.folder / "swap", self.folder / "previous"
        trash = self.folder / f"trash-{record['token']}"
        if swap.exists():
            if previous.exists() and not trash.exists():
                self.system.move(previous, trash)
            if not previous.exists():
                self.system.move(swap, previous)
        source = self.folder / record["source"]
        if source.exists() and not any(path.is_file() for path in source.rglob("*")):
            remove_tree(source)
        for path in self.folder.glob("trash-*"):
            remove_tree(path)
        for name in ("downloads", "plan.json", "prepared.json", f"started-{record['token']}"):
            remove_tree(self.folder / name)
        self.result(record, "ok")
        return self.write(record, DONE, required=False)

    def undo(self, record: dict, reason: str) -> dict:
        """Put every file back where it was before the operation. Safe to run again."""
        record = self.write(record, ROLLING_BACK, required=False, reason=record.get("reason") or reason)
        source = self.folder / record["source"]
        swap = self.folder / "swap"
        # A new file is in the app folder exactly when it has left the source: the old file with the
        # same name left for swap before any new file moved, and the user's files were checked.
        for name in reversed(record.get("new_files", [])):
            here, there = self.app_dir / name, source / name
            if here.is_file() and not there.exists():
                self.system.move(here, there)
        for name in record.get("old_files", []):
            moved, original = swap / name, self.app_dir / name
            if moved.is_file():
                if original.exists():
                    raise UpdateError("broken", [original])
                self.system.move(moved, original)
        existing = {key(name) for name in record.get("existing_dirs", [])}
        created = {parent for name in record.get("new_files", []) for parent in parents(name)}
        for name in sorted(created, key=lambda value: -value.count("/")):
            path = self.app_dir / name
            if key(name) not in existing and path.is_dir() and not any(path.iterdir()):
                path.rmdir()
        if swap.exists() and not any(path.is_file() for path in swap.rglob("*")):
            remove_tree(swap)
        self.result(record, "undone")
        return self.write(record, ROLLED_BACK, required=False)

    def result(self, record: dict, status: str) -> None:
        value = {"format": FORMAT, "operation": record.get("operation"), "status": status,
                 "reason": record.get("reason") if status != "ok" else None,
                 "from_version": record.get("old_version") or record.get("from_version"),
                 "to_version": record.get("to_version"), "finished": time.time()}
        try:
            write_json(self.folder / "result.json", value)
        except UpdateError:
            pass  # only a message for the next start

    def remove_empty_parents(self, old_files, keep) -> None:
        needed = {key(parent) for name in keep for parent in parents(name)}
        for name in sorted({parent for name in old_files for parent in parents(name)}, key=lambda value: -value.count("/")):
            path = self.app_dir / name
            if key(name) not in needed and path.is_dir() and not any(path.iterdir()):
                path.rmdir()

    def recover(self, wait_pid=None) -> dict | None:
        """Finish or undo an interrupted operation (``None``: there was none)."""
        with OperationLock(self.folder, self.system):
            record = interrupted(self.app_dir)
            if record is None:
                return None
            self.wait_for(wait_pid)
            state = record.get("state")
            started = started_marker(self.app_dir, str(record.get("token", ""))).exists()
            if state == COMMITTING or state == STARTING and started:
                return self.commit(record)
            if state not in (MOVING_OUT, MOVING_IN, CHECKING, STARTING, ROLLING_BACK):
                raise UpdateError("broken")
            return self.undo(record, record.get("reason") or "interrupted")


def parents(name: str) -> list[str]:
    """``a/b/c.txt`` → ``a``, ``a/b``."""
    parts = name.split("/")
    return ["/".join(parts[:depth]) for depth in range(1, len(parts))]
