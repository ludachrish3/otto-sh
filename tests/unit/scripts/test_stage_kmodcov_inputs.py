"""scripts/stage_kmodcov_inputs.sh: one directory of verified files becomes what a build reads.

The real script, the real helper and the real answers of the provisioning script (which trees,
which files, which column) run in a scratch checkout whose pins are those of small fake files.
Docker and xz are stubs that note their calls, and a provisioning call that would build is noted
with what it was given.
"""

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests._fixtures import kmodcov_guests
from tests._fixtures.kmodcov_toolchain import guest_toolchain
from tests._fixtures.paths import CHECKOUT_ROOT

# It runs this project's own scripts, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

COPIED = (
    "scripts/stage_kmodcov_inputs.sh",
    "scripts/kmodcov_guests/recipe.json",
    "tests/_fixtures/kmodcov_guests.py",
    "tests/_fixtures/kmodcov_guest_pins.json",
)
PROVISION = CHECKOUT_ROOT / "scripts" / "provision_kmodcov_kernels.sh"
OLD_DEBS = "scripts/provision_kmodcov_kernels.sh"
KERNELS = ["kg2616-32", "kg313-64", "kg617-64"]
"""A kernel of the column with an image of its own, a later one, and the one whose modules build in
another column than its kernel did."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _stub(where: Path, body: str) -> None:
    where.write_text("#!/bin/bash\n" + body)
    where.chmod(0o755)


class Staging:
    """A scratch checkout, the directory of one kernel's files, and what the stubs noted."""

    def __init__(self, root: Path, kernel: str) -> None:
        self.kernel = kernel
        self.root = root
        self.checkout = root / "checkout"
        self.files = root / "files"
        self.kernels = root / "kernels"
        self.log = root / "log"
        self.bin = root / "bin"
        for directory in (self.files, self.bin):
            directory.mkdir()
        for name in COPIED:
            (self.checkout / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(CHECKOUT_ROOT / name, self.checkout / name)
        scripts = self.checkout / "scripts"
        shutil.copytree(
            PROVISION.parent / "kmodcov_guests/toolchains", scripts / "kmodcov_guests/toolchains"
        )
        shutil.copy2(PROVISION, scripts / "asked.sh")
        _stub(
            scripts / PROVISION.name,
            f'case "$1" in --*) exec bash "{scripts}/asked.sh" "$@" ;; esac\n'
            'echo "provision $* no_pull=$OTTO_KMODCOV_NO_PULL cache=$OTTO_KMODCOV_GUEST_CACHE"'
            f' >> "{self.log}"\n',
        )
        _stub(self.bin / "uname", "echo x86_64\n")
        _stub(self.bin / "xz", f'echo "xz $2" >> "{self.log}"\n')
        _stub(self.bin / "docker", f'cat >/dev/null; echo "docker $*" >> "{self.log}"\n')
        self._fill()

    def _fill(self) -> None:
        """Every input as a fake file, with the pins and the toolchains of those.

        ``manifest`` is the whole release's, which only the columns are set up by.
        """
        pins = kmodcov_guests.load_pins()
        named = {pin: name for name, pin in pins["inputs"].items()}
        new = {name: _sha(name.encode()) for name in pins["inputs"]}
        rows = []
        asked = self.checkout / "scripts" / "asked.sh"
        for path in [*asked.parent.glob("kmodcov_guests/toolchains/*.debs"), asked]:
            lines = path.read_text().splitlines()
            for at, line in enumerate(lines):
                url, _, pin = line.rpartition(" ")
                if pin in named:
                    lines[at] = f"{url} {new[named[pin]]}"
                    where = OLD_DEBS if path == asked else str(path.relative_to(self.checkout))
                    if url.endswith(".deb"):
                        rows.append(f"{named[pin]}\t{new[named[pin]]}\t{url}\t{where}\n")
            path.write_text("".join(f"{line}\n" for line in lines))
        self.manifest = "".join(rows)
        pins["inputs"] = new
        text = json.dumps(pins)
        (self.checkout / "tests/_fixtures/kmodcov_guest_pins.json").write_text(text)
        column = guest_toolchain(self.kernel).module_column.removesuffix("-gnu")
        source = OLD_DEBS if column == "2.6.32" else f"{column}.debs"
        self.debs = {
            name.split("\t")[2].rsplit("/", 1)[1]: name.split("\t")[0]
            for name in rows
            if name.endswith(f"{source}\n")
        }
        """The column's debs: upstream name to the input's."""
        for name in self.debs.values():
            (self.files / name).write_bytes(name.encode())
        self.base = self._base(column)
        if self.base:
            (self.files / self.base).write_bytes(self.base.encode())

    def _base(self, column: str) -> str:
        done = subprocess.run(
            ["bash", "-c", 'source "$1"; base_tarball "$2"', "bash", str(PROVISION), column],
            capture_output=True,
            text=True,
            check=False,
        )
        return done.stdout.strip()

    def run(
        self, *args: str, by: str = "", cwd: str = "", **env: str
    ) -> "subprocess.CompletedProcess[str]":
        """Run the script, *by* another name for it than its full path, in *cwd* of the checkout."""
        given = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(self.root / "home"),
            "OTTO_KMODCOV_KERNELS_DIR": str(self.kernels),
            **env,
        }
        return subprocess.run(
            ["bash", by or str(self.checkout / "scripts/stage_kmodcov_inputs.sh"), *args],
            capture_output=True,
            text=True,
            check=False,
            env={name: value for name, value in given.items() if value},
            cwd=self.checkout / cwd if cwd else self.root,
        )

    def calls(self) -> "list[str]":
        return self.log.read_text().splitlines() if self.log.exists() else []


@pytest.fixture(params=KERNELS)
def staging(request, tmp_path: Path) -> Staging:
    return Staging(tmp_path, request.param)


@pytest.fixture
def later(tmp_path: Path) -> Staging:
    return Staging(tmp_path, "kg313-64")


def test_a_kernels_trees_are_provisioned_from_its_directory_with_downloads_off(staging):
    done = staging.run("kernel", str(staging.files), staging.kernel)
    assert done.returncode == 0, done.stderr
    trees = " ".join(kmodcov_guests.trees_of_kernel(staging.kernel))
    assert "-plain" in trees, "premise: every variant's tree"
    assert ("-gcov" in trees) is (staging.kernel != "kg2616-32"), "premise: the twin where it is"
    loads = [f"xz {staging.files}/{staging.base}", "docker load"] if staging.base else []
    assert sorted(staging.calls()[: len(loads)]) == sorted(loads)
    assert staging.calls()[len(loads) :] == [f"provision {trees} no_pull=1 cache={staging.files}"]


def test_a_kernels_debs_are_where_its_module_column_looks_under_their_upstream_names(staging):
    before = {path: path.stat().st_mtime_ns for path in staging.files.iterdir()}
    done = staging.run("kernel", str(staging.files), staging.kernel)
    assert done.returncode == 0, done.stderr
    column = guest_toolchain(staging.kernel).module_column
    assert [path.name for path in staging.kernels.iterdir()] == [column]
    downloads = staging.kernels / column / "_downloads"
    assert {path.name: path.read_text() for path in downloads.iterdir()} == staging.debs
    assert {path: path.stat().st_mtime_ns for path in staging.files.iterdir()} == before


@pytest.mark.parametrize("trouble", ["changed", "missing"])
@pytest.mark.parametrize("which", ["base", "deb"])
def test_every_file_is_held_to_its_pin_before_anything_is_loaded(later, which, trouble):
    name = later.base if which == "base" else max(later.debs.values())
    pinned = _sha((later.files / name).read_bytes())
    (later.files / name).unlink()
    if trouble == "changed":
        (later.files / name).write_bytes(b"other")
    done = later.run("kernel", str(later.files), later.kernel)
    assert done.returncode != 0
    found = {"changed": _sha(b"other"), "missing": "no such file"}[trouble]
    for said in (name, pinned, found):
        assert said in done.stderr
    assert later.calls() == [], "nothing was loaded and nothing built"


def test_it_runs_from_the_directory_it_is_in(later):
    done = later.run(
        "kernel", str(later.files), later.kernel, by="stage_kmodcov_inputs.sh", cwd="scripts"
    )
    assert done.returncode == 0, done.stderr
    assert later.calls()[-1].startswith("provision 3.13-x86_64 ")


@pytest.mark.parametrize("mode", [("kernel", "kg313-64"), ("columns", "3.13-amd64")])
def test_a_relative_directory_of_the_trees_is_refused_before_anything_is_written(later, mode):
    verb, name = mode
    (later.files / "MANIFEST.tsv").write_text(later.manifest)
    before = sorted(later.root.iterdir())
    done = later.run(verb, str(later.files), name, OTTO_KMODCOV_KERNELS_DIR="kernels")
    assert done.returncode != 0
    assert "OTTO_KMODCOV_KERNELS_DIR is kernels: give an absolute path" in done.stderr
    assert later.calls() == []
    assert sorted(later.root.iterdir()) == before


@pytest.mark.parametrize("name", ["kg313-64-plain", "3.13-x86_64"])
def test_a_name_that_is_no_kernel_is_refused_before_anything_is_loaded(later, name):
    done = later.run("kernel", str(later.files), name)
    assert done.returncode != 0
    assert f"{name} is not a kernel" in done.stderr
    assert later.calls() == []


def test_the_directory_of_the_trees_has_no_default(later):
    done = later.run("kernel", str(later.files), later.kernel, OTTO_KMODCOV_KERNELS_DIR="")
    assert done.returncode != 0
    assert "OTTO_KMODCOV_KERNELS_DIR" in done.stderr
    assert later.calls() == []


@pytest.mark.parametrize(
    "args",
    [(), ("kernel",), ("kernel", "d"), ("columns", "d"), ("other", "d", "x"), ("kernel", *"dxy")],
)
def test_other_arguments_are_a_usage_error(later, args):
    done = later.run(*args)
    assert done.returncode == 2
    assert "usage: " in done.stderr
    assert later.calls() == []


def test_the_columns_of_a_whole_release_are_each_provisioned_by_themselves(later):
    """Every image of the release is loaded, and 2.6.32 gets its own kernel's source as well."""
    (later.files / "alpine-3.5-i386.docker.tar.xz").write_bytes(b"")
    (later.files / "linux-2.6.32.71.tar.xz").write_bytes(b"source")
    (later.files / "MANIFEST.tsv").write_text(later.manifest)
    old = [row.split("\t")[0] for row in later.manifest.splitlines() if row.endswith(OLD_DEBS)]
    for name in old:
        (later.files / name).write_bytes(name.encode())
    done = later.run("columns", str(later.files), "3.13-amd64", "2.6.32")
    assert done.returncode == 0, done.stderr
    assert [call for call in later.calls() if call.startswith("xz")] == [
        f"xz {later.files}/alpine-3.5-i386.docker.tar.xz",
        f"xz {later.files}/{later.base}",
    ]
    assert [call for call in later.calls() if call.startswith("provision")] == [
        "provision 3.13-amd64 no_pull=1 cache=",
        "provision 2.6.32 no_pull=1 cache=",
    ]
    new, downloads = later.kernels / "3.13-amd64", later.kernels / "2.6.32"
    assert {path.name for path in (new / "_downloads").iterdir()} == set(later.debs)
    assert len(list((downloads / "_downloads").glob("*.deb"))) == len(old) == 9
    assert (downloads / "_downloads" / "linux-2.6.32.71.tar.xz").read_bytes() == b"source"
