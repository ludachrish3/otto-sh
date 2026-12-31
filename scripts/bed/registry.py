"""A client for the bed's package in a container registry (``ghcr.io/ludachrish3/otto-sh-bed``).

It does what the bed's fetch and publish need and no more: the digest a tag names, a blob read
into a sink while it is held to its digest, one file pushed as a one-layer OCI artifact whose tag
is written last, a manifest held to its digest, and the list of tags. Every failure is a
:class:`RegistryError` whose text says the cause and never holds the token.

Time is a ``time.monotonic()`` *deadline*: each request's socket timeout is the lesser of
:data:`SOCKET_TIMEOUT_S` and what is left. A stream that trickles is not stopped here; the caller
runs this under a limit that kills. A 404 to a read is asked again for :data:`ABSENT_LIMIT_S`,
inside the deadline, before it is the answer; only :meth:`Package.digest_of`, which asks whether a
tag is there, takes the first one.
"""

import base64
import hashlib
import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from otto.utils import WaitTimeoutError, wait_for

SOCKET_TIMEOUT_S = 30.0
"""The longest one request that reads may wait on its socket."""
UPLOAD_TIMEOUT_S = 600.0
"""The longest one request that writes may wait on its socket: the registry commits a blob of
3 GB before it gives the final answer to the PUT of it, and again before the manifest's."""
ABSENT_LIMIT_S = 15.0
"""How long a read of something that exists is asked again while the answer is 404. GitHub gives
a wrong 404 at times: to one job while others of the same second read the package, and for a digest
it named a second before."""
ABSENT_POLL_S = 2.0
MANIFEST_TYPE = "application/vnd.oci.image.manifest.v1+json"
ARTIFACT_TYPE = "application/vnd.otto.bed.workspaces"
EMPTY_TYPE = "application/vnd.oci.empty.v1+json"
LAYER_TYPE = "application/vnd.oci.image.layer.v1.tar+zstd"
EMPTY_CONFIG = b"{}"
_ACCEPT = f"{MANIFEST_TYPE},application/vnd.docker.distribution.manifest.v2+json"
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_NEXT = re.compile(r'<([^>]*)>\s*;\s*rel="?next"?')
_MANIFEST_LIMIT = 4 << 20
_BLOCK = 1 << 20
_NOT_FOUND = 404
_MAX_PAGES = 1000


class RegistryError(RuntimeError):
    """A request the registry did not answer as this module needs; the text says why."""


class StatusError(RegistryError):
    """An answer with a *status* the request does not accept."""

    def __init__(self, what: str, status: int) -> None:
        super().__init__(f"{what}: the registry answered {status}")
        self.status = status


@dataclass(frozen=True)
class Layer:
    """One layer of a manifest."""

    digest: str
    size: int


def _check_digest(digest: str) -> str:
    if not _DIGEST.fullmatch(digest):
        raise RegistryError(f"{digest!r} is not a sha256 digest: only sha256 is accepted")
    return digest


def _digest_of(body: bytes) -> str:
    return "sha256:" + hashlib.sha256(body).hexdigest()


def _timeout(deadline: "float | None", limit: float = SOCKET_TIMEOUT_S) -> float:
    if deadline is None:
        return limit
    left = deadline - time.monotonic()
    if left <= 0:
        raise RegistryError("the time for the registry ran out")
    return min(limit, left)


def _parsed(body: bytes, what: str) -> "dict[str, Any]":
    try:
        document = json.loads(body)
    except ValueError as exc:
        raise RegistryError(f"{what} is not JSON") from exc
    if not isinstance(document, dict):
        raise RegistryError(f"{what} is not a JSON object")
    return document


@dataclass(frozen=True)
class Package:
    """A package of a registry, with the login that reads it (and writes it, for ``push_file``)."""

    name: str
    """``owner/package``."""
    user: str = ""
    """The login name, for Basic towards the token service."""
    token: str = field(default="", repr=False)
    """Empty: no login at all."""
    address: str = "https://ghcr.io"

    # -- requests ---------------------------------------------------------------------------

    def _ask(
        self,
        request: urllib.request.Request,
        what: str,
        deadline: "float | None",
        socket_timeout: float,
    ) -> "tuple[int, Any]":
        """Send *request*; return the status, whatever it is, and the open answer."""
        try:
            try:
                answer = urllib.request.urlopen(request, timeout=_timeout(deadline, socket_timeout))  # noqa: S310
            except urllib.error.HTTPError as exc:
                return exc.code, exc
        except RegistryError:
            raise
        except urllib.error.URLError as exc:
            raise RegistryError(f"{what}: cannot reach the registry: {exc.reason}") from exc
        except ValueError as exc:  # its text can hold the whole header, the token in it
            raise RegistryError(f"{what}: {type(exc).__name__}") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise RegistryError(f"{what}: {type(exc).__name__}: {exc}") from exc
        return answer.status, answer

    def _ask_past_404(
        self,
        build: "Callable[[], urllib.request.Request]",
        what: str,
        deadline: "float | None",
        socket_timeout: float,
    ) -> "tuple[int, Any]":
        """As :meth:`_ask`, asked again while the status is 404; the 404 that stays is returned.

        Each try is a request of its own from *build*, since ``urllib`` counts the redirects of a
        request object. None starts once the time to ask again is over.
        """
        until = time.monotonic() + ABSENT_LIMIT_S
        if deadline is not None:
            until = min(until, deadline)
        held = [self._ask(build(), what, deadline, socket_timeout)]

        def found() -> bool:
            if held[0][0] == _NOT_FOUND and time.monotonic() < until:
                held[0][1].close()
                held[0] = self._ask(build(), what, deadline, socket_timeout)
            return held[0][0] != _NOT_FOUND

        if held[0][0] != _NOT_FOUND:
            return held[0]
        try:
            with suppress(WaitTimeoutError):
                wait_for(
                    found,
                    max(until - time.monotonic(), 0),
                    interval=ABSENT_POLL_S,
                    probe_first=False,
                    on_timeout=f"{what}: still 404",
                )
        except BaseException:
            held[0][1].close()
            raise
        return held[0]

    @contextmanager
    def _call(  # noqa: PLR0913 -- one keyword for each fact of a request
        self,
        method: str,
        url: str,
        *,
        deadline: "float | None",
        accept: "tuple[int, ...]",
        what: str,
        bearer: str = "",
        basic: bool = False,
        headers: "Mapping[str, str] | None" = None,
        data: Any = None,
        socket_timeout: float = SOCKET_TIMEOUT_S,
        absent_ok: bool = False,
    ) -> "Generator[tuple[int, Any]]":
        """Yield the status and the open answer of a request whose status is in *accept*.

        A GET is asked again while the answer is 404, unless *absent_ok* says that the first
        404 is an answer.

        The login goes in an unredirected header, so a redirect (to the blob store) never carries
        it.
        """

        def build() -> urllib.request.Request:
            request = urllib.request.Request(  # noqa: S310 -- the address is the caller's
                url, data=data, method=method, headers=dict(headers or {})
            )
            if bearer:
                request.add_unredirected_header("Authorization", f"Bearer {bearer}")
            elif basic and self.token:
                pair = f"{self.user or 'token'}:{self.token}".encode()
                request.add_unredirected_header(
                    "Authorization", "Basic " + base64.b64encode(pair).decode()
                )
            return request

        if method == "GET" and not absent_ok:
            status, answer = self._ask_past_404(build, what, deadline, socket_timeout)
        else:
            status, answer = self._ask(build(), what, deadline, socket_timeout)
        try:
            if status not in accept:
                raise StatusError(what, status)
            yield status, answer
        except ValueError as exc:  # its text can hold the whole header, the token in it
            raise RegistryError(f"{what}: {type(exc).__name__}") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise RegistryError(f"{what}: {type(exc).__name__}: {exc}") from exc
        finally:
            answer.close()

    def _read(self, answer: Any, what: str) -> bytes:
        body = answer.read(_MANIFEST_LIMIT + 1)
        if len(body) > _MANIFEST_LIMIT:
            raise RegistryError(f"{what} is longer than {_MANIFEST_LIMIT} bytes")
        return bytes(body)

    def _bearer_for(self, scope: str, deadline: "float | None") -> str:
        """Return a bearer token for *scope* (``pull`` or ``pull,push``)."""
        host = urllib.parse.urlsplit(self.address).hostname or ""
        query = urllib.parse.urlencode(
            {"service": host, "scope": f"repository:{self.name}:{scope}"}, safe=":/,"
        )
        with self._call(
            "GET",
            f"{self.address}/token?{query}",
            deadline=deadline,
            accept=(200,),
            what="the token service",
            basic=True,
        ) as (_, answer):
            document = _parsed(self._read(answer, "the token answer"), "the token answer")
        bearer = document.get("token") or document.get("access_token")
        if not isinstance(bearer, str) or not bearer:
            raise RegistryError("the token service gave no token")
        return bearer

    def _url(self, *path: str) -> str:
        return f"{self.address}/v2/{self.name}/{'/'.join(path)}"

    def _same_host(self, url: str) -> bool:
        """Return whether *url* is on the registry's origin.

        The same scheme, host name and port (the scheme's default when none is written): a link
        that downgrades to ``http`` is another host.
        """

        def origin(text: str) -> "tuple[str, str, int | None]":
            parts = urllib.parse.urlsplit(text)
            scheme, port = parts.scheme.lower(), parts.port
            if port is None:
                port = {"http": 80, "https": 443}.get(scheme)
            return scheme, (parts.hostname or "").lower(), port

        try:
            return origin(url) == origin(self.address)
        except ValueError:  # a port that is no port
            return False

    # -- reads ------------------------------------------------------------------------------

    def _get_manifest(
        self, reference: str, deadline: float, *, absent_ok: bool
    ) -> "tuple[bytes, str] | None":
        bearer = self._bearer_for("pull", deadline)
        what = f"the manifest {reference}"
        accept = (200, _NOT_FOUND) if absent_ok else (200,)
        with self._call(
            "GET",
            self._url("manifests", reference),
            deadline=deadline,
            accept=accept,
            what=what,
            bearer=bearer,
            headers={"Accept": _ACCEPT},
            absent_ok=absent_ok,
        ) as (status, answer):
            if status == _NOT_FOUND:
                return None
            body = self._read(answer, what)
            said = answer.headers.get("Docker-Content-Digest")
        digest = _digest_of(body)
        if said is not None and said != digest:
            raise RegistryError(
                f"{what}: the registry named {said} for bytes that hash to {digest}"
            )
        return body, digest

    def digest_of(self, tag: str, deadline: float) -> "str | None":
        """Return the digest *tag* names, or ``None`` when the registry has no such tag.

        The digest is the hash of the manifest as served. Anything but a manifest is an error.
        """
        got = self._get_manifest(tag, deadline, absent_ok=True)
        if got is None:
            return None
        document = _parsed(got[0], f"the manifest of {tag}")
        if not isinstance(document.get("config"), dict) or not isinstance(
            document.get("layers"), list
        ):
            raise RegistryError(f"the manifest of {tag} is not an image manifest")
        return got[1]

    def manifest_status(self, reference: str, deadline: float) -> int:
        """Return the status the registry answers to a read of the manifest *reference* names.

        Any status is an answer, the token service's too: for a private package it is the one that
        turns a request without a login away. An address that does not answer is a
        :class:`RegistryError`. Nothing of the body is read.
        """
        try:
            bearer = self._bearer_for("pull", deadline)
        except StatusError as exc:
            return exc.status
        with self._call(
            "GET",
            self._url("manifests", reference),
            deadline=deadline,
            accept=tuple(range(100, 600)),
            what=f"the manifest {reference}",
            bearer=bearer,
            headers={"Accept": _ACCEPT},
        ) as (status, _):
            return status

    def get(self, url: str, deadline: float) -> "tuple[int, bytes]":
        """Return the status and the body of a GET of *url* (a JSON API) with the token as bearer.

        Any status is an answer; the body is read up to the limit of a manifest.
        """
        with self._call(
            "GET",
            url,
            deadline=deadline,
            accept=tuple(range(100, 600)),
            what=url,
            bearer=self.token,
            headers={"Accept": "application/vnd.github+json"},
        ) as (status, answer):
            return status, self._read(answer, url)

    def manifest(self, digest: str, deadline: float) -> bytes:
        """Return the manifest *digest* names, held to the digest."""
        _check_digest(digest)
        got = self._get_manifest(digest, deadline, absent_ok=False)
        if got is None or got[1] != digest:
            raise RegistryError(f"the manifest {digest} was not served as that hash")
        return got[0]

    def only_layer(self, digest: str, deadline: float) -> Layer:
        """Return the one layer of the manifest *digest* names; any other count is an error."""
        document = _parsed(self.manifest(digest, deadline), f"the manifest {digest}")
        layers = document.get("layers")
        if not isinstance(layers, list) or len(layers) != 1:
            count = len(layers) if isinstance(layers, list) else "no"
            raise RegistryError(f"the manifest {digest} has {count} layers, not one")
        layer = layers[0]
        size = layer.get("size") if isinstance(layer, dict) else None
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise RegistryError(f"the layer of {digest} has no size")
        return Layer(_check_digest(str(layer.get("digest"))), size)

    def read_blob(self, layer: Layer, sink: "Callable[[bytes], object]", deadline: float) -> None:
        """Pass the bytes of *layer* to *sink* as they come, and check them while they do.

        A body longer than the layer is refused as soon as it passes the size; a short one, or
        one that does not hash to the digest, at its end. By then *sink* has the bytes, so a
        caller keeps them only when this returns.
        """
        _check_digest(layer.digest)
        bearer = self._bearer_for("pull", deadline)
        what = f"the blob {layer.digest}"
        hasher = hashlib.sha256()
        count = 0
        with self._call(
            "GET",
            self._url("blobs", layer.digest),
            deadline=deadline,
            accept=(200,),
            what=what,
            bearer=bearer,
        ) as (_, answer):
            while True:
                chunk = answer.read(_BLOCK)
                if not chunk:
                    break
                count += len(chunk)
                if count > layer.size:
                    raise RegistryError(f"{what} is longer than its {layer.size} bytes")
                hasher.update(chunk)
                sink(chunk)
                _timeout(deadline)
        if count != layer.size:
            raise RegistryError(f"{what} is {count} bytes, not {layer.size}")
        if "sha256:" + hasher.hexdigest() != layer.digest:
            raise RegistryError(f"{what} does not hash to its digest")

    def tags(self, deadline: float) -> "list[str]":
        """Return every tag of the package, reading each page the ``Link`` header names."""
        bearer = self._bearer_for("pull", deadline)
        url: "str | None" = self._url("tags", "list") + "?n=100"
        found: "list[str]" = []
        seen: "set[str]" = set()
        while url is not None:
            if url in seen or len(seen) >= _MAX_PAGES:
                raise RegistryError("the tag pages do not end")
            seen.add(url)
            with self._call(
                "GET", url, deadline=deadline, accept=(200,), what="the tag list", bearer=bearer
            ) as (_, answer):
                document = _parsed(self._read(answer, "the tag list"), "the tag list")
                link = answer.headers.get("Link", "")
            page = document.get("tags")
            if page is None:
                page = []
            if not isinstance(page, list) or not all(isinstance(tag, str) for tag in page):
                raise RegistryError("the tag list holds something but names")
            found.extend(page)
            following = _NEXT.search(link)
            url = urllib.parse.urljoin(url, following.group(1)) if following else None
            if url is not None and not self._same_host(url):
                raise RegistryError("the tag list continues on another host")
        return found

    # -- writes -----------------------------------------------------------------------------

    def _location(self, base: str, location: str) -> str:
        if not location:
            raise RegistryError("the upload was accepted with no Location")
        url = urllib.parse.urljoin(base, location)
        if not self._same_host(url):
            raise RegistryError("the upload Location is on another host than the registry")
        return url

    def _upload(self, bearer: str, digest: str, size: int, body: Any, what: str) -> None:
        start = self._url("blobs", "uploads") + "/"
        with self._call(
            "POST",
            start,
            deadline=None,
            accept=(202,),
            what=what,
            bearer=bearer,
            data=b"",
            socket_timeout=UPLOAD_TIMEOUT_S,
        ) as (_, answer):
            location = answer.headers.get("Location", "")
        target = self._location(start, location)
        parts = urllib.parse.urlsplit(target)
        # The query came from the registry and goes back as it came: decoding and encoding it
        # again could change a state token. Only the digest is added, and it holds no byte to quote.
        query = f"{parts.query}&digest={digest}" if parts.query else f"digest={digest}"
        target = urllib.parse.urlunsplit(parts._replace(query=query))
        with self._call(
            "PUT",
            target,
            deadline=None,
            accept=(201,),
            what=what,
            bearer=bearer,
            headers={"Content-Type": "application/octet-stream", "Content-Length": str(size)},
            data=body,
            socket_timeout=UPLOAD_TIMEOUT_S,
        ) as (_, answer):
            said = answer.headers.get("Docker-Content-Digest")
        if said is not None and said != digest:
            raise RegistryError(f"{what}: the registry named {said} for the blob {digest}")

    def push_file(self, tag: str, path: Path, annotations: "Mapping[str, str]") -> str:
        """Push *path* as the one layer of an artifact and name it *tag*; return its digest.

        The layer and the empty config go first and the tag last, so a tag always names
        something whole. The digest is the hash of the manifest that was written.
        """
        hasher = hashlib.sha256()
        size = 0
        try:
            with path.open("rb") as handle:
                for block in iter(lambda: handle.read(_BLOCK), b""):
                    hasher.update(block)
                    size += len(block)
        except OSError as exc:
            raise RegistryError(f"cannot read {path}: {exc.strerror or exc}") from exc
        layer = Layer("sha256:" + hasher.hexdigest(), size)
        bearer = self._bearer_for("pull,push", None)
        try:
            with path.open("rb") as handle:
                self._upload(bearer, layer.digest, size, handle, f"the upload of {path.name}")
        except OSError as exc:
            raise RegistryError(f"cannot read {path}: {exc.strerror or exc}") from exc
        config = _digest_of(EMPTY_CONFIG)
        self._upload(bearer, config, len(EMPTY_CONFIG), EMPTY_CONFIG, "the upload of the config")
        body = json.dumps(
            {
                "schemaVersion": 2,
                "mediaType": MANIFEST_TYPE,
                "artifactType": ARTIFACT_TYPE,
                "config": {"mediaType": EMPTY_TYPE, "digest": config, "size": len(EMPTY_CONFIG)},
                "layers": [{"mediaType": LAYER_TYPE, "digest": layer.digest, "size": size}],
                "annotations": dict(annotations),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        with self._call(
            "PUT",
            self._url("manifests", tag),
            deadline=None,
            accept=(201,),
            what=f"the tag {tag}",
            bearer=bearer,
            headers={"Content-Type": MANIFEST_TYPE},
            data=body,
            socket_timeout=UPLOAD_TIMEOUT_S,
        ) as (_, answer):
            said = answer.headers.get("Docker-Content-Digest")
        digest = _digest_of(body)
        if said is not None and said != digest:
            raise RegistryError(f"the tag {tag}: the registry named {said} for {digest}")
        return digest
