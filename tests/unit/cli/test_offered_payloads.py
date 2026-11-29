"""TAB offers only the payload values the run's projects contribute, through one function.

The world is ``tests/_fixtures/scope_worlds.py``'s: ``a`` (``alpha.*``,
requiring ``lib``), ``b`` (``beta.*``) and ``lib`` (``gamma.*``). ``-l beta1``
keeps ``b`` alone, so each of ``a``'s use-cases, images, services,
``--project`` name, inventory names, container ids and test names is dropped
from its TAB (:func:`otto.cli.completers.offered_values` and
:func:`~otto.cli.completers.offered_roots`); ``-l alpha1`` keeps ``a``, whose
required ``lib`` takes no part in the walk, so ``lib``'s payloads stay hidden
too. ``-l <TAB>`` itself offers the writer's ``offered_labs``, whatever
``-E`` says, and every lab once an ``-I`` name forces a project on.
"""

import json
import os
import subprocess
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import click
import pytest

from otto.cli import docker as docker_cli
from otto.cli.completers import lab_scoped_host_ids, offered_roots, offered_values
from otto.config import collected_tests as ct
from otto.config import completion_cache as cc
from otto.config.completion_cache import ObservedDockerState
from tests._fixtures.clickctx import chain

pytestmark = pytest.mark.usefixtures("scope_world")


def _ctx(
    *names: str,
    labs: "list[str] | None" = None,
    exclude: "list[str] | None" = None,
    include: "list[str] | None" = None,
    **params,
):
    """The leaf context a TAB on ``otto [-l LABS] [-I INCLUDE] [-E EXCLUDE] <names...>`` hands
    a completer."""
    root_params: dict[str, Any] = {
        "labs": labs,
        "include_projects": include or [],
        "exclude_projects": exclude or [],
    }
    leaf = chain("otto", *names, root_params=root_params)
    node: "click.Context | None" = leaf
    while node is not None:
        node.resilient_parsing = True
        node = node.parent
    if names:  # with none, the leaf is the root, whose params are the selection
        leaf.params = dict(params)
    return leaf


def _records() -> "list[dict[str, Any]]":
    from otto.config.scope import scope_records
    from otto.declared import get_projects

    return scope_records(get_projects())


def _names(**keys: Any) -> "dict[str, Any]":
    """A warm ``names`` payload: the world's scope records and *keys*."""
    return {"project_scopes": _records(), **keys}


@pytest.fixture
def warm(monkeypatch):
    """Install *names* as the completion snapshot: ``warm(names)``."""

    def install(names: "dict[str, Any]") -> None:
        monkeypatch.setattr("otto.registry.get_completion_names", lambda: names)

    return install


@pytest.fixture
def no_collector(monkeypatch):
    """Every attributed enumeration refuses: an owner lookup must come from the cache."""

    def refuse(projects):
        raise AssertionError("an attributed enumeration was asked on a warm path")

    for key in cc.PAYLOAD_OWNERS:
        monkeypatch.setitem(cc.PAYLOAD_OWNERS, key, refuse)


# --- each owned payload -------------------------------------------------------


def test_a_dropped_projects_use_case_is_not_offered(warm, no_collector):
    warm(
        _names(
            docker_use_cases=["a-uc", "b-uc", "shared"],
            owners={"docker_use_cases": {"a-uc": ["a"], "b-uc": ["b"], "shared": ["a", "b", "a"]}},
        )
    )
    tab = docker_cli._use_case_completer
    assert tab(_ctx("docker", "compose", "up", labs=["beta1"]), "") == ["b-uc", "shared"]
    assert tab(_ctx("docker", "compose", "up", labs=["alpha1"]), "") == ["a-uc", "shared"]
    assert tab(_ctx("docker", "compose", "up"), "") == ["a-uc", "b-uc", "shared"]
    assert tab(_ctx("docker", "compose", "up", exclude=["b"]), "") == ["a-uc", "shared"]


def test_a_dropped_projects_image_is_not_offered_nor_in_image_rms_declared_half(warm, no_collector):
    warm(
        _names(
            docker_images=["a-img", "b-img"],
            docker_hosts=[],
            owners={"docker_images": {"a-img": ["a"], "b-img": ["b", "b"]}},
        )
    )
    assert docker_cli._image_completer(_ctx("docker", "build", labs=["beta1"]), "") == ["b-img"]
    observed = ObservedDockerState(["a-img:1"], [], [], [])
    with (
        patch("otto.config.completion_cache.read_docker_observed", return_value=observed),
        patch("otto.config.project.discover", return_value=SimpleNamespace(projects=[])),
    ):
        ctx = _ctx("docker", "image", "rm", labs=["beta1"], parent="h")
        # The declared half drops a's image; what the daemon listed stays.
        assert docker_cli._image_ref_completer(ctx, "") == ["b-img", "a-img:1"]


def test_a_shared_service_name_follows_its_use_cases_owner(warm, no_collector):
    warm(
        _names(
            docker_services_by_use_case={"alpha-stack": ["web"], "beta-stack": ["cache", "web"]},
            owners={
                "docker_services_by_use_case": {
                    "alpha-stack": {"web": ["a"]},
                    "beta-stack": {"web": ["b"], "cache": ["a"]},
                }
            },
        )
    )
    tab = docker_cli._service_completer

    def up(use_case: str, **switches: Any) -> "list[str]":
        return tab(_ctx("docker", "compose", "up", use_case=use_case, **switches), "")

    assert up("alpha-stack", labs=["beta1"]) == []
    assert up("beta-stack", labs=["beta1"]) == ["web"]
    assert up("alpha-stack", labs=["alpha1"]) == ["web"]
    assert up("beta-stack") == ["cache", "web"]


def test_a_dropped_project_is_not_offered_to_project(warm, no_collector):
    warm(
        _names(
            active_projects=["a", "b", "lib"],
            owners={"active_projects": {"a": ["a"], "b": ["b"], "lib": ["lib"]}},
        )
    )
    tab = docker_cli._active_project_completer
    assert tab(_ctx("docker", "build", labs=["beta1"]), "") == ["b"]
    assert tab(_ctx("docker", "build"), "") == ["a", "b", "lib"]


def test_a_dropped_projects_inventory_name_is_not_offered(warm, no_collector):
    from otto.cli.inventory import _inventory_name_completer

    warm(
        _names(
            inventory_names=["a-inv", "b-inv", "default", "mine"],
            owners={
                "inventory_names": {
                    "a-inv": ["a"],
                    "b-inv": ["b"],
                    "default": ["a", None],
                    "mine": [None],
                }
            },
        )
    )
    ctx = _ctx("inventory", "show", labs=["beta1"])
    assert _inventory_name_completer(ctx, "") == ["b-inv", "default", "mine"]


def test_a_dropped_projects_container_id_is_not_offered(warm, no_collector):
    from otto.host.builtin_hosts import builtin_host_ids

    warm(
        _names(
            hosts=["beta1-host", "h.a.web", "h.b.web", *builtin_host_ids()],
            hosts_by_lab={"beta1": ["beta1-host", "h.a.web", "h.b.web"]},
            owners={"hosts": {"h.a.web": ["a"], "h.b.web": ["b"]}},
        )
    )
    in_lab = lab_scoped_host_ids(_ctx("host", labs=["beta1"]))
    assert "h.a.web" not in in_lab
    assert {"beta1-host", "h.b.web", *builtin_host_ids()} <= set(in_lab)
    # No lab, but -E: the fleet, minus the excluded project's containers.
    fleet = lab_scoped_host_ids(_ctx("host", exclude=["b"]))
    assert "h.b.web" not in fleet
    assert {"beta1-host", "h.a.web"} <= set(fleet)


# --- one function, its gates and its owner lookup -------------------------------


def test_nothing_filtered_returns_the_values_and_asks_no_owner(monkeypatch, no_collector):
    monkeypatch.setattr("otto.registry.get_completion_names", lambda: None)
    values = ["z", "a-uc", "a-uc"]
    assert offered_values(_ctx("docker", "compose", "up"), "docker_use_cases", values) == values
    assert offered_roots(_ctx("test")) is None


def test_an_unscoped_leaf_offers_every_projects_values(warm, no_collector):
    from otto.cli.invoke import SCOPED_ATTR

    warm(_names(owners={"docker_use_cases": {"a-uc": ["a"]}}))
    ctx = _ctx("docker", "compose", "up", labs=["beta1"])

    def callback() -> None:  # pragma: no cover — never invoked, only read for its marker
        pass

    setattr(callback, SCOPED_ATTR, False)
    ctx.command.callback = callback
    assert offered_values(ctx, "docker_use_cases", ["a-uc"]) == ["a-uc"]
    assert offered_roots(ctx) is None


def test_one_gate_decides_for_payloads_and_test_tables(warm, monkeypatch, no_collector):
    from otto.cli import completers

    warm(_names(owners={**{k: {} for k in cc.PAYLOAD_OWNERS}, "docker_use_cases": {"a-uc": ["a"]}}))
    compose = _ctx("docker", "compose", "up", labs=["beta1"])
    assert offered_values(compose, "docker_use_cases", ["a-uc"]) == []
    assert offered_roots(_ctx("test", labs=["beta1"])) == ["/projects/b"]
    monkeypatch.setattr(completers, "payloads_filtered", lambda ctx: False)
    compose = _ctx("docker", "compose", "up", labs=["beta1"])
    assert offered_values(compose, "docker_use_cases", ["a-uc"]) == ["a-uc"]
    assert offered_roots(_ctx("test", labs=["beta1"])) is None


def test_a_cold_lookup_asks_that_keys_enumeration_alone(monkeypatch, no_collector):
    asked: "list[str]" = []

    def use_cases(projects):
        asked.append("docker_use_cases")
        return {"a-uc": ["a"], "b-uc": ["b"]}

    monkeypatch.setitem(cc.PAYLOAD_OWNERS, "docker_use_cases", use_cases)
    monkeypatch.setattr("otto.registry.get_completion_names", lambda: None)
    monkeypatch.setattr(cc, "collect_docker_use_case_names", lambda projects: ["a-uc", "b-uc"])
    ctx = _ctx("docker", "compose", "up", labs=["beta1"])
    assert docker_cli._use_case_completer(ctx, "") == ["b-uc"]
    assert asked == ["docker_use_cases"]


def test_an_installed_caches_owners_answer_even_an_empty_map(warm, no_collector):
    # Every owned key is in an installed cache's owners (its validator refuses
    # one missing): an empty map owns nothing, and no enumeration is asked.
    assert not cc.names_key_valid({"owners": {"docker_use_cases": {}}}, "owners")
    warm(_names(docker_images=["a-img", "b-img"], owners={key: {} for key in cc.PAYLOAD_OWNERS}))
    tab = docker_cli._image_completer
    assert tab(_ctx("docker", "build", labs=["beta1"]), "") == ["a-img", "b-img"]


# --- test names: the kept projects' tables, and nothing of the others ----------


def _table(*names: str, env: int = 1) -> SimpleNamespace:
    return SimpleNamespace(env={"v": env}, names=list(names), markers=[f"m_{n}" for n in names])


@pytest.fixture
def tables(monkeypatch, tmp_path):
    """``a``'s table is cold (another ``env``), ``b``'s and ``lib``'s warm; records each check.

    The tables were last checked just now (a fresh ``tests`` marker beside the
    cache), so no check is due until a test dates the marker (:func:`_date_check`).
    """
    checked: "list[str]" = []
    stored = {
        "/projects/a": _table("test_a", env=0),
        "/projects/b": _table("test_b"),
        "/projects/lib": _table("test_lib"),
    }

    def read_tables(projects):
        return {str(p.root): stored[str(p.root)] for p in projects if str(p.root) in stored}

    def current_env(project):
        checked.append(project.name)
        return {"v": 1}

    def wait() -> bool:
        checked.append("waited")
        return False

    def spawn() -> None:
        checked.append("spawned")

    monkeypatch.setattr(ct, "_cache_path", lambda: tmp_path / "cache.json")
    monkeypatch.setattr(ct, "read_tables", read_tables)
    monkeypatch.setattr(ct, "current_env", current_env)
    monkeypatch.setattr(ct, "_expired", lambda table: False)
    _date_check(tmp_path, "fresh")
    monkeypatch.setattr(cc, "run_collect_child", wait)
    monkeypatch.setattr(cc, "request_collect_refresh", spawn)
    monkeypatch.setattr("otto.registry.get_completion_names", lambda: None)
    return checked


def _date_check(cache_dir, when: str) -> None:
    """Date the tables' last check beside *cache_dir*: ``fresh``, ``expired`` or ``missing``."""
    from otto.config.cache_maintenance import CHECK_WINDOW_SECONDS, marker_path

    marker = marker_path(cache_dir, "tests")
    if when == "missing":
        marker.unlink(missing_ok=True)
        return
    marker.touch()
    if when == "expired":
        then = time.time() - CHECK_WINDOW_SECONDS - 60
        os.utime(marker, (then, then))


@pytest.mark.parametrize("when", ["missing", "expired"])
def test_no_kept_project_asks_for_no_check(tables, tmp_path, when):
    from otto.cli.test import _markers_completer, _names_completer
    from otto.suite.markers import OTTO_MARKERS

    _date_check(tmp_path, when)
    # No project's patterns match `zeta1`: no table could answer, so none is checked.
    ctx = _ctx("test", labs=["zeta1"])
    assert _names_completer(ctx, "") == []
    assert _markers_completer(_ctx("test", labs=["zeta1"]), "") == sorted(OTTO_MARKERS)
    assert tables == []
    # Positive control: a project that takes part has the due check asked for.
    assert _names_completer(_ctx("test", labs=["beta1"]), "") == ["test_b"]
    assert tables == ["b", "spawned"]


def test_a_dropped_projects_test_names_are_not_offered(tables):
    from otto.cli.test import _names_completer

    assert _names_completer(_ctx("test", labs=["beta1"]), "") == ["test_b"]


def test_dropped_cold_table_neither_waits_nor_spawns(tables):
    from otto.cli.test import _names_completer

    assert _names_completer(_ctx("test", labs=["beta1"]), "") == ["test_b"]
    # a's cold table: its environment is not even checked, so nothing waits or spawns.
    assert tables == ["b"]
    # Without the lab, a takes part, and its cold table is waited for once.
    tables.clear()
    _names_completer(_ctx("test"), "")
    assert tables == ["a", "b", "lib", "waited"]


def test_required_dropped_project_payloads_hidden(tables, warm, no_collector):
    from otto.cli.test import _names_completer

    # a keeps lib in sight (its standalone instructions run), but the walk and
    # `otto test` skip lib: none of its test names or docker names are offered.
    assert offered_roots(_ctx("test", labs=["alpha1"])) == ["/projects/a"]
    assert "test_lib" not in _names_completer(_ctx("test", labs=["alpha1"]), "")
    assert tables == ["a", "waited"]
    warm(_names(owners={"docker_use_cases": {"lib-uc": ["lib"], "a-uc": ["a"]}}))
    ctx = _ctx("docker", "compose", "up", labs=["alpha1"])
    assert offered_values(ctx, "docker_use_cases", ["a-uc", "lib-uc"]) == ["a-uc"]


def test_builtin_markers_survive_zero_kept_tables(tables):
    from otto.cli.test import _markers_completer
    from otto.suite.markers import OTTO_MARKERS

    # No project's patterns match `zeta1`: no table is read, otto's markers remain.
    ctx = _ctx("test", labs=["zeta1"])
    assert offered_roots(ctx) == []
    assert _markers_completer(ctx, "") == sorted(OTTO_MARKERS)
    assert tables == []
    assert _markers_completer(_ctx("test", labs=["beta1"]), "") == sorted(
        {"m_test_b", *OTTO_MARKERS}
    )


# --- the cache-off live child ------------------------------------------------


def test_cache_off_live_child_collects_kept_roots_only(monkeypatch):
    from otto.cli.test import _names_completer
    from otto.declared import get_projects

    started: "list[dict[str, str]]" = []

    def wait_for_child(command, *, stdout):
        started.append(command.env)
        return subprocess.CompletedProcess(
            command.argv, 0, stdout=json.dumps({"names": ["test_b"], "markers": []})
        )

    monkeypatch.setattr(ct, "_cache_path", lambda: None)
    monkeypatch.setattr(cc, "_wait_for_child", wait_for_child)
    monkeypatch.setattr("otto.registry.get_completion_names", lambda: None)
    monkeypatch.delenv(cc.COLLECT_ROOTS_ENV_VAR, raising=False)

    assert _names_completer(_ctx("test", labs=["beta1"]), "") == ["test_b"]
    assert json.loads(started[-1][cc.COLLECT_ROOTS_ENV_VAR]) == ["/projects/b"]
    # Unfiltered, the child is told nothing: it collects every project.
    _names_completer(_ctx("test"), "")
    assert cc.COLLECT_ROOTS_ENV_VAR not in started[-1]
    # No project takes part: no child at all.
    started.clear()
    assert _names_completer(_ctx("test", labs=["zeta1"]), "") == []
    assert started == []

    # The child's side: only the projects at the roots it was handed are collected.
    refreshed: "list[list[str]]" = []

    def refresh(projects):
        refreshed.append([p.name for p in projects])
        return [None for _ in projects]

    monkeypatch.setattr("otto.utils.answer_channel", _null_channel)
    monkeypatch.setenv(cc.COLLECT_ROOTS_ENV_VAR, json.dumps(["/projects/b"]))
    assert ct.live_collect_main(get_projects, refresh, roots=cc.live_collect_roots()) == 0
    assert refreshed == [["b"]]


def _null_channel():
    import contextlib
    import io

    return contextlib.nullcontext(io.StringIO())


@pytest.mark.parametrize(
    ("raw", "expected"), [("not json", None), ('["a", 3]', None), ("{}", None)]
)
def test_a_malformed_roots_variable_reads_as_absent(monkeypatch, raw, expected):
    monkeypatch.setenv(cc.COLLECT_ROOTS_ENV_VAR, raw)
    assert cc.live_collect_roots() is expected


# --- -l <TAB> ----------------------------------------------------------------


def test_lab_completes_offered_labs_and_every_lab_under_an_include(warm):
    from otto.cli.main import _lab_completer

    warm(_names(labs=["alpha1", "beta1", "zeta1"], offered_labs=["alpha1", "beta1"]))
    assert _lab_completer(_ctx(), "") == ["alpha1", "beta1"]
    assert _lab_completer(_ctx(exclude=["a"]), "") == ["alpha1", "beta1"]
    # An -I name forces its project on under any lab: every lab is accepted, so offered.
    every = ["alpha1", "beta1", "zeta1"]
    assert _lab_completer(_ctx(include=["a"]), "") == every
    assert _lab_completer(_ctx(include=["a"], exclude=["b"]), "") == every


def test_a_cold_lab_tab_under_an_include_asks_every_lab(monkeypatch):
    from otto.cli.main import _lab_completer

    monkeypatch.setattr("otto.registry.get_completion_names", lambda: None)
    monkeypatch.setattr(cc, "collect_offered_lab_names", lambda projects: ["alpha1"])
    monkeypatch.setattr(cc, "collect_lab_names", lambda projects: ["alpha1", "zeta1"])
    assert _lab_completer(_ctx(), "") == ["alpha1"]
    assert _lab_completer(_ctx(include=["a"]), "") == ["alpha1", "zeta1"]


@pytest.mark.parametrize("bad", [["alpha1", 3], "alpha1", [None]])
def test_malformed_labs_under_an_include_fall_back_to_the_live_answer(warm, monkeypatch, bad):
    from otto.cli.main import _lab_completer

    monkeypatch.setattr(cc, "collect_lab_names", lambda projects: ["live1"])
    warm(_names(labs=bad, offered_labs=["alpha1"]))
    assert _lab_completer(_ctx(include=["a"]), "") == ["live1"]


@pytest.mark.parametrize("bad", [["alpha1", 3], "alpha1", [None], [["alpha1"]]])
def test_malformed_offered_labs_fall_back_to_the_live_answer(warm, monkeypatch, bad):
    from otto.cli.main import _lab_completer

    monkeypatch.setattr(cc, "collect_offered_lab_names", lambda projects: ["live1"])
    warm(_names(offered_labs=bad))
    assert _lab_completer(_ctx(), "") == ["live1"]


@pytest.mark.parametrize("key", ["labs", "offered_labs", "builtin_markers"])
@pytest.mark.parametrize("bad", [["x", 3], [None], [{"x": 1}], "x"])
def test_the_names_wall_checks_name_lists_element_by_element(key, bad):
    assert cc.names_key_valid({key: ["x", "y"]}, key)
    assert not cc.names_key_valid({key: bad}, key)
