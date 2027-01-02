"""Per-project actions -- one project's lifecycle, and the seam to override it.

A project gets ONE :class:`ProjectActions` -- otto's default, or the subclass it
registered from its init module -- constructed per command with that project's
:class:`~otto.config.project.Project` and a project-scoped view of the live context
(:class:`~otto.context.ProjectContextView`). The defaults drive the fleet's
hosts through the host verbs, scoped to ``owner == project.name``, so one project's
install can never touch another project's products.

THE OWNER SCOPE IS THE WHOLE POINT of this layer. The host verbs already know
how to install products; what they cannot know is which of the products a host
carries belong to the project whose action is running.

NOT ONE ``owner=`` IS SPELLED BELOW, and that is the design (spec section 7).
The scope rides the CONTEXT VIEW every action dispatches through:
``self.ctx`` is ``ctx.for_project(name=project.name)``, which bounds each walk to that
project's fleet of interest and supplies ``owner=`` to the host verb itself. An
argument is forgettable exactly once per new call site -- and a forgotten one
here is not a crash but a silently WIDER sweep, project A's uninstall taking project
B's products off a host they share. A subclass that dispatches a host verb
taking no ``owner`` passes ``with_owner=False``.

The one exception is the wave runner (``otto.host.waves``), which install
and uninstall hand a phase's hosts at once rather than a per-host dispatch: it
is given ``self.project.name`` -- the name the phase split and the status
reads already use -- over hosts the view listed, so its reach is the view's.

Two things are deliberately ABSENT from these signatures, both for the same
reason -- they are host-global, so they belong to no project and are the
orchestrator's to perform once (spec section 5):

* **debug logs** -- ``uninstall`` hard-wires ``get_debug_logs=False`` rather
  than exposing a flag. N projects each sweeping the same host's debug logs means
  N transfers, each overwriting the last.
* **toolchain tools** -- one toolchain per host, shared by every owner;
  ``install_tools`` and ``uninstall_tools`` act on ``opts.dev`` only;
  ``opts.toolchain`` is read by the orchestrator, not at this layer.
"""

import asyncio
import contextlib
import dataclasses
import functools
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, TypeVar, cast

from .. import layout
from ..host.product import _owned_by
from ..instruction_catalog import (
    PROJECT_ACTIONS,
    PROJECT_INSTRUCTIONS,
    ProjectActionsEntry,
    ProjectInstructionError,
    _bodies_of,
    declare_first_party_actions,
    instruction,
    registered_actions_class,
)
from ..params import OptionsSource, own_options, shared_field_values
from ..registry import registration_boundary, registration_owner
from ..result import CommandNotRunError, CommandResult, Result, Results
from ..utils import Status
from .options import (
    CleanupOptions,
    GetLogsOptions,
    InstallOptions,
    InstallToolsOptions,
    StatusOptions,
    UninstallOptions,
    UninstallToolsOptions,
)
from .render import render_status
from .state import InstallState, combine_install_states

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from ..config.project import Project
    from ..host.host import BaseHost, Host
    from ..run_context import OttoContext, ProjectContextView

_A = TypeVar("_A")
"""One host's answer to a question :func:`_ask_every_host` asks of every host."""


@dataclasses.dataclass(frozen=True)
class HostPhases:
    """A fleet split for one owner's install and teardown (:func:`host_phases`).

    Attributes:
        creating: The hosts carrying a product of the owner's that creates hosts.
        rest: Every other host, in fleet order.
    """

    creating: "list[Host]"
    rest: "list[Host]"

    @property
    def phased(self) -> bool:
        """Whether any host creates hosts; when not, every body is one walk."""
        return bool(self.creating)

    def install_phases(self) -> "list[list[Host]]":
        """Return the phases in install order: the creating hosts, then the rest."""
        return [self.creating, self.rest]

    def teardown_phases(self) -> "list[list[Host]]":
        """Return the phases in teardown order: the rest, then the creating hosts."""
        return [self.rest, self.creating]


def uninstall_overridden(actions: "ProjectActions") -> bool:
    """Whether *actions*' class replaces the default :meth:`ProjectActions.uninstall`.

    Cleanup's product half is ``self.uninstall``: an override replaces it, so
    cleanup is then not phased, and its preview names that half as a gap.
    """
    return type(actions).uninstall is not ProjectActions.uninstall


def host_phases(hosts: "Sequence[Host]", owner: str) -> HostPhases:
    """Split *hosts* into :class:`HostPhases` for *owner*'s install and teardown.

    ``creating`` are the hosts on which a product owned by *owner* has
    :attr:`~otto.host.product.Product.creates_hosts` -- an install that brings
    up other lab hosts, such as a compose stack whose containers carry
    products of their own. ``rest`` is every other host, in the given order.

    The split is BY HOST: a creating host is handled whole in its phase, with
    every product of *owner*'s it carries. The default ``install`` walks
    ``creating`` first and then the rest; ``uninstall`` and ``cleanup`` walk
    the rest first and ``creating`` last, so the hosts a stack created are
    torn down while they still exist. With ``creating`` empty every body is
    the single walk it always was. The previews order their hosts with this
    same split.
    """
    creating: list[Host] = []
    rest: list[Host] = []
    for host in hosts:
        owned = _owned_by(host.products, owner)
        (creating if any(p.creates_hosts for p in owned) else rest).append(host)
    return HostPhases(creating=creating, rest=rest)


def _is_member(ids: "frozenset[str]", host: "Host") -> bool:
    """Whether *host* is one of *ids*: a phase's walk filter, bound with ``partial``."""
    return host.id in ids


def _phase_filter(hosts: "Sequence[Host]") -> "Callable[[Host], bool]":
    """Return the ``filter=`` that walks exactly *hosts*, matched by host id."""
    return functools.partial(_is_member, frozenset(h.id for h in hosts))


_REQUIRE_PRODUCT_LOGS_CONTRADICTION = (
    "require_product_logs cannot be satisfied when product logs are not gathered: "
    "the product-log haul it requires is the step being skipped. "
    "Gather product logs, or drop the requirement."
)
"""The refusal both project-layer log verbs return for the contradictory flag pair.

One literal, two callers: :meth:`ProjectActions.get_logs` refuses it per project
and :func:`otto.project.orchestrator.get_logs` refuses it for the lab (whose
own refusal is the one that fires in a lab with no projects at all). They are the
same refusal, so they are the same words.

:meth:`otto.host.host.BaseHost.get_logs` refuses the same pair in the same
words and deliberately keeps its own copy: the host layer sits BELOW this one
and may not import it, and a runtime import in the other direction to share
three sentences would buy a package cycle.
"""


_UNSCOPED_CONTEXT = """\
ProjectActions for project '{project}' was handed a plain OttoContext, which is not
a project scope.

No default below spells owner= any more -- the scope rides the context view --
so this object would walk the whole ambient union AND call every host verb with
owner=None, which the host layer reads as EVERY owner's products. Its cleanup()
would uninstall its neighbours' products and remove their dev tools, on every
host, reporting success.

Build actions with otto.project.actions_for(project=project, ctx=ctx). It supplies
ctx.for_project(name=project.name) -- the view that bounds the fleet and stamps the owner.\
"""
"""The refusal :meth:`ProjectActions.__init__` raises for an unscoped context.

REFUSED RATHER THAN DOCUMENTED, and the asymmetry with the pre-view code is the
reason. ``ProjectActions(project=project, ctx=ctx)`` was legal and owner-SAFE before the scope
moved onto the view: the bodies carried ``owner=project.name`` themselves, so a
hand-built instance narrowed correctly even over a plain context. The same
spelled code is now destructive, which makes this the one migration hazard that
cannot be left to a docstring -- it is silent, it is a WIDENING, and it is
exactly the failure this design exists to abolish.

A refusal, not a repair: wrapping the context in a view here would put a second
copy of :func:`actions_for`'s wiring in the class, and two constructors that
both know how to scope is how they drift apart. The check is narrow on purpose
-- it names the one type known to be unscoped, so a caller's own double, which
is not an ``OttoContext``, passes untouched.
"""


def _failure_reason(outcome: Result) -> str:
    """Return why the non-ok *outcome* failed, in one line, never an empty string.

    ``msg`` when the outcome carries one; a hook's :class:`~otto.result.Results`
    from ``host.run`` always does (:meth:`~otto.result.Results.collect` names
    the failing command). A lone :class:`~otto.result.CommandResult` with no
    ``msg`` is named by the same rule. A dry run's decline keeps its own
    (empty) ``msg``: its ``output`` raises on read, and the preview already
    says what was declined.
    """
    if outcome.msg or outcome.status is Status.NotRun:
        return outcome.msg
    if isinstance(outcome, CommandResult):
        return Results.collect(items=[outcome]).msg
    return f"failed ({outcome.status.name}) with no reason given"


def _first(*results: Result) -> Result:
    """Return the first non-ok result, else Success -- "first failure wins" as a value.

    Every argument has already been awaited by the time this is called, so it
    chooses what to REPORT, not what to attempt.
    """
    for result in results:
        if not result.is_ok:
            return result
    return Result(status=Status.Success)


def _reported(*results: Result) -> Result:
    """Return the first failure, else the first DECLINE, else Success.

    :func:`_first` with one more rung, for a step that DECLINES rather than
    fails: :func:`~otto.project.orchestrator.cleanup`'s impairment reset,
    which answers ``Status.Skipped`` when :func:`otto.link.manage.repair_all`
    DECLINED a link it might otherwise have repaired (a foreign qdisc, a host
    with no impairer), and the docker-staging step, which keeps a
    stack's staging while the stack has containers. The same ladder reduces a
    fleet walk (:func:`_reduce_results`), one project's steps
    (:meth:`ProjectActions.cleanup`) and the projects (the orchestrator's
    default combiner), so a decline reaches the result at every level.

    A decline is ``is_ok`` -- it must not abort a best-effort teardown and it
    is not a failure, because otto never applied what it is refusing to
    remove -- but it is not Success either:
    something is still on the wire that ``cleanup`` did not take off, and
    returning a bare ``Result(Success)`` over it would say the opposite in the
    one field a caller reads.

    A FAILURE OUTRANKS A DECLINE IN EITHER ARGUMENT ORDER, which is why the
    failure pass runs over all of them BEFORE the decline pass starts rather
    than one loop returning the first non-Success it meets. That one loop
    passes every test written in the order the steps run -- and is wrong in
    exactly the case a real lab produces: the impairment reset declines first
    (any lab with an unreadable or foreign-qdisc link), the tunnel reap fails
    after it, and "first non-Success" hands back the DECLINE. ``is_ok`` is
    ``True`` on it, so ``otto run cleanup`` would exit 0 with tunnel processes
    still running and ``ensure_clean`` would call the lab converged.
    """
    failure = _first(*results)
    if not failure.is_ok:
        return failure
    for result in results:
        if result.status is not Status.Success:
            return result
    return Result(status=Status.Success)


def _reduce_results(results: "dict[str, Result | BaseException]") -> Result:
    """Reduce a ``do_for_all_hosts`` mapping to one Result, naming the host.

    The first non-ok entry wins, else the first decline (an ``is_ok`` status
    that is not Success, such as a step that kept something on purpose), else
    Success: the :func:`_reported` ladder. Every host has already run by the
    time this is called (``do_for_all_hosts`` gathers them), so this chooses
    what to REPORT, not what to attempt. An exception is a value in that mapping, not a
    raise, and a reduction that only understood Results would read a crashed
    host as a pass.

    Only ``status`` and the reason (:func:`_failure_reason`, or a decline's
    own ``msg``) are lifted out of the entry -- never ``output`` whole, which RAISES on a dry run's
    :class:`~otto.result.NotRunResult`. The host id has to come from the
    mapping's key because the Result itself does not carry it, which is why
    this repacks rather than returning the entry whole.
    """
    stamped: list[Result] = []
    for host_id, outcome in results.items():
        if isinstance(outcome, BaseException):
            stamped.append(Result(status=Status.Error, msg=f"host {host_id!r}: {outcome!r}"))
            continue
        if not outcome.is_ok:
            reason = _failure_reason(outcome)
        elif outcome.status is not Status.Success:
            reason = outcome.msg or outcome.status.name.lower()
        else:
            continue
        # A host verb may already open its message with the host's id; this
        # reducer names the host, so the id is not said twice.
        reason = reason.removeprefix(f"{host_id}: ")
        stamped.append(Result(status=outcome.status, msg=f"host {host_id!r}: {reason}"))
    return _reported(*stamped)


def _options_for(actions: "ProjectActions", name: str, base: Any, caller: str) -> Any:
    """Rebuild *base* as the options class *name*'s body on ``type(actions)`` declares.

    TWO BASE BODIES CALL A THIRD (:meth:`ProjectActions.cleanup` calls
    ``uninstall``, :meth:`~ProjectActions.is_uninstalled` calls ``status``),
    and either callee may be overridden by a project with an options class of its
    own. The call resolves through the MRO to the project's body, so the instance
    it receives has to be the project's class -- a base instance carries none of
    the fields that body declared and raises ``AttributeError`` on the first
    one it reads.

    The rebuild is :class:`~otto.params.OptionsSource`'s instance path, the
    same one a suite's ``ensure`` marker converges through: fields shared with
    *base* BY NAME flow (``product_logs`` reaches a
    ``CleanupOpts``-driven teardown), the override's own take their defaults.
    A field with no default cannot take one, so it is refused HERE, up front,
    naming the class, the field and the fix. Letting the construction fail
    instead would report it in one of two unrelated vocabularies -- a pydantic
    options class raises ``ValidationError`` (which
    :func:`~otto.params.build_options` turns into a CLI ``BadParameter``) and a
    plain dataclass a bare ``TypeError`` -- and neither names ``cleanup``,
    which is the only place the reader can fix it.

    Falls back to *base* whenever there is nothing better to build: the name is
    not in the table, ``type(actions)`` has no registered body for it (an
    unregistered subclass -- a test double, or a class used directly), or that
    body declares no options class. Each is a case where the MRO lands on a
    body that wants exactly what otto's own body wants.

    Args:
        actions: The instance whose class decides which body will run.
        name: The project instruction being called (``"uninstall"``, ``"status"``).
        base: The options instance otto's own body would have received.
        caller: The method doing the calling, named in the refusal.

    Returns:
        *base*, or a fresh instance of the registered body's options class.
    """
    if name not in PROJECT_INSTRUCTIONS:
        return base
    body = PROJECT_INSTRUCTIONS.get(name).body_for(type(actions))
    if body is None or body.options_cls is None or body.options_cls is type(base):
        return base
    opts_cls = body.options_cls
    shared = shared_field_values(opts_cls, base)
    required = [
        field.name
        for field in dataclasses.fields(opts_cls)
        if field.name not in shared
        and field.default is dataclasses.MISSING
        and field.default_factory is dataclasses.MISSING
    ]
    if required:
        raise ProjectInstructionError(
            f"{type(actions).__name__}.{caller} cannot build {opts_cls.__name__} for "
            f"{name!r}: {', '.join(sorted(required))} has no default, and {caller} has only "
            f"otto's own {type(base).__name__} to build from. Override {caller} on "
            f"{type(actions).__name__} too, and call {name} from there with an instance of "
            f"{opts_cls.__name__} you built yourself."
        )
    return OptionsSource.from_instance(base).build(opts_cls)


####################
#  Fleet dispatch
####################

# EVERY FLEET WALK IN THIS PACKAGE GOES THROUGH ONE OF THESE, so that a host
# CLASS may override the verb. :meth:`otto.context.OttoContext.do_for_all_hosts`
# calls the function object it is handed -- ``method(host, *args, **kwargs)``,
# with no attribute lookup on the host -- so handing it ``BaseHost.install``
# freezes the walk to ``BaseHost``'s body: a class registered through
# :func:`~otto.host.os_profile.register_host_class` that overrides the verb (the
# design's override point #1, and the one the guides name -- "a host family
# whose debug logs come out of journald overrides ``get_debug_logs``") would run
# under ``otto host <id> <verb>`` and be SILENTLY BYPASSED by ``otto run <verb>``.
# The two surfaces would then disagree while both reported success, which is the
# split-brain this package exists to prevent.
#
# Dispatching through the instance puts the attribute lookup back on the object
# at call time. It is the same idiom the coverage fetchers use
# (:mod:`otto.coverage.fetcher.remote`).
#
# EVERY ONE OF THESE IS A ONE-LINE FORWARD, and that is the whole design: the
# behaviour -- what to filter, in what order, and whether to stop at the first
# failure -- belongs to the host layer, so this layer never carries a second
# copy of it to drift from. The dev-tool pair below were such a copy until
# ``install_dev_tools``/``uninstall_dev_tools`` learned ``owner=``.
#
# PRODUCT INSTALL AND UNINSTALL ARE THE EXCEPTION TO "THE HOST'S OWN METHOD".
# Their order is the wave runner's decision (``otto.host.waves``): a wave
# spans the fleet, so no one host's verb can keep the barrier, and the walk
# hands each phase's stock hosts to the runner at once. The host verb is still
# the code for a host CLASS that replaces it (``runs_stock`` false): that host
# runs whole, through ``_dispatch_install``/``_dispatch_uninstall`` below,
# beside the runner -- and only in a phase with one ``install_order``, since a
# whole verb cannot be split into waves (:func:`_split_by_verb`).


async def _stopped(host: "Host") -> bool:
    """Whether *host* is a container whose stack is down.

    A project's walk includes the containers it owns something on (#676), and
    nothing on a stopped one can be asked or removed: asking raises, and otto
    never starts a container because it was used. A host with no
    ``is_running`` cannot be down this way. A dry run cannot ask either, and
    leaves the verb to decline on its own. ``is_running`` folds a docker probe
    that failed or timed out into "not running", so a container otto cannot
    ask (a docker socket it may not open, say) is passed over the same way; a
    parent host otto cannot reach at all raises, as any unreachable host does.
    """
    is_running = getattr(host, "is_running", None)
    if is_running is None:
        return False
    try:
        return not await is_running()
    except CommandNotRunError:
        return False


def _passed_over(host: "Host", what: str) -> Result:
    """Say a stopped container was passed over, and answer Skipped."""
    logger.info("%s: the container is not running, so it has no %s", host.id, what)
    return Result(status=Status.Skipped, msg=f"{host.id}: container not running")


async def _dispatch_install(host: "Host", owner: "str | None" = None) -> Result:
    """Install *host*'s ``owner``-scoped products through its class's replacing ``install``."""
    return await host.install(owner=owner)


async def _dispatch_uninstall(
    host: "Host",
    get_product_logs: bool = True,
    get_debug_logs: bool = True,
    owner: "str | None" = None,
) -> Result:
    """Uninstall *host*'s ``owner``-scoped products through its class's replacing ``uninstall``.

    The walk has already passed a stopped container over (:meth:`ProjectActions.uninstall`).
    """
    return await host.uninstall(
        get_product_logs=get_product_logs,
        get_debug_logs=get_debug_logs,
        owner=owner,
    )


def _split_by_verb(
    hosts: "Sequence[Host]", owner: str, verb: str
) -> "tuple[list[BaseHost], list[Host]] | Result":
    """Split one phase's *hosts* into the wave runner's and the whole-verb ones, or refuse.

    Returns ``(stock, whole)``, each in fleet order: the hosts whose *verb*
    (``install`` or ``uninstall``) is otto's own (:func:`~otto.host.host.runs_stock`),
    and those whose class replaces it. A replaced verb runs all of a host's
    products in one call, so it keeps the wave barrier only when the phase has
    one ``install_order``: with more, running it whole could put a product of
    a later wave ahead of another host's earlier one, and the refusal is
    returned instead. Decided before anything is asked of a host; the walks
    decide it for EVERY phase before the first runs (:class:`_PhaseSplit`).
    """
    from ..host.host import runs_stock  # lazy: keeps this module import-light
    from ..host.waves import distinct_orders

    stocked = [(host, runs_stock(host, verb)) for host in hosts]
    stock = [cast("BaseHost", host) for host, ok in stocked if ok]  # runs_stock held
    whole = [host for host, ok in stocked if not ok]
    if not whole or distinct_orders(hosts, owner) <= 1:
        return stock, whole
    host = whole[0]
    return Result(
        status=Status.Error,
        msg=(
            f"host {host.id!r}: its class {type(host).__name__} replaces {verb}, which cannot "
            f"be split into the install_order waves its phase has, so nothing was "
            f"{verb}ed; specialise {verb}_product on the class instead, or give the phase's "
            f"products one install_order"
        ),
    )


@dataclasses.dataclass(frozen=True)
class _PhaseSplit:
    """One phase of an install or teardown, split by :func:`_split_by_verb` before any phase runs.

    The walks split every phase first, so a refusal in any phase comes back
    before any host's check, stage, install or uninstall has run.

    Attributes:
        hosts: The phase's hosts, in fleet order.
        stock: The hosts the wave runner takes.
        whole: The hosts whose class replaces the verb, run whole.
        passed: Uninstall only: each stopped container's ``_passed_over``
            result, or the exception its probe raised, by host id.
    """

    hosts: "list[Host]"
    stock: "list[BaseHost]"
    whole: "list[Host]"
    passed: "dict[str, Result | BaseException]" = dataclasses.field(default_factory=dict)


@dataclasses.dataclass(frozen=True)
class _Refused:
    """The first phase :func:`_split_phases` refuses: its index in the phases given, and why."""

    phase: int
    result: Result


def _split_phases(
    phases: "Sequence[Sequence[Host]]",
    owner: str,
    verb: str,
    passed: "Sequence[Mapping[str, Result | BaseException]] | None" = None,
) -> "list[_PhaseSplit] | _Refused":
    """Split each non-empty phase of *phases* for *verb*, or return the first refusal in walk order.

    THE one walk over the phases, for the install and teardown walks and
    for the preview (:mod:`otto.project.plan`), so the refusal a dry run
    shows is the one the run returns. *passed*, per phase, holds the hosts
    set aside before the split (teardown's stopped containers): they are
    left out of the phase's ``install_order`` count.
    """
    splits: list[_PhaseSplit] = []
    for index, hosts in enumerate(phases):
        if not hosts:
            continue
        aside = dict(passed[index]) if passed is not None else {}
        live = [host for host in hosts if host.id not in aside]
        split = _split_by_verb(live, owner, verb)
        if isinstance(split, Result):
            return _Refused(index, split)
        splits.append(_PhaseSplit(list(hosts), *split, passed=aside))
    return splits


def _install_splits(phases: "Sequence[Sequence[Host]]", owner: str) -> "list[_PhaseSplit] | Result":
    """Split each non-empty install phase in *phases*, or return the first refusal."""
    splits = _split_phases(phases, owner, "install")
    return splits.result if isinstance(splits, _Refused) else splits


async def _teardown_splits(
    phases: "Sequence[Sequence[Host]]", owner: str
) -> "list[_PhaseSplit] | Result":
    """Split each non-empty teardown phase in *phases*, stopped containers aside, or refuse.

    Every host's ``is_running`` is asked first (a stopped container's
    products do not count toward its phase's orders); nothing else is.
    """
    passed: list[dict[str, Result | BaseException]] = []
    for hosts in phases:
        probed = await asyncio.gather(*(_stopped(host) for host in hosts), return_exceptions=True)
        aside: dict[str, Result | BaseException] = {}
        for host, stopped in zip(hosts, probed, strict=True):
            if isinstance(stopped, BaseException):
                aside[host.id] = stopped
            elif stopped:
                aside[host.id] = _passed_over(host, "products to uninstall")
        passed.append(aside)
    splits = _split_phases(phases, owner, "uninstall", passed)
    return splits.result if isinstance(splits, _Refused) else splits


async def _with_whole(
    layered: "Awaitable[dict[str, Result]] | None",
    whole: "Awaitable[dict[str, Result | BaseException]] | None",
) -> "dict[str, Result | BaseException]":
    """Run the wave runner's hosts (*layered*) and the whole-verb hosts (*whole*) concurrently.

    Both finish before either's outcome is read; ``None`` is a side with no
    host. A raise from the runner itself (not a host's step, which it
    captures) is re-raised once both are done.
    """
    steps = [step for step in (layered, whole) if step is not None]
    merged: dict[str, Result | BaseException] = {}
    for outcome in await asyncio.gather(*steps, return_exceptions=True):
        if isinstance(outcome, BaseException):
            raise outcome
        merged.update(outcome)
    return merged


def _in_fleet_order(
    hosts: "Sequence[Host]", outcomes: "dict[str, Result | BaseException]"
) -> "dict[str, Result | BaseException]":
    """Order one phase's *outcomes* as *hosts* are, for :func:`_reduce_results`.

    A whole-verb host the dispatch's fresh listing no longer found has no
    outcome and is left out, as a walk that did not reach it always was.
    """
    return {host.id: outcomes[host.id] for host in hosts if host.id in outcomes}


async def _dispatch_get_product_logs(host: "Host", owner: "str | None" = None) -> Result:
    """Haul *host*'s ``owner``-scoped product logs through the host's OWN method."""
    if await _stopped(host):
        return _passed_over(host, "product logs to haul")
    return await host.get_product_logs(owner=owner)


async def _dispatch_install_dev_tools(host: "Host", owner: "str | None" = None) -> Result:
    """Install *host*'s ``owner``-scoped dev tools through the host's OWN method."""
    return await host.install_dev_tools(owner=owner)


async def _dispatch_uninstall_dev_tools(host: "Host", owner: "str | None" = None) -> Result:
    """Remove *host*'s ``owner``-scoped dev tools through the host's OWN method.

    Not ``host.cleanup(...)``: that verb's third step removes the toolchain
    tools, which one host shares with every owner on it, so a project calling it
    would take its neighbours' tooling down with its own.
    """
    if await _stopped(host):
        return _passed_over(host, "dev tools to remove")
    return await host.uninstall_dev_tools(owner=owner)


async def _dispatch_remove_coverage_dirs(host: "Host", owner: "str | None" = None) -> Result:
    """Remove *host*'s ``owner``-scoped coverage data through the host's OWN method.

    Passed over on a stopped container, like the other removals: nothing on
    it can be asked, and otto never starts one to clean it.
    """
    if await _stopped(host):
        return _passed_over(host, "coverage data to remove")
    return await host.remove_coverage_dirs(owner=owner)


async def _dispatch_remove_staged_files(host: "Host", owner: "str | None" = None) -> Result:
    """Remove *host*'s ``owner``-scoped staged files through the host's OWN method.

    Passed over on a stopped container, like the other removals: nothing on
    it can be asked, and otto never starts one to clean it.
    """
    if await _stopped(host):
        return _passed_over(host, "staged files to remove")
    return await host.remove_staged_files(owner=owner)


async def _dispatch_remove_docker_staging(host: "Host", project: "Project") -> Result:
    """Remove what *project* staged on *host* when it is a docker parent; else nothing.

    The docker layer decides everything -- which hosts are docker parents, which
    staging keys the project owns, and which a live stack keeps -- so this is
    only the hand-off.
    """
    from ..docker.compose import remove_project_staging  # lazy: keeps this module import-light

    return await remove_project_staging(host, project)


async def _docker_staging_left(host: "Host", project: "Project") -> bool:
    """Whether :meth:`ProjectActions.cleanup` would remove any of *project*'s staging on *host*.

    The same survey the cleanup step removes from
    (:func:`~otto.docker.compose.staging_to_remove`), so the question cannot
    drift from the verb. A kept stack's staging is not a leftover: cleanup
    provably will not touch it. A stack nobody could list RAISES, because
    "clean" and "dirty" would both be guesses.
    """
    from ..docker.compose import staging_to_remove  # lazy: keeps this module import-light
    from ..host.errors import HostCommandError

    survey = await staging_to_remove(host, project)
    if survey.unreadable:
        raise HostCommandError(
            f"{host.id}: could not list the containers of {', '.join(survey.unreadable)}, "
            "so whether cleanup would remove their staging is unknown"
        )
    return bool(survey.remove)


@contextlib.asynccontextmanager
async def _ask_every_host(
    ctx: "ProjectContextView", probe: "Callable[[Host], Awaitable[_A]]"
) -> "AsyncGenerator[AsyncIterator[asyncio.Future[_A]], None]":
    """Ask *probe* of every host of *ctx*'s walk at once; hand the answers back in fleet order.

    THE fan-out of the project layer's install-state questions (``status``,
    ``out_of_date``, ``is_clean``; #1870). The hosts are the view's own walk
    (``ctx.all_hosts()``, which ``do_for_all_hosts`` lists through too), and
    every one is asked at the same time, while on one host *probe* asks one
    thing after another (the concurrency rule, ``otto.host.waves``).

    Each answer is reached in fleet order once that host has answered,
    however the others finished (``otto.cancel_safe.in_argument_order``):
    ``.result()`` gives it, or raises what that host's probe raised. A reader
    stops at the answer that decides its question, as the host-by-host walk
    did, and leaving the block cancels the hosts still being asked. Those
    later hosts may already have been contacted; none is waited out.
    """
    from ..cancel_safe import in_argument_order  # function-scope: import-light

    async with in_argument_order(probe(host) for host in list(ctx.all_hosts())) as answers:
        yield answers


class ProjectActions:
    """One project's lifecycle across the lab; subclass to override any part of it.

    Constructed per command with the project it acts for and the live context.
    Every default fans out across ``ctx.all_hosts()`` -- the fleet, plus the
    Docker containers this project owns a product or dev tool on (the built-in
    ``local`` host and every other container stay out) -- and scopes each host
    verb to this project's products and dev tools. A container whose stack is
    down is passed over: its products count as not installed, it is clean,
    and uninstall and cleanup have nothing there to remove. Install still
    reaches it, and the host refuses, naming how to bring the stack up.

    Overriding is ordinary Python: subclass, register it with
    :func:`register_project_actions` from the project's init module, and call
    ``super()`` for whatever should keep the default behaviour. A subclass may
    freely mix custom sequencing with the per-host verbs (``await
    host.install()`` for chosen hosts) -- nothing here is privileged.
    """

    def __init__(self, *, project: "Project", ctx: "ProjectContextView") -> None:
        """Bind *project* and its context view, refusing a context that is not a scope.

        Args:
            project: The project these actions act for.
            ctx: This project's :class:`~otto.context.ProjectContextView`.

        Raises:
            TypeError: *ctx* is a plain :class:`~otto.context.OttoContext`. See
                :data:`_UNSCOPED_CONTEXT` for why that is refused rather than
                accepted-and-documented.
        """
        from ..run_context import OttoContext  # function-scope: keeps this module import-light

        if isinstance(ctx, OttoContext):
            raise TypeError(_UNSCOPED_CONTEXT.format(project=project.name))

        self.project = project
        """The project these actions act for; its ``name`` is the owner scope."""

        self.ctx = ctx
        """This project's view of the live context -- its bounded fleet and its dispatch.

        :func:`actions_for` supplies ``ctx.for_project(name=project.name)``, and THAT VIEW
        is what carries the owner scope now that no body below spells
        ``owner=``.
        """

    ####################
    #  Lifecycle
    ####################

    # EVERY DECORATOR BELOW PASSES help=, and it is not the method's docstring
    # restated. The docstring says what THIS body does -- one project's products,
    # on that project's fleet -- while the published `otto run <name>` walks every
    # project and performs the host-global tail no body may (the debug sweep, the
    # toolchain, the impairments, the tunnels). `--help` is read by someone
    # running the lab-wide command, so it is written for that.

    @instruction(
        options=InstallOptions,
        help="Install every project's products, dependencies first, stopping at the first failure.",
        walk="forward",
        continue_on_failure=False,
        require_dependencies=True,
        dry_run_preview=True,
    )
    async def install(self, opts: InstallOptions) -> Result:  # noqa: ARG002 — the base body needs no flag; the parameter is the override's, and super() passes it through
        """Install this project's products on every fleet host, in waves.

        Each phase runs through the wave runner (``otto.host.waves``): every
        host checks which products are installed, then stages the pending ones,
        then installs them one ``install_order`` wave at a time, lowest first.
        A wave finishes on every host before the next starts on any; hosts
        run each layer concurrently, and one host's products of a wave go one
        after another in declaration order -- which is already
        project-dependency order, because bootstrap imports init modules
        topologically and providers append in registration order. A host
        whose check or stage fails (a stopped container, an unreachable host)
        drops out and the other hosts carry on. A host whose install fails
        stops there and drops out; by default the other hosts carry on
        through every later wave, and with the project's
        ``halt_install_on_failure`` set no later wave starts on any host.
        The failure reported is the first host's in fleet order.

        A host carrying a product of this project's that creates hosts
        (:func:`host_phases`) installs FIRST, alone, through all its waves; the
        rest of the fleet is then enumerated afresh, so the hosts that install
        brought up are the live ones, and installs only when the first pass
        succeeded. ``install_order`` compares only within a phase.

        A host whose class replaces ``install`` runs that method whole,
        concurrently with the runner's hosts, in a phase with one
        ``install_order``; a phase with more is refused before any host is
        asked anything, except for a host the stack phase creates, which is
        checked when the fleet is re-listed, so its refusal comes after the
        stack phase has installed.
        """
        phases = host_phases(list(self.ctx.all_hosts()), self.project.name)
        # Every phase as listed now is split before the first runs, so a
        # refusal anywhere comes back before any host is asked anything.
        splits = _install_splits(phases.install_phases(), self.project.name)
        if isinstance(splits, Result):
            return splits
        if not phases.phased:
            return _reported(*[await self._install_split(split) for split in splits])
        outcome = await self._install_split(splits[0])  # the creating phase
        if not outcome.is_ok:
            return outcome
        # The rest is read from a fresh enumeration: the hosts the creating
        # phase brought up are the live ones. It is split again as a whole,
        # because a host the stack created can add an order to a phase in
        # which a host that replaces the verb was already sitting.
        phases = host_phases(list(self.ctx.all_hosts()), self.project.name)
        rest = _install_splits([phases.rest], self.project.name)
        if isinstance(rest, Result):
            return _reported(outcome, rest)
        return _reported(outcome, *[await self._install_split(split) for split in rest])

    async def _install_split(self, split: _PhaseSplit) -> Result:
        """Install one phase: the wave runner's hosts and the whole-verb ones together."""
        from ..host.waves import install_layers  # lazy: keeps this module import-light

        hosts, stock, whole = split.hosts, split.stock, split.whole
        outcomes = await _with_whole(
            install_layers(
                stock,
                owner=self.project.name,
                halt_on_failure=self.project.halt_install_on_failure,
            )
            if stock
            else None,
            self.ctx.do_for_all_hosts(_dispatch_install, filter=_phase_filter(whole))
            if whole
            else None,
        )
        return _reduce_results(_in_fleet_order(hosts, outcomes))

    @instruction(
        options=UninstallOptions,
        help=(
            "Uninstall every project in reverse order (best-effort), then sweep debug logs "
            "once. Dev tools stay installed: `uninstall-tools` or `cleanup` removes them."
        ),
        walk="reverse",
        continue_on_failure=True,
        require_dependencies=False,
        dry_run_preview=True,
    )
    async def uninstall(self, opts: UninstallOptions) -> Result:
        """Uninstall this project's products on every fleet host, in reverse waves.

        Each phase runs through the wave runner (``otto.host.waves``):
        every host's product logs come off once, BEFORE the first wave; then
        the ``install_order`` waves run highest first, a host's products of a
        wave in reverse declaration order, every host concurrently.
        Best-effort: every wave runs whatever failed. Debug logs are NOT
        gathered here and there is no flag to ask for them: they are
        host-level, belong to no project, and the orchestrator sweeps them once
        after every project has torn down. A container whose stack is down is
        passed over (Skipped), and the other hosts' waves still run.

        A host carrying a product of this project's that creates hosts
        (:func:`host_phases`) is uninstalled LAST, after every other host, so
        the hosts it created are torn down while they still exist. A host
        whose class replaces ``uninstall`` is handled as :meth:`install`
        handles one replacing ``install``.
        """
        phases = host_phases(list(self.ctx.all_hosts()), self.project.name)
        splits = await _teardown_splits(phases.teardown_phases(), self.project.name)
        if isinstance(splits, Result):
            return splits
        return _reported(*[await self._uninstall_split(opts, split) for split in splits])

    async def _uninstall_split(self, inst: UninstallOptions, split: _PhaseSplit) -> Result:
        """Uninstall one phase: stopped containers passed over, the rest in waves."""
        from ..host.waves import uninstall_layers  # lazy: keeps this module import-light

        hosts, stock, whole = split.hosts, split.stock, split.whole
        outcomes = dict(split.passed)
        outcomes.update(
            await _with_whole(
                uninstall_layers(
                    stock,
                    owner=self.project.name,
                    get_product_logs=inst.product_logs,
                    get_debug_logs=False,
                )
                if stock
                else None,
                self.ctx.do_for_all_hosts(
                    _dispatch_uninstall,
                    get_product_logs=inst.product_logs,
                    get_debug_logs=False,
                    filter=_phase_filter(whole),
                )
                if whole
                else None,
            )
        )
        return _reduce_results(_in_fleet_order(hosts, outcomes))

    @instruction(
        options=CleanupOptions,
        help=(
            "Clean the whole lab, not one project: every project, debug logs, "
            "the toolchain, impairments, tunnels."
        ),
        walk="reverse",
        continue_on_failure=True,
        require_dependencies=False,
        dry_run_preview=True,
        # The recovery verb: it still resets and reaps lab-wide when no host is in play.
        _allows_empty_scope=True,
    )
    async def cleanup(self, opts: CleanupOptions) -> Result:
        """Uninstall products, remove their coverage data, dev tools, staged files, staging.

        Strictly more than :meth:`uninstall`, in that order: products first (a
        dev tool may be what a product's uninstall needs), then the coverage
        counters and emptied ``cov_dir`` trees they left
        (:meth:`~otto.host.host.BaseHost.remove_coverage_dirs`, owner-scoped:
        uninstall unloads, cleanup removes what otto placed), then the dev
        tools, then the files the products and tools were staged as, and the
        declared stage directories they leave empty
        (:meth:`~otto.host.host.BaseHost.remove_staged_files`, owner-scoped,
        after the tools so a directory that held a tool's file is empty by
        then), then the files otto staged for this project on each docker parent
        (:func:`~otto.docker.compose.remove_project_staging`; a stack that still
        has containers keeps its own, because its next ``down`` reads them back).
        Best-effort -- every step runs even when an earlier one failed. The
        first failure seen is what returns, else the first decline (a kept
        stack, a stopped container passed over), else Success: the
        ``_reported`` ladder.

        The staging step is the project's, not the orchestrator's: every
        staging key is derived from one project's settings, so it is as
        owner-scoped as the dev tools and runs on the same fleet walk.

        Toolchain tools are NOT removed here. One toolchain serves every owner
        on a host, so removing it is the orchestrator's final host-global step;
        a project tearing it down would take its neighbours' tooling with it.

        A PROJECT'S ``uninstall`` OVERRIDE IS HONOURED, and is handed an instance
        of ITS OWN options class -- not the base
        :class:`~otto.project.options.UninstallOptions` built here, which
        carries none of the fields that override declared and would raise
        ``AttributeError`` on the first one it read. ``_options_for``
        rebuilds this instance as the registered body's class, so the shared
        fields (``product_logs`` among them) flow and the override's own take
        their defaults. An override whose class has a field with NO default
        cannot be built that way and is refused, naming the field: such a project
        overrides ``cleanup`` itself and calls its own ``uninstall`` from
        there.

        The call runs with both instances laid (``otto.params.own_options``),
        so a hook that reads either class gets the object the body got, and
        ``product_logs`` reaches every other options class a hook reads.
        """
        base = UninstallOptions(product_logs=opts.product_logs)
        inst = _options_for(self, "uninstall", base, "cleanup")
        laid = (base,) if inst is base else (base, inst)
        if uninstall_overridden(self):
            # The product half is the override's: one unphased sweep.
            steps = await self._cleanup_hosts(laid, inst, None)
        else:
            # Every phase is split before the first runs -- an unphased lab is
            # one phase -- so a refusal comes back before anything is removed.
            # Then every step on the rest, then every step on the creating
            # hosts, so the hosts a stack created go before the stack.
            phases = host_phases(list(self.ctx.all_hosts()), self.project.name)
            splits = await _teardown_splits(phases.teardown_phases(), self.project.name)
            if isinstance(splits, Result):
                return splits
            steps = [
                result
                for split in splits
                for result in await self._cleanup_hosts(laid, inst, split)
            ]
        staging = _reduce_results(
            await self.ctx.do_for_all_hosts(
                _dispatch_remove_docker_staging, self.project, with_owner=False
            )
        )
        return _reported(*steps, staging)

    async def _cleanup_hosts(
        self,
        laid: "tuple[UninstallOptions, ...]",
        inst: UninstallOptions,
        split: "_PhaseSplit | None",
    ) -> list[Result]:
        """Cleanup's per-host steps over one phase, *split*, in order; ``None`` is the whole fleet.

        ``None`` is reached only under a project ``uninstall`` override, which
        is then the product half; over one phase it is the default walk on that
        phase's hosts.
        """
        walk = None if split is None else _phase_filter(split.hosts)
        with own_options(*laid, gives=("product_logs",)):
            if split is None:
                uninstalled = await self.uninstall(inst)
            else:
                uninstalled = await self._uninstall_split(inst, split)
        from ..host.cov_sweep import warn_if_counters_discarded  # lazy: import-light
        from ..host.product import sharing_scans  # lazy: import-light

        # One block over the sweep's fan-out and the warning's walk: both ask
        # which products are instrumented, so a product the fleet shares is
        # read once for this sweep, not once per host and walk.
        with sharing_scans():
            swept = await self.ctx.do_for_all_hosts(_dispatch_remove_coverage_dirs, filter=walk)
            warn_if_counters_discarded(
                self.ctx.policy,
                [
                    (host, _owned_by(host.products, self.project.name), swept[host.id])
                    for host in self.ctx.all_hosts()
                    if host.id in swept
                ],
            )
        coverage = _reduce_results(swept)
        tools = _reduce_results(
            await self.ctx.do_for_all_hosts(_dispatch_uninstall_dev_tools, filter=walk)
        )
        staged = _reduce_results(
            await self.ctx.do_for_all_hosts(_dispatch_remove_staged_files, filter=walk)
        )
        return [uninstalled, coverage, tools, staged]

    ####################
    #  Logs
    ####################

    @instruction(
        "get-logs",
        options=GetLogsOptions,
        help="Gather every project's product logs (best-effort), then sweep debug logs once.",
        walk="forward",
        continue_on_failure=True,
        require_dependencies=False,
    )
    async def get_logs(self, opts: GetLogsOptions) -> Result:
        """Retrieve this project's product logs from every fleet host.

        There is no debug half, deliberately -- see this module's docstring.
        Zero retrieved logs is success; *require_product_logs* turns an empty
        haul into a failure that names the host that delivered nothing.

        THE REQUIREMENT IS ASKED ONLY OF HOSTS THIS PROJECT HAS PRODUCTS ON. A
        project rarely owns something on every host in the lab -- firmware lives
        on the embedded target, a service on the servers -- and a bare host
        cannot produce logs for products it does not carry. Demanding a haul
        from the whole fleet would fail a project that retrieved everything it
        owns, named after a host it never deploys to.

        *require_product_logs* when product logs are not gathered is a
        contradiction and is refused up front rather than ignored: the haul it
        requires is the step being skipped, and a requirement that is parsed
        but unenforceable would report success having promised logs nobody
        went looking for.
        """
        product = opts.product_logs
        require_product_logs = opts.require_product_logs
        if require_product_logs and not product:
            return Result(status=Status.Error, msg=_REQUIRE_PRODUCT_LOGS_CONTRADICTION)
        if not product:
            return Result(status=Status.Success)
        haul = _reduce_results(await self.ctx.do_for_all_hosts(_dispatch_get_product_logs))
        if not haul.is_ok or not require_product_logs:
            # The haul's own failure returns unchanged: it says WHY nothing
            # arrived, which a derived "no logs" verdict would replace with a
            # symptom.
            return haul
        for host in self.ctx.all_hosts():
            owned = _owned_by(host.products, self.project.name)
            if not owned:
                continue
            # One directory per product, straight from the run-tree contract:
            # a project's requirement is met when ANY of its products on this host
            # delivered something.
            base = layout.run_dir_of(host.log_dest())
            if not any(
                any(layout.product_logs_dir(base, host.id, p.name).glob("**/*")) for p in owned
            ):
                # A stopped container was passed over, not asked: say so, or
                # the failure blames products that were never given a chance.
                why = (
                    ": the container is not running (start it with `otto docker compose up`)"
                    if await _stopped(host)
                    else ""
                )
                return Result(
                    status=Status.Error,
                    msg=f"require_product_logs: no product logs retrieved from {host.id}{why}",
                )
        # The haul itself, not a fresh Success: a decline in it (a stopped
        # container passed over) is reported whether or not the requirement
        # was asked, so one flag cannot fold it away.
        return haul

    ####################
    #  Tools
    ####################

    @instruction(
        "install-tools",
        options=InstallToolsOptions,
        help="Install every project's dev tools, then (when asked) the host toolchains.",
        walk="forward",
        continue_on_failure=False,
        require_dependencies=True,
        dry_run_preview=True,
    )
    async def install_tools(self, opts: InstallToolsOptions) -> Result:
        """Install this project's dev tools on every fleet host.

        *toolchain* is accepted and does nothing at this layer, which is the
        declared contract rather than an oversight: a host has ONE toolchain,
        shared by every owner, so placing it is the orchestrator's host-global
        step -- the same reasoning that keeps debug logs out of
        :meth:`uninstall`. The field stays on the options class so a subclass
        with toolchain work of its own has somewhere to hang it, and so
        ``super().install_tools(opts)`` can be called with the caller's flags
        unchanged. ``toolchain`` is read off *opts* by the orchestrator, not
        here.
        """
        if not opts.dev:
            return Result(status=Status.Success)
        return _reduce_results(await self.ctx.do_for_all_hosts(_dispatch_install_dev_tools))

    @instruction(
        "uninstall-tools",
        options=UninstallToolsOptions,
        help="Remove every project's dev tools, then (when asked) the host toolchains.",
        walk="reverse",
        continue_on_failure=True,
        require_dependencies=False,
        dry_run_preview=True,
    )
    async def uninstall_tools(self, opts: UninstallToolsOptions) -> Result:
        """Remove this project's dev tools from every fleet host (best-effort).

        The removal twin of :meth:`install_tools`, and the dev-tool half of
        :meth:`cleanup` on its own: products stay installed. Every host is asked
        even after one fails, and each host's walk is the host verb's own
        best-effort removal, so one tool that will not go strands nothing else.
        *toolchain* is the orchestrator's, as it is for :meth:`install_tools`.
        """
        if not opts.dev:
            return Result(status=Status.Success)
        return _reduce_results(await self.ctx.do_for_all_hosts(_dispatch_uninstall_dev_tools))

    ####################
    #  Questions
    ####################

    @property
    def owns_products(self) -> bool:
        """Whether any fleet host carries a product owned by this project.

        The orchestrator's counted-project rule reads this: a project that owns no
        products anywhere and registered no actions of its own (a docs-only
        project, say) has no install state to contribute and must not drag the
        lab-level aggregate to PARTIAL.
        """
        return any(_owned_by(host.products, self.project.name) for host in self.ctx.all_hosts())

    @instruction(
        options=StatusOptions,
        help=(
            "Report each project's install state, and the lab's: "
            "exit 0 installed, 1 uninstalled, 2 partial."
        ),
        walk="forward",
        continue_on_failure=True,
        require_dependencies=False,
        combine_results=combine_install_states,
        render=render_status,
    )
    async def status(self, opts: StatusOptions) -> InstallState:  # noqa: ARG002 — --full is the orchestrator's (cleanliness is lab-level); the parameter is the override's
        """Report this project's install state across the fleet.

        COUNTS PRODUCTS, NOT HOSTS: a project's products are spread over hosts,
        so a reduction over host booleans could not say which hosts it left out.
        Counting the owned products directly can: all installed is INSTALLED,
        none is UNINSTALLED, anything between is PARTIAL -- the same meanings
        :meth:`otto.host.host.BaseHost.is_installed` and ``is_uninstalled`` give
        one host's products.

        Owning no products anywhere is UNINSTALLED, as
        :meth:`otto.host.host.BaseHost.is_uninstalled` answers for a host with none --
        nothing that could be installed is not vacuously "installed". Callers
        that need to tell "nothing to install" from "nothing installed" ask
        :attr:`owns_products`.
        """
        owner = self.project.name

        async def _count(host: "Host") -> tuple[int, int]:
            owned = _owned_by(host.products, owner)
            if not owned or await _stopped(host):
                return 0, len(owned)  # a stopped container's products are not installed
            installed = 0
            for product in owned:
                if await product.is_installed(host):  # a truth test, as a custom product may answer
                    installed += 1
            return installed, len(owned)

        installed = 0
        total = 0
        async with _ask_every_host(self.ctx, _count) as answers:
            async for answer in answers:
                host_installed, host_total = answer.result()
                installed += host_installed
                total += host_total
        if total == 0 or installed == 0:
            return InstallState.UNINSTALLED
        return InstallState.INSTALLED if installed == total else InstallState.PARTIAL

    async def out_of_date(self) -> list[str]:
        """Name each of this project's products that is installed but not current.

        Each entry is ``"<host id>/<product>"``, for every owned product whose
        :meth:`otto.host.product.Product.is_current` answers False. A separate
        question from :meth:`status`, never folded into it: an out-of-date
        product is still installed, so it never makes a project PARTIAL and
        never changes the status exit code. ``status`` reads it only for a
        project that answered INSTALLED, which is why this asks currency
        alone and never ``is_installed`` again.

        It asks only ``is_current`` and makes no docker probe of its own: the
        default :meth:`status` counts a stopped container's products as not
        installed, so a project with one is never INSTALLED and is never asked
        this. A project that overrides :meth:`status` can override this too.

        A project whose freshness comes from something otto cannot see
        overrides this, as it overrides :meth:`status`.
        """
        owner = self.project.name

        async def _stale(host: "Host") -> list[str]:
            owned = _owned_by(host.products, owner)
            return [f"{host.id}/{p.name}" for p in owned if not await p.is_current(host)]

        stale: list[str] = []
        async with _ask_every_host(self.ctx, _stale) as answers:
            async for answer in answers:
                stale.extend(answer.result())
        return stale

    async def is_uninstalled(self) -> bool:
        """Whether none of this project's products is installed anywhere on the fleet.

        DELIBERATELY UNPAIRED: there is no ``is_installed()`` at this layer; the
        converge that asks needs the three-way :meth:`status`, and a boolean
        cannot name PARTIAL. This is the same "none installed" a host answers
        (:meth:`otto.host.host.BaseHost.is_uninstalled`): a partly installed
        project is neither. Ask :meth:`status` for anything except "is there
        nothing of mine left to find".

        ONE AUTHORITY: a project whose install state comes from something otto
        cannot see overrides ``status`` and nothing else, and this answer
        follows it. The override is handed an instance of ITS OWN options
        class, rebuilt by ``_options_for`` -- see :meth:`cleanup`, which
        reaches its ``uninstall`` the same way and for the same reason. An
        override whose class has a field with no default is refused naming the
        field; such a project overrides ``is_uninstalled`` itself. The call
        runs with both instances laid, as :meth:`cleanup`'s does.
        """
        base = StatusOptions()
        probe = _options_for(self, "status", base, "is_uninstalled")
        with own_options(*((base,) if probe is base else (base, probe))):
            return await self.status(probe) is InstallState.UNINSTALLED

    async def is_clean(self) -> bool:
        """Whether nothing :meth:`cleanup` removes is left, products through docker staging.

        The matching question to :meth:`cleanup`, asked with the same scope:
        another project's leftovers are not this project's uncleanliness. Toolchain
        tools are host-global and are checked by the orchestrator, not here.
        Coverage data is the host's own question
        (:meth:`~otto.host.host.BaseHost.coverage_dirs_clean`, owner-scoped),
        which refuses under a dry run rather than guess, as does the staged-file
        question (:meth:`~otto.host.host.BaseHost.staged_files_absent`,
        owner-scoped: files only, never a stage directory).

        The docker staging is asked on every fleet host, in its own pass: a
        docker parent usually carries none of this project's products, and the
        products pass skips such a host.
        """
        project = self.project

        async def _clean(host: "Host") -> bool:
            products = _owned_by(host.products, project.name)
            tools = _owned_by(host.dev_tools, project.name)
            if not (products or tools) or await _stopped(host):
                return True  # nothing of ours here, or a stopped container: nothing installed
            for item in (*products, *tools):
                if await item.is_installed(host):
                    return False
            if not await host.coverage_dirs_clean(owner=project.name):
                return False
            return await host.staged_files_absent(owner=project.name)

        async def _staging_gone(host: "Host") -> bool:
            return not await _docker_staging_left(host, project)

        for probe in (_clean, _staging_gone):
            async with _ask_every_host(self.ctx, probe) as answers:
                async for answer in answers:
                    if not answer.result():
                        return False  # decided: the hosts still being asked are cancelled
        return True


def declare() -> None:
    """Declare :class:`ProjectActions` as otto's own actions in the instruction tables.

    The tables sit below this module and never import it, so this module
    fills their first-party slot (``FIRST_PARTY_ACTIONS``). It runs when the
    module is imported, and again from any caller that must not rely on that
    import: ``run_instruction`` before its lookup, and ``bootstrap()`` before
    any project's init runs, so a table a test emptied is filled again.
    Declaring again does nothing.
    """
    declare_first_party_actions(ProjectActions)


declare()


@registration_boundary
def register_project_actions(
    cls: "type[ProjectActions]", *, overwrite: bool = False
) -> "type[ProjectActions]":
    """Register *cls* as the calling project's actions; usable as a decorator.

    Call from an init module listed in ``.otto/settings.toml`` ``[init]`` --
    that import is what attributes the class to its project, via the marker
    ``bootstrap()`` sets around it. A project registers one actions class:
    registering again from the SAME project raises
    :class:`~otto.registry.DuplicateRegistration` unless *overwrite* is true,
    and the replacement's bodies replace the old ones whole. Different projects
    each registering their own class is the intended composition, not a
    collision.

    *cls*'s ``@instruction``-marked methods (those declared on *cls* itself)
    become this project's project-instruction bodies, in the same
    :class:`~otto.instruction_catalog.ProjectActionsEntry` -- a project that overrides
    ``install`` or declares a new project instruction of its own gets both from
    one decorator. The table's own rules apply: a walk shape is fixed by
    whichever project declares the name first, and an override of a first-party
    instruction must carry an options class that inherits the first-party one
    -- either raises :exc:`~otto.instruction_catalog.ProjectInstructionError`, and
    nothing is registered.

    Returns *cls* unchanged so it can be used as a decorator.

    Raises:
        otto.registry.RegistrationRefused: If called outside a project's init
            import (nothing to attribute the class to); a ``ValueError``.
        otto.registry.DuplicateRegistration: If this project already registered
            actions and *overwrite* is false.
        otto.instruction_catalog.ProjectInstructionError: If the bodies break a
            table rule, or two methods of *cls* claim one name.
    """
    project = registration_owner()
    # otto's own class carries otto's bodies (declared in FIRST_PARTY_ACTIONS);
    # a project that registers it unchanged declares none of its own.
    bodies = () if cls is ProjectActions else _bodies_of(cls, project)
    entry = ProjectActionsEntry(cls, bodies)
    # With no owner the key is the class name, which the refusal names.
    PROJECT_ACTIONS.register(
        name=project if project is not None else cls.__name__, entry=entry, overwrite=overwrite
    )
    return cls


def actions_for(*, project: "Project", ctx: "OttoContext") -> ProjectActions:
    """Build *project*'s actions: its registered subclass, else otto's default.

    The class is :func:`~otto.instruction_catalog.registered_actions_class`'s,
    the one choice the contributor answer reads too.

    A project that registers nothing gets :class:`ProjectActions` itself, so the
    zero-effort case is a working lifecycle rather than an error.

    THE INSTANCE IS HANDED A PROJECT-SCOPED VIEW, never the plain context. This
    one line is where a project's whole lifecycle acquires its fleet of interest
    and its owner stamp (spec section 7) -- every walk the returned object
    drives, including every walk a SUBCLASS otto has never seen drives, is
    bound by construction rather than by an argument each of them remembers.
    """
    registered = registered_actions_class(project.name)
    cls = ProjectActions if registered is None else cast("type[ProjectActions]", registered)
    return cls(project=project, ctx=ctx.for_project(name=project.name))
