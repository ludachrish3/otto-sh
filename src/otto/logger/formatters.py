"""Log formatters: multiline splitter, Rich-markup renderer, and the file traceback."""

import builtins
import contextlib
import functools
import io
import itertools
import re
from collections.abc import Iterator
from datetime import datetime
from logging import (
    Formatter,
    LogRecord,
)
from pathlib import Path
from types import TracebackType
from typing import (
    Any,
    Literal,
)

from rich.console import (
    Console,
)
from rich.text import Text
from typing_extensions import override

from ..console import CONSOLE

ExcInfo = tuple[type[BaseException], BaseException, TracebackType | None] | tuple[None, None, None]
"""A record's ``exc_info``: what ``sys.exc_info()`` returns."""

LOG_FILE_WIDTH = 160
"""Column width of everything Rich renders into a log file, a traceback or a renderable record.

Fixed rather than the terminal's: a file is read later, often somewhere wider,
and a frame's location line folded at 80 columns is no longer one line a
reader can grep or copy."""

LOG_FILE_HEIGHT = 25
"""Height of the log file's console, which is Rich's own fallback.

Set only so the size is stored: Rich returns a stored width and height before
it checks for a dumb terminal, which would otherwise render 80 wide under
``TERM=dumb``. No line-oriented record depends on it."""

TRACEBACK_MAX_FRAMES = 100
"""Frames a log file's traceback shows before it elides the middle."""

TRACEBACK_EXTRA_LINES = 3
"""Source lines a log file's traceback shows either side of each frame's line (Rich's default)."""

CONSOLE_TRACEBACK_MAX_FRAMES = 20
"""Frames the console's traceback shows before it elides the middle."""

LOCALS_MAX_DEPTH = 3
"""How deep a local's value is expanded in a log file before Rich elides it.

The bound that matters: Rich expands containers, dataclasses and pydantic
models field by field, and a frame with an ``OttoContext`` or a host in scope
would otherwise write out the whole object graph behind it."""

LOCALS_MAX_LENGTH = 10
"""Items of a container shown in a local's value before Rich elides the rest."""

LOCALS_MAX_STRING = 120
"""Characters of a string shown in a local's value before Rich truncates it."""

TRACE_ATTR = "otto_trace"
"""The record attribute holding the exception as Rich ``Trace`` data, captured where it was logged.

Set by :func:`capture_exception` in place of the record's live ``exc_info``."""

EXC_ID_ATTR = "otto_exc_id"
"""The record and exception attribute holding an int that names one exception object.

Stamped on the exception the first time it is captured and copied onto every
record that carries it, so a file can tell "this exception again" from "a
different one" without the record keeping the exception alive."""

RENDERED_ATTR = "otto_rendered_traceback"
"""The record attribute holding the current trace's renderings, one per colour mode."""

NO_LOCALS_ATTR = "otto_no_locals"
"""Record attribute a logger filter sets to keep the exception's locals out of every sink.

For a logger whose tracebacks are known to pass through a frame holding a
secret: ``otto.monitor.server`` sets it on ``uvicorn.error``, whose route
failures run through the frame that holds the dashboard's access key. A logger
filter runs on the logging thread before any handler, so it is in place before
:func:`capture_exception` looks at the frames."""

_exc_ids = itertools.count(1)

_PLAIN = Formatter()
"""The stdlib's own exception formatting, for the fallback text."""


def _file_console(rich: bool) -> Console:
    """Build a console that renders for a log file, never for the screen.

    It reads nothing from the environment or the descriptors: the size is
    :data:`LOG_FILE_WIDTH` by :data:`LOG_FILE_HEIGHT`, the colour is truecolor
    when *rich* (``no_color=False``, so ``NO_COLOR`` cannot strip a rich log
    file the user asked for) and none otherwise, and it is never a terminal,
    a Jupyter cell or interactive unless *rich* forces the terminal for the
    colour. So the file is byte-identical however stdout was attached, under
    ``COLUMNS``, ``TERM=dumb`` or ``NO_COLOR``. A string or markup record
    prints ``soft_wrap=True`` and is one line; a renderable (a ``Table``)
    renders at the file width. The one constructor for every log-file
    console: ``_render_rich_trace`` and :func:`_capture_console` both
    build theirs here.
    """
    return Console(
        file=io.StringIO(),
        width=LOG_FILE_WIDTH,
        height=LOG_FILE_HEIGHT,
        color_system="truecolor" if rich else None,
        force_terminal=rich,
        no_color=False,
        force_jupyter=False,
        force_interactive=False,
        highlight=False,
    )


@functools.cache
def _capture_console(rich: bool) -> Console:
    """Return the one capture console per mode that :class:`RichFormatter` renders markup through.

    Built lazily, on the first opted-in record of that mode, because ``rich``
    belongs to each formatter. A renderable reaches it only when the formatter
    is called directly: installed logging stringifies every message in
    ``_InProcessQueueHandler.prepare`` before a file formatter sees it.
    """
    return _file_console(rich)


_ANSI = re.compile(
    r"\x1b"  # ESC
    r"(?:"
    r"\[[0-9;]*[a-zA-Z]"  # CSI sequences (covers SGR and cursor/erase codes)
    r"|\][^\x07\x1b]*"  # OSC sequences
    r"(?:\x07|\x1b\\)"  # OSC terminator (BEL or ST)
    r"|[@-_][^@-_]*"  # other two-character escape sequences
    r")"
)


def format_log_time(dt: datetime) -> Text:
    """Format a datetime as a bracketed ``[ YYYY-MM-DD HH:MM:SS.mmm ]`` Rich Text."""
    return Text(f"[ {dt.strftime('%Y-%m-%d %H:%M:%S')}.{dt.microsecond // 1000:03d} ]")


class _TracebackCache:
    """Renderings of one captured trace, shared by the record's file sinks."""

    def __init__(self, trace: Any) -> None:
        self.trace = trace
        self.text: dict[bool, str] = {}


def _reset_traceback_cache(record: LogRecord, trace: Any) -> _TracebackCache:
    cache = _TracebackCache(trace)
    setattr(record, RENDERED_ATTR, cache)
    return cache


def capture_exception(record: LogRecord) -> None:
    """Replace *record*'s live ``exc_info`` with data, on the thread that logged it.

    A record bound for the listener thread must not carry a live traceback.
    The frame that caught the exception is still running when the listener
    renders, so walking its locals there races the code that owns them (a dict
    changing size mid-walk raises, and an exception escaping a handler kills
    the listener and every record after it); and a queued traceback keeps every
    frame and local alive until the listener lets go of the record, so their
    finalizers run late and on the wrong thread.

    So the exception is captured here instead, as three pieces of plain data:
    a Rich ``Trace`` (with locals within the ``LOCALS_MAX_*`` bounds, or none
    when a filter set :data:`NO_LOCALS_ATTR`) under :data:`TRACE_ATTR`; the
    stdlib's plain traceback in ``exc_text``, the fallback when the trace cannot
    be taken or rendered; and the exception's id under
    :data:`EXC_ID_ATTR`. ``exc_info`` is cleared. A record with no exception
    is left alone.
    """
    exc_info = record.exc_info
    if not exc_info or exc_info[0] is None or exc_info[1] is None:
        return
    exc_type, exc_value, tb = exc_info
    record.exc_info = None
    exc_id = getattr(exc_value, EXC_ID_ATTR, None)
    if not isinstance(exc_id, int):
        exc_id = next(_exc_ids)
        # An exception class that refuses attributes is captured all the
        # same; it simply cannot be recognized the next time it is logged.
        with contextlib.suppress(Exception):
            setattr(exc_value, EXC_ID_ATTR, exc_id)
    setattr(record, EXC_ID_ATTR, exc_id)
    try:
        record.exc_text = _PLAIN.formatException((exc_type, exc_value, tb))
    except Exception:  # noqa: BLE001 — the fallback text must never cost the record
        record.exc_text = f"{exc_type.__name__}: (traceback could not be formatted)"
    trace = None
    try:
        trace = _extract_trace(
            exc_value, tb, show_locals=not getattr(record, NO_LOCALS_ATTR, False)
        )
    except Exception:  # noqa: BLE001 — exc_text above stands in for a trace Rich could not take
        trace = None
    setattr(record, TRACE_ATTR, trace)
    # A shallow copy can carry an earlier capture's locals, or a logger
    # adapter's extra can supply a dictionary shared by unrelated records.
    _reset_traceback_cache(record, trace)


_STOP_CHAIN = BaseException("otto: stop Rich following the exception chain")
"""Seeds the visited set ``_extract_stack`` hands Rich, so the set is never empty.

A non-empty set stops Rich following ``__cause__``/``__context__``, which
otto does itself. A sentinel rather than the exception being extracted: an
exception may be unhashable (a ``@dataclass`` exception, or one defining
``__eq__`` without ``__hash__``), and Rich itself only ever hashes group
members."""


def _is_exception_group(exc: BaseException) -> bool:
    # Read from builtins: BaseExceptionGroup does not exist before 3.11.
    group_type = vars(builtins).get("BaseExceptionGroup")
    return group_type is not None and isinstance(exc, group_type)


def _extract_trace(exc_value: BaseException, tb: TracebackType | None, *, show_locals: bool) -> Any:
    """Return a Rich ``Trace`` of *exc_value*, with the locals bounds on every stack.

    The same trace ``Traceback.extract`` builds, assembled one stack at a time.
    Rich extracts an exception group's members itself and passes them only
    some of the bounds: no ``locals_max_depth`` and its default string limit,
    so a member's locals were walked and stored in full. Here each stack is
    extracted on its own, with the members of a group held back (Rich skips
    an exception already in ``_visited_exceptions``, and a non-empty set also
    stops it following the chain: see ``_STOP_CHAIN``), and the members are
    then extracted the same way and attached. The structure follows Rich's: the chain is
    followed through ``__cause__`` and ``__context__`` until the first group,
    a member is extracted without its own chain, and an exception met twice
    among the members is shown once.
    """
    visited: set[BaseException] = set()
    stacks: list[Any] = []
    seen: set[int] = set()
    current: BaseException | None = exc_value
    current_tb = tb
    is_cause = False
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        stacks.append(
            _extract_stack(
                current, current_tb, is_cause=is_cause, show_locals=show_locals, visited=visited
            )
        )
        if visited:
            # Rich stops following the chain once a group has been met.
            break
        if current.__cause__ is not None and current.__cause__ is not current:
            current, is_cause = current.__cause__, True
        elif current.__context__ is not None and not current.__suppress_context__:
            current, is_cause = current.__context__, False
        else:
            current = None
        current_tb = current.__traceback__ if current is not None else None
    from rich.traceback import Trace

    return Trace(stacks=stacks)


def _extract_stack(
    exc: BaseException,
    tb: TracebackType | None,
    *,
    is_cause: bool,
    show_locals: bool,
    visited: set[BaseException],
) -> Any:
    """Extract one exception's stack with the bounds, then its group members, recursively."""
    from rich.traceback import Trace, Traceback

    members: list[BaseException] = (
        list(getattr(exc, "exceptions", ())) if _is_exception_group(exc) else []
    )
    stack = Traceback.extract(
        type(exc),
        exc,
        tb,
        show_locals=show_locals,
        locals_max_length=LOCALS_MAX_LENGTH,
        locals_max_string=LOCALS_MAX_STRING,
        locals_max_depth=LOCALS_MAX_DEPTH,
        _visited_exceptions={_STOP_CHAIN, *members},
    ).stacks[0]
    stack.is_cause = is_cause
    for member in members:
        if member in visited:
            continue
        visited.add(member)
        stack.exceptions.append(
            Trace(
                stacks=[
                    _extract_stack(
                        member,
                        member.__traceback__,
                        is_cause=False,
                        show_locals=show_locals,
                        visited=visited,
                    )
                ]
            )
        )
    return stack


def suppressed_traceback_packages() -> list[str]:
    """Directories whose frames a traceback shows by file and line only, without code or locals.

    The one list of hidden frames for every traceback otto renders: the log
    files (:func:`render_traceback`, plain or Rich), the console log handler
    and the CLI's crash (:func:`print_crash_traceback`), the last two as
    Rich's ``suppress=``. Traceback locals stay on everywhere, and otto
    keeps a password a ``SecretStr`` in its own frames
    (:mod:`otto.host.secret_wire`), so what is left to hide is the frames of
    the libraries that receive the raw value:

    - ``typer`` and ``click``: the command line's own machinery, suppressed
      as Typer's own excepthook does (Typer vendors its click under its own
      directory; a standalone click is covered if one is installed). They
      hold the parsed arguments, which is noise in a crash, not a cause.
    - ``asyncssh``: ``connect`` binds the password and key passphrase in its
      keyword arguments, and its auth frames hold them while they run.
    - ``telnetlib3``: its writer's ``write`` holds the bytes of a typed
      password, as do the frames below it.
    - ``aioftp``: ``Client.login`` binds the password and the ``PASS``
      command built from it.
    - ``asyncio``: a transport's ``write`` binds the raw bytes it was given,
      so a write that fails (a telnet password after the peer closed) leaves
      them in asyncio's own frame.
    - ``json``: its parse frames hold the whole text of the document being
      parsed (a lab file, a creds store) before otto can wrap the passwords
      in it (:func:`~otto.models.base.wrap_secret_values`), so a decode error
      would show them.
    - ``tomli`` (and the standard library's ``tomllib``, its copy): its
      parse frames hold the whole text of a settings file before otto wraps
      a ``passphrase`` or ``password`` in it
      (:func:`~otto.models.base.load_toml_settings`), so a decode error
      would show them.
    - ``pynetbox``: it holds NetBox's device payloads, custom fields
      included, before otto sees and wraps them.

    Hiding a frame does not hide the exception's MESSAGE, which Rich prints
    whatever the frame; otto never puts a password in one.

    Located with ``find_spec``, which finds a top-level package without
    importing it, so rendering a traceback never loads any of them; and
    asked once per process, on the first traceback. Each call returns a
    fresh list, so a caller cannot change what the next one gets.
    """
    return list(_located_suppressed_packages())


def print_crash_traceback(exc: BaseException) -> None:
    """Print *exc* to stderr as the Rich traceback of a crash, with every frame's locals.

    The frames of :func:`suppressed_traceback_packages` (Typer, click and the
    libraries that receive passwords) are shown by file and line only, as in
    the log files. It is as wide as the rest of otto's output
    (``otto.console.CONSOLE``): an in-process run (``otto test``) leaves fds
    0/1/2 non-tty, and a fresh probe would fall to 80. The traceback fills
    that width (``width=None``), as Typer's did.
    """
    from rich.traceback import Traceback

    Console(stderr=True, width=CONSOLE.width).print(
        Traceback.from_exception(
            type(exc),
            exc,
            exc.__traceback__,
            show_locals=True,
            suppress=suppressed_traceback_packages(),
            width=None,
            code_width=None,
            word_wrap=True,
        )
    )


@functools.cache
def _located_suppressed_packages() -> tuple[str, ...]:
    """Locate :func:`suppressed_traceback_packages`' directories once per process."""
    from importlib.util import find_spec

    dirs: list[str] = []
    for name in (
        "typer",
        "click",
        "asyncssh",
        "telnetlib3",
        "aioftp",
        "asyncio",
        "json",
        "tomli",
        "tomllib",
        "pynetbox",
    ):
        spec = find_spec(name)
        if spec is not None and spec.origin is not None:
            dirs.append(str(Path(spec.origin).parent))
    return tuple(dirs)


class _SuppressedPackages:
    """:func:`suppressed_traceback_packages`, located when first iterated, not when built.

    For a consumer that takes the list when it is constructed, like the
    console handler built at every CLI start: the packages are then still
    located on the first traceback, not by every command that never prints one.
    """

    def __iter__(self) -> Iterator[str]:
        return iter(suppressed_traceback_packages())


def render_traceback(record: LogRecord, *, color: bool) -> str:
    """Render the exception :func:`capture_exception` took off *record*, for a log file.

    The one renderer for an exception in a file sink, in two forms: with
    *color* (``--rich-log-file``) it is Rich's traceback with its ANSI
    styling (``_render_rich_trace``); without, it is plain text
    (:func:`render_plain_trace`), which shows the same frames, source lines,
    locals and chain without Rich's panels or its syntax highlighting. Both
    show the frames inside the packages :func:`suppressed_traceback_packages`
    names by location only, and neither is ever read as markup.

    A record is rendered once per form, whatever number of sinks write it:
    ``console.log`` and ``verbose.log`` format the one record the listener
    hands them, and the second takes the text the first rendered (kept on the
    record under :data:`RENDERED_ATTR`).

    Returns the record's plain ``exc_text`` when there is no trace to render,
    and ``""`` when the record carries no exception. Raises if rendering
    fails, so the caller can fall back to that same plain text.
    """
    trace = getattr(record, TRACE_ATTR, None)
    if trace is None:
        return record.exc_text or ""
    cache = getattr(record, RENDERED_ATTR, None)
    # A handler filter may have replaced the trace since the first sink.
    if not isinstance(cache, _TracebackCache) or cache.trace is not trace:
        cache = _reset_traceback_cache(record, trace)
    if color not in cache.text:
        cache.text[color] = _render_rich_trace(trace) if color else render_plain_trace(trace)
    return cache.text[color]


def _render_rich_trace(trace: Any) -> str:
    """Render *trace* as Rich's traceback with ANSI colour, for a ``--rich-log-file`` file.

    The console is built per call by ``_file_console``, the constructor the
    message renderer's capture console shares, so the two cannot drift.
    """
    from rich.traceback import Traceback

    console = _file_console(True)
    console.print(
        Traceback(
            trace,
            width=LOG_FILE_WIDTH,
            code_width=None,
            extra_lines=TRACEBACK_EXTRA_LINES,
            show_locals=True,
            locals_max_length=LOCALS_MAX_LENGTH,
            locals_max_string=LOCALS_MAX_STRING,
            locals_max_depth=LOCALS_MAX_DEPTH,
            suppress=suppressed_traceback_packages(),
            max_frames=TRACEBACK_MAX_FRAMES,
        )
    )
    file = console.file
    return file.getvalue() if isinstance(file, io.StringIO) else ""


_CAUSE = "The above exception was the direct cause of the following exception:"
_CONTEXT = "During handling of the above exception, another exception occurred:"


def render_plain_trace(trace: Any) -> str:
    """Render a Rich ``Trace`` as plain text, for a log file without colour.

    What Rich's traceback shows, laid out as lines of text: per exception of
    the chain (oldest first, joined by Python's own sentences), the
    ``Traceback (most recent call last)`` heading, each frame's
    ``path:line in name``, the :data:`TRACEBACK_EXTRA_LINES` source lines
    either side of the frame's line (marked ``❱``) and its locals one per
    line, sorted as Rich sorts them; then ``Type: message``, the
    exception's notes and an exception group's members, indented. The frames
    of :func:`suppressed_traceback_packages` show their location only, and
    past :data:`TRACEBACK_MAX_FRAMES` the middle frames are elided, as in
    Rich's.

    It reads the source with :mod:`linecache` and never lexes it: Rich's
    traceback runs Pygments over each frame's file from its first line to
    the frame's, seconds for a deep stack in otto's long modules, for a
    colour a plain file throws away. A line is never folded or cropped to
    :data:`LOG_FILE_WIDTH`; a local's value is laid out to fit it, by Rich's
    :func:`~rich.pretty.pretty_repr` over the bounded value the trace holds.
    """
    suppress = suppressed_traceback_packages()
    return "\n".join(_plain_trace_lines(trace, suppress)) + "\n"


def _plain_trace_lines(trace: Any, suppress: list[str]) -> list[str]:
    stacks = list(reversed(trace.stacks))
    lines: list[str] = []
    for index, stack in enumerate(stacks):
        lines += _plain_stack_lines(stack, suppress)
        if index < len(stacks) - 1:
            lines += ["", _CAUSE if stack.is_cause else _CONTEXT, ""]
    return lines


def _plain_stack_lines(stack: Any, suppress: list[str]) -> list[str]:
    lines: list[str] = []
    if stack.frames:
        lines.append("Traceback (most recent call last)")
        lines += _plain_frame_lines(stack.frames, suppress)
    syntax_error = stack.syntax_error
    if syntax_error is not None:
        if syntax_error.filename != "<stdin>":
            lines.append(f"  {syntax_error.filename}:{syntax_error.lineno}")
        source = syntax_error.line.rstrip()
        offset = max(0, min(syntax_error.offset - 1, len(source)))
        # Python counts characters. Expand tabs from the same indented
        # column on both lines, then count the cells before the error.
        column = _syntax_line(source[:offset]).cell_len
        lines += [_syntax_line(source).plain, " " * column + "▲"]
        lines.append(f"{stack.exc_type}: {syntax_error.msg}")
    elif stack.exc_value:
        lines.append(f"{stack.exc_type}: {stack.exc_value}")
    else:
        lines.append(stack.exc_type)
    lines += [f"[NOTE] {note}" for note in stack.notes]
    if stack.is_group:
        for number, member in enumerate(stack.exceptions, 1):
            lines += ["", f"Sub-exception #{number}:"]
            member_text = "\n".join(_plain_trace_lines(member, suppress))
            lines += [f"    {line}" if line else line for line in member_text.split("\n")]
    return lines


def _syntax_line(source: str) -> Text:
    """Lay out a syntax error's source or its prefix at the same tab stops."""
    line = Text(f"    {source}")
    line.expand_tabs()
    return line


def _plain_frame_lines(frames: list[Any], suppress: list[str]) -> list[str]:
    hidden = range(TRACEBACK_MAX_FRAMES // 2, len(frames) - TRACEBACK_MAX_FRAMES // 2)
    lines: list[str] = []
    for index, frame in enumerate(frames):
        if index in hidden:
            if index == hidden.start:
                lines += ["", f"  ... {len(hidden)} frames hidden ..."]
            continue
        if index:
            lines.append("")
        lines.append(f"  {frame.filename}:{frame.lineno} in {frame.name}")
        if any(frame.filename.startswith(path) for path in suppress):
            continue
        lines += _plain_source_lines(frame.filename, frame.lineno)
        lines += _plain_locals_lines(frame.locals)
    return lines


def _plain_source_lines(filename: str, lineno: int) -> list[str]:
    import linecache

    code = linecache.getlines(filename)
    first = max(1, lineno - TRACEBACK_EXTRA_LINES)
    last = min(len(code), lineno + TRACEBACK_EXTRA_LINES)
    width = len(str(last))
    return [
        f"  {'❱' if number == lineno else ' '} {number:>{width}} │ {code[number - 1].rstrip()}"
        for number in range(first, last + 1)
    ]


_LOCALS_INDENT = "      "


def _plain_locals_lines(scope: "dict[str, Any] | None") -> list[str]:
    if not scope:
        return []
    from rich.pretty import pretty_repr

    # Rich's own order for a locals panel: dunder names first, then by name.
    items = sorted(scope.items(), key=lambda item: (not item[0].startswith("__"), item[0].lower()))
    key_width = max(len(key) for key, _ in items)
    hang = _LOCALS_INDENT + " " * (key_width + 3)
    lines = ["    locals:"]
    for key, value in items:
        text = pretty_repr(
            value,
            max_width=max(40, LOG_FILE_WIDTH - len(hang)),
            max_length=LOCALS_MAX_LENGTH,
            max_string=LOCALS_MAX_STRING,
            max_depth=LOCALS_MAX_DEPTH,
        )
        first, *rest = text.split("\n")
        lines.append(f"{_LOCALS_INDENT}{key:>{key_width}} = {first}")
        lines += [f"{hang}{line}" for line in rest]
    return lines


def _segments(line: str) -> list[str]:
    r"""Return the ``\r``-separated segments of *line* a sink shows.

    An empty segment beside a non-empty one has nothing to show and adds no
    line (``\r10%`` and ``line\r\r`` show one line each). A line with no
    non-empty segment (``""``, ``\r``, ``\r\r``) is the program's blank line:
    it is one empty segment, which a sink shows as one prefixed blank line.
    """
    return [segment for segment in line.split("\r") if segment] or [""]


def display_text(msg: str, relayed: "str | None" = None) -> str:
    r"""Return *msg* as a sink shows it: each ``\r``-separated segment on a line of its own.

    The one decision of what a sink does with a carriage return, made before
    Rich renders a record (Rich would delete the ``\r``): a sink cannot
    overwrite a line, so ``10%\r20%\r`` and ``\r10%\r20%`` show as the two
    lines ``10%`` and ``20%``: an empty segment beside a non-empty one adds
    no line, while a line of empty segments only (``""``, ``\r``) shows as
    one blank line. *relayed* is the record's ``relayed`` attribute
    (:func:`~otto.logger.relay.log_relayed`); when *msg* is otto's prefix
    followed by that text, every segment of the first line carries the
    prefix. The record itself is not changed: its message and ``relayed``
    keep the program's ``\r``. See :ref:`command-output-log`.

    >>> from otto.logger.formatters import display_text
    >>> display_text("10%\r20%\r"), display_text("[y]@h > | a\rb", "a\rb")
    ('10%\n20%', '[y]@h > | a\n[y]@h > | b')
    """
    if "\r" not in msg:
        return msg
    if relayed is not None:
        from .relay import escape_relayed

        escaped = escape_relayed(relayed)
        if msg.endswith(escaped):
            prefix = msg[: len(msg) - len(escaped)]
            return "\n".join(
                (prefix if i == 0 or j > 0 else "") + escape_relayed(segment)
                for i, line in enumerate(relayed.split("\n"))
                for j, segment in enumerate(_segments(line))
            )
    return "\n".join(segment for line in msg.split("\n") for segment in _segments(line))


class MultilineFormatter(Formatter):
    """``logging.Formatter`` that formats each line of a multiline message separately.

    Every line of the message, after its ``%``-args are applied, carries the
    full log prefix (timestamp, level), keeping log files parseable and a
    grep for one line of a record able to say when it was logged. The
    console's counterpart is ``otto.logger.management._ConsoleHandler.render``.

    A record's exception and stack go BELOW the message, rendered once and
    prefixed line by line like the message. The stdlib ``format`` appends
    them to whatever it formats, which here is every line of the message.

    Each formatter writes one exception's traceback once: a record carrying an
    exception it has already written (the same object logged twice, or logged
    and then reported again as the failure that ended the command) gets
    ``(traceback written above)`` instead. Exceptions are known by the id
    :func:`capture_exception` stamps on them, and a formatter belongs to one
    file, so this is a per-file memory.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._written: set[int] = set()
        self._just_written: int | None = None

    @override
    def format(self, record: LogRecord) -> str:

        # Store the original full message to restore later
        original_msg = record.msg
        original_args = record.args
        original_exc_info = record.exc_info
        # LogRecord.exc_info is typed to admit `False` as well as None.
        exc_info: "ExcInfo | None" = original_exc_info or None
        exc_text = record.exc_text
        stack_info = record.stack_info
        formatted_lines: list[str] = []
        self._just_written = None

        # Kept off the record while its lines are formatted: the stdlib would
        # append them to each line.
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        try:
            # Create smaller log records, each with just a single line
            # Format each one on its own so that they have the proper formatting,
            # then join them together with newlines. The lines are the
            # message its args made, not the template's (a multi-line
            # argument is lines of the message too, and a template split
            # before its args are applied leaves a line holding the args'
            # placeholders without them), as a sink shows it (display_text:
            # each carriage-return segment on a line of its own). One
            # trailing newline ends the last line; an empty message is one
            # blank line.
            text = display_text(record.getMessage(), getattr(record, "relayed", None))
            record.args = None
            lines = text.split("\n")
            if len(lines) > 1 and lines[-1] == "":
                lines.pop()
            for line in lines:
                record.msg = line
                formatted_line = super().format(record)

                formatted_lines.append(formatted_line)

            for block in self._tail(record, exc_info, exc_text, stack_info):
                for line in block.rstrip("\n").splitlines():
                    record.msg = line
                    formatted_lines.append(super().format(record))
        finally:
            # Restore the original message, including all newlines
            record.msg = original_msg
            record.args = original_args
            record.exc_info = original_exc_info
            record.exc_text = exc_text
            record.stack_info = stack_info

        return "\n".join(formatted_lines)

    def forget_last_write(self) -> None:
        """Unmark the exception the last :meth:`format` call wrote: the write failed.

        The handler calls this from ``handleError``, so ``(traceback written
        above)`` is only ever true: an exception whose traceback never reached
        the file is written in full next time.
        """
        if self._just_written is not None:
            self._written.discard(self._just_written)
            self._just_written = None

    def render_exception(self, record: LogRecord) -> str:
        """Render the exception captured on *record*; may raise, the caller falls back."""
        return render_traceback(record, color=False)

    def _tail(
        self,
        record: LogRecord,
        exc_info: "ExcInfo | None",
        exc_text: str | None,
        stack_info: str | None,
    ) -> list[str]:
        """Return the exception and stack text that follow a record's message."""
        blocks: list[str] = []
        exc_id = getattr(record, EXC_ID_ATTR, None)
        if exc_id is not None and exc_id in self._written:
            blocks.append("(traceback written above)")
        else:
            text = self._exception_text(record, exc_info, exc_text)
            if text:
                blocks.append(text)
                if exc_id is not None:
                    self._written.add(exc_id)
                    self._just_written = exc_id
        if stack_info:
            blocks.append(self.formatStack(stack_info))
        return blocks

    def _exception_text(
        self, record: LogRecord, exc_info: "ExcInfo | None", exc_text: str | None
    ) -> str:
        if getattr(record, TRACE_ATTR, None) is not None:
            try:
                return self.render_exception(record)
            except Exception:  # noqa: BLE001 — the plain text captured with the trace stands in
                return exc_text or ""
        if exc_info is not None and exc_info[1] is not None:
            # A record that never passed through capture_exception (a caller
            # using this formatter on a handler of its own).
            return self.formatException(exc_info)
        return exc_text or ""


_default_log_format = "{asctime} [{levelname:<5}] {message}"
_default_log_style = "{"

FormatType = Literal["%", "{"]


class RichFormatter(MultilineFormatter):
    """``MultilineFormatter`` for the log file handler that controls Rich markup.

    The console handler is a :class:`rich.logging.RichHandler` of its own; this
    formatter is attached to the file handler. A record is rendered as Rich
    markup only when it opts in with ``extra={"markup": True}`` -- the same
    per-record attribute ``RichHandler`` reads. Any other record is printed as
    written: brackets, backslashes and ``:emoji:`` codes untouched, except that
    when ``rich`` is ``False`` ANSI escape sequences are still stripped. An opted-in
    record also gets ``:emoji:`` substitution unless it sets ``emoji=False``. An opted-in
    record is rendered through an internal capture console; when ``rich`` is
    ``True`` its styles become ANSI escape sequences, and when ``rich`` is
    ``False`` (the default) ANSI is stripped so log files stay plain.

    An exception is rendered by :func:`render_traceback`, after the markup
    pass and outside it, so the traceback is never read as markup. With
    ``rich`` set it keeps its colours whether or not otto started in a
    terminal.
    """

    def __init__(
        self,
        fmt: str = _default_log_format,
        style: FormatType = _default_log_style,
        **kwargs: Any,
    ) -> None:
        super().__init__(fmt=fmt, style=style, **kwargs)
        self._rich = False

    @override
    def formatException(self, ei: ExcInfo) -> str:
        """Return a Rich traceback for a live *ei*, or the stdlib's plain one if Rich fails.

        Only reached by a record that never passed through
        :func:`capture_exception`; otto's own records arrive captured.
        """
        record = LogRecord("", 0, "", 0, "", None, ei)
        capture_exception(record)
        try:
            return render_traceback(record, color=self.rich)
        except Exception:  # noqa: BLE001 — any failure to render must still leave a traceback in the file
            return super().formatException(ei)

    @override
    def render_exception(self, record: LogRecord) -> str:
        return render_traceback(record, color=self.rich)

    @override
    def format(self, record: LogRecord) -> str:
        """Render an opted-in record's Rich markup, then delegate to ``MultilineFormatter``.

        THE RECORD IS RESTORED BEFORE RETURNING, and that is not tidiness.
        ``_stylize`` replaces ``record.msg`` with its RENDERED form, and a
        ``logging`` record is one object handed to every handler in turn --
        ``otto.logger.management.setup_output_dir`` puts the console handler,
        ``console.log`` and ``verbose.log`` behind a single ``QueueListener``,
        all three formatting the same instance. Without the restore, the second
        file handler renders text the first one already rendered: markup that
        was correctly ESCAPED at the source comes back as a bare ``[bench]``
        the first pass produced, and the second pass eats it as a style tag. The
        symptom is one log file carrying a fact and the other silently missing
        it. ``MultilineFormatter`` above saves and restores for the same reason;
        this method simply did not.
        """
        original_msg = record.msg
        try:
            # Before Rich sees the text: Rich deletes a carriage return.
            if isinstance(original_msg, str):
                record.msg = display_text(original_msg, getattr(record, "relayed", None))
            msg = super().format(record=self._stylize(record))
        finally:
            record.msg = original_msg

        # Remove all ANSI characters if rich logging is disabled
        if not self.rich:
            msg = _ANSI.sub("", msg)

        return msg

    def _stylize(
        self,
        record: LogRecord,
    ) -> LogRecord:
        """Render *record*'s message as Rich markup if it opted in; leave it alone otherwise.

        A record that did not ask for markup never reaches the capture
        console, so nothing in it is parsed, substituted (``:emoji:``) or
        re-wrapped.
        """
        if not getattr(record, "markup", False):
            return record
        console = _capture_console(self.rich)
        with console.capture() as capture:
            console.print(
                record.msg,
                markup=True,
                emoji=getattr(record, "emoji", True),
                soft_wrap=True,
            )

        record.msg = capture.get()
        return record

    @property
    def rich(self) -> bool:
        """``True`` when Rich ANSI output is enabled; ``False`` strips ANSI sequences."""
        return self._rich

    @rich.setter
    def rich(self, flag: bool) -> None:
        self._rich = flag
