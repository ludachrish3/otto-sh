"""Cross-project composition: ordered walks, one debug sweep, and the converge layer.

Where :mod:`otto.project.actions` is what ONE project does to the fleet, this is
what the LAB does: the same verbs, composed across every configured project in
dependency order, plus the host-global steps that belong to no project at all.

Module-level async functions over the ambient context (the
``otto.lab.all_hosts`` idiom), so an instruction, a suite, or a pytest
fixture calls them with no arguments at all -- or with the one options
instance (or :class:`~otto.params.OptionsSource`) its flags arrived on, which
``_call_options`` lays for the call and turns into the one source every body
downstream builds from.

THREE RULES DECIDE EVERY WALK BELOW, AND THE FIRST TWO ARE THE INSTRUCTION
TABLE'S -- :data:`otto.instruction_catalog.PROJECT_INSTRUCTIONS` holds one spec per
name (``walk``, ``continue_on_failure``, ``require_dependencies``,
``combine_results``, ``render``), fixed by whoever declared the name first, so
a project that adds a project instruction gets the same machinery otto's seven use.

* **Direction.** A ``forward`` walk takes dependencies first
  (:attr:`~otto.context.OttoContext.ordered_projects`' own order); ``reverse``
  takes dependents first, because a dependent must come down before the thing
  it depends on. The order is READ, never rewritten -- the walk reverses a
  COPY of the list it is handed; an in-place ``.reverse()`` on a caller's list
  would leave that caller walking backwards.
* **Failure.** Building is fail-fast: installing a dependent on top of a
  dependency that is known to be missing produces a lab nobody can reason
  about. Tearing down and gathering logs are best-effort
  (``continue_on_failure``): every project is attempted, and the first failure is
  what returns -- else the first decline, a step that kept something on
  purpose (``otto.project.actions._reported``), so a decline is never
  folded into Success. A project that will not go must not strand the ones
  after it.
* **Host-global steps are the orchestrator's alone.** Debug logs and toolchain
  tools belong to a host, not to a project (spec section 5), so the per-project
  actions refuse to touch them and this layer performs each ONCE across the
  fleet: the debug sweep AFTER teardown -- teardown-time activity is what those
  logs exist to capture -- and the toolchain steps at the far end, where one
  toolchain shared by every owner can be placed or removed without a project
  taking its neighbours' tooling with it. Netem impairments and otto tunnels
  join them in :func:`cleanup` for the same reason, one step further out: they
  belong to the LAB rather than to any host, and no project's products or dev
  tools put them there.

The orchestrator itself is not overrideable in v1 (recorded decision): a project
customizes by registering its own :class:`~otto.project.actions.ProjectActions`.
"""

import contextlib
import dataclasses
import inspect
import logging
from typing import TYPE_CHECKING, Any

from ..errors import OttoError
from ..instruction_catalog import PROJECT_INSTRUCTIONS, registered_actions_class
from ..params import OptionsSource
from ..result import Result
from ..utils import Status
from .actions import (
    _REQUIRE_PRODUCT_LOGS_CONTRADICTION,
    ProjectActions,
    _reduce_results,
    _reported,
    actions_for,
)
from .options import (
    CleanupOptions,
    GetLogsOptions,
    InstallOptions,
    InstallToolsOptions,
    StatusOptions,
    UninstallOptions,
    UninstallToolsOptions,
)
from .state import (
    Cleanliness,
    CleanlinessItem,
    CleanlinessKind,
    CleanlinessReport,
    InstallState,
    ProjectScopeSummary,
    ProjectStatus,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Generator, Iterable

    from ..config.dependencies import ResolvedDependency
    from ..config.project import Project
    from ..config.scope import Participation, ProjectScope, ProjectScopeError
    from ..host.host import Host
    from ..instruction_catalog import ProjectInstructionBody
    from ..labs.loader import Lab
    from ..run_context import OttoContext

logger = logging.getLogger(__name__)


class InactiveRequiredDependencyError(OttoError):
    """A kept project requires a provider the LABS switched off (activation spec section 4).

    Raised BEFORE any walk: the labs say the provider cannot be here while the
    dependent says it must be handled, which is a contradictory configuration
    rather than a skippable one. Installing the dependent anyway would build a
    lab nobody can reason about -- the same reasoning that makes ``install``
    fail-fast -- and doing it quietly would hide the contradiction behind a
    green exit.

    An EXPLICIT ``--exclude-projects`` of the provider is the operator signing
    off on exactly this ("I installed that one by hand"), so that shape warns
    and proceeds instead. The two are told apart by
    :func:`otto.config.scope.switched_off`, which is attribution and nothing
    else: the combined verdict stays :func:`otto.config.scope.active`'s alone.

    Rooted at :class:`~otto.errors.OttoError` with no stdlib type beneath it,
    like the ``ProjectScopeError`` family it sits beside: this failure never
    existed as a ``ValueError`` a caller could already be catching, and the
    CLI boundary frame (``otto.cli.main``) catches ``OttoError`` and renders
    it as a sentence rather than a traceback.
    """


def _lab() -> "tuple[OttoContext, list[Project]]":
    """Return the active context and the projects to walk, dependencies first -- D3 enforced.

    The context is imported HERE rather than at module scope, matching the
    package's circular-import idiom (:mod:`otto.config` and :mod:`otto.context`
    reach back into hosts): ``import otto.project`` must stay cheap, because
    the default instructions import it at CLI startup.

    THE D3 GATE LIVES HERE BECAUSE THIS IS WHAT EVERY PUBLIC VERB CALLS FIRST,
    and "first" is the whole requirement: the refusal has to land before any
    device is contacted. One seam rather than a line repeated down the module
    means a verb added later cannot forget it, and the two facts the gate needs
    -- the live context and the driving project -- are exactly what this helper
    already goes and gets. The verbs that never reach it directly
    (:func:`is_uninstalled`, the three ``ensure_*``, and ``install --ensure``)
    are gated by the verb they delegate to, before that delegate does anything
    either.

    :func:`cleanup` is the one verb that does not come here: its gate is
    :func:`_cleanup_scope`'s, which its preview makes too.
    """
    from ..run_context import get_context

    ctx = get_context()
    _enforce_current_scope(ctx)
    return ctx, ctx.unscoped.ordered_projects


def _enforce_current_scope(ctx: "OttoContext") -> None:
    """Raise when the DRIVING project's own fleet declaration cannot work (D3's abort).

    THE DRIVING PROJECT IS ``ctx.unscoped.projects[0]`` -- the first ``OTTOPATH``
    entry, the project whose run this is -- and NOT the first project of the walk
    order this module iterates. Those are two different projects in any lab with a
    dependency: :attr:`~otto.context.OttoContext.ordered_projects` is a topological
    reorder, dependencies first, so its head is the thing being depended ON.
    Gating on that one would abort a healthy project's run over a dependency's
    declaration, which is precisely the veto D3's asymmetry exists to prevent.

    The message is :func:`~otto.config.scope.require_current_scope`'s own: it
    holds the verdict, and one place rendering "this project's scope cannot work"
    is what keeps the CLI's wording, bootstrap's D2 refusal and this one
    identical.

    A run with no projects at all has no current project to enforce, and that is
    legal -- ``otto run`` in a bare lab directory.

    The decision is :func:`~otto.config.scope.require_driving_scope`'s, which
    ``otto monitor --live`` calls too; this is the orchestrator's one call site.
    """
    from ..config.scope import require_driving_scope

    require_driving_scope(ctx)


def _participation(
    ctx: "OttoContext",
    projects: "Iterable[Project]",
    verb: str,
    *,
    require_dependencies: bool,
    announce: bool = True,
) -> "Participation":
    """Return the walk's verdict on *projects*, announcing every one it drops (D3's skip).

    THE DEPENDENCY HALF OF D3. A project whose declaration admits no host in this
    run has nothing here to act on, so every walk below leaves it out -- and
    says so, once, at WARNING. Loud is the requirement, not merely correct: a
    lab silently missing one project's products looks exactly like a lab where
    that project's install did nothing, and the operator has no reason to
    suspect a settings file.

    Skipping is also what keeps the walk WORKING rather than merely quiet. Such
    a project's own fleet walk is refused by
    :func:`~otto.config.scope.require_nonempty_fleet` -- its base set is empty
    by construction -- so asking it to install, or merely to answer
    ``is_clean``, raises rather than returning, and one inapplicable dependency
    would take down every verb of the project that depends on it. That is why
    the condition is :func:`~otto.config.scope.unusable_scope`'s WHOLE
    condition and not just ``excluded``: a project whose ``lab_patterns`` match a
    loaded lab while its ``host_patterns`` match no host there is admitted by
    the narrower test, raises out of its own walk, and takes the run with it --
    including ``cleanup``, whose every-step-runs contract then strands the
    debug sweep, the toolchain removal and the tunnel reap.

    An UNDECLARED project is never dropped: no declaration is the whole-lab
    fallback (§6), not an exclusion, and confusing the two would silently
    remove every product-less project from the walks it has always been in.

    THE SWITCH AXIS RIDES ON TOP OF ALL OF THAT, and it does not get its own
    condition here. :func:`~otto.config.scope.active` is the whole verdict --
    exclude switch, then include switch, then the lab inference above, then
    default-on -- because every enforcement point in otto (bootstrap-error
    demotion, instruction dispatch, these walks) has to agree about which
    projects this invocation deals with, and a second copy of the order spelled
    at one of them is a copy that drifts. What is decided HERE is only what to
    SAY: :func:`~otto.config.scope.switched_off` attributes the drop to the
    operator's own flag, because the D3 wording would send someone who typed
    ``-E`` off to fix a settings file that is perfectly correct. The reverse
    matters too -- a lab-inferred skip must NOT claim a switch nobody typed.

    THE DEPENDENCY PASS RUNS OVER THE KEPT PROJECTS, not the dropped ones, and
    that is the point of it: a dropped project's own dependencies are nobody's
    problem this run, while a KEPT project whose provider just went away is about
    to be built on top of something that is not there. Three bits decide what
    happens -- whether the dependency is ``required``, whether the provider
    left by switch or by lab verdict, and whether this walk BUILDS:

    * required + switched off -> WARN and proceed, on every verb. The operator
      excluded it on purpose; "handled externally" is the ordinary reason to
      type ``-E``.
    * required + lab-inactive + *require_dependencies* ->
      :class:`InactiveRequiredDependencyError`. The labs say the provider
      cannot be here while the dependent says it must be, and nobody signed
      off on that. Raised before the walk starts, so no dependent is built
      over a missing dependency.
    * required + lab-inactive + NOT *require_dependencies* -> the same
      contradiction, but a WARNING. See ``require_dependencies`` below.
    * optional, any of the above -> one note naming which reason, so the reader
      knows whether to load a lab or to remove a switch.

    ``require_dependencies`` IS WHY THE REFUSAL DOES NOT REACH TEARDOWN, and
    it is a parameter rather than a test on *verb* because a string comparison
    here is a list one more verb can be forgotten from. The refusal is
    install-shaped by construction -- its whole rationale is that building a dependent on a
    dependency known to be absent produces a lab nobody can reason about, which
    is the same reasoning that makes ``install`` fail-fast. Nothing of the kind
    is true of the other direction: ``uninstall`` and ``cleanup`` take the
    dependent DOWN, and raising there would abort a best-effort teardown from
    its first line, stranding the debug sweep, the toolchain removal, the
    impairment reset and the tunnel reap -- exactly the remnants ``cleanup``
    exists to remove. ``get_logs``, ``cleanliness`` and ``is_clean`` only READ,
    and a report that dies whole is worse than one with a row in it. Those
    callers pass ``require_dependencies=False`` and get the WARNING, so the
    operator still learns about the contradictory configuration on the run
    where they meet it.

    NO DEFAULT, deliberately: a verb added later cannot inherit the wrong arm
    by saying nothing.

    Args:
        ctx: The live context, for its resolved verdicts and its switches.
        projects: The projects about to be walked, in walk order.
        verb: What is being skipped, named in the log line so the reader knows
            which operation left the project out.
        require_dependencies: Whether this walk REQUIRES ITS DEPENDENCIES --
            which is to say, whether it builds onto the lab. True only for
            ``install`` and ``install-tools``; see above for why a teardown or
            a read-only walk must not refuse.
        announce: Whether to log the skips and dependency notes. False only
            for a walk that precedes the one that acts (the body-options
            validation before a real run), so each line is said once per
            dispatch; the refusal still raises either way.

    Returns:
        The verdict: ``kept`` is the projects to walk, in the order they
        arrived, and ``dropped`` the rest, each with its reason. A walk that
        must say why it visited nothing reads that reason here, from the one
        verdict it walked by (:func:`_walk_order`).

    Raises:
        InactiveRequiredDependencyError: *require_dependencies* and a kept
            project requires a provider this run dropped on the LAB axis. See
            that class for why the switch shape warns instead.
    """
    from ..config.scope import announce_dropped, participating
    from ..models.dependencies import normalize_name

    verdict = participating(list(projects), ctx=ctx)
    keep = verdict.kept
    # Keyed by the NORMALIZED name because that is what a dependency
    # declaration is matched on; ``active`` is asked with the raw
    # ``Project.name``, which is how ``scopes_of(ctx)`` is keyed. Two spellings,
    # two lookups, each with the one its own mapping uses.
    dropped: "dict[str, Project]" = {
        normalize_name(d.project.name): d.project for d in verdict.dropped
    }
    if announce:
        announce_dropped(verdict.dropped, verb=verb, log=logger)

    for project in keep:
        for dep in project.dependencies:
            provider = dropped.get(dep.normalized)
            if provider is None:
                continue
            _announce_dropped_provider(
                ctx,
                project,
                provider,
                dep,
                verb,
                require_dependencies=require_dependencies,
                announce=announce,
            )
    return verdict


def _applicable(
    ctx: "OttoContext",
    projects: "Iterable[Project]",
    verb: str,
    *,
    require_dependencies: bool,
    announce: bool = True,
) -> "list[Project]":
    """Return the projects this run applies to: :func:`_participation`'s ``kept``.

    For a walk that needs only the projects to visit; the arguments, the
    announcements and the refusal are :func:`_participation`'s.
    """
    return _participation(
        ctx, projects, verb, require_dependencies=require_dependencies, announce=announce
    ).kept


def _announce_dropped_provider(
    ctx: "OttoContext",
    project: "Project",
    provider: "Project",
    dep: "ResolvedDependency",
    verb: str,
    *,
    require_dependencies: bool,
    announce: bool = True,
) -> None:
    """Say what a kept *project* losing *provider* means -- or refuse the run over it.

    Split out of :func:`_participation` so the arms read as arms of one decision
    rather than as nesting inside two loops; which arm applies, and why
    *require_dependencies* gates the only one that raises, is in that
    function's docstring.
    Why the switch shape is survivable at all is on
    :class:`InactiveRequiredDependencyError`.

    Args:
        ctx: The live context, for its switches and verdicts.
        project: The kept project whose declaration names *provider*.
        provider: The dropped project, as this run resolved it.
        dep: *project*'s resolved entry for it -- ``required`` is the bit that
            decides refuse-versus-note.
        verb: The walk being performed, named in the survivable arm so the
            reader knows which operation decided to carry on.
        require_dependencies: Whether this walk requires its dependencies --
            whether it builds onto the lab; only a build-up refuses.
        announce: Whether to log the survivable arms; the refusal raises
            regardless.

    Raises:
        InactiveRequiredDependencyError: *require_dependencies*, and *dep* is
            required, and *provider* was dropped on the lab axis.
    """
    from ..config.scope import scopes_of, switched_off

    by_switch = switched_off(provider.name, ctx)
    if dep.required and by_switch:
        if not announce:
            return
        logger.warning(
            f"project {project.name!r} requires {provider.name!r}, which was "
            f"switched off (--exclude-projects {dep.normalized}) — "
            f"proceeding as though {provider.name} is handled externally"
        )
        return
    if dep.required:
        scope = scopes_of(ctx)[provider.name]
        labs = ", ".join(scope.loaded_labs) or "(none)"
        if not require_dependencies:
            if not announce:
                return
            logger.warning(
                f"project {project.name!r} requires {provider.name!r}, which is not "
                f"applicable to the loaded lab(s) [{labs}] — continuing, because "
                f"{verb} does not build {project.name} on top of it. A build-up verb "
                f"will refuse until a lab {provider.name} applies to is loaded, or "
                f"--exclude-projects={dep.normalized} declares it handled externally."
            )
            return
        raise InactiveRequiredDependencyError(
            f"project {project.name!r} requires {provider.name!r}, but "
            f"{provider.name} is not applicable to the loaded lab(s) "
            f"[{labs}] "
            f"(lab_patterns: {', '.join(scope.lab_patterns) or '(none)'}). "
            f"Load a lab {provider.name} applies to, or pass "
            f"--exclude-projects={dep.normalized} to declare it handled externally."
        )
    if not announce:
        return
    reason = (
        f"switched off via --exclude-projects {dep.normalized}"
        if by_switch
        else f"not applicable to the loaded lab(s) "
        f"[{', '.join(scopes_of(ctx)[provider.name].loaded_labs) or '(none)'}]"
    )
    logger.warning(
        f"project {project.name!r}: optional dependency {provider.name!r} "
        f"not satisfied for this run — {provider.name} is inactive ({reason})"
    )


def _scope_row(scope: "ProjectScope", *, skipped: bool) -> ProjectScopeSummary:
    """Project one resolved verdict into the row :func:`status` reports it as.

    Sorted here rather than at the renderer because two surfaces already print
    these sets and a frozenset iterates in whatever order it likes: an
    operator comparing two runs must not have to wonder whether the fleet
    changed or only the ordering did.

    *skipped* is the caller's: the verdict cannot know it, because a
    dependency skip changes what a project registers and never what it declared.
    """
    from ..config.scope import unusable_scope

    return ProjectScopeSummary(
        applicable=not scope.excluded,
        usable=not unusable_scope(scope),
        loaded_labs=tuple(scope.loaded_labs),
        applicable_labs=tuple(sorted(scope.applicable_labs)),
        universe=tuple(sorted(scope.universe)),
        host_patterns=tuple(scope.host_patterns),
        skipped=skipped,
    )


@contextlib.contextmanager
def _call_options(opts: Any, default_cls: type) -> "Generator[OptionsSource]":
    """Lay a public function's *opts* for the call and yield the source its bodies build from.

    FOUR SHAPES REACH EVERY PUBLIC FUNCTION, and each arrives at the bodies as
    one source over the values in force (:func:`~otto.params.recorded_in_force`
    and the task's layers, :func:`~otto.params.options_snapshot`):

    * ``None``, the zero-argument call every fixture and converge makes: a
      default *default_cls* instance is the call's own instance, laid with
      :func:`~otto.params.own_options` and read back by *default_cls* alone;
      it gives no other class anything, not even a field of the same name, so
      every other class keeps the invocation's values or its own defaults.
    * An options instance, a caller who built one: laid with
      :func:`~otto.params.use_options`, so every class with a field of the
      same name takes its value, and the source's own instance.
    * An :class:`~otto.params.OptionsSource`, this module handing on a source
      it already has: yielded as it is, nothing laid, which is what keeps
      ``install --ensure`` from rebuilding the flags on the way to the delegate.
    * Anything else (not a dataclass instance): nothing laid and no own
      instance; the bodies build from the values in force alone.
    """
    from ..params import options_snapshot, own_options, recorded_in_force, use_options

    if isinstance(opts, OptionsSource):
        yield opts
        return
    if opts is None:
        inst = default_cls()
        with own_options(inst):
            # Not the source's own instance: that one gives its fields by name
            # (``OptionsSource.build``). The layer alone makes it what
            # *default_cls* reads, through the snapshot's instances.
            yield options_snapshot(recorded_in_force())
        return
    if isinstance(opts, type) or not dataclasses.is_dataclass(opts):
        yield options_snapshot(recorded_in_force())
        return
    with use_options(opts):
        yield options_snapshot(recorded_in_force(), own=opts)


def _body_options(
    bodies: "Iterable[ProjectInstructionBody]", source: OptionsSource
) -> "dict[type, Any]":
    """Build one options instance per distinct body class from *source*: the walk validation.

    Every instance is built before this returns, so a value a later project's
    class rejects raises before the first body runs. A body with no options
    class contributes nothing; two bodies on one class share its instance.
    """
    built: "dict[type, Any]" = {}
    for body in bodies:
        if body.options_cls is not None and body.options_cls not in built:
            built[body.options_cls] = source.build(body.options_cls)
    return built


async def _call_body(method: "Callable[..., Awaitable[Any]]", opts_cls: Any, built: Any) -> Any:
    """Await one body: with its own instance laid (it gives nothing), or bare with no class."""
    from ..params import own_options

    if opts_cls is None:
        return await method()
    instance = built[opts_cls]
    with own_options(instance):
        return await method(instance)


def _walk_order(
    name: str, ctx: "OttoContext", projects: "Iterable[Project]", *, announce: bool = True
) -> "list[tuple[Project, ProjectActions, ProjectInstructionBody]]":
    """Return the ordered (project, actions, body) triples a walk of *name* visits.

    THE ONE WALK: :func:`_run_bodies` (a real run) and
    :func:`project_instruction_body_options` (the per-project options build) both
    resolve their projects through this -- same order (copied before
    ``spec.walk == "reverse"`` reverses it, since ``projects`` may be the
    caller's own list, and an in-place ``.reverse()`` would leave that caller
    walking backwards), same applicability filter (:func:`_participation`, so a project no
    loaded lab applies to is silently skipped, not reported as an absence),
    and the same body resolved per project (:func:`actions_for` +
    ``entry.body_for``) -- so a bad value raises from the identical project, in
    the identical position, whichever caller is walking.

    It raises in two cases, and returns otherwise. ``require_dependencies`` is
    threaded straight to :func:`_participation`: a walk that requires its
    dependencies refuses a kept project whose required provider the labs
    dropped. And a walk that visits NO project because every project that
    contributes *name* was dropped refuses with that project's reason
    (:func:`_refuse_unwalked`). *announce* is threaded to the verdict too: False
    keeps a walk that precedes the acting one from logging each skip a second
    time.

    Both callers pass through this, so the CLI's preparation, the library's
    and a real run's walk refuse alike, before any body runs.
    """
    entry = PROJECT_INSTRUCTIONS.get(name)
    spec = entry.spec
    ordered = list(projects)
    if spec.walk == "reverse":
        ordered.reverse()
    triples: "list[tuple[Project, ProjectActions, ProjectInstructionBody]]" = []
    verdict = _participation(
        ctx, ordered, name, require_dependencies=spec.require_dependencies, announce=announce
    )
    for project in verdict.kept:
        actions = actions_for(project=project, ctx=ctx)
        body = entry.body_for(type(actions))
        # A project instruction otto has no body for: a kept project whose
        # class declares none contributes nothing to walk.
        if body is None:
            continue
        triples.append((project, actions, body))
    if not triples:
        _refuse_unwalked(name, ordered, verdict)
    return triples


def _refuse_unwalked(name: str, projects: "list[Project]", verdict: "Participation") -> None:
    """Refuse *name* when its walk is empty because the run dropped a project that contributes it.

    Called only for a walk that visits no project. Who contributes is
    :func:`~otto.instruction_catalog.contributing_projects`' answer, and why a
    contributor is out is *verdict*'s, the one the walk was decided by. Otto's
    seven never refuse: otto's body is every project's, so their empty walk
    means no project takes part, which the walk reports with its skip lines.
    Nor does a name no project in *projects* contributes (a class registered
    under a name no discovered project has): every project is kept or dropped,
    and a kept contributor is walked, so nothing that contributes was left
    out, and the walk skips as it always has.

    Raises:
        InstructionInactiveError: For the first contributor, in walk order,
            that *verdict* dropped, built from its reason. Its project is the
            one ``-I`` would bring in.
    """
    from ..instruction_catalog import contributing_projects

    reasons = {dropped.project.name: dropped.reason for dropped in verdict.dropped}
    for contributor in contributing_projects(name, projects):
        if contributor is None:
            return  # otto's body: ``[None]`` is the whole answer
        reason = reasons.get(contributor)
        if reason is not None:
            from ..session.errors import InstructionInactiveError

            raise InstructionInactiveError.from_record(
                instruction=name, owner=contributor, reason=reason
            )


async def _run_bodies(
    name: str, ctx: "OttoContext", projects: "Iterable[Project]", source: OptionsSource
) -> "dict[str, Any]":
    """Run every applicable project's body for *name* in the spec's walk order.

    Each body is built ITS OWN options class from *source* (:func:`_body_options`),
    every one before the first body runs, so a value a later project's class
    rejects stops the walk before it touches anything; each body then runs
    with its own instance laid, so ``otto.get_options(type(opts)) is opts``
    inside it. ``continue_on_failure`` False stops after the first failing Result; True
    attempts every project. The dict preserves walk order for the combiner.
    """
    spec = PROJECT_INSTRUCTIONS.get(name).spec
    walk = _walk_order(name, ctx, projects)
    built = _body_options((body for _project, _actions, body in walk), source)
    results: "dict[str, Any]" = {}
    for project, actions, body in walk:
        result = await _call_body(getattr(actions, body.method_name), body.options_cls, built)
        results[project.name] = result
        if isinstance(result, Result) and not result.is_ok and not spec.continue_on_failure:
            break
    return results


def _combine(name: str, results: "dict[str, Any]") -> Any:
    """Apply the spec's combiner, or the default ladder, project name stamped in.

    The default is ``otto.project.actions._reported``'s: the first
    failure, else the first decline (a project that answered an ``is_ok``
    status other than Success, such as a kept docker stack), else Success.

    The project name is baked into the message because the
    :class:`~otto.result.Result` cannot carry it, and "install failed" without
    a project name is not actionable in a multi-project lab.

    THE DEFAULT ARM ONLY JUDGES A :class:`~otto.result.Result`, which is the
    same test ``_run_bodies`` applies to decide whether to stop. A body
    that answers something else -- an install STATE, a count, a row a project's
    own combiner folds -- has no ``is_ok`` to read, and a combiner is exactly
    what a spec declares when its bodies answer in another vocabulary. Reading
    the attribute anyway would turn "this instruction returns something else"
    into an ``AttributeError`` raised out of the orchestrator, on the one
    declaration shape (no ``combine_results``) that never asked for a verdict.
    """
    spec = PROJECT_INSTRUCTIONS.get(name).spec
    if spec.combine_results is not None:
        return spec.combine_results(results)
    stamped = [
        Result(
            status=result.status,
            msg=f"{name} {'failed' if not result.is_ok else 'declined'} in project "
            f"{project_name!r}: {result.msg or result.status.name.lower()}",
        )
        for project_name, result in results.items()
        if isinstance(result, Result) and result.status is not Status.Success
    ]
    # The decline ladder (:func:`_reported`): a failure anywhere outranks a
    # decline, and a decline is reported rather than flattened into Success.
    return _reported(*stamped)


async def _walk(
    name: str, ctx: "OttoContext", projects: "Iterable[Project]", source: OptionsSource
) -> Any:
    """Run and combine: the shape every project instruction's walk shares.

    ``Any``, not ``Result``: the value is whatever the spec's ``combine_results``
    returns -- :func:`~otto.project.state.combine_install_states` hands back an
    :class:`~otto.project.state.InstallState`, and a project's own combiner may
    hand back anything its ``render`` knows how to print. Only the DEFAULT
    combiner answers in Results.
    """
    return _combine(name, await _run_bodies(name, ctx, projects, source))


def _handed_source(kwargs: "dict[str, Any]") -> OptionsSource:
    """Return the values in force with *kwargs* handed over them: a dispatch given no source."""
    from ..params import options_snapshot, recorded_in_force

    return options_snapshot(recorded_in_force(), handed=kwargs)


def project_instruction_body_options(
    name: str,
    ctx: "OttoContext",
    kwargs: "dict[str, Any]",
    *,
    announce: bool = True,
    source: "OptionsSource | None" = None,
) -> "list[Any]":
    """Build every applicable project's own options instance for *name*, in walk order.

    The per-project HALF of what a real run's ``_run_bodies`` builds -- both walk
    the SAME ``_walk_order`` (same projects, same order, same body resolved per
    project), so a bad value raises the identical exception a real run's first
    applicable project would raise, before any device is touched. Two projects that
    never overrode a body's own class share ONE class and so contribute ONE
    instance, matching ``otto.instructions.bind_handler_kwargs``'s
    own-class-once rule for a standalone instruction.

    Called on EVERY dispatch of a project instruction, before
    :func:`run_project_instruction`, through :func:`prepare_project_instruction`
    (the ``otto run <name>`` leaf and :func:`otto.instructions.run_instruction`)
    -- so a bad value in a body's
    own options fails the same way whether or not a dry run was requested.
    Under ``--dry-run`` the leaf also prints what this returns. The seven
    first-party entry points (``install``, ...) build their own base options
    class again on the real path, but that class is one of the bodies walked
    here too, so this already validates it.

    *announce* is False when a real run's walk follows, so each skipped project
    and dependency note is logged once, by the walk that acts; a dry run's
    walk is the only one and announces.

    The instances are built from *source*; with none, from the values in
    force with *kwargs* handed over them (as :func:`run_project_instruction`
    builds). A body with no options class contributes nothing.

    Raises:
        InactiveRequiredDependencyError: A walk that requires its dependencies
            keeps a project whose required provider the run dropped
            (``_participation``, threaded through ``_walk_order``).
        otto.session.InstructionInactiveError: The walk visits no project because every
            project that contributes *name* was dropped: the first such
            contributor's reason (``_refuse_unwalked``, over
            :func:`~otto.instruction_catalog.contributing_projects` and the
            walk's own participation verdict).

    Both are raised by the one walk, ``_walk_order``, exactly as a real
    run's walk raises them, before either builds anything.
    """
    if source is None:
        source = _handed_source(kwargs)
    walk = _walk_order(name, ctx, ctx.unscoped.ordered_projects, announce=announce)
    return list(_body_options((body for _project, _actions, body in walk), source).values())


@dataclasses.dataclass(frozen=True)
class PreparedInstruction:
    """What :func:`prepare_project_instruction` prepared for one dispatch.

    *own* holds each applicable body class's instance, one per distinct
    class, in walk order; *source* is what the run walks with, holding those
    very instances.
    """

    own: "list[Any]"
    source: OptionsSource


def prepare_project_instruction(
    name: str,
    ctx: "OttoContext",
    kwargs: "dict[str, Any]",
    *,
    announce: bool,
    source: "OptionsSource | None" = None,
) -> PreparedInstruction:
    """Build *name*'s body instances once, and the source its run walks with: the one preparation.

    Returns :func:`project_instruction_body_options`' instances and *source*
    (with none, the values in force with *kwargs* handed over them) holding
    those very instances, so :func:`run_project_instruction` hands each body
    the object that was validated and builds none again. The ``otto run
    <name>`` leaf and :func:`otto.instructions.run_instruction` both call it.
    """
    if source is None:
        source = _handed_source(kwargs)
    own = project_instruction_body_options(name, ctx, kwargs, announce=announce, source=source)
    instances = {**source.instances, **{type(instance): instance for instance in own}}
    return PreparedInstruction(own=own, source=dataclasses.replace(source, instances=instances))


####################
#  Fleet dispatch
####################

# The host-global sweeps below dispatch through the HOST INSTANCE, never through
# an unbound ``BaseHost`` attribute -- see the note above the twin helpers in
# :mod:`otto.project.actions` for why (``do_for_all_hosts`` calls the function
# object it is handed, so a class attribute freezes out every host-class
# override, ``get_debug_logs`` and ``install_toolchain_tools`` above all).


async def _dispatch_get_debug_logs(host: "Host") -> Result:
    """Fetch *host*'s debug logs through the host's OWN method."""
    return await host.get_debug_logs()


async def _dispatch_install_toolchain_tools(host: "Host") -> Result:
    """Install *host*'s toolchain tools through the host's OWN method."""
    return await host.install_toolchain_tools()


async def _dispatch_remove_toolchain_tools(host: "Host") -> Result:
    """Remove *host*'s toolchain tools through the host's OWN method."""
    return await host.remove_toolchain_tools()


async def _dispatch_toolchain_tools_absent(host: "Host") -> bool:
    """Ask *host* whether its toolchain tools are gone, through its OWN method."""
    return await host.toolchain_tools_absent()


async def _sweep_debug_logs(ctx: "OttoContext") -> Result:
    """Gather every fleet host's debug logs -- the one sweep per operation."""
    return _reduce_results(await ctx.do_for_all_hosts(_dispatch_get_debug_logs))


####################
#  Lab infrastructure
####################

# NEITHER OF THE TWO STEPS BELOW IS A FLEET WALK, and that is why they do not
# dispatch through ``do_for_all_hosts`` like everything above. A netem qdisc
# and a tunnel are LAB objects: an impairment is placed per LINK (whose two
# ends are two different hosts), and a tunnel is a chain of processes across
# every hop it crosses. ``otto.link`` and ``otto.tunnel`` already own the
# lab-wide sweeps -- with the refusals, the post-mutation verifies and the
# dry-run planning that go with them -- so this layer hands each the lab and
# reports what comes back. Nothing here builds a `tc` or a `kill`.
#
# Both are imported inside the call, like everything else this module looks up:
# ``import otto.project`` must stay cheap, because the default instructions
# import it at CLI startup, and ``otto.link.manage`` alone drags in the daemon
# and sentinel modules that ``otto.link``'s own package __getattr__ exists to
# keep off cheap importers.


def _live_refusals(lab: "Lab", skipped: "list[str]") -> "list[str]":
    """Return the ``repair_all`` skips of links worth reporting, dropping the structural ones.

    ``repair_all`` files every refusal in one bucket, and two very different
    facts land there. A link ``repair_all`` COULD NEVER HAVE REPAIRED -- every
    hop edge to the local host is one -- was refused before any device was
    asked, and there is nothing for a cleanup to say about it: the lab is not
    dirtier for having hop edges.
    A link whose placement hosts are not marked ``netem_capable`` is the same
    kind of fact: lab data says otto never impairs it, and the sweep asks no
    host about it.
    A link that COULD have been repaired and was declined anyway (a foreign
    qdisc, a host with no impairer) is the opposite: something may well be on that netdev, and otto
    has just declined to take it off.

    "COULD NEVER HAVE REPAIRED" IS NOT "COULD NEVER HAVE BEEN IMPAIRED", and
    the line is drawn where the sweep draws it. ``repair_all`` clears through
    the clearing resolution, which drops a direction whose origin lacks the
    flag and keeps the rest (an end with no interface is placed by route), so
    a link with ONE flagged end is acted on at that end. A decline there (a foreign
    root qdisc on the named end) is a live one and is reported. A skip is
    dropped only when that same resolution leaves no site at all.

    Reporting both would make ``cleanup`` unable to return Success on any real
    lab -- every hop-less host has a hop edge to the local host -- which would drain
    the decline of its meaning exactly when it carries the most: a genuine
    foreign-qdisc refusal would be status-indistinguishable from the standing
    noise, and every message would carry N lines nobody can act on.

    The split is asked, not parsed:
    :func:`~otto.link.resolve.clears_no_site` asks the very resolution the
    sweep places through, so this cannot drift from what the sweep did. THE
    DROP IS BY LINK ID, NOT BY REASON: the match is on ``repair_all``'s own
    ``"<link id>: <why>"`` prefix, so every skip filed against a link with no
    site goes, whatever text it carries. That discards nothing, because such
    a link is refused from lab data before any device is contacted, so its
    one skip entry IS the structural one.
    """
    from ..link.resolve import clears_no_site

    structural = tuple(f"{link.id}: " for link in lab.static_links() if clears_no_site(lab, link))
    if not structural:
        return list(skipped)
    return [entry for entry in skipped if not entry.startswith(structural)]


async def _reset_impairments(ctx: "OttoContext") -> Result:
    """Repair every lab link that can carry otto's netem, and clear what no link places.

    Goes through :func:`otto.link.manage.repair_all`, which walks the lab's own
    static links -- refusing the ones it could never have impaired -- and keeps
    the :func:`otto.link.sitecore.ensure_not_foreign` rail: a root qdisc otto
    did not create is never cleared. That rail is the reason this step is not a device-side "delete
    every qdisc" enumeration -- such a sweep would clobber the ``tc``
    configuration a human put on a shared host, and a cleanup that does that
    once is a cleanup nobody runs again. Where no link places, only a tree or a
    device with otto's own mark is cleared, whoever made it.

    ``repair_all`` never raises. Its outcomes become four different answers,
    because they are four different facts:

    * :attr:`~otto.link.manage.RepairAllReport.failures` -- a link or an
      interface otto tried and could not repair (host down, a clear that did
      not take), or a host it could not fully read. A failure.
    * :attr:`~otto.link.manage.RepairAllReport.skipped` -- a link otto DECLINED
      to touch, once :func:`_live_refusals` has dropped the links that were
      never impairable in the first place. Not a failure, and not a success
      either: see :func:`_reported`. The reasons are named rather than counted,
      matching what ``otto link repair --all`` prints from the same bucket.
    * :attr:`~otto.link.manage.RepairAllReport.out_of_scope` -- a link with an
      end on a host this lab scope does not load: the loaded ends were
      cleared, the other is not this scope's to clear. Declined, like a skip,
      when otto cleared something on the loaded end; dropped when it cleared
      nothing, since the link was never impaired from here.
    * :attr:`~otto.link.manage.RepairAllReport.dry_run` -- nothing was read and
      nothing was reset. ``Status.NotRun``, the dry-run contract's own answer
      for an acting verb, rather than the Success an empty report would
      otherwise be indistinguishable from.
    """
    from ..link.manage import describe_out_of_scope, repair_all

    # The whole lab, past any scope: an impairment on a host that left the run's
    # scope is still this cleanup's to reset, and status reads the same lab.
    report = await repair_all(lab=ctx.unscoped.lab)
    if report.dry_run:
        return Result(
            status=Status.NotRun,
            msg="dry run: no link was read and no impairment was reset",
        )
    # An out-of-scope link is named only when otto cleared something on the end
    # it can see: then the far end, which this scope cannot look at, may still
    # carry the rest. One that cleared nothing is dropped, like a structural
    # refusal: `run status` already reads it as clean.
    outside = [describe_out_of_scope(r) for r in report.out_of_scope if r.cleared]
    sites = report.skipped_sites
    links = _live_refusals(ctx.unscoped.lab, [s for s in report.skipped if s not in sites])
    declined = "; ".join([*links, *sites, *outside])
    if report.failures:
        also = f" (declined: {declined})" if declined else ""
        failed = "; ".join(report.failures)
        return Result(status=Status.Failed, msg=f"impairment reset failed: {failed}{also}")
    if declined:
        return Result(status=Status.Skipped, msg=f"impairment reset declined: {declined}")
    return Result(status=Status.Success)


async def _remove_tunnels(ctx: "OttoContext") -> Result:
    """Reap every otto tunnel in the lab, and report anything that survived.

    Goes through :func:`otto.tunnel.manage.remove_all_tunnels`, which is
    already discovery-driven, lab-wide and owner-agnostic: it reaps every
    sentinel-tagged process on every ``has_bash`` host, from the processes
    themselves rather than from lab data, so a tunnel added by a colleague or
    by a crashed run comes down with the rest.

    :attr:`~otto.tunnel.manage.RemovedReport.survivors` is a FAILURE, and it is
    the whole reason that report re-scans after killing: a process still
    present after the kill is a tunnel still carrying traffic, and reporting
    the reap on the strength of ``removed_ids`` alone would call that clean.
    An unreachable host is a failure for the sibling reason -- the scan never
    saw it, so a tunnel outlives the reap on exactly those hosts, which is why
    ``otto tunnel remove --all`` exits 1 on them too.
    """
    from ..tunnel.manage import remove_all_tunnels

    # The whole lab, as the reset above and status read it.
    report = await remove_all_tunnels(lab=ctx.unscoped.lab)
    if report.plan is not None:
        return Result(
            status=Status.NotRun,
            msg="dry run: no host was scanned for tunnel processes and none was reaped",
        )
    if report.survivors:
        still = ", ".join(f"{host_id}/{pid}" for host_id, pid in report.survivors)
        return Result(status=Status.Failed, msg=f"tunnel processes survived the kill: {still}")
    if report.unreachable:
        return Result(
            status=Status.Failed,
            msg=f"tunnel reap could not reach: {', '.join(report.unreachable)}",
        )
    return Result(status=Status.Success)


####################
#  Lifecycle
####################


async def install(*, opts: "InstallOptions | OptionsSource | None" = None) -> Result:
    """Install every project's products, dependencies first, stopping at the first failure.

    With ``ensure``, this is :func:`ensure_installed` instead: the lab's
    current state is consulted and only the missing work is done (that is what
    the CLI's ``install --ensure`` passes). ``recover_partial`` is forwarded
    there and means nothing without it -- a plain install has no state to
    recover from, it just installs.
    """
    with _call_options(opts, InstallOptions) as source:
        if source.build(InstallOptions).ensure:
            return await ensure_installed(opts=source)
        return await _install(source)


async def _install(source: OptionsSource) -> Result:
    """Walk the install with no converge branch -- the arm ``--ensure`` comes back to.

    SEPARATE FROM :func:`install` SO THE CONVERGE CANNOT LOOP. The flags reach
    :func:`ensure_installed` unchanged, ``ensure`` among them, so a converge
    that finished by calling ``install`` again would read that same True and
    converge forever.
    """
    ctx, projects = _lab()
    return await _walk("install", ctx, projects, source)


async def uninstall(*, opts: "UninstallOptions | OptionsSource | None" = None) -> Result:
    """Uninstall every project in reverse order (best-effort), then sweep debug logs once.

    Product logs come off inside each project's own uninstall, before that project's
    teardown. The host-level debug sweep is this layer's, and runs after EVERY
    project has torn down: those logs belong to no project, teardown-time activity is
    what they exist to capture, and N projects each sweeping the same host would
    mean N transfers with each overwriting the last.
    """
    with _call_options(opts, UninstallOptions) as source:
        base = source.build(UninstallOptions)
        ctx, projects = _lab()
        torn = await _walk("uninstall", ctx, projects, source)
        if not base.debug_logs:
            return torn
        return _reported(torn, await _sweep_debug_logs(ctx))


async def cleanup(*, opts: "CleanupOptions | OptionsSource | None" = None) -> Result:
    """Clean the lab: every project, the debug logs, the toolchain, impairments, tunnels.

    Strictly more than :func:`uninstall`: each project also removes its own dev
    tools, the host-global toolchain tools come off, and the lab's own
    infrastructure -- netem impairments and otto tunnels -- comes down with
    them. The last three steps are here and nowhere else: one toolchain serves
    every owner on a host, and an impairment or a tunnel belongs to no project at
    all, so a project performing any of them would act for its neighbours.

    ORDERING, AND THE LAST STEP IS THE ONE THAT MATTERS. The debug sweep is
    taken before the toolchain goes, so no log retrieval depends on tooling
    this step is deleting. **The tunnel reap is last of all, because a tunnel
    can BE the access path to a host**: reaping it earlier severs the
    connection the project walk, the log sweep and the toolchain removal still
    need. Resetting impairments sits immediately before it for the mirrored
    reason -- clearing delay and loss off a link only improves the path
    everything above ran over, so it can afford to wait until they are done.

    Every step runs even when an earlier one failed, and the first failure is
    what returns: a best-effort teardown that abandons the steps after a
    failure leaves exactly the remnants ``cleanup`` exists to remove. A link
    otto DECLINED to repair -- a foreign qdisc, a host with no impairer --
    is reported WITHOUT failing the run: the result comes back
    ``Status.Skipped`` naming each one, which is ``is_ok`` and is deliberately
    not ``Status.Success``, because something otto did not take off is still
    there. A link that could never have been impaired at all -- every hop
    edge to the local host -- is dropped from that report instead, because a
    lab is not dirtier for having hop edges and reporting them would leave
    ``cleanup`` unable to answer Success on any real lab.

    WHEN NO HOST IS IN PLAY (:meth:`~otto.context.OttoContext.empty_scope_refusal`
    has a refusal), cleanup still runs, because it is the recovery verb. The
    driving project's scope is not enforced. A project that does not take part
    is skipped with its usual warning, and one forced on with ``-I`` whose
    fleet has no host in play is skipped with one of its own. The debug-log
    sweep and the toolchain removal need a host, so each is declined
    (``Status.Skipped``) with ``<step> skipped: no host is in play``, one line
    each, after any decline of the impairment reset. The impairment reset and
    the tunnel reap run lab-wide as always, so the run still answers
    ``is_ok`` when they succeed.
    """
    from ..run_context import get_context

    with _call_options(opts, CleanupOptions) as source:
        base = source.build(CleanupOptions)
        ctx = get_context()
        scope = _cleanup_scope(ctx)
        cleaned = await _walk("cleanup", ctx, scope.projects, source)
        # No host is in play: the steps that need one are declined, saying so,
        # and the lab-wide reset and reap below still run.
        declined = _declined_fleet_steps(base, scope.empty)
        fleet: "list[Result]" = []
        if not declined:
            swept = (
                await _sweep_debug_logs(ctx) if base.debug_logs else Result(status=Status.Success)
            )
            removed = _reduce_results(await ctx.do_for_all_hosts(_dispatch_remove_toolchain_tools))
            fleet = [swept, removed]
        repaired = (
            await _reset_impairments(ctx)
            if base.reset_impairments
            else Result(status=Status.Success)
        )
        reaped = (
            await _remove_tunnels(ctx) if base.remove_tunnels else Result(status=Status.Success)
        )
        return _with_declined_steps(_reported(cleaned, *fleet, repaired, reaped), declined)


_DEBUG_LOG_SWEEP = "debug-log sweep"
"""Cleanup's fleet step that gathers every host's debug logs, as its decline names it."""

_TOOLCHAIN_REMOVAL = "toolchain removal"
"""Cleanup's fleet step that removes every host's toolchain tools, as its decline names it."""


@dataclasses.dataclass(frozen=True)
class _CleanupScope:
    """What cleanup's scope preflight decided: the empty-scope refusal and the projects to walk."""

    empty: "ProjectScopeError | None"
    """The run's ``OttoContext.empty_scope_refusal()``; ``None`` with a host in play."""

    projects: "list[Project]"
    """The projects cleanup walks, dependencies first."""


def _cleanup_scope(ctx: "OttoContext") -> _CleanupScope:
    """Make cleanup's scope preflight, for its run and its preview alike, before any device.

    With a host in play the driving project's scope is enforced as for every
    other verb (:func:`_enforce_current_scope`, D3). With none it is not: the
    recovery verb must still reset and reap lab-wide. The projects are
    :func:`_cleanup_projects`', and the skips it announces are announced once.
    """
    empty = ctx.empty_scope_refusal()
    if empty is None:
        _enforce_current_scope(ctx)
    return _CleanupScope(empty, _cleanup_projects(ctx, ctx.unscoped.ordered_projects, empty))


def _cleanup_projects(
    ctx: "OttoContext", projects: "list[Project]", empty: "ProjectScopeError | None"
) -> "list[Project]":
    """Return the projects cleanup walks, for :func:`_cleanup_scope`.

    *empty* is the run's ``OttoContext.empty_scope_refusal()``. With a host in
    play (``None``) that is every project, and the walk's own
    :func:`_applicable` drops the ones that do not take part. Under an empty
    scope a project that takes part but whose own fleet has no host in play
    (forced on with ``-I``) is left out too, with one WARNING, because its
    fleet walk would refuse.
    """
    if empty is None:
        return list(projects)
    taking_part = {project.name for project in ctx.projects}
    kept: "list[Project]" = []
    for project in projects:
        if project.name in taking_part and not ctx._owner_in_play(project.name):  # noqa: SLF001 — a project's own hosts in play
            logger.warning(
                f"cleanup skipped for project {project.name!r}: its fleet has no host in play"
            )
            continue
        kept.append(project)
    return kept


def _declined_fleet_steps(opts: CleanupOptions, empty: "ProjectScopeError | None") -> "list[str]":
    """Return the fleet steps cleanup declines, in run order, for its run and its preview alike.

    None with a host in play (*empty* ``None``). Under an empty scope, the
    steps that need a host: the debug-log sweep when *opts* asks for it, and
    the toolchain removal. Each is reported as :func:`_no_host_in_play_line`.
    """
    if empty is None:
        return []
    return [*([_DEBUG_LOG_SWEEP] if opts.debug_logs else []), _TOOLCHAIN_REMOVAL]


def _with_declined_steps(outcome: Result, declined: "list[str]") -> Result:
    """Add the fleet steps an empty-scope cleanup declined to its *outcome*, one line each.

    *declined* is :func:`_declined_fleet_steps`' answer; with none, *outcome*
    is returned as it is, and so is an *outcome* that is not ``is_ok`` (a
    failure outranks a decline). Otherwise the result is a decline whose
    message leads with *outcome*'s own decline, when there is one (an
    impairment reset that left otto state on the wire is the actionable
    line), then one :func:`_no_host_in_play_line` per declined step.
    """
    if not declined or not outcome.is_ok:
        return outcome
    lines = [_no_host_in_play_line(step) for step in declined]
    if outcome.status is not Status.Success and outcome.msg:
        lines.insert(0, outcome.msg)
    return Result(status=Status.Skipped, msg="\n".join(lines))


def _no_host_in_play_line(step: str) -> str:
    """Return the line naming a fleet *step* an empty-scope cleanup declined."""
    return f"{step} skipped: no host is in play"


####################
#  Logs
####################


async def get_logs(*, opts: "GetLogsOptions | OptionsSource | None" = None) -> Result:
    """Gather every project's product logs (best-effort), then sweep debug logs once.

    Walk order is immaterial here, so it is the natural one. Each project hauls
    its own products' logs -- those are owner-scoped -- while the single debug
    sweep is host-level and this layer's, exactly as in :func:`uninstall`.

    ``require_product_logs`` with ``product_logs=False`` is a contradiction and
    is refused up front. The per-project actions refuse it too, but that refusal
    never fires in a lab with no projects, and a requirement that is parsed but
    unenforceable would report success having promised logs nobody went looking
    for.
    """
    with _call_options(opts, GetLogsOptions) as source:
        base = source.build(GetLogsOptions)
        if base.require_product_logs and not base.product_logs:
            return Result(status=Status.Error, msg=_REQUIRE_PRODUCT_LOGS_CONTRADICTION)
        ctx, projects = _lab()
        hauled = await _walk("get-logs", ctx, projects, source)
        if not base.debug_logs:
            return hauled
        return _reported(hauled, await _sweep_debug_logs(ctx))


####################
#  Tools
####################


async def install_tools(*, opts: "InstallToolsOptions | OptionsSource | None" = None) -> Result:
    """Install every project's dev tools, then (when asked) the host toolchains.

    Fail-fast like :func:`install`, and in the same order as the host verb it
    composes: dev tools first, then the toolchain sweep, which is skipped
    entirely when the dev walk failed rather than layering a toolchain on top
    of tooling that is known to be missing.

    THE TOOLCHAIN HALF IS ONLY HERE. A host has one toolchain shared by every
    owner, so ``ProjectActions.install_tools`` acts on ``opts.dev`` only and
    leaves ``opts.toolchain`` to this sweep; if this sweep were dropped,
    asking for a toolchain would be a silent no-op end to end.
    """
    with _call_options(opts, InstallToolsOptions) as source:
        base = source.build(InstallToolsOptions)
        ctx, projects = _lab()
        installed = await _walk("install-tools", ctx, projects, source)
        if not installed.is_ok or not base.toolchain:
            return installed
        placed = _reduce_results(await ctx.do_for_all_hosts(_dispatch_install_toolchain_tools))
        return _reported(installed, placed)


async def uninstall_tools(*, opts: "UninstallToolsOptions | OptionsSource | None" = None) -> Result:
    """Remove every project's dev tools, then (when asked) the host toolchains.

    Best-effort end to end, like :func:`cleanup` and unlike
    :func:`install_tools`: projects come down in reverse order, each one is
    asked even after one fails, and the toolchain sweep runs even after a
    failed dev walk, because a tool that will not unload is no reason to leave
    the rest of the tooling behind. Products are not touched.

    The toolchain half is only here, for the reason :func:`install_tools`
    gives.
    """
    with _call_options(opts, UninstallToolsOptions) as source:
        base = source.build(UninstallToolsOptions)
        ctx, projects = _lab()
        removed = await _walk("uninstall-tools", ctx, projects, source)
        if not base.toolchain:
            return removed
        swept = _reduce_results(await ctx.do_for_all_hosts(_dispatch_remove_toolchain_tools))
        return _reported(removed, swept)


####################
#  Questions
####################


def _counts(actions: ProjectActions) -> bool:
    """Whether *actions*' project contributes to the lab-level install state.

    A project that owns no products anywhere AND registered no actions of its own
    (a docs-only project, say) has no install state to contribute; counting it
    would drag every aggregate to PARTIAL forever. A project with a registered
    subclass is always counted -- it opted into having an opinion, and its
    ``status()`` may well be computed from something otto cannot see.
    """
    return actions.owns_products or registered_actions_class(actions.project.name) is not None


async def status(*, opts: "StatusOptions | OptionsSource | None" = None) -> ProjectStatus:
    """Report each counted project's install state, the lab aggregate, and who was left out.

    A project the counted-project rule excludes is absent from
    :attr:`~otto.project.state.ProjectStatus.projects` entirely rather than
    present with a made-up state.

    A project WHOSE DECLARATION ADMITS NO HOST HERE -- no loaded lab applies to
    it, or none of the hosts in the labs that do match its ``host_patterns`` --
    is left out for a different reason and reported differently. It is never
    asked: ``status()`` reaches the fleet, and its fleet is empty by
    declaration, so it has no state to fold, and
    folding one in would drag a lab of applicable projects to PARTIAL and send
    :func:`ensure_installed` into a teardown over a project it cannot install.
    But dropping it silently would leave an operator with a project that simply
    vanished from the report meant to explain the lab, so
    :attr:`~otto.project.state.ProjectStatus.scoping` carries every project's
    verdict and the renderer prints "not applicable" beside it. Every parsed
    project's, in fact: a project the dependency pass skipped is never asked either,
    but its declaration still narrows the fleet, so its verdict is carried
    marked :attr:`~otto.project.state.ProjectScopeSummary.skipped`. No warning is
    logged for that case, unlike the acting walks: the answer IS the display.

    A SWITCHED-OFF project is left out by the same predicate and DOES get a line,
    and the asymmetry is deliberate rather than an oversight. Every reason a
    lab verdict can leave a project out is already printed in the scoping rows
    beside it; nothing anywhere in this report records that ``-I``/``-E`` was
    typed at all, so without the line the project is simply gone from a display
    whose whole job is to account for the lab. Warning on both axes instead
    would put a line in front of every operator whose lab merely does not
    include some project, which is the ordinary case and not news.
    """
    from ..config.scope import inactive_reason, scopes_of, switched_off_message

    # THE TABLE'S OWN BODY AND COMBINER, exactly as :func:`_run_bodies` and
    # :func:`_combine` use them. This walk is hand-written rather than theirs --
    # the counted-project rule and the scoping rows are status' alone -- but a
    # project that overrode ``status`` must be dispatched and folded the same way
    # here as everywhere else, and a hard-coded method name plus a direct call
    # to the combiner is the second copy that drifts from the spec.
    entry = PROJECT_INSTRUCTIONS.get("status")
    ctx, projects = _lab()
    # Every verdict, in OTTOPATH order, and not only the walked projects': a
    # project the dependency pass skipped still declared its fleet, and a
    # declaration that narrows the walk must not be missing from the display
    # that explains it. Actions and the install state walk only `projects`.
    walked = {project.name for project in projects}
    scoping: "dict[str, ProjectScopeSummary]" = {}
    for project in ctx.unscoped.projects:
        scope = scopes_of(ctx).get(project.name)
        if scope is not None:
            scoping[project.name] = _scope_row(scope, skipped=project.name not in walked)
    counted: "list[tuple[Project, ProjectActions, ProjectInstructionBody]]" = []
    for project in projects:
        # The walks' own predicate, not a copy of its condition: a project they
        # leave out has no state to fold, and asking it for one reaches a fleet
        # that is empty by declaration -- which raises, out of a READING verb.
        reason = inactive_reason(project.name, ctx)
        if reason is not None:
            if reason.reason == "excluded":
                logger.warning(switched_off_message(reason, "status"))
            continue
        actions = actions_for(project=project, ctx=ctx)
        if _counts(actions):
            body = entry.body_for(type(actions))
            # Unreachable for the same reason as in _run_bodies: otto's own
            # status body is in the table, and it declares an options class.
            if body is None or body.options_cls is None:  # pragma: no cover
                continue
            counted.append((project, actions, body))
    with _call_options(opts, StatusOptions) as source:
        # Every counted body's options are built before the first is asked.
        built = _body_options((body for _project, _actions, body in counted), source)
        states: "dict[str, InstallState]" = {}
        out_of_date: "dict[str, list[str]]" = {}
        for project, actions, body in counted:
            method = getattr(actions, body.method_name)
            states[project.name] = await _call_body(method, body.options_cls, built)
            # Freshness is asked of an INSTALLED project only: it never changes
            # the state, and a project that is not fully installed gets the
            # install anyway.
            if states[project.name] is InstallState.INSTALLED:
                stale = await actions.out_of_date()
                if stale:
                    out_of_date[project.name] = stale
    return ProjectStatus(
        overall=_combine("status", states),
        projects=states,
        scoping=scoping,
        out_of_date=out_of_date,
    )


async def is_uninstalled() -> bool:
    """Whether the lab aggregate is UNINSTALLED -- no counted project has a product on.

    DELIBERATELY UNPAIRED: there is no lab-level ``is_installed()``, and adding
    one is the change to refuse. False on such a boolean would mean PARTIAL and
    UNINSTALLED alike -- the exact conflation
    :class:`~otto.project.state.InstallState`'s third
    member exists to resolve, and the callers most likely to ask are the
    converges, which must tell those two apart to choose between installing and
    tearing the remnants down first. Everything except "is there nothing
    installed at all" reads :func:`status`.
    """
    return (await status()).overall is InstallState.UNINSTALLED


####################
#  Cleanliness probes
####################

# ONE PROBE PER AXIS, TWO CONSUMERS, AND THEY DIFFER ONLY IN WHAT THEY DO WITH
# A NON-FACT. :func:`is_clean` must refuse to answer when something would not
# say -- a converge that cleans on an unread state acts on nothing anybody
# established -- while :func:`cleanliness` must print the rows it did get and
# MARK the rest, because a display that dies on one unreachable host shows
# nothing about the twelve that answered. Both duties are real, and neither may
# get its own copy of "what does a leftover look like": that mirrored logic is
# precisely what drifts, and a cleanliness check that disagreed with `cleanup`
# is the split-brain this package exists to prevent.
#
# So every probe below answers in :class:`~otto.project.state.CleanlinessItem`
# rows that CARRY the refusal instead of raising it, and each consumer decides
# what to do with one.


def _row(kind: "CleanlinessKind", name: str, clean: bool, detail: str = "") -> CleanlinessItem:
    """One row whose answer was actually obtained."""
    return CleanlinessItem(
        kind=kind,
        name=name,
        state=Cleanliness.CLEAN if clean else Cleanliness.DIRTY,
        detail=detail,
    )


def _unreadable(
    kind: "CleanlinessKind", name: str, error: BaseException, detail: str
) -> CleanlinessItem:
    """One row nobody could read: the refusal held, plus a phrase to print.

    *detail* is deliberately not ``str(error)``. The exception is raised on its
    own by :func:`is_clean` and has to name its subject to be readable there;
    the row already carries that name in a column of its own, so repeating it
    in the cell beside it is noise in the only surface that prints both.
    """
    return CleanlinessItem(
        kind=kind, name=name, state=Cleanliness.UNKNOWN, detail=detail, error=error
    )


def _verdict(items: "Iterable[CleanlinessItem]") -> bool:
    """Reduce one axis' rows to ``is_clean``'s boolean, raising what nobody read.

    A DEFINITIVE DIRTY ANSWER OUTRANKS AN UNREADABLE ROW IN EITHER ORDER, which
    is why nothing is raised until the whole axis has been walked. An
    incomplete scan matters only while the answer is still open: once one link
    has been seen carrying netem -- or one tunnel found running -- the lab needs
    cleaning, and a host that failed to answer cannot make it clean again.
    Raising there would refuse a question otto has already answered, and strand
    :func:`ensure_clean` on a lab it can see needs cleaning.

    Otherwise the first unreadable row's own exception is raised UNWRAPPED: an
    unreachable host, a ``tc`` that is not installed and a dry run's declined
    read are three different classes, and the callers that handle them are
    written against those types. ``error`` is non-None on exactly the UNKNOWN
    rows -- :class:`~otto.project.state.CleanlinessItem` pins the two to each
    other in both directions -- which is what makes the single assignment below
    total, with no arm for a row that is unreadable and yet has nothing to
    raise.
    """
    unreadable: "BaseException | None" = None
    for item in items:
        if item.state is Cleanliness.DIRTY:
            return False
        if unreadable is None:
            unreadable = item.error
    if unreadable is not None:
        raise unreadable
    return True


async def _project_items(
    ctx: "OttoContext", projects: "Iterable[Project]"
) -> "list[CleanlinessItem]":
    """One row per project, from that project's OWN ``is_clean`` -- products and dev tools.

    EVERY project is asked, not only the counted ones. The counted-project rule
    exists to keep an opinionless project from dragging an install AGGREGATE, and
    a project with nothing installed answers clean here for free -- while skipping
    it would miss the dev tools of a tooling project that owns no products at all
    (``owns_products`` cannot see tools).

    A project whose probe RAISES becomes an unreadable row rather than taking the
    whole report down with it. :func:`is_clean` keeps a loop of its own over
    the same method instead of reusing this one, and that is not a second copy
    of anything: both call :meth:`~otto.project.actions.ProjectActions.is_clean`,
    the single authority on what one project's leftovers are. What differs is only
    the walk -- the boolean stops at the first dirty project, because the projects
    after it cannot change the answer and probing them is device work for
    nothing, while a report has to ask them all to have anything to show.

    "EVERY PROJECT" STILL MEANS EVERY APPLICABLE PROJECT. A project no loaded lab
    applies to gets no row rather than an unreadable one: its probe cannot
    answer -- an empty fleet is refused, not walked -- and an UNKNOWN row is
    for a fact nobody could read, not for a question that was never this run's
    to ask.
    """
    items: "list[CleanlinessItem]" = []
    # A REPORT NEVER REFUSES: `require_dependencies=False` keeps a
    # contradictory required dependency a WARNING, so the row survives to be
    # printed.
    for project in _applicable(ctx, projects, "cleanliness", require_dependencies=False):
        try:
            clean = await actions_for(project=project, ctx=ctx).is_clean()
        except Exception as exc:  # noqa: BLE001,PERF203 — a display marks what it could not learn; is_clean is the surface that refuses to answer
            items.append(
                _unreadable(
                    CleanlinessKind.PROJECT, project.name, exc, f"the project probe failed: {exc!r}"
                )
            )
        else:
            items.append(_row(CleanlinessKind.PROJECT, project.name, clean))
    return items


async def _toolchain_items(ctx: "OttoContext") -> "list[CleanlinessItem]":
    """One row per fleet host, on whether the toolchain tools :func:`cleanup` removes are gone.

    Host-global, which is why this is the orchestrator's question and no
    project's: one toolchain serves every owner on a host.
    :meth:`~otto.context.OttoContext.do_for_all_hosts` captures a host's
    refusal as a VALUE, so a dry run's decline or a dead transport arrives here
    as an entry to file rather than as a raise to catch.
    """
    outcomes = await ctx.do_for_all_hosts(_dispatch_toolchain_tools_absent)
    items: "list[CleanlinessItem]" = []
    for host_id, outcome in outcomes.items():
        if isinstance(outcome, BaseException):
            items.append(
                _unreadable(
                    CleanlinessKind.TOOLCHAIN,
                    host_id,
                    outcome,
                    f"the toolchain probe did not answer: {outcome!r}",
                )
            )
        else:
            items.append(_row(CleanlinessKind.TOOLCHAIN, host_id, outcome))
    return items


async def _impairment_items(
    ctx: "OttoContext", *, enter_containers: bool = True
) -> "list[CleanlinessItem]":
    """One row per lab link that could carry an impairment :func:`cleanup` would reset.

    Reads through :func:`otto.link.manage.read_link_states` -- the read-side
    twin of the ``repair_all`` this answers for -- so asking the question
    changes nothing.

    THE SCOPE IS THE ONE ``repair_all`` ACTS ON, deliberately, and the foreign
    qdisc is where that bites: :func:`otto.link.sitecore.ensure_not_foreign`
    refuses to clear a root qdisc otto did not create, so a link carrying one
    is a link ``cleanup`` provably cannot change. Counting it as unclean would
    make every :func:`ensure_clean` run a cleanup that cannot move the answer,
    forever -- so a foreign tree leaves the row CLEAN.

    ANY LINK OTTO REFUSED TO IMPAIR GETS NO ROW AT ALL, which is WIDER than
    the structural refusals :func:`_live_refusals` drops from ``cleanup``'s own
    report. ``read_link_states`` clears ``impairable`` for both kinds: the
    structural ones, decided from lab data (any link with the local host as an
    endpoint, and any link whose placement hosts are not marked
    ``netem_capable``), and the LIVE ones only a scan can find (an in-path
    placement that would not resolve). An end placed by route whose route
    names no netdev is not a refusal: its link gets an unreadable row.

    Skipping both is deliberate, and the first reason applies to every refused
    link: a refusal is answered BEFORE the read, so ``by_direction`` comes back
    empty and there is nothing to show. Rendering that as a clean row would
    claim a link is clear that nobody looked at -- the fabrication this whole
    axis is built to avoid -- and it is not the kind of unknown an operator can
    act on either, since otto refusing to touch a link is a fact about the
    lab's shape rather than about what is left on it.

    Beyond that they are dropped for different reasons. The structural ones are
    standing noise: every hop-less host has a hop edge to the local host, none
    with any state to read or to remove, and N rows saying so would bury the
    handful that mean something. The live ones have a better place to be said,
    and ``cleanup`` says it: they are exactly the bucket ``_live_refusals``
    KEEPS, so a declined in-path link comes back named in cleanup's own
    ``Skipped`` message, from the verb that declined it, rather than as a status
    row that could only repeat the refusal without the action behind it.

    WHAT NO LINK PLACES GETS A ROW OF ITS OWN
    (:func:`otto.link.manage.unaccounted_sites`). A tree of otto's (a route
    that moved after ``impair``, a link that left the lab) and a device it made
    for received traffic carry otto's mark, so cleanup removes them, and the
    row is unclean, also when no impairment is in it. A device cleanup has to
    leave, because somebody else has a part in it, is an unreadable row with
    the reason, whether a link places it or not. So is a tree on a host whose
    impairer does not say that its trees can be told by their mark: cleanup
    does not clear that one.

    WHAT IS IN A CONTAINER IS AMONG THOSE. The report does not enter one: with
    *enter_containers* unset a row of each docker host says that, and leaves
    it clean.

    A link whose state could not be READ becomes an unreadable row.
    ``read_link_states`` promises never to raise per link -- it reports the
    three ways a read can fail as flags -- so this is the layer that has to
    refuse: "clean" would be a fabrication (the dry-run case is exactly a link
    nobody looked at), and "not clean" would send a converge into a cleanup on
    a fact nobody established. That is the same rule the toolchain probe above
    follows, in the same words.
    """
    from ..link.manage import (
        LinkCommandFailedError,
        LinkHostUnreachableError,
        LinkNotMeasuredError,
        read_link_states,
        unaccounted_sites,
    )

    kind = CleanlinessKind.IMPAIRMENT
    items: "list[CleanlinessItem]" = []
    lab = ctx.unscoped.lab
    states = await read_link_states(lab)
    for state in states:
        link_id = state.link.id
        if not state.impairable:
            continue
        if state.not_measured:
            items.append(
                _unreadable(
                    kind,
                    link_id,
                    LinkNotMeasuredError(
                        f"link {link_id!r}: nothing was read, so whether it carries an "
                        f"impairment is unknown"
                    ),
                    "nothing was read",
                )
            )
        elif state.unreachable:
            items.append(
                _unreadable(
                    kind,
                    link_id,
                    LinkHostUnreachableError(
                        f"link {link_id!r}: a placement host could not be reached, so "
                        f"whether it carries an impairment is unknown"
                    ),
                    "a placement host could not be reached",
                )
            )
        elif state.unresolved:
            why = "; ".join(state.unresolved.values())
            items.append(
                _unreadable(
                    kind,
                    link_id,
                    LinkCommandFailedError(f"link {link_id!r}: an end could not be placed: {why}"),
                    f"an end could not be placed: {why}",
                )
            )
        elif state.read_errors:
            why = "; ".join(sorted(state.read_errors.values()))
            items.append(
                _unreadable(
                    kind,
                    link_id,
                    LinkCommandFailedError(f"link {link_id!r}: the impairment read failed: {why}"),
                    f"the read failed: {why}",
                )
            )
        else:
            impaired = sorted(
                direction.value
                for direction, shape in state.by_direction.items()
                if shape is not None
                and (shape.whole is not None or shape.scoped or (shape.leftover and not shape.kept))
            )
            # What cleanup reports and leaves: a device that has to stay, a redirect to none.
            left = {s.kept or s.lost for s in state.by_direction.values() if s is not None} - {""}
            if left and not impaired:
                why = "; ".join(sorted(left))
                items.append(_unreadable(kind, link_id, LinkCommandFailedError(why), why))
                continue
            items.append(_row(kind, link_id, not impaired, detail=", ".join(impaired)))
    for site in await unaccounted_sites(lab, states, enter_containers=enter_containers):
        where = site.where
        if site.foreign:
            items.append(_row(kind, where, clean=True, detail=site.reason))
            continue
        if site.dirty:
            # Known as otto's by its own mark, so cleanup clears it.
            items.append(_row(kind, where, clean=False, detail=site.describe()))
            continue
        # Reported, never counted dirty: cleanup does not clear a tree it cannot
        # tell by its mark, or a device that has to stay, so a dirty row would
        # send every converge into a cleanup that cannot change it.
        items.append(
            _unreadable(kind, where, LinkCommandFailedError(site.describe()), site.describe())
        )
    return items


async def _tunnel_items(ctx: "OttoContext") -> "list[CleanlinessItem]":
    """One row per otto tunnel running in the lab, plus what the scan could not see.

    Reads through :func:`otto.tunnel.discovery.discover_tunnels` -- the read
    side of the ``remove_all_tunnels`` this answers for, and the same scan the
    reap itself starts from, so the two cannot disagree about what a tunnel is.

    A scan that measured nothing is unreadable, for the reason the link read
    above is: an empty tunnel list is precisely what a clean lab returns, so a
    dry run's declined scan and a host that never answered would both come back
    as "clean" from a check that never looked. Those two rows belong to the
    SCAN rather than to any tunnel, so they are filed against the lab -- there
    is no tunnel id to name when the whole point is that nobody found out.

    A tunnel already in hand still outranks an incomplete scan, but that rule
    lives in :func:`_verdict` now rather than in an early return here: it is
    the same rule on every axis, and a report wants BOTH the tunnel that was
    found and the host that was missed.
    """
    from ..host.errors import HostUnreachableError
    from ..tunnel.discovery import TunnelNotMeasuredError, discover_tunnels

    kind = CleanlinessKind.TUNNEL
    discovery = await discover_tunnels(ctx.unscoped.lab)
    items = [
        _row(kind, found.tunnel.id, clean=False, detail=found.status) for found in discovery.tunnels
    ]
    if discovery.not_measured:
        items.append(
            _unreadable(
                kind,
                "lab",
                TunnelNotMeasuredError(
                    "no host was scanned for tunnel processes, so whether the lab carries a "
                    "tunnel is unknown"
                ),
                "no host was scanned for tunnel processes",
            )
        )
    if discovery.unreachable:
        missed = ", ".join(discovery.unreachable)
        items.append(
            _unreadable(
                kind,
                "lab",
                HostUnreachableError(
                    f"tunnel scan could not reach {missed}, so whether the lab carries a "
                    f"tunnel is unknown"
                ),
                f"the scan could not reach {missed}",
            )
        )
    if not items:
        items.append(_row(kind, "lab", clean=True, detail="no otto tunnel is running"))
    return items


####################
#  Cleanliness
####################


async def cleanliness() -> CleanlinessReport:
    """Report every leftover :func:`cleanup` would find, and mark what could not be read.

    THE READ-ONLY TWIN OF :func:`is_clean`, over the same probes, differing in
    two things. A state nobody could read is a ROW here and a raise
    there. That is not a softer rule, it is the other half of the same one --
    a converge must never act on a non-fact, and a display must never hide the
    twelve facts it does have behind the one it does not. And this does not enter
    a container, so what is impaired there is not seen, which a row of the
    docker host says.

    Every row is something ``cleanup`` acts on, in ``cleanup``'s own order:
    each project's products and dev tools, each host's toolchain tools, each
    impairable link's netem, then the tunnels. Nothing short-circuits -- a
    dirty first project does not stop the scan, because "which of them" is the
    whole question a report is asked.

    No converge consults this, and neither does ``otto run status`` unless
    ``--full`` is passed: it is device work (a link read per link, a process
    scan per host) that the install answer does not need.
    """
    ctx, projects = _lab()
    return CleanlinessReport(
        items=[
            *await _project_items(ctx, projects),
            *await _toolchain_items(ctx),
            *await _impairment_items(ctx, enter_containers=False),
            *await _tunnel_items(ctx),
        ]
    )


async def is_clean() -> bool:
    """Whether nothing :func:`cleanup` removes is left in the lab.

    EVERY APPLICABLE project is asked, not only the counted ones -- see
    ``_project_items`` for why, for why a project this run does not apply to is
    asked nothing at all, and for why the project walk here stops at the first
    dirty project where the report's does not.

    THE QUESTION MATCHES THE VERB, step for step: products and dev tools, the
    hosts' toolchain tools, then the lab's own impairments and tunnels, in
    ``cleanup``'s own order. That agreement is the whole contract -- without
    the last two, :func:`ensure_clean` would report a lab dirty only in tunnels
    as already clean while ``otto run cleanup`` visibly reaped them, which is
    the surface split-brain this package exists to prevent.

    A state that could not be read RAISES rather than counting as unclean.
    ``do_for_all_hosts`` captures exceptions as values, and reading a dry run's
    refusal -- or a dead transport -- as "not clean" would send a converge into
    a cleanup on a fact nobody established. ``_verdict`` is where that
    happens, so this refusal and the report's "unknown" cell are one decision
    seen from two sides.

    AN AXIS THAT CANNOT ANSWER STOPS THE WALK rather than letting the later
    axes run to look for a dirty row that would outrank it. Reading them is
    device work whose only purpose would be to strengthen a verdict already
    unavailable, and this is the cheap path a converge takes before every test.
    """
    ctx, projects = _lab()
    # Read-only: `require_dependencies=False`. A converge asks this BEFORE
    # deciding to install, and a refusal here would pre-empt the decision it
    # informs.
    for project in _applicable(ctx, projects, "is_clean", require_dependencies=False):
        if not await actions_for(project=project, ctx=ctx).is_clean():
            return False
    return (
        _verdict(await _toolchain_items(ctx))
        and _verdict(await _impairment_items(ctx))
        and _verdict(await _tunnel_items(ctx))
    )


####################
#  Converge
####################


async def ensure_installed(*, opts: "InstallOptions | OptionsSource | None" = None) -> Result:
    """Bring the lab to INSTALLED, doing only the work its current state needs.

    INSTALLED is a skip, unless some product is installed but out of date
    (:attr:`~otto.project.state.ProjectStatus.out_of_date`): then the plain
    install runs, and its result is the answer. UNINSTALLED installs.
    PARTIAL is the state this exists for: half-installed remnants are torn
    down first and the install runs fresh, because installing over remnants
    is how a lab gets into this state in the first place.
    ``recover_partial=False`` proceeds straight to the install for callers
    who know their remnants are harmless.

    A failed recovery teardown STOPS the converge and returns that failure.
    Installing on top of remnants known to be stranded would reproduce the very
    PARTIAL state this was called to fix, and report success doing it.

    THE SOURCE IS PASSED ON RATHER THAN UNPACKED, to ``status``, to the
    recovery ``uninstall`` and to the install itself: each of those builds the
    options class IT needs from the one set of flags the operator typed, so a
    project that declared a field on its own install options still sees it here.
    """
    with _call_options(opts, InstallOptions) as source:
        report = await status(opts=source)
        state = report.overall
        if state is InstallState.INSTALLED and not any(report.out_of_date.values()):
            return Result(status=Status.Skipped, msg="already installed")
        if state is InstallState.PARTIAL and source.build(InstallOptions).recover_partial:
            torn = await uninstall(opts=source)
            if not torn.is_ok:
                refusal = "partial-install recovery: teardown failed, not installing over it"
                return Result(status=torn.status, msg=f"{refusal}: {torn.msg}")
        return await _install(source)


async def ensure_uninstalled(*, opts: "UninstallOptions | OptionsSource | None" = None) -> Result:
    """Bring the lab to UNINSTALLED; a fully uninstalled lab is a skip.

    PARTIAL runs the uninstall -- that is the case a boolean ``is_installed``
    could not see, and leaving half a lab installed is what it would do.
    """
    with _call_options(opts, UninstallOptions) as source:
        if await is_uninstalled():
            return Result(status=Status.Skipped, msg="already uninstalled")
        return await uninstall(opts=source)


async def ensure_clean(*, opts: "CleanupOptions | OptionsSource | None" = None) -> Result:
    """Run :func:`cleanup` unless the lab is already clean.

    Asks :func:`is_clean` rather than :func:`status`: clean is a stronger
    condition than uninstalled (dev tools and toolchain tools are not
    products), so an uninstalled-but-tooled lab still gets cleaned.
    """
    with _call_options(opts, CleanupOptions) as source:
        if await is_clean():
            return Result(status=Status.Skipped, msg="already clean")
        return await cleanup(opts=source)


####################
#  CLI entry
####################


_ENTRIES: "dict[str, str]" = {
    "install": "install",
    "uninstall": "uninstall",
    "cleanup": "cleanup",
    "get-logs": "get_logs",
    "install-tools": "install_tools",
    "uninstall-tools": "uninstall_tools",
    "status": "status",
}
"""The seven first-party names → the NAME of the function with that name's lab-wide tail.

NAMES, NOT THE FUNCTION OBJECTS, and resolved on this module at call time --
the same late lookup :func:`otto.suite.pytest_plugin._converge` makes on
``otto.project`` and for the same reason. A dict built at import freezes the
objects it was built from, so a test (or any caller) that replaces
``orchestrator.install`` is replacing something this dispatcher would never
consult: the CLI would keep running the original while every other caller ran
the double, which is a dispatcher that silently disagrees with the module it
dispatches through.
"""


async def run_project_instruction(
    name: str, kwargs: "dict[str, Any]", *, source: "OptionsSource | None" = None
) -> Any:
    """Dispatch ``otto run <name>``: the parsed flags in, the rendered value out.

    The seven first-party names route through their public function, which
    carries the lab-wide tail (debug sweep, toolchain, impairments, tunnels)
    no project body may perform; every other project instruction is a plain
    walk. ``render``, when the spec sets one, turns the combined value into
    what the leaf prints and exits on.

    The bodies build from *source*; with none, from the values in force
    (the recorded flags and the task's layers) with *kwargs* handed over
    them. The ``otto run <name>`` leaf passes the source of its own record,
    so a flag nobody typed reaches only the classes the command offers.
    """
    if source is None:
        source = _handed_source(kwargs)
    fn_name = _ENTRIES.get(name)
    if fn_name is not None:
        entry_fn: "Callable[..., Awaitable[Any]]" = globals()[fn_name]
        combined = await entry_fn(opts=source)
    else:
        ctx, projects = _lab()
        combined = await _walk(name, ctx, projects, source)
    spec = PROJECT_INSTRUCTIONS.get(name).spec
    if spec.render is None:
        return combined
    rendered = spec.render(combined, source)
    return await rendered if inspect.isawaitable(rendered) else rendered
