"""Shared helpers that command modules and the runtime both import.

Among others: the :class:`Status` enum, the CLI overlays (:class:`Arg`,
:class:`Opt`, ``Exclude``), :func:`cli_exposed` and :func:`cli_hidden`, path anchoring
(:func:`anchor_path`), path-list reading and
``OTTOPATH``'s kept spelling (:func:`ottopath_entries`), the
``cache_ttl`` and ``max_stale`` grammar (:func:`parse_cache_ttl`,
:func:`parse_max_stale`), the monitor
collection-interval floor (:data:`MIN_INTERVAL_SECONDS`), list-option
splitting and completion helpers, the dry-run headlines, deadline polling
(:func:`wait_for`, :func:`wait_for_async`), write-then-rename
(:func:`atomic_write_bytes`), the real-directory test of every deleting walk
(:func:`is_real_dir`), and a stdout only the answer reaches
(:func:`answer_channel`).
"""

import contextlib
import functools
import inspect
import math
import os
import re
import sys
import time
import types
from collections.abc import Awaitable, Callable, Coroutine, Generator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path, PurePath
from typing import (
    TYPE_CHECKING,
    Any,
    Generic,
    Literal,
    TextIO,
    TypeVar,
    Union,
    get_args,
    get_origin,
    overload,
)

from typing_extensions import final, override

from .errors import OttoError

if TYPE_CHECKING:
    import asyncio

__all__ = ["Arg", "AwaitableContext", "Exclude", "Opt", "Status", "cli_exposed", "cli_hidden"]


@overload
def as_utc(value: datetime) -> datetime: ...
@overload
def as_utc(value: None) -> None: ...
def as_utc(value: datetime | None) -> datetime | None:
    """Apply otto's naive-means-UTC convention: the ONE place it is decided.

    ``None`` (an absent optional timestamp) stays ``None``.

    A naive *value* is read as UTC; an aware one is returned unchanged, its
    offset preserved (never converted), so the same instant stays the same
    instant and only a naive value gains a ``tzinfo``.
    """
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


@overload
def utc_instant(value: datetime) -> datetime: ...
@overload
def utc_instant(value: None) -> None: ...
def utc_instant(value: datetime | None) -> datetime | None:
    """Return the UTC instant a timestamp names: the ONE way to compare two of them.

    ``None`` stays ``None``; a naive *value* is read as UTC (:func:`as_utc`).
    Python compares two datetimes that share one ``tzinfo`` by wall time and
    ignores ``fold``, so across a DST fall-back two ``ZoneInfo`` values an
    hour apart compare equal, and a later wall time can be the earlier
    instant. Converting both to UTC first compares the instants. Use it to
    compare, never to store: :func:`as_utc` keeps the offset a value carries.
    """
    if value is None:
        return None
    return as_utc(value).astimezone(timezone.utc)


def passwd_name(uid: int) -> str | None:
    """Return the name of *uid*'s passwd entry, or ``None`` when it has none.

    The one guarded lookup of an account name, under both of otto's answers
    about who runs it (:func:`process_user`, :func:`invoking_user_label`). A
    uid with no entry is ``docker run -u 12345:12345``'s.
    """
    import pwd

    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return None


def process_user() -> str | None:
    """Return the user this process, and every shell it spawns, runs as; ``None`` if nameless.

    Decided by the effective uid, never the environment: a ``USER`` or
    ``LOGNAME`` left over from another account (``su`` to root keeps them)
    names someone the shells are not.
    """
    return passwd_name(os.geteuid())


def invoking_user_label() -> str:
    """Return the name to label otto's work with: the person running it, else ``anon``.

    For attribution only (a reservation holder, a compose project's suffix,
    a coverage tester), never for an identity a shell has:
    :func:`getpass.getuser`'s rule, the first of ``LOGNAME``, ``USER``,
    ``LNAME`` and ``USERNAME`` set in the environment, else the real uid's
    passwd entry (:func:`passwd_name`); ``anon`` when neither names anyone.
    """
    for variable in ("LOGNAME", "USER", "LNAME", "USERNAME"):
        if name := os.environ.get(variable):
            return name
    return passwd_name(os.getuid()) or "anon"


def anchor_path(value: Path, root: Path, *, quote: bool = True) -> Path:
    """Expand ``~``, then anchor a still-relative path to *root*.

    ``settings.toml`` is committed and shared team-wide, so a CWD-relative
    value in it can never resolve stably. Absolute paths (including
    ``~``-rooted ones, already expanded here) pass through untouched.

    Deliberately does not ``resolve()``: that would collapse symlinks and
    change path identity for projects reached through symlinked checkouts.

    Raises:
        ValueError: *value*'s ``~`` cannot be expanded (``~nosuchuser/...``,
            or no home directory at all). ``expanduser`` raises ``RuntimeError``
            there; a ``ValueError`` is what a pydantic validator turns into a
            settings error naming the field, and what tolerant readers catch.
            The message quotes *value* unless *quote* is false, which a
            backend config model's validator passes: its message is shown to
            the user verbatim, and a configured value is never echoed.
    """
    try:
        value = value.expanduser()
    except RuntimeError as e:
        what = str(value) if quote else "its leading '~'"
        raise ValueError(f"cannot expand {what}: {e}") from e
    return value if value.is_absolute() else root / value


# Path-list env vars (e.g. OTTOPATH) separate entries with os.pathsep
# (':' on POSIX, ';' on Windows), like PATH and PYTHONPATH. A comma is an
# ordinary path character. ottopath_entries splits with this pattern; the
# console-script shim and the completion cache split the same variables the
# same way, so all three agree.
_PATH_LIST_SEP = re.compile(re.escape(os.pathsep))


TEMPLATE_SUFFIX = ".jsonnet"
"""The suffix of a Jsonnet template file, dot included: THE decision of what is a template.

A ``jsonnet`` lab source's entry files (``otto.labs.sources.JSONNET_FILE_RULE``)
and a json inventory's templated path (``otto.inventory.JsonInventory.templated``)
both read it. It lives here rather than in ``otto.templating``, which owns
the rendering, because every surface that reads lab sources already loads
this module and importing the templating package there would cost each of
them file operations.
"""


def refuse_empty_entry(value: object, *, expected: str) -> object:
    """Refuse a path-list option holding an empty string, which would read as its anchor.

    An empty entry anchored by :func:`anchor_path` names the anchor directory
    itself (a project root, say), which no one writes on purpose. A config
    model's ``mode="before"`` validator over a path-list option calls it;
    *expected* says what an entry should name. Anything else passes through.

    Raises:
        ValueError: *value* is a list or tuple with an empty-string entry.
    """
    if isinstance(value, (list, tuple)) and any(entry == "" for entry in value):
        raise ValueError(f"an entry is empty; name {expected}")
    return value


def kept_path_spelling(entry: str) -> str:
    """Return the spelling otto keeps for a root: ``~`` expanded, a relative one joined to the cwd.

    Nothing else changes: ``..`` and symlinks stay exactly as written.
    ``os.path.abspath`` would fold ``<link>/..`` lexically, naming a different
    directory than the filesystem does. The stdlib-only console-script shim
    mirrors this function byte for byte (``otto._shim_complete``), hence
    ``os.path`` rather than ``pathlib``.
    """
    path = os.path.expanduser(entry)  # noqa: PTH111
    return path if os.path.isabs(path) else os.path.join(os.getcwd(), path)  # noqa: PTH109, PTH117, PTH118


_CLOCK_REALTIME_COARSE = 5
"""Linux's ``CLOCK_REALTIME_COARSE`` id (``<linux/time.h>``), which :mod:`time` does not name."""


def file_clock_ns() -> int:
    """Return now on the clock a file's mtime is stamped from, never later than that clock.

    Linux stamps a written file from the coarse realtime clock: the last
    tick, up to a tick behind :func:`time.time_ns`. A bootstrap start read
    from the fine clock would date a file written just after it, in the same
    tick, as written before it (an edit the bootstrap may not have loaded,
    stored as if it had); read from the coarse clock, every later write is
    dated at or after it. A file written in the same tick just before the
    start is dated at it too, and is stored as unknown: one more rebuild,
    the safe side. Elsewhere, or where that clock cannot be read, the fine
    clock.
    """
    if sys.platform == "linux":
        try:
            return time.clock_gettime_ns(_CLOCK_REALTIME_COARSE)
        except OSError:
            pass
    return time.time_ns()


@functools.cache
def root_key(path: str) -> str:
    """Return the comparison key of a root in its kept spelling: its ``os.path.realpath``.

    Used only to compare roots (a repeated root, ``otto init``'s "already on
    ``OTTOPATH``" check) and to key the workspace home, never to load or to
    hand to a child. Cached, so each root is resolved once per
    process however many times the env settings are built (``realpath`` costs
    one ``lstat`` per path component); ``otto.bootstrap.invalidate`` clears it
    with the rest of the cached composition state.
    """
    return os.path.realpath(path)


def collapse_path_list(entries: list[str]) -> list[str]:
    """Drop every entry naming the same directory as an earlier one; the first keeps its spelling.

    Two entries are the same when their :func:`root_key` agree. That key is
    only compared, never kept or passed on. A list of fewer than two entries is
    returned as is, so the common one-root workspace resolves nothing here.
    """
    if len(entries) <= 1:
        return list(entries)
    seen: set[str] = set()
    kept: list[str] = []
    for entry in entries:
        key = root_key(entry)
        if key not in seen:
            seen.add(key)
            kept.append(entry)
    return kept


def ottopath_entries(value: str) -> list[str]:
    """Return the roots an ``OTTOPATH`` value names: split, kept spelling, repeats collapsed."""
    return collapse_path_list([kept_path_spelling(e) for e in _PATH_LIST_SEP.split(value) if e])


def is_real_dir(path: Path) -> bool:
    """Whether *path* is a directory itself, not a symlink to one.

    The one rule for what a deleting walk may enter or empty: the cache
    maintenance passes under otto's home and the ``--log-days`` prune of the
    xdir. Following a symlinked directory would let either reach files outside
    the tree it was asked to tend.
    """
    return path.is_dir() and not path.is_symlink()


def resolved_path(path: Path) -> Path | None:
    """Return *path* resolved, symlinks collapsed; ``None`` when it cannot name a file.

    The one rule for which file a path names, for the checks that judge a
    file by what it is rather than how it is spelled: the protected-file
    catalog (``otto.inventory.config.ProtectedPaths``) and the Jsonnet import
    roots (``otto.templating.imports``). A NUL byte (``ValueError``), a
    symlink loop (``RuntimeError`` before Python 3.13, ``OSError`` from it)
    or any other resolution failure names no file.
    """
    try:
        return path.resolve(strict=False)
    except (ValueError, RuntimeError, OSError):
        return None


def is_under(path: PurePath, base: PurePath) -> bool:
    """Whether *path* is *base* or lies beneath it, comparing COMPONENTS.

    The one containment rule for paths otto has already spelled the way it
    means them (resolved, normalized or anchored; this compares, it does not
    resolve). Not a string prefix test: ``/var/lib/app`` does not contain
    ``/var/lib/application/x``. A check that must exclude *base* itself
    (strictly inside) is a different rule and says so at its site.
    """
    return path == base or base in path.parents


def _current_umask() -> int:
    """Return the process umask without changing it, where the platform allows.

    Linux reports it in ``/proc/self/status``. Elsewhere the only reading is
    ``os.umask``'s set-and-restore, which leaves a brief window in which
    another thread's file creation would see umask 0o077, never a wider one.
    """
    try:
        with Path("/proc/self/status").open(encoding="ascii") as status:
            for line in status:
                if line.startswith("Umask:"):
                    return int(line.split()[1], 8)
    except (OSError, ValueError, IndexError):
        pass
    previous = os.umask(0o077)
    os.umask(previous)
    return previous


def atomic_write_bytes(
    path: Path,
    payload: bytes,
    *,
    preserve: "os.stat_result | None" = None,
    pending: "set[str] | None" = None,
    exclusive: bool = False,
    follow_umask: bool = False,
) -> None:
    """Replace *path*'s content with *payload*: a reader sees the old file or the new, never a mix.

    The one write-then-rename sequence otto uses for a file other processes
    read: a UNIQUE temporary in the destination's directory (two writers
    never share a temp name, and ``os.replace`` is atomic only within one
    filesystem), every byte written (a short write is resumed), ``fsync``
    before the rename so a crash cannot leave an empty file in place, then
    ``os.replace``. A symlinked *path* is replaced at its target, so the link
    survives. On any failure, ``KeyboardInterrupt`` included, the temporary
    is removed and the original file is untouched. The parent directory must
    exist.

    The new file is mode 0600 (what ``mkstemp`` creates) unless *preserve*,
    the original file's ``stat``, is given: then its mode is kept, and its
    owner too when this process is root.

    *follow_umask*: for a file written for other people and tools (an
    export), not a private one. A new file gets the mode ``open()`` would
    give it (``0o666`` less the process umask), and an existing one keeps its
    own mode (and owner when root), as writing it in place would: an
    overwrite never tightens it. *preserve*, when given, wins.

    *pending*: a set the temporary's name sits in while it exists, for a
    caller that may leave by ``os._exit`` mid-write and must remove the
    temporary first. No caller passes it now; it goes with its mirror
    (``otto.atomic_file.write_then_rename``), whose differential test drives
    both, in one change.

    *exclusive*: create *path* only if it does not exist. The complete
    temporary is hard-linked into place, which fails rather than replaces
    when *path* exists, so of two racing writers exactly one wins and the
    other gets ``FileExistsError`` (and can read the winner's content).

    Raises:
        FileExistsError: *exclusive* and *path* already exists.
        OSError: the temporary cannot be created, written or renamed.
    """
    import tempfile  # off the import path of the many modules that never write a file

    target = Path(os.path.realpath(path))
    mode: "int | None" = None
    if preserve is None and follow_umask:
        try:
            preserve = target.stat()
        except FileNotFoundError:
            mode = 0o666 & ~_current_umask()
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    if pending is not None:
        pending.add(tmp_name)
    try:
        try:
            view = memoryview(payload)
            while view:
                view = view[os.write(fd, view) :]
            os.fsync(fd)
            if mode is not None:
                os.fchmod(fd, mode)
            if preserve is not None:
                os.fchmod(fd, preserve.st_mode & 0o7777)
                if os.geteuid() == 0:
                    os.fchown(fd, preserve.st_uid, preserve.st_gid)
        finally:
            os.close(fd)
        if exclusive:
            os.link(tmp_name, target)
            Path(tmp_name).unlink()
        else:
            Path(tmp_name).replace(target)
    except BaseException:
        # Including KeyboardInterrupt: a temporary left beside the file is
        # litter every later reader of the directory has to ignore.
        with contextlib.suppress(OSError):  # the original error is the one to report
            Path(tmp_name).unlink()
        raise
    finally:
        if pending is not None:
            pending.discard(tmp_name)


_TTL = re.compile(r"\A(?:0|([1-9]\d*)([mhd]))\Z")
"""``\\Z``, not ``$``: ``$`` also matches before a trailing newline, so ``"24h\\n"``
would parse — and a settings value with a stray newline must be refused, not guessed at."""

_TTL_UNIT = {"m": timedelta(minutes=1), "h": timedelta(hours=1), "d": timedelta(days=1)}


@contextlib.contextmanager
def answer_channel() -> Generator[TextIO, None, None]:
    """Send this process's stdout to ``/dev/null`` for good; yield a stream to the original.

    For a process whose stdout another one reads: a shell's TAB, or a parent
    waiting on a child's answer. What user code prints — on import, during
    the run, or at exit (an ``atexit`` handler, interpreter shutdown) — goes
    to ``/dev/null``; only what is written to the yielded stream reaches the
    reader. fd 1 is never given back: a print after the answer would land
    behind it in the reader's pipe. The stream is closed on exit.

    An in-process caller under pytest reads the answer with ``capfd``, whose
    teardown also gives the test process its fd 1 back; without fd-level
    capture the rest of the session's stdout would go to ``/dev/null``.
    """
    sys.stdout.flush()
    out = os.dup(1)
    point_at_devnull(1)
    with os.fdopen(out, "w", encoding="utf-8") as channel:
        yield channel


def point_at_devnull(fd: int) -> None:
    """Make descriptor *fd* write to ``/dev/null`` from now on."""
    devnull = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(devnull, fd)
    finally:
        os.close(devnull)


def parse_cache_ttl(text: str, *, setting: str = "cache_ttl") -> timedelta:
    """``"24h"`` → 24 hours; ``"0"`` → no caching (spec §9.5). Units: ``m``, ``h``, ``d``.

    *setting* is the key being parsed, named in every error: the grammar is
    shared with :func:`parse_max_stale`, whose errors must name ``max_stale``.

    Lives here, beside :func:`anchor_path` and for the same reason, rather than
    in the inventory package or beside the inventory record:
    :class:`~otto.models.settings.InventoryConfigSpec` validates ``cache_ttl``
    at the settings boundary on every command, a boundary model may not import
    a runtime package, and :mod:`otto.models.inventory` is built from the host
    specs, which would put the host classes on every command that reads
    settings. Deliberately narrow: no leading zeros, no whitespace, no
    fractions, no week/second units — one spelling per duration, so two
    settings files that mean the same thing look the same.

    Every rejection is a ``ValueError``, including an out-of-range one. The
    grammar admits arbitrarily many digits but ``timedelta`` does not, and an
    ``OverflowError`` escaping here would sail through every caller's
    ``except ValueError`` (the pydantic validator, ``load_user_settings``,
    ``build_inventory``) and reach the user as a bare traceback naming no file.
    """
    m = _TTL.match(text)
    if m is None:
        raise ValueError(f"{setting} must be '0' or <n>m / <n>h / <n>d, got {text!r}")
    if m.group(1) is None:
        return timedelta(0)
    try:
        return int(m.group(1)) * _TTL_UNIT[m.group(2)]
    except OverflowError as e:
        raise ValueError(f"{setting} {text!r} is out of range: {e}") from e


def parse_max_stale(*, text: str | None) -> timedelta | None:
    """Parse a backend's ``max_stale`` setting; ``None`` (not set) means no stale data at all.

    The same grammar as ``cache_ttl`` (:func:`parse_cache_ttl`), with the
    errors naming ``max_stale``. A backend that raises
    :class:`~otto.inventory.errors.InventoryUnreachableError` passes the result
    as its ``max_stale``: the snapshot cache then serves an expired snapshot
    during an outage only while its total age is at most this. Exported as
    :func:`otto.inventory.parse_max_stale`, the spelling backend authors use.

    Raises:
        ValueError: *text* is not in the grammar, or is out of range.
    """
    return None if text is None else parse_cache_ttl(text, setting="max_stale")


MIN_INTERVAL_SECONDS: float = 1.0
"""The monitor collection-interval floor — one home for the constant and the check.

An interval below one second is not meaningful in practice: a host must be
given time to answer every query in the interval without being taxed by the
polling itself. The floor is enforced where a *human* names an interval — the
CLI, the library, the pytest plugin — and NOT in
:class:`~otto.monitor.collector.MetricCollector`, which is the mechanism
rather than a knob: the monitor tests drive it at 0.01-0.2s against fake
hosts, where no real host is ever polled.
"""


def validate_interval(*, seconds: float) -> float:
    """Return *seconds*, or raise ``ValueError`` if it is below the floor.

    The one home for the refusal's wording. It names no field and no flag,
    and avoids the bare word "monitor", which a CLI's field-to-flag spelling
    would rewrite as ``--monitor``: each caller wraps the text in its own
    field-named error.
    """
    if seconds < MIN_INTERVAL_SECONDS:
        raise ValueError(
            f"interval must be at least {MIN_INTERVAL_SECONDS}s, got {seconds}s — "
            "a host needs time to answer every query in the interval without being "
            "taxed by the polling itself."
        )
    return seconds


MAX_DURATION_SECONDS: float = 366 * 24 * 3600
"""The longest run a monitor duration may name: one year (a leap year's worth)."""


def validate_duration(*, seconds: float) -> float:
    """Return *seconds*, or raise ``ValueError`` if it is not a usable run length.

    The one home for the refusal's wording. A duration must be finite, above
    zero and at most :data:`MAX_DURATION_SECONDS`. Like
    :func:`validate_interval` it names no flag: each caller wraps the text in
    its own field-named error.
    """
    if not math.isfinite(seconds) or seconds <= 0 or seconds > MAX_DURATION_SECONDS:
        raise ValueError(
            "duration must be a finite number of seconds above 0 and at most one year, "
            f"got {seconds}"
        )
    return seconds


def run_length_text(seconds: float) -> str:
    """Render a run length compactly, the one way every line that names one says it.

    Under a minute as given, else in whole minutes or hours and minutes.

    >>> from otto.utils import run_length_text
    >>> run_length_text(0.5), run_length_text(45), run_length_text(600), run_length_text(5400)
    ('0.5s', '45s', '10m', '1h30m')
    """
    if seconds < 60:  # noqa: PLR2004 — a minute
        return f"{max(0.0, seconds):g}s"
    total = round(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h{minutes:02d}m" if minutes else f"{hours}h"
    return f"{minutes}m{secs:02d}s" if secs else f"{minutes}m"


def compile_host_pattern(text: str) -> "re.Pattern[str]":
    """Compile a host-id selection regex, or raise ``ValueError`` naming it.

    The message names no field or flag: each caller wraps the ``ValueError``
    in its own field-named error.
    """
    try:
        return re.compile(text)
    except re.error as exc:
        raise ValueError(f"host pattern {text!r} is not a valid regex: {exc}") from exc


def ellipsize(text: str, cap: int) -> str:
    """Return *text* if it fits in *cap* characters, else its first *cap* and ``…``.

    >>> ellipsize("abcdef", 3)
    'abc…'
    >>> ellipsize("abc", 3)
    'abc'
    """
    return text if len(text) <= cap else text[:cap] + "…"


ESCAPE_SEQUENCE = (
    r"\x1b(?:"
    r"\[[0-?]*[ -/]*[@-~]"  # control sequence: parameters, intermediates, a final byte
    r"|\][^\x07\x1b\x18\x1a\n]*(?:\x07|\x1b\\)"  # operating system command, to BEL or ST
    r"|[ -/]+[0-~]"  # intermediates and a final byte (a character-set choice)
    r"|[0-Z\\^-~]"  # any other two-byte escape
    r")"
)
"""One terminal escape sequence in its 7-bit form, after ECMA-48 and ECMA-35.

A control sequence's parameter bytes are ``0x30`` to ``0x3F``, which takes in
the private markers (``?`` in ``ESC [ ? 2004 h``) with the digits.

Where a sequence is cut short or never ends, the text after it is kept. The
two-byte arm leaves ``[`` and ``]`` out, so a control sequence or a title cut
short loses nothing after it. A
title that CAN or SUB cancels, or that a line end interrupts, is not a title.
A device control string, and the
other strings that run to ST, lose their two-byte opener only: what they carry
stays, because a string that never ends would otherwise take a line with it.
The 8-bit forms (a lone ``0x9B``) are not read: that byte is also half of a
UTF-8 character. A stray ESC is still the start of a two-byte escape, and
takes the character after it.

A regular expression's source, with no group of its own to count: a pattern
that must allow sequences beside its own text embeds it
(:func:`strip_escape_sequences` is the reader for everything else).
"""
_ESCAPE_SEQUENCE_TEXT = re.compile(ESCAPE_SEQUENCE)
_ESCAPE_SEQUENCE_BYTES = re.compile(ESCAPE_SEQUENCE.encode("ascii"))


@overload
def strip_escape_sequences(text: str) -> str: ...
@overload
def strip_escape_sequences(text: bytes) -> bytes: ...
def strip_escape_sequences(text: str | bytes) -> str | bytes:
    r"""Return *text* without its terminal escape sequences, and with nothing else gone.

    The one answer to "what is an escape sequence" for a log line, a console's
    prompt and an echo: colours, cursor moves, mode switches, titles.

    >>> strip_escape_sequences("\x1b[31mred\x1b[0m")
    'red'
    >>> strip_escape_sequences(b"\x1b[?2004hvagrant@host:~$ ")
    b'vagrant@host:~$ '
    >>> strip_escape_sequences("\x1b]0;title\x07\x1b(Bplain \x1b=text")
    'plain text'
    """
    if isinstance(text, bytes):
        return _ESCAPE_SEQUENCE_BYTES.sub(b"", text)
    return _ESCAPE_SEQUENCE_TEXT.sub("", text)


def name_by_reason(reasons: dict[str, str]) -> str:
    """Name ids grouped by the reason each was left out: ``"a, b (R); c (Q)"``.

    The one formatter for a line that says which ids a selection dropped and
    why. Ids are sorted within a group; groups keep the order their reason is
    first seen in *reasons*.

    >>> name_by_reason({"b": "R", "a": "R", "c": "Q"})
    'a, b (R); c (Q)'
    """
    groups: dict[str, list[str]] = {}
    for ident, reason in reasons.items():
        groups.setdefault(reason, []).append(ident)
    return "; ".join(f"{', '.join(sorted(ids))} ({reason})" for reason, ids in groups.items())


def split_on(values: list[str] | str, sep: str = ",") -> list[str]:
    """Split a string or list of strings on *sep* into a flat list.

    Args:
        values: A single *sep*-separated string, or a list of such strings.
        sep: The separator to split on.

    Returns:
        A flat list of the individual values.

    >>> split_on("a,b,c")
    ['a', 'b', 'c']
    >>> split_on(["a,b", "c,d"])
    ['a', 'b', 'c', 'd']
    >>> split_on("a+b", sep="+")
    ['a', 'b']
    >>> split_on("single")
    ['single']
    """
    all_values: list[str] = []

    match values:
        case str():
            return values.split(sep)

        case list():
            for value in values:
                all_values += split_on(value, sep)

            return all_values


def complete_separated_list(candidates: list[str], incomplete: str, sep: str = ",") -> list[str]:
    """Filter *candidates* for tab-completing one entry of a *sep*-separated option.

    Options like ``--lab a+b`` and ``--hosts x,y`` take a separator-joined value,
    which the shell hands to the completer as a single ``incomplete`` word.
    Complete only the final (in-progress) segment, keep the already-typed prefix
    intact, and drop candidates already present earlier in the list so completion
    never re-offers them.

    >>> complete_separated_list(["tech1", "tech2", "prod"], "tech")
    ['tech1', 'tech2']
    >>> complete_separated_list(["tech1", "tech2", "prod"], "tech1,te")
    ['tech1,tech2']
    >>> complete_separated_list(["tech1", "tech2", "prod"], "tech1+te", sep="+")
    ['tech1+tech2']
    """
    head, found, frag = incomplete.rpartition(sep)
    already = set(head.split(sep)) if found else set()
    prefix = head + found  # "" when the separator has not been typed yet
    return [prefix + c for c in candidates if c.startswith(frag) and c not in already]


_MARKER_EXPRESSION_KEYWORDS = frozenset({"and", "or", "not"})


def complete_marker_expression(candidates: list[str], incomplete: str) -> list[str]:
    """Complete the trailing identifier of a pytest ``-m`` expression; keep the head verbatim.

    ``smoke and not (sl`` → the head is everything up to and including the
    last whitespace or ``(`` (``smoke and not (``), the tail ``sl`` is what is
    being typed. Candidates are the marker names starting with the tail, each
    emitted as head plus name, in the order given; the expression keywords
    are never offered. Mirrored byte-for-byte by the completion shim
    (``otto._shim_complete``), so change both or neither.

    >>> complete_marker_expression(["slow", "smoke"], "smoke and s")
    ['smoke and slow', 'smoke and smoke']
    """
    cut = max(incomplete.rfind(" "), incomplete.rfind("\t"), incomplete.rfind("("))
    head, tail = incomplete[: cut + 1], incomplete[cut + 1 :]
    return [
        head + c for c in candidates if c.startswith(tail) and c not in _MARKER_EXPRESSION_KEYWORDS
    ]


class WaitTimeoutError(OttoError, TimeoutError):
    """Raised by :func:`wait_for` / :func:`wait_for_async` when the budget expires.

    A dedicated subclass so callers can tell the helper's own expiry apart
    from a ``TimeoutError`` raised *by the predicate* (which propagates
    unchanged) — a bare ``except TimeoutError`` around a wait would conflate
    the two. OttoError-rooted per the codebase-wide raises convention
    (``tests/unit/test_error_base.py``), keeping ``TimeoutError`` as its
    stdlib root so both spellings catch it.
    """


def _render_on_timeout(on_timeout: str | Callable[[], str]) -> str:
    return on_timeout if isinstance(on_timeout, str) else on_timeout()


def _check_timeout(timeout: float) -> None:
    # NaN poisons both the expiry comparison and the sleep cap into silently
    # never firing — the same reason host.py's _validate_timeout rejects it.
    if math.isnan(timeout):
        raise ValueError("wait_for timeout must not be NaN")


def _interval_at(interval: float | Callable[[int], float], sleep_index: int) -> float:
    value = interval if isinstance(interval, int | float) else interval(sleep_index)
    # Rejects negatives and NaN in one comparison (asyncio.sleep would
    # silently treat a negative as 0 where time.sleep raises). Zero stays
    # legal: sleep(0) is a yield, the deliberate spelling of a tight poll
    # against an in-process condition (mock-backed tests rely on it).
    if not value >= 0:
        raise ValueError(
            f"wait_for interval must be non-negative, got {value!r} (sleep {sleep_index})"
        )
    return value


def wait_for(
    predicate: Callable[[], bool],
    timeout: float,
    *,
    interval: float | Callable[[int], float] = 0.1,
    probe_first: bool = True,
    on_timeout: str | Callable[[], str],
) -> None:
    """Poll *predicate* until it returns true, or raise :class:`WaitTimeoutError` at *timeout*.

    The one sanctioned spelling of poll-until-deadline (gate G6): expiry always
    raises :class:`WaitTimeoutError` (a ``TimeoutError`` subclass, so it stays
    distinguishable from a timeout raised by the predicate itself) with the
    rendered *on_timeout* message — there is no
    return-``False`` mode, because silent expiry is the defect class this
    replaces. Callers that genuinely want a boolean wrap the call in
    ``try/except WaitTimeoutError``.

    ``probe_first=True`` probes once *before* consulting the clock, so an
    already-exhausted budget still gets exactly one probe: a caller whose
    earlier phase consumed the whole budget landing right at the edge must not
    fail unprobed — one clean success is a success no matter what the clock
    says. ``probe_first=False`` sleeps one *interval* first, for conditions
    that cannot possibly hold at t=0 (e.g. waiting out a scheduled expiry).

    *interval* may be a callable mapping the 0-based index of the upcoming
    sleep to its duration, for ramped polls (probe fast while the condition
    usually turns true, back off after). The final sleep is capped to the
    remaining budget, with one last probe at the deadline edge — the total
    wall time never overshoots *timeout* by a full interval.

    *on_timeout* may be a callable rendering the message lazily, so the
    failure text can name the last-observed state; it is only invoked on
    expiry. Exceptions raised by *predicate* propagate unchanged — a probe
    that can detect "this can never succeed" (a dead child process, say)
    should raise, not return ``False``. A predicate that must hand a value
    back (the matched text, an opened connection) sets it via a
    closure-captured variable before returning ``True``.
    """

    def probe() -> bool:
        result = predicate()
        if inspect.isawaitable(result):
            # A coroutine object is truthy, so an async predicate handed to
            # the sync twin would report instant success — the silent-success
            # defect class this helper exists to kill. Close it (silencing
            # the never-awaited warning) and refuse loudly.
            if inspect.iscoroutine(result):
                result.close()
            raise TypeError("wait_for predicate returned an awaitable — use wait_for_async")
        return result

    _check_timeout(timeout)
    deadline = time.monotonic() + timeout
    if probe_first and probe():
        return
    sleeps = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise WaitTimeoutError(_render_on_timeout(on_timeout))
        time.sleep(min(_interval_at(interval, sleeps), remaining))
        sleeps += 1
        if probe():
            return


async def wait_for_async(
    predicate: Callable[[], bool | Awaitable[bool]],
    timeout: float,
    *,
    interval: float | Callable[[int], float] = 0.1,
    probe_first: bool = True,
    on_timeout: str | Callable[[], str],
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], Awaitable[None]] | None = None,
) -> None:
    """Async twin of :func:`wait_for`; awaits *predicate* if it returns an awaitable.

    Same shape and contract as :func:`wait_for` (see there for the
    ``probe_first`` / *interval* / *on_timeout* semantics); the clock is the
    running loop's (``loop.time()``), the sleep is ``asyncio.sleep``.

    *clock* and *sleep* replace those two, for a caller whose module keeps
    its own time seams so tests can run its waits on a virtual clock
    (:func:`otto.host.daemon.rescan_until_exited`).
    """
    # Here, not at the top: every command's help imports this module, and
    # only a caller already on an event loop reaches this line.
    import asyncio

    now = clock if clock is not None else asyncio.get_running_loop().time
    pause = sleep if sleep is not None else asyncio.sleep

    async def probe() -> bool:
        result = predicate()
        if inspect.isawaitable(result):
            return await result
        return result

    _check_timeout(timeout)
    deadline = now() + timeout
    if probe_first and await probe():
        return
    sleeps = 0
    while True:
        remaining = deadline - now()
        if remaining <= 0:
            raise WaitTimeoutError(_render_on_timeout(on_timeout))
        await pause(min(_interval_at(interval, sleeps), remaining))
        sleeps += 1
        if await probe():
            return


@contextlib.contextmanager
def suspended_alarm(*, charge_elapsed: bool = False) -> Generator[bool, None, None]:
    """Stop the real-time interval timer for the block, then put back what it had left.

    The one spelling of "quiesce an outer ``ITIMER_REAL`` (the ``SIGALRM``
    timer pytest-timeout's signal method arms), then restore it". Its
    callers:

    - :func:`nested_alarm`, a timer of the caller's own nested inside the
      outer one;
    - the bed host lease (``tests/_fixtures/_host_pool.py``), which queues
      off the per-test clock.

    One ``setitimer`` swap reads and disarms the old timer, so nothing can
    fire between the read and the disarm. The ``SIGALRM`` handler is left
    alone: a caller that swaps it restores it inside the block, so the outer
    timer is re-armed only after its own handler is back. An alarm the kernel
    delivered just before the swap, but Python has not yet handled, still
    reaches whichever handler is installed when it is handled.

    By default the block is free: the outer timer resumes with exactly what
    it had left. With *charge_elapsed* the block's wall time comes off the
    outer budget, as if the outer timer had kept running. A timer that would
    have expired in the meantime is re-armed for a millisecond, so it still
    fires.

    Yields whether it took the timer over. ``False`` (off the main thread,
    or a platform without ``setitimer``) means nothing was touched, and a
    caller that arms a timer of its own must not arm it either.
    """
    # Here, not at the top: every command's help imports this module.
    import signal
    import threading

    on_main_thread = threading.current_thread() is threading.main_thread()
    if not hasattr(signal, "setitimer") or not on_main_thread:
        yield False
        return
    started = time.monotonic()
    remaining, interval = signal.setitimer(signal.ITIMER_REAL, 0)
    try:
        yield True
    finally:
        if remaining > 0:
            if charge_elapsed:
                remaining = max(remaining - (time.monotonic() - started), 0.001)
            signal.setitimer(signal.ITIMER_REAL, remaining, interval)


@contextlib.contextmanager
def nested_alarm(
    seconds: float,
    on_alarm: "Callable[[int, types.FrameType | None], object]",
    *,
    charge_elapsed: bool = False,
) -> Generator[bool, None, None]:
    """Call *on_alarm* from ``SIGALRM`` if the block is still running after *seconds*.

    The one spelling of "a timer of my own inside whatever timer is already
    armed", used by a retried attempt's alarm (``otto.suite._retry``) and the
    collect child's cap (``otto.config.collected_tests``). The outer timer is
    set aside first (:func:`suspended_alarm`, which *charge_elapsed* is
    passed to), then *on_alarm* is installed and the timer armed. On the way
    out the order reverses: this timer is disarmed, the old handler put back,
    and only then the outer timer re-armed, so a pending alarm never reaches
    a half-restored handler (``SIG_DFL`` on ``SIGALRM`` kills the process).

    A budget the timer cannot represent (``1e300``, the plausible "disable
    it" idiom) runs the block unarmed rather than failing it. Yields whether
    the timer was armed: ``False`` off the main thread or without
    ``setitimer``, where the block runs unbounded.
    """
    import signal

    with suspended_alarm(charge_elapsed=charge_elapsed) as owned:
        if not owned:
            yield False
            return
        previous = signal.signal(signal.SIGALRM, on_alarm)
        try:
            armed = True
            try:
                signal.setitimer(signal.ITIMER_REAL, seconds)
            except (OverflowError, OSError, ValueError):
                armed = False
            yield armed
        finally:
            try:
                signal.setitimer(signal.ITIMER_REAL, 0)
            finally:
                # An alarm already pending as the timer is disarmed runs
                # *on_alarm* here and may raise: the old handler still comes
                # back before the outer timer is re-armed.
                signal.signal(signal.SIGALRM, previous)


def env_seconds(name: str) -> float | None:
    """Return environment variable *name* as a number of seconds; ``None`` when unset or empty.

    The one reading of a duration knob from the environment: surrounding
    space is ignored, and any other value must be a finite number greater
    than 0. Anything else raises :class:`~otto.errors.OttoError` naming the
    variable, rather than falling back silently.
    """
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not (math.isfinite(value) and value > 0):
        raise OttoError(f"{name}={raw!r} is not a number of seconds greater than 0")
    return value


def _get_literal_values(
    type_: Any,
) -> list[TypeVar]:

    origin = get_origin(type_)
    if origin is Literal:
        return list(get_args(type_))
    if origin is Union:
        values: list[TypeVar] = []
        for arg in get_args(type_):
            values += _get_literal_values(arg)
        return values
    raise ValueError(f"{type_} is {origin}, not a Literal or Union of Literals")


def annotation_is_subclass(annotation: object, base: "type | tuple[type, ...]") -> bool:
    """Return whether *annotation* is a real class deriving from *base* (a class or a tuple).

    The one check of a type annotation against a class. ``get_origin`` is
    read first, and only an annotation without one is asked
    ``isinstance(..., type)``: on Python 3.10 a generic alias (``list[X]``,
    ``dict[str, int]``) answers ``isinstance(..., type)`` ``True`` without
    being a class, and ``issubclass`` of one raises ``TypeError`` against an
    ``ABCMeta`` class, which a pydantic model before 2.11 is. A generic
    alias, a union, ``Annotated[...]`` or anything else that is not a class
    answers ``False``; a caller that wants a container's element reads
    ``get_args`` itself.

    >>> from otto.utils import annotation_is_subclass
    >>> annotation_is_subclass(bool, int), annotation_is_subclass(list[int], list)
    (True, False)
    """
    return (
        get_origin(annotation) is None
        and isinstance(annotation, type)
        and issubclass(annotation, base)
    )


def unwrap_optional(annotation: Any) -> Any:
    """Return the inner type of an ``X | None`` annotation, else the annotation.

    The one reading of an optional annotation. Both spellings are handled:
    ``types.UnionType`` (``X | None``) and ``typing.Union`` (``Optional[X]``).
    A union of several non-``None`` members is returned unchanged; only the
    ``X | None`` shape is unwrapped.

    >>> from typing import Optional
    >>> from otto.utils import unwrap_optional
    >>> unwrap_optional(Optional[bool]), unwrap_optional(int | None), unwrap_optional(int | str)
    (<class 'bool'>, <class 'int'>, int | str)
    """
    if get_origin(annotation) in (types.UnionType, Union):
        non_none = [arg for arg in get_args(annotation) if arg is not type(None)]
        if len(non_none) == 1:
            return non_none[0]
    return annotation


@final
@dataclass(frozen=True, kw_only=True)
class Arg:
    """CLI overlay: how a positional parameter's argument is PRESENTED. Imports no typer.

    The parameter's kind decides that it is an argument (see
    :ref:`cli-follows-signature`); this marker only describes it, and on a
    keyword-only parameter it is refused as a contradiction. A positional
    list parameter (``list[X]``, or a union containing it) is the verb's one
    variadic argument. ``elem_type`` overrides the CLI type (a scalar union's,
    or the variadic's element). ``name`` sets the displayed metavar (e.g.
    ``Arg(name="SOURCE")`` shows ``SOURCE`` in ``--help`` instead of the
    parameter's Python name).
    """

    elem_type: type | None = None
    name: str | None = None
    help: str | None = None
    remote_path: 'Literal["any", "dir"] | None' = None
    """Complete this parameter as a path on the remote host (None = local).

    ``"any"`` offers files and directories; ``"dir"`` offers directories only.
    Consumed by ``otto.cli.param_synth``, which attaches the remote-path
    completer; carries no typer import itself.
    """


@final
@dataclass(frozen=True, kw_only=True)
class Opt:
    """CLI overlay: how a keyword-only parameter's ``--option`` is PRESENTED. Imports no typer.

    The parameter's kind decides that it is an option, required when it has
    no default (see :ref:`cli-follows-signature`); this marker only describes
    it, and on a positional parameter it is refused as a contradiction.

    ``name`` overrides the synthesized flag (e.g. ``Opt(name="--dest")`` makes
    the CLI flag ``--dest`` regardless of the parameter's Python name); the
    value is still bound to the original Python parameter. When omitted, the
    flag defaults to ``--<param-name>`` as usual.
    """

    elem_type: type | None = None
    name: str | None = None
    short: str | None = None
    """A short alias (``"-r"``) added beside the long flag.

    The long flag is ``name`` when given, else the synthesized
    ``--<param-name>`` — so ``Opt(short="-r")`` on ``recursive`` yields
    ``--recursive`` and ``-r`` together, never ``-r`` alone. On a ``bool``
    parameter the synthesized long flag is written ``--recursive/--no-recursive``
    so the short alias never costs the option its auto-generated negative.
    """
    help: str | None = None
    min: float | None = None
    """Inclusive lower bound forwarded to click's numeric range, or None.

    Typer exposes only an inclusive ``min`` (no ``min_open``), so design the
    accepted range so an inclusive bound expresses it exactly.
    """
    remote_path: 'Literal["any", "dir"] | None' = None
    """Complete this option as a path on the remote host (None = local).

    ``"any"`` offers files and directories; ``"dir"`` offers directories only.
    Consumed by ``otto.cli.param_synth``, which attaches the remote-path
    completer; carries no typer import itself.
    """
    host_user: 'Literal["any", "direct"] | None' = None
    """Complete this option as a login the typed host declares (None = no completion).

    ``"any"`` offers every login (the verb replays proxy hops, or elevates to
    reach them); ``"direct"`` offers only logins with no proxy hop, for a verb
    that can only authenticate as the user. A ``--term`` typed before the
    cursor narrows to creds scoped to that protocol. Consumed by
    ``otto.cli.param_synth``; carries no typer import itself.
    """


class _Exclude:
    """Sentinel: drop a parameter from the CLI (filled with its default)."""

    __slots__ = ()


Exclude = _Exclude()
"""Mark a verb parameter ``Annotated[T, Exclude]`` to keep it off the CLI.

The command line never sets it, so the verb runs with the parameter's
default. Python callers still pass it as usual."""


DRY_RUN_HEADLINE = "dry run: no command body was run and no device was contacted"
"""First line of every seam-default dry-run block (``otto.cli.invoke``)."""

DRY_RUN_HEADLINE_PROBED = (
    "dry run: no command body was run; --probe opened a connection only, and ran no command"
)
"""Replaces :data:`DRY_RUN_HEADLINE` when ``--dry-run --probe`` actually dialed.

Kept beside its sibling precisely because the two say incompatible things about
device contact: the default headline's "no device was contacted" is FALSE once
``--probe`` opens a transport, and a reader reworking either line needs to see
both at once. ``--probe`` is a CLI flag with no library equivalent, so only
``otto.cli.invoke`` prints this one.
"""


_CliVerb = TypeVar("_CliVerb", bound=Callable[..., Any])
"""The decorated verb's own type, threaded through ``cli_exposed`` unchanged.

``cli_exposed`` only *stamps* attributes and hands the function straight back,
so it must be typed to say so. Returning a bare ``Callable[..., Any]`` instead
makes every decorated verb ``Any`` at its call sites, hiding real argument
errors from ``ty`` (and from an editor) across every host class -- which is
what ``ty``'s ``dynamic-function-decorator-return`` rule reports.
"""


@overload
def cli_exposed(fn: _CliVerb) -> _CliVerb: ...


@overload
def cli_exposed(
    fn: None = None,
    *,
    name: str | None = None,
    help_: str | None = None,
    success: str | None = None,
    output_dir: bool = True,
    dry_run_preview: bool = False,
    gate: bool | None = None,
) -> Callable[[_CliVerb], _CliVerb]: ...


def cli_exposed(
    fn: _CliVerb | None = None,
    *,
    name: str | None = None,
    help_: str | None = None,
    success: str | None = None,
    output_dir: bool = True,
    dry_run_preview: bool = False,
    gate: bool | None = None,
) -> _CliVerb | Callable[[_CliVerb], _CliVerb]:
    """Mark a host coroutine method for auto-exposure as an ``otto host`` subcommand.

    A method that is not overridden keeps all its marks, and so does a
    class's own verb under any decorator above this one. A replacement body,
    a method over a verb a class above defines, defaults to gated, scoped,
    no preview, and an output directory; the promises below count on it
    only when this decorator marked that very function, never on a copy of
    its marks (``functools.wraps``), so put it outermost. Presentation fields are
    inherited unless the override states them: an override needs no
    decorator to stay a verb, and ``name``, ``help_`` and ``success`` it
    leaves out (``None``), decorated or not, come from the nearest definition
    it overrides that states them; state them to keep another (``success=""``
    prints none). An override that states another ``name`` is another verb:
    it inherits neither ``help_`` nor ``success``. :func:`cli_hidden` takes a
    verb off a class's menu.

    ``name`` is the verb as typed. Unstated, it is the name the verb it
    overrides states, else the decorated function's own name with
    underscores dashed, under whatever attribute the function is assigned.
    ``help_`` is the one-line description ``otto host`` shows for the verb; it
    defaults to the first line of the method docstring, so give it whenever that
    line is written for API readers (reStructuredText, parameter references)
    rather than for someone typing ``otto host <id> <verb> --help``.
    ``success`` is an optional message printed on a successful ``(Status, "")``
    result (e.g. "Transfer complete."); by default there is none.
    ``output_dir=False`` marks a read-only body that creates no per-invocation
    output directory (e.g. ``exists``/``lsmod``); the default ``True`` keeps one.
    ``dry_run_preview=True`` says this body is safe to run under ``--dry-run``:
    otto stops before an ordinary verb's body runs, but an opted-in verb runs
    its body so its own ``is_dry_run()`` branch can render a
    configuration-only preview. Default ``False``, so a verb author who never
    thought about dry runs still cannot contact a device under one.
    ``gate=False`` says this body contacts no host (``describe``), so
    ``otto host`` runs it without the reservation check and refuses
    ``--probe`` with it. ``None`` (the default) means gated unless this
    definition says ``gate=False``; an override does not inherit it.

    Usable bare (``@cli_exposed``) or called (``@cli_exposed(name=..., ...)``).
    """

    def deco(f: _CliVerb) -> _CliVerb:
        if vars(f).get("__cli_declared_on__") is not f:
            # A scope opt-out *f* carries before its first decoration was
            # copied onto it (``functools.wraps`` copies ``__dict__``); one
            # set by hand after decorating is *f*'s own and stays.
            vars(f).pop("__cli_scoped__", None)
        f.__cli_exposed__ = True  # ty: ignore[missing-attribute]
        # The body the promises below are about: a copy of these marks on
        # another function (``functools.wraps``) makes none of them.
        f.__cli_declared_on__ = f  # ty: ignore[missing-attribute]
        f.__cli_name__ = name  # ty: ignore[missing-attribute]
        # The name it goes by when none is stated: its own, whatever
        # attribute it is later assigned to (a `partial` has none: its attribute's).
        own = getattr(f, "__name__", None)
        f.__cli_spelling__ = own.replace("_", "-") if own else None  # ty: ignore[missing-attribute]
        f.__cli_help__ = help_  # ty: ignore[missing-attribute]
        f.__cli_success__ = success  # ty: ignore[missing-attribute]
        f.__cli_output_dir__ = output_dir  # ty: ignore[missing-attribute]
        f.__cli_dry_run_preview__ = dry_run_preview  # ty: ignore[missing-attribute]
        # The name `otto.cli.invoke.GATE_ATTR` reads; this layer cannot import it.
        f.__cli_gate__ = gate  # ty: ignore[missing-attribute]
        return f

    return deco(fn) if fn is not None else deco


def cli_hidden(fn: _CliVerb) -> _CliVerb:
    """Take an inherited ``otto host`` verb off this class's menu.

    The verb is not listed for a host of the class, and typing it gives the
    usual "No such command". The method itself is untouched: Python callers
    still call it. A class below may expose the verb again with
    :func:`cli_exposed`; like any override, it then takes the name, help and
    success message the nearest definitions state, and makes only the
    promises its own decorator states.
    """
    fn.__cli_exposed__ = False  # ty: ignore[missing-attribute]
    return fn


def _masks_values(*names: str) -> Callable[[_CliVerb], _CliVerb]:
    """Have ``otto host``'s generic dry-run block hide the values of *names* (``data``).

    For verbs of otto's whose parameter carries a payload: the verb's own
    preview never prints it, and a replacement that stops at the dry-run
    seam prints the generic block instead. An override keeps it, whatever
    it previews.
    """

    def deco(verb: _CliVerb) -> _CliVerb:
        verb.__cli_masked__ = names  # ty: ignore[missing-attribute]
        return verb

    return deco


def _prints_errors_unfolded(verb: _CliVerb) -> _CliVerb:
    """Have ``otto host`` print otto's own errors of *verb* without folding them.

    They are otherwise folded at the width of the terminal. This is for verbs
    of otto's whose refusals hold a command to copy. An override keeps it.
    """
    verb.__cli_unfolded_errors__ = True  # ty: ignore[missing-attribute]
    return verb


T = TypeVar("T")


def is_literal(value: Any, literal_type: type[T]) -> T:
    """Raise a TypeError if value is not a valid member of the Literal type."""
    valid = _get_literal_values(literal_type)
    if value not in valid:
        raise TypeError(f"{value!r} is not a valid value. Expected one of: {valid}")
    return value


class PerLoop(Generic[T]):
    """One asyncio primitive per event loop, made by *factory* on first use in each.

    The one answer to "may this lock (semaphore, event) be used on the running
    loop?" for an object that outlives a loop: a host, its resolved facts, a
    transfer backend, a process-wide map. An ``asyncio`` primitive binds to the
    loop that first has to wait on it, and waiting on it from any other loop
    raises ``RuntimeError: ... is bound to a different event loop`` — but only
    under contention, so code that never contends on both loops never sees it.
    :meth:`get` hands the running loop its own primitive instead. A loop that
    finished has no task left holding the old one, so nothing is lost by the
    swap.

    It is for loops that run one after another, never side by side. Two
    loops running at once would thrash the one slot, each ``get`` replacing
    the other's primitive, and two tasks on one loop could then hold
    different locks: mutual exclusion would be lost without a word. A host
    refuses a second live loop before it gets here
    (:class:`~otto.host.loop_owner.HostLoopError`), and otto runs no event
    loops on threads. One slot rather than a map keyed weakly by loop: a
    primitive bound to a loop holds that loop, so a weak key would never die
    and the map would keep every loop it ever saw.
    """

    __slots__ = ("_factory", "_loop", "_value")

    def __init__(self, factory: Callable[[], T]) -> None:
        self._factory = factory
        self._loop: "asyncio.AbstractEventLoop | None" = None
        self._value: T | None = None

    def get(self) -> T:
        """Return the running loop's primitive, making it on this loop's first call."""
        # Here, not at the top: every command's help imports this module, and
        # only a caller already on an event loop reaches this line.
        import asyncio

        loop = asyncio.get_running_loop()
        if self._value is None or self._loop is not loop:
            self._value = self._factory()
            self._loop = loop
        return self._value


# TODO: Restructure this file into a directory names utils and then a file per group of functionality:  # noqa: E501 — TODO comment
# status for the below status enums
# types for the above str split on commas
class Status(Enum):
    """General status enum for commands and tests.

    >>> Status.Success
    <Status.Success: 0>
    >>> Status.Failed
    <Status.Failed: 1>
    >>> Status(0) is Status.Success
    True
    >>> Status.Skipped.is_ok, Status.NotRun.is_ok
    (True, False)
    """

    Success = 0
    Failed = 1
    Error = 2
    Unstable = 3
    Skipped = 4
    # Spec: docs/superpowers/specs/2026-08-15-dry-run-contract-design.md #4
    NotRun = 5
    """A dry run declined this command -- nothing issued, nothing measured.

    NOT ok, deliberately -- Skipped stays ok for genuine skips, but code that
    branches on a NotRun's is_ok must take its failure arm, so nothing
    proceeds on a fiction. See :doc:`/extend/dry-run-contract`.

    NO COLON in the summary line above, and that is load-bearing rather than
    style: napoleon parses an attribute docstring's ``prefix: rest`` as
    ``type: description``, so a colon here makes Sphinx look up the prefix as
    a class and ``-W -n`` fails the build on the missing target.
    """

    @property
    def is_ok(self) -> bool:
        """True for statuses that should be treated as passing (Success, Skipped)."""
        return self in (Status.Success, Status.Skipped)


OpenedT = TypeVar("OpenedT", bound=contextlib.AbstractAsyncContextManager[Any])
"""What an :class:`AwaitableContext` opens: an async context manager, such as a session."""


@final
class AwaitableContext(Coroutine[Any, Any, OpenedT], Generic[OpenedT]):
    """What a call that opens something returns: await it, or enter it with ``async with``.

    ``thing = await opener(...)`` hands back the opened object, which the
    caller closes. ``async with opener(...) as thing`` opens it on entry and
    leaves through the object's own ``__aexit__``, so the body's exception is
    never swallowed. The coroutine is made at the call, so a call that is
    neither awaited nor entered still draws Python's never-awaited warning.

    It is a coroutine itself, delegating to the one it wraps, so what took
    the opener's coroutine before (``asyncio.create_task``, ``gather``)
    takes it unchanged. Like that coroutine, it is used once.
    """

    __slots__ = ("_coro", "_opened")

    def __init__(self, coro: Coroutine[Any, Any, OpenedT]) -> None:
        self._coro = coro
        self._opened: OpenedT | None = None

    @override
    def __await__(self) -> Generator[Any, None, OpenedT]:
        return self._coro.__await__()

    @override
    def send(self, value: Any) -> Any:
        return self._coro.send(value)

    @override
    def throw(self, *args: Any) -> Any:
        return self._coro.throw(*args)

    @override
    def close(self) -> None:
        self._coro.close()

    async def __aenter__(self) -> OpenedT:
        opened = await self._coro
        self._opened = opened
        return await opened.__aenter__()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: types.TracebackType | None,
    ) -> bool | None:
        opened, self._opened = self._opened, None
        if opened is None:  # pragma: no cover - __aexit__ never runs without __aenter__
            return None
        return await opened.__aexit__(exc_type, exc, tb)
