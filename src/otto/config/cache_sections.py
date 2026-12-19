"""What the completion sub-cache builders share: the files they key on, and the CLI's walks.

The builders (:mod:`otto.config.subcache_builders`) record, as each sub-cache's
inputs, the files its payload depends on: the declared list files
(:func:`declared_static_paths`, :func:`declared_dependency_paths`) and the lab
key paths each prepared lab source says it reads (:func:`lab_key_paths`,
:func:`entry_key_paths`). ``otto cache info`` names the lab files per source
(:func:`describe_lab_sources`), and the dynamic tunnel ids store and re-stat
their lab key paths (:func:`stored_lab_key_paths`).

``otto.config`` never imports the CLI, so what only the CLI can supply to a
build, the walks of its own command tree and the scope of each entry, comes in
as one :class:`CliCollectors`, which ``otto.cli.main._completion_collectors``
builds for the refresher. Test files key nothing here: a test file cannot
register anything, and test names live in each project's test table
(:mod:`otto.config.collected_tests`).
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .project import Project

if TYPE_CHECKING:
    from ..host.os_profile import ProfileContext


def declared_static_paths(project: Project) -> list[Path]:
    """Return the file each of *project*'s declared lists is read from: stats, no walk.

    Recomputed on every warm read, so it is only the cheap list: each
    :attr:`~otto.config.project.Project.declared_sources` path, which is the
    ``[declared]`` override path when one is set, so an edit is seen. A list
    held in ``settings.toml`` is keyed by that file already. What a
    ``.jsonnet`` list imports is the writer's half
    (:func:`declared_dependency_paths`).

    The ``.otto/`` directory, whose mtime moves when a default list file
    appears or goes, is the ``registered`` builder's own input
    (``otto.config.subcache_builders``).
    """
    return [source.path for source in project.declared_sources.values()]


def declared_dependency_paths(projects: list[Project]) -> list[Path]:
    """Every file a ``.jsonnet`` declared list's render may read, directories included.

    For the cache WRITER only: it walks each list's import roots
    (:func:`~otto.config.declared_lists.list_import_roots`) by the freshness
    rule (:func:`~otto.templating.freshness.rendering_dependencies`), so a new
    file under a root moves its directory's mtime, and the writer stores the
    result beside the entry with the lab key paths (:func:`entry_key_paths`).
    A warm reader stats the stored list and never walks. A ``.json`` list
    imports nothing: :func:`declared_static_paths` keys it whole. Both of a
    project's lists render under the same roots, so they are walked once,
    together.
    """
    rendered = {
        project.root: [
            source.path
            for source in project.declared_sources.values()
            if source.format == "jsonnet"
        ]
        for project in projects
    }
    if not any(rendered.values()):
        # No .jsonnet list (root help writing the cache, most projects): the
        # freshness walk is never imported.
        return []
    from ..templating.freshness import rendering_dependencies
    from .declared_lists import list_import_roots

    paths: list[Path] = []
    for project in projects:
        entries = rendered[project.root]
        if entries:
            roots = list_import_roots(project.root, import_paths=project.declared_import_paths)
            paths.extend(rendering_dependencies(entries=entries, roots=roots))
    return paths


def lab_key_paths(projects: list[Project]) -> list[Path]:
    """Every key path of the projects' prepared sources, then every directory they were found in.

    For the cache WRITER only, after init: it prepares the sources
    (:func:`~otto.labs.sources.prepared_lab_sources`) and asks each for its
    key paths (:meth:`~otto.labs.sources.LabSourceState.key_paths`: the lab
    files it reads, by its backend's file rule), and the writer stores the
    result beside the entry so a warm reader never does either. A source
    whose backend is not registered, or that is not file-backed, contributes
    nothing (its TTL class covers it); so does a project whose sources fail
    to prepare, which no cache write may crash over.

    Every directory the enumeration entered is a key path too — its mtime
    moves when a file appears, is removed or is renamed there, which is how a
    NEW lab file is seen by a reader that never re-runs the glob. Those
    directories are appended, sorted, after the files.
    """
    from ..host.os_profile import ProfileContext
    from ..labs.errors import LabRepositoryError
    from ..labs.sources import prepared_lab_sources

    paths: list[Path] = []
    visited: set[Path] = set()
    profiles = ProfileContext.from_projects(projects=projects)
    for project in projects:
        try:
            states = prepared_lab_sources(project, profiles=profiles)
        except LabRepositoryError:
            continue
        for state in states:
            if state.is_known():
                paths.extend(state.key_paths(visited=visited))
    return [*paths, *sorted(visited)]


def describe_lab_sources(project: Project, *, profiles: "ProfileContext") -> list[tuple[str, str]]:
    """``(source label, what it reads)`` per lab source of *project*, for ``otto cache info``.

    Read before any init module runs, so a backend an init module registers
    is not registered yet: such a source is "unprepared", because whether it
    reads files cannot be told. A source that is not file-backed says so, and
    so does a project whose sources do not prepare. *profiles* are the data
    profiles of every project the caller holds, so the preparation is the one
    the cache writer shares. A referenced user lab source's row names the
    user source and the file that declares it before what it reads.
    """
    from ..labs.errors import LabRepositoryError
    from ..labs.sources import prepared_lab_sources
    from .user_settings import user_settings_path

    try:
        states = prepared_lab_sources(project, profiles=profiles)
    except LabRepositoryError as e:
        return [(source.label, f"cannot prepare — {e}") for source in project.lab_sources]
    lines: list[tuple[str, str]] = []
    for state in states:
        source = state.pending
        if not state.is_known():
            files = f"unprepared — backend {source.backend!r} is not registered before init"
        elif not state.is_file_backed():
            files = f"not file-backed ({source.backend})"
        else:
            files = ", ".join(str(p) for p in state.lab_files()) or "no lab file found"
        if source.user_source is not None:
            files = f"user source {source.user_source!r} ({user_settings_path()}): {files}"
        lines.append((source.label, files))
    return lines


def entry_key_paths(projects: list[Project]) -> list[Path]:
    """Every key path a lab-keyed entry stores, as the writer computes it after init.

    The lab key paths (:func:`lab_key_paths`), then the declared lists'
    rendering dependencies (:func:`declared_dependency_paths`): the two key
    sets that cost a source preparation or a walk, which a builder records
    with its sub-cache's inputs so the refresher's check only stats them.
    """
    return [*lab_key_paths(projects), *declared_dependency_paths(projects)]


EntryPath = tuple[str, ...]
"""A command's path beneath ``otto``: ``()`` the root, ``("run", "flash")`` an instruction."""

NodeAdmission = Callable[[EntryPath], "tuple[str, Sequence[str | None]] | None"]
"""For a command path, how its entry is admitted, ``(kind, owners)``, or ``None`` when unowned."""

NodeScoped = Callable[[EntryPath, object], bool]
"""For a command path and its leaf's callback (``None`` for a group), whether it is scoped."""

EntryScope = Callable[[EntryPath, object], dict[str, Any]]
"""For a command path and its leaf's callback, the scope fields its row or node carries."""


def scope_fields(
    admission: "tuple[str, Sequence[str | None]] | None", scoped: bool
) -> dict[str, Any]:
    """Return the scope fields a cached row or tree node carries, as the readers expect them.

    ``admission`` (``"walk"`` / ``"owner"``) and ``owners`` (raw names, ``None``
    for otto) when the entry is owned, both absent when it is not;
    ``"scoped": False`` only for an unscoped entry, absent when scoped. The one
    spelling of the fields: rows and nodes alike are written through
    :meth:`CliCollectors.entry_scope`, which calls this.
    """
    fields: dict[str, Any] = {}
    if admission is not None:
        kind, owners = admission
        fields["admission"] = kind
        fields["owners"] = list(owners)
    if not scoped:
        fields["scoped"] = False
    return fields


@dataclass(frozen=True)
class CliCollectors:
    """What only the CLI can supply to a cache rebuild: walks of its own command tree.

    ``otto.config`` sits below ``otto.cli`` and never imports it, so the CLI
    hands these in. ``otto.cli.main._completion_collectors`` builds the one
    instance the refresher (:mod:`otto.config.refresher`) hands to every
    sub-cache builder, so each payload is collected one way.
    """

    instructions: Callable[[EntryScope], list[dict[str, Any]]]
    """Each registered instruction with its own options, each row's scope fields by the seam."""

    commands: Callable[[EntryScope], list[dict[str, Any]]]
    """The third-party top-level commands, each row (children too) with its scope fields."""

    app: Any
    """The root Typer app the ``shim`` section's tree is serialised from."""

    pending_key: str
    """The ``ctx.meta`` key the root group's dispatch protocol reads."""

    option_candidates: Callable[[], dict[str, Any]]
    """Every options class a command may offer, each described on its own.

    ``{"rows": {key: [row, ...]}, "uses": [{"key", "project", "entries"}, ...]}``:
    one row list per class, and one use per occurrence of a class (a
    registration, or one body of one instruction), in enumeration order."""

    leaf_candidates: Callable[[Any, Any], list[int]]
    """For a command and its context, the indexes into ``option_candidates``' uses that cover it.

    ``[]`` for a command that offers no registered options class's flags.
    The ``shim`` section's tree records the answer on each leaf's node."""

    node_admission: NodeAdmission
    """How the entry at a command path is admitted: ``(kind, owners)``, ``None`` when unowned.

    A root verb a project registered and an instruction beneath ``otto run``
    are owned; nothing else is. The CLI answers it from the registries, by
    the readers dispatch uses."""

    node_scoped: NodeScoped
    """Whether the entry at a command path is scoped, given its leaf's callback.

    A group passes ``None``, so a group's answer is its registration's alone
    and an attribute on its callback never counts."""

    builtin_markers: Callable[[], list[str]]
    """otto's own pytest marker names, sorted: the ``names`` payload's ``builtin_markers``.

    The CLI's to supply because the table (``otto.suite.markers.OTTO_MARKERS``)
    sits above ``otto.config``. The shim offers them beside the project
    tables' markers; Python reads the table itself."""

    refresh_tables: Callable[[list[Project]], list[Any]]
    """Bring each project's test table up to date, running nothing: a run's own refresh.

    The CLI's to supply because that refresh (``otto.suite.run._refresh_tables``)
    sits above ``otto.config``. A test-table sub-cache is built through it
    (``otto.config.subcache_builders.build_table``), as a run refreshes a
    table it must search."""

    def entry_scope(self, path: EntryPath, callback: object) -> dict[str, Any]:
        """Return the scope fields of the entry at *path* (:func:`scope_fields` over the seams).

        *callback* is a leaf's callback, ``None`` for a group or an entry
        whose command could not be built. The instruction rows, the command
        rows and the tree's nodes all take their fields from here.
        """
        return scope_fields(self.node_admission(path), self.node_scoped(path, callback))


def stored_lab_key_paths(entry: object) -> "list[Path] | None":
    """Return the lab key paths a stored entry carries, or ``None`` if it has none usable."""
    paths = entry.get("lab_key_paths") if isinstance(entry, dict) else None
    if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
        return None
    return [Path(p) for p in paths]
