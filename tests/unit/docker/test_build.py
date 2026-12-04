"""Unit tests for `otto.docker.build`.

These mock the parent's `exec` so we never invoke real `docker build`.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from otto.config.scope import DockerImage
from otto.docker.build import BuildOptions, _build_one, build_command, image_references
from otto.host.docker_host import staging_root
from otto.host.element import Element
from otto.host.login_proxy import Cred
from otto.host.unix_host import UnixHost
from otto.result import CommandResult, Result
from otto.utils import Status


def _ok(out: str = "", command: str = "") -> CommandResult:
    return CommandResult(status=Status.Success, output=out, command=command, retcode=0)


def _fail(out: str = "boom", command: str = "") -> CommandResult:
    # `command` is carried so the fake matches what a real exec produces —
    # otherwise a test cannot tell "returned the result whole" from "rebuilt
    # a summary", which is exactly the property _build_one now promises.
    return CommandResult(status=Status.Failed, output=out, command=command, retcode=1)


ROOT = staging_root("vagrant")
"""The private staging root of :func:`_mock_parent`'s login."""


def _mock_parent():
    parent = UnixHost(
        ip="10.10.200.13",
        element=Element(name="test3"),
        creds=[Cred(login="vagrant", password="vagrant")],
        docker_capable=True,
    )
    parent.exec = AsyncMock(return_value=_ok())
    parent.put = AsyncMock(return_value=Result(status=Status.Success, value={}))
    return parent


def _daemon(parent, *, image_id="sha256:cbd8571d4b6e" + "0" * 52, listing=""):
    """Answer the read-back the way a daemon does; everything else succeeds."""

    async def exec_side_effect(cmd, *_, **__):
        if cmd.startswith("docker image inspect"):
            return _ok(image_id + "\n", command=cmd)
        if cmd.startswith("docker images"):
            return _ok(listing, command=cmd)
        return _ok(command=cmd)

    parent.exec.side_effect = exec_side_effect


def _img(tmp: Path) -> DockerImage:
    df = tmp / "Dockerfile"
    df.write_text("FROM alpine\n")
    return DockerImage(name="api", dockerfile=df, context=tmp)


# ---------------------------------------------------------------------------
# References and the rendered command
# ---------------------------------------------------------------------------


def test_default_reference_is_name_at_latest(tmp_path):
    assert image_references(_img(tmp_path), BuildOptions()) == ["api:latest"]


def test_typed_tags_replace_the_default_and_nothing_is_added(tmp_path):
    options = BuildOptions(tags=["api:1.4", "registry.example:5000/team/api:1.4"])
    assert image_references(_img(tmp_path), options) == [
        "api:1.4",
        "registry.example:5000/team/api:1.4",
    ]


def test_the_command_carries_dockers_flags_in_dockers_spelling(tmp_path):
    img = _img(tmp_path)
    options = BuildOptions(tags=["api:1.4"], no_cache=True, pull=True, target="prod")

    cmd = build_command(ROOT, "project1", img, options)

    assert cmd.startswith("BUILDX_NO_DEFAULT_ATTESTATIONS=1 docker build ")
    assert " -t api:1.4 " in cmd
    assert " --no-cache" in cmd
    assert " --pull" in cmd
    assert " --target prod" in cmd
    assert cmd.endswith(f" {ROOT}/project1/build/api")


def test_every_build_runs_without_buildx_default_attestations(tmp_path):
    """A provenance attestation records the invocation, so under the containerd
    image store every rebuild, cached or not, would get a new image ID and compose
    would recreate its containers. The variable, not ``--provenance=false``: the
    legacy builder rejects the flag and ignores the variable."""
    archive = DockerImage(
        name="api",
        context=tmp_path / "api.tar",
        dockerfile=tmp_path / "api.tar",
        dockerfile_in_archive="Dockerfile",
    )
    for image in (_img(tmp_path), archive):
        cmd = build_command(ROOT, "project1", image, BuildOptions())
        assert cmd.startswith("BUILDX_NO_DEFAULT_ATTESTATIONS=1 docker build "), cmd
        assert "--provenance" not in cmd
        assert "--attest" not in cmd


def test_a_flag_build_arg_wins_over_the_declared_one_and_is_passed_verbatim(tmp_path):
    df = tmp_path / "Dockerfile"
    df.write_text("FROM alpine\n")
    img = DockerImage(
        name="api", dockerfile=df, context=tmp_path, build_args=(("PORT", "80"), ("MODE", "a"))
    )
    options = BuildOptions(build_args={"PORT": "8080", "URL": "http://x/?a=b c;rm -rf /"})

    cmd = build_command(ROOT, "project1", img, options)

    assert "--build-arg PORT=8080" in cmd
    assert "PORT=80 " not in cmd
    assert not cmd.endswith("PORT=80")
    assert "--build-arg MODE=a" in cmd
    assert "--build-arg 'URL=http://x/?a=b c;rm -rf /'" in cmd


def test_the_flag_target_replaces_the_declared_one(tmp_path):
    df = tmp_path / "Dockerfile"
    df.write_text("FROM alpine\n")
    img = DockerImage(name="api", dockerfile=df, context=tmp_path, target="dev")
    assert " --target prod" in build_command(ROOT, "project1", img, BuildOptions(target="prod"))
    assert " --target dev" in build_command(ROOT, "project1", img, BuildOptions())


def test_a_registry_qualified_name_stages_into_one_flat_directory(tmp_path):
    df = tmp_path / "Dockerfile"
    df.write_text("FROM alpine\n")
    img = DockerImage(name="registry.example:5000/team/api", dockerfile=df, context=tmp_path)

    cmd = build_command(ROOT, "project1", img, BuildOptions())

    assert " -t registry.example:5000/team/api:latest " in cmd
    context_dir = cmd.rsplit(" ", 1)[1]
    assert context_dir == f"{ROOT}/project1/build/registry.example_5000_team_api"


@pytest.mark.asyncio
async def test_the_build_runs_exactly_the_rendered_command(tmp_path):
    parent = _mock_parent()
    _daemon(parent, listing="api:latest cbd8571d4b6e\n")
    img = _img(tmp_path)
    options = BuildOptions(no_cache=True)

    await _build_one(parent, "project1", img, options)

    cmds = [c.args[0] for c in parent.exec.call_args_list]
    assert build_command(ROOT, "project1", img, options) in cmds


# ---------------------------------------------------------------------------
# _build_one — always builds
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_build_always_runs_and_asks_the_daemon_nothing_first(tmp_path):
    parent = _mock_parent()
    _daemon(parent, listing="api:latest cbd8571d4b6e\n")
    img = _img(tmp_path)

    res = await _build_one(parent, "project1", img, BuildOptions())

    assert res.is_ok
    cmds = [c.args[0] for c in parent.exec.call_args_list]
    builds = [c for c in cmds if "docker build " in c]
    assert len(builds) == 1, cmds
    assert "-t api:latest" in builds[0]
    assert builds[0].count(" -t ") == 1, "one tag: the declared name at :latest, nothing invented"
    assert cmds.index(builds[0]) < min(
        i for i, c in enumerate(cmds) if c.startswith("docker image inspect")
    ), "the daemon is asked only after the build"
    assert not any(c.startswith("docker tag ") for c in cmds), cmds
    # `tar -xf` (extracting the just-staged build context) must be unbounded
    # — its duration IS the extraction, which scales with the context size.
    tar_call = next(c for c in parent.exec.call_args_list if c.args[0].startswith("tar -xf "))
    assert tar_call.kwargs.get("timeout") == float("inf")


@pytest.mark.asyncio
async def test_build_failure_propagates(tmp_path):
    parent = _mock_parent()
    img = _img(tmp_path)
    build_failure = _fail("syntax error in dockerfile", command="docker build ...")

    async def exec_side_effect(cmd, *_, **__):
        if "docker build " in cmd:
            return build_failure
        return _ok()

    parent.exec.side_effect = exec_side_effect

    built = await _build_one(parent, "project1", img, BuildOptions())
    res = built.result
    assert res is build_failure, "the build's own result, not a summary of it"
    assert not built.is_ok
    assert built.references == []
    assert built.image_id is None
    assert not [
        c.args[0] for c in parent.exec.call_args_list if c.args[0].startswith("docker image")
    ]
    assert res.status is not Status.Success
    # The failing build's own result comes back whole: its captured output is
    # in output, and the command/retcode the old tuple discarded survive.
    assert "syntax error" in res.output
    # The failing result comes back WHOLE. `!= 0` would be vacuous: retcode
    # defaults to -1, so a rebuilt-and-summarized result would pass it.
    assert res.retcode == 1
    assert "docker build " in res.command


# ---------------------------------------------------------------------------
# _build_one — the report is read back from the daemon
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_report_carries_what_the_daemon_lists_for_the_built_image(tmp_path):
    parent = _mock_parent()
    _daemon(parent, listing="api:latest cbd8571d4b6e\n")

    built = await _build_one(parent, "project1", _img(tmp_path), BuildOptions())

    assert built.is_ok
    assert built.references == ["api:latest"]
    assert built.image_id == "cbd8571d4b6e"


@pytest.mark.asyncio
async def test_other_images_under_the_same_name_are_not_reported(tmp_path):
    """`docker images api` lists every tag of the repository; only the new id is ours."""
    parent = _mock_parent()
    _daemon(parent, listing="api:latest cbd8571d4b6e\napi:old 111122223333\napi:1.4 cbd8571d4b6e\n")

    built = await _build_one(parent, "project1", _img(tmp_path), BuildOptions(tags=["api"]))

    assert built.references == ["api:latest", "api:1.4"]
    assert built.image_id == "cbd8571d4b6e"


@pytest.mark.asyncio
async def test_a_build_the_daemon_does_not_list_is_a_failure(tmp_path):
    parent = _mock_parent()
    _daemon(parent, listing="")

    built = await _build_one(parent, "project1", _img(tmp_path), BuildOptions())

    assert not built.is_ok
    assert built.references == []
    assert built.image_id is None
    assert "api:latest" in built.result.output


# ---------------------------------------------------------------------------
# An archive context
# ---------------------------------------------------------------------------


def _archive_img(tmp: Path) -> DockerImage:
    archive = tmp / "ctx.tar.gz"
    archive.write_bytes(b"not opened by otto")
    return DockerImage(
        name="api",
        dockerfile=tmp / "docker" / "Dockerfile",
        context=archive,
        dockerfile_in_archive="docker/Dockerfile",
    )


_ARCHIVE_REMOVAL = (
    f"rm -rf {ROOT}/project1/build/api.ctx.tar.gz && "
    f"{{ rmdir {ROOT}/project1/build {ROOT}/project1 2>/dev/null || true; }}"
)
"""The one removal both build forms render, here for the archive."""


def test_an_archive_is_given_to_docker_on_stdin_with_the_inner_dockerfile(tmp_path):
    cmd = build_command(ROOT, "project1", _archive_img(tmp_path), BuildOptions())
    assert " -f docker/Dockerfile " in cmd
    assert cmd.endswith(f" - < {ROOT}/project1/build/api.ctx.tar.gz")


@pytest.mark.asyncio
async def test_an_archive_is_uploaded_unopened_and_removed_after_a_failed_build(tmp_path):
    parent = _mock_parent()
    img = _archive_img(tmp_path)
    failure = _fail("no such file: docker/Dockerfile", command="docker build ...")

    async def exec_side_effect(cmd, *_, **__):
        return failure if "docker build " in cmd else _ok(command=cmd)

    parent.exec.side_effect = exec_side_effect

    built = await _build_one(parent, "project1", img, BuildOptions())

    assert built.result is failure, "docker's own error, whole"
    put_sources = parent.put.call_args.args[0]
    assert put_sources == [img.context], "the user's file itself, not a re-tarred copy"
    cmds = [c.args[0] for c in parent.exec.call_args_list]
    assert not any(c.startswith("tar ") for c in cmds), "otto never opens the archive"
    assert cmds[-1] == _ARCHIVE_REMOVAL


@pytest.mark.asyncio
async def test_an_archive_is_removed_before_the_daemon_is_read_after_a_good_build(tmp_path):
    parent = _mock_parent()
    img = _archive_img(tmp_path)
    _daemon(parent, listing="api:latest cbd8571d4b6e\n")

    built = await _build_one(parent, "project1", img, BuildOptions())

    assert built.references == ["api:latest"]
    cmds = [c.args[0] for c in parent.exec.call_args_list]
    removed = cmds.index(_ARCHIVE_REMOVAL)
    assert "docker build " in cmds[removed - 1]
    assert cmds[removed + 1].startswith("docker image inspect")


@pytest.mark.asyncio
async def test_a_failed_archive_removal_does_not_replace_the_builds_outcome(tmp_path):
    parent = _mock_parent()
    img = _archive_img(tmp_path)
    failure = _fail("docker's own error", command="docker build ...")

    async def exec_side_effect(cmd, *_, **__):
        if cmd.startswith("rm -rf "):
            raise OSError("transport gone")
        return failure if "docker build " in cmd else _ok(command=cmd)

    parent.exec.side_effect = exec_side_effect

    built = await _build_one(parent, "project1", img, BuildOptions())

    assert built.result is failure


@pytest.mark.asyncio
async def test_an_archive_removal_that_exits_non_zero_warns_and_keeps_the_builds_outcome(tmp_path):
    parent = _mock_parent()
    parent.id = "test3"
    img = _archive_img(tmp_path)
    failure = _fail("docker's own error", command="docker build ...")

    async def exec_side_effect(cmd, *_, **__):
        if cmd.startswith("rm -rf "):
            return _fail("rm: cannot remove: Permission denied", command=cmd)
        return failure if "docker build " in cmd else _ok(command=cmd)

    parent.exec.side_effect = exec_side_effect

    with patch("otto.docker.build.logger") as log:
        built = await _build_one(parent, "project1", img, BuildOptions())

    assert built.result is failure
    warned = [c.args[0] for c in log.warning.call_args_list]
    assert len(warned) == 1
    assert "test3" in warned[0]
    assert f"{ROOT}/project1/build/api.ctx.tar.gz" in warned[0]
    assert "Permission denied" in warned[0]


# ---------------------------------------------------------------------------
# A directory context
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("build_ok", [True, False])
async def test_a_directory_context_is_removed_after_its_build(tmp_path, build_ok):
    parent = _mock_parent()
    img = _img(tmp_path)
    _daemon(parent, listing="api:latest cbd8571d4b6e\n")
    if not build_ok:

        async def exec_side_effect(cmd, *_, **__):
            if "docker build " in cmd:
                return _fail("boom", command=cmd)
            return _ok(command=cmd)

        parent.exec.side_effect = exec_side_effect
    await _build_one(parent, "project1", img, BuildOptions())
    cmds = [c.args[0] for c in parent.exec.call_args_list]
    # Exact, not a prefix: staging's own wipe also starts `rm -rf <context> `.
    removal = (
        f"rm -rf {ROOT}/project1/build/api && "
        f"{{ rmdir {ROOT}/project1/build {ROOT}/project1 2>/dev/null || true; }}"
    )
    assert removal in cmds, cmds
    build = next(i for i, c in enumerate(cmds) if "docker build " in c)
    assert cmds.index(removal) > build


@pytest.mark.asyncio
async def test_build_images_stages_under_the_suffixed_stack_key(tmp_path, monkeypatch):
    """A build stages under the suffixed key, so distinct suffixes never share a context."""
    from otto.config.scope import DockerSettings
    from otto.docker.build import build_images
    from tests._fixtures.fake_project import fake_project

    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    parent = _mock_parent()
    _daemon(parent, listing="api:latest cbd8571d4b6e\n")
    project = fake_project("project1", docker_settings=DockerSettings(images=(_img(tmp_path),)))

    await build_images(project=project, parent=parent)

    cmds = [c.args[0] for c in parent.exec.call_args_list]
    assert any(c.endswith(f" {ROOT}/otto-project1-u/build/api") for c in cmds), cmds


@pytest.mark.asyncio
async def test_a_generator_of_image_names_builds_every_image_it_names(tmp_path):
    """The selection is read once: a one-shot iterable still selects what it names."""
    from types import SimpleNamespace

    from otto.docker import build as build_mod
    from tests._fixtures.fake_project import fake_project

    images = []
    for name in ("one", "two", "three"):
        ctx = tmp_path / name
        ctx.mkdir()
        (ctx / "Dockerfile").write_text("FROM alpine\n")
        images.append(DockerImage(name=name, dockerfile=ctx / "Dockerfile", context=ctx))
    project = fake_project("p", docker_settings=SimpleNamespace(images=tuple(images)))
    built: list[str] = []

    async def _one(_parent, _key, image, _options):
        built.append(image.name)
        return SimpleNamespace(name=image.name)

    with patch.object(build_mod, "_build_one", _one):
        results = await build_mod.build_images(
            project=project, parent=object(), image_names=(n for n in ("three", "one"))
        )

    assert built == ["one", "three"]
    assert list(results) == ["one", "three"]
