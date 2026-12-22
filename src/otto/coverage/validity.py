"""Report-time validity for manual captures anchored to ``base_commit`` (spec §7).

Anchor resolution per capture: one tree-wide diff (:class:`~otto.coverage.anchor.AnchorResolver`)
answers every file, following renames to their new path; when ``base_commit``
itself is unresolvable (GC'd/shallow), each file falls back to the per-file
blob chain (fast-path blob match → blob diff → unverifiable, whole file
stale, loud warning).  Valid lines are loaded into the store under the
capture's tier; stale lines are marked but carry no hits; aging marks
valid-but-old manual evidence.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .anchor import AnchorResolver
from .capture import gitio
from .capture.model import Capture, CaptureFileCov
from .capture.remap import LineRemapper, parse_u0_hunks
from .capture.supersede import supersede_key
from .store.model import CoverageStore, FileRecord, LineRecord, RunSource, insert_file_hits

logger = logging.getLogger(__name__)


def register_capture_run(
    store: CoverageStore, capture: Capture, *, source: RunSource, run_dir: str = ""
) -> int:
    """Register one capture as a run; returns its run id.

    *source* names the input the capture was folded from, and *run_dir* the
    run directory an e2e (``"run"``) capture came from. The run's tier, host
    and product are the capture's context,
    :func:`~otto.coverage.capture.supersede.supersede_key`, so the run and its
    supersede context name one host. The label is ``add_run``'s own,
    ``<host>/<product>``.
    """
    context = supersede_key(capture)
    return store.add_run(
        tier=context.tier,
        source=source,
        board=capture.board,
        host=context.host,
        product=context.product,
        run_dir=run_dir,
        labs=capture.labs,
        captured_at=capture.captured_at,
        tester=capture.tester,
        ticket=capture.ticket,
        note=capture.note,
        base_commit=capture.base_commit,
        dirty_remap=capture.dirty_remap,
    )


def _record_stale_run_for_line(line_rec: LineRecord, run_id: int | None) -> None:
    """Record a revoked run on a stale line."""
    if run_id is not None and run_id not in line_rec.stale_runs:
        line_rec.stale_runs.append(run_id)


@dataclass
class _RemappedFile:
    """One file's capture coverage in current-worktree coordinates."""

    lines: dict[int, int] = field(default_factory=dict)
    branches: dict[int, list[tuple[int, int, int | None]]] = field(default_factory=dict)
    # Executed lines that have no new position (changed or deleted since the base).
    stale_linenos: list[int] = field(default_factory=list)


def _remap_file(remapper: LineRemapper, fc: CaptureFileCov) -> _RemappedFile:
    """Move *fc*'s line hits and branch triples through *remapper*.

    Hits that land on one new line add up; an old line with no new position is
    dropped, and recorded in ``stale_linenos`` when it was executed.
    """
    out = _RemappedFile()
    for lineno, count in fc.lines.items():
        new_line = remapper.old_to_new(lineno)
        if new_line is None:
            if count > 0:
                out.stale_linenos.append(lineno)
            continue
        out.lines[new_line] = out.lines.get(new_line, 0) + count
    for lineno, triples in fc.branches.items():
        new_line = remapper.old_to_new(lineno)
        if new_line is not None:
            out.branches.setdefault(new_line, []).extend(triples)
    return out


def load_capture_into_store(
    store: CoverageStore, capture: Capture, project_root: Path, run_id: int | None = None
) -> None:
    """Fold a base_commit==HEAD (e2e-kind) capture into *store* verbatim.

    The caller has already verified ``capture.base_commit`` equals the
    tree's HEAD, so the capture's coordinates *are* the current-worktree
    coordinates and no anchor chain / remap is needed. Unlike
    :func:`apply_manual_capture` this sets no validity states — an automated
    capture carries no human session to attribute.
    """
    store.register_tier(capture.tier)
    for rel_str, fc in capture.files.items():
        file_rec = store.get_or_create_file(path=project_root / Path(rel_str))
        insert_file_hits(store, file_rec, capture.tier, fc.lines, fc.branches, run_id=run_id)


def load_dirty_capture_into_store(
    store: CoverageStore, capture: Capture, project_root: Path, run_id: int | None = None
) -> None:
    """Fold a base_commit==HEAD e2e capture in, remapping HEAD → dirty working tree.

    An e2e capture carries no anchor chain: its coordinates are the exact
    ``base_commit``'s line numbers. The caller has verified
    ``capture.base_commit`` equals HEAD, but when the working tree is
    *dirty* the renderer reads the edited on-disk source, so a verbatim
    insert (:func:`load_capture_into_store`) would misalign every hit
    past a local edit. Remap each file's line/branch
    numbers from HEAD (OLD) to the working tree (NEW) using the same ``-U0``
    worktree diff + ``LineRemapper`` the manual anchor chain uses; hits
    on locally-modified lines have no NEW counterpart and are dropped.
    """
    store.register_tier(capture.tier)
    for rel_str, fc in capture.files.items():
        relpath = Path(rel_str)
        remapper = LineRemapper(parse_u0_hunks(gitio.diff_worktree_file_u0(project_root, relpath)))

        mapped = _remap_file(remapper, fc)

        file_rec = store.get_or_create_file(path=project_root / relpath)
        insert_file_hits(
            store, file_rec, capture.tier, mapped.lines, mapped.branches, run_id=run_id
        )


def _is_aging(capture: Capture, max_age_days: int | None, today: datetime | None) -> bool:
    if max_age_days is None:
        return False
    try:
        captured = datetime.strptime(capture.captured_at, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        logger.warning(
            "Manual capture %s (board %s) has a blank/unparseable captured_at %r; "
            "treating as not aging.",
            capture.ticket,
            capture.board,
            capture.captured_at,
        )
        return False
    now = today or datetime.now(timezone.utc)
    return (now - captured).days > max_age_days


def _apply_unverifiable_capture(
    file_rec: FileRecord,
    capture: Capture,
    rel_str: str,
    fc: CaptureFileCov,
    run_id: int | None,
) -> None:
    """Mark one unverifiable file's executed lines stale (base_commit+blob both gone).

    Never-executed (count 0) lines are skipped — as
    :func:`_remap_file` skips them for a mapped file, so a run is never listed STALE on
    a line it never actually ran.
    """
    logger.warning(
        "Manual capture %s/%s is unverifiable (file deleted, or base_commit %s and blob "
        "missing) — treating as stale; re-capture to refresh.",
        capture.ticket,
        rel_str,
        capture.base_commit[:12],
    )
    for lineno, count in fc.lines.items():
        if count == 0:
            continue
        lr = file_rec.get_or_create_line(lineno)
        if lr.state is None and not lr.hits.is_hit():
            lr.state = "stale"
        _record_stale_run_for_line(lr, run_id)


def apply_manual_capture(
    store: CoverageStore,
    capture: Capture,
    project_root: Path,
    max_age_days: int | None,
    today: datetime | None = None,
    run_id: int | None = None,
) -> None:
    """Fold one manual capture into *store* with validity states."""
    store.register_tier(capture.tier)
    aging = _is_aging(capture, max_age_days, today)
    if aging and run_id is not None:
        store.runs[run_id].aging = True

    resolver = AnchorResolver(project_root, capture.base_commit, files=capture.files)
    for rel_str, fc in capture.files.items():
        relpath = Path(rel_str)
        result = resolver.resolve(relpath, fc)
        if result.new_relpath is None:
            file_rec = store.get_or_create_file(path=project_root / relpath)
            _apply_unverifiable_capture(file_rec, capture, rel_str, fc, run_id)
            continue
        file_rec = store.get_or_create_file(path=project_root / result.new_relpath)
        remapper = LineRemapper(result.hunks)

        # Remap base_commit (OLD) coordinates → current-worktree (NEW)
        # coordinates. Lines with no new position (changed/deleted since
        # base_commit) are recorded for stale marking at their own
        # base_commit line number — a nearby-enough anchor for a human to
        # find.
        mapped = _remap_file(remapper, fc)
        mapped_lines = mapped.lines
        stale_linenos = mapped.stale_linenos

        insert_file_hits(
            store, file_rec, capture.tier, mapped_lines, mapped.branches, run_id=run_id
        )

        # Covered wins over a stale marker from an earlier capture: when this
        # (later) capture validly credits a line that a previous capture left
        # flagged "stale", clear the stale state so the freshly-covered line
        # no longer reads as unverifiable.
        for new_line, count in mapped_lines.items():
            if count > 0:
                lr = file_rec.lines.get(new_line)
                if lr is not None and lr.state == "stale":
                    lr.state = None

        if aging:
            for new_line, count in mapped_lines.items():
                if count > 0:
                    lr = file_rec.get_or_create_line(new_line)
                    if lr.state is None:
                        lr.state = "aging"

        for lineno in stale_linenos:
            lr = file_rec.get_or_create_line(lineno)
            if not lr.hits.is_hit():
                lr.state = "stale"
            _record_stale_run_for_line(lr, run_id)
