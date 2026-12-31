"""The bed's package client (``scripts/bed/registry.py``) against a registry on 127.0.0.1."""

import json
import time

import pytest

from scripts.bed import registry
from scripts.bed.registry import Layer, Package, RegistryError
from tests.unit.scripts._registry_harness import (
    BEARER,
    NAME,
    FakeRegistry,
    closed_address,
    digest_of,
)

# It runs this project's own scripts, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

TOKEN = "s3cret-pat-value"


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(registry, "ABSENT_LIMIT_S", 0.05)
    monkeypatch.setattr(registry, "ABSENT_POLL_S", 0.01)
    server = FakeRegistry()
    server.start()
    yield server
    server.stop()


def _package(fake, token=TOKEN):
    return Package(NAME, "actor", token, fake.address)


def _soon() -> float:
    return time.monotonic() + 20


def _image_manifest(layers):
    return json.dumps(
        {"schemaVersion": 2, "config": {"digest": "sha256:" + "0" * 64}, "layers": layers}
    ).encode()


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_a_tag_that_is_not_there_is_none_and_nothing_else_is(fake, status):
    package = _package(fake)
    assert package.digest_of("host-1", _soon()) is None
    fake.answers[("GET", f"/v2/{NAME}/manifests/")] = (status, b"no")
    with pytest.raises(RegistryError, match=str(status)):
        package.digest_of("host-1", _soon())


_THERE = _image_manifest([])
_BLOB = Layer(digest_of(b"blob"), 4)


def _status_read(status: int) -> int:
    """*status*, or the error the client raises itself where any status is an answer."""
    if status != 200:
        raise RegistryError(f"answered {status}")
    return status


_READS = {
    "the token": ("/token", lambda p: p.manifest(digest_of(_THERE), _soon())),
    "a manifest": ("/v2/", lambda p: p.manifest(digest_of(_THERE), _soon())),
    "a status": ("/v2/", lambda p: _status_read(p.manifest_status(digest_of(_THERE), _soon()))),
    "a blob": (f"/v2/{NAME}/blobs/", lambda p: p.read_blob(_BLOB, bytearray, _soon())),
    "the tags": (f"/v2/{NAME}/tags/", lambda p: p.tags(_soon())),
    "the metadata": ("/users/", lambda p: _status_read(p.get(f"{p.address}/users/x", _soon())[0])),
}


@pytest.fixture
def full(fake):
    """The package with one of everything a read of :data:`_READS` asks for."""
    fake.manifests[digest_of(_THERE)] = _THERE
    fake.blobs[_BLOB.digest] = b"blob"
    fake.pages = [["host-1"]]
    fake.metadata = b"{}"
    return fake


@pytest.mark.parametrize("what", _READS)
def test_a_wrong_404_to_a_read_is_asked_again(full, monkeypatch, what):
    monkeypatch.setattr(registry, "ABSENT_LIMIT_S", 5)
    prefix, read = _READS[what]
    full.wrong_404s["GET", prefix] = 2
    read(_package(full))
    assert full.wrong_404s["GET", prefix] == 0


@pytest.mark.parametrize("what", _READS)
def test_a_404_that_stays_is_the_answer(full, what):
    prefix, read = _READS[what]
    full.wrong_404s["GET", prefix] = 1000
    with pytest.raises(RegistryError, match="404"):
        read(_package(full))


def test_a_tag_that_is_not_there_is_asked_for_once(fake, monkeypatch):
    monkeypatch.setattr(registry, "ABSENT_LIMIT_S", 5)
    assert _package(fake).digest_of("host-1", _soon()) is None
    assert len([s for s in fake.seen if "/manifests/" in s.path]) == 1


class _Answer:
    """An open answer that says whether it was closed."""

    closed = False

    def close(self) -> None:
        self.closed = True


class _Clocked:
    """A clock that only moves when it is slept on, and a client whose every answer is a 404."""

    def __init__(self, monkeypatch, limit: float) -> None:
        self.now, self.asked, self.answers = 1000.0, [], []
        monkeypatch.setattr(registry, "ABSENT_LIMIT_S", limit)
        monkeypatch.setattr(registry, "ABSENT_POLL_S", 2.0)
        monkeypatch.setattr(time, "monotonic", lambda: self.now)
        monkeypatch.setattr(time, "sleep", self._sleep)
        monkeypatch.setattr(Package, "_ask", self._ask)

    def _sleep(self, seconds: float) -> None:
        self.now += seconds

    def _ask(self, *_args):
        self.asked.append(self.now - 1000.0)
        self.answers.append(_Answer())
        return 404, self.answers[-1]


@pytest.mark.parametrize(("limit", "left"), [(15.0, 60.0), (60.0, 15.0)], ids=["limit", "deadline"])
def test_no_request_starts_once_the_time_to_ask_again_is_over(monkeypatch, limit, left):
    clocked = _Clocked(monkeypatch, limit)
    with pytest.raises(RegistryError, match="404"):
        Package(NAME, "actor", TOKEN).manifest("sha256:" + "0" * 64, 1000.0 + left)
    assert clocked.asked[0] == 0
    assert clocked.asked[-1] == 14
    assert all(answer.closed for answer in clocked.answers)


def test_an_interrupted_wait_leaves_no_answer_open(monkeypatch):
    clocked = _Clocked(monkeypatch, 15.0)

    def interrupted(_seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(time, "sleep", interrupted)
    with pytest.raises(KeyboardInterrupt):
        Package(NAME, "actor", TOKEN).manifest("sha256:" + "0" * 64, 1060.0)
    assert [answer.closed for answer in clocked.answers] == [True]


def test_a_redirected_blob_is_asked_for_as_often_as_any_read(full, monkeypatch):
    """The store behind the redirect says 404: each try is a request of its own, not one loop."""
    monkeypatch.setattr(registry, "ABSENT_LIMIT_S", 5)
    full.wrong_404s["GET", "/store/"] = 12
    got = bytearray()
    _package(full).read_blob(_BLOB, got.extend, _soon())
    assert bytes(got) == b"blob"


def test_a_token_that_makes_no_header_is_not_in_the_error(fake):
    fake.answers[("GET", "/token")] = (200, json.dumps({"token": "s3cret-bearer\n"}).encode())
    with pytest.raises(RegistryError) as caught:
        _package(fake).digest_of("host-1", _soon())
    assert "s3cret-bearer" not in str(caught.value)
    assert "ValueError" in str(caught.value)


def test_the_tag_list_keeps_to_the_deadline(fake):
    fake.pages = [["host-1"]]
    with pytest.raises(RegistryError, match="ran out"):
        _package(fake).tags(time.monotonic() - 1)
    assert fake.seen == []


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_any_other_answer_to_a_read_is_taken_at_once(fake, status):
    fake.answers[("GET", "/v2/")] = (status, b"no")
    with pytest.raises(RegistryError, match=str(status)):
        _package(fake).manifest("sha256:" + "0" * 64, _soon())
    assert len([s for s in fake.seen if "/manifests/" in s.path]) == 1


def test_a_refused_connection_is_a_registry_error_with_its_cause():
    package = Package(NAME, "a", TOKEN, closed_address())
    with pytest.raises(RegistryError, match=r"(?i)refused"):
        package.digest_of("host-1", _soon())


@pytest.mark.parametrize("body", [b"<html>nope</html>", b"[]"])
def test_an_answer_of_another_shape_is_a_registry_error(fake, body):
    fake.manifests["host-1"] = body
    with pytest.raises(RegistryError):
        _package(fake).digest_of("host-1", _soon())


def test_a_manifest_of_two_layers_is_not_a_workspaces_part(fake):
    text = _image_manifest(
        [{"digest": "sha256:" + "1" * 64, "size": 1}, {"digest": "sha256:" + "2" * 64, "size": 1}]
    )
    fake.manifests[digest_of(text)] = text
    with pytest.raises(RegistryError, match="layer"):
        _package(fake).only_layer(digest_of(text), _soon())


def test_the_one_layer_of_a_manifest_is_returned(fake):
    text = _image_manifest([{"digest": "sha256:" + "1" * 64, "size": 7}])
    fake.manifests[digest_of(text)] = text
    assert _package(fake).only_layer(digest_of(text), _soon()) == Layer("sha256:" + "1" * 64, 7)


def test_digest_of_is_the_hash_of_the_bytes_served(fake):
    text = _image_manifest([])
    fake.manifests["host-1"] = text
    assert _package(fake).digest_of("host-1", _soon()) == digest_of(text)


def test_a_manifest_that_does_not_hash_to_its_digest_is_refused(fake):
    wanted = digest_of(b"what was asked for")
    fake.manifests[wanted] = _image_manifest([])
    with pytest.raises(RegistryError, match="hash"):
        _package(fake).manifest(wanted, _soon())
    with pytest.raises(RegistryError, match="sha256"):
        _package(fake).manifest("sha512:abc", _soon())


def test_the_login_does_not_follow_a_redirect(fake):
    body = b"layer bytes"
    fake.blobs[digest_of(body)] = body
    got = []
    _package(fake).read_blob(Layer(digest_of(body), len(body)), got.append, _soon())
    assert b"".join(got) == body
    first = next(s for s in fake.seen if s.path.startswith(f"/v2/{NAME}/blobs/"))
    second = next(s for s in fake.seen if s.path.startswith("/store/"))
    assert first.headers["authorization"] == f"Bearer {BEARER}"
    assert "authorization" not in second.headers
    login = next(s for s in fake.seen if s.path == "/token")
    assert login.headers["authorization"].startswith("Basic ")


def test_without_a_token_the_token_service_is_asked_without_a_login(fake):
    _package(fake, token="").digest_of("host-1", _soon())
    login = next(s for s in fake.seen if s.path == "/token")
    assert "authorization" not in login.headers
    assert login.query["scope"] == [f"repository:{NAME}:pull"]


@pytest.mark.parametrize(
    "served",
    [b"layer bytez", b"layer", b"layer bytes and more"],
    ids=["changed byte", "short", "long"],
)
def test_a_blob_is_checked_while_it_is_read(fake, served):
    body = b"layer bytes"
    fake.blobs[digest_of(body)] = served
    with pytest.raises(RegistryError):
        _package(fake).read_blob(Layer(digest_of(body), len(body)), lambda chunk: None, _soon())


def test_a_long_blob_stops_before_the_end_is_read(fake):
    body = b"x" * 10
    fake.blobs[digest_of(body)] = b"x" * (3 << 20)
    got = []
    with pytest.raises(RegistryError, match="longer"):
        _package(fake).read_blob(Layer(digest_of(body), 10), got.append, _soon())
    assert sum(map(len, got)) < (3 << 20)


def test_the_tag_is_written_last(fake, tmp_path):
    path = tmp_path / "w.tar.zst"
    path.write_bytes(b"archive" * 1000)
    digest = _package(fake).push_file("workspaces-arm-abc", path, {"sh.otto.bed.key": "k"})
    writes = [(s.method, s.path) for s in fake.seen if s.method == "PUT"]
    kinds = ["manifest" if "/manifests/" in p else "blob" for _, p in writes]
    assert kinds == ["blob", "blob", "manifest"]
    assert writes[-1][1].endswith("/manifests/workspaces-arm-abc")
    blob_digest = digest_of(b"archive" * 1000)
    assert fake.blobs[blob_digest] == b"archive" * 1000
    stored = json.loads(fake.manifests["workspaces-arm-abc"])
    assert stored["annotations"] == {"sh.otto.bed.key": "k"}
    assert stored["layers"] == [
        {
            "mediaType": "application/vnd.oci.image.layer.v1.tar+zstd",
            "digest": blob_digest,
            "size": 7000,
        }
    ]
    assert stored["artifactType"] == "application/vnd.otto.bed.workspaces"
    assert digest == digest_of(fake.manifests["workspaces-arm-abc"])
    upload = next(s for s in fake.seen if s.method == "PUT" and "/upload/" in s.path)
    assert upload.query["_state"] == ["kept"]
    assert upload.headers["content-length"] == "7000"
    token = next(s for s in fake.seen if s.path == "/token")
    assert token.query["scope"] == [f"repository:{NAME}:pull,push"]


def test_a_write_waits_longer_on_its_socket_than_a_read(fake, tmp_path, monkeypatch):
    """The answer to the PUT of a big blob, and to the manifest's, comes after the registry has
    committed it: every request of a push waits for UPLOAD_TIMEOUT_S, every read for 30 s."""
    waits: "list[tuple[str, float]]" = []
    real = registry.urllib.request.urlopen

    def spy(request, timeout=None):
        waits.append((request.get_method(), timeout))
        return real(request, timeout=timeout)

    monkeypatch.setattr(registry.urllib.request, "urlopen", spy)
    path = tmp_path / "w"
    path.write_bytes(b"archive")
    package = _package(fake)
    package.push_file("workspaces-arm-abc", path, {})
    written = [wait for method, wait in waits if method in ("POST", "PUT")]
    assert len(written) == 5  # two blobs (start, put each) and the manifest
    assert set(written) == {registry.UPLOAD_TIMEOUT_S}
    assert registry.UPLOAD_TIMEOUT_S == 600.0
    waits.clear()
    package.digest_of("workspaces-arm-abc", _soon())
    assert waits
    assert max(wait for _, wait in waits) <= registry.SOCKET_TIMEOUT_S


def test_an_upload_location_on_another_host_is_refused(fake, tmp_path):
    path = tmp_path / "f"
    path.write_bytes(b"x")
    fake.answers[("POST", f"/v2/{NAME}/blobs/uploads/")] = (202, b"")
    original = registry.Package._location

    def elsewhere(self, base, location):
        return original(self, base, "http://evil.example/upload/1")

    registry.Package._location = elsewhere
    try:
        with pytest.raises(RegistryError, match="host"):
            _package(fake).push_file("t", path, {})
    finally:
        registry.Package._location = original


@pytest.mark.parametrize(
    ("url", "same"),
    [
        ("https://ghcr.io/v2/x", True),
        ("https://GHCR.io:443/v2/x", True),
        ("http://ghcr.io/v2/x", False),
        ("https://ghcr.io:8443/v2/x", False),
        ("https://ghcr.io.evil.example/v2/x", False),
        ("https://other.example/v2/x", False),
        ("https://ghcr.io:0/v2/x", False),
        ("https://ghcr.io:port/v2/x", False),
        ("https://ghcr.io:70000/v2/x", False),
    ],
)
def test_a_url_is_on_the_registry_by_scheme_host_and_port(url, same):
    package = Package(NAME, address="https://ghcr.io")
    assert package._same_host(url) is same
    if not same:
        with pytest.raises(RegistryError, match="host"):
            package._location("https://ghcr.io/v2/x/", url)


def test_the_upload_query_goes_back_as_it_came_with_the_digest_added(fake, tmp_path):
    fake.location_query = "_state=a%20b%2Bc&x=1"
    path = tmp_path / "f"
    path.write_bytes(b"x")
    _package(fake).push_file("t", path, {})
    [put] = [s for s in fake.seen if s.method == "PUT" and "/upload/" in s.path][:1]
    assert put.target.split("?", 1)[1].startswith("_state=a%20b%2Bc&x=1&digest=sha256:")


def test_a_blob_digest_that_the_registry_contradicts_is_an_error(fake, tmp_path):
    fake.blob_digest_header = "sha256:" + "f" * 64
    path = tmp_path / "f"
    path.write_bytes(b"x")
    with pytest.raises(RegistryError, match="named"):
        _package(fake).push_file("t", path, {})
    assert "t" not in fake.manifests, "the tag is not written"


def test_an_upload_that_is_not_accepted_with_a_location_is_an_error(fake, tmp_path):
    path = tmp_path / "f"
    path.write_bytes(b"x")
    fake.answers[("POST", f"/v2/{NAME}/blobs/uploads/")] = (202, b"")
    with pytest.raises(RegistryError, match="Location"):
        _package(fake).push_file("t", path, {})


def test_tags_reads_every_page(fake):
    fake.pages = [["a", "b"], ["c"]]
    assert _package(fake).tags(_soon()) == ["a", "b", "c"]
    assert sum(1 for s in fake.seen if s.path.endswith("/tags/list")) == 2


def test_the_token_is_in_no_error_text(fake, tmp_path):
    package = _package(fake)
    texts = []
    for status in (401, 403, 429, 500):
        fake.answers[("GET", f"/v2/{NAME}/manifests/")] = (status, TOKEN.encode())
        with pytest.raises(RegistryError) as caught:
            package.digest_of("t", _soon())
        texts.append(str(caught.value))
    fake.answers.clear()
    fake.answers[("GET", "/token")] = (401, TOKEN.encode())
    with pytest.raises(RegistryError) as caught:
        package.digest_of("t", _soon())
    texts.append(str(caught.value))
    with pytest.raises(RegistryError) as caught:
        Package(NAME, "a", TOKEN, closed_address()).digest_of("t", _soon())
    texts.append(str(caught.value))
    assert texts
    assert not any(TOKEN in text or "Basic" in text for text in texts)
