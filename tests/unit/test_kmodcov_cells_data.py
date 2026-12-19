"""The kmodcov guest cells take their word, toolchain, attribution and releases from their homes."""

import json
import re

import pytest

from tests._fixtures import kmodcov_guests, kmodcov_routes
from tests._fixtures.kmodcov_matrix import CLEARANCE, guest_profiles, methods_profiles
from tests._fixtures.kmodcov_published_all import (  # noqa: F401 -- fixtures
    published_all,
    published_five,
)
from tests._fixtures.kmodcov_routes import ROUTES, clang_cells, method_guests, module_guests
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e.cov import _kmodcov_cells as cells
from tests.e2e.cov import _kmodcov_guests as guests

FIVE = ["kg2616-64", "kg2616-32", "kg2625-64", "kg2625-32", "kg2632-64"]
NEWER = ["kg313-64", "kg44-64", "kg54-64", "kg515-64", "kg515-32", "kg617-64"]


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
    with pytest.raises(ValueError, match="'kg44-64-gcov' is not a published kmodcov base guest"):
        cells.cell("kg44-64-gcov/gcc")


@pytest.mark.usefixtures("published_five")
def test_an_unpublished_guest_is_no_cell():
    with pytest.raises(ValueError, match="'kg54-64' is not a published kmodcov base guest"):
        cells.cell("kg54-64/gcc")


def test_the_old_route_name_is_refused():
    with pytest.raises(ValueError, match="the compiler is one of gcc, clang21"):
        cells.cell("kg2625-64/gcc47")


@pytest.mark.usefixtures("published_five")
def test_default_cells_with_five_published():
    assert module_guests() == FIVE
    assert method_guests() == []
    assert cells.default_cells() == [f"{g}/gcc" for g in FIVE]


@pytest.mark.usefixtures("published_all")
def test_default_cells_with_all_published():
    assert cells.default_cells() == [f"{g}/gcc" for g in [*FIVE, *NEWER]]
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
    guests = FIVE if pins == "five published" else [*FIVE, *NEWER]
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
    every = [f"{g}/{r}" for g in [*FIVE, *NEWER] for r in ROUTES]
    monkeypatch.setenv("OTTO_KMODCOV_GUEST_CELLS", ",".join(every))
    assert [c.id for c in cells.cells_from_env()] == every


@pytest.mark.parametrize(
    ("spec", "match"),
    [
        ("kgX/gcc", "'kgX' is not a published kmodcov base guest"),
        ("kg54-64/gcc", "'kg54-64' is not a published kmodcov base guest"),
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
    assert {p.guest for p in guest_profiles()} == {"kg2616-64"}
    for spec in ("kg515-32/gcc", "kg515-32-gcov/gcc"):
        with pytest.raises(ValueError, match="is not a published kmodcov base guest"):
            cells.cell(spec)
    assert "kg515-32-gcc" not in CLEARANCE


@pytest.mark.parametrize("synthetic", [("kg2616-64", "kg515-32", "kg515-32-gcov")], indirect=True)
def test_an_i386_variant_id_is_32_bit_everywhere(synthetic):
    assert kmodcov_guests.GUESTS == ("kg2616-64", "kg515-32", "kg515-32-gcov")
    words = {p.guest: p.word for p in [*guest_profiles(), *methods_profiles()]}
    assert words == {"kg2616-64": 64, "kg515-32": 32, "kg515-32-gcov": 32}
    assert cells.cell("kg515-32/gcc").word == 32
    assert cells.cell("kg515-32/gcc").needs_attribution is False
    assert cells.cell("kg2616-64/gcc").needs_attribution is True
    assert module_guests() == ["kg2616-64", "kg515-32"]
    assert method_guests() == ["kg515-32-gcov"]


# The clang route's support table.


def _support_file(tmp_path, monkeypatch, data: dict) -> None:
    path = tmp_path / "support.json"
    path.write_text(json.dumps(data))
    monkeypatch.setattr(kmodcov_routes, "ROUTE_SUPPORT", path)


def test_every_base_guest_tree_has_a_clang_route_verdict():
    recipe = kmodcov_guests.load_guest_recipe()
    bases = [
        g
        for g in kmodcov_guests.guest_ids(recipe)
        if "variant" not in kmodcov_guests.kernel_entry(recipe, g)
    ]
    trees = [kmodcov_guests.tree_id(g, recipe) for g in bases]
    assert sorted(kmodcov_routes.route_support()) == sorted(trees)


@pytest.mark.usefixtures("published_all")
def test_clang_cells_follow_the_table_and_the_default_leaves_an_unsupported_route_out(
    tmp_path, monkeypatch
):
    data = kmodcov_routes.route_support()
    data["5.4-x86_64"]["clang21"] = {
        "status": "unsupported",
        "reason": "the descriptor does not compile",
        "evidence": "a build log",
    }
    del data["6.17-x86_64"]
    _support_file(tmp_path, monkeypatch, data)
    every = [*FIVE, *NEWER]
    expected = [f"{g}/clang21" for g in every if g not in ("kg54-64", "kg617-64")]
    assert clang_cells() == expected
    monkeypatch.delenv("OTTO_KMODCOV_GUEST_CELLS", raising=False)
    assert [c.id for c in cells.cells_from_env()] == [f"{g}/gcc" for g in every] + expected
    # Named, the cell still runs: an attempt is reported, not refused.
    monkeypatch.setenv("OTTO_KMODCOV_GUEST_CELLS", "kg54-64/clang21")
    assert [c.id for c in cells.cells_from_env()] == ["kg54-64/clang21"]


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
    guests = FIVE if pins == "five published" else [*FIVE, *NEWER]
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
