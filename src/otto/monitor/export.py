"""The format:1 producer (spec 2026-07-12).

Pure reshaping; validation is the pydantic models' job — the schema drift
guards police this module for free.
"""

import json
import logging
import os
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from ..models.formats import MONITOR_EXPORT_WRITE_VERSIONS
from ..models.monitor import (
    ChartSpecRecord,
    EventRecord,
    LabSnapshot,
    LogEventRecord,
    MetricRecord,
    MonitorExport,
    SessionMeta,
    SessionRecord,
    TabSpecRecord,
    TunnelRecord,
)
from ..utils import atomic_write_bytes
from .collector import MetricCollector
from .db import MetricDB, SessionRow, event_row_record, parse_ts, read_sessions
from .errors import MonitorInputError
from .session import SessionFrame

logger = logging.getLogger(__name__)

[EXPORT_FORMAT] = MONITOR_EXPORT_WRITE_VERSIONS
"""The ``format`` every export this module builds is stamped with.

It is the one declared write version. ``MonitorExport.format`` is a
``Literal`` that a test holds equal to the declared read list, so the type
checker cannot see that this ``int`` fits it; pydantic still validates it.
"""


def _split_series_key(key: str) -> tuple[str, str]:
    """Split a series key (``get_series()``, ``series_rows()``) into ``(host, label)``.

    Live keys are ``"host/label"`` — built by ``MetricCollector._record_point``
    as ``key = f"{host_name}/{label}"`` (collector.py) and read back the same
    way by ``MetricStore.hosts_from_series`` (``key.split("/")[0]``, store.py).
    A host id is never allowed to contain ``/`` (host-id grammar), but a
    metric label legitimately can (e.g. ``"proc/io read"``), so splitting on
    the FIRST slash only is the correct reshape. A key with no ``/`` at all
    (unreachable from ``_record_point`` today, since every key it builds
    carries a host prefix) is still matched defensively as ``host=""``,
    rather than ``str.partition``'s bare default (which would put the whole
    key in ``host`` and leave ``label`` empty).
    """
    host, sep, label = key.partition("/")
    return (host, label) if sep else ("", host)


def _series_records(collector: MetricCollector) -> list[MetricRecord]:
    """Reshape the collector's series into flat, per-point :class:`MetricRecord` rows.

    Reads the stored rows directly (``series_rows``), not ``get_series()``,
    which would build a ``MetricPoint`` per sample only to read it back here.
    """
    records: list[MetricRecord] = []
    for key, rows in collector.series_rows():
        host, label = _split_series_key(key)
        records.extend(
            MetricRecord(timestamp=ts, host=host, label=label, value=value, meta=meta)
            for ts, value, meta in rows
        )
    return records


def _event_records(collector: MetricCollector) -> list[EventRecord]:
    """Reshape ``get_events()`` into :class:`EventRecord` rows, ids intact."""
    return [
        EventRecord(
            id=ev.id,
            timestamp=ev.timestamp,
            end_timestamp=ev.end_timestamp,
            label=ev.label,
            source=ev.source,
            color=ev.color,
            dash=ev.dash,
        )
        for ev in collector.get_events()
    ]


def _log_event_records(collector: MetricCollector) -> list[LogEventRecord]:
    """Validate ``get_log_events()``'s JSON-safe rows into :class:`LogEventRecord`."""
    return [LogEventRecord.model_validate(row) for row in collector.get_log_events()]


def session_meta(
    collector: MetricCollector,
    *,
    interval: float | None = None,
) -> SessionMeta:
    """Reshape ``get_meta_model()`` into an archival session meta.

    The result is a lenient :class:`~otto.models.monitor.SessionMeta`.

    **The single source of this reshape — never hand-roll it.** The two models
    do NOT share a field name for the chart list: ``MonitorMeta`` calls it
    ``metrics``, ``SessionMeta`` calls it ``charts``. Because ``SessionMeta`` is
    a lenient :class:`~otto.models.monitor.RowModel` (``extra='ignore'``),
    feeding it a raw ``MonitorMeta`` dump *validates silently* and drops every
    chart spec — ``tabs`` survives (same name), so the damage looks partial and
    is easy to miss. A session persisted that way renders with no chart
    grouping and no units, exactly as an empty ``chart_map`` does.

    ``charts``/``tabs`` come from the parser catalog rather than from collected
    data, so they are fully known even before the first tick — which is what
    lets the ``--db`` paths persist ``meta_json`` at construction time.

    Args:
        collector: The collector whose parser catalog describes this session.
        interval: The run's collection interval in seconds. **Pass this
            whenever the meta is built before :meth:`MetricCollector.run` has
            started** — i.e. from the construction-time archive in
            :meth:`otto.monitor.session.MonitorSession.build`. The
            collector only records its own ``interval`` once ``run()`` begins,
            so reading it off the model at construction yields ``None``
            *permanently* for a DB archive: nothing repairs it later (unlike
            ``chart_map``, which the collector rewrites incrementally). A null
            interval is not cosmetic — the frontend resolves cadence as
            ``chart.interval ?? session.meta.interval``
            (``web/src/data/health.ts``), so with both null ``cadenceMs()``
            returns null and derived health/staleness is unresolvable for the
            whole session. Omit it only when the collector has already run and
            its own recorded value is authoritative (:func:`build_live_export`).
    """
    meta = collector.get_meta_model()
    return SessionMeta(
        interval=interval if interval is not None else meta.interval,
        charts=[ChartSpecRecord(**spec.model_dump()) for spec in meta.metrics],
        tabs=[TabSpecRecord(**spec.model_dump()) for spec in meta.tabs],
    )


def build_session_metric_db(
    path: str,
    frame: SessionFrame,
    lab: LabSnapshot,
    meta_collector: MetricCollector,
    *,
    interval: float,
) -> MetricDB:
    """Construct an unopened, archive-real v2 :class:`~otto.monitor.db.MetricDB`.

    **The one construction of a ``db_path``-backed session archive — never
    hand-roll ``MetricDB(..., lab_json="{}", meta_json="{}")``.** Called by
    :meth:`otto.monitor.session.MonitorSession.build`, which every producer
    (``otto monitor --live``, ``otto test --monitor``, the ``monitor``
    fixture) goes through. A hand-rolled copy persists the degraded-archive
    shape: no chart specs, no units, null interval, no lab topology on replay.

    Args:
        path: Filesystem path for the SQLite archive.
        frame: This run's session identity (see
            :func:`otto.monitor.session.new_frame`).
        lab: The frozen lab config for this session (see
            :func:`otto.monitor.session.snapshot_lab`).
        meta_collector: A throwaway collector, built the same way (same
            hosts/targets/parsers) as the real collector that will go on to
            own this ``MetricDB`` — never run, never handed this database.
            Needed because ``MetricDB``'s constructor needs ``meta_json`` up
            front, but the real collector can't be constructed until the
            ``MetricDB`` object it will own already exists.
        interval: The run's collection interval in seconds. **Must** be
            passed explicitly — see :func:`session_meta`'s docstring for why
            a null interval here would persist forever and leave the
            replayed session's derived health unresolvable.

    Returns:
        An unopened :class:`~otto.monitor.db.MetricDB` — call sites open it
        themselves, directly or by handing it to a
        :class:`~otto.monitor.collector.MetricCollector` as ``db=``.
    """
    meta_json = session_meta(meta_collector, interval=interval).model_dump_json()
    return MetricDB(path, frame, lab_json=lab.model_dump_json(), meta_json=meta_json)


def build_live_export(
    frame: SessionFrame,
    collector: MetricCollector,
    lab: LabSnapshot,
    *,
    observed_at: str | None = None,
) -> MonitorExport:
    """Wrap one live collector's in-memory state into a format:1 document.

    Always exactly one session, taking its identity straight from *frame*:
    ``end`` mirrors ``frame.end`` verbatim, so a still-open frame (``end is
    None``) produces a still-open session — a live export is never "crashed",
    so no last-sample fallback applies here (that's :func:`build_db_export`'s
    job, for archives a process actually walked away from). Nothing here reads
    the wall clock: *frame* fully determines the session's bounds.

    Args:
        frame: This run's session identity/lifetime (see
            :mod:`otto.monitor.session`).
        collector: The live (or scripted) collector to snapshot.
        lab: The frozen lab config for this session (see
            :func:`otto.monitor.session.snapshot_lab`).
        observed_at: The server-observed time to stamp on the session
            (:func:`otto.monitor.collector.observed_now`), passed in by the
            caller so this function still never reads the clock itself.

    Returns:
        The single-session :class:`~otto.models.monitor.MonitorExport`.
    """
    session = SessionRecord(
        id=frame.id,
        label=frame.label,
        note=frame.note,
        start=frame.start,
        end=frame.end,
        lab=lab,
        meta=session_meta(collector),
        metrics=_series_records(collector),
        events=_event_records(collector),
        log_events=_log_event_records(collector),
        chart_map=collector.get_chart_map(),
        tunnels=collector.get_tunnel_records(),
        observed_at=observed_at,
    )
    return MonitorExport(
        format=EXPORT_FORMAT,  # ty: ignore[invalid-argument-type]
        sessions=[session],
    )


def _fallback_end(row: SessionRow) -> datetime:
    """Crash-tolerant session end (the producer's job, not db.py's).

    db.py leaves a crashed session's ``end`` NULL on purpose (see
    :meth:`MetricDB.finalize`). A null ``end`` falls back to the last
    sample's timestamp (``row.metrics`` is SELECTed ``ORDER BY ts``, so the
    last tuple is the latest); a session with zero samples at all falls back
    to its own ``start``.
    """
    if row.end is not None:
        return parse_ts(row.end)
    if row.metrics:
        return parse_ts(row.metrics[-1][0])  # (ts, host, label, value, source) — ts first
    return parse_ts(row.start)


def _session_record(row: SessionRow) -> SessionRecord:
    """Reshape one archived session row into an export session record.

    Maps a :class:`~otto.monitor.db.SessionRow` onto a
    :class:`~otto.models.monitor.SessionRecord`.

    ``chart_map`` comes straight off its own persisted column: it is not
    derivable from anything else in the archive (``SessionMeta.charts`` holds
    one entry per rendered CHART, while metric rows carry per-SERIES labels,
    and the two rarely match — ``PerCoreCpuParser`` emits ``"Overall CPU"`` and
    ``"core <N>"`` into chart ``"CPU"``). Emitting an empty map instead
    would not merely lose grouping: the frontend falls back to
    ``chartMap[label] ?? label`` (``web/src/data/seriesTree.ts``), so every
    series would become its own ungrouped, unit-less chart.
    """
    metrics = [
        MetricRecord(timestamp=parse_ts(ts), host=host, label=label, value=value, source=source)
        for ts, host, label, value, source in row.metrics
    ]
    events = [event_row_record(event_row) for event_row in row.events]
    log_events = [
        LogEventRecord(timestamp=parse_ts(ts), host=host, tab=tab, fields=json.loads(fields_json))
        for ts, host, tab, fields_json in row.log_events
    ]
    return SessionRecord(
        id=row.id,
        label=row.label,
        note=row.note,
        start=parse_ts(row.start),
        end=_fallback_end(row),
        lab=LabSnapshot.model_validate_json(row.lab_json),
        meta=SessionMeta.model_validate_json(row.meta_json),
        metrics=metrics,
        events=events,
        log_events=log_events,
        chart_map=json.loads(row.chart_map_json),
        tunnels=[TunnelRecord.model_validate(t) for t in json.loads(row.tunnels_json)],
    )


def build_db_export(path: str, *, session_id: str | None = None) -> MonitorExport:
    """Read every session from a v2 archive into one format:1 document.

    Args:
        path: Filesystem path to the v2 SQLite archive (see
            :func:`otto.monitor.db.read_sessions`; fails loud on anything
            that is not schema v2).
        session_id: Include only the session with this id; ``None`` (the
            default) includes every archived session.

    Returns:
        A :class:`~otto.models.monitor.MonitorExport` with one
        :class:`~otto.models.monitor.SessionRecord` per archived session, in
        the archive's own (start-ordered) order.
    """
    return MonitorExport(
        format=EXPORT_FORMAT,  # ty: ignore[invalid-argument-type]
        sessions=[_session_record(row) for row in read_sessions(path, session_id=session_id)],
    )


def document_json(export: MonitorExport) -> str:
    """Serialize *export* exactly as ``scripts/gen_monitor_fixtures.py`` does.

    The generator's ``dumps()`` calls ``doc.model_dump(mode="json",
    exclude_none=True)`` then ``json.dumps(...)``; ``model_dump_json`` is
    pydantic's direct equivalent of that same ``mode="json"`` shape, so
    passing the identical ``exclude_none=True`` argument here guarantees the
    frontend's normalizer (``web/src/data/exportDoc.ts``) sees identical field
    presence/absence for a live/DB export as it does for the committed
    fixtures, byte-for-byte whitespace aside.
    """
    return export.model_dump_json(exclude_none=True)


def write_document(path: Path, document: MonitorExport) -> None:
    """Write *document* to *path* as UTF-8 JSON, atomically.

    The one writer of an export file: creates ``path.parent``, then replaces
    *path* in a single rename (:func:`otto.utils.atomic_write_bytes`), so a
    reader sees the old file or the whole new one, never a torn document. A
    new file gets the umask's mode, not a private 0600; an existing one keeps
    its own.
    """
    payload = document_json(document).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Written for other people and tools (a CI artifact, a plotting script):
    # created as the umask allows, and an overwrite keeps the file's mode.
    atomic_write_bytes(path, payload, follow_umask=True)


def announce_written(
    *,
    export: Path | None,
    note: str | None = None,
    archive: Path | None = None,
    session_id: str | None = None,
) -> None:
    """Log the one INFO line naming what a monitor run or conversion wrote; nothing if nothing.

    The one wording of it, for a live run's end and a conversion alike:
    ``Monitor: wrote <export> (<note>); archived to <archive> (session <id>)``,
    each part only when there is one.
    """
    parts = []
    if export is not None:
        parts.append(f"wrote {export}" + (f" ({note})" if note else ""))
    if archive is not None:
        # An archive holds many sessions: the id says which one this run is.
        parts.append(f"archived to {archive} (session {session_id})")
    if parts:
        logger.info(f"Monitor: {'; '.join(parts)}")


_ARCHIVE_SUFFIX = ".db"


def is_archive_path(path: Path) -> bool:
    """Return whether *path* names a SQLite archive (a ``.db`` suffix, any case).

    The one place that decides it: review loading, the review archive, and the
    export-destination check all ask here.
    """
    return path.suffix.lower() == _ARCHIVE_SUFFIX


def check_export_destination(export: Path, *, archives: Sequence[Path]) -> None:
    """Refuse an export destination that cannot work, before anything runs.

    Non-destructive and best effort: it inspects, never creates or writes.
    A later write can still fail (disk full, a race); this catches the
    mistakes knowable up front.

    Raises:
        MonitorInputError: (``field="export"``) when *export* is a directory,
            has an archive (``.db``) suffix, is the same file as one of
            *archives* (same path, symlink or hard link), or sits where its
            nearest existing ancestor is not a writable directory.
    """
    if export.is_dir():
        raise MonitorInputError(f"{export} is a directory, not a file", field="export")
    if is_archive_path(export):
        raise MonitorInputError(
            f"{export} has an archive name: a .db name is read back as a SQLite archive; "
            f"the export is JSON, so give it another name, such as {export.stem}.json",
            field="export",
        )
    resolved = export.resolve()
    for archive in archives:
        same = resolved == archive.resolve()
        if not same and export.exists() and archive.exists():
            same = export.samefile(archive)
        if same:
            raise MonitorInputError(
                f"{export} is the same file as the archive {archive}", field="export"
            )
    ancestor = resolved.parent
    while not ancestor.exists() and ancestor != ancestor.parent:
        ancestor = ancestor.parent
    if not ancestor.is_dir() or not os.access(ancestor, os.W_OK | os.X_OK):
        raise MonitorInputError(
            f"{export} cannot be written: {ancestor} is not a writable directory", field="export"
        )
