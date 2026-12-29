"""`find_link` resolving a link is not the same as a command being able to act on it.

The gap is not small: EVERY implicit link resolves and none can be impaired.
That cost one wrong turn already — a completer was changed to "offer whatever
find_link accepts", which in the three-host unix fixture takes the
candidate list from 1 to 4, three of them guaranteed errors (`test1--local`,
`local--test3`, `local--test2`).
"""

import asyncio
import re
import shlex
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from otto.cli.host import host_app
from otto.cli.link import link_app
from otto.host.builtin_hosts import BUILTIN_LOCAL_HOST_ID
from otto.host.element import Element
from otto.host.embedded_host import ZephyrHost
from otto.host.unix_host import UnixHost
from otto.link.impairer import register_impairer
from otto.link.manage import LinkState, impair_link, repair_link
from otto.link.model import Link, LinkEndpoint, Provenance
from otto.link.netem import NetEmImpairer
from otto.link.params import ImpairmentParams
from otto.link.placement import (
    BOTH_DIRECTIONS as _BOTH,
)
from otto.link.placement import (
    FlowDirection,
    endpoint_placements,
    ensure_not_local_link,
    impairment_refusal,
)
from tests._fixtures.dispatch import DispatchRunner
from tests._fixtures.fleet import DoubleLab
from tests.conftest import active_context


class Unscanned(NetEmImpairer):
    """One that can do all that an impair needs, and does not say that otto can find its trees."""

    supports_host_scan = False


LAB = DoubleLab(
    hosts={
        h: SimpleNamespace(id=h, netem_capable=True)
        for h in ("test1", "test2", "test4", "zephyr37-fat", "a", "b", "mid")
    }
)
"""Every host flagged ``netem_capable``: these tests are about the other rules."""


def _link(a: LinkEndpoint, b: LinkEndpoint, **kw) -> Link:
    return Link(a=a, b=b, **kw)


def test_a_declared_link_with_named_interfaces_is_impairable() -> None:
    """Positive control — every refusal below must be on its own merits."""
    link = _link(
        LinkEndpoint(host="test1", interface="eth1"),
        LinkEndpoint(host="test2", interface="eth1"),
    )
    assert impairment_refusal(lab=LAB, link=link) is None


def test_an_endpoint_on_the_local_host_is_refused() -> None:
    """otto's own path to the bed — the shape every hop-less host produces."""
    link = _link(
        LinkEndpoint(host=BUILTIN_LOCAL_HOST_ID),
        LinkEndpoint(host="test1", interface="eth1"),
        provenance=Provenance.IMPLICIT,
    )
    assert "path to the bed" in (impairment_refusal(lab=LAB, link=link) or "")


def test_an_endpoint_without_a_named_interface_is_not_refused_from_lab_data() -> None:
    """The other implicit shape: a hop edge between two real hosts.

    Its ends name no interface, so the route each host names places them.
    Lab data alone has no refusal for it; a route that names no netdev is
    refused by the read, with the host named.
    """
    link = _link(
        LinkEndpoint(host="test4"),
        LinkEndpoint(host="zephyr37-fat"),
        provenance=Provenance.IMPLICIT,
    )
    assert impairment_refusal(lab=LAB, link=link) is None


def test_an_in_path_link_is_not_judged_on_interfaces() -> None:
    """In-path placements come from the middlebox's LIVE address table, so the
    only structural rule that applies is the local-host refusal."""
    in_path = _link(LinkEndpoint(host="a"), LinkEndpoint(host="b"), impair="mid")
    assert impairment_refusal(lab=LAB, link=in_path) is None
    assert "middlebox" in (
        impairment_refusal(
            lab=LAB,
            link=_link(
                LinkEndpoint(host="a"), LinkEndpoint(host="b"), impair=BUILTIN_LOCAL_HOST_ID
            ),
        )
        or ""
    )


def test_the_predicate_agrees_with_the_placement_layer() -> None:
    """The predicate must not drift from the code that actually refuses.

    It is a pure restatement of the structural half of `_resolve_placements`,
    so each of its two rules is checked against the FUNCTION that enforces
    it — a single `pytest.raises(ValueError)` would let the local-host case
    pass on the unnamed-interface rule instead, which is the same trap the
    predicate exists to avoid.
    """
    local_link = Link(
        a=LinkEndpoint(host=BUILTIN_LOCAL_HOST_ID, interface="eth1"),
        b=LinkEndpoint(host="test1", interface="eth1"),
        provenance=Provenance.IMPLICIT,
    )
    assert impairment_refusal(lab=LAB, link=local_link) is not None
    with pytest.raises(ValueError, match="local host"):
        ensure_not_local_link(local_link)
    # ...and it is NOT the interface rule doing the work here.
    endpoint_placements(local_link, _BOTH)

    hop_link = Link(
        a=LinkEndpoint(host="test4"),
        b=LinkEndpoint(host="zephyr37-fat"),
        provenance=Provenance.IMPLICIT,
    )
    assert impairment_refusal(lab=LAB, link=hop_link) is None
    ensure_not_local_link(hop_link)
    # The link alone cannot place it: only the lab or the route can.
    with pytest.raises(ValueError, match="not impairable"):
        endpoint_placements(hop_link, _BOTH)


def test_a_half_interfaced_link_is_impairable_in_both_directions() -> None:
    """The bare end is placed by route, so lab data refuses neither direction.

    The link alone still places only the interfaced end: the other is left
    for the route lookup.
    """
    half = _link(
        LinkEndpoint(host="test1", interface="eth1"),
        LinkEndpoint(host="test2"),
    )
    assert impairment_refusal(lab=LAB, link=half, directions={FlowDirection.A_TO_B}) is None
    assert impairment_refusal(lab=LAB, link=half, directions={FlowDirection.B_TO_A}) is None
    assert impairment_refusal(lab=LAB, link=half) is None
    endpoint_placements(half, {FlowDirection.A_TO_B})
    with pytest.raises(ValueError, match="not impairable"):
        endpoint_placements(half, {FlowDirection.B_TO_A})


####################
#  What to do instead
####################


def _own_machine_lab() -> DoubleLab:
    """Two unix hosts that may be impaired, one that may not, and an embedded one."""
    hosts: dict[str, Any] = {
        name: UnixHost(ip="192.0.2.1", element=Element(name=name), netem_capable=name != "plain")
        for name in ("test1", "test2", "plain")
    }
    several = {"eth1": "192.0.2.3", "eth2": "192.0.2.4"}
    register_impairer("unscanned", Unscanned, overwrite=True)
    for name, fields in {
        "several": {"interfaces": several},
        "unscanned": {"impairer": "unscanned", "valid_impairers": ["unscanned"]},
    }.items():
        hosts[name] = UnixHost(
            ip="192.0.2.1", element=Element(name=name), netem_capable=True, **fields
        )
    hosts["fat"] = ZephyrHost(ip="192.0.2.2", element=Element(name="fat"))
    return DoubleLab(hosts=hosts)


def _to_local(end: str, interface: str | None = None) -> Link:
    far = LinkEndpoint(host=end, interface=interface)
    return _link(LinkEndpoint(host=BUILTIN_LOCAL_HOST_ID), far, name="wire")


def _through_local(a: str, b: str) -> Link:
    ends = LinkEndpoint(host=a), LinkEndpoint(host=b)
    return _link(*ends, impair=BUILTIN_LOCAL_HOST_ID, name="wire")


ONE = (
    "to impair one interface of 'test2' alone, use for example 'otto host test2 impair --delay 50'"
)
TWO = (
    "to impair one interface of 'test1' or 'test2' alone, use for example "
    "'otto host test1 impair --delay 50' or 'otto host test2 impair --delay 50'"
)
THIS = (
    "to impair one interface of 'several' alone, use for example "
    "'otto host several impair -i eth2 --delay 50'"
)


@pytest.mark.parametrize("dry", [False, True], ids=["real", "dry"])
@pytest.mark.parametrize(
    ("link", "advice"),
    [
        (_to_local("test2"), ONE),
        (_through_local("test1", "test2"), TWO),
        (_through_local("plain", "test2"), ONE),
        (_to_local("fat"), ""),
        (_to_local("plain"), ""),
        (_to_local("elsewhere"), ""),
        (_to_local("several", "eth2"), THIS),
        (_to_local("several"), ""),
        (_to_local("several", "eth9"), ""),
        (_to_local("test2", "eth9"), ONE),
        (_to_local("unscanned"), ""),
    ],
    ids=[
        "one end",
        "a middlebox with two",
        "with one",
        "embedded",
        "not marked",
        "not loaded",
        "one of several interfaces",
        "none named of several",
        "one that is not declared",
        "not declared and not needed",
        "an impairer otto cannot look for",
    ],
)
def test_the_advice_for_ottos_own_machine(link: Link, advice: str, dry: bool) -> None:
    lab = _own_machine_lab()
    lab.links = [link]
    with active_context(lab, dry_run=dry), pytest.raises(ValueError, match="wire") as impaired:
        asyncio.run(impair_link(lab, ident="wire", params=ImpairmentParams(delay_ms=5.0)))
    said = str(impaired.value)
    if "elsewhere" not in (link.a.host, link.b.host):
        assert said.endswith(f"in any placement mode{advice and f'; {advice}'}")
    assert ("otto host" in said) == bool(advice)
    for line in re.findall(r"'otto host (.*?)'", said):
        host_id, *args = shlex.split(line)
        host = lab.hosts[host_id]
        with (
            active_context(lab, dry_run=True),
            patch("otto.fleet.get_host", return_value=host),
            patch("otto.cli.expose.host_class_for_id", return_value=type(host)),
        ):
            tried = DispatchRunner().invoke(host_app, [host_id, *args])
        assert tried.exit_code == 0, tried.output
    if dry:
        return
    with pytest.raises(ValueError, match="wire") as repaired:
        asyncio.run(repair_link(lab, ident="wire"))
    assert "otto host" not in str(repaired.value), "there is nothing to repair with it"


@pytest.mark.parametrize(("link", "advice"), [(_to_local("test2"), ONE), (_to_local("fat"), "")])
def test_the_list_has_the_advice_too(link: Link, advice: str) -> None:
    state = LinkState(
        link=link, impairable=False, unreachable=False, by_direction={}, refusal="'local' is otto's"
    )
    with (
        active_context(_own_machine_lab()),
        patch("otto.link.manage.read_link_states", AsyncMock(return_value=[state])),
        patch("otto.link.manage.unaccounted_sites", AsyncMock(return_value=[])),
    ):
        result = DispatchRunner().invoke(link_app, ["list"])
    row = f"  not impairable: 'local' is otto's{advice and f'; {advice}'}"
    assert row in result.output.splitlines()
