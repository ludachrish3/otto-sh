"""The guests' downloads kept as a directory (``scripts/bed/guest_files.py``).

Nothing here downloads: the pins are replaced by those of small fake files, the fill goes through
the one ``Shell`` seam to a stand-in that writes what each command would, and every way a directory
can be wrong is made by changing a whole one.
"""

import dataclasses
import hashlib
import http.client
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
from scripts.bed import guest_files, kernel_headers, runner_bed
from scripts.bed.guest_files import APT_FILES, MANIFEST_FILE, NAMES_FILE
from scripts.bed.runner_bed import BedError
from tests._fixtures import busybox as busybox_fixture
from tests._fixtures import kmodcov_guests
from tests._fixtures.kmodcov_image_config import image_checks
from tests._fixtures.kmodcov_toolchain import guest_toolchain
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
    assert limits == [kernel_headers.DOWNLOAD_LIMIT_S] * len(HEADERS)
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


# --- one old kernel's files ----------------------------------------------------------------

KERNELS = tuple(kmodcov_guests.load_guest_recipe()["kernels"])
KERNEL = "kg313-64"
DEBS_OF = CHECKOUT_ROOT / "scripts" / "kmodcov_guests" / "toolchains"


def _kernel_files(kernel: str) -> "dict[str, str]":
    """What decides the files of *kernel*: each name's kind, by the real pins."""
    return {entry.name: entry.kind for entry in guest_files.entries(kernel=kernel)}


@pytest.mark.parametrize("kernel", KERNELS)
def test_a_kernels_files_are_its_guests_trees_and_compilers_and_nothing_else(kernel):
    guests = kmodcov_guests.guests_of_kernel(kernel)
    word = kmodcov_guests.word_of(kernel)
    assets = {f"initramfs-{word}.cpio.gz"}
    for gid in guests:
        assets |= {f"{gid}.bzImage", f"{gid}-buildtree.tar.xz", f"{gid}-config"}
    found = guest_files.entries(kernel=kernel)
    assert len({entry.name for entry in found}) == len(found), "each file once"
    assert {entry.name for entry in found if entry.kind == "asset"} == assets
    inputs = {entry.name for entry in found if entry.kind == "input"}
    assert {entry.kind for entry in found} == {"asset", "input"}
    column = guest_toolchain(kernel).module_column
    assert guest_toolchain(guests[-1]).module_column == column, "one column for every variant"
    clang = {name for name in inputs if "_21.1.8" in name}
    rest = inputs - clang
    assert len(clang) == 9
    if column == "2.6.32":
        assert len(rest) == 9
        assert not any("docker" in name for name in rest)
    else:
        debs = (DEBS_OF / f"{column.removesuffix('-gnu')}.debs").read_text().splitlines()
        sums = {line.split()[1] for line in debs if line and not line.startswith("#")}
        pins = kmodcov_guests.load_pins()["inputs"]
        base = {name for name in rest if name.endswith(".docker.tar.xz")}
        assert len(base) == 1
        assert {pins[name] for name in rest - base} == sums


@pytest.mark.parametrize("kernel", KERNELS)
def test_every_file_of_a_kernel_has_the_pin_and_the_release_the_pin_file_gives_it(kernel):
    pins = kmodcov_guests.load_pins()
    for entry in guest_files.entries(kernel=kernel):
        section = {"asset": "assets", "input": "inputs"}[entry.kind]
        assert entry.pin == pins[section][entry.name]
        (url,) = entry.urls
        assert url.startswith("https://github.com/ludachrish3/otto-sh/releases/download/ci-assets-")
        assert url.endswith(f"/{entry.name}")


def test_a_kernel_asks_for_no_file_of_the_other_guests():
    others = {entry.name for entry in guest_files.entries(ARCH)}
    for kernel in KERNELS:
        names = set(_kernel_files(kernel))
        assert not names & others
        assert not any("busybox" in n or "cloudimg" in n or "headers" in n for n in names)


def test_the_twin_of_a_kernel_that_has_one_brings_its_own_tree():
    twins = [gid for k in KERNELS for gid in kmodcov_guests.guests_of_kernel(k) if "-gcov" in gid]
    assert twins
    for twin in twins:
        assert f"{twin}-buildtree.tar.xz" in _kernel_files(twin.removesuffix("-gcov"))


@pytest.mark.parametrize("arch", ["amd64", "arm64"])
def test_the_other_guests_names_hold_their_files_and_nothing_of_a_kernel(arch):
    """Their cache key is the hash of this text: one line more would refill every other lane."""
    lines = guest_files.names(arch)
    assert sorted("\t".join(line.split("\t")[:2]) for line in lines) == sorted(
        [
            *(f"busybox\t{release.filename}" for release in builder.artifact_releases()),
            f"dropbear\t{TARBALL}",
            f"chaos-image\t{chaos_seed.image_pin(arch).filename}",
            *(f"headers\t{pin.filename}" for pin in chaos_seed.headers_pins(arch)),
            *(f"apt\t{pattern}" for pattern in APT_FILES),
            *(f"recipe\t{script}" for script in guest_files.RECIPE),
            f"layout\t{guest_files.LAYOUT}",
        ]
    )
    assert guest_files.names(arch, kernel="") == lines


def test_each_kernel_has_names_of_its_own():
    texts = {guest_files._names_text(kernel=kernel) for kernel in KERNELS}
    assert len(texts) == len(KERNELS)
    for kernel in KERNELS:
        lines = guest_files.names(kernel=kernel)
        assert lines == sorted(lines)
        assert f"kernel\t{kernel}" in lines
        assert not any(line.startswith("recipe\t") for line in lines), "no guest script fetches"


@pytest.mark.parametrize("name", ["kg313-64-plain", "busybox", "../x"])
def test_a_name_that_is_no_kernel_is_refused(name):
    with pytest.raises(BedError, match="is not a kernel"):
        guest_files.names(kernel=name)


@pytest.fixture
def served(monkeypatch) -> "list[str]":
    """The releases, each file the bytes of ``_bytes_of`` and pinned to them; the URLs asked."""
    pins = kmodcov_guests.load_pins()
    real_names = {pin: name for name, pin in pins["inputs"].items()}
    for section in ("assets", "inputs"):
        pins[section] = {name: _sha(_bytes_of(name)) for name in pins[section]}
    asked: "list[str]" = []

    def download(url: str, dest: Path) -> None:
        asked.append(url)
        dest.write_bytes(_bytes_of(url.rsplit("/", 1)[1]))

    monkeypatch.setattr(kmodcov_guests, "_load_pins", lambda: pins)
    # The provision script still states a deb by its real pin.
    monkeypatch.setattr(kmodcov_guests, "input_named", real_names.__getitem__)
    monkeypatch.setattr(kmodcov_guests, "_download", download)
    return asked


def test_a_kernels_fill_fetches_each_file_once_from_its_release_and_verifies(served, tmp_path):
    out = tmp_path / "out"
    shell = Fill(out)
    guest_files.fill(shell, out, kernel=KERNEL)
    assert shell.calls == [], "no guest script, no apt and nothing as root"
    wanted = guest_files.entries(kernel=KERNEL)
    assert sorted(served) == sorted(url for entry in wanted for url in entry.urls)
    assert {path.name for path in out.iterdir()} == {
        *(entry.name for entry in wanted),
        NAMES_FILE,
        MANIFEST_FILE,
    }
    guest_files.verify(out, kernel=KERNEL)


@pytest.mark.parametrize("kernel", KERNELS)
def test_what_the_tests_read_about_each_guest_is_there_with_downloads_off(
    served, tmp_path, monkeypatch, kernel
):
    """The lanes read a guest's configuration in the middle of a run."""
    monkeypatch.setattr(
        kmodcov_guests, "_download", lambda url, dest: dest.write_bytes(_config_or_bytes(url))
    )
    pins = kmodcov_guests._load_pins()
    for name in pins["assets"]:
        pins["assets"][name] = _sha(_config_or_bytes(name))
    out = tmp_path / "out"
    guest_files.fill(Fill(out), out, kernel=kernel)
    monkeypatch.setattr(kmodcov_guests, "_download", lambda url, dest: pytest.fail(url))
    monkeypatch.setenv(kmodcov_guests.CACHE_VARIABLE, str(out))
    monkeypatch.setenv("OTTO_KMODCOV_NO_PULL", "1")
    for gid in kmodcov_guests.guests_of_kernel(kernel):
        assert image_checks(gid).sysrq


def _config_or_bytes(url: str) -> bytes:
    name = url.rsplit("/", 1)[-1]
    return b"CONFIG_MAGIC_SYSRQ=y\n" if name.endswith("-config") else _bytes_of(name)


# A directory the cache gave back, damaged or not.


@pytest.fixture
def kept(served, tmp_path) -> Path:
    """A whole directory of KERNEL's files; what ``served`` noted is forgotten."""
    out = tmp_path / "out"
    guest_files.fill(Fill(out), out, kernel=KERNEL)
    served.clear()
    return out


def test_a_whole_directory_is_kept_as_it_is_and_nothing_is_said(kept, served, capsys):
    before = {path.name: path.stat().st_ino for path in kept.iterdir() if path.name != NAMES_FILE}
    del before[MANIFEST_FILE]
    assert guest_files.main(["fill", "--kernel", KERNEL, "--out", str(kept), "--entry", "k"]) == 0
    assert served == []
    assert {name: (kept / name).stat().st_ino for name in before} == before
    assert capsys.readouterr().out == ""
    guest_files.verify(kept, kernel=KERNEL)


def test_a_damaged_directory_is_mended_and_the_cache_entry_to_delete_is_named(kept, served, capsys):
    changed, gone, half = (
        f"{KERNEL}.bzImage",
        f"{KERNEL}-config",
        "ubuntu-14.04-amd64.docker.tar.xz",
    )
    (kept / changed).write_bytes(b"other")
    (kept / gone).unlink()
    (kept / half).write_bytes(_bytes_of(half)[:5])
    (kept / f"{gone}.0123abcd.part").write_bytes(b"x")
    (kept / MANIFEST_FILE).write_bytes(b"\xff")
    (kept / NAMES_FILE).write_text("other\n")
    args = ["fill", "--kernel", KERNEL, "--out", str(kept), "--entry", "kmodcov-files-key"]
    assert guest_files.main(args) == 0
    assert sorted(url.rsplit("/", 1)[1] for url in served) == sorted([changed, gone, half])
    guest_files.verify(kept, kernel=KERNEL)
    (warning,) = capsys.readouterr().out.splitlines()
    assert warning.startswith("::warning::"), "one line, or GitHub shows only the first"
    assert "kmodcov-files-key" in warning
    for name in (changed, gone, half, NAMES_FILE, MANIFEST_FILE):
        assert name in warning
    assert _sha(b"other") in warning


def test_a_first_fill_has_nothing_to_warn_of(served, tmp_path, capsys):
    args = ["fill", "--kernel", KERNEL, "--out", str(tmp_path / "new"), "--entry", ""]
    assert guest_files.main(args) == 0
    assert "::warning::" not in capsys.readouterr().out


@pytest.mark.parametrize("there", [True, False])
def test_a_cache_entry_that_gives_back_nothing_is_filled_and_named(served, tmp_path, capsys, there):
    out = tmp_path / "out"
    if there:
        out.mkdir()
    args = ["fill", "--kernel", KERNEL, "--out", str(out), "--entry", "kmodcov-files-key"]
    assert guest_files.main(args) == 0
    guest_files.verify(out, kernel=KERNEL)
    (warning,) = capsys.readouterr().out.splitlines()
    assert warning.startswith("::warning::")
    assert "kmodcov-files-key" in warning
    assert f"{KERNEL}.bzImage" in warning


def _state(directory: Path) -> "dict[str, tuple[int, int, bytes]]":
    """Every file under *directory*: which one it is, when it was written and what it holds."""
    return {
        str(path.relative_to(directory)): (
            path.stat().st_ino,
            path.stat().st_mtime_ns,
            path.read_bytes(),
        )
        for path in directory.rglob("*")
        if path.is_file()
    }


def _refused_untouched(out: Path, capsys, *named: str) -> None:
    before = _state(out)
    assert guest_files.main(["fill", "--kernel", KERNEL, "--out", str(out), "--entry", "k"]) == 1
    told = capsys.readouterr()
    assert told.out == ""
    assert "nothing was changed" in told.err
    for said in named:
        assert said in told.err
    assert _state(out) == before


def test_a_directory_with_a_file_nobody_asked_for_is_refused_as_it_is(kept, served, capsys):
    """It may be somebody's own: the damage beside the stranger is left alone too."""
    (kept / "mine").write_bytes(b"x")
    (kept / f"{KERNEL}.bzImage").write_bytes(b"other")
    (kept / f"{KERNEL}-config.0123abcd.part").write_bytes(b"half")
    (kept / MANIFEST_FILE).write_bytes(b"old")
    _refused_untouched(kept, capsys, "1 name ", "mine")
    assert served == []


@pytest.mark.parametrize("by", ["itself", "a link"])
def test_the_cache_that_every_checkout_shares_is_refused_as_it_is(served, tmp_path, capsys, by):
    """It holds every kernel's files, so all of this one's are there too."""
    shared = tmp_path / "kmodcov-guests"
    shared.mkdir()
    pins = kmodcov_guests.load_pins()
    everything = [*pins["assets"], *pins["inputs"]]
    for name in everything:
        (shared / name).write_bytes(_bytes_of(name))
    strangers = set(everything) - set(_kernel_files(KERNEL))
    assert len(strangers) > 300, "premise"
    out = shared
    if by == "a link":
        out = tmp_path / "link"
        out.symlink_to(shared)
    _refused_untouched(out, capsys, f"{len(strangers)} names ", min(strangers), "...")
    assert max(strangers) not in _refusal(shared), "the first few, not all"
    assert len(_state(shared)) == len(everything)
    assert served == []


def _refusal(out: Path) -> str:
    with pytest.raises(BedError) as refused:
        guest_files.fill(Fill(out), out, kernel=KERNEL)
    return str(refused.value)


def test_another_kernels_directory_is_refused_as_it_is(served, tmp_path, capsys):
    out = tmp_path / "out"
    guest_files.fill(Fill(out), out, kernel="kg44-64")
    served.clear()
    _refused_untouched(out, capsys, min(set(_kernel_files("kg44-64")) - set(_kernel_files(KERNEL))))
    assert served == []
    guest_files.verify(out, kernel="kg44-64")


@pytest.mark.parametrize(
    "name", [f"{KERNEL}.bzImage", NAMES_FILE, MANIFEST_FILE, f"{KERNEL}.bzImage.0123abcd.part"]
)
def test_a_directory_of_a_files_name_is_refused_as_it_is(kept, capsys, name):
    (kept / name).unlink(missing_ok=True)
    (kept / name).mkdir()
    (kept / name / "mine").write_bytes(b"x")
    _refused_untouched(kept, capsys, name)


@pytest.mark.parametrize(
    "name", ["other.0123abcd.part", f"{KERNEL}.bzImage.part", f"{KERNEL}.bzImage.mine.part"]
)
def test_only_the_part_of_a_file_it_wants_is_known(kept, capsys, name):
    (kept / name).write_bytes(b"x")
    _refused_untouched(kept, capsys, name)


def test_a_fill_that_was_stopped_in_its_first_file_is_taken_up_again(served, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    first = guest_files.entries(kernel=KERNEL)[0].name
    (out / f"{first}.{'0123abcd' * 4}.part").write_bytes(b"half")
    guest_files.fill(Fill(out), out, kernel=KERNEL)
    assert not list(out.glob("*.part"))
    guest_files.verify(out, kernel=KERNEL)


def test_a_wanted_file_that_is_a_link_is_replaced_and_its_target_is_left(kept, tmp_path):
    mine = tmp_path / "mine"
    mine.write_bytes(b"mine")
    for name in (f"{KERNEL}.bzImage", NAMES_FILE, MANIFEST_FILE):
        (kept / name).unlink()
        (kept / name).symlink_to(mine)
    guest_files.fill(Fill(kept), kept, kernel=KERNEL)
    assert mine.read_bytes() == b"mine"
    guest_files.verify(kept, kernel=KERNEL)


@pytest.mark.parametrize("kernel", [KERNEL, ""])
@pytest.mark.parametrize("below", ["", "deeper"])
def test_an_out_that_is_a_file_is_refused_with_a_message(served, tmp_path, capsys, kernel, below):
    (tmp_path / "file").write_text("mine")
    out = tmp_path / "file" / below
    assert guest_files.main(["fill", "--kernel", kernel, "--out", str(out)]) == 1
    assert f"{out} cannot be a directory" in capsys.readouterr().err
    assert (tmp_path / "file").read_text() == "mine"


def test_a_mend_that_fails_leaves_no_directory_that_looks_whole(kept, monkeypatch):
    def broken(url: str, dest: Path) -> None:
        raise http.client.IncompleteRead(b"x")

    (kept / f"{KERNEL}.bzImage").unlink()
    monkeypatch.setattr(kmodcov_guests, "_download", broken)
    with pytest.raises(BedError, match=rf"{KERNEL}\.bzImage from https://"):
        guest_files.fill(Fill(kept), kept, kernel=KERNEL)
    assert not (kept / MANIFEST_FILE).exists()


def test_the_other_guests_fill_still_needs_a_new_directory(whole):
    with pytest.raises(BedError, match="is not empty"):
        guest_files.fill(Fill(whole), whole, architecture=ARCH)


def test_a_directory_of_one_kernel_is_none_of_another_nor_of_the_other_guests(served, tmp_path):
    out = tmp_path / "out"
    guest_files.fill(Fill(out), out, kernel=KERNEL)
    for other in ({"kernel": "kg44-64"}, {"architecture": ARCH}):
        with pytest.raises(BedError, match="does not list the names of this checkout"):
            guest_files.verify(out, **other)


def test_a_wrong_file_of_a_kernel_is_refused_with_both_sums_even_if_the_manifest_agrees(
    served, tmp_path
):
    out = tmp_path / "out"
    guest_files.fill(Fill(out), out, kernel=KERNEL)
    name = f"{KERNEL}-gcov-buildtree.tar.xz"
    (out / name).write_bytes(b"another tree")
    _write_manifest(out)
    with pytest.raises(BedError) as refused:
        guest_files.verify(out, kernel=KERNEL)
    for said in (name, _sha(b"another tree"), _sha(_bytes_of(name))):
        assert said in str(refused.value)


def test_a_missing_file_of_a_kernel_is_named_with_the_sum_it_should_have(served, tmp_path):
    out = tmp_path / "out"
    guest_files.fill(Fill(out), out, kernel=KERNEL)
    name = f"{KERNEL}.bzImage"
    (out / name).unlink()
    _write_manifest(out)
    with pytest.raises(BedError) as refused:
        guest_files.verify(out, kernel=KERNEL)
    assert f"{name}: 0 files match it, not one (pinned sha256 {_sha(_bytes_of(name))})" in str(
        refused.value
    )


@pytest.mark.parametrize("trouble", ["other bytes", "no answer"])
def test_a_kernels_download_that_fails_stops_the_fill_naming_the_file(
    served, tmp_path, monkeypatch, trouble
):
    def download(url: str, dest: Path) -> None:
        if trouble == "no answer":
            raise OSError("HTTP Error 404: Not Found")
        dest.write_bytes(b"other")

    monkeypatch.setattr(kmodcov_guests, "_download", download)
    out = tmp_path / "out"
    with pytest.raises(BedError, match=rf"{KERNEL}\.bzImage"):
        guest_files.fill(Fill(out), out, kernel=KERNEL)
    assert not (out / MANIFEST_FILE).exists()


def test_every_verb_of_the_command_line_takes_a_kernel(served, tmp_path, capsys):
    out = tmp_path / "out"
    assert guest_files.main(["names", "--kernel", KERNEL]) == 0
    assert capsys.readouterr().out == guest_files._names_text(kernel=KERNEL)
    assert guest_files.main(["fill", "--kernel", KERNEL, "--out", str(out)]) == 0
    assert guest_files.main(["verify", "--kernel", KERNEL, "--dir", str(out)]) == 0
    assert guest_files.main(["verify", "--kernel", "kg44-64", "--dir", str(out)]) == 1
    assert guest_files.main(["names", "--kernel", "no-such-kernel"]) == 1
    assert "is not a kernel" in capsys.readouterr().err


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
    monkeypatch.setattr(
        guest_files,
        "fill",
        lambda shell, out, *, kernel: seen.append((type(shell), out, kernel)) or [],
    )
    assert guest_files.main(["fill", "--out", str(tmp_path / "x")]) == 0
    assert seen == [(runner_bed.RealShell, tmp_path / "x", "")]

    def refuse(shell, out, *, kernel):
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
