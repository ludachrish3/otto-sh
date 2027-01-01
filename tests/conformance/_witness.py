"""Whether a process a contract's command started is still running: one observer, one cleanup.

The witness is DEF-WIT's (:mod:`tests._fixtures.witness_shell`): the stimulus
writes ``<pid> <starttime>`` to :attr:`Witness.path`, and the observer judges
that identity, so a reused pid never reads as the recorded process.

:func:`witness` chooses the observer ONCE, at entry, from where the cell's
host runs its commands:

* a hermetic cell (:data:`~tests.conformance._cells.RUNNER_LOCAL_KINDS`) runs
  them on the runner, so the hermetic helpers read the runner's ``/proc``
  (:func:`~tests._fixtures.witness_shell.observe`,
  :func:`~tests._fixtures.witness_shell.clean`);
* a bed cell on ``ssh`` or ``telnet`` opens ONE second host with
  :func:`~tests.conformance._entry.opened` for the context's life and runs the
  vocabulary's ``process_state_template`` through its ``run``, so the read
  never shares the session under test;
* a bed cell on ``console`` runs it through *host*'s own ``run``: the line
  takes one client, and a timeout's stop is inline, so the session is
  recovered by the time the timed-out call returns.

The cleanup goes through the same observer at exit, also on failure:
``witness_cleanup_template`` (or ``clean``) kills a running witness's process
and removes the file.
"""

import contextlib
import dataclasses
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Literal

from otto.host.host import BaseHost
from otto.utils import WaitTimeoutError, wait_for_async
from tests._fixtures import witness_shell
from tests.conformance._cells import RUNNER_LOCAL_KINDS
from tests.conformance._entry import issue, on_console, opened
from tests.conformance._framing import clean_labelled
from tests.conformance._owned_files import name_what_is_left, opened_apart, unrecovered
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._vocabulary import Vocabulary

logger = logging.getLogger(__name__)

_START_WAIT_S = 5.0
"""How long :meth:`Witness.state` waits for a stimulus to write its witness."""


@dataclasses.dataclass(frozen=True)
class Witness:
    """One witness file on the cell's host, and the one way to read it."""

    path: str
    """``/tmp/otto-cf-<purpose>-<uuid4 hex>`` on the host that runs the command."""

    label: str
    """The cell the witness is on, named in every failure."""

    _observe: "Callable[[], Awaitable[str]]"

    async def state(self) -> Literal["running", "stopped"]:
        """The witnessed process's state; raises for a missing witness or a failed observation.

        Waits up to :data:`_START_WAIT_S` for the witness to be written, so a
        background stimulus that has not written yet does not read as
        missing. Neither failure is ever reported as ``"stopped"``.
        """
        seen = witness_shell.NO_WITNESS

        async def written() -> bool:
            nonlocal seen
            seen = await self._observe()
            return seen != witness_shell.NO_WITNESS

        try:
            await wait_for_async(written, _START_WAIT_S, on_timeout="no witness")
        except WaitTimeoutError:
            raise AssertionError(
                f"no start witness: {self.label}: nothing was written to {self.path} "
                f"in {_START_WAIT_S}s"
            ) from None
        if seen == witness_shell.RUNNING:
            return "running"
        if seen == witness_shell.STOPPED:
            return "stopped"
        raise AssertionError(f"observation failed: {self.label}: {self.path} answered {seen!r}")


def _answer(value: str) -> str:
    """The one answer a remote observer printed (an executable's inode included), or the
    whole value when it is not one."""
    said = value.strip()
    found = witness_shell.ANSWER_PATTERN.fullmatch(said)
    if found:
        return found.group(0)
    return said if said.isdigit() else value


async def _run_template(runner: BaseHost, template: str, path: str) -> str:
    """Run a ``{path}`` witness *template* through *runner*'s ``run``; its answer."""
    command = template.format(path=path)
    answered = clean_labelled((await runner.run(command)).only, "the witness observer", command)
    return _answer(answered.output)


@contextlib.asynccontextmanager
async def _remote_runner(resolved: ResolvedCell, host: BaseHost) -> "AsyncIterator[BaseHost]":
    """The host the remote observer runs on: *host* on a console, else one second host."""
    if on_console(resolved):
        yield host
        return
    async with opened(resolved) as second:
        yield second


@contextlib.asynccontextmanager
async def _cleaned_up(cleanup: "Callable[[], Awaitable[None]]", path: str) -> "AsyncIterator[None]":
    """Run *cleanup* after the body; a cleanup error never replaces the body's own failure.

    When the body raised, a failing cleanup is logged and the body's error
    propagates; when the body succeeded, the cleanup's error is raised.
    """
    try:
        yield
    except BaseException:
        try:
            await cleanup()
        except Exception:
            logger.exception("witness cleanup of %s failed after the body failed", path)
        raise
    await cleanup()


def scratch_file(purpose: str) -> str:
    """A path no other test invocation names: ``/tmp/otto-cf-<purpose>-<uuid4 hex>``.

    On the host that runs the cell's commands; the one spelling of a
    contract's scratch file on a device.
    """
    return f"/tmp/otto-cf-{purpose}-{uuid.uuid4().hex}"


@contextlib.asynccontextmanager
async def witness(
    resolved: ResolvedCell, host: BaseHost, *, purpose: str = "timeout"
) -> "AsyncIterator[Witness]":
    """One witness on *resolved*'s host, observed and cleaned up by the one observer it picks."""
    path = scratch_file(purpose)
    if resolved.kind in RUNNER_LOCAL_KINDS:

        async def observe_here() -> str:
            return witness_shell.observe(path)

        async def clean_here() -> None:
            witness_shell.clean(path)

        async with _cleaned_up(clean_here, path):
            yield Witness(path, cell_label(resolved), observe_here)
        return

    _observer(resolved)
    async with (
        _remote_runner(resolved, host) as runner,
        witness_through(resolved, runner, path=path) as remote,
    ):
        yield remote


def _observer(resolved: ResolvedCell) -> "tuple[str, str]":
    """*resolved*'s observer and cleanup templates.

    Raises:
        RuntimeError: its vocabulary has none, so no contract on it may start a witness.
    """
    words = resolved.vocabulary
    state, cleanup = words.process_state_template, words.witness_cleanup_template
    if state is None or cleanup is None:
        raise RuntimeError(
            f"{cell_label(resolved)}: its vocabulary has no witness observer, so no "
            f"contract on it may start a witnessed process"
        )
    return state, cleanup


@contextlib.asynccontextmanager
async def witness_through(
    resolved: ResolvedCell, runner: BaseHost, *, path: str, label: "str | None" = None
) -> "AsyncIterator[Witness]":
    """A witness at *path* on a bed cell's host, observed and cleaned up through *runner*'s
    ``run``: the cleanup is armed before the body, so a launch whose reply is lost is still
    stopped where its witness was written before the cleanup ran (the cleanup template says
    what is not covered), and it signals only the process the witness proves it recorded.

    Where *runner*'s session could not be left as found, the cleanup goes through a new
    connection (:func:`~tests.conformance._owned_files.opened_apart`), and the error that stops
    the item names the process where that fails. A failure begins with *label*, the cell's own
    name by default."""
    state, cleanup = _observer(resolved)
    named = label or cell_label(resolved)

    async def observe_remote() -> str:
        return await _run_template(runner, state, path)

    async def clean_remote() -> None:
        if unrecovered(runner) is None:
            await _run_template(runner, cleanup, path)
            return
        try:
            async with opened_apart(resolved) as apart:
                await _run_template(apart, cleanup, path)
        except Exception as failed:
            left = f"{named}: {path} may still be there, and its process may still run: {failed!r}"
            name_what_is_left(runner, None, [left])
            raise

    async with _cleaned_up(clean_remote, path):
        yield Witness(path, named, observe_remote)


async def stop_witnessed(runner: BaseHost, w: Witness, *, exe_inode: "int | None" = None) -> None:
    """Stop *w*'s process through *runner*, signalling only the process the witness proves it
    recorded (and, where *exe_inode* is given, only while its executable is that inode, checked
    in the same command), and wait until it reads stopped; the witness file stays for the
    cleanup.

    Raises:
        AssertionError: the process still reads running.
    """
    command = witness_shell.witness_stop_template(w.path, exe_inode=exe_inode)
    clean_labelled((await runner.run(command)).only, "the witness's stop", command)

    async def gone() -> bool:
        return await w.state() == "stopped"

    try:
        await wait_for_async(gone, _START_WAIT_S, interval=0.2, on_timeout="still running")
    except WaitTimeoutError:
        raise AssertionError(
            f"{w.label}: {w.path}'s process still runs after it was stopped"
        ) from None


async def executable_inode(runner: BaseHost, w: Witness) -> "int | None":
    """The inode of *w*'s process's executable as *runner* reads ``/proc``, or ``None`` where
    the process does not run or cannot be read."""
    command = witness_shell.process_exe_template(w.path)
    answered = clean_labelled((await runner.run(command)).only, "the witness's executable", command)
    value = _answer(answered.output)
    return int(value) if value.isdigit() else None


async def finished_reads_stopped(resolved: ResolvedCell, host: BaseHost, w: Witness) -> bool:
    """Whether *w* reads stopped once a process that recorded itself in it has exited.

    The witness's own check that it can see a process gone: an observer
    that reads every process running fails it.
    """
    template = resolved.vocabulary.witness_finished_template
    assert template is not None, f"{cell_label(resolved)}: no finished witness command"
    finished = await issue(host, resolved, template.format(path=w.path))
    assert finished.is_ok, f"{cell_label(resolved)}: {finished.status!r} {finished.output!r}"
    return await w.state() == "stopped"


def fake_witnesses(words: Vocabulary) -> witness_shell.FakeWitnesses:
    """*words*' witness lines answered in memory: the one constructor every fake host calls."""
    return witness_shell.FakeWitnesses(
        long_running=words.pid_long_running_template,
        exec_long_running=words.exec_pid_long_running_template,
        running=words.witness_running_template,
        finished=words.witness_finished_template,
        observer=words.process_state_template,
        cleanup=words.witness_cleanup_template,
    )
