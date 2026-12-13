"""Dynamic, class-scoped exposure of ``@cli_exposed`` host methods as ``otto host`` subcommands.

The :class:`HostGroup` (a ``typer.core.TyperGroup``) synthesizes one command per
exposed coroutine method across every registered host class — built-in and
project-registered alike — and filters the visible/dispatchable set to the verbs
defined on the *resolved* host's class (from ``ctx.params['host_id']``). A project
that registers ``MyHost`` with a ``@cli_exposed`` method gets ``otto host <id> <verb>``
with no extra wiring (the same first/third-party symmetry otto's own verbs use).
"""

import copy
import inspect
import sys
from collections.abc import Callable, Collection, Generator, Iterable
from contextlib import contextmanager
from functools import partial
from typing import TYPE_CHECKING, Any

import typer
from typing_extensions import override

from ..config._typer import UsageError
from .invoke import GATE_ATTR, RENDER_POLICY_KEY, RenderPolicy, fail

if TYPE_CHECKING:
    from typer.core import TyperCommand, TyperGroup


_HELD_DISCOVERIES: "list[dict[type, dict[str, str]]]" = []
"""The discoveries of the :func:`one_discovery_per_class` block in progress, if any.

At most one entry: a block entered inside another shares the outer one's."""


def collect_exposed_methods(cls: type) -> dict[str, str]:
    """Return ``{cli_name: python_attr_name}`` for *cls*'s ``@cli_exposed`` coroutine methods.

    As resolved on *cls* — overrides that drop the marker are
    excluded, which is how per-class scoping by definedness falls out.

    Discovered on every call, so a method exposed since the last call is
    found, except inside :func:`one_discovery_per_class`. Each call returns a
    dict of its own.
    """
    if not _HELD_DISCOVERIES:
        return _discover_exposed_methods(cls)
    held = _HELD_DISCOVERIES[0]
    if cls not in held:
        held[cls] = _discover_exposed_methods(cls)
    return dict(held[cls])


def _discover_exposed_methods(cls: type) -> dict[str, str]:
    """Walk *cls*'s members for :func:`collect_exposed_methods`: the discovery itself."""
    out: dict[str, str] = {}
    for attr_name, fn in inspect.getmembers(cls, predicate=inspect.iscoroutinefunction):
        if getattr(fn, "__cli_exposed__", False):
            out[getattr(fn, "__cli_name__", attr_name)] = attr_name
    return out


@contextmanager
def one_discovery_per_class() -> Generator[None, None, None]:
    """Discover each class's exposed methods once for the length of the block.

    For a caller that asks about the same fixed classes many times over, as
    the completion cache's writer does: it builds every host class's verb
    menu, and each verb of each menu asks every registered class again
    (``HostGroup.verbs_discovered_once``). Walking a class's members is the
    cost: without the block the writer walked some eight hundred times for
    a handful of classes, about a quarter of a cold ``otto --help``.

    A class is discovered when it is first asked about, so one registered
    inside the block is still found. A method exposed on a class after that
    first question is not seen until the block ends: keep class edits outside
    it. The block is for one synchronous piece of work on one thread.
    """
    if _HELD_DISCOVERIES:
        yield
        return
    _HELD_DISCOVERIES.append({})
    try:
        yield
    finally:
        _HELD_DISCOVERIES.clear()


def _is_unreachable_host_error(exc: Exception) -> bool:
    """Whether *exc* says the host could not be reached or talked to, rather than a bug.

    An ``OSError`` (a refused or reset connection, an unknown name, a missing
    local file for ``put``) and any of asyncssh's own errors (a refused login,
    a changed host key, a dropped connection) describe the lab, not otto, so
    the verb prints them as one line naming the host. Anything else is a bug,
    and a bug keeps its traceback. On 3.10 asyncio's ``TimeoutError`` is not
    yet an ``OSError``, so it is named on its own. otto's own errors are left
    to ``entry()``'s boundary, which already renders them as one line: several
    are ``ConnectionError`` subclasses, and their messages name the host
    themselves. The exception is a host-key refusal
    (:class:`~otto.host.errors.HostKeyRefusedError`): the host was reached and
    refused, so the verb reports it as it reports a refused login, with the
    refusal's own message (the one ``otto run``, ``otto test`` and the survey
    show) after the host the verb was run on, which matters when the refusal
    names that host's hop.

    THE ONE PLACE OTTO ASKS ``sys.modules`` WHAT IS LOADED, and it may not
    become a pattern. Importing ``asyncssh.Error`` to test against runs
    asyncssh's package ``__init__``, which loads 63 modules, on the error leg
    of every host verb, including the local ones that never load asyncssh.
    The lookup cannot change the answer: an asyncssh exception exists only
    once asyncssh has been imported, so a missing module means this is not
    one. ``.ast-grep/rules/no-branching-on-import-state.yml`` allows this
    exact shape in this function and nowhere else.
    """
    import asyncio

    from ..errors import OttoError
    from ..host.errors import HostKeyRefusedError

    if isinstance(exc, HostKeyRefusedError):
        return True
    if isinstance(exc, OttoError):
        return False
    if isinstance(exc, (OSError, asyncio.TimeoutError)):
        return True
    asyncssh = sys.modules.get("asyncssh")
    return asyncssh is not None and isinstance(exc, asyncssh.Error)


def make_method_command(
    attr_name: str, sample_func: Callable[..., Any], cli_name: str | None = None
) -> Callable[..., Any]:
    """Build the async Typer command body dispatching to ``host.<attr_name>``.

    *sample_func* is the unbound method used to derive the CLI signature
    (via :func:`~otto.cli.param_synth.build_cli_binding`); the bound method on the
    resolved host is what actually runs.

    *cli_name* is the verb as the user types it (e.g. ``"login"``).  When
    omitted it falls back to *attr_name* so callers that only know the Python
    name still produce a useful message.
    """
    from .param_synth import build_cli_binding

    binding = build_cli_binding(sample_func)
    verb = cli_name if cli_name is not None else attr_name

    async def _cmd(ctx: typer.Context, **kw: Any) -> Any:
        from .host import resolve_cli_host

        host = resolve_cli_host(ctx)
        method = getattr(host, attr_name, None)
        if method is None or not callable(method):
            fail(f"host {getattr(host, 'id', '?')!r} does not support {verb!r}.")
        call_kw = dict(binding.excluded)
        for name, value in kw.items():
            omitted = value is None and name in binding.omitted_defaults
            call_kw[name] = copy.deepcopy(binding.omitted_defaults[name]) if omitted else value
        # Filter only excluded-default keys to the params the concrete method accepts;
        # CLI-sourced keys (kw) are always kept so unexpected ones raise a loud TypeError.
        # The binding is built from the first-registered sample_func; a different
        # host class may implement the same verb without some internal params
        # (DockerContainerHost.put lacked show_progress until 2026-09-03; the
        # filter stays because the binding is still per-verb, not per-class).
        try:
            method_sig = inspect.signature(method)
        except (ValueError, TypeError):
            method_sig = None
        if method_sig is not None and any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in method_sig.parameters.values()
        ):
            pass  # **kwargs — forward everything
        elif method_sig is not None:
            accepted = set(method_sig.parameters)
            call_kw = {k: v for k, v in call_kw.items() if k in kw or k in accepted}
        success = getattr(method, "__cli_success__", None)
        # Import and label bound before the try: nothing evaluated inside the
        # finally may raise ahead of the teardown guard and mask the verb's
        # own failure.
        from ..host.connections import teardown_step

        host_label = str(getattr(host, "id", "host"))
        try:
            result = await method(**call_kw)
        except NotImplementedError as e:
            fail(f"host {getattr(host, 'id', '?')!r} does not support {verb!r}: {e}")
        except Exception as e:
            if not _is_unreachable_host_error(e):
                raise
            from .main import record_one_line_failure

            # `str()` of a bare timeout is empty, so its type names it instead.
            line = f"host {host_label!r} {verb}: {str(e) or type(e).__name__}"
            record_one_line_failure(e, line)
            fail(line)
        finally:
            with teardown_step(host_label, "post-verb host close"):
                await host.close()
        # Presentation is per-invocation state: `success` comes off the RESOLVED
        # host's bound method (`__cli_success__` is per-class — "Module loaded."
        # vs "Binary loaded." for the same verb name), so it cannot be a static
        # marker. Install it on ctx.meta (shared by-reference down the context
        # chain) for the leaf-invoke wrapper's `render_leaf_value`, and return
        # the raw result for it to render. `none_message=success or "done"`
        # preserves the host verbs' historical None rendering. `literal`: a
        # verb's text payload is the device's, printed as written (#697).
        ctx.meta[RENDER_POLICY_KEY] = RenderPolicy(
            success=success, none_message=success or "done", literal=True
        )
        return result

    ctx_param = inspect.Parameter(
        "ctx", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=typer.Context
    )
    _cmd.__signature__ = inspect.Signature(  # ty: ignore[missing-attribute]
        [
            ctx_param,
            *(p.replace(kind=inspect.Parameter.KEYWORD_ONLY) for p in binding.params),
        ]
    )
    return _cmd


def host_class_for_id(host_id: str | None) -> type | None:
    """Resolve a host ID to its concrete host class, or ``None``.

    Runs during arg parsing, before the group callback records the request.
    The class comes from :func:`otto.cli.host_lookup.host_class`, which reads
    the run's whole lab: discovery is not admission, so a target outside the
    run's scope still gets its class's menu, and its lookup refuses it later.
    Any failure (no lab loaded, unknown id) yields ``None`` → the full menu,
    and the leaf then raises its own clean error -- except
    ``OptionsNotAvailableError``: a host constructor that read an option
    before the command read its flags is a defect, and is raised.
    """
    if not host_id:
        return None
    from .host_lookup import host_class

    return host_class(host_id)


# Process-lifetime memo for the cold-cache fallback in `cached_host_class_for_id`
# (see that function's docstring for why one memo per process is correct).
_discovered_host_classes: dict[str, str] | None = None


def cached_host_class_for_id(host_id: str) -> type | None:
    """Completion-time class lookup: the cached class map, else the same collector over discovery.

    Never builds a host and never probes a lab — ``HostGroup._class_for``
    probes one for ``host_class_for_id``, which is why it used to give up
    under resilient parsing and offer every class's verbs. The map is
    ``host_classes_by_id`` from the ``names`` payload
    (:func:`otto.config.completion_cache.collect_host_classes_by_id`); on a
    cold cache the collector runs over ``otto.config.project.discover().projects``
    (settings and lab data only — NEVER ``get_projects()``, which would run
    bootstrap and with it user init code inside a TAB). ``None`` — unknown
    id, unregistered class, any failure — means the union menu, exactly as
    before.

    The cold-cache result is memoized at module scope in
    ``_discovered_host_classes``: click's bash completer resolves every
    candidate verb through ``HostGroup.get_command`` for a single TAB (with
    an empty prefix, that is every verb), and each of those calls reaches
    this function again. Without the memo a cold cache would re-run the
    collector — a fresh lab enumeration — once per verb instead of once per
    TAB. A completion process is one-shot (it answers one TAB and exits), so
    the memo can never go stale in practice.
    """
    name = cached_host_class_name(host_id)
    if name is None:
        return None
    from ..host.os_profile import get_host_class

    return get_host_class(name=name)


def cached_host_class_name(host_id: str) -> str | None:
    """Return the registered name of *host_id*'s class from the cached class map, or ``None``.

    The lookup half of :func:`cached_host_class_for_id`, which documents the
    map, its cold-cache fallback and the process memo.
    """
    global _discovered_host_classes  # noqa: PLW0603 — process-lifetime memo, see cached_host_class_for_id
    from ..registry import get_completion_names

    cached = get_completion_names()
    mapping = cached.get("host_classes_by_id") if cached is not None else None
    if not isinstance(mapping, dict):
        if _discovered_host_classes is not None:
            mapping = _discovered_host_classes
        else:
            try:
                from ..config.completion_cache import collect_host_classes_by_id
                from ..config.project import discover

                mapping = collect_host_classes_by_id(discover().projects)
            except Exception:  # noqa: BLE001 — completion never crashes the shell
                return None
            _discovered_host_classes = mapping
    name = mapping.get(host_id)
    return name if isinstance(name, str) else None


def cached_class_view(host_id: str) -> "dict[str, Any] | None":
    """Return the cached verb view of *host_id*'s class, ``{verb: node}``, or ``None``.

    Completion only. The view is the ``shim`` tree's
    ``host_classes[<class>]`` (``otto.config.completion_tree``), installed
    with the ``names`` snapshot
    (:func:`otto.registry.get_completion_host_class_views`). ``HostGroup``
    reads it when the class itself is not registered in this process -- a
    project's class, on the fast path, where no init module ran -- so the
    class's own verbs still complete. ``None`` on any miss.
    """
    from ..registry import get_completion_host_class_views

    views = get_completion_host_class_views()
    name = cached_host_class_name(host_id) if isinstance(views, dict) else None
    view = views.get(name) if views is not None and name is not None else None
    return view if isinstance(view, dict) else None


def view_verb_command(verb: str, node: "dict[str, Any]") -> Any:
    """Rebuild a cached view's verb *node* as a completion stub command named *verb*.

    The verb's own parameters come back from their cached rows through the
    one row-to-stub builder
    (:func:`otto.config.completion_stubs.build_stub_command`, a ``"row"``
    record per parameter), and the node's scope fields mark the stub's
    callback as the cache marks every leaf stub
    (``otto.cli.main._mark_leaf``). The flags of the classes that cover the
    verb are attached as they are to any leaf, by its command path. The stub
    is never dispatched: its callback raises if invoked.
    """
    from ..config.completion_stubs import build_stub_command
    from .main import _mark_leaf

    rows = node.get("params")
    records = [
        {"row": row} for row in (rows if isinstance(rows, list) else []) if isinstance(row, dict)
    ]
    # The rows are ALL the verb's own parameters, the help option and Typer's
    # completion installers among them: converted as a group's child (never a
    # root command, which would gain the installers a second time), the stub
    # holds exactly them.
    cmd: Any = typer.main.get_group(build_stub_command(verb, records)).commands[verb]
    _mark_leaf(cmd.callback, node)
    return cmd


def _completion_view(ctx: Any) -> "dict[str, Any] | None":
    """Completion only: the cached verb view of the host *ctx* names (:func:`cached_class_view`)."""
    host_id = (ctx.params or {}).get("host_id")
    if not host_id or not getattr(ctx, "resilient_parsing", False):
        return None
    return cached_class_view(host_id)


def _scoped_menu(listed: list[str], dynamic: "set[str]", allowed: "Collection[str]") -> list[str]:
    """Return a host's verb menu: *listed*'s commands it may run, then the verbs only it has.

    The one menu rule, for a class this process has registered (*allowed*,
    its exposed verbs) and for one it knows from its cached view (*allowed*,
    the view's verbs) alike. *listed* is the group's own menu and *dynamic*
    the verbs some registered class exposes: one *allowed* does not hold is
    left out, a static command is kept, and a verb only *allowed* holds
    follows.
    """
    return [
        *(n for n in listed if n not in dynamic or n in allowed),
        *(v for v in allowed if v not in listed),
    ]


def _scoped_resolve(
    cmd_name: str,
    dynamic: "set[str]",
    allowed: "Collection[str]",
    build: Callable[[str], Any],
    known: Callable[[str], Any],
) -> Any:
    """Return what *cmd_name* resolves to for a host with *allowed* verbs (``None``: off its menu).

    The one resolution rule beside :func:`_scoped_menu`: a verb the host has
    is built for it (*build*), one only another class exposes (*dynamic*) is
    not on its menu, and any other name resolves as the group's own lookup
    (*known*) does.
    """
    if cmd_name in allowed:
        return build(cmd_name)
    if cmd_name in dynamic:
        return None
    return known(cmd_name)


def _view_verb(view: "dict[str, Any]", verb: str, *, live: Callable[[type, str], Any]) -> Any:
    """Build *verb* for a class known only from its cached *view*.

    A verb the class inherits unchanged from a built-in class (the node's
    ``"inherits"``) is that live class's real command (*live*, the group's
    ``scoped_command``), its value completers included; any other (an
    override, a verb only the class has, a node without the key, or one
    naming a built-in a project re-registered in this process) is rebuilt
    from its rows (:func:`view_verb_command`).
    """
    from ..host.os_profile import get_host_class, holds_builtin_class

    node = view.get(verb)
    node = node if isinstance(node, dict) else {}
    owner = node.get("inherits")
    named = isinstance(owner, str) and holds_builtin_class(owner)
    provider = get_host_class(name=owner) if named else None
    command = live(provider, verb) if provider is not None else None
    return command if command is not None else view_verb_command(verb, node)


def builtin_verb_provider(cls: type, verb: str) -> str | None:
    """Return the name of a built-in host class whose *verb* is *cls*'s very method, else ``None``.

    Decided by identity on the live classes, as the completion cache's
    writer records it per host-class view verb (``"inherits"``): *cls*
    exposes *verb* through the same attribute, resolving to the same
    object, as the built-in class does. A built-in class is registered in
    every process, so a warm TAB can resolve such a verb through it, with
    its real parameters and completers, though *cls* itself was never
    imported. An override, or a verb no built-in class has, gives ``None``;
    so does a built-in name a project re-registered with its own class
    (:func:`~otto.host.os_profile.holds_builtin_class`), which a warm TAB
    resolves to otto's class instead.
    """
    from ..host.os_profile import HOST_CLASSES, holds_builtin_class
    from ..registry import resolved

    attr = collect_exposed_methods(cls).get(verb)
    if attr is None:
        return None
    mine = inspect.getattr_static(cls, attr, None)
    for name, entry in HOST_CLASSES.items():
        if not holds_builtin_class(name):
            continue
        base = resolved(entry.cls)
        if collect_exposed_methods(base).get(verb) != attr:
            continue
        if inspect.getattr_static(base, attr, None) is mine:
            return name
    return None


def exposed_cli_names(cls: type | None) -> set[str]:
    """Return the set of ``@cli_exposed`` cli-names defined on *cls* (empty for ``None``)."""
    return set(collect_exposed_methods(cls)) if cls is not None else set()


def _verb_definitions(cls: type, attr_name: str) -> Iterable[Callable[..., Any]]:
    """Yield *cls*'s definitions of the verb *attr_name*, nearest first, up its MRO.

    Only definitions exposed under the same CLI name count, so an override
    inherits the marks of the verb it overrides and of no other verb. The one
    walk :func:`verb_help` and :func:`verb_gate` both resolve through.
    """
    fn = _verb_function(cls, attr_name)
    cli_name = getattr(fn, "__cli_name__", None)
    for klass in cls.__mro__:
        candidate = klass.__dict__.get(attr_name)
        if candidate is None or not getattr(candidate, "__cli_exposed__", False):
            continue
        if getattr(candidate, "__cli_name__", None) != cli_name:
            continue
        yield candidate


def _verb_function(cls: type, attr_name: str) -> Callable[..., Any]:
    """Return *cls*'s own function for the verb *attr_name* (unbound, as defined)."""
    return inspect.getattr_static(cls, attr_name, None) or getattr(cls, attr_name)


def verb_help(cls: type, attr_name: str) -> str:
    """Return the ``--help`` text for *cls*'s ``@cli_exposed`` verb *attr_name*.

    The ``help_`` the verb's own definition gives wins. An override that gives
    none inherits the nearest ``help_`` further up the MRO of a verb exposed
    under the same CLI name, so a verb restated in a subclass
    (``DockerContainerHost.exec``) shows the text of the verb it overrides
    without repeating it. With no ``help_`` anywhere, the first line of the
    method's own docstring.
    """
    for candidate in _verb_definitions(cls, attr_name):
        help_ = getattr(candidate, "__cli_help__", None)
        if help_:
            return help_
    fn = _verb_function(cls, attr_name)
    return ((fn.__doc__ or "").strip().splitlines() or [""])[0]


def verb_gate(cls: type, attr_name: str) -> bool:
    """Return whether *cls*'s verb *attr_name* takes the reservation check.

    The nearest definition that says (``@cli_exposed(gate=...)``) wins, up the
    same MRO walk :func:`verb_help` makes, so an override with a bare
    ``@cli_exposed`` keeps the marker of the verb it overrides
    (``describe``'s ``gate=False``). A verb no definition says anything about
    is gated.
    """
    for candidate in _verb_definitions(cls, attr_name):
        gate = getattr(candidate, GATE_ATTR, None)
        if gate is not None:
            return bool(gate)
    return True


def _first_exposures() -> Iterable[tuple[type, str, str]]:
    """Yield ``(cls, cli_name, attr_name)`` for the first registered class exposing each verb."""
    from ..host.os_profile import HOST_CLASSES
    from ..registry import resolved

    # First-wins per cli_name assumes a consistent attr_name for a given cli_name across
    # classes (true for inherited verbs; only divergent if two classes use the same
    # explicit name= for different attrs — avoid that).
    seen: set[str] = set()
    for _name, entry in HOST_CLASSES.items():  # noqa: PERF102 — Registry has no .values(), only .items()
        cls = resolved(entry.cls)
        for cli_name, attr_name in collect_exposed_methods(cls).items():
            if cli_name in seen:
                continue
            seen.add(cli_name)
            yield cls, cli_name, attr_name


def iter_exposed_verbs() -> Iterable[tuple[str, str, str, Callable[..., Any]]]:
    """Yield ``(cli_name, attr_name, help, sample_func)`` across all registered host classes.

    First registration of a cli-name wins; help comes from :func:`verb_help`.
    ``sample_func`` is the unbound method used to derive the CLI signature
    via :func:`~otto.cli.param_synth.build_cli_binding`.
    """
    for cls, cli_name, attr_name in _first_exposures():
        yield cli_name, attr_name, verb_help(cls, attr_name), _verb_function(cls, attr_name)


def verb_command(cls: type, cli_name: str, attr_name: str) -> Any:
    """Build the command for *cls*'s verb *attr_name*, with the marks *cls* resolves for it.

    The one place a host class's verb becomes a command: its signature from
    *cls*'s own method, its help from :func:`verb_help` and its reservation
    marker from :func:`verb_gate`.
    """
    return _synthesize_command(
        cli_name,
        attr_name,
        verb_help(cls, attr_name),
        _verb_function(cls, attr_name),
        gate=verb_gate(cls, attr_name),
    )


def host_dry_run_references(ctx: typer.Context) -> "list[Any]":
    """Resolve the host an ``otto host`` invocation names, for the dry-run seam.

    Lent to :func:`~otto.cli.invoke.stop_at_dry_run_seam` through the
    ``__otto_dry_run_refs__`` marker, and deliberately the SAME call the verb
    body makes (:func:`~otto.cli.host.resolve_cli_host`) rather than a
    lookalike: an unknown id, an unreachable ``--hop`` id, an unknown
    ``--term``/``--transfer`` all fail here exactly as they fail in a real run,
    so ``-n`` validates for real instead of echoing a command back at someone
    whose host does not exist. Resolution builds the host object; it opens no
    transport and issues no command, which is what makes it legal under a dry
    run at all.

    The ``--term``/``--transfer`` overrides travel WITH the reference. They have
    to: :func:`resolve_cli_host` applies them by building an override copy that
    lives on ``ctx.obj`` and not in the lab, so a consumer that re-fetched the
    id alone (``--dry-run --probe``) would dial the lab default and report
    reachability for a transport this invocation is not going to use. Read back
    out of the same ``_otto_host_request`` stash the resolver itself reads, so
    there is still one authority for what the invocation asked for.
    """
    from .host import resolve_cli_host
    from .invoke import LabReference

    host_id = str(getattr(resolve_cli_host(ctx), "id", "") or "")
    request = getattr(ctx, "meta", None) or {}
    overrides = request.get("_otto_host_request") or {}
    return [
        LabReference(
            kind="host",
            name=host_id,
            host_ids=[host_id],
            term=overrides.get("term") or None,
            transfer=overrides.get("transfer") or None,
        )
    ]


def _synthesize_command(
    cli_name: str,
    attr_name: str,
    help_text: str,
    sample_func: Callable[..., Any],
    *,
    gate: bool,
) -> Any:
    """Build a vendored-click ``Command`` for *cli_name* via a throwaway Typer.

    The Typer-native way to convert a function — no hand-written click types.
    The async body runs under the command lifecycle via the leaf-invoke
    wrapper's coroutine bridge (``cli/invoke._wrap_invoke``), which wraps
    these synthesized verbs as ``HostGroup`` resolves them. *gate* is the
    verb's resolved reservation marker (:func:`verb_gate`), stamped as
    ``GATE_ATTR`` for :func:`~otto.cli.invoke.leaf_is_gated`.
    """
    cmd_fn = make_method_command(attr_name, sample_func, cli_name)
    # Propagate the verb's per-invocation output-dir preference onto the command
    # callback so the leaf-invoke preamble (which reads `__cli_output_dir__` off
    # `ctx.command.callback`) honours read-only verbs (exists/ls/…) that opt out.
    # Typer's own callback shim functools-wraps cmd_fn, carrying the marker
    # through to the resolved command's callback.
    cmd_fn.__cli_output_dir__ = getattr(sample_func, "__cli_output_dir__", True)  # ty: ignore[missing-attribute]
    # Same idiom, same reader, for the dry-run seam: whether this verb owns its
    # own preview, and how to resolve the host it names before the seam reports
    # it. Without the first line every host verb would be seam-stopped
    # regardless of what its author declared; without the second, `-n` would
    # exit 0 on a host that does not exist.
    from .invoke import DRY_RUN_PREVIEW_ATTR, DRY_RUN_REFS_ATTR, EMPTY_SCOPE_ATTR, SCOPED_ATTR

    setattr(cmd_fn, DRY_RUN_PREVIEW_ATTR, getattr(sample_func, DRY_RUN_PREVIEW_ATTR, False))
    setattr(cmd_fn, DRY_RUN_REFS_ATTR, host_dry_run_references)
    # A host verb names its target, which its own lookup judges: under an empty
    # scope `otto host local` still resolves, and any other target is refused there.
    setattr(cmd_fn, EMPTY_SCOPE_ATTR, True)
    # The verb's own scope opt-out, read by the preamble and by help admission.
    setattr(cmd_fn, SCOPED_ATTR, getattr(sample_func, SCOPED_ATTR, True))
    # Resolved up the class's MRO by the caller, not read off *sample_func*:
    # an override that does not say inherits the overridden verb's marker.
    setattr(cmd_fn, GATE_ATTR, gate)
    tmp = typer.Typer()
    tmp.command(name=cli_name, help=help_text or None, cls=_make_verb_command())(cmd_fn)
    converted: Any = typer.main.get_command(tmp)
    return converted.commands[cli_name] if hasattr(converted, "commands") else converted


def _make_verb_command() -> "type[TyperCommand]":
    """Build the synthesized-verb command class lazily (defers ``TyperCommand`` subclassing)."""
    from typer.core import TyperArgument, TyperCommand

    class HostVerbCommand(TyperCommand):
        """A host verb: its parse error names the one-quoted-argument rule, its help is admitted.

        ``exec -- pfctl show`` leaves ``show`` as a second positional, and
        click's own "unexpected extra argument" does not say the command is one
        quoted argument. The sentence is added here, the one site every
        synthesized verb passes through, for any verb with exactly one positional.

        A verb's ``--help`` never reaches the leaf, so the target is admitted
        here before any help is rendered: a target outside the run's scope
        refuses with exit 1 unless the verb opts out of scoping
        (:func:`otto.cli.host_lookup.help_refusal`).
        """

        @override
        def get_help(self, ctx: Any) -> str:
            parent = getattr(ctx, "parent", None)
            host_id = (getattr(parent, "params", None) or {}).get("host_id")
            if host_id and not getattr(ctx, "resilient_parsing", False):
                from .host_lookup import help_refusal, refuse_target

                refused = help_refusal(ctx, host_id=host_id, callback=self.callback)
                if refused is not None:
                    refuse_target(refused)
            return super().get_help(ctx)

        @override
        def parse_args(self, ctx: Any, args: list[str]) -> list[str]:
            try:
                return super().parse_args(ctx, args)
            except UsageError as e:
                positionals = [p for p in self.params if isinstance(p, TyperArgument)]
                if len(positionals) == 1 and e.message.startswith("Got unexpected extra argument"):
                    # The name the Usage line above shows (exec's metavar is COMMAND).
                    noun = (positionals[0].metavar or positionals[0].name or "").lower()
                    e.message += (
                        f"\n{self.name} takes its {noun} as one quoted argument: "
                        f"otto host <host_id> {self.name} '<{noun}>'"
                    )
                raise

    return HostVerbCommand


def _admitted_menu(
    ctx: Any, names: list[str], *, callback_of: Callable[[str], object]
) -> list[str]:
    """Return the verbs of *names* that may run on the target; refuse when none may.

    A target in the run's scope keeps the whole menu, and so does completion,
    which admits nothing. For a target outside the scope only the verbs that
    opt out of scoping are listed (*callback_of* gives a verb's callback), and
    with none the menu refuses with the target's refusal, exit 1.
    """
    if getattr(ctx, "resilient_parsing", False):
        return names
    from .host_lookup import help_refusal, refuse_target

    host_id = ctx.params["host_id"]
    refused = help_refusal(ctx, host_id=host_id)
    if refused is None:
        return names
    admitted = [
        n for n in names if help_refusal(ctx, host_id=host_id, callback=callback_of(n)) is None
    ]
    if not admitted:
        refuse_target(refused)
    return admitted


def _make_host_group() -> "type[TyperGroup]":
    """Build the ``HostGroup`` class lazily (defers ``TyperGroup`` subclassing)."""
    from typer.core import TyperGroup

    class HostGroup(TyperGroup):
        """``otto host`` group: lazily synthesizes dynamic verb commands.

        Scopes the visible/dispatchable set to the resolved host's class.
        """

        _dynamic_names: set[str]

        def _ensure_dynamic(self) -> None:
            if not hasattr(self, "_dynamic_names"):
                self._dynamic_names = set()
            for cls, cli_name, attr_name in _first_exposures():
                if cli_name in self.commands:
                    continue
                self.add_command(verb_command(cls, cli_name, attr_name), cli_name)
                self._dynamic_names.add(cli_name)

        def _class_for(self, ctx: Any) -> type | None:
            # No host id to scope by (e.g. `otto host --help`, `otto host <TAB>`):
            # skip the lab probe entirely. Probing with no id can only ever return
            # None anyway, and doing so on a help path used to trigger a full lab
            # load (with OTTO_LAB set) or spam the "no lab selected" message
            # once per probe. Full unscoped menu, zero lab work.
            host_id = (ctx.params or {}).get("host_id")
            if not host_id:
                return None
            if getattr(ctx, "resilient_parsing", False):
                # Completion: scope honestly from the cached class map — no
                # lab probe, no host construction (the two reasons this used
                # to return None and offer every class's verbs).
                return cached_host_class_for_id(host_id)
            # Real dispatch with an id: the lab loads lazily (leaf-invoke preamble),
            # which runs AFTER this parse-time scoping. Ensure it here as a soft
            # probe so ``host_class_for_id`` can read the concrete class off the
            # whole lab. Discovery, not admission: the target's lookup judges it
            # at dispatch, and help asks ``help_refusal``. A failed probe (no
            # --lab / broken backend) is harmless: the call below then returns
            # None (full menu), and the leaf raises its own clean error.
            from .invoke import try_ensure_lab

            try_ensure_lab(ctx)
            return host_class_for_id(host_id)

        def scoped_names(self, ctx: Any, cls: type) -> list[str]:
            """Return *cls*'s verb menu: static commands plus its verbs (:func:`_scoped_menu`)."""
            self._ensure_dynamic()
            listed = list(super().list_commands(ctx))
            return _scoped_menu(listed, self._dynamic_names, collect_exposed_methods(cls))

        def scoped_command(self, ctx: Any, cls: type, cmd_name: str) -> Any:
            """Return what *cmd_name* resolves to for *cls* (``None`` if not on its menu).

            A verb the class exposes is built from its own method, even when
            the name is not in ``_dynamic_names`` yet (:func:`_scoped_resolve`).
            """
            self._ensure_dynamic()
            verbs = collect_exposed_methods(cls)
            return _scoped_resolve(
                cmd_name,
                self._dynamic_names,
                verbs,
                lambda name: self._class_command(cls, name, verbs[name]),
                partial(super().get_command, ctx),
            )

        def builtin_provider(self, cls: type, verb: str) -> str | None:
            """Return which built-in class gave *cls* its *verb* (:func:`builtin_verb_provider`)."""
            return builtin_verb_provider(cls, verb)

        # The block a walk over every class's menu runs in: each class's
        # verbs are discovered once for all of it (the completion cache's
        # writer, which may not import this module, reaches it here).
        verbs_discovered_once = staticmethod(one_discovery_per_class)

        @override
        def list_commands(self, ctx: Any) -> list[str]:
            self._ensure_dynamic()
            cls = self._class_for(ctx)
            if cls is None:
                listed = list(super().list_commands(ctx))
                view = _completion_view(ctx)
                return listed if view is None else _scoped_menu(listed, self._dynamic_names, view)
            names = self.scoped_names(ctx, cls)
            return _admitted_menu(
                ctx, names, callback_of=lambda n: self.scoped_command(ctx, cls, n).callback
            )

        @override
        def get_help(self, ctx: Any) -> str:
            # The menu is admitted before any help is rendered: a refused
            # target prints its refusal, not a usage block followed by it.
            self.list_commands(ctx)
            return super().get_help(ctx)

        def _class_command(self, cls: type, cmd_name: str, attr_name: str) -> Any:
            """Build (and cache) the verb's command from *cls*'s own method.

            A verb name shared across classes can carry a different signature per
            class. Cached per ``(cls, cmd_name)``.
            """
            cache = getattr(self, "_class_cmd_cache", None)
            if cache is None:
                cache = self._class_cmd_cache = {}
            key = (cls, cmd_name)
            if key not in cache:
                cache[key] = verb_command(cls, cmd_name, attr_name)
            return cache[key]

        @override
        def get_command(self, ctx: Any, cmd_name: str) -> Any:
            self._ensure_dynamic()
            cls = self._class_for(ctx)
            if cls is None:
                known = partial(super().get_command, ctx)
                view = _completion_view(ctx)
                if view is None:
                    return known(cmd_name)
                build = partial(_view_verb, view, live=partial(self.scoped_command, ctx))
                return _scoped_resolve(cmd_name, self._dynamic_names, view, build, known)
            return self.scoped_command(ctx, cls, cmd_name)

    return HostGroup


HostGroup = _make_host_group()
