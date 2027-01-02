"""CLI-side logging management for otto.

otto-the-library only *emits* log records (via ``logging.getLogger('otto'…)``)
and never configures handlers — see ``otto.logger``. This module is the
application/CLI side: it configures the ROOT logger's handlers + formatters,
creates each invocation's output directory, and prunes old log directories.

Configuring ROOT (not the ``'otto'`` logger) is what makes capture
zero-registration: a record from ANY logger — otto's own, a project's product
code, a suite module, a third-party library — reaches otto's three sinks by
plain propagation, with no allowlist to keep in sync.

**Context-free** by design (it does not import ``otto.context``):
``create_output_dir`` *creates and returns* the per-run directory; the CLI
records that path on ``OttoContext.output_dir``. These functions are called only
by ``otto/cli/*.py`` (and tests), except :func:`drain_log_queue` and
:func:`direct_terminal`, which code that writes to the terminal's descriptors
or reads from it calls first (both do nothing without the CLI's sinks).

**One writer.** On the CLI path the listener thread is the only thing that
writes to the terminal: :func:`create_output_dir` replaces ``sys.stdout`` and
``sys.stderr`` with proxies that put each finished piece of text on the same
FIFO queue as the log records, so a line logged before a print reaches the
terminal before it. ``rich.print``, ``print``, ``typer.echo`` and tracebacks
need no change at the call site. See ``_QueuedStream``.

Scope guardrail: keep this strictly logging config + the per-run dir's
creation/rotation. It is not a catch-all.
"""

import atexit
import contextlib
import copy
import errno
import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Generator, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from logging import FileHandler, Filter, LogRecord, NullHandler, getLogger
from logging.handlers import QueueHandler, QueueListener
from pathlib import Path
from queue import Queue
from shutil import rmtree
from typing import TYPE_CHECKING, Any, NamedTuple, TypeGuard

from rich.highlighter import NullHighlighter
from rich.logging import RichHandler
from typing_extensions import override

from .. import layout
from ..console import CONSOLE, print_literal
from .formatters import (
    CONSOLE_TRACEBACK_MAX_FRAMES,
    EXC_ID_ATTR,
    TRACE_ATTR,
    RichFormatter,
    _SuppressedPackages,
    capture_exception,
    display_text,
    format_log_time,
)
from .levels import full_level_name

if TYPE_CHECKING:
    from rich.console import (
        Console,
        ConsoleOptions,
        ConsoleRenderable,
        OverflowMethod,
        RenderableType,
        RenderResult,
    )
    from rich.segment import Segment
    from rich.style import Style
    from rich.text import Text
    from rich.traceback import Traceback

# Max wall-clock seconds ``remove_old_logs`` may spend scanning per call — a
# safety valve against stat storms on large/slow (e.g. NFS) trees; a backlog
# drains across subsequent runs.
LOG_ROTATE_BUDGET_SECONDS = 5.0

# The longest a raw descriptor write or a prompt waits for the log queue (see
# drain_log_queue). Ordering is worth a short pause, never a hang: a sink stuck
# on a write costs each such wait this much at most, and the write then goes
# ahead.
DRAIN_TIMEOUT_SECONDS = 2.0

# How often a waiting drain re-checks that the listener thread is still alive.
_DRAIN_POLL_SECONDS = 0.05


@dataclass
class _LogConfig:
    xdir: Path | None = None
    keep_seconds: float | None = None
    rich_log_file: bool = False
    last_output_dir: Path | None = None
    # The directory the CURRENT fan-out writes into, RESOLVED, so a repeated
    # install can tell "the sinks are already here" from "wire a new pair of
    # files" without mistaking a second spelling of one directory for a second
    # directory. Set by install_sinks; distinct from last_output_dir, which is
    # what the CLI prints at exit (in the caller's spelling) and which no
    # embedder path sets.
    sinks_dir: Path | None = None
    # The log level the CURRENT fan-out's two file handlers were built with.
    # Their levels are fixed at construction, so a repeated install that keeps
    # the fan-out has to re-level them itself (see _set_sink_levels).
    sinks_log_level: str | None = None
    listener: QueueListener | None = None
    atexit_registered: bool = False
    console_handler: RichHandler | None = None
    console_log_handler: FileHandler | None = None
    verbose_handler: FileHandler | None = None
    log_level: str | None = None
    show_time: bool = False
    # The root logger's level as found by the first install_console call, so
    # reset() can put it back exactly (None = otto never installed).
    saved_root_level: int | None = None
    # Every logger name apply_library_levels has forced a level on, so reset()
    # can hand them back to NOTSET (inherit root) instead of leaving otto's
    # noise floor behind in a process otto no longer configures.
    floored_loggers: list[str] = field(default_factory=list[str])
    # The [logging.levels] overrides applied so far, so a re-install re-applies
    # them instead of reverting to the bare defaults. See apply_library_levels.
    level_overrides: dict[str, str] = field(default_factory=dict[str, str])
    # Whether sys.stdout and sys.stderr are this module's _QueuedStream proxies.
    # Only the CLI path installs them (create_output_dir); the embedder entry
    # install() never does. A later install that does not ask for them leaves
    # them in place, and reset() puts the real streams back.
    proxy_streams: bool = False
    # The process's own streams, read when the proxies were installed: text is
    # queued only for these (see _QueuedStream.write). None without proxies.
    process_streams: "_ProcessStreams | None" = None
    # The proxies installed, by stream name ("stdout", "stderr").
    stream_proxies: "dict[str, _QueuedStream]" = field(default_factory=dict)
    # The streams whose queued text failed to write, by name: from then on,
    # writes to that stream go to it directly. See _SinkListener.handle.
    dead_routes: "dict[str, _DeadRoute]" = field(default_factory=dict)
    # How many callers hold the terminal for a prompt (see direct_terminal):
    # while one does, the proxies write directly.
    terminal_holds: int = 0


_state = _LogConfig()


def verbose_floor(log_level: str) -> int:
    """Return the root-logger / verbose.log floor: DEBUG when debugging, else INFO."""
    return logging.DEBUG if log_level == "DEBUG" else logging.INFO


OTTO_HANDLER_ATTR = "_otto_installed"
"""Marker attribute on every handler otto installs on the root logger.

Otto detaches ONLY marked handlers (install, re-install, reset) — foreign
root handlers (pytest's caplog/log-cli capture, an embedder's own) keep
receiving records via propagation and are never detached. See spec §3.2.
(``otto test`` filters otto's own records out of pytest's capture handlers:
``otto.suite.plugin.keep_otto_records_out``.)
"""


def _mark(handler: logging.Handler) -> logging.Handler:
    setattr(handler, OTTO_HANDLER_ATTR, True)
    return handler


def _otto_handlers(logger: logging.Logger) -> list[logging.Handler]:
    return [h for h in logger.handlers if getattr(h, OTTO_HANDLER_ATTR, False)]


def _sinks_are_live() -> bool:
    """Whether the CURRENT fan-out can still deliver a record to its files.

    The sink-identity fields (``sinks_dir``, the two file handlers) outlive the
    listener: :func:`shutdown_listener` claims and stops it for an exit path
    and leaves the rest standing. A process that survives that — the force path
    it was written for does not, but an embedder calling it does — is left with
    a stopped fan-out whose bookkeeping still says "the sinks are here", so
    "which directory" is not on its own an answer to "are the sinks working".
    A listener that a caller stopped directly (tests flushing a queue) reads as
    dead here for the same reason: ``QueueListener.stop`` clears its thread.
    """
    return _state.listener is not None and getattr(_state.listener, "_thread", None) is not None


DEFAULT_LIBRARY_LEVELS: dict[str, str] = {
    # Per-operation chatter: "executing <function connect.<locals>.connector…>"
    # / "operation … completed" for every statement the coverage and monitor
    # databases run.
    "aiosqlite": "WARNING",
    # "Using selector: EpollSelector" on every event loop otto opens — four of
    # the eight lines a scaffolded `otto test --log-level DEBUG` writes to
    # verbose.log before this entry existed. What this does NOT cost: every
    # asyncio diagnostic otto's own leak hunts run on — "Task exception was
    # never retrieved", "Unclosed transport", "Unclosed event loop", the
    # slow-callback "Executing <Task…> took N seconds" — is emitted at WARNING
    # or ERROR and is unaffected. Everything below WARNING except the selector
    # line is already gated behind asyncio's own `loop.get_debug()`, which otto
    # never turns on.
    "asyncio": "WARNING",
    # The spec's named offender (§4.1): a per-packet DEBUG trace of every SSH
    # channel, which is why it is here despite emitting nothing in the hostless
    # seeding run — see the docstring below.
    "asyncssh": "WARNING",
}
"""Per-library noise floor applied at install time (spec §4.1).

Overridable per logger in ``settings.toml`` ``[logging.levels]``. The table
decides what ENTERS the funnel; the sinks decide what shows. Unlisted loggers
inherit root, so capture stays zero-registration: the table only quiets or
un-quiets.

How the entries were chosen: ``aiosqlite`` and ``asyncio`` were SEEDED
EMPIRICALLY — each was measured emitting through otto's own dependency tree,
and a library never observed logging gets no entry. ``asyncssh`` is the
exception the spec itself names as the known offender: its traffic only
appears under live SSH load, so a hostless seeding run cannot exercise it, and
its absence from such a run is not evidence against the entry. Re-seed by
measuring; do not delete ``asyncssh`` on a hostless count of zero.

``uvicorn.error`` is deliberately ABSENT though the seeding run saw it emit
at INFO: otto filters one shutdown warning on it (``otto.monitor.server``)
and its INFO lines are wanted output, not noise. ``uvicorn.access`` emits
nothing, because ``MonitorServer`` turns the access log off and logs requests
itself on ``otto.monitor.server``.
"""


def apply_library_levels(overrides: Mapping[str, str] | None = None) -> None:
    """Set per-library logger levels: the defaults, then *overrides* on top.

    *overrides* are REMEMBERED on the state, not just applied: ``install_console``
    re-applies the table on every install, and without the memory a second
    install would quietly put a project's ``[logging.levels]`` back to otto's
    defaults — the one knob the operator set, silently undone. ``reset()``
    forgets them again.

    Records every name it touches so ``reset()`` can hand those loggers back.
    Level names are validated upstream for the CLI path (``LoggingConfigSpec``
    rejects an unknown level name, and the names ``otto`` / ``otto.*``), but the
    embedder entry point of spec §3.4 does not go through that model — so the
    name string is passed to ``setLevel`` as-is, whose own error names the value
    the caller actually wrote.
    """
    if overrides:
        _state.level_overrides.update(overrides)
    merged = {**DEFAULT_LIBRARY_LEVELS, **_state.level_overrides}
    for name, level in merged.items():
        getLogger(name).setLevel(level)
        if name not in _state.floored_loggers:
            _state.floored_loggers.append(name)


def install_console(log_level: str, *, show_time: bool = False) -> None:
    """Attach otto's console handler to the ROOT logger and set the entry floor.

    Runs early (CLI main callback), before any gate that might want to warn —
    from here on a plain ``logger.warning`` anywhere in the process is visible.
    Idempotent: a marked console handler already present is replaced, not
    duplicated.

    This is also where the per-library noise floor is applied
    (:func:`apply_library_levels`, spec §4): root sits at the verbose floor, so
    without it ``--log-level DEBUG`` would admit every dependency's DEBUG
    records into the sinks. The CLI re-applies the same function once project
    settings are parsed, adding each project's ``[logging.levels]`` overrides —
    and because those overrides are remembered on the state, re-installing the
    console afterwards re-applies them rather than reverting to the defaults.
    """
    root = getLogger()
    if _state.saved_root_level is None:
        _state.saved_root_level = root.level
    # Replace a marked console handler, but never a marked QueueHandler:
    # ``install_sinks`` may already have wired the three sinks behind it, and
    # detaching it here would silently stop console.log/verbose.log while the
    # listener kept running.
    for h in _otto_handlers(root):
        if not isinstance(h, QueueHandler):
            root.removeHandler(h)
    previous = _state.console_handler
    # No locals on the console: a logged exception is often routine (a
    # teardown step, an asyncio task nobody awaited, a dashboard request), and
    # a locals panel per frame would bury the terminal. The files keep them.
    # The suppressed packages are shown by location only, as in the files.
    # markup=False: a record is printed as written unless it opts in with
    # ``extra={"markup": True}``, which ``RichHandler`` reads off the record.
    stdout_handler = _ConsoleHandler(
        level=log_level,
        console=CONSOLE,
        show_time=show_time,
        rich_tracebacks=True,
        tracebacks_max_frames=CONSOLE_TRACEBACK_MAX_FRAMES,
        tracebacks_show_locals=False,
        tracebacks_suppress=_SuppressedPackages(),
        markup=False,
        highlighter=NullHighlighter(),
        show_path=log_level == "DEBUG",
        enable_link_path=False,
        log_time_format=format_log_time,
        omit_repeated_times=False,
    )
    _mark(stdout_handler)
    if previous is not None:
        # Carry the suppress filters over. ``attach_console_suppress_filter``
        # hangs _HostFilter/LogMode on the console handler, and a freshly built
        # replacement carries none of them — so without this, "attach a
        # suppress filter, then re-install to raise the level" silently
        # UN-suppresses. Same principle as install_sinks copying the console's
        # filters onto console.log.
        for filt in previous.filters:
            stdout_handler.addFilter(filt)
    if _state.listener is None:
        root.addHandler(stdout_handler)
    else:
        # The sinks are already up, so the console handler hangs INSIDE the
        # listener's fan-out and not on root: adding the new one to root as
        # well would print every record twice (once direct, once through the
        # queue), and leaving the old one in the fan-out would print the OLD
        # one's rendering forever. Swap it where it actually lives. The
        # replacement goes first, matching install_sinks' construction order;
        # a fan-out with no console handler yet (install_sinks ran without an
        # install_console) gains one rather than silently dropping this call.
        # The displaced handler is left to be collected — nothing references
        # it once it is out of both root and the fan-out, and it owns no
        # stream of its own to close (it renders through the shared CONSOLE).
        _state.listener.handlers = (
            stdout_handler,
            *(h for h in _state.listener.handlers if h is not previous),
        )
    root.setLevel(verbose_floor(log_level))
    apply_library_levels()
    _state.console_handler = stdout_handler


def install(
    *,
    log_level: str = "INFO",
    output_dir: "Path | None" = None,
    show_time: bool = False,
    overrides: "Mapping[str, str] | None" = None,
) -> None:
    """Route the process's logging through otto's sinks — the embedder entry.

    ``install_console`` + the noise floor (defaults merged with *overrides*),
    and — when *output_dir* is given — the ``console.log``/``verbose.log``
    fan-out in that directory (created if needed; no rotation, no per-run
    subdirectory: the embedder owns its directory layout). The CLI's own path
    is this same machinery plus per-run directories. Undo with :func:`reset`.

    Safe to call again (spec §3.4 leaves the ordering contract to this entry
    point). A second call SWAPS: the console handler is replaced wherever it
    currently hangs — on root, or inside the listener's fan-out once the sinks
    are up, carrying the suppress filters with it — so a re-install never
    prints a record twice, never strands the file sinks and never silently
    un-suppresses. Naming the directory the sinks already write to keeps them,
    rather than reopening (and, at ``mode="x"``, failing on) files that are
    still open; a *different* directory retires the old fan-out for a new one.
    Both directories are compared RESOLVED, so two spellings of one directory
    are one directory. A changed *log_level* reaches the kept files too: they
    are re-levelled in place, which continues the transcript rather than
    starting a second one. It does so whether or not the call repeats
    *output_dir* — the level knob means the same thing either way; omitting
    the directory leaves WHERE the sinks write alone, not what they admit.

    *overrides* ACCUMULATE across calls: each call merges its table into the
    ones already applied, and only :func:`reset` forgets them. So a second
    install with no *overrides* keeps the first call's, and one that omits a
    logger the first call named does NOT retract that entry — to retract it,
    name the logger with the level you want, or ``reset()`` and install afresh.
    """
    install_console(log_level, show_time=show_time)
    _state.log_level = log_level
    apply_library_levels(overrides)
    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        # RESOLVED on both sides of the comparison below (``install_sinks``
        # stores the resolved form). A caller's spelling is not an identity:
        # ``Path("out")`` and an absolute path to the same directory compared
        # unequal, re-entering install_sinks — which stops the listener and
        # closes the files BEFORE reopening console.log at ``mode="x"``, so
        # the second install raised FileExistsError and left the process with
        # no handlers and no listener at all.
        output_dir = output_dir.resolve()
        if _state.sinks_dir != output_dir or not _sinks_are_live():
            # Liveness, not just identity: after ``shutdown_listener()`` the
            # bookkeeping still names this directory while nothing delivers to
            # it any more, so trusting the directory alone left the console
            # working and both files silently dead (and a dead QueueHandler on
            # root growing a queue nobody drains). ``install_sinks`` REVIVES
            # rather than reopens when the directory matches — see its
            # docstring — so the earlier transcript survives the rebuild.
            install_sinks(output_dir, proxy_streams=False)
        elif _state.sinks_log_level != log_level:
            _set_sink_levels(log_level)
    elif _state.listener is not None and _state.sinks_log_level != log_level:
        # Same re-level, reached without naming the directory again. Omitting
        # *output_dir* says "leave where the sinks write alone", not "leave
        # what they admit alone" — without this the level knob would mean one
        # thing when the call repeats the directory and another when it does
        # not, and the DEBUG the caller just asked for would print on the
        # console while both files silently dropped it.
        _set_sink_levels(log_level)


def _set_sink_levels(log_level: str) -> None:
    """Re-level the CURRENT fan-out's two files for a changed ``log_level``.

    Both re-install paths that KEEP the fan-out — an unchanged directory, and
    a call that names no directory at all — where rebuilding is not an option
    and would be wrong anyway: the two ``FileHandler``s take their level at
    construction, so keeping the fan-out froze ``console.log`` and
    ``verbose.log`` at the first call's level — a record admitted by the new
    root level printed on screen and was dropped by both files under
    ``respect_handler_level=True``. Rebuilding cannot fix that here (the files
    are open, and ``mode="x"`` refuses to reopen them), and truncating them
    would delete the transcript the earlier level already wrote. Setting the
    levels in place continues that one transcript at the new level, which is
    what an embedder raising the level mid-process is asking for.
    """
    if _state.console_log_handler is not None:
        _state.console_log_handler.setLevel(log_level)
    if _state.verbose_handler is not None:
        _state.verbose_handler.setLevel(verbose_floor(log_level))
    _state.sinks_log_level = log_level


def _stop_listener() -> None:
    """atexit-safe: stop the QueueListener once; a no-op if already stopped."""
    shutdown_listener()


def shutdown_listener(*, join_timeout: float | None = None) -> None:
    """Public flush-and-stop for exit paths that bypass atexit.

    ``lifecycle``'s forced exits that leave with ``os._exit`` (a wedged
    synchronous phase, a command whose prompt thread may be writing) skip
    interpreter teardown, so buffered log lines would be lost without an
    explicit stop.
    The listener is claimed (swapped out of module state) before it is
    stopped, so a force-path watchdog racing atexit reduces to one stop and
    one no-op — a plain read-swap under the GIL, adequate for exit paths,
    not a general any-thread guarantee.

    With *join_timeout* the flush is BOUNDED, for force paths that must
    never hang: the sentinel is enqueued only if the queue's mutex is free
    (a wedged producer must never wedge the exit), and the listener thread
    is joined with the timeout instead of forever (a listener stuck on a
    slow sink — e.g. NFS — forfeits its tail of buffered lines).

    Once the listener has stopped (or been given up on), the CLI's stream
    proxies are taken out of ``sys.stdout``/``sys.stderr`` again, and a process
    descriptor whose pipe broke during the run is pointed at ``/dev/null`` so
    the interpreter's exit flush stays quiet. The force path never drains with
    :func:`drain_log_queue`, which takes the queue's mutex blocking.
    """
    listener = _state.listener
    _state.listener = None
    try:
        if listener is None:
            return
        if join_timeout is None:
            listener.stop()
            return
        queue_mutex = getattr(listener.queue, "mutex", None)
        if queue_mutex is not None:
            # Probe, don't block: enqueue_sentinel acquires this mutex. Its
            # critical sections are tiny stdlib bookkeeping that cannot wedge,
            # but the force path's contract is "never hang", so trade the flush
            # away rather than trust that. (A live producer re-taking the mutex
            # between release and enqueue only delays us microseconds.)
            if not queue_mutex.acquire(blocking=False):
                return
            queue_mutex.release()
        listener.enqueue_sentinel()
        thread = listener._thread  # noqa: SLF001 — QueueListener has no bounded stop; join its (stable-since-3.2) thread directly
        if thread is not None:
            thread.join(timeout=join_timeout)
    finally:
        _after_listener_stop()


class _DrainBarrier:
    """A marker :func:`drain_log_queue` puts on the queue; it never reaches a sink.

    The queue is FIFO, so once the listener reaches the marker it has handed
    every record queued before it to every sink. ``_SinkListener.handle``
    sets ``reached`` and stops there.
    """

    __slots__ = ("reached",)

    def __init__(self) -> None:
        self.reached = threading.Event()


def drain_log_queue(timeout: float = DRAIN_TIMEOUT_SECONDS) -> bool:
    """Wait until the sinks have written every log record queued before this call.

    The listener writes the log records, and on the CLI path the text of
    ``sys.stdout``/``sys.stderr`` too, in queue order. Something that writes
    past those two streams (a raw ``os.write`` to the terminal's descriptors) or
    reads from the terminal (a prompt, see :func:`direct_terminal`) calls this
    first, so what was queued before it reaches the terminal first.

    With nothing pending (nothing queued, and nothing the listener has taken
    but not finished) it returns at once. Otherwise it puts a barrier on the
    queue and waits for the listener to reach it. Records queued after the
    call are not waited for, so a thread that keeps logging cannot hold the
    caller back. The listener still calls ``task_done()``
    for the barrier, so ``Queue.join()`` and its count stay consistent.

    It can never hang. It returns at once without a listener, with one that
    was stopped (it has already flushed), with one whose thread has died, and
    on the listener thread itself (a sink that prints), which would otherwise
    wait on its own record. While it waits it re-checks that the listener
    thread is alive, and it gives up after *timeout* seconds when a sink is
    stuck on a write.

    Returns True when everything queued before the call has been written,
    False when it gave up.
    """
    listener = _state.listener
    if not isinstance(listener, _SinkListener):
        return True  # no listener, or one that would hand the barrier to its sinks
    thread = getattr(listener, "_thread", None)
    if thread is None:
        return True  # stopped, which flushed the queue
    if not thread.is_alive() or thread is threading.current_thread():
        return False
    if getattr(listener.queue, "unfinished_tasks", None) == 0:
        # QueueListener calls task_done() only after handling an item, so an
        # item being written still counts as unfinished.
        return True
    barrier = _DrainBarrier()
    # The same put every logging call makes. Like logging itself, it takes the
    # queue's lock, which is not reentrant: a signal handler that logs or
    # drains on a thread already inside Queue.put shares that risk.
    listener.queue.put_nowait(barrier)
    deadline = time.monotonic() + timeout
    while not barrier.reached.wait(min(max(deadline - time.monotonic(), 0), _DRAIN_POLL_SECONDS)):
        if not thread.is_alive() or time.monotonic() >= deadline:
            return False
    return True


# Guards _LogConfig.terminal_holds: a read-modify-write that must not lose a
# count when two threads enter or leave direct_terminal() at once.
_HOLDS_LOCK = threading.Lock()


@contextlib.contextmanager
def direct_terminal() -> Generator[None, None, None]:
    """Hand the terminal to the caller for a prompt: drain the queue, then write directly.

    A prompt (``typer.prompt``, ``typer.confirm``) writes its question through
    ``sys.stdout`` and then blocks in ``input()``, whose own prompt character
    (and, on a terminal, readline itself) goes straight to the descriptor. If
    the question were queued, it could land after readline's output, or after
    the person has started typing. So inside this block the stream proxies
    write directly, after a :func:`drain_log_queue` has put everything queued
    before the block on the terminal first.

    The hand-over is for every thread, not only the caller's: while it lasts,
    any thread's ``print`` (a progress display's refresh, a background
    printer) also writes directly and can overtake a line the listener has not
    written yet. Lines logged during the block still print, from the listener
    thread. So keep the block tight, around the prompt call itself. Holds nest
    (they are counted). A :func:`reset` clears every hold: a block it ran
    inside leaves none behind, and a second block that overlapped it loses its
    hold too, so its writes queue again (the CLI never resets inside a prompt).

    Without the CLI's proxies it only drains, which itself does nothing
    without a listener.
    """
    drain_log_queue()
    held = _state
    with _HOLDS_LOCK:
        held.terminal_holds += 1
    try:
        yield
    finally:
        with _HOLDS_LOCK:
            held.terminal_holds = max(0, held.terminal_holds - 1)


_STREAM_NAMES = ["stdout", "stderr"]

# The first line of the notice a dead route writes to the other stream, in the
# shape of the one ``logging.Handler.handleError`` writes for a failed record.
_CONSOLE_ERROR_NOTICE = "--- console output error ---\n"


@dataclass(frozen=True)
class _ProcessStreams:
    """The streams the process's descriptors 1 and 2 were opened as.

    The proxies queue text only for these: a stream that something else put in
    ``sys.stdout`` (a test's capture, ``CliRunner``, ``redirect_stdout``) is
    written directly, so whoever reads it sees the whole output as soon as the
    write returns. Either may be None (a process started without one), and then
    nothing queues for it.
    """

    stdout: Any
    stderr: Any


def _process_streams() -> _ProcessStreams:
    """Return the process's own streams, read now.

    ``sys.__stdout__`` and ``sys.__stderr__``, never whatever ``sys.stdout`` is
    at the time: under an in-process ``CliRunner`` that is the runner's buffer.
    Read once at each install of the proxies. Tests replace this function to
    name their own buffer as the process stream.
    """
    return _ProcessStreams(stdout=sys.__stdout__, stderr=sys.__stderr__)


@dataclass
class _DeadRoute:
    """A stream whose queued text failed to write, the stream it was, and why."""

    target: Any
    cause: "type[BaseException]"
    silenced: bool = False


class _ConsoleText:
    """A finished piece of text a ``_QueuedStream`` put on the queue for *target*.

    The listener writes it to *target* in queue order, between the log records
    queued around it. It never reaches a log handler, so it is never in
    ``console.log`` or ``verbose.log``.
    """

    __slots__ = ("route", "target", "text")

    def __init__(self, text: str, target: Any, route: str) -> None:
        self.text = text
        self.target = target
        self.route = route


# Attributes a proxy refuses rather than forwarding to the stream it replaced.
# ``rich_proxied_file``: Rich prints to the file a proxy names there, which
# would skip the queue. ``buffer``, ``detach`` and ``raw``: click writes bytes
# to the binary stream under a text stream it finds misconfigured (an ASCII
# locale), which would skip it too; without them it writes text through here.
_NOT_FORWARDED = frozenset({"rich_proxied_file", "buffer", "detach", "raw", "_real", "_route"})


class _QueuedStream:
    """``sys.stdout`` or ``sys.stderr`` on the CLI path: finished text joins the log queue.

    Log records reach the terminal on the listener thread, and the CLI's own
    output (``rich.print``, ``print``, ``typer.echo``, a traceback) is written
    on the thread that prints it. Each write here puts its text on the
    listener's queue instead, behind the records logged before it, so the
    listener is the only thing writing to the terminal and the two come out in
    the order they were produced. A log call still costs only a queue put, and
    so does a print: neither waits for the terminal.

    A write goes straight to the stream this one replaced when queueing it
    could not keep that order or would never deliver it: on the listener
    thread itself (the console handler printing a record), without a running
    listener, while a prompt holds the terminal (:func:`direct_terminal`),
    when the stream replaced is not the process's own (a capture, which its
    reader must find complete as soon as the write returns), once a queued
    write to this stream has failed, or for an empty write (it has nothing to
    order). :meth:`flush` passes through whenever a write would.

    It reads the module's state at every call and holds none of its own, so a
    proxy outlives any rebinding of that state safely. It is a plain class and
    not an ``io.TextIOBase``: that base defines ``encoding`` and ``errors`` as
    properties returning None, which would hide the real stream's. Everything
    else (``isatty``, ``fileno``, ``encoding``, ...) is the replaced stream's,
    except the names in ``_NOT_FORWARDED``. It is hashable and
    weak-referenceable, which click's cache of wrapped streams needs.
    """

    def __init__(self, route: str, real: Any) -> None:
        self._route = route
        self._real = real

    def _queue(self) -> "Queue[Any] | None":
        """Return the queue to put text on, or None when it must be written directly."""
        state = _state
        listener = state.listener
        if not isinstance(listener, _SinkListener) or not _sinks_are_live():
            return None
        thread = listener._thread  # noqa: SLF001 — QueueListener exposes no other "which thread"
        if thread is None or thread is threading.current_thread() or not thread.is_alive():
            return None
        if state.terminal_holds > 0:
            return None
        streams = state.process_streams
        target = getattr(streams, self._route, None) if streams is not None else None
        if target is None or target is not self._real:
            return None
        if self._route in state.dead_routes:
            return None
        queue = listener.queue
        return queue if isinstance(queue, Queue) else None

    def write(self, text: str) -> int:
        """Queue *text* for the listener to write, or write it directly; return its length.

        Only ``str`` is accepted, as a text stream does: click probes a stream
        with ``write(b"")`` to tell a binary one, and must be told this is not.
        Empty text is written directly, never queued: it has nothing to order,
        and a queued one (click probes a new stream with ``write("")`` before
        its first echo) would give the listener a write to fail on before any
        text exists.
        """
        if not isinstance(text, str):
            raise TypeError(f"write() argument must be str, not {type(text).__name__}")
        if not text:
            return self._real.write(text)
        queue = self._queue()
        if queue is None:
            return self._real.write(text)
        queue.put_nowait(_ConsoleText(text, self._real, self._route))
        return len(text)

    def writelines(self, lines: "Iterable[str]") -> None:
        """Write each of *lines* as :meth:`write` would."""
        for line in lines:
            self.write(line)

    def flush(self) -> None:
        """Flush the stream replaced when writes go to it directly; else the listener does."""
        if self._queue() is None:
            self._real.flush()

    def isatty(self) -> bool:
        """Return the replaced stream's answer; False once it is closed."""
        try:
            return bool(self._real.isatty())
        except ValueError:
            return False

    def __getattr__(self, name: str) -> Any:
        if name in _NOT_FORWARDED:
            raise AttributeError(name)
        return getattr(self._real, name)


def _peel(stream: Any) -> Any:
    """Return the stream under every ``_QueuedStream`` layer of *stream*."""
    while isinstance(stream, _QueuedStream):
        stream = stream._real  # noqa: SLF001 — this module's own class
    return stream


def _install_stream_proxies() -> None:
    """Put a ``_QueuedStream`` in ``sys.stdout`` and ``sys.stderr``.

    A proxy already there, left by an earlier install (perhaps put back by a
    nested owner such as a Rich ``Live`` that saved it), is peeled first, so a
    proxy never wraps a proxy. A stream that is None (its descriptor was closed
    when the process started) is left None. The process streams are read
    afresh, and every route starts alive.
    """
    _state.process_streams = _process_streams()
    _state.dead_routes = {}
    proxies: dict[str, _QueuedStream] = {}
    for name in _STREAM_NAMES:
        current = _peel(getattr(sys, name))
        if current is None:
            # No stream at all (the process started with that descriptor
            # closed): a print is a silent no-op, and stays one.
            continue
        proxy = _QueuedStream(name, current)
        setattr(sys, name, proxy)
        proxies[name] = proxy
    _state.stream_proxies = proxies
    _state.proxy_streams = True


def _restore_streams() -> None:
    """Put the replaced streams back in ``sys.stdout`` and ``sys.stderr``.

    Only where a proxy is still installed: something nested that replaced it
    since (a capture, a Rich ``Live``) owns that slot and puts back what it
    saved. A proxy it puts back later finds no listener and writes directly,
    and the next install peels it. Called after the listener has stopped, so
    everything it held has been written.
    """
    for name in _STREAM_NAMES:
        current = getattr(sys, name)
        if isinstance(current, _QueuedStream):
            setattr(sys, name, _peel(current))
    _state.stream_proxies = {}
    _state.process_streams = None
    _state.proxy_streams = False


def _write_console_text(item: _ConsoleText) -> None:
    """Write *item* for the listener; a failure marks its stream's route dead, never raises.

    The failed piece of text is dropped, and later writes to that stream go to
    it directly, so the caller sees the failure as it would have without the
    queue: after ``| head`` closes the pipe, the next print raises
    ``BrokenPipeError`` on the main thread, where Rich's own handling ends the
    command. The other stream keeps its queue. Text still queued for a stream
    whose pipe has closed is dropped without trying it.
    """
    dead = _state.dead_routes.get(item.route)
    if dead is not None and issubclass(dead.cause, (BrokenPipeError, ConnectionResetError)):
        return
    try:
        item.target.write(item.text)
        item.target.flush()
    except Exception as exc:  # noqa: BLE001 — the listener must survive any stream
        if not _left_gone_terminal(item.target, exc):
            _mark_route_dead(item.route, item.target, exc)


def _left_gone_terminal(target: Any, exc: Exception) -> bool:
    """Whether *exc* says that *target*'s terminal is gone; it writes to ``/dev/null`` from then on.

    Unlike a closed pipe, this does not end the command at its next print: the
    hang-up's signal does (:func:`otto.lifecycle.run_command`), and it may
    arrive only after this write, or be ignored.
    """
    if not isinstance(exc, OSError) or exc.errno != errno.EIO:
        return False
    # Function scope, as in _silence_broken_process_streams: a rare failure's path.
    from ..utils import leave_terminal

    try:
        return leave_terminal(target.fileno())
    except (AttributeError, OSError, ValueError):  # no descriptor, or a closed stream
        return False


def _mark_route_dead(route: str, target: Any, exc: Exception) -> None:
    """Record that *route*'s stream failed; say so once on the other stream.

    Silent for a closed pipe (``| head``) or a reset connection, the ordinary
    ends of a reader, and when the other stream has failed too. Otherwise the
    one notice, in the shape ``logging`` uses for a failed record, is the only
    trace of the text dropped, which without the queue would have raised on
    the caller (an ``UnicodeEncodeError`` on an ASCII terminal, say).
    """
    if route in _state.dead_routes:
        return
    _state.dead_routes[route] = _DeadRoute(target=target, cause=type(exc))
    if isinstance(exc, (BrokenPipeError, ConnectionResetError)):
        return
    other = "stderr" if route == "stdout" else "stdout"
    streams = _state.process_streams
    other_target = getattr(streams, other, None) if streams is not None else None
    if other in _state.dead_routes or other_target is None:
        return
    import traceback

    notice = _CONSOLE_ERROR_NOTICE + "".join(
        traceback.format_exception(type(exc), exc, exc.__traceback__)
    )
    try:
        other_target.write(notice)
        other_target.flush()
    except Exception:  # noqa: BLE001, S110 — a notice about a failed stream may itself fail
        pass


def _silence_broken_process_streams() -> None:
    """Point a process descriptor whose pipe broke at ``/dev/null``, once, at stop.

    The interpreter flushes its streams on the way out, and a flush into a
    closed pipe prints ``Exception ignored ... BrokenPipeError``. Rich does the
    same for the main thread's own write (``Console.on_broken_pipe``). Only for
    a route whose stream is the process's real one and whose cause was a
    broken pipe; never mid-run, where the main thread's next write must still
    fail so the command ends.
    """
    for name, route in _state.dead_routes.items():
        if route.silenced or not issubclass(route.cause, BrokenPipeError):
            continue
        real = getattr(sys, f"__{name}__", None)
        if real is None or route.target is not real:
            continue
        route.silenced = True
        # Function scope: this runs only after a broken pipe.
        from ..utils import point_at_devnull

        try:
            point_at_devnull(real.fileno())
        except (OSError, ValueError):
            continue


def _after_listener_stop() -> None:
    """Silence a broken process pipe and put the real streams back, once the listener stopped."""
    _silence_broken_process_streams()
    if _state.proxy_streams:
        _restore_streams()


def _print_output_dir() -> None:
    """atexit-safe: print the final output dir, unless reset() cleared it."""
    if _state.last_output_dir is not None:
        print_literal(f"\nOutput directory: {_state.last_output_dir}", console=CONSOLE)


def reset() -> None:
    """Undo install_console/install_sinks: the public counterpart of install() (spec §3.4/§6).

    Restores the root logger exactly as otto found it: only MARKED handlers are
    detached (a foreign root handler — pytest's capture, an embedder's own —
    is never touched), and root's level goes back to the value the first
    ``install_console`` recorded. Every logger the noise floor (spec §4) forced
    a level on goes back to ``NOTSET`` — inheriting root, which is what an
    otto-free process expects.

    Unregisters atexit callbacks before stopping the listener so that real-exit
    teardown never double-stops a listener or prints a ``None`` output dir.
    """
    atexit.unregister(_stop_listener)
    atexit.unregister(_print_output_dir)
    root = getLogger()
    for h in _otto_handlers(root):
        root.removeHandler(h)
    if _state.saved_root_level is not None:
        root.setLevel(_state.saved_root_level)
    for name in _state.floored_loggers:
        getLogger(name).setLevel(logging.NOTSET)
    _state.floored_loggers.clear()
    _state.level_overrides.clear()
    closed: list[logging.Handler] = []
    if _state.listener is not None:
        # The listener may already be stopped (e.g. a test flushed the queue via
        # ``listener.stop()``). QueueListener.stop() sets ``_thread = None`` and
        # crashes on a second call, so only stop a still-running listener.
        if getattr(_state.listener, "_thread", None) is not None:
            _state.listener.stop()
        for h in _state.listener.handlers:
            h.close()
            closed.append(h)
    # The two log files are closed whether or not a listener still holds them.
    # ``shutdown_listener`` claims the listener and returns, leaving these open;
    # gating the close on the listener therefore dropped two open file handles
    # on the floor here, and the files stayed open until the garbage collector
    # happened to reach them. Exactly once: the fan-out above holds these same
    # objects on the ordinary path.
    for fh in (_state.console_log_handler, _state.verbose_handler):
        if fh is not None and not any(fh is done for done in closed):
            fh.close()
    # After the stop above, so the text the proxies queued has been written.
    if _state.proxy_streams:
        _restore_streams()
    _state.dead_routes = {}
    with _HOLDS_LOCK:
        _state.terminal_holds = 0
    _state.xdir = None
    _state.keep_seconds = None
    _state.rich_log_file = False
    _state.last_output_dir = None
    _state.sinks_dir = None
    _state.sinks_log_level = None
    _state.listener = None
    _state.atexit_registered = False
    _state.console_handler = None
    _state.console_log_handler = None
    _state.verbose_handler = None
    _state.log_level = None
    _state.show_time = False
    _state.saved_root_level = None
    # Belt-and-braces library-citizen state on the 'otto' logger. Nothing sets
    # propagate=False any more (the CLI configures ROOT), so this is a safety
    # line for a caller that bent it, not part of otto's own teardown.
    otto = getLogger("otto")
    otto.propagate = True
    # Restore the library-citizen NullHandler (added by otto.logger.__init__ at
    # import time — idempotent).
    if not any(isinstance(h, NullHandler) for h in otto.handlers):
        otto.addHandler(NullHandler())


def init_cli_logging(
    xdir: Path,
    log_level: str,
    keep_days: float,
    rich_log_file: bool = False,
    show_time: bool = False,
) -> None:
    """Record the CLI invocation's logging config and install the console on ROOT.

    The CLI-facing wrapper around :func:`install_console`: it stores the
    per-invocation state ``create_output_dir``/``install_sinks`` read later
    (xdir, retention, rich-file flag, level, show-time) and installs the
    console handler. It does not touch the ``'otto'`` logger at all — under
    root capture that logger is an ordinary library logger.
    """
    _state.xdir = Path(xdir)
    _state.rich_log_file = rich_log_file
    _state.keep_seconds = keep_days * 24 * 60 * 60
    _state.log_level = log_level
    _state.show_time = show_time
    install_console(log_level, show_time=show_time)


def create_output_dir(command: str, subcommand: str | None = None) -> Path:
    """Create this invocation's output dir, wire the file handler, prune old logs, and return it.

    The caller records it on ``OttoContext.output_dir``.
    """
    if _state.xdir is None:
        raise RuntimeError("init_cli_logging() must run before create_output_dir() (xdir unset)")

    # The one run-dir builder and the one creator (it writes the marker the
    # prune is fenced on). No exist_ok: two runs never share a dir; a missing
    # xdir is created, parents included.
    output_dir = layout.run_output_dir(_state.xdir, layout.RunEntry(command, subcommand))
    layout.make_run_dir(output_dir)
    _state.last_output_dir = output_dir

    # Print the final output dir once at exit (atexit is LIFO; registering this
    # before the listener.stop below keeps it printing last).
    if not _state.atexit_registered:
        atexit.register(_print_output_dir)
        _state.atexit_registered = True

    if _state.keep_seconds is not None:
        remove_old_logs(_state.keep_seconds)

    install_sinks(output_dir, proxy_streams=True)
    return output_dir


class _LogFileHandler(FileHandler):
    """A log file whose formatter learns when a traceback write failed.

    ``StreamHandler.emit`` reports a failed write through ``handleError``
    rather than raising. The formatter has by then counted the exception as
    written to this file, so it is told to forget it, and the next record
    carrying that exception gets the traceback in full rather than a pointer to
    one the file never received.
    """

    @override
    def handleError(self, record: LogRecord) -> None:
        if isinstance(self.formatter, RichFormatter):
            self.formatter.forget_last_write()
        super().handleError(record)


def _make_file_handler(path: Path, level: "int | str", rich: bool) -> FileHandler:
    """Build a log-file handler at *level* with a (optionally rich) ``RichFormatter``."""
    fh = _LogFileHandler(path, mode="x")
    fh.setLevel(level)
    fmt = RichFormatter()
    fmt.rich = rich
    fh.setFormatter(fmt)
    return fh


COMMAND_FAILURE_ATTR = "_otto_command_failure"
"""Marker on the record :func:`record_command_failure` enqueues.

The listener hands a record carrying it to the log files alone, past their
levels; see ``_SinkListener``."""


class _InProcessQueueHandler(QueueHandler):
    """A ``QueueHandler`` that captures a record's exception as data before queueing it.

    The stdlib ``prepare`` readies a record for a queue that may cross a
    process boundary: it formats the message and the traceback into ``msg``
    and drops ``exc_info``. That turns every logged exception into a plain
    traceback before any sink sees it: the console's Rich traceback is lost,
    and a record that opted in to markup would have its traceback read as
    markup by the files (a ``[red]`` in a frame eaten as a style).

    This one merges the message the same way, on the logging thread, so a
    mutable ``%``-argument changed afterwards cannot change what was logged.
    The exception is not flattened and not carried live either:
    :func:`~otto.logger.formatters.capture_exception` turns it into data here,
    on the thread that logged it, where its frames and locals can be read
    safely, and each sink renders that data its own way.
    """

    @override
    def prepare(self, record: LogRecord) -> LogRecord:
        record = copy.copy(record)
        record.message = record.msg = record.getMessage()
        record.args = None
        capture_exception(record)
        return record


def _without_locals(trace: Any) -> Any:
    """Return a copy of a Rich ``Trace`` with every frame's locals dropped.

    Rich draws a locals panel for any frame whose trace carries locals,
    whatever ``show_locals`` says, and the one trace a record carries was taken
    with them for the files.
    """
    from dataclasses import replace

    return replace(
        trace,
        stacks=[
            replace(
                stack,
                frames=[replace(frame, locals=None) for frame in stack.frames],
                exceptions=[_without_locals(group) for group in stack.exceptions],
            )
            for stack in trace.stacks
        ],
    )


_CELL_MEMO: "dict[tuple[Any, ...], tuple[ConsoleOptions, list[list[Segment]]]]" = {}
"""The cells :func:`_kept_cell` has rendered, by what was in them; see there."""

_CELL_MEMO_ENTRIES = 256
"""How many cells are kept: a level each, and at ``DEBUG`` a path per logging call. Past this, all
are dropped."""


def _kept_cell(
    console: "Console",
    options: "ConsoleOptions",
    cell: "_Cell",
    column_style: "Style",
    pad: int,
    render: "Callable[[], list[list[Segment]]]",
) -> "list[list[Segment]]":
    """Return the lines *render* makes of *cell* in its column, rendered once per distinct cell.

    Every line a host prints carries the same level, and rendering that cell
    again for each (wrap, pad, crop) is a fifth of what a console line costs.
    A cell is kept under everything its segments are made from:

    - the text: its characters, its spans and its own settings;
    - every style it names, resolved against the console's theme as it is
      now, with the column's style and the style Rich pads a cell with, so a
      theme pushed or popped mid-run is a different cell;
    - *pad*, the blank columns to its right;
    - *options*, compared whole, which hold the console's width, whether it
      is a terminal, its encoding and Rich's legacy Windows switch.

    What is kept is segments (text and a style), not bytes: the console turns
    them into escape codes on every print, so its colour system and
    ``no_color`` never enter. The lines are shared between rows and must not be
    changed by a caller; segments are immutable.
    """
    from rich.style import Style

    text = cell.text
    null = Style.null()
    get_style = console.get_style
    key = (
        text.plain,
        get_style(text.style, default=null),
        tuple([(start, end, get_style(style, default=null)) for start, end, style in text.spans]),
        text.justify,
        text.overflow,
        text.no_wrap,
        text.end,
        text.tab_size,
        console.tab_size,
        column_style,
        get_style("none", default=null),
        pad,
    )
    kept = _CELL_MEMO.get(key)
    if kept is not None and kept[0] == options:
        return kept[1]
    lines = render()
    if len(_CELL_MEMO) >= _CELL_MEMO_ENTRIES:
        _CELL_MEMO.clear()
    _CELL_MEMO[key] = (options, lines)
    return lines


class _Cell(NamedTuple):
    """One cell of a console row beside the message: the time, the level or the path."""

    text: "Text"
    """One line of printable ASCII, so that its width is its length and nothing measures it."""
    style: str
    """The style Rich gives the cell's column (``log.time``, ``log.level``, ``log.path``)."""
    repeats: bool
    """Whether a run of records shows the same cell, so that rendering it once pays (a level, a
    path); a time differs in every record."""


def _as_wide_as_long(text: "Text") -> bool:
    """Whether a table would make *text*'s column as wide as *text* is long: printable ASCII."""
    plain = text.plain
    return bool(plain) and plain.isascii() and plain.isprintable()


def _is_plain_text(renderable: object) -> "TypeGuard[Text]":
    """Whether *renderable* is a text that leaves its layout to its column.

    Such a text is justified, cut and wrapped as its column says, which is
    what :func:`_text_cell` does. A text with a setting of its own (how it is
    justified, cut, wrapped, ended, how wide its tabs are) is rendered by
    Rich, which knows how each setting meets the column's.
    """
    from rich.text import Text

    return (
        type(renderable) is Text
        and renderable.justify is None
        and renderable.overflow is None
        and renderable.no_wrap is None
        and renderable.tab_size is None
        and renderable.end == "\n"
    )


def _text_cell(
    console: "Console",
    text: "Text",
    width: int,
    pad: int,
    overflow: "OverflowMethod",
    style: "Style",
) -> "list[list[Segment]]":
    """Return the lines of *text* as a table cell *width* wide, *pad* of it blank on the right.

    A table renders a cell by handing a ``Padding`` of it to
    ``Console.render_lines``: the console asks the padding for its segments,
    the padding asks the console for the text's lines, the console asks the
    text, and the lines are split, cut and padded once on the way in and once
    on the way out. For a text (see :func:`_is_plain_text`) each step is a
    public call, made here once and in the same order:

    - ``Text.__rich_console__``: wrap to the column left-justified, join the
      lines, render them. A line of printable ASCII that fits the column is
      not searched for a place to break it; it is padded as wrapping pads it;
    - ``Console.render_lines`` for the padding's child: the padding's style
      (``none``), then ``Segment.split_and_crop_lines`` at the text's width;
    - ``Padding.__rich_console__``: the blanks on the right;
    - ``Console.render_lines`` for the cell: the column's style, then each
      line cut or padded to the cell's width (``Segment.adjust_line_length``,
      which is all the second split does to lines already split).
    """
    from rich.segment import Segment
    from rich.text import Text

    content = width - pad
    plain = text.plain
    lines: Iterable[Text]
    if len(plain) <= content and plain.isascii() and plain.isprintable():
        # One line, no tab, as wide as it is long and no wider than the
        # column: wrapping finds nowhere to break it and leaves it whole, so
        # only the last step of ``Text.wrap`` changes it, the one that pads a
        # left-justified line to the column.
        line = text.copy()
        line.truncate(content, overflow=overflow, pad=True)
        lines = (line,)
    else:
        lines = text.wrap(
            console,
            content,
            justify="left",
            overflow=overflow,
            tab_size=console.tab_size or 8,
            no_wrap=False,
        )
    segments = Text("\n").join(lines).render(console, end=text.end)
    pad_style = console.get_style("none")
    if pad_style:
        segments = Segment.apply_style(segments, pad_style)
    blanks = Segment(" " * pad, pad_style) if pad else None
    cell: list[list[Segment]] = []
    for line in Segment.split_and_crop_lines(
        segments, content, style=pad_style, pad=True, include_new_lines=False
    ):
        if blanks is not None:
            line.append(blanks)
        styled = list(Segment.apply_style(line, style)) if style else line
        cell.append(Segment.adjust_line_length(styled, width, style=style))
    return cell


_ROW_MATCHES: "dict[tuple[Any, ...], bool]" = {}
"""Whether a :class:`_LogRow` renders as Rich's table, by the row's layout (``_LogRow.matches``)."""

_ROW_MATCHES_ENTRIES = 256
"""How many layouts are kept: one per console width and set of cell widths. Past this, all are
dropped and probed again."""


def _probe_messages(width: int) -> "tuple[ConsoleRenderable, ...]":
    """Return the messages a row layout is probed with: each way a message fills its column.

    A short text, padded to its column; a text of words and an unbroken run longer than the
    console, wrapped and folded onto several lines, so every other cell is aligned to the top of
    a taller row; and the same as a renderable that is not a text, rendered through a padding.
    """
    from rich.console import Group
    from rich.text import Text

    short = Text("probe ")
    short.append("styled", "bold")
    long = Text("word " * (width // 5 + 2))
    long.append("x" * (width + 1), "italic")
    return short, long, Group(Text("probe"), long.copy())


class _LogRow:
    """One console row of a record, rendered as Rich's log table renders that row.

    Rich prints a record as a one-row table (``rich.logging.RichHandler.render``),
    and building, measuring and rendering that table is most of what a console
    line costs. Every line a host prints is a record, so a command that prints
    a lot pays it per line. A table measures its cells to size its columns;
    this row has nothing to measure: each cell beside the message (the time,
    the level, the path) is as wide as its text is long, every column but the
    row's last is followed by one blank, and the message column takes the rest
    of the console. So the row renders the same cells with the calls a table
    makes for a row (the cell's padding, ``Console.render_lines`` at the
    column's width with the column's style, ``Segment.set_shape``) and yields
    the same segments, without the table.

    The widths are the table's only while every column fits. A console with no
    column left for the message makes the table shrink its columns, so there
    the row yields *table*, the table itself.

    How a table lays out a log row is Rich's own (``RichHandler`` builds it in
    a private module), so the row is not trusted to match it because Rich is
    a given version: the first row of each layout is checked against the
    table (:meth:`matches`), and a layout whose rows differ is left to the
    table for the rest of the process.
    ``tests/unit/logger/test_console_row.py`` holds this row to the table's
    bytes, on a terminal and off one, at every width and column layout.
    """

    __slots__ = ("before", "message", "path", "table")

    def __init__(
        self,
        before: "tuple[_Cell, ...]",
        message: "ConsoleRenderable",
        path: "_Cell | None",
        table: "Callable[[ConsoleRenderable], ConsoleRenderable]",
    ) -> None:
        self.before = before
        """The cells left of the message, in order: the time, the level."""
        self.message = message
        self.path = path
        """The cell right of the message, the row's last, or None for a row that ends with the
        message."""
        self.table = table
        """Builds the table Rich's handler prints for this row's record, around a message."""

    def __rich_console__(self, console: "Console", options: "ConsoleOptions") -> "RenderResult":
        path = self.path
        # Rich's log table puts one blank after every column but the last.
        message_pad = 0 if path is None else 1
        message_width = options.max_width - sum([len(cell.text.plain) + 1 for cell in self.before])
        if path is not None:
            message_width -= len(path.text.plain)
        if message_width - message_pad < 1 or not self.matches(
            console, options, message_width, message_pad
        ):
            yield self.table(self.message)
            return
        yield from self._segments(console, options, message_width, message_pad)

    def matches(
        self, console: "Console", options: "ConsoleOptions", message_width: int, message_pad: int
    ) -> bool:
        """Whether rows of this row's layout render as Rich's table renders them.

        A layout is what a table sizes its columns from: the options a row is
        rendered with (the console's width, whether it is a terminal, its
        encoding) and the width of each cell beside the message. The first
        row of a layout renders the messages of :func:`_probe_messages` both
        ways, at its own cells and with the console's theme, and compares the
        segments; the answer is kept for every later row of the layout.
        """
        key = (
            options.size,
            options.legacy_windows,
            options.min_width,
            options.max_width,
            options.is_terminal,
            options.encoding,
            options.max_height,
            options.justify,
            options.overflow,
            options.no_wrap,
            options.highlight,
            options.markup,
            options.height,
            tuple([len(cell.text.plain) for cell in self.before]),
            None if self.path is None else len(self.path.text.plain),
        )
        matches = _ROW_MATCHES.get(key)
        if matches is None:

            def as_table(message: "ConsoleRenderable") -> bool:
                row = _LogRow(self.before, message, self.path, self.table)
                return list(row._segments(console, options, message_width, message_pad)) == list(
                    console.render(self.table(message), options)
                )

            matches = all(as_table(message) for message in _probe_messages(options.max_width))
            if len(_ROW_MATCHES) >= _ROW_MATCHES_ENTRIES:
                _ROW_MATCHES.clear()
            _ROW_MATCHES[key] = matches
        return matches

    def _segments(
        self, console: "Console", options: "ConsoleOptions", message_width: int, message_pad: int
    ) -> "RenderResult":
        """Yield the row's segments as the table would, its message column *message_width* wide."""
        from rich.containers import Renderables
        from rich.padding import Padding
        from rich.segment import Segment

        path = self.path
        # A table renders its cells with its own highlight setting and no
        # height; each column then sets its own width and overflow.
        in_table = options.update(width=options.max_width, highlight=False, height=None)

        def lines_of(
            renderable: "RenderableType", width: int, pad: int, overflow: "OverflowMethod"
        ) -> "Callable[[Style], list[list[Segment]]]":
            def render(style: "Style") -> "list[list[Segment]]":
                if _is_plain_text(renderable):
                    return _text_cell(console, renderable, width, pad, overflow, style)
                return console.render_lines(
                    Padding(
                        # To a table the message is a list of renderables, of one.
                        Renderables([renderable]) if renderable is self.message else renderable,
                        (0, pad, 0, 0),
                    ),
                    in_table.update(
                        width=width,
                        justify="left",
                        no_wrap=False,
                        overflow=overflow,
                        height=None,
                        highlight=False,
                    ),
                    style=style,
                )

            return render

        # Each column of the row: its lines, its width and its style.
        columns: "list[tuple[list[list[Segment]], int, Style]]" = []

        def add(cell: "_Cell", pad: int) -> None:
            width = len(cell.text.plain) + pad
            style = console.get_style(cell.style)
            render = lines_of(cell.text, width, pad, "ellipsis")
            if cell.repeats:
                lines = _kept_cell(console, options, cell, style, pad, lambda: render(style))
            else:
                lines = render(style)
            columns.append((lines, width, style))

        for cell in self.before:
            add(cell, 1)
        message_style = console.get_style("log.message")
        columns.append(
            (
                lines_of(self.message, message_width, message_pad, "fold")(message_style),
                message_width,
                message_style,
            )
        )
        if path is not None:
            add(path, 0)

        row_height = max([len(lines) for lines, _, _ in columns])
        height = max(1, row_height)
        shaped = [
            Segment.set_shape(Segment.align_top(lines, width, row_height, style), width, height)
            for lines, width, style in columns
        ]
        new_line = Segment.line()
        for row_line in zip(*shaped, strict=True):
            for cell_line in row_line:
                yield from cell_line
            yield new_line


class _ConsoleHandler(RichHandler):
    """otto's console handler: a ``RichHandler`` that renders a captured exception.

    Records that went through the queue carry their exception as data (see
    ``_InProcessQueueHandler``), which the stock ``emit`` cannot see. This one
    builds the Rich traceback from that data, with the handler's own
    ``tracebacks_*`` settings, and falls back to the plain text captured
    alongside it if Rich cannot. Any other record, including every record
    before the file sinks exist (when this handler hangs on root directly and
    still sees a live ``exc_info``), takes the stock path.
    """

    def __init__(
        self,
        *args: Any,
        show_time: bool = True,
        show_level: bool = True,
        show_path: bool = True,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            *args, show_time=show_time, show_level=show_level, show_path=show_path, **kwargs
        )
        self._show_time = show_time
        self._show_level = show_level
        self._show_path = show_path
        time_format = kwargs.get("log_time_format")
        self._time_text: "Callable[[datetime], Text] | None" = (
            time_format
            if callable(time_format) and kwargs.get("omit_repeated_times") is False
            else None
        )
        """What makes the time cell of a row, when it is a function of the record's time alone.

        None leaves a row with a time to Rich's table: a ``strftime`` format,
        and a console that blanks a time equal to the row's above (Rich's
        default, which a handler turns off by passing
        ``omit_repeated_times=False``), are Rich's to apply."""

    @override
    def get_level_text(self, record: LogRecord) -> "Text":
        """Print the level as logged (``WARN``) in its full level's console style.

        Rich looks the style up by ``record.levelname``, and its theme has
        ``logging.level.warning`` but no entry for otto's aliases, so ``WARN``
        and ``CRIT`` would print unstyled.
        """
        from rich.text import Text

        style = full_level_name(record.levelno, record.levelname).lower()
        return Text.styled(record.levelname.ljust(8), f"logging.level.{style}")

    @override
    def render(
        self,
        *,
        record: LogRecord,
        traceback: "Traceback | None",
        message_renderable: "ConsoleRenderable",
    ) -> "ConsoleRenderable":
        """Render one row per line of the message, each with the record's time and level.

        Rich prints a record as one table row, so a multi-line message would
        carry its time and level on its first line only. Each line gets a row
        of its own instead, as each line in a log file gets the file's prefix
        (:class:`~otto.logger.formatters.MultilineFormatter`), and a traceback
        sits under the last. A message that is not text is rendered as Rich
        would.
        """
        from rich.text import Text

        if not isinstance(message_renderable, Text):
            return super().render(
                record=record, traceback=traceback, message_renderable=message_renderable
            )
        return self._rows(record, message_renderable, traceback)

    def _rows(
        self, record: LogRecord, message: "Text", under_last: "RenderableType | None"
    ) -> "ConsoleRenderable":
        """One row per line of *message*, each with its time and level; *under_last* below the last.

        The one split of a console message into lines, for the stock path
        (:meth:`render`) and a captured exception's (:meth:`emit`) alike. One
        trailing newline ends the last line, as in the log files.
        """
        from rich.console import ConsoleRenderable, Group
        from rich.text import Text

        # Splitting copies the text, and nearly every message is one line.
        lines: list[ConsoleRenderable] = [message]
        if "\n" in message.plain:
            lines = list(message.split("\n", allow_blank=True)) or [message]
            if len(lines) > 1 and isinstance(lines[-1], Text) and not lines[-1].plain:
                lines.pop()
        if under_last is not None:
            lines[-1] = Group(lines[-1], under_last)
        rows = [self._row(record, line) for line in lines]
        return rows[0] if len(rows) == 1 else Group(*rows)

    def _row(self, record: LogRecord, message: "ConsoleRenderable") -> "ConsoleRenderable":
        """Return the row that shows *message* beside *record*'s time, level and path.

        A :class:`_LogRow`, which renders the bytes of Rich's one-row table
        without the table, when :meth:`_cells` can say what the table's other
        cells hold; Rich's own table otherwise.
        """

        def table(message: "ConsoleRenderable") -> "ConsoleRenderable":
            return super(_ConsoleHandler, self).render(
                record=record, traceback=None, message_renderable=message
            )

        cells = self._cells(record)
        if cells is None:
            return table(message)
        before, path = cells
        return _LogRow(before, message, path, table)

    def _cells(self, record: LogRecord) -> "tuple[tuple[_Cell, ...], _Cell | None] | None":
        """Return the cells of *record*'s row left of the message, and its path cell, if any.

        These are the cells ``rich.logging.RichHandler.render`` puts in its
        table, for the settings otto's console uses. None, which leaves the row
        to that table, when a cell is Rich's to fill (see ``_time_text``; a
        formatter's ``datefmt``, which replaces the time format; a path that
        links to its file) or is not as wide as it is long (see
        :class:`_Cell`).
        """
        from rich.text import Text

        before: list[_Cell] = []
        if self._show_time:
            if self._time_text is None or (self.formatter and self.formatter.datefmt):
                return None
            # The local time, and the name after the last slash, as Rich's handler takes them.
            when = datetime.fromtimestamp(record.created)  # noqa: DTZ006 — Rich's own call
            before.append(_Cell(self._time_text(when), "log.time", False))
        if self._show_level:
            before.append(_Cell(self.get_level_text(record), "log.level", True))
        path: _Cell | None = None
        name = os.path.basename(record.pathname) if self._show_path else ""  # noqa: PTH119
        if name:
            if self.enable_link_path:
                return None
            text = Text()
            text.append(name)
            if record.lineno:
                text.append(":")
                text.append(f"{record.lineno}")
            path = _Cell(text, "log.path", True)
        for cell in (*before, path):
            if cell is not None and not (
                isinstance(cell.text, Text) and _as_wide_as_long(cell.text)
            ):
                return None
        return tuple(before), path

    @override
    def render_message(self, record: LogRecord, message: str) -> "Text":
        """Render *message*; a record that opted in gets Rich markup and ``:emoji:`` codes.

        ``extra={"emoji": False}`` turns the emoji pass off, so a colon-word
        such as ``root:x:0:0`` stays literal -- the same rule the file sinks use.
        """
        from rich.text import Text

        use_markup = getattr(record, "markup", self.markup)
        message = display_text(message, getattr(record, "relayed", None))
        if use_markup:
            message_text = Text.from_markup(message, emoji=getattr(record, "emoji", True))
        else:
            message_text = Text(message)

        highlighter = getattr(record, "highlighter", self.highlighter)
        if highlighter:
            message_text = highlighter(message_text)

        if self.keywords is None:
            self.keywords = self.KEYWORDS

        if self.keywords:
            message_text.highlight_words(self.keywords, "logging.keyword")

        return message_text

    @override
    def emit(self, record: LogRecord) -> None:
        if getattr(record, EXC_ID_ATTR, None) is None:
            super().emit(record)
            return
        from rich.console import RenderableType
        from rich.text import Text
        from rich.traceback import Traceback

        trace = getattr(record, TRACE_ATTR, None)
        tail: RenderableType = Text(record.exc_text or "")
        if trace is not None:
            try:
                tail = Traceback(
                    trace if self.tracebacks_show_locals else _without_locals(trace),
                    width=self.tracebacks_width,
                    code_width=self.tracebacks_code_width,
                    extra_lines=self.tracebacks_extra_lines,
                    theme=self.tracebacks_theme,
                    word_wrap=self.tracebacks_word_wrap,
                    show_locals=self.tracebacks_show_locals,
                    locals_max_length=self.locals_max_length,
                    locals_max_string=self.locals_max_string,
                    suppress=self.tracebacks_suppress,
                    max_frames=self.tracebacks_max_frames,
                )
            except Exception:  # noqa: BLE001 — the captured plain text stands in
                tail = Text(record.exc_text or "")
        message = self.render_message(record, record.getMessage())
        try:
            self.console.print(self._rows(record, message, tail))
        except Exception:  # noqa: BLE001 — the stock emit's own contract: report, never raise
            self.handleError(record)

    @override
    def handleError(self, record: LogRecord) -> None:
        """Report a failed write, unless the terminal is gone: then nobody is there to read it."""
        exc = sys.exc_info()[1]
        if not (isinstance(exc, Exception) and _left_gone_terminal(self.console.file, exc)):
            super().handleError(record)


class _SinkListener(QueueListener):
    """The fan-out, plus two routing rules: a failure to the files, queued text to its stream.

    A record from :func:`record_command_failure` documents the failure that
    ended the command. Both files take it whatever their level, since a
    ``--log-level CRITICAL`` run that ends on an error must still say why in
    its transcript. The console never does: the terminal has already shown
    the failure in its own way. Filters are skipped too, for the same reason
    as levels; they exist to quiet a host's command I/O, which this is not.

    Text from a ``_QueuedStream`` is written to the stream it was meant for,
    in queue order, and never reaches a handler. A failed write never raises
    out of here (it would end the thread, and every sink with it): that
    stream's route is marked dead instead (see ``_write_console_text``).
    """

    @override
    def handle(self, record: LogRecord) -> None:
        if isinstance(record, _DrainBarrier):
            record.reached.set()
            return
        if isinstance(record, _ConsoleText):
            _write_console_text(record)
            return
        if not getattr(record, COMMAND_FAILURE_ATTR, False):
            super().handle(record)
            return
        for handler in self.handlers:
            if isinstance(handler, FileHandler):
                handler.acquire()
                try:
                    handler.emit(record)
                finally:
                    handler.release()


def install_sinks(output_dir: Path, *, proxy_streams: bool) -> None:
    """Wrap the console + two file handlers in a QueueListener for non-blocking I/O.

    Three sinks fan through the listener: the console handler installed by
    ``install_console``, ``console.log`` (the console's log records at
    ``--log-level``), and ``verbose.log`` (at the verbose floor — INFO, or
    DEBUG at ``--log-level DEBUG``). Everything hangs on the ROOT logger, so
    any logger in the process feeds these sinks by propagation.

    Idempotent: a second call retires the previous fan-out first — the old
    listener is stopped (flushing what it still holds into the OLD run's
    files) and those files are closed — so two output dirs never leave two
    listeners and two QueueHandlers alive.

    A call naming the directory the current sinks ALREADY write to REVIVES
    instead: the listener is rebuilt around the two file handlers that are
    already open, and they are neither closed nor reopened. That is the only
    thing it can honestly mean. The files exist, and the handlers use
    ``mode="x"`` — a guard against otto ever appending to another run's
    transcript — so reopening is refused by construction; recreating them
    would delete the records the earlier fan-out wrote. The venue is a
    fan-out whose listener was stopped (``shutdown_listener`` on a force-exit
    path the process then survived) and an :func:`install` that revives it.
    Handlers whose streams are already CLOSED are never adopted — a closed
    ``FileHandler`` re-opens on its next emit, ``mode="x"`` refuses the
    existing file, and the raise inside ``QueueListener._monitor`` would kill
    the whole fan-out thread. Such a call falls through to the rebuild and
    fails loudly HERE, at the caller, instead.

    The retirement happens BEFORE the new files are opened, so a NEW directory
    whose files cannot be opened (no permission, ENOSPC, a ``console.log``
    already there) leaves the process with no otto handlers and no listener.
    ``create_output_dir`` cannot reach that: it always names a fresh
    timestamped directory it has just created.

    *proxy_streams* makes the listener the terminal's only writer: True (the
    CLI, from :func:`create_output_dir`) replaces ``sys.stdout`` and
    ``sys.stderr`` with ``_QueuedStream`` proxies, so direct output joins the
    queue behind the records logged before it. False (:func:`install`, the
    embedder entry) leaves both streams alone, and leaves in place proxies an
    earlier call installed, which the new listener then serves.
    """
    root = getLogger()
    # Stored RESOLVED: this is an identity for "the sinks are already here",
    # and a caller's spelling is not one. See install(). Resolved once: each
    # resolve walks every directory of the path.
    resolved = output_dir.resolve()
    # The current run's own files, when this call names the directory they
    # already write to: reused below rather than closed and rebuilt.
    reusable = (
        (_state.console_log_handler, _state.verbose_handler)
        if _state.sinks_dir == resolved
        and _state.console_log_handler is not None
        and _state.verbose_handler is not None
        and _state.console_log_handler.stream is not None
        and _state.verbose_handler.stream is not None
        else None
    )
    if _state.listener is not None:
        # Guarded exactly as reset() is: QueueListener.stop() sets
        # ``_thread = None`` and crashes on a second call, and a test may have
        # flushed the queue with its own stop() already.
        if getattr(_state.listener, "_thread", None) is not None:
            _state.listener.stop()
        if reusable is None:
            # Close the PREVIOUS run's files only. The console handler is
            # deliberately left open — it is reused in the new fan-out below.
            for stale in (_state.console_log_handler, _state.verbose_handler):
                if stale is not None:
                    stale.close()
        _state.listener = None
    # Remove only the handlers we own (marked): the console handler — which is
    # fanned into the listener below, so leaving it on root too would
    # double-emit every record — and any QueueHandler from a previous
    # create_output_dir call. Foreign handlers (e.g. pytest caplog) are NOT
    # removed so they keep receiving records synchronously.
    for h in _otto_handlers(root):
        root.removeHandler(h)

    # Build the new async fan-out: console (non-blocking) + two files.
    console_handlers = [_state.console_handler] if _state.console_handler is not None else []
    log_level = _state.log_level or "INFO"
    if reusable is not None:
        # Already open, already carrying this directory's transcript and (for
        # console.log) the console's suppress filters. Only the levels can have
        # moved since, and _set_sink_levels is the one place that decides them.
        console_log, verbose_log = reusable
        _set_sink_levels(log_level)
    else:
        console_log = _make_file_handler(
            output_dir / "console.log", log_level, _state.rich_log_file
        )
        verbose_log = _make_file_handler(
            output_dir / "verbose.log", verbose_floor(log_level), _state.rich_log_file
        )
        # console.log holds the console's log records, so it inherits the console
        # handler's suppress filters (e.g. _HostFilter). attach_console_suppress_filter
        # may run before this dir exists (the CLI attaches in its callback, builds the
        # dir later), so copy them here; verbose.log deliberately keeps QUIET records.
        if _state.console_handler is not None:
            for filt in _state.console_handler.filters:
                console_log.addFilter(filt)
    _state.console_log_handler = console_log
    _state.verbose_handler = verbose_log
    _state.sinks_dir = resolved
    _state.sinks_log_level = log_level

    log_queue: Queue[Any] = Queue(-1)
    _state.listener = _SinkListener(
        log_queue, *console_handlers, console_log, verbose_log, respect_handler_level=True
    )
    root.addHandler(_mark(_InProcessQueueHandler(log_queue)))
    _state.listener.start()
    if proxy_streams:
        _install_stream_proxies()
    atexit.register(_stop_listener)


def verbose_log_path() -> Path | None:
    """Return this invocation's ``verbose.log``, or ``None`` before the output dir exists."""
    return _state.sinks_dir / "verbose.log" if _state.sinks_dir is not None else None


def record_command_failure(exc: BaseException, message: str) -> None:
    """Write *message* and *exc*'s traceback to both log files, whatever their level.

    For the frame that ends a command on an exception: the terminal shows
    that failure its own way (a clean error line, or the crash traceback),
    and this puts it, with a Rich traceback and every frame's locals, into
    ``console.log`` and ``verbose.log`` for whoever reads the run later. It
    never reaches the console or a foreign root handler.

    *message* is plain text, written as is: the record does not opt in to
    Rich markup. The exception is captured as data here, on the
    calling thread (see :func:`~otto.logger.formatters.capture_exception`).
    The record joins the queue behind everything logged before it and is
    written as soon as the listener reaches it; the ``atexit`` stop
    :func:`install_sinks` registered is the backstop that drains whatever is
    still queued when the process exits normally. Nothing survives an exit
    that skips ``atexit`` (``os._exit``, SIGKILL), and a sink stuck on a slow
    write holds back everything queued behind it.

    A no-op without live sinks, which is every failure before the command's
    output directory exists: there are no files to write to.
    """
    listener = _state.listener
    if listener is None or not _sinks_are_live():
        return
    record = LogRecord(
        name="otto",
        level=logging.ERROR,
        pathname=__file__,
        lineno=0,
        msg=message,
        args=None,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    setattr(record, COMMAND_FAILURE_ATTR, True)
    capture_exception(record)
    listener.queue.put_nowait(record)


def attach_console_suppress_filter(filt: Filter) -> None:
    """Apply *filt* to the console + console.log handlers only (NOT verbose.log).

    ONE filter per class per handler. Each ``ensure_cli_session`` builds a fresh
    ``_HostFilter`` and calls this, and ``install_console`` copies every filter it
    finds onto the replacement handler — so N in-process invocations (a
    CliRunner test file; never production, where one process is one invocation)
    left N interchangeable HostFilters, each re-deciding the same verdict for
    every record. Today's filters are pure functions of the record, so the cost
    was only wasted comparisons; the dedupe is here so a future suppress filter
    that carries state cannot inherit the pattern silently.

    Deliberately by exact class, not by identity or equality: the duplicates are
    distinct objects with no ``__eq__``, and a SUBCLASS of an attached filter is
    a different suppression rule that must still attach.
    """
    for h in (_state.console_handler, _state.console_log_handler):
        if h is None:
            continue
        if any(type(existing) is type(filt) for existing in h.filters):
            continue
        h.addFilter(filt)


def _children(directory: Path) -> "list[Path]":
    """Return the entries of *directory*, or none when it cannot be listed (missing, gone)."""
    try:
        return list(directory.iterdir())
    except OSError:
        return []


def _is_old_run_dir(path: Path, oldest: float) -> bool:
    """Whether the prune may delete *path*: a real dir otto made whose mtime is before *oldest*.

    The free test first: :func:`otto.layout.is_run_dir` matches the name before
    it reads the marker, so an entry not named like a run (every child of a
    project's ``node_modules/`` under ``--xdir .``) costs no file operation.
    Any filesystem error (the entry vanished, cannot be read) answers no.
    """
    try:
        return layout.is_run_dir(path) and path.stat().st_mtime < oldest
    except OSError:
        return False


def remove_old_logs(
    seconds: float,
    *,
    time_budget: float = LOG_ROTATE_BUDGET_SECONDS,
) -> None:
    """Remove otto's run dirs older than ``seconds``, time-boxed to ``time_budget``.

    Walks ``<xdir>/<command>/`` and removes a child only when otto made it
    (:func:`otto.layout.is_run_dir`: the run-name pattern, a real directory
    rather than a symlink, AND the ``.otto-run`` marker) and its mtime is old.
    Under ``--xdir .`` the walk meets a project's own top-level directories,
    and the marker is what keeps their contents safe; a symlinked command
    directory is never entered. Every filesystem error skips that one entry:
    pruning never fails the command.

    When the budget is exceeded the scan stops early and resumes on the next
    call, bounding the per-run cost on large/slow (e.g. NFS) trees. The run
    dir this command just made is passed over unasked: it cannot be old.
    """
    from ..utils import is_real_dir

    # Deliberately the literal 'otto' logger, not getLogger(__name__): this
    # module's whole job is configuring *that* logger's handlers (see the
    # module docstring), and its own emitted records (below) are otto-CLI
    # user-facing output that belongs on the same handlers/sinks as every
    # other otto.* log call, not a distinctly-named child logger.
    logger = getLogger("otto")
    if _state.xdir is None:
        return

    oldest = (datetime.now(tz=timezone.utc) - timedelta(seconds=seconds)).timestamp()
    logged_deletion = False
    start = time.monotonic()
    budget_hit = False

    for cmd_dir in _children(_state.xdir):
        if budget_hit or time.monotonic() - start > time_budget:
            budget_hit = True
            break
        try:
            if not is_real_dir(cmd_dir):
                continue
        except OSError:  # a stale mount or an I/O error on one child skips it
            continue
        for output_dir in _children(cmd_dir):
            if time.monotonic() - start > time_budget:
                budget_hit = True
                break
            if output_dir == _state.last_output_dir:
                continue  # this command's own run, just made: never old, so never asked
            if not _is_old_run_dir(output_dir, oldest):
                continue
            if not logged_deletion:
                days = seconds / 60 / 60 / 24
                days_str = f"{days:0.0f} {'day' if days == 1 else 'days'}"
                logger.info(
                    f"[magenta]Deleting log directories that are more than {days_str} old",
                    extra={"markup": True},
                )
                logged_deletion = True
            try:
                # A verified real directory: rmtree removes the links inside
                # it, never what they point at.
                rmtree(output_dir)
            except OSError as e:
                logger.debug(f"Could not remove {output_dir}: {e}")
                continue
            logger.debug(f"Removed {output_dir}")

    if budget_hit:
        logger.debug(
            "Log rotation hit its %gs time budget; remaining old directories "
            "will be removed on the next run.",
            time_budget,
        )
