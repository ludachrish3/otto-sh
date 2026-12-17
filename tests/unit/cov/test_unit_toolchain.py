"""A unit tier's capture toolchain on notes stamped ``B11*``: llvm-cov's stamp.

clang 21 writes ``B11*`` by default, and so does gcc 11.1.0. The stamp alone
chooses the reader, so both go to llvm-cov unless a reader is configured; a
configured GNU gcov is the remedy for a gcc 11.1.0 build. gcc 4.8 shares clang's ``408*``
the same way, and its own gcov, configured, is the remedy there; only LLVM writes ``402*``.
"""

import logging
import shutil
import stat
from pathlib import Path

import pytest

from otto.coverage.errors import CoverageInputError
from otto.coverage.tiers import TierConfig, TierToolchain
from otto.coverage.unit_toolchain import (
    ConfiguredTool,
    ConfiguredTools,
    UnitToolchains,
    resolve_configured,
)
from otto.host.errors import CoverageToolMissingError
from otto.host.toolchain_discovery import discover_toolchain_from_gcda
from tests.unit.cov._gcno import gcc9_notes, stamp_notes

DATA = Path(__file__).parent / "data"

# gcc 11.1.0's shape: an absolute cwd, support word 1, checksums that are not the stamp
GCC_SHAPED_B11_NOTES = gcc9_notes("/work", stamp=0x1234, support=1, funcs=[(1, 2, 0x9999)])


def _exe(bin_dir: Path, name: str) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    exe = bin_dir / name
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return exe


def _notes(directory: Path, *names: str) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    out = []
    for i, name in enumerate(names):
        dest = directory / f"{i}_{Path(name).name}"
        shutil.copyfile(DATA / name, dest)
        out.append(dest)
    return out


def _gcc_shaped_b11(directory: Path) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    notes = directory / "a.gcno"
    notes.write_bytes(GCC_SHAPED_B11_NOTES)
    return [notes]


@pytest.fixture
def path_bin(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", str(bin_dir))
    return bin_dir


def _unconfigured(directory: Path, notes: list[Path]):
    return UnitToolchains().resolve(ConfiguredTools(tier="unit"), "unit", directory, notes)


def _configured(reader: Path, directory: Path, notes: list[Path]):
    configured = ConfiguredTools(tier="unit", coverage_tool=ConfiguredTool(reader.name, reader))
    return UnitToolchains().resolve(configured, "unit", directory, notes)


@pytest.mark.parametrize("shape", ["clang21", "gcc-shaped", "header-only"])
def test_b11_notes_choose_llvm_cov_unconfigured(tmp_path, path_bin, caplog, shape):
    llvm_cov = _exe(path_bin, "llvm-cov")
    _exe(path_bin, "gcov-11")
    build = tmp_path / "build"
    if shape == "clang21":
        notes = _notes(build, "clang-21.1.8-same.gcno")
    elif shape == "gcc-shaped":
        notes = _gcc_shaped_b11(build)
    else:
        build.mkdir()
        notes = [build / "a.gcno"]
        notes[0].write_bytes((DATA / "clang-21.1.8-same.gcno").read_bytes()[:14])

    with caplog.at_level(logging.WARNING):
        tc = _unconfigured(build, notes)

    assert tc.gcov_bin == str(llvm_cov)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.mark.parametrize("shape", ["clang21", "gcc-shaped"])
def test_a_configured_llvm_cov_is_accepted_for_b11_notes(tmp_path, path_bin, shape):
    llvm_cov = _exe(path_bin, "llvm-cov")
    build = tmp_path / "build"
    if shape == "clang21":
        notes = _notes(build, "clang-21.1.8-same.gcno")
    else:
        notes = _gcc_shaped_b11(build)

    tc = _configured(llvm_cov, build, notes)

    assert tc.gcov_bin == str(llvm_cov)


@pytest.mark.parametrize("shape", ["clang21", "gcc-shaped"])
def test_a_configured_gnu_gcov_is_accepted_for_b11_notes(tmp_path, path_bin, shape):
    """The remedy for a gcc 11.1.0 build: name its gcov-11."""
    gcov_11 = _exe(path_bin, "gcov-11")
    build = tmp_path / "build"
    if shape == "clang21":
        notes = _notes(build, "clang-21.1.8-same.gcno")
    else:
        notes = _gcc_shaped_b11(build)

    tc = _configured(gcov_11, build, notes)

    assert tc.gcov_bin == str(gcov_11)


@pytest.mark.parametrize(
    "order",
    [
        ("clang-21.1.8-same.gcno", "clang-18.1.3-same.gcno"),
        ("clang-18.1.3-same.gcno", "clang-21.1.8-same.gcno"),
    ],
    ids=["B11-first", "408-first"],
)
def test_408_and_b11_notes_are_one_llvm_cov_directory(tmp_path, path_bin, order):
    llvm_cov = _exe(path_bin, "llvm-cov")
    build = tmp_path / "build"
    notes = _notes(build, *order)

    assert _unconfigured(build, notes).gcov_bin == str(llvm_cov)


@pytest.mark.parametrize(
    "order",
    [
        ("clang-21.1.8-same.gcno", "clang-18.1.3-same.gcno"),
        ("clang-18.1.3-same.gcno", "clang-21.1.8-same.gcno"),
    ],
    ids=["B11-first", "408-first"],
)
def test_a_configured_gnu_gcov_is_refused_when_any_notes_are_408(tmp_path, path_bin, order):
    """GNU gcov reads B11*, never 408*: one 408* file refuses it, whichever file comes first."""
    gcov_11 = _exe(path_bin, "gcov-11")
    build = tmp_path / "build"
    notes = _notes(build, *order)
    (old,) = [n for n in notes if "clang-18" in n.name]

    with pytest.raises(CoverageInputError) as info:
        _configured(gcov_11, build, notes)

    message = str(info.value)
    assert str(old) in message  # the evidence is the 408* file, whatever its position
    assert "'408*'" in message
    assert "'B11*'" not in message


def test_a_directory_of_clang21_and_gcc15_notes_is_refused(tmp_path, path_bin):
    build = tmp_path / "build"
    notes = _notes(build, "clang-21.1.8-same.gcno", "gcc-15.2.0-same.gcno")

    with pytest.raises(CoverageInputError) as info:
        _unconfigured(build, notes)

    assert str(info.value) == (
        f"unit tier unit: {build} holds notes for more than one reader — "
        f"{notes[0]} is llvm-cov's (gcov stamp 'B11*') and {notes[1]} is gcc 15's (gcov stamp "
        "'B52*'). No single reader decodes both; build them into separate directories."
    )


def test_a_tool_at_a_path_with_a_space_resolves(tmp_path):
    gcov = _exe(tmp_path / "my tools", "gcov-12")
    tier = TierConfig(
        name="unit",
        kind="unit",
        precedence=1,
        color="#000000",
        toolchain=TierToolchain(coverage_tool=str(gcov)),
    )

    configured = resolve_configured(tier, tmp_path)

    assert configured.coverage_tool is not None
    assert configured.coverage_tool.path == gcov


def test_a_product_and_a_unit_directory_build_one_toolchain_for_one_stamp(tmp_path, path_bin):
    """A product's ``.gcda`` and a unit directory's notes, both gcc 12's, yield one toolchain."""
    _exe(path_bin, "gcov-12")
    product = tmp_path / "cov" / "h" / "app"
    product.mkdir(parents=True)
    (product / "main.gcda").write_bytes(b"adcg" + stamp_notes(1)[4:])
    build = tmp_path / "build"
    build.mkdir()
    notes = build / "main.gcno"
    notes.write_bytes(stamp_notes(1))

    from_product = discover_toolchain_from_gcda(product, system_major=13)
    from_unit = UnitToolchains().resolve(ConfiguredTools(tier="unit"), "unit", build, [notes])

    assert from_product is not None
    assert from_product == from_unit


@pytest.mark.parametrize(
    ("fixture", "tool"),
    [
        ("gcc47/demo_main.gcno", "gcov-4.7"),
        ("gcc49/tiny.gcno", "gcov-4.9"),
        ("gcc5/tiny.gcno", "gcov-5"),
        ("gcc6/tiny.gcno", "gcov-6"),
        ("gcc7/tiny.gcno", "gcov-7"),
    ],
)
def test_old_gcc_notes_choose_their_releases_reader(tmp_path, path_bin, fixture, tool):
    want = _exe(path_bin, tool)
    _exe(path_bin, "gcov-4")
    build = tmp_path / "build"

    toolchain = _unconfigured(build, _notes(build, fixture))

    assert toolchain.gcov_bin == str(want)


@pytest.mark.parametrize(
    ("first", "second", "names"),
    [
        (
            "gcc5/tiny.gcno",
            "gcc7/tiny.gcno",
            ("gcc 5's (gcov stamp '504*')", "gcc 7's (gcov stamp 'A75*')"),
        ),
        (
            "gcc47/demo_main.gcno",
            "gcc49/tiny.gcno",
            ("gcc 4.7's (gcov stamp '407*')", "gcc 4.9's (gcov stamp '409*')"),
        ),
    ],
)
def test_two_old_gcc_releases_in_one_directory_are_refused(
    tmp_path, path_bin, first, second, names
):
    build = tmp_path / "build"

    with pytest.raises(CoverageInputError) as info:
        _unconfigured(build, _notes(build, first, second))

    for name in names:
        assert name in str(info.value)


def test_a_configured_gnu_gcov_is_accepted_for_gcc5_notes(tmp_path, path_bin):
    gcov = _exe(tmp_path / "tools", "gcov-5")
    build = tmp_path / "build"

    toolchain = _configured(gcov, build, _notes(build, "gcc5/tiny.gcno"))

    assert toolchain.gcov_bin == str(gcov)


@pytest.mark.parametrize("name", ["gcov", "gcov-4.8", "x86_64-linux-gnu-gcov"])
def test_a_configured_gnu_gcov_is_accepted_for_gcc48_notes(tmp_path, path_bin, name):
    """gcc 4.8 writes ``408*``, clang's stamp too: the remedy is to name its own gcov."""
    gcov = _exe(tmp_path / "opt" / "gcc48" / "bin", name)
    build = tmp_path / "build"

    toolchain = _configured(gcov, build, _notes(build, "gcc48/tiny.gcno"))

    assert toolchain.gcov_bin == str(gcov)


def test_a_gcov_named_for_another_major_is_refused_for_408_notes(tmp_path, path_bin):
    gcov_13 = _exe(path_bin, "gcov-13")
    build = tmp_path / "build"
    notes = _notes(build, "gcc48/tiny.gcno")

    with pytest.raises(CoverageInputError) as info:
        _configured(gcov_13, build, notes)

    assert "'408*'" in str(info.value)
    assert "its name gives release 13, not gcc 4.8's" in str(info.value)


@pytest.mark.parametrize("name", ["gcov", "arm-none-eabi-gcov", "gcov-13"])
def test_a_configured_gnu_gcov_is_refused_for_402_notes(tmp_path, path_bin, name):
    """Only LLVM writes ``402*``; no GNU gcov reads it."""
    gcov = _exe(path_bin, name)
    build = tmp_path / "build"
    build.mkdir()
    notes = build / "a.gcno"
    notes.write_bytes(stamp_notes(0x1234, "402*"))

    with pytest.raises(CoverageInputError) as info:
        _configured(gcov, build, [notes])

    assert "a GNU gcov cannot read gcov stamp 402*" in str(info.value)


_ACCEPT = None
_ANY_GNU = "a GNU gcov cannot read gcov stamp 402*"
_OTHER_RELEASE = "not gcc 4.8's, and only gcc 4.8's own gcov reads gcov stamp 408*"


@pytest.mark.parametrize(
    ("reader", "stamp", "refusal"),
    [
        ("gcov", "402*", _ANY_GNU),
        ("gcov-4.8", "402*", _ANY_GNU),
        ("gcov-4.9", "402*", _ANY_GNU),
        ("gcov-4", "402*", _ANY_GNU),
        ("x86_64-linux-gnu-gcov-4.9", "402*", _ANY_GNU),
        ("/opt/gcc48/bin/gcov", "402*", _ANY_GNU),
        ("llvm-gcov-13", "402*", _ACCEPT),
        ("gcov", "408*", _ACCEPT),
        ("arm-none-eabi-gcov", "408*", _ACCEPT),
        ("/opt/gcc48/bin/gcov", "408*", _ACCEPT),
        ("gcov-4.8", "408*", _ACCEPT),
        ("gcov-4", "408*", _ACCEPT),
        ("x86_64-linux-gnu-gcov-4.8", "408*", _ACCEPT),
        ("gcov-4.9", "408*", _OTHER_RELEASE),
        ("gcov-4.7", "408*", _OTHER_RELEASE),
        ("gcov-4.8.5", "402*", _ANY_GNU),
        ("x86_64-pc-linux-gnu-gcov-4.8.5", "402*", _ANY_GNU),
        ("gcov-4.8.5", "408*", _ACCEPT),
        ("x86_64-pc-linux-gnu-gcov-4.8.5", "408*", _ACCEPT),
        ("gcov-4.9.1", "408*", _OTHER_RELEASE),
        ("gcov-4.9.4", "408*", _OTHER_RELEASE),
        ("gcov-13.3.0", "408*", _OTHER_RELEASE),
        ("gcov-48", "408*", "its name gives release 48, not gcc 4.8's"),
        ("gcov-13", "408*", _OTHER_RELEASE),
        ("x86_64-linux-gnu-gcov-4.9", "408*", _OTHER_RELEASE),
        ("/usr/bin/gcov-13", "408*", _OTHER_RELEASE),
        ("llvm-gcov-13", "408*", _ACCEPT),
        ("gcov-11", "B11*", _ACCEPT),
        ("gcov", "B11*", _ACCEPT),
    ],
)
def test_a_configured_readers_name_against_llvm_cov_stamps(
    tmp_path, path_bin, reader, stamp, refusal
):
    # an absolute reader keeps its directories, under tmp_path
    where = tmp_path / "tools" / Path(reader).parent.relative_to(Path(reader).anchor or ".")
    gcov = _exe(where, Path(reader).name)
    build = tmp_path / "build"
    build.mkdir()
    notes = build / "a.gcno"
    notes.write_bytes(stamp_notes(0x1234, stamp))

    if refusal is None:
        assert _configured(gcov, build, [notes]).gcov_bin == str(gcov)
    else:
        with pytest.raises(CoverageInputError) as info:
            _configured(gcov, build, [notes])
        assert refusal in str(info.value)
        assert f"'{stamp}'" in str(info.value)


@pytest.mark.parametrize(
    "reader",
    ["gcov", "arm-none-eabi-gcov", "gcov-4.8", "gcov-4.8.5", "x86_64-pc-linux-gnu-gcov-4.8.5"],
)
@pytest.mark.parametrize(
    "order",
    [("gcc48/tiny.gcno", "clang-21.1.8-same.gcno"), ("clang-21.1.8-same.gcno", "gcc48/tiny.gcno")],
    ids=["408-first", "B11-first"],
)
def test_a_gnu_gcov_is_refused_over_408_and_b11_notes_together(tmp_path, path_bin, reader, order):
    """gcc 4.8's gcov reads 408*, gcc 11's B11*: no one GNU gcov reads both."""
    gcov = _exe(tmp_path / "opt" / "bin", reader)
    build = tmp_path / "build"
    notes = _notes(build, *order)

    with pytest.raises(CoverageInputError) as info:
        _configured(gcov, build, notes)

    message = str(info.value)
    assert "no single GNU gcov reads both gcov stamps 408* and B11*" in message
    first, second = notes
    assert str(first) in message
    assert str(second) in message
    assert message.endswith(
        "Build the two into separate directories, or leave the reader to llvm-cov if clang "
        "wrote both."
    )
    assert "No single reader decodes both" not in message  # llvm-cov reads a clang pair


def _warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def _gcc48(version: bytes = b"*804", cut: int | None = None) -> bytes:
    raw = bytearray((DATA / "gcc48" / "tiny.gcno").read_bytes())
    raw[4:8] = version
    return bytes(raw if cut is None else raw[:cut])


UNIT_KINDS = {
    "gcc": _gcc48(),
    "gcc-408R": _gcc48(b"R804"),
    "clang": (DATA / "clang18" / "tiny.gcno").read_bytes(),
    "unknown": _gcc48(cut=40),
    "unknown-408R": _gcc48(b"R804", cut=40),
    "neutral": _gcc48(cut=12),
    "b11": (DATA / "clang-21.1.8-same.gcno").read_bytes(),
    "gcc5": (DATA / "gcc5" / "tiny.gcno").read_bytes(),
}


def _kinds(directory: Path, kinds: list[str]) -> list[Path]:
    """Write one notes file per kind; the list's order is the order the resolver reads."""
    directory.mkdir(parents=True, exist_ok=True)
    out = []
    for i, kind in enumerate(kinds):
        path = directory / f"{i}_{kind}.gcno"
        path.write_bytes(UNIT_KINDS[kind])
        out.append(path)
    return out


@pytest.mark.parametrize(
    "kinds",
    [["gcc"], ["gcc", "gcc-408R"], ["gcc-408R"], ["gcc", "neutral"], ["gcc-408R", "neutral"]],
)
def test_gcc_written_notes_choose_gcov_4_8_in_either_order(tmp_path, path_bin, caplog, kinds):
    want = _exe(path_bin, "gcov-4.8")
    _exe(path_bin, "llvm-cov")
    with caplog.at_level(logging.WARNING):
        for first in (True, False):
            build = tmp_path / str(first)
            notes = _kinds(build, kinds)
            notes = notes if first else notes[::-1]
            assert _unconfigured(build, notes).gcov_bin == str(want)
    assert _warnings(caplog) == []


@pytest.mark.parametrize(
    ("kinds", "gcc", "others"),
    [
        (["gcc", "clang"], 1, 1),
        (["gcc", "unknown"], 1, 1),
        (["gcc", "b11"], 1, 1),
        (["gcc-408R", "clang"], 1, 1),
        (["gcc-408R", "unknown-408R"], 1, 1),
        (["gcc", "gcc-408R", "clang"], 2, 1),
    ],
)
def test_mixed_notes_choose_llvm_cov_with_one_warning_in_either_order(
    tmp_path, path_bin, caplog, kinds, gcc, others
):
    """No refusal: a directory not wholly gcc 4.8's is read by llvm-cov, and the user is told.

    A system gcov 4.8 is on PATH too: the default reader is never chosen for a 408 set.
    """
    llvm_cov = _exe(path_bin, "llvm-cov")
    _exe(path_bin, "gcov-4.8")
    gcov = _exe(path_bin, "gcov")
    gcov.write_text("#!/bin/sh\necho 'gcov (GCC) 4.8.5'\n")
    for first in (True, False):
        caplog.clear()
        build = tmp_path / str(first)
        notes = _kinds(build, kinds)
        notes = notes if first else notes[::-1]

        with caplog.at_level(logging.WARNING):
            toolchain = _unconfigured(build, notes)

        assert toolchain.gcov_bin == str(llvm_cov)
        (warning,) = _warnings(caplog)
        assert (
            f"{build} holds {gcc + others} coverage files: {gcc} written by gcc 4.8, {others} "
            "not recognised as gcc 4.8's, so gcov 4.8 is not used and llvm-cov reads them all; "
            "each call in the gcc 4.8 files counts as two extra branches. Keep the gcc 4.8 "
            "objects in a directory of their own."
        ) in warning


@pytest.mark.parametrize("kinds", [["clang"], ["unknown-408R"], ["clang", "unknown"]])
def test_notes_with_no_gcc_file_choose_llvm_cov_silently(tmp_path, path_bin, caplog, kinds):
    llvm_cov = _exe(path_bin, "llvm-cov")
    _exe(path_bin, "gcov-4.8")
    gcov = _exe(path_bin, "gcov")
    gcov.write_text("#!/bin/sh\necho 'gcov (GCC) 4.8.5'\n")
    build = tmp_path / "build"

    with caplog.at_level(logging.WARNING):
        toolchain = _unconfigured(build, _kinds(build, kinds))

    assert toolchain.gcov_bin == str(llvm_cov)
    assert _warnings(caplog) == []


def test_gcc48_notes_choose_a_system_gcov_4_8(tmp_path, path_bin):
    gcov = _exe(path_bin, "gcov")
    _exe(path_bin, "llvm-cov")
    gcov.write_text("#!/bin/sh\necho 'gcov (Ubuntu 4.8.4-2ubuntu1~14.04.4) 4.8.4'\n")
    build = tmp_path / "build"

    assert _unconfigured(build, _kinds(build, ["gcc"])).gcov_bin == str(gcov)


@pytest.mark.parametrize("kind", ["gcc", "gcc-408R"])
def test_gcc48_notes_without_gcov_4_8_keep_llvm_cov_with_one_warning(
    tmp_path, path_bin, caplog, kind
):
    llvm_cov = _exe(path_bin, "llvm-cov")
    build = tmp_path / "build"

    with caplog.at_level(logging.WARNING):
        toolchain = _unconfigured(build, _kinds(build, [kind]))

    assert toolchain.gcov_bin == str(llvm_cov)
    (warning,) = _warnings(caplog)
    assert "gcc 4.8 wrote the 1 coverage file in" in warning
    assert "so llvm-cov reads them" in warning


@pytest.mark.parametrize("kind", ["gcc", "gcc-408R", "unknown-408R"])
def test_no_warning_before_a_missing_llvm_cov(tmp_path, path_bin, caplog, kind):
    build = tmp_path / "build"

    with caplog.at_level(logging.WARNING), pytest.raises(CoverageToolMissingError):
        _unconfigured(build, _kinds(build, [kind]))

    assert _warnings(caplog) == []


def test_408r_beside_gcc5_notes_keeps_gcov_5_silently(tmp_path, path_bin, caplog):
    want = _exe(path_bin, "gcov-5")
    _exe(path_bin, "gcov-4.8")
    _exe(path_bin, "llvm-cov")
    build = tmp_path / "build"

    with caplog.at_level(logging.WARNING):
        toolchain = _unconfigured(build, _kinds(build, ["gcc5", "gcc-408R"]))

    assert toolchain.gcov_bin == str(want)
    assert _warnings(caplog) == []


@pytest.mark.parametrize("reader", ["llvm-cov", "gcov-4.8", "gcov"])
def test_a_configured_reader_wins_over_gcc48_and_clang_408_notes(tmp_path, path_bin, reader):
    """The user's choice wins: a configured reader is not routed, and a mix is not refused."""
    _exe(path_bin, "gcov-4.8")
    tool = _exe(tmp_path / "tools", reader)
    build = tmp_path / "build"

    for notes in (["gcc48/tiny.gcno"], ["gcc48/tiny.gcno", "clang18/tiny.gcno"]):
        toolchain = _configured(tool, build, _notes(build, *notes))
        assert toolchain.gcov_bin == str(tool)


def test_one_warning_per_report_across_directories(tmp_path, path_bin, caplog):
    _exe(path_bin, "llvm-cov")
    toolchains = UnitToolchains()

    with caplog.at_level(logging.WARNING):
        for d in ("one", "two", "three"):
            build = tmp_path / d
            toolchains.resolve(ConfiguredTools(tier="unit"), "unit", build, _kinds(build, ["gcc"]))

    assert len(_warnings(caplog)) == 1


@pytest.mark.parametrize("version", ["gcov (GCC) 13.3.0", "gcov (GCC) 4.8.5", "gcov (GCC) 4.7.3"])
def test_the_system_gcov_is_probed_once_per_report(tmp_path, path_bin, monkeypatch, version):
    gcov = _exe(path_bin, "gcov")
    gcov.write_text(f"#!/bin/sh\necho '{version}'\n")
    _exe(path_bin, "llvm-cov")
    _exe(path_bin, "gcov-5")
    calls = []
    real = __import__("otto.host.toolchain_discovery", fromlist=["_probe"])._probe

    def counting(argv):
        calls.append(argv)
        return real(argv)

    monkeypatch.setattr("otto.host.toolchain_discovery._probe", counting)
    toolchains = UnitToolchains()
    for d, kind in (("a", "gcc"), ("b", "gcc5"), ("c", "gcc")):
        build = tmp_path / d
        toolchains.resolve(ConfiguredTools(tier="unit"), "unit", build, _kinds(build, [kind]))

    assert calls == [["gcov", "--version"]]


def test_the_gcc48_family_is_not_llvm_cov(tmp_path):
    from otto.coverage.unit_toolchain import _one_family

    build = tmp_path / "build"
    family = _one_family("unit", build, _kinds(build, ["gcc"]), by_writer=True)
    assert family is not None
    assert family.name == "gcc 4.8"
    assert not family.is_llvm
    plain = _one_family("unit", build, _kinds(build, ["gcc"]), by_writer=False)
    assert plain is not None
    assert plain.is_llvm


def test_a_408_set_keeps_its_count_when_no_family_names_its_stamp(tmp_path):
    from otto.coverage.unit_toolchain import _one_family

    build = tmp_path / "build"
    family = _one_family("unit", build, _kinds(build, ["gcc-408R", "unknown-408R"]), by_writer=True)
    assert family is not None
    assert family.gcc48 is not None
    assert (family.gcc48.gcc, family.gcc48.others) == (1, 1)
