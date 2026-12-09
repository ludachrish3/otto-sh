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
    header_or_why,
    is_llvm_stamp,
    layout_for,
    notes_preamble_or_why,
    parse_header,
)
from ...host.gcovformat import function_records as walk_function_records
from ..passthrough import decode

_HEADER_LEN = 12
_RECORD_HEAD_LEN = 8  # tag + length
_WORD = 4
_TAG_FUNCTION = 0x01000000
_TAG_LINES = 0x01450000


def read_header(path: Path) -> bytes:
    """Return the first 12 bytes of *path*, the gcov header (magic, version, stamp), or fewer."""
    with path.open("rb") as f:
        return f.read(_HEADER_LEN)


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
    data = header_or_why(read_header(gcda), notes=False)
    if isinstance(data, str):
        return f"{gcda}: {data} (notes file {gcno})"
    notes = header_or_why(read_header(gcno), notes=True)
    if isinstance(notes, str):
        return f"{gcda}: notes file {gcno}: {notes}"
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


def _notes_header(data: bytes) -> "tuple[GcovHeader, Layout] | str":
    """Return the header of notes *data* and the layout its version names, or why there is none."""
    header = header_or_why(data, notes=True)
    if isinstance(header, str):
        return header
    layout = layout_for(header.version)
    if layout is None:
        why = f"version {header.version} has no record layout this reader knows"
        return f"{header.describe()}: {why}"
    if layout is LLVM_402:
        return f"{header.describe()}: LLVM's 402* notes are not read by this reader"
    return header, layout


def _walk_notes(path: Path) -> _NotesWalk | str:
    """Walk the records of notes file *path*, or say why this reader cannot.

    Each function record yields its source with the function (name, source,
    start line, the first of the layout's location words); each lines record
    yields every source name it holds. Words are read in the byte order the
    header shows. A refusal past the header names the file's kind, version
    and byte order, and the offsets and lengths it met: a record that
    overruns the file by a few bytes was cut short, one that overruns it by
    far was read in the wrong layout or byte order.
    """
    try:
        data = path.read_bytes()
    except OSError as e:
        return f"it cannot be opened: {e.strerror or e}"
    known = _notes_header(data)
    if isinstance(known, str):
        return known
    header, layout = known
    label = header.describe()
    preamble = notes_preamble_or_why(data, header, layout)
    if isinstance(preamble, str):
        return f"{label}: {preamble}"
    cwd = None if preamble.cwd in PLACEHOLDER_CWDS else preamble.cwd
    r = _Reader(data, byte_lengths=layout.byte_lengths, order=header.order)
    r.pos = preamble.end
    names: list[_NotesName] = []
    start = tag = end = 0
    try:
        while r.pos < len(data):
            r.limit = len(data)
            start = r.pos
            if r.pos + _RECORD_HEAD_LEN > len(data):
                rest = len(data) - r.pos
                return (
                    f"{label}: the {rest} bytes after the last whole record, at byte "
                    f"{start}, are too few for a record's tag and length"
                )
            tag, length = r.u32(), r.u32()
            if tag == 0:
                break
            end = r.pos + (length if layout.byte_lengths else length * _WORD)
            if end > len(data):
                return (
                    f"{label}: the record at byte {start} (tag {tag:#010x}) ends at byte "
                    f"{end}, past the file's {len(data)} bytes"
                )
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
                    return f"{label}: the lines record at byte {start} ends without its empty name"
            r.pos = end
    except ValueError:
        return (
            f"{label}: a field of the record at byte {start} (tag {tag:#010x}) runs past "
            f"the record's end at byte {end}"
        )
    return _NotesWalk(cwd=cwd, names=names)


def gcno_sources_or_why(path: Path) -> "GcnoSources | str":
    """Return every source name *path* records, or why this reader cannot read it.

    Function records name the file each function lives in; line records name
    every file a block's lines come from, headers included. A recorded cwd of
    ``"."`` or ``""`` is a placeholder (clang 21 writes ``"."``, older clang
    forced to a gcc tag ``""``) and reads as ``None``, as no cwd at all does.
    """
    walk = _walk_notes(path)
    if isinstance(walk, str):
        return walk
    names = dict.fromkeys(entry.source for entry in walk.names)
    return GcnoSources(cwd=walk.cwd, names=[n for n in names if n])


def gcno_sources(path: Path) -> GcnoSources | None:
    """Return every source name *path* records, or ``None`` for a file this reader does not know.

    :func:`gcno_sources_or_why` without the reason.
    """
    got = gcno_sources_or_why(path)
    return None if isinstance(got, str) else got


def gcno_functions_or_why(path: Path) -> "list[GcnoFunction] | str":
    """Return every function *path* records, in file order, or why this reader cannot read it.

    The reason is exactly :func:`gcno_sources_or_why`'s: they share one walk.
    """
    walk = _walk_notes(path)
    if isinstance(walk, str):
        return walk
    return [entry.function for entry in walk.names if entry.function is not None]


def gcno_functions(path: Path) -> list[GcnoFunction] | None:
    """Return every function *path* records, in file order.

    ``None`` exactly where :func:`gcno_sources` is ``None``: a file this
    reader does not know or that does not walk cleanly.
    """
    got = gcno_functions_or_why(path)
    return None if isinstance(got, str) else got
