"""The pure logic of ``tests/e2e/cov/_project5_build.py``'s toolchain support.

No compiler runs here: the version probes and PATH lookups are patched, the
kernel config is a temporary file. What is asserted is the environment a
compiler name turns into, the staleness rule the toolchain stamp adds, and
the ``.init_array`` reader's parse of readelf's table.
"""

import functools
import json
import os
import struct
import subprocess
from pathlib import Path, PurePosixPath

import pytest
import tomli

from otto.host.product import gcov_prefix_strip
from tests._fixtures.labdata import tech1_document
from tests._fixtures.module_hosts import ModuleHosts
from tests.e2e.cov import _project5_build as helper
from tests.e2e.cov._kmod_assertions import DEMO2_TICK_LINE, DEMO_POLICY_SWITCH_LINE

pytestmark = pytest.mark.hostless

_GCC13_CONFIG = (
    "CONFIG_CC_IS_GCC=y\nCONFIG_GCC_VERSION=130300\nCONFIG_SHADOW_CALL_STACK=y\n"
    "CONFIG_INIT_STACK_ALL_ZERO=y\nCONFIG_ZERO_CALL_USED_REGS=y\n"
)


@pytest.fixture
def gcc13_kdir(tmp_path: Path) -> Path:
    (tmp_path / ".config").write_text(_GCC13_CONFIG)
    return tmp_path


@pytest.fixture
def compilers_present(monkeypatch) -> dict[str, str]:
    """Every compiler on PATH, every version probe answered, and NOTHING run.

    Returns the version table the arms fill -- ``compilers_present["gcc-9"] =
    "9.5.0"`` -- read by the patched :func:`helper.compiler_version_string`,
    which is the single seam every version goes through: ``toolchain`` asks it
    once through :func:`helper.compiler_version_number` for kbuild's numeric
    version and once directly for the stamp on the :class:`helper.Toolchain`.
    Patching the derived ``compiler_version_number`` instead leaves that second
    call exec'ing the real compiler, so each arm passed or failed on whether
    the machine happened to have the gcc it names -- green on a dev box with
    every gcc installed, red on a CI runner with three of them (issue #405).

    Banning ``subprocess.run`` for the duration is what keeps that from coming
    back: a probe that escapes the patch is an AssertionError on EVERY machine
    rather than a red only where the compiler is absent.
    """
    versions: dict[str, str] = {}

    def version_of(cc: str) -> str:
        assert cc in versions, f"no version set for {cc}; compilers_present has {sorted(versions)}"
        return versions[cc]

    def no_compiler_runs(argv, **kwargs):
        raise AssertionError(f"this file runs no compiler; {argv} escaped the patched probes")

    monkeypatch.setattr(helper.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(helper, "compiler_version_string", version_of)
    monkeypatch.setattr(helper.subprocess, "run", no_compiler_runs)
    return versions


def test_default_toolchain_adds_nothing_to_the_environment():
    assert helper.toolchain("default") == helper.DEFAULT_TOOLCHAIN
    assert helper.DEFAULT_TOOLCHAIN.env == {}


def test_a_gcc_newer_than_or_equal_to_the_kernels_only_sets_cc(gcc13_kdir, compilers_present):
    compilers_present["gcc-14"] = "14.2.0"
    tc = helper.toolchain("gcc-14", gcc13_kdir)
    assert tc.env == {"CC": "gcc-14"}
    assert tc.compiler_version == "14.2.0"


def test_an_older_gcc_tells_kbuild_its_version_and_drops_the_options_it_lacks(
    gcc13_kdir, compilers_present
):
    compilers_present["gcc-11"] = "11.5.0"
    env = helper.toolchain("gcc-11", gcc13_kdir).env
    assert env["CC"] == "gcc-11"
    flags = env["KMAKEFLAGS"].split()
    assert flags[0] == "CONFIG_GCC_VERSION=110500"
    # gcc 11 has -fzero-call-used-regs; it lacks shadow-call-stack and
    # trivial-auto-var-init, both gcc 12.
    assert set(flags[1:]) == {"CONFIG_SHADOW_CALL_STACK=", "CONFIG_INIT_STACK_ALL_ZERO="}


def test_an_older_gcc_drops_only_options_the_kernel_turned_on(tmp_path, compilers_present):
    (tmp_path / ".config").write_text("CONFIG_CC_IS_GCC=y\nCONFIG_GCC_VERSION=130300\n")
    compilers_present["gcc-9"] = "9.5.0"
    assert helper.toolchain("gcc-9", tmp_path).env["KMAKEFLAGS"] == "CONFIG_GCC_VERSION=90500"


def test_clang_on_a_gcc_kernel_uses_llvm_and_the_gcc_kernel_overrides(
    gcc13_kdir, compilers_present
):
    compilers_present["clang"] = "18.1.3"
    env = helper.toolchain("clang", gcc13_kdir).env
    assert env["LLVM"] == "1"
    assert "CC" not in env
    assert env["KMAKEFLAGS"] == helper.CLANG_ON_GCC_KERNEL.format(version=180103)


def test_clang_on_a_clang_kernel_needs_no_overrides(tmp_path, compilers_present):
    (tmp_path / ".config").write_text("CONFIG_CC_IS_CLANG=y\nCONFIG_CLANG_VERSION=170000\n")
    compilers_present["clang"] = "18.1.3"
    assert helper.toolchain("clang", tmp_path).env == {"LLVM": "1"}


def test_a_compiler_that_is_not_installed_fails_naming_it(gcc13_kdir, monkeypatch):
    monkeypatch.setattr(helper.shutil, "which", lambda name: None)
    with pytest.raises(AssertionError, match="gcc-12 is not on PATH"):
        helper.toolchain("gcc-12", gcc13_kdir)


def _elf_with_modinfo(modinfo: bytes) -> bytes:
    """A minimal 64-bit little-endian ELF file whose one real section is ``.modinfo``."""
    names = b"\0.modinfo\0.shstrtab\0"
    modinfo_off = 64
    names_off = modinfo_off + len(modinfo)
    shoff = names_off + len(names)
    header = bytearray(64)
    header[0:7] = b"\x7fELF\x02\x01\x01"
    struct.pack_into("<Q", header, 0x28, shoff)
    struct.pack_into("<HHH", header, 0x3A, 64, 3, 2)  # section header size, count, names index

    def section(name: int, kind: int, off: int, size: int) -> bytes:
        return struct.pack("<IIQQQQIIQQ", name, kind, 0, 0, off, size, 0, 0, 0, 0)

    table = (
        section(0, 0, 0, 0)
        + section(1, 1, modinfo_off, len(modinfo))
        + section(1 + len(b".modinfo") + 1, 3, names_off, len(names))
    )
    return bytes(header) + modinfo + names + table


def _module(path: Path, release: str) -> Path:
    """Write a module file whose vermagic names *release*."""
    info = f"license=GPL\0vermagic={release} SMP preempt mod_unload aarch64\0".encode()
    path.write_bytes(_elf_with_modinfo(info))
    return path


_RELEASE = "6.8.0-147-generic"


@pytest.fixture
def module_hosts_of_a_guest(tmp_path: Path) -> ModuleHosts:
    return ModuleHosts("modules", ("ga-qemu", "gb-qemu"), _RELEASE, "x86_64", tmp_path / "tree")


def test_a_modules_vermagic_release_is_read_from_its_own_file(tmp_path):
    assert helper.module_vermagic_release(_module(tmp_path / "a.ko", _RELEASE)) == _RELEASE


@pytest.mark.parametrize(
    "content",
    [b"", b"\x7fELF", b"not an object file", _elf_with_modinfo(b"license=GPL\0")],
    ids=["empty", "truncated", "text", "no-vermagic"],
)
def test_a_file_without_a_vermagic_names_no_release(tmp_path, content):
    ko = tmp_path / "a.ko"
    ko.write_bytes(content)
    assert helper.module_vermagic_release(ko) == ""


def test_the_stamp_names_the_compiler_the_release_and_the_architecture(
    module_hosts_of_a_guest, tmp_path
):
    tc = helper.Toolchain("gcc-12", {"CC": "gcc-12"})
    assert helper.kmod_stamp(tc, module_hosts_of_a_guest) == f"gcc-12 {_RELEASE} x86_64"


def test_the_build_script_writes_the_stamp_the_helper_expects(module_hosts_of_a_guest, tmp_path):
    """Run the script's own stamp line, so the writer and the reader cannot drift apart."""
    (line,) = [
        ln
        for ln in helper.KMOD_BUILD.read_text().splitlines()
        if ln.startswith("printf") and "toolchain" in ln
    ]
    (tmp_path / "build").mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "REPO": str(tmp_path),
        "RELEASE": _RELEASE,
        "OTTO_KMODCOV_TOOLCHAIN": "gcc-12",
        "OTTO_KMODCOV_ARCH": "x86_64",
    }
    subprocess.run(["bash", "-c", line], env=env, check=True)
    written = (tmp_path / "build" / "toolchain").read_text().strip()
    tc = helper.Toolchain("gcc-12", {"CC": "gcc-12"})
    assert written == helper.kmod_stamp(tc, module_hosts_of_a_guest)


def _fresh_set(tmp_path: Path, hosts: ModuleHosts, tc) -> tuple[list[Path], list[Path], Path]:
    """Three modules for *hosts*' release, one source older than all, and the stamp that fits."""
    src = tmp_path / "src.c"
    src.write_text("int x;\n")
    os.utime(src, (1, 1))
    modules = [
        _module(tmp_path / f"{n}.ko", hosts.kernel_release) for n in ("lib", "demo", "demo2")
    ]
    stamp = tmp_path / "toolchain"
    stamp.write_text(helper.kmod_stamp(tc, hosts) + "\n")
    return modules, [src], stamp


def test_a_set_built_by_this_compiler_for_these_hosts_is_reused(
    module_hosts_of_a_guest, tmp_path, monkeypatch
):
    tc = helper.DEFAULT_TOOLCHAIN
    modules, sources, stamp = _fresh_set(tmp_path, module_hosts_of_a_guest, tc)
    monkeypatch.setattr(helper, "STAMP", stamp)
    assert not helper.kmod_artifacts_are_stale(modules, sources, tc, module_hosts_of_a_guest)


def test_without_a_stamp_the_set_is_stale(module_hosts_of_a_guest, tmp_path, monkeypatch):
    tc = helper.DEFAULT_TOOLCHAIN
    modules, sources, _stamp = _fresh_set(tmp_path, module_hosts_of_a_guest, tc)
    monkeypatch.setattr(helper, "STAMP", tmp_path / "no-stamp")
    assert helper.kmod_artifacts_are_stale(modules, sources, tc, module_hosts_of_a_guest)


@pytest.mark.parametrize(
    ("written", "why"),
    [
        ("default", "an old stamp names the compiler alone"),
        (f"default {_RELEASE}", "an old stamp without the architecture"),
        ("gcc-12 " + _RELEASE + " x86_64", "another compiler"),
        ("default 6.8.0-86-generic x86_64", "another kernel release"),
        (f"default {_RELEASE} aarch64", "another architecture"),
    ],
)
def test_a_stamp_that_is_not_this_builds_is_stale(
    written, why, module_hosts_of_a_guest, tmp_path, monkeypatch
):
    tc = helper.DEFAULT_TOOLCHAIN
    modules, sources, stamp = _fresh_set(tmp_path, module_hosts_of_a_guest, tc)
    stamp.write_text(written + "\n")
    monkeypatch.setattr(helper, "STAMP", stamp)
    assert helper.kmod_artifacts_are_stale(modules, sources, tc, module_hosts_of_a_guest), why


@pytest.mark.parametrize("index", [0, 1, 2], ids=["library", "demo", "demo2"])
def test_a_swapped_module_is_stale_though_the_stamp_is_right(
    index, module_hosts_of_a_guest, tmp_path, monkeypatch
):
    tc = helper.DEFAULT_TOOLCHAIN
    modules, sources, stamp = _fresh_set(tmp_path, module_hosts_of_a_guest, tc)
    _module(modules[index], "6.8.0-86-generic")
    os.utime(modules[index], (2, 2))
    monkeypatch.setattr(helper, "STAMP", stamp)
    assert helper.kmod_artifacts_are_stale(modules, sources, tc, module_hosts_of_a_guest)


def test_ensure_kmod_artifacts_builds_for_the_module_hosts_kernel(
    module_hosts_of_a_guest, monkeypatch, tmp_path
):
    # The ensure clears the unit counters first: never the checkout's own, from
    # a hostless test that may run beside a live stopped-report proof.
    monkeypatch.setattr(helper, "UNIT_BUILD", tmp_path)
    monkeypatch.setattr(helper, "_assert_committed", lambda paths, tmp_path_factory: None)
    monkeypatch.setattr(helper, "module_hosts", lambda: module_hosts_of_a_guest)
    monkeypatch.setattr(
        helper, "kmod_artifacts_are_stale", lambda artifacts, sources, tc, hosts: True
    )
    monkeypatch.setenv("KDIR", "/the/runners/own/tree")
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs["env"]))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(helper.subprocess, "run", fake_run)
    helper.ensure_kmod_artifacts(None, helper.Toolchain("gcc-12", {"CC": "gcc-12"}))
    assert len(calls) == 1
    argv, env = calls[0]
    assert argv == [str(helper.KMOD_BUILD), _RELEASE]
    assert env["CC"] == "gcc-12"
    assert env["OTTO_KMODCOV_TOOLCHAIN"] == "gcc-12"
    assert env["KDIR"] == str(module_hosts_of_a_guest.build_tree)
    assert env["OTTO_KMODCOV_ARCH"] == "x86_64"


def test_the_toolchains_name_the_module_hosts_kernel(
    module_hosts_of_a_guest, gcc13_kdir, compilers_present, monkeypatch
):
    monkeypatch.setattr(helper, "module_hosts", lambda: module_hosts_of_a_guest)
    compilers_present["gcc-14"] = "14.2.0"
    assert helper.toolchain("gcc-14", gcc13_kdir).kernel_release == _RELEASE
    assert helper.module_kdir() == module_hosts_of_a_guest.build_tree


@pytest.mark.parametrize(
    "ensure",
    [
        pytest.param(lambda: helper.ensure_kmod_artifacts(None), id="kmod"),
        pytest.param(lambda: helper.ensure_image_artifacts(None), id="image"),
    ],
)
def test_every_project5_lane_starts_with_no_stranded_unit_counters(ensure, monkeypatch, tmp_path):
    """A killed stopped-report run strands build-unit/*.gcda; the next lane's start clears it.

    Left there, every later project5 report would read cov_container_ref's
    objects for the unit view and refuse (image-missing) once its image is gone.
    Every project5 report lane (docker image, kmod, kmodcov) passes through one
    of these two ensures.
    """
    unit = tmp_path / "build-unit"
    unit.mkdir()
    (unit / "test_math_ops-math_ops.gcda").write_bytes(b"stranded")
    (unit / "test_math_ops-math_ops.gcno").write_bytes(b"notes")
    monkeypatch.setattr(helper, "UNIT_BUILD", unit)
    monkeypatch.setattr(helper, "_assert_committed", lambda paths, tmp_path_factory: None)
    monkeypatch.setattr(
        helper, "kmod_artifacts_are_stale", lambda artifacts, sources, tc, hosts: False
    )
    monkeypatch.setattr(helper, "_artifacts_are_stale", lambda artifacts, sources: False)
    ensure()
    assert sorted(p.name for p in unit.iterdir()) == ["test_math_ops-math_ops.gcno"]


# The measured shape of readelf's three tables for a demo .ko as GNU as on
# aarch64 writes them (2026-09-18, gcc 13.3 / binutils 2.42) — reduced to the
# rows the parser must handle, not a verbatim capture: the .init_array
# relocations name the enclosing SECTION plus an offset, the section headers
# give each section its REAL index (.text = 1, .text.startup = 7, as built),
# and the symbol table holds, immediately before every FUNC (both markers
# and every gcov constructor), a same-Value, same-Ndx aarch64 mapping symbol
# ($x, NOTYPE, size 0) that a naive scan could mistake for the constructor.
# The .rela.init_array rows are deliberately out of offset order.
_READELF_R = """
Relocation section '.rela.init_array' at offset 0x33748 contains 5 entries:
    Offset             Info             Type               Symbol's Value  Symbol's Name + Addend
0000000000000000  0000000100000101 R_AARCH64_ABS64        0000000000000000 .text + 8
0000000000000010  0000000400000101 R_AARCH64_ABS64        0000000000000000 .text.startup + 58
0000000000000008  0000000400000101 R_AARCH64_ABS64        0000000000000000 .text.startup + 8
0000000000000018  0000000400000101 R_AARCH64_ABS64        0000000000000000 .text.startup + a8
0000000000000020  0000000100000101 R_AARCH64_ABS64        0000000000000000 .text + 1340

Relocation section '.rela.text' at offset 0x2000 contains 1 entry:
    Offset             Info             Type               Symbol's Value  Symbol's Name + Addend
0000000000000004  0000000a0000011b R_AARCH64_CALL26       0000000000000000 printk + 0
"""
_READELF_S = """
There are 40 section headers, starting at offset 0x35a48:

Section Headers:
  [Nr] Name              Type            Address          Off    Size   ES Flg Lk Inf Al
  [ 0]                   NULL            0000000000000000 000000 000000 00      0   0  0
  [ 1] .text             PROGBITS        0000000000000000 000040 001360 00  AX  0   0  8
  [ 2] .rela.text        RELA            0000000000000000 020000 000300 18   I 37   1  8
  [ 7] .text.startup     PROGBITS        0000000000000000 001400 000100 00  AX  0   0  4
  [ 9] .init_array       INIT_ARRAY      0000000000000000 001600 000028 08  WA  0   0  8
"""
_READELF_SYM = """
Symbol table '.symtab' contains 11 entries:
   Num:    Value          Size Type    Bind   Vis      Ndx Name
     0: 0000000000000000     0 NOTYPE  LOCAL  DEFAULT  UND
     1: 0000000000000008     0 NOTYPE  LOCAL  DEFAULT    1 $x
     2: 0000000000000008    12 FUNC    LOCAL  DEFAULT    1 __kmodcov_begin_marker
     3: 0000000000000008     0 NOTYPE  LOCAL  DEFAULT    7 $x
     4: 0000000000000008    80 FUNC    LOCAL  DEFAULT    7 _sub_I_00100_0
     5: 0000000000000058     0 NOTYPE  LOCAL  DEFAULT    7 $x
     6: 0000000000000058    80 FUNC    LOCAL  DEFAULT    7 _sub_I_00100_0
     7: 00000000000000a8     0 NOTYPE  LOCAL  DEFAULT    7 $x
     8: 00000000000000a8    80 FUNC    LOCAL  DEFAULT    7 _sub_I_00100_0
     9: 0000000000001340     0 NOTYPE  LOCAL  DEFAULT    1 $x
    10: 0000000000001340    12 FUNC    LOCAL  DEFAULT    1 __kmodcov_end_marker
"""
_READELF_BY_FLAG = {"-rW": _READELF_R, "-SW": _READELF_S, "-sW": _READELF_SYM}


@pytest.fixture
def fake_readelf(monkeypatch):
    def fake_run(argv, **kwargs):
        assert argv[0] == "readelf", argv
        return subprocess.CompletedProcess(argv, 0, stdout=_READELF_BY_FLAG[argv[1]], stderr="")

    monkeypatch.setattr(helper.subprocess, "run", fake_run)


def test_init_array_symbols_resolve_section_relocations_in_offset_order(fake_readelf, tmp_path):
    assert helper.init_array_symbols(tmp_path / "x.ko") == [
        "__kmodcov_begin_marker",
        "_sub_I_00100_0",
        "_sub_I_00100_0",
        "_sub_I_00100_0",
        "__kmodcov_end_marker",
    ]


def test_init_array_symbols_keep_a_named_relocation_as_is(monkeypatch, tmp_path):
    named = _READELF_R.replace(".text + 8", "__kmodcov_begin_marker + 0")
    tables = {**_READELF_BY_FLAG, "-rW": named}
    monkeypatch.setattr(
        helper.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, stdout=tables[argv[1]], stderr=""),
    )
    assert helper.init_array_symbols(tmp_path / "x.ko")[0] == "__kmodcov_begin_marker"


def test_init_array_symbols_fails_on_a_module_without_the_section(monkeypatch, tmp_path):
    monkeypatch.setattr(
        helper.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, stdout="no relocs\n", stderr=""),
    )
    with pytest.raises(AssertionError, match=r"no \.rela\.init_array"):
        helper.init_array_symbols(tmp_path / "x.ko")


# --- Nothing to configure: otto finds the reader from the data --------------
#
# otto reads a Unix host's counters with the gcov the host RECORD names when
# it names one, and otherwise with the gcov the counters' own stamp names —
# gcov-N for a gcc, llvm-cov for clang, from PATH. So no arm configures
# anything on the bed and the matrix's green is the discovery proof. A
# compiler whose gcov is not installed fails HERE, naming the package, rather
# than in otto's report.


def test_a_gcc_requires_its_gcov(gcc13_kdir, compilers_present):
    compilers_present["gcc-12"] = "12.3.0"
    assert helper.toolchain("gcc-12", gcc13_kdir).name == "gcc-12"


def test_a_gcc_whose_gcov_is_missing_fails_naming_the_compiler(gcc13_kdir, monkeypatch):
    monkeypatch.setattr(
        helper.shutil, "which", lambda name: None if "gcov" in name else f"/x/{name}"
    )
    with pytest.raises(AssertionError, match=r"gcov-12 is not on PATH.*install gcc-12"):
        helper.toolchain("gcc-12", gcc13_kdir)


def test_clang_without_llvm_cov_fails_naming_llvm(gcc13_kdir, monkeypatch):
    monkeypatch.setattr(
        helper.shutil, "which", lambda name: None if name == "llvm-cov" else f"/usr/bin/{name}"
    )
    with pytest.raises(AssertionError, match=r"llvm-cov is not on PATH.*install llvm"):
        helper.toolchain("clang", gcc13_kdir)


def test_no_toolchain_carries_lcov_arguments():
    assert not hasattr(helper.DEFAULT_TOOLCHAIN, "lcov_args")
    assert not hasattr(helper, "overlay_lab")


# --- The docker3 overlay: a test3-only lab for `otto run install` ------------


def _lab_hosts(overlay: Path, lab: str, monkeypatch, tmp_path) -> set[str]:
    """Lab *lab*'s host ids with project5 then *overlay*, loaded as ``otto --lab`` loads it."""
    from otto.config.project import load_projects
    from otto.session import build_lab
    from tests.e2e._otto_subprocess import PROJECT5

    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    # OTTOPATH order: project5 first, so the overlay's source is read last.
    hosts = set(build_lab(load_projects([PROJECT5, overlay]), labs=[lab]).hosts)
    # The built-in `local` host is injected into every lab and is never part of
    # the fleet `otto run install` walks (otto.fleet.all_hosts).
    return hosts - {"local"}


def test_the_docker3_overlay_resolves_to_exactly_test3(tmp_path, monkeypatch):
    overlay = helper.docker3_overlay_project(tmp_path / "overlays")
    assert _lab_hosts(overlay, "docker3", monkeypatch, tmp_path) == {"test3"}
    # The same-name element keeps every lab it was in: unix is unchanged.
    assert _lab_hosts(overlay, "unix", monkeypatch, tmp_path) == {"test1", "test2", "test3"}


def test_the_docker3_lab_lists_exactly_the_two_container_products(tmp_path):
    """The reinstall proof's own guard, hostless: ``otto --lab docker3 --list-products``.

    The kmod product appears under "not used in this lab:", so a substring
    check of stdout could not rule it out: the table is parsed. A run under a
    pipe renders whole cells by default (#785: 200 columns, literal ids), and
    LISTING_ENV's wider console reads the same table.
    """
    from tests.e2e._otto_subprocess import PROJECT5, run_otto

    overlay = helper.docker3_overlay_project(tmp_path / "overlays")
    env = {"OTTOPATH": os.pathsep.join([str(PROJECT5), str(overlay)])}
    run = functools.partial(
        run_otto, ["--list-products"], roots=PROJECT5, lab=helper.DOCKER3_LAB, timeout=120
    )
    for extra_env in (env, {**env, **helper.LISTING_ENV}):
        listed = run(extra_env=extra_env)
        assert listed.returncode == 0, listed.stderr
        assert "otto_kmod_demo" in listed.stdout  # under "not used in this lab:"
        assert helper.listed_products(listed.stdout) == {
            "cov_container": ["test3"],
            "cov_container_ref": ["test3"],
        }, listed.stdout


def test_the_docker3_overlay_copies_test3_and_adds_only_the_lab(tmp_path):
    overlay = helper.docker3_overlay_project(tmp_path)
    settings = (overlay / ".otto" / "settings.toml").read_text()
    assert "[[products]]" not in settings
    assert "tests =" not in settings
    data = json.loads((tmp_path / "docker3_lab.json").read_text())
    assert data["labs"] == {"docker3": {"resources": ["test3"]}}
    (element,) = data["elements"]
    fixture = tech1_document()
    (original,) = [e for e in fixture["elements"] if e["name"] == "test3"]
    assert element == {**original, "labs": ["unix", "docker3"]}


# --- The bind overlay: the stopped-container --volumes-from proof product ----


def _products_by_host(overlays: "list[Path]", tmp_path) -> dict[str, set[str]]:
    """Each unix-lab host's product names with project5 then *overlays*: ``otto --list-products``.

    The CLI, not an in-process load: products attach to hosts in otto's own
    composition, which also refuses an overlay it could not run.
    """
    from tests.e2e._otto_subprocess import PROJECT5, run_otto

    listed = run_otto(
        ["--list-products"],
        roots=PROJECT5,
        lab="unix",
        extra_env={
            "OTTOPATH": os.pathsep.join(str(p) for p in [PROJECT5, *overlays]),
            "OTTO_HOME": str(tmp_path / "home"),
            **helper.LISTING_ENV,
        },
        timeout=120,
    )
    assert listed.returncode == 0, f"{listed.stdout}\n{listed.stderr}"
    by_host: dict[str, set[str]] = {}
    for name, hosts in helper.listed_products(listed.stdout).items():
        for host in hosts:
            by_host.setdefault(host, set()).add(name)
    assert by_host, listed.stdout
    return by_host


def test_the_bind_overlay_adds_the_bind_product_to_test3_alone(tmp_path):
    overlay = helper.bind_overlay_project(tmp_path / "overlays")
    with_bind = _products_by_host([overlay], tmp_path)
    without = _products_by_host([], tmp_path)
    assert "cov_container_bind" not in set().union(*without.values())
    assert with_bind["test3"] == without["test3"] | {"cov_container_bind"}
    assert {h: p for h, p in with_bind.items() if h != "test3"} == {
        h: p for h, p in without.items() if h != "test3"
    }


def test_the_bind_overlay_declares_only_the_bind_product(tmp_path):
    overlay = helper.bind_overlay_project(tmp_path)
    settings = tomli.loads((overlay / ".otto" / "settings.toml").read_text())
    assert settings["products"] == [
        {
            "name": "cov_container_bind",
            "kind": "docker_image",
            "image": "otto-cov-demo:e2e",
            "pull": False,
            "instrumented": False,
            "cov_dir": "/var/cov/cov_container_bind",
            "run_args": "-v /var/cov/otto-bind-src:/opt:ro",
            "match": {"id": "test3"},
        }
    ]
    assert settings["project"] == {"lab_patterns": [".*"]}
    assert "lab" not in settings
    assert "tests" not in settings


def test_both_overlays_compose_over_project5(tmp_path):
    """The Task 3 cleanup run's OTTOPATH: project5, the docker3 overlay, the bind overlay."""
    docker3 = helper.docker3_overlay_project(tmp_path / "d3")
    bind = helper.bind_overlay_project(tmp_path / "bind")
    products = _products_by_host([docker3, bind], tmp_path)
    assert "cov_container_bind" in products["test3"]


# --- project5's unit view: the stopped-reference-product report proof ---------


def test_project5_declares_one_unit_view_on_the_reference_product():
    from otto.coverage.tiers import load_tiers
    from tests.e2e._otto_subprocess import PROJECT5

    settings = tomli.loads((PROJECT5 / ".otto" / "settings.toml").read_text())
    tiers = load_tiers(settings["coverage"], root=PROJECT5)
    assert sorted((t.name, t.kind, t.precedence) for t in tiers) == [
        ("system", "e2e", 1),
        ("unit", "unit", 2),
    ]
    (unit,) = [t for t in tiers if t.kind == "unit"]
    assert unit.products == {"cov_container_ref": [Path("docker/build-unit")]}


# --- The project5 image's PID 1: a product that flushes on SIGTERM -----------
#
# The image runs `/opt/product serve` as PID 1, so `docker stop` (SIGTERM) ends
# it through its handler and gcov's exit-time dump writes its counters. Built
# here as docker/build.sh builds it, minus -static, so the counters' names are
# the image's: product-main.gcda and product-math_ops.gcda, flat under
# GCOV_PREFIX.

_STOP_DEADLINE = 5.0


@pytest.fixture(scope="module")
def serve_build(tmp_path_factory) -> "tuple[Path, int]":
    """The product built with --coverage, and the GCOV_PREFIX_STRIP that lands it flat."""
    import shutil

    assert shutil.which("gcc") is not None, "gcc is not on PATH: install gcc"
    build = tmp_path_factory.mktemp("serve") / "build"
    build.mkdir()
    subprocess.run(
        [
            "gcc",
            "--coverage",
            "-O0",
            "-g",
            "-o",
            str(build / "product"),
            str(helper.DOCKER_SRC / "main.c"),
            str(helper.DOCKER_SRC / "math_ops.c"),
        ],
        check=True,
        cwd=build,
    )
    # Every component of the build directory, as otto counts a declared
    # build_root (project5's products declare docker/build).
    return build / "product", gcov_prefix_strip(build_root=PurePosixPath(build))


def _serve(build: "tuple[Path, int]", cov: Path, **env: str) -> "subprocess.Popen[bytes]":
    product, strip = build
    return subprocess.Popen(
        [str(product), "serve"],
        env={"GCOV_PREFIX": str(cov), "GCOV_PREFIX_STRIP": str(strip), **env},
    )


def _state(pid: int) -> str:
    """The process state letter ``/proc/<pid>/stat`` shows (the field after the name)."""
    stat = Path(f"/proc/{pid}/stat").read_text()
    return stat.rsplit(")", 1)[1].split()[0]


def _catches_sigterm(pid: int) -> bool:
    """Whether *pid* has a SIGTERM handler installed: ``SigCgt``'s bit 14 (signal 15 - 1)."""
    import signal

    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("SigCgt:"):
            return bool(int(line.split()[1], 16) & (1 << (signal.SIGTERM - 1)))
    raise AssertionError(f"/proc/{pid}/status has no SigCgt line")


def test_a_sleeping_process_is_not_yet_one_that_catches_sigterm():
    """State ``S`` is no readiness signal: a process sleeps before it installs a handler.

    ``sleep`` sleeps with SIGTERM at its default disposition, so it reads ``S``
    while :func:`_catches_sigterm` reads False; only the caught-signal mask
    says the handler is in place.
    """
    from otto.utils import wait_for

    proc = subprocess.Popen(["sleep", "30"])
    try:
        wait_for(
            lambda: _state(proc.pid) == "S",
            _STOP_DEADLINE,
            interval=0.01,
            on_timeout=lambda: f"sleep never slept: state {_state(proc.pid)}",
        )
        assert not _catches_sigterm(proc.pid)
    finally:
        proc.kill()
        proc.wait()


def test_the_image_product_serves_until_sigterm_then_flushes(serve_build, tmp_path):
    import signal

    from otto.utils import wait_for

    cov = tmp_path / "cov"
    proc = _serve(serve_build, cov)
    try:
        # Its SIGTERM handler is installed (after the block), so the signal is
        # caught, never the default death; a sleeping state could precede both.
        wait_for(
            lambda: _catches_sigterm(proc.pid),
            _STOP_DEADLINE,
            interval=0.01,
            on_timeout=lambda: f"serve never installed its SIGTERM handler: {_state(proc.pid)}",
        )
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=_STOP_DEADLINE) == 0
    finally:
        proc.kill()
        proc.wait()
    assert (cov / "product-main.gcda").is_file()


def test_a_stop_raised_at_wait_entry_is_never_lost(serve_build, tmp_path):
    """The SIGTERM lands after the flag test and before the wait: it must still end the loop."""
    cov = tmp_path / "cov"
    proc = _serve(serve_build, cov, OTTO_SERVE_RAISE_BEFORE_WAIT="1")
    try:
        assert proc.wait(timeout=_STOP_DEADLINE) == 0
    finally:
        proc.kill()
        proc.wait()
    assert (cov / "product-main.gcda").is_file()


def test_a_stop_around_startup_never_hangs(serve_build, tmp_path):
    import shutil
    import signal
    import time

    cov = tmp_path / "cov"
    for n in range(50):
        shutil.rmtree(cov, ignore_errors=True)
        proc = _serve(serve_build, cov)
        try:
            time.sleep(n * 0.0004)  # 0 to ~20 ms: through the setup window
            proc.send_signal(signal.SIGTERM)
            code = proc.wait(timeout=_STOP_DEADLINE)
        finally:
            proc.kill()
            proc.wait()
        # Either the handler ran (exit 0, counters written) or the signal came
        # before main blocked it, which no product can close.
        assert code in (0, -signal.SIGTERM), (n, code)
        if code == 0:
            assert (cov / "product-main.gcda").is_file(), n


def test_the_demo_line_constants_name_their_statements():
    """DEMO2_TICK_LINE and DEMO_POLICY_SWITCH_LINE point at the lines the tests mean."""
    tick = helper.DEMO2_SRC / "demo2_main.c"
    assert helper._line_of(tick, "ticks++;") == DEMO2_TICK_LINE
    body = tick.read_text().splitlines()
    assert body[DEMO2_TICK_LINE - 3].startswith("static noinline void demo2_tick(void)")
    switch = helper.DEMO_SRC / "demo_policy.c"
    assert helper._line_of(switch, "switch (q->policy) {") == DEMO_POLICY_SWITCH_LINE
