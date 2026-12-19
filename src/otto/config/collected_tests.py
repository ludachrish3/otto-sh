"""What each test file holds, per project, validated by one ``stat`` per path.

Each project's **table** is the payload of its own completion sub-cache,
``tests-<key>`` (:func:`otto.subcache.table_id` of the project's absolute
``root``), as ``{"root": <root>, "table": <the table>}``::

    {"schema_version": 6,
     "generated_at": 1727400000,
     "env":   {"python": "3.10.12", "prefix": "/path/to/venv",
               "pytest": "9.1.1", "otto": "0.16.1",
               "site_packages": {"<dir>": [mtime_ns, size]},
               "configs": {"<root>/pyproject.toml": [mtime_ns, size],
                           "<root>/pytest.ini": null, ...},
               "settings": [mtime_ns, size]},
     "dirs":  {"<abs dir>": [mtime_ns, size], ...},
     "deps":  {"<abs file a record's tests come from>": [mtime_ns, size] | null, ...},
     "files": {"<abs test file or conftest>": {
                  "stat": [mtime_ns, size] | null,
                  "tests": [[["TestTop0"], "test_x"], [[], "test_plain"], ...],
                  "markers": ["slow"],
                  "error": null | "SyntaxError: ...",
                  "deps": ["<abs path>", ...],
                  "collected_at": 1727400000}},
     "registered_markers": ["slow", "hw", "asyncio", ...],
     "own_markers": ["slow", "hw"]}

Only a pytest collection ever writes a record: otto reads no test file
itself. A **file record** says what one test file held the last time pytest
collected it: its tests as ``(classes, base name)`` pairs (parametrizations
collapsed), the markers applied in it, the error that stopped it being
collected, and when it was collected (``collected_at``, per record). The
``stat`` is the file's ``[mtime_ns, size]`` just before it was read. A
conftest is a record with no tests; only its stat matters. A ``null`` stat
means "watched, content not known": a conftest above a tests dir that does not
exist yet, or a file whose change was seen but not yet read (it classifies as
changed until it is).

A record also names its **dependencies**: the other files its tests were
defined in (a base class in another test module or a library, an imported
test function, a module whose flag decides a test). A file gains or loses
tests when one of them changes, with no change to its own stat, so ``deps``
holds each such file's stat once, and a record whose dependency moved is
changed.

``dirs`` holds every directory pytest entered under the tests dirs, each with
its stat from before pytest listed it. A directory whose stat moved has
gained or lost an entry, so a collection enters it again and pytest decides
what in it is a test file: otto applies no ``python_files`` rule of its own.
``env`` holds what decides collection for the whole project: the pytest config
files, the project's ``settings.toml``, the stat of the site-packages directory
pytest and otto are installed in (its mtime moves when any distribution is
installed or removed, the cheapest honest proxy for "the plugin set
changed"), and the python, pytest and otto versions. ``generated_at`` is when
a collection of the whole tree last built the table. The console-script shim
reads the same records without this module (``otto._shim_complete``), and
without a ``stat`` of anything they track: it checks only ``env``'s
interpreter, venv, installation and settings, and leaves the pytest configs
(the record's inputs, :func:`table_inputs`) and the :func:`classify` pass to
the refresher it queues once the table's check window lapses.

:func:`classify` validates a table with one ``stat`` per stored file and
directory (plus the few ``env`` paths) and no listing, and says which files
are fresh, changed, new or deleted, and which directories a collection must
enter again. Every record comes from one pytest collection path
(``otto.suite.run._run_pytest_session``), which merges what a session read
with :func:`updated_table`. A run collects what its tables cannot vouch
for, and ``otto.suite.run._refresh_tables`` does the same for a reader of
test names, running nothing: a cold table (none, another ``env``, or older
than the TTL) is seeded by a whole-tree collection, a warm one re-reads what
moved, and a table whose only news is deleted files drops their records
without a session. :func:`read_tables`
and :func:`write_tables` move tables in and out of their records, one record
per project, each read once and replaced atomically
(``otto.config.subcache_store.write_record``).

This module imports neither pytest nor the run module, so a completer can
read and validate a table: every collection is ``otto.suite.run``'s.
"""

import contextlib
import functools
import json
import os
import time
from collections.abc import Callable, Generator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeGuard

from . import corpus_snapshot
from .completion_cache import (
    CACHE_TTL_SECONDS,
    CONFTEST_FILENAME,
    ancestor_conftests,
)
from .project import pytest_config_paths, selectable_names
from .scope import TOML_SETTINGS_PATH

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from types import ModuleType

    from ..subcache import NamesView
    from .project import Project

RECORDS_SCHEMA_VERSION = 6
"""The per-project table's own schema. A table with any other version reads as absent.

1-3 were one whole-corpus entry per digest of the test tree; one may still
sit in the same namespace, under a digest rather than a path, until the next
write pruned it. 4 told a record pytest wrote from one
a static scan of the source wrote; only pytest writes records now. The
console-script shim mirrors this number (``otto._shim_complete.TABLE_SCHEMA``).
"""

_FRESH = "fresh"
_CHANGED = "changed"
_NEW = "new"
_DELETED = "deleted"
_ABSENT = "absent"
"""A watched path that did not exist and still does not: kept, never listed."""


@dataclass
class RecordedTest:
    """One test a file holds: the classes around it, outermost first, and its base name.

    The pair :func:`~otto.config.project.selectable_names` and ``otto test``'s
    name matching take. ``name`` never carries a parametrization id.
    """

    classes: list[str]
    name: str


@dataclass
class FileRecord:
    """What one test file (or conftest) held when it was last read."""

    stat: list[int] | None
    """``[mtime_ns, size]`` when it was read; ``None`` for "watched, not known" (see the module)."""
    tests: list[RecordedTest] = field(default_factory=list)
    """The tests it holds; always empty for a conftest."""
    markers: list[str] = field(default_factory=list)
    """Names of the markers applied in it, sorted."""
    error: str | None = None
    """Why it could not be read (``"SyntaxError: ..."``), kept until the file changes."""
    deps: list[str] = field(default_factory=list)
    """The other files its tests are defined in, sorted absolute paths; see the module."""
    collected_at: int = 0
    """When the content was read, in epoch seconds; ``0`` for never.

    Per record, not per table: a table is rewritten whenever any file is
    read, so only this can say how old one file's names are (a reader's TTL
    applies to it).
    """

    def to_json(self) -> dict[str, Any]:
        """Return the record as the cache file stores it."""
        return {
            "stat": self.stat,
            "tests": [[list(t.classes), t.name] for t in self.tests],
            "markers": list(self.markers),
            "error": self.error,
            "deps": list(self.deps),
            "collected_at": self.collected_at,
        }


@dataclass
class ProjectTable:
    """One project's table: its file records, its directory stats and its ``env``."""

    root: Path
    env: dict[str, Any]
    """What decides collection for the whole project; see :func:`current_env`."""
    dirs: dict[str, list[int] | None]
    """Every directory the tests-dir walk entered, by absolute path.

    ``None`` is a tests dir that is missing: its appearance is seen by its stat.
    """
    files: dict[str, FileRecord]
    """Every test file and conftest, by absolute path."""
    deps: dict[str, list[int] | None] = field(default_factory=dict)
    """Every file some record depends on, with its stat before the read that found it.

    ``None`` is a dependency first seen by the last collection: its stat
    from before that read is not known, so its holders stay changed until
    the next collection stamps it."""
    registered_markers: list[str] = field(default_factory=list)
    """Every marker pytest registered (``config.getini("markers")``) when it last collected."""
    own_markers: list[str] = field(default_factory=list)
    """The :attr:`registered_markers` the project registered itself, from a file under its root.

    Its pytest config file, a conftest, a plugin or library of its own
    (:func:`otto.suite.run.own_markers`). The rest are pytest's and its
    plugins'. Kept and replaced with :attr:`registered_markers`."""
    generated_at: int = 0
    """When a collection of the whole tree last built the table, in epoch seconds.

    A collection of only some files keeps it: the table's TTL bounds how long
    ago pytest last looked at everything, which is what catches what no stat
    follows (tests generated from a data file)."""

    @property
    def names(self) -> list[str]:
        """Every name a recorded test answers to (``selectable_names``), as last recorded, sorted.

        Every record counts as pytest last read it: a file edited or deleted
        since offers what it held until a collection reads it again. What a
        TAB offers, and what a did-you-mean suggests from; a run never
        trusts it for a file it cannot vouch for (``classify``). The
        console-script shim offers the same (``otto._shim_complete.table_view``).
        """
        found: set[str] = set()
        for record in self.files.values():
            for test in record.tests:
                found.update(selectable_names(test.classes, test.name))
        return sorted(found)

    @property
    def markers(self) -> list[str]:
        """Every marker pytest registered at the last whole-tree collection, and each one applied.

        Sorted; every record counts, as for :attr:`names`.
        """
        found = set(self.registered_markers)
        for record in self.files.values():
            found.update(record.markers)
        return sorted(found)

    @property
    def project_markers(self) -> list[str]:
        """The markers that are the project's own, sorted.

        The ones it registered itself (:attr:`own_markers`) and the ones its
        tests apply that nothing registered. Every record counts, as for
        :attr:`names`.
        """
        found = set(self.own_markers)
        registered = set(self.registered_markers)
        for record in self.files.values():
            found.update(m for m in record.markers if m not in registered)
        return sorted(found)

    @property
    def shared_markers(self) -> list[str]:
        """The markers pytest and its plugins registered, not the project: sorted."""
        own = set(self.own_markers)
        return [m for m in self.registered_markers if m not in own]

    def to_json(self) -> dict[str, Any]:
        """Return the table as the cache file stores it."""
        return {
            "schema_version": RECORDS_SCHEMA_VERSION,
            "generated_at": self.generated_at,
            "env": self.env,
            "dirs": dict(self.dirs),
            "deps": dict(self.deps),
            "files": {key: record.to_json() for key, record in self.files.items()},
            "registered_markers": list(self.registered_markers),
            "own_markers": list(self.own_markers),
        }


_STAT_FIELDS = 2
"""A stored stat is ``[mtime_ns, size]``; a stored test is ``[classes, name]``."""


def _is_stat(value: object) -> bool:
    return value is None or (
        isinstance(value, list)
        and len(value) == _STAT_FIELDS
        and all(isinstance(v, int) for v in value)
    )


def _is_str_list(value: object) -> TypeGuard[list[str]]:
    """Report whether *value* is a list of str: :func:`otto.subcache.valid_str_list`."""
    from ..subcache import valid_str_list

    return valid_str_list(value)


def _record_from_json(raw: object) -> FileRecord | None:
    """Parse one stored record, or ``None`` when any part of it is malformed."""
    if not isinstance(raw, dict) or not _is_stat(raw.get("stat")):
        return None
    tests, markers, error = (raw.get(k) for k in ("tests", "markers", "error"))
    if not isinstance(tests, list):
        return None
    if not _is_str_list(markers) or not (error is None or isinstance(error, str)):
        return None
    collected_at, deps = raw.get("collected_at"), raw.get("deps")
    if not isinstance(collected_at, int) or not _is_str_list(deps):
        return None
    parsed: list[RecordedTest] = []
    for pair in tests:
        if not (isinstance(pair, list) and len(pair) == _STAT_FIELDS):
            return None
        classes, name = pair
        if not _is_str_list(classes) or not isinstance(name, str):
            return None
        parsed.append(RecordedTest(classes=list(classes), name=name))
    return FileRecord(
        stat=raw["stat"],
        tests=parsed,
        markers=list(markers),
        error=error,
        deps=list(deps),
        collected_at=collected_at,
    )


def table_from_json(root: Path, raw: object) -> ProjectTable | None:
    """Parse one stored table, or ``None`` for another schema or anything malformed.

    ``None`` is "no table": the caller treats the project as never collected.
    """
    if not isinstance(raw, dict) or raw.get("schema_version") != RECORDS_SCHEMA_VERSION:
        return None
    env, dirs, files, deps = (raw.get(k) for k in ("env", "dirs", "files", "deps"))
    generated_at, registered = raw.get("generated_at"), raw.get("registered_markers")
    own = raw.get("own_markers")
    if not (
        isinstance(env, dict)
        and isinstance(dirs, dict)
        and isinstance(files, dict)
        and isinstance(deps, dict)
    ):
        return None
    if not isinstance(generated_at, int) or not _is_str_list(registered):
        return None
    if not _is_str_list(own):
        return None
    if not all(
        isinstance(k, str) and _is_stat(v) for part in (dirs, deps) for k, v in part.items()
    ):
        return None
    records: dict[str, FileRecord] = {}
    for key, value in files.items():
        record = _record_from_json(value)
        if not isinstance(key, str) or record is None:
            return None
        records[key] = record
    return ProjectTable(
        root=root,
        env=env,
        dirs=dict(dirs),
        files=records,
        deps=dict(deps),
        registered_markers=list(registered),
        own_markers=list(own),
        generated_at=generated_at,
    )


# --- the table records -------------------------------------------------------


def read_tables(
    projects: "Iterable[Project]", *, home: Path | None = None
) -> dict[str, ProjectTable]:
    """Every project's stored table, keyed by ``str(root)``, each from its own record.

    A project's table is the sub-cache ``tests-<key>`` (:func:`otto.subcache.table_id`),
    its payload ``{"root", "table"}``. A project with no table, a table from
    another schema or a malformed one is simply absent from the result. *home*
    is the workspace home (:func:`otto.config.home.workspace_home`) when the
    caller has it: looking it up resolves every project root.
    """
    from ..subcache import read_record, record_path, table_id
    from .completion_cache import subcache_dir

    directory = subcache_dir(home)
    tables: dict[str, ProjectTable] = {}
    if directory is None:
        return tables
    for project in projects:
        key = str(project.root)
        record = read_record(record_path(str(directory), table_id(key)))
        raw = None if record is None else record.payload.get("table")
        table = table_from_json(project.root, raw)
        if table is not None:
            tables[key] = table
    return tables


def read_table(project: "Project") -> ProjectTable | None:
    """*project*'s stored table, or ``None``; see :func:`read_tables`."""
    return read_tables([project]).get(str(project.root))


def table_inputs(table: ProjectTable) -> "list[list[Any]]":
    """Return the inputs a table's record stores in its sidecar: each pytest config's stat triple.

    As the collection that wrote the table saw them (its ``env``'s
    ``configs``, an absent file ``[path, None, None]``), so the refresher's
    input check (:func:`otto.subcache.moved_input`) finds a config edited,
    added or removed at the table's next check window. A TAB does not stat
    them: it checks only the interpreter, the venv, the installation and the
    settings (``otto._shim_complete._env_moved``).
    """
    return [
        [path, *(pair if pair is not None else (None, None))]
        for path, pair in table.env["configs"].items()
    ]


def unpublishable(table: ProjectTable) -> str | None:
    """Return why *table* must not be stored, or ``None``: it offers no test, and a file errored.

    A collection whose test modules all failed to import (a library not on
    the path, a syntax error) records each file's error and no test. Stored,
    that table would answer every TAB with nothing until a file changed; not
    stored, the previous table keeps answering, and the refresher's build
    records the first error as its failure
    (:func:`otto.config.subcache_builders.build_table_by_id`).
    A project with no tests and no error is stored: that empty answer is true.
    """
    if table.names:
        return None
    errors = [(path, record.error) for path, record in table.files.items() if record.error]
    if not errors:
        return None
    path, error = errors[0]
    more = f" (and {len(errors) - 1} more)" if len(errors) > 1 else ""
    return f"no test collected: {path}: {error}{more}"


def write_tables(tables: list[ProjectTable], *, home: Path | None = None) -> None:
    """Store each of *tables* as its project's ``tests-<key>`` record, built and checked now.

    The one writer of a table record (an ``otto test`` run, a listing, the
    refresher's table build): every writer classified the whole table first,
    so the write is also its check. Another project's table is another
    record, never touched. A table :func:`unpublishable` refuses is not
    written: the record on disk stays. *home* as for :func:`read_tables`.
    """
    from ..subcache import table_id
    from .completion_cache import subcache_dir, workspace_cache_home
    from .subcache_store import write_record

    directory = subcache_dir(workspace_cache_home(home))
    if directory is None or not tables:
        return
    now = time.time()
    for table in tables:
        if unpublishable(table) is not None:
            continue
        root = str(table.root)
        write_record(
            directory,
            table_id(root),
            {"root": root, "table": table.to_json()},
            inputs=table_inputs(table),
            ttl_seconds=CACHE_TTL_SECONDS,
            build_seconds=0.0,
            reason=None,
            previous=None,
            now=now,
        )


# --- env ---------------------------------------------------------------------


@dataclass(frozen=True)
class Installation:
    """The interpreter half of ``env``: versions and where pytest and otto are installed."""

    python: str
    prefix: str
    """``sys.prefix``: the venv. Worktree venvs share one Python and one ``OTTO_HOME``."""
    pytest: str | None
    otto: str | None
    site_packages: list[str]
    """The directories holding pytest's and otto's distributions, deduplicated."""


@functools.lru_cache(maxsize=1)
def _installation() -> Installation:
    """Read once per process: two distribution lookups, no import of either package."""
    import sys
    from importlib import metadata

    versions: dict[str, str | None] = {}
    dirs: list[str] = []
    for dist_name in ("pytest", "otto-sh"):
        try:
            dist = metadata.distribution(dist_name)
            version = dist.version
        except (metadata.PackageNotFoundError, OSError):
            versions[dist_name] = None
            continue
        versions[dist_name] = version
        site = str(dist.locate_file(""))
        if site not in dirs:
            dirs.append(site)
    major, minor, micro = sys.version_info[:3]
    return Installation(
        python=f"{major}.{minor}.{micro}",
        prefix=sys.prefix,
        pytest=versions["pytest"],
        otto=versions["otto-sh"],
        site_packages=dirs,
    )


def _stat_pair(path: Path) -> list[int] | None:
    st = corpus_snapshot.stat(path)
    return None if st is None else [st.st_mtime_ns, st.st_size]


def current_env(project: "Project") -> dict[str, Any]:
    """*project*'s ``env`` as it is now: one ``stat`` per path in it, JSON-shaped.

    A table whose stored ``env`` differs is wholly stale: a config, the
    settings, the installed distributions or a version moved.
    """
    install = _installation()
    configs = pytest_config_paths(project.root)
    return {
        "python": install.python,
        "prefix": install.prefix,
        "pytest": install.pytest,
        "otto": install.otto,
        "site_packages": {str(site): _stat_pair(site) for site in site_packages_dirs()},
        "configs": {str(path): _stat_pair(path) for path in configs},
        "settings": _stat_pair(project.root / TOML_SETTINGS_PATH),
    }


# --- classify ------------------------------------------------------------------


@dataclass
class Classification:
    """What :func:`classify` found: each file's state, and the stats it saw.

    The four lists hold absolute paths, sorted, and cover conftests as well as
    test files. A conftest that changed, appeared or went away makes every
    file under its directory ``changed`` too, since pytest's conftest scope is
    its directory and below.
    """

    fresh: list[Path]
    """Stored records whose file and dependencies have the stats the record was taken at."""
    changed: list[Path]
    """Stored records whose file or a dependency moved, or that sit under a changed conftest."""
    new: list[Path]
    """Conftests with no record: one a tests dir or a directory above it gained, or one
    that appeared in a directory whose stat moved."""
    deleted: list[Path]
    """Stored records whose file is gone."""
    whole_tree: bool
    """The table vouches for nothing: none, its ``env`` differs, or it is older than the TTL.

    Nothing is fresh, and only a collection of the whole tree can bring the
    table back."""
    env: dict[str, Any]
    """The ``env`` as it is now."""
    stats: dict[str, list[int] | None]
    """The stat each file path above had here, and each watched conftest's."""
    dirs: dict[str, list[int] | None]
    """The directory table as it is now: every stored directory still there, and the tests dirs."""
    deps: dict[str, list[int] | None] = field(default_factory=dict)
    """The stat each stored dependency had here; one that is also a file is stat'ed once."""
    candidate_dirs: list[Path] = field(default_factory=list)
    """Directories a collection must enter and take in full, sorted.

    Each directory whose stat moved (an entry appeared or went away), and
    every directory at or under a conftest that changed, appeared or went
    away. In full means: every file pytest collects there, and every
    subdirectory the table does not know yet, with all it holds; which files
    are test files is pytest's decision. Empty with :attr:`whole_tree`."""

    @property
    def is_current(self) -> bool:
        """Whether the table describes the tree as it is: nothing to collect."""
        return not (
            self.whole_tree or self.changed or self.new or self.deleted or self.candidate_dirs
        )


def _watched_conftests(project: "Project") -> set[str]:
    """Return each conftest pytest loads before listing anything: the tests dirs' own, and above.

    Watched whether or not they exist: creating one is seen by its own stat.
    """
    watched: set[str] = set()
    for test_dir in project.tests:
        watched.add(str(test_dir / CONFTEST_FILENAME))
        watched.update(str(p) for p in ancestor_conftests(test_dir, project.root))
    return watched


def _stored_status(
    stored: dict[str, FileRecord], stats: dict[str, list[int] | None], watchers: set[str]
) -> dict[str, str]:
    """Each stored record's state from its stat alone."""
    status: dict[str, str] = {}
    for key, record in stored.items():
        now = stats[key]
        if now == record.stat:
            status[key] = _FRESH if now is not None else _ABSENT if key in watchers else _DELETED
        elif now is None:
            status[key] = _DELETED
        else:
            status[key] = _CHANGED
    return status


def _under(key: str, root: str) -> bool:
    """Whether path *key* is *root* or below it (string paths, no ``stat``)."""
    return key == root or key.startswith(root.rstrip(os.sep) + os.sep)


def _invalidate_under_conftests(status: dict[str, str]) -> list[str]:
    """Mark ``changed`` every fresh record under a conftest that changed, appeared or went away.

    Return those conftests' directories.
    """
    roots = sorted(
        str(Path(key).parent)
        for key, state in status.items()
        if Path(key).name == CONFTEST_FILENAME and state in (_CHANGED, _NEW, _DELETED)
    )
    for key, state in status.items():
        if state == _FRESH and any(_under(key, root) and key != root for root in roots):
            status[key] = _CHANGED
    return roots


def _invalidate_dependents(
    stored: dict[str, FileRecord],
    status: dict[str, str],
    stored_deps: dict[str, list[int] | None],
    dep_stats: dict[str, list[int] | None],
) -> None:
    """Mark fresh every record changed whose dependency moved, went away, or was never stamped."""
    moved = {k for k, before in stored_deps.items() if before is None or dep_stats[k] != before}
    if not moved:
        return
    for key, record in stored.items():
        if status[key] == _FRESH and not moved.isdisjoint(record.deps):
            status[key] = _CHANGED


def _expired(table: ProjectTable) -> bool:
    """Whether the whole tree was last collected longer ago than the cache's TTL."""
    return time.time() - table.generated_at > CACHE_TTL_SECONDS


def classify(project: "Project", table: ProjectTable | None) -> Classification:
    """Say which of *project*'s test files *table* still describes, and which it does not.

    One ``stat`` per stored file, directory and dependency, per watched
    conftest and per ``env`` path, and no listing: a file whose stat matches
    its record is fresh, one whose stat moved is changed, one that is gone is
    deleted. A directory whose stat moved gained or lost an entry, so it is a
    candidate directory (:attr:`Classification.candidate_dirs`) for the next
    collection, and a conftest it gained is new (one more ``stat`` per moved
    directory). A conftest that changed, appeared or went away marks
    everything under its directory changed, and makes each directory there a
    candidate.

    With no table, an ``env`` that moved (a pytest config, the settings, the
    installed distributions, a version), or a table whose whole tree was last
    collected longer ago than the TTL, the table vouches for nothing:
    :attr:`Classification.whole_tree` is set and every stored file still there
    is changed.

    An edit that keeps both mtime and size is invisible, and so are tests
    generated from a non-Python data file, an environment variable or a
    plain value imported from another module. So the table is a hint, for
    completion: a completer can offer a stale name until the file is next
    collected, or the TTL sends the tree to a whole collection. A run never
    lets it narrow what pytest collects (``otto.suite.run._decide``, #592).
    """
    env = current_env(project)
    whole_tree = table is None or table.env != env or _expired(table)
    stored_files = table.files if table is not None else {}
    stored_dirs = table.dirs if table is not None else {}
    watched = _watched_conftests(project)
    test_dirs = {str(t) for t in project.tests}

    stats = {key: _stat_pair(Path(key)) for key in stored_files}
    status = _stored_status(stored_files, stats, watched)
    for key in sorted(watched - set(stored_files)):
        stats[key] = _stat_pair(Path(key))
        status[key] = _NEW if stats[key] is not None else _ABSENT
    dir_stats = {key: _stat_pair(Path(key)) for key in stored_dirs}
    for key in sorted(test_dirs - set(stored_dirs)):
        dir_stats[key] = _stat_pair(Path(key))

    moved: list[str] = []
    if not whole_tree:
        for key, before in stored_dirs.items():
            now = dir_stats[key]
            if now is None or now == before:
                continue
            moved.append(key)
            conftest = str(Path(key) / CONFTEST_FILENAME)
            if conftest not in stats:
                stats[conftest] = _stat_pair(Path(conftest))
                if stats[conftest] is not None:
                    status[conftest] = _NEW

    stored_deps = table.deps if table is not None else {}
    dep_stats = {k: stats[k] if k in stats else _stat_pair(Path(k)) for k in stored_deps}
    _invalidate_dependents(stored_files, status, stored_deps, dep_stats)

    dirs = {k: v for k, v in dir_stats.items() if v is not None or k in test_dirs}
    candidate_dirs: set[str] = set()
    if whole_tree:
        for key, state in status.items():
            if state == _FRESH:
                status[key] = _CHANGED
    else:
        roots = _invalidate_under_conftests(status)
        candidate_dirs.update(moved)
        candidate_dirs.update(
            key for key in dirs if dirs[key] is not None and any(_under(key, r) for r in roots)
        )
        # A conftest's own directory, even one the table does not hold (its
        # listing never completed while that conftest was broken).
        candidate_dirs.update(r for r in roots if any(_under(r, t) for t in test_dirs))

    def listed(state: str) -> list[Path]:
        return sorted(Path(k) for k, s in status.items() if s == state)

    return Classification(
        fresh=listed(_FRESH),
        changed=listed(_CHANGED),
        new=listed(_NEW),
        deleted=listed(_DELETED),
        whole_tree=whole_tree,
        env=env,
        stats=stats,
        dirs=dirs,
        deps=dep_stats,
        candidate_dirs=sorted(Path(k) for k in candidate_dirs),
    )


# --- writers -------------------------------------------------------------------


_STDLIB = str(Path(os.__file__).parent) + os.sep
"""The standard library's directory (``os`` is always loaded, so this reads no file)."""


def tracked_dependency(path: str) -> bool:
    """Whether a dependency file gets its own stat: every module ``env`` cannot see move.

    ``env`` stats the site-packages directories, so an installed distribution
    (anything under ``site-packages`` or ``dist-packages``) is covered, and it
    names the interpreter, so the standard library is too. Everything else is
    tracked: the project's own files, its libs, an editable install's source, a
    ``PYTHONPATH`` directory.
    """
    parts = Path(path).parts
    if any(part in parts for part in _SITE_PARTS):
        return False
    return not path.startswith(_STDLIB)


def site_packages_dirs() -> list[Path]:
    """Return the site-packages directories whose stats stand for every installed distribution.

    The directories holding pytest's and otto's distributions (read once per
    process, :func:`_installation`): an install, upgrade or removal there
    moves the directory's mtime, so its one stat covers every file
    :func:`tracked_dependency` leaves untracked under it. A test table's
    ``env`` (:func:`current_env`) and the ``registered`` completion
    sub-cache's inputs both stat these.
    """
    return [Path(site) for site in _installation().site_packages]


_SITE_PARTS = ("site-packages", "dist-packages")
"""The directory names :func:`tracked_dependency` leaves to their directory's stat."""


def loaded_site_dirs(modules: "Mapping[str, ModuleType]") -> list[Path]:
    """Return each site directory one of *modules* was loaded from, sorted, once.

    The other half of :func:`tracked_dependency`'s rule: a module under a
    ``site-packages`` or ``dist-packages`` directory gets no stat of its own,
    so the directory it came from must be statted, whichever site it is (a
    user site, a system site a venv sees), not only the ones holding pytest
    and otto (:func:`site_packages_dirs`).
    """
    dirs: set[Path] = set()
    for module in list(modules.values()):
        file = _own_attribute(module, "__file__")
        if not isinstance(file, str) or not Path(file).is_absolute():
            continue
        parts = Path(file).parts
        for index, part in enumerate(parts):
            if part in _SITE_PARTS:
                dirs.add(Path(*parts[: index + 1]))
                break
    return sorted(dirs)


def loaded_module_files(modules: "Mapping[str, ModuleType]") -> list[Path]:
    """Return the file of each of *modules* that :func:`tracked_dependency` tracks, sorted, once.

    The files a stat can see move: outside the standard library and every
    ``site-packages`` / ``dist-packages`` directory (those are covered by the
    interpreter's version and the directories' own stats). A module loaded
    from a ``.pyc`` alone is named by its ``.pyc``; a built-in, frozen or
    namespace module (no ``__file__``) by nothing. The completion sub-caches'
    "what code was loaded" inputs: ``builtin``'s (otto's own modules, in an
    editable install) and ``registered``'s (what the init modules loaded).
    """
    files: set[str] = set()
    for module in list(modules.values()):
        file = _own_attribute(module, "__file__")
        if isinstance(file, str) and Path(file).is_absolute() and tracked_dependency(file):
            files.add(file)
    return [Path(file) for file in sorted(files)]


def loaded_package_dirs(modules: "Mapping[str, ModuleType]") -> list[Path]:
    """Return the directory of each of *modules* that is a package, by the same rule, sorted, once.

    Each ``__path__`` entry :func:`tracked_dependency` tracks, namespace
    packages' included: where a module that appears in the package would be
    found. A directory's mtime moves when an entry is created, removed or
    renamed, so its stat sees a new module that no loaded file names (an
    init package that imports every module it finds in itself). The sibling
    of :func:`loaded_module_files`, which names the files already loaded.
    """
    dirs = {
        entry
        for module in list(modules.values())
        for entry in _package_path(module)
        if isinstance(entry, str) and Path(entry).is_absolute() and tracked_dependency(entry)
    }
    return [Path(entry) for entry in sorted(dirs)]


def _own_attribute(module: Any, name: str) -> Any:
    """Return *name* from *module*'s own namespace, else ``None``; never runs its code.

    ``getattr`` would call a module-level ``__getattr__`` (PEP 562) for an
    attribute the module lacks, which is the module's own code and may raise
    anything; ``sys.modules`` may also hold objects that are no module at all.
    """
    try:
        return vars(module).get(name)
    except TypeError:  # no __dict__
        return None


def _package_path(module: "ModuleType") -> list[Any]:
    """Return *module*'s ``__path__`` entries: none for a plain module or one that will not list."""
    path = _own_attribute(module, "__path__")
    if path is None:
        return []
    try:
        return list(path)
    except Exception:  # noqa: BLE001 - a module's __path__ is its own code; one that raises names nothing
        return []


def _missing_dependencies(
    records: dict[str, FileRecord], classification: Classification
) -> set[str]:
    """Return the tracked dependencies *records* name that have no file.

    A sourceless ``.pyc`` library names a source path that is not there. Kept,
    it would read as deleted on every run and re-collect its holders each
    time, and no edit could ever be seen through it. ``classify`` already
    stat'ed every stored dependency and every file; only one first seen now
    costs a ``stat``, once.
    """
    missing: set[str] = set()
    for dep in {d for record in records.values() for d in record.deps}:
        if not tracked_dependency(dep):
            continue
        if dep in classification.deps:
            stat = classification.deps[dep]
        elif dep in classification.stats:
            stat = classification.stats[dep]
        else:
            stat = _stat_pair(Path(dep))
        if stat is None:
            missing.add(dep)
    return missing


def _merged_dirs(
    project: "Project",
    stored: ProjectTable | None,
    classification: Classification,
    listed: dict[str, list[int] | None] | None,
    *,
    whole_tree: bool,
) -> dict[str, list[int] | None]:
    """Return the directory table after a collection that listed *listed*; see updated_table."""
    dirs = dict(classification.dirs)
    before = stored.dirs if stored is not None else {}
    if listed is None:
        # Nothing says a candidate was listed: each stays one.
        for key in map(str, classification.candidate_dirs):
            dirs[key] = before.get(key)
        return dirs
    test_dirs = {str(t) for t in project.tests}
    meant = set(dirs) if whole_tree else {str(d) for d in classification.candidate_dirs}
    for key in meant - set(listed) - test_dirs:
        # Meant to be listed, and pytest did not go there: it is not a test directory now.
        dirs.pop(key, None)
    for key, stat in listed.items():
        if stat is not None:
            dirs[key] = stat
        elif key in before:
            dirs[key] = before[key]
        elif key in test_dirs:
            dirs[key] = None
        else:
            dirs.pop(key, None)
    return dirs


def updated_table(
    project: "Project",
    stored: ProjectTable | None,
    classification: Classification,
    records: dict[str, FileRecord],
    *,
    registered_markers: list[str] | None = None,
    own_markers: list[str] | None = None,
    whole_tree: bool = False,
    dirs: dict[str, list[int] | None] | None = None,
    dep_stats: dict[str, list[int] | None] | None = None,
) -> ProjectTable:
    """Merge a collection's *records* into *stored*, per *classification*.

    *records* maps an absolute file path to what was read from it. A record
    given with a stat keeps it (the reader took it just before reading); one
    given with ``None`` is stamped with the stat :func:`classify` saw, which
    also precedes the read. Either way an edit made while the file was read
    leaves the record stale, never falsely fresh. A record with no
    ``collected_at`` is dated now. Pass a record, empty or not, for every
    file the collection considered. Then, per file:

    - a record given: stored as given;
    - fresh: the stored record is kept;
    - deleted: dropped (a watched conftest stays watched);
    - a conftest that is changed or new: re-stamped with its stat;
    - any other changed or new file: kept or added with a ``None`` stat (and
      its old ``collected_at``), so the next :func:`classify` still says
      changed. A changed conftest whose subtree was not read therefore cannot
      leave that subtree looking fresh.

    A record that says what the stored one says is the stored one, date
    included: a collection that learned nothing leaves the table equal to
    *stored*, and its caller writes nothing.

    A record's ``deps`` are kept unless ``env`` already covers them (an
    installed distribution, the standard library) or they have no file (a
    sourceless ``.pyc``), and each is stamped with
    the stat *classification* saw before the read, or ``None`` when it is
    first seen now (see :attr:`ProjectTable.deps`). *dep_stats* overrides
    that stat for the dependencies it names: a library the process imported
    before this collection, stamped with the stat it was imported at, so
    an edit the process cannot see leaves its holders stale.

    *dirs* maps each directory the collection set out to list in full to the
    stat it had before pytest listed it, or ``None`` when that listing did
    not complete (a conftest at or under it failed): such a directory keeps
    the stat the table had, so the next collection lists it again. A
    directory the collection meant to list (a candidate directory, or any
    directory of a *whole_tree* collection) that is not in *dirs* is one
    pytest no longer enters, and leaves the table. With *dirs* ``None`` (no
    report), a candidate directory keeps the stat the table had, so it stays
    a candidate.

    *whole_tree* says the collection covered the whole tree (so does a
    whole-tree *classification*): the table is dated now
    (:attr:`ProjectTable.generated_at`). *registered_markers* replaces the
    stored list when given, and *own_markers* the stored
    :attr:`ProjectTable.own_markers` with it; otherwise both stored lists
    are kept unless the ``env`` moved.
    """
    whole_tree = whole_tree or classification.whole_tree
    status: dict[str, str] = {}
    for state, paths in (
        (_FRESH, classification.fresh),
        (_CHANGED, classification.changed),
        (_NEW, classification.new),
        (_DELETED, classification.deleted),
    ):
        status.update((str(p), state) for p in paths)
    now = int(time.time())
    missing = _missing_dependencies(records, classification)

    def taken(record: FileRecord, stat: list[int] | None, key: str) -> FileRecord:
        own = record.stat if record.stat is not None else stat
        deps = sorted(
            {d for d in record.deps if d != key and d not in missing and tracked_dependency(d)}
        )
        return replace(record, stat=own, deps=deps, collected_at=record.collected_at or now)

    stored_files = stored.files if stored is not None else {}
    files: dict[str, FileRecord] = {}
    for key, state in status.items():
        stat = classification.stats.get(key)
        if key in records:
            # What this collection read wins over what classify saw before it:
            # a file gone then, back by the time pytest read it, keeps this
            # record (stamped with the stat taken just before that read).
            files[key] = taken(records[key], stat, key)
        elif state == _DELETED:
            continue
        elif state == _FRESH:
            files[key] = stored_files[key]
        elif Path(key).name == CONFTEST_FILENAME:
            files[key] = FileRecord(stat=stat, collected_at=now)
        else:
            before = stored_files.get(key)
            files[key] = replace(before, stat=None) if before else FileRecord(None)
    for key in sorted(set(records) - set(files) - set(status)):
        files[key] = taken(records[key], _stat_pair(Path(key)), key)
    for key in sorted(_watched_conftests(project) - set(files)):
        seen = key in classification.stats
        stat = classification.stats[key] if seen else _stat_pair(Path(key))
        files[key] = FileRecord(stat=stat, collected_at=now)
    for key, record in files.items():
        before = stored_files.get(key)
        if before is not None and replace(record, collected_at=before.collected_at) == before:
            files[key] = before  # read again and found as it was: it keeps its date
    if registered_markers is None:
        stale = stored is None or classification.whole_tree
        registered_markers = [] if stale or stored is None else list(stored.registered_markers)
        own_markers = [] if stale or stored is None else list(stored.own_markers)
    deps: dict[str, list[int] | None] = {}
    for dep in sorted({d for record in files.values() for d in record.deps}):
        # The stat from before this collection's read: classify's, which
        # stat'ed every stored dependency and every file. A dependency first
        # seen now has none, and its holders stay changed until it has one.
        if dep_stats is not None and dep in dep_stats:
            deps[dep] = dep_stats[dep]
        elif dep in classification.deps:
            deps[dep] = classification.deps[dep]
        else:
            deps[dep] = classification.stats.get(dep)
    merged = _merged_dirs(project, stored, classification, dirs, whole_tree=whole_tree)
    table = ProjectTable(
        root=project.root,
        env=classification.env,
        dirs=dict(sorted(merged.items())),
        files=dict(sorted(files.items())),
        deps=deps,
        registered_markers=sorted(registered_markers),
        own_markers=sorted(own_markers or ()),
        generated_at=now if whole_tree else (stored.generated_at if stored is not None else 0),
    )
    if (
        stored is not None
        and not _expired(stored)
        and replace(table, generated_at=stored.generated_at) == stored
    ):
        # Collected whole and found as it was: it keeps its date, as a file
        # does, so a run (every one collects its whole tree) that learns
        # nothing new writes nothing. Past the TTL the date moves on.
        return stored
    return table


# --- what completion offers -----------------------------------------------------


@dataclass
class CompletionView:
    """What a completer offers for test names and markers, across projects."""

    names: list[str]
    """Every selectable name, sorted, each once."""
    markers: list[str]
    """Every marker name, sorted, each once."""


def projects_at_roots(
    projects: "Sequence[Project]", roots: "Iterable[str] | None"
) -> "list[Project]":
    """Return the *projects* whose root is one of *roots*, in order; every one when ``None``.

    THE choice of the projects the live collect child (:func:`live_collect_main`)
    collects, by the ``str`` root a project's table is keyed by.
    """
    if roots is None:
        return list(projects)
    wanted = set(roots)
    return [project for project in projects if str(project.root) in wanted]


def completion_view(
    names: "NamesView | None", *, roots: "Sequence[str] | None" = None
) -> CompletionView:
    """Test names and markers for a TAB, answered as the console-script shim answers one.

    With *names* (the completion fast path's view of the sub-caches), each
    root's table is read from its record by the shim's own reader
    (:func:`otto._shim_complete.table_view`): nothing a table tracks is
    stat'ed, and a table that is absent, of another schema or written by
    another interpreter or venv offers nothing and is noted
    missing on the view, which the entry queues for the refresher after the
    answer. The bounded first build happened before the answer, when the
    TAB's words were read (``otto.cli.main._cached_names_payload``).

    With no view installed (the full path) the tables are read the same way,
    from a view of this workspace's sub-caches (:func:`otto.subcache.open_view`); nothing
    is built or queued.
    With the cache off there are no tables to read: the names and markers come
    from a live collection instead
    (:func:`otto.config.completion_cache.run_live_collect_child`), and a
    collection that fails offers nothing.

    With *roots* (the roots of the projects taking part), only those
    projects' tables are read, or collected live; with ``None``, every
    project's (:func:`otto._shim_complete.every_root`). With *roots* empty no
    project takes part, so no table could answer: nothing is read or collected.
    """
    if roots is not None and not roots:
        return CompletionView(names=[], markers=[])
    if names is None:
        from ..subcache import locate_workspace_dir, open_view

        names = open_view(locate_workspace_dir(os.environ), os.environ, time.time())
        if names is None:
            from .completion_cache import run_live_collect_child

            live = run_live_collect_child(roots)
            return CompletionView(names=[], markers=[]) if live is None else CompletionView(**live)
    from .._shim_complete import Handover, every_root, table_view

    if roots is None:
        try:
            roots = every_root(names)
        except Handover:
            roots = ()
    tests = table_view(names, list(roots))
    return CompletionView(names=tests.names, markers=tests.markers)


def _view_of(tables: "Iterable[ProjectTable | None]") -> CompletionView:
    """Return what *tables* offer together: every name and marker, sorted, each once."""
    names: set[str] = set()
    markers: set[str] = set()
    for table in tables:
        if table is not None:
            names.update(table.names)
            markers.update(table.markers)
    return CompletionView(names=sorted(names), markers=sorted(markers))


# --- the collect child -------------------------------------------------------------


@contextlib.contextmanager
def _deadline(seconds: float, on_expiry: Callable[[], None]) -> "Generator[None, None, None]":
    """Call *on_expiry* from ``SIGALRM`` if the body is still running after *seconds*.

    A timer already armed (an outer caller's) is put back afterwards with
    what it had left. Off the main thread, or with no ``SIGALRM``, the body
    runs unbounded.
    """
    import signal

    alarm = getattr(signal, "SIGALRM", None)
    try:
        previous = signal.signal(alarm, lambda _signum, _frame: on_expiry()) if alarm else None
    except ValueError:  # not the main thread
        previous, alarm = None, None
    if alarm is None:
        yield
        return
    started = time.monotonic()
    outer = signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(alarm, previous)
        if outer[0]:
            left = max(outer[0] - (time.monotonic() - started), 0.001)
            signal.setitimer(signal.ITIMER_REAL, left, outer[1])


@dataclass
class _Collected:
    """What one collection inside the cap brought back."""

    tables: "list[ProjectTable | None]"
    """Each project's table, in project order; ``None`` for one that could not be collected."""
    failed: list[str]
    """The names of the projects whose table is ``None``."""


def _collect_within_cap(
    load_projects: "Callable[[], list[Project]]",
    refresh: "Callable[[list[Project]], list[ProjectTable | None]]",
    on_expiry: Callable[[], None],
) -> _Collected:
    """Load the projects and refresh their tables, *on_expiry* called past the collect cap.

    The core of both collect-child modes: the deadline
    (:data:`~otto.config.completion_cache.COLLECT_TIMEOUT_SECONDS`) is armed
    before *load_projects*, the bootstrap that imports the projects' init
    modules, so a hung init module is stopped like a hung collection.
    """
    from .completion_cache import COLLECT_TIMEOUT_SECONDS

    with _deadline(COLLECT_TIMEOUT_SECONDS, on_expiry):
        projects = load_projects()
        tables = refresh(projects)
    failed = [r.name for r, t in zip(projects, tables, strict=True) if t is None]
    return _Collected(tables=tables, failed=failed)


def live_collect_main(
    load_projects: "Callable[[], list[Project]]",
    refresh: "Callable[[list[Project]], list[ProjectTable | None]]",
    *,
    roots: "Sequence[str] | None" = None,
) -> int:
    """Collect every project and print its names and markers as one JSON object; the exit code.

    With *roots*, only the projects at those roots (:func:`projects_at_roots`)
    are collected: the parent asked for the projects taking part.

    The collect child's live mode, for a completer with the cache off
    (:func:`otto.config.completion_cache.run_live_collect_child`). *refresh*
    is the run's own, which with no cache file collects each whole tree and
    stores nothing; nothing else is written for the cache either (no lock,
    no cooldown, no marker). Whatever the collection writes to stdout is
    sent to ``/dev/null``: the parent reads stdout, and only
    ``{"names": [...], "markers": [...]}`` may reach it.

    A project that could not be collected offers nothing and the others
    offer theirs (:func:`_view_of` skips it), as the stored tables answer
    with the cache on. Only the deadline (``os._exit(1)``) and an exception
    (raised to ``entry``, which exits 1) print nothing. The process's own fd 1
    stays on ``/dev/null`` until it exits; the answer goes out through the
    descriptor saved before, closed once it is written.
    """
    from ..utils import answer_channel

    with answer_channel() as channel:
        collected = _collect_within_cap(
            lambda: projects_at_roots(load_projects(), roots), refresh, lambda: os._exit(1)
        )
        view = _view_of(collected.tables)
        json.dump({"names": view.names, "markers": view.markers}, channel)
    return 0
