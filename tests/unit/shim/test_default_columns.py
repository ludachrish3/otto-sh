"""The shim's ``COLUMNS`` default: the policy, and the wrapper that reads the descriptors (#785).

``_default_columns`` is the pure rule (spec D1, steps 1-5); ``_apply_columns_default``
is the one place that probes fds 0, 1 and 2 and writes the answer into the
environment. The root conftest's ``COLUMNS`` guard puts the variable back after
every test, so a wrapper test leaks nothing.
"""

import os
import re
import subprocess
import sys

import pytest

from otto._shim import (
    NON_TTY_COLUMNS,
    NON_TTY_LINES,
    _apply_columns_default,
    _default_columns,
    _default_lines,
)
from tests._fixtures.terminals import fake_terminals

_STDOUT_TTY = (120, None)
_OTHER_TTY_ONLY = (None, 100)
_NO_TTY = (None, None)
_ZERO_STDOUT_100_STDERR = (None, 100)
"""A 0x0 stdout is not a usable terminal, so it reaches the policy as no stdout terminal."""

_UNUSABLE = ["0", "²", "\uff11\uff12\uff10", " 120"]  # the third is full-width 120

_CASES = [
    # COLUMNS absent
    (None, _STDOUT_TTY, None),
    (None, _OTHER_TTY_ONLY, "100"),
    (None, _NO_TTY, "200"),
    (None, _ZERO_STDOUT_100_STDERR, "100"),
    # a usable COLUMNS is retained, whatever the descriptors
    ("150", _STDOUT_TTY, "150"),
    ("150", _OTHER_TTY_ONLY, "150"),
    ("150", _NO_TTY, "150"),
    ("150", _ZERO_STDOUT_100_STDERR, "150"),
] + [
    # an unusable one is dropped on every configuration, then the descriptor rules apply
    row
    for value in _UNUSABLE
    for row in (
        (value, _STDOUT_TTY, None),
        (value, _OTHER_TTY_ONLY, "100"),
        (value, _NO_TTY, "200"),
        (value, _ZERO_STDOUT_100_STDERR, "100"),
    )
]


@pytest.mark.parametrize(("columns", "descriptors", "expected"), _CASES)
def test_the_columns_policy(columns, descriptors, expected) -> None:
    environ = {} if columns is None else {"COLUMNS": columns}
    stdout_columns, other_columns = descriptors
    assert _default_columns(environ, stdout_columns, other_columns) == expected


def test_the_no_terminal_width_is_200() -> None:
    assert NON_TTY_COLUMNS == 200


@pytest.mark.parametrize(
    ("columns", "sizes", "expected"),
    [
        (None, {1: None, 2: (100, 30)}, "100"),
        (None, {}, "200"),
        (None, {1: (120, 30)}, None),
        ("0", {1: (120, 30)}, None),
    ],
    ids=["zero-stdout-100-stderr", "no-terminal", "stdout-tty", "unusable-dropped-on-a-tty"],
)
def test_the_wrapper_sets_or_pops_columns(monkeypatch, columns, sizes, expected) -> None:
    if columns is None:
        monkeypatch.delenv("COLUMNS", raising=False)
    else:
        monkeypatch.setenv("COLUMNS", columns)
    fake_terminals(monkeypatch, sizes)
    _apply_columns_default()
    assert os.environ.get("COLUMNS") == expected


# ── LINES: the height that lets a forced dumb terminal honour COLUMNS (#1746) ──
#
# Under a forced terminal (FORCE_COLOR, or Typer's GITHUB_ACTIONS / PY_COLORS)
# with TERM=dumb, Rich's Console.size returns 80x25 unless BOTH COLUMNS and
# LINES were numbers at construction. So wherever the shim's COLUMNS is the
# width (stdout is not a terminal), it gives LINES too.

_FORCING_VARS = {"FORCE_COLOR", "GITHUB_ACTIONS", "PY_COLORS", "TTY_COMPATIBLE"}

_LINES_CASES = [
    # Each row: LINES, then the stdout and the stdin-or-stderr heights, then the answer.
    (None, (40, None), None),
    (None, (None, 30), "30"),
    (None, (None, None), str(NON_TTY_LINES)),
    ("50", (40, None), None),
    ("50", (None, 30), "50"),
    ("50", (None, None), "50"),
    ("0", (None, None), str(NON_TTY_LINES)),
    ("0", (40, None), None),
]


@pytest.mark.parametrize(("lines", "descriptors", "expected"), _LINES_CASES)
def test_the_lines_policy(lines, descriptors, expected) -> None:
    environ = {} if lines is None else {"LINES": lines}
    stdout_lines, other_lines = descriptors
    assert _default_lines(environ, stdout_lines, other_lines) == expected


def test_the_no_terminal_height_is_richs_own_fallback() -> None:
    assert NON_TTY_LINES == 25


@pytest.mark.parametrize(
    ("sizes", "expected"),
    [({1: None, 2: (100, 30)}, "30"), ({}, "25"), ({1: (120, 30)}, None)],
    ids=["zero-stdout-30-stderr", "no-terminal", "stdout-tty"],
)
def test_the_wrapper_sets_lines_beside_columns(monkeypatch, sizes, expected) -> None:
    monkeypatch.delenv("COLUMNS", raising=False)
    monkeypatch.delenv("LINES", raising=False)
    fake_terminals(monkeypatch, sizes)
    _apply_columns_default()
    assert os.environ.get("LINES") == expected


@pytest.mark.parametrize(
    "forcing", [{"FORCE_COLOR": "1"}, {"GITHUB_ACTIONS": "true"}, {"PY_COLORS": "1"}]
)
def test_help_keeps_the_width_default_under_a_forced_dumb_terminal(forcing) -> None:
    """``otto --help`` piped in CI renders at the shim's width, not Rich's dumb 80 (#1746)."""
    env = {k: v for k, v in os.environ.items() if k not in {"COLUMNS", "LINES", *_FORCING_VARS}}
    done = subprocess.run(
        [sys.executable, "-m", "otto", "--help"],
        env={**env, "TERM": "dumb", **forcing},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    # The panels' top borders span Typer's help console; the banner above them
    # is otto's own console, which is not forced by GITHUB_ACTIONS or PY_COLORS.
    plain = re.sub(r"\x1b\[[0-9;]*m", "", done.stdout)
    borders = [line for line in plain.splitlines() if line.startswith("╭")]
    assert borders, done.stdout
    assert {len(line) for line in borders} == {NON_TTY_COLUMNS}
