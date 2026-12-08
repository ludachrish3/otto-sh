"""A ``[[docker.images]]`` entry whose Dockerfile or context is missing is a config error (#674).

Before, the build tarred the context and then the Dockerfile, and a missing
file surfaced as a ``FileNotFoundError`` traceback out of ``tarfile``. Now the
declared paths are checked before anything is tarred or sent, and the refusal
is one line naming the image, the settings key and the resolved path.
"""

import io
import os
import tarfile
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple
from unittest.mock import AsyncMock, MagicMock

import pytest

from otto.config.scope import DockerImage
from otto.docker.build import DockerImageConfigError, build_images, check_declared_paths
from otto.errors import OttoError
from otto.result import CommandResult, Result
from otto.utils import Status
from tests._fixtures.fake_project import fake_project
from tests.conftest import active_context

pytestmark = pytest.mark.asyncio


def _parent() -> MagicMock:
    parent = MagicMock()
    parent.id = "test3"
    parent.exec = AsyncMock(
        return_value=CommandResult(status=Status.Success, output="", command="x", retcode=0)
    )
    parent.put = AsyncMock()
    return parent


def _project(*images: DockerImage):
    return fake_project(
        "mix", docker_settings=SimpleNamespace(images=images, composes=(), use_cases=())
    )


async def test_a_missing_dockerfile_is_one_config_error_naming_image_key_and_path(tmp_path):
    image = DockerImage(name="stack", dockerfile=tmp_path / "Dockerfile", context=tmp_path)
    parent = _parent()

    with pytest.raises(DockerImageConfigError) as caught:
        await build_images(project=_project(image), parent=parent)

    message = str(caught.value)
    assert "\n" not in message
    assert "'stack'" in message
    assert "dockerfile" in message
    assert str(tmp_path / "Dockerfile") in message
    assert isinstance(caught.value, OttoError)
    # Refused before anything reached the parent.
    parent.exec.assert_not_awaited()
    parent.put.assert_not_awaited()


async def test_a_missing_context_is_one_config_error_naming_the_context_key(tmp_path):
    (tmp_path / "Dockerfile").write_text("FROM alpine\n")
    missing = tmp_path / "no-such-dir"
    image = DockerImage(name="stack", dockerfile=tmp_path / "Dockerfile", context=missing)

    with pytest.raises(DockerImageConfigError) as caught:
        await build_images(project=_project(image), parent=_parent())

    message = str(caught.value)
    assert "\n" not in message
    assert "'stack'" in message
    assert "context" in message
    assert str(missing) in message


async def test_a_context_that_is_a_file_but_not_an_archive_is_refused(tmp_path):
    (tmp_path / "Dockerfile").write_text("FROM alpine\n")
    not_a_dir = tmp_path / "ctx.txt"
    not_a_dir.write_text("x")
    image = DockerImage(name="stack", dockerfile=tmp_path / "Dockerfile", context=not_a_dir)

    with pytest.raises(DockerImageConfigError, match="not a directory"):
        await build_images(project=_project(image), parent=_parent())


async def test_an_archive_context_is_not_asked_for_a_dockerfile_on_disk(tmp_path):
    archive = tmp_path / "ctx.tar"
    image = DockerImage(
        name="stack",
        dockerfile=tmp_path / "Dockerfile",  # a path INSIDE the archive; not on disk
        context=archive,
        dockerfile_in_archive="Dockerfile",
    )
    # The archive itself must exist ...
    with pytest.raises(DockerImageConfigError, match="context"):
        await build_images(project=_project(image), parent=_parent())
    # ... and once it does, the missing on-disk Dockerfile is not a refusal.
    archive.write_bytes(b"")
    from otto.docker.build import check_declared_paths

    check_declared_paths("mix", image)


async def test_only_the_selected_images_are_checked(tmp_path):
    good = tmp_path / "good"
    good.mkdir()
    (good / "Dockerfile").write_text("FROM alpine\n")
    broken = DockerImage(name="broken", dockerfile=tmp_path / "nope", context=tmp_path)
    fine = DockerImage(name="fine", dockerfile=good / "Dockerfile", context=good)

    from otto.docker.build import check_declared_paths

    check_declared_paths("mix", fine)
    with pytest.raises(DockerImageConfigError):
        check_declared_paths("mix", broken)
    # Selecting no image of a project with a broken entry is not this build's problem.
    assert (
        await build_images(project=_project(broken, fine), parent=_parent(), image_names=[]) == {}
    )


# -- context_files: checked against the disk, then added to the staged context --


def _ctx_image(tmp_path: Path, files: dict[str, Path], *, outside_dockerfile: bool = False):
    ctx = tmp_path / "ctx"
    ctx.mkdir(exist_ok=True)
    dockerfile = tmp_path / "Dockerfile" if outside_dockerfile else ctx / "Dockerfile"
    dockerfile.write_text("FROM alpine\n")
    return DockerImage(
        name="stack",
        dockerfile=dockerfile,
        context=ctx,
        context_files=tuple(sorted(files.items())),
    )


def _refusal(image: DockerImage, *fragments: object) -> str:
    with pytest.raises(DockerImageConfigError) as caught:
        check_declared_paths("mix", image)
    message = str(caught.value)
    assert "\n" not in message
    assert message.startswith("[[docker.images]] 'stack' in project 'mix': ")
    assert "context_files" in message
    for fragment in fragments:
        assert str(fragment) in message, message
    return message


def _source(tmp_path: Path, name: str = "payload.txt", text: str = "payload\n") -> Path:
    src = tmp_path / "outside" / name
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text(text)
    return src


async def test_valid_context_files_pass_the_check(tmp_path):
    src = _source(tmp_path)
    certs = tmp_path / "outside" / "certs"
    certs.mkdir()
    (certs / "ca.pem").write_text("ca")
    check_declared_paths("mix", _ctx_image(tmp_path, {"vendor/p.txt": src, "certs": certs}))


async def test_a_missing_context_files_source_is_refused(tmp_path):
    missing = tmp_path / "outside" / "nope.txt"
    _refusal(_ctx_image(tmp_path, {"vendor/nope.txt": missing}), "vendor/nope.txt", missing)


@pytest.mark.parametrize("kind", ["file", "dir", "dangling-link"])
async def test_a_context_files_key_the_context_already_holds_is_refused(tmp_path, kind):
    src = _source(tmp_path)
    image = _ctx_image(tmp_path, {"vendor": src})
    held = image.context / "vendor"
    if kind == "file":
        held.write_text("x")
    elif kind == "dir":
        held.mkdir()
    else:
        held.symlink_to(tmp_path / "gone")
    _refusal(image, "'vendor'", src, held)


@pytest.mark.parametrize("key", ["Dockerfile", "Dockerfile/child"])
async def test_a_context_files_key_naming_the_relocated_dockerfile_is_refused(tmp_path, key):
    src = _source(tmp_path)
    image = _ctx_image(tmp_path, {key: src}, outside_dockerfile=True)
    _refusal(image, repr(key), src, image.dockerfile)


async def test_a_context_files_key_naming_a_dockerfile_inside_the_context_is_refused(tmp_path):
    src = _source(tmp_path)
    image = _ctx_image(tmp_path, {"Dockerfile": src})
    _refusal(image, "'Dockerfile'", src, image.dockerfile)


@pytest.mark.parametrize("kind", ["file", "dir-link"])
async def test_a_context_files_key_under_a_file_or_symlink_in_the_context_is_refused(
    tmp_path, kind
):
    src = _source(tmp_path)
    image = _ctx_image(tmp_path, {"vendor/p.txt": src})
    vendor = image.context / "vendor"
    if kind == "file":
        vendor.write_text("x")
    else:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        vendor.symlink_to(elsewhere)
    _refusal(image, "'vendor/p.txt'", vendor)


async def test_a_key_under_a_real_directory_of_the_context_passes(tmp_path):
    src = _source(tmp_path)
    image = _ctx_image(tmp_path, {"vendor/p.txt": src})
    (image.context / "vendor").mkdir()
    check_declared_paths("mix", image)


async def test_a_dangling_symlink_source_is_refused(tmp_path):
    link = tmp_path / "outside" / "link"
    link.parent.mkdir()
    link.symlink_to(tmp_path / "gone")
    _refusal(_ctx_image(tmp_path, {"p": link}), "'p'", link)


async def test_a_source_that_is_itself_a_loop_is_refused(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a").symlink_to(outside / "b")
    (outside / "b").symlink_to(outside / "a")
    _refusal(_ctx_image(tmp_path, {"p": outside / "a"}), "'p'", outside / "a")


async def test_a_source_neither_file_nor_directory_is_refused(tmp_path):
    fifo = tmp_path / "outside" / "fifo"
    fifo.parent.mkdir()
    os.mkfifo(fifo)
    _refusal(_ctx_image(tmp_path, {"p": fifo}), "'p'", fifo)


@pytest.mark.parametrize("kind", ["dangling", "loop"])
async def test_a_dangling_or_looping_link_inside_a_directory_source_is_refused(tmp_path, kind):
    certs = tmp_path / "outside" / "certs"
    (certs / "sub").mkdir(parents=True)
    link = certs / "sub" / "bad"
    link.symlink_to(tmp_path / "gone" if kind == "dangling" else certs)
    _refusal(_ctx_image(tmp_path, {"certs": certs}), "'certs'", link)


async def test_two_sibling_links_to_one_directory_are_not_a_loop(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "f").write_text("f")
    certs = tmp_path / "outside" / "certs"
    certs.mkdir(parents=True)
    (certs / "one").symlink_to(shared)
    (certs / "two").symlink_to(shared)
    check_declared_paths("mix", _ctx_image(tmp_path, {"certs": certs}))


async def test_without_context_files_no_new_refusal(tmp_path):
    image = _ctx_image(tmp_path, {}, outside_dockerfile=True)
    (image.context / "Dockerfile").symlink_to(tmp_path / "gone")
    check_declared_paths("mix", image)


async def test_the_context_files_checks_run_under_a_dry_run(tmp_path):
    """A dry run refuses the same way; the config error wins over the dry-run decline."""
    missing = tmp_path / "outside" / "nope.txt"
    image = _ctx_image(tmp_path, {"vendor/nope.txt": missing})
    parent = _parent()
    with active_context(dry_run=True), pytest.raises(DockerImageConfigError, match="context_files"):
        await build_images(project=_project(image), parent=parent)
    parent.exec.assert_not_awaited()
    parent.put.assert_not_awaited()


# -- the staged tar --


class _Staged(NamedTuple):
    """What one staging run handed the fake parent's ``put``."""

    data: bytes
    local_tar: Path
    dest: Path
    remote_dir: Path


async def _stage(monkeypatch, image: DockerImage) -> _Staged:
    """Stage *image* against a fake parent; return what its ``put`` was handed."""
    from otto.docker import staging

    monkeypatch.setattr(staging, "ensure_private_root", AsyncMock(return_value=Path("/r")))
    captured: list[tuple[bytes, Path, Path]] = []

    async def put(paths, dest):
        # Read inside the call: staging deletes the temp tar once put returns.
        captured.append((Path(paths[0]).read_bytes(), Path(paths[0]), dest))
        return Result(status=Status.Success, value={})

    parent = _parent()
    parent.put = AsyncMock(side_effect=put)
    remote_dir = await staging.stage_image_context(parent, "mix", image)
    assert len(captured) == 1
    return _Staged(*captured[0], remote_dir=remote_dir)


async def _staged_tar(monkeypatch, image: DockerImage) -> bytes:
    """Stage *image* against a fake parent; return the tar bytes it was handed."""
    return (await _stage(monkeypatch, image)).data


def _members(data: bytes) -> dict[str, tarfile.TarInfo]:
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        return {m.name: m for m in tar.getmembers()}


def _read(data: bytes, name: str) -> bytes:
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        member = tar.extractfile(name)
        assert member is not None
        return member.read()


async def test_context_files_land_at_their_keys(tmp_path, monkeypatch):
    src = _source(tmp_path, "sdk.tar.gz", "sdk-bytes")
    src.chmod(0o640)
    certs = tmp_path / "outside" / "certs"
    certs.mkdir()
    (certs / "ca.pem").write_text("ca")
    (certs / "ca.pem").chmod(0o600)
    image = _ctx_image(tmp_path, {"vendor/sdk.tar.gz": src, "certs": certs})
    data = await _staged_tar(monkeypatch, image)
    members = _members(data)
    assert members["./vendor/sdk.tar.gz"].isreg()
    assert members["./vendor/sdk.tar.gz"].mode == 0o640
    assert _read(data, "./vendor/sdk.tar.gz") == b"sdk-bytes"
    assert members["./certs"].isdir()
    assert members["./certs/ca.pem"].mode == 0o600
    assert _read(data, "./certs/ca.pem") == b"ca"


async def test_context_files_sources_follow_symlinks(tmp_path, monkeypatch):
    target = tmp_path / "outside.txt"
    target.write_text("real")
    outside = tmp_path / "outside"
    (outside / "certs").mkdir(parents=True)
    (outside / "link.txt").symlink_to(target)
    (outside / "certs" / "inner").symlink_to(target)
    image = _ctx_image(tmp_path, {"a.txt": outside / "link.txt", "certs": outside / "certs"})
    data = await _staged_tar(monkeypatch, image)
    members = _members(data)
    for name in ("./a.txt", "./certs/inner"):
        assert members[name].isreg(), name
        assert _read(data, name) == b"real"


async def test_sibling_links_to_one_directory_both_ship_regular_files(tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "f").write_text("shared")
    certs = tmp_path / "outside" / "certs"
    certs.mkdir(parents=True)
    (certs / "one").symlink_to(shared)
    (certs / "two").symlink_to(shared)
    data = await _staged_tar(monkeypatch, _ctx_image(tmp_path, {"certs": certs}))
    members = _members(data)
    for name in ("./certs/one/f", "./certs/two/f"):
        assert members[name].isreg(), name
        assert _read(data, name) == b"shared"


async def test_a_source_hard_linked_to_a_context_file_ships_a_regular_file(tmp_path, monkeypatch):
    image = _ctx_image(tmp_path, {})
    inside = image.context / "inside.txt"
    inside.write_text("hard")
    source = tmp_path / "outside" / "hard.txt"
    source.parent.mkdir()
    os.link(inside, source)
    image = _ctx_image(tmp_path, {"vendor/hard.txt": source})
    data = await _staged_tar(monkeypatch, image)
    member = _members(data)["./vendor/hard.txt"]
    assert member.isreg()
    assert _read(data, "./vendor/hard.txt") == b"hard"


async def test_a_symlink_inside_the_context_tree_is_still_shipped_as_a_link(tmp_path, monkeypatch):
    src = _source(tmp_path)
    image = _ctx_image(tmp_path, {"vendor/p.txt": src})
    (image.context / "real.txt").write_text("r")
    (image.context / "alias").symlink_to("real.txt")
    members = _members(await _staged_tar(monkeypatch, image))
    assert members["./alias"].issym()
    assert members["./alias"].linkname == "real.txt"


def _legacy_tar(image: DockerImage) -> bytes:
    """The tar staging assembled before ``context_files`` existed."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        tar.add(image.context, arcname=".")
        try:
            image.dockerfile.relative_to(image.context)
        except ValueError:
            tar.add(image.dockerfile, arcname=image.dockerfile.name)
    return buffer.getvalue()


@pytest.mark.parametrize("outside", [False, True])
async def test_without_context_files_the_tar_members_are_unchanged(tmp_path, monkeypatch, outside):
    image = _ctx_image(tmp_path, {}, outside_dockerfile=outside)
    (image.context / "app").mkdir()
    (image.context / "app" / "main.py").write_text("print()\n")
    (image.context / "alias").symlink_to("app/main.py")
    (image.context / "dangling").symlink_to("nowhere")
    assert await _staged_tar(monkeypatch, image) == _legacy_tar(image)


# -- a namespaced image name (#1789) --


@pytest.mark.parametrize("name", ["library/ubuntu", "registry.local:5000/team/app"])
async def test_a_namespaced_image_stages_with_a_one_segment_local_tarball(
    tmp_path, monkeypatch, name
):
    """An image name may carry a registry, port and path; staging still tars it.

    The local tarball was named after the raw name, so each ``/`` became a
    directory under the temp dir that nothing made, and staging failed before a
    byte was sent. A fresh, empty temp dir stands in for ``/tmp``, so no
    directory left by an earlier manual ``mkdir`` can mask the bug.
    """
    from otto.docker import staging

    tmp_dir = tmp_path / "tmp"
    tmp_dir.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_dir))
    ctx = _ctx_image(tmp_path, {})
    image = DockerImage(name=name, dockerfile=ctx.dockerfile, context=ctx.context)

    staged = await _stage(monkeypatch, image)

    assert staged.local_tar.parent == tmp_dir
    assert staged.local_tar.name.startswith(f"otto-docker-{staging.stage_key(name)}-")
    assert staged.dest == staged.remote_dir == staging.image_build_dir(Path("/r"), "mix", name)
    # The temp tarball is gone, and nothing else was left in the temp dir.
    assert list(tmp_dir.iterdir()) == []
