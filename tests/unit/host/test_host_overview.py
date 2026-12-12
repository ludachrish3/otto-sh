"""The per-host overview record and its block drawer live in ``otto.host`` (#1982)."""

from rich.console import Console

from otto.host.host import HostOverview
from otto.host.overview import draw_host_block, host_overview
from otto.labs.overview import lab_overview
from tests.unit.labs.test_lab_overview import _lab

_FIELDS = ("id", "kind", "address", "transports", "products")


def _record() -> HostOverview:
    return HostOverview(
        id="router1",
        kind="UnixHost",
        address="10.0.0.1",
        transports=["ssh", "sftp"],
        products=["agent"],
    )


def _text(renderable) -> str:
    console = Console(record=True, width=80)
    console.print(renderable)
    return console.export_text()


def test_host_overview_matches_lab_overview_for_every_host():
    lab = _lab()
    records = lab_overview(lab).hosts
    assert [r.id for r in records] == list(lab.hosts)
    for record, host in zip(records, lab.hosts.values(), strict=True):
        mine = host_overview(host)
        assert {f: getattr(mine, f) for f in _FIELDS} == {f: getattr(record, f) for f in _FIELDS}


def test_depth_is_not_compared():
    a, b = _record(), _record()
    b.depth = 2
    assert a == b
    assert "depth" not in repr(b)


def test_draw_host_block_depth_1_has_no_children():
    block = draw_host_block(_record(), 1)
    text = _text(block)
    assert "router1" in text
    assert "UnixHost" in text
    assert not block.children
    assert "address" not in text


def test_draw_host_block_depth_0_shows_address_transports_products():
    text = _text(draw_host_block(_record(), 0))
    assert "address: 10.0.0.1" in text
    assert "transports: ssh, sftp" in text
    assert "products: agent" in text


def test_rich_print_of_record_is_a_rounded_panel_with_the_block():
    text = _text(_record())
    assert "╭" in text
    assert "router1" in text
