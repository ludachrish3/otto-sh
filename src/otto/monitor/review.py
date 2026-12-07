"""Review mode: load a saved monitor export and serve it."""

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from ..console import CONSOLE, print_literal
from .errors import ReviewSourceError

if TYPE_CHECKING:
    from ..config.project import Project
    from ..models.monitor import MonitorExport, SessionRecord


def parse_review_json(data: bytes, *, origin: str) -> "MonitorExport":
    """Parse and validate a format:1 export document.

    The one entry for a ``.json`` source, whether it is read from a path or
    uploaded.

    Args:
        data: The raw JSON bytes.
        origin: Where *data* came from, named in every refusal.

    Returns:
        The validated export document.

    Raises:
        ReviewSourceError: *data* is not a valid, editable format:1 export.
    """
    from pydantic import ValidationError

    from ..models.monitor import MonitorExport

    try:
        document = MonitorExport.model_validate_json(data)
    except ValidationError as err:
        raise ReviewSourceError(
            f"'{origin}' is not a valid format:1 monitor export: {err}"
        ) from err
    check_editable_document(document, origin=origin)
    return document


def check_editable_document(document: "MonitorExport", *, origin: str) -> None:
    """Refuse a document that cannot be held as one editable source.

    Session ids must be unique. Every event id must be a positive integer a
    browser holds exactly. A repeated event id is allowed (see
    :func:`view_only_ids`).

    Args:
        document: The parsed export.
        origin: Where the document came from, named in the refusal.

    Raises:
        ReviewSourceError: a session id repeats, or an event id is outside
            ``1..MAX_SAFE_EVENT_ID``.
    """
    from .event_ops import MAX_SAFE_EVENT_ID

    seen: set[str] = set()
    for session in document.sessions:
        if session.id in seen:
            raise ReviewSourceError(f"'{origin}' has a duplicate session id '{session.id}'")
        seen.add(session.id)
        for event in session.events:
            if event.id is not None and not 0 < event.id <= MAX_SAFE_EVENT_ID:
                raise ReviewSourceError(
                    f"'{origin}' session '{session.id}' has event id {event.id}; "
                    f"event ids run from 1 to {MAX_SAFE_EVENT_ID}"
                )


def view_only_ids(session: "SessionRecord") -> frozenset[int]:
    """Return the event ids that occur more than once in *session*.

    An edit cannot name one of two events sharing an id, so such events are
    shown but never edited.
    """
    seen: set[int] = set()
    repeated: set[int] = set()
    for event in session.events:
        if event.id is None:
            continue
        (repeated if event.id in seen else seen).add(event.id)
    return frozenset(repeated)


def load_review_document(*, path: Path) -> "MonitorExport":
    """Load a saved format:1 export for review mode.

    Args:
        path: A ``.json`` export or a ``.db`` archive.

    Returns:
        The validated export document.

    Raises:
        ReviewSourceError: *path* is not a loadable monitor export.
    """
    suffix = path.suffix.lower()
    if suffix == ".json":
        return parse_review_json(path.read_bytes(), origin=str(path))
    from .export import build_db_export, is_archive_path

    if is_archive_path(path):
        from .db import UnsupportedDBError

        try:
            document = build_db_export(str(path))
        except UnsupportedDBError as err:
            raise ReviewSourceError(str(err)) from err
        check_editable_document(document, origin=str(path))
        return document
    raise ReviewSourceError(
        f"Unsupported source '{path}' (suffix '{suffix}'); use a .json or .db monitor export."
    )


def export_review(*, path: Path, export: Path) -> "MonitorExport":
    """Convert a saved capture to a format:1 JSON document at *export*.

    Logs one INFO line naming the file and how many sessions it holds, in a
    live run's words. Needs no TLS, server or project composition. A ``.json`` source exported
    onto itself is allowed: the write is atomic and the file is normalised
    (unknown and null fields are dropped).

    Args:
        path: The ``.json`` export or ``.db`` archive to read.
        export: Where to write the JSON document.

    Returns:
        The document that was written.

    Raises:
        MonitorInputError: (``field="export"``) *export* cannot be written, or
            is the same file as a ``.db`` source.
        ReviewSourceError: *path* is not a loadable monitor export.
    """
    from .export import (
        announce_written,
        check_export_destination,
        is_archive_path,
        write_document,
    )

    check_export_destination(export, archives=[path] if is_archive_path(path) else [])
    document = load_review_document(path=path)
    write_document(export, document)
    count = len(document.sessions)
    announce_written(export=export, note=f"{count} session{'' if count == 1 else 's'}")
    return document


async def serve_review(
    *,
    path: Path,
    projects: "Sequence[Project]",
    duration: float | None = None,
    dashboard: bool = True,
    export: Path | None = None,
) -> None:
    """Load a saved export, optionally write it as JSON, and serve it for review.

    Serving ends when stopped or when *duration* runs out.

    A ``.db`` source is also the archive event edits persist to; a
    ``.json`` source is edited in server memory until an export saves the edits,
    and stopping with edits unsaved prints a warning naming the served source
    and the count (the stop goes ahead, also when *duration* ran out). The
    source served at the stop is the one named: an Import may have switched it
    to another ``.json``. Returns ``None``: review has no outcome beyond
    serving.

    Args:
        path: The export to review.
        projects: The configured projects, whose ``[monitor]`` TLS declaration the
            dashboard honors.
        duration: Seconds to serve before stopping; ``None`` serves until stopped.
        dashboard: Serve the dashboard. ``False`` only loads and checks the
            source (and writes *export*); no TLS is resolved and no server is built.
        export: Write the source as a format:1 JSON document here first. An edit
            made later in the dashboard is not in it.

    Raises:
        MonitorInputError: an invalid *duration*, or an *export* that cannot be written.
        ReviewSourceError: *path* is not a loadable monitor export.
        MonitorTlsError: the projects' declared dashboard TLS cannot be served.
    """
    from . import runner
    from .collector import MetricCollector
    from .export import is_archive_path
    from .server import MonitorServer
    from .tls import resolve_monitor_tls

    runner.check_duration(duration)
    document = (
        export_review(path=path, export=export)
        if export is not None
        else load_review_document(path=path)
    )
    if not dashboard:
        return
    tls = resolve_monitor_tls(projects=projects)
    server = MonitorServer(
        collector=MetricCollector(targets=[]),
        mode="review",
        document=document,
        source_name=path.name,
        tls_cert=tls.tls_cert if tls else None,
        tls_key=tls.tls_key if tls else None,
        archive_path=path if is_archive_path(path) else None,
    )
    try:
        await runner.run_bounded(collection=None, serve=server.serve, duration=duration)
    finally:
        unsaved = server.unsaved_changes
        if unsaved:
            noun, verb = ("change", "is") if unsaved == 1 else ("changes", "are")
            print_literal(
                f"Warning: {unsaved} unsaved {noun} to {server.source_name}"
                f" since the last export {verb} lost.",
                console=CONSOLE,
            )
