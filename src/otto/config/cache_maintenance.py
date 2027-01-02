"""Pure maintenance layer for otto's per-workspace caches: walk, clear, prune.

``otto_home()`` shards by :func:`otto.config.home.workspace_key`, and every
key directory holds otto's REBUILDABLE caches: the completion sub-caches
under ``completion/`` (:data:`otto.home_root.SCHEMA_DIRNAME`), one directory
of records per installation (``v<schema>-<hash>``, :func:`otto.home_root.schema_dir`)
beside the refresher's lock and requests; the remote-listing cache
(:data:`REMOTE_FILE_NAME`); the files of the one-file cache from before the
sub-caches (:data:`LEGACY_FILE_NAMES`), which nothing reads any more; the two
directories otto's pytest sessions write (:data:`SESSION_DIR_NAMES`: their
bytecode and pytest's cache); and possibly an ``env/`` directory that is a
REAL virtualenv from ``otto env create``. That venv must survive any
maintenance pass by construction, not by a case that happens to notice it --
so this module never removes a workspace directory except with
:func:`os.rmdir <pathlib.Path.rmdir>` (via ``Path.rmdir``), which *refuses*
to touch a non-empty directory. ``shutil.rmtree`` never appears here; if that
ever changes, an env-bearing workspace could vanish trunk and venv together,
and the boundary test in this module's test suite catches exactly that
mutation. The directories a pass does remove (a session directory, an entry
of ``completion/``) are emptied bottom-up by :func:`_remove_tree` --
``unlink`` for what is not a directory, ``rmdir`` for what is, never
following a symlink -- starting from their fixed names only, so ``env/`` is
never reached. A running refresher's lock and requests are left where they
are (:func:`otto.subcache_refresh.running`).

The second half of the safety argument is the matcher: :data:`_KEY_RE` is the
one place that decides whether a directory under ``home`` is a workspace this
module may touch at all. It is intentionally narrow (an 8-hex-char hash, a
dash, then a slug -- the live format from :func:`workspace_key
<otto.config.home.workspace_key>`) rather than "everything that isn't
special-cased", so a stray directory under ``~/.otto`` (a future cache, an
operator's own notes) is never a candidate just because nothing rules it out
first. Candidates come from :func:`Path.iterdir` with an explicit
``is_symlink()`` guard -- a symlinked workspace name is never followed, so a
prune can't be tricked into deleting cache files somewhere else on disk. Outside
workspaces, the same no-follow rule protects the named directories for lab
names, inventory snapshots and rendered declared lists.

The third leg is that every filesystem call that can fail for reasons outside
this module's control -- another process's permissions, a directory sitting
where a cache file's name is expected -- is caught locally and never aborts
the walk. `prune` and `clear_workspace` only ever report a file as removed
*after* the removal actually succeeded; `iter_workspaces` omits a workspace it
can't read rather than raising out of what would otherwise be a clean listing
of every other workspace. One locked-down or malformed workspace must never
hide every workspace after it just because directory iteration order is
arbitrary.

Every public function here takes ``home: Path`` (or a workspace ``Path``)
explicitly and never calls :func:`otto.config.home.otto_home`. That keeps
this module testable against a fake ``tmp_path`` home with no monkeypatching,
and the one caller that must resolve the *live* home --
``otto cache`` (the CLI layer, ``otto.cli.cache``) -- stays the only place that does.
"""

import os
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ..home_root import SCHEMA_DIRNAME

_KEY_RE = re.compile(r"[0-9a-f]{8}-.+")
"""Matches a live `workspace_key` directory name: 8 hex chars, dash, slug.

The boundary of what this module will ever touch -- see the module
docstring. Kept narrow on purpose: widening it to something like `.+` is
exactly the mutation `test_prune_ignores_non_matching_names` exists to catch.
"""

REMOTE_FILE_NAME = "remote_completion_cache.json"
"""The remote-listing cache's file in a workspace: pruned by its own age, as any cache file.

A literal so this module reads standalone, pinned equal to
:data:`otto.config.remote_completion_cache.REMOTE_CACHE_FILENAME` by
`test_cache_file_names_match_the_source_constants` (a module-level `assert`
would be elided under `python -O`)."""

LEGACY_FILE_NAMES = [
    "completion_cache.json",
    "completion_cache.names.ok",
    "completion_cache.tests.ok",
    ".completion_collect.lock",
    ".completion_collect.failed",
]
"""The one-file completion cache's files from before the sub-caches: the cache, its two
markers, and the stored-tables collect child's lock and cooldown.

No otto reads them any more (the sub-caches carried nothing over from them),
so `clear` and `prune` remove them whatever their age."""

_SCHEMA_DIR_RE = re.compile(r"v[0-9]+(-[0-9a-f]{8})?")
"""Matches an installation's records directory in ``completion/`` (``otto.home_root.schema_dir``).

``v<schema>-<hash>`` (:func:`otto.home_root.store_name`), and the bare ``v<schema>`` of
an otto from before the hash, which prune ages out like any other.

Pinned to that join by `test_the_schema_dir_matcher_matches_the_schema_dir`; every
other entry there (the refresher's lock and requests, observations) is bookkeeping."""

SESSION_DIR_NAMES = ["pycache", "pytest-cache"]
"""The directories otto's pytest sessions write in a workspace: bytecode, and pytest's cache.

Literals for the same reason as :data:`REMOTE_FILE_NAME`; pinned equal to
:data:`otto.config.home.PYCACHE_DIRNAME` and
:data:`otto.config.home.PYTEST_CACHE_DIRNAME` by
`test_session_dir_names_match_the_home_constants`. They go with the
workspace's cache: `clear` removes them, and `prune` removes them from a
workspace it leaves no young cache file in."""

LAB_NAMES_DIRNAME = "lab-names"
"""A home-level directory a pass reaches: scoped jsonnet sources' last known lab names.

Its records (``otto.labs.last_good``) are rebuildable diagnostics keyed by
source, not by workspace, so only the home-wide :func:`prune` (``otto cache
prune`` and ``otto cache clear --all``) removes them; bare
:func:`clear_workspace` never leaves its workspace. A literal for the same
reason as :data:`REMOTE_FILE_NAME`; pinned equal to
:data:`otto.config.home.LAB_NAMES_CACHE_DIRNAME` by
`test_lab_names_dirname_matches_the_home_constant`."""

SNAPSHOT_DIRNAME = "inventory-cache"
"""The home-level directory of inventory snapshots (``otto.inventory.cache.SnapshotCache``).

Each snapshot and its meta sidecar are rebuildable by one fetch, keyed by the
inventory's configuration rather than by workspace, so they go by the same
home-wide rule as :data:`LAB_NAMES_DIRNAME`'s records. A snapshot still in
use is rewritten on every fetch past its TTL, so its mtime stays young; one
for an inventory no longer declared, or whose configuration changed (a new
slug, a new file), is never rewritten again and ages past the cutoff.

A literal, not an import of :data:`otto.config.home.SNAPSHOT_CACHE_DIRNAME`:
the completion shim imports this module on its hot path, and importing
``otto.config.home`` from here costs that path stats the import budget does
not allow (``tracked_cache`` 2687 -> 2695). Pinned equal to the home constant
by `test_snapshot_dirname_matches_the_home_constant` instead."""

DECLARED_LISTS_DIRNAME = "declared-lists"
"""The home-level directory of rendered declared lists (``otto.config.declared_cache``).

Reached like :data:`LAB_NAMES_DIRNAME`: only the home-wide :func:`prune` (age
over 24 h, or every record under ``age_blind``) and :func:`clear_declared` (the
records of one workspace's projects) remove them. Pinned equal to
:data:`otto.config.home.DECLARED_CACHE_DIRNAME` by
`test_declared_dirname_matches_the_home_constant`."""

DECLARED_LISTS_MAX_AGE_SECONDS = 86_400
"""A declared-list record older than this is pruned: the age past which a lookup misses.

Pinned equal to :data:`otto.config.declared_cache.MAX_AGE_SECONDS` by
`test_declared_dirname_matches_the_home_constant`."""

_ENV_DIRNAME = "env"

DEFAULT_MAX_AGE_DAYS = 60.0
"""`prune`'s own default cutoff, and the single source for the CLI's `--age`
default and its `info` "over threshold" reporting -- a second literal `60.0`
in the CLI would drift from this one silently the next time either changes."""


@dataclass(frozen=True)
class WorkspaceInfo:
    """A snapshot of one workspace directory's cache footprint."""

    path: Path
    """Absolute path to the workspace directory."""

    key: str
    """The `workspace_key` directory name (``path.name``)."""

    cache_bytes: int
    """Total size of the cache files and session directories present, in bytes."""

    newest_cache_mtime: "float | None"
    """The newer of the two cache files' mtimes, or None if neither exists."""

    oldest_cache_mtime: "float | None"
    """The OLDER of the two cache files' mtimes, or None if neither exists.

    This is the number a maintenance pass actually acts on: `prune` decides
    per FILE, not per workspace, so a workspace with one fresh cache file and
    one stale one still loses the stale one even though `newest_cache_mtime`
    alone would read as "recently used". `otto cache info` reports
    age and "would prune" counts against THIS field for exactly that reason.
    """

    has_env: bool
    """Whether an `env/` virtualenv directory is present."""

    extra_entries: int
    """Count of entries that are neither a cache file, a session directory nor `env/`."""


@dataclass
class MaintenanceReport:
    """What a maintenance pass (`clear_workspace` or `prune`) did or would do.

    `retained_young` and `retained_nonempty` are DISJOINT -- a workspace
    never appears in both, and summing their lengths never double-counts a
    directory. `retained_young` holds every workspace keeping at least one
    cache file for being under the age cutoff, full stop. `retained_nonempty`
    holds only workspaces NOT already in `retained_young` whose directory
    survived an attempted removal (an `env/` virtualenv, most often, but
    also a file this process failed to unlink). A workspace `prune` never
    had any reason to touch at all -- no cache files present, nothing to
    remove or retain -- appears in NEITHER list.
    """

    files_removed: "list[Path]" = field(default_factory=list)
    """Cache files removed (or, under `dry_run`, that WOULD be removed)."""

    dirs_removed: "list[Path]" = field(default_factory=list)
    """Workspace directories removed because emptying them left nothing behind."""

    bytes_freed: int = 0
    """Total size of `files_removed`, in bytes."""

    retained_young: "list[Path]" = field(default_factory=list)
    """Workspaces with at least one cache file kept because it's under the age cutoff."""

    retained_nonempty: "list[Path]" = field(default_factory=list)
    """Workspaces (not already in `retained_young`) whose directory survived
    an attempted removal -- an `env/` virtualenv, most often, but also a
    file this process failed to unlink (permissions, or a directory sitting
    where a cache file's name was expected)."""

    failures: "list[Path]" = field(default_factory=list)
    """Files that were there but could not be removed (permissions, or a
    directory sitting where a file's name was expected), left as they were.
    Filled by the named-file removal behind `clear_workspace`; `prune`
    reports the same case through `retained_nonempty` instead."""


def _dedupe(paths: "list[Path]") -> "list[Path]":
    """Return *paths* with duplicates removed, keeping first-seen order."""
    seen: "set[Path]" = set()
    out: "list[Path]" = []
    for p in paths:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _is_real_dir(path: Path) -> bool:
    """Whether *path* is a directory itself, not a symlink to one.

    The one rule for what a pass may enter or empty: a workspace, a session
    directory, or a directory inside one. Following a symlinked one would
    let a pass reach files outside the home entirely. The rule itself is
    :func:`otto.utils.is_real_dir`, shared with the ``--log-days`` prune.
    """
    from ..utils import is_real_dir

    return is_real_dir(path)


def _candidates(home: Path) -> "list[Path]":
    """Workspace directories directly under *home* that match `_KEY_RE`.

    A missing *home* is an empty result, not an error -- otto's home is
    lazily created and a maintenance pass run before anything ever wrote to
    it has nothing to do. Symlinked entries are never candidates: following
    one would let a prune reach files outside `home` entirely.
    """
    try:
        entries = list(home.iterdir())
    except OSError:
        return []
    return [entry for entry in entries if _is_real_dir(entry) and _KEY_RE.fullmatch(entry.name)]


def _tree_bytes(path: Path) -> "int | None":
    """Total size of the files under directory *path*, or ``None`` when it is not a real one.

    A symlink named like a session directory is not one: it is never
    followed, measured or removed.
    """
    if not _is_real_dir(path):
        return None
    return sum(
        _size(Path(dirpath) / name)
        for dirpath, _dirnames, filenames in os.walk(path)
        for name in filenames
    )


def _size(path: Path) -> int:
    """*path*'s own size (a symlink's, not its target's); 0 when it cannot be read."""
    try:
        return path.lstat().st_size
    except OSError:
        return 0


def _remove_tree(path: Path) -> "int | None":
    """Empty and remove session directory *path* bottom-up; return the bytes freed.

    Everything that is not a directory (a symlink to one included) is
    unlinked, and every directory removed with ``rmdir`` once emptied, so no
    link is ever followed out of *path*. Returns ``None``, leaving whatever
    could not be removed, when *path* is not a real directory or is still
    there at the end.
    """
    if not _is_real_dir(path):
        return None
    freed = 0
    for dirpath, dirnames, filenames in os.walk(path, topdown=False):
        here = Path(dirpath)
        freed += sum(_remove_entry(here / name) or 0 for name in filenames)
        for name in dirnames:
            _remove_entry(here / name)
    return None if _remove_entry(path) is None else freed


def _remove_entry(entry: Path) -> "int | None":
    """Remove *entry* without following it: ``rmdir`` a real directory, else ``unlink``.

    Returns the bytes a removed non-directory held, ``0`` for a directory,
    and ``None`` when the removal failed.
    """
    try:
        if _is_real_dir(entry):
            entry.rmdir()
            return 0
        size = entry.lstat().st_size
        entry.unlink()
    except OSError:
        return None
    return size


def _remove_files(workspace: Path, names: "list[str]") -> MaintenanceReport:
    """Unlink each of *names* directly under *workspace*, never following a symlink.

    The named-file half of :func:`clear_workspace`. A *workspace* that is not a real
    directory (a symlink to one, most dangerously) is refused outright, with
    an empty report. A name that is absent is skipped; one that is there but
    cannot be unlinked (permissions, a directory sitting where a file's name
    is expected) is left as it was and recorded in ``failures``.
    """
    report = MaintenanceReport()
    if not _is_real_dir(workspace):
        return report
    for name in names:
        f = workspace / name
        try:
            st = f.lstat()
        except OSError:
            continue
        try:
            f.unlink(missing_ok=True)
        except OSError:
            report.failures.append(f)
            continue
        report.files_removed.append(f)
        report.bytes_freed += st.st_size
    return report


def _schema_dirs(workspace: Path) -> "list[Path]":
    """Return each installation's directory of records in *workspace*'s ``completion/``, sorted.

    Only real directories whose name :data:`_SCHEMA_DIR_RE` matches; empty
    when ``completion/`` is not a real directory or cannot be listed.
    """
    completion = workspace / SCHEMA_DIRNAME
    if not _is_real_dir(completion):
        return []
    try:
        entries = sorted(completion.iterdir())
    except OSError:
        return []
    return [e for e in entries if _SCHEMA_DIR_RE.fullmatch(e.name) and _is_real_dir(e)]


def _last_used(schema: Path) -> "float | None":
    """When *schema*'s directory of records was last written, or ``None`` when unreadable.

    Its own mtime: every record and sidecar is written by a rename into it
    (``otto.atomic_file.write_then_rename``), and a TAB in use has its records
    checked, and so rewritten, at least every check window.
    """
    try:
        return schema.lstat().st_mtime
    except OSError:
        return None


def prune_schema_dirs(
    workspace: Path,
    max_age: float,
    now: float,
    *,
    dry_run: bool = False,
    report: "MaintenanceReport | None" = None,
) -> "list[Path]":
    """Remove each installation's records directory unwritten for *max_age* seconds.

    The age is :func:`_last_used`'s at *now*, so the directory of another
    installation sharing the home (another version, location or schema) that
    is still in use stays, and so does this installation's while it is in use.
    Returns the directories removed (under *dry_run*, that would be); with
    *report*, each is added to it with its bytes. One that cannot be removed
    in full is left out.
    """
    removed = []
    for schema in _schema_dirs(workspace):
        written = _last_used(schema)
        if written is None or now - written < max_age:
            continue
        size = _tree_bytes(schema)
        freed = size if dry_run else _remove_tree(schema)
        if freed is None:
            continue
        removed.append(schema)
        if report is not None:
            report.files_removed.append(schema)
            report.bytes_freed += freed
    return removed


def _clear_completion(
    workspace: Path,
    *,
    dry_run: bool,
    report: MaintenanceReport,
    failures: "list[Path]",
    already: "Sequence[Path]" = (),
    own: bool = True,
) -> bool:
    """Remove everything in *workspace*'s ``completion/`` but a running refresher's lock, requests.

    Every installation's records, sidecars, failure files and publication locks,
    the refresher's state, observations and leftovers of a killed write or
    takeover; never a symlink followed. The workspace's refresher lock
    decides what stays: the pass takes it (:func:`otto.subcache_refresh.take`,
    which also takes over a lock whose refresher died) and holds it while it
    removes, so no refresher starts mid-pass. It removes only the requests
    it listed before it took the lock, each only while it is the file listed
    (a TAB that files one again makes a new file:
    :func:`otto.subcache_refresh.request`); one a TAB files from then on
    stays, and the pass's release (:func:`otto.subcache_refresh.release_or_drain`,
    on any exit) starts the refresher for it. *own* says *workspace* is this
    otto's own workspace: for another one (``prune`` and ``clear --all``
    walk every workspace), the release starts nothing, since a refresher
    started here would resolve this otto's workspace, not that one; the
    requests stay for that workspace's next TAB. The directory is removed once
    empty. A lock it cannot take is a running refresher's (or another
    host's, which only observation over time can judge stale): that lock,
    its takeover markers and tombstones, and ``requests/`` stay, and the
    refresher tolerates its records going under it
    (``otto.config.subcache_store._publish``). Under *dry_run* nothing is
    taken: :func:`otto.subcache_refresh.running` predicts it.

    Each entry removed (or, under *dry_run*, that would be) is added to
    *report* with its bytes; each that could not be is added to *failures*.
    *already* lists the entries this pass has already removed (or, under
    *dry_run*, reported): :func:`prune`'s records directories. A real pass no
    longer finds them; a dry run skips them, so both report one list.
    Returns whether ``completion/`` is (or would be) gone.
    """
    from ..subcache_refresh import (
        LOCK_DIRNAME,
        REQUESTS_DIRNAME,
        release_or_drain,
        running,
        take,
        workspace_lock,
    )

    completion = workspace / SCHEMA_DIRNAME
    if not _is_real_dir(completion):
        return False
    lock = workspace_lock(str(workspace))
    listed = _identities(_record_files(completion / REQUESTS_DIRNAME))
    if dry_run:
        held = running(str(workspace)) is not None
        ours = None
    else:
        ours = take(lock, time.time())
        held = ours is None
    left = False
    try:
        try:
            entries = sorted(completion.iterdir())
        except OSError:
            failures.append(completion)
            return False
        for entry in entries:
            if entry in already:
                continue
            if entry.name == LOCK_DIRNAME or (
                held and (entry.name == REQUESTS_DIRNAME or entry.name.startswith(LOCK_DIRNAME))
            ):
                continue
            # The requests listed before the lock was taken go one by one, each only while
            # it is the file listed: one filed from then on (anew, or again) is drained.
            removals = (
                [r for r in _record_files(entry) if listed.get(r) == _identity(r)]
                if entry.name == REQUESTS_DIRNAME
                else [entry]
            )
            for removal in removals:
                if _is_real_dir(removal):
                    size = _tree_bytes(removal)
                    freed = size if dry_run else _remove_tree(removal)
                else:
                    freed = _size(removal) if dry_run else _remove_entry(removal)
                if freed is None:
                    failures.append(removal)
                    left = True
                    continue
                report.files_removed.append(removal)
                report.bytes_freed += freed
            if entry.name == REQUESTS_DIRNAME and not dry_run:
                try:
                    entry.rmdir()
                except OSError:  # a request filed meanwhile: the release below drains it
                    left = True
    finally:
        # A request filed while the pass held the lock starts the refresher, as this otto
        # would: in this otto's own workspace only (another's waits for its next TAB).
        if ours is not None:
            if not own:
                lock.release(ours)
                left = left or bool(_record_files(completion / REQUESTS_DIRNAME))
            elif release_or_drain(lock, ours, str(workspace), os.environ):
                left = True
    if held or left:
        return False
    if dry_run:
        return True
    try:
        completion.rmdir()
    except OSError:  # something appeared meanwhile (a TAB's request): a later pass's
        return False
    return True


def clear_workspace(workspace: Path) -> MaintenanceReport:
    """Unconditionally remove the caches and session directories in *workspace*.

    One directory only. No age check, and the workspace itself stays: this is
    the engine behind clearing the CURRENT workspace's cache (`otto cache
    clear`), which must keep existing regardless of what else lives in it.
    The legacy and remote cache files go, and everything under
    ``completion/`` but a running refresher's lock and requests
    (:func:`_clear_completion`). A file this process can't actually remove
    (permissions, or a directory sitting where a cache file's name is
    expected) is left exactly as it was, never appears in `files_removed` and
    is listed in `failures`, as is an entry of ``completion/`` left in part;
    a session directory that is still there afterwards is not claimed either
    -- the report only ever claims what really happened. A symlinked
    *workspace* is refused outright, session directories included.
    """
    report = _remove_files(workspace, [*LEGACY_FILE_NAMES, REMOTE_FILE_NAME])
    if not _is_real_dir(workspace):
        return report
    _clear_completion(workspace, dry_run=False, report=report, failures=report.failures)
    for name in SESSION_DIR_NAMES:
        freed = _remove_tree(workspace / name)
        if freed is not None:
            report.files_removed.append(workspace / name)
            report.bytes_freed += freed
    return report


def iter_workspaces(home: Path) -> "list[WorkspaceInfo]":
    """Return one `WorkspaceInfo` per workspace directory under *home*.

    Sorted oldest-cache-first (by `oldest_cache_mtime`, ascending), with
    `None` mtimes -- a workspace with no cache at all -- sorted last, since
    there is no age to compare them by. A cache's age is its file's mtime, or
    a records directory's (:func:`_last_used`), the ages `prune` decides by.
    Sorting on `oldest_cache_mtime` rather than `newest_cache_mtime` is
    deliberate: `prune` decides per cache (see its own docstring), so the
    STALEST one in a workspace is what makes it prune-worthy, and a caller
    sorting/rendering by "how prune-worthy is this workspace" needs the two
    to agree -- `otto cache info` renders `oldest_cache_mtime` in its age
    column, and a workspace's rank in this list must match the number printed
    next to it, not a different one.

    A workspace this process cannot read (permissions, most often) is
    OMITTED from the result rather than raising or appearing as a degraded
    record. This is the read-only side of a maintenance pass --
    `otto cache info` walks every workspace to summarize it -- and one
    unreadable directory must never crash a listing that would otherwise
    show every other workspace fine.
    """
    infos = []
    known = [*LEGACY_FILE_NAMES, REMOTE_FILE_NAME, SCHEMA_DIRNAME, *SESSION_DIR_NAMES, _ENV_DIRNAME]
    for ws in _candidates(home):
        try:
            cache_bytes = 0
            mtimes: list[float] = []
            for name in [*LEGACY_FILE_NAMES, REMOTE_FILE_NAME]:
                try:
                    st = (ws / name).lstat()
                except OSError:
                    continue
                cache_bytes += st.st_size
                mtimes.append(st.st_mtime)
            mtimes.extend(m for d in _schema_dirs(ws) if (m := _last_used(d)) is not None)
            cache_bytes += sum(
                size
                for name in [SCHEMA_DIRNAME, *SESSION_DIR_NAMES]
                if (size := _tree_bytes(ws / name)) is not None
            )
            has_env = (ws / _ENV_DIRNAME).is_dir()
            extra_entries = sum(1 for entry in ws.iterdir() if entry.name not in known)
        except OSError:
            continue
        infos.append(
            WorkspaceInfo(
                path=ws,
                key=ws.name,
                cache_bytes=cache_bytes,
                newest_cache_mtime=max(mtimes, default=None),
                oldest_cache_mtime=min(mtimes, default=None),
                has_env=has_env,
                extra_entries=extra_entries,
            )
        )
    infos.sort(key=lambda i: (i.oldest_cache_mtime is None, i.oldest_cache_mtime or 0.0))
    return infos


def _prune_files(
    ws: Path, cutoff: float, *, dry_run: bool, age_blind: bool, report: MaintenanceReport
) -> "set[str] | None":
    """Remove *ws*'s legacy files and, older than *cutoff*, its remote cache file.

    Returns the names removed (under *dry_run*, that would be); ``None`` when
    the remote file is young and kept. A file that cannot be removed is left
    for the workspace's rmdir to see.
    """
    removed: set[str] = set()
    young = False
    for name in [*LEGACY_FILE_NAMES, REMOTE_FILE_NAME]:
        f = ws / name
        try:
            st = f.lstat()
        except OSError:
            continue
        # A legacy file is dead whatever its age: no otto reads it any more.
        if name == REMOTE_FILE_NAME and not (age_blind or st.st_mtime < cutoff):
            young = True
            continue
        if not dry_run:
            try:
                f.unlink(missing_ok=True)
            except OSError:
                continue
        report.files_removed.append(f)
        report.bytes_freed += st.st_size
        removed.add(name)
    return None if young else removed


def prune(
    home: Path,
    *,
    max_age_days: float = DEFAULT_MAX_AGE_DAYS,
    dry_run: bool = False,
    age_blind: bool = False,
) -> MaintenanceReport:
    """Remove caches older than *max_age_days* across every workspace under *home*.

    Per workspace: the legacy files (:data:`LEGACY_FILE_NAMES`) whatever their
    age; the remote cache file when it is older than the cutoff; each
    installation's directory of sub-caches nothing has written within it
    (:func:`prune_schema_dirs`), and once none is left the rest of
    ``completion/`` but a running refresher's lock and requests
    (:func:`_clear_completion`). A workspace's session directories
    (:data:`SESSION_DIR_NAMES`) go with its cache: they are removed wherever
    the pass keeps no young cache, a workspace holding them and no cache at
    all included. Such a workspace loses its ``pycache/`` on every prune, by
    intent: with no cache there is nothing to tell a workspace in use from an
    abandoned one, and bytecode is recompiled on the next import.

    ``age_blind=True`` drops the age check entirely -- every cache goes
    regardless of age -- which is the engine behind
    ``otto cache clear --all``. ``dry_run=True`` reports exactly what would
    happen (including which directories would empty out and get `rmdir`'d)
    without touching the filesystem.

    A workspace directory is `rmdir`'d -- never `rmtree`'d -- once emptying
    it of caches leaves nothing behind. The safety here is not a
    pre-check that predicts emptiness and only then calls `rmdir`: it is
    calling `rmdir` UNCONDITIONALLY (outside `dry_run`, and only for a
    workspace that actually had a cache to act on) and trusting the
    OSError it raises on a non-empty directory. An `env/` virtualenv makes
    that call fail every time, so an env-bearing workspace always survives
    with its caches gone and the directory intact. Swap that call for
    `shutil.rmtree` and this stops being true -- `rmtree` does not refuse a
    non-empty directory, it deletes it, env and all.

    A single file this process can't remove (permissions, or a directory
    sitting where a cache file's name is expected) is caught locally: it is
    never counted in `files_removed`/`bytes_freed`, and the walk moves on to
    the next workspace rather than aborting -- directory iteration order is
    arbitrary, so an error early in the walk must never silently skip every
    workspace after it.

    Records under *home*'s :data:`LAB_NAMES_DIRNAME` and :data:`SNAPSHOT_DIRNAME` follow the same
    rule as a cache file: each one older than the cutoff (any one, ``age_blind``)
    is removed (:func:`_prune_records`); so are the rendered declared lists' under
    :data:`DECLARED_LISTS_DIRNAME`, aged over :data:`DECLARED_LISTS_MAX_AGE_SECONDS`
    or *max_age_days*, whichever is younger.
    """
    now = time.time()
    max_age = max_age_days * 86400
    cutoff = now - max_age
    report = MaintenanceReport()
    for dirname, dir_cutoff in (
        (LAB_NAMES_DIRNAME, cutoff),
        (SNAPSHOT_DIRNAME, cutoff),
        (DECLARED_LISTS_DIRNAME, max(cutoff, now - DECLARED_LISTS_MAX_AGE_SECONDS)),
    ):
        _prune_records(
            home / dirname, cutoff=dir_cutoff, dry_run=dry_run, age_blind=age_blind, report=report
        )
    for ws in _candidates(home):
        removed_names = _prune_files(
            ws, cutoff, dry_run=dry_run, age_blind=age_blind, report=report
        )
        young_here = removed_names is None
        removed_names_here = removed_names or set()
        touched = young_here or bool(removed_names_here)
        if _is_real_dir(ws / SCHEMA_DIRNAME):
            touched = True
            schemas = _schema_dirs(ws)
            gone = (
                []
                if age_blind
                else prune_schema_dirs(ws, max_age, now, dry_run=dry_run, report=report)
            )
            if len(gone) < len(schemas) and not age_blind:
                young_here = True
            # prune reports a file it could not remove through the workspace's rmdir
            elif _clear_completion(
                ws, dry_run=dry_run, report=report, failures=[], already=gone, own=_is_own(ws)
            ):
                removed_names_here.add(SCHEMA_DIRNAME)
        if young_here:
            report.retained_young.append(ws)
        else:
            # The session directories go with the workspace's cache: with no
            # cache at all, on every prune (see the docstring).
            for name in SESSION_DIR_NAMES:
                d = ws / name
                size = _tree_bytes(d)
                if size is None:
                    continue
                touched = True
                freed = size if dry_run else _remove_tree(d)
                if freed is None:
                    continue
                report.files_removed.append(d)
                report.bytes_freed += freed
                removed_names_here.add(name)
        if not touched:
            continue  # nothing here for this pass to act on either way
        if dry_run:
            emptied = not [
                entry.name for entry in ws.iterdir() if entry.name not in removed_names_here
            ]
            if emptied:
                report.dirs_removed.append(ws)
            elif not young_here:
                report.retained_nonempty.append(ws)
            continue
        try:
            ws.rmdir()  # refuses non-empty -- an env/ dir always survives
        except OSError:
            if not young_here:
                report.retained_nonempty.append(ws)
        else:
            report.dirs_removed.append(ws)
    report.retained_young = _dedupe(report.retained_young)
    report.retained_nonempty = _dedupe(report.retained_nonempty)
    return report


def _is_own(workspace: Path) -> bool:
    """Whether *workspace* is this otto's own workspace home (where a refresher it starts runs)."""
    from .home import workspace_home

    try:
        return workspace.samefile(workspace_home())
    except (OSError, ValueError):
        return False


def _identity(path: Path) -> "tuple[int, int, int, int] | None":
    """Return what tells the request file at *path* from another filed there later; ``None``: none.

    Its inode, modification time and inode change time. Not the refresher
    lock's identity (``otto.subcache_refresh._identity``: inode and change
    time), which must hold across writes inside the lock: a request filed
    again a moment after the one listed can reuse its inode within one tick
    of the change-time clock, and only its modification time then differs.
    """
    try:
        st = path.lstat()
    except OSError:
        return None
    return (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns)


def _identities(paths: "list[Path]") -> "dict[Path, tuple[int, int, int, int] | None]":
    """Return each of *paths*' :func:`_identity`, by path."""
    return {path: _identity(path) for path in paths}


def _record_files(directory: Path) -> "list[Path]":
    """Return what sits directly in *directory* and is not a directory, sorted.

    Empty when *directory* is not a real directory (a symlink to one is never
    entered) or cannot be listed.
    """
    if not _is_real_dir(directory):
        return []
    try:
        entries = sorted(directory.iterdir())
    except OSError:
        return []
    return [entry for entry in entries if not _is_real_dir(entry)]


def clear_declared(
    home: Path,
    project_roots: "Sequence[Path]",
    *,
    dry_run: bool = False,
    report: "MaintenanceReport | None" = None,
) -> MaintenanceReport:
    """Remove the rendered declared lists under *home* whose project is one of *project_roots*.

    Bare ``otto cache clear``: the records of the current workspace's projects,
    never another workspace's. A record names its project root; one that cannot
    be read or names no root of *project_roots* is left. A symlink is never
    followed. A record that cannot be removed is left and listed in ``failures``,
    as :func:`clear_workspace` does. With *report*, the result is added to it
    (so a bare ``clear`` is one report) and it is returned.
    """
    import json

    from ..utils import root_key

    mine = {root_key(str(r)) for r in project_roots}
    if report is None:
        report = MaintenanceReport()
    for entry in _record_files(home / DECLARED_LISTS_DIRNAME):
        try:
            if entry.is_symlink():
                continue
            root = json.loads(entry.read_bytes())["project_root"]
            st = entry.lstat()
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if not isinstance(root, str) or root_key(root) not in mine:
            continue
        if not dry_run and _remove_entry(entry) is None:
            report.failures.append(entry)
            continue
        report.files_removed.append(entry)
        report.bytes_freed += st.st_size
    return report


def _prune_records(
    directory: Path, *, cutoff: float, dry_run: bool, age_blind: bool, report: MaintenanceReport
) -> None:
    """Remove the records in *directory* older than *cutoff* into *report*.

    Serves the last-known-lab-name records and the rendered declared lists.
    Only what sits directly in a real *directory* and
    is not a directory itself is a candidate (a record, or a temporary an
    interrupted write left); a symlink is unlinked, never followed, and a
    symlinked directory is not entered. A record's age is its file's mtime:
    when its names were first recorded, so a record pruned while still right
    is written again by its source's next complete read. The directory itself
    stays. A record that cannot be removed is left as it is and not reported.
    """
    for entry in _record_files(directory):
        try:
            st = entry.lstat()
        except OSError:
            continue
        if not (age_blind or st.st_mtime < cutoff):
            continue
        if not dry_run and _remove_entry(entry) is None:
            continue
        report.files_removed.append(entry)
        report.bytes_freed += st.st_size
