"""The kernel headers of the module guests, unpacked (``scripts/bed/kernel_headers.py``).

Nothing here downloads and no real ``dpkg-deb`` runs: the pins are those of small fake files and a
fake ``dpkg-deb`` on ``PATH`` writes the tree a real one would, so the unpacking, the locking and
the renaming are the module's own.
"""

import ast
import hashlib
import multiprocessing
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from otto.utils import wait_for
from scripts import render_chaos_guest_seed as chaos_seed
from scripts.bed import common, kernel_headers
from scripts.bed.common import BedError
from tests._fixtures.paths import CHECKOUT_ROOT

ARCH = "amd64"
RELEASE = chaos_seed.IMAGE_KERNEL_RELEASE
COMMON_RELEASE = RELEASE.removesuffix("-generic")

FAKE_DPKG_DEB = """#!/bin/bash
# dpkg-deb -x PACKAGE DIRECTORY, as far as the tests look: it writes what the real one would for
# the headers packages of the pins, logs each call, can fail on the Nth call, and can stop in the
# middle of its first unpack until a writer opens the FIFO it was told of.
set -eu
[ "$1" = "-x" ] || exit 64
package=$2
dest=$3
echo "$package" >> "$FAKE_LOG"
calls=$(wc -l < "$FAKE_LOG")
if [ -n "${FAKE_FAIL_ON:-}" ] && [ "$calls" = "$FAKE_FAIL_ON" ]; then
    echo "dpkg-deb: error: the archive is cut off" >&2
    mkdir -p "$dest/usr/src/half"
    exit 2
fi
if [ -n "${FAKE_HOLD:-}" ] && [ "$calls" = 1 ]; then
    : > "$FAKE_HOLD.started"
    mkdir -p "$dest/usr/src/half"
    : < "$FAKE_HOLD"
fi
case "$package" in
*_all.deb)
    mkdir -p "$dest/usr/src/linux-headers-FAKE_COMMON/include"
    ;;
*)
    tree="$dest/usr/src/linux-headers-FAKE_RELEASE"
    mkdir -p "$tree"
    : > "$tree/Makefile"
    [ -n "${FAKE_NO_CONFIG:-}" ] || : > "$tree/.config"
    ln -s ../linux-headers-FAKE_COMMON "$tree/common"
    ;;
esac
"""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Cache:
    """A cache directory, a source directory of fake packages, and a fake ``dpkg-deb`` on PATH."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.cache = tmp_path / "cache"
        self.source = tmp_path / "source"
        self.source.mkdir()
        self.log = tmp_path / "dpkg.log"
        self.log.touch()
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "dpkg-deb"
        fake.write_text(
            FAKE_DPKG_DEB.replace("FAKE_COMMON", COMMON_RELEASE).replace("FAKE_RELEASE", RELEASE)
        )
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        monkeypatch.setenv("XDG_CACHE_HOME", str(self.cache))
        monkeypatch.setenv("FAKE_LOG", str(self.log))
        for name in ("FAKE_FAIL_ON", "FAKE_HOLD", "FAKE_NO_CONFIG"):
            monkeypatch.delenv(name, raising=False)
        self.monkeypatch = monkeypatch
        self.fill(1)

    def fill(self, generation: int) -> None:
        """Make the source's packages, one generation of them, and have the pins be theirs."""
        pins = []
        for real in chaos_seed.headers_pins(ARCH):
            data = f"{real.filename} generation {generation}".encode()
            (self.source / real.filename).write_bytes(data)
            pins.append(chaos_seed.HeadersPin(real.filename, _sha(data), real.urls))
        self.monkeypatch.setattr(chaos_seed, "headers_pins", lambda arch: tuple(pins))
        self.pins = tuple(pins)

    @property
    def calls(self) -> "list[str]":
        return self.log.read_text().splitlines()


@pytest.fixture
def cache(tmp_path, monkeypatch):
    return Cache(tmp_path, monkeypatch)


def _whole(tree: Path) -> bool:
    return (tree / "Makefile").is_file() and (tree / ".config").is_file()


def _siblings(cache: Cache, root: Path) -> "list[str]":
    return (
        sorted(
            path.name
            for path in (cache.cache / "otto-bed").iterdir()
            if not path.name.endswith(".lock")
        )
        if (cache.cache / "otto-bed").is_dir()
        else []
    )


# ---- the names ------------------------------------------------------------------------------


def test_the_root_is_in_the_cache_by_architecture_and_the_pins_and_nothing_is_made(cache):
    root = kernel_headers.headers_root(ARCH)
    digest = hashlib.sha256("".join(pin.sha256 for pin in cache.pins).encode()).hexdigest()
    assert root == cache.cache / "otto-bed" / f"kernel-headers-{ARCH}-{digest[:12]}"
    assert not cache.cache.exists(), "a name is not a directory"
    assert kernel_headers.build_tree(ARCH) == root / "usr/src" / f"linux-headers-{RELEASE}"
    assert not cache.cache.exists()


def test_the_cache_is_the_home_one_when_the_variable_is_unset(cache, monkeypatch, tmp_path):
    monkeypatch.delenv("XDG_CACHE_HOME")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert kernel_headers.headers_root(ARCH).parent == tmp_path / "home" / ".cache" / "otto-bed"


def test_the_architecture_defaults_to_the_machines_and_a_changed_pin_is_another_root(
    cache, monkeypatch
):
    monkeypatch.setattr(kernel_headers, "machine_architecture", lambda: ARCH)
    first = kernel_headers.headers_root()
    assert first == kernel_headers.headers_root(ARCH)
    assert kernel_headers.headers_root("arm64") != first
    cache.fill(2)
    assert kernel_headers.headers_root(ARCH) != first


# ---- ensure ---------------------------------------------------------------------------------


def test_ensure_unpacks_both_packages_into_one_tree_and_a_second_call_runs_nothing(cache):
    tree = kernel_headers.ensure(cache.source, ARCH)
    assert tree == kernel_headers.build_tree(ARCH)
    assert _whole(tree)
    assert (tree.parent / f"linux-headers-{COMMON_RELEASE}").is_dir()
    assert [Path(call).name for call in cache.calls] == [pin.filename for pin in cache.pins]
    assert kernel_headers.ensure(cache.source, ARCH) == tree
    assert kernel_headers.ensure(None, ARCH) == tree, "a root that is there needs no source"
    assert len(cache.calls) == 2
    assert _siblings(cache, tree) == [kernel_headers.headers_root(ARCH).name]


def test_the_tree_is_readable_by_anyone_whatever_the_umask(cache):
    old = os.umask(0o077)
    try:
        root = kernel_headers.build_tree(ARCH)
        kernel_headers.ensure(cache.source, ARCH)
    finally:
        os.umask(old)
    assert stat.S_IMODE(kernel_headers.headers_root(ARCH).stat().st_mode) & 0o055 == 0o055
    assert root.is_dir()


def test_a_failure_in_the_second_unpack_leaves_no_root_and_the_next_call_succeeds(
    cache, monkeypatch
):
    monkeypatch.setenv("FAKE_FAIL_ON", "2")
    with pytest.raises(BedError, match="dpkg-deb"):
        kernel_headers.ensure(cache.source, ARCH)
    assert not kernel_headers.headers_root(ARCH).exists()
    assert _siblings(cache, kernel_headers.headers_root(ARCH)) == []
    monkeypatch.delenv("FAKE_FAIL_ON")
    assert _whole(kernel_headers.ensure(cache.source, ARCH))


def test_a_tree_without_its_configuration_is_never_the_root(cache, monkeypatch):
    monkeypatch.setenv("FAKE_NO_CONFIG", "1")
    with pytest.raises(BedError, match=r"\.config"):
        kernel_headers.ensure(cache.source, ARCH)
    assert not kernel_headers.headers_root(ARCH).exists()
    assert _siblings(cache, kernel_headers.headers_root(ARCH)) == []


def test_a_source_file_that_is_not_its_pin_is_refused_by_name_before_anything_runs(cache):
    victim = cache.pins[1].filename
    (cache.source / victim).write_bytes(b"another package")
    with pytest.raises(BedError, match=victim):
        kernel_headers.ensure(cache.source, ARCH)
    assert cache.calls == []
    assert not kernel_headers.headers_root(ARCH).exists()


def test_a_source_that_lacks_a_file_is_refused_by_name(cache):
    (cache.source / cache.pins[0].filename).unlink()
    with pytest.raises(BedError, match=f"{cache.pins[0].filename} is missing"):
        kernel_headers.ensure(cache.source, ARCH)


def test_a_dead_runs_leftovers_are_removed_and_a_changed_pin_is_unpacked_again(cache):
    root = kernel_headers.headers_root(ARCH)
    left = root.parent / f"{root.name}.stage-dead"
    left.mkdir(parents=True)
    (left / "half").write_text("x")
    kernel_headers.ensure(cache.source, ARCH)
    assert not left.exists()
    cache.fill(2)
    other = kernel_headers.headers_root(ARCH)
    assert other != root
    assert _whole(kernel_headers.ensure(cache.source, ARCH))
    assert root.is_dir()
    assert other.is_dir()


def test_packages_that_are_not_in_a_source_are_downloaded_from_the_pins(cache, monkeypatch):
    asked: "list[tuple[str, ...]]" = []
    real = kernel_headers.run_command

    def run(argv, timeout_s):
        if argv[0] != "curl":
            real(argv, timeout_s)
            return
        asked.append(tuple(argv))
        name = Path(argv[argv.index("-o") + 1])
        name.write_bytes((cache.source / name.name).read_bytes())

    monkeypatch.setattr(kernel_headers, "run_command", run)
    assert _whole(kernel_headers.ensure(None, ARCH))
    assert [call[-1] for call in asked] == [pin.urls[0] for pin in cache.pins]
    assert all(call[:2] == ("curl", "-fsSL") for call in asked)


def test_a_download_that_is_not_the_pin_tries_the_next_url_and_names_each_when_none_is(cache):
    pin = cache.pins[0]
    served = {pin.urls[0]: b"wrong", pin.urls[1]: (cache.source / pin.filename).read_bytes()}

    def run(argv, timeout_s):
        Path(argv[argv.index("-o") + 1]).write_bytes(served[argv[-1]])

    out = cache.source.parent / "out"
    out.mkdir()
    kernel_headers.download(pin, out, run)
    assert kernel_headers.pinned(out, pin) == out / pin.filename
    served[pin.urls[1]] = b"also wrong"
    with pytest.raises(BedError, match=f"{pin.filename} cannot be downloaded") as refused:
        kernel_headers.download(pin, out, run)
    assert all(url in str(refused.value) for url in pin.urls)
    assert not (out / pin.filename).exists()


def test_a_cache_variable_that_is_not_absolute_is_ignored(cache, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", "relative/cache")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert kernel_headers.headers_root(ARCH).parent == tmp_path / "home" / ".cache" / "otto-bed"
    monkeypatch.setenv("XDG_CACHE_HOME", "")
    assert kernel_headers.headers_root(ARCH).parent == tmp_path / "home" / ".cache" / "otto-bed"


def test_a_root_that_is_there_is_returned_from_a_cache_that_cannot_be_written(cache):
    tree = kernel_headers.ensure(cache.source, ARCH)
    parent = kernel_headers.headers_root(ARCH).parent
    Path(f"{kernel_headers.headers_root(ARCH)}.lock").unlink()  # a tree that was copied in
    parent.chmod(0o555)
    try:
        assert kernel_headers.ensure(None, ARCH) == tree
        assert len(cache.calls) == 2
    finally:
        parent.chmod(0o755)


def test_a_cache_that_cannot_be_made_is_an_error_naming_it_and_status_1(
    cache, monkeypatch, tmp_path, capsys
):
    (tmp_path / "file").write_text("not a directory")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "file" / "cache"))
    with pytest.raises(BedError, match="file"):
        kernel_headers.ensure(cache.source, ARCH)
    assert kernel_headers.main(["--from", str(cache.source)]) == 1
    captured = capsys.readouterr()
    assert captured.err.startswith("kernel_headers: ")
    assert str(tmp_path / "file") in captured.err
    assert captured.out == ""


def test_a_root_another_process_finished_before_the_rename_is_the_one_used(cache, monkeypatch):
    root = kernel_headers.headers_root(ARCH)
    real = kernel_headers.run_command
    other = {"done": False}

    def run(argv, timeout_s):
        real(argv, timeout_s)
        if not other["done"]:
            other["done"] = True
            tree = kernel_headers.build_tree(ARCH)
            tree.mkdir(parents=True)
            (tree / "Makefile").write_text("the other one's")
            (tree / ".config").write_text("the other one's")

    monkeypatch.setattr(kernel_headers, "run_command", run)
    assert kernel_headers.ensure(cache.source, ARCH) == kernel_headers.build_tree(ARCH)
    assert (kernel_headers.build_tree(ARCH) / "Makefile").read_text() == "the other one's"
    assert _siblings(cache, root) == [root.name]


def test_pinned_names_a_missing_file_and_a_file_that_is_not_its_pin(cache):
    pin = cache.pins[0]
    assert kernel_headers.pinned(cache.source, pin) == cache.source / pin.filename
    (cache.source / pin.filename).write_bytes(b"another package")
    with pytest.raises(BedError, match=f"{pin.filename} is not the pinned file"):
        kernel_headers.pinned(cache.source, pin)
    (cache.source / pin.filename).unlink()
    with pytest.raises(BedError, match=f"{pin.filename} is missing"):
        kernel_headers.pinned(cache.source, pin)


# ---- two processes --------------------------------------------------------------------------


def _child(source: str, result: str, marker: str) -> None:
    """Run ``ensure`` in a forked process; leave the tree it returned, or its error, in *result*."""
    import fcntl

    real = fcntl.flock

    def announce(handle, how):
        if marker:
            Path(marker).write_text("at the lock")
        return real(handle, how)

    fcntl.flock = announce  # type: ignore[assignment]
    try:
        tree = kernel_headers.ensure(Path(source), ARCH)
        Path(result).write_text(str(tree))
    except BaseException as exc:  # the test reads what the child saw
        Path(result).write_text(f"{type(exc).__name__}: {exc}")
        raise SystemExit(1) from exc


def test_two_processes_at_once_return_one_whole_tree_and_the_second_removes_nothing(
    cache, monkeypatch, tmp_path
):
    hold = tmp_path / "hold"
    os.mkfifo(hold)
    monkeypatch.setenv("FAKE_HOLD", str(hold))
    context = multiprocessing.get_context("fork")
    first = context.Process(target=_child, args=(str(cache.source), str(tmp_path / "r1"), ""))
    second = context.Process(
        target=_child,
        args=(str(cache.source), str(tmp_path / "r2"), str(tmp_path / "at-lock")),
    )
    first.start()
    wait_for(
        lambda: Path(f"{hold}.started").exists(),
        30,
        on_timeout="the first process never reached its unpack",
    )
    held = _siblings(cache, kernel_headers.headers_root(ARCH))
    assert len(held) == 1, "the first one's unpack is under way"
    assert ".stage-" in held[0]
    second.start()
    wait_for(
        (tmp_path / "at-lock").exists,
        30,
        on_timeout="the second process never asked for the lock",
    )
    assert _siblings(cache, kernel_headers.headers_root(ARCH)) == held, "it removed nothing of it"
    with hold.open("w") as release:  # the first process's unpack goes on at the first writer
        release.write("")
    first.join(60)
    second.join(60)
    assert (first.exitcode, second.exitcode) == (0, 0), (
        (tmp_path / "r1").read_text(),
        (tmp_path / "r2").read_text(),
    )
    tree = kernel_headers.build_tree(ARCH)
    assert (tmp_path / "r1").read_text() == (tmp_path / "r2").read_text() == str(tree)
    assert _whole(tree)
    assert len(cache.calls) == 2, "only the first unpacked"
    assert _siblings(cache, tree) == [kernel_headers.headers_root(ARCH).name]


# ---- the command line -----------------------------------------------------------------------


def test_the_command_line_prints_the_build_tree(cache, capsys):
    assert kernel_headers.main(["--from", str(cache.source)]) == 0
    assert capsys.readouterr().out == f"{kernel_headers.build_tree()}\n"


def test_the_command_line_names_what_is_wrong_and_exits_red(cache, capsys):
    (cache.source / cache.pins[0].filename).write_bytes(b"another package")
    assert kernel_headers.main(["--from", str(cache.source)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert cache.pins[0].filename in captured.err


# ---- what it imports ------------------------------------------------------------------------


def _project_imports(module: str) -> "set[str]":
    """The modules of ``scripts`` that *module* imports, followed through the ones it reaches."""
    seen: "set[str]" = set()
    todo = [module]
    while todo:
        name = todo.pop()
        path = CHECKOUT_ROOT / (name.replace(".", "/") + ".py")
        for node in ast.walk(ast.parse(path.read_text())):
            found: "list[str]" = []
            if isinstance(node, ast.ImportFrom) and node.module:
                found = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
            elif isinstance(node, ast.Import):
                found = [a.name for a in node.names]
            for target in found:
                if (
                    target.split(".")[0] in {"scripts", "tests", "otto"}
                    and (CHECKOUT_ROOT / (target.replace(".", "/") + ".py")).is_file()
                    and target not in seen
                ):
                    seen.add(target)
                    todo.append(target)
    return seen


def test_the_headers_reach_only_the_common_file_and_the_guest_table():
    assert _project_imports("scripts.bed.kernel_headers") == {
        "scripts.bed.common",
        "scripts.render_chaos_guest_seed",
    }, "no runner_bed, guest_files or base_images, which import the headers' module or its kin"


@pytest.mark.parametrize("module", ["scripts.bed.module_guests", "scripts.bed.ubuntu_ready"])
def test_the_lanes_command_and_the_readiness_decision_never_reach_the_runner_or_the_images(module):
    reached = _project_imports(module)
    assert not reached & {
        "scripts.bed.runner_bed",
        "scripts.bed.guest_files",
        "scripts.bed.base_images",
    }, f"{module} reaches the runner's bring-up, the guest files or the image store"


def test_common_imports_nothing_of_the_project():
    assert _project_imports("scripts.bed.common") == set()


def test_the_moved_names_have_one_definition_and_every_importer_still_finds_them():
    from scripts.bed import base_images, runner_bed

    assert runner_bed.BedError is common.BedError is base_images.BedError
    assert base_images.machine_architecture is common.machine_architecture
    assert base_images.sha256_of is common.sha256_of
    for path in ("scripts/bed/runner_bed.py", "scripts/bed/base_images.py"):
        tree = ast.parse((CHECKOUT_ROOT / path).read_text())
        defined = {n.name for n in tree.body if isinstance(n, (ast.ClassDef, ast.FunctionDef))}
        assert not defined & {"BedError", "sha256_of", "machine_architecture"}, path


def test_the_module_runs_as_a_script_without_the_rest_of_the_bed(cache):
    done = subprocess.run(
        [sys.executable, "-B", "-m", "scripts.bed.kernel_headers", "--help"],
        cwd=CHECKOUT_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert "--from" in done.stdout
