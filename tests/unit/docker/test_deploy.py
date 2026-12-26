"""Deploy pipeline (spec §8, §11): one merged compose stack per resolved host.

The parent host's ``exec``/``put`` are mocked, so no docker is invoked and
nothing leaves the machine; everything above them — selection, placement,
facts, the adapter call, staging, the merged command, registration, rollback
— is the real code path.
"""

import asyncio
import logging
import re
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from otto.docker import deployment as deploy_mod
from otto.docker import resolve as resolve_mod
from otto.docker.adapter import AdapterResult
from otto.docker.deployment import UseCaseStack, deploy, deployed, teardown
from otto.docker.observe import DockerVerbError
from otto.docker.reports import ImageBuild, TeardownReport
from otto.docker.resolve import UseCaseResolutionError
from otto.docker.staging import compose_dir, use_case_launcher
from otto.host import docker_host
from otto.host.docker_host import probe_ownership as _real_probe_ownership
from otto.host.docker_host import staging_root
from otto.host.errors import HostCommandError, StagingRefusedError
from otto.host.unix_host import UnixHost
from otto.result import CommandNotRunError, CommandResult
from otto.utils import Status
from tests._fixtures.bootstrap_seam import fake_bootstrap_result
from tests._fixtures.docker_outputs import NETWORK_RACE
from tests._fixtures.fake_project import fake_project
from tests._fixtures.private_root import ParentPaths
from tests.conftest import active_context

from .deploy_doubles import (  # noqa: F401 — re-exported for the modules that import them from here
    _COMPOSE_YAML,
    _compose_file,
    _host,
    _image,
    _install,
    _lab,
    _ok,
    _project,
    _staged_walk,
    _wire,
)
from .test_resolve_select import _frag  # reuse the fragment table builder


@pytest.fixture(autouse=True)
def _declared_paths_exist(monkeypatch):
    """The fake images here name ``/ctx`` paths no disk has; placement is what is pinned.

    The declared-path check itself is pinned in ``test_build_verbs`` and ``test_build_inputs``.
    """
    from otto.docker import build_verbs, deployment

    monkeypatch.setattr(build_verbs, "check_declared_paths", lambda project, image: None)
    monkeypatch.setattr(deployment, "check_project_images", lambda project, names=None: None)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _fail(out: str = "boom", command: str = "") -> CommandResult:
    return CommandResult(status=Status.Failed, output=out, command=command, retcode=1)


ROOT = staging_root("vagrant")
"""The private staging root of :func:`_host`'s login."""


def _up_command(host: UnixHost) -> str:
    """The single ``docker compose ... up -d`` command this host was given."""
    ups = [c for c in host.commands if " up -d" in c]  # type: ignore[attr-defined]
    assert len(ups) == 1, f"expected exactly one up command, got {ups}"
    return ups[0]


def _staged_launcher_text(host: UnixHost) -> str:
    (text,) = [c for name, _dir, c in host.staged if name == "otto-env.sh"]  # type: ignore[attr-defined]
    return text


@contextmanager
def _split_by_project(by_project: "dict[str, str]"):
    """Patch ``place`` to put each project's fragments on its own host.

    A use-case deploys on one parent (spec §2), so real configuration never
    hands ``acting_hosts``/``roll_back``/``teardown`` more than one host.
    Their multi-host shapes are KEPT (spec §6); this seam is the only way
    left to reach them, and it is how these tests keep those shapes pinned.
    """

    def _place(selection, _parent):
        placed: dict = {}
        for sf in selection.fragments:
            placed.setdefault(by_project[sf.project.name], []).append(sf)
        return placed

    with patch.object(deploy_mod, "place", side_effect=_place):
        yield


@pytest.fixture(autouse=True)
def _admit_all_scopes():
    """No `[project]` scope narrows anything — the idiom from test_resolve_place.py."""
    with patch.object(resolve_mod, "scope_for_project", return_value=None):
        yield


@pytest.fixture(autouse=True)
def _no_container_id_wait():
    """A zero resolve budget: the not-visible path probes once instead of waiting 5 s."""
    with patch("otto.docker.compose._CONTAINER_ID_RESOLVE_TIMEOUT_S", 0):
        yield


@pytest.fixture
def single(tmp_path):
    """One project, one fragment, one docker-capable host, wired up."""
    compose = _compose_file(tmp_path, "core")
    project = _project("a", _frag(env={"EDGE_ADDR": "${otto:parent.ip}"}), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    return SimpleNamespace(project=project, host=host, lab=_lab(host), compose=compose)


# ---------------------------------------------------------------------------
# The merged command
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_deploy_single_project_merged_command(single, monkeypatch):
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    with _install(single.lab, [single.project]):
        stack = await deploy("integration", parent="test3")

    cmd = _up_command(single.host)
    assert "docker compose -p unix-integration-u " in cmd
    assert not cmd.split("docker compose -p ")[1].startswith("otto-")
    assert cmd.startswith(f"sh {ROOT}/unix-integration-u/compose/otto-env.sh docker compose ")
    assert cmd.endswith("up -d --remove-orphans")
    assert "EDGE_ADDR=10.10.200.13" in _staged_launcher_text(single.host)
    assert list(stack.hosts) == ["api"]
    assert stack.projects == {"test3": "unix-integration-u"}
    assert list(stack.by_host) == ["test3"]
    assert stack.env["EDGE_ADDR"] == "10.10.200.13"
    assert stack.use_case == "integration"
    assert isinstance(stack, UseCaseStack)


@pytest.mark.asyncio
async def test_container_hosts_are_registered_under_the_use_case(single, monkeypatch):
    """Spec §9: host id is ``<parent>.<usecase>.<service>``, not the project name."""
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    with _install(single.lab, [single.project]):
        stack = await deploy("integration", parent="test3")

    assert stack.hosts["api"].id == "test3.integration.api"
    assert "test3.integration.api" in single.lab.hosts


@pytest.mark.asyncio
async def test_registered_container_carries_its_declared_user(tmp_path, monkeypatch):
    """The deploy path threads `users` from the same compose handles its
    services came from — an undeclared service is left unset."""
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    compose = _compose_file(tmp_path, "core", services=("api", "db"), users=(("db", "postgres"),))
    project = _project("a", _frag(), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)

    with _install(lab, [project]):
        stack = await deploy("integration", parent="test3")

    assert stack.hosts["db"].user == "postgres"
    assert stack.hosts["api"].user is None
    assert lab.hosts["test3.integration.db"].user == "postgres"


@pytest.mark.asyncio
async def test_conflicting_declared_users_across_fragments_refuse(tmp_path, monkeypatch):
    """Two composes on the same host naming different users for one service
    have no right answer; the deploy refuses rather than letting -f order pick."""
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    a = _project(
        "a",
        _frag(composes=("acore",)),
        composes=[_compose_file(tmp_path, "acore", users=(("api", "postgres"),))],
    )
    b = _project(
        "b",
        _frag(composes=("bcore",)),
        composes=[_compose_file(tmp_path, "bcore", users=(("api", "root"),))],
    )
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)

    with (
        _install(lab, [a, b]),
        pytest.raises(ValueError, match="conflicting declared users for service 'api'"),
    ):
        await deploy("integration", parent="test3")


@pytest.mark.asyncio
async def test_project_name_overrides_the_per_host_derivation(single, monkeypatch):
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    with _install(single.lab, [single.project]):
        stack = await deploy("integration", parent="test3", project_name="pinned")

    assert stack.projects == {"test3": "pinned"}
    assert "docker compose -p pinned " in _up_command(single.host)


@pytest.mark.asyncio
async def test_f_order_follows_dependency_order(tmp_path):
    """Dependents later, so their keys win the YAML merge (spec §8 step 4)."""
    a = _project("a", _frag(composes=("acore",)), composes=[_compose_file(tmp_path, "acore")])
    b = _project(
        "b",
        _frag(composes=("bcore",)),
        composes=[_compose_file(tmp_path, "bcore", services=("web",))],
    )
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)

    # Declaration order is [b, a]; dependency order is [a, b]. Only the second
    # may decide the -f order, so a wrong sort cannot pass by accident.
    with _install(lab, [b, a], ordered=[a, b]):
        await deploy("integration", parent="test3")

    cmd = _up_command(host)
    assert cmd.index("acore.yml") < cmd.index("bcore.yml")


@pytest.mark.asyncio
async def test_every_staged_compose_file_gets_its_own_f_flag(tmp_path):
    """The -f list IS the merge; a file staged but not flagged never merges."""
    a = _project("a", _frag(composes=("acore",)), composes=[_compose_file(tmp_path, "acore")])
    b = _project(
        "b",
        _frag(composes=("bcore",)),
        composes=[_compose_file(tmp_path, "bcore", services=("web",))],
    )
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with _install(lab, [a, b]):
        await deploy("integration", parent="test3")

    cmd = _up_command(host)
    staged = {name: remote for name, remote, _c in host.staged}  # type: ignore[attr-defined]
    assert cmd.count(" -f ") == 2
    for name in ("acore.yml", "bcore.yml"):
        assert f"-f {staged[name]}/{name} " in cmd
    assert cmd.startswith(f"sh {staged['otto-env.sh']}/otto-env.sh docker compose ")


# ---------------------------------------------------------------------------
# services narrowing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_services_narrowing_appends_only_the_named_services(tmp_path):
    compose = _compose_file(tmp_path, "core", services=("api", "db"))
    project = _project("a", _frag(), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with _install(lab, [project]):
        stack = await deploy("integration", parent="test3", services=["api"])

    assert _up_command(host).endswith("up -d --remove-orphans api")
    assert list(stack.hosts) == ["api"]


@pytest.mark.asyncio
async def test_unknown_service_is_refused(tmp_path):
    compose = _compose_file(tmp_path, "core", services=("api",))
    project = _project("a", _frag(), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with (
        _install(lab, [project]),
        pytest.raises(UseCaseResolutionError, match="no participating fragment declares"),
    ):
        await deploy("integration", parent="test3", services=["nope"])

    assert host.exec.await_count == 0


@pytest.mark.asyncio
async def test_a_host_left_with_no_named_service_is_skipped(tmp_path):
    """Narrowing to one host's service must not deploy an empty stack elsewhere."""
    a = _project(
        "a",
        _frag(composes=("acore",)),
        composes=[_compose_file(tmp_path, "acore", services=("api",))],
    )
    b = _project(
        "b",
        _frag(composes=("bcore",)),
        composes=[_compose_file(tmp_path, "bcore", services=("db",))],
    )
    edge = _wire(_host("test3", "10.10.200.13"))
    dbh = _wire(_host("test1", "10.10.200.11"))
    lab = _lab(edge, dbh)
    with _install(lab, [a, b]), _split_by_project({"a": "test3", "b": "test1"}):
        stack = await deploy("integration", parent="test3", services=["api"])

    assert list(stack.projects) == ["test3"]
    assert not [c for c in dbh.commands if " up -d" in c]  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_skipped_host_log_names_the_use_case(tmp_path, caplog):
    """The skip log must name WHICH use-case left the host with nothing to
    do — `acting_hosts` is shared by `deploy`, `teardown` and `deployed`,
    so a bare host id with no use-case name is ambiguous the moment more
    than one use-case is ever in play."""
    a = _project(
        "a",
        _frag(composes=("acore",)),
        composes=[_compose_file(tmp_path, "acore", services=("api",))],
    )
    b = _project(
        "b",
        _frag(composes=("bcore",)),
        composes=[_compose_file(tmp_path, "bcore", services=("db",))],
    )
    edge = _wire(_host("test3", "10.10.200.13"))
    dbh = _wire(_host("test1", "10.10.200.11"))
    lab = _lab(edge, dbh)
    with (
        caplog.at_level(logging.INFO, logger="otto.docker.deployment"),
        _install(lab, [a, b]),
        _split_by_project({"a": "test3", "b": "test1"}),
    ):
        await deploy("integration", parent="test3", services=["api"])

    assert "declares none of the requested services" in caplog.text
    assert "use-case 'integration'" in caplog.text


# ---------------------------------------------------------------------------
# env layering
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_adapter_env_beats_static_and_caller_beats_adapter(tmp_path):
    compose = _compose_file(tmp_path, "core")
    project = _project("a", _frag(env={"K": "static", "S": "static"}), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)

    def _adapter(_facts):
        return AdapterResult(env={"K": "adapter", "A": "adapter"})

    with _install(lab, [project]), patch.object(deploy_mod, "adapter_for", return_value=_adapter):
        stack = await deploy("integration", parent="test3", env={"K": "caller"})

    text = _staged_launcher_text(host)
    assert "K=caller" in text
    assert "A=adapter" in text
    assert "S=static" in text
    assert stack.env["K"] == "caller"


@pytest.mark.asyncio
async def test_env_files_layer_between_adapter_and_caller_env(tmp_path):
    env_file = tmp_path / "extra.env"
    env_file.write_text("# a comment\n\nK=from_file\nF=from_file\n")
    compose = _compose_file(tmp_path, "core")
    project = _project("a", _frag(env={"K": "static"}), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)

    def _adapter(_facts):
        return AdapterResult(env={"K": "adapter"})

    with _install(lab, [project]), patch.object(deploy_mod, "adapter_for", return_value=_adapter):
        stack = await deploy("integration", parent="test3", env_files=[env_file])

    assert stack.env["K"] == "from_file"
    assert stack.env["F"] == "from_file"


@pytest.mark.asyncio
async def test_pass_env_miss_is_warned_not_fatal(tmp_path, caplog, monkeypatch):
    monkeypatch.delenv("OTTO_T11_ABSENT", raising=False)
    compose = _compose_file(tmp_path, "core")
    project = _project("a", _frag(pass_env=("OTTO_T11_ABSENT",)), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with (
        caplog.at_level(logging.WARNING, logger="otto.docker.deploy"),
        _install(lab, [project]),
    ):
        await deploy("integration", parent="test3")

    assert "OTTO_T11_ABSENT" in caplog.text


@pytest.mark.asyncio
async def test_a_nul_in_an_env_value_is_refused_before_anything_is_staged(tmp_path):
    compose = _compose_file(tmp_path, "core")
    project = _project("a", _frag(), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with (
        _install(lab, [project]),
        pytest.raises(UseCaseResolutionError, match="cannot be passed to compose"),
    ):
        await deploy("integration", parent="test3", env={"K": "a\0b"})
    assert host.staged == []  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# adapters
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_adapter_facts_carry_only_its_own_projects_handles(tmp_path):
    """Spec §7: a project's adapter sees ITS files, never a peer project's."""
    a = _project("a", _frag(composes=("acore",)), composes=[_compose_file(tmp_path, "acore")])
    b = _project(
        "b",
        _frag(composes=("bcore",)),
        composes=[_compose_file(tmp_path, "bcore", services=("web",))],
    )
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    seen: dict[str, list[str]] = {}

    def _adapter_for(project_name, _use_case):
        def _adapter(facts):
            seen[project_name] = sorted(facts["files"])
            return AdapterResult()

        return _adapter

    with _install(lab, [a, b]), patch.object(deploy_mod, "adapter_for", side_effect=_adapter_for):
        await deploy("integration", parent="test3")

    assert seen == {"a": ["acore"], "b": ["bcore"]}


@pytest.mark.asyncio
async def test_each_adapter_gets_its_own_copy_of_the_facts(tmp_path):
    """One adapter changing its facts, however deep, changes nothing the next one sees."""
    a = _project("a", _frag(composes=("acore",)), composes=[_compose_file(tmp_path, "acore")])
    b = _project(
        "b",
        _frag(composes=("bcore",)),
        composes=[_compose_file(tmp_path, "bcore", services=("web",))],
    )
    lab = _lab(_wire(_host("test3", "10.10.200.13")))
    seen: dict[str, dict] = {}

    def _adapter_for(project_name, _use_case):
        def _adapter(facts):
            seen[project_name] = dict(facts["hosts"]["test3"])
            facts["hosts"]["test3"]["ip"] = "changed"
            facts["hosts"]["test3"].setdefault("metadata", {})["x"] = 1
            facts["elements"].clear()
            return AdapterResult()

        return _adapter

    with _install(lab, [a, b]), patch.object(deploy_mod, "adapter_for", side_effect=_adapter_for):
        await deploy("integration", parent="test3")

    assert seen["a"] == seen["b"] == {"id": "test3", "ip": "10.10.200.13"}


@pytest.mark.asyncio
async def test_adapter_file_override_is_what_gets_staged(tmp_path):
    compose = _compose_file(tmp_path, "core")
    project = _project("a", _frag(), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    rendered = "services:\n  api:\n    image: rendered\n"

    def _adapter(_facts):
        return AdapterResult(files={"core": rendered})

    with _install(lab, [project]), patch.object(deploy_mod, "adapter_for", return_value=_adapter):
        await deploy("integration", parent="test3")

    assert ("core.yml", rendered) in [
        (name, text)
        for name, _d, text in host.staged  # type: ignore[attr-defined]
    ]


@pytest.mark.asyncio
async def test_adapter_extra_files_reach_staging(tmp_path):
    compose = _compose_file(tmp_path, "core")
    project = _project("a", _frag(), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)

    def _adapter(_facts):
        return AdapterResult(extra_files={"gen.env": "G=1\n"})

    with _install(lab, [project]), patch.object(deploy_mod, "adapter_for", return_value=_adapter):
        await deploy("integration", parent="test3")

    assert "gen.env" in [name for name, _d, _c in host.staged]  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# `on` validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_that_names_no_host_is_refused(single):
    """A parent the lab lacks is the rule's refusal, before any device touch."""
    with (
        _install(single.lab, [single.project]),
        pytest.raises(DockerVerbError, match="'ghost' is not a docker-capable unix host") as e,
    ):
        await deploy("integration", parent="ghost")

    assert e.value.field == "parent"
    assert single.host.exec.await_count == 0


@pytest.mark.asyncio
async def test_teardown_on_that_names_no_host_is_refused(single):
    with (
        _install(single.lab, [single.project]),
        pytest.raises(DockerVerbError, match="'ghost' is not a docker-capable unix host"),
    ):
        await teardown("integration", parent="ghost")


@pytest.mark.asyncio
async def test_a_tied_lab_refuses_a_bare_deploy_naming_the_tie(tmp_path):
    """No parent named and two hosts at priority 0: the rule refuses, nothing is touched."""
    project = _project("a", _frag(), composes=[_compose_file(tmp_path, "core")])
    one, two = _wire(_host("test1", "10.10.200.11")), _wire(_host("test3", "10.10.200.13"))
    with (
        _install(_lab(one, two), [project]),
        pytest.raises(
            DockerVerbError, match=r"2 docker-capable hosts at priority 0 \(test1, test3\)"
        ),
    ):
        await deploy("integration")

    assert one.exec.await_count == 0
    assert two.exec.await_count == 0


@pytest.mark.asyncio
async def test_every_fragment_lands_on_the_ranked_parent(tmp_path, monkeypatch):
    """Two projects, two docker hosts: the one ranked highest takes the whole use-case."""
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    a = _project("a", _frag(composes=("acore",)), composes=[_compose_file(tmp_path, "acore")])
    b = _project(
        "b",
        _frag(composes=("bcore",)),
        composes=[_compose_file(tmp_path, "bcore", services=("db",))],
    )
    low = _wire(_host("test1", "10.10.200.11"))
    high = _wire(_host("test3", "10.10.200.13"))
    high.docker_priority = 10
    with _install(_lab(low, high), [a, b]):
        stack = await deploy("integration")

    assert list(stack.projects) == ["test3"]
    assert sorted(stack.hosts) == ["api", "db"]
    assert low.exec.await_count == 0


def test_resolve_use_case_carries_the_one_parent(single):
    """`.parent` is the host the rule (or `parent=`) picked; `.placed` has its id alone."""
    with _install(single.lab, [single.project]):
        resolution = deploy_mod.resolve_use_case("integration", parent=None, provide=None)

    assert resolution.parent is single.host
    assert list(resolution.placed) == ["test3"]


# ---------------------------------------------------------------------------
# rollback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rollback_on_registration_failure(single):
    """No container id resolves anywhere -> registration raises -> we tear down."""
    _wire(single.host, cid="")
    with _install(single.lab, [single.project]), pytest.raises(HostCommandError):
        await deploy("integration", parent="test3")

    downs = [c for c in single.host.commands if " down " in c]  # type: ignore[attr-defined]
    assert len(downs) == 1
    # Through the stack's own files, never by the label with orphan removal.
    assert downs[0].startswith(f"sh {ROOT}/")
    assert " -f " in downs[0]
    assert "--remove-orphans" not in downs[0]


@pytest.mark.asyncio
async def test_shared_stack_not_rolled_back(single):
    """The stack was already up: it is someone else's, so failure must not down it."""
    _wire(single.host, already_up=True, cid="")
    with _install(single.lab, [single.project]), pytest.raises(HostCommandError):
        await deploy("integration", parent="test3")

    assert not [c for c in single.host.commands if " down " in c]  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_rollback_covers_the_first_host_when_the_second_fails(tmp_path):
    """Multi-host generalization: what THIS call brought up, everywhere."""
    a = _project(
        "a",
        _frag(composes=("acore",)),
        composes=[_compose_file(tmp_path, "acore")],
    )
    b = _project(
        "b",
        _frag(composes=("bcore",)),
        composes=[_compose_file(tmp_path, "bcore", services=("db",))],
    )
    first = _wire(_host("test3", "10.10.200.13"))
    second = _wire(_host("test1", "10.10.200.11"), cid="")
    lab = _lab(first, second)
    with (
        _install(lab, [a, b]),
        _split_by_project({"a": "test3", "b": "test1"}),
        pytest.raises(HostCommandError),
    ):
        await deploy("integration", parent="test3")

    assert [c for c in first.commands if " down " in c]  # type: ignore[attr-defined]
    assert [c for c in second.commands if " down " in c]  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_failed_up_command_raises_and_rolls_back(single):
    async def _exec(cmd, *_a, **_kw):
        single.host.commands.append(cmd)
        if " up -d" in cmd:
            return _fail("port already allocated")
        if "com.docker.compose.service=" in cmd:
            return _ok("cid1")
        if "docker ps -q --filter label=com.docker.compose.project=" in cmd:
            return _ok("")
        return _ok()

    single.host.exec = AsyncMock(side_effect=_exec)
    with (
        _install(single.lab, [single.project]),
        pytest.raises(HostCommandError, match="port already allocated"),
    ):
        await deploy("integration", parent="test3")

    assert len([c for c in single.host.commands if " up -d" in c]) == 1, (
        "a real failure is not retried"
    )
    # The one rollback compose_up shares: the stack's own launcher and files,
    # never a label-wide down.
    (up,) = [c for c in single.host.commands if " up -d" in c]
    (down,) = [c for c in single.host.commands if " down " in c]
    assert down.endswith(" down --timeout 1")
    assert down.split(" down ")[0] == up.split(" up ")[0]


@pytest.mark.asyncio
async def test_a_narrowed_deploy_rolls_back_only_the_services_it_named(tmp_path):
    """``down [SERVICES]``, docker's own narrowing: a narrowed ``up`` that fails is
    undone for the services it started, never for the rest of the files' stack."""
    project = _project(
        "a", _frag(), composes=[_compose_file(tmp_path, "core", services=("api", "db"))]
    )
    host = _wire(_host("test3", "10.10.200.13"))
    wired = host.exec.side_effect

    async def _exec(cmd, *a, **kw):
        if " up -d" in cmd:
            host.commands.append(cmd)  # type: ignore[attr-defined]
            return _fail("port is already allocated")
        return await wired(cmd, *a, **kw)

    host.exec.side_effect = _exec  # type: ignore[attr-defined]
    with _install(_lab(host), [project]), pytest.raises(HostCommandError):
        await deploy("integration", parent="test3", services=["api"])

    (down,) = [c for c in host.commands if " down " in c]  # type: ignore[attr-defined]
    assert down.endswith(" down --timeout 1 api")


@pytest.mark.asyncio
async def test_a_transient_network_race_on_up_is_retried_once(single):
    """compose's libnetwork race (network Created, then "not found" at Starting) clears on a
    convergent re-run, so the deployment's ``up`` retries it once, as ``compose_up`` does."""
    ups = 0

    async def _exec(cmd, *_a, **_kw):
        nonlocal ups
        single.host.commands.append(cmd)
        if " up -d" in cmd:
            ups += 1
            return _fail(NETWORK_RACE) if ups == 1 else _ok()
        if "com.docker.compose.service=" in cmd:
            return _ok("cid1")
        if "docker ps -q --filter label=com.docker.compose.project=" in cmd:
            return _ok("")
        return _ok()

    single.host.exec = AsyncMock(side_effect=_exec)
    with (
        _install(single.lab, [single.project]),
        patch("otto.docker.compose._NETWORK_RACE_RETRY_BACKOFF_S", 0),
    ):
        stack = await deploy("integration", parent="test3")

    assert ups == 2
    assert stack.hosts
    assert not [c for c in single.host.commands if " down " in c]


@pytest.mark.asyncio
async def test_a_network_race_that_recurs_on_the_retry_raises_and_rolls_back(single):
    """One retry, not a loop: a race on both ``up``s is a degraded daemon, so it raises
    with docker's text and the stack this call brought up is taken down once."""

    async def _exec(cmd, *_a, **_kw):
        single.host.commands.append(cmd)
        if " up -d" in cmd:
            return _fail(NETWORK_RACE)
        if "docker ps -q --filter label=com.docker.compose.project=" in cmd:
            return _ok("")
        return _ok()

    single.host.exec = AsyncMock(side_effect=_exec)
    with (
        _install(single.lab, [single.project]),
        patch("otto.docker.compose._NETWORK_RACE_RETRY_BACKOFF_S", 0),
        pytest.raises(HostCommandError, match="network otto-project1-x_default not found"),
    ):
        await deploy("integration", parent="test3")

    assert len([c for c in single.host.commands if " up -d" in c]) == 2
    assert len([c for c in single.host.commands if " down " in c]) == 1


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_build_runs_once_per_project_in_dependency_order(tmp_path):
    a = _project(
        "a",
        _frag(composes=("acore",)),
        composes=[_compose_file(tmp_path, "acore")],
        images=("img-a",),
    )
    b = _project(
        "b",
        _frag(composes=("bcore",)),
        composes=[_compose_file(tmp_path, "bcore", services=("web",))],
        images=("img-b",),
    )
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    built: list[str] = []

    async def _build(*, project, parent=None, **_kw):
        built.append(project.name)
        return {}

    with (
        _install(lab, [b, a], ordered=[a, b]),
        patch.object(deploy_mod, "build_images", AsyncMock(side_effect=_build)),
    ):
        await deploy("integration", parent="test3", build=True)

    assert built == ["a", "b"]


@pytest.mark.asyncio
async def test_up_without_build_runs_no_build_even_when_images_are_declared(tmp_path):
    """Spec §5: `compose up` builds nothing on its own — the default is `build=False`.

    The project DECLARES an image: without one, nothing would build under either
    default and the test could not fail.
    """
    project = _project("a", _frag(), composes=[_compose_file(tmp_path, "core")], images=("img",))
    host = _wire(_host("test3", "10.10.200.13"))
    with (
        _install(_lab(host), [project]),
        patch.object(deploy_mod, "build_images", AsyncMock(return_value={})) as builder,
    ):
        await deploy("integration", parent="test3")

    builder.assert_not_awaited()


@pytest.mark.asyncio
async def test_build_true_builds_before_up(tmp_path):
    project = _project("a", _frag(), composes=[_compose_file(tmp_path, "core")], images=("img",))
    host = _wire(_host("test3", "10.10.200.13"))
    with (
        _install(_lab(host), [project]),
        patch.object(deploy_mod, "build_images", AsyncMock(return_value={})) as builder,
    ):
        await deploy("integration", parent="test3", build=True)

    builder.assert_awaited_once()


def test_up_command_renders_force_recreate_and_pull_after_remove_orphans():
    cmd = deploy_mod._up_command(
        "proj",
        [Path("/s/a.yml")],
        Path("/s/otto-env.sh"),
        ["api"],
        force_recreate=True,
        pull="always",
    )
    assert cmd == (
        "sh /s/otto-env.sh docker compose -p proj -f /s/a.yml up -d --remove-orphans "
        "--force-recreate --pull always api"
    )


def test_up_command_without_the_flags_is_unchanged():
    cmd = deploy_mod._up_command("proj", [Path("/s/a.yml")], Path("/s/otto-env.sh"), [])
    assert cmd == "sh /s/otto-env.sh docker compose -p proj -f /s/a.yml up -d --remove-orphans"


def test_up_command_quotes_a_pull_policy_it_does_not_validate():
    cmd = deploy_mod._up_command("proj", [Path("/s/a.yml")], Path("/s/otto-env.sh"), [], pull="a b")
    assert cmd.endswith("--pull 'a b'")


@pytest.mark.asyncio
async def test_deploy_threads_the_flags_into_the_up_command(single):
    with _install(single.lab, [single.project]):
        await deploy("integration", parent="test3", force_recreate=True, pull="missing")

    assert _up_command(single.host).endswith(
        "up -d --remove-orphans --force-recreate --pull missing"
    )


@pytest.mark.asyncio
async def test_deployed_forwards_the_flags_to_deploy(single):
    with _install(single.lab, [single.project]):
        async with deployed(
            "integration", parent="test3", force_recreate=True, pull="never", own=True
        ):
            pass

    assert _up_command(single.host).endswith("--force-recreate --pull never")


@pytest.mark.asyncio
async def test_deployed_forwards_build_to_deploy(tmp_path):
    project = _project("a", _frag(), composes=[_compose_file(tmp_path, "core")], images=("img",))
    host = _wire(_host("test3", "10.10.200.13"))
    with (
        _install(_lab(host), [project]),
        patch.object(deploy_mod, "build_images", AsyncMock(return_value={})) as builder,
    ):
        async with deployed("integration", parent="test3", build=True, own=True):
            pass

    builder.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_failed_build_stops_before_up(tmp_path):
    project = _project(
        "a",
        _frag(),
        composes=[_compose_file(tmp_path, "core")],
        images=("img",),
    )
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with (
        _install(lab, [project]),
        patch.object(
            deploy_mod,
            "build_images",
            AsyncMock(
                return_value={"img": ImageBuild("img", [], None, _fail("no such base image"))}
            ),
        ),
        pytest.raises(HostCommandError, match="no such base image"),
    ):
        await deploy("integration", parent="test3", build=True)

    assert not [c for c in host.commands if " up -d" in c]  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# dry run
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dry_run_declines_naming_use_case(single):
    with (
        _install(single.lab, [single.project]),
        patch.object(deploy_mod, "is_dry_run", return_value=True),
        pytest.raises(CommandNotRunError) as excinfo,
    ):
        await deploy("integration", parent="test3")

    message = str(excinfo.value)
    assert "integration" in message
    assert "test3" in message
    assert "core" in message
    assert single.host.exec.await_count == 0


@pytest.mark.asyncio
async def test_dry_run_still_refuses_an_unresolvable_use_case(single):
    """The pure refusals fire identically either way — they settle from config."""
    with (
        _install(single.lab, [single.project]),
        patch.object(deploy_mod, "is_dry_run", return_value=True),
        pytest.raises(UseCaseResolutionError),
    ):
        await deploy("nope", parent="test3")


@pytest.mark.asyncio
async def test_teardown_dry_run_declines(single):
    with (
        _install(single.lab, [single.project]),
        patch.object(deploy_mod, "is_dry_run", return_value=True),
        pytest.raises(CommandNotRunError, match="integration"),
    ):
        await teardown("integration", parent="test3")

    assert single.host.exec.await_count == 0


@pytest.mark.asyncio
async def test_deployed_dry_run_declines(single):
    with (
        _install(single.lab, [single.project]),
        patch.object(deploy_mod, "is_dry_run", return_value=True),
        pytest.raises(CommandNotRunError, match="integration"),
    ):
        async with deployed("integration", parent="test3"):
            pass


# ---------------------------------------------------------------------------
# teardown
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_full_teardown_downs_through_the_staged_files_and_unregisters(single, monkeypatch):
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    with _install(single.lab, [single.project]):
        await deploy("integration", parent="test3")
        assert "test3.integration.api" in single.lab.hosts
        single.host.commands.clear()
        await teardown("integration", parent="test3")

    (down,) = [c for c in single.host.commands if " down " in c]
    proj = "unix-integration-u"
    assert down == (
        f"sh {use_case_launcher(ROOT, proj)} docker compose -p {proj} "
        f"-f {compose_dir(ROOT, proj) / '0' / 'core.yml'} down --timeout 1"
    )
    assert "test3.integration.api" not in single.lab.hosts


@pytest.mark.asyncio
async def test_teardown_runs_compose_exactly_as_the_up_did_up_to_the_verb(single):
    """`up` and the teardown reach compose the same way: same launcher, project and files."""
    with _install(single.lab, [single.project]):
        await deploy("integration", parent="test3", env={"K": "a # b"})
        up = _up_command(single.host)
        single.host.commands.clear()
        await teardown("integration", parent="test3")

    (down,) = [c for c in single.host.commands if " down " in c]
    assert down.split(" down ")[0] == up.split(" up ")[0]


@pytest.mark.asyncio
async def test_partial_teardown_stops_and_removes_only_named_services(tmp_path, monkeypatch):
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    compose = _compose_file(tmp_path, "core", services=("api", "db"))
    project = _project("a", _frag(), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with _install(lab, [project]):
        await deploy("integration", parent="test3")
        host.commands.clear()
        await teardown("integration", parent="test3", services=["api"], stop_timeout=5)

    assert "docker compose -p unix-integration-u stop -t 5 api" in host.commands
    assert "docker compose -p unix-integration-u rm -f api" in host.commands
    assert not [c for c in host.commands if " down " in c]
    assert "test3.integration.api" not in lab.hosts
    assert "test3.integration.db" in lab.hosts


@pytest.mark.asyncio
async def test_teardown_unknown_service_is_refused(single):
    with (
        _install(single.lab, [single.project]),
        pytest.raises(UseCaseResolutionError, match="no participating fragment declares"),
    ):
        await teardown("integration", parent="test3", services=["nope"])


# --- deployed() -----------------------------------------------------------


@pytest.mark.asyncio
async def test_deployed_own_false_shares(single):
    """Already up on entry -> someone else's stack -> exiting must not down it."""
    _wire(single.host, already_up=True)
    with _install(single.lab, [single.project]):
        async with deployed("integration", parent="test3") as stack:
            assert list(stack.hosts) == ["api"]

    assert not [c for c in single.host.commands if " down " in c]  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_deployed_own_true_tears_down_through_compensate(single):
    _wire(single.host, already_up=True)
    seen: list[str] = []

    async def _compensate(coro, *, what="", **_kw):
        seen.append(what)
        return await coro

    with _install(single.lab, [single.project]), patch("otto.lifecycle.compensate", _compensate):
        async with deployed("integration", parent="test3", own=True):
            pass

    assert len(seen) == 1
    assert "integration" in seen[0]
    assert [c for c in single.host.commands if " down " in c]  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_deployed_not_up_beforehand_tears_down_on_exit(single):
    with _install(single.lab, [single.project]):
        async with deployed("integration", parent="test3"):
            pass

    assert [c for c in single.host.commands if " down " in c]  # type: ignore[attr-defined]


_SESSION_DIED = CommandResult(
    status=Status.Error, output="Session died unexpectedly (EOF)", command="", retcode=-1
)
"""A pooled parent session whose transport dropped: otto's own text, retcode -1 (#1893)."""


@pytest.mark.asyncio
async def test_an_interrupted_deployeds_teardown_on_a_dead_parent_is_unreachable_not_refused(
    single, monkeypatch, caplog
):
    """A cancelled body whose parent session died: the root check never completed (#1893).

    The dead session's EOF text is no answer about ``/tmp``: read as one, it
    was a :class:`StagingRefusedError` (the root cannot be trusted) instead.
    The other entry point, ``composed()``, is pinned in ``test_compose``.
    """
    inside = asyncio.Event()

    async def _body() -> None:
        async with deployed("integration", parent="test3"):
            inside.set()
            await asyncio.Event().wait()  # the hung command

    with _install(single.lab, [single.project]), caplog.at_level(logging.WARNING):
        task = asyncio.ensure_future(_body())
        await inside.wait()
        monkeypatch.setattr(docker_host, "probe_ownership", _real_probe_ownership)
        single.host.exec.side_effect = lambda *_a, **_kw: _SESSION_DIED  # type: ignore[union-attr]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert "reading the type, owner and mode of" in caplog.text
    assert "never completed" in caplog.text
    assert "could not read the type, owner and mode" not in caplog.text


@pytest.mark.asyncio
async def test_deployed_refuses_an_unknown_probe_answer(single):
    """Same contract as composed(): unknown must not be read as "nobody had it"."""

    async def _exec(cmd, *_a, **_kw):
        single.host.commands.append(cmd)
        if "docker ps -q --filter label=com.docker.compose.project=" in cmd:
            return _fail("permission denied")
        return _ok()

    single.host.exec = AsyncMock(side_effect=_exec)
    with _install(single.lab, [single.project]), pytest.raises(HostCommandError, match="own=True"):
        async with deployed("integration", parent="test3"):
            pass


# ---------------------------------------------------------------------------
# parent validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_non_docker_capable_parent_is_refused(single):
    single.host.docker_capable = False
    with (
        _install(single.lab, [single.project]),
        pytest.raises(DockerVerbError, match="'test3' is not a docker-capable unix host"),
    ):
        await deploy("integration", parent="test3")


@pytest.mark.asyncio
async def test_a_non_docker_capable_parent_is_refused_even_with_nothing_to_do(single):
    """The parent is checked once, up front, whatever ``services=`` narrows to.

    A use-case deploys on one parent (spec §2), so there is no "host this call
    will not touch" left to exempt: an explicit empty ``services`` list on a
    parent that cannot run docker is still a parent that cannot run docker.
    """
    single.host.docker_capable = False
    with (
        _install(single.lab, [single.project]),
        pytest.raises(DockerVerbError, match="'test3' is not a docker-capable unix host"),
    ):
        await deploy("integration", parent="test3", services=[])

    assert single.host.exec.await_count == 0  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_an_empty_services_list_deploys_nothing(single):
    with _install(single.lab, [single.project]):
        stack = await deploy("integration", parent="test3", services=[])

    assert stack.hosts == {}
    assert stack.projects == {}
    assert single.host.exec.await_count == 0  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_an_unknown_compose_handle_is_refused(tmp_path):
    project = _project("a", _frag(composes=("ghost",)), composes=[_compose_file(tmp_path, "core")])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with (
        _install(lab, [project]),
        pytest.raises(UseCaseResolutionError, match="which the project does not define"),
    ):
        await deploy("integration", parent="test3")


@pytest.mark.asyncio
async def test_a_service_declared_twice_is_warned_about_not_refused(tmp_path, caplog):
    """§4's competition replaces a provider; the YAML merge must not do it silently."""
    a = _project("a", _frag(composes=("acore",)), composes=[_compose_file(tmp_path, "acore")])
    b = _project("b", _frag(composes=("bcore",)), composes=[_compose_file(tmp_path, "bcore")])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with (
        caplog.at_level(logging.WARNING, logger="otto.docker.deployment"),
        _install(lab, [a, b]),
    ):
        stack = await deploy("integration", parent="test3")

    assert "is declared by both" in caplog.text
    assert "a[acore]" in caplog.text
    assert "b[bcore]" in caplog.text
    assert list(stack.hosts) == ["api"]  # deduped: one service, one container host


@pytest.mark.asyncio
async def test_colliding_adapter_extra_files_are_warned_about(tmp_path, caplog):
    a = _project("a", _frag(composes=("acore",)), composes=[_compose_file(tmp_path, "acore")])
    b = _project(
        "b",
        _frag(composes=("bcore",)),
        composes=[_compose_file(tmp_path, "bcore", services=("web",))],
    )
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)

    def _adapter_for(project_name, _use_case):
        return lambda _facts: AdapterResult(extra_files={"gen.env": f"OWNER={project_name}\n"})

    with (
        caplog.at_level(logging.WARNING, logger="otto.docker.deployment"),
        _install(lab, [a, b]),
        patch.object(deploy_mod, "adapter_for", side_effect=_adapter_for),
    ):
        await deploy("integration", parent="test3")

    assert "two adapters generated different content" in caplog.text
    assert "gen.env" in caplog.text


@pytest.mark.asyncio
async def test_displacements_are_logged_without_claiming_the_loser_ranked_lower(tmp_path, caplog):
    """--provide narrows to a project first, so the WINNER can rank lower (T6 M-3).

    Two fragments of one project at priorities 1 and 10, plus a peer project at 5,
    with --provide naming the peer: the winner is project b at priority 5 and
    BOTH of a's fragments are displaced, one of them from priority 10. A log
    line saying "lower priority lost" would be false here, so the assertion
    is that both numbers are rendered and neither is editorialized.
    """
    compose = _compose_file(tmp_path, "core")
    a = _project(
        "a",
        _frag(provides="edge", priority=1),
        _frag(provides="edge", priority=10),
        composes=[compose],
    )
    b = _project("b", _frag(provides="edge", priority=5), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with (
        caplog.at_level(logging.INFO, logger="otto.docker.deployment"),
        _install(lab, [a, b]),
    ):
        stack = await deploy("integration", parent="test3", provide={"edge": "b"})

    assert [sf.project.name for sf in stack.selection.fragments] == ["b"]
    assert "goes to b (priority 5)" in caplog.text
    assert "a (priority 10) stands down" in caplog.text
    assert "a (priority 1) stands down" in caplog.text
    assert "lower" not in caplog.text


@pytest.mark.asyncio
async def test_full_teardown_never_reads_a_compose_file(tmp_path, monkeypatch):
    """Teardown reads the parent's staged files back, so a local compose file deleted
    since the deploy is never needed."""
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    compose = _compose_file(tmp_path, "core")
    project = _project("a", _frag(), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with _install(lab, [project]):
        await deploy("integration", parent="test3")
        compose.path.unlink()
        host.commands.clear()
        staged_before = len(host.staged)  # type: ignore[attr-defined]
        await teardown("integration", parent="test3")

    # Through the files the deploy staged on the parent, never re-staged:
    # only what they declare goes.
    (down,) = [c for c in host.commands if " down " in c]
    assert down.startswith(f"sh {ROOT}/")
    assert "/compose/otto-env.sh docker compose -p " in down
    assert "--remove-orphans" not in down
    assert len(host.staged) == staged_before, "the teardown re-staged"  # type: ignore[attr-defined]
    assert "test3.integration.api" not in lab.hosts


@pytest.mark.asyncio
async def test_teardown_with_no_staged_files_goes_by_the_project_label_and_says_so(
    tmp_path, monkeypatch, caplog
):
    """Files gone from the parent (its /tmp cleared): the label is compose's only
    definition of the stack left, so the down takes everything under it."""
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    project = _project("a", _frag(), composes=[_compose_file(tmp_path, "core")])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with caplog.at_level(logging.INFO, logger="otto.docker.deployment"), _install(lab, [project]):
        await deploy("integration", parent="test3")
        host.staged.clear()  # type: ignore[attr-defined]
        host.commands.clear()  # type: ignore[attr-defined]
        await teardown("integration", parent="test3")

    (down,) = [c for c in host.commands if " down " in c]  # type: ignore[attr-defined]
    assert down == "docker compose -p unix-integration-u down --remove-orphans --timeout 1"
    assert "by its project label" in caplog.text
    assert "test3.integration.api" not in lab.hosts


@pytest.mark.asyncio
async def test_teardown_refuses_when_it_cannot_tell_what_was_staged(tmp_path, monkeypatch):
    """An unreadable staging is unknown, not absent: never widen to the whole label."""
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    project = _project("a", _frag(), composes=[_compose_file(tmp_path, "core")])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with _install(lab, [project]):
        await deploy("integration", parent="test3")
        wired = host.exec.side_effect

        async def _probe_fails(cmd, *a, **kw):
            if "w() { for p in" in cmd:
                host.commands.append(cmd)  # type: ignore[attr-defined]
                return _fail("ssh: connection reset")
            return await wired(cmd, *a, **kw)

        host.exec.side_effect = _probe_fails  # type: ignore[attr-defined]
        host.commands.clear()  # type: ignore[attr-defined]
        with pytest.raises(HostCommandError, match="connection reset"):
            await teardown("integration", parent="test3")

    assert not [c for c in host.commands if " down " in c]  # type: ignore[attr-defined]
    # Nothing was stopped, so the hosts still name running containers.
    assert "test3.integration.api" in lab.hosts


@pytest.mark.asyncio
async def test_a_second_teardown_after_a_successful_one_removes_nothing_the_first_kept(
    single, monkeypatch
):
    """A teardown leaves the staging in place, so the next one still goes by its files.

    Deleting the staged files on ``down`` would make the next ``down`` fall back
    to the label with ``--remove-orphans`` and take what the first one kept.
    """
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    with _install(single.lab, [single.project]):
        await deploy("integration", parent="test3")
        single.host.commands.clear()
        first = await teardown("integration", parent="test3")
        second = await teardown("integration", parent="test3")

    assert first.ok
    assert second.ok
    downs = [c for c in single.host.commands if " down " in c]
    assert len(downs) == 2, downs
    assert all(d.startswith(f"sh {ROOT}/") and " -f " in d for d in downs), downs
    assert not any("--remove-orphans" in d for d in downs), downs
    assert not any(c.startswith("rm ") for c in single.host.commands), single.host.commands


_LEGACY = Path("/tmp/otto-docker")  # where otto before 0.18 staged
_LEGACY_COMPOSE = _LEGACY / "unix-integration-u" / "compose"


def _with_legacy_staging(host: UnixHost, paths: "dict[Path, str]") -> ParentPaths:
    """Leave a 0.17 deployment's files under the shared root, and answer the real probe.

    The private root is created and trusted by the probe's own ``mkdir``; the
    legacy tree reads back as *paths* says.
    """
    host.staged.extend(  # type: ignore[attr-defined]
        [
            ("core.yml", str(_LEGACY_COMPOSE / "0"), _COMPOSE_YAML),
            ("otto-env.sh", str(_LEGACY_COMPOSE), 'exec env "$@"\n'),
        ]
    )
    parent_paths = ParentPaths(paths)
    wired = host.exec.side_effect  # type: ignore[attr-defined]

    async def _exec(cmd, *a, **kw):
        answer = parent_paths.answer(cmd)
        if answer is None:
            return await wired(cmd, *a, **kw)
        host.commands.append(cmd)  # type: ignore[attr-defined]
        return answer

    host.exec.side_effect = _exec  # type: ignore[attr-defined]
    return parent_paths


_TRUSTED_LEGACY = {
    _LEGACY: "directory 1000 755",
    _LEGACY / "unix-integration-u": "directory 1000 755",
    _LEGACY_COMPOSE: "directory 1000 755",
    _LEGACY_COMPOSE / "otto-env.sh": "regular file 1000 600",
    _LEGACY_COMPOSE / "0": "directory 1000 755",
    _LEGACY_COMPOSE / "0" / "core.yml": "regular file 1000 644",
}


@pytest.mark.real_private_roots
@pytest.mark.asyncio
async def test_a_deployment_staged_by_0_17_tears_down_with_its_own_files(single, monkeypatch):
    """Owned by this account and writable by no one else: read back from the old root."""
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    _with_legacy_staging(single.host, dict(_TRUSTED_LEGACY))
    with _install(single.lab, [single.project]):
        report = await teardown("integration", parent="test3")

    assert report.ok
    (down,) = [c for c in single.host.commands if " down " in c]
    assert down.startswith(f"sh {_LEGACY_COMPOSE}/otto-env.sh docker compose ")
    assert f" -f {_LEGACY_COMPOSE}/0/core.yml " in down
    assert "--remove-orphans" not in down
    written = [c for c in single.host.commands if c.startswith(("rm ", "mkdir -p "))]
    assert not written, f"the teardown wrote to the parent: {written}"


@pytest.mark.parametrize(
    ("path", "planted", "why"),
    [
        (_LEGACY, "directory 1000 777", "lets group or others write"),
        # A 0.17 root made under umask 002, holding this project's staging.
        (_LEGACY, "directory 1000 775", "lets group or others write"),
        (_LEGACY / "unix-integration-u", "symbolic link 1000 777", "symbolic link"),
        (_LEGACY_COMPOSE, "directory 1001 755", "owned by UID 1001"),
        (_LEGACY_COMPOSE / "otto-env.sh", "regular file 1001 600", "owned by UID 1001"),
        (_LEGACY_COMPOSE / "otto-env.sh", "regular file 1000 620", "lets group or others write"),
        # The numbered directory and the compose file a teardown passes as -f.
        (_LEGACY_COMPOSE / "0", "directory 1001 755", "owned by UID 1001"),
        (_LEGACY_COMPOSE / "0", "directory 1000 777", "lets group or others write"),
        (_LEGACY_COMPOSE / "0" / "core.yml", "regular file 1001 644", "owned by UID 1001"),
        (_LEGACY_COMPOSE / "0" / "core.yml", "regular file 1000 666", "lets group or others"),
        (_LEGACY / "unix-integration-u", "directory 1000 600", "does not let its owner search"),
        # Unknown is never absent: an unreadable directory or launcher refuses
        # rather than send the teardown to the label.
        (_LEGACY / "unix-integration-u", "unreadable", "cannot be read"),
        (_LEGACY_COMPOSE / "otto-env.sh", "unreadable", "cannot be read"),
    ],
)
@pytest.mark.real_private_roots
@pytest.mark.asyncio
async def test_a_0_17_staging_another_account_could_have_written_is_refused(
    single, monkeypatch, path, planted, why
):
    """Teardown runs the launcher it reads back: refuse it, and never widen to the label."""
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    _with_legacy_staging(single.host, {**_TRUSTED_LEGACY, path: planted})
    with _install(single.lab, [single.project]), pytest.raises(StagingRefusedError) as refused:
        await teardown("integration", parent="test3")

    assert str(path) in str(refused.value)
    assert why in str(refused.value)
    assert "by hand" in str(refused.value)
    assert "docker compose -p unix-integration-u down" in str(refused.value)
    assert not [c for c in single.host.commands if " down" in c and c.startswith(("sh ", "docker"))]


@pytest.mark.parametrize(
    "planted",
    [
        # What the parent's shell answers when /tmp/otto-docker is another
        # account's 0700 directory: the project directory is there but cannot
        # be read, and the compose directory under it cannot even be seen, so
        # the probe answers `missing` for it.
        {_LEGACY: "directory 1001 700", _LEGACY / "unix-integration-u": "unreadable"},
        # The same through an unreadable project directory: compose reads missing.
        {_LEGACY: "directory 1000 755", _LEGACY / "unix-integration-u": "unreadable"},
    ],
)
@pytest.mark.real_private_roots
@pytest.mark.asyncio
async def test_a_0_17_staging_behind_a_directory_otto_cannot_search_is_refused_not_absent(
    single, monkeypatch, planted
):
    """A path under an untrusted or unreadable directory is unknown, never absent.

    Read as absent, the teardown would fall back to the project label and take
    down whatever carries it.
    """
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    _with_legacy_staging(single.host, planted)  # compose and launcher read `missing`
    with _install(single.lab, [single.project]), pytest.raises(StagingRefusedError) as refused:
        await teardown("integration", parent="test3")

    assert "by hand" in str(refused.value)
    assert not [c for c in single.host.commands if " down" in c]


@pytest.mark.parametrize(
    "root",
    [
        "directory 1000 775",  # 0.17 under umask 002: group-writable, but searchable
        "directory 1001 755",  # another account's, searchable
    ],
)
@pytest.mark.real_private_roots
@pytest.mark.asyncio
async def test_a_0_17_root_without_this_deployment_is_not_used_and_not_refused(
    single, monkeypatch, caplog, root
):
    """No project directory under the old root means no 0.17 staging: trust is not judged.

    Refusing here blocked every ``down`` (and an ``up``'s teardown) on a parent
    whose ``/tmp/otto-docker`` some other run had left group-writable.
    """
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    _with_legacy_staging(single.host, {_LEGACY: root})
    with (
        _install(single.lab, [single.project]),
        caplog.at_level(logging.INFO, logger="otto.docker.deployment"),
    ):
        report = await teardown("integration", parent="test3")

    assert report.ok
    (down,) = [c for c in single.host.commands if " down " in c]
    assert down.startswith("docker compose -p unix-integration-u down"), down
    assert "by its project label" in caplog.text


@pytest.mark.real_private_roots
@pytest.mark.asyncio
async def test_a_teardown_through_an_untrusted_private_root_runs_nothing(single, monkeypatch):
    """The private root itself is checked before its launcher is run."""
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    _with_legacy_staging(single.host, {ROOT: "directory 1001 700"})
    with (
        _install(single.lab, [single.project]),
        pytest.raises(StagingRefusedError, match=str(ROOT)),
    ):
        await teardown("integration", parent="test3")

    assert not [c for c in single.host.commands if " down" in c]


# --- Fix round 1: the arms the coverage report showed as dead ---------------


@pytest.mark.asyncio
async def test_a_malformed_env_file_line_is_refused(tmp_path):
    """A line with no `=` means "inherit from the shell" to docker; pass_env owns that."""
    env_file = tmp_path / "bad.env"
    env_file.write_text("# fine\nJUST_A_NAME\n")
    project = _project("a", _frag(), composes=[_compose_file(tmp_path, "core")])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with (
        _install(lab, [project]),
        pytest.raises(UseCaseResolutionError, match="is not a K=V assignment"),
    ):
        await deploy("integration", parent="test3", env_files=[env_file])


@pytest.mark.asyncio
async def test_a_rollback_that_itself_fails_is_reported_and_never_masks(single, caplog):
    """The propagating error is the one the user needs; the residue still gets named."""
    _wire(single.host, cid="")  # registration will fail -> rollback runs
    with (
        caplog.at_level(logging.ERROR, logger="otto.docker.compose"),
        _install(single.lab, [single.project]),
        patch(
            "otto.docker.compose.compose_down_project",
            AsyncMock(side_effect=OSError("parent went away")),
        ),
        pytest.raises(HostCommandError) as excinfo,
    ):
        await deploy("integration", parent="test3")

    # The ORIGINAL error propagates, not the rollback's.
    assert "resolved to a running container" in str(excinfo.value)
    # Its remedy names the command, spelled by the one builder.
    assert re.search(r"`docker compose -p \S+ logs` on test3", str(excinfo.value))
    assert "could not be rolled back" in caplog.text
    assert "parent went away" in caplog.text


@pytest.mark.asyncio
async def test_partial_teardown_skips_a_host_with_none_of_the_named_services(tmp_path):
    a = _project(
        "a",
        _frag(composes=("acore",)),
        composes=[_compose_file(tmp_path, "acore", services=("api",))],
    )
    b = _project(
        "b",
        _frag(composes=("bcore",)),
        composes=[_compose_file(tmp_path, "bcore", services=("db",))],
    )
    edge = _wire(_host("test3", "10.10.200.13"))
    dbh = _wire(_host("test1", "10.10.200.11"))
    lab = _lab(edge, dbh)
    with _install(lab, [a, b]), _split_by_project({"a": "test3", "b": "test1"}):
        await teardown("integration", parent="test3", services=["api"])

    assert [c for c in edge.commands if " stop -t " in c]  # type: ignore[attr-defined]
    assert dbh.commands == []  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_partial_teardown_reports_a_failed_stop_and_still_removes(tmp_path, caplog):
    compose = _compose_file(tmp_path, "core", services=("api",))
    project = _project("a", _frag(), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)

    async def _exec(cmd, *_a, **_kw):
        host.commands.append(cmd)
        if " stop -t " in cmd:
            return _fail("no such service")
        return _ok()

    host.exec = AsyncMock(side_effect=_exec)
    with (
        caplog.at_level(logging.ERROR, logger="otto.docker.deployment"),
        _install(lab, [project]),
    ):
        await teardown("integration", parent="test3", services=["api"])

    assert "no such service" in caplog.text
    assert "`stop` failed" in caplog.text
    # The sweep continues: rm -f still ran rather than aborting on the stop.
    assert [c for c in host.commands if " rm -f " in c]


@pytest.mark.asyncio
async def test_partial_teardown_unregisters_a_mixed_case_service(tmp_path, monkeypatch):
    """I2: DockerContainerHost.id is lower-cased; the narrowed id set must be too.

    Without the fix the container is stopped and `rm -f`'d and then STAYS in
    ``lab.hosts`` — otto advertising a host for a container it just removed.
    """
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    compose = _compose_file(
        tmp_path, "core", services=("MyApi",), text="services:\n  MyApi:\n    image: x\n"
    )
    project = _project("a", _frag(), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with _install(lab, [project]):
        stack = await deploy("integration", parent="test3")
        assert stack.hosts["MyApi"].id == "test3.integration.myapi"
        assert "test3.integration.myapi" in lab.hosts
        await teardown("integration", parent="test3", services=["MyApi"])

    assert "test3.integration.myapi" not in lab.hosts


@pytest.mark.asyncio
async def test_one_projects_two_fragments_sharing_a_handle_stage_it_once(tmp_path):
    """The `_units` dedupe: one -f per handle, however many fragments name it."""
    compose = _compose_file(tmp_path, "core")
    project = _project("a", _frag(), _frag(), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with _install(lab, [project]):
        await deploy("integration", parent="test3")

    assert _up_command(host).count(" -f ") == 1


@pytest.mark.asyncio
async def test_a_fragment_naming_one_handle_twice_is_not_a_collision(tmp_path, caplog):
    """Same fragment, same handle: nothing collides, so nothing may be warned about."""
    compose = _compose_file(tmp_path, "core")
    project = _project("a", _frag(composes=("core", "core")), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with (
        caplog.at_level(logging.WARNING, logger="otto.docker.deployment"),
        _install(lab, [project]),
    ):
        stack = await deploy("integration", parent="test3")

    assert "is declared by both" not in caplog.text
    assert list(stack.hosts) == ["api"]


@pytest.mark.asyncio
async def test_a_successful_build_does_not_stop_the_deployment(tmp_path):
    """The ok-result loop-back in _build_for: a green build proceeds to `up`."""
    project = _project("a", _frag(), composes=[_compose_file(tmp_path, "core")], images=("img",))
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with (
        _install(lab, [project]),
        patch.object(
            deploy_mod,
            "build_images",
            AsyncMock(
                return_value={"img": ImageBuild("img", ["img:latest"], "abc123abc123", _ok())}
            ),
        ),
    ):
        stack = await deploy("integration", parent="test3", build=True)

    assert list(stack.hosts) == ["api"]
    assert [c for c in host.commands if " up -d" in c]  # type: ignore[attr-defined]


# --- Fix round 1: ruled-in minors ------------------------------------------


@pytest.mark.asyncio
async def test_builds_skip_a_project_whose_services_were_all_narrowed_away(tmp_path):
    """M5: `services=["api"]` is not a request to build the excluded projects' images."""
    a = _project(
        "a",
        _frag(composes=("acore",)),
        composes=[_compose_file(tmp_path, "acore", services=("api",))],
        images=("img-a",),
    )
    b = _project(
        "b",
        _frag(composes=("bcore",)),
        composes=[_compose_file(tmp_path, "bcore", services=("web",))],
        images=("img-b",),
    )
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    built: list[str] = []

    async def _build(*, project, parent=None, **_kw):
        built.append(project.name)
        return {}

    with (
        _install(lab, [a, b]),
        patch.object(deploy_mod, "build_images", AsyncMock(side_effect=_build)),
    ):
        await deploy("integration", parent="test3", services=["api"], build=True)

    assert built == ["a"]
    # b's compose file still joins the -f merge; only its IMAGE is skipped.
    assert _up_command(host).count(" -f ") == 2


@pytest.mark.asyncio
async def test_a_collision_warns_once_whether_or_not_services_is_passed(tmp_path, caplog):
    """M6: log volume must not vary with an unrelated flag."""
    a = _project("a", _frag(composes=("acore",)), composes=[_compose_file(tmp_path, "acore")])
    b = _project("b", _frag(composes=("bcore",)), composes=[_compose_file(tmp_path, "bcore")])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with (
        caplog.at_level(logging.WARNING, logger="otto.docker.deployment"),
        _install(lab, [a, b]),
    ):
        await deploy("integration", parent="test3", services=["api"])

    assert caplog.text.count("is declared by both") == 1


@pytest.mark.asyncio
async def test_an_env_key_with_a_leading_dash_is_refused(single):
    """The launcher hands the mapping to `env`, which reads `-i` as an option that wipes it."""
    with (
        _install(single.lab, [single.project]),
        pytest.raises(UseCaseResolutionError, match="which `env` reads as an option"),
    ):
        await deploy("integration", parent="test3", env={"-i": "x"})


@pytest.mark.asyncio
async def test_deployed_does_not_probe_a_host_it_will_skip(tmp_path):
    """M12: an unrelated stack on a skipped host must not suppress our teardown."""
    a = _project(
        "a",
        _frag(composes=("acore",)),
        composes=[_compose_file(tmp_path, "acore", services=("api",))],
    )
    b = _project(
        "b",
        _frag(composes=("bcore",)),
        composes=[_compose_file(tmp_path, "bcore", services=("db",))],
    )
    edge = _wire(_host("test3", "10.10.200.13"))
    # An unrelated stack IS up on the host this call will skip.
    dbh = _wire(_host("test1", "10.10.200.11"), already_up=True)
    lab = _lab(edge, dbh)
    with _install(lab, [a, b]), _split_by_project({"a": "test3", "b": "test1"}):
        async with deployed("integration", parent="test3", services=["api"]):
            pass

    assert dbh.commands == []  # type: ignore[attr-defined]
    # ...and the teardown we owed for the host we DID deploy to still happened.
    # It is the PARTIAL shape, because `services=` rode along to teardown too.
    assert [c for c in edge.commands if " stop -t " in c]  # type: ignore[attr-defined]
    assert [c for c in edge.commands if " rm -f " in c]  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_dry_run_plan_shows_displacements_as_they_are(tmp_path):
    """M2 + T6 M-3: the winner may rank LOWER, so the plan may not editorialize."""
    compose = _compose_file(tmp_path, "core")
    a = _project("a", _frag(provides="edge", priority=10), composes=[compose])
    b = _project("b", _frag(provides="edge", priority=5), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with (
        _install(lab, [a, b]),
        patch.object(deploy_mod, "is_dry_run", return_value=True),
        pytest.raises(CommandNotRunError) as excinfo,
    ):
        await deploy("integration", parent="test3", provide={"edge": "b"})

    message = str(excinfo.value)
    assert "Displaced: edge goes to b (priority 5); a (priority 10) stands down." in message
    assert "lower" not in message


@pytest.mark.asyncio
async def test_dry_run_shows_the_env_launcher_with_every_value_redacted(single):
    """The preview is printed and logged, so it names each key and no value.

    A caller's value planted in the mapping must not appear anywhere in the
    decline; the launcher is the staged one's shape, each value replaced.
    """
    with (
        _install(single.lab, [single.project]),
        patch.object(deploy_mod, "is_dry_run", return_value=True),
        pytest.raises(CommandNotRunError) as excinfo,
    ):
        await deploy("integration", parent="test3", env={"K": "PLANTED-SECRET-7f3a"})

    message = str(excinfo.value)
    assert "PLANTED-SECRET-7f3a" not in message
    assert "10.10.200.13" not in message, "the fragment's own value leaked too"
    launcher = deploy_mod._launcher_text({"EDGE_ADDR": "<redacted>", "K": "<redacted>"}).strip()
    assert f"with the env launcher `{launcher}` (values redacted), would run: sh " in message
    assert "'K=<redacted>'" in message


@pytest.mark.asyncio
async def test_dry_run_plan_shows_the_exact_compose_command(single, monkeypatch):
    """§12 promises "the exact compose command" — so print it, gap clause deleted.

    The decline moved BELOW the adapter call and the file render (§7 makes
    both plain-data: an adapter's only sanctioned effect is writing its own
    ``scratch_dir``) and stays ABOVE build/stage/up, the first device touches.
    That is the whole reason the command can be exact: the ``-f`` set and the
    env mapping are the ones this deployment would really have used.
    """
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    with (
        _install(single.lab, [single.project]),
        patch.object(deploy_mod, "is_dry_run", return_value=True),
        pytest.raises(CommandNotRunError) as excinfo,
    ):
        await deploy("integration", parent="test3")

    message = str(excinfo.value)
    assert "the exact compose command cannot be shown" not in message, (
        "the §12 gap clause survived the move: " + message
    )
    assert "EDGE_ADDR=<redacted>" in message
    assert (
        f"would run: sh {ROOT}/unix-integration-u/compose/otto-env.sh "
        "docker compose -p unix-integration-u "
        f"-f {ROOT}/unix-integration-u/compose/0/core.yml up"
    ) in message
    assert message.rstrip().endswith("up -d --remove-orphans")
    assert "test3" in message


@pytest.mark.asyncio
async def test_dry_run_preview_carries_the_up_flags(single):
    """The previewed `up` is the one a live run would send, flags included.

    The preview and the live path each call `_up_command`; dropping the flags
    from the preview call alone leaves every live-path test green, so pin it.
    `build=True` is passed too: a dry run declines BEFORE the build, so no
    `docker build` may appear in the plan.
    """
    with (
        _install(single.lab, [single.project]),
        patch.object(deploy_mod, "is_dry_run", return_value=True),
        pytest.raises(CommandNotRunError) as excinfo,
    ):
        await deploy("integration", parent="test3", build=True, force_recreate=True, pull="always")

    message = str(excinfo.value)
    assert "up -d --remove-orphans --force-recreate --pull always" in message
    assert "docker build" not in message


@pytest.mark.asyncio
async def test_dry_run_declines_below_the_adapter_so_its_content_is_in_the_command(single):
    """The adapter's env reaches the previewed command — proof it ran first.

    Without the move this assertion is unsatisfiable: the old arm fired
    before ``_plan_host``, so no adapter had contributed anything to show.
    """

    def _adapter(_facts):
        return AdapterResult(env={"FROM_ADAPTER": "yes"})

    with (
        _install(single.lab, [single.project]),
        patch.object(deploy_mod, "adapter_for", return_value=_adapter),
        patch.object(deploy_mod, "is_dry_run", return_value=True),
        pytest.raises(CommandNotRunError) as excinfo,
    ):
        await deploy("integration", parent="test3")

    message = str(excinfo.value)
    # The key reaches the previewed launcher (only the adapter sets it), and
    # its value is redacted like every other.
    assert "'FROM_ADAPTER=<redacted>'" in message
    assert "FROM_ADAPTER=yes" not in message


@pytest.mark.asyncio
async def test_dry_run_command_is_narrowed_by_services(tmp_path):
    """A ``services=`` narrowing shows in the previewed command, as it would run."""
    compose = _compose_file(
        tmp_path,
        "core",
        services=("api", "db"),
        text="services:\n  api:\n    image: alpine\n  db:\n    image: alpine\n",
    )
    project = _project("a", _frag(), composes=[compose])
    host = _wire(_host("test3", "10.10.200.13"))
    with (
        _install(_lab(host), [project]),
        patch.object(deploy_mod, "is_dry_run", return_value=True),
        pytest.raises(CommandNotRunError) as excinfo,
    ):
        await deploy("integration", parent="test3", services=["db"])

    message = str(excinfo.value)
    assert message.rstrip().endswith("up -d --remove-orphans db")


def test_a_preview_with_no_acting_host_says_so_rather_than_showing_nothing():
    """M6: the documented-unreachable arm, exercised rather than ledgered.

    `acting_hosts` cannot return empty from a resolvable selection (a winner
    always participates, and `validated_services` already refused a narrowing
    nothing declares), so the arm is driven directly. SUPPRESS THE PAYLOAD,
    NEVER THE ANNOUNCEMENT: an empty command list must still say why, not
    render as a plan that trails off.
    """
    note = deploy_mod._command_preview([])
    assert "no compose command to show" in note
    assert "docker compose" not in note


@pytest.mark.asyncio
async def test_dry_run_deploy_touches_no_device_before_it_declines(single):
    """MUTATION PROBE for the decline's POSITION: the transport saw nothing.

    The decline moved down past two phases; the guarantee it must keep is not
    "it still raises" but "nothing was contacted first". Asserted on the
    recorded transport (both spies), with a positive control on the same
    objects so a zero cannot come from a call that never reached the parent.
    """
    with (
        _install(single.lab, [single.project]),
        patch.object(deploy_mod, "is_dry_run", return_value=True),
        pytest.raises(CommandNotRunError),
    ):
        await deploy("integration", parent="test3")

    assert single.host.exec.await_count == 0, (
        f"a dry-run deploy ran command(s) on the parent before declining: {single.host.commands}"  # type: ignore[attr-defined]
    )
    assert single.host.put.await_count == 0, "a dry-run deploy staged files on the parent"

    # POSITIVE CONTROL, same objects, dry run off: the deploy runs to
    # completion and drives the parent, so the zeros above are the decline
    # talking and not a call that fell over somewhere harmless.
    with _install(single.lab, [single.project]):
        await deploy("integration", parent="test3")
    assert single.host.exec.await_count > 0
    assert single.host.put.await_count > 0


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["teardown", "deployed"])
async def test_teardown_and_deployed_dry_runs_carry_the_same_plan(single, verb):
    """M4: `--dry-run docker down` must tell you what `up` does."""

    async def _call_teardown():
        await teardown("integration", parent="test3")

    async def _call_deployed():
        async with deployed("integration", parent="test3"):
            pass

    call = _call_teardown if verb == "teardown" else _call_deployed
    with (
        _install(single.lab, [single.project]),
        patch.object(deploy_mod, "is_dry_run", return_value=True),
        pytest.raises(CommandNotRunError) as excinfo,
    ):
        await call()

    message = str(excinfo.value)
    assert "Resolved plan: test3 <- a[core]" in message
    # No compose command here, and no gap clause either: neither verb renders
    # one. `teardown` reads its files back from the parent, which a dry run
    # does not touch, and `deployed` declines above `deploy`. The clause the §12 ruling deleted
    # was the one that described the ABSENCE as a shortfall.
    assert "the exact compose command cannot be shown" not in message
    assert "docker compose -p" not in message


# ---------------------------------------------------------------------------
# teardown / deployed() report
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_full_teardown_returns_one_down_result_per_host(single):
    with _install(single.lab, [single.project]):
        report = await teardown("integration")
    assert isinstance(report, TeardownReport)
    assert report.use_case == "integration"
    assert list(report.hosts) == [single.host.id]
    (result,) = report.hosts[single.host.id]
    # Nothing was deployed from here, so nothing is staged: the label is all
    # there is to go by.
    assert result.command.endswith(" down --remove-orphans --timeout 1")
    assert report.ok


@pytest.mark.asyncio
async def test_full_teardown_reports_a_failed_down_and_still_unregisters(single):
    with _install(single.lab, [single.project]):
        await deploy("integration", parent="test3")
    assert "test3.integration.api" in single.lab.hosts

    wired = single.host.exec.side_effect

    async def _exec(cmd, *a, **kw):
        if " down " in cmd:
            return _fail("error during connect", command=cmd)
        return await wired(cmd, *a, **kw)

    single.host.exec.side_effect = _exec
    with _install(single.lab, [single.project]):
        report = await teardown("integration")
    assert not report.ok
    (result,) = report.failed[single.host.id]
    assert "error during connect" in result.output
    # the hosts were unregistered regardless: a stale registration is the worse outcome
    assert "test3.integration.api" not in single.lab.hosts


@pytest.mark.asyncio
async def test_partial_teardown_reports_stop_and_rm_per_acting_host(tmp_path):
    project = _project(
        "a", _frag(), composes=[_compose_file(tmp_path, "core", services=("api", "db"))]
    )
    host = _wire(_host("test3", "10.10.200.13"))
    lab = _lab(host)
    with _install(lab, [project]):
        report = await teardown("integration", services=["api"], parent="test3")
    stop, rm = report.hosts["test3"]
    assert stop.command.endswith("stop -t 1 api")
    assert rm.command.endswith("rm -f api")
    assert report.ok


@pytest.mark.asyncio
async def test_partial_teardown_skips_a_host_that_carries_none_of_the_services(tmp_path):
    """A host with nothing wanted is absent from the report; ok is decided by the acting hosts."""
    b_dir = tmp_path / "b"
    b_dir.mkdir()
    a = _project("a", _frag(), composes=[_compose_file(tmp_path, "core", services=("api",))])
    b = _project("b", _frag(), composes=[_compose_file(b_dir, "core", services=("db",))])
    edge = _wire(_host("test3", "10.10.200.13"))
    data = _wire(_host("alt2", "10.10.200.22"))
    lab = _lab(edge, data)
    with _install(lab, [a, b]), _split_by_project({"a": "test3", "b": "alt2"}):
        report = await teardown("integration", parent="test3", services=["api"])
    assert list(report.hosts) == ["test3"]
    assert report.ok


@pytest.mark.asyncio
async def test_partial_teardown_reports_a_failed_stop_in_the_report(tmp_path):
    project = _project("a", _frag(), composes=[_compose_file(tmp_path, "core", services=("api",))])
    host = _wire(_host("test3", "10.10.200.13"))

    async def _exec(cmd, *_a, **_kw):
        if cmd.endswith("stop -t 1 api"):
            return _fail("no such container")
        return _ok()

    host.exec = AsyncMock(side_effect=_exec)
    lab = _lab(host)
    with _install(lab, [project]):
        report = await teardown("integration", services=["api"], parent="test3")
    assert not report.ok
    assert [r.output for r in report.failed["test3"]] == ["no such container"]
    assert len(report.hosts["test3"]) == 2, "rm still ran after the failed stop"


@pytest.mark.asyncio
async def test_deployed_raises_when_its_teardown_fails(single):
    wired = single.host.exec.side_effect

    async def _exec(cmd, *a, **kw):
        if " down " in cmd:
            return _fail("error during connect", command=cmd)
        return await wired(cmd, *a, **kw)

    single.host.exec.side_effect = _exec
    with (
        _install(single.lab, [single.project]),
        patch.object(deploy_mod, "build_images", AsyncMock(return_value={})),
        pytest.raises(
            HostCommandError,
            match=(
                r"teardown of integration failed on test3.*"
                r"down --timeout 1.*error during connect"
            ),
        ),
    ):
        async with deployed("integration", own=True):
            pass


@pytest.mark.asyncio
async def test_deployed_body_exception_wins_over_a_failed_teardown(single, caplog):
    wired = single.host.exec.side_effect

    async def _exec(cmd, *a, **kw):
        if " down " in cmd:
            return _fail("error during connect")
        return await wired(cmd, *a, **kw)

    single.host.exec.side_effect = _exec
    with (
        _install(single.lab, [single.project]),
        patch.object(deploy_mod, "build_images", AsyncMock(return_value={})),
        caplog.at_level(logging.ERROR),
        pytest.raises(ValueError, match="body failed"),
    ):
        async with deployed("integration", own=True):
            raise ValueError("body failed")
    assert "teardown of integration failed on test3" in caplog.text


@pytest.mark.asyncio
async def test_deployed_body_exception_wins_over_a_teardown_that_refuses(single, caplog):
    """A teardown that cannot read its staging back raises; under a failed body that
    raise is logged, never allowed to replace the body's own exception."""
    wired = single.host.exec.side_effect

    async def _exec(cmd, *a, **kw):
        if "w() { for p in" in cmd:
            return _fail("ssh: connection reset")
        return await wired(cmd, *a, **kw)

    single.host.exec.side_effect = _exec
    with (
        _install(single.lab, [single.project]),
        patch.object(deploy_mod, "build_images", AsyncMock(return_value={})),
        caplog.at_level(logging.ERROR),
        pytest.raises(ValueError, match="body failed"),
    ):
        async with deployed("integration", own=True):
            raise ValueError("body failed")
    assert "teardown of integration failed: cannot read the staged compose files" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("dry", [True, False])
async def test_deploy_build_refuses_a_missing_dockerfile_before_anything_runs(
    single, tmp_path, dry, monkeypatch
):
    """``compose up --build <use-case>``: every image a build would use is checked first (#674)."""
    from otto.config.scope import DockerImage
    from otto.docker.build import DockerImageConfigError, check_project_images

    monkeypatch.setattr(deploy_mod, "check_project_images", check_project_images)
    ctx = tmp_path / "ctx"
    ctx.mkdir()
    image = DockerImage(name="api", dockerfile=ctx / "Dockerfile", context=ctx)
    project = fake_project(
        "a",
        docker_settings=SimpleNamespace(
            use_cases=single.project.docker_settings.use_cases,
            composes=single.project.docker_settings.composes,
            images=(image,),
        ),
    )
    with (
        _install(single.lab, [project]),
        patch.object(deploy_mod, "is_dry_run", return_value=dry),
        patch.object(deploy_mod, "build_images", AsyncMock(return_value={})) as builder,
        pytest.raises(DockerImageConfigError, match="dockerfile not found"),
    ):
        await deploy("integration", parent="test3", build=True)
    builder.assert_not_awaited()
    assert single.host.exec.await_count == 0


@pytest.mark.asyncio
async def test_deploy_build_dry_run_refuses_a_missing_context_files_source(
    single, tmp_path, monkeypatch
):
    """``-n compose up --build <use-case>`` hits the same ``context_files`` disk refusals."""
    from otto.config.scope import DockerImage
    from otto.docker.build import DockerImageConfigError, check_project_images

    monkeypatch.setattr(deploy_mod, "check_project_images", check_project_images)
    ctx = tmp_path / "ctx"
    ctx.mkdir()
    (ctx / "Dockerfile").write_text("FROM alpine\n")
    image = DockerImage(
        name="api",
        dockerfile=ctx / "Dockerfile",
        context=ctx,
        context_files=(("vendor/p.txt", tmp_path / "nope"),),
    )
    project = fake_project(
        "a",
        docker_settings=SimpleNamespace(
            use_cases=single.project.docker_settings.use_cases,
            composes=single.project.docker_settings.composes,
            images=(image,),
        ),
    )
    result = fake_bootstrap_result([project])
    with (
        active_context(single.lab, dry_run=True),
        patch("otto.bootstrap.bootstrap", return_value=result),
        patch.object(deploy_mod, "build_images", AsyncMock(return_value={})) as builder,
        pytest.raises(DockerImageConfigError, match="context_files"),
    ):
        await deploy("integration", parent="test3", build=True)
    builder.assert_not_awaited()
    assert single.host.exec.await_count == 0


# ---------------------------------------------------------------------------
# The receipt
# ---------------------------------------------------------------------------


def _receipts(host: UnixHost) -> "list[str]":
    """The text of every receipt the deploy put on *host*."""
    from otto.docker.receipt import RECEIPT_NAME

    return [text for name, _dir, text in host.staged if name == RECEIPT_NAME]  # type: ignore[attr-defined]


def _local(**kw):
    from otto.docker.receipt import local_receipt

    return local_receipt("integration", parent="test3", **kw)


@pytest.mark.asyncio
async def test_a_deploy_writes_the_receipt_of_its_inputs_after_up_before_registration(single):
    import json

    from otto.docker.receipt import RECEIPT_NAME, receipt_path

    order: "list[str]" = []
    wired = single.host.exec.side_effect

    async def _exec(cmd, *a, **kw):
        order.append("up" if " up -d" in cmd else "register" if "service=" in cmd else "exec")
        return await wired(cmd, *a, **kw)

    put = single.host.put.side_effect

    async def _put(paths, dest, mode=None):
        order.extend(f"put {Path(p).name}" for p in paths)
        return await put(paths, dest, mode=mode)

    single.host.exec.side_effect = _exec
    single.host.put.side_effect = _put
    with _install(single.lab, [single.project]):
        stack = await deploy("integration", parent="test3")
        expected = _local(build=False)

    (text,) = _receipts(single.host)
    assert json.loads(text) == {
        "version": expected.version,
        "deploy": expected.deploy,
        "build": None,
    }
    (dest,) = [d for name, d, _ in single.host.staged if name == RECEIPT_NAME]  # type: ignore[attr-defined]
    assert Path(dest) / RECEIPT_NAME == receipt_path(ROOT, stack.projects["test3"])
    at = order.index(f"put {RECEIPT_NAME}")
    assert order.index("up") < at < order.index("register")


@pytest.mark.asyncio
async def test_a_deploy_adds_only_the_receipt_transfer(single):
    """A project with no compose product: the same commands as before, one more put."""
    from otto.docker.receipt import RECEIPT_NAME

    async def _no_receipt(*_a, **_kw):
        return None

    baseline = _wire(_host("test3", "10.10.200.13"))
    with (
        _install(_lab(baseline), [single.project]),
        patch.object(deploy_mod, "write_receipt", side_effect=_no_receipt),
    ):
        await deploy("integration", parent="test3")
    with _install(single.lab, [single.project]):
        await deploy("integration", parent="test3")

    assert single.host.commands == baseline.commands  # type: ignore[attr-defined]
    before = [(n, d) for n, d, _t in baseline.staged]  # type: ignore[attr-defined]
    after = [(n, d) for n, d, _t in single.host.staged]  # type: ignore[attr-defined]
    extra = [entry for entry in after if entry not in before]
    assert [e for e in after if e not in extra] == before
    assert [n for n, _d in extra] == [RECEIPT_NAME]


@pytest.mark.asyncio
async def test_a_building_deploy_records_the_build_digest(single):
    project = _project("a", _frag(), composes=[single.compose], images=("img",))
    with (
        _install(single.lab, [project]),
        patch.object(deploy_mod, "build_images", AsyncMock(return_value={})),
    ):
        await deploy("integration", parent="test3", build=True)
        expected = _local(build=True)

    assert expected.build is not None
    assert expected.build in _receipts(single.host)[0]


@pytest.mark.asyncio
async def test_a_failed_build_writes_no_receipt(tmp_path):
    project = _project("a", _frag(), composes=[_compose_file(tmp_path, "core")], images=("img",))
    host = _wire(_host("test3", "10.10.200.13"))
    failed = {"img": ImageBuild("img", [], None, _fail("no such base image"))}
    with (
        _install(_lab(host), [project]),
        patch.object(deploy_mod, "build_images", AsyncMock(return_value=failed)),
        pytest.raises(HostCommandError),
    ):
        await deploy("integration", parent="test3", build=True)

    assert _receipts(host) == []


@pytest.mark.asyncio
async def test_a_failed_up_writes_no_receipt(single):
    wired = single.host.exec.side_effect

    async def _exec(cmd, *a, **kw):
        if " up -d" in cmd:
            single.host.commands.append(cmd)
            return _fail("port already allocated")
        return await wired(cmd, *a, **kw)

    single.host.exec.side_effect = _exec
    with _install(single.lab, [single.project]), pytest.raises(HostCommandError):
        await deploy("integration", parent="test3")

    assert _receipts(single.host) == []


@pytest.mark.asyncio
async def test_a_failed_receipt_write_rolls_the_stack_back_with_no_host_registered(single):
    from otto.result import Result

    put = single.host.put.side_effect

    async def _put(paths, dest, mode=None):
        if any(Path(p).name == "otto-receipt.json" for p in paths):
            return Result(status=Status.Failed, msg="disk full")
        return await put(paths, dest, mode=mode)

    single.host.put.side_effect = _put
    with (
        _install(single.lab, [single.project]),
        pytest.raises(HostCommandError, match="disk full"),
    ):
        await deploy("integration", parent="test3")

    assert [c for c in single.host.commands if " down " in c]  # type: ignore[attr-defined]
    assert not [c for c in single.host.commands if "service=" in c]  # type: ignore[attr-defined]
    assert "api" not in single.lab.hosts


@pytest.mark.asyncio
async def test_the_receipt_is_taken_before_any_input_is_read(single):
    """An input that changes during the deploy leaves a receipt that no longer matches."""
    real = deploy_mod._plan_host

    def _plan_host(**kw):
        single.compose.path.write_text(single.compose.path.read_text() + "# edited\n")
        return real(**kw)

    with (
        _install(single.lab, [single.project]),
        patch.object(deploy_mod, "_plan_host", side_effect=_plan_host),
    ):
        await deploy("integration", parent="test3")
        after = _local(build=False)

    assert after.deploy not in _receipts(single.host)[0]


@pytest.mark.asyncio
async def test_a_dry_run_writes_no_receipt(single):
    with (
        _install(single.lab, [single.project]),
        patch.object(deploy_mod, "is_dry_run", return_value=True),
        pytest.raises(CommandNotRunError),
    ):
        await deploy("integration", parent="test3")

    assert _receipts(single.host) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kw",
    [{"env": {"X": "1"}}, {"services": ["api"]}],
    ids=["env", "narrowed"],
)
async def test_a_deploy_with_caller_choices_is_not_the_plain_receipt(single, tmp_path, kw):
    """A stack the verb brought up with --env or narrowed services never reads as the plain one."""
    compose = _compose_file(tmp_path, "core", services=("api", "db"))
    project = _project("a", _frag(), composes=[compose])
    with _install(single.lab, [project]):
        await deploy("integration", parent="test3", **kw)
        plain = _local(build=False)

    assert plain.deploy not in _receipts(single.host)[0]


@pytest.mark.asyncio
async def test_a_failed_receipt_write_on_an_already_running_stack_leaves_it_up(single):
    """Someone else's stack stays up, nothing new is registered, and no receipt is left."""
    from otto.result import Result

    _wire(single.host, already_up=True)
    put = single.host.put.side_effect

    async def _put(paths, dest, mode=None):
        if any(Path(p).name == "otto-receipt.json" for p in paths):
            return Result(status=Status.Failed, msg="disk full")
        return await put(paths, dest, mode=mode)

    single.host.put.side_effect = _put
    with (
        _install(single.lab, [single.project]),
        pytest.raises(HostCommandError, match="disk full"),
    ):
        await deploy("integration", parent="test3")

    assert not [c for c in single.host.commands if " down " in c]  # type: ignore[attr-defined]
    assert not [c for c in single.host.commands if "service=" in c]  # type: ignore[attr-defined]
    assert "api" not in single.lab.hosts
    assert _receipts(single.host) == []


class _StagedError(RuntimeError):
    """Raised by the staging stand-in once it has the deploy's image references."""


@pytest.mark.asyncio
async def test_a_deploy_trusts_every_participant_s_images_then_those_its_files_name(
    tmp_path, monkeypatch
):
    from otto.docker.staging import TrustedRefs

    captured: list = []

    async def stage(*_args, trusted_refs, **_kw):
        captured.append(trusted_refs)
        raise _StagedError

    monkeypatch.setattr(deploy_mod, "stage_use_case", stage)
    text = "services:\n  api:\n    image: redis:7\n  web:\n    image: ${WEB}\n"
    a = _project(
        "a", _frag(), composes=[_compose_file(tmp_path, "core", text=text)], images=("img",)
    )
    b = _project(
        "b",
        _frag(composes=("side",)),
        composes=[_compose_file(tmp_path, "side", services=("web",))],
        images=("other",),
    )
    lab = _lab(_wire(_host("test3", "10.10.200.13")))
    with _install(lab, [a, b]), pytest.raises(_StagedError):
        await deploy("integration", parent="test3")

    [trusted] = captured
    assert trusted() == TrustedRefs(
        ("img:latest", "other:latest", "redis:7", "alpine"), skipped=True
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("writes", [False, True], ids=["wrote-nothing", "wrote-a-file"])
async def test_a_render_leaves_its_scratch_dir_only_when_an_adapter_wrote_there(single, writes):
    """An empty ``otto-adapter-*`` dir is removed; one an adapter wrote into is kept (#1803).

    Every render made a scratch dir and never removed it, so test suites and
    gates left thousands of empty dirs in the OS temp dir. An adapter runs
    inside the render and nothing writes there after it, so an empty dir at
    the end is never needed; a written one may be named by the returned text.
    """
    seen: "list[Path]" = []

    def _adapter(facts):
        scratch = Path(str(facts["scratch_dir"]))
        seen.append(scratch)
        if writes:
            (scratch / "generated.env").write_text("A=1\n")
        return AdapterResult(env={"FROM_ADAPTER": "yes"})

    with (
        _install(single.lab, [single.project]),
        patch.object(deploy_mod, "adapter_for", return_value=_adapter),
        patch.object(deploy_mod, "is_dry_run", return_value=True),
        pytest.raises(CommandNotRunError),
    ):
        await deploy("integration", parent="test3")

    assert len(seen) == 1
    assert seen[0].is_dir() is writes
    if writes:
        (seen[0] / "generated.env").unlink()
        seen[0].rmdir()
