"""Unit tests for `otto.docker.compose` orchestration.

These mock the parent host's `exec`/`put` so no real docker is invoked.
"""

import asyncio
import contextlib
import getpass
import logging
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from otto import declared as declared_mod
from otto.config.project import Project
from otto.config.scope import DockerCompose, DockerUseCase, ProjectScopeConfig
from otto.declared import DeclaredEntry
from otto.docker import compose as compose_mod
from otto.docker.compose import (
    StartedStack,
    _project_parent_host,
    _resolve_container_id,
    _stack_already_up,
    compose_command,
    compose_down,
    compose_down_project,
    compose_up,
    composed,
    get_container_host,
    get_user_compose_project,
    merge_declared_users,
    register_declared_container_hosts,
    register_stack_hosts,
    roll_back,
    unregister_container_hosts,
    use_case_project,
)
from otto.docker.observe import DockerVerbError
from otto.docker.reports import ImageBuild
from otto.docker.staging import (
    STAGING_KEPT,
    TrustedRefs,
    compose_dir,
    rolled_back_staging_command,
    start_claim_path,
    start_claims_dir,
)
from otto.host import product as product_mod
from otto.host.docker_host import DockerContainerHost, parent_staging_root
from otto.host.element import Element
from otto.host.errors import HostCommandError
from otto.host.exit_status import ran_to_its_end
from otto.host.lab_info import LabInfo
from otto.host.login_proxy import Cred
from otto.host.mount import Mount
from otto.host.parsing import parsed_result
from otto.host.product import ShellProduct
from otto.host.shell_quote import rm_f_command
from otto.host.unix_host import UnixHost
from otto.labs.errors import LabRepositoryError
from otto.labs.loader import Lab
from otto.registry import registering_project
from otto.result import CommandNotRunError, CommandResult, Result
from otto.utils import Status
from tests._fixtures.clock import LONG_DEADLINE
from tests._fixtures.docker_outputs import NETWORK_RACE
from tests._fixtures.fake_project import fake_project
from tests._fixtures.project_scaffold import make_project
from tests.conftest import active_context
from tests.unit.host.test_parsing import Row

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ok(out: str = "") -> CommandResult:
    return CommandResult(status=Status.Success, output=out, command="", retcode=0)


def _fail(out: str = "") -> CommandResult:
    return CommandResult(status=Status.Failed, output=out, command="", retcode=1)


_SHIPPED_RESOLVE_TIMEOUT_S = compose_mod._CONTAINER_ID_RESOLVE_TIMEOUT_S
"""The container-id budget as shipped, read before any fixture zeroes it."""


@pytest.fixture(autouse=True)
def _no_container_id_wait(monkeypatch):
    """A zero resolve budget: a container that never shows probes once instead of
    waiting the real 5 s. A test about the wait sets its own budget."""
    monkeypatch.setattr("otto.docker.compose._CONTAINER_ID_RESOLVE_TIMEOUT_S", 0.0)


@pytest.fixture(autouse=True)
def _daemon_lists_the_built_image():
    """The parent here is a mock that answers every command with success.

    ``compose_up`` runs the real ``build_images`` against it, and the
    read-back that follows a build would find an empty daemon listing and call
    the build a failure. What the daemon lists is exercised in ``test_build``;
    here the daemon lists the image, and ``docker build`` still runs.
    """

    async def listed(parent, references):
        return list(references), "abc123abc123", _ok()

    with patch("otto.docker.build._read_back", new=listed):
        yield


def _make_project(
    tmp: Path,
    *,
    name: str = "project1",
    services: tuple = ("api",),
    users: dict | None = None,
) -> Project:
    """A project with one image, one compose and one use-case fragment named after it.

    The fragment says nothing about where it runs: a use-case deploys on one
    parent (spec §2), which ``_make_lab``'s single docker-capable host is.
    """
    services_toml = "[" + ", ".join(f'"{s}"' for s in services) + "]"
    users_toml = (
        "users = {" + ", ".join(f'{k} = "{v}"' for k, v in users.items()) + "}\n" if users else ""
    )
    sut = make_project(
        tmp / name,
        name=name,
        extra=(
            f"[docker]\n"
            f"\n"
            f"[[docker.images]]\n"
            f'name = "api"\n'
            f'dockerfile = "docker/Dockerfile"\n'
            f'context = "docker"\n'
            f"\n"
            f"[[docker.composes]]\n"
            f'name = "core"\n'
            f'path = "docker/compose.yml"\n'
            f"services = {services_toml}\n"
            f"{users_toml}"
            f"\n"
            f"[[docker.use_cases]]\n"
            f'name = "{name}"\n'
            f'composes = ["core"]\n'
        ),
        files={
            "docker/Dockerfile": "FROM alpine\n",
            "docker/compose.yml": "services: {}\n",
        },
    )
    return Project(root=sut)


def _capable_host(host_id: str = "test3", ne: str = "test3") -> UnixHost:
    return UnixHost(
        ip="10.10.200.13",
        element=Element(name=ne),
        creds=[Cred(login="vagrant", password="vagrant")],
        docker_capable=True,
    )


def _wire_parent_mock(host: UnixHost) -> UnixHost:
    """Replace the host's network methods with AsyncMocks so we never connect."""
    host.exec = AsyncMock(return_value=_ok())  # type: ignore[method-assign]
    host.put = AsyncMock(return_value=Result(status=Status.Success, value={}))  # type: ignore[method-assign]
    host.get = AsyncMock(return_value=Result(status=Status.Success, value={}))  # type: ignore[method-assign]
    return host


def _container_host(parent: UnixHost, project: str, service: str) -> DockerContainerHost:
    """A registered container host with an AsyncMock ``close`` we can assert on."""
    host = DockerContainerHost(
        parent=parent,
        container_id="cid",
        project=project,
        service=service,
        compose_project=f"unix-{project}-u",
    )
    host.close = AsyncMock()  # type: ignore[method-assign]
    return host


def _make_lab() -> Lab:
    lab = Lab(name="test")
    parent = _wire_parent_mock(_capable_host())
    lab.hosts[parent.id] = parent
    return lab


class _IngestProduct(ShellProduct):
    """A concrete product a provider or a declared entry can hang on a container."""

    async def install(self, host):
        return Result(status=Status.Success)

    async def uninstall(self, host):
        return Result(status=Status.Success)

    async def is_installed(self, host):
        return True


@contextlib.contextmanager
def _product_provider(provider):
    """Subscribe *provider* to the real provider subscription for the block only."""
    token = product_mod.PRODUCT_PROVIDERS.subscribe(value=provider)
    try:
        yield
    finally:
        token.cancel()


# ---------------------------------------------------------------------------
# get_user_compose_project
# ---------------------------------------------------------------------------


def test_compose_project_uses_user_when_no_suffix(monkeypatch):
    monkeypatch.delenv("OTTO_COMPOSE_SUFFIX", raising=False)
    name = get_user_compose_project(project_name="Project1")
    assert name == f"otto-project1-{getpass.getuser().lower()}"


def test_compose_project_honors_env_override(monkeypatch):
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "ci-7")
    assert get_user_compose_project(project_name="project1") == "otto-project1-ci-7"


def test_compose_project_slugs_a_dotted_login(monkeypatch):
    """#1659: a login of ``first.last`` must not reach ``-p`` unslugged.

    Docker requires ``-p`` to match ``[a-z0-9][a-z0-9_-]*``; the per-project
    name follows the same slug rule as :func:`use_case_project`.
    """
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "first.last")
    project = get_user_compose_project(project_name="project1")
    assert project == "otto-project1-first-last"
    assert re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project), project


def test_compose_project_slugs_every_segment(monkeypatch):
    """The project segment and an explicit suffix are slugged by the same rule."""
    monkeypatch.delenv("OTTO_COMPOSE_SUFFIX", raising=False)
    project = get_user_compose_project(project_name="My Proj.2", suffix="First.Last")
    assert project == "otto-my-proj-2-first-last"


# ---------------------------------------------------------------------------
# use_case_project (spec §9)
# ---------------------------------------------------------------------------


def test_use_case_project_slugs_illegal_lab_characters(monkeypatch):
    """A lab name is free-form; a compose project name is not."""
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    assert use_case_project("Unix Lab.2", "integration") == "unix-lab-2-integration-u"


def test_use_case_project_slugs_every_segment_by_the_same_rule(monkeypatch):
    """Docker does not care WHICH segment carried the illegal character."""
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "first.last")
    assert use_case_project("Unix Lab", "smoke test") == "unix-lab-smoke-test-first-last"


def test_use_case_project_result_starts_compose_legal(monkeypatch):
    """`-p` must match [a-z0-9][a-z0-9_-]* — a leading _ or - is rejected."""
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    project = use_case_project("_scratch", "integration")
    assert project == "scratch-integration-u"
    assert re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project), project


def test_use_case_project_survives_an_unattributed_lab(monkeypatch):
    """An empty source_lab must still yield a usable project, not a leading dash."""
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    project = use_case_project("", "integration")
    assert re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project), project
    assert project == "integration-u"


def test_use_case_project_has_no_otto_prefix(monkeypatch):
    """Spec §9: the deployment belongs to the product, not to otto.

    Pinned as its own assertion rather than folded into the equality above:
    re-introducing an ``otto-`` prefix is the specific regression this naming
    decision exists to prevent, and it should fail by name.
    """
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    project = use_case_project("unix", "integration")
    assert not project.startswith("otto-")
    assert project == "unix-integration-u"


def test_use_case_project_separates_labs(monkeypatch):
    """The lab segment is load-bearing: --remove-orphans reaps within a project."""
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    assert use_case_project("labA", "integration") != use_case_project("labB", "integration")


def test_use_case_project_honors_env_suffix(monkeypatch):
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "ci-7")
    assert use_case_project("unix", "integration") == "unix-integration-ci-7"


def test_use_case_project_explicit_suffix_beats_env(monkeypatch):
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "ci-7")
    assert use_case_project("unix", "integration", "mine") == "unix-integration-mine"


def test_use_case_project_falls_back_to_username(monkeypatch):
    monkeypatch.delenv("OTTO_COMPOSE_SUFFIX", raising=False)
    assert (
        use_case_project("unix", "integration") == f"unix-integration-{getpass.getuser().lower()}"
    )


# ---------------------------------------------------------------------------
# compose_down_project / unregister_container_hosts
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_compose_down_project_uses_the_project_label_and_no_f_flags():
    """Teardown by label: no -f, so deleting never re-runs an adapter (spec §8)."""
    lab = _make_lab()
    parent = lab.hosts["test3"]
    result = await compose_down_project(
        parent, "unix-integration-u", lab=lab, remove_ids_under=None
    )
    (cmd,) = [c.args[0] for c in parent.exec.call_args_list]
    assert cmd == "docker compose -p unix-integration-u down --remove-orphans --timeout 1"
    assert " -f " not in cmd
    assert result.is_ok


@pytest.mark.asyncio
async def test_compose_down_project_unregisters_only_under_the_prefix():
    lab = _make_lab()
    parent = lab.hosts["test3"]
    mine = _container_host(parent, "integration", "api")
    theirs = _container_host(parent, "other", "api")
    lab.hosts[mine.id] = mine
    lab.hosts[theirs.id] = theirs

    await compose_down_project(
        parent, "unix-integration-u", lab=lab, remove_ids_under="test3.integration."
    )

    assert mine.id not in lab.hosts
    assert theirs.id in lab.hosts
    mine.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_compose_down_project_none_prefix_unregisters_nothing():
    """The rollback path: it registered nothing, so it may pop nothing."""
    lab = _make_lab()
    parent = lab.hosts["test3"]
    mine = _container_host(parent, "integration", "api")
    lab.hosts[mine.id] = mine

    await compose_down_project(parent, "unix-integration-u", lab=lab, remove_ids_under=None)

    assert mine.id in lab.hosts
    mine.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_compose_down_project_declines_under_a_dry_run():
    """The arm exists because the SECOND half of this helper mutates lab.hosts.

    Called directly rather than through `deploy`/`teardown` — both of them
    decline above it today, which is exactly what left this refusal untested
    and free to rot. `compose_down_project` is not in `otto.docker.__all__`,
    so the package's adjudication class does not reach it either.
    """
    lab = _make_lab()
    parent = lab.hosts["test3"]
    mine = _container_host(parent, "integration", "api")
    lab.hosts[mine.id] = mine

    with (
        active_context(lab=lab, dry_run=True),
        pytest.raises(CommandNotRunError, match="compose_down_project"),
    ):
        await compose_down_project(
            parent, "unix-integration-u", lab=lab, remove_ids_under="test3.integration."
        )

    assert parent.exec.await_count == 0
    assert mine.id in lab.hosts, "a dry run must leave the lab alone"


@pytest.mark.asyncio
async def test_compose_down_project_returns_a_failed_down_rather_than_raising():
    lab = _make_lab()
    parent = lab.hosts["test3"]
    parent.exec = AsyncMock(return_value=_fail("no such project"))
    result = await compose_down_project(parent, "p", lab=lab, remove_ids_under=None)
    assert not result.is_ok


@pytest.mark.asyncio
async def test_unregister_container_hosts_narrows_to_named_services():
    """Partial teardown leaves the rest of the stack registered."""
    lab = _make_lab()
    parent = lab.hosts["test3"]
    api = _container_host(parent, "integration", "api")
    db = _container_host(parent, "integration", "db")
    lab.hosts[api.id] = api
    lab.hosts[db.id] = db

    removed = await unregister_container_hosts(lab, "test3.integration.", services=["api"])

    assert removed == [api.id]
    assert db.id in lab.hosts


@pytest.mark.asyncio
async def test_docker_writes_and_facts_read_whole_lab(monkeypatch):
    """Container registration, its sweep, a rollback and the use-case facts act on the whole lab.

    A registration is the lab's, whatever the run's scope admits, and the facts
    are narrowed by the participating projects' declarations, not by the lab
    they are handed. Each call is handed a lab without the parent, which
    ``otto.lab_view.whole_lab`` maps to the whole lab, so each write and read
    shows which lab it took.
    """
    from otto.docker import resolve as resolve_mod
    from otto.docker.resolve import SelectedFragment, Selection, build_facts

    from .test_resolve_select import _frag, _project

    whole = _make_lab()
    parent = whole.hosts["test3"]
    narrow = Lab(name=whole.name)
    monkeypatch.setattr("otto.lab_view.whole_lab", lambda lab: whole if lab is narrow else lab)

    # The facts read the parent's address from the whole lab (before any
    # container joins it: a container publishes no address of its own here).
    monkeypatch.setattr(resolve_mod, "scope_for_project", lambda _name: None)
    selection = Selection(
        use_case="integration", fragments=[SelectedFragment(_project("a"), _frag())]
    )
    facts = build_facts(
        selection, narrow, compose_project="p", parent_id="test3", files={}, scratch_dir="/tmp/s"
    )
    assert (facts["parent"]["id"], facts["parent"]["ip"]) == ("test3", "10.10.200.13")
    assert "test3" in facts["hosts"]

    # Registration writes the whole lab.
    parent.exec.side_effect = lambda cmd, *_, **__: _ok("cid\n")  # type: ignore[union-attr]
    hosts = await register_stack_hosts(
        narrow, parent, compose_project="l-u-c", id_project="uc", services=["api"]
    )
    assert whole.hosts["test3.uc.api"] is hosts["api"]
    assert "test3.uc.api" not in narrow.hosts

    # The sweep removes from the whole lab.
    api = _container_host(parent, "integration", "api")
    whole.hosts[api.id] = api
    assert await unregister_container_hosts(narrow, "test3.integration.") == [api.id]
    assert api.id not in whole.hosts

    # A rollback takes the stack down against the whole lab.
    downs = []

    async def _down(_parent, _project_name, *, lab, **_kw):
        downs.append(lab)
        return _ok()

    monkeypatch.setattr(compose_mod, "compose_down_project", _down)
    await roll_back(narrow, [StartedStack(parent, "p", ["/a.yml"])])
    assert len(downs) == 1
    assert downs[0] is whole


@pytest.mark.asyncio
async def test_container_register_unregister_rollback_through_view(monkeypatch, tmp_path):
    """Fail-first: handed a scoped command's ``ctx.lab``, docker's writes act on the canonical lab.

    The real view, not a stand-in. The one project targets ``test1``, so the
    parent ``test3`` is outside the run's scope: the view holds neither it nor
    the container registered on it, and the registration, its sweep and a
    rollback still land in the canonical lab. Its precondition, that the
    parent is outside the view, fails before ``ctx.lab`` is a view; the writes
    it then guards would pass there too.
    """
    from tests._fixtures.fleet import _project, install_scoped_context

    whole = _make_lab()
    parent = whole.hosts["test3"]
    targeted = _wire_parent_mock(_capable_host("test1", ne="test1"))
    whole.hosts[targeted.id] = targeted
    for host in (parent, targeted):
        host.source_lab = "test"
    ctx = install_scoped_context(whole, [_project(tmp_path, "p", labs=["test"], hosts=["test1"])])
    view = ctx.lab
    assert "test3" not in view.hosts
    assert "test1" in view.hosts

    # Registration writes the canonical lab; the container follows its parent out of the view.
    parent.exec.side_effect = lambda cmd, *_, **__: _ok("cid\n")  # type: ignore[union-attr]
    hosts = await register_stack_hosts(
        view, parent, compose_project="l-u-c", id_project="uc", services=["api"]
    )
    assert whole.hosts["test3.uc.api"] is hosts["api"]
    assert "test3.uc.api" not in view.hosts

    # The sweep removes from the canonical lab.
    api = _container_host(parent, "integration", "api")
    whole.hosts[api.id] = api
    assert await unregister_container_hosts(view, "test3.integration.") == [api.id]
    assert api.id not in whole.hosts

    # A rollback takes the stack down against the canonical lab.
    downs = []

    async def _down(_parent, _project_name, *, lab, **_kw):
        downs.append(lab)
        return _ok()

    monkeypatch.setattr(compose_mod, "compose_down_project", _down)
    await roll_back(view, [StartedStack(parent, "p", ["/a.yml"])])
    assert len(downs) == 1
    assert downs[0] is whole


@pytest.mark.asyncio
async def test_unregister_container_hosts_pops_a_host_that_fails_to_close():
    """A container that cannot be closed is still gone; advertising it would lie."""
    lab = _make_lab()
    parent = lab.hosts["test3"]
    api = _container_host(parent, "integration", "api")
    api.close = AsyncMock(side_effect=OSError("broken pipe"))
    lab.hosts[api.id] = api

    removed = await unregister_container_hosts(lab, "test3.integration.")

    assert removed == [api.id]
    assert api.id not in lab.hosts


# ---------------------------------------------------------------------------
# _project_parent_host
# ---------------------------------------------------------------------------


def test_project_parent_host_prefers_explicit_parent():
    lab = _make_lab()
    lab.hosts["test1"] = _wire_parent_mock(_capable_host("test1", ne="test1"))
    parent = _project_parent_host(lab, parent="test1")
    assert parent.id == "test1"


def test_project_parent_host_falls_back_to_the_default_parent():
    """No parent named: the lab's default parent by the one rule (spec §2)."""
    lab = _make_lab()
    parent = _project_parent_host(lab, parent=None)
    assert parent.id == "test3"


def test_project_parent_host_falls_back_to_the_ranked_parent():
    lab = _make_lab()
    low = _wire_parent_mock(_capable_host("test1", ne="test1"))
    lab.hosts[low.id] = low
    lab.hosts["test3"].docker_priority = 10
    assert _project_parent_host(lab, parent=None).id == "test3"


def test_project_parent_host_refuses_a_tie_naming_the_tied_hosts():
    """Two hosts at the default priority: the rule refuses, it never picks by file order."""
    lab = _make_lab()
    lab.hosts["test1"] = _wire_parent_mock(_capable_host("test1", ne="test1"))
    with pytest.raises(
        DockerVerbError, match=r"2 docker-capable hosts at priority 0 \(test1, test3\)"
    ) as exc:
        _project_parent_host(lab, parent=None)
    assert exc.value.field == "parent"

    # Load-bearing, not decorative: naming a parent sidesteps the tie entirely.
    assert _project_parent_host(lab, parent="test1").id == "test1"


def test_project_parent_host_rejects_non_capable():
    """An explicit parent still enforces docker_capable, regardless of how it got here."""
    lab = _make_lab()
    # Add a host that is NOT docker_capable.
    other = _wire_parent_mock(
        UnixHost(
            ip="1.2.3.4",
            element=Element(name="other"),
            creds=[Cred(login="u", password="p")],
            board="seed",
            docker_capable=False,
        )
    )
    lab.hosts[other.id] = other
    with pytest.raises(DockerVerbError, match="not a docker-capable unix host") as exc:
        _project_parent_host(lab, parent=other.id)
    assert exc.value.field == "parent"


def test_project_parent_host_errors_when_no_host():
    lab = _make_lab()
    # Use a wholly unknown host.
    with pytest.raises(DockerVerbError, match="'nobody' is not a docker-capable unix host") as exc:
        _project_parent_host(lab, parent="nobody")
    assert exc.value.field == "parent"


# ---------------------------------------------------------------------------
# compose_up command construction & idempotence
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_compose_up_constructs_expected_command(tmp_path):
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]

    # Sequence the parent's exec responses:
    # 1) staging mkdir/rm calls — return ok
    # 2) `docker ps -q --filter ...project=...` — empty (not up)
    # 3) `docker compose ... up -d` — ok
    # 4) `docker compose ... config --services` — list of services
    # 5) docker ps -q --filter project + service — container id
    call_log: list[str] = []

    async def exec_side_effect(cmd, *_, **__):
        call_log.append(cmd)
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("")  # stack not up
        if "compose" in cmd and " up -d" in cmd:
            return _ok()
        if "config" in cmd and "--services" in cmd:
            return _ok("api\n")
        if "label=com.docker.compose.project=" in cmd and "service=" in cmd:
            return _ok("abc123def456\n")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    # Registered through the same ingest chokepoint a factory-built host runs,
    # so a provider that recognizes the service reaches the container too.
    with _product_provider(lambda h: [_IngestProduct(artifact=Path("/a"), name="api")]):
        hosts = await compose_up(project=project, lab=lab)
    assert "api" in hosts
    assert hosts["api"].container_id == "abc123def456"
    assert hosts["api"].id in lab.hosts
    assert [p.name for p in hosts["api"].products] == ["api"]
    # Verify a `docker compose -p ... -f ... up -d` was issued.
    up_cmds = [c for c in call_log if "compose" in c and "up -d" in c]
    assert len(up_cmds) == 1, call_log
    cmd = up_cmds[0]
    assert " -p otto-project1-" in cmd
    assert " -f " in cmd
    assert cmd.rstrip().endswith("up -d --remove-orphans")


@pytest.mark.asyncio
async def test_compose_up_registers_containers_with_their_declared_users(tmp_path):
    """The legacy path merges `users` over the project's own composes and hands
    the result to registration — a service with no declaration stays unset."""
    project = _make_project(tmp_path, services=("api", "db"), users={"db": "postgres"})
    lab = _make_lab()
    parent = lab.hosts["test3"]

    async def exec_side_effect(cmd, *_, **__):
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("")
        if "config" in cmd and "--services" in cmd:
            return _ok("api\ndb\n")
        if "service=api" in cmd:
            return _ok("cid-api\n")
        if "service=db" in cmd:
            return _ok("cid-db\n")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    hosts = await compose_up(project=project, lab=lab, build=False)

    assert hosts["db"].user == "postgres"
    assert hosts["api"].user is None


@pytest.mark.asyncio
async def test_compose_up_builds_images_first_when_asked(tmp_path):
    """build=True builds locally-declared images before compose runs; the default builds nothing."""
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]
    call_log: list[str] = []

    async def exec_side_effect(cmd, *_, **__):
        call_log.append(cmd)
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("")
        if "compose" in cmd and " up -d" in cmd:
            return _ok()
        if "config" in cmd and "--services" in cmd:
            return _ok("api\n")
        if "label=com.docker.compose.project=" in cmd and "service=" in cmd:
            return _ok("abc123\n")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    await compose_up(project=project, lab=lab, build=True)
    # The build path must have run: `docker build` itself.
    assert any("docker build " in c for c in call_log), call_log


@pytest.mark.asyncio
async def test_compose_up_builds_nothing_by_default(tmp_path):
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]
    call_log: list[str] = []

    async def exec_side_effect(cmd, *_, **__):
        call_log.append(cmd)
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("")
        if "compose" in cmd and " up -d" in cmd:
            return _ok()
        if "config" in cmd and "--services" in cmd:
            return _ok("api\n")
        if "label=com.docker.compose.project=" in cmd and "service=" in cmd:
            return _ok("abc123\n")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    await compose_up(project=project, lab=lab)
    assert not any("docker build " in c for c in call_log), (
        "the default is docker's own: up builds nothing"
    )


@pytest.mark.asyncio
async def test_compose_up_always_reissues_up_when_already_running(tmp_path):
    """`up -d --remove-orphans` is convergent (spec §8): compose_up issues it
    even when the already-up probe says the stack is up. Idempotency is now
    compose's job (a convergent re-run), not a skip on otto's side — the
    already-up probe answers ownership for rollback ONLY (see
    test_compose_up_second_call_reregisters_without_raising and
    compose_up's ``brought_up_here`` gate)."""
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]
    call_log: list[str] = []

    async def exec_side_effect(cmd, *_, **__):
        call_log.append(cmd)
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("xyz\n")  # stack IS up
        if "config" in cmd and "--services" in cmd:
            return _ok("api\n")
        if "label=com.docker.compose.project=" in cmd and "service=" in cmd:
            return _ok("xyz\n")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    hosts = await compose_up(project=project, lab=lab)
    assert "api" in hosts
    up_cmds = [c for c in call_log if "compose" in c and "up -d" in c]
    assert len(up_cmds) == 1, "must issue `up -d` even when already running (convergent)"
    assert up_cmds[0].rstrip().endswith("up -d --remove-orphans")


@pytest.mark.asyncio
async def test_compose_up_second_call_reregisters_without_raising(tmp_path):
    """A second compose_up for the same service (e.g. after a container
    restart bumped its container id) must re-register cleanly, not raise.

    The registered host id (``<parent_id>.<project>.<service>``) is stable
    across calls, so a second ``compose_up`` targets the SAME id every time —
    exercising the explicit ``lab.hosts.pop(host.id, None); lab.add_host(host)``
    pattern in ``compose_up`` (Lab.add_host on its own rejects a duplicate id
    outright; see test_placeholder_id_collision_with_different_host_is_rejected).
    """
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]
    container_ids = iter(["abc111", "def222"])

    async def exec_side_effect(cmd, *_, **__):
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("xyz\n")  # stack always reports "up"
        if "config" in cmd and "--services" in cmd:
            return _ok("api\n")
        if "label=com.docker.compose.project=" in cmd and "service=" in cmd:
            return _ok(f"{next(container_ids)}\n")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    first = await compose_up(project=project, lab=lab, build=False)
    second = await compose_up(project=project, lab=lab, build=False)  # must NOT raise

    assert first["api"].id == second["api"].id
    assert first["api"].container_id == "abc111"
    assert second["api"].container_id == "def222"  # replaced in place
    assert lab.hosts[second["api"].id] is second["api"]  # exactly one entry, the latest


@pytest.mark.asyncio
async def test_compose_up_retries_once_on_transient_network_race(tmp_path, monkeypatch):
    """A transient libnetwork "network ... not found" on the first `up -d` is
    retried once; the convergent re-run then starts the already-created
    container and succeeds."""
    monkeypatch.setattr("otto.docker.compose._NETWORK_RACE_RETRY_BACKOFF_S", 0.0)
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]
    up_attempts = 0
    call_log: list[str] = []

    async def exec_side_effect(cmd, *_, **__):
        nonlocal up_attempts
        call_log.append(cmd)
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("")  # stack not up
        if "compose" in cmd and " up -d" in cmd:
            up_attempts += 1
            if up_attempts == 1:
                return _fail(NETWORK_RACE)
            return _ok()
        if "config" in cmd and "--services" in cmd:
            return _ok("api\n")
        if "label=com.docker.compose.project=" in cmd and "service=" in cmd:
            return _ok("abc123\n")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    hosts = await compose_up(project=project, lab=lab)
    assert "api" in hosts
    up_cmds = [c for c in call_log if "compose" in c and "up -d" in c]
    assert len(up_cmds) == 2, "transient network race must trigger exactly one retry"


@pytest.mark.asyncio
async def test_compose_up_raises_when_the_race_recurs_on_the_retry(tmp_path, monkeypatch):
    """A pin of the shape compose_up already had, now through the shared
    ``up_stack``: a race on both ``up``s is a degraded daemon, so it raises with
    docker's text after exactly two. The deploy's twin is the one that was red."""
    monkeypatch.setattr("otto.docker.compose._NETWORK_RACE_RETRY_BACKOFF_S", 0.0)
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]
    call_log: list[str] = []

    async def exec_side_effect(cmd, *_, **__):
        call_log.append(cmd)
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("")
        if "compose" in cmd and " up -d" in cmd:
            return _fail(NETWORK_RACE)
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    with pytest.raises(HostCommandError, match="network otto-project1-x_default not found"):
        await compose_up(project=project, lab=lab)
    assert len([c for c in call_log if "compose" in c and "up -d" in c]) == 2


@pytest.mark.asyncio
async def test_compose_up_does_not_retry_real_compose_failure(tmp_path, monkeypatch):
    """A genuine compose failure (not the network race) is NOT retried: it raises
    HostCommandError after a single attempt, as "docker compose up failed for
    <project> on <parent>: <docker's output>", so the retry can't mask real
    errors (bad compose file, pull denied, port clash)."""
    monkeypatch.setattr("otto.docker.compose._NETWORK_RACE_RETRY_BACKOFF_S", 0.0)
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]
    call_log: list[str] = []

    async def exec_side_effect(cmd, *_, **__):
        call_log.append(cmd)
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("")
        if "compose" in cmd and " up -d" in cmd:
            return _fail("Error response from daemon: pull access denied for project1-api")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    with pytest.raises(
        HostCommandError,
        match=r"docker compose up failed for otto-\S+ on test3: Error response from daemon: pull",
    ):
        await compose_up(project=project, lab=lab)
    up_cmds = [c for c in call_log if "compose" in c and "up -d" in c]
    assert len(up_cmds) == 1, "a non-transient failure must NOT be retried"


@pytest.mark.asyncio
async def test_compose_up_polls_for_container_id_after_start(tmp_path, monkeypatch):
    """A just-Started container can briefly not appear in `docker ps` on a busy
    daemon; the container-id lookup must poll past that empty first result so
    the service is registered instead of silently skipped (0 containers)."""
    monkeypatch.setattr("otto.docker.compose._CONTAINER_ID_RESOLVE_TIMEOUT_S", LONG_DEADLINE)
    monkeypatch.setattr("otto.docker.compose._CONTAINER_ID_RESOLVE_INTERVAL_S", 0.0)
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]
    resolve_calls = 0

    async def exec_side_effect(cmd, *_, **__):
        nonlocal resolve_calls
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("")  # stack not up yet
        if "compose" in cmd and " up -d" in cmd:
            return _ok()
        if "config" in cmd and "--services" in cmd:
            return _ok("api\n")
        if "label=com.docker.compose.project=" in cmd and "service=" in cmd:
            resolve_calls += 1
            if resolve_calls == 1:
                return _ok("")  # container not yet visible
            return _ok("abc123\n")  # now it appears
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    hosts = await compose_up(project=project, lab=lab)
    assert "api" in hosts, "service must register once the container becomes visible"
    assert hosts["api"].container_id == "abc123"
    assert resolve_calls >= 2, "resolve must poll past the first empty result"


@pytest.mark.asyncio
async def test_compose_up_resolve_gives_up_after_bounded_polls(tmp_path, monkeypatch):
    """Bounded polling (no infinite wait) — and a stack where NOTHING resolves fails.

    The bounded-poll count is the subject; the raise is the point. A stack
    that came up but registered no host used to return {}, which
    `otto docker compose up` printed as "0 container(s) registered" in green, exit 0.
    """
    # A zero budget: one probe, then the wait is over.
    monkeypatch.setattr("otto.docker.compose._CONTAINER_ID_RESOLVE_TIMEOUT_S", 0.0)
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]
    resolve_calls = 0

    async def exec_side_effect(cmd, *_, **__):
        nonlocal resolve_calls
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("")
        if "compose" in cmd and " up -d" in cmd:
            return _ok()
        if "config" in cmd and "--services" in cmd:
            return _ok("api\n")
        if "label=com.docker.compose.project=" in cmd and "service=" in cmd:
            resolve_calls += 1
            return _ok("")  # never visible
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    with pytest.raises(RuntimeError, match="1 service\\(s\\) resolved to a running"):
        await compose_up(project=project, lab=lab)
    assert resolve_calls == 1, "a spent budget must stop the polling"


@pytest.mark.asyncio
async def test_compose_up_still_skips_one_unresolvable_service_among_several(tmp_path, monkeypatch):
    """One service failing to resolve is a warning, not a failure.

    The counterpart to the test above, and the line between them: registering
    SOME hosts is a usable stack, registering NONE is not. Without this, the
    "no hosts" guard could be satisfied by making any unresolved service fatal,
    which would turn a one-shot sidecar into a broken `otto docker compose up`.
    """
    monkeypatch.setattr("otto.docker.compose._CONTAINER_ID_RESOLVE_TIMEOUT_S", 0.0)
    project = _make_project(tmp_path, services=("api", "sidecar"))
    lab = _make_lab()
    parent = lab.hosts["test3"]

    async def exec_side_effect(cmd, *_, **__):
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("")
        if "compose" in cmd and " up -d" in cmd:
            return _ok()
        if "config" in cmd and "--services" in cmd:
            return _ok("api\nsidecar\n")
        if "service=api" in cmd:
            return _ok("cid-api\n")
        if "service=sidecar" in cmd:
            return _ok("")  # never visible
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    hosts = await compose_up(project=project, lab=lab)
    assert set(hosts) == {"api"}


@pytest.mark.asyncio
async def test_compose_down_removes_registered_hosts(tmp_path):
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]
    parent.exec.return_value = _ok()  # type: ignore[union-attr]

    # Pre-populate with a fake registered container host.
    fake = DockerContainerHost(
        parent=parent,
        container_id="cid",
        project="project1",
        service="api",
        compose_project="otto-project1-x",
    )
    lab.hosts[fake.id] = fake  # type: ignore[assignment]
    assert fake.id in lab.hosts

    await compose_down(project=project, lab=lab)
    assert fake.id not in lab.hosts


@pytest.mark.asyncio
async def test_compose_down_does_not_emit_the_relative_bind_advisory(tmp_path, caplog):
    """The teardown re-stage passes `warn=False`.

    `compose_down` re-runs `stage_compose_files` only to recover the `-f`
    paths, and staging's own `rm -rf` has already wiped the directory the
    advisory names by the time it could fire -- so on this path it reports a
    loss that has happened, about a stack being torn down. Pinned HERE rather
    than at staging: the `warn` parameter's own test cannot see whether this
    caller passes it.
    """
    project = _make_project(tmp_path)
    (tmp_path / "project1" / "docker" / "compose.yml").write_text(
        "services:\n  api:\n    volumes:\n      - ./data:/var/lib/app\n"
    )
    lab = _make_lab()
    parent = lab.hosts["test3"]
    parent.exec.return_value = _ok()  # type: ignore[union-attr]

    await compose_down(project=project, lab=lab)

    assert "binds the relative source" not in caplog.text


@pytest.mark.asyncio
async def test_composed_does_not_teardown_when_already_running(tmp_path):
    """The default own=False contract — nested users don't yank the stack."""
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]

    async def exec_side_effect(cmd, *_, **__):
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("xyz\n")  # always "up"
        if "config" in cmd and "--services" in cmd:
            return _ok("api\n")
        if "label=com.docker.compose.project=" in cmd and "service=" in cmd:
            return _ok("xyz\n")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]
    parent.exec_orig = parent.exec

    async with composed(project=project, lab=lab):
        pass

    cmds = [c.args[0] for c in parent.exec.call_args_list]  # type: ignore[union-attr]
    assert not any(("compose" in c and " down" in c) for c in cmds), (
        "composed(own=False) must skip teardown when stack was already running"
    )


@pytest.mark.asyncio
async def test_composed_builds_nothing_by_default(tmp_path):
    """composed() shares compose_up's meaning of the default: up builds nothing."""
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]
    call_log: list[str] = []

    async def exec_side_effect(cmd, *_, **__):
        call_log.append(cmd)
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("")
        if "config" in cmd and "--services" in cmd:
            return _ok("api\n")
        if "label=com.docker.compose.project=" in cmd and "service=" in cmd:
            return _ok("abc123\n")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    async with composed(project=project, lab=lab, own=True):
        pass

    assert any(" up -d" in c for c in call_log), "the stack must have come up"
    assert not any("docker build " in c for c in call_log), call_log


@pytest.mark.asyncio
async def test_composed_tears_down_when_own_true(tmp_path):
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]

    async def exec_side_effect(cmd, *_, **__):
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("xyz\n")
        if "config" in cmd and "--services" in cmd:
            return _ok("api\n")
        if "label=com.docker.compose.project=" in cmd and "service=" in cmd:
            return _ok("xyz\n")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    async with composed(project=project, lab=lab, own=True):
        pass

    cmds = [c.args[0] for c in parent.exec.call_args_list]  # type: ignore[union-attr]
    assert any(("compose" in c and " down" in c) for c in cmds), (
        "composed(own=True) must tear down even if stack was already up"
    )


@pytest.mark.asyncio
async def test_composed_teardown_survives_cancellation(tmp_path):
    """A cancel landing during composed()'s finally must not half-tear the
    stack: compose_down still completes, then the cancel re-raises
    (spec: shielded compensating actions)."""
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]

    down_started = asyncio.Event()
    release_down = asyncio.Event()
    down_commands: list[str] = []

    async def exec_side_effect(cmd, *_, **__):
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("xyz\n")
        if "config" in cmd and "--services" in cmd:
            return _ok("api\n")
        if "label=com.docker.compose.project=" in cmd and "service=" in cmd:
            return _ok("xyz\n")
        if "compose" in cmd and " down" in cmd:
            down_started.set()
            await release_down.wait()  # hold the down so a cancel CAN land mid-teardown
            down_commands.append(cmd)
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    inside = asyncio.Event()
    hold_body = asyncio.Event()

    async def flow() -> None:
        async with composed(project=project, lab=lab, own=True):
            inside.set()
            await hold_body.wait()

    task = asyncio.ensure_future(flow())
    await inside.wait()
    task.cancel()  # cancel the body -> finally's compose_down starts
    await down_started.wait()
    task.cancel()  # second cancel lands MID-teardown: compensate must hold it
    await asyncio.sleep(0)
    release_down.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert down_commands, "compose down was torn mid-flight instead of completing"


# ---------------------------------------------------------------------------
# register_stack_hosts — declared users (spec: users = {...})
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_register_stack_hosts_threads_declared_user():
    """A declared service gets its user; an undeclared one stays None.

    Both halves matter: the second is what keeps `users` from becoming a
    blanket default applied to every container in the stack.
    """
    lab = _make_lab()
    parent = lab.hosts["test3"]

    async def exec_side_effect(cmd, *_, **__):
        if "service=api" in cmd:
            return _ok("cid-api\n")
        if "service=db" in cmd:
            return _ok("cid-db\n")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    hosts = await register_stack_hosts(
        lab,
        parent,
        compose_project="l-u-c",
        id_project="uc",
        services=["api", "db"],
        users={"db": "postgres"},
    )

    assert hosts["db"].user == "postgres"
    assert hosts["api"].user is None
    # ...and the lab's copy is the same object, so `otto host <id>` sees it too.
    assert lab.hosts["test3.uc.db"].user == "postgres"


@pytest.mark.asyncio
async def test_register_stack_hosts_without_users_leaves_every_container_unset():
    """The default path (no `users=`) must not invent an identity."""
    lab = _make_lab()
    parent = lab.hosts["test3"]
    parent.exec.side_effect = lambda cmd, *_, **__: _ok("cid\n")  # type: ignore[union-attr]

    hosts = await register_stack_hosts(
        lab, parent, compose_project="l-u-c", id_project="uc", services=["api"]
    )

    assert hosts["api"].user is None


# ---------------------------------------------------------------------------
# register_stack_hosts — mounts (spec: docker-mount-awareness)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_register_stack_hosts_populates_mounts(monkeypatch):
    lab = _make_lab()
    parent = lab.hosts["test3"]
    cid = "c" * 64
    monkeypatch.setattr(
        "otto.docker.compose._resolve_container_id",
        AsyncMock(return_value=cid),
    )
    monkeypatch.setattr(
        "otto.docker.mounts.inspect_mounts",
        AsyncMock(return_value={cid: [Mount(Path("/var/lib/app"), Path("/srv/data"), "bind")]}),
    )
    hosts = await register_stack_hosts(
        lab, parent, compose_project="p", id_project="project1", services=["api"]
    )
    assert hosts["api"].parent_path("/var/lib/app/x") == Path("/srv/data/x")


@pytest.mark.asyncio
async def test_register_stack_hosts_inspects_once_for_the_whole_stack(monkeypatch):
    lab = _make_lab()
    parent = lab.hosts["test3"]
    ids = iter(["d" * 64, "e" * 64])
    monkeypatch.setattr(
        "otto.docker.compose._resolve_container_id",
        AsyncMock(side_effect=lambda *a, **k: next(ids)),
    )
    spy = AsyncMock(return_value={})
    monkeypatch.setattr("otto.docker.mounts.inspect_mounts", spy)
    await register_stack_hosts(
        lab, parent, compose_project="p", id_project="project1", services=["api", "db"]
    )
    spy.assert_awaited_once()
    assert len(spy.await_args.args[1]) == 2


@pytest.mark.asyncio
async def test_register_stack_hosts_skips_inspect_when_nothing_resolved(monkeypatch):
    lab = _make_lab()
    parent = lab.hosts["test3"]
    monkeypatch.setattr("otto.docker.compose._resolve_container_id", AsyncMock(return_value=""))
    spy = AsyncMock(return_value={})
    monkeypatch.setattr("otto.docker.mounts.inspect_mounts", spy)
    with pytest.raises(HostCommandError, match="none of compose stack"):
        await register_stack_hosts(
            lab, parent, compose_project="p", id_project="project1", services=["api"]
        )
    spy.assert_not_awaited()


# ---------------------------------------------------------------------------
# merge_declared_users
# ---------------------------------------------------------------------------


def test_merge_declared_users_conflict_refused():
    a = DockerCompose(path=Path("a.yml"), services=("db",), users=(("db", "postgres"),))
    b = DockerCompose(path=Path("b.yml"), services=("db",), users=(("db", "root"),))
    with pytest.raises(ValueError, match="conflicting declared users for service 'db'"):
        merge_declared_users([a, b])


def test_merge_declared_users_agreeing_duplicate_ok():
    """The same compose seen twice — or two files naming the same identity —
    is agreement, not a conflict: there is nothing for otto to invent."""
    a = DockerCompose(path=Path("a.yml"), services=("db",), users=(("db", "postgres"),))
    assert merge_declared_users([a, a]) == {"db": "postgres"}


def test_merge_declared_users_unions_across_composes():
    a = DockerCompose(path=Path("a.yml"), services=("db",), users=(("db", "postgres"),))
    b = DockerCompose(path=Path("b.yml"), services=("web",), users=(("web", "1000:1000"),))
    assert merge_declared_users([a, b]) == {"db": "postgres", "web": "1000:1000"}


def test_merge_declared_users_of_nothing_is_empty():
    assert merge_declared_users([]) == {}


# ---------------------------------------------------------------------------
# register_declared_container_hosts
# ---------------------------------------------------------------------------


def test_register_declared_creates_placeholders(tmp_path):
    project = _make_project(tmp_path)
    lab = _make_lab()

    n = register_declared_container_hosts(lab, [project])
    assert n == 1
    placeholder = lab.hosts.get("test3.project1.api")
    assert isinstance(placeholder, DockerContainerHost)
    assert placeholder.container_id == ""  # placeholder marker


def test_register_declared_skips_existing(tmp_path):
    project = _make_project(tmp_path)
    lab = _make_lab()
    register_declared_container_hosts(lab, [project])  # first registration
    n2 = register_declared_container_hosts(lab, [project])  # second
    assert n2 == 0  # nothing new


def test_register_declared_noop_without_capable_hosts(tmp_path):
    project = _make_project(tmp_path)
    lab = Lab(name="empty")  # no hosts at all
    n = register_declared_container_hosts(lab, [project])
    assert n == 0


def test_register_declared_legacy_walk_registers_under_the_ranked_parent_only():
    """A project with `[[docker.composes]]` and no use-cases follows the lab's one
    rule too: two docker-capable hosts, one ranked, and the placeholder sits
    under the ranked one alone — never under every capable host."""
    lab = _make_lab()
    other = _wire_parent_mock(_capable_host("test1", ne="test1"))
    other.docker_priority = 5
    lab.hosts[other.id] = other
    project = _uc_project("a", composes=[_core_compose()])  # composes, no use-cases

    assert register_declared_container_hosts(lab, [project]) == 1
    assert "test1.a.api" in lab.hosts
    assert "test3.a.api" not in lab.hosts


def test_register_declared_legacy_walk_a_tied_lab_registers_nothing():
    """The rule refuses (two docker-capable hosts, no ranking): the legacy walk
    registers nothing and raises nothing."""
    lab = _make_lab()
    other = _wire_parent_mock(_capable_host("test1", ne="test1"))
    lab.hosts[other.id] = other
    project = _uc_project("a", composes=[_core_compose()])

    assert register_declared_container_hosts(lab, [project]) == 0
    assert not any(isinstance(h, DockerContainerHost) for h in lab.hosts.values())


def test_placeholder_id_collision_with_different_host_is_rejected(tmp_path):
    """A genuinely colliding placeholder — a DIFFERENT host already
    registered under the exact id a new placeholder would take — is
    rejected by Lab.add_host, not silently overwritten.

    register_declared_container_hosts's own `if placeholder.id in
    lab.hosts: continue` guard never reaches add_host for this case (it
    treats any existing entry, ours or otherwise, as "already handled"),
    so this exercises add_host directly — the safety net that compose_up's
    own explicit pop-then-add (see test_compose_up_second_call_reregisters_
    without_raising) deliberately routes around only for ITS OWN
    re-registrations.
    """
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]

    placeholder = DockerContainerHost(
        parent=parent,
        container_id="",
        project=project.name,
        service="api",
        compose_project=get_user_compose_project(project_name=project.name),
    )

    # A pre-existing, unrelated host occupying the exact id the placeholder
    # would take.
    existing = MagicMock()
    existing.id = placeholder.id
    lab.hosts[placeholder.id] = existing

    with pytest.raises(LabRepositoryError, match=re.escape(placeholder.id)):
        lab.add_host(placeholder)

    # The unrelated host must survive untouched — no silent overwrite.
    assert lab.hosts[placeholder.id] is existing


def test_register_declared_legacy_placeholder_carries_declared_user():
    """The legacy composes walk threads `users` onto its placeholders too, so
    an `otto host <id>` against a not-yet-up container already knows which
    identity it will act as."""
    lab = _make_lab()
    project = _uc_project("a", composes=[_core_compose(users=(("api", "postgres"),))])

    assert register_declared_container_hosts(lab, [project]) == 1

    placeholder = lab.hosts["test3.a.api"]
    assert isinstance(placeholder, DockerContainerHost)
    assert placeholder.user == "postgres"


def _two_composes(users_a: tuple = (), users_b: tuple = ()) -> list[DockerCompose]:
    """Two compose entries that BOTH declare service `db` — the shape a
    cross-compose users disagreement (or a split declaration) needs."""
    return [
        DockerCompose(path=Path("docker/a.yml"), name="acore", services=("db",), users=users_a),
        DockerCompose(path=Path("docker/b.yml"), name="bcore", services=("db",), users=users_b),
    ]


def test_register_declared_legacy_placeholder_reads_the_merged_map_not_one_compose():
    """The user may be declared by the SECOND compose to name the service.

    Reading each entry's own `users` inside the loop would make the first
    compose win (the duplicate-id skip discards the later placeholder), so
    this container would come back unset while `compose_up` — which merges —
    gave it `postgres`. The two must not disagree.
    """
    lab = _make_lab()
    project = _uc_project("a", composes=_two_composes(users_b=(("db", "postgres"),)))

    assert register_declared_container_hosts(lab, [project]) == 1
    assert lab.hosts["test3.a.db"].user == "postgres"


def test_register_declared_legacy_conflicting_users_refuse():
    """Same gate as `compose_up` on the same project: a cross-compose
    disagreement refuses rather than silently first-winning."""
    lab = _make_lab()
    project = _uc_project(
        "a", composes=_two_composes(users_a=(("db", "postgres"),), users_b=(("db", "root"),))
    )

    with pytest.raises(ValueError, match="conflicting declared users for service 'db'"):
        register_declared_container_hosts(lab, [project])


def test_register_declared_legacy_placeholder_without_users_is_unset():
    lab = _make_lab()
    project = _uc_project("a", composes=[_core_compose()])

    assert register_declared_container_hosts(lab, [project]) == 1
    assert lab.hosts["test3.a.api"].user is None


def _merged_lab_with_stamped_parent() -> Lab:
    """A COMPOSITE lab ("a+b") whose docker-capable parent came from component "a".

    The hostile condition, injected rather than inherited: the lab a container
    is registered into no longer names any single component, so a container
    stamped from the lab (``Lab.add_host``'s backstop) says "a+b" — a name no
    ``lab_patterns`` entry fullmatches.

    The parent's ``lab_info`` carries a non-empty ``metadata`` table on purpose:
    it is the only way a container that ALIASES the parent's record can be told
    apart from one that copies it.
    """
    lab_a = Lab(name="a")
    parent = _wire_parent_mock(_capable_host())
    parent.source_lab = "a"
    parent.lab_info = LabInfo(name="a", metadata={"k": 1})
    lab_a.add_host(parent)

    merged = lab_a + Lab(name="b")
    assert merged.name == "a+b"
    return merged


def test_declared_container_inherits_its_parents_lab_not_the_composite(tmp_path):
    """A placeholder container is attributed to its parent's lab, not the merge's name."""
    project = _make_project(tmp_path)
    lab = _merged_lab_with_stamped_parent()
    parent = lab.hosts["test3"]

    assert register_declared_container_hosts(lab, [project]) == 1

    (container,) = [h for h in lab.hosts.values() if isinstance(h, DockerContainerHost)]
    assert container.source_lab == "a"
    assert container.lab_info.name == "a"
    # ...and it must COPY that record, never alias it. ``LabInfo`` is frozen but
    # the dict behind ``metadata`` is not, so a shared table would make one
    # container's write visible on its parent and on every sibling container.
    container.lab_info.metadata["k"] = 99
    assert parent.lab_info.metadata == {"k": 1}


# ---------------------------------------------------------------------------
# product / dev-tool ingest on container hosts (spec 2026-09-16 §13)
# ---------------------------------------------------------------------------


def test_placeholders_receive_product_ingest(tmp_path):
    """Spec 2026-09-16 §13: a container host is a host — providers and
    [[products]] see it. Kills: compose-built hosts skipping apply_providers."""
    seen: list[str] = []

    def provider(host):
        seen.append(host.id)
        if getattr(host, "service", "") != "api":
            return None
        return [_IngestProduct(artifact=Path("/a"), name="api")]

    project = _make_project(tmp_path)
    lab = _make_lab()
    with _product_provider(provider):
        register_declared_container_hosts(lab, [project])

    placeholder = lab.hosts["test3.project1.api"]
    assert [p.name for p in placeholder.products] == ["api"]
    # The chokepoint's finishing pass ran, not just the provider loop.
    assert placeholder.products[0].cov_dir == "/tmp/api"
    # The provider judged the CONTAINER, by its own id — not its parent.
    assert "test3.project1.api" in seen


def test_declared_product_entry_matches_a_container_host(tmp_path, monkeypatch):
    """A `[[products]]` match table naming a container's id attaches there:
    the declared seam runs at the same chokepoint the providers do."""
    entry = DeclaredEntry(
        name="api",
        kind="toy",
        seam="products",
        owner="declrepo",
        base_dir=Path("/proj"),
        match={"id": "test3.project1.api"},
    )
    product_mod.register_product_kind(
        "toy", lambda e, host: _IngestProduct(artifact=Path("/a"), name=e.name)
    )
    monkeypatch.setattr(product_mod, "declared_for_host", lambda host, seam_attr: [entry])

    project = _make_project(tmp_path)
    lab = _make_lab()
    register_declared_container_hosts(lab, [project])

    placeholder = lab.hosts["test3.project1.api"]
    assert [(p.name, p.owner, p.cov_dir) for p in placeholder.products] == [
        ("api", "declrepo", "/tmp/api")
    ]


def test_container_host_refuses_a_product_whose_name_is_not_a_path_segment(tmp_path):
    """The chokepoint's name validation covers containers too, and the refusal
    names the container carrying the bad product — a run tree cannot nest."""
    project = _make_project(tmp_path)
    lab = _make_lab()

    with (
        _product_provider(lambda h: [_IngestProduct(artifact=Path("/a"), name="bad/name")]),
        pytest.raises(
            ValueError, match=re.escape("host test3.project1.api: product name 'bad/name'")
        ),
    ):
        register_declared_container_hosts(lab, [project])


def test_legacy_walk_placeholder_receives_product_ingest():
    """The composes-only walk runs the chokepoint too.

    Its own test, because a project declaring `[[docker.use_cases]]` (what
    `_make_project` builds) takes the use-case branch INSTEAD — so every other
    ingest test here exercises the sibling walk, and deleting this branch's
    `apply_providers` call would leave them all green.
    """
    lab = _make_lab()
    project = _uc_project("a", composes=[_core_compose()])  # no fragments: the legacy branch

    with _product_provider(lambda h: [_IngestProduct(artifact=Path("/a"), name="api")]):
        assert register_declared_container_hosts(lab, [project]) == 1

    placeholder = lab.hosts["test3.a.api"]
    assert [p.name for p in placeholder.products] == ["api"]
    assert placeholder.products[0].cov_dir == "/tmp/api"


def test_ingest_runs_after_the_source_lab_stamp(tmp_path, monkeypatch):
    """Ingest must run AFTER `source_lab` is stamped, or the §5 project-targeting
    gate cannot judge the container.

    An UNSTAMPED host (`source_lab == ""`) takes `apply_product_providers`'
    not-judged carve-out and admits every provider, so a call placed above the
    stamp would silently hang another lab's products on this container. The
    parent here comes from component "a" of a composite lab, and the two
    providers are owned by projects declared for DIFFERENT labs: only the "a" one
    may attach. Kills: ingest hoisted above the stamp at any of the three sites.
    """
    scopes = {
        "bench": ProjectScopeConfig([re.compile("a")], [re.compile(".*")]),
        "elsewhere": ProjectScopeConfig([re.compile("b")], [re.compile(".*")]),
    }
    monkeypatch.setattr(declared_mod, "scope_for_project", scopes.get)

    project = _make_project(tmp_path)
    lab = _merged_lab_with_stamped_parent()  # parent.source_lab == "a", lab.name == "a+b"

    with (
        registering_project("bench"),
        _product_provider(lambda h: [_IngestProduct(artifact=Path("/a"), name="api")]),
        registering_project("elsewhere"),
        _product_provider(lambda h: [_IngestProduct(artifact=Path("/a"), name="offlab")]),
    ):
        assert register_declared_container_hosts(lab, [project]) == 1

    placeholder = lab.hosts["test3.project1.api"]
    assert placeholder.source_lab == "a"
    # "offlab" would be here too had the gate seen an unstamped host.
    assert [p.name for p in placeholder.products] == ["api"]


# ---------------------------------------------------------------------------
# register_declared_container_hosts — use-case branch (spec §9)
# ---------------------------------------------------------------------------


def _uc_project(name: str, *fragments: DockerUseCase, composes: tuple = ()) -> Project:
    """A use-case-declaring project table, in the shape register_declared_container_hosts reads."""
    return fake_project(
        name, docker_settings=SimpleNamespace(use_cases=tuple(fragments), composes=tuple(composes))
    )


def _uc_frag(name: str = "integration", **kw: object) -> DockerUseCase:
    defaults: dict = {
        "composes": ("core",),
        "provides": None,
        "priority": 0,
        "env": {},
        "pass_env": (),
    }
    defaults.update(kw)
    return DockerUseCase(name=name, **defaults)  # type: ignore[arg-type]


def _core_compose(services: tuple = ("api",), users: tuple = ()) -> DockerCompose:
    return DockerCompose(path=Path("docker/core.yml"), name="core", services=services, users=users)


def test_register_declared_use_case_project_synthesizes_usecase_ids():
    """Spec §9: a use-case project's placeholders carry <parent>.<usecase>.<service>,
    never <parent>.<project>.<service>, and their ``project`` names the use-case to
    deploy, which is what the not-running error tells the reader to start."""
    lab = _make_lab()
    project = _uc_project("a", _uc_frag(), composes=[_core_compose()])

    n = register_declared_container_hosts(lab, [project])

    assert n == 1
    placeholder = lab.hosts.get("test3.integration.api")
    assert isinstance(placeholder, DockerContainerHost)
    assert placeholder.container_id == ""
    assert placeholder.project == "integration"
    assert "test3.a.api" not in lab.hosts  # never the legacy project-scoped id
    parent = lab.hosts["test3"]
    assert placeholder.compose_project == use_case_project(parent.source_lab, "integration")


def test_register_declared_use_case_placeholder_carries_declared_user():
    """The use-case walk derives users from the SAME handle resolution that
    produced its services, so a fragment's placeholder carries the identity
    its deployed container will carry."""
    lab = _make_lab()
    project = _uc_project("a", _uc_frag(), composes=[_core_compose(users=(("api", "postgres"),))])

    assert register_declared_container_hosts(lab, [project]) == 1

    assert lab.hosts["test3.integration.api"].user == "postgres"


def test_register_declared_use_case_conflicting_users_refuse():
    """The users merge sits OUTSIDE this walk's `except UseCaseResolutionError`
    soft-skip on purpose: an unresolvable handle is normal here, a fragment
    whose composes name two different identities for one service is a settings
    mistake with no right answer. Moving the merge inside the try would hand
    out placeholders that disagree with the container `deploy` later registers.
    """
    lab = _make_lab()
    project = _uc_project(
        "a",
        _uc_frag(composes=("acore", "bcore")),
        composes=_two_composes(users_a=(("db", "postgres"),), users_b=(("db", "root"),)),
    )

    with pytest.raises(ValueError, match="conflicting declared users for service 'db'"):
        register_declared_container_hosts(lab, [project])


def test_register_declared_use_case_placeholder_without_users_is_unset():
    lab = _make_lab()
    project = _uc_project("a", _uc_frag(), composes=[_core_compose()])

    assert register_declared_container_hosts(lab, [project]) == 1

    assert lab.hosts["test3.integration.api"].user is None


def test_register_declared_use_case_fragment_with_no_declared_services_is_skipped():
    """A `[[docker.composes]]` entry may legitimately declare zero services
    (no `min_length` on that field) — a fragment resolving to none
    contributes no placeholder rather than an empty inner loop being
    mistaken for a bug."""
    lab = _make_lab()
    empty_compose = DockerCompose(path=Path("docker/core.yml"), name="core", services=())
    project = _uc_project("a", _uc_frag(), composes=[empty_compose])

    n = register_declared_container_hosts(lab, [project])

    assert n == 0
    assert not any(hid.startswith("test3.integration.") for hid in lab.hosts)


def test_register_declared_use_case_project_skips_legacy_composes_walk():
    """A project declaring use_cases takes ONLY the use-case branch (spec §9);
    legacy composes-only projects are unaffected (see
    test_register_declared_creates_placeholders)."""
    lab = _make_lab()
    project = _uc_project("a", _uc_frag(), composes=[_core_compose()])

    n = register_declared_container_hosts(lab, [project])

    assert n == 1  # exactly the use-case placeholder, no legacy duplicate
    assert "test3.a.api" not in lab.hosts


def test_register_declared_use_case_fragment_with_an_unknown_handle_is_skipped():
    """Placeholders are best-effort (spec §9): a fragment naming a compose
    handle its project does not define contributes no placeholder, but a sibling
    fragment of the same project still registers."""
    lab = _make_lab()
    project = _uc_project(
        "a",
        _uc_frag(name="integration"),
        _uc_frag(name="ghost-uc", composes=("nope",)),
        composes=[_core_compose()],
    )

    n = register_declared_container_hosts(lab, [project])

    assert n == 1
    assert "test3.integration.api" in lab.hosts
    assert not any(hid.startswith("test3.ghost-uc.") for hid in lab.hosts)


def test_register_declared_use_case_a_tied_lab_registers_nothing_and_raises_nothing():
    """The rule refuses (two docker-capable hosts, no ranking): no placeholder
    is registered and the walk stays silent (spec §7)."""
    lab = _make_lab()
    other = _wire_parent_mock(_capable_host("test1", ne="test1"))
    lab.hosts[other.id] = other
    project = _uc_project("a", _uc_frag(), composes=[_core_compose()])

    assert register_declared_container_hosts(lab, [project]) == 0
    assert not any(".integration." in hid for hid in lab.hosts)


def test_register_declared_use_case_a_ranked_lab_registers_under_the_ranked_parent():
    lab = _make_lab()
    other = _wire_parent_mock(_capable_host("test1", ne="test1"))
    other.docker_priority = 5
    lab.hosts[other.id] = other
    project = _uc_project("a", _uc_frag(), composes=[_core_compose()])

    assert register_declared_container_hosts(lab, [project]) == 1
    assert "test1.integration.api" in lab.hosts
    assert not any(hid.startswith("test3.integration.") for hid in lab.hosts)


def test_register_declared_use_case_skips_existing():
    """Second call is a no-op, matching the legacy walk's own guard — and
    it is THIS branch's guard doing it: `Lab.add_host` raises on a
    duplicate id, so deleting the `if placeholder.id in lab.hosts: continue`
    guard turns this red (verified by mutation)."""
    lab = _make_lab()
    project = _uc_project("a", _uc_frag(), composes=[_core_compose()])

    n1 = register_declared_container_hosts(lab, [project])
    n2 = register_declared_container_hosts(lab, [project])

    assert (n1, n2) == (1, 0)
    assert [h for h in lab.hosts if h.startswith("test3.")] == ["test3.integration.api"]


def test_register_declared_use_case_non_resolution_error_propagates():
    """Only UseCaseResolutionError is swallowed (spec §9 best-effort): a
    broader except would eat a genuine bug silently, forever, on every
    otto invocation — this walk runs in cli/invoke.py's preamble."""
    lab = _make_lab()
    project = _uc_project("a", _uc_frag(), composes=[_core_compose()])

    with (
        patch("otto.docker.deployment._declared", side_effect=TypeError("boom")),
        pytest.raises(TypeError, match="boom"),
    ):
        register_declared_container_hosts(lab, [project])


def test_register_declared_use_case_inherits_its_parents_lab_not_the_composite():
    """Same rule as the legacy walk's own test (see
    test_declared_container_inherits_its_parents_lab_not_the_composite): a
    use-case placeholder is attributed to its PARENT's lab, not the merge's
    name, and COPIES the parent's LabInfo rather than aliasing it."""
    project = _uc_project("a", _uc_frag(), composes=[_core_compose()])
    lab = _merged_lab_with_stamped_parent()
    parent = lab.hosts["test3"]

    assert register_declared_container_hosts(lab, [project]) == 1

    (container,) = [h for h in lab.hosts.values() if isinstance(h, DockerContainerHost)]
    assert container.source_lab == "a"
    assert container.lab_info.name == "a"
    container.lab_info.metadata["k"] = 99
    assert parent.lab_info.metadata == {"k": 1}


def test_register_declared_use_case_real_project_registers_under_the_ranked_parent(tmp_path):
    """A project parsed from settings.toml (not a double) registers its use-case
    placeholders under the one parent the lab's rule names — the ranked host."""
    extra = (
        "[[docker.composes]]\n"
        'name = "core"\n'
        'path = "docker/compose.yml"\n'
        'services = ["api"]\n'
        "\n"
        "[[docker.use_cases]]\n"
        'name = "integration"\n'
        'composes = ["core"]\n'
    )
    sut = make_project(
        tmp_path / "a", name="a", extra=extra, files={"docker/compose.yml": "services: {}\n"}
    )
    project = Project(root=sut)

    lab = _make_lab()  # "test3", docker-capable
    lab.hosts["test3"].docker_priority = 5  # type: ignore[union-attr]
    other = _wire_parent_mock(_capable_host("test1", ne="test1"))
    lab.hosts[other.id] = other

    n = register_declared_container_hosts(lab, [project])

    assert n == 1
    assert "test3.integration.api" in lab.hosts
    assert not any(hid.startswith("test1.integration.") for hid in lab.hosts)


@pytest.mark.asyncio
async def test_compose_up_container_inherits_its_parents_lab_not_the_composite(tmp_path):
    """Same rule on the live registration path: parent's lab wins over the composite."""
    project = _make_project(tmp_path)
    lab = _merged_lab_with_stamped_parent()
    parent = lab.hosts["test3"]

    async def exec_side_effect(cmd, *_, **__):
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("xyz\n")  # stack IS up
        if "config" in cmd and "--services" in cmd:
            return _ok("api\n")
        if "label=com.docker.compose.project=" in cmd and "service=" in cmd:
            return _ok("abc111\n")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    hosts = await compose_up(project=project, lab=lab, build=False)

    assert hosts["api"].source_lab == "a"
    assert hosts["api"].lab_info.name == "a"
    # Same copy-not-alias rule on the live registration path (see the
    # placeholder test): the parent's ``metadata`` table must stay its own.
    hosts["api"].lab_info.metadata["k"] = 99
    assert parent.lab_info.metadata == {"k": 1}


def _make_bare_project(tmp: Path, *, name: str = "bare1") -> Project:
    """Build a project with NO [[docker.composes]] entries."""
    return Project(root=make_project(tmp / name, name=name))


# ---------------------------------------------------------------------------
# get_container_host
# ---------------------------------------------------------------------------


def test_get_container_host_success(tmp_path):
    """Returns the DockerContainerHost when found by id."""
    parent = _wire_parent_mock(_capable_host())
    container = DockerContainerHost(
        parent=parent,
        container_id="abc123",
        project="project1",
        service="api",
        compose_project="otto-project1-user",
    )
    fake_lab = Lab(name="test")
    fake_lab.hosts[container.id] = container  # type: ignore[assignment]

    with active_context(fake_lab):
        result = get_container_host(container.id)
    assert result is container


def test_get_container_host_missing_raises(tmp_path):
    """Raises KeyError when the host_id is not in the lab."""
    fake_lab = Lab(name="test")
    with active_context(fake_lab), pytest.raises(KeyError):
        get_container_host("does_not_exist")


def test_get_container_host_wrong_type_raises(tmp_path):
    """Raises KeyError when the host exists but is not a DockerContainerHost."""
    parent = _wire_parent_mock(_capable_host())
    fake_lab = Lab(name="test")
    fake_lab.hosts[parent.id] = parent  # a UnixHost, not a DockerContainerHost
    with active_context(fake_lab), pytest.raises(KeyError):
        get_container_host(parent.id)


# ---------------------------------------------------------------------------
# compose_up — error branches
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_compose_up_no_composes_raises(tmp_path):
    """Raises ValueError when the project has no [[docker.composes]] entries."""
    project = _make_bare_project(tmp_path)
    lab = _make_lab()
    with pytest.raises(ValueError, match=r"no .*composes"):
        await compose_up(project=project, lab=lab)


@pytest.mark.asyncio
async def test_compose_up_build_failure_raises(tmp_path):
    """Raises RuntimeError when build_images returns a failed status for an image."""
    project = _make_project(tmp_path)
    lab = _make_lab()

    # build_images returns dict[str, ImageBuild]; a non-ok build trips the branch
    fake_results = {
        "api": ImageBuild(
            "api",
            [],
            None,
            CommandResult(
                status=Status.Failed, output="push access denied", command="docker build", retcode=1
            ),
        )
    }

    with (
        patch("otto.docker.build.build_images", new=AsyncMock(return_value=fake_results)),
        # Matches the PAYLOAD, not just the prefix: a value/msg inversion
        # would still produce "build for image 'api' failed before compose
        # up: " and pass a prefix-only match.
        pytest.raises(RuntimeError, match="push access denied"),
    ):
        await compose_up(project=project, lab=lab, build=True)


# ---------------------------------------------------------------------------
# _project_parent_host — error branches
# ---------------------------------------------------------------------------


def test_project_parent_host_no_candidate_raises():
    """No parent= and no docker-capable host in the lab: the rule refuses."""
    lab = Lab(name="test")

    with pytest.raises(DockerVerbError, match="is marked docker_capable") as exc:
        _project_parent_host(lab, parent=None)
    assert exc.value.field == "parent"


def test_project_parent_host_non_unixhost_raises():
    """A host that is not a UnixHost is not a docker parent: the rule refuses it."""
    lab = _make_lab()

    # Install a non-UnixHost under the id "weird"
    weird = MagicMock()
    weird.id = "weird"
    lab.hosts["weird"] = weird

    with pytest.raises(DockerVerbError, match="'weird' is not a docker-capable unix host") as exc:
        _project_parent_host(lab, parent="weird")
    assert exc.value.field == "parent"


# ---------------------------------------------------------------------------
# compose_down — error branches
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_tear_down_that_could_not_stage_ran_no_command_to_an_end(tmp_path, monkeypatch):
    async def cannot_stage(*_args, **_kwargs):
        raise RuntimeError("1 ann")

    monkeypatch.setattr("otto.docker.staging.stage_compose_files", cannot_stage)
    result = await compose_down(project=_make_project(tmp_path), lab=_make_lab())
    assert (result.status, result.retcode, result.output) == (Status.Failed, 1, "1 ann")  # as today
    assert not ran_to_its_end(result)
    assert parsed_result(result, Row) is result


@pytest.mark.asyncio
async def test_compose_down_no_composes_skipped(tmp_path):
    """Returns a Skipped CommandResult immediately when the project has no composes."""
    project = _make_bare_project(tmp_path)
    lab = _make_lab()
    result = await compose_down(project=project, lab=lab)
    assert result.status is Status.Skipped
    assert result.retcode == -1  # never ran


@pytest.mark.asyncio
async def test_compose_down_failure_logs_error(tmp_path, caplog):
    """Logs an ERROR containing 'compose down failed' when the down command fails."""
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]

    async def exec_side_effect(cmd, *_, **__):
        # stage_compose_files uses mkdir/rm calls that should succeed
        if "compose" in cmd and " down" in cmd:
            return _fail("down boom")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    with caplog.at_level(logging.ERROR):
        result = await compose_down(project=project, lab=lab)

    assert any("compose down failed" in r.message for r in caplog.records)
    # The function returns the failed CommandResult — verify it didn't raise and
    # the failure path is confirmed by the returned value
    assert result.status is Status.Failed


@pytest.mark.asyncio
async def test_compose_down_failure_relays_dockers_output_verbatim(tmp_path, caplog):
    """docker's own output reaches every sink as docker printed it (#697).

    The record does not opt in to Rich markup, so the console and both
    log files show its message as written.
    """
    from tests._fixtures.log_text import shown

    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]
    output = "Error: image:[sha256:abc] [red]in use[/red] [/x]"

    async def exec_side_effect(cmd, *_, **__):
        if "compose" in cmd and " down" in cmd:
            return _fail(output)
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    with caplog.at_level(logging.ERROR):
        await compose_down(project=project, lab=lab)

    rendered = [shown(r) for r in caplog.records]
    assert any(
        r.startswith("[docker] compose down failed for otto-project1")
        and r.endswith(f" on test3: {output}")
        for r in rendered
    ), rendered


@pytest.mark.asyncio
async def test_compose_down_swallows_host_close_error(tmp_path):
    """Does NOT propagate when a registered container host's close() raises."""
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]

    # Wire down command to succeed so we reach the host-close loop
    parent.exec.return_value = _ok()  # type: ignore[union-attr]

    # Register a container host under this parent + project whose close() raises
    noisy = DockerContainerHost(
        parent=parent,
        container_id="cid99",
        project=project.name,
        service="api",
        compose_project="otto-project1-x",
    )
    noisy.close = AsyncMock(side_effect=Exception("close exploded"))  # type: ignore[method-assign]
    lab.hosts[noisy.id] = noisy  # type: ignore[assignment]

    # Must NOT propagate the Exception from close()
    result = await compose_down(project=project, lab=lab)
    # Prove the close() branch was actually exercised (not just skipped)
    noisy.close.assert_called_once()
    # down command succeeded, so the returned result is Success
    assert result.status is Status.Success


# ---------------------------------------------------------------------------
# Absorbed failures: every one either fails loud or says so out loud
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_compose_up_fails_when_services_cannot_be_listed_and_none_declared(tmp_path):
    """The worst shape in the module: a failed stack reported as success.

    With no declared services, a failed `config --services` left `services`
    empty, the registration loop never ran, and compose_up returned {} —
    which `otto docker compose up` prints as "0 container(s) registered", exit 0.
    """
    project = _make_project(tmp_path, services=())
    lab = _make_lab()
    parent = lab.hosts["test3"]

    async def exec_side_effect(cmd, *_, **__):
        if "config" in cmd and "--services" in cmd:
            return _fail("cannot connect to the docker daemon")
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    with pytest.raises(RuntimeError, match="declares none of its own"):
        await compose_up(project=project, lab=lab)


@pytest.mark.asyncio
async def test_compose_up_only_warns_when_the_cross_check_fails(tmp_path, caplog):
    """With services declared, the live listing is a cross-check, not the source.

    Losing it must cost a warning rather than the stack — the declared list is
    authoritative, so registration can proceed on it alone.
    """
    project = _make_project(tmp_path, services=("api",))
    lab = _make_lab()
    parent = lab.hosts["test3"]

    async def exec_side_effect(cmd, *_, **__):
        if "config" in cmd and "--services" in cmd:
            return _fail("daemon hiccup")
        if "label=com.docker.compose.project=" in cmd and "service=" in cmd:
            return _ok("cid-api\n")
        if "label=com.docker.compose.project=" in cmd:
            return _ok("")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    with caplog.at_level(logging.WARNING, logger="otto.docker.compose"):
        hosts = await compose_up(project=project, lab=lab)

    assert set(hosts) == {"api"}
    assert any(
        "cross-check" in r.message
        and r.levelno == logging.WARNING
        and r.name == "otto.docker.compose"
        for r in caplog.records
    ), caplog.text


@pytest.mark.asyncio
async def test_stack_already_up_reports_unknown_rather_than_no(caplog):
    """An unanswerable `docker ps` is not the same as "nobody had it".

    Three states rather than a raise, because the two callers want opposite
    things: compose_up treats unknown as "not up" and runs the convergent
    `up -d` (a wrong guess costs nothing there), while composed() cannot
    guess at all — see the two tests below.
    """
    parent = _wire_parent_mock(_capable_host())
    parent.exec.return_value = _fail("cannot connect to the docker daemon")  # type: ignore[union-attr]

    with caplog.at_level(logging.WARNING, logger="otto.docker.compose"):
        assert await _stack_already_up(parent, "otto-project1-vagrant") is None
    assert any(
        "could not tell whether" in r.message and r.levelno == logging.WARNING
        for r in caplog.records
    ), caplog.text


@pytest.mark.asyncio
async def test_composed_refuses_to_guess_whose_stack_it_is(tmp_path):
    """`composed(own=False)` cannot honour its contract on an unknown answer.

    It tears down only what it brought up; unknown read as "nobody had it"
    means the teardown yanks a stack an outer fixture is holding — precisely
    what the docstring promises not to do.
    """
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]

    async def exec_side_effect(cmd, *_, **__):
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _fail("cannot connect to the docker daemon")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    with pytest.raises(RuntimeError, match="cannot tell whether"):
        async with composed(project=project, lab=lab):
            pass


@pytest.mark.asyncio
async def test_composed_does_not_even_probe_when_it_owns_the_stack(tmp_path):
    """`own=True` discards the answer, so it must not be paid for — or fail on.

    The gate is `if own or not was_up`, so with own=True the probe's value is
    dead. Failing the whole flow on a transient `docker ps` for a value nobody
    reads is the shape this sweep is supposed to remove, not add.
    """
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]
    project_probes = 0

    async def exec_side_effect(cmd, *_, **__):
        nonlocal project_probes
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            project_probes += 1
            return _fail("cannot connect to the docker daemon")
        if "config" in cmd and "--services" in cmd:
            return _ok("api\n")
        if "service=api" in cmd:
            return _ok("cid-api\n")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    async with composed(project=project, lab=lab, own=True) as hosts:
        assert set(hosts) == {"api"}
    # compose_up's own probe still runs (unknown -> convergent `up -d`), but
    # composed() adds none of its own.
    assert project_probes == 1, "composed(own=True) must not probe for a value it discards"


@pytest.mark.asyncio
async def test_stage_image_context_fails_when_the_dir_cannot_be_prepared(tmp_path):
    """`rm -rf && mkdir` is the invariant "no leftovers", and it was unchecked.

    `&&` means a failed rm skips the mkdir silently, and the later `tar -xf`
    OVERLAYS rather than replaces — so docker build would see a context still
    holding a file the user deleted locally and produce an image that
    carries a file the user already deleted.
    """
    from otto.config.scope import DockerImage
    from otto.docker.staging import stage_image_context

    df = tmp_path / "Dockerfile"
    df.write_text("FROM alpine\n")
    image = DockerImage(name="api", dockerfile=df, context=tmp_path)
    parent = _wire_parent_mock(_capable_host())

    async def exec_side_effect(cmd, *_, **__):
        if cmd.startswith("rm -rf "):
            return _fail("permission denied")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    with pytest.raises(RuntimeError, match="prepare the build-context dir"):
        await stage_image_context(parent, "project1", image)


@pytest.mark.asyncio
async def test_stage_compose_files_fails_when_the_dir_cannot_be_prepared(tmp_path):
    """Same unchecked wipe-and-recreate, compose side."""
    from otto.docker.staging import stage_compose_files

    compose_path = tmp_path / "compose.yml"
    compose_path.write_text("services: {}\n")
    compose = _make_project(tmp_path / "r", services=("api",)).docker_settings.composes[0]
    parent = _wire_parent_mock(_capable_host())

    async def exec_side_effect(cmd, *_, **__):
        if cmd.startswith("rm -rf "):
            return _fail("read-only filesystem")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    with pytest.raises(RuntimeError, match="prepare the compose staging dir"):
        await stage_compose_files(parent, "otto-project1", [compose])


@pytest.mark.asyncio
async def test_stage_compose_files_fails_when_a_numbered_subdir_cannot_be_made(tmp_path):
    """The per-file `mkdir -p` was discarded too; a failure here means the
    subsequent `put` lands somewhere unintended or not at all."""
    from otto.docker.staging import stage_compose_files

    compose = _make_project(tmp_path / "r", services=("api",)).docker_settings.composes[0]
    parent = _wire_parent_mock(_capable_host())

    async def exec_side_effect(cmd, *_, **__):
        if cmd.startswith("mkdir -p ") and cmd.rstrip().endswith("/0"):
            return _fail("no space left on device")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    with pytest.raises(RuntimeError, match="failed to create"):
        await stage_compose_files(parent, "otto-project1", [compose])


@pytest.mark.asyncio
async def test_compose_up_rolls_back_a_stack_it_started_before_raising(tmp_path):
    """Failing loud must not be worse than the silent {} it replaced.

    Every raise in compose_up happens AFTER `up -d`, and no caller can clean
    up what it never received: `composed()` arms its try/finally only on a
    successful return. The old silent {} was accidentally safe there — it
    entered the try and tore the stack down — so raising without a rollback
    would strand a definitely-running stack.
    """
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]
    downs = 0

    async def exec_side_effect(cmd, *_, **__):
        nonlocal downs
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("")  # not already up -> WE bring it up
        if "config" in cmd and "--services" in cmd:
            return _ok("api\n")
        if "service=api" in cmd:
            return _ok("")  # never resolves -> the "no hosts" raise
        if "compose" in cmd and " down" in cmd:
            downs += 1
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    with pytest.raises(RuntimeError, match="resolved to a running container"):
        await compose_up(project=project, lab=lab)
    assert downs == 1, "a stack compose_up started must not survive its own failure"


@pytest.mark.asyncio
async def test_compose_up_does_not_roll_back_someone_elses_stack(tmp_path):
    """The other half of the rollback rule: only tear down what WE started."""
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]
    downs = 0

    async def exec_side_effect(cmd, *_, **__):
        nonlocal downs
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("existing-cid\n")  # already up: someone else's
        if "config" in cmd and "--services" in cmd:
            return _ok("api\n")
        if "service=api" in cmd:
            return _ok("")
        if "compose" in cmd and " down" in cmd:
            downs += 1
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    with pytest.raises(RuntimeError, match="resolved to a running container"):
        await compose_up(project=project, lab=lab)
    assert downs == 0, "a stack that was already up belongs to whoever brought it up"


@pytest.mark.asyncio
async def test_compose_up_fails_when_the_stack_names_no_services_at_all(tmp_path):
    """`services: {}` with nothing declared: up, and nothing to register."""
    project = _make_project(tmp_path, services=())
    lab = _make_lab()
    parent = lab.hosts["test3"]

    async def exec_side_effect(cmd, *_, **__):
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("")
        if "config" in cmd and "--services" in cmd:
            return _ok("   \n")  # succeeds, lists nothing
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    # ValueError: nothing on the parent failed — the compose file declares no
    # services, the same class of refusal as _project_parent_host's own raises.
    with pytest.raises(ValueError, match="names no services"):
        await compose_up(project=project, lab=lab)


@pytest.mark.asyncio
async def test_compose_down_returns_a_failure_when_staging_cannot_be_prepared(tmp_path):
    """compose_down's contract is that a failed tear-down is RETURNED.

    Staging now raises, and letting that propagate would stop
    `otto docker compose down` mid-sweep with the remaining projects still up — and,
    inside `composed()`'s finally, replace the body's real exception with
    teardown noise.
    """
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]

    async def exec_side_effect(cmd, *_, **__):
        if cmd.startswith("rm -rf "):
            return _fail("read-only file system")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]

    result = await compose_down(project=project, lab=lab)
    assert not result.is_ok
    assert "read-only file system" in result.output


@pytest.mark.asyncio
async def test_unregister_tolerates_a_concurrent_pop_of_a_snapshotted_id(caplog):
    """`await host.close()` yields, so a peer teardown can pop the next id first.

    The hostile condition is INJECTED (the first host's close pops the second
    out of the lab) rather than waited for: closing a `None` would turn a
    benign race into an AttributeError inside a best-effort sweep.

    The ``caplog`` assertion is load-bearing: without it, a mutation that
    deletes the ``if host is not None:`` guard still passes every assertion
    above it — the injected race already popped ``second`` out of
    ``lab.hosts``, so ``second.close.assert_not_awaited()`` holds regardless,
    and calling ``None.close()`` raises an ``AttributeError`` the surrounding
    ``except Exception`` below swallows into a warning rather than a crash.
    """
    lab = _make_lab()
    parent = lab.hosts["test3"]
    first = _container_host(parent, "integration", "api")
    second = _container_host(parent, "integration", "db")
    lab.hosts[first.id] = first
    lab.hosts[second.id] = second

    async def _close_and_race():
        lab.hosts.pop(second.id, None)  # a peer teardown got there first

    first.close = AsyncMock(side_effect=_close_and_race)

    with caplog.at_level(logging.WARNING, logger="otto.docker.compose"):
        removed = await unregister_container_hosts(lab, "test3.integration.")

    assert removed == [first.id, second.id]
    assert first.id not in lab.hosts
    assert second.id not in lab.hosts
    second.close.assert_not_awaited()
    assert "error closing container host" not in caplog.text


@pytest.mark.asyncio
async def test_compose_up_build_dry_run_refuses_a_missing_dockerfile(tmp_path):
    """``otto -n ... compose up --build``: settled from config, so a dry run refuses too (#674)."""
    from otto.docker.build import DockerImageConfigError

    project = _make_project(tmp_path)
    (tmp_path / "project1" / "docker" / "Dockerfile").unlink()
    lab = _make_lab()
    parent = lab.hosts["test3"]
    with (
        active_context(lab=lab, dry_run=True),
        pytest.raises(DockerImageConfigError, match="dockerfile not found") as caught,
    ):
        await compose_up(project=project, lab=lab, build=True)
    assert "\n" not in str(caught.value)
    assert parent.exec.await_count == 0


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        pytest.param(
            lambda: compose_command(
                "p", "up", "-d", "--remove-orphans", files=["/a.yml", "/b c.yml"]
            ),
            "docker compose -p p -f /a.yml -f '/b c.yml' up -d --remove-orphans",
            id="compose_up",
        ),
        pytest.param(
            lambda: compose_command("p", "config", "--services", files=["/a.yml"]),
            "docker compose -p p -f /a.yml config --services",
            id="config",
        ),
        pytest.param(
            lambda: compose_command(
                "a b",
                "up",
                "-d",
                "--remove-orphans",
                "--pull",
                "x;y",
                "svc one",
                files=[Path("/s/c.yml")],
                launcher=Path("/s/otto-env.sh"),
            ),
            "sh /s/otto-env.sh docker compose -p 'a b' -f /s/c.yml "
            "up -d --remove-orphans --pull 'x;y' 'svc one'",
            id="deploy-up-under-the-launcher-quoted",
        ),
        pytest.param(
            lambda: compose_command("p", "down", "--remove-orphans", "--timeout", "1"),
            "docker compose -p p down --remove-orphans --timeout 1",
            id="down",
        ),
        pytest.param(
            lambda: compose_command("p", "stop", "-t", "5", "x;y"),
            "docker compose -p p stop -t 5 'x;y'",
            id="partial-stop",
        ),
        pytest.param(
            lambda: compose_command("p", "logs", "-f", "--tail", "5", "--since", "1h", "-t"),
            "docker compose -p p logs -f --tail 5 --since 1h -t",
            id="logs-follow",
        ),
        pytest.param(
            lambda: compose_command("p", "rm", "-f", "api", "x;y"),
            "docker compose -p p rm -f api 'x;y'",
            id="partial-rm",
        ),
        pytest.param(
            lambda: compose_command("p", "logs", "--tail", "5", "api"),
            "docker compose -p p logs --tail 5 api",
            id="logs",
        ),
        pytest.param(
            lambda: compose_command("otto-a b", "logs"),
            "docker compose -p 'otto-a b' logs",
            id="remedy-logs",
        ),
        pytest.param(
            lambda: compose_command("p", "ps"),
            "docker compose -p p ps",
            id="ps",
        ),
        pytest.param(
            lambda: compose_command("p", "ps", "-a"),
            "docker compose -p p ps -a",
            id="ps-all",
        ),
        pytest.param(
            lambda: compose_command("p", launcher="/s s/otto-env.sh"),
            "sh '/s s/otto-env.sh' docker compose -p p",
            id="launcher-path-quoted",
        ),
    ],
)
def test_compose_command_renders_every_caller_shape_quoted(call, expected):
    assert call() == expected


# ---------------------------------------------------------------------------
# rollback: one rule for compose_up and the use-case deploy
# ---------------------------------------------------------------------------


def _files(cmd: str) -> "list[str]":
    """The ``-f`` set of a compose command, in order."""
    return re.findall(r" -f (\S+)", cmd)


@pytest.mark.asyncio
async def test_roll_back_takes_the_stack_down_through_its_own_files():
    """The ``up`` command minus its verb, naming what ``up`` named: no label-wide
    reach, and nothing otto adds on top of docker's own ``down``."""
    lab = _make_lab()
    parent = lab.hosts["test3"]
    sent: list[str] = []

    async def exec_side_effect(cmd, *_, **__):
        sent.append(cmd)
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]
    await roll_back(
        lab,
        [
            StartedStack(
                parent,
                "p",
                ["/s/a.yml", "/s/b.yml"],
                launcher="/s/otto-env.sh",
                services=["api"],
                claim="c0ffee",
            )
        ],
    )

    assert sent == [
        ("sh /s/otto-env.sh docker compose -p p -f /s/a.yml -f /s/b.yml down --timeout 1 api"),
        # then the staging the start left, guarded by its claim and the
        # stack's container check
        rolled_back_staging_command(parent_staging_root(parent), "p", "c0ffee"),
    ]


@pytest.mark.asyncio
async def test_roll_back_without_a_claim_leaves_the_staging_alone():
    """A start that claimed nothing cannot show the files are its own (#1659)."""
    lab = _make_lab()
    parent = lab.hosts["test3"]
    sent: list[str] = []

    async def exec_side_effect(cmd, *_, **__):
        sent.append(cmd)
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]
    await roll_back(lab, [StartedStack(parent, "p", ["/a.yml"])])
    assert len(sent) == 1
    assert " down " in sent[0]


# --- #1659: a rollback never removes a concurrent start's staging -------------


class _LocalParent:
    """A parent whose staging root is a local directory and whose shell is ``sh``."""

    id = "test3"


@pytest.fixture
def local_staging(tmp_path, monkeypatch):
    """Run the staging commands in a real local ``sh`` under *tmp_path*, with no docker.

    The stack's container listing prints the contents of ``containers``
    (empty: the stack has no container), as ``docker ps -q`` would.
    """
    import subprocess

    import otto.docker.staging as staging_mod
    import otto.host.docker_host as docker_host_mod

    containers = tmp_path / "containers"
    containers.write_text("")

    def run(command: str) -> CommandResult:
        done = subprocess.run(["sh", "-c", command], capture_output=True, text=True, check=False)
        return (_ok if done.returncode == 0 else _fail)(done.stdout + done.stderr)

    async def exec_own(_parent, command, **_):
        return run(command)

    async def ensure_private_root(_parent):
        return tmp_path

    monkeypatch.setattr(staging_mod, "exec_own", exec_own)
    monkeypatch.setattr(staging_mod, "ensure_private_root", ensure_private_root)
    monkeypatch.setattr(
        docker_host_mod,
        "stack_containers_command",
        lambda *_a, **_k: f"cat {containers}",
    )
    return SimpleNamespace(root=tmp_path, containers=containers, run=run)


def _stage(root: Path, text: str) -> Path:
    """Stage one compose file as a start of stack ``p`` would, after its claim."""
    staged = compose_dir(root, "p") / "0" / "compose.yml"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_text(text)
    return staged


async def _start(parent, text: "str | None", root: Path) -> str:
    """Claim stack ``p`` as a start does and, given *text*, stage one compose file."""
    from otto.docker.staging import claim_compose_dir

    token = await claim_compose_dir(parent, "p")
    if text is not None:
        _stage(root, text)
    return token


def _staged_text(root: Path) -> "str | None":
    staged = compose_dir(root, "p") / "0" / "compose.yml"
    return staged.read_text() if staged.exists() else None


@pytest.mark.asyncio
async def test_a_rollback_removes_its_own_staging(local_staging):
    """The control: no other start is under way, so the failed start's files go."""
    root = local_staging.root
    token = await _start(_LocalParent(), "a", root)

    local_staging.run(rolled_back_staging_command(root, "p", token))
    assert not compose_dir(root, "p").exists()
    assert not start_claims_dir(root, "p").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("b_staged", [False, True], ids=["b-claimed", "b-staged"])
async def test_a_rollback_keeps_the_staging_of_a_start_that_claimed_after_it(
    local_staging, b_staged
):
    """A then B: A claimed and staged, B claimed (and maybe restaged) but has not run
    ``up``, so it has no container for the check to see; A fails and goes down, and
    B's files must survive A's rollback."""
    root = local_staging.root
    parent = _LocalParent()
    token_a = await _start(parent, "a", root)
    await _start(parent, "b" if b_staged else None, root)

    kept = local_staging.run(rolled_back_staging_command(root, "p", token_a))
    assert STAGING_KEPT in kept.output
    assert _staged_text(root) == ("b" if b_staged else "a")
    assert not start_claim_path(root, "p", token_a).exists(), "A's own claim is gone"


@pytest.mark.asyncio
async def test_a_rollback_keeps_the_staging_of_a_start_that_claimed_before_it(local_staging):
    """B then A: B claimed and staged; A claimed and restaged the same ``compose/``;
    A's ``up`` fails and its ``down`` succeeds. A's rollback must not take the files
    B's ``up`` is about to read (one token per stack, overwritten by A, would)."""
    root = local_staging.root
    parent = _LocalParent()
    token_b = await _start(parent, "b", root)
    token_a = await _start(parent, "a", root)

    kept = local_staging.run(rolled_back_staging_command(root, "p", token_a))
    assert STAGING_KEPT in kept.output
    assert _staged_text(root) == "a"  # the same files B's `up` reads
    assert start_claim_path(root, "p", token_b).exists()


@pytest.mark.asyncio
async def test_the_last_start_to_roll_back_removes_the_staging(local_staging):
    """Once the other start has ended (released its claim), the files can go."""
    from otto.docker.staging import release_compose_claim

    root = local_staging.root
    parent = _LocalParent()
    token_b = await _start(parent, "b", root)
    token_a = await _start(parent, "a", root)
    await release_compose_claim(parent, "p", token_b)  # B ended

    local_staging.run(rolled_back_staging_command(root, "p", token_a))
    assert not compose_dir(root, "p").exists()


@pytest.mark.asyncio
async def test_a_stale_claim_keeps_the_staging_until_cleanup(local_staging):
    """A start that crashed holding its claim fails safe: no rollback removes the
    files, and cleanup's removal of the stack's tree takes the claim with it."""
    from otto.docker.staging import cleanup_command

    root = local_staging.root
    parent = _LocalParent()
    await _start(parent, None, root)  # crashed: never released
    token = await _start(parent, "a", root)

    kept = local_staging.run(rolled_back_staging_command(root, "p", token))
    assert STAGING_KEPT in kept.output
    assert _staged_text(root) == "a"

    local_staging.run(cleanup_command(root, "p"))
    assert not start_claims_dir(root, "p").exists()
    assert not compose_dir(root, "p").exists()


@pytest.mark.asyncio
async def test_a_rollback_still_keeps_a_staging_with_containers(local_staging):
    """The claims narrow the removal; the container check still applies under them."""
    root = local_staging.root
    token = await _start(_LocalParent(), "a", root)
    local_staging.containers.write_text("c0ffee\n")

    kept = local_staging.run(rolled_back_staging_command(root, "p", token))
    assert STAGING_KEPT in kept.output
    assert _staged_text(root) == "a"


def test_the_claim_check_is_the_last_test_before_the_removal():
    """``docker ps`` runs first: a claim made while it runs is still seen, and only
    the ``rmdir`` of the claims directory stands between the check and the ``rm``."""
    root = Path("/r")
    command = rolled_back_staging_command(root, "p", "c0ffee")
    ps_at = command.index("docker ")
    rmdir_at = command.index(f"rmdir {start_claims_dir(root, 'p')}")
    rm_at = command.index(f"rm -rf {compose_dir(root, 'p')}")
    assert ps_at < rmdir_at < rm_at
    assert "; then rm -rf" in command[rmdir_at : rm_at + 7]


@pytest.mark.asyncio
async def test_each_start_adds_its_own_claim(local_staging):
    root = local_staging.root
    parent = _LocalParent()
    first = await _start(parent, None, root)
    second = await _start(parent, None, root)
    assert first != second
    assert sorted(p.name for p in start_claims_dir(root, "p").iterdir()) == sorted([first, second])


@pytest.mark.asyncio
async def test_a_successful_start_releases_its_claim(local_staging):
    from otto.docker.staging import release_compose_claim

    root = local_staging.root
    parent = _LocalParent()
    token = await _start(parent, "a", root)
    await release_compose_claim(parent, "p", token)
    assert not start_claim_path(root, "p", token).exists()
    assert _staged_text(root) == "a", "releasing a claim removes no staging"


@pytest.mark.asyncio
async def test_a_successful_compose_up_releases_its_claim(tmp_path):
    """compose_up holds its claim through staging and ``up``, then releases it."""
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]
    register_declared_container_hosts(lab, [project])
    sent: list[str] = []

    async def exec_side_effect(cmd, *_, **__):
        sent.append(cmd)
        return await _ids_by_service(cmd)

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]
    await compose_up(project=project, lab=lab)

    root = parent_staging_root(parent)
    key = get_user_compose_project(project_name="project1")
    claims_dir = str(start_claims_dir(root, key))
    (claim,) = [c for c in sent if f"{claims_dir}/" in c and "touch " in c]
    token = claim.split(f"{claims_dir}/", 1)[1].split()[0].rstrip(";")
    up_at = next(i for i, c in enumerate(sent) if " up -d" in c)
    released = sent.index(rm_f_command(start_claim_path(root, key, token)))
    assert released > up_at
    assert not [c for c in sent if "rmdir" in c], "a successful start rolls nothing back"


@pytest.mark.asyncio
async def test_a_start_cancelled_while_claiming_still_releases_its_claim(tmp_path, monkeypatch):
    """The token is taken before the claim is written, so a cancelled claim leaves no stale one."""
    import otto.docker.staging as staging_mod

    project = _make_project(tmp_path)
    lab = _make_lab()
    register_declared_container_hosts(lab, [project])
    claimed: list[str] = []
    released: list[str] = []

    async def claim(_parent, _project, token=None):
        claimed.append(token)
        raise asyncio.CancelledError  # the claim file may be on the host by now

    async def release(_parent, _project, token):
        released.append(token)

    async def exec_side_effect(cmd, *_, **__):
        return await _ids_by_service(cmd)

    lab.hosts["test3"].exec.side_effect = exec_side_effect  # type: ignore[union-attr]
    monkeypatch.setattr(staging_mod, "claim_compose_dir", claim)
    monkeypatch.setattr(staging_mod, "release_compose_claim", release)
    with pytest.raises(asyncio.CancelledError):
        await compose_up(project=project, lab=lab)
    assert claimed
    assert claimed[0]
    assert released == claimed


def test_a_claim_is_made_again_under_a_posix_sh_when_the_first_write_fails(tmp_path, monkeypatch):
    """dash ends on a failed redirection of ``:``; the claim's ``touch`` lets the retry run.

    The first ``touch`` fails, as it would when a peer's rollback removed the
    claims directory between the ``mkdir`` and the write.
    """
    import shutil
    import subprocess

    import otto.docker.staging as staging_mod

    dash = shutil.which("dash")
    if dash is None:
        pytest.skip("dash is not installed")
    shim = tmp_path / "bin"
    shim.mkdir()
    once = tmp_path / "failed-once"
    real_touch = shutil.which("touch")
    (shim / "touch").write_text(
        f'#!/bin/sh\nif [ ! -e "{once}" ]; then : > "{once}"; exit 1; fi\nexec {real_touch} "$@"\n'
    )
    (shim / "touch").chmod(0o755)

    def run(command: str) -> CommandResult:
        done = subprocess.run(
            [dash, "-c", command],
            capture_output=True,
            text=True,
            check=False,
            env={"PATH": f"{shim}:/usr/bin:/bin"},
        )
        return (_ok if done.returncode == 0 else _fail)(done.stdout + done.stderr)

    async def exec_own(_parent, command, **_):
        return run(command)

    async def ensure_private_root(_parent):
        return tmp_path

    monkeypatch.setattr(staging_mod, "exec_own", exec_own)
    monkeypatch.setattr(staging_mod, "ensure_private_root", ensure_private_root)
    token = asyncio.run(staging_mod.claim_compose_dir(_LocalParent(), "p", "c0ffee"))
    assert token == "c0ffee"
    assert once.exists(), "the first touch failed"
    assert start_claim_path(tmp_path, "p", "c0ffee").exists(), "the retry made the claim"


@pytest.mark.asyncio
async def test_roll_back_keeps_the_staging_when_the_down_fails():
    """A stack that did not go down still has containers whose next ``down`` reads the staging."""
    lab = _make_lab()
    parent = lab.hosts["test3"]
    sent: list[str] = []

    async def exec_side_effect(cmd, *_, **__):
        sent.append(cmd)
        return _fail("daemon said no")

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]
    await roll_back(lab, [StartedStack(parent, "p", ["/a.yml"], claim="c0ffee")])
    assert not [c for c in sent if "rm -rf" in c]


@pytest.mark.asyncio
async def test_a_staging_removal_that_fails_after_the_rollback_warns_and_never_raises(caplog):
    lab = _make_lab()
    parent = lab.hosts["test3"]

    async def exec_side_effect(cmd, *_, **__):
        return _fail("Permission denied") if "rm -rf" in cmd else _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]
    with caplog.at_level(logging.WARNING, logger="otto.docker.compose"):
        await roll_back(lab, [StartedStack(parent, "p", ["/a.yml"], claim="c0ffee")])
    assert "p's compose staging on test3 could not be removed" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [_fail("daemon said no"), OSError("daemon said no")],
    ids=["returned", "raised"],
)
async def test_roll_back_reports_a_down_that_fails_and_never_raises(answer, caplog):
    lab = _make_lab()
    parent = lab.hosts["test3"]
    parent.exec.side_effect = answer if isinstance(answer, Exception) else None  # type: ignore[union-attr]
    if not isinstance(answer, Exception):
        parent.exec.return_value = answer  # type: ignore[union-attr]

    with caplog.at_level(logging.ERROR, logger="otto.docker.compose"):
        await roll_back(lab, [StartedStack(parent, "p", ["/a.yml"])])

    assert (
        "p could not be rolled back on test3; whatever its up created there is still up: "
        "daemon said no"
    ) in caplog.text


@pytest.mark.asyncio
async def test_a_down_given_an_empty_file_list_refuses_rather_than_go_by_the_label():
    """``files=[]`` is a caller's bug: read as "no files" it would widen the down to
    every container under the project label."""
    lab = _make_lab()
    parent = lab.hosts["test3"]
    with pytest.raises(ValueError, match="names no file"):
        await compose_down_project(parent, "p", lab=lab, remove_ids_under=None, files=[])
    parent.exec.assert_not_awaited()  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_roll_back_finishes_its_down_when_the_caller_is_cancelled():
    """A half-run rollback is worse than none: the cancellation waits for the down."""
    lab = _make_lab()
    parent = lab.hosts["test3"]
    entered = asyncio.Event()
    release = asyncio.Event()
    finished: list[str] = []

    async def exec_side_effect(cmd, *_, **__):
        entered.set()
        await release.wait()
        finished.append(cmd)
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]
    task = asyncio.create_task(
        roll_back(lab, [StartedStack(parent, "p", ["/a.yml"], claim="c0ffee")])
    )
    await entered.wait()
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    # the down, then the staging removal it is followed by: neither is cut off
    assert len(finished) == 2
    assert " down " in finished[0]


@pytest.mark.asyncio
async def test_a_failed_compose_up_rolls_back_through_its_staged_files_and_keeps_placeholders(
    tmp_path,
):
    """The rollback takes down the files it brought up, re-stages nothing, removes
    the staging the failed start left (#1659), and unregisters nothing it did not
    register (the declared placeholders stay)."""
    project = _make_project(tmp_path)
    lab = _make_lab()
    parent = lab.hosts["test3"]
    register_declared_container_hosts(lab, [project])
    before = dict(lab.hosts)
    sent: list[str] = []

    async def exec_side_effect(cmd, *_, **__):
        sent.append(cmd)
        if "label=com.docker.compose.project=" in cmd and "service=" not in cmd:
            return _ok("")
        if " up -d" in cmd:
            return _fail("port is already allocated")
        return _ok()

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]
    with pytest.raises(HostCommandError, match="port is already allocated"):
        await compose_up(project=project, lab=lab)

    up_at = next(i for i, c in enumerate(sent) if " up -d" in c)
    after_up = sent[up_at + 1 :]
    downs = [c for c in after_up if " down " in c]
    assert len(downs) == 1
    assert downs[0].startswith("docker compose -p otto-project1")
    assert downs[0].endswith(" down --timeout 1")
    assert _files(downs[0]) == _files(sent[up_at])
    assert not [c for c in after_up if "mkdir" in c], "the rollback re-staged"
    root = parent_staging_root(parent)
    key = get_user_compose_project(project_name="project1")
    # the start claimed its staging before it staged anything
    claims_dir = str(start_claims_dir(root, key))
    claims = [i for i, c in enumerate(sent) if f"{claims_dir}/" in c and "touch " in c]
    assert len(claims) == 1, "the start never claimed its staging"
    assert claims[0] < next(i for i, c in enumerate(sent) if "/compose/0" in c)
    token = sent[claims[0]].split(f"{claims_dir}/", 1)[1].split()[0].rstrip(";")
    # only the compose files this start wrote, under its own claim: the key's
    # build inputs stay
    assert [c for c in after_up if "rm -rf" in c] == [rolled_back_staging_command(root, key, token)]
    assert " down " in after_up[-3], "the staging goes only after the stack went down"
    # and the start, having ended, releases its claim (a no-op after the rollback)
    assert after_up[-1] == rm_f_command(start_claim_path(root, key, token))
    assert lab.hosts == before


@pytest.mark.asyncio
async def test_register_stack_hosts_registers_all_or_nothing_when_a_provider_raises(
    tmp_path, monkeypatch
):
    project = _make_project(tmp_path, services=("api", "db"))
    lab = _make_lab()
    parent = lab.hosts["test3"]
    register_declared_container_hosts(lab, [project])
    before = dict(lab.hosts)
    parent.exec.side_effect = _ids_by_service  # type: ignore[union-attr]
    calls = 0

    def provider_that_fails_second(_host):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("provider blew up")

    monkeypatch.setattr("otto.docker.compose.apply_providers", provider_that_fails_second)
    with pytest.raises(RuntimeError, match="provider blew up"):
        await register_stack_hosts(
            lab, parent, compose_project="otto-p", id_project="project1", services=["api", "db"]
        )
    assert lab.hosts == before


@pytest.mark.asyncio
async def test_register_stack_hosts_restores_what_it_replaced_when_adding_fails(
    tmp_path, monkeypatch
):
    project = _make_project(tmp_path, services=("api", "db"))
    lab = _make_lab()
    parent = lab.hosts["test3"]
    register_declared_container_hosts(lab, [project])
    before = dict(lab.hosts)
    parent.exec.side_effect = _ids_by_service  # type: ignore[union-attr]
    real_add = lab.add_host
    adds = 0

    def add_that_fails_second(host):
        nonlocal adds
        adds += 1
        if adds == 2:
            raise ValueError("refused")
        real_add(host)

    monkeypatch.setattr(lab, "add_host", add_that_fails_second)
    with pytest.raises(ValueError, match="refused"):
        await register_stack_hosts(
            lab, parent, compose_project="otto-p", id_project="project1", services=["api", "db"]
        )
    assert lab.hosts == before


async def _ids_by_service(cmd, *_, **__):
    """A daemon where each service's container is visible at once, with no mounts."""
    for service in ("api", "db"):
        if f"com.docker.compose.service={service}" in cmd:
            return _ok(f"cid-{service}\n")
    if "docker inspect" in cmd:
        return _ok("[]")
    return _ok()


@pytest.mark.asyncio
async def test_the_container_id_lookup_waits_through_the_shared_poll_for_five_seconds():
    """The one deadline poll (otto.utils.wait_for_async), never a hand-rolled loop:
    5 s of budget at 0.5 s between probes."""
    lab = _make_lab()
    parent = lab.hosts["test3"]
    parent.exec.return_value = _ok("cid-api\n")  # type: ignore[union-attr]
    seen: list = []

    async def spy(predicate, timeout, **kw):
        seen.append((timeout, kw["interval"]))
        assert await predicate()

    with (
        patch("otto.docker.compose._CONTAINER_ID_RESOLVE_TIMEOUT_S", _SHIPPED_RESOLVE_TIMEOUT_S),
        patch("otto.docker.compose.wait_for_async", new=spy),
    ):
        assert await _resolve_container_id(parent, "p", "api") == "cid-api"
    assert seen == [(5.0, 0.5)]


@pytest.mark.asyncio
async def test_a_failing_container_lookup_warns_once_not_on_every_probe(monkeypatch, caplog):
    monkeypatch.setattr("otto.docker.compose._CONTAINER_ID_RESOLVE_TIMEOUT_S", LONG_DEADLINE)
    monkeypatch.setattr("otto.docker.compose._CONTAINER_ID_RESOLVE_INTERVAL_S", 0.0)
    lab = _make_lab()
    parent = lab.hosts["test3"]
    parent.exec.side_effect = [  # type: ignore[union-attr]
        _fail("permission denied"),
        _fail("permission denied"),
        _ok("cid-api\n"),
    ]

    with caplog.at_level(logging.WARNING, logger="otto.docker.compose"):
        assert await _resolve_container_id(parent, "p", "api") == "cid-api"

    assert [r.getMessage() for r in caplog.records].count(
        "[docker] looking up p/api on test3 failed: permission denied"
    ) == 1


@pytest.mark.asyncio
async def test_a_rollback_after_a_cancellation_is_bounded_by_the_teardown_deadline(caplog):
    """The caller's caught cancellation arms the deadline at entry (before:
    unbounded until a second cancel), and no further ``down`` starts after it."""
    from otto.invocation import RunPolicy, install_policy, reset_binding

    lab = _make_lab()
    parent = lab.hosts["test3"]
    sent: list[str] = []

    async def exec_side_effect(cmd, *_, **__):
        sent.append(cmd)
        await asyncio.Event().wait()  # a down that never returns

    parent.exec.side_effect = exec_side_effect  # type: ignore[union-attr]
    stacks = [StartedStack(parent, "p", ["/a.yml"]), StartedStack(parent, "q", ["/b.yml"])]
    cancelled = asyncio.CancelledError()
    binding = install_policy(RunPolicy(teardown_deadline=0))
    try:
        with pytest.raises(asyncio.CancelledError):
            # A bound that only turns a hang into a failure, never a pass.
            await asyncio.wait_for(roll_back(lab, stacks, unwinding=cancelled), 5)
    finally:
        reset_binding(binding)
    assert len(sent) == 1  # the second down never started
    assert "rolling back p on test3, q on test3 abandoned" in caplog.text


# ── the images a removal of the compose staging may run ──────────────────


class _StagedError(RuntimeError):
    """Raised by the staging stand-in once it has the caller's image references."""


def _capture_trusted_refs(monkeypatch) -> list:
    """Stand in for `stage_compose_files`: keep its `trusted_refs`, then stop the caller."""
    from otto.docker import staging

    captured: list = []

    async def stage(*_args, trusted_refs, **_kw):
        captured.append(trusted_refs)
        raise _StagedError

    monkeypatch.setattr(staging, "stage_compose_files", stage)
    return captured


_NAMED_IMAGES = "services:\n  db:\n    image: postgres:16\n  web:\n    image: ${WEB}\n"


@pytest.mark.asyncio
async def test_compose_up_trusts_the_declared_images_then_those_its_files_name(
    tmp_path, monkeypatch
):
    project = _make_project(tmp_path)
    (tmp_path / "project1" / "docker" / "compose.yml").write_text(_NAMED_IMAGES)
    captured = _capture_trusted_refs(monkeypatch)

    with pytest.raises(_StagedError):
        await compose_up(project=project, lab=_make_lab())

    [trusted] = captured
    assert trusted() == TrustedRefs(("api:latest", "postgres:16"), skipped=True)


@pytest.mark.asyncio
async def test_compose_up_s_unreadable_compose_file_names_no_image(tmp_path, monkeypatch):
    project = _make_project(tmp_path)
    (tmp_path / "project1" / "docker" / "compose.yml").write_bytes(b"\xff\xfe")
    captured = _capture_trusted_refs(monkeypatch)

    with pytest.raises(_StagedError):
        await compose_up(project=project, lab=_make_lab())

    assert captured[0]() == TrustedRefs(("api:latest",))


@pytest.mark.asyncio
async def test_compose_down_trusts_the_declared_images_only(tmp_path, monkeypatch):
    """A teardown was not asked to bring up the images its compose files name."""
    project = _make_project(tmp_path)
    (tmp_path / "project1" / "docker" / "compose.yml").write_text(_NAMED_IMAGES)
    captured = _capture_trusted_refs(monkeypatch)

    result = await compose_down(project=project, lab=_make_lab())

    assert result.status is Status.Failed
    [trusted] = captured
    assert trusted() == TrustedRefs(("api:latest",))
