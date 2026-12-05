"""Helpers shared by the update tests: version folders, a system whose steps can be made to fail,
and OpenSSH signatures made with test keys."""
import base64
import hashlib
import json

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from sumire import update_core as core
from sumire import update_signing as signing
from sumire.update_core import System


def write_version(folder, version, files):
    files = {"sumire.exe": f"exe {version}".encode(),
             "build-info.json": json.dumps({"package_version": version, "data_format": 1}).encode(), **files}
    for name, data in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    listing = "".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in sorted(files.items()))
    (folder / core.MANIFEST).write_text(listing, encoding="utf-8")
    return files


def contents(folder, skip_update=True):
    result = {}
    for path in folder.rglob("*"):
        relative = path.relative_to(folder).as_posix()
        if skip_update and relative.split("/")[0] == core.UPDATE_DIR:
            continue
        if path.is_file():
            result[relative] = path.read_bytes()
    return result


def folders(folder):
    return {path.relative_to(folder).as_posix() for path in folder.rglob("*")
            if path.is_dir() and path.relative_to(folder).parts[0] != core.UPDATE_DIR}


class Crash(BaseException):
    """A power cut: nothing after it runs, not even the operation's own undo."""


class FakeProcess:
    def __init__(self, code=None):
        self.code = code

    def poll(self):
        return self.code


class FakeSystem(System):
    retries = 2
    retry_delay = 0

    def __init__(self, *, fail_move=None, fail_journal=None, start="ok", running=(), alive=()):
        self.moves = 0
        self.journals = 0
        self.fail_move = fail_move or {}
        self.fail_journal = fail_journal or {}
        self.started = []
        self.start_mode = start
        self.running_pids = list(running)
        self.alive_pids = set(alive)
        self.states = []
        self.clock = 0.0

    def move(self, source, target):
        self.moves += 1
        failure = self.fail_move.get(self.moves)
        if failure is not None:
            raise failure
        super().move(source, target)

    def write_journal(self, folder, value):
        self.journals += 1
        failure = self.fail_journal.get(self.journals)
        if failure is not None:
            raise failure
        super().write_journal(folder, value)
        self.states.append(value["state"])

    def alive(self, pid):
        return pid in self.alive_pids

    def running(self, app_dir, exclude):
        return self.running_pids

    def start(self, exe, arguments):
        self.started.append((exe.name, list(arguments)))
        if arguments and self.start_mode == "ok":
            core.mark_started(exe.parent, arguments[1])
            return FakeProcess()
        if arguments and self.start_mode == "slow":
            return FakeProcess()  # never shows its window, never ends
        if arguments and self.start_mode == "crash":
            return FakeProcess(code=1)
        if arguments and self.start_mode == "missing":
            raise OSError("cannot start")
        return FakeProcess()

    def now(self):
        self.clock += 1.0
        return self.clock

    def sleep(self, seconds):
        pass


def new_key():
    private = Ed25519PrivateKey.generate()
    raw = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return private, raw


def sign(private, message, namespace, *, hash_name=b"sha512", key=None, trailing=b"", signature_type=b"ssh-ed25519"):
    """An armored SSHSIG as ``ssh-keygen -Y sign`` writes it (variations for the negative tests)."""
    raw = key or private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    digest = getattr(hashlib, hash_name.decode())(message).digest()
    data = b"SSHSIG" + signing.wire(namespace.encode(), b"", hash_name, digest)
    value = private.sign(data)
    blob = (b"SSHSIG" + (1).to_bytes(4, "big") + signing.wire(signing.wire(b"ssh-ed25519", raw), namespace.encode(), b"",
                                                              hash_name, signing.wire(signature_type, value)) + trailing)
    text = base64.b64encode(blob).decode()
    lines = [text[i:i + 70] for i in range(0, len(text), 70)]
    return "-----BEGIN SSH SIGNATURE-----\n" + "\n".join(lines) + "\n-----END SSH SIGNATURE-----\n"
