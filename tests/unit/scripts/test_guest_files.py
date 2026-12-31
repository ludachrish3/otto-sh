"""The guests' downloads kept as a directory (``scripts/bed/guest_files.py``).

Nothing here downloads: the pins are replaced by those of small fake files, the fill goes through
the one ``Shell`` seam to a stand-in that writes what each command would, and every way a directory
can be wrong is made by changing a whole one.
"""

import dataclasses
import hashlib
import json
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
from tests._fixtures import busybox as busybox_fixture
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._bed_guest_harness import CRYPT_DEBS, KERNEL_DEB, MODULES_DEB, TARBALL

# It runs this project's own scripts, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

ARCH = "amd64"
IMAGE = f"ubuntu-24.04-server-cloudimg-{ARCH}.img"
DEBS = (KERNEL_DEB, MODULES_DEB, *CRYPT_DEBS)
HEADERS = tuple(pin.filename for pin in chaos_seed.headers_pins(ARCH))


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
    real_headers = chaos_seed.headers_pins

    def headers(arch: str):
        return tuple(
            dataclasses.replace(found, sha256=_sha(_bytes_of(found.filename)))
            for found in real_headers(arch)
        )

    monkeypatch.setattr(chaos_seed, "headers_pins", headers)


def _file_names() -> "list[str]":
    return [
        *(release.filename for release in builder.artifact_releases()),
        TARBALL,
        IMAGE,
        *HEADERS,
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
    (directory / MANIFEST_FILE).write_bytes(guest_files.render_manifest(sums).encode())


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
    assert {"dropbear", "chaos-image", "headers", "apt", "recipe", "layout"} <= set(kinds)
    tarball_url, image_url = builder.DROPBEAR_PIN.url, chaos_seed.image_pin(ARCH).url
    assert f"dropbear\t{TARBALL}\tsha256:{_sha(_bytes_of(TARBALL))}\t{tarball_url}" in lines
    assert f"chaos-image\t{IMAGE}\tsha256:{_sha(_bytes_of(IMAGE))}\t{image_url}" in lines
    assert "apt\tlinux-image-*_amd64.deb" in lines
    assert guest_files.names(ARCH) == lines, "the same tree, the same key"


def test_the_names_are_read_from_where_the_pins_live_and_restate_none_of_them():
    text = (CHECKOUT_ROOT / "scripts/bed/guest_files.py").read_text()
    assert builder.DROPBEAR_PIN.url.rsplit("/", 1)[0] not in text
    assert "cloud-images.ubuntu.com" not in text
    assert "busybox-1." not in text
    assert "20261017" not in text
    assert "launchpad" not in text
    assert "6.8.0" not in text


def test_a_changed_pin_is_a_changed_name(monkeypatch):
    before = guest_files.names(ARCH)
    monkeypatch.setattr(builder, "pin_of", lambda release: "f" * 64)
    assert guest_files.names(ARCH) != before


def test_a_changed_url_is_a_changed_name_for_each_kind_of_file(monkeypatch):
    before = guest_files.names(ARCH)
    seen = [before]

    def changed() -> None:
        now = guest_files.names(ARCH)
        assert now not in seen
        seen.append(now)

    monkeypatch.setattr(busybox_fixture, "_BASE_URL", "https://elsewhere.example/binaries")
    changed()
    monkeypatch.setattr(
        builder,
        "DROPBEAR_PIN",
        dataclasses.replace(builder.DROPBEAR_PIN, url="https://elsewhere.example/dropbear.tar.bz2"),
    )
    changed()
    real = chaos_seed.image_pin
    monkeypatch.setattr(
        chaos_seed,
        "image_pin",
        lambda arch: dataclasses.replace(real(arch), url="https://elsewhere.example/image.img"),
    )
    changed()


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
        for name in guest_files.recipe_files(script):
            (copy / name).write_text((guest_files.GUESTS / name).read_text())
    monkeypatch.setattr(guest_files, "GUESTS", copy)
    return copy


def _file_of(copy: Path, script: str, function: str) -> Path:
    """The file of *script*'s recipe that holds *function*."""
    [found] = [
        copy / name
        for name in guest_files.recipe_files(script)
        if f"\n{function}() {{\n" in (copy / name).read_text()
    ]
    return found


@pytest.mark.parametrize(
    ("script", "function"),
    [(script, function) for script, found in guest_files.RECIPE.items() for function in found],
)
def test_a_changed_download_function_of_a_guest_script_is_a_changed_name(
    tmp_path, monkeypatch, script, function
):
    before = guest_files.names(ARCH)
    copy = _scripts_copy(tmp_path, monkeypatch)
    where = _file_of(copy, script, function)
    text = where.read_text()
    where.write_text(text.replace(f"\n{function}() {{\n", f"\n{function}() {{\n:\n", 1))
    assert guest_files.names(ARCH) != before


def test_a_function_that_is_not_a_download_function_is_not_a_changed_name(tmp_path, monkeypatch):
    before = guest_files.names(ARCH)
    copy = _scripts_copy(tmp_path, monkeypatch)
    text = (copy / "busybox.sh").read_text()
    (copy / "busybox.sh").write_text(text.replace("\nrole_start() {\n", "\nrole_start() {\n:\n", 1))
    assert guest_files.names(ARCH) == before


def test_a_download_function_a_script_lost_is_refused_by_name(tmp_path, monkeypatch):
    copy = _scripts_copy(tmp_path, monkeypatch)
    where = _file_of(copy, "chaos.sh", "ubuntu_download_image")
    where.write_text(where.read_text().replace("ubuntu_download_image() {", "renamed() {"))
    with pytest.raises(BedError, match="ubuntu_download_image"):
        guest_files.names(ARCH)


def test_the_debs_the_busybox_script_leaves_are_the_patterns_this_module_lists():
    """Two spellings of one list: the stub ``apt-get download`` of the script's own tests makes
    these names, and each pattern must find exactly one of them."""
    for pattern in APT_FILES:
        assert len([name for name in DEBS if fnmatchcase(name, pattern)]) == 1, pattern


# --- fill ----------------------------------------------------------------------------------


class Fill:
    """A shell that writes what each of the fill's commands would, and keeps them in order."""

    def __init__(
        self, out: Path, *, fail_on: str = "", leaves: str = "", gone: str = "", changed: str = ""
    ) -> None:
        self.out = out
        self.gone = gone
        self.changed = changed
        self.leaves = leaves
        self.calls: "list[tuple[list[str], bool, float | None]]" = []
        self.fail_on = fail_on
        self.manifest_seen_early = False

    def _curl(self, target: Path, url: str) -> None:
        """Answer a download of a headers package as the archive or Launchpad would."""
        if self.gone and self.gone in url:
            raise BedError(f"{url}: 404")
        other = self.changed and self.changed in url
        target.write_bytes(b"another file" if other else _bytes_of(target.name))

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
        if command[0] == "curl":
            self._curl(Path(command[-2]), command[-1])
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
            if self.leaves:
                (self.out / self.leaves).write_bytes(b"a download left this")
        return subprocess.CompletedProcess(command, 0, "", "")


def test_a_headers_download_is_tried_again_and_never_waits_long(tmp_path):
    shell = Fill(tmp_path / "out")
    guest_files.fill(shell, tmp_path / "out", architecture=ARCH)
    calls = [call for call, _, _ in shell.calls if call[0] == "curl"]
    assert len(calls) == len(HEADERS)
    limits = [limit for call, _, limit in shell.calls if call[0] == "curl"]
    assert limits == [guest_files.HEADERS_LIMIT_S] * len(HEADERS)
    for call in calls:
        assert call[call.index("--retry") + 1] == "2"
        assert "--retry-all-errors" in call
        assert call[call.index("--max-time") + 1] == "60"


def _headers_calls(shell: Fill) -> "list[str]":
    return [call[-1] for call, _, _ in shell.calls if call[0] == "curl"]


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


def test_a_relative_directory_is_made_absolute_once_for_every_command(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    shell = Fill(Path("rel"))
    guest_files.fill(shell, Path("rel"), architecture=ARCH)
    here = str((tmp_path / "rel").resolve())
    assert [call[-1] for call, _, _ in shell.calls] == [
        *[here] * 4,
        *(pin.urls[0] for pin in chaos_seed.headers_pins(ARCH)),
    ]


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


def test_a_fill_whose_download_leaves_a_file_of_no_name_does_not_verify(tmp_path):
    out = tmp_path / "out"
    guest_files.fill(Fill(out, leaves="stray.tmp"), out, architecture=ARCH)
    found = guest_files.problems(out, ARCH)
    assert "stray.tmp is none of the files of this checkout's names" in found
    assert not any("is in the directory and not in the manifest" in line for line in found)


@pytest.mark.parametrize("failing", ["build_busybox_guest_images", "busybox.sh", "chaos.sh"])
def test_a_download_that_fails_stops_the_fill_and_leaves_no_manifest(tmp_path, failing):
    out = tmp_path / "out"
    with pytest.raises(BedError, match="failed"):
        guest_files.fill(Fill(out, fail_on=failing), out, architecture=ARCH)
    assert not (out / MANIFEST_FILE).exists()
    assert guest_files.problems(out, ARCH) == [
        f"{out / MANIFEST_FILE} is missing: the fill did not finish"
    ]


@pytest.mark.parametrize("trouble", ["gone", "changed"])
def test_a_headers_package_the_archive_no_longer_has_comes_from_launchpad(tmp_path, trouble):
    out = tmp_path / "out"
    shell = Fill(out, **{trouble: "archive.ubuntu.com"})
    guest_files.fill(shell, out, architecture=ARCH)
    pins = chaos_seed.headers_pins(ARCH)
    assert _headers_calls(shell) == [url for pin in pins for url in pin.urls]
    guest_files.verify(out, ARCH)


@pytest.mark.parametrize("trouble", ["gone", "changed"])
def test_a_headers_package_that_no_place_has_stops_the_fill_and_names_each_place(tmp_path, trouble):
    out = tmp_path / "out"
    with pytest.raises(BedError, match=f"{HEADERS[0]} cannot be downloaded") as refused:
        guest_files.fill(Fill(out, **{trouble: "://"}), out, architecture=ARCH)
    assert all(url in str(refused.value) for url in chaos_seed.headers_pins(ARCH)[0].urls)
    assert not (out / HEADERS[0]).exists()
    assert not (out / MANIFEST_FILE).exists()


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


def test_a_manifest_is_what_a_fill_writes_for_the_records_it_holds(whole):
    text = (whole / MANIFEST_FILE).read_bytes()
    lines = text.decode().splitlines()
    assert (
        text
        == guest_files.render_manifest(dict(line.split("  ", 1)[::-1] for line in lines)).encode()
    )


@pytest.mark.parametrize(
    "damage",
    [
        lambda text: text.rstrip("\n"),
        lambda text: text.replace("\n", "\r\n"),
        lambda text: text + text.splitlines()[0] + "\n",
        lambda text: "".join(reversed(text.splitlines(keepends=True))),
    ],
    ids=["no-final-newline", "crlf", "duplicate-record", "unsorted"],
)
def test_a_manifest_that_is_not_the_text_a_fill_writes_is_refused(whole, damage):
    path = whole / MANIFEST_FILE
    path.write_bytes(damage(path.read_text()).encode())
    _says(whole, "is not what a fill writes for the records it holds")


@pytest.mark.parametrize("name", [MANIFEST_FILE, NAMES_FILE])
def test_a_file_that_is_not_text_is_a_mismatch_that_names_it(whole, name):
    (whole / name).write_bytes((whole / name).read_bytes() + b"\xff\xfe")
    _says(whole, f"{whole / name} is not UTF-8 text")


def test_a_file_that_is_in_the_directory_and_not_in_the_manifest_is_named(whole):
    (whole / "left-over.part").write_bytes(b"x")
    _says(whole, "left-over.part is in the directory and not in the manifest")


def test_the_manifest_records_none_of_the_fills_own_two_files(whole):
    path = whole / MANIFEST_FILE
    records = dict(line.split("  ", 1)[::-1] for line in path.read_text().splitlines())
    records[NAMES_FILE] = guest_files.sha256_of(whole / NAMES_FILE)
    path.write_text(guest_files.render_manifest(records))
    _says(whole, f"{NAMES_FILE} is none of the files of this checkout's names")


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


@pytest.mark.parametrize("name", [IMAGE, TARBALL, "busybox-1.21.1-i686", *HEADERS])
def test_a_pinned_file_that_is_another_file_is_refused_even_when_the_manifest_agrees(whole, name):
    (whole / name).write_bytes(b"another file entirely")
    _write_manifest(whole)
    _says(whole, f"{name} is not the pinned file")


def test_the_headers_are_given_to_the_installer_only_as_the_pinned_files(whole):
    assert guest_files.headers(whole, ARCH) == [whole / name for name in HEADERS]
    (whole / HEADERS[1]).write_bytes(b"another package")
    with pytest.raises(BedError, match=f"{HEADERS[1]} is not the pinned file"):
        guest_files.headers(whole, ARCH)
    (whole / HEADERS[0]).unlink()
    with pytest.raises(BedError, match=f"{HEADERS[0]} is missing"):
        guest_files.headers(whole, ARCH)


def test_the_headers_verb_prints_paths_or_nothing_and_a_red_exit(whole, monkeypatch, capsys):
    monkeypatch.setattr(guest_files.base_images, "machine_architecture", lambda: ARCH)
    asked = ["headers", "--dir", str(whole)]
    assert guest_files.main(asked) == 0
    assert capsys.readouterr().out.splitlines() == [str(whole / name) for name in HEADERS]
    (whole / HEADERS[1]).write_bytes(b"another package")
    assert guest_files.main(asked) == 1
    assert capsys.readouterr().out == ""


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


def test_the_guest_table_has_a_release_for_every_guest_in_its_order():
    assert [r.version for r in builder.artifact_releases()] == [
        g.version for g in builder.GUEST_TABLE
    ]


def _failing_fetch(release, target):
    raise AssertionError(f"{release.filename} was fetched")


def test_a_build_from_the_directory_takes_each_binary_from_it_and_fetches_none(
    tmp_path, monkeypatch
):
    pins = {}
    for release in builder.artifact_releases():
        (tmp_path / release.filename).write_bytes(_bytes_of(release.filename))
        pins[release.filename] = _sha(_bytes_of(release.filename))
    pins_file = tmp_path / "pins.json"
    pins_file.write_text(json.dumps(pins))
    monkeypatch.setattr(busybox_fixture, "_PINS", pins_file)
    monkeypatch.setattr(busybox_fixture, "_fetch", _failing_fetch)
    monkeypatch.setenv("OTTO_BUSYBOX_CACHE", str(tmp_path / "empty-cache"))
    for release in builder.artifact_releases():
        assert builder.seeded_binary(tmp_path, release) == tmp_path / release.filename
    assert not (tmp_path / "empty-cache").exists(), "nothing was written to the cache"


def test_a_build_from_the_directory_that_lacks_a_binary_fails_naming_it_and_fetches_none(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(busybox_fixture, "_fetch", _failing_fetch)
    first = builder.artifact_releases()[0]
    status = builder.main(
        [
            *("--dest", str(tmp_path / "d"), "--kernel-module", str(tmp_path / "k")),
            *("--dropbear", str(tmp_path / "db"), "--dropbear-host-key", str(tmp_path / "key")),
            *("--seed", str(tmp_path)),
        ]
    )
    assert status == 2
    assert f"{tmp_path / first.filename} is missing from the guest-files directory" in (
        capsys.readouterr().err
    )


def test_a_build_from_the_directory_refuses_a_binary_that_is_not_its_pin(tmp_path, monkeypatch):
    release = builder.artifact_releases()[0]
    (tmp_path / release.filename).write_bytes(b"another file")
    pins_file = tmp_path / "pins.json"
    pins_file.write_text(json.dumps({release.filename: _sha(b"the pinned file")}))
    monkeypatch.setattr(busybox_fixture, "_PINS", pins_file)
    monkeypatch.setattr(busybox_fixture, "_fetch", _failing_fetch)
    with pytest.raises(builder.BusyBoxDriftError, match="hash mismatch"):
        builder.seeded_binary(tmp_path, release)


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
    for script in guest_files.RECIPE:
        assert (guest_files.GUESTS / script).is_file(), script
    for script, listed in guest_files.RECIPE.items():
        functions = _functions(
            "\n".join(
                (guest_files.GUESTS / name).read_text() for name in guest_files.recipe_files(script)
            )
        )
        assert set(listed) <= set(functions), script
        downloading = {
            name
            for name, text in functions.items()
            if any(word in text for word in ("curl -", "apt-get download", "apt-cache"))
        }
        assert downloading <= set(listed), (script, sorted(downloading - set(listed)))


DEB_NAMES = (
    "linux-image-6.8.0-51-generic_6.8.0-51.52_amd64.deb",
    "linux-modules-6.8.0-51-generic_6.8.0-51.52_amd64.deb",
    "libcrypt-dev_1%3a4.4.36-4build1_amd64.deb",
    "libcrypt1_1%3a4.4.36-4build1_amd64.deb",
)
"""Names as ``apt-get download`` writes them (an epoch's colon is ``%3a``)."""


def test_the_shells_own_selection_finds_each_deb_the_python_patterns_accept(tmp_path):
    """The deb patterns are spelled in ``guest_files.py`` and in ``busybox.sh``: one deb of each
    pattern is in a directory, and the script's functions must take exactly those."""
    assert [len([n for n in DEB_NAMES if fnmatchcase(n, p)]) for p in APT_FILES] == [1, 1, 1, 1]
    seed = tmp_path / "seed"
    seed.mkdir()
    for name in DEB_NAMES:
        (seed / name).write_bytes(b"")
    functions = _functions((guest_files.GUESTS / "busybox.sh").read_text())
    program = "\n".join(
        [
            'bed_fail() { echo "$*" >&2; exit 1; }',
            (guest_files.GUESTS / "_seed.sh").read_text(),
            'guest_seed_take() { echo "took $1"; }',
            functions["busybox_seed_kernel_debs"],
            functions["busybox_seed_libcrypt_debs"],
            f"GUEST_SEED={seed}",
            "busybox_seed_kernel_debs",
            'echo "kernel $KVER"',
            "busybox_seed_libcrypt_debs",
        ]
    )
    done = subprocess.run(
        ["bash", "-c", program], capture_output=True, text=True, check=False, cwd=tmp_path
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == [
        f"took {DEB_NAMES[0]}",
        f"took {DEB_NAMES[1]}",
        "kernel 6.8.0-51-generic",
        f"took {DEB_NAMES[2]}",
        f"took {DEB_NAMES[3]}",
    ]


def test_the_manifests_name_is_the_one_the_seed_functions_read():
    text = (guest_files.GUESTS / "_seed.sh").read_text()
    assert f"GUEST_SEED_MANIFEST={MANIFEST_FILE}\n" in text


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
