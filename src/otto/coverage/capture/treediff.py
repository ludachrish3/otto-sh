"""Split one tree-wide ``git diff -M -w -U0`` stream into per-file diffs.

One subprocess answers the whole anchor chain for a capture (spec §9):
rename detection (``-M``), whitespace immunity (``-w``), and per-file
hunks arrive in a single pass instead of one ``git diff`` per file.
Keys are OLD paths — the coordinates a capture is anchored in.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass, field

from ..passthrough import decode, encode
from .remap import Hunk, parse_u0_hunks

_DEV_NULL = "/dev/null"


@dataclass(frozen=True)
class FileDiff:
    """One file's slice of a tree diff, in capture (old-path) terms."""

    old_path: str
    new_path: str | None  # None = deleted since base
    hunks: list[Hunk] = field(default_factory=list)


_C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}
"""The one-letter escapes of git's path quoting (``quote_c_style``), by the byte each stands for."""
_OCTAL_BYTE = re.compile(rb"[0-3][0-7][0-7]")
"""git's octal escape of one byte: exactly three digits, at most 377."""


def unquote(path: str) -> str:
    r"""Undo C-style path quoting from a diff header, reading its bytes as passthrough does.

    git quotes a path holding a special or non-ASCII byte, spelling each
    such byte as a three-digit octal escape (``"caf\303\251.c"``). The
    escapes are turned back into those bytes, so a UTF-8 name reads as
    written and any other byte passes through (``otto.coverage.passthrough``).

    >>> from otto.coverage.capture.treediff import unquote
    >>> unquote('"caf\\303\\251.c"')
    'café.c'
    >>> unquote('"a\\39"')  # no three-digit escape: the backslash stays a byte
    'a\\39'
    """
    if not (len(path) >= 2 and path.startswith('"') and path.endswith('"')):  # noqa: PLR2004
        return path
    body = encode(path[1:-1])
    out = bytearray()
    i = 0
    while i < len(body):
        byte = body[i]
        if byte != ord("\\") or i + 1 == len(body):
            out.append(byte)
            i += 1
            continue
        escape = chr(body[i + 1])
        if _OCTAL_BYTE.fullmatch(body[i + 1 : i + 4]):
            out.append(int(body[i + 1 : i + 4], 8))
            i += 4
        elif escape in "01234567":  # not git's three-digit form: keep the backslash
            out.append(byte)
            i += 1
        else:
            out.append(_C_ESCAPES.get(escape, body[i + 1]))
            i += 2
    return decode(bytes(out))


def strip_side(path: str, prefix: str) -> str | None:
    """Strip a diff side's ``a/``/``b/`` prefix, or ``None`` for ``/dev/null``."""
    path = unquote(path)
    if path == _DEV_NULL:
        return None
    if path.startswith(prefix):
        return path[len(prefix) :]
    return path


@dataclass(frozen=True)
class SectionHeader:
    """The paths one ``diff --git`` section names before its first ``@@``."""

    old: str | None
    """From ``rename from`` or ``--- a/``; ``None`` for a creation (the old-side path)."""

    new: str | None
    """From ``rename to`` or ``+++ b/``; ``None`` for a deletion (the new-side path)."""

    has_hunks: bool
    """Whether a ``+++`` marker was seen — a clean rename has none, and no hunk block."""


def iter_diff_sections(diff_text: str) -> Iterator[list[str]]:
    """Yield each ``diff --git`` section of a multi-file diff as its lines.

    Text before the first header is not a section and is dropped.
    """
    section: list[str] = []
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            if section:
                yield section
            section = [line]
        elif section:
            section.append(line)
    if section:
        yield section


def read_section_header(section: list[str]) -> SectionHeader:
    """Read a section's old and new paths from the headers before its first ``@@``.

    ``---``/``+++`` lines carry rename targets and ``/dev/null`` markers;
    clean renames have no hunk block, so their paths come from
    ``rename from``/``rename to`` instead. Every parser of a multi-file diff
    reads its sections through this, whatever it then keeps.
    """
    old: str | None = None
    new: str | None = None
    has_hunks = False
    for line in section:
        if line.startswith("@@ "):
            break
        if line.startswith("rename from "):
            old = unquote(line[len("rename from ") :])
        elif line.startswith("rename to "):
            new = unquote(line[len("rename to ") :])
        elif line.startswith("--- "):
            old = strip_side(line[4:], "a/")
        elif line.startswith("+++ "):
            new = strip_side(line[4:], "b/")
            has_hunks = True
    return SectionHeader(old=old, new=new, has_hunks=has_hunks)


def parse_multifile_u0(diff_text: str) -> dict[str, FileDiff]:
    """Parse a multi-file ``-U0`` diff into ``{old_path: FileDiff}``.

    Sections are delimited by ``diff --git`` headers. Old/new paths come
    from ``---``/``+++`` lines when present (they carry rename targets and
    ``/dev/null`` markers); clean renames have no hunk block, so their
    paths come from ``rename from``/``rename to`` lines instead. Pure
    additions (old side ``/dev/null``) are dropped — no capture is
    anchored in a file that did not exist at base.
    """
    out: dict[str, FileDiff] = {}
    for section in iter_diff_sections(diff_text):
        header = read_section_header(section)
        if header.old is None:
            continue  # pure addition (old side /dev/null) or unparsable
        hunks = parse_u0_hunks("\n".join(section)) if header.has_hunks or header.new is None else []
        out[header.old] = FileDiff(old_path=header.old, new_path=header.new, hunks=hunks)
    return out
