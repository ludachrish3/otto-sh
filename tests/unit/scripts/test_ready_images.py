"""The names and keys of the bed's ready-made parts (``scripts/bed/ready_images.py``).

Each test edits a copy of one input in a scratch git checkout and holds the key to change, or
holds it to stay: a key that misses an input serves a stale part, and one that holds more than
the part holds makes parts for nothing.
"""

import json
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.bed import ready_images, runner_bed
from scripts.bed.ready_images import InputsError
from scripts.bed.runner_bed import BedError
from tests._fixtures.paths import CHECKOUT_ROOT

COPIED = (
    "scripts/bed",
    "scripts/build_busybox_guest_images.py",
    "scripts/render_chaos_guest_seed.py",
    "tests/_ambient_env.py",
    "tests/_fixtures/busybox.py",
    "tests/_fixtures/busybox_pins.json",
    "tests/_fixtures/guest",
    "tests/firmware/zephyr",
)
DOCKERFILE = "scripts/bed/image/Dockerfile"
IGNORE = "scripts/bed/image/Dockerfile.dockerignore"
TABLE = "scripts/bed/zephyr_guests.json"
LINK = "scripts/bed/provision/zz-link"


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """The files the images and the workspaces are made from, in a git checkout of their own."""
    root = tmp_path / "checkout"
    listed = subprocess.run(
        [
            "git",
            "-C",
            str(CHECKOUT_ROOT),
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
            "--",
            *COPIED,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split("\0")
    for name in filter(None, listed):
        source = CHECKOUT_ROOT / name
        if not source.exists():
            continue
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_symlink():
            target.symlink_to(source.readlink())
        else:
            shutil.copy2(source, target)
    (root / LINK).symlink_to("_lib.sh")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    return root


@pytest.fixture
def python3(tmp_path: Path, monkeypatch):
    """Put a ``python3`` that says its version first on ``PATH``; return a setter of the version."""
    directory = tmp_path / "fakebin"
    directory.mkdir()
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")

    def say(version: str) -> None:
        script = directory / "python3"
        script.write_text(f"#!/bin/sh\necho 'Python {version}'\n", encoding="utf-8")
        script.chmod(0o755)

    say("3.12.3")
    return say


def _edit_table(root: Path, change) -> None:
    path = root / TABLE
    table = json.loads(path.read_text(encoding="utf-8"))
    change(table)
    path.write_text(json.dumps(table, indent=2) + "\n", encoding="utf-8")


def _append(name: str, text: str = "\n# changed\n"):
    def edit(root: Path) -> None:
        with (root / name).open("a", encoding="utf-8") as handle:
            handle.write(text)

    return edit


def _chmod(name: str):
    def edit(root: Path) -> None:
        (root / name).chmod(0o755 if not os.access(root / name, os.X_OK) else 0o644)

    return edit


def _retarget(root: Path) -> None:
    (root / LINK).unlink()
    (root / LINK).symlink_to("hosts.py")


def _new_tracked(root: Path) -> None:
    (root / "scripts/bed/provision/zz-new.sh").write_text("echo new\n", encoding="utf-8")
    _git(root, "add", "-A")


def _ignore_more(root: Path) -> None:
    _append(IGNORE, "**/*.orig\n")(root)


def _machine(monkeypatch) -> None:
    other = "x86_64" if platform.machine().lower() in ("aarch64", "arm64") else "aarch64"
    monkeypatch.setattr("platform.machine", lambda: other)


def _revision(monkeypatch) -> None:
    monkeypatch.setitem(ready_images.REVISIONS, "host", ready_images.REVISIONS["host"] + 1)


CHANGES = [
    ("the Dockerfile's text", "host", _append(DOCKERFILE, "\n# changed\n")),
    ("a copied file's bytes", "host", _append("scripts/bed/hosts.json", "\n")),
    ("a copied file's executable bit", "host", _chmod("scripts/bed/image/boot.sh")),
    ("a link's target", "host", _retarget),
    ("a new tracked file in a copied directory", "host", _new_tracked),
    ("the ignore file", "host", _ignore_more),
    ("a file of a stage below", "zephyr", _append("scripts/bed/hosts.json", "\n")),
    ("a file of the stage itself", "zephyr", _append("scripts/bed/guests/chaos.sh")),
    ("the Zephyr table the chaos stage copies", "zephyr", _append(TABLE, "\n")),
]


@pytest.mark.parametrize(("what", "target", "edit"), CHANGES, ids=[c[0] for c in CHANGES])
def test_an_image_key_changes_with_each_kind_of_input(checkout, what, target, edit):
    before = ready_images.part_tag(target, checkout)
    edit(checkout)
    assert ready_images.part_tag(target, checkout) != before


def test_an_image_key_changes_with_the_machine_type(checkout, monkeypatch):
    before = ready_images.part_tag("host", checkout)
    _machine(monkeypatch)
    assert ready_images.part_tag("host", checkout) != before


def test_an_image_key_changes_with_the_parts_revision_and_no_other_part(checkout, monkeypatch):
    before = {part: ready_images.part_tag(part, checkout) for part in ready_images.parts()}
    _revision(monkeypatch)
    after = {part: ready_images.part_tag(part, checkout) for part in ready_images.parts()}
    assert {part for part in before if before[part] != after[part]} == {"host"}


def test_chaos_and_zephyr_have_two_keys_and_the_tag_is_the_part_and_32_hex(checkout):
    chaos, zephyr = (ready_images.part_tag(part, checkout) for part in ("chaos", "zephyr"))
    assert chaos != zephyr
    assert re.fullmatch(r"chaos-[0-9a-f]{32}", chaos)
    assert re.fullmatch(r"zephyr-[0-9a-f]{32}", zephyr)


def test_an_image_key_ignores_what_the_image_does_not_hold(checkout):
    names = [target.name for target in runner_bed.TARGETS]
    before = {name: ready_images.part_tag(name, checkout) for name in names}
    _append("scripts/bed/guests/busybox.sh")(checkout)
    pycache = checkout / "scripts/bed/provision/__pycache__"
    pycache.mkdir()
    (pycache / "x.pyc").write_bytes(b"\0")
    after = {name: ready_images.part_tag(name, checkout) for name in names}
    changed = {name for name in names if before[name] != after[name]}
    assert changed == {"busybox", "modules"}


def test_the_ignore_file_keeps_a_compiled_cache_out_of_the_build_and_the_key(checkout):
    assert "**/__pycache__" in (checkout / IGNORE).read_text(encoding="utf-8").splitlines()
    before = ready_images.image_inputs("host", checkout)
    pycache = checkout / "scripts/bed/provision/__pycache__"
    pycache.mkdir()
    (pycache / "x.pyc").write_bytes(b"\0")
    assert ready_images.image_inputs("host", checkout) == before
    (checkout / IGNORE).unlink()
    with pytest.raises(InputsError, match=re.escape("x.pyc")):
        ready_images.image_inputs("host", checkout)


def test_an_untracked_file_that_docker_would_copy_is_an_error(checkout):
    (checkout / "tests/firmware/zephyr/zz-untracked.c").write_text("x\n", encoding="utf-8")
    with pytest.raises(InputsError, match=re.escape("zz-untracked.c")):
        ready_images.image_inputs("chaos", checkout)
    # a stage that does not copy that directory has no use for it
    assert ready_images.image_inputs("host", checkout)


def test_a_file_of_a_stage_not_in_the_chain_is_not_read(checkout):
    (checkout / "scripts/bed/guests/busybox.sh").unlink()
    _git(checkout, "add", "-A")
    assert ready_images.image_inputs("zephyr", checkout)
    with pytest.raises(InputsError, match=re.escape("busybox.sh")):
        ready_images.image_inputs("busybox", checkout)


MINI = "FROM ubuntu:24.04 AS base\n{line}\nFROM base AS host\n"
FORMS = [
    "ADD scripts/bed/hosts.json /x",
    "COPY --from=base /a /b",
    'COPY ["scripts/bed/hosts.json", "/x"]',
    "COPY <<EOF /x\nhi\nEOF",
    "COPY scripts/bed/*.json /x/",
    "RUN --mount=type=cache,target=/c true",
    "COPY scripts/bed/not-there.json /x",
    "COPY --chown=1:1 scripts/bed/hosts.json /x",
    "COPY $SOURCE /x",
]


def test_the_mini_dockerfile_of_the_next_test_is_read(checkout):
    (checkout / DOCKERFILE).write_text(
        MINI.format(line="COPY scripts/bed/hosts.json /x"), encoding="utf-8"
    )
    assert "file scripts/bed/hosts.json" in ready_images.image_inputs("host", checkout)


@pytest.mark.parametrize("line", FORMS)
def test_a_form_the_reader_does_not_know_is_an_error(checkout, line):
    (checkout / DOCKERFILE).write_text(MINI.format(line=line), encoding="utf-8")
    with pytest.raises(InputsError):
        ready_images.image_inputs("host", checkout)


def test_the_one_mount_the_shipped_dockerfile_uses_is_known(checkout):
    line = "RUN --mount=type=bind,from=firmware,target=/mnt/firmware true"
    (checkout / DOCKERFILE).write_text(MINI.format(line=line), encoding="utf-8")
    assert ready_images.image_inputs("host", checkout)


def test_an_unknown_target_or_part_is_an_error(checkout):
    with pytest.raises(InputsError):
        ready_images.image_inputs("nothing", checkout)
    with pytest.raises(InputsError):
        ready_images.part_tag("nothing", checkout)
    assert issubclass(InputsError, BedError)


@pytest.mark.parametrize("target", [target.name for target in runner_bed.TARGETS])
def test_the_reader_knows_the_shipped_dockerfile(target):
    text = ready_images.image_inputs(target)
    assert text.splitlines()[0] == "bed-image-inputs 1"
    assert f"file {DOCKERFILE.rsplit('/', 1)[0]}/boot.sh" in text or target in ("chaos", "zephyr")
    if target == "zephyr":
        assert "file scripts/bed/zephyr_guests.json " in text


WORKSPACE_CHANGES = [
    ("a recipe file", _append("scripts/bed/guests/zephyr_build.sh")),
    ("the reader of the table", _append("scripts/bed/zephyr_guests.py", "\n# changed\n")),
    (
        "a patch of a version the group uses",
        _append("tests/firmware/zephyr/patches/v3_7-socket-service-stale-revents.patch"),
    ),
    (
        "the group's toolchain",
        lambda r: _edit_table(
            r, lambda t: t["groups"]["arm"].update(toolchain="other-zephyr-eabi")
        ),
    ),
    (
        "a version's tag",
        lambda r: _edit_table(r, lambda t: t["versions"]["v3_7"].update(tag="v3.7.9")),
    ),
    (
        "an SDK's sum",
        lambda r: _edit_table(
            r, lambda t: t["sdks"]["1.0.1"]["linux-x86_64"].update(minimal="0" * 64)
        ),
    ),
    ("the install root", lambda r: _edit_table(r, lambda t: t.update(install_root="/home/other"))),
]


@pytest.mark.parametrize(("what", "edit"), WORKSPACE_CHANGES, ids=[c[0] for c in WORKSPACE_CHANGES])
def test_a_workspaces_key_changes_with_its_inputs(checkout, python3, what, edit):
    before = ready_images.part_tag("workspaces-arm", checkout)
    edit(checkout)
    assert ready_images.part_tag("workspaces-arm", checkout) != before


def test_a_workspaces_key_changes_with_the_python_version_and_the_layout(
    checkout, python3, monkeypatch
):
    before = ready_images.part_tag("workspaces-arm", checkout)
    python3("3.11.9")
    assert ready_images.part_tag("workspaces-arm", checkout) != before
    python3("3.12.3")
    assert ready_images.part_tag("workspaces-arm", checkout) == before
    monkeypatch.setattr(ready_images, "LAYOUT", "2")
    assert ready_images.part_tag("workspaces-arm", checkout) != before


def test_a_workspaces_key_changes_with_the_machine_type_and_the_revision(
    checkout, python3, monkeypatch
):
    before = ready_images.part_tag("workspaces-arm", checkout)
    monkeypatch.setitem(ready_images.REVISIONS, "workspaces-arm", 2)
    assert ready_images.part_tag("workspaces-arm", checkout) != before
    monkeypatch.setitem(ready_images.REVISIONS, "workspaces-arm", 1)
    _machine(monkeypatch)
    assert ready_images.part_tag("workspaces-arm", checkout) != before


GUEST_ONLY = [
    ("a guest's overlay", _append("tests/firmware/zephyr/configs/cov_an385/overlay.conf")),
    ("a module's source", _append("tests/firmware/zephyr/ext_svc/src/ext_svc.c")),
    (
        "a guest's row",
        lambda r: _edit_table(r, lambda t: t["guests"][4].update(address="10.9.9.9")),
    ),
    (
        "a patch of a version the group does not use",
        _append("tests/firmware/zephyr/patches/v2_7-shell-retcode.patch"),
    ),
]


@pytest.mark.parametrize(("what", "edit"), GUEST_ONLY, ids=[c[0] for c in GUEST_ONLY])
def test_a_workspaces_key_ignores_the_guests(checkout, python3, what, edit):
    before = ready_images.part_tag("workspaces-arm", checkout)
    edit(checkout)
    assert ready_images.part_tag("workspaces-arm", checkout) == before


def test_the_key_and_the_recipe_have_one_python(checkout, tmp_path, monkeypatch):
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    shadow = venv / "bin" / "python3"
    shadow.write_text("#!/bin/sh\necho 'Python 2.7.18'\n", encoding="utf-8")
    shadow.chmod(0o755)
    before = ready_images.part_tag("workspaces-arm", checkout)
    # this run's own virtual environment gives way to the one of the test, as `uv run` gives way
    real = os.environ.get("VIRTUAL_ENV")
    kept = [p for p in os.environ["PATH"].split(os.pathsep) if not real or p != f"{real}/bin"]
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    monkeypatch.setenv("PATH", os.pathsep.join([str(venv / "bin"), *kept]))
    monkeypatch.setenv("GH_TOKEN", "secret")
    assert ready_images.part_tag("workspaces-arm", checkout) == before
    environment = ready_images.recipe_environment()
    assert "VIRTUAL_ENV" not in environment
    assert "GH_TOKEN" not in environment
    assert str(venv / "bin") not in environment["PATH"].split(os.pathsep)
    found = shutil.which("python3", path=environment["PATH"])
    assert found is not None
    assert Path(found) != shadow


def test_the_parts_are_the_targets_and_the_products_groups():
    assert ready_images.parts() == [
        "host",
        "busybox",
        "modules",
        "chaos",
        "zephyr",
        "workspaces-arm",
    ]
    assert set(ready_images.REVISIONS) == set(ready_images.parts())
    assert all(
        isinstance(number, int) and number >= 1 for number in ready_images.REVISIONS.values()
    )
    assert ready_images.PACKAGE == "ludachrish3/otto-sh-bed"


def test_a_workspaces_group_that_the_table_does_not_know_is_an_error(checkout, python3):
    with pytest.raises(InputsError):
        ready_images.workspaces_inputs("nothing", checkout)
