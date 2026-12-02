"""The one use-case site the verbs share: what each verb asks of it, and when.

The acting selection is computed only when a verb asks for it, so
``teardown`` and the legs of ``deployed`` that never asked before still
work on a configuration ``deploy`` would refuse, and ``deploy`` logs and
raises in its own order.
"""

import logging
from unittest.mock import patch

import pytest

from otto.docker import resolve as resolve_mod
from otto.docker.deployment import deploy, deployed, teardown
from otto.result import CommandNotRunError

from .deploy_doubles import _compose_file, _host, _install, _lab, _project, _wire
from .test_resolve_select import _frag


@pytest.fixture(autouse=True)
def _suffix(monkeypatch):
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")


@pytest.fixture(autouse=True)
def _admit_all_scopes():
    with patch.object(resolve_mod, "scope_for_project", return_value=None):
        yield


def _conflicting(tmp_path):
    """Two composes naming different users for one service: ``deploy`` refuses them."""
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
    return host, _lab(host), [a, b]


@pytest.mark.asyncio
async def test_teardown_takes_down_a_stack_whose_config_now_conflicts(tmp_path):
    host, lab, projects = _conflicting(tmp_path)
    with _install(lab, projects):
        report = await teardown("integration", parent="test3")
    assert report.ok
    assert [c for c in host.commands if " down " in c]


@pytest.mark.asyncio
async def test_a_dry_run_teardown_of_a_conflicting_config_declines_with_its_plan(tmp_path):
    host, lab, projects = _conflicting(tmp_path)
    with (
        _install(lab, projects),
        patch("otto.docker.deployment.is_dry_run", return_value=True),
        pytest.raises(CommandNotRunError, match="teardown"),
    ):
        await teardown("integration", parent="test3")
    assert host.commands == []


@pytest.mark.asyncio
async def test_a_dry_run_deployed_of_a_conflicting_config_declines_with_its_plan(tmp_path):
    _, lab, projects = _conflicting(tmp_path)
    with (
        _install(lab, projects),
        patch("otto.docker.deployment.is_dry_run", return_value=True),
        pytest.raises(CommandNotRunError, match="deployed"),
    ):
        async with deployed("integration", parent="test3"):
            pass


@pytest.mark.asyncio
async def test_deploy_logs_the_displacements_before_the_selection_warns_or_refuses(
    tmp_path, caplog
):
    """Displacements first; then the duplicate-service warning; then the users refusal."""
    winner = _project(
        "a",
        _frag(composes=("acore",), provides="db", priority=1),
        composes=[_compose_file(tmp_path, "acore", users=(("api", "postgres"),))],
    )
    loser = _project(
        "c",
        _frag(composes=("ccore",), provides="db"),
        composes=[_compose_file(tmp_path, "ccore")],
    )
    twin = _project(
        "b",
        _frag(composes=("bcore",)),
        composes=[_compose_file(tmp_path, "bcore", users=(("api", "root"),))],
    )
    host = _wire(_host("test3", "10.10.200.13"))
    with (
        _install(_lab(host), [winner, loser, twin]),
        caplog.at_level(logging.INFO, logger="otto.docker.deployment"),
        pytest.raises(ValueError, match="conflicting declared users"),
    ):
        await deploy("integration", parent="test3")
    messages = [r.getMessage() for r in caplog.records]
    displaced = next(i for i, m in enumerate(messages) if "use-case integration:" in m)
    twice = next(i for i, m in enumerate(messages) if "api" in m and i != displaced)
    assert displaced < twice


def test_the_site_reads_the_parent_only_when_asked(monkeypatch):
    """A verb that never names the parent (``deployed(own=True)``) never reads it."""
    from types import SimpleNamespace

    from otto.docker import deployment

    monkeypatch.setattr(
        deployment, "resolve_use_case", lambda *_a, **_k: SimpleNamespace(selection=None)
    )
    monkeypatch.setattr(deployment, "validated_services", lambda *_a: None)
    site = deployment.use_case_site("integration", parent=None)
    assert site.services_filter is None
    with pytest.raises(AttributeError):
        _ = site.parent
