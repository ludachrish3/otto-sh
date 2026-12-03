"""The CLI docs keep two trees: the commands, and the topics behind them (#1483).

CLI Reference (``cli/index.md``) lists the commands directly, and each command's
``index.md`` lists its subcommands, so a reader looking for a command sees only
commands there. Every other page under ``docs/cli/``, the rules and walkthroughs,
sits in ``cli/topics.md``, grouped under a caption per command.
"""

import re
from pathlib import Path

from tests._fixtures.paths import CHECKOUT_ROOT

DOCS = CHECKOUT_ROOT / "docs"
CLI = DOCS / "cli"
_TOCTREE = re.compile(r"```\{toctree\}\n((?::[^\n]*\n)*)\n((?:[\w./-]+\n)+)```")


def _blocks(page: Path) -> list[tuple[str, list[Path]]]:
    """Each toctree on ``page``: its option lines, and its entries as paths."""
    text = page.read_text()
    assert ":::{toctree}" not in text, f"{page}: write the toctree as a backtick fence"
    blocks = _TOCTREE.findall(text)
    # A block this pattern cannot read (a `Title <target>` entry, a missing
    # blank line) would otherwise drop out and let every check pass unread.
    assert len(blocks) == text.count("```{toctree}"), f"{page}: a toctree this test cannot read"
    return [
        (options, [(page.parent / f"{entry}.md").resolve() for entry in body.split()])
        for options, body in blocks
    ]


def _entries(page: Path) -> list[Path]:
    return [entry for _, entries in _blocks(page) for entry in entries]


def _is_command(page: Path) -> bool:
    """A command page's title names the command: ``# otto cov get``.

    So a topic page's title never starts ``otto ``: "Running otto in CI", not
    "otto in CI".
    A page the docs build renders (``known-good.md``) is not in a checkout, and
    no rendered page is a command page.
    """
    if not page.exists():
        ignored = (CHECKOUT_ROOT / ".gitignore").read_text().split()
        assert page.relative_to(CHECKOUT_ROOT).as_posix() in ignored, f"{page} is missing"
        return False
    title = next(line for line in page.read_text().splitlines() if line.startswith("# "))
    return title.startswith("# otto ")


def _command_indexes() -> list[Path]:
    return [CLI / "index.md", *sorted(CLI.glob("*/index.md"))]


def test_the_command_tree_lists_only_command_pages() -> None:
    strays = [
        f"{index.relative_to(CLI)} -> {entry.relative_to(CLI)}"
        for index in _command_indexes()
        for entry in _entries(index)
        if not _is_command(entry)
    ]
    assert strays == [], "a topic page sits in the command tree; list it in cli/topics.md"


def test_cli_reference_shows_only_the_commands_beneath_it() -> None:
    """The sidebar shows a page's sections and toctree captions as levels under it."""
    page = (CLI / "index.md").read_text()
    sections = [line for line in page.splitlines() if line.startswith("## ")]
    assert sections == [], "a section on CLI Reference belongs on its own page under CLI topics"
    toctrees = [options for options, _ in _blocks(CLI / "index.md")]
    assert toctrees == [":hidden:\n"], "CLI Reference takes one hidden toctree with no caption"


def test_no_topic_page_lists_pages_of_its_own() -> None:
    """A toctree on a topic page would add a third level under CLI topics."""
    nested = [
        str(page.relative_to(CLI))
        for page in CLI.rglob("*.md")
        if page not in {CLI / "index.md", CLI / "topics.md"}
        and not _is_command(page)
        and "```{toctree}" in page.read_text()
    ]
    assert nested == [], "list these pages in cli/topics.md instead"


def test_every_topic_page_sits_in_cli_topics_and_no_command_does() -> None:
    assert "cli/topics" in (DOCS / "index.rst").read_text().split(), "cli/topics left the nav"
    assert sorted(CLI.glob("*/topics.md")) == [], "use a caption in cli/topics.md"
    listed = _entries(CLI / "topics.md")
    assert len(listed) == len(set(listed)), "cli/topics.md lists a page twice"
    hubs = {(CLI / "index.md").resolve(), (CLI / "topics.md").resolve()}
    topics = {page.resolve() for page in CLI.rglob("*.md") if not _is_command(page)} - hubs
    missing = sorted(str(page.relative_to(CLI)) for page in topics - set(listed))
    assert missing == [], "a topic page cli/topics.md does not list"
    commands = [str(entry.relative_to(CLI)) for entry in listed if _is_command(entry)]
    assert commands == [], "a command page sits in the topics tree"
