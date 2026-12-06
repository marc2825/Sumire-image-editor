# Reporting security and privacy problems

Sumīre exists to remove information from images. Bugs that leave such information behind are handled first.

## What to report

- Metadata or generation prompts remain in a saved image (including when “Metadata: none” is shown)
- The original pixels of an area hidden with mosaic, blur or fill can be recovered
- Records, temporary files or the settings file contain information they should not
- Originals or existing files are overwritten or deleted without asking
- The right-click launch or similar can be abused to open or act on files unexpectedly
- In-app updates use unsigned or tampered files, or connect to unexpected places

Known limits, such as mosaic and blur not hiding completely, are described in [Saving and privacy](SAVING_AND_PRIVACY.md).

## How to report

Do not post it in a public issue. Report privately with “Report a vulnerability” on the GitHub repository's “Security” tab. If you got Sumīre from a distribution site, use the contact on that page.

Helpful details:

- Sumīre version (Settings → About) and operating system
- Steps to reproduce, and what you expected and what happened
- The kind of information left behind (EXIF, PNG text, Stealth PNGInfo and so on)

Do not attach private images or records (`.sumire-index.sqlite3` and the like). Reproduce the problem with synthetic images or images that may be made public.

## Update signatures

In-app updates ([In-app updates](UPDATES.md)) use a release only after checking the digital signature of the `sumire-update.json` attached to it.

- Format: an OpenSSH signature (`ssh-keygen -Y sign`, Ed25519, namespace `sumire-update`).
- There are two keys.
  - Signing key: signs `sumire-update.json` for each release.
  - Recovery key: not used normally. When the signing key is replaced or revoked, it signs the key list (`sumire-keys.json`, namespace `sumire-keys`).
- The app keeps the key list it received in the settings folder, and does not accept an older list or signatures made with a revoked key.
- Public key fingerprints (in the same format as `ssh-keygen -l`):

| Key | Fingerprint |
| --- | --- |
| Signing key | `SHA256:RB7u44LG+kOY1EnNANLqpNNKT0+fq52Jl5iWdA8NlWM` |
| Recovery key | `SHA256:ai+/ak/VMdq7XU4ZHxhrJixqlEz9tqtBXMW9qglzz+4` |

To check by hand, create the key list with `python -m scripts.update_manifest allowed-signers -o allowed_signers` in the source, then run:

```
ssh-keygen -Y verify -f allowed_signers -I sumire-release -n sumire-update -s sumire-update.json.sig < sumire-update.json
```

Then check that the `sha256` in `sumire-update.json` is the same as the SHA-256 of the downloaded ZIP.

If a key leaks or is lost, this will be announced in the release notes and the README, and the key will be replaced in a release that carries the key list. If you notice misuse of the signing key or the GitHub account, report it in the way described above as well.

## Versions

Fixes are made for the latest release. If you use an older version, check whether the problem also happens in the latest one.
