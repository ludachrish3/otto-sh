"""Shared shell-completion helpers used across CLI subapps.

Host-id completion must be lab-scoped everywhere host ids are accepted —
``otto host``, ``otto tunnel add --hosts``, ``otto docker --parent`` (issue
#138) — so the lab-selection walk and the cache-then-live host-id resolution
live here rather than in any one subapp.
"""

import functools
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

import typer

if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import ModuleType

    from ..config.project import Project

_F = TypeVar("_F", bound=Callable[..., Any])


def completion_source(**source: Any) -> Callable[[_F], _F]:
    """Declare how a completer's answer can be reproduced WITHOUT calling it.

    The completion shim (``otto._shim_complete``) answers a warm TAB from the
    cache alone, so every completer must say, in data, which payload key it
    reads and how it filters (spec §3.4). The tree serialiser
    (:mod:`otto.config.completion_tree`) copies this dict into the cached
    tree; a completer WITHOUT one is serialised ``live`` — a hand-over — and
    ``tests/unit/config/test_completion_tree.py`` fails by name, so a new
    completer cannot silently become a slow TAB. Change the completer's
    filter and this declaration together, or the shim's answer will differ
    from Typer's — the differential test is the net.

    Typer's ``compat_autocompletion`` wrapper additionally keeps only the
    values that start with the fragment; every source kind the shim knows
    filters by prefix already, so that extra filter is a no-op it mirrors
    for free.
    """

    def mark(fn: _F) -> _F:
        # Decorator attribute, read by the tree serialiser (otto.config.completion_tree).
        fn.__completion_source__ = dict(source)  # ty: ignore[missing-attribute]
        return fn

    return mark


def selected_lab_names(ctx: typer.Context) -> list[str]:
    """Return the lab(s) selected for this completion, or ``[]`` if none.

    ``-l``/``--lab`` (and its ``OTTO_LAB`` envvar) are declared on the *root*
    ``otto`` callback, not on the sub-group whose context the completer
    receives; :func:`otto.cli.invoke.scope_selection`, the selection's one
    reader, reads them from the root context, where click has put them
    (already split) even during resilient (completion) parsing.
    """
    from .invoke import scope_selection

    return list(scope_selection(ctx).labs)


def offered_values(
    ctx: typer.Context,
    key: str,
    values: Iterable[str],
    *,
    qualifier: "str | None" = None,
    projects: "Callable[[], Sequence[Project]] | None" = None,
) -> list[str]:
    """Return the payload *values* of ``names`` key *key* the invocation *ctx* offers, in order.

    THE filter of an owned payload's TAB (each key of
    ``otto.config.completion_cache.PAYLOAD_OWNERS``): a value is offered
    when it is unowned (no owner, or the user file's ``None``) or one of its
    owners takes part in the walk (:data:`~otto.pre_lab_scope.ADMIT_WALK`
    under :func:`~otto.cli.invoke.offered_scope`), through the menus' own
    loop, :func:`~otto.cli.invoke.offered_names`. *values* come back as
    they are when :func:`payloads_filtered` says nothing is filtered.

    The owners are the installed cache's ``owners[key]`` (validated before it
    was installed: an ``owners`` missing an owned key is not installed), one
    level down under *qualifier* for a nested key (a service's use-case);
    with no cache, that key's attributed enumeration alone, over *projects*
    (the composed projects when not given; a completer that must not run
    init code passes discovery's).
    """
    from .invoke import offered_names

    listed = list(values)
    if not payloads_filtered(ctx):
        return listed
    from ..instruction_catalog import InstructionAdmission
    from ..pre_lab_scope import ADMIT_WALK

    owners = _payload_owners(key, qualifier, projects)

    def admission_of(value: str) -> "InstructionAdmission | None":
        named = owners.get(value)
        return InstructionAdmission(ADMIT_WALK, list(named)) if named else None

    return offered_names(ctx, listed, admission_of)


def _payload_owners(
    key: str, qualifier: "str | None", projects: "Callable[[], Sequence[Project]] | None"
) -> "dict[str, list[str | None]]":
    """Return *key*'s owner map, under *qualifier* when given: the cache's, else its collector's.

    An installed cache's ``owners`` holds every owned key
    (``otto.pre_lab_scope.valid_owners``), so it is read as it is.
    """
    from ..registry import get_completion_names

    cached = (get_completion_names() or {}).get("owners")
    if isinstance(cached, dict):
        table = cached[key]
    else:
        from ..config.completion_cache import PAYLOAD_OWNERS

        if projects is None:
            from ..declared import get_projects

            projects = get_projects
        table = PAYLOAD_OWNERS[key](projects())
    if qualifier is not None:
        table = table.get(qualifier, {})
    return table if isinstance(table, dict) else {}


def payloads_filtered(ctx: typer.Context) -> bool:
    """Say whether the invocation *ctx* filters what its projects declare: payloads, test names.

    THE gate of :func:`offered_values` and :func:`offered_roots` (the shim's
    ``_filtering`` mirrors it): something can be dropped
    (:func:`~otto.cli.invoke.offered_scope` keeps a set: a ``-l``,
    ``OTTO_LAB`` or ``-E``) and the command is scoped
    (:func:`~otto.cli.invoke.scoping_applies`: not ``scoped=False``, nor
    ``__cli_scoped__ = False``).
    """
    from .invoke import offered_scope, scoping_applies

    return offered_scope(ctx).kept is not None and scoping_applies(ctx)


def offered_roots(ctx: typer.Context) -> "list[str] | None":
    """Return the roots of the projects whose tests the invocation *ctx* offers; ``None``: all.

    :func:`~otto.cli.invoke.kept_roots` (the projects the walk visits: a
    test belongs to the project whose table holds it), or ``None`` when
    :func:`payloads_filtered` says nothing is filtered, as :func:`offered_values`.
    """
    from .invoke import kept_roots

    return kept_roots(ctx) if payloads_filtered(ctx) else None


def lab_scoped_host_ids(ctx: typer.Context) -> list[str]:
    """Every completable host id, scoped to the selected lab when one is chosen.

    When ``-l``/``--lab``/``OTTO_LAB`` names a lab, only that lab's hosts are
    returned (plus the always-present built-in hosts like ``local``); with no
    lab selected, the whole fleet is returned.

    Prefers the completion-cache entry populated by the slow path (same file
    that backs suite/instruction completion, wiped by ``otto cache clear``).
    Falls through to a live ``lab.json`` scan on cache miss so first-run
    completion still works. A declared container id is offered only while a
    project declaring it takes part (:func:`offered_values`, key ``hosts``);
    a physical or built-in host is unowned, so always.
    """
    return offered_values(ctx, "hosts", _host_ids_in_lab(ctx))


def _host_ids_in_lab(ctx: typer.Context) -> list[str]:
    """Every host id the selected labs (else the fleet) hold, before any project is dropped."""
    # The composition root: importing it installs the initiator that composes
    # the projects this reads (spec 2026-10-11 placement-and-phases §3.12).
    from .. import bootstrap

    del bootstrap
    from ..config.completion_cache import collect_host_ids
    from ..declared import get_projects
    from ..registry import get_completion_names

    labs = selected_lab_names(ctx)
    cached = get_completion_names()

    if labs:
        # Lab selected → offer only that lab's hosts. Prefer the per-lab cache
        # map; fall through to a live, lab-scoped scan on cache miss. The
        # built-in hosts belong to every lab, so seed them here (the buckets
        # store pure membership) — matching collect_host_ids' live behaviour.
        by_lab = cached.get("hosts_by_lab") if cached is not None else None
        if isinstance(by_lab, dict):
            from ..host.builtin_hosts import builtin_host_ids

            return sorted(
                set(builtin_host_ids()).union(
                    *(by_lab.get(lab, []) for lab in labs),
                )
            )
        return collect_host_ids(get_projects(), lab_names=labs)
    if cached is not None and isinstance(cached.get("hosts"), list):
        return list(cached["hosts"])
    return collect_host_ids(get_projects())


@dataclass(frozen=True)
class HostGroupRequest:
    """What ``otto host`` was given before the verb: the host id and any ``--term``."""

    host_id: str
    term: str | None


def host_group_request(ctx: typer.Context) -> HostGroupRequest:
    """Return the ``host_id`` and ``--term`` on ``otto host``, or ``HostGroupRequest("", None)``.

    The group callback returns early under ``ctx.resilient_parsing``, so
    ``ctx.meta`` is empty during completion and this walk — depth-capped and
    mock-tolerant — is the only source. Each key is taken from the innermost
    context carrying it.
    """
    found: dict[str, object] = {}
    node: object = ctx
    for _ in range(25):
        if node is None:
            break
        params = getattr(node, "params", None)
        if isinstance(params, dict):
            for key in ("host_id", "term"):
                if key not in found and key in params:
                    found[key] = params[key]
        node = getattr(node, "parent", None)
    host_id = found.get("host_id")
    term = found.get("term")
    host = host_id if isinstance(host_id, str) else ""
    scoped_term = term if isinstance(term, str) and term else None
    return HostGroupRequest(host_id=host, term=scoped_term)


def filter_logins(
    entries: list[dict[str, Any]], *, flavour: str, term: str | None, incomplete: str
) -> list[str]:
    """Return the logins a verb offers from one host's ``logins_by_host`` entries, sorted.

    ``flavour="direct"`` drops proxied logins (what ``has_direct_cred`` refuses);
    a typed *term* keeps only creds scoped to it or unscoped (what ``cred_for``
    selects). A login may appear under several protocol-scoped entries — one
    entry per login in the result. The shim (``otto._shim_complete._host_logins``)
    mirrors this function — change both, and the differential test is the net.
    """
    out = []
    for e in entries:
        if flavour == "direct" and e.get("proxy"):
            continue
        protocols = e.get("protocols") or []
        if term and protocols and term not in protocols:
            continue
        login = str(e.get("login", ""))
        if login and login.startswith(incomplete):
            out.append(login)
    return sorted(set(out))


def host_user_completer(flavour: str) -> Callable[[typer.Context, str], list[str]]:
    """Build the ``--user`` completer for one verb flavour (``"any"`` or ``"direct"``).

    Cache-then-live like every neighbour: the ``logins_by_host`` snapshot,
    else :func:`~otto.config.completion_cache.collect_logins_by_host` — both
    data-only, neither builds a host.
    """

    @completion_source(
        kind="payload",
        key="logins_by_host",
        host_scoped=True,
        term_scoped=True,
        flavour=flavour,
        sort=True,
    )
    def _complete(ctx: typer.Context, incomplete: str) -> list[str]:
        # The composition root: importing it installs the initiator that composes
        # the projects this reads (spec 2026-10-11 placement-and-phases §3.12).
        from .. import bootstrap

        del bootstrap
        from ..config.completion_cache import collect_logins_by_host
        from ..declared import get_projects
        from ..registry import get_completion_names

        request = host_group_request(ctx)
        if not request.host_id:
            return []
        cached = get_completion_names()
        by_host = cached.get("logins_by_host") if cached is not None else None
        if not isinstance(by_host, dict):
            by_host = collect_logins_by_host(get_projects())
        entries = by_host.get(request.host_id, [])
        return filter_logins(
            entries if isinstance(entries, list) else [],
            flavour=flavour,
            term=request.term,
            incomplete=incomplete,
        )

    return _complete


def declaring_modules() -> "Iterator[ModuleType]":
    """Yield, one import at a time, every module that declares a completer with a source.

    Each module-level completer of these declares :func:`completion_source`;
    :func:`completer_for_source` looks a cached source up among them the
    first time a TAB completes that source's values, never when a stub is
    built, and stops importing at the module that holds it.
    ``tests/unit/cli/test_completer_for_source.py`` holds this list to every
    such completer in ``otto.cli``: one declared elsewhere fails it by name.
    """
    from . import main

    yield main
    from . import host

    yield host
    from . import docker

    yield docker
    from . import inventory

    yield inventory
    from . import link

    yield link
    from . import test

    yield test
    from . import tunnel

    yield tunnel


_RECOMPUTED_KEYS = frozenset({"links"})
"""``payload`` keys whose otto completer recomputes its answer from the projects.

``otto.cli.link._link_completer`` reads the projects, not the cached key, so it
would bootstrap a warm TAB; a stub over one of these offers nothing, as it
did before #1504."""

_SERIALISED_ONLY = ("always",)
"""Keys the tree serialiser adds to a declared source (``otto.config.completion_tree``)."""


def _as_cached(source: "dict[str, Any]") -> str:
    """*source* as the cache stores it, less the serialiser's keys: one key per source.

    JSON, as the cache writes it (a tuple a declaration holds reads back as a
    list), so a declaration and its cached row compare equal.
    """
    import json

    return json.dumps(
        {k: v for k, v in source.items() if k not in _SERIALISED_ONLY}, sort_keys=True
    )


@functools.cache
def _declared_completer(key: str) -> "Callable[[typer.Context, str], list[str]] | None":
    """Return the otto completer whose declared source is *key*, or ``None``.

    *key* is a source as :func:`_as_cached` writes it.

    Imports :func:`declaring_modules` in order until one holds it; once per
    source per process.
    """
    import json

    declared = json.loads(key)
    if declared.get("key") == "logins_by_host" and isinstance(declared.get("flavour"), str):
        built = host_user_completer(declared["flavour"])
        return built if _as_cached(built.__completion_source__) == key else None  # ty: ignore[missing-attribute] — set by completion_source
    for module in declaring_modules():
        for fn in vars(module).values():
            source = getattr(fn, "__completion_source__", None)
            if callable(fn) and isinstance(source, dict) and _as_cached(source) == key:
                return fn
    return None


def completer_for_source(
    source: "dict[str, Any] | None",
) -> "Callable[[typer.Context, str], list[str]] | None":
    """Return the completer that answers a cached row's *source*, or ``None``.

    The inverse of :func:`completion_source`, for a parameter the fast path
    rebuilds from the cache (``otto.config.completion_stubs``): its row keeps
    only the source, so the stub completes its values as the live parameter
    does, and as the shim does from the same row (#1504, #1385).

    - ``static`` (a choice's values, or a declared list): the shim's own
      reading, ``otto._shim_complete.static_values``.
    - ``echo``: the fragment itself.
    - ``payload`` and ``observed``: otto's completer that declares that
      source, or one its factory rebuilds (``--user``'s
      :func:`host_user_completer`). It is looked up when the TAB first asks
      for the values, so building a stub imports nothing; a source no otto
      completer declares then offers nothing. Each reads the cache's
      ``names`` section, as the shim does.
      A ``payload`` key in :data:`_RECOMPUTED_KEYS` gives ``None``, and a
      ``live_past_sep`` source offers nothing past its separator (the shim
      hands those over): both completers would read the projects there.
      Like Typer's own wrapper of an ``autocompletion`` completer, only the
      words the fragment prefixes are kept.
    - ``tests`` and ``markers``: ``None``. Their completers read the
      projects' collected-test tables, which takes a bootstrap, and a warm
      TAB on a rebuilt stub never runs a project's init module.
    - ``none``, ``live``, or anything else: ``None``. A ``live`` completer is
      a project's or plugin's own function, which a warm TAB never imports,
      so it offers nothing there.
    """
    if not isinstance(source, dict):
        return None
    kind = source.get("kind")
    if kind == "static":
        frozen = dict(source)

        def _static(ctx: typer.Context, incomplete: str) -> list[str]:  # noqa: ARG001 — Typer's completer signature
            from .._shim_complete import static_values

            return static_values(frozen, incomplete)

        return _static
    if kind == "echo":

        def _echo(ctx: typer.Context, incomplete: str) -> list[str]:  # noqa: ARG001 — Typer's completer signature
            return [incomplete]

        return _echo
    if kind not in ("payload", "observed"):
        return None
    if kind == "payload" and source.get("key") in _RECOMPUTED_KEYS:
        return None
    key = _as_cached(source)
    sep = source.get("sep") if source.get("live_past_sep") else None

    def _declared(ctx: typer.Context, incomplete: str) -> list[str]:
        if sep and sep in incomplete:
            return []
        found = _declared_completer(key)
        words = found(ctx, incomplete) if found is not None else []
        return [word for word in words if word.startswith(incomplete)]

    return _declared
