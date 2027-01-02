"""The one blessed asyncio entry for otto commands: host sweep, interrupts, teardown.

Every command-path ``asyncio.run`` in otto goes through :func:`run_command` —
a unit guard (tests/unit/test_no_bare_asyncio_run.py) enforces this. It
holds a cleanup boundary on the command's loop, so hosts that connected
during the command are closed before the command's loop exits, with or
without an ``OttoContext``, and owns the two-stage
interrupt policy for SIGINT, SIGTERM and SIGHUP.

Unit tests drive the state machine by calling ``_CommandRun._on_signal``
directly (``install_handlers=False``): installing real handlers in-process
would replace the test harness's chained SIGINT faulthandler. Real signal
delivery is exercised by subprocess tests: the tests/unit/test_lifecycle_*.py
modules signal child interpreters, and tests/integration/chaos/ signals a
real otto process over a loopback sshd.
"""

# Spec: docs/superpowers/specs/2026-07-30-chaos-hardening-design.md

import asyncio
import contextlib
import contextvars
import errno
import functools
import importlib
import inspect
import logging
import os
import select
import signal
import sys
import threading
import time
from collections.abc import AsyncGenerator, Callable, Coroutine, Generator
from typing import Any, ClassVar, NoReturn, TypeVar, overload

R = TypeVar("R")

logger = logging.getLogger(__name__)

_force_exit_hooks: "list[Callable[[], None]]" = []


def register_force_exit_hook(hook: "Callable[[], None]") -> "Callable[[], None]":
    """Register *hook* to run if a command force-exits (teardown abandoned).

    Returns an unregister callable; unregistering twice is a no-op. Hooks are
    last-resort **local** restoration (e.g. termios state) — they run after
    the event loop has closed, so they must be synchronous and idempotent.
    They may also run on :func:`sync_phase`'s force-path watchdog thread
    while the MAIN thread is suspended or wedged at an arbitrary bytecode
    boundary, possibly holding stdio, logging, or import locks — so hooks
    must acquire no lock the main thread could hold: os-level calls only
    (``os.write``), no stdio ``print``, no ``logging``, no imports.
    """
    _force_exit_hooks.append(hook)

    def _unregister() -> None:
        with contextlib.suppress(ValueError):
            _force_exit_hooks.remove(hook)

    return _unregister


_FORCE_FLUSH_JOIN = 2.0
"""Bound (seconds) on the forced exit's log flush: the force path trades
buffered log lines for a guaranteed exit, never the other way around."""

_FORCE_AFTER_DELIVERIES = 2
"""Signal deliveries that trip the force path: the first arms the teardown
deadline, the second stops waiting. The two-stage policy's whole content."""

_HANG_UP: "int | None" = getattr(signal, "SIGHUP", None)  # ty: ignore[unsound-assignment] — getattr() is Any
"""What the kernel and the shell send when otto's terminal goes away; ``None`` where
the platform has no such signal."""


def _stop_signals() -> "tuple[int, ...]":
    """Name the signals that begin otto's orderly stop, for a caller about to handle them.

    SIGINT and SIGTERM always. SIGHUP (the terminal was closed) only while it
    has its default effect: under ``nohup`` it stays ignored, and a handler
    that an embedding program set stays. So read it once per installation.
    """
    if _HANG_UP is not None and signal.getsignal(_HANG_UP) is signal.SIG_DFL:
        return (signal.SIGINT, signal.SIGTERM, _HANG_UP)
    return (signal.SIGINT, signal.SIGTERM)


def _asks_again(signum: int) -> bool:
    """Whether *signum*, arriving once a stop has begun, asks for an exit now.

    Any stop signal but the hang-up: closing one terminal can send it twice,
    from the shell and from the kernel, and asks for nothing after a Ctrl-C.
    """
    return signum != _HANG_UP


_phase_guards: "list[Any]" = []
"""Live :func:`sync_phase` guards that hold the process's stop signals (:func:`_stop_signals`).

A guard joins only once its handlers are actually installed, so an inert
phase (``install_handlers=False``) never appears here. Read by
:func:`run_command`, which leaves the dispositions alone while a phase owns
them — see :func:`_phase_owns_signals`. Main-thread-only state: ``sync_phase``
refuses to install handlers off the main thread, so this is only ever mutated
there, and a nested command on a worker thread already declines to install
(``add_signal_handler`` raises there)."""


def _phase_owns_signals() -> bool:
    """Report whether a handler-installing :func:`sync_phase` is in force."""
    return bool(_phase_guards)


async def interruptible_prompt(prompt: "Callable[..., R]", *args: Any, **kwargs: Any) -> R:
    """Ask *prompt* (``typer.prompt``, ``typer.confirm``) so that Ctrl+C ends the command there.

    For a prompt inside an ``async def`` command (#1003). Called directly, the
    prompt would block the command loop's only thread in ``input()``, and
    :func:`run_command`'s signal handlers are loop callbacks, so a Ctrl+C would
    wait for the person to answer and land after the command had done what the
    answer authorised.

    So the prompt runs on a daemon thread, and the command AWAITS its answer.
    The loop stays free, and a signal is the run's ordinary interrupt: the
    body is cancelled at this await, with the usual status line, sweep, second-
    press force and exit 128 + signum. Nothing about signals is decided here;
    the loop's own wakeup fd carries the delivery, so a press can land at any
    instant, before the read starts included, and is never lost.

    The terminal is handed over for the wait
    (:func:`~otto.logger.management.direct_terminal`, which applies to every
    thread), so the question is on screen before ``input()`` waits. What the
    prompt raises (``click.Abort`` on end of input) is raised here.

    The thread is a DAEMON, deliberately, and not ``asyncio.to_thread``'s: an
    interrupted prompt's thread stays blocked in its read, and the default
    executor is joined when the loop shuts down, which would hold the exit
    until someone pressed Enter. Nothing joins a daemon thread; the process
    exits around it, which is what an interrupted command does next.

    For the same reason the thread does not read through ``input()``. On a
    console, ``input()`` reads with C stdio (``fgets``), holding the C
    ``stdin`` lock while it waits, and C ``exit()`` takes every stdio lock to
    flush: an abandoned prompt would hang the exit after all of Python's own
    cleanup. So while the prompt waits, the visible-prompt reader of the click
    *prompt* comes from (typer's own fork, ``typer._click``, for
    ``typer.prompt``) is ``_read_prompt_line``: the line read ``input()``
    itself falls back to when stdin is not the console. A reader someone else
    installed (click's ``CliRunner`` echoes the input it feeds) is left alone.

    One prompt at a time: the terminal has one reader, and a prompt the
    command gave up on is still that reader until its thread returns or
    parks, so a second call meanwhile raises :class:`RuntimeError` (it would
    also find the swapped reader and could put ``input`` back under the
    first). A hidden prompt (``hide_input=True``) raises
    :class:`ValueError` before anything starts: :func:`getpass.getpass`
    turns echo off and restores it in a ``finally`` that an abandoned thread
    never reaches, so an interrupt would leave the person's terminal silent.

    An interrupted command lets the prompt finish WRITING before it goes on,
    and the abandoned thread never writes again. A daemon thread caught inside
    a stdout or stderr write when the interpreter shuts down never gets the
    GIL back, so it holds the stream's lock for good, and shutdown's own flush
    of that stream then aborts the process (``Fatal Python error:
    _enter_buffered_busy``, exit -6) instead of exiting 128 + signum. Blocked
    in its read, the thread holds only stdin's lock, which shutdown never
    takes. So the thread and the command share a ``_PromptHandoff``: the
    reader marks the thread QUIET while it reads, a cancelled wait abandons
    the prompt and awaits quiet (on the loop, so a second press or the
    teardown deadline still forces the run as usual), and at its next turn to
    write (a read returning, a re-asked question) an abandoned thread retires
    instead. A prompt that does not read through the swapped reader (another
    reader, a callable that is not click's) is quiet from the start: its
    writes cannot be seen, so the cancel does not wait for them. A click
    prompt that blocks anywhere but the read is never quiet, so its cancel
    waits until the run forces.

    A FORCED run (a second press, the teardown deadline) stops waiting for
    quiet. If the thread is still not quiet then, :func:`run_command` does not
    leave through the interpreter's shutdown at all, which would wait on the
    stream the thread is writing to (for good, if that write is stuck) or
    abort on it: it runs the force-exit hooks, flushes the log listener
    (bounded) and exits with 128 + signum directly, as a forced synchronous
    phase does. A forced run whose prompt thread is quiet exits the ordinary
    way.
    """
    from .logger.management import direct_terminal

    if _asks_hidden(prompt, args, kwargs):
        raise ValueError("cannot ask a hidden prompt: an interrupt would leave echo off")
    loop = asyncio.get_running_loop()
    answer: "asyncio.Future[R]" = loop.create_future()  # ty: ignore[unsound-assignment] — typeshed types create_future() as Future[Any]
    # The prompt's OWN module: typer ships a fork of click (typer._click), whose
    # termui has its own reader, so `click.termui` is not necessarily it. That
    # module defined the prompt, so it is loaded: importing it by name hands it
    # back and imports nothing.
    module_name = getattr(prompt, "__module__", None)
    termui: Any = importlib.import_module(module_name) if module_name else None
    handoff = _PromptHandoff(loop)

    def ask() -> None:
        # The THREAD owns the swap, both ways, and puts the reader back BEFORE
        # the command hears the answer, so the next prompt finds `input` and
        # swaps in turn. click looks the reader up when it reads, after echoing
        # the question, so a command that stopped waiting must not put `input`
        # back under a prompt that has not read yet: that read would then hold
        # the C stdin lock through exit(). A prompt the command gave up on keeps
        # the Python reader until it returns or parks (_PromptHandoff), and
        # restores `input` then.
        swap = getattr(termui, "visible_prompt_func", None) is input

        def retire() -> None:
            # The thread is done with the terminal: it returned, or it was
            # abandoned and will never read again. Put the reader back and let
            # the next prompt start.
            if swap:
                termui.visible_prompt_func = input
            _PROMPTING.release()

        handoff.on_retire(retire)
        if swap:
            termui.visible_prompt_func = functools.partial(_read_prompt_line, handoff=handoff)
        else:
            handoff.quiet()  # writes the reader cannot see: nothing to wait for
        outcome: "Callable[[], None]"
        try:
            result = prompt(*args, **kwargs)
        except BaseException as exc:  # noqa: BLE001 — re-raised on the command's side
            outcome = functools.partial(answer.set_exception, exc)
        else:
            outcome = functools.partial(answer.set_result, result)
        finally:
            handoff.retire()  # before the command hears the answer

        _settle_from_thread(loop, answer, outcome)

    with direct_terminal():
        if not _PROMPTING.acquire(blocking=False):
            raise RuntimeError("another prompt is still reading the terminal")
        # Published HERE, before the thread exists, and under _PROMPTING (one
        # prompt at a time): a forced exit that lands before the thread has run
        # a line must still find a prompt that is not quiet. click echoes the
        # question before it calls the reader.
        _PromptHandoff.live = handoff
        try:
            threading.Thread(target=ask, name="otto-prompt", daemon=True).start()
        except BaseException:
            _PromptHandoff.live = None
            _PROMPTING.release()  # no thread to release it
            raise
        try:
            return await answer
        except asyncio.CancelledError:
            # The exit this cancel leads to must not find the thread inside a
            # write. Awaited, not blocked on: force and deadline still apply.
            await handoff.abandon()
            raise


# Held from a prompt's start until its THREAD returns or parks (released there,
# which a plain Lock allows): see interruptible_prompt's "one prompt at a time".
_PROMPTING = threading.Lock()


class _PromptHandoff:
    """Whether a prompt's thread may still write to the terminal, shared with its command.

    The thread is QUIET while it reads through the swapped reader and once it
    retires: it holds no lock of stdout's or stderr's then. (A prompt whose
    reads cannot be seen is declared quiet at its start; see
    :func:`interruptible_prompt`.) The command, when it stops waiting, abandons
    the prompt and awaits quiet. An abandoned thread's next turn to write
    (``may_write``) retires it and parks it for good, so it never writes
    again. One lock orders the two sides: a turn to write either happens
    before the abandon (and the command waits for the thread to be quiet
    again) or after it (and the thread parks without writing).
    """

    live: "ClassVar[_PromptHandoff | None]" = None
    """The prompt whose thread has not retired yet, if any: what a forced exit asks."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._lock = threading.Lock()
        self._quiet = False
        self._abandoned = False
        self._waiter: "asyncio.Future[None] | None" = None
        self._retire: "Callable[[], None] | None" = None

    def on_retire(self, retire: "Callable[[], None]") -> None:
        """Set what the thread does, once, when it is done with the terminal."""
        self._retire = retire

    def quiet(self) -> None:
        """Thread side: it writes nothing from here on (it reads, or it is done)."""
        with self._lock:
            self._quiet = True
            waiter, self._waiter = self._waiter, None
        if waiter is not None:
            _settle_from_thread(self._loop, waiter, functools.partial(waiter.set_result, None))

    def may_write(self) -> None:
        """Thread side, before a write: park for good if the command gave up."""
        with self._lock:
            if not self._abandoned:
                self._quiet = False
                return
        self.retire()
        threading.current_thread().name = "otto-prompt-parked"
        threading.Event().wait()  # holds no stream lock; the process exits around it

    def retire(self) -> None:
        """Thread side: done with the terminal (once), and quiet."""
        retire, self._retire = self._retire, None
        if _PromptHandoff.live is self:
            _PromptHandoff.live = None  # before the next prompt may start
        if retire is not None:
            retire()
        self.quiet()

    def give_up(self) -> bool:
        """Command side: give the prompt up for good; whether its thread is quiet.

        From here the thread never starts another write through the swapped
        reader (its next turn to write parks it), so ``True`` stays true.
        ``False`` means the thread may be inside a write this instant. A
        prompt that does not read through the swapped reader was declared
        quiet at its start and answers ``True`` whatever it is doing: its
        writes cannot be seen (:func:`interruptible_prompt`).
        """
        with self._lock:
            self._abandoned = True
            return self._quiet

    async def abandon(self) -> None:
        """Command side: give the prompt up, then wait until its thread is quiet."""
        if self.give_up():
            return
        with self._lock:
            if self._quiet:  # it went quiet between the two looks
                return
            waiter = self._waiter = self._loop.create_future()
        await waiter


def _settle_from_thread(
    loop: asyncio.AbstractEventLoop, future: "asyncio.Future[Any]", settle: "Callable[[], None]"
) -> None:
    """From the prompt thread: run *settle* on *loop* if *future* is still pending.

    Done means the command stopped waiting. The loop may be gone by then (a
    prompt the command gave up on, answered after the run ended): then there
    is nobody to tell.
    """

    def run() -> None:
        if not future.done():
            settle()

    with contextlib.suppress(RuntimeError):
        loop.call_soon_threadsafe(run)


def _asks_hidden(
    prompt: "Callable[..., Any]", args: "tuple[Any, ...]", kwargs: "dict[str, Any]"
) -> bool:
    """Whether this call of *prompt* sets ``hide_input``, by keyword or by position.

    The keyword is checked as given (a forwarding wrapper's ``**kwargs``
    hides it from the signature), and the call is also bound against the
    prompt's own signature with its defaults applied: ``typer.prompt`` takes
    ``hide_input`` positionally, and a ``functools.partial`` can preset it.
    A call that does not bind is left for the prompt itself to reject.
    """
    if kwargs.get("hide_input"):
        return True
    try:
        bound = inspect.signature(prompt).bind_partial(*args, **kwargs)
    except (TypeError, ValueError):
        return False
    bound.apply_defaults()
    return bool(bound.arguments.get("hide_input"))


def _read_prompt_line(prompt: str = "", *, handoff: "_PromptHandoff | None" = None) -> str:
    """Write *prompt* and read one line from ``sys.stdin``: ``input()``'s non-console branch.

    What :func:`input` does when stdin or stdout is not the console. On the
    console it would read through C stdio instead, whose lock an abandoned
    prompt thread would hold through C ``exit()`` (see
    :func:`interruptible_prompt`). End of input is :class:`EOFError`, as from
    ``input()``, which click turns into its ``Abort``. With a *handoff*, the
    thread is quiet only for the read itself: before writing, and again once
    the read returns (click may write next: an error, the question again), it
    asks ``_PromptHandoff.may_write``, which parks an abandoned thread.
    """
    if handoff is not None:
        handoff.may_write()
    sys.stdout.write(prompt)
    sys.stdout.flush()
    if handoff is not None:
        handoff.quiet()
    line = sys.stdin.readline()
    if handoff is not None:
        handoff.may_write()
    if not line:
        raise EOFError
    return line.removesuffix("\n")


# Deliberately NOT rooted on otto.errors.OttoError: re-parenting onto an
# Exception-rooted base would make this catchable by `except Exception`,
# breaking the 128 + signum signal contract. It is the documented exception
# to the OttoError rule.
class SyncPhaseInterrupt(KeyboardInterrupt):
    """``KeyboardInterrupt`` raised by :func:`sync_phase`'s own handler.

    A subclass so pytest and user teardown code observe a plain
    ``KeyboardInterrupt``, while callers can recover WHICH signal fired —
    including for the irreducible entry/exit windows where the raise escapes
    ``sync_phase`` itself rather than the phase body, so the
    ``128 + signum`` exit contract holds there too.
    """

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


class SyncPhaseGuard:
    """State handed back by :func:`sync_phase`; read after the phase returns.

    ``interrupted_signum`` is ``None`` for an undisturbed phase, else the
    first signal received (``signal.SIGINT``, ``signal.SIGTERM`` or
    ``signal.SIGHUP``) — the caller exits ``128 + interrupted_signum`` to
    match :func:`run_command`'s contract.
    """

    def __init__(self, bound: float, what: str, shutdown_listener: "Callable[[], None]") -> None:
        from .utils import leave_terminals

        # Everything the signal handler and the watchdog need is resolved
        # HERE, in normal execution context: a signal handler interrupts the
        # main thread at an arbitrary bytecode boundary, possibly while it
        # holds the import lock, a logging handler lock, or a stdio buffer
        # lock — so handler code below may not import, may not use the
        # logging module, and may not print. (Empirically found: a second
        # SIGINT landing inside the phase's own print() made a printing
        # force path raise reentrant-IO and lose its output; an import
        # inside a handler can deadlock the force path outright, which would
        # defeat the guard entirely.)
        self._bound = bound
        self._shutdown_listener = shutdown_listener
        self._leave_terminals = leave_terminals
        self._signals = _stop_signals()
        self._notice = (
            f"\notto: interrupt received — finishing {what} teardown "
            f"(bounded, {bound:g}s); interrupt again to force-exit\n"
        ).encode()
        self.interrupted_signum: "int | None" = None
        self._closed = False
        # Created by _start(); an inert guard (install_handlers=False) never
        # owns a pipe or a thread.
        self._wake_r = -1
        self._wake_w = -1
        self._owns_wakeup_fd = False
        self._watchdog: "threading.Thread | None" = None

    def _start(self) -> None:
        """Spawn the watchdog BEFORE any handler can fire (normal context).

        The self-pipe is the only handler-to-watchdog channel: ``os.write``
        is genuinely async-signal-safe, while every in-process alternative
        (``Event.set``, ``Timer.start``, ``Lock.acquire``) can block on an
        internal lock the interrupted frame already holds — a same-thread
        deadlock of the exact mechanism whose one job is "always gets out".

        The pipe ALSO becomes the interpreter's signal-wakeup fd, but only if
        nothing else owns it — see ``_watch`` for what that buys and
        ``_claim_wakeup_fd`` for why the offer is conditional.
        """
        self._wake_r, self._wake_w = os.pipe()
        os.set_blocking(self._wake_w, False)  # set_wakeup_fd requires it
        self._watchdog = threading.Thread(
            target=self._watch, name="otto-sync-phase-watchdog", daemon=True
        )
        self._watchdog.start()
        self._claim_wakeup_fd()

    def _claim_wakeup_fd(self) -> None:
        """Take the signal-wakeup fd, but ONLY if it is unowned.

        The wakeup fd is process-global: exactly one owner per interpreter,
        and no way to ask who that is — reading it means setting it. So
        taking it unconditionally is an API change to every other component
        in the process, however local the diff looks. asyncio owns it for as
        long as a loop has signal handlers installed
        (``asyncio/unix_events.py``), and an owner that loses it simply stops
        being woken by signals; ``_watch`` measures what that costs a guard,
        and there is no reason to inflict it on anyone else.

        So the claim is an offer, not a seizure. Standalone ``otto`` — the
        case that actually needs it, a synchronous command with no loop —
        finds the fd unowned and gets the stronger force path. Where an owner
        exists it is handed straight back and the guard runs on the
        handler-written bytes alone, exactly as it always did. The probe
        itself is destructive for the two statements it spans; that window is
        unavoidable with this API and is the reason the fd is claimed once,
        at entry, rather than polled.

        ``warn_on_full_buffer=False``: a full pipe means the watchdog already
        has more than enough to force on, so a dropped byte changes nothing
        and the warning would be noise on an already-interrupted stderr.
        """
        with contextlib.suppress(ValueError, OSError):
            prior = signal.set_wakeup_fd(self._wake_w, warn_on_full_buffer=False)
            # Owned from HERE, not after the hand-back: the probe has already
            # pointed the interpreter at our pipe, and handing an occupied fd
            # back can itself fail (an owner that closed its fd before
            # releasing it makes the restore EBADF). Claiming first means such
            # a failure leaves the flag TRUE and `_close` still releases —
            # clearing it early would strand the interpreter writing signal
            # bytes into a pipe this guard is about to close, and thence into
            # whatever unrelated file inherits the number.
            self._owns_wakeup_fd = True
            if prior == -1:
                return
            signal.set_wakeup_fd(prior)  # occupied — put it back untouched
            self._owns_wakeup_fd = False

    def _reclaim_wakeup_fd(self, signum: int) -> None:
        """Re-offer for the wakeup fd at ARM time, and seed what it missed.

        Called from the handler, so it obeys the same reentrancy rule as its
        caller: ``set_wakeup_fd`` takes no lock the interrupted frame could
        hold (it is main-thread-only, which a handler always is, and stores an
        fd), and the seed is one ``os.write`` to our own pipe.

        Why re-offer at all: the entry claim (``_claim_wakeup_fd``) can be
        undone mid-phase and silently. asyncio takes the fd in
        ``add_signal_handler`` and hands back **-1** rather than the previous
        owner when the loop closes, so the phase's thread-agnostic channel is
        gone from the first nested async command onward. Arming is the moment
        it is worth asking again: the interrupt has happened, whoever took it
        has typically given it up, and everything after this point is the
        force path this channel exists to serve.

        Why the SEED: the watchdog forces on the LARGER of two per-channel
        delivery counts, and a channel that comes online at delivery #1 is
        permanently one behind — the interpreter had already declined to write
        this signal's byte before we took the fd back, so a further one
        would leave both counts at 1 and force nothing. Writing the byte the
        interpreter would have written credits the channel with the delivery
        that armed us; ``_watch`` needs no special case, because a raw signal
        number is already how it counts a wakeup delivery.
        """
        with contextlib.suppress(ValueError, OSError):
            prior = signal.set_wakeup_fd(self._wake_w, warn_on_full_buffer=False)
            self._owns_wakeup_fd = True  # claim first — see `_claim_wakeup_fd`
            if prior == -1:  # unowned — it is ours again, one delivery behind
                self._wake(bytes([signum]))
            elif prior != self._wake_w:  # someone else's: never seize, never seed
                signal.set_wakeup_fd(prior)
                self._owns_wakeup_fd = False

    def _wake(self, byte: bytes) -> None:
        with contextlib.suppress(OSError):
            os.write(self._wake_w, byte)

    def _read_wake(self, timeout: "float | None") -> "bytes | None":
        """Next wake byte; ``b''`` on EOF (write end closed), ``None`` on timeout."""
        ready, _, _ = select.select([self._wake_r], [], [], timeout)
        if not ready:
            return None
        return os.read(self._wake_r, 1)

    def _watch(self) -> None:
        """Watchdog thread: owns the force path end to end.

        Runs in ordinary thread context — never signal-handler context — so
        the force path cannot self-deadlock against a lock held by the frame
        a signal interrupted. It still assumes the MAIN thread may be wedged
        at an arbitrary point holding arbitrary locks, so everything on the
        force path is os-level or explicitly bounded (the listener flush is
        claim-then-join with a timeout; see
        ``logger.management.shutdown_listener``). ``os._exit`` is
        deliberate: nothing else reliably preempts a wedged synchronous
        teardown (there is no loop to cancel), and it skips atexit, hence
        the explicit listener flush.
        """
        # TWO CHANNELS REPORTING THE SAME DELIVERIES, and the loop believes
        # whichever has counted more. The handler writes its b"A"/b"F"
        # opcodes; the interpreter writes each signal's NUMBER as it arrives,
        # whenever this guard holds the wakeup fd (`_claim_wakeup_fd`). Both
        # tick once per delivered signal, so `max` is the true count — and it
        # stays true if a channel goes silent, which is the whole point.
        # Opcode bytes cannot be mistaken for signal numbers: "A"/"C"/"F" are
        # 65/67/70 and Linux has no signal above 64.
        #
        # The wakeup channel exists because THE HANDLER MAY NEVER RUN, which
        # is what the 2026-08-08 investigation found, in the exact case this
        # guard exists for. Signals pending in one dispatch pass are handled
        # in SIGNAL-NUMBER order, not arrival order, so SIGINT (2) always
        # precedes SIGTERM (15); the first handler RAISES, which ends that
        # pass early and leaves the other signal tripped but undispatched;
        # and the phase then wedges in a blocking call (`time.sleep`, `join`,
        # `read`) that reaches no eval checkpoint where the stranded handler
        # could catch up. No force byte was ever written, so the guard sat
        # out its whole teardown deadline before forcing — measured 52/60 in
        # a standalone reproduction, and the live shape behind
        # `test_mixed_signal_pair_forces_regardless_of_order` failing ~7% of
        # coverage runs. A wakeup byte is in the pipe before any of that
        # dispatch logic is reached.
        #
        # The handler channel exists because THE WAKEUP FD CAN BE TAKEN AWAY
        # MID-PHASE, and silently: asyncio claims it in `add_signal_handler`
        # and hands back -1 rather than the previous owner when the loop
        # closes, so one async command run inside a phase (`otto test` runs a
        # whole pytest session inside one) permanently ends our side of that
        # channel. Counting instead of switching modes is what makes that a
        # non-event — the opcodes were arriving all along.
        #
        # Foreign signals ride the same fd while this phase owns it, so
        # anything that is not one of the phase's own is skipped rather than
        # counted: a terminal resize must never force-exit a command.
        watched = {int(signum) for signum in self._signals}
        by_handler = by_wakeup = 0
        first_signum: "int | None" = None
        expires_at: "float | None" = None
        while True:
            # ABSOLUTE from the arming signal, never a per-byte idle timer:
            # every byte restarts the wait, and foreign signals ride this fd
            # while the phase owns it, so a re-timed wait lets a signal the
            # guard deliberately does NOT count postpone the only bound an
            # interrupted teardown has. Anything that RECURS suffices — a
            # resized terminal held down, or the suite re-arming SIGALRM
            # once per retried attempt (`otto/suite/_retry.py`) — and the
            # postponement is unbounded while it keeps arriving.
            remaining = None if expires_at is None else expires_at - time.monotonic()
            if remaining is not None and remaining <= 0:
                if self._closed:  # phase finished as the deadline landed
                    os.close(self._wake_r)
                    return
                break  # deadline expiry after arming; unreachable before it
            byte = self._read_wake(remaining)
            if self._closed or byte in (b"", b"C"):  # phase completed in time
                os.close(self._wake_r)
                return
            if byte is None:
                break  # deadline expiry after arming; unreachable before it
            if byte in (b"A", b"F"):
                by_handler += 1
            elif byte[0] in watched and (by_wakeup == 0 or _asks_again(byte[0])):
                by_wakeup += 1
                if first_signum is None:
                    first_signum = byte[0]
            else:
                continue  # someone else's signal, or a repeated hang-up: not ours to count
            if max(by_handler, by_wakeup) >= _FORCE_AFTER_DELIVERIES:
                break  # a further SIGINT or SIGTERM, on either channel: force now
            if expires_at is None:  # the graceful-teardown deadline starts here
                expires_at = time.monotonic() + self._bound
        # The handler's record is the authoritative "which signal was first",
        # and the exit code names the first. It is None only when no handler
        # ever ran, which is exactly when the wakeup channel has the answer.
        signum = self.interrupted_signum
        if signum is None:
            signum = first_signum if first_signum is not None else signal.SIGINT
        _run_force_exit_hooks()
        # _wake_r is deliberately left open here: this branch never returns,
        # and os._exit reclaims every fd (uniform ownership: the watchdog
        # closes the read end only on its retire paths).
        _exit_past_shutdown(128 + signum, self._shutdown_listener)

    def _close(self) -> None:
        """Retire a started watchdog; called from ``sync_phase``'s finally."""
        # Release the wakeup fd FIRST, and only if this guard is STILL its
        # owner: no further signal may write into a pipe that is about to
        # close, and b"C" must be the last thing the watchdog sees. Taking it
        # back is a read-modify-write because the C API has no query — and
        # the check is not ceremony, because ownership can change under us
        # (asyncio takes it in `add_signal_handler`), and clearing someone
        # else's registration would break their signal delivery exactly the
        # way an unconditional claim broke ours. Restores -1 rather than a
        # remembered number: the claim only happens when it WAS -1, and
        # writing back a stale fd could hand the interpreter one that has
        # since been closed and reused.
        if self._owns_wakeup_fd:
            with contextlib.suppress(ValueError, OSError):
                current = signal.set_wakeup_fd(-1)
                if current != self._wake_w:
                    signal.set_wakeup_fd(current)  # not ours any more — put it back
            self._owns_wakeup_fd = False
        self._wake(b"C")
        with contextlib.suppress(OSError):
            os.close(self._wake_w)
        # ident-check: if Thread.start() itself raised, joining the
        # never-started thread would raise and mask the original error.
        if self._watchdog is not None and self._watchdog.ident is not None:
            self._watchdog.join(timeout=5.0)

    def _on_signal(self, signum: int, _frame: Any) -> None:
        # Handler-reentrancy-safe — the operative criterion for a CPython
        # signal handler (which runs at a bytecode boundary on the main
        # thread, NOT in POSIX async-signal context): acquire no lock the
        # interrupted frame could hold. Attribute writes, os.write to the
        # self-pipe/stderr, and raise — nothing else.
        if self._closed:
            # sync_phase is unwinding (or has left): the restored prior
            # handler owns any later signal. Dropping this one beats raising
            # into the caller's finally blocks.
            return
        # The wake byte is written unconditionally, even while the guard also
        # owns the wakeup fd and the delivery is therefore already in the
        # pipe twice. The watchdog counts the two channels separately and
        # takes the larger, so the duplicate is free — and paying for it
        # keeps this channel live for a phase whose wakeup fd gets taken away
        # mid-flight, which asyncio does without giving it back.
        #
        # Which is not the same as this channel being sufficient: THIS
        # FUNCTION IS NOT GUARANTEED TO RUN. A signal pending alongside one
        # whose handler raises can stay undispatched until an eval checkpoint
        # that a wedged teardown never reaches. Hence two channels.
        first = self.interrupted_signum is None
        if first:
            self.interrupted_signum = signum
            self._reclaim_wakeup_fd(signum)
            self._wake(b"A")  # start the watchdog's deadline countdown
            with contextlib.suppress(OSError):
                os.write(2, self._notice)
        if signum == _HANG_UP:
            self._leave_terminals()
        if first:
            # Deliver the phase's own graceful-teardown path (pytest unwinds
            # fixtures on KeyboardInterrupt); every stop signal maps to it.
            raise SyncPhaseInterrupt(signum)
        if _asks_again(signum):
            self._wake(b"F")  # the watchdog force-exits at once


@contextlib.contextmanager
def sync_phase(
    *,
    deadline: "float | None" = None,
    what: str = "synchronous phase",
    install_handlers: bool = True,
) -> "Generator[SyncPhaseGuard, None, None]":
    """Two-stage policy for a synchronous phase's SIGINT, SIGTERM and SIGHUP.

    The sibling of :func:`run_command` for phases that own their own event
    loops (the in-process pytest session): the first signal raises
    ``KeyboardInterrupt`` (:class:`SyncPhaseInterrupt`) into the phase — its
    graceful teardown — and arms the teardown deadline (*deadline*, else the
    installed run policy's ``teardown_deadline``); a further SIGINT or SIGTERM,
    or the deadline expiring, makes a watchdog thread run the force-exit
    hooks, flush the log listener (bounded), and ``os._exit(128 + signum)``.
    The watchdog is spawned at entry in normal context so the force path
    never executes in signal-handler context, where a single lock
    acquisition can deadlock against the interrupted frame.

    ``install_handlers=False`` yields an inert guard — no handlers, no
    watchdog. This is the library/test seam (mirroring ``_CommandRun``'s),
    and what callers on a non-main thread must use: signal handlers are a
    main-thread-only facility, and installing (the default) off the main
    thread raises ``RuntimeError``.

    Handlers are restored on exit and the watchdog retired. Two irreducible
    one-bytecode windows exist at entry and exit where the guard's handler
    is live but the ``with`` frame cannot observe the raise; the escaping
    :class:`SyncPhaseInterrupt` carries the signal number so callers can
    still honor ``128 + signum``. A phase completing at the same instant
    its deadline expires may still take the force path — same exit code,
    hooks are idempotent, harmless.
    """
    from .invocation import current_policy

    bound = current_policy().teardown_deadline if deadline is None else deadline
    # Resolved to a concrete callable here, in normal context; only the
    # watchdog calls it, and only on the force path.
    guard = SyncPhaseGuard(bound, what, _bounded_log_flush())
    if not install_handlers:
        yield guard
        return
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("sync_phase() must be entered from the main thread")
    prior: "dict[int, Any]" = {}
    try:
        guard._start()  # noqa: SLF001 — sync_phase owns its guard's lifecycle
        for sig in guard._signals:  # noqa: SLF001
            prior[sig] = signal.signal(sig, guard._on_signal)  # noqa: SLF001
        # Joined once the handlers are actually installed, so a nested command
        # never defers to a phase that does not own the signals.
        _phase_guards.append(guard)
        yield guard
    finally:
        # Unconditional, and by IDENTITY: a "did I join?" flag would be a
        # one-bytecode window of exactly the kind this entry path already has
        # — a signal landing between the append and the flag's store would
        # leave this guard in the list for the life of the process, and every
        # later command would silently defer to a phase that had ended. The
        # suppress covers the entry that raised before joining; removal can
        # never take an enclosing phase's guard, which is a different object.
        with contextlib.suppress(ValueError):
            _phase_guards.remove(guard)
        # Order matters: close the guard's ears first (making _on_signal a
        # no-op), THEN restore handlers — built incrementally above, so an
        # entry-window raise restores exactly what was installed — THEN
        # retire the watchdog: cancel-last means a signal that armed it
        # microseconds earlier is still caught by the closed check.
        guard._closed = True  # noqa: SLF001
        for sig, handler in prior.items():
            signal.signal(sig, handler)
        guard._close()  # noqa: SLF001


def _run_force_exit_hooks() -> None:
    """Run registered hooks newest-first; a failing hook never masks the exit."""
    for hook in reversed(list(_force_exit_hooks)):
        with contextlib.suppress(Exception):
            hook()


def _bounded_log_flush() -> "Callable[[], None]":
    """Return the force path's log flush: the listener stopped, joined for a bounded time.

    A factory, because the import must happen in normal context: the
    synchronous phase's watchdog calls the result where it may not import.
    """
    from .logger.management import shutdown_listener

    return functools.partial(shutdown_listener, join_timeout=_FORCE_FLUSH_JOIN)


def _exit_past_shutdown(code: int, flush_logs: "Callable[[], None]") -> NoReturn:
    """Leave the process with *code* now, skipping the interpreter's shutdown.

    The force path's last step wherever unwinding cannot be trusted to end:
    a synchronous phase wedged in its teardown, and a command whose
    abandoned prompt thread may be inside a stdout or stderr write (shutdown
    flushes those streams, and would wait on that thread's lock or abort on
    it). ``os._exit`` skips ``atexit``, hence *flush_logs* first; it must be
    bounded (:func:`_bounded_log_flush`). The caller has run the force-exit
    hooks.

    Nothing the flush raises stops the exit, a ``KeyboardInterrupt``
    included: on a command's main thread the loop has given SIGINT back to
    Python's default handler by now, and one more press during the flush
    would otherwise unwind into the very shutdown this function exists to
    skip.
    """
    try:
        flush_logs()
    finally:
        os._exit(code)


def _prompt_may_be_writing() -> bool:
    """Whether a prompt's thread may be inside a terminal write, giving the prompt up.

    Asked once, by a forced exit. No live prompt, or one whose thread is
    quiet, is ``False``; :meth:`_PromptHandoff.give_up` says what quiet
    promises, and for which prompts.
    """
    handoff = _PromptHandoff.live
    return handoff is not None and not handoff.give_up()


class _CompensationExpired(Exception):  # noqa: N818 — internal control-flow signal, never leaves compensate()
    """Internal: :func:`compensate`'s always-armed *timeout* fired first."""


def _mark_expired(expiry: "asyncio.Future[None]") -> None:
    """Timer callback for *timeout*: SIGNAL the bound, never touch the work.

    Deliberately not ``task.cancel``: see :func:`_shielded_or_expired` for
    why cancelling the work from a timer makes the expiry indistinguishable
    from the caller's own interrupt.
    """
    if not expiry.done():
        expiry.set_result(None)


async def _shielded_or_expired(
    task: "asyncio.Task[R]", expiry: "asyncio.Future[None] | None"
) -> "R":
    """Await *task* under a shield; raise :class:`_CompensationExpired` if *expiry* fires first.

    Without *expiry* this IS the plain shielded await :func:`compensate` has
    always done, statement for statement — the bound-free path is not
    re-implemented, it is the first branch.

    With one, the shield and the expiry signal are raced through
    :func:`asyncio.wait`, which never reports a CHILD's outcome as an
    exception. So a ``CancelledError`` leaving this coroutine means the
    CALLER was cancelled and nothing else, and expiry arrives as its own
    exception rather than as a cancellation. That distinction is the whole
    reason the bound is not a simple ``call_later(timeout, task.cancel)``:
    cancelling the work under a shield raises ``CancelledError`` in the
    awaiting frame too, and before 3.11's ``Task.cancelling`` there is no way
    to tell that from an interrupt the caller sent — which would leave
    :func:`compensate` either inventing a cancellation for a caller who never
    asked for one, or swallowing a real one.

    The shield wrapper is dropped on every exit but the one that consumed it,
    exactly as a bare ``await asyncio.shield(task)`` does when cancelled:
    cancelling the wrapper is also what marks the inner task's eventual
    exception retrieved.

    On the expiry side the TASK, not the wrapper, decides whether there was
    anything left to abandon — see the second branch below for the
    one-callback-hop window that makes the difference.
    """
    if expiry is None:
        return await asyncio.shield(task)
    shielded = asyncio.shield(task)
    try:
        await asyncio.wait({shielded, expiry}, return_when=asyncio.FIRST_COMPLETED)
        if shielded.done():
            # A compensation that resolves in the same turn its bound expires
            # is honored, not abandoned: result, failure, or the inner task's
            # own cancellation, all raised/returned as the bound-free path
            # would.
            return shielded.result()
        if task.done():
            # SAME RULE, ONE CALLBACK HOP LATER, and the wrapper cannot be
            # trusted to say so: ``Future.set_result`` schedules done-callbacks
            # with ``call_soon``, so the expiry signal can reach
            # ``asyncio.wait``'s waiter while the shield wrapper's own callback
            # is STILL QUEUED over work that has already finished. Reading the
            # wrapper alone then reports a completed compensation as abandoned
            # and throws its result away — reproduced deterministically at a
            # two-hop offset on 3.10 and 3.14 (a rollback that yields twice
            # before returning). The task is the authority on whether the work
            # is done; the wrapper is only how we wait for it.
            return task.result()
        raise _CompensationExpired
    finally:
        if not shielded.done():
            shielded.cancel()


def _arm_teardown_deadline(
    task: "asyncio.Task[Any]", deadline: "float | None"
) -> "asyncio.TimerHandle":
    """Arm :func:`compensate`'s *deadline*: cancel *task* once teardown pressure has run out.

    ``None`` reads the installed run policy's ``teardown_deadline``.
    """
    from .invocation import current_policy

    bound = current_policy().teardown_deadline if deadline is None else deadline
    return asyncio.get_running_loop().call_later(bound, task.cancel)


def held_cancellation(exc: BaseException) -> "asyncio.CancelledError | None":
    """Return *exc* when it is a cancellation, else ``None``: :func:`compensate`'s *held*.

    The one place that decides which caught exception a compensating action
    must keep: a cancellation is held (a cleanup failure never replaces it),
    any other error keeps today's precedence.
    """
    return exc if isinstance(exc, asyncio.CancelledError) else None


@contextlib.asynccontextmanager
async def undone_after(
    undo: "Callable[[], Coroutine[Any, Any, None]]", *, what: str
) -> "AsyncGenerator[None, None]":
    """Run *undo* through :func:`compensate` when the body ends, however it ends.

    The one spelling of "do, then always undo" for an undo that must not be
    torn by an interrupt: on a normal exit the undo runs as a compensating
    action; when the body raised, the undo runs with the body's cancellation
    held (:func:`held_cancellation`), so a failing or expired undo cannot
    replace it, and the body's exception is re-raised. Any other body error
    keeps its precedence: a failing undo replaces it.

    *undo* is called once, only when the body has ended, and *what* names the
    action in ``compensate``'s log lines.
    """
    try:
        yield
    except BaseException as exc:
        await compensate(undo(), what=what, held=held_cancellation(exc))
        raise
    else:
        await compensate(undo(), what=what)


class OwnWork:
    """One piece of otto's own work (an undo, a question otto asks for itself) while it is *live*.

    Where the session of an ``as_user()`` block has ended, work that began after the block
    still runs, as the login, and a command of the user's is refused.
    """

    __slots__ = ("live",)

    def __init__(self) -> None:
        self.live = True


_OWN_WORK: "contextvars.ContextVar[OwnWork | None]" = contextvars.ContextVar(
    "otto_own_work", default=None
)


@contextlib.contextmanager
def marked_as(work: "OwnWork | None") -> Generator[None, None, None]:
    """Run the block, and the tasks it starts, as part of *work*; ``None``: as the user's own."""
    before = _OWN_WORK.get()
    _OWN_WORK.set(work)
    try:
        yield
    finally:
        _OWN_WORK.set(before)  # by value: an abandoned block may end in another context


def current_own_work() -> "OwnWork | None":
    """Return the work the caller is part of, or ``None`` when there is none or it is over."""
    work = _OWN_WORK.get()
    return work if work is not None and work.live else None


async def own_work(coro: "Coroutine[Any, Any, R]") -> R:
    """Run *coro* as one piece of otto's own work, which is over when *coro* is."""
    work = OwnWork()
    try:
        with marked_as(work):
            return await coro
    finally:
        work.live = False  # for a task that *coro* left behind


# Two overloads for one runtime signature: the ``None`` in the return type is
# the *timeout* expiry's answer (see the docstring), so it exists only for
# callers that opt in — a caller that passes no bound still gets ``R``, and the
# static contract of every pre-existing call site is unchanged.
@overload
async def compensate(
    coro: "Coroutine[Any, Any, R]",
    *,
    deadline: "float | None" = ...,
    timeout: None = ...,
    what: str = ...,
    held: "asyncio.CancelledError | None" = ...,
) -> "R": ...


@overload
async def compensate(
    coro: "Coroutine[Any, Any, R]",
    *,
    deadline: "float | None" = ...,
    timeout: float,
    what: str = ...,
    held: "asyncio.CancelledError | None" = ...,
) -> "R | None": ...


async def compensate(
    coro: "Coroutine[Any, Any, R]",
    *,
    deadline: "float | None" = None,
    timeout: "float | None" = None,
    what: str = "compensating action",
    held: "asyncio.CancelledError | None" = None,
) -> "R | None":
    """Run a rollback/undo coroutine to completion even if the caller is cancelled.

    The chaos spec's shielded-compensating-action helper: an interrupt
    landing mid-compensation must not tear it (a half-run rollback is worse
    than none). Cancellation arriving while *coro* runs is HELD — the inner
    work continues under ``asyncio.shield`` — and re-raised once the
    compensation resolves. With no cancellation this is a plain await —
    results and exceptions pass through unchanged. Once a cancellation is
    held it wins over a late compensation failure (the failure is logged,
    the cancellation re-raises).

    TWO BOUNDS, AND THEY ARE NOT ALTERNATIVES — they differ in WHEN THE CLOCK
    STARTS, which is what the two names say:

    *deadline* is TEARDOWN PRESSURE. It is armed by the FIRST HELD
    CANCELLATION and by nothing else (``None`` reads the installed run
    policy's ``teardown_deadline``): with nobody interrupting, a compensating
    action is allowed to take as long as it takes, because a rollback torn
    off half-run is worse than a slow one. A caller that passes neither bound
    gets exactly that, forever.

    *timeout* is the CALLER'S OWN BOUND on the work, counted from the call
    (the sense :func:`asyncio.wait_for` gives the word) and armed whether or
    not anyone ever interrupts. It is opt-in for the same reason *deadline*
    is conditional: it is right only where the compensating action is itself
    best-effort AND its healthy cost is known — a single remote ``rm`` (the
    shell backend's interrupted-put cleanup), a listener reap (the nc
    backend's) — so that truncating it beats holding teardown. Do not give it
    to a rollback that must not be left half-run.

    With BOTH set the earlier expiry wins, and neither restarts: *timeout*
    counts from the call and *deadline* from the interrupt, so a *timeout* no
    larger than *deadline* makes *deadline* dead weight, and a second
    interrupt re-enters the shielded await without rearming either timer.

    A TIE GOES TO THE WORK: a compensation that has finished when its bound
    is observed is honored — result, failure or cancellation — never reported
    abandoned, at every scheduling offset between the two events: the task,
    not the shield wrapper, is what gets asked, because the wrapper's own
    done-callback can still be a hop behind the work.

    ON EXPIRY, either bound: the inner task is cancelled and joined, so
    nothing outlives this call, and the abandonment is logged at WARNING
    naming *what* — a compensating action that did not finish is
    operator-visible state (a temp left on a device, a rollback half-applied),
    whatever the caller does next. The OUTCOME follows the caller's own: a
    held cancellation still re-raises, so an interrupted caller keeps its
    interrupt; with no cancellation held — reachable only under *timeout* —
    the call RETURNS ``None`` instead of inventing a ``CancelledError`` for a
    caller who never asked for one. Hence the ``R | None`` return: the
    ``None`` is the "bound fired, nothing to report" answer, and it exists
    only for callers that opt in.

    *held* is a cancellation the CALLER HAS ALREADY CAUGHT — a cleanup run
    from ``except BaseException as exc:`` passes ``held_cancellation(exc)``.
    Supplied, the call starts exactly as if that cancellation had just landed
    on it: *deadline* is armed at entry (teardown pressure has already
    started), the supplied object is the one re-raised whatever later
    cancellations or work failures happen (a failure is logged at WARNING),
    and an expiry of either bound re-raises it rather than returning
    ``None``. Without it, a failing cleanup in an ``except CancelledError``
    handler would replace the caller's interrupt with its own error.
    Omitted, the call is unchanged.

    Tier-1 determinism: both expiries are ``call_later`` timers — tests drive
    them with ``deadline=0`` / ``timeout=0`` (fires on the next loop turn),
    never wall-clock waits.
    """
    from .invocation import start_unstopped

    task = start_unstopped(own_work(coro))
    # Cancelled before its first step, the task never reaches *coro*.
    task.add_done_callback(lambda _: coro.close())
    deadline_timer: "asyncio.TimerHandle | None" = None
    if held is not None:
        deadline_timer = _arm_teardown_deadline(task, deadline)
    timeout_timer: "asyncio.TimerHandle | None" = None
    expiry: "asyncio.Future[None] | None" = None
    if timeout is not None:
        loop = asyncio.get_running_loop()
        expiry = loop.create_future()  # ty: ignore[unsound-assignment] — typeshed types create_future() as Future[Any]
        timeout_timer = loop.call_later(timeout, _mark_expired, expiry)
    try:
        while True:
            try:
                result = await _shielded_or_expired(task, expiry)
            except _CompensationExpired:
                # The caller's own bound, and the one path that reaches here
                # with the work still RUNNING: cancel it, then join it, so a
                # compensation this call gave up on cannot outlive the call.
                task.cancel()
                logger.warning(f"otto: {what} abandoned before completion")
                try:
                    # gather(return_exceptions=True), so the join neither
                    # raises the work's own failure nor leaves it unretrieved;
                    # a cancellation landing HERE is the caller's, and is held
                    # like any other.
                    await asyncio.gather(task, return_exceptions=True)
                except asyncio.CancelledError as exc:
                    if held is None:
                        held = exc
                if held is not None:
                    raise held from None
                return None
            except asyncio.CancelledError as exc:
                if not task.cancelled():
                    # OUR wrapper was cancelled, not the work: hold the
                    # cancellation, keep the work running, bound it.
                    if held is None:
                        held = exc
                        deadline_timer = _arm_teardown_deadline(task, deadline)
                    continue
                # The deadline (or loop shutdown) cancelled the work itself.
                logger.warning(f"otto: {what} abandoned before completion")
                if held is not None:
                    raise held from None
                raise
            except Exception:
                if held is not None:
                    logger.warning(f"otto: {what} failed during shielded unwind", exc_info=True)
                    raise held from None
                raise
            if held is not None:
                raise held from None
            return result
    finally:
        for timer in (deadline_timer, timeout_timer):
            if timer is not None:
                timer.cancel()


_INTERRUPT_STATUS_LINE = (
    "otto: interrupted — cleaning up remote sessions (interrupt again to abandon cleanup)"
)


_REFUSED_HOST_WORK_LINE = "otto: cleanup abandoned — host work after the forced interrupt refused"
"""The forced run's one line for host work its abandoned body still tried (see below)."""


def _report_refused_host_work(loop: asyncio.AbstractEventLoop) -> None:
    """Report host work the abandoned body still tries on *loop* in one line, not a traceback.

    Installed once a run is forced, after its hosts are abandoned: a
    ``finally`` in the body that runs a command then raises
    :class:`~otto.host.loop_owner.HostLoopForcedError` (an
    ``otto.invocation._ForcedLoopRefusal``), which ``asyncio.run``
    would print as an unhandled exception during shutdown, traceback and
    all. That error alone becomes one best-effort line on stderr, beside the
    interrupt status line, and only the first time; every other exception
    goes to the handler the loop had before (asyncio's default when none).
    """
    previous = loop.get_exception_handler()
    reported = False

    def handler(target: asyncio.AbstractEventLoop, context: "dict[str, Any]") -> None:
        nonlocal reported
        from .invocation import _ForcedLoopRefusal  # this path only: off the startup graph
        from .utils import print_stderr

        if not isinstance(context.get("exception"), _ForcedLoopRefusal):
            if previous is not None:
                previous(target, context)
            else:
                target.default_exception_handler(context)
            return
        if reported:
            return
        reported = True
        print_stderr(_REFUSED_HOST_WORK_LINE)

    loop.set_exception_handler(handler)


class _InterruptedCommand(Exception):  # noqa: N818 — name fixed by the chaos-plan spec
    """Internal: the command was interrupted; carries signal + force flag out of the loop."""

    def __init__(self, signum: int, forced: bool) -> None:
        super().__init__(signum, forced)
        self.signum = signum
        self.forced = forced


class _ForcedAbandon(Exception):  # noqa: N818 — see _InterruptedCommand: interface-fixed name
    """Internal: the force event fired while awaiting a lifecycle stage."""


class _ForcedStop(Exception):  # noqa: N818 — internal control-flow signal, never leaves run_command()
    """Internal: a stop the body began itself ran past its deadline, and was forced."""


class _CommandRun:
    """Two-stage interrupt state machine for a single command invocation.

    First signal: cancel the body, announce, start the teardown deadline.
    A further SIGINT or SIGTERM, or deadline expiry: set the force event —
    every lifecycle await races against it via :meth:`_race_force`, so the
    run abandons whatever it was waiting on. ``install_handlers=False`` is the tier-1 test
    mode: tests call :meth:`_on_signal` directly.
    """

    def __init__(self, *, teardown_deadline: float, install_handlers: bool = True) -> None:
        from .utils import leave_terminals

        self.teardown_deadline = teardown_deadline
        self.install_handlers = install_handlers
        self._leave_terminals = leave_terminals
        self.interrupted: "int | None" = None
        self.forced = False
        self._force = asyncio.Event()
        self._deadline_handle: "asyncio.TimerHandle | None" = None
        self._body: "asyncio.Task[Any] | None" = None
        self._loop: "asyncio.AbstractEventLoop | None" = None

    def _arm_deadline(self) -> None:
        """Start the teardown deadline, whose expiry sets the force event; once per run.

        The one arm, whichever stop started the teardown: a first signal, an
        external cancellation, or the body's own stop
        (:func:`arm_stop_deadline`). A later stop keeps the deadline the
        first one set, so the teardown's bound is never extended.
        """
        if self._deadline_handle is None:
            self._deadline_handle = asyncio.get_running_loop().call_later(
                self.teardown_deadline, self._on_deadline
            )

    def _on_deadline(self) -> None:
        """Force the stop once the teardown deadline ran out, naming the bound and its lever.

        The one place a deadline-forced stop is reported, whichever stop armed
        it. A further SIGINT or SIGTERM forces the stop too, but that is the person's
        choice and names no deadline.
        """
        logger.warning(
            f"otto: cleanup overran the teardown deadline ({self.teardown_deadline:g} s) "
            "and was forced; raise OTTO_TEARDOWN_DEADLINE to give it longer"
        )
        self._force.set()

    def _on_signal(self, signum: int) -> None:
        """Loop-callback signal entry: first → graceful, repeat → force."""
        from .utils import print_stderr

        if self.interrupted is None:
            self.interrupted = signum
            if self._body is not None:
                self._body.cancel()
            self._arm_deadline()
            # Best-effort status line, emitted LAST: cancellation and the
            # deadline are already committed, whatever becomes of stderr.
            print_stderr(_INTERRUPT_STATUS_LINE)
        elif _asks_again(signum):
            self._force.set()
        if signum == _HANG_UP:
            self._leave_terminals()

    async def _race_force(self, aw: "Coroutine[Any, Any, Any] | asyncio.Task[Any]") -> Any:
        """Await *aw* unless the force event fires first.

        On force: mark forced and raise :class:`_ForcedAbandon`, leaving *aw*
        running — ``asyncio.run``'s finalization cancels it at loop close,
        which is the hard-abort path (transports close abruptly).
        """
        target = asyncio.ensure_future(aw)
        waiter = asyncio.ensure_future(self._force.wait())
        try:
            await asyncio.wait({target, waiter}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiter.cancel()
        if target.done():
            return target.result()
        self.forced = True
        raise _ForcedAbandon

    async def _main(self, coro: "Coroutine[Any, Any, R]") -> R:
        from .invocation import acquire_boundary

        loop = asyncio.get_running_loop()
        # First, before the body: this fresh loop has no sweep in progress. The
        # last release (this one, unless a nested boundary is still held) closes
        # every host that connected on the loop, context or not.
        boundary = acquire_boundary(loop, deadline=self.teardown_deadline)
        installed: "list[int]" = []
        if self.install_handlers:
            for signum in _stop_signals():
                try:
                    loop.add_signal_handler(signum, self._on_signal, signum)
                    installed.append(signum)
                except (NotImplementedError, RuntimeError):  # noqa: PERF203 — three iterations at most, not a hot path
                    # Non-main thread or unsupported platform: default
                    # dispositions stay — exactly today's behavior.
                    break
        # Names the loop in the sweep's debug line. Not registered in
        # ``otto.host.loop_owner.LOOP_LABELS``: that import is kept off every
        # command's path (the import budget), and only a HostLoopError reads it.
        label = f"the {getattr(coro, '__qualname__', 'command')} command's loop"
        self._loop = loop
        result: Any = None
        body_error: "BaseException | None" = None
        active: "contextvars.Token[_CommandRun | None] | None" = None
        try:
            # Before the body's task exists: it copies the context at creation, so
            # the body and every task it spawns see this run (arm_stop_deadline).
            active = _ACTIVE_RUN.set(self)
            self._body = asyncio.ensure_future(coro)
            try:
                result = await self._race_force(self._body)
            except asyncio.CancelledError as exc:
                if self.interrupted is None:
                    # External task-level cancellation, not our signal (an
                    # embedder cancelled the command task — unreachable from
                    # the POSIX main-thread CLI, where cancellation only
                    # arrives via _on_signal). The cancel hit OUR await, not
                    # necessarily the body's: cancel and join the body, then
                    # let the sweep below run; the cancellation re-raises
                    # after it (body_error path).
                    #
                    # Arm the deadline BEFORE the join (final-review Finding
                    # 2): a body whose cancellation UNWIND hangs (catches the
                    # first cancel and parks again) must not stall this
                    # embedder's cancellation forever — nothing else arms
                    # the force event when no signal was seen. Racing the
                    # join via _race_force bounds it exactly like the signal
                    # path: on expiry _race_force marks ``forced`` and raises
                    # _ForcedAbandon, which the sweep's own ``not
                    # self.forced`` guard below then also skips, matching
                    # force semantics.
                    #
                    # suppress(BaseException), not CancelledError (final-
                    # review Finding 4): a body that answers cancellation
                    # with a DIFFERENT exception must not let that exception
                    # propagate PAST the sweep — cancel wins. Whatever the
                    # join raises (the body's own translated exception, or
                    # _ForcedAbandon on deadline expiry) is discarded here;
                    # the external cancellation captured in body_error below
                    # is what ultimately propagates, and only AFTER the
                    # sweep has had its chance to run.
                    self._arm_deadline()
                    self._body.cancel()
                    with contextlib.suppress(BaseException):
                        await self._race_force(self._body)
                    body_error = exc
            except _ForcedAbandon:
                pass
            except BaseException as exc:  # noqa: BLE001 — body outcome deferred past the sweep
                body_error = exc
            if not self.forced:
                with contextlib.suppress(_ForcedAbandon):
                    await self._race_force(boundary.release(label=label, loop_ends=True))
            # Forced before or during the release: abandon the loop's hosts now,
            # with no await, so a close the abandoned body or a cut-short sweep
            # awaits on the way out finds nothing to drain, and nothing dials
            # anew. The boundary stays held; the loop's close forgets it.
            if self.forced:
                boundary.force(label=label)
                _report_refused_host_work(loop)
        finally:
            if self._deadline_handle is not None:
                self._deadline_handle.cancel()
            for signum in installed:
                loop.remove_signal_handler(signum)
            if active is not None:
                _ACTIVE_RUN.reset(active)
        if body_error is not None:
            raise body_error
        if self.interrupted is not None:
            raise _InterruptedCommand(self.interrupted, self.forced)
        if self.forced:
            raise _ForcedStop
        return result  # type: ignore[no-any-return]  # None only reachable on the raise paths above


def yields_to_signal(exc: BaseException) -> bool:
    """Whether *exc*, raised by a command body, gives way to a signal that stops the run.

    Two kinds do, whichever came first. An exception class that sets
    ``yields_to_signal = True`` describes how a run ended (a timed monitor
    run whose collection died) rather than a failure the person must see
    over their own interrupt; this is the one reader of that marker. And
    ``EIO`` is what a print meets on a terminal that is gone, often before
    the hang-up itself is handled. :func:`run_command` then logs the error
    and exits with the signal's status (``128 + signum``). Every other body
    error keeps its precedence over a signal.
    """
    return getattr(type(exc), "yields_to_signal", False) is True or (
        isinstance(exc, OSError) and exc.errno == errno.EIO
    )


_ACTIVE_RUN: "contextvars.ContextVar[_CommandRun | None]" = contextvars.ContextVar(
    "otto_command_run", default=None
)


def arm_stop_deadline() -> None:
    """Bound the stop a command body has begun itself by the teardown deadline.

    For a body that ends on its own terms (a timed run that ran out) and
    now cleans up: the deadline a first signal arms starts now, without
    recording a signal or cancelling the body. If it expires, the run is
    forced exactly as after a signal, and :func:`run_command` exits with
    status 1 once the force-exit hooks have run. A signal that arrives
    meanwhile is still the exit cause (``128 + signum``). Calling it again
    neither re-arms nor moves the deadline.

    Outside a :func:`run_command` run on the running loop (a library caller
    with its own loop) it does nothing.
    """
    run = _ACTIVE_RUN.get()
    if run is None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if run._loop is loop:  # noqa: SLF001 — module-private collaborator
        run._arm_deadline()  # noqa: SLF001 — module-private collaborator


def run_command(
    coro: "Coroutine[Any, Any, R]",
    *,
    teardown_deadline: "float | None" = None,
    _controller: "_CommandRun | None" = None,
) -> R:
    """Run *coro* as a command body under otto's lifecycle policy.

    Holds a cleanup boundary on the command's loop for the body's duration;
    releasing it closes every host that connected on that loop, context or
    not, before the loop exits. On interruption the body is cancelled first,
    which stops its commands (``ShellSession._stop_cancelled``). However the
    body ends, a command that another task still runs is stopped too
    (``otto.invocation._stop_commands``); only then are the sessions closed
    (:meth:`~otto.host.session.SessionManager.close_all`).

    Then it raises ``SystemExit(128 + signum)`` — 130 for SIGINT, 143 for
    SIGTERM, 129 for SIGHUP — after the graceful sweep, or after abandoning
    it on a further SIGINT or SIGTERM / teardown-deadline expiry (then the
    registered force-exit hooks run, after the loop has closed). One forced
    exit does not raise: when an
    :func:`interruptible_prompt` thread may still be writing to the terminal,
    the process exits with that status directly, past the interpreter's
    shutdown (``atexit`` handlers do not run; the log listener is flushed
    first, bounded). SIGHUP also points stdout and stderr at ``/dev/null``
    where they are a terminal, a live one included (``kill -HUP``).

    A further SIGINT that lands once the command has given the signal back,
    while the loop is still returning, exits the same way: the same status,
    and after a forced abandon the same hooks. A stop the
    body began itself and bounded with :func:`arm_stop_deadline` that runs
    past the deadline is forced the same way and exits with status 1, or
    130 when a SIGINT lands while its loop is still returning. A stop the
    deadline forced logs one WARNING naming ``OTTO_TEARDOWN_DEADLINE``.
    With no explicit *teardown_deadline*, it reads the
    installed run policy's, which the run filled from
    ``OTTO_TEARDOWN_DEADLINE`` when it was prepared (10 s when no policy is
    installed). ``_controller`` is a test seam: tier-1 tests inject
    a ``_CommandRun(install_handlers=False)`` they hold a reference to.
    """
    from .invocation import current_policy

    deadline = (
        current_policy().teardown_deadline if teardown_deadline is None else teardown_deadline
    )
    ctrl = (
        _controller
        if _controller is not None
        # A command nested inside a sync_phase leaves the dispositions ALONE.
        # asyncio's remove_signal_handler restores default_int_handler/SIG_DFL
        # rather than the handler it displaced, so an installing nested
        # command hands the enclosing phase's signals to asyncio's defaults on
        # its way out — deleting the phase's two stages outright: the next
        # SIGINT arms nothing and the next SIGTERM kills at SIG_DFL, skipping
        # the force hooks and the bounded log flush. Deferring costs the
        # nested body nothing, because the phase delivers the same two stages
        # to it: the guard's KeyboardInterrupt lands inside this loop and
        # cancels the body exactly as the loop callback would have.
        else _CommandRun(teardown_deadline=deadline, install_handlers=not _phase_owns_signals())
    )
    try:
        return asyncio.run(ctrl._main(coro))  # noqa: SLF001 (_main is test-visible seam, required for tier-1 state machine testing)
    except BaseException as exc:
        _exit_if_stopped(ctrl, exc)
        raise


def _exit_if_stopped(ctrl: _CommandRun, error: BaseException) -> None:
    """Leave with the status of the stop *ctrl* recorded; return where *error* stands.

    The one place that decides it, once the loop has closed: a signal counts
    the same whether it landed before the body's *error* or during the cleanup.
    """
    if ctrl.interrupted is None and not ctrl.forced:
        return
    signum = ctrl.interrupted
    late = _is_late_interrupt(error)
    if signum is None and late:  # the first signal of a stop the body began itself
        signum = signal.SIGINT
    if not late and not isinstance(error, (_InterruptedCommand, _ForcedStop)):
        if signum is None or not yields_to_signal(error):
            if ctrl.forced:  # the error stands, and the hooks run all the same
                _run_force_exit_hooks()
            return
        logger.warning(f"otto: stopped by {signal.Signals(signum).name}, after: {error!r}")
    _exit_with(1 if signum is None else 128 + signum, forced=ctrl.forced)


def _exit_with(status: int, *, forced: bool) -> "NoReturn":
    """Leave a stopped command with *status*; a forced one runs its hooks first.

    The one exit core of every stop: an interruption, and a forced stop the
    body began itself (:func:`arm_stop_deadline`).
    """
    if forced:
        # Decided, and the flush resolved, BEFORE the hooks: SIGINT is the
        # default handler's again, and a press during the hooks must not
        # unwind past the exit below into the interpreter's shutdown.
        flush_logs = _bounded_log_flush() if _prompt_may_be_writing() else None
        try:
            _run_force_exit_hooks()
        finally:
            if flush_logs is not None:
                _exit_past_shutdown(status, flush_logs)
    raise SystemExit(status) from None


def _is_late_interrupt(exc: BaseException) -> bool:
    """Whether *exc* is a SIGINT that landed after an interrupted run's ``_main`` finished.

    ``_main`` removes its loop signal handlers in its ``finally``, and
    asyncio puts Python's default SIGINT handler back there. Until
    ``asyncio.run`` returns, a further SIGINT raises ``KeyboardInterrupt``
    inside the loop. It leaves ``asyncio.run`` as that ``KeyboardInterrupt``,
    or, when it struck before the loop had run the stop scheduled for the
    finished command, as the ``RuntimeError`` asyncio's own cleanup raises on
    meeting that stop, with the ``KeyboardInterrupt`` as its context.

    The caller asks only for a run that already recorded a signal or was
    forced: with neither, a ``KeyboardInterrupt`` is not that run's to
    interpret (a command nested in a :func:`sync_phase` receives the phase's
    interrupt this way).
    """
    return isinstance(exc, KeyboardInterrupt) or (
        isinstance(exc, RuntimeError) and isinstance(exc.__context__, KeyboardInterrupt)
    )
