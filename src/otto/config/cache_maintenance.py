"""Pure maintenance layer for otto's per-workspace caches: walk, clear, prune.

``otto_home()`` shards by :func:`otto.config.home.workspace_key`, and every
key directory holds one directory per install of otto
(:func:`otto.home_root.install_dirname`, matched by
:data:`_INSTALL_RE`) with up to two REBUILDABLE cache files in it
(:data:`otto.config.completion_cache.CACHE_FILENAME`,
:data:`otto.config.remote_completion_cache.REMOTE_CACHE_FILENAME`) and their
markers -- an older otto kept them in the key directory itself, where a pass
still finds them (:func:`_cache_dirs`) -- the two
REBUILDABLE directories otto's pytest sessions write
(:data:`SESSION_DIR_NAMES`: their bytecode and pytest's cache), and
possibly an ``env/`` directory that is a REAL virtualenv from ``otto env
create``. That venv must survive any maintenance pass by construction, not by
a case that happens to notice it -- so this module never removes a directory
except with :func:`os.rmdir <pathlib.Path.rmdir>` (via ``Path.rmdir``), which
*refuses* to touch a non-empty directory. ``shutil.rmtree`` never appears
here; if that ever changes, an env-bearing workspace could vanish trunk and
venv together, and the boundary test in this module's test suite catches
exactly that mutation. The two session directories are emptied bottom-up by
:func:`_remove_tree` -- ``unlink`` for what is not a directory, ``rmdir`` for
what is, never following a symlink -- starting from their fixed names only,
so ``env/`` is never reached.

The second half of the safety argument is the matcher: :data:`_KEY_RE` is the
one place that decides whether a directory under ``home`` is a workspace this
module may touch at all. It is intentionally narrow (an 8-hex-char hash, a
dash, then a slug -- the live format from :func:`workspace_key
<otto.config.home.workspace_key>`) rather than "everything that isn't
special-cased", so a stray directory under ``~/.otto`` (a future cache, an
operator's own notes) is never a candidate just because nothing rules it out
first. Candidates come from :func:`Path.iterdir` with an explicit
``is_symlink()`` guard -- a symlinked workspace name is never followed, so a
prune can't be tricked into deleting cache files somewhere else on disk. The
one thing a pass reaches outside a workspace is named, not matched: the
records directly in the home's :data:`LAB_NAMES_DIRNAME`, which only the
home-wide :func:`prune` removes, under the same no-follow rule.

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

import contextlib
import os
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

_KEY_RE = re.compile(r"[0-9a-f]{8}-.+")
"""Matches a live `workspace_key` directory name: 8 hex chars, dash, slug.

The boundary of what this module will ever touch -- see the module
docstring. Kept narrow on purpose: widening it to something like `.+` is
exactly the mutation `test_prune_ignores_non_matching_names` exists to catch.
"""

_INSTALL_RE = re.compile(r"install-[0-9a-f]{8}")
"""Matches an install's directory in a workspace (``otto.home_root.install_dirname``).

As narrow as :data:`_KEY_RE`, for the same reason: a pass enters only a
directory this pattern names, and never a symlink to one."""

CACHE_FILE_NAMES = [
    "completion_cache.json",
    "remote_completion_cache.json",
    "completion_cache.names.ok",
    "completion_cache.tests.ok",
    "completion_cache.code.ok",
]
"""The five prune-target filenames, one per workspace directory.

Written as literals (not `[CACHE_FILENAME, REMOTE_CACHE_FILENAME,
*MARKER_FILENAMES.values()]`) so this list reads standalone. The three marker
files are derived state the shim recreates on its next validating pass, never
handmade -- so `clear` and `prune` remove them right along with the cache
files they vouch for. Deliberately NOT pinned by a module-level `assert`:
that would be elided entirely under `python -O`, silently disarming the one
check that would catch this list drifting from its five source constants.
`test_cache_file_names_matches_the_source_constants` in this module's test
suite is the pin instead -- it runs every time, `-O` or not.
"""

SESSION_DIR_NAMES = ["pycache", "pytest-cache"]
"""The directories otto's pytest sessions write in a workspace: bytecode, and pytest's cache.

Literals for the same reason as :data:`CACHE_FILE_NAMES`; pinned equal to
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
reason as :data:`CACHE_FILE_NAMES`; pinned equal to
:data:`otto.config.home.LAB_NAMES_CACHE_DIRNAME` by
`test_lab_names_dirname_matches_the_home_constant`."""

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

MARKER_FILENAMES = {
    "names": "completion_cache.names.ok",
    "tests": "completion_cache.tests.ok",
    "code": "completion_cache.code.ok",
}
"""The three markers beside the cache, each an mtime and nothing else.

``names``: a fresh one lets the shim skip its stat pass of the ``names`` key
set. ``tests``: when the test tables were last checked; a test-name TAB starts
the collect child once it is older than the shim's check window
(``otto._shim_complete.CHECK_WINDOW_SECONDS``). ``code``: when the code the
entries were built from was last found current; once it is older than
:data:`otto.home_root.CODE_CHECK_SECONDS` a reader digests that code again
(:func:`otto.home_root.code_is_current`). Pinned equal to
`otto._shim_complete.MARKER_FILENAMES` by tests/unit/shim."""


def marker_path(cache_dir: Path, which: str) -> Path:
    """Return the *which* marker (``names``, ``tests`` or ``code``) in the cache's *cache_dir*.

    otto.config's one join of a marker's path. The shim has its own
    (``otto._shim_complete.marker_path``), since ``otto.config`` may not import
    the shim; tests/unit/shim pins the two equal for every marker.
    """
    return cache_dir / MARKER_FILENAMES[which]


SHIM_WINDOW_SECONDS = 60
"""How long the ``names`` marker is trusted (Chris, 2026-09-04: one minute). Mirrored in
otto._shim_complete."""

CHECK_WINDOW_SECONDS = 10 * 60
"""How long a check of the test tables holds: a test-name TAB starts the collect child
once the ``tests`` marker is older (Chris, 2026-09-28: ten minutes). Mirrored in
otto._shim_complete."""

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


def _install_dirs(workspace: Path) -> "list[Path]":
    """Return the install directories in *workspace* (:data:`_INSTALL_RE`), real ones, sorted.

    A symlink named like one is never entered: following it would let a pass
    reach files outside the home.
    """
    try:
        entries = list(workspace.iterdir())
    except OSError:
        return []
    return sorted(e for e in entries if _is_real_dir(e) and _INSTALL_RE.fullmatch(e.name))


def _cache_dirs(workspace: Path) -> "list[Path]":
    """Every directory of *workspace* that holds :data:`CACHE_FILE_NAMES`.

    The workspace itself (where an older otto kept them) and each install's
    directory (:func:`_install_dirs`).
    """
    return [workspace, *_install_dirs(workspace)]


def _rmdir(path: Path) -> bool:
    """``rmdir`` *path*: it refuses a non-empty directory, which is the point."""
    try:
        path.rmdir()
    except OSError:
        return False
    return True


def _emptied_installs(workspace: Path, removed: "set[Path]", *, dry_run: bool) -> "list[Path]":
    """``rmdir`` each install directory of *workspace* that a pass emptied; return those gone.

    ``rmdir`` refuses anything else. Under *dry_run* nothing is removed, and
    the result is the directories whose every entry is in *removed*, the
    paths the pass would have removed.
    """
    gone: list[Path] = []
    for install in _install_dirs(workspace):
        if dry_run:
            with contextlib.suppress(OSError):  # unreadable: it would not empty
                if all(entry in removed for entry in install.iterdir()):
                    gone.append(install)
        elif _rmdir(install):
            gone.append(install)
    return gone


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


def clear_workspace(workspace: Path) -> MaintenanceReport:
    """Unconditionally remove the cache files and session directories in *workspace*.

    One directory only. No age check, and the workspace itself stays: this is
    the engine behind clearing the CURRENT workspace's cache (`otto cache
    clear`), which must keep existing regardless of what else lives in it.
    A file this process can't actually remove (permissions, or a directory
    sitting where a cache file's name is expected) is left exactly as it was,
    never appears in `files_removed` and is listed in `failures`; a session
    directory that is still there afterwards is not claimed either -- the
    report only ever claims what really happened. A symlinked *workspace* is
    refused outright, session directories included.
    """
    report = MaintenanceReport()
    if not _is_real_dir(workspace):
        return report
    for directory in _cache_dirs(workspace):
        removed = _remove_files(directory, CACHE_FILE_NAMES)
        report.files_removed += removed.files_removed
        report.failures += removed.failures
        report.bytes_freed += removed.bytes_freed
        if directory != workspace:
            _rmdir(directory)  # an install's directory goes once it is empty
    for name in SESSION_DIR_NAMES:
        freed = _remove_tree(workspace / name)
        if freed is not None:
            report.files_removed.append(workspace / name)
            report.bytes_freed += freed
    return report


def iter_workspaces(home: Path) -> "list[WorkspaceInfo]":
    """Return one `WorkspaceInfo` per workspace directory under *home*.

    Sorted oldest-cache-first (by `oldest_cache_mtime`, ascending), with
    `None` mtimes -- a workspace with no cache files at all -- sorted last,
    since there is no age to compare them by. Sorting on `oldest_cache_mtime`
    rather than `newest_cache_mtime` is deliberate: `prune` decides per FILE
    (see its own docstring), so the STALEST file in a workspace is what makes
    it prune-worthy, and a caller sorting/rendering by "how prune-worthy is
    this workspace" needs the two to agree -- `otto cache info`
    renders `oldest_cache_mtime` in its age column, and a workspace's rank in
    this list must match the number printed next to it, not a different one.

    A workspace this process cannot read (permissions, most often) is
    OMITTED from the result rather than raising or appearing as a degraded
    record. This is the read-only side of a maintenance pass --
    `otto cache info` walks every workspace to summarize it -- and one
    unreadable directory must never crash a listing that would otherwise
    show every other workspace fine.
    """
    infos = []
    for ws in _candidates(home):
        try:
            cache_bytes = 0
            newest_mtime: "float | None" = None
            oldest_mtime: "float | None" = None
            for f in (d / name for d in _cache_dirs(ws) for name in CACHE_FILE_NAMES):
                try:
                    st = f.lstat()
                except OSError:
                    continue
                cache_bytes += st.st_size
                if newest_mtime is None or st.st_mtime > newest_mtime:
                    newest_mtime = st.st_mtime
                if oldest_mtime is None or st.st_mtime < oldest_mtime:
                    oldest_mtime = st.st_mtime
            cache_bytes += sum(
                size for name in SESSION_DIR_NAMES if (size := _tree_bytes(ws / name)) is not None
            )
            has_env = (ws / _ENV_DIRNAME).is_dir()
            installs = _install_dirs(ws)
            extra_entries = sum(
                1
                for entry in ws.iterdir()
                if entry.name not in [*CACHE_FILE_NAMES, *SESSION_DIR_NAMES, _ENV_DIRNAME]
                and entry not in installs
            )
        except OSError:
            continue
        infos.append(
            WorkspaceInfo(
                path=ws,
                key=ws.name,
                cache_bytes=cache_bytes,
                newest_cache_mtime=newest_mtime,
                oldest_cache_mtime=oldest_mtime,
                has_env=has_env,
                extra_entries=extra_entries,
            )
        )
    infos.sort(key=lambda i: (i.oldest_cache_mtime is None, i.oldest_cache_mtime or 0.0))
    return infos


def prune(
    home: Path,
    *,
    max_age_days: float = DEFAULT_MAX_AGE_DAYS,
    dry_run: bool = False,
    age_blind: bool = False,
) -> MaintenanceReport:
    """Remove cache files older than *max_age_days* across every workspace under *home*.

    A workspace's session directories (:data:`SESSION_DIR_NAMES`) go with
    its cache: they are removed wherever the pass keeps no young cache file,
    a workspace holding them and no cache file at all included. Such a
    workspace loses its ``pycache/`` on every prune, by intent: with no cache
    file there is nothing to tell a workspace in use from an abandoned one,
    and bytecode is recompiled on the next import.

    ``age_blind=True`` drops the age check entirely -- every cache file goes
    regardless of mtime -- which is the engine behind
    ``otto cache clear --all``. ``dry_run=True`` reports exactly what would
    happen (including which directories would empty out and get `rmdir`'d)
    without touching the filesystem.

    A workspace directory is `rmdir`'d -- never `rmtree`'d -- once emptying
    it of cache files leaves nothing behind. The safety here is not a
    pre-check that predicts emptiness and only then calls `rmdir`: it is
    calling `rmdir` UNCONDITIONALLY (outside `dry_run`, and only for a
    workspace that actually had a cache file to act on) and trusting the
    OSError it raises on a non-empty directory. An `env/` virtualenv makes
    that call fail every time, so an env-bearing workspace always survives
    with its cache files gone and the directory intact. Swap that call for
    `shutil.rmtree` and this stops being true -- `rmtree` does not refuse a
    non-empty directory, it deletes it, env and all.

    A single file this process can't remove (permissions, or a directory
    sitting where a cache file's name is expected) is caught locally: it is
    never counted in `files_removed`/`bytes_freed`, and the walk moves on to
    the next workspace rather than aborting -- directory iteration order is
    arbitrary, so an error early in the walk must never silently skip every
    workspace after it.

    The records under *home*'s :data:`LAB_NAMES_DIRNAME` go by the same rule
    as a cache file: each one older than the cutoff (any one, ``age_blind``)
    is removed (:func:`_prune_records`); so are the rendered declared lists' under
    :data:`DECLARED_LISTS_DIRNAME`, aged over :data:`DECLARED_LISTS_MAX_AGE_SECONDS`
    or *max_age_days*, whichever is younger.
    """
    cutoff = time.time() - max_age_days * 86400
    report = MaintenanceReport()
    for dirname, dir_cutoff in (
        (LAB_NAMES_DIRNAME, cutoff),
        (
            DECLARED_LISTS_DIRNAME,
            max(cutoff, time.time() - DECLARED_LISTS_MAX_AGE_SECONDS),
        ),
    ):
        _prune_records(
            home / dirname, cutoff=dir_cutoff, dry_run=dry_run, age_blind=age_blind, report=report
        )
    for ws in _candidates(home):
        touched = False
        young_here = False
        removed_here: "set[Path]" = set()
        for f in (d / name for d in _cache_dirs(ws) for name in CACHE_FILE_NAMES):
            try:
                st = f.lstat()
            except OSError:
                continue
            touched = True
            if not (age_blind or st.st_mtime < cutoff):
                report.retained_young.append(ws)
                young_here = True
                continue
            if dry_run:
                report.files_removed.append(f)
                report.bytes_freed += st.st_size
                removed_here.add(f)
                continue
            try:
                f.unlink(missing_ok=True)
            except OSError:
                continue  # left in place; the rmdir attempt below will see it
            report.files_removed.append(f)
            report.bytes_freed += st.st_size
            removed_here.add(f)
        if not young_here:
            # The session directories go with the workspace's cache: with no
            # cache file at all, on every prune (see the docstring).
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
                removed_here.add(d)
        if not touched:
            continue  # nothing here for this pass to act on either way
        removed_here.update(_emptied_installs(ws, removed_here, dry_run=dry_run))
        if dry_run:
            emptied = all(entry in removed_here for entry in ws.iterdir())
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
