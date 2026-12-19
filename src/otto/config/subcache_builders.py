"""One builder per completion sub-cache, each recording the inputs its payload was built from.

Each sub-cache of :data:`otto.subcache.SPECS` that the refresher builds has
one builder here (:data:`BUILDERS`), and a test table's one
(:func:`build_table_by_id`). A builder reads a :class:`~otto.config.refresher.BuildContext`
and returns a :class:`~otto.config.refresher.Built`: its payload, holding
exactly its spec's keys, and the stat triples of its inputs, as observed
before the bootstrap when they were known in advance, and as unknown when
modified after it began (:func:`~otto.config.refresher.observe`). The
payloads are today's collectors' (:mod:`otto.config.completion_cache`),
split by what each depends on
(:func:`~otto.config.completion_cache.projects_payload` and its siblings,
which the old cache file's ``names`` payload is assembled from too), so the
two layouts hold one definition of every key while both exist.

``owners`` is split by the sub-cache that holds each owned key: a payload
holds ``owners.<key>`` for each of its keys :data:`~otto.config.completion_cache.PAYLOAD_OWNERS`
attributes.

The inputs, per sub-cache:

- ``builtin``: otto's own loaded module files in an editable install, else
  the otto distribution's version marker, and the directory Typer is
  installed in (:func:`builtin_input_paths`); its check also compares the
  recorded otto version.
- ``registered``: every ``settings.toml`` and ``.otto/``, each declared
  list's file and what a ``.jsonnet`` list's render may read, every file the
  init modules loaded outside the standard library and site-packages, each
  loaded package's directory and each ``libs`` directory (where a module
  that appears would be found), and the site-packages directories
  (:func:`registered_input_paths`, #2160).
- ``projects``: every ``settings.toml`` and each project's ``.otto/``.
- ``labs_hosts``: the lab key paths and the declared lists' rendering
  dependencies (:func:`~otto.config.cache_sections.entry_key_paths`), every
  ``settings.toml``, each declared list's file, the user settings file, the
  inventory's stat files, and always the ``registered`` inputs (OS profiles,
  host classes and lab backends are init modules' registrations).
- ``docker_decl``: every ``settings.toml``, each declared list's file and
  what a ``.jsonnet`` list's render may read.
- ``holders``: none; live data on the live TTL, and no record at all when no
  project's reservation backend completes usernames.

A bootstrap-built sub-cache made under contained errors also records what
failed (:func:`failure_inputs`), so fixing it moves an input.
"""

import sys
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..subcache import DAY_TTL_SECONDS, LIVE_TTL_SECONDS, TABLE_PREFIX, moved_input, table_id

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from types import ModuleType

    from ..subcache import Record
    from .completion_cache import InventoryDecision
    from .project import Project
    from .refresher import BuildContext, Builder, Built, Check


# --- what each builder reads -----------------------------------------------------------


def _settings_paths(projects: "Iterable[Project]") -> list[Path]:
    from .scope import TOML_SETTINGS_PATH

    return [project.root / TOML_SETTINGS_PATH for project in projects]


def _project_load_paths(projects: "Iterable[Project]") -> list[Path]:
    """Each project's ``settings.toml`` and ``.otto/``: what discovery reads to load it.

    The directory's entries decide which default list files exist
    (:func:`~otto.config.scope.lists_dir`): one created, removed or renamed
    makes a source, or refuses its project.
    """
    from .scope import lists_dir

    projects = list(projects)
    return [*_settings_paths(projects), *(lists_dir(project.root) for project in projects)]


def _declared_list_paths(projects: "list[Project]") -> list[Path]:
    """Return each declared list's file, then what a ``.jsonnet`` list's render may read."""
    from .cache_sections import declared_dependency_paths, declared_static_paths

    return [
        *(path for project in projects for path in declared_static_paths(project)),
        *declared_dependency_paths(projects),
    ]


def discovery_paths(projects: "list[Project]") -> list[Path]:
    """Every path whose edit can change which projects load: each record built over them.

    What discovery reads (:func:`_project_load_paths`) and each declared
    list (:func:`_declared_list_paths`), since a list that fails to load
    drops its project. Every builder whose payload follows the loaded
    projects observes these, so one edit reaches each of them.
    """
    projects = list(projects)
    return [*_project_load_paths(projects), *_declared_list_paths(projects)]


def registered_input_paths(projects: "list[Project]") -> list[Path]:
    """Every path whose edit can change a registered name.

    What decides which projects load, and so which init modules run
    (:func:`discovery_paths`: a list that fails to load drops its project
    and every name it registers); then every file the init modules loaded
    that a stat can see move (:func:`~otto.config.collected_tests.loaded_module_files`
    over ``sys.modules``: a project's ``libs``, a ``PYTHONPATH`` directory,
    an editable plugin's source, whatever an init module imported from
    wherever, #2160); then where a module that appears would be found: each
    loaded package's directory (:func:`~otto.config.collected_tests.loaded_package_dirs`:
    an init package that imports every module in itself) and each project's
    ``libs`` directory (an init module that tolerates a failed import of a
    module created there later); then the site-packages directories, whose
    stats stand for every installed plugin
    (:func:`~otto.config.collected_tests.site_packages_dirs`), and every
    other site a loaded module came from
    (:func:`~otto.config.collected_tests.loaded_site_dirs`: a user site, a
    system site a virtualenv sees). Read after
    the bootstrap, so the loaded files are the ones init read.
    """
    from .collected_tests import (
        loaded_module_files,
        loaded_package_dirs,
        loaded_site_dirs,
        site_packages_dirs,
    )

    return [
        *discovery_paths(projects),
        *loaded_module_files(sys.modules),
        *loaded_package_dirs(sys.modules),
        *(lib for project in projects for lib in project.libs),
        *site_packages_dirs(),
        *loaded_site_dirs(sys.modules),
    ]


def failure_inputs(ctx: "BuildContext") -> list[Path]:
    """Return the paths whose edit may fix each of *ctx*'s contained bootstrap errors.

    A failing init module's file, as the loader would find it
    (:func:`~otto.config.project.find_init_module`, which executes nothing),
    else each ``libs`` directory of its project; a list file that did not
    load, and its project's ``settings.toml``, which selects it; every
    other error (a ``settings.toml`` discovery could not load, a dependency
    or a data profile it refused) by its project's ``settings.toml``.
    """
    from .project import find_init_module, project_at
    from .scope import TOML_SETTINGS_PATH

    paths: list[Path] = []
    for error in ctx.errors:
        root = Path(error.root)
        project = project_at(ctx.projects, root=root)
        source = str(getattr(error, "source", ""))
        if project is not None and source in project.init:
            spec = find_init_module(source, project.libs)
            origin = None if spec is None else spec.origin
            if origin is not None and Path(origin).is_absolute():
                paths.append(Path(origin))
            else:
                paths.extend(project.libs)
        elif source and source != str(TOML_SETTINGS_PATH) and (root / source).suffix:
            # A list file, named relative to its project; the settings choose which list
            # a seam reads, so an edit there can repair the failure too.
            paths.extend([root / source, root / TOML_SETTINGS_PATH])
        else:
            paths.append(root / TOML_SETTINGS_PATH)
    return paths


def _observed(ctx: "BuildContext", paths: "Iterable[Path]") -> "list[list[Any]]":
    """Return the observed triples of *paths* and of *ctx*'s failures, each path once, in order."""
    from .refresher import observe

    unique = dict.fromkeys([*paths, *failure_inputs(ctx)])
    return observe(ctx, unique)


def known_inputs() -> Iterator[str]:
    """Yield the inputs known before the bootstrap: the settings files, then the lab key paths.

    The refresher stats each as it is yielded (:class:`~otto.config.refresher.BuildContext`),
    so a settings file is statted before discovery parses it, and a lab file
    before any builder reads it: an edit after its stat is one the next check
    sees. Discovery (settings parse only, no user code; memoized, so the
    bootstrap reuses it) is what names the lab sources; a source whose
    backend an init module registers is not known yet and is statted when
    its builder observes it. Anything that fails here ends the list: the
    bootstrap reports it.
    """
    from .user_settings import user_settings_path

    yield str(user_settings_path())
    try:
        from .env import load_otto_env
        from .scope import TOML_SETTINGS_PATH

        for root in load_otto_env().ottopath:
            yield str(Path(root) / TOML_SETTINGS_PATH)
        from .cache_sections import declared_static_paths, lab_key_paths
        from .project import discover

        projects = discover().projects
        for project in projects:
            yield from (str(path) for path in declared_static_paths(project))
        yield from (str(path) for path in lab_key_paths(projects))
    except Exception:  # noqa: BLE001 - the bootstrap reports what failed; this is a snapshot
        return


# --- the TTLs --------------------------------------------------------------------------


def labs_hosts_ttl_seconds(
    projects: "list[Project]",
    payload: "dict[str, Any]",
    *,
    inventory: "InventoryDecision | None" = None,
) -> int:
    """Return the ``labs_hosts`` TTL: the live TTL when its data may move with no input moving.

    :data:`~otto.subcache.LIVE_TTL_SECONDS` when a lab source is unknown,
    does not prepare or is not file-backed; when the inventory's freshness
    is opaque (it names no files) or ephemeral (it reports none, or its probe
    failed); or when a host enumeration missed its deadline (a ``host_drops``
    entry marked ``timed_out``). Else :data:`~otto.subcache.DAY_TTL_SECONDS`.
    *inventory* is the build's one
    :func:`~otto.config.completion_cache.inventory_decision`, decided here
    when not given.
    """
    from .completion_cache import (
        host_drops_timed_out,
        inventory_decision,
        lab_sources_unfingerprinted,
    )

    if host_drops_timed_out(payload.get("host_drops")):
        return LIVE_TTL_SECONDS
    if lab_sources_unfingerprinted(projects):
        return LIVE_TTL_SECONDS
    decided = inventory_decision(projects) if inventory is None else inventory
    if not decided.cacheable or decided.files().kind == "opaque":
        return LIVE_TTL_SECONDS
    return DAY_TTL_SECONDS


# --- the builders ----------------------------------------------------------------------


def _otto_version_marker() -> Path:
    """Return the installed otto distribution's ``METADATA``: it moves with every install."""
    from importlib import metadata

    dist = metadata.distribution("otto-sh")
    for file in dist.files or []:
        if file.name == "METADATA":
            return Path(str(dist.locate_file(file)))
    return Path(str(dist.locate_file("")))  # no RECORD: the directory it is installed in


def builtin_input_paths(modules: "Mapping[str, ModuleType]") -> list[Path]:
    """Return what ``builtin`` is built from: otto's own code, then the directory Typer is in.

    otto's code is the file of each of otto's *modules* a stat can see move
    (:func:`~otto.config.collected_tests.loaded_module_files`: an editable
    or development install, where an edit moves no version); when none lies
    outside site-packages (an installed otto), the distribution's version
    marker (:func:`_otto_version_marker`), which every install rewrites.
    Typer's directory stands for its serialisation of the app.
    """
    import typer

    from .collected_tests import loaded_module_files

    own = {  # a copy first, as loaded_module_files and loaded_site_dirs take one
        name: m for name, m in list(modules.items()) if name == "otto" or name.startswith("otto.")
    }
    code = loaded_module_files(own) or [_otto_version_marker()]
    return [*code, Path(typer.__file__).parent.parent]


def build_builtin(ctx: "BuildContext") -> "Built":
    """Build ``builtin``: otto's own command tree, no project node, and otto's markers.

    Never bootstraps: the tree is serialised from otto's app as it stands
    (:meth:`~otto.config.refresher.BuildContext.own_cli`), and what a
    bootstrap grafted onto it, if this refresher bootstrapped already, is
    split off (:func:`~otto.config.completion_tree.split_tree`).
    """
    import typer

    from .completion_tree import serialize_tree, split_tree
    from .refresher import Built, observe

    cli = ctx.own_cli()
    tree = serialize_tree(
        typer.main.get_command(cli.app), pending_key=cli.pending_key, entry_scope=cli.entry_scope
    ).tree
    payload = {"tree": split_tree(tree).builtin, "builtin_markers": cli.builtin_markers()}
    return Built(payload, observe(ctx, builtin_input_paths(sys.modules)))


def check_builtin(
    _ctx: "BuildContext", record: "Record", inputs: "list[list[Any]]"
) -> "str | None":
    """``builtin``'s check: another otto version wrote it, or one of its directories moved."""
    from .subcache_store import _otto_version

    if record.otto_version != _otto_version():
        return f"otto {_otto_version()} is not otto {record.otto_version}"
    return moved_input(inputs)


def _registered_split(ctx: "BuildContext") -> "dict[str, Any]":
    """Return the bootstrapped tree's project parts (``split_tree(...).registered``), once per run.

    The app is serialised whole and split once for ``registered`` and
    ``host_views`` together (:attr:`~otto.config.refresher.BuildContext.memo`).
    """
    if "registered_split" not in ctx.memo:
        import typer

        from .completion_tree import serialize_tree, split_tree

        cli = ctx.cli
        tree = serialize_tree(
            typer.main.get_command(cli.app),
            pending_key=cli.pending_key,
            leaf_candidates=cli.leaf_candidates,
            entry_scope=cli.entry_scope,
        ).tree
        ctx.memo["registered_split"] = split_tree(tree).registered
    return ctx.memo["registered_split"]


def build_registered(ctx: "BuildContext") -> "Built":
    """Build ``registered``: the registries' names and the tree's project parts.

    The bootstrapped app is serialised whole and split
    (:func:`~otto.config.completion_tree.split_tree`): its project and plugin
    nodes and each built-in node's candidates are kept here, the host-class
    views are ``host_views``' (:func:`build_host_views`), the rest is ``builtin``'s.
    """
    from .completion_cache import registered_names, username_backend
    from .refresher import Built

    projects = ctx.projects
    payload = registered_names(ctx.cli)
    parts = _registered_split(ctx)
    payload.update((k, v) for k, v in parts.items() if k != "host_class_views")
    payload["holders_source"] = username_backend(projects) is not None
    return Built(payload, _observed(ctx, registered_input_paths(projects)))


def build_host_views(ctx: "BuildContext") -> "Built":
    """Build ``host_views``: each host class's view of the host verbs, from ``registered``'s split.

    Its own record because only a TAB that typed a host id reads it; its
    inputs and TTL are ``registered``'s, the code that registers the classes.
    """
    from .refresher import Built

    views = _registered_split(ctx).get("host_class_views", {})
    paths = registered_input_paths(ctx.projects)
    return Built({"host_class_views": views}, _observed(ctx, paths))


def build_projects(ctx: "BuildContext") -> "Built":
    """Build ``projects``: the discovered projects, which take part and their scope records."""
    from .completion_cache import projects_payload
    from .refresher import Built

    projects = ctx.projects
    paths = discovery_paths(projects)
    return Built(projects_payload(projects), _observed(ctx, paths))


def build_labs_hosts(ctx: "BuildContext") -> "Built":
    """Build ``labs_hosts``: the labs, the hosts and their logins, links and classes.

    The ``registered`` inputs are always among its inputs: a host's class
    and whether it is docker-capable come from the OS profiles and host
    classes init modules register, and a lab backend may be an init
    module's. The inventory is decided once, and its files and the TTL are
    both read from that one decision.
    """
    from .cache_sections import entry_key_paths
    from .completion_cache import inventory_decision, labs_hosts_payload
    from .refresher import Built
    from .user_settings import user_settings_path

    projects = ctx.projects
    payload = labs_hosts_payload(projects)
    inventory = inventory_decision(projects)
    paths = [
        *entry_key_paths(projects),
        user_settings_path(),
        *inventory.files().paths,
        *registered_input_paths(projects),
    ]
    ttl = labs_hosts_ttl_seconds(projects, payload, inventory=inventory)
    return Built(payload, _observed(ctx, paths), ttl)


def build_docker_decl(ctx: "BuildContext") -> "Built":
    """Build ``docker_decl``: the declared use-cases, images and services, and their owners."""
    from .completion_cache import docker_decl_payload
    from .refresher import Built

    projects = ctx.projects
    paths = discovery_paths(projects)
    return Built(docker_decl_payload(projects), _observed(ctx, paths))


def build_holders(ctx: "BuildContext") -> "Built | None":
    """Build ``holders``: the reservation holders' names; ``None`` (no record) with no source.

    A source is a project's reservation backend that completes usernames
    (:func:`~otto.config.completion_cache.username_backend`); the json
    backend does not, so a project using it never has a ``holders`` record.
    """
    from .completion_cache import reservation_usernames, username_backend
    from .refresher import Built

    backend = username_backend(ctx.projects)
    if backend is None:
        return None
    return Built({"usernames": reservation_usernames(backend)}, [])


# --- the test tables -------------------------------------------------------------------


def _discovered_project(root: str) -> "Project | None":
    """Return the project discovery finds at *root* (settings parse only, no user code)."""
    from .project import discover, project_at

    return project_at(discover().projects, root=Path(root))


def table_project(projects: "Sequence[Project]", sub_id: str) -> "Project | None":
    """Return the project of *projects* whose test table is sub-cache *sub_id*, or ``None``.

    THE mapping from a table's id (:func:`otto.subcache.table_id` of its
    project's root) to its project, for every table build: by root, or by id
    (:func:`build_table`, :func:`build_table_by_id`), over the refresher's
    bootstrapped projects.
    """
    return next((p for p in projects if table_id(str(p.root)) == sub_id), None)


def build_table(ctx: "BuildContext", root: str) -> "Built":
    """Build the test table of the project at *root* (:func:`build_table_by_id`, by its id)."""
    return build_table_by_id(ctx, table_id(root))


def build_table_by_id(ctx: "BuildContext", sub_id: str) -> "Built":
    """Build the test table whose sub-cache id is *sub_id*, as a run refreshes one it must search.

    The project is the bootstrapped one whose table *sub_id* is
    (:func:`table_project` over :attr:`~otto.config.refresher.BuildContext.projects`).
    The collection is the run's refresh (the CLI's ``refresh_tables``) after
    the refresher's one bootstrap, which puts each project's ``libs`` on
    ``sys.path`` (:meth:`~otto.config.project.Project.add_libs_to_pythonpath`)
    as a run's does, so a test module that imports its project's library is
    collected as ``otto test`` collects it. A cold table is seeded by one
    collection, a warm one re-reads what moved. The payload is
    ``{"root", "table"}``, the table as :meth:`~otto.config.collected_tests.ProjectTable.to_json`
    stores it. Its inputs are the pytest config files
    (:func:`~otto.config.collected_tests.table_inputs`), as the collection saw
    them; the rest of the table is checked by its own rule (:func:`check_table`).

    Raises:
        LookupError: no bootstrapped project's table has that id, its table
            could not be brought up to date, or the collection offered no
            test while a file errored
            (:func:`~otto.config.collected_tests.unpublishable`): recorded as
            the build's failure, so the previous table stays.
    """
    from .collected_tests import table_inputs, unpublishable
    from .refresher import Built

    project = table_project(ctx.projects, sub_id)
    if project is None:
        raise LookupError(f"no project's test table is {sub_id}")
    root = str(project.root)
    table = ctx.cli.refresh_tables([project])[0]
    if table is None:
        raise LookupError(f"{root}: its test table could not be brought up to date")
    refused = unpublishable(table)
    if refused is not None:
        raise LookupError(f"{root}: {refused}")
    return Built({"root": root, "table": table.to_json()}, table_inputs(table))


def _table_of(record: "Record") -> "tuple[Any, Any] | str":
    """Return the project a test-table *record* names and its table, or why there is none."""
    from .collected_tests import table_from_json

    root = record.payload.get("root")
    if not isinstance(root, str):
        return "the record names no project"
    project = _discovered_project(root)
    if project is None:
        return f"no project at {root}"
    return project, table_from_json(Path(root), record.payload.get("table"))


def check_table(_ctx: "BuildContext", record: "Record", inputs: "list[list[Any]]") -> "str | None":
    """Check a test table: a pytest config moved, or ``classify`` finds it not current.

    The configs are the record's stored inputs (:func:`moved_input`, the
    check every sub-cache's inputs get), read first: a moved one rebuilds the
    table whole without the corpus's stat pass. A changed interpreter,
    ``sys.prefix`` or installation makes it cold with no stored stat moving;
    so does a test file that changed.
    """
    from .collected_tests import classify

    moved = moved_input(inputs)
    if moved is not None:
        return moved
    found = _table_of(record)
    if isinstance(found, str):
        return found
    project, table = found
    classified = classify(project, table)
    if classified.is_current:
        return None
    root = record.payload["root"]
    return (
        f"{root}: its environment changed" if classified.whole_tree else f"{root}: a test changed"
    )


def check_table_env(
    _ctx: "BuildContext", record: "Record", _inputs: "list[list[Any]]"
) -> "str | None":
    """Check only a test table's environment: why it vouches for nothing in this interpreter.

    A handful of stats, never the corpus: a table another interpreter or venv
    wrote (``collected_tests.current_env``) is one a TAB here treats as
    missing however fresh its stamps are, so a request for it is checked this
    way even inside its window (:data:`FRESH_CHECKS`). The pytest configs are
    compared too, though a TAB no longer reads them: a table rebuilt for
    another venv is rebuilt whole either way.
    """
    from .collected_tests import current_env

    found = _table_of(record)
    if isinstance(found, str):
        return found
    project, table = found
    if table is None or table.env != current_env(project):
        return f"{record.payload['root']}: its environment changed"
    return None


BUILDERS: "dict[str, Builder]" = {
    "builtin": build_builtin,
    "registered": build_registered,
    "host_views": build_host_views,
    "projects": build_projects,
    "labs_hosts": build_labs_hosts,
    "docker_decl": build_docker_decl,
    "holders": build_holders,
}
"""Each refreshable fixed sub-cache's builder, by id (a test table's: :func:`build_table_by_id`)."""

CHECKS: "dict[str, Check]" = {"builtin": check_builtin, TABLE_PREFIX: check_table}
"""The sub-caches whose check is not the stored-inputs stat check (``moved_input``)."""

FRESH_CHECKS: "dict[str, Check]" = {TABLE_PREFIX: check_table_env}
"""The checks a request runs on a record inside its window: what a reader treats as
missing with no stamp to show it (a test table whose environment is not this one)."""
