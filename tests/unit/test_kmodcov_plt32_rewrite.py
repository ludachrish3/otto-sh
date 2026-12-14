"""plt32_to_pc32.py, shipped with the library, rewrites PLT32 relocations to PC32 in a .ko.

The objects here are built with struct, no compiler: an ELF64 header, the
section table and SHT_RELA sections of 24-byte entries for x86_64; an ELF32
header and SHT_REL sections of 8-byte entries for i386. These tests prove
which bytes the script changes and which files it refuses; they do not
prove that a rewritten module loads.
"""

import importlib.util
import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from tests._fixtures.paths import CHECKOUT_ROOT

SCRIPT = CHECKOUT_ROOT / "src" / "otto" / "kmodcov" / "plt32_to_pc32.py"
VENDORED = (
    CHECKOUT_ROOT / "tests" / "project5" / "third_party" / "otto_kmodcov" / "plt32_to_pc32.py"
)

SHT_PROGBITS, SHT_RELA, SHT_REL = 1, 4, 9


def load():
    spec = importlib.util.spec_from_file_location("plt32_to_pc32", SCRIPT)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def rela(sym: int, rtype: int, addend: int, offset: int = 0x10) -> bytes:
    return struct.pack("<QQq", offset, (sym << 32) | rtype, addend)


def elf64(
    sections: list[tuple[int, bytes]],
    *,
    e_type: int = 1,
    machine: int = 62,
    word: int = 2,
    endian: int = 1,
) -> bytes:
    """An ELF64 object: header, then each section's bytes, then the section table."""
    body = b""
    offsets = []
    for _, content in sections:
        offsets.append(64 + len(body))
        body += content
    shoff = 64 + len(body)
    table = b"\0" * 64  # the null section
    for (sh_type, content), offset in zip(sections, offsets, strict=True):
        table += struct.pack("<IIQQQQIIQQ", 0, sh_type, 0, 0, offset, len(content), 0, 0, 8, 24)
    ident = b"\x7fELF" + bytes([word, endian, 1]) + b"\0" * 9
    header = ident + struct.pack(
        "<HHIQQQIHHHHHH", e_type, machine, 1, 0, 0, shoff, 0, 64, 0, 0, 64, len(sections) + 1, 0
    )
    return header + body + table


def run(*paths: Path):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, paths)],
        capture_output=True,
        text=True,
        check=False,
    )


def entries(data: bytes, offset: int, count: int) -> list[tuple[int, int, int, int]]:
    out = []
    for i in range(count):
        r_offset, info, addend = struct.unpack_from("<QQq", data, offset + 24 * i)
        out.append((r_offset, info >> 32, info & 0xFFFFFFFF, addend))
    return out


def test_plt32_becomes_pc32_and_symbol_and_addend_stay(tmp_path):
    relocs = rela(7, 4, -4) + rela(9, 4, 0x1234, offset=0x20)
    ko = tmp_path / "m.ko"
    ko.write_bytes(elf64([(SHT_PROGBITS, b"\x90" * 16), (SHT_RELA, relocs)]))
    result = run(ko)
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{ko}: rewrote 2 R_X86_64_PLT32 relocation(s)\n"
    assert entries(ko.read_bytes(), 64 + 16, 2) == [(0x10, 7, 2, -4), (0x20, 9, 2, 0x1234)]


def test_other_types_stay_and_only_the_type_fields_change(tmp_path):
    relocs = rela(1, 2, 0) + rela(2, 4, -4) + rela(3, 11, 8) + rela(4, 1, 0)
    before = elf64([(SHT_RELA, relocs)])
    ko = tmp_path / "m.ko"
    ko.write_bytes(before)
    assert run(ko).returncode == 0
    after = ko.read_bytes()
    assert len(after) == len(before)
    changed = [i for i, (a, b) in enumerate(zip(before, after, strict=True)) if a != b]
    plt32_type = 64 + 24 * 1 + 8  # the second entry's r_info, low byte
    assert changed == [plt32_type]
    assert [e[2] for e in entries(after, 64, 4)] == [2, 2, 11, 1]


def test_a_second_run_rewrites_nothing(tmp_path):
    ko = tmp_path / "m.ko"
    ko.write_bytes(elf64([(SHT_RELA, rela(1, 4, -4))]))
    assert run(ko).returncode == 0
    once = ko.read_bytes()
    result = run(ko)
    assert result.returncode == 0
    assert result.stdout == f"{ko}: rewrote 0 R_X86_64_PLT32 relocation(s)\n"
    assert ko.read_bytes() == once


def test_every_rela_section_is_rewritten(tmp_path):
    first = rela(1, 4, -4)
    second = rela(2, 4, -4) + rela(3, 4, -4)
    ko = tmp_path / "m.ko"
    ko.write_bytes(elf64([(SHT_RELA, first), (SHT_PROGBITS, b"\0" * 8), (SHT_RELA, second)]))
    result = run(ko)
    assert "rewrote 3 R_X86_64_PLT32" in result.stdout
    data = ko.read_bytes()
    assert [e[2] for e in entries(data, 64, 1)] == [2]
    assert [e[2] for e in entries(data, 64 + 24 + 8, 2)] == [2, 2]


def test_a_relocation_type_4_in_a_non_rela_section_is_left_alone(tmp_path):
    lookalike = rela(1, 4, -4)
    before = elf64([(SHT_PROGBITS, lookalike)])
    ko = tmp_path / "m.ko"
    ko.write_bytes(before)
    assert "rewrote 0" in run(ko).stdout
    assert ko.read_bytes() == before


def test_an_object_without_relocations_is_left_alone(tmp_path):
    before = elf64([])
    ko = tmp_path / "m.ko"
    ko.write_bytes(before)
    result = run(ko)
    assert result.returncode == 0
    assert "rewrote 0" in result.stdout
    assert ko.read_bytes() == before


def test_several_files_one_line_each(tmp_path):
    a, b = tmp_path / "a.ko", tmp_path / "b.ko"
    a.write_bytes(elf64([(SHT_RELA, rela(1, 4, 0))]))
    b.write_bytes(elf64([]))
    result = run(a, b)
    assert result.returncode == 0
    assert result.stdout.splitlines() == [
        f"{a}: rewrote 1 R_X86_64_PLT32 relocation(s)",
        f"{b}: rewrote 0 R_X86_64_PLT32 relocation(s)",
    ]


def rel32(sym: int, rtype: int, offset: int = 0x10) -> bytes:
    return struct.pack("<II", offset, (sym << 8) | rtype)


def elf32(sections: list[tuple[int, bytes]], *, e_type: int = 1, machine: int = 3) -> bytes:
    """An ELF32 object: header, then each section's bytes, then the section table."""
    body = b""
    offsets = []
    for _, content in sections:
        offsets.append(52 + len(body))
        body += content
    shoff = 52 + len(body)
    table = b"\0" * 40
    for (sh_type, content), offset in zip(sections, offsets, strict=True):
        table += struct.pack("<IIIIIIIIII", 0, sh_type, 0, 0, offset, len(content), 0, 0, 4, 8)
    ident = b"\x7fELF" + bytes([1, 1, 1]) + b"\0" * 9
    header = ident + struct.pack(
        "<HHIIIIIHHHHHH", e_type, machine, 1, 0, 0, shoff, 0, 52, 0, 0, 40, len(sections) + 1, 0
    )
    return header + body + table


def test_i386_plt32_becomes_pc32_and_nothing_else_changes(tmp_path):
    relocs = rel32(5, 2) + rel32(6, 4) + rel32(7, 1) + rel32(300, 4)
    before = elf32([(SHT_PROGBITS, b"\x90" * 16), (SHT_REL, relocs)])
    ko = tmp_path / "m.ko"
    ko.write_bytes(before)
    result = run(ko)
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{ko}: rewrote 2 R_386_PLT32 relocation(s)\n"
    after = ko.read_bytes()
    changed = [i for i, (a, b) in enumerate(zip(before, after, strict=True)) if a != b]
    base = 52 + 16
    assert changed == [base + 8 + 4, base + 24 + 4]  # the type byte of entries 2 and 4
    infos = [struct.unpack_from("<II", after, base + 8 * i)[1] for i in range(4)]
    assert [(i >> 8, i & 0xFF) for i in infos] == [(5, 2), (6, 2), (7, 1), (300, 2)]
    assert "rewrote 0 R_386_PLT32" in run(ko).stdout
    assert ko.read_bytes() == after


def test_i386_rela_sections_are_not_the_kernels_and_stay(tmp_path):
    before = elf32([(SHT_RELA, struct.pack("<IIi", 0, (1 << 8) | 4, 0))])
    ko = tmp_path / "m.ko"
    ko.write_bytes(before)
    assert "rewrote 0 R_386_PLT32" in run(ko).stdout
    assert ko.read_bytes() == before


def elf32_arm() -> bytes:
    return elf32([], machine=40)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"not an object at all", "not an ELF file"),
        (elf32_arm(), "ELF32 machine 40, not i386 (3)"),
        (elf32([], e_type=3), "ELF type 3, not a relocatable object (ET_REL)"),
        (elf64([], e_type=2), "ELF type 2, not a relocatable object (ET_REL)"),
        (elf64([], machine=183), "ELF64 machine 183, not x86_64 (62)"),
        (elf64([], endian=2), "big-endian ELF, not little-endian x86"),
        (elf64([], word=3), "unknown ELF class"),
        (elf32([(SHT_REL, rel32(1, 4))])[:-10], "truncated section table"),
        (elf32([])[:30], "truncated ELF header"),
        (elf64([(SHT_RELA, rela(1, 4, 0))])[:-10], "truncated section table"),
        (elf64([])[:40], "truncated ELF header"),
    ],
)
def test_refusals_exit_2_and_leave_the_file_alone(tmp_path, content, message):
    ko = tmp_path / "m.ko"
    ko.write_bytes(content)
    result = run(ko)
    assert result.returncode == 2
    assert result.stderr == f"{ko}: {message}\n"
    assert ko.read_bytes() == content


def test_extended_section_numbering_is_refused(tmp_path):
    data = bytearray(elf64([(SHT_RELA, rela(1, 4, 0))]))
    struct.pack_into("<H", data, 0x3C, 0)  # e_shnum 0 with a section table: count in section 0
    ko = tmp_path / "m.ko"
    ko.write_bytes(bytes(data))
    result = run(ko)
    assert result.returncode == 2
    assert "extended section numbering" in result.stderr
    data = bytearray(elf64([]))
    struct.pack_into("<H", data, 0x3E, 0xFFFF)  # e_shstrndx SHN_XINDEX
    ko.write_bytes(bytes(data))
    assert run(ko).returncode == 2


def test_a_bad_section_header_size_is_refused(tmp_path):
    data = bytearray(elf64([(SHT_RELA, rela(1, 4, 0))]))
    struct.pack_into("<H", data, 0x3A, 40)
    ko = tmp_path / "m.ko"
    ko.write_bytes(bytes(data))
    result = run(ko)
    assert result.returncode == 2
    assert result.stderr == f"{ko}: section header size 40, not 64\n"


def test_a_relocation_section_past_the_end_is_refused(tmp_path):
    data = bytearray(elf64([(SHT_RELA, rela(1, 4, 0))]))
    struct.pack_into("<Q", data, 64 + 24 + 64 + 0x20, 4800)  # section 1's sh_size
    ko = tmp_path / "m.ko"
    ko.write_bytes(bytes(data))
    result = run(ko)
    assert result.returncode == 2
    assert result.stderr == f"{ko}: truncated relocation section 1\n"
    assert ko.read_bytes() == bytes(data)


def test_a_missing_file_is_named_without_a_traceback(tmp_path):
    ko = tmp_path / "absent.ko"
    result = run(ko)
    assert result.returncode == 2
    assert result.stderr == f"{ko}: No such file or directory\n"


def test_the_rewrite_patches_in_place_keeping_inode_and_mode(tmp_path):
    ko = tmp_path / "m.ko"
    ko.write_bytes(elf64([(SHT_RELA, rela(1, 4, 0))]))
    ko.chmod(0o640)
    inode = ko.stat().st_ino
    assert run(ko).returncode == 0
    assert ko.stat().st_ino == inode
    assert ko.stat().st_mode & 0o7777 == 0o640
    assert sorted(p.name for p in tmp_path.iterdir()) == ["m.ko"]


def test_a_symlinked_module_stays_a_link_and_its_target_is_rewritten(tmp_path):
    target = tmp_path / "real.ko"
    target.write_bytes(elf64([(SHT_RELA, rela(1, 4, 0))]))
    link = tmp_path / "link.ko"
    link.symlink_to(target)
    assert run(link).returncode == 0
    assert link.is_symlink()
    assert [e[2] for e in entries(target.read_bytes(), 64, 1)] == [2]


def test_a_hard_linked_module_shows_the_rewrite_under_both_names(tmp_path):
    first = tmp_path / "a.ko"
    first.write_bytes(elf64([(SHT_RELA, rela(1, 4, 0))]))
    second = tmp_path / "b.ko"
    os.link(first, second)
    assert run(first).returncode == 0
    assert [e[2] for e in entries(second.read_bytes(), 64, 1)] == [2]
    assert first.stat().st_ino == second.stat().st_ino


def test_a_read_only_module_with_nothing_to_rewrite_succeeds_untouched(tmp_path):
    ko = tmp_path / "m.ko"
    ko.write_bytes(elf64([(SHT_RELA, rela(1, 2, 0))]))
    os.utime(ko, (1_000_000, 1_000_000))
    ko.chmod(0o444)
    result = run(ko)
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{ko}: rewrote 0 R_X86_64_PLT32 relocation(s)\n"
    assert ko.stat().st_mtime == 1_000_000


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes a read-only file")
def test_a_read_only_module_that_needs_rewriting_is_refused_unchanged(tmp_path):
    before = elf64([(SHT_RELA, rela(1, 4, 0))])
    ko = tmp_path / "m.ko"
    ko.write_bytes(before)
    ko.chmod(0o444)
    result = run(ko)
    assert result.returncode == 2
    assert result.stderr == f"{ko}: Permission denied\n"
    assert ko.read_bytes() == before


def test_no_arguments_is_a_usage_error():
    result = run()
    assert result.returncode == 2
    assert "usage: plt32_to_pc32.py <file.ko>" in result.stderr


def test_main_in_process(tmp_path, capsys):
    """The same entry point, in process, so its lines count toward coverage."""
    module = load()
    ko = tmp_path / "m.ko"
    ko.write_bytes(elf64([(SHT_RELA, rela(5, 4, -4))]))
    assert module.main([str(ko)]) == 0
    assert capsys.readouterr().out == f"{ko}: rewrote 1 R_X86_64_PLT32 relocation(s)\n"
    bad = tmp_path / "bad.ko"
    bad.write_bytes(elf32_arm())
    assert module.main([str(bad)]) == 2
    assert module.main([]) == 2


def test_the_script_runs_on_python_3_6_syntax():
    """Build hosts can be old: no syntax or stdlib newer than 3.6 (the annotation is a string)."""
    import ast

    tree = ast.parse(SCRIPT.read_text(), feature_version=(3, 6))
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert imported == {"struct", "sys", "pathlib"}


def test_the_vendored_copy_is_byte_identical():
    assert VENDORED.read_bytes() == SCRIPT.read_bytes()


def _point_section_1_at(content: bytes, offset: int, size: int) -> bytes:
    """``content`` with section 1's file offset and size replaced."""
    shoff = struct.unpack_from("<Q", content, 0x28)[0]
    out = bytearray(content)
    struct.pack_into("<QQ", out, shoff + 64 + 0x18, offset, size)
    return bytes(out)


def test_a_relocation_section_over_the_elf_header_is_refused(tmp_path):
    # Entry 0 of a section at offset 0 has its type word at byte 8; a 4 there
    # would be rewritten inside the ELF header.
    content = bytearray(_point_section_1_at(elf64([(SHT_RELA, rela(1, 4, -4))]), 0, 24))
    struct.pack_into("<I", content, 8, 4)
    ko = tmp_path / "over_header.ko"
    ko.write_bytes(bytes(content))
    result = run(ko)
    assert result.returncode == 2
    assert result.stderr == f"{ko}: relocation section 1 overlaps the ELF header\n"
    assert ko.read_bytes() == bytes(content)


def test_a_relocation_section_over_the_section_table_is_refused(tmp_path):
    content = elf64([(SHT_RELA, rela(1, 4, -4))])
    shoff = struct.unpack_from("<Q", content, 0x28)[0]
    content = _point_section_1_at(content, shoff, 24)
    ko = tmp_path / "over_table.ko"
    ko.write_bytes(content)
    result = run(ko)
    assert result.returncode == 2
    assert result.stderr == f"{ko}: relocation section 1 overlaps the section table\n"
    assert ko.read_bytes() == content
