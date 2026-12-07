"""Each agent-skill fragment is the text of exactly one docs page, included there.

The rules the agent skills carry (``docs/examples/agent-skills/fragments``)
are not copies: each fragment is moved out of the page that teaches it, and
the page includes it back, so the page and the skill read one text. After
``make docs`` the built page must show the fragment, which proves the include
renders rather than only resolving.
"""

import html
import re
from pathlib import Path

import pytest

from scripts.docs_tree import docs_sources
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

DOCS = CHECKOUT_ROOT / "docs"
FRAGMENTS = DOCS / "examples" / "agent-skills" / "fragments"
HTML = DOCS / "_build" / "html"

# fragment -> (the page that includes it, the fragment's first sentence as rendered text)
PAGES = {
    "ottopath.md": (
        "overview.md",
        (
            "OTTOPATH lists the project roots otto loads, separated by the OS path "
            "separator (: on Linux and macOS, ; on Windows), like PATH."
        ),
    ),
    "settings-fields.md": (
        "configuration/settings.md",
        "List of Python package directories to add to sys.path at startup.",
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

INCLUDE = re.compile(r"^\s*(?:`{3,}|:{3,})\{include\}\s+(\S+)", re.MULTILINE)


def _plain(text: str) -> str:
    """*text* without Markdown emphasis or code marks, whitespace collapsed."""
    return " ".join(re.sub(r"\*\*|`", "", text).split())


def _squashed(text: str) -> str:
    """*text* with every space removed, so markup's spacing cannot hide a match."""
    return "".join(text.split())


def _rendered(page: Path) -> str:
    """The visible text of the built HTML *page*, quotes un-smartened, squashed."""
    text = html.unescape(re.sub(r"<[^>]+>", "", page.read_text(encoding="utf-8")))
    return _squashed(text.replace("\u2019", "'").replace("\u2018", "'"))


def _includers() -> dict[Path, list[Path]]:
    """Map each file a docs page ``{include}``-s to the pages that include it."""
    found: dict[Path, list[Path]] = {}
    for page in docs_sources(DOCS, suffixes=(".md",)):
        for target in INCLUDE.findall(page.read_text(encoding="utf-8")):
            found.setdefault((page.parent / target).resolve(), []).append(page)
    return found


def test_the_fragments_are_exactly_the_named_ones() -> None:
    assert sorted(p.name for p in FRAGMENTS.iterdir()) == sorted(PAGES)


@pytest.mark.parametrize("fragment", sorted(PAGES))
def test_one_page_includes_each_fragment(fragment: str) -> None:
    page, _ = PAGES[fragment]
    includers = _includers().get((FRAGMENTS / fragment).resolve(), [])
    assert [p.relative_to(DOCS).as_posix() for p in includers] == [page]


@pytest.mark.parametrize("fragment", sorted(PAGES))
def test_the_first_sentence_is_the_fragments_own(fragment: str) -> None:
    _, sentence = PAGES[fragment]
    assert sentence in _plain((FRAGMENTS / fragment).read_text(encoding="utf-8"))


@pytest.mark.skipif(not HTML.is_dir(), reason="docs/_build/html is absent; run make docs")
@pytest.mark.parametrize("fragment", sorted(PAGES))
def test_the_built_page_shows_the_fragment(fragment: str) -> None:
    page, sentence = PAGES[fragment]
    built = HTML / Path(page).with_suffix(".html")
    assert _squashed(sentence) in _rendered(built), f"{built} does not show {fragment}"
