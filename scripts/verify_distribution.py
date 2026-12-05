"""Check a packaged Windows ZIP the way a user would get it.

    python -m scripts.verify_distribution dist\\Sumire-v1.8.0-win64.zip --report test-artifacts\\distribution.json
    python -m scripts.verify_distribution dist\\Sumire-v1.8.0-win64.zip --replace-qt C:\\qt\\6.12.0\\msvc2022_64

Run on Windows with the environment that built the ZIP. It
- compares the ZIP with its external .sha256 file and every file with SHA256SUMS.txt inside,
- checks the required documents and licences, and that nothing private is inside,
- checks that the Qt and PySide6 files are byte-identical to the installed wheels,
- extracts the ZIP to a new folder whose path has Japanese characters and spaces
  and runs ``sumire.exe --self-test`` there,
- with --replace-qt, copies Qt6Core/Gui/Widgets/Network.dll (from ``bin``) and
  qwindows.dll (from ``plugins/platforms``) of another Qt 6.12 build over the
  extracted copy, runs the self-test again and checks that the replaced files
  were the ones loaded,
- checks sumire-update.json (next to the ZIP) describes the ZIP, and rehearses an in-app update
  with the built sumire-update.exe and sumire.exe (offscreen, own settings): update, going back,
  and recovery after an update stopped halfway (``--rehearse-update``),
- checks the exe carries the public update keys of sumire/update_keys.py and that they can check
  a signature; a build without keys fails unless ``--allow-missing-update-keys`` (test builds).
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
import time
import zipfile

from sumire import DISPLAY_VERSION

NAME = f"Sumire-v{DISPLAY_VERSION}-win64"
TOP = "Sumire"
DOCUMENTS = ("sumire.exe", "updater/sumire-update.exe", "unregister-context-menu.cmd", "LICENSE", "THIRD_PARTY_NOTICES.md", "QT_REPLACEMENT.md", "README-Windows.txt",
             "README-Windows.en.txt", "README-Windows.zh-CN.txt", "CHANGELOG.md", "SHA256SUMS.txt",
             "docs/VALIDATION_SUMMARY.md", "licenses/Python/LICENSE.txt", "licenses/Qt/LGPL-3.0-only.txt",
             "licenses/Qt/GPL-3.0-only.txt", "licenses/Qt/THIRD_PARTY.md", "licenses/NotoSansJP/OFL.txt",
             "licenses/PyInstaller/pyinstaller-6.22.3.dist-info/licenses/COPYING.txt",
             "licenses/Pillow/pillow-12.3.0.dist-info/licenses/LICENSE", "_internal/sumire/fonts/OFL.txt",
             "licenses/cryptography/cryptography-51.0.1.dist-info/licenses/LICENSE",
             "licenses/cryptography/cryptography-51.0.1.dist-info/licenses/LICENSE.APACHE",
             "licenses/cryptography/cryptography-51.0.1.dist-info/licenses/LICENSE.BSD",
             "licenses/cffi/cffi-2.1.1.dist-info/licenses/LICENSE",
             "licenses/pycparser/pycparser-3.12.dist-info/licenses/LICENSE")
PRIVATE = re.compile(r"(?i)(^|/)(AGENTS\.md|RELEASE_STATUS\.md|PUBLISH_CHECKLIST\.md|VALIDATION\.md|\.env|"
                     r"[^/]*\.sqlite3?(-.*)?|[^/]*\.log|__pycache__|[^/]*\.sumire|settings\.json)$")
QT_REPLACEMENTS = {"bin/Qt6Core.dll": "PySide6/Qt6Core.dll", "bin/Qt6Gui.dll": "PySide6/Qt6Gui.dll",
                   "bin/Qt6Widgets.dll": "PySide6/Qt6Widgets.dll", "bin/Qt6Network.dll": "PySide6/Qt6Network.dll",
                   "plugins/platforms/qwindows.dll": "PySide6/plugins/platforms/qwindows.dll"}


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def check_archive(archive: Path):
    external = archive.with_name(archive.name + ".sha256").read_text(encoding="utf-8").split()
    require(external == [sha256(archive), archive.name], "the ZIP differs from its .sha256 file")
    with zipfile.ZipFile(archive) as bundle:
        require(bundle.testzip() is None, "a file in the ZIP is damaged")
        names = [info.filename for info in bundle.infolist() if not info.is_dir()]
        require(all(PurePosixPath(name).parts[0] == TOP for name in names), f"everything must be inside {TOP}/")
        require(not any(".." in PurePosixPath(name).parts or name.startswith("/") for name in names), "unsafe path")
        relative = [name.split("/", 1)[1] for name in names]
        missing = [name for name in DOCUMENTS if name not in relative]
        require(not missing, f"missing: {missing}")
        private = [name for name in relative if PRIVATE.search(name)]
        require(not private, f"private or generated files: {private}")
        sums = dict(reversed(line.split("  ", 1)) for line in
                    bundle.read(f"{TOP}/SHA256SUMS.txt").decode("utf-8").splitlines())
        require(set(sums) == set(relative) - {"SHA256SUMS.txt"}, "SHA256SUMS.txt does not list exactly the files")
        for name in sums:
            require(hashlib.sha256(bundle.read(f"{TOP}/{name}")).hexdigest() == sums[name], f"checksum differs: {name}")
        sizes = sum(info.file_size for info in bundle.infolist())
    return {"zip": archive.name, "zip_bytes": archive.stat().st_size, "zip_sha256": external[0], "files": len(names),
            "extracted_bytes": sizes, "checked_files": len(sums)}


def check_qt_matches_wheels(folder: Path):
    """The Qt and PySide6 files in the distribution are the wheels' files, unchanged."""
    compared = {}
    for package in ("PySide6-Essentials", "shiboken6"):
        distribution = importlib.metadata.distribution(package)
        for relative in distribution.files or ():
            if relative.suffix.lower() not in {".dll", ".pyd", ".qm"}:
                continue
            target = folder / "_internal" / Path(*relative.parts)
            if target.is_file():
                source = Path(distribution.locate_file(relative))
                require(sha256(source) == sha256(target), f"{relative} differs from the wheel")
                compared[str(relative).replace("\\", "/")] = sha256(target)
    require(any(name.endswith("Qt6Core.dll") for name in compared), "Qt6Core.dll was not compared")
    return {"identical_to_wheels": len(compared), "examples": {name: compared[name] for name in sorted(compared)
                                                                 if re.search(r"Qt6(Core|Gui|Widgets)\.dll$", name)}}


def self_test(folder: Path, report: Path):
    result = subprocess.run([str(folder / "sumire.exe"), "--self-test", str(report)], timeout=900)
    data = json.loads((report / "self-test.json").read_text(encoding="utf-8"))
    failed = {name: check["detail"] for name, check in data["checks"].items() if not check["ok"]}
    require(result.returncode == 0 and data["passed"], f"self-test failed: {failed}")
    return data


def loaded(data):
    return {Path(item["file"].replace("\\", "/")).name: item["sha256"]
            for item in data["checks"]["loaded_libraries"]["detail"]["modules"]}


def check_update_document(archive: Path, document: Path):
    """The unsigned sumire-update.json the maintainer signs describes exactly this ZIP."""
    value = json.loads(document.read_text(encoding="utf-8"))
    with zipfile.ZipFile(archive) as bundle:
        entries = [entry for entry in bundle.infolist() if not entry.is_dir()]
    expected = {"format": 1, "app": "Sumire", "version": DISPLAY_VERSION, "platform": "win64", "file": archive.name,
                "size": archive.stat().st_size, "sha256": sha256(archive),
                "unpacked_size": sum(entry.file_size for entry in entries), "files": len(entries)}
    require(value == expected, f"sumire-update.json does not describe the ZIP: {value}")
    return {"matches_zip": True}


def check_update_keys(detail, allow_missing: bool):
    """The built exe carries this source's public keys; without keys it could never install an update."""
    from sumire import update_keys
    from sumire import update_signing as signing
    expected = {"serial": update_keys.TRUST_SERIAL,
                "signing_keys": [signing.fingerprint(signing.public_key(line)) for line in update_keys.SIGNING_KEYS],
                "recovery_keys": [signing.fingerprint(signing.public_key(line)) for line in update_keys.RECOVERY_KEYS]}
    require({key: detail[key] for key in expected} == expected, f"the exe's update keys differ from the source: {detail}")
    if not detail["signing_keys"] or not detail["recovery_keys"]:
        require(allow_missing, "no update keys: this build could not install updates (sumire/update_keys.py)")
        print("WARNING: no update keys (development build); it can check for updates but not install them")
    return detail


def run_updater(app: Path, arguments, environment, timeout=300):
    """Start the updater the way the app does: from a copy in update\\tool."""
    from sumire import update_core as core
    tool = app / "update" / "tool"
    core.remove_tree(tool)
    shutil.copytree(app / "updater", tool)
    return subprocess.run([str(tool / "sumire-update.exe"), *arguments], env=environment, timeout=timeout).returncode


def stop_started(app: Path):
    """The app the updater started runs offscreen; end it (and only it)."""
    from sumire import update_core as core
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        pids = core.processes_in(app, set())
        if pids:
            for pid in pids:
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
            return len(pids)
        time.sleep(0.5)
    return 0


def rehearse_update(archive: Path, root: Path):
    """The in-app update with the real exes: the ZIP is both the installed and the incoming version."""
    import os
    from sumire import update_core as core
    app = root / "Sumire"
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(root)
        incoming = root / "incoming-extract"
        bundle.extractall(incoming)
    (app / "update").mkdir()
    shutil.move(str(incoming / TOP), app / "update" / "incoming")
    (app / "メモ（利用者のファイル）.txt").write_text("the user's file", encoding="utf-8")
    environment = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "SUMIRE_UPDATER_QUIET": "1",
                   "SUMIRE_SETTINGS_FILE": str(root / "profile" / "settings.json")}
    environment.pop("PYTHONPATH", None)
    listing = core.read_manifest(app)
    results = {}

    # 1. Update (same files, as if 1.8.0 → 1.8.0): moved, started with --after-update, kept.
    plan = core.new_plan("update", "incoming", DISPLAY_VERSION, DISPLAY_VERSION,
                         core.file_digest(app / "update/incoming/SHA256SUMS.txt"), language="en")
    core.write_json(app / "update/plan.json", plan)
    started = time.monotonic()
    code = run_updater(app, ["--apply", str(app / "update/plan.json"), "--lang", "en"], environment)
    results["update_seconds"] = round(time.monotonic() - started, 1)
    results["update_stopped_app"] = stop_started(app)
    journal = core.journal(app) or {}
    require(code == 0 and journal.get("state") == core.DONE, f"update: exit {code}, journal {journal.get('state')}")
    core.verify_folder(app, listing)
    core.verify_folder(app / "update/previous", listing)
    require((app / "メモ（利用者のファイル）.txt").is_file(), "the user's file was moved")
    require(not (app / "update/incoming").exists(), "incoming was left behind")

    # 2. Going back (from the updater copied out of the current version).
    plan = core.new_plan("rollback", "previous", DISPLAY_VERSION, DISPLAY_VERSION,
                         core.file_digest(app / "update/previous/SHA256SUMS.txt"), language="en")
    core.write_json(app / "update/plan.json", plan)
    code = run_updater(app, ["--apply", str(app / "update/plan.json"), "--lang", "en"], environment)
    results["rollback_stopped_app"] = stop_started(app)
    journal = core.journal(app) or {}
    require(code == 0 and journal.get("state") == core.DONE, f"rollback: exit {code}, journal {journal.get('state')}")
    core.verify_folder(app, listing)

    # 3. An update cut off halfway (files already moved out), finished by sumire-update.exe --recover.
    shutil.copytree(app / "update/previous", app / "update/incoming")
    plan = core.new_plan("update", "incoming", DISPLAY_VERSION, DISPLAY_VERSION,
                         core.file_digest(app / "update/incoming/SHA256SUMS.txt"), language="en")

    class Cut(Exception):
        pass

    class Stopping(core.System):
        moves = 0

        def move(self, source, target):
            self.moves += 1
            if self.moves == 40:
                raise Cut()
            super().move(source, target)
    try:
        core.Operation(app, Stopping()).apply(plan)
    except Cut:
        pass
    require(core.interrupted(app) is not None, "the rehearsal did not stop halfway")
    require(not (app / "sumire.exe").exists(), "sumire.exe should have left first")
    code = run_updater(app, ["--recover", "--lang", "en"], environment)
    results["recover_stopped_app"] = stop_started(app)
    require(code == 0 and core.interrupted(app) is None, f"recover: exit {code}")
    core.verify_folder(app, listing)
    require((app / "メモ（利用者のファイル）.txt").is_file(), "the user's file was moved")
    results["passed"] = True
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--replace-qt", type=Path, help="a Qt 6.12 MSVC 2022 x64 folder with bin/ and plugins/")
    parser.add_argument("--rehearse-update", action="store_true", help="update, go back and recover with the built exes")
    parser.add_argument("--allow-missing-update-keys", action="store_true",
                        help="a test build without the public keys of sumire/update_keys.py")
    args = parser.parse_args()
    archive = args.archive.resolve()
    results = {"archive": check_archive(archive)}
    document = archive.with_name("sumire-update.json")
    if document.is_file():
        results["update_document"] = check_update_document(archive, document)
    if args.rehearse_update:
        with tempfile.TemporaryDirectory(prefix="sumire-rehearse-") as temporary:
            results["update_rehearsal"] = rehearse_update(archive, Path(temporary) / "更新 テスト")
    with tempfile.TemporaryDirectory(prefix="sumire-verify-") as temporary:
        target = Path(temporary) / "展開 テスト フォルダー"
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(target)
        folder = target / TOP
        results["qt_files"] = check_qt_matches_wheels(folder)
        started = time.monotonic()
        data = self_test(folder, Path(temporary) / "self-test")
        results["self_test_seconds"] = round(time.monotonic() - started, 1)
        results["self_test"] = {name: check["ok"] for name, check in data["checks"].items()}
        results["loaded_qt"] = {name: digest for name, digest in loaded(data).items() if name.lower().startswith("qt6")}
        results["environment"] = data["checks"]["environment"]["detail"]
        results["update_keys"] = check_update_keys(data["checks"]["update_signature"]["detail"], args.allow_missing_update_keys)
        results["interfaces"] = {name: {key: value for key, value in detail.items()
                                        if key in ("ok", "font_in_use", "device_pixel_ratio", "kana_left",
                                                   "buttons_narrower_than_text", "qt_translation", "style")}
                                 for name, detail in data["checks"]["interfaces"]["detail"].items()}
        shutil.copytree(Path(temporary) / "self-test", args.report.parent / "self-test-extracted", dirs_exist_ok=True)
        if args.replace_qt:
            replaced = {}
            for source, destination in QT_REPLACEMENTS.items():
                path = args.replace_qt / source
                require(path.is_file(), f"{path} is missing")
                before = sha256(folder / "_internal" / destination)
                shutil.copyfile(path, folder / "_internal" / destination)
                replaced[Path(destination).name] = {"before": before, "after": sha256(path)}
                require(before != replaced[Path(destination).name]["after"], f"{destination}: the replacement is the same file")
            data = self_test(folder, Path(temporary) / "self-test-replaced")
            now = loaded(data)
            for name, digests in replaced.items():
                require(now.get(name) == digests["after"], f"{name}: the replaced file was not the one loaded")
            results["qt_replacement"] = {"replaced": replaced, "self_test_passed": data["passed"],
                                         "loaded_after": {name: now[name] for name in now if name.lower().startswith(("qt6", "qwindows"))}}
            shutil.copytree(Path(temporary) / "self-test-replaced", args.report.parent / "self-test-replaced-qt", dirs_exist_ok=True)
    results["passed"] = True
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"PASS: {archive.name}")


if __name__ == "__main__":
    main()
