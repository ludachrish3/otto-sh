"""Otto's real sinks around a block, captured, and where frame text reached them.

The frame contract says a command frame never reaches a person: not the
console, not ``console.log`` or ``verbose.log``, not a record of otto's
loggers. :func:`watched_sinks` installs those sinks the way
:func:`otto.session.logs.install_logging` composes them, into a directory the
caller owns, with the shared Rich console writing to memory for the block; it
keeps every record otto's loggers emit while the block runs. After the block,
:meth:`Watch.findings` says where frame text built from given marker ids was
found, one finding for each marker in each place.

WHAT THE SINKS ARE READ FOR, AND WHAT NOT. They are read for otto's markers:
``__OTTO_<id>_`` built from a given id, and otto's fixed tokens
(``tests.conformance._framing.FIXED_TOKENS``), wherever they stand in a line.
They are not read for a status read-back (the Zephyr ``retval`` line) or the
statements otto types around a command: in a sink those are seen only where
they share a line with a marker. A command's value is read for both
(``tests.conformance._framing.framing_leak``).

The logger state is snapshotted and handed back by the suite's one isolation,
:func:`tests._fixtures.logger_state.preserved_logger_state`, so a block leaves
the process as it found it. Nothing is shared between processes: the directory
is the caller's and the console buffer is the block's own.

Every assertion here carries its own message, because pytest does not rewrite
assertions in this module.
"""

import contextlib
import dataclasses
import io
import logging
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from otto.console import CONSOLE
from otto.host.host import _HostFilter
from otto.invocation import current_policy, install_policy, reset_binding
from otto.logger import management
from tests._fixtures.logger_state import preserved_logger_state
from tests.conformance._framing import (
    SINK_FILES,
    Finding,
    frame_kinds,
    plain_text,
    unwrapped,
)
from tests.conformance._log import output_session, watching_records


def findings_in(place: str, text: str, ids: "Iterable[str]") -> "list[Finding]":
    """A finding for every distinct marker kind of otto's in *text*, read at *place*."""
    return [Finding(place, marker, quote, kind) for marker, kind, quote in frame_kinds(text, ids)]


def place_of(line: str) -> str:
    """The place a :meth:`Watch.leaks` line names: the text before its first ``": "``."""
    return line.partition(": ")[0]


@dataclass(frozen=True)
class KnownLeak:
    """A known product defect's frame leak, as a contract module's ``expected_frame_leak`` hook
    declares it: bounded, so it exempts only itself.

    A finding is the known leak when it is in one of :attr:`places` and
    :attr:`text` matches its marker and kind, or its quote when it has no
    marker (:meth:`covers`); any other finding of the item fails it as an
    unexpected leak, and an item where none is found fails as an expectation
    that did not hold.
    """

    reason: str
    """The defect, as the expected failure is reported."""

    places: "tuple[str, ...]"
    """Where it may be found: ``console``, ``console.log``, ``verbose.log``, ``record``,
    ``output record`` or ``value`` (a record's place matches by its first words)."""

    text: str
    """A regular expression a finding's marker and kind match (its quote, when it has no
    marker): which kind of frame text it is."""

    def covers(self, finding: Finding) -> bool:
        """Whether *finding* is this known leak.

        A marker finding is matched by its own matched text alone (the marker
        and, where it has one, its kind), never by the text quoted around it;
        only a finding with no marker is matched by its quote.
        """
        if finding.marker is None:
            named = finding.quote
        else:
            named = f"{finding.marker}{finding.kind}__" if finding.kind else finding.marker
        return (
            any(
                finding.place == place or finding.place.startswith(f"{place} ")
                for place in self.places
            )
            and re.search(self.text, named) is not None
        )


#: How long the exit drain waits for the listener, in seconds.
#:
#: Not the product's ``DRAIN_TIMEOUT_SECONDS``: that bounds how long a person
#: waits for a prompt, while this bounds a judgement. A chatty item on a loaded
#: xdist worker can take longer than the product's allowance to write its tail,
#: and a drain that gave up would fail that item only sometimes. A drain that
#: takes this long is a stuck sink, which is worth failing on.
_DRAIN_SECONDS = 30.0


class Watch:
    """What otto's sinks received during a :func:`watched_sinks` block; read it after the block."""

    def __init__(self) -> None:
        self._closed = False
        self._unfinished = False
        self._console = ""
        self._files: "dict[str, str]" = {}
        self._records: "list[logging.LogRecord]" = []

    def leaks(self, ids: "Iterable[str]") -> "list[str]":
        """:meth:`findings` as the lines a report prints, empty when none was found."""
        return [finding.line for finding in self.findings(ids)]

    def findings(self, ids: "Iterable[str]") -> "list[Finding]":
        """Every marker of otto's found in each place, frame text built from *ids* or a fixed token.

        One finding per distinct marker per place, so a second marker beside
        an expected one is never hidden behind it. The console text is judged
        with ANSI and Rich's line wrapping removed. A record of otto's
        loggers is judged at INFO and above; a command output record
        (:func:`~tests.conformance._log.output_session`) at every level,
        because the host log is where a frame in a value would surface.
        """
        if self._unfinished:
            raise RuntimeError(
                "Watch.leaks(): the watched_sinks block did not finish, so nothing was read"
            )
        if not self._closed:
            raise RuntimeError("Watch.leaks() is read after the watched_sinks block, not inside it")
        ids = frozenset(ids)
        # Rich wraps a long message onto continuation lines indented to the
        # message column; joining them (``unwrapped``) holds while the console
        # renders at INFO with no time column (``watched_sinks`` installs it so).
        texts = [("console", unwrapped(plain_text(self._console)))]
        texts += [(name, self._files[name]) for name in SINK_FILES]
        for record in self._records:
            output = output_session(record) is not None
            if not output and record.levelno < logging.INFO:
                continue
            kind = "output record" if output else "record"
            texts.append(
                (
                    f"{kind} {record.name} {record.levelname}",
                    f"{record.getMessage()}\n{getattr(record, 'relayed', '')}",
                )
            )
        return [finding for place, text in texts for finding in findings_in(place, text, ids)]


@contextlib.contextmanager
def _console_in_memory() -> "Iterator[io.StringIO]":
    """Point the shared Rich console at an in-memory stream for the block, then back.

    ``Console.file`` is Rich's supported setter for where a console writes;
    every console handler otto installs renders through this one console.
    """
    saved = CONSOLE._file
    stream = io.StringIO()
    CONSOLE.file = stream
    try:
        yield stream
    finally:
        CONSOLE._file = saved


@contextlib.contextmanager
def watched_sinks(directory: Path) -> "Iterator[Watch]":
    """Install otto's console, both log files and the host filter into *directory*; watch them.

    The same product calls :func:`otto.session.logs.install_logging` makes,
    in its order, without composing projects: the suite's projects declare no
    ``[logging.levels]`` a block depends on. On exit the queue is drained (a
    drain that gives up raises: the files would be judged short), then the
    console text and both files are read, and the logger state is restored.

    Refuses to start while otto's sinks are already live, naming their
    directory: a second fan-out would retire the first. *directory* must not
    already hold ``console.log`` or ``verbose.log``: the product opens both
    with ``mode="x"``, so a second block into one directory raises
    ``FileExistsError``. Give each block a fresh directory.
    """
    if management._sinks_are_live():
        live = management.verbose_log_path()
        raise RuntimeError(
            f"watched_sinks: otto's sinks are already live in "
            f"{live.parent if live is not None else live}; "
            f"a block cannot install its own beside them"
        )
    watch = Watch()
    records = watch._records
    # Judged under ``--show-commands``, the run that shows the most: host
    # commands and their output default to ``verbose.log`` alone, and a frame
    # that would reach the console only when they are shown is a leak all the
    # same. The caller's policy is kept otherwise and restored on exit.
    policy = dataclasses.replace(current_policy(), log_command_output=True)
    shown = install_policy(policy)
    try:
        # The console swap is outermost so it is undone after the listener stops:
        # a listener stopped by the restore flushes its tail into the buffer, not
        # onto the real stream.
        with _console_in_memory() as console, preserved_logger_state():
            management.install(log_level="INFO", output_dir=directory)
            management.attach_console_suppress_filter(_HostFilter())
            with watching_records(records.append, level=logging.DEBUG):
                try:
                    yield watch
                except BaseException:
                    watch._unfinished = True
                    raise
            drained = management.drain_log_queue(timeout=_DRAIN_SECONDS)
            if not drained:
                watch._unfinished = True
                raise RuntimeError(
                    f"watched_sinks: the log queue did not drain into {directory}; "
                    f"the captured files would be short"
                )
            watch._console = console.getvalue()
            watch._files = {name: (directory / name).read_text() for name in SINK_FILES}
            watch._closed = True
    finally:
        reset_binding(shown)
