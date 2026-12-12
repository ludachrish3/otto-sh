"""Completion synthesizes container ids in the shape registration actually uses.

`register_declared_container_hosts` takes the USE-CASE branch for any project
that declares `[[docker.use_cases]]` and registers
``<parent>.<usecase>.<service>`` placeholders (spec §9); only a composes-only
project keeps the legacy ``<parent>.<project>.<service>`` shape. Completion has to
mirror that branch or it offers ids nothing registers.

The sample projects (`tests/project1`, `tests/project2`) name their use-cases after
themselves, so both shapes coincide there and a divergence is invisible. Every
test below therefore uses a use-case name that DIFFERS from its project name —
that mismatch is the point, not incidental naming.
"""

from pathlib import Path

from otto.config.completion_cache import collect_host_ids
from otto.config.project import Project
from otto.config.scope import DockerCompose, DockerSettings, DockerUseCase
from tests._fixtures.fake_project import fake_project
from tests._fixtures.labdata import json_lab_sources, write_lab_json


def _project(tmp_path: Path, *, name: str, docker: DockerSettings) -> Project:
    """A duck-typed Project carrying one docker-capable host and a [docker] block."""
    labs_dir = tmp_path / "labs"
    labs_dir.mkdir()
    write_lab_json(
        labs_dir / "lab.json",
        [
            {
                "ip": "10.0.0.1",
                "element": "server47",
                "labs": ["east"],
                "docker_capable": True,
                "creds": [{"login": "u", "password": "p"}],
            }
        ],
    )
    return fake_project(
        name,
        lab_sources=json_lab_sources(labs_dir.parent, [labs_dir]),
        root=labs_dir.parent,
        docker_settings=docker,
    )


def _compose(name: str, *services: str) -> DockerCompose:
    return DockerCompose(path=Path(f"/project/docker/{name}.yml"), services=services, name=name)


def test_use_case_project_completes_use_case_ids_not_project_ids(tmp_path):
    """The masked case: project ``acme`` declaring use-case ``integration``.

    `otto lab show` shows ``server47.integration.api`` (that is what the
    placeholder walk registers); completion must offer the same string. The
    project-named id is not merely redundant — it names nothing, so a user who
    tab-completes it gets a host error for an id otto handed them.
    """
    docker = DockerSettings(
        composes=(_compose("core", "api"),),
        use_cases=(DockerUseCase(name="integration", composes=("core",)),),
    )
    ids = set(collect_host_ids([_project(tmp_path, name="acme", docker=docker)]))

    assert "server47.integration.api" in ids, "the id registration mints must complete"
    assert "server47.acme.api" not in ids, (
        "the project-named id names nothing for a use-case project — offering it "
        "sends the user to a host that does not exist"
    )


def test_a_composes_only_project_keeps_the_legacy_project_named_ids(tmp_path):
    """The legacy branch is unchanged: no fragments, so the middle is the project."""
    docker = DockerSettings(composes=(_compose("core", "api"),), use_cases=())
    ids = set(collect_host_ids([_project(tmp_path, name="acme", docker=docker)]))

    assert "server47.acme.api" in ids


def test_every_fragment_of_a_multi_use_case_project_contributes_its_own_ids(tmp_path):
    """Two fragments, two use-cases, one shared compose handle → both ids.

    Placement is NOT mirrored here (this function has no lab), so the walk
    stays pessimistic: every declared use-case pairs with every docker-capable
    host, exactly as the legacy walk pairs every compose with every host.
    """
    docker = DockerSettings(
        composes=(_compose("core", "api", "db"),),
        use_cases=(
            DockerUseCase(name="integration", composes=("core",)),
            DockerUseCase(name="soak", composes=("core",)),
        ),
    )
    ids = set(collect_host_ids([_project(tmp_path, name="acme", docker=docker)]))

    assert {
        "server47.integration.api",
        "server47.integration.db",
        "server47.soak.api",
        "server47.soak.db",
    } <= ids


def test_a_fragment_naming_an_unknown_handle_is_skipped_not_raised(tmp_path):
    """Completion never crashes on bad user data — it just offers less.

    The schema rejects an unresolvable handle, so this shape only reaches here
    from settings that were never validated; the fast path's contract is to
    stay silent about it rather than take the whole completion down.
    """
    docker = DockerSettings(
        composes=(_compose("core", "api"),),
        use_cases=(
            DockerUseCase(name="integration", composes=("nosuch",)),
            DockerUseCase(name="soak", composes=("core",)),
        ),
    )
    ids = set(collect_host_ids([_project(tmp_path, name="acme", docker=docker)]))

    assert "server47.soak.api" in ids, "the resolvable fragment still completes"
    assert not any(".integration." in i for i in ids)


def test_an_id_two_projects_declare_names_both_owners(tmp_path):
    """One use-case and service in two projects is one id, owned by both, once each."""
    from otto.config.completion_cache import collect_host_ids_by_lab, container_ids_by_owner

    def docker():
        return DockerSettings(
            composes=(_compose("core", "api"),),
            use_cases=(DockerUseCase(name="integration", composes=("core",)),),
        )

    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    projects = [
        _project(tmp_path / "one", name="acme", docker=docker()),
        _project(tmp_path / "two", name="beta", docker=docker()),
    ]
    owners = container_ids_by_owner(projects)
    assert owners == {"server47.integration.api": ["acme", "beta"]}, "physical hosts are absent"
    assert "server47" in collect_host_ids(projects)
    assert set(owners) <= set(collect_host_ids_by_lab(projects)["east"])


def test_every_docker_capable_host_offers_the_ids_without_a_declared_scope(tmp_path):
    """Any docker-capable host can be a ``--parent`` (or a ``docker_compose`` product's host).

    No project declares a scope, so a run places the lab's placeholders under
    the default parent only; completion over-offers the ids under every
    docker-capable host of the lab, and never under one that cannot run docker.
    """
    labs_dir = tmp_path / "labs"
    labs_dir.mkdir()
    creds = [{"login": "u", "password": "p"}]
    capable = {"docker_capable": True}
    write_lab_json(
        labs_dir / "lab.json",
        [
            {"ip": "10.0.0.1", "element": "main", "labs": ["east"], "creds": creds}
            | capable
            | {"docker_priority": 5},
            {"ip": "10.0.0.2", "element": "spare", "labs": ["east"], "creds": creds} | capable,
            {"ip": "10.0.0.3", "element": "plain", "labs": ["east"], "creds": creds},
        ],
    )
    docker = DockerSettings(
        composes=(_compose("core", "api"),),
        use_cases=(DockerUseCase(name="integration", composes=("core",)),),
    )
    project = fake_project(
        "acme",
        lab_sources=json_lab_sources(labs_dir.parent, [labs_dir]),
        root=labs_dir.parent,
        docker_settings=docker,
    )
    ids = set(collect_host_ids([project]))

    assert "main.integration.api" in ids, "the default parent"
    assert "spare.integration.api" in ids, "a non-default docker-capable host"
    assert not any(i.startswith("plain.") for i in ids), "plain cannot run docker"
