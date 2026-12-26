"""Run ``otto <argv>`` as a user's shell does: the console script, and a TAB.

:func:`otto_cli` is the fixture the CLI tests share for error-text assertions:
``entry()`` is where otto renders a failure, so a test that pins an ``error:``
line goes through it. ``tests/unit/cli/conftest.py`` provides it.
:func:`complete` asks otto's app for the words a bash TAB would get.
"""

import contextvars
import dataclasses
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import typer
from typer.testing import CliRunner

from otto.config.completion_cache import HOST_SUMMARY_DEADLINE_ENV_VAR
from otto.config.env import is_otto_env_var
from tests._fixtures.completion_deadline import GENEROUS_DEADLINE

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


def clear_ambient_otto_env(monkeypatch: pytest.MonkeyPatch, otto_home: Path) -> None:
    """Unset every ``OTTO_*`` variable, then put back the two the suite itself sets.

    The one home of "a run starts with no ambient otto environment", for every
    fixture that runs otto in-process. ``tests/conftest.py`` points every test
    at a private ``OTTO_HOME`` (``_hermetic_otto_home_dir``), and a run without
    it reads and writes the real ``~/.otto``. It also gives every test a
    completion deadline that a loaded machine does not miss
    (``_generous_completion_deadline``).
    """
    for key in list(os.environ):
        if is_otto_env_var(key):
            monkeypatch.delenv(key)
    monkeypatch.setenv("OTTO_HOME", str(otto_home))
    monkeypatch.setenv(HOST_SUMMARY_DEADLINE_ENV_VAR, GENEROUS_DEADLINE)


@pytest.fixture
def otto_cli(monkeypatch, tmp_path, _hermetic_otto_home_dir) -> "Callable[..., CliRun]":
    """``otto_cli(argv, **env)``: run ``otto <argv>`` through the console-script ``entry()``.

    The ``OTTO_*`` environment is :func:`clear_ambient_otto_env`'s, with
    ``OTTO_XDIR`` pointing into *tmp_path*, and ``COLUMNS`` is 200.
    *env* is set for that one run (``None`` unsets).
    Each run starts in a fresh ``contextvars.Context``, as a new process
    does: nothing a test or an earlier run set in a context variable is seen.
    """
    clear_ambient_otto_env(monkeypatch, _hermetic_otto_home_dir)
    monkeypatch.setenv("OTTO_XDIR", str(tmp_path / "xdir"))
    monkeypatch.setenv("COLUMNS", "200")

    def run(argv: "list[str]", **env: "str | None") -> CliRun:
        out = run_entry(monkeypatch, argv, env=env)
        if out.exception is not None and not isinstance(out.exception, SystemExit):
            raise out.exception
        return CliRun(code=out.exit_code, stdout=out.stdout, stderr=out.stderr)

    return run


# Far longer than a drain ever takes: it only ends a run whose sink is stuck,
# so a loaded machine cannot turn a slow listener into an incomplete capture.
_DRAIN_LIMIT_SECONDS = 60.0


def in_shell_order(monkeypatch: Any, body: "Callable[[], object]") -> None:
    """Run *body* inside a ``CliRunner`` capture so the capture reads as a terminal would.

    Call it from the command the runner invokes, where ``sys.stdout`` and
    ``sys.stderr`` are the runner's capture. The one home of that decision,
    for every helper that runs otto in-process and hands back what it printed.

    In a shell the stream proxies queue what a command prints behind the log
    records produced before it, so the terminal shows both in order. They
    queue only for the process's own streams, and a runner's capture is not
    one: left alone they write a command's output straight to it, and a log
    line the listener thread has not yet written lands after output printed
    later. So the capture is named as the process stream, read when the
    proxies are installed. A process's exit stops otto's log listener, which
    writes everything queued first; the capture ends before any exit, so the
    queue is drained before *body*'s result, or what it raised, reaches the
    runner. A drain that gives up fails the test: the capture is incomplete.
    """
    from otto.logger import management

    monkeypatch.setattr(
        management,
        "_process_streams",
        lambda: management._ProcessStreams(
            stdout=management._peel(sys.stdout),
            stderr=management._peel(sys.stderr),
        ),
    )
    try:
        body()
    finally:
        drained = management.drain_log_queue(_DRAIN_LIMIT_SECONDS)
        # A command leaves through SystemExit even when it succeeds, so the
        # check cannot wait for a normal return. Any other exception is the
        # failure the test should see, and is left alone.
        leaving = sys.exc_info()[1]
        if not drained and (leaving is None or isinstance(leaving, SystemExit)):
            raise AssertionError("otto's log queue was not written out before the capture ended")


def run_entry(
    monkeypatch: Any,
    argv: "list[str]",
    *,
    env: "Mapping[str, str | None] | None" = None,
) -> "Result":
    """Run ``otto <argv>`` through the console script's ``entry()``; return the runner's result.

    The one console-entry runner, for :func:`otto_cli` and every test that
    needs the runner's whole result (its ``exception`` too). ``sys.argv`` is
    set as the console script sees it, the run starts in a fresh
    ``contextvars.Context`` as a new process does, *env* is that one run's
    environment (``None`` unsets a variable). The capture reads as a terminal
    would (:func:`in_shell_order`).
    """
    wrapper = typer.Typer()

    @wrapper.command()
    def otto_entry() -> None:
        from otto.cli.main import entry

        in_shell_order(monkeypatch, entry)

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
