"""The guests' downloads kept as a directory (``scripts/bed/guest_files.py``).

Nothing here downloads: the pins are replaced by those of small fake files, the fill goes through
the one ``Shell`` seam to a stand-in that writes what each command would, and every way a directory
can be wrong is made by changing a whole one.
"""

import dataclasses
import hashlib
import os
import subprocess
import sys
from collections.abc import Sequence
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

from scripts import build_busybox_guest_images as builder
from scripts import render_chaos_guest_seed as chaos_seed
from scripts.bed import guest_files, runner_bed
from scripts.bed.guest_files import APT_FILES, MANIFEST_FILE, NAMES_FILE
from scripts.bed.runner_bed import BedError
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._bed_guest_harness import CRYPT_DEBS, KERNEL_DEB, MODULES_DEB, TARBALL

ARCH = "amd64"
IMAGE = f"ubuntu-24.04-server-cloudimg-{ARCH}.img"
DEBS = (KERNEL_DEB, MODULES_DEB, *CRYPT_DEBS)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _bytes_of(name: str) -> bytes:
    return f"the bytes of {name}".encode()


@pytest.fixture(autouse=True)
def _pins_of_fake_files(monkeypatch):
    """Every pin is that of ``_bytes_of`` its file: a pin read where it lives, with other values."""
    monkeypatch.setattr(builder, "pin_of", lambda release: _sha(_bytes_of(release.filename)))
    monkeypatch.setattr(
        builder,
        "DROPBEAR_PIN",
        dataclasses.replace(builder.DROPBEAR_PIN, sha256=_sha(_bytes_of(TARBALL))),
    )
    real = chaos_seed.image_pin

    def pin(arch: str):
        found = real(arch)
        return dataclasses.replace(found, sha256=_sha(_bytes_of(found.filename)))

    monkeypatch.setattr(chaos_seed, "image_pin", pin)


def _file_names() -> "list[str]":
    return [
        *(release.filename for release in builder.artifact_releases()),
        TARBALL,
        IMAGE,
        *DEBS,
    ]


def _write_whole(directory: Path) -> None:
    """What a finished fill leaves: every file, the names and the manifest."""
    directory.mkdir(parents=True, exist_ok=True)
    for name in _file_names():
        (directory / name).write_bytes(_bytes_of(name))
    (directory / NAMES_FILE).write_text(guest_files._names_text(ARCH), encoding="utf-8")
    _write_manifest(directory)


def _write_manifest(directory: Path) -> None:
    sums = {
        path.name: _sha(path.read_bytes())
        for path in sorted(directory.iterdir())
        if path.is_file() and path.name not in (NAMES_FILE, MANIFEST_FILE)
    }
    (directory / MANIFEST_FILE).write_text(
        "".join(f"{value}  {name}\n" for name, value in sums.items()), encoding="utf-8"
    )


@pytest.fixture
def whole(tmp_path: Path) -> Path:
    directory = tmp_path / "files"
    _write_whole(directory)
    return directory


# --- the names, which are the cache key --------------------------------------------------


def test_the_names_say_what_decides_each_file_and_are_sorted():
    lines = guest_files.names(ARCH)
    assert lines == sorted(lines)
    kinds = [line.split("\t")[0] for line in lines]
    assert kinds.count("busybox") == len(builder.artifact_releases()) == 5
    assert {"dropbear", "chaos-image", "apt", "recipe", "layout"} <= set(kinds)
    assert f"dropbear\t{TARBALL}\tsha256:{_sha(_bytes_of(TARBALL))}" in lines
    assert f"chaos-image\t{IMAGE}\tsha256:{_sha(_bytes_of(IMAGE))}" in lines
    assert "apt\tlinux-image-*_amd64.deb" in lines
    assert guest_files.names(ARCH) == lines, "the same tree, the same key"


def test_the_names_are_read_from_where_the_pins_live_and_restate_none_of_them():
    text = (CHECKOUT_ROOT / "scripts/bed/guest_files.py").read_text()
    assert builder.DROPBEAR_PIN.url.rsplit("/", 1)[0] not in text
    assert "cloud-images.ubuntu.com" not in text
    assert "busybox-1." not in text
    assert "20261017" not in text


def test_a_changed_pin_is_a_changed_name(monkeypatch):
    before = guest_files.names(ARCH)
    monkeypatch.setattr(builder, "pin_of", lambda release: "f" * 64)
    assert guest_files.names(ARCH) != before


def test_the_cloud_image_is_the_machines_own_architecture():
    assert "chaos-image\tubuntu-24.04-server-cloudimg-arm64.img" in "\n".join(
        guest_files.names("arm64")
    )
    assert guest_files.names("arm64") != guest_files.names("amd64")


def test_a_release_with_no_pin_is_refused_before_any_name_is_made(monkeypatch):
    monkeypatch.setattr(builder, "pin_of", lambda release: "")
    with pytest.raises(BedError, match="has no pin"):
        guest_files.names(ARCH)


def _scripts_copy(tmp_path: Path, monkeypatch) -> Path:
    copy = tmp_path / "guests"
    copy.mkdir()
    for script in guest_files.RECIPE:
        (copy / script).write_text((guest_files.GUESTS / script).read_text())
    monkeypatch.setattr(guest_files, "GUESTS", copy)
    return copy


@pytest.mark.parametrize(
    ("script", "function"),
    [(script, function) for script, found in guest_files.RECIPE.items() for function in found],
)
def test_a_changed_download_function_of_a_guest_script_is_a_changed_name(
    tmp_path, monkeypatch, script, function
):
    before = guest_files.names(ARCH)
    copy = _scripts_copy(tmp_path, monkeypatch)
    text = (copy / script).read_text()
    assert f"\n{function}() {{\n" in text
    (copy / script).write_text(text.replace(f"\n{function}() {{\n", f"\n{function}() {{\n:\n", 1))
    assert guest_files.names(ARCH) != before


def test_a_function_that_is_not_a_download_function_is_not_a_changed_name(tmp_path, monkeypatch):
    before = guest_files.names(ARCH)
    copy = _scripts_copy(tmp_path, monkeypatch)
    text = (copy / "busybox.sh").read_text()
    (copy / "busybox.sh").write_text(text.replace("\nrole_start() {\n", "\nrole_start() {\n:\n", 1))
    assert guest_files.names(ARCH) == before


def test_a_download_function_a_script_lost_is_refused_by_name(tmp_path, monkeypatch):
    copy = _scripts_copy(tmp_path, monkeypatch)
    text = (copy / "chaos.sh").read_text()
    (copy / "chaos.sh").write_text(text.replace("chaos_download_image() {", "renamed() {"))
    with pytest.raises(BedError, match="chaos_download_image"):
        guest_files.names(ARCH)


def test_the_debs_the_busybox_script_leaves_are_the_patterns_this_module_lists():
    """Two spellings of one list: the stub ``apt-get download`` of the script's own tests makes
    these names, and each pattern must find exactly one of them."""
    for pattern in APT_FILES:
        assert len([name for name in DEBS if fnmatchcase(name, pattern)]) == 1, pattern


# --- fill ----------------------------------------------------------------------------------


class Fill:
    """A shell that writes what each of the fill's commands would, and keeps them in order."""

    def __init__(self, out: Path, *, fail_on: str = "") -> None:
        self.out = out
        self.calls: "list[tuple[list[str], bool, float | None]]" = []
        self.fail_on = fail_on
        self.manifest_seen_early = False

    def run(
        self,
        argv: Sequence[str],
        *,
        check: bool = True,
        privileged: bool = False,
        timeout_s: "float | None" = None,
    ) -> "subprocess.CompletedProcess[str]":
        command = list(argv)
        self.calls.append((command, privileged, timeout_s))
        self.manifest_seen_early |= (self.out / MANIFEST_FILE).exists()
        if self.fail_on and self.fail_on in " ".join(command):
            raise BedError(f"{command} failed")
        text = " ".join(command)
        if "build_busybox_guest_images.py --fetch" in text:
            for release in builder.artifact_releases():
                (self.out / release.filename).write_bytes(_bytes_of(release.filename))
        elif "busybox.sh fetch" in text:
            for name in (TARBALL, *DEBS[:4]):
                (self.out / name).write_bytes(_bytes_of(name))
        elif "chaos.sh fetch" in text:
            (self.out / IMAGE).write_bytes(_bytes_of(IMAGE))
        return subprocess.CompletedProcess(command, 0, "", "")


def test_a_fill_downloads_with_the_scripts_own_verbs_and_writes_the_manifest_last(tmp_path):
    out = tmp_path / "out"
    shell = Fill(out)
    guest_files.fill(shell, out, architecture=ARCH)
    here = str(out.resolve())
    assert [(call, privileged) for call, privileged, _ in shell.calls[:3]] == [
        ([sys.executable, "scripts/build_busybox_guest_images.py", "--fetch", here], False),
        (["bash", "scripts/bed/guests/busybox.sh", "fetch", here], True),
        (["bash", "scripts/bed/guests/chaos.sh", "fetch", here], True),
    ]
    assert shell.calls[3][0][:3] == ["chown", "-R", f"{os.getuid()}:{os.getgid()}"]
    assert shell.calls[3][1] is True, "what root wrote goes back to the runner's user"
    assert not shell.manifest_seen_early
    assert all(limit == guest_files.FETCH_LIMIT_S for _, _, limit in shell.calls[:3])
    guest_files.verify(out, ARCH)


def test_a_fill_leaves_the_names_it_was_made_for_and_a_sum_for_every_file(tmp_path):
    out = tmp_path / "out"
    guest_files.fill(Fill(out), out, architecture=ARCH)
    assert (out / NAMES_FILE).read_text() == guest_files._names_text(ARCH)
    lines = (out / MANIFEST_FILE).read_text().splitlines()
    listed = dict(line.split("  ", 1)[::-1] for line in lines)
    assert set(listed) == set(_file_names())
    assert all(listed[name] == _sha(_bytes_of(name)) for name in listed)


def test_a_fill_needs_a_new_directory(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "something").write_text("")
    shell = Fill(out)
    with pytest.raises(BedError, match="is not empty: a fill needs a new directory"):
        guest_files.fill(shell, out, architecture=ARCH)
    assert shell.calls == []
    empty = tmp_path / "empty"
    empty.mkdir()
    guest_files.fill(Fill(empty), empty, architecture=ARCH)


@pytest.mark.parametrize("failing", ["build_busybox_guest_images", "busybox.sh", "chaos.sh"])
def test_a_download_that_fails_stops_the_fill_and_leaves_no_manifest(tmp_path, failing):
    out = tmp_path / "out"
    with pytest.raises(BedError, match="failed"):
        guest_files.fill(Fill(out, fail_on=failing), out, architecture=ARCH)
    assert not (out / MANIFEST_FILE).exists()
    assert guest_files.problems(out, ARCH) == [
        f"{out / MANIFEST_FILE} is missing: the fill did not finish"
    ]


def test_a_fill_for_an_architecture_with_no_cloud_image_is_refused_before_it_downloads(tmp_path):
    shell = Fill(tmp_path / "out")
    with pytest.raises(SystemExit):
        guest_files.fill(shell, tmp_path / "out", architecture="riscv64")
    assert shell.calls == []


# --- verify: every way a directory can be wrong --------------------------------------------


def test_a_whole_directory_verifies(whole):
    assert guest_files.problems(whole, ARCH) == []
    guest_files.verify(whole, ARCH)


def _says(directory: Path, text: str) -> None:
    with pytest.raises(BedError) as raised:
        guest_files.verify(directory, ARCH)
    assert text in str(raised.value)
    assert str(directory) in str(raised.value)


def test_a_directory_with_no_manifest_is_a_fill_that_did_not_finish(whole):
    (whole / MANIFEST_FILE).unlink()
    _says(whole, "is missing: the fill did not finish")


@pytest.mark.parametrize("name", ["busybox-1.16.1-i686", TARBALL, IMAGE, KERNEL_DEB, CRYPT_DEBS[1]])
def test_a_file_that_is_missing_is_named(whole, name):
    (whole / name).unlink()
    _says(whole, f"{name} is in the manifest and missing")


@pytest.mark.parametrize("name", ["busybox-1.35.0-x86_64", IMAGE, MODULES_DEB])
def test_a_file_that_was_cut_short_is_named(whole, name):
    path = whole / name
    path.write_bytes(path.read_bytes()[:-3])
    _says(whole, f"{name} is not what the manifest records")


def test_a_file_that_is_in_the_directory_and_not_in_the_manifest_is_named(whole):
    (whole / "left-over.part").write_bytes(b"x")
    _says(whole, "left-over.part is in the directory and not in the manifest")


def test_a_subdirectory_is_a_file_that_is_not_one(whole):
    (whole / "dir").mkdir()
    _says(whole, "dir is in the directory and not in the manifest")


def test_a_manifest_that_was_edited_names_the_file_it_no_longer_matches(whole):
    lines = (whole / MANIFEST_FILE).read_text().splitlines()
    lines[0] = "0" * 64 + "  " + lines[0].split("  ", 1)[1]
    (whole / MANIFEST_FILE).write_text("\n".join(lines) + "\n")
    _says(whole, f"{lines[0].split('  ', 1)[1]} is not what the manifest records")


def test_a_manifest_line_that_is_not_a_sum_and_a_name_is_named(whole):
    (whole / MANIFEST_FILE).write_text((whole / MANIFEST_FILE).read_text() + "not a line\n")
    _says(whole, "has a line that is not '<sha256>  <name>': not a line")


@pytest.mark.parametrize("name", [IMAGE, TARBALL, "busybox-1.21.1-i686"])
def test_a_pinned_file_that_is_another_file_is_refused_even_when_the_manifest_agrees(whole, name):
    (whole / name).write_bytes(b"another file entirely")
    _write_manifest(whole)
    _says(whole, f"{name} is not the pinned file")


def test_names_of_another_checkout_are_refused(whole, monkeypatch):
    (whole / NAMES_FILE).write_text("busybox\tbusybox-0.0.1\tsha256:00\n")
    _says(whole, f"{whole / NAMES_FILE} does not list the names of this checkout")


def test_a_directory_filled_before_a_pin_changed_is_refused(whole, monkeypatch):
    monkeypatch.setattr(
        builder,
        "DROPBEAR_PIN",
        dataclasses.replace(builder.DROPBEAR_PIN, sha256=_sha(b"the next release")),
    )
    with pytest.raises(BedError) as raised:
        guest_files.verify(whole, ARCH)
    assert "does not list the names of this checkout" in str(raised.value)
    assert f"{TARBALL} is not the pinned file" in str(raised.value)


def test_a_deb_that_is_there_twice_or_not_at_all_is_named_by_its_pattern(whole):
    (whole / "linux-image-6.8.0-52-generic_1_amd64.deb").write_bytes(b"another kernel")
    (whole / CRYPT_DEBS[0]).unlink()
    _write_manifest(whole)
    with pytest.raises(BedError) as raised:
        guest_files.verify(whole, ARCH)
    text = str(raised.value)
    assert "linux-image-*_amd64.deb: 2 files match it, not one" in text
    assert "libcrypt-dev_*_amd64.deb: 0 files match it, not one" in text


def test_modules_of_another_kernel_than_the_image_are_refused(whole):
    (whole / MODULES_DEB).rename(whole / "linux-modules-6.8.0-52-generic_1_amd64.deb")
    _write_manifest(whole)
    _says(whole, "are of different kernels")


def test_every_problem_is_named_not_only_the_first(whole):
    (whole / TARBALL).unlink()
    (whole / IMAGE).write_bytes(b"x")
    (whole / "extra").write_bytes(b"x")
    found = guest_files.problems(whole, ARCH)
    assert len(found) >= 3
    assert any(TARBALL in line for line in found)
    assert any(IMAGE in line for line in found)
    assert any("extra" in line for line in found)


# --- the command line, and what the guest scripts and the builder read ------------------------


def test_the_command_line_prints_the_names_and_judges_a_directory(whole, monkeypatch, capsys):
    monkeypatch.setattr(guest_files.base_images, "machine_architecture", lambda: ARCH)
    assert guest_files.main(["names"]) == 0
    assert capsys.readouterr().out == guest_files._names_text(ARCH)
    assert guest_files.main(["verify", "--dir", str(whole)]) == 0
    (whole / TARBALL).unlink()
    assert guest_files.main(["verify", "--dir", str(whole)]) == 1
    assert f"guest_files: the guest files in {whole} are not whole" in capsys.readouterr().err


def test_the_command_line_fills_through_the_real_shell_and_reports_a_refusal(
    tmp_path, monkeypatch, capsys
):
    seen = []
    monkeypatch.setattr(guest_files, "fill", lambda shell, out: seen.append((type(shell), out)))
    assert guest_files.main(["fill", "--out", str(tmp_path / "x")]) == 0
    assert seen == [(runner_bed.RealShell, tmp_path / "x")]

    def refuse(shell, out):
        raise BedError("no")

    monkeypatch.setattr(guest_files, "fill", refuse)
    assert guest_files.main(["fill", "--out", str(tmp_path / "x")]) == 1
    assert "guest_files: no" in capsys.readouterr().err


def test_the_builder_names_each_guests_binary_in_the_caches_own_layout(capsys):
    assert builder.main(["--artifacts"]) == 0
    assert capsys.readouterr().out.split() == [r.filename for r in builder.artifact_releases()]
    assert [r.version for r in builder.artifact_releases()] == [
        g.version for g in builder.GUEST_TABLE
    ]


def test_the_builder_fetch_puts_every_pinned_binary_in_the_directory_it_is_given(
    tmp_path, monkeypatch
):
    asked = []
    monkeypatch.setenv("OTTO_BUSYBOX_CACHE", "set by the test, replaced by the builder")

    def fetched(release):
        asked.append((release.filename, builder.os.environ["OTTO_BUSYBOX_CACHE"]))
        return tmp_path / release.filename

    monkeypatch.setattr(builder, "busybox_binary", fetched)
    assert builder.main(["--fetch", str(tmp_path / "dir")]) == 0
    assert asked == [(r.filename, str(tmp_path / "dir")) for r in builder.artifact_releases()]


def test_the_builder_fetch_refuses_a_release_with_no_pin_before_downloading(
    tmp_path, monkeypatch, capsys
):
    def unpinned(release):
        raise builder.BusyBoxDriftError(f"{release.filename} has no pin")

    monkeypatch.setattr(builder, "require_pin", unpinned)
    monkeypatch.setenv("OTTO_BUSYBOX_CACHE", "set by the test")
    called = []
    monkeypatch.setattr(builder, "busybox_binary", called.append)
    assert builder.main(["--fetch", str(tmp_path)]) == 2
    assert called == []
    assert "has no pin" in capsys.readouterr().err


def _functions(text: str) -> "dict[str, str]":
    """The top-level shell functions of *text*: name to its text."""
    import re

    return {
        found.group(1): found.group(0)
        for found in re.finditer(r"^(\w+)\(\) \{\n.*?^\}\n", text, re.MULTILINE | re.DOTALL)
    }


def test_the_recipe_is_the_download_functions_of_the_seeded_scripts_and_all_of_them():
    """A download moved to a helper that RECIPE does not list would change how a file is made
    and not the key."""
    from scripts.bed.guest_scripts import GUEST_SCRIPTS

    seeded = [f"{script.name}.sh" for script in GUEST_SCRIPTS if script.seeded]
    assert sorted(guest_files.RECIPE) == sorted(seeded)
    for script, listed in guest_files.RECIPE.items():
        functions = _functions((guest_files.GUESTS / script).read_text())
        assert set(listed) <= set(functions), script
        downloading = {
            name
            for name, text in functions.items()
            if any(word in text for word in ("curl -", "apt-get download", "apt-cache"))
        }
        assert downloading <= set(listed), (script, sorted(downloading - set(listed)))


def _path_without_docker_and_sudo() -> str:
    """The PATH of this process with every directory that holds docker or sudo left out: a refusal
    test must never reach a command that changes the machine, whatever the code does."""
    import shutil

    kept = [
        part
        for part in os.environ.get("PATH", "").split(os.pathsep)
        if not any(shutil.which(tool, path=part) for tool in ("docker", "sudo"))
    ]
    return os.pathsep.join(kept)


def test_a_refusal_of_the_directory_run_as_a_script_is_a_message_not_a_traceback(tmp_path):
    """`python -m` makes the module `__main__`: the error `guest_files.verify` raises is the
    imported module's, which `main` of `__main__` did not catch."""
    done = subprocess.run(
        [sys.executable, "-m", "scripts.bed.runner_bed", "up", "--guest-files", str(tmp_path)],
        env={**os.environ, "BED_LABS": "busybox", "PATH": _path_without_docker_and_sudo()},
        cwd=CHECKOUT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 1
    assert "Traceback" not in done.stderr
    assert done.stderr.startswith("runner_bed: the guest files in ")
