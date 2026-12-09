r"""Text from bytes that may not be UTF-8: source files, their past revisions, git's output.

A source file, or any revision of it, can hold bytes in any encoding:
Windows-1252 quotes, Latin-1, Shift-JIS, stray binary. otto guesses no
encoding. Every byte that is not UTF-8 passes through as a lone surrogate
(``surrogateescape``), so text that otto reads splits into the same lines,
matches the same ASCII markers, and turns back into the exact bytes it came
from. Only where text leaves otto for something that must be valid UTF-8 (the
report page) does :func:`for_display` show each such byte as ``\xNN``.
"""

from pathlib import Path
from typing import TextIO

_CODEC = "utf-8"
_ERRORS = "surrogateescape"


def decode(data: bytes | bytearray) -> str:
    r"""Return *data* as text, every byte that is not UTF-8 kept as a lone surrogate.

    >>> from otto.coverage.passthrough import decode
    >>> decode(b"caf\xe9").encode("utf-8", "surrogateescape")
    b'caf\xe9'
    """
    return data.decode(_CODEC, _ERRORS)


def encode(text: str) -> bytes:
    """Return the bytes :func:`decode` read *text* from."""
    return text.encode(_CODEC, _ERRORS)


def read_source_text(path: Path) -> str:
    """Return the text of source file *path*, whatever its encoding and the locale's.

    Raises:
        OSError: *path* cannot be read.
    """
    return decode(path.read_bytes())


def open_text(path: Path) -> TextIO:
    """Open *path* for reading as text the way :func:`decode` reads bytes."""
    return path.open(encoding=_CODEC, errors=_ERRORS)


def write_text(path: Path, text: str) -> None:
    """Write *text* to *path* as the bytes it was read from."""
    path.write_bytes(encode(text))


def for_display(text: str) -> str:
    r"""Return *text* with each byte that is not UTF-8 shown as a visible ``\xNN`` escape.

    >>> from otto.coverage.passthrough import decode, for_display
    >>> for_display(decode(b"\x93hi\x94"))
    '\\x93hi\\x94'
    """
    return encode(text).decode(_CODEC, "backslashreplace")
