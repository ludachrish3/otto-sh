"""Async host abstraction: the Host protocol, BaseHost ABC, and run helpers."""

import asyncio
import functools
import inspect
import math
import re
import shlex
from abc import ABC, abstractmethod
from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Coroutine,
    Generator,
    Mapping,
    Sequence,
)
from contextlib import (
    AbstractAsyncContextManager,
    asynccontextmanager,
    contextmanager,
    nullcontext,
    suppress,
)
from contextvars import ContextVar
from dataclasses import (
    dataclass,
    field,
    replace,
)
from logging import (
    DEBUG,
    INFO,
    WARNING,
    Filter,
    LogRecord,
    getLogger,
)
from pathlib import Path
from types import FunctionType
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    ClassVar,
    Concatenate,
    Literal,
    ParamSpec,
    Protocol,
    TypedDict,
    TypeGuard,
    TypeVar,
    cast,
)

from pydantic import SecretStr
from typing_extensions import Never, Self, Unpack, final, override

from .. import layout
from ..cancel_safe import cancel_until_done, result_within
from ..logger.mode import ExecLogContext, LogMode, effective_mode
from ..result import CommandNotRunError, CommandResult, NotRunResult, Result, Results
from ..utils import (
    Arg,
    AwaitableContext,
    Exclude,
    Opt,
    Status,
    WaitTimeoutError,
    cli_exposed,
    wait_for_async,
)

# Runtime imports, not TYPE_CHECKING ones: of these four, ``UserSupport``,
# ``InventoryRef`` and ``LabInfo`` are ``default_factory`` callables on
# :class:`BaseHost`'s dataclass fields and ``RuntimeOnly`` is field metadata, so
# all must exist when the class body executes. Each is a leaf (stdlib, or
# ``otto.errors`` for ``construction``), so none adds an edge beyond itself.
from .capability_grid import SessionIdentity, UserSupport
from .construction import RuntimeOnly
from .identity import ROOT_LOGIN
from .inventory_ref import InventoryRef
from .lab_info import LabInfo
from .options import DEFAULT_COMMAND_TIMEOUT as _DEFAULT_COMMAND_TIMEOUT
from .options import DEPTH_OPT, RebootOptions, _validate_timeout
from .toolchain import Toolchain, toolchain_removal_command

if TYPE_CHECKING:
    from rich.panel import Panel

    from ..invocation import HostRegistration
    from ..lifecycle import OwnWork
    from .capability_grid import HostCapabilities, RunOption
    from .command_frame import ExecInput
    from .dev_tool import DevTool
    from .element import Element
    from .errors import ReachFailure
    from .power import PowerController
    from .product import Product
    from .session import HostSession, SessionManager, ShellSession

# The one home of the expect-pattern alias: (regex_pattern, response). It
# lives HERE rather than in session.py so ``get_type_hints`` can resolve it
# without a circular import — session.py imports from host.py at module level,
# and imports this name back from here. A ``str`` response is written as it is;
# a ``SecretStr`` response (a password) is written as its value and a newline,
# unwrapped only inside the session's transport write
# (:func:`otto.host.secret_wire.reveal`).
Expect = tuple[str | re.Pattern[str], str | SecretStr]


@dataclass(frozen=True, slots=True)
class CredentialExpect:
    """A password answer the session sends at most once, and only after the command starts.

    A plain :data:`Expect` answers its pattern every time it appears, from the
    first byte the session reads, which includes the echo of the command line
    otto typed. That is right for a ``[Y/n]`` and wrong for a password: the
    session answers this pair only after the command's BEGIN marker, and only
    once. What a later match means is the prompt's own fact, so it is a field:
    with *refused_on_repeat* (sudo, whose prompt is unguessable and which
    re-prompts after a wrong password) the session interrupts the command and
    raises :exc:`~otto.host.errors.PasswordRefusedError` naming *user* and
    *host*; without it (su, whose ``Password:`` is ordinary text and which
    never re-prompts) a later match is output and gets no answer. The DEBUG
    "expect matched" line shows the pattern and the answer's length, as it
    does for every pair.

    ``otto.host.privilege.PosixPrivilege._elevate`` builds one for the
    sudo and su prompts.
    """

    pattern: str
    """Regular expression for the prompt."""

    response: SecretStr
    """The password; written as its value and a newline, unwrapped only in the transport write."""

    user: str
    """The account whose password this is, named when it is refused."""

    host: str
    """The host it answers on, named when it is refused."""

    refused_on_repeat: bool = False
    """A second match is the prompt again, so the password was refused.

    Set only for a prompt nothing else can print; otherwise a later match is
    output and is neither answered nor an error.
    """

    settles: bool = False
    """The program may discard what is typed the instant its prompt appears.

    Set for a prompt otto matched and did not choose (``su``): the session
    waits :func:`~otto.host.secret_wire.settle_before_password` before it
    types the answer. ``sudo`` sets the terminal before it prompts, so its
    answer is typed at once.
    """


_TERMINAL_HELP = (
    "Run under a terminal, or insist on none. Unset: a terminal where the host offers one."
)

_NO_TERMINAL_SWITCH = (
    "cannot switch users (user=, sudo=True, as_user(), switch_user()): the password prompt is "
    "answered on a terminal"
)
"""Why a session without a terminal refuses a user switch; the host's and the named session's."""


class _TerminalChoice(TypedDict, total=False):
    """The ``terminal=`` keyword a call passes on, absent when the caller made no choice."""

    terminal: bool


def _set_choices(**keywords: Any) -> dict[str, Any]:
    """Return the *keywords* a caller set: every one that is not ``None``.

    The one rule for a choice passed on: an unset choice is passed to nobody,
    so every receiver that predates the keyword (a session manager's
    stand-in, an override of a public method or of the per-command hook)
    sees the call it always saw.
    """
    return {name: value for name, value in keywords.items() if value is not None}


def _terminal_choice(terminal: bool | None) -> _TerminalChoice:
    """Return the ``terminal=`` keyword to pass on for a caller's choice; nothing when unset."""
    return cast("_TerminalChoice", _set_choices(terminal=terminal))


class _AsUserChoice(TypedDict, total=False):
    """The ``as_user=`` keyword ``open_session`` passes its manager, absent with no user."""

    as_user: str


class _UserChoice(TypedDict, total=False):
    """The ``user=`` keyword a call passes on, absent when the caller named no user."""

    user: str


def _user_choice(user: str | None) -> _UserChoice:
    """Return the ``user=`` keyword to pass on for a caller's user; nothing when unset."""
    return cast("_UserChoice", _set_choices(user=user))


def _as_user_choice(user: str | None) -> _AsUserChoice:
    """Return the ``as_user=`` keyword to pass on for a caller's user; nothing when unset."""
    return cast("_AsUserChoice", _set_choices(as_user=user))


class _ParseChoice(TypedDict, total=False):
    """The ``parse=`` keyword a call passes on, absent when the caller asked for no parsing."""

    parse: Any


def _parse_choice(parse: Any) -> _ParseChoice:
    """Return the ``parse=`` keyword to pass on for a caller's spec; nothing when unset."""
    return cast("_ParseChoice", _set_choices(parse=parse))


def _parsed(result: CommandResult, spec: Any) -> CommandResult:
    """Return *result* with *spec* applied to its output; *result* itself for no *spec*."""
    if spec is None:
        return result
    # Imported here: only a call that parses loads the parsing engine.
    from .parsing import parsed_result

    return parsed_result(result, spec)


class _OwnedChoice(TypedDict, total=False):
    """The ``owned=`` keyword a call passes on, absent for a command that is not otto's own."""

    owned: bool


def _owned_choice(owned: bool) -> _OwnedChoice:
    """Return the ``owned=`` keyword to pass on for a command otto wrote; nothing otherwise.

    An unowned call is passed to nobody, so every receiver that predates the
    keyword (a session manager's stand-in, an override of the per-command
    hook) sees the call it always saw. Only an owned call needs a receiver
    that takes it.
    """
    return {"owned": True} if owned else {}


_TAKES_KEYWORD: "dict[tuple[object, str], bool]" = {}
""":func:`_takes_own`'s answers for bound methods, keyed by the class function and the name."""


def _takes_own(method: object, name: str = "_own") -> bool:
    """Whether *method* accepts the keyword *name*: the one test, for every such crossing.

    True when *method*'s signature has a parameter *name* that a keyword can
    fill (keyword-only, or positional-or-keyword). A positional-only
    parameter does not count, and neither does a ``**kwargs`` pass-through:
    a method that only forwards unknown keywords has not said it understands
    this one, and the method it forwards to may not (a mock's signature is
    such a pass-through). A *method* whose signature cannot be read (a
    builtin with none, an object that is not callable) is false.

    The answer is cached only for a bound method, by the function behind it
    (its ``__func__``, defined on a class) and *name*, so the cache is
    bounded by the code and one function asked about two names gets two
    answers. Anything else (an instance attribute that replaces a method, a
    mock, a callable instance) is judged afresh each time, by itself: it is
    neither kept alive nor needs to be hashable.
    """
    func = getattr(method, "__func__", None)
    key = (func, name) if isinstance(func, FunctionType) else None
    if key is not None:
        cached = _TAKES_KEYWORD.get(key)
        if cached is not None:
            return cached
    # Imported here: only an owned crossing reads a signature.
    import inspect

    try:
        param = inspect.signature(method).parameters.get(name)  # ty: ignore[invalid-argument-type]
    except (TypeError, ValueError):
        takes = False
    else:
        takes = param is not None and param.kind in (
            inspect.Parameter.KEYWORD_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        )
    if key is not None:
        _TAKES_KEYWORD[key] = takes
    return takes


def _needs_for_itself(
    *, sudo: bool, expects: "Expect | Sequence[Expect | CredentialExpect] | None"
) -> bool:
    """Whether a command needs a shell for itself: an elevation, or a prompt to answer.

    The one answer, read before the call's *terminal*, for a ``run`` command
    and an ``exec`` alike: each wants a session with a terminal where the
    transport has one (:meth:`BaseHost._exec_plain` reads it as
    *needs_shell*). *expects* are the command's own pairs; an elevation's
    answer added to them changes nothing, since *sudo* already says yes.
    """
    return sudo or bool(expects)


def _exec_needs_shell(*, for_itself: bool, terminal: bool | None, terminal_by_need: bool) -> bool:
    """Return one ``exec``'s *needs_shell*: what it needs *for_itself*, or the terminal it asks for.

    The one rule for an unset *terminal*: from a user it wants a terminal, as
    ``terminal=True`` does; from otto's own entry (*terminal_by_need*,
    :meth:`BaseHost._exec_own`) it wants nothing, so the call takes only
    what it needs for itself.
    """
    return for_itself or terminal is True or (terminal is None and not terminal_by_need)


def exec_stdin_eof(expects: "Sequence[Expect | CredentialExpect] | None") -> bool:
    """Whether an ``exec``'s command reads stdin at end of file: unless the caller answers on it.

    A caller's own pair (an :data:`Expect`) keeps the terminal as the
    command's stdin, so its answer reaches the program that prompts. A
    :class:`CredentialExpect` does not: an elevation reads its password from
    the caller's terminal on its own descriptor
    (``EXEC_CREDENTIAL_FD``), and the command it
    elevates still reads end of file. The one place this is decided;
    :meth:`BaseHost.exec` asks it once per call, from the caller's pairs.
    """
    return not any(not isinstance(e, CredentialExpect) for e in expects or [])


@dataclass(frozen=True, slots=True)
class ElevatedCommand:
    """What ``BaseHost._elevate`` returns: the elevated command line and its answers."""

    command: str
    """The command line to type, with the elevation wrapper applied."""

    expects: "list[Expect | CredentialExpect]"
    """The password answer for the elevation prompt; empty when none is needed."""

    reads_credential_fd: bool = False
    """Whether :attr:`command` reads the password off ``EXEC_CREDENTIAL_FD``.

    Only an ``exec``'s elevation with a password armed does; the exec frame
    opens the descriptor exactly then (:attr:`~otto.host.command_frame.ExecInput.credential`).
    """


DEFAULT_COMMAND_TIMEOUT = _DEFAULT_COMMAND_TIMEOUT
"""Seconds a single command may run before otto gives up on it.

Applies to :meth:`Host.run`, :meth:`Host.exec` and
:meth:`~otto.host.session.HostSession.run` when no explicit timeout is
given. Pass ``float("inf")`` for a deliberately unbounded command; there is
no other way to disable the bound.
"""

PROBE_TIMEOUT_S = 10.0
"""Seconds one reachability probe (:meth:`Host.is_reachable`) may take by default.

A hard bound: :meth:`BaseHost.probe_bound` lifts it where the term needs longer
to answer (a console waits out its ``login_timeout``).
"""

_FRESH_CLOSE_S = 10.0
"""Bound on closing what a reboot wait dialled, a fresh probe's throwaway manager or
an uptime question's connections: SSH teardown awaits ``wait_closed()`` without
a bound of its own, so a stalled close would otherwise eat the down window. What a
console's logout and the release of a single-client line may take comes on top
(``_teardown_bound``)."""


@dataclass(frozen=True)
class _ProbeAnswer:
    """What one reboot-wait probe found: reached, and what a console shell showed.

    Carries no exception on purpose: a failed probe's traceback frames hold
    the failed client, its socket and its credential.
    """

    reached: bool
    shell_seen: str | None = None
    """The console line's quoted tail when the probe met a running shell
    (:class:`~otto.host.errors.ConsoleLoggedInError`), else ``None``."""

    shell_prompt: str | None = None
    """That shell's last line, stripped (its prompt), else ``None``."""

    may_be_up: bool = False
    """Whether a failed probe leaves the host possibly up (#1220).

    The host's server answered (its ssh banner, a byte from its telnet
    server), its ssh connection was open when a timeout cut the handshake,
    or the probe failed at the jump before the host's own open began and so
    learned nothing about it. The down phase does not count such a probe as
    down (:attr:`went_down`). Only a fresh probe on the ssh or telnet term
    sets it (``RemoteHost._probe_fresh``); a console server answers whatever
    the device behind it is doing.
    """

    at_jump: bool = False
    """Whether a failed probe failed at the jump, before the host's own open began.

    Such a probe learned nothing about the host (:attr:`may_be_up` is set
    too). When every poll of a down phase failed there, ``reboot`` names
    the jump instead of saying the reboot did not take.
    """

    @classmethod
    def of(
        cls, failure: Exception | None, *, may_be_up: bool = False, at_jump: bool = False
    ) -> "_ProbeAnswer":
        """Read one probe's outcome (``None``, or why it failed), keeping only the quote.

        *may_be_up* is whether a failed probe leaves the host possibly up;
        *at_jump*, whether it failed at the jump.
        """
        from .errors import ConsoleLoggedInError  # a reboot wait only: off the startup graph

        if isinstance(failure, ConsoleLoggedInError):
            return cls(reached=False, shell_seen=failure.seen, shell_prompt=failure.prompt)
        if failure is None:
            return cls(reached=True)
        return cls(reached=False, may_be_up=may_be_up, at_jump=at_jump)

    @property
    def went_down(self) -> bool:
        """Whether this down-phase probe shows the host down: it failed, and did not spare it.

        A probe that reached the host and then ran out of time, or that
        failed at the jump before reaching for the host (:attr:`may_be_up`),
        does not show the host down, so the down phase keeps polling.
        """
        return not self.reached and not self.may_be_up

    @property
    def line_dropped(self) -> bool:
        """Whether the probe failed on something other than a shell: busy, silent, undialable.

        Weak evidence that the device went down: a busy line can be another
        client, and a probe cut by its bound says nothing of the line. It only
        ever keeps ``reboot`` from saying "did not take", so it fails safe.
        """
        return not self.reached and self.shell_seen is None


@dataclass(frozen=True)
class _UpWait:
    """How ``reboot``'s up phase ended: reached, or whether every probe met a shell."""

    reached: bool
    always_at_shell: bool
    last: "_ProbeAnswer | None"
    prompts: frozenset[str] = frozenset()
    """Every distinct shell prompt the up-phase probes met."""
    probes: int = 0
    """How many probes the up phase ran."""


@dataclass(frozen=True, kw_only=True)
class _ConsoleReset(Result):
    """What a console logout (:meth:`BaseHost.logout`) did.

    :attr:`~otto.result.Result.value` is the line the CLI prints, the
    reset's outcome in words.
    """

    already_at_login: bool = False
    """Whether the line was already at its login prompt, so the reset sent only nudges."""


@dataclass(frozen=True)
class _DownWait:
    """How ``reboot``'s down phase ended, and what it saw of the line."""

    down: bool
    line_dropped: bool
    first_shell_prompt: str | None
    """The prompt of the first down-phase probe that met a shell, if any."""

    only_at_jump: bool = False
    """Whether the down phase probed at all and every probe failed at the jump."""

    rebooted: bool = False
    """Whether the host's uptime showed the reboot (:meth:`BaseHost._uptime`).

    Then the down phase is over, whatever its probes saw.
    """


_UptimeVerdict = Literal["rebooted", "not yet", "cannot say", "no answer"]
"""What asking a host's uptime during a reboot wait came to.

``rebooted``: the uptime is shorter than the time since the reboot was sent.
``not yet``: it is not. ``cannot say``: this host gives no uptime to go by, so
the probes decide. ``no answer``: nothing was learned; ask again.
"""


@dataclass
class _RebootClock:
    """When a reboot was sent, and whether the host has told its uptime since.

    One per ``reboot``, for all its phases: a host that gave an uptime once can
    say, so a later answer without one is no answer, never "cannot say". And a
    host that cannot say is not asked again.
    """

    sent: float
    """The loop-clock instant just before the reboot was issued."""

    can_say: bool | None = None

    def judge(self, uptime: float | None, answered: float) -> _UptimeVerdict:
        """Compare *uptime*, whose answer arrived at the instant *answered*, with :attr:`sent`.

        The instant of the answer and not of the question: a question can take
        a whole login first. What is left between reading the uptime and its
        arrival is the way back, so only an old boot younger than that when the
        reboot was sent could pass for a new one.
        """
        if uptime is None or not math.isfinite(uptime) or uptime < 0:
            if self.can_say is None:
                self.can_say = False
            return "no answer" if self.can_say else "cannot say"
        self.can_say = True
        return "rebooted" if uptime < answered - self.sent else "not yet"


_MIN_UP_PROBES_ALONE = 2
"""Up-phase probes that must see one unchanged prompt when there was no down phase."""


def _shell_never_left(went: _DownWait | None, up: _UpWait) -> str | None:
    """Return the last quote if a reboot's waits show its shell never went away, else ``None``.

    Every up-phase probe met a shell, all at one prompt (a boot log's last
    line changes between probes; a waiting shell's does not). When the down
    phase ran (*went*), none of its probes met anything other than a shell
    (busy, silent, undialable, cut by its bound, …), and that prompt is the
    first down-phase shell prompt, unchanged; without a down phase, at
    least two up-phase probes saw it. A device
    that rebooted into another console (an ``(initramfs)`` shell, a
    bootloader's ``=>``) shows a different prompt and does not qualify.
    Output that is only whitespace has the empty prompt; that compares
    equal to itself, so a line that answers every probe with a bare newline
    (a foreground program holding the shell) reads as unchanged too.
    """
    if not up.always_at_shell or up.last is None or len(up.prompts) != 1:
        return None
    if went is None:
        unchanged = up.probes >= _MIN_UP_PROBES_ALONE
    else:
        unchanged = not went.line_dropped and went.first_shell_prompt in up.prompts
    return up.last.shell_seen if unchanged else None


_EXEC_REAP_TIMEOUT = 5.0
"""Seconds to wait for a terminated command to report its exit status.

A process can ignore SIGTERM, so the post-terminate reap must itself be
bounded — an unbounded wait here would defeat the timeout it implements.
"""

EXEC_CANCEL_REAP_BOUND = 2 * _EXEC_REAP_TIMEOUT
"""Seconds a cancelled or timed-out process otto signals ITSELF can take to stop.

A process otto stops itself (a local shell session's, on close) is stopped with
``otto.host.process_stop.stop_process``, which signals it, waits
``_EXEC_REAP_TIMEOUT``, then kills it and waits once more; the stop runs
under :func:`otto.lifecycle.compensate` bounded by this. A command on an ssh
session without a terminal is stopped by the marked sweep instead, whose
bound is ``otto.host.session.SshSession._stop_bound`` (this module's
session bound plus the ``TERM`` grace); the coverage scan's reap bound
adds that grace to this one.
"""


def _validate_user(user: str) -> None:
    """Refuse a user value docker or chown could misparse; forms are otherwise verbatim.

    The one place a user is validated, before anything runs: a ``put``/``get``
    never fails part-way at its ``chown`` over a user it took at the start.
    """
    if not isinstance(user, str):
        raise TypeError(
            f"user must be a string (e.g. 'root', '1000', '1000:1000'); got {type(user).__name__}"
        )
    if not user or any(c.isspace() for c in user):
        raise ValueError(f"user must be a non-empty string with no whitespace; got {user!r}")
    if user.startswith("-"):
        raise ValueError(
            f"user must not begin with '-' (chown would read it as an option); got {user!r}"
        )


logger = getLogger(__name__)


def get_logging_command_output_enabled() -> bool:
    """Return True if the run policy logs command output and this task has not suppressed it.

    A ``SuppressCommandOutput()`` (no host) entered in this task, or in the
    task that spawned it, turns it off for the block; see ``_SUPPRESSED_HOSTS``.
    """
    return not _is_suppressed(None)


def is_dry_run() -> bool:
    """Return True if dry-run mode is enabled by the installed run policy."""
    from ..invocation import current_policy

    return current_policy().dry_run


def refuse_declined_fact(result: "Result", *, asked: str) -> None:
    """Raise instead of inventing a device fact a dry run declined to measure.

    For a verb whose RETURN TYPE cannot carry a status -- ``exists() -> bool``,
    ``ls() -> list[str]`` -- there is nowhere to put "I did not look". The
    contract allows exactly three behaviours when logic branches on a device
    fact: fabricate it, decline loudly, or never run the logic. The caller's
    ``if`` is the logic here and otto does not own it, so only the middle one
    is available -- and returning the falsy default is the FIRST one wearing a
    plausible face. ``ls`` answered ``[]`` (an empty directory, indistinguishable
    from a real one) and ``exists`` answered ``False`` (the file is not there):
    both silent, both immediately actionable, both fiction. The
    :class:`~otto.result.NotRunResult` primitive does not reach these callers
    at all, which is why the ``Status.Skipped``-keyed sweep walked past them.

    A no-op for every other status, a genuine device failure included: a real
    ``ls`` of a path that does not exist IS a measurement, and what those verbs
    return for it is not this function's business.

    Args:
        result: the command result the verb just obtained.
        asked: the question in the CALLER's vocabulary (``"exists('/etc/hosts')"``),
            so the error names the API call rather than only the shell line otto
            would have sent.

    Raises:
        ~otto.result.CommandNotRunError: *result* is a dry run's decline.
    """
    if result.status is not Status.NotRun:
        return
    raise CommandNotRunError(asked, host=str(getattr(result, "host_name", "")))


def refuse_declined_match(
    pattern: "str | re.Pattern[str]",
    host: str,
    log_command: "Callable[[str, LogMode], None]",
) -> Never:
    """Announce the wait a dry run declines, then refuse to invent its match.

    ``expect()`` returns a ``str`` -- the matched text -- and a ``str`` cannot
    carry "I did not look", so this is ``refuse_declined_fact``'s problem in a
    second shape and it gets the same answer. What it replaced was the empty
    string, which is the fabrication wearing the most plausible face available:
    the caller's ``if "READY" in await host.expect(...)`` reads it as *the
    pattern did not match*, and drives the failure path of a device that was
    never asked. A ``send`` + ``expect`` pair is the drive-an-interactive-prompt
    idiom, so that fiction steered menu walks and login dialogues.

    Unlike ``refuse_declined_fact`` this ALWAYS raises: there is no result to
    adjudicate, and the only callers are the two ``is_dry_run()`` arms
    (:meth:`BaseHost.expect` and
    :meth:`~otto.host.session.HostSession.expect`), which is also why it takes
    the announcement sink rather than a host object -- the two live on
    different classes and must not grow two wordings of the same line.

    SUPPRESS THE PAYLOAD, NEVER THE ANNOUNCEMENT: the banner is emitted before
    the raise, so the dry run still says what it declined to wait for, and
    every announcement made before this point has already reached the sinks.

    **This is usually where a session preview ENDS, and that is by design.** A
    session script is ``send`` -> ``expect`` -> ``send`` -> ``expect``, where
    step N+1 is chosen from step N's output: the dry run announces the part
    configuration alone can produce and then reaches a wait it cannot answer
    without the device. That is the same three-part shape the link and tunnel
    previews ship (the plan, the pure refusals, the honest gap), so the raised
    message says so -- a caller who hits it should understand the preview ran
    out of things it can know, not that something broke.

    Args:
        pattern: the pattern the caller asked to wait for, named in the banner
            and in the error exactly as passed.
        host: the host (or host id) the wait would have run against.
        log_command: the caller's own command-log sink, called at
            :attr:`~otto.logger.mode.LogMode.NORMAL` -- an announcement, never
            a payload.

    Raises:
        ~otto.result.CommandNotRunError: always.
    """
    log_command(
        f"[DRY RUN] expect({pattern!r}) — nothing was read; a dry run issues no "
        f"command for a pattern to match",
        LogMode.NORMAL,
    )
    raise CommandNotRunError(
        f"expect({pattern!r})",
        host=host,
        detail=(
            "A session preview is a PREFIX: everything announced above is what "
            "configuration alone can produce, and this wait is the point where the "
            "script needs the device's answer to choose what to send next. The "
            "preview ended here because it ran out of things it can know — nothing "
            "is wrong with the script."
        ),
    )


def refuse_declined_elevation(
    verb: str,
    user: str,
    host: str,
    log_command: "Callable[[str, LogMode], None]",
) -> Never:
    """Announce the elevation a dry run declines, and refuse to claim it happened.

    Elevation returns ``None``, so there is no status to harden -- but unlike
    ``send`` it is NOT safe to announce and return, because every caller
    finishes by STAMPING the tracked user (``HostSession.switch_user``,
    ``PosixPrivilege.switch_user`` via ``SessionManager._set_current_user``,
    and both ``as_user`` forms). A session reporting a user it never became
    steers ``as_user``'s undo chain and every "am I root here?" check.

    It also raises rather than letting the failure emerge on its own. Without
    an arm the declines DO stop the device work -- every ``send`` and
    ``expect`` underneath is guarded -- but the first ``expect`` raises inside
    :func:`~otto.host.login_proxy.run_proxy`, whose blanket ``except
    Exception`` re-reports it as
    :class:`~otto.host.login_proxy.LoginProxyError`: "login proxy failed
    becoming 'root'". That is a diagnosis of a device that was never
    contacted -- the same wrong-story defect a fabricated payload is, pointed
    at the operator instead of the parser.

    Shared by the HOST-level elevation
    (:class:`~otto.host.privilege.PosixPrivilege`, which drives the default
    session) and the SESSION-level one
    (:meth:`~otto.host.session.HostSession.switch_user`), because they are the
    same refusal on two objects and must not grow two wordings of it.

    Args:
        verb: the method the caller invoked, named in the caller's words.
        user: the elevation target, already defaulted for display.
        host: the host (or host id) the elevation would have run on.
        log_command: the caller's own command-log sink, called at
            :attr:`~otto.logger.mode.LogMode.NORMAL` -- an announcement, never
            a payload.

    Raises:
        ~otto.result.CommandNotRunError: always.
    """
    asked = f"{verb}({user!r})"
    log_command(
        f"[DRY RUN] {asked} — no elevation attempted; the session's user is unchanged",
        LogMode.NORMAL,
    )
    raise CommandNotRunError(asked, host=host)


@final
@dataclass(slots=True, kw_only=True)
class ShellCommand:
    """A command plus the per-command options that should be used to run it.

    Fields left as ``None`` inherit from the run-level kwargs on :meth:`Host.run`.
    A scalar ``Expect`` value is accepted for ``expects``
    for ergonomics; it is normalized to a one-element list before execution.
    """

    cmd: str
    """Command string to execute."""

    expects: "Expect | list[Expect] | None" = None
    """Per-command expects. ``None`` inherits the run-level ``expects`` value."""

    timeout: float | None = None
    """Per-command timeout cap. ``None`` inherits the run-level ``timeout`` value.

    In list form, the effective timeout is always bounded by the remaining
    cumulative budget.
    """

    log: "LogMode | None" = None
    """Per-command logging disposition. ``None`` inherits the run-level ``log`` value."""

    parse: Any = None
    """Per-command parse spec. ``None`` takes the call's ``parse``."""


_EXPECT_PAIR_LEN = 2
"""An ``Expect`` is exactly ``(pattern, response)`` — see :data:`Expect`."""


def _is_expect_pair(item: object) -> "TypeGuard[Expect]":
    """Whether *item* is one ``Expect`` — a ``(pattern, response)`` 2-tuple."""
    return (
        isinstance(item, tuple)
        and len(item) == _EXPECT_PAIR_LEN
        and isinstance(item[0], (str, re.Pattern))
        and isinstance(item[1], (str, SecretStr))
    )


def _expects_refusal(value: object) -> str:
    """Build the refusal ``_normalize_expects`` raises: the parameter, then the move."""
    return (
        f"expects must be a (pattern, answer) pair or a list of pairs, not "
        f"{value!r}. If this came from a positional argument of `exec`, its "
        f"order is now (cmd, expects, timeout, log, sudo, user): pass "
        f"timeout= by keyword."
    )


def _normalize_expects(
    expects: "Expect | list[Expect] | None",
) -> list["Expect"] | None:
    """Wrap a scalar ``Expect`` (a 2-tuple) into a one-element list.

    ``None`` and existing lists pass through; a tuple is either one pair or a
    tuple of them.

    ANYTHING ELSE RAISES ``TypeError`` NAMING THE PARAMETER. ``exec``'s
    positional order is ``(cmd, expects, timeout, log, sudo, user)``, so a
    caller written against 0.15.0's ``exec(cmd, timeout)`` now binds a float
    to *expects*. Passing it through would send a number into the run and
    fail somewhere inside a pooled session, naming neither the parameter nor
    the change; refusing here says both, at the call.
    """
    if expects is None:
        return None
    if _is_expect_pair(expects):
        return [expects]
    if not isinstance(expects, (list, tuple)):
        raise TypeError(_expects_refusal(expects))
    pairs: list["Expect"] = []
    for item in expects:
        if not _is_expect_pair(item):
            raise TypeError(_expects_refusal(expects))
        pairs.append(item)
    return pairs


def command_log_mode(own: "LogMode | None", call: LogMode = LogMode.NORMAL) -> LogMode:
    """Return the mode a command logs under: its own when it sets one, else the call's.

    A command issued with no call-level mode (a named session's decline, a
    prepared command) takes *call*'s default, ``NORMAL``: the one statement
    of that default.

    The one answer for every entry -- ``run``, ``exec`` and a named session's
    ``run``, dry and live. The host's standing mode is folded in at the emit
    seam (the host's ``_effective_log``), never here.
    """
    return own if own is not None else call


def _announce_dry_send(
    log_command: "Callable[[str, LogMode], None]", text: "str | SecretStr", mode: LogMode
) -> None:
    """Announce a ``send`` a dry run will not write, under *mode*, the send's folded mode.

    The one announcement of a declined ``send``, for the host's ``send``, a
    named session's and a declined session's. The folded mode, not the
    default NORMAL: a dry run must not put a send on the console that a real
    run keeps off it. No NEVER guard here on purpose -- ``_log_command``
    returns before it logs on NEVER, and that is the ONE home for the
    decision. Building the f-string first costs nothing that matters: ``repr``
    of a ``str`` only copies it, and of a ``SecretStr`` (a password answer)
    gives its mask, so the announcement never carries a password.
    """
    log_command(f"[DRY RUN] send({text!r})", mode)


def decline_command(
    cmd: str,
    mode: LogMode,
    *,
    host_name: str,
    log_command: "Callable[[str, LogMode], None]",
    fold: "Callable[[LogMode], LogMode]",
) -> CommandResult:
    """Announce *cmd* a dry run will not send, and return the one decline every entry returns.

    The one dry-run decline of a command, shared by a host's ``run`` and
    ``exec`` (the host's ``_dry_run_result``) and a named session's ``run``
    (``HostSession``). *mode* is the command's (:func:`command_log_mode`);
    *fold* folds in the host's standing mode, so the announcement is logged
    exactly as a live call would log the command. The result is
    ``Status.NotRun``, ``retcode`` -1, and an ``output`` that raises
    :exc:`~otto.result.CommandNotRunError`.
    """
    log_command(f"[DRY RUN] {cmd}", fold(mode))
    return NotRunResult(status=Status.NotRun, command=cmd, retcode=-1, host_name=host_name)


def _resolve_command(
    item: "str | ShellCommand",
    default_expects: "Expect | list[Expect] | None",
    default_timeout: float | None,
    default_log: LogMode = LogMode.NORMAL,
    default_parse: Any = None,
) -> ShellCommand:
    """Coerce ``item`` to a ``ShellCommand`` whose ``None`` fields inherit from defaults.

    A non-``None`` ``item.timeout`` is validated here — ``ShellCommand`` is a
    public, exported dataclass, so ``item.timeout`` is exactly the kind of
    caller-supplied value a type checker never sees (a downstream suite
    building ``ShellCommand(cmd, timeout=float("nan"))`` directly). Leaving it
    unvalidated would forward NaN/negative values straight to
    ``asyncio.wait_for``, bypassing the same guard every other entry point
    applies. ``None`` is passed through untouched — it means "inherit
    ``default_timeout``", which is already validated by the caller.
    """
    if isinstance(item, str):
        return ShellCommand(
            cmd=item,
            expects=default_expects,
            timeout=default_timeout,
            log=default_log,
            parse=default_parse,
        )
    return ShellCommand(
        cmd=item.cmd,
        expects=item.expects if item.expects is not None else default_expects,
        timeout=(_validate_timeout(item.timeout) if item.timeout is not None else default_timeout),
        log=command_log_mode(item.log, default_log),
        parse=item.parse if item.parse is not None else default_parse,
    )


@dataclass(frozen=True, slots=True)
class _RunIdentity:
    """The ``sudo`` and ``user`` one ``run`` goes on with (``BaseHost._sudo_identity``)."""

    sudo: bool
    """Whether the commands are elevated through the host's mechanism."""
    user: "str | None"
    """The user the commands run as; ``None`` is the session's own."""


@dataclass(frozen=True, slots=True)
class _PreparedCommand:
    """A resolved command as a family runner receives it, elevation applied.

    :class:`ShellCommand` is the caller's shape, and its ``expects`` are the
    caller's pairs. This is the internal one: its ``expects`` may also carry
    the :class:`CredentialExpect` an elevation adds, which never appears in a
    public signature.
    """

    cmd: str
    expects: "list[Expect | CredentialExpect] | None"
    timeout: float | None
    log: LogMode
    """:func:`command_log_mode` of the command's own mode and the call's, decided once."""
    reads_credential_fd: bool = False
    """The elevation's :attr:`ElevatedCommand.reads_credential_fd`; ``False`` unelevated."""
    parse: Any = None
    """The command's parse spec, applied to its finished result; ``None`` parses nothing."""


def _prepared(sc: ShellCommand, elevated: ElevatedCommand | None = None) -> _PreparedCommand:
    """Return *sc* ready to run: as written, or rewritten by *elevated* with its answer first."""
    caller = _normalize_expects(sc.expects)
    if elevated is None:
        plain: list[Expect | CredentialExpect] | None = None if caller is None else [*caller]
        return _PreparedCommand(sc.cmd, plain, sc.timeout, command_log_mode(sc.log), parse=sc.parse)
    return _PreparedCommand(
        elevated.command,
        [*elevated.expects, *(caller or [])],
        sc.timeout,
        command_log_mode(sc.log),
        reads_credential_fd=elevated.reads_credential_fd,
        parse=sc.parse,
    )


class _Budgeted(Protocol):
    """What :func:`_run_cmds_with_budget` reads of a command: its text and its own cap."""

    @property
    def cmd(self) -> str:
        """The command text, named in a skipped command's result."""
        ...

    @property
    def timeout(self) -> float | None:
        """The command's own cap, or None for the remaining budget."""
        ...


_BudgetedT = TypeVar("_BudgetedT", bound=_Budgeted)


async def _run_cmds_with_budget(
    run_one: Callable[[_BudgetedT, float], Awaitable[CommandResult]],
    cmds: list[_BudgetedT],
    timeout: float,
) -> Results:
    """Run a list of commands sequentially under a shared timeout budget.

    Each command receives the minimum of its own ``ShellCommand.timeout`` and
    the remaining budget; when the budget is exhausted, remaining commands are
    skipped with ``Status.Error``. Used by both ``BaseHost.run`` and
    ``HostSession.run`` so the budgeting logic lives in one place.

    *timeout* is always a real number — the public entry points validate it —
    so there is no unbounded branch here. ``float("inf")`` yields an infinite
    deadline, which every comparison below handles naturally.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout

    entries: list[CommandResult] = []

    for sc in cmds:
        remaining = deadline - loop.time()
        if remaining <= 0:
            entries.append(
                CommandResult(
                    status=Status.Error,
                    output="Skipped: cumulative timeout budget exhausted",
                    command=sc.cmd,
                    retcode=-1,
                    timed_out=True,
                )
            )
            continue

        effective = remaining if sc.timeout is None else min(sc.timeout, remaining)
        entries.append(await run_one(sc, effective))

    return Results.collect(items=entries)


def _log_tree_state(directory: "Path") -> "set[tuple[str, int, int, int]]":
    """Identity of every file under *directory*: relative path, size, mtime, ctime.

    Taken before and after a haul, the DIFFERENCE is what that haul retrieved
    — which is the only honest reading of ``require_product_logs``. A ``dest``
    is routinely reused (last run's output dir, ``--dest ./logs``), so "the
    product directory has files in it" answers a question nobody asked: it is
    satisfied by an earlier haul's files while this one retrieved nothing.

    Stamps are carried, not just the path, so a log re-fetched under the name
    it already had counts — that is the ordinary second run.

    **ctime is the load-bearing component**, because mtime can be forged and
    is: ``ScpOptions.preserve`` (:mod:`otto.host.options`) forwards straight to
    ``asyncssh.scp``'s ``preserve``, so a re-fetch of an unchanged log lands
    with byte-identical size AND mtime. On such a lab every ordinary run would
    be failed for retrieving exactly what it was asked for. No userspace API
    can set ctime, so any re-write advances it.

    Size and mtime stay in the tuple even though ctime dominates them on
    POSIX: another component can only ever make MORE things count as
    retrieved, never fewer, so carrying them cannot manufacture a false pass —
    at worst they are redundant on a filesystem that maintains ctime properly.
    """
    if not directory.exists():
        return set()
    state: set[tuple[str, int, int, int]] = set()
    for path in directory.rglob("*"):
        if path.is_file():
            stat = path.stat()
            state.add(
                (
                    str(path.relative_to(directory)),
                    stat.st_size,
                    stat.st_mtime_ns,
                    stat.st_ctime_ns,
                )
            )
    return state


def _keyed_log_state(product_dirs: "list[Path]") -> "set[tuple[str, tuple[str, int, int, int]]]":
    """:func:`_log_tree_state` over several product dirs, keyed by product.

    The key is each directory's PARENT name — the product — and not the
    constant ``product`` leaf all of them end in, so two products that both
    retrieved an ``app.log`` stay two distinct entries rather than collapsing
    into one.
    """
    return {(d.parent.name, entry) for d in product_dirs for entry in _log_tree_state(d)}


#: Help text for the ``concurrent`` option every family's ``put``/``get``
#: declares. Defined once here, beside the protocol that declares the
#: parameter, so the four families cannot drift into four wordings of one flag.
CONCURRENT_HELP = (
    "Move several files at once, up to the transfer protocol's "
    "max_concurrent_transfers; --no-concurrent moves one file at a time."
)


@dataclass
class HostOverview:
    """One host, as the lab inspection verbs name it."""

    id: str
    """The host's id, the name every command addresses it by."""

    kind: str
    """The host's class name (``UnixHost``, ``ZephyrHost``, ``LocalHost``, ...)."""

    address: str
    """The management ip, with ``(via <hop>)`` when a hop is crossed first; a
    container's parent host; :data:`~otto.host.overview.LOCAL_ADDRESS` for the
    machine otto runs on."""

    transports: list[str] = field(default_factory=list)
    """The terminal, then the file-transfer protocol (``["ssh", "scp"]``); empty
    for a host that has neither as a setting."""

    products: list[str] = field(default_factory=list)
    """Names of the products attached to the host, in attachment order."""

    reach: list[str] | None = None
    """The host ids from otto outward to this host, ending with it (empty for the
    built-in ``local`` host, where otto runs); filled only by the lab overview,
    which drops ids outside the lab and leaves ``None`` when the path failed."""

    reach_failure: "ReachFailure | None" = None
    """Why the host cannot be reached, when it cannot; filled by the lab overview."""

    via_outside: bool = False
    """True when the host is reached through a hop outside the lab."""

    depth: int = field(default=0, compare=False, repr=False)
    """How many levels ``__rich__`` opens (0 = all); presentation, not identity."""

    def __rich__(self) -> "Panel":
        from rich import box
        from rich.panel import Panel

        from .overview import draw_host_block  # a drawing only: off the startup graph

        return Panel(draw_host_block(self, self.depth), box=box.ROUNDED, expand=False)


class Host(Protocol):
    """Structural protocol defining the public interface every otto host must satisfy.

    Implementations of :class:`Host` connect otto to a specific target type
    (SSH, serial console, QEMU, etc.). :class:`BaseHost` provides concrete
    default implementations for the shared mechanics; individual host classes
    such as ``UnixHost`` or ``EmbeddedHost`` inherit from :class:`BaseHost` and
    implement the family-specific hooks.
    """

    log: LogMode
    """Standing per-host logging disposition. Composed with the per-command
    mode via ``effective_mode`` at the emit seam."""

    id: str
    """Unique identifier for this host."""

    name: str
    """Human-readable name for this host."""

    lab_info: "LabInfo"
    """The resolved lab this host came from (name, declared resources, metadata)."""

    resources: frozenset[str]
    """This host's own reservation identifiers — a slot (spec 2026-08-28
    three-level-reservations §3); empty for containers and ``local``. The lab's
    are on :attr:`lab_info`."""

    @property
    def element(self) -> "Element | None":
        """The element this host belongs to, or ``None`` for a container/``local``.

        ``None`` for a container or the built-in ``local`` (spec 2026-09-05
        §4). Element-level reservation identifiers are ``element.resources``;
        there is no element registry at runtime — an element is in play exactly
        when one of its hosts is.

        READ-ONLY on the protocol, unlike its neighbours: a remote host narrows
        it to a non-optional ``Element``, and a mutable protocol member is
        invariant — declaring it as a plain attribute would make every
        ``RemoteHost`` fail the protocol (it accepts no write of ``None``).
        """
        ...

    inventory_ref: "InventoryRef"
    """Inventory provenance (see :class:`~otto.host.inventory_ref.InventoryRef`); empty for an
    inline host."""

    products: list["Product"]
    """Software-under-test deployed to this host (default empty)."""

    dev_tools: list["DevTool"]
    """Project-internal tooling deployed to this host (default empty)."""

    shadowed_products: list[tuple[str, "Product"]]
    """Provider products dropped at ingest because their name was already taken, as
    ``(host id, product)`` pairs (default empty). Recorded for ``otto --list-products``."""

    shadowed_dev_tools: list[tuple[str, "DevTool"]]
    """The dev-tool twin of :attr:`shadowed_products` (default empty)."""

    toolchain: "Toolchain"
    """Toolchain this host's products are built with, and the tools it installs."""

    debug_log_globs: list[str]
    """Remote paths/glob patterns ``get_debug_logs`` fetches (default empty)."""

    power_control: "PowerController | None"
    """Pluggable power backend, or None when this host can't be power-controlled."""

    source_lab: str
    """Lab this host came from, stamped by the loader (see :attr:`BaseHost.source_lab`)."""

    has_bash: bool
    """Whether this host has a working ``bash`` to tag and exec through (see
    :attr:`BaseHost.has_bash`)."""

    async def run_login(self, *, user: str | None = None, force: bool = False) -> None:
        """Open the shell :meth:`login` bridges (a hook: callers use :meth:`login`)."""
        ...

    async def login(self, *, user: str | None = None, force: bool = False) -> None:
        """Open an interactive shell bridged to the local terminal."""
        ...

    async def run_logout(self) -> Result:
        """Reset the console for :meth:`logout` (a hook: callers use :meth:`logout`)."""
        ...

    async def logout(self) -> Result:
        """Reset a serial console to its login prompt (console term only)."""
        ...

    @property
    def current_user(self) -> str:
        """User the default persistent session currently runs as.

        Seeded from the login user; changes only through :meth:`switch_user`
        / :meth:`as_user`. See :attr:`BaseHost.current_user`.
        """
        ...

    async def switch_user(self, *, user: str = "", password: str | SecretStr | None = None) -> None:
        """``su`` the persistent session to *user* and keep it there.

        Families whose :attr:`~otto.host.capability_grid.HostCapabilities.session_identity`
        is ``none`` raise :exc:`NotImplementedError`. See :meth:`BaseHost.switch_user`.
        """
        ...

    def as_user(
        self, *, user: str = ROOT_LOGIN, password: str | SecretStr | None = None
    ) -> "AbstractAsyncContextManager[Any]":
        """Run a block as *user*, restoring the prior identity on exit.

        The scoped form of :meth:`switch_user`; same refusal rule. The
        decorated form of :meth:`BaseHost.as_user`'s ``AsyncIterator`` — the
        base annotates the undecorated generator, this annotates what a caller
        receives.
        """
        ...

    async def run(
        self,
        cmds: str | ShellCommand | Sequence[str | ShellCommand],
        *,
        expects: Expect | list[Expect] | None = None,
        timeout: float = DEFAULT_COMMAND_TIMEOUT,
        log: LogMode = LogMode.NORMAL,
        sudo: bool = False,
        user: str | None = None,
        terminal: bool | None = None,
        parse: Any = None,
    ) -> Results:
        """Run one or more commands on the host and collect their results.

        Args:
            cmds: A single command or a sequence of commands to run in order.
                Strings and :class:`ShellCommand` objects may be mixed.
            expects: Optional ``(pattern, response)`` pair(s) for interactive
                prompts. Inherited by each command unless overridden per-command.
                A pattern matches as one :func:`re.search` over all the output
                not yet matched would, on every transport: a match of any
                length, an anchor or a lookbehind is found wherever the
                output's reads fell. A compiled pattern keeps its flags
                (``re.IGNORECASE``, ``re.MULTILINE``...), and so does one
                that opens with a global inline flag such as ``(?i)``; a
                global inline flag anywhere else raises :exc:`ValueError`.
            timeout: Per-command timeout for a single command, or a cumulative
                budget shared across all commands in a sequence. Defaults to
                :data:`DEFAULT_COMMAND_TIMEOUT`. Execution is always bounded;
                pass ``float("inf")`` for a deliberately unbounded command.
            log: Whether to log command output for this call.
            sudo: If ``True``, each command is run with elevated privileges,
                through whichever mechanism the host's userland resolved.
                Implementations that do not support elevation raise
                :exc:`NotImplementedError`; a host whose userland offers no
                mechanism raises
                :exc:`~otto.host.errors.UnsupportedOnUserlandError`.
            user: Run the commands as this user. Containers implement this
                (``docker exec -u``); every other family refuses loudly — a
                persistent session's identity is
                :meth:`~otto.host.privilege.PosixPrivilege.as_user`'s job,
                and the one-call :meth:`exec`/:meth:`put`/:meth:`get` take
                ``user=`` directly on unix. ``None`` means the container's
                declared default, or the connection's own identity elsewhere.
                On containers the persistent channel binds its user at open;
                a later ``run()`` naming a different user refuses — ``close()``
                or ``rebuild_connections()`` to rebind.
            terminal: Whether the session the commands run on has a terminal.
                ``None`` (the default) is the host's own session, which every
                family has and which never refuses: a terminal everywhere but
                on the local host, whose session reads a pipe. ``False`` on
                an ssh host runs on a second session that has no terminal,
                with its own shell state; on the local host it is the one
                session there is. A value the host cannot give is refused by
                name before anything is sent — see :ref:`terminal-switch`.
            parse: What to make of each command's output, carried in the result's
                ``parsed``: a :class:`~otto.host.parsing.Parsed` subclass (its
                pattern's first match), ``list[Sub]`` (every match; ``[]`` for
                none) or any other callable (its return value). A
                :attr:`ShellCommand.parse` takes precedence. Output the spec
                does not match fails the result (``Failed``, its output and
                return code kept, ``msg`` naming the mismatch). A command that
                timed out or never ran is not parsed. ``None`` (the default)
                parses nothing. A subclass that replaces this method gets
                parsing only by accepting ``parse`` and passing it to
                ``super()``.

        Returns:
            A :class:`~otto.result.Results` aggregating one :class:`~otto.result.CommandResult`
            per command.

        Raises:
            ~otto.host.errors.PasswordRefusedError: ``sudo=True`` and the
                elevation prompt came back after otto answered it once: the
                password was refused. The command is interrupted first.
        """
        ...

    async def exec(
        self,
        cmd: str | ShellCommand,
        *,
        expects: Expect | list[Expect] | None = None,
        timeout: float = DEFAULT_COMMAND_TIMEOUT,
        log: LogMode = LogMode.NORMAL,
        sudo: bool = False,
        user: str | None = None,
        terminal: bool | None = None,
        parse: Any = None,
    ) -> CommandResult:
        """Run ONE command: on a session of its own where the host can open more than one.

        Concurrency safety is implementation-dependent. Host families with a
        pool of shell sessions (e.g.
        :class:`~otto.host.unix_host.UnixHost`,
        :class:`~otto.host.local_host.LocalHost`) run each call on a pooled
        session no other call holds, so concurrent ``exec`` calls from
        multiple coroutines run at the same time. Families exposing only a
        single console (e.g. :class:`~otto.host.embedded_host.EmbeddedHost`)
        share the persistent session: concurrent calls take turns on it, one
        at a time, each getting its own result.

        Args:
            cmd: The command, or a :class:`ShellCommand` carrying its own
                expects/timeout/log (call-level values are its defaults).
            expects: ``(pattern, response)`` pair(s) for interactive prompts,
                searched as :meth:`run`'s are.
            timeout: Seconds before the command is abandoned. The call
                returns once the command is stopped, so a command that
                ignores ``TERM`` is reported up to the stop's grace after
                the timeout (:ref:`What the stop reaches <exec-stop-reach>`).
            log: Logging disposition for this call.
            sudo: Elevate through the host's resolved mechanism. Families
                that cannot elevate refuse; containers run as root instead.
            user: Run as this user — a direct login (its own credentials) or
                a proxy login (a switched pooled shell). ``None`` inherits an
                enclosing ``as_user()``'s identity, else the connection's own.
                Which families accept it, and how, is declared per family on
                :class:`~otto.host.capability_grid.HostCapabilities`.
            terminal: Whether the command runs under a terminal. ``None`` (the
                default) is a terminal where the host offers one, as on
                ``run``, and never refuses. ``True`` runs it on a shell
                session with a terminal; ``False`` insists on none, and is
                refused where the host has no session without one or the call
                needs a terminal (a prompt to answer, an elevation, a switched
                user) — see :ref:`terminal-switch`.
            parse: What to make of the command's output, carried in the result's
                ``parsed``: a :class:`~otto.host.parsing.Parsed` subclass (its
                pattern's first match), ``list[Sub]`` (every match; ``[]`` for
                none) or any other callable (its return value). A
                :attr:`ShellCommand.parse` takes precedence. Output the spec
                does not match fails the result (``Failed``, its output and
                return code kept, ``msg`` naming the mismatch). A command that
                timed out or never ran is not parsed. ``None`` (the default)
                parses nothing. A subclass that replaces this method gets
                parsing only by accepting ``parse`` and passing it to
                ``super()``.

        Returns:
            A :class:`~otto.result.CommandResult`; ``output`` holds the output.

        Raises:
            ~otto.host.errors.PasswordRefusedError: ``sudo=True`` and the
                elevation prompt came back after otto answered it once: the
                password was refused. The command is interrupted first.
        """
        ...

    def open_session(
        self,
        name: str,
        *,
        user: str | None = None,
        terminal: bool | None = None,
    ) -> "AwaitableContext[HostSession]":
        """Open a named auxiliary session on this host.

        *user* opens it as that user: a container's channel opens with
        ``docker exec -u``, and other families open the session and switch
        it. ``None`` is the host's own identity. An implementation may omit
        *user* unless its host declares ``session_identity`` ``bound_at_open``.
        *terminal* chooses whether
        the session has a terminal, as on :meth:`run`; a session keeps the
        mode it was opened with. A name is one session at a time: a name a
        live session holds is refused with
        :class:`~otto.host.errors.SessionNameInUseError`.

        Named sessions are independent of the host's default persistent
        session and of each other, allowing concurrent shell interactions.
        ``async with host.open_session(name) as session:`` closes the
        session when the block ends; ``session = await
        host.open_session(name)`` leaves closing the
        :class:`~otto.host.session.HostSession` to the caller.

        Under a dry run nothing is opened and the handle is a
        :class:`~otto.host.session.DeclinedSession`, whose methods announce
        what they would have done and decline at the point of use. Closing it
        is safe and does nothing.
        """
        ...

    async def send(
        self,
        text: str | SecretStr,
        *,
        log: LogMode = LogMode.NORMAL,
    ) -> None:
        """Send raw text to the host's persistent session without waiting for a response.

        Useful for driving interactive prompts or menu-driven interfaces where
        a full :meth:`run` round-trip is not appropriate. A ``SecretStr`` (a
        password answering a prompt) is sent as its value and a newline, and
        unwrapped only inside the transport's write.
        """
        ...

    async def expect(
        self,
        pattern: str | re.Pattern[str],
        *,
        timeout: float = DEFAULT_COMMAND_TIMEOUT,
        log: LogMode = LogMode.NORMAL,
    ) -> str:
        """Wait for *pattern* to appear in the host's session output.

        Args:
            pattern: A literal string or compiled regex to match against output.
            timeout: Maximum seconds to wait before raising a timeout error.
            log: The mode the text read is logged under, as :meth:`send`'s
                *log* is: ``LogMode.NEVER`` logs none of it.

        Returns:
            The matched text.

        Raises:
            ~otto.result.CommandNotRunError: this is a dry run, which issues no
                command for a pattern to match — see
                :func:`refuse_declined_match`.
        """
        ...

    ####################
    #  File transfer
    ####################

    async def get(
        self,
        src_files: list[Path] | Path,
        dest_dir: Path,
        *,
        user: str | None = None,
        show_progress: bool = True,
        recursive: bool = False,
        concurrent: bool = True,
    ) -> Result:
        """Download one or more files from the host to a local directory.

        ``show_progress`` renders a per-file transfer bar where a transfer
        leg reports progress; a family whose own step cannot (containers —
        ``docker cp`` is opaque) still honours it on the legs that can (the
        staging transfer through the parent host), so a caller suppressing
        bars for a bulk fetch can do so through the protocol on every family
        alike.

        ``user`` is accepted for interface uniformity with :meth:`put`.
        Containers ignore it — reads are ownership-indifferent, so there is
        nothing to chown. Unix hosts honour it, reading with that user's
        permissions: a user with no direct cred, and ``root`` when root's own
        login is refused, are read by ELEVATING (the user copies each source
        into a private stage, root hands it to the login, the login fetches
        it); any other user is AUTHENTICATED on their own connection. Never
        over the ``ftp`` backend. Families with neither
        path refuse it loudly instead of silently ignoring it.

        Returns a :class:`~otto.result.Result` whose ``value`` is a
        ``dict[Path, Result]`` mapping each source path — keyed exactly as
        passed, with no resolution — to its per-file outcome: ``value=dest_path``
        on success or a per-file ``msg`` on failure. Every source is attempted,
        whatever its siblings do; the only ``Skipped`` entry a transfer produces
        is a sibling of a directory handed to a non-recursive ``put`` (see
        :ref:`recursive-transfers`). The aggregate status is the first non-ok
        entry's status. Under ``--dry-run``
        every entry is :attr:`~otto.utils.Status.NotRun` instead, which is NOT
        ok, so the aggregate is non-ok and no caller reads the transfer as
        having happened; the per-file ``value`` still carries the destination
        path, because that is computed locally and IS the preview.

        ``recursive`` transfers each directory among the sources as a tree,
        landing under ``dest_dir`` with its own name; without it a directory
        source is refused. Without it otto does not create ``dest_dir``: create
        it first. Semantics, the nested per-file ``Result`` and the symlink rule
        are documented once, in :ref:`recursive-transfers`.

        ``concurrent`` decides only how many files may be in flight at once:
        up to the transfer protocol's ``max_concurrent_transfers`` when
        ``True`` (the default), exactly one when ``False``. Families whose
        transfer carries one file at a time (shell, console, ftp, tftp, the
        local copy) accept ``True`` and run one at a time. Documented once, in
        :ref:`concurrent-transfers`.
        """
        ...

    async def put(
        self,
        src_files: list[Path] | Path,
        dest_dir: Path,
        *,
        mode: int | str | None = None,
        user: str | None = None,
        show_progress: bool = True,
        recursive: bool = False,
        concurrent: bool = True,
    ) -> Result:
        """Upload one or more local files to a directory on the host.

        ``show_progress`` renders a per-file transfer bar on every leg that
        reports progress (for containers, the staging transfer through the
        parent host) — see :meth:`get`.

        ``mode`` sets the permission bits on the uploaded files: an ``int``
        (``0o755``) from Python, or a string always read as octal (``"755"``,
        ``"0755"``, ``"0o755"``). ``None`` leaves the backend's default
        permissions. Hosts whose transfer backend has no permission model
        (embedded ``console``/``tftp``) reject a non-``None`` mode before
        transferring anything.

        ``user`` chowns the landed files inside a container to that identity
        — root performs the chown after the files land, since the image's
        default user may not own what ``docker cp`` just placed; a chown
        failure fails the transfer loudly, per file. Any form ``chown``
        itself accepts is passed through verbatim: a name, a UID, or the
        ``UID:GID``/``name:group`` owner:group spelling. Unix hosts take a
        login name and land with that user's permissions: a user with no
        direct cred, and ``root`` when root's own login is refused, are
        reached by ELEVATING (the login uploads into a private stage, root
        hands each file to the user, and the user writes it into place; for
        root, root moves it); any other user is AUTHENTICATED on their own
        connection, so the bytes land owned by them with no chown step.
        Never over the ``ftp`` backend; a destination still relative after
        ``default_dest_dir`` resolution lands under *their* home. Host families with neither path
        refuse a non-``None`` ``user`` loudly rather than silently ignoring
        it.

        Returns a :class:`~otto.result.Result` whose ``value`` is a
        ``dict[Path, Result]`` mapping each source path — keyed exactly as
        passed, with no resolution — to its per-file outcome: ``value=dest_path``
        on success or a per-file ``msg`` on failure. Every source is attempted,
        whatever its siblings do; the only ``Skipped`` entry a transfer produces
        is a sibling of a directory handed to a non-recursive ``put`` (see
        :ref:`recursive-transfers`). The aggregate status is the first non-ok
        entry's status. Under ``--dry-run``
        every entry is :attr:`~otto.utils.Status.NotRun` instead, which is NOT
        ok, so the aggregate is non-ok and no caller reads the transfer as
        having happened; the per-file ``value`` still carries the destination
        path, because that is computed locally and IS the preview. A file that
        transferred but whose ``mode`` could not be applied, or whose ``user``
        chown failed, is an error entry that still carries its ``dest_path``.

        ``recursive`` transfers each directory among the sources as a tree,
        landing under ``dest_dir`` with its own name; without it a directory
        source is refused. Without it otto does not create ``dest_dir``: create
        it first. Semantics, the nested per-file ``Result`` and the symlink rule
        are documented once, in :ref:`recursive-transfers`.

        ``concurrent`` decides only how many files may be in flight at once:
        up to the transfer protocol's ``max_concurrent_transfers`` when
        ``True`` (the default), exactly one when ``False``. Families whose
        transfer carries one file at a time (shell, console, ftp, tftp, the
        local copy) accept ``True`` and run one at a time. Documented once, in
        :ref:`concurrent-transfers`.
        """
        ...

    async def power(self, state: str | None = None) -> Result:
        """Power this host on, off, or toggle (when *state* is ``None``).

        Returns a :class:`~otto.result.Result`; on success ``value`` is the
        commanded :class:`~otto.host.power.PowerState` (or ``None`` when
        unknown), and ``msg`` carries controller diagnostics.
        """
        ...

    async def reboot(
        self,
        *,
        hard: bool = False,
        wait: bool = False,
        timeout: float | None = None,
        down_timeout: float | None = None,
        poll_interval: float | None = None,
    ) -> Result:
        """Reboot this host.

        ``hard=False`` issues an in-shell reboot; ``hard=True`` power-cycles
        via the :class:`~otto.host.power.PowerController`. When *wait* is
        ``True``, blocks through a two-phase watch: first the host must go
        DOWN (bounded by the lesser of *down_timeout* and *timeout* — pass
        ``down_timeout=0`` to skip this phase for hosts whose reachability
        probe target survives the reboot), then come back UP and answer a
        recovery probe (within the remainder of *timeout*), polling every
        *poll_interval* seconds. A host that reports its uptime (unix hosts,
        Zephyr) has rebooted when its uptime is shorter than the time since
        the reboot was sent, whether or not a probe saw it down; other hosts
        go by the probes alone. Each bound left ``None`` comes from the
        host's ``reboot_options``. Returns a :class:`~otto.result.Result`.
        """
        ...

    async def shutdown(self) -> Result:
        """Power this host off from its own shell.

        Distinct from :meth:`power` ``('off')``, which uses an external power
        controller. Returns a :class:`~otto.result.Result`.
        """
        ...

    async def is_reachable(self, *, timeout: float = PROBE_TIMEOUT_S, fresh: bool = False) -> bool:
        """Return ``True`` if the host responds to a connection probe within *timeout* seconds.

        *timeout* is a hard bound: a console names a running shell or a silent
        line only after its full ``login_timeout``, so a shorter bound reads
        such a line as a timeout (pass :meth:`BaseHost.probe_bound` to avoid that).
        *fresh* probes through a throwaway connection, never a cached one.
        """
        ...

    async def wait_until_up(self, timeout: float, *, interval: float = 2.0) -> bool:
        """Poll until the host is reachable or *timeout* seconds elapse.

        Returns ``True`` if reachable before the deadline, ``False`` otherwise.
        """
        ...

    async def wait_until_down(self, timeout: float, *, interval: float = 2.0) -> bool:
        """Poll until the host is down or *timeout* seconds elapse.

        A poll that reaches the host but does not finish, or that fails at
        the jump before reaching for the host, does not count as down.
        Returns ``True`` if down before the deadline, ``False`` otherwise.
        """
        ...

    async def close(self) -> None:
        """Close the host's persistent session and release any held resources."""
        ...

    async def describe(self, *, depth: int = 0) -> HostOverview:
        """Return this host's id, kind, address, transports and products, contacting nothing."""
        ...

    async def stage(self, *, owner: str | None = None) -> Result:
        """Stage every product onto this host (transfer/place, no install).

        *owner* narrows the walk to that project's products; ``None`` is every
        product. Returns a :class:`~otto.result.Result`.
        """
        ...

    async def install(self, *, stage_only: bool = False, owner: str | None = None) -> Result:
        """Stage and then install every product on this host that is not installed yet.

        Runs in layers: *check* (each product's ``is_installed``, before
        anything is staged), *stage* (every pending product), then install
        *waves* by ``install_order`` ascending, declaration order inside a
        wave, one product at a time on this host. A current installed product
        is passed over with a ``<product>: skipped — already installed`` line.
        There is no force mode: to reinstall, uninstall first. When
        *stage_only* is ``True``, stops after staging. *owner* narrows the
        walk to that project's products. Stops at the host's first failure;
        an exception from a probe or product comes back as an Error
        :class:`~otto.result.Result`. Success when every product was already
        installed. A class replacing this verb is run whole by ``otto run``
        only in a one-order phase.
        """
        ...

    async def uninstall(
        self,
        *,
        get_product_logs: bool = True,
        get_debug_logs: bool = True,
        owner: str | None = None,
    ) -> Result:
        """Gather logs, uninstall every product in reverse waves, gather debug logs (best-effort).

        Product logs once, then waves highest ``install_order`` first (reverse
        declaration order inside a wave, one product at a time on this host),
        then debug logs. Returns a
        :class:`~otto.result.Result` — the failing product declared first, else
        a failed log haul, after attempting every step; an exception comes back
        as an Error result. A class replacing this verb is run whole by
        ``otto run`` only in a one-order phase.
        """
        ...

    async def cleanup(
        self, *, get_product_logs: bool = True, get_debug_logs: bool = True
    ) -> Result:
        """Uninstall, remove coverage data, then dev tools and toolchain tools (best-effort)."""
        ...

    async def is_installed(self, *, owner: str | None = None) -> bool:
        """Return ``True`` iff at least one product is declared and all are installed."""
        ...

    async def is_uninstalled(self, *, owner: str | None = None) -> bool:
        """Return ``True`` iff none of the products is installed.

        A partly installed host is neither installed nor uninstalled; a host with
        no products (for *owner*) has none installed, so it is uninstalled.
        """
        ...

    async def is_clean(self) -> bool:
        """Return ``True`` iff no product, coverage data, dev tool, or toolchain tool is present."""
        ...

    def log_dest(self, *, dest: "Path | None" = None) -> Path:
        """Local root for this host's retrieved logs: ``<base>/logs/<host-id>``.

        *base* is *dest*, else the run's output directory, else a library run
        dir under the default xdir (:func:`otto.output_dir.resolve_output_dir`).
        """
        ...

    async def get_logs(
        self,
        *,
        product: bool = True,
        debug: bool = True,
        require_product_logs: bool = False,
        dest: "Path | None" = None,
        owner: str | None = None,
    ) -> Result:
        """Gather product and debug logs into this host's log destination."""
        ...

    async def get_product_logs(
        self, *, dest: "Path | None" = None, owner: str | None = None
    ) -> Result:
        """Retrieve each product's logs and debug logs into its own directories."""
        ...

    async def get_debug_logs(self, *, dest: "Path | None" = None) -> Result:
        """Fetch ``debug_log_globs`` matches into ``…/logs/<host-id>/debug/``."""
        ...

    async def install_dev_tools(self, *, owner: str | None = None) -> Result:
        """Stage then install every dev tool (declaration order, first failure wins).

        *owner* narrows the walk to that project's tools; ``None`` is every tool.
        """
        ...

    async def uninstall_dev_tools(self, *, owner: str | None = None) -> Result:
        """Remove every dev tool (best-effort), narrowed to *owner*'s when given."""
        ...

    async def remove_coverage_dirs(self, *, owner: str | None = None) -> Result:
        """Remove the ``.gcda`` counters and emptied dirs under each instrumented ``cov_dir``."""
        ...

    async def coverage_dirs_clean(self, *, owner: str | None = None) -> bool:
        """Return ``True`` iff no ``.gcda`` counter or empty dir is left under any ``cov_dir``."""
        ...

    async def remove_staged_files(self, *, owner: str | None = None) -> Result:
        """Remove each entry's staged file, then its declared stage dir if empty."""
        ...

    async def staged_files_absent(self, *, owner: str | None = None) -> bool:
        """Return ``True`` iff every staged file cleanup removes is confirmed absent."""
        ...

    async def install_toolchain_tools(self) -> Result:
        """Install the toolchain's declared tools (transfer, rename, chown, per tool)."""
        ...

    async def remove_toolchain_tools(self) -> Result:
        """Remove the toolchain's declared tools from this host (best-effort)."""
        ...

    async def toolchain_tools_absent(self) -> bool:
        """Return ``True`` iff none of the toolchain's declared tools is present."""
        ...

    async def install_tools(self, *, dev: bool = True, toolchain: bool = False) -> Result:
        """Install tool kinds conditionally: dev tools on, toolchain artifacts off."""
        ...

    async def __aenter__(self) -> Self: ...

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None: ...


class _Claim:
    """One owner's claim in a :class:`ContextClaims`; reads released once the owner leaves.

    A claim lent from another (*lender*) reads released once either owner
    leaves: a loan never outlives what it was lent from.
    """

    __slots__ = ("_held", "_lender", "key")

    def __init__(self, key: object, *, lender: "_Claim | None" = None) -> None:
        self.key = key
        self._lender = lender
        self._held = True

    @property
    def live(self) -> bool:
        """Whether the owner still holds it, and every lender above holds theirs."""
        return self._held and (self._lender is None or self._lender.live)

    def release(self) -> None:
        """Read released from now on, in every context that carries this claim."""
        self._held = False


class ContextClaims:
    """Claims a context inherited or took, each valid only while its owner holds it.

    A task created inside a claim copies its creator's context, so it carries
    the claim; the claim object is shared, so once the owner leaves (return,
    exception or cancellation) every copy reads it released. The one
    mechanism behind "valid only while the holder holds": the line turn's
    holds and the opening sessions a ``session_setup`` hook runs under.
    """

    __slots__ = ("_var",)

    def __init__(self, name: str) -> None:
        self._var: "ContextVar[tuple[_Claim, ...]]" = ContextVar(name, default=())

    def live_keys(self) -> list[object]:
        """Return the keys of the claims this context carries whose owner still holds them."""
        return [claim.key for claim in self._var.get() if claim.live]

    @contextmanager
    def claimed(self, key: object) -> Generator[None, None, None]:
        """Hold a claim on *key* for the block, in this context and every task it creates."""
        claim = _Claim(key)
        self._var.set((*self._var.get(), claim))
        try:
            yield
        finally:
            claim.release()
            # Cleared by value, not by token: the exit may run in another
            # context (an abandoned holder finalised in a task of its own),
            # where a token reset raises.
            self._var.set(tuple(c for c in self._var.get() if c is not claim))

    @contextmanager
    def lent(self) -> Generator[None, None, None]:
        """Lend the claims this context holds to the block: live inside it, released after it.

        For a call to code whose tasks may outlive it (a ``session_setup``
        hook). The block and the tasks it creates carry claims on the same
        keys that end with the block, in place of the caller's own, so a task
        left behind reads them released while the caller still holds its own.
        A loan of a loan ends with the first of the two blocks to end.
        """
        outer = self._var.get()
        loans = tuple(_Claim(claim.key, lender=claim) for claim in outer if claim.live)
        self._var.set(loans)
        try:
            yield
        finally:
            for loan in loans:
                loan.release()
            # By value, as in :meth:`claimed`: another context keeps its own.
            if self._var.get() == loans:
                self._var.set(outer)


_HOLDS = ContextClaims("otto_line_turn_holds")
"""The line-turn claims the running context inherited or took. A task created
inside a turn copies its context, so it re-enters that turn while the holder
still holds it; once the holder has left, the claim it carries reads released."""


class _LineTurn:
    """One call at a time on a line: a session's shell, or the line a host's commands share.

    Every session has one (``ShellSession._turn``), and the host's default
    sessions share the host's (``BaseHost._line_lock``, handed to them by
    their session manager), which is also the turn of a host whose commands
    share one line (``BaseHost._line_turn``). ``otto.link.turns`` has one for
    each interface that is being impaired or repaired. Callers wait their turn
    in the order they asked for it.

    Re-entrant within the holder's context, while the holder holds it: a
    call back into the host from the holder (``run(user=...)``'s own ``run``,
    the sudo probe an ``exec`` makes) and a task created inside the turn
    (the task ``asyncio.wait_for`` runs its awaitable in on Python 3.10 and
    3.11, a probe) run inside the turn already held. A task that outlives
    its holder's turn waits for the turn like any other caller. A task
    cancelled while it waits never takes the turn.

    Bound to the event loop it is used on: a use on another loop starts a
    fresh lock there, since a contended lock stays bound to the loop it
    served.

    What the holder is responsible for: tasks it gathers inside its turn
    all re-enter it together, so they are not serialised against each
    other; and a task that re-entered and is still running when the holder
    leaves keeps typing on the line beside the next holder. A holder that
    spawns tasks inside its turn awaits them one at a time, before it leaves.
    """

    __slots__ = ("__weakref__", "_lock", "_loop")

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None

    def _lock_here(self) -> asyncio.Lock:
        """Return the lock for the running loop, a fresh one when the loop changed."""
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._lock = asyncio.Lock()
            self._loop = loop
        return self._lock

    @property
    def taken(self) -> bool:
        """Whether some caller holds the turn now."""
        return self._lock.locked()

    @asynccontextmanager
    async def held(self) -> AsyncGenerator[None, None]:
        """Hold the turn for the block: enter the one this context holds, or wait for it."""
        if any(key is self for key in _HOLDS.live_keys()):
            yield
            return
        lock = self._lock_here()
        await lock.acquire()
        try:
            with _HOLDS.claimed(self):
                yield
        finally:
            lock.release()


@final
class _UserBlocks:
    """The ``as_user()`` blocks open on one host, each with the session it switched.

    The host's, and handed to each session manager it serves through: a
    restarted device gets a new manager, and the block is still open.
    """

    __slots__ = ("_open",)

    def __init__(self) -> None:
        self._open: list[tuple[str, ShellSession | None, OwnWork | None]] = []

    @contextmanager
    def entered(self, user: str, session: "ShellSession | None") -> Generator[None, None, None]:
        """Hold a block of *user* open, whose commands belong in *session*."""
        from ..lifecycle import current_own_work  # off the startup graph

        block = (user, session, current_own_work())
        self._open.append(block)
        try:
            yield
        finally:
            self._open = [held for held in self._open if held is not block]

    def refuse_ended(self, live: "ShellSession | None", *, host: str) -> bool:
        """Refuse a call when the session of an open block is no longer *live*, the default one.

        Not otto's own work that began after the block (:class:`~otto.lifecycle.OwnWork`): an
        undo has to run. The answer is then ``True`` while there is no live session: whom the
        ended one names is not who the undo runs as.

        Raises:
            ~otto.host.errors.SwitchedSessionEndedError: it is not.
        """
        exempt = False
        for user, session, opened_in in reversed(self._open):
            if session is None or session is not live:
                from ..lifecycle import current_own_work  # a refusal only
                from .errors import SwitchedSessionEndedError

                work = current_own_work()
                exempt = work is not None and work is not opened_in
                if not exempt:
                    raise SwitchedSessionEndedError(
                        f"{host}: the session of as_user({user!r}) has ended, and a new one would "
                        f"not run as {user!r}; nothing was typed. Leave the block and enter it "
                        f"again (run(user=...) is a block too: make the call again)"
                    )
        return exempt and live is None


def held_turn(turn: object) -> "AbstractAsyncContextManager[None]":
    """Hold *turn* for a block; nothing for ``None`` (no line yet) or a stand-in without one.

    A stand-in is a test double for a session, which carries no turn of
    otto's.
    """
    return turn.held() if isinstance(turn, _LineTurn) else nullcontext()


_TurnP = ParamSpec("_TurnP")
_TurnR = TypeVar("_TurnR")
_TurnOwner = TypeVar("_TurnOwner")


def in_turn(
    turn_of: "Callable[[Any], object]",
) -> "Callable[[Callable[Concatenate[_TurnOwner, _TurnP], Coroutine[Any, Any, _TurnR]]], Callable[Concatenate[_TurnOwner, _TurnP], Coroutine[Any, Any, _TurnR]]]":  # noqa: E501 — one annotation, not splittable
    """Run the decorated method inside the turn *turn_of* returns for its object.

    The one way a typing entry takes its session's turn
    (``_LineTurn``): the shell session's own typing steps, a session
    handle's compound calls and an application's line each name the turn of
    the line they type on, and the call waits for it before anything in the
    method runs, its refusals included, so a refusal sees the line as the
    turn found it. What :func:`held_turn` holds nothing for takes no turn.
    """

    def decorate(
        method: "Callable[Concatenate[_TurnOwner, _TurnP], Coroutine[Any, Any, _TurnR]]",
    ) -> "Callable[Concatenate[_TurnOwner, _TurnP], Coroutine[Any, Any, _TurnR]]":
        @functools.wraps(method)
        async def in_its_turn(
            owner: _TurnOwner, /, *args: _TurnP.args, **kwargs: _TurnP.kwargs
        ) -> _TurnR:
            async with held_turn(turn_of(owner)):
                return await method(owner, *args, **kwargs)

        return in_its_turn

    return decorate


OPENS_AWAITABLE_CONTEXT = "__otto_opens_awaitable_context__"
"""The mark on an ``open_session`` whose call returns an :class:`~otto.utils.AwaitableContext`.

:meth:`BaseHost.open_session` carries it, and so does every subclass override
``BaseHost.__init_subclass__`` wraps; the conformance check
(:func:`~otto.testing.assert_host_conforms`) reads it.
"""


_OpenerT = TypeVar("_OpenerT", bound="Callable[..., Any]")


def _opens_awaitable_context(fn: _OpenerT) -> _OpenerT:
    """Mark *fn* as an ``open_session`` whose call returns an AwaitableContext."""
    setattr(fn, OPENS_AWAITABLE_CONTEXT, True)
    return fn


def _awaitable_context_of(opener: "Callable[..., Any]") -> "Callable[..., Any]":
    """Wrap a subclass's own ``open_session`` so its call returns an AwaitableContext.

    Decided per call, not by the override's shape: an ``async def``, and a
    plain ``def`` that returns a coroutine (an ``async def`` under a tracing or
    retry decorator), both hand back a coroutine, which is wrapped. What is
    already an :class:`~otto.utils.AwaitableContext` (the override returned
    ``super().open_session(...)``), or not a coroutine at all, passes through.
    """

    @functools.wraps(opener)
    def open_session(*args: Any, **kwargs: Any) -> Any:
        opened = opener(*args, **kwargs)
        return AwaitableContext(opened) if inspect.iscoroutine(opened) else opened

    return _opens_awaitable_context(open_session)


@dataclass(kw_only=True)
class BaseHost(ABC):
    """Abstract base class providing shared mechanics for all host implementations.

    :class:`BaseHost` implements the cross-cutting concerns that every host
    family needs — command budgeting, dry-run stubs, product lifecycle,
    and power/reboot orchestration. Concrete
    host classes (``UnixHost``,
    ``EmbeddedHost``, etc.) inherit from :class:`BaseHost`, implement the
    family-specific hooks (``_run_one``, ``exec``, ``_soft_reboot``, …),
    and satisfy the :class:`Host` protocol.

    Every field shared by all host families is declared HERE, once, with its
    type, docstring and default; :class:`~otto.host.remote_host.RemoteHost`
    does the same for the network families. A family class declares only
    its own fields and, where its policy differs, re-declares a base field
    without a docstring (see ``tests/unit/host/test_field_homes.py`` for the
    allowlist). ``kw_only`` is what lets a base with defaults sit under
    leaves with required positional fields.

    The base is deliberately UNSLOTTED. The concrete families are
    ``@dataclass(slots=True)`` over it, which is the layout otto has today:
    instances keep a ``__dict__`` from this base, and dozens of tests patch a
    method on a single instance through it. Adding ``slots=True`` here would
    take that away from every family at once.
    """

    capabilities: ClassVar["HostCapabilities"]
    """What this family promises for ``user=``, progress and session identity.

    THE ANNOTATION ONLY -- :class:`BaseHost` promises nothing, exactly as
    :attr:`~otto.host.transfer.base.BaseFileTransfer.progress_granularity`
    does: every concrete family declares its own, and
    :func:`~otto.host.os_profile.register_host_class` refuses a class that
    inherits this annotation without giving it a value.
    """

    id: str = field(init=False, repr=False)
    """Unique identifier for this host; every family computes it in ``__post_init__``."""

    name: str = ""
    """Human-readable name; a family fills an empty name in ``__post_init__``."""

    log: LogMode = field(default=LogMode.NORMAL, repr=False)
    """Standing per-host logging disposition. ``QUIET`` keeps this host's command
    I/O in ``verbose.log`` but off the console; ``NEVER`` redacts it everywhere
    (warnings/errors are unaffected)."""

    reboot_options: RebootOptions = field(default_factory=RebootOptions, repr=False)
    """Bounds for ``reboot(wait=True)``; the bounds policy lives in
    :class:`~otto.host.options.RebootOptions`."""

    lab_info: "LabInfo" = field(
        default_factory=LabInfo,
        repr=False,
        metadata={"otto": RuntimeOnly(reason="stamped by the lab layer above the host entry")},
    )
    """The resolved lab this host came from (see
    :class:`~otto.host.lab_info.LabInfo`), stamped by the loader."""

    resources: frozenset[str] = field(default_factory=frozenset, repr=False)
    """This host's own reservation identifiers — a slot (spec 2026-08-28
    three-level-reservations §3); empty for containers and ``local``. The lab's
    are on :attr:`lab_info`; the element's on :attr:`element`'s ``resources``."""

    element: "Element | None" = field(
        default=None,
        repr=False,
        metadata={
            "otto": RuntimeOnly(reason="the factory's element argument", supplied_by="element")
        },
    )
    """The element this host belongs to, or ``None`` for a container / ``local``.

    The ONLY path to element data (spec 2026-09-05 §2.5): ``element.name``,
    ``.id``, ``.metadata``, ``.resources``. Shared with every sibling host.
    :class:`~otto.host.remote_host.RemoteHost` narrows it to a required
    :class:`~otto.host.element.Element`."""

    inventory_ref: "InventoryRef" = field(
        default_factory=InventoryRef,
        repr=False,
        metadata={
            "otto": RuntimeOnly(reason="stamped by the loader from the resolved inventory record")
        },
    )
    """Inventory provenance (see :class:`~otto.host.inventory_ref.InventoryRef`); empty for an
    inline host."""

    products: list["Product"] = field(
        default_factory=list,
        metadata={"otto": RuntimeOnly(reason="attached by project logic after construction")},
    )
    """Software-under-test deployed to this host. Default empty."""

    dev_tools: list["DevTool"] = field(
        default_factory=list,
        metadata={"otto": RuntimeOnly(reason="attached by project logic after construction")},
    )
    """Project-internal tooling deployed to this host. Default empty."""

    shadowed_products: list[tuple[str, "Product"]] = field(
        default_factory=list,
        repr=False,
        metadata={"otto": RuntimeOnly(reason="recorded by the ingest after construction")},
    )
    """Provider products dropped at ingest because their name was already taken, as
    ``(host id, product)`` pairs. Recorded for ``otto --list-products``; default empty."""

    shadowed_dev_tools: list[tuple[str, "DevTool"]] = field(
        default_factory=list,
        repr=False,
        metadata={"otto": RuntimeOnly(reason="recorded by the ingest after construction")},
    )
    """The dev-tool twin of :attr:`shadowed_products`. Default empty."""

    toolchain: "Toolchain" = field(default_factory=Toolchain, repr=False)
    """Toolchain associated with this host's products. Used by the coverage
    pipeline to select the correct ``gcov`` binary. Defaults to
    system-installed tools."""

    power_control: "PowerController | None" = None
    """Pluggable power backend. Lab data declares it by string (a config-free
    controller type) or a ``[power]`` table (``{type, on_cmd, off_cmd, ...}``);
    ``__post_init__`` coerces it to an instance. None → power()/reboot(hard=True)
    fail loud. Always None for the container and ``local`` families, which are
    not power-controlled at all."""

    debug_log_globs: list[str] = field(default_factory=list)
    """Remote paths/glob patterns the default
    :meth:`~otto.host.host.BaseHost.get_debug_logs` fetches.

    Settable per host class, per OS profile, and per host in ``lab.json``;
    default empty. A pattern (``*``, ``?``, ``[``) is expanded on the device by
    :meth:`~otto.host.file_ops.PosixFileOps.glob`, so a host family without
    that capability must declare concrete paths or override the method.
    """

    netem_capable: bool = False
    """Whether otto may impair links through this host. False unless the lab
    entry, its profile or the host class sets it. otto sends no link
    impairment command (no ``tc``, no ``ip``, no probe) to a host without it;
    the ``impairer`` field only chooses the backend on a host that has it."""

    _leaves_expiry_timers: ClassVar[bool] = True
    """Whether otto may leave an expire timer running for an impairment of a host of this
    class, to clear it later (``--expire``), and so looks for such timers there.

    otto's own, for the host classes it ships, and no setting. The container class says no,
    because an expiry is not available on a container yet: there an impair with an expiry is
    refused before any command is sent."""

    _interfaces_changed_from_parent: ClassVar[bool] = False
    """Whether otto changes the interfaces of a host of this class from its ``parent`` host,
    inside the host's network namespace (``nsenter --net``), and not through a session of
    its own.

    otto's own, for the container class, and no setting: its parent runs every command of
    ``impair``, ``impaired``, ``impairments`` and ``repair``. The code behind it asks docker
    for the network, so no other class can say yes. It is about the interfaces: a command for
    the host itself runs through its own session, as on any host."""

    source_lab: str = field(default="", init=False, repr=False)
    """Name of the lab this host came from — assigned by the LOADER, not lab data.

    Not a ``lab.json`` field: the host specs are ``extra='forbid'``, so a lab
    file can neither set it nor lie about it — hence ``init=False``, which
    keeps it out of every family's constructor too. It is stamped by
    :func:`otto.host.factory.create_host_from_dict` (``lab_name=``), swept in
    per component by :func:`otto.labs.loader.load_lab`, and backstopped by
    :meth:`otto.labs.loader.Lab.add_host` for hosts built outside the loader
    (container hosts, the built-in ``local``).

    It exists because merging erases attribution: ``a + b`` yields ONE lab
    named ``a+b``, and from then on the lab cannot say which of its components
    any given host was declared in. This stamp is that memory, per host.
    The default ``""`` means "never registered with a lab" (a bare factory
    call), which is a different statement from any lab name.
    """

    has_bash: bool = True
    """Whether this host has a working ``bash`` a command can be tagged and
    exec'd through (``bash -c 'exec -a …'``). Tunnel discovery
    (:mod:`otto.tunnel.discovery`) scans only ``has_bash`` hosts. Unix, local
    and container hosts have bash by default and embedded targets do not.
    Override it for a host that defies its family's norm: a ``lab.json`` key
    for a declared host, or the field itself — a normal settable field, not
    ``init=False`` — for a container built from compose, where a minimal
    image (``alpine``, ``centos6``, …) may carry no bash at all."""

    _session_mgr: "SessionManager" = field(init=False, repr=False)
    """Manages the persistent shell session(s) for this host; built by the
    family's ``__post_init__``. Async code reads it through
    :meth:`_live_session_mgr`, which claims the running loop first."""

    _owner_loop: "asyncio.AbstractEventLoop | None" = field(
        default=None, init=False, repr=False, compare=False
    )
    """The event loop this host's connection belongs to; ``None`` until first use.

    Set by :meth:`_claim_loop`. Cleared by :meth:`close` and by abandonment
    (:meth:`_abandon_registration`); a close that resumes after the host
    reconnected leaves the newer owner in place. ``init=False`` so a copy
    (``dataclasses.replace``, which is how option overrides build one)
    starts unowned, with its own freshly built managers."""

    _served_loop: "asyncio.AbstractEventLoop | None" = field(
        default=None, init=False, repr=False, compare=False
    )
    """The event loop this host's current connection managers last served; ``None`` while fresh.

    Unlike :attr:`_owner_loop`, a close leaves it set: a close shuts the
    transports but keeps the managers, and a lock in them that two callers
    contended stays bound to that loop. :meth:`_claim_loop` therefore rebuilds
    the managers whenever a loop other than this one claims the host, and a
    rebuild clears it."""

    _line_lock: "_LineTurn" = field(
        default_factory=_LineTurn, init=False, repr=False, compare=False
    )
    """The turn of this host's default session (:meth:`_default_line_turn`).

    Handed to every session manager the host serves through
    (:meth:`_live_session_mgr`), whose default sessions type under it, so a
    rebuilt manager keeps the callers' order. Bound to the loop it is used
    on (:class:`_LineTurn`)."""

    _user_blocks: "_UserBlocks" = field(
        default_factory=_UserBlocks, init=False, repr=False, compare=False
    )
    """The ``as_user()`` blocks open on this host, handed to its session managers as the turn is."""

    _generation: int = field(default=0, init=False, repr=False, compare=False)
    """This host's connection epoch: bumped whenever its connection managers are replaced
    (:meth:`rebuild_connections`, abandonment) and whenever a loop takes ownership.

    A close that was started at one generation never changes host state at a later
    one, so a close still running after a reconnect cannot touch the new connection."""

    @override
    def __str__(self) -> str:
        """Return the human-readable display name.

        So ``print(host)`` / ``f"{host}"`` / ``log.info("... %s", host)`` render
        the friendly name (e.g. ``Lab X Server``), not the correlation id or the
        dataclass repr. ``repr`` is left to the dataclass (id + fields) for
        debugging; identity/correlation still uses ``host.id``.
        """
        return self.name

    def __otto_summary__(self) -> str:
        """Return the one-line identity a failing ``expect()`` report shows.

        For example ``<UnixHost router1>``: the class and :meth:`__str__`'s
        display name; never the fields, so no credential or connection state
        reaches the report.
        """
        return f"<{type(self).__name__} {self}>"

    ####################
    #  Dry-run helpers
    ####################

    # Spec: docs/superpowers/specs/2026-08-15-dry-run-contract-design.md, section 4.
    def _dry_run_result(self, cmd: str, log: LogMode = LogMode.NORMAL) -> CommandResult:
        """Announce *cmd* and return a decline that cannot be read as its answer.

        The returned :class:`~otto.result.NotRunResult` is ``Status.NotRun``
        (``is_ok`` False) and RAISES
        :exc:`~otto.result.CommandNotRunError` on ``output``. It replaced a
        synthetic SUCCESS — ``Status.Skipped`` / ``retcode 0`` / ``is_ok``
        True, carrying the literal string ``"[DRY RUN] Command not executed"``
        — which was a poison pill shaped exactly like data: every status
        branch passed it and every parser chewed it, so userland probes
        settled fabricated capabilities, ``link list`` reported every link
        clean and ``tunnel add`` accused hosts of missing socat. See section 4
        of the dry-run contract spec.

        ``retcode=-1`` is this family's documented "the command never ran"
        sentinel (see :attr:`~otto.result.CommandResult.retcode`), not a
        second invention. ``output`` is left at its default and never reaches
        the instance: the property absorbs the write and poisons the read.

        SUPPRESS THE PAYLOAD, NEVER THE ANNOUNCEMENT: hardening the returned
        object changes nothing about the ``[DRY RUN]`` line below, which is
        the dry run's entire product.

        *log* is the caller's per-command mode, exactly as the real runner
        receives it, and is folded with the host's standing mode HERE rather
        than by each call site. This method IS the dry-run path's emit seam —
        it calls ``_log_command`` directly — and ``_effective_log`` belongs at
        the emit seam (see ``_HostFilter``), so folding inside is the one
        place it cannot be forgotten. The fold is a most-restrictive ``max``
        (:func:`~otto.logger.mode.effective_mode`), hence idempotent, so a
        caller that hands over an already-folded mode is still correct.

        Honouring the mode matters beyond noise: ``write_file`` sends the
        file's whole body base64-encoded at ``LogMode.QUIET``, so a dry run
        that logged at ``NORMAL`` put the contents of a credentials file on
        the console that a real run keeps off it. ``QUIET`` removes the line
        from the console and ``console.log``; it still reaches ``verbose.log``,
        which carries no ``_HostFilter``.
        """
        return decline_command(
            cmd,
            log,
            host_name=self.name,
            log_command=self._log_command,
            fold=self._effective_log,
        )

    def _dry_run_transfer(
        self,
        action: str,
        files: list[Path],
        dest: Path,
        mode: int | str | None = None,
    ) -> Result:
        """Return a synthetic per-file transfer result for dry-run mode.

        Builds the same ``value: dict[Path, Result]`` shape as a real transfer,
        keyed by the source paths exactly as passed. Every file is marked
        ``Status.NotRun`` (which does NOT count as ok) with a ``[DRY RUN]``
        diagnostic, so the folded aggregate is NotRun and its ``msg`` names the
        action.

        **Only the STATUS hardens here — the values stay plain, readable
        Results.** A transfer entry's ``value`` is the destination path, which
        this method computes locally from *dest* and the caller's own file
        names; it is never a device measurement, so it is the preview rather
        than the fabrication. Poisoning it the way
        :meth:`_dry_run_result` poisons a command's output would delete the
        dry run's product and leave the hazard untouched.

        A *mode* is parsed here even though nothing is transferred: a typo'd
        ``--mode 789`` is the caller's own input and costs nothing to catch, so
        a dry run should catch it. Backend capability is **not** checked — that
        belongs to the real transfer, which is where the backend is actually
        selected and used.

        **This banner is deliberately NOT folded with the host's standing mode,
        unlike ``_dry_run_result``'s line.** The exemption is a decision, not an
        accident of the signature: ``get``/``put``/``load``/``unload`` take no
        per-call ``log``, but the STANDING mode is a separate input and would
        apply if this folded — a host declared ``log = false`` in lab data
        (coerced to ``QUIET`` by ``HostSpec._coerce_log_bool``) or a monitor
        host pinned to ``NEVER`` (``monitor.factory``) would print nothing. It
        prints anyway because this line is an ANNOUNCEMENT, never a payload: it
        names an action, source files and a destination, and a dry run whose
        output is empty is useless rather than safe. The tension is real — an
        operator who set ``log = false`` did ask for quiet, and the real
        transfer honours that (it runs inside ``SuppressCommandOutput``, which
        this arm returns above) — and it is resolved in favour of the dry run
        having a product. Payloads are the thing that must obey the mode.
        """
        from .transfer.base import parse_file_mode

        mode_check = parse_file_mode(value=mode)
        if not mode_check.is_ok:
            self._log_command(f"[DRY RUN] {action}: {mode_check.msg}")
            return Result(
                status=Status.Error,
                value={src: Result(status=Status.Error, msg=mode_check.msg) for src in files},
                msg=mode_check.msg,
            )
        suffix = f" (mode 0o{mode_check.value:o})" if mode_check.value is not None else ""
        file_names = ", ".join(str(f) for f in files)
        self._log_command(f"[DRY RUN] {action}: {file_names} -> {dest}{suffix}")
        per_file = {
            src: Result(
                status=Status.NotRun, value=dest / src.name, msg=f"[DRY RUN] {action}: {src}"
            )
            for src in files
        }
        # Built here rather than through `aggregate_transfer` so the aggregate
        # `msg` is the single banner an operator reads, not the per-file
        # diagnostics joined; the status it would compute is the same NotRun.
        return Result(
            status=Status.NotRun,
            value=per_file,
            msg=f"[DRY RUN] {action}: {file_names} -> {dest}{suffix}",
        )

    def _dry_run_power_report(self, action: str, detail: str) -> Result:
        """Announce a power action a dry run declines to take, and return the decline.

        The vocabulary for the verbs that do not go through the command path at
        all: :meth:`reboot` ``hard=True`` drives a
        :class:`~otto.host.power.PowerController` — a PDU or a hypervisor, not
        a shell — so :meth:`_dry_run_result`, ``Status.NotRun`` and every other
        primitive the contract built are nowhere near the line that cycles the
        box. *action* names the verb (``"REBOOT (hard)"``), *detail* says what
        WOULD happen and, explicitly, what did not.

        ``Status.NotRun`` and a plain :class:`~otto.result.Result`, deliberately
        matching ``write_file``'s decline rather than
        :class:`~otto.result.NotRunResult`: nothing was measured, so ``value``
        is honestly ``None`` and the renderer — which reads it in order to
        print — has nothing to detonate on.

        ``is_ok`` False is what a LIBRARY caller acts on
        (``if (await host.reboot()).is_ok:``), and it is deliberately NOT what
        keeps :meth:`reboot` from rebuilding its transports — the early return
        above that gate is. Worth stating, because the follow-up that
        commissioned this guard predicted the opposite: hardening the status
        and leaving the body to run would have left every ACTION below it
        happening, which is the whole defect.

        **The banner is NOT folded with the host's standing log mode**, for the
        same reason :meth:`_dry_run_transfer`'s is not: these verbs take no
        per-call ``log``, so folding would let a host declared ``log = false``
        in lab data print nothing at all. This line is an ANNOUNCEMENT, never a
        payload — a dry run whose output is empty is a bug.
        """
        banner = f"[DRY RUN] {action}: {self.name} — {detail}"
        self._log_command(banner)
        return Result(status=Status.NotRun, msg=banner)

    def configured_login_user(self) -> str:
        """Return the login user the lab data configures, without contacting the host.

        The very value ``SessionManager._seed_user`` stamps a live session's
        ``current_user`` with, so it is what a real run's first ``sudo``
        decision sees. It is CONFIGURATION, not a measurement: nothing is
        connected and nothing is claimed about the loop. ``""`` when the host
        has no session manager yet (``_session_mgr`` is ``init=False`` with no
        default, filled by a family's ``__post_init__``, so a base-typed double
        may lack it) or no login at all.
        """
        mgr = getattr(self, "_session_mgr", None)
        return mgr._login_user() if mgr is not None else ""  # noqa: SLF001 — intra-package read of the manager's configured login user

    def _dry_run_session(self, name: str, *, user: str | None = None) -> "HostSession":
        """Announce the session a dry run declines to open, and return the decline.

        The :class:`~otto.result.NotRunResult` philosophy one level up: the
        caller gets a handle that is safe to hold and to hand around, and every
        method that would touch the device declines AT THE POINT OF USE. One
        mental model applies at both layers — ``host.exec`` under a dry run
        answers ``NotRun``, so ``session.run`` does too — and the caller still
        gets the preview, because each declined call announces the command it
        would have sent.

        See :class:`~otto.host.session.DeclinedSession` for the per-method
        contract and for why ``expect`` is the one method that raises.

        SUPPRESS THE PAYLOAD, NEVER THE ANNOUNCEMENT: the banner is the right
        idea from the version this replaced, which logged
        ``[DRY RUN] open_session(...)`` and then genuinely opened the session —
        the announcement-without-the-suppression inversion, where the log line
        is what makes the hole look handled. On
        :class:`~otto.host.docker_host.DockerContainerHost` that arm ran
        ``_ensure_running()`` immediately after the banner, so a dry run could
        ask the docker daemon for the container's id (and, while otto still
        started containers on use, start one).

        Args:
            name: the session name the caller asked for.
            user: the user the session would have opened as, where the
                family chooses it at open (a container); ``None`` is the
                configured login user.

        Returns:
            A :class:`~otto.host.session.DeclinedSession` for *name*.
        """
        from .session import DeclinedSession, _session_sinks

        as_user = "" if user is None else f", user={user!r}"
        self._log_command(f"[DRY RUN] open_session({name!r}{as_user}) — no session opened")
        # The declined handle's preview logs under the name the caller gave,
        # as a live one would; the banner above is the host's own line.
        log_command, log_output = _session_sinks(self._log_command, self._log_output, name)
        # The login user is CONFIGURATION, not a measurement, so the declined
        # handle reports it exactly as a real one would.
        login_user = self.configured_login_user() if user is None else user
        # The frame a live session of this host ends in, from the manager
        # that builds them (none on a base-typed double: bash).
        mgr = getattr(self, "_session_mgr", None)
        frame = mgr._target_frame() if mgr is not None else None  # noqa: SLF001 — intra-package read of the manager's frame
        # `self.name`, not `self.id`, and deliberately: this identifier is
        # read by humans in a `[DRY RUN]` banner or a CommandNotRunError
        # message, and every other dry-run decline on this class names the
        # host the same way (`_dry_run_result`, `_dry_run_power_report`).
        return DeclinedSession(
            name=name,
            log_command=log_command,
            log_output=log_output,
            fold_log=self._session_fold(),
            host_id=self.name,
            current_user=login_user,
            host=self,
            command_frame=frame,
        )

    ####################
    #  Privilege
    ####################

    def _elevate(
        self,
        cmd: str,  # noqa: ARG002 — the seam's signature; this refusing default never reads it
        user: str | None = None,  # noqa: ARG002 — the seam's signature
        *,
        exec_input: "ExecInput | None" = None,  # noqa: ARG002 — the seam's signature
    ) -> ElevatedCommand:
        """Return the command line that runs *cmd* elevated, with its password answer.

        Default raises — only posix-shell hosts (via the ``PosixPrivilege``
        mixin) can elevate. Embedded/RTOS hosts have no ``sudo``.

        *user* is the identity the elevated command will run AS — the effective
        user of an ``exec(user=...)``, whose switch happens before the command
        and therefore before the elevation prompt. ``None`` means the session's
        own current identity, which is what ``run`` always passes.

        *exec_input* is the :class:`~otto.host.command_frame.ExecInput` of the
        ``exec`` this elevation runs in; ``None`` (every ``run``) keeps the
        ``run`` form. An ``exec``'s password is read from the caller's terminal
        on ``EXEC_CREDENTIAL_FD``, so the elevated
        command reads the stdin the exec frame gave it.

        Synchronous by contract, which is why :meth:`_prepare_elevation`
        exists: an implementation needing an awaited answer resolves it there.
        """
        self._refuse_option("sudo")
        raise NotImplementedError(
            f"{type(self).__name__} declares sudo honoured and implements no _elevate"
        ) from None

    def _without_elevation_prompt(self, output: str) -> str:
        """Return *output* of an elevated command without what the elevation printed to ask.

        That is part of what the terminal showed, so it opens the output of a ``run`` whose
        elevation asked for a password. This is for otto's own commands, whose output otto reads
        (:func:`~otto.host.errors.root_run`). Default: a host that cannot elevate was not asked.
        """
        return output

    async def _prepare_elevation(self) -> None:
        """Resolve anything :meth:`_elevate` reads. Awaited by ``run(sudo=True)``.

        Default no-op — a host whose ``_elevate`` needs nothing resolved (and a
        host that cannot elevate at all, which still raises from ``_elevate``
        and not from here) does nothing. ``PosixPrivilege`` overrides it to
        resolve the host's :class:`~otto.host.userland.Userland`, whose
        capabilities raise if read before ``resolve()`` has been awaited.

        Separate from ``_elevate`` rather than folded into it because
        ``_elevate`` is synchronous and is called from a comprehension over
        already-resolved commands; this is the single async point above both of
        those call sites.
        """
        return

    async def _prepare_exec_elevation(self, user: str | None = None) -> None:  # noqa: ARG002 — the parameter belongs to the seam: this default resolves nothing per user
        """Resolve anything an ``exec``'s :meth:`_elevate` reads. Awaited by ``exec(sudo=True)``.

        Default: :meth:`_prepare_elevation`, what ``run`` resolves.
        ``PosixPrivilege`` also settles the host's sudo form there, for the
        user *user* the exec runs as.
        """
        await self._prepare_elevation()

    async def switch_user(self, *, user: str = "", password: str | SecretStr | None = None) -> None:
        """Switch the persistent session to another user via ``su``.

        Default raises — only posix-shell hosts (via ``PosixPrivilege``) support
        ``su``.
        """
        raise NotImplementedError(
            f"su/switch_user is not supported on '{self.__class__.__name__}'"
        ) from None

    @asynccontextmanager
    async def as_user(
        self,
        *,
        user: str = ROOT_LOGIN,  # noqa: ARG002 — named by the Host protocol; this refusing default never reads it
        password: str | SecretStr | None = None,  # noqa: ARG002 — named by the Host protocol; this refusing default never reads it
    ) -> "AsyncGenerator[BaseHost, None]":
        """Async context manager to run a block as *user*.

        Default refuses — only posix-shell hosts (via ``PosixPrivilege``)
        support ``su``-based user switching — and refuses with the REAL call
        shape, on ``__aenter__``, so ``async with host.as_user(...)`` is what
        raises rather than the bare call. ``user`` and ``password`` are the
        protocol's parameters; the refusal never reads them.
        """
        raise NotImplementedError(
            f"as_user is not supported on '{self.__class__.__name__}'"
        ) from None
        yield self  # pragma: no cover - unreachable; gives the generator its shape

    @property
    def current_user(self) -> str:
        """User this host's default shell session is currently running as.

        Seeded from the login user; changes only through :meth:`switch_user` /
        :meth:`as_user`. See :attr:`~otto.host.session.HostSession.current_user`
        for named sessions.

        Reading it claims the running loop, as every connection-touching step
        does: a switch recorded on a loop that has since closed died with that
        loop's shell, so it must not decide ``sudo`` on this one.
        """
        return self._live_session_mgr().current_user

    @property
    def terminal_mapping(self) -> str:
        """How this host's default shell session maps its output, as its handshake measured it.

        ``identity``, ``onlcr``, ``unknown(<observed>)``, or ``unmeasured``
        before the session opens or on a dialect with no calibration line,
        with ``, tabs expanded`` after it where the terminal still expands
        tabs (``stty tab0`` did not take) and ``, echo on`` where it still
        echoes (``stty -echo`` did not take). An
        observation, never a setting: see :mod:`otto.host.terminal_mapping`.
        ``otto host <id> probe`` reports it per term.
        """
        return self._live_session_mgr().terminal_mapping

    def _apply_sudo(
        self,
        sc: "ShellCommand",
        user: str | None = None,
        *,
        exec_input: "ExecInput | None" = None,
    ) -> _PreparedCommand:
        """Prepare a ``ShellCommand`` to run elevated.

        Puts the elevation's password answer ahead of any caller-supplied
        expects. The result is internal: the answer is a
        :class:`CredentialExpect`, which no public signature carries.

        *user* threads ``exec(user=...)``'s effective identity through to
        :meth:`_elevate`, so the prompt is answered with the password of the
        user the command actually runs as. ``run``'s two call sites pass
        ``None`` — their commands run as the session's current user.
        *exec_input* is the ``exec``'s own (``None`` for ``run``), handed to
        :meth:`_elevate` unchanged.
        """
        return _prepared(sc, self._elevate(sc.cmd, user, exec_input=exec_input))

    ####################
    #  Command execution
    ####################

    async def run_login(self, *, user: str | None = None, force: bool = False) -> None:
        """Open the interactive shell for :meth:`login`, bridged to the local terminal.

        A hook: a host family overrides it and nothing calls it but :meth:`login`,
        which validates *user*, refuses *force* off a console and answers a dry
        run first. This default raises :exc:`NotImplementedError`: the family has
        no interactive session.
        """
        raise NotImplementedError(
            f"The '{self.__class__.__name__}' class does not support interactive sessions"
        ) from None

    @cli_exposed
    async def login(
        self,
        *,
        user: Annotated[
            str | None,
            Opt(
                host_user="any",
                help="Land the session as this user (containers via docker exec -u; "
                "unix replays login-proxy hops).",
            ),
        ] = None,
        force: Annotated[
            bool,
            Opt(
                help="Console hosts only: first reset the line (Ctrl-C, Ctrl-D, Enter, up to "
                "three rounds) to end whatever session was left on it. An embedded host has "
                "nothing to reset.",
            ),
        ] = False,
    ) -> None:
        """Open an interactive shell bridged to the local terminal.

        Subclasses implement ``run_login`` to do the actual protocol
        work. This wrapper exists so CLI and SDK callers have a single
        public entry point.

        stdin and stdout are bridged directly to the remote terminal and the
        session is recorded to the otto log. Press ``Ctrl+]`` to disconnect
        locally without ending the remote session; type ``exit`` or ``logout``
        to end the session normally. On a ``console`` host with a login
        ``Ctrl+]`` DOES end it: disconnecting closes the console client, which
        logs the line out (EOF, then a bounded wait for the login prompt) unless
        ``console_options.logout`` is false, so the next client finds the
        console at its login prompt. That is one EOF: a nested shell or ``su``
        left running on the line stays logged in, so use :meth:`logout` then.

        An embedded host has one shell and no login, so the session holds that
        shell: otto's own sessions on the host are closed first, named ones
        included, and a ``run``, ``exec`` or transfer made meanwhile waits for
        its end. A Zephyr shell has no ``exit``: ``Ctrl+]`` is the way out of
        it, on a console too, and it logs nothing out and ends nothing on the
        board. Otto types one line there before the user does (``shell echo
        on`` on Zephyr), so the shell shows what is typed.

        Under a dry run this announces and returns without connecting. It is
        the ``send`` shape, not the ``expect`` shape: ``login`` returns
        ``None``, so returning early invents no device fact — its product is a
        side effect (a terminal bridged to a real shell), and declining to
        perform it is the whole point. On
        :class:`~otto.host.docker_host.DockerContainerHost` the arm matters
        twice over: ``run_login`` calls ``_ensure_running()``, which asks the
        docker daemon for the container's id. The CLI's ``--dry-run`` seam
        already stops this verb before its body (it declares no preview), so
        the exposed caller is the LIBRARY one.

        Args:
            user: Land the session on this login instead of the
                connection's configured default. Containers implement it via
                ``docker exec -u``; unix hosts replay any login-proxy hops
                needed to reach it (see :mod:`otto.host.login_proxy`). An
                embedded host, whose shell has no users, refuses it with
                :exc:`~otto.host.errors.UnsupportedOptionError`, under a dry
                run too.
            force: Console hosts only. Run the bounded reset (Ctrl-C, Ctrl-D,
                Enter, up to three rounds) to end whatever session was left on
                the line, THEN log in. Without it a console that is not at a
                login prompt fails loudly. With ``console_options.login``
                false otto types no login and expects no prompt: the line is
                bridged as it is, after the reset where *force* asks for one.
                An embedded host's console has nothing to reset: that is
                reported, and the login goes on. On ssh/telnet hosts it is an
                error.
        """
        if user is not None:
            _validate_user(user)
            if type(self).capabilities.session_identity is SessionIdentity.none:
                self._refuse_option("user")
        if force:
            self._refuse_console_verb("--force")
        if is_dry_run():
            target = f"as {user!r}" if user is not None else "as the configured login user"
            self._log_command(
                f"[DRY RUN] login({self.name}) {target} — no interactive shell opened, "
                f"no connection made"
            )
            return
        await self.run_login(user=user, force=force)

    async def run_logout(self) -> Result:
        """Reset the console to its login prompt for :meth:`logout`.

        A hook: a host family overrides it and nothing calls it but :meth:`logout`,
        which refuses a non-console term and answers a dry run first. This default
        raises :exc:`NotImplementedError`: the family has no console to reset.
        """
        raise NotImplementedError(
            f"The '{self.__class__.__name__}' class does not support console logout"
        ) from None

    def _refuse_console_verb(self, verb: str) -> None:  # noqa: B027 — an empty default is the POINT: a family with no term concept has nothing to refuse here
        """Refuse a console-only verb (``logout``, ``login --force``) off a console.

        Called above the verbs' dry-run arms, with the same contract as
        :meth:`_refuse_option`: a dry run of a call this host could never
        honour refuses rather than declining as though it could have.
        Synchronous and side-effect free — the answer is the host's own
        configured term. *verb* is how the refusal names the request
        (``"logout"`` or ``"--force"``). The default has nothing to refuse;
        the families with a term override it.
        """

    @cli_exposed(output_dir=False)
    async def logout(self) -> Result:
        """Reset a serial console to its login prompt (console term only).

        Connects to the console, runs the bounded reset — nudge (a second
        nudge confirms a login prompt); at a password prompt press Ctrl-C;
        otherwise up to three rounds of Ctrl-C, Ctrl-D, Enter — and returns
        what it found as the result's value: ``already at login prompt``
        or ``reset: login prompt restored``.
        Ends whatever session was left on the line — otto's own session on
        this host included, which is closed first and reconnects on next
        use; nothing about the console is changed except that. On a host
        whose term is not ``console`` this is an error (a dry run refuses
        too), and on a console with no login step the value says so and
        nothing is dialled. Under a dry run it returns a
        :attr:`~otto.utils.Status.NotRun` result without connecting.
        """
        self._refuse_console_verb("logout")
        if is_dry_run():
            banner = f"[DRY RUN] logout({self.name}) — no console reset performed"
            self._log_command(banner)
            return Result(status=Status.NotRun, msg=banner)
        return await self.run_logout()

    async def run(
        self,
        cmds: str | ShellCommand | Sequence[str | ShellCommand],
        *,
        expects: Expect | list[Expect] | None = None,
        timeout: float = DEFAULT_COMMAND_TIMEOUT,
        log: LogMode = LogMode.NORMAL,
        sudo: bool = False,
        user: str | None = None,
        terminal: bool | None = None,
        parse: Any = None,
        _own: bool = False,
    ) -> Results:
        """Execute one or more commands on the host via the persistent shell session.

        The session is stateful: working directory changes (``cd``), exported environment
        variables, and other shell state persist between calls, just as they would in
        an interactive terminal.

        Each result's ``output`` is the command's output as
        :ref:`command-output-contract` defines it.

        Args:
            cmds: A single command (``str`` or :class:`ShellCommand`) or a sequence of
                commands. Strings and :class:`ShellCommand` objects may be mixed. For
                single-command calls, read the result via ``result.only``.
            expects: Default ``(pattern, response)`` pair(s) for interactive prompts.
                Accepts a single ``Expect`` tuple or a list of them. Each command
                inherits this value unless its own :attr:`ShellCommand.expects` is set.
                A ``str`` response is written as it is; a pydantic ``SecretStr``
                response (a password) is written as its value and a newline,
                unwrapped only inside the transport's write.
            timeout: For a single command, the per-command timeout. For a sequence, a
                cumulative timeout shared across all commands — each command receives
                the remaining budget; when exhausted, remaining commands are skipped
                with ``Status.Error``. :attr:`ShellCommand.timeout` caps the per-command
                value but is still bounded by the remaining budget.
                Defaults to :data:`DEFAULT_COMMAND_TIMEOUT`; pass
                ``float("inf")`` to opt out of the bound. It bounds the
                COMMANDS and nothing else: with ``sudo=True`` the userland
                resolution below happens above this budget and can add up to
                ``otto.host.userland._RESOLVE_BUDGET_S`` (30s) to the call on a
                host that will not answer probes. A command with its own
                ``timeout`` can outlive it
                (:ref:`What the stop reaches <exec-stop-reach>`).
            sudo: If ``True``, each command is rewritten through ``_elevate`` before
                execution, using whichever mechanism this host's userland resolved
                (``sudo`` or ``su``). Resolving that mechanism is a real cost the
                first time — see ``timeout`` above and
                :meth:`otto.host.userland.Userland.resolve`. On a container
                ``sudo`` is the root user's channel (``docker exec -u root``):
                nothing is typed and no mechanism is resolved, and ``sudo``
                with ``user`` is refused, as on its ``exec``. Hosts that do not
                support elevation at all
                (e.g. embedded/RTOS) raise :exc:`NotImplementedError`; a host whose
                userland offers neither mechanism raises
                :exc:`~otto.host.errors.UnsupportedOnUserlandError` rather than
                emitting a command that cannot work — see ``_elevate``.
            user: Run the commands as this user. Families whose persistent
                session switches identity (unix) run the whole call inside
                ``as_user(user)`` and restore the previous identity after;
                containers run them on that user's own channel, opened with
                ``docker exec -u`` on first use and kept until ``close()``;
                embedded and local refuse. Which is which is declared per family on
                :class:`~otto.host.capability_grid.HostCapabilities`.
            terminal: Whether the session the commands run on has a terminal.
                ``None`` (the default) is the host's own session, which every
                family has and which never refuses: a terminal everywhere but
                on the local host, whose session reads a pipe. ``False`` on
                an ssh host runs on a second session that has no terminal,
                with its own shell state; on the local host it is the one
                session there is. A value the host cannot give is refused by
                name before anything is sent — see :ref:`terminal-switch`.
            parse: What to make of each command's output, carried in the result's
                ``parsed``: a :class:`~otto.host.parsing.Parsed` subclass (its
                pattern's first match), ``list[Sub]`` (every match; ``[]`` for
                none) or any other callable (its return value). A
                :attr:`ShellCommand.parse` takes precedence. Output the spec
                does not match fails the result (``Failed``, its output and
                return code kept, ``msg`` naming the mismatch). A command that
                timed out or never ran is not parsed. ``None`` (the default)
                parses nothing. A subclass that replaces this method gets
                parsing only by accepting ``parse`` and passing it to
                ``super()``.
            _own: otto's own call (:func:`~otto.host.host.exec_own`,
                :func:`~otto.host.host.run_own`); an override that takes it
                passes it to ``super()``.

        Returns:
            A :class:`~otto.result.Results` aggregating one :class:`~otto.result.CommandResult`
            per command.

        Raises:
            ~otto.host.errors.PasswordRefusedError: ``sudo=True`` and the
                elevation prompt came back after otto answered it once: the
                password was refused. The command is interrupted first.
            ~otto.host.errors.UnsupportedOnUserlandError: the host's declared
                shell dialect is ``ash`` and a command's framed line would
                exceed what a terminal delivers intact on one line — see
                :func:`~otto.host.session.refuse_if_typed_line_would_be_cut`.
                The command is refused before anything is sent, because the
                alternative is the device silently running a SHORTER command
                and reporting its success as this one's. Where
                ``exec(..., terminal=False)`` would carry the same call (direct
                ssh, no elevation, no prompt to answer, no switched user), it is
                not subject to the bound and the refusal names it; anywhere
                else, the refusal says to split the command.
            ~otto.host.errors.SessionSetupError: a ``session_setup`` hook
                called this while the session it sets up is opening.
            ~otto.host.errors.UnsupportedOptionError: *terminal* asks for a
                mode this host cannot give, or ``terminal=False`` on an ssh
                host is combined with a user switch (``user=``,
                ``sudo=True``, an enclosing ``as_user()``, an earlier
                ``switch_user()``).

        Calls on one host take turns on its default session: a call made
        while another runs waits for it to end, in the order the calls were
        made, and each gets its own commands' results. A sequence is one
        call, run whole before the next call's first command. On a host
        whose commands share one line (a console, an embedded host) an
        ``exec`` takes the same turn.

        See Also:
            :meth:`exec`: one-off commands, on a session of their own on ssh,
                telnet and local, and on this default session on a console or
                embedded host. What an ``exec`` leaves in its shell is
                :attr:`~otto.host.command_frame.CommandFrame.isolates_exec`'s
                answer for the session's dialect.
        """
        async with self._host_entry("run", default_session=True):
            return await self._run_in_turn(
                cmds,
                expects=expects,
                timeout=timeout,
                log=log,
                sudo=sudo,
                user=user,
                **_terminal_choice(terminal),
                **_parse_choice(parse),
                owned=_own,
            )

    async def _run_in_turn(
        self,
        cmds: str | ShellCommand | Sequence[str | ShellCommand],
        *,
        expects: Expect | list[Expect] | None,
        timeout: float,
        log: LogMode,
        sudo: bool,
        user: str | None,
        terminal: bool | None = None,
        parse: Any = None,
        owned: bool = False,
    ) -> Results:
        """Run :meth:`run`'s body, inside the turn :meth:`run` took.

        *owned* marks commands otto wrote, which each session types inside
        its frame's own-command wrapper
        (:meth:`~otto.host.command_frame.CommandFrame.own_body`).
        """
        timeout = _validate_timeout(timeout)
        default_expects = _normalize_expects(expects)
        capabilities = type(self).capabilities
        single = isinstance(cmds, (str, ShellCommand))
        resolved = [
            _resolve_command(c, default_expects, timeout if single else None, log, parse)
            for c in ([cmds] if isinstance(cmds, (str, ShellCommand)) else cmds)
        ]
        self._refuse_options(
            resolved, call_expects=default_expects, sudo=sudo, user=user, verb="run"
        )
        identity = self._sudo_identity(sudo=sudo, user=user)
        sudo, user = identity.sudo, identity.user
        self._refuse_terminal(
            terminal,
            verb="run",
            # Asked only for an explicit False: nothing new is read for any other call.
            switches=terminal is False
            and (sudo or user is not None or self._ambient_user() is not None),
        )
        if user is not None:
            if capabilities.run_user is UserSupport.switch and not is_dry_run():
                # A per-call user on a family whose persistent session switches
                # identity: the whole call runs inside as_user(), which restores
                # the previous user after. Under a dry run the call declines
                # below exactly as a plain dry-run run does — as_user's own
                # dry-run arm refuses, and a decline is the right answer here.
                # Only switch families reach this, and they mix in PosixPrivilege.
                # Argument validation above already ran, so the recursive call's
                # own re-validation is harmless — nothing here should switch
                # before an invalid argument has had the chance to raise.
                # One set of keywords for both recursions, so an owned call
                # passes on exactly what an unowned one does.
                again: RunOwnOptions = {
                    "expects": expects,
                    "timeout": timeout,
                    "log": log,
                    "sudo": sudo,
                    **_terminal_choice(terminal),
                    **_parse_choice(parse),
                }
                async with self.as_user(user=user):
                    if owned:
                        return await run_own(self, cmds, **again)
                    return await self.run(cmds, **again)
            if capabilities.run_user is UserSupport.switch:
                user = None
        if sudo:
            # ABOVE the single-vs-sequence split, not inside either arm. This is
            # the only async point above `_elevate`, which is synchronous and so
            # cannot resolve the capabilities it reads, and there are two
            # `_apply_sudo` sites below — one per arm. Moved into the
            # single-command arm this still reads earlier in the file than the
            # sequence arm's rewrite, so it satisfies any line-number check
            # while `run([...], sudo=True)` raises; that mutant was measured
            # green against an earlier version of the guard. What pins it now is
            # a STATEMENT-POSITION rule plus a behavioural test driving both
            # shapes, in `tests/unit/host/test_privilege.py`.
            await self._prepare_elevation()

        async def _run_pc(pc: _PreparedCommand, t: float) -> CommandResult:
            ran = await self._run_one(
                pc.cmd,
                expects=pc.expects,
                timeout=t,
                log=pc.log,
                user=user,
                # Whether a refusal of this command's typed line may advise
                # `exec(..., terminal=False)`: the answer `_refuse_exec_on_a_terminal`
                # gives that call, for this command's own prompts.
                exec_escapes=self._exec_plain(
                    user=user, needs_shell=_needs_for_itself(sudo=sudo, expects=pc.expects)
                ),
                **_terminal_choice(terminal),
                **_owned_choice(owned),
            )
            return _parsed(ran, pc.parse)

        if single:
            one = self._apply_sudo(resolved[0]) if sudo else _prepared(resolved[0])
            # _resolve_command collapsed the None sentinel into a concrete float.
            result = await _run_pc(one, one.timeout if one.timeout is not None else timeout)
            return Results.collect(items=[result])

        prepared = [self._apply_sudo(sc) if sudo else _prepared(sc) for sc in resolved]
        return await _run_cmds_with_budget(_run_pc, prepared, timeout)

    def _session_fold(self) -> "Callable[[LogMode], LogMode]":
        """Return the fold this family's sessions use: how a session's mode takes the host's.

        The one decision for every session this host builds or declines: the
        live session manager's named sessions and login hops, and a dry run's
        :class:`~otto.host.session.DeclinedSession`, so a session folds the
        same way whether it was opened before a dry run or during one. Every
        family but a container folds the standing mode in
        (:meth:`_effective_log`). The host's default session is not under
        this seam: the host-level ``send``, ``expect`` and ``run`` fold with
        :meth:`_effective_log` in every family, a container included.
        """
        return self._effective_log

    def _effective_log(self, log: LogMode) -> LogMode:
        """Most-restrictive of this host's standing mode, the per-command mode, and a suppression.

        A run policy with ``log_command_output`` off quiets every command
        (see ``_is_suppressed``). A :class:`SuppressCommandOutput` on this host, or on every host,
        quiets only the task that entered it (and the tasks it spawns); a
        sibling task's command on the same host logs as the host's own mode
        says.
        """
        return _quieted(self, effective_mode(self.log, log))

    async def _run_one(
        self,
        cmd: str,
        timeout: float,
        expects: list[Expect | CredentialExpect] | None = None,
        log: LogMode = LogMode.NORMAL,
        user: "str | None" = None,
        terminal: bool | None = None,
        exec_escapes: bool = False,
        owned: bool = False,
    ) -> CommandResult:
        """Run one command on the persistent shell session: the one policy for every family.

        Called by :meth:`run` for both the single-string and list forms. The
        session is stateful — ``cd``, exported variables and other shell state
        persist between calls, as in an interactive terminal — and sequential:
        :meth:`run` holds the session's turn, so calls from two coroutines at
        once run one after the other (:meth:`exec` is the concurrent shape).
        The arms, in order:

        1. The dry-run decline (``_dry_run_result``), which contacts nothing.
        2. ``_prepare_live_session``: the container host resolves its
           container on the daemon here; every other family does nothing.
        3. The command on the session manager :meth:`_run_session_mgr` names:
           the host's own manager, or, on a container, the manager of the
           identity the call runs as.

        A family contributes those hooks and nothing else; the default
        session's turn (:meth:`_default_line_turn`) is taken by :meth:`run`,
        above this. The *user*
        the unix family honours never reaches here: :meth:`run` wraps the call
        in ``as_user`` and calls back in with ``user=None``.

        Args:
            cmd: Shell command to run, passed to the shell as-is.
            timeout: Seconds before the command is considered hung. On expiry,
                Ctrl+C is sent and ``Status.Error`` is returned; ``float("inf")``
                for a deliberately unbounded command.
            expects: ``(pattern, response)`` pairs for interactive prompts,
                matched against the output as it arrives.
            log: Logging disposition for this call, folded with the host's own.
            user: Run as this user. Read by the container family
                (``_run_session_mgr``); a family that refuses *user* refused
                it in :meth:`run`, above this.
            terminal: The caller's choice of session mode, already checked by
                :meth:`run` (``_refuse_terminal``); ``None`` is the host's
                own session.
            exec_escapes: Whether ``exec(..., terminal=False)`` would carry this
                call (:meth:`_exec_plain`), so a refusal of its typed line may
                advise it.
            owned: *cmd* is a command otto wrote: the session types it inside
                its frame's own-command wrapper. Passed on only when set.

        Returns:
            A :class:`~otto.result.CommandResult`; ``output`` holds the output.
            Exit code 0 → ``Status.Success``; non-zero → ``Status.Failed``.
        """
        if is_dry_run():
            return self._dry_run_result(cmd, log)
        await self._prepare_live_session()
        mgr = self._run_session_mgr(user)
        try:
            return await mgr.run_cmd(
                cmd=cmd,
                expects=expects,
                timeout=timeout,
                log=self._effective_log(log),
                exec_escapes=exec_escapes,
                **_terminal_choice(terminal),
                **_owned_choice(owned),
            )
        except BaseException:
            self._release_failed_session_mgr(mgr)
            raise

    def _run_session_mgr(self, user: "str | None") -> "SessionManager":  # noqa: ARG002 — the hook's signature; the default reads no user
        """Return the session manager a ``run`` as *user* runs on: the host's own, mostly.

        Read after ``_prepare_live_session``. The default is
        :meth:`_live_session_mgr`: a family that honours *user* on ``run``
        switched to it above this (``as_user``), and one that refuses it
        refused it in :meth:`run`. The container host's override returns the
        manager of the identity the call runs as, whose channel opened with
        that ``docker exec -u``.
        """
        return self._live_session_mgr()

    def _release_failed_session_mgr(self, mgr: "SessionManager") -> None:  # noqa: B027 — an empty default is the POINT: a family with one manager keeps it
        """Let go of *mgr* after a ``run`` on it raised; nothing, for most families.

        The container host drops a user's manager whose open failed and that
        holds no session, so an unknown user leaves nothing registered.
        """

    def _sudo_identity(self, *, sudo: bool, user: "str | None") -> "_RunIdentity":
        """Return the ``sudo`` and ``user`` a ``run`` goes on with: the call's own, mostly.

        Asked once by ``run``, after its options are checked and before the
        terminal check and the elevation, so a family that elevates by
        choosing the user (a container: ``docker exec -u root``) never
        reaches :meth:`_prepare_elevation` or :meth:`_apply_sudo`.
        """
        return _RunIdentity(sudo=sudo, user=user)

    @cli_exposed(help_="Run one command on the host and exit with the command's own status.")
    async def exec(
        self,
        cmd: Annotated[
            str | ShellCommand,
            Arg(
                name="COMMAND",
                help="One command, quoted as one arg; join steps with && on a POSIX shell.",
            ),
        ],
        *,
        expects: Annotated[Expect | list[Expect] | None, Exclude] = None,
        timeout: Annotated[
            float,
            Opt(help="Seconds before the command is abandoned; use inf for unbounded.", min=0.0),
        ] = DEFAULT_COMMAND_TIMEOUT,
        log: Annotated[LogMode, Exclude] = LogMode.NORMAL,
        sudo: bool = False,
        user: Annotated[
            str | None,
            Opt(
                host_user="any",
                help="Run as this user — a direct or proxy login. Which families "
                "accept it, and how, is declared per family in `otto host` docs.",
            ),
        ] = None,
        terminal: Annotated[bool | None, Opt(help=_TERMINAL_HELP)] = None,
        parse: Annotated[Any, Exclude] = None,
        _own: Annotated[bool, Exclude] = False,
    ) -> CommandResult:
        """Run ONE command: on a session of its own where the host can open more than one.

        ``run`` is the same execution on the session it does keep; this is
        the single-command shape of ``run``'s signature, parameter for
        parameter. On ssh, telnet and the local host it runs on a pooled
        shell session, one no other call holds (a terminal where the host
        offers one, as for ``run``, unless *terminal* says otherwise) — that is what lets
        ``exec`` calls run at the same time, where ``run`` calls take turns on
        the one session; a container hands it to its
        parent as ``docker exec``, and a family with a single console runs it
        on the default session. The result's ``output`` is the command's
        output as :ref:`command-output-contract` defines it.

        Validation and refusals sit ABOVE the dry-run arm, so a dry run of a
        call the family could never honour refuses rather than declining as
        though it could have. Do not override this method — override
        ``_plans_plain_exec`` and ``_run_exec``, so that ordering cannot be bypassed — the container
        family rewrites its arguments and delegates, which is the one
        permitted shape.

        Args:
            cmd: The command, or a :class:`ShellCommand` carrying its own
                expects/timeout/log (call-level values are its defaults).
            expects: ``(pattern, response)`` pair(s) for interactive prompts.
            timeout: Seconds before the command is abandoned. Defaults to
                :data:`DEFAULT_COMMAND_TIMEOUT`; ``float("inf")`` for a
                deliberately unbounded command. A command with its own
                ``timeout`` can outlive it
                (:ref:`What the stop reaches <exec-stop-reach>`).
            log: Logging disposition for this call.
            sudo: Elevate through the host's resolved mechanism. Families
                that cannot elevate refuse; containers run as root instead.
            user: Run as this user — a direct login (its own credentials) or
                a proxy login (a switched pooled shell). ``None`` inherits an
                enclosing ``as_user()``'s identity, else the connection's own.
                Which families accept it, and how, is declared per family on
                :class:`~otto.host.capability_grid.HostCapabilities`.
            terminal: Whether the command runs under a terminal. ``None`` (the
                default) is a terminal where the host offers one, as on
                ``run``, and never refuses. ``True`` runs it on a shell
                session with a terminal; ``False`` insists on none, and is
                refused where the host has no session without one or the call
                needs a terminal (a prompt to answer, an elevation, a switched
                user) — see :ref:`terminal-switch`.
            parse: What to make of the command's output, carried in the result's
                ``parsed``: a :class:`~otto.host.parsing.Parsed` subclass (its
                pattern's first match), ``list[Sub]`` (every match; ``[]`` for
                none) or any other callable (its return value). A
                :attr:`ShellCommand.parse` takes precedence. Output the spec
                does not match fails the result (``Failed``, its output and
                return code kept, ``msg`` naming the mismatch). A command that
                timed out or never ran is not parsed. ``None`` (the default)
                parses nothing. A subclass that replaces this method gets
                parsing only by accepting ``parse`` and passing it to
                ``super()``.
            _own: otto's own call (:func:`~otto.host.host.exec_own`,
                :func:`~otto.host.host.run_own`); an override that takes it
                passes it to ``super()``.

        Raises:
            ~otto.host.errors.PasswordRefusedError: ``sudo=True`` and the
                elevation prompt came back after otto answered it once: the
                password was refused. The command is interrupted first.
            ~otto.host.errors.SessionSetupError: a ``session_setup`` hook
                called this while the session it sets up is opening.
            ~otto.host.errors.UnsupportedOptionError: *terminal* asks for a
                mode this host, or this call on it, cannot have.
            ~otto.host.errors.UnsupportedOnUserlandError: the command is typed
                into a terminal on an ash host and a line of it is over what
                that terminal delivers intact, as for :meth:`run`; nothing is
                sent.
            ~otto.host.errors.UntypableCommandError: the command is typed
                into a terminal and holds a control character the terminal
                would act on; nothing is sent.
        """
        async with self._host_entry("exec"):
            return await self._exec_in_turn(
                cmd,
                expects=expects,
                timeout=timeout,
                log=log,
                sudo=sudo,
                user=user,
                **_terminal_choice(terminal),
                **_parse_choice(parse),
                owned=_own,
            )

    async def _exec_own(
        self,
        cmd: str | ShellCommand,
        *,
        expects: Expect | list[Expect] | None = None,
        timeout: float = DEFAULT_COMMAND_TIMEOUT,
        log: LogMode = LogMode.NORMAL,
        sudo: bool = False,
        user: str | None = None,
        parse: Any = None,
        exec_log: "ExecLogContext | None" = None,
        on_typed: "Callable[[], None] | None" = None,
    ) -> CommandResult:
        """Run a command otto itself wrote, with :meth:`exec`'s entry and turn.

        The same body as :meth:`exec`, with no *terminal*: the host picks the
        mode by what the call needs (no terminal where it needs none), where a
        user's unset *terminal* is a terminal where the host offers one.
        Reach it through :func:`exec_own`, which keeps a host's public
        ``exec`` where that is not otto's own.
        """
        async with self._host_entry("exec"):
            return await self._exec_in_turn(
                cmd,
                expects=expects,
                timeout=timeout,
                log=log,
                sudo=sudo,
                user=user,
                terminal_by_need=True,
                **_parse_choice(parse),
                owned=True,
                exec_log=exec_log,
                on_typed=on_typed,
            )

    async def _exec_delegated(
        self,
        cmd: str,
        *,
        exec_log: "ExecLogContext",
        expects: "list[Expect] | None",
        timeout: float,
    ) -> CommandResult:
        """Run *cmd* as :meth:`exec` does, its log lines going where *exec_log* says.

        The entry for a host that runs its commands through this one (a
        container through its parent). The same entry and turn as
        :meth:`exec`, so nothing of it is restated; *exec_log* rides on the
        call's ``ExecInput`` to whichever session runs it, so a
        ``_run_exec`` override with the usual signature forwards it unawares.
        """
        return await self._exec_own(
            cmd, expects=expects, timeout=timeout, log=exec_log.mode, exec_log=exec_log
        )

    async def _exec_spawned(
        self,
        cmd: str,
        *,
        timeout: float,
        user: str | None = None,
        log: LogMode = LogMode.NORMAL,
        on_typed: "Callable[[], None] | None" = None,
    ) -> "asyncio.Task[CommandResult]":
        """Start *cmd* as :meth:`exec` does; return its task once the command has been typed.

        The same entry and turn as :meth:`exec`. The task is returned when
        the command has been written to its session, or when the call has
        ended without that (a refusal, a failed open, a dry run), whichever
        comes first, so a caller's own clock can start when the command is
        typed rather than while its session opens. No timeout of its own: the
        open is bounded by the session's deadlines. A caller cancelled while
        it waits cancels the call and waits for it to end, so no exec is left
        running behind it.

        Args:
            cmd: The command to start.
            timeout: Its timeout, as :meth:`exec` takes it.
            user: The user to run it as, as :meth:`exec` takes it.
            log: How it is logged, as :meth:`exec` takes it.
            on_typed: Called once the command has been written to its
                session, and not when the call ends without that. A caller
                cancelled while it waits gets no task back, and this is how it
                knows whether a remote command may have been started.
        """
        typed = asyncio.Event()

        def _typed() -> None:
            typed.set()
            if on_typed is not None:
                on_typed()

        async def _call() -> CommandResult:
            return await self._exec_own(cmd, timeout=timeout, log=log, user=user, on_typed=_typed)

        task = asyncio.create_task(_call())
        waiter = asyncio.ensure_future(typed.wait())
        try:
            await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            waiter.cancel()
            await cancel_until_done(task)
            raise
        waiter.cancel()
        return task

    async def _exec_in_turn(  # noqa: PLR0913 — exec's keywords plus otto's two private ones (terminal_by_need, owned), each one decision
        self,
        cmd: str | ShellCommand,
        *,
        expects: Expect | list[Expect] | None,
        timeout: float,
        log: LogMode,
        sudo: bool,
        user: str | None,
        terminal: bool | None = None,
        parse: Any = None,
        terminal_by_need: bool = False,
        owned: bool = False,
        exec_log: "ExecLogContext | None" = None,
        on_typed: "Callable[[], None] | None" = None,
    ) -> CommandResult:
        """Run :meth:`exec`'s body, inside the turn :meth:`exec` took.

        *terminal_by_need* says an unset *terminal* takes only the terminal
        the call needs (:meth:`_exec_own`); what an unset *terminal* means
        either way is ``_exec_needs_shell``'s. *owned* marks a command otto
        wrote, which its session types inside the frame's own-command wrapper
        (:meth:`~otto.host.command_frame.CommandFrame.own_body`).

        The sudo probe (``_prepare_exec_elevation``) runs here, so on a
        shared line the probe and the command it serves are one turn.
        """
        user = self._effective_exec_user(user)
        timeout = _validate_timeout(timeout)
        sc = _resolve_command(cmd, _normalize_expects(expects), timeout, log, parse)
        self._refuse_options(
            [sc], call_expects=_normalize_expects(expects), sudo=sudo, user=user, verb="exec"
        )
        for_itself = _needs_for_itself(sudo=sudo, expects=sc.expects)
        # A terminal is a reason to want a shell, as a prompt or an elevation is.
        needs_shell = _exec_needs_shell(
            for_itself=for_itself, terminal=terminal, terminal_by_need=terminal_by_need
        )
        self._refuse_terminal(terminal, verb="exec")
        if terminal is False:
            self._refuse_exec_on_a_terminal(
                user=user, needs_shell=needs_shell, sudo=sudo, expects=bool(sc.expects)
            )
        if sudo:
            await self._prepare_exec_elevation(user)
        # Imported here: the frame module is needed only once a command runs.
        from .command_frame import ExecInput

        # Decided once, from the caller's own pairs, before the elevation:
        # the elevation and the frame read this one object. The elevation
        # alone knows whether it reads a password off the credential
        # descriptor, so the frame's copy takes that fact from it, here.
        exec_input = ExecInput(
            stdin_eof=exec_stdin_eof(_normalize_expects(sc.expects)),
            exec_log=exec_log,
            on_typed=on_typed,
            # The answer `_refuse_exec_on_a_terminal` gives this call without one.
            exec_escapes=self._exec_plain(user=user, needs_shell=for_itself),
        )
        pc = self._apply_sudo(sc, user, exec_input=exec_input) if sudo else _prepared(sc)
        exec_input = replace(exec_input, credential=pc.reads_credential_fd)
        if is_dry_run():
            return self._dry_run_result(pc.cmd, pc.log)
        ran = await self._exec_one(
            pc.cmd,
            timeout=pc.timeout if pc.timeout is not None else timeout,
            log=pc.log,
            user=user,
            expects=pc.expects,
            # The elevation's own pairs add nothing: *sudo* is in it already.
            needs_shell=needs_shell,
            exec_input=exec_input,
            **_owned_choice(owned),
        )
        return _parsed(ran, pc.parse)

    def _terminal_limitation(
        self,
        terminal: bool,
        *,
        verb: Literal["run", "exec", "open_session"],  # noqa: ARG002 — the hook's signature; a container answers per verb
    ) -> str | None:
        """Why this host cannot give *verb* a session of mode *terminal*, or ``None`` if it can.

        The one answer per family to "which terminal modes exist here",
        synchronous and free of I/O. This default is the family whose
        sessions are terminals: a terminal always, and no terminal where the
        transport can leave it out
        (:meth:`~otto.host.session.SessionManager.no_terminal_limitation`:
        ssh, with no proxied login and no session-setup hook). The local
        host and a container override it.
        """
        return None if terminal else self._live_session_mgr().no_terminal_limitation()

    def _refuse_terminal(
        self,
        terminal: bool | None,
        *,
        verb: Literal["run", "exec", "open_session"],
        switches: bool = False,
    ) -> None:
        """Refuse a *terminal* choice this host cannot honour for *verb*; ``None`` never refuses.

        The one refusal of the switch for ``run``, ``exec`` and
        ``open_session``, called above each one's dry-run arm, so nothing is
        sent, opened or logged for a call that is refused. *switches* says the
        call changes user on the session (``user=``, ``sudo=True``, an
        enclosing ``as_user()``): the password prompt of a switch is answered
        on a terminal, so the second session, the one without a terminal
        (``SessionManager._wants_plain``), refuses it. A family whose own
        session reads a pipe has no second session and switches as it always did.

        Raises:
            ~otto.host.errors.UnsupportedOptionError: naming the value and why.
        """
        if terminal is None:
            return
        reason = self._terminal_limitation(terminal, verb=verb)
        if reason is None and switches and self._live_session_mgr()._wants_plain(terminal):  # noqa: SLF001 — the manager's own answer
            reason = _NO_TERMINAL_SWITCH
        if reason is not None:
            self._raise_terminal_refusal(terminal, reason)

    def _raise_terminal_refusal(self, terminal: bool, reason: str) -> Never:
        """Raise the refusal of ``terminal=<terminal>`` on this host, for *reason*."""
        from .errors import terminal_refusal  # a refusal only: off the startup graph

        raise terminal_refusal(host=self.name, terminal=terminal, reason=reason)

    def _refuse_exec_on_a_terminal(
        self, *, user: str | None, needs_shell: bool, sudo: bool, expects: bool
    ) -> None:
        """Refuse an ``exec(terminal=False)`` that would run on a session with a terminal.

        Asked of :meth:`_exec_plain`, so it is the session mode the call would
        take that is judged and no condition is restated here: a prompt to
        answer, an elevation and a user reached by a switch all take a
        session with the transport's own mode, and on a family whose sessions
        are terminals (``SessionManager._wants_plain``) that session has one.
        The local host's shell session reads a pipe, so nothing is refused
        there. A family whose ``exec`` runs on no session of its own (a
        container, through its parent) overrides this.
        """
        if self._exec_plain(user=user, needs_shell=needs_shell):
            return
        if not self._live_session_mgr()._wants_plain(False):  # noqa: SLF001 — the manager's own answer
            return
        if sudo:
            why = "cannot elevate (sudo=True): the password prompt is answered on a terminal"
        elif expects:
            why = "cannot answer prompts (expects=): they are answered on a terminal"
        elif user is not None:
            why = f"cannot run as {user!r}, who is reached by switching users on a terminal"
        # No built-in family reaches the arm below; a custom ssh family that
        # keeps the default `_plans_plain_exec` (False) does.
        else:  # pragma: no cover — no test drives a custom family here
            why = "cannot be given: this call runs on a session with a terminal"
        self._raise_terminal_refusal(False, why)

    def _refuse_options(
        self,
        resolved: "Sequence[ShellCommand]",
        *,
        call_expects: "list[Expect] | None",
        sudo: bool,
        user: str | None,
        verb: Literal["run", "exec"],
    ) -> None:
        """Refuse what a ``run`` or ``exec`` call asks of this family that it declares it cannot do.

        The one answer to "which options does this call carry", shared by both
        verbs: read off the *resolved* commands (:func:`_resolve_command`, so a
        command's own ``expects`` replace the call's), *sudo*, and *user*,
        validated here, refused when *verb*'s own ``*_user`` field says so.
        With no command at all, the call's own options are what it carries:
        *call_expects* then decides, as *sudo* and *user* always do, since a
        command's override can only matter when there is a command. Each
        option carried goes to :meth:`_refuse_option`.
        """
        if user is not None:
            _validate_user(user)
            capabilities = type(self).capabilities
            support = capabilities.run_user if verb == "run" else capabilities.exec_user
            if support is UserSupport.refused:
                self._refuse_option("user")
        if sudo:
            self._refuse_option("sudo")
        if any(sc.expects for sc in resolved) if resolved else call_expects:
            self._refuse_option("expects")

    def _refuse_option(self, option: "RunOption") -> None:
        """Refuse *option* if this family declares it can never be honoured.

        The one refusal of a ``run`` or ``exec`` option (and of ``login``'s
        ``user``), read off the family's
        :class:`~otto.host.capability_grid.HostCapabilities`
        (:attr:`~otto.host.capability_grid.HostCapabilities.sudo`,
        :attr:`~otto.host.capability_grid.HostCapabilities.expects`,
        :attr:`~otto.host.capability_grid.HostCapabilities.user_refusal`).
        Both verbs call it above their dry-run arm, so a dry run of a call the
        family could never honour refuses rather than declining as though it
        could have. Synchronous and side-effect free: the answer is declared,
        never asked of the target. ``user`` is asked only by a verb whose own
        ``*_user`` field is :attr:`~otto.host.capability_grid.UserSupport.refused`.

        Raises:
            ~otto.host.errors.UnsupportedOptionError: the option is declared refused.
        """
        limitation = type(self).capabilities.option_limitation(option=option)
        if limitation is not None:
            from .errors import UnsupportedOptionError  # a refusal only: off the startup graph

            raise UnsupportedOptionError(option=option, host=self.name, reason=limitation.reason)

    def _ambient_user(self) -> str | None:  # noqa: B027 — an empty default is the POINT: most families have no switchable default session
        """Report the user an enclosing ``as_user()`` switched the default session to, or ``None``.

        ``exec`` runs on a session other than the default one -- a pooled
        shell, a fresh ``docker exec`` -- so a switch made on the default
        session is invisible to it unless the family reports it here. The
        families whose default session can switch identity (every
        :class:`~otto.host.privilege.PosixPrivilege` host, and the remote
        family) report it from their session manager. The default is no ambient identity, which is
        right for a family that cannot switch at all. Once the session of an
        ``as_user()`` block has ended there is no right answer, so the session manager refuses
        (:class:`~otto.host.errors.SwitchedSessionEndedError`).
        """

    @final
    async def _exec_one(
        self,
        cmd: str,
        timeout: float,
        log: LogMode = LogMode.NORMAL,
        user: str | None = None,
        *,
        expects: "list[Expect | CredentialExpect] | None" = None,
        needs_shell: bool = False,
        exec_input: "ExecInput | None" = None,
        owned: bool = False,
    ) -> CommandResult:
        """Run one command: decide its session mode once, then run it.

        The one place an ``exec`` call is dispatched. Whether the session it
        takes has a terminal is :meth:`_exec_plain`'s answer alone, so any
        other reader of the decision (the transfer line budget, the
        ``terminal=False`` refusal) asks :meth:`_exec_plain` too rather than
        re-deriving it; which session it takes is :meth:`_shares_one_line`'s,
        read by :meth:`_exec_on_manager`. Families override
        :meth:`_plans_plain_exec` and :meth:`_run_exec`, never this.

        *expects* and *needs_shell* are the call's own reasons to want a
        shell with a terminal; a family whose pooled session can run without
        one takes it with a terminal instead. *exec_input* is what the
        session's exec frame needs (:class:`~otto.host.command_frame.ExecInput`),
        built once by :meth:`exec` and carried unchanged to the session.

        *owned* marks a command otto wrote. This is the one crossing into
        :meth:`_run_exec`, a hook families and projects override, so it is
        passed on only to a ``_run_exec`` that takes it (``_takes_own``): an
        override written without it runs the command unwrapped, and raises
        no ``TypeError``.
        """
        from .session import delegated_exec_log  # beside the session that reads it

        plain = self._exec_plain(user=user, needs_shell=needs_shell)
        if (delegated := delegated_exec_log(exec_input)) is not None:
            # The line this host really runs, once per call, under the delegated mode.
            self._log_command(cmd, delegated.mode, level=DEBUG)
        return await self._run_exec(
            cmd=cmd,
            timeout=timeout,
            log=log,
            user=user,
            expects=expects,
            exec_input=exec_input,
            plain=plain,
            **_owned_choice(owned and _takes_own(self._run_exec, "owned")),
        )

    @final
    def _effective_exec_user(self, user: str | None) -> str | None:
        """Return the user one ``exec`` call runs as: *user*, else an enclosing ``as_user()``'s.

        The one place ``exec``'s ``user=None`` is resolved, so :meth:`exec`
        and every query of its session mode (:meth:`_exec_plain`) read the
        same identity. Idempotent: a resolved user resolves to itself.
        """
        return self._ambient_user() if user is None else user

    @final
    def _exec_plain(self, *, user: str | None, needs_shell: bool) -> bool:
        """Whether one ``exec`` call as *user* takes a session without a terminal.

        The effective user first, then the family's answer
        (:meth:`_plans_plain_exec`). :meth:`_exec_one` runs by it and the
        transfer line budget asks it, so a query cannot decide for a
        different user than the call it sizes (``user=None`` inside
        ``as_user()`` is that user, on both).
        """
        return self._plans_plain_exec(user=self._effective_exec_user(user), needs_shell=needs_shell)

    def _plans_plain_exec(self, *, user: str | None, needs_shell: bool) -> bool:  # noqa: ARG002 — the override's parameters; this default reads neither
        """Whether a pooled ``exec`` as *user* opens its session without a terminal.

        ``False`` here: a session of the transport's own mode. Families
        override. Synchronous and free of I/O: the answer comes from the
        host's configuration and its transport's current state, so a query
        (the transfer line budget) can ask it without running anything.
        *needs_shell* is the call's reason for a session with a terminal (a
        prompt, an elevation, ``terminal=True``, a user's unset ``terminal``);
        ``terminal=False`` and a command otto wrote need none for themselves,
        and ``terminal=False`` is refused before running where it cannot be
        honoured.
        """
        return False

    async def _run_exec(
        self,
        *,
        cmd: str,
        timeout: float,
        log: LogMode,
        user: str | None,
        expects: "list[Expect | CredentialExpect] | None",
        exec_input: "ExecInput | None",
        plain: bool,
        owned: bool = False,
    ) -> CommandResult:
        """Run *cmd* on its session, without a terminal when *plain*. Families may override.

        The one family hook that runs an ``exec``: here, through the session
        manager (:meth:`_exec_on_manager`). A family that runs it elsewhere
        (a container, through its parent) overrides this. Every override
        forwards *exec_input*: the session frames the command by it, and
        every path logs by it (``resolve_exec_log``), so one that drops it
        logs a delegated call on this host instead of on the host that
        delegated it.

        *owned* marks a command otto wrote. An override that takes it passes
        it on to :meth:`_exec_on_manager`; one that does not is never given
        it, and runs the command unwrapped (:meth:`_exec_one`).
        """
        return await self._exec_on_manager(
            cmd=cmd,
            timeout=timeout,
            log=log,
            user=user,
            expects=expects,
            exec_input=exec_input,
            plain=plain,
            **_owned_choice(owned),
        )

    async def _exec_on_manager(
        self,
        *,
        cmd: str,
        timeout: float,
        log: LogMode,
        user: str | None,
        expects: "list[Expect | CredentialExpect] | None",
        exec_input: "ExecInput | None",
        plain: bool = False,
        owned: bool = False,
    ) -> CommandResult:
        """Run *cmd* on a session of this host's session manager.

        The one such dispatch, so the call's *exec_input*, the folded log
        mode, *user* and *plain* reach the manager the same way from every
        family. On a host that :meth:`_shares_one_line` it is the host's one
        default session
        (:meth:`~otto.host.session.SessionManager.exec_on_default_session`),
        whatever *plain* says; otherwise a pooled session
        (:meth:`~otto.host.session.SessionManager.exec_pooled`), without a
        terminal when *plain*. *owned* (a command otto wrote) reaches whichever
        it is, only when set.
        """
        mgr = self._live_session_mgr()
        if self._shares_one_line():
            return await mgr.exec_on_default_session(
                cmd=cmd,
                timeout=timeout,
                log=self._effective_log(log),
                expects=expects,
                user=user,
                exec_input=exec_input,
                **_owned_choice(owned),
            )
        return await mgr.exec_pooled(
            cmd=cmd,
            timeout=timeout,
            log=self._effective_log(log),
            expects=expects,
            user=user,
            exec_input=exec_input,
            plain=plain,
            **_owned_choice(owned),
        )

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Give a subclass's own ``open_session`` both spellings of the base's.

        A project host that overrides :meth:`open_session` (an ``async def``,
        or a decorated one) is wrapped so that what it returns is an
        :class:`~otto.utils.AwaitableContext`, as the base's is: its callers
        may ``await`` it or enter it with ``async with``, and the override
        need not do the wrapping itself. An override that is not a plain
        function (a ``staticmethod``) is left as it is, and the conformance
        check reports it.
        """
        super().__init_subclass__(**kwargs)
        own = cls.__dict__.get("open_session")
        if inspect.isfunction(own) and not getattr(own, OPENS_AWAITABLE_CONTEXT, False):
            # The wrapper takes any arguments; the override's own signature is what it keeps.
            cls.open_session = _awaitable_context_of(own)  # ty: ignore[invalid-assignment]

    @_opens_awaitable_context
    def open_session(
        self,
        name: str,
        *,
        user: str | None = None,
        terminal: bool | None = None,
    ) -> "AwaitableContext[HostSession]":
        """Open a named persistent shell session.

        Unlike :meth:`~otto.host.host.BaseHost.run`, which uses a single default
        session, this method
        creates an additional named session that can run commands
        concurrently with the default session (or other named sessions).

        Open it with ``async with``, which closes the session when the block
        ends, also when the block raises::

            async with host.open_session("monitor") as mon:
                result = await mon.run("stat /tmp/file.bin")

        ``mon = await host.open_session("monitor")`` opens it without a
        block; the caller then calls
        :meth:`~otto.host.session.HostSession.close` when done. Either way the
        session is established eagerly — any connection errors surface here.

        Under a dry run nothing is dialled, spawned or asked of a daemon and
        the handle is a :class:`~otto.host.session.DeclinedSession` — see
        ``_dry_run_session``. The dry-run arm sits ABOVE
        ``_prepare_live_session``, which is the whole point of the order:
        a family whose preparation reaches the device (a container host
        resolving its container on the daemon) must not do so for a run that
        sends nothing.

        Args:
            name: Identifier for this session. A name is one session at a
                time: a name a live session holds is refused, and a name
                whose session is dead is given to the new session.
            user: Open the session as this user; ``None`` (the default) is
                the host's own identity. On a container the session's channel
                opens with ``docker exec -u <user>``, and its user is fixed
                for its life (``None`` there is an enclosing ``as_user()``'s
                user, else the host's default: a ``switch_user()``'s, the
                declared ``user``, or the image's ``USER``). Elsewhere the
                session opens as the login and is switched to *user* for its
                life, as :meth:`~otto.host.session.HostSession.switch_user`
                would; a family that cannot switch raises
                :exc:`NotImplementedError` (or the switch's own error). Under
                a dry run a user the session would be switched to is refused
                (:class:`~otto.result.CommandNotRunError`), as a dry-run
                ``switch_user`` is.
            terminal: Whether the session has a terminal, as on :meth:`run`:
                ``None`` is the host's own kind of session, ``False`` one
                without a terminal (an ssh host or the local host, whose
                named sessions otherwise have one, though its ``run`` and
                ``exec`` read a pipe). A session keeps the mode it was opened
                with. An ssh session opened without a terminal
                refuses ``switch_user`` and ``as_user``. See
                :ref:`terminal-switch`.

        Returns:
            An :class:`~otto.utils.AwaitableContext`: awaited, the
            :class:`~otto.host.session.HostSession` proxy exposing ``run``,
            ``send``, ``expect``, and ``close``; entered with ``async with``,
            that same session, closed when the block ends.

        Raises:
            ~otto.host.errors.UnsupportedOptionError: *terminal* asks for a
                mode this host cannot give.
            ~otto.host.errors.SessionNameInUseError: a live session holds
                *name*; close it first (its handle's ``close()``, or
                :meth:`close` when the handle is lost), or open this one
                under another name.

        See Also:
            :meth:`~otto.host.host.BaseHost.exec`: one-off commands, on a session
            of their own on ssh, telnet and local, and on the default session on
            a console or embedded host.

            :meth:`~otto.host.host.BaseHost.run`: default persistent session.
        """
        # `user` is passed only when given: an override of `_open_session`
        # written before the keyword existed keeps working for every other call.
        return AwaitableContext(self._open_session(name, **_user_choice(user), terminal=terminal))

    async def _open_session(
        self, name: str, *, user: str | None = None, terminal: bool | None
    ) -> "HostSession":
        """Open the session :meth:`open_session` hands back; see that method."""
        if user is not None:
            _validate_user(user)
        switches = self._opens_by_switch(user)
        self._refuse_terminal(terminal, verb="open_session", switches=switches)
        if is_dry_run():
            if switches and user is not None:
                refuse_declined_elevation("open_session", user, self.name, self._log_command)
            return self._dry_run_session(name)
        await self._prepare_live_session()
        # Passed only when given, as `terminal` is: a manager the host was
        # handed (a project's own, a test's) sees the call it always did.
        return await self._live_session_mgr().open_session(
            name=name, **_as_user_choice(user), **_terminal_choice(terminal)
        )

    def _opens_by_switch(self, user: str | None) -> bool:
        """Whether opening a named session as *user* switches users on it.

        The session manager's own answer
        (``SessionManager._opens_by_switch``): not for
        no user or the login, and not for a user who logs in over ssh on
        their own credential. Read without claiming the loop, as
        :meth:`configured_login_user` is: a dry run asks it too.
        """
        if user is None:
            return False
        mgr = getattr(self, "_session_mgr", None)
        if mgr is None:
            return user != self.configured_login_user()
        return mgr._opens_by_switch(as_user=user)  # noqa: SLF001 — intra-package: the manager's own switch decision

    async def _prepare_live_session(self) -> None:
        """Make the device ready for the live session arm; nothing, for most families.

        Called by ``_run_one``, :meth:`~otto.host.host.BaseHost.open_session`,
        :meth:`~otto.host.host.BaseHost.send` and
        :meth:`~otto.host.host.BaseHost.expect` after
        their dry-run arm and before the session manager is touched. The one
        family that overrides it is the container host, whose preparation
        resolves (and refuses a stopped) container on the daemon. Any other
        per-family step that must precede every live session belongs here,
        not in a copy of the four methods above.
        """
        return

    async def send(
        self,
        text: str | SecretStr,
        *,
        log: LogMode = LogMode.NORMAL,
    ) -> None:
        """Send raw text to the host's persistent session.

        Use this for driving interactive programs (REPLs, custom CLIs). The
        caller is responsible for including line endings, except for a
        ``SecretStr`` (a password answering a prompt), which is sent as its
        value and a newline and unwrapped only inside the transport's write.
        Under a dry run the text is announced and nothing is written to the
        transport.
        """
        self._refuse_establishing("send")
        effective = self._effective_log(log)
        if is_dry_run():
            _announce_dry_send(self._log_command, text, effective)
            return
        async with self._host_entry("send"):
            await self._prepare_live_session()
            await self._live_session_mgr().send(text, log=effective)

    async def expect(
        self,
        pattern: str | re.Pattern[str],
        *,
        timeout: float = DEFAULT_COMMAND_TIMEOUT,
        log: LogMode = LogMode.NORMAL,
    ) -> str:
        """Wait for *pattern* in the session output.

        Validates *timeout* and delegates to ``_expect_one``. Do not
        override this method — override ``_expect_one``, so the validation
        and the advertised default cannot drift per host family.

        Args:
            pattern: A literal string or compiled regex to match against output.
            timeout: Maximum seconds to wait. Defaults to
                :data:`DEFAULT_COMMAND_TIMEOUT`; pass ``float("inf")`` to wait
                indefinitely.
            log: The mode the text read is logged under, as :meth:`send`'s
                *log* is: ``LogMode.NEVER`` logs none of it.

        Returns:
            The matched text.

        Raises:
            ~otto.result.CommandNotRunError: this is a dry run, which issues no
                command for a pattern to match — see
                :func:`refuse_declined_match` for why the empty string this
                replaced was a fabrication and not a safe default.
        """
        self._refuse_establishing("expect")
        timeout = _validate_timeout(timeout)
        if is_dry_run():
            refuse_declined_match(pattern, self.name, self._log_command)
        if log is LogMode.NORMAL:
            # The hook's original two-argument call: an override written before
            # `log` existed keeps working wherever no other mode is asked for.
            return await self._expect_one(pattern, timeout)
        return await self._expect_one(pattern, timeout, log=log)

    async def _expect_one(
        self,
        pattern: str | re.Pattern[str],
        timeout: float,
        log: LogMode = LogMode.NORMAL,
    ) -> str:
        """Wait for a pattern in the host's session output stream, logging the read under *log*.

        An override takes *log* as a keyword with this default: :meth:`expect`
        passes it only when another mode is asked for (a login proxy's probe
        reads, :data:`~otto.host.shell_liveness.PROBE_LOG`).
        """
        async with self._host_entry("expect"):
            await self._prepare_live_session()
            return await self._live_session_mgr().expect(
                pattern, timeout=timeout, log=self._effective_log(log)
            )

    ####################
    #  File transfer
    ####################

    @staticmethod
    def _as_sources(src_files: list[Path] | Path) -> list[Path]:
        """Return the one list a transfer walks: a lone path becomes a list of one."""
        return src_files if isinstance(src_files, list) else [src_files]

    async def _get_tree(
        self,
        src_files: list[Path],
        dest_dir: Path,
        *,
        user: str | None,
        show_progress: bool,
        concurrent: bool,
    ) -> Result:
        """Walk the trees for a family's ``get(recursive=True)``; see :ref:`recursive-transfers`."""
        from .recursive_transfer import get_tree

        return await get_tree(
            self, src_files, dest_dir, user=user, show_progress=show_progress, concurrent=concurrent
        )

    async def _put_tree(
        self,
        src_files: list[Path],
        dest_dir: Path,
        *,
        mode: int | str | None,
        user: str | None,
        show_progress: bool,
        concurrent: bool,
    ) -> Result:
        """Walk the trees for a family's ``put(recursive=True)``; see :ref:`recursive-transfers`."""
        from .recursive_transfer import put_tree

        return await put_tree(
            self,
            src_files,
            dest_dir,
            mode=mode,
            user=user,
            show_progress=show_progress,
            concurrent=concurrent,
        )

    @abstractmethod
    async def get(
        self,
        src_files: list[Path] | Path,
        dest_dir: Path,
        *,
        user: str | None = None,
        show_progress: bool = True,
        recursive: bool = False,
        concurrent: bool = True,
    ) -> Result:
        """Download files from the host to a local directory. Subclasses must override."""
        raise NotImplementedError from None

    @abstractmethod
    async def put(
        self,
        src_files: list[Path] | Path,
        dest_dir: Path,
        *,
        mode: int | str | None = None,
        user: str | None = None,
        show_progress: bool = True,
        recursive: bool = False,
        concurrent: bool = True,
    ) -> Result:
        """Upload local files to a directory on the host. Subclasses must override."""
        raise NotImplementedError from None

    ####################
    #  Loop ownership
    ####################

    def _claim_loop(self) -> None:
        """Make the running loop this host's connection owner, or fail fast.

        Called by every connection-touching step (through
        :meth:`_live_session_mgr` and the family accessors) before any I/O:

        - a forced run abandoned the running loop's hosts
          (``otto.invocation.is_forced``): raise
          :class:`~otto.host.loop_owner.HostLoopForcedError`, before anything
          changes, so nothing dials anew while the run exits;
        - no running loop, or the owner IS the running loop: nothing to do;
        - the owner is a different loop that is still open: raise
          :class:`~otto.host.loop_owner.HostLoopError` — its transports can
          only be driven by that loop, even while it sits idle;
        - the owner closed: drop its dead connection state and fall through;
        - the connection managers last served another loop (the host was
          closed there, so no loop owns it): rebuild them, with no I/O. The
          close shut their transports but kept them, and a lock in them that
          two callers contended is bound to that loop for good;
        - otherwise the running loop becomes the owner, and the host
          registers with that loop's registry (``otto.invocation``), context
          or not; the loop's cleanup closes it.
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        # Function-scope, as register below: the leaf is read when a loop is claimed.
        from ..invocation import is_forced

        if is_forced(loop):
            from .loop_owner import HostLoopForcedError  # the raise path only

            raise HostLoopForcedError(self.id, loop=loop)
        owner = self._owner_loop
        if owner is loop:
            return
        if owner is not None and not owner.is_closed():
            from .loop_owner import HostLoopError  # the raise path only: off the startup graph

            raise HostLoopError(self.id, owner=owner, caller=loop)
        if owner is not None:
            self._release_owner()  # a closed loop: nothing left to close, only to forget
        # The one rebuild decision: managers that served another loop, closed
        # or merely closed on, never serve this one.
        if self._served_loop is not None and self._served_loop is not loop:
            self.rebuild_connections()
        self._owner_loop = loop
        self._served_loop = loop
        self._generation += 1
        from ..invocation import register  # function-scope: the leaf is read when a loop is claimed

        register(loop, self._registration())

    ####################
    #  The line turn
    ####################

    def _shares_one_line(self) -> bool:
        """Whether every command of this host runs on one line (a console, an embedded host).

        The one decision :meth:`_line_turn` reads. Families override; the
        default is a host whose ``exec`` has a session of its own.
        """
        return False

    def _line_turn(self) -> "AbstractAsyncContextManager[None]":
        """Take this host's line for one call, on a host that :meth:`_shares_one_line`.

        Taken through :meth:`_host_entry`, never directly: every host-level
        entry point that types on the host (``run``, ``exec``, an embedded
        host's ``exists``/``ls``/``rm``, transfers, ``load`` and ``unload``,
        the userland's probes) claims the loop, refuses a hook's re-entry and
        then takes this turn. It is the turn of the host's default session
        (:meth:`_default_line_turn`): where every command shares one line,
        that session is the line. A host whose commands do not share one
        line takes nothing here; its ``run`` takes the default session's
        turn all the same (:meth:`_host_entry`), and its ``exec`` has a
        session of its own.
        """
        if not self._shares_one_line():
            return nullcontext()
        return self._default_line_turn()

    def _default_line_turn(self) -> "AbstractAsyncContextManager[None]":
        """Take the turn of this host's default session, which ``run``, ``send`` and ``expect`` use.

        The host's own turn (:attr:`_line_lock`), which every default session
        its session manager opens types under, so a call that holds it holds
        that session whichever one is open. Re-entrant within the
        holder's context while it holds it (see :class:`_LineTurn`), so
        ``run(user=...)`` holds one turn across the switch, its command and
        the switch back, and an ``exec`` on a shared line holds one across
        its sudo probe and its command. One lock order: it is taken before
        the session manager's open locks, the userland's lock and the
        connection manager's console lock, never inside any of them. Root
        work calls the host's ``run`` with the turn held (:func:`run_turn`), so
        an override of ``run`` takes no lock of its own around the call it extends.
        """
        self._claim_loop()
        return self._line_lock.held()

    @asynccontextmanager
    async def _host_entry(
        self, verb: str, *, default_session: bool = False
    ) -> AsyncGenerator[None, None]:
        """Enter the host for one call that types on it: the one entry sequence.

        Claims the running loop, refuses a ``session_setup`` hook's call back
        into a host still opening above it (named by *verb*), then takes the
        line turn: the default session's (:meth:`_default_line_turn`) for a
        call that types on that session whatever the host (*default_session*:
        ``run``), else :meth:`_line_turn`. Every host-level entry point that
        types on the host goes through this, so the three steps cannot be
        spelled with a subset at one of them. ``send`` and ``expect`` hold the
        shared line's turn here across the session they may have to open, so
        on a line that serves one client they never dial beside its holder;
        on any other host the session takes its own turn for each of them.

        Inside the turn, a call of an ``as_user()`` block whose session has
        ended is refused, whoever the call names.
        """
        self._claim_loop()
        self._refuse_establishing(verb)
        turn = self._default_line_turn() if default_session else self._line_turn()
        async with turn:
            self._ambient_user()  # refuses for an ended block
            yield

    def _refuse_establishing(self, verb: str) -> None:
        """Refuse a host-level call made by a ``session_setup`` hook while its session opens.

        The hook runs inside the call that opens the session; a call back
        into the host would wait for that session (and, on a shared line,
        for the turn its caller holds) forever. The same holds for a host
        whose session is opening further up: host A's hook calls host B,
        whose hook calls A. The hook's own session handle is the supported
        way to type during setup.

        Raises:
            ~otto.host.errors.SessionSetupError: a session of this host is
                opening above this call, and a hook made it.
        """
        from .errors import SessionSetupError
        from .session import _ESTABLISHING  # loaded whenever a session manager exists

        if self.id in _ESTABLISHING.live_keys():
            raise SessionSetupError(
                f"{self.name}: session_setup called host.{verb}() while the session it "
                f"sets up is opening (directly or through another host's hook); use the "
                f"session handle the hook receives"
            )

    def _registration(self) -> "HostRegistration":
        """Build this host's record for its loop's registry, at its current generation."""
        from ..invocation import HostRegistration  # function-scope: read when a loop is claimed

        parent = getattr(self, "parent", None)
        return HostRegistration(
            key=id(self),
            display_id=self.id,
            depends_on=[] if parent is None else [id(parent)],
            generation=self._generation,
            close=self.close,
            owned_by=lambda loop: self._owner_loop is loop,
            abandon=self._abandon_registration,
        )

    @final
    def rebuild_connections(self) -> None:
        """Replace this host's connection managers, dropping the old ones unclosed.

        Everything the old ones hold, the device's own transports, a console
        line and hop transports, is released at once, synchronously, with no
        I/O: aborted, never drained or logged out of.

        How a host moves to another event loop or past a rebooted device, and
        what to call after changing its ``hop``: the next use dials fresh.
        Bumps the host's connection epoch first, so a close still running
        on the old managers cannot touch the new ones. A host whose owning
        loop is still open stays owned, and its record in that loop's
        registry moves to the new epoch. Families implement
        ``_rebuild_connections``; this method is not overridden.
        """
        self._generation += 1
        self._rebuild_connections()
        owner = self._owner_loop
        # The fresh managers serve the live owner, if any; otherwise no loop yet.
        self._served_loop = None
        if owner is not None and not owner.is_closed():
            self._served_loop = owner
            from ..invocation import register

            register(owner, self._registration())  # one record per host, at its new generation

    def _rebuild_connections(self) -> None:  # noqa: B027 — an empty default is the POINT: a family with no connections has nothing to rebuild
        """Replace the family's connection state. Families with connections override it."""

    def _release_owner(self) -> None:
        """Make the host unowned: clear the owner, then unregister its record at this generation."""
        owner, generation = self._owner_loop, self._generation
        self._owner_loop = None  # first, so a rebuild after this registers nothing
        if owner is not None:
            from ..invocation import unregister

            unregister(owner, id(self), generation)

    def _drop_dead_connections(self) -> None:
        """Abandon connection state no loop can close, with no I/O.

        The owner is released first (:meth:`_release_owner`), then the
        connections are rebuilt (which registers nothing, since no loop owns
        the host now).
        """
        self._release_owner()
        self.rebuild_connections()

    def _abandon_registration(self, loop: "asyncio.AbstractEventLoop", generation: int) -> bool:
        """Drop this host's connections with no I/O, if *generation* is current and *loop* owns it.

        Returns whether it dropped them. A stale abandonment (the host
        reconnected since, or another loop owns it now) is a no-op.
        """
        if generation != self._generation:
            return False
        if self._owner_loop is not None and self._owner_loop is not loop:
            return False
        self._drop_dead_connections()
        return True

    def _live_session_mgr(self) -> "SessionManager":
        """Return the session manager, after claiming the running loop (see :meth:`_claim_loop`)."""
        self._claim_loop()
        mgr = self._session_mgr
        # Every session reaches the manager through here, so this is where a
        # manager learns its host, whoever built it (a family's rebuild, a
        # reconnect, or a custom host's own construction).
        mgr._host = self  # noqa: SLF001 — intra-package: the host's own manager
        # ... and the turn its default sessions type under: the host's own.
        mgr._line = self._line_lock  # noqa: SLF001 — intra-package: the host's own manager
        mgr._user_blocks = self._user_blocks  # noqa: SLF001 — intra-package: the host's own manager
        return mgr

    @final
    async def close(self) -> None:
        """Close this host's connections; the next use reconnects on whatever loop uses it.

        Idempotent. Closing is a network step, so it runs on the loop that
        owns the connection: from another loop that is still open it raises
        :class:`~otto.host.loop_owner.HostLoopError`. When the owning loop has
        already closed there is nothing left to close gracefully, so the dead
        connection state is dropped without any I/O. Either way the host is
        unowned afterwards, even when the close itself raised. A close that
        resumes after the host reconnected (a rebuild or an abandonment since
        it started) leaves the new connection and its owner alone.

        Families implement ``_close``; this wrapper is not overridden.
        """
        generation = self._generation
        owner = self._owner_loop
        if owner is not None and owner.is_closed():
            self._drop_dead_connections()
            return
        if owner is not None:
            loop = asyncio.get_running_loop()
            if owner is not loop:
                from .loop_owner import HostLoopError  # the raise path only: off the startup graph

                raise HostLoopError(self.id, owner=owner, caller=loop)
        try:
            await self._close()
        finally:
            # After a reconnect since this close started, the owner is a later one's: keep it.
            if self._generation == generation:
                self._owner_loop = None
                if owner is not None:
                    from ..invocation import unregister

                    unregister(owner, id(self), generation)

    async def _close(self) -> None:
        """Release this host's sessions and transports. Idempotent. Families override."""
        raise NotImplementedError from None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()

    ####################
    #  Product lifecycle
    ####################

    def _owned_products(self, owner: str | None) -> "list[Product]":
        """Products filtered by owner; ``None`` = all (the pre-owner behavior)."""
        from .product import _owned_by

        return _owned_by(self.products, owner)

    @cli_exposed
    async def stage(self, *, owner: str | None = None) -> Result:
        """Stage every product onto this host (transfer/place, no install).

        Iterates :attr:`products` in declaration order, returning the first
        non-ok :class:`~otto.result.Result`; an empty list is a successful no-op.
        *owner* narrows the walk to the products that project attached, so one
        project's default actions never touch another's.

        Unlike :meth:`install`, it does not ask ``is_installed`` first: an
        installed product is staged again.
        """
        return await self._stage_each(self._owned_products(owner))

    async def _stage_each(self, products: "list[Product]") -> Result:
        """Stage *products* in order, logging each; the first non-ok result is returned whole.

        The one stage walk :meth:`stage` and :meth:`install` share.
        """
        for product in products:
            result = await product.stage(cast("Host", self))
            self._log_outcome(product.name, "staged", result)
            if not result.is_ok:
                # Returned whole: a product's CommandResult carries the retcode
                # and output that the CLI turns into an exit code.
                return result
        return Result(status=Status.Success)

    async def install_product(self, product: "Product") -> Result:
        """Install one *product*, log the outcome line, return its result whole.

        The per-product install step, and the public seam a custom host class
        specialises when a product must be installed differently on its own
        hardware: the wave runner calls it for each product of each wave
        (:ref:`install-waves`), so an override keeps the waves, where one
        replacing :meth:`install` runs whole and is refused in a phase with
        more than one ``install_order``. An exception it raises comes back as
        that product's Error result.
        """
        result = await product.install(cast("Host", self))
        self._log_outcome(product.name, "installed", result)
        return result

    async def uninstall_product(self, product: "Product") -> Result:
        """Uninstall one *product*, log the outcome line, return its result whole.

        The per-product uninstall step, and the public seam a custom host class
        specialises, as :meth:`install_product`: the wave runner calls it for
        each product of each wave in reverse (:ref:`install-waves`), so an
        override keeps the waves, where one replacing :meth:`uninstall` does
        not. An exception it raises comes back as that product's Error result.
        """
        result = await product.uninstall(cast("Host", self))
        self._log_outcome(product.name, "uninstalled", result)
        return result

    async def _not_installed(self, owner: str | None) -> "list[Product]":
        """Return the *owner*-scoped products that are not installed, in declaration order.

        THE ONE install-skip decision (#367): every default install entry
        (``otto host <id> install``, ``otto run install``, ``--ensure``, a
        library ``await host.install()``) reaches it through the wave runner's
        check layer (``otto.host.waves.install_layers``), which
        :meth:`install` and the project walk both call.
        Each product's ``is_installed`` is read in turn, all of them before
        anything is staged. True then asks the product's ``is_current``: True
        passes the product over and logs ``<product>: skipped — already
        installed``; False keeps it and logs ``<product>: installed, not
        current — updating``. ``is_installed`` False keeps the product without
        asking ``is_current``, including a False because the probe could not
        read the host (the install that follows may or may not report a
        failure, depending on the product). An exception propagates out of this
        method, so this host stages and installs nothing; the wave runner
        turns it into an Error result for the verb.
        """
        pending: list[Product] = []
        for product in self._owned_products(owner):
            if await product.is_installed(cast("Host", self)):
                if not await product.is_current(cast("Host", self)):
                    self._log_command(f"{product.name}: installed, not current — updating")
                    pending.append(product)
                    continue
                self._log_outcome(
                    product.name,
                    "installed",
                    Result(status=Status.Skipped, msg="already installed"),
                )
            else:
                pending.append(product)
        return pending

    @cli_exposed
    async def install(self, *, stage_only: bool = False, owner: str | None = None) -> Result:
        """Stage, then install every product that is not installed yet, in waves.

        The one-host case of the wave runner (``otto.host.waves``), in
        layers: *check*, which reads every product's ``is_installed`` before
        anything is staged; *stage*, every pending product of every order; then
        install *waves*, one per distinct ``install_order``, lowest first, the
        products of a wave in declaration order, one after another on this
        host. It stops at the host's first failure: a failed check or stage
        installs nothing, a failed wave starts no later wave. An installed
        product that is current (``is_current``) is passed over, neither staged
        nor installed, and logged as ``<product>: skipped — already installed``;
        ``stage_only`` stops after the stage layer. An installed product that
        is not current is staged and installed like one that is not installed.
        There is no force mode: to reinstall a product, uninstall it first.

        An exception raised by a probe or a product comes back as an Error
        result, not raised. The result is Success when every product was
        already installed. *owner* scopes every step. A class that replaces
        this verb is run whole by ``otto run`` only in a phase where every
        host's products share one ``install_order``; otherwise the walk
        refuses before touching any host (a host the compose stack creates is
        refused when the fleet is listed again, after the stack phase).
        """
        from .waves import install_layers

        return (await install_layers([self], owner=owner, stage_only=stage_only))[self.id]

    @cli_exposed
    async def uninstall(
        self,
        *,
        get_product_logs: bool = True,
        get_debug_logs: bool = True,
        owner: str | None = None,
    ) -> Result:
        """Gather product logs, uninstall every product in waves, gather debug logs.

        The one-host case of the wave runner (``otto.host.waves``). Waves
        run highest ``install_order`` first, the mirror of install; inside a
        wave the products run in reverse declaration order, one after another
        on this host. **The order is the contract.** Product logs come off
        the host ONCE, BEFORE the first wave — a lost log set is the
        frustration this whole surface exists to prevent — and debug logs
        come off AFTER the last, because teardown-time activity is typically
        exactly what they exist to capture.

        Best-effort throughout: every product is attempted even if one fails,
        and a failed log haul is recorded as a failure but never aborts the
        uninstall (that would strand products on the host over a lost log).
        An exception raised by a product or a log haul comes back as an Error
        result, not raised. The result is the failing product declared first,
        else a failed product log haul, else a failed debug log haul, else
        Success. *owner* scopes both the product walk and the product-log
        haul; debug logs are host-level and unscoped, which is why the
        per-project walk turns them off with ``get_debug_logs=False`` rather
        than filtering them.

        A class that replaces this verb is run whole by ``otto run`` only in
        a phase where every host's products share one ``install_order``;
        otherwise the walk refuses before touching any host (every teardown
        phase is known before the first one runs).
        """
        from .waves import uninstall_layers

        return (
            await uninstall_layers(
                [self],
                owner=owner,
                get_product_logs=get_product_logs,
                get_debug_logs=get_debug_logs,
            )
        )[self.id]

    @cli_exposed(output_dir=False)
    async def is_installed(self, *, owner: str | None = None) -> bool:
        """Return True iff there is at least one product and all are installed.

        An empty :attr:`products` list is **not installed** (avoids the
        vacuous-truth surprise of ``all([])``) — and the rule applies to the
        *owner*-filtered list, so a project with nothing on this host is not
        reported installed by another project's products.
        """
        owned = self._owned_products(owner)
        if not owned:
            return False
        for product in owned:
            if not await product.is_installed(cast("Host", self)):
                return False
        return True

    @cli_exposed(
        output_dir=False,
        gate=False,
        dry_run_preview=True,
        help_="Show this host's id, kind, address, transports and products; contacts no host.",
    )
    async def describe(self, *, depth: Annotated[int, DEPTH_OPT] = 0) -> HostOverview:
        """Return this host's details as a :class:`HostOverview`.

        Contacts no host: the record is read off the built host by
        :func:`~otto.host.overview.host_overview`, the same builder
        ``otto lab show`` draws each host from, so the two never disagree.
        *depth* is a drawing setting only (how many levels the record's Rich
        panel opens, 0 = all); the record's fields are always complete.

        Not an override point: a class that wants different details changes
        what ``host_overview`` reads (its ``ip``, ``hop``, ``term``,
        ``transfer`` and ``products``), so ``describe`` and ``otto lab show``
        stay one view. Because it contacts nothing, ``otto host <id>
        describe`` takes no reservation check, prints the description under
        ``--dry-run``, and refuses ``--probe``.
        """
        from .overview import host_overview  # a description only: off the startup graph

        return replace(host_overview(cast("Host", self)), depth=depth)

    @cli_exposed(
        output_dir=False,
        help_="Report whether no product is installed; a partly installed host is neither.",
    )
    async def is_uninstalled(self, *, owner: str | None = None) -> bool:
        """Return True iff no *owner*-scoped product is installed.

        THE ONE "none installed" decision at host level: the mirror of
        :meth:`is_installed`, not its inverse. A host with some products
        installed and some not is neither installed nor uninstalled, and
        :meth:`is_clean` builds on this. A host with no products has none
        installed, so it is uninstalled (it is also not installed).
        """
        for product in self._owned_products(owner):
            if await product.is_installed(cast("Host", self)):
                return False
        return True

    @cli_exposed
    async def cleanup(
        self, *, get_product_logs: bool = True, get_debug_logs: bool = True
    ) -> Result:
        """Uninstall, remove coverage data, dev tools, staged files, then toolchain tools.

        Strictly more than :meth:`uninstall`, in that order: products first (a
        dev tool may be what a product's uninstall needs), then the coverage
        data they left (:meth:`remove_coverage_dirs`: uninstall unloads,
        cleanup removes what otto placed), then the dev tools, then the files
        staged for products and tools (:meth:`remove_staged_files`: after the
        tools, so a stage directory that held a tool's file or coverage data
        is empty by then), then the toolchain tools. The log flags are
        forwarded to :meth:`uninstall`, which owns the log ordering.
        Project-specific remnant removal belongs in an override.

        HOST-GLOBAL, and takes no ``owner``: its last step removes the
        toolchain tools, which one host shares with every owner on it. A project
        scoping its own teardown composes ``uninstall(owner=…)`` with
        :meth:`uninstall_dev_tools` instead — an owner-scoped ``cleanup`` would
        be a verb that honours the scope for two of its three steps and takes
        the neighbours' tooling with it on the third.

        Each removal result is reported WHOLE. Repacking one as
        ``Result(status, msg=result.output)`` would read ``output`` on the
        :class:`~otto.result.NotRunResult` a dry run returns, which raises
        :exc:`~otto.result.CommandNotRunError` — a traceback where the contract
        says decline.
        """
        first_failure: Result | None = None

        def note(result: Result) -> None:
            nonlocal first_failure
            if not result.is_ok and first_failure is None:
                first_failure = result

        note(await self.uninstall(get_product_logs=get_product_logs, get_debug_logs=get_debug_logs))
        note(await self._remove_coverage_dirs_warned())
        note(await self.uninstall_dev_tools())
        note(await self.remove_staged_files())
        note(await self.remove_toolchain_tools())
        return first_failure if first_failure is not None else Result(status=Status.Success)

    async def _remove_coverage_dirs_warned(self) -> Result:
        """:meth:`remove_coverage_dirs`, then the shared discarded-counters decision.

        :func:`~otto.host.cov_sweep.warn_if_counters_discarded` on the run's
        policy, as :meth:`otto.project.ProjectActions.cleanup` calls it, so a
        test's ``await host.cleanup()`` during a coverage run warns as
        ``otto run cleanup`` does. A crashed sweep is decided too, then re-raised.
        """
        from ..invocation import current_policy
        from .cov_sweep import warn_if_counters_discarded

        try:
            swept = await self.remove_coverage_dirs()
        except BaseException as crashed:
            warn_if_counters_discarded(
                current_policy(), [(cast("Host", self), self.products, crashed)]
            )
            raise
        warn_if_counters_discarded(current_policy(), [(cast("Host", self), self.products, swept)])
        return swept

    @cli_exposed(output_dir=False)
    async def is_clean(self) -> bool:
        """No products installed, and no coverage data, dev tools, staged files or toolchain tools.

        The matching question to :meth:`cleanup`, and it ASKS rather than
        infers: the coverage and toolchain probes refuse under a dry run
        (:func:`refuse_declined_fact`) instead of reporting a host clean that
        nobody looked at.
        """
        if not await self.is_uninstalled():
            return False
        for tool in self.dev_tools:
            if await tool.is_installed(cast("Host", self)):
                return False
        if not await self.coverage_dirs_clean():
            return False
        if not await self.staged_files_absent():
            return False
        return await self.toolchain_tools_absent()

    ####################
    #  Logs
    ####################

    def log_dest(self, *, dest: "Path | None" = None) -> Path:
        """Local root for this host's retrieved logs: ``<base>/logs/<host-id>``.

        *base* is :func:`otto.output_dir.resolve_output_dir`'s answer: *dest*
        when given, else the installed run policy's output directory, else this
        process's ``host/<ts>_get_logs/`` run dir under the default xdir
        (``$OTTO_HOME/otto-xdir``). A pure query: it creates nothing. The
        subtree below is the run-tree contract in :mod:`otto.layout`
        (``<product>/product/``, ``<product>/debug/``, ``debug/``), the mirror
        of the coverage tree's keying, so consumers may read it by path.
        """
        from ..output_dir import LIBRARY_LOGS, resolve_output_dir

        return layout.host_logs_dir(resolve_output_dir(dest, entry=LIBRARY_LOGS), self.id)

    def _log_base(self, dest: "Path | None") -> Path:
        """Return the run dir :meth:`log_dest` resolved, created when it is a library run dir.

        The base every log writer keys from (:mod:`otto.layout`); the writers
        create their own subdirectories below it.
        """
        from ..output_dir import materialize_output_dir

        return materialize_output_dir(layout.run_dir_of(self.log_dest(dest=dest)))

    @cli_exposed
    async def get_product_logs(
        self, *, dest: "Path | None" = None, owner: str | None = None
    ) -> Result:
        """Retrieve each product's logs and debug logs into its own directories.

        ``…/logs/<host-id>/<product>/product/`` takes the product's
        :meth:`~otto.host.product.Product.get_logs` hook and
        ``…/logs/<host-id>/<product>/debug/`` its
        :meth:`~otto.host.product.Product.get_debug_logs` haul — keyed by
        product so two products that both write ``app.log`` cannot overwrite
        each other. Best-effort: every product is asked, both halves, even
        after one fails, and the first failure is what returns. The hooks need
        not run anything on the host — an external retrieval mechanism is
        equally welcome — they just have to land their files under the
        directory they are handed.
        """
        base = self._log_base(dest)
        first_failure: Result | None = None
        for product in self._owned_products(owner):
            logs_dir = layout.product_logs_dir(base, self.id, product.name)
            logs_dir.mkdir(parents=True, exist_ok=True)
            result = await product.get_logs(cast("Host", self), dest=logs_dir)
            if not result.is_ok and first_failure is None:
                first_failure = result
            debug_dir = layout.product_debug_dir(base, self.id, product.name)
            debug_dir.mkdir(parents=True, exist_ok=True)
            result = await product.get_debug_logs(cast("Host", self), dest=debug_dir)
            if not result.is_ok and first_failure is None:
                first_failure = result
        return first_failure if first_failure is not None else Result(status=Status.Success)

    @cli_exposed(
        help_=(
            "Fetch the host's debug logs into `logs/<host-id>/debug/` under the output "
            "directory (or `--dest`)."
        )
    )
    async def get_debug_logs(self, *, dest: "Path | None" = None) -> Result:
        """Fetch :attr:`debug_log_globs` matches into ``…/logs/<host-id>/debug/``.

        An entry with no glob metacharacter is fetched as declared, so a host
        family with no shell needs nothing new. An entry WITH one needs
        :meth:`~otto.host.file_ops.PosixFileOps.glob`; a host class without it
        (embedded, for now) must declare concrete paths or override this
        method — a pattern there fails LOUD rather than being silently
        skipped, because a skipped log set looks exactly like a host that had
        no logs.
        """
        from .log_haul import haul_globs  # a haul only: off the startup graph

        target = layout.host_debug_dir(self._log_base(dest), self.id)
        target.mkdir(parents=True, exist_ok=True)
        return await haul_globs(self, self.debug_log_globs, target, who=f"host {self.id}")

    @cli_exposed
    async def get_logs(
        self,
        *,
        product: bool = True,
        debug: bool = True,
        require_product_logs: bool = False,
        dest: "Path | None" = None,
        owner: str | None = None,
    ) -> Result:
        """Conditionally gather product and debug logs (both by default).

        Zero retrieved logs is success; *require_product_logs* turns an empty
        product-log haul into a failure (there is deliberately no debug twin —
        no case was made for one, and symmetry alone does not buy a flag).

        Best-effort across the two halves, like :meth:`uninstall`: a failed
        product haul is recorded and the host-level debug sweep still runs,
        because that sweep is frequently the set that explains the failure.
        The first non-ok result seen is what returns.

        *require_product_logs* when product logs are not gathered is a
        contradiction and is refused up front rather than ignored: the flag
        pair is expressible from the CLI
        (``get-logs --no-product --require-product-logs``), and a requirement
        that is parsed but unenforceable would exit 0 having promised logs
        nobody went looking for.
        """
        if require_product_logs and not product:
            return Result(
                status=Status.Error,
                msg=(
                    "require_product_logs cannot be satisfied when product logs are not "
                    "gathered: the product-log haul it requires is the step being skipped. "
                    "Gather product logs, or drop the requirement."
                ),
            )
        first_failure: Result | None = None

        def note(result: Result) -> None:
            nonlocal first_failure
            if not result.is_ok and first_failure is None:
                first_failure = result

        if product:
            product_dirs: list[Path] = []
            before: set[tuple[str, tuple[str, int, int, int]]] = set()
            if require_product_logs:
                # Snapshot BEFORE the haul: the requirement is about what THIS
                # call retrieved, and a reused dest already holds an earlier
                # haul's files. BEHIND THE FLAG, both halves of it: this is an
                # rglob-and-stat of every owned product's tree, and an ordinary
                # get-logs has nothing to compare it against.
                base = self._log_base(dest)
                product_dirs = [
                    layout.product_logs_dir(base, self.id, p.name)
                    for p in self._owned_products(owner)
                ]
                before = _keyed_log_state(product_dirs)
            note(await self.get_product_logs(dest=dest, owner=owner))
            # A failed haul says WHY nothing arrived; a derived "no logs"
            # verdict would only restate the symptom, so the second walk is
            # skipped once something has already gone wrong.
            if (
                require_product_logs
                and first_failure is None
                and _keyed_log_state(product_dirs) <= before
            ):
                note(
                    Result(
                        status=Status.Error,
                        msg=f"require_product_logs: no product logs retrieved from {self.id}",
                    )
                )
        if debug:
            # NOT gated on the product half: the host's own debug set is often
            # exactly what explains a product haul that failed, and losing it
            # over that failure is the trade this surface exists to refuse.
            note(await self.get_debug_logs(dest=dest))
        return first_failure if first_failure is not None else Result(status=Status.Success)

    ####################
    #  Tools
    ####################

    def _owned_dev_tools(self, owner: str | None) -> "list[DevTool]":
        """Dev tools filtered by owner; ``None`` = all (the pre-owner behavior).

        The twin of :meth:`_owned_products`: both attachment kinds carry the
        same ``owner`` stamp and go through the one filter,
        :func:`otto.host.product._owned_by`. ``None`` is "every tool", not "the
        tools with no owner" — the pre-owner callers (``otto host <id>
        install-tools``, :meth:`cleanup`) are host-global and must stay so.
        """
        from .product import _owned_by

        return _owned_by(self.dev_tools, owner)

    @cli_exposed
    async def install_dev_tools(self, *, owner: str | None = None) -> Result:
        """Stage then install every dev tool (declaration order, first failure wins).

        Each tool is carried through both phases before the next one starts, so
        a tool that stages but cannot install stops the walk rather than
        leaving later tools installed on top of a half-placed prerequisite.
        *owner* narrows the walk to the tools that project attached, exactly as on
        the product verbs: it is what lets one project's actions place its
        own tooling on a shared host without touching a neighbour's.
        """
        for tool in self._owned_dev_tools(owner):
            result = await tool.stage(cast("Host", self))
            if not result.is_ok:
                self._log_outcome(tool.name, "staged", result)
                # Returned whole: a tool's CommandResult carries the retcode
                # and output that the CLI turns into an exit code.
                return result
            result = await tool.install(cast("Host", self))
            self._log_outcome(tool.name, "installed", result)
            if not result.is_ok:
                return result
        return Result(status=Status.Success)

    @cli_exposed(
        help_=(
            "Remove this host's dev tools, best-effort; `--owner PROJECT` limits it to "
            "the tools PROJECT attached."
        )
    )
    async def uninstall_dev_tools(self, *, owner: str | None = None) -> Result:
        """Remove this host's dev tools (best-effort), scoped by *owner*.

        The removal twin of :meth:`install_dev_tools`, and a verb of its own
        rather than a loop inside :meth:`cleanup` for the same reason
        :meth:`remove_toolchain_tools` is one: a caller needs exactly this step
        on its own. The per-project actions tear down with
        ``uninstall(owner=…)`` followed by ``uninstall_dev_tools(owner=…)`` --
        never :meth:`cleanup`, whose third step is the host-global toolchain a
        project must not touch -- and a second copy of the loop over there drifted
        from this one the moment either changed.

        Best-effort, unlike the installation walk: every tool is attempted even
        after one fails, because a tool that refuses to go must not strand the
        rest of the tooling on the host. The first failure is what returns, and
        it is returned WHOLE (see :meth:`cleanup`).
        """
        first_failure: Result | None = None
        for tool in self._owned_dev_tools(owner):
            result = await tool.uninstall(cast("Host", self))
            self._log_outcome(tool.name, "uninstalled", result)
            if not result.is_ok and first_failure is None:
                first_failure = result
        return first_failure if first_failure is not None else Result(status=Status.Success)

    @cli_exposed(
        help_=(
            "Remove the .gcda counters and emptied dirs under each instrumented product's "
            "cov_dir, best-effort; `--owner PROJECT` limits it to PROJECT's products."
        )
    )
    async def remove_coverage_dirs(self, *, owner: str | None = None) -> Result:
        """Remove what coverage placed under each instrumented product's ``cov_dir``.

        Only ``.gcda`` regular files and the directories they leave empty: a
        ``cov_dir`` that holds anything else keeps it, and its parents. One
        batched command per elevation (:func:`~otto.host.cov_sweep.remove_coverage`),
        then a probe that proves what is left. Scoped by *owner* the way
        :meth:`uninstall_dev_tools` is, and for the same reason: one project's
        cleanup never sweeps a neighbour's counters. :meth:`cleanup` runs it
        after :meth:`uninstall`; ``uninstall`` never does — uninstall unloads,
        cleanup removes what otto placed.

        Eligible products are :func:`~otto.host.product.cov_dir_products`':
        the instrumented ones, and none on an embedded board. A host with none
        is sent nothing.
        """
        from .cov_sweep import remove_coverage
        from .product import cov_dir_products

        return await remove_coverage(
            cast("Host", self), cov_dir_products(self, self._owned_products(owner))
        )

    @cli_exposed(
        output_dir=False,
        help_=(
            "Report whether no .gcda counter and no empty dir is left under any instrumented "
            "product's cov_dir; `--owner PROJECT` limits it to PROJECT's products."
        ),
    )
    async def coverage_dirs_clean(self, *, owner: str | None = None) -> bool:
        """Whether no ``.gcda`` counter and no empty directory is left under any ``cov_dir``.

        The matching question to :meth:`remove_coverage_dirs`, over the same
        products: a ``cov_dir`` that is absent, or holds only other files, is
        clean. Asked unelevated first; a root-owned kind's dir is asked again
        under sudo only when that failed. Refuses under a dry run, and raises
        when a probe cannot tell, rather than guess.
        """
        from .cov_sweep import coverage_left
        from .product import cov_dir_products

        left = await coverage_left(
            cast("Host", self), cov_dir_products(self, self._owned_products(owner))
        )
        return not left

    @cli_exposed(
        help_=(
            "Remove the file each product and dev tool staged, by its declared path, then each "
            "declared stage dir that is empty; `--owner PROJECT` limits it to PROJECT's entries."
        )
    )
    async def remove_staged_files(self, *, owner: str | None = None) -> Result:
        """Remove the file each product and dev tool staged, then its declared stage dir if empty.

        Covers the entries :func:`~otto.host.staged_files.staged_entries` names
        (``shell``, a tarball ``docker_image``, ``kmod`` and the kernel-module
        dev tools): ``rm -f`` of ``<stage_dir>/<artifact basename>``, then one
        ``rmdir`` over each DECLARED ``stage_dir`` (never the host's
        ``default_dest_dir`` or the login home), deepest first. The file is
        named by its declaration, not by a record of otto having put it there:
        on a host where the product was never installed, a same-named file in
        that directory is removed too. A directory that is absent, not empty
        or that the session cannot remove is kept and logged, never a failure;
        a file that exists and cannot be removed is an error naming it. One
        command per host (a container's runs as root, as its transfer does);
        nothing is sent for no covered entry, and a dry run declines.

        Scoped by *owner* the way :meth:`uninstall_dev_tools` is.
        :meth:`cleanup` runs it after the dev tools are uninstalled;
        ``uninstall`` never does: uninstall unloads, cleanup removes what otto
        placed.
        """
        from .staged_files import remove_staged

        return await remove_staged(
            cast("Host", self), [*self._owned_products(owner), *self._owned_dev_tools(owner)]
        )

    @cli_exposed(
        output_dir=False,
        help_=(
            "Report whether every file a product or dev tool staged is gone; "
            "`--owner PROJECT` limits it to PROJECT's entries."
        ),
    )
    async def staged_files_absent(self, *, owner: str | None = None) -> bool:
        """Whether every staged file :meth:`remove_staged_files` removes is confirmed absent.

        The matching question, over the same entries and paths, in one command.
        A final symlink counts as present (``rm -f`` removes it, dangling or
        not). Only confirmed absence counts: a path behind an unsearchable
        parent, a probe that did not answer, or a login home that could not be
        discovered raises rather than guess. Refuses under a dry run. It asks
        about files only: an empty declared stage directory does not make a
        host unclean.
        """
        from .staged_files import staged_files_left

        left = await staged_files_left(
            cast("Host", self), [*self._owned_products(owner), *self._owned_dev_tools(owner)]
        )
        return not left

    @cli_exposed
    async def install_toolchain_tools(self) -> Result:
        """Install the toolchain's declared tools (transfer, rename, chown, per tool).

        Default implementation, per tool: ``put`` it with its declared mode,
        then as root ``mv`` it to its declared
        :attr:`~otto.host.toolchain.ToolchainTool.name` if that differs from
        the source basename, and ``chown`` it to its declared user. Every
        declared user is validated as ``put``'s is before anything runs.
        Projects
        whose toolchain installs need more than that override this — that is
        expected, not a failure of the default.

        **The transfer must stay first.** Under ``--dry-run`` ``put`` returns a
        ``NotRun`` decline and this returns it, which is the only reason the
        verb never reaches ``as_user`` — elevation does not decline, it RAISES
        :exc:`~otto.result.CommandNotRunError`
        (:func:`~otto.host.host.refuse_declined_elevation`). Hoisting the
        elevation above the transfer, or out around the loop, turns a clean
        dry-run decline into a traceback. Pinned by
        ``test_install_toolchain_tools_declines_before_elevating_under_dry_run``.
        """
        # Function-local: every host imports this module, and only the
        # toolchain verbs need the quoting module.
        from .shell_quote import path_operand

        # Every declared user first, as put/get do: a bad one never leaves the
        # host with half its tools installed.
        for tool in self.toolchain.tools:
            _validate_user(tool.user)
        for tool in self.toolchain.tools:
            result = await self.put(tool.source, tool.dest, mode=tool.mode)
            if not result.is_ok:
                return result
            # ``put`` lands every file under its SOURCE basename — no transfer
            # backend renames — so a declared name that differs is a rename
            # this verb owes, and nothing can address the tool by that name
            # (chown included) until it is done.
            landed = path_operand(tool.dest / tool.source.name)
            installed = path_operand(tool.dest / tool.name)
            async with self.as_user(user=ROOT_LOGIN):
                if tool.name != tool.source.name:
                    moved = await exec_own(self, f"mv {landed} {installed}")
                    if not moved.is_ok:
                        return moved
                chown = await exec_own(self, f"chown {shlex.quote(tool.user)} {installed}")
                if not chown.is_ok:
                    return chown
        return Result(status=Status.Success)

    @cli_exposed
    async def remove_toolchain_tools(self) -> Result:
        """Remove the toolchain's declared tools from this host (best-effort).

        The removal twin of :meth:`install_toolchain_tools`, and a step of its
        own rather than a loop inside :meth:`cleanup`, because ONE TOOLCHAIN
        SERVES EVERY OWNER on a host: the per-project actions must not
        touch it (a project tearing it down would take its neighbours' tooling
        with it), so the ``otto.project`` orchestrator sweeps it across the
        fleet exactly once at the end of a lab-level cleanup. Both callers ask
        the same method so the path a tool is removed from cannot drift from
        the path it was installed to.

        Every tool is attempted even after one fails -- one immovable artifact
        must not strand the rest -- and the first failure is returned WHOLE,
        for the same reason :meth:`cleanup` reports removals whole: repacking
        one as ``Result(status, msg=result.output)`` reads ``output`` on the
        :class:`~otto.result.NotRunResult` a dry run returns, which raises
        :exc:`~otto.result.CommandNotRunError`.
        """
        first_failure: Result | None = None
        for tc_tool in self.toolchain.tools:
            # dest/name, NOT dest/source.name: install_toolchain_tools renames
            # each tool to its declared name, and that is what is on the host.
            result = await exec_own(self, toolchain_removal_command(tc_tool))
            if not result.is_ok and first_failure is None:
                first_failure = result
        return first_failure if first_failure is not None else Result(status=Status.Success)

    async def toolchain_tools_absent(self) -> bool:
        """Whether none of the toolchain's declared tools is present on this host.

        The matching question to :meth:`remove_toolchain_tools`, extracted for
        the same reason: it is the host-global half of :meth:`is_clean`, and the
        orchestrator asks it across the fleet without re-asking the per-project
        product questions that its own walk already covered.

        ASKS rather than infers -- the probe refuses under a dry run
        (:func:`refuse_declined_fact`) instead of reporting an absence nobody
        looked for. Python-only, unlike its removal twin: ``otto host <id>
        is-clean`` is the CLI-shaped question, and this is one term of it.
        """
        from .shell_quote import path_operand  # function-local: see install_toolchain_tools

        for tc_tool in self.toolchain.tools:
            present = await exec_own(self, f"test -e {path_operand(tc_tool.dest / tc_tool.name)}")
            refuse_declined_fact(present, asked=f"toolchain_tools_absent({tc_tool.name!r})")
            if present.status.is_ok:
                return False
        return True

    @cli_exposed
    async def install_tools(self, *, dev: bool = True, toolchain: bool = False) -> Result:
        """Install tool kinds conditionally, dev on and toolchain off by default.

        The asymmetric defaults are the point: dev tools are small and wanted
        on nearly every run, while toolchain artifacts are large and rarely
        needed, so asking for them is deliberate.
        """
        if dev:
            result = await self.install_dev_tools()
            if not result.is_ok:
                return result
        if toolchain:
            return await self.install_toolchain_tools()
        return Result(status=Status.Success)

    ####################
    #  Power / reboot
    ####################

    def _require_power_control(self) -> "PowerController":
        if self.power_control is None:
            raise ValueError(
                f"Host {self.name!r} has no power_control configured. Set a "
                f"power backend (lab '[power]' table or power_control=) before "
                f"calling power()/reboot(hard=True)."
            )
        return self.power_control

    @cli_exposed(
        help_="Power this host on or off through its power controller; with no state, toggle it."
    )
    async def power(self, state: "Annotated[str | None, Arg()]" = None) -> Result:
        """Power this host ``'on'``/``'off'``, or toggle when *state* is None.

        Toggling reads the controller's :meth:`~otto.host.power.PowerController.status`;
        if the controller can't report state, pass an explicit ``state``. On
        success ``value`` is the commanded :class:`~otto.host.power.PowerState`.

        **Under a dry run this reports the plan and commands nothing** —
        ``Status.NotRun``, ``is_ok`` False. The same hazard as
        :meth:`reboot` ``hard=True`` and for the same reason: the controller is
        a PDU or a hypervisor, not a shell, so no part of the command path's
        dry-run plumbing is in the way of ``await host.power('off')``. The CLI
        stops above this verb at the ``--dry-run`` seam, which makes the live
        surface the LIBRARY layer — an embedder or an in-process caller holding
        an :class:`~otto.context.OttoContext` with ``dry_run=True``.

        THE TOGGLE ARM CANNOT SAY WHICH DIRECTION IT WOULD GO, and says so.
        Deciding requires ``controller.status()``, which is a device read; a
        preview naming ``'off'`` because that is the likely answer would be a
        fabricated measurement dressed as a plan, and the caller would confirm
        a direction otto never established.

        Raises:
            ValueError: no ``power_control`` on this host, or *state* is not
                ``'on'`` / ``'off'`` / ``None``. Both checks read local values
                only, so a dry run raises them from the same lines: previewing
                a power command that cannot be issued would fabricate
                feasibility. The third ``ValueError`` — a toggle against a
                controller that cannot report state — needs the device and is
                therefore reachable only on a real run.
        """
        from .power import PowerState

        def _with_state(result: Result, commanded: PowerState) -> Result:
            value = commanded if result.is_ok else None
            return Result(status=result.status, value=value, msg=result.msg)

        # Both checks hoisted above the dry-run arm so there is ONE authority
        # for each error rather than a preview-side copy that can drift.
        controller = self._require_power_control()
        if state not in ("on", "off", None):
            raise ValueError(f"invalid power state {state!r}; expected 'on', 'off', or None")
        if is_dry_run():
            if state is None:
                return self._dry_run_power_report(
                    "POWER (toggle)",
                    f"would read {type(controller).__name__}'s reported state and command "
                    f"the opposite. Not done: current state not read, no power command "
                    f"issued, direction undetermined",
                )
            return self._dry_run_power_report(
                f"POWER ({state})",
                f"would command power {state} via {type(controller).__name__}. "
                f"Not done: no power command issued",
            )
        if state == "on":
            return _with_state(await controller.on(cast("Host", self)), PowerState.ON)
        if state == "off":
            return _with_state(await controller.off(cast("Host", self)), PowerState.OFF)
        current = await controller.status(cast("Host", self))
        if current is None:
            raise ValueError(
                f"power(toggle) on {self.name!r} needs a controller that "
                f"reports status; pass state='on' or 'off'."
            )
        if current is PowerState.ON:
            return _with_state(await controller.off(cast("Host", self)), PowerState.OFF)
        return _with_state(await controller.on(cast("Host", self)), PowerState.ON)

    async def _soft_reboot(self) -> Result:
        """Issue the in-shell reboot command. Per-family override; default raises."""
        raise NotImplementedError(
            f"soft reboot is not supported on '{self.__class__.__name__}'"
        ) from None

    @cli_exposed
    async def reboot(
        self,
        *,
        hard: bool = False,
        wait: bool = False,
        timeout: Annotated[
            float | None,
            Opt(help="Whole-wait bound in seconds; default: the host's reboot_options.timeout"),
        ] = None,
        down_timeout: Annotated[
            float | None,
            Opt(
                help="Down-phase bound in seconds, 0 skips it; "
                "default: the host's reboot_options.down_timeout"
            ),
        ] = None,
        poll_interval: Annotated[
            float | None,
            Opt(help="Seconds between probes; default: the host's reboot_options.poll_interval"),
        ] = None,
    ) -> Result:
        """Reboot this host.

        ``hard=False`` (default) issues the in-shell reboot command
        (``_soft_reboot``); ``hard=True`` power-cycles via the
        :class:`~otto.host.power.PowerController`. When *wait*, block through
        a two-phase watch: first the host must go DOWN (bounded by the minimum
        of *down_timeout* and *timeout* — a host that never goes down means the
        reboot didn't take), then come back UP (within the remainder of
        *timeout*), probing every *poll_interval* seconds. Each bound left
        ``None`` comes from :attr:`reboot_options` (lab data, then
        ``[host_preferences]``); an explicit one is the final word and goes
        through the same :class:`~otto.host.options.RebootOptions` policy, so
        it raises the same ``ValueError`` a bad lab value does. Pass
        ``down_timeout=0`` to skip the down phase entirely and proceed
        straight to the up wait — the documented opt-out for hosts whose
        reachability probe target survives the reboot (e.g. ``LocalHost``, or
        an embedded target reached through a console server that stays up
        across the reboot). Either phase expiring downgrades the result to
        :attr:`~otto.utils.Status.Failed` with a message naming the phase.
        On a console host a probe that meets a running shell reads as down
        (shutdown and boot output look the same). When the up phase expires,
        the result says the reboot likely did not take, rather than that the
        host did not become reachable, only on this evidence: every up-phase
        probe met a shell at one unchanged prompt, no down-phase probe met
        anything other than a shell (busy, silent, undialable, cut by its
        bound, …), and that prompt is the first down-phase shell prompt (with
        the down phase skipped, at least two up-phase probes at one prompt).
        It quotes what the line last showed, and otto then logs the console
        line out through :meth:`logout` (what ``otto host <id> logout``
        runs) and quotes the reset's outcome; if that logout fails the
        result says so too and keeps the hint to run ``otto host <id>
        logout``. A reset that finds the line already at its login prompt
        fails the reboot still, saying it may have taken late rather than
        that it did not take. Only this verdict logs out: a plain "did not
        become reachable" never types into the line, which may be at an
        ``(initramfs)`` shell or a bootloader prompt.
        Each probe is bounded by :meth:`probe_bound`, so the last one may
        overrun *timeout* by up to that bound; on "did not take" the
        logout runs after *timeout* too, within its own bounds.

        **A host that reports its uptime is judged by it, not only by what the
        probes saw (#2434).** otto notes its own monotonic clock before it
        issues the reboot, hard or soft. A host whose uptime is shorter than
        the time since then has rebooted, whether or not a probe saw it down; a
        longer one means it has not, or not yet. Both are durations, so the
        host's date and time zone do not matter. otto asks at the next probe
        that reaches the host after one that failed without showing it down
        (it may have run through a whole outage), once more when the down
        phase runs out, and when the host is reachable again. A connection
        that only dropped is then no proof: a host still on its old boot when
        *timeout* ends fails the reboot. A family reads its uptime in
        ``_uptime`` (``/proc/uptime`` on unix hosts, ``kernel uptime`` on
        Zephyr); a host that cannot say (a custom one, a container, whose
        ``/proc/uptime`` may be its machine's) goes by the probes alone. The
        last word is ``_confirm_recovered``'s, as for every host. A question
        may overrun its phase by :meth:`probe_bound` and the closing of its
        connections.

        **Under a dry run this reports the plan and does nothing at all** —
        ``Status.NotRun``, ``is_ok`` False. THE HARD ARM IS WHY THE ARM IS AT
        THE TOP: it calls the power controller, which drives a PDU or a
        hypervisor rather than a host command, so none of the dry-run plumbing
        in the command path is anywhere near it and ``otto -n … reboot --hard``
        cycled a real machine. Three more consequences ride on the same guard,
        each of them a real side effect of a run that was supposed to have
        none: ``_soft_reboot`` discards the declined ``run("reboot")`` and
        answers Success, so ``rebuild_connections()`` below tore down every
        cached transport for a host that is still up; and both wait phases dial
        for real (``is_reachable``'s fresh and live probes, and the uptime
        question), burning the whole down/up deadline against a live host.
        Returning early is the contract's third honest behaviour — never run
        the logic — and it is the only one available, because there is no
        measurement here to decline: the harms are the ACTIONS.

        **The arm is a SECOND guard, not the only one, and deliberately so.**
        This verb keeps the CLI's ``--dry-run`` seam default, so
        ``otto -n host <id> reboot`` never reaches this body at all — every
        other verb with a richer preview than the seam's block opts in with
        ``dry_run_preview=True``, and this one does not. The stakes are
        asymmetric in a way no other verb's are: a regressed transfer preview
        mutates a file, a regressed reboot arm power-cycles hardware, on the
        one flag that means "I am not sure". The two guards are genuinely
        independent — the seam reads the typed root options
        (``dry_run_requested``) while this arm reads the active context
        (``is_dry_run``) — so a context-plumbing regression takes out one and
        not the other. The rule: opt in whenever the preview is richer, EXCEPT
        for verbs that touch power.

        Raises:
            ValueError: ``hard=True`` on a host with no ``power_control``. A
                dry run raises it too, from the same line: the check reaches no
                device, and previewing a power cycle that cannot happen would
                fabricate feasibility.
        """
        opts = replace(
            self.reboot_options,
            **{
                name: value
                for name, value in (
                    ("timeout", timeout),
                    ("down_timeout", down_timeout),
                    ("poll_interval", poll_interval),
                )
                if value is not None
            },
        )
        if is_dry_run():
            if hard:
                # Asked even though nothing will be cycled: it names the
                # controller in the preview, and a host with no power backend
                # must fail here exactly as it would have for real.
                controller = self._require_power_control()
                would = f"would power-cycle via {type(controller).__name__}"
                not_done = "no power cycle issued"
            else:
                would = "would issue the in-shell reboot command"
                not_done = "no reboot command issued"
            if not wait:
                waiting = "no wait"
            elif opts.down_timeout > 0:
                waiting = (
                    f"then wait up to {min(opts.down_timeout, opts.timeout)}s for it to go down "
                    f"and {opts.timeout}s in total for it to come back, polling every "
                    f"{opts.poll_interval}s"
                )
            else:
                waiting = (
                    f"then wait up to {opts.timeout}s for it to come back (down phase "
                    f"skipped), polling every {opts.poll_interval}s"
                )
            return self._dry_run_power_report(
                f"REBOOT ({'hard' if hard else 'soft'})",
                f"{would}, {waiting}. Not done: {not_done}, host not probed, "
                f"cached transports kept",
            )
        # Before the reboot is issued, so the time it takes to issue counts: a host
        # that rebooted has been up for less than the time since this instant.
        sent = asyncio.get_running_loop().time()
        if hard:
            result = await self._require_power_control().cycle(cast("Host", self))
        else:
            result = await self._soft_reboot()
        # The just-issued reboot kills every cached transport, but the caches
        # don't know it: ConnectionManager.ssh() returns a cached connection
        # object without an aliveness check, so any reachability probe below
        # would read the dead cache and vacuously succeed. Drop the stale
        # per-connection state now — probes must dial fresh. Gated on
        # result.is_ok: rebuilding after a reboot that was never actually
        # issued (e.g. a hard reboot whose power-off leg failed) would orphan
        # live transports instead of dead ones. Residual: a soft reboot that
        # silently did not take (e.g. sudo denied inside the issued command)
        # still drops live transports here — unavoidable at issue time,
        # because the disconnect race makes the command's own result
        # untrustworthy.
        if result.is_ok:
            self.rebuild_connections()
        if result.is_ok and wait:
            # Whether the host is back is asked as the login, in an as_user() block too.
            from ..lifecycle import own_work  # off the startup graph

            return await own_work(self._wait_for_reboot(result, opts, _RebootClock(sent)))
        return result

    async def _wait_for_reboot(
        self, result: Result, opts: RebootOptions, clock: _RebootClock
    ) -> Result:
        """Run :meth:`reboot`'s waits after the reboot was issued; *result* is what it answered."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + opts.timeout
        down_bound = min(opts.down_timeout, opts.timeout)
        went: _DownWait | None = None
        if opts.down_timeout > 0:
            went = await self._wait_until_down(down_bound, interval=opts.poll_interval, clock=clock)
            if not went.down:
                return Result(status=Status.Failed, msg=self._never_went_down(went, down_bound))
        remaining = max(0.0, deadline - loop.time())
        up = await self._wait_until_up(remaining, interval=opts.poll_interval)
        if not up.reached:
            seen = _shell_never_left(went, up)
            if seen is not None:
                return Result(
                    status=Status.Failed,
                    msg=await self._log_out_line_left_at_shell(
                        f"was still at a logged-in shell {opts.timeout}s after the reboot "
                        f"(last seen: {seen})"
                    ),
                )
            return Result(
                status=Status.Failed,
                msg=(f"{self.name!r} did not become reachable within {opts.timeout}s after reboot"),
            )
        if went is None or not went.rebooted:
            verdict = await self._poll_uptime(clock, deadline, opts.poll_interval)
            if verdict == "not yet":
                return Result(
                    status=Status.Failed,
                    msg=self._reboot_did_not_take(
                        f"is reachable, but its uptime shows that it had not rebooted "
                        f"{opts.timeout}s after the reboot"
                    ),
                )
            if verdict == "no answer":
                return Result(status=Status.Failed, msg=self._shell_never_answered(opts.timeout))
        if not await self._confirm_recovered(deadline, opts.poll_interval):
            return Result(status=Status.Failed, msg=self._shell_never_answered(opts.timeout))
        return result

    def _shell_never_answered(self, timeout: float) -> str:
        """Word the failure of a reboot whose host came back without a working shell."""
        return (
            f"{self.name!r} accepts connections but its shell never answered "
            f"within {timeout}s of the reboot — likely still booting"
        )

    async def _log_out_line_left_at_shell(self, what: str) -> str:
        """Log out the console line a reboot that did not take left at a shell; word the failure.

        Called only on the "did not take" verdict: every probe met one
        unchanged shell, so the line is at the shell the reboot was typed
        into. The ambiguous ending ("did not become reachable") never comes
        here: that line may be at boot output, an ``(initramfs)`` shell or a
        bootloader prompt, where a Ctrl-D does harm. The logout is
        :meth:`logout`, the path ``otto host <id> logout`` takes; it closes
        this host's (rebuilt) connections and dials its own client.

        *what* says what the wait saw. The message quotes the reset's own
        outcome. A reset that found the line already at its login prompt
        means the device got there after the last probe, so the reboot may
        have taken late, and the message says that instead of "did not
        take". A failed logout is logged and worded into the message,
        keeping the manual hint; it never replaces the reboot's verdict.
        """
        try:
            reset = await self.logout()
        except Exception as exc:  # the reboot's verdict must survive any logout failure
            logger.warning(
                "%s: could not log the console line out after the reboot", self.name, exc_info=True
            )
            return self._logout_failed(what, str(exc) or type(exc).__name__)
        if not reset.is_ok:
            why = reset.msg or str(reset.status)
            logger.warning(
                "%s: could not log the console line out after the reboot: %s", self.name, why
            )
            return self._logout_failed(what, why)
        if isinstance(reset, _ConsoleReset) and reset.already_at_login:
            return self._reboot_verdict(
                f"{what}, but the console line was already back at its login prompt when "
                f"otto went to log it out ({reset.value})",
                "may have taken late",
            )
        return self._reboot_did_not_take(
            what, f"; otto logged the console line out ({reset.value})"
        )

    def _logout_failed(self, what: str, why: str) -> str:
        """Word "did not take" when the logout after it failed: why, and the manual hint."""
        return self._reboot_did_not_take(
            what,
            f"; otto could not log the console line out ({why}); "
            f"run `otto host {self.id} logout` to log it out",
        )

    def _never_went_down(self, went: _DownWait, down_bound: float) -> str:
        """Word a down phase that ended without seeing the host go down.

        When every poll failed at the jump, the polls learned nothing about
        the host, so the message names the jump and leaves the outcome open;
        otherwise the reboot likely did not take.
        """
        jump = self._probe_jump()
        if went.only_at_jump and jump is not None:
            return self._reboot_outcome_unknown(
                f"could not be probed within {down_bound}s of the reboot: every poll failed "
                f"at its jump host {jump!r} (or a hop before it)"
            )
        return self._reboot_did_not_take(f"never went down within {down_bound}s of the reboot")

    def _reboot_outcome_unknown(self, what: str) -> str:
        """Word the failure of a reboot whose wait could not tell whether it happened."""
        return self._reboot_verdict(what, "outcome is unknown")

    def _reboot_did_not_take(self, what: str, hint: str = "") -> str:
        """Word the failure of a reboot whose wait shows it never happened.

        *what* says what the wait saw (``"never went down within 60s of the
        reboot"``); *hint* is what the user can do about it, if anything.
        """
        return self._reboot_verdict(what, "likely did not take", hint)

    def _reboot_verdict(self, what: str, verdict: str, hint: str = "") -> str:
        """Frame a reboot wait's verdict; every reboot verdict message is built here.

        The shape is ``'<name>' <what> — the reboot <verdict><hint>``.
        """
        return f"{self.name!r} {what} — the reboot {verdict}{hint}"

    def probe_bound(self, *, timeout: float = PROBE_TIMEOUT_S) -> float:
        """Bound one reachability probe: *timeout*, or longer where the term needs it.

        :meth:`is_reachable` treats its ``timeout`` as a hard bound, so a
        caller that wants the term's own answer asks here; ``reboot``'s waits
        and ``--dry-run --probe`` do. The default is *timeout* unchanged; a
        remote host on the ``console`` term lifts it to that term's connect
        allowance (a console names a running shell or a silent line only after
        a full ``login_timeout``).
        """
        return timeout

    async def _probe_up(self, timeout: float) -> _ProbeAnswer:
        """One up-phase probe bounded by *timeout*; the default asks :meth:`is_reachable`.

        A family whose probe can meet a console at a running shell overrides
        it to say so.
        """
        return _ProbeAnswer(reached=await self.is_reachable(timeout=timeout))

    def _probe_jump(self) -> str | None:
        """Return the host ID of the jump this host's probes go through; ``None`` by default."""
        return None

    async def _probe_down(self, timeout: float) -> _ProbeAnswer:
        """One fresh down-phase probe bounded by *timeout*; the default asks :meth:`is_reachable`.

        A family whose probe can tell a dropped line from a shell, or a host
        that answered too slowly from one that is down, overrides it.
        """
        return _ProbeAnswer(reached=await self.is_reachable(timeout=timeout, fresh=True))

    @cli_exposed(
        help_=(
            "Power this host off from its own shell. Only unix hosts support it; "
            "on any other kind of host it reports an error."
        )
    )
    async def shutdown(self) -> Result:
        """Power this host off from its own shell (distinct from external ``power('off')``).

        Per-family override; default raises.
        """
        raise NotImplementedError(
            f"shutdown is not supported on '{self.__class__.__name__}'"
        ) from None

    async def is_reachable(self, *, timeout: float = PROBE_TIMEOUT_S, fresh: bool = False) -> bool:
        """Whether this host answers a lightweight connection probe.

        With *fresh* the probe dials through a throwaway connection and never
        trusts a cached one. Per-family override; default raises (no generic probe).
        """
        raise NotImplementedError(
            f"is_reachable is not supported on '{self.__class__.__name__}'"
        ) from None

    async def wait_until_up(self, timeout: float, *, interval: float = 2.0) -> bool:
        """Poll a reachability probe until reachable or *timeout*. Returns success.

        Each probe is bounded by :meth:`probe_bound`, and the last one may run
        past *timeout* by up to that bound.
        """
        return (await self._wait_until_up(timeout, interval=interval)).reached

    async def _wait_until_up(self, timeout: float, *, interval: float) -> _UpWait:
        """:meth:`wait_until_up`, also saying whether every probe met a console at a shell."""
        # probe_first (the wait_for default, kept deliberately): an exhausted
        # budget still probes once, so reboot()'s up-wait cannot fail a host
        # that IS up just because the down phase consumed the whole budget —
        # at the cost of one probe bound past the deadline in the worst case.
        answers: list[_ProbeAnswer] = []

        async def reachable() -> bool:
            answer = await self._probe_up(self.probe_bound())
            answers.append(answer)
            return answer.reached

        try:
            await wait_for_async(
                reachable,
                timeout,
                interval=interval,
                on_timeout=f"{self.name!r} not reachable within {timeout}s",
            )
        except WaitTimeoutError:
            return _UpWait(
                reached=False,
                always_at_shell=bool(answers) and all(a.shell_seen is not None for a in answers),
                last=answers[-1] if answers else None,
                prompts=frozenset(a.shell_prompt for a in answers if a.shell_prompt is not None),
                probes=len(answers),
            )
        return _UpWait(reached=True, always_at_shell=False, last=answers[-1])

    async def wait_until_down(self, timeout: float, *, interval: float = 2.0) -> bool:
        """Poll a fresh probe until it shows the host down, or *timeout*.

        Every poll dials anew, as :meth:`is_reachable` with ``fresh=True``
        does: during a slow shutdown the first probe can still log in, and a
        cached transport would then read the host as up long after it went
        down (#435). A poll shows the host down only when it failed without
        reaching the host's own transport: one that reached it and then ran
        out of its bound is a host still shutting down, and one that failed
        at the jump learned nothing about the host (#1220).
        """
        return (await self._wait_until_down(timeout, interval=interval)).down

    async def _wait_until_down(
        self, timeout: float, *, interval: float, clock: _RebootClock | None = None
    ) -> _DownWait:
        """:meth:`wait_until_down`, also saying what the probes saw of the line.

        With *clock*, a reboot's, the host's uptime is asked where a probe
        cannot tell (#2434). A probe that fails without
        counting as down may have run through the whole outage of a host that
        is back within its bound, so the next probe that reaches the host
        asks (:meth:`_ask_uptime`). A wait that runs out asks once more, unless
        its last probe asked: the outage may have fallen between two probes. A
        host whose uptime shows the reboot ends the wait with
        :attr:`_DownWait.rebooted`.
        """
        answers: list[_ProbeAnswer] = []
        doubt = False  # a probe failed without counting as down since the last clear answer
        asked = False  # whether the last probe asked
        rebooted = False

        async def ask() -> bool:
            nonlocal doubt, asked, rebooted
            if clock is None or clock.can_say is False:
                return False
            asked = True
            verdict = await self._ask_uptime(clock, self.probe_bound())
            if verdict == "rebooted" or clock.can_say is False:
                # Not kept for the next probe: it may be the old boot's (#435),
                # and a probe of a single-client console cuts its client off.
                await self._drop_connections()
            doubt = verdict == "no answer"
            rebooted = verdict == "rebooted"
            return rebooted

        async def gone() -> bool:
            nonlocal doubt, asked
            asked = False
            answer = await self._probe_down(self.probe_bound())
            answers.append(answer)
            if answer.went_down:
                return True
            if not answer.reached:
                doubt = True
                return False
            return doubt and await ask()

        # probe_first kept for the same edge-of-budget reason as wait_until_up.
        try:
            await wait_for_async(
                gone,
                timeout,
                interval=interval,
                on_timeout=f"{self.name!r} still reachable after {timeout}s",
            )
            down = True
        except WaitTimeoutError:
            down = not asked and await ask()
        prompts = [a.shell_prompt for a in answers if a.shell_prompt is not None]
        return _DownWait(
            down=down,
            line_dropped=any(a.line_dropped for a in answers),
            first_shell_prompt=prompts[0] if prompts else None,
            only_at_jump=bool(answers) and all(a.at_jump for a in answers),
            rebooted=rebooted,
        )

    async def _uptime(self) -> float | None:
        """Return the seconds since this host booted; ``None`` where it cannot say (default).

        How a family reads its uptime, as it already says how it reboots
        (:meth:`_soft_reboot`): the question goes through :func:`exec_own` on
        the host's own connections. Three outcomes stay apart. A number is
        the uptime. ``None`` is a command that ran to its end and gave no
        uptime to go by (a container's machine has its own). A question that
        did not run to its end (a timeout, a dropped connection) *raises*:
        that is no answer yet, and never ``None``. A host that returns
        ``None`` once is not asked again in that wait.
        """
        return None

    def _reports_uptime(self) -> bool:
        """Whether this host's family reads an uptime: :meth:`_uptime` is not the default."""
        return getattr(self._uptime, "__func__", None) is not BaseHost._uptime

    async def _uptime_output(self, command: str) -> str:
        """Run *command*, which prints the uptime, and return its output; raise if it did not end.

        The one place a family's question is typed and judged: an error
        result is not an exception, and its output is otto's text, so a
        command that did not run to its end raises (no answer yet) instead of
        being read.
        """
        from .exit_status import ran_to_its_end  # lazy: only a reboot wait asks

        result = await exec_own(self, command, timeout=PROBE_TIMEOUT_S, log=LogMode.QUIET)
        if not ran_to_its_end(result):
            raise ConnectionError(f"{self.name}: {command!r} did not run to its end")
        return result.output

    async def _ask_uptime(self, clock: _RebootClock, bound: float) -> _UptimeVerdict:
        """Ask the host's uptime within *bound* seconds, dial included, and judge it by *clock*.

        After a long uptime, or none, the connections are closed (sessions
        first, then transports and hops) and rebuilt: they are the old boot's
        (#435), or dead.
        """
        if clock.can_say is False or not self._reports_uptime():
            return "cannot say"
        loop = asyncio.get_running_loop()

        verdict: _UptimeVerdict = "no answer"
        try:
            uptime = await result_within(self._uptime(), bound)
            verdict = clock.judge(uptime, loop.time())
        except asyncio.CancelledError as exc:
            from ..lifecycle import compensate, held_cancellation  # only an interrupt needs it

            await compensate(
                self._drop_connections(),
                what=f"{self.name}: dropping the connections of an uptime question",
                held=held_cancellation(exc),
            )
            raise
        except Exception as exc:  # noqa: BLE001 — a failed question is no answer yet, whatever failed
            logger.debug("%s: the uptime was not read: %r", self.name, exc)
        if verdict in ("not yet", "no answer"):
            await self._drop_connections()
        return verdict

    def _teardown_bound(self) -> float:
        """Return the seconds a reboot wait gives a close of this host's connections."""
        return _FRESH_CLOSE_S

    async def _drop_connections(self) -> None:
        """Close this host's sessions, then its transports and hops, bounded, and rebuild them.

        Rebuilding alone leaves pooled telnet clients and shells behind. A
        close that fails or runs out is logged; the rebuild always follows,
        also when the caller is cancelled.
        """
        try:
            await result_within(self._close(), self._teardown_bound())
        except Exception as exc:  # noqa: BLE001 — teardown after a question must never raise out
            logger.debug("%s: closing after an uptime question did not finish: %r", self.name, exc)
        finally:
            self.rebuild_connections()

    async def _poll_uptime(
        self, clock: _RebootClock, deadline: float, poll_interval: float
    ) -> _UptimeVerdict:
        """Ask the uptime of a host that is reachable again until it settles, or *deadline*.

        Returns the last verdict. A question may take all the time that is
        left, not only a probe's bound: a host can be slow to log in while it
        boots, and would start anew at every question.
        """
        loop = asyncio.get_running_loop()
        last: _UptimeVerdict = "no answer"

        async def settled() -> bool:
            nonlocal last
            last = await self._ask_uptime(clock, max(self.probe_bound(), deadline - loop.time()))
            return last in ("rebooted", "cannot say")

        with suppress(WaitTimeoutError):
            await wait_for_async(
                settled,
                max(0.0, deadline - loop.time()),
                interval=poll_interval,
                on_timeout=f"{self.name!r} did not show a reboot by its uptime before the deadline",
            )
        return last

    async def _confirm_recovered(
        self,
        _deadline: float,
        _poll_interval: float,
        /,
    ) -> bool:
        """Post-reboot recovery gate: is the host USABLE, not merely reachable.

        The default accepts reachability as recovery — the right call for
        families with no stronger probe (an RTOS shell has no ``true``).
        :class:`~otto.host.unix_host.UnixHost` overrides this with a real
        command round-trip: early-boot sshd can accept a TCP connection and
        then stall, so "accepts a connection" must never be the recovery
        criterion where a shell probe exists. *deadline* is an asyncio
        loop-clock instant (``loop.time()`` scale), not a duration.
        """
        return True

    ####################
    #  Logging
    ####################

    # TODO: Dynamically size the preamble to be max(len(h.name) for h in all_hosts()) + 2 (1 space on each side)  # noqa: E501 — TODO comment
    def _log_command(
        self,
        command: str,
        mode: LogMode = LogMode.NORMAL,
        level: int = INFO,
        *,
        session: str = "",
    ) -> None:
        """Log *command* as this host's echo line, in bold.

        *command* is literal text -- a command line, a dry-run banner, a hook's
        outcome -- and reaches every sink with its brackets kept (see
        :func:`~otto.logger.relay.log_relayed`). *session* is the name of the
        user-named session that typed it: the line then starts
        ``@<host>/<session>`` (:func:`~otto.logger.relay.host_log_label`).
        """
        if mode is LogMode.NEVER:
            return
        from rich.markup import escape

        from ..logger.relay import host_command_prefix, host_log_label, log_relayed

        log_relayed(
            logger,
            level,
            f"[bold]{host_command_prefix(escape(host_log_label(self.name, session)))}",
            command,
            extra={"host": self, "log_mode": _quieted(self, mode)},
        )

    def _log_outcome(self, name: str, done: str, result: Result) -> None:
        """Say what became of one product or tool: *done* on success, else why not.

        Skipped is a pass and names its reason at INFO; any other non-ok status
        is a WARNING naming the status. A dry run's decline (``NotRun``) adds no
        line: the preview owns that surface and says it in its own words.
        """
        if result.status is Status.NotRun:
            return
        # Hook and library text is free-form; `_log_command` takes it literally,
        # so a "[sudo]" prompt survives and a stray "[/x]" cannot raise.
        # A ``run``'s Results name their first failure in ``msg`` (``Results.collect``).
        reason = result.msg
        detail = f" — {reason}" if reason else ""
        if result.status is Status.Success:
            self._log_command(f"{name}: {done}")
        elif result.status is Status.Skipped:
            self._log_command(f"{name}: skipped{detail}")
        else:
            self._log_command(f"{name}: {result.status.name.lower()}{detail}", level=WARNING)

    def _log_output(
        self,
        output: str,
        mode: LogMode = LogMode.NORMAL,
        *,
        session: str = "",
    ) -> None:
        """Log *output* one yellow line per device line, each with its brackets kept.

        *session* is the name of the user-named session that printed it, as
        for ``_log_command``.
        """
        if mode is LogMode.NEVER:
            return
        from ..logger.relay import log_relayed

        log_relayed(
            logger,
            INFO,
            output_log_prefix(self.name, session=session),
            output,
            extra={"host": self, "log_mode": _quieted(self, mode)},
            per_line=True,
        )


def runs_stock(host: object, verb: str) -> "TypeGuard[BaseHost]":
    """Whether *host* is an otto host whose method *verb* is otto's own: the one stock test.

    *verb* names any :class:`BaseHost` method (``run``, ``exec``, a dispatch
    step such as ``install``). The method *host* would call is read off the
    instance, so a subclass override and an instance attribute that replaces
    the method both count as replaced.

    A private entry that runs a command as a verb does (``_exec_own``, a
    container's delegated exec, a netcat listener's spawned exec) is offered
    only when this holds: a structural stand-in has no such entry, and a
    project override of the verb (one that refuses, audits or redirects
    commands) would be bypassed by it. Either keeps the host's public verb.
    """
    return isinstance(host, BaseHost) and getattr(
        getattr(host, verb, None), "__func__", None
    ) is getattr(BaseHost, verb)


def runs_stock_exec(host: object) -> "TypeGuard[BaseHost]":
    """Whether *host* is an otto host whose public ``exec`` is otto's own (:func:`runs_stock`)."""
    return runs_stock(host, "exec")


class ExecOwnOptions(TypedDict, total=False):
    """The keywords :func:`exec_own` forwards; each is :meth:`BaseHost.exec`'s."""

    timeout: float
    log: LogMode
    expects: "Expect | list[Expect] | None"
    sudo: bool
    user: str | None
    parse: Any


class RunOwnOptions(TypedDict, total=False):
    """The keywords :func:`run_own` forwards; each is :meth:`BaseHost.run`'s."""

    timeout: float
    log: LogMode
    expects: "Expect | list[Expect] | None"
    sudo: bool
    user: str | None
    terminal: bool | None
    parse: Any


async def _own_call(
    host: object, verb: Literal["run", "exec"], cmds: object, options: "Mapping[str, Any]"
) -> Any:
    """Send *cmds*, otto's own, to *host*'s *verb*: the one place that decides own or not.

    An ``exec`` on a host whose ``exec`` is otto's own (:func:`runs_stock`)
    takes the private entry, ``_exec_own``, which also leaves the mode to
    what the call needs. Every other call is the public *verb*, with
    ``_own=True`` only where that method takes the keyword: otto's own
    ``run`` does, so a stock host's ``run`` is marked through it; an override
    that declares ``_own`` has opted in; and one that does not (or a
    structural stand-in) gets exactly the caller's keywords. Only the
    keywords in *options* are forwarded, so each default stays the callee's.
    """
    if verb == "exec" and runs_stock(host, "exec"):
        return await host._exec_own(cast("str | ShellCommand", cmds), **options)  # noqa: SLF001 — the private entry this function owns
    public = getattr(host, verb)
    own = {"_own": True} if _takes_own(public) else {}
    return await public(cmds, **options, **own)


async def exec_own(
    host: object, cmd: "str | ShellCommand", **options: Unpack[ExecOwnOptions]
) -> CommandResult:
    """Run *cmd*, a command otto wrote, on *host*: ``_own_call`` for ``exec``.

    On a host whose ``exec`` is otto's own (:func:`runs_stock`) it takes the
    private entry, which leaves the mode to what the call needs (no terminal
    where it needs none) and types the command inside the frame's
    own-command wrapper. On any other host it is that host's public
    ``exec``, whose unset ``terminal`` is a terminal where the host offers
    one, with ``_own=True`` where that ``exec`` takes it. Either way only the
    keywords the caller passed are forwarded, so each default stays the
    callee's.
    """
    return await _own_call(host, "exec", cmd, options)


async def run_own(
    host: object,
    cmds: "str | ShellCommand | Sequence[str | ShellCommand]",
    **options: Unpack[RunOwnOptions],
) -> Results:
    """Run *cmds*, commands otto wrote, on *host*: ``_own_call`` for ``run``.

    What :func:`exec_own` is for ``exec``: it is *host*'s public ``run``,
    with ``_own=True`` where that ``run`` takes it, as otto's own does, so
    each command is typed inside the frame's own-command wrapper. An
    override without the keyword gets the caller's keywords only. Either way
    only the keywords the caller passed are forwarded.
    """
    return await _own_call(host, "run", cmds, options)


def run_turn(host: object) -> "AbstractAsyncContextManager[None]":
    """Hold the turn a ``run`` on *host* types in, for a caller that first reads who the session is.

    Another task may switch the session's user until the turn is ours, so what depends on that
    user (whether a root command needs ``sudo``) is read inside it. The ``run`` in the block
    enters the same turn. Nothing for a stand-in, which carries no turn of otto's.
    """
    if not isinstance(host, BaseHost):
        return nullcontext()
    return host._host_entry("run", default_session=True)  # noqa: SLF001 — run's own entry


def own_exec_needs_shell(host: object) -> bool:
    """Return the ``needs_shell`` a command otto wrote has on *host*, for want of a choice.

    A command with no prompt and no elevation, sent by :func:`exec_own`: it
    takes the private entry where :func:`runs_stock_exec` holds, and reaches
    the public ``exec`` with *terminal* unset anywhere else. What each entry
    makes of that is ``_exec_needs_shell``'s.
    """
    return _exec_needs_shell(
        for_itself=False, terminal=None, terminal_by_need=runs_stock_exec(host)
    )


def output_log_prefix(name: str, *, session: str = "") -> str:
    """Return the markup every output record of the host named *name* starts with.

    With *session*, the markup of the output records of the session the user
    named so (``@<host>/<session> > |``,
    :func:`~otto.logger.relay.host_log_label`). One output line follows it,
    escaped as :func:`~otto.logger.relay.log_relayed` escapes relayed text. A
    reader of the host log that needs to tell one writer's output from its
    command lines strips this, and nothing else: the host's own records with
    no *session*, a named session's with its name.
    """
    from rich.markup import escape

    from ..logger.relay import host_log_label, host_output_prefix

    return f"[yellow]{host_output_prefix(escape(host_log_label(name, session)))}"


@final
class _HostFilter(Filter):
    """Console-side suppress filter: drops a host record whose ``log_mode`` is QUIET or NEVER.

    Attached to the console + ``console.log`` handlers only —
    ``verbose.log`` keeps the records (see ``management``).

    Whether a record is quiet is decided where it is logged, in the emitting
    task: ``BaseHost._log_command`` and ``BaseHost._log_output`` stamp
    ``log_mode`` with the host's mode, the command's mode, the run policy's
    ``log_command_output`` and any :class:`SuppressCommandOutput` folded in
    (see ``_quieted``). Once the file sinks are up this filter runs on the
    logging listener's thread, where the run's context variables (the policy,
    the suppressions) are not set, so it reads only the record.
    """

    @override
    def filter(self, record: LogRecord) -> bool:
        host: Host | None = getattr(record, "host", None)
        # Non-command records (no host tag) — e.g. warnings/errors — always pass.
        if host is None:
            return True
        mode: LogMode = getattr(record, "log_mode", LogMode.NORMAL)  # ty: ignore[unsound-assignment] — dynamic LogRecord attr; getattr over stdlib records has no typed spelling
        return mode is LogMode.NORMAL  # QUIET or NEVER → not on the console side


_EVERY_HOST = "every host"
"""The entry a ``SuppressCommandOutput()`` with no host puts in ``_SUPPRESSED_HOSTS``."""

_SUPPRESSED_HOSTS: ContextVar[frozenset[int | str]] = ContextVar(
    "otto_suppressed_hosts", default=frozenset()
)
"""What :class:`SuppressCommandOutput` quiets in this task: hosts by ``id``, or ``_EVERY_HOST``.

The one suppression mechanism, per host and global alike. A context
variable, not the host's own ``log`` nor the run policy: a host is shared by
every task that uses it (a container's commands run through its parent), and
the policy by the whole run, so a suppression written on either would quiet
them all and restore out of order. Each task, and every task it spawns, sees
only the suppressions it entered. A spawned task copies the variable when it
is created, so one spawned inside a suppression stays quiet for its whole
life, even after the block that spawned it has ended."""


def _is_suppressed(host: object | None) -> bool:
    """Whether this task logs no command output for *host* (for every host when ``None``).

    The one decision: the run policy turned command output off, or this task
    entered a :class:`SuppressCommandOutput` for *host* or for every host. It
    reads context variables, so it is only right in the emitting task, never
    on the logging listener's thread.
    """
    from ..invocation import current_policy

    if not current_policy().log_command_output:
        return True
    suppressed = _SUPPRESSED_HOSTS.get()
    return _EVERY_HOST in suppressed or (host is not None and id(host) in suppressed)


def _quieted(host: object, mode: LogMode) -> LogMode:
    """*mode*, made at least QUIET when this task logs no command output for *host*."""
    return effective_mode(mode, LogMode.QUIET) if _is_suppressed(host) else mode


# TODO: Consider a way to make commands and their output log no matter what if the log level were debug.  # noqa: E501 — TODO comment
@final
@dataclass(kw_only=True)
class SuppressCommandOutput:
    """Suppress command/output logging for one host or globally.

    The per-host form quiets *host*'s commands in the running task and the
    tasks it spawns, and nowhere else: a sibling task's commands on the same
    host log as usual, and the host's own ``log`` is never touched. It is
    held in a context variable (``_SUPPRESSED_HOSTS``) that enter sets and
    exit resets by token, so nesting is safe and suppressions that overlap
    in different tasks are race-free: none can restore another's state.

    The no-host (global) form quiets every host's commands the same way, in
    the same variable: the run policy's ``log_command_output`` is never
    written, so two global suppressions that overlap cannot strand it off.
    """

    host: "Host | None" = None
    """Host object to suppress. If not provided, all host output is affected."""

    def __enter__(self) -> None:
        entry = _EVERY_HOST if self.host is None else id(self.host)
        self._token = _SUPPRESSED_HOSTS.set(_SUPPRESSED_HOSTS.get() | {entry})

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        _SUPPRESSED_HOSTS.reset(self._token)
