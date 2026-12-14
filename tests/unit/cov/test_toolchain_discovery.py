"""Tests for toolchain auto-discovery from ``.gcno`` files.

Discovery is stamp-based: the 8-byte ``.gcno`` header carries a gcov format
version (GCC writes its own release, e.g. ``B33*`` for 13.3; clang writes
``408*`` up to clang 20 and ``B11*`` from clang 21), and that stamp — not any
embedded compiler path, because .gcno files embed none — tells the coverage
pipeline which reader decodes the build's counters.

Header bytes in these tests are real ones observed from gcc 13.3 and
clang 18 (``oncg`` magic = little-endian file, stamp chars reversed on disk).
"""

import logging
import stat
import subprocess
from pathlib import Path

import pytest

from otto.host.errors import CoverageToolMissingError
from otto.host.toolchain_discovery import (
    StampSubject,
    discover_toolchain_from_gcda,
    discover_toolchain_from_gcno,
    gcov_argv,
    gcov_for_stamp,
    gcov_help_argv,
    gcov_help_capabilities,
    gcov_stamp_major,
    read_gcno_version,
    read_gcov_version,
    system_gcov_major,
)
from tests.unit.cov._gcno import gcc9_data, gcc9_notes

# Real on-disk headers: 4-byte magic + 4-byte version stamp.
GCC13_LE_HEADER = b"oncg*33B" + b"\x28\x88\xf5\x39"  # gcc 13.3, stamp word follows
CLANG18_LE_HEADER = b"oncg*804" + b"\xa2\x1c\x9d\x13"  # clang 18 (4.8 emulation)
GCC13_BE_HEADER = b"gcnoB33*" + b"\x28\x88\xf5\x39"  # big-endian target
CLANG_BE_HEADER = b"gcno408*" + b"\xa2\x1c\x9d\x13"

# .gcda headers share the layout; only the magic differs.
GCC13_LE_GCDA = b"adcg*33B" + b"\x28\x88\xf5\x39"
GCC12_LE_GCDA = b"adcg*42B" + b"\x28\x88\xf5\x39"
GCC9_LE_GCDA = b"adcg*59A" + b"\x28\x88\xf5\x39"
CLANG_LE_GCDA = b"adcg*804" + b"\xa2\x1c\x9d\x13"
GCC47_LE_GCDA = b"adcg*704" + b"\x00\x00\x00\x00"  # gcc 4.7: a digit lead
GCC13_BE_GCDA = b"gcdaB33*" + b"\x28\x88\xf5\x39"

# B11* files shaped the way gcc 11.1.0 writes them: notes with an absolute cwd
# and support word 1, data whose function checksums are not the build stamp.
# Only the stamp chooses the reader, so both still go to llvm-cov.
GCC_SHAPED_B11_NOTES = gcc9_notes("/work", stamp=0x1234, support=1, funcs=[(1, 2, 0x9999)])
GCC_SHAPED_B11_DATA = gcc9_data(stamp=0x1234, funcs=[(1, 2, 0x9999)])


def _write_gcov_file(path: Path, header: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header)
    return path


def _fake_tool(bin_dir: Path, name: str = "llvm-cov") -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    exe = bin_dir / name
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return exe


class TestReadGcnoVersion:
    def test_little_endian_gcc(self, tmp_path):
        gcno = _write_gcov_file(tmp_path / "a.gcno", GCC13_LE_HEADER)
        assert read_gcno_version(gcno) == "B33*"

    def test_little_endian_clang(self, tmp_path):
        gcno = _write_gcov_file(tmp_path / "a.gcno", CLANG18_LE_HEADER)
        assert read_gcno_version(gcno) == "408*"

    def test_big_endian_gcc(self, tmp_path):
        """A big-endian target's .gcno stores magic and stamp unreversed."""
        gcno = _write_gcov_file(tmp_path / "a.gcno", GCC13_BE_HEADER)
        assert read_gcno_version(gcno) == "B33*"

    def test_big_endian_clang(self, tmp_path):
        gcno = _write_gcov_file(tmp_path / "a.gcno", CLANG_BE_HEADER)
        assert read_gcno_version(gcno) == "408*"

    def test_truncated_file_returns_none(self, tmp_path):
        gcno = _write_gcov_file(tmp_path / "a.gcno", b"oncg")
        assert read_gcno_version(gcno) is None

    def test_not_a_gcno_returns_none(self, tmp_path):
        gcno = _write_gcov_file(tmp_path / "a.gcno", b"\x7fELF\x02\x01\x01\x00")
        assert read_gcno_version(gcno) is None

    def test_missing_file_returns_none(self, tmp_path):
        assert read_gcno_version(tmp_path / "nope.gcno") is None


class TestDiscoverToolchainFromGcno:
    """Family detection: clang stamps resolve to llvm-cov; GCC stamps mean
    the default gcov already applies (a cross-GCC toolchain cannot be located
    from the .gcno alone and must be configured on the host)."""

    def test_clang_build_resolves_llvm_cov(self, tmp_path, monkeypatch):
        _write_gcov_file(tmp_path / "build" / "obj" / "a.gcno", CLANG18_LE_HEADER)
        llvm_cov = _fake_tool(tmp_path / "bin")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        tc = discover_toolchain_from_gcno(tmp_path / "build")

        assert tc is not None
        assert tc.gcov_bin == str(llvm_cov)

    def test_clang_build_resolves_versioned_llvm_cov(self, tmp_path, monkeypatch):
        """Ubuntu/Debian ship only ``llvm-cov-<N>`` unless the meta package
        is installed; the highest version wins."""
        _write_gcov_file(tmp_path / "build" / "a.gcno", CLANG18_LE_HEADER)
        _fake_tool(tmp_path / "bin", "llvm-cov-17")
        want = _fake_tool(tmp_path / "bin", "llvm-cov-18")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        tc = discover_toolchain_from_gcno(tmp_path / "build")

        assert tc is not None
        assert tc.gcov_bin == str(want)

    @pytest.mark.parametrize(
        ("header", "stamp"),
        [(CLANG18_LE_HEADER, "408*"), (GCC_SHAPED_B11_NOTES, "B11*")],
        ids=["408", "B11"],
    )
    def test_an_llvm_cov_stamp_without_llvm_cov_fails_naming_llvm(
        self, tmp_path, monkeypatch, header, stamp
    ):
        _write_gcov_file(tmp_path / "build" / "a.gcno", header)
        _fake_tool(tmp_path / "bin", "gcov-11")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        with pytest.raises(CoverageToolMissingError) as info:
            discover_toolchain_from_gcno(tmp_path / "build")

        message = str(info.value)
        assert str(tmp_path / "build") in message
        assert f"gcov stamp {stamp!r}" in message
        assert "`apt install llvm`" in message
        assert "gcc-11" not in message

    def test_gcc_build_returns_none(self, tmp_path, monkeypatch):
        """GCC-family stamp: no override — the merger's default gcov applies."""
        _write_gcov_file(tmp_path / "build" / "a.gcno", GCC13_LE_HEADER)
        _fake_tool(tmp_path / "bin")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        assert discover_toolchain_from_gcno(tmp_path / "build") is None

    def test_no_gcno_files_returns_none(self, tmp_path):
        (tmp_path / "build").mkdir()
        assert discover_toolchain_from_gcno(tmp_path / "build") is None

    def test_missing_dir_returns_none(self, tmp_path):
        assert discover_toolchain_from_gcno(tmp_path / "nope") is None

    def test_skips_unreadable_gcno_and_uses_next(self, tmp_path, monkeypatch):
        _write_gcov_file(tmp_path / "build" / "a_bad.gcno", b"oncg")  # truncated
        _write_gcov_file(tmp_path / "build" / "b_good.gcno", CLANG18_LE_HEADER)
        llvm_cov = _fake_tool(tmp_path / "bin")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        tc = discover_toolchain_from_gcno(tmp_path / "build")

        assert tc is not None
        assert tc.gcov_bin == str(llvm_cov)


class TestReadGcovVersion:
    """One reader for both file kinds: the stamp sits at the same offset."""

    def test_little_endian_gcda(self, tmp_path):
        path = _write_gcov_file(tmp_path / "a.gcda", GCC12_LE_GCDA)
        assert read_gcov_version(path) == "B24*"

    def test_big_endian_gcda(self, tmp_path):
        path = _write_gcov_file(tmp_path / "a.gcda", GCC13_BE_GCDA)
        assert read_gcov_version(path) == "B33*"

    def test_clang_gcda(self, tmp_path):
        path = _write_gcov_file(tmp_path / "a.gcda", CLANG_LE_GCDA)
        assert read_gcov_version(path) == "408*"

    def test_gcno_still_reads(self, tmp_path):
        path = _write_gcov_file(tmp_path / "a.gcno", GCC13_LE_HEADER)
        assert read_gcov_version(path) == "B33*"
        assert read_gcno_version(path) == "B33*"

    def test_other_magic_returns_none(self, tmp_path):
        path = _write_gcov_file(tmp_path / "a.gcda", b"\x7fELF\x02\x01\x01\x00")
        assert read_gcov_version(path) is None


class TestGcovStampMajor:
    """gcc's word is <lead letter><major digit><minor digit>*: 'A' for 5-9,
    'B' for 10-19, each later letter adding ten. gcc 4 and clang write a
    digit lead, which is no gcc 5+ major."""

    @pytest.mark.parametrize(
        ("stamp", "major"),
        [("A95*", 9), ("B05*", 10), ("B24*", 12), ("B33*", 13), ("B42*", 14), ("C01*", 20)],
    )
    def test_letter_lead_decodes(self, stamp, major):
        assert gcov_stamp_major(stamp) == major

    @pytest.mark.parametrize("stamp", ["408*", "402*", "407*", "B*4*", "", "B2", "b24*"])
    def test_anything_else_decodes_to_none(self, stamp):
        assert gcov_stamp_major(stamp) is None


class TestSystemGcovMajor:
    def _run(self, monkeypatch, *, stdout="", returncode=0, raises=None):
        calls = []

        def fake_run(argv, **kwargs):
            calls.append(argv)
            if raises is not None:
                raise raises
            return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr="")

        monkeypatch.setattr(subprocess, "run", fake_run)
        return calls

    def test_reads_the_major_from_the_first_line(self, monkeypatch):
        calls = self._run(
            monkeypatch,
            stdout="gcov (Ubuntu 13.3.0-6ubuntu2~24.04.1) 13.3.0\nCopyright (C) 2023\n",
        )
        assert system_gcov_major() == 13
        assert calls == [["gcov", "--version"]]

    def test_probes_the_tool_it_is_given(self, monkeypatch):
        calls = self._run(monkeypatch, stdout="gcov-9 (Ubuntu 9.5.0-6ubuntu2) 9.5.0\n")
        assert system_gcov_major("/usr/bin/gcov-9") == 9
        assert calls == [["/usr/bin/gcov-9", "--version"]]

    def test_takes_the_last_version_on_the_line(self, monkeypatch):
        """A packager's build string can carry its own version-like token
        before gcov's actual version — crosstool-NG's ``1.25.0.196_227d99d``
        must not be mistaken for the major."""
        self._run(
            monkeypatch,
            stdout="gcov (crosstool-NG 1.25.0.196_227d99d) 12.2.0\n",
        )
        assert system_gcov_major() == 12

    def test_a_missing_tool_is_none(self, monkeypatch):
        self._run(monkeypatch, raises=FileNotFoundError("gcov"))
        assert system_gcov_major() is None

    def test_a_failing_tool_is_none(self, monkeypatch):
        self._run(
            monkeypatch,
            stdout="gcov (Ubuntu 13.3.0-6ubuntu2) 13.3.0\n",
            returncode=1,
        )
        assert system_gcov_major() is None

    def test_empty_stdout_is_none(self, monkeypatch):
        self._run(monkeypatch, stdout="", returncode=0)
        assert system_gcov_major() is None

    def test_no_version_in_the_output_is_none(self, monkeypatch):
        self._run(monkeypatch, stdout="gcov: unknown option\n")
        assert system_gcov_major() is None


def test_gcov_capabilities_come_from_long_options():
    help_text = "  -a, --all-blocks   x\n  -t, --stdout   y\n  -i, --json-format  z\n"
    assert gcov_help_capabilities(help_text) == frozenset({"all-blocks", "stdout", "json-format"})


def test_llvm_capabilities_come_from_short_options():
    help_text = (
        "  -i    - Alias for --intermediate-format\n"
        "  -p    - Preserve path components\n"
        "  -t    - Print to stdout\n"
    )
    assert gcov_help_capabilities(help_text) == frozenset(
        {"intermediate-format", "preserve-paths", "stdout"}
    )


def test_gcov_argv():
    assert gcov_argv("/usr/bin/gcov-13") == ["/usr/bin/gcov-13"]
    assert gcov_argv("/usr/bin/llvm-cov-18") == ["/usr/bin/llvm-cov-18", "gcov"]
    assert gcov_help_argv("gcov-9") == ["gcov-9", "--help"]
    assert gcov_help_argv("llvm-cov") == ["llvm-cov", "gcov", "--help"]


def _gcda_dir(root: Path, host: str, product: str, header: bytes) -> Path:
    """A ``<cov>/<host>/<product>`` directory holding one ``.gcda`` with *header*."""
    d = root / "cov" / host / product
    _write_gcov_file(d / "obj" / "main.gcda", header)
    return d


class TestDiscoverToolchainFromGcda:
    """Per gcda directory: the stamp names the family and the GCC major; the
    tool comes from PATH; a missing tool is a named failure, never a
    fall-through to a gcov that would refuse the data."""

    def test_an_llvm_stamp_resolves_llvm_cov(self, tmp_path, monkeypatch):
        d = _gcda_dir(tmp_path, "test1", "app", CLANG_LE_GCDA)
        llvm_cov = _fake_tool(tmp_path / "bin")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        tc = discover_toolchain_from_gcda(d, system_major=13)

        assert tc is not None
        assert tc.gcov_bin == str(llvm_cov)
        assert tc.sysroot == Path("/")

    def test_the_system_major_is_the_default(self, tmp_path, monkeypatch):
        d = _gcda_dir(tmp_path, "test1", "app", GCC13_LE_GCDA)
        _fake_tool(tmp_path / "bin", "gcov-13")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        assert discover_toolchain_from_gcda(d, system_major=13) is None

    def test_another_major_resolves_its_gcov(self, tmp_path, monkeypatch):
        d = _gcda_dir(tmp_path, "test1", "app", GCC12_LE_GCDA)
        gcov_12 = _fake_tool(tmp_path / "bin", "gcov-12")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        tc = discover_toolchain_from_gcda(d, system_major=13)

        assert tc is not None
        assert tc.gcov_bin == str(gcov_12)

    def test_an_unprobed_system_major_resolves_every_gcc_by_name(self, tmp_path, monkeypatch):
        d = _gcda_dir(tmp_path, "test1", "app", GCC13_LE_GCDA)
        gcov_13 = _fake_tool(tmp_path / "bin", "gcov-13")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        tc = discover_toolchain_from_gcda(d, system_major=None)

        assert tc is not None
        assert tc.gcov_bin == str(gcov_13)

    def test_an_undecodable_stamp_is_the_default_with_a_warning(self, tmp_path, caplog):
        d = _gcda_dir(tmp_path, "test1", "app", b"adcg*904" + b"\x00" * 4)  # gcc 4.9

        with caplog.at_level(logging.WARNING):
            assert discover_toolchain_from_gcda(d, system_major=13) is None

        assert [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING] == [
            (
                f"{d}: gcov stamp '409*' (from main.gcda) decodes to no GCC major; "
                "using the default gcov"
            )
        ]

    def test_no_readable_gcda_is_none_without_a_warning(self, tmp_path, caplog):
        d = tmp_path / "cov" / "test1" / "app"
        d.mkdir(parents=True)
        (d / "short.gcda").write_bytes(b"adcg")

        with caplog.at_level(logging.WARNING):
            assert discover_toolchain_from_gcda(d, system_major=13) is None

        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    def test_a_missing_gcov_major_is_a_named_failure(self, tmp_path, monkeypatch):
        d = _gcda_dir(tmp_path, "test2", "otto_kmod_demo", GCC12_LE_GCDA)
        monkeypatch.setenv("PATH", str(tmp_path / "emptybin"))

        with pytest.raises(CoverageToolMissingError) as info:
            discover_toolchain_from_gcda(d, system_major=13)

        message = str(info.value)
        for part in (
            "test2",
            "otto_kmod_demo",
            "'B24*'",
            "gcc 12",
            "gcov-12",
            "apt install gcc-12",
            "toolchain.gcov",
        ):
            assert part in message, part

    def test_407_stamp_maps_to_gcov_4_7(self, tmp_path, monkeypatch):
        d = _gcda_dir(tmp_path, "test2", "otto_kmod_demo", GCC47_LE_GCDA)
        gcov_47 = _fake_tool(tmp_path / "bin", "gcov-4.7")
        _fake_tool(tmp_path / "bin", "gcov-4")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        tc = discover_toolchain_from_gcda(d, system_major=13)

        assert tc is not None
        assert tc.gcov_bin == str(gcov_47)

    def test_407_stamp_without_gcov_4_7_raises(self, tmp_path, monkeypatch):
        d = _gcda_dir(tmp_path, "test2", "otto_kmod_demo", GCC47_LE_GCDA)
        _fake_tool(tmp_path / "bin", "gcov")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        with pytest.raises(CoverageToolMissingError) as info:
            discover_toolchain_from_gcda(d, system_major=None)

        message = str(info.value)
        for part in (
            "test2",
            "otto_kmod_demo",
            "'407*'",
            "gcc 4.7",
            "`gcov-4.7`",
            "toolchain.gcov",
        ):
            assert part in message, part
        # No current distribution packages gcc 4.7: the remedy is the host setting alone.
        assert "apt install" not in message

    def test_a_missing_llvm_cov_is_a_named_failure(self, tmp_path, monkeypatch):
        d = _gcda_dir(tmp_path, "test1", "app", CLANG_LE_GCDA)
        monkeypatch.setenv("PATH", str(tmp_path / "emptybin"))

        with pytest.raises(CoverageToolMissingError) as info:
            discover_toolchain_from_gcda(d, system_major=13)

        message = str(info.value)
        for part in (
            "test1",
            "app",
            "'408*'",
            "llvm-cov",
            "apt install llvm",
            "toolchain.gcov",
        ):
            assert part in message, part
        assert "clang" not in message  # the stamp names its reader, never a compiler

    def test_a_chosen_tool_is_logged_once_at_info(self, tmp_path, monkeypatch, caplog):
        d = _gcda_dir(tmp_path, "test1", "app", GCC12_LE_GCDA)
        gcov_12 = _fake_tool(tmp_path / "bin", "gcov-12")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        with caplog.at_level(logging.INFO, logger="otto.host.toolchain_discovery"):
            discover_toolchain_from_gcda(d, system_major=13)

        lines = [r.message for r in caplog.records if r.levelno == logging.INFO]
        assert len(lines) == 1
        assert "test1" in lines[0]
        assert "app" in lines[0]
        assert "B24*" in lines[0]
        assert str(gcov_12) in lines[0]


_UNIT = StampSubject(
    name="unit tier unit/app (directory /p/build/app-tests)",
    log="unit unit/app",
    remedy="set `coverage.tiers.unit.toolchain.coverage_tool`",
    where=Path("/p/build/app-tests"),
)


class TestGcovForStampSubject:
    """The stamp rule names whatever subject its caller gives it, and that subject's remedy."""

    def test_a_missing_major_names_the_unit_subject_and_no_host(self, tmp_path, monkeypatch):
        monkeypatch.setenv("PATH", str(tmp_path / "emptybin"))

        with pytest.raises(CoverageToolMissingError) as info:
            gcov_for_stamp("B24*", tmp_path / "a.gcno", system_major=13, subject=_UNIT)

        message = str(info.value)
        assert message == (
            "Coverage data for unit tier unit/app (directory /p/build/app-tests) was written by "
            "gcc 12 (gcov stamp 'B24*') and needs `gcov-12` to read it, but no `gcov-12` is on "
            "PATH. Install it (`apt install gcc-12`), or set "
            "`coverage.tiers.unit.toolchain.coverage_tool`."
        )
        assert "host" not in message

    def test_a_missing_llvm_cov_names_the_unit_subject(self, tmp_path, monkeypatch):
        monkeypatch.setenv("PATH", str(tmp_path / "emptybin"))

        with pytest.raises(CoverageToolMissingError, match="unit tier unit/app") as info:
            gcov_for_stamp("408*", tmp_path / "a.gcno", system_major=13, subject=_UNIT)

        assert "`coverage.tiers.unit.toolchain.coverage_tool`" in str(info.value)
        assert "host" not in str(info.value)

    def test_the_chosen_tool_is_logged_under_the_subject(self, tmp_path, monkeypatch, caplog):
        gcov_12 = _fake_tool(tmp_path / "bin", "gcov-12")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        with caplog.at_level(logging.INFO, logger="otto.host.toolchain_discovery"):
            got = gcov_for_stamp("B24*", tmp_path / "a.gcno", system_major=13, subject=_UNIT)

        assert got == gcov_12
        assert [r.message for r in caplog.records] == [
            f"unit unit/app: gcov stamp 'B24*' is gcc 12's; reading counters with {gcov_12}"
        ]

    def test_the_system_major_and_an_undecodable_stamp_mean_the_default(self, tmp_path):
        assert gcov_for_stamp("B33*", tmp_path / "a", system_major=13, subject=_UNIT) is None
        assert gcov_for_stamp("409*", tmp_path / "a", system_major=13, subject=_UNIT) is None


DATA = Path(__file__).parent / "data"


def _fixture(name: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes((DATA / name).read_bytes())
    return dest


class TestB11IsReadByLlvmCov:
    """``B11*`` is one of llvm-cov's stamps (clang 21 writes it by default), and a file's
    12-byte header alone chooses its reader, whatever the rest of the file holds."""

    @pytest.mark.parametrize(
        ("name", "raw"),
        [
            ("a.gcno", GCC_SHAPED_B11_NOTES),
            ("a.gcda", GCC_SHAPED_B11_DATA),
            ("a.gcda", b"adcg*11B" + b"\x01\x00\x00\x00"),
        ],
        ids=["gcc-shaped-notes", "gcc-shaped-data", "header-only"],
    )
    def test_gcov_for_stamp_reads_b11_with_llvm_cov(self, tmp_path, monkeypatch, caplog, name, raw):
        sample = _write_gcov_file(tmp_path / name, raw)
        llvm_cov = _fake_tool(tmp_path / "bin")
        _fake_tool(tmp_path / "bin", "gcov-11")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        with caplog.at_level(logging.INFO, logger="otto.host.toolchain_discovery"):
            got = gcov_for_stamp("B11*", sample, system_major=13, subject=_UNIT)

        assert got == llvm_cov
        assert [r.getMessage() for r in caplog.records] == [
            (
                f"unit unit/app: gcov stamp 'B11*' is llvm-cov's (stamps 402*/408*/B11*); "
                f"reading counters with {llvm_cov}"
            )
        ]

    @pytest.mark.parametrize(
        "raw",
        [GCC_SHAPED_B11_DATA, b"adcg*11B" + b"\x01\x00\x00\x00"],
        ids=["gcc-shaped", "header-only"],
    )
    def test_a_b11_data_directory_resolves_llvm_cov(self, tmp_path, monkeypatch, raw):
        d = tmp_path / "cov" / "test1" / "app"
        _write_gcov_file(d / "obj" / "a.gcda", raw)
        llvm_cov = _fake_tool(tmp_path / "bin")
        _fake_tool(tmp_path / "bin", "gcov-11")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        tc = discover_toolchain_from_gcda(d, system_major=13)

        assert tc is not None
        assert tc.gcov_bin == str(llvm_cov)

    @pytest.mark.parametrize(
        "raw",
        [GCC_SHAPED_B11_NOTES, b"oncg*11B" + b"\x01\x00\x00\x00"],
        ids=["gcc-shaped", "header-only"],
    )
    def test_a_b11_notes_directory_resolves_llvm_cov(self, tmp_path, monkeypatch, raw):
        _write_gcov_file(tmp_path / "build" / "a.gcno", raw)
        llvm_cov = _fake_tool(tmp_path / "bin")
        _fake_tool(tmp_path / "bin", "gcov-11")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        tc = discover_toolchain_from_gcno(tmp_path / "build")

        assert tc is not None
        assert tc.gcov_bin == str(llvm_cov)

    def test_real_clang21_notes_and_data_resolve_llvm_cov(self, tmp_path, monkeypatch):
        _fixture("clang-21.1.8-same.gcno", tmp_path / "build" / "a.gcno")
        d = tmp_path / "cov" / "test1" / "app"
        _fixture("clang-21.1.8-run.gcda", d / "obj" / "a.gcda")
        llvm_cov = _fake_tool(tmp_path / "bin")
        _fake_tool(tmp_path / "bin", "gcov-11")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        from_notes = discover_toolchain_from_gcno(tmp_path / "build")
        from_data = discover_toolchain_from_gcda(d, system_major=13)

        assert from_notes is not None
        assert from_data is not None
        assert from_notes.gcov_bin == from_data.gcov_bin == str(llvm_cov)

    def test_a_missing_llvm_cov_for_b11_fails_naming_llvm_never_gcov_11(
        self, tmp_path, monkeypatch
    ):
        d = tmp_path / "cov" / "test1" / "app"
        _write_gcov_file(d / "a.gcda", GCC_SHAPED_B11_DATA)
        _fake_tool(tmp_path / "bin", "gcov-11")  # installed, and still not the reader
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        with pytest.raises(CoverageToolMissingError) as info:
            discover_toolchain_from_gcda(d, system_major=13)

        assert str(info.value) == (
            "Coverage data for product 'app' on host 'test1' has gcov stamp 'B11*', read by "
            "`llvm-cov`, but no `llvm-cov` is on PATH. Install it (`apt install llvm`), or name "
            "the gcov to use in the host's `toolchain.gcov`."
        )

    @pytest.mark.parametrize(
        ("stamp", "tool"), [("A95*", "gcov-9"), ("B15*", "gcov-11"), ("B33*", "gcov-13")]
    )
    def test_every_other_gcc_stamp_keeps_its_majors_gcov(self, tmp_path, monkeypatch, stamp, tool):
        want = _fake_tool(tmp_path / "bin", tool)
        _fake_tool(tmp_path / "bin")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        got = gcov_for_stamp(stamp, tmp_path / "a.gcda", system_major=None, subject=_UNIT)

        assert got == want

    def test_gcc15_notes_stay_with_the_default_gcov(self, tmp_path, monkeypatch):
        _fixture("gcc-15.2.0-same.gcno", tmp_path / "build" / "a.gcno")
        _fake_tool(tmp_path / "bin")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        assert discover_toolchain_from_gcno(tmp_path / "build") is None

    def test_a_big_endian_gcc_data_directory_still_resolves_its_major(self, tmp_path, monkeypatch):
        d = _gcda_dir(tmp_path, "test1", "app", GCC13_BE_GCDA)
        gcov_13 = _fake_tool(tmp_path / "bin", "gcov-13")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))

        tc = discover_toolchain_from_gcda(d, system_major=None)

        assert tc is not None
        assert tc.gcov_bin == str(gcov_13)
