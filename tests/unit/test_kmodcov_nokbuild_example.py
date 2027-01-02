"""The worked no-kbuild example (docs/examples/kmodcov-clang-nokbuild/build.sh) keeps the contract.

The script runs here with stand-in compiler, linker and nm commands that
record each command line and write the files it names, so what is checked is
what the script runs. Whether what it builds loads and counts is proven on
booted guests, not here.
"""

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e.cov import _kmodcov_override as override

# It runs a shell script and stand-ins for the compiler; none of otto runs.
pytestmark = pytest.mark.interpreter_agnostic

SCRIPT = CHECKOUT_ROOT / "docs" / "examples" / "kmodcov-clang-nokbuild" / "build.sh"

# One stand-in for clang, ld, nm and readelf. Each call appends its argv to $STUB_LOG.
# clang: writes -o (the library's kmodcov.o carries the version tag unless
# STUB_NO_TAG is set, followed by $STUB_PAD bytes of padding, then an export
# record after a \x01 marker: the license, GPL unless $STUB_LICENSE, and an
# empty namespace) and a .gcno beside it for coverage builds.
# ld: writes -o as the concatenation of its inputs.
# nm: `nm -u` prints $STUB_UNDEFINED for a consumer and $STUB_LIBRARY_WEAK
# as weak references for the library; plain nm prints the library's export
# (a second, llvm_gcda_start_file from kmodcov_clang.o, when
# $STUB_SECOND_EXPORT is set), for an object with an export record its label
# and the exported function, and as undefined $STUB_LIBRARY_UNDEFINED for the
# library's objects and $STUB_UNDEFINED for the consumer's.
# readelf -S: an .export_symbol section at the record of an object that has
# one, and the library objects' per-symbol ___ksymtab sections (kmodcov.o's
# GPL); for a module, a ___ksymtab section when $STUB_SPLIT_KSYMTAB is set.
# readelf -s: each library object's __ksymtab_<name> symbol in that section,
# and the section symbol of its __ksymtab_strings.
# What a descriptor gives a module is carried in the stand-in's output as
# tagged bytes, so the script's read-back really reads it: clang writes each
# CRC a descriptor defines (SYMBOL_CRC, or a __crc_ object) as <CRC:name>
# and 4 little-endian bytes, and its version tables as they are laid out
# (<VERSIONS:n> and n 64-byte entries, <EXTCRCS:n>, <EXTNAMES:n>); ld adds a
# <DEFSYM:name=value> for each --defsym. readelf -S of a module shows those
# as sections, readelf -s the __crc_ symbols (a --defsym one absolute).
# $STUB_CRC_OVERRIDE ("sym=0x..." or "sym=none", space separated) changes
# what a module is said to hold for an export's CRC, $STUB_VERSION_OVERRIDE
# a version entry, $STUB_EXT_VERSION_OVERRIDE an extended entry alone ("none"
# leaves it out). A library's __kcrctab and __kcrctab_gpl hold 4 bytes per
# export of their license, of the width the tree's export macros store, which
# clang notes in kmodcov.o ($STUB_KCRCTAB: "renamed" names them away, "half"
# and "double" change __kcrctab_gpl's size); $STUB_EXT_DAMAGE ("extra-name",
# "duplicate", "ragged") damages the extended tables; a descriptor's CRC label sits in its
# license's table unless $STUB_CRC_SECTION_OVERRIDE ("sym=<index>") moves it.
# $STUB_NM_EXTRA (JSON, file name -> nm lines) adds lines to nm of that
# object, or to nm -u of that module. objcopy only logs.
STUB = """\
import json, os, re, struct, sys
from pathlib import Path
tool, args = Path(sys.argv[0]).name, sys.argv[1:]
def overrides(var):
    return dict(item.split("=") for item in os.environ.get(var, "").split())
with open(os.environ["STUB_LOG"], "a") as log:
    log.write(json.dumps([tool, *args]) + "\\n")
if tool.startswith("clang-"):
    tool = "clang"  # a versioned compiler name
if tool == "clang":
    if args == ["-print-resource-dir"]:
        print("/resource")
        sys.exit(0)
    out = Path(args[args.index("-o") + 1])
    tag = args[-1].endswith("/kmodcov.c") and not os.environ.get("STUB_NO_TAG")
    pad = b"x" * int(os.environ.get("STUB_PAD", "0"))
    license = os.environ.get("STUB_LICENSE", "GPL").encode()
    record = b"\\x01" + license + b"\\0\\0" if args[-1].endswith("/kmodcov.c") else b""
    out.write_bytes((b"\\0version=0.23.0+kmodcov2\\0" if tag else b"obj") + pad + record)
    # The width of a CRC table entry, as the tree's export macros store one.
    included = [Path(a) for a in args if a.endswith(("/autoconf.h", "/kconfig.h"))]
    kdir = included[0].parents[2] if included else None
    settings = ""
    for path in ((kdir / ".config", included[0]) if kdir else ()):
        if path.exists():
            settings += re.sub(r"#define (CONFIG_\\w+) 1", r"\\1=y", path.read_text())
    if tag and "CONFIG_MODVERSIONS=y" in settings:
        h = kdir / "include" / "linux"
        heads = ("export.h", "export-internal.h")
        text = {n: (h / n).read_text() for n in heads if (h / n).exists()}
        four = ".long __crc_" in text.get("export.h", "")
        four = four or "SYMBOL_CRC" in text.get("export-internal.h", "")
        four = four or "CONFIG_MODULE_REL_CRCS=y" in settings
        width = 4 if four or "-m32" in args else 8
        with open(out, "ab") as f:
            f.write(b"<KCRCW:%d>" % width)
    if args[-1].endswith(".mod.c"):
        source = Path(args[-1]).read_text()
        extra = b""
        crcs = re.findall(r'SYMBOL_CRC\\((\\w+), (0x[0-9a-f]+), "(\\w*)"', source)
        crcs += [
            (n, c, "rodata")
            for n, c in re.findall(r"__crc_(\\w+):\\\\n\\.long (0x[0-9a-f]+)", source)
        ]
        crc_override = overrides("STUB_CRC_OVERRIDE")
        for name, crc, sec in crcs:
            crc = crc_override.get(name, crc)
            if crc != "none":
                tag = b"<CRC:" + name.encode() + b"@" + sec.encode() + b">"
                extra += tag + struct.pack("<I", int(crc, 16))
        word = 4 if "-m32" in args else 8
        version_override = overrides("STUB_VERSION_OVERRIDE")
        start = source.find('section("__versions")')
        if start >= 0:
            body = source[start : source.index("};", start)]
            entries = re.findall(r'\\{ (0x[0-9a-f]+), "([^"]+)" \\}', body)
            extra += b"<VERSIONS:%d>" % len(entries)
            for crc, name in entries:
                crc = int(version_override.get(name, crc), 16)
                extra += struct.pack("<Q" if word == 8 else "<I", crc)
                extra += name.encode().ljust(64 - word, b"\\0")
        if 'section("__version_ext_crcs")' in source:
            ext = re.findall(r"^\\t(0x[0-9a-f]+),$", source, re.M)
            names = re.findall(r'^\\t"(\\w+)\\\\0"$', source, re.M)
            ext_override = overrides("STUB_EXT_VERSION_OVERRIDE")
            kept = [
                (ext_override.get(n, version_override.get(n, c)), n) for c, n in zip(ext, names)
            ]
            kept = [(c, n) for c, n in kept if c != "none"]
            ext, names = [c for c, _ in kept], [n for _, n in kept]
            damage = os.environ.get("STUB_EXT_DAMAGE", "")
            if damage == "extra-name":
                names.append("one_more")
            if damage == "duplicate":
                names[-1] = names[0]
            crcs = b"".join(struct.pack("<I", int(c, 16)) for c in ext)
            if damage == "ragged":
                crcs += b"\\0\\0"
            extra += b"<EXTCRCS:%d>" % len(crcs) + crcs
            # As C compiles the literal: each name with its NUL, then its own NUL.
            blob = b"".join(n.encode() + b"\\0" for n in names) + b"\\0"
            if damage == "two-extra-nuls":
                blob += b"\\0"
            if damage == "short":
                blob = names[0].encode() + b"\\0"
            extra += b"<EXTNAMES:%d>" % len(blob) + blob
        if extra:
            with open(out, "ab") as f:
                f.write(extra)
    if "-ftest-coverage" in args:
        out.with_suffix(".gcno").write_bytes(b"gcno")
elif tool == "ld":
    out = Path(args[args.index("-o") + 1])
    out.write_bytes(b"".join(Path(i).read_bytes() for i in args[args.index("-o") + 2:]))
    defsyms = [args[i + 1] for i, a in enumerate(args) if a == "--defsym"]
    if defsyms:
        with open(out, "ab") as f:
            f.write(b"".join(b"<DEFSYM:" + d.encode() + b">" for d in defsyms))
elif tool == "nm":
    if os.environ.get("STUB_NM_U_FAILS") and args[0] == "-u":
        sys.exit(1)
    extra_lines = json.loads(os.environ.get("STUB_NM_EXTRA", "{}"))
    if args[0] == "-u":
        for line in extra_lines.get(Path(args[1]).name, []):
            print(f"                 {line}")
        if Path(args[1]).name != "otto_kmodcov.ko":
            for sym in os.environ.get("STUB_UNDEFINED", "").split():
                print(f"                 U {sym}")
        else:
            for sym in os.environ.get("STUB_LIBRARY_WEAK", "").split():
                print(f"                 w {sym}")
    else:
        for name in args:
            if len(args) > 1:
                print(f"\\n{name}:")
            base = Path(name).name
            if base in ("kmodcov.o", "otto_kmodcov.ko") or not name.endswith(".o"):
                print("0000000000000000 r __ksymtab_kmodcov_register")
            if base == "otto_kmodcov.ko" and os.environ.get("STUB_SECOND_EXPORT"):
                print("0000000000000000 r __ksymtab_llvm_gcda_start_file")
            if base == "kmodcov_clang.o" and os.environ.get("STUB_SECOND_EXPORT"):
                print("0000000000000000 r __ksymtab_llvm_gcda_start_file")
                print("0000000000000020 T llvm_gcda_start_file")
            if name.endswith(".o") and b"\\x01" in Path(name).read_bytes():
                print("0000000000000000 r __export_symbol_kmodcov_register")
                print("0000000000000010 T kmodcov_register")
            if base in ("kmodcov.o", "kmodcov_clang.o"):
                undefined = os.environ.get("STUB_LIBRARY_UNDEFINED", "").split()
            elif name.endswith(".o") and not name.endswith(".mod.o"):
                undefined = os.environ.get("STUB_UNDEFINED", "").split()
            else:
                undefined = []
            for sym in undefined:
                print(f"                 U {sym}")
            for line in extra_lines.get(base, []):
                print(line if line[0] in "0123456789abcdef" else f"                 {line}")
elif tool == "readelf":
    CRC_SECTIONS = {"": (9, "__kcrctab"), "_gpl": (8, "__kcrctab_gpl"), "rodata": (14, ".rodata")}
    data = Path(args[-1]).read_bytes()
    base = Path(args[-1]).name
    exports = {"kmodcov.o": "kmodcov_register"}
    if os.environ.get("STUB_SECOND_EXPORT"):
        exports["kmodcov_clang.o"] = "llvm_gcda_start_file"
    if args[0] == "-s":
        if base in exports:
            print(f"     7: 0000000000000000 16 OBJECT LOCAL DEFAULT 5 __ksymtab_{exports[base]}")
            print("     8: 0000000000000000 0 SECTION LOCAL DEFAULT 6 __ksymtab_strings")
        if args[-1].endswith(".ko"):
            crc_override = overrides("STUB_CRC_OVERRIDE")
            for m in re.finditer(rb"<DEFSYM:__crc_(\\w+)=(0x[0-9a-f]+)>", data):
                name = m.group(1).decode()
                value = crc_override.get(name, m.group(2).decode())
                if value != "none":
                    print(f"    20: {int(value, 16):016x} 0 NOTYPE GLOBAL DEFAULT ABS __crc_{name}")
            placed = overrides("STUB_CRC_SECTION_OVERRIDE")
            for m in re.finditer(rb"<CRC:(\\w+)@(\\w*)>", data):
                name, sec = m.group(1).decode(), m.group(2).decode()
                ndx = placed.get(name, CRC_SECTIONS[sec][0])
                print(f"    21: {m.end():016x} 4 OBJECT LOCAL DEFAULT {ndx} __crc_{name}")
        sys.exit(0)
    if args[-1].endswith(".ko"):
        # A library's CRC tables: one 4-byte entry per export of each license.
        names = [m.decode() for m in re.findall(rb"<DEFSYM:__crc_(\\w+)=", data)]
        labels = re.findall(rb"<CRC:(\\w+)@(\\w*)>", data)
        names += [n.decode() for n, sec in labels if sec != b"_gpl" and sec != b""]
        counts = {"": 0, "_gpl": 0}
        for name in names:
            counts["_gpl" if name == "kmodcov_register" else ""] += 1
        for name, sec in labels:
            if sec in (b"", b"_gpl"):
                counts[sec.decode()] += 1
        found = re.search(rb"<KCRCW:(\\d)>", data)
        width = int(found.group(1)) if found else 4
        scale = {"half": 0.5, "double": 2}.get(os.environ.get("STUB_KCRCTAB", ""), 1)
        prefix = ".no" if os.environ.get("STUB_KCRCTAB") == "renamed" else ""
        for sec, (ndx, name) in CRC_SECTIONS.items():
            size = width * counts[sec] if sec != "rodata" else len(data)
            if sec == "_gpl":
                size = int(size * scale)
            moved = str(ndx) in overrides("STUB_CRC_SECTION_OVERRIDE").values()
            if moved or (size and (sec != "rodata" or any(s == b"rodata" for _, s in labels))):
                name = prefix + name if sec != "rodata" else name
                print(f"  [{ndx:2}] {name} PROGBITS 0000000000000000 000000 {size:06x} 00 A 0 0 4")
        tables = (("VERSIONS", "__versions", 64), ("EXTCRCS", "__version_ext_crcs", 1),
                  ("EXTNAMES", "__version_ext_names", 1))
        for i, (tag, section, unit) in enumerate(tables):
            m = re.search(rb"<" + tag.encode() + rb":(\\d+)>", data)
            if m:
                size = int(m.group(1)) * unit
                where = f"{m.end():06x} {size:06x}"
                print(f"  [1{i}] {section} PROGBITS 0000000000000000 {where} 00 A 0 0 8")
    if args[-1].endswith(".o") and b"\\x01" in data:
        offset = data.index(b"\\x01") + 1
        print(f"  [ 4] .export_symbol PROGBITS 0000000000000000 {offset:06x} 000020 00 A 0 0 8")
    if base in exports:
        gpl = "_gpl" if base == "kmodcov.o" else ""
        print(f"  [ 5] ___ksymtab{gpl}+{exports[base]} PROGBITS 0 000100 00000c 00 A 0 0 4")
        print("  [ 6] __ksymtab_strings PROGBITS 0 000200 000010 01 AMS 0 0 1")
    if args[-1].endswith(".ko") and os.environ.get("STUB_SPLIT_KSYMTAB"):
        print("  [ 5] ___ksymtab_gpl+kmodcov_register PROGBITS 0 000100 00000c 00 A 0 0 4")
"""


# The relocation rewrite, standing in for the library's plt32_to_pc32.py: it
# logs ["plt32_to_pc32.py", <files>...] like the other stand-ins and prints
# the real script's line, and notes in each file that it ran.
REWRITE_STUB = """\
import json, os, sys
from pathlib import Path
with open(os.environ["STUB_LOG"], "a") as log:
    log.write(json.dumps(["plt32_to_pc32.py", *sys.argv[1:]]) + "\\n")
for name in sys.argv[1:]:
    with open(name, "ab") as f:
        f.write(b"[rewritten]")
    print(f"{name}: rewrote 0 R_X86_64_PLT32 relocation(s)")
"""


def kernel_makefile(version: int, patchlevel: int, sublevel: int = 0) -> str:
    return (
        f"VERSION = {version}\nPATCHLEVEL = {patchlevel}\nSUBLEVEL = {sublevel}\nEXTRAVERSION =\n"
    )


@pytest.fixture
def tree(tmp_path):
    """A kernel tree, library and consumer sources, and the three stand-ins."""
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("clang", "ld", "nm", "readelf", "objcopy"):
        path = tools / name
        path.write_text(f"#!{sys.executable}\n{STUB}")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    kdir = tmp_path / "linux"
    (kdir / "include" / "linux").mkdir(parents=True)
    (kdir / "include" / "linux" / "vermagic.h").write_text("#define VERMAGIC_STRING UTS_RELEASE\n")
    (kdir / "include" / "linux" / "autoconf.h").write_text("#define CONFIG_X86_64 1\n")
    (kdir / "Module.symvers").write_text("0x0\tprintk\tvmlinux\n")
    (kdir / "Makefile").write_text(kernel_makefile(2, 6))
    lib = tmp_path / "lib"
    lib.mkdir()
    for name in ("kmodcov.c", "kmodcov_clang.c", "kmodcov.lds"):
        (lib / name).write_text("")
    (lib / "plt32_to_pc32.py").write_text(REWRITE_STUB)
    demo = tmp_path / "my module"
    demo.mkdir()
    for name in ("kmodcov_begin.c", "kmodcov_end.c", "main.c", "parse.c"):
        (demo / name).write_text("")
    return tmp_path


def run(
    tree: Path,
    *extra: str,
    env: dict | None = None,
    args: list | None = None,
    script: Path = SCRIPT,
):
    """Run the script from `tree` with relative paths, as the docs page shows it."""
    tools = tree / "tools"
    if args is None:
        args = [
            "--clang", str(tools / "clang"), "--ld", str(tools / "ld"), "--kdir", "linux",
            "--lib", "lib", "--demo", "my module", "--name", "mymodule", "--out", "build",
            *extra,
        ]  # fmt: skip
    full_env = {
        **os.environ,
        "STUB_LOG": str(tree / "calls.log"),
        "NM": str(tools / "nm"),
        "READELF": str(tools / "readelf"),
        "OBJCOPY": str(tools / "objcopy"),
        "PYTHON": sys.executable,
    }
    return subprocess.run(
        ["bash", str(script), *args],
        cwd=tree,
        capture_output=True,
        text=True,
        check=False,
        env={**full_env, **(env or {})},
    )


def calls(tree: Path, tool: str) -> list[list[str]]:
    lines = (tree / "calls.log").read_text().splitlines()
    return [c[1:] for c in map(json.loads, lines) if c[0] == tool]


def compiles(tree: Path) -> dict[str, list[str]]:
    """Each compiled source's file name -> its clang arguments."""
    return {Path(c[-1]).name: c for c in calls(tree, "clang") if c != ["-print-resource-dir"]}


def linked(args: list[str]) -> list[str]:
    return [Path(o).name for o in args[args.index("-o") + 2 :]]


def test_the_documented_relative_command_builds_both_modules(tree):
    result = run(tree)
    assert result.returncode == 0, result.stderr
    build = tree / "build"
    assert (build / "otto_kmodcov.ko").is_file()
    assert (build / "mymodule.ko").is_file()
    gcno = sorted(p.name for p in (build / "mymodule").glob("*.gcno"))
    assert gcno == ["main.gcno", "parse.gcno"]


def test_one_compile_per_file_with_the_kernel_module_flags(tree):
    assert run(tree).returncode == 0
    units = compiles(tree)
    assert sorted(units) == [
        "kmodcov.c", "kmodcov_begin.c", "kmodcov_clang.c", "kmodcov_end.c",
        "main.c", "mymodule.mod.c", "otto_kmodcov.mod.c", "parse.c",
    ]  # fmt: skip
    compile_calls = [c for c in calls(tree, "clang") if c != ["-print-resource-dir"]]
    assert len(compile_calls) == len(units)
    for args in units.values():
        assert {"-D__KERNEL__", "-DMODULE", "-nostdinc", "-mcmodel=kernel"} <= set(args)
        assert args[args.index("-include") + 1] == str(tree / "linux/include/linux/autoconf.h")
    assert "-DKBUILD_MODNAME=KBUILD_STR(otto_kmodcov)" in units["kmodcov.c"]
    assert "-DKBUILD_MODNAME=KBUILD_STR(mymodule)" in units["main.c"]
    assert "-DKBUILD_BASENAME=KBUILD_STR(parse)" in units["parse.c"]


def test_coverage_flags_only_on_consumer_units(tree):
    assert run(tree).returncode == 0
    units = compiles(tree)
    covered = {name for name, args in units.items() if "-ftest-coverage" in args}
    assert covered == {"main.c", "parse.c"}
    for name in covered:
        assert {"-fprofile-arcs", "-fdebug-compilation-dir=/"} <= set(units[name])
        assert units[name][-1] == str(tree / "my module" / name)
    assert not any("-fprofile-arcs" in args for name, args in units.items() if name not in covered)


def forced_headers(args: list[str]) -> list[str]:
    return [args[i + 1] for i, a in enumerate(args) if a == "-include"]


def test_local_header_follows_the_configuration(tree):
    """As with kbuild: a header that includes the kernel's own needs the configuration."""
    (tree / "kmodcov_local.h").write_text("")
    assert run(tree, "--local", "kmodcov_local.h").returncode == 0
    config = str(tree / "linux/include/linux/autoconf.h")
    for args in compiles(tree).values():
        assert forced_headers(args) == [config, str(tree / "kmodcov_local.h")]


@pytest.mark.parametrize(
    "name", ["kmodcov.c", "kmodcov_clang.c", "main.c", "kmodcov_begin.c", "fail.c"]
)
def test_a_cflag_reaches_its_one_source_file(tree, name):
    (tree / "aside").mkdir()
    (tree / "aside" / "fail.c").write_text("")
    result = run(tree, "--cflag", f"{name}:-Da=b:c", "--no-coverage", "aside/fail.c")
    assert result.returncode == 0, result.stderr
    assert [unit for unit, args in compiles(tree).items() if "-Da=b:c" in args] == [name]


def refused(tree: Path, *args: str) -> str:
    """What the script says when it refuses *args*, with nothing written."""
    result = run(tree, *args)
    assert result.returncode == 2
    assert "usage: build.sh" in result.stderr
    assert not (tree / "build").exists()
    return result.stderr.splitlines()[0]


@pytest.mark.parametrize(
    "value",
    ["-DX", "main.c", "main.c:", "main.c:DX", "main:-DX", "main.o:-DX", ".c:-DX", ":-DX", "",
     "my module/main.c:-DX", "./main.c:-DX"],
)  # fmt: skip
def test_a_cflag_of_another_form_is_refused(tree, value):
    said = refused(tree, "--cflag", value)
    assert said == f"--cflag {value}: expected <file>.c:<flag>, the file without a directory"


@pytest.mark.parametrize("name", ["mian.c", "kmodcov_gcc.c", "old.mod.c", "mymodule.mod.c"])
def test_a_cflag_for_a_file_the_script_does_not_compile_is_refused(tree, name):
    """It would do nothing, and nobody would be told."""
    for made in (tree / "lib" / "kmodcov_gcc.c", tree / "my module" / "old.mod.c"):
        made.write_text("")
    said = refused(tree, "--cflag", f"{name}:-DX")
    assert said == f"--cflag {name}:-DX: this script compiles no source file {name}"


def test_a_source_without_coverage_is_compiled_plainly_and_linked_before_the_end_sentinel(tree):
    (tree / "aside").mkdir()
    (tree / "aside" / "fail.c").write_text("")
    result = run(tree, "--no-coverage", "aside/fail.c")
    assert result.returncode == 0, result.stderr
    args = compiles(tree)["fail.c"]
    assert args[-1] == str(tree / "aside/fail.c")
    assert f"-I{tree / 'lib'}" in args
    assert not {"-fprofile-arcs", "-ftest-coverage"} & set(args)
    first = next(c for c in calls(tree, "ld") if str(tree / "build/mymodule/mymodule.o") in c)
    assert linked(first) == ["kmodcov_begin.o", "main.o", "parse.o", "fail.o", "kmodcov_end.o"]
    gcno = sorted(p.name for p in (tree / "build/mymodule").glob("*.gcno"))
    assert gcno == ["main.gcno", "parse.gcno"]


def test_a_source_without_coverage_must_be_there(tree):
    result = run(tree, "--no-coverage", "aside/fail.c")
    assert result.returncode == 2
    assert "--no-coverage aside/fail.c: no such file" in result.stderr


@pytest.mark.parametrize("name", ["main.c", "kmodcov_end.c", "mymodule.c", "mymodule.mod.c"])
def test_a_source_without_coverage_must_not_take_the_place_of_another_object(tree, name):
    """Both would be compiled to one object file, and the link would fail far from the cause."""
    (tree / "aside").mkdir()
    (tree / "aside" / name).write_text("")
    said = refused(tree, "--no-coverage", f"aside/{name}")
    assert said == f"--no-coverage aside/{name}: the consumer already has an object of that name"


def test_two_sources_without_coverage_need_two_names(tree):
    for directory in ("one", "two"):
        (tree / directory).mkdir()
        (tree / directory / "fail.c").write_text("")
    said = refused(tree, "--no-coverage", "one/fail.c", "--no-coverage", "two/fail.c")
    assert said == "--no-coverage two/fail.c: another --no-coverage file has that name"


def test_a_source_without_coverage_is_a_c_file(tree):
    (tree / "main").write_text("")
    assert refused(tree, "--no-coverage", "main") == "--no-coverage main: not a .c file"


def test_the_override_library_defines_its_selector_in_one_object(tree):
    """Without kbuild, as the copy's own Kbuild file has it (test_kmodcov_override.py)."""
    lib = tree / "lib"
    (lib / override.OVERRIDE_HEADER.name).write_text("")
    result = run(tree, *override.nokbuild_options(lib))
    assert result.returncode == 0, result.stderr
    units = compiles(tree)
    home = [name for name, args in units.items() if "-DKMODCOV_OVERRIDE_HOME" in args]
    assert home == ["kmodcov.c"]
    for name in ("kmodcov.c", "kmodcov_clang.c"):
        assert str(lib / "kmodcov_local.h") in forced_headers(units[name])


def test_link_order(tree):
    assert run(tree).returncode == 0
    build = tree / "build"
    by_output = {c[c.index("-o") + 1]: c for c in calls(tree, "ld")}
    first = by_output[str(build / "mymodule/mymodule.o")]
    assert first[first.index("-T") + 1] == str(tree / "lib/kmodcov.lds")
    assert linked(first) == ["kmodcov_begin.o", "main.o", "parse.o", "kmodcov_end.o"]
    second = by_output[str(build / "mymodule.ko")]
    assert "-T" not in second
    assert linked(second) == ["mymodule.o", "mymodule.mod.o"]
    library = by_output[str(build / "otto_kmodcov.ko")]
    assert "-T" not in library
    assert linked(library) == ["kmodcov.o", "kmodcov_clang.o", "otto_kmodcov.mod.o"]


def logged(tree: Path) -> list[list[str]]:
    return [json.loads(line) for line in (tree / "calls.log").read_text().splitlines()]


def test_plt32_is_rewritten_in_both_modules_after_their_last_link(tree):
    result = run(tree)
    assert result.returncode == 0, result.stderr
    build = tree / "build"
    log = logged(tree)
    rewrites = [c for c in log if c[0] == "plt32_to_pc32.py"]
    assert rewrites == [
        ["plt32_to_pc32.py", str(build / "otto_kmodcov.ko")],
        ["plt32_to_pc32.py", str(build / "mymodule.ko")],
    ]
    for ko in ("otto_kmodcov.ko", "mymodule.ko"):
        link = next(i for i, c in enumerate(log) if c[0] == "ld" and str(build / ko) in c)
        rewrite = log.index(["plt32_to_pc32.py", str(build / ko)])
        assert link < rewrite
        assert not any(c[0] == "ld" and str(build / ko) in c for c in log[rewrite:])
        assert (build / ko).read_bytes().endswith(b"[rewritten]")
    assert (
        "kernel 2.6 is older than 4.16: rewriting R_X86_64_PLT32 relocations to R_X86_64_PC32"
        in result.stdout
    )
    assert f"{build / 'mymodule.ko'}: rewrote 0 R_X86_64_PLT32 relocation(s)" in result.stdout


@pytest.mark.parametrize(("version", "patchlevel"), [(4, 16), (5, 4), (6, 17)])
def test_kernels_from_4_16_keep_plt32(tree, version, patchlevel):
    (tree / "linux" / "Makefile").write_text(kernel_makefile(version, patchlevel))
    result = run(tree)
    assert result.returncode == 0, result.stderr
    assert not [c for c in logged(tree) if c[0] == "plt32_to_pc32.py"]
    assert f"kernel {version}.{patchlevel} loads R_X86_64_PLT32 as built: no rewrite" in (
        result.stdout
    )


@pytest.mark.parametrize(("version", "patchlevel"), [(3, 10), (4, 15), (2, 4)])
def test_kernels_before_4_16_are_rewritten(tree, version, patchlevel):
    (tree / "linux" / "Makefile").write_text(kernel_makefile(version, patchlevel))
    assert run(tree).returncode == 0
    assert len([c for c in logged(tree) if c[0] == "plt32_to_pc32.py"]) == 2


def test_an_unreadable_kernel_version_is_said_and_rewritten(tree):
    (tree / "linux" / "Makefile").unlink()
    result = run(tree)
    assert result.returncode == 0, result.stderr
    assert (
        f"could not read the kernel version from {tree / 'linux' / 'Makefile'}; rewriting, "
        "which is harmless on 4.16 and later"
    ) in result.stdout
    assert "kernel 0.0" not in result.stdout
    assert len([c for c in logged(tree) if c[0] == "plt32_to_pc32.py"]) == 2


def test_a_missing_python_is_refused_before_building(tree):
    result = run(tree, env={"PYTHON": str(tree / "no-python")})
    assert result.returncode == 2
    assert f"{tree / 'no-python'} not found: the PLT32 rewrite needs Python 3.6 or newer" in (
        result.stderr
    )
    assert "--keep-plt32" in result.stderr
    assert not (tree / "calls.log").exists()


def test_keep_plt32_needs_no_python(tree):
    assert run(tree, "--keep-plt32", env={"PYTHON": str(tree / "no-python")}).returncode == 0


def test_keep_plt32_skips_the_rewrite(tree):
    result = run(tree, "--keep-plt32")
    assert result.returncode == 0, result.stderr
    assert not [c for c in logged(tree) if c[0] == "plt32_to_pc32.py"]
    assert "--keep-plt32: R_X86_64_PLT32 relocations kept as built" in result.stdout


def test_the_example_runs_the_library_copy_of_the_rewrite():
    text = SCRIPT.read_text()
    assert '"$LIB/plt32_to_pc32.py"' in text
    assert (CHECKOUT_ROOT / "src" / "otto" / "kmodcov" / "plt32_to_pc32.py").is_file()


def descriptor(tree: Path, name: str) -> str:
    return (tree / "build" / name).read_text()


def test_library_descriptor_names_no_init_or_exit(tree):
    assert run(tree).returncode == 0
    lib = descriptor(tree, "otto_kmodcov/otto_kmodcov.mod.c")
    assert "__this_module" in lib
    assert "MODULE_INFO(vermagic, VERMAGIC_STRING);" in lib
    assert "init_module" not in lib
    assert "cleanup_module" not in lib
    consumer = descriptor(tree, "mymodule/mymodule.mod.c")
    assert ".init = init_module" in consumer
    assert ".exit = cleanup_module" in consumer
    assert '"depends=otto_kmodcov"' in consumer


def test_given_version_magic_goes_into_both_descriptors(tree):
    (tree / "linux/include/linux/vermagic.h").write_text('"gcc-" __stringify(__GNUC__)\n')
    assert run(tree, "--vermagic", "2.6.16.62 gcc-4.7").returncode == 0
    for name in ("otto_kmodcov/otto_kmodcov.mod.c", "mymodule/mymodule.mod.c"):
        assert 'MODULE_INFO(vermagic, "2.6.16.62 gcc-4.7");' in descriptor(tree, name)


def test_compiler_named_version_magic_is_refused_without_the_argument(tree):
    (tree / "linux/include/linux/vermagic.h").write_text('"gcc-" __stringify(__GNUC__)\n')
    result = run(tree)
    assert result.returncode == 2
    assert (
        "this kernel's version magic names its compiler; pass --vermagic with the target "
        "kernel's exact string, as modinfo -F vermagic prints it for one of that kernel's "
        'modules (for example "2.6.16.62 SMP preempt gcc-4.7")'
    ) in result.stderr
    assert not (tree / "calls.log").exists()


def test_library_without_the_version_tag_is_refused(tree):
    """kmodcov.c's MODULE_VERSION is the tag; the script reads it off the built library."""
    library = (CHECKOUT_ROOT / "src" / "otto" / "kmodcov" / "kmodcov.c").read_text()
    assert 'MODULE_VERSION(KMODCOV_OTTO_VERSION "+kmodcov"' in library
    result = run(tree, env={"STUB_NO_TAG": "1"})
    assert result.returncode == 1
    assert "otto_kmodcov.ko has no version=<otto version>+kmodcov<n> tag" in result.stderr


# Larger than a pipe buffer, so a reader that stops at the first match leaves
# a writer behind it unfinished.
LARGE_MODULE_PAD = str(400 * 1024)


def test_a_large_library_with_the_version_tag_is_accepted(tree):
    """The tag is found however far past it the module goes on."""
    for _ in range(5):
        result = run(tree, env={"STUB_PAD": LARGE_MODULE_PAD})
        assert result.returncode == 0, result.stderr


def test_a_large_library_without_the_version_tag_is_refused(tree):
    result = run(tree, env={"STUB_NO_TAG": "1", "STUB_PAD": LARGE_MODULE_PAD})
    assert result.returncode == 1
    assert "otto_kmodcov.ko has no version=<otto version>+kmodcov<n> tag" in result.stderr


@pytest.mark.parametrize(
    ("undefined", "rc"), [("printk kmodcov_register", 0), ("printk no_such_export", 1)]
)
def test_undefined_symbols_must_be_exported(tree, undefined, rc):
    result = run(tree, env={"STUB_UNDEFINED": undefined})
    assert result.returncode == rc, result.stderr
    if rc:
        assert (
            "undefined symbol no_such_export in mymodule.ko is exported by neither the kernel "
            "nor otto_kmodcov"
        ) in result.stderr


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--clang", "clang", "--ld", "ld"], "missing --kdir"),
        (["--clang", "clang", "--out"], "--out needs a value"),
        (["--bogus", "x"], "unknown argument --bogus"),
        (
            ["--clang", "c", "--ld", "l", "--kdir", "linux", "--demo", "my module", "--out", "b"],
            "missing --lib",
        ),
        (
            [
                "--clang",
                "c",
                "--ld",
                "l",
                "--kdir",
                "nowhere",
                "--lib",
                "lib",
                "--demo",
                "my module",
                "--out",
                "b",
            ],
            "--kdir nowhere: no such directory",
        ),
        (
            [
                "--clang",
                "c",
                "--ld",
                "l",
                "--kdir",
                "linux",
                "--lib",
                "nowhere",
                "--demo",
                "my module",
                "--out",
                "b",
            ],
            "--lib nowhere: no such directory",
        ),
    ],
)
def test_bad_arguments_name_the_problem(tree, args, message):
    result = run(tree, args=args)
    assert result.returncode == 2
    assert message in result.stderr
    assert "usage: build.sh" in result.stderr


# --- 32-bit kernels: the target comes from the tree's autoconf.h.

I386_FLAGS = {
    "--target=i386-linux-gnu", "-m32", "-march=i686", "-msoft-float",
    "-mstack-alignment=4", "-ffreestanding",
}  # fmt: skip
X86_64_ONLY = {"--target=x86_64-linux-gnu", "-m64", "-mcmodel=kernel", "-mno-red-zone"}


def make_i386(
    tree: Path,
    version: tuple[int, int, int] = (2, 6, 25),
    regparm_option: bool = False,
    mach: str | None = "asm-x86",
) -> None:
    """Turn the fixture's kernel tree into an i386 one."""
    kdir = tree / "linux"
    config = "#define CONFIG_X86_32 1\n"
    if regparm_option:
        config += "#define CONFIG_REGPARM 1\n"
    (kdir / "include" / "linux" / "autoconf.h").write_text(config)
    (kdir / "Makefile").write_text(kernel_makefile(*version))
    if mach:
        (kdir / "include" / mach / "mach-default").mkdir(parents=True)


def test_x86_64_tree_builds_64_bit_objects_and_links_elf_x86_64(tree):
    assert run(tree).returncode == 0
    for args in compiles(tree).values():
        assert set(args) >= X86_64_ONLY
        assert not I386_FLAGS & set(args) - {"-msoft-float", "-ffreestanding"}
        assert "-mregparm=3" not in args
    for args in calls(tree, "ld"):
        assert args[:2] == ["-m", "elf_x86_64"]


def test_i386_tree_builds_32_bit_objects_and_links_elf_i386(tree):
    make_i386(tree)
    result = run(tree)
    assert result.returncode == 0, result.stderr
    for args in compiles(tree).values():
        assert set(args) >= I386_FLAGS
        assert not X86_64_ONLY & set(args)
    lds = calls(tree, "ld")
    assert len(lds) == 3
    for args in lds:
        assert args[:2] == ["-m", "elf_i386"]


@pytest.mark.parametrize(
    ("version", "regparm_option", "expected"),
    [
        ((2, 6, 16), False, []),
        ((2, 6, 16), True, ["-mregparm=3"]),
        ((2, 6, 19), True, ["-mregparm=3"]),
        ((2, 4, 20), False, []),
        ((2, 5, 75), False, []),
        ((2, 6, 20), False, ["-mregparm=3"]),
        ((2, 6, 21), False, ["-mregparm=3", "-freg-struct-return"]),
        ((2, 6, 25), False, ["-mregparm=3", "-freg-struct-return"]),
        ((3, 0, 0), False, ["-mregparm=3", "-freg-struct-return"]),
        ((3, 10, 0), False, ["-mregparm=3", "-freg-struct-return"]),
    ],
)
def test_i386_register_arguments_follow_the_kernel(tree, version, regparm_option, expected):
    """As the kernel Makefile: both from 2.6.21, -mregparm=3 at 2.6.20, else CONFIG_REGPARM."""
    make_i386(tree, version, regparm_option)
    assert run(tree).returncode == 0
    for args in compiles(tree).values():
        assert [a for a in args if a in ("-mregparm=3", "-freg-struct-return")] == expected


@pytest.mark.parametrize("mach", ["asm-i386", "asm-x86"])
def test_i386_includes_the_mach_default_directory_the_tree_has(tree, mach):
    make_i386(tree, mach=mach)
    assert run(tree).returncode == 0
    want = f"-I{tree / 'linux' / 'include' / mach / 'mach-default'}"
    for args in compiles(tree).values():
        assert want in args
        assert sum("mach-default" in a for a in args) == 1


def test_x86_64_includes_no_mach_default_directory(tree):
    (tree / "linux" / "include" / "asm-x86" / "mach-default").mkdir(parents=True)
    assert run(tree).returncode == 0
    for args in compiles(tree).values():
        assert not any("mach-default" in a for a in args)


def test_i386_messages_name_the_i386_relocations(tree):
    make_i386(tree)
    result = run(tree)
    assert result.returncode == 0, result.stderr
    assert (
        "i386: rewriting R_386_PLT32 relocations to R_386_PC32, which is harmless where the "
        "kernel accepts them"
    ) in result.stdout
    assert "--keep-plt32: R_386_PLT32 relocations kept as built" in run(tree, "--keep-plt32").stdout


def test_a_tree_of_neither_target_is_refused(tree):
    (tree / "linux" / "include" / "linux" / "autoconf.h").write_text("#define CONFIG_ARM 1\n")
    result = run(tree)
    assert result.returncode == 2
    assert "sets neither CONFIG_X86_32 nor CONFIG_X86_64" in result.stderr
    assert not (tree / "calls.log").exists()


def test_i386_without_a_readable_version_is_refused(tree):
    make_i386(tree)
    (tree / "linux" / "Makefile").unlink()
    result = run(tree)
    assert result.returncode == 2
    assert "cannot tell whether this i386 kernel passes arguments in registers" in result.stderr
    assert not (tree / "calls.log").exists()


@pytest.mark.parametrize(("version", "patchlevel"), [(4, 16), (5, 4), (6, 17)])
def test_i386_is_rewritten_whatever_the_version(tree, version, patchlevel):
    """The 4.16 threshold is an x86_64 fact; the first i386 loader to accept PLT32 is unknown."""
    make_i386(tree, (version, patchlevel, 0))
    result = run(tree)
    assert result.returncode == 0, result.stderr
    assert len([c for c in logged(tree) if c[0] == "plt32_to_pc32.py"]) == 2
    assert "no rewrite" not in result.stdout
    keep = run(tree, "--keep-plt32")
    assert len([c for c in logged(tree) if c[0] == "plt32_to_pc32.py"]) == 2
    assert "--keep-plt32: R_386_PLT32 relocations kept as built" in keep.stdout


def test_i386_without_a_mach_default_directory_is_refused(tree):
    make_i386(tree, mach=None)
    result = run(tree)
    assert result.returncode == 2
    kdir = tree / "linux"
    assert (
        f"none of {kdir}/include/asm-i386/mach-default, {kdir}/include/asm-x86/mach-default and "
        f"{kdir}/arch/x86/include/asm exists: the 32-bit mode handles only trees with one of them"
    ) in result.stderr
    assert not (tree / "calls.log").exists()


@pytest.mark.parametrize(
    "subarch",
    ["VOYAGER", "VISWS", "NUMAQ", "BIGSMP", "SUMMIT", "GENERICARCH", "ES7000", "RDC321X"],
)
def test_i386_sub_architecture_with_its_own_headers_is_refused(tree, subarch):
    """The kernel Makefile puts mach-<subarch> headers first for these; the script adds none."""
    make_i386(tree)
    autoconf = tree / "linux" / "include" / "linux" / "autoconf.h"
    autoconf.write_text(autoconf.read_text() + f"#define CONFIG_X86_{subarch} 1\n")
    result = run(tree)
    assert result.returncode == 2
    assert (
        f"this i386 kernel is configured for a sub-architecture with its own headers "
        f"(CONFIG_X86_{subarch}): the 32-bit mode handles only the default one (mach-default)"
    ) in result.stderr
    assert not (tree / "calls.log").exists()


@pytest.mark.parametrize("subarch", ["PC", "ELAN"])
def test_i386_default_header_sub_architectures_build(tree, subarch):
    make_i386(tree)
    autoconf = tree / "linux" / "include" / "linux" / "autoconf.h"
    autoconf.write_text(autoconf.read_text() + f"#define CONFIG_X86_{subarch} 1\n")
    assert run(tree).returncode == 0


# --- Kernel trees by era: each laid out with what the script reads from the
# real one (2.6.32, 3.13, 5.15 and 6.17), the rest left out.

MODULE_LDS_MERGING = "SECTIONS {\n __ksymtab 0 : { *(SORT(___ksymtab+*)) }\n}\n"


def make_era(tree: Path, era: str) -> Path:
    """Lay the fixture's kernel tree out like *era*'s; return the tree."""
    kdir = tree / "linux"
    include = kdir / "include" / "linux"
    (include / "moduleparam.h").write_text("#define module_param_call(n, s, g, a, p)\n")
    (kdir / "arch" / "x86" / "include" / "asm").mkdir(parents=True)
    (kdir / "scripts").mkdir()
    if era == "2.6.32":
        (kdir / "Makefile").write_text(kernel_makefile(2, 6, 32))
        (kdir / "scripts" / "module-common.lds").write_text(
            "SECTIONS { /DISCARD/ : { *(.discard) } }\n"
        )
        return kdir
    version = {
        "3.13": (3, 13, 11),
        "5.15": (5, 15, 227),
        "5.15-i386": (5, 15, 227),
        "6.17": (6, 17, 13),
    }
    (kdir / "Makefile").write_text(kernel_makefile(*version[era]))
    (include / "autoconf.h").unlink()
    word = "#define CONFIG_X86_32 1\n" if era.endswith("i386") else "#define CONFIG_X86_64 1\n"
    (kdir / "include" / "generated").mkdir()
    (kdir / "include" / "generated" / "autoconf.h").write_text(word)
    (include / "kconfig.h").write_text("#include <generated/autoconf.h>\n")
    (kdir / "include" / "uapi").mkdir()
    (include / "export.h").write_text('#define __EXPORT(sym, sec) "___ksymtab" sec "+" #sym\n')
    if era == "3.13":
        (include / "moduleparam.h").write_text("__check_old_set_param(int (*oldset)(void))\n")
        (kdir / "scripts" / "module-common.lds").write_text(MODULE_LDS_MERGING)
        return kdir
    (include / "vermagic.h").write_text("#ifndef INCLUDE_VERMAGIC\n#error\n#endif\n")
    (kdir / "scripts" / "module.lds").write_text(MODULE_LDS_MERGING)
    if era == "6.17":
        (include / "export-internal.h").write_text("#define KSYMTAB_FUNC(name, sec, ns)\n")
    return kdir


def logged_text(tree: Path) -> str:
    """Each stand-in call: one argument a line, a blank line after it, the fixture as <T>."""
    calls_ = map(json.loads, (tree / "calls.log").read_text().splitlines())
    return "".join("\n".join(c).replace(str(tree), "<T>") + "\n\n" for c in calls_)


# What the script ran against a 2.6.32 tree before it learnt the newer trees:
# captured from the script as it was then, and kept byte for byte.
GOLDEN_2_6_32 = """\
clang
-print-resource-dir

clang
--target=x86_64-linux-gnu
-m64
-mcmodel=kernel
-mno-red-zone
-nostdinc
-isystem
/resource/include
-I<T>/linux/include
-I<T>/linux/arch/x86/include
-include
<T>/linux/include/linux/autoconf.h
-D__KERNEL__
-DMODULE
-O2
-mno-sse
-mno-mmx
-mno-sse2
-mno-3dnow
-fno-pic
-fno-common
-fno-strict-aliasing
-fno-delete-null-pointer-checks
-fno-strict-overflow
-fno-stack-protector
-fno-omit-frame-pointer
-fno-optimize-sibling-calls
-fno-asynchronous-unwind-tables
-Wall
-Wundef
-Wstrict-prototypes
-Wno-trigraphs
-Wno-pointer-sign
-Wno-format-security
-Werror-implicit-function-declaration
-DKBUILD_STR(s)=#s
-DKBUILD_BASENAME=KBUILD_STR(kmodcov)
-DKBUILD_MODNAME=KBUILD_STR(otto_kmodcov)
-c
-o
<T>/build/otto_kmodcov/kmodcov.o
<T>/lib/kmodcov.c

clang
-print-resource-dir

clang
--target=x86_64-linux-gnu
-m64
-mcmodel=kernel
-mno-red-zone
-nostdinc
-isystem
/resource/include
-I<T>/linux/include
-I<T>/linux/arch/x86/include
-include
<T>/linux/include/linux/autoconf.h
-D__KERNEL__
-DMODULE
-O2
-mno-sse
-mno-mmx
-mno-sse2
-mno-3dnow
-fno-pic
-fno-common
-fno-strict-aliasing
-fno-delete-null-pointer-checks
-fno-strict-overflow
-fno-stack-protector
-fno-omit-frame-pointer
-fno-optimize-sibling-calls
-fno-asynchronous-unwind-tables
-Wall
-Wundef
-Wstrict-prototypes
-Wno-trigraphs
-Wno-pointer-sign
-Wno-format-security
-Werror-implicit-function-declaration
-DKBUILD_STR(s)=#s
-DKBUILD_BASENAME=KBUILD_STR(kmodcov_clang)
-DKBUILD_MODNAME=KBUILD_STR(otto_kmodcov)
-c
-o
<T>/build/otto_kmodcov/kmodcov_clang.o
<T>/lib/kmodcov_clang.c

clang
-print-resource-dir

clang
--target=x86_64-linux-gnu
-m64
-mcmodel=kernel
-mno-red-zone
-nostdinc
-isystem
/resource/include
-I<T>/linux/include
-I<T>/linux/arch/x86/include
-include
<T>/linux/include/linux/autoconf.h
-D__KERNEL__
-DMODULE
-O2
-mno-sse
-mno-mmx
-mno-sse2
-mno-3dnow
-fno-pic
-fno-common
-fno-strict-aliasing
-fno-delete-null-pointer-checks
-fno-strict-overflow
-fno-stack-protector
-fno-omit-frame-pointer
-fno-optimize-sibling-calls
-fno-asynchronous-unwind-tables
-Wall
-Wundef
-Wstrict-prototypes
-Wno-trigraphs
-Wno-pointer-sign
-Wno-format-security
-Werror-implicit-function-declaration
-DKBUILD_STR(s)=#s
-DKBUILD_BASENAME=KBUILD_STR(otto_kmodcov.mod)
-DKBUILD_MODNAME=KBUILD_STR(otto_kmodcov)
-c
-o
<T>/build/otto_kmodcov/otto_kmodcov.mod.o
<T>/build/otto_kmodcov/otto_kmodcov.mod.c

ld
-m
elf_x86_64
-r
-o
<T>/build/otto_kmodcov.ko
<T>/build/otto_kmodcov/kmodcov.o
<T>/build/otto_kmodcov/kmodcov_clang.o
<T>/build/otto_kmodcov/otto_kmodcov.mod.o

plt32_to_pc32.py
<T>/build/otto_kmodcov.ko

clang
-print-resource-dir

clang
--target=x86_64-linux-gnu
-m64
-mcmodel=kernel
-mno-red-zone
-nostdinc
-isystem
/resource/include
-I<T>/linux/include
-I<T>/linux/arch/x86/include
-include
<T>/linux/include/linux/autoconf.h
-D__KERNEL__
-DMODULE
-O2
-mno-sse
-mno-mmx
-mno-sse2
-mno-3dnow
-fno-pic
-fno-common
-fno-strict-aliasing
-fno-delete-null-pointer-checks
-fno-strict-overflow
-fno-stack-protector
-fno-omit-frame-pointer
-fno-optimize-sibling-calls
-fno-asynchronous-unwind-tables
-Wall
-Wundef
-Wstrict-prototypes
-Wno-trigraphs
-Wno-pointer-sign
-Wno-format-security
-Werror-implicit-function-declaration
-DKBUILD_STR(s)=#s
-DKBUILD_BASENAME=KBUILD_STR(kmodcov_begin)
-DKBUILD_MODNAME=KBUILD_STR(mymodule)
-I<T>/lib
-c
-o
<T>/build/mymodule/kmodcov_begin.o
<T>/my module/kmodcov_begin.c

clang
-print-resource-dir

clang
--target=x86_64-linux-gnu
-m64
-mcmodel=kernel
-mno-red-zone
-nostdinc
-isystem
/resource/include
-I<T>/linux/include
-I<T>/linux/arch/x86/include
-include
<T>/linux/include/linux/autoconf.h
-D__KERNEL__
-DMODULE
-O2
-mno-sse
-mno-mmx
-mno-sse2
-mno-3dnow
-fno-pic
-fno-common
-fno-strict-aliasing
-fno-delete-null-pointer-checks
-fno-strict-overflow
-fno-stack-protector
-fno-omit-frame-pointer
-fno-optimize-sibling-calls
-fno-asynchronous-unwind-tables
-Wall
-Wundef
-Wstrict-prototypes
-Wno-trigraphs
-Wno-pointer-sign
-Wno-format-security
-Werror-implicit-function-declaration
-DKBUILD_STR(s)=#s
-DKBUILD_BASENAME=KBUILD_STR(kmodcov_end)
-DKBUILD_MODNAME=KBUILD_STR(mymodule)
-I<T>/lib
-c
-o
<T>/build/mymodule/kmodcov_end.o
<T>/my module/kmodcov_end.c

clang
-print-resource-dir

clang
--target=x86_64-linux-gnu
-m64
-mcmodel=kernel
-mno-red-zone
-nostdinc
-isystem
/resource/include
-I<T>/linux/include
-I<T>/linux/arch/x86/include
-include
<T>/linux/include/linux/autoconf.h
-D__KERNEL__
-DMODULE
-O2
-mno-sse
-mno-mmx
-mno-sse2
-mno-3dnow
-fno-pic
-fno-common
-fno-strict-aliasing
-fno-delete-null-pointer-checks
-fno-strict-overflow
-fno-stack-protector
-fno-omit-frame-pointer
-fno-optimize-sibling-calls
-fno-asynchronous-unwind-tables
-Wall
-Wundef
-Wstrict-prototypes
-Wno-trigraphs
-Wno-pointer-sign
-Wno-format-security
-Werror-implicit-function-declaration
-DKBUILD_STR(s)=#s
-DKBUILD_BASENAME=KBUILD_STR(main)
-DKBUILD_MODNAME=KBUILD_STR(mymodule)
-I<T>/lib
-fprofile-arcs
-ftest-coverage
-fdebug-compilation-dir=/
-c
-o
<T>/build/mymodule/main.o
<T>/my module/main.c

clang
-print-resource-dir

clang
--target=x86_64-linux-gnu
-m64
-mcmodel=kernel
-mno-red-zone
-nostdinc
-isystem
/resource/include
-I<T>/linux/include
-I<T>/linux/arch/x86/include
-include
<T>/linux/include/linux/autoconf.h
-D__KERNEL__
-DMODULE
-O2
-mno-sse
-mno-mmx
-mno-sse2
-mno-3dnow
-fno-pic
-fno-common
-fno-strict-aliasing
-fno-delete-null-pointer-checks
-fno-strict-overflow
-fno-stack-protector
-fno-omit-frame-pointer
-fno-optimize-sibling-calls
-fno-asynchronous-unwind-tables
-Wall
-Wundef
-Wstrict-prototypes
-Wno-trigraphs
-Wno-pointer-sign
-Wno-format-security
-Werror-implicit-function-declaration
-DKBUILD_STR(s)=#s
-DKBUILD_BASENAME=KBUILD_STR(parse)
-DKBUILD_MODNAME=KBUILD_STR(mymodule)
-I<T>/lib
-fprofile-arcs
-ftest-coverage
-fdebug-compilation-dir=/
-c
-o
<T>/build/mymodule/parse.o
<T>/my module/parse.c

clang
-print-resource-dir

clang
--target=x86_64-linux-gnu
-m64
-mcmodel=kernel
-mno-red-zone
-nostdinc
-isystem
/resource/include
-I<T>/linux/include
-I<T>/linux/arch/x86/include
-include
<T>/linux/include/linux/autoconf.h
-D__KERNEL__
-DMODULE
-O2
-mno-sse
-mno-mmx
-mno-sse2
-mno-3dnow
-fno-pic
-fno-common
-fno-strict-aliasing
-fno-delete-null-pointer-checks
-fno-strict-overflow
-fno-stack-protector
-fno-omit-frame-pointer
-fno-optimize-sibling-calls
-fno-asynchronous-unwind-tables
-Wall
-Wundef
-Wstrict-prototypes
-Wno-trigraphs
-Wno-pointer-sign
-Wno-format-security
-Werror-implicit-function-declaration
-DKBUILD_STR(s)=#s
-DKBUILD_BASENAME=KBUILD_STR(mymodule.mod)
-DKBUILD_MODNAME=KBUILD_STR(mymodule)
-c
-o
<T>/build/mymodule/mymodule.mod.o
<T>/build/mymodule/mymodule.mod.c

ld
-m
elf_x86_64
-r
-T
<T>/lib/kmodcov.lds
-o
<T>/build/mymodule/mymodule.o
<T>/build/mymodule/kmodcov_begin.o
<T>/build/mymodule/main.o
<T>/build/mymodule/parse.o
<T>/build/mymodule/kmodcov_end.o

ld
-m
elf_x86_64
-r
-o
<T>/build/mymodule.ko
<T>/build/mymodule/mymodule.o
<T>/build/mymodule/mymodule.mod.o

plt32_to_pc32.py
<T>/build/mymodule.ko

nm
<T>/build/otto_kmodcov.ko

nm
-u
<T>/build/otto_kmodcov.ko

nm
-u
<T>/build/mymodule.ko

"""


def test_a_2_6_32_tree_runs_exactly_what_it_ran_before(tree):
    make_era(tree, "2.6.32")
    assert run(tree).returncode == 0
    assert logged_text(tree) == GOLDEN_2_6_32


MODERN_INCLUDES = [
    "arch/x86/include", "arch/x86/include/generated", "include", "arch/x86/include/uapi",
    "arch/x86/include/generated/uapi", "include/uapi", "include/generated/uapi",
]  # fmt: skip


@pytest.mark.parametrize("era", ["3.13", "5.15", "5.15-i386", "6.17"])
def test_a_split_header_tree_takes_kbuild_s_include_order_and_kconfig_h(tree, era):
    kdir = make_era(tree, era)
    result = run(tree)
    assert result.returncode == 0, result.stderr
    for name, args in compiles(tree).items():
        dirs = [a[2:] for a in args if a.startswith("-I") and a[2:].startswith(str(kdir))]
        assert dirs == [str(kdir / d) for d in MODERN_INCLUDES], name
        assert forced_headers(args) == [str(kdir / "include" / "linux" / "kconfig.h")], name
        assert not any("mach-default" in a for a in args)


def test_a_split_header_tree_takes_the_local_header_after_kconfig_h(tree):
    kdir = make_era(tree, "5.15")
    (tree / "kmodcov_local.h").write_text("")
    assert run(tree, "--local", "kmodcov_local.h").returncode == 0
    config = str(kdir / "include/linux/kconfig.h")
    for args in compiles(tree).values():
        assert forced_headers(args) == [config, str(tree / "kmodcov_local.h")]


@pytest.mark.parametrize(("era", "warned"), [("2.6.32", False), ("3.13", True), ("5.15", False)])
def test_an_old_style_parameter_check_is_a_warning(tree, era, warned):
    make_era(tree, era)
    assert run(tree).returncode == 0
    for args in compiles(tree).values():
        assert ("-Wno-error=incompatible-function-pointer-types" in args) is warned


@pytest.mark.parametrize(("era", "defined"), [("3.13", False), ("5.15", True), ("6.17", True)])
def test_only_descriptors_are_told_they_may_include_vermagic_h(tree, era, defined):
    make_era(tree, era)
    assert run(tree).returncode == 0
    for name, args in compiles(tree).items():
        expected = defined and name.endswith(".mod.c")
        assert ("-DINCLUDE_VERMAGIC" in args) is expected, name


@pytest.mark.parametrize(
    ("era", "lds"),
    [
        ("2.6.32", None),
        ("3.13", "module-common.lds"),
        ("5.15", "module.lds"),
        ("6.17", "module.lds"),
    ],
)
def test_last_links_take_the_tree_s_linker_script_where_it_merges_exports(tree, era, lds):
    kdir = make_era(tree, era)
    assert run(tree).returncode == 0
    build = tree / "build"
    by_output = {c[c.index("-o") + 1]: c for c in calls(tree, "ld")}
    for ko in (build / "otto_kmodcov.ko", build / "mymodule.ko"):
        args = by_output[str(ko)]
        scripts = [args[i + 1] for i, a in enumerate(args) if a == "-T"]
        assert scripts == ([] if lds is None else [str(kdir / "scripts" / lds)]), ko.name
    first = by_output[str(build / "mymodule/mymodule.o")]
    assert [first[i + 1] for i, a in enumerate(first) if a == "-T"] == [
        str(tree / "lib/kmodcov.lds")
    ]


@pytest.mark.parametrize(("era", "table"), [("5.15", False), ("6.17", True)])
def test_the_library_descriptor_carries_the_export_table_where_modpost_would(tree, era, table):
    make_era(tree, era)
    assert run(tree).returncode == 0
    text = descriptor(tree, "otto_kmodcov/otto_kmodcov.mod.c")
    lines = ["#include <linux/export-internal.h>", 'KSYMTAB_FUNC(kmodcov_register, "_gpl", "");']
    assert all(line in text.splitlines() for line in lines) is table
    assert ("KSYMTAB" in text) is table


def test_a_library_with_unmerged_exports_is_refused(tree):
    make_era(tree, "5.15")
    result = run(tree, env={"STUB_SPLIT_KSYMTAB": "1"})
    assert result.returncode == 1
    assert "otto_kmodcov.ko keeps its exports in per-symbol sections" in result.stderr


def test_an_i386_tree_with_its_headers_in_arch_x86_needs_no_mach_default(tree):
    make_era(tree, "5.15-i386")
    result = run(tree)
    assert result.returncode == 0, result.stderr
    assert calls(tree, "ld")[0][:2] == ["-m", "elf_i386"]
    for args in compiles(tree).values():
        assert set(args) >= I386_FLAGS
        assert {"-mregparm=3", "-freg-struct-return"} <= set(args)


def test_an_unknown_export_license_is_refused_before_the_descriptor_changes(tree):
    make_era(tree, "6.17")
    result = run(tree, env={"STUB_LICENSE": "MIT"})
    assert result.returncode == 1
    assert "unknown license 'MIT' for the export kmodcov_register" in result.stderr
    text = descriptor(tree, "otto_kmodcov/otto_kmodcov.mod.c")
    assert "export-internal.h" not in text
    assert "KSYMTAB" not in text


# --- Symbol versions: a tree configured with CONFIG_MODVERSIONS.


def output_digest(tree: Path, result) -> str:
    """Everything a run leaves behind: its files, the commands it ran and what it printed."""

    digest = hashlib.sha256()
    build = tree / "build"
    for path in sorted(p for p in build.rglob("*") if p.is_file()):
        digest.update(str(path.relative_to(build)).encode() + b"\0" + path.read_bytes() + b"\0")
    digest.update(logged_text(tree).encode())
    digest.update((result.stdout + result.stderr).replace(str(tree), "<T>").encode())
    return digest.hexdigest()


# Captured from the script before it learnt symbol versions, one per tree
# layout; an unversioned tree's output stays as it was.
UNVERSIONED_DIGESTS = {
    "2.6": "b4c61829049435f2e4e006c85a84780cd405f1b11852acb852b933e5520a9b77",
    "2.6.32": "6c3b15e0f8622fb3e26c6d5e1305755c99ac699d580ef14fdfc2666e63e3c859",
    "3.13": "f5cb94581f755fc162818137dfe5c52ff3ad5f711c28a65b29e658475e6b16ca",
    "5.15": "03695467b51c7335de218c2ec3f0c9778c91cb0a20fd5d6253a046539942cd4f",
    "5.15-i386": "d8c891307e907a8e7b5a9f5200bcff25ca319c1751d757497e2a490076c6d0dd",
    "6.17": "60d0e0bd4a25aa84c397e35365a74271e90b6cf2f03451843c3257cad4d7a19d",
}


@pytest.mark.parametrize("era", sorted(UNVERSIONED_DIGESTS))
def test_an_unversioned_tree_builds_exactly_what_it_built_before(tree, era):
    if era != "2.6":
        make_era(tree, era)
    result = run(tree, env={"STUB_UNDEFINED": "printk kmodcov_register"})
    assert result.returncode == 0, result.stderr
    assert output_digest(tree, result) == UNVERSIONED_DIGESTS[era]


# The kernel's own CRCs in each shape of Module.symvers, as measured: 2.6.16
# (three columns, struct_module), 2.6.25 (the export kind added,
# struct_module), 2.6.32 (four columns, module_layout), 5.15 and 6.17 (the
# namespace last, as the pinned 5.4 tree also writes it). "namespace-third"
# is synthetic: the layout kernel.org's 5.4 to 5.9 write, which no tree here
# has.
KERNEL_CRCS = {"printk": "0x1b7d4074", "module_layout": "0x6ee667d7", "struct_module": "0x2f9a3c11"}


def symvers_row(shape: str, crc: str, sym: str, module: str, kind: str) -> str:
    if shape == "2.6.16":
        return f"{crc}\t{sym}\t{module}\n"
    if shape in ("2.6.25", "2.6.32"):
        return f"{crc}\t{sym}\t{module}\t{kind}\n"
    if shape == "namespace-third":
        return f"{crc}\t{sym}\t\t{module}\t{kind}\n"
    return f"{crc}\t{sym}\t{module}\t{kind}\t\n"


def era_rows(era: str, rows: "list[tuple[str, str]]") -> str:
    """Kernel rows in *era*'s measured columns: four on 2.6.32, five on the modern trees."""
    shape = "2.6.32" if era == "2.6.32" else "5.15"
    return "".join(symvers_row(shape, crc, sym, "vmlinux", "EXPORT_SYMBOL") for crc, sym in rows)


def configure(kdir: Path, config: str) -> None:
    """Write the tree's .config and the autoconf.h it generates, which agree."""
    (kdir / ".config").write_text(config)
    autoconf = kdir / "include" / "linux" / "autoconf.h"
    if not autoconf.exists():
        autoconf = kdir / "include" / "generated" / "autoconf.h"
    enabled = re.findall(r"^(CONFIG_\w+)=y$", config, re.MULTILINE)
    defines = "".join(f"#define {m} 1\n" for m in enabled)
    autoconf.write_text(autoconf.read_text() + defines)


def make_versioned(tree: Path, shape: str, config: str = "") -> Path:
    """A kernel tree configured with CONFIG_MODVERSIONS, Module.symvers in *shape*'s columns."""
    if shape in ("2.6.32", "5.15", "6.17"):
        kdir = make_era(tree, shape)
    else:
        kdir = tree / "linux"
        version = {"2.6.16": (2, 6, 16), "2.6.25": (2, 6, 25), "namespace-third": (5, 4, 302)}
        (kdir / "Makefile").write_text(kernel_makefile(*version[shape]))
    if shape == "6.17":
        (kdir / "include" / "linux" / "export-internal.h").write_text(
            "#define KSYMTAB_FUNC(name, sec, ns)\n#define SYMBOL_CRC(sym, crc, sec)\n"
        )
    if shape == "5.15":
        # 5.4 and 5.15 store each CRC with an assembler .long, as their export.h does.
        with (kdir / "include" / "linux" / "export.h").open("a") as f:
            f.write('#define __CRC_SYMBOL(sym, sec) asm(".long __crc_" #sym)\n')
    layout = "struct_module" if shape in ("2.6.16", "2.6.25") else "module_layout"
    rows = [
        symvers_row(shape, KERNEL_CRCS[sym], sym, "vmlinux", "EXPORT_SYMBOL")
        for sym in ("printk", layout)
    ]
    (kdir / "Module.symvers").write_text("".join(rows))
    configure(kdir, f"CONFIG_MODVERSIONS=y\n{config}")
    return kdir


VERSIONED_ENV = {
    "STUB_SECOND_EXPORT": "1",
    "STUB_LIBRARY_UNDEFINED": "printk",
    "STUB_UNDEFINED": "printk kmodcov_register llvm_gcda_start_file",
}


def run_versioned(tree: Path, *extra: str, env: dict | None = None):
    base = dict(VERSIONED_ENV)
    if (tree / "linux" / "include" / "linux" / "export-internal.h").exists():
        # The stand-in writes an export record for kmodcov_register only.
        base["STUB_UNDEFINED"] = "printk kmodcov_register"
    return run(tree, *extra, env={**base, **(env or {})})


def library_crc(sym: str) -> str:

    return f"0x{zlib.crc32(f'{sym}:2'.encode()) or 1:08x}"


def version_table(text: str, section: str = "__versions") -> list[tuple[str, str]]:
    """The (CRC, symbol) entries of a descriptor's table, in order."""

    start = text.index(f'section("{section}")')
    body = text[start : text.index("};", start)]
    return re.findall(r'\{ (0x[0-9a-f]{8}), "([^"]+)" \}', body)


@pytest.mark.parametrize(
    ("shape", "layout"),
    [
        ("2.6.16", "struct_module"),
        ("2.6.25", "struct_module"),
        ("namespace-third", "module_layout"),
    ],
)
def test_each_module_versions_every_undefined_symbol_and_the_layout_symbol(tree, shape, layout):
    make_versioned(tree, shape)
    result = run_versioned(tree)
    assert result.returncode == 0, result.stderr
    library = descriptor(tree, "otto_kmodcov/otto_kmodcov.mod.c")
    assert version_table(library) == [
        (KERNEL_CRCS[layout], layout), (KERNEL_CRCS["printk"], "printk"),
    ]  # fmt: skip
    consumer = descriptor(tree, "mymodule/mymodule.mod.c")
    assert version_table(consumer) == [
        (KERNEL_CRCS[layout], layout),
        (library_crc("kmodcov_register"), "kmodcov_register"),
        (library_crc("llvm_gcda_start_file"), "llvm_gcda_start_file"),
        (KERNEL_CRCS["printk"], "printk"),
    ]


@pytest.mark.parametrize(("era", "word"), [("2.6.32", "x86_64"), ("5.15-i386", "i386")])
def test_a_version_entry_is_declared_with_the_word_size_left_to_the_compiler(tree, era, word):
    # One declaration for either word size; that it is 64 bytes on each is
    # compiled in test_the_emitted_entry_is_64_bytes.
    kdir = make_era(tree, era)
    (kdir / "Module.symvers").write_text(
        era_rows(era, [("0x1b7d4074", "printk"), ("0x6ee667d7", "module_layout")])
    )
    configure(kdir, "CONFIG_MODVERSIONS=y\n")
    assert run_versioned(tree).returncode == 0
    for name in ("otto_kmodcov/otto_kmodcov.mod.c", "mymodule/mymodule.mod.c"):
        text = descriptor(tree, name)
        assert (
            "static const struct { unsigned long crc; char name[64 - sizeof(unsigned long)]; }"
        ) in text, word
        assert next(sym for _, sym in version_table(text)) == "module_layout"


def test_a_versioned_tree_without_module_symvers_is_refused(tree):
    kdir = make_versioned(tree, "2.6.32")
    (kdir / "Module.symvers").unlink()
    (kdir / "System.map").write_text("")
    result = run_versioned(tree)
    assert result.returncode == 2
    assert f"build.sh: {kdir} has CONFIG_MODVERSIONS but no Module.symvers" in result.stderr
    assert not (tree / "calls.log").exists()


def test_the_consumer_takes_the_crcs_of_the_library_this_run_builds_by_default(tree):
    make_versioned(tree, "2.6.32")
    result = run(tree, env=VERSIONED_ENV)
    assert result.returncode == 0, result.stderr
    table = {sym: crc for crc, sym in version_table(descriptor(tree, "mymodule/mymodule.mod.c"))}
    assert table["kmodcov_register"] == library_crc("kmodcov_register")


def test_a_symbol_with_no_crc_is_an_error_naming_it(tree):
    make_versioned(tree, "2.6.32")
    result = run_versioned(tree, env={"STUB_UNDEFINED": "printk kmodcov_register no_such_crc"})
    assert result.returncode == 1
    assert "no CRC for no_such_crc" in result.stderr


@pytest.mark.parametrize("shape", ["2.6.16", "2.6.25", "2.6.32", "namespace-third", "5.15"])
def test_the_library_s_module_symvers_takes_the_tree_s_columns(tree, shape):
    make_versioned(tree, shape)
    assert run_versioned(tree).returncode == 0
    written = (tree / "build" / "Module.symvers").read_text()
    assert written == "".join(
        symvers_row(shape, library_crc(sym), sym, "otto_kmodcov", kind)
        for sym, kind in (
            ("kmodcov_register", "EXPORT_SYMBOL_GPL"),
            ("llvm_gcda_start_file", "EXPORT_SYMBOL"),
        )
    )


def test_the_library_s_module_symvers_feeds_a_consumer_with_equal_crcs(tree):
    make_versioned(tree, "5.15")
    assert run_versioned(tree).returncode == 0
    resident = tree / "resident.symvers"
    resident.write_bytes((tree / "build" / "Module.symvers").read_bytes())
    shutil.rmtree(tree / "build")
    result = run(tree, "--library-symvers", "resident.symvers", env=VERSIONED_ENV)
    assert result.returncode == 0, result.stderr
    table = {sym: crc for crc, sym in version_table(descriptor(tree, "mymodule/mymodule.mod.c"))}
    for sym in ("kmodcov_register", "llvm_gcda_start_file"):
        assert table[sym] == library_crc(sym)


def test_a_stale_library_symvers_is_refused(tree):
    make_versioned(tree, "5.15")
    (tree / "resident.symvers").write_text(
        "0x12345678\tkmodcov_register\t/lib/otto_kmodcov\tEXPORT_SYMBOL_GPL\t\n"
    )
    result = run(tree, "--library-symvers", "resident.symvers", env=VERSIONED_ENV)
    assert result.returncode == 1
    assert "gives kmodcov_register the CRC 0x12345678" in result.stderr
    assert "(a library built by kbuild, or for another interface)" in result.stderr


def library_link(tree: Path) -> list[str]:
    return next(c for c in calls(tree, "ld") if c[c.index("-o") + 1].endswith("otto_kmodcov.ko"))


@pytest.mark.parametrize("shape", ["2.6.16", "2.6.32", "5.15"])
def test_up_to_5_18_the_library_s_crcs_are_linker_defined_symbols(tree, shape):
    make_versioned(tree, shape)
    assert run_versioned(tree).returncode == 0
    args = library_link(tree)
    defined = [args[i + 1] for i, a in enumerate(args) if a == "--defsym"]
    assert defined == [
        f"__crc_kmodcov_register={library_crc('kmodcov_register')}",
        f"__crc_llvm_gcda_start_file={library_crc('llvm_gcda_start_file')}",
    ]
    assert "__crc_" not in descriptor(tree, "otto_kmodcov/otto_kmodcov.mod.c")


def test_relative_crcs_are_objects_in_the_library_s_descriptor(tree):
    make_versioned(tree, "5.15", "CONFIG_MODULE_REL_CRCS=y\n")
    assert run_versioned(tree).returncode == 0
    assert "--defsym" not in library_link(tree)
    text = descriptor(tree, "otto_kmodcov/otto_kmodcov.mod.c")
    for sym in ("kmodcov_register", "llvm_gcda_start_file"):
        assert f"__crc_{sym}:\\n.long {library_crc(sym)}" in text


def test_from_5_19_the_library_s_descriptor_carries_its_crcs(tree):
    make_versioned(tree, "6.17")
    assert run_versioned(tree).returncode == 0
    assert "--defsym" not in library_link(tree)
    lines = descriptor(tree, "otto_kmodcov/otto_kmodcov.mod.c").splitlines()
    assert lines.count("#include <linux/export-internal.h>") == 1
    ksymtab = lines.index('KSYMTAB_FUNC(kmodcov_register, "_gpl", "");')
    crc = lines.index(f'SYMBOL_CRC(kmodcov_register, {library_crc("kmodcov_register")}, "_gpl");')
    assert ksymtab < crc
    written = (tree / "build" / "Module.symvers").read_text()
    assert written == symvers_row(
        "6.17", library_crc("kmodcov_register"), "kmodcov_register", "otto_kmodcov",
        "EXPORT_SYMBOL_GPL",
    )  # fmt: skip


def test_extended_versions_follow_the_tree_s_configuration(tree):
    make_versioned(
        tree, "6.17", "CONFIG_EXTENDED_MODVERSIONS=y\n# CONFIG_BASIC_MODVERSIONS is not set\n"
    )
    assert run_versioned(tree).returncode == 0
    text = descriptor(tree, "mymodule/mymodule.mod.c")
    assert 'section("__versions")' not in text
    syms = ["module_layout", "kmodcov_register", "printk"]
    crcs = [KERNEL_CRCS["module_layout"], library_crc("kmodcov_register"), KERNEL_CRCS["printk"]]
    assert "".join(f"\t{c},\n" for c in crcs) in text
    assert "".join(f'\t"{s}\\0"\n' for s in syms) in text


def test_both_tables_where_the_tree_has_both(tree):
    make_versioned(tree, "6.17", "CONFIG_EXTENDED_MODVERSIONS=y\nCONFIG_BASIC_MODVERSIONS=y\n")
    assert run_versioned(tree).returncode == 0
    text = descriptor(tree, "mymodule/mymodule.mod.c")
    assert len(version_table(text)) == 3
    assert 'section("__version_ext_crcs")' in text


def test_weak_crc_references_are_not_undefined_exports(tree):
    make_versioned(tree, "2.6.32")
    result = run_versioned(tree, env={"STUB_LIBRARY_WEAK": "__crc_kmodcov_register"})
    assert result.returncode == 0, result.stderr


def snapshot(tree: Path) -> dict[str, object]:
    build = tree / "build"
    return {
        "library": descriptor(tree, "otto_kmodcov/otto_kmodcov.mod.c"),
        "consumer": descriptor(tree, "mymodule/mymodule.mod.c"),
        "symvers": (build / "Module.symvers").read_text(),
        "link": library_link(tree),
    }


def with_aid(tree: Path, *aid: str) -> tuple[dict, dict]:
    """The run's outputs without and with a test aid."""

    assert run_versioned(tree).returncode == 0
    before = snapshot(tree)
    shutil.rmtree(tree / "build")
    (tree / "calls.log").unlink()
    result = run_versioned(tree, *aid)
    assert result.returncode == 0, result.stderr
    return before, snapshot(tree)


def changed(before: dict, after: dict) -> set[str]:
    return {key for key in before if before[key] != after[key]}


def test_no_versions_leaves_out_both_tables_and_nothing_else(tree):
    make_versioned(tree, "2.6.32")
    before, after = with_aid(tree, "--no-versions")
    assert changed(before, after) == {"library", "consumer"}
    for key in ("library", "consumer"):
        assert "__versions" not in after[key]
        assert (
            after[key]
            == before[key][: before[key].index("\nstatic const struct { unsigned")] + "\n"
        )


def test_drop_version_leaves_out_that_entry_and_nothing_else(tree):
    make_versioned(tree, "2.6.32")
    before, after = with_aid(tree, "--drop-version", "printk")
    assert changed(before, after) == {"library", "consumer"}
    for key in ("library", "consumer"):
        entry = f'  {{ {KERNEL_CRCS["printk"]}, "printk" }},\n'
        assert after[key] == before[key].replace(entry, "")


def test_break_version_changes_that_crc_and_nothing_else(tree):
    make_versioned(tree, "2.6.32")
    before, after = with_aid(tree, "--break-version", "kmodcov_register")
    assert changed(before, after) == {"consumer"}
    good = {s: c for c, s in version_table(before["consumer"])}
    bad = {s: c for c, s in version_table(after["consumer"])}
    assert [s for s in good if good[s] != bad[s]] == ["kmodcov_register"]
    assert bad["kmodcov_register"] not in ("0x00000000", good["kmodcov_register"])


@pytest.mark.parametrize("shape", ["2.6.32", "6.17"])
def test_no_export_crcs_leaves_the_library_s_exports_unversioned_and_nothing_else(tree, shape):
    make_versioned(tree, shape)
    before, after = with_aid(tree, "--no-export-crcs")
    if shape == "6.17":
        assert changed(before, after) == {"library"}
        assert "SYMBOL_CRC" not in after["library"]
    else:
        assert changed(before, after) == {"link"}
        assert "--defsym" not in after["link"]


# --- What the built modules hold is read back and checked.


@pytest.mark.parametrize(
    ("shape", "config"),
    [("2.6.32", ""), ("5.15", "CONFIG_MODULE_REL_CRCS=y\n"), ("6.17", "")],
)
@pytest.mark.parametrize(
    ("held", "message"),
    [
        ("0x00000000", "the export kmodcov_register has the CRC 0x00000000, not"),
        ("0x12345678", "the export kmodcov_register has the CRC 0x12345678, not"),
        ("none", "the export kmodcov_register has no CRC"),
    ],
)
def test_a_library_whose_built_crc_is_not_the_one_intended_is_refused(
    tree, shape, config, held, message
):
    make_versioned(tree, shape, config)
    assert run_versioned(tree).returncode == 0
    shutil.rmtree(tree / "build")
    result = run_versioned(tree, env={"STUB_CRC_OVERRIDE": f"kmodcov_register={held}"})
    assert result.returncode == 1
    assert f"otto_kmodcov.ko: {message}" in result.stderr


@pytest.mark.parametrize("shape", ["2.6.32", "5.15-i386"])
def test_a_consumer_whose_built_entry_is_not_the_library_s_crc_is_refused(tree, shape):
    if shape == "5.15-i386":
        kdir = make_era(tree, shape)
        (kdir / "Module.symvers").write_text(
            "0x1b7d4074\tprintk\tvmlinux\tEXPORT_SYMBOL\t\n"
            "0x6ee667d7\tmodule_layout\tvmlinux\tEXPORT_SYMBOL\t\n"
        )
        configure(kdir, "CONFIG_MODVERSIONS=y\n")
    else:
        make_versioned(tree, shape)
    assert run_versioned(tree).returncode == 0
    shutil.rmtree(tree / "build")
    result = run_versioned(tree, env={"STUB_VERSION_OVERRIDE": "kmodcov_register=0x11111111"})
    assert result.returncode == 1
    assert (
        "mymodule.ko: the version entry for kmodcov_register is 0x11111111, but otto_kmodcov's "
        f"CRC is {library_crc('kmodcov_register')}"
    ) in result.stderr


def test_a_consumer_with_only_extended_tables_is_read_back(tree):
    make_versioned(
        tree, "6.17", "CONFIG_EXTENDED_MODVERSIONS=y\n# CONFIG_BASIC_MODVERSIONS is not set\n"
    )
    assert run_versioned(tree).returncode == 0
    shutil.rmtree(tree / "build")
    result = run_versioned(tree, env={"STUB_VERSION_OVERRIDE": "kmodcov_register=0x11111111"})
    assert result.returncode == 1
    assert "the version entry for kmodcov_register is 0x11111111" in result.stderr


@pytest.mark.parametrize(
    "aid", [["--drop-version", "kmodcov_register"], ["--break-version", "kmodcov_register"]]
)
def test_the_read_back_skips_what_a_test_aid_defeats(tree, aid):
    make_versioned(tree, "2.6.32")
    result = run_versioned(tree, *aid)
    assert result.returncode == 0, result.stderr


def test_no_section_symbol_is_taken_for_an_export(tree):
    """__ksymtab_strings is the section of export names, not an export named strings."""
    make_versioned(tree, "2.6.32")
    assert run_versioned(tree).returncode == 0
    assert "strings" not in (tree / "build" / "Module.symvers").read_text()
    assert "__crc_strings" not in " ".join(library_link(tree))


def test_no_export_crcs_renames_the_crc_tables_away_after_the_last_link(tree):
    make_versioned(tree, "2.6.32")
    result = run_versioned(tree, "--no-export-crcs")
    assert result.returncode == 0, result.stderr
    ko = str(tree / "build" / "otto_kmodcov.ko")
    log = logged(tree)
    renames = [c for c in log if c[0] == "objcopy"]
    assert renames == [
        [
            "objcopy", "--rename-section", "__kcrctab=.no_kcrctab",
            "--rename-section", "__kcrctab_gpl=.no_kcrctab_gpl", ko,
        ]
    ]  # fmt: skip
    link = next(i for i, c in enumerate(log) if c[0] == "ld" and ko in c)
    assert link < log.index(renames[0]) < log.index(["plt32_to_pc32.py", ko])


def test_no_export_crcs_where_the_descriptor_carries_them_emits_none(tree):
    make_versioned(tree, "6.17")
    assert run_versioned(tree, "--no-export-crcs").returncode == 0
    assert not [c for c in logged(tree) if c[0] == "objcopy"]
    assert "SYMBOL_CRC" not in descriptor(tree, "otto_kmodcov/otto_kmodcov.mod.c")


def test_objcopy_runs_only_for_the_test_aid(tree):
    make_versioned(tree, "2.6.32")
    assert run_versioned(tree).returncode == 0
    assert not [c for c in logged(tree) if c[0] == "objcopy"]


def test_no_versions_needs_no_crcs(tree):
    make_versioned(tree, "2.6.32")
    result = run(
        tree,
        "--no-versions",
        env={**VERSIONED_ENV, "STUB_UNDEFINED": "printk kmodcov_register no_such_crc"},
    )
    # The modpost-like check still wants every import exported.
    assert "no CRC" not in result.stderr
    assert "no_such_crc in mymodule.ko is exported by neither" in result.stderr


def long_name(length: int) -> str:
    return ("long_symbol_" + "x" * length)[:length]


@pytest.mark.parametrize(("era", "longest"), [("2.6.32", 55), ("5.15-i386", 59)])
def test_a_name_too_long_for_a_version_entry_is_refused(tree, era, longest):
    kdir = make_era(tree, era)
    names = (long_name(longest), long_name(longest + 1))
    (kdir / "Module.symvers").write_text(
        era_rows(
            era,
            [("0x6ee667d7", "module_layout"), ("0x1b7d4074", "printk")]
            + [(f"0x0000000{i + 2}", n) for i, n in enumerate(names)],
        )
    )
    configure(kdir, "CONFIG_MODVERSIONS=y\n")
    assert run_versioned(tree, env={"STUB_UNDEFINED": names[0]}).returncode == 0
    shutil.rmtree(tree / "build")
    result = run_versioned(tree, env={"STUB_UNDEFINED": names[1]})
    assert result.returncode == 1
    assert f"the symbol {names[1]} (taken by mymodule) is longer than a version entry holds" in (
        result.stderr
    )


def test_a_long_name_goes_only_into_the_extended_tables(tree):
    kdir = make_versioned(
        tree, "6.17", "CONFIG_EXTENDED_MODVERSIONS=y\nCONFIG_BASIC_MODVERSIONS=y\n"
    )
    name = long_name(56)
    with (kdir / "Module.symvers").open("a") as f:
        f.write(f"0x00000002\t{name}\tvmlinux\tEXPORT_SYMBOL\t\n")
    result = run_versioned(tree, env={"STUB_UNDEFINED": f"printk kmodcov_register {name}"})
    assert result.returncode == 0, result.stderr
    text = descriptor(tree, "mymodule/mymodule.mod.c")
    assert name not in [sym for _, sym in version_table(text)]
    assert f'\t"{name}\\0"\n' in text


def test_intermediate_files_stay_in_the_module_directories(tree):
    make_versioned(tree, "2.6.32")
    result = run_versioned(tree, env={"STUB_UNDEFINED": "printk kmodcov_register no_such_crc"})
    assert result.returncode == 1
    top = {p.name for p in (tree / "build").iterdir() if p.is_file()}
    assert top == {"otto_kmodcov.ko", "Module.symvers"}
    shutil.rmtree(tree / "build")
    assert run_versioned(tree).returncode == 0
    top = {p.name for p in (tree / "build").iterdir() if p.is_file()}
    assert top == {
        "otto_kmodcov.ko", "mymodule.ko", "Module.symvers", "kernel.exports",
        "otto_kmodcov.exports",
    }  # fmt: skip


def test_a_library_export_the_kernel_also_exports_is_refused(tree):
    kdir = make_versioned(tree, "2.6.32")
    with (kdir / "Module.symvers").open("a") as f:
        f.write("0x00000005\tkmodcov_register\tvmlinux\tEXPORT_SYMBOL\n")
    result = run_versioned(tree)
    assert result.returncode == 1
    assert f"otto_kmodcov exports kmodcov_register, which {kdir}/Module.symvers already lists" in (
        result.stderr
    )


def test_a_symbol_name_that_is_no_identifier_is_refused(tree):
    make_versioned(tree, "2.6.32")
    result = run_versioned(tree, env={"STUB_UNDEFINED": 'printk bad"name'})
    assert result.returncode == 1
    assert "refusing the symbol name 'bad\"name' (taken by mymodule): not an identifier" in (
        result.stderr
    )


# --- The script's CRC-32, run on its own.


def script_crc32(text: bytes) -> str:
    pattern = re.compile(r"^crc32\(\) \{.*?^\}$", re.MULTILINE | re.DOTALL)
    function = pattern.search(SCRIPT.read_text()).group(0)
    result = subprocess.run(
        ["bash", "-c", f'{function}\ncrc32 "$1"', "crc32", os.fsdecode(text)],
        capture_output=True,
        check=True,
    )
    return result.stdout.decode()


def test_the_script_s_crc32_is_zlib_s():
    for text in (b"kmodcov_register:0.23.0:2", b"llvm_gcda_emit_arcs:0.23.0.dev4+g1a2b:2"):
        assert script_crc32(text) == f"0x{zlib.crc32(text):08x}"


def crc32_table() -> list[int]:
    table = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0xEDB88320 if c & 1 else c >> 1
        table.append(c)
    return table


def forge_zero(prefix: bytes) -> bytes:
    """Four bytes that, appended to *prefix*, give a CRC-32 of 0."""
    table = crc32_table()
    by_top = {t >> 24: i for i, t in enumerate(table)}
    register = zlib.crc32(prefix) ^ 0xFFFFFFFF
    want, indices = 0xFFFFFFFF, []
    for _ in range(4):
        i = by_top[want >> 24]
        indices.append(i)
        want = ((want ^ table[i]) << 8) & 0xFFFFFFFF
    suffix = b""
    for i in reversed(indices):
        suffix += bytes([(register ^ i) & 0xFF])
        register = (register >> 8) ^ table[i]
    return suffix


def test_a_crc_of_zero_becomes_one():
    for n in range(1000):
        text = f"zero{n}:".encode()
        text += forge_zero(text)
        if b"\0" not in text:
            break
    assert zlib.crc32(text) == 0
    assert script_crc32(text) == "0x00000001"


@pytest.mark.parametrize("bits", [64, 32])
def test_the_emitted_entry_is_64_bytes(tree, bits):
    cc = shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")
    if cc is None:
        pytest.skip("no host C compiler")
    flags = ["-m32"] if bits == 32 else []
    probe = subprocess.run(
        [cc, *flags, "-fsyntax-only", "-x", "c", "-"],
        input=b"int x;\n",
        capture_output=True,
        check=False,
    )
    if probe.returncode != 0:
        pytest.skip(f"{cc} cannot build {bits}-bit code")
    make_versioned(tree, "2.6.32")
    assert run_versioned(tree).returncode == 0
    text = descriptor(tree, "mymodule/mymodule.mod.c")
    body = re.search(r"static const struct (\{[^}]*\}) ____versions", text).group(1)
    unit = f'struct entry {body};\n_Static_assert(sizeof(struct entry) == 64, "entry size");\n'
    result = subprocess.run(
        [cc, *flags, "-fsyntax-only", "-x", "c", "-"],
        input=unit.encode(),
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr.decode()


# --- Which objcopy the test aid runs.


def objcopy_used(tree: Path, clang: str, env: dict) -> str:
    """Build with --no-export-crcs and the compiler at tools/<clang>; the objcopy run."""
    tools = tree / "tools"
    if clang != "clang":
        shutil.copy(tools / "clang", tools / clang)
    args = [
        "--clang", str(tools / clang), "--ld", str(tools / "ld"), "--kdir", "linux",
        "--lib", "lib", "--demo", "my module", "--name", "mymodule", "--out", "build",
        "--no-export-crcs",
    ]  # fmt: skip
    path = f"{tools}{os.pathsep}{os.environ['PATH']}"
    result = run(tree, args=args, env={**VERSIONED_ENV, "PATH": path, **env})
    assert result.returncode == 0, result.stderr
    used = [c[0] for c in logged(tree) if "--rename-section" in c]
    assert len(used) == 1
    return used[0]


def sibling(tree: Path, name: str) -> None:
    shutil.copy(tree / "tools" / "clang", tree / "tools" / name)


def test_the_objcopy_beside_clang_is_the_default(tree):
    make_versioned(tree, "2.6.32")
    sibling(tree, "llvm-objcopy")
    assert objcopy_used(tree, "clang", {"OBJCOPY": ""}) == "llvm-objcopy"


def test_a_versioned_clang_takes_the_objcopy_of_its_version(tree):
    make_versioned(tree, "2.6.32")
    sibling(tree, "llvm-objcopy")
    sibling(tree, "llvm-objcopy-21")
    assert objcopy_used(tree, "clang-21", {"OBJCOPY": ""}) == "llvm-objcopy-21"


def test_without_an_objcopy_beside_clang_objcopy_is_run(tree):
    make_versioned(tree, "2.6.32")
    assert objcopy_used(tree, "clang", {"OBJCOPY": ""}) == "objcopy"


def test_objcopy_given_wins(tree):
    make_versioned(tree, "2.6.32")
    sibling(tree, "llvm-objcopy")
    sibling(tree, "my-objcopy")
    assert objcopy_used(tree, "clang", {"OBJCOPY": str(tree / "tools" / "my-objcopy")}) == (
        "my-objcopy"
    )


def test_a_failing_objcopy_is_named_with_the_way_out(tree):
    make_versioned(tree, "2.6.32")
    failing = tree / "tools" / "bad-objcopy"
    failing.write_text("#!/bin/sh\nexit 1\n")
    failing.chmod(0o755)
    result = run_versioned(tree, "--no-export-crcs", env={"OBJCOPY": str(failing)})
    assert result.returncode == 1
    assert f"{failing} could not rename otto_kmodcov.ko's CRC tables; set OBJCOPY" in (
        result.stderr
    )


# --- A resident library's Module.symvers, given or at the output path.


def test_a_leftover_output_symvers_is_overwritten_when_none_is_given(tree):
    make_versioned(tree, "5.15")
    (tree / "build").mkdir()
    leftover = "0x12345678\tkmodcov_register\totto_kmodcov\tEXPORT_SYMBOL_GPL\t\n"
    (tree / "build" / "Module.symvers").write_text(leftover)
    result = run_versioned(tree)
    assert result.returncode == 0, result.stderr
    assert library_crc("kmodcov_register") in (tree / "build" / "Module.symvers").read_text()


GIVEN_OUTPUT = ["--library-symvers", "build/Module.symvers"]


@pytest.mark.parametrize(
    ("resident", "message"),
    [
        ("", "lists no CRC for kmodcov_register"),
        ("0x12345678\tkmodcov_register\totto_kmodcov\tEXPORT_SYMBOL_GPL\t\n", "the CRC 0x12345678"),
        ("RESIDENT_ONE", "lists no CRC for llvm_gcda_start_file"),
    ],
    ids=["empty", "differing", "missing-one-export"],
)
def test_a_given_library_symvers_that_does_not_match_is_refused_and_kept(tree, resident, message):
    make_versioned(tree, "5.15")
    if resident == "RESIDENT_ONE":
        resident = symvers_row(
            "5.15", library_crc("kmodcov_register"), "kmodcov_register", "otto_kmodcov",
            "EXPORT_SYMBOL_GPL",
        )  # fmt: skip
    (tree / "build").mkdir()
    (tree / "build" / "Module.symvers").write_text(resident)
    result = run_versioned(tree, *GIVEN_OUTPUT)
    assert result.returncode == 1
    assert message in result.stderr
    assert (tree / "build" / "Module.symvers").read_text() == resident


def test_a_given_library_symvers_that_matches_is_accepted(tree):
    make_versioned(tree, "5.15")
    assert run_versioned(tree).returncode == 0
    (tree / "calls.log").unlink()
    result = run_versioned(tree, *GIVEN_OUTPUT)
    assert result.returncode == 0, result.stderr


def test_a_given_output_symvers_that_does_not_exist_yet_is_refused(tree):
    make_versioned(tree, "5.15")
    result = run_versioned(tree, *GIVEN_OUTPUT)
    assert result.returncode == 2
    assert "build/Module.symvers: no such file" in result.stderr
    assert not (tree / "calls.log").exists()


def test_the_differing_crc_refusal_says_it_once(tree):
    make_versioned(tree, "5.15")
    (tree / "resident.symvers").write_text(
        "0x12345678\tkmodcov_register\t/lib/otto_kmodcov\tEXPORT_SYMBOL_GPL\t\n"
    )
    result = run(tree, "--library-symvers", "resident.symvers", env=VERSIONED_ENV)
    assert (
        "gives kmodcov_register the CRC 0x12345678; this run's library has "
        f"{library_crc('kmodcov_register')} (a library built by kbuild, or for another interface)"
    ) in result.stderr


def test_a_missing_library_symvers_is_refused_before_anything_is_built(tree):
    make_versioned(tree, "5.15")
    result = run(tree, "--library-symvers", "nowhere.symvers", env=VERSIONED_ENV)
    assert result.returncode == 2
    assert "--library-symvers" in result.stderr
    assert "nowhere.symvers: no such file" in result.stderr
    assert not (tree / "calls.log").exists()


def test_a_library_symvers_on_an_unversioned_tree_is_ignored(tree):
    result = run(tree, "--library-symvers", "nowhere.symvers")
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "aid",
    [
        ["--no-versions"],
        ["--drop-version", "printk"],
        ["--break-version", "printk"],
        ["--no-export-crcs"],
    ],
)
def test_a_test_aid_on_an_unversioned_tree_is_an_error(tree, aid):
    result = run(tree, *aid)
    assert result.returncode == 2
    assert f"{aid[0]}: the aid needs a tree with CONFIG_MODVERSIONS" in result.stderr
    assert not (tree / "calls.log").exists()


def test_the_synopsis_keeps_the_test_aids_apart():
    synopsis = [line for line in SCRIPT.read_text().splitlines()[:30] if "--" in line]
    aids = ("--no-versions", "--drop-version", "--break-version", "--no-export-crcs")
    for line in synopsis:
        if any(a in line for a in aids):
            assert "test aid" in line, line
            assert "--library-symvers" not in line, line


# --- What each module takes from elsewhere.


def test_a_local_definition_does_not_hide_another_unit_s_import(tree):
    kdir = make_versioned(tree, "2.6.32")
    with (kdir / "Module.symvers").open("a") as f:
        f.write("0x00000007\tfoo\tvmlinux\tEXPORT_SYMBOL\n")
    extra = {"main.o": ["0000000000000000 t foo"], "parse.o": ["U foo"]}
    result = run_versioned(tree, env={"STUB_NM_EXTRA": json.dumps(extra)})
    assert result.returncode == 0, result.stderr
    table = {s: c for c, s in version_table(descriptor(tree, "mymodule/mymodule.mod.c"))}
    assert table["foo"] == "0x00000007"


def test_a_weak_import_the_kernel_exports_gets_an_entry(tree):
    kdir = make_versioned(tree, "2.6.32")
    with (kdir / "Module.symvers").open("a") as f:
        f.write("0x00000008\tbar\tvmlinux\tEXPORT_SYMBOL\n")
    extra = {"main.o": ["w bar"], "mymodule.ko": ["w bar"]}
    result = run_versioned(tree, env={"STUB_NM_EXTRA": json.dumps(extra)})
    assert result.returncode == 0, result.stderr
    table = {s: c for c, s in version_table(descriptor(tree, "mymodule/mymodule.mod.c"))}
    assert table["bar"] == "0x00000008"


def test_a_weak_import_nobody_exports_gets_no_entry_and_no_error(tree):
    make_versioned(tree, "2.6.32")
    extra = {
        "main.o": ["w baz", "w __crc_kmodcov_register"],
        "mymodule.ko": ["w baz", "w __crc_kmodcov_register"],
    }
    result = run_versioned(tree, env={"STUB_NM_EXTRA": json.dumps(extra)})
    assert result.returncode == 0, result.stderr
    syms = [s for _, s in version_table(descriptor(tree, "mymodule/mymodule.mod.c"))]
    assert "baz" not in syms
    assert "__crc_kmodcov_register" not in syms


# --- The loader reads the extended tables alone where they are present.


BOTH_TABLES = "CONFIG_EXTENDED_MODVERSIONS=y\nCONFIG_BASIC_MODVERSIONS=y\n"


def test_a_wrong_extended_crc_beside_a_right_basic_one_is_refused(tree):
    make_versioned(tree, "6.17", BOTH_TABLES)
    result = run_versioned(tree, env={"STUB_EXT_VERSION_OVERRIDE": "kmodcov_register=0x11111111"})
    assert result.returncode == 1
    assert "the version entry for kmodcov_register is 0x11111111" in result.stderr


def test_a_missing_extended_entry_beside_a_basic_one_is_refused(tree):
    make_versioned(tree, "6.17", BOTH_TABLES)
    result = run_versioned(tree, env={"STUB_EXT_VERSION_OVERRIDE": "kmodcov_register=none"})
    assert result.returncode == 1
    assert "mymodule.ko: no version entry for kmodcov_register" in result.stderr


# --- The library's CRC tables are where the loader reads them.


@pytest.mark.parametrize(
    ("shape", "config"), [("2.6.32", ""), ("5.15", "CONFIG_MODULE_REL_CRCS=y\n"), ("6.17", "")]
)
def test_a_library_without_its_crc_tables_is_refused(tree, shape, config):
    make_versioned(tree, shape, config)
    result = run_versioned(tree, env={"STUB_KCRCTAB": "renamed"})
    assert result.returncode == 1
    assert re.search(
        r"otto_kmodcov\.ko: 1 EXPORT_SYMBOL(_GPL)? export\(s\) but no __kcrctab", result.stderr
    )


@pytest.mark.parametrize(
    ("shape", "config", "width"),
    [
        ("2.6.32", "", 8),
        ("5.15", "", 4),
        ("5.15", "CONFIG_MODULE_REL_CRCS=y\n", 4),
        ("6.17", "", 4),
    ],
)
@pytest.mark.parametrize(("damage", "factor"), [("half", 0.5), ("double", 2)])
def test_a_library_crc_table_of_the_wrong_size_is_refused(
    tree, shape, config, width, damage, factor
):
    make_versioned(tree, shape, config)
    assert run_versioned(tree).returncode == 0
    shutil.rmtree(tree / "build")
    result = run_versioned(tree, env={"STUB_KCRCTAB": damage})
    assert result.returncode == 1
    assert (
        f"otto_kmodcov.ko: __kcrctab_gpl holds {int(width * factor)} bytes, not {width}"
    ) in result.stderr


def test_an_i386_absolute_era_table_takes_4_byte_entries(tree):
    kdir = make_era(tree, "5.15-i386")
    (kdir / "Module.symvers").write_text(
        era_rows("5.15-i386", [("0x1b7d4074", "printk"), ("0x6ee667d7", "module_layout")])
    )
    configure(kdir, "CONFIG_MODVERSIONS=y\n")
    assert run_versioned(tree).returncode == 0
    shutil.rmtree(tree / "build")
    result = run_versioned(tree, env={"STUB_KCRCTAB": "double"})
    assert "__kcrctab_gpl holds 8 bytes, not 4" in result.stderr


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        ("extra-name", "more than 2 names"),
        ("two-extra-nuls", "more than 2 names"),
        ("short", "fewer than 2 names"),
        ("duplicate", "twice"),
        ("ragged", "is not a whole number of CRCs"),
    ],
)
def test_damaged_extended_tables_are_refused(tree, damage, message):
    make_versioned(tree, "6.17", "CONFIG_EXTENDED_MODVERSIONS=y\nCONFIG_BASIC_MODVERSIONS=y\n")
    result = run_versioned(
        tree, env={"STUB_EXT_DAMAGE": damage, "STUB_UNDEFINED": "kmodcov_register"}
    )
    assert result.returncode == 1
    assert message in result.stderr


def test_a_config_with_crlf_lines_agrees_with_its_autoconf(tree):
    kdir = make_versioned(tree, "2.6.32")
    (kdir / ".config").write_bytes(b"CONFIG_MODVERSIONS=y\r\n")
    result = run_versioned(tree)
    assert result.returncode == 0, result.stderr
    assert 'section("__versions")' in descriptor(tree, "mymodule/mymodule.mod.c")


def test_a_weak_import_resolves_through_a_tree_path_with_a_space(tree):
    kdir = make_versioned(tree, "2.6.32")
    with (kdir / "Module.symvers").open("a") as f:
        f.write("0x00000008\tbar\tvmlinux\tEXPORT_SYMBOL\n")
    kdir.rename(tree / "my linux")
    tools = tree / "tools"
    args = [
        "--clang", str(tools / "clang"), "--ld", str(tools / "ld"), "--kdir", "my linux",
        "--lib", "lib", "--demo", "my module", "--name", "mymodule", "--out", "build",
    ]  # fmt: skip
    extra = {"main.o": ["w bar"], "mymodule.ko": ["w bar"]}
    env = {**VERSIONED_ENV, "STUB_NM_EXTRA": json.dumps(extra)}
    result = run(tree, args=args, env=env)
    assert result.returncode == 0, result.stderr
    assert ("0x00000008", "bar") in version_table(descriptor(tree, "mymodule/mymodule.mod.c"))


def test_an_import_the_built_module_has_no_entry_for_is_refused(tree):
    # A strong reference the link left that the descriptor's table does not hold.
    kdir = make_versioned(tree, "2.6.32")
    with (kdir / "Module.symvers").open("a") as f:
        f.write("0x00000009\tlate_import\tvmlinux\tEXPORT_SYMBOL\n")
    extra = {"mymodule.ko": ["U late_import"]}
    result = run_versioned(tree, env={"STUB_NM_EXTRA": json.dumps(extra)})
    assert result.returncode == 1
    assert "mymodule.ko: no version entry for late_import" in result.stderr


def test_a_descriptor_crc_outside_its_table_is_refused(tree):
    make_versioned(tree, "6.17")
    result = run_versioned(tree, env={"STUB_CRC_SECTION_OVERRIDE": "kmodcov_register=9"})
    assert result.returncode == 1
    assert "the CRC of kmodcov_register sits in __kcrctab, not __kcrctab_gpl" in result.stderr


def test_without_export_crcs_the_tables_are_not_checked(tree):
    make_versioned(tree, "2.6.32")
    result = run_versioned(tree, "--no-export-crcs", env={"STUB_KCRCTAB": "renamed"})
    assert result.returncode == 0, result.stderr


# --- Whether the tree is versioned: its .config, else its autoconf.h.


def test_a_tree_whose_config_and_autoconf_disagree_is_refused(tree):
    kdir = tree / "linux"
    (kdir / "Module.symvers").write_text("0x1b7d4074\tprintk\tvmlinux\n")
    (kdir / ".config").write_text("CONFIG_MODVERSIONS=y\n")
    result = run(tree, env=VERSIONED_ENV)
    assert result.returncode == 2
    assert "disagree about CONFIG_MODVERSIONS" in result.stderr
    assert not (tree / "calls.log").exists()


def test_a_tree_with_only_autoconf_is_versioned_by_it(tree):
    kdir = make_versioned(tree, "2.6.16")
    (kdir / ".config").unlink()
    result = run(tree, env=VERSIONED_ENV)
    assert result.returncode == 0, result.stderr
    assert 'section("__versions")' in descriptor(tree, "mymodule/mymodule.mod.c")


def test_a_bare_versioned_clang_on_the_path_takes_the_objcopy_beside_it(tree):
    make_versioned(tree, "2.6.32")
    sibling(tree, "llvm-objcopy-21")
    shutil.copy(tree / "tools" / "clang", tree / "tools" / "clang-21")
    args = [
        "--clang", "clang-21", "--ld", str(tree / "tools" / "ld"), "--kdir", "linux",
        "--lib", "lib", "--demo", "my module", "--name", "mymodule", "--out", "build",
        "--no-export-crcs",
    ]  # fmt: skip
    path = f"{tree / 'tools'}{os.pathsep}{os.environ['PATH']}"
    result = run(tree, args=args, env={**VERSIONED_ENV, "PATH": path, "OBJCOPY": ""})
    assert result.returncode == 0, result.stderr
    used = [c[0] for c in logged(tree) if "--rename-section" in c]
    assert used == ["llvm-objcopy-21"]


@pytest.mark.parametrize("shape", ["2.6.32", "6.17"])
def test_a_failing_nm_u_fails_the_build(tree, shape):
    make_versioned(tree, shape)
    result = run_versioned(tree, env={"STUB_NM_U_FAILS": "1"})
    assert result.returncode != 0
    assert "built " not in result.stdout


def test_a_failing_nm_u_fails_an_unversioned_build(tree):
    result = run(tree, env={"STUB_NM_U_FAILS": "1", "STUB_UNDEFINED": "printk"})
    assert result.returncode != 0
    assert "built " not in result.stdout


def test_an_empty_library_symvers_is_a_usage_error_on_a_versioned_tree(tree):
    make_versioned(tree, "2.6.32")
    result = run(tree, "--library-symvers", "", env=VERSIONED_ENV)
    assert result.returncode == 2
    assert "--library-symvers: an empty path" in result.stderr
    assert not (tree / "calls.log").exists()


def test_an_empty_library_symvers_is_ignored_on_an_unversioned_tree(tree):
    assert run(tree, "--library-symvers", "").returncode == 0


def test_a_crlf_config_and_autoconf_read_as_versioned(tree):
    kdir = make_versioned(tree, "2.6.32")
    (kdir / ".config").write_bytes(b"CONFIG_MODVERSIONS=y\r\n")
    autoconf = kdir / "include" / "linux" / "autoconf.h"
    autoconf.write_bytes(b"#define CONFIG_X86_64 1\r\n#define CONFIG_MODVERSIONS 1\r\n")
    result = run_versioned(tree)
    assert result.returncode == 0, result.stderr
    assert 'section("__versions")' in descriptor(tree, "mymodule/mymodule.mod.c")


def test_no_temporary_file_is_left_when_the_build_fails(tree):
    make_versioned(tree, "2.6.32")
    scratch = tree / "tmp"
    scratch.mkdir()
    result = run_versioned(tree, env={"STUB_NM_U_FAILS": "1", "TMPDIR": str(scratch)})
    assert result.returncode != 0
    assert list(scratch.iterdir()) == []
