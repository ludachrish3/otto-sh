#!/usr/bin/env python3
"""Rewrite PLT32 relocations to PC32 in built x86 kernel modules, in place.

    python3 plt32_to_pc32.py <file.ko> [<file.ko>...]

clang, and the GNU assembler from binutils 2.31 on, emit R_X86_64_PLT32
(type 4) for calls to external symbols in an x86_64 object; clang's coverage
instrumentation emits R_386_PLT32 (also type 4) for its runtime calls in an
i386 one. An older kernel refuses a module carrying either ("Unknown rela
relocation: 4" on x86_64 before 4.16, "Unknown relocation: 4" on i386). A
module has no procedure linkage table, so each PLT32 relocation addresses
exactly what the PC32 one (type 2) does, and later kernels' module loaders
compute the two alike. Changing the type field gives the older kernel a
module it computes the same addresses for. Only the type of each such entry
in an SHT_RELA (x86_64) or SHT_REL (i386) section changes; every other byte
of the file stays as it was, and a second run rewrites nothing. The file is
validated whole from one read before anything is written, then patched in
place field by field: links, owner, mode and labels stay, and an interrupted
run leaves a valid module that a second run finishes. Harmless on
a kernel that accepts PLT32.

Exit 0 after rewriting every file; exit 2, naming the file, on anything that
is not a little-endian x86_64 or i386 relocatable ELF object. Standard
library only, and runs on Python 3.6 and newer: build hosts can be old.
"""

import struct
import sys
from pathlib import Path

PC32 = 2
PLT32 = 4
SHT_RELA = 4
SHT_REL = 9
ET_REL = 1
EM_386 = 3
EM_X86_64 = 62
SHN_XINDEX = 0xFFFF


class NotAModuleError(Exception):
    """The file is not an object this tool may rewrite."""


class _Layout:
    """Where an ELF class keeps the fields the rewrite reads."""

    def __init__(
        self,
        header: int,
        table: str,
        table_at: int,
        section: int,
        span: str,
        span_at: int,
        reloc_type: int,
        entry: int,
        info_at: int,
        name: str,
    ) -> None:
        self.header = header  # ELF header size
        self.table = table  # struct format of e_shoff
        self.table_at = table_at  # offset of e_shentsize, e_shnum
        self.section = section  # section header size
        self.span = span  # struct format of sh_offset, sh_size
        self.span_at = span_at  # their offset in a section header
        self.reloc_type = reloc_type  # the one section type the kernel applies
        self.entry = entry  # relocation entry size
        self.info_at = info_at  # offset of r_info in an entry
        self.name = name  # what the line printed names


_X86_64 = _Layout(64, "<Q", 0x3A, 64, "<QQ", 0x18, SHT_RELA, 24, 8, "R_X86_64_PLT32")
_I386 = _Layout(52, "<I", 0x2E, 40, "<II", 0x10, SHT_REL, 8, 4, "R_386_PLT32")


def _layout(data: bytearray) -> _Layout:
    """Return the layout of a little-endian x86_64 or i386 ET_REL object, or refuse it."""
    if data[:4] != b"\x7fELF":
        raise NotAModuleError("not an ELF file")
    word = data[4:5]
    if word == b"\x02":
        layout, machine = _X86_64, EM_X86_64
    elif word == b"\x01":
        layout, machine = _I386, EM_386
    else:
        raise NotAModuleError("unknown ELF class")
    if len(data) < layout.header:
        raise NotAModuleError("truncated ELF header")
    if data[5:6] != b"\x01":
        raise NotAModuleError("big-endian ELF, not little-endian x86")
    e_type, e_machine = struct.unpack_from("<HH", data, 16)
    if e_machine != machine:
        bits = "ELF64" if layout is _X86_64 else "ELF32"
        expected = "x86_64" if layout is _X86_64 else "i386"
        raise NotAModuleError(f"{bits} machine {e_machine}, not {expected} ({machine})")
    if e_type != ET_REL:
        raise NotAModuleError(f"ELF type {e_type}, not a relocatable object (ET_REL)")
    return layout


def _rewrite(data: bytearray) -> "tuple[list[tuple[int, int]], str]":
    """Rewrite every PLT32 relocation in ``data`` to PC32.

    Return each changed field as (offset, width), and the type's name.
    """
    layout = _layout(data)
    shoff = struct.unpack_from(layout.table, data, 0x20 if layout is _I386 else 0x28)[0]
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", data, layout.table_at)
    if (shnum == 0 and shoff != 0) or shstrndx == SHN_XINDEX:
        raise NotAModuleError(
            "extended section numbering (more than 65279 sections) is not supported"
        )
    if shnum and shentsize != layout.section:
        raise NotAModuleError(f"section header size {shentsize}, not {layout.section}")
    if shoff + shnum * layout.section > len(data):
        raise NotAModuleError("truncated section table")
    changed = []
    for index in range(shnum):
        header = shoff + index * layout.section
        if struct.unpack_from("<I", data, header + 4)[0] != layout.reloc_type:
            continue
        offset, size = struct.unpack_from(layout.span, data, header + layout.span_at)
        if offset + size > len(data) or size % layout.entry:
            raise NotAModuleError(f"truncated relocation section {index}")
        # A relocation section lies between the header and the tables that
        # describe it; one laid over either would have this rewrite change them.
        if size and offset < layout.header:
            raise NotAModuleError(f"relocation section {index} overlaps the ELF header")
        if size and offset < shoff + shnum * layout.section and shoff < offset + size:
            raise NotAModuleError(f"relocation section {index} overlaps the section table")
        for entry in range(offset, offset + size, layout.entry):
            info = entry + layout.info_at
            if layout is _X86_64:
                if struct.unpack_from("<I", data, info)[0] == PLT32:  # ELF64_R_TYPE: low 32 bits
                    struct.pack_into("<I", data, info, PC32)
                    changed.append((info, 4))
            elif data[info] == PLT32:  # ELF32_R_TYPE: low 8 bits
                data[info] = PC32
                changed.append((info, 1))
    return changed, layout.name


def _patch(path: Path, data: bytearray, changed: "list[tuple[int, int]]") -> None:
    """Write each changed field of ``data`` into ``path`` at its offset, in place."""
    with path.open("r+b") as f:
        for offset, width in changed:
            f.seek(offset)
            f.write(bytes(data[offset : offset + width]))


def main(argv: "list[str] | None" = None) -> int:
    """Rewrite each file named in ``argv`` in place; 0 on success, 2 on a usage or format error."""
    paths = sys.argv[1:] if argv is None else argv
    if not paths:
        sys.stderr.write("usage: plt32_to_pc32.py <file.ko> [<file.ko>...]\n")
        return 2
    for name in paths:
        path = Path(name)
        try:
            data = bytearray(path.read_bytes())
            changed, kind = _rewrite(data)
            if changed:
                _patch(path, data, changed)
        except NotAModuleError as e:
            sys.stderr.write(f"{name}: {e}\n")
            return 2
        except OSError as e:
            sys.stderr.write(f"{name}: {e.strerror or e}\n")
            return 2
        sys.stdout.write(f"{name}: rewrote {len(changed)} {kind} relocation(s)\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
