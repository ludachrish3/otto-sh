"""THE SPLIT-BRAIN GUARD: `otto run install --ensure --lab-env prod` and an
`ensure("installed")` marker under `otto test --lab-env prod` must hand every
project the SAME options instance. The CLI path hands the orchestrator its parsed
flags; the marker's converge hands it the `test` verb's parsed flags, as bound
on the context (`ctx.verb_option_source()`). This is the one test that can
turn red if either drifts -- and it does turn red if the marker path is
switched to defaults (verified when written: swap the bound context's
`verb_option_source()` for `OptionsSource.from_kwargs({})` and watch it fail on
`lab_env`).
"""

import dataclasses
from typing import Annotated

import pytest
import typer

from otto import options
from otto.cli.run import instruction
from otto.context import OttoContext
from otto.labs.loader import Lab
from otto.params import register_options
from otto.project import (
    InstallOptions,
    InstallState,
    ProjectActions,
    ProjectStatus,
    orchestrator,
    register_project_actions,
)
from otto.registry import registering_project
from otto.result import Result
from otto.run_context import WALK_SELECTION
from otto.utils import Status
from tests._fixtures.bootstrap_seam import seed_scope_verdicts
from tests._fixtures.fake_project import fake_project


@options
class ProjectBase:
    lab_env: Annotated[str, typer.Option(help="env")] = "staging"


@options
class WidgetInstall(ProjectBase, InstallOptions):
    variant: Annotated[str, typer.Option(help="v")] = "field"


@options
class SuiteOpts(ProjectBase):
    """What `otto test` registers: the shared `lab_env` flag plus a test-only one."""

    firmware: Annotated[str, typer.Option(help="fw")] = "latest"


class _FakeCtx:
    """OttoContext double — copied from test_orchestrator.py's ``_FakeCtx``.

    Only the two seams the orchestrator uses: ``for_project`` (the real wrapper,
    borrowed rather than reimplemented) and empty seeded scope verdicts read
    through the real ``_resolve_scopes`` (the whole-lab fallback, the shape
    this single-project lab runs under).
    """

    for_project = OttoContext.for_project
    _resolve_scopes = OttoContext._resolve_scopes

    def __init__(self, hosts):
        self.hosts = list(hosts)
        seed_scope_verdicts(self, {})
        self.include_projects = ()
        self.exclude_projects = ()

    @property
    def unscoped(self):
        """The double's whole universe: its own project lists, as the context's are."""
        return self

    def all_hosts(self, *, _scope_owner=None, **_selection):
        return iter(self.hosts)

    async def do_for_all_hosts(self, method, *args, _scope_owner=None, **kwargs):
        # The walk's selection options are the walk's, never the method's.
        for option in WALK_SELECTION:
            kwargs.pop(option, None)
        out = {}
        for host in self.hosts:
            try:
                out[host.id] = await method(host, *args, **kwargs)
            except Exception as exc:  # noqa: PERF203,BLE001 — mirrors do_for_all_hosts' capture
                out[host.id] = exc
        return out


def _wire_lab(monkeypatch, project_names, ctx):
    """Point the orchestrator's context lookup at *ctx*, carrying *project_names*.

    Copied from test_orchestrator.py's ``_wire_lab`` (single-project shape).
    The doubles are real projects from ``fake_project``, not Mocks: a Mock's
    truthy-but-empty ``inventory_settings`` reads as a broken ``[inventory]``
    declaration.
    """
    ordered = [fake_project(name) for name in project_names]
    ctx.projects = ordered
    ctx.ordered_projects = ordered
    monkeypatch.setattr("otto.run_context.get_context", lambda: ctx)
    return ordered


@pytest.fixture
def one_project_lab(monkeypatch):
    """Wire a one-project lab (``widget``) around the given actions class."""

    def wire(name, cls):
        del cls  # already attributed to *name* by ``register_project_actions``
        ctx = _FakeCtx([])
        _wire_lab(monkeypatch, [name], ctx)
        return ctx

    return wire


@pytest.fixture
def widget_lab(monkeypatch, one_project_lab):
    """One project 'widget' whose install records the options it was handed."""
    seen: list = []

    with registering_project("widget"):

        @register_project_actions
        class Widget(ProjectActions):
            @instruction(options=WidgetInstall)
            async def install(self, opts: WidgetInstall):
                seen.append(opts)
                return Result(status=Status.Success)

    one_project_lab("widget", Widget)

    async def uninstalled(*, opts):
        return ProjectStatus(
            overall=InstallState.UNINSTALLED,
            projects={"widget": InstallState.UNINSTALLED},
            scoping={},
        )

    monkeypatch.setattr(orchestrator, "status", uninstalled)
    return seen


@pytest.mark.asyncio
async def test_cli_and_marker_build_the_same_options(widget_lab) -> None:
    from otto.suite import pytest_plugin

    await orchestrator.run_project_instruction(
        "install", {"ensure": True, "recover_partial": True, "lab_env": "prod", "variant": "field"}
    )
    # What `otto test --lab-env prod` binds before any test runs; the marker's
    # converge reads the source back off the context.
    register_options(SuiteOpts, verbs=["test"])
    test_ctx = OttoContext(lab=Lab(name="test"))
    test_ctx.bind_verb_options(verb="test", kwargs={"lab_env": "prod"})
    await pytest_plugin._converge("installed", test_ctx.verb_option_source())
    assert len(widget_lab) == 2
    cli_opts, marker_opts = widget_lab
    assert type(cli_opts) is WidgetInstall
    assert type(marker_opts) is WidgetInstall
    # `ensure`/`recover_partial` are orchestration-ROUTING flags, not per-project
    # content: `_install`'s own docstring says they "reach ensure_installed
    # unchanged" on the CLI path (kwargs flow straight through, `ensure` among
    # them), while the marker path's source is the `test` verb's flags, which
    # never carry them at all -- so the two legitimately disagree there
    # regardless of split-brain. The guard this test exists for is that every
    # OTHER field -- what a project's body actually reads -- lands identically,
    # `lab_env` (declared by both paths' shared base) included. Nothing else
    # may be added to this set: any field a body can read must be compared.
    routing_only = {"ensure", "recover_partial"}
    content_fields = [
        f.name for f in dataclasses.fields(WidgetInstall) if f.name not in routing_only
    ]
    for field in content_fields:
        assert getattr(cli_opts, field) == getattr(marker_opts, field), field
    assert cli_opts.lab_env == "prod"


@pytest.mark.asyncio
async def test_cli_and_marker_both_update_an_out_of_date_lab(widget_lab, monkeypatch) -> None:
    """An INSTALLED lab with an out-of-date product is installed by both converge paths."""
    from otto.suite import pytest_plugin

    async def out_of_date(*, opts):
        del opts
        return ProjectStatus(
            overall=InstallState.INSTALLED,
            projects={"widget": InstallState.INSTALLED},
            scoping={},
            out_of_date={"widget": ["h0/stack"]},
        )

    monkeypatch.setattr(orchestrator, "status", out_of_date)
    await orchestrator.run_project_instruction(
        "install", {"ensure": True, "recover_partial": True, "lab_env": "prod", "variant": "field"}
    )
    register_options(SuiteOpts, verbs=["test"])
    test_ctx = OttoContext(lab=Lab(name="test"))
    test_ctx.bind_verb_options(verb="test", kwargs={"lab_env": "prod"})
    await pytest_plugin._converge("installed", test_ctx.verb_option_source())
    assert [opts.lab_env for opts in widget_lab] == ["prod", "prod"]
