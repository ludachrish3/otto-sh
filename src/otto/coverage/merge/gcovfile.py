"""Read just enough of a ``.gcda`` / ``.gcno`` to tell whether the two decode together.

A ``.gcda`` decodes only against the notes of the compilation that produced
its binary. GNU gcov refuses a bad pair loudly; llvm-cov prints a complaint,
exits 0 and records the file at zero hits. So the pair is checked structurally
before gcov runs: for every pair, the header's format version and build stamp,
each decoded in its own file's byte order (a gcc cross build writes the notes in
the build host's order and the data in the target's); for a pair llvm-cov
reads (:func:`~otto.host.gcovformat.is_llvm_stamp`), the per-function
checksums too, because LLVM's build stamp is a structure hash that does not
move when lines shift. Records are walked by the layout the notes' version
names (:mod:`otto.host.gcovformat`): ``B11*`` is gcc 11.1's layout.
"""

import struct
from dataclasses import dataclass
from pathlib import Path

from ...host.gcovformat import (
    LLVM_402,
    PLACEHOLDER_CWDS,
    GcovHeader,
    Layout,
    is_llvm_stamp,
    layout_for,
    notes_preamble,
    parse_header,
)
from ...host.gcovformat import function_records as walk_function_records
from ..passthrough import decode

_HEADER_LEN = 12
_RECORD_HEAD_LEN = 8  # tag + length
_WORD = 4
_TAG_FUNCTION = 0x01000000
_TAG_LINES = 0x01450000


def read_header(path: Path) -> bytes | None:
    """Return the 12-byte gcov header (magic, version, stamp), or ``None`` for a shorter file."""
    with path.open("rb") as f:
        header = f.read(_HEADER_LEN)
    return header if len(header) == _HEADER_LEN else None


def _records(data: bytes, layout: Layout | None) -> set[tuple[int, ...]] | None:
    header = parse_header(data)
    if header is None:
        return None
    layout = layout if layout is not None else layout_for(header.version)
    if layout is None:
        return None
    walked = walk_function_records(data, header, layout)
    return None if walked is None else set(walked)


def function_records(path: Path) -> set[tuple[int, ...]] | None:
    """Return the (ident, checksums...) set of a gcov notes or data file.

    The file's version names its layout: notes skip their compile directory
    and support word, data has neither. ``None`` for a file that does not
    walk cleanly in that layout, or whose version no layout covers.
    """
    return _records(path.read_bytes(), None)


def _compared_headers(gcda: Path, gcno: Path) -> str | GcovHeader:
    """Return why the headers of *gcda* and *gcno* disagree, or the notes' header when they agree.

    Each header is decoded in its own file's byte order, so a gcc cross
    build's pair (notes in the build host's order, data in the target's)
    compares equal when version and stamp are.
    """
    data_raw = read_header(gcda)
    notes_raw = read_header(gcno)
    if data_raw is None or notes_raw is None:
        return f"{gcda}: header too short to read (data or notes file {gcno})"
    data, notes = parse_header(data_raw), parse_header(notes_raw)
    if data is None or data.notes:
        return f"{gcda}: not a gcov data file (notes file {gcno})"
    if notes is None or not notes.notes:
        return f"{gcda}: notes file {gcno} is not a gcov notes file"
    if notes.version != data.version:
        return (
            f"{gcda}: format version {data.version} does not match notes file "
            f"{gcno} ({notes.version}) — written by different compiler generations"
        )
    if notes.stamp != data.stamp:
        return (
            f"{gcda}: stamp mismatch with notes file {gcno} "
            f"(data {data.stamp:#x} vs notes {notes.stamp:#x})"
        )
    return notes


def incompatibility(gcda: Path, gcno: Path) -> str | None:
    """Return why *gcda* cannot be decoded against *gcno*, or ``None`` when it can.

    The headers are compared for every pair; the function records only for
    llvm-cov's stamps, where a walk that does not complete makes no claim.
    """
    parsed = _compared_headers(gcda, gcno)
    if isinstance(parsed, str):
        return parsed
    if not is_llvm_stamp(parsed.version):
        return None  # GNU gcov checks a gcc pair's functions itself, and loudly
    layout = layout_for(parsed.version)
    if layout is None:
        return None
    # the notes choose the layout both files are walked in
    data_funcs = _records(gcda.read_bytes(), layout)
    if not data_funcs:
        return None
    notes_funcs = _records(gcno.read_bytes(), layout)
    if not notes_funcs:
        return None
    missing = data_funcs - notes_funcs
    if not missing:
        return None
    return (
        f"{gcda}: function checksums do not match notes file {gcno} "
        f"({len(missing)} of {len(data_funcs)} functions differ) — source lines "
        f"changed since the shipped binary was built"
    )


@dataclass(frozen=True)
class GcnoSources:
    """The source names one notes file records, as written (absolute or relative).

    ``cwd`` is gcc's recorded compile directory — the base a relative gcc name
    resolves against; ``None`` when the file records none, or only a
    placeholder.
    """

    cwd: str | None
    names: list[str]


class _Reader:
    """Walk bytes with bounds checks: reads stay below ``limit`` or raise ``ValueError``.

    Words are read in *order*, the :mod:`struct` prefix of the file's header
    (``"<"`` or ``">"``); string bytes are stored as written in either order.
    """

    def __init__(self, data: bytes, *, byte_lengths: bool, order: str) -> None:
        self.data = data
        self.pos = 0
        self.limit = len(data)
        self.byte_lengths = byte_lengths
        self._word = f"{order}I"

    def u32(self) -> int:
        if self.pos + _WORD > self.limit:
            raise ValueError("truncated")
        (value,) = struct.unpack_from(self._word, self.data, self.pos)
        self.pos += _WORD
        return value

    def string(self) -> str:
        n = self.u32()
        size = n if self.byte_lengths else n * _WORD
        if self.pos + size > self.limit:
            raise ValueError("truncated string")
        raw = self.data[self.pos : self.pos + size]
        self.pos += size
        return decode(raw.split(b"\0", 1)[0])


@dataclass(frozen=True)
class GcnoFunction:
    """One function a notes file records: its name, its source as written, its first line."""

    name: str
    source: str
    start_line: int


@dataclass(frozen=True)
class _NotesName:
    """One source name met in a notes walk, with the function it belongs to, if any."""

    source: str
    function: GcnoFunction | None


@dataclass(frozen=True)
class _NotesWalk:
    """What one walk of a notes file found, in file order."""

    cwd: str | None
    names: list[_NotesName]


def _walk_notes(path: Path) -> _NotesWalk | None:
    """Walk the records of notes file *path*; ``None`` for a file this reader does not know.

    Each function record yields its source with the function (name, source,
    start line, the first of the layout's location words); each lines record
    yields every source name it holds. A big-endian target's notes walk in
    their own byte order, as the header shows it.
    """
    try:
        data = path.read_bytes()
    except OSError:
        return None
    header = parse_header(data)
    if header is None or not header.notes:
        return None
    layout = layout_for(header.version)
    if layout is None or layout is LLVM_402:
        return None
    preamble = notes_preamble(data, header, layout)
    if preamble is None:
        return None
    cwd = None if preamble.cwd in PLACEHOLDER_CWDS else preamble.cwd
    r = _Reader(data, byte_lengths=layout.byte_lengths, order=header.order)
    r.pos = preamble.end
    names: list[_NotesName] = []
    try:
        while r.pos < len(data):
            r.limit = len(data)
            if r.pos + _RECORD_HEAD_LEN > len(data):
                return None  # a trailing partial tag/length
            tag, length = r.u32(), r.u32()
            if tag == 0:
                break
            end = r.pos + (length if layout.byte_lengths else length * _WORD)
            if end > len(data):
                return None
            r.limit = end  # field reads cannot run into the next record
            if tag == _TAG_FUNCTION:
                for _ in range(layout.announce_words):
                    r.u32()
                function = r.string()
                if layout.function_artificial:
                    r.u32()
                source = r.string()
                # start line (+ columns, end line on gcc): all mandatory
                tail = [r.u32() for _ in range(layout.function_tail_words)]
                names.append(_NotesName(source, GcnoFunction(function, source, tail[0])))
            elif tag == _TAG_LINES:
                r.u32()  # block
                terminated = False
                while r.pos < end:
                    if r.u32() == 0:
                        name = r.string()
                        if not name:
                            terminated = True
                            break
                        names.append(_NotesName(name, None))
                if not terminated:
                    return None  # a lines record must end with an empty name
            r.pos = end
    except ValueError:
        return None
    return _NotesWalk(cwd=cwd, names=names)


def gcno_sources(path: Path) -> GcnoSources | None:
    """Return every source name *path* records, or ``None`` for a file this reader does not know.

    Function records name the file each function lives in; line records name
    every file a block's lines come from, headers included. A recorded cwd of
    ``"."`` or ``""`` is a placeholder (clang 21 writes ``"."``, older clang
    forced to a gcc tag ``""``) and reads as ``None``, as no cwd at all does.
    """
    walk = _walk_notes(path)
    if walk is None:
        return None
    names = dict.fromkeys(entry.source for entry in walk.names)
    return GcnoSources(cwd=walk.cwd, names=[n for n in names if n])


def gcno_functions(path: Path) -> list[GcnoFunction] | None:
    """Return every function *path* records, in file order.

    ``None`` exactly where :func:`gcno_sources` is ``None``: a file this
    reader does not know or that does not walk cleanly.
    """
    walk = _walk_notes(path)
    if walk is None:
        return None
    return [entry.function for entry in walk.names if entry.function is not None]
