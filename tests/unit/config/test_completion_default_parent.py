"""The cache carries the parent each lab defaults to, by the one rule."""

import pytest

from otto.config import completion_cache as cc
from otto.labs.protocol import HostSummary
from tests._fixtures.labdata import write_lab_json
from tests._fixtures.project_scaffold import make_project

CREDS = [{"login": "u", "password": "p"}]
HOSTS = [
    {
        "ip": "10.0.0.1",
        "element": "test3",
        "labs": ["east"],
        "creds": CREDS,
        "docker_capable": True,
        "docker_priority": 10,
    },
    {
        "ip": "10.0.0.2",
        "element": "alt2",
        "labs": ["east", "west"],
        "creds": CREDS,
        "docker_capable": True,
    },
    {
        "ip": "10.0.0.3",
        "element": "box",
        "labs": ["west"],
        "creds": CREDS,
        "docker_capable": True,
    },
]
SETTINGS = """\
[[lab.sources]]
backend = "json"
paths = ["lab"]

[[docker.images]]
name = "api"
dockerfile = "docker/Dockerfile"
context = "docker"

[[docker.composes]]
name = "core"
path = "docker/compose.yml"
services = ["api", "db"]

[[docker.use_cases]]
name = "integration"
composes = ["core"]
"""


def _s(hid, labs, cap=True, pri=0):
    return HostSummary(id=hid, labs=labs, docker_capable=cap, docker_priority=pri)


@pytest.fixture
def projects_two_labs(tmp_path, monkeypatch):
    from otto.config.project import discover

    sut = make_project(
        tmp_path / "sut",
        name="sut",
        extra=SETTINGS,
        files={"docker/Dockerfile": "FROM scratch\n", "docker/compose.yml": "services: {}\n"},
    )
    (sut / "lab").mkdir()
    write_lab_json(sut / "lab" / "lab.json", HOSTS)
    monkeypatch.setenv("OTTOPATH", str(sut))
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("OTTO_LAB", raising=False)
    return discover().projects


def test_the_rule_over_summaries_matches_the_lab_rule():
    assert cc.default_parent_from_summaries([_s("a", ["east"])]) == "a"
    assert cc.default_parent_from_summaries([_s("a", ["east"]), _s("b", ["east"], pri=2)]) == "b"
    assert cc.default_parent_from_summaries([_s("a", ["east"]), _s("b", ["east"])]) is None
    assert cc.default_parent_from_summaries([_s("a", ["east"], cap=False)]) is None


def test_the_rule_ignores_hosts_that_cannot_run_docker():
    # a lone capable host wins however highly an incapable one is ranked
    hosts = [_s("a", ["east"]), _s("b", ["east"], cap=False, pri=99)]
    assert cc.default_parent_from_summaries(hosts) == "a"


def test_the_rule_ranks_a_negative_priority_below_the_default():
    assert cc.default_parent_from_summaries([_s("a", ["east"], pri=-1), _s("b", ["east"])]) == "b"


def test_the_rule_refuses_a_tie_at_the_top_even_with_a_lower_host_below():
    hosts = [_s("a", ["east"], pri=5), _s("b", ["east"], pri=5), _s("c", ["east"], pri=1)]
    assert cc.default_parent_from_summaries(hosts) is None


def test_collect_default_parent_by_lab_skips_labs_the_rule_refuses(projects_two_labs):
    # east = {test3 cap pri 10, alt2 cap 0}; west = {alt2 cap 0, box cap 0}: a tie
    assert cc.collect_docker_default_parent_by_lab(projects_two_labs) == {"east": "test3"}


def test_container_ids_are_synthesized_under_every_docker_capable_host(projects_two_labs):
    """The default parent is not the only one: any capable host can be a ``--parent``."""
    ids = cc.collect_host_ids_by_lab(projects_two_labs)
    assert {"test3.integration.api", "alt2.integration.api"} <= set(ids["east"])
    assert {"alt2.integration.api", "box.integration.api"} <= set(ids["west"])


def test_the_flat_collector_agrees_with_the_per_lab_one(projects_two_labs):
    flat = cc.collect_host_ids(projects_two_labs)
    by_lab = cc.collect_host_ids_by_lab(projects_two_labs)
    assert {i for i in flat if ".integration." in i} == {
        i for ids in by_lab.values() for i in ids if ".integration." in i
    }
    west = cc.collect_host_ids(projects_two_labs, ["west"])
    assert {i for i in west if ".integration." in i} == {
        i for i in by_lab["west"] if ".integration." in i
    }


def test_the_key_rides_the_labs_hosts_subcache(projects_two_labs):
    from otto.cli.main import _completion_collectors
    from otto.config.refresher import BuildContext
    from otto.config.subcache_builders import build_labs_hosts

    cli = _completion_collectors(projects_two_labs)
    payload = build_labs_hosts(BuildContext.ready(projects_two_labs, [], cli)).payload
    assert payload["docker_default_parent_by_lab"] == {"east": "test3"}
    assert cc.names_key_valid(payload, "docker_default_parent_by_lab")


def test_a_malformed_default_parent_map_fails_its_check():
    key = "docker_default_parent_by_lab"
    assert not cc.names_key_valid({key: ["not", "a", "dict"]}, key)
