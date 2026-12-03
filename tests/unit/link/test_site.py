"""The site types: a place, its record, and how a placement names one."""

from otto.link.params import ImpairmentParams
from otto.link.placement import FlowDirection, Placement
from otto.link.site import Site, SiteRecord, Way, site_of


def test_a_placement_is_an_outbound_site() -> None:
    assert site_of(Placement("h", "eth1", FlowDirection.A_TO_B)) == Site("h", "eth1", Way.OUT)


def test_a_site_defaults_to_the_outbound_way() -> None:
    assert Site("h", "eth1").way is Way.OUT


def test_a_record_exempts_nothing_by_default() -> None:
    assert SiteRecord("h", "eth1", Way.OUT, ImpairmentParams(delay_ms=1.0)).exempt == ()
