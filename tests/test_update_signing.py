"""Update signatures: the OpenSSH format, the signed manifest, and replacing or revoking keys."""
import json
import shutil
import subprocess

import pytest

from sumire import update_keys
from sumire import update_signing as signing
from sumire.update_signing import SignatureError, Trust
from update_support import new_key, sign


@pytest.fixture
def keys():
    return {"signing": new_key(), "recovery": new_key(), "other": new_key()}


@pytest.fixture
def trust(keys):
    return Trust(1, (keys["signing"][1],), (keys["recovery"][1],))


def manifest(version="1.8.1", **changes):
    value = json.loads(signing.manifest_document(version, 49_000_000, "a" * 64, 104_000_000, 429))
    value.update(changes)
    return json.dumps(value).encode()


# --- the format ------------------------------------------------------------------------------------

def test_a_signature_verifies_and_names_its_key(keys):
    private, raw = keys["signing"]
    assert signing.verify(b"message", sign(private, b"message", "sumire-update"), "sumire-update", [raw]) == raw


@pytest.mark.parametrize("change", ["message", "namespace", "untrusted", "sha256", "trailing", "type", "armor", "base64"])
def test_signatures_that_must_be_refused(keys, change):
    private, raw = keys["signing"]
    message, namespace, trusted = b"message", "sumire-update", [raw]
    text = sign(private, message, namespace)
    if change == "message":
        message = b"messagE"
    elif change == "namespace":
        text = sign(private, message, "sumire-keys")
    elif change == "untrusted":
        trusted = [keys["other"][1]]
    elif change == "sha256":
        text = sign(private, message, namespace, hash_name=b"sha256")
    elif change == "trailing":
        text = sign(private, message, namespace, trailing=b"\x00")
    elif change == "type":
        text = sign(private, message, namespace, signature_type=b"ssh-rsa")
    elif change == "armor":
        text = text.replace("SSH SIGNATURE", "PGP SIGNATURE")
    elif change == "base64":
        text = text.replace("\n", "\n*", 1)
    with pytest.raises(SignatureError) as error:
        signing.verify(message, text, namespace, trusted)
    assert error.value.code == ("untrusted" if change == "untrusted" else "signature")


def test_a_signature_by_a_trusted_key_over_other_data_is_refused(keys):
    private, raw = keys["signing"]
    text = sign(private, b"other", "sumire-update")
    with pytest.raises(SignatureError):
        signing.verify(b"message", text, "sumire-update", [raw])


def test_key_lines_round_trip_and_fingerprints(keys):
    raw = keys["signing"][1]
    line = signing.key_line(raw, "Sumire signing key 1")
    assert signing.public_key(line) == raw
    assert signing.fingerprint(raw).startswith("SHA256:") and "=" not in signing.fingerprint(raw)
    for bad in ("ssh-rsa AAAA", "ssh-ed25519 ***", "ssh-ed25519", signing.key_line(raw)[:-4]):
        with pytest.raises(SignatureError):
            signing.public_key(bad)


@pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="needs OpenSSH's ssh-keygen")
def test_ssh_keygen_signatures_verify_and_ours_verify_with_ssh_keygen(tmp_path, keys):
    key = tmp_path / "key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", str(key)], check=True)
    document = tmp_path / "sumire-update.json"
    document.write_bytes(manifest())
    subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", "sumire-update", str(document)],
                   check=True, capture_output=True)
    raw = signing.public_key((tmp_path / "key.pub").read_text())
    text = (tmp_path / "sumire-update.json.sig").read_text()
    assert signing.verify(document.read_bytes(), text, "sumire-update", [raw]) == raw
    with pytest.raises(SignatureError):
        signing.verify(document.read_bytes(), text, "sumire-keys", [raw])
    # The other way round: what the tests make is what ssh-keygen accepts.
    private, own = keys["signing"]
    (tmp_path / "allowed").write_text(f"release namespaces=\"sumire-update\" {signing.key_line(own)}\n")
    (tmp_path / "ours.sig").write_text(sign(private, document.read_bytes(), "sumire-update"))
    checked = subprocess.run(["ssh-keygen", "-Y", "verify", "-f", str(tmp_path / "allowed"), "-I", "release",
                              "-n", "sumire-update", "-s", str(tmp_path / "ours.sig")],
                             input=document.read_bytes(), capture_output=True)
    assert checked.returncode == 0, checked.stderr


# --- the signed manifest ------------------------------------------------------------------------------

def check(trust, keys, document, *, signer="signing", namespace="sumire-update", release="1.8.1", current="1.8.0"):
    text = sign(keys[signer][0], document, namespace)
    return signing.check_manifest(document, text, trust, release_version=release, current_version=current)


def test_a_signed_manifest_describes_the_zip(trust, keys):
    result = check(trust, keys, manifest())
    assert result == signing.Manifest("1.8.1", "Sumire-v1.8.1-win64.zip", 49_000_000, "a" * 64, 104_000_000, 429)


@pytest.mark.parametrize("change", [
    {"app": "Other"}, {"platform": "linux64"}, {"version": "1.8.2"}, {"file": "Sumire-v1.8.1-win64.zip.exe"},
    {"sha256": "A" * 64}, {"sha256": "a" * 63}, {"size": 0}, {"size": 600 * 1024 * 1024}, {"size": True},
    {"unpacked_size": 3 * 1024 ** 3}, {"files": 0}, {"format": 2}, {"version": "1.8"},
])
def test_manifests_that_do_not_match_the_release_are_refused(trust, keys, change):
    with pytest.raises(SignatureError) as error:
        check(trust, keys, manifest(**change))
    assert error.value.code == "manifest"


def test_a_manifest_missing_a_field_is_refused(trust, keys):
    value = json.loads(manifest())
    del value["sha256"]
    with pytest.raises(SignatureError):
        check(trust, keys, json.dumps(value).encode())


@pytest.mark.parametrize("current", ["1.8.1", "1.9.0", "2.0.0"])
def test_an_older_or_the_same_release_is_never_installed_as_an_update(trust, keys, current):
    with pytest.raises(SignatureError) as error:
        check(trust, keys, manifest(), current=current)
    assert error.value.code == "not_newer"


def test_only_a_signing_key_signs_releases(trust, keys):
    with pytest.raises(SignatureError) as error:
        check(trust, keys, manifest(), signer="recovery")
    assert error.value.code == "untrusted"
    with pytest.raises(SignatureError):
        check(trust, keys, manifest(), namespace="sumire-keys")


def test_without_built_in_keys_nothing_is_installed(keys):
    with pytest.raises(SignatureError) as error:
        check(Trust(1, (), ()), keys, manifest())
    assert error.value.code == "no_keys"


# --- replacing and revoking keys ---------------------------------------------------------------------------

def key_list(serial, signing_keys, recovery_keys=None, revoked=()):
    value = {"format": 1, "app": "Sumire", "serial": serial, "signing_keys": [signing.key_line(k) for k in signing_keys],
             "revoked": [signing.key_line(k) for k in revoked]}
    if recovery_keys is not None:
        value["recovery_keys"] = [signing.key_line(k) for k in recovery_keys]
    return json.dumps(value).encode()


def test_a_leaked_signing_key_is_revoked_with_the_recovery_key(trust, keys):
    leaked, new = keys["signing"][1], keys["other"]
    document = key_list(2, [new[1]], revoked=[leaked])
    adopted = signing.adopt_keys(document, sign(keys["recovery"][0], document, "sumire-keys"), trust)
    assert adopted.serial == 2 and adopted.signing_keys() == (new[1],)
    with pytest.raises(SignatureError) as error:
        check(adopted, keys, manifest())  # the leaked key no longer signs anything
    assert error.value.code == "untrusted"
    text = sign(new[0], manifest(), "sumire-update")
    assert signing.check_manifest(manifest(), text, adopted, release_version="1.8.1", current_version="1.8.0")


def test_a_signing_key_cannot_change_the_key_list(trust, keys):
    document = key_list(2, [keys["other"][1]])
    with pytest.raises(SignatureError) as error:
        signing.adopt_keys(document, sign(keys["signing"][0], document, "sumire-keys"), trust)
    assert error.value.code == "untrusted"


def test_an_older_key_list_changes_nothing(trust, keys):
    newer = Trust(5, trust.signing, trust.recovery)
    document = key_list(3, [keys["other"][1]])
    assert signing.adopt_keys(document, sign(keys["recovery"][0], document, "sumire-keys"), newer) == newer


def test_the_recovery_key_can_be_replaced_and_the_old_one_stops_working(trust, keys):
    replacement = new_key()
    document = key_list(2, [keys["signing"][1]], recovery_keys=[replacement[1]], revoked=[keys["recovery"][1]])
    adopted = signing.adopt_keys(document, sign(keys["recovery"][0], document, "sumire-keys"), trust)
    later = key_list(3, [keys["other"][1]])
    with pytest.raises(SignatureError):
        signing.adopt_keys(later, sign(keys["recovery"][0], later, "sumire-keys"), adopted)
    assert signing.adopt_keys(later, sign(replacement[0], later, "sumire-keys"), adopted).serial == 3


def test_a_kept_key_list_outranks_an_older_built_in_one_and_revocations_stay(tmp_path, trust, keys, monkeypatch):
    path = tmp_path / "update-trust.json"
    monkeypatch.setattr(update_keys, "TRUST_SERIAL", 1)
    monkeypatch.setattr(update_keys, "SIGNING_KEYS", (signing.key_line(keys["signing"][1]),))
    monkeypatch.setattr(update_keys, "RECOVERY_KEYS", (signing.key_line(keys["recovery"][1]),))
    assert signing.current_trust(path) == signing.embedded_trust()
    adopted = Trust(2, (keys["other"][1],), (keys["recovery"][1],), frozenset({keys["signing"][1]}))
    signing.save_trust(path, adopted)
    assert signing.current_trust(path) == adopted
    # A later version built in a newer list that lists the revoked key again: it stays revoked.
    monkeypatch.setattr(update_keys, "TRUST_SERIAL", 3)
    monkeypatch.setattr(update_keys, "SIGNING_KEYS", (signing.key_line(keys["signing"][1]),))
    current = signing.current_trust(path)
    assert current.serial == 3 and current.signing_keys() == ()


def test_a_kept_list_remembers_which_recovery_keys_made_it(tmp_path, trust, keys):
    document = key_list(2, [keys["other"][1]])
    adopted = signing.adopt_keys(document, sign(keys["recovery"][0], document, "sumire-keys"), trust)
    assert adopted.signed_with == {keys["recovery"][1]}
    path = tmp_path / "update-trust.json"
    signing.save_trust(path, adopted)
    assert signing.stored_trust(path) == adopted
    # A published list cannot claim who signed it: only the app records that.
    forged = json.loads(key_list(3, [keys["other"][1]]))
    forged["signed_with"] = []
    document = json.dumps(forged).encode()
    again = signing.adopt_keys(document, sign(keys["recovery"][0], document, "sumire-keys"), adopted)
    assert again.signed_with == {keys["recovery"][1]}


def test_a_list_made_with_a_leaked_recovery_key_ends_when_a_version_revokes_that_key(tmp_path, keys, monkeypatch):
    """The recovery key leaked and a forged list (huge serial, the attacker's own keys) reached the app first.
    A version that revokes the leaked recovery key, installed by hand, drops that list."""
    path = tmp_path / "update-trust.json"
    monkeypatch.setattr(update_keys, "TRUST_SERIAL", 1)
    monkeypatch.setattr(update_keys, "SIGNING_KEYS", (signing.key_line(keys["signing"][1]),))
    monkeypatch.setattr(update_keys, "RECOVERY_KEYS", (signing.key_line(keys["recovery"][1]),))
    attacker_signing, attacker_recovery = new_key(), new_key()
    forged = key_list(2 ** 31 - 1, [attacker_signing[1]], recovery_keys=[attacker_recovery[1]])
    poisoned = signing.adopt_keys(forged, sign(keys["recovery"][0], forged, "sumire-keys"), signing.current_trust(path))
    signing.save_trust(path, poisoned)
    assert signing.current_trust(path).signing_keys() == (attacker_signing[1],)
    # The fixed version: new keys, the leaked recovery key revoked, a serial far below the forged one.
    replacement_signing, replacement_recovery = new_key(), new_key()
    monkeypatch.setattr(update_keys, "TRUST_SERIAL", 2)
    monkeypatch.setattr(update_keys, "SIGNING_KEYS", (signing.key_line(replacement_signing[1]),))
    monkeypatch.setattr(update_keys, "RECOVERY_KEYS", (signing.key_line(replacement_recovery[1]),))
    monkeypatch.setattr(update_keys, "REVOKED_KEYS", (signing.key_line(keys["recovery"][1]),))
    current = signing.current_trust(path)
    assert current.serial == 2 and current.signing_keys() == (replacement_signing[1],)
    assert current.recovery_keys() == (replacement_recovery[1],)
    # The leaked key cannot make another list either.
    again = key_list(2 ** 31 - 1, [attacker_signing[1]])
    with pytest.raises(SignatureError):
        signing.adopt_keys(again, sign(keys["recovery"][0], again, "sumire-keys"), current)


def test_a_chain_of_forged_lists_is_dropped_too(tmp_path, keys, monkeypatch):
    """The forged list named the attacker's own recovery key, which then signed a further list."""
    path = tmp_path / "update-trust.json"
    monkeypatch.setattr(update_keys, "SIGNING_KEYS", (signing.key_line(keys["signing"][1]),))
    monkeypatch.setattr(update_keys, "RECOVERY_KEYS", (signing.key_line(keys["recovery"][1]),))
    attacker = new_key()
    first = key_list(100, [keys["other"][1]], recovery_keys=[attacker[1]])
    trust = signing.adopt_keys(first, sign(keys["recovery"][0], first, "sumire-keys"), signing.current_trust(path))
    second = key_list(200, [keys["other"][1]])
    trust = signing.adopt_keys(second, sign(attacker[0], second, "sumire-keys"), trust)
    signing.save_trust(path, trust)
    assert signing.current_trust(path).serial == 200
    monkeypatch.setattr(update_keys, "REVOKED_KEYS", (signing.key_line(keys["recovery"][1]),))
    assert signing.current_trust(path).serial == update_keys.TRUST_SERIAL


def test_a_built_in_revocation_applies_without_any_list(tmp_path, keys, monkeypatch):
    monkeypatch.setattr(update_keys, "SIGNING_KEYS", (signing.key_line(keys["signing"][1]), signing.key_line(keys["other"][1])))
    monkeypatch.setattr(update_keys, "RECOVERY_KEYS", (signing.key_line(keys["recovery"][1]),))
    monkeypatch.setattr(update_keys, "REVOKED_KEYS", (signing.key_line(keys["signing"][1]),))
    assert signing.current_trust(tmp_path / "none.json").signing_keys() == (keys["other"][1],)


def test_a_damaged_kept_key_list_is_ignored(tmp_path, monkeypatch, keys):
    monkeypatch.setattr(update_keys, "SIGNING_KEYS", (signing.key_line(keys["signing"][1]),))
    monkeypatch.setattr(update_keys, "RECOVERY_KEYS", (signing.key_line(keys["recovery"][1]),))
    path = tmp_path / "update-trust.json"
    for text in ("{", json.dumps({"format": 1, "app": "Sumire", "serial": 9, "signing_keys": []}), "[]"):
        path.write_text(text)
        assert signing.current_trust(path) == signing.embedded_trust()


def test_the_built_in_keys_are_valid():
    trust = signing.embedded_trust()
    assert trust.serial >= 1
    assert len(trust.signing) == len(update_keys.SIGNING_KEYS)
    assert len(trust.revoked) == len(update_keys.REVOKED_KEYS)
    # A key both built in and revoked would quietly stop every update.
    assert not trust.revoked & (set(trust.signing) | set(trust.recovery))
