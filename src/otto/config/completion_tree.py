"""Serialise the bootstrapped Typer tree into the shape the completion shim answers from.

Specified in sections 3.3-3.4 of the shim-completion spec.
Runs on the SLOW path only (a cache write), after bootstrap, so resolving
every command real here is a once-per-rewrite cost; the shim never imports
this module.

Typer vendors click: the app's commands are
``typer.core.TyperGroup``/``TyperCommand`` and its parameters
``typer.core.TyperOption``/``TyperArgument``. ``isinstance(x, click.Group)``
against the upstream ``click`` package is ALWAYS False for this app (and
``click`` is not a dependency of otto-sh), so every class test below names
Typer's own classes and every context comes from the command's own
``context_class``. The vendored click's own names come from
:mod:`otto.config._typer`, the one module that reaches into Typer's internals.
"""

# Spec: docs/superpowers/specs/2026-09-04-shim-completion-design.md, sections 3.3-3.4.

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from typer.core import TyperArgument, TyperCommand, TyperGroup, TyperOption

from ..errors import OttoError
from ._typer import attached_position, built_spellings, own_params
from .cache_sections import SHIM_SECTION as SHIM_SECTION  # noqa: PLC0414 — explicit re-export
from .corpus_snapshot import Unreadable
from .corpus_snapshot import observe as _snapshot_observe

if TYPE_CHECKING:
    import os
    from contextlib import AbstractContextManager
    from pathlib import Path

    from ._typer import Command, Context, Parameter
    from .cache_sections import EntryPath, EntryScope
    from .project import Project

_log = logging.getLogger(__name__)

HOST_SCOPED_BY = "host_id"

LeafCandidates = Callable[["Command", "Context"], "list[int]"]
"""What the CLI says covers a command: the indexes of the candidate uses that do, in order.

The uses are ``names["option_candidates"]["uses"]``; ``[]`` for a command
that offers no registered options class's flags."""


@runtime_checkable
class _ScopedGroup(Protocol):
    """What ``otto.cli.expose.HostGroup`` exposes to the serialiser.

    ``HostGroup`` is built by a factory function, not a top-level class, so
    there is no nominal type to import; this structural Protocol lets ``ty``
    narrow ``host``/``cmd`` and type-check ``scoped_names``/``scoped_command``.
    ``verbs_discovered_once`` is the block the views are serialised in: the
    classes' verbs are discovered once for all of them.
    """

    def scoped_names(self, ctx: Any, cls: type) -> list[str]: ...
    def scoped_command(self, ctx: Any, cls: type, cmd_name: str) -> Any: ...
    def builtin_provider(self, cls: type, verb: str) -> str | None: ...
    def verbs_discovered_once(self) -> "AbstractContextManager[None]": ...


@dataclass(frozen=True)
class TreeSerialisation:
    """The serialised tree plus the completers it could not classify."""

    tree: dict[str, Any]
    unregistered: list[str]
    """``"<command path>/<param name>"`` per completer with no ``__completion_source__``."""


def _context(cmd: "Command", name: str, parent: "Context | None") -> "Context":
    """Build a resilient context of the class the command itself uses.

    ``context_settings`` is applied HERE, the way ``make_context`` does
    (``typer/_click/core.py:707-711``), because click applies it there and
    not in ``Context.__init__`` — and the real completion path reaches every
    context through ``make_context`` (``shell_completion._resolve_context``).
    Constructing the context directly without it dropped
    ``help_option_names = ["-h", "--help"]``, which otto sets on the root app
    and on every sub-app, so ``get_help_option_names`` fell back to the
    ``["--help"]`` default and the serialised tree was missing ``-h``
    everywhere (found by the differential: Typer offered ``-h``, the shim did
    not).

    Every context is marked :data:`~otto.pre_lab_scope.WHOLE_UNIVERSE_KEY`:
    the writer records every project's entries, so a group that filters what
    it lists by the invocation's selection lists everything here.
    """
    from ..pre_lab_scope import WHOLE_UNIVERSE_KEY

    extra: dict[str, Any] = {"resilient_parsing": True}
    for key, value in cmd.context_settings.items():
        if key not in extra:
            extra[key] = value
    ctx = type(cmd).context_class(cmd, info_name=name, parent=parent, **extra)
    ctx.meta[WHOLE_UNIVERSE_KEY] = True
    return ctx


def _source_for(
    param: "Parameter", ctx: "Context", where: str, unregistered: list[str]
) -> dict[str, Any]:
    from ._typer import autocompletion_of  # lazy: only a cache write reaches Typer's internals

    fn = autocompletion_of(param)
    if fn is not None:
        declared = getattr(fn, "__completion_source__", None)
        if not isinstance(declared, dict):
            unregistered.append(where)
            return {"kind": "live"}
        source = dict(declared)
        if source.get("lab_scoped"):
            from ..host.builtin_hosts import builtin_host_ids

            source["always"] = list(builtin_host_ids())
        return source
    if not isinstance(param, TyperOption | TyperArgument):
        return {"kind": "none"}  # click's own Parameter.shell_complete offers nothing
    kind = param.type_descriptor
    if kind.is_choice:
        # Typer's own answer to an empty fragment IS the choice list, spelled the
        # way it completes (an Enum by its value); the shell then filters by
        # prefix, lower-cased unless case_sensitive.
        return {
            "kind": "static",
            "values": [item.value for item in param.shell_complete(ctx, "")],
            "case_sensitive": bool(kind.case_sensitive),
        }
    if kind.is_file:
        return {"kind": "echo"}  # a File echoes the fragment (no otto parameter today)
    # A path (like every other type) completes to [] -- a path fragment gets
    # NOTHING from Typer: "none", never "echo".
    return {"kind": "none"}


def _param(
    param: "Parameter", ctx: "Context", where: str, unregistered: list[str]
) -> dict[str, Any] | None:
    if getattr(param, "hidden", False):
        return None
    is_option = isinstance(param, TyperOption)  # a TyperArgument otherwise
    source = _source_for(param, ctx, f"{where}/{param.name}", unregistered)
    return {
        # A TyperArgument's `opts` holds its NAME (['host_id']), not a flag: no flags at all.
        "flags": built_spellings(param),
        "name": param.name,
        "takes_value": not (param.is_flag or param.count) if is_option else True,
        "multiple": bool(param.multiple),
        "nargs": param.nargs,
        "sep": source.get("sep"),
        "source": source,
    }


def param_rows(params: "Sequence[Parameter]") -> "dict[str, dict[str, Any]]":
    """Return each of *params*' completion rows, by parameter name, as a tree node stores them.

    *params* are built parameters (Typer's), read as the parameters of one
    plain command that holds only them: the row is the one a tree node gives
    the same parameter (the one row function, used outside a walk). A hidden
    parameter has no row. A completer that declares no completion source
    gives ``{"kind": "live"}``, as in a tree.
    """
    holder = TyperCommand(name="otto", params=list(params))
    ctx = _context(holder, "otto", None)
    rows = {param.name: _param(param, ctx, "otto", []) for param in params if param.name}
    return {name: row for name, row in rows.items() if row is not None}


def _child(group: TyperGroup, ctx: "Context", name: str, pending_key: str) -> "Command | None":
    # otto's root group resolves only the pending dispatch target real
    # (everything else is a stub, whose parameters would be wrong here).
    # *pending_key* is the ctx.meta key its dispatch reads; the CLI supplies it.
    ctx.meta[pending_key] = [name]
    return group.get_command(ctx, name)


def _node(
    cmd: "Command",
    ctx: "Context",
    name: str,
    where: str,
    unregistered: list[str],
    pending_key: str,
    leaf_candidates: "LeafCandidates | None" = None,
    entry_scope: "EntryScope | None" = None,
    path: "EntryPath" = (),
) -> dict[str, Any]:
    """Serialise one command as a Node.

    A Node's REQUIRED keys are ``name``, ``params``, ``commands`` and ``group``;
    the shim indexes all four and hands over if any is missing. ``scoped_by``
    (and, on the root, ``host_classes``) are the optional ones it reads with
    ``.get``.

    A node's ``params`` are the command's own (``otto.config._typer.own_params``):
    never a flag the command takes only for one invocation. A leaf that
    *leaf_candidates* says is covered also carries ``candidates``, the
    indexes of the uses that cover it (absent when none do), and
    ``candidates_at``, the index in ``params`` where their rows go
    (``otto.config._typer.attached_position``); a node holds no candidate
    row.

    With *entry_scope* (the CLI's ``CliCollectors.entry_scope``), each node
    also carries the scope fields of the entry at its command *path*: who
    owns it (``admission`` / ``owners``) and ``"scoped": false`` when it is
    unscoped. A group's are asked with no callback, a leaf's with its own. A
    child that completes by name only keeps its owner's fields.
    """
    # The command's own parameters: a flag attached for one invocation is not
    # the command's, and is never stored as one.
    own = own_params(cmd, ctx)
    stored = [_param(x, ctx, where, unregistered) for x in own]
    params = [p for p in stored if p]
    commands: dict[str, Any] = {}
    if isinstance(cmd, TyperGroup):  # the test typer._click's _resolve_context descends by
        for sub_name in cmd.list_commands(ctx):
            try:
                sub = _child(cmd, ctx, sub_name, pending_key)
            except OttoError as e:
                # A child that cannot be built (an instruction whose flags
                # clash with the `run` verb's, a `run` options class that does
                # not import) completes by name only, as the completion cache's
                # command list does. Its own dispatch reports why; the rest of
                # the CLI must keep completing.
                _log.debug(f"completion-tree: {where}/{sub_name} completes by name only: {e}")
                commands[sub_name] = {
                    "name": sub_name,
                    "params": [],
                    "commands": {},
                    "group": False,
                    **(entry_scope((*path, sub_name), None) if entry_scope else {}),
                }
                continue
            if sub is None or getattr(sub, "hidden", False):
                continue
            sub_ctx = _context(sub, sub_name, ctx)
            commands[sub_name] = _node(
                sub,
                sub_ctx,
                sub_name,
                f"{where}/{sub_name}",
                unregistered,
                pending_key,
                leaf_candidates,
                entry_scope,
                (*path, sub_name),
            )
    # "group" is the PARSER's shape, not "has subcommands": TyperGroup sets
    # allow_interspersed_args = False (typer/core.py:999) where a leaf TyperCommand
    # inherits click's True (typer/_click/core.py:517), and that one flag decides
    # whether an option-looking word AFTER a positional is parsed as an option at
    # all. A group with no registered subcommands is still a group.
    node = {
        "name": name,
        "params": params,
        "commands": commands,
        "group": isinstance(cmd, TyperGroup),
    }
    if isinstance(cmd, _ScopedGroup):  # otto.cli.expose.HostGroup
        node["scoped_by"] = HOST_SCOPED_BY
    if entry_scope is not None:
        node.update(entry_scope(path, None if isinstance(cmd, TyperGroup) else cmd.callback))
    if leaf_candidates is not None and not isinstance(cmd, TyperGroup):
        covered = leaf_candidates(cmd, ctx)
        if covered:
            node["candidates"] = covered
            # Where the rows go among the stored params: after those the
            # command's function declares, as the attached flags do.
            cut = attached_position(cmd, ctx, own)
            node["candidates_at"] = sum(1 for p in stored[:cut] if p)
    return node


def _host_class_views(
    root: TyperGroup,
    root_ctx: "Context",
    unregistered: list[str],
    pending_key: str,
    leaf_candidates: "LeafCandidates | None" = None,
    entry_scope: "EntryScope | None" = None,
) -> dict[str, Any]:
    """Serialise each host class's verb menu as ``{class name: {verb: Node}}``.

    Each verb is the command ``otto host <id> <verb>`` resolves to for a host
    of that class, serialised by :func:`_node` at the path ``("host", verb)``
    with the same *leaf_candidates* and *entry_scope* the tree's leaves get:
    a covered verb carries ``candidates`` and ``candidates_at`` as a tree
    leaf does, so a TAB on a known host id offers the covering flags. A
    verb the class inherits unchanged from a built-in class
    (``HostGroup.builtin_provider``) also names that class, ``"inherits"``,
    so a TAB that never imports the class resolves the verb through the
    built-in class's real command.

    Each class's verbs are discovered once for the whole walk
    (``HostGroup.verbs_discovered_once``): the menus, the commands and the
    inheritance question all ask every class again for each verb.
    """
    from ..host.os_profile import HOST_CLASSES
    from ..registry import resolved

    host = _child(root, root_ctx, "host", pending_key)
    if host is None or not isinstance(host, _ScopedGroup):
        return {}
    host_ctx = _context(host, "host", root_ctx)
    views: dict[str, Any] = {}
    with host.verbs_discovered_once():
        for class_name, entry in HOST_CLASSES.items():  # builtins + every register_host_class()
            cls = resolved(entry.cls)
            verbs: dict[str, Any] = {}
            for verb in host.scoped_names(host_ctx, cls):
                cmd = host.scoped_command(host_ctx, cls, verb)
                if cmd is None or getattr(cmd, "hidden", False):
                    continue
                where = f"host<{class_name}>/{verb}"
                verb_ctx = _context(cmd, verb, host_ctx)
                verbs[verb] = _node(
                    cmd,
                    verb_ctx,
                    verb,
                    where,
                    unregistered,
                    pending_key,
                    leaf_candidates=leaf_candidates,
                    entry_scope=entry_scope,
                    path=("host", verb),
                )
                provider = host.builtin_provider(cls, verb)
                if provider is not None and provider != class_name:
                    verbs[verb]["inherits"] = provider
            views[class_name] = verbs
    return views


def serialize_tree(
    cli: "Command",
    *,
    pending_key: str,
    leaf_candidates: "LeafCandidates | None" = None,
    entry_scope: "EntryScope | None" = None,
) -> TreeSerialisation:
    """Serialise the CLI as Nodes plus per-host-class verb views, every completer classified.

    *cli* is ``typer.main.get_command(app)``, a ``TyperGroup`` for otto.
    *pending_key* is the ``ctx.meta`` key the root group's dispatch reads
    (``otto.cli.main.PENDING_SUBCMD_ARGS_KEY``): set to a child's name, it
    makes the group resolve that child for real instead of as a stub.
    *leaf_candidates* names, for each leaf, the candidate uses that cover it
    (the CLI supplies it, ``otto.config.cache_sections.CliCollectors``); a
    covered leaf's node, a host-class view's verb included, records them as
    ``candidates``. Without it no node has ``candidates``. *entry_scope*
    gives each node its scope fields (``_node``;
    ``CliCollectors.entry_scope``); without it no node has them.
    """
    unregistered: list[str] = []
    ctx = _context(cli, "otto", None)
    tree = _node(cli, ctx, "otto", "otto", unregistered, pending_key, leaf_candidates, entry_scope)
    views = (
        _host_class_views(cli, ctx, unregistered, pending_key, leaf_candidates, entry_scope)
        if isinstance(cli, TyperGroup)
        else {}
    )
    tree["host_classes"] = views
    return TreeSerialisation(tree=tree, unregistered=unregistered)


UNREADABLE_SIZE = "unreadable"
"""The size slot of a stored triple whose path could not be stat'ed (not absent).

``[path, None, "unreadable"]``, beside ``[path, None, None]`` for an absent
path. A string where every real triple has an int, so it can never equal a
size, and a ``None`` mtime, so a shim from before the split still reads it as
"not there". Mirrored as ``otto._shim_complete.UNREADABLE_SIZE`` (pinned by
tests/unit/shim/test_differential.py)."""


def stat_triple(path: "Path") -> list[Any]:
    """``[path, mtime_ns, size]``; ``[path, None, None]`` absent; ``[path, None, "unreadable"]``.

    The same facts and the same three classes
    (:func:`otto.config.corpus_snapshot.classify`) that
    :func:`otto.config.completion_cache.hash_file` folds into a digest, stored
    plainly so a reader can compare them without hashing.
    """
    return _triple_of(path, _snapshot_observe(path))


def _triple_of(path: "Path", st: "os.stat_result | Unreadable | None") -> list[Any]:
    """Return the :func:`stat_triple` shape for an observation already in hand."""
    if st is None:
        return [str(path), None, None]
    if isinstance(st, Unreadable):
        return [str(path), None, UNREADABLE_SIZE]
    return [str(path), st.st_mtime_ns, st.st_size]


def _build_inventory(projects: "list[Project]") -> Any:
    """Return the process inventory view, or ``None`` when it holds no inventory."""
    from ..inventory.config import build_inventory_view

    view = build_inventory_view(projects=projects)
    return view if view.names() else None


def inventory_block(projects: "list[Project]") -> dict[str, Any]:
    """Return the process inventory view's freshness as the shim can check it (spec §3.2).

    ``none`` without an inventory; ``stat`` with the view's ``stat_paths()``
    (every named inventory's files, ``default``'s alone in a view holding
    only it); ``opaque`` when any inventory names no files, or resolving or
    stat-ing failed.
    """
    from ..inventory.protocol import SupportsStatPaths

    try:
        inventory = _build_inventory(projects)
        if inventory is None:
            return {"kind": "none"}
        # Also covers a third-party stat_paths() that raises: neither a broken
        # declaration nor a broken backend may ever abort the cache write.
        paths = inventory.stat_paths() if isinstance(inventory, SupportsStatPaths) else None
    except Exception:  # noqa: BLE001 — be safe regardless of what failed above
        return {"kind": "opaque"}
    if paths is None:
        return {"kind": "opaque"}
    return {"kind": "stat", "files": [stat_triple(p) for p in paths]}


def build_shim_payload(
    projects: "list[Project]",
    *,
    app: Any,
    pending_key: str,
    leaf_candidates: "LeafCandidates | None" = None,
    entry_scope: "EntryScope | None" = None,
) -> dict[str, Any]:
    """Everything the shim needs to validate and answer, from the bootstrapped app (spec §3).

    *app* is the root Typer app, *pending_key* the ``ctx.meta`` key its
    dispatch reads, *leaf_candidates* what covers each leaf and
    *entry_scope* each node's scope fields (:func:`serialize_tree`). The CLI
    supplies all four
    (``otto.cli.main._completion_collectors``), because ``otto.config`` never
    imports the CLI. ``keys`` are the ``names``
    section's key paths as stat triples, its lab key paths included (computed
    here, after init), plus the shim-only keys: each project's ``.otto/``
    (:func:`~otto.config.cache_sections.shim_only_key_paths`) and the user
    settings file; ``tables`` are the projects whose per-file test tables a
    test-name TAB reads (their ``root``, the key each table is stored
    under), in order. The tables themselves are not read here: only a pytest
    collection writes them.
    """
    import typer

    from .cache_sections import section_by_name, shim_only_key_paths, writer_key_paths
    from .user_settings import user_settings_path, user_settings_stat

    tree = serialize_tree(
        typer.main.get_command(app),
        pending_key=pending_key,
        leaf_candidates=leaf_candidates,
        entry_scope=entry_scope,
    ).tree
    names = section_by_name("names")
    # The user settings file is a SHIM-only key path (the names digest folds it
    # in through the shared tail instead): the shim cannot read TOML, so it
    # compares the file's stat. Both sides take that stat from the settings
    # load's one memoized observation, so they cannot disagree about the file.
    # Each project's .otto/ is shim-only too: a reader's discovery lists it,
    # and the shim, which never discovers, stats it instead.
    settings_path = user_settings_path()
    triples = [
        _triple_of(p, user_settings_stat()) if p == settings_path else stat_triple(p)
        for p in sorted(
            {*writer_key_paths(names, projects), *shim_only_key_paths(projects), settings_path}
        )
    ]
    return {
        "keys": triples,
        "tables": [str(project.root) for project in projects],
        "inventory": inventory_block(projects),
        "tree": tree,
    }
