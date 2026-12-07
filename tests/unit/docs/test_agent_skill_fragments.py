"""Each agent-skill fragment is the text of exactly one docs page, included there.

The rules the agent skills carry (``docs/examples/agent-skills/fragments``)
are not copies: each fragment is moved out of the page that teaches it, and
the page includes it back, so the page and the skill read one text. That the
built page shows the fragment (the include renders, not only resolves) is
checked where the site exists: ``make docs-html`` runs
``scripts/check_docs_fragments.py``, tested here against a site in tmp_path.
"""

import re
from pathlib import Path

import pytest

from scripts.check_docs_fragments import PAGES, findings, main
from scripts.docs_tree import docs_sources
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

DOCS = CHECKOUT_ROOT / "docs"
FRAGMENTS = DOCS / "examples" / "agent-skills" / "fragments"

INCLUDE = re.compile(r"^\s*(?:`{3,}|:{3,})\{include\}\s+(\S+)", re.MULTILINE)


def _plain(text: str) -> str:
    """*text* without Markdown emphasis or code marks, whitespace collapsed."""
    return " ".join(re.sub(r"\*\*|`", "", text).split())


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


def _site(tmp_path: Path, *, missing: str | None = None) -> Path:
    """A built site in *tmp_path* whose pages show every fragment but *missing*'s."""
    (tmp_path / "index.html").write_text("<p>home</p>", encoding="utf-8")
    for fragment, (page, sentence) in PAGES.items():
        built = tmp_path / Path(page).with_suffix(".html")
        built.parent.mkdir(parents=True, exist_ok=True)
        body = "<p>other text</p>" if fragment == missing else f"<p><em>{sentence}</em></p>"
        built.write_text(body, encoding="utf-8")
    return tmp_path


def test_a_site_showing_every_fragment_passes(tmp_path: Path, capsys) -> None:
    assert findings(_site(tmp_path)) == []
    assert main([str(tmp_path)]) == 0
    assert "fragments: OK" in capsys.readouterr().out


@pytest.mark.parametrize("fragment", sorted(PAGES))
def test_a_page_not_showing_its_fragment_fails(tmp_path: Path, fragment: str) -> None:
    [line] = findings(_site(tmp_path, missing=fragment))
    assert line.startswith("FAIL ")
    assert fragment in line


def test_a_missing_page_fails(tmp_path: Path) -> None:
    fragment = min(PAGES)
    site = _site(tmp_path)
    (site / Path(PAGES[fragment][0]).with_suffix(".html")).unlink()
    [line] = findings(site)
    assert line.startswith("FAIL ")
    assert "missing" in line
    assert fragment in line


def test_a_site_with_no_build_is_refused(tmp_path: Path, capsys) -> None:
    assert main([str(tmp_path)]) == 1
    assert "build the HTML first" in capsys.readouterr().out


def test_both_docs_builds_run_the_check() -> None:
    makefile = (CHECKOUT_ROOT / "Makefile").read_text(encoding="utf-8")
    rule = makefile[makefile.index("\ndocs-html:") :].split("\n\n", 1)[0]
    assert "scripts/check_docs_fragments.py docs/_build/html" in rule
    noxfile = (CHECKOUT_ROOT / "noxfile.py").read_text(encoding="utf-8")
    session = noxfile[noxfile.index("\ndef docs(") :].split("\n@", 1)[0]
    assert '"scripts/check_docs_fragments.py", "docs/_build/html"' in session
