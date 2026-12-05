"""The release side of signed updates: the document the maintainer signs, checking it, rotating keys,
and the ZIP layout the app expects (``Sumire/`` at the top, the updater inside)."""
import hashlib
import json
import shutil
import subprocess
import zipfile

import pytest

from scripts import package_windows, update_manifest, verify_distribution
from sumire import DISPLAY_VERSION, update_keys
from sumire import update_signing as signing
from sumire.update_core import UpdateError
from update_support import new_key, sign


@pytest.fixture
def keys(monkeypatch):
    found = {"signing": new_key(), "recovery": new_key(), "other": new_key()}
    monkeypatch.setattr(update_keys, "SIGNING_KEYS", (signing.key_line(found["signing"][1]),))
    monkeypatch.setattr(update_keys, "RECOVERY_KEYS", (signing.key_line(found["recovery"][1]),))
    return found


@pytest.fixture
def release(tmp_path):
    archive = tmp_path / f"Sumire-v{DISPLAY_VERSION}-win64.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("Sumire/sumire.exe", b"exe")
        bundle.writestr("Sumire/updater/sumire-update.exe", b"updater")
    document = tmp_path / "sumire-update.json"
    document.write_bytes(package_windows.update_document(archive))
    return archive, document


def test_the_document_describes_the_zip(release):
    archive, document = release
    value = json.loads(document.read_text(encoding="utf-8"))
    assert value == {"format": 1, "app": "Sumire", "version": DISPLAY_VERSION, "platform": "win64", "file": archive.name,
                     "size": archive.stat().st_size, "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                     "unpacked_size": len(b"exe") + len(b"updater"), "files": 2}


def test_check_accepts_what_the_app_accepts(release, keys, tmp_path):
    archive, document = release
    signature = tmp_path / "sumire-update.json.sig"
    signature.write_text(sign(keys["signing"][0], document.read_bytes(), "sumire-update"), encoding="utf-8")
    assert update_manifest.main(["check", str(archive), str(document), str(signature)]) == 0
    signature.write_text(sign(keys["other"][0], document.read_bytes(), "sumire-update"), encoding="utf-8")
    assert update_manifest.main(["check", str(archive), str(document), str(signature)]) == 1


def test_check_refuses_a_zip_that_is_not_the_one_signed(release, keys, tmp_path):
    archive, document = release
    signature = tmp_path / "sumire-update.json.sig"
    signature.write_text(sign(keys["signing"][0], document.read_bytes(), "sumire-update"), encoding="utf-8")
    with zipfile.ZipFile(archive, "a") as bundle:
        bundle.writestr("Sumire/extra.txt", b"x")
    with pytest.raises(UpdateError):
        update_manifest.check(archive, document, signature)


def test_a_key_list_rotates_the_signing_key(release, keys, tmp_path):
    archive, document = release
    for name in ("other", "signing"):
        (tmp_path / f"{name}.pub").write_text(signing.key_line(keys[name][1], name) + "\n", encoding="utf-8")
    listing = tmp_path / "sumire-keys.json"
    assert update_manifest.main(["key-list", "--serial", "2", "--signing", str(tmp_path / "other.pub"),
                                 "--revoke", str(tmp_path / "signing.pub"), "-o", str(listing)]) == 0
    listing_signature = tmp_path / "sumire-keys.json.sig"
    listing_signature.write_text(sign(keys["recovery"][0], listing.read_bytes(), "sumire-keys"), encoding="utf-8")
    signature = tmp_path / "sumire-update.json.sig"
    signature.write_text(sign(keys["other"][0], document.read_bytes(), "sumire-update"), encoding="utf-8")
    assert update_manifest.check(archive, document, signature, (listing, listing_signature)).version == DISPLAY_VERSION
    signature.write_text(sign(keys["signing"][0], document.read_bytes(), "sumire-update"), encoding="utf-8")
    with pytest.raises(UpdateError):  # revoked by the list
        update_manifest.check(archive, document, signature, (listing, listing_signature))


def test_a_key_list_must_be_newer_and_keep_a_signing_key(keys, tmp_path):
    (tmp_path / "a.pub").write_text(signing.key_line(keys["signing"][1]), encoding="utf-8")
    with pytest.raises(ValueError):
        update_manifest.key_list(update_keys.TRUST_SERIAL, [tmp_path / "a.pub"], [], [])
    with pytest.raises(ValueError):
        update_manifest.key_list(5, [tmp_path / "a.pub"], [], [tmp_path / "a.pub"])


def test_allowed_signers_and_fingerprints(keys):
    lines = update_manifest.allowed_signers().splitlines()
    assert lines == [f'sumire-release namespaces="sumire-update" {signing.key_line(keys["signing"][1])}',
                     f'sumire-recovery namespaces="sumire-keys" {signing.key_line(keys["recovery"][1])}']
    assert update_manifest.fingerprints().count("SHA256:") == 2


def test_allowed_signers_written_to_a_file_is_plain_ascii(keys, tmp_path):
    target = tmp_path / "allowed_signers"
    assert update_manifest.main(["allowed-signers", "-o", str(target)]) == 0
    assert target.read_bytes() == update_manifest.allowed_signers().encode("ascii")


@pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="OpenSSH is not installed")
def test_the_maintainers_steps_with_openssh(release, monkeypatch, tmp_path):
    """Exactly what docs/DEVELOPMENT.md tells the maintainer to run (with a throwaway key, no passphrase)."""
    archive, document = release
    key = tmp_path / "signing"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", str(key)], check=True)
    monkeypatch.setattr(update_keys, "SIGNING_KEYS", (key.with_suffix(".pub").read_text(encoding="utf-8").strip(),))
    monkeypatch.setattr(update_keys, "RECOVERY_KEYS", ())
    subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", "sumire-update", str(document)], check=True,
                   capture_output=True)
    signature = document.with_name(document.name + ".sig")
    assert update_manifest.main(["check", str(archive), str(document), str(signature)]) == 0
    signers = tmp_path / "allowed_signers"
    assert update_manifest.main(["allowed-signers", "-o", str(signers)]) == 0
    with open(document, "rb") as stream:
        verified = subprocess.run(["ssh-keygen", "-Y", "verify", "-f", str(signers), "-I", "sumire-release",
                                   "-n", "sumire-update", "-s", str(signature)], stdin=stream, capture_output=True)
    assert verified.returncode == 0, verified.stderr


def test_the_zip_layout_the_app_expects():
    assert package_windows.TOP == "Sumire"
    assert package_windows.NAME == f"Sumire-v{DISPLAY_VERSION}-win64"
    assert "cryptography" in package_windows.LICENSED and "cffi" in package_windows.LICENSED
    assert package_windows.UPDATER_FORBIDDEN.search("_internal/PySide6/Qt6Core.dll")
    assert package_windows.UPDATER_FORBIDDEN.search("_internal\\cryptography\\hazmat")
    assert not package_windows.UPDATER_FORBIDDEN.search("_internal/base_library.zip")


def test_the_distribution_check_wants_this_sources_keys_in_the_exe(keys, capsys):
    fingerprint = signing.fingerprint
    detail = {"cryptography": "51.0.1", "serial": update_keys.TRUST_SERIAL,
              "signing_keys": [fingerprint(keys["signing"][1])], "recovery_keys": [fingerprint(keys["recovery"][1])]}
    assert verify_distribution.check_update_keys(detail, False) == detail
    with pytest.raises(AssertionError):  # built from another source
        verify_distribution.check_update_keys({**detail, "signing_keys": [fingerprint(keys["other"][1])]}, True)


def test_the_distribution_check_refuses_a_build_without_keys_unless_told(monkeypatch, capsys):
    monkeypatch.setattr(update_keys, "SIGNING_KEYS", ())
    monkeypatch.setattr(update_keys, "RECOVERY_KEYS", ())
    detail = {"cryptography": "51.0.1", "serial": update_keys.TRUST_SERIAL, "signing_keys": [], "recovery_keys": []}
    with pytest.raises(AssertionError):
        verify_distribution.check_update_keys(detail, False)
    assert verify_distribution.check_update_keys(detail, True) == detail
    assert "WARNING: no update keys" in capsys.readouterr().out
