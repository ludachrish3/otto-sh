"""Running gcov: which output form to ask for, with which options, and the local runner.

A gcov offers one of three output forms, and otto asks for the newest it
offers, in lcov 2.0's order: JSON, then intermediate text, then classic text.
:func:`choose_form` decides that from the capabilities
:func:`otto.host.toolchain_discovery.gcov_help_capabilities` reads off ``--help``,
and :func:`form_argv` decides the options that go with it.
:func:`run_argv` runs gcov as an argument list, with separate output
streams, under a deadline.
"""

import asyncio
import contextlib
import enum
import os
import posixpath
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path

from ...errors import OttoError
from ...host import process_stop
from ..merge.tracefile import SourceRecord


class GcovForm(enum.Enum):
    """The output form a gcov run is asked for."""

    JSON = "json"
    INTERMEDIATE = "intermediate"
    TEXT = "text"


def choose_form(capabilities: frozenset[str]) -> GcovForm:
    """Return the newest output form *capabilities* offer: JSON, intermediate, else text."""
    if "json-format" in capabilities:
        return GcovForm.JSON
    if "intermediate-format" in capabilities:
        return GcovForm.INTERMEDIATE
    return GcovForm.TEXT


def form_argv(form: GcovForm, capabilities: frozenset[str]) -> list[str]:
    """Return gcov's options for *form*, each only when *capabilities* offer it.

    In order: ``-b`` and ``-c`` (branch probabilities and counts); ``-x``
    (hashed output names) when offered, else ``-p`` (preserved paths), so
    two data files with one base name never write one output; ``-a`` (all
    blocks) for classic text; then the form's own flag, ``-i`` or
    ``--json-format``, the latter with ``--stdout`` when offered. lcov reads
    only long options as ``stdout``; reading ``-t`` as ``stdout`` too is
    otto's own extension, so an ``llvm-cov`` listing ``-t`` alone counts.
    """
    options = [
        flag
        for flag, capability in (("-b", "branch-probabilities"), ("-c", "branch-counts"))
        if capability in capabilities
    ]
    if "hash-filenames" in capabilities:
        options.append("-x")
    elif "preserve-paths" in capabilities:
        options.append("-p")
    if form is GcovForm.TEXT and "all-blocks" in capabilities:
        options.append("-a")
    if form is GcovForm.INTERMEDIATE:
        options.append("-i")
    if form is GcovForm.JSON:
        options.append("--json-format")
        if "stdout" in capabilities:
            options.append("--stdout")
    return options


class GcovOutputError(OttoError, ValueError):
    """A parser could not read gcov's output; the message is the reason."""


def absolute_source(name: str, base: str) -> str:
    """Return source *name* cleaned, relative names joined onto *base*.

    An absolute result is cleaned textually: repeated ``/`` collapse, ``.``
    components drop, ``x/..`` pairs resolve, a ``..`` at the root drops, and
    no trailing ``/`` is kept. Unlike ``posixpath.normpath``, a leading
    ``//`` becomes ``/``.

    A relative *base* (gcov's JSON ``current_working_directory`` under
    ``-fprofile-prefix-map``) gives a relative result, cleaned as lcov 2.0
    cleans it: ``mapped/build`` and ``../src/a.c`` give ``mapped/src/a.c``,
    and a ``..`` that would climb above the first component is kept.
    """
    joined = name if name.startswith("/") else f"{base}/{name}"
    if not joined.startswith("/"):
        return _clean_relative(joined)
    parts: list[str] = []
    for part in joined.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if parts:
                parts.pop()
            continue
        parts.append(part)
    return "/" + "/".join(parts)


def _clean_relative(path: str) -> str:
    """Return relative *path* cleaned by lcov 2.0's textual rules for a relative join."""
    path = path.replace("//", "/")
    while "/./" in path:
        path = path.replace("/./", "/")
    path = re.sub(r"/\.$", "/", path).removesuffix("/")
    for pair in (_INNER_PAIR, _NAMED_PAIR):
        while (cleaned := pair.sub("/", path, count=1)) != path:
            path = cleaned
    return _HEAD_PAIR.sub("./", path, count=1)


# ``/<dir>/../`` anywhere but the head; the second form skips names that begin with ``.``.
_INNER_PAIR = re.compile(r"/[^/]+/\.\./")
_NAMED_PAIR = re.compile(r"/[^/.][^/]+/\.\./")
# ``<dir>/../`` at the head of a relative path.
_HEAD_PAIR = re.compile(r"^[^/.][^/]+/\.\./")


def search_start(data_dir: str) -> str:
    """Return where the source search starts for a data file in *data_dir*.

    A libtool build keeps its objects in ``.libs`` beside the sources, so a
    trailing ``.libs`` is dropped from the directory's name, as lcov 2.0
    drops it.
    """
    return absolute_source(data_dir.removesuffix(".libs"), "/")


def source_base(start: str, names: Iterable[str]) -> str:
    """Return the directory the relative source *names* of one data file resolve against.

    *start* is the data file's directory, a trailing ``.libs`` dropped
    (:func:`search_start`). A compiler that records no compile directory
    (clang, and GCC before 9) leaves the base to be found: it is that
    directory or the first of its ancestors under which every relative name
    exists, else the nearest with the fewest missing, as lcov 2.0 finds it.
    With no relative name, or with the sources gone, that directory is the base.
    """
    start = search_start(start)
    relative = {name for name in names if not name.startswith("/")}
    best, best_missing = start, len(relative) + 1
    base = start
    while relative:
        missing = sum(not Path(absolute_source(name, base)).exists() for name in relative)
        if missing == 0:
            return base
        if missing < best_missing:
            best, best_missing = base, missing
        parent = posixpath.dirname(base)
        if parent == base:
            break
        base = parent
    return best


def resolve_sources(by_name: dict[str, SourceRecord], base: str) -> dict[str, SourceRecord]:
    """Return *by_name*, records keyed by the source name gcov wrote, keyed by resolved path.

    Within one gcov output two spellings of one file (``a.c`` and ``./a.c``)
    are one source: the later spelling's record replaces the earlier, as
    lcov 2.0 keeps one of them rather than adding them. Records of separate
    outputs still add (:func:`otto.coverage.merge.tracefile.merge_records`).
    """
    resolved: dict[str, SourceRecord] = {}
    for name, record in by_name.items():
        path = absolute_source(name, base)
        resolved[path] = replace(record, path=path)
    return resolved


@dataclass(frozen=True)
class ProcessOutput:
    """What one process wrote and how it ended."""

    stdout: str
    stderr: str
    returncode: int
    timed_out: bool = False
    """Whether the deadline stopped the process; the streams then hold what it wrote by then."""


# How long the streams are drained after a stopped process before what was
# read is returned.
_DRAIN_AFTER_STOP = 2.0
_READ_CHUNK = 65536


async def _read_all(stream: asyncio.StreamReader, into: bytearray) -> None:
    """Append everything *stream* yields to *into*, so a cancelled read keeps what it read."""
    while chunk := await stream.read(_READ_CHUNK):
        into.extend(chunk)


async def _stop_group(stoppable: process_stop.LocalStoppable, *, what: str) -> None:
    """Stop *stoppable*'s process group, bounded and shielded, then ``KILL`` what is left.

    The stop waits on the leader alone; a member that outlives it, or that
    survives a leader which had already exited before the stop, is killed:
    nothing of a gcov run is meant to outlive the call.
    """
    await process_stop.stop_local_session_group(stoppable, what=what)
    # A group that cannot be signalled (it is gone, or no longer ours) holds nothing of the run.
    with contextlib.suppress(OSError):
        stoppable.kill_group()


def _raise_failed(tasks: Iterable["asyncio.Future[None]"]) -> None:
    """Raise the exception of the first of the finished *tasks* that failed."""
    for task in tasks:
        if not task.cancelled() and (exc := task.exception()) is not None:
            raise exc


async def run_argv(argv: list[str], *, cwd: Path, deadline: float) -> ProcessOutput:
    """Run *argv* in *cwd* with ``LC_ALL=C`` and return its streams and status.

    *deadline* is a value of the running loop's ``time()``. A run whose
    streams have not both ended by then (the process still runs, or a
    member of its process group still holds its output) has its process
    group stopped, and the result carries ``timed_out`` and the output read
    so far. Streams decode as UTF-8, with undecodable bytes kept as
    surrogate escapes. A failing stream read, a cancellation or any other
    exception stops the process group first, then propagates. Every stop
    is bounded and shielded (``otto.host.process_stop.stop_local_session_group``)
    and also kills group members that outlive the process itself, so
    nothing outlives the call.
    """
    loop = asyncio.get_running_loop()
    group = await process_stop.spawn_local_group(
        argv,
        cwd=cwd,
        env={**os.environ, "LC_ALL": "C"},
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    proc = group.process
    stoppable = process_stop.LocalStoppable(proc, group.leader_exited)
    what = f"stop {argv[0]}"
    stdout, stderr = bytearray(), bytearray()
    everything: list[asyncio.Future[None]] = []
    timed_out = False
    try:
        out_stream, err_stream = _output_pipes(proc, argv[0])
        readers = [
            asyncio.ensure_future(_read_all(out_stream, stdout)),
            asyncio.ensure_future(_read_all(err_stream, stderr)),
        ]
        leader = asyncio.ensure_future(_leader_exit(group.leader_exited))
        everything = [*readers, leader]
        done, pending = await asyncio.wait(
            everything,
            timeout=max(0.0, deadline - loop.time()),
            return_when=asyncio.FIRST_EXCEPTION,
        )
        _raise_failed(done)
        if pending:
            timed_out = True
            await _stop_group(stoppable, what=what)
            done, _ = await asyncio.wait(readers, timeout=_DRAIN_AFTER_STOP)
            _raise_failed(done)
    except BaseException:
        await _stop_group(stoppable, what=what)
        raise
    finally:
        for task in everything:
            task.cancel()
        await asyncio.gather(*everything, return_exceptions=True)
        group.transport.close()
    returncode = proc.returncode
    return ProcessOutput(
        stdout.decode("utf-8", "surrogateescape"),
        stderr.decode("utf-8", "surrogateescape"),
        -1 if returncode is None else returncode,
        timed_out=timed_out,
    )


def _output_pipes(proc: asyncio.subprocess.Process, name: str) -> list[asyncio.StreamReader]:
    """Return *proc*'s standard output and standard error readers, in that order."""
    if proc.stdout is None or proc.stderr is None:  # never: both are piped
        raise RuntimeError(f"{name} started without output pipes")
    return [proc.stdout, proc.stderr]


async def _leader_exit(leader_exited: asyncio.Event) -> None:
    """Return once the process itself has exited."""
    await leader_exited.wait()
