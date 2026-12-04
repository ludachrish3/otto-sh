"""build_on: the image-level verb. Every rule is the library's; the host comes from the one rule."""

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from otto.docker import build_verbs as verbs_mod
from otto.docker import deployment as deploy_mod
from otto.docker.build import BuildOptions, DockerImageConfigError
from otto.docker.build_verbs import build_on, compose_build
from otto.docker.deployment import UseCaseResolution
from otto.docker.observe import DockerVerbError
from otto.docker.reports import BuildReport, ImageBuild
from otto.docker.resolve import Displacement, SelectedFragment, Selection, UseCaseResolutionError
from otto.result import CommandNotRunError, CommandResult
from otto.utils import Status
from tests._fixtures.bootstrap_seam import fake_bootstrap_result
from tests._fixtures.fake_project import fake_project
from tests.conftest import active_context

from .test_deploy import ROOT, _frag, _host, _lab


def _ok(value="") -> CommandResult:
    return CommandResult(status=Status.Success, output=value, command="docker build", retcode=0)


def _fail(value="boom") -> CommandResult:
    return CommandResult(status=Status.Failed, output=value, command="docker build", retcode=1)


def _image(name, *, is_archive=False, context=None):
    return SimpleNamespace(
        name=name,
        dockerfile=Path("/ctx/Dockerfile"),
        context=context if context is not None else Path("/ctx"),
        target=None,
        build_args=(),
        is_archive=is_archive,
        dockerfile_in_archive="",
    )


def _project(name, *, images=(), composes=("core",)):
    return fake_project(
        name,
        docker_settings=SimpleNamespace(
            images=tuple(_image(n) for n in images), composes=tuple(composes), use_cases=()
        ),
    )


@pytest.fixture
def lab():
    return _lab(_host("test3", "10.10.200.13"), _host("alt2", "10.10.200.22"))


@pytest.fixture
def install(lab):
    """Install a run on the lab and patch the root; takes the project list (dependency order)."""

    @contextmanager
    def _install(projects, ordered=None):
        with (
            active_context(lab),
            patch(
                "otto.bootstrap.bootstrap",
                return_value=fake_bootstrap_result(projects, ordered=ordered or None),
            ),
        ):
            yield

    return _install


@pytest.fixture(autouse=True)
def _declared_paths_exist(monkeypatch):
    """The fake images here name ``/ctx`` paths no disk has; selection is what these tests pin.

    A test that pins the declared-path check itself puts the real one back
    (``_real_path_check``) and declares real files under ``tmp_path``.
    """
    monkeypatch.setattr(verbs_mod, "check_declared_paths", lambda project, image: None)


def _real_path_check(monkeypatch):
    from otto.docker.build import check_declared_paths

    monkeypatch.setattr(verbs_mod, "check_declared_paths", check_declared_paths)


def _real_image(tmp_path, name, *, dockerfile=True):
    from otto.config.scope import DockerImage

    ctx = tmp_path / name
    ctx.mkdir()
    if dockerfile:
        (ctx / "Dockerfile").write_text("FROM alpine\n")
    return DockerImage(name=name, dockerfile=ctx / "Dockerfile", context=ctx)


def _real_project(name, *images, fragments=()):
    return fake_project(
        name,
        docker_settings=SimpleNamespace(
            images=tuple(images), composes=("core",), use_cases=tuple(fragments)
        ),
    )


@pytest.fixture
def builds():
    """Fake build_images recording (project name, host id, image_names, options) per call."""
    calls = []

    async def _build_images(project, parent, *, image_names=None, options=None):
        calls.append(
            (project.name, parent.id, None if image_names is None else list(image_names), options)
        )
        names = [i.name for i in project.docker_settings.images]
        wanted = names if image_names is None else [n for n in names if n in set(image_names)]
        return {n: ImageBuild(n, [f"{n}:latest"], "abc123abc123", _ok()) for n in wanted}

    with patch.object(verbs_mod, "build_images", AsyncMock(side_effect=_build_images)):
        yield calls


@pytest.mark.asyncio
async def test_two_selected_projects_declaring_one_image_name_are_refused(install, builds):
    projects = [_project("a", images=("api",)), _project("b", images=("api", "db"))]
    with install(projects), pytest.raises(DockerVerbError) as excinfo:
        await build_on(parent="test3")
    message = str(excinfo.value)
    assert excinfo.value.field == "images"
    assert "'api'" in message
    assert "a" in message
    assert "b" in message
    assert "--project" not in message, "the library names the parameter, the CLI spells the flag"
    assert builds == []


@pytest.mark.asyncio
async def test_narrowing_to_one_project_lifts_the_refusal(install, builds):
    projects = [_project("a", images=("api",)), _project("b", images=("api",))]
    with install(projects):
        await build_on(parent="test3", project="a")
    assert [call[0] for call in builds] == ["a"]


@pytest.mark.asyncio
async def test_a_clash_outside_the_selected_images_is_not_this_builds_problem(install, builds):
    projects = [_project("a", images=("api", "x")), _project("b", images=("api", "y"))]
    with install(projects):
        await build_on(parent="test3", images=["x", "y"])
    assert len(builds) == 2


@pytest.mark.asyncio
async def test_two_images_of_one_project_sharing_a_staging_key_are_refused(install, builds):
    projects = [_project("a", images=("team/api", "team_api"))]
    with install(projects), pytest.raises(DockerVerbError) as excinfo:
        await build_on(parent="test3")
    message = str(excinfo.value)
    assert excinfo.value.field == "images"
    assert "'team/api'" in message
    assert "'team_api'" in message
    assert "of project 'a'" in message
    assert "staging directory key 'team_api'" in message
    assert "--project" not in message
    assert builds == []


@pytest.mark.asyncio
async def test_narrowing_the_selection_lifts_a_staging_key_refusal(install, builds):
    projects = [_project("a", images=("team/api", "team_api"))]
    with install(projects):
        await build_on(parent="test3", images=["team/api"])
    assert [call[0] for call in builds] == ["a"]


@pytest.mark.asyncio
async def test_two_projects_may_declare_names_that_share_a_staging_key(install, builds):
    projects = [_project("a", images=("team/api",)), _project("b", images=("team_api",))]
    with install(projects):
        await build_on(parent="test3")
    assert [call[0] for call in builds] == ["a", "b"]


@pytest.mark.asyncio
async def test_a_dry_run_names_the_exact_docker_build_per_image(install, builds, lab, tmp_path):
    from otto.config.scope import DockerImage
    from otto.docker.build import build_command, build_staging_key

    df = tmp_path / "Dockerfile"
    df.write_text("FROM alpine\n")
    image = DockerImage(name="api", dockerfile=df, context=tmp_path)
    project = fake_project(
        "a", docker_settings=SimpleNamespace(images=(image,), composes=("core",), use_cases=())
    )
    with (
        install([project]),
        active_context(lab, dry_run=True),  # the inner run: on the same lab
        pytest.raises(CommandNotRunError) as excinfo,
    ):
        await build_on(parent="test3", no_cache=True)

    text = str(excinfo.value)
    assert build_command(ROOT, build_staging_key("a"), image, BuildOptions(no_cache=True)) in text
    assert "No context was staged and no image was built." in text
    assert builds == []


@pytest.mark.asyncio
async def test_builds_every_docker_project_on_the_named_host_in_dependency_order(install, builds):
    a, b = _project("a", images=("api",)), _project("b", images=("db",))
    with install([a, b], ordered=[b, a]):
        report = await build_on(parent="test3")
    assert isinstance(report, BuildReport)
    assert [(rb.project, rb.host, rb.kind) for rb in report.projects] == [
        ("b", "test3", "built"),
        ("a", "test3", "built"),
    ]
    assert [c[:2] for c in builds] == [("b", "test3"), ("a", "test3")]
    assert report.ok
    assert report.displaced == []


@pytest.mark.asyncio
async def test_no_host_named_applies_the_default_rule_and_a_tie_refuses(install):
    with (
        install([_project("a", images=("api",))]),
        pytest.raises(
            DockerVerbError, match=r"2 docker-capable hosts at priority 0 \(alt2, test3\)"
        ) as e,
    ):
        await build_on()
    assert e.value.field == "parent"


@pytest.mark.asyncio
async def test_a_host_outside_the_lab_or_not_docker_capable_is_refused(install, lab):
    lab.hosts["test3"].docker_capable = False
    with (
        install([_project("a", images=("api",))]),
        pytest.raises(DockerVerbError, match=r"'ghost' is not a docker-capable") as e,
    ):
        await build_on(parent="ghost")
    assert e.value.field == "parent"
    with (
        install([_project("a", images=("api",))]),
        pytest.raises(DockerVerbError, match=r"'test3' is not a docker-capable.*\['alt2'\]"),
    ):
        await build_on(parent="test3")


@pytest.mark.asyncio
async def test_project_narrows_and_an_unknown_project_is_refused(install, builds):
    a, b = _project("a", images=("api",)), _project("b", images=("db",))
    with install([a, b]):
        report = await build_on(parent="test3", project="b")
    assert [rb.project for rb in report.projects] == ["b"]
    with (
        install([a, b]),
        pytest.raises(
            DockerVerbError, match=r"project 'c' is not a loaded project.*\['a', 'b'\]"
        ) as e,
    ):
        await build_on(parent="test3", project="c")
    assert e.value.field == "project"


@pytest.mark.asyncio
async def test_each_project_builds_the_subset_of_images_it_declares(install, builds):
    a, b = _project("a", images=("api", "worker")), _project("b", images=("db",))
    with install([a, b]):
        report = await build_on(parent="test3", images=["api", "db"])
    assert [(c[0], c[2]) for c in builds] == [("a", ["api"]), ("b", ["db"])]
    assert [sorted(rb.images) for rb in report.projects] == [["api"], ["db"]]


@pytest.mark.asyncio
async def test_a_project_with_none_of_the_requested_images_is_left_out(install, builds):
    """b declares db, not api: narrowing to api alone must not add an empty b entry."""
    a, b = _project("a", images=("api",)), _project("b", images=("db",))
    with install([a, b]):
        report = await build_on(parent="test3", images=["api"])
    assert [rb.project for rb in report.projects] == ["a"]

    with (
        install([a, b]),
        patch.object(verbs_mod, "is_dry_run", return_value=True),
        pytest.raises(CommandNotRunError) as e,
    ):
        await build_on(parent="test3", images=["api"])
    text = str(e.value)
    assert "a[api]" in text
    assert "b[db]" not in text
    assert "; b" not in text


@pytest.mark.asyncio
async def test_a_duplicated_image_name_builds_once(install, builds):
    with install([_project("a", images=("api",))]):
        await build_on(parent="test3", images=["api", "api"])
    assert builds[0][2] == ["api"]


@pytest.mark.asyncio
async def test_an_image_no_selected_project_declares_is_refused(install):
    with (
        install([_project("a", images=("api",))]),
        pytest.raises(DockerVerbError, match=r"'apo'.*declared: \['api'\]") as e,
    ):
        await build_on(parent="test3", images=["apo"])
    assert e.value.field == "images"


@pytest.mark.asyncio
async def test_a_project_declaring_no_images_is_a_no_images_entry(install, builds):
    a, b = _project("a", images=("api",)), _project("b")
    with install([a, b]):
        report = await build_on(parent="test3")
    assert [(rb.project, rb.kind) for rb in report.projects] == [("a", "built"), ("b", "no_images")]
    assert [c[0] for c in builds] == ["a"]
    assert report.ok


@pytest.mark.asyncio
async def test_nothing_to_build_is_refused_before_any_host_is_touched(install, builds):
    with (
        install([_project("a"), _project("b")]),
        pytest.raises(DockerVerbError, match=r"nothing to build.*\['a', 'b'\]") as e,
    ):
        await build_on(parent="test3")
    assert e.value.field is None
    assert builds == []


@pytest.mark.asyncio
async def test_a_failed_image_makes_the_report_not_ok(install):
    async def _build_images(project, parent, *, image_names=None, options=None):
        return {"api": ImageBuild("api", [], None, _fail("syntax error"))}

    with (
        install([_project("a", images=("api",))]),
        patch.object(verbs_mod, "build_images", AsyncMock(side_effect=_build_images)),
    ):
        report = await build_on(parent="test3")
    assert not report.ok
    assert [(f.project, f.image) for f in report.failed] == [("a", "api")]
    assert "syntax error" in report.failed[0].result.output


@pytest.mark.asyncio
async def test_dry_run_declines_with_the_whole_plan_and_builds_nothing(install, builds):
    a, b = _project("a", images=("api", "worker")), _project("b", images=("db",))
    with (
        install([a, b]),
        patch.object(verbs_mod, "is_dry_run", return_value=True),
        pytest.raises(CommandNotRunError) as e,
    ):
        await build_on(parent="test3", images=["api", "db"])
    text = str(e.value)
    assert "test3 <- a[api]; b[db]" in text
    assert "No context was staged" in text
    assert builds == []


def _uc_project(name, *fragments, images=()):
    return fake_project(
        name,
        docker_settings=SimpleNamespace(
            images=tuple(_image(n) for n in images), composes=("core",), use_cases=tuple(fragments)
        ),
    )


def _resolved(lab, placed, *, displaced=(), order=None):
    """Patch deployment.resolve_use_case to a fixed placement: {host_id: [SelectedFragment...]}.

    The resolution's ``parent`` is the first placed host. Real resolution only
    ever places one (spec §2); several keys exercise the kept multi-host shape
    of the consumers.
    """
    frags = [sf for sfs in placed.values() for sf in sfs]
    selection = Selection("integration", frags, displaced=list(displaced))
    projects = {sf.project.name: sf.project for sf in frags}
    order_map = order or {name: i for i, name in enumerate(projects)}
    parent = lab.hosts[next(iter(placed))]
    return patch.object(
        deploy_mod,
        "resolve_use_case",
        return_value=UseCaseResolution(lab, selection, parent, placed, order_map),
    )


@pytest.mark.asyncio
async def test_compose_build_builds_the_winners_per_host_in_dependency_order(lab, builds):
    a = _uc_project("a", _frag(), images=("api",))
    b = _uc_project("b", _frag(), images=("db",))
    placed = {
        "test3": [SelectedFragment(a, a.docker_settings.use_cases[0])],
        "alt2": [SelectedFragment(b, b.docker_settings.use_cases[0])],
    }
    with _resolved(lab, placed):
        report = await compose_build("integration")
    assert [(rb.project, rb.host) for rb in report.projects] == [
        ("b", "alt2"),
        ("a", "test3"),
    ]  # hosts sorted
    assert report.ok


@pytest.mark.asyncio
async def test_compose_build_shares_resolve_with_deploy(lab):
    """The placement call is deployment.resolve_use_case with the same on/provide."""
    a = _uc_project("a", _frag(), images=("api",))
    placed = {"test3": [SelectedFragment(a, a.docker_settings.use_cases[0])]}
    with (
        _resolved(lab, placed) as resolve,
        patch.object(
            verbs_mod,
            "build_images",
            AsyncMock(
                return_value={"api": ImageBuild("api", ["api:latest"], "abc123abc123", _ok())}
            ),
        ),
    ):
        await compose_build("integration", parent="test3", provide={"db": "b"})
    resolve.assert_called_once_with("integration", parent="test3", provide={"db": "b"})


@pytest.mark.asyncio
async def test_compose_build_carries_displacements_on_the_report(lab, builds):
    a = _uc_project("a", _frag(), images=("api",))
    placed = {"test3": [SelectedFragment(a, a.docker_settings.use_cases[0])]}
    d = Displacement("db", "mock", 0, "real", 1)
    with _resolved(lab, placed, displaced=[d]):
        report = await compose_build("integration")
    assert report.displaced == [d]


@pytest.mark.asyncio
async def test_an_image_only_a_displaced_project_declares_is_refused(lab, builds):
    a = _uc_project("a", _frag(), images=("api",))
    placed = {"test3": [SelectedFragment(a, a.docker_settings.use_cases[0])]}
    with (
        _resolved(lab, placed),
        pytest.raises(DockerVerbError, match=r"'mockdb'.*declared: \['api'\]") as e,
    ):
        await compose_build("integration", images=["mockdb"])
    assert e.value.field == "images"
    assert builds == []


@pytest.mark.asyncio
async def test_a_winner_without_images_is_a_no_images_entry_and_the_other_host_builds(lab, builds):
    a = _uc_project("a", _frag(), images=("api",))
    b = _uc_project("b", _frag())
    placed = {
        "test3": [SelectedFragment(a, a.docker_settings.use_cases[0])],
        "alt2": [SelectedFragment(b, b.docker_settings.use_cases[0])],
    }
    with _resolved(lab, placed):
        report = await compose_build("integration")
    assert [(rb.project, rb.host, rb.kind) for rb in report.projects] == [
        ("b", "alt2", "no_images"),
        ("a", "test3", "built"),
    ]
    assert report.ok


@pytest.mark.asyncio
async def test_compose_build_placement_refusal_is_the_engines(lab):
    with (
        patch.object(
            deploy_mod,
            "resolve_use_case",
            side_effect=UseCaseResolutionError("role 'edge' is ambiguous"),
        ),
        pytest.raises(UseCaseResolutionError, match="ambiguous"),
    ):
        await compose_build("integration")


@pytest.mark.asyncio
async def test_compose_build_dry_run_declines_with_every_host(lab, builds):
    a = _uc_project("a", _frag(), images=("api",))
    b = _uc_project("b", _frag(), images=("db",))
    placed = {
        "test3": [SelectedFragment(a, a.docker_settings.use_cases[0])],
        "alt2": [SelectedFragment(b, b.docker_settings.use_cases[0])],
    }
    with (
        _resolved(lab, placed),
        patch.object(verbs_mod, "is_dry_run", return_value=True),
        pytest.raises(CommandNotRunError) as e,
    ):
        await compose_build("integration")
    assert "alt2 <- b[db]; test3 <- a[api]" in str(e.value)
    assert builds == []


@pytest.mark.asyncio
async def test_compose_build_dry_run_names_the_displacements(lab, builds):
    """Spec §6: the dry run's plan carries the provider competition's losers."""
    a = _uc_project("a", _frag(), images=("api",))
    placed = {"test3": [SelectedFragment(a, a.docker_settings.use_cases[0])]}
    d = Displacement("db", "mock", 0, "real", 1)
    with (
        _resolved(lab, placed, displaced=[d]),
        patch.object(verbs_mod, "is_dry_run", return_value=True),
        pytest.raises(CommandNotRunError) as e,
    ):
        await compose_build("integration")
    assert "Displaced: db goes to real (priority 1); mock (priority 0) stands down." in str(e.value)
    assert builds == []


@pytest.mark.asyncio
async def test_build_on_hands_the_flags_to_every_build(install, builds):
    projects = [_project("a", images=("api",))]
    with install(projects):
        await build_on(
            parent="test3",
            tags=["api:1.4"],
            no_cache=True,
            pull=True,
            build_args={"K": "v"},
            target="prod",
        )
    options = builds[0][3]
    assert options == BuildOptions(
        tags=["api:1.4"], no_cache=True, pull=True, build_args={"K": "v"}, target="prod"
    )


@pytest.mark.asyncio
async def test_a_tag_with_two_selected_images_is_refused_before_anything_runs(install, builds):
    projects = [_project("a", images=("api", "db"))]
    with install(projects), pytest.raises(DockerVerbError) as excinfo:
        await build_on(parent="test3", tags=["x:1"])
    assert excinfo.value.field == "tag"
    assert "api" in str(excinfo.value)
    assert "db" in str(excinfo.value)
    assert builds == []


@pytest.mark.asyncio
async def test_a_tag_with_one_image_named_is_fine(install, builds):
    projects = [_project("a", images=("api", "db"))]
    with install(projects):
        await build_on(parent="test3", images=["api"], tags=["x:1"])
    assert builds[0][2] == ["api"]


@pytest.mark.asyncio
async def test_compose_build_hands_the_flags_to_every_build(lab, builds):
    a = _uc_project("a", _frag(), images=("api",))
    placed = {"test3": [SelectedFragment(a, a.docker_settings.use_cases[0])]}
    with _resolved(lab, placed):
        await compose_build("integration", no_cache=True, pull=True, build_args={"K": "v"})
    assert builds[0][3] == BuildOptions(no_cache=True, pull=True, build_args={"K": "v"})


@pytest.mark.asyncio
async def test_a_missing_archive_context_is_refused_before_any_host_is_touched(
    install, builds, monkeypatch
):
    _real_path_check(monkeypatch)
    missing = SimpleNamespace(
        name="api",
        is_archive=True,
        context=Path("/nonexistent/ctx.tar"),
        dockerfile=Path("/nonexistent/Dockerfile"),
    )
    project = fake_project(
        "a", docker_settings=SimpleNamespace(images=(missing,), composes=(), use_cases=())
    )
    with install([project]), pytest.raises(DockerImageConfigError, match=r"/nonexistent/ctx\.tar"):
        await build_on(parent="test3")
    assert builds == [], "no build was started"


@pytest.mark.asyncio
@pytest.mark.parametrize("dry", [True, False])
async def test_a_missing_dockerfile_refuses_build_on_before_any_project_builds(
    install, builds, monkeypatch, tmp_path, dry
):
    """Every selected image of every project is checked before the first build (#674).

    Project ``a`` is fine and builds first in dependency order; ``b``'s
    Dockerfile is missing. Nothing builds, and a dry run refuses the same way
    rather than printing a plan that cannot run.
    """
    _real_path_check(monkeypatch)
    a = _real_project("a", _real_image(tmp_path, "api"))
    b = _real_project("b", _real_image(tmp_path, "db", dockerfile=False))
    with (
        install([a, b]),
        patch.object(verbs_mod, "is_dry_run", return_value=dry),
        pytest.raises(DockerImageConfigError) as caught,
    ):
        await build_on(parent="test3")
    message = str(caught.value)
    assert "\n" not in message
    assert "'db'" in message
    assert "dockerfile" in message
    assert str(tmp_path / "db" / "Dockerfile") in message
    assert builds == []


@pytest.mark.asyncio
async def test_a_missing_dockerfile_refuses_a_compose_build_dry_run(
    lab, builds, monkeypatch, tmp_path
):
    _real_path_check(monkeypatch)
    a = _real_project("a", _real_image(tmp_path, "api", dockerfile=False), fragments=(_frag(),))
    placed = {"test3": [SelectedFragment(a, a.docker_settings.use_cases[0])]}
    with (
        _resolved(lab, placed),
        patch.object(verbs_mod, "is_dry_run", return_value=True),
        pytest.raises(DockerImageConfigError, match="dockerfile not found"),
    ):
        await compose_build("integration")
    assert builds == []


@pytest.mark.asyncio
async def test_a_missing_context_files_source_refuses_a_compose_build_dry_run(
    lab, builds, monkeypatch, tmp_path
):
    import dataclasses

    _real_path_check(monkeypatch)
    image = dataclasses.replace(
        _real_image(tmp_path, "api"), context_files=(("vendor/p.txt", tmp_path / "nope"),)
    )
    a = _real_project("a", image, fragments=(_frag(),))
    placed = {"test3": [SelectedFragment(a, a.docker_settings.use_cases[0])]}
    with (
        _resolved(lab, placed),
        active_context(lab, dry_run=True),
        pytest.raises(DockerImageConfigError, match="context_files"),
    ):
        await compose_build("integration")
    assert builds == []


# -- participation: docker reads only the projects taking part (scoping spec §3.7, Q20) --


@contextmanager
def _switched_off(lab, projects, *, exclude):
    """Install a scoped run on *lab* over *projects*, with *exclude* switched off (``-E``)."""
    with (
        active_context(lab, exclude_projects=tuple(exclude)),
        patch("otto.bootstrap.bootstrap", return_value=fake_bootstrap_result(projects)),
    ):
        yield


@pytest.mark.asyncio
async def test_docker_build_sources_participating(lab, builds):
    """``build_on`` builds only participating projects' images; a switched-off one is unknown."""
    a, b = _project("a", images=("api",)), _project("b", images=("db",))
    with _switched_off(lab, [a, b], exclude=["b"]):
        report = await build_on(parent="test3")
        with pytest.raises(DockerVerbError, match=r"docker projects: \['a'\]"):
            await build_on(parent="test3", project="b")
    assert [rb.project for rb in report.projects] == ["a"]
    assert [c[:2] for c in builds] == [("a", "test3")]


def test_docker_fragment_selection_participating(lab):
    """A use-case's fragments, and their merge order, come only from participating projects."""
    a = _uc_project("a", _frag())
    b = _uc_project("b", _frag())
    with _switched_off(lab, [a, b], exclude=["b"]):
        resolution = deploy_mod.resolve_use_case("integration", parent="test3", provide=None)
    assert [sf.project.name for sf in resolution.selection.fragments] == ["a"]
    assert resolution.order == {"a": 0}
