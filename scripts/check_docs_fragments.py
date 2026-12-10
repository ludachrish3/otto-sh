"""Check the BUILT site shows each agent-skill fragment on the page that includes it.

The rules the agent skills carry (``docs/examples/agent-skills/fragments``) are
not copies: each fragment is moved out of the page that teaches it, and the
page includes it back, so the page and the skill read one text. This check
reads the finished HTML, never the sources, so an include that resolves but
does not render fails here.

It runs right after each build of the site, in ``make docs-html`` and in
nox's ``docs`` session (which CI runs), where the site is known to exist and
to be this tree's. A unit test that read ``docs/_build/html`` skipped wherever
no build was present, CI included, and could read a site another run was
deleting.

Usage: ``python scripts/check_docs_fragments.py docs/_build/html``.
It prints one ``FAIL`` line per finding and exits 1, or prints ``fragments: OK``.
"""

import argparse
import html
import re
import sys
from pathlib import Path

PAGES: dict[str, tuple[str, str]] = {
    "ottopath.md": (
        "overview.md",
        (
            "OTTOPATH lists the project roots otto loads, separated by the OS path "
            "separator (: on Linux and macOS, ; on Windows), like PATH."
        ),
    ),
    "settings-fields.md": (
        "configuration/settings.md",
        (
            "Python package directories otto adds to sys.path at startup: where your "
            "instruction modules, shared options and helper libraries live."
        ),
    ),
    "minimal-lab.md": ("configuration/lab-config.md", "One lab, one element, one host:"),
    "lab-source.md": (
        "configuration/host-sources.md",
        "An entry with a backend declares a source in the project itself.",
    ),
    "options-rule.md": (
        "setup/options-classes.md",
        (
            "Put the class in your project's init module, which otto imports at "
            "startup for every command."
        ),
    ),
}
"""Each fragment's name -> (the docs page that includes it, its first sentence as rendered text)."""


def squashed(text: str) -> str:
    """*text* with every space removed, so markup's spacing cannot hide a match."""
    return "".join(text.split())


def rendered(page_html: str) -> str:
    """Return the visible text of a built HTML page, quotes un-smartened, squashed."""
    text = html.unescape(re.sub(r"<[^>]+>", "", page_html))
    return squashed(text.replace("\u2019", "'").replace("\u2018", "'"))


def findings(site: Path) -> list[str]:
    """Return one ``FAIL`` line per fragment the built *site* does not show on its page."""
    out: list[str] = []
    for fragment, (page, sentence) in sorted(PAGES.items()):
        built = site / Path(page).with_suffix(".html")
        if not built.is_file():
            out.append(f"FAIL {built}: missing, so {fragment} cannot be shown")
        elif squashed(sentence) not in rendered(built.read_text(encoding="utf-8")):
            out.append(f"FAIL {built}: does not show {fragment} ({sentence[:50]}...)")
    return out


def main(argv: list[str] | None = None) -> int:
    """Check the site named on the command line; return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("site", type=Path, help="the built site, e.g. docs/_build/html")
    args = parser.parse_args(argv)
    if not (args.site / "index.html").is_file():
        print(f"FAIL {args.site}: no index.html; build the HTML first")
        return 1
    failures = findings(args.site)
    for line in failures:
        print(line)
    if failures:
        return 1
    print(f"fragments: OK ({len(PAGES)} fragments shown on their pages)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
