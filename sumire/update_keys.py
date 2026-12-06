"""The public keys that sign Sumīre's updates. The private keys stay on the maintainer's media.

- SIGNING_KEYS sign each release's ``sumire-update.json`` (``ssh-keygen -Y sign -n sumire-update``).
- RECOVERY_KEYS sign only ``sumire-keys.json``, which replaces or revokes keys
  (``-n sumire-keys``). The recovery key is used only when a key is lost or leaked.
- TRUST_SERIAL numbers these lists; a key list with a higher number replaces them.
- REVOKED_KEYS are keys that leaked. They are never trusted, and a key list the app kept that was
  signed with one of them is dropped (so a list made with a leaked recovery key ends at a reinstall).

Their fingerprints are in SECURITY.md. A build whose lists are empty (a fork without keys of its
own) checks for updates but does not install them.
docs/DEVELOPMENT.md (「更新の署名」) describes making, keeping and replacing the keys.
"""

TRUST_SERIAL = 1
SIGNING_KEYS: tuple[str, ...] = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDrc2T1/WNt3xr+xkR8zWhh3C0gfzAZUfbjg4j7oSFl/ Sumire signing key 1",
)
RECOVERY_KEYS: tuple[str, ...] = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGMXnrfegnrac1qDcH/mCu56wU2bpuWHeGThMTKT10u/ Sumire recovery key 1",
)
REVOKED_KEYS: tuple[str, ...] = ()
