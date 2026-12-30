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
import threading
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit

NAME = "owner/bed"
BEARER = "bearer-from-the-token-service"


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


@dataclass
class FakeRegistry:
    manifests: "dict[str, bytes]" = field(default_factory=dict)
    """Manifest bodies by reference (a tag or a digest)."""
    blobs: "dict[str, bytes]" = field(default_factory=dict)
    pages: "list[list[str]]" = field(default_factory=list)
    """The tags, one list for each page."""
    answers: "dict[tuple[str, str], tuple[int, bytes]]" = field(default_factory=dict)
    """(method, path prefix) to the status and body that replace the normal answer."""
    seen: "list[Seen]" = field(default_factory=list)
    server: "http.server.ThreadingHTTPServer | None" = None

    @property
    def address(self) -> str:
        assert self.server is not None
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def start(self) -> None:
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

            def _handle(self) -> None:  # noqa: PLR0911 -- one return for each route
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
                    )
                )
                for (method, prefix), (status, text) in registry.answers.items():
                    if method == self.command and parts.path.startswith(prefix):
                        return self._answer(status, text)
                prefix = f"/v2/{NAME}/"
                if parts.path == "/token":
                    return self._answer(200, json.dumps({"token": BEARER}).encode())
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
                    return self._answer(202, Location=f"/upload/{len(registry.seen)}?_state=kept")
                if self.command == "PUT" and parts.path.startswith("/upload/"):
                    digest = parse_qs(parts.query)["digest"][0]
                    if digest_of(body) != digest:
                        return self._answer(400)
                    registry.blobs[digest] = body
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
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        assert self.server is not None
        self.server.shutdown()
        self.server.server_close()
