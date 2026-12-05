"""Signatures on updates: OpenSSH signatures (``ssh-keygen -Y sign``) with Ed25519 keys.

The Ed25519 arithmetic is ``cryptography``'s; this module only reads the OpenSSH formats
(PROTOCOL.sshsig) and decides which keys are trusted.

A release carries ``sumire-update.json`` (the app, version, platform and the ZIP's name, size and
SHA-256), signed with a signing key. It may also carry ``sumire-keys.json``, signed with a recovery
key: a numbered key list that replaces the signing keys or revokes a key. Once the app has seen a
list, it keeps it (``update-trust.json`` in the settings folder) and never accepts an older one.
"""
from __future__ import annotations

import base64
import hashlib
import json
import struct
from dataclasses import dataclass, field
from pathlib import Path

from . import update_keys
from .update_core import UpdateError, version_tuple, write_json

APP = "Sumire"
PLATFORM = "win64"
UPDATE_NAMESPACE = "sumire-update"
KEYS_NAMESPACE = "sumire-keys"
KEY_TYPE = b"ssh-ed25519"
MAX_DOCUMENT = 64 * 1024
MAX_SIGNATURE = 8 * 1024
MAX_ZIP = 512 * 1024 * 1024
MAX_UNPACKED = 2 * 1024 * 1024 * 1024


class SignatureError(UpdateError):
    """The signature or what it signs is not acceptable. Never skipped: the update stops."""


# --- the OpenSSH formats ---------------------------------------------------------------------

class Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.offset = 0

    def take(self, count: int) -> bytes:
        if count < 0 or self.offset + count > len(self.data):
            raise SignatureError("signature")
        value = self.data[self.offset:self.offset + count]
        self.offset += count
        return value

    def uint32(self) -> int:
        return struct.unpack(">I", self.take(4))[0]

    def string(self) -> bytes:
        return self.take(self.uint32())

    def end(self) -> None:
        if self.offset != len(self.data):
            raise SignatureError("signature")


def wire(*values: bytes) -> bytes:
    return b"".join(struct.pack(">I", len(value)) + value for value in values)


def raw_key(blob: bytes) -> bytes:
    """The 32 bytes of an ssh-ed25519 public key in its wire form."""
    reader = Reader(blob)
    if reader.string() != KEY_TYPE:
        raise SignatureError("signature")
    key = reader.string()
    reader.end()
    if len(key) != 32:
        raise SignatureError("signature")
    return key


def public_key(line: str) -> bytes:
    """``ssh-ed25519 AAAA… comment`` (a line of a .pub file) → the raw key."""
    parts = line.strip().split()
    if len(parts) < 2 or parts[0] != KEY_TYPE.decode():
        raise SignatureError("keys")
    try:
        blob = base64.b64decode(parts[1], validate=True)
    except ValueError as error:
        raise SignatureError("keys") from error
    try:
        return raw_key(blob)
    except SignatureError as error:
        raise SignatureError("keys") from error


def key_line(key: bytes, comment: str = "") -> str:
    text = f"{KEY_TYPE.decode()} {base64.b64encode(wire(KEY_TYPE, key)).decode()}"
    return f"{text} {comment}".strip()


def fingerprint(key: bytes) -> str:
    """As ``ssh-keygen -l`` prints it: SHA256:…"""
    digest = hashlib.sha256(wire(KEY_TYPE, key)).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


def signed_data(namespace: str, message: bytes, reserved: bytes = b"") -> bytes:
    return b"SSHSIG" + wire(namespace.encode(), reserved, b"sha512", hashlib.sha512(message).digest())


def read_signature(text: str) -> tuple[bytes, str, bytes, bytes]:
    """An armored SSHSIG → (public key, namespace, reserved, signature)."""
    if len(text) > MAX_SIGNATURE:
        raise SignatureError("signature")
    lines = [line.strip() for line in text.strip().splitlines()]
    if len(lines) < 3 or lines[0] != "-----BEGIN SSH SIGNATURE-----" or lines[-1] != "-----END SSH SIGNATURE-----":
        raise SignatureError("signature")
    try:
        blob = base64.b64decode("".join(lines[1:-1]), validate=True)
    except ValueError as error:
        raise SignatureError("signature") from error
    reader = Reader(blob)
    if reader.take(6) != b"SSHSIG" or reader.uint32() != 1:
        raise SignatureError("signature")
    key = raw_key(reader.string())
    namespace = reader.string()
    reserved = reader.string()
    if reader.string() != b"sha512":  # what ssh-keygen uses; nothing weaker is accepted
        raise SignatureError("signature")
    signature = Reader(reader.string())
    reader.end()
    if signature.string() != KEY_TYPE:
        raise SignatureError("signature")
    value = signature.string()
    signature.end()
    if len(value) != 64:
        raise SignatureError("signature")
    try:
        return key, namespace.decode("ascii"), reserved, value
    except UnicodeDecodeError as error:
        raise SignatureError("signature") from error


def verify(message: bytes, signature_text: str, namespace: str, trusted) -> bytes:
    """The trusted key that signed ``message`` in ``namespace``; anything else raises."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    key, signed_namespace, reserved, value = read_signature(signature_text)
    if signed_namespace != namespace:
        raise SignatureError("signature")
    if key not in set(trusted):
        raise SignatureError("untrusted")
    try:
        Ed25519PublicKey.from_public_bytes(key).verify(value, signed_data(namespace, message, reserved))
    except (InvalidSignature, ValueError) as error:
        raise SignatureError("signature") from error
    return key


# --- which keys are trusted ---------------------------------------------------------------------

@dataclass(frozen=True)
class Trust:
    serial: int
    signing: tuple[bytes, ...]
    recovery: tuple[bytes, ...]
    revoked: frozenset[bytes] = field(default_factory=frozenset)
    # The recovery keys that signed the key lists leading here (none for the built-in list). If a later
    # version revokes one of them (update_keys.REVOKED_KEYS), the kept list is dropped: a list made with
    # a leaked recovery key does not outlive a reinstall, however high its serial.
    signed_with: frozenset[bytes] = field(default_factory=frozenset)

    def signing_keys(self) -> tuple[bytes, ...]:
        return tuple(key for key in self.signing if key not in self.revoked)

    def recovery_keys(self) -> tuple[bytes, ...]:
        return tuple(key for key in self.recovery if key not in self.revoked)

    def to_json(self) -> dict:
        return {"format": 1, "app": APP, "serial": self.serial,
                "signing_keys": [key_line(key) for key in self.signing],
                "recovery_keys": [key_line(key) for key in self.recovery],
                "revoked": sorted(key_line(key) for key in self.revoked),
                "signed_with": sorted(key_line(key) for key in self.signed_with)}


def embedded_trust() -> Trust:
    return Trust(update_keys.TRUST_SERIAL, tuple(public_key(line) for line in update_keys.SIGNING_KEYS),
                 tuple(public_key(line) for line in update_keys.RECOVERY_KEYS),
                 frozenset(public_key(line) for line in update_keys.REVOKED_KEYS))


def parse_trust(value, *, require_recovery=True) -> Trust:
    if not isinstance(value, dict) or value.get("format") != 1 or value.get("app") != APP:
        raise SignatureError("keys")
    serial = value.get("serial")
    if type(serial) is not int or not 1 <= serial < 2 ** 31:
        raise SignatureError("keys")
    lists = {}
    for name in ("signing_keys", "recovery_keys", "revoked", "signed_with"):
        entries = value.get(name, [])
        if not isinstance(entries, list) or len(entries) > 16 or not all(isinstance(entry, str) for entry in entries):
            raise SignatureError("keys")
        lists[name] = tuple(public_key(entry) for entry in entries)
    trust = Trust(serial, lists["signing_keys"], lists["recovery_keys"], frozenset(lists["revoked"]),
                  frozenset(lists["signed_with"]))
    if not trust.signing_keys() or require_recovery and not trust.recovery_keys():
        raise SignatureError("keys")
    return trust


def stored_trust(path: Path) -> Trust | None:
    """The key list kept from an earlier check (``None`` when there is none or it is damaged)."""
    from .update_core import read_json
    value = read_json(path, limit=MAX_DOCUMENT)
    try:
        return parse_trust(value) if value is not None else None
    except SignatureError:
        return None


def current_trust(path: Path) -> Trust:
    """The newest of the built-in and the kept key lists; a revoked key stays revoked."""
    embedded = embedded_trust()
    stored = stored_trust(path)
    if stored is not None and stored.signed_with & embedded.revoked:
        stored = None  # adopted with a recovery key this version revokes
    if stored is None or stored.serial <= embedded.serial:
        newest = embedded
    else:
        newest = stored
    revoked = embedded.revoked | (stored.revoked if stored else frozenset())
    return Trust(newest.serial, newest.signing, newest.recovery, frozenset(revoked))


def adopt_keys(document: bytes, signature_text: str, trust: Trust) -> Trust:
    """A newer key list signed by a recovery key; an older or equal one changes nothing."""
    if len(document) > MAX_DOCUMENT:
        raise SignatureError("keys")
    signer = verify(document, signature_text, KEYS_NAMESPACE, trust.recovery_keys())
    try:
        value = json.loads(document.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise SignatureError("keys") from error
    if isinstance(value, dict) and "recovery_keys" not in value:
        value = {**value, "recovery_keys": [key_line(key) for key in trust.recovery]}
    if isinstance(value, dict):
        value = {key: item for key, item in value.items() if key != "signed_with"}  # only the app records it
    listed = parse_trust(value)
    if listed.serial <= trust.serial:
        return trust
    return Trust(listed.serial, listed.signing, listed.recovery, trust.revoked | listed.revoked,
                 trust.signed_with | {signer})


def save_trust(path: Path, trust: Trust) -> None:
    write_json(path, trust.to_json())


# --- the signed manifest of a release ------------------------------------------------------------

@dataclass(frozen=True)
class Manifest:
    version: str
    file: str
    size: int
    sha256: str
    unpacked_size: int
    files: int


def zip_name(version: str) -> str:
    return f"Sumire-v{version}-{PLATFORM}.zip"


def check_manifest(document: bytes, signature_text: str, trust: Trust, *, release_version: str,
                   current_version: str) -> Manifest:
    """The release's signed description. Every field must agree with the release; none is optional."""
    if not trust.signing_keys():
        raise SignatureError("no_keys")
    if len(document) > MAX_DOCUMENT:
        raise SignatureError("manifest")
    verify(document, signature_text, UPDATE_NAMESPACE, trust.signing_keys())
    try:
        value = json.loads(document.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise SignatureError("manifest") from error
    expected = {"format": int, "app": str, "version": str, "platform": str, "file": str, "size": int,
                "sha256": str, "unpacked_size": int, "files": int}
    if not isinstance(value, dict) or any(type(value.get(name)) is not kind for name, kind in expected.items()):
        raise SignatureError("manifest")
    if value["format"] != 1 or value["app"] != APP or value["platform"] != PLATFORM:
        raise SignatureError("manifest")
    version = value["version"]
    try:
        newer = version_tuple(version) > version_tuple(current_version)
    except ValueError as error:
        raise SignatureError("manifest") from error
    if version != release_version or value["file"] != zip_name(version):
        raise SignatureError("manifest")
    if not newer:
        raise SignatureError("not_newer")  # an older signed release offered as the latest
    digest = value["sha256"]
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise SignatureError("manifest")
    if not 0 < value["size"] <= MAX_ZIP or not 0 < value["unpacked_size"] <= MAX_UNPACKED or not 0 < value["files"] <= 20000:
        raise SignatureError("manifest")
    return Manifest(version, value["file"], value["size"], digest, value["unpacked_size"], value["files"])


def manifest_document(version: str, size: int, sha256: str, unpacked_size: int, files: int) -> bytes:
    """What the release script writes (and the maintainer signs)."""
    value = {"format": 1, "app": APP, "version": version, "platform": PLATFORM, "file": zip_name(version),
             "size": size, "sha256": sha256, "unpacked_size": unpacked_size, "files": files}
    return (json.dumps(value, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
