"""The guard that keeps a guest-reaching bed test out of `coverage-bed-unix` (#1769).

`tests/_fixtures/bed_guests.py` reads what an item names; these drive it with stand-in
items, no bed. The live collection is pinned by
`tests/unit/test_lane_invariants.py::test_the_coverage_bed_halves_partition_the_bed_half`
and `make collect-check`, which collects the whole tree through the guard.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from tests._fixtures import bed_guests

GROUPS = frozenset({"busybox_bed", "zephyr_fat"})


@dataclass
class _Mark:
    args: tuple[Any, ...]
    kwargs: dict[str, Any] = field(default_factory=dict)


@dataclass
class _Item:
    nodeid: str
    path: Path
    keywords: set[str]
    groups: tuple[str, ...] = ()
    function: Any = None

    def iter_markers(self, name: str):
        assert name == "xdist_group"
        return [_Mark((g,)) for g in self.groups]


def _unix_function():
    return "test1"


def _test4_function():
    return "test4"


def _documented_function():
    """Unlike test4, this one stays on test1: a docstring is not a reach."""
    return "test1"


@pytest.fixture
def module(tmp_path: Path) -> Path:
    path = tmp_path / "test_mod.py"
    path.write_text('HOST = "test1"\n', encoding="utf-8")
    return path


def _item(path: Path, *, name: str = "test_x", keywords=("integration",), **kw) -> _Item:
    return _Item(f"{path.name}::{name}", path, {name, *keywords}, **kw)


def _guard(items):
    return bed_guests.guard(items, extra_tokens={"busybox_1161"}, guest_groups=GROUPS)


def test_the_lab_file_s_guests_are_the_hosts_outside_the_unix_lab() -> None:
    tokens = bed_guests.lab_guest_tokens()
    assert {"test4", "ubu2404", "bb1161", "zephyr37_llext", "10.10.200.14"} <= tokens
    assert not {"test1", "test2", "test3", "10.10.200.11"} & tokens


def test_a_unix_item_passes(module: Path) -> None:
    assert _guard([_item(module, function=_unix_function)]) == []


@pytest.mark.parametrize(
    ("kw", "why"),
    [
        ({"name": "test_x[shell-bb1161]"}, "parameter id names bb1161"),
        ({"name": "test_x[busybox_1161]"}, "parameter id names busybox_1161"),
        ({"groups": ("zephyr_fat",)}, "guest xdist group zephyr_fat"),
        ({"function": _test4_function}, "function spells 'test4'"),
    ],
)
def test_an_unmarked_item_naming_a_guest_is_refused(module: Path, kw, why: str) -> None:
    (problem,) = _guard([_item(module, **kw)])
    assert why in problem, problem


@pytest.mark.parametrize("mark", sorted(bed_guests.MARKS))
def test_either_mark_accepts_it(module: Path, mark: str) -> None:
    item = _item(module, keywords=("integration", mark), function=_test4_function)
    assert _guard([item]) == []


def test_a_docstring_is_not_a_reach(module: Path) -> None:
    assert _guard([_item(module, function=_documented_function)]) == []


@pytest.mark.parametrize("tier", sorted(bed_guests.COVERAGE_EXCLUDED))
def test_an_item_outside_the_coverage_selection_is_its_own_lane_s(module: Path, tier: str) -> None:
    item = _item(module, keywords=("integration", tier), function=_test4_function)
    assert _guard([item]) == []


def test_a_hostless_item_is_not_checked(module: Path) -> None:
    assert _guard([_item(module, keywords=("hostless",), function=_test4_function)]) == []


def test_a_module_naming_a_guest_must_mark_one_of_its_items(tmp_path: Path) -> None:
    path = tmp_path / "test_via_helper.py"
    path.write_text('"""Docstrings may say test4."""\nHOP = "test4"\n', encoding="utf-8")
    (problem,) = _guard([_item(path, function=_unix_function)])
    assert "the module spells 'test4'" in problem, problem
    marked = _item(path, name="test_y", keywords=("integration", "bed_guests"))
    assert _guard([_item(path, function=_unix_function), marked]) == []


def test_the_report_names_the_fix() -> None:
    text = bed_guests.report(["a.py::t: why"])
    assert "a.py::t: why" in text
    assert "@pytest.mark.bed_guests" in text


def test_the_root_conftest_passes_every_guest_group() -> None:
    from tests.conftest import (
        BUSYBOX_BED_GROUP,
        EMBEDDED_BACKENDS,
        GUEST_XDIST_GROUPS,
        NETCAT_GUEST_GROUP,
        ZEPHYR_LLEXT_GROUP,
    )

    assert {BUSYBOX_BED_GROUP, NETCAT_GUEST_GROUP, ZEPHYR_LLEXT_GROUP} <= GUEST_XDIST_GROUPS
    assert set(EMBEDDED_BACKENDS) <= GUEST_XDIST_GROUPS
