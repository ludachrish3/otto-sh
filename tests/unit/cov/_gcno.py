"""Synthetic ``.gcno`` writers for the notes-file reader tests."""

import struct


def words_str(s: str, order: str = "<") -> bytes:
    """Encode a string the clang / gcc<12 way: a word count, then NUL-padded words.

    The count is a word in the file's byte *order*; the bytes are as written in either.
    A lone surrogate in *s* writes the byte it stands for (``surrogateescape``).
    """
    raw = s.encode("utf-8", "surrogateescape") + b"\0"
    raw += b"\0" * (-len(raw) % 4)
    return struct.pack(f"{order}I", len(raw) // 4) + raw


def bytes_str(s: str, order: str = "<") -> bytes:
    """Encode a string the gcc>=12 way: a byte count, then the NUL-terminated bytes."""
    raw = s.encode("utf-8", "surrogateescape") + b"\0"
    return struct.pack(f"{order}I", len(raw)) + raw


CLANG_STAMP = 0xABCD
"""The build stamp the synthetic clang notes carry, and so every function's cfg checksum."""


def clang_function(name: str, source: str, line: int, ident: int = 0) -> bytes:
    """Build one clang notes function record, tag and length included.

    As clang does, the cfg checksum is the file's build stamp.
    """
    body = struct.pack("<III", ident, 2, CLANG_STAMP) + words_str(name) + words_str(source)
    body += struct.pack("<I", line)
    return struct.pack("<II", 0x01000000, len(body) // 4) + body


def clang_functions_gcno(functions: list[tuple[str, str, int]]) -> bytes:
    """Build a clang notes file of *functions*, each ``(name, source, start line)``."""
    records = b"".join(
        clang_function(name, source, line, ident)
        for ident, (name, source, line) in enumerate(functions)
    )
    return b"oncg*804" + struct.pack("<I", CLANG_STAMP) + records


def clang_gcno(func_file: str, line_files: list[str]) -> bytes:
    """Build a clang notes file: one function in *func_file*, lines from *line_files*.

    As clang does, the first function is ident 0 and its cfg checksum is the build stamp.
    """
    fn = (
        struct.pack("<III", 0, 2, 0xABCD)
        + words_str("f")
        + words_str(func_file)
        + struct.pack("<I", 2)
    )
    lines = struct.pack("<I", 0)
    for name in line_files:
        lines += struct.pack("<I", 0) + words_str(name) + struct.pack("<I", 7)
    lines += struct.pack("<I", 0) + struct.pack("<I", 0)  # lineno 0 + empty string ends
    return (
        b"oncg"
        b"*804"
        + struct.pack("<I", 0xABCD)
        + struct.pack("<II", 0x01000000, len(fn) // 4)
        + fn
        + struct.pack("<II", 0x01450000, len(lines) // 4)
        + lines
    )


def gcc13_gcno(cwd: str, names: list[str], *, big_endian: bool = False) -> bytes:
    """Build a gcc 13 notes file: *names*[0] in a function record, the rest in a lines record.

    *big_endian* writes it as a big-endian target's gcc does: magic and version
    as written, every word most significant byte first.
    """
    o = ">" if big_endian else "<"
    fn = (
        struct.pack(f"{o}III", 1, 2, 3)
        + bytes_str("main", o)
        + struct.pack(f"{o}I", 0)
        + bytes_str(names[0], o)
        + struct.pack(f"{o}IIII", 1, 1, 2, 1)
    )
    out = (
        (b"gcnoB33*" if big_endian else b"oncg*33B")
        + struct.pack(f"{o}II", 0xABCD, 0)
        + bytes_str(cwd, o)
        + struct.pack(f"{o}I", 1)
        + struct.pack(f"{o}II", 0x01000000, len(fn))
        + fn
    )
    if names[1:]:
        lines = struct.pack(f"{o}I", 0)
        for name in names[1:]:
            lines += struct.pack(f"{o}I", 0) + bytes_str(name, o) + struct.pack(f"{o}I", 7)
        # lineno 0 + empty string ends
        lines += struct.pack(f"{o}I", 0) + struct.pack(f"{o}I", 0)
        out += struct.pack(f"{o}II", 0x01450000, len(lines)) + lines
    return out


TAG_FUNCTION = 0x01000000
TAG_ARCS_COUNTER = 0x01A10000


def gcc9_notes(
    cwd: str,
    *,
    version: bytes = b"*11B",
    stamp: int = 0xABCD,
    support: int = 1,
    funcs: list[tuple[int, int, int]] | None = None,
    filename: str = "a.c",
    big_endian: bool = False,
) -> bytes:
    """Build gcc 9-11 layout notes: a cwd string and support word, then one record per function.

    *version* is the on-disk little-endian, reversed tag: ``*11B`` is ``B11*``.
    *big_endian* writes the magic and that tag as written, and every word
    most significant byte first.
    """
    o = ">" if big_endian else "<"
    magic = b"gcno" + version[::-1] if big_endian else b"oncg" + version
    out = magic + struct.pack(f"{o}I", stamp) + words_str(cwd, o) + struct.pack(f"{o}I", support)
    for ident, lineno, cfg in [(1, 2, 3)] if funcs is None else funcs:
        fn = (
            struct.pack(f"{o}III", ident, lineno, cfg)
            + words_str("f", o)
            + struct.pack(f"{o}I", 0)
            + words_str(filename, o)
            + struct.pack(f"{o}IIII", 1, 1, 2, 1)
        )
        out += struct.pack(f"{o}II", TAG_FUNCTION, len(fn) // 4) + fn
    return out


def gcc9_data(
    *, version: bytes = b"*11B", stamp: int = 0xABCD, funcs: list[tuple[int, int, int]]
) -> bytes:
    """Build gcc 9-11 layout data: per function its checksums and one arc counter, then a 0 word."""
    out = b"adcg" + version + struct.pack("<I", stamp)
    for ident, lineno, cfg in funcs:
        out += struct.pack("<IIIII", TAG_FUNCTION, 3, ident, lineno, cfg)
        out += struct.pack("<II", TAG_ARCS_COUNTER, 2) + struct.pack("<Q", 1)
    return out + struct.pack("<I", 0)


STAMP_VERSION = "B24*"
"""The gcov version the stamp-guard fixtures write (gcc 12.4)."""


def stamp_notes(stamp: int, version: str = STAMP_VERSION, *, big_endian: bool = False) -> bytes:
    """A notes file's 12-byte header (magic, version, stamp) in the given byte order."""
    if big_endian:
        return b"gcno" + version.encode() + struct.pack(">I", stamp)
    return b"oncg" + version.encode()[::-1] + struct.pack("<I", stamp)


def stamp_image(
    *stamps: int, version: str = STAMP_VERSION, bits: int = 32, big_endian: bool = False
) -> bytes:
    """An ELF image holding one ``gcov_info`` head (version, next pointer, stamp) per stamp.

    It opens with the ELF identification its class and byte order are read
    from; every word after it is in that byte order.
    """
    ident = b"\x7fELF" + bytes([1 if bits == 32 else 2, 2 if big_endian else 1]) + bytes(58)
    word = version.encode() if big_endian else version.encode()[::-1]
    gap = bytes(4 if bits == 32 else 12)  # the next pointer, and 64-bit alignment padding
    fmt = ">I" if big_endian else "<I"
    return ident + b"".join(b"\xaa" * 8 + word + gap + struct.pack(fmt, s) for s in stamps)
