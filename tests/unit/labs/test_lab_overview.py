"""``otto lab show``: the lab as a readable tree, not a Python repr (#685).

The library answers what each host and link IS (:func:`otto.labs.overview.lab_overview`,
plain values); the CLI draws the tree (:func:`otto.cli.show_lab.render_lab`). Both
run against a hand-built lab: no host is contacted.
"""

from pathlib import Path

from rich.console import Console

from otto.host.element import Element
from otto.host.local_host import LocalHost
from otto.host.login_proxy import Cred
from otto.host.product import ShellProduct
from otto.host.unix_host import UnixHost
from otto.labs.loader import Lab
from otto.labs.overview import HostOverview, LinkOverview, lab_overview
from otto.link.model import Link, LinkEndpoint
from otto.logger.mode import LogMode
from otto.result import Result
from otto.utils import Status


class _Agent(ShellProduct):
    async def install(self, host):
        return Result(status=Status.Success)

    async def uninstall(self, host):
        return Result(status=Status.Success)

    async def is_installed(self, host):
        return False


def _unix(element: str, ip: str, **kw) -> UnixHost:
    return UnixHost(
        ip=ip,
        element=Element(name=element),
        creds=[Cred(login="admin", password="secret")],
        log=LogMode.QUIET,
        **kw,
    )


def _lab() -> Lab:
    lab = Lab(name="bench")
    router = _unix("router1", "10.0.0.1", term="ssh", transfer="sftp")
    router.products = [
        _Agent(artifact=Path("/b/agent.tar.gz")),
        _Agent(artifact=Path("/b/kcov.ko")),
    ]
    lab.add_host(router)
    lab.add_host(_unix("dut1", "10.0.0.2", term="telnet", transfer="nc", hop=router.id))
    lab.add_host(LocalHost())
    lab.links.append(
        Link(a=LinkEndpoint(router.id, "eth1"), b=LinkEndpoint("dut1"), protocol="udp", name="ab")
    )
    return lab


def test_the_overview_names_every_host_and_link_as_plain_values() -> None:
    lab = _lab()
    overview = lab_overview(lab)
    assert overview.name == "bench"
    by_id = {h.id: h for h in overview.hosts}
    assert list(by_id) == list(lab.hosts)  # lab order
    router = by_id["router1"]
    assert router == HostOverview(
        id="router1",
        kind="UnixHost",
        address="10.0.0.1",
        transports=["ssh", "sftp"],
        products=["agent.tar.gz", "kcov.ko"],
        reach=["router1"],
    )
    assert by_id["dut1"].address == "10.0.0.2 (via router1)"
    assert by_id["dut1"].reach == ["router1", "dut1"]
    assert by_id["local"].reach == []  # the root: otto runs here
    assert not any(h.via_outside or h.reach_failure for h in overview.hosts)
    assert by_id["dut1"].transports == ["telnet", "nc"]
    assert by_id["local"].kind == "LocalHost"
    assert by_id["local"].address == "this machine"
    assert overview.links == [LinkOverview(id="ab", a="router1:eth1", b="dut1", protocol="udp")]


def _render(width: int = 80, depth: int = 0) -> str:
    from otto.cli.show_lab import render_lab

    console = Console(width=width, record=True, color_system=None)
    render_lab(_lab(), depth=depth, console=console)
    return console.export_text()


def test_the_tree_shows_the_lab_its_hosts_and_links() -> None:
    text = _render()
    # No Python repr.
    assert "Lab(" not in text
    assert "name=" not in text
    for expected in (
        "bench",
        "router1",
        "UnixHost",
        "10.0.0.1",
        "ssh",
        "sftp",
        "agent.tar.gz, kcov.ko",
        "dut1",
        "10.0.0.2 (via router1)",
        "local",
        "LocalHost",
        "this machine",
        "ab",
        "router1:eth1",
        "udp",
    ):
        assert expected in text, (expected, text)


def test_the_tree_fits_80_columns() -> None:
    text = _render(width=80)
    assert max(len(line) for line in text.splitlines()) <= 80, text


def test_lab_depth_limits_how_far_the_tree_opens() -> None:
    shallow = _render(depth=1)
    assert "router1" in shallow
    assert "10.0.0.1" not in shallow  # host details sit one level further down
    assert "10.0.0.1" in _render(depth=0)
    # A closed links branch says how many it holds rather than sitting empty.
    assert "links (1)" in shallow
    assert "router1:eth1" not in shallow


def test_a_lab_with_no_links_has_no_links_branch() -> None:
    from otto.cli.show_lab import render_lab

    lab = Lab(name="solo")
    lab.add_host(LocalHost())
    console = Console(width=80, record=True, color_system=None)
    render_lab(lab, depth=0, console=console)
    text = console.export_text()
    assert "links" not in text
    assert "local" in text


def test_show_lab_hosts_targetable_and_links_filtered(monkeypatch, tmp_path: Path) -> None:
    """``otto lab show`` draws the scoped view: no out-of-scope host, no link that touches one."""
    from tests._fixtures.fleet import dispatch_root, scope_workspace

    ws = scope_workspace(tmp_path)
    ws.lab.links.append(Link(a=LinkEndpoint("a-dut"), b=LinkEndpoint("local"), name="kept"))
    ws.lab.links.append(Link(a=LinkEndpoint("a-dut"), b=LinkEndpoint("a-jump"), name="dropped"))

    overview = lab_overview(ws.ctx.lab)
    assert [h.id for h in overview.hosts] == ["a-dut", "local"]
    assert [link.id for link in overview.links] == ["kept"]

    result = dispatch_root(
        monkeypatch,
        ["lab", "show"],
        lab=ws.lab,
        projects=[ws.inscope, ws.outscope],
        env={"COLUMNS": "240"},
    )
    assert result.exit_code == 0, (result.output, repr(result.exception))
    # The fleet INFO line names the host outside the scope, and a-dut's address says it hops
    # through it; the drawn tree must hold no node for it.
    tree = [line for line in result.stdout.splitlines() if line.startswith("\u2502")]
    assert any("\u2500\u2500 a-dut" in line for line in tree)
    assert any("kept" in line for line in tree)
    assert not any("\u2500\u2500 a-jump" in line for line in tree)
    assert not any("dropped" in line for line in tree)


def _fields_naming(record: HostOverview, host_id: str) -> list[str]:
    """The fields of *record*, other than ``address``, whose value mentions *host_id*."""
    import dataclasses

    return [
        f.name
        for f in dataclasses.fields(record)
        if f.name != "address" and host_id in repr(getattr(record, f.name))
    ]


def test_out_of_scope_hop_is_dropped_and_flagged(tmp_path: Path) -> None:
    """``a-dut`` hops through ``a-jump`` and ``b-jump``, neither in scope: both leave its reach."""
    from tests._fixtures.fleet import scope_workspace

    ws = scope_workspace(tmp_path, labs=("alpha", "beta"))
    by_id = {h.id: h for h in lab_overview(ws.ctx.lab).hosts}
    assert "a-jump" not in by_id
    assert "b-jump" not in by_id
    dut = by_id["a-dut"]
    assert dut.reach == ["a-dut"]
    assert dut.via_outside is True
    assert dut.reach_failure is None
    # The host's own address still says how it is reached.
    assert "(via a-jump)" in dut.address
    for outside in ("a-jump", "b-jump"):
        assert _fields_naming(dut, outside) == [], outside


def test_failure_ids_are_scope_filtered(tmp_path: Path) -> None:
    """A failure names only hosts in scope: an unknown hop and an outside cycle member vanish."""
    from otto.host.errors import ReachFailure
    from tests._fixtures.fleet import scope_workspace

    looping = _unix("a-dut-loop", "192.0.2.50", hop="c-loop")
    partner = _unix("c-loop", "192.0.2.51", hop="a-dut-loop")
    # Without ``beta``, a-dut's chain ends at ``b-jump``, which no lab holds.
    ws = scope_workspace(tmp_path, extra_hosts=[looping, partner])
    by_id = {h.id: h for h in lab_overview(ws.ctx.lab).hosts}
    assert "c-loop" not in by_id

    unknown = by_id["a-dut"]
    assert unknown.reach is None
    assert unknown.reach_failure == ReachFailure("unknown_hop", ())

    cycle = by_id["a-dut-loop"]
    assert cycle.reach is None
    assert cycle.reach_failure == ReachFailure("hop_cycle", ("a-dut-loop",))
    for record, outside in ((unknown, "b-jump"), (unknown, "a-jump"), (cycle, "c-loop")):
        assert _fields_naming(record, outside) == [], (record.id, outside)
