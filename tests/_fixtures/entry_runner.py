"""Run ``otto <argv>`` as a user's shell does: the console script, and a TAB.

:func:`otto_cli` is the fixture the CLI tests share for error-text assertions:
``entry()`` is where otto renders a failure, so a test that pins an ``error:``
line goes through it. ``tests/unit/cli/conftest.py`` provides it.
:func:`complete` asks otto's app for the words a bash TAB would get.
"""

import contextvars
import dataclasses
import os
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

import pytest
import typer
from typer.testing import CliRunner

from otto.config.env import is_otto_env_var

if TYPE_CHECKING:
    from click.testing import Result


@dataclasses.dataclass(frozen=True)
class CliRun:
    """What one console-script run printed and how it ended."""

    code: int
    stdout: str
    stderr: str

    @property
    def text(self) -> str:
        """Everything printed, the terminal's wrapping undone."""
        return " ".join(line.strip() for line in (self.stdout + self.stderr).splitlines())


@pytest.fixture
def otto_cli(monkeypatch, tmp_path) -> "Callable[..., CliRun]":
    """``otto_cli(argv, **env)``: run ``otto <argv>`` through the console-script ``entry()``.

    Every ``OTTO_*`` variable is unset, ``OTTO_XDIR`` points into *tmp_path*
    and ``COLUMNS`` is 200. *env* is set for that one run (``None`` unsets).
    Each run starts in a fresh ``contextvars.Context``, as a new process
    does: nothing a test or an earlier run set in a context variable is seen.
    """
    for key in list(os.environ):
        if is_otto_env_var(key):
            monkeypatch.delenv(key)
    monkeypatch.setenv("OTTO_XDIR", str(tmp_path / "xdir"))
    monkeypatch.setenv("COLUMNS", "200")

    def run(argv: "list[str]", **env: "str | None") -> CliRun:
        out = run_entry(monkeypatch, argv, env=env)
        if out.exception is not None and not isinstance(out.exception, SystemExit):
            raise out.exception
        return CliRun(code=out.exit_code, stdout=out.stdout, stderr=out.stderr)

    return run


def run_entry(
    monkeypatch: Any,
    argv: "list[str]",
    *,
    env: "Mapping[str, str | None] | None" = None,
    cache_stale: bool = False,
) -> "Result":
    """Run ``otto <argv>`` through the console script's ``entry()``; return the runner's result.

    The one console-entry runner, for :func:`otto_cli` and every test that
    needs the runner's whole result (its ``exception`` too). ``sys.argv`` is
    set as the console script sees it, the run starts in a fresh
    ``contextvars.Context`` as a new process does, *env* is that one run's
    environment (``None`` unsets a variable), and *cache_stale* is
    ``entry()``'s own keyword. Otto's log queue is drained before the
    capture ends.
    """
    wrapper = typer.Typer()

    @wrapper.command()
    def otto_entry() -> None:
        from otto.cli.main import entry
        from otto.logger.management import drain_log_queue

        try:
            entry(cache_stale=cache_stale)
        finally:
            # A process's exit stops otto's log listener, which writes every
            # queued line first; the runner's capture ends before any exit, so
            # without this a line the listener thread had not yet written goes
            # to whatever sys.stdout is when it does.
            drain_log_queue()

    monkeypatch.setattr("sys.argv", ["otto", *argv])
    return contextvars.Context().run(CliRunner().invoke, wrapper, [], env=env or None)


def bash_tab(words: str) -> "dict[str, str]":
    """The variables bash sets for a TAB on the command line *words*.

    *words* is the line as typed (``"otto flash erase --"``); a trailing space
    completes a new word, so ``COMP_CWORD`` indexes the word after the last.
    The one home of that rule: every helper that derives ``COMP_CWORD`` from
    a typed line calls this.
    """
    cword = len(words.split()) - (0 if words.endswith(" ") else 1)
    return {"_OTTO_COMPLETE": "complete_bash", "COMP_WORDS": words, "COMP_CWORD": str(cword)}


def complete(words: str, env: "Mapping[str, str | None] | None" = None) -> "list[str]":
    """Return the words a bash TAB on the command line *words* gets from otto's app.

    *words* is the line as typed (:func:`bash_tab`). *env* is the environment
    of that one run. The completion must succeed: exit 0 and no exception but
    ``SystemExit``.
    """
    from otto.cli.main import app

    env = {**(env or {}), **bash_tab(words)}
    result = CliRunner().invoke(app, [], env=env, prog_name="otto")
    assert result.exit_code == 0, (result.output, result.exception)
    assert result.exception is None or isinstance(result.exception, SystemExit)
    return result.output.split()
