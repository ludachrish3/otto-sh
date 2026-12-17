"""Tests for GcovCapture: gcov run directly, its output parsed and the tracefile written."""

import asyncio
import logging
import shutil
import struct
import subprocess
from pathlib import Path, PurePosixPath
from unittest.mock import AsyncMock, patch

import pytest

import otto.coverage.capture
from otto.coverage.capture import gcov_capture
from otto.coverage.capture.gcov_capture import GcovCapture, classify, short_failure
from otto.coverage.capture.gcov_run import ProcessOutput, choose_form, form_argv
from otto.coverage.errors import (
    CaptureFailedError,
    CoverageDataMismatchError,
    CoverageToolVersionError,
)
from otto.coverage.merge.tracefile import read_info
from otto.coverage.pairing import Pair
from otto.host.toolchain import Toolchain
from otto.host.toolchain_discovery import gcov_help_capabilities
from tests._fixtures.gcov_records import FIXTURE_IDS, manifest
from tests.unit.cov._fake_gcov import (
    _pair,
    calls,
    header,
    help_count,
    help_of,
    write_fake_gcov,
)
from tests.unit.cov._gcno import clang_functions_gcno

# An intermediate-text report per data file, named after it, for a source named after its directory.
_INTERMEDIATE_BODY = """
for d in data:
    name = os.path.basename(os.path.dirname(d))
    open(os.path.basename(d) + ".gcov", "w").write("file:%s.c\\nlcount:1,1\\n" % name)
"""

# One JSON document per data file on standard output.
_JSON_BODY = """
for d in data:
    print(json.dumps({
        "data_file": d,
        "current_working_directory": os.path.dirname(d),
        "files": [{"file": "x.c", "functions": [], "lines": [
            {"line_number": 1, "count": 1, "branches": [], "unexecuted_block": False}
        ]}],
    }))
"""


def _capture(tmp_path: Path, body: str, fixture: str = "clang-18", name: str = "gcov"):
    tools = tmp_path / "tools"
    gcov = write_fake_gcov(tools, help_text=help_of(fixture), body=body, name=name)
    return GcovCapture(str(gcov)), tools


async def _run_pairs(capture: GcovCapture, tmp_path: Path, rels: list[str]) -> Path:
    pairs = [_pair(tmp_path, rel) for rel in rels]
    return await capture.capture_pairs(pairs, tmp_path / "stage", tmp_path / "out.info")


# ---------------------------------------------------------------- short_failure


def test_short_failure_is_first_diagnostic_then_exact_tail_then_log_path(tmp_path):
    lines = (
        [f"line {i}" for i in range(5000)]
        + ["/x/a.gcno:cannot open notes file"]
        + [f"t{i}" for i in range(30)]
    )
    s = short_failure("\n".join(lines), tmp_path / "out.info.gcov.log").splitlines()
    assert s[0] == "/x/a.gcno:cannot open notes file"
    assert s[1] == "..."
    assert s[2:22] == lines[-20:]
    assert s[22] == f"full gcov output: {tmp_path / 'out.info.gcov.log'}"
    assert len(s) == 23


def test_short_failure_without_diagnostic_or_log():
    assert short_failure("a\nb", None).splitlines() == ["a", "b", "full gcov output: not kept"]


def test_short_failure_leads_with_the_gcov_diagnostic():
    lines = ["noise", "/x/a.gcno:version 'A95*', prefer 'B33*'", *[f"n{i}" for i in range(30)]]
    s = short_failure("\n".join(lines), None).splitlines()
    assert s[0] == "/x/a.gcno:version 'A95*', prefer 'B33*'"


def test_classify():
    assert classify("x.gcno:version 'A95*', prefer 'B33*'") is CoverageToolVersionError
    assert classify("x.gcda:version 'B33*', prefer version 'B42*'") is CoverageToolVersionError
    assert classify("Invalid .gcno File!") is CoverageToolVersionError
    assert classify("x.gcda:stamp mismatch with notes file") is CoverageDataMismatchError
    assert classify("file checksums do not match: 1 != 2") is CoverageDataMismatchError
    assert classify("x.c: No such file or directory") is None


# ---------------------------------------------------------------- running gcov


@pytest.mark.asyncio
async def test_same_base_name_in_two_directories_both_counted(tmp_path):
    capture, tools = _capture(tmp_path, _INTERMEDIATE_BODY)
    out = await _run_pairs(capture, tmp_path, ["a/util", "b/util"])
    records = read_info(out)
    stage = tmp_path / "stage"
    assert sorted(records) == [str(stage / "a/a.c"), str(stage / "b/b.c")]
    logged = calls(tools)
    assert len(logged) == 2
    assert logged[0]["cwd"] != logged[1]["cwd"]
    assert all(call["cwd_listing"] == [] for call in logged)
    staged = sorted(str(p.relative_to(stage)) for p in stage.rglob("*") if p.is_file())
    assert staged == ["a/util.gcda", "a/util.gcno", "b/util.gcda", "b/util.gcno"]


@pytest.mark.asyncio
async def test_json_takes_many_data_files_in_one_process(tmp_path):
    capture, tools = _capture(tmp_path / "three", _JSON_BODY, fixture="gcc-13")
    await _run_pairs(capture, tmp_path / "three", [f"d{i}/u" for i in range(3)])
    assert len(calls(tools)) == 1

    capture, tools = _capture(tmp_path / "many", _JSON_BODY, fixture="gcc-13")
    out = await _run_pairs(capture, tmp_path / "many", [f"d{i}/u" for i in range(65)])
    sizes = [sum(arg.endswith(".gcda") for arg in call["argv"]) for call in calls(tools)]
    assert sizes == [64, 1]
    assert len(read_info(out)) == 65


@pytest.mark.asyncio
async def test_argv_is_a_list_and_llvm_cov_is_two_words(tmp_path):
    gcov = write_fake_gcov(
        tmp_path / "my tools",
        help_text=help_of("clang-18"),
        body=_INTERMEDIATE_BODY,
        name="llvm-cov",
    )
    out = await _run_pairs(GcovCapture(str(gcov)), tmp_path, ["a/util"])
    assert calls(tmp_path / "my tools")[0]["argv"][:4] == ["gcov", "-b", "-c", "-x"]
    assert len(read_info(out)) == 1


@pytest.mark.asyncio
async def test_toolchain_gcov_wins_over_the_default(tmp_path):
    capture, tools = _capture(tmp_path, _INTERMEDIATE_BODY)
    other = write_fake_gcov(
        tmp_path / "other", help_text=help_of("clang-18"), body=_INTERMEDIATE_BODY
    )
    pairs = [_pair(tmp_path, "a/util")]
    await capture.capture_pairs(
        pairs, tmp_path / "stage", tmp_path / "o.info", toolchain=Toolchain(gcov=other)
    )
    assert calls(tools) == []
    assert len(calls(tmp_path / "other")) == 1


@pytest.mark.asyncio
async def test_relative_names_resolve_against_the_data_file_directory(tmp_path):
    body = """
for d in data:
    open(os.path.basename(d) + ".gcov", "w").write("file:../src/a.c\\nlcount:1,1\\n")
"""
    capture, _ = _capture(tmp_path, body)
    out = await _run_pairs(capture, tmp_path, ["obj/a"])
    assert list(read_info(out)) == [str(tmp_path / "stage/src/a.c")]


@pytest.mark.asyncio
async def test_a_data_file_gcov_skipped_while_exiting_0_fails(tmp_path):
    body = """
for d in data:
    sys.stderr.write(d[:-5] + ".gcno: No such file or directory\\n")
"""
    capture, _ = _capture(tmp_path, body)
    with pytest.raises(CaptureFailedError) as e:
        await _run_pairs(capture, tmp_path, ["a/util"])
    assert "produced no result" in str(e.value)
    assert "No such file or directory" in str(e.value)


_PREFIXED_STDERR = """
for d in data:
    sys.stderr.write(d[:-5] + {message!r} + "\\n")
"""


@pytest.mark.parametrize(
    "message",
    [
        ".gcno:no lines for '_Z3foov'",
        ".gcno:no functions found",
        ".gcda:cannot open data file, assuming not executed",
        # A gcov one release off the compiler (11.5 reading 11.4) says so and reads on.
        ".gcno:version 'B14*', prefer 'B15*'",
        ".gcda:version 'B14*', prefer version 'B15*'",
    ],
)
@pytest.mark.asyncio
async def test_a_harmless_prefixed_diagnostic_with_status_0_succeeds(tmp_path, message):
    """gcov's notes on healthy data fail nothing: the reference fails a run on its status."""
    body = _JSON_BODY + _PREFIXED_STDERR.format(message=message)
    capture, _ = _capture(tmp_path, body, fixture="gcc-13")
    out = await _run_pairs(capture, tmp_path, ["a/util"])
    assert list(read_info(out)) != []


@pytest.mark.parametrize(
    "message",
    [
        ".gcno:cannot open notes file",
        ".gcno: No such file or directory",
        ".gcda:not a gcov data file",
        ".gcda:corrupted",
        ".gcda:Invalid .gcda File!",
        ".gcno:Invalid .gcno File!",
    ],
)
@pytest.mark.asyncio
async def test_a_recognised_failure_on_a_data_file_fails_with_output(tmp_path, message):
    body = _JSON_BODY + _PREFIXED_STDERR.format(message=message)
    capture, _ = _capture(tmp_path, body, fixture="gcc-13")
    # Notes gcov cannot read name the version problem they are.
    with pytest.raises((CaptureFailedError, CoverageToolVersionError)):
        await _run_pairs(capture, tmp_path, ["a/util"])


_STDERR_THEN_EXIT = """
for d in data:
    sys.stderr.write(d[:-5] + {message!r} + "\\n")
sys.exit({status})
"""


@pytest.mark.parametrize(
    ("message", "status", "output"),
    [
        (".gcno:version 'B33*', prefer 'B42*'", 3, _JSON_BODY),
        (".gcno:version 'A95*', prefer 'B33*'", 1, ""),
    ],
)
@pytest.mark.asyncio
async def test_gnu_version_mismatch_with_output_is_still_a_tool_version_error(
    tmp_path, message, status, output
):
    body = output + _STDERR_THEN_EXIT.format(message=message, status=status)
    capture, _ = _capture(tmp_path, body, fixture="gcc-13")
    with pytest.raises(CoverageToolVersionError):
        await _run_pairs(capture, tmp_path, ["a/util"])


@pytest.mark.asyncio
async def test_a_version_note_with_status_0_and_no_result_is_a_tool_version_error(tmp_path):
    body = _PREFIXED_STDERR.format(message=".gcno:version 'A95*', prefer 'B33*'")
    capture, _ = _capture(tmp_path, body, fixture="gcc-13")
    with pytest.raises(CoverageToolVersionError):
        await _run_pairs(capture, tmp_path, ["a/util"])


@pytest.mark.asyncio
async def test_llvm_cov_over_notes_it_cannot_read_is_a_tool_version_error(tmp_path):
    body = _INTERMEDIATE_BODY + "sys.stderr.write('Invalid .gcno File!\\n')\n"
    capture, _ = _capture(tmp_path, body)
    with pytest.raises(CoverageToolVersionError):
        await _run_pairs(capture, tmp_path, ["a/util"])


@pytest.mark.parametrize(
    ("stderr", "status"),
    [
        ("d[:-5] + '.gcda:stamp mismatch with notes file\\n'", 5),
        ("'file checksums do not match: 1 != 2\\nInvalid .gcda File!\\n'", 0),
    ],
)
@pytest.mark.asyncio
async def test_stamp_mismatch_messages_are_a_data_mismatch(tmp_path, stderr, status):
    body = (
        _INTERMEDIATE_BODY + f"for d in data:\n    sys.stderr.write({stderr})\nsys.exit({status})\n"
    )
    capture, _ = _capture(tmp_path, body)
    with pytest.raises(CoverageDataMismatchError):
        await _run_pairs(capture, tmp_path, ["a/util"])


@pytest.mark.asyncio
async def test_an_unclassified_nonzero_status_fails_even_with_output(tmp_path):
    capture, _ = _capture(tmp_path, _INTERMEDIATE_BODY + "sys.exit(2)\n")
    with pytest.raises(CaptureFailedError, match="exit status 2"):
        await _run_pairs(capture, tmp_path, ["a/util"])


@pytest.mark.asyncio
async def test_llvm_invalid_gcda_fails_with_status_0(tmp_path):
    body = _INTERMEDIATE_BODY + "sys.stderr.write('Invalid .gcda File!\\n')\n"
    capture, _ = _capture(tmp_path, body)
    with pytest.raises(CaptureFailedError) as e:
        await _run_pairs(capture, tmp_path, ["a/util"])
    assert not isinstance(e.value, CoverageDataMismatchError)


@pytest.mark.asyncio
async def test_unparseable_output_names_the_file_and_form(tmp_path):
    capture, _ = _capture(tmp_path, "print('{\"files\": 3')\n", fixture="gcc-13")
    with pytest.raises(CaptureFailedError, match=r"json.*util\.gcda"):
        await _run_pairs(capture, tmp_path, ["a/util"])


@pytest.mark.asyncio
async def test_empty_classic_report_fails_naming_the_source(tmp_path):
    body = """
for d in data:
    open("a.c.gcov", "w").write("        -:    0:Source:../src/a.c\\n")
sys.stderr.write("Cannot open source file ../src/a.c\\n")
"""
    capture, _ = _capture(tmp_path, body, fixture="gcc-4.8.5")
    notes = clang_functions_gcno([("f", "../src/a.c", 1)])
    pairs = [_pair(tmp_path, "obj/a", notes=notes)]
    with pytest.raises(CaptureFailedError, match=r"\.\./src/a\.c"):
        await capture.capture_pairs(pairs, tmp_path / "stage", tmp_path / "out.info")


@pytest.mark.asyncio
async def test_classic_report_against_unreadable_notes_says_why(tmp_path):
    # classic text is matched against the notes' functions; notes whose version
    # no layout covers cannot be walked, and the failure says why and in which order
    body = """
for d in data:
    open("a.c.gcov", "w").write("        -:    0:Source:../src/a.c\\n        1:    1:x\\n")
"""
    capture, _ = _capture(tmp_path, body, fixture="gcc-4.8.5")
    pairs = [_pair(tmp_path, "obj/a")]  # both files store the version "*33B"
    with pytest.raises(CaptureFailedError) as e:
        await capture.capture_pairs(pairs, tmp_path / "stage", tmp_path / "out.info")
    assert (
        f"the notes file {tmp_path / 'stage/obj/a.gcno'} cannot be read: "
        "notes *33B, little-endian: version *33B has no record layout this reader knows"
    ) in str(e.value)


@pytest.mark.asyncio
async def test_one_deadline_covers_every_process(tmp_path, monkeypatch):
    monkeypatch.setattr(gcov_capture, "CAPTURE_TIMEOUT_S", 0.5)
    capture, _ = _capture(tmp_path, "import time\ntime.sleep(0.3)\n" + _INTERMEDIATE_BODY)
    with pytest.raises(CaptureFailedError, match="did not finish"):
        await _run_pairs(capture, tmp_path, ["a/u", "b/u", "c/u", "d/u"])


@pytest.mark.asyncio
async def test_timeout_keeps_partial_output(tmp_path, monkeypatch):
    # run_argv keeps what a process wrote before its deadline (test_gcov_run pins
    # that); here, capture writes that output to its failure file. The gcov run is
    # the timed-out result itself, so no process start-up races a short deadline.
    real = gcov_capture.run_argv

    async def timed_out(argv, *, cwd, deadline):
        if "--help" in argv:
            return await real(argv, cwd=cwd, deadline=deadline)
        return ProcessOutput("", "partial line\n", -15, timed_out=True)

    monkeypatch.setattr(gcov_capture, "run_argv", timed_out)
    capture, _ = _capture(tmp_path, _INTERMEDIATE_BODY)
    with pytest.raises(CaptureFailedError, match="did not finish"):
        await _run_pairs(capture, tmp_path, ["a/util"])
    assert "partial line" in (tmp_path / "out.info.gcov.log").read_text()


@pytest.mark.asyncio
async def test_failure_is_short_and_names_the_full_output(tmp_path):
    body = (
        _INTERMEDIATE_BODY
        + """
for i in range(99):
    sys.stderr.write("noise %d\\n" % i)
for d in data:
    sys.stderr.write(d[:-5] + ".gcno:cannot open notes file\\n")
"""
    )
    capture, _ = _capture(tmp_path, body)
    with pytest.raises(CaptureFailedError) as e:
        await _run_pairs(capture, tmp_path, ["a/util"])
    lines = str(e.value).splitlines()
    log = tmp_path / "out.info.gcov.log"
    assert len(lines) <= 23
    assert lines[-1] == f"full gcov output: {log}"
    kept = log.read_text()
    assert all(f"noise {i}\n" in kept for i in range(99))
    assert "cannot open notes file" in kept


@pytest.mark.asyncio
async def test_nothing_is_written_beside_the_output_on_success(tmp_path):
    capture, _ = _capture(tmp_path, _INTERMEDIATE_BODY)
    await _run_pairs(capture, tmp_path, ["a/util"])
    assert not (tmp_path / "out.info.gcov.log").exists()


@pytest.mark.asyncio
async def test_capture_dir_reads_only_data_of_kept_notes(tmp_path):
    unit = tmp_path / "unit"
    unit.mkdir()
    (unit / "a.gcno").write_bytes(header(b"oncg", 7))
    (unit / "a.gcda").write_bytes(header(b"adcg", 7))
    (unit / "t.gcno").write_bytes(header(b"oncg", 7))
    (unit / "t.gcda").write_bytes(header(b"adcg", 8))
    capture, tools = _capture(tmp_path, _INTERMEDIATE_BODY)
    await capture.capture_dir(unit, tmp_path / "u.info", notes=[unit / "a.gcno"])
    data_args = [arg for call in calls(tools) for arg in call["argv"] if arg.endswith(".gcda")]
    assert data_args == [str(unit / "a.gcda")]
    with pytest.raises(CoverageDataMismatchError):
        await capture.capture_dir(unit, tmp_path / "u.info")


@pytest.mark.asyncio
async def test_capabilities_are_probed_once_per_binary(tmp_path):
    capture, tools = _capture(tmp_path, _INTERMEDIATE_BODY)
    await _run_pairs(capture, tmp_path / "one", ["a/util"])
    await _run_pairs(capture, tmp_path / "two", ["a/util"])
    assert help_count(tools) == 1


@pytest.mark.asyncio
async def test_a_gcov_that_cannot_be_asked_fails(tmp_path):
    with pytest.raises(CaptureFailedError, match="did not run"):
        await _run_pairs(GcovCapture(str(tmp_path / "absent")), tmp_path, ["a/util"])


@pytest.mark.parametrize("fixture_id", FIXTURE_IDS)
def test_fixture_recordings_are_what_otto_runs(fixture_id):
    caps = gcov_help_capabilities(help_of(fixture_id))
    assert form_argv(choose_form(caps), caps) == manifest(fixture_id)["options"]


def test_gcov_capture_is_exported():
    assert otto.coverage.capture.GcovCapture is gcov_capture.GcovCapture


# ---------------------------------------------------------------- the stamp guards


def _gcov_header(magic: bytes, version: bytes, stamp: int) -> bytes:
    """A minimal 12-byte gcov file header: magic, format version, build stamp."""
    return magic + version + struct.pack("<I", stamp)


def _write_pair(
    directory: Path,
    stem: str,
    *,
    gcno_stamp: int,
    gcda_stamp: int,
    gcno_version: bytes = b"B33*",
    gcda_version: bytes = b"B33*",
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{stem}.gcno").write_bytes(_gcov_header(b"oncg", gcno_version, gcno_stamp))
    (directory / f"{stem}.gcda").write_bytes(_gcov_header(b"adcg", gcda_version, gcda_stamp))


def _spy():
    return patch.object(GcovCapture, "_capture", new_callable=AsyncMock)


class TestGcovCaptureStampGuard:
    """Structural .gcda↔.gcno stamp verification, run before gcov.

    llvm-cov over mismatched files can still print zero counts; comparing the
    file headers directly, before gcov runs at all, is the reliable check.
    """

    @pytest.mark.asyncio
    async def test_capture_dir_detects_stamp_mismatch_before_gcov(self, tmp_path):
        build = tmp_path / "build"
        _write_pair(build, "prod", gcno_stamp=0x1111AAAA, gcda_stamp=0x2222BBBB)
        with _spy() as spy, pytest.raises(CoverageDataMismatchError) as ei:
            await GcovCapture().capture_dir(build, tmp_path / "out.info")
        spy.assert_not_called()
        msg = str(ei.value)
        assert "prod.gcda" in msg
        assert "prod.gcno" in msg
        assert "0x2222bbbb" in msg
        assert "0x1111aaaa" in msg
        assert "rebuilt" in msg

    @pytest.mark.asyncio
    async def test_capture_dir_matching_stamps_proceed_to_gcov(self, tmp_path):
        build = tmp_path / "build"
        _write_pair(build, "prod", gcno_stamp=0x1111AAAA, gcda_stamp=0x1111AAAA)
        with _spy() as spy:
            await GcovCapture().capture_dir(build, tmp_path / "out.info")
        spy.assert_called_once()

    @pytest.mark.asyncio
    async def test_capture_dir_version_word_mismatch_raises(self, tmp_path):
        build = tmp_path / "build"
        _write_pair(
            build,
            "prod",
            gcno_stamp=0x1111AAAA,
            gcda_stamp=0x1111AAAA,
            gcno_version=b"B33*",
            gcda_version=b"408*",
        )
        with _spy() as spy, pytest.raises(CoverageDataMismatchError) as ei:
            await GcovCapture().capture_dir(build, tmp_path / "out.info")
        spy.assert_not_called()
        assert "version" in str(ei.value)

    @pytest.mark.asyncio
    async def test_capture_dir_refuses_gcda_without_notes(self, tmp_path):
        (tmp_path / "a.gcda").write_bytes(_gcov_header(b"adcg", b"B33*", 2))
        with _spy() as spy, pytest.raises(CoverageDataMismatchError, match="no notes file"):
            await GcovCapture().capture_dir(tmp_path, tmp_path / "u.info")
        spy.assert_not_called()


def _clang_gcov_file(
    magic: bytes, stamp: int, functions: list[tuple[int, int, int]], *, trailer: bytes = b""
) -> bytes:
    """A minimal clang-dialect gcov file: 12-byte header + function records."""
    blob = _gcov_header(magic, b"*804", stamp)
    for ident, lineno_checksum, cfg_checksum in functions:
        blob += struct.pack("<II", 0x01000000, 3)
        blob += struct.pack("<III", ident, lineno_checksum, cfg_checksum)
    return blob + trailer


class TestGcovCaptureFunctionChecksumGuard:
    """Function-level .gcda↔.gcno verification for clang-dialect files.

    clang's file stamp is a structure hash, so an edit that only shifts lines
    keeps it, yet llvm-cov rejects every function whose line-number checksum
    moved. The per-function (ident, lineno_checksum, cfg_checksum) records
    in both files are the detectable difference.
    """

    @pytest.mark.asyncio
    async def test_capture_dir_clang_function_checksum_mismatch_raises(self, tmp_path):
        build = tmp_path / "build"
        build.mkdir()
        (build / "prod.gcno").write_bytes(
            _clang_gcov_file(b"oncg", 0xD00D, [(0, 0x99FB9F22, 0xAB), (1, 0x3B3C1786, 0xCD)])
        )
        (build / "prod.gcda").write_bytes(
            _clang_gcov_file(b"adcg", 0xD00D, [(0, 0xEA5C67C7, 0xAB), (1, 0x3B3C1786, 0xCD)])
        )
        with _spy() as spy, pytest.raises(CoverageDataMismatchError) as ei:
            await GcovCapture().capture_dir(build, tmp_path / "out.info")
        spy.assert_not_called()
        msg = str(ei.value)
        assert "function checksum" in msg
        assert "prod.gcda" in msg
        assert "rebuilt" in msg

    @pytest.mark.asyncio
    async def test_capture_dir_clang_matching_function_records_proceed(self, tmp_path):
        build = tmp_path / "build"
        build.mkdir()
        funcs = [(0, 0x99FB9F22, 0xAB), (1, 0x3B3C1786, 0xCD)]
        (build / "prod.gcno").write_bytes(_clang_gcov_file(b"oncg", 0xD00D, funcs))
        counters = struct.pack("<II", 0x01A10000, 2) + struct.pack("<Q", 1)
        (build / "prod.gcda").write_bytes(
            _clang_gcov_file(b"adcg", 0xD00D, funcs, trailer=counters)
        )
        with _spy() as spy:
            await GcovCapture().capture_dir(build, tmp_path / "out.info")
        spy.assert_called_once()

    @pytest.mark.asyncio
    async def test_capture_dir_clang_missing_function_raises(self, tmp_path):
        build = tmp_path / "build"
        build.mkdir()
        (build / "prod.gcno").write_bytes(_clang_gcov_file(b"oncg", 0xD00D, [(0, 0x11, 0xAB)]))
        (build / "prod.gcda").write_bytes(
            _clang_gcov_file(b"adcg", 0xD00D, [(0, 0x11, 0xAB), (7, 0x22, 0xCD)])
        )
        with _spy() as spy, pytest.raises(CoverageDataMismatchError):
            await GcovCapture().capture_dir(build, tmp_path / "out.info")
        spy.assert_not_called()

    @pytest.mark.asyncio
    async def test_capture_dir_gnu_record_stream_skips_function_check(self, tmp_path):
        """GNU gcc-12+ files (byte-unit lengths) must skip the clang-dialect walk."""
        build = tmp_path / "build"
        build.mkdir()
        gnu_tail = struct.pack("<I", 0x732C642B) + struct.pack("<II", 0xA1000000, 8)
        (build / "prod.gcno").write_bytes(_gcov_header(b"oncg", b"*33B", 0xBEEF) + gnu_tail)
        (build / "prod.gcda").write_bytes(_gcov_header(b"adcg", b"*33B", 0xBEEF) + gnu_tail)
        with _spy() as spy:
            await GcovCapture().capture_dir(build, tmp_path / "out.info")
        spy.assert_called_once()


@pytest.mark.asyncio
async def test_tmp_notes_are_staged_under_the_object_name(tmp_path):
    gcda = tmp_path / "f/mod/foo.gcda"
    gcda.parent.mkdir(parents=True)
    gcda.write_bytes(b"d")
    gcno = tmp_path / "k/mod/.tmp_foo.gcno"
    gcno.parent.mkdir(parents=True)
    gcno.write_bytes(b"n")
    with _spy():
        await GcovCapture().capture_pairs(
            [Pair(gcda=gcda, rel=PurePosixPath("mod/foo.gcda"), gcno=gcno)],
            tmp_path / "st",
            tmp_path / "o.info",
        )
    assert (tmp_path / "st/mod/foo.gcno").resolve() == gcno.resolve()


@pytest.mark.asyncio
async def test_the_source_search_uses_the_names_gcov_wrote(tmp_path):
    """Notes otto cannot read (GCC 4.9 to 7) still search for the base, by gcov's own names."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.c").write_text("")
    body = """
for d in data:
    open(os.path.basename(d) + ".gcov", "w").write("file:src/a.c\\nlcount:1,1\\n")
"""
    capture, _ = _capture(tmp_path, body)
    out = await _run_pairs(capture, tmp_path, ["obj/a"])
    # the data file sits in stage/obj; src/a.c exists only under tmp_path
    assert list(read_info(out)) == [str(tmp_path / "src/a.c")]


@pytest.mark.asyncio
async def test_the_help_probe_does_not_block_the_event_loop(tmp_path):
    tools = tmp_path / "tools"
    write_fake_gcov(tools, help_text=help_of("clang-18"), body=_INTERMEDIATE_BODY, name="real")
    slow = tools / "gcov"
    slow.write_text(
        f'#!/bin/sh\ncase "$*" in *--help*) sleep 0.3;; esac\nexec {tools / "real"} "$@"\n'
    )
    slow.chmod(0o755)
    loop = asyncio.get_running_loop()
    started = loop.time()
    ticked: list[float] = []

    async def tick():
        await asyncio.sleep(0.02)
        ticked.append(loop.time() - started)

    ticker = asyncio.ensure_future(tick())
    await _run_pairs(GcovCapture(str(slow)), tmp_path, ["a/util"])
    await ticker
    assert ticked[0] < 0.25


@pytest.mark.asyncio
async def test_capture_pairs_logs_the_file_count(tmp_path, caplog):
    capture, _ = _capture(tmp_path, _INTERMEDIATE_BODY)
    with caplog.at_level(logging.INFO, logger=gcov_capture.__name__):
        out = await _run_pairs(capture, tmp_path, ["a/util", "b/util"])
    assert f"gcov capture: 2 file(s) -> {out}" in caplog.messages


@pytest.mark.asyncio
async def test_capture_dir_logs_no_count(tmp_path, caplog):
    unit = tmp_path / "unit"
    unit.mkdir()
    (unit / "a.gcno").write_bytes(header(b"oncg", 7))
    (unit / "a.gcda").write_bytes(header(b"adcg", 7))
    capture, _ = _capture(tmp_path, _INTERMEDIATE_BODY)
    out = tmp_path / "u.info"
    with caplog.at_level(logging.INFO, logger=gcov_capture.__name__):
        await capture.capture_dir(unit, out)
    assert f"gcov capture -> {out}" in caplog.messages


def _build_and_run(src: Path) -> None:
    """Compile a one-line program with gcc coverage in *src* and run it once."""
    (src / "m.c").write_text("int main(void){return 0;}\n")
    subprocess.run(["gcc", "--coverage", "-c", "m.c", "-o", "m.o"], cwd=src, check=True)
    subprocess.run(["gcc", "--coverage", "m.o", "-o", "m"], cwd=src, check=True)
    subprocess.run(["./m"], cwd=src, check=True)


@pytest.mark.skipif(
    shutil.which("gcc") is None or shutil.which("gcov") is None, reason="needs gcc and gcov"
)
@pytest.mark.asyncio
async def test_real_capture_of_a_symlinked_unit_root(tmp_path):
    """A unit dir written as a symlink is captured at the directory it names, with its counters."""
    from otto.coverage.unit_dirs import expand_tier

    built = tmp_path / "elsewhere/tests"
    built.mkdir(parents=True)
    _build_and_run(built)
    project = tmp_path / "proj"
    (project / "build").mkdir(parents=True)
    (project / "build/link").symlink_to(built)
    (view,) = expand_tier("unit", {"app": [Path("build/link")]}, project)
    (root,) = view.roots

    hdir = root.capture

    assert hdir == built
    out = await GcovCapture().capture_dir(hdir, tmp_path / "u.info")
    assert "DA:1,1" in out.read_text()


_COV_DATA = Path(__file__).parent / "data"

# Write the files the real gcov's intermediate run wrote (``data/<release>/otto-i``), under their
# real names, into the working directory gcov is run in.
_REAL_INTERMEDIATE_BODY = """
import shutil
for name in sorted(os.listdir({out!r})):
    shutil.copy(os.path.join({out!r}, name), name)
"""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("release", "written"),
    [
        ("gcc49", "tiny.gcda.gcov"),
        ("gcc5", "tiny.gcda.gcov"),
        ("gcc6", "tiny.c.gcov"),
        ("gcc7", "tiny.c##777d3976db61d50e5876c1b7f19c4865.gcov"),
    ],
)
async def test_each_old_gcovs_intermediate_file_is_collected(tmp_path, release, written):
    """gcov 4.9 to 7 name their ``-i`` output three ways; the capture reads each."""
    real = _COV_DATA / release
    assert sorted(p.name for p in (real / "otto-i").iterdir()) == [written]
    tools = tmp_path / "tools"
    gcov = write_fake_gcov(
        tools,
        help_text=(real / "gcov-help.txt").read_text(),
        body=_REAL_INTERMEDIATE_BODY.format(out=str(real / "otto-i")),
    )
    gcda = tmp_path / "fetched" / "obj" / "tiny.gcda"
    gcno = tmp_path / "build" / "obj" / "tiny.gcno"
    for path in (gcda, gcno):
        path.parent.mkdir(parents=True)
        shutil.copy(real / path.name, path)
    pair = Pair(gcda=gcda, rel=PurePosixPath("obj/tiny.gcda"), gcno=gcno)

    out = await GcovCapture(str(gcov)).capture_pairs(
        [pair], tmp_path / "stage", tmp_path / "out.info"
    )

    (call,) = calls(tools)
    assert "-i" in call["argv"]
    (record,) = read_info(out).values()
    assert record.lines == {1: 1, 3: 1, 4: 1, 5: 0, 8: 1, 11: 1}
