import logging
import shutil
import subprocess
from pathlib import Path, PurePosixPath

import pytest

from otto.coverage.merge.gcovfile import GcnoSources, gcno_sources
from otto.coverage.objects import ObjectList
from otto.coverage.pairing import GcnoIndex, notes_for_stem
from otto.coverage.sources import SourceResolver
from otto.coverage.unit_filter import (
    filter_info,
    gcno_named_sources,
    gcno_project_sources,
    product_source_set,
    select_unit_sources,
)
from tests.unit.cov._gcno import clang_gcno, gcc9_notes, gcc13_gcno

DATA = Path(__file__).parent / "data"


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    for rel in ["src/core/add.c", "src/core/add.h", "tests/test_add.cpp"]:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("x\n")
    return root


def test_synthetic_gcc13_lines_record_is_read(tmp_path):
    p = tmp_path / "x.gcno"
    p.write_bytes(gcc13_gcno("/w", ["/w/a.c", "/w/b.h", "/usr/include/c.h"]))
    got = gcno_sources(p)
    assert got == GcnoSources(cwd="/w", names=["/w/a.c", "/w/b.h", "/usr/include/c.h"])


def test_absolute_names_under_root_are_kept(tmp_path):
    root = _project(tmp_path)
    gcno = root / "build/add.c.gcno"
    gcno.parent.mkdir(parents=True)
    gcno.write_bytes(
        gcc13_gcno(
            str(root / "build"),
            [str(root / "src/core/add.c"), str(root / "src/core/add.h"), "/usr/include/stdio.h"],
        )
    )
    got = gcno_project_sources(gcno, root, SourceResolver(root))
    assert got == [Path("src/core/add.c"), Path("src/core/add.h")]


def test_relative_gcc_name_resolves_against_cwd(tmp_path):
    # tail matching alone would pick the longer a/src/x.c or b/src/x.c ambiguously; the cwd decides
    root = tmp_path / "proj"
    for rel in ["a/src/x.c", "b/src/x.c"]:
        (root / rel).parent.mkdir(parents=True)
        (root / rel).write_text("x\n")
    gcno = root / "build/x.c.gcno"
    gcno.parent.mkdir()
    gcno.write_bytes(gcc13_gcno(str(root / "b"), ["src/x.c"]))
    assert gcno_project_sources(gcno, root, SourceResolver(root)) == [Path("b/src/x.c")]


def test_bare_clang_name_resolves_against_the_notes_directory(tmp_path):
    root = _project(tmp_path)
    gcno = root / "src/core/add.c.gcno"
    gcno.write_bytes(clang_gcno("add.c", ["add.h"]))
    got = gcno_named_sources(gcno, root, SourceResolver(root))
    assert got.project == [Path("src/core/add.c"), Path("src/core/add.h")]
    assert got.external == []


def test_external_names_are_kept_as_recorded(tmp_path):
    root = _project(tmp_path)
    gcno = root / "build/x.gcno"
    gcno.parent.mkdir()
    gcno.write_bytes(gcc13_gcno("/nowhere", ["gone/x.c", "/usr/include/stdio.h"]))
    got = gcno_named_sources(gcno, root, SourceResolver(root))
    assert got.external == ["gone/x.c", "/usr/include/stdio.h"]


@pytest.mark.skipif(shutil.which("clang") is None, reason="clang not installed")
def test_real_clang_bare_name_in_source_dir(tmp_path):
    root = _project(tmp_path)
    core = root / "src/core"
    (core / "add.c").write_text("int add(int a){return a+1;}\n")
    subprocess.run(["clang", "--coverage", "-c", "add.c", "-o", "add.c.o"], cwd=core, check=True)
    got = gcno_project_sources(core / "add.c.gcno", root, SourceResolver(root))
    assert got == [Path("src/core/add.c")]


def test_relative_clang_name_tail_matches(tmp_path):
    root = _project(tmp_path)
    gcno = root / "build/add.c.gcno"
    gcno.parent.mkdir(parents=True)
    gcno.write_bytes(clang_gcno("../src/core/add.c", ["../src/core/add.h"]))
    got = gcno_project_sources(gcno, root, SourceResolver(root))
    assert set(got) == {Path("src/core/add.c"), Path("src/core/add.h")}


def test_relative_clang_names_resolve_from_the_capture_source_base(tmp_path):
    """Compiled from build/ into build/obj/core/: names resolve from the capture's base."""
    root = _project(tmp_path)
    (root / "lib/src/core").mkdir(parents=True)
    (root / "lib/src/core/add.c").write_text("x\n")  # a same-tail decoy outside the base
    gcno = root / "build/obj/core/add.c.gcno"
    gcno.parent.mkdir(parents=True)
    gcno.write_bytes(clang_gcno("../src/core/add.c", ["../src/core/add.h"]))
    (root / "build/src/core").mkdir(parents=True)
    (root / "build/src/core/add.c").write_text("x\n")
    (root / "build/src/core/add.h").write_text("x\n")

    got = gcno_project_sources(gcno, root, SourceResolver(root))

    assert set(got) == {Path("build/src/core/add.c"), Path("build/src/core/add.h")}


def test_clang_name_with_inner_dotdot_stays_in_the_project(tmp_path):
    # src/core/add.c's `#include "../b.h"`, notes away from the sources (#1667)
    root = _project(tmp_path)
    (root / "src/b.h").write_text("x\n")
    gcno = root / "build/add.c.gcno"
    gcno.parent.mkdir(parents=True)
    gcno.write_bytes(clang_gcno("src/core/add.c", ["src/core/../b.h"]))
    got = gcno_named_sources(gcno, root, SourceResolver(root))
    assert got.project == [Path("src/core/add.c"), Path("src/b.h")]
    assert got.external == []


@pytest.mark.skipif(shutil.which("clang") is None, reason="clang not installed")
def test_real_clang_nested_cwd_names_resolve(tmp_path):
    # compile from build/, so clang records ../src/... names relative to it
    root = _project(tmp_path)
    (root / "src/core/add.c").write_text('#include "add.h"\nint add(int a){return a+1;}\n')
    (root / "src/core/add.h").write_text("int add(int);\n")
    build = root / "build"
    build.mkdir()
    subprocess.run(
        ["clang", "--coverage", "-I../src/core", "-c", "../src/core/add.c", "-o", "add.c.o"],
        cwd=build,
        check=True,
    )
    got = gcno_project_sources(build / "add.c.gcno", root, SourceResolver(root))
    assert Path("src/core/add.c") in got


def test_relative_stem_anchors_at_the_project_root(tmp_path, monkeypatch):
    root = _project(tmp_path)
    notes = root / "main.gcno"
    notes.write_bytes(b"")
    monkeypatch.chdir(tmp_path)  # report run from elsewhere
    assert notes_for_stem(PurePosixPath("main"), GcnoIndex(root)) == notes


def test_unreadable_notes_contribute_nothing(tmp_path):
    root = _project(tmp_path)
    gcno = root / "build/x.gcno"
    gcno.parent.mkdir(parents=True)
    gcno.write_bytes(b"junk")
    assert gcno_project_sources(gcno, root, SourceResolver(root)) == []


def test_stem_notes_direct_then_tail_search(tmp_path):
    root = _project(tmp_path)
    direct = root / "build/src/core/add.c.gcno"
    direct.parent.mkdir(parents=True)
    direct.write_bytes(b"")
    index = GcnoIndex(root)
    assert notes_for_stem(PurePosixPath(str(root / "build/src/core/add.c")), index) == direct
    # a container path: /build/src/core/add.c → the local notes sharing the longest tail
    assert notes_for_stem(PurePosixPath("/build/src/core/add.c"), index) == direct
    assert notes_for_stem(PurePosixPath("/build/src/other.c"), index) is None


def test_product_source_set_unions_objects(tmp_path):
    root = _project(tmp_path)
    a = root / "build/src/core/add.c.gcno"
    a.parent.mkdir(parents=True)
    a.write_bytes(
        gcc13_gcno(str(root), [str(root / "src/core/add.c"), str(root / "src/core/add.h")])
    )
    objects = ObjectList(
        product="core", paths=[PurePosixPath(str(root / "build/src/core/add.c"))], source="art"
    )
    got = product_source_set(objects, root, SourceResolver(root), GcnoIndex(root))
    assert got == {Path("src/core/add.c"), Path("src/core/add.h")}


def test_stem_tie_identical_notes_takes_one(tmp_path):
    root = _project(tmp_path)
    blob = gcc13_gcno(str(root), ["src/core/add.c"])
    for d in ["b1/src/core", "b2/src/core"]:
        (root / d).mkdir(parents=True)
        (root / d / "add.c.gcno").write_bytes(blob)
    got = notes_for_stem(PurePosixPath("/x/src/core/add.c"), GcnoIndex(root))
    assert got is not None
    assert got.name == "add.c.gcno"


def test_stem_tie_differing_notes_is_none(tmp_path):
    root = _project(tmp_path)
    for i, d in enumerate(["b1/src/core", "b2/src/core"]):
        (root / d).mkdir(parents=True)
        (root / d / "add.c.gcno").write_bytes(gcc13_gcno(str(root), [f"src/core/a{i}.c"]))
    assert notes_for_stem(PurePosixPath("/x/src/core/add.c"), GcnoIndex(root)) is None


def test_stem_one_component_tail_never_pairs(tmp_path):
    root = _project(tmp_path)
    (root / "build").mkdir()
    (root / "build/main.gcno").write_bytes(b"")
    assert notes_for_stem(PurePosixPath("/elsewhere/main"), GcnoIndex(root)) is None


def test_select_splits_kept_and_dropped(tmp_path):
    root = _project(tmp_path)
    hdir = root / "build/tests"
    hdir.mkdir(parents=True)
    (hdir / "add.c.gcno").write_bytes(gcc13_gcno(str(root), [str(root / "src/core/add.c")]))
    (hdir / "test_add.cpp.gcno").write_bytes(
        gcc13_gcno(str(root), [str(root / "tests/test_add.cpp"), "/usr/include/gtest/gtest.h"])
    )
    sel = select_unit_sources(hdir, root, SourceResolver(root), {Path("src/core/add.c"): "core"})
    assert sel.kept == {Path("src/core/add.c"): "core"}
    assert sel.dropped == ["tests/test_add.cpp", "/usr/include/gtest/gtest.h"]
    # only the notes naming a kept source prove the compiler: a test-only object does not
    assert sel.notes == [hdir / "add.c.gcno"]


def test_exact_filter_drops_glob_false_positive(tmp_path):
    root = _project(tmp_path)
    (root / "tests/src/core").mkdir(parents=True)
    (root / "tests/src/core/add.c").write_text("x\n")
    info = tmp_path / "in.info"
    info.write_text(
        f"TN:\nSF:{root}/src/core/add.c\nDA:1,1\nend_of_record\n"
        f"TN:\nSF:{root}/tests/src/core/add.c\nDA:1,1\nend_of_record\n"
    )
    out = tmp_path / "out.info"
    filter_info(info, out, {Path("src/core/add.c")}, root, SourceResolver(root))
    text = out.read_text()
    assert f"SF:{root}/src/core/add.c" in text
    assert "tests/src" not in text
    assert text.count("TN:") == 1


def test_filter_drops_unresolvable_and_outside_root_records(tmp_path):
    root = _project(tmp_path)
    outside = tmp_path / "elsewhere.c"
    outside.write_text("x\n")
    info = tmp_path / "in.info"
    info.write_text(
        f"TN:\nSF:{root}/src/core/add.c\nDA:1,1\nend_of_record\n"
        "TN:\nSF:/nowhere/zz_missing.c\nDA:1,1\nend_of_record\n"
        f"TN:\nSF:{outside}\nDA:1,1\nend_of_record\n"
    )
    out = tmp_path / "out.info"
    filter_info(info, out, {Path("src/core/add.c")}, root, SourceResolver(root))
    text = out.read_text()
    assert text.count("end_of_record") == 1
    assert "zz_missing" not in text
    assert "elsewhere" not in text


def test_resolve_still_warns_on_a_same_named_candidate(tmp_path, caplog):
    # preservation: the e2e captures' resolver is unchanged
    root = _project(tmp_path)
    (root / "src/config.h").write_text("x\n")
    with caplog.at_level("DEBUG", logger="otto.coverage.sources"):
        assert SourceResolver(root).resolve("/opt/sdk/config.h") is None
    (record,) = [r for r in caplog.records if "config.h" in r.getMessage()]
    assert record.levelno == logging.WARNING


def test_objects_without_local_notes_are_summarised_at_info(tmp_path, caplog):
    root = _project(tmp_path)
    (root / "build").mkdir()
    (root / "build/add.c.gcno").write_bytes(gcc13_gcno(str(root), [str(root / "src/core/add.c")]))
    objects = ObjectList(
        product="core",
        paths=[PurePosixPath(f"{root}/build/add.c")]
        + [PurePosixPath(f"/elsewhere/gone{i}.c") for i in range(5)],
        source="core.bin",
    )
    with caplog.at_level("INFO", logger="otto.coverage.unit_filter"):
        got = product_source_set(objects, root, SourceResolver(root), GcnoIndex(root))
    assert got == {Path("src/core/add.c")}
    (record,) = [r for r in caplog.records if r.levelno == logging.INFO]
    assert record.getMessage() == (
        "unit: product core: 5 of 6 objects have no local notes, so their sources are "
        "not in its source set: /elsewhere/gone0.c, /elsewhere/gone1.c, "
        "/elsewhere/gone2.c and 2 more"
    )


def test_select_dedups_across_notes_files_in_a_nested_dir(tmp_path):
    root = _project(tmp_path)
    hdir = root / "build/tests"
    owned = [str(root / "src/core/add.c"), str(root / "src/core/add.h")]
    test_file = [str(root / "tests/test_add.cpp"), "/usr/include/gtest/gtest.h"]
    for sub, names in [("a", owned + test_file), ("b/deep/er", owned + test_file)]:
        (hdir / sub).mkdir(parents=True)
        (hdir / sub / "x.gcno").write_bytes(gcc13_gcno(str(root), names))
    owners = {Path("src/core/add.c"): "core", Path("src/core/add.h"): "core"}
    sel = select_unit_sources(hdir, root, SourceResolver(root), owners)
    assert sel.kept == owners
    assert sel.dropped == ["tests/test_add.cpp", "/usr/include/gtest/gtest.h"]


def test_filter_passes_function_and_branch_records_through_crlf(tmp_path):
    root = _project(tmp_path)
    body = [
        "TN:",
        f"SF:{root}/src/core/add.c",
        "FN:1,add",
        "FNDA:3,add",
        "FNF:1",
        "FNH:1",
        "BRDA:2,0,0,1",
        "BRDA:2,0,1,-",
        "DA:1,3",
        "end_of_record",
    ]
    info = tmp_path / "in.info"
    info.write_bytes(("\r\n".join(body) + "\r\n").encode())
    out = tmp_path / "out.info"
    filter_info(info, out, {Path("src/core/add.c")}, root, SourceResolver(root))
    assert out.read_text().splitlines() == body


def test_filter_accepts_an_end_of_record_with_trailing_blanks(tmp_path):
    root = _project(tmp_path)
    info = tmp_path / "in.info"
    info.write_text(f"TN:\nSF:{root}/src/core/add.c\nDA:1,1\nend_of_record \t\n")
    out = tmp_path / "out.info"
    filter_info(info, out, {Path("src/core/add.c")}, root, SourceResolver(root))
    assert f"SF:{root}/src/core/add.c" in out.read_text()


def test_filter_drops_a_truncated_final_record_and_warns(tmp_path, caplog):
    root = _project(tmp_path)
    info = tmp_path / "in.info"
    info.write_text(
        f"TN:\nSF:{root}/src/core/add.c\nDA:1,1\nend_of_record\n"
        f"TN:\nSF:{root}/src/core/add.h\nDA:1,1\n"
    )
    out = tmp_path / "out.info"
    keep = {Path("src/core/add.c"), Path("src/core/add.h")}
    with caplog.at_level("DEBUG", logger="otto.coverage.unit_filter"):
        filter_info(info, out, keep, root, SourceResolver(root))
    text = out.read_text()
    assert text.count("end_of_record") == 1
    assert "add.h" not in text
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert str(info) in warnings[0].getMessage()


def _beside_sources(tmp_path: Path, fixture: str) -> tuple[Path, Path]:
    """A project with ``src/core/a.c`` and ``src/core/inc/h.h``, *fixture*'s notes beside them."""
    root = tmp_path / "proj"
    core = root / "src/core"
    (core / "inc").mkdir(parents=True)
    (core / "a.c").write_text("x\n")
    (core / "inc/h.h").write_text("x\n")
    gcno = core / "a.gcno"
    shutil.copyfile(DATA / fixture, gcno)
    return root, gcno


@pytest.mark.parametrize(
    "fixture",
    [
        "clang-21.1.8-same.gcno",
        "clang-18.1.3-same-forced-B11.gcno",
        "clang-18.1.3-same-forced-B11-ppc.gcno",  # a big-endian target's notes
    ],
)
def test_real_b11_clang_notes_resolve_beside_their_sources(tmp_path, caplog, fixture):
    root, gcno = _beside_sources(tmp_path, fixture)
    with caplog.at_level(logging.INFO):
        got = gcno_project_sources(gcno, root, SourceResolver(root))
    assert got == [Path("src/core/a.c"), Path("src/core/inc/h.h")]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_real_gcc15_notes_resolve_against_their_cwd(tmp_path):
    # cwd /tmp/gcc-same + a.c, inc/h.h: anchored, then tail-matched in the relocated tree
    root = tmp_path / "proj"
    (root / "gcc-same/inc").mkdir(parents=True)
    (root / "gcc-same/a.c").write_text("x\n")
    (root / "gcc-same/inc/h.h").write_text("x\n")
    (root / "a.c").write_text("x\n")  # beside the notes, but not the file compiled
    gcno = root / "a.gcno"
    shutil.copyfile(DATA / "gcc-15.2.0-same.gcno", gcno)
    got = gcno_project_sources(gcno, root, SourceResolver(root))
    assert got == [Path("gcc-same/a.c"), Path("gcc-same/inc/h.h")]


@pytest.mark.parametrize("cwd", ["", ".", "obj"])
def test_a_relative_or_placeholder_cwd_falls_back_beside_the_notes(tmp_path, caplog, cwd):
    # "obj" is a -fprofile-prefix-map cwd: relative to something the notes do not record
    root = _project(tmp_path)
    gcno = root / "src/core/add.c.gcno"
    gcno.write_bytes(gcc9_notes(cwd, version=b"*59A", filename="add.c"))
    with caplog.at_level(logging.INFO):
        got = gcno_project_sources(gcno, root, SourceResolver(root))
    assert got == [Path("src/core/add.c")]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_a_relative_cwd_that_names_the_directory_resolves_through_the_join(tmp_path):
    # relocated notes: nothing beside them, but cwd src/core + add.c is a project path
    root = _project(tmp_path)
    gcno = root / "elsewhere/add.c.gcno"
    gcno.parent.mkdir()
    gcno.write_bytes(gcc9_notes("src/core", version=b"*59A", filename="add.c"))
    assert gcno_project_sources(gcno, root, SourceResolver(root)) == [Path("src/core/add.c")]


def test_an_absolute_cwd_that_misses_resolves_nothing(tmp_path):
    # never falls back: a same-named file beside the notes is not the one compiled
    root = _project(tmp_path)
    gcno = root / "src/core/add.c.gcno"
    gcno.write_bytes(gcc9_notes("/elsewhere/build", version=b"*59A", filename="add.c"))
    got = gcno_named_sources(gcno, root, SourceResolver(root))
    assert got.project == []
    assert got.external == ["add.c"]


def test_an_absolute_cwd_still_anchors(tmp_path):
    root = _project(tmp_path)
    gcno = root / "build/add.c.gcno"
    gcno.parent.mkdir()
    gcno.write_bytes(gcc9_notes(str(root / "src/core"), version=b"*59A", filename="add.c"))
    assert gcno_project_sources(gcno, root, SourceResolver(root)) == [Path("src/core/add.c")]


# What the unit tier drops from a product's sources is logged with its reason,
# so a product that keeps no unit coverage can be dissected from
# `otto --log-level DEBUG cov report` alone. What is kept is not logged here.


def _objects(root: Path, *blobs: bytes) -> ObjectList:
    """One object per blob, each with its notes beside it under build/src/core/."""
    stems = []
    for i, blob in enumerate(blobs):
        gcno = root / f"build/src/core/o{i}.c.gcno"
        gcno.parent.mkdir(parents=True, exist_ok=True)
        gcno.write_bytes(blob)
        stems.append(PurePosixPath(str(root / f"build/src/core/o{i}.c")))
    return ObjectList(product="core", paths=stems, source="art")


def _source_set(root: Path, objects: ObjectList, caplog) -> set[Path]:
    with caplog.at_level(logging.DEBUG, logger="otto.coverage"):
        return product_source_set(objects, root, SourceResolver(root), GcnoIndex(root))


def _drops(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if " drop " in r.getMessage()]


def _info(caplog) -> str:
    (line,) = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    return line


def _missing(looked: str, root: Path) -> str:
    return f"{looked} does not end with the path of any file under the project root {root}"


def test_each_dropped_name_is_logged_once_per_reason_with_why(tmp_path, caplog):
    root = _project(tmp_path)
    outside = tmp_path / "vendor/lib.h"
    outside.parent.mkdir()
    outside.write_text("x\n")
    first = [str(root / "src/core/add.c"), str(outside), "/nowhere/gone.h"]
    objects = _objects(
        root,
        gcc13_gcno(str(root), first),
        gcc13_gcno(str(root), [str(root / "src/core/add.h"), "/nowhere/gone.h"]),
    )
    assert _source_set(root, objects, caplog) == {Path("src/core/add.c"), Path("src/core/add.h")}
    notes = root / "build/src/core/o0.c.gcno"
    real = root.resolve()
    assert _drops(caplog) == [
        (
            f"unit: product core: drop {outside}, named by {notes}: "
            f"it is {outside}, outside the project root {real}"
        ),
        (
            f"unit: product core: drop /nowhere/gone.h, named by {notes}: "
            + _missing("/nowhere/gone.h", real)
        ),
    ]
    # Resolving the notes' names logs nothing of its own: the drop line is the one reason.
    assert not [r for r in caplog.records if r.name == "otto.coverage.sources"]
    assert not [r for r in caplog.records if r.levelno >= logging.INFO]


def test_one_relative_name_from_two_directories_is_dropped_twice(tmp_path, caplog):
    # recursive make: `cc -c main.c` in two directories, neither under the project root
    root = _project(tmp_path)
    objects = _objects(
        root,
        gcc9_notes("/ci/a", version=b"*59A", filename="main.c"),
        gcc9_notes("/ci/b", version=b"*59A", filename="main.c"),
    )
    assert _source_set(root, objects, caplog) == set()
    drops = _drops(caplog)
    assert len(drops) == 2, drops
    assert drops[0].endswith(_missing("/ci/a/main.c", root.resolve()))
    assert drops[1].endswith(_missing("/ci/b/main.c", root.resolve()))


def test_a_name_anchored_away_from_a_same_named_project_file_says_both(tmp_path, caplog):
    # the compiler's cwd anchors add.c at /elsewhere/build/add.c; src/core/add.c only shares
    # its name, and the reason must say which path was looked up and which file was near
    root = _project(tmp_path)
    objects = _objects(root, gcc9_notes("/elsewhere/build", version=b"*59A", filename="add.c"))
    assert _source_set(root, objects, caplog) == set()
    (drop,) = _drops(caplog)
    assert drop.endswith(
        _missing("/elsewhere/build/add.c", root.resolve())
        + f"; files named like it: {root / 'src/core/add.c'}"
    )


def test_the_files_named_like_it_are_capped(tmp_path, caplog):
    root = _project(tmp_path)
    for i in range(7):
        (root / f"v{i}").mkdir()
        (root / f"v{i}/config.h").write_text("x\n")
    objects = _objects(root, gcc13_gcno(str(root), ["/opt/sdk/config.h"]))
    assert _source_set(root, objects, caplog) == set()
    (drop,) = _drops(caplog)
    assert drop.endswith(" and 2 more")


def test_a_path_with_dot_dot_is_no_link(tmp_path, caplog):
    root = _project(tmp_path)
    header = tmp_path / "usr/include/v.h"
    header.parent.mkdir(parents=True)
    header.write_text("x\n")
    (tmp_path / "usr/lib").mkdir()
    spelled = f"{tmp_path}/usr/lib/../include/v.h"
    objects = _objects(root, gcc13_gcno(str(root), [spelled]))
    assert _source_set(root, objects, caplog) == set()
    (drop,) = _drops(caplog)
    assert drop.endswith(f"it is {spelled}, outside the project root {root.resolve()}")


def test_a_link_out_of_the_root_names_its_target(tmp_path, caplog):
    root = _project(tmp_path)
    sdk = tmp_path / "sdk/sdk.h"
    sdk.parent.mkdir()
    sdk.write_text("x\n")
    link = tmp_path / "links/sdk.h"
    link.parent.mkdir()
    link.symlink_to(sdk)
    objects = _objects(root, gcc13_gcno(str(root), [str(link)]))
    assert _source_set(root, objects, caplog) == set()
    (drop,) = _drops(caplog)
    assert drop.endswith(
        f"it is {link}, a link to {sdk}, outside the project root {root.resolve()}"
    )


def test_a_missing_project_file_is_not_counted_as_outside(tmp_path, caplog):
    root = _project(tmp_path)
    objects = _objects(root, gcc13_gcno(str(root), [str(root / "src/generated.c")]))
    assert _source_set(root, objects, caplog) == set()
    (drop,) = _drops(caplog)
    assert drop.endswith(_missing(str(root / "src/generated.c"), root.resolve()))
    assert "(0 not readable as notes, 0 recording no source names, 1 naming no file under it)" in (
        _info(caplog)
    )


def test_notes_naming_no_source_say_so_and_why_nothing_is_kept(tmp_path, caplog):
    root = _project(tmp_path)
    objects = _objects(root, gcc13_gcno(str(root), [""]))
    assert _source_set(root, objects, caplog) == set()
    notes = root / "build/src/core/o0.c.gcno"
    assert f"unit: {notes} records no source names; no sources from it" in [
        r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG
    ]
    info = _info(caplog)
    assert "unit: product core: none of the 1 local notes files" in info
    assert "(0 not readable as notes, 1 recording no source names, 0 naming no file" in info


def test_unreadable_notes_are_counted_in_the_nothing_kept_line(tmp_path, caplog):
    root = _project(tmp_path)
    objects = _objects(root, b"junk")
    assert _source_set(root, objects, caplog) == set()
    notes = root / "build/src/core/o0.c.gcno"
    assert (
        f"unit: {notes} cannot be read as notes: it is 4 bytes, shorter than a gcov header; "
        "no sources from it"
    ) in [r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG]
    assert "(1 not readable as notes, 0 recording no source names, 0 naming no file" in (
        _info(caplog)
    )


def test_the_nothing_kept_line_counts_each_notes_file_once(tmp_path, caplog):
    # two relocated objects pair with the one local notes file by their common tail
    root = _project(tmp_path)
    gcno = root / "build/src/core/add.c.gcno"
    gcno.parent.mkdir(parents=True)
    gcno.write_bytes(gcc13_gcno(str(root), [""]))
    stems = [PurePosixPath(f"/ci{i}/build/src/core/add.c") for i in range(2)]
    objects = ObjectList(product="core", paths=stems, source="art")
    assert _source_set(root, objects, caplog) == set()
    assert "none of the 1 local notes files" in _info(caplog)


def test_an_object_without_notes_is_dropped_with_why(tmp_path, caplog):
    root = _project(tmp_path)
    for i, d in enumerate(["b1/src/core", "b2/src/core"]):
        (root / d).mkdir(parents=True)
        (root / d / "add.c.gcno").write_bytes(gcc13_gcno(str(root), [f"src/core/a{i}.c"]))
    (root / "b3").mkdir()
    (root / "b3/main.gcno").write_bytes(b"")
    stems = ["/x/src/core/add.c", "/x/y/main", "/x/y/absent.c"]
    objects = ObjectList(product="core", paths=[PurePosixPath(p) for p in stems], source="art")
    assert _source_set(root, objects, caplog) == set()
    debug = [r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG]
    prefix = "unit: product core: no notes for object {}, so nothing from it is kept: "
    assert debug[0].startswith(prefix.format(stems[0]))
    assert "2 equally close notes differ, so none is used" in debug[0]
    assert debug[1].startswith(prefix.format(stems[1]))
    assert "share only the file name, no directory" in debug[1]
    assert debug[2] == prefix.format(stems[2]) + (
        f"no absent.c.gcno beside it and none named so under {root}"
    )


def test_harvest_notes_naming_no_source_say_so(tmp_path, caplog):
    root = _project(tmp_path)
    hdir = root / "build/tests"
    hdir.mkdir(parents=True)
    (hdir / "t.cpp.gcno").write_bytes(gcc13_gcno(str(root), [""]))
    (hdir / "u.cpp.gcno").write_bytes(b"junk")
    with caplog.at_level(logging.DEBUG, logger="otto.coverage"):
        got = select_unit_sources(hdir, root, SourceResolver(root), {})
    assert got.kept == {}
    assert got.drops == []
    assert (got.notes_read, got.unreadable, got.nameless) == (2, 1, 1)
    assert any(
        r.getMessage() == f"unit: {hdir / 't.cpp.gcno'} records no source names; no sources from it"
        for r in caplog.records
    )


def test_harvest_external_names_carry_their_reason_per_lookup(tmp_path):
    root = _project(tmp_path)
    hdir = root / "build/tests"
    hdir.mkdir(parents=True)
    names = [str(root / "src/core/add.c"), "/nowhere/gone.h"]
    (hdir / "t.cpp.gcno").write_bytes(gcc13_gcno(str(root), names))
    (hdir / "a.gcno").write_bytes(gcc9_notes("/ci/a", version=b"*59A", filename="main.c"))
    (hdir / "b.gcno").write_bytes(gcc9_notes("/ci/b", version=b"*59A", filename="main.c"))
    got = select_unit_sources(hdir, root, SourceResolver(root), {Path("src/core/add.c"): "core"})
    real = root.resolve()
    assert got.drops == [
        ("main.c", _missing("/ci/a/main.c", real)),
        ("main.c", _missing("/ci/b/main.c", real)),
        ("/nowhere/gone.h", _missing("/nowhere/gone.h", real)),
    ]


def test_a_project_drop_and_an_external_drop_spelled_alike_keep_their_own_reasons(tmp_path):
    # src/test.c is an unowned project file in one notes file; in another, the same
    # spelling resolves (through the compiler's cwd) to an existing file outside the root
    root = _project(tmp_path)
    (root / "src/test.c").write_text("x\n")
    sdk = tmp_path / "sdk/src/test.c"
    sdk.parent.mkdir(parents=True)
    sdk.write_text("x\n")
    hdir = root / "build/tests"
    hdir.mkdir(parents=True)
    (hdir / "a.gcno").write_bytes(gcc13_gcno(str(root), [str(root / "src/test.c")]))
    blob = gcc9_notes(str(tmp_path / "sdk"), version=b"*59A", filename="src/test.c")
    (hdir / "b.gcno").write_bytes(blob)
    got = select_unit_sources(hdir, root, SourceResolver(root), {})
    assert got.drops == [
        ("src/test.c", None),
        ("src/test.c", f"it is {sdk}, outside the project root {root.resolve()}"),
    ]


def test_the_second_pass_logs_no_resolver_line(tmp_path, caplog):
    root = _project(tmp_path)
    info = tmp_path / "in.info"
    info.write_text("SF:/nowhere/gone.h\nDA:1,1\nend_of_record\n")
    with caplog.at_level(logging.DEBUG, logger="otto.coverage"):
        filter_info(info, tmp_path / "out.info", set(), root, SourceResolver(root))
    assert not [r for r in caplog.records if r.name == "otto.coverage.sources"]
