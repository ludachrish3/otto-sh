"""The use-cases page's "What is never reachable" list is the code's deny-list.

``docs/cli/docker/use-cases.md`` names every path a fact reference can never
read. The list is held to :data:`otto.host.lab_record.DENIED_PATHS` both ways:
every denied path is named on the page, and the page names no path as denied
that the constant lacks. The section is found by its anchor, never by line.
"""

import re

from otto.host.lab_record import DENIED_PATHS, under_denied_path
from tests._fixtures.paths import CHECKOUT_ROOT

PAGE = CHECKOUT_ROOT / "docs" / "cli" / "docker" / "use-cases.md"
ANCHOR = "(docker-fact-references-unreachable)=\n"
SPAN = re.compile(r"`([^`]+)`")


def _bullets() -> list[str]:
    """The section's list items, each joined onto one line."""
    text = PAGE.read_text()
    assert ANCHOR in text, "the section's anchor moved; update this test with it"
    section = text.split(ANCHOR, 1)[1]
    section = section.split("\n#", 1)[0]  # up to the next heading
    items = re.split(r"\n- ", "\n" + section.split("\n\n- ", 1)[-1].split("\n\n", 1)[0])
    return [" ".join(item.split()) for item in items if item.strip()]


def _denied_bullets() -> list[str]:
    """The bullets that name paths removed by path (the first names secrets removed by type)."""
    return [b for b in _bullets() if "password" not in b]


def test_every_denied_path_is_named_on_the_page():
    bullets = " ".join(_denied_bullets())
    spans = set(SPAN.findall(bullets))
    for pattern in DENIED_PATHS:
        if pattern.startswith("*"):
            leaf = pattern.split(".", 1)[1]
            assert f"the `{leaf}` table of every options table" in bullets, pattern
        else:
            assert pattern in spans, (pattern, sorted(spans))


def test_the_page_names_no_path_the_deny_list_lacks():
    for bullet in _denied_bullets():
        for span in SPAN.findall(bullet):
            if span == "extra":  # the leaf the every-options-table sentence names
                continue
            assert under_denied_path(tuple(span.split("."))), (
                f"{span!r} is on the page but not denied"
            )


def test_the_section_has_the_secret_bullet_and_the_path_bullets():
    bullets = _bullets()
    assert len(bullets) == 3, bullets
    assert "password" in bullets[0]
