"""The public keys that sign Sumīre's updates. The private keys stay on the maintainer's media.

- SIGNING_KEYS sign each release's ``sumire-update.json`` (``ssh-keygen -Y sign -n sumire-update``).
- RECOVERY_KEYS sign only ``sumire-keys.json``, which replaces or revokes keys
  (``-n sumire-keys``). The recovery key is used only when a key is lost or leaked.
- TRUST_SERIAL numbers these lists; a key list with a higher number replaces them.
- REVOKED_KEYS are keys that leaked. They are never trusted, and a key list the app kept that was
  signed with one of them is dropped (so a list made with a leaked recovery key ends at a reinstall).

Both are empty in development builds: the app then checks for updates but does not install them.
docs/DEVELOPMENT.md (「更新の署名」) describes making, keeping and replacing the keys.
"""

TRUST_SERIAL = 1
SIGNING_KEYS: tuple[str, ...] = ()
RECOVERY_KEYS: tuple[str, ...] = ()
REVOKED_KEYS: tuple[str, ...] = ()
