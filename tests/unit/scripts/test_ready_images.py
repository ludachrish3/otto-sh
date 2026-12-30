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
from scripts.bed.ready_images import InputsError, Trust
from scripts.bed.registry import Package
from scripts.bed.runner_bed import BedError
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._registry_harness import NAME, FakeRegistry, digest_of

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

    def run(self, argv, *, check=True, privileged=False, timeout_s=None, env=None):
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
def fake():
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
