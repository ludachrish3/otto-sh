"""The sample images' one base image, and the check that a bed's daemon holds it (#2095).

The docker e2e lane builds the sample Dockerfiles on the lab's daemons. BuildKit
resolves a ``FROM`` the daemon holds from its own store and asks a registry only
for one it does not, so the lane needs no registry exactly when the daemon holds
:data:`~tests._fixtures.docker_base.SAMPLE_BASE_IMAGE` and every sample names it.
"""

import asyncio
import re
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from otto.result import CommandResult
from otto.utils import Status
from tests._fixtures.docker_base import SAMPLE_BASE_IMAGE, ensure_image, ensure_image_command
from tests._fixtures.paths import TESTS_ROOT

_FROM = re.compile(r"^FROM\s+(?:--platform=\S+\s+)?(?P<image>\S+)", re.IGNORECASE | re.MULTILINE)

_ALPINE = re.compile(r"(docker\.io/)?(library/)?alpine([:@]|$)")

_SAMPLES = sorted(TESTS_ROOT.glob("project*/docker/**/Dockerfile"))


def _alpine_bases(dockerfile: Path) -> "list[str]":
    """The ``FROM`` images of *dockerfile* that are alpine, under any tag or digest."""
    images = [m["image"] for m in _FROM.finditer(dockerfile.read_text())]
    return [image for image in images if _ALPINE.match(image)]


def test_every_sample_built_from_alpine_names_the_one_base_image():
    with_alpine = {path: _alpine_bases(path) for path in _SAMPLES if _alpine_bases(path)}
    # The three the docker and coverage lanes build: a glob that found none would pass vacuously.
    assert {p.relative_to(TESTS_ROOT).parts[0] for p in with_alpine} >= {
        "project1",
        "project2",
        "project5",
    }, with_alpine
    wrong = {str(p): bases for p, bases in with_alpine.items() if set(bases) != {SAMPLE_BASE_IMAGE}}
    assert not wrong, f"name {SAMPLE_BASE_IMAGE} (tests/_fixtures/docker_base.py): {wrong}"


def _fake_docker(tmp_path: Path, *, holds: bool, pull_ok: bool = True) -> Path:
    """A ``docker`` on PATH that holds the image or not, and logs each call it gets."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "docker"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> {tmp_path}/calls\n'
        'case "$1 $2" in\n'
        f"  'image inspect') exit {0 if holds else 1} ;;\n"
        f"  'pull -q') echo pulled; exit {0 if pull_ok else 1} ;;\n"
        "esac\n"
        "exit 2\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return bin_dir


def _local_parent(bin_dir: Path) -> Any:
    """A host double that runs each command in a local ``sh`` with *bin_dir* first on PATH."""

    async def exec(cmd: str, *, timeout: float) -> CommandResult:  # noqa: A001 - the host verb's name
        proc = await asyncio.create_subprocess_exec(
            "sh",
            "-c",
            cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        status = Status.Success if proc.returncode == 0 else Status.Error
        return CommandResult(
            status=status, output=out.decode(), retcode=proc.returncode or 0, command=cmd
        )

    return SimpleNamespace(id="test1", exec=exec)


def _calls(tmp_path: Path) -> "list[str]":
    log = tmp_path / "calls"
    return log.read_text().splitlines() if log.exists() else []


@pytest.mark.asyncio
async def test_a_daemon_that_holds_the_image_is_only_asked_its_store(tmp_path):
    parent = _local_parent(_fake_docker(tmp_path, holds=True))
    await ensure_image(cast("Any", parent))
    assert _calls(tmp_path) == [f"image inspect --format . {SAMPLE_BASE_IMAGE}"]


@pytest.mark.asyncio
async def test_a_daemon_without_the_image_pulls_it_once(tmp_path):
    parent = _local_parent(_fake_docker(tmp_path, holds=False))
    await ensure_image(cast("Any", parent))
    assert _calls(tmp_path) == [
        f"image inspect --format . {SAMPLE_BASE_IMAGE}",
        f"pull -q {SAMPLE_BASE_IMAGE}",
    ]


@pytest.mark.asyncio
async def test_a_failed_pull_names_the_host_the_image_and_dockers_words(tmp_path):
    parent = _local_parent(_fake_docker(tmp_path, holds=False, pull_ok=False))
    with pytest.raises(RuntimeError) as raised:
        await ensure_image(cast("Any", parent))
    message = str(raised.value)
    assert "test1" in message
    assert SAMPLE_BASE_IMAGE in message
    assert "pulled" in message  # docker's own output rides along


def test_the_command_quotes_the_image():
    assert ensure_image_command("a b:1") == (
        "docker image inspect --format . 'a b:1' >/dev/null 2>&1 || docker pull -q 'a b:1'"
    )
