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
import weakref
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from functools import partial
from types import MethodType
from typing import TYPE_CHECKING, Any

import typer
from typing_extensions import override

from ..config._typer import UsageError
from ..errors import InvalidOptionError, OttoError
from .invoke import (
    DRY_RUN_PREVIEW_ATTR,
    GATE_ATTR,
    OUTPUT_DIR_ATTR,
    RENDER_POLICY_KEY,
    SCOPED_ATTR,
    RenderPolicy,
    fail,
)

if TYPE_CHECKING:
    from typer.core import TyperCommand, TyperGroup


def collect_exposed_methods(cls: type) -> dict[str, str]:
    """Return ``{cli_name: python_attr_name}`` for *cls*'s verbs (:func:`verb_marks`).

    An override stays a verb without a decorator of its own; a verb a class
    hides with ``@cli_hidden``, or shadows with something that cannot be a
    verb, is left out, which is how per-class scoping falls out.
    """
    return {name: attr for name, (attr, _marks) in _verb_table(cls).verbs.items()}


_BINDING_ATTR = "__otto_cli_binding__"
"""The :class:`~otto.cli.param_synth.CliBinding` a verb's command body dispatches with."""


def _dispatch_keywords(
    binding: Any, kw: "dict[str, Any]", method: Callable[..., Any]
) -> dict[str, Any]:
    """Return the keywords a verb's dispatch calls *method* with, from the parsed options *kw*.

    The excluded parameters' defaults, then each option (a list or dict
    option left out gets a copy of its declared default). Only the excluded
    defaults are filtered to the parameters *method* accepts; an option is
    always passed, so one it cannot take raises a loud ``TypeError``. The
    binding is built from the first-registered class's method; another class
    may implement the verb without some internal parameter
    (DockerContainerHost.put lacked show_progress until 2026-09-03).
    """
    call_kw = dict(binding.excluded)
    for name, value in kw.items():
        omitted = value is None and name in binding.omitted_defaults
        call_kw[name] = copy.deepcopy(binding.omitted_defaults[name]) if omitted else value
    try:
        method_sig = inspect.signature(method)
    except (ValueError, TypeError):
        return call_kw
    parameters = method_sig.parameters.values()
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters):
        return call_kw  # **kwargs — forward everything
    accepted = set(method_sig.parameters)
    return {k: v for k, v in call_kw.items() if k in kw or k in accepted}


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
        marks = verb_marks(type(host), attr_name)
        method = getattr(host, attr_name, None)
        if method is None or not callable(method):
            fail(f"host {getattr(host, 'id', '?')!r} does not support {verb!r}.")
        call_kw = _dispatch_keywords(binding, kw, method)
        success = marks.success if marks is not None else None
        # Import and label bound before the try: nothing evaluated inside the
        # finally may raise ahead of the teardown guard and mask the verb's
        # own failure.
        from ..host.connections import teardown_step

        host_label = str(getattr(host, "id", "host"))
        try:
            result = await method(**call_kw)
        except NotImplementedError as e:
            fail(f"host {getattr(host, 'id', '?')!r} does not support {verb!r}: {e}")
        except InvalidOptionError as e:
            # The verb refuses its own arguments: a usage error, like one Typer finds.
            fail(e, 2, soft_wrap=True)
        except Exception as e:
            from ..host.errors import is_unreachable_host_error

            unfolded = isinstance(e, OttoError) and marks is not None and marks.unfolded_errors
            if not (unfolded or is_unreachable_host_error(e)):
                raise
            from .main import record_one_line_failure

            if unfolded:
                record_one_line_failure(e, f"error: {e}")
                fail(e, soft_wrap=True)

            # `str()` of a bare timeout is empty, so its type names it instead.
            line = f"host {host_label!r} {verb}: {str(e) or type(e).__name__}"
            record_one_line_failure(e, line)
            fail(line)
        finally:
            with teardown_step(host_label, "post-verb host close"):
                await host.close()
        # Presentation is per-invocation state: `success` is resolved for the
        # RESOLVED host's class (it is per-class — "Module loaded." vs "Binary
        # loaded." for the same verb name), so it cannot be a static marker.
        # Install it on ctx.meta (shared by-reference down the context
        # chain) for the leaf-invoke wrapper's `render_leaf_value`, and return
        # the raw result for it to render. `none_message=success or "done"`
        # preserves the host verbs' historical None rendering. `literal`: a
        # verb's text payload is the device's, printed as written (#697).
        ctx.meta[RENDER_POLICY_KEY] = RenderPolicy(
            success=success, none_message=success or "done", literal=True
        )
        return result

    setattr(_cmd, _BINDING_ATTR, binding)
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
    from .completers import cached_names_value

    def discovered() -> "dict[str, str]":
        global _discovered_host_classes  # noqa: PLW0603 — process-lifetime memo, see cached_host_class_for_id
        if _discovered_host_classes is None:
            try:
                from ..config.completion_cache import collect_host_classes_by_id
                from ..config.project import discover

                _discovered_host_classes = collect_host_classes_by_id(discover().projects)
            except Exception:  # noqa: BLE001 — completion never crashes the shell
                return {}
        return _discovered_host_classes

    mapping = cached_names_value("host_classes_by_id", discovered)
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


_EXPOSED = "__cli_exposed__"
"""``True`` from ``@cli_exposed``, ``False`` from ``@cli_hidden``; absent says nothing."""

_NAME, _HELP, _SUCCESS = "__cli_name__", "__cli_help__", "__cli_success__"
_UNFOLDED = "__cli_unfolded_errors__"
_SPELLING = "__cli_spelling__"
"""The name ``@cli_exposed`` gave its function when none was stated: its own, dashed."""
_MASKED = "__cli_masked__"
"""The verb's parameters whose values a dry run's generic block hides (``data``)."""
_DECLARED_ON = "__cli_declared_on__"
"""The function ``@cli_exposed`` decorated: its body is the one its promises are about."""

_BODY_PROMISES = (OUTPUT_DIR_ATTR, DRY_RUN_PREVIEW_ATTR, GATE_ATTR, SCOPED_ATTR)
"""The marks that say what a body does, so a replacement body does not inherit them."""


@dataclass(frozen=True)
class VerbMarks:
    """What a host class's verb is on the command line, as :func:`verb_marks` resolves it."""

    cli_name: str
    """The verb as typed."""
    help: str
    """Its ``--help`` text and its line in the ``otto host`` menu."""
    success: str | None
    """The message printed for an OK result that carries none of its own."""
    output_dir: bool
    """Whether an invocation gets a per-invocation output directory."""
    dry_run_preview: bool
    """Whether its body runs under ``--dry-run`` to render its own preview."""
    gate: bool
    """Whether it takes the reservation check."""
    scoped: bool
    """Whether a target outside the run's scope is refused."""
    unfolded_errors: bool
    """Whether otto's own errors of the verb are printed without folding them."""
    signature: Callable[..., Any]
    """The definition whose signature gives the verb's arguments and options."""
    body: Callable[..., Any]
    """The function the class runs for the verb: it must take every option by keyword."""
    masked: tuple[str, ...] = ()
    """The parameters whose values the generic dry-run block hides, whatever the body previews."""
    masked_in: Callable[..., Any] | None = None
    """The definition that names :attr:`masked`: its spellings of them are masked too."""
    bound: bool = True
    """Whether :attr:`body` is called bound to the host (``False`` for a ``staticmethod``)."""
    signature_bound: bool = True
    """Whether :attr:`signature` is bound to the host (``False`` for a ``staticmethod``)."""
    body_name: str = ""
    """Where :attr:`body` is defined, ``<Class>.<attribute>``, for a refusal to name it."""
    signature_name: str = ""
    """Where :attr:`signature` is defined, ``<Class>.<attribute>``."""


SAFE_BODY = {"output_dir": True, "dry_run_preview": False, "gate": True, "scoped": True}
"""What a body that has made no promise of its own gets: the four promises' defaults."""


@dataclass(frozen=True)
class _Definition:
    """One class's own definition of an attribute, as the resolver sees it."""

    function: Any
    """The function the marks are read from: a descriptor's ``__func__``, else the value."""
    unusable: str | None
    """Why it cannot be a verb (``"a property"``), or ``None`` when it can."""
    owner: type
    """The class whose ``__dict__`` holds it."""
    name: str
    """``<Class>.<attribute>`` where it is defined: a ``functools.wraps`` copy keeps its own."""
    bound: bool = True
    """Whether the class binds it to the host; an exposed ``staticmethod`` is called as it is."""


def _definition(raw: Any, owner: type, attr_name: str) -> _Definition:
    """Normalise one class-dict value; the one place descriptors are looked through."""
    function, unusable = raw, None
    if isinstance(raw, staticmethod) and _exposed_coroutine(raw.__func__):
        # `@staticmethod` over `@cli_exposed async def`: a verb called without a receiver.
        return _Definition(raw.__func__, None, owner, f"{owner.__name__}.{attr_name}", bound=False)
    if isinstance(raw, staticmethod | classmethod):
        function = raw.__func__
        unusable = "a staticmethod" if isinstance(raw, staticmethod) else "a classmethod"
    elif isinstance(raw, property):
        unusable = "a property"
    elif not callable(raw):
        unusable = f"not callable (a {type(raw).__name__})"
    elif not inspect.iscoroutinefunction(raw):
        unusable = "not async"
    return _Definition(function, unusable, owner, f"{owner.__name__}.{attr_name}")


def _exposed_coroutine(function: Any) -> bool:
    """Return whether *function* is an ``async def`` that ``@cli_exposed`` itself marked."""
    marked = getattr(function, _DECLARED_ON, None) is function
    return marked and inspect.iscoroutinefunction(function)


def _verb_definitions(cls: type, attr_name: str) -> list[_Definition]:
    """Return *cls*'s definitions of *attr_name*, nearest first: the one walk up its MRO."""
    return [
        _definition(k.__dict__[attr_name], k, attr_name)
        for k in cls.__mro__
        if attr_name in k.__dict__
    ]


def _entry_definitions(
    chains: "dict[str, list[_Definition]]", attr_names: Sequence[str]
) -> list[_Definition]:
    """Return the chain of one function bound under *attr_names*: the union of their chains.

    Nearest first: the function itself, then each attribute's definitions
    below it, attribute by attribute, each function once.
    """
    out = [chains[attr_names[0]][0]]
    seen = {id(out[0].function)}
    for chain in (chains[a] for a in attr_names):
        for definition in chain[1:]:
            if id(definition.function) not in seen:
                seen.add(id(definition.function))
                out.append(definition)
    return out


def _entries(chains: "dict[str, list[_Definition]]") -> list[tuple[str, ...]]:
    """Group the attributes of *chains* by the function each resolves to: one function, one entry.

    ``write_payload = write_file`` is one entry of two attributes; an
    attribute that resolves to something that is not a verb is an entry of
    its own.
    """
    groups: dict[int, list[str]] = {}
    alone: list[tuple[str, ...]] = []
    for attr_name, chain in chains.items():
        nearest = chain[0]
        if nearest.unusable is not None:
            alone.append((attr_name,))
            continue
        groups.setdefault(id(nearest.function), []).append(attr_name)
    return [tuple(g) for g in groups.values()] + alone


def _effective_names(definitions: Sequence[_Definition], attr_name: str) -> list[str]:
    """Return the CLI name each definition goes by, nearest first.

    A definition's name is the nearest stated one at or below it, else the
    nearest implicit one (a decorated function's own name), else the dashed
    attribute name.
    """
    names: list[str] = []
    stated: Any = None
    spelling: Any = None
    for definition in reversed(definitions):
        stated = getattr(definition.function, _NAME, None) or stated
        spelling = getattr(definition.function, _SPELLING, None) or spelling
        names.append(stated or spelling or attr_name.replace("_", "-"))
    names.reverse()
    return names


def _same_verb(definitions: Sequence[_Definition], attr_name: str) -> list[_Definition]:
    """Return the definitions, nearest first, that go by the verb's CLI name.

    A definition whose effective name (:func:`_effective_names`) differs
    from the one below it is another verb to the user (``name="upload"`` on
    ``put``, or ``load = validate_module``): it inherits no help line,
    success message or unfolded errors from the definitions below it. With
    the same name, stated or not, each field it leaves unstated comes from
    below.
    """
    names = _effective_names(definitions, attr_name)
    for index in range(len(definitions) - 1):
        if names[index] != names[index + 1]:
            return list(definitions[: index + 1])
    return list(definitions)


def _stated(definitions: Sequence[_Definition], mark: str) -> Any:
    """Return the value of *mark* the nearest definition states, or ``None`` if none does."""
    for definition in definitions:
        value = getattr(definition.function, mark, None)
        if value is not None:
            return value
    return None


def _passes_through(definition: _Definition) -> bool:
    """Return whether *definition* itself names no parameter and takes ``**kwargs``.

    Such a body takes the options of the definition it overrides: dispatch
    passes them by keyword. ``(self, *args)`` alone cannot take them. Read
    off the function's own code object, never the one a ``functools.wraps``
    wrapper names: the wrapper is what runs.
    """
    code = getattr(definition.function, "__code__", None)
    if code is None:
        return False
    takes_kwargs = bool(code.co_flags & inspect.CO_VARKEYWORDS)
    receiver = 1 if definition.bound else 0  # a staticmethod takes no host
    return takes_kwargs and code.co_argcount <= receiver and code.co_kwonlyargcount == 0


def _promises(definition: _Definition, *, replaces: bool) -> dict[str, bool]:
    """Return the body promises *definition* makes.

    A class's own verb (*replaces* false) makes the ones its function
    carries, as it always has, under any decorator above ``@cli_exposed``.
    A body that replaces an ancestor's verb makes them only on the function
    ``@cli_exposed`` marked: a copy of the marks (``functools.wraps``, a
    copied ``__dict__``) is on another function, whose body made none of
    them.
    """
    function = definition.function
    stated = getattr(function, _DECLARED_ON, None) is function
    defaults = dict(SAFE_BODY)
    if replaces and not stated:
        return defaults
    for field, mark in zip(defaults, _BODY_PROMISES, strict=True):
        value = getattr(function, mark, None)
        if value is not None:
            defaults[field] = bool(value)
    return defaults


@dataclass(frozen=True)
class _Resolution:
    """What one entry of a class (a function and the attributes it is bound under) is."""

    marks: VerbMarks | None
    """The verb, or ``None`` when the class does not offer it."""
    cli_name: str
    """The name it goes by (the verb's, or the one it would have)."""
    why_not: str | None
    """Why the class does not offer it; ``None`` when it does, or when it is hidden."""
    stated: bool
    """Whether a definition in the entry's chain states the name (``name=``)."""


def _resolve(
    cls: type, chains: "dict[str, list[_Definition]]", attr_names: Sequence[str]
) -> _Resolution | None:
    """Resolve the entry of *cls* bound under *attr_names*; ``None`` when nothing marks it.

    *chains* holds each attribute's definitions (:func:`_verb_definitions`).

    The one reader of the marks ``@cli_exposed`` and ``@cli_hidden`` set
    (:func:`verb_marks` documents the rules).
    """
    attr_name = attr_names[0]
    definitions = _entry_definitions(chains, attr_names)
    exposed = _stated(definitions, _EXPOSED)
    if exposed is None:
        return None
    stated_name = _stated(definitions, _NAME)
    cli_name = _effective_names(definitions, attr_name)[0]
    stated = stated_name is not None
    nearest = definitions[0]
    if not exposed:
        return _Resolution(None, cli_name, None, stated)
    if nearest.unusable is not None:
        why = f"{cls.__name__}.{attr_name} is {nearest.unusable}, so it cannot be a verb"
        return _Resolution(None, cli_name, why, stated)
    usable = [d for d in definitions if d.unusable is None]
    source = next((d for d in usable if not _passes_through(d)), nearest)
    # Only a definition over an ancestor's verb is a replacement body.
    replaces = any(getattr(d.function, _EXPOSED, None) is not None for d in definitions[1:])
    promises = _promises(nearest, replaces=replaces)
    carriers = [d for d in definitions if getattr(d.function, _MASKED, None)]
    presented = _same_verb(definitions, attr_name)
    marks = VerbMarks(
        cli_name=cli_name,
        help=_help_line(presented),
        success=_stated(presented, _SUCCESS),
        unfolded_errors=bool(_stated(presented, _UNFOLDED)),
        signature=source.function,
        body=nearest.function,
        masked=tuple(dict.fromkeys(n for d in carriers for n in getattr(d.function, _MASKED))),
        masked_in=carriers[0].function if carriers else None,
        bound=nearest.bound,
        signature_bound=source.bound,
        body_name=nearest.name,
        signature_name=source.name,
        **promises,
    )
    return _Resolution(marks, cli_name, None, stated)


def _help_line(definitions: Sequence[_Definition]) -> str:
    """Return the help line: the nearest non-empty ``help_``, else the first docstring line.

    The docstring is the nearest one; ``help_=""`` states nothing, as an
    unset ``help_`` does.
    """
    stated = next((h for d in definitions if (h := getattr(d.function, _HELP, None))), None)
    if stated:
        return stated
    doc = next((d.function.__doc__ for d in definitions if d.function.__doc__), "")
    return (doc.strip().splitlines() or [""])[0]


@dataclass(frozen=True)
class _VerbTable:
    """Every verb of one class, resolved once."""

    verbs: dict[str, tuple[str, VerbMarks]]
    """``{cli_name: (attr_name, marks)}``."""
    by_attr: dict[str, VerbMarks]
    """``{attr_name: marks}``."""
    why_not: dict[str, str]
    """``{cli_name: reason}`` for an inherited verb the class cannot offer."""


_TABLES: "weakref.WeakKeyDictionary[type, _VerbTable]" = weakref.WeakKeyDictionary()
_TABLES_REVISION: list[object] = [None]


def _verb_table(cls: type) -> _VerbTable:
    """Return *cls*'s verbs, resolved once per class and kept until a host class is registered.

    One walk of the MRO finds the attributes any definition marks; they are
    grouped by the function they resolve to (:func:`_entries`), and each
    entry is resolved (:func:`_resolve`). A TAB resolves every candidate verb
    through here, so the table is kept for the life of the process and
    dropped whenever the host-class registry changes.
    """
    from ..host.os_profile import HOST_CLASSES

    revision = getattr(HOST_CLASSES, "revision", None)
    if revision is None or revision != _TABLES_REVISION[0]:
        _TABLES.clear()
        _TABLES_REVISION[0] = revision
    table = _TABLES.get(cls) if revision is not None else None
    if table is not None:
        return table
    chains = {a: _verb_definitions(cls, a) for a in _marked_attributes(cls)}
    resolved = {e: r for e in _entries(chains) if (r := _resolve(cls, chains, e)) is not None}
    table = _settle_names(cls, resolved)
    if revision is not None:
        _TABLES[cls] = table
    return table


def _settle_names(cls: type, resolved: "dict[tuple[str, ...], _Resolution]") -> _VerbTable:
    """Give each CLI name of *cls* at most one entry.

    A name some definition in an entry's own chain states (``name=``) beats
    a name another entry has only because it is the method's name, and an
    undecorated override keeps its chain's stated name. An entry that is not
    a verb keeps the name it claims as strongly as a verb would: a hidden
    one (``@cli_hidden``) or a shadow that cannot be a verb (``board_reboot
    = None``) whose chain states the name takes it off the menu, and a
    method that merely has that name does not take its place. Two entries
    whose chains both state one name take it off the class's menu, and
    typing it names both. The verb of an entry runs through the last of its
    attributes; :func:`verb_marks` answers for each of them.
    """
    claims: dict[str, list[tuple[tuple[str, ...], _Resolution]]] = {}
    for entry, resolution in resolved.items():
        claims.setdefault(resolution.cli_name, []).append((entry, resolution))
    verbs: dict[str, tuple[str, VerbMarks]] = {}
    by_attr: dict[str, VerbMarks] = {}
    why_not: dict[str, str] = {}
    for cli_name, claimants in claims.items():
        top = max(resolution.stated for _entry, resolution in claimants)
        strongest = [(e, r) for e, r in claimants if r.stated == top]
        winners = [(e, r.marks) for e, r in strongest if r.marks is not None]
        if not winners:
            entry, resolution = strongest[0]
            reason = resolution.why_not
            if reason is None and resolution.stated:
                reason = f"{cls.__name__}.{entry[0]} hides it there (@cli_hidden)"
            if reason is not None:
                why_not[cli_name] = reason
            continue
        if len(winners) > 1:
            both = " and ".join(f"{cls.__name__}.{e[0]}" for e, _m in winners)
            why_not[cli_name] = f"{both} both go by {cli_name!r}"
            continue
        entry, marks = winners[0]
        verbs[cli_name] = (entry[-1], marks)
        by_attr.update(dict.fromkeys(entry, marks))
    return _VerbTable(verbs, by_attr, why_not)


def _marked_attributes(cls: type) -> list[str]:
    """Return the attributes of *cls* that some definition up its MRO marks, in name order."""
    found: set[str] = set()
    for klass in cls.__mro__:
        for attr_name, raw in klass.__dict__.items():
            function = getattr(raw, "__func__", raw)
            if attr_name not in found and getattr(function, _EXPOSED, None) is not None:
                found.add(attr_name)
    return sorted(found)


def verb_marks(cls: type, attr_name: str) -> VerbMarks | None:
    """Resolve *cls*'s verb *attr_name*, or ``None`` when it is not a verb of *cls*.

    A verb is one when the nearest definition that says so is ``@cli_exposed``
    rather than ``@cli_hidden``, and the definition the class resolves is an
    async function (a property, a value, a plain function or a static or class
    method shadowing it takes the verb off the class's menu;
    :func:`verb_unavailable` says why; a ``staticmethod`` over a function
    ``@cli_exposed`` itself marked is a verb, called without the host). A
    method that is not overridden keeps all its marks, and so does a class's
    own verb, one no class above defines. A replacement body, one over a
    verb a class above defines, defaults to gated, scoped, no preview, and
    an output directory: ``gate``,
    ``scoped``, ``dry_run_preview`` and ``output_dir`` are read off the
    function ``@cli_exposed`` decorated and the class resolves, never off a
    copy. Presentation fields are inherited unless the override states them:
    the CLI name, help, success message and unfolded errors come from the
    nearest definition that states each, so an override that states nothing
    keeps them, decorated or not; one that states another CLI name inherits
    none of the others (``_same_verb``). Unstated anywhere, they are the
    dashed attribute name, the first line of the nearest docstring, no success
    message and errors folded. The options come from the nearest definition,
    under any name, that names its parameters: an override declared ``(self,
    **kwargs)`` or ``(self, *args, **kwargs)`` takes those of the definition
    it overrides. One name runs one attribute per class
    (``_settle_names``). A class is read once per process: the table is
    dropped when a host class is registered or removed, and a class changed
    after it was read keeps the verbs it had.
    """
    return _verb_table(cls).by_attr.get(attr_name)


def verb_unavailable(cls: type, cli_name: str) -> str | None:
    """Return why *cls* does not offer the verb *cli_name* it names, or ``None``."""
    return _verb_table(cls).why_not.get(cli_name)


def _exposures() -> Iterable[tuple[type, str, str]]:
    """Yield ``(cls, cli_name, attr_name)`` for every registered class and each verb it offers."""
    from ..host.os_profile import HOST_CLASSES
    from ..registry import resolved

    for _name, entry in HOST_CLASSES.items():  # noqa: PERF102 — Registry has no .values(), only .items()
        cls = resolved(entry.cls)
        for cli_name, attr_name in collect_exposed_methods(cls).items():
            yield cls, cli_name, attr_name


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


def iter_exposed_verbs() -> Iterable[tuple[str, str, VerbMarks]]:
    """Yield ``(cli_name, attr_name, marks)`` across all registered host classes.

    First registration of a cli-name wins; *marks* is that class's
    :func:`verb_marks`, whose ``signature`` derives the CLI signature via
    :func:`~otto.cli.param_synth.build_cli_binding`.
    """
    for cls, cli_name, attr_name in _first_exposures():
        marks = verb_marks(cls, attr_name)
        if marks is not None:
            yield cli_name, attr_name, marks


def verb_command(cls: type, cli_name: str, attr_name: str) -> Any:
    """Build the command for *cls*'s verb *attr_name*, with the marks *cls* resolves for it.

    The one place a host class's verb becomes a command, from its
    :func:`verb_marks`: its signature, help, output directory, dry-run
    preview, scope and reservation marker.
    """
    marks = verb_marks(cls, attr_name)
    if marks is None:
        raise ValueError(f"{cls.__name__}.{attr_name} is not an otto host verb")
    try:
        return _synthesize_command(cli_name, attr_name, marks)
    except Exception as refused:
        # Named by class and attribute, whatever refused it (the signature
        # synthesis, a `partial`'s hints, a body the call does not bind to).
        raise ValueError(f"{cls.__name__}.{attr_name}: {refused}") from refused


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


def _synthesize_command(cli_name: str, attr_name: str, marks: VerbMarks) -> Any:
    """Build a vendored-click ``Command`` for *cli_name* via a throwaway Typer.

    The Typer-native way to convert a function — no hand-written click types.
    The async body runs under the command lifecycle via the leaf-invoke
    wrapper's coroutine bridge (``cli/invoke._wrap_invoke``), which wraps
    these synthesized verbs as ``HostGroup`` resolves them. *marks* is the
    verb as its class resolves it (:func:`verb_marks`); the leaf-invoke
    preamble reads its marks off the command's callback.
    """
    cmd_fn = make_method_command(attr_name, marks.signature, cli_name)
    # The verb's per-invocation output-dir preference, on the command callback
    # the leaf-invoke preamble reads it from (`ctx.command.callback`), so
    # read-only verbs (exists/ls/…) that opt out create none. Typer's own
    # callback shim functools-wraps cmd_fn, carrying the marks through to the
    # resolved command's callback.
    setattr(cmd_fn, OUTPUT_DIR_ATTR, marks.output_dir)
    # Same idiom, same reader, for the dry-run seam: whether this verb owns its
    # own preview, and how to resolve the host it names before the seam reports
    # it. Without the first line every host verb would be seam-stopped
    # regardless of what its author declared; without the second, `-n` would
    # exit 0 on a host that does not exist.
    from .invoke import DRY_RUN_REFS_ATTR, EMPTY_SCOPE_ATTR, MASKED_PARAMS_ATTR

    setattr(cmd_fn, DRY_RUN_PREVIEW_ATTR, marks.dry_run_preview)
    setattr(cmd_fn, DRY_RUN_REFS_ATTR, host_dry_run_references)
    # A host verb names its target, which its own lookup judges: under an empty
    # scope `otto host local` still resolves, and any other target is refused there.
    setattr(cmd_fn, EMPTY_SCOPE_ATTR, True)
    # The verb's own scope opt-out, read by the preamble and by help admission.
    setattr(cmd_fn, SCOPED_ATTR, marks.scoped)
    setattr(cmd_fn, GATE_ATTR, marks.gate)
    command = _converted(cli_name, cmd_fn, marks.help)
    _refuse_unbound_call(cli_name, marks, cmd_fn)
    # What the generic dry-run block hides, whatever the body previews: a
    # replacement of `write-file` that stops at the seam echoes no `--data`.
    setattr(
        command.callback, MASKED_PARAMS_ATTR, _masked_params(cli_name, attr_name, marks, command)
    )
    return command


def _converted(cli_name: str, cmd_fn: Callable[..., Any], help_text: str) -> Any:
    """Convert the command body *cmd_fn* to a vendored-click ``Command`` via a throwaway Typer."""
    tmp = typer.Typer()
    tmp.command(name=cli_name, help=help_text or None, cls=_make_verb_command())(cmd_fn)
    converted: Any = typer.main.get_command(tmp)
    return converted.commands[cli_name] if hasattr(converted, "commands") else converted


def _masked_params(cli_name: str, attr_name: str, marks: VerbMarks, command: Any) -> frozenset[str]:
    """Return the names of *command*'s parameters whose values a dry run's generic block hides.

    A parameter is masked when its name, or any of its spellings, is the
    name or a spelling of one of :attr:`VerbMarks.masked` in the definition
    that names them (:attr:`VerbMarks.masked_in`): an override that renames
    the payload but keeps ``--data`` keeps it hidden.
    """
    from ..config._typer import built_spellings

    if not marks.masked or marks.masked_in is None:
        return frozenset()
    named = command
    if marks.masked_in is not marks.signature:
        named = _converted(cli_name, make_method_command(attr_name, marks.masked_in, cli_name), "")
    words = set(marks.masked)
    words.update(w for p in named.params if p.name in marks.masked for w in built_spellings(p))
    return frozenset(
        p.name for p in command.params if p.name in words or words.intersection(built_spellings(p))
    )


def _refuse_unbound_call(cli_name: str, marks: VerbMarks, cmd_fn: Callable[..., Any]) -> None:
    """Refuse a verb whose body, or the definition it passes options to, cannot take them.

    The keywords are the ones dispatch passes (:func:`_dispatch_keywords`):
    the verb's options and the excluded defaults dispatch supplies. They
    must bind to the body's own signature (``follow_wrapped=False``: a
    ``functools.wraps`` wrapper is what runs, whatever signature it names),
    and to that of the definition the options come from when the body passes
    them on (``**kwargs``): a required parameter no option supplies refuses
    it, whatever ``**kwargs`` would accept. A body whose signature cannot be
    read (a callable object) is left to the signature synthesis.
    """
    options = dict.fromkeys(list(cmd_fn.__signature__.parameters)[1:])  # ty: ignore[missing-attribute]
    bound = marks.bound and inspect.isfunction(marks.body)
    body = MethodType(marks.body, _RECEIVER) if bound else marks.body
    keywords = _dispatch_keywords(getattr(cmd_fn, _BINDING_ATTR), options, body)
    checked = {marks.body: (marks.bound, marks.body_name)}
    checked.setdefault(marks.signature, (marks.signature_bound, marks.signature_name))
    for function, (takes_host, name) in checked.items():
        try:
            signature = inspect.signature(function, follow_wrapped=False)
        except (TypeError, ValueError):
            continue
        # The host is the receiver of a bound definition; a staticmethod has none.
        receiver = (None,) if takes_host and inspect.isfunction(function) else ()
        try:
            signature.bind(*receiver, **keywords)
        except TypeError as unbound:
            raise ValueError(
                f"the call dispatch makes for verb {cli_name!r} "
                f"({', '.join(keywords) or 'no keywords'}) does not bind to {name} "
                f"as written: {unbound}"
            ) from None


_RECEIVER = object()
"""The stand-in host a body is bound to, to read the keywords dispatch would pass it."""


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
                rest = super().parse_args(ctx, args)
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
            return rest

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


def _refuse_unavailable(ctx: Any, cls: type, cmd_name: str, verbs: "Collection[str]") -> None:
    """Refuse *cmd_name* by name when *cls* inherits the verb but cannot offer it.

    A TAB is never refused: the verb is simply not on the menu.
    """
    why = verb_unavailable(cls, cmd_name) if cmd_name not in verbs else None
    if why is not None and not getattr(ctx, "resilient_parsing", False):
        raise UsageError(f"No such command {cmd_name!r}: {why}.", ctx=ctx)


def _build_or_why(build: Callable[[], Any]) -> "tuple[Any, str | None]":
    """Return ``(command, None)``, or ``(None, reason)`` when the verb cannot be built.

    Any failure to synthesize one class's verb (a plain ``*args``, a
    ``partial`` whose hints cannot be read, a body the call does not bind to) is that
    verb's refusal, never an error out of menu building.
    """
    try:
        return build(), None
    except Exception as refused:  # noqa: BLE001 — one verb's synthesis failure takes that verb off
        return None, str(refused) or type(refused).__name__


def _add_union_verbs(group: Any) -> None:
    """Add to *group* each verb some registered class offers, from the first that can build it.

    The union menu ``otto host`` reads a line with when it does not know the
    host's class. A class whose verb cannot be built (:func:`_build_or_why`)
    gives way to the next class offering the name.
    """
    state = vars(group)
    state.setdefault("_dynamic_names", set())
    for cls, cli_name, attr_name in _exposures():
        if cli_name in group.commands:
            continue
        command, _why = _build_or_why(partial(verb_command, cls, cli_name, attr_name))
        if command is None:
            continue
        group.add_command(command, cli_name)
        state["_dynamic_names"].add(cli_name)


def _command_or_refusal(ctx: Any, cmd_name: str, built: "tuple[Any, str | None]") -> Any:
    """Return the built command; one that cannot be built is refused by name, or off a TAB."""
    command, why = built
    if why is None:
        return command
    if getattr(ctx, "resilient_parsing", False):
        return None
    raise UsageError(f"No such command {cmd_name!r}: {why}", ctx=ctx)


def _make_host_group() -> "type[TyperGroup]":
    """Build the ``HostGroup`` class lazily (defers ``TyperGroup`` subclassing)."""
    from typer.core import TyperGroup

    class HostGroup(TyperGroup):
        """``otto host`` group: lazily synthesizes dynamic verb commands.

        Scopes the visible/dispatchable set to the resolved host's class.
        """

        _dynamic_names: set[str]

        def _ensure_dynamic(self) -> None:
            _add_union_verbs(self)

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
            # --lab / broken backend) returns None → the full menu, and the
            # leaf raises its own clean error.
            from .invoke import try_ensure_lab

            try_ensure_lab(ctx)
            return host_class_for_id(host_id)

        def scoped_names(self, ctx: Any, cls: type) -> list[str]:
            """Return *cls*'s verb menu: static commands plus its verbs (:func:`_scoped_menu`)."""
            self._ensure_dynamic()
            listed = list(super().list_commands(ctx))
            verbs = collect_exposed_methods(cls)
            # A verb whose command cannot be built is off the menu; typing it says why.
            built = [n for n, a in verbs.items() if self._class_verb(cls, n, a)[1] is None]
            return _scoped_menu(listed, self._dynamic_names, built)

        def scoped_command(self, ctx: Any, cls: type, cmd_name: str) -> Any:
            """Return what *cmd_name* resolves to for *cls* (``None`` if not on its menu).

            A verb the class exposes is built from its own method, even when
            the name is not in ``_dynamic_names`` yet (:func:`_scoped_resolve`).
            """
            self._ensure_dynamic()
            verbs = collect_exposed_methods(cls)
            _refuse_unavailable(ctx, cls, cmd_name, verbs)
            return _scoped_resolve(
                cmd_name,
                self._dynamic_names,
                verbs,
                lambda name: _command_or_refusal(
                    ctx, name, self._class_verb(cls, name, verbs[name])
                ),
                partial(super().get_command, ctx),
            )

        def builtin_provider(self, cls: type, verb: str) -> str | None:
            """Return which built-in class gave *cls* its *verb* (:func:`builtin_verb_provider`)."""
            return builtin_verb_provider(cls, verb)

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
            """Return the verb's command from *cls*'s method; ``ValueError`` if it cannot be."""
            command, why = self._class_verb(cls, cmd_name, attr_name)
            if command is None:
                raise ValueError(why)
            return command

        def _class_verb(self, cls: type, cmd_name: str, attr_name: str) -> Any:
            """Build (and cache) the verb's command from *cls*'s own method, or why it cannot be.

            A verb name shared across classes can carry a different signature per
            class. Cached per ``(cls, cmd_name)`` as ``(command, reason)``
            (:func:`_build_or_why`).
            """
            cache = getattr(self, "_class_cmd_cache", None)
            if cache is None:
                cache = self._class_cmd_cache = {}
            key = (cls, cmd_name)
            if key not in cache:
                cache[key] = _build_or_why(partial(verb_command, cls, cmd_name, attr_name))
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
