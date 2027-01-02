"""The names and keys of the bed's ready-made parts (``scripts/bed/ready_images.py``).

Each test edits a copy of one input in a scratch git checkout and holds the key to change, or
holds it to stay: a key that misses an input serves a stale part, and one that holds more than
the part holds makes parts for nothing.
"""

import base64
import contextlib
import http.server
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

from otto.utils import wait_for
from scripts.bed import ready_images, registry, runner_bed
from scripts.bed.ready_images import InputsError, Trust
from scripts.bed.registry import Package
from scripts.bed.runner_bed import BedError
from tests._fixtures.gitrepo import git_env
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._registry_harness import NAME, FakeRegistry, closed_address, digest_of

# It runs this project's own scripts, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

COPIED = (
    "scripts/bed",
    "scripts/build_busybox_guest_images.py",
    "scripts/kmodcov_guests/recipe.json",
    "scripts/render_chaos_guest_seed.py",
    "tests/_ambient_env.py",
    "tests/_fixtures/busybox.py",
    "tests/_fixtures/busybox_pins.json",
    "tests/_fixtures/guest",
    "tests/_fixtures/kmodcov_guest_pins.json",
    "tests/_fixtures/kmodcov_guests.py",
    "tests/firmware/zephyr",
)
DOCKERFILE = "scripts/bed/image/Dockerfile"
IGNORE = "scripts/bed/image/Dockerfile.dockerignore"
TABLE = "scripts/bed/zephyr_guests.json"
LINK = "scripts/bed/provision/zz-link"


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, env=git_env(root.parent)
    )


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
        env=git_env(tmp_path),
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


@pytest.mark.parametrize("base", ["ubuntu:$TAG", "$BASE", "ubuntu:${TAG}"])
def test_a_from_with_a_variable_is_an_error(checkout, base):
    text = f"FROM {base} AS base\nFROM base AS host\n"
    (checkout / DOCKERFILE).write_text(text, encoding="utf-8")
    with pytest.raises(InputsError, match="variable"):
        ready_images.image_inputs("host", checkout)


@pytest.mark.parametrize("rule", ["!keep.txt", "build/[ab]*", "a\\*b"])
def test_an_ignore_rule_the_reader_does_not_know_is_an_error(checkout, rule):
    _append(IGNORE, f"{rule}\n")(checkout)
    with pytest.raises(InputsError, match="ignore rule"):
        ready_images.image_inputs("host", checkout)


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


def test_a_workspaces_key_changes_with_the_path_of_the_python_it_found(
    checkout, python3, tmp_path, monkeypatch
):
    """A virtual environment links to its interpreter: the same version elsewhere is no match."""
    before = ready_images.part_tag("workspaces-arm", checkout)
    other = tmp_path / "other"
    other.mkdir()
    (other / "python3").write_text("#!/bin/sh\necho 'Python 3.12.3'\n", encoding="utf-8")
    (other / "python3").chmod(0o755)
    monkeypatch.setenv("PATH", f"{other}{os.pathsep}{os.environ['PATH']}")
    assert ready_images.part_tag("workspaces-arm", checkout) != before


def test_a_workspaces_key_changes_with_the_machine_type_and_the_revision(
    checkout, python3, monkeypatch
):
    before = ready_images.part_tag("workspaces-arm", checkout)
    present = ready_images.REVISIONS["workspaces-arm"]
    monkeypatch.setitem(ready_images.REVISIONS, "workspaces-arm", present + 1)
    assert ready_images.part_tag("workspaces-arm", checkout) != before
    monkeypatch.setitem(ready_images.REVISIONS, "workspaces-arm", present)
    assert ready_images.part_tag("workspaces-arm", checkout) == before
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
        "kmodcov",
        "chaos",
        "zephyr",
        "workspaces-arm",
    ]
    assert set(ready_images.REVISIONS) == set(ready_images.parts())
    assert all(
        isinstance(number, int) and number >= 1 for number in ready_images.REVISIONS.values()
    )
    assert ready_images.PACKAGE == "ludachrish3/otto-sh-bed"


def test_every_part_has_a_revision_and_no_revision_is_for_a_part_that_is_not_there():
    assert set(ready_images.REVISIONS) == set(ready_images.parts())


def _broken_table(root: Path) -> None:
    (root / TABLE).write_text("{not json", encoding="utf-8")


def _unbalanced_run(root: Path) -> None:
    text = (root / DOCKERFILE).read_text(encoding="utf-8")
    (root / DOCKERFILE).write_text(text + "\nRUN echo 'never closed\n", encoding="utf-8")


def _not_utf8_name(root: Path) -> None:
    (root / "scripts/bed/provision" / os.fsdecode(b"zz-\xff.sh")).write_text("x\n")
    _git(root, "add", "-A")


def _no_revision(root: Path) -> None:
    del ready_images.REVISIONS["host"]


UNCOMPUTABLE = [
    ("a table that is not JSON", "workspaces-arm", _broken_table),
    ("a RUN line that shlex cannot split", "zephyr", _unbalanced_run),
    ("a tracked name that is not UTF-8", "host", _not_utf8_name),
    ("a part with no revision", "host", _no_revision),
]


@pytest.mark.parametrize(
    ("what", "part", "break_it"), UNCOMPUTABLE, ids=[case[0] for case in UNCOMPUTABLE]
)
def test_a_key_that_cannot_be_computed_is_an_inputs_error_and_nothing_else(
    checkout, python3, monkeypatch, what, part, break_it
):
    monkeypatch.setattr(ready_images, "REVISIONS", dict(ready_images.REVISIONS))
    break_it(checkout)
    with pytest.raises(InputsError):
        ready_images.part_tag(part, checkout)


def test_a_workspaces_group_that_the_table_does_not_know_is_an_error(checkout, python3):
    with pytest.raises(InputsError):
        ready_images.workspaces_inputs("nothing", checkout)


# --- signed by main ------------------------------------------------------------------------

TOKEN = "s3cret-pat-value"
TAG = "workspaces-arm-0123456789abcdef0123456789abcdef"
IMAGE_TAG = "host-0123456789abcdef0123456789abcdef"
NOT_FOUND = (
    1,
    '{"message":"Not Found","documentation_url":"https://docs.github.com/rest","status":"404"}',
    "gh: Not Found (HTTP 404)\n",
)


class GhShell:
    """A shell that answers ``gh attestation verify`` and ``gh api`` as set, and keeps each call."""

    def __init__(self, verify=(0, "", ""), api=(0, '{"attestations":[]}', "")):
        self.verify = verify
        self.api = api
        self.calls: "list[tuple[list[str], dict[str, str] | None, float | None, bytes]]" = []

    def run(self, argv, *, check=True, privileged=False, timeout_s=None, end_all=False, env=None):
        command = list(argv)
        attached = (
            Path(command[3]).read_bytes() if command[:3] == ["gh", "attestation", "verify"] else b""
        )
        self.calls.append((command, None if env is None else dict(env), timeout_s, attached))
        answer = self.verify if command[1] == "attestation" else self.api
        if isinstance(answer, BaseException):
            raise answer
        return subprocess.CompletedProcess(command, answer[0], answer[1], answer[2])

    def commands(self) -> "list[list[str]]":
        return [call[0] for call in self.calls]


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(registry, "ABSENT_LIMIT_S", 0.05)
    monkeypatch.setattr(registry, "ABSENT_POLL_S", 0.01)
    server = FakeRegistry()
    server.start()
    yield server
    server.stop()


def _package(fake) -> Package:
    return Package(NAME, "actor", TOKEN, fake.address)


def _workspaces(fake, tag: str = TAG, key: "str | None" = None) -> str:
    """Serve a workspaces manifest that names *key* (the tag by default); return its digest."""
    annotations = {} if key == "" else {ready_images.KEY_NAME: key or tag}
    text = json.dumps(
        {
            "schemaVersion": 2,
            "config": {"digest": "sha256:" + "0" * 64, "size": 2},
            "layers": [{"digest": "sha256:" + "1" * 64, "size": 1}],
            "annotations": annotations,
        }
    ).encode()
    fake.manifests[digest_of(text)] = text
    return digest_of(text)


def _image(fake, labels: "dict[str, str]") -> str:
    """Serve an image whose config holds *labels*; return the manifest's digest."""
    config = json.dumps({"config": {"Labels": labels}}).encode()
    fake.blobs[digest_of(config)] = config
    text = json.dumps(
        {
            "schemaVersion": 2,
            "config": {"digest": digest_of(config), "size": len(config)},
            "layers": [{"digest": "sha256:" + "1" * 64, "size": 1}],
        }
    ).encode()
    fake.manifests[digest_of(text)] = text
    return digest_of(text)


def _trust(shell, fake, digest, tag=TAG):
    return ready_images.trust(shell, _package(fake), digest, tag)


def test_a_signed_part_of_this_key_is_trusted(fake):
    shell = GhShell()
    digest = _workspaces(fake)
    verdict, reason = _trust(shell, fake, digest)
    assert verdict is Trust.SIGNED
    assert reason
    assert shell.commands()[1:] == []
    (_, env, limit, attached) = shell.calls[0]
    assert env == {"GH_TOKEN": TOKEN}
    assert limit == 60
    assert attached == fake.manifests[digest]


def test_a_signed_image_of_this_key_is_trusted(fake):
    digest = _image(fake, {ready_images.KEY_NAME: IMAGE_TAG})
    assert _trust(GhShell(), fake, digest, IMAGE_TAG)[0] is Trust.SIGNED


def test_the_signer_is_named_in_full(fake):
    shell = GhShell()
    digest = _workspaces(fake)
    _trust(shell, fake, digest)
    argv = shell.commands()[0]
    assert argv[:3] == ["gh", "attestation", "verify"]
    assert argv[4:] == [
        "--repo",
        "ludachrish3/otto-sh",
        "--signer-workflow",
        "ludachrish3/otto-sh/.github/workflows/bed-images.yml",
        "--source-ref",
        "refs/heads/main",
        "--deny-self-hosted-runners",
    ]
    assert argv[argv.index("--signer-workflow") + 1] == ready_images.SIGNER
    assert ready_images.KEY_NAME == "sh.otto.bed.key"


def test_the_token_goes_in_the_environment_alone(fake):
    shell = GhShell(verify=(1, "", "bad"), api=NOT_FOUND)
    _, reason = _trust(shell, fake, _workspaces(fake))
    assert not any(TOKEN in word for command in shell.commands() for word in command)
    assert TOKEN not in reason
    assert all(call[1] == {"GH_TOKEN": TOKEN} for call in shell.calls)


def test_a_package_without_a_token_adds_nothing_to_the_environment(fake):
    shell = GhShell()
    digest = _workspaces(fake)
    ready_images.trust(shell, Package(NAME, "", "", fake.address), digest, TAG)
    assert shell.calls[0][1] is None


EMPTY_LIST = (0, '{"attestations":[]}', "")
REFUSED = (1, "", "no")
# (what happened, gh attestation verify, gh api, the verdict)
UNSIGNED_AND_UNKNOWN = [
    ("status 1 and a 404 of the list", REFUSED, NOT_FOUND, Trust.UNSIGNED),
    ("status 1 and an empty list", REFUSED, EMPTY_LIST, Trust.UNSIGNED),
    (
        "status 1 and a list that holds one",
        REFUSED,
        (0, '{"attestations":[{}]}', ""),
        Trust.UNKNOWN,
    ),
    (
        "status 1 and a list with an error",
        REFUSED,
        (1, "", "gh: Bad Gateway (HTTP 502)"),
        Trust.UNKNOWN,
    ),
    ("status 1 and a list of another shape", REFUSED, (0, "[]", ""), Trust.UNKNOWN),
    ("status 1 and a list that is not JSON", REFUSED, (0, "<html>", ""), Trust.UNKNOWN),
    (
        "status 1 and a refusal of the list",
        REFUSED,
        (1, "", "gh: Forbidden (HTTP 403)"),
        Trust.UNKNOWN,
    ),
    ("status 124", (124, "", "timed out"), EMPTY_LIST, Trust.UNKNOWN),
    (
        "status 1 and a 404 in stderr alone",
        REFUSED,
        (1, "", "gh: Not Found (HTTP 404)\n"),
        Trust.UNKNOWN,
    ),
    (
        "status 1 and a 404 with another message",
        REFUSED,
        (1, '{"message":"Resource not accessible","status":"404"}', "gh: HTTP 404"),
        Trust.UNKNOWN,
    ),
    (
        "status 1 and another status in a Not Found body",
        REFUSED,
        (1, '{"message":"Not Found","status":"403"}', "gh: HTTP 403"),
        Trust.UNKNOWN,
    ),
    (
        "a 404 body after a timeout",
        REFUSED,
        (124, NOT_FOUND[1], NOT_FOUND[2]),
        Trust.UNKNOWN,
    ),
    ("status 1 and a body that is a list", REFUSED, (1, "[]", ""), Trust.UNKNOWN),
    ("gh missing", FileNotFoundError("gh"), EMPTY_LIST, Trust.UNKNOWN),
]


@pytest.mark.parametrize(
    ("verify", "api", "expected"),
    [case[1:] for case in UNSIGNED_AND_UNKNOWN],
    ids=[case[0] for case in UNSIGNED_AND_UNKNOWN],
)
def test_what_main_did_not_sign_is_not_trusted(fake, verify, api, expected):
    shell = GhShell(verify=verify, api=api)
    verdict, reason = _trust(shell, fake, _workspaces(fake))
    assert verdict is expected
    assert verdict is not Trust.SIGNED
    assert reason


def test_the_list_is_not_asked_when_gh_did_not_get_to_answer(fake):
    shell = GhShell(verify=(124, "", "timed out"))
    _trust(shell, fake, _workspaces(fake))
    assert [c[1] for c in shell.commands()] == ["attestation"]
    shell = GhShell(verify=(1, "", "no"), api=NOT_FOUND)
    digest = _workspaces(fake)
    _trust(shell, fake, digest)
    assert shell.commands()[1] == [
        "gh",
        "api",
        f"repos/ludachrish3/otto-sh/attestations/{digest}",
    ]
    assert shell.calls[1][2] == 60


def test_a_manifest_that_cannot_be_read_is_unknown_and_gh_is_not_run(fake):
    shell = GhShell()
    verdict, reason = _trust(shell, fake, digest_of(b"not served"))
    assert verdict is Trust.UNKNOWN
    assert shell.calls == []
    assert TOKEN not in reason


def test_a_part_signed_for_another_key_is_not_trusted_for_workspaces(fake):
    digest = _workspaces(fake, key=TAG.replace("0123", "4567"))
    assert _trust(GhShell(), fake, digest)[0] is Trust.UNSIGNED


def test_a_part_signed_for_another_key_is_not_trusted_for_an_image(fake):
    digest = _image(fake, {ready_images.KEY_NAME: IMAGE_TAG.replace("host", "busybox")})
    verdict, reason = _trust(GhShell(), fake, digest, IMAGE_TAG)
    assert verdict is Trust.UNSIGNED
    assert "busybox" in reason


@pytest.mark.parametrize("labels", [{}, {"other": "x"}])
def test_content_without_a_key_is_not_trusted_an_image(fake, labels):
    assert _trust(GhShell(), fake, _image(fake, labels), IMAGE_TAG)[0] is Trust.UNSIGNED


def test_content_without_a_key_is_not_trusted_workspaces(fake):
    assert _trust(GhShell(), fake, _workspaces(fake, key=""))[0] is Trust.UNSIGNED


def test_gh_taking_its_whole_limit_leaves_the_read_of_the_config_its_own_time(fake, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(ready_images.time, "monotonic", lambda: clock[0])

    class Slow(GhShell):
        def run(self, argv, **kwargs):
            clock[0] += ready_images.VERIFY_LIMIT_S
            return super().run(argv, **kwargs)

    digest = _image(fake, {ready_images.KEY_NAME: IMAGE_TAG})
    verdict, reason = _trust(Slow(), fake, digest, IMAGE_TAG)
    assert verdict is Trust.SIGNED, reason


def test_an_image_config_that_is_not_what_the_manifest_names_is_unknown(fake):
    digest = _image(fake, {ready_images.KEY_NAME: IMAGE_TAG})
    config = json.loads(fake.manifests[digest])["config"]["digest"]
    fake.blobs[config] = b'{"config":{"Labels":{"sh.otto.bed.key":"host-other"}}}'
    verdict, _ = _trust(GhShell(), fake, digest, IMAGE_TAG)
    assert verdict is Trust.UNKNOWN


# --- publishing ----------------------------------------------------------------------------

OWNER, PACKAGE_NAME = NAME.split("/")
METADATA = f"/users/{OWNER}/packages/container/{PACKAGE_NAME}"
RECIPE = "scripts/bed/guests/zephyr_build.sh"
PUBLIC = {
    "GITHUB_REPOSITORY": "ludachrish3/otto-sh",
    "GITHUB_REF": "refs/heads/main",
}
ANSWER_ONE_TAG = "host-0123456789abcdef0123456789abcdef"


def _single(extra: "dict | None" = None) -> bytes:
    """A manifest of one single-platform image (or what *extra* makes of it)."""
    document = {
        "schemaVersion": 2,
        "config": {"digest": "sha256:" + "0" * 64, "size": 2},
        "layers": [{"digest": "sha256:" + "1" * 64, "size": 1}],
        **(extra or {}),
    }
    return json.dumps(document, sort_keys=True).encode()


@pytest.fixture
def private(fake, monkeypatch):
    """A private package of one tag, whose metadata says so; return the environment of a run."""
    fake.private = True
    fake.manifests[ANSWER_ONE_TAG] = _single()
    fake.pages = [[ANSWER_ONE_TAG]]
    fake.answers[("GET", METADATA)] = (200, b'{"visibility":"private"}')
    monkeypatch.setattr(ready_images, "PACKAGE", NAME)
    return {**PUBLIC, "GITHUB_API_URL": fake.address, "GITHUB_ACTOR": "actor"}


def test_a_private_package_whose_tag_the_token_reads_and_no_login_does_not_is_ready(fake, private):
    assert ready_images.refusal(private, _package(fake)) == ""
    anonymous = [s for s in fake.seen if s.headers.get("authorization") is None]
    assert any("/manifests/" in s.path for s in fake.seen)
    assert all(not s.path.startswith("/v2/") or s.method == "GET" for s in fake.seen)
    assert anonymous, "a read without a login was made"


@pytest.mark.parametrize(
    "environ",
    [
        {**PUBLIC, "GITHUB_REF": "refs/heads/feature"},
        {**PUBLIC, "GITHUB_REF": "refs/tags/v1.0"},
        {**PUBLIC, "GITHUB_REF": "refs/pull/7/merge"},
        {**PUBLIC, "GITHUB_REPOSITORY": "someone/otto-sh"},
        {**PUBLIC, "GITHUB_REPOSITORY": "ludachrish3/otto-sh-fork"},
        {"GITHUB_REF": "refs/heads/main"},
        {"GITHUB_REPOSITORY": "ludachrish3/otto-sh"},
        {},
    ],
    ids=["branch", "tag", "pull", "other owner", "other name", "no project", "no ref", "nothing"],
)
def test_only_main_of_this_project_publishes(fake, private, environ):
    assert ready_images.refusal({**environ, "GITHUB_API_URL": fake.address}, _package(fake))
    assert fake.seen == [], "the project and the ref are judged before anything is asked"


def test_a_run_with_no_token_does_not_publish(fake, private):
    assert "token" in ready_images.refusal(private, Package(NAME, "actor", "", fake.address))


def _metadata(status: int, body: bytes):
    return lambda fake: fake.answers.update({("GET", METADATA): (status, body)})


def _make_public(fake) -> None:
    fake.private = False


def _no_tag(fake) -> None:
    fake.pages = []


def _tag_not_served(fake) -> None:
    fake.manifests.pop(ANSWER_ONE_TAG)


def _anonymous(status: int):
    def change(fake) -> None:
        fake.anonymous_status = status

    return change


def _token_is_limited(fake) -> None:
    fake.answers[("GET", f"/v2/{NAME}/manifests/")] = (429, b"")


REFUSED_PACKAGES = [
    ("metadata 404", _metadata(404, b'{"message":"Not Found"}')),
    ("metadata 403", _metadata(403, b"{}")),
    ("metadata public", _metadata(200, b'{"visibility":"public"}')),
    ("metadata internal", _metadata(200, b'{"visibility":"internal"}')),
    ("metadata no visibility", _metadata(200, b"{}")),
    ("metadata not json", _metadata(200, b"<html>")),
    ("metadata not an object", _metadata(200, b"[]")),
    ("no tag at all", _no_tag),
    ("tag not served to the token", _tag_not_served),
    ("token limited to 429", _token_is_limited),
    ("read without a login answered 200", _make_public),
    ("read without a login answered 404", _anonymous(404)),
    ("read without a login answered 429", _anonymous(429)),
    ("read without a login answered 500", _anonymous(500)),
    ("read without a login not answered", _anonymous(0)),
]


@pytest.mark.parametrize(
    "change", [case[1] for case in REFUSED_PACKAGES], ids=[case[0] for case in REFUSED_PACKAGES]
)
def test_a_missing_or_public_package_gets_no_push(fake, private, change, capsys):
    change(fake)
    shell = PublishShell(fake, Path("/nonexistent"))
    assert ready_images.refusal(private, _package(fake))
    status = _main(fake, ["publish", "host"], shell=shell, environ={**private, "GH_TOKEN": TOKEN})
    assert status == 1
    assert shell.calls == []
    assert not [s for s in fake.seen if s.method in ("PUT", "POST")]
    lines = capsys.readouterr().err.strip().splitlines()
    assert len(lines) == 1
    if change is _token_is_limited:  # it fails the look at the tag, before the package is judged
        assert re.fullmatch(
            r"ready_images: host: whether host-\w+ is published cannot be told: .* 429", lines[0]
        )
    else:
        assert lines[0].startswith("ready_images: not publishing host: ")
    assert TOKEN not in lines[0]


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_any_other_answer_than_404_is_judged_at_once(fake, private, status):
    fake.answers[("GET", METADATA)] = (status, b"{}")
    assert str(status) in ready_images.refusal(private, _package(fake))
    assert len([s for s in fake.seen if s.path.startswith(METADATA)]) == 1


@pytest.mark.parametrize("step", ["token", "read"])
@pytest.mark.parametrize("status", [401, 403])
def test_a_refusal_without_a_login_of_401_or_403_is_what_private_means(fake, private, status, step):
    fake.anonymous_status, fake.refuses_at = status, step
    assert ready_images.refusal(private, _package(fake)) == ""


def test_an_address_that_does_not_answer_is_a_refusal(private):
    from tests.unit.scripts._registry_harness import closed_address

    assert ready_images.refusal(private, Package(NAME, "actor", TOKEN, closed_address()))


@dataclass
class Call:
    argv: "list[str]"
    kind: str
    privileged: bool
    env: "dict[str, str] | None"
    environment: "dict[str, str] | None"
    writes: int
    """How many writes to the registry had been made when the command started."""


class PublishShell:
    """A shell that records every command and answers what a runner would.

    ``tar`` runs for real, on the files a stand-in for the recipe made; ``gh`` answers as set;
    the rest answers with what the command prints.
    """

    def __init__(self, fake, home: Path, *, pushed: str = "", verify=(0, "", ""), api=EMPTY_LIST):
        self.fake, self.home, self.pushed = fake, home, pushed
        self.verify, self.api = verify, api
        self.calls: "list[Call]" = []
        self.failing: "set[str]" = set()
        self.after: "dict[str, object]" = {}
        """Callbacks by the first word of a command, run after it: a moment that passes."""
        self.docker_config: "dict[str, object]" = {}

    def _record(self, argv, kind, privileged, env, environment) -> "list[str]":
        command = list(argv)
        writes = len([s for s in self.fake.seen if s.method in ("PUT", "POST")])
        self.calls.append(Call(command, kind, privileged, env, environment, writes))
        return command

    def run(self, argv, *, check=True, privileged=False, timeout_s=None, end_all=False, env=None):
        command = self._record(argv, "run", privileged, None if env is None else dict(env), None)
        text = ""
        if command[:2] == ["gh", "attestation"]:
            answer = self.verify
        elif command[:2] == ["gh", "api"]:
            answer = self.api
        elif command[0] == "tar":
            if "tar" in self.after:
                self.after["tar"]()  # type: ignore[operator]
            return subprocess.run(
                command,
                capture_output=True,
                text=True,
                check=True,
                env={**os.environ, **(env or {})},
            )
        else:
            answer = (0, self._says(command), "")
        if isinstance(answer, BaseException):
            raise answer
        return subprocess.CompletedProcess(command, answer[0], text or answer[1], answer[2])

    def _says(self, command: "list[str]") -> str:
        if command[:2] == ["docker", "run"]:
            return "bash\t5.2.21-2\nlibc6\t2.39-0\n"
        if "--config" in command and command[-2:-1] != []:
            config = Path(command[command.index("--config") + 1]) / "config.json"
            self.docker_config = {
                "text": config.read_text(encoding="utf-8"),
                "mode": config.stat().st_mode & 0o777,
            }
            return f"{command[-1].rsplit(':', 1)[1]}: digest: {self.pushed} size: 1234\n"
        if command[:2] == ["bash", "-c"]:
            return f"zephyr {Path(command[4]).name}-sha\nhal_x 0123abc\n"
        if command[0].endswith("/bin/pip"):
            return f"pkg=={Path(command[0]).parents[1].name}\n"
        return ""

    def stream(self, argv, *, privileged=False, log=None, environment=None):
        command = self._record(
            argv, "stream", privileged, None, None if environment is None else dict(environment)
        )
        if command[:3] == ["bash", RECIPE, "workspaces"]:
            self._make_home()
        if command[:2] == ["docker", "build"] and "build" in self.after:
            self.after["build"]()  # type: ignore[operator]
        return 1 if command[2] in self.failing else 0

    def _make_home(self) -> None:
        table = json.loads((self.checkout / TABLE).read_text(encoding="utf-8"))
        for name in ready_images.archive_names(table, "arm"):
            if name != ready_images.PARTS_FILE:
                (self.home / name).mkdir(parents=True)
                (self.home / name / "file").write_text(name, encoding="utf-8")
        for name in (".gitconfig", ".config/pip/pip.conf", ".zephyr-build.lock", "notes.txt"):
            (self.home / name).parent.mkdir(parents=True, exist_ok=True)
            (self.home / name).write_text("not for the archive", encoding="utf-8")

    def commands(self) -> "list[list[str]]":
        return [call.argv for call in self.calls]


@pytest.fixture
def publishing(checkout, python3, fake, private, tmp_path):
    """A checkout whose install root is a scratch directory, and a shell that plays the runner."""
    home = tmp_path / "home"
    home.mkdir()
    _edit_table(checkout, lambda t: t.update(install_root=str(home)))
    shell = PublishShell(fake, home)
    shell.checkout = checkout
    shell.environ = private
    return shell


def _publish(shell, fake, part, checkout):
    return ready_images.publish(shell, _package(fake), part, checkout, environ=shell.environ)


def _main(fake, *args, **kwargs):
    return ready_images.main(*args, address=fake.address, **kwargs)


def _pushes(shell, fake, checkout, part: str) -> str:
    """Make the next ``docker push`` of *part* give the digest of an image labelled for it."""
    shell.pushed = _image(fake, {ready_images.KEY_NAME: ready_images.part_tag(part, checkout)})
    return shell.pushed


def _sign_as_main(fake, tag: str) -> str:
    """Serve *tag* as a workspaces manifest that names it; return the digest."""
    digest = _workspaces(fake, tag)
    fake.manifests[tag] = fake.manifests[digest]
    return digest


def test_a_published_part_is_not_made_again(publishing, fake, checkout):
    tag = ready_images.part_tag("workspaces-arm", checkout)
    _sign_as_main(fake, tag)
    assert _publish(publishing, fake, "workspaces-arm", checkout) == ""
    assert [c[1] for c in publishing.commands()] == ["attestation"]
    assert not [s for s in fake.seen if s.method in ("PUT", "POST")]
    host = ready_images.part_tag("host", checkout)
    fake.manifests[host] = fake.manifests[_image(fake, {ready_images.KEY_NAME: host})]
    assert _publish(publishing, fake, "host", checkout) == ""
    assert not [c for c in publishing.commands() if c[0] in ("docker", "tar")]
    assert not [s for s in fake.seen if s.method in ("PUT", "POST")]


def test_a_published_part_is_not_refused_for_a_404_of_the_metadata(
    publishing, fake, checkout, private, capsys
):
    _sign_as_main(fake, ready_images.part_tag("workspaces-arm", checkout))
    fake.answers[("GET", METADATA)] = (404, b'{"message":"Not Found"}')
    status = _main(
        fake,
        ["publish", "workspaces-arm"],
        shell=publishing,
        environ={**private, "GH_TOKEN": TOKEN},
        root=checkout,
    )
    assert status == 0
    assert "published already" in capsys.readouterr().out
    assert not [s for s in fake.seen if s.method in ("PUT", "POST")]


def test_a_published_part_the_first_look_missed_is_not_made_again(
    publishing, fake, checkout, monkeypatch
):
    _sign_as_main(fake, ready_images.part_tag("workspaces-arm", checkout))
    looks: "list[str]" = []
    original = Package.digest_of

    def digest_of_after_one_404(self, tag, deadline):
        looks.append(tag)
        return None if len(looks) == 1 else original(self, tag, deadline)

    monkeypatch.setattr(Package, "digest_of", digest_of_after_one_404)
    assert _publish(publishing, fake, "workspaces-arm", checkout) == ""
    assert len(looks) == 2
    assert [c[1] for c in publishing.commands()] == ["attestation"]
    assert not [s for s in fake.seen if s.method in ("PUT", "POST")]


def test_a_run_that_may_not_publish_asks_nothing(publishing, fake, checkout, private, capsys):
    status = _main(
        fake,
        ["publish", "workspaces-arm"],
        shell=publishing,
        environ={**private, "GITHUB_REF": "refs/heads/feature", "GH_TOKEN": TOKEN},
        root=checkout,
    )
    assert status == 1
    assert "not publishing workspaces-arm: this is not a run of" in capsys.readouterr().err
    assert fake.seen == []
    assert publishing.calls == []


def test_a_digest_the_registry_named_and_then_does_not_know_is_asked_again(
    publishing, fake, checkout, monkeypatch
):
    monkeypatch.setattr(registry, "ABSENT_LIMIT_S", 5)
    digest = _sign_as_main(fake, ready_images.part_tag("workspaces-arm", checkout))
    fake.wrong_404s["GET", f"/v2/{NAME}/manifests/{digest}"] = 2
    assert _publish(publishing, fake, "workspaces-arm", checkout) == ""
    assert not [s for s in fake.seen if s.method in ("PUT", "POST")]


@pytest.mark.parametrize(
    "unsigned",
    [(1, "", "no")],
    ids=["gh refused and the list says none"],
)
def test_an_unsigned_part_is_made_again_under_its_tag(publishing, fake, checkout, unsigned):
    tag = ready_images.part_tag("workspaces-arm", checkout)
    before = _sign_as_main(fake, tag)
    publishing.verify, publishing.api = unsigned, NOT_FOUND
    after = _publish(publishing, fake, "workspaces-arm", checkout)
    assert after
    assert after != before
    assert after == digest_of(fake.manifests[tag])
    assert any(c[0] == "tar" for c in publishing.commands())


def test_a_part_signed_for_another_tag_is_made_again(publishing, fake, checkout):
    tag = ready_images.part_tag("workspaces-arm", checkout)
    digest = _workspaces(fake, tag, key=TAG)
    fake.manifests[tag] = fake.manifests[digest]
    assert _publish(publishing, fake, "workspaces-arm", checkout)
    assert json.loads(fake.manifests[tag])["annotations"] == {ready_images.KEY_NAME: tag}


@pytest.mark.parametrize(
    "verify",
    [(124, "", "timed out"), FileNotFoundError("gh")],
    ids=["gh timed out", "gh missing"],
)
def test_a_part_whose_signature_cannot_be_checked_is_left_and_red(
    publishing, fake, checkout, verify, capsys, private
):
    tag = ready_images.part_tag("workspaces-arm", checkout)
    _sign_as_main(fake, tag)
    publishing.verify = verify
    with pytest.raises(BedError, match="left as it is"):
        _publish(publishing, fake, "workspaces-arm", checkout)
    assert not [s for s in fake.seen if s.method in ("PUT", "POST")]
    assert not [c for c in publishing.commands() if c[0] in ("tar", "docker")]
    status = _main(
        fake,
        ["publish", "workspaces-arm"],
        shell=publishing,
        environ={**private, "GH_TOKEN": TOKEN},
        root=checkout,
    )
    assert status == 1
    err = capsys.readouterr().err.strip().splitlines()
    assert len(err) == 1
    assert "workspaces-arm" in err[0]


def test_the_digest_to_sign_is_the_uploads_own_for_an_archive(
    publishing, fake, checkout, private, tmp_path
):
    output = tmp_path / "github_output"
    status = _main(
        fake,
        ["publish", "workspaces-arm"],
        shell=publishing,
        environ={**private, "GH_TOKEN": TOKEN, "GITHUB_OUTPUT": str(output)},
        root=checkout,
    )
    assert status == 0
    tag = ready_images.part_tag("workspaces-arm", checkout)
    served = fake.manifests[tag]
    assert output.read_text(encoding="utf-8") == f"digest={digest_of(served)}\n"
    manifest_puts = [
        i for i, s in enumerate(fake.seen) if "/manifests/" in s.path and s.method == "PUT"
    ]
    after = fake.seen[manifest_puts[0] + 1 :]
    assert not [s for s in after if "/manifests/" in s.path], "no lookup of the tag after the push"
    assert fake.seen[manifest_puts[0]].body == served


def test_the_digest_to_sign_is_the_uploads_own_for_an_image(
    publishing, fake, checkout, private, tmp_path
):
    digest = _pushes(publishing, fake, checkout, "host")
    output = tmp_path / "github_output"
    status = _main(
        fake,
        ["publish", "host"],
        shell=publishing,
        environ={**private, "GH_TOKEN": TOKEN, "GITHUB_OUTPUT": str(output)},
        root=checkout,
    )
    assert status == 0
    assert output.read_text(encoding="utf-8") == f"digest={digest}\n"
    tag = ready_images.part_tag("host", checkout)
    asked = [
        s.path for s in fake.seen if "/manifests/" in s.path and not s.path.endswith(ANSWER_ONE_TAG)
    ]
    looks = [p for p in asked if p.endswith(f"/manifests/{tag}")]
    assert looks == asked[:2], "looked up before and after the package was checked, never later"
    assert len(looks) == 2


def test_a_part_that_was_there_writes_no_output(publishing, fake, checkout, private, tmp_path):
    _sign_as_main(fake, ready_images.part_tag("workspaces-arm", checkout))
    output = tmp_path / "github_output"
    assert (
        _main(
            fake,
            ["publish", "workspaces-arm"],
            shell=publishing,
            environ={**private, "GH_TOKEN": TOKEN, "GITHUB_OUTPUT": str(output)},
            root=checkout,
        )
        == 0
    )
    assert not output.exists()


def test_the_whole_order_of_a_run_for_the_workspaces(publishing, fake, checkout, private):
    status = _main(
        fake,
        ["publish", "workspaces-arm"],
        shell=publishing,
        environ={**private, "GH_TOKEN": TOKEN},
        root=checkout,
    )
    assert status == 0
    commands = publishing.commands()
    install = json.loads((checkout / TABLE).read_text(encoding="utf-8"))["install_root"]
    assert commands[0] == ["bash", RECIPE, "packages"]
    assert publishing.calls[0].privileged
    assert commands[1] == [
        "install", "-d", "-o", str(os.getuid()), "-g", str(os.getgid()), install,
    ]  # fmt: skip
    assert publishing.calls[1].privileged
    assert commands[2] == ["bash", RECIPE, "workspaces", "arm"]
    assert not publishing.calls[2].privileged
    kinds = [c[0] for c in commands]
    assert kinds.index("tar") > 2
    assert kinds[-1] == "tar"
    tar = publishing.calls[-1]
    assert tar.writes == 0, "the archive is whole before the first byte is pushed"
    assert tar.env == {"ZSTD_CLEVEL": "3", "ZSTD_NBTHREADS": "0"}
    assert "--zstd" in tar.argv
    assert [s.method for s in fake.seen if s.method in ("PUT", "POST")][-1] == "PUT"


def test_the_recipe_runs_in_the_recipes_environment_and_nothing_else_does(
    publishing, fake, checkout, private, monkeypatch
):
    monkeypatch.setenv("GH_TOKEN", TOKEN)
    monkeypatch.setenv("VIRTUAL_ENV", "/somewhere/venv")
    ready_images.install_packages(publishing)
    ready_images.make_workspaces(publishing, "arm", checkout)
    streamed = [c for c in publishing.calls if c.kind == "stream"]
    assert [c.argv[2] for c in streamed] == ["packages", "workspaces"]
    assert streamed[0].environment is None
    assert streamed[1].environment == ready_images.recipe_environment()
    assert "GH_TOKEN" not in streamed[1].environment
    assert "VIRTUAL_ENV" not in streamed[1].environment


def test_a_failed_step_ends_the_run_with_one_line_and_pushes_nothing(
    publishing, fake, checkout, private, capsys
):
    publishing.failing = {"workspaces"}
    status = _main(
        fake,
        ["publish", "workspaces-arm"],
        shell=publishing,
        environ={**private, "GH_TOKEN": TOKEN},
        root=checkout,
    )
    assert status == 1
    err = capsys.readouterr().err.strip().splitlines()
    assert len(err) == 1
    assert "workspaces arm" in err[0]
    assert not [s for s in fake.seen if s.method in ("PUT", "POST")]
    assert not [c for c in publishing.commands() if c[0] == "tar"]


def test_the_archive_holds_the_listed_names_only(publishing, fake, checkout, tmp_path):
    _publish(publishing, fake, "workspaces-arm", checkout)
    tag = ready_images.part_tag("workspaces-arm", checkout)
    layer = json.loads(fake.manifests[tag])["layers"][0]["digest"]
    archive = tmp_path / "pushed.tar.zst"
    archive.write_bytes(fake.blobs[layer])
    listed = subprocess.run(
        ["tar", "--zstd", "-tf", str(archive)], capture_output=True, text=True, check=True
    ).stdout.split()
    top = {name.split("/")[0] for name in listed}
    table = json.loads((checkout / TABLE).read_text(encoding="utf-8"))
    assert top == set(ready_images.archive_names(table, "arm"))
    assert top.isdisjoint({".gitconfig", ".config", ".zephyr-build.lock", "notes.txt"})
    assert (publishing.home / ".gitconfig").exists(), "the home had them"


def test_the_list_of_parts_names_commits_and_packages(publishing, fake, checkout):
    _publish(publishing, fake, "workspaces-arm", checkout)
    table = json.loads((checkout / TABLE).read_text(encoding="utf-8"))
    versions = ready_images.zephyr_guests.versions_of(table, ["arm"])
    assert len(versions) >= 2
    text = (publishing.home / ready_images.PARTS_FILE).read_text(encoding="utf-8")
    for version in versions:
        assert f"# west projects of zephyrproject-{version}" in text
        assert f"zephyr zephyrproject-{version}-sha" in text
        assert f"# pip freeze of zephyr-venv-{version}" in text
        assert f"pkg==zephyr-venv-{version}" in text
    asked = [c for c in publishing.commands() if c[:2] == ["bash", "-c"]]
    assert [Path(c[5]).parents[1].name for c in asked] == [f"zephyr-venv-{v}" for v in versions]
    assert all(c[-1] == "{name} {sha}" for c in asked)
    assert any(c[0].endswith("/bin/pip") and c[1] == "freeze" for c in publishing.commands())


def test_the_names_of_the_archive_are_the_versions_sdks_and_the_two_files():
    table = json.loads((CHECKOUT_ROOT / TABLE).read_text(encoding="utf-8"))
    versions = ready_images.zephyr_guests.versions_of(table, ["arm"])
    sdks = sorted({table["versions"][v]["sdk"] for v in versions})
    assert ready_images.archive_names(table, "arm") == [
        *(f"zephyrproject-{v}" for v in versions),
        *(f"zephyr-venv-{v}" for v in versions),
        *(f"zephyr-sdk-{s}" for s in sdks),
        ".cmake",
        ".otto-ready-parts.txt",
    ]


def test_a_name_that_is_missing_is_an_error_and_so_is_a_group_that_is_not_there(tmp_path):
    table = json.loads((CHECKOUT_ROOT / TABLE).read_text(encoding="utf-8"))
    with pytest.raises(InputsError, match=r"zephyr-venv-"):
        ready_images.archive_names(table, "arm", tmp_path)
    with pytest.raises(InputsError):
        ready_images.archive_names(table, "nothing")


IMAGE_PARTS = [target.name for target in runner_bed.TARGETS]


@pytest.mark.parametrize("part", IMAGE_PARTS)
def test_an_image_is_made_labelled_and_pushed_with_its_own_login(
    publishing, fake, checkout, part, capsys
):
    digest = _pushes(publishing, fake, checkout, part)
    assert _publish(publishing, fake, part, checkout) == digest
    tag = ready_images.part_tag(part, checkout)
    target = next(t for t in runner_bed.TARGETS if t.name == part)
    commands = publishing.commands()
    [build] = [c for c in commands if c[:2] == ["docker", "build"]]
    assert build[build.index("--label") + 1] == f"sh.otto.bed.key={tag}"
    assert ("--build-context" in build) == target.firmware
    local = runner_bed.image_tag(target)
    assert ["docker", "run", "--rm", local, "dpkg-query", "-W"] in commands
    printed = capsys.readouterr().out
    assert "libc6\t2.39-0" in printed, "the run prints the packages of the image"
    [push] = [c for c in commands if "push" in c]
    remote = f"127.0.0.1:{fake.server.server_address[1]}/{NAME}:{tag}"
    assert push[:2] == ["docker", "--config"]
    assert push[3:] == ["push", remote]
    assert ["docker", "tag", local, remote] in commands
    assert not [c for c in commands if "login" in c]
    assert not any(TOKEN in word for c in commands for word in c)
    assert publishing.docker_config["mode"] == 0o600
    [(_, entry)] = json.loads(str(publishing.docker_config["text"]))["auths"].items()
    assert base64.b64decode(entry["auth"]).decode() == f"actor:{TOKEN}"


def test_a_login_is_in_the_temporary_configuration_and_nowhere_else(
    publishing, fake, checkout, tmp_path, monkeypatch
):
    monkeypatch.setenv("HOME", str(tmp_path / "homedir"))
    _pushes(publishing, fake, checkout, "host")
    _publish(publishing, fake, "host", checkout)
    login = json.loads(str(publishing.docker_config["text"]))["auths"]
    [(host, entry)] = login.items()
    assert host == f"127.0.0.1:{fake.server.server_address[1]}"
    assert base64.b64decode(entry["auth"]).decode() == f"actor:{TOKEN}"
    assert not (tmp_path / "homedir").exists()


def test_the_zephyr_image_is_built_from_the_host_tools_of_this_run(publishing, fake, checkout):
    _pushes(publishing, fake, checkout, "zephyr")
    _publish(publishing, fake, "zephyr", checkout)
    commands = publishing.commands()
    [tools] = [c for c in commands if c[:3] == ["bash", RECIPE, "hosttools"]]
    assert tools[3] == "x86"
    [build] = [c for c in commands if c[:2] == ["docker", "build"]]
    assert build[build.index("--build-context") + 1] == f"firmware={tools[4]}"
    assert commands.index(tools) < commands.index(build)


@pytest.mark.parametrize("part", [p for p in IMAGE_PARTS if p != "zephyr"])
def test_the_other_images_have_no_firmware(publishing, fake, checkout, part):
    _pushes(publishing, fake, checkout, part)
    _publish(publishing, fake, part, checkout)
    assert not [c for c in publishing.commands() if "hosttools" in c]
    [build] = [c for c in publishing.commands() if c[:2] == ["docker", "build"]]
    assert "--build-context" not in build


def test_an_image_is_pushed_without_attestations(publishing, fake, checkout):
    _pushes(publishing, fake, checkout, "host")
    _publish(publishing, fake, "host", checkout)
    [build] = [c for c in publishing.calls if c.argv[:2] == ["docker", "build"]]
    assert build.environment is not None
    assert build.environment["BUILDX_NO_DEFAULT_ATTESTATIONS"] == "1"


LABELLED = "a config that carries the right label"


@pytest.mark.parametrize(
    "served",
    [
        {"manifests": [{"digest": "sha256:" + "2" * 64}]},
        {"config": None},
        {"config": LABELLED, "layers": [], "manifests": []},
        {"config": LABELLED},
        {"config": LABELLED, "layers": None},
    ],
    ids=["an index", "no config", "an index with a config", "no layers", "layers not a list"],
)
def test_a_push_that_made_an_index_is_refused_and_signed_by_nobody(
    publishing, fake, checkout, served, private, capsys
):
    if served.get("config") is LABELLED:
        tag = ready_images.part_tag("host", checkout)
        blob = json.dumps({"config": {"Labels": {ready_images.KEY_NAME: tag}}}).encode()
        fake.blobs[digest_of(blob)] = blob
        served = {**served, "config": {"digest": digest_of(blob), "size": len(blob)}}
    pushed = json.dumps({"schemaVersion": 2, **served}).encode()
    fake.manifests[digest_of(pushed)] = pushed
    publishing.pushed = digest_of(pushed)
    status = _main(
        fake,
        ["publish", "host"],
        shell=publishing,
        environ={**private, "GH_TOKEN": TOKEN},
        root=checkout,
    )
    assert status == 1
    assert "not shaped" in capsys.readouterr().err


def test_a_push_that_says_no_digest_is_an_error(publishing, fake, checkout):
    publishing.pushed = "not a digest"
    with pytest.raises(BedError, match="digest"):
        _publish(publishing, fake, "host", checkout)


def test_the_token_leaves_the_environment_at_the_start_and_no_command_gets_it(
    publishing, fake, checkout, private
):
    environ = {**private, "GH_TOKEN": TOKEN}
    _main(fake, ["publish", "workspaces-arm"], shell=publishing, environ=environ, root=checkout)
    assert "GH_TOKEN" not in environ
    for call in publishing.calls:
        assert TOKEN not in str(call.env) + str(call.environment) + str(call.argv)


def test_an_unknown_part_is_one_line_and_status_1(fake, private, capsys):
    status = _main(fake, ["publish", "nothing"], environ=dict(private))
    assert status == 1
    assert len(capsys.readouterr().err.strip().splitlines()) == 1


def _goes_public(fake):
    def change() -> None:
        fake.private = False

    return change


def test_the_privacy_is_asked_again_after_the_build_and_nothing_is_pushed_if_it_is_gone(
    publishing, fake, checkout, private, capsys
):
    _pushes(publishing, fake, checkout, "host")
    publishing.after["build"] = _goes_public(fake)
    status = _main(
        fake,
        ["publish", "host"],
        shell=publishing,
        environ={**private, "GH_TOKEN": TOKEN},
        root=checkout,
    )
    assert status == 1
    assert not [c for c in publishing.commands() if "push" in c]
    err = capsys.readouterr().err.strip().splitlines()
    assert len(err) == 1
    assert "not pushing host-" in err[0]


def test_the_privacy_is_asked_again_after_the_archive_and_nothing_is_uploaded_if_it_is_gone(
    publishing, fake, checkout, private, capsys
):
    publishing.after["tar"] = _goes_public(fake)
    status = _main(
        fake,
        ["publish", "workspaces-arm"],
        shell=publishing,
        environ={**private, "GH_TOKEN": TOKEN},
        root=checkout,
    )
    assert status == 1
    assert not [s for s in fake.seen if s.method in ("PUT", "POST")]
    assert "not pushing workspaces-arm-" in capsys.readouterr().err


def test_the_check_before_the_push_is_the_check_of_the_start(
    publishing, fake, checkout, private, monkeypatch
):
    asked: "list[str]" = []
    original = ready_images.refusal

    def spy(environ, package):
        asked.append("asked")
        return original(environ, package)

    monkeypatch.setattr(ready_images, "refusal", spy)
    _pushes(publishing, fake, checkout, "host")
    assert (
        _main(
            fake,
            ["publish", "host"],
            shell=publishing,
            environ={**private, "GH_TOKEN": TOKEN},
            root=checkout,
        )
        == 0
    )
    assert asked == ["asked", "asked"]


def test_an_image_pushed_for_another_tag_is_refused_before_its_digest_is_written(
    publishing, fake, checkout, private, tmp_path, capsys
):
    other = ready_images.part_tag("host", checkout).replace("host", "chaos")
    publishing.pushed = _image(fake, {ready_images.KEY_NAME: other})
    output = tmp_path / "out"
    status = _main(
        fake,
        ["publish", "host"],
        shell=publishing,
        environ={**private, "GH_TOKEN": TOKEN, "GITHUB_OUTPUT": str(output)},
        root=checkout,
    )
    assert status == 1
    assert not output.exists()
    assert "names" in capsys.readouterr().err


def test_a_push_with_no_label_is_refused_before_its_digest_is_written(
    publishing, fake, checkout, private, tmp_path
):
    publishing.pushed = _image(fake, {})
    output = tmp_path / "out"
    assert (
        _main(
            fake,
            ["publish", "host"],
            shell=publishing,
            environ={**private, "GH_TOKEN": TOKEN, "GITHUB_OUTPUT": str(output)},
            root=checkout,
        )
        == 1
    )
    assert not output.exists()


OF_THE_JOB = {
    "GH_TOKEN",
    "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
    "ACTIONS_ID_TOKEN_REQUEST_URL",
    "ACTIONS_RUNTIME_TOKEN",
    "GITHUB_ENV",
    "GITHUB_PATH",
    "GITHUB_STATE",
    "GITHUB_OUTPUT",
}
"""What no build may see, written out: a list read from the code would shrink with it."""


def test_a_child_of_the_publishing_run_has_none_of_the_jobs_credentials(
    publishing, fake, checkout, private, monkeypatch, tmp_path
):
    """A real child process, started through RealShell, reads its own environment."""
    for name in OF_THE_JOB:
        monkeypatch.setenv(name, f"secret-{name}")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))
    for name, value in private.items():
        monkeypatch.setenv(name, value)
    seen: "list[str]" = []

    def made(shell, package, part, root, *, environ):
        done = runner_bed.RealShell(sudo=()).run(["env"])
        seen.append(done.stdout)
        assert package.token == "secret-GH_TOKEN"
        return "sha256:" + "a" * 64

    monkeypatch.setattr(ready_images, "publish", made)
    monkeypatch.setattr(ready_images, "refusal", lambda environ, package: "")
    assert ready_images.main(["publish", "host"]) == 0
    [child] = seen
    names = {line.split("=", 1)[0] for line in child.splitlines()}
    assert names.isdisjoint(OF_THE_JOB)
    assert "GITHUB_REPOSITORY" in names, "the rest of the environment is left alone"
    assert (tmp_path / "out").read_text(encoding="utf-8") == "digest=sha256:" + "a" * 64 + "\n"


def test_the_recipes_environment_has_none_of_them_either(monkeypatch):
    for name in OF_THE_JOB:
        monkeypatch.setenv(name, "x")
    assert set(ready_images.recipe_environment()).isdisjoint(OF_THE_JOB)


# -- fetching the workspaces in a lane ----------------------------------------------------------

SUMMARY = "GITHUB_STEP_SUMMARY"


def _archive(tmp_path: Path, names: "list[str]", name: str = "archive.tar.zst") -> bytes:
    """Return a ``tar --zstd`` archive whose top names are *names* (the parts file is a file)."""
    source = tmp_path / f"{name}.source"
    source.mkdir()
    for entry in names:
        if entry == ready_images.PARTS_FILE:
            (source / entry).write_text("# parts\n", encoding="utf-8")
        else:
            (source / entry).mkdir(parents=True)
            (source / entry / "file").write_text(entry, encoding="utf-8")
    target = tmp_path / name
    subprocess.run(
        ["tar", "--zstd", "-cf", str(target), "-C", str(source), *names],
        check=True,
        capture_output=True,
    )
    return target.read_bytes()


def _serve_archive(fake, tag: str, body: bytes, *, size: "int | None" = None, as_digest=None):
    """Serve *tag* as a workspaces manifest of the one layer *body*; return the layer's digest."""
    digest = as_digest or digest_of(body)
    text = json.dumps(
        {
            "schemaVersion": 2,
            "config": {"digest": digest_of(b"{}"), "size": 2},
            "layers": [{"digest": digest, "size": len(body) if size is None else size}],
            "annotations": {ready_images.KEY_NAME: tag},
        }
    ).encode()
    fake.blobs[digest] = body
    fake.manifests[digest_of(text)] = text
    fake.manifests[tag] = text
    return digest


def _is_fetch(command: "list[str]") -> bool:
    return command[1:4] == ["-m", "scripts.bed.ready_images", "fetch"]


class LaneShell:
    """A shell that plays a runner: it runs ``install``, ``mv`` and ``rm`` for real (without sudo),
    runs the child of a fetch in this process against the fake registry, and records the rest."""

    def __init__(self, fake, checkout: Path, install: Path, *, gh=None, address: str = ""):
        self.fake, self.checkout, self.install = fake, checkout, install
        self.gh = gh or GhShell()
        self.address = address or fake.address
        self.calls: "list[Call]" = []
        self.failing: "set[str]" = set()
        self.child_status: "int | None" = None
        """When set, the child is not run: it answers this status, as ``timeout`` does."""
        self.real_child = False
        self.limits: "list[dict]" = []
        """The limit and *end_all* of each child that fetched."""
        self.leftovers: "list[list[str]]" = []
        """The ``.otto-ready-*`` names that were beside the install root when the recipe began."""

    def _record(self, argv, kind, privileged, env=None, environment=None) -> "list[str]":
        command = list(argv)
        writes = len([s for s in self.fake.seen if s.method in ("PUT", "POST")])
        self.calls.append(Call(command, kind, privileged, env, environment, writes))
        return command

    def run(self, argv, *, check=True, privileged=False, timeout_s=None, end_all=False, env=None):
        command = self._record(argv, "run", privileged, None if env is None else dict(env))
        if command[0] in self.failing:
            if check:
                raise BedError(f"`{' '.join(command)}` failed (1)")
            return subprocess.CompletedProcess(command, 1, "", "")
        if _is_fetch(command):
            return self._child(command, env, timeout_s=timeout_s, end_all=end_all)
        if command[0] in ("install", "mv", "rm"):
            return subprocess.run(command, capture_output=True, text=True, check=check)
        return subprocess.CompletedProcess(command, 0, "", "")

    def _child(self, command: "list[str]", env, **limit) -> "subprocess.CompletedProcess[str]":
        self.limits.append(limit)
        if self.real_child:
            return runner_bed.RealShell(sudo=()).run(command, check=False, env=env, **limit)
        if self.child_status is not None:
            return subprocess.CompletedProcess(command, self.child_status, "", "")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = ready_images.main(
                command[command.index("fetch") :],
                shell=self.gh,
                environ=dict(env or {}),
                root=self.checkout,
                address=self.address,
            )
        return subprocess.CompletedProcess(command, status, out.getvalue(), err.getvalue())

    def stream(self, argv, *, privileged=False, log=None, environment=None):
        command = self._record(
            argv, "stream", privileged, None, None if environment is None else dict(environment)
        )
        if command[:3] == ["bash", RECIPE, "workspaces"]:
            self.leftovers.append(
                sorted(p.name for p in self.install.parent.glob(".otto-ready-*"))  # type: ignore[arg-type]
            )
            table = json.loads((self.checkout / TABLE).read_text(encoding="utf-8"))
            for name in ready_images.archive_names(table, "arm"):
                (self.install / name).mkdir(parents=True, exist_ok=True)
        return 1 if command[2] in self.failing else 0

    def commands(self) -> "list[list[str]]":
        return [call.argv for call in self.calls]

    def recipe_runs(self) -> int:
        return len([c for c in self.commands() if c[:3] == ["bash", RECIPE, "workspaces"]])


@pytest.fixture
def lane(checkout, python3, fake, tmp_path, monkeypatch):
    """A checkout whose install root is under a scratch directory that exists; a shell for it."""
    parent = tmp_path / "runner"
    parent.mkdir()
    install = parent / "zephyr-home"
    _edit_table(checkout, lambda t: t.update(install_root=str(install)))
    monkeypatch.setenv(SUMMARY, str(tmp_path / "summary.md"))
    monkeypatch.setattr(ready_images, "PACKAGE", NAME)
    shell = LaneShell(fake, checkout, install)
    shell.tag = ready_images.part_tag("workspaces-arm", checkout)  # type: ignore[attr-defined]
    shell.names = ready_images.archive_names(  # type: ignore[attr-defined]
        json.loads((checkout / TABLE).read_text(encoding="utf-8")), "arm"
    )
    shell.tmp = tmp_path  # type: ignore[attr-defined]
    return shell


def _good(lane, fake) -> bytes:
    body = _archive(lane.tmp, lane.names)
    _serve_archive(fake, lane.tag, body)
    return body


def _prepare(lane, fake, checkout):
    return ready_images.prepare_workspaces(lane, _package(fake), "arm", checkout)


def _summary(lane) -> "list[str]":
    path = lane.tmp / "summary.md"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def test_fetched_workspaces_are_whole_and_the_recipe_does_not_run(lane, fake, checkout):
    _good(lane, fake)
    _prepare(lane, fake, checkout)
    assert lane.recipe_runs() == 0
    assert sorted(p.name for p in lane.install.iterdir()) == sorted([*lane.names, "build"])
    assert (lane.install / "build").is_dir()
    assert not list(lane.install.parent.glob(".otto-ready-*"))
    [line] = _summary(lane)
    assert "workspaces-arm" in line
    assert "fetched" in line
    commands = lane.commands()
    assert commands[0] == ["bash", RECIPE, "packages"]
    [made] = [c for c in commands if c[:2] == ["install", "-d"] and ".otto-ready-" in c[-1]]
    [(child, env)] = [(c.argv, c.env) for c in lane.calls if _is_fetch(c.argv)]
    [limit] = lane.limits
    assert limit["end_all"], "nothing it started can outlive it"
    assert 0 < limit["timeout_s"] <= ready_images.WORKSPACES_LIMIT_S - 10
    assert child[:4] == [sys.executable, "-m", "scripts.bed.ready_images", "fetch"]
    assert child[4:] == ["workspaces-arm", made[-1]]
    assert env == {"GH_TOKEN": TOKEN}
    [(move, privileged)] = [(c.argv, c.privileged) for c in lane.calls if c.argv[0] == "mv"]
    assert move == ["mv", "-T", made[-1], str(lane.install)]
    assert privileged
    assert [c.privileged for c in lane.calls if c.argv[:2] == ["install", "-d"]] == [True, True]
    assert not any(TOKEN in word for c in commands for word in c)


def _lacks_one(lane, fake):
    _serve_archive(fake, lane.tag, _archive(lane.tmp, lane.names[1:]))


def _has_extra(lane, fake):
    _serve_archive(fake, lane.tag, _archive(lane.tmp, [*lane.names, "notes.txt"]))


def _wrong_hash(lane, fake):
    good, other = _archive(lane.tmp, lane.names), _archive(lane.tmp, lane.names, "other.tar.zst")
    other += b"\0" * 64
    _serve_archive(fake, lane.tag, other, as_digest=digest_of(good))


def _cut(lane, fake):
    body = _archive(lane.tmp, lane.names)
    _serve_archive(fake, lane.tag, body, size=len(body) + 10)


def _no_tag(lane, fake):
    pass


def _answer(method, prefix, status, body=b""):
    def change(lane, fake):
        _good(lane, fake)
        fake.answers[(method, prefix)] = (status, body)

    return change


def _not_trusted(lane, fake):
    _good(lane, fake)
    lane.gh = GhShell(verify=(1, "", "no"), api=(0, '{"attestations":[]}', ""))


def _no_answer(lane, fake):
    _good(lane, fake)
    lane.address = closed_address()


def _mv_fails(lane, fake):
    _good(lane, fake)
    lane.failing.add("mv")


def _out_of_time(lane, fake):
    _good(lane, fake)
    lane.child_status = 124


def _inputs_error(lane, fake):
    _good(lane, fake)
    del ready_images.REVISIONS["workspaces-arm"]


MANIFESTS = f"/v2/{NAME}/manifests/"
FAILURES = [
    ("no such tag", _no_tag, "no workspaces-arm-"),
    ("not trusted", _not_trusted, "signature"),
    ("401", _answer("GET", "/token", 401), "401"),
    ("429", _answer("GET", "/token", 429), "429"),
    ("500", _answer("GET", MANIFESTS, 500), "500"),
    ("no answer", _no_answer, "cannot reach"),
    ("html with 200", _answer("GET", MANIFESTS, 200, b"<html>hi</html>"), "not JSON"),
    ("wrong hash", _wrong_hash, "hash"),
    ("cut stream", _cut, "bytes"),
    ("lacks a directory", _lacks_one, "lacks"),
    ("an extra name", _has_extra, "notes.txt"),
    ("failed mv", _mv_fails, "mv"),
    ("limit ran out", _out_of_time, "limit"),
    ("inputs error", _inputs_error, "REVISIONS"),
]


@pytest.mark.parametrize(
    ("arrange", "cause"), [f[1:] for f in FAILURES], ids=[f[0] for f in FAILURES]
)
def test_every_failure_makes_the_workspaces_here(lane, fake, checkout, monkeypatch, arrange, cause):
    monkeypatch.setattr(ready_images, "REVISIONS", dict(ready_images.REVISIONS))
    arrange(lane, fake)
    _prepare(lane, fake, checkout)
    assert lane.recipe_runs() == 1
    assert lane.leftovers == [[]], "no directory of the fetch was there when the recipe began"
    assert not list(lane.install.parent.glob(".otto-ready-*"))
    [line] = _summary(lane)
    assert "made here" in line
    assert cause in line
    assert (lane.install / "build").is_dir()
    assert not any(TOKEN in word for c in lane.commands() for word in c)


def test_a_directory_that_cannot_be_removed_is_said_and_the_workspaces_are_made(
    lane, fake, checkout
):
    lane.failing |= {"rm"}
    _prepare(lane, fake, checkout)
    assert lane.recipe_runs() == 1
    [line] = _summary(lane)
    assert "made here" in line
    assert "is left behind" in line


def test_a_reason_of_several_lines_is_one_line_of_the_summary(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv(SUMMARY, str(tmp_path / "summary.md"))
    ready_images.say("host", "made here: `mv` failed (1):\n  mv: cannot\n" + "x" * 500)
    [line] = (tmp_path / "summary.md").read_text(encoding="utf-8").splitlines()
    assert line.startswith("- host: made here: `mv` failed (1): mv: cannot x")
    assert len(line) < 300
    assert len(capsys.readouterr().out.splitlines()) == 1


def test_an_install_root_that_exists_is_the_installers(lane, fake, checkout):
    _good(lane, fake)
    lane.install.mkdir()
    (lane.install / "marker").write_text("mine", encoding="utf-8")
    _prepare(lane, fake, checkout)
    assert fake.seen == []
    assert not [c for c in lane.commands() if _is_fetch(c)]
    assert lane.recipe_runs() == 1
    assert (lane.install / "marker").read_text(encoding="utf-8") == "mine"
    assert not list(lane.install.parent.glob(".otto-ready-*"))
    [line] = _summary(lane)
    assert "exists" in line


@pytest.mark.parametrize("left", [0, 10, 19])
def test_a_budget_that_is_used_up_starts_no_child(lane, fake, checkout, monkeypatch, left):
    _good(lane, fake)
    monkeypatch.setattr(ready_images, "WORKSPACES_LIMIT_S", left)
    _prepare(lane, fake, checkout)
    assert not [c for c in lane.commands() if _is_fetch(c)]
    assert fake.seen == []
    assert lane.recipe_runs() == 1
    assert "made here" in _summary(lane)[0]


def test_the_packages_come_first_and_once_whether_or_not_anything_is_fetched(lane, fake, checkout):
    _good(lane, fake)
    _prepare(lane, fake, checkout)
    packages = ["bash", RECIPE, "packages"]
    assert lane.commands()[0] == packages
    assert lane.calls[0].privileged
    assert lane.commands().count(packages) == 1
    shutil.rmtree(lane.install)
    fake.manifests.clear()
    lane.calls.clear()
    _prepare(lane, fake, checkout)
    assert lane.commands()[0] == packages
    assert lane.commands().count(packages) == 1
    assert [c for c in lane.commands() if _is_fetch(c)]
    assert lane.recipe_runs() == 1


def test_a_local_build_that_fails_is_red(lane, fake, checkout):
    lane.failing.add("workspaces")
    with pytest.raises(BedError, match="workspaces arm"):
        _prepare(lane, fake, checkout)


def _fake_gh(directory: Path) -> None:
    script = directory / "gh"
    script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)


def _processes_naming(text: str) -> "list[int]":
    found = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit() and entry.name != str(os.getpid()):
            try:
                words = (entry / "cmdline").read_bytes().decode(errors="replace")
            except OSError:
                continue
            if text in words:
                found.append(int(entry.name))
    return found


def test_a_stream_that_never_ends_is_killed(lane, python3, tmp_path, monkeypatch):
    """A real child under a limit; a registry sends the blob's headers and nothing more."""
    _fake_gh(tmp_path / "fakebin")
    tag = ready_images.part_tag("workspaces-arm")
    body = _archive(lane.tmp, lane.names)
    layer = digest_of(body)
    manifest = json.dumps(
        {
            "schemaVersion": 2,
            "config": {"digest": digest_of(b"{}"), "size": 2},
            "layers": [{"digest": layer, "size": len(body)}],
            "annotations": {ready_images.KEY_NAME: tag},
        }
    ).encode()
    release = threading.Event()
    blob_started = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            if self.path.startswith("/token"):
                text = b'{"token":"t"}'
            elif "/manifests/" in self.path:
                text = manifest
            else:
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.flush()
                blob_started.set()
                release.wait(timeout=60)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(text)))
            self.end_headers()
            self.wfile.write(text)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv(ready_images.ADDRESS_ENV, f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.setattr(ready_images, "MARGIN_S", 1)
    monkeypatch.setattr(ready_images, "WORKSPACES_LIMIT_S", 12)  # time to reach the blob
    lane.real_child = True
    try:
        fetched = ready_images.workspaces(
            lane, Package(NAME, "actor", TOKEN, "http://127.0.0.1:1"), "arm", lane.checkout
        )
        assert blob_started.is_set(), "the child reached the blob and was waiting for it"
        assert not fetched
        assert not list(lane.install.parent.glob(".otto-ready-*"))
        assert "limit" in _summary(lane)[0]
        directory = next(c.argv[-1] for c in lane.calls if _is_fetch(c.argv))
        wait_for(
            lambda: not _processes_naming(directory),
            10,
            interval=0.05,
            on_timeout="a process of the child is still there",
        )
    finally:
        release.set()
        server.shutdown()
        server.server_close()


# -- fetching the images in a lane --------------------------------------------------------------

IMAGE_ID = "sha256:" + "e" * 64


class DockerGhShell(GhShell):
    """The child's shell: ``gh`` as set, and ``docker`` answering a pull and an inspect."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.pull = (0, "", "")
        self.inspect = (0, IMAGE_ID + "\n", "")
        self.config: "dict[str, object]" = {}
        self.timeouts: "list[float | None]" = []

    def run(self, argv, *, check=True, privileged=False, timeout_s=None, end_all=False, env=None):
        command = list(argv)
        if command[0] != "docker":
            return super().run(
                argv, check=check, privileged=privileged, timeout_s=timeout_s, env=env
            )
        self.calls.append((command, None if env is None else dict(env), timeout_s, b""))
        self.timeouts.append(timeout_s)
        if "pull" in command:
            config = Path(command[command.index("--config") + 1]) / "config.json"
            self.config = {
                "text": config.read_text(encoding="utf-8"),
                "mode": config.stat().st_mode & 0o777,
            }
            answer = self.pull
        else:
            answer = self.inspect
        if check and answer[0] != 0:
            raise BedError(f"`{' '.join(command)}` failed ({answer[0]}): {answer[2]}")
        return subprocess.CompletedProcess(command, answer[0], answer[1], answer[2])


@pytest.fixture
def images(checkout, python3, fake, tmp_path, monkeypatch):
    """A lane's shell for fetching the ``host`` image, with the image served under its tag."""
    monkeypatch.setenv(SUMMARY, str(tmp_path / "summary.md"))
    monkeypatch.setattr(ready_images, "PACKAGE", NAME)
    child = DockerGhShell()
    shell = LaneShell(fake, checkout, tmp_path / "unused", gh=child)
    shell.tag = ready_images.part_tag("host", checkout)  # type: ignore[attr-defined]
    shell.tmp = tmp_path  # type: ignore[attr-defined]
    shell.child = child  # type: ignore[attr-defined]
    shell.digest = _image(fake, {ready_images.KEY_NAME: shell.tag})  # type: ignore[attr-defined]
    fake.manifests[shell.tag] = fake.manifests[shell.digest]
    return shell


def _fetch_image(shell, deadline: "float | None" = None):
    left = ready_images.IMAGES_LIMIT_S if deadline is None else deadline
    return ready_images.fetch_image(shell, "host", TOKEN, time.monotonic() + left)


def test_a_fetched_image_is_pulled_by_its_digest_and_its_id_is_the_answer(images, fake):
    assert _fetch_image(images) == IMAGE_ID
    ref = f"127.0.0.1:{fake.server.server_address[1]}/{NAME}@{images.digest}"
    [pull] = [c for c in images.child.commands() if "pull" in c]
    [inspect] = [c for c in images.child.commands() if "inspect" in c]
    assert pull[0] == "docker"
    assert pull[1] == "--config"
    assert pull[3:] == ["pull", "--quiet", ref]
    assert inspect == ["docker", "image", "inspect", "--format", "{{.Id}}", ref]
    config = Path(pull[2])
    assert not config.exists(), "the parent removes the directory with the login"
    assert images.child.config["mode"] == 0o600
    [(host, entry)] = json.loads(str(images.child.config["text"]))["auths"].items()
    assert host == f"127.0.0.1:{fake.server.server_address[1]}"
    assert base64.b64decode(entry["auth"]).decode() == f"token:{TOKEN}"
    [line] = _summary(images)
    assert "host" in line
    assert "fetched" in line


def _pull_fails(shell, fake):
    shell.child.pull = (1, "", "manifest unknown")


def _inspect_is_empty(shell, fake):
    shell.child.inspect = (0, "", "")


def _digest_gone(shell, fake):
    shell.child.pull = (1, "", "Error: manifest for the digest not found")


def _image_untrusted(shell, fake):
    shell.child.verify = (1, "", "no")


def _image_no_tag(shell, fake):
    del fake.manifests[shell.tag]


def _image_login_refused(shell, fake):
    fake.answers[("GET", "/token")] = (401, b"")


def _image_out_of_time(shell, fake):
    shell.child_status = 124


def _image_inputs_error(shell, fake):
    del ready_images.REVISIONS["host"]


IMAGE_FAILURES = [
    ("no tag", _image_no_tag, "no host-"),
    ("not trusted", _image_untrusted, "signature"),
    ("login refused", _image_login_refused, "401"),
    ("pull status 1", _pull_fails, "manifest unknown"),
    ("digest gone", _digest_gone, "not found"),
    ("limit", _image_out_of_time, "limit"),
    ("inspect says nothing", _inspect_is_empty, "ID"),
    ("inputs error", _image_inputs_error, "REVISIONS"),
]


@pytest.mark.parametrize(
    ("arrange", "cause"), [f[1:] for f in IMAGE_FAILURES], ids=[f[0] for f in IMAGE_FAILURES]
)
def test_every_failure_of_an_image_fetch_says_why_and_answers_none(
    images, fake, monkeypatch, arrange, cause
):
    monkeypatch.setattr(ready_images, "REVISIONS", dict(ready_images.REVISIONS))
    arrange(images, fake)
    assert _fetch_image(images) is None
    [line] = _summary(images)
    assert "made here" in line
    assert cause in line


def test_the_token_of_an_image_fetch_is_in_no_command_and_in_the_childs_environment_alone(
    images, fake
):
    _fetch_image(images)
    assert [c.env for c in images.calls if _is_fetch(c.argv)] == [{"GH_TOKEN": TOKEN}]
    assert not any(TOKEN in word for c in images.commands() for word in c)
    assert not any(TOKEN in word for c in images.child.commands() for word in c)
    gh = [call[1] for call in images.child.calls if call[0][0] == "gh"]
    assert gh
    assert all(env == {"GH_TOKEN": TOKEN} for env in gh)


def test_a_killed_child_leaves_no_login(images, fake, tmp_path):
    seen: "list[Path]" = []
    inner = images.run

    def run(argv, **kwargs):
        command = list(argv)
        if _is_fetch(command):
            directory = Path(command[-1])
            seen.append(directory)
            login = ready_images._docker_config(_package(fake), directory)
            assert (login / "config.json").is_file()
            return subprocess.CompletedProcess(command, 124, "", "")
        return inner(argv, **kwargs)

    images.run = run
    assert _fetch_image(images) is None
    [directory] = seen
    assert not directory.exists()


def test_a_summary_that_cannot_be_written_is_no_failure(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv(SUMMARY, str(tmp_path / "gone" / "summary.md"))
    ready_images.say("host", "fetched")
    assert "host: fetched" in capsys.readouterr().out


def test_no_temporary_directory_is_a_reason_to_build_the_image(images, monkeypatch):
    def full(**kwargs):
        raise OSError("No space left on device")

    monkeypatch.setattr(ready_images.tempfile, "TemporaryDirectory", full)
    assert _fetch_image(images) is None
    assert "No space left" in _summary(images)[0]


def test_the_address_of_the_environment_is_a_local_one_or_none():
    held = {"GH_TOKEN": TOKEN}
    local = {ready_images.ADDRESS_ENV: "http://127.0.0.1:81"}
    assert ready_images.package_of(local, held).address == "http://127.0.0.1:81"
    for elsewhere in ("https://example.org", "http://127.0.0.1.example.org", "http://127.0.0.1:0"):
        with pytest.raises(BedError, match="BED_REGISTRY_ADDRESS"):
            ready_images.package_of({ready_images.ADDRESS_ENV: elsewhere}, held)


def test_a_time_that_is_used_up_starts_no_child_for_an_image(images, fake):
    for left in (0, 10, 19):
        assert _fetch_image(images, left) is None
    assert not [c for c in images.commands() if _is_fetch(c)]
    assert fake.seen == []
    assert len(_summary(images)) == 3
