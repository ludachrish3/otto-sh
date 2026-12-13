"""Section registry for the shell-completion cache (spec 2026-09-01, Fix C).

A *section* is a registration — ``(name, key_paths or derived_from, collect)``
— over one shared digest (:func:`section_digest`), one generic reader
(:func:`read_section`) and one generic writer (:func:`write_section`). The
cache file stores each section under its own name with its own digest::

    {"schema": N, "sections": {"<name>": {"fingerprint", "generated_at",
                                          "tainted", "payload",
                                          "ttl_seconds", "lab_key_paths"}, ...}}

Still ONE file and one open per read — the network-filesystem optimum,
preserved deliberately. Reserved ``__*__`` namespaces (the per-file test
tables, the dynamic tunnel ids) live beside ``"sections"`` at the top level,
unchanged.

Two sections:

- ``names`` — everything whose registration source is bounded: instruction
  names, hosts, backends, third-party CLI commands. Keys on the init trees,
  ``.otto/settings.toml``, the lab files and the declared list files (the
  hosts payload is served from here, so a ``lab.json`` or a
  ``products.jsonnet`` edit must move this digest). No test file keys it:
  a test file cannot register anything, so editing one never changes a
  cached flag.
- ``shim`` — the self-describing entry the console-script shim answers a
  bash TAB from; its digest is DERIVED from ``names``'s, so it moves whenever
  that does, with no walk of its own.

Test names have no section: they live in each project's per-file table
(:mod:`otto.config.collected_tests`), which only a pytest collection writes
and which validates itself, one ``stat`` per path it tracks. A rebuild reads
no test file.

Adding a further cached item normally needs just ONE ``Section(...)`` entry
in :data:`SECTIONS` — no new digest function, no reader branch, no schema
bump, and no writer keyword: ``entry()``'s writer
(``otto.cli.main.write_completion_cache``) collects every registered section
with its own collector and writes them all in one atomic update, and a
section is read through :func:`read_section` (or written alone through
:func:`write_section`). The keyword writer
:func:`completion_cache.write_cache <otto.config.completion_cache.write_cache>`
is not how a new section is written.

Digest contributions that are not stat-able files — the literal
``unresolved:<name>`` token for an init module that resolves under no
``libs`` entry, and the process inventory's freshness text — are mixed into
EVERY section's digest (the shared tail): they describe process-wide state
no path list can carry, and a new section inherits them automatically.

Taint is per-section: a section written while bootstrap reported errors is
stored with ``"tainted": true`` and never served — otherwise help would go
silently and permanently partial, because the broken file's stats are stable
until edited and the digest would never move.
"""

import functools
import hashlib
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import completion_cache as _cc
from .project import Project

if TYPE_CHECKING:
    from ..host.os_profile import ProfileContext

SHIM_SECTION = "shim"
"""Storage name of the `shim` section. Defined here, not in :mod:`.completion_tree` (which
re-exports it), because this module sits on the WARM completion-read path (a plain
`read_cache` call lazily imports it) while `completion_tree` is cold-path-only (it resolves the
whole CLI tree); a module-scope import the other way round would drag `completion_tree` — and
everything IT imports — onto every TAB, not just a cache write."""


def _names_static_key_paths(projects: list[Project]) -> list[Path]:
    """Every settings and init path whose edit can change a REGISTERED name.

    Registration executes init modules only, steered by ``settings.toml``.
    Test files deliberately do NOT key this section: they cannot register,
    and skipping them is the point — this key set stays small. Nor do the
    pytest configs: they decide which files are tests, and nothing in this
    payload reads a test file. The lab files the hosts/labs payloads read are
    the section's lab key paths (:func:`lab_key_paths`), stored with the
    entry by the writer. So are the files a ``.jsonnet`` declared list's
    render may read (:func:`declared_dependency_paths`); the file each list
    is read from is keyed here (:func:`declared_static_paths`), because a list
    that fails to load drops its project, and with it every name the project
    registers: the payload depends on each list's load outcome.

    With no project (the project-free workspace,
    :func:`~otto.config.completion_cache.keeps_entries`) the registered names
    are otto's own built-in commands and nothing else, so otto's source files
    (:func:`otto_source_paths`) key the section: one of them replaced, removed
    or edited in place (an upgrade into the same directory, an edit to a
    built-in command) moves the digest and the shim's stat pass alike.
    Another install of otto never reads this entry: each keeps its own
    (:func:`~otto.config.completion_cache.install_identity`). A project's entry
    is not keyed on otto's files: there an upgrade into the same directory is
    dropped only by ``SCHEMA_VERSION`` or the entry's TTL.
    """
    paths: list[Path] = []
    for project in projects:
        paths.append(project.root / ".otto" / "settings.toml")
        paths.extend(_cc.resolved_init_paths(project))
        paths.extend(declared_static_paths(project))
    if not projects:
        paths.extend(otto_source_paths())
    return paths


def declared_static_paths(project: Project) -> list[Path]:
    """Return the file each of *project*'s declared lists is read from: stats, no walk.

    Recomputed on every warm read, so it is only the cheap list: each
    :attr:`~otto.config.project.Project.declared_sources` path, which is the
    ``[declared]`` override path when one is set, so an edit is seen. A list
    held in ``settings.toml`` is keyed by that file already. What a
    ``.jsonnet`` list imports is the writer's half
    (:func:`declared_dependency_paths`).

    The ``.otto/`` directory is not here: a reader has just discovered its
    projects, and discovery's one listing of ``.otto/``
    (:func:`~otto.config.scope.present_defaults`) makes every default list
    file present a source or refuses its project, so a file created, deleted
    or added in competition changes this key set, or drops the project, with
    no stat of the directory. Only the shim, which never discovers, stats it
    (:func:`shim_only_key_paths`).
    """
    return [source.path for source in project.declared_sources.values()]


def shim_only_key_paths(projects: list[Project]) -> list[Path]:
    """Each project's ``.otto/`` directory: a key the shim stats and the ``names`` digest does not.

    The shim answers a TAB without discovering, so it cannot see a default
    list file appear (:func:`~otto.config.scope.default_candidates`) the way
    a reader's discovery does (:func:`declared_static_paths`). The directory's
    mtime moves when a file in it is created, deleted or renamed, so one stat
    per project sees a new or competing list file, instead of a stat per
    candidate. The shim's other shim-only key, the user settings file, is
    added by :func:`~otto.config.completion_tree.build_shim_payload`.
    """
    from .scope import lists_dir

    return [lists_dir(project.root) for project in projects]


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


def otto_source_paths() -> list[Path]:
    """Every module file of the installed ``otto`` package, sorted (:func:`module_files`).

    The key set of otto's own code: the built-in command tree is built from
    these files and from nothing a project supplies. Upgrading otto in place
    replaces or removes them; editing one moves its stat. A file added with
    no other one changing cannot change the tree: nothing in otto finds a
    command by listing a directory, so a new module registers nothing until
    an existing one, which is keyed, imports it. An install elsewhere
    (another venv, another directory) is not seen here, and need not be: it
    keeps its own entry
    (:func:`~otto.config.completion_cache.install_dirname`). Empty when otto
    runs from no module file on disk (a zip archive): then no project-free
    entry is kept at all (:func:`~otto.config.completion_cache.keeps_entries`).
    The package is walked once per process (:func:`_listed_otto_sources`).
    """
    return list(_listed_otto_sources())


@functools.lru_cache(maxsize=1)
def _listed_otto_sources() -> "tuple[Path, ...]":
    return module_files(Path(__file__).resolve().parent.parent)


def module_files(package: Path) -> "tuple[Path, ...]":
    """Every file under *package* Python can import a module from, sorted.

    A source (``.py``), a sourceless bytecode file (``.pyc`` beside the
    modules, as ``compileall -b`` leaves them when the sources are stripped)
    and an extension module: every suffix
    :func:`importlib.machinery.all_suffixes` names. The bytecode cache under
    ``__pycache__`` is not walked: it is derived from the sources beside it,
    which are keyed.
    """
    from importlib.machinery import all_suffixes

    suffixes = tuple(all_suffixes())
    found: list[Path] = []
    for directory, subdirs, files in os.walk(package):
        subdirs[:] = [name for name in subdirs if name != "__pycache__"]
        found.extend(Path(directory) / name for name in files if name.endswith(suffixes))
    return tuple(sorted(found))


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
    sets that cost a source preparation or a walk, so a warm reader takes
    them from the entry (its ``lab_key_paths`` field) instead. The one
    enumerator: the writer, the digest it stores and the shim's stat keys
    (:func:`writer_key_paths`) all read it.
    """
    return [*lab_key_paths(projects), *declared_dependency_paths(projects)]


def writer_key_paths(section: "Section", projects: list[Project]) -> list[Path]:
    """Every key path of *section* as the writer computes it: its own, then its entry key paths."""
    assert section.key_paths is not None  # noqa: S101 — a derived section has no key paths
    own = section.key_paths(projects)
    return [*own, *entry_key_paths(projects)] if section.lab_keyed else own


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
    instance that ``otto.cli.main.entry``, the cache's writer, hands to every
    :data:`SECTIONS` collector, so each payload is collected one way
    (``tests/unit/cli/test_cache_writer_parity.py`` holds the stored cache
    to it).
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

    def entry_scope(self, path: EntryPath, callback: object) -> dict[str, Any]:
        """Return the scope fields of the entry at *path* (:func:`scope_fields` over the seams).

        *callback* is a leaf's callback, ``None`` for a group or an entry
        whose command could not be built. The instruction rows, the command
        rows and the tree's nodes all take their fields from here.
        """
        return scope_fields(self.node_admission(path), self.node_scoped(path, callback))


def _collect_names(projects: list[Project], cli: CliCollectors) -> dict[str, Any]:
    """Assemble the ``names`` payload from the live registries, *projects* and the CLI's walks.

    Key-for-key, in order, :data:`completion_cache.NAMES_KEYS`, the view
    :func:`completion_cache.read_cache` serves (pinned with the keyword writer
    and ``otto.cli.main``'s two key sets by
    ``tests/unit/config/test_cache_sections.py``). The scope records and the
    rows' scope fields are every project's: the writer reads no selection.
    """
    backends = _cc.collect_backend_names()
    return {
        "instructions": cli.instructions(cli.entry_scope),
        "hosts": _cc.collect_host_ids(projects),
        "hosts_by_lab": _cc.collect_host_ids_by_lab(projects),
        "host_drops": _cc.collect_host_drops(projects),
        "docker_hosts": _cc.collect_docker_capable_host_ids(projects),
        "docker_use_cases": _cc.collect_docker_use_case_names(projects),
        "docker_images": _cc.collect_docker_image_names(projects),
        "docker_services_by_use_case": _cc.collect_docker_services_by_use_case(projects),
        "active_projects": _cc.collect_active_project_names(projects),
        "term_backends": backends["term_backends"],
        "transfer_backends": backends["transfer_backends"],
        "usernames": _cc.collect_reservation_usernames(projects),
        "commands": cli.commands(cli.entry_scope),
        "labs": _cc.collect_lab_names(projects),
        "host_classes_by_id": _cc.collect_host_classes_by_id(projects),
        "projects": _cc.collect_project_names(projects),
        "links": _cc.collect_links(projects),
        "logins_by_host": _cc.collect_logins_by_host(projects),
        "docker_default_parent_by_lab": _cc.collect_docker_default_parent_by_lab(projects),
        "inventory_names": _cc.collect_inventory_names(projects),
        "option_candidates": cli.option_candidates(),
        "project_scopes": _cc.collect_project_scopes(projects),
        "owners": _cc.collect_payload_owners(projects),
        "offered_labs": _cc.collect_offered_lab_names(projects),
        "builtin_markers": cli.builtin_markers(),
    }


def _collect_shim(projects: list[Project], cli: CliCollectors) -> dict[str, Any]:
    from .completion_tree import build_shim_payload  # lazy: the cold write path only

    return build_shim_payload(
        projects,
        app=cli.app,
        pending_key=cli.pending_key,
        leaf_candidates=cli.leaf_candidates,
        entry_scope=cli.entry_scope,
    )


@dataclass(frozen=True)
class Section:
    """One cached item: a name, its invalidation key set, and its collector.

    A section is keyed EITHER by its own paths (``key_paths``) OR by other
    sections' digests (``derived_from``), never both. A derived section's key
    set is exactly the union of its children's, so its digest is a hash of
    theirs, and computing it costs no walk and no stat of its own.
    """

    name: str
    """Storage key under ``"sections"`` in the cache file."""

    collect: Callable[[list[Project], CliCollectors], dict[str, Any]]
    """Build this section's payload from live state and the CLI's walks.

    ``otto.cli.main.write_completion_cache``, ``entry``'s writer, calls it for
    every section and stores what it returns;
    ``tests/unit/cli/test_cache_writer_parity.py`` holds that write to it.
    """

    key_paths: Callable[[list[Project]], list[Path]] | None = None
    """Every path whose edit must move this section's digest, besides its lab
    key paths. Order and duplicates are irrelevant — :func:`section_digest`
    sorts and dedups."""

    lab_keyed: bool = False
    """Whether the lab files, and the files a declared list's render may read,
    also key this section. The writer computes them (:func:`entry_key_paths`)
    and stores them with the entry; a reader takes them from the stored entry,
    so it never prepares a source, globs or walks."""

    derived_from: list[str] = field(default_factory=list)
    """Sections whose digests this one's is composed from, in a fixed order."""

    def __post_init__(self) -> None:
        """Refuse a section with no key source, or with two."""
        if (self.key_paths is None) == (not self.derived_from):
            raise ValueError(
                f"section {self.name!r} must declare exactly one of key_paths / derived_from"
            )
        if self.lab_keyed and self.key_paths is None:
            raise ValueError(f"section {self.name!r}: a derived section cannot be lab-keyed")


SECTIONS: list[Section] = [
    Section(
        name="names", key_paths=_names_static_key_paths, lab_keyed=True, collect=_collect_names
    ),
    Section(name=SHIM_SECTION, derived_from=["names"], collect=_collect_shim),
]


def section_by_name(name: str) -> Section:
    """Return the registered section called *name* (``KeyError`` for an unknown one)."""
    for section in SECTIONS:
        if section.name == name:
            return section
    raise KeyError(name)


def _shared_tail(projects: list[Project]) -> list[str]:
    """Digest lines every section mixes in after its key paths.

    The process-wide contributions no path list can carry: the literal
    ``unresolved:<name>`` token per init module that resolves under no
    ``libs`` entry (constant until the module appears, at which point the
    resolved files join the key set anyway — the short TTL is the staleness
    bound, exactly as for the monolithic fingerprint), and the inventory's
    freshness text (an inventory that cannot report freshness clock-stamps
    this line, so no section of an ephemeral write could ever be served).
    """
    lines: list[str] = []
    for project in sorted(projects, key=lambda r: str(r.root)):
        lines.extend(f"unresolved:{name}" for name in _cc.unresolved_init_modules(project))
    lines.append(f"inventory:{_cc.inventory_digest_text(projects)}")
    # The shim stats this file (it cannot read TOML), so the digest must move
    # with it too: whatever the shim's stat pass can fail on, the stale check
    # must fail on. Read from the settings load's own memoized stat: no syscall.
    from .user_settings import user_settings_identity

    lines.append(f"user_settings:{user_settings_identity()}")
    return lines


def section_digest(section: Section, projects: list[Project]) -> str:
    """Stat-based sha256 over *section*'s key paths (plus the shared tail), as the writer sees them.

    A thin wrapper over :func:`section_digests` for a single section — a
    derived section has no key paths of its own to stat, so both shapes go
    through the same memoized resolution rather than forking into two paths.
    """
    return section_digests(projects, [section])[section.name]


class _StoredKeysMissingError(LookupError):
    """A stored entry carries no usable lab key paths, so it cannot be judged."""


def stored_lab_key_paths(entry: object) -> "list[Path] | None":
    """Return the lab key paths a stored entry carries, or ``None`` if it has none usable."""
    paths = entry.get("lab_key_paths") if isinstance(entry, dict) else None
    if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
        return None
    return [Path(p) for p in paths]


def stored_ttl_seconds(entry: object) -> "int | None":
    """Return the TTL class a stored entry carries, or ``None`` if it has none usable."""
    ttl = entry.get("ttl_seconds") if isinstance(entry, dict) else None
    return ttl if isinstance(ttl, int) and not isinstance(ttl, bool) else None


def _digest(section: Section, projects: list[Project], tail: list[str], lab: list[Path]) -> str:
    """:func:`section_digest` with the shared tail and the lab key paths supplied by the caller."""
    assert section.key_paths is not None  # noqa: S101 — type narrows: a derived section never reaches here
    h = hashlib.sha256()
    # Via the module attribute, not a from-import: tests count digest work by
    # monkeypatching ``completion_cache.hash_file``, and a bound name here
    # would let this module hash behind the counter's back.
    for path in sorted(set(section.key_paths(projects)) | set(lab)):
        _cc.hash_file(h, path)
    for line in tail:
        h.update(f"{line}\n".encode())
    return h.hexdigest()


def section_digests(
    projects: list[Project],
    sections: list[Section],
    *,
    known: "dict[str, str] | None" = None,
    stored: "dict[str, Any] | None" = None,
) -> dict[str, str]:
    """Return the digest per named section, computing the shared tail once.

    *sections* is REQUIRED, and deliberately has no ":data:`SECTIONS`"
    default: digesting a section is what makes a caller pay for that
    section's key set, so which ones are wanted is never an incidental
    choice — and a default would quietly enlist every existing caller into
    each newly registered section.

    Digests already present in *known* are trusted and carried over instead
    of being recomputed — the seam that lets a read's validity check and the
    write that follows a miss share ONE computation per section
    (:func:`completion_cache.read_sections
    <otto.config.completion_cache.read_sections>` fills the dict,
    :func:`completion_cache.write_sections
    <otto.config.completion_cache.write_sections>` consumes it).

    A lab-keyed section's lab key paths come from *stored* (the stored
    entries, by section name) when it is given — what a reader passes, so it
    never prepares a source, globs or walks — and are computed
    (:func:`entry_key_paths`) when it is not. A stored entry without usable lab
    key paths raises ``_StoredKeysMissingError``, which a reader takes as a
    miss.

    A derived section's digest is ``sha256`` over ``<child>:<digest>`` lines,
    computing (or reusing) the children through the same memo, so asking for
    ``shim`` alone still works and a child is never hashed twice.
    """
    out: dict[str, str] = {}
    memo: dict[str, str] = {} if known is None else dict(known)
    tail: list[str] | None = None
    computed_lab: list[Path] | None = None

    def lab_of(section: Section) -> list[Path]:
        nonlocal computed_lab
        if not section.lab_keyed:
            return []
        if stored is not None:
            paths = stored_lab_key_paths(stored.get(section.name))
            if paths is None:
                raise _StoredKeysMissingError(section.name)
            return paths
        if computed_lab is None:
            computed_lab = entry_key_paths(projects)
        return computed_lab

    def digest_of(section: Section) -> str:
        nonlocal tail
        if section.name in memo:
            return memo[section.name]
        if section.derived_from:
            h = hashlib.sha256()
            for child in section.derived_from:
                h.update(f"{child}:{digest_of(section_by_name(child))}\n".encode())
            value = h.hexdigest()
        else:
            if tail is None:
                tail = _shared_tail(projects)
            value = _digest(section, projects, tail, lab_of(section))
        memo[section.name] = value
        return value

    for section in sections:
        out[section.name] = digest_of(section)
    return out


def needs_lab_keys(section: Section) -> bool:
    """Whether *section*'s digest depends on lab key paths, its own or a child's."""
    if section.lab_keyed:
        return True
    return any(needs_lab_keys(section_by_name(child)) for child in section.derived_from)


def read_section(projects: list[Project], name: str) -> "dict[str, Any] | None":
    """Return section *name*'s fresh payload, or ``None`` (cold for any reason).

    ``KeyError`` for an unregistered *name*. The single-section view of
    :func:`completion_cache.read_sections
    <otto.config.completion_cache.read_sections>`: one file open, one
    section's digest.
    """
    payloads = _cc.read_sections(projects, [name])
    return None if payloads is None else payloads[name]


def write_section(
    projects: list[Project], name: str, payload: dict[str, Any], *, tainted: bool = False
) -> None:
    """Write (or update) section *name* with *payload*, leaving the others alone.

    ``KeyError`` for an unregistered *name*, raised before any I/O. A
    *tainted* section is stored but never served — write it when the data
    was collected while bootstrap reported errors, so the fix (or the TTL)
    forces a full load instead of serving partial names forever.
    """
    _cc.write_sections(projects, {name: payload}, tainted=tainted)
