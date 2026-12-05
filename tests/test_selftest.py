"""The built app's --self-test, run here from the source in a fresh interpreter."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_self_test_passes_and_stays_inside_its_folder(tmp_path):
    folder = tmp_path / "self-test"
    environment = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "SUMIRE_SETTINGS_FILE": str(tmp_path / "user-settings.json")}
    result = subprocess.run([sys.executable, "-m", "sumire", "--self-test", str(folder)], cwd=ROOT, env=environment,
                            capture_output=True, text=True, timeout=600)
    report = json.loads((folder / "self-test.json").read_text(encoding="utf-8"))
    failed = {name: check["detail"] for name, check in report["checks"].items() if not check["ok"]}
    assert result.returncode == 0 and report["passed"], failed
    assert set(report["checks"]["interfaces"]["detail"]) == {"ja", "en", "zh_CN", "ja-1.25x", "ja-1.5x"}
    assert report["checks"]["update_signature"]["detail"]["cryptography"]
    assert all((folder / f"ui-{code}" / f"interface-{code}.png").is_file() for code in ("ja", "en", "zh_CN"))
    assert not (tmp_path / "user-settings.json").exists()  # the user's profile is never touched
    assert str(Path.home()) not in (folder / "self-test.json").read_text(encoding="utf-8")


def test_unknown_self_test_arguments_are_refused():
    from sumire.selftest import main
    assert main(["--self-test"]) == 2


def test_the_signature_check_uses_a_real_key_and_catches_a_check_that_accepts_anything(monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from sumire import selftest
    from sumire import update_signing as signing
    seed = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    raw = seed.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    assert signing.public_key(selftest.SIGNING_TEST_KEY) == raw
    detail = selftest.update_signature()
    assert set(detail) == {"cryptography", "serial", "signing_keys", "recovery_keys"}
    monkeypatch.setattr(signing, "verify", lambda message, text, namespace, trusted: list(trusted)[0])
    try:
        selftest.update_signature()
    except AssertionError as error:
        assert "changed text" in str(error)
    else:
        raise AssertionError("a check that accepts everything passed the self-test")
