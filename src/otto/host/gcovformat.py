"""Read a gcov notes or data file's header: its record layout and the stamps llvm-cov reads.

Every ``.gcno`` / ``.gcda`` opens with a magic (``gcno`` / ``gcda``, stored
reversed on a little-endian target), a 4-character format version (the gcov
*stamp*) and a 32-bit build stamp. Two things follow from the version alone:

* **The layout** — where the records start and how lengths are counted
  (:func:`layout_for`).
* **The reader** — :func:`is_llvm_stamp` names the stamps ``llvm-cov`` reads:
  ``402*`` and ``408*``, which LLVM writes up to clang 19, and ``B11*``, gcc
  11.1.0's stamp, which LLVM writes from clang 20. gcc 4.8 writes ``408*``
  too (Red Hat's gcc 4.8 ``408R``); :func:`read_gcov_writer` tells its files
  from clang's by their first function record, so the caller can hand a set
  gcc 4.8 wrote whole to gcov 4.8. Every other stamp is read
  by the GNU gcov of the GCC release it names: gcc 4.7 and 4.9 write
  ``407*`` and ``409*`` (:func:`gcc4_release`), gcc 5 and 6 a digit-led
  ``5NN*``/``6NN*``, and gcc 7 on a letter-led word (``A75*``, ``B33*``). One
  that names no release falls to the system gcov with a warning. Past the
  12-byte header, only a ``408`` file's first function record takes part in
  that choice.

The standard library and :mod:`otto.errors` only, so every package that reads gcov
files can import it.
"""

import struct
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from ..errors import OttoError

LLVM_COV_STAMPS = frozenset({"402*", "408*", "B11*"})
"""The gcov stamps ``llvm-cov`` reads: LLVM's ``402*``/``408*`` up to clang 19, and ``B11*``
from clang 20. gcc 4.8 writes ``408*`` and gcc 11.1.0 ``B11*`` too; a configured GNU gcov of
that release reads their data."""

GCC_407_STAMP = "407*"
"""The gcov stamp gcc 4.7 writes."""

GCC_409_STAMP = "409*"
"""The gcov stamp gcc 4.9 writes."""

# The gcc 4 releases a GNU gcov here reads, by their stamp's first three characters. gcc
# 4.8's ``408`` is the stamp clang writes too, so the writer decides (gcov_408_writer).
_GCC_4_RELEASES = {GCC_407_STAMP[:3]: "4.7", GCC_409_STAMP[:3]: "4.9"}

PLACEHOLDER_CWDS = frozenset({"", "."})
"""The compile directories that record none (clang 21 writes ``"."``, and older clang forced
to a gcc stamp writes ``""``)."""

_VERSION_LEN = 4
_MAGIC_LEN = 4
_MIN_HEADER_LEN = _MAGIC_LEN + _VERSION_LEN  # magic and version: enough to name the file
HEADER_LEN = 12
"""The length in bytes of a gcov file's header (magic, version and build stamp)."""
_WORD = 4
_RECORD_HEAD = 8  # tag + length
_TAG_FUNCTION = 0x01000000
_NOTES_MAGICS = {b"oncg": False, b"gcno": True}  # magic -> big-endian
_DATA_MAGICS = {b"adcg": False, b"gcda": True}
_NEGATIVE = 0x80000000  # a data length's sign bit
_GCC_FIRST_CWD = 9
_GCC_BYTE_LENGTHS = 12
_GCC_FIRST_LETTER_LEAD = 7  # gcc 4 to 6 lead with the major's digit, gcc 7 on with a letter
_GCC_DIGIT_LEAD_MAJORS = "56"  # the digit-led majors a stamp decodes to
_GCC_FIRST_SUPPORT_WORD = 8


@dataclass(frozen=True)
class Layout:
    """How one generation of the gcov format lays out its records."""

    name: str
    header_len: int
    """Bytes before the first record (data) or the notes preamble."""
    byte_lengths: bool
    """Record and string lengths count bytes, not 32-bit words."""
    notes_cwd: bool
    """Notes record the compile directory after the header."""
    notes_support_word: bool
    """Notes carry the has-unexecuted-blocks word after the header (and the cwd)."""
    announce_words: int
    """The checksum words leading a function record, ident plus one or two checksums."""
    function_artificial: bool
    """A notes function record carries an artificial-function word after its name."""
    function_tail_words: int
    """Location words after a notes function record's filename."""
    negative_counter_lengths: bool
    """Whether a data record's length may be negative, as gcc 11+ writes all-zero counters
    (their negated count, and no payload); gcc 9 and 10 never set the sign bit."""


LLVM_402 = Layout("llvm 4.2", 12, False, False, False, 2, False, 1, False)
LLVM_408 = Layout("llvm 4.8", 12, False, False, False, 3, False, 1, False)
GCC_407 = LLVM_408
"""The layout gcc 4.7 through 7 write (``407*`` to ``A7N*``): the record shape llvm's ``408*``
emulates, read from real files."""
GCC_8 = Layout("gcc 8", 12, False, False, True, 3, True, 3, False)
GCC_9 = Layout("gcc 9-11", 12, False, True, True, 3, True, 4, True)
GCC_12 = Layout("gcc 12+", 16, True, True, True, 3, True, 4, True)


def gcov_stamp_major(stamp: str) -> int | None:
    """Decode the GCC major a gcov version word names, or ``None``.

    gcc 7 on writes the word as ``<lead><major digit><minor digit>*``: the
    lead is ``'A'`` for majors 7-9 and ``'B'`` for 10-19 (``'A95*'`` is 9.5,
    ``'B24*'`` 12.4), each later letter adding ten. gcc 4 to 6 write
    ``<major digit><two minor digits>*`` (``'504*'`` is 5.4, ``'605*'`` 6.5),
    so a ``5`` or ``6`` lead is that major. A ``4`` lead (gcc 4's ``'407*'``,
    and the ``402*``/``408*`` LLVM writes) names no major, and neither does a
    letter-led word below 7 (``'A64*'``), which no gcc writes, nor anything
    else that is not one of those shapes.
    """
    if len(stamp) != _VERSION_LEN or not (stamp[1].isdigit() and stamp[2].isdigit()):
        return None
    if stamp[0] in _GCC_DIGIT_LEAD_MAJORS:
        return int(stamp[0])
    if not ("A" <= stamp[0] <= "Z"):
        return None
    major = (ord(stamp[0]) - ord("A")) * 10 + int(stamp[1])
    return major if major >= _GCC_FIRST_LETTER_LEAD else None


def gcc4_release(stamp: str) -> str | None:
    """Return the gcc 4 release (``"4.7"``, ``"4.9"``) *stamp* names, or ``None``.

    The release is the stamp's first three characters; the fourth is the build's status
    letter (``*`` for a release, ``e`` for a trunk build).
    """
    return _GCC_4_RELEASES.get(stamp[:3]) if len(stamp) == _VERSION_LEN else None


def is_llvm_stamp(stamp: str) -> bool:
    """Return whether gcov *stamp* is one ``llvm-cov`` reads (:data:`LLVM_COV_STAMPS`)."""
    return stamp in LLVM_COV_STAMPS


def layout_for(version: str) -> Layout | None:
    """Return the record layout of *version*, or ``None`` for one no reader here supports."""
    if version == "402*":
        return LLVM_402
    if gcc4_release(version) is not None:
        return GCC_407
    if version[:3] == "408":
        # llvm's ``408*`` emulates gcc 4.8, whose ``408`` plus a release
        # letter has the same record shape
        return LLVM_408
    major = gcov_stamp_major(version)
    if major is None:
        return None
    if major < _GCC_FIRST_SUPPORT_WORD:
        return GCC_407  # gcc 5 to 7 keep gcc 4.7's record shape
    if major < _GCC_FIRST_CWD:
        return GCC_8
    return GCC_9 if major < _GCC_BYTE_LENGTHS else GCC_12


@dataclass(frozen=True)
class GcovHeader:
    """A gcov file's magic, version and stamp, decoded in the byte order its magic shows."""

    notes: bool
    """A notes (``.gcno``) file; otherwise a data (``.gcda``) file."""
    big_endian: bool
    version: str
    stamp: int | None
    """``None`` when the file ends before it."""

    def describe(self) -> str:
        """Name the file's kind, version and byte order, as a reason prints them.

        >>> from otto.host.gcovformat import GcovHeader
        >>> GcovHeader(notes=True, big_endian=True, version="B33*", stamp=7).describe()
        'notes B33*, big-endian'
        """
        kind = "notes" if self.notes else "data"
        order = "big" if self.big_endian else "little"
        return f"{kind} {self.version}, {order}-endian"

    @property
    def order(self) -> str:
        """The :mod:`struct` byte-order prefix the file's words use."""
        return ">" if self.big_endian else "<"


def parse_header(data: bytes) -> GcovHeader | None:
    """Return the header leading *data*, or ``None`` when it is no gcov file."""
    if len(data) < _MIN_HEADER_LEN:
        return None
    magic = data[:_MAGIC_LEN]
    if magic in _NOTES_MAGICS:
        notes, big_endian = True, _NOTES_MAGICS[magic]
    elif magic in _DATA_MAGICS:
        notes, big_endian = False, _DATA_MAGICS[magic]
    else:
        return None
    raw = data[_MAGIC_LEN : _MAGIC_LEN + _VERSION_LEN]
    version = (raw if big_endian else raw[::-1]).decode(errors="replace")
    stamp = None
    if len(data) >= HEADER_LEN:
        (stamp,) = struct.unpack_from(">I" if big_endian else "<I", data, 8)
    return GcovHeader(notes=notes, big_endian=big_endian, version=version, stamp=stamp)


INFO_STAMP_OFFSETS = {32: 8, 64: 16}
"""Where the build stamp sits in a ``gcov_info``, by pointer width: past the 4-byte version
word and the ``next`` pointer, which a 64-bit target aligns to 8 bytes."""


def version_word(version: str, *, big_endian: bool) -> bytes:
    """Return the 4 bytes a target of the given byte order stores for gcov *version*.

    The word is a 32-bit integer whose bytes spell *version* most significant
    first, so a big-endian target stores the characters in order and a
    little-endian one reversed.
    """
    raw = version.encode()
    return raw if big_endian else raw[::-1]


def info_stamps(image: bytes, version: str, *, pointer_bits: int, big_endian: bool) -> list[int]:
    """Return every build stamp of the ``gcov_info`` structs baked into *image*.

    A ``gcov_info`` opens with the version word for *version*; the stamp follows
    ``INFO_STAMP_OFFSETS[pointer_bits]`` bytes in. Both are words of the target
    the image was built for, so *pointer_bits* and *big_endian* come from the
    image's own ELF header: the notes file's byte order is the compiler's choice
    and need not be the target's.
    """
    offset = INFO_STAMP_OFFSETS[pointer_bits]
    word = version_word(version, big_endian=big_endian)
    fmt = ">I" if big_endian else "<I"
    stamps = []
    at = image.find(word)
    while at != -1 and at + offset + _WORD <= len(image):
        stamps.append(struct.unpack_from(fmt, image, at + offset)[0])
        at = image.find(word, at + 1)
    return stamps


def read_gcov_version(path: Path) -> str | None:
    """Return a ``.gcno``/``.gcda`` file's 4-char version (``'B33*'``, ``'408*'``).

    Both file kinds carry it at bytes 4:8 behind their magic, in either byte
    order. ``None`` for anything unreadable or not a gcov file.
    """
    try:
        with path.open("rb") as f:
            head = f.read(_MAGIC_LEN + _VERSION_LEN)
    except OSError:
        return None
    header = parse_header(head)
    return None if header is None else header.version


# How much of a ``408`` file :func:`read_gcov_writer` reads. A gcc 4.8 data file may lead
# with one program summary per program its object was linked into, each at most 17 + 5 * 252
# words (gcov-io.h's GCOV_TAG_SUMMARY_LENGTH, GCOV_HISTOGRAM_SIZE), about 5 KiB; 64 KiB holds
# a dozen of the largest and hundreds of usual ones, and a notes file's first function record
# (its mangled name and source path) is far smaller. A file whose first function lies past
# the bound is ``unknown``.
_WRITER_READ_LIMIT = 64 * 1024
_FUNCTION_DATA_WORDS = 3  # a 408 data file's function record: ident and two checksums
_TAG_OBJECT_SUMMARY = 0xA1000000
_TAG_PROGRAM_SUMMARY = 0xA3000000
_SUMMARY_FIXED_WORDS = 17  # gcc 4.8's summary: checksum, one counter kind's 16 words...
_SUMMARY_BUCKET_WORDS = 5  # ...and 5 words per histogram bucket
_GCC_48_PREFIX = "408"
_LLVM_STATUS = "*"  # the only fourth byte clang writes after ``408``
_NO_FUNCTION = -1  # a well-formed file that ends before any function record

GCC_48 = "gcc"
"""A ``408`` file gcc 4.8 positively wrote."""
CLANG = "clang"
"""A ``408*`` file clang positively wrote."""
NEUTRAL = "neutral"
"""A well-formed ``408`` file with no function record: nothing a reader can misread."""
UNKNOWN = "unknown"
"""Any other file, with no ``408`` stamp, malformed, cut short, or with neither writer's marks."""


def is_408_stamp(stamp: str | None) -> bool:
    """Return whether *stamp* is one of gcc 4.8's: ``408`` and any fourth byte.

    gcc 4.8 writes ``408*`` (which clang 11 to 19 write too) and Red Hat's gcc
    4.8 ``408R``. The one test of that, for every site that routes on it.
    """
    return stamp is not None and stamp[:3] == _GCC_48_PREFIX


@dataclass(frozen=True)
class GcovWriter:
    """A gcov file's stamp and, for a ``408`` stamp, who wrote it (:func:`read_gcov_writer`)."""

    stamp: str | None
    """The file's 4-character stamp; ``None`` for a file with no gcov header."""
    writer: str
    """:data:`GCC_48`, :data:`CLANG`, :data:`NEUTRAL` or :data:`UNKNOWN`; always
    :data:`UNKNOWN` for another stamp."""


def read_gcov_writer(path: Path) -> GcovWriter:
    """Return the stamp of the notes or data file *path* and, for a ``408`` stamp, its writer.

    gcc 4.8 and clang both stamp ``408*``; the first function record tells them
    apart. clang writes the header's build stamp as every function's cfg
    checksum and numbers its first function 0; gcc 4.8 writes a CRC of the
    function's own flow graph there and numbers its functions from 1. A
    well-formed first function record with both of clang's marks is
    :data:`CLANG`, one with both of gcc's is :data:`GCC_48`. A well-formed file
    that ends with no function record (a notes file of a source with no
    function; a data file of summaries alone) is :data:`NEUTRAL`. Anything else
    is :data:`UNKNOWN`: a record of another shape (clang before 11 writes
    ``408*`` with no cfg checksum unless also asked for one), no function
    record within the first 64 KiB, a summary of the wrong length, a truncated
    or malformed file. A data file's leading summaries and empty function
    records (gcc 4.8 writes one for a function another object owns) are passed
    over. A ``408`` stamp whose fourth byte is not ``*`` (Red Hat's gcc 4.8
    writes ``408R``) is never clang's, so clang's marks there are
    :data:`UNKNOWN`. Opens the file once and reads only its header for any other
    stamp; never raises.
    """
    try:
        with path.open("rb") as f:
            head = f.read(HEADER_LEN)
            header = parse_header(head)
            if header is None:
                return GcovWriter(None, UNKNOWN)
            if not is_408_stamp(header.version):
                return GcovWriter(header.version, UNKNOWN)
            data = head + f.read(_WRITER_READ_LIMIT - HEADER_LEN)
    except (OSError, ValueError):  # ValueError: a path with a NUL
        return GcovWriter(None, UNKNOWN)
    writer = _writer_of(data, header, complete=len(data) < _WRITER_READ_LIMIT)
    if writer == CLANG and header.version[3:] != _LLVM_STATUS:
        writer = UNKNOWN
    return GcovWriter(header.version, writer)


def gcov_408_writer(path: Path) -> str:
    """Return who wrote *path*: :attr:`GcovWriter.writer` of :func:`read_gcov_writer`."""
    return read_gcov_writer(path).writer


@dataclass(frozen=True)
class Gcc48Files:
    """How many of a set of coverage files gcc 4.8 positively wrote, and how many it did not."""

    gcc: int
    """``408`` files :func:`read_gcov_writer` names :data:`GCC_48`."""
    others: int
    """Every other file with a gcov stamp, :data:`NEUTRAL` ones excepted: clang's, of
    unknown writer, or another stamp's."""

    @property
    def all_gcc(self) -> bool:
        """Whether gcov 4.8 may read the set, as it may when gcc 4.8 wrote every counted file."""
        return self.gcc > 0 and self.others == 0


def tally_gcc48_files(found: Iterable[GcovWriter]) -> Gcc48Files:
    """Count *found* into :class:`Gcc48Files`: the one count of who wrote a set of files.

    A file with no gcov header and a :data:`NEUTRAL` one count for neither side.
    """
    gcc = others = 0
    for one in found:
        if one.stamp is None or one.writer == NEUTRAL:
            continue
        if one.writer == GCC_48:
            gcc += 1
        else:
            others += 1
    return Gcc48Files(gcc=gcc, others=others)


def _writer_of(data: bytes, header: GcovHeader, *, complete: bool) -> str:
    if header.stamp is None:
        return UNKNOWN
    body = _first_function_body(data, header, complete=complete)
    if body is None:
        return UNKNOWN
    if body == _NO_FUNCTION:
        return NEUTRAL
    ident, _checksum, cfg_checksum = struct.unpack_from(f"{header.order}III", data, body)
    if ident == 0 and cfg_checksum == header.stamp:
        return CLANG
    if ident != 0 and cfg_checksum != header.stamp:
        return GCC_48
    return UNKNOWN


def _terminated(data: bytes, start: int, end: int) -> bool:
    """Return whether the gcov string from *start* (its length word) to *end* ends in a NUL."""
    return end > start + _WORD and data[end - 1] == 0


def _summary_shaped(words: int) -> bool:
    """Return whether *words* is a gcc 4.8 summary's length: 17, plus 5 per bucket."""
    extra = words - _SUMMARY_FIXED_WORDS
    return extra >= 0 and extra % _SUMMARY_BUCKET_WORDS == 0


def _first_function_body(data: bytes, header: GcovHeader, *, complete: bool) -> int | None:
    """Return where *data*'s first function record's words start, if it is gcc 4.8-shaped.

    A notes file's first record must be it: ident, two checksums, the name and
    source strings (each NUL-ended) and the line, filling its length exactly. A
    data file may lead with summaries (each of a summary's length) and empty
    function records; its first other record must be a function of exactly
    ident and two checksums. Any other tag, an end marker included, is not that
    shape (``None``). A *complete* file that ends cleanly before any function
    record is ``_NO_FUNCTION``.
    """
    order = header.order
    pos = HEADER_LEN
    while pos + _RECORD_HEAD <= len(data):
        tag, words = struct.unpack_from(f"{order}II", data, pos)
        body = pos + _RECORD_HEAD
        end = body + words * _WORD
        if end > len(data):
            return None
        if header.notes:
            if tag != _TAG_FUNCTION:
                return None
            fixed = body + _FUNCTION_DATA_WORDS * _WORD
            try:
                name = read_string(data, fixed, order=order, byte_lengths=False, limit=end)
                source = read_string(data, name.end, order=order, byte_lengths=False, limit=end)
            except StringOverrunError:
                return None
            if not (_terminated(data, fixed, name.end) and _terminated(data, name.end, source.end)):
                return None
            return body if source.end + _WORD == end else None
        if tag in (_TAG_OBJECT_SUMMARY, _TAG_PROGRAM_SUMMARY):
            if not _summary_shaped(words):
                return None
        elif tag != _TAG_FUNCTION:
            return None
        elif words == _FUNCTION_DATA_WORDS:
            return body
        elif words != 0:
            return None
        pos = end
    return _NO_FUNCTION if complete and pos == len(data) else None


class StringOverrunError(OttoError, ValueError):
    """A gcov string that does not fit before its limit: its length word, or its bytes.

    ``size`` is the byte count the length word gave, ``None`` when the word
    itself is cut off; ``end`` is where the word or the bytes would end.
    """

    def __init__(self, size: int | None, end: int) -> None:
        part = "string length" if size is None else f"{size}-byte string"
        super().__init__(f"the {part} ends at byte {end}, past its limit")
        self.size = size
        self.end = end


class GcovString(NamedTuple):
    """One string :func:`read_string` read, and where the field after it starts."""

    text: str
    end: int


def read_string(
    data: bytes, pos: int, *, order: str, byte_lengths: bool, limit: int | None = None
) -> GcovString:
    r"""Return the gcov string at *pos* in *data* and the offset just past it.

    A string is a length word in *order* (a :mod:`struct` prefix) counting
    bytes when *byte_lengths* and 32-bit words otherwise, then that many
    bytes of text padded with NULs. The text stops at its first NUL; every
    byte that is not UTF-8 passes through as a lone surrogate
    (``surrogateescape``), as source text does
    (``otto.coverage.passthrough``). Raises :class:`StringOverrunError` when the
    string does not fit before *limit*, the end of *data* by default.

    >>> from otto.host.gcovformat import read_string
    >>> read_string(b"\x02\x00\x00\x00ab\xe9\x00\x00\x00\x00\x00", 0, order="<", byte_lengths=False)
    GcovString(text='ab\udce9', end=12)
    """
    limit = len(data) if limit is None else limit
    if pos + _WORD > limit:
        raise StringOverrunError(None, pos + _WORD)
    (n,) = struct.unpack_from(f"{order}I", data, pos)
    pos += _WORD
    end = pos + (n if byte_lengths else n * _WORD)
    if end > limit:
        raise StringOverrunError(end - pos, end)
    return GcovString(data[pos:end].split(b"\0", 1)[0].decode("utf-8", "surrogateescape"), end)


@dataclass(frozen=True)
class NotesPreamble:
    """What a notes file records between its header and its first record."""

    cwd: str | None
    """The compile directory as written; ``None`` for a layout without one."""
    support: int | None
    """The has-unexecuted-blocks word; ``None`` for a layout without one."""
    end: int
    """The offset of the first record."""


def _magics_hint(magics: dict[bytes, bool]) -> str:
    """Spell *magics* (magic -> big-endian) as a hint: the magic each byte order writes."""
    spelled = sorted(magics.items(), key=lambda item: item[1])
    return ", ".join(
        f"{magic.decode()} when written {'big' if big else 'little'}-endian"
        for magic, big in spelled
    )


def header_or_why(data: bytes, *, notes: bool) -> GcovHeader | str:
    """Return the header of gcov notes (*notes*) or data *data*, or why it holds none.

    The one judgement of a gcov file's first 12 bytes: long enough, a gcov
    magic, the expected kind, a stamp. A refusal names what was found, and
    once the magic is known, the file's kind, version and byte order.

    >>> from otto.host.gcovformat import header_or_why
    >>> header_or_why(b"gcnoB33*", notes=True)
    'notes B33*, big-endian: it ends before its build stamp'
    """
    kind = "notes" if notes else "data"
    if len(data) < _MIN_HEADER_LEN:
        return f"it is {len(data)} bytes, shorter than a gcov header"
    header = parse_header(data)
    if header is None:
        hint = _magics_hint(_NOTES_MAGICS if notes else _DATA_MAGICS)
        return f"its first 4 bytes {data[:_MAGIC_LEN]!r} are not a gcov magic ({kind} start {hint})"
    if header.notes != notes:
        found, ext = ("notes", "gcno") if header.notes else ("data", "gcda")
        return f"it is a {found} (.{ext}) file, not {kind} ({header.describe()})"
    if header.stamp is None:
        return f"{header.describe()}: it ends before its build stamp"
    return header


def notes_preamble_or_why(data: bytes, header: GcovHeader, layout: Layout) -> NotesPreamble | str:
    """Return the cwd and support word of notes *data*, or why they do not fit in it.

    The reason gives the lengths met: a compile directory read as far longer
    than the file is the mark of a file walked in the wrong byte order or layout.
    """
    pos = layout.header_len
    if pos > len(data):
        return f"it ends at byte {len(data)}, inside its {pos}-byte header"
    cwd = support = None
    if layout.notes_cwd:
        try:
            cwd, pos = read_string(data, pos, order=header.order, byte_lengths=layout.byte_lengths)
        except StringOverrunError as e:
            if e.size is None:
                return f"it ends at byte {len(data)}, before its compile directory's length"
            return (
                f"its compile directory is {e.size} bytes long and ends at byte {e.end}, "
                f"past the file's {len(data)} bytes"
            )
    if layout.notes_support_word:
        if pos + _WORD > len(data):
            return f"it ends at byte {len(data)}, before its support word"
        (support,) = struct.unpack_from(f"{header.order}I", data, pos)
        pos += _WORD
    return NotesPreamble(cwd=cwd, support=support, end=pos)


def notes_preamble(data: bytes, header: GcovHeader, layout: Layout) -> NotesPreamble | None:
    """Return the cwd and support word of notes *data*, or ``None`` when it is cut short.

    :func:`notes_preamble_or_why` without the reason.
    """
    got = notes_preamble_or_why(data, header, layout)
    return None if isinstance(got, str) else got


def function_records(
    data: bytes, header: GcovHeader, layout: Layout
) -> list[tuple[int, ...]] | None:
    """Return each function record's leading words (ident, checksums) in file order.

    *layout* says where the records start (notes skip their cwd and support
    word, data has neither) and how lengths count. A gcc function record of
    length 0 stands for a function another unit owns and is skipped, as is a
    counter record whose length is negative (gcc 11+: its counters are all
    zero and not written). ``None`` when the file does not walk cleanly: a
    record runs past the end, a function record is shorter than its
    checksums, or bytes trail the last record.
    """
    if header.notes:
        preamble = notes_preamble(data, header, layout)
        if preamble is None:
            return None
        pos = preamble.end
    else:
        pos = layout.header_len
    if pos > len(data):
        return None
    order = header.order
    out: list[tuple[int, ...]] = []
    while pos < len(data):
        if pos + _WORD > len(data):
            return None
        (tag,) = struct.unpack_from(f"{order}I", data, pos)
        if tag == 0:
            break  # end of file
        if pos + _RECORD_HEAD > len(data):
            return None
        (length,) = struct.unpack_from(f"{order}I", data, pos + _WORD)
        pos += _RECORD_HEAD
        if layout.negative_counter_lengths and not header.notes and length & _NEGATIVE:
            nbytes = 0
        else:
            nbytes = length if layout.byte_lengths else length * _WORD
        if pos + nbytes > len(data):
            return None
        if tag == _TAG_FUNCTION and nbytes:
            if nbytes < layout.announce_words * _WORD:
                return None
            out.append(struct.unpack_from(f"{order}{layout.announce_words}I", data, pos))
        pos += nbytes
    return out
