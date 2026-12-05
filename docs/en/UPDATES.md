# In-app updates

From 1.8.0, “Updates” in the settings checks for a new version and replaces the current one with it. Only the Windows version (the distribution ZIP) has this feature.

## How to use it

1. The gear → “Updates” → “Check for updates”
2. If there is a new version, its version, release date, size and changes are shown.
3. Press “Download and update”. As soon as the checks pass, Sumīre closes, replaces its files and starts the new version.

- If there are unsaved edits, or originals kept from before overwriting, the usual confirmation appears before closing. Cancelling it also stops the update.
- Tabs that were open open again in the new version.
- Progress is shown while downloading. “Cancel” or closing the settings stops it, and the partial file is deleted.

## Network access

- Sumīre goes online only when you press “Check for updates” or “Download and update”. There is no automatic check at start, no background traffic and no usage reporting.
- Where it connects: `api.github.com` (one request for the latest version) and the servers of GitHub's release files (`github.com` and `*.githubusercontent.com`). HTTPS only; redirects to anywhere else are refused.
- What it sends: the request itself (the User-Agent is `Sumire-updater`; not even the version is sent). No images, work records, settings or personal information are sent. As with any website, GitHub keeps your IP address and the time.
- Offline, every feature other than updating works as usual.

## What is checked

The download is used only when all of the following match. If any does not, nothing is changed, the update stops and the downloaded files are deleted. There is no way to skip the checks.

1. Digital signature: the release's `sumire-update.json` is signed with the public key (Ed25519) built into the app. The signature format is OpenSSH (`ssh-keygen -Y sign`).
2. Signed content: the app name, version, target (win64), ZIP name, size and SHA-256, and the size and number of files after extraction, match the release. The version is newer than the current one.
3. ZIP: its SHA-256 equals the signed value. There are no files outside `Sumire/`, no names containing `..` and no links.
4. Contents: every file matches the bundled `SHA256SUMS.txt`, and there are no other files.
5. The new version passes its self-test (`--self-test`).

The signing keys, and what happens when a key is replaced or leaks, are described in [SECURITY.md](SECURITY.md).

## How the files are replaced

The app folder (where `sumire.exe` is) stays the same. Shortcuts, taskbar pins and “Open with Sumīre” in the right-click menu keep working.

```
Sumire\
  sumire.exe, _internal\, updater\ …   the current version
  update\
    incoming\    the new version, already checked
    previous\    the previous version (can be started as it is)
    tool\        a copy of sumire-update.exe used for the switch
    journal.json a record of how far the switch got
```

- The files are replaced after Sumīre quits, by `sumire-update.exe` (a small program that does not use Qt or the like). It runs from a separate copy (`update\tool`), not from the current version's files, so the switch does not affect it.
- Only the files listed in each version's `SHA256SUMS.txt` are moved. Files you put in the folder yourself are never moved, changed or deleted. If a file has the same name as a file of the new version, nothing is moved and the update stops.
- It waits until the new version starts and shows its window. If it cannot start, the version you had is put back and started automatically.
- Only one previous version is kept, in `update\previous` (about 140 MB for 1.8.0).

## When something goes wrong

| Situation | What happens, and what to do |
| --- | --- |
| No connection, or GitHub is busy | Nothing changes. Press the button again later. |
| Not enough free space | It stops before downloading. Free up the size after extraction, the ZIP and some headroom (about 270 MB in all for 1.8.0). |
| The folder cannot be written to (inside Program Files, for example) | Updating from the app is not possible. Move Sumīre to a place you can write to (for example, inside Documents), or extract the ZIP by hand. |
| Another Sumīre is running | It stops without replacing anything. Close them all and try again. |
| A file is in use (antivirus software, for example) | It waits a little and tries several times; if that fails, it puts everything back. |
| Power cut or forced shutdown during the switch | The next time `sumire.exe` starts, it uses the record to put back the version you had or to finish the switch. |
| `sumire.exe` does not start | Double-click `updater\sumire-update.exe`. It asks whether to undo the interrupted update or go back to the version in `update\previous`. |
| It still does not start | Download the ZIP from the releases page and extract it somewhere else. Your settings and records are still there. |

## Going back to the previous version

“Updates” in the settings → “Previous version” → “Go back to <version>…” switches to the version in `update\previous`. Nothing goes online.

- The version you go back to uses the same settings and records.
- The version you leave is kept in `update\previous` in turn, so the same step switches back again.
- You cannot go back to an older version that cannot read the current format of the settings or records (the reason is shown).
- “Download and update” never installs a version older than the current one. This is the only way to go back to an older version.

## Settings and records

- Settings and records are outside the app folder (`%LOCALAPPDATA%\Sumīre` and the image folders), so they are not replaced.
- Just before switching versions, a copy of the settings file is kept in `%LOCALAPPDATA%\Sumīre\update-backups` (the last 3).
- Settings added by a newer version are not lost when an older version saves the settings.

## If you replaced Qt

After an update, the Qt in `_internal` is the one bundled with the new version. The files you replaced stay in `update\previous`; if needed, replace them again after the update ([QT_REPLACEMENT.md](../../QT_REPLACEMENT.md)). “Check for updates” shows how many files were replaced.

## From 1.7.0 or earlier

1.7.0 and earlier have no update feature, so install 1.8.0 by hand. Extract the ZIP into a place you can write to, and if you added the right-click entry, register it again from the new folder. From 1.8.0, the folder inside the ZIP is named `Sumire`, without the version.
