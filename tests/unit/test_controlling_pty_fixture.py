"""The controlling-pty spawner stops a program that is already gone without signalling the test run.

``ControllingPty.close`` signals the terminal's foreground group as well as
the program's, to reach a job a shell ran in a group of its own. Once the
session leader has exited, ``tcgetpgrp`` answers 0, and ``killpg(0)`` would
SIGKILL this process's own group: the pytest worker. Every group ``close``
signals is recorded, and only a safe one is forwarded, so a regression fails
the test instead of killing the run it is part of.
"""

import contextlib
import os
import re
import subprocess
from collections.abc import Callable

import pytest

from otto.utils import WaitTimeoutError, wait_for
from tests._fixtures import controlling_pty
from tests._fixtures.controlling_pty import spawn_on_controlling_pty
from tests._fixtures.interactive_shell import READY_TIMEOUT, SHELLS, interactive_shell


@pytest.fixture
def signalled(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The groups ``close`` signals; one that is not safe to signal is recorded and dropped."""
    groups: list[int] = []
    forward = controlling_pty.signal_group

    def record(pgid: int, *args: object) -> None:
        groups.append(pgid)
        if pgid > 0 and pgid != os.getpgrp():
            forward(pgid, *args)

    monkeypatch.setattr(controlling_pty, "signal_group", record)
    return groups


def _all_safe(groups: list[int]) -> bool:
    return all(pgid > 0 and pgid != os.getpgrp() for pgid in groups)


def test_closing_a_pty_whose_program_exited_unreaped_spares_the_caller(signalled: list[int]):
    """The leader exited and is not reaped yet: the foreground group reads 0, and close skips it."""
    terminal = spawn_on_controlling_pty(["sh", "-c", "exit 0"], env=dict(os.environ))
    os.waitid(os.P_PID, terminal.proc.pid, os.WEXITED | os.WNOWAIT)  # exited, still a zombie
    assert terminal.foreground_group() == 0, "the hazard this test exists for is not reproduced"
    terminal.close()
    assert terminal.proc.returncode == 0
    assert _all_safe(signalled), signalled


def test_an_interactive_shell_that_exits_is_stopped_cleanly(signalled: list[int]):
    """A tail that runs ``exit`` ends the shell; leaving the context reaps it and nothing else."""
    with interactive_shell("sh") as shell:
        shell.send("exit\n")
        wait_for(
            lambda: shell.terminal.foreground_group() == 0,
            5,
            interval=0.01,
            on_timeout="the shell never exited",
        )
    assert shell.terminal.proc.returncode == 0
    assert _all_safe(signalled), signalled


def _unreapable(
    monkeypatch: pytest.MonkeyPatch,
) -> "tuple[controlling_pty.ControllingPty, Callable[..., int]]":
    """A pty whose program ``close`` cannot reap in time, and the real reap for the test's end."""
    terminal = spawn_on_controlling_pty(["sh", "-c", "exit 0"], env=dict(os.environ))
    os.waitid(os.P_PID, terminal.proc.pid, os.WEXITED | os.WNOWAIT)  # exited, so not killed
    reap = terminal.proc.wait

    def never(timeout: "float | None" = None) -> int:
        raise subprocess.TimeoutExpired(terminal.proc.args, timeout or 0)

    monkeypatch.setattr(terminal.proc, "wait", never)
    return terminal, reap


def test_a_reap_timeout_is_raised_when_nothing_else_is_failing(monkeypatch: pytest.MonkeyPatch):
    """With no exception in flight, a program ``close`` cannot reap is an error of its own."""
    terminal, reap = _unreapable(monkeypatch)
    with pytest.raises(subprocess.TimeoutExpired):
        terminal.close()
    assert reap(timeout=5) == 0


def test_a_reap_timeout_never_masks_the_tests_own_failure(monkeypatch: pytest.MonkeyPatch):
    """Closed while a failure propagates, ``close`` lets that failure through, not its timeout."""
    terminal, reap = _unreapable(monkeypatch)
    with pytest.raises(AssertionError, match="the test's own failure"):
        _fail_inside(terminal)
    assert reap(timeout=5) == 0


def _fail_inside(terminal: "controlling_pty.ControllingPty") -> None:
    """Fail the way a test does, inside a context manager whose exit closes *terminal*."""
    with contextlib.closing(terminal):
        raise AssertionError("the test's own failure")


@pytest.mark.parametrize("name", [name for name, _ in SHELLS])
def test_a_typed_line_is_over_only_when_the_shell_prompts_again(name: str):
    """A line's answer and the prompt after it are two writes; a caller goes on after both (#1343).

    The line prints its answer and then takes a moment more, as a handshake's
    last statements do on a loaded machine. Were the line taken as over at its
    answer, the prompt would arrive later and lead what the next command
    printed: with echo off, on the same line as that command's output.
    """
    with interactive_shell(name, setup="stty -echo") as shell:
        shell.type_line('echo ANSWER_"1"; sleep 0.3\n', re.compile(r"ANSWER_1\r*\n"), READY_TIMEOUT)
        printed = shell.run("echo next")
    assert not printed.startswith("$ "), f"{name}: the prompt leads the next output: {printed!r}"
    assert "\nnext\r" in printed or printed.startswith("next"), f"{name}: {printed!r}"


@pytest.mark.parametrize("name", [name for name, _ in SHELLS if name == "zsh"])
def test_a_zsh_started_inside_the_shell_reads_no_startup_file(name: str, tmp_path):
    """A zsh the shell starts reads what ``zsh -f`` reads, so it eats no typeahead (#1442).

    A work shell's start line starts a plain ``zsh``, and the cut sweep types
    the entry proof behind it at once. A zsh reading its startup files can
    read keys from the terminal first: the new-user menu when ``HOME`` holds
    no startup file, and Ubuntu's global zshrc's ``compinit``, which asks
    whether to ignore insecure directories when a directory on ``fpath`` is
    group or world writable (GitHub's runner image makes ``/usr/share``
    world writable). Each reads one key, the head of the line typed ahead.
    Here ``fpath`` leads with such a directory, and the line typed ahead must
    run from its first byte.
    """
    insecure = tmp_path / "fpath"
    insecure.mkdir()
    insecure.chmod(0o777)
    fpath = subprocess.run(
        ["zsh", "-fc", "print -rn -- ${(j.:.)fpath}"], capture_output=True, text=True, check=True
    ).stdout
    with interactive_shell(name, env={"FPATH": f"{insecure}:{fpath}"}) as shell:
        shell.send("zsh -i\n")
        shell.send("echo X$((6*7))Y\n")
        out = shell.wait_for_output(re.compile(r"X42Y\r*\n"), READY_TIMEOUT)
    assert "zsh-newuser-install" not in out, f"{name}: {out[-300:]!r}"
    assert "compinit" not in out, f"{name}: {out[-300:]!r}"


def test_closing_stops_every_process_the_terminal_ran_before_its_caller_goes_on(tmp_path):
    """A job outside the foreground group is stopped too, so nothing writes after close.

    A console session's close types the work shell's ``exit`` and waits for
    no reply; the work shell, no longer in the foreground, writes its history
    into the shell's ``HOME`` while the caller removes that directory
    (``Directory not empty``). Here a background job, in a group of its own
    that is neither the program's nor the foreground's, is about to write a
    file when the terminal is closed: once ``close`` returns, it never does.
    """
    late = tmp_path / "late"
    with interactive_shell("bash") as shell:
        shell.run(f"{{ (sleep 0.5; : > {late}) & }}")
    with pytest.raises(WaitTimeoutError):
        wait_for(late.exists, 1.5, interval=0.05, on_timeout="the job never wrote")
