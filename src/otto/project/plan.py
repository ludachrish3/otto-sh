"""The install preview: what ``otto run install`` would do, from configuration alone.

:func:`plan_instruction` walks the lab exactly as the real run does (the
orchestrator's own ``_walk_order``: same projects, same order, same applicability
filter) and asks each owned product or dev tool for its
:meth:`~otto.host.product.Product.plan`. Nothing here contacts a host. What a
real run would decide from a host's answer is named as a gap, never guessed:
a project whose actions override the body, a host class that overrides the verb,
``--ensure``'s "already installed" check, the log hauls.
"""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from typing_extensions import final

from ..host.host import runs_stock
from ..host.product import (
    ProductPlan,
    _owned_by,
    cov_dir_of,
    cov_dir_products,
    gcda_remove_dirs,
    gcda_remove_files,
    plan_of,
    planned_final_path,
    sharing_scans,
)
from ..host.toolchain import toolchain_removal_command
from ..instruction_catalog import PREVIEWABLE_INSTRUCTIONS
from ..params import RecordedOptions, lookup_options
from .actions import ProjectActions, _split_phases, host_phases, uninstall_overridden
from .options import (
    CleanupOptions,
    InstallOptions,
    InstallToolsOptions,
    UninstallOptions,
    UninstallToolsOptions,
)
from .orchestrator import (
    _DEBUG_LOG_SWEEP,
    _TOOLCHAIN_REMOVAL,
    _cleanup_scope,
    _declined_fleet_steps,
    _no_host_in_play_line,
    _walk_order,
)

if TYPE_CHECKING:
    from ..config.project import Project
    from ..host.dev_tool import DevTool
    from ..host.host import Host
    from ..host.product import Product
    from ..instruction_catalog import ProjectInstructionBody
    from ..run_context import OttoContext


@final
@dataclass
class ProductPlanEntry:
    """One product's (or dev tool's) plan, in the position the host installs it."""

    name: str
    plan: ProductPlan
    install_order: int = 0
    """The product's wave; a dev tool has none and stays 0."""


@final
@dataclass
class HostPlan:
    """What one host would do for one project, and what could not be checked.

    ``products`` holds what the instruction installs or removes (for
    ``install-tools``, the dev tools it installs); ``dev_tools`` holds the dev
    tools a removal takes off (``uninstall-tools``).
    """

    host_id: str
    products: list[ProductPlanEntry] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    dev_tools: list[ProductPlanEntry] = field(default_factory=list)


@final
@dataclass
class TailStep:
    """One lab-wide step ``cleanup`` takes once, after every project's body.

    *host_id* names the fleet host the step runs on; ``None`` is a step over
    the whole lab (the impairment reset, the tunnel reap).
    """

    label: str
    line: str
    host_id: str | None = None


@final
@dataclass
class ProjectPlan:
    """One project's hosts, in lab order, and the project-level gaps."""

    project: str
    hosts: list[HostPlan] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    phases: list[list[str]] = field(default_factory=list)
    """``install`` / ``uninstall`` / ``cleanup``: the host ids of each phase, in the walk's order.

    The phases partition ``hosts``; the preview runs each phase's waves
    (``otto.host.waves``) over the hosts' entries. Empty when the walk has
    no phases (an overridden body, cleanup over an overridden ``uninstall``,
    the tool verbs).
    """
    refusal: tuple[int, str] | None = None
    """The walk's refusal, decided before anything runs, as ``(phase index, sentence)``.

    It is the first in walk order, as the walk returns it; the phase's waves
    and every later phase do not run.
    """


_WAVE_INSTRUCTIONS = ("install", "uninstall")
"""The previews whose phases run in waves: the host verbs the wave runner takes."""

_HOST_VERBS: dict[str, list[str]] = {
    "install": ["stage", "install"],
    "uninstall": ["uninstall"],
    "install-tools": ["install_dev_tools"],
    "uninstall-tools": ["uninstall_dev_tools"],
}
"""The ``BaseHost`` methods a real run of each instruction dispatches to; an
override of any of them on the host's class is a gap. ``cleanup`` has no entry:
:func:`_cleanup_host_plan` checks each of its steps itself."""


def _replaced(host: "Host", verb: str) -> str | None:
    """Name ``<class>.<verb>`` when *host* replaces that ``BaseHost`` method, else None.

    Whether it does is :func:`~otto.host.host.runs_stock`'s answer.
    """
    if runs_stock(host, verb):
        return None
    cls = type(host)
    return f"`{cls.__module__}.{cls.__qualname__}.{verb}` replaces the default"


def _host_override(host: "Host", name: str) -> str | None:
    """Name the first dispatch method *host*'s class overrides, or None."""
    for verb in _HOST_VERBS[name]:
        replaced = _replaced(host, verb)
        if replaced is not None:
            return f"{replaced}; its steps are not previewed"
    return None


def _body_override(actions: ProjectActions, body: "ProjectInstructionBody") -> bool:
    """Whether *actions*' class replaces the base body, marked with ``@instruction`` or not.

    Method identity rather than ``body.project``: a subclass that overrides the
    method without the decorator carries no mark (``body_for`` finds the base
    body), yet the real run dispatches to the subclass method all the same.
    """
    return getattr(type(actions), body.method_name) is not getattr(ProjectActions, body.method_name)


_TOOL_INSTRUCTIONS = ("install-tools", "uninstall-tools")
"""The previewed instructions that act on dev tools rather than products."""


def _attached(host: "Host", name: str, owner: str) -> "list[Product] | list[DevTool]":
    """Return what *host* attaches for *owner*: dev tools for the tool verbs, else products."""
    if name in _TOOL_INSTRUCTIONS:
        return _owned_by(host.dev_tools, owner)
    return _owned_by(host.products, owner)


def _ensure_gap(recover_partial: bool) -> str:
    """Say what ``--ensure`` decides from the lab's state, which a preview cannot read."""
    if recover_partial:
        tail = "a partial install is torn down first because --recover-partial is on"
    else:
        tail = "--no-recover-partial installs over a partial install as it stands"
    return (
        "whether the lab is already installed and current "
        f"(--ensure skips the whole install when it is; {tail})"
    )


def _debug_log_gap(host: "Host") -> str:
    globs = ", ".join(host.debug_log_globs)
    if not globs:
        return "debug logs: no globs declared; nothing is swept"
    return f"debug logs: {globs} are swept once after every project"


def _toolchain_removals(host: "Host") -> list[str]:
    """Return each ``rm -f`` that :meth:`~otto.host.host.BaseHost.remove_toolchain_tools` runs."""
    return [toolchain_removal_command(tool) for tool in host.toolchain.tools]


def _toolchain_removal_gap(host: "Host") -> str:
    """Say what the lab-wide toolchain removal runs on *host*: one ``rm -f`` per declared tool."""
    replaced = _replaced(host, "remove_toolchain_tools")
    if replaced is not None:
        return f"toolchain tools: {replaced}; its steps are not previewed"
    removals = _toolchain_removals(host)
    if not removals:
        return "toolchain tools: none declared; nothing is removed"
    return f"toolchain tools: removed once after every project (--toolchain): {', '.join(removals)}"


_ALREADY_INSTALLED_GAP = (
    "already installed: each product's is_installed and is_current are read first; "
    "an installed, current product is neither staged nor installed"
)
"""The install preview's word for ``BaseHost._not_installed``: the probe needs the host."""

_PRODUCT_LOGS_GAP = (
    "product logs: each product's get_logs files and its debug_log_globs are "
    "collected before anything is removed"
)


def _add_entries(
    host: "Host",
    items: "list[Product] | list[DevTool]",
    entries: list[ProductPlanEntry],
    *,
    products: bool,
) -> list[str]:
    """Append each item's plan to *entries*; return its unchecked reads, prefixed with its name.

    *products* says *items* are products, whose entries carry their
    ``install_order``; dev tools run one after another with no waves, so theirs
    is 0.
    """
    gaps: list[str] = []
    for item in items:
        plan = plan_of(item, host)
        order = cast("Product", item).install_order if products else 0
        entries.append(ProductPlanEntry(item.name, plan, order))
        gaps += [f"{item.name}: {line}" for line in plan.unchecked]
    return gaps


_DOCKER_FALLBACK_GAP = (
    "docker staging: a removal the host refuses is retried through docker when the stack "
    "has no running container and a trusted image is on the host"
)
"""What a stack's staging removal does that a preview cannot show: no daemon is asked."""


def _docker_staging_gaps(host: "Host", project: "Project") -> list[str]:
    """Say which ``rm -rf`` cleanup's docker-staging step runs on *host*, if any.

    The keys and the command come from the step's own functions, so the
    preview names what the run removes. Whether a tree exists and whether a
    stack still has containers are live reads, so the line names every key the
    step would consider and says which removals depend on a stack. When a key
    is a stack's, a second line says a refused removal is retried through
    docker.
    """
    # Lazy: the docker layer is needed only when a cleanup is previewed.
    from ..docker.compose import staging_keys_on
    from ..docker.staging import cleanup_command
    from ..host.docker_host import parent_staging_root

    keys = staging_keys_on(host, project)
    if not keys:
        return []
    root = parent_staging_root(host)
    removals = [
        cleanup_command(root, k.key)
        + (" unless that stack still has containers" if k.stack else "")
        for k in keys
    ]
    gaps = [f"docker staging: {'; '.join(removals)}"]
    if any(k.stack for k in keys):
        gaps.append(_DOCKER_FALLBACK_GAP)
    return gaps


def _coverage_sweep_gap(host: "Host", owner: str) -> str | None:
    """Say what cleanup's coverage sweep runs on *host* for *owner*'s products, or None.

    One entry per product with a ``cov_dir`` to sweep
    (:func:`~otto.host.product.cov_dir_products`, the predicate the sweep
    asks): the ``.gcda`` removal, then the empty-dir removal, built by the
    same two functions the run sends, marked ``(elevated)`` for a kind whose
    ``cov_dir`` is root-owned. A host class that replaces
    :meth:`~otto.host.host.BaseHost.remove_coverage_dirs` is named instead.
    """
    products = cov_dir_products(host, _owned_by(host.products, owner))
    if not products:
        return None
    replaced = _replaced(host, "remove_coverage_dirs")
    if replaced is not None:
        return f"coverage data: {replaced}; its steps are not previewed"
    sweeps = []
    for product in products:
        cov_dir = cov_dir_of(product)
        elevated = " (elevated)" if type(product).cov_dir_root_owned else ""
        sweeps.append(f"{gcda_remove_files(cov_dir)}, then {gcda_remove_dirs(cov_dir)}{elevated}")
    return f"coverage data: {'; '.join(sweeps)}"


def _moves_in_plan(item: Any, host: "Host") -> bool:
    """Whether *item*'s file moves into its ``install_dir``, by the plan's stage directory."""
    from ..host.product import moves_to_install_dir, stage_dir_of_plan

    where = stage_dir_of_plan(stage_dir=item.stage_dir, host=host, who=f"entry {item.name!r}")
    return moves_to_install_dir(item.install_dir, where)


def _staged_files_gap(host: "Host", owner: str) -> str | None:
    """Say what cleanup's staged-file step runs on *host* for *owner*'s entries, or None.

    One ``rm -f`` per covered entry (:func:`~otto.host.staged_files.staged_entries`,
    the predicate the step asks), at the path the entry's declaration names, then
    the one quiet ``rmdir`` over the DECLARED stage directories, deepest first. Both
    spellings are the run's own builders. An entry that falls back to a login home
    nobody has read shows ``<login home>``, as its staging plan does. A host class
    that replaces :meth:`~otto.host.host.BaseHost.remove_staged_files` is named instead.
    """
    # Lazy: only a previewed cleanup needs the staged-file step's modules.
    from ..host.product import elevates
    from ..host.shell_quote import rmdir_if_empty
    from ..host.staged_files import (
        declared_stage_dirs,
        removal_command,
        removal_elevations,
        staged_entries,
    )

    replaced = _replaced(host, "remove_staged_files")
    if replaced is not None:
        return f"staged files: {replaced}; its steps are not previewed"
    covered = staged_entries(
        host, [*_owned_by(host.products, owner), *_owned_by(host.dev_tools, owner)]
    )
    if not covered:
        return None
    # The configured login stands for the live session: a plan never contacts the host.
    elevated = removal_elevations(
        (_moves_in_plan(item, host) for item in covered),
        elevates=elevates(host),
    )
    removals = [
        removal_command(planned_final_path(item, host), elevated=e)
        for item, e in zip(covered, elevated, strict=True)
    ]
    dirs = declared_stage_dirs(covered, host=host)
    then = f", then {rmdir_if_empty(*dirs, skip_sticky=True)}" if dirs else ""
    return f"staged files: {'; '.join(removals)}{then}"


def _cleanup_host_plan(
    host: "Host", project: "Project", *, uninstall_replaced: bool, product_logs: bool
) -> HostPlan:
    """Plan ``cleanup``'s steps on *host*: *project*'s products through staging.

    The product half is ``self.uninstall(...)``, so a project override of
    ``uninstall`` (*uninstall_replaced*) leaves it unpreviewed and the project
    names it; a host class override of either host verb is named on the host,
    and the other steps are still previewed.
    """
    owner = project.name
    host_plan = HostPlan(host.id)
    if not uninstall_replaced:
        replaced = _host_override(host, "uninstall")
        if replaced is not None:
            host_plan.gaps.append(replaced)
        else:
            host_plan.gaps += _add_entries(
                host, _owned_by(host.products, owner), host_plan.products, products=True
            )
            if product_logs:
                host_plan.gaps.append(_PRODUCT_LOGS_GAP)
    sweep = _coverage_sweep_gap(host, owner)
    if sweep is not None:
        host_plan.gaps.append(sweep)
    replaced = _host_override(host, "uninstall-tools")
    if replaced is not None:
        host_plan.gaps.append(replaced)
    else:
        host_plan.gaps += _add_entries(
            host, _owned_by(host.dev_tools, owner), host_plan.dev_tools, products=False
        )
    staged = _staged_files_gap(host, owner)
    if staged is not None:
        host_plan.gaps.append(staged)
    host_plan.gaps += _docker_staging_gaps(host, project)
    return host_plan


def _record_of(kwargs: "dict[str, Any]", recorded: "RecordedOptions | None") -> RecordedOptions:
    """Return *recorded*, or a record of every flag in *kwargs* given."""
    if recorded is not None:
        return recorded
    return RecordedOptions.all_given(kwargs)


_TAIL_LABELS = {_DEBUG_LOG_SWEEP: "debug logs", _TOOLCHAIN_REMOVAL: "toolchain"}
"""The preview's label for each cleanup fleet step, as its per-host steps are labelled."""


def plan_lab_tail(
    *,
    name: str,
    ctx: "OttoContext",
    kwargs: "dict[str, Any]",
    recorded: "RecordedOptions | None" = None,
) -> list[TailStep]:
    """Return the lab-wide steps *name* takes once after every project, in run order.

    Only ``cleanup`` has them: each fleet host's debug-log sweep (with
    ``--debug-logs``) and toolchain removal, then the impairment reset and the
    tunnel reap over the whole lab, each only when its flag is on. They run
    whether or not any project applies. A host class that replaces a step's
    host verb is named rather than guessed. Nothing here contacts a host, so
    which links are impaired and which hosts carry a tunnel stay unchecked.
    The flags are read as :func:`plan_instruction` reads them.

    When no host is in play (``OttoContext.empty_scope_refusal``), the fleet
    steps are the ones the real run declines, each named once for the lab.
    """
    if name != "cleanup":
        return []
    opts = lookup_options(CleanupOptions, _record_of(kwargs, recorded))
    declined = _declined_fleet_steps(opts, ctx.empty_scope_refusal())
    if declined:
        steps = [TailStep(_TAIL_LABELS[step], _no_host_in_play_line(step)) for step in declined]
    else:
        steps = _fleet_steps(ctx, opts)
    if opts.reset_impairments:
        steps.append(
            TailStep(
                "impairments",
                "would attempt to clear otto-owned impairments on eligible links "
                "(live eligibility unchecked)",
            )
        )
    if opts.remove_tunnels:
        steps.append(TailStep("tunnels", "would remove otto tunnels on every tunnel-capable host"))
    return steps


def _fleet_steps(ctx: "OttoContext", opts: CleanupOptions) -> list[TailStep]:
    """Plan cleanup's per-host steps: each fleet host's debug-log sweep and toolchain removal."""
    logs, toolchain = _TAIL_LABELS[_DEBUG_LOG_SWEEP], _TAIL_LABELS[_TOOLCHAIN_REMOVAL]
    steps: list[TailStep] = []
    for host in ctx.all_hosts():
        if opts.debug_logs:
            replaced = _replaced(host, "get_debug_logs")
            if replaced is not None:
                steps.append(TailStep(logs, f"{replaced}; not previewed", host.id))
            elif host.debug_log_globs:
                fetched = ", ".join(host.debug_log_globs)
                steps.append(TailStep(logs, f"fetch {fetched}", host.id))
        replaced = _replaced(host, "remove_toolchain_tools")
        if replaced is not None:
            steps.append(TailStep(toolchain, f"{replaced}; not previewed", host.id))
        else:
            steps += [TailStep(toolchain, line, host.id) for line in _toolchain_removals(host)]
    return steps


def _preview_phases(
    name: str, actions: ProjectActions, project: "Project", overridden: bool
) -> "list[list[Host]]":
    """Return *project*'s fleet in the phases the real *name* body walks it in.

    The default ``install`` walks the hosts that carry a host-creating product
    first and ``uninstall``/``cleanup`` walk them last
    (:func:`~otto.project.actions.host_phases`); an overridden body, and
    cleanup over an overridden ``uninstall``, keep the fleet order, as the
    real run does.
    """
    hosts = list(actions.ctx.all_hosts())
    if overridden or name not in ("install", "uninstall", "cleanup"):
        return [hosts]
    if name == "cleanup" and uninstall_overridden(actions):
        return [hosts]
    phases = host_phases(hosts, project.name)
    return phases.install_phases() if name == "install" else phases.teardown_phases()


def _plan_phases(
    project_plan: ProjectPlan, phases: "list[list[Host]]", owner: str, verb: str
) -> None:
    """Record *phases* on *project_plan*, and the refusal the walk would return for them.

    The refusal is the walk's own, from the one phase walk
    (:func:`~otto.project.actions._split_phases`): the first in walk order.
    A dry run asks no host, so a stopped container counts toward its phase's
    orders here, where the real teardown leaves it out: the preview may
    refuse what the run would not, never the reverse.
    """
    project_plan.phases = [[host.id for host in phase] for phase in phases]
    refused = _split_phases(phases, owner, verb)
    if isinstance(refused, list):
        return
    more = "" if verb == "install" else " (the preview counts stopped containers too)"
    project_plan.refusal = (refused.phase, f"{refused.result.msg}{more}")


def plan_instruction(
    *,
    name: str,
    ctx: "OttoContext",
    kwargs: "dict[str, Any]",
    recorded: "RecordedOptions | None" = None,
) -> list[ProjectPlan]:
    """Collect every project's plan for *name*, an instruction with a preview.

    *name* is one of :data:`~otto.instruction_catalog.PREVIEWABLE_INSTRUCTIONS`.
    *kwargs* are the parsed flags. *recorded*, when given, is the command's
    record (``otto run <name>`` passes it), and *kwargs* is then not read;
    without it every flag in *kwargs* counts as given. Otto's options class
    for *name* is read from the record with ``otto.params.lookup_options``, the one lookup: the
    instance the command recorded, or else one it builds from the record (and
    keeps there) by the rule every reader follows, with any ``use_options``
    block around the caller laid over it. A flag nobody typed reaches otto's
    class only when the command offered that class, so when every project
    overrides *name* with a class of its own an unset flag reads otto's own
    default, as the run does. ``--ensure``, the two log flags and
    ``--toolchain`` become gaps; ``--no-dev`` leaves every host's tool list
    empty, since the real run installs (or removes) no dev tool then.
    ``cleanup`` plans each project's products and then its dev tools; its
    lab-wide steps after every project are :func:`plan_lab_tail`'s.

    Raises:
        ValueError: *name* is not an instruction with a preview.
    """
    if name not in PREVIEWABLE_INSTRUCTIONS:
        raise ValueError(f"{name!r} has no install preview")
    recorded = _record_of(kwargs, recorded)
    install = lookup_options(InstallOptions, recorded) if name == "install" else None
    logs = lookup_options(UninstallOptions, recorded) if name == "uninstall" else None
    cleanup = lookup_options(CleanupOptions, recorded) if name == "cleanup" else None
    tools_cls = {"install-tools": InstallToolsOptions, "uninstall-tools": UninstallToolsOptions}
    tools = lookup_options(tools_cls[name], recorded) if name in tools_cls else None
    plans: list[ProjectPlan] = []
    projects = ctx.unscoped.ordered_projects
    if cleanup is not None:
        # The real cleanup's preflight: its driving-project refusal, and the
        # projects it walks, an empty scope's skips included.
        projects = _cleanup_scope(ctx).projects
    for project, actions, body in _walk_order(name, ctx, projects, announce=False):
        project_plan = ProjectPlan(project.name)
        # The converge runs lab-wide before any body, so an overriding project is covered too.
        if install is not None and install.ensure:
            project_plan.gaps.append(_ensure_gap(install.recover_partial))
        overridden = _body_override(actions, body)
        cls = type(actions)
        if overridden:
            project_plan.gaps.append(
                f"project `{project.name}`: "
                f"`{cls.__module__}.{cls.__qualname__}.{body.method_name}` "
                f"replaces the default {name}; its steps are not previewed"
            )
        if cleanup is not None:
            # cleanup's product half is ``self.uninstall(...)``: an uninstall
            # override replaces those steps, and only those.
            uninstall_replaced = uninstall_overridden(actions)
            if uninstall_replaced and not overridden:
                project_plan.gaps.append(
                    f"project `{project.name}`: `{cls.__module__}.{cls.__qualname__}.uninstall` "
                    "replaces the default uninstall, which cleanup calls; its steps are not "
                    "previewed"
                )
            if not overridden:
                phases = [p for p in _preview_phases(name, actions, project, False) if p]
                if not uninstall_replaced:
                    _plan_phases(project_plan, phases, project.name, "uninstall")
                # Each host's sweep line asks which products are instrumented:
                # one block, so a product the fleet shares is read once.
                with sharing_scans():
                    project_plan.hosts += [
                        _cleanup_host_plan(
                            host,
                            project,
                            uninstall_replaced=uninstall_replaced,
                            product_logs=cleanup.product_logs,
                        )
                        for phase in phases
                        for host in phase
                    ]
            else:
                project_plan.hosts += [HostPlan(host.id) for host in actions.ctx.all_hosts()]
            plans.append(project_plan)
            continue
        phases = [p for p in _preview_phases(name, actions, project, overridden) if p]
        if name in _WAVE_INSTRUCTIONS and not overridden:
            _plan_phases(project_plan, phases, project.name, name)
        for host in (host for phase in phases for host in phase):
            host_plan = HostPlan(host.id)
            # ``--no-dev`` never reaches the host verb, so an override of it would
            # name a step that does not run.
            dispatches = not overridden and (tools is None or tools.dev)
            override = _host_override(host, name) if dispatches else None
            entries = host_plan.dev_tools if name == "uninstall-tools" else host_plan.products
            if override is not None:
                host_plan.gaps.append(override)
            elif dispatches:
                attached = _attached(host, name, project.name)
                host_plan.gaps += _add_entries(
                    host, attached, entries, products=name not in _TOOL_INSTRUCTIONS
                )
                if name == "install" and attached:
                    host_plan.gaps.append(_ALREADY_INSTALLED_GAP)
            if isinstance(tools, InstallToolsOptions) and tools.toolchain:
                host_plan.gaps.append(
                    "toolchain tools: installed on this host once after every project "
                    "(--toolchain); not previewed"
                )
            if isinstance(tools, UninstallToolsOptions) and tools.toolchain:
                host_plan.gaps.append(_toolchain_removal_gap(host))
            # A host or project override says the steps are unknown, so the default
            # contract "collected before anything is removed" is not claimed for it.
            if logs is not None and logs.product_logs and override is None and not overridden:
                host_plan.gaps.append(_PRODUCT_LOGS_GAP)
            if logs is not None and logs.debug_logs:
                host_plan.gaps.append(_debug_log_gap(host))
            project_plan.hosts.append(host_plan)
        plans.append(project_plan)
    return plans
