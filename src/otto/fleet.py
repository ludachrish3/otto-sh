"""Fleet host access and host-dispatch helpers for the active lab."""

import logging
import re
from collections.abc import Awaitable, Callable, Iterator
from typing import (
    TYPE_CHECKING,
    Any,
    TypeVar,
)

from .host.options import DEFAULT_COMMAND_TIMEOUT

if TYPE_CHECKING:
    from typing_extensions import Unpack

    from .config.project import Project
    from .host.host import Host
    from .host.remote_host import RemoteHost
    from .host.unix_host import UnixHost
    from .lab_view import LabView
    from .result import Results
    from .run_context import HostOverrides

T = TypeVar("T")

logger = logging.getLogger(__name__)


def all_hosts(
    *,
    pattern: re.Pattern[str] | None = None,
    filter: "Callable[[Host], bool] | None" = None,  # noqa: A002 — the public name the walks share (WALK_SELECTION)
    include_containers: bool = False,
    include_local: bool = False,
    allow_empty: bool = True,
    **overrides: "Unpack[HostOverrides]",
) -> "Iterator[Host]":
    """Yield this run's fleet of interest, optionally narrowed by a filter function or an id regex.

    This is the *fleet* generator: it yields every network-reached
    :class:`~otto.host.remote_host.RemoteHost` the active project universe
    admits — both :class:`~otto.host.unix_host.UnixHost`
    (SSH/telnet to a shell) and :class:`~otto.host.embedded_host.EmbeddedHost` (telnet to an RTOS
    console). :class:`~otto.host.docker_host.DockerContainerHost` entries are skipped by default
    because containers aren't operated on as part of the host fleet
    (e.g. ``otto monitor``, coverage collection); containers remain
    reachable for targeted use via tab completion and ``get_host``.
    Pass ``include_containers=True`` to yield container hosts as well.

    The base set is NOT the whole loaded lab: it is the union of the
    ``[project]`` universes the run's projects declared (spec §6), re-derived
    live per walk. When no project declares ``[project]`` it *is* the whole
    loaded lab, so product-less projects see no change. Everything here
    delegates to :meth:`otto.context.OttoContext.all_hosts`, which owns the
    rules and their loud failures — see it for the empty-fleet and
    empty-selection errors, and for the order the selection options apply in:
    the scoped base set, then *pattern*, then the membership flags, then
    *filter*.

    The built-in ``local`` host (the machine otto itself runs on, injected
    into every lab for targeted ``otto host local`` use) is likewise NOT part
    of the fleet: a deploy/monitor/coverage sweep must never silently operate
    on the runner. It stays reachable via ``get_host("local")``; pass
    ``include_local=True`` to opt it into fleet iteration.

    Args:
        pattern: The id-regex shorthand: a compiled regex matched against each host's ``id`` via
            ``pattern.fullmatch()`` — never ``search`` (D6), so ``sensor``
            does not select ``sensor-1``; write ``sensor.*``. A pattern that
            fullmatches none of the base set yields nothing, as does one whose
            every match ``include_containers``/``include_local`` holds back;
            with ``allow_empty=False`` both raise
            :class:`~otto.config.scope.EmptySelectionError` instead (the
            second names the flag instead of the regex). When *None*
            (the default), the whole base set is yielded.
        filter: A host predicate, ``filter(host) -> bool``, called with each
            host the rules above leave, exactly as it would be yielded; the
            walk keeps the hosts it returns a true value for. It can read any
            attribute of the host (its class, products, resources, lab or id).
            It is called lazily, as the walk yields; with ``allow_empty=False``
            it is called once for every candidate host before the walk yields
            its first host, so it must not depend on the walk's progress. A
            filter that rejects every host that reached it yields nothing, or
            with ``allow_empty=False`` raises
            :class:`~otto.config.scope.EmptySelectionError`. Both *pattern*
            and *filter* may be given; a host must pass both.
        include_containers: When ``True``, also yield
            :class:`~otto.host.docker_host.DockerContainerHost` entries. Defaults to ``False``.
        include_local: When ``True``, also yield the built-in ``local`` host.
            Defaults to ``False``.
        allow_empty: When ``True`` (the default), an empty selection yields nothing. When
            ``False``, it raises :class:`~otto.config.scope.EmptySelectionError`.
        **overrides: The per-call host overrides of
            :class:`~otto.context.HostOverrides` — ``term`` / ``transfer``
            to switch the active protocol, and the ``*_options`` tables. When
            supplied, each yielded host is a fresh
            :func:`dataclasses.replace`-style copy whose corresponding
            ``*_options`` field is replaced by the caller's instance
            (wholesale replacement, not per-key merge). The new host has
            a fresh :class:`~otto.host.connections.ConnectionManager` constructed with the
            override options, so the override values shape whichever
            connection opens first. Stored hosts in ``lab.hosts`` are
            untouched. Override keys that don't correspond to a field on
            a given host are silently dropped — e.g. ``ssh_options`` is
            ignored for an :class:`~otto.host.embedded_host.EmbeddedHost`, which only carries
            ``telnet_options``. When no applicable overrides remain, the
            stored instance is yielded as-is so identity is preserved.
            Hop resolution is internal and is *not* affected by overrides.

    Yields:
        Host: Each matching :class:`~otto.host.host.Host`: a
        :class:`~otto.host.unix_host.UnixHost` or
        :class:`~otto.host.embedded_host.EmbeddedHost` from the lab
        configuration, and with the flags a container or the built-in
        ``local`` host. Code that needs a ``RemoteHost``-only attribute
        walks :func:`all_remote_hosts` instead.

    Examples:
        Narrow the fleet with a filter function (see :doc:`/extend/python-library`
        for a runnable, in-memory example)::

            routers = list(all_hosts(filter=lambda h: h.id.startswith("router")))

        Or by id pattern — a FULL match, so the trailing ``.*`` is what makes
        this a prefix::

            import re

            matched = list(all_hosts(pattern=re.compile(r"test2.*")))
    """
    from .run_context import get_context

    yield from get_context().all_hosts(
        pattern=pattern,
        filter=filter,
        include_containers=include_containers,
        include_local=include_local,
        allow_empty=allow_empty,
        **overrides,
    )


def all_remote_hosts(
    *,
    pattern: re.Pattern[str] | None = None,
    filter: "Callable[[RemoteHost], bool] | None" = None,  # noqa: A002 — the public name the walks share (WALK_SELECTION)
    allow_empty: bool = True,
    **overrides: "Unpack[HostOverrides]",
) -> "Iterator[RemoteHost]":
    """Yield the hosts :func:`all_hosts` yields that are remote hosts, typed ``RemoteHost``.

    The same walk as :func:`all_hosts`, typed ``Iterator[RemoteHost]``: a
    caller that reads a ``RemoteHost``-only attribute (``ip``, ``creds``,
    ``lab_entry``) needs no ``isinstance`` at the call site. Over the default
    fleet, which is already all ``RemoteHost``, it yields exactly what
    :func:`all_hosts` yields for the same input. Everything here delegates to
    :meth:`otto.context.OttoContext.all_remote_hosts`, which forwards the
    selection to :meth:`otto.context.OttoContext.all_hosts` and narrows what
    comes back, so the two walks cannot disagree about which hosts a
    selection names.

    There is no ``include_containers`` or ``include_local``: a container and
    the built-in ``local`` host are not ``RemoteHost`` instances. Walk them with
    :func:`all_hosts`.

    Args:
        pattern: Compiled id regex, fullmatched as in :func:`all_hosts`.
        filter: A ``RemoteHost`` predicate, ``filter(host) -> bool``, applied
            last and lazily as in :func:`all_hosts`; it is only ever called
            with a ``RemoteHost``.
        allow_empty: When ``True`` (the default), an empty selection yields
            nothing. When ``False``, it raises
            :class:`~otto.config.scope.EmptySelectionError`: :func:`all_hosts`'s
            own error for a pattern that matched nothing or a filter that
            rejected every host it was given, and, when the hosts the
            selection named were all containers or ``local``, an error whose
            ``narrowed_to`` is ``"RemoteHost"`` and whose message points at
            :func:`all_hosts`' flags.
        **overrides: The per-call host overrides, as in :func:`all_hosts`.

    Yields:
        RemoteHost: Each matching :class:`~otto.host.unix_host.UnixHost` or
        :class:`~otto.host.embedded_host.EmbeddedHost`.

    Examples:
        Read a ``RemoteHost``-only attribute with no ``isinstance``::

            addresses = {h.id: h.ip for h in all_remote_hosts()}
    """
    from .run_context import get_context

    yield from get_context().all_remote_hosts(
        pattern=pattern,
        filter=filter,
        allow_empty=allow_empty,
        **overrides,
    )


async def do_for_all_hosts(
    method: Callable[..., Awaitable[T]],
    *args: Any,
    pattern: re.Pattern[str] | None = None,
    filter: "Callable[[Host], bool] | None" = None,  # noqa: A002 — the public name the walks share (WALK_SELECTION)
    concurrency: "bool | None" = None,
    include_containers: bool = False,
    include_local: bool = False,
    allow_empty: bool = True,
    **kwargs: Any,
) -> dict[str, T | BaseException]:
    """Call an async host method on every matching host.

    The hosts are exactly the ones :func:`all_hosts` yields for the same
    selection options; this function forwards them to it and selects nothing
    itself.

    If the caller is cancelled during concurrent execution, otto cancels
    each host call repeatedly until it stops. Shield any cleanup that must
    finish from repeated cancellation.

    Args:
        method: Async callable called as ``method(host, *args, **kwargs)``
            with each :class:`~otto.host.host.Host` the walk yields, e.g. an
            unbound method such as ``UnixHost.exec``.
        *args: Positional arguments forwarded to *method* after the host.
        pattern: Compiled id regex, forwarded to :func:`all_hosts`.
        filter: Host predicate, forwarded to :func:`all_hosts`. Like every
            name in ``otto.run_context.WALK_SELECTION`` it is the walk's own
            and never reaches *method*.
        concurrency: ``True`` runs all calls at once, ``False`` one host
            after another. ``None`` (the default) follows the run's
            ``concurrency`` setting (``--concurrency/--no-concurrency``,
            on unless turned off). Either way a host's exception is its
            value in the mapping.
        include_containers: Forwarded to :func:`all_hosts`. When
            ``False`` (default), container hosts are excluded.
        include_local: Forwarded to :func:`all_hosts`. When ``False``
            (default), the built-in ``local`` runner host is excluded.
        allow_empty: Forwarded to :func:`all_hosts`.
        **kwargs: The per-call host overrides of
            :class:`~otto.context.HostOverrides` go to :func:`all_hosts`
            (see its docstring for semantics); every other keyword is
            forwarded to *method*.

    Returns:
        A dict keyed by host ID.  Values are the return of *method*,
        or a :class:`BaseException` if that host's call failed.

    Examples:
        Call an unbound async method on every matching host::

            from otto.host import UnixHost

            results = await do_for_all_hosts(
                UnixHost.exec,
                "uname -a",
                filter=lambda h: h.id.startswith("router"),
            )
    """
    from .run_context import get_context

    return await get_context().do_for_all_hosts(
        method,
        *args,
        pattern=pattern,
        filter=filter,
        concurrency=concurrency,
        include_containers=include_containers,
        include_local=include_local,
        allow_empty=allow_empty,
        **kwargs,
    )


async def run_on_all_hosts(
    cmds: list[str] | str,
    *,
    pattern: re.Pattern[str] | None = None,
    filter: "Callable[[Host], bool] | None" = None,  # noqa: A002 — the public name the walks share (WALK_SELECTION)
    concurrency: "bool | None" = None,
    timeout: float = DEFAULT_COMMAND_TIMEOUT,
    include_containers: bool = False,
    include_local: bool = False,
    allow_empty: bool = True,
    **overrides: "Unpack[HostOverrides]",
) -> "dict[str, Results | BaseException]":
    """Run commands on every matching host via :meth:`~otto.host.host.BaseHost.run`.

    Convenience wrapper around :func:`do_for_all_hosts` for the most
    common use case; the selection options are forwarded to it unchanged.

    Args:
        cmds: Command string or list of command strings.
        pattern: Compiled id regex, forwarded to :func:`all_hosts`.
        filter: Host predicate, forwarded to :func:`all_hosts`.
        concurrency: ``True`` runs all hosts at once, ``False`` one host
            after another. ``None`` (the default) follows the run's
            ``concurrency`` setting (``--concurrency/--no-concurrency``).
        timeout: Per-host timeout forwarded to ``run``. Defaults to
            :data:`~otto.host.host.DEFAULT_COMMAND_TIMEOUT`.
        include_containers: Forwarded to :func:`do_for_all_hosts`. When
            ``False`` (default), container hosts are excluded.
        include_local: Forwarded to :func:`do_for_all_hosts`. When ``False``
            (default), the built-in ``local`` runner host is excluded.
        allow_empty: Forwarded to :func:`all_hosts`.
        **overrides: The per-call host overrides of
            :class:`~otto.context.HostOverrides`, forwarded to
            :func:`do_for_all_hosts`.

    Returns:
        A dict keyed by host ID.  Values are :class:`~otto.result.Results` instances,
        or a :class:`BaseException` if that host's call failed.

    Examples:
        Run a command on every matching host::

            results = await run_on_all_hosts("uname -a")

        Or only on the hosts a filter function selects::

            results = await run_on_all_hosts("nvidia-smi", filter=lambda h: "gpu" in h.resources)
    """
    from .run_context import get_context

    return await get_context().run_on_all_hosts(
        cmds,
        pattern=pattern,
        filter=filter,
        concurrency=concurrency,
        timeout=timeout,
        include_containers=include_containers,
        include_local=include_local,
        allow_empty=allow_empty,
        **overrides,
    )


def get_host(
    host_id: str,
    **overrides: "Unpack[HostOverrides]",
) -> "UnixHost":
    """Return the host registered under *host_id* in the active lab, if this run targets it.

    The active context's :meth:`~otto.context.OttoContext.get_host`: in a
    scoped command only the hosts this run targets resolve.

    Args:
        host_id: Unique host id (as produced by ``UnixHost.id``).
        **overrides: The per-call host overrides of
            :class:`~otto.context.HostOverrides`.
            Each non-``None`` argument **replaces** the corresponding
            ``*_options`` field on a returned copy wholesale; the copy is
            built via :func:`dataclasses.replace` so the new host's
            :class:`~otto.host.connections.ConnectionManager` is constructed with the override
            options from the start. The stored host (and any connection
            it owns) is untouched. With no overrides, the stored
            instance is returned unchanged so
            ``get_host('x') is get_host('x')`` still holds. Hop
            resolution is internal and is *not* affected by overrides.

    Raises:
        otto.lab.HostOutOfScopeError: *host_id* is in the lab but outside this
            run's scope (a :class:`KeyError`).
        KeyError: No host in the lab has *host_id*.
    """
    from .run_context import get_context

    return get_context().get_host(
        host_id,
        **overrides,
    )


def get_lab() -> "LabView":
    """Return the active context's lab, as :attr:`otto.context.OttoContext.lab` reads it.

    In a scoped command it is a :class:`~otto.lab.ScopedLab`: its ``hosts``
    holds only the hosts this run targets, and its links only those that stay
    among them. In an unscoped command it is the canonical
    :class:`~otto.labs.loader.Lab`. ``otto.context.get_context().unscoped.lab``
    is the canonical lab in either.
    """
    from .run_context import get_context

    return get_context().lab


def get_hosts_in_play() -> set[str]:
    """Return this run's hosts in play — the RESERVATION readers' entry; walks must not use it.

    Named for the contract rather than for the mechanism, and deliberately NOT
    re-exported from :mod:`otto.lab` or :mod:`otto`: it bakes in ``require_nonempty=False``,
    so ``for hid in get_hosts_in_play(): get_host(hid)`` is a walk that does
    nothing at all on an empty declared fleet — the exact silent emptiness
    :func:`~otto.config.scope.require_nonempty_fleet` exists to make loud.
    A fleet WALK calls :meth:`otto.context.OttoContext.admissible_ids`
    directly, with the refusal on.

    The active context's answer to the reservation gate's own question
    (``otto.reservations.check._hosts_in_play``, spec 2026-08-28
    three-level-reservations §5), so ``otto reservation check``, the
    completer's gate and the gate itself cannot disagree about a host. An
    empty declared fleet reads as ZERO hosts in play, never as an abort, and
    the built-in ``local`` host is never in play.
    """
    from .reservations.check import _hosts_in_play
    from .run_context import get_context

    return _hosts_in_play(get_context())


_UNKNOWN_QUERY_OWNER = """\
fleet_of_interest() was bound to project '{owner}', but none of the projects
it was given is named '{owner}'.

    projects given: {known}

Answering with the whole lab would be the silent widening project scoping
exists to prevent. Pass the project's name exactly as the project declares it
(owner is not normalized), or owner=None for the union of the declaring
projects."""
"""The query's unknown-owner refusal. Not the walk's message: the walk's speaks
of "this run's resolved projects" and of a fallback, and a query has neither. It
names what was passed, so a caller can tell a typo from a project it forgot."""


def fleet_of_interest(
    lab: "LabView",
    *,
    projects: "list[Project]",
    owner: str | None = None,
    exclude_projects: list[str] | None = None,
    include_containers: bool = False,
    include_local: bool = False,
) -> list[str]:
    """Return the ids of the hosts a fleet walk would reach, without walking or connecting.

    The question a reader asks before a run: which of this lab's hosts are the
    project's fleet of interest. The answer is the ids
    :meth:`otto.context.OttoContext.all_hosts` yields with the same flags, for
    the same lab, projects and ``-E`` set, in the lab's order; with *owner* set,
    the ids ``ctx.for_project(owner).all_hosts()`` yields. It is the walk's own
    computation, not a copy of it: the admissible set comes from
    ``otto.host.builtin_hosts.admitted_ids``, which the walk's base set
    (:meth:`otto.context.OttoContext.admissible_ids`) reads too, and the
    membership flags from the one rule the walk applies.

    Three differences are deliberate:

    * **An empty declared fleet** (nothing in play, the runner aside) is an
      answer, ``[]``. The walk refuses it,
      because a walk that touches nothing is a silent failure; a query that
      returns an empty list is not silent.
    * **An unknown owner** is refused even when *projects* is empty. A context
      that could not reach its projects falls back to the whole lab; a caller
      that passed *projects* has reached them, so the whole lab would widen.
    * **The library sentinel lab** (``otto.invocation.LIBRARY_LAB_NAME``) gets no
      special case. A context on it walks its whole lab; this function scopes
      the lab it is given.

    Pure: no I/O, no ``bootstrap()``, no lab loading, no read of the active
    context. The caller passes the projects: usually ``get_projects()``, or a
    hand-built ``[Project(root=...)]``. When project names are unique their order
    does not matter; when two projects share a name the last one wins, as in the
    walk. There is no ``pattern`` parameter: narrowing a list is the caller's
    job.

    Args:
        lab: The loaded lab. Its ``hosts`` are read as they stand at the call.
            A scoped view (``otto.get_lab()`` in a scoped command) is read
            through to the canonical lab it reads, so *projects* alone decide
            the answer, as they decide the walk's.
        projects: The projects whose ``[project]`` declarations scope the lab.
        owner: A ``Project.name`` exactly as declared (it is never normalized),
            for that one project's fleet, which also admits the containers that
            project owns a product or dev tool on. ``None`` (the default) answers
            the union of the declaring projects, or the whole lab when none
            declares; containers join it only through *include_containers*.
        exclude_projects: Project names switched off for the union, compared
            PEP 503-normalized, as ``--exclude-projects`` is. Ignored when
            *owner* is set, as in the walk. A name that matches no project is
            ignored: validating it is the CLI's job.
        include_containers: Also answer the container hosts the scope admits.
        include_local: Also answer the built-in ``local`` host, and with
            *include_containers* the containers on it. The scope admits the
            runner by identity, whatever any ``host_patterns`` say and in
            either ``-l`` component order, so the flag alone decides.

    Returns:
        The host ids, in the lab's order. Possibly empty.

    Raises:
        otto.bootstrap.ProjectScopeError: *owner* is not ``None`` and names no
            project in *projects*, including when *projects* is empty.

    >>> import re
    >>> import types
    >>> from otto.fleet import fleet_of_interest
    >>> from otto.labs.loader import Lab
    >>> from otto.config.scope import ProjectScopeConfig
    >>> hosts = {
    ...     "sensor-1": types.SimpleNamespace(id="sensor-1", source_lab="bench"),
    ...     "gw-1": types.SimpleNamespace(id="gw-1", source_lab="bench"),
    ... }
    >>> lab = Lab(name="bench", hosts=hosts)
    >>> sensors = types.SimpleNamespace(  # only .name/.project_scope/.root are read
    ...     name="sensors",
    ...     root="/projects/sensors",
    ...     project_scope=ProjectScopeConfig([re.compile("bench")], [re.compile("sensor-.*")]),
    ... )
    >>> fleet_of_interest(lab, projects=[sensors])
    ['sensor-1']
    >>> fleet_of_interest(lab, projects=[])  # nothing declared: the whole lab
    ['sensor-1', 'gw-1']
    """
    # function-scope: keeps this module import-light
    from .config.scope import ProjectScopeError
    from .host.builtin_hosts import (
        _flag_holding_out,
        admitted_ids,
        lab_scopes,
        require_nonempty_in_play,
    )
    from .lab_view import whole_lab

    # The walk reads the canonical lab; a view would narrow it by the run's
    # scope before *projects* are asked.
    whole = whole_lab(lab)

    # The verdicts the walk's context resolves (``scopes_of(ctx)``), through
    # the same function, so the two read identical data.
    scopes = lab_scopes(projects, component_names=whole.component_names, hosts=whole.hosts)
    if owner is not None and owner not in scopes:
        # Checked here, before ``admitted_ids``: its own refusal stands down over
        # empty scopes, a leniency for a context that could not reach its
        # projects. This caller handed them over.
        raise ProjectScopeError(
            "",  # no project, so no settings.toml to send the reader to
            message=_UNKNOWN_QUERY_OWNER.format(
                owner=owner, known=", ".join(sorted(scopes)) or "(none)"
            ),
        )
    excluded = tuple(exclude_projects or ())
    admissible = admitted_ids(whole.hosts, scopes, owner, exclude_projects=excluded)
    try:
        # The walk's own refusal, over the same hosts in play: where it would
        # refuse an empty declared fleet, the query answers that fleet, [],
        # even when the runner (admitted by identity) is all that is left.
        require_nonempty_in_play(
            admissible, hosts=whole.hosts, scopes=scopes, owner=owner, exclude_projects=excluded
        )
    except ProjectScopeError:
        return []
    return [
        host_id
        for host_id, host in whole.hosts.items()
        if host_id in admissible
        and _flag_holding_out(
            host, include_containers=include_containers, include_local=include_local, owner=owner
        )
        is None
    ]
