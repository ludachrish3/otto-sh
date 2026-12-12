"""``otto lab show --graph``: each host under the host otto reaches it through (#1982).

:func:`otto.cli.show_lab.draw_reach_graph` draws the library's reach answer
(:attr:`otto.host.host.HostOverview.reach`); it never nests a host under
its ``hop`` on its own. Every lab here is hand-built and nothing is contacted.
The shape is read off the drawn :class:`rich.tree.Tree`, and the scope rules
(spec item 7a) off its rendered text.
"""

from pathlib import Path

from rich.console import Console
from rich.tree import Tree

from otto.cli.show_lab import draw_reach_graph
from otto.host.docker_host import DockerContainerHost
from otto.host.element import Element
from otto.host.local_host import LocalHost
from otto.host.login_proxy import Cred
from otto.host.options import ConsoleOptions
from otto.host.unix_host import UnixHost
from otto.labs.loader import Lab
from otto.labs.overview import lab_overview
from otto.logger.mode import LogMode


def _unix(name: str, ip: str, **extra) -> UnixHost:
    return UnixHost(
        ip=ip,
        element=Element(name=name),
        creds=[Cred(login="user", password="pass")],
        log=LogMode.QUIET,
        **extra,
    )


def _console(name: str, ip: str, hop: "str | None" = None, **opts) -> UnixHost:
    return _unix(
        name,
        ip,
        hop=hop,
        valid_terms=["console"],
        term="console",
        console_options=ConsoleOptions(**opts),
    )


def _container(parent, service: str) -> DockerContainerHost:
    return DockerContainerHost(
        parent=parent,
        container_id=f"cid-{service}",
        project="r1",
        service=service,
        compose_project="otto-r1",
    )


def _lab(*hosts) -> Lab:
    lab = Lab(name="reach")
    for host in hosts:
        lab.add_host(host)
    return lab


def _graph(lab) -> Tree:
    return draw_reach_graph(lab_overview(lab), lab)


def _id(node: Tree) -> str:
    """The host id a node names: its label without the marker and any dim note."""
    plain = node.label.plain  # ty: ignore[unresolved-attribute] — every label is a Text
    return plain.removeprefix("▶ ").split("  ", 1)[0]


def _parents(tree: Tree) -> "dict[str, list[str]]":
    """Each node's id, mapped to the ids above it from the root down (root included)."""
    found: dict[str, list[str]] = {}

    def walk(node: Tree, above: "list[str]") -> None:
        for child in node.children:
            assert _id(child) not in found, f"{_id(child)} drawn twice"
            found[_id(child)] = above
            walk(child, [*above, _id(child)])

    walk(tree, [_id(tree)])
    return found


def _paths(tree: Tree) -> "list[list[str]]":
    """Every node's id path from below the root down to it, repeats allowed, in draw order."""
    found: list[list[str]] = []

    def walk(node: Tree, above: "list[str]") -> None:
        for child in node.children:
            path = [*above, _id(child)]
            found.append(path)
            walk(child, path)

    walk(tree, [])
    return found


def _text(tree: Tree) -> str:
    console = Console(width=200, record=True, color_system=None)
    console.print(tree)
    return console.export_text()


def test_two_hop_chain_nests():
    a = _unix("a", "10.0.0.1")
    b = _unix("b", "10.0.0.2", hop="a")
    c = _unix("c", "10.0.0.3", hop="b")
    tree = _graph(_lab(LocalHost(), a, b, c))
    assert _id(tree) == "local"
    assert tree.label.plain == "▶ local"  # ty: ignore[unresolved-attribute]
    assert _parents(tree) == {"a": ["local"], "b": ["local", "a"], "c": ["local", "a", "b"]}


def test_console_host_under_server():
    """A ``dial: ssh`` console host sits under its console server, not under its own hop."""
    jump = _unix("jump", "10.0.0.1")
    server = _unix("server", "10.0.0.2", hop="jump")
    other = _unix("other", "10.0.0.4")
    dev = _console("dev", "10.0.0.3", server="server", port=4001, dial="ssh", hop="other")
    parents = _parents(_graph(_lab(LocalHost(), jump, server, other, dev)))
    assert parents["dev"] == ["local", "jump", "server"]


def test_container_under_parent():
    jump = _unix("jump", "10.0.0.1")
    parent = _unix("dockerhost", "10.0.0.2", hop="jump")
    ctr = _container(parent, "web")
    lab = _lab(LocalHost(), jump, parent)
    lab.add_host(ctr)
    assert _parents(_graph(lab))[ctr.id] == ["local", "jump", "dockerhost"]


def test_builtin_local_containers_under_root_never_local_under_local():
    """The built-in runner is the root, its containers sit directly beneath it."""
    local = LocalHost()
    ctr = _container(local, "web")
    lab = _lab(local, _unix("dut", "10.0.0.2"))
    lab.add_host(ctr)
    tree = _graph(lab)
    assert _id(tree) == "local"
    parents = _parents(tree)
    assert "local" not in parents
    assert parents == {"dut": ["local"], ctr.id: ["local"]}


def test_lab_host_named_local_root_is_this_machine():
    """A lab entry that owns the id ``local`` is an ordinary node under a synthetic origin."""
    own_local = _unix("local", "10.0.0.7")
    behind = _unix("behind", "10.0.0.8", hop="local")
    tree = _graph(_lab(own_local, behind))
    assert tree.label.plain == "this machine"  # ty: ignore[unresolved-attribute]
    assert _parents(tree) == {"local": ["this machine"], "behind": ["this machine", "local"]}


def test_cycle_host_under_root_with_reason():
    a = _unix("hosta", "10.0.0.1", hop="hostb")
    b = _unix("hostb", "10.0.0.2", hop="hosta")
    tree = _graph(_lab(LocalHost(), a, b))
    assert _parents(tree) == {"hosta": ["local"], "hostb": ["local"]}
    text = _text(tree)
    assert "hosta  (unreachable: its hops loop through hostb, hosta)" in text
    reason = next(c for c in tree.children if _id(c) == "hosta").label
    assert any(span.style == "dim" for span in reason.spans)  # ty: ignore[unresolved-attribute]


def test_every_failure_kind_is_worded_without_an_id():
    """unknown_hop and unknown_parent come out of the scope filter with no ids."""
    ghost_hop = _unix("lost", "10.0.0.1", hop="ghost")
    looped = _console("looped", "10.0.0.4", server="looped", port=4001)
    orphan = _container(_unix("dockerhost", "10.0.0.2"), "web")
    lab = _lab(LocalHost(), ghost_hop, looped)
    lab.add_host(orphan)
    tree = _graph(lab)
    assert set(_parents(tree)) == {"lost", "looped", orphan.id}
    assert all(above == ["local"] for above in _parents(tree).values())
    text = _text(tree)
    assert "lost  (unreachable: a hop or console server is no host of this lab)" in text
    assert "looped  (unreachable: it names itself as its console server)" in text
    assert f"{orphan.id}  (unreachable: its parent is no host of this lab)" in text
    assert "ghost" not in text


def test_out_of_scope_hop_id_absent_from_graph_output(tmp_path: Path):
    """No id outside the scope appears: not a dropped hop, an unknown hop, nor a cycle member."""
    from tests._fixtures.fleet import scope_workspace

    looping = _unix("a-dut-loop", "192.0.2.50", hop="c-loop")
    partner = _unix("c-loop", "192.0.2.51", hop="a-dut-loop")
    # a-dut hops through a-jump, then b-jump; with beta loaded both resolve,
    # outside the scope.
    ws = scope_workspace(tmp_path, labs=("alpha", "beta"), extra_hosts=[looping, partner])
    lab = ws.ctx.lab
    text = _text(draw_reach_graph(lab_overview(lab), lab))
    assert "a-dut  (via hosts outside this lab)" in text
    for outside in ("a-jump", "b-jump", "c-loop"):
        assert outside not in text, (outside, text)

    # Without beta, a-dut's chain ends at b-jump, which no lab holds: an unknown hop.
    unknown = scope_workspace(tmp_path / "unknown")
    lab = unknown.ctx.lab
    text = _text(draw_reach_graph(lab_overview(lab), lab))
    assert "a-dut  (unreachable:" in text
    for outside in ("a-jump", "b-jump"):
        assert outside not in text, (outside, text)


def test_every_lab_host_ends_exactly_one_path_and_no_route_is_invented():
    """Each host ends exactly one drawn path, its own reach; every node lies on some host's reach.

    An intermediate hop reached on a second route may repeat, but only where
    that route really crosses it: every node's path from the root is a prefix
    of the reach of a host drawn at or below it.
    """
    local = LocalHost()
    jump = _unix("jump", "10.0.0.1")
    server = _unix("server", "10.0.0.2", hop="jump")
    dev = _console("dev", "10.0.0.3", server="server", port=4001, dial="ssh")
    parent = _unix("dockerhost", "10.0.0.5", hop="jump")
    looped = _unix("looped", "10.0.0.6", hop="looped")
    lab = _lab(local, jump, server, dev, parent, looped)
    lab.add_host(_container(parent, "web"))
    lab.add_host(_container(local, "db"))
    overview = lab_overview(lab)
    tree = draw_reach_graph(overview, lab)
    paths = _paths(tree)
    ends = {
        host.id: (host.reach if host.reach is not None else [host.id])
        for host in overview.hosts
        if host.id != "local"
    }
    assert sorted([_id(tree), *ends]) == sorted(lab.hosts)
    for host_id, reach in ends.items():
        assert paths.count(reach) == 1, (host_id, reach, paths)
    for path in paths:
        assert any(reach[: len(path)] == path for reach in ends.values()), (path, paths)
    assert len(paths) == len({tuple(path) for path in paths})


def test_mixed_console_and_ssh_routes_never_merge():
    """A console host reached through its server, hopped through over ssh, draws two routes.

    ``jump`` is a console host served by ``server``; ``target`` hops through
    ``jump`` over ssh. ``target``'s reach is ``jump -> target``, so it is never
    drawn under ``server``: ``jump`` repeats, once at the end of its own route
    and once as ``target``'s first hop.
    """
    server = _unix("server", "10.0.0.2")
    jump = _console("jump", "10.0.0.1", server="server", port=4001, dial="ssh")
    target = _unix("target", "10.0.0.3", hop="jump")
    lab = _lab(LocalHost(), server, jump, target)
    overview = lab_overview(lab)
    reach = {host.id: host.reach for host in overview.hosts}
    assert reach["jump"] == ["server", "jump"]
    assert reach["target"] == ["jump", "target"]
    paths = _paths(_graph(lab))
    assert ["server", "jump", "target"] not in paths
    assert sorted(paths) == sorted([["server"], ["server", "jump"], ["jump"], ["jump", "target"]])


def test_direct_console_host_sits_under_its_server():
    """A ``dial: direct`` console host sits under its console server, not its server's hop."""
    jump = _unix("jump", "10.0.0.1")
    server = _unix("server", "10.0.0.2", hop="jump")
    dev = _console("dev", "10.0.0.3", server="server", port=4001, dial="direct")
    parents = _parents(_graph(_lab(LocalHost(), jump, server, dev)))
    assert parents["dev"] == ["local", "jump", "server"]


def test_a_hop_or_console_server_that_is_no_remote_host_breaks_no_view():
    """``hop: local`` and a ``LocalHost`` console server fail their own host only.

    The tree at depth 1, the graph and ``describe`` still draw every host.
    """
    import asyncio

    from otto.cli.show_lab import render_lab

    local = LocalHost()
    ok = _unix("ok", "10.0.0.1")
    via_local = _unix("vialocal", "10.0.0.2", hop="local")
    on_local = _console("onlocal", "10.0.0.3", server="local", port=4001, dial="ssh")
    lab = _lab(local, ok, via_local, on_local)
    for graph, depth in ((False, 1), (False, 0), (True, 0)):
        console = Console(width=200, record=True, color_system=None)
        render_lab(lab, depth=depth, graph=graph, console=console)
        text = console.export_text()
        for host_id in lab.hosts:
            assert host_id in text, (graph, depth, text)
    text = _text(_graph(lab))
    assert "vialocal  (unreachable: a hop or console server is no remote host)" in text
    assert "onlocal  (unreachable: a hop or console server is no remote host)" in text
    assert _parents(_graph(lab))["ok"] == ["local"]
    for host in lab.hosts.values():
        assert asyncio.run(host.describe()).id == host.id
