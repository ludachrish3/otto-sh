"""Where the completion sub-caches live, and how their records are written.

The reader and the record format are :mod:`otto.subcache`'s (standard library
only, for the TAB); this is the otto side: this installation's records
directory under the workspace cache home
(:func:`otto.config.completion_cache.subcache_dir`, beside the home and the
one switch, :func:`otto.config.completion_cache.workspace_cache_home`) and
the writers.
Every write replaces the record file atomically
(:func:`otto.config.completion_cache._atomic_write_json`), so a reader sees
the old record or the new, never a mix; a build writes its inputs sidecar
(:func:`otto.subcache.inputs_path`) first, then the record, both in
:func:`_publish`, and a metadata update rewrites the record alone. A
record whose sidecar names another build reads as inputs unknown, and is
rebuilt at its check. Each write is serialized per record by its
publication lock (:func:`otto.subcache_refresh.publication_lock`): the
writer waits at most ``PUBLISH_LOCK_WAIT_SECONDS`` for it, re-reads the
record inside it, and drops its write when it cannot get it in time (a
check or a fill is redone at the next window). A metadata update
(:func:`mark_checked`, :func:`record_failure`) applies only while the
record on disk is the one it read (its ``generation``); one that lost a
race to a new build is discarded, so it never restores an old payload. A
writer that holds the refresher lock passes *still_owner*, checked inside
the publication lock: a refresher evicted from its lock publishes nothing.
"""

import logging
import secrets
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from ..subcache import Record
    from .refresher import Built

# The switch and location, workspace_cache_home and subcache_dir, live in
# completion_cache, which every cache path already loads (a run reading its test
# table must not load this module); this module is loaded only by what writes a
# sub-cache, and imports otto.subcache inside each function for the same reason.

_log = logging.getLogger(__name__)


def _otto_version() -> str:
    from ..version import get_version

    return get_version()


def _with_reason(record: "Record", reason: "str | None", now: float) -> "Record":
    """Return *record* with *reason* noted at *now* and appended to its history (kept short)."""
    from ..subcache import REASON_HISTORY_LENGTH

    if reason is None:
        return record
    history = [*record.history, {"text": reason, "at": now}][-REASON_HISTORY_LENGTH:]
    return record.replace(reason=reason, reason_at=now, history=history)


def _publish(
    directory: Path,
    sub_id: str,
    record: "Record",
    inputs: "list[list[Any]] | None" = None,
    still: "Callable[[], bool]" = lambda: True,
) -> bool:
    """Write *record*, and first its inputs sidecar when a build passes *inputs*: each atomic.

    The one writer of the pair. A metadata update passes no *inputs*: the
    sidecar of the build it updates stays, keyed by the same generation.
    *still* is asked once more just before the record is written (after the
    sidecar): a writer that lost its locks meanwhile writes no record. A
    build's record, once written, supersedes the ``.failed`` file of an
    earlier failure (:func:`record_failure`), which is removed.

    ``otto cache clear`` may remove the directory (its publication lock
    included) between the two writes. A build then makes the directory
    again and writes the whole pair, so no sidecar is left without its
    record; a metadata update is dropped (``False``), since the record it
    updates was cleared.
    """
    from ..subcache import failure_path, inputs_json, inputs_path, record_path
    from .completion_cache import _atomic_write_json

    def write_pair() -> bool:
        if inputs is not None:
            sidecar = Path(inputs_path(str(directory), sub_id))
            _atomic_write_json(sidecar, inputs_json(record, inputs))
        if not still():
            return False
        _atomic_write_json(Path(record_path(str(directory), sub_id)), record.to_json())
        return True

    try:
        written = write_pair()
    except FileNotFoundError:
        if inputs is None:
            return False
        directory.mkdir(parents=True, exist_ok=True)
        written = write_pair()
    if written and inputs is not None:
        Path(failure_path(str(directory), sub_id)).unlink(missing_ok=True)
    return written


def _under_publication_lock(
    directory: Path,
    sub_id: str,
    write: "Callable[[Record | None], Record | None]",
    still_owner: "Callable[[], bool] | None",
    inputs: "list[list[Any]] | None" = None,
) -> bool:
    """Run one write of *sub_id*'s record under its publication lock; ``True`` when it published.

    *write* gets the record on disk, read inside the lock, and returns the
    record to publish, or ``None`` to publish nothing. The write is dropped
    when the lock cannot be had within ``PUBLISH_LOCK_WAIT_SECONDS``, or
    *still_owner* says the writer no longer holds the refresher lock, asked
    before *write* and again, with the publication lock itself, just before
    the record is written (:func:`_publish`).
    """
    from ..subcache import read_record, record_path
    from ..subcache_refresh import PUBLISH_LOCK_WAIT_SECONDS, acquire, publication_lock

    directory.mkdir(parents=True, exist_ok=True)
    lock = publication_lock(str(directory), sub_id)
    generation: "str | None" = None

    def still() -> bool:
        return (
            generation is not None
            and lock.still_mine(generation)
            and (still_owner is None or still_owner())
        )

    try:
        generation = acquire(lock, PUBLISH_LOCK_WAIT_SECONDS)
        if generation is None:
            return False
        if still_owner is not None and not still_owner():
            return False
        record = write(read_record(record_path(str(directory), sub_id)))
        if record is None:
            return False
        return _publish(directory, sub_id, record, inputs, still)
    finally:
        if generation is not None:
            lock.release(generation)


def write_record(  # noqa: PLR0913 - one keyword per field the build decides
    directory: Path,
    sub_id: str,
    payload: "dict[str, Any] | Callable[[dict[str, Any] | None], dict[str, Any]]",
    *,
    inputs: "list[list[Any]]",
    ttl_seconds: int,
    build_seconds: float,
    reason: "str | None",
    previous: "Record | None",
    now: float,
    retry: bool = False,
    still_owner: "Callable[[], bool] | None" = None,
    replaces_only: bool = False,
) -> bool:
    """Publish a newly built *payload* as sub-cache *sub_id*'s record in the schema *directory*.

    The record is built and checked at *now*, with a new ``generation``.
    *reason* is why it was rebuilt (``None`` keeps the previous record's); the
    reason history carries over from the record it replaces (the one on disk,
    else *previous*). *retry* marks a build made under contained errors. With
    *replaces_only*, the build is published only while the record on disk is
    still *previous*'s build (no record, when *previous* is ``None``): a
    writer that judged *previous* due never replaces a newer record
    (:func:`_still_the_build_of`). *payload* may instead be a function of
    the payload on disk (``None`` when there is no record), read under the
    publication lock: an update of part of a record (an observed-state
    namespace) then never drops another writer's update made meanwhile. The
    directory is created as needed. ``False`` when the write was dropped
    (module docstring).
    """
    from ..subcache import Record

    def build(current: "Record | None") -> "Record | None":
        if replaces_only and not _still_the_build_of(current, previous):
            return None
        before = current if current is not None else previous
        base = Record(
            payload=(
                payload
                if isinstance(payload, dict)
                else payload(None if current is None else current.payload)
            ),
            generation=secrets.token_hex(8),
            built_at=now,
            build_seconds=build_seconds,
            ttl_seconds=ttl_seconds,
            checked_at=now,
            reason=None if before is None else before.reason,
            reason_at=None if before is None else before.reason_at,
            history=[] if before is None else list(before.history),
            retry=retry,
            otto_version=_otto_version(),
        )
        return _with_reason(base, reason, now)

    return _under_publication_lock(directory, sub_id, build, still_owner, inputs)


def _unchanged(current: "Record | None", previous: "Record") -> bool:
    """Whether the record on disk is still the build *previous* was read from."""
    return current is not None and current.generation == previous.generation


def _still_the_build_of(current: "Record | None", previous: "Record | None") -> bool:
    """:func:`_unchanged`, where a *previous* of ``None`` means "no record was on disk"."""
    return current is None if previous is None else _unchanged(current, previous)


def mark_checked(
    directory: Path,
    sub_id: str,
    previous: "Record",
    now: float,
    *,
    still_owner: "Callable[[], bool] | None" = None,
) -> bool:
    """Record that *previous*'s inputs were checked at *now* and still hold; payload untouched.

    The record alone is rewritten; its inputs sidecar is not. Applies only
    while the record on disk is still *previous*'s build; a newer
    build wins. ``False`` when nothing was written.
    """
    return _under_publication_lock(
        directory,
        sub_id,
        lambda current: (
            current.replace(checked_at=now)
            if current is not None and _unchanged(current, previous)
            else None
        ),
        still_owner,
    )


def record_failure(
    directory: Path,
    sub_id: str,
    reason: str,
    now: float,
    *,
    previous: "Record | None",
    still_owner: "Callable[[], bool] | None" = None,
) -> bool:
    """Record a failed build of *sub_id*: its ``.failed`` file, and *reason* in its history.

    *now* is when the build failed (its end, so a build that ran out its
    timeout still waits out a whole cooldown). Applied under the record's
    publication lock, and only while the writer still holds the refresher
    lock (*still_owner*) and the record on disk is the build the failed one
    was to replace (*previous*; no record, when ``None``): a failure that
    lost the race to a newer build, or to a successor that took the lock
    over, writes nothing. Then the ``.failed`` file (``{"reason", "at"}``)
    starts the failure's cooldown, and the record, when there is one, keeps
    its payload and generation and gains *reason*. ``False`` when no record
    was written.
    """
    from ..subcache import failure_path
    from .completion_cache import _atomic_write_json

    def fail(current: "Record | None") -> "Record | None":
        if not _still_the_build_of(current, previous):
            return None  # a newer build won: this failure is of no record on disk
        failed = Path(failure_path(str(directory), sub_id))
        _atomic_write_json(failed, {"reason": reason, "at": now})
        return None if current is None else _with_reason(current, reason, now)

    return _under_publication_lock(directory, sub_id, fail, still_owner)


def publish_built(
    directory: Path,
    sub_id: str,
    built: "Built",
    *,
    errors: "Sequence[object]",
    build_seconds: float,
    reason: str,
    previous: "Record | None",
    now: float,
    still_owner: "Callable[[], bool] | None" = None,
) -> str:
    """Publish *built* as *sub_id*'s record: the one way a build becomes a record.

    A payload a reader would refuse (:func:`otto.subcache.unreadable_key`) is
    not published: it is recorded as a failure, so the cooldown spaces the
    retries out. A build made under contained bootstrap *errors* is written
    with ``retry`` and those errors as its reason, on the live TTL; else its
    own reason, or *reason* (why it was built). It replaces only the record
    it was built to replace, *previous* (no record, when ``None``;
    :func:`write_record`'s *replaces_only*), for every producer, the
    refresher's and a command's fill alike: a build that judged *previous*
    due never replaces a newer record another wrote meanwhile. Returns
    ``"rebuilt"``, or ``"failed: <reason>"`` when it was refused or its write
    was dropped.
    """
    from ..subcache import LIVE_TTL_SECONDS, unreadable_key

    unusable = unreadable_key(built.payload, sub_id)
    if unusable is not None:
        failure = f"failed: built an unreadable {unusable}"
        record_failure(directory, sub_id, failure, now, previous=previous, still_owner=still_owner)
        return failure
    retry, why = built.retry, built.reason
    if errors:
        retry = True
        why = why or "; ".join(str(error) for error in errors)
    ttl = built.ttl_for(sub_id)
    published = write_record(
        directory,
        sub_id,
        built.payload,
        inputs=built.inputs,
        ttl_seconds=min(ttl, LIVE_TTL_SECONDS) if retry else ttl,
        build_seconds=build_seconds,
        reason=why or reason,
        previous=previous,
        now=now,
        retry=retry,
        still_owner=still_owner,
        replaces_only=True,
    )
    return "rebuilt" if published else "failed: not published"


def fill_if_due(
    directory: Path,
    sub_id: str,
    build: "Callable[[], Built | None]",
    now: float,
    *,
    errors: "Sequence[object]" = (),
) -> bool:
    """Write *sub_id*'s record from a command's own *build* when it is missing or a day old.

    A command that computed a sub-cache whole as a by-product of its work
    (its bootstrap ran the init modules) fills it: decided by one ``stat``
    (:func:`~otto.config.completion_cache.fill_due`), never by an input
    check, and built only then. A due record is first asked whether its
    last build failed within the refresher's cooldown
    (:func:`otto.subcache_refresh.in_cooldown`): then nothing is built, so a
    build that fails costs one command, not every one. *errors* are the
    bootstrap's contained errors, as the refresher's build is handed them.
    A build that raises is recorded as the refresher records one
    (:func:`record_failure`, which starts the cooldown) and logged at debug.
    Published as the refresher publishes (:func:`publish_built`), under the
    record's publication lock, and only over the record it judged due: one
    another writer published meanwhile is kept, and this build dropped.
    ``True`` when a record was written.
    """
    from ..home_root import day_old
    from ..subcache import read_record, record_path
    from ..subcache_refresh import in_cooldown
    from .completion_cache import fill_due
    from .refresher import failure_text

    reason = fill_due(directory, sub_id, now)
    if reason is None or in_cooldown(str(directory), sub_id, now):
        return False
    previous = read_record(record_path(str(directory), sub_id))
    if previous is not None and not day_old(max(previous.built_at, previous.checked_at), now):
        return False  # written between the stat and the read: the record read is not the one due
    started = time.monotonic()
    try:
        built = build()
    except Exception as exc:  # noqa: BLE001 - a failed fill is recorded; the command goes on
        failure = f"failed: {failure_text(exc)}"
        _log.debug("filling the %s sub-cache %s", sub_id, failure)
        record_failure(directory, sub_id, failure, time.time(), previous=previous)
        return False
    if built is None:
        return False
    outcome = publish_built(
        directory,
        sub_id,
        built,
        errors=errors,
        build_seconds=time.monotonic() - started,
        reason=reason,
        previous=previous,
        now=now,
    )
    return outcome == "rebuilt"
