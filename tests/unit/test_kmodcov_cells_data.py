"""The kmodcov guest cells take their word, toolchain, attribution and releases from their homes."""

import asyncio
import dataclasses
import importlib
import json
import re
import shlex
import shutil
import struct
import types
from pathlib import Path, PurePosixPath

import pytest

from tests._fixtures import kmodcov_guests, kmodcov_routes
from tests._fixtures.kmodcov_matrix import (
    CLEARANCE,
    GUEST,
    SURFACES,
    guest_profiles,
    methods_profiles,
    round_trip_profiles,
)
from tests._fixtures.kmodcov_published_all import (  # noqa: F401 -- fixtures
    published_all,
    published_five,
)
from tests._fixtures.kmodcov_routes import (
    ROUTES,
    buildable_guests,
    clang_cells,
    conformance_guests,
    method_guests,
    round_trip_guests,
)
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e.cov import _kmodcov_cells as cells
from tests.e2e.cov import _kmodcov_guests as guests
from tests.e2e.cov import _kmodcov_session
from tests.e2e.cov._kmodcov_observation import observation_record, profile_of_item
from tests.e2e.cov._project5_build import TOOLCHAINS_KEY, Toolchain, note_toolchain

FIVE = ["kg2616-64", "kg2616-32", "kg2625-64", "kg2625-32", "kg2632-64"]
NEWER = ["kg313-64", "kg44-64", "kg54-64", "kg515-64", "kg515-32", "kg617-64"]
PLAIN = [f"{g}-plain" for g in [*FIVE, *NEWER]]
NOT_BUILDABLE = "is not a published kmodcov guest a module is built for"


def test_cells_take_word_and_attribution_from_their_homes():
    assert cells.cell("kg2616-32/gcc").word == 32
    assert cells.cell("kg2616-64/gcc").needs_attribution is True
    assert cells.cell("kg2625-64/gcc").needs_attribution is False


def test_the_routes_are_the_era_gcc_and_clang_21():
    assert set(ROUTES) == {"gcc", "clang21"}
    assert (ROUTES["gcc"].suffix, ROUTES["gcc"].route) == ("gcc", "kbuild")
    assert (ROUTES["clang21"].suffix, ROUTES["clang21"].route) == ("clang", "nokbuild")
    assert ROUTES["clang21"].version == "21.1.8"


def test_releases_are_the_recipe_versions_of_the_published_guests():
    assert guests.RELEASES == {
        "kg2616-64": "2.6.16.62",
        "kg2616-32": "2.6.16.62",
        "kg2625-64": "2.6.25.20",
        "kg2625-32": "2.6.25.20",
        "kg2632-64": "2.6.32.71",
        "kg313-64": "3.13.11",
        "kg313-64-gcov": "3.13.11",
        "kg44-64": "4.4.302",
        "kg44-64-gcov": "4.4.302",
        "kg54-64": "5.4.302",
        "kg54-64-gcov": "5.4.302",
        "kg515-64": "5.15.227",
        "kg515-64-gcov": "5.15.227",
        "kg515-32": "5.15.227",
        "kg515-32-gcov": "5.15.227",
        "kg617-64": "6.17.13",
        "kg617-64-gcov": "6.17.13",
        "kg2616-64-plain": "2.6.16.62",
        "kg2616-32-plain": "2.6.16.62",
        "kg2625-64-plain": "2.6.25.20",
        "kg2625-32-plain": "2.6.25.20",
        "kg2632-64-plain": "2.6.32.71",
        "kg313-64-plain": "3.13.11",
        "kg44-64-plain": "4.4.302",
        "kg54-64-plain": "5.4.302",
        "kg515-64-plain": "5.15.227",
        "kg515-32-plain": "5.15.227",
        "kg617-64-plain": "6.17.13",
    }


@pytest.mark.usefixtures("published_all")
def test_a_modern_gcc_cell_takes_its_tree_and_gcc_from_the_guest_toolchain():
    c = cells.cell("kg54-64/gcc")
    assert (c.word, c.kernel_id, c.column) == (64, "5.4-x86_64", "kg54-64-gcc")
    assert cells.compiler_version(c) == "9.4.0"
    assert c.gcov == [str(cells.KERNELS_DIR / "gcov-9-wrapper")]


def test_a_2_6_gcc_cell_is_gcc_4_7_with_its_wrapper():
    c = cells.cell("kg2625-32/gcc")
    assert (c.word, c.kernel_id, c.column, cells.compiler_version(c)) == (
        32,
        "2.6.25-i386",
        "kg2625-32-gcc",
        "4.7.3",
    )
    assert c.gcov == [str(cells.KERNELS_DIR / "gcov-4.7-wrapper")]


def test_a_clang_cell_reads_with_llvm_cov_21():
    c = cells.cell("kg2625-64/clang21")
    assert cells.compiler_version(c) == "21.1.8"
    assert c.gcov == [str(cells.LLVM_COV), "gcov"]
    assert c.column == "kg2625-64-clang"


@pytest.mark.usefixtures("published_all")
def test_a_kernel_gcov_twin_is_no_cell():
    with pytest.raises(ValueError, match=f"'kg44-64-gcov' {NOT_BUILDABLE}"):
        cells.cell("kg44-64-gcov/gcc")


@pytest.mark.usefixtures("published_five")
def test_an_unpublished_guest_is_no_cell():
    with pytest.raises(ValueError, match=f"'kg54-64' {NOT_BUILDABLE}"):
        cells.cell("kg54-64/gcc")


def test_the_old_route_name_is_refused():
    with pytest.raises(ValueError, match="the compiler is one of gcc, clang21"):
        cells.cell("kg2625-64/gcc47")


@pytest.mark.usefixtures("published_five")
def test_with_the_five_debug_guests_published_there_is_no_default_cell():
    assert buildable_guests() == round_trip_guests() == FIVE
    assert conformance_guests() == method_guests() == []
    assert cells.default_cells() == clang_cells() == []
    assert cells.round_trip_cells() == [f"{g}/gcc" for g in FIVE]


@pytest.mark.usefixtures("published_all")
def test_default_cells_with_all_published():
    pairs = zip([*FIVE, *NEWER], PLAIN, strict=True)
    assert buildable_guests() == [g for pair in pairs for g in pair]
    assert cells.default_cells() == [f"{g}/gcc" for g in PLAIN]
    assert method_guests() == [
        "kg313-64-gcov",
        "kg44-64-gcov",
        "kg54-64-gcov",
        "kg515-64-gcov",
        "kg515-32-gcov",
        "kg617-64-gcov",
    ]


# Selectors, as collection reads them.


@pytest.mark.parametrize("pins", ["five published", "all published"])
@pytest.mark.parametrize("value", [None, ""])
def test_guest_cells_unset_or_empty_are_the_gcc_and_supported_clang_cells(
    request, monkeypatch, pins, value
):
    request.getfixturevalue("published_all" if pins == "all published" else "published_five")
    if value is None:
        monkeypatch.delenv("OTTO_KMODCOV_GUEST_CELLS", raising=False)
    else:
        monkeypatch.setenv("OTTO_KMODCOV_GUEST_CELLS", value)
    expected = cells.default_cells() + clang_cells()
    assert [c.id for c in cells.cells_from_env()] == expected
    guests = [] if pins == "five published" else PLAIN
    assert expected == [f"{g}/gcc" for g in guests] + [f"{g}/clang21" for g in guests]


def test_the_makefile_leaves_the_default_cells_to_the_suite():
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    assert re.search(r"^KMODCOV_GUEST_CELLS \?=[ \t]*$", makefile, re.MULTILINE)
    assert 'OTTO_KMODCOV_GUEST_CELLS="$(KMODCOV_GUEST_CELLS)"' in makefile


def test_the_makefile_leaves_the_method_guests_to_the_suite_and_stages_trees():
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    assert re.search(r"^KMODCOV_METHOD_GUESTS \?=[ \t]*$", makefile, re.MULTILINE)
    assert 'OTTO_KMODCOV_METHOD_GUESTS="$(KMODCOV_METHOD_GUESTS)"' in makefile
    assert re.search(r"^KMODCOV_STAGE_TREES \?= 1$", makefile, re.MULTILINE)
    assert 'OTTO_KMODCOV_STAGE_TREES="$(KMODCOV_STAGE_TREES)"' in makefile


def test_guest_cells_one(monkeypatch):
    monkeypatch.setenv("OTTO_KMODCOV_GUEST_CELLS", "kg2616-32/clang21")
    assert [c.id for c in cells.cells_from_env()] == ["kg2616-32/clang21"]


@pytest.mark.usefixtures("published_all")
def test_guest_cells_all(monkeypatch):
    every = [f"{g}/{r}" for g in buildable_guests() for r in ROUTES]
    assert len(every) == 44
    monkeypatch.setenv("OTTO_KMODCOV_GUEST_CELLS", ",".join(every))
    assert [c.id for c in cells.cells_from_env()] == every


@pytest.mark.parametrize(
    ("spec", "match"),
    [
        ("kgX/gcc", f"'kgX' {NOT_BUILDABLE}"),
        ("kg54-64/gcc", f"'kg54-64' {NOT_BUILDABLE}"),
        ("kg2625-64-plain/gcc", f"'kg2625-64-plain' {NOT_BUILDABLE}"),
        ("kg2625-64/gcc47", "the compiler is one of"),
    ],
)
@pytest.mark.usefixtures("published_five")
def test_guest_cells_refused(monkeypatch, spec, match):
    monkeypatch.setenv("OTTO_KMODCOV_GUEST_CELLS", f"kg2625-64/gcc,{spec}")
    with pytest.raises(ValueError, match=match):
        cells.cells_from_env()


@pytest.mark.usefixtures("published_all")
def test_guest_cells_refuse_a_twin(monkeypatch):
    monkeypatch.setenv("OTTO_KMODCOV_GUEST_CELLS", "kg54-64-gcov/gcc")
    with pytest.raises(ValueError, match="a kernel-gcov twin runs only the coverage-method"):
        cells.cells_from_env()


@pytest.mark.usefixtures("published_all")
def test_method_guests_unset_one_and_all(monkeypatch):
    monkeypatch.delenv("OTTO_KMODCOV_METHOD_GUESTS", raising=False)
    assert cells.method_guests_from_env() == method_guests()
    monkeypatch.setenv("OTTO_KMODCOV_METHOD_GUESTS", "kg54-64-gcov")
    assert cells.method_guests_from_env() == ["kg54-64-gcov"]
    monkeypatch.setenv("OTTO_KMODCOV_METHOD_GUESTS", ",".join(method_guests()))
    assert cells.method_guests_from_env() == method_guests()


@pytest.mark.usefixtures("published_all")
@pytest.mark.parametrize("name", ["kgX-gcov", "kg54-64"])
def test_method_guests_refuse_unknown_and_base_ids(monkeypatch, name):
    monkeypatch.setenv("OTTO_KMODCOV_METHOD_GUESTS", name)
    with pytest.raises(ValueError, match=rf"names {name}; .*kg313-64-gcov, kg44-64-gcov"):
        cells.method_guests_from_env()


@pytest.mark.usefixtures("published_five")
def test_method_guests_refuse_an_unpublished_twin(monkeypatch):
    monkeypatch.setenv("OTTO_KMODCOV_METHOD_GUESTS", "kg54-64-gcov")
    with pytest.raises(ValueError, match="names kg54-64-gcov; the method guests are none"):
        cells.method_guests_from_env()


# The opposite-family control.


@pytest.mark.parametrize(
    "line",
    [
        "otto_kmod_demo: Unknown symbol __gcov_merge_add (err -2)",
        "otto_kmod_demo: Unknown symbol __gcov_merge_add",
        "[   12.345678] otto_kmod_demo: Unknown symbol __gcov_merge_add (err 0)",
    ],
)
def test_an_unknown_symbol_line_names_the_symbol(line):
    assert cells.unknown_symbol(line) == "__gcov_merge_add"


def test_a_line_without_an_unknown_symbol_names_none():
    assert cells.unknown_symbol("otto_kmod_demo: module license taints kernel") is None


def test_the_expected_unresolved_are_the_coverage_hooks_nm_lists():
    nm = (
        "                 U __gcov_init\n"
        "                 U __gcov_merge_add\n"
        "                 U __gcov_exit\n"
        "                 U printk\n"
        "                 U llvm_gcda_start_file\n"
        "                 U llvm_gcov_init\n"
        "                 U __llvm_gcov_reset\n"
        "                 U otto_kmodcov_register\n"
    )
    assert cells.coverage_hooks(nm) == frozenset(
        {
            "__gcov_init",
            "__gcov_merge_add",
            "__gcov_exit",
            "llvm_gcda_start_file",
            "llvm_gcov_init",
            "__llvm_gcov_reset",
        }
    )


# An unpinned recipe entry: a subset of the real recipe, so its toolchain fields are complete.

_RECIPE = kmodcov_guests.load_guest_recipe()
_SUBSET = {
    **{k: v for k, v in _RECIPE.items() if k != "kernels"},
    "kernels": {g: _RECIPE["kernels"][g] for g in ("kg2616-64", "kg515-32")},
}


@pytest.fixture
def synthetic(monkeypatch, request):
    """The recipe subset above, with *request.param* the pinned kernels."""
    pinned = request.param
    monkeypatch.setattr(kmodcov_guests, "load_guest_recipe", lambda: _SUBSET)
    monkeypatch.setattr(
        kmodcov_guests, "_load_pins", lambda: {"assets": {f"{g}.bzImage": "0" * 64 for g in pinned}}
    )
    return pinned


@pytest.mark.parametrize("synthetic", [("kg2616-64",)], indirect=True)
def test_an_unpinned_recipe_entry_is_no_guest_column_or_cell(synthetic):
    assert kmodcov_guests.GUESTS == ("kg2616-64",)
    assert [p.guest for p in guest_profiles() if p.lane is None] == []
    assert [p.guest for p in round_trip_profiles()] == ["kg2616-64"]
    for spec in ("kg515-32/gcc", "kg515-32-gcov/gcc"):
        with pytest.raises(ValueError, match=NOT_BUILDABLE):
            cells.cell(spec)
    assert "kg515-32-gcc" not in CLEARANCE


@pytest.mark.parametrize("synthetic", [("kg2616-64", "kg515-32", "kg515-32-gcov")], indirect=True)
def test_an_i386_variant_id_is_32_bit_everywhere(synthetic):
    assert kmodcov_guests.GUESTS == ("kg2616-64", "kg515-32", "kg515-32-gcov")
    words = {p.guest: p.word for p in [*round_trip_profiles(), *methods_profiles()]}
    assert words == {"kg2616-64": 64, "kg515-32": 32, "kg515-32-gcov": 32}
    assert cells.cell("kg515-32/gcc").word == 32
    assert cells.cell("kg515-32/gcc").needs_attribution is False
    assert cells.cell("kg2616-64/gcc").needs_attribution is True
    assert buildable_guests() == round_trip_guests() == ["kg2616-64", "kg515-32"]
    assert method_guests() == ["kg515-32-gcov"]


# The clang route's support table.


def _support_file(tmp_path, monkeypatch, data: dict) -> None:
    path = tmp_path / "support.json"
    path.write_text(json.dumps(data))
    monkeypatch.setattr(kmodcov_routes, "ROUTE_SUPPORT", path)


def test_every_base_and_plain_guest_tree_has_a_clang_route_verdict():
    recipe = kmodcov_guests.load_guest_recipe()
    bases = [
        g
        for g in kmodcov_guests.guest_ids(recipe)
        if kmodcov_guests.kernel_entry(recipe, g).get("variant") in (None, "plain")
    ]
    trees = [kmodcov_guests.tree_id(g, recipe) for g in bases]
    assert sorted(kmodcov_routes.route_support()) == sorted(trees)


@pytest.mark.usefixtures("published_all")
def test_clang_cells_follow_the_table_and_the_default_leaves_an_unsupported_route_out(
    tmp_path, monkeypatch
):
    data = kmodcov_routes.route_support()
    data["5.4-x86_64-plain"]["clang21"] = {
        "status": "unsupported",
        "reason": "the descriptor does not compile",
        "evidence": "a build log",
    }
    _support_file(tmp_path, monkeypatch, data)
    expected = [f"{g}/clang21" for g in PLAIN if g != "kg54-64-plain"]
    assert clang_cells() == expected
    monkeypatch.delenv("OTTO_KMODCOV_GUEST_CELLS", raising=False)
    assert [c.id for c in cells.cells_from_env()] == [f"{g}/gcc" for g in PLAIN] + expected
    # Named, the cell still runs: an attempt is reported, not refused.
    monkeypatch.setenv("OTTO_KMODCOV_GUEST_CELLS", "kg54-64-plain/clang21")
    assert [c.id for c in cells.cells_from_env()] == ["kg54-64-plain/clang21"]


@pytest.mark.parametrize(
    ("entry", "match"),
    [
        ({"status": "unsupported", "evidence": "a log"}, "exactly status, reason and evidence"),
        ({"status": "unsupported", "reason": "x"}, "exactly status, reason and evidence"),
        ({"status": "unsupported", "reason": " ", "evidence": "a log"}, "reason must be"),
        ({"status": "unsupported", "reason": "x", "evidence": ""}, "evidence must be"),
        ({"status": "broken", "reason": "x", "evidence": "y"}, "status is one of"),
    ],
)
def test_a_malformed_route_verdict_is_refused(tmp_path, monkeypatch, entry, match):
    _support_file(tmp_path, monkeypatch, {"5.4-x86_64": {"clang21": entry}})
    with pytest.raises(ValueError, match=match):
        clang_cells()


def test_a_verdict_for_the_kbuild_route_is_refused():
    entry = {"status": "supported", "reason": "x", "evidence": "y"}
    with pytest.raises(ValueError, match="only a no-kbuild route"):
        kmodcov_routes.check_route_support({"5.4-x86_64": {"gcc": entry}})


# Staging order: every cell of one tree runs back to back, so one staging serves them.


@pytest.mark.parametrize("pins", ["five published", "all published"])
def test_staged_order_groups_each_guests_cells(request, monkeypatch, pins):
    request.getfixturevalue("published_all" if pins == "all published" else "published_five")
    monkeypatch.delenv("OTTO_KMODCOV_GUEST_CELLS", raising=False)
    order = [c.id for c in cells.staged_order(cells.cells_from_env())]
    guests = [] if pins == "five published" else PLAIN
    supported = set(clang_cells())
    expected = []
    for g in guests:
        expected += [f"{g}/gcc"] + ([f"{g}/clang21"] if f"{g}/clang21" in supported else [])
    assert order == expected
    trees = [cells.cell(i).kernel_id for i in order]
    # Once a tree's run ends it never comes back.
    seen = [t for i, t in enumerate(trees) if i == 0 or trees[i - 1] != t]
    assert len(seen) == len(set(seen))


def test_staged_order_keeps_a_named_order_within_and_across_trees(monkeypatch):
    monkeypatch.setenv("OTTO_KMODCOV_GUEST_CELLS", "kg2625-64/clang21,kg2616-32/gcc,kg2625-64/gcc")
    order = [c.id for c in cells.staged_order(cells.cells_from_env())]
    assert order == ["kg2625-64/clang21", "kg2625-64/gcc", "kg2616-32/gcc"]


@pytest.mark.usefixtures("published_all")
def test_a_simulated_lane_never_holds_more_than_one_cells_trees(monkeypatch, tmp_path):
    """Every cell, then every methods pair, through one stager: the peak is one pair's trees."""
    present: "set[str]" = set()
    peak: "list[int]" = []

    def provision(tree):
        present.add(tree)
        peak.append(len(present))

    monkeypatch.setenv("OTTO_KMODCOV_STAGE_TREES", "1")
    monkeypatch.setattr(cells, "KERNELS_DIR", tmp_path)
    monkeypatch.setattr(cells, "_tree_present", lambda tree: tree in present)
    monkeypatch.setattr(cells, "_provision_tree", provision)
    monkeypatch.setattr(cells, "_clear_tree", present.discard)
    monkeypatch.delenv("OTTO_KMODCOV_GUEST_CELLS", raising=False)
    stager = cells.TreeStager()
    for c in cells.staged_order(cells.cells_from_env()):
        stager.hold([c.kernel_id])
        assert present == {c.kernel_id}
    for twin in method_guests():
        pair = cells.methods_pair_trees(twin)
        stager.hold(pair)
        assert present == set(pair)
        assert len(pair) == 2
    stager.release()
    assert present == set()
    assert max(peak) == 2


# --- Symbol versions: small ELF relocatable files built here, in the layout a module has.

_SHN_ABS = 0xFFF1


def _crc_relocations(word: int, table: str, index: int, count: int, kind: int = 1) -> tuple:
    """A relocation section filling *count* entries of the CRC *table* at *index*.

    *kind* 1 is R_X86_64_64 / R_386_32 (a word each), 2 the PC-relative 32-bit type.
    """
    step = 4 if kind == 2 else word // 8
    if word == 64:
        rows = b"".join(struct.pack("<QQq", step * i, kind, 0) for i in range(count))
        return (f".rela{table}", 4, rows, 0, index, 24)
    rows = b"".join(struct.pack("<II", step * i, kind) for i in range(count))
    return (f".rel{table}", 9, rows, 0, index, 8)


def _module_bytes(  # noqa: C901, PLR0913 -- one keyword and branch per table a module holds
    word: int,
    *,
    exports: "tuple[str, ...]" = (),
    gpl_exports: "tuple[str, ...]" = (),
    absolute_crcs: "dict[str, int] | None" = None,
    section_crcs: "dict[str, int] | None" = None,
    kcrctab: "dict[str, int | None] | None" = None,
    relocations: "dict[str, int] | None" = None,
    misplaced: "tuple[str, ...]" = (),
    rodata_labels: "tuple[str, ...]" = (),
    pc_relative: bool = False,
    undefined: "tuple[str, ...]" = (),
    weak: "tuple[str, ...]" = (),
    versions: "dict[str, int] | None" = None,
    extended: "dict[str, int] | None" = None,
    extended_names: "bytes | None" = None,
) -> bytes:
    """A little-endian ELF relocatable with the sections and symbols a module's versions use.

    *exports* sit in ``__ksymtab``, *gpl_exports* in ``__ksymtab_gpl``, each table with
    its ``__kcrctab`` (``__kcrctab_gpl``) of one entry per export: 4 bytes where the CRCs
    are labels, a word where they are absolute symbols, each word then with a relocation
    (``R_X86_64_64`` / ``R_386_32``); *kcrctab* gives a table another size in bytes, or
    ``None`` to leave it out, *relocations* a table another relocation count. *absolute_crcs* become
    ``SHN_ABS`` ``__crc_<symbol>`` symbols (the kernels to 5.18); *section_crcs* 32-bit
    words that ``__crc_<symbol>`` labels in the CRC table of the symbol's export (5.19
    on), the label of each *misplaced* one in the other license's table, of each
    *rodata_labels* one in ``.rodata``; with *pc_relative* each table gets one
    PC-relative relocation per entry, as relative CRCs have. *undefined*
    and *weak* are undefined symbols, global and weak; *versions* the 64-byte
    ``__versions`` entries; *extended* the tables of ``CONFIG_EXTENDED_MODVERSIONS``,
    *extended_names* its names section as given.
    """
    is64 = word == 64
    # name, type, data, link, info, entsize
    sections: "list[tuple[str, int, bytes, int, int, int]]" = []

    def add(
        name: str, kind: int, data: bytes, link: int = 0, info: int = 0, entsize: int = 0
    ) -> int:
        sections.append((name, kind, data, link, info, entsize))
        return len(sections)  # index after the null section

    ksymtab = add("__ksymtab", 1, b"\0" * (16 * max(1, len(exports))))
    ksymtab_gpl = add("__ksymtab_gpl", 1, b"\0" * (16 * len(gpl_exports))) if gpl_exports else 0
    crc_table = {}
    width = 4 if section_crcs or not absolute_crcs else word // 8
    for table, listed in (("__kcrctab", exports), ("__kcrctab_gpl", gpl_exports)):
        size = (kcrctab or {}).get(table, width * len(listed))
        if not listed and table not in (kcrctab or {}):
            continue
        if size is None:
            continue
        words = [(section_crcs or {}).get(symbol, 0) for symbol in listed]
        data = b"".join(struct.pack("<I", c) for c in words)
        crc_table[table] = add(table, 1, data[:size].ljust(size, b"\0"))
    if (absolute_crcs and not section_crcs) or pc_relative:
        for table, index in list(crc_table.items()):
            listed = exports if table == "__kcrctab" else gpl_exports
            count = (relocations or {}).get(table, len(listed))
            add(*_crc_relocations(word, table, index, count, 2 if pc_relative else 1))
    rodata = add(".rodata", 1, b"\0" * 64) if rodata_labels else 0
    if versions is not None:
        size = word // 8
        entries = b"".join(
            struct.pack("<Q" if is64 else "<I", crc) + name.encode().ljust(64 - size, b"\0")
            for name, crc in versions.items()
        )
        add("__versions", 1, entries)
    if extended is not None:
        add("__version_ext_crcs", 1, b"".join(struct.pack("<I", c) for c in extended.values()))
        # As C compiles the table: each name with its NUL, then the literal's own.
        blob = b"".join(n.encode() + b"\0" for n in extended) + b"\0"
        add("__version_ext_names", 1, blob if extended_names is None else extended_names)

    strtab = bytearray(b"\0")

    def name_of(text: str) -> int:
        strtab.extend(text.encode() + b"\0")
        return len(strtab) - len(text) - 1

    rows = [(0, 0, 0, 0)]  # name, value, shndx, info
    rows.append((0, 0, ksymtab, 3))  # the section symbol of __ksymtab
    rows.append((name_of("__ksymtab_strings"), 0, ksymtab, 3))
    for i, symbol in enumerate(exports):
        rows.append((name_of(f"__ksymtab_{symbol}"), 16 * i, ksymtab, 1))
    for i, symbol in enumerate(gpl_exports):
        rows.append((name_of(f"__ksymtab_{symbol}"), 16 * i, ksymtab_gpl, 1))
    for symbol, crc in (absolute_crcs or {}).items():
        rows.append((name_of(f"__crc_{symbol}"), crc, _SHN_ABS, 0x10))
    for symbol in section_crcs or {}:
        gpl = (symbol in gpl_exports) != (symbol in misplaced)
        listed = gpl_exports if symbol in gpl_exports else exports
        table = "__kcrctab_gpl" if gpl else "__kcrctab"
        if symbol in rodata_labels:
            rows.append((name_of(f"__crc_{symbol}"), 4 * listed.index(symbol), rodata, 0x10))
        elif table in crc_table:
            at = 4 * listed.index(symbol)
            rows.append((name_of(f"__crc_{symbol}"), at, crc_table[table], 0x10))
    rows.extend((name_of(symbol), 0, 0, 0x10) for symbol in undefined)
    rows.extend((name_of(symbol), 0, 0, 0x20) for symbol in weak)
    if is64:
        symtab = b"".join(struct.pack("<IBBHQQ", n, info, 0, ndx, v, 0) for n, v, ndx, info in rows)
    else:
        symtab = b"".join(struct.pack("<IIIBBH", n, v, 0, info, 0, ndx) for n, v, ndx, info in rows)
    strtab_index = add(".strtab", 3, bytes(strtab))
    add(".symtab", 2, symtab, link=strtab_index, info=1, entsize=24 if is64 else 16)
    shstrtab = bytearray(b"\0")
    offsets = []
    for name, *_ in sections:
        offsets.append(len(shstrtab))
        shstrtab.extend(name.encode() + b"\0")
    offsets.append(len(shstrtab))
    shstrtab.extend(b".shstrtab\0")
    sections.append((".shstrtab", 3, bytes(shstrtab), 0, 0, 0))

    ehsize = 64 if is64 else 52
    body = bytearray()
    placed = []
    for _, _, data, *_ in sections:
        placed.append((ehsize + len(body), len(data)))
        body.extend(data)
        body.extend(b"\0" * (-len(body) % 8))
    shoff = ehsize + len(body)
    headers = bytearray(b"\0" * (64 if is64 else 40))
    for (_, kind, _, link, info, entsize), (offset, size), name_offset in zip(
        sections, placed, offsets, strict=True
    ):
        if is64:
            headers += struct.pack(
                "<IIQQQQIIQQ", name_offset, kind, 0, 0, offset, size, link, info, 8, entsize
            )
        else:
            headers += struct.pack(
                "<IIIIIIIIII", name_offset, kind, 0, 0, offset, size, link, info, 4, entsize
            )
    ident = b"\x7fELF" + bytes([2 if is64 else 1, 1, 1]) + b"\0" * 9
    machine = 62 if is64 else 3
    count = len(sections) + 1
    if is64:
        header = ident + struct.pack(
            "<HHIQQQIHHHHHH", 1, machine, 1, 0, 0, shoff, 0, 64, 0, 0, 64, count, count - 1
        )
    else:
        header = ident + struct.pack(
            "<HHIIIIIHHHHHH", 1, machine, 1, 0, 0, shoff, 0, 52, 0, 0, 40, count, count - 1
        )
    return header + bytes(body) + bytes(headers)


@pytest.mark.parametrize("word", [32, 64])
def test_export_and_import_crcs_read_32_and_64_bit_modules(tmp_path, word):
    library = tmp_path / "otto_kmodcov.ko"
    library.write_bytes(
        _module_bytes(
            word,
            exports=("kmodcov_register", "kmodcov_unregister"),
            absolute_crcs={"kmodcov_register": 0xCD60359F},
            section_crcs={"kmodcov_unregister": 0x4CB0E9CF},
            undefined=("__crc_llvm_gcov_init",),
        )
    )
    consumer = tmp_path / "otto_kmod_demo.ko"
    consumer.write_bytes(
        _module_bytes(
            word,
            undefined=("kmodcov_register", "printk"),
            versions={"struct_module": 0xE5725C8E, "kmodcov_register": 0xCD60359F},
        )
    )
    # A weak undefined __crc_ (an export with no CRC) is no CRC.
    assert cells.export_crcs(library) == {
        "kmodcov_register": 0xCD60359F,
        "kmodcov_unregister": 0x4CB0E9CF,
    }
    assert cells.import_crcs(consumer) == {
        "struct_module": 0xE5725C8E,
        "kmodcov_register": 0xCD60359F,
    }
    assert cells.exported_symbols(library) == {"kmodcov_register", "kmodcov_unregister"}


LONG_NAME = "a_symbol_whose_name_is_far_too_long_for_a_basic_version_entry_x"


def _import_crcs_of(tmp_path, **tables) -> "dict[str, int]":
    ko = tmp_path / "consumer.ko"
    ko.write_bytes(_module_bytes(64, undefined=("kmodcov_register",), **tables))
    return cells.import_crcs(ko)


def test_the_extended_table_alone_is_read_where_it_is_present(tmp_path):
    assert _import_crcs_of(
        tmp_path,
        versions={"module_layout": 1, "kmodcov_register": 2},
        extended={"module_layout": 1, "kmodcov_register": 2, LONG_NAME: 7},
    ) == {"module_layout": 1, "kmodcov_register": 2, LONG_NAME: 7}


def test_an_extended_entry_that_conflicts_with_the_basic_one_wins(tmp_path):
    # The loader reads the extended table alone: its CRC is the one checked.
    imports = _import_crcs_of(
        tmp_path,
        versions={"module_layout": 1, "kmodcov_register": 2},
        extended={"module_layout": 1, "kmodcov_register": 3},
    )
    assert imports["kmodcov_register"] == 3


def test_an_entry_only_the_basic_table_has_is_missing_beside_an_extended_one(tmp_path):
    imports = _import_crcs_of(
        tmp_path,
        versions={"module_layout": 1, "kmodcov_register": 2},
        extended={"module_layout": 1},
    )
    assert "kmodcov_register" not in imports


KERNEL_SYMVERS = (
    "0xb3fd5fc6\tmodule_layout\tvmlinux\tEXPORT_SYMBOL\n"
    "0x5a34a45c\t__kmalloc\tvmlinux\tEXPORT_SYMBOL\n"
    "0x037a0cba\tkfree\tvmlinux\tEXPORT_SYMBOL\n"
)
KERNEL_VERSIONS = {"module_layout": 0xB3FD5FC6, "__kmalloc": 0x5A34A45C, "kfree": 0x037A0CBA}


def _library_bytes(crc: int, **overrides) -> bytes:
    tables = {
        "gpl_exports": ("kmodcov_register",),
        "absolute_crcs": {"kmodcov_register": crc},
        "undefined": ("__kmalloc", "kfree"),
        "versions": dict(KERNEL_VERSIONS),
    }
    return _module_bytes(64, **{**tables, **overrides})


def _consumer_bytes(crc: int, **overrides) -> bytes:
    tables = {
        "undefined": ("kmodcov_register", "kfree"),
        "versions": {
            "module_layout": KERNEL_VERSIONS["module_layout"],
            "kmodcov_register": crc,
            "kfree": KERNEL_VERSIONS["kfree"],
        },
    }
    return _module_bytes(64, **{**tables, **overrides})


def _versioned_build(
    tmp_path, *, library_crc: int, imported_crc: int, control_crc: "int | None" = None
):
    library = tmp_path / "otto_kmodcov.ko"
    library.write_bytes(_library_bytes(library_crc))
    kos = []
    for name, crc in (
        ("otto_kmod_demo", imported_crc),
        ("otto_kmod_demo2", library_crc),
    ):
        ko = tmp_path / f"{name}.ko"
        ko.write_bytes(_consumer_bytes(crc))
        kos.append(ko)
    control = tmp_path / "control.ko"
    control.write_bytes(
        _module_bytes(
            64,
            undefined=("kmodcov_register", "llvm_gcov_init"),
            versions={
                "module_layout": 0xB3FD5FC6,
                "kmodcov_register": library_crc if control_crc is None else control_crc,
            },
        )
    )
    kos.append(control)
    kernel_symvers = tmp_path / "kernel.symvers"
    kernel_symvers.write_text(KERNEL_SYMVERS)
    return cells.CellBuild(
        release="2.6.32.71",
        vermagic="2.6.32.71 SMP mod_unload modversions ",
        lib_ko=library,
        demo_ko=kos[0],
        demo2_ko=kos[1],
        control=cells.ControlBuild(
            ko=kos[2], expected_unresolved=frozenset({"llvm_gcov_init"}), output=""
        ),
        objects={},
        output="",
        versioned=True,
        library_symvers=None,
        kernel_symvers=kernel_symvers,
    )


def test_matching_versions_pass_assert_versions(tmp_path):
    cells.assert_versions(
        _versioned_build(tmp_path, library_crc=0x45E5BD08, imported_crc=0x45E5BD08)
    )


def test_a_zero_library_crc_fails_assert_versions(tmp_path):
    build = _versioned_build(tmp_path, library_crc=0, imported_crc=0)
    with pytest.raises(AssertionError, match="kmodcov_register"):
        cells.assert_versions(build)


def test_an_import_that_differs_from_the_export_fails_assert_versions(tmp_path):
    build = _versioned_build(tmp_path, library_crc=0x45E5BD08, imported_crc=0x12345678)
    with pytest.raises(AssertionError, match=r"otto_kmod_demo\.ko.*kmodcov_register"):
        cells.assert_versions(build)


def test_a_control_versioned_against_its_own_familys_library_passes_assert_versions(tmp_path):
    # The other family's control is built against a library of its own family, so
    # its CRCs for the registration symbols may differ from the cell's library.
    cells.assert_versions(
        _versioned_build(tmp_path, library_crc=0x45E5BD08, imported_crc=0x45E5BD08, control_crc=1)
    )


def test_a_control_with_a_zero_registration_entry_fails_assert_versions(tmp_path):
    build = _versioned_build(
        tmp_path, library_crc=0x45E5BD08, imported_crc=0x45E5BD08, control_crc=0
    )
    with pytest.raises(AssertionError, match=r"control\.ko"):
        cells.assert_versions(build)


def test_a_control_without_a_registration_entry_fails_assert_versions(tmp_path):
    build = _versioned_build(tmp_path, library_crc=0x45E5BD08, imported_crc=0x45E5BD08)
    build.control.ko.write_bytes(
        _module_bytes(64, undefined=("kmodcov_register",), versions={"module_layout": 1})
    )
    with pytest.raises(AssertionError, match=r"control\.ko.*kmodcov_register"):
        cells.assert_versions(build)


def _passing_build(tmp_path):
    return _versioned_build(tmp_path, library_crc=0x45E5BD08, imported_crc=0x45E5BD08)


def test_a_library_without_a_layout_entry_fails_assert_versions(tmp_path):
    build = _passing_build(tmp_path)
    versions = {k: v for k, v in KERNEL_VERSIONS.items() if k != "module_layout"}
    build.lib_ko.write_bytes(_library_bytes(0x45E5BD08, versions=versions))
    with pytest.raises(AssertionError, match=r"otto_kmodcov\.ko.*module_layout"):
        cells.assert_versions(build)


def test_a_consumer_kernel_entry_that_differs_from_the_tree_fails_assert_versions(tmp_path):
    build = _passing_build(tmp_path)
    versions = {"module_layout": 0xB3FD5FC6, "kmodcov_register": 0x45E5BD08, "kfree": 9}
    build.demo2_ko.write_bytes(_consumer_bytes(0x45E5BD08, versions=versions))
    with pytest.raises(AssertionError, match=r"otto_kmod_demo2\.ko.*kfree"):
        cells.assert_versions(build)


def test_a_consumer_without_a_kernel_entry_fails_assert_versions(tmp_path):
    build = _passing_build(tmp_path)
    versions = {"module_layout": 0xB3FD5FC6, "kmodcov_register": 0x45E5BD08}
    build.demo_ko.write_bytes(_consumer_bytes(0x45E5BD08, versions=versions))
    with pytest.raises(AssertionError, match=r"otto_kmod_demo\.ko.*kfree"):
        cells.assert_versions(build)


def test_a_weak_import_the_kernel_does_not_export_needs_no_entry(tmp_path):
    build = _passing_build(tmp_path)
    build.demo_ko.write_bytes(_consumer_bytes(0x45E5BD08, weak=("nobody_exports_this",)))
    cells.assert_versions(build)


def test_a_library_without_its_crc_table_fails_assert_versions(tmp_path):
    # The CRC symbols are kept; the table the loader reads them from is gone.
    build = _passing_build(tmp_path)
    build.lib_ko.write_bytes(_library_bytes(0x45E5BD08, kcrctab={"__kcrctab_gpl": None}))
    with pytest.raises(AssertionError, match=r"otto_kmodcov\.ko.*__kcrctab_gpl"):
        cells.assert_versions(build)


def test_a_library_crc_table_of_the_wrong_size_fails_assert_versions(tmp_path):
    build = _passing_build(tmp_path)
    build.lib_ko.write_bytes(_library_bytes(0x45E5BD08, kcrctab={"__kcrctab_gpl": 12}))
    with pytest.raises(AssertionError, match=r"otto_kmodcov\.ko.*__kcrctab_gpl"):
        cells.assert_versions(build)


def test_a_descriptor_crc_outside_its_export_s_table_fails(tmp_path):
    tables = {
        "exports": ("kmodcov_unregister",),
        "gpl_exports": ("kmodcov_register",),
        "section_crcs": {"kmodcov_register": 5, "kmodcov_unregister": 6},
    }
    ko = tmp_path / "otto_kmodcov.ko"
    ko.write_bytes(_module_bytes(64, **tables))
    assert cells.crc_table_problems(ko) == []
    ko.write_bytes(_module_bytes(64, misplaced=("kmodcov_register",), **tables))
    problems = cells.crc_table_problems(ko)
    assert problems == ["the CRC of kmodcov_register sits in __kcrctab, not __kcrctab_gpl"]


def test_an_unversioned_control_reads_no_module(tmp_path):
    control = cells.ControlBuild(
        ko=tmp_path / "missing.ko", expected_unresolved=frozenset({"x"}), output=""
    )
    expected = cells._expect_versions(control, tmp_path / "missing_lib.ko", versioned=False)
    assert expected == control


def test_an_unversioned_build_asks_nothing_of_versions(tmp_path):
    build = _versioned_build(tmp_path, library_crc=0, imported_crc=5)
    cells.assert_versions(dataclasses.replace(build, versioned=False))


def test_a_versioned_control_whose_crc_differs_expects_a_version_refusal():
    assert cells.version_mismatches(
        versioned=True,
        library_crcs={"kmodcov_register": 0x45E5BD08, "kmodcov_unregister": 0xECB21175},
        control_imports={"kmodcov_register": 0xF7E5793A, "kmodcov_unregister": 0xECB21175},
        control_undefined=frozenset({"kmodcov_register", "kmodcov_unregister", "llvm_gcov_init"}),
    ) == frozenset({"kmodcov_register"})


def test_a_versioned_control_whose_crcs_match_expects_none():
    assert (
        cells.version_mismatches(
            versioned=True,
            library_crcs={"kmodcov_register": 5},
            control_imports={"kmodcov_register": 5, "llvm_gcov_init": 9},
            control_undefined=frozenset({"kmodcov_register", "llvm_gcov_init"}),
        )
        == frozenset()
    )


def test_an_unversioned_control_expects_no_version_refusal():
    assert (
        cells.version_mismatches(
            versioned=False,
            library_crcs={"kmodcov_register": 5},
            control_imports={},
            control_undefined=frozenset({"kmodcov_register"}),
        )
        == frozenset()
    )


def test_a_64_bit_version_entry_with_a_high_half_is_refused(tmp_path):
    ko = tmp_path / "bad.ko"
    ko.write_bytes(_module_bytes(64, versions={"kmodcov_register": 0x1_0000_0005}))
    with pytest.raises(AssertionError, match="kmodcov_register"):
        cells.import_crcs(ko)


FIXTURE_2616_I386 = Path(__file__).parent / "fixtures" / "kmodcov_2616_i386"
"""A real pair: the library and the demo kbuild built together in one invocation with
gcc 4.7 against the 2.6.16.62 i386 guest kernel configured with CONFIG_MODVERSIONS,
the modules that loaded cleanly on that guest."""


def test_the_readers_give_a_real_2_6_16_i386_pairs_measured_crcs():
    library = FIXTURE_2616_I386 / "otto_kmodcov.ko"
    demo = FIXTURE_2616_I386 / "otto_kmod_demo.ko"
    exports = cells.export_crcs(library)
    assert exports["kmodcov_register"] == 0x569076C5
    assert exports["kmodcov_unregister"] == 0x47FA4AB9
    assert cells.exported_symbols(library) == exports.keys()
    imports = cells.import_crcs(demo)
    assert len(imports) == 15
    assert next(iter(imports.items())) == ("struct_module", 0x3F60E0E6)
    for symbol in ("kmodcov_register", "kmodcov_unregister", "__gcov_init", "__gcov_merge_add"):
        assert imports[symbol] == exports[symbol], symbol


def test_the_together_layout_links_the_consumer_and_copies_the_library(tmp_path):
    lib = tmp_path / "build" / "lib"
    lib.mkdir(parents=True)
    for name in ("Kbuild", "kmodcov.c", "kmodcov.o", "otto_kmodcov.ko", "Module.symvers"):
        (lib / name).write_text(name)
    source = tmp_path / "kmod" / "demo"
    source.mkdir(parents=True)
    top = tmp_path / "build" / "together" / "demo"
    consumer = cells.together_layout(top, lib, source)
    assert consumer == top / "demo"
    assert consumer.is_symlink()
    assert consumer.resolve() == source.resolve()
    assert (top / "Kbuild").read_text() == "obj-m := lib/ demo/\n"
    assert sorted(p.name for p in (top / "lib").iterdir()) == ["Kbuild", "kmodcov.c"]
    # Built again, the layout is made afresh and the consumer's sources stay.
    (source / "demo_main.c").write_text("int x;")
    cells.together_layout(top, lib, source)
    assert (source / "demo_main.c").read_text() == "int x;"


@pytest.mark.parametrize(
    ("text", "versioned"),
    [
        ("CONFIG_MODVERSIONS=y\n", True),
        ("# CONFIG_MODVERSIONS is not set\n", False),
    ],
)
def test_a_tree_is_versioned_when_its_config_says_so(tmp_path, text, versioned):
    (tmp_path / ".config").write_text(text)
    assert cells.tree_versioned(tmp_path) is versioned


def test_a_tree_without_a_config_reads_its_autoconf(tmp_path):
    (tmp_path / "include" / "linux").mkdir(parents=True)
    (tmp_path / "include" / "linux" / "autoconf.h").write_text("#define CONFIG_MODVERSIONS 1\n")
    assert cells.tree_versioned(tmp_path) is True


@pytest.mark.parametrize(
    ("config", "autoconf", "versioned"),
    [
        ("CONFIG_MODVERSIONS=y\n", "#define CONFIG_MODVERSIONS 1\n", True),
        ("# CONFIG_MODVERSIONS is not set\n", "#define CONFIG_X86_64 1\n", False),
    ],
)
def test_a_tree_whose_config_and_autoconf_agree_is_read(tmp_path, config, autoconf, versioned):
    (tmp_path / ".config").write_text(config)
    (tmp_path / "include" / "generated").mkdir(parents=True)
    (tmp_path / "include" / "generated" / "autoconf.h").write_text(autoconf)
    assert cells.tree_versioned(tmp_path) is versioned


@pytest.mark.parametrize(
    ("config", "autoconf"),
    [
        ("CONFIG_MODVERSIONS=y\n", "#define CONFIG_X86_64 1\n"),
        ("# CONFIG_MODVERSIONS is not set\n", "#define CONFIG_MODVERSIONS 1\n"),
    ],
)
def test_a_tree_whose_config_and_autoconf_disagree_is_refused(tmp_path, config, autoconf):
    (tmp_path / ".config").write_text(config)
    (tmp_path / "include" / "linux").mkdir(parents=True)
    (tmp_path / "include" / "linux" / "autoconf.h").write_text(autoconf)
    with pytest.raises(AssertionError, match="disagree about CONFIG_MODVERSIONS"):
        cells.tree_versioned(tmp_path)


def test_an_elf_of_an_unknown_class_is_refused(tmp_path):
    ko = tmp_path / "bad.ko"
    data = bytearray(_module_bytes(64))
    data[4] = 3
    ko.write_bytes(bytes(data))
    with pytest.raises(AssertionError, match="ELF32 nor ELF64"):
        cells.export_crcs(ko)


def test_tmp_prefixed_gcno_pairs_with_its_unit(tmp_path):
    from otto.coverage.pairing import GcnoIndex, notes_for_stem

    demo = tmp_path / "demo"
    demo.mkdir()
    for name in (".tmp_demo_main.gcno", "demo_parse.gcno"):
        (demo / name).write_bytes(b"oncg")
    notes = cells.unit_notes(demo)
    assert notes == {
        "demo_main": demo / ".tmp_demo_main.gcno",
        "demo_parse": demo / "demo_parse.gcno",
    }
    # The .gcda the library writes is named after the object, prefix and all, and a
    # report pairs it, or the unit's plain name, with these notes.
    assert cells.gcda_name(notes["demo_main"]) == ".tmp_demo_main.gcda"
    index = GcnoIndex(tmp_path)
    assert notes_for_stem(PurePosixPath(demo / ".tmp_demo_main"), index) == notes["demo_main"]
    assert notes_for_stem(PurePosixPath(demo / "demo_main"), index) == notes["demo_main"]


def test_a_unit_with_both_names_is_refused(tmp_path):
    for name in (".tmp_demo_main.gcno", "demo_main.gcno"):
        (tmp_path / name).write_bytes(b"oncg")
    with pytest.raises(AssertionError, match="demo_main"):
        cells.unit_notes(tmp_path)


# --- The loader-visible tables, exactly.


@pytest.mark.parametrize("word", [32, 64])
@pytest.mark.parametrize("factor", [0.5, 2])
def test_an_absolute_era_crc_table_of_the_wrong_size_is_refused(tmp_path, word, factor):
    ko = tmp_path / "otto_kmodcov.ko"
    tables = {"gpl_exports": ("a", "b"), "absolute_crcs": {"a": 1, "b": 2}}
    ko.write_bytes(_module_bytes(word, **tables))
    assert cells.crc_table_problems(ko) == []
    size = int(2 * word // 8 * factor)
    ko.write_bytes(_module_bytes(word, kcrctab={"__kcrctab_gpl": size}, **tables))
    assert cells.crc_table_problems(ko) == [
        f"__kcrctab_gpl holds {size} bytes, not {2 * word // 8} (2 export(s) of {word // 8} bytes)"
    ]


@pytest.mark.parametrize("factor", [0.5, 2])
def test_a_label_era_crc_table_of_the_wrong_size_is_refused(tmp_path, factor):
    ko = tmp_path / "otto_kmodcov.ko"
    tables = {"gpl_exports": ("a", "b"), "section_crcs": {"a": 1, "b": 2}}
    size = int(8 * factor)
    ko.write_bytes(_module_bytes(64, kcrctab={"__kcrctab_gpl": size}, **tables))
    assert cells.crc_table_problems(ko) == [
        f"__kcrctab_gpl holds {size} bytes, not 8 (2 export(s) of 4 bytes)"
    ]


def test_an_absolute_era_crc_table_needs_one_relocation_per_export(tmp_path):
    ko = tmp_path / "otto_kmodcov.ko"
    tables = {"gpl_exports": ("a", "b"), "absolute_crcs": {"a": 1, "b": 2}}
    ko.write_bytes(_module_bytes(64, relocations={"__kcrctab_gpl": 1}, **tables))
    assert cells.crc_table_problems(ko) == ["__kcrctab_gpl has 1 relocation(s) for 2 export(s)"]


def _extended_consumer(tmp_path, **tables) -> Path:
    ko = tmp_path / "consumer.ko"
    ko.write_bytes(_module_bytes(64, undefined=("kmodcov_register",), **tables))
    return ko


@pytest.mark.parametrize(
    ("names", "message"),
    [
        (b"module_layout\0kmodcov_register\0more\0", "more than 2 names"),
        (b"module_layout\0kmodcov_register\0\0\0", "more than 2 names"),
        (b"module_layout\0module_layout\0\0", "names module_layout twice"),
        (b"module_layout\0kmodcov_register", "fewer than 2 names"),
        (b"module_layout\0", "fewer than 2 names"),
    ],
    ids=["extra-name", "two-extra-nuls", "duplicate", "unterminated", "short"],
)
def test_damaged_extended_names_are_refused(tmp_path, names, message):
    ko = _extended_consumer(
        tmp_path, extended={"module_layout": 1, "kmodcov_register": 2}, extended_names=names
    )
    with pytest.raises(AssertionError, match=message):
        cells.import_crcs(ko)


def test_an_extended_crc_table_of_a_ragged_size_is_refused(tmp_path):
    ko = _extended_consumer(tmp_path, extended={"module_layout": 1})
    data = bytearray(ko.read_bytes())
    elf = cells._read_elf(ko)
    assert elf.sections["__version_ext_crcs"][1] == 4
    # Lengthen the CRC section's recorded size by two bytes.
    shoff = struct.unpack_from("<Q", data, 0x28)[0]
    index = elf.names.index("__version_ext_crcs")
    struct.pack_into("<Q", data, shoff + 64 * index + 0x20, 6)
    ko.write_bytes(bytes(data))
    with pytest.raises(AssertionError, match="not a whole number of CRCs"):
        cells.import_crcs(ko)


def test_an_empty_extended_name_keeps_its_place(tmp_path):
    ko = _extended_consumer(
        tmp_path,
        extended={"module_layout": 1, "x": 2, "kmodcov_register": 3},
        extended_names=b"module_layout\0\0kmodcov_register\0\0",
    )
    assert cells.import_crcs(ko) == {"module_layout": 1, "": 2, "kmodcov_register": 3}


@pytest.mark.parametrize("names", [b"module_layout\0kfree\0\0", b"module_layout\0kfree\0"])
def test_extended_names_with_or_without_the_literal_s_own_nul_are_read(tmp_path, names):
    ko = _extended_consumer(
        tmp_path, extended={"module_layout": 1, "kfree": 2}, extended_names=names
    )
    assert cells.import_crcs(ko) == {"module_layout": 1, "kfree": 2}


def test_a_descriptor_era_crc_label_in_rodata_is_refused(tmp_path):
    ko = tmp_path / "otto_kmodcov.ko"
    tables = {"gpl_exports": ("a",), "section_crcs": {"a": 5}}
    ko.write_bytes(_module_bytes(64, rodata_labels=("a",), **tables))
    assert cells.crc_table_problems(ko) == ["the CRC of a sits in .rodata, not __kcrctab_gpl"]


def test_a_relative_crc_label_in_rodata_is_accepted(tmp_path):
    ko = tmp_path / "otto_kmodcov.ko"
    tables = {"gpl_exports": ("a",), "section_crcs": {"a": 5}}
    ko.write_bytes(_module_bytes(64, rodata_labels=("a",), pc_relative=True, **tables))
    assert cells.crc_table_problems(ko) == []


def test_a_strong_crc_reference_needs_a_kernel_entry(tmp_path):
    build = _passing_build(tmp_path)
    build.demo_ko.write_bytes(
        _consumer_bytes(0x45E5BD08, undefined=("kmodcov_register", "kfree", "__crc_missing"))
    )
    with pytest.raises(AssertionError, match="__crc_missing"):
        cells.assert_versions(build)


def test_a_weak_crc_reference_needs_no_entry(tmp_path):
    build = _passing_build(tmp_path)
    build.demo_ko.write_bytes(_consumer_bytes(0x45E5BD08, weak=("__crc_missing",)))
    cells.assert_versions(build)


def test_a_symvers_listing_a_symbol_twice_with_two_crcs_is_refused(tmp_path):
    symvers = tmp_path / "Module.symvers"
    symvers.write_text("0x1\tprintk\tvmlinux\n0x2\tprintk\tvmlinux\n")
    with pytest.raises(AssertionError, match="printk"):
        cells._symvers_crcs(symvers)


def test_a_crlf_tree_is_read_like_any_other(tmp_path):
    (tmp_path / ".config").write_bytes(b"CONFIG_MODVERSIONS=y\r\n")
    (tmp_path / "include" / "linux").mkdir(parents=True)
    (tmp_path / "include" / "linux" / "autoconf.h").write_bytes(b"#define CONFIG_MODVERSIONS 1\r\n")
    assert cells.tree_versioned(tmp_path) is True


# The four guest lists: plain images carry conformance, debug bases a round trip.


@pytest.mark.usefixtures("published_all")
def test_default_cells_are_the_22_plain_cells(monkeypatch):
    assert kmodcov_routes.conformance_guests() == PLAIN
    assert cells.default_cells() == [f"{g}/gcc" for g in PLAIN]
    assert clang_cells() == [f"{g}/clang21" for g in PLAIN]
    monkeypatch.delenv("OTTO_KMODCOV_GUEST_CELLS", raising=False)
    ids = [c.id for c in cells.cells_from_env()]
    assert len(ids) == len(set(ids)) == 22
    assert sorted(ids) == sorted(f"{g}/{r}" for g in PLAIN for r in ROUTES)


@pytest.mark.usefixtures("published_all")
def test_a_debug_base_is_buildable_but_no_default_cell(monkeypatch):
    assert "kg2625-64" in kmodcov_routes.buildable_guests()
    assert "kg2625-64-plain" in kmodcov_routes.buildable_guests()
    assert "kg54-64-gcov" not in kmodcov_routes.buildable_guests()
    assert cells.cell("kg2625-64/gcc").column == "kg2625-64-gcc"
    assert cells.cell("kg2625-64-plain/clang21").column == "kg2625-64-plain-clang"
    monkeypatch.delenv("OTTO_KMODCOV_GUEST_CELLS", raising=False)
    assert not [c for c in cells.cells_from_env() if c.guest == "kg2625-64"]


@pytest.mark.usefixtures("published_all")
def test_a_tree_missing_from_route_support_is_an_error(tmp_path, monkeypatch):
    data = kmodcov_routes.route_support()
    del data["6.17-x86_64-plain"]
    _support_file(tmp_path, monkeypatch, data)
    with pytest.raises(kmodcov_routes.RouteSupportMissing, match=r"6\.17-x86_64-plain") as caught:
        clang_cells()
    assert caught.value.tree == "6.17-x86_64-plain"


@pytest.mark.usefixtures("published_all")
def test_a_debug_tree_missing_from_route_support_is_an_error(tmp_path, monkeypatch):
    data = kmodcov_routes.route_support()
    del data["2.6.32-guest"]
    _support_file(tmp_path, monkeypatch, data)
    with pytest.raises(kmodcov_routes.RouteSupportMissing, match=r"2\.6\.32-guest"):
        kmodcov_routes.route_support()
    with pytest.raises(kmodcov_routes.RouteSupportMissing, match=r"2\.6\.32-guest"):
        guest_profiles()


@pytest.mark.usefixtures("published_all")
def test_round_trip_cells_are_the_eleven_debug_bases_with_gcc():
    assert kmodcov_routes.round_trip_guests() == [*FIVE, *NEWER]
    assert cells.round_trip_cells() == [f"{g}/gcc" for g in [*FIVE, *NEWER]]
    published = set(kmodcov_guests.GUESTS)
    lists = [
        set(kmodcov_routes.conformance_guests()),
        set(method_guests()),
        set(kmodcov_routes.round_trip_guests()),
    ]
    assert set.union(*lists) == published
    assert sum(len(s) for s in lists) == len(published)


# --- Version controls on the kbuild route: a built module's version data rewritten.


def _section_size(ko: Path, name: str) -> "int | None":
    where = cells._read_elf(ko).sections.get(name)
    return None if where is None else where[1]


def test_a_real_consumer_without_its_version_table_has_no_entries(tmp_path):
    demo = FIXTURE_2616_I386 / "otto_kmod_demo.ko"
    out = cells.without_version_tables(demo, tmp_path / "no-table.ko")
    assert cells.import_crcs(out) == {}
    assert _section_size(out, "__versions") is None
    # Renamed, not removed: the module is otherwise the one built.
    assert len(out.read_bytes()) == len(demo.read_bytes())
    assert cells._undefined_symbols(out) == cells._undefined_symbols(demo)


def test_a_real_consumer_missing_one_entry_keeps_every_other_in_order(tmp_path):
    demo = FIXTURE_2616_I386 / "otto_kmod_demo.ko"
    before = cells.import_crcs(demo)
    out = cells.without_version_entry(demo, "kmodcov_register", tmp_path / "missing.ko")
    after = cells.import_crcs(out)
    assert list(after.items()) == [(k, v) for k, v in before.items() if k != "kmodcov_register"]
    assert _section_size(out, "__versions") == _section_size(demo, "__versions") - 64


def test_a_real_consumer_with_a_wrong_crc_differs_in_that_entry_only(tmp_path):
    demo = FIXTURE_2616_I386 / "otto_kmod_demo.ko"
    before = cells.import_crcs(demo)
    out = cells.with_wrong_version(demo, "kmodcov_register", tmp_path / "wrong.ko")
    after = cells.import_crcs(out)
    assert after["kmodcov_register"] == before["kmodcov_register"] ^ 0xFFFFFFFF
    assert {k: v for k, v in after.items() if k != "kmodcov_register"} == {
        k: v for k, v in before.items() if k != "kmodcov_register"
    }


def test_a_real_library_without_export_crcs_has_no_crc_table_the_loader_reads(tmp_path):
    library = FIXTURE_2616_I386 / "otto_kmodcov.ko"
    assert cells.crc_table_problems(library) == []
    out = cells.without_export_crcs(library, tmp_path / "no-crcs.ko")
    problems = cells.crc_table_problems(out)
    assert problems, problems
    assert all("but no __kcrctab" in p for p in problems), problems
    assert _section_size(out, "__kcrctab") is None
    assert _section_size(out, "__kcrctab_gpl") is None
    assert cells.exported_symbols(out) == cells.exported_symbols(library)


def test_what_a_real_consumer_takes_from_its_library():
    assert cells.taken_from(
        FIXTURE_2616_I386 / "otto_kmod_demo.ko", FIXTURE_2616_I386 / "otto_kmodcov.ko"
    ) == {"kmodcov_register", "kmodcov_unregister", "__gcov_init", "__gcov_merge_add"}


def _real_controls(tmp_path) -> "dict[str, Path]":
    """The four controls of a real gcc cell's modules, as the check of them takes them."""
    library, demo = (FIXTURE_2616_I386 / n for n in ("otto_kmodcov.ko", "otto_kmod_demo.ko"))
    symbol = "kmodcov_register"
    return {
        "library": library,
        "consumer": demo,
        "no_table": cells.without_version_tables(demo, tmp_path / "no-table.ko"),
        "missing": cells.without_version_entry(demo, symbol, tmp_path / "missing.ko"),
        "wrong": cells.with_wrong_version(demo, symbol, tmp_path / "wrong.ko"),
        "bare_library": cells.without_export_crcs(library, tmp_path / "bare.ko"),
    }


def test_the_controls_of_a_real_cell_have_their_one_defect_each(tmp_path):
    cells.assert_version_controls(symbol="kmodcov_register", **_real_controls(tmp_path))


def _kept_table(good: "dict[str, Path]", out: Path) -> Path:
    # Every entry dropped, the section itself still there: not the defect it is meant to be.
    ko = good["consumer"]
    for i, symbol in enumerate(cells.import_crcs(good["consumer"])):
        ko = cells.without_version_entry(ko, symbol, out.with_suffix(f".{i}.ko"))
    return ko


@pytest.mark.parametrize(
    ("control", "damage", "message"),
    [
        ("no_table", _kept_table, r"still has \['__versions'\]"),
        (
            "missing",
            lambda good, out: cells.with_wrong_version(good["missing"], "kmodcov_unregister", out),
            "not .* entries less kmodcov_register's",
        ),
        ("missing", lambda good, out: good["consumer"], "not .* entries less kmodcov_register's"),
        (
            "wrong",
            lambda good, out: cells.with_wrong_version(good["wrong"], "kmodcov_unregister", out),
            "another entry than kmodcov_register's differs",
        ),
        ("wrong", lambda good, out: good["consumer"], "kmodcov_register's CRC"),
        ("wrong", lambda good, out: good["missing"], "kmodcov_register's CRC"),
        ("bare_library", lambda good, out: good["library"], r"still has \['__kcrctab"),
        (
            "bare_library",
            lambda good, out: cells.without_version_tables(good["bare_library"], out),
            "its own version entries are not",
        ),
    ],
    ids=[
        "an empty table left in",
        "another entry damaged beside the missing one",
        "nothing missing",
        "a second wrong entry",
        "no wrong entry",
        "the wrong entry missing",
        "export CRCs left in",
        "the library's own versions gone too",
    ],
)
def test_a_control_with_another_defect_than_its_own_is_refused(tmp_path, control, damage, message):
    good = _real_controls(tmp_path)
    bad = {**good, control: damage(good, tmp_path / "bad.ko")}
    with pytest.raises(AssertionError, match=message):
        cells.assert_version_controls(symbol="kmodcov_register", **bad)


def test_one_export_crc_table_of_two_left_in_a_bare_library_is_refused(tmp_path):
    # Either license's table alone is still read by the loader.
    good = _real_controls(tmp_path)
    versions = dict(KERNEL_VERSIONS)
    library, bare = tmp_path / "two-tables.ko", tmp_path / "one-table.ko"
    crcs = {"a": 5, "kmodcov_register": cells.export_crcs(good["library"])["kmodcov_register"]}
    tables = {
        "exports": ("a",),
        "gpl_exports": ("kmodcov_register",),
        "section_crcs": crcs,
        "versions": versions,
    }
    library.write_bytes(_module_bytes(64, **tables))
    bare.write_bytes(_module_bytes(64, **tables, kcrctab={"__kcrctab_gpl": None}))
    with pytest.raises(AssertionError, match=r"still has \['__kcrctab'\]"):
        cells.assert_version_controls(
            symbol="kmodcov_register", **{**good, "library": library, "bare_library": bare}
        )


@pytest.mark.parametrize("cached", [True, False], ids=["cached build", "built here"])
def test_a_control_that_cannot_be_built_still_has_its_cells_provenance(
    tmp_path, monkeypatch, cached
):
    from tests.e2e.cov import test_kmodcov_versions_e2e as versions

    cell = types.SimpleNamespace(column="kg-plain/gcc", id="kg-plain/gcc")
    build = types.SimpleNamespace(release="5.15.0-plain")
    config = types.SimpleNamespace(stash=pytest.Stash())
    built = []
    monkeypatch.setattr(versions, "IN_PLACE_TREES", [])
    monkeypatch.setattr(versions, "compiler_version", lambda c: "11.4.0")
    monkeypatch.setattr(versions, "build_cell", lambda c, scratch: built.append(c) or build)

    def no_control(*args):
        raise AssertionError("the damaged module cannot be made")

    monkeypatch.setattr(versions, "_version_cell", no_control)
    with pytest.raises(AssertionError, match="cannot be made"):
        versions.prepare_cell(
            config, cell, build if cached else None, tmp_path, tmp_path, tmp_path / "backup"
        )
    assert built == ([] if cached else [cell])
    noted = config.stash[TOOLCHAINS_KEY]["kg-plain/gcc"]
    assert (noted.compiler_version, noted.kernel_release) == ("11.4.0", "5.15.0-plain")


def _staging_failure_record(tmp_path, monkeypatch, module, *, noted_before: bool) -> dict:
    """The record of a test of *module* whose cell's tree could not be staged."""
    column = "kg515-64-plain-gcc"
    monkeypatch.setattr(module, "CELLS", [cells.cell("kg515-64-plain/gcc")])
    config = types.SimpleNamespace(stash=pytest.Stash())
    if noted_before:
        # The other module of the same column ran first and noted its own build.
        note_toolchain(
            config, Toolchain(column, {}, compiler_version="11.4.0", kernel_release="5.15.227")
        )

    def unstaged(trees):
        raise RuntimeError(f"no tree for {trees}")

    request = types.SimpleNamespace(param=column, config=config)
    setup = module.kmodcov_guest.__wrapped__
    stager, builds = types.SimpleNamespace(hold=unstaged), cells.CellBuildCache()

    def set_up() -> None:
        started = setup(request, None, stager, builds)
        next(started)  # the conformance fixture is a generator

    with pytest.raises(RuntimeError, match="no tree for"):
        set_up()
    contract = next(
        s.contract
        for s in SURFACES
        if s.venue == GUEST and Path(module.__file__).name in s.contract
    )
    item = types.SimpleNamespace(
        nodeid=f"{contract}[x]",
        config=config,
        callspec=types.SimpleNamespace(params={"kmodcov_guest": column}),
    )
    assert profile_of_item(item) == (column, GUEST)
    record = observation_record(
        item=item, profile=column, venue=GUEST, outcome="error", summary=None
    )
    return {k: v for k, v in record.items() if k != "run_id"}


@pytest.mark.usefixtures("published_all")
@pytest.mark.parametrize(
    "name", ["test_kmodcov_versions_e2e", "test_kmodcov_conformance_e2e"], ids=["versions", "conf"]
)
def test_a_staging_failure_is_recorded_the_same_whichever_module_ran_first(
    tmp_path, monkeypatch, name
):
    module = importlib.import_module(f"tests.e2e.cov.{name}")
    alone = _staging_failure_record(tmp_path, monkeypatch, module, noted_before=False)
    after = _staging_failure_record(tmp_path, monkeypatch, module, noted_before=True)
    assert alone == after
    # No build of its own, so nothing measured: the collator discards such a record.
    assert (alone["compiler_version"], alone["kernel_release"]) == (None, None)


class _LoggedHost:
    """A guest whose kernel log is a ring of *size* lines; a push prints *per_push* lines."""

    def __init__(self, boot: "list[str]", *, size: int = 100, per_push: "tuple[str, ...]" = ()):
        self.lines, self.size, self.per_push = list(boot), size, per_push
        self.pushed: "list[str]" = []

    def _print(self, *lines: str) -> None:
        self.lines = [*self.lines, *lines][-self.size :]

    async def exec(self, cmd: str):
        output = ""
        if cmd == "dmesg":
            output = "\n".join(self.lines)
        elif cmd == "uname -r":
            output = "5.15.227"
        elif cmd.endswith("> /dev/kmsg"):
            self._print(shlex.split(cmd)[1])
        elif "tainted" in cmd:
            output = "0"
        return types.SimpleNamespace(retcode=0, output=output)

    async def put(self, ko, where):
        self.pushed.append(ko.name)
        self._print(*self.per_push)
        return types.SimpleNamespace(status=types.SimpleNamespace(is_ok=True))


def _start_clean(tmp_path, host: _LoggedHost) -> None:
    from tests.e2e.cov import test_kmodcov_versions_e2e as versions

    session = versions.CellSession(
        cells.cell("kg515-64-plain/gcc"), None, tmp_path, tmp_path / "scratch"
    )
    guest = versions.Guest(session, host, cells.KernelLogWatch.marker_for("wrong-crc"))
    asyncio.run(versions.start_clean(guest, "5.15.227", [Path("a.ko"), Path("b.ko")]))


@pytest.mark.usefixtures("published_all")
def test_a_clean_boot_and_clean_pushes_start_a_control(tmp_path):
    host = _LoggedHost(["Linux version 5.15.227"], per_push=("eth0: link up",))
    _start_clean(tmp_path, host)
    assert host.pushed == ["a.ko", "b.ko"]
    assert host.lines[-1] == "OTTO_KMODCOV_TEST wrong-crc"
    assert (tmp_path / "boot-dmesg.txt").read_text() == "Linux version 5.15.227"


@pytest.mark.usefixtures("published_all")
def test_a_fault_in_the_saved_boot_log_fails_the_control_before_anything_is_pushed(tmp_path):
    # The pushes would wrap it out of the ring.
    host = _LoggedHost(["WARNING: at boot"], size=3, per_push=("x", "y"))
    with pytest.raises(AssertionError, match=r"after boot.*WARNING: at boot"):
        _start_clean(tmp_path, host)
    assert host.pushed == []
    assert "WARNING: at boot" in (tmp_path / "boot-dmesg.txt").read_text()


@pytest.mark.usefixtures("published_all")
def test_a_fault_while_the_modules_are_pushed_fails_the_control(tmp_path):
    with pytest.raises(AssertionError, match=r"pushing.*BUG: bad page state"):
        _start_clean(tmp_path, _LoggedHost(["boot"], per_push=("BUG: bad page state",)))


@pytest.mark.usefixtures("published_all")
def test_a_log_that_wraps_while_the_modules_are_pushed_fails_the_control(tmp_path):
    host = _LoggedHost(["boot"], size=3, per_push=("BUG: bad page state", "x", "y", "z"))
    with pytest.raises(AssertionError, match="wrapped past"):
        _start_clean(tmp_path, host)


def _prepare(tmp_path, monkeypatch, host: _LoggedHost) -> _kmodcov_session.CellSession:
    """What the conformance cells and the round trip do between the boot and the first test."""
    host.close = _nothing
    monkeypatch.setattr(_kmodcov_session, "host_for", _answering(host))
    session = _kmodcov_session.CellSession(
        cells.cell("kg515-64-plain/gcc"),
        types.SimpleNamespace(vermagic="5.15.227 SMP mod_unload"),
        tmp_path,
        tmp_path / "scratch",
    )
    assert asyncio.run(_kmodcov_session.prepare(session, [Path("a.ko")])) == "5.15.227"
    return session


async def _nothing() -> None:
    pass


def _answering(host: _LoggedHost):
    async def host_for(session):
        return host

    return host_for


@pytest.mark.usefixtures("published_all")
def test_a_boot_fault_fails_a_cell_before_its_modules_are_pushed(tmp_path, monkeypatch):
    host = _LoggedHost(["WARNING: at boot"], size=3, per_push=("x", "y", "z"))
    with pytest.raises(AssertionError, match=r"after boot.*WARNING: at boot"):
        _prepare(tmp_path, monkeypatch, host)
    assert host.pushed == []
    assert "WARNING: at boot" in (tmp_path / "boot-dmesg.txt").read_text()


@pytest.mark.usefixtures("published_all")
def test_a_log_that_wraps_while_a_cells_modules_are_pushed_fails_the_cell(tmp_path, monkeypatch):
    host = _LoggedHost(["boot"], size=3, per_push=("BUG: bad page state", "x", "y", "z"))
    with pytest.raises(AssertionError, match="wrapped past"):
        _prepare(tmp_path, monkeypatch, host)


@pytest.mark.usefixtures("published_all")
def test_a_line_after_a_cells_pushes_is_read_by_its_first_test(tmp_path, monkeypatch):
    host = _LoggedHost(["boot"], per_push=("eth0: link up",))
    session = _prepare(tmp_path, monkeypatch, host)
    host.lines.append("BUG: after the pushes")
    first = _kmodcov_session.Guest(session, host, cells.KernelLogWatch.marker_for("first"))
    assert asyncio.run(first.open_window()) == ["BUG: after the pushes"]


@pytest.mark.usefixtures("published_all")
def test_a_round_trip_repeated_on_one_boot_writes_a_marker_of_its_own_each_time(
    tmp_path, monkeypatch
):
    # pytest-repeat runs one item several times on the module's one boot.
    from tests.e2e.cov import test_kmodcov_debug_round_trip_e2e as round_trip

    host = _LoggedHost(["boot"])
    session = _prepare(tmp_path, monkeypatch, host)
    monkeypatch.setattr(round_trip, "host_for", _answering(host))
    monkeypatch.setattr(round_trip, "unload_all", _stop_after_the_window(host))
    for name in ("test_it[kg-1-2]", "test_it[kg-2-2]"):
        request = types.SimpleNamespace(node=types.SimpleNamespace(name=name))
        with pytest.raises(_WindowOpened):
            asyncio.run(round_trip.test_library_round_trips_under_the_checks(session, request))
    marks = [line for line in host.lines if line.startswith("OTTO_KMODCOV_TEST test_it")]
    assert marks == ["OTTO_KMODCOV_TEST test_it[kg-1-2]", "OTTO_KMODCOV_TEST test_it[kg-2-2]"]


class _WindowOpened(Exception):  # noqa: N818 -- reads as the event it reports
    pass


def _stop_after_the_window(host: _LoggedHost):
    """An ``unload_all`` after which the first ``insmod`` stops the test: its window is open."""
    answer = _LoggedHost.exec

    async def stop_at_insmod(cmd: str):
        if cmd.startswith("insmod"):
            raise _WindowOpened
        return await answer(host, cmd)

    async def unload_all(_):
        host.exec = stop_at_insmod

    return unload_all


def _both_tables(tmp_path) -> Path:
    ko = tmp_path / "consumer.ko"
    versions = {"module_layout": 1, "kmodcov_register": 2, "kfree": 3}
    ko.write_bytes(
        _module_bytes(
            64, undefined=("kmodcov_register", "kfree"), versions=versions, extended=versions
        )
    )
    return ko


def test_every_version_table_of_a_module_is_renamed_away(tmp_path):
    out = cells.without_version_tables(_both_tables(tmp_path), tmp_path / "out.ko")
    for name in ("__versions", "__version_ext_crcs", "__version_ext_names"):
        assert _section_size(out, name) is None, name
    assert cells.import_crcs(out) == {}


def test_an_entry_is_dropped_from_the_basic_and_the_extended_tables(tmp_path):
    ko = _both_tables(tmp_path)
    out = cells.without_version_entry(ko, "kmodcov_register", tmp_path / "out.ko")
    assert cells.import_crcs(out) == {"module_layout": 1, "kfree": 3}
    assert _section_size(out, "__version_ext_crcs") == 8
    assert _section_size(out, "__versions") == 128
    names = cells._read_elf(out).section("__version_ext_names")
    assert names == b"module_layout\0kfree\0\0"
    # The basic table, read alone, lacks the entry too.
    basic = tmp_path / "basic.ko"
    basic.write_bytes(
        _module_bytes(64, undefined=("kmodcov_register",), versions={"module_layout": 1, "x": 2})
    )
    dropped = cells.without_version_entry(basic, "x", tmp_path / "basic-out.ko")
    assert cells.import_crcs(dropped) == {"module_layout": 1}


def test_a_wrong_crc_is_written_to_every_table_and_is_never_zero(tmp_path):
    ko = tmp_path / "consumer.ko"
    versions = {"module_layout": 1, "kmodcov_register": 0xFFFFFFFF}
    ko.write_bytes(
        _module_bytes(64, undefined=("kmodcov_register",), versions=versions, extended=versions)
    )
    out = cells.with_wrong_version(ko, "kmodcov_register", tmp_path / "out.ko")
    assert cells.import_crcs(out) == {"module_layout": 1, "kmodcov_register": 1}
    # The basic table, which the loader does not read beside the extended one, too.
    entry = cells._read_elf(out).section("__versions")[64:72]
    assert struct.unpack("<Q", entry)[0] == 1


@pytest.mark.parametrize("word", [32, 64])
def test_a_wrong_crc_in_a_basic_table_of_either_word_size(tmp_path, word):
    ko = tmp_path / "consumer.ko"
    ko.write_bytes(
        _module_bytes(word, undefined=("s",), versions={"module_layout": 7, "s": 0x12345678})
    )
    out = cells.with_wrong_version(ko, "s", tmp_path / "out.ko")
    assert cells.import_crcs(out) == {"module_layout": 7, "s": 0x12345678 ^ 0xFFFFFFFF}


def test_a_descriptor_era_library_loses_both_crc_tables(tmp_path):
    ko = tmp_path / "otto_kmodcov.ko"
    ko.write_bytes(
        _module_bytes(
            64,
            exports=("a",),
            gpl_exports=("kmodcov_register",),
            section_crcs={"a": 5, "kmodcov_register": 6},
        )
    )
    out = cells.without_export_crcs(ko, tmp_path / "out.ko")
    assert cells.crc_table_problems(out) == [
        "1 export(s) in __ksymtab but no __kcrctab",
        "1 export(s) in __ksymtab_gpl but no __kcrctab_gpl",
        # The labels stay where they were, in tables the loader no longer finds.
        "the CRC of a sits in X_kcrctab, not __kcrctab",
        "the CRC of kmodcov_register sits in X_kcrctab_gpl, not __kcrctab_gpl",
    ]


@pytest.mark.parametrize(
    ("rewrite", "message"),
    [
        (
            lambda ko, out: cells.without_version_entry(ko, "absent", out),
            "no version entry for absent",
        ),
        (
            lambda ko, out: cells.with_wrong_version(ko, "absent", out),
            "no version entry for absent",
        ),
    ],
    ids=["drop", "break"],
)
def test_rewriting_an_entry_the_module_does_not_have_is_refused(tmp_path, rewrite, message):
    ko = tmp_path / "consumer.ko"
    ko.write_bytes(_module_bytes(64, undefined=("s",), versions={"module_layout": 1, "s": 2}))
    with pytest.raises(AssertionError, match=message):
        rewrite(ko, tmp_path / "out.ko")


def test_a_module_with_no_version_table_cannot_lose_one(tmp_path):
    ko = tmp_path / "consumer.ko"
    ko.write_bytes(_module_bytes(64, undefined=("s",)))
    with pytest.raises(AssertionError, match="no version table"):
        cells.without_version_tables(ko, tmp_path / "out.ko")


def test_a_library_with_no_crc_table_cannot_lose_one(tmp_path):
    ko = tmp_path / "otto_kmodcov.ko"
    ko.write_bytes(_module_bytes(64, exports=("a",), kcrctab={"__kcrctab": None}))
    with pytest.raises(AssertionError, match="no CRC table"):
        cells.without_export_crcs(ko, tmp_path / "out.ko")


@pytest.mark.parametrize(
    ("symvers", "layout"),
    [
        ("0x1\tstruct_module\tvmlinux\n0x2\tkfree\tvmlinux\n", "struct_module"),
        (KERNEL_SYMVERS, "module_layout"),
    ],
)
def test_the_layout_symbol_is_read_from_the_trees_symvers(tmp_path, symvers, layout):
    path = tmp_path / "Module.symvers"
    path.write_text(symvers)
    assert cells.layout_symbol(path) == layout


def test_a_64_bit_module_loses_one_middle_entry_and_keeps_its_other_sections(tmp_path):
    ko = tmp_path / "otto_kmod_demo.ko"
    versions = {"module_layout": 0xB3FD5FC6, "kmodcov_register": 0x11, "kfree": 0x037A0CBA}
    ko.write_bytes(_consumer_bytes(0x11, versions=versions))
    out = cells.without_version_entry(ko, "kmodcov_register", tmp_path / "out.ko")
    assert list(cells.import_crcs(out).items()) == [
        ("module_layout", 0xB3FD5FC6),
        ("kfree", 0x037A0CBA),
    ]
    assert _section_size(out, "__versions") == 128
    before, after = cells._read_elf(ko), cells._read_elf(out)
    for name in before.sections:
        if name != "__versions":
            assert after.section(name) == before.section(name), name
    assert after.symbols == before.symbols


def _cached_build(tmp_path, compiler: str) -> "cells.CellBuild":
    tree = tmp_path / "tree"
    tree.mkdir(parents=True)
    (tree / "Module.symvers").write_text(KERNEL_SYMVERS)
    built = tmp_path / "build"
    built.mkdir(parents=True)
    for name in ("otto_kmodcov.ko", "otto_kmod_demo.ko", "Module.symvers"):
        (built / name).write_text(name)
    return cells.CellBuild(
        release="2.6.25.20",
        vermagic="2.6.25.20 SMP",
        lib_ko=built / "otto_kmodcov.ko",
        demo_ko=built / "otto_kmod_demo.ko",
        demo2_ko=built / "otto_kmod_demo.ko",
        control=cells.ControlBuild(built / "otto_kmod_demo.ko", frozenset(), ""),
        objects={},
        output="built",
        versioned=True,
        library_symvers=built / "Module.symvers" if compiler == "clang21" else None,
        kernel_symvers=tree / "Module.symvers",
    )


@pytest.mark.parametrize("compiler", ["gcc", "clang21"])
def test_the_cell_build_cache_keeps_copies_that_outlive_the_trees(tmp_path, compiler):
    cache = cells.CellBuildCache()
    build = _cached_build(tmp_path, compiler)
    assert cache.get("kg2625-64-plain-gcc") is None
    cache.put("kg2625-64-plain-gcc", build, tmp_path / "kept")
    shutil.rmtree(tmp_path / "build")
    kept = cache.get("kg2625-64-plain-gcc")
    assert kept is not None
    assert (kept.release, kept.vermagic, kept.versioned) == ("2.6.25.20", "2.6.25.20 SMP", True)
    assert kept.lib_ko.read_text() == "otto_kmodcov.ko"
    assert kept.demo_ko.read_text() == "otto_kmod_demo.ko"
    assert kept.kernel_symvers == tmp_path / "tree" / "Module.symvers"
    assert kept.library.lib_ko == kept.lib_ko
    assert kept.library.vermagic == "2.6.25.20 SMP"
    if compiler == "clang21":
        assert kept.library.symvers.read_text() == "Module.symvers"
    else:
        assert kept.library.symvers is None
    assert cache.get("kg2625-64-plain-clang") is None


def test_a_repeated_cell_reuses_its_first_entry(tmp_path):
    # A module repeated in one session (``--count``) builds the cell again.
    cache = cells.CellBuildCache()
    first = cache.put("c", _cached_build(tmp_path, "gcc"), tmp_path / "kept")
    again = cache.put("c", _cached_build(tmp_path / "again", "gcc"), tmp_path / "kept2")
    assert again is first
    assert cache.get("c") is first
    assert not (tmp_path / "kept2").exists()


CONF = "test_kmodcov_conformance_e2e.py"
VERS = "test_kmodcov_versions_e2e.py"


def test_items_of_one_tree_run_together_across_modules_in_their_own_order():
    # (module, tree): a tree's items move up to run right after its first one.
    keys = [
        ("test_other.py", None),
        (CONF, "t1"),
        (CONF, "t1"),
        (CONF, "t2"),
        ("test_round_trip.py", None),
        (VERS, "t1"),
        (VERS, "t2"),
        (VERS, "t1"),
    ]
    assert cells.tree_grouped_order([(t, m, False) for m, t in keys]) == [0, 1, 2, 5, 7, 3, 6, 4]


def test_a_trees_conformance_items_run_before_its_version_controls_whatever_the_shuffle():
    keys = [(VERS, "t1"), (CONF, "t2"), (VERS, "t2"), (CONF, "t1"), (VERS, "t1"), (CONF, "t1")]
    order = cells.tree_grouped_order([(t, m, False) for m, t in keys])
    assert [keys[i] for i in order] == [
        (CONF, "t1"),
        (CONF, "t1"),
        (VERS, "t1"),
        (VERS, "t1"),
        (CONF, "t2"),
        (VERS, "t2"),
    ]
    # Within one module of one tree the collection order stays.
    assert order == [3, 5, 0, 4, 1, 2]


def _item(module: str, column: "str | None", *marks: str):
    from types import SimpleNamespace

    params = {} if column is None else {"kmodcov_guest": column}
    return SimpleNamespace(
        path=Path("tests/e2e/cov") / module,
        callspec=SimpleNamespace(params=params),
        get_closest_marker=lambda name: name if name in marks else None,
    )


def test_the_collection_hook_groups_by_the_kmodcov_guest_parameter(monkeypatch):
    from tests.e2e.cov import conftest

    monkeypatch.setattr(
        conftest,
        "cells_from_env",
        lambda: [cells.cell("kg2616-64-plain/gcc"), cells.cell("kg2625-64-plain/gcc")],
    )
    tree = {c: cells.cell(c).kernel_id for c in ("kg2616-64-plain/gcc", "kg2625-64-plain/gcc")}
    assert tree["kg2616-64-plain/gcc"] != tree["kg2625-64-plain/gcc"]
    a, b = cells.cell("kg2616-64-plain/gcc").column, cells.cell("kg2625-64-plain/gcc").column
    items = [_item(VERS, a), _item(CONF, b), _item("test_other.py", None), _item(CONF, a)]
    conftest.pytest_collection_modifyitems(items)
    assert [(i.path.name, i.callspec.params.get("kmodcov_guest")) for i in items] == [
        (CONF, a),
        (VERS, a),
        (CONF, b),
        ("test_other.py", None),
    ]


def test_items_without_a_tree_keep_their_order():
    assert cells.tree_grouped_order(
        [(None, "a.py", False), (None, CONF, False), (None, VERS, False)]
    ) == [0, 1, 2]


TOOLS = "test_kmodcov_toolchains_e2e.py"
DEBUG = "test_kmodcov_debug_round_trip_e2e.py"
METHODS = "test_kmodcov_methods_e2e.py"
ACCESS = "test_kmodcov_guest_access_e2e.py"


def test_the_compiler_items_come_before_every_item_that_starts_an_old_kernel_guest():
    import random

    keys = [
        *((t, CONF, False) for t in ("t1", "t1", "t2", "t3")),
        *((t, VERS, False) for t in ("t1", "t2", "t3", "t3")),
        *((t, METHODS, False) for t in ("t1", "t2")),
        *((None, DEBUG, False) for _ in range(2)),
        *((None, ACCESS, False) for _ in range(3)),
        *((None, TOOLS, True) for _ in range(4)),
        (None, "test_other.py", False),
    ]
    for seed in range(20):
        shuffled = list(keys)
        random.Random(seed).shuffle(shuffled)  # noqa: S311 -- a seeded shuffle of test data
        order = cells.tree_grouped_order(shuffled)
        assert sorted(order) == list(range(len(shuffled)))
        original = [i for i, k in enumerate(shuffled) if k[2]]
        assert order[: len(original)] == original, "in their own order, not only equal keys"
        # Every other item is where it would be without the compiler items.
        others = [i for i, k in enumerate(shuffled) if not k[2]]
        within = cells.tree_grouped_order([shuffled[i] for i in others])
        assert order[len(original) :] == [others[j] for j in within]


def test_compiler_and_access_items_alone_are_ordered_too():
    from tests.e2e.cov import conftest

    access_a, access_b = _item(ACCESS, None, "kmodcov"), _item(ACCESS, None, "kmodcov")
    tool_a = _item(TOOLS, None, "kmodcov", "bed_modules")
    tool_b = _item(TOOLS, None, "kmodcov", "bed_modules")
    items = [access_a, tool_a, access_b, tool_b]
    conftest.pytest_collection_modifyitems(items)
    assert items == [tool_a, tool_b, access_a, access_b]


def test_an_item_that_loads_in_the_module_guests_outside_the_kmodcov_lane_keeps_its_place():
    from tests.e2e.cov import conftest

    plain = _item("test_kmod_coverage_e2e.py", None, "bed_modules")
    other = _item("test_other.py", None)
    items = [other, plain]
    conftest.pytest_collection_modifyitems(items)
    assert items == [other, plain]
