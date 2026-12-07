"""otto's gcov capture against lcov 2.0, live, for every compiler on the dev VM.

Each case builds the fixture sample with one compiler, captures it with
:class:`~otto.coverage.capture.GcovCapture` and with the reference lcov command
(``scripts/regen_gcov_fixtures.py`` spells it once), and holds the two
tracefiles to :func:`~tests._fixtures.gcov_records.assert_same_records`. A
compiler missing from ``PATH`` fails: the lane assumes the dev VM. C++ is built
only where a C++ compiler works (gcc 13 and clang); the others build C only, as
the recorded fixtures do. Only local compilers and lcov run; no lab host.
"""

import asyncio
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import pytest

from otto.coverage.capture import GcovCapture
from otto.coverage.merge.tracefile import read_info
from otto.coverage.pairing import Pair
from otto.host.toolchain import Toolchain
from scripts.regen_gcov_fixtures import COMPILERS as FIXTURE_COMPILERS
from scripts.regen_gcov_fixtures import build_sample, llvm_wrapper, reference_lcov_argv
from tests._fixtures.gcov_records import assert_merges_without_double_counting, assert_same_records

COMPILERS = [
    ("gcc-9", None, "gcov-9"),
    ("gcc-10", None, "gcov-10"),
    ("gcc-11", None, "gcov-11"),
    ("gcc-12", None, "gcov-12"),
    ("gcc-13", "g++-13", "gcov-13"),
    ("gcc-14", None, "gcov-14"),
    # clang++ needs g++-13's C++ headers on the dev VM: the fixture script's command.
    ("clang", FIXTURE_COMPILERS["clang-18"].cxx, "llvm-cov"),
]


@dataclass(frozen=True)
class Built:
    """One compiler's built sample: the tree, its data directory and the reader."""

    tree: Path
    gcov: str
    """The reader's absolute path."""
    lcov_tool: str
    """What lcov's ``--gcov-tool`` runs: the reader, or a one-word llvm-cov wrapper."""

    @property
    def obj(self) -> Path:
        return self.tree / "build" / "obj"

    @property
    def toolchain(self) -> Toolchain:
        return Toolchain(sysroot=Path("/"), gcov=Path(self.gcov))

    def move_sources_away(self) -> None:
        (self.tree / "src").rename(self.tree / "src.away")


def _which(name: str) -> str:
    found = shutil.which(name.split(maxsplit=1)[0])
    assert found is not None, (
        f"{name.split(maxsplit=1)[0]} is not on PATH; the lane assumes the dev VM"
    )
    return found


@pytest.fixture(params=COMPILERS, ids=[c[0] for c in COMPILERS])
def built(request, tmp_path: Path) -> Built:
    cc, cxx, gcov = request.param
    _which(cc)
    if cxx is not None:
        _which(cxx)
    reader = _which(gcov)
    tree = build_sample(cc, cxx, tmp_path / "build")
    tool = str(llvm_wrapper(tmp_path / "tools", reader)) if gcov == "llvm-cov" else reader
    return Built(tree=tree, gcov=reader, lcov_tool=tool)


def _reference(directory: Path, built: Built, output: Path) -> Path:
    rc = output.parent / "empty.lcovrc"
    rc.write_text("", encoding="utf-8")
    subprocess.run(
        reference_lcov_argv(directory, built.lcov_tool, output, rc),
        check=True,
        capture_output=True,
        cwd=output.parent,
    )
    return output


def _capture_dir(built: Built, out: Path) -> Path:
    otto_info = out / "otto.info"
    asyncio.run(GcovCapture().capture_dir(built.obj, otto_info, toolchain=built.toolchain))
    return otto_info


def test_otto_matches_lcov(built: Built, tmp_path: Path) -> None:
    otto_info = _capture_dir(built, tmp_path)
    lcov_info = _reference(built.obj, built, tmp_path / "lcov.info")
    assert_same_records(read_info(otto_info), read_info(lcov_info))


def test_otto_matches_lcov_with_sources_moved_away(built: Built, tmp_path: Path) -> None:
    built.move_sources_away()
    otto_info = _capture_dir(built, tmp_path)
    lcov_info = _reference(built.obj, built, tmp_path / "lcov.info")
    assert_same_records(read_info(otto_info), read_info(lcov_info))


def test_a_staged_product_with_sources_moved_away(built: Built, tmp_path: Path) -> None:
    built.move_sources_away()
    pairs = [
        Pair(
            gcda=gcda,
            rel=PurePosixPath(gcda.relative_to(built.obj).as_posix()),
            gcno=gcda.with_suffix(".gcno"),
        )
        for gcda in sorted(built.obj.rglob("*.gcda"))
    ]
    staging = tmp_path / "staging"
    otto_info = tmp_path / "otto.info"
    asyncio.run(GcovCapture().capture_pairs(pairs, staging, otto_info, toolchain=built.toolchain))
    lcov_info = _reference(staging, built, tmp_path / "lcov.info")

    got, want = read_info(otto_info), read_info(lcov_info)
    assert_same_records(got, want)
    for path in got:
        assert path.startswith(str(staging)) or Path(path).is_absolute(), path


def test_an_lcov_capture_and_an_otto_capture_merge_without_double_counting(
    built: Built, tmp_path: Path
) -> None:
    otto_info = _capture_dir(built, tmp_path)
    lcov_info = _reference(built.obj, built, tmp_path / "lcov.info")
    assert_merges_without_double_counting(lcov_info, otto_info)
