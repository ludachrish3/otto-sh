"""Unix/SSH-based file transfer backends (netcat) for UnixHost.

``otto.host.transfer.registry`` registers it as ``nc``, by reference.

**NO DIRECTION ASKS THE DEVICE FOR AN OPTION IT MAY NOT HAVE.** Both GET arms
read exactly the size their ``stat`` prefetch measured and close to terminate a
sender that has no ``-N`` to close itself -- see
:meth:`NcFileTransfer._get_files_nc` -- and every listener, PUT's and the
tunnelled GET's alike, is spelled ``nc -l -p PORT``, the one form every measured
netcat accepts. So this module reads nothing from the gap registry: the
``nc-transfer`` record and the refusal that read it are gone, closed 2026-08-25
by these spellings (the nc universal-spelling spec).
"""

# Spec: docs/superpowers/specs/2026-08-25-nc-universal-spelling-design.md

import asyncio
import random
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ..connections import ConnectionManager
    from ..options import NcOptions
    from ..userland import Userland

import logging

from typing_extensions import final, override

from ...errors import OttoError
from ...logger.mode import LogMode
from ...result import CommandResult, Result
from ...utils import Status, WaitTimeoutError, wait_for_async
from ..errors import CommandValueError, HostCommandError, HostUnreachableError
from ..exit_status import gave_no_exit_status
from ..shell_quote import path_operand
from ..value_reader import Integer, cut_for_message, read_value
from .base import (
    SSH_CHANNEL_HEADROOM,
    SSHD_DEFAULT_MAX_SESSIONS,
    NcListenerCheck,
    NcPortStrategy,
    ProgressGranularity,
    TransferContext,
    TransferProgressFactory,
    TransferProgressHandler,
    derive_concurrency_limit,
    resolve_concurrency_limit,
)
from .nc_scripts import (
    CONTROL_AUTO,
    CONTROL_CUSTOM,
    LISTENER_LADDER,
    PORT_LADDER,
    TOOL_FAILED,
    ListenerRung,
    PortRung,
    availability_probe,
    presence_probe,
)
from .unix_base import UnixFileTransfer

_NC_BLOCK_SIZE = 8192
_NC_LISTENER_FAST_POLL_ITERS = (
    5  # number of fast-interval poll iterations before switching to slow interval
)
_NC_LISTENER_FAST_POLL_S = 0.05
"""The listener checks' poll interval for the first ``_NC_LISTENER_FAST_POLL_ITERS`` polls."""

# Drain the nc writer every N blocks so `bytes_done` reported to the progress
# handler tracks bytes that have actually left the process, not bytes buffered
# inside `StreamWriter`. Too small = an await per 8 KB (death by context switch);
# too large = laggy progress. 64 blocks ≈ 512 KB gives smooth updates on a
# 12 MB/s link while keeping the overhead negligible.
_NC_DRAIN_EVERY = 64

# Zero-progress window on the data-phase awaits. A connection that lands in
# the remote listener's LISTEN-before-accept window is invisible from this
# side: the TCP handshake completes into the kernel backlog (through an SSH
# hop, asyncssh's local forward accepts immediately regardless), and a
# data-phase await then parks with no deadline of its own. Probed live
# 2026-08-07 against a listener holding that window open: GET's read() sat
# >20s — the confirmed shape of the natural GET hang. PUT's small-payload
# sends never reach a drain wait at all (everything fits under the
# transport's high-water mark), so the PUT hang that motivated the old
# retry markers is ATTRIBUTED, not proven, to the previously-unbounded
# forward setup (now bounded below); PUT's drain guard is prophylactic for
# large sends, where the probe showed the same indefinite park once buffers
# filled.
#
# These are ZERO-PROGRESS windows, not throughput floors: drain() only
# resolves at the transport's low-water mark, so a plain wait_for would
# demand ~512 KiB (one _NC_DRAIN_EVERY window) per timeout — a ~100 KiB/s
# minimum link rate that otto's own `link impair --rate` can shape well
# below. _drain_stall_bounded therefore re-arms the window whenever the
# write buffer shrank at all, and read() re-arms on any received block.
# The buffer gauge moves in bursts gated by socket writability, so "zero
# buffer change in a window" is not literally "zero bytes on the wire" —
# this is a far narrower throughput floor, not strictly none.
#
# Sizing: every error path retries once on a fresh port, and the
# integration wrapper (tests/integration/host/_transfer_retry.py) gives a
# whole transfer 30s — the data-path bounds must fit twice with headroom:
# 2 x (stall + forward setup + close) = 24s. Pinned by the budget pin in
# tests/unit/host/test_transfer_nc_put.py.
#
# Containment, not elimination: the LISTEN-vs-accept window itself stays
# open on every transfer. The todo's "probe past accept()" alternative is
# inapplicable here — nc's listener serves exactly ONE accept, so a
# throwaway readiness connect would consume it and take the data path.
# The design is instead: bound every step, verify what arrived, retry once
# on a fresh port.
_NC_STALL_TIMEOUT = 5.0

# Setup-step bound for creating the asyncssh local forward — a wedged hop
# channel must fail the attempt, not hang it.
_NC_FORWARD_SETUP_TIMEOUT = 5.0

_NC_SENDER_CONNECT_GRACE = 1.0
"""Seconds a direct get's sender that exited 0 gets for its stream to be delivered.

The kernel accepts the sender's connection several loop turns before otto's
server callback runs, so a sender that connects, sends and exits by itself
can be seen to end first. Only that rainy-day ending (status 0, no
connection seen yet) waits this long before it is called "ended without
connecting"; a transfer that works never starts the timer.
"""

_INTERRUPTED_REAP_TIMEOUT = 5.0
"""Seconds an INTERRUPTED transfer may spend reaping its remote listener.

Passed as :func:`otto.lifecycle.compensate`'s opt-in ``timeout=`` where a
cancellation has been caught (``NcFileTransfer._remote_listener`` and the
direct get's sender join), and as its ``deadline=`` on the listener's ordinary
teardown, so a cancellation landing during that reap leaves it this long.
Same argument the shell backend's
:data:`~otto.host.transfer.shell._INTERRUPTED_CLEANUP_TIMEOUT` makes, with
nc's numbers: comfortably above the reap's healthy cost, and a
fraction of the window the interrupt promised.

A HEALTHY REAP IS MILLISECONDS -- a connect-and-close through a forward that
already exists, then the end of the listener's command -- and its
healthy-but-slow worst case is 3 s: `_connect_with_retry`'s 2 s budget for a
listener that has not bound yet, plus the 1 s ``wait_closed``. 5 s clears
that with room and still cuts the UNhealthy shape, where this method's own
sub-bounds stack: `_NC_FORWARD_SETUP_TIMEOUT` (5 s) + connect (2 s) + close
(1 s) = 8 s, four-fifths of the default teardown deadline (10 s,
``RunPolicy.teardown_deadline``) spent on ONE file's
listener with the session teardown still queued behind it. A listener behind a
forward that is itself stalling is unreachable by definition (see
`_reap_nc_listener`), so giving up on it early costs nothing the remote-side
hard cap (`_NC_LISTENER_HARD_CAP_S`) does not already cover -- while the leak
this reap exists to close is measured in the todo as a listener outliving the
10 s teardown deadline by up to 20 s.

When the close does not end the listener, its command is stopped after this
bound has passed or the close was given up, and the session's own bound holds
for that stop (:meth:`~otto.host.session.ShellSession._stop_bound`).
"""

_END_BY_CLOSE_BOUND = 2.0
"""Seconds a teardown waits for a listener to end after otto connected and closed.

The event waited for is the end of the listener's command, which comes in
milliseconds (:meth:`NcFileTransfer._end_by_close`). This bounds the wait for
a listener that never got the close.
"""

# Hard lifetime cap for a remote `nc -l`, applied via `timeout` (see
# `_listener_prefix_for`). One hour, not `listener_timeout`: this is the backstop
# for otto dying with a listener up, so it only needs to beat "unnoticed for
# days" — and capping an ESTABLISHED transfer would truncate large files.
_NC_LISTENER_HARD_CAP_S = 3600

# The cap's spelling per `timeout` calling convention, keyed by
# `Userland.timeout_style`, with the cap's seconds left as `{cap}`. Measured
# against real BusyBox binaries: `-t SECS PROG` works up to 1.28.1, bare
# `SECS PROG` from 1.31.0, and the two are mutually exclusive on every build
# tested.
#
# `absent` is deliberately NOT a key, and neither is any style this table has
# not been taught: both degrade to no prefix at all, which is exactly the
# behaviour from before the cap existed. Wrapping in a convention the remote
# rejects would be worse than not wrapping — the applet fails to exec and takes
# the listener with it. Which styles exist is fixed by the `Literal` on
# `UserlandOptionsSpec.timeout_style`, and the coverage of this table against
# that vocabulary is pinned in tests/unit/host/test_transfer_nc_listener_reap.py.
_TIMEOUT_STYLE_PREFIXES: dict[str, str] = {
    "coreutils": "timeout {cap} ",
    "dash-t": "timeout -t {cap} ",
}

# How many per-file transfers may be in flight at once, derived from a channel
# budget rather than picked. A default OpenSSH server allows `MaxSessions 10`
# channels per CONNECTION and REFUSES the rest — it does not queue them — so an
# unbounded fan-out over the files turns "many files" into
# `ChannelOpenError('open failed')` for whichever transfers lose. Measured on a
# hopped host against a default sshd, concurrent execs give exactly
# `refused = N - 10`: N=10 refuses none, N=12 refuses 2, N=32 refuses 22.
#
# The same ceiling reached from the other side reads as
# "remote readiness: not ready within 5.0s (nc listener on HOST port P; ...)":
# the readiness poll needs a channel too, so once the budget is gone a
# perfectly healthy listener cannot be confirmed.
#
# The four names stay local to this module because they say what THIS backend
# spends, but each is the shared derivation's answer rather than a second
# spelling of the same arithmetic.
_NC_SSHD_DEFAULT_MAX_SESSIONS = SSHD_DEFAULT_MAX_SESSIONS
# A permit spans one whole TRANSFER, not one channel, and that is load-bearing.
# Bounding channels DEADLOCKS here: an in-flight listener holds its channel
# while its own readiness poll asks for a second, so enough listeners would take
# every permit and block the very polls that must finish to release them. So one
# transfer is charged both channels up front: one for the `nc -l` listener, held
# for the whole transfer; one for the readiness poll that runs while it is held.
_NC_CHANNELS_PER_TRANSFER = 2
# Left for the pooled control session and the exec the caller may already be
# inside. Without it a full budget would sit exactly at the ceiling, where any
# other concurrent exec on the same connection is the one that gets refused.
_NC_CHANNEL_HEADROOM = SSH_CHANNEL_HEADROOM
_NC_MAX_CONCURRENT_TRANSFERS = derive_concurrency_limit(_NC_CHANNELS_PER_TRANSFER)

# Close-handshake bound; past it the transport is aborted (a stalled channel
# never flushes, so its graceful close never completes — leaking the fd, the
# buffered bytes, and through a hop the asyncssh forward channel).
_NC_CLOSE_TIMEOUT = 2.0

_logger = logging.getLogger(__name__)


def _probe_failure(
    result: CommandResult, message: str, *, unanswered: bool = False
) -> HostUnreachableError | HostCommandError:
    """Pick the error type for a failed control-plane probe *result*; the text is the caller's.

    Every port-finding strategy runs a shell script through ``_control_run``
    and reads its exit code. A script that SAID no exited with a status of
    its own; one killed by its timeout, or that never ran (a session lost
    mid-command), gave none (:func:`~otto.host.exit_status.gave_no_exit_status`).
    The two answers send a caller somewhere different: an exhausted port
    range is about the remote host's sockets, no exit status is about
    reaching it at all, so it is :class:`HostUnreachableError`. *unanswered*
    says an earlier alternative of the same strategy gave no exit status, so
    the strategy as a whole was never answered either.
    """
    if unanswered or gave_no_exit_status(result):
        return HostUnreachableError(message)
    return HostCommandError(message)


def _never_answered(result: CommandResult) -> bool:
    """Return whether a listener-check poll gave no answer to read.

    A poll that gave no exit status
    (:func:`~otto.host.exit_status.gave_no_exit_status`: it timed out, or
    its command never ran) carries otto's text rather than the rung's. An
    empty answer is no answer either.
    """
    return gave_no_exit_status(result) or not result.output.strip()


# The rung scripts, and the contract each keeps (one line on stdout, a
# sentinel when the tool failed, stderr dropped), live in ``nc_scripts``.

# The scan for a free port starts at `port + randrange(SPREAD)` rather than at
# `port` itself. Two otto processes scanning one host from the same base in
# the same window otherwise agree on the same lowest free port -- neither can
# see a port the other has chosen but not yet bound -- and with a SO_REUSEPORT
# netcat (above) both listeners then come up on it. The ownership check makes
# that collision a refusal instead of a silent swap; this offset is what keeps
# the refusal's fresh-port retry from landing both processes on the same NEXT
# port. Clamped so the scan never starts past the port range.
_NC_PORT_SCAN_SPREAD = 2000

# Both ladders are declared once, in `nc_scripts`; everything here is looked
# up by name from those tables.
_PORT_RUNGS = {rung.name: rung for rung in PORT_LADDER}
_LISTENER_RUNGS = {rung.name: rung for rung in LISTENER_LADDER}

# Single-round-trip probe that picks a port-finding strategy and a
# listener-check strategy in one shell invocation. Output is one line of the
# form "<port> <listener>", e.g. "ss ss" or "python proc".
_PRESENCE_PROBE = presence_probe()

Runner = Callable[[str], Awaitable[CommandResult]]
"""Runs one control-plane script on the host and returns its result."""


class NcPortSharedError(OttoError, ConnectionError):
    """The remote port this transfer chose is held by more than one listener.

    Another process bound the same port between our scan and our bind, and a
    SO_REUSEPORT netcat let both listeners come up. Nothing may be sent to or
    read from such a port: the kernel decides which listener gets the
    connection, and a stream that lands in the other process's file reports
    success on both sides. A ``ConnectionError`` so the existing readiness
    handlers turn it into this file's ``Error``, which the per-file retry
    answers with a fresh port.

    "More than one" is per address family
    (:mod:`~otto.host.transfer.nc_scripts`): a netcat that binds an IPv4 and
    an IPv6 socket for its port is one listener, not a shared port.
    """


class NcListenerToolError(OttoError, ConnectionError):
    """A built-in listener check's tool is missing or failed.

    Raised at once, naming the rung, the host and
    ``nc_options.listener_check``: a second poll, or a second attempt on a
    fresh port, would meet the same tool. A ``ConnectionError``, as
    :class:`NcPortSharedError` is, so a transfer reports it as the file's
    failed result.
    """


class NcListenerExitedError(OttoError, ConnectionError):
    """The netcat listener ended early with a status a fresh port cannot change.

    Status 127 is a netcat that is not on the host, 126 one that is there and
    cannot be run: a second attempt would run the same ``exec_name`` and end
    the same way, so this leaves the attempt as :class:`NcListenerToolError`
    does and the transfer reports it once. The message names
    ``nc_options.exec_name``.

    Attributes:
        status: The listener command's exit status.
    """

    def __init__(self, message: str, *, status: int) -> None:
        super().__init__(message)
        self.status = status


_NC_STATUSES_A_RETRY_MEETS_AGAIN = frozenset({126, 127})
"""Exit statuses of a netcat that a retry on a fresh port would meet again."""


class NcListenerAnswerError(OttoError, ConnectionError):
    """A built-in listener check answered with text that is not a count.

    Raised at once and quoting what came back: it is never read as "not ready
    yet". Its cause is not known, so the transfer keeps its one retry on a
    fresh port.
    """


class NcPortRungError(HostCommandError, ValueError):
    """A pinned port-finder rung failed.

    Raised when ``nc_options.port_strategy`` names one rung and that rung's
    tool is missing or failed, its command exited non-zero, or it answered
    with text that is not a port. The message names the ladder, the rung,
    the host and what came back. A ``HostCommandError``, which is what the
    port finder raised for a failed rung before it had a name, and a
    ``ValueError``, which is what it raised for an answer that was not a
    port, so a handler written for either still catches it.
    """


class NcRungToolError(OttoError, RuntimeError):
    """A rung's tool is missing or failed: its script printed the sentinel.

    An internal signal that never leaves the netcat ladders: the ``auto``
    port finder treats it as a failed rung, a pinned port rung turns it into
    :class:`NcPortRungError`.
    """


_PORT = Integer(minimum=1, maximum=65535)
"""What a port-finder rung must answer."""


def _printed_tool_failed(text: str | None) -> bool:
    """Return whether a rung's script printed the tool-failed sentinel, and nothing else."""
    return text is not None and text.strip() == TOOL_FAILED


def read_rung_answer(text: str | None, *, rung: str, what: str, kind: Integer) -> int:
    """Return the integer a rung printed.

    The one place a built-in rung's answer is read.

    Args:
        text: What the rung's script printed.
        rung: The rung's name, for the message.
        what: What the caller asked for, for the message.
        kind: The integer asked for.

    Raises:
        NcRungToolError: if *text* is the scripts' tool-failed sentinel.
        ~otto.host.errors.CommandValueError: if *text* is anything else that
            is not one value of *kind*.
    """
    if _printed_tool_failed(text):
        raise NcRungToolError(f"{rung}: the tool is missing or failed")
    return read_value(text, kind, what=what)


_LISTENER_COUNT = Integer(minimum=0)
"""What a built-in listener-check rung must answer."""


async def available_rungs(run: Runner) -> frozenset[str]:
    """Return the names of every rung whose ``present`` test passes on the host.

    One remote command: :func:`~otto.host.transfer.nc_scripts.availability_probe`.

    Raises:
        ~otto.host.errors.HostUnreachableError: if the probe gave no exit
            status (it timed out, or never ran).
        ~otto.result.HostCommandError: if it exited non-zero, or named
            something that is not a rung.
    """
    result = await run(availability_probe())
    if result.timed_out or result.retcode != 0:
        raise _probe_failure(
            result,
            f"netcat rung availability probe failed: {cut_for_message(result.output)}",
        )
    names = frozenset(result.output.split())
    unknown = names - _PORT_RUNGS.keys() - _LISTENER_RUNGS.keys()
    if unknown:
        raise HostCommandError(
            f"netcat rung availability probe named no rung: {cut_for_message(result.output)}"
        )
    return names


def scan_start(base_port: int) -> int:
    """Where a port scan starts: *base_port* plus a random offset.

    See ``_NC_PORT_SCAN_SPREAD``. Not a security boundary, so the module
    ``random`` is the right tool; the property it needs is only that two
    processes scanning at once rarely pick the same start.
    """
    ceiling = 65535 - base_port
    if ceiling <= 0:
        return base_port
    return base_port + random.randrange(min(_NC_PORT_SCAN_SPREAD, ceiling))  # noqa: S311 — collision spreading, not a secret


async def run_port_rung(rung: PortRung, run: Runner, *, base_port: int, reserved: str) -> int:
    """Run a port-finder *rung* and read the port it printed.

    The rung's scripts run in order; the next runs only after a non-zero exit
    or a timeout. A rung that keeps the listing contract (``sentinel``) has
    its last result judged as a scan: the sentinel raises
    :class:`NcRungToolError`, any other non-zero exit or a timeout raises
    with ``rung.failed`` and the output. A rung whose exit status is its
    answer (python) is judged by its last script, which the message names.

    Args:
        rung: The rung to run.
        run: The runner for each script.
        base_port: Where a scan starts.
        reserved: The ports already reserved, space separated.

    Raises:
        ~otto.host.errors.HostUnreachableError: if the last script gave no
            exit status (it timed out, or never ran), or, for a rung whose
            exit status is its answer, an earlier script gave none and no
            later one answered.
        NcRungToolError: if a scan printed the tool-failed sentinel.
        ~otto.result.HostCommandError: if the last script exited non-zero.
        ~otto.host.errors.CommandValueError: if a script exited 0 with output
            that is not a port.
    """
    first, *rest = rung.scripts(base_port, reserved)
    script, result = first, await run(first)
    # The first alternative that gave no exit status, if one did: what the
    # strategy would have answered there is unknown, whatever came after.
    silent = first if gave_no_exit_status(result) else None
    for after in rest:
        if result.retcode == 0 and not result.timed_out:
            break
        script, result = after, await run(after)
        if silent is None and gave_no_exit_status(result):
            silent = after
    if rung.sentinel:
        # No exit status: the output is otto's text, so it is never read for the sentinel.
        if gave_no_exit_status(result) or (
            result.retcode != 0 and not _printed_tool_failed(result.output)
        ):
            raise _probe_failure(result, f"{rung.failed}: {cut_for_message(result.output)}")
    elif result.retcode != 0 or result.timed_out:
        # A script whose exit status is its answer begins with the command it
        # runs (see `python_port_command`), so its first word names it.
        exe = script.split(" ", 1)[0]
        if result.timed_out:
            detail = f"{exe} timed out"
        elif result.output.strip():
            detail = cut_for_message(result.output)
        else:
            detail = f"{exe} printed nothing (exit status {result.retcode})"
        if silent is not None and silent != script:
            detail = f"{silent.split(' ', 1)[0]} gave no answer, then {detail}"
        raise _probe_failure(result, f"{rung.failed}: {detail}", unanswered=silent is not None)
    return read_rung_answer(
        result.output, rung=rung.name, what=f"{rung.name} free port", kind=_PORT
    )


async def run_listener_rung(rung: ListenerRung, run: Runner, port: int) -> int | None:
    """Run a listener-check *rung* once and return how many listeners hold *port*.

    Returns:
        The count, or ``None`` when the poll gave no answer to read (it timed
        out, never ran or printed nothing).

    Raises:
        NcRungToolError: if the rung's tool is missing or failed.
        ~otto.host.errors.CommandValueError: if it printed text that is not a
            count.
    """
    result = await run(rung.script(port))
    if _never_answered(result):
        return None
    return read_rung_answer(
        result.output, rung=rung.name, what=f"{rung.name} listener count", kind=_LISTENER_COUNT
    )


_CHECK_OWN_ERRORS = (NcRungToolError, CommandValueError)
"""A listener check's own errors: its tool failed, or its answer is not a count.

Every other error from a check's runner is the runner's, not the check's.
"""

ListenerCount = Literal["no answer", "none", "one", "more than one"]
"""What one listener check's count says about a port otto opened one listener on."""


def what_the_count_says(count: "int | None") -> ListenerCount:
    """Read one listener check's *count* of the holders of a port otto opened one listener on.

    The one reading of a count. ``None`` is no answer (the check timed out,
    never ran or printed nothing); fewer than one is none; exactly one is
    otto's listener alone; more than one means another process holds the
    port too, or the check miscounts this netcat.
    """
    if count is None:
        return "no answer"
    if count < 1:
        return "none"
    return "one" if count == 1 else "more than one"


_COUNTED: "frozenset[ListenerCount]" = frozenset({"one", "more than one"})
"""The readings that say a check saw a listener on the port."""


async def _ask_listener_check(
    rung: ListenerRung, run: Runner, port: int
) -> "int | NcRungToolError | CommandValueError | None":
    """Ask one listener check through *run*; its count, no answer, or its own error.

    Only the check's own errors (:data:`_CHECK_OWN_ERRORS`) are returned;
    anything else *run* raises propagates.
    """
    try:
        return await run_listener_rung(rung, run, port)
    except _CHECK_OWN_ERRORS as e:
        return e


_NC_LISTENER_READY_TIMEOUT = 5.0
"""How long the put and tunnelled-get paths wait for the remote listener.

Counted from the listener command being typed, where the host's exec says when
that is (``TransferContext.spawn_cmd``): the session it opens first is not
timed here.
"""


def _listener_poll_interval(interval: float) -> Callable[[int], float]:
    """Return the listener checks' poll interval schedule, for ``wait_for_async``.

    The one schedule of every wait that polls the listener checks: fast for
    the first ``_NC_LISTENER_FAST_POLL_ITERS`` polls (when a netcat on a warm
    session is usually bound already), then *interval*, so a listener that is
    quick to bind does not pay the full *interval* on the first miss.

    Args:
        interval: The poll interval after the first fast polls.
    """
    fast = min(_NC_LISTENER_FAST_POLL_S, interval)
    return lambda i: fast if i < _NC_LISTENER_FAST_POLL_ITERS else interval


_LISTENER_POLL_INTERVAL = 0.1
"""The listener checks' poll interval after the first fast polls."""


_ALL_STREAMS_DROPPED = "< /dev/null > /dev/null 2> /dev/null"
"""The redirect of a listener whose data nobody reads (the measured one)."""


@dataclass
class NcListenerMeasurement:
    """What one measurement of the listener checks saw.

    The caller creates it and :meth:`NcFileTransfer._measure_listener_checks`
    fills it as its steps run, so a cancelled measurement still leaves what it
    had: the port, whether the command carried a cap, and what was counted.

    The listener ends one of three ways, told apart by ``end_confirmed`` and
    :attr:`lost`: with an exit status otto received (``end_confirmed``); by
    raising or with no exit status (``lost``: the measurement has no result,
    and the end is unconfirmed); or not at all within the close's bound
    (neither: the checks' answers stand, and the end is unconfirmed).

    Attributes:
        port: The port the listener was opened on.
        spawned: The listener command was typed on the host, so a listener
            may be up. Set the moment it is typed, before the measurement's
            steps, so a cancellation that lands in between still says so.
        capped: The command carried a remote lifetime cap.
        bare_command: The listener command for the port with no cap and no
            redirect, as a user would type it on the host to try it.
        answers: Per check name, from the complete round only: a count,
            ``None`` (no answer), or the check's own error
            (:class:`NcRungToolError`, ``CommandValueError``). The round is
            partial exactly when ``ended_early`` is True: the answers given
            before the command ended stay, and no check is asked after it, so
            a reader gives ``ended_early`` precedence.
        counted_early: Counts of one or more seen in the rounds that only
            established the listener was up.
        timed_out: No check counted the listener within the readiness timeout.
        waited_s: The readiness timeout the counting used, in seconds.
        was_up: The listener was up, by evidence: a check counted it; or its
            command ended with status 0 only after otto's connect and close;
            or, on a direct route, that connect succeeded.
        end_confirmed: The command ended with an exit status otto received.
        ended_early: The command ended before otto's close.
        exit_status: The command's exit status, when it gave one.
        ending: How the command ended, in words, when it ended.
    """

    port: int
    spawned: bool = False
    capped: bool = False
    bare_command: str = ""
    answers: "dict[str, int | Exception | None]" = field(default_factory=dict)
    counted_early: "dict[str, int]" = field(default_factory=dict)
    timed_out: bool = False
    waited_s: float = 0.0
    was_up: bool = False
    end_confirmed: bool = False
    ended_early: bool = False
    exit_status: "int | None" = None
    ending: str = ""

    @property
    def netcat_could_not_run(self) -> bool:
        """Whether the exit status says the netcat itself was not found or could not be run."""
        return self.exit_status in _NC_STATUSES_A_RETRY_MEETS_AGAIN

    @property
    def lost(self) -> bool:
        """Whether the listener command ended by raising or with no exit status.

        Then ``ending`` holds the cause, never an exit status, and the end is
        unconfirmed: the remote listener may still be up.
        """
        return bool(self.ending) and self.exit_status is None


def _how_netcat_ended(
    command: "asyncio.Task[CommandResult]", exec_name: str, role: str
) -> tuple[int | None, str]:
    """Return how a finished netcat command ended: its exit status, and that in words.

    The one reader of a listener's or a sender's ending. The status is
    ``None`` when the command raised or gave no exit status
    (:func:`~otto.host.exit_status.gave_no_exit_status`); the words then
    carry the cause and never read as an exit status. The status is the whole
    command line's, so only 127 (the shell found no such program) and 126
    (found, cannot be run) are worded as the netcat's and point at
    ``nc_options.exec_name``; any other status is worded as the *role*'s
    command, whose redirect may have failed before the netcat ever ran. A
    cancelled *command* raises ``CancelledError``.

    Args:
        command: The finished netcat command's task.
        exec_name: ``nc_options.exec_name``, which the command ran.
        role: ``listener`` or ``sender``, which the words name.
    """
    error = command.exception()
    if error is not None:
        return None, f"the '{exec_name}' command failed: {error}"
    result = command.result()
    if gave_no_exit_status(result):
        return (
            None,
            f"the '{exec_name}' command gave no exit status ({result.output or result.msg})",
        )
    status = result.retcode
    if status == 127:  # noqa: PLR2004 — the shell's "command not found"
        because = "so it was not found on the host"
    elif status == 126:  # noqa: PLR2004 — the shell's "found but cannot be run"
        because = "so it was found but could not be run"
    else:
        return status, f"the {role} command exited with status {status}"
    words = f"'{exec_name}' exited with status {status}, {because}"
    return status, f"{words} (nc_options.exec_name names the netcat to run)"


def _listener_gave_status(task: "asyncio.Task[CommandResult]") -> bool:
    """Whether a listener's *task* has ended with an exit status, so its end is confirmed.

    The one test for a listener that needs no reap. A task still running,
    cancelled, raised or ended with no exit status may have left the remote
    netcat listening.
    """
    if not task.done() or task.cancelled():
        return False
    return _how_netcat_ended(task, "nc", "listener")[0] is not None


def _cancelled_before_start(label: str, role: str, where: str) -> str:
    """Word a listener's or a sender's task cancelled from outside before the transfer started.

    The one wording for that event, for put, tunnelled get and direct get.
    """
    return f"nc {label}: the {role} on {where} was cancelled before the transfer started"


def _nc_wait_failure(
    stage: str,
    where: str,
    rung: str,
    listener: "asyncio.Task[CommandResult] | None",
    detail: str,
    exec_name: str,
) -> str:
    """Word a failed wait on the remote listener, for any stage.

    The one formatter for the readiness wait and the connect, so they read
    alike. The listener's state is read now, when the failure is being
    reported; a listener that has ended is described by how it ended.

    Args:
        stage: ``remote readiness``, ``connect`` or ``forwarded connect``.
        where: The host and port that were waited on.
        rung: The listener-check rung that was polled.
        listener: The spawned listener's task, if the caller has one.
        detail: What went wrong.
        exec_name: ``nc_options.exec_name``, which the listener ran.
    """
    if listener is None:
        process = ""
    elif listener.done():
        process = "; the listener process had already exited"
        if not listener.cancelled():
            process += f": {_how_netcat_ended(listener, exec_name, 'listener')[1]}"
    else:
        process = "; the listener process was still running"
    return (
        f"{stage}: {detail} (nc listener on {where}; listener check '{rung}', "
        f"set nc_options.listener_check to pin another{process})"
    )


async def _join_cancelled(task: "asyncio.Task[CommandResult]") -> None:
    """Wait for a netcat command's *task*, already cancelled, to end.

    The one join of a cancelled listener's or sender's task. Only the task's
    own failure is suppressed: a cancellation of the caller still propagates
    (see :meth:`NcFileTransfer._cancel_and_reap`).
    """
    with suppress(Exception):
        await asyncio.gather(task, return_exceptions=True)


class _DirectGetVerdict:
    """The one verdict of a direct get: whichever of the connection and the sender's end gives it.

    The connection's handler gives the transfer's own result. A sender that
    ends first gives the failure at once when it raised, was cancelled from
    outside or exited non-zero. One that exited 0 may have had its stream
    accepted and not yet delivered to the handler, so its failure waits
    :data:`_NC_SENDER_CONNECT_GRACE` and is dropped once the connection
    arrives. The first verdict given stands, and a second never raises.
    """

    def __init__(self) -> None:
        self.done: asyncio.Future[Result] = asyncio.get_running_loop().create_future()
        self.connected = False
        self._grace: asyncio.TimerHandle | None = None

    def resolve(self, result: Result) -> None:
        """Give *result* as the verdict, unless one was given already."""
        if not self.done.done():
            self.done.set_result(result)

    def on_connect(self) -> None:
        """Record that the sender's stream reached the handler."""
        self.connected = True
        self.close()

    def close(self) -> None:
        """Drop a pending grace, if one is running."""
        if self._grace is not None:
            self._grace.cancel()

    def _unless_connected(self, failure: Result) -> None:
        if not self.connected:
            self.resolve(failure)

    def on_sender_end(
        self,
        task: "asyncio.Task[CommandResult]",
        *,
        failure: "Callable[[asyncio.Task[CommandResult]], Result]",
    ) -> None:
        """Judge the sender's ending; *failure* words one that never connected."""
        if self.done.done():
            return
        if not task.cancelled() and task.exception() is not None:
            self.resolve(Result(status=Status.Error, msg=str(task.exception())))
        elif self.connected:
            return  # the handler gives the verdict
        elif not task.cancelled() and task.result().retcode == 0:
            self._grace = asyncio.get_running_loop().call_later(
                _NC_SENDER_CONNECT_GRACE, self._unless_connected, failure(task)
            )
        else:
            self.resolve(failure(task))


def _listener_fed_by_another(label: str, port: int) -> str:
    """Word the refusal for a listener that exited before this side ever connected.

    A ``nc -l`` serves exactly one connection and exits. Ours gone before we
    connected means another process's stream reached it -- the other half of
    the shared-port swap, where the count check on this side saw only the
    other listener (ours not yet bound) or the other side's check saw only
    ours. Connecting now would reach THEIR listener and report the wrong
    bytes as success, so the attempt is refused and retried on a fresh port.
    """
    return (
        f"nc {label}: the listener on port {port} exited before this side connected, "
        f"so another process's stream reached it (port shared)"
    )


async def _connect_with_retry(
    host: str,
    port: int,
    timeout: float = 5.0,
    retry_interval: float = 0.1,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Connect to a TCP port, retrying on ConnectionRefused until *timeout*."""
    deadline = asyncio.get_running_loop().time() + timeout
    connection: tuple[asyncio.StreamReader, asyncio.StreamWriter] | None = None
    last_err: Exception | None = None

    async def connected() -> bool:
        nonlocal connection, last_err
        try:
            connection = await asyncio.wait_for(
                asyncio.open_connection(host, port),
                # Per-attempt bound: snappy (<= 1s) regardless of the overall
                # budget, floored at 0.1s so an attempt near the deadline edge
                # still gets a usable slice.
                timeout=min(1.0, max(0.1, deadline - asyncio.get_running_loop().time())),
            )
        except (ConnectionRefusedError, asyncio.TimeoutError, OSError) as err:
            last_err = err
            return False
        return True

    try:
        await wait_for_async(
            connected,
            timeout,
            interval=retry_interval,
            on_timeout=f"Remote nc listener on {host}:{port} not ready within {timeout}s",
        )
    except WaitTimeoutError as expiry:
        raise ConnectionError(str(expiry)) from last_err
    # wait_for_async only returns once `connected` stored the pair.
    return cast("tuple[asyncio.StreamReader, asyncio.StreamWriter]", connection)


_NC_GET_STAT_FORMAT = "stat -L -c '%s %F'"
"""The GET prefetch's remote stat: size AND file type, symlinks followed.

Measured 2026-08-25 on every pinned BusyBox applet (1.16.1, 1.21.1, 1.28.1,
1.31.0, 1.35.0) and the system coreutils ``stat``::

    stat -c %s          <symlink to a 12-byte file>  -> 23   (the LINK's length)
    stat -L -c %s       <the same symlink>           -> 12
    stat -L -c '%s %F'  regular file                 -> "12 regular file"
    stat -L -c '%s %F'  empty regular file           -> "0 regular empty file"
    stat -L -c '%s %F'  /proc/version                -> "0 regular empty file"
    stat -L -c '%s %F'  /dev/null                    -> "0 character special file"

``-L`` because the sender's ``< {src}`` follows the link and the unadorned
spelling does not: a GET of a symlink used to vouch the link's own 23 bytes
against a stream carrying the target's 12, which is a short read on the
tunnelled arm and, before this wave's stall bound, a hang on the plain one.

``%F`` because the size is the read loop's terminator, and only a regular
file delivers ``st_size`` bytes down the pipe -- a directory or a device file
delivers something else entirely. Those are refused by name in
:func:`_nc_get_stat_verdict`, in the same call that would otherwise have
measured them, before anything is bound or spawned.

What ``%F`` CANNOT do is separate a procfs/sysfs pseudo-file from an empty
regular file: ``/proc/version`` answers ``0 regular empty file``, exactly as a
genuinely empty file does. Those are therefore DOCUMENTED as untransferable
this way (:class:`~otto.host.options.NcOptions`, and the nc section of the
host-options guide) rather than refused -- there is no answer to refuse them
on.
"""

_NC_GETTABLE_FILE_TYPES = ["regular file", "regular empty file"]
"""``%F`` answers whose ``st_size`` IS the byte count ``< {src}`` will deliver."""


def _nc_get_stat_verdict(src: Path, stat_result: CommandResult) -> Result:
    """Read the prefetch's answer for *src* as a size or as a refusal.

    Success carries the byte count the GET read loop terminates on as its
    ``value``; Error is the per-file verdict to hand back with no transfer
    attempted. Shared by both GET arms, which issue
    :data:`_NC_GET_STAT_FORMAT` at their own call sites (each pinned by its
    own test) and agree here on what the answer means.
    """

    def _could_not_stat(detail: str) -> Result:
        return Result(
            status=Status.Error,
            msg=(
                f"nc get of {src}: could not stat the remote file "
                f"({_NC_GET_STAT_FORMAT} answered {detail}); a size is "
                f"required to bound the transfer"
            ),
        )

    if stat_result.retcode != 0:
        return _could_not_stat(f"rc={stat_result.retcode}")
    # First line only, and split on the FIRST space: `%F` is a phrase
    # ("regular empty file", "character special file"), so everything after
    # that space is the type.
    answer = stat_result.output.strip().split("\n", 1)[0].strip()
    size, _, file_type = answer.partition(" ")
    if not size.isdigit() or not file_type:
        return _could_not_stat(repr(answer))
    if file_type not in _NC_GETTABLE_FILE_TYPES:
        return Result(
            status=Status.Error,
            msg=(
                f"nc get of {src}: not a regular file ({file_type}); the nc "
                f"backend transfers regular files only -- use the shell backend"
            ),
        )
    return Result(status=Status.Success, value=int(size))


@final
class NcFileTransfer(UnixFileTransfer):
    """Handles netcat file transfers for a UnixHost.

    Receives injectable callables for open_session and exec so it can be tested
    without real connections.

    Inherits ``put_files`` / ``get_files`` from :class:`BaseFileTransfer` and
    unix scaffolding (``_connections``, ``_exec_cmd``, ``_warmup_for_transfer``)
    from :class:`UnixFileTransfer`; implements the abstract ``run_put`` /
    ``run_get`` as direct calls to ``_put_files_nc`` / ``_get_files_nc``.
    """

    host_families = frozenset({"unix"})

    # Both arms move one `_NC_BLOCK_SIZE` block per progress event: PUT's
    # `_send_file_stall_bounded` reads `f.read(_NC_BLOCK_SIZE)` and calls the
    # handler EVERY block (the `_NC_DRAIN_EVERY` batching bounds the DRAIN, not
    # the report), and GET reads `min(_NC_BLOCK_SIZE, total - bytes_done)` and
    # reports each block it writes.
    progress_granularity = ProgressGranularity(put=_NC_BLOCK_SIZE, get=_NC_BLOCK_SIZE)

    def __init__(
        self,
        connections: "ConnectionManager",
        name: str,
        transfer: str,
        nc_options: "NcOptions",
        get_local_ip: Callable[[], str],
        exec_cmd: Callable[..., Coroutine[Any, Any, CommandResult]],
        max_filename_len: int = 255,
        *,
        userland: "Userland | None",
        spawn_cmd: "Callable[..., Coroutine[Any, Any, asyncio.Task[CommandResult]]] | None" = None,
    ) -> None:
        """Build an nc backend. See :meth:`_listener_prefix_for` for *userland*.

        *userland* is the host's shared capability resolver, and it is the only
        thing that decides which ``timeout`` calling convention the hard cap is
        spelled in. :class:`~otto.host.unix_host.UnixHost` supplies its own
        through :class:`~otto.host.transfer.base.TransferContext`, so the
        production path always has one.

        **Required, with no default, and that is the point.** ``None`` is
        still a legal answer — a caller constructing this directly, with no
        host behind it, has no resolver to give — and it degrades to the
        documented backstop-absent behaviour: no cap, and a transfer that
        still works. What the missing default removes is losing the cap by
        SILENCE. A new construction site now has to say which of the two it
        means, because the version that gets this wrong by omission produces
        listeners that outlive an otto killed outright, and nothing downstream
        can tell that from a host whose userland genuinely has no ``timeout``.
        """
        super().__init__(
            connections=connections,
            name=name,
            exec_cmd=exec_cmd,
            max_filename_len=max_filename_len,
        )
        self.transfer = transfer
        self._nc_options = nc_options
        self._get_local_ip = get_local_ip
        self._userland = userland
        self._spawn_cmd = spawn_cmd
        self._resolved_port_strategy: NcPortStrategy | None = None
        # The ``auto`` port-finder rungs already reported as failed, so each
        # is warned about once per transfer backend.
        self._warned_port_rungs: set[NcPortStrategy] = set()
        self._resolved_listener_check: NcListenerCheck | None = None
        self._reserved_ports: set[int] = set()
        # Serializes nc control-plane ops (port-find, listener probe, strategy
        # probe, file-size stats). Not a correctness guard — the exec pool
        # already hands concurrent callers distinct sessions, on any term — but
        # an economy one: serializing control ops makes them reuse a single
        # warm pooled session instead of fanning out and each opening a
        # session of its own.
        self._control_lock = asyncio.Lock()
        # Serializes port allocation so two concurrent `_find_free_port` calls
        # can't both return the same "free" port from parallel ss scans.
        self._port_lock = asyncio.Lock()
        # Serializes concurrent `prepare()` calls so the compound strategy
        # probe runs exactly once per host lifetime.
        self._prepare_lock = asyncio.Lock()
        # Resolved once, here, rather than read per transfer: an out-of-range
        # value must fail loudly at construction. A limit of 0 would otherwise
        # size a semaphore no permit ever comes out of, and a bulk transfer
        # would hang with nothing to point at.
        #
        # The budget is spent through the base's `_semaphore`, which is sized
        # from `concurrency_limit` and lives per INSTANCE, because the ceiling
        # it stands for is per CONNECTION. A semaphore created inside the
        # dispatcher would bound one bulk transfer while handing every other
        # concurrent transfer on the same host its own full budget — and they
        # all spend the same channels. `test_real_nc_high_fanout_put` is that
        # shape: 20 separate one-file puts gathered against one host.
        self._max_concurrent_transfers = resolve_concurrency_limit(
            nc_options.max_concurrent_transfers,
            derived=_NC_MAX_CONCURRENT_TRANSFERS,
            option="nc_options.max_concurrent_transfers",
        )

    @property
    @override
    def concurrency_limit(self) -> int:
        return self._max_concurrent_transfers

    def _warmup_sessions(self, file_count: int, *, concurrent: bool) -> int:
        """How many pooled sessions a batch of *file_count* will spend AT ONCE.

        What `_warmup_for_transfer` pre-opens, and it is the fan-out that sizes
        it, not the file count: a batch never has more than
        `concurrency_limit` transfers in flight, so a session warmed past the
        cap is a telnet login handshake for a transfer that cannot start until
        another has finished and freed its session.

        `concurrent=False` answers 1, and that one matters most. The flag
        exists to keep a host off a burst it cannot take, and a warm-up that
        still fired one handshake per file would deliver exactly that burst —
        the transfers serialized, the load not.
        """
        if not concurrent:
            return 1
        return min(file_count, self.concurrency_limit)

    @override
    @classmethod
    def create(cls, ctx: "TransferContext") -> "NcFileTransfer":
        if ctx.connections is None:
            raise ValueError(
                "NcFileTransfer requires a connections manager on the transfer context"
            )
        if ctx.exec_cmd is None:
            raise ValueError("NcFileTransfer requires exec_cmd on the transfer context")
        if ctx.get_local_ip is None:
            raise ValueError("NcFileTransfer requires get_local_ip on the transfer context")
        if ctx.nc_options is None:
            raise ValueError("NcFileTransfer requires nc_options on the transfer context")
        # Threaded through rather than validated like the four above: a ctx
        # without a userland still builds a working backend, it just builds one
        # whose listeners run uncapped. Rejecting it here would overstate the
        # requirement — the cap is a backstop, not a dependency.
        return cls(
            connections=ctx.connections,
            name=ctx.host_name,
            transfer=ctx.transfer,
            nc_options=ctx.nc_options,
            get_local_ip=ctx.get_local_ip,
            exec_cmd=ctx.exec_cmd,
            max_filename_len=ctx.max_filename_len,
            userland=ctx.userland,
            spawn_cmd=ctx.spawn_cmd,
        )

    @property
    def _nc_exec(self) -> str:
        return self._nc_options.exec_name

    @property
    def _nc_port(self) -> int:
        return self._nc_options.port

    @property
    def _nc_port_strategy(self) -> "NcPortStrategy":
        return self._nc_options.port_strategy

    @property
    def _nc_port_cmd(self) -> str | None:
        return self._nc_options.port_cmd

    @property
    def _nc_listener_check(self) -> "NcListenerCheck":
        return self._nc_options.listener_check

    @property
    def _nc_listener_cmd(self) -> str | None:
        return self._nc_options.listener_cmd

    @property
    def _nc_listener_prefix(self) -> str:
        """Return the hard-cap prefix at :data:`_NC_LISTENER_HARD_CAP_S`.

        See :meth:`_listener_prefix_for`.
        """
        return self._listener_prefix_for(_NC_LISTENER_HARD_CAP_S)

    def _listener_prefix_for(self, cap_s: int) -> str:
        """Shell prefix giving the remote listener a hard lifetime cap of *cap_s* seconds.

        The reap on otto's error paths is the primary defence, and it handles
        every case where otto is alive to run it. This covers the one case it
        cannot: otto being killed outright, or the SSH channel dying, after the
        listener is up. Nothing on the remote side would then end it — OpenBSD
        netcat ignores ``-w`` for listeners — and the process holds its port
        until someone finds it. On the lab bed that took three days and six
        listeners before anyone did.

        Deliberately NOT ``listener_timeout``. That is 30s by default, and a
        cap on the *whole* listener lifetime at 30s would sever an established
        transfer of any real size mid-stream, turning a slow copy into a
        silently truncated file. This cap exists to convert "forever" into
        "finite", so it only has to be shorter than "nobody notices for days" —
        an hour does that while being far longer than any legitimate transfer
        on a lab network.

        Keyed on the CALLING CONVENTION, not the binary's name. That something
        called ``timeout`` exists does not say which of two spellings it
        speaks:

        ``SECS PROG``
            GNU coreutils and BusyBox from 1.31.0.
        ``-t SECS PROG``
            BusyBox up to 1.28.1, which reads a bare leading number as the
            PROGRAM. Getting it wrong there builds ``timeout 3600 nc -l``, the
            applet fails to exec ``3600``, and the listener never starts — the
            backstop becoming an outage, strictly worse than no backstop.

        The answer comes from :attr:`~otto.host.userland.Userland.timeout_style`
        and from nowhere else. This method used to embed a shell probe of its
        own, which was correct but private — a sixth answer to a question five
        sibling capabilities already resolve, cache and log through the
        userland layer, and so a divergence waiting to happen.

        **Resolution is this method's precondition, and it is synchronous.**
        Every ``Userland`` capability raises if it is read before ``resolve()``
        has been awaited, and there is no awaiting from here, so the error is
        allowed to propagate rather than being caught and answered "no cap": a
        silent fallback would reinstate the divergence the mapping removes, on
        the path where the cap is the only defence left. What keeps it from
        firing is :meth:`prepare`, which resolves the userland as its FIRST
        statement — ahead of its own early return, so a host with both nc
        strategies declared resolves too — and which every spawning path
        reaches through ``_warmup_for_transfer``. Both halves are pinned in
        ``tests/unit/host/test_transfer_nc_listener_reap.py``.

        **On a terminal, the cap takes the listener out of its session's reach.**
        This is GNU ``timeout``, which calls ``setpgid(0,0)``; BusyBox's stays
        in its caller's group. The exec frame runs the command in a subshell,
        whose process group is the one the terminal signals, so GNU ``timeout``
        and its ``nc`` leave it: neither a Ctrl-C nor the hang-up of the
        session ends them. Measured on a pty running bash. ``--foreground``
        would keep them in reach, but BusyBox has no such option and
        ``timeout_style`` does not tell the two apart (#2549).
        While otto is alive :meth:`_cancel_and_reap` ends the listener; an
        otto that was killed leaves it until this cap (#2548).

        **Degrades to empty in FOUR cases, not three.** The device has no
        ``timeout``; it has one whose style this build was never taught; no
        userland is wired up at all; or — the one that is new, and the one
        with no analogue before this — the userland's probe round could not be
        ASKED. ``timeout_style``'s cannot-ask default is ``absent``, so a host
        that HAS a working ``timeout`` spawns an uncapped listener whenever its
        probes were refused, and ``Userland._RETRY_COOLDOWN_S`` holds that for
        up to a minute. The refusal that causes it is sshd at its
        ``MaxSessions`` ceiling, which is the very condition a bulk transfer's
        own fan-out creates.

        Which baseline that "degrades to" is measured against matters, because
        there are two. Before the CAP existed there was no cap, and the
        sentence is true. But the cap's first implementation resolved the
        convention IN-BAND — a shell one-liner spliced into the spawn command
        itself — so it cost nothing, could not fail independently of the spawn,
        and was lost only when the device genuinely had no usable ``timeout``.
        Against THAT baseline the fourth case is a regression, and this
        docstring used to claim a parity it no longer has.

        Shipped as it stands because the blast radius is narrow and the
        direction is safe: it needs the probe round refused AND otto to die
        during that transfer window, and no cap is a stale listener while a
        WRONG cap (``timeout 3600`` on a ``-t`` host) is a transfer that never
        starts. It is a backstop, not a dependency.

        The third case is no longer the production state.
        :class:`~otto.host.unix_host.UnixHost` builds one ``Userland`` per host
        and passes it on the ``TransferContext``, so a registry-built backend
        always has a resolver and the cap is live wherever the device's
        ``timeout`` can carry it. ``None`` survives only for a backend
        constructed directly with no host behind it, which is why
        :meth:`__init__` makes the argument required — the degraded path
        should be chosen, never inherited by omission.

        Costs nothing at spawn time: the convention was resolved once, when the
        host's userland was, so this is a dict lookup rather than the extra
        fork of ``true`` per listener the embedded probe used to pay. That
        saving and the fourth degradation case are the same trade seen from
        its two ends.

        The host class this rescues is no longer narrower than "BusyBox", and
        it used to be: BusyBox's own ``nc`` applet wants ``-l -p PORT`` and has
        no ``-N``, which is what otto emitted, so this cap covered a device otto
        could not drive anyway and its only beneficiary was an old-BusyBox
        userland with an OpenBSD-style netcat installed alongside (Alpine <=
        3.8, OpenWrt <= 18.06). Since 2026-08-25 every listener here is spelled
        the applet's own way, so the applet is in the class this covers.
        """
        if self._userland is None:
            return ""
        style = _TIMEOUT_STYLE_PREFIXES.get(self._userland.timeout_style)
        return "" if style is None else style.format(cap=cap_s)

    def _listener_command(
        self, port: int, redirect: str, *, cap_s: int = _NC_LISTENER_HARD_CAP_S
    ) -> str:
        """Spell the remote listener on *port*, its streams as *redirect* says, capped at *cap_s*.

        The one place a listener is spelled. ``-l -p PORT`` is the one
        listener form every measured netcat accepts (OpenBSD 1.226 and every
        BusyBox matrix row); :doc:`/cli/host/netcat-compatibility` lists every
        netcat the bed runs it with. It carries no ``-w``: once a client has
        connected, an inter-chunk gap longer than ``-w`` ends the connection
        on most netcats with status 0 and a partial file, so ``-w`` would cut
        exactly a stalled transfer. The command is a plain foreground job,
        which the cap's prefix needs (see :meth:`_listener_prefix_for`).
        """
        return f"{self._listener_prefix_for(cap_s)}{self._bare_listener_command(port)} {redirect}"

    def _bare_listener_command(self, port: int) -> str:
        """Spell the listener on *port* as :meth:`_listener_command` does, uncapped and bare.

        What a user types on the host to try the listener otto runs.
        """
        return f"{self._nc_exec} -l -p {port}"

    # ------------------------------------------------------------------
    # Protocol dispatch (implements BaseFileTransfer's abstract methods)
    # ------------------------------------------------------------------

    @override
    async def run_get(
        self,
        src_files: list[Path],
        dest_dir: Path,
        *,
        progress_factory: TransferProgressFactory | None,
        concurrent: bool = True,
    ) -> dict[Path, Result]:
        return await self._get_files_nc(
            src_files, dest_dir, progress_factory, concurrent=concurrent
        )

    @override
    async def run_put(
        self,
        src_files: list[Path],
        dest_dir: Path,
        *,
        progress_factory: TransferProgressFactory | None,
        concurrent: bool = True,
    ) -> dict[Path, Result]:
        return await self._put_files_nc(
            src_files, dest_dir, progress_factory, concurrent=concurrent
        )

    # ------------------------------------------------------------------
    # Netcat
    # ------------------------------------------------------------------

    @override
    async def prepare(self) -> None:
        """Resolve the userland, then port + listener strategies in one round-trip.

        Runs the presence probe (`nc_scripts.presence_probe`) through `_control_run` so the
        port and listener strategies are resolved up front rather than lazily
        at first-transfer time. Idempotent — a second call with both
        strategies already cached is a no-op.

        Callers use `_warmup_for_transfer` to run this concurrently with
        exec-pool warming; direct callers can invoke `prepare()` alone.

        If the strategy probe itself fails (non-zero exit, malformed output),
        the caches stay unset and the lazy cascades in `_find_free_port_auto` /
        `_resolve_listener_strategy` still kick in as fallbacks.

        The userland resolves FIRST, and that position is load-bearing rather
        than stylistic: everything below it is skipped whenever both strategies
        are declared, so a resolution placed after the early return would
        happen only on hosts that use `auto` — and `_listener_prefix_for`, which
        is synchronous and cannot resolve on demand, would then raise on a
        perfectly legitimate configuration. `Userland.resolve()` is idempotent,
        concurrency-safe, and never raises for a failed probe, so calling it on
        every prepare costs nothing after the first.
        """
        if self._userland is not None:
            await self._userland.resolve()
        port_auto = self._nc_port_strategy == CONTROL_AUTO and self._resolved_port_strategy is None
        listener_auto = (
            self._nc_listener_check == CONTROL_AUTO and self._resolved_listener_check is None
        )
        if not (port_auto or listener_auto):
            return
        async with self._prepare_lock:
            # Re-check under the lock — another coroutine may have finished
            # while we waited.
            port_auto = (
                self._nc_port_strategy == CONTROL_AUTO and self._resolved_port_strategy is None
            )
            listener_auto = (
                self._nc_listener_check == CONTROL_AUTO and self._resolved_listener_check is None
            )
            if not (port_auto or listener_auto):
                return
            result = await self._control_run(_PRESENCE_PROBE)
            if result.retcode != 0:
                _logger.debug(
                    f"{self._name}: strategy probe failed (retcode={result.retcode}, "
                    f"output={result.output!r}); lazy cascades will resolve"
                )
                return
            parts = result.output.strip().split()
            if len(parts) != 2:  # noqa: PLR2004 — strategy probe output is exactly "port_choice listener_choice" (2 words)
                _logger.debug(
                    f"{self._name}: strategy probe returned malformed output "
                    f"{result.output!r}; lazy cascades will resolve"
                )
                return
            port_choice, listener_choice = parts
            if port_auto and port_choice in _PORT_RUNGS:
                self._resolved_port_strategy = cast("NcPortStrategy", port_choice)
                _logger.debug(f"{self._name}: cached port strategy '{port_choice}' via probe")
            if listener_auto and listener_choice in _LISTENER_RUNGS:
                self._resolved_listener_check = cast("NcListenerCheck", listener_choice)
                _logger.debug(
                    f"{self._name}: cached listener check strategy '{listener_choice}' via probe"
                )

    async def _control_run(self, cmd: str) -> CommandResult:
        """Run an nc control-plane command on the warmest available runner.

        All control-plane work (port-finding, listener probes, the strategy
        probe, remote file-size stats) goes through ``_exec_cmd`` — the same
        exec path the ``nc -l`` listeners use.

        ``_control_lock`` serializes these calls so they reuse a single warm
        pooled session instead of fanning out and each opening a session of
        its own (a login handshake on telnet, a login shell on ssh). It is an
        economy measure, not a correctness one: the exec pool already hands
        *concurrent* callers distinct sessions, so there is no shared-stdin
        corruption to guard against.
        """
        async with self._control_lock:
            return await self._exec_cmd(cmd)

    async def _find_free_port(self) -> int:
        """Find a free port on the remote host using the configured strategy.

        The returned port is added to ``_reserved_ports`` so that concurrent
        transfers don't collide.  Callers must call ``_release_port`` in a
        ``finally`` block once the port is no longer needed.

        The whole scan+reserve sequence runs under ``_port_lock`` — without
        it, two parallel callers both read an empty reservation snapshot and
        both return the same port.
        """
        async with self._port_lock:
            strategy = self._nc_port_strategy
            if strategy == CONTROL_AUTO:
                port = await self._find_free_port_auto()
            else:
                port = await self._find_free_port_pinned(strategy)
            self._reserved_ports.add(port)
            return port

    async def _find_free_port_pinned(self, strategy: NcPortStrategy) -> int:
        """Run the one rung ``nc_options.port_strategy`` pins, and name it if it fails.

        A timeout (``HostUnreachableError``) and a missing ``port_cmd`` (a
        ``ValueError``, a configuration error) pass through unchanged.
        """
        try:
            return await self._find_free_port_with(strategy)
        except HostUnreachableError:
            raise
        except (NcRungToolError, HostCommandError) as e:
            raise NcPortRungError(
                f"The netcat port finder's pinned '{strategy}' rung failed on {self._name}: {e}. "
                "Set nc_options.port_strategy to pin another, or to auto."
            ) from e

    async def _find_free_port_auto(self) -> int:
        """Resolve the port-finding strategy (via the compound probe) and run it.

        First call goes through `prepare()` so both the port and listener
        strategies resolve in one round-trip. The cached rung and the cascade
        are one loop: the cached rung first, then every OTHER rung of
        ``PORT_LADDER`` in its declared order, so no rung runs twice
        in one call and an earlier rung that has recovered since it failed is
        used again. With no cached rung every rung runs in order. The first rung
        that answers is cached. A rung that fails is warned about once per
        transfer backend, naming the option that pins another.

        The cascade exists to survive a host that LACKS a tool, so an
        unreachable host is not a cascade case and stops it: the next strategy
        will not get an answer either, and trying every other rung burns one
        more timeout each before reporting the wrong cause ("all port-finding
        strategies failed", a HostCommandError, for a host that never
        answered). ``NcPortSharedError`` and cancellation stop it too; neither
        is caught here.
        """
        if self._resolved_port_strategy is None:
            await self.prepare()
        cached = self._resolved_port_strategy
        order = [cast("NcPortStrategy", rung.name) for rung in PORT_LADDER]
        if cached in order:
            order.remove(cached)
            order.insert(0, cached)
        errors: list[str] = []
        for at, strategy in enumerate(order):
            try:
                port = await self._find_free_port_with(strategy)
            except HostUnreachableError:  # noqa: PERF203 — per-item resilience
                raise
            except (RuntimeError, ValueError) as e:
                errors.append(f"{strategy}: {e}")
                self._warn_failed_port_rung(strategy, e, another_follows=at + 1 < len(order))
            else:
                if strategy != cached:
                    _logger.debug(f"{self._name}: cached port strategy '{strategy}'")
                self._resolved_port_strategy = strategy
                return port
        self._resolved_port_strategy = None
        raise HostCommandError(
            f"All port-finding strategies failed on {self._name}: "
            + "; ".join(errors)
            + ". Set nc_options.port_strategy to pin one."
        )

    def _warn_failed_port_rung(
        self, strategy: NcPortStrategy, error: Exception, *, another_follows: bool
    ) -> None:
        """Warn that an ``auto`` port-finder rung failed, once per rung per backend."""
        if strategy in self._warned_port_rungs:
            return
        self._warned_port_rungs.add(strategy)
        next_step = "; trying the next rung." if another_follows else "."
        _logger.warning(
            f"{self._name}: the netcat port finder's '{strategy}' rung failed ({error})"
            f"{next_step} Set nc_options.port_strategy to pin another."
        )

    async def _port_by_strategy(self, strategy: NcPortStrategy, run: Runner) -> int:
        """Ask ONE pinned port strategy for a free port, through *run*.

        For a caller that measures a strategy on its own connection and budget
        (the survey). The command and the reader are the transfer's own
        (:meth:`_find_free_port_with`), and the scan starts where a transfer's
        would (:func:`scan_start`), but nothing is reserved and
        ``_control_lock`` is not taken: the port is only looked at, the caller
        binds it or not. A reservation made by a running transfer is still
        excluded from the scan.

        Args:
            strategy: A rung's name, or ``custom`` (which needs ``port_cmd``).
            run: Runs one command and returns its result.

        Returns:
            One port the strategy reports free.

        Raises:
            ValueError: *strategy* is unknown, or ``custom`` without a ``port_cmd``.
            HostCommandError: The strategy's command failed or answered nothing readable.
        """
        return await self._find_free_port_with(strategy, run)

    async def _find_free_port_with(
        self, strategy: NcPortStrategy, run: "Runner | None" = None
    ) -> int:
        """Run one port-finding strategy: a rung of ``PORT_LADDER``, or ``custom``.

        *run* defaults to ``_control_run``, which is what a transfer wants.
        """
        run = run or self._control_run
        if strategy == CONTROL_CUSTOM:
            return await self._find_free_port_custom(run)
        rung = _PORT_RUNGS.get(strategy)
        if rung is None:
            raise ValueError(f"Unknown port strategy: {strategy}")
        if not rung.scans:
            # The kernel picks the port: no scan start is drawn, no reservation read.
            return await run_port_rung(rung, run, base_port=self._nc_port, reserved="")
        return await run_port_rung(
            rung, run, base_port=self._scan_start(), reserved=self._reserved_str()
        )

    def _reserved_str(self) -> str:
        return " ".join(str(p) for p in self._reserved_ports)

    def _scan_start(self) -> int:
        """Where this backend's scan starts (see :func:`scan_start`)."""
        return scan_start(self._nc_port)

    async def _find_free_port_custom(self, run: "Runner | None" = None) -> int:
        """Run the user's ``port_cmd``; its stdout must be one port (no sentinel is asked of it)."""
        if self._nc_port_cmd is None:
            raise ValueError("nc_port_strategy is 'custom' but nc_port_cmd is None")
        result = await (run or self._control_run)(self._nc_port_cmd)
        if result.retcode != 0:
            raise _probe_failure(result, f"Custom port command failed: {result.output}")
        return read_value(result.output, _PORT, what="custom port command's port")

    def _release_port(self, port: int) -> None:
        """Remove *port* from the reserved set after a transfer completes."""
        self._reserved_ports.discard(port)

    # ------------------------------------------------------------------
    # Listener check
    # ------------------------------------------------------------------

    async def _wait_for_remote_listener(
        self,
        port: int,
        timeout: float = _NC_LISTENER_READY_TIMEOUT,
        interval: float = _LISTENER_POLL_INTERVAL,
        *,
        listener: "asyncio.Task[Any] | None" = None,
    ) -> None:
        """Poll the remote host until a TCP listener appears on *port*.

        Uses the configured ``nc_listener_check`` strategy to build the
        check command.  The ``auto`` strategy probes for available tools
        once and caches the result.

        Every probe runs through ``_control_run``, which on every term
        serializes control ops onto a single warm pooled session instead of
        opening a login shell session per call.

        The poll interval follows :func:`_listener_poll_interval`.

        AN OWNERSHIP CHECK, NOT A PRESENCE CHECK. The built-in strategies
        print how many listeners hold *port* (see ``nc_scripts``);
        one is ours and ready, none is not yet, and more than one means
        another process bound the same port beside us, which raises
        :class:`NcPortSharedError` at once rather than waiting anything out.
        The ``custom`` strategy is a 0/1 exit by its documented contract and
        cannot count, so it stays a presence check.

        A built-in check is read by :func:`read_rung_answer`, and only a
        count is an answer. A check that timed out, never ran (``retcode``
        -1, otto's own result for a transport that gave no exit status) or
        printed nothing is no answer and is polled again; one whose tool failed raises
        :class:`NcListenerToolError`, and one that printed text that is not
        a count raises :class:`NcListenerAnswerError`, both at once.

        Args:
            port: The remote port the listener binds.
            timeout: How long to poll.
            interval: The poll interval after the first fast polls.
            listener: The spawned listener's task. The wait ends, with no
                further poll, as soon as it has ended; the caller reads how.

        Raises:
            NcPortSharedError: if more than one listener holds *port*.
            NcListenerToolError: if a built-in check's tool failed.
            NcListenerAnswerError: if a built-in check printed text that is
                not a count.
            ConnectionError: if no listener appeared within *timeout*; the
                text names the stage, the rung, the option that pins another
                and, when no poll was answered, that the check never answered.
        """
        strategy = self._nc_listener_check
        if strategy == CONTROL_AUTO:
            strategy = await self._resolve_listener_strategy()
        rung = self._listener_rung(strategy)
        custom = self._custom_listener_cmd(port) if rung is None else ""
        counts = rung is not None
        answered = False

        async def listening() -> bool:
            nonlocal answered
            if listener is not None and listener.done():
                # Ended: the caller reads how, and no further poll is sent.
                return True
            if rung is None:
                return (await self._control_run(custom)).retcode == 0
            try:
                holders = await run_listener_rung(rung, self._control_run, port)
            except _CHECK_OWN_ERRORS as e:
                if isinstance(e, NcRungToolError):
                    raise NcListenerToolError(
                        f"The netcat listener check's '{strategy}' rung failed on "
                        f"{self._name}: {e}. Set nc_options.listener_check to pin another."
                    ) from e
                raise NcListenerAnswerError(
                    f"The netcat listener check's '{strategy}' rung on {self._name} answered "
                    f"with text that is not a count: {e}"
                ) from e
            says = what_the_count_says(holders)
            if says == "no answer":
                return False
            answered = True
            if says == "more than one":
                raise NcPortSharedError(
                    f"Remote port {port} is shared: {holders} listeners hold it, so another "
                    f"process chose it too and the kernel would pick which one gets the stream"
                )
            return says == "one"

        def not_ready() -> str:
            detail = f"not ready within {timeout}s"
            if counts and not answered:
                detail += ", and the check never answered"
            return _nc_wait_failure(
                "remote readiness",
                f"{self._name} port {port}",
                strategy,
                listener,
                detail,
                self._nc_exec,
            )

        try:
            await wait_for_async(
                listening,
                timeout,
                interval=_listener_poll_interval(interval),
                on_timeout=not_ready,
            )
        except WaitTimeoutError as expiry:
            raise ConnectionError(str(expiry)) from None

    def _polled_listener_rung(self) -> str:
        """Return the listener-check rung the readiness wait polls (``auto`` until resolved)."""
        if self._nc_listener_check != CONTROL_AUTO:
            return self._nc_listener_check
        return self._resolved_listener_check or CONTROL_AUTO

    async def _await_remote_listener(
        self, port: int, listener: "asyncio.Task[CommandResult]", label: str
    ) -> Result | None:
        """Wait for this attempt's remote listener; return the attempt's failure, if any.

        Shared by the put and tunnelled-get attempts. A readiness failure that
        a fresh port can change (a timeout, a shared port, an answer that is
        not a count) becomes the attempt's ``Result``, which the retry
        answers. :class:`NcListenerToolError` is not caught: a second port
        would meet the same tool, so it leaves the attempt, whose ``finally``
        reaps the listener, and ``dispatch_per_file`` reports it as the
        file's failed result with its text unchanged.

        A listener that has ended by the time the wait is over -- before the
        first poll, between polls or during the last one -- is judged by
        :meth:`_ended_listener_failure` instead, whatever the wait saw.

        Args:
            port: The remote port.
            listener: The spawned listener's task.
            label: The attempt's subject, e.g. ``put to /dst/file``.

        Raises:
            NcListenerToolError: if a built-in check's tool failed.
            NcListenerExitedError: if the listener ended with a status a
                fresh port cannot change.
        """
        failure: Result | None = None
        try:
            await self._wait_for_remote_listener(
                port, timeout=_NC_LISTENER_READY_TIMEOUT, listener=listener
            )
        except NcListenerToolError:
            raise
        except ConnectionError as not_ours:
            failure = Result(status=Status.Error, msg=f"nc {label}: {not_ours}")
        if listener.done():
            return self._ended_listener_failure(port, listener, label)
        return failure

    def _ended_listener_failure(
        self, port: int, listener: "asyncio.Task[CommandResult]", label: str
    ) -> Result:
        """Return the attempt's failure for a listener that ended before this side connected.

        The one classifier of an ended listener, for put and tunnelled get.
        Status 0 is a listener another process's stream reached (a shared
        port), retried on a fresh port. 126 and 127 raise
        :class:`NcListenerExitedError`, which leaves the attempt unretried.
        Any other status, a command that raised, one that gave no exit
        status and a listener task cancelled from outside are retried, the
        message carrying the status or the cause.

        Args:
            port: The remote port.
            listener: The ended listener's task.
            label: The attempt's subject, e.g. ``put to /dst/file``.

        Raises:
            NcListenerExitedError: for status 126 or 127.
        """
        if listener.cancelled():
            # Cancelled from outside (a session teardown): the attempt itself
            # was not, so this is a retryable failure, not a status.
            return Result(
                status=Status.Error,
                msg=_cancelled_before_start(label, "listener", f"{self._name} port {port}"),
            )
        status, ending = _how_netcat_ended(listener, self._nc_exec, "listener")
        if status == 0:
            return Result(status=Status.Error, msg=_listener_fed_by_another(label, port))
        message = (
            f"nc {label}: the listener on {self._name} port {port} ended before the "
            f"transfer started: {ending}"
        )
        if status in _NC_STATUSES_A_RETRY_MEETS_AGAIN:
            raise NcListenerExitedError(message, status=status)
        return Result(status=Status.Error, msg=message)

    def _connect_failure(
        self,
        label: str,
        port: int,
        local_port: int | None,
        listener: "asyncio.Task[CommandResult]",
        error: ConnectionError,
    ) -> Result:
        """Return the attempt's failure when connecting to the remote listener gave up.

        The one wording for put and get. The stage is named by the route:
        ``connect`` on a direct route, ``forwarded connect`` through a
        tunnel, whose local end *local_port* is named too.

        Args:
            label: The attempt's subject, e.g. ``put to /dst/file``.
            port: The remote port the listener binds.
            local_port: The tunnel's local port, or ``None`` on a direct route.
            listener: The spawned listener's task.
            error: Why the connect gave up.
        """
        where = f"{self._name} port {port}"
        if local_port is None:
            stage = "connect"
        else:
            stage = "forwarded connect"
            where += f" through localhost:{local_port}"
        return Result(
            status=Status.Error,
            msg=f"nc {label}: "
            + _nc_wait_failure(
                stage, where, self._polled_listener_rung(), listener, str(error), self._nc_exec
            ),
        )

    async def _attempt_twice(self, attempt: Callable[[], Coroutine[Any, Any, Result]]) -> Result:
        """Run *attempt*; if it fails, run it once more on a fresh port.

        The put and tunnelled-get paths' one retry, for the listener-readiness
        race. A failure a second try cannot change is raised out of the
        attempt instead and never reaches here, and a refusal decided before
        any attempt (a stat that says the file cannot be sent) is returned by
        the caller without calling this. So every failure here is a second
        network attempt's, and its message says two attempts were made.
        """
        result = await attempt()
        if result.is_ok:
            return result
        _logger.debug(f"{self._name}: NC retry after: {result.msg}")
        result = await attempt()
        if result.is_ok:
            return result
        return Result(status=Status.Error, msg=f"{result.msg} (two attempts were made)")

    async def _get_listener_check_cmd(self, port: int) -> str:
        """Return the shell command string for checking a listener on *port*."""
        strategy = self._nc_listener_check
        if strategy == CONTROL_AUTO:
            strategy = await self._resolve_listener_strategy()
        return self._listener_cmd_for(strategy, port)

    async def _resolve_listener_strategy(self) -> NcListenerCheck:
        """Return the cached listener strategy, running `prepare()` if needed.

        Falls back to walking ``LISTENER_LADDER`` with each rung's ``present``
        test only if `prepare()` couldn't populate the cache (e.g. the compound
        probe failed); the last rung is the fallback and is not tested. This
        keeps a safety net without paying for it on the hot path.
        """
        if self._resolved_listener_check is None:
            await self.prepare()
        if self._resolved_listener_check is not None:
            return self._resolved_listener_check
        *tested, fallback = LISTENER_LADDER
        chosen = fallback
        for rung in tested:
            if (await self._control_run(rung.present)).retcode == 0:
                chosen = rung
                break
        self._resolved_listener_check = cast("NcListenerCheck", chosen.name)
        _logger.debug(f"{self._name}: cached listener check strategy '{chosen.name}'")
        return self._resolved_listener_check

    def _listener_rung(self, strategy: NcListenerCheck) -> ListenerRung | None:
        """Return the ``LISTENER_LADDER`` rung *strategy* names, or ``None`` for ``custom``."""
        if strategy == CONTROL_CUSTOM:
            return None
        rung = _LISTENER_RUNGS.get(strategy)
        if rung is None:
            raise ValueError(f"Unknown listener check strategy: {strategy}")
        return rung

    def _custom_listener_cmd(self, port: int) -> str:
        """Build the user's ``listener_cmd`` for *port*."""
        if self._nc_listener_cmd is None:
            raise ValueError("nc_listener_check is 'custom' but nc_listener_cmd is None")
        return self._nc_listener_cmd.format(port=port)

    def _listener_cmd_for(self, strategy: NcListenerCheck, port: int) -> str:
        """Build the check command for a concrete (non-auto) strategy."""
        rung = self._listener_rung(strategy)
        return self._custom_listener_cmd(port) if rung is None else rung.script(port)

    async def _verify_nc_dest_size(self, dst: Path, expected: int) -> Result | None:
        """Stat the remote destination and verify it matches *expected* bytes.

        Returns ``None`` on success or a failing :class:`~otto.result.Result`
        describing the mismatch. Factored out as a method so tests that
        drive ``_put_files_nc`` with mocked exec_cmd can patch the verify
        step without hand-rolling a stat response.
        """
        verify = await self._exec_cmd(
            f"stat -c %s -- {path_operand(dst)} 2>/dev/null || echo MISSING"
        )
        actual_output = verify.output.strip()
        if actual_output == "MISSING":
            return Result(
                status=Status.Error,
                msg=f"nc transfer to {dst}: destination file missing after listen_task exit",
            )
        try:
            actual = int(actual_output)
        except ValueError:
            return Result(
                status=Status.Error,
                msg=f"nc transfer to {dst}: stat returned unparseable output {actual_output!r}",
            )
        if actual != expected:
            return Result(
                status=Status.Error,
                msg=f"nc transfer to {dst}: expected {expected} bytes, got {actual}",
            )
        return None

    async def _drain_stall_bounded(self, writer: asyncio.StreamWriter) -> None:
        """Await ``drain()``, failing only on a ZERO-progress window.

        ``drain()`` resolves when the transport un-pauses (write buffer back
        under the low-water mark), so a plain ``wait_for`` would impose a
        throughput floor, not a stall bound — a slow-but-healthy link (an
        impaired lab link shapes well below 100 KiB/s) would false-fail.
        Progress is measured directly instead: any window in which the write
        buffer shrank at all re-arms the wait; only a window with no
        observed movement raises. (The buffer gauge is burst-gated by
        socket writability, so this is a narrow throughput floor rather
        than strictly none.)
        """
        transport = writer.transport
        last = transport.get_write_buffer_size()
        while True:
            try:
                await asyncio.wait_for(writer.drain(), timeout=_NC_STALL_TIMEOUT)
            except (asyncio.TimeoutError, TimeoutError):  # noqa: PERF203 — the retry loop IS the semantics
                now = transport.get_write_buffer_size()
                if now >= last:
                    raise
                last = now
            else:
                return

    async def _close_writer_bounded(self, writer: asyncio.StreamWriter) -> None:
        """Close *writer* without letting a wedged channel hang cleanup.

        A stalled transport never flushes, so its graceful close never
        completes — past the bound the transport is aborted, releasing the
        fd, the buffered bytes, and (through a hop) the asyncssh forward
        channel. An ``OSError`` from the close handshake of an
        already-reset peer is logged, not raised: by this point the
        payload's outcome has been decided by the read loop / size checks.
        A healthy-but-glacial final flush (>2s for the sub-high-water tail)
        is sacrificed by the abort as well; PUT's size verify catches that
        and the attempt retries.
        """
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), timeout=_NC_CLOSE_TIMEOUT)
        except (asyncio.TimeoutError, TimeoutError):
            transport = writer.transport
            if transport is not None:
                transport.abort()
        except OSError as exc:
            _logger.debug(f"{self._name}: nc writer close handshake raised {exc!r} (ignored)")

    async def _send_file_stall_bounded(
        self,
        writer: asyncio.StreamWriter,
        src: Path,
        dst: Path,
        total: int,
        handler: TransferProgressHandler | None,
    ) -> Result | None:
        """Send *src* through *writer*, every drain zero-progress-bounded.

        Returns ``None`` on success or the stall ``Result`` — the caller owns
        listener cleanup. The writer is closed on the way out either way,
        with the close handshake itself bounded (a stalled channel wedges
        that too). See ``_NC_STALL_TIMEOUT`` for the race this guards.
        """
        bytes_done = 0
        try:
            with src.open("rb") as f:
                blocks_since_drain = 0
                while True:
                    block = f.read(_NC_BLOCK_SIZE)
                    if not block:
                        break
                    writer.write(block)
                    bytes_done += len(block)
                    blocks_since_drain += 1
                    if blocks_since_drain >= _NC_DRAIN_EVERY:
                        await self._drain_stall_bounded(writer)
                        blocks_since_drain = 0
                    if handler is not None:
                        handler(str(src), str(dst), bytes_done, total)
            await self._drain_stall_bounded(writer)
        except (asyncio.TimeoutError, TimeoutError):
            return Result(
                status=Status.Error,
                msg=(
                    f"nc put to {dst}: no send progress for {_NC_STALL_TIMEOUT}s "
                    f"with {bytes_done} bytes written — abandoning this attempt"
                ),
            )
        finally:
            await self._close_writer_bounded(writer)
        return None

    async def _get_files_nc(
        self,
        src_files: list[Path],
        dest_dir: Path,
        progress_factory: TransferProgressFactory | None = None,
        *,
        concurrent: bool = True,
    ) -> dict[Path, Result]:
        if self._connections.has_tunnel:
            return await self._get_files_nc_tunneled(
                src_files, dest_dir, progress_factory, concurrent=concurrent
            )
        await self._warmup_for_transfer(
            self._warmup_sessions(len(src_files), concurrent=concurrent)
        )
        local_ip = self._get_local_ip()

        # Pre-fetch remote file sizes through `_control_run` — same control-
        # plane path as the port/listener probes (serialized onto one warm
        # pooled session).
        #
        # The size stopped being progress decoration when the read loop below
        # started terminating on it, and the old degrade-to-0 went with that: a
        # 0 would read no bytes, close, and report the empty file as a complete
        # transfer. A file whose size could not be measured is refused instead,
        # here, where nothing has been spawned and nothing has been bound.
        #
        # Which is also why the stat asks for the file TYPE and follows the
        # symlink: a measurement that is not the number of bytes `< {src}`
        # will deliver is no better than no measurement at all. See
        # `_NC_GET_STAT_FORMAT` for the applet-by-applet numbers, and
        # `_nc_get_stat_verdict` for the three refusals they buy.
        sizes: dict[Path, int] = {}
        stat_failures: dict[Path, Result] = {}
        for src in src_files:
            stat_result = await self._control_run(f"{_NC_GET_STAT_FORMAT} -- {path_operand(src)}")
            verdict = _nc_get_stat_verdict(src, stat_result)
            if verdict.is_ok:
                sizes[src] = verdict.value
            else:
                stat_failures[src] = verdict

        async def _get_one(src: Path) -> Result:
            if src in stat_failures:
                return stat_failures[src]
            dst = dest_dir / src.name
            total = sizes[src]
            handler = progress_factory() if progress_factory is not None else None
            _logger.debug(f"{self._name}: NC get {src} -> {dst}")

            verdict = _DirectGetVerdict()

            async def _on_connect(
                reader: asyncio.StreamReader, writer: asyncio.StreamWriter
            ) -> None:
                verdict.on_connect()
                try:
                    # EXACTLY `total` bytes, and then the close -- because the
                    # close is what terminates the sender. Without `-N` a
                    # netcat that has reached EOF on its input keeps the socket
                    # open: measured 2026-08-25 on all six userlands, every one
                    # of them ends the sender on the RECEIVER's close and none
                    # of them ends it on its own, so a loop waiting for EOF is
                    # waiting for something nobody sends.
                    #
                    # Reading against a known N is also what makes an early EOF
                    # legible. Read-to-EOF could not tell a completed transfer
                    # from a killed sender or a link dropped mid-file: both
                    # arrive as a clean FIN, and the short file was reported as
                    # a success.
                    bytes_done = 0
                    with dst.open("wb") as f:
                        while bytes_done < total:
                            # Zero-progress bound, mirroring the tunnelled
                            # arm's. It only became NECESSARY here with
                            # size-termination: "when do we stop" moved from
                            # the sender's FIN to OUR close, so a sender that
                            # delivers fewer than `total` bytes and then waits
                            # for that close -- what every netcat measured
                            # 2026-08-25 does at stdin EOF -- parks this read
                            # with no deadline of its own, never reaches the
                            # close below, strands the remote sender, and
                            # leaves `await send_task` (unbounded by design)
                            # waiting on it. Any received block re-arms the
                            # window.
                            block = await asyncio.wait_for(
                                reader.read(min(_NC_BLOCK_SIZE, total - bytes_done)),
                                timeout=_NC_STALL_TIMEOUT,
                            )
                            if not block:
                                break
                            f.write(block)
                            bytes_done += len(block)
                            if handler is not None:
                                handler(str(src), str(dst), bytes_done, total)
                    # Above the verdict, not on the success arm: the sender is
                    # waiting on this close whichever way the transfer went. A
                    # `total` of 0 skips the loop and closes immediately, which
                    # the same measurement shows ends the sender just as well.
                    writer.close()
                    if bytes_done < total:
                        verdict.resolve(
                            Result(
                                status=Status.Error,
                                msg=(
                                    f"nc get of {src}: short read -- remote reports {total} "
                                    f"bytes, connection closed after {bytes_done}"
                                ),
                            )
                        )
                        return
                    verdict.resolve(Result(status=Status.Success, value=dst))
                except (asyncio.TimeoutError, TimeoutError):
                    # EXPLICITLY, and above the generic arm below: `str()` of a
                    # TimeoutError is the empty string, so the generic arm
                    # would resolve `done` with a verdict that names nothing.
                    # The close belongs here as much as on every other arm --
                    # it is what ends the sender.
                    with suppress(Exception):
                        writer.close()
                    verdict.resolve(
                        Result(
                            status=Status.Error,
                            msg=(
                                f"nc get of {src}: no data for {_NC_STALL_TIMEOUT}s "
                                f"with {bytes_done} bytes received"
                            ),
                        )
                    )
                except Exception as e:  # noqa: BLE001 — nc server callback; any transfer failure maps to Error result
                    # The close belongs on THIS arm as much as on the others,
                    # and only became load-bearing when `-N` left the spawn: a
                    # sender that has written its bytes is now waiting on our
                    # close and on nothing else, while `await send_task` below
                    # is deliberately unbounded. Without this, a read that
                    # raised mid-stream would reach the caller as a hang
                    # instead of as this error.
                    #
                    # Suppressed because `done` is the ONLY thing that ends the
                    # caller's `await done`: a close that raised here would
                    # strand it, trading this named error for the hang the
                    # close exists to prevent.
                    with suppress(Exception):
                        writer.close()
                    verdict.resolve(Result(status=Status.Error, msg=str(e)))

            # Port 0 lets the OS assign a free port — no collisions when
            # multiple hosts transfer concurrently.  asyncio.start_server
            # returns once the socket is bound, so no sleep is needed.
            server = await asyncio.start_server(_on_connect, "0.0.0.0", 0)  # noqa: S104 — intentional all-interface bind
            port = server.sockets[0].getsockname()[1]
            send_task: asyncio.Task[CommandResult] | None = None
            try:
                # No `-N`, which BusyBox's applet rejects outright -- and
                # since this spawn sends the `unrecognized option` saying so to
                # /dev/null, that rejection used to arrive here as a local
                # server waiting for a peer that had already exited. What `-N`
                # bought (half-close once stdin hits EOF) is bought instead by
                # the receiver closing at `total` bytes, which ends the sender
                # on every userland measured 2026-08-25.
                send_task = asyncio.create_task(
                    self._exec_cmd(
                        f"{self._nc_exec} {local_ip} {port} < {path_operand(src)} 2>/dev/null",
                        # Unbounded on purpose: the command's duration *is* the
                        # transfer, which scales with file size.
                        timeout=float("inf"),
                    )
                )

                send_task.add_done_callback(
                    partial(
                        verdict.on_sender_end,
                        failure=partial(self._sender_ended_failure, src, local_ip, port),
                    )
                )
                result = await verdict.done
                if not send_task.cancelled():
                    await send_task
            except asyncio.CancelledError as exc:
                await self._join_sender_on_cancel(send_task, src, exc)
                raise
            else:
                return result
            finally:
                verdict.close()
                server.close()
                await server.wait_closed()

        return await self.dispatch_per_file(src_files, transfer_one=_get_one, concurrent=concurrent)

    def _sender_ended_failure(
        self, src: Path, local_ip: str, port: int, task: "asyncio.Task[CommandResult]"
    ) -> Result:
        """Return a direct get's failure for a sender that ended without connecting.

        The sender's counterpart of :meth:`_ended_listener_failure`: a task
        cancelled from outside, or how the command ended.
        """
        if task.cancelled():
            return Result(
                status=Status.Error,
                msg=_cancelled_before_start(f"get of {src}", "sender", self._name),
            )
        ending = _how_netcat_ended(task, self._nc_exec, "sender")[1]
        return Result(
            status=Status.Error,
            msg=(
                f"nc get of {src}: the sender on {self._name} ended without "
                f"connecting to {local_ip} port {port}: {ending}"
            ),
        )

    async def _join_sender_on_cancel(
        self,
        send_task: "asyncio.Task[CommandResult] | None",
        src: Path,
        held: asyncio.CancelledError,
    ) -> None:
        """Cancel and join a direct get's sender when the caller was cancelled.

        The sender's remote command is unbounded by design, so it would
        outlive the call; it is joined under the bound an interrupted
        listener reap has, and *held* is re-raised by the caller either way.
        """
        if send_task is None or send_task.done():
            return
        from ...lifecycle import compensate  # only once an interrupt needs it (import budget)

        send_task.cancel()
        await compensate(
            _join_cancelled(send_task),
            timeout=_INTERRUPTED_REAP_TIMEOUT,
            what=f"{self._name}: nc get sender of {src}",
            held=held,
        )

    async def _get_files_nc_tunneled(
        self,
        src_files: list[Path],
        dest_dir: Path,
        progress_factory: TransferProgressFactory | None = None,
        *,
        concurrent: bool = True,
    ) -> dict[Path, Result]:
        """Netcat GET through an SSH hop using a reversed-listener approach.

        The remote host runs ``nc -l -p <port> < <file>`` as a listener that
        sends file data.  Otto connects through an SSH port forward and
        reads the data — same tunnel mechanics as PUT, reversed data flow.

        Every data-phase step carries a zero-progress bound (see
        ``_NC_STALL_TIMEOUT``) and the read is terminated by the size the
        prefetch measured, so a transfer that ends early — the LISTEN-vs-accept
        race among them — surfaces as a fast, attributable short read on the
        attempt, and ``_get_one`` then retries once on a fresh port, mirroring
        ``_put_one``.
        """
        await self._warmup_for_transfer(
            self._warmup_sessions(len(src_files), concurrent=concurrent)
        )
        # Pre-fetch remote file sizes through `_control_run` — see
        # `_get_files_nc` for the rationale, which this path now shares
        # whole: the size TERMINATES the read below, so a file whose size
        # could not be measured has no transfer to bound and is refused here,
        # before a port is reserved or a listener spawned.
        #
        # What that replaces is an `int | None`, a stat failure carried as
        # "no size to vouch against" — an encoding that made sense only while
        # the size was something to CHECK against afterwards. There is nothing
        # to degrade to once it is the terminator. `_NC_GET_STAT_FORMAT`'s
        # `-L` and `%F` are shared whole too: a symlink's own length and a
        # directory's 4096 are both measurements of the wrong thing.
        sizes: dict[Path, int] = {}
        stat_failures: dict[Path, Result] = {}
        for src in src_files:
            stat_result = await self._control_run(f"{_NC_GET_STAT_FORMAT} -- {path_operand(src)}")
            verdict = _nc_get_stat_verdict(src, stat_result)
            if verdict.is_ok:
                sizes[src] = verdict.value
            else:
                stat_failures[src] = verdict

        async def _attempt(src: Path, dst: Path) -> Result:
            total = sizes[src]
            handler = progress_factory() if progress_factory is not None else None

            port = await self._find_free_port()
            # The remote listener sends the file to the first client that
            # connects; how long it may live, and how it is ended on every way
            # out, is `_remote_listener`'s.
            async with self._remote_listener(
                port,
                self._listener_command(port, f"< {path_operand(src)} 2>/dev/null"),
                label="nc get listener reap",
            ) as listen_task:
                not_ready = await self._await_remote_listener(port, listen_task, f"get of {src}")
                if not_ready is not None:
                    return not_ready

                try:
                    local_port = await asyncio.wait_for(
                        self._connections.forward_port(dest_port=port),
                        timeout=_NC_FORWARD_SETUP_TIMEOUT,
                    )
                except (asyncio.TimeoutError, TimeoutError):
                    return Result(
                        status=Status.Error,
                        msg=(
                            f"nc get of {src}: SSH port-forward setup for remote "
                            f"port {port} stalled beyond {_NC_FORWARD_SETUP_TIMEOUT}s"
                        ),
                    )

                try:
                    reader, writer = await _connect_with_retry(
                        "localhost",
                        local_port,
                        timeout=5.0,
                    )
                except ConnectionError as gave_up:
                    return self._connect_failure(
                        f"get of {src}", port, local_port, listen_task, gave_up
                    )

                bytes_done = 0
                try:
                    with dst.open("wb") as f:
                        # EXACTLY `total` bytes, then the close — which is what
                        # ends the listener. Without `-N` a netcat that has
                        # reached EOF on its input holds the socket open
                        # (measured 2026-08-25 on all six userlands), so a loop
                        # waiting for EOF is waiting for something nobody sends.
                        # The close is in this block's `finally`, so it happens
                        # whichever way the loop ends.
                        while bytes_done < total:
                            # Zero-progress bound: an accepted-but-unserviced
                            # connection parks read() forever (probed live);
                            # any received block re-arms the window.
                            block = await asyncio.wait_for(
                                reader.read(min(_NC_BLOCK_SIZE, total - bytes_done)),
                                timeout=_NC_STALL_TIMEOUT,
                            )
                            if not block:
                                break
                            f.write(block)
                            bytes_done += len(block)
                            if handler is not None:
                                handler(str(src), str(dst), bytes_done, total)
                except (asyncio.TimeoutError, TimeoutError):
                    return Result(
                        status=Status.Error,
                        msg=(
                            f"nc get of {src}: no data for {_NC_STALL_TIMEOUT}s "
                            f"with {bytes_done} bytes received — abandoning this "
                            f"attempt"
                        ),
                    )
                finally:
                    # On every way out of the read, and bounded: the close is
                    # what ends the listener now, so skipping it on an error
                    # arm would trade a named failure for a stranded process.
                    # It cannot strand the CALLER either — this path resolves
                    # no future, so a close that raised would still reach
                    # `dispatch_per_file` as this file's Error rather than as a
                    # wait nobody ends.
                    await self._close_writer_bounded(writer)

                # Reading against a known N is what makes an early EOF
                # legible, and it subsumes the check that stood here: EOF at
                # ZERO bytes was failed and every other short read accepted,
                # because a pre-transfer stat cannot tell a file that GREW from
                # a transfer that was severed, and the leniency was the honest
                # answer while the size was only something to compare against
                # afterwards. Terminating ON the size separates them: a grown
                # file delivers the N bytes that were measured and the close
                # discards the rest, so what remains below N is a transfer that
                # ended early — a listener reaped, a hop that dropped, the `-w`
                # idle-kill `_listener_command` leaves out — and each of those
                # used to arrive as Success over a partial file.
                if bytes_done < total:
                    return Result(
                        status=Status.Error,
                        msg=(
                            f"nc get of {src}: short read -- remote reports {total} "
                            f"bytes, connection closed after {bytes_done}"
                        ),
                    )

                # The reader took its `total` bytes and closed, which is
                # what ends the listener, so it should exit now. Bound the wait
                # so one that does not cannot hang us. This is the only bound
                # on that exit — the command carries nothing that ends a
                # listener (see `_listener_command`) — and leaving the block
                # on the timeout branch below reaps it.
                still_up = await self._await_listener_exit(listen_task, port)
                if still_up is not None:
                    return still_up
                return Result(status=Status.Success, value=dst)

        async def _get_one(src: Path) -> Result:
            # Before the retry, as on the direct arm: a stat refusal is
            # decided before any attempt, and a second port would not change
            # it, so it is returned once, unretried.
            if src in stat_failures:
                return stat_failures[src]
            dst = dest_dir / src.name
            _logger.debug(f"{self._name}: NC get (tunneled) {src} -> {dst}")
            return await self._attempt_twice(lambda: _attempt(src, dst))

        return await self.dispatch_per_file(src_files, transfer_one=_get_one, concurrent=concurrent)

    async def _reap_nc_listener(self, port: int) -> bool:
        """Best-effort: make a lingering remote ``nc -l`` exit now; whether it connected.

        ``nc -l ... < /dev/null`` exits as soon as a TCP peer connects and
        then disconnects. When a transfer is cancelled before its real
        sender ever connects, nothing in the spawn ends the listener: it
        carries no ``-w`` at all, and an OpenBSD netcat ignored that option for
        listeners even when otto did pass it. A throwaway connect-and-close
        reaps it now. This is not an optimisation over waiting out a timeout —
        it is the only thing that ends the process at teardown speed, the
        remote ``timeout`` prefix (``_NC_LISTENER_HARD_CAP_S``, an hour, and
        only where the userland has a ``timeout`` -- see
        ``_listener_prefix_for``) being a backstop for otto dying rather
        than a bound anyone waits on.

        Fully best-effort: a cancellation can land while the listener is
        still launching, so ``_connect_with_retry`` is given a short budget
        to catch a not-yet-bound port; if it never appears we simply give up
        (there was nothing to reap).

        Returns:
            ``True`` when the connect succeeded (the close stays best effort),
            ``False`` when no listener could be reached.
        """
        if self._connections.has_tunnel:
            try:
                host = "localhost"
                # Bounded, and the bound is load-bearing rather than tidy: one
                # of the paths that now reaps is the forward-setup timeout
                # itself, so this call can be re-entering the very forward that
                # just stalled. Unbounded, the reap would park there forever and
                # convert a bounded failure into a hang — caught by
                # `test_a_stalled_forward_setup_fails_the_attempt` the moment
                # that branch started reaping. Giving up is the right answer:
                # a listener behind a wedged hop is unreachable by definition,
                # and the remote-side hard cap is what ends it.
                target_port = await asyncio.wait_for(
                    self._connections.forward_port(dest_port=port),
                    timeout=_NC_FORWARD_SETUP_TIMEOUT,
                )
            except Exception:  # noqa: BLE001 — port-forward setup failed or stalled; nothing to reap, silently return
                return False
        else:
            host = self._connections.ip
            target_port = port

        try:
            _, writer = await _connect_with_retry(host, target_port, timeout=2.0)
        except (ConnectionError, OSError):
            return False  # listener never came up — nothing to reap
        writer.close()
        with suppress(asyncio.TimeoutError, OSError):
            await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
        return True

    async def _spawn_listener(
        self,
        cmd: str,
        *,
        on_typed: "Callable[[], None] | None" = None,
        **exec_kwargs: Any,
    ) -> "asyncio.Task[CommandResult]":
        """Start the remote listener *cmd*; its task, once the command has been typed.

        No otto-side timeout: a healthy transfer of any size must not be cut
        off mid-flight, and this task is the only thing that observes the
        transfer finishing. The orphan case is bounded by
        :meth:`_remote_listener`'s teardown instead, and — where the userland
        has a `timeout` (see `_listener_prefix_for`) — by the remote prefix as
        well; never by a netcat option. Through the host's `spawn_cmd` the
        task is returned once the command is typed, so the readiness wait that
        follows does not time the session's open; without one it is spawned
        at once.

        Args:
            cmd: The listener command, from :meth:`_listener_command`.
            on_typed: Passed to the host's spawn, which calls it once the
                command has been written to its session. Without a host spawn
                the task starts at once, so it is called as the task is made.
            **exec_kwargs: Passed to the host's exec on either path (``log``).
        """
        if self._spawn_cmd is not None:
            return await self._spawn_cmd(
                cmd, timeout=float("inf"), on_typed=on_typed, **exec_kwargs
            )
        task = asyncio.create_task(self._exec_cmd(cmd, timeout=float("inf"), **exec_kwargs))
        if on_typed is not None:
            on_typed()
        return task

    @asynccontextmanager
    async def _remote_listener(
        self,
        port: int,
        cmd: str,
        *,
        owns_reservation: bool = True,
        label: str = "nc listener reap",
        on_typed: "Callable[[], None] | None" = None,
        **exec_kwargs: Any,
    ) -> "AsyncGenerator[asyncio.Task[CommandResult], None]":
        """Run the remote listener *cmd* on *port* for the body; end it once on the way out.

        The one listener lifetime: the spawn, one teardown attempt whatever
        the exit, the unforward, and the port's release. The body gets the
        listener's task.

        The teardown is :meth:`_cancel_and_reap`, skipped when the listener
        has given its exit status (:func:`_listener_gave_status`). It is an
        exit, not a step of each branch: a list of branches that reap misses
        the path nobody enumerated, which is how a listener once leaked past a
        bare readiness wait that raised. A cancelled body reaps under
        :data:`_INTERRUPTED_REAP_TIMEOUT`, counted from the call, and
        ``compensate`` re-raises the held cancellation. Any other exit reaps
        with the reap's own bounds, and a cancellation that lands during it is
        held: from then the reap has :data:`_INTERRUPTED_REAP_TIMEOUT` left, so
        a second interrupt neither tears it (stranding the listener) nor waits
        on it without end.

        A cancellation while the host's spawn is awaited hands back no task.
        The spawn has then cancelled its exec, and the exec's stop is best
        effort, so a command already typed gets one bounded reap by port; one
        never typed has nothing to reap.

        The unforward, then the release, run last whatever happened before:
        after the reap, which reaches the listener through the forward, and
        before the port can be handed to another transfer. The port's
        reservation says who owns its forward: a caller that reserved nothing
        leaves the forward alone while a transfer holds the port's
        reservation, since that transfer's data may be flowing through it, and
        the transfer releases it when it ends.

        Args:
            port: The remote port the listener binds.
            cmd: The listener command, from :meth:`_listener_command`.
            owns_reservation: Whether the caller reserved *port* with
                :meth:`_find_free_port`, so it is released here. A caller that
                reserved nothing passes ``False``, so it cannot discard a
                reservation another transfer on this backend holds, nor that
                transfer's forward.
            label: What the reap is called in the warning printed when it is
                abandoned, so the warning says which transfer it was for.
            on_typed: Called once the listener command has been typed on the
                host (see :meth:`_spawn_listener`), so a caller knows a
                listener may be up even when no task is handed back.
            **exec_kwargs: Passed to the host's exec (see :meth:`_spawn_listener`).

        Yields:
            The listener's task.
        """
        # Imported here, not at module scope: a top-level import drags
        # otto.lifecycle onto every CLI --help path (import-budget guard).
        from ...lifecycle import compensate

        what = f"{self._name}: {label} (port {port})"
        typed = False

        def _on_typed() -> None:
            nonlocal typed
            typed = True
            if on_typed is not None:
                on_typed()

        try:
            try:
                listen_task = await self._spawn_listener(cmd, on_typed=_on_typed, **exec_kwargs)
            except asyncio.CancelledError as exc:
                if typed:
                    await compensate(
                        self._reap_nc_listener(port),
                        timeout=_INTERRUPTED_REAP_TIMEOUT,
                        what=what,
                        held=exc,
                    )
                raise
            # Set before the teardown starts, so nothing starts it twice.
            torn_down = False
            try:
                yield listen_task
            except asyncio.CancelledError as exc:
                if not _listener_gave_status(listen_task):
                    torn_down = True
                    await compensate(
                        self._cancel_and_reap(listen_task, port),
                        timeout=_INTERRUPTED_REAP_TIMEOUT,
                        what=what,
                        held=exc,
                    )
                raise
            finally:
                if not torn_down and not _listener_gave_status(listen_task):
                    torn_down = True
                    await compensate(
                        self._cancel_and_reap(listen_task, port),
                        deadline=_INTERRUPTED_REAP_TIMEOUT,
                        what=what,
                    )
        finally:
            # Caching in the transport bounds a forward's leak only where the
            # destination repeats; these transfers run concurrently on
            # distinct ports, so each hands its own forward back. A caller that
            # reserved nothing leaves the forward while this backend holds a
            # reservation for the port: a transfer on this backend owns it then.
            # A transfer on another backend over the same connections (another
            # user's) keeps its reservations elsewhere, so it is not seen here.
            if owns_reservation or port not in self._reserved_ports:
                self._connections.unforward_port(dest_port=port)
            if owns_reservation:
                self._release_port(port)

    async def _cancel_and_reap(self, listen_task: "asyncio.Task[CommandResult]", port: int) -> None:
        """End a listener nobody waits for any more (get or put path), and its task.

        The connect-and-close comes first, and what is waited for is the end
        of the listener's own command: its exit status says that no netcat is
        left. The command is stopped only when that status does not come. The
        stop cannot come first: over telnet it is a Ctrl-C, which a netcat
        under GNU ``timeout`` never gets (see :meth:`_listener_prefix_for`),
        so it used up :data:`_INTERRUPTED_REAP_TIMEOUT` and the close never ran.
        """
        # LEFT OPEN ON PURPOSE, to keep this simple. If one turns out to matter,
        # this is when it happens, what it does and where it is fixed:
        #
        # 1. Through a hop, a close made before the listener has bound its port
        #    is lost: the local forward accepts it all the same. Over telnet
        #    the stop below does not reach netcat either, so the listener stays
        #    until its cap and holds its port. Fix: a stop that reaches it
        #    (#2549); or repeat the close in `_end_by_close` until the listener
        #    has given its status.
        # 2. The same early close, and the session dies before the stop: same
        #    result. Fix: a hang-up that reaches netcat (#2548).
        # 3. `asyncio.wait_for` on Python 3.10 and 3.11 drops a cancellation
        #    that lands in the loop turn its await finishes. In
        #    `_reap_nc_listener` and `_connect_with_retry` the teardown then
        #    runs on for some seconds, and an interrupted `probe` may go on.
        #    Fix: `otto.cancel_safe.await_within` there and around the survey's
        #    own steps (#1322), closing a connection that was made in that turn.
        # 4. A forward that hangs holds the close for the whole
        #    `_INTERRUPTED_REAP_TIMEOUT`, and the stop comes after it, so the
        #    teardown can take about ten seconds. Fix: start the stop while
        #    the close is still waiting.
        # 5. A firewall lets telnet through and not netcat's port: no close can
        #    arrive, and over telnet the stop does not either, so the listener
        #    stays until its cap. Fix: a stop that reaches it (#2549).
        # 6. A host class with its own `exec` does not say when a command was
        #    typed. A put cancelled before that can still type it here, which
        #    empties the destination file, as a put cancelled a moment later
        #    does anyway. Fix: stop the command first when nothing says that
        #    it was typed.
        if _listener_gave_status(listen_task):
            # Nothing to reap: our nc already accepted and exited. Matters on
            # the GET empty-transfer branch, the DESIGNED recovery for the
            # accept-window race — without this it burns a full
            # `_connect_with_retry` against a closed port on every retry. A
            # task that was cancelled, raised or gave no exit status says
            # nothing about the remote netcat, so it is still reaped.
            return
        try:
            with suppress(Exception):
                await self._end_by_close(listen_task, port, timeout=_END_BY_CLOSE_BOUND)
        finally:
            if not _listener_gave_status(listen_task):
                listen_task.cancel()
                await _join_cancelled(listen_task)

    async def _end_by_close(
        self, listener: "asyncio.Task[CommandResult]", port: int, *, timeout: float
    ) -> bool:
        """Connect to *port* and close, then wait up to *timeout* for the *listener* to end.

        Nothing is cancelled; the caller reads the listener's end off its
        task. A connect that failed on a direct route waits for nothing: no
        connection reached the listener, so nothing would end it. Through a
        hop the connect reaches a local forward before anything remote
        answers, so it proves nothing either way and the wait follows.

        Returns:
            Whether the connect succeeded.
        """
        connected = await self._reap_nc_listener(port)
        if connected or self._connections.has_tunnel:
            await asyncio.wait({listener}, timeout=timeout)
        return connected

    async def _await_listener_exit(
        self, listener: "asyncio.Task[CommandResult]", port: int
    ) -> Result | None:
        """Wait for the *listener* to exit once its transfer's connection is closed.

        Bounded by ``nc_options.listener_timeout``: returns the attempt's
        failure when it has not exited by then or its command timed out,
        ``None`` when it has, and raises what else its command raised. The
        task is never cancelled here, neither on that timeout nor by a
        cancellation of the caller: how a listener still running is ended is
        :meth:`_cancel_and_reap`'s alone.
        """
        bound = self._nc_options.listener_timeout
        with suppress(asyncio.TimeoutError, TimeoutError):
            done, _ = await asyncio.wait({listener}, timeout=bound)
            if done:
                listener.result()
                return None
        return Result(
            status=Status.Error,
            msg=(
                f"nc listener on port {port} did not exit within {bound}s of transfer end "
                f"(orphaned listener — likely a remote port collision)"
            ),
        )

    async def _measure_listener_checks(
        self,
        run: Runner,
        checks: "Sequence[ListenerRung]",
        into: NcListenerMeasurement,
        *,
        cap_s: int,
    ) -> None:
        """Open a listener on ``into.port``, ask *checks* how many hold it, and close it.

        Three steps, each filling *into* as it runs. *Open*: the listener
        command a put uses, with every stream dropped and capped at *cap_s*,
        spawned unlogged through :meth:`_remote_listener`. *Count*: rounds of
        *checks*, in order, on the readiness wait's timeout and interval
        schedule, until one counts at least one, the command has ended or
        the timeout passes; those rounds only establish that the listener is
        up. Unless the command has ended, one more complete round is asked,
        and its answers are the result, so a check that answered zero a
        moment before the bind is not called blind. That round is asked after
        a timeout too; its answers then sit beside ``into.timed_out``, which
        still says no check counted the listener in time. *Close*: connect to the
        port and close, which ends a ``nc -l``, then wait for the command,
        bounded by :data:`_INTERRUPTED_REAP_TIMEOUT`. Nothing is cancelled
        first: this is the normal path. An end the close could not confirm
        (the command raised, gave no exit status or did not end in time) is
        followed by :meth:`_remote_listener`'s own teardown, which reaps again:
        such an end may be a lost transport with the remote listener still up.
        A close that could not connect on a direct route waits for nothing:
        no connection reached the listener, so nothing would end it.

        No check is asked once the command has ended, in either step.

        No transfer permit is held and nothing is reserved: the caller chose
        the port and no transfer runs here.

        Args:
            run: The runner for each check (the caller bounds each one).
            checks: The listener checks to ask, in ladder order.
            into: Filled as the steps run; ``into.port`` is the port.
            cap_s: The listener's remote lifetime cap, in seconds.

        Raises:
            Exception: Whatever *run* raises other than a check's own error
                (:class:`NcRungToolError`, ``CommandValueError``), after the
                listener's teardown.
        """
        if self._userland is not None:
            # The lifetime cap's spelling needs it; a transfer's warm-up
            # otherwise provides it.
            await self._userland.resolve()
        into.capped = bool(self._listener_prefix_for(cap_s))
        into.bare_command = self._bare_listener_command(into.port)

        def typed() -> None:
            into.spawned = True

        async with self._remote_listener(
            into.port,
            self._listener_command(into.port, _ALL_STREAMS_DROPPED, cap_s=cap_s),
            owns_reservation=False,
            label="nc listener measurement reap",
            on_typed=typed,
            log=LogMode.NEVER,
        ) as listener:
            await self._count_until_up(run, checks, into, listener)
            for check in checks:
                if listener.done():
                    break
                into.answers[check.name] = await _ask_listener_check(check, run, into.port)
            if listener.done():
                into.ended_early = True
            else:
                connected = await self._end_by_close(
                    listener, into.port, timeout=_INTERRUPTED_REAP_TIMEOUT
                )
                if connected and not self._connections.has_tunnel:
                    # Through a hop the connect reaches a local forward
                    # before anything remote answers, so it proves nothing.
                    into.was_up = True
            into.end_confirmed = _listener_gave_status(listener)
            if listener.done() and not listener.cancelled():
                into.exit_status, into.ending = _how_netcat_ended(
                    listener, self._nc_exec, "listener"
                )
            if into.counted_early or any(
                isinstance(n, int) and what_the_count_says(n) in _COUNTED
                for n in into.answers.values()
            ):
                into.was_up = True
            if not into.ended_early and into.exit_status == 0:
                # It ended with status 0 only after the close: it served that connection.
                into.was_up = True

    async def _count_until_up(
        self,
        run: Runner,
        checks: "Sequence[ListenerRung]",
        into: NcListenerMeasurement,
        listener: "asyncio.Task[CommandResult]",
    ) -> None:
        """Ask rounds of *checks* until one counts the listener, it has ended, or time is up.

        Counts of one or more go to ``into.counted_early``; a timeout sets
        ``into.timed_out``. A check's own error is no count here and is not
        kept: only the complete round's answers are the result. No check is
        asked once the command has ended.
        """

        async def up() -> bool:
            for check in checks:
                if listener.done():
                    return True
                count = await _ask_listener_check(check, run, into.port)
                if isinstance(count, int) and what_the_count_says(count) in _COUNTED:
                    into.counted_early[check.name] = count
            return bool(into.counted_early) or listener.done()

        into.waited_s = _NC_LISTENER_READY_TIMEOUT
        try:
            await wait_for_async(
                up,
                into.waited_s,
                interval=_listener_poll_interval(_LISTENER_POLL_INTERVAL),
                # Required by wait_for_async; the timeout is recorded, never raised.
                on_timeout="",
            )
        except WaitTimeoutError:
            into.timed_out = True

    async def _put_files_nc(
        self,
        src_files: list[Path],
        dest_dir: Path,
        progress_factory: TransferProgressFactory | None = None,
        *,
        concurrent: bool = True,
    ) -> dict[Path, Result]:
        # Fire strategy-probe + pool-warming concurrently so the
        # first-transfer handshakes don't stack up serially on the critical
        # path. On a warm host this is a no-op.
        await self._warmup_for_transfer(
            self._warmup_sessions(len(src_files), concurrent=concurrent)
        )

        async def _attempt(src: Path, dst: Path) -> Result:
            # Use an ephemeral port on the remote side so multiple host objects
            # targeting the same IP don't collide.  `_find_free_port` holds a
            # lock so concurrent callers can't both reserve the same port.
            port = await self._find_free_port()
            # If a racing process bound the same port first, our sender's
            # bytes go to *its* listener and ours never gets a connection.
            # How long ours may live, and how it is ended on every way out, is
            # `_remote_listener`'s.
            async with self._remote_listener(
                port,
                self._listener_command(port, f"< /dev/null > {path_operand(dst)} 2>/dev/null"),
                label="nc put listener reap",
            ) as listen_task:
                # Confirm the remote nc is actually listening before we try to
                # connect. Launching nc over SSH (or telnet) can exceed
                # `_connect_with_retry`'s budget on a loaded system; for tunnel
                # paths the local asyncssh listener accepts immediately
                # regardless, hiding the not-yet-listening remote entirely.
                # `_wait_for_remote_listener` routes through `_control_run`,
                # which on every term serializes probes onto one warm
                # pooled session instead of opening a session for each.
                #
                # Caught HERE, not left to `dispatch_per_file`'s per-file
                # wrapper: an exception out of `_attempt` folds into the file's
                # Error without passing `_put_one`, whose fresh-port retry is
                # the whole answer to a port another process shares. Only a
                # failed tool, or a netcat that is missing or cannot be run,
                # leaves the attempt, since no retry can change it.
                not_ready = await self._await_remote_listener(port, listen_task, f"put to {dst}")
                if not_ready is not None:
                    return not_ready
                if self._connections.has_tunnel:
                    try:
                        local_port = await asyncio.wait_for(
                            self._connections.forward_port(dest_port=port),
                            timeout=_NC_FORWARD_SETUP_TIMEOUT,
                        )
                    except (asyncio.TimeoutError, TimeoutError):
                        return Result(
                            status=Status.Error,
                            msg=(
                                f"nc put to {dst}: SSH port-forward setup for remote "
                                f"port {port} stalled beyond {_NC_FORWARD_SETUP_TIMEOUT}s"
                            ),
                        )
                    connect_host = "localhost"
                    connect_port = local_port
                    tunnel_port: int | None = local_port
                else:
                    connect_host = self._connections.ip
                    connect_port = port
                    tunnel_port = None

                # Adaptive retry — connects as soon as the remote nc listener is
                # ready. Allow more time when tunneled (extra hop latency).
                if self._connections.has_tunnel or self._connections.term == "telnet":
                    timeout = 5.0
                else:
                    timeout = 2.0

                try:
                    _, writer = await _connect_with_retry(
                        connect_host,
                        connect_port,
                        timeout=timeout,
                    )
                except ConnectionError as gave_up:
                    return self._connect_failure(
                        f"put to {dst}", port, tunnel_port, listen_task, gave_up
                    )

                total = src.stat().st_size
                handler = progress_factory() if progress_factory is not None else None

                stall = await self._send_file_stall_bounded(writer, src, dst, total, handler)
                if stall is not None:
                    return stall

                # The sender has pushed every byte and closed the socket, so
                # the remote nc should see EOF and exit immediately. If it
                # doesn't, this listener is orphaned (a racing process won the
                # port and took our connection); bound the wait so a never-
                # exiting nc — or a wedged control channel — can't hang the
                # transfer. `-w` does NOT cap an OpenBSD listener; this is the
                # asyncio-level backstop. On timeout, surface an error and let
                # `_put_one`'s retry take another port.
                still_up = await self._await_listener_exit(listen_task, port)
                if still_up is not None:
                    return still_up

                # `_wait_for_remote_listener` only checks socket LISTEN state,
                # not whether nc has entered its accept loop. Under load the
                # kernel can transition to LISTEN a hair before nc is ready to
                # read, and a connection that lands in that window gets dropped
                # — leaving the destination file at size 0 (or missing, if
                # listen_task was cancelled before the shell redirect opened
                # it). Verify the bytes actually arrived so callers can tell a
                # true success from a silent ghost.
                verify_error = await self._verify_nc_dest_size(dst, total)
                if verify_error is not None:
                    return verify_error
            return Result(status=Status.Success, value=dst)

        async def _put_one(src: Path) -> Result:
            dst = dest_dir / src.name
            _logger.debug(f"{self._name}: NC put {src} -> {dst}")
            return await self._attempt_twice(lambda: _attempt(src, dst))

        per_file = await self.dispatch_per_file(
            src_files, transfer_one=_put_one, concurrent=concurrent
        )
        if all(r.is_ok for r in per_file.values()):
            _logger.debug("Finished nc transfers")
        return per_file
