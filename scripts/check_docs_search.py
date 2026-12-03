"""Check the BUILT site's search in a real browser, from every directory depth.

``scripts/docs_search.py`` indexes the built HTML, and the header's search box
(``docs/_templates/partials/search.html``) loads that index from the bundle
path it gives Pagefind. This check reads neither: it serves the finished site
under the stable docs' path prefix (:data:`PREFIX`, as Read the Docs serves it)
and, in headless Chromium, searches from the root page (as the directory and as
``index.html``) and from one page at each directory depth. From each one the
search must return results, each linking under the prefix, the first of which
the server answers. A search whose index fails to load ("Pagefind Error: Could
not load search bundle") shows no results, so it fails here. Pagefind resolves
a relative bundle path against its own script, not the page, so a relative one
finds the index from one depth only (#1425).

Usage: ``python scripts/check_docs_search.py docs/_build/html``.
It prints one ``FAIL`` line per finding and exits 1, or prints ``search: OK``.
"""

import argparse
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from scripts.docs_build_stamp import STABLE_DOCS_URL  # noqa: E402 -- path set up above
from scripts.docs_search import INDEX_DIR  # noqa: E402
from tests._fixtures._static_server import ThreadedStaticServer  # noqa: E402

PREFIX = urlparse(STABLE_DOCS_URL).path
"""The path the site is served under: the stable docs' own, ``/en/stable/``."""

QUERY = "install"
"""A word every docs build has many pages for."""

RESULT_TIMEOUT_MS = 15_000


class _QuietHandler(SimpleHTTPRequestHandler):
    """Serves the site without logging every request into the build's output."""

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 -- the stdlib's name
        pass


def pages_to_check(site: Path) -> list[str]:
    """Return the root (as the directory, ``""``, and as ``index.html``) and one page per depth.

    The page at each depth is the first, in sorted order, of that depth's pages,
    so the pick is stable. Paths are relative to *site*, posix. The search's own
    directory and every directory Sphinx names with a leading ``_`` (``_static``,
    ``_sources``, ...) hold no pages.
    """
    by_depth: dict[int, str] = {}
    for page in sorted(site.rglob("*.html")):
        rel = page.relative_to(site)
        top = rel.parts[0]
        if len(rel.parts) > 1 and (top == INDEX_DIR or top.startswith("_")):
            continue
        by_depth.setdefault(len(rel.parts) - 1, rel.as_posix())
    by_depth.pop(0, None)
    return ["", "index.html", *(by_depth[depth] for depth in sorted(by_depth))]


@contextmanager
def served_site(site: Path, name: str = "docs-search") -> Iterator[tuple[object, str, str]]:
    """Serve *site* under :data:`PREFIX` and yield ``(browser, origin, base)``.

    *browser* is a headless Chromium (a playwright ``Browser``); *origin* is the
    server's ``http://host:port``; *base* is the site's root URL,
    ``origin + PREFIX``. The server and browser stop when the block ends.
    """
    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory() as tmp:
        mount = Path(tmp) / PREFIX.strip("/")
        mount.parent.mkdir(parents=True)
        mount.symlink_to(site.resolve(), target_is_directory=True)
        server = ThreadedStaticServer(_QuietHandler, tmp, name=name).start()
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                try:
                    yield browser, server.origin, server.origin + PREFIX
                finally:
                    browser.close()
        finally:
            server.stop()


def check(site: Path) -> list[str]:
    """Search the site served from *site* from each page :func:`pages_to_check` picks."""
    failures: list[str] = []
    with served_site(site) as (browser, origin, url):
        for rel in pages_to_check(site):
            failures.extend(_search_from(browser, origin, url + rel, rel))
    return failures


def _search_from(browser, origin: str, page_url: str, rel: str) -> list[str]:  # noqa: ANN001 -- playwright Browser, imported lazily
    page = browser.new_page()
    try:
        page.goto(page_url)
        page.locator("pagefind-searchbox input").fill(QUERY)
        results = page.locator("pagefind-searchbox a[href]")
        try:
            results.first.wait_for(timeout=RESULT_TIMEOUT_MS)
        except Exception:  # noqa: BLE001 -- any wait failure is the finding
            box = page.locator("pagefind-searchbox").inner_text().strip().replace("\n", " ")
            return [f"FAIL /{rel}: searching {QUERY!r} found nothing ({box[:120]!r})"]
        hrefs = results.evaluate_all("els => els.map(e => e.getAttribute('href'))")
        outside = [h for h in hrefs if not h.startswith(PREFIX)]
        if outside:
            return [f"FAIL /{rel}: results link outside {PREFIX}: {outside[:3]}"]
        if page.request.get(origin + hrefs[0].split("#")[0]).status != HTTPStatus.OK:
            return [f"FAIL /{rel}: the first result, {hrefs[0]}, is not served"]
        return []
    finally:
        page.close()


def main(argv: list[str] | None = None) -> int:
    """Check the site named on the command line; return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("site", type=Path, help="the built site, e.g. docs/_build/html")
    args = parser.parse_args(argv)
    if not (args.site / INDEX_DIR / "pagefind.js").is_file():
        print(f"FAIL {args.site}: no search index ({INDEX_DIR}/pagefind.js); build the HTML first")
        return 1
    failures = check(args.site)
    for line in failures:
        print(line)
    if failures:
        return 1
    print(f"search: OK (searched from {len(pages_to_check(args.site))} pages)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
