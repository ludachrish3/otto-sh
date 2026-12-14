"""The e2e image fixtures build and save their fixed tags as one step (#1813).

Every checkout on a dev box shares its one docker daemon, and the container
fixtures tag their images with fixed names. ``docker_build_save.sh`` holds a
host-wide lock, at one fixed path whatever each checkout's cache directory, across
build, save and id record, so a checkout's tarball and
recorded id are its own build even while another checkout builds the same tag.
"""

import os
import subprocess
from pathlib import Path

from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e.cov._project5_build import DOCKER_BUILD_SAVE, saved_image_id

# A daemon with one tag: `build` sets it to the context's name after a pause
# (the window another checkout's build lands in), `save` writes what the tag
# holds, `image inspect` prints it as the id.
_FAKE_DOCKER = """#!/usr/bin/env bash
set -eu
state="$FAKE_DOCKER_STATE/tag"
case "$1" in
build)
    for ctx in "$@"; do :; done
    printf '%s\\n' "$@" >"$ctx/build-args"
    echo "$(basename "$ctx")" >"$state.new"
    sleep 0.4
    mv "$state.new" "$state"
    ;;
save) cp "$state" "$3" ;;
image) cat "$state" ;;
esac
"""


def _env(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(_FAKE_DOCKER)
    docker.chmod(0o755)
    state = tmp_path / "daemon"
    state.mkdir()
    return {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_DOCKER_STATE": str(state),
        "OTTO_DOCKER_LOCK_DIR": str(tmp_path),
    }


def test_two_checkouts_each_save_and_record_their_own_build(tmp_path: Path) -> None:
    """Each checkout has its own cache directory, yet both take the one lock."""
    env = _env(tmp_path)
    runs = []
    for name in ("checkout_a", "checkout_b"):
        context = tmp_path / name
        context.mkdir()
        checkout_env = {**env, "XDG_CACHE_HOME": str(context / "cache")}
        tarball = context / "image.tar"
        argv = [
            str(DOCKER_BUILD_SAVE),
            "img:e2e",
            str(tarball),
            "--platform",
            "linux/arm64",
            str(context),
        ]
        runs.append((name, tarball, subprocess.Popen(argv, env=checkout_env)))
    try:
        for _, _, proc in runs:
            assert proc.wait(timeout=30) == 0
    finally:
        for _, _, proc in runs:
            proc.kill()
            proc.wait()
    for name, tarball, _ in runs:
        assert tarball.read_text().strip() == name
        assert saved_image_id(tarball) == name
        args = (tarball.parent / "build-args").read_text().splitlines()
        assert args[args.index("--platform") + 1] == "linux/arm64"


def test_every_image_fixture_builds_through_the_helper() -> None:
    for build in ("tests/project_ctr/build.sh", "tests/project5/docker/build.sh"):
        lines = (CHECKOUT_ROOT / build).read_text().splitlines()
        text = "\n".join(line for line in lines if not line.lstrip().startswith("#"))
        assert "docker_build_save.sh" in text, build
        assert "docker save" not in text, build
        assert "docker build" not in text, build
