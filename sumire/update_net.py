"""The only network access in Sumīre, made when the user presses a button.

- 「更新を確認」: one GET of the latest release from the GitHub API.
- 「ダウンロードして更新」: the files of that release (they redirect to GitHub's file hosts).

Nothing is sent besides the request itself: no images, records, settings, identifiers, cookies or
tokens. The User-Agent names the app only. Only HTTPS to GitHub's hosts is followed.
"""
from __future__ import annotations

import errno
import json
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .update_core import UpdateError

REPOSITORY = "marc2825/Sumire-image-editor"
LATEST = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
RELEASES = f"https://github.com/{REPOSITORY}/releases"
DOWNLOADS = f"https://github.com/{REPOSITORY}/releases/download/"
HOSTS = ("api.github.com", "github.com")
FILE_HOSTS = (".githubusercontent.com",)      # where release files are served from
HEADERS = {"User-Agent": "Sumire-updater", "Accept": "application/vnd.github+json",
           "X-GitHub-Api-Version": "2022-11-28"}
TIMEOUT = 30
MAX_API = 2 * 1024 * 1024
MAX_SMALL = 64 * 1024
CHUNK = 256 * 1024
TAG = re.compile(r"v([0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6})")


def allowed(url: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and not parsed.username and not parsed.password and \
        (host in HOSTS or any(host.endswith(suffix) for suffix in FILE_HOSTS))


class Redirects(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed(newurl):
            raise UpdateError("network", detail="redirect")
        request = super().redirect_request(req, fp, code, msg, headers, newurl)
        if request is not None:
            for name in ("Authorization", "Cookie"):
                request.remove_header(name)
        return request


def opener():
    """HTTPS with the system's certificates and proxy settings; no cookies."""
    context = ssl.create_default_context()
    return urllib.request.build_opener(urllib.request.ProxyHandler(), urllib.request.HTTPSHandler(context=context),
                                       Redirects())


def request(url: str):
    if not allowed(url):
        raise UpdateError("network", detail="host")
    try:
        return opener().open(urllib.request.Request(url, headers=HEADERS), timeout=TIMEOUT)
    except UpdateError:
        raise
    except urllib.error.HTTPError as error:
        if error.code in (403, 429):
            raise UpdateError("rate_limited") from error
        if error.code == 404:
            raise UpdateError("no_release") from error
        raise UpdateError("network", detail=str(error.code)) from error
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise UpdateError("offline", detail=type(error).__name__) from error


def read_limited(response, limit: int, cancel=None) -> bytes:
    data = bytearray()
    try:
        while chunk := response.read(min(CHUNK, limit + 1 - len(data))):
            if cancel is not None and cancel.is_set():
                raise UpdateError("cancelled")
            data.extend(chunk)
            if len(data) > limit:
                raise UpdateError("bad_response")
    except (OSError, ValueError) as error:
        raise UpdateError("offline", detail=type(error).__name__) from error
    return bytes(data)


@dataclass(frozen=True)
class Asset:
    name: str
    size: int
    url: str
    digest: str | None   # GitHub's own SHA-256, when it gives one


@dataclass(frozen=True)
class Release:
    version: str
    page: str
    notes: str
    published: str
    assets: dict[str, Asset]


def parse_release(value) -> Release:
    """The fields Sumīre uses from the API's answer, each checked."""
    if not isinstance(value, dict):
        raise UpdateError("bad_response")
    tag = value.get("tag_name")
    match = TAG.fullmatch(tag) if isinstance(tag, str) else None  # not "v1.8.1\n", not full-width digits
    page = value.get("html_url")
    if not match or not isinstance(page, str) or not page.startswith(RELEASES + "/"):
        raise UpdateError("bad_response")
    if value.get("draft") or value.get("prerelease"):
        raise UpdateError("no_release")
    assets = {}
    for item in value.get("assets") or []:
        if not isinstance(item, dict):
            continue
        name, size, url = item.get("name"), item.get("size"), item.get("browser_download_url")
        if not isinstance(name, str) or type(size) is not int or size < 0 or not isinstance(url, str):
            continue
        if not url.startswith(DOWNLOADS) or url.rsplit("/", 1)[-1] != urllib.parse.quote(name):
            continue
        digest = item.get("digest")
        digest = digest[7:] if isinstance(digest, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", digest) else None
        assets[name] = Asset(name, size, url, digest)
    notes, published = value.get("body"), value.get("published_at")
    return Release(match.group(1), page, notes[:20000] if isinstance(notes, str) else "",
                   published[:32] if isinstance(published, str) else "", assets)


def latest_release(cancel=None) -> Release:
    with request(LATEST) as response:
        data = read_limited(response, MAX_API, cancel)
    try:
        return parse_release(json.loads(data.decode("utf-8")))
    except (UnicodeDecodeError, ValueError) as error:
        raise UpdateError("bad_response") from error


def fetch_small(asset: Asset, cancel=None) -> bytes:
    if asset.size > MAX_SMALL:
        raise UpdateError("bad_response")
    with request(asset.url) as response:
        data = read_limited(response, MAX_SMALL, cancel)
    if len(data) != asset.size:
        raise UpdateError("bad_response")
    return data


def download(asset: Asset, target: Path, size: int, cancel=None, progress=None) -> None:
    """Stream to ``target`` (via ``.part``); exactly ``size`` bytes or nothing is kept."""
    partial = target.with_name(target.name + ".part")
    target.parent.mkdir(parents=True, exist_ok=True)
    received = 0
    try:
        with request(asset.url) as response, open(partial, "wb") as stream:
            while True:
                if cancel is not None and cancel.is_set():
                    raise UpdateError("cancelled")
                try:
                    chunk = response.read(CHUNK)
                except (OSError, ValueError) as error:
                    raise UpdateError("offline", detail=type(error).__name__) from error
                if not chunk:
                    break
                received += len(chunk)
                if received > size:
                    raise UpdateError("bad_response")
                try:
                    stream.write(chunk)
                except OSError as error:
                    raise UpdateError("space" if error.errno == errno.ENOSPC else "permission", [target]) from error
                if progress is not None:
                    progress(received, size)
            try:
                stream.flush()
                os.fsync(stream.fileno())
            except OSError as error:
                raise UpdateError("space" if error.errno == errno.ENOSPC else "permission", [target]) from error
        if received != size:
            raise UpdateError("offline", detail="short")
        os.replace(partial, target)
    except BaseException:
        try:
            partial.unlink(missing_ok=True)
        except OSError:
            pass
        raise
