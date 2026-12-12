"""ThreadedStaticServer — a directory served over HTTP on ``127.0.0.1:<ephemeral>``.

The ONE lifecycle of the suite's plain static file servers (the coverage
report's served-CSP lane, the dashboard's no-server shell): built, started
and stopped the same way, so each differs only in its request handler and
the page URL it hands a browser. The server runs in a daemon thread, the
standard library's own model for it: this is test infrastructure a sync
Playwright page drives, outside any event loop.
"""

import socketserver
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from typing_extensions import Self

SHUTDOWN_POLL_S = 0.01
"""How often a stub server's thread checks whether it was told to stop.

``socketserver``'s ``shutdown()`` returns only once ``serve_forever`` next
looks, and it looks every ``poll_interval`` seconds, half a second by
default: a test that stops its server then waits out what is left of that
half second, whatever the test took. The NetBox stub paid it on every one of
its 110 tests (#1988: 0.5 s each, 37 s of the unit tree). A poll is one
``select`` on one socket, so a hundred a second for the life of a test's
server costs nothing that shows.
"""


def serving_thread(
    server: socketserver.BaseServer, *, name: "str | None" = None
) -> threading.Thread:
    """The daemon thread that runs *server*, not yet started.

    The one place a test's ``socketserver`` thread is built, so every stub
    server stops within :data:`SHUTDOWN_POLL_S` of its ``shutdown()``.
    """
    return threading.Thread(
        target=partial(server.serve_forever, poll_interval=SHUTDOWN_POLL_S),
        name=name,
        daemon=True,
    )


class ThreadedStaticServer:
    """Serve *directory* through *handler* on ``127.0.0.1:<ephemeral>``, in a daemon thread."""

    def __init__(
        self,
        handler: type[SimpleHTTPRequestHandler],
        directory: "str | Path",
        *,
        name: "str | None" = None,
    ) -> None:
        bound = partial(handler, directory=str(directory))
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), bound)
        self._thread = serving_thread(self._httpd, name=name)

    @property
    def origin(self) -> str:
        """``http://127.0.0.1:<port>``, the server's origin with no path."""
        return f"http://127.0.0.1:{self._httpd.server_port}"

    def start(self) -> Self:
        """Start serving; returns the server, for ``Server(...).start()``."""
        self._thread.start()
        return self

    def stop(self) -> None:
        """Stop serving, close the socket and join the thread."""
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)
