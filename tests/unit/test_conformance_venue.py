"""The host-contract conformance venue switch and the declarations it needs.

Not to be confused with :mod:`otto.testing.conformance`, which asserts that
pluggable *backend interfaces* conform. This module covers the *host
contract* conformance suite under ``tests/conformance/``.
"""

import pytest

from tests._ambient_env import AMBIENT_OPT_INS
from tests._fixtures.bed_parts import unix_lab_elements
from tests._fixtures.labdata import flat_hosts
from tests.conformance import _venue
from tests.conformance._venue import (
    BED,
    GUESTS,
    HERMETIC,
    PARTS,
    UNIX,
    cell_budget,
    current_part,
    current_venue,
    part_of_element,
)


@pytest.mark.parametrize(
    "var",
    [
        "OTTO_CONFORMANCE_BED",
        "OTTO_CONFORMANCE_CELLS",
        "OTTO_CONFORMANCE_PART",
        "OTTO_CONFORMANCE_RUN",
    ],
)
def test_conformance_knobs_are_declared_ambient_opt_ins(var: str) -> None:
    """Undeclared, the root conftest STRIPS these and the venue switch goes silent.

    tests/conftest.py drops every ``OTTO_*`` not in AMBIENT_OPT_INS. Issue #192
    was this exact bug one variable over: ``OTTO_CHAOS_DOCKER`` was missing, so
    nightly's ``OTTO_CHAOS_DOCKER=loopback`` job ran against the BED and still
    passed. A venue switch that fails by silently selecting the other venue is
    worse than one that crashes.
    """
    assert var in AMBIENT_OPT_INS, (
        f"{var} is not declared in tests/_ambient_env.py, so tests/conftest.py "
        f"will strip it and the conformance venue will silently be the default"
    )


def test_venue_defaults_to_hermetic(monkeypatch) -> None:
    monkeypatch.delenv("OTTO_CONFORMANCE_BED", raising=False)
    assert current_venue() == HERMETIC


@pytest.mark.parametrize("raw", ["1", "true", "TRUE", "yes"])
def test_venue_switches_to_bed_on_truthy_values(monkeypatch, raw: str) -> None:
    monkeypatch.setenv("OTTO_CONFORMANCE_BED", raw)
    assert current_venue() == BED


@pytest.mark.parametrize("raw", ["0", "false", "no", ""])
def test_venue_stays_hermetic_on_falsy_values(monkeypatch, raw: str) -> None:
    """``OTTO_CONFORMANCE_BED=0`` must not select the bed.

    Pinned because a truthiness check on the raw string would make every
    non-empty value bed.
    """
    monkeypatch.setenv("OTTO_CONFORMANCE_BED", raw)
    assert current_venue() == HERMETIC


def test_cell_budget_defaults_to_eight(monkeypatch) -> None:
    monkeypatch.delenv("OTTO_CONFORMANCE_CELLS", raising=False)
    assert cell_budget() == 8


def test_cell_budget_all_means_no_limit(monkeypatch) -> None:
    monkeypatch.setenv("OTTO_CONFORMANCE_CELLS", "all")
    assert cell_budget() is None


@pytest.mark.parametrize("raw", ["banana", "0", "-3", "3.5"])
def test_a_malformed_budget_raises_rather_than_defaulting(monkeypatch, raw: str) -> None:
    """A typo must not silently become 8.

    The run would otherwise report a sample size it did not use.
    """
    monkeypatch.setenv("OTTO_CONFORMANCE_CELLS", raw)
    with pytest.raises(ValueError, match="positive integer or 'all'"):
        cell_budget()


def test_no_part_is_the_whole_selection(monkeypatch) -> None:
    monkeypatch.setenv("OTTO_CONFORMANCE_BED", "1")
    monkeypatch.delenv("OTTO_CONFORMANCE_PART", raising=False)
    assert current_part() is None
    monkeypatch.setenv("OTTO_CONFORMANCE_PART", "")
    assert current_part() is None


@pytest.mark.parametrize("part", PARTS)
def test_a_part_is_read_in_the_bed_venue(monkeypatch, part: str) -> None:
    monkeypatch.setenv("OTTO_CONFORMANCE_BED", "1")
    monkeypatch.setenv("OTTO_CONFORMANCE_PART", part)
    assert current_part() == part


@pytest.mark.parametrize("raw", ["both", "UNIX", "modules", "1"])
def test_a_part_that_is_not_one_raises_rather_than_selecting_everything(
    monkeypatch, raw: str
) -> None:
    """A typo that fell back to the whole selection would look like a part that ran it all."""
    monkeypatch.setenv("OTTO_CONFORMANCE_BED", "1")
    monkeypatch.setenv("OTTO_CONFORMANCE_PART", raw)
    with pytest.raises(ValueError, match="must be one of unix, guests"):
        current_part()


def test_a_part_needs_the_bed_venue(monkeypatch) -> None:
    """The hermetic venue's elements are in no lab, so a part of it would be all guests."""
    monkeypatch.delenv("OTTO_CONFORMANCE_BED", raising=False)
    monkeypatch.setenv("OTTO_CONFORMANCE_PART", UNIX)
    with pytest.raises(ValueError, match="set OTTO_CONFORMANCE_BED=1"):
        current_part()


def test_the_unix_part_owns_exactly_the_unix_labs_hosts() -> None:
    """test1, test2 and test3 are unix; every other host of the lab file is guests.

    Compared with the lab file read here, not with a list: a host that joins the unix lab
    changes its part with no edit to the suite.
    """
    in_unix = {
        host["element"] for host in flat_hosts("tech1", with_labs=True) if "unix" in host["labs"]
    }
    every = {host["element"] for host in flat_hosts("tech1", with_labs=True)}
    assert {"test1", "test2", "test3"} <= in_unix, "premise: the lab file has the three"
    assert {"test4", "ubu2404", "bb1161", "zephyr37_fat"} <= every - in_unix
    assert {e for e in every if part_of_element(e) == UNIX} == in_unix
    assert {e for e in every if part_of_element(e) == GUESTS} == every - in_unix
    assert unix_lab_elements() == in_unix


def test_the_owner_of_an_element_is_read_from_the_lab_file_not_typed(monkeypatch) -> None:
    monkeypatch.setattr(_venue, "unix_lab_elements", lambda: frozenset({"somewhere"}))
    assert part_of_element("somewhere") == UNIX
    assert part_of_element("test1") == GUESTS


def test_an_element_in_no_lab_is_a_guest() -> None:
    """The conservative owner: the part that runs on the whole bed."""
    assert part_of_element("alpine320-on-test3") == GUESTS
