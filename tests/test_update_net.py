"""The update's network access: only GitHub over HTTPS, only what is asked for, nothing sent along.

No test touches the network: ``update_net.opener`` is replaced by a fake that answers from a table.
"""
import errno
import io
import json
import threading
import urllib.error
import urllib.request

import pytest

from sumire import update_net as net
from sumire.update_core import UpdateError

ZIP_URL = net.DOWNLOADS + "v1.8.1/Sumire-v1.8.1-win64.zip"


class Response(io.BytesIO):
    """A response that can break after ``fail_after`` bytes (the connection drops)."""

    def __init__(self, data, fail_after=None):
        super().__init__(data)
        self.fail_after = fail_after

    def read(self, size=-1):
        if self.fail_after is not None and self.tell() >= self.fail_after:
            raise ConnectionResetError("dropped")
        return super().read(size)


class Opener:
    def __init__(self, answers):
        self.answers = answers
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        answer = self.answers[request.full_url]
        if isinstance(answer, BaseException):
            raise answer
        return answer() if callable(answer) else Response(answer)


@pytest.fixture
def network(monkeypatch):
    opener = Opener({})
    monkeypatch.setattr(net, "opener", lambda: opener)
    return opener


def release_json(version="1.8.1", **changes):
    tag = f"v{version}"
    assets = [{"name": name, "size": size, "browser_download_url": f"{net.DOWNLOADS}{tag}/{name}",
               "digest": "sha256:" + "b" * 64}
              for name, size in ((f"Sumire-v{version}-win64.zip", 1000), ("sumire-update.json", 300),
                                 ("sumire-update.json.sig", 400))]
    value = {"tag_name": tag, "html_url": f"{net.RELEASES}/tag/{tag}", "draft": False, "prerelease": False,
             "body": "変更点", "published_at": "2026-12-20T00:00:00Z", "assets": assets}
    value.update(changes)
    return value


# --- where it may connect --------------------------------------------------------------------------

@pytest.mark.parametrize("url, expected", [
    (net.LATEST, True),
    (ZIP_URL, True),
    ("https://objects.githubusercontent.com/github-production-release-asset/1", True),
    ("https://release-assets.githubusercontent.com/x", True),
    ("http://api.github.com/repos/x", False),                     # not HTTPS
    ("https://example.com/Sumire.zip", False),
    ("https://githubusercontent.com.example.com/x", False),
    ("https://xgithubusercontent.com/x", False),
    ("https://user:pass" + "@github.com/x", False),             # credentials in the address (split: not an e-mail)
    ("file:///C:/Windows/win.ini", False),
])
def test_only_https_to_github(url, expected):
    assert net.allowed(url) is expected


def test_a_redirect_elsewhere_is_refused():
    request = urllib.request.Request(ZIP_URL, headers=net.HEADERS)
    with pytest.raises(UpdateError) as error:
        net.Redirects().redirect_request(request, None, 302, "Found", {}, "https://example.com/evil.zip")
    assert error.value.code == "network"


def test_a_redirect_to_the_file_host_carries_no_credentials():
    request = urllib.request.Request(ZIP_URL, headers={**net.HEADERS, "Authorization": "token x", "Cookie": "a=b"})
    followed = net.Redirects().redirect_request(request, None, 302, "Found", {},
                                                "https://objects.githubusercontent.com/asset?x=1")
    assert followed.full_url.startswith("https://objects.githubusercontent.com/")
    names = {name.lower() for name in followed.header_items() for name in [name[0]]}
    assert "authorization" not in names and "cookie" not in names


def test_a_disallowed_address_is_not_even_requested(network):
    with pytest.raises(UpdateError) as error:
        net.request("https://example.com/x")
    assert error.value.code == "network"
    assert network.requests == []


def test_what_is_sent_is_the_request_alone(network):
    network.answers[net.LATEST] = json.dumps(release_json()).encode()
    net.latest_release()
    [request] = network.requests
    assert request.full_url == net.LATEST
    assert request.get_method() == "GET" and request.data is None
    sent = {name.lower(): value for name, value in request.header_items()}
    assert set(sent) == {"user-agent", "accept", "x-github-api-version"}
    assert sent["user-agent"] == "Sumire-updater"  # not even the version


# --- reading the release ------------------------------------------------------------------------------

def test_the_latest_release_is_read(network):
    network.answers[net.LATEST] = json.dumps(release_json()).encode()
    release = net.latest_release()
    assert release.version == "1.8.1" and release.notes == "変更点"
    assert release.assets["Sumire-v1.8.1-win64.zip"].size == 1000
    assert release.assets["Sumire-v1.8.1-win64.zip"].digest == "b" * 64


@pytest.mark.parametrize("error, code", [
    (urllib.error.HTTPError(net.LATEST, 403, "rate limited", {}, None), "rate_limited"),
    (urllib.error.HTTPError(net.LATEST, 429, "too many", {}, None), "rate_limited"),
    (urllib.error.HTTPError(net.LATEST, 404, "no release", {}, None), "no_release"),
    (urllib.error.HTTPError(net.LATEST, 502, "bad gateway", {}, None), "network"),
    (urllib.error.URLError("no route"), "offline"),
    (TimeoutError("timed out"), "offline"),
    (ConnectionResetError("reset"), "offline"),
])
def test_failures_have_their_own_reasons(network, error, code):
    network.answers[net.LATEST] = error
    with pytest.raises(UpdateError) as raised:
        net.latest_release()
    assert raised.value.code == code


@pytest.mark.parametrize("change, code", [
    ({"tag_name": "1.8.1"}, "bad_response"),
    ({"tag_name": "v1.8"}, "bad_response"),
    ({"tag_name": "v1.8.1-beta"}, "bad_response"),
    ({"tag_name": "v１.8.1"}, "bad_response"),
    ({"tag_name": "v1.8.1\n"}, "bad_response"),
    ({"tag_name": 181}, "bad_response"),
    ({"html_url": "https://example.com/release"}, "bad_response"),
    ({"draft": True}, "no_release"),
    ({"prerelease": True}, "no_release"),
])
def test_releases_that_are_not_offered(network, change, code):
    network.answers[net.LATEST] = json.dumps(release_json(**change)).encode()
    with pytest.raises(UpdateError) as raised:
        net.latest_release()
    assert raised.value.code == code


def test_unusable_answers(network):
    for answer in (b"not json", b"[]", "{\"tag_name\": \"v1.8.1\"".encode(), b"\xff\xfe"):
        network.answers[net.LATEST] = answer
        with pytest.raises(UpdateError) as raised:
            net.latest_release()
        assert raised.value.code == "bad_response"


def test_an_oversized_answer_is_not_read_to_the_end(network):
    network.answers[net.LATEST] = b" " * (net.MAX_API + 10)
    with pytest.raises(UpdateError) as raised:
        net.latest_release()
    assert raised.value.code == "bad_response"


def test_assets_that_point_elsewhere_are_ignored(network):
    value = release_json()
    value["assets"][0]["browser_download_url"] = "https://example.com/Sumire-v1.8.1-win64.zip"
    value["assets"][1]["browser_download_url"] = net.DOWNLOADS + "v1.8.1/other-name.json"
    value["assets"][2]["size"] = -1
    value["assets"].append("not an asset")
    value["assets"].append({"name": "x.txt", "size": 3, "browser_download_url": net.DOWNLOADS + "v1.8.1/x.txt",
                            "digest": "md5:abc"})
    network.answers[net.LATEST] = json.dumps(value).encode()
    release = net.latest_release()
    assert set(release.assets) == {"x.txt"}
    assert release.assets["x.txt"].digest is None


def test_cancelling_stops_reading(network):
    network.answers[net.LATEST] = json.dumps(release_json()).encode()
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(UpdateError) as raised:
        net.latest_release(cancel)
    assert raised.value.code == "cancelled"


# --- small files and the download ----------------------------------------------------------------------

def asset(size, name="Sumire-v1.8.1-win64.zip"):
    return net.Asset(name, size, net.DOWNLOADS + "v1.8.1/" + name, None)


def test_small_files_must_have_the_listed_size(network):
    item = asset(5, "sumire-update.json")
    network.answers[item.url] = b"12345"
    assert net.fetch_small(item) == b"12345"
    network.answers[item.url] = b"1234"
    with pytest.raises(UpdateError):
        net.fetch_small(item)
    with pytest.raises(UpdateError):
        net.fetch_small(asset(net.MAX_SMALL + 1, "sumire-update.json"))


def test_a_download_reports_progress_and_keeps_the_file(network, tmp_path):
    data = bytes(range(256)) * 4000
    item = asset(len(data))
    network.answers[item.url] = data
    seen = []
    target = tmp_path / "downloads" / item.name
    net.download(item, target, len(data), progress=lambda done, total: seen.append((done, total)))
    assert target.read_bytes() == data
    assert seen[-1] == (len(data), len(data)) and len(seen) > 1
    assert [path.name for path in target.parent.iterdir()] == [item.name]


@pytest.mark.parametrize("problem", ["longer", "shorter", "dropped", "cancelled"])
def test_a_download_that_does_not_finish_leaves_nothing(network, tmp_path, problem):
    data = b"x" * (net.CHUNK * 3)
    item = asset(len(data))
    cancel = threading.Event()
    expected = {"longer": "bad_response", "shorter": "offline", "dropped": "offline", "cancelled": "cancelled"}[problem]
    if problem == "longer":
        network.answers[item.url] = data + b"more"
    elif problem == "shorter":
        network.answers[item.url] = data[:-10]
    elif problem == "dropped":
        network.answers[item.url] = lambda: Response(data, fail_after=net.CHUNK)
    else:
        network.answers[item.url] = data
    progress = (lambda done, total: cancel.set()) if problem == "cancelled" else None
    target = tmp_path / "downloads" / item.name
    with pytest.raises(UpdateError) as raised:
        net.download(item, target, len(data), cancel, progress)
    assert raised.value.code == expected
    assert list(target.parent.iterdir()) == []
    # And it can simply be tried again.
    network.answers[item.url] = data
    net.download(item, target, len(data))
    assert target.read_bytes() == data


def test_a_full_disk_while_downloading(network, tmp_path, monkeypatch):
    data = b"x" * 1000
    item = asset(len(data))
    network.answers[item.url] = data
    real_open = open

    class Full(io.RawIOBase):
        def __init__(self, path):
            self.stream = real_open(path, "wb")

        def writable(self):
            return True

        def write(self, chunk):
            raise OSError(errno.ENOSPC, "No space left on device")

        def fileno(self):
            return self.stream.fileno()

        def close(self):
            self.stream.close()
            super().close()

    monkeypatch.setattr(net, "open", lambda path, mode="r", *a, **k: Full(path) if mode == "wb" else real_open(path, mode, *a, **k),
                        raising=False)
    target = tmp_path / "downloads" / item.name
    with pytest.raises(UpdateError) as raised:
        net.download(item, target, len(data))
    assert raised.value.code == "space"
    assert list(target.parent.iterdir()) == []
