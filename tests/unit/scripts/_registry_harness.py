"""A registry on ``http.server`` for the bed's package client (``scripts/bed/registry.py``).

It serves the token, a manifest by tag or digest, a blob that is answered with a redirect to a
second path (as the real registry sends a blob to its blob store), uploads, and the tag pages by
their ``Link`` header. Every request is recorded with its headers, so a test can see what was
sent where. Nothing leaves ``127.0.0.1``.
"""

import hashlib
import http.server
import json
import socket
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit

from tests._fixtures._static_server import serving_thread

NAME = "owner/bed"
BEARER = "bearer-from-the-token-service"
ANONYMOUS = "bearer-of-no-login"
"""What the token service gives a request that sends no login."""


def digest_of(body: bytes) -> str:
    return "sha256:" + hashlib.sha256(body).hexdigest()


def closed_address() -> str:
    """Return the address of a port that nothing listens on."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return f"http://127.0.0.1:{port}"


@dataclass
class Seen:
    method: str
    path: str
    query: "dict[str, list[str]]"
    headers: "dict[str, str]"
    body: bytes = b""
    target: str = ""
    """The request line's path and query as they came."""


@dataclass
class FakeRegistry:
    manifests: "dict[str, bytes]" = field(default_factory=dict)
    """Manifest bodies by reference (a tag or a digest)."""
    blobs: "dict[str, bytes]" = field(default_factory=dict)
    pages: "list[list[str]]" = field(default_factory=list)
    """The tags, one list for each page."""
    answers: "dict[tuple[str, str], tuple[int, bytes]]" = field(default_factory=dict)
    """(method, path prefix) to the status and body that replace the normal answer."""
    wrong_404s: "dict[tuple[str, str], int]" = field(default_factory=dict)
    """(method, path prefix) to how many 404 come before the normal answer."""
    seen: "list[Seen]" = field(default_factory=list)
    metadata: bytes = b""
    """What GitHub's API says of the package, served under ``/users/`` when it is set."""
    private: bool = False
    """Whether a read needs a login (a private package). As at the real registry, the token service
    itself turns a request without one away, with ``anonymous_status``."""
    anonymous_status: int = 401
    """What a private package answers a request without a login; 0 is a connection that is closed
    with no answer."""
    refuses_at: str = "token"
    """Which step turns it away: ``token``, or ``read`` when the token service gives a bearer."""
    location_query: str = "_state=kept"
    """The query of the upload Location the registry hands out, as it writes it."""
    blob_digest_header: str = ""
    """The ``Docker-Content-Digest`` the registry answers a blob PUT with, when it is set."""
    server: "http.server.ThreadingHTTPServer | None" = None

    @property
    def address(self) -> str:
        assert self.server is not None
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def refuses(self, method: str, path: str, authorization: "str | None") -> bool:
        """Whether a private package turns this request away: no login, or not its bearer."""
        if not self.private:
            return False
        if path == "/token":
            return self.refuses_at == "token" and not authorization
        return (
            method == "GET"
            and path.startswith(f"/v2/{NAME}/")
            and authorization != f"Bearer {BEARER}"
        )

    def start(self) -> None:  # noqa: C901 -- one branch for each route of the handler
        registry = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def _answer(self, status: int, body: bytes = b"", **headers: str) -> None:
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key.replace("_", "-"), value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _handle(self) -> None:  # noqa: C901, PLR0911 -- one branch and return for each route
                parts = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                registry.seen.append(
                    Seen(
                        self.command,
                        parts.path,
                        parse_qs(parts.query),
                        {key.lower(): value for key, value in self.headers.items()},
                        body,
                        self.path,
                    )
                )
                for (method, prefix), (status, text) in registry.answers.items():
                    if method == self.command and parts.path.startswith(prefix):
                        return self._answer(status, text)
                for (method, prefix), left in registry.wrong_404s.items():
                    if left and method == self.command and parts.path.startswith(prefix):
                        registry.wrong_404s[method, prefix] = left - 1
                        return self._answer(404, b'{"message":"Not Found"}')
                prefix = f"/v2/{NAME}/"
                if registry.refuses(self.command, parts.path, self.headers.get("Authorization")):
                    if registry.anonymous_status == 0:
                        self.close_connection = True
                        return None
                    return self._answer(registry.anonymous_status)
                if parts.path.startswith("/users/") and registry.metadata:
                    return self._answer(200, registry.metadata)
                if parts.path == "/token":
                    token = BEARER if self.headers.get("Authorization") else ANONYMOUS
                    return self._answer(200, json.dumps({"token": token}).encode())
                if self.command == "GET" and parts.path.startswith(prefix + "manifests/"):
                    reference = parts.path[len(prefix + "manifests/") :]
                    text = registry.manifests.get(reference)
                    if text is None:
                        return self._answer(404)
                    return self._answer(200, text, Docker_Content_Digest=digest_of(text))
                if self.command == "GET" and parts.path.startswith(prefix + "blobs/"):
                    digest = parts.path[len(prefix + "blobs/") :]
                    if digest not in registry.blobs:
                        return self._answer(404)
                    return self._answer(307, Location=f"/store/{digest}")
                if self.command == "GET" and parts.path.startswith("/store/"):
                    return self._answer(200, registry.blobs[parts.path[len("/store/") :]])
                if self.command == "POST" and parts.path == prefix + "blobs/uploads/":
                    return self._answer(
                        202, Location=f"/upload/{len(registry.seen)}?{registry.location_query}"
                    )
                if self.command == "PUT" and parts.path.startswith("/upload/"):
                    digest = parse_qs(parts.query)["digest"][0]
                    if digest_of(body) != digest:
                        return self._answer(400)
                    registry.blobs[digest] = body
                    if registry.blob_digest_header:
                        return self._answer(201, Docker_Content_Digest=registry.blob_digest_header)
                    return self._answer(201)
                if self.command == "PUT" and parts.path.startswith(prefix + "manifests/"):
                    reference = parts.path[len(prefix + "manifests/") :]
                    registry.manifests[reference] = body
                    registry.manifests[digest_of(body)] = body
                    return self._answer(201, Docker_Content_Digest=digest_of(body))
                if self.command == "GET" and parts.path == prefix + "tags/list":
                    last = parse_qs(parts.query).get("last", [""])[0]
                    index = int(last) if last else 0
                    if index >= len(registry.pages):
                        return self._answer(200, json.dumps({"name": NAME, "tags": None}).encode())
                    page = json.dumps({"name": NAME, "tags": registry.pages[index]}).encode()
                    if index + 1 < len(registry.pages):
                        link = f'<{prefix}tags/list?n=2&last={index + 1}>; rel="next"'
                        return self._answer(200, page, Link=link)
                    return self._answer(200, page)
                return self._answer(404)

            do_GET = do_POST = do_PUT = do_HEAD = _handle  # noqa: N815 -- http.server's names

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        serving_thread(self.server).start()

    def stop(self) -> None:
        assert self.server is not None
        self.server.shutdown()
        self.server.server_close()
