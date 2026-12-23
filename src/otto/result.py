"""Unified result family for host verbs.

Every ``@cli_exposed`` host verb returns a member of this family (except
``login()``, which returns ``None``): scalar verbs return :class:`Result`
or :class:`CommandResult`; ``run()`` returns :class:`Results`. The CLI derives
its exit code from :attr:`Result.exit_code`.

>>> from otto.utils import Status
>>> r = Result(status=Status.Success, msg="")
>>> r.is_ok, r.exit_code
(True, 0)
>>> cr = CommandResult(status=Status.Failed, output="", command="false", retcode=1)
>>> cr.exit_code
1
>>> res = Results.collect(items=[cr])
>>> res.only.command, res.exit_code, bool(res)
('false', 1, False)
"""

import dataclasses
import warnings
from collections.abc import Awaitable, Iterator, Sequence
from dataclasses import FrozenInstanceError, dataclass, field
from typing import Any, ClassVar, Generic, Protocol, overload, runtime_checkable

from typing_extensions import Never, Self, TypeVar, deprecated, final, override

from otto.errors import OttoError
from otto.utils import Status, ellipsize

__all__ = [
    "CliReport",
    "CommandNotRunError",
    "CommandResult",
    "HostCommandError",
    "NotRunResult",
    "Result",
    "Results",
    "ShellResult",
]


@runtime_checkable
class CliReport(Protocol):
    """A verb's return value whose text is its complete command-line report.

    A leaf command or host verb that returns one of these has the CLI print
    exactly the text ``__otto_cli_report__()`` returns, as plain text (no Rich markup,
    no pretty-printing), exit 0. Implement it as ``return str(self)`` so a
    library caller who prints the value sees the same words. Any other plain
    value keeps the default rendering.
    """

    def __otto_cli_report__(self) -> str:
        """Return the text the CLI prints for this value."""
        ...


class HostCommandError(OttoError, RuntimeError):
    """The command ran on the host and reported failure.

    The host was reachable and answered; the answer was a non-ok status (or
    output the caller cannot use).
    """


class CommandNotRunError(OttoError, RuntimeError):
    """A dry-run synthetic result's output was read as if it were data.

    Defined here rather than in ``otto.host.errors``, where its peer
    ``HostUnreachableError`` lives, because the only things that raise it
    are ``NotRunResult``'s reads in this module -- and
    ``otto.host.errors`` imports ``CommandResult`` from here, so reaching the
    other way is a circular import at runtime AND a layering inversion tach
    rejects (``otto.host`` depends on ``otto.result``, never the reverse).
    Import it from ``otto.result``.
    """

    def __init__(self, command: str, *, host: str, detail: str = "") -> None:
        """Name the call, the host, and optionally why the preview stopped here.

        *detail* is appended to the standard sentence rather than replacing it,
        so every decline reads the same at the front however it was raised.
        It exists for the one caller whose decline is not a mistake --
        ``expect``, where a session preview legitimately runs out of things it
        can know -- and defaults to empty everywhere else.
        """
        super().__init__(
            f"{command!r} was not run on host {host!r}: this is a dry run, "
            f"which contacts no device. Build previews from configuration; "
            f"if you need the device's answer, drop --dry-run." + (f" {detail}" if detail else "")
        )


_SUMMARY_VALUE_CAP = 60
"""How much of a result's output repr its one-line summary keeps."""


@final
class _Unset:
    """The type of :data:`_UNSET`, the marker for an argument nobody passed.

    Its ``repr`` is a bare name, so a signature that shows it as a default
    stays text the documentation build can parse.
    """

    @override
    def __repr__(self) -> str:
        return "UNSET"


_UNSET: Any = _Unset()
"""Marks a ``value=`` argument nobody passed, so ``value=None`` stays distinct."""


def _command_failed(
    error: type[OttoError], command: str, msg: str, output: str, host: str
) -> OttoError:
    """Build the one error a failed command raises from ``raise_for_status``."""
    where = f" on {host!r}" if host else ""
    return error(f"{command!r} failed{where}: {msg or output}")


_SOON = "is deprecated and will be removed in otto 0.23.0"
"""The words every ``value`` warning shares, naming the release that removes it."""

_VALUE_MARK = f"value {_SOON}; read output or parsed"
"""What a type checker shows at a ``value`` read; the read's own warning says which."""


def _warn_value(message: str, *, stacklevel: int) -> None:
    """Warn that ``value`` goes, at the frame *stacklevel* above the caller.

    The message carries no per-call data, so Python's default filters show it
    once per reading line.
    """
    warnings.warn(message, FutureWarning, stacklevel=stacklevel + 1)


def _warn_read(result: object, field_name: str) -> None:
    """Warn that the ``value`` read of *result* calling this should read *field_name*."""
    _warn_value(f"{type(result).__name__}.value {_SOON}; read .{field_name} instead", stacklevel=3)


def _warn_built(result: object) -> None:
    """Warn that the ``value=`` the initializer calling this was given goes."""
    name = type(result).__name__
    if isinstance(result, Results):
        advice = "build it with Results.collect(items=...)"
    else:
        advice = "pass output= for the text or parsed= for an object"
    _warn_value(f"{name}(value=...) {_SOON}; {advice}", stacklevel=3)


def _remembered(result: object) -> Any:
    """Return the ``value=`` a result was built with, or :data:`_UNSET` when none was."""
    return vars(result).get("_value", _UNSET)


@dataclass(frozen=True, kw_only=True)
class Result:
    """Outcome of a host verb: status + optional payload + human diagnostic."""

    status: Status
    """Aggregate outcome; see :class:`~otto.utils.Status`."""

    value: Any = None
    """Verb-specific payload (see the per-verb table in the host guide)."""

    msg: str = ""
    """Human diagnostic; empty on success."""

    @property
    def is_ok(self) -> bool:
        """True when :attr:`status` counts as passing (Success or Skipped)."""
        return self.status.is_ok

    def __bool__(self) -> bool:
        """Truthiness follows :attr:`is_ok`, never the payload.

        An empty-but-successful result is truthy; a failed result carrying a
        payload is falsy.
        """
        return self.is_ok

    @property
    def exit_code(self) -> int:
        """The CLI exit code -- 0 when ok, otherwise ``status.value``."""
        return 0 if self.is_ok else self.status.value


@dataclass(frozen=True, kw_only=True, init=False)
class CommandResult(Result):
    """Result of one shell command: its :attr:`output`, and :attr:`parsed` when parsed.

    What exactly ``output`` holds (one trailing newline removed, nothing else
    changed, on which terms and frames) is the command-output contract: see
    :ref:`command-output-contract`.

    ``value`` is not a field here: it is a deprecated read-only property
    over the fields, and the initializer still takes a deprecated ``value=``;
    both warn. A subclass that
    decorates itself with ``@dataclass`` again gets a generated initializer
    without ``value=`` unless it passes ``init=False`` or defines its own.
    """

    value: ClassVar[Any]

    output: str = ""
    """The command's text output."""

    parsed: Any = None
    """What a parser made of :attr:`output`; ``None`` when nothing parsed it."""

    command: str = ""
    """The command that was issued."""

    retcode: int = -1
    """Shell return code; -1 means the command never ran."""

    timed_out: bool = False
    """True when the command was killed by its timeout rather than exiting.

    Distinguishes a timeout from an ordinary failure without string-matching
    :attr:`output`; ``retcode`` cannot, since ``-1`` also means "never ran"
    and "skipped: cumulative budget exhausted".
    """

    _ended: bool | None = field(default=None, repr=False, compare=False)
    """Whether the command's END record arrived after its BEGIN.

    ``True`` when it did, ``False`` when the producer knows it did not,
    ``None`` when the producer did not say.
    """

    def __init__(
        self,
        *,
        status: Status,
        msg: str = "",
        output: str = "",
        parsed: Any = None,
        command: str = "",
        retcode: int = -1,
        timed_out: bool = False,
        value: Any = _UNSET,
        _ended: bool | None = None,
    ) -> None:
        """Store each field; a ``value=`` that is text is the output, anything else is parsed."""
        if value is not _UNSET:
            _warn_built(self)
            if isinstance(value, str):
                output = value
            else:
                parsed = value
            object.__setattr__(self, "_value", value)
        object.__setattr__(self, "status", status)
        object.__setattr__(self, "msg", msg)
        object.__setattr__(self, "output", output)
        object.__setattr__(self, "parsed", parsed)
        object.__setattr__(self, "command", command)
        object.__setattr__(self, "retcode", retcode)
        object.__setattr__(self, "timed_out", timed_out)
        object.__setattr__(self, "_ended", _ended)

    @override
    @property
    @deprecated(_VALUE_MARK, category=None)
    def value(self) -> Any:
        """The command's output, or what the result was built with; read output or parsed."""
        remembered = _remembered(self)
        if remembered is _UNSET or isinstance(remembered, str):
            _warn_read(self, "output")
            return self.output if remembered is _UNSET else remembered
        _warn_read(self, "parsed")
        return remembered

    def raise_for_status(
        self, *, error: type[OttoError] = HostCommandError, host: str = ""
    ) -> Self:
        """Return this result when it is ok; raise *error* naming the command otherwise.

        Raises:
            HostCommandError: the command's status is not ok. (Or *error*, if given.)
        """
        if not self.is_ok:
            raise _command_failed(error, self.command, self.msg, self.output, host)
        return self

    def __otto_parsed__(self, parsed: Any) -> Self:
        """Return a copy of this result carrying *parsed*."""
        return dataclasses.replace(self, parsed=parsed)

    @override
    @property
    def exit_code(self) -> int:
        """The ssh-like CLI exit code -- the command's own retcode.

        0 when ok; 255 when the command never ran (retcode -1, matching ssh's
        connection-error convention); ``status.value`` when the command exited
        0 but otto marked it failed (e.g. an expect mismatch).
        """
        if self.is_ok:
            return 0
        if self.retcode == -1:
            return 255
        if self.retcode != 0:
            return self.retcode
        return self.status.value

    def __otto_summary__(self) -> str:
        """Return the one line a failing ``expect()`` report shows for this result.

        Status, retcode and the start of :attr:`output`, through the output's
        own repr so a control character stays visible::

            <CommandResult status=Failed retcode=1 output='ping: unknown host'>
        """
        return self._summary(ellipsize(repr(self.output), _SUMMARY_VALUE_CAP))

    def _summary(self, output: str) -> str:
        """Build the summary line around an already-rendered *output*."""
        name = type(self).__name__
        return f"<{name} status={self.status.name} retcode={self.retcode} output={output}>"


@final
class NotRunResult(CommandResult):
    """`CommandResult` for a command a dry run declined to issue.

    `output`, `parsed` and `value` RAISE on read, and so does
    `raise_for_status()`: the one thing a synthetic result must never be is
    parseable. Everything else (`status`, `retcode`, `timed_out`, `command`)
    stays readable so fire-and-forget callers keep working.

    Deliberately NOT re-decorated with ``@dataclass``: the inherited
    initializer keeps every other field working, while ``output`` and
    ``parsed`` become class-level data descriptors that no instance attribute
    can shadow. Re-decorating would turn them back into plain fields and
    silently restore the poison pill.

    ONE LINE DECIDES EVERY DUNDER BELOW: raising is correct where the caller
    is READING THE MEASUREMENT, and wrong where the caller is merely HANDLING
    THE OBJECT. Handling must never raise -- ``repr``, ``str``, f-strings,
    ``==``, ``hash`` and containment are what logging, assertions and
    collections do incidentally, and an error thrown there reports the mistake
    at a line that made none. That is the same defect this class exists to
    kill, pointed the other way: a log line that explodes tells the operator a
    different wrong story just as effectively as a fabricated payload does. So
    the generated dunders that reach through ``self.output`` are all replaced
    below with ones that do not.
    """

    host_name: str = ""
    """Names the host the declined command was for. A host's ``run`` or ``exec``
    puts the host's name here, a named session's ``run`` the session's host id."""

    def __init__(self, *args: Any, host_name: str = "", **kwargs: Any) -> None:
        object.__setattr__(self, "host_name", host_name)
        for dropped in ("value", "output", "parsed"):
            kwargs.pop(dropped, None)
        super().__init__(*args, **kwargs)

    def _identity(self) -> tuple[Any, ...]:
        """Every field that says WHICH declined command this is, minus the output.

        ``host_name`` is in here and is not a dataclass field, which is the
        whole reason equality and hashing are hand-written rather than
        delegated: two declines of the same command on different hosts are
        different objects, and the generated dunders cannot see the attribute
        that says so.
        """
        return (self.status, self.msg, self.command, self.retcode, self.timed_out, self.host_name)

    def _not_run(self) -> CommandNotRunError:
        """Build the error every read of the measurement raises."""
        return CommandNotRunError(self.command, host=self.host_name)

    @property
    @override
    def output(self) -> str:
        """Always raises -- a declined command printed nothing.

        No colon in that summary line, deliberately: napoleon reads a property
        docstring's ``prefix: rest`` as ``type: description`` and ``-W -n``
        then fails on the unresolvable ``prefix`` class.
        """
        raise self._not_run()

    @output.setter
    @override
    def output(self, _payload: str) -> None:
        """Absorb and DISCARD writes; there is no output to keep.

        Required, not decorative. The inherited initializer assigns through
        ``object.__setattr__`` to bypass the frozen ``__setattr__`` -- but
        ``object.__setattr__`` still honours data descriptors on the type, so
        a property with no setter makes ``NotRunResult(...)`` itself raise
        ``AttributeError`` before any caller can read anything. Swallowing the
        write is also the correct semantics: dropping the payload is the whole
        point, and it is what keeps a smuggled ``output=`` argument out of the
        instance dict rather than merely outranked.

        Ordinary attribute assignment is unaffected -- ``r.output = x`` still
        hits :meth:`__setattr__` below and raises ``FrozenInstanceError``.
        """

    @property
    @override
    def parsed(self) -> Any:
        """Always raises -- a declined command has nothing to parse."""
        raise self._not_run()

    @parsed.setter
    @override
    def parsed(self, _payload: Any) -> None:
        """Absorb and DISCARD writes, as the ``output`` setter does and for its reason."""

    @property
    @override
    def value(self) -> Any:
        """Always raises -- a declined command measured nothing to return."""
        raise self._not_run()

    @override
    def raise_for_status(
        self, *, error: type[OttoError] = HostCommandError, host: str = ""
    ) -> Self:
        """Raise always: a declined command has no status to vouch for.

        Raises:
            CommandNotRunError: always; the dry run did not issue the command.
        """
        raise self._not_run()

    # ── Handling the object: none of these may raise ──────────────────────

    @override
    def __otto_summary__(self) -> str:
        """Return the summary with ``output=<not run>``: there is no output to read."""
        return self._summary("<not run>")

    @override
    def __repr__(self) -> str:
        """Render the absence as ``output=<not run>`` rather than omitting it.

        Naming the field and saying why beats dropping it. A log line missing
        ``output`` reads as an empty result, which is the fiction; ``<not run>``
        tells the reader no measurement was ever taken.
        """
        return (
            f"{type(self).__name__}(status={self.status!r}, output=<not run>, "
            f"msg={self.msg!r}, command={self.command!r}, retcode={self.retcode!r}, "
            f"timed_out={self.timed_out!r}, host_name={self.host_name!r})"
        )

    @override
    def __eq__(self, other: object) -> bool:
        """Equal when the same command was declined on the same host.

        The ``type`` check is what keeps a non-measurement from ever comparing
        equal to a real :class:`CommandResult` -- including one whose fields
        otherwise match -- so ``result == expected`` cannot quietly accept a
        decline in place of an answer.
        """
        if type(other) is not type(self):
            return NotImplemented
        return self._identity() == other._identity()

    @override
    def __hash__(self) -> int:
        """Hash the identity, so a decline can live in a set or a dict key.

        Defined explicitly because declaring ``__eq__`` would otherwise set
        ``__hash__`` to None and make every instance unhashable -- turning a
        ``result in seen`` into a TypeError at another innocent line.
        """
        return hash((type(self), self._identity()))

    @override
    def __setattr__(self, name: str, value: Any) -> Never:
        """Reject every assignment, which the inherited version does not.

        The generated frozen ``__setattr__`` refuses a name only when it is a
        declared dataclass field OR when ``type(self)`` is the decorated class
        itself. This class is neither decorated nor does it declare
        ``host_name`` as a field, so ``nr.host_name = 'other'`` silently
        succeeded and made every later error message name the WRONG host --
        and ``nr.typo = 1`` stuck too. Every other member of the Result family
        rejects all assignment; so does this one now.

        Construction is unaffected: ``__init__`` assigns through
        ``object.__setattr__``, which does not consult this method.
        """
        raise FrozenInstanceError(f"cannot assign to field {name!r}")

    @override
    def __delattr__(self, name: str) -> Never:
        """Reject every deletion, for the same reason as :meth:`__setattr__`."""
        raise FrozenInstanceError(f"cannot delete field {name!r}")


@final
@dataclass(frozen=True, kw_only=True, init=False)
class ShellResult(Result):
    """Result of one :class:`~otto.host.app_shell.AppShell` command.

    :attr:`output` keeps the raw, prompt-stripped text; :attr:`parsed` holds
    what the parser made of it (``None`` when no parser was given).
    """

    value: ClassVar[Any]

    command: str = ""
    """The line sent to the application shell."""

    output: str = ""
    """Raw output between the echoed command and the next prompt."""

    parsed: Any = None
    """What the parser made of :attr:`output`; ``None`` when nothing parsed it."""

    def __init__(
        self,
        *,
        status: Status,
        msg: str = "",
        command: str = "",
        output: str = "",
        parsed: Any = None,
        value: Any = _UNSET,
    ) -> None:
        """Store each field; a ``value=`` that is not this output's text is parsed."""
        if value is not _UNSET:
            _warn_built(self)
            if isinstance(value, str) and not output:
                output = value
            elif not (isinstance(value, str) and value == output):
                parsed = value
            object.__setattr__(self, "_value", value)
        object.__setattr__(self, "status", status)
        object.__setattr__(self, "msg", msg)
        object.__setattr__(self, "command", command)
        object.__setattr__(self, "output", output)
        object.__setattr__(self, "parsed", parsed)

    @override
    @property
    @deprecated(_VALUE_MARK, category=None)
    def value(self) -> Any:
        """The parsed object, else ``None`` on a failure, else the raw output."""
        remembered = _remembered(self)
        if remembered is not _UNSET:
            # A remembered value is the parsed object unless it went in as the output.
            from_parsed = remembered is self.parsed
        else:
            remembered = self.parsed if self.parsed is not None or not self.is_ok else self.output
            from_parsed = self.parsed is not None or not self.is_ok
        _warn_read(self, "parsed" if from_parsed else "output")
        return remembered

    def raise_for_status(
        self, *, error: type[OttoError] = HostCommandError, host: str = ""
    ) -> Self:
        """Return this result when it is ok; raise *error* naming the line otherwise.

        Raises:
            HostCommandError: the line's status is not ok. (Or *error*, if given.)
        """
        if not self.is_ok:
            raise _command_failed(error, self.command, self.msg, self.output, host)
        return self

    def __otto_parsed__(self, parsed: Any) -> Self:
        """Return a copy of this result carrying *parsed*."""
        copied = dataclasses.replace(self, parsed=parsed)
        object.__setattr__(copied, "_value", parsed)
        return copied


_WITH_OUTPUT = (CommandResult, ShellResult)
"""The results that ran a command and so have ``command``, ``output`` and ``parsed``.

The one test of "is this entry a command's", for every reader of a
:class:`Results`' entries: its ``output`` and ``parsed`` lists, the message
:meth:`Results.collect` derives, and ``raise_for_status``.
"""


def _failure(entry: Result) -> str:
    """Name one failing entry as a derived aggregate message does.

    Its own ``msg`` when it has one; otherwise its command, how it ended and
    the first line it printed, the command in backticks::

        `cp a b` exit 1: cp: cannot stat 'a'

    An application shell's line (:class:`ShellResult`) is named the same way,
    by its status in place of a return code. An entry that is neither has only
    its status to name.
    """
    if entry.msg:
        return entry.msg
    if not isinstance(entry, _WITH_OUTPUT):
        return entry.status.name.lower()
    if isinstance(entry, ShellResult):
        how = entry.status.name.lower()  # an application's line has no return code
    elif entry.timed_out:
        how = "timed out"
    elif entry.retcode == -1:
        how = "did not run"
    elif entry.retcode != 0:
        how = f"exit {entry.retcode}"
    else:
        how = entry.status.name.lower()
    first_line = next(iter(entry.output.strip().splitlines()), "")
    return f"`{entry.command}` {how}" + (f": {first_line}" if first_line else "")


def _failures_msg(entries: Sequence[Result]) -> str:
    """Derive the message :meth:`Results.collect` gives *entries*; ``""`` when none failed."""
    # A dry run's decline is not a failure: it keeps no message, as its printer expects.
    failures = [_failure(e) for e in entries if not e.is_ok and e.status is not Status.NotRun]
    if not failures:
        return ""
    if len(entries) == 1:
        return failures[0]
    what = "commands" if all(isinstance(e, _WITH_OUTPUT) for e in entries) else "results"
    return f"{len(failures)} of {len(entries)} {what} failed: " + "; ".join(failures)


EntryT_co = TypeVar("EntryT_co", bound=Result, default=CommandResult, covariant=True)
"""A :class:`Results`' entry type: :class:`CommandResult` unless ``Results.gather`` held others."""

_R = TypeVar("_R", bound=Result)
"""The entry type :meth:`Results.collect` is given, and so builds."""


@final
@dataclass(frozen=True, kw_only=True, init=False, repr=False)
class Results(Result, Sequence[EntryT_co], Generic[EntryT_co]):
    """Aggregate over per-command results; itself a :class:`Result`.

    ``run()`` returns one: a sequence of its :class:`CommandResult` entries
    in execution order; :attr:`output` and :attr:`parsed` list theirs. Build
    with :meth:`collect`, which computes the aggregate status: ``Success``
    when every entry is ok, otherwise the first non-ok entry's status.
    Truthiness follows :attr:`~otto.result.Result.is_ok`, not emptiness.

    The entry type is a parameter that defaults to :class:`CommandResult`,
    so a plain ``Results`` is what it always was. :meth:`gather` also takes
    awaits that give another :class:`Result` (a ``put``, a ``get``) and then
    returns a ``Results[Result]``, whose entries are whatever the awaits gave.
    An application shell's :class:`ShellResult` is listed as a command's is.
    Any other entry has no output of its own: it counts as ``""`` in
    :attr:`output` and ``None`` in :attr:`parsed`, so both lists keep one
    slot per entry.
    """

    value: ClassVar[Any]

    _entries: list[EntryT_co] = field(default_factory=list)
    """The results, in execution order."""

    def __init__(
        self,
        *,
        status: Status,
        msg: str = "",
        value: Any = _UNSET,
        _entries: Sequence[EntryT_co] = (),
    ) -> None:
        """Store each field; a ``value=`` is the entries."""
        if value is not _UNSET:
            _warn_built(self)
        object.__setattr__(self, "status", status)
        object.__setattr__(self, "msg", msg)
        object.__setattr__(self, "_entries", list(_entries if value is _UNSET else value))

    @classmethod
    def collect(cls, *, items: Sequence[_R], msg: str = "") -> "Results[_R]":
        """Build a Results from per-command entries, computing the aggregate.

        The status is ``Success`` when every entry is ok, otherwise the first
        non-ok entry's status. *msg* is kept when given; when it is empty and
        an entry failed, the message names every failure from its entry::

            2 of 5 commands failed: <first failure>; <second failure>

        each failure being the entry's own ``msg`` or, when that is empty too,
        its command, how it ended and its output's first line. A single
        entry's failure is named alone, without the count. An aggregate with
        no failure (all ok, or only a dry run's declines) keeps ``""``.

        An entry may be any :class:`Result`. One that is not a command's
        result is named by its ``msg``, or by its status when it has none,
        and the count then reads "results" rather than "commands".
        """
        entries = list(items)
        status = next((e.status for e in entries if not e.is_ok), Status.Success)
        return Results(status=status, msg=msg or _failures_msg(entries), _entries=entries)

    @overload
    @classmethod
    async def gather(
        cls,
        *awaitables: "Awaitable[CommandResult | Results[CommandResult]]",
        concurrency: "bool | None" = None,
    ) -> "Results[CommandResult]": ...

    @overload
    @classmethod
    async def gather(
        cls, *awaitables: "Awaitable[Result]", concurrency: "bool | None" = None
    ) -> "Results[Result]": ...

    @classmethod
    async def gather(
        cls, *awaitables: "Awaitable[Result]", concurrency: "bool | None" = None
    ) -> "Results[Result]":
        """Await *awaitables* and aggregate their results with :meth:`collect`.

        Each await gives a :class:`Result`: a :class:`CommandResult`
        (``exec``), a :class:`Results` (what ``run()`` returns, whose entries
        are taken in place), or another host verb's result, such as a
        ``put``'s or a ``get``'s. Entries keep the order of the arguments, not
        the order the awaits finished in::

            res = await Results.gather(host.run("a"), other.run(["b", "c"]))
            # res: a's result, then b's and c's

            res = await Results.gather(host.put([src], dest), host.exec("sync"))
            # res: the put's Result, then the command's CommandResult

        The aggregate is ok only when every entry is. When every await gives a
        command's result the entries are :class:`CommandResult`, as ``run()``'s
        are; otherwise they are typed :class:`Result`, and an entry is read
        through what it is (``isinstance(entry, CommandResult)`` before its
        ``output``).

        The awaits go through ``otto.fan_out.fan_out``, as ``otto.gather``'s
        do. With the run's concurrency on they run together; in a run with
        ``--no-concurrency`` they are awaited one after another, in argument
        order, and one that raises leaves the later ones unstarted.
        *concurrency* decides for this call alone: ``True`` or ``False`` wins
        over the run's setting, ``None`` follows it. Pass coroutines, not
        tasks already started.

        An exception from any await propagates once every other await has
        been cancelled and has finished, so none is left running
        (``otto.cancel_safe.gather_cancelling``).

        Raises:
            TypeError: an argument is not awaitable (nothing is started), or an
                await gave something that is not a ``Result``.
        """
        from otto.fan_out import fan_out  # asyncio stays off this module's import

        entries: list[Result] = []
        for given in await fan_out(awaitables, recancel=True, concurrency=concurrency):
            if isinstance(given, Results):
                entries.extend(given)
            elif isinstance(given, Result):
                entries.append(given)
            else:
                raise TypeError(
                    "Results.gather takes awaits that give a Result; "
                    f"one gave {type(given).__name__}: {ellipsize(repr(given), _SUMMARY_VALUE_CAP)}"
                )
        return Results.collect(items=entries)

    @override
    @property
    @deprecated(_VALUE_MARK, category=None)
    def value(self) -> Any:
        """The per-command results, as a list; the Results itself is that sequence."""
        _warn_value(
            f"Results.value {_SOON}; use the Results itself (a sequence of its "
            "commands' results), or its .output and .parsed lists",
            stacklevel=2,
        )
        return self._entries

    @property
    def output(self) -> list[str]:
        """Each command's output, in execution order; ``""`` for an entry that is no command's."""
        return [e.output if isinstance(e, _WITH_OUTPUT) else "" for e in self._entries]

    @property
    def parsed(self) -> list[Any]:
        """Each command's parsed object, in order; ``None`` for an entry that is no command's."""
        return [e.parsed if isinstance(e, _WITH_OUTPUT) else None for e in self._entries]

    def raise_for_status(
        self, *, error: type[OttoError] = HostCommandError, host: str = ""
    ) -> Self:
        """Return this aggregate when every command is ok; else raise for the first failure.

        Raises:
            HostCommandError: a command's status is not ok. (Or *error*, if given.)
        """
        failure = self.first_failure
        if isinstance(failure, _WITH_OUTPUT):
            failure.raise_for_status(error=error, host=host)
        elif failure is not None:
            where = f" on {host!r}" if host else ""
            raise error(f"failed{where}: {failure.msg or failure.status.name.lower()}")
        return self

    @override
    def __repr__(self) -> str:
        return f"{type(self).__name__}({self._entries!r}, status={self.status!r}, msg={self.msg!r})"

    @override
    def __len__(self) -> int:
        return len(self._entries)

    @overload
    def __getitem__(self, index: int) -> EntryT_co: ...
    @overload
    def __getitem__(self, index: slice) -> list[EntryT_co]: ...
    @override
    def __getitem__(self, index: int | slice) -> "EntryT_co | list[EntryT_co]":
        return self._entries[index]

    @override
    def __iter__(self) -> Iterator[EntryT_co]:
        return iter(self._entries)

    @property
    def only(self) -> EntryT_co:
        """The sole entry when exactly one command ran; ValueError otherwise."""
        if len(self._entries) != 1:
            raise ValueError(
                f"Results.only requires exactly 1 command result, got {len(self._entries)}"
            )
        return self._entries[0]

    @property
    def first_failure(self) -> EntryT_co | None:
        """The first non-ok entry, or None when everything passed."""
        return next((e for e in self._entries if not e.is_ok), None)

    @override
    @property
    def exit_code(self) -> int:
        """0 when ok, else the first failing command's :attr:`exit_code`."""
        failure = self.first_failure
        return 0 if failure is None else failure.exit_code
