"""The parse-or-skip rule tree-wide guards share (``tests/_fixtures/source_scan.py``).

A ``False`` must be final: each case below is a source that does use or call
the name, spelled a way a plain search for the obvious text would miss.
"""

import ast
import time

import pytest

from tests._fixtures.source_scan import calls_any, spells_any

_WIDE_T = chr(0xFF54)
"""A fullwidth ``t``: NFKC reads it as ``t``, so an identifier spelled with it is the same name."""


def _identifiers(text: str) -> "set[str]":
    names: set[str] = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
    return names


@pytest.mark.parametrize(
    "text",
    [
        "x = target\n",
        "y = a.target\n",
        f"x = {_WIDE_T}arget\n",
    ],
    ids=["name", "attribute", "nfkc"],
)
def test_a_source_that_uses_the_name_is_never_skipped(text):
    assert "target" in _identifiers(text)
    assert spells_any(text, ["other", "target"])


def test_a_source_that_never_spells_the_name_is_skipped():
    assert not spells_any("x = 1\n", ["target"])


@pytest.mark.parametrize(
    "text",
    [
        "target(1)\n",
        "a.target(1)\n",
        "target (1)\n",
        "(target)(1)\n",
        "target \\\n(1)\n",
        "(target  # a comment\n)(1)\n",
        f"{_WIDE_T}arget(1)\n",
    ],
    ids=["bare", "attribute", "space", "parenthesised", "continuation", "comment", "nfkc"],
)
def test_a_source_that_calls_the_name_is_never_skipped(text):
    calls = [node for node in ast.walk(ast.parse(text)) if isinstance(node, ast.Call)]
    assert any(ast.unparse(call.func).strip("()").split(".")[-1] == "target" for call in calls)
    assert calls_any(text, ["target"])


@pytest.mark.parametrize(
    "text",
    ["x = target\n", "targets(1)\n", "my_target(1)\n", "# target(1) is gone\nx = 1\n"],
    ids=["no-call", "longer-name", "suffix", "comment-only"],
)
def test_a_source_that_calls_no_such_name_is_skipped_or_left_to_the_scan(text):
    """A word that is not the call is skipped; one in a comment is the scan's to reject."""
    calls = [node for node in ast.walk(ast.parse(text)) if isinstance(node, ast.Call)]
    assert not any(ast.unparse(call.func).split(".")[-1] == "target" for call in calls)
    assert calls_any(text, ["target"]) is text.startswith("#")


def test_a_long_line_of_comment_marks_is_scanned_in_linear_time():
    """A comment runs to its line's end, so ``# # # ...`` after a name cannot backtrack.

    A comment that may end at any ``#`` splits such a line in exponentially
    many ways, each tried before the scan says no call: 18 marks took 17 s of CPU.
    """
    started = time.process_time()
    assert not calls_any("given" + "# " * 18, ["given"])
    assert time.process_time() - started < 1.0
