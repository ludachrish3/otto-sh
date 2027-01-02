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


def serving_thread(
    server: socketserver.BaseServer, *, name: "str | None" = None
) -> threading.Thread:
    """The daemon thread that runs *server*, not yet started.

    ``shutdown()`` returns only when ``serve_forever`` looks next, and by default it
    looks every half second: each test that stops its server would wait that long.
    """
    serve = partial(server.serve_forever, poll_interval=0.01)
    return threading.Thread(target=serve, name=name, daemon=True)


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
