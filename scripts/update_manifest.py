"""Release helper for signed in-app updates (docs/DEVELOPMENT.md, 「更新の署名」).

    python -m scripts.update_manifest check dist/Sumire-v1.8.0-win64.zip sumire-update.json sumire-update.json.sig
    python -m scripts.update_manifest check ... --keys sumire-keys.json sumire-keys.json.sig
    python -m scripts.update_manifest allowed-signers -o allowed_signers
    python -m scripts.update_manifest fingerprints
    python -m scripts.update_manifest key-list --serial 2 --signing new.pub [--recovery r.pub] [--revoke old.pub] -o sumire-keys.json

``check`` verifies the signature exactly as the app does (the keys built into this source, plus a
key list when one is given) and that the signed description matches the ZIP. No private key is read
or written here: signing is ``ssh-keygen -Y sign`` on the maintainer's own computer.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path

from sumire import update_keys
from sumire import update_signing as signing
from sumire.update_core import UpdateError


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def check(archive: Path, document: Path, signature: Path, keys: tuple[Path, Path] | None = None) -> signing.Manifest:
    trust = signing.embedded_trust()
    if keys is not None:
        trust = signing.adopt_keys(keys[0].read_bytes(), keys[1].read_text(encoding="utf-8"), trust)
    data = document.read_bytes()
    try:
        version = json.loads(data.decode("utf-8"))["version"]
    except (ValueError, KeyError, TypeError) as error:
        raise UpdateError("manifest") from error
    manifest = signing.check_manifest(data, signature.read_text(encoding="utf-8"), trust,
                                      release_version=version, current_version="0.0.0")
    if archive.name != manifest.file or archive.stat().st_size != manifest.size or sha256(archive) != manifest.sha256:
        raise UpdateError("manifest", [archive.name], detail="the ZIP is not the one described")
    with zipfile.ZipFile(archive) as bundle:
        entries = [entry for entry in bundle.infolist() if not entry.is_dir()]
    if len(entries) != manifest.files or sum(entry.file_size for entry in entries) != manifest.unpacked_size:
        raise UpdateError("manifest", [archive.name], detail="the ZIP's contents differ from the description")
    return manifest


def allowed_signers() -> str:
    """For ``ssh-keygen -Y verify -f allowed_signers -I sumire-release -n sumire-update``."""
    trust = signing.embedded_trust()
    lines = [f'sumire-release namespaces="{signing.UPDATE_NAMESPACE}" {signing.key_line(key)}' for key in trust.signing_keys()]
    lines += [f'sumire-recovery namespaces="{signing.KEYS_NAMESPACE}" {signing.key_line(key)}' for key in trust.recovery_keys()]
    return "".join(line + "\n" for line in lines)


def fingerprints() -> str:
    trust = signing.embedded_trust()
    lines = [f"signing  {signing.fingerprint(key)}" for key in trust.signing_keys()]
    lines += [f"recovery {signing.fingerprint(key)}" for key in trust.recovery_keys()]
    return "".join(line + "\n" for line in lines) or "No keys are built in (sumire/update_keys.py).\n"


def key_list(serial: int, signing_keys: list[Path], recovery_keys: list[Path], revoked: list[Path]) -> bytes:
    """A key list for the recovery key to sign (``ssh-keygen -Y sign -n sumire-keys``)."""
    def lines(paths):
        return [signing.key_line(signing.public_key(path.read_text(encoding="utf-8"))) for path in paths]
    value = {"format": 1, "app": signing.APP, "serial": serial, "signing_keys": lines(signing_keys),
             "revoked": lines(revoked)}
    if recovery_keys:  # replaces the recovery keys; left out, the app keeps the ones it has
        value["recovery_keys"] = lines(recovery_keys)
    if not value["signing_keys"] or set(value["signing_keys"]) & set(value["revoked"]):
        raise ValueError("Give at least one signing key, and none that is revoked.")
    if serial <= update_keys.TRUST_SERIAL:
        raise ValueError(f"The serial must be above the built-in one ({update_keys.TRUST_SERIAL}).")
    return (json.dumps(value, ensure_ascii=False, indent=1) + "\n").encode("utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    checking = commands.add_parser("check")
    checking.add_argument("archive", type=Path)
    checking.add_argument("document", type=Path)
    checking.add_argument("signature", type=Path)
    checking.add_argument("--keys", type=Path, nargs=2, metavar=("LIST", "SIGNATURE"))
    signers = commands.add_parser("allowed-signers")
    # A file, not ">": Windows PowerShell 5.1 would write UTF-16, which ssh-keygen cannot read.
    signers.add_argument("-o", "--output", type=Path)
    commands.add_parser("fingerprints")
    listing = commands.add_parser("key-list")
    listing.add_argument("--serial", type=int, required=True)
    listing.add_argument("--signing", type=Path, action="append", required=True)
    listing.add_argument("--recovery", type=Path, action="append", default=[])
    listing.add_argument("--revoke", type=Path, action="append", default=[])
    listing.add_argument("-o", "--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "check":
        try:
            manifest = check(args.archive, args.document, args.signature, tuple(args.keys) if args.keys else None)
        except UpdateError as error:
            print(f"FAILED: {error.code} {error.detail} {' '.join(error.paths)}".rstrip(), file=sys.stderr)
            return 1
        print(f"OK: {manifest.file} {manifest.version} ({manifest.size:,} bytes, {manifest.files} files)")
    elif args.command == "allowed-signers":
        if args.output:
            args.output.write_bytes(allowed_signers().encode("ascii"))
        else:
            sys.stdout.write(allowed_signers())
    elif args.command == "fingerprints":
        sys.stdout.write(fingerprints())
    else:
        args.output.write_bytes(key_list(args.serial, args.signing, args.recovery, args.revoke))
        print(f"Wrote {args.output}. Sign it with the recovery key: ssh-keygen -Y sign -f <recovery key> -n {signing.KEYS_NAMESPACE} {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
