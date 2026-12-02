"""Completion never leaves a host out of a lab ``--lab`` loads it in.

Completion may offer more than dispatch loads (a lab it then refuses), never
less. The corpus holds the shapes where the two used to disagree: one source
declaring two machines under one id (each in its own lab), a pattern that
reaches a lab only another project declares, and an id two projects list.
Every lab is then built the way ``otto --lab`` builds it
(:func:`otto.session.build_lab`) and each host it constructs must be in
completion's hosts for that lab, through both by-lab readers.
"""

import json
import os

import pytest

from otto.config import completion_cache as cc
from otto.host.builtin_hosts import builtin_host_ids
from tests._fixtures.labdata import write_lab_json
from tests._fixtures.project_scaffold import make_project

_CREDS = [{"login": "u", "password": "p"}]
_SOURCES = '[[lab.sources]]\nbackend = "json"\npaths = ["lab1", "lab2"]\n'


def _host(ip: str) -> dict:
    return {"ip": ip, "creds": _CREDS}


@pytest.fixture
def two_projects(tmp_path, monkeypatch):
    from otto.config.project import discover

    a = make_project(tmp_path / "a", name="proj-a", extra=_SOURCES)
    b = make_project(tmp_path / "b", name="proj-b", extra=_SOURCES)

    # Project a, one source of two files. One id, two machines: ``x-cpu-1`` at
    # .1 in ``bench`` and ``x`` + board ``cpu`` slot 1 at .2 in ``spare``. And
    # a pattern that reaches ``lab-b``, which only project b declares.
    (a / "lab1").mkdir()
    (a / "lab1" / "lab.json").write_text(
        json.dumps(
            {
                "labs": {"bench": {"resources": []}},
                "elements": [
                    {"name": "x-cpu-1", "labs": ["bench"], "hosts": [_host("10.0.0.1")]},
                    {"name": "p", "labs": ["bench", "lab-.*"], "hosts": [_host("10.0.0.5")]},
                ],
                "links": [],
            }
        )
    )
    write_lab_json(
        a / "lab2" / "lab.json",
        [
            {
                "ip": "10.0.0.2",
                "element": "x",
                "board": "cpu",
                "slot": 1,
                "creds": _CREDS,
                "labs": ["spare"],
            }
        ],
    )
    # Project b: its own lab, and an id project a also lists (another machine).
    write_lab_json(
        b / "lab1" / "lab.json",
        [
            {"ip": "10.0.1.1", "element": "q", "creds": _CREDS, "labs": ["lab-b"]},
            {
                "ip": "10.0.1.2",
                "element": "x",
                "board": "cpu",
                "slot": 1,
                "creds": _CREDS,
                "labs": ["lab-b"],
            },
        ],
    )
    monkeypatch.setenv("OTTOPATH", os.pathsep.join([str(a), str(b)]))
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("OTTO_LAB", raising=False)
    return discover().projects


def test_every_host_a_lab_loads_is_offered_under_that_lab(two_projects):
    from otto.session import build_lab

    by_lab = cc.collect_host_ids_by_lab(two_projects)
    labs = cc.collect_lab_names(two_projects)
    assert {"bench", "spare", "lab-b"} <= set(labs), "positive control: the corpus declares them"

    builtins = set(builtin_host_ids())
    checked = 0
    for lab in labs:
        loaded = set(build_lab(two_projects, labs=[lab]).hosts) - builtins
        live = set(cc.collect_host_ids(two_projects, lab_names=[lab]))
        assert loaded <= set(by_lab[lab]), f"{loaded - set(by_lab[lab])} missing under {lab!r}"
        assert loaded <= live, f"{loaded - live} missing from the live answer for {lab!r}"
        checked += len(loaded)
    assert checked >= 5, "positive control: hosts were compared"
    assert "x-cpu-1" in by_lab["spare"], "the second machine's lab (one source)"
    assert "p" in by_lab["lab-b"], "the pattern reaches a lab another project declares"
    assert "x-cpu-1" in by_lab["lab-b"], "an id two projects list is in the labs of both"


# ── declared containers under a scoped run's parent ─────────────────────────
#
# Lab ``rig``: h1 and h2 docker-capable at priority 0 (a tie, so the whole lab
# has no default parent) and h3, not capable. Lab ``solo``: h4 capable at 5
# (its default parent) and h5 capable at 1. Lab ``other`` holds h6 alone.
#
# - ``a`` declares use-case ``stack`` (service ``api``) and targets h3 only;
# - ``b`` declares no docker, owns the lab source, and targets h2 and h5;
# - ``c`` is undeclared, with a legacy compose (service ``web``);
# - ``d`` declares use-case ``dstack`` (service ``db``) for lab ``other`` only.
#
# A run places among the hosts its declared projects target (every host only
# when no project declares a scope), so under ``rig`` it places on h2, the one
# capable host they target, which the whole lab's rule never names.


def _cap(element, lab, ip, priority=None):
    """A host entry; docker-capable at *priority* when one is given."""
    host = {"ip": ip, "element": element, "labs": [lab], "creds": _CREDS}
    if priority is not None:
        host |= {"docker_capable": True, "docker_priority": priority}
    return host


_SCOPED_HOSTS = [
    _cap("h1", "rig", "10.0.9.1", 0),
    _cap("h2", "rig", "10.0.9.2", 0),
    _cap("h3", "rig", "10.0.9.3"),
    _cap("h4", "solo", "10.0.9.4", 5),
    _cap("h5", "solo", "10.0.9.5", 1),
    _cap("h6", "other", "10.0.9.6"),
]


def _scope(labs, hosts):
    def q(items):
        return "[" + ", ".join(f'"{i}"' for i in items) + "]"

    return f"[project]\nlab_patterns = {q(labs)}\nhost_patterns = {q(hosts)}\n\n"


def _use_case(name, service):
    return (
        f'[[docker.composes]]\nname = "core"\npath = "docker/compose.yml"\n'
        f'services = ["{service}"]\n\n'
        f'[[docker.use_cases]]\nname = "{name}"\ncomposes = ["core"]\n'
    )


@pytest.fixture
def scoped_world(tmp_path, monkeypatch):
    from otto.config.project import discover

    files = {"docker/compose.yml": "services: {}\n"}
    a = make_project(
        tmp_path / "a",
        name="a",
        extra=_scope(["rig", "solo"], ["h3"]) + _use_case("stack", "api"),
        files=files,
    )
    b = make_project(
        tmp_path / "b",
        name="b",
        extra=_scope(["rig", "solo"], ["h2", "h5"])
        + '[[lab.sources]]\nbackend = "json"\npaths = ["lab"]\n',
    )
    write_lab_json(b / "lab" / "lab.json", _SCOPED_HOSTS)
    c = make_project(
        tmp_path / "c",
        name="c",
        extra='[[docker.composes]]\nname = "legacy"\npath = "docker/compose.yml"\n'
        'services = ["web"]\n',
        files=files,
    )
    d = make_project(
        tmp_path / "d",
        name="d",
        extra=_scope(["other"], [".*"]) + _use_case("dstack", "db"),
        files=files,
    )
    monkeypatch.setenv("OTTOPATH", os.pathsep.join(str(p) for p in (a, b, c, d)))
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("OTTO_LAB", raising=False)
    return discover().projects


def _placed(projects, labs, *, include=(), exclude=()):
    """The declared container ids a run with these switches registers in lab(s) *labs*."""
    from otto.config.scope import ScopeSelection
    from otto.host.docker_host import DockerContainerHost
    from otto.session import build_lab

    selection = ScopeSelection(labs=tuple(labs), include=tuple(include), exclude=tuple(exclude))
    lab = build_lab(projects, labs=list(labs), selection=selection)
    return {hid for hid, host in lab.hosts.items() if isinstance(host, DockerContainerHost)}


def test_scoped_default_parent_is_offered(scoped_world):
    """``b``, which declares no docker, targets h2; so ``a``'s ids under h2 are offered.

    The whole lab ties h1 and h2, so the canonical parent is ``None`` and the
    lab has no default; a run without ``c`` still places ``a`` on h2.
    """
    by_lab = cc.collect_host_ids_by_lab(scoped_world)
    assert _placed(scoped_world, ["rig"], exclude=["c"]) == {"h2.stack.api"}, "positive control"
    assert "h2.stack.api" in by_lab["rig"]
    assert "h2.stack.api" in cc.collect_host_ids(scoped_world, lab_names=["rig"])
    assert "h1.stack.api" in by_lab["rig"], "h1: no project targets it, but it can run docker"
    assert not any(i.startswith("h3.") for i in by_lab["rig"]), "h3 cannot run docker"


def test_default_parents_by_lab_unchanged(scoped_world):
    """The canonical default parent keeps its meaning: the whole lab, every project."""
    assert cc.collect_docker_default_parent_by_lab(scoped_world) == {"solo": "h4"}
    resolution = cc.resolve_process_inventory(scoped_world)
    profiles = cc._profiles(scoped_world)
    assert cc._default_parents_by_lab(scoped_world, resolution, profiles) == {"solo": "h4"}
    assert cc._placeholder_parents_by_lab(scoped_world, resolution, profiles) == {
        "rig": ["h1", "h2"],
        "solo": ["h4", "h5"],
    }, "the canonical parent first, then every other capable host"


_SELECTIONS = [
    {},
    {"exclude": ["c"]},
    {"exclude": ["b"]},
    {"exclude": ["b", "c"]},
    {"exclude": ["a", "b"]},
    {"exclude": ["a", "b", "d"]},
    {"include": ["d"]},
    {"include": ["d"], "exclude": ["c"]},
    {"include": ["d"], "exclude": ["b"]},
]


@pytest.mark.parametrize("labs", [["rig"], ["solo"], ["rig", "solo"]])
def test_every_placed_container_is_offered_under_its_labs(scoped_world, labs):
    """Over ``-I``/``-E``, undeclared, mixed and composed labs: placed ⊆ offered."""
    by_lab = cc.collect_host_ids_by_lab(scoped_world)
    offered = {i for lab in labs for i in by_lab[lab]}
    live = set(cc.collect_host_ids(scoped_world, lab_names=labs))
    placed_any: set[str] = set()
    for switches in _SELECTIONS:
        placed = _placed(scoped_world, labs, **switches)
        assert placed <= offered, f"{switches}: {placed - offered} not offered under {labs}"
        assert placed <= live, f"{switches}: {placed - live} missing from the live answer"
        placed_any |= placed
    expected = {
        ("rig",): {"h2.stack.api", "h2.c.web", "h2.dstack.db"},
        ("solo",): {"h5.stack.api", "h5.c.web", "h5.dstack.db"},
        ("rig", "solo"): {"h5.stack.api", "h5.c.web", "h5.dstack.db"},
    }[tuple(labs)]
    assert expected <= placed_any, f"positive control: {expected - placed_any} never placed"


def test_container_owner_lookup(scoped_world):
    """One flat owner map filters one lab, a composed lab and no lab alike.

    Excluding ``a`` drops its placeholders; physical hosts are unowned, so
    they stay. The reader's rule is the leaf's ``admitted`` over the owners.
    """
    from otto.pre_lab_scope import ADMIT_WALK, admitted, offer_scope

    owners = cc.container_ids_by_owner(scoped_world)
    assert owners["h2.stack.api"] == ["a"]
    assert owners["h4.c.web"] == ["c"]
    assert not any(h in owners for h in ("h1", "h2", "h4", "local")), "physical hosts are unowned"
    records = cc.collect_project_scopes(scoped_world)
    by_lab = cc.collect_host_ids_by_lab(scoped_world)

    def offered(ids, labs):
        scope = offer_scope(records, labs=labs, include=[], exclude=["a"])
        return {i for i in ids if i not in owners or admitted(owners[i], scope, kind=ADMIT_WALK)}

    for labs, ids in (
        (["solo"], by_lab["solo"]),
        (["rig", "solo"], [*by_lab["rig"], *by_lab["solo"]]),
        (None, cc.collect_host_ids(scoped_world)),
    ):
        kept = offered(ids, labs)
        assert "h4.stack.api" in ids, f"{labs}: positive control"
        assert not any(".stack." in i for i in kept), f"{labs}: a's placeholder survived -E a"
        assert {"h4", "h5"} <= kept, f"{labs}: a physical host was dropped"
        assert "h4.c.web" in kept, f"{labs}: c's placeholder was dropped"
