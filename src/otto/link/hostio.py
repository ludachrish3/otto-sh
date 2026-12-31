"""Host reads, privileged runs and the errors they raise for link work.

Reads go through :func:`~otto.host.errors.exec_or_unreachable` (no privilege needed);
mutations through :func:`~otto.host.errors.root_run_or_unreachable`. Every host
call passes ``timeout=IMPAIR_HOST_TIMEOUT`` and a down host is a loud,
host-named :class:`LinkHostUnreachableError`, never a skip.

What is for a container's network (:class:`~otto.link.target.NetworkTarget`) runs on
its docker host, inside that network and as root, a read too.
"""

import re
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from ..errors import OttoError
from ..host import daemon
from ..host.errors import UnsupportedOptionError, exec_or_unreachable, root_run_or_unreachable
from ..host.host import is_dry_run
from ..utils import WaitTimeoutError, wait_for_async
from .placement import LINK_SHOW_COMMAND, ensure_not_interrupted
from .target import NetworkTarget, enter, enters_network, sent_to, why_not_entered

if TYPE_CHECKING:
    from ..result import CommandResult
    from .host_slot import HostRepairReport

IMPAIR_HOST_TIMEOUT = 30.0
LISTING_TIMEOUT = 1.0
"""How long otto asks again for a listing that is interrupted each time (:func:`whole_listing`).

A listing takes milliseconds, so this is many tries. It is short because a rollback reads
several listings, with the timers paused, inside the time that a cancelled command gets. With
the last answer it also fits in what the longest run of a check charges any command
(:data:`~otto.check.sweep.COMMAND_ALLOWANCE_S`)."""
VERIFY_FAILED = "post-apply verify failed"
"""How every post-apply verify mismatch's :class:`LinkCommandFailedError` message begins.

The one outcome ``otto link check --live`` must tell apart from the other
command failures: it means otto could not read back the tree it just wrote.
"""


ON_CHANGE: ContextVar[Callable[[str, Any], None] | None] = ContextVar("on_change", default=None)
"""Called with each privileged command and its result. ``otto link check`` sets it, to show
what the calls that ``impair`` and ``repair`` make really sent."""


class LinkHostUnreachableError(OttoError, RuntimeError):
    """A placement host could not be reached, or never answered in time.

    Nothing was learned about the netdev's qdisc state — which is why
    ``list`` reports the link as unreachable and why the best-effort
    timer-cancel step is allowed to skip on it.
    """


class LinkCommandFailedError(OttoError, RuntimeError):
    """The host answered and the command failed (or the result was wrong).

    A reachable host whose ``tc``/``ps`` is broken, a mutation that did not
    take, a post-apply verify that observed the wrong shape. Distinct from
    :class:`LinkHostUnreachableError` because it is a real failure about a
    reachable host, never a scan the caller may quietly skip.

    Domain-named rather than reusing
    :class:`~otto.result.HostCommandError`: an ``except`` around
    ``impair_link`` should be able to mean "link work failed" without also
    catching every unrelated host command a future implementation runs.
    """


class HostRepairError(OttoError, RuntimeError):
    """The repair of a host's interfaces tried all there was to do, and not everything worked.

    The text is the report's, which also names what was cleared. When one
    failure is all there is to tell, that error is raised itself, and not this
    one. To catch a repair that failed in any way, catch the base they have in
    common, :class:`~otto.errors.OttoError`.
    """

    def __init__(self, report: "HostRepairReport") -> None:
        self.report = report
        super().__init__(str(report))


def text_of(e: BaseException) -> str:
    """Return the text of *e*, or its kind when it has none."""
    return str(e) or type(e).__name__


class ImpairmentRestoreError(OttoError, RuntimeError):
    """A block that impairs an interface has ended, and not everything is as it was before it.

    The text has one clause for each interface and way that is not: why, and what is
    there now if that is known, or else a command that shows it. It names one that
    clears it where otto has one. Somebody else may have changed the impairment inside the
    block, or putting it back failed, or it was put back and something old is still
    there. Or the earlier impairment could not be set safely: then the interface has
    neither that nor the one of the block. When an error is behind it, that is its
    ``__cause__``; of several, the first one in the order in which the interfaces were
    put back. A device of otto's that had to stay has none.

    It is raised only when the body of the block returned. When the body raised
    or was cancelled, or a cancellation came while the interface was put back, a
    warning has the same text.
    """


class LinkNotMeasuredError(OttoError, RuntimeError):
    """A device read was attempted under ``--dry-run``, where none may happen.

    A THIRD outcome, and neither of the two above: the host was not reached
    AND did not answer — it was never asked. ``--dry-run`` is documented as
    "Preview without running commands", so every answer this package gives
    under one has to come from lab data and the user's own arguments.

    ``exec_read`` raises this rather than letting ``BaseHost.exec``'s synthetic
    reply through, because that reply WAS ``Status.Skipped`` (``is_ok`` is
    ``True``) with the literal value ``"[DRY RUN] Command not executed"`` and
    this package PARSES it: the impairer saw ``"[DRY"`` as ``tokens[0]`` and
    reported the netdev CLEAN, ``parse_ip_addr`` yielded an EMPTY address table
    so the refusals that protected otto's own paths could not match, and ``impair_link``'s
    post-apply verify compared one fabrication against another. A raise cannot
    be mistaken for a measurement; a clean read can.

    The primitive has since been hardened to return a ``Status.NotRun``
    decline whose ``output`` raises
    (:exc:`~otto.result.CommandNotRunError`), so those parses would now break
    instead of lying. This backstop STAYS: it names the link and the read, it
    is raised before any device call is even attempted, and belt-and-braces is
    the design's stated position.

    ``RuntimeError``, like the two errors above, because three consumers bucket
    on that base and all three must keep working: :func:`~otto.link.manage.read_link_states`
    promises never to raise per link, :func:`~otto.link.manage.repair_all` collects a
    ``RuntimeError`` as a failure rather than aborting the sweep, and the CLI
    catches ``ValueError``/``RuntimeError``. A class outside that hierarchy
    would escape all three.
    """


class ImpairmentRefusedError(OttoError, ValueError):
    """otto declines to impair or to repair an interface, or to ask a host for its impairments.

    The message says why: what the host is declared to be, what is on the
    interface, or what otto would lose with it. Nothing failed, so it is a
    ``ValueError``, like every refusal of this package. An answer that otto
    cannot read is not one of these.

    It speaks for the one interface it names. Of a link with several, an
    earlier one may have been changed and put back by then; the log says when
    that did not work.
    """


class NetworkNotEnteredError(LinkCommandFailedError):
    """A docker host let otto into no container's network: its login may not, or it lacks a tool.

    Nothing was asked and nothing was changed there.
    """


class MisnamedError(LinkCommandFailedError):
    """Another device of a container has the name that ``tc`` takes for the index of an interface.

    No command reaches the interface then, so whatever otto has there stays as it is.
    """

    def __init__(self, host_id: str, address: str) -> None:
        super().__init__(
            f"{host_id} has another interface called {address!r}, which tc takes for the "
            f"interface with the index {address.removeprefix('if')}, so what otto has there stays "
            "as it is; give the other one a name of another form, then repair"
        )


async def _run_inside(target: NetworkTarget, cmd: str) -> Any:
    """Run *cmd* in the network of *target* and return its result, a failed one too.

    Raises:
        NetworkNotEnteredError: the docker host did not run it there.
        LinkHostUnreachableError: the docker host did not answer.
        MisnamedError: a listing showed that *cmd* can reach another device. It was not sent.
    """
    ambiguous = target.ambiguous_in(cmd)
    if ambiguous:
        raise MisnamedError(target.id, ambiguous)
    try:
        result = await root_run_or_unreachable(
            target.parent,
            enter(target.network_file, cmd),
            timeout=IMPAIR_HOST_TIMEOUT,
            unreachable=LinkHostUnreachableError,
            named=cmd,
        )
    except UnsupportedOptionError as e:
        # The session refused it before it sent anything: that docker host lets nobody in.
        raise NetworkNotEnteredError(
            f"{target.parent.id} let otto into no network of {target.id}: {e}"
        ) from e
    if LINK_SHOW_COMMAND in cmd:  # before anybody judges it: one that was cut off counts too
        target.note_listing(result.output)
    why = "" if result.is_ok else why_not_entered(target, said_by(result))
    if why:
        raise NetworkNotEnteredError(why)
    return result


def said_by(result: "CommandResult") -> str:
    """Return what a command that failed said, or its exit status when it said nothing."""
    return (result.output or result.msg or f"exit code {result.retcode}").strip()


async def exec_result(host: Any, cmd: str) -> Any:
    """Run a read-only *cmd* on *host* and return its result, a failed one too.

    :func:`exec_read` without its last check, for a caller to whom a command
    that failed and a session that died are not the same.
    """
    if is_dry_run():
        raise LinkNotMeasuredError(
            f"{cmd!r} was not run on host {host.id!r}: a dry run makes no device contact, "
            f"so nothing about this host's state was measured"
        )
    if enters_network(host):
        return await _run_inside(host, cmd)
    return await exec_or_unreachable(
        host, cmd, timeout=IMPAIR_HOST_TIMEOUT, unreachable=LinkHostUnreachableError
    )


def no_usable_answer(host: Any, command: str, why: ValueError) -> LinkCommandFailedError:
    """Return the failure of *command*, which *host* answered with what otto cannot use."""
    return LinkCommandFailedError(f"{host.id}: {command!r} gave no usable answer: {why}")


async def whole_listing(host: Any, command: str, ask: Callable[[Any, str], Awaitable[Any]]) -> Any:
    """Return the answer of *ask* to *command*, a listing of ``ip`` or ``tc`` on *host*.

    The kernel interrupts a listing when any interface of the host comes or goes meanwhile,
    as they do when a container starts or stops, and it means: ask again. So otto does, for
    :data:`LISTING_TIMEOUT` at most. Every listing that otto judges is read through this one
    function, because what an interrupted one lacks would pass for not there. A command that
    failed is not asked again: what to make of that is the caller's.

    The script of an expire timer reads the same listings on the host itself, not through this.

    Only for a listing: a process list can hold the same words, as an argument of a timer.

    Raises:
        LinkCommandFailedError: every answer was interrupted.
    """
    answer: Any = None
    interrupted: ValueError | None = None

    async def is_whole() -> bool:
        nonlocal answer, interrupted
        answer = await ask(host, command)
        if answer.is_ok:
            try:
                ensure_not_interrupted(answer.output)
            except ValueError as e:
                interrupted = e
                return False
        return True

    try:
        await wait_for_async(
            is_whole,
            LISTING_TIMEOUT,
            interval=lambda asked: 0.05 if asked else 0.0,  # the first time at once
            on_timeout="every answer was interrupted",
            clock=daemon.clock,
            sleep=daemon.sleep,
        )
    except WaitTimeoutError:
        assert interrupted is not None  # noqa: S101 - it is why the wait went on
        raise no_usable_answer(host, command, interrupted) from interrupted
    return answer


NO_SUCH_COMMAND = 127
"""The exit status of a shell that did not find a command."""


_NO_TC_RE = re.compile(r"^(.+: )?tc: (command )?not found\s*$", re.MULTILINE)
"""How bash, dash, the shell of BusyBox and ``sudo`` say it."""


def tc_not_found(host_id: str) -> str:
    """Return what every verb says of a host on which there is no ``tc``."""
    return f"tc not found on {host_id}"


def without_tc(host: Any, result: "CommandResult") -> str:
    """Return :func:`tc_not_found` when *result* of *host* says so itself, or ``""``.

    It names the host that ran the command. The exit status alone does not say it:
    something else in the command can be missing, or a library that ``tc`` needs.
    """
    said = result.output or result.msg
    missing = result.retcode == NO_SUCH_COMMAND and _NO_TC_RE.search(said)
    return tc_not_found(sent_to(host).id) if missing else ""


async def exec_read(host: Any, cmd: str) -> Any:
    """Run a read-only *cmd* on *host*; timeout/transport errors are host-named.

    The :func:`~otto.host.errors.exec_or_raise` sequence with this package's
    OWN pair of errors — transport, then timed-out (:func:`exec_result`), then
    non-ok.

    **THE DRY-RUN BACKSTOP LIVES IN** :func:`exec_result`, at the single funnel every read in
    this package goes through — :func:`~otto.link.sitecore.read_site`, the
    placement resolver's address-table read and the timer cancels all arrive
    by it. A dry run reaching this line
    means some path above forgot to short-circuit, and the ONLY safe answer is
    to fail loudly: ``BaseHost.exec`` would otherwise hand back an ``is_ok``
    ``CommandResult`` whose output is a banner, and every caller here PARSES
    what it gets. That is the guarantee that no read path added later can
    quietly start fabricating — see :class:`LinkNotMeasuredError`.

    It is a backstop and NOT the answer. On its own it turns every command
    into an error, which is honest and is not a product: a dry run with no
    preview is useless rather than safe. It also cannot build one — the
    preview needs the caller's whole intent (params, ``--port``, ``--expire``,
    the directions), none of which is visible from a command string. So
    ``impair_link`` and ``repair_link`` short-circuit ABOVE this, where
    that intent lives, and never reach it.

    ``read_link_state`` is the deliberate exception: it has no plan to build —
    reading IS its whole job — so it lets this fire and catches it, which is
    what gives ``list`` its "not read" state and keeps this arm live rather
    than a tripwire nothing ever trips. :func:`root_run`, the MUTATING twin,
    gets the opposite treatment: nothing parses its output, so it needs no
    backstop, and a dry run never reaches it either.
    """
    result = await exec_result(host, cmd)
    no_tc = without_tc(host, result)
    if no_tc:
        raise LinkCommandFailedError(no_tc)
    return result.raise_for_status(error=LinkCommandFailedError, host=host.id)


async def root_run(host: Any, cmd: str) -> Any:
    """Run a mutating *cmd* on *host*, sudo'd unless already root.

    *cmd* must be ONE simple command: it is sent exactly as given, and
    elevation is a prefix, so a ``;`` list, a pipe or a redirection would
    split around it (see :func:`otto.check.fingerprint.one_command`, which
    the check's own compound probes go through). Every command here is one
    -- the impairer's ``tc`` lines, ``kill_command``, and
    a launched daemon's single ``bash -c`` word -- so a sudoers rule naming
    ``tc`` keeps matching. The elevate-unless-root decision and the error
    mapping are :func:`~otto.host.errors.root_run_or_unreachable`'s, the
    core :func:`otto.check.fingerprint.check_root_run` shares.

    A non-ok result is deliberately NOT raised here — a command that reaches the
    host but reports failure is caught by the caller's own re-read
    (``impair_link``'s post-apply verify, ``repair_link``'s post-clear
    re-read), or by the caller judging the result itself, as a timer's launch
    is. It is returned, so the caller can.
    """
    if enters_network(host):
        result = await _run_inside(host, cmd)
    else:
        result = await root_run_or_unreachable(
            host, cmd, timeout=IMPAIR_HOST_TIMEOUT, unreachable=LinkHostUnreachableError
        )
    on_change = ON_CHANGE.get()
    if on_change is not None:
        on_change(cmd, result)
    return result
