"""The declared docker names the cache offers without a lab or a bootstrap."""

from otto.config import completion_cache as cc
from tests._fixtures.project_scaffold import make_project

DOCKER = """
[[docker.images]]
name = "api"
dockerfile = "docker/Dockerfile"
context = "docker"

[[docker.images]]
name = "ghcr.io/me/db"
dockerfile = "docker/Dockerfile"
context = "docker"

[[docker.composes]]
name = "core"
path = "docker/compose.yml"
services = ["api", "db"]

[[docker.composes]]
name = "edge"
path = "docker/edge.yml"
services = ["proxy"]

[[docker.use_cases]]
name = "integration"
composes = ["core", "edge"]

[[docker.use_cases]]
name = "smoke"
composes = ["core"]
"""

SECOND_DOCKER = (
    DOCKER.replace("smoke", "nightly").replace(
        'composes = ["core", "edge"]', 'composes = ["core", "cache"]'
    )
    + """
[[docker.images]]
name = "aaa"
dockerfile = "docker/Dockerfile"
context = "docker"

[[docker.composes]]
name = "cache"
path = "docker/cache.yml"
services = ["cache"]
"""
)
"""The second project re-declares project one's names (dedup), adds an image that sorts FIRST
(`aaa`), and its `integration` fragment names `cache` (a service project one lacks) but NOT
`edge` (so `proxy` comes only from project one): neither project alone equals the union, so a
last-write-wins or unsorted implementation fails the cross-project tests."""

FILES = {
    "docker/Dockerfile": "FROM scratch\n",
    "docker/compose.yml": "services: {}\n",
    "docker/edge.yml": "services: {}\n",
    "docker/cache.yml": "services: {}\n",
}


def _projects(tmp_path, monkeypatch, *, second=False):
    from otto.config.project import discover

    sut = make_project(tmp_path / "one", name="one", extra=DOCKER, files=FILES)
    dirs = [sut]
    if second:
        other = make_project(
            tmp_path / "two",
            name="two",
            extra=SECOND_DOCKER,
            files=FILES,
        )
        dirs.append(other)
    monkeypatch.setenv("OTTOPATH", ":".join(str(d) for d in dirs))
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("OTTO_LAB", raising=False)
    return discover().projects


def test_image_names_are_sorted_and_deduped_across_projects(tmp_path, monkeypatch):
    projects = _projects(tmp_path, monkeypatch, second=True)
    assert cc.collect_docker_image_names(projects) == ["aaa", "api", "ghcr.io/me/db"]


def test_services_by_use_case_union_the_composes_each_fragment_names(tmp_path, monkeypatch):
    projects = _projects(tmp_path, monkeypatch)
    assert cc.collect_docker_services_by_use_case(projects) == {
        "integration": ["api", "db", "proxy"],
        "smoke": ["api", "db"],
    }


def test_services_by_use_case_merge_the_same_use_case_across_projects(tmp_path, monkeypatch):
    projects = _projects(tmp_path, monkeypatch, second=True)
    by_use_case = cc.collect_docker_services_by_use_case(projects)
    assert by_use_case["integration"] == ["api", "cache", "db", "proxy"]
    assert by_use_case["smoke"] == ["api", "db"]
    assert set(by_use_case) == {"integration", "smoke", "nightly"}


def test_project_names_are_sorted(tmp_path, monkeypatch):
    projects = _projects(tmp_path, monkeypatch, second=True)
    assert cc.collect_active_project_names(projects) == ["one", "two"]


def test_a_project_without_docker_contributes_nothing(tmp_path, monkeypatch):
    from otto.config.project import discover

    sut = make_project(tmp_path / "plain", name="plain")
    monkeypatch.setenv("OTTOPATH", str(sut))
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    projects = discover().projects
    assert cc.collect_docker_image_names(projects) == []
    assert cc.collect_docker_services_by_use_case(projects) == {}
    assert cc.collect_active_project_names(projects) == ["plain"]


def _built(projects, *builders) -> dict:
    """The payloads *builders* build over *projects*, merged."""
    from otto.cli.main import _completion_collectors
    from otto.config.refresher import BuildContext

    ctx = BuildContext.ready(projects, [], _completion_collectors(projects))
    return {key: value for build in builders for key, value in build(ctx).payload.items()}


def test_the_subcaches_carry_the_three_keys(tmp_path, monkeypatch):
    from otto.config.subcache_builders import build_docker_decl, build_projects

    projects = _projects(tmp_path, monkeypatch)
    payload = _built(projects, build_docker_decl, build_projects)
    assert payload["docker_images"] == ["api", "ghcr.io/me/db"]
    assert payload["docker_services_by_use_case"]["smoke"] == ["api", "db"]
    assert payload["active_projects"] == ["one"]


def _web_twice(tmp_path, monkeypatch):
    """Two projects, each with its own use-case, both bringing a service named ``web``."""
    from otto.config.project import discover

    def docker(use_case, handle, services):
        listed = ", ".join(f'"{s}"' for s in services)
        return (
            f'[[docker.composes]]\nname = "{handle}"\npath = "docker/{handle}.yml"\n'
            f"services = [{listed}]\n\n"
            f'[[docker.use_cases]]\nname = "{use_case}"\ncomposes = ["{handle}"]\n'
        )

    files = {"docker/front.yml": "services: {}\n", "docker/back.yml": "services: {}\n"}
    one = make_project(
        tmp_path / "one", name="one", extra=docker("front", "front", ["web", "db"]), files=files
    )
    two = make_project(
        tmp_path / "two", name="two", extra=docker("back", "back", ["web"]), files=files
    )
    monkeypatch.setenv("OTTOPATH", f"{one}:{two}")
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("OTTO_LAB", raising=False)
    return discover().projects


def test_shared_service_name_keeps_both_owners(tmp_path, monkeypatch):
    """``web`` under two use-cases is two values, each owned by its project; nested, no ``uc/s``."""
    projects = _web_twice(tmp_path, monkeypatch)
    owners = cc.docker_services_by_owner(projects)
    assert owners == {"front": {"web": ["one"], "db": ["one"]}, "back": {"web": ["two"]}}
    assert cc.collect_docker_services_by_use_case(projects) == {
        "back": ["web"],
        "front": ["db", "web"],
    }, "the payload is the owner map's keys, sorted"


def test_one_use_case_across_projects_names_every_owner(tmp_path, monkeypatch):
    projects = _projects(tmp_path, monkeypatch, second=True)
    services = cc.docker_services_by_owner(projects)["integration"]
    assert services == {
        "api": ["one", "two"],
        "db": ["one", "two"],
        "proxy": ["one"],
        "cache": ["two"],
    }
    assert cc.docker_use_cases_by_owner(projects) == {
        "integration": ["one", "two"],
        "smoke": ["one"],
        "nightly": ["two"],
    }


def test_image_owners_are_the_enumeration_the_build_verbs_check(tmp_path, monkeypatch):
    """The completion's names and the build verbs' clash refusal read one attributed map."""
    import pytest

    from otto.docker.build_verbs import _check_images
    from otto.docker.observe import DockerVerbError

    projects = _projects(tmp_path, monkeypatch, second=True)
    owners = cc.docker_images_by_owner(projects)
    assert list(owners) == ["api", "ghcr.io/me/db", "aaa"], "declaration order"
    assert owners == {"api": ["one", "two"], "ghcr.io/me/db": ["one", "two"], "aaa": ["two"]}
    assert cc.collect_docker_image_names(projects) == sorted(owners)
    with pytest.raises(DockerVerbError, match=r"'api' by one, two; 'ghcr.io/me/db' by one, two"):
        _check_images(projects, None)
    _check_images(projects, ["aaa"])  # one declarer: no clash


def test_use_case_names_project_the_attributed_enumeration():
    """``declared_use_case_names`` is the owner map's keys: same names, same order, everywhere.

    A name repeated in one project (a duplicate fragment) and across projects
    (a shared name) counts once, its owners each once.
    """
    from otto.config.scope import (
        DockerSettings,
        DockerUseCase,
        declared_use_case_names,
        declared_use_cases_by_owner,
    )
    from otto.docker import resolve
    from tests._fixtures.fake_project import fake_project

    def project(name, *use_cases):
        fragments = tuple(DockerUseCase(name=uc, composes=("c",)) for uc in use_cases)
        return fake_project(name, docker_settings=DockerSettings(use_cases=fragments))

    projects = [project("a", "soak", "integration", "soak"), project("b", "integration", "alpha")]
    by_owner = declared_use_cases_by_owner(projects)
    assert by_owner == {"soak": ["a"], "integration": ["a", "b"], "alpha": ["b"]}
    assert declared_use_case_names(projects) == ["soak", "integration", "alpha"] == list(by_owner)
    assert list(resolve.declared_use_cases(projects)) == list(by_owner), "through dispatch"
    assert cc.collect_docker_use_case_names(projects) == sorted(by_owner), "through completion"
    assert cc.docker_use_cases_by_owner(projects) == by_owner


def test_the_subcaches_carry_every_owner_map(tmp_path, monkeypatch):
    from otto.config.subcache_builders import (
        build_builtin,
        build_docker_decl,
        build_labs_hosts,
        build_projects,
    )
    from otto.suite.markers import OTTO_MARKERS

    projects = _projects(tmp_path, monkeypatch, second=True)
    payload = _built(projects, build_builtin, build_docker_decl, build_labs_hosts, build_projects)
    owners = {
        key.removeprefix("owners."): value
        for key, value in payload.items()
        if key.startswith("owners.")
    }
    assert sorted(owners) == sorted(cc.PAYLOAD_OWNERS)
    assert cc.names_key_valid({"owners": owners}, "owners"), "whole again, they pass the check"
    assert owners["docker_images"] == cc.docker_images_by_owner(projects)
    assert owners["docker_services_by_use_case"] == cc.docker_services_by_owner(projects)
    assert owners["docker_use_cases"] == cc.docker_use_cases_by_owner(projects)
    assert owners["active_projects"] == {"one": ["one"], "two": ["two"]}
    for key in ("docker_images", "docker_use_cases", "active_projects"):
        assert sorted(owners[key]) == payload[key], f"{key}: the payload is the owner map's keys"
    assert payload["builtin_markers"] == sorted(OTTO_MARKERS)


def test_a_malformed_owner_map_fails_the_owners_check(tmp_path, monkeypatch):
    """Each malformed shape reads as invalid: a completer reading it owns nothing."""
    projects = _projects(tmp_path, monkeypatch)
    complete = cc.collect_payload_owners(projects)
    assert list(complete) == list(cc.PAYLOAD_OWNERS), "positive control: every key is collected"
    assert cc.names_key_valid({"owners": complete}, "owners"), "positive control"
    for bad in (
        {**complete, "docker_images": {"api": "one"}},  # owners not a list
        {**complete, "docker_services_by_use_case": {"smoke": ["one"]}},  # not nested
        {**complete, "no_such_payload": {}},
        {key: owners for key, owners in complete.items() if key != "hosts"},  # a key missing
        {},
    ):
        assert not cc.names_key_valid({"owners": bad}, "owners"), bad


def test_the_owned_payloads_are_the_leafs_owned_keys():
    from otto.subcache import OWNED_PAYLOAD_KEYS

    assert tuple(cc.PAYLOAD_OWNERS) == OWNED_PAYLOAD_KEYS
