"""Per-project ``ProjectActions`` — owner-scoped defaults, tri-state status, registration.

NO LOCAL REGISTRY-ISOLATION FIXTURE HERE, deliberately. ``PROJECT_ACTIONS`` is
an ``otto.registry.Registry``, and the root conftest's autouse
``_isolate_registries`` discovers every ``Registry`` reachable from a loaded
``otto.*`` module dynamically — this one included, from the import above.
Pinned by ``test_registration_survives_a_repeat_run`` below, which registers
the same project name a second time in the same process.
"""

import asyncio
import contextlib
import logging

import pytest

from otto import layout
from otto.context import OttoContext, ProjectContextView
from otto.errors import OttoError
from otto.host.host import BaseHost
from otto.host.local_host import LocalHost
from otto.invocation import RunPolicy, install_policy, reset_binding
from otto.labs.loader import Lab
from otto.project import (
    PROJECT_ACTIONS,
    Cleanliness,
    CleanlinessItem,
    CleanlinessKind,
    CleanlinessReport,
    CleanupOptions,
    GetLogsOptions,
    InstallOptions,
    InstallState,
    InstallToolsOptions,
    ProjectActions,
    ProjectStatus,
    StatusOptions,
    UninstallOptions,
    UninstallToolsOptions,
    actions_for,
    register_project_actions,
)
from otto.registry import registering_project
from otto.result import CommandResult, Result
from otto.run_context import WALK_SELECTION
from otto.utils import Status
from tests._fixtures.fake_project import fake_project

PROJECT = fake_project("acme")
OTHER_REPO = fake_project("other")


def _fail(msg):
    return Result(status=Status.Failed, msg=msg)


class _FakeItem:
    """Product/dev-tool double — the four lifecycle verbs plus ``name``/``owner``."""

    creates_hosts = False
    install_order = 0  # a Product double carries the wave key (spec goal 1)

    def __init__(self, name, owner, installed=False, current=True, **scripted):
        self.name = name
        self.owner = owner
        self.installed = installed
        self.current = current
        self.calls = []
        self._scripted = scripted

    async def _verb(self, verb, host):
        self.calls.append((verb, host.id))
        return self._scripted.get(verb, Result(status=Status.Success))

    async def stage(self, host):
        return await self._verb("stage", host)

    async def install(self, host):
        return await self._verb("install", host)

    async def uninstall(self, host):
        return await self._verb("uninstall", host)

    async def is_installed(self, host):
        self.calls.append(("is_installed", host.id))
        return self.installed

    async def is_current(self, host):
        self.calls.append(("is_current", host.id))
        return self.current


# The host verbs ProjectActions' dispatch helpers call on each fleet host.
# Anything else asked of the double is a mistake and raises AttributeError,
# rather than being silently recorded as a verb the host layer does not have.
_HOST_VERBS = (
    "install",
    "uninstall",
    "get_product_logs",
    "install_dev_tools",
    "uninstall_dev_tools",
    "remove_coverage_dirs",
    "remove_staged_files",
)


class _FakeHost:
    """Recording host double: fleet verbs are recorded, products/dev tools are data."""

    def __init__(self, host_id, products=(), dev_tools=(), log_dir=None):
        self.id = host_id
        self.products = list(products)
        self.dev_tools = list(dev_tools)
        self.calls = []
        self._scripted = {}
        self._log_dir = log_dir

    def script(self, verb, outcome):
        """Make *verb* return *outcome* — or raise it, when it is an exception."""
        self._scripted[verb] = outcome

    def log_dest(self, dest=None):
        assert self._log_dir is not None, f"host {self.id} was given no log dir"
        return self._log_dir

    async def coverage_dirs_clean(self, owner=None):
        """The coverage question: True (clean) unless scripted; recorded like a verb."""
        self.calls.append(("coverage_dirs_clean", {"owner": owner}))
        outcome = self._scripted.get("coverage_dirs_clean", True)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def staged_files_absent(self, owner=None):
        """The staged-file question: True (gone) unless scripted; recorded like a verb."""
        self.calls.append(("staged_files_absent", {"owner": owner}))
        outcome = self._scripted.get("staged_files_absent", True)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def __getattr__(self, name):
        if name not in _HOST_VERBS:
            raise AttributeError(name)

        async def _recorder(*_args, **kwargs):
            self.calls.append((name, kwargs))
            outcome = self._scripted.get(name, Result(status=Status.Success))
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        return _recorder


class _FakeCtx:
    """OttoContext double — the two dispatch seams ProjectActions uses.

    A PLAIN-CONTEXT double, deliberately: ``ProjectActions`` is constructed
    around ``ctx.for_project(name)``, so what these tests exercise is the REAL
    :class:`~otto.context.ProjectContextView` sitting on top of this. The owner
    every host verb below records therefore comes from production code, not
    from a double reimplementing the injection it is meant to certify.

    ``_scope_owner`` is the view's other half — the universe binding — and is
    recorded rather than honoured (this double holds a list, not a lab, so
    there is nothing here to narrow). Recording it is what lets a test assert
    the project layer's walks are BOUND as well as stamped.
    """

    # The real seam, applied to the double: `for_project` only wraps, so borrowing
    # OttoContext's own method keeps a second copy of the wiring out of the
    # tests that exist to certify it.
    for_project = OttoContext.for_project
    # The cleanup warning's latch and the coverage read, borrowed for the same
    # reason: the once-per-invocation rule is the context's, not this double's.
    claim_cleanup_warning = OttoContext.claim_cleanup_warning
    collecting_coverage = OttoContext.collecting_coverage
    cov = OttoContext.cov

    def __init__(self, hosts):
        self.hosts = list(hosts)
        self.scope_owners = []
        self.policy = RunPolicy()
        self.cov_decision = None

    def all_hosts(self, *, _scope_owner=None, **_selection):
        self.scope_owners.append(_scope_owner)
        return iter(self.hosts)

    async def do_for_all_hosts(self, method, *args, _scope_owner=None, **kwargs):
        """Apply *method* per host EXACTLY as the production seam does.

        The call shape is ``method(host, ...)`` -- the function object it was
        handed, applied to the host, with NO name lookup (``otto/run_context.py``'s
        ``method(h, *args, **kwargs)``). An earlier version looked the verb up
        by ``method.__name__`` on the double when it had one, which is dynamic
        dispatch where the real seam is static: it certified host-class
        overrides the production walks did not honour. Exceptions are CAPTURED
        as values rather than propagated, as there.

        Every coroutine ``ProjectActions`` hands this therefore runs FOR REAL
        against the double -- the dispatch helpers land on the recorded fleet
        verbs below, and the owned-dev-tool walkers on its product/tool lists.
        """
        # The walk's selection options are the walk's, never the method's.
        for option in WALK_SELECTION:
            kwargs.pop(option, None)
        self.scope_owners.append(_scope_owner)
        out = {}
        for host in self.hosts:
            try:
                out[host.id] = await method(host, *args, **kwargs)
            except Exception as exc:  # noqa: PERF203,BLE001 — mirrors do_for_all_hosts' capture
                out[host.id] = exc
        return out


def _fake_ctx(n=2, **host_kwargs):
    hosts = [_FakeHost(f"h{i}", **host_kwargs) for i in range(n)]
    return _FakeCtx(hosts), hosts


def _actions(ctx, project=PROJECT, cls=ProjectActions):
    """Build actions the way production does — around ``ctx.for_project(project.name)``.

    ``actions_for`` is the only constructor a user's project ever reaches, and the
    project-scoped view it supplies is what carries the owner scope now that no
    ``ProjectActions`` body spells ``owner=``. Constructing around the plain
    double instead would exercise an unscoped instance nothing produces, and
    every ``{"owner": "acme"}`` assertion below would be measuring the absence
    of a seam rather than the seam.
    """
    return cls(project=project, ctx=ctx.for_project(name=project.name))


def _ctx_with_products(owner, installed_flags, other_flags=()):
    """One host carrying *owner*'s products plus another project's, per flag list."""
    products = [_FakeItem(f"p{i}", owner, installed=f) for i, f in enumerate(installed_flags)]
    products += [_FakeItem(f"o{i}", "other", installed=f) for i, f in enumerate(other_flags)]
    host = _FakeHost("h0", products=products)
    return _FakeCtx([host]), host


# ── install ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_default_install_dispatches_owner_scoped_to_all_hosts():
    # Kills: forgetting the owner filter — project A's actions would install
    # project B's products (the exact cross-project bleed the design forbids).
    ctx, hosts = _fake_ctx(n=2)
    result = await _actions(ctx).install(InstallOptions())
    assert result.is_ok
    for h in hosts:
        assert h.calls == [("install", {"owner": "acme"})]


@pytest.mark.asyncio
async def test_every_project_walk_is_bound_to_its_own_projects_universe():
    """The view's OTHER half: this layer's walks name their project as well as stamp it.

    Every ``{"owner": "acme"}`` assertion in this file reads the stamp, which
    the host verbs record. The universe binding is a second, separate override
    on the view and leaves no trace in those records at all — a view that bound
    nothing would pass every other test here while walking the whole union.
    Both surfaces are exercised because both are overridden: ``install``
    dispatches, ``owns_products`` iterates.
    """
    ctx, _ = _fake_ctx(n=1)
    actions = _actions(ctx)

    assert (await actions.install(InstallOptions())).is_ok
    assert actions.owns_products is False
    # install reads the fleet for its phase split, then dispatches; owns_products iterates.
    assert ctx.scope_owners == ["acme", "acme", "acme"]


@pytest.mark.asyncio
async def test_default_install_reduces_first_host_failure():
    ctx, hosts = _fake_ctx(n=2)
    hosts[1].script("install", _fail("no space"))
    result = await _actions(ctx).install(InstallOptions())
    assert not result.is_ok
    assert result.status is Status.Failed  # the host's own status, not a generic one
    assert hosts[1].id in result.msg  # kills: dropping WHICH host failed
    assert "no space" in result.msg


@pytest.mark.asyncio
async def test_a_failed_command_result_with_no_msg_still_names_why():
    """A hook that returns ``host.run``'s own failure carries its reason in ``value``.

    ``ShellProduct.install`` hands back the ``Results`` of its install
    command, whose ``msg`` is empty: the reason is the failing command and its
    output. The summary once ended ``host 'h1': `` with nothing after it.
    """
    from otto.result import CommandResult, Results

    ctx, hosts = _fake_ctx(n=2)
    failed = CommandResult(
        status=Status.Failed,
        output="chmod: cannot access '/opt/stage/app.bin': Not a directory\n",
        command="chmod +x /opt/stage/app.bin",
        retcode=1,
    )
    hosts[1].script("install", Results.collect(items=[failed]))
    result = await _actions(ctx).install(InstallOptions())
    assert result.status is Status.Failed
    assert result.msg.startswith(f"host {hosts[1].id!r}: ")
    assert "chmod +x /opt/stage/app.bin" in result.msg
    assert "exit 1" in result.msg
    assert "Not a directory" in result.msg


@pytest.mark.asyncio
async def test_a_failed_result_with_no_reason_at_all_still_says_how_it_ended():
    ctx, hosts = _fake_ctx(n=1)
    hosts[0].script("install", Result(status=Status.Error))
    result = await _actions(ctx).install(InstallOptions())
    assert not result.msg.endswith(": "), result.msg
    assert result.msg == f"host {hosts[0].id!r}: failed (Error) with no reason given"


@pytest.mark.asyncio
async def test_install_reduces_a_captured_host_exception():
    # do_for_all_hosts captures exceptions AS VALUES; a reduction that only
    # understands Results would treat a crashed host as a pass.
    ctx, hosts = _fake_ctx(n=2)
    hosts[0].script("install", OSError("ssh died"))
    result = await _actions(ctx).install(InstallOptions())
    assert not result.is_ok
    assert "h0" in result.msg
    assert "ssh died" in result.msg


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["host", "project"])
async def test_an_installed_product_is_skipped_through_every_install_entry(entry):
    """#367: the library verb and the `otto run install` walk share one skip.

    The project entry runs the REAL ``ProjectActions`` -> ``_dispatch_install``
    seam onto a real host, so a skip restated at either entry (or missing from
    one) makes the two parametrizations disagree.
    """
    done, fresh = _FakeItem("p0", "acme", installed=True), _FakeItem("p1", "acme")
    host = LocalHost()
    host.products = [done, fresh]
    if entry == "host":
        result = await host.install(owner="acme")
    else:
        result = await _actions(_FakeCtx([host])).install(InstallOptions())
    assert result.is_ok
    assert [v for v, _ in done.calls] == ["is_installed", "is_current"]
    assert [v for v, _ in fresh.calls] == ["is_installed", "stage", "install"]


# ── uninstall / cleanup ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_uninstall_hardwires_debug_logs_off():
    # THE spec §5 rule at the project layer: host debug logs belong to no project,
    # so a per-project uninstall must never gather them (N projects would each sweep,
    # overwriting the last). Kills: forwarding get_debug_logs, or omitting it
    # and inheriting the host default of True.
    ctx, hosts = _fake_ctx(n=1)
    await _actions(ctx).uninstall(UninstallOptions())
    assert hosts[0].calls == [
        ("uninstall", {"get_product_logs": True, "get_debug_logs": False, "owner": "acme"}),
    ]


@pytest.mark.asyncio
async def test_uninstall_forwards_get_product_logs_false():
    ctx, hosts = _fake_ctx(n=1)
    await _actions(ctx).uninstall(UninstallOptions(product_logs=False))
    assert hosts[0].calls[0][1]["get_product_logs"] is False


@pytest.mark.asyncio
async def test_cleanup_uninstalls_then_removes_owner_scoped_dev_tools():
    # Kills: cleanup that skips the tools (leaving probes behind), that drops
    # the owner scope (removing another project's tools), or that removes tools
    # BEFORE the products that may need them.
    #
    # The tool WALK is the host verb's -- filter, order and best-effort rule
    # are pinned in tests/unit/host/test_host_lifecycle_filters.py. What this
    # layer owes is dispatching it once per host, owner-scoped, second; the
    # empty tool records below are the other half of that claim (a re-inlined
    # walk here would show up as calls on the tools themselves).
    mine = _FakeItem("probe", "acme")
    theirs = _FakeItem("their-probe", "other")
    ctx, hosts = _fake_ctx(n=1, dev_tools=[mine, theirs])
    result = await _actions(ctx).cleanup(CleanupOptions())
    assert result.is_ok
    assert hosts[0].calls == [
        ("uninstall", {"get_product_logs": True, "get_debug_logs": False, "owner": "acme"}),
        ("remove_coverage_dirs", {"owner": "acme"}),
        ("uninstall_dev_tools", {"owner": "acme"}),
        ("remove_staged_files", {"owner": "acme"}),
    ]
    assert mine.calls == []
    assert theirs.calls == []


@pytest.mark.asyncio
async def test_cleanup_forwards_get_product_logs_to_the_uninstall_half():
    # Kills: `await self.uninstall(UninstallOptions())` with the flag dropped on the floor.
    # `cleanup` is `uninstall` plus the tooling, so a caller that asked to skip
    # the log haul asked cleanup's uninstall half to skip it too — and hard-
    # wiring True passes every other cleanup test in this file, all of which
    # take the default.
    ctx, hosts = _fake_ctx(n=1, dev_tools=[_FakeItem("probe", "acme")])
    result = await _actions(ctx).cleanup(CleanupOptions(product_logs=False))
    assert result.is_ok
    assert hosts[0].calls == [
        ("uninstall", {"get_product_logs": False, "get_debug_logs": False, "owner": "acme"}),
        ("remove_coverage_dirs", {"owner": "acme"}),
        ("uninstall_dev_tools", {"owner": "acme"}),
        ("remove_staged_files", {"owner": "acme"}),
    ]


@pytest.mark.asyncio
async def test_cleanup_reports_a_failed_dev_tool_removal():
    ctx, hosts = _fake_ctx(n=1, dev_tools=[_FakeItem("probe", "acme")])
    hosts[0].script("uninstall_dev_tools", _fail("busy"))
    result = await _actions(ctx).cleanup(CleanupOptions())
    assert not result.is_ok
    assert "h0" in result.msg
    assert "busy" in result.msg


@pytest.mark.asyncio
async def test_cleanup_still_removes_dev_tools_after_a_failed_uninstall():
    # Best-effort teardown: a stranded product must not strand the tooling too.
    ctx, hosts = _fake_ctx(n=1, dev_tools=[_FakeItem("probe", "acme")])
    hosts[0].script("uninstall", _fail("busy"))
    result = await _actions(ctx).cleanup(CleanupOptions())
    assert not result.is_ok
    assert "busy" in result.msg  # the FIRST failure is what is reported
    assert ("uninstall_dev_tools", {"owner": "acme"}) in hosts[0].calls


@pytest.fixture
def staging_removals(monkeypatch):
    """Record each docker-staging removal cleanup asks for, as ``(host, project)``.

    Patched where it is defined: the step's own behaviour on a docker parent is
    pinned in tests/unit/docker/test_project_staging_cleanup.py. What this
    layer owes is asking it on every fleet host, for this project, after the
    dev tools.
    """
    from otto.docker import compose as compose_mod

    seen = []
    outcomes = {}

    async def _record(host, project):
        seen.append((host.id, project.name))
        host.calls.append(("remove_project_staging", {}))
        return outcomes.get(host.id, Result(status=Status.Success))

    monkeypatch.setattr(compose_mod, "remove_project_staging", _record)
    _record.seen = seen
    _record.outcomes = outcomes
    return _record


@pytest.mark.asyncio
async def test_cleanup_removes_the_project_s_docker_staging_on_every_host_last(staging_removals):
    ctx, hosts = _fake_ctx(n=2, dev_tools=[_FakeItem("probe", "acme")])
    result = await _actions(ctx).cleanup(CleanupOptions())
    assert result.is_ok
    assert staging_removals.seen == [("h0", "acme"), ("h1", "acme")]
    for host in hosts:
        assert [verb for verb, _ in host.calls] == [
            "uninstall",
            "remove_coverage_dirs",
            "uninstall_dev_tools",
            "remove_staged_files",
            "remove_project_staging",
        ]


@pytest.mark.asyncio
async def test_cleanup_reports_a_failed_staging_removal(staging_removals):
    ctx, _hosts = _fake_ctx(n=2)
    staging_removals.outcomes["h1"] = _fail("rm: cannot remove: Permission denied")
    result = await _actions(ctx).cleanup(CleanupOptions())
    assert not result.is_ok
    assert "h1" in result.msg
    assert "Permission denied" in result.msg
    assert staging_removals.seen == [("h0", "acme"), ("h1", "acme")]


@pytest.mark.asyncio
async def test_cleanup_still_removes_the_staging_after_the_earlier_steps_failed(staging_removals):
    ctx, hosts = _fake_ctx(n=1, dev_tools=[_FakeItem("probe", "acme")])
    hosts[0].script("uninstall", _fail("busy"))
    hosts[0].script("uninstall_dev_tools", _fail("locked"))
    result = await _actions(ctx).cleanup(CleanupOptions())
    assert "busy" in result.msg  # the FIRST failure is what is reported
    assert staging_removals.seen == [("h0", "acme")]


@pytest.fixture
def staging_survey(monkeypatch):
    """Script the one survey both ``cleanup`` and ``is_clean`` ask, and record removals.

    ``staging_to_remove`` and ``staging_keys_on`` are patched where they are
    defined, so the REAL ``remove_project_staging`` and the real ``is_clean``
    pass both read the same scripted survey: the same input through both entry
    points.
    """
    from otto.docker import compose as compose_mod
    from otto.docker import staging as staging_mod
    from otto.docker.compose import StagingKey, StagingSurvey

    # A removed tree: the command succeeded and printed nothing.
    removed = CommandResult(status=Status.Success, output="", retcode=0)
    state = {"survey": StagingSurvey([], [], []), "removed": [], "rm": removed}

    async def _survey(host, project):
        del host, project
        return state["survey"]

    async def _remove_project_tree(host, key, *, stack, trusted_refs):
        del stack, trusted_refs
        state["removed"].append((host.id, key))
        rm = state["rm"]
        return staging_mod.StagingRemoval(rm, staging_mod.cleanup_outcome(rm), "")

    monkeypatch.setattr(compose_mod, "staging_keys_on", lambda h, p: [StagingKey("s", True)])
    monkeypatch.setattr(compose_mod, "staging_to_remove", _survey)
    monkeypatch.setattr(staging_mod, "remove_project_tree", _remove_project_tree)

    def _script(remove=(), kept=(), unreadable=()):
        state["survey"] = StagingSurvey(
            [StagingKey(k, True) for k in remove], list(kept), list(unreadable)
        )

    _script.state = state
    return _script


@pytest.mark.asyncio
async def test_cleanup_and_is_clean_agree_on_a_staging_leftover(staging_survey):
    staging_survey(remove=["stack-a"])
    ctx, _hosts = _fake_ctx(n=1)
    actions = _actions(ctx)

    assert await actions.is_clean() is False
    result = await actions.cleanup(CleanupOptions())

    assert result.status is Status.Success, result.msg
    assert staging_survey.state["removed"] == [("h0", "stack-a")]


@pytest.mark.asyncio
async def test_cleanup_and_is_clean_agree_on_a_kept_live_stack(staging_survey):
    """A kept stack is clean (cleanup will not touch it) AND named in cleanup's result."""
    staging_survey(kept=["stack-a"])
    ctx, _hosts = _fake_ctx(n=1)
    actions = _actions(ctx)

    assert await actions.is_clean() is True
    result = await actions.cleanup(CleanupOptions())

    assert result.status is Status.Skipped
    assert "h0" in result.msg
    assert "stack-a" in result.msg
    assert staging_survey.state["removed"] == []


@pytest.mark.asyncio
async def test_cleanup_and_is_clean_agree_on_a_stack_nobody_could_list(staging_survey):
    staging_survey(unreadable=["stack-a"])
    ctx, _hosts = _fake_ctx(n=1)
    actions = _actions(ctx)

    with pytest.raises(OttoError, match="stack-a"):
        await actions.is_clean()
    result = await actions.cleanup(CleanupOptions())

    assert result.status is Status.Skipped
    assert "stack-a" in result.msg
    assert staging_survey.state["removed"] == []


@pytest.mark.asyncio
async def test_a_failed_staging_removal_outranks_a_declined_dev_tool_removal(staging_survey):
    """The ladder's other order: the decline comes first, the failure after it."""
    from otto.result import CommandResult

    staging_survey(remove=["stack-a"])
    staging_survey.state["rm"] = CommandResult(
        status=Status.Failed, output="rm: Permission denied", command="rm", retcode=1
    )
    ctx, hosts = _fake_ctx(n=1, dev_tools=[_FakeItem("probe", "acme")])
    hosts[0].script(
        "uninstall_dev_tools", Result(status=Status.Skipped, msg="h0: container not running")
    )

    result = await _actions(ctx).cleanup(CleanupOptions())

    assert not result.is_ok
    assert "Permission denied" in result.msg


@pytest.mark.asyncio
@pytest.mark.parametrize("required", [True, False])
async def test_get_logs_reports_a_passed_over_host_whatever_the_requirement(required):
    """A decline in the haul is reported with or without ``require_product_logs``.

    The host verb opens its message with the host's id; the reduction names
    the host once.
    """
    ctx, hosts = _fake_ctx(n=1)
    hosts[0].script(
        "get_product_logs", Result(status=Status.Skipped, msg="h0: container not running")
    )

    result = await _actions(ctx).get_logs(GetLogsOptions(require_product_logs=required))

    assert result.status is Status.Skipped
    assert result.msg == "host 'h0': container not running"


@pytest.mark.asyncio
async def test_a_failure_outranks_a_kept_stack_in_cleanup_s_result(staging_survey):
    """The decline ladder: a failed step is reported over a kept stack that comes after it."""
    staging_survey(kept=["stack-a"])
    ctx, hosts = _fake_ctx(n=1, dev_tools=[_FakeItem("probe", "acme")])
    hosts[0].script("uninstall_dev_tools", _fail("locked"))

    result = await _actions(ctx).cleanup(CleanupOptions())

    assert not result.is_ok
    assert "locked" in result.msg


@pytest.mark.asyncio
async def test_cleanup_hands_a_project_override_an_instance_of_its_own_class():
    """``cleanup``'s product half honours a project's ``uninstall``, with the project's class.

    THE HEADLINE USE CASE IS THE TRIGGER: a project adds a flag to one of the
    six. ``cleanup``'s product half is ``self.uninstall(...)``, which resolves
    through the MRO to the project's body -- and used to hand it an instance of
    OTTO's class, so the first read of the project's own field raised
    ``AttributeError`` out of ``otto run cleanup`` and out of every
    ``ensure("clean")`` marker. The instance is rebuilt as the registered
    body's class now.

    Two claims: the project's own ``soft`` takes its DEFAULT, and
    ``product_logs`` ARRIVES -- ``cleanup``'s caller asked to skip the log
    haul and the override has to hear it, which it does because both classes
    carry a field of that name.

    Kills: handing over the base instance (``AttributeError`` on ``soft``),
    and building the project's class from defaults only (``product_logs`` comes
    back True).
    """
    from typing import Annotated

    import typer

    from otto import options
    from otto.cli.run import instruction

    seen = []

    @options
    class SoftUninstall(UninstallOptions):
        soft: Annotated[bool, typer.Option(help="Quiesce before teardown.")] = True

    with registering_project("softy"):

        @register_project_actions
        class Softy(ProjectActions):
            @instruction(options=SoftUninstall)
            async def uninstall(self, opts: SoftUninstall):
                seen.append((type(opts).__name__, opts.soft, opts.product_logs))
                return await super().uninstall(opts)

    ctx, hosts = _fake_ctx(n=1, dev_tools=[_FakeItem("probe", "acme")])
    result = await _actions(ctx, cls=Softy).cleanup(CleanupOptions(product_logs=False))

    assert result.is_ok
    assert seen == [("SoftUninstall", True, False)]
    assert hosts[0].calls == [
        ("uninstall", {"get_product_logs": False, "get_debug_logs": False, "owner": "acme"}),
        ("remove_coverage_dirs", {"owner": "acme"}),
        ("uninstall_dev_tools", {"owner": "acme"}),
        ("remove_staged_files", {"owner": "acme"}),
    ]


@pytest.mark.asyncio
async def test_cleanup_hands_uninstall_what_it_built_and_hooks_read_the_same():
    """The override's instance and otto's base are laid for the call; only ``product_logs`` gives.

    A hook inside the override reads either class back as the object the
    body got (or the base ``cleanup`` built), and an unrelated class with a
    ``product_logs`` field hears the caller's choice.
    """
    from typing import Annotated

    import typer

    from otto import get_options, options
    from otto.cli.run import instruction

    @options
    class SoftUninstall(UninstallOptions):
        soft: Annotated[bool, typer.Option(help="Quiesce before teardown.")] = True

    @options
    class Logs:
        product_logs: bool = True

    seen = {}

    with registering_project("softy"):

        @register_project_actions
        class Softy(ProjectActions):
            @instruction(options=SoftUninstall)
            async def uninstall(self, opts: SoftUninstall):
                seen["opts"] = opts
                seen["own"] = get_options(type(opts))
                seen["base"] = get_options(UninstallOptions)
                seen["logs"] = get_options(Logs)
                return Result(status=Status.Success)

    ctx, _hosts = _fake_ctx(n=1, dev_tools=[_FakeItem("probe", "acme")])
    await _actions(ctx, cls=Softy).cleanup(CleanupOptions(product_logs=False, debug_logs=False))

    opts = seen["opts"]
    assert opts.product_logs is False
    assert opts.debug_logs is True
    assert seen["own"] is opts
    assert seen["base"].debug_logs is True
    assert seen["logs"].product_logs is False


@pytest.mark.asyncio
async def test_cleanup_refuses_an_uninstall_override_with_a_required_field():
    """A field with NO default cannot be built from otto's class, so ``cleanup`` refuses.

    The one shape the rebuild cannot serve. ``cleanup`` holds a
    ``CleanupOptions``; a required field on the project's ``uninstall`` class was
    never asked for on ``otto run cleanup``'s command line and has no default
    to fall back on, so there is no value to pass and no way to invent one.

    REFUSED BY NAME, up front, rather than left to the constructor: a pydantic
    options class would raise ``ValidationError`` (rendered as a CLI
    ``BadParameter``) and a plain dataclass a bare ``TypeError``, and neither
    mentions ``cleanup`` -- which is the only place the project can fix it.
    """
    from typing import Annotated

    import typer

    from otto import options
    from otto.cli.run import instruction
    from otto.instruction_catalog import ProjectInstructionError

    ran = []

    @options(kw_only=True)
    class DrainUninstall(UninstallOptions):
        drain: Annotated[bool, typer.Option(help="Drain before teardown.")]

    with registering_project("drainer"):

        @register_project_actions
        class Drainer(ProjectActions):
            @instruction(options=DrainUninstall)
            async def uninstall(self, opts: DrainUninstall):
                ran.append(opts.drain)
                return await super().uninstall(opts)

    ctx, hosts = _fake_ctx(n=1, dev_tools=[_FakeItem("probe", "acme")])
    with pytest.raises(ProjectInstructionError) as caught:
        await _actions(ctx, cls=Drainer).cleanup(CleanupOptions())

    message = str(caught.value)
    assert "drain" in message
    assert "DrainUninstall" in message
    assert "cleanup" in message  # names the method the project must override too
    assert ran == []
    assert hosts[0].calls == []  # refused BEFORE the teardown started


@pytest.mark.asyncio
async def test_cleanup_over_an_unregistered_subclass_falls_back_to_the_base_options():
    """No registered body for this class means nothing better to build than otto's own.

    A subclass used WITHOUT ``@register_project_actions`` -- a test double, or
    a class driven directly -- has no body in the table, so ``body_for`` lands
    on otto's, whose options class is the one ``cleanup`` already holds. The
    fallback is what keeps such a class working rather than raising on a
    lookup that was never going to find anything.
    """
    seen = []

    class Unregistered(ProjectActions):
        async def uninstall(self, opts):
            seen.append(type(opts).__name__)
            return await super().uninstall(opts)

    ctx, hosts = _fake_ctx(n=1, dev_tools=[_FakeItem("probe", "acme")])
    result = await _actions(ctx, cls=Unregistered).cleanup(CleanupOptions(product_logs=False))

    assert result.is_ok
    assert seen == ["UninstallOptions"]
    assert hosts[0].calls[0][1]["get_product_logs"] is False


@pytest.mark.asyncio
async def test_dev_tool_walks_dispatch_through_the_host_instance():
    """A host CLASS that overrides either verb must be the one that runs.

    Kills: handing ``do_for_all_hosts`` an unbound ``BaseHost.<verb>``, which
    calls that body with no attribute lookup on the host -- freezing the walk
    to ``BaseHost`` and silently bypassing every registered host-class
    override, so ``otto host <id> …`` and ``otto run …`` would disagree while
    both reported success.
    """

    class _OverridingHost(_FakeHost):
        async def install_dev_tools(self, owner=None):
            self.calls.append(("overridden-install", {"owner": owner}))
            return Result(status=Status.Success)

        async def uninstall_dev_tools(self, owner=None):
            self.calls.append(("overridden-uninstall", {"owner": owner}))
            return Result(status=Status.Success)

    host = _OverridingHost("h0", dev_tools=[_FakeItem("probe", "acme")])
    actions = _actions(_FakeCtx([host]))
    assert (await actions.install_tools(InstallToolsOptions())).is_ok
    assert (await actions.cleanup(CleanupOptions())).is_ok
    assert ("overridden-install", {"owner": "acme"}) in host.calls
    assert ("overridden-uninstall", {"owner": "acme"}) in host.calls


@pytest.mark.asyncio
async def test_cleanup_twice_over_a_gone_docker_container_succeeds(tmp_path, monkeypatch):
    """A REAL docker_image product whose container is gone cleans up twice (issue #688).

    The earlier ``run uninstall`` removed the container, so ``docker logs`` and
    ``docker rm -f`` both answer "No such container". Kills: the product-log
    haul turning that answer into the failure ``otto run cleanup`` exits 2 on.
    """
    from pathlib import Path

    from otto.declared import DeclaredEntry
    from otto.host import product as product_mod
    from otto.host.local_host import LocalHost
    from otto.registry import resolved
    from otto.result import CommandResult

    monkeypatch.chdir(tmp_path)  # the product-log haul lands under the CWD
    gone = "Error response from daemon: No such container: edge"

    calls = []

    async def _exec(cmd, **_kw):
        calls.append(cmd)
        if "docker logs" in cmd or "docker rm -f" in cmd:
            return CommandResult(status=Status.Error, output=gone, command=cmd, retcode=1)
        return CommandResult(status=Status.Success, output="", command=cmd, retcode=0)

    host = LocalHost()
    host.exec = _exec
    entry = DeclaredEntry(
        name="edge",
        kind="docker_image",
        seam="products",
        owner="acme",
        base_dir=Path("/project"),
        match={},
        params={"image": "edge:1"},
    )
    edge = resolved(product_mod.PRODUCT_KINDS.get("docker_image").factory)(entry, host)
    edge.owner = "acme"  # what attaching stamps; the factory alone leaves it unset
    host.products = [edge]
    actions = _actions(_FakeCtx([host]))
    first = await actions.cleanup(CleanupOptions())
    second = await actions.cleanup(CleanupOptions())
    assert calls.count("docker logs edge 2>&1") == 2  # the haul really ran, both times
    assert first.status is Status.Success, first.msg
    assert second.status is Status.Success, second.msg


# ── tools ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_install_tools_dispatches_the_owner_scoped_dev_tool_install():
    # Kills: dropping the owner scope (this project's install_tools would place a
    # neighbour's tooling), and kills re-walking the tools here -- the walk's
    # order and stop-on-first-failure rule belong to the host verb, and a copy
    # at this layer drifts from it (it did, until the verb learned owner=).
    mine = _FakeItem("probe", "acme")
    theirs = _FakeItem("their-probe", "other")
    ctx, hosts = _fake_ctx(n=2, dev_tools=[mine, theirs])
    result = await _actions(ctx).install_tools(InstallToolsOptions())
    assert result.is_ok
    for h in hosts:
        assert h.calls == [("install_dev_tools", {"owner": "acme"})]
    assert mine.calls == []
    assert theirs.calls == []


@pytest.mark.asyncio
async def test_install_tools_reports_a_failed_dev_tool_install_naming_the_host():
    # The walk's own rules -- stage before install, first failure stops it --
    # are the host verb's and are pinned in tests/unit/host/. What this layer
    # owes is reporting that failure WITH the host that produced it.
    ctx, hosts = _fake_ctx(n=1, dev_tools=[_FakeItem("probe", "acme")])
    hosts[0].script("install_dev_tools", _fail("exec format error"))
    result = await _actions(ctx).install_tools(InstallToolsOptions())
    assert not result.is_ok
    assert "h0" in result.msg
    assert "exec format error" in result.msg


@pytest.mark.asyncio
async def test_install_tools_dev_false_touches_nothing():
    mine = _FakeItem("probe", "acme")
    ctx, hosts = _fake_ctx(n=1, dev_tools=[mine])
    assert (await _actions(ctx).install_tools(InstallToolsOptions(dev=False))).is_ok
    assert hosts[0].calls == []
    assert mine.calls == []


@pytest.mark.asyncio
async def test_install_tools_toolchain_is_a_project_level_noop_by_design():
    # Toolchain artifacts are HOST-global (one toolchain, all owners), so the
    # orchestrator places them once; a project's actions own no part of that.
    # Pinned rather than left implicit: silently doing nothing must be the
    # DECLARED contract of this seam, not an oversight a reader has to guess at.
    mine = _FakeItem("probe", "acme")
    ctx, hosts = _fake_ctx(n=1, dev_tools=[mine])
    result = await _actions(ctx).install_tools(InstallToolsOptions(dev=False, toolchain=True))
    assert result.is_ok
    assert hosts[0].calls == []
    assert mine.calls == []


@pytest.mark.asyncio
async def test_install_tools_toolchain_true_does_not_swallow_the_dev_walk():
    # THE COMBINATION is the case the two single-flag tests cannot reach.
    # `install_tools(dev=True, toolchain=True)` is what a subclass calling
    # `super().install_tools(**caller_flags)` forwards, and what the host and
    # orchestrator verbs' shared signature invites. Kills an implementation
    # that spells the toolchain no-op as an early return on `toolchain` ahead
    # of the dev walk, which reports success having installed NOTHING -- and
    # which passes both the dev-only test above (toolchain=False never reaches
    # the return) and the toolchain-only one (dev=False, so there was nothing
    # to install either way).
    mine = _FakeItem("probe", "acme")
    ctx, hosts = _fake_ctx(n=1, dev_tools=[mine])
    result = await _actions(ctx).install_tools(InstallToolsOptions(dev=True, toolchain=True))
    assert result.is_ok
    assert hosts[0].calls == [("install_dev_tools", {"owner": "acme"})]


@pytest.mark.asyncio
async def test_uninstall_tools_removes_only_this_projects_dev_tools_on_every_host():
    # Kills: dropping the owner scope (a neighbour's tooling removed), touching
    # products (uninstall-tools is the dev-tool half of cleanup only), and
    # re-walking the tools here instead of dispatching the host verb.
    mine = _FakeItem("probe", "acme")
    theirs = _FakeItem("their-probe", "other")
    app = _FakeItem("app", "acme")
    ctx, hosts = _fake_ctx(n=2, products=[app], dev_tools=[mine, theirs])
    result = await _actions(ctx).uninstall_tools(UninstallToolsOptions())
    assert result.is_ok
    for h in hosts:
        assert h.calls == [("uninstall_dev_tools", {"owner": "acme"})]
    assert app.calls == mine.calls == theirs.calls == []


@pytest.mark.asyncio
async def test_uninstall_tools_is_best_effort_across_hosts_and_names_the_failing_one():
    ctx, hosts = _fake_ctx(n=2, dev_tools=[_FakeItem("probe", "acme")])
    hosts[0].script("uninstall_dev_tools", _fail("module is in use"))
    result = await _actions(ctx).uninstall_tools(UninstallToolsOptions())
    assert not result.is_ok
    assert "h0" in result.msg
    assert "module is in use" in result.msg
    assert hosts[1].calls == [("uninstall_dev_tools", {"owner": "acme"})]


@pytest.mark.asyncio
async def test_uninstall_tools_dev_false_touches_nothing():
    mine = _FakeItem("probe", "acme")
    ctx, hosts = _fake_ctx(n=1, dev_tools=[mine])
    result = await _actions(ctx).uninstall_tools(UninstallToolsOptions(dev=False, toolchain=True))
    assert result.is_ok
    assert hosts[0].calls == []
    assert mine.calls == []


# ── logs ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_logs_dispatches_owner_scoped_product_haul():
    ctx, hosts = _fake_ctx(n=2)
    result = await _actions(ctx).get_logs(GetLogsOptions())
    assert result.is_ok
    for h in hosts:
        assert h.calls == [("get_product_logs", {"owner": "acme"})]


@pytest.mark.asyncio
async def test_get_logs_product_false_gathers_nothing():
    # There is no debug half here on purpose (host debug logs belong to no
    # project), so product=False leaves this action with nothing to do.
    ctx, hosts = _fake_ctx(n=1)
    assert (await _actions(ctx).get_logs(GetLogsOptions(product_logs=False))).is_ok
    assert hosts[0].calls == []


def _log_dir(base, name, host_id, *, delivered, product="app"):
    """A host's log root, with *product*'s log dir populated or left empty.

    Built through :mod:`otto.layout` rather than by hand, so this double holds
    the SAME run tree the host verb writes: the check under test reads
    ``logs/<host>/<product>/product/``, and a double that kept the old shared
    ``product/`` dir would pass a check that looks nowhere near it.
    """
    root = base / name
    logs = layout.product_logs_dir(root, host_id, product)
    logs.mkdir(parents=True)
    if delivered:
        (logs / "app.log").write_text("hi", encoding="utf-8")
    return layout.host_logs_dir(root, host_id)


@pytest.mark.asyncio
async def test_get_logs_require_product_logs_fails_when_an_owning_host_retrieved_none(tmp_path):
    # Kills: parsing the requirement and never enforcing it — exit 0 having
    # promised logs nobody went looking for. BOTH hosts own products here, so
    # the requirement genuinely applies to both and the empty one is the fault.
    ctx = _FakeCtx(
        [
            _FakeHost(
                "h0",
                products=[_FakeItem("app", "acme")],
                log_dir=_log_dir(tmp_path, "full", "h0", delivered=True),
            ),
            _FakeHost(
                "h1",
                products=[_FakeItem("app", "acme")],
                log_dir=_log_dir(tmp_path, "empty", "h1", delivered=False),
            ),
        ]
    )
    result = await _actions(ctx).get_logs(GetLogsOptions(require_product_logs=True))
    assert not result.is_ok
    assert "h1" in result.msg
    assert "h0" not in result.msg  # the host that DID deliver is not accused


@pytest.mark.asyncio
async def test_get_logs_require_product_logs_only_asks_hosts_this_project_owns(tmp_path):
    # Kills: demanding a haul from EVERY fleet host. A project whose products live
    # on part of the fleet (firmware on the embedded target, say) can retrieve
    # everything it owns and still be failed — named after an innocent host it
    # never deploys to — which makes the flag unusable for that whole project class.
    mine = _log_dir(tmp_path, "mine", "h0", delivered=True)
    owner_host = _FakeHost("h0", products=[_FakeItem("app", "acme")], log_dir=mine)
    bare_host = _FakeHost(
        "h1",
        products=[_FakeItem("their-app", "other")],
        log_dir=_log_dir(tmp_path, "bare", "h1", delivered=False, product="their-app"),
    )
    actions = _actions(_FakeCtx([owner_host, bare_host]))
    assert (await actions.get_logs(GetLogsOptions(require_product_logs=True))).is_ok

    # …and the OWNING host delivering nothing is still a failure that names it,
    # so the narrowed walk cannot degrade into no walk at all.
    (mine / "app" / "product" / "app.log").unlink()
    result = await actions.get_logs(GetLogsOptions(require_product_logs=True))
    assert not result.is_ok
    assert "h0" in result.msg


@pytest.mark.asyncio
async def test_get_logs_require_product_logs_is_satisfied_by_a_haul(tmp_path):
    host = _FakeHost(
        "h0",
        products=[_FakeItem("app", "acme")],
        log_dir=_log_dir(tmp_path, "logs", "h0", delivered=True),
    )
    ctx = _FakeCtx([host])
    assert (await _actions(ctx).get_logs(GetLogsOptions(require_product_logs=True))).is_ok


@pytest.mark.asyncio
async def test_get_logs_require_product_logs_with_product_false_is_refused():
    # A requirement that cannot be met is refused, not ignored: the haul it
    # requires is the step being skipped.
    ctx, hosts = _fake_ctx(n=1)
    result = await _actions(ctx).get_logs(
        GetLogsOptions(product_logs=False, require_product_logs=True)
    )
    assert not result.is_ok
    assert "require_product_logs" in result.msg
    assert hosts[0].calls == []


@pytest.mark.asyncio
async def test_get_logs_requirement_is_not_checked_after_a_failed_haul(tmp_path):
    # The haul's own failure is what returns — not a derived "no logs" verdict
    # that hides why nothing arrived. The host owns a product, so the require
    # walk WOULD have reached it had the haul succeeded.
    host = _FakeHost(
        "h0",
        products=[_FakeItem("app", "acme")],
        log_dir=_log_dir(tmp_path, "logs", "h0", delivered=False),
    )
    host.script("get_product_logs", _fail("transfer refused"))
    result = await _actions(_FakeCtx([host])).get_logs(GetLogsOptions(require_product_logs=True))
    assert not result.is_ok
    assert "transfer refused" in result.msg


# ── status / owns_products / is_clean ────────────────────────────────────


@pytest.mark.asyncio
async def test_status_tristate():
    # installed=2/2 products → INSTALLED; 1/2 → PARTIAL; 0/2 → UNINSTALLED.
    # Kills: deriving state from host-level is_installed booleans, which
    # cannot see a half-installed host (False == clean == half — the exact
    # ambiguity the tri-state exists to resolve).
    for installed_flags, expected in [
        ([True, True], InstallState.INSTALLED),
        ([True, False], InstallState.PARTIAL),
        ([False, False], InstallState.UNINSTALLED),
    ]:
        ctx, _ = _ctx_with_products("acme", installed_flags)
        state = await _actions(ctx).status(StatusOptions())
        assert state is expected, installed_flags


@pytest.mark.asyncio
async def test_status_is_partial_across_hosts_not_only_within_one():
    # One fully-installed host and one bare host is PARTIAL — a per-host
    # is_installed() reduction would call this INSTALLED-somewhere or clean.
    a = _FakeHost("h0", products=[_FakeItem("p", "acme", installed=True)])
    b = _FakeHost("h1", products=[_FakeItem("p", "acme", installed=False)])
    state = await _actions(_FakeCtx([a, b])).status(StatusOptions())
    assert state is InstallState.PARTIAL


@pytest.mark.asyncio
async def test_status_ignores_another_projects_products():
    # Kills: counting the whole fleet's products — another project's half-install
    # would drag this project to PARTIAL and its full install would fake ours.
    ctx, _ = _ctx_with_products("acme", [True, True], other_flags=[False, False])
    assert await _actions(ctx).status(StatusOptions()) is InstallState.INSTALLED


@pytest.mark.asyncio
async def test_status_with_no_owned_products_is_uninstalled():
    # Mirrors Host.is_installed's empty-products rule: nothing that could be
    # installed is not vacuously "installed".
    ctx, _ = _ctx_with_products("acme", [], other_flags=[True])
    assert await _actions(ctx).status(StatusOptions()) is InstallState.UNINSTALLED


@pytest.mark.asyncio
async def test_is_uninstalled_is_false_at_partial_not_only_at_installed():
    # THE BOUNDARY, and the reason this is not spelled `not is_installed()`: a
    # half-installed project is neither installed nor uninstalled, and a boolean
    # that answered True here would let a converge skip the teardown over
    # remnants still on the fleet.
    for flags, expected in [
        ([True, True], False),
        ([True, False], False),
        ([False, False], True),
    ]:
        ctx, _ = _ctx_with_products("acme", flags)
        assert await _actions(ctx).is_uninstalled() is expected, flags


@pytest.mark.asyncio
async def test_is_uninstalled_reads_status_rather_than_counting_again():
    # ONE AUTHORITY. A project whose install state comes from something otto
    # cannot see overrides status() and nothing else; a boolean built from its
    # own product walk would ignore that override entirely and answer for a
    # fleet the project has already said not to read.
    class _Opinionated(ProjectActions):
        async def status(self, opts):
            return InstallState.UNINSTALLED

    ctx, _ = _ctx_with_products("acme", [True, True])
    assert await _actions(ctx, cls=_Opinionated).is_uninstalled() is True


@pytest.mark.asyncio
async def test_is_uninstalled_hands_a_project_override_an_instance_of_its_own_class():
    """The probe honours a project's ``status``, with the project's own options class.

    The same seam as :meth:`cleanup`'s product half, and the same failure it
    had: ``self.status(StatusOptions())`` resolves through the MRO to the
    project's body, so handing over otto's instance raised ``AttributeError`` on
    the first field the project declared. The instance is rebuilt as the
    registered body's class now, and the project's own field takes its default --
    there is no ``--full`` equivalent for it to inherit, because
    ``is_uninstalled`` holds a bare ``StatusOptions``.

    Kills: handing over the base instance (``AttributeError`` on ``deep``).
    """
    from typing import Annotated

    import typer

    from otto import options
    from otto.cli.run import instruction

    seen = []

    @options
    class DeepStatus(StatusOptions):
        deep: Annotated[bool, typer.Option(help="Probe the device, not the file.")] = True

    with registering_project("prober"):

        @register_project_actions
        class Prober(ProjectActions):
            @instruction(options=DeepStatus)
            async def status(self, opts: DeepStatus):
                seen.append((type(opts).__name__, opts.deep))
                return InstallState.UNINSTALLED

    ctx, _ = _ctx_with_products("acme", [True, True])
    assert await _actions(ctx, cls=Prober).is_uninstalled() is True
    assert seen == [("DeepStatus", True)]


@pytest.mark.asyncio
async def test_is_uninstalled_refuses_a_status_override_with_a_required_field():
    """No default, nothing to build it from, so the probe refuses by name.

    ``is_uninstalled`` takes no arguments at all, so a required field on the
    project's ``status`` class has no possible source. Such a project overrides
    ``is_uninstalled`` itself -- which the message says.
    """
    from typing import Annotated

    import typer

    from otto import options
    from otto.cli.run import instruction
    from otto.instruction_catalog import ProjectInstructionError

    ran = []

    @options(kw_only=True)
    class DeepStatus(StatusOptions):
        deep: Annotated[bool, typer.Option(help="Probe the device, not the file.")]

    with registering_project("prober"):

        @register_project_actions
        class Prober(ProjectActions):
            @instruction(options=DeepStatus)
            async def status(self, opts: DeepStatus):
                ran.append(opts.deep)
                return InstallState.UNINSTALLED

    ctx, _ = _ctx_with_products("acme", [True, True])
    with pytest.raises(ProjectInstructionError) as caught:
        await _actions(ctx, cls=Prober).is_uninstalled()

    message = str(caught.value)
    assert "deep" in message
    assert "DeepStatus" in message
    assert "is_uninstalled" in message
    assert ran == []


def test_no_is_installed_boolean_on_project_actions():
    # DELIBERATE ASYMMETRY, and this is the note to whoever comes to "fix" it.
    # A host carries the is_installed/is_uninstalled pair because its answer is
    # per product; a project's is an aggregate over the fleet, and an aggregate is
    # where PARTIAL appears -- which False would bury alongside UNINSTALLED,
    # the exact ambiguity the tri-state status() exists to resolve.
    assert not hasattr(ProjectActions, "is_installed")


def test_owns_products_sees_only_this_projects_products():
    ctx, _ = _ctx_with_products("acme", [False], other_flags=[True])
    assert _actions(ctx).owns_products is True
    assert _actions(ctx, OTHER_REPO).owns_products is True
    assert _actions(ctx, fake_project("docs")).owns_products is False


def test_owns_products_is_false_for_an_empty_fleet():
    ctx, _ = _fake_ctx(n=0)
    assert _actions(ctx).owns_products is False


@pytest.mark.asyncio
async def test_is_clean_is_false_while_an_owned_product_is_installed():
    ctx, _ = _ctx_with_products("acme", [False, True])
    assert await _actions(ctx).is_clean() is False


@pytest.mark.asyncio
async def test_is_clean_is_false_while_an_owned_dev_tool_is_installed():
    # Kills: an is_clean that only asks about products — a project's probe left on
    # the board is exactly what cleanup() removes and is_clean() must see.
    tool = _FakeItem("probe", "acme", installed=True)
    ctx, _ = _fake_ctx(n=1, dev_tools=[tool])
    assert await _actions(ctx).is_clean() is False


@pytest.mark.asyncio
async def test_is_clean_ignores_another_projects_leftovers():
    host = _FakeHost(
        "h0",
        products=[_FakeItem("p", "other", installed=True)],
        dev_tools=[_FakeItem("probe", "other", installed=True)],
    )
    assert await _actions(_FakeCtx([host])).is_clean() is True


@pytest.mark.asyncio
async def test_is_clean_is_true_when_owned_products_and_tools_are_gone():
    host = _FakeHost(
        "h0",
        products=[_FakeItem("p", "acme", installed=False)],
        dev_tools=[_FakeItem("probe", "acme", installed=False)],
    )
    assert await _actions(_FakeCtx([host])).is_clean() is True


# ── coverage data: cleanup removes it, is_clean asks about it (#777) ─────────


class _CovItem(_FakeItem):
    """An instrumented product with a host ``cov_dir``: what the coverage sweep may touch."""

    kind = "shell"
    cov_dir_root_owned = False

    def __init__(self, name, owner, **kwargs):
        super().__init__(name, owner, **kwargs)
        self.cov_dir = f"/var/cov/{name}"

    def instrumented(self):
        return True


class _SweepingHost(_FakeHost):
    """A host double whose coverage verb is the REAL host method, over its own products.

    Borrowed, not reimplemented (the ``for_project`` idiom of ``_FakeCtx``): the
    owner filter and the eligibility predicate are the host's, so this test
    pins the whole path from the project action to ``remove_coverage``.
    """

    remove_coverage_dirs = BaseHost.remove_coverage_dirs
    _owned_products = BaseHost._owned_products


@pytest.mark.asyncio
async def test_cleanup_of_project_a_leaves_project_bs_counters(monkeypatch):
    swept = []

    async def _spy(host, products):
        swept.append((host.id, [p.name for p in products]))
        return Result(status=Status.Success)

    monkeypatch.setattr("otto.host.cov_sweep.remove_coverage", _spy)
    host = _SweepingHost("h0", products=[_CovItem("a1", "acme"), _CovItem("b1", "other")])
    assert (await _actions(_FakeCtx([host])).cleanup(CleanupOptions())).is_ok
    assert swept == [("h0", ["a1"])]


@pytest.mark.asyncio
async def test_cleanup_sweeps_after_uninstall_and_before_dev_tools():
    ctx, hosts = _fake_ctx(n=1, products=[_CovItem("app", "acme")])
    await _actions(ctx).cleanup(CleanupOptions())
    verbs = [verb for verb, _ in hosts[0].calls]
    assert verbs == [
        "uninstall",
        "remove_coverage_dirs",
        "uninstall_dev_tools",
        "remove_staged_files",
    ]


@pytest.mark.asyncio
async def test_cleanup_removes_staged_files_owner_scoped_after_the_dev_tools():
    ctx, hosts = _fake_ctx(n=1, products=[_CovItem("app", "acme")])
    await _actions(ctx).cleanup(CleanupOptions())
    assert ("remove_staged_files", {"owner": "acme"}) in hosts[0].calls


@pytest.mark.asyncio
async def test_cleanup_reports_a_failed_staged_removal_and_still_runs_the_staging_step(
    staging_removals,
):
    ctx, hosts = _fake_ctx(n=1, products=[_CovItem("app", "acme")])
    failed = Result(status=Status.Error, msg="h0: cleanup left staged files: /x/a.bin: busy")
    hosts[0].script("remove_staged_files", failed)
    result = await _actions(ctx).cleanup(CleanupOptions())
    assert result.status is Status.Error
    assert "cleanup left staged files: /x/a.bin: busy" in result.msg
    assert staging_removals.seen == [("h0", "acme")]


@pytest.mark.asyncio
async def test_cleanup_passes_over_a_stopped_container_s_staged_files(caplog):
    ctx, stopped, _, _ = _stopped_container_ctx()
    with caplog.at_level(logging.INFO):
        assert (await _actions(ctx).cleanup(CleanupOptions())).is_ok
    assert stopped.calls == []
    assert any("staged files to remove" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_is_clean_is_false_while_a_staged_file_remains():
    ctx, hosts = _fake_ctx(n=1, products=[_CovItem("app", "acme")])
    hosts[0].script("staged_files_absent", False)
    assert await _actions(ctx).is_clean() is False
    assert ("staged_files_absent", {"owner": "acme"}) in hosts[0].calls


@pytest.mark.asyncio
async def test_is_clean_does_not_ask_a_stopped_container_about_staged_files():
    ctx, stopped, _, _ = _stopped_container_ctx()
    assert await _actions(ctx).is_clean() is True
    assert stopped.calls == []


@pytest.mark.asyncio
async def test_is_clean_refuses_under_a_dry_run_on_the_staged_question():
    from otto.result import CommandNotRunError

    ctx, hosts = _fake_ctx(n=1, products=[_CovItem("app", "acme")])
    hosts[0].script(
        "staged_files_absent", CommandNotRunError("h0.staged_files_absent()", host="h0")
    )
    with pytest.raises(CommandNotRunError):
        await _actions(ctx).is_clean()


@pytest.mark.asyncio
async def test_cleanup_passes_over_a_stopped_container_s_coverage(caplog):
    ctx, stopped, _, _ = _stopped_container_ctx()
    with caplog.at_level(logging.INFO):
        assert (await _actions(ctx).cleanup(CleanupOptions())).is_ok
    assert stopped.calls == []
    assert any("coverage data to remove" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_cleanup_under_dry_run_declines_the_sweep_without_a_reprobe():
    ctx, hosts = _fake_ctx(n=1, products=[_CovItem("app", "acme")])
    hosts[0].script("remove_coverage_dirs", Result(status=Status.NotRun))
    result = await _actions(ctx).cleanup(CleanupOptions())
    assert result.status is Status.NotRun, result
    assert "coverage_dirs_clean" not in [verb for verb, _ in hosts[0].calls]


@pytest.mark.asyncio
async def test_is_clean_is_false_while_counters_or_empty_dirs_remain():
    ctx, hosts = _fake_ctx(n=1, products=[_CovItem("app", "acme")])
    hosts[0].script("coverage_dirs_clean", False)
    assert await _actions(ctx).is_clean() is False
    assert ("coverage_dirs_clean", {"owner": "acme"}) in hosts[0].calls


@pytest.mark.asyncio
async def test_is_clean_is_true_when_only_user_files_remain():
    # The host answers "clean" for a cov_dir that holds only non-coverage files
    # (otto.host.cov_sweep); the project question takes that answer as is.
    ctx, hosts = _fake_ctx(n=1, products=[_CovItem("app", "acme")])
    assert await _actions(ctx).is_clean() is True
    assert ("coverage_dirs_clean", {"owner": "acme"}) in hosts[0].calls


@pytest.mark.asyncio
async def test_is_clean_refuses_under_a_dry_run():
    from otto.result import CommandNotRunError

    ctx, hosts = _fake_ctx(n=1, products=[_CovItem("app", "acme")])
    hosts[0].script(
        "coverage_dirs_clean", CommandNotRunError("h0.coverage_dirs_clean()", host="h0")
    )
    with pytest.raises(CommandNotRunError):
        await _actions(ctx).is_clean()


# ── cleanup during a coverage collection warns, once (#777) ─────────────────

_CLEANUP_WARNING = (
    "cleanup removed coverage counters during a coverage run, discarding those collected "
    'so far; mark coverage suites ensure("uninstalled") to keep them'
)


def _cleanup_warnings(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == _CLEANUP_WARNING]


def _collecting_ctx(*hosts):
    ctx = _FakeCtx(hosts or [_FakeHost("h0", products=[_CovItem("app", "acme")])])
    ctx.collecting_coverage = True
    return ctx


@pytest.mark.asyncio
async def test_cleanup_warns_once_per_invocation_while_collecting(caplog):
    ctx = _collecting_ctx()
    actions = _actions(ctx)
    with caplog.at_level(logging.WARNING):
        await actions.cleanup(CleanupOptions())
        await actions.cleanup(CleanupOptions())
    [record] = _cleanup_warnings(caplog)
    assert record.levelno == logging.WARNING
    assert ctx.policy.coverage.warned is True


@pytest.mark.asyncio
async def test_plain_cleanup_on_a_coverage_lab_does_not_warn(caplog):
    ctx = _FakeCtx([_FakeHost("h0", products=[_CovItem("app", "acme")])])
    with caplog.at_level(logging.WARNING):
        await _actions(ctx).cleanup(CleanupOptions())
    assert _cleanup_warnings(caplog) == []
    assert ctx.policy.coverage.warned is False


@pytest.mark.asyncio
async def test_reading_ctx_cov_does_not_arm_the_warning(caplog):
    ctx = _FakeCtx([_FakeHost("h0", products=[_CovItem("app", "acme")])])
    ctx.cov_decision = True
    assert ctx.cov is True  # an instruction asked; no collection is scheduled
    with caplog.at_level(logging.WARNING):
        await _actions(ctx).cleanup(CleanupOptions())
    assert _cleanup_warnings(caplog) == []


@pytest.mark.asyncio
async def test_a_dry_run_cleanup_does_not_warn_or_claim_the_latch(caplog):
    ctx = _collecting_ctx()
    ctx.hosts[0].script("remove_coverage_dirs", Result(status=Status.NotRun))
    with caplog.at_level(logging.WARNING):
        await _actions(ctx).cleanup(CleanupOptions())
        assert _cleanup_warnings(caplog) == []
        assert ctx.policy.coverage.warned is False
        ctx.hosts[0].script("remove_coverage_dirs", Result(status=Status.Success))
        await _actions(ctx).cleanup(CleanupOptions())
    assert len(_cleanup_warnings(caplog)) == 1


class _ScannedCovItem(_CovItem):
    """A :class:`_CovItem` whose verdict is the scan of a real artifact."""

    def __init__(self, name, owner, artifact):
        super().__init__(name, owner)
        self.artifact = artifact

    def instrumented(self):
        from otto.host.product import scan_for_instrumentation

        return scan_for_instrumentation(self.artifact)


def _counting_scans(monkeypatch) -> list:
    """Every path ``_scan_file`` opens, in order."""
    import otto.host.product as product_mod

    opened: list = []
    real = product_mod._scan_file
    monkeypatch.setattr(product_mod, "_scan_file", lambda p: opened.append(p) or real(p))
    return opened


def _sweeping_fleet(artifact):
    return _collecting_ctx(
        *(_FakeHost(f"h{i}", products=[_ScannedCovItem("app", "acme", artifact)]) for i in range(3))
    )


@pytest.mark.asyncio
async def test_the_cleanup_sweep_reads_an_artifact_three_hosts_share_once(
    monkeypatch, tmp_path, caplog
):
    # Uninstrumented, so the warning's walk asks every host (a yes ends it early).
    artifact = tmp_path / "app.bin"
    artifact.write_bytes(b"\x7fELF plain build")
    opened = _counting_scans(monkeypatch)
    with caplog.at_level(logging.WARNING):
        await _actions(_sweeping_fleet(artifact)).cleanup(CleanupOptions())
    assert _cleanup_warnings(caplog) == []
    assert opened == [artifact]


@pytest.mark.asyncio
async def test_a_later_cleanup_sweep_sees_a_rebuilt_artifact(monkeypatch, tmp_path, caplog):
    artifact = tmp_path / "app.bin"
    artifact.write_bytes(b"\x7fELF plain build")
    opened = _counting_scans(monkeypatch)
    with caplog.at_level(logging.WARNING):
        await _actions(_sweeping_fleet(artifact)).cleanup(CleanupOptions())
        assert _cleanup_warnings(caplog) == []
        artifact.write_bytes(b"\x7fELF __gcov_init\0")
        await _actions(_sweeping_fleet(artifact)).cleanup(CleanupOptions())
    assert len(_cleanup_warnings(caplog)) == 1
    assert opened == [artifact, artifact]


class _SwitchableContainer(_FakeHost):
    """A container whose stack is down until a test starts it."""

    running = False

    async def is_running(self):
        return self.running


@pytest.mark.asyncio
async def test_a_cleanup_that_passes_over_stopped_containers_does_not_warn_or_claim_the_latch(
    caplog,
):
    container = _SwitchableContainer("h0.stack.app", products=[_CovItem("app", "acme")])
    ctx = _collecting_ctx(container)
    with caplog.at_level(logging.WARNING):
        await _actions(ctx).cleanup(CleanupOptions())
        assert _cleanup_warnings(caplog) == []
        assert ctx.policy.coverage.warned is False
        container.running = True
        await _actions(ctx).cleanup(CleanupOptions())
    assert len(_cleanup_warnings(caplog)) == 1


class _UnknownBuild(_CovItem):
    """An instrumented-or-not-unknown product: never swept, so never a reason to warn."""

    def instrumented(self):
        return None


@pytest.mark.asyncio
async def test_a_cleanup_with_no_eligible_product_does_not_warn_or_claim_the_latch(caplog):
    host = _FakeHost("h0", products=[_UnknownBuild("app", "acme"), _CovItem("lib", "other")])
    ctx = _collecting_ctx(host)
    with caplog.at_level(logging.WARNING):
        await _actions(ctx).cleanup(CleanupOptions())
        assert _cleanup_warnings(caplog) == []
        assert ctx.policy.coverage.warned is False
        host.products.append(_CovItem("tool", "acme"))
        await _actions(ctx).cleanup(CleanupOptions())
    assert len(_cleanup_warnings(caplog)) == 1


@pytest.mark.asyncio
async def test_a_crashed_sweep_still_warns(caplog):
    ctx = _collecting_ctx()
    ctx.hosts[0].script("remove_coverage_dirs", ConnectionResetError("peer reset"))
    with caplog.at_level(logging.WARNING):
        result = await _actions(ctx).cleanup(CleanupOptions())
    assert not result.is_ok
    assert len(_cleanup_warnings(caplog)) == 1


class _CleaningHost(_FakeHost):
    """A host double whose ``cleanup`` is the REAL host verb, over the recorded steps."""

    cleanup = BaseHost.cleanup
    _remove_coverage_dirs_warned = BaseHost._remove_coverage_dirs_warned

    async def remove_toolchain_tools(self):
        return Result(status=Status.Success)


async def _clean_through(entry, ctx, host):
    """Run one cleanup through *entry*: the project action, or the host verb under ctx's policy."""
    if entry == "project":
        await _actions(ctx).cleanup(CleanupOptions())
        return
    binding = install_policy(ctx.policy)
    try:
        with contextlib.suppress(ConnectionResetError):
            await host.cleanup()
    finally:
        reset_binding(binding)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["project", "host"])
@pytest.mark.parametrize(
    ("swept", "warnings"),
    [
        pytest.param(Result(status=Status.Success), 1, id="swept"),
        pytest.param(Result(status=Status.NotRun), 0, id="dry-run"),
        pytest.param(Result(status=Status.Skipped), 0, id="passed-over"),
        pytest.param(ConnectionResetError("peer reset"), 1, id="crashed"),
    ],
)
async def test_both_cleanup_entry_points_decide_the_warning_alike(entry, swept, warnings, caplog):
    """``ProjectActions.cleanup`` and ``Host.cleanup`` share one warning decision.

    The same host, product and sweep outcome, twice in one invocation, through
    either entry point: the same number of warnings (the latch holds it to one).
    """
    host = _CleaningHost("h0", products=[_CovItem("app", "acme")])
    host.script("remove_coverage_dirs", swept)
    ctx = _collecting_ctx(host)
    with caplog.at_level(logging.WARNING):
        await _clean_through(entry, ctx, host)
        await _clean_through(entry, ctx, host)
    assert len(_cleanup_warnings(caplog)) == warnings


# ── registration ─────────────────────────────────────────────────────────


def test_register_project_actions_requires_init_import_context():
    # Kills: allowing ad-hoc registration with no attribution — the class
    # would be unkeyable and shadow every project.
    with pytest.raises(ValueError, match="init module"):
        register_project_actions(ProjectActions)


def test_register_twice_from_same_project_fails_loud():
    with registering_project("acme"):
        register_project_actions(ProjectActions)
        with pytest.raises(ValueError, match="acme"):
            register_project_actions(ProjectActions)


def test_two_projects_each_registering_is_the_intended_composition():
    class Mine(ProjectActions):
        pass

    class Theirs(ProjectActions):
        pass

    with registering_project("acme"):
        register_project_actions(Mine)
    with registering_project("other"):
        register_project_actions(Theirs)
    assert PROJECT_ACTIONS.get("acme").cls is Mine
    assert PROJECT_ACTIONS.get("other").cls is Theirs


def test_register_project_actions_returns_the_class_so_it_decorates():
    class Custom(ProjectActions):
        pass

    with registering_project("acme"):
        assert register_project_actions(Custom) is Custom


def test_registration_survives_a_repeat_run():
    # Twin of test_register_twice_from_same_project_fails_loud, and the reason
    # this file needs no isolation fixture of its own: if the root conftest's
    # _isolate_registries did not reach PROJECT_ACTIONS, the entry left by the
    # test above would make THIS registration the loud duplicate.
    with registering_project("acme"):
        register_project_actions(ProjectActions)
    assert PROJECT_ACTIONS.get("acme").cls is ProjectActions


def test_actions_for_prefers_registered_class_else_default():
    class Custom(ProjectActions):
        pass

    with registering_project("acme"):
        register_project_actions(Custom)
    ctx, _ = _fake_ctx(n=0)
    assert type(actions_for(project=PROJECT, ctx=ctx)) is Custom
    assert type(actions_for(project=fake_project("unregistered"), ctx=ctx)) is ProjectActions


def test_actions_for_hands_the_instance_a_view_bound_to_its_own_project():
    """THE ONE LINE that scopes a project's whole lifecycle (spec §7).

    Not ``actions.ctx is ctx`` any more, and the difference is the feature: an
    instance handed the plain context walks the union and stamps no owner —
    which, at the host layer, means *every* project's products. Nothing else in
    this file can catch that, because every test above builds its actions
    through the same view ``actions_for`` does.
    """
    ctx, _ = _fake_ctx(n=0)
    actions = actions_for(project=PROJECT, ctx=ctx)
    assert actions.project is PROJECT
    assert isinstance(actions.ctx, ProjectContextView)
    assert actions.ctx._project_name == PROJECT.name
    assert actions.ctx.hosts is ctx.hosts  # the SAME context underneath, not a copy


def test_hand_building_actions_around_a_plain_context_refuses():
    """The constructor's side door is shut, because the same spelled code turned destructive.

    ``ProjectActions(project, ctx)`` was legal AND owner-safe before the scope
    moved onto the view: the bodies passed ``owner=project.name`` themselves. Now
    they do not, so a hand-built instance over a plain context would walk the
    ambient union with ``owner=None`` — which the host layer reads as every
    owner's products, making its ``cleanup()`` a silent teardown of the
    neighbours. A docstring cannot be the only thing standing in front of that.
    """
    ctx = OttoContext(lab=Lab(name="t"))

    with pytest.raises(TypeError) as excinfo:
        ProjectActions(project=PROJECT, ctx=ctx)
    message = str(excinfo.value)
    assert "actions_for" in message  # the constructor to use instead
    assert "acme" in message
    assert "owner=None" in message  # WHY it is refused, not just that it is
    # The remedy names the real API, so following it works.
    assert "actions_for(project=project, ctx=ctx)" in message
    assert "ctx.for_project(name=project.name)" in message
    assert "for_repo" not in message

    # The two constructions that ARE the seam are untouched: the real context's
    # own view, and a double that borrows `for_project` to build one.
    assert isinstance(actions_for(project=PROJECT, ctx=ctx).ctx, ProjectContextView)
    fake, _ = _fake_ctx(n=0)
    assert isinstance(actions_for(project=PROJECT, ctx=fake).ctx, ProjectContextView)


# ── state vocabulary ─────────────────────────────────────────────────────


def test_a_cleanliness_row_is_unknown_exactly_when_it_carries_an_error():
    # THE INVARIANT `_verdict` LEANS ON. It raises the first UNKNOWN row's own
    # error with no arm for "unreadable, and yet nothing to raise" -- because
    # that shape cannot be built. The mirror half matters just as much: an
    # error on a row that DID answer is a measurement contradicting itself.
    for state, error in [
        (Cleanliness.UNKNOWN, None),
        (Cleanliness.CLEAN, RuntimeError("h9 never answered")),
        (Cleanliness.DIRTY, RuntimeError("h9 never answered")),
    ]:
        with pytest.raises(ValueError, match="UNKNOWN"):
            CleanlinessItem(kind=CleanlinessKind.PROJECT, name="acme", state=state, error=error)


def test_the_cleanliness_aggregate_keeps_a_dirty_row_over_an_unreadable_one():
    # An answer in hand is never discarded for a scan that fell short: once
    # something has been SEEN, the lab needs cleaning, and the host nobody
    # reached cannot make it clean again.
    dirty = CleanlinessItem(kind=CleanlinessKind.TUNNEL, name="h0-h1", state=Cleanliness.DIRTY)
    unknown = CleanlinessItem(
        kind=CleanlinessKind.TOOLCHAIN,
        name="h9",
        state=Cleanliness.UNKNOWN,
        error=RuntimeError("h9 never answered"),
    )
    assert CleanlinessReport([unknown, dirty]).overall is Cleanliness.DIRTY
    assert CleanlinessReport([dirty, unknown]).overall is Cleanliness.DIRTY
    assert CleanlinessReport([unknown]).overall is Cleanliness.UNKNOWN
    # A lab with nothing that could be left over has nothing left over.
    assert CleanlinessReport().overall is Cleanliness.CLEAN


@pytest.mark.asyncio
async def test_out_of_date_names_each_owned_product_that_is_not_current():
    stale = _FakeItem("app", "acme", installed=True, current=False)
    fresh = _FakeItem("db", "acme", installed=True)
    other = _FakeItem("web", "other", installed=True, current=False)
    host = _FakeHost("h0", products=[stale, fresh, other])
    assert await _actions(_FakeCtx([host])).out_of_date() == ["h0/app"]
    # Currency only: presence is status's question, never asked again here.
    assert stale.calls == [("is_current", "h0")]
    assert other.calls == []


@pytest.mark.asyncio
async def test_status_counts_an_installed_product_that_is_not_current_as_installed():
    # An out-of-date product never makes a project PARTIAL.
    ctx, _ = _ctx_with_products("acme", [True])
    ctx.hosts[0].products[0].current = False
    assert await _actions(ctx).status(StatusOptions()) is InstallState.INSTALLED


@pytest.mark.asyncio
async def test_is_clean_sees_an_installed_product_that_is_not_current():
    # Presence alone decides cleanliness: an installed product that is not
    # current is still there to remove, and currency is never asked.
    product = _FakeItem("app", "acme", installed=True, current=False)
    ctx = _FakeCtx([_FakeHost("h0", products=[product])])
    assert not await _actions(ctx).is_clean()
    assert ("is_current", "h0") not in product.calls


def test_project_status_defaults_to_an_empty_per_project_map():
    status = ProjectStatus(overall=InstallState.UNINSTALLED)
    assert status.projects == {}
    assert status.out_of_date == {}
    assert ProjectStatus(
        overall=InstallState.PARTIAL, projects={"acme": InstallState.PARTIAL}
    ).projects


# ── project-instruction body registration ───────────────────────────────


class TestBodyRegistration:
    """Otto's six are declared when the module loads; registering a subclass adds its bodies."""

    def test_the_base_class_registered_all_six(self) -> None:
        from otto.instruction_catalog import PROJECT_INSTRUCTIONS

        names = {"install", "uninstall", "cleanup", "get-logs", "install-tools", "status"}
        assert names <= set(PROJECT_INSTRUCTIONS.names())
        for name in names:
            body = PROJECT_INSTRUCTIONS.get(name).body_for(ProjectActions)
            assert body is not None
            assert body.project is None

    def test_a_fresh_process_declares_the_six_at_import(self) -> None:
        """Pins ``declare()`` at import: importing the module is all the six need.

        A fresh subprocess import is how production meets the tables -- nothing
        else in this process has touched them -- so it is the one witness that
        the import alone declares otto's six, with no other call.

        A subprocess rather than ``importlib.reload``: reloading this module
        in-process rebinds its ``ProjectActions`` to a NEW class object that
        ``otto.project``'s own re-export (bound once, at package-import time)
        would never see again, splitting the class's identity for the rest of
        the test session. A fresh interpreter has no such history to corrupt.
        """
        import subprocess
        import sys

        script = (
            "import otto.project.actions as mod\n"
            "from otto.instruction_catalog import PROJECT_INSTRUCTIONS\n"
            "names = ['install', 'uninstall', 'cleanup', 'get-logs', 'install-tools', 'status']\n"
            "ok = all(\n"
            "    (b := PROJECT_INSTRUCTIONS.get(n).body_for(mod.ProjectActions)) is not None\n"
            "    and b.owner_class is mod.ProjectActions\n"
            "    and b.project is None\n"
            "    for n in names\n"
            ")\n"
            "print('OK' if ok else 'FAIL')\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        assert result.stdout.strip() == "OK", result.stderr

    def test_a_registered_subclass_adds_its_override_and_its_new_instruction(self) -> None:
        from typing import Annotated

        import typer

        from otto import options
        from otto.cli.run import instruction
        from otto.instruction_catalog import PROJECT_INSTRUCTIONS
        from otto.project import InstallOptions
        from otto.registry import registering_project

        @options
        class WidgetInstall(InstallOptions):
            variant: Annotated[str, typer.Option(help="v")] = "field"

        @options
        class DeployOpts:
            dry: Annotated[bool, typer.Option(help="d")] = False

        with registering_project("widget"):

            @register_project_actions
            class Widget(ProjectActions):
                @instruction(options=WidgetInstall)
                async def install(self, opts: WidgetInstall):
                    return await super().install(opts)

                @instruction(options=DeployOpts, walk="reverse")
                async def deploy(self, opts: DeployOpts):
                    return Result(status=Status.Success)

        install = PROJECT_INSTRUCTIONS.get("install")
        assert install.body_for(Widget).options_cls is WidgetInstall
        assert install.body_for(Widget).project == "widget"
        deploy = PROJECT_INSTRUCTIONS.get("deploy")
        assert deploy.spec.walk == "reverse"
        assert deploy.spec.declared_by == "widget"

    def test_an_override_with_foreign_options_is_refused_at_registration(self) -> None:
        from typing import Annotated

        import typer

        from otto import options
        from otto.cli.run import instruction
        from otto.instruction_catalog import ProjectInstructionError
        from otto.registry import registering_project

        @options
        class Foreign:
            ensure: Annotated[bool, typer.Option(help="e")] = False

        with (
            registering_project("widget"),
            pytest.raises(ProjectInstructionError, match="InstallOptions"),
        ):

            @register_project_actions
            class Widget(ProjectActions):
                @instruction(options=Foreign)
                async def install(self, opts: Foreign):
                    return Result(status=Status.Success)

    def test_two_methods_on_one_class_claiming_one_name_are_refused(self) -> None:
        """A class holds ONE body per name, so the second declaration cannot be silent.

        The idempotence check that lets this module be re-imported also made a
        duplicate invisible: the second marked method matched the name already
        registered for the class and was skipped, so a typo'd
        ``@instruction("deploy")`` on a second method simply never ran. The
        refusal names the class, the name and BOTH methods, because "declared
        twice" without the second site is a grep the reader has to run.
        """
        from typing import Annotated

        import typer

        from otto import options
        from otto.cli.run import instruction
        from otto.instruction_catalog import ProjectInstructionError
        from otto.registry import registering_project

        @options
        class DeployOpts:
            dry: Annotated[bool, typer.Option(help="d")] = False

        with (
            registering_project("widget"),
            pytest.raises(ProjectInstructionError, match=r"'deploy' twice") as caught,
        ):

            @register_project_actions
            class Widget(ProjectActions):
                @instruction("deploy", options=DeployOpts, walk="forward")
                async def deploy(self, opts: DeployOpts):
                    return Result(status=Status.Success)

                @instruction("deploy", options=DeployOpts, walk="forward")
                async def deploy_again(self, opts: DeployOpts):
                    return Result(status=Status.Success)

        message = str(caught.value)
        assert "Widget" in message
        assert "deploy()" in message
        assert "deploy_again()" in message

    def test_a_duplicate_is_refused_before_anything_is_registered(self) -> None:
        """The scan is a pass of its own, so a refused class leaves no half-published name."""
        from typing import Annotated

        import typer

        from otto import options
        from otto.cli.run import instruction
        from otto.instruction_catalog import PROJECT_INSTRUCTIONS, ProjectInstructionError
        from otto.registry import registering_project

        @options
        class DeployOpts:
            dry: Annotated[bool, typer.Option(help="d")] = False

        with registering_project("widget"), pytest.raises(ProjectInstructionError):

            @register_project_actions
            class Widget(ProjectActions):
                @instruction("deploy", options=DeployOpts, walk="forward")
                async def deploy(self, opts: DeployOpts):
                    return Result(status=Status.Success)

                @instruction("deploy", options=DeployOpts, walk="forward")
                async def deploy_again(self, opts: DeployOpts):
                    return Result(status=Status.Success)

        assert "deploy" not in set(PROJECT_INSTRUCTIONS.names())


# ── a container that is not running (#676) ────────────────────────────────────


class _StoppedContainer(_FakeHost):
    """A container host whose stack is down: it answers `is_running` False."""

    async def is_running(self):
        return False


def _stopped_container_ctx():
    product = _FakeItem("app", PROJECT.name, installed=True)
    tool = _FakeItem("probe", PROJECT.name, installed=True)
    stopped = _StoppedContainer("h0.stack.app", products=[product], dev_tools=[tool])
    return _FakeCtx([stopped]), stopped, product, tool


@pytest.mark.asyncio
async def test_status_counts_a_stopped_container_s_products_as_not_installed():
    """Before #676 a product on a stopped stack read as installed: the container was
    never asked. Asking a stopped one would raise, so its products are not installed."""
    ctx, _, product, _ = _stopped_container_ctx()
    state = await _actions(ctx).status(StatusOptions())
    assert state is InstallState.UNINSTALLED
    assert product.calls == []


class _UnreachableParent(_FakeHost):
    """A container host whose parent cannot be asked: `is_running` raises, and counts."""

    probes = 0

    async def is_running(self):
        type(self).probes += 1
        raise ConnectionError("parent unreachable")


@pytest.mark.asyncio
async def test_out_of_date_makes_no_docker_probe():
    _UnreachableParent.probes = 0
    product = _FakeItem("app", PROJECT.name, installed=True, current=False)
    ctx = _FakeCtx([_UnreachableParent("h0.stack.app", products=[product])])
    assert await _actions(ctx).out_of_date() == ["h0.stack.app/app"]
    assert _UnreachableParent.probes == 0
    assert product.calls == [("is_current", "h0.stack.app")]


@pytest.mark.asyncio
async def test_a_status_override_answering_installed_never_probes_an_unreachable_parent():
    # The two questions `otto run status` asks of an INSTALLED project.
    class _Answers(ProjectActions):
        async def status(self, opts):
            return InstallState.INSTALLED

    _UnreachableParent.probes = 0
    product = _FakeItem("app", PROJECT.name, installed=True)
    ctx = _FakeCtx([_UnreachableParent("h0.stack.app", products=[product])])
    actions = _actions(ctx, cls=_Answers)
    assert await actions.status(StatusOptions()) is InstallState.INSTALLED
    assert await actions.out_of_date() == []
    assert _UnreachableParent.probes == 0


@pytest.mark.asyncio
async def test_a_stopped_container_is_clean():
    ctx, _, product, tool = _stopped_container_ctx()
    assert await _actions(ctx).is_clean()
    assert product.calls == tool.calls == []


@pytest.mark.asyncio
async def test_uninstall_and_cleanup_pass_over_a_stopped_container(caplog):
    ctx, stopped, _, _ = _stopped_container_ctx()
    actions = _actions(ctx)
    assert (await actions.uninstall(UninstallOptions())).is_ok
    assert (await actions.cleanup(CleanupOptions())).is_ok
    assert stopped.calls == []
    assert any("not running" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_install_on_a_stopped_container_is_still_the_host_s_to_refuse():
    """No auto-start: install reaches the host verb, which fails fast naming compose up."""
    ctx, stopped, _, _ = _stopped_container_ctx()
    await _actions(ctx).install(InstallOptions())
    assert [verb for verb, _ in stopped.calls] == ["install"]


@pytest.mark.asyncio
async def test_a_container_carrying_nothing_of_this_project_s_is_never_probed():
    """Probing costs a docker call per container; one with nothing of ours has no answer we need."""

    class _Probed(_FakeHost):
        probes = 0

        async def is_running(self):
            type(self).probes += 1
            return False

    other = _Probed("h0.stack.db", products=[_FakeItem("db", "someone-else", installed=True)])
    actions = _actions(_FakeCtx([other]))
    await actions.status(StatusOptions())
    await actions.is_clean()
    assert _Probed.probes == 0


@pytest.mark.asyncio
async def test_require_product_logs_names_a_stopped_container_as_the_reason(tmp_path):
    """A stopped container delivers no logs because it was passed over, not because
    its products wrote none: the requirement's failure says which, and how to start it."""
    stopped = _StoppedContainer(
        "h0.stack.app",
        products=[_FakeItem("app", PROJECT.name)],
        log_dir=_log_dir(tmp_path, "stopped", "h0.stack.app", delivered=False),
    )
    result = await _actions(_FakeCtx([stopped])).get_logs(GetLogsOptions(require_product_logs=True))
    assert not result.is_ok
    assert "h0.stack.app" in result.msg
    assert "not running" in result.msg
    assert "otto docker compose up" in result.msg
    assert stopped.calls == []


# ── phases: a host whose product creates hosts goes first on install, last on teardown ──


class _Creating(_FakeItem):
    """A product whose install brings up lab hosts (a compose stack, say)."""

    creates_hosts = True


class _Tee(list):
    """A host's call list that also appends ``(host id, verb)`` to one shared log."""

    def __init__(self, host_id, log):
        super().__init__()
        self._host_id = host_id
        self._log = log

    def append(self, item):
        super().append(item)
        self._log.append((self._host_id, item[0]))


class _PhasedCtx(_FakeCtx):
    """``_FakeCtx`` that honours ``filter=`` the way the real walk does.

    A filter that rejects every candidate raises ``EmptySelectionError`` when
    ``allow_empty=False`` (and yields nothing otherwise), as
    :meth:`otto.run_context.OttoContext.all_hosts` does, and every walk
    enumerates ``self.hosts`` afresh, so a test may swap the fleet between
    walks (placeholders replaced by live containers after the stack is up).
    """

    def __init__(self, hosts):
        super().__init__(hosts)
        self.log = []
        self.after_walk = None
        for host in hosts:
            host.calls = _Tee(host.id, self.log)

    def adopt(self, host):
        host.calls = _Tee(host.id, self.log)
        return host

    def _select(self, filter, allow_empty=True):  # noqa: A002 — the walk's own name
        hosts = list(self.hosts)
        if filter is None:
            return hosts
        kept = [h for h in hosts if filter(h)]
        if not allow_empty and hosts and not kept:
            from otto.config.scope import EmptySelectionError

            raise EmptySelectionError(None, base_size=len(hosts), rejected_by=filter)
        return kept

    def all_hosts(self, *, _scope_owner=None, filter=None, allow_empty=True, **_selection):  # noqa: A002
        self.scope_owners.append(_scope_owner)
        return iter(self._select(filter, allow_empty))

    async def do_for_all_hosts(self, method, *args, _scope_owner=None, **kwargs):
        selected = self._select(kwargs.get("filter"), kwargs.get("allow_empty", True))
        for option in WALK_SELECTION:
            kwargs.pop(option, None)
        self.scope_owners.append(_scope_owner)
        out = {}
        for host in selected:
            try:
                out[host.id] = await method(host, *args, **kwargs)
            except Exception as exc:  # noqa: PERF203,BLE001 — mirrors do_for_all_hosts' capture
                out[host.id] = exc
        if self.after_walk is not None:
            hook, self.after_walk = self.after_walk, None
            hook(self)
        return out


def _phased_lab(*, creating=True, extra_on_parent=False):
    """A plain host, a docker parent carrying a (creating) product, and its two containers."""
    parent_products = [(_Creating if creating else _FakeItem)("stack", "acme")]
    if extra_on_parent:
        parent_products.append(_FakeItem("agent", "acme"))
    hosts = [
        _FakeHost("plain", products=[_FakeItem("app", "acme")]),
        _FakeHost("parent", products=parent_products),
        _FakeHost("parent.stack.web", products=[_FakeItem("web", "acme")]),
        _FakeHost("parent.stack.db", products=[_FakeItem("db", "acme")]),
    ]
    return _PhasedCtx(hosts), hosts


# Recorded on the code BEFORE phases existed, over _phased_lab(creating=False).
_UNPHASED_INSTALL = [
    ("plain", "install"),
    ("parent", "install"),
    ("parent.stack.web", "install"),
    ("parent.stack.db", "install"),
]
_UNPHASED_UNINSTALL = [
    ("plain", "uninstall"),
    ("parent", "uninstall"),
    ("parent.stack.web", "uninstall"),
    ("parent.stack.db", "uninstall"),
]
_UNPHASED_CLEANUP = [
    ("plain", "uninstall"),
    ("parent", "uninstall"),
    ("parent.stack.web", "uninstall"),
    ("parent.stack.db", "uninstall"),
    ("plain", "remove_coverage_dirs"),
    ("parent", "remove_coverage_dirs"),
    ("parent.stack.web", "remove_coverage_dirs"),
    ("parent.stack.db", "remove_coverage_dirs"),
    ("plain", "uninstall_dev_tools"),
    ("parent", "uninstall_dev_tools"),
    ("parent.stack.web", "uninstall_dev_tools"),
    ("parent.stack.db", "uninstall_dev_tools"),
    ("plain", "remove_staged_files"),
    ("parent", "remove_staged_files"),
    ("parent.stack.web", "remove_staged_files"),
    ("parent.stack.db", "remove_staged_files"),
    ("plain", "remove_project_staging"),
    ("parent", "remove_project_staging"),
    ("parent.stack.web", "remove_project_staging"),
    ("parent.stack.db", "remove_project_staging"),
]


@pytest.mark.asyncio
async def test_without_a_creating_product_every_body_dispatches_as_it_always_has(
    staging_removals,
):
    del staging_removals
    sequences = []
    for run in (
        lambda a: a.install(InstallOptions()),
        lambda a: a.uninstall(UninstallOptions()),
        lambda a: a.cleanup(CleanupOptions()),
    ):
        ctx, _ = _phased_lab(creating=False)
        assert (await run(_actions(ctx))).is_ok
        sequences.append(ctx.log)
    assert sequences == [_UNPHASED_INSTALL, _UNPHASED_UNINSTALL, _UNPHASED_CLEANUP]


_REST = ["plain", "parent.stack.web", "parent.stack.db"]
_ALL = ["plain", "parent", "parent.stack.web", "parent.stack.db"]
_CLEANUP_STEPS = ["uninstall", "remove_coverage_dirs", "uninstall_dev_tools", "remove_staged_files"]


@pytest.mark.asyncio
@pytest.mark.parametrize("extra_on_parent", [False, True])
async def test_install_brings_up_the_creating_host_before_every_other_host(extra_on_parent):
    # A creating host that also carries an ordinary product is handled whole in its phase.
    ctx, _ = _phased_lab(extra_on_parent=extra_on_parent)
    assert (await _actions(ctx).install(InstallOptions())).is_ok
    assert ctx.log == [("parent", "install")] + [(h, "install") for h in _REST]


@pytest.mark.asyncio
@pytest.mark.parametrize("extra_on_parent", [False, True])
async def test_uninstall_takes_the_creating_host_down_after_every_other_host(extra_on_parent):
    ctx, hosts = _phased_lab(extra_on_parent=extra_on_parent)
    assert (await _actions(ctx).uninstall(UninstallOptions(product_logs=False))).is_ok
    assert ctx.log == [(h, "uninstall") for h in _REST] + [("parent", "uninstall")]
    want = ("uninstall", {"get_product_logs": False, "get_debug_logs": False, "owner": "acme"})
    assert all(h.calls == [want] for h in hosts)


@pytest.mark.asyncio
async def test_cleanup_runs_its_steps_on_the_rest_then_on_the_creating_host(staging_removals):
    del staging_removals
    ctx, _ = _phased_lab()
    assert (await _actions(ctx).cleanup(CleanupOptions())).is_ok
    assert ctx.log == (
        [(h, v) for v in _CLEANUP_STEPS for h in _REST]
        + [("parent", v) for v in _CLEANUP_STEPS]
        + [(h, "remove_project_staging") for h in _ALL]
    )


@pytest.mark.asyncio
async def test_a_failure_in_the_rest_phase_is_reported_and_the_creating_phase_still_runs(
    staging_removals,
):
    del staging_removals
    ctx, hosts = _phased_lab()
    hosts[0].script("uninstall", _fail("busy"))
    result = await _actions(ctx).cleanup(CleanupOptions())
    assert not result.is_ok
    assert "busy" in result.msg
    assert ("parent", "uninstall") in ctx.log


@pytest.mark.asyncio
@pytest.mark.parametrize("body", ["install", "uninstall", "cleanup"])
async def test_a_project_whose_only_host_creates_hosts_walks_without_an_empty_selection(
    body, staging_removals
):
    del staging_removals
    ctx = _PhasedCtx([_FakeHost("parent", products=[_Creating("stack", "acme")])])
    opts = {"install": InstallOptions, "uninstall": UninstallOptions, "cleanup": CleanupOptions}
    assert (await getattr(_actions(ctx), body)(opts[body]())).is_ok
    assert ("parent", "install" if body == "install" else "uninstall") in ctx.log


@pytest.mark.asyncio
async def test_install_s_second_pass_sees_the_live_containers_not_the_placeholders():
    plain = _FakeHost("plain", products=[_FakeItem("app", "acme")])
    parent = _FakeHost("parent", products=[_Creating("stack", "acme")])
    placeholder = _FakeHost("parent.stack.web", products=[_FakeItem("web", "acme")])
    ctx = _PhasedCtx([plain, parent, placeholder])
    live = ctx.adopt(_FakeHost("parent.stack.web", products=[_FakeItem("web", "acme")]))

    def _stack_is_up(c):
        c.hosts = [plain, parent, live]

    ctx.after_walk = _stack_is_up
    assert (await _actions(ctx).install(InstallOptions())).is_ok
    assert placeholder.calls == []
    assert live.calls == [("install", {"owner": "acme"})]
    assert ctx.log == [("parent", "install"), ("plain", "install"), ("parent.stack.web", "install")]


@pytest.mark.asyncio
async def test_a_failed_creating_pass_stops_install_before_the_rest():
    ctx, hosts = _phased_lab()
    hosts[1].script("install", _fail("compose up failed"))
    result = await _actions(ctx).install(InstallOptions())
    assert not result.is_ok
    assert "compose up failed" in result.msg
    assert ctx.log == [("parent", "install")]


@pytest.mark.asyncio
async def test_another_project_s_creating_product_does_not_phase_this_project():
    ctx, hosts = _phased_lab(creating=False)
    hosts[1].products.append(_Creating("their-stack", "other"))
    assert (await _actions(ctx).install(InstallOptions())).is_ok
    assert ctx.log == _UNPHASED_INSTALL


@pytest.mark.asyncio
async def test_an_uninstall_override_leaves_cleanup_s_body_as_it_always_was(staging_removals):
    del staging_removals

    class _Own(ProjectActions):
        async def uninstall(self, opts):
            return await super().uninstall(opts)

    ctx, _ = _phased_lab()
    assert (await _actions(ctx, cls=_Own).cleanup(CleanupOptions())).is_ok
    # The override calls the default uninstall, whose own walk is phased; what
    # cleanup adds after it is today's single sweep over every host.
    assert ctx.log == (
        [(h, "uninstall") for h in _REST]
        + [("parent", "uninstall")]
        + [(h, v) for v in _CLEANUP_STEPS[1:] for h in _ALL]
        + [(h, "remove_project_staging") for h in _ALL]
    )


def test_host_phases_splits_by_an_owned_creating_product():
    from otto.project.actions import HostPhases, host_phases

    _, hosts = _phased_lab(extra_on_parent=True)
    phases = host_phases(hosts, "acme")
    assert [h.id for h in phases.creating] == ["parent"]
    assert [h.id for h in phases.rest] == _REST
    assert host_phases(hosts, "other") == HostPhases(creating=[], rest=hosts)


@pytest.mark.asyncio
async def test_uninstall_forwards_product_logs_true_through_both_phases():
    ctx, hosts = _phased_lab()
    assert (await _actions(ctx).uninstall(UninstallOptions(product_logs=True))).is_ok
    want = ("uninstall", {"get_product_logs": True, "get_debug_logs": False, "owner": "acme"})
    assert all(h.calls == [want] for h in hosts)


@pytest.mark.asyncio
@pytest.mark.parametrize("product_logs", [True, False])
async def test_phased_cleanup_lays_its_options_for_every_phase_s_uninstall(
    product_logs, staging_removals
):
    """Each phase's uninstall runs with the options laid, as the unphased cleanup's does."""
    del staging_removals
    from otto import get_options, options

    @options
    class Logs:
        product_logs: bool = True

    seen = []

    class _Reading(_FakeHost):
        async def uninstall(self, **kwargs):
            seen.append(
                (
                    self.id,
                    get_options(UninstallOptions).product_logs,
                    get_options(Logs).product_logs,
                )
            )
            self.calls.append(("uninstall", kwargs))
            return Result(status=Status.Success)

    hosts = [
        _Reading("plain", products=[_FakeItem("app", "acme")]),
        _Reading("parent", products=[_Creating("stack", "acme")]),
    ]
    ctx = _PhasedCtx(hosts)
    assert (await _actions(ctx).cleanup(CleanupOptions(product_logs=product_logs))).is_ok
    assert seen == [
        ("plain", product_logs, product_logs),
        ("parent", product_logs, product_logs),
    ]


# ── the install-state questions ask hosts concurrently (#1870) ────────────────


class _Gate:
    """A rendezvous: every caller waits until *n* have arrived, or fails after a bound.

    Asked one host after another, the first caller would wait for a second
    that never comes; the bound turns that hang into a failure.
    """

    def __init__(self, n):
        self.n = n
        self.arrived = 0
        self.open = asyncio.Event()

    async def meet(self):
        self.arrived += 1
        if self.arrived == self.n:
            self.open.set()
        await asyncio.wait_for(self.open.wait(), timeout=5)


class _GatedItem(_FakeItem):
    """A product whose ``is_installed``/``is_current`` meet at *gate* first, and that
    records how many of its host's questions were in flight at once."""

    def __init__(self, name, owner, gate, in_flight, **kwargs):
        super().__init__(name, owner, **kwargs)
        self.gate = gate
        self.in_flight = in_flight  # {host id: [now, peak]}, shared by a host's products

    async def _asked(self, host):
        count = self.in_flight.setdefault(host.id, [0, 0])
        count[0] += 1
        count[1] = max(count)
        try:
            if self.gate is not None:
                await self.gate.meet()
            await asyncio.sleep(0)
        finally:
            count[0] -= 1

    async def is_installed(self, host):
        await self._asked(host)
        return await super().is_installed(host)

    async def is_current(self, host):
        await self._asked(host)
        return await super().is_current(host)


def _gated_fleet(n_hosts=3, per_host=2, **item_kwargs):
    """*n_hosts* hosts of *per_host* acme products each, whose first products meet at one gate."""
    gate = _Gate(n_hosts)
    in_flight = {}
    hosts = [
        _FakeHost(
            f"h{i}",
            products=[
                _GatedItem(f"p{j}", "acme", gate if j == 0 else None, in_flight, **item_kwargs)
                for j in range(per_host)
            ],
        )
        for i in range(n_hosts)
    ]
    return _FakeCtx(hosts), hosts, in_flight


@pytest.mark.asyncio
async def test_status_asks_every_host_at_once_and_one_host_one_thing_at_a_time():
    # Kills: the host-by-host walk (#1870), where the first host's question
    # waits at the gate for hosts never asked yet; and a fan-out inside one
    # host, which the concurrency rule (otto.host.waves) forbids.
    ctx, _hosts, in_flight = _gated_fleet(installed=True)
    assert await _actions(ctx).status(StatusOptions()) is InstallState.INSTALLED
    assert {host: peak for host, (_, peak) in in_flight.items()} == {"h0": 1, "h1": 1, "h2": 1}


@pytest.mark.asyncio
async def test_out_of_date_asks_every_host_at_once_and_keeps_fleet_order():
    ctx, hosts, in_flight = _gated_fleet(installed=True, current=False)
    finished = []

    class _Late(_GatedItem):
        """h0's last product answers only after every other host has finished."""

        async def is_current(self, host):
            answer = await super().is_current(host)
            await asyncio.wait_for(others_done.wait(), timeout=5)
            finished.append(host.id)
            return answer

    others_done = asyncio.Event()
    late = hosts[0].products[-1]
    hosts[0].products[-1] = _Late(late.name, "acme", None, in_flight, installed=True, current=False)
    for host in hosts[1:]:
        last = host.products[-1]

        async def _done(h, _orig=last.is_current):
            answer = await _orig(h)
            finished.append(h.id)
            if len(finished) == len(hosts) - 1:
                others_done.set()
            return answer

        last.is_current = _done

    stale = await _actions(ctx).out_of_date()

    assert finished[-1] == "h0"  # h0 really did answer last ...
    assert stale == [f"h{i}/p{j}" for i in range(3) for j in range(2)]  # ... yet comes first
    assert {host: peak for host, (_, peak) in in_flight.items()} == {"h0": 1, "h1": 1, "h2": 1}


@pytest.mark.asyncio
async def test_is_clean_asks_every_host_at_once():
    ctx, _hosts, in_flight = _gated_fleet(installed=False)
    assert await _actions(ctx).is_clean()
    assert {host: peak for host, (_, peak) in in_flight.items()} == {"h0": 1, "h1": 1, "h2": 1}


class _Raises(_FakeItem):
    async def is_installed(self, host):
        raise ConnectionError(f"{host.id} unreachable")


@pytest.mark.asyncio
async def test_is_clean_answers_as_the_host_by_host_walk_did():
    # Asked at once, the hosts still decide in fleet order: an unreachable
    # host ahead of a dirty one raises, as the walk raised on reaching it.
    dirty = _FakeHost("h0", products=[_FakeItem("p", "acme", installed=True)])
    down = _FakeHost("h1", products=[_Raises("p", "acme")])
    assert await _actions(_FakeCtx([dirty, down])).is_clean() is False
    with pytest.raises(ConnectionError, match="h1 unreachable"):
        await _actions(_FakeCtx([down, dirty])).is_clean()


@pytest.mark.asyncio
async def test_status_raises_the_first_host_in_fleet_order_that_could_not_be_asked():
    hosts = [
        _FakeHost("h0", products=[_FakeItem("p", "acme", installed=True)]),
        _FakeHost("h1", products=[_Raises("p", "acme")]),
        _FakeHost("h2", products=[_Raises("p", "acme")]),
    ]
    with pytest.raises(ConnectionError, match="h1 unreachable"):
        await _actions(_FakeCtx(hosts)).status(StatusOptions())


class _NeverAnswers(_FakeItem):
    """A product on a host that never answers: its question hangs until cancelled."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cancelled = asyncio.Event()

    async def _hang(self):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise

    async def is_installed(self, host):
        await self._hang()

    async def is_current(self, host):
        await self._hang()


@pytest.mark.asyncio
async def test_is_clean_decided_at_a_dirty_first_host_waits_out_no_later_host():
    # Kills: reading the answers only once every host has answered (#1948's
    # review), which waits out an unreachable later host's whole timeout where
    # the host-by-host walk returned False at the first host.
    never = _NeverAnswers("p", "acme")
    dirty = _FakeHost("h0", products=[_FakeItem("p", "acme", installed=True)])
    hung = _FakeHost("h1", products=[never])
    assert await asyncio.wait_for(_actions(_FakeCtx([dirty, hung])).is_clean(), timeout=5) is False
    assert never.cancelled.is_set(), "the later host's question was left running"


@pytest.mark.asyncio
async def test_status_raises_a_first_host_failure_without_waiting_out_a_later_host():
    never = _NeverAnswers("p", "acme")
    hosts = [
        _FakeHost("h0", products=[_Raises("p", "acme")]),
        _FakeHost("h1", products=[never]),
    ]
    with pytest.raises(ConnectionError, match="h0 unreachable"):
        await asyncio.wait_for(_actions(_FakeCtx(hosts)).status(StatusOptions()), timeout=5)
    assert never.cancelled.is_set(), "the later host's question was left running"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answers", "state"),
    [
        ((2, "yes"), InstallState.INSTALLED),
        ((None, 0), InstallState.UNINSTALLED),
        ((1, None), InstallState.PARTIAL),
    ],
)
async def test_status_counts_a_custom_products_answer_by_its_truth(answers, state):
    # Kills: summing the answers, where None raises TypeError and 2 makes an
    # installed host look PARTIAL. A custom product's answer is tested, as the
    # stock walk always tested it.
    host = _FakeHost(
        "h0", products=[_FakeItem(f"p{i}", "acme", installed=a) for i, a in enumerate(answers)]
    )
    assert await _actions(_FakeCtx([host])).status(StatusOptions()) is state
