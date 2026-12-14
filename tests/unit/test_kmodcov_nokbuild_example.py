"""The worked no-kbuild example (docs/examples/kmodcov-clang-nokbuild/build.sh) keeps the contract.

The script runs here with stand-in compiler, linker and nm commands that
record each command line and write the files it names, so what is checked is
what the script runs. Whether what it builds loads and counts is proven on
booted guests, not here.
"""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tests._fixtures.paths import CHECKOUT_ROOT

SCRIPT = CHECKOUT_ROOT / "docs" / "examples" / "kmodcov-clang-nokbuild" / "build.sh"

# One stand-in for clang, ld and nm. Each call appends its argv to $STUB_LOG.
# clang: writes -o (the library's kmodcov.o carries the version tag unless
# STUB_NO_TAG is set, followed by $STUB_PAD bytes of padding) and a .gcno
# beside it for coverage builds.
# ld: writes -o as the concatenation of its inputs.
# nm: `nm -u` prints $STUB_UNDEFINED for a consumer; plain nm prints the
# library's export.
STUB = """\
import json, os, sys
from pathlib import Path
tool, args = Path(sys.argv[0]).name, sys.argv[1:]
with open(os.environ["STUB_LOG"], "a") as log:
    log.write(json.dumps([tool, *args]) + "\\n")
if tool == "clang":
    if args == ["-print-resource-dir"]:
        print("/resource")
        sys.exit(0)
    out = Path(args[args.index("-o") + 1])
    tag = args[-1].endswith("/kmodcov.c") and not os.environ.get("STUB_NO_TAG")
    pad = b"x" * int(os.environ.get("STUB_PAD", "0"))
    out.write_bytes((b"\\0version=0.23.0+kmodcov2\\0" if tag else b"obj") + pad)
    if "-ftest-coverage" in args:
        out.with_suffix(".gcno").write_bytes(b"gcno")
elif tool == "ld":
    out = Path(args[args.index("-o") + 1])
    out.write_bytes(b"".join(Path(i).read_bytes() for i in args[args.index("-o") + 2:]))
elif tool == "nm":
    if args[0] == "-u":
        if Path(args[1]).name != "otto_kmodcov.ko":
            for sym in os.environ.get("STUB_UNDEFINED", "").split():
                print(f"                 U {sym}")
    else:
        print("0000000000000000 r __ksymtab_kmodcov_register")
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
    for name in ("clang", "ld", "nm"):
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


def run(tree: Path, *extra: str, env: dict | None = None, args: list | None = None):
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
        "PYTHON": sys.executable,
    }
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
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


def test_local_header_is_force_included_first(tree):
    (tree / "kmodcov_local.h").write_text("")
    assert run(tree, "--local", "kmodcov_local.h").returncode == 0
    for args in compiles(tree).values():
        assert args[args.index("-include") + 1] == str(tree / "kmodcov_local.h")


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
        f"neither {kdir}/include/asm-i386/mach-default nor {kdir}/include/asm-x86/mach-default "
        "exists: the 32-bit mode handles only trees with one of them"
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
