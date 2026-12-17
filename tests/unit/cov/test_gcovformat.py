"""The gcov header helper: which record layout a file uses, and which stamps llvm-cov reads.

The real files under ``data/`` come from clang 18.1.3 (``408*``, and ``B11*``
forced), clang 21.1.8 (``B11*`` by default) and gcc 15.2.0 (``B52*``).

``data/gcc47`` holds gcc 4.7.3's (``407*``) notes and data for ``demo_main.c``
of otto_kmodcov's demo module, and ``gcov-4.7 -b -c``'s text report of them:
the first phase of boot 1 of the spike's ``g25`` run (the module built by
kbuild with gcc 4.7 in ``otto-kmodcov-kernel:2.6.32`` and loaded on a booted
2.6.25.20 x86_64 guest), the data's md5 checked in the guest and outside.
``i386_demo_policy.gcno``/``.gcda`` are the same compiler's 32-bit files for
``demo_policy.c``: the module built with ``gcc-4.7 -m32`` and loaded on a
booted 2.6.16.62 i686 guest, first phase of the spike's 32-bit run 5, the
data's md5 checked in the guest and outside.

``data/gcc48``, ``gcc49``, ``gcc5``, ``gcc6`` and ``gcc7`` each hold ``tiny.c``
built by ``gcc-<release> --coverage -O0 -o tiny tiny.c`` and run once as
``./tiny 3`` (``tiny.gcno``/``tiny.gcda``), with the same release's
``gcov-<release> -b -c tiny.c`` report (``tiny.c.gcov-b-c.txt``, its summary in
``gcov-b-c.stdout.txt``), its ``--help`` (``gcov-help.txt``) and, from 4.9 on,
the files ``otto-i.argv.txt``'s intermediate-form run of ``tiny.gcda`` wrote
(``otto-i/``). The compilers: gcc 4.8.4 in ``otto-kmodcov-kernel:3.13``, gcc
5.4.0 in ``otto-kmodcov-kernel:4.4``, gcc 4.9.3 from ``apt-get install
gcc-4.9`` in ``arm64v8/ubuntu:16.04``, gcc 6.5.0 and 7.5.0 from ``apt-get
install gcc-6 gcc-7`` in ``arm64v8/ubuntu:18.04``, all aarch64.
"""

import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from otto.coverage.capture.gcov_text import parse_text
from otto.coverage.merge.gcovfile import gcno_functions, gcno_sources
from otto.host.gcovformat import (
    GCC_8,
    GCC_9,
    GCC_12,
    GCC_407,
    LLVM_402,
    LLVM_408,
    Gcc48Files,
    GcovWriter,
    function_records,
    gcov_408_writer,
    is_408_stamp,
    is_llvm_stamp,
    layout_for,
    parse_header,
    read_gcov_writer,
    tally_gcc48_files,
)
from tests.unit.cov._gcno import (
    TAG_ARCS_COUNTER,
    TAG_FUNCTION,
    clang_functions_gcno,
    clang_gcno,
    gcc9_data,
    gcc9_notes,
)

DATA = Path(__file__).parent / "data"
CLANG21_STAMP = 0xD03AECD7  # the stamp, and every function's cfg_checksum, of the clang fixtures


class TestLlvmStamps:
    @pytest.mark.parametrize("stamp", ["402*", "408*", "B11*"])
    def test_llvm_cov_reads_the_stamps_llvm_writes(self, stamp):
        assert is_llvm_stamp(stamp)

    @pytest.mark.parametrize("stamp", ["A95*", "B10*", "B12*", "B15*", "B33*", "B52*", "407*", ""])
    def test_every_other_stamp_is_gnu_gcovs(self, stamp):
        # B12*-B15* are gcc 11.2-11.5: only gcc 11.1.0 shares clang 21's stamp
        assert not is_llvm_stamp(stamp)


class TestLayout:
    @pytest.mark.parametrize(
        ("version", "layout"),
        [
            ("402*", LLVM_402),
            ("407*", GCC_407),
            ("408*", LLVM_408),
            ("409*", GCC_407),
            ("409e", GCC_407),
            ("407e", GCC_407),
            ("408e", LLVM_408),
            ("500*", GCC_407),
            ("504*", GCC_407),
            ("605*", GCC_407),
            ("A70*", GCC_407),
            ("A75*", GCC_407),
            ("A80*", GCC_8),
            ("A84*", GCC_8),
            ("A94*", GCC_9),
            ("B14*", GCC_9),
            ("A95*", GCC_9),
            ("B11*", GCC_9),
            ("B15*", GCC_9),
            ("B24*", GCC_12),
            ("B52*", GCC_12),
        ],
    )
    def test_the_version_alone_picks_the_layout(self, version, layout):
        assert layout_for(version) is layout

    @pytest.mark.parametrize(
        "version", ["400*", "406*", "704*", "5A4*", "A50*", "A64*", "A7x*", "B1x*", "????", ""]
    )
    def test_an_unsupported_version_has_no_layout(self, version):
        assert layout_for(version) is None

    def test_the_sublayouts_differ_where_the_parsers_need_them(self):
        assert (GCC_8.notes_cwd, GCC_8.notes_support_word, GCC_8.function_tail_words) == (
            False,
            True,
            3,
        )
        assert (GCC_9.header_len, GCC_9.byte_lengths, GCC_9.notes_cwd) == (12, False, True)
        assert (GCC_12.header_len, GCC_12.byte_lengths, GCC_12.notes_cwd) == (16, True, True)
        assert (LLVM_408.notes_cwd, LLVM_408.notes_support_word, LLVM_408.announce_words) == (
            False,
            False,
            3,
        )
        assert LLVM_402.announce_words == 2


class TestHeader:
    def test_a_little_endian_notes_header(self):
        header = parse_header((DATA / "clang-21.1.8-same.gcno").read_bytes())
        assert header is not None
        assert (header.notes, header.big_endian, header.version, header.stamp) == (
            True,
            False,
            "B11*",
            CLANG21_STAMP,
        )

    def test_a_big_endian_data_header(self):
        header = parse_header(b"gcdaB33*" + struct.pack(">I", 7))
        assert header is not None
        assert (header.notes, header.big_endian, header.version, header.stamp) == (
            False,
            True,
            "B33*",
            7,
        )

    @pytest.mark.parametrize("data", [b"oncg", b"\x7fELF\x02\x01\x01\x00"])
    def test_short_or_foreign_bytes_are_no_header(self, data):
        assert parse_header(data) is None


class TestFunctionRecords:
    def test_clang21_notes_and_data_walk_to_the_same_records(self):
        notes = (DATA / "clang-21.1.8-run.gcno").read_bytes()
        data = (DATA / "clang-21.1.8-run.gcda").read_bytes()
        want = [(0, 0xF9BECDE3, CLANG21_STAMP), (1, 0x62011EBB, CLANG21_STAMP)]
        for raw in (notes, data):
            header = parse_header(raw)
            assert header is not None
            assert function_records(raw, header, GCC_9) == want

    def test_gcc12_data_skips_zeroed_counters_and_absent_functions(self):
        raw = (
            b"adcg*33B"
            + struct.pack("<II", 0xABCD, 0)
            + struct.pack("<II", 0xA1000000, 8)
            + struct.pack("<II", 1, 0)
            + struct.pack("<II", TAG_FUNCTION, 12)
            + struct.pack("<III", 1, 10, 20)
            + struct.pack("<Ii", TAG_ARCS_COUNTER, -16)  # two zero counters, no payload
            + struct.pack("<II", TAG_FUNCTION, 0)  # a function another unit owns
            + struct.pack("<II", TAG_FUNCTION, 12)
            + struct.pack("<III", 2, 30, 40)
            + struct.pack("<II", TAG_ARCS_COUNTER, 8)
            + struct.pack("<Q", 5)
            + struct.pack("<I", 0)
        )
        header = parse_header(raw)
        assert header is not None
        assert function_records(raw, header, GCC_12) == [(1, 10, 20), (2, 30, 40)]

    def test_gcc11_data_skips_zeroed_counters(self):
        # a real gcc 11.4 .gcda: one function's arc counters are all zero, length -2 words
        raw = (DATA / "gcc-11.4-zero-counters.gcda").read_bytes()
        header = parse_header(raw)
        assert header is not None
        assert header.version == "B14*"
        assert function_records(raw, header, GCC_9) == [
            (0x0EA7D626, 0xD581357B, 0xDB5DE9E8),
            (0x090A34EC, 0xF57D68DC, 0xDB5DE9E8),
        ]

    def test_a_truncated_record_does_not_walk(self):
        raw = gcc9_notes("/w")[:-6]
        header = parse_header(raw)
        assert header is not None
        assert function_records(raw, header, GCC_9) is None

    def test_a_dangling_partial_record_head_does_not_walk(self):
        raw = gcc9_data(funcs=[(1, 2, 3)])[:-4] + b"\x00\x00\x00\x01\x05"
        header = parse_header(raw)
        assert header is not None
        assert function_records(raw, header, GCC_9) is None

    def test_a_big_endian_file_walks_in_its_own_byte_order(self):
        raw = (
            b"gcdaB11*"
            + struct.pack(">I", 9)
            + struct.pack(">II", TAG_FUNCTION, 3)
            + struct.pack(">III", 4, 5, 6)
        )
        header = parse_header(raw)
        assert header is not None
        assert function_records(raw, header, GCC_9) == [(4, 5, 6)]


@pytest.mark.skipif(shutil.which("gcc") is None, reason="gcc not installed")
def test_real_gcc_notes_and_data_walk(tmp_path):
    (tmp_path / "a.c").write_text(
        "int never(int x){return x*3;}\nint main(void){return 0;}\n"  # never(): zero counters
    )
    subprocess.run(["gcc", "--coverage", "a.c", "-o", "a"], cwd=tmp_path, check=True)
    subprocess.run(["./a"], cwd=tmp_path, check=True)
    notes, data = next(tmp_path.glob("*.gcno")), next(tmp_path.glob("*.gcda"))
    walked = []
    for path in (notes, data):
        raw = path.read_bytes()
        header = parse_header(raw)
        assert header is not None
        layout = layout_for(header.version)
        assert layout is not None
        records = function_records(raw, header, layout)
        assert records is not None
        walked.append(set(records))
    assert len(walked[1]) == 2
    assert walked[1] <= walked[0]


GCC47 = DATA / "gcc47"


def test_gcc47_notes_parse_with_their_layout():
    walked = []
    for path in (GCC47 / "demo_main.gcno", GCC47 / "demo_main.gcda"):
        raw = path.read_bytes()
        header = parse_header(raw)
        assert header is not None
        assert header.version == "407*"
        layout = layout_for(header.version)
        assert layout is not None
        records = function_records(raw, header, layout)
        assert records is not None  # every record whole, no bytes trailing
        walked.append(records)
    notes, data = walked
    assert set(data) <= set(notes)  # ident and both checksums agree
    functions = gcno_functions(GCC47 / "demo_main.gcno")
    assert functions is not None
    named = {ident: f.name for (ident, *_), f in zip(notes, functions, strict=True)}
    # the data holds the functions that ran; the rest are written empty and skipped
    assert sorted(named[ident] for ident, *_ in data) == sorted(
        ["demo_cmd_set", "demo_apply", "demo_init", "demo_exit"]
    )


def test_gcc47_shares_llvm_408s_record_shape():
    assert GCC_407 is LLVM_408


def test_gcov47_text_output_parses():
    functions = gcno_functions(GCC47 / "demo_main.gcno")
    assert functions is not None
    report = (GCC47 / "demo_main.gcov47.txt").read_text()
    records = parse_text([report], functions, "/d")
    (record,) = (r for path, r in records.items() if path.endswith("/demo_main.c"))
    assert record.lines[54] == 6  # demo_apply, called six times in the first phase
    assert record.lines[123] == 1  # demo_init
    assert record.lines[135] == 0  # demo_exit, not yet run


def test_gcc47_i386_notes_and_data_walk_in_the_same_layout():
    walked = []
    for path in (GCC47 / "i386_demo_policy.gcno", GCC47 / "i386_demo_policy.gcda"):
        raw = path.read_bytes()
        header = parse_header(raw)
        assert header is not None
        assert (header.version, header.big_endian) == ("407*", False)
        records = function_records(raw, header, GCC_407)
        assert records is not None  # every record whole, no bytes trailing
        walked.append(records)
    notes, data = walked
    assert data == notes  # every function of the unit ran
    functions = gcno_functions(GCC47 / "i386_demo_policy.gcno")
    assert functions is not None
    assert [f.name for f in functions] == [
        "demo_set_limit",
        "demo_drain",
        "demo_enqueue",
        "demo_queue_free",
        "demo_queue_init",
    ]


GCC48 = DATA / "gcc48"
OLD_GCC = {"gcc48": "408*", "gcc49": "409*", "gcc5": "504*", "gcc6": "605*", "gcc7": "A75*"}


@pytest.mark.parametrize(("fixture", "stamp"), OLD_GCC.items())
def test_old_gcc_notes_and_data_walk_in_their_stamps_layout(fixture, stamp):
    walked = []
    for name in ("tiny.gcno", "tiny.gcda"):
        raw = (DATA / fixture / name).read_bytes()
        header = parse_header(raw)
        assert header is not None
        assert (header.version, header.big_endian) == (stamp, False)
        layout = layout_for(header.version)
        assert layout is GCC_407
        records = function_records(raw, header, layout)
        assert records is not None  # every record whole, no bytes trailing
        walked.append(records)
    notes, data = walked
    assert len(notes) == 2  # f and main, both of which ran
    assert all(all(word for word in record) for record in notes)  # ident and checksums set
    assert data == notes
    sources = gcno_sources(DATA / fixture / "tiny.gcno")
    assert sources is not None
    assert (sources.cwd, sources.names) == (None, ["tiny.c"])
    functions = gcno_functions(DATA / fixture / "tiny.gcno")
    assert functions is not None
    assert sorted(f.name for f in functions) == ["f", "main"]


@pytest.mark.parametrize("fixture", OLD_GCC)
def test_old_gcov_text_output_parses(fixture):
    functions = gcno_functions(DATA / fixture / "tiny.gcno")
    assert functions is not None
    report = (DATA / fixture / "tiny.c.gcov-b-c.txt").read_text()
    records = parse_text([report], functions, "/d")
    assert list(records) == ["/d/tiny.c"]
    record = records["/d/tiny.c"]
    # gcov's own report: lines 1, 3, 4, 8 and 11 ran once, line 5 never
    assert record.lines == {1: 1, 3: 1, 4: 1, 5: 0, 8: 1, 11: 1}


def test_llvm_cov_reads_gcc48_lines_but_reports_each_call_as_two_branches():
    """gcc 4.8 writes ``408*``, clang's stamp, so llvm-cov reads its data by default.

    ``llvm-cov-18-*`` in ``data/gcc48`` is ``llvm-cov gcov -b -c tiny.gcda`` (LLVM 18.1.3)
    over the same pair as gcov-4.8's own report: the line counts agree, but llvm-cov
    turns the call on line 11 into two branches (one never taken) that gcov-4.8 does not
    report, which is why a gcc 4.8 build names its own gcov.
    """
    functions = gcno_functions(GCC48 / "tiny.gcno")
    assert functions is not None
    own = parse_text([(GCC48 / "tiny.c.gcov-b-c.txt").read_text()], functions, "/d")["/d/tiny.c"]
    llvm = parse_text([(GCC48 / "llvm-cov-18-tiny.c.gcov-b-c.txt").read_text()], functions, "/d")[
        "/d/tiny.c"
    ]
    assert llvm.lines == own.lines
    assert len(own.branches) == 2
    assert len(llvm.branches) == 4
    assert {line for line, *_ in llvm.branches} - {line for line, *_ in own.branches} == {11}
    assert "Branches executed:100.00% of 2" in (GCC48 / "gcov-b-c.stdout.txt").read_text()
    assert "Branches executed:100.00% of 4" in (GCC48 / "llvm-cov-18-b-c.stdout.txt").read_text()


CLANG18 = DATA / "clang18"


class TestGcov408Writer:
    """Who wrote a ``408*`` file: gcc 4.8 and clang share the stamp, not the first function record.

    clang writes the file's stamp as every function's cfg checksum and numbers its first
    function 0; gcc 4.8 writes a CRC of the function's own graph there and numbers
    functions from 1. ``data/clang18`` is clang 18.1.3's pair for the ``tiny.c`` of
    ``data/gcc48`` (``how.txt``).
    """

    @pytest.mark.parametrize("name", ["tiny.gcno", "tiny.gcda"])
    def test_gcc48_files_are_gcc(self, name):
        assert gcov_408_writer(GCC48 / name) == "gcc"

    @pytest.mark.parametrize("name", ["tiny.gcno", "tiny.gcda"])
    def test_clang18_files_are_clang(self, name):
        assert gcov_408_writer(CLANG18 / name) == "clang"

    def test_another_clang18_408_notes_file_is_clang(self):
        assert gcov_408_writer(DATA / "clang-18.1.3-same.gcno") == "clang"

    def test_big_endian_clang18_notes_are_clang(self):
        assert gcov_408_writer(DATA / "clang-18.1.3-same-ppc.gcno") == "clang"

    @pytest.mark.parametrize("cut", [0, 4, 8, 11, 16, 20, 40, 59])
    def test_a_truncated_gcc48_notes_file_is_unknown(self, tmp_path, cut):
        f = tmp_path / "a.gcno"
        f.write_bytes((GCC48 / "tiny.gcno").read_bytes()[:cut])
        assert gcov_408_writer(f) == "unknown"

    @pytest.mark.parametrize("cut", [20, 40, 120])
    def test_a_truncated_gcc48_data_file_is_unknown(self, tmp_path, cut):
        f = tmp_path / "a.gcda"
        f.write_bytes((GCC48 / "tiny.gcda").read_bytes()[:cut])
        assert gcov_408_writer(f) == "unknown"

    @pytest.mark.parametrize(
        "raw",
        [
            b"",
            b"garbage that is not a gcov file at all",
            b"oncg*804" + b"\x00" * 4 + b"\xff" * 64,
            b"oncg*804" + b"\x00" * 4 + struct.pack("<II", TAG_FUNCTION, 0xFFFFFFFF),
            b"oncg*33B" + (GCC48 / "tiny.gcno").read_bytes()[8:],
        ],
        ids=["empty", "text", "ones", "huge-length", "not-408"],
    )
    def test_garbage_is_unknown(self, tmp_path, raw):
        f = tmp_path / "a.gcno"
        f.write_bytes(raw)
        assert gcov_408_writer(f) == "unknown"

    def test_a_missing_file_is_unknown(self, tmp_path):
        assert gcov_408_writer(tmp_path / "absent.gcno") == "unknown"

    def test_clang_without_a_cfg_checksum_is_unknown(self, tmp_path):
        """clang before 11 writes ``408*`` on request with no cfg checksum word unless also
        asked for one: clang 18's ``402*`` record has that shape."""
        raw = bytearray((CLANG18 / "tiny.gcno").read_bytes())
        body = raw[12:]
        # drop the cfg checksum word (record words: ident, checksum, cfg, ...) and the length
        (length,) = struct.unpack_from("<I", body, 4)
        no_cfg = body[:16] + body[20:]
        no_cfg[4:8] = struct.pack("<I", length - 1)
        f = tmp_path / "a.gcno"
        f.write_bytes(bytes(raw[:12]) + bytes(no_cfg))
        assert gcov_408_writer(f) == "unknown"

    def test_gcc48_notes_whose_cfg_checksum_is_the_stamp_are_not_gcc(self, tmp_path):
        raw = bytearray((GCC48 / "tiny.gcno").read_bytes())
        raw[12 + 8 + 8 : 12 + 8 + 12] = raw[8:12]  # cfg checksum := stamp
        f = tmp_path / "a.gcno"
        f.write_bytes(bytes(raw))
        assert gcov_408_writer(f) == "unknown"  # gcc's ident, clang's checksum: neither

    def test_gcc48_notes_whose_first_ident_is_0_are_unknown(self, tmp_path):
        raw = bytearray((GCC48 / "tiny.gcno").read_bytes())
        raw[12 + 8 : 12 + 12] = b"\x00" * 4
        f = tmp_path / "a.gcno"
        f.write_bytes(bytes(raw))
        assert gcov_408_writer(f) == "unknown"


def _gcc48_data_parts() -> tuple[bytes, bytes, bytes]:
    """Split the gcc 4.8 data fixture into its header, its one summary and the rest."""
    raw = (GCC48 / "tiny.gcda").read_bytes()
    (words,) = struct.unpack_from("<I", raw, 16)
    summary_end = 12 + 8 + 4 * words
    return raw[:12], raw[12:summary_end], raw[summary_end:]


class TestGcov408WriterRobustness:
    """A homogeneous gcc 4.8 build is recognised; malformed input is never ``gcc``."""

    def _write(self, tmp_path, raw: bytes, name: str = "a.gcda"):
        f = tmp_path / name
        f.write_bytes(raw)
        return f

    def test_zero_length_function_records_are_skipped_in_data(self, tmp_path):
        """gcc 4.8 writes an empty function record for a function another object owns."""
        header, summary, rest = _gcc48_data_parts()
        empty = struct.pack("<II", TAG_FUNCTION, 0)
        raw = header + summary + empty + empty + rest
        assert gcov_408_writer(self._write(tmp_path, raw)) == "gcc"

    def test_many_leading_program_summaries_are_skipped(self, tmp_path):
        """One program summary per program the object was linked into."""
        header, summary, rest = _gcc48_data_parts()
        raw = header + summary * 40 + rest
        assert gcov_408_writer(self._write(tmp_path, raw)) == "gcc"

    def test_a_first_function_past_the_read_bound_is_unknown(self, tmp_path):
        header, summary, rest = _gcc48_data_parts()
        raw = header + summary * 1000 + rest
        assert gcov_408_writer(self._write(tmp_path, raw)) == "unknown"

    def test_an_invalid_leading_tag_in_data_is_unknown(self, tmp_path):
        header, summary, rest = _gcc48_data_parts()
        raw = header + struct.pack("<II", 0x01450000, 1) + b"\0" * 4 + summary + rest
        assert gcov_408_writer(self._write(tmp_path, raw)) == "unknown"

    def test_a_function_after_an_end_marker_is_unknown(self, tmp_path):
        header, summary, rest = _gcc48_data_parts()
        raw = header + struct.pack("<II", 0, 0) + summary + rest
        assert gcov_408_writer(self._write(tmp_path, raw)) == "unknown"

    def test_an_unterminated_name_is_unknown(self, tmp_path):
        raw = bytearray((GCC48 / "tiny.gcno").read_bytes())
        name_word = 12 + 8 + 12 + 4  # header, record head, three words, name length
        assert raw[name_word : name_word + 8] == b"main\0\0\0\0"
        raw[name_word + 4 : name_word + 8] = b"xxxx"  # no NUL left in the name's words
        assert gcov_408_writer(self._write(tmp_path, bytes(raw), "a.gcno")) == "unknown"

    def test_a_path_with_a_nul_does_not_raise(self, tmp_path):
        assert gcov_408_writer(tmp_path / "a\0b.gcno") == "unknown"
        assert read_gcov_writer(tmp_path / "a\0b.gcno").stamp is None

    def test_a_long_first_function_name_within_the_bound_is_gcc(self, tmp_path):
        raw = (GCC48 / "tiny.gcno").read_bytes()
        (length,) = struct.unpack_from("<I", raw, 16)
        name = b"_Z" + b"x" * 20000
        padded = name + b"\0" * (4 - len(name) % 4)
        body = raw[20 : 20 + 12] + struct.pack("<I", len(padded) // 4) + padded
        rest = raw[20 + 12 + 4 + 8 :]  # past "main"
        source_and_line = rest[: (length - 3 - 3) * 4]
        record = body + source_and_line
        out = raw[:12] + struct.pack("<II", TAG_FUNCTION, len(record) // 4) + record
        assert gcov_408_writer(self._write(tmp_path, out, "a.gcno")) == "gcc"

    def test_the_synthetic_clang_helpers_are_clang(self, tmp_path):
        many = clang_functions_gcno([("f", "a.c", 3), ("g", "b.c", 9)])
        one = clang_gcno("/src/a.c", [])
        assert gcov_408_writer(self._write(tmp_path, many, "m.gcno")) == "clang"
        assert gcov_408_writer(self._write(tmp_path, one, "o.gcno")) == "clang"

    def test_the_stamp_comes_with_the_verdict(self):
        assert read_gcov_writer(GCC48 / "tiny.gcno").stamp == "408*"
        assert read_gcov_writer(DATA / "clang-21.1.8-same.gcno").stamp == "B11*"
        assert read_gcov_writer(DATA / "clang-21.1.8-same.gcno").writer == "unknown"


class TestRedHat408R:
    """Red Hat's gcc 4.8 stamps ``408R``: no clang writes it, so it is never ``clang``."""

    @pytest.mark.parametrize("name", ["tiny.gcno", "tiny.gcda"])
    def test_gcc48_files_stamped_408r_are_gcc(self, tmp_path, name):
        raw = bytearray((GCC48 / name).read_bytes())
        raw[4:8] = b"R804"
        f = tmp_path / name
        f.write_bytes(bytes(raw))
        assert gcov_408_writer(f) == "gcc"
        assert read_gcov_writer(f).stamp == "408R"

    def test_a_clang_shaped_408r_file_is_unknown(self, tmp_path):
        raw = bytearray((CLANG18 / "tiny.gcno").read_bytes())
        raw[4:8] = b"R804"
        f = tmp_path / "a.gcno"
        f.write_bytes(bytes(raw))
        assert gcov_408_writer(f) == "unknown"


class TestNeutralAndStrictWriters:
    """A file with no function is neutral; positive evidence is required whatever the suffix."""

    def _write(self, tmp_path, raw: bytes, name: str = "a.gcno"):
        f = tmp_path / name
        f.write_bytes(raw)
        return f

    @pytest.mark.parametrize("version", [b"*804", b"R804", b"!804"])
    def test_a_header_only_notes_file_is_neutral(self, tmp_path, version):
        raw = b"oncg" + version + (GCC48 / "tiny.gcno").read_bytes()[8:12]
        assert gcov_408_writer(self._write(tmp_path, raw)) == "neutral"

    def test_a_data_file_of_summaries_alone_is_neutral(self, tmp_path):
        header, summary, _rest = _gcc48_data_parts()
        assert gcov_408_writer(self._write(tmp_path, header + summary * 3, "a.gcda")) == "neutral"

    def test_an_eight_byte_408r_header_is_unknown(self, tmp_path):
        assert gcov_408_writer(self._write(tmp_path, b"oncgR804")) == "unknown"

    def test_408r_with_a_gcc_ident_and_clangs_checksum_is_unknown(self, tmp_path):
        raw = bytearray((GCC48 / "tiny.gcno").read_bytes())
        raw[4:8] = b"R804"
        raw[12 + 16 : 12 + 20] = raw[8:12]  # cfg checksum := stamp, ident stays 2
        assert gcov_408_writer(self._write(tmp_path, bytes(raw))) == "unknown"

    @pytest.mark.parametrize("version", [b"R804", b"!804"])
    def test_a_malformed_non_star_408_file_is_unknown(self, tmp_path, version):
        raw = bytearray((GCC48 / "tiny.gcno").read_bytes()[:40])
        raw[4:8] = version
        assert gcov_408_writer(self._write(tmp_path, bytes(raw))) == "unknown"

    @pytest.mark.parametrize("words", [0, 16, 18])
    def test_a_summary_of_the_wrong_length_is_unknown(self, tmp_path, words):
        header, summary, rest = _gcc48_data_parts()
        bad = struct.pack("<II", 0xA3000000, words) + b"\0" * (4 * words)
        raw = header + bad + summary + rest
        assert gcov_408_writer(self._write(tmp_path, raw, "a.gcda")) == "unknown"

    def test_an_end_marker_with_no_function_is_unknown(self, tmp_path):
        header, summary, _rest = _gcc48_data_parts()
        raw = header + summary + struct.pack("<II", 0, 0)
        assert gcov_408_writer(self._write(tmp_path, raw, "a.gcda")) == "unknown"

    @pytest.mark.parametrize(
        ("stamp", "is_408"),
        [
            ("408*", True),
            ("408R", True),
            ("408!", True),
            ("409*", False),
            ("B11*", False),
            ("40", False),
            (None, False),
        ],
    )
    def test_is_408_stamp(self, stamp, is_408):
        assert is_408_stamp(stamp) is is_408

    def test_the_tally_leaves_neutral_and_headerless_files_out(self):
        found = [
            GcovWriter("408*", "gcc"),
            GcovWriter("408*", "neutral"),
            GcovWriter(None, "unknown"),
            GcovWriter("408R", "gcc"),
        ]
        assert tally_gcc48_files(found) == Gcc48Files(gcc=2, others=0)
        mixed = [*found, GcovWriter("408*", "unknown"), GcovWriter("B11*", "unknown")]
        assert tally_gcc48_files(mixed) == Gcc48Files(gcc=2, others=2)
