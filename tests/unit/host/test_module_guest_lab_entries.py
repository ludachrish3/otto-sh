"""The kernel-module guests' lab entries, as the factory and the loader see them.

``tests/_fixtures/lab_data/tech1/lab.jsonnet`` carries the ``ubumod1`` and ``ubumod2`` elements
and the ``modules`` lab. Their literals are pinned here against ``GUESTS``
(``scripts/render_chaos_guest_seed.py``), the one table the provisioner renders from, so the lab
data and the guests the bed builds cannot drift apart. Both beds have them, so the lab is part
of the whole bed and is not requested only (``scripts/_lab_document.py``).
"""

import ipaddress

import pytest

from otto.host.factory import create_host_from_dict
from otto.host.remote_host import make_host_id
from otto.host.unix_host import UnixHost
from scripts._lab_document import REQUESTED_ONLY
from scripts.render_chaos_guest_seed import CHAOS_GUEST, GUESTS, UbuntuGuest, guest_nics
from tests._fixtures._host_pool import UNIX_POOL
from tests._fixtures.labdata import (
    element_of,
    entry_of,
    flat_hosts,
    load_tech_lab,
    register_custom_hosts,
    tech1_document,
)

LAB = "modules"
MODULE_GUESTS: dict[str, UbuntuGuest] = {e: g for e, g in GUESTS.items() if g.lab == LAB}


@pytest.fixture(autouse=True)
def _custom_hosts_registered() -> None:
    """tech1 names a frame and a proxy from ``custom_hosts``; see :func:`register_custom_hosts`."""
    register_custom_hosts()


def _flat(element: str, *, with_labs: bool = False) -> dict:
    return next(h for h in flat_hosts("tech1", with_labs=with_labs) if h["element"] == element)


def test_the_table_holds_exactly_the_two_module_guests_behind_test1_and_test2():
    assert {e: g.hop for e, g in MODULE_GUESTS.items()} == {"ubumod1": "test1", "ubumod2": "test2"}
    assert {g.host_id for g in MODULE_GUESTS.values()} == {"ubumod1-qemu", "ubumod2-qemu"}


@pytest.mark.parametrize("element", sorted(MODULE_GUESTS))
def test_the_entry_builds_an_ssh_unix_host_behind_its_hop(element: str):
    guest = MODULE_GUESTS[element]
    flat = _flat(element)
    host = create_host_from_dict(entry_of(flat), lab_name=LAB, element=element_of(flat))
    assert isinstance(host, UnixHost)
    assert host.id == guest.host_id == make_host_id(element, flat.get("board"), flat.get("slot"))
    assert host.term == "ssh"
    assert host.hop == guest.hop
    assert host.ip == guest.mgmt.guest_ip
    assert [(c.login, c.password.get_secret_value()) for c in host.creds] == [
        (u.login, u.password) for u in guest.users
    ]
    assert flat["board"] == "qemu"
    assert flat["valid_terms"] == ["ssh"]
    assert _flat(element, with_labs=True)["labs"] == [LAB]


@pytest.mark.parametrize("element", sorted(MODULE_GUESTS))
def test_the_one_interface_is_the_management_nic(element: str):
    guest = MODULE_GUESTS[element]
    assert _flat(element)["interfaces"] == {
        nic.netdev: {"ip": nic.guest_ip, "subnet": nic.subnet} for nic in guest_nics(guest)
    }
    assert guest.data is None, "no data NIC, so no link to declare"
    assert guest.mgmt.tap not in str(tech1_document()), "the management TAP is declared nowhere"


def test_the_lab_holds_the_hops_and_the_guests_and_is_in_the_whole_bed():
    doc = tech1_document()
    guests = list(MODULE_GUESTS)
    assert doc["labs"][LAB]["resources"] == [g.hop for g in MODULE_GUESTS.values()] + guests
    assert doc["labs"][LAB]["metadata"]["description"] == (
        "kernel-module guests behind test1 and test2"
    )
    left_out = {n for n, lab in doc["labs"].items() if lab.get("metadata", {}).get(REQUESTED_ONLY)}
    assert left_out == set(), "every lab is in the whole bed"


def test_the_lab_is_the_hops_and_the_guests_in_their_declared_membership():
    members = [h["element"] for h in flat_hosts("tech1", with_labs=True) if LAB in h["labs"]]
    assert members == ["test1", "test2", *MODULE_GUESTS]
    for guest in MODULE_GUESTS.values():
        assert "unix" in _flat(guest.hop, with_labs=True)["labs"]
        assert _flat(guest.element, with_labs=True)["labs"] == [LAB]


def test_the_loaded_lab_holds_the_hops_and_the_guests():
    lab = load_tech_lab(LAB)
    ids = {h for h in lab.hosts if h != "local"}
    assert ids == {"test1", "test2", *(g.host_id for g in MODULE_GUESTS.values())}


def test_the_guests_subnets_overlap_no_other_declared_subnet():
    """203.0.113.8/30 and .12/30 are free: nothing else declared uses an address in them."""
    mine = {e: ipaddress.ip_network(g.mgmt.subnet) for e, g in MODULE_GUESTS.items()}
    assert len(set(mine.values())) == len(mine)
    for host in flat_hosts("tech1"):
        if host["element"] in mine:
            continue
        for nic in host.get("interfaces", {}).values():
            subnet = ipaddress.ip_network(nic["subnet"])
            assert not any(subnet.overlaps(net) for net in mine.values()), (
                host["element"],
                nic,
            )
        for address in (host.get("ip"),):
            if address:
                assert not any(ipaddress.ip_address(address) in net for net in mine.values())
    reboot = ipaddress.ip_network(CHAOS_GUEST.mgmt.subnet)
    assert not any(reboot.overlaps(net) for net in mine.values())


def test_no_module_guest_is_in_the_pool_a_test_leases_a_unix_host_from():
    assert not set(UNIX_POOL) & set(MODULE_GUESTS)
    assert set(UNIX_POOL) == {
        h["element"] for h in flat_hosts("tech1", with_labs=True) if "unix" in h["labs"]
    }
