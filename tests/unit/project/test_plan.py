"""plan_instruction walks like the real run and turns what it cannot know into gaps."""

import dataclasses
from types import SimpleNamespace

import pytest

from otto.context import OttoContext
from otto.host.docker_image_kind import DockerImageProduct
from otto.host.host import BaseHost
from otto.host.product import ProductPlan
from otto.host.toolchain import Toolchain
from otto.params import RecordedOptions
from otto.project.actions import ProjectActions, register_project_actions
from otto.project.options import InstallOptions
from otto.project.plan import HostPlan, ProductPlanEntry, ProjectPlan, plan_instruction
from otto.project.render import render_plan
from otto.registry import registering_project
from otto.result import Result
from otto.utils import Status
from tests._fixtures.bootstrap_seam import seed_scope_verdicts
from tests._fixtures.fake_project import fake_project


class _Planned:
    """A product/dev tool whose plan is scripted."""

    creates_hosts = False
    install_order = 0

    def __init__(self, name, owner, plan):
        self.name, self.owner, self._plan = name, owner, plan

    def plan(self, host):
        del host
        return self._plan

    def instrumented(self):
        return None  # unknown: never a coverage sweep's concern


class _Host(BaseHost):
    """The smallest BaseHost: identity, attachments, and nothing overridden."""

    def __init__(self, host_id, products=(), dev_tools=(), globs=()):
        self.id = host_id
        self.products = list(products)
        self.dev_tools = list(dev_tools)
        self.debug_log_globs = list(globs)
        self.toolchain = Toolchain()

    async def _exec_one(self, *a, **k):  # pragma: no cover — never reached by a plan
        raise AssertionError("a plan contacted the host")

    async def get(self, *a, **k):  # pragma: no cover — transfer is not under test
        raise NotImplementedError

    async def put(self, *a, **k):  # pragma: no cover — transfer is not under test
        raise NotImplementedError


class _Overriding(_Host):
    async def install(self, stage_only=False, owner=None):  # pragma: no cover
        return Result(status=Status.Success)


class _Ctx:
    """OttoContext double: the lab's hosts, the projects and the project view seam the walk uses."""

    for_project = OttoContext.for_project
    _resolve_scopes = OttoContext._resolve_scopes  # what scopes_of(ctx) reads; seeded below

    def __init__(self, hosts, fleets=None, exclude_projects=()):
        self.hosts = list(hosts)
        self.lab = SimpleNamespace(hosts={h.id: h for h in self.hosts})
        seed_scope_verdicts(self, {})
        self.include_projects = ()
        self.exclude_projects = tuple(exclude_projects)
        # {project: [host ids]}: the project view's fleet, narrower than the lab's.
        self.fleets = fleets or {}

    @property
    def unscoped(self):
        """The double's whole universe: its own lab and project lists, as the context's are."""
        return self

    def empty_scope_refusal(self):
        """``None``: this double's walks reach its hosts, so its scope is never empty."""
        return

    def all_hosts(self, _scope_owner=None, **kw):
        del kw
        if _scope_owner in self.fleets:
            return iter([h for h in self.hosts if h.id in self.fleets[_scope_owner]])
        return iter(self.hosts)


def _wire(monkeypatch, project_names, ctx):
    ordered = [fake_project(n) for n in project_names]
    ctx.projects = ordered
    ctx.ordered_projects = ordered
    monkeypatch.setattr("otto.run_context.get_context", lambda: ctx)
    return ordered


def _plan(stage=(), install=(), uninstall=(), unchecked=()):
    return ProductPlan(list(stage), list(install), list(uninstall), list(unchecked))


def test_install_lists_every_owned_product_in_declaration_order_and_lifts_its_gaps(monkeypatch):
    agent = _Planned("agent", "r1", _plan(stage=["PUT a -> /s"], install=["sh a"]))
    kcov = _Planned("kcov", "r1", _plan(install=["sudo insmod k"], unchecked=["the login home"]))
    other = _Planned("theirs", "r2", _plan(install=["never"]))
    ctx = _Ctx([_Host("h1", [agent, kcov, other])])
    _wire(monkeypatch, ["r1"], ctx)
    plans = plan_instruction(name="install", ctx=ctx, kwargs={})
    assert plans == [
        ProjectPlan(
            "r1",
            [
                HostPlan(
                    "h1",
                    [
                        ProductPlanEntry("agent", agent.plan(None)),
                        ProductPlanEntry("kcov", kcov.plan(None)),
                    ],
                    ["kcov: the login home", _ALREADY_INSTALLED],
                )
            ],
            [],
            [["h1"]],
        )
    ]


_ALREADY_INSTALLED = (
    "already installed: each product's is_installed and is_current are read first; "
    "an installed, current product is neither staged nor installed"
)


def test_install_preview_says_installed_products_are_passed_over(monkeypatch):
    # #367: the probe runs on the host, so a preview cannot know the answer; it names it.
    product = _Planned("agent", "r1", _plan(install=["sh a"]))
    ctx = _Ctx([_Host("h1", [product]), _Host("h2")])
    _wire(monkeypatch, ["r1"], ctx)
    [install] = plan_instruction(name="install", ctx=ctx, kwargs={})
    assert install.hosts[0].gaps == [_ALREADY_INSTALLED]
    assert install.hosts[1].gaps == []  # nothing to check on a host with no products
    [uninstall] = plan_instruction(
        name="uninstall", ctx=ctx, kwargs={"product_logs": False, "debug_logs": False}
    )
    assert _ALREADY_INSTALLED not in uninstall.hosts[0].gaps


def test_uninstall_walks_projects_in_reverse(monkeypatch):
    ctx = _Ctx([_Host("h1")])
    _wire(monkeypatch, ["r1", "r2"], ctx)
    assert [p.project for p in plan_instruction(name="uninstall", ctx=ctx, kwargs={})] == [
        "r2",
        "r1",
    ]


def test_install_tools_lists_dev_tools_not_products(monkeypatch):
    tool = _Planned("helper", "r1", _plan(install=["sudo insmod helper.ko"]))
    product = _Planned("agent", "r1", _plan(install=["sh a"]))
    ctx = _Ctx([_Host("h1", products=[product], dev_tools=[tool])])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="install-tools", ctx=ctx, kwargs={})
    assert [e.name for e in project.hosts[0].products] == ["helper"]


def _override_gap(cls):
    return [
        (
            f"project `r1`: `{cls.__module__}.{cls.__qualname__}.install` replaces the default "
            "install; its steps are not previewed"
        )
    ]


def test_an_overriding_project_body_is_a_gap_not_a_guess(monkeypatch):
    from otto.cli.run import instruction

    with registering_project("r1"):

        @register_project_actions
        class _Mine(ProjectActions):
            @instruction(options=InstallOptions)
            async def install(self, opts: InstallOptions):  # pragma: no cover
                return Result(status=Status.Success)

    product = _Planned("agent", "r1", _plan(install=["sh a"]))
    ctx = _Ctx([_Host("h1", [product])])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="install", ctx=ctx, kwargs={})
    assert project.hosts == [HostPlan("h1", [], [])]
    assert project.gaps == _override_gap(_Mine)


def test_an_unmarked_override_is_a_gap_too(monkeypatch):
    # The subclass overrides ``install`` WITHOUT ``@instruction``: no body is attributed to
    # the project (``body_for`` finds otto's own), yet the real run dispatches to the override.
    class _Unmarked(ProjectActions):
        async def install(self, opts):  # pragma: no cover
            return Result(status=Status.Success)

    with registering_project("r1"):
        register_project_actions(_Unmarked, overwrite=True)
    product = _Planned("agent", "r1", _plan(install=["sh a"]))
    ctx = _Ctx([_Host("h1", [product])])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="install", ctx=ctx, kwargs={})
    assert project.hosts == [HostPlan("h1", [], [])]
    assert project.gaps == _override_gap(_Unmarked)


def test_an_overriding_host_class_is_a_gap_on_that_host(monkeypatch):
    product = _Planned("agent", "r1", _plan(install=["sh a"]))
    ctx = _Ctx([_Overriding("h1", [product]), _Host("h2", [product])])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="install", ctx=ctx, kwargs={})
    assert project.hosts[0] == HostPlan(
        "h1",
        [],
        [
            (
                f"`{_Overriding.__module__}.{_Overriding.__qualname__}.install` replaces the "
                "default; its steps are not previewed"
            )
        ],
    )
    assert [e.name for e in project.hosts[1].products] == ["agent"]


_ENSURE_RECOVER = (
    "whether the lab is already installed and current "
    "(--ensure skips the whole install when it is; "
    "a partial install is torn down first because --recover-partial is on)"
)
_ENSURE_OVER_PARTIAL = (
    "whether the lab is already installed and current "
    "(--ensure skips the whole install when it is; "
    "--no-recover-partial installs over a partial install as it stands)"
)


def test_ensure_is_a_project_gap_on_every_project(monkeypatch):
    ctx = _Ctx([_Host("h1")])
    _wire(monkeypatch, ["r1", "r2"], ctx)
    plans = plan_instruction(name="install", ctx=ctx, kwargs={"ensure": True})
    assert [p.gaps for p in plans] == [[_ENSURE_RECOVER], [_ENSURE_RECOVER]]
    assert [
        p.gaps for p in plan_instruction(name="install", ctx=ctx, kwargs={"ensure": False})
    ] == [[], []]


def test_ensure_without_recover_partial_installs_over_a_partial_lab(monkeypatch):
    ctx = _Ctx([_Host("h1")])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(
        name="install", ctx=ctx, kwargs={"ensure": True, "recover_partial": False}
    )
    assert project.gaps == [_ENSURE_OVER_PARTIAL]


def test_ensure_covers_a_project_whose_body_is_overridden(monkeypatch):
    class _Unmarked(ProjectActions):
        async def install(self, opts):  # pragma: no cover
            return Result(status=Status.Success)

    with registering_project("r1"):
        register_project_actions(_Unmarked, overwrite=True)
    ctx = _Ctx([_Host("h1")])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="install", ctx=ctx, kwargs={"ensure": True})
    assert project.gaps == [_ENSURE_RECOVER, *_override_gap(_Unmarked)]


def test_uninstall_log_flags_are_host_gaps(monkeypatch):
    ctx = _Ctx([_Host("h1", globs=["/var/log/*.log"])])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(
        name="uninstall", ctx=ctx, kwargs={"product_logs": True, "debug_logs": True}
    )
    assert project.hosts[0].gaps == [
        (
            "product logs: each product's get_logs files and its debug_log_globs are collected "
            "before anything is removed"
        ),
        "debug logs: /var/log/*.log are swept once after every project",
    ]
    [quiet] = plan_instruction(
        name="uninstall", ctx=ctx, kwargs={"product_logs": False, "debug_logs": False}
    )
    assert quiet.hosts[0].gaps == []


def test_an_instruction_without_a_preview_is_refused_by_name():
    with pytest.raises(ValueError, match="'status' has no install preview"):
        plan_instruction(name="status", ctx=_Ctx([]), kwargs={})


def test_debug_log_gap_with_no_globs_says_nothing_is_swept(monkeypatch):
    ctx = _Ctx([_Host("h1")])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(
        name="uninstall", ctx=ctx, kwargs={"product_logs": False, "debug_logs": True}
    )
    assert project.hosts[0].gaps == ["debug logs: no globs declared; nothing is swept"]


def test_a_host_override_does_not_claim_the_default_log_haul(monkeypatch):
    class _OverridingUninstall(_Host):
        async def uninstall(self, *a, **k):  # pragma: no cover
            return Result(status=Status.Success)

    ctx = _Ctx([_OverridingUninstall("h1", globs=["/g"])])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(
        name="uninstall", ctx=ctx, kwargs={"product_logs": True, "debug_logs": True}
    )
    [gap_override, gap_debug] = project.hosts[0].gaps
    assert "replaces the default" in gap_override
    assert gap_debug == "debug logs: /g are swept once after every project"


def test_the_debug_sweep_is_named_even_for_an_overridden_project(monkeypatch):
    class _Unmarked(ProjectActions):
        async def uninstall(self, opts):  # pragma: no cover
            return Result(status=Status.Success)

    with registering_project("r1"):
        register_project_actions(_Unmarked, overwrite=True)
    ctx = _Ctx([_Host("h1", globs=["/g"])])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(
        name="uninstall", ctx=ctx, kwargs={"product_logs": True, "debug_logs": True}
    )
    assert project.hosts[0].gaps == ["debug logs: /g are swept once after every project"]


def test_install_tools_without_dev_lists_hosts_but_no_tools(monkeypatch):
    tool = _Planned("helper", "r1", _plan(install=["sudo insmod helper.ko"]))
    ctx = _Ctx([_Host("h1", dev_tools=[tool])])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="install-tools", ctx=ctx, kwargs={"dev": False})
    assert project.hosts == [HostPlan("h1", [], [])]


def test_install_tools_toolchain_is_a_host_gap(monkeypatch):
    tool = _Planned("helper", "r1", _plan(install=["sudo insmod helper.ko"]))
    ctx = _Ctx([_Host("h1", dev_tools=[tool])])
    _wire(monkeypatch, ["r1"], ctx)
    gap = (
        "toolchain tools: installed on this host once after every project (--toolchain); "
        "not previewed"
    )
    [project] = plan_instruction(name="install-tools", ctx=ctx, kwargs={"toolchain": True})
    assert project.hosts[0].gaps == [gap]
    assert [e.name for e in project.hosts[0].products] == ["helper"]
    [quiet] = plan_instruction(name="install-tools", ctx=ctx, kwargs={})
    assert quiet.hosts[0].gaps == []


def test_each_project_is_previewed_on_its_own_view_of_the_fleet(monkeypatch):
    ctx = _Ctx([_Host("h1"), _Host("h2")], fleets={"r2": ["h2"]})
    _wire(monkeypatch, ["r1", "r2"], ctx)
    r1, r2 = plan_instruction(name="install", ctx=ctx, kwargs={})
    assert [h.host_id for h in r1.hosts] == ["h1", "h2"]
    assert [h.host_id for h in r2.hosts] == ["h2"]


@pytest.mark.parametrize(
    ("instruction_name", "method"),
    [
        ("install", "stage"),
        ("install", "install"),
        ("uninstall", "uninstall"),
        ("install-tools", "install_dev_tools"),
        ("uninstall-tools", "uninstall_dev_tools"),
        ("cleanup", "uninstall"),
    ],
)
def test_every_dispatched_host_method_override_is_a_gap(monkeypatch, instruction_name, method):
    async def _replacement(self, *a, **k):  # pragma: no cover
        return Result(status=Status.Success)

    host_cls = type("_Replacing", (_Host,), {method: _replacement})
    ctx = _Ctx([host_cls("h1", [_Planned("agent", "r1", _plan(install=["sh a"]))])])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(
        name=instruction_name,
        ctx=ctx,
        kwargs={"product_logs": False, "debug_logs": False},
    )
    assert project.hosts == [
        HostPlan(
            "h1",
            [],
            [
                (
                    f"`{host_cls.__module__}.{host_cls.__qualname__}.{method}` replaces the "
                    "default; its steps are not previewed"
                )
            ],
        )
    ]


def test_a_host_overriding_stage_and_install_names_stage_first(monkeypatch):
    async def _replacement(self, *a, **k):  # pragma: no cover
        return Result(status=Status.Success)

    host_cls = type("_Both", (_Host,), {"stage": _replacement, "install": _replacement})
    ctx = _Ctx([host_cls("h1")])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="install", ctx=ctx, kwargs={})
    [gap] = project.hosts[0].gaps
    assert gap.startswith(f"`{host_cls.__module__}.{host_cls.__qualname__}.stage`")


def test_install_tools_walks_projects_forward(monkeypatch):
    ctx = _Ctx([_Host("h1")])
    _wire(monkeypatch, ["r1", "r2"], ctx)
    assert [p.project for p in plan_instruction(name="install-tools", ctx=ctx, kwargs={})] == [
        "r1",
        "r2",
    ]


def test_a_switched_off_project_is_skipped_without_a_warning(monkeypatch, caplog):
    ctx = _Ctx([_Host("h1")], exclude_projects=["r2"])
    _wire(monkeypatch, ["r1", "r2"], ctx)
    with caplog.at_level("WARNING"):
        plans = plan_instruction(name="install", ctx=ctx, kwargs={})
    assert [p.project for p in plans] == ["r1"]
    assert not [r for r in caplog.records if "switched off" in r.getMessage()]


def test_no_dev_does_not_name_a_host_override_that_will_not_run(monkeypatch):
    async def _replacement(self, *a, **k):  # pragma: no cover
        return Result(status=Status.Success)

    host_cls = type("_ReplacingTools", (_Host,), {"install_dev_tools": _replacement})
    ctx = _Ctx([host_cls("h1")])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="install-tools", ctx=ctx, kwargs={"dev": False})
    assert project.hosts == [HostPlan("h1", [], [])]


def test_uninstall_tools_lists_dev_tools_removal_not_products(monkeypatch):
    tool = _Planned("helper", "r1", _plan(uninstall=["sudo rmmod helper"]))
    theirs = _Planned("their-tool", "r2", _plan(uninstall=["sudo rmmod theirs"]))
    product = _Planned("agent", "r1", _plan(uninstall=["sh u"]))
    ctx = _Ctx([_Host("h1", products=[product], dev_tools=[tool, theirs])])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="uninstall-tools", ctx=ctx, kwargs={})
    assert [e.name for e in project.hosts[0].dev_tools] == ["helper"]
    assert project.hosts[0].products == []


def test_uninstall_tools_walks_projects_in_reverse(monkeypatch):
    ctx = _Ctx([_Host("h1")])
    _wire(monkeypatch, ["r1", "r2"], ctx)
    assert [p.project for p in plan_instruction(name="uninstall-tools", ctx=ctx, kwargs={})] == [
        "r2",
        "r1",
    ]


def test_uninstall_tools_without_dev_lists_hosts_but_no_tools(monkeypatch):
    tool = _Planned("helper", "r1", _plan(uninstall=["sudo rmmod helper"]))
    ctx = _Ctx([_Host("h1", dev_tools=[tool])])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="uninstall-tools", ctx=ctx, kwargs={"dev": False})
    assert project.hosts == [HostPlan("h1")]


def test_uninstall_tools_toolchain_names_each_rm(monkeypatch):
    from pathlib import Path

    from otto.host.toolchain import Toolchain, ToolchainTool

    host = _Host("h1")
    host.toolchain = Toolchain(
        tools=[ToolchainTool(name="gdb", source=Path("/x/arm-gdb"), dest=Path("/usr/bin"))]
    )
    ctx = _Ctx([host])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="uninstall-tools", ctx=ctx, kwargs={"toolchain": True})
    assert project.hosts[0].gaps == [
        "toolchain tools: removed once after every project (--toolchain): rm -f /usr/bin/gdb"
    ]
    [quiet] = plan_instruction(name="uninstall-tools", ctx=ctx, kwargs={})
    assert quiet.hosts[0].gaps == []


def test_uninstall_tools_toolchain_override_is_named_not_guessed(monkeypatch):
    from otto.host.toolchain import Toolchain

    async def _replacement(self, *a, **k):  # pragma: no cover
        return Result(status=Status.Success)

    host_cls = type("_OwnRemoval", (_Host,), {"remove_toolchain_tools": _replacement})
    host = host_cls("h1")
    host.toolchain = Toolchain()
    ctx = _Ctx([host])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="uninstall-tools", ctx=ctx, kwargs={"toolchain": True})
    assert project.hosts[0].gaps == [
        (
            f"toolchain tools: `{host_cls.__module__}.{host_cls.__qualname__}."
            "remove_toolchain_tools` replaces the default; its steps are not previewed"
        )
    ]


def test_the_previewable_names_are_exactly_the_ones_the_planner_walks():
    from otto.instruction_catalog import PREVIEWABLE_INSTRUCTIONS
    from otto.project.plan import _HOST_VERBS

    # ``cleanup`` has no entry: the planner checks each of its steps itself.
    assert sorted(PREVIEWABLE_INSTRUCTIONS) == sorted([*_HOST_VERBS, "cleanup"])


# ── cleanup ──────────────────────────────────────────────────────────────

_LOGS_GAP = (
    "product logs: each product's get_logs files and its debug_log_globs are "
    "collected before anything is removed"
)


def _cleanup_host(host_cls=None, **kw):
    product = _Planned("agent", "r1", _plan(uninstall=["sh uninstall"]))
    tool = _Planned("kmodcov", "r1", _plan(uninstall=["sudo rmmod otto_kmodcov"]))
    theirs = _Planned("their-tool", "r2", _plan(uninstall=["never"]))
    return (host_cls or _Host)("h1", products=[product], dev_tools=[tool, theirs], **kw)


def test_cleanup_lists_each_projects_products_then_its_dev_tools(monkeypatch):
    ctx = _Ctx([_cleanup_host()])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={})
    [host] = project.hosts
    assert [e.name for e in host.products] == ["agent"]
    assert [e.name for e in host.dev_tools] == ["kmodcov"]
    assert host.gaps == [_LOGS_GAP]
    assert project.gaps == []


def test_cleanup_names_the_docker_staging_it_removes_on_a_docker_parent(monkeypatch):
    from pathlib import Path

    from otto.config.scope import DockerImage, DockerSettings, DockerUseCase
    from otto.host.docker_host import staging_root
    from otto.host.element import Element
    from otto.host.login_proxy import Cred
    from otto.host.unix_host import UnixHost

    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    parent = UnixHost(
        ip="10.10.200.13",
        element=Element(name="test3"),
        creds=[Cred(login="vagrant", password="vagrant")],
        docker_capable=True,
    )
    parent.source_lab = "unix"
    ctx = _Ctx([parent, _Host("h1")])
    [project] = _wire(monkeypatch, ["r1"], ctx)
    project.docker_settings = DockerSettings(
        images=(DockerImage(name="api", dockerfile=Path("/r1/Dockerfile"), context=Path("/r1")),),
        use_cases=(DockerUseCase(name="integration", composes=("core",)),),
    )

    [plan] = plan_instruction(name="cleanup", ctx=ctx, kwargs={"product_logs": False})

    on_parent, on_h1 = plan.hosts
    root = staging_root("vagrant")
    assert on_parent.gaps == [
        (
            f"docker staging: rm -rf {root}/unix-integration-u unless that stack "
            f"still has containers; rm -rf {root}/otto-r1-u"
        ),
        (
            "docker staging: a removal the host refuses is retried through docker when the "
            "stack has no running container and a trusted image is on the host"
        ),
    ]
    assert on_h1.gaps == []


def test_cleanup_names_no_docker_staging_on_a_parent_without_a_staging_root(monkeypatch):
    """The preview shares the survey's keys: a parent with no private root has nothing staged.

    Red if the preview resolves the root itself: ``otto -n run cleanup``
    raises for a parent otto could never have staged on.
    """
    from pathlib import Path

    from otto.config.scope import DockerImage, DockerSettings, DockerUseCase
    from otto.host.element import Element
    from otto.host.unix_host import UnixHost

    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    parent = UnixHost(
        ip="10.10.200.13", element=Element(name="test3"), creds=[], docker_capable=True
    )
    parent.source_lab = "unix"
    ctx = _Ctx([parent])
    [project] = _wire(monkeypatch, ["r1"], ctx)
    project.docker_settings = DockerSettings(
        images=(DockerImage(name="api", dockerfile=Path("/r1/Dockerfile"), context=Path("/r1")),),
        use_cases=(DockerUseCase(name="integration", composes=("core",)),),
    )

    [plan] = plan_instruction(name="cleanup", ctx=ctx, kwargs={"product_logs": False})

    assert plan.hosts[0].gaps == []


class _CovPlanned(_Planned):
    """An instrumented product of *kind* with a ``cov_dir``: the cleanup sweep's subject."""

    cov_dir_root_owned = False

    def __init__(self, name, owner, cov_dir, kind="shell"):
        super().__init__(name, owner, _plan(uninstall=[f"sh uninstall {name}"]))
        self.cov_dir, self.kind = cov_dir, kind

    def instrumented(self):
        return True


class _CovImage(_CovPlanned):
    """The docker_image kind's ownership, read from the kind itself."""

    cov_dir_root_owned = DockerImageProduct.cov_dir_root_owned


def test_cleanup_lists_the_coverage_sweep_per_instrumented_product(monkeypatch):
    from otto.host.product import gcda_remove_dirs, gcda_remove_files

    app = _CovPlanned("app", "r1", "/tmp/app-cov")
    image = _CovImage("api", "r1", "/var/cov/api", kind="docker_image")
    theirs = _CovPlanned("lib", "r2", "/tmp/lib-cov")
    ctx = _Ctx([_Host("h1", products=[app, image, theirs])])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={"product_logs": False})
    [host] = project.hosts
    assert host.gaps == [
        (
            "coverage data: "
            "find /tmp/app-cov -name '*.gcda' -type f -exec rm -f {} \\;, then "
            "find /tmp/app-cov -depth -type d -exec rmdir {} \\;; "
            "find /var/cov/api -name '*.gcda' -type f -exec rm -f {} \\;, then "
            "find /var/cov/api -depth -type d -exec rmdir {} \\; (elevated)"
        )
    ]
    # The same two functions the run sends: the preview cannot drift from them.
    assert gcda_remove_files("/tmp/app-cov") in host.gaps[0]
    assert gcda_remove_dirs("/var/cov/api") + " (elevated)" in host.gaps[0]


class _ScannedCovPlanned(_CovPlanned):
    """A :class:`_CovPlanned` whose verdict is the scan of a real artifact."""

    def __init__(self, name, owner, cov_dir, artifact):
        super().__init__(name, owner, cov_dir)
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


def _sweep_preview(monkeypatch, artifact):
    hosts = [
        _Host(f"h{i}", products=[_ScannedCovPlanned("app", "r1", "/tmp/app-cov", artifact)])
        for i in range(3)
    ]
    ctx = _Ctx(hosts)
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={"product_logs": False})
    return [bool(h.gaps) for h in project.hosts]


def test_the_cleanup_preview_reads_an_artifact_three_hosts_share_once(monkeypatch, tmp_path):
    artifact = tmp_path / "app.bin"
    artifact.write_bytes(b"\x7fELF __gcov_init\0")
    opened = _counting_scans(monkeypatch)
    assert _sweep_preview(monkeypatch, artifact) == [True, True, True]
    assert opened == [artifact]


def test_a_later_cleanup_preview_sees_a_rebuilt_artifact(monkeypatch, tmp_path):
    artifact = tmp_path / "app.bin"
    artifact.write_bytes(b"\x7fELF plain build")
    opened = _counting_scans(monkeypatch)
    assert _sweep_preview(monkeypatch, artifact) == [False, False, False]
    artifact.write_bytes(b"\x7fELF __gcov_init\0")
    assert _sweep_preview(monkeypatch, artifact) == [True, True, True]
    assert opened == [artifact, artifact]


def test_cleanup_lists_no_sweep_without_an_instrumented_product(monkeypatch):
    embedded = _CovPlanned("fw", "r1", "/tmp/fw", kind="embedded")
    ctx = _Ctx([_cleanup_host(), _Host("h2", products=[embedded])])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={"product_logs": False})
    assert [h.gaps for h in project.hosts] == [[], []]


def test_a_remove_coverage_dirs_override_is_named_not_previewed(monkeypatch):
    async def _replacement(self, *a, **k):  # pragma: no cover
        return Result(status=Status.Success)

    host_cls = type("_OwnSweep", (_Host,), {"remove_coverage_dirs": _replacement})
    ctx = _Ctx([host_cls("h1", products=[_CovPlanned("app", "r1", "/tmp/app-cov")])])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={"product_logs": False})
    [host] = project.hosts
    assert [e.name for e in host.products] == ["app"]
    assert host.gaps == [
        (
            f"coverage data: `{host_cls.__module__}.{host_cls.__qualname__}."
            "remove_coverage_dirs` replaces the default; its steps are not previewed"
        )
    ]


def test_cleanup_walks_projects_in_reverse(monkeypatch):
    ctx = _Ctx([_Host("h1")])
    _wire(monkeypatch, ["r1", "r2"], ctx)
    assert [p.project for p in plan_instruction(name="cleanup", ctx=ctx, kwargs={})] == [
        "r2",
        "r1",
    ]


def test_cleanup_no_product_logs_drops_the_haul_gap(monkeypatch):
    ctx = _Ctx([_cleanup_host()])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={"product_logs": False})
    assert project.hosts[0].gaps == []


def test_an_uninstall_override_is_cleanups_product_half_only(monkeypatch):
    # cleanup's product half IS self.uninstall(...), so a project's uninstall
    # override replaces those steps; its dev-tool half is still otto's.
    class _OwnUninstall(ProjectActions):
        async def uninstall(self, opts):  # pragma: no cover
            return Result(status=Status.Success)

    with registering_project("r1"):
        register_project_actions(_OwnUninstall, overwrite=True)
    ctx = _Ctx([_cleanup_host()])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={})
    [host] = project.hosts
    assert host.products == []
    assert [e.name for e in host.dev_tools] == ["kmodcov"]
    assert host.gaps == []  # the override's log haul is its own
    cls = _OwnUninstall
    assert project.gaps == [
        (
            f"project `r1`: `{cls.__module__}.{cls.__qualname__}.uninstall` replaces the "
            "default uninstall, which cleanup calls; its steps are not previewed"
        )
    ]


def test_a_cleanup_override_is_both_halves(monkeypatch):
    class _OwnCleanup(ProjectActions):
        async def cleanup(self, opts):  # pragma: no cover
            return Result(status=Status.Success)

    with registering_project("r1"):
        register_project_actions(_OwnCleanup, overwrite=True)
    ctx = _Ctx([_cleanup_host()])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={})
    assert project.hosts == [HostPlan("h1")]
    cls = _OwnCleanup
    assert project.gaps == [
        (
            f"project `r1`: `{cls.__module__}.{cls.__qualname__}.cleanup` replaces the "
            "default cleanup; its steps are not previewed"
        )
    ]


@pytest.mark.parametrize(
    ("method", "previewed"), [("uninstall", "dev_tools"), ("uninstall_dev_tools", "products")]
)
def test_a_host_override_of_one_half_leaves_the_other_previewed(monkeypatch, method, previewed):
    async def _replacement(self, *a, **k):  # pragma: no cover
        return Result(status=Status.Success)

    host_cls = type("_OneHalf", (_Host,), {method: _replacement})
    ctx = _Ctx([_cleanup_host(host_cls)])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={"product_logs": False})
    [host] = project.hosts
    assert [e.name for e in getattr(host, previewed)]
    replaced = "dev_tools" if previewed == "products" else "products"
    assert getattr(host, replaced) == []
    assert host.gaps == [
        (
            f"`{host_cls.__module__}.{host_cls.__qualname__}.{method}` replaces the default; "
            "its steps are not previewed"
        )
    ]


def _tail_host(host_cls=None):
    from pathlib import Path

    from otto.host.toolchain import Toolchain, ToolchainTool

    host = (host_cls or _Host)("h1", globs=["/var/log/messages*"])
    host.toolchain = Toolchain(
        tools=[ToolchainTool(name="gdb", source=Path("/x/arm-gdb"), dest=Path("/usr/bin"))]
    )
    return host


def test_cleanup_tail_names_the_lab_wide_steps_in_order(monkeypatch):
    from otto.project.plan import TailStep, plan_lab_tail

    ctx = _Ctx([_tail_host(), _Host("h2")])
    _wire(monkeypatch, [], ctx)  # no project applies: the tail still runs
    assert plan_lab_tail(name="cleanup", ctx=ctx, kwargs={}) == [
        TailStep("debug logs", "fetch /var/log/messages*", "h1"),
        TailStep("toolchain", "rm -f /usr/bin/gdb", "h1"),
        TailStep(
            "impairments",
            "would attempt to clear otto-owned impairments on eligible links "
            "(live eligibility unchecked)",
        ),
        TailStep("tunnels", "would remove otto tunnels on every tunnel-capable host"),
    ]


def test_cleanup_tail_honours_each_flag(monkeypatch):
    from otto.project.plan import TailStep, plan_lab_tail

    ctx = _Ctx([_tail_host()])
    _wire(monkeypatch, [], ctx)
    flags = {"debug_logs": False, "reset_impairments": False, "remove_tunnels": False}
    assert plan_lab_tail(name="cleanup", ctx=ctx, kwargs=flags) == [
        TailStep("toolchain", "rm -f /usr/bin/gdb", "h1")
    ]


def test_cleanup_tail_names_a_host_override_instead_of_guessing(monkeypatch):
    from otto.project.plan import TailStep, plan_lab_tail

    async def _replacement(self, *a, **k):  # pragma: no cover
        return Result(status=Status.Success)

    host_cls = type(
        "_OwnTail",
        (_Host,),
        {"get_debug_logs": _replacement, "remove_toolchain_tools": _replacement},
    )
    ctx = _Ctx([_tail_host(host_cls)])
    _wire(monkeypatch, [], ctx)
    flags = {"reset_impairments": False, "remove_tunnels": False}
    where = f"{host_cls.__module__}.{host_cls.__qualname__}"
    replaced = "replaces the default; not previewed"
    assert plan_lab_tail(name="cleanup", ctx=ctx, kwargs=flags) == [
        TailStep("debug logs", f"`{where}.get_debug_logs` {replaced}", "h1"),
        TailStep("toolchain", f"`{where}.remove_toolchain_tools` {replaced}", "h1"),
    ]


def test_only_cleanup_has_a_lab_tail(monkeypatch):
    from otto.project.plan import plan_lab_tail

    ctx = _Ctx([_tail_host()])
    _wire(monkeypatch, [], ctx)
    for name in ("install", "uninstall", "install-tools", "uninstall-tools"):
        assert plan_lab_tail(name=name, ctx=ctx, kwargs={}) == []


# ── staged files: the step, its gap line, and the rendered text (#837) ───────


class _Staged(_Planned):
    """A shell-class entry: stages ``artifact`` into ``stage_dir`` (``Path()`` = not declared)."""

    stages_artifact = True
    install_dir = None

    def __init__(self, name, owner, artifact, stage_dir):
        from pathlib import Path

        super().__init__(name, owner, _plan(uninstall=[f"sh uninstall {name}"]))
        self.artifact, self.stage_dir = Path(artifact), Path(stage_dir)

    def stage_key(self, host):  # pragma: no cover — only its presence marks a staging entry
        raise AssertionError("a plan never keys a stage directory")


def _posix_host_cls(**attrs):
    from otto.host.file_ops import PosixFileOps

    return type("_PosixHost", (PosixFileOps, _Host), attrs)


def test_cleanup_lists_the_staged_files_and_the_declared_dirs_it_would_try(monkeypatch):
    from pathlib import Path

    host = _posix_host_cls()(
        "h1",
        products=[
            _Staged("app", "r1", "build/app.bin", "/opt/otto/app"),
            _Staged("theirs", "r2", "build/theirs.bin", "/opt/other"),
        ],
        dev_tools=[_Staged("probe", "r1", "build/probe.ko", "")],
    )
    host.default_dest_dir = Path("/srv/stage")
    ctx = _Ctx([host])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={"product_logs": False})
    assert project.hosts[0].gaps == [
        (
            "staged files: rm -f /opt/otto/app/app.bin; rm -f /srv/stage/probe.ko, "
            'then { for d in /opt/otto/app; do test -k "$d" || rmdir "$d" 2>/dev/null; '
            "done; true; }"
        )
    ]


def test_cleanup_preview_names_the_install_dir_path(monkeypatch):
    from pathlib import Path

    staged = _Staged("app", "r1", "build/app.bin", "/srv/stage")
    staged.install_dir = Path("/opt/otto/app")
    host = _posix_host_cls()("h1", products=[staged])
    ctx = _Ctx([host])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={"product_logs": False})
    [line] = project.hosts[0].gaps
    assert "rm -f /opt/otto/app/app.bin" in line
    assert "/srv/stage/app.bin" not in line


def test_the_staged_files_step_is_built_by_the_runs_own_builders(monkeypatch):
    from pathlib import Path

    from otto.host.shell_quote import rm_f_command, rmdir_if_empty

    host = _posix_host_cls()("h1", products=[_Staged("app", "r1", "b/app.bin", "/opt/o t")])
    host.default_dest_dir = Path("/srv/stage")
    ctx = _Ctx([host])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={"product_logs": False})
    [line] = project.hosts[0].gaps
    assert rm_f_command("/opt/o t/app.bin") in line
    assert rmdir_if_empty("/opt/o t", skip_sticky=True) in line


def test_the_staged_files_step_never_tries_a_single_component_directory(monkeypatch):
    host = _posix_host_cls()(
        "h1",
        products=[_Staged("a", "r1", "b/a.bin", "/tmp"), _Staged("b", "r1", "b/b.bin", "/opt")],
    )
    ctx = _Ctx([host])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={"product_logs": False})
    assert project.hosts[0].gaps == ["staged files: rm -f /tmp/a.bin; rm -f /opt/b.bin"]


def test_the_staged_files_step_names_the_login_home_it_cannot_read(monkeypatch):
    async def _home(self):  # pragma: no cover — a plan never asks
        raise AssertionError("a plan contacted the host")

    host = _posix_host_cls(login_home=_home, cached_login_home=None)(
        "h1", products=[_Staged("app", "r1", "b/app.bin", "")]
    )
    ctx = _Ctx([host])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={"product_logs": False})
    assert project.hosts[0].gaps == ["staged files: rm -f '<login home>/app.bin'"]


def test_cleanup_lists_no_staged_step_when_nothing_is_covered(monkeypatch):
    ctx = _Ctx([_cleanup_host(), _posix_host_cls()("h2")])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={"product_logs": False})
    assert [h.gaps for h in project.hosts] == [[], []]


def test_a_remove_staged_files_override_is_named_not_previewed(monkeypatch):
    async def _replacement(self, *a, **k):  # pragma: no cover
        return Result(status=Status.Success)

    host_cls = type("_OwnStaged", (_posix_host_cls(),), {"remove_staged_files": _replacement})
    host = host_cls("h1", products=[_Staged("app", "r1", "b/app.bin", "/opt/otto")])
    ctx = _Ctx([host])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={"product_logs": False})
    assert project.hosts[0].gaps == [
        (
            f"staged files: `{host_cls.__module__}.{host_cls.__qualname__}."
            "remove_staged_files` replaces the default; its steps are not previewed"
        )
    ]


def test_a_remove_staged_files_override_is_named_even_when_no_entry_is_covered(monkeypatch):
    async def _replacement(self, *a, **k):  # pragma: no cover
        return Result(status=Status.Success)

    host_cls = type("_OwnStaged", (_posix_host_cls(),), {"remove_staged_files": _replacement})
    ctx = _Ctx([host_cls("h1")])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={"product_logs": False})
    assert project.hosts[0].gaps == [
        (
            f"staged files: `{host_cls.__module__}.{host_cls.__qualname__}."
            "remove_staged_files` replaces the default; its steps are not previewed"
        )
    ]


def test_the_staged_files_step_prints_under_not_checked_between_coverage_and_docker_staging():
    from otto.project.render import render_plan

    gap = (
        "staged files: rm -f /opt/otto/app.bin, then "
        '{ for d in /opt/otto; do test -k "$d" || rmdir "$d" 2>/dev/null; done; true; }'
    )
    plans = [ProjectPlan("r1", [HostPlan("h1", [], ["coverage data: find x", gap])])]
    assert render_plan("cleanup", plans).splitlines() == [
        "r1",
        "  h1",
        "  not checked:",
        "    h1: coverage data: find x",
        f"    h1: {gap}",
    ]


# ── The plan reads the command's record ─────────────────────────────────────


def test_the_plan_reads_the_instance_the_command_recorded(monkeypatch):
    built: list[object] = []

    @dataclasses.dataclass
    class _Counted(InstallOptions):
        def __post_init__(self) -> None:
            built.append(self)

    inst = _Counted(ensure=True)
    # The parsed values say otherwise: only the instance itself shows the gap.
    recorded = RecordedOptions(
        parsed={"ensure": False}, given=frozenset({"ensure"}), instances={InstallOptions: inst}
    )
    ctx = _Ctx([_Host("h1")])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(
        name="install", ctx=ctx, kwargs=dict(recorded.parsed), recorded=recorded
    )
    assert project.gaps == [_ENSURE_RECOVER]
    assert built == [inst]
    assert recorded.instances[InstallOptions] is inst


def test_the_plan_builds_a_class_the_record_does_not_hold_from_the_record(monkeypatch):
    recorded = RecordedOptions(
        parsed={"ensure": True, "recover_partial": False},
        given=frozenset({"ensure", "recover_partial"}),
    )
    ctx = _Ctx([_Host("h1")])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(
        name="install", ctx=ctx, kwargs=dict(recorded.parsed), recorded=recorded
    )
    assert project.gaps == [_ENSURE_OVER_PARTIAL]
    assert recorded.instances[InstallOptions] == InstallOptions(ensure=True, recover_partial=False)


def test_the_plan_of_an_unset_flag_is_the_class_default(monkeypatch):
    # Parsed (an overriding class's default) but not given, and the command did
    # not offer InstallOptions: InstallOptions' own default, False, is read.
    recorded = RecordedOptions(parsed={"ensure": True}, given=frozenset())
    ctx = _Ctx([_Host("h1")])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(
        name="install", ctx=ctx, kwargs=dict(recorded.parsed), recorded=recorded
    )
    assert project.gaps == []


_ARGV_RECORDS = {
    # What `otto run install [argv]` parses when its only `ensure` flag is
    # AInstall's (default True): the parsed value, and whether it was given.
    "": ({"ensure": True}, frozenset()),
    "--ensure": ({"ensure": True}, frozenset({"ensure"})),
    "--no-ensure": ({"ensure": False}, frozenset({"ensure"})),
}


@pytest.mark.parametrize("argv", list(_ARGV_RECORDS))
def test_the_plan_agrees_with_the_run_when_every_project_overrides_with_another_default(
    monkeypatch, argv
):
    """The plan shows the ensure gap exactly when the run's converge would run.

    The only project overrides ``install`` with a class whose ``ensure``
    defaults the other way, and the command offers that class and not otto's
    ``InstallOptions``. An unset ``--ensure`` then reads otto's own default
    on both paths: the walk the run is handed, and the plan.
    """
    from typing import Annotated

    import typer

    from otto import options
    from otto.instructions import instruction
    from otto.params import options_snapshot
    from otto.project import orchestrator

    @options
    class AInstall(InstallOptions):
        ensure: Annotated[bool, typer.Option(help="A's converge, on by default.")] = True

    class A(ProjectActions):
        @instruction(options=AInstall)
        async def install(self, opts: AInstall):  # pragma: no cover — no body runs
            return await super().install(opts)

    with registering_project("a"):
        register_project_actions(A, overwrite=True)
    ctx = _Ctx([_Host("h1")])
    _wire(monkeypatch, ["a"], ctx)
    parsed, given = _ARGV_RECORDS[argv]
    recorded = RecordedOptions(group="run", parsed=dict(parsed), given=given, offered=(AInstall,))
    # As the `otto run install` leaf does: the walk from the record, its
    # instances kept in the record, then the plan from the same record.
    walk = orchestrator.prepare_project_instruction(
        "install", ctx, dict(parsed), announce=False, source=options_snapshot(recorded)
    )
    for instance in walk.own:
        recorded.instances[type(instance)] = instance
    [project] = plan_instruction(
        name="install", ctx=ctx, kwargs=dict(recorded.parsed), recorded=recorded
    )
    converges = walk.source.build(InstallOptions).ensure
    assert converges is (argv == "--ensure")
    assert (_ENSURE_RECOVER in project.gaps) is converges


class _CreatingPlanned(_Planned):
    creates_hosts = True


def _phased_hosts():
    return [
        _Host("plain", products=[_Planned("app", "r1", _plan(install=["i"]))]),
        _Host("parent", products=[_CreatingPlanned("stack", "r1", _plan(install=["up"]))]),
        _Host("parent.stack.web", products=[_Planned("web", "r1", _plan(install=["i"]))]),
    ]


@pytest.mark.parametrize(
    ("name", "order"),
    [
        ("install", ["parent", "plain", "parent.stack.web"]),
        ("uninstall", ["plain", "parent.stack.web", "parent"]),
        ("cleanup", ["plain", "parent.stack.web", "parent"]),
        ("install-tools", ["plain", "parent", "parent.stack.web"]),
    ],
)
def test_the_previews_show_the_phased_host_order_the_real_run_uses(monkeypatch, name, order):
    ctx = _Ctx(_phased_hosts())
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name=name, ctx=ctx, kwargs={})
    assert [h.host_id for h in project.hosts] == order


def test_without_a_creating_product_the_previews_keep_the_fleet_order(monkeypatch):
    hosts = _phased_hosts()
    hosts[1].products = [_Planned("stack", "r1", _plan(install=["up"]))]
    for name in ("install", "uninstall", "cleanup"):
        ctx = _Ctx(hosts)
        _wire(monkeypatch, ["r1"], ctx)
        [project] = plan_instruction(name=name, ctx=ctx, kwargs={})
        assert [h.host_id for h in project.hosts] == ["plain", "parent", "parent.stack.web"]


class _Ordered(_Planned):
    def __init__(self, name, owner, plan, install_order):
        super().__init__(name, owner, plan)
        self.install_order = install_order


def _chris_example():
    """Host A's product is order 0, B's and C's are order 1."""
    return [
        _Host("A", [_Ordered("a", "r1", _plan(stage=["put a"], install=["sh a"]), 0)]),
        _Host("B", [_Ordered("b", "r1", _plan(stage=["put b"], install=["sh b"]), 1)]),
        _Host("C", [_Ordered("c", "r1", _plan(stage=["put c"], install=["sh c"]), 1)]),
    ]


def test_install_preview_entries_carry_their_wave_and_the_phase_boundaries(monkeypatch):
    ctx = _Ctx(_chris_example())
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="install", ctx=ctx, kwargs={})
    assert project.phases == [["A", "B", "C"]]
    assert [(h.host_id, [e.install_order for e in h.products]) for h in project.hosts] == [
        ("A", [0]),
        ("B", [1]),
        ("C", [1]),
    ]


def test_the_preview_records_the_walks_refusal_for_the_phase(monkeypatch):
    hosts = _chris_example()
    hosts[0] = _Overriding("A", hosts[0].products)
    ctx = _Ctx(hosts)
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="install", ctx=ctx, kwargs={})
    index, sentence = project.refusal
    assert index == 0
    assert "host 'A'" in sentence
    assert "replaces install" in sentence
    assert not any("refused" in gap for gap in project.gaps)


class _OverridingUninstall(_Host):
    async def uninstall(self, *a, **k):  # pragma: no cover
        return Result(status=Status.Success)


@pytest.mark.parametrize("name", ["uninstall", "cleanup"])
def test_the_teardown_refusal_says_it_counts_stopped_containers(monkeypatch, name):
    hosts = _chris_example()
    hosts[0] = _OverridingUninstall("A", hosts[0].products)
    ctx = _Ctx(hosts)
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name=name, ctx=ctx, kwargs={})
    assert project.refusal is not None
    assert project.refusal[1].endswith("(the preview counts stopped containers too)")


def test_cleanup_preview_is_phased_like_uninstall(monkeypatch):
    """db is order 0 and app order 1: cleanup removes app, then db, and so does its preview."""
    db = _Ordered("db", "r1", _plan(uninstall=["rm db"]), 0)
    app = _Ordered("app", "r1", _plan(uninstall=["rm app"]), 1)
    ctx = _Ctx([_Host("h", [db, app])])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={})
    assert project.phases == [["h"]]
    assert [(e.name, e.install_order) for e in project.hosts[0].products] == [("db", 0), ("app", 1)]
    text = render_plan("cleanup", [project])
    assert text.index("wave 1") < text.index("rm app") < text.index("wave 0") < text.index("rm db")


class _Tool:
    install_order = 0
    creates_hosts = False

    def __init__(self, name, owner, plan):
        self.name, self.owner, self._plan = name, owner, plan

    def plan(self, host):
        del host
        return self._plan

    def instrumented(self):
        return None


def _two_phase_cleanup_hosts():
    stack = _CreatingPlanned("stack", "r1", _plan(uninstall=["down stack"]))
    tool = _Tool("kmodcov", "r1", _plan(uninstall=["rmmod"]))
    return [
        _Host(
            "plain", products=[_Planned("app", "r1", _plan(uninstall=["rm app"]))], dev_tools=[tool]
        ),
        _Host("parent", products=[stack]),
    ]


def test_cleanup_removes_a_phases_dev_tools_inside_that_phase(monkeypatch):
    ctx = _Ctx(_two_phase_cleanup_hosts())
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={})
    text = render_plan("cleanup", [project])
    assert (
        text.index("rm app")
        < text.index("rmmod")
        < text.index("phase 2")
        < text.index("down stack")
    )


def test_a_refused_cleanup_prints_no_dev_tool_removal(monkeypatch):
    plain = _two_phase_cleanup_hosts()[0]
    plain.products.append(_Ordered("late", "r1", _plan(uninstall=["rm late"]), 1))
    hosts = [_OverridingUninstall("plain", plain.products, plain.dev_tools)]
    hosts.append(_two_phase_cleanup_hosts()[1])
    ctx = _Ctx(hosts)
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={})
    assert project.refusal is not None
    assert project.refusal[0] == 0
    text = render_plan("cleanup", [project])
    assert "refused (phase 1: plain)" in text
    assert "rmmod" not in text
    assert "phase 2" not in text
    assert "down stack" not in text


def test_a_refusal_in_a_later_phase_still_runs_nothing(monkeypatch):
    """The walk decides for the whole walk before any host is touched."""
    hosts = _two_phase_cleanup_hosts()
    parent = _OverridingUninstall("parent", hosts[1].products)
    parent.products.append(_Ordered("late", "r1", _plan(uninstall=["rm late"]), 1))
    ctx = _Ctx([hosts[0], parent])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={})
    assert project.refusal is not None
    text = render_plan("cleanup", [project])
    assert "refused (phase 2" in text
    assert "rm app" not in text
    assert "rmmod" not in text


def _install_dir_preview(monkeypatch, host_cls, *, install_dir="/opt/otto/app"):
    from pathlib import Path

    staged = _Staged("app", "r1", "build/app.bin", "/srv/stage")
    staged.install_dir = Path(install_dir)
    host = host_cls("h1", products=[staged])
    ctx = _Ctx([host])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={"product_logs": False})
    [line] = project.hosts[0].gaps
    return line


def test_the_cleanup_preview_shows_sudo_rm_for_an_install_dir_path(monkeypatch):
    host_cls = _posix_host_cls(configured_login_user=lambda s: "admin")
    assert "sudo rm -f /opt/otto/app/app.bin" in _install_dir_preview(monkeypatch, host_cls)


def test_the_cleanup_preview_has_no_sudo_for_a_root_login(monkeypatch):
    host_cls = _posix_host_cls(configured_login_user=lambda s: "root")
    line = _install_dir_preview(monkeypatch, host_cls)
    assert "sudo" not in line
    assert "rm -f /opt/otto/app/app.bin" in line


def test_the_cleanup_preview_never_reads_the_live_session(monkeypatch):
    def _live(self, user=None):  # pragma: no cover — a preview must not call it
        raise AssertionError("a preview read the live session")

    host_cls = _posix_host_cls(configured_login_user=lambda s: "admin", root_work_needs_sudo=_live)
    assert "sudo rm -f" in _install_dir_preview(monkeypatch, host_cls)


def test_the_cleanup_preview_has_no_sudo_for_a_stage_only_entry(monkeypatch):
    from pathlib import Path

    host = _posix_host_cls(configured_login_user=lambda s: "admin")(
        "h1", products=[_Staged("app", "r1", "b/app.bin", "/opt/otto/app")]
    )
    host.default_dest_dir = Path("/srv/stage")
    ctx = _Ctx([host])
    _wire(monkeypatch, ["r1"], ctx)
    [project] = plan_instruction(name="cleanup", ctx=ctx, kwargs={"product_logs": False})
    assert "sudo" not in project.hosts[0].gaps[0]


def test_the_cleanup_preview_has_no_sudo_when_install_dir_is_the_stage_dir(monkeypatch):
    host_cls = _posix_host_cls(configured_login_user=lambda s: "admin")
    line = _install_dir_preview(monkeypatch, host_cls, install_dir="/srv/stage")
    assert "sudo" not in line
    assert "rm -f /srv/stage/app.bin" in line
