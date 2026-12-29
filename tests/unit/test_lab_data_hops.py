"""Guard: lab data only defines hops where a hop is physically required.

The lab's Unix VMs are directly reachable on the private net; a hop on one of
them was test scaffolding (hop *functionality* is covered by
test_hop_integration.py). Hops are legitimate for exactly two populations, and
both are pinned below by name rather than waved through by category:

* the embedded (Zephyr) instances, which hop through test4;
* the BusyBox bed guests (``bb*``, spec
  ``docs/superpowers/specs/2026-08-20-busybox-bed-and-tier-migration-design.md``),
  which are Unix hosts and hop through test1. Each one sits on its own /30
  behind a TAP device that exists only on test1, so a hop is not scaffolding
  there — it is the only route that exists.

Widening the first guard to "Unix hosts may hop" would delete it, so the bed
guests are carved out by their ``busybox`` lab membership and then held to the
exact roster and hop the bed provisions.

Note: hosts with no ``os_type`` key default to ``"unix"`` per the HostSpec
model, so the guard treats missing ``os_type`` as ``"unix"``. A host is
classified by the family of the profile its ``os_type`` selects, not by the
selector string: ``os_type: "busybox"`` names a Unix-family host.
"""

import pytest

from otto.host.os_profile import build_host_spec, build_os_profile
from tests._fixtures.kmodcov_guests import GUESTS
from tests._fixtures.labdata import flat_hosts

_TECHS = ("tech1", "tech2")
# Which techs are EXPECTED to carry embedded hosts. tech2's lab is all-unix by
# design, so it has no hops to preserve. Declared here rather than skipped at
# runtime: a runtime "no embedded hosts" skip would also fire if a sweep
# deleted tech1's embedded hosts, which is exactly the accident the guard
# exists to catch — and the two-sided assert below fails loudly if tech2 ever
# gains embedded hosts without joining this tuple.
_EMBEDDED_TECHS = ("tech1",)

# The only Unix hosts allowed to carry a hop, and the hop they carry. Same
# spirit as _EMBEDDED_TECHS: an exact roster, so both a lost bed guest and a
# stray sixth one fail loudly.
_BUSYBOX_TECHS = ("tech1",)
_CHAOS_TECHS = ("tech1",)
_BUSYBOX_GUESTS = ("bb1161", "bb1211", "bb1281", "bb1310", "bb1350")
_BUSYBOX_HOP = "test1"
_CHAOS_GUESTS = ("ubu2404",)
_CHAOS_HOP = "test4"
_KMODCOV_TECHS = ("tech1",)
# The published kmodcov guests, in the order the pins and recipe give them.
_KMODCOV_GUESTS = tuple(GUESTS)
_KMODCOV_HOP = "test1"
_MODULE_TECHS = ("tech1",)
# The kernel-module guests, each behind the Ubuntu VM whose number it carries.
_MODULE_GUESTS = {"ubumod1": "test1", "ubumod2": "test2"}


def _is_unix_family(host: dict) -> bool:
    """Whether the profile the entry's ``os_type`` selects builds a Unix-family host."""
    spec = build_host_spec(build_os_profile(name=host.get("os_type", "unix")).base)
    return spec._host_family == "unix"


def _is_busybox_guest(host: dict) -> bool:
    """A BusyBox bed guest: Unix-family, but reachable only through its hop.

    ``labs`` is the element's resolved membership, stamped back onto the flat
    entry by ``flat_hosts(..., with_labs=True)`` — since lab.json v2 it is not
    a host field at all.
    """
    return "busybox" in host.get("labs", [])


def _is_chaos_guest(host: dict) -> bool:
    """The chaos reboot guest: a QEMU Ubuntu guest reachable only through test4."""
    return "chaos" in host.get("labs", []) and "hop" in host


def _is_kmodcov_guest(host: dict) -> bool:
    """An old-kernel kmodcov guest: a QEMU guest reachable only through test1."""
    return "kmodcov" in host.get("labs", []) and "hop" in host


def _is_module_guest(host: dict) -> bool:
    """A kernel-module guest: a QEMU Ubuntu guest reachable only through test1 or test2."""
    return host.get("labs") == ["modules"] and "hop" in host


def _is_bed_guest(host: dict) -> bool:
    """The carve-out: a Unix host that may carry a hop (BusyBox, chaos, kmodcov or module guest)."""
    return (
        _is_busybox_guest(host)
        or "chaos" in host.get("labs", [])
        or _is_kmodcov_guest(host)
        or _is_module_guest(host)
    )


@pytest.mark.parametrize("tech", _TECHS)
def test_no_unix_host_defines_a_hop(tech: str) -> None:
    hosts = flat_hosts(tech, with_labs=True)
    offenders = [
        h["element"] for h in hosts if _is_unix_family(h) and "hop" in h and not _is_bed_guest(h)
    ]
    assert not offenders, (
        f"{tech}: Unix VMs must be directly reachable (no hop) — "
        f"hop functionality is covered by test_hop_integration.py, and the "
        f"legitimate Unix exceptions (the BusyBox bed guests, the chaos guest, the "
        f"kmodcov guests and the module guests) are pinned by "
        f"test_busybox_bed_guests_hop_through_test1, "
        f"test_the_chaos_guest_hops_through_test4, "
        f"test_the_kmodcov_guests_hop_through_test1 and "
        f"test_the_module_guests_hop_through_the_vm_of_their_number. Offenders: {offenders}"
    )


@pytest.mark.parametrize("tech", _TECHS)
def test_busybox_bed_guests_hop_through_test1(tech: str) -> None:
    """The carve-out above is only as honest as this pin: the Unix hosts that
    hop must be exactly the five bed guests, each through test1."""
    hosts = flat_hosts(tech, with_labs=True)
    guests = [h for h in hosts if _is_busybox_guest(h) and "hop" in h]
    expected = _BUSYBOX_GUESTS if tech in _BUSYBOX_TECHS else ()
    assert tuple(h["element"] for h in guests) == expected, (
        f"{tech}: the hop-fronted BusyBox bed roster drifted — a guest lost its "
        f"hop, was renamed, or a new Unix host claimed 'busybox' lab membership"
    )
    assert {h["hop"] for h in guests} == ({_BUSYBOX_HOP} if expected else set())


@pytest.mark.parametrize("tech", _TECHS)
def test_the_chaos_guest_hops_through_test4(tech: str) -> None:
    """The second carve-out: exactly the chaos guest hops, through test4."""
    hosts = flat_hosts(tech, with_labs=True)
    guests = [h for h in hosts if _is_chaos_guest(h)]
    expected = _CHAOS_GUESTS if tech in _CHAOS_TECHS else ()
    assert tuple(h["element"] for h in guests) == expected
    assert {h["hop"] for h in guests} == ({_CHAOS_HOP} if expected else set())


@pytest.mark.parametrize("tech", _TECHS)
def test_the_kmodcov_guests_hop_through_test1(tech: str) -> None:
    """The third carve-out: exactly the twenty-eight kmodcov guests hop, through test1."""
    hosts = flat_hosts(tech, with_labs=True)
    guests = [h for h in hosts if _is_kmodcov_guest(h)]
    expected = _KMODCOV_GUESTS if tech in _KMODCOV_TECHS else ()
    assert tuple(h["element"] for h in guests) == expected
    assert {h["hop"] for h in guests} == ({_KMODCOV_HOP} if expected else set())


@pytest.mark.parametrize("tech", _TECHS)
def test_the_module_guests_hop_through_the_vm_of_their_number(tech: str) -> None:
    """The fourth carve-out: exactly the two module guests hop, each through its own VM."""
    hosts = flat_hosts(tech, with_labs=True)
    guests = {h["element"]: h["hop"] for h in hosts if _is_module_guest(h)}
    assert guests == (_MODULE_GUESTS if tech in _MODULE_TECHS else {})


@pytest.mark.parametrize("tech", _TECHS)
def test_embedded_hops_are_preserved(tech: str) -> None:
    hosts = flat_hosts(tech, with_labs=True)
    embedded = [h for h in hosts if not _is_unix_family(h)]
    expectation = (
        "missing — the over-eager-sweep accident this guard exists to catch"
        if tech in _EMBEDDED_TECHS
        else "unexpectedly present — add the tech to _EMBEDDED_TECHS"
    )
    assert bool(embedded) == (tech in _EMBEDDED_TECHS), (
        f"{tech}: embedded hosts {expectation} (found: {[h['element'] for h in embedded]!r})"
    )
    # EVERY embedded host still declares its hop (regression guard against an
    # over-eager sweep deleting the real test4 hops — a partial sweep is the
    # same accident, so "at least one survived" is not good enough).
    unhopped = [h["element"] for h in embedded if "hop" not in h]
    assert not unhopped, f"{tech}: embedded hosts lost their (test4) hop: {unhopped}"
