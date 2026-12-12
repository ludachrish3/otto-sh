"""``otto lab show``: the loaded lab drawn in a rounded panel, as a tree or a reach graph.

The data is the library's (:func:`otto.labs.overview.lab_overview`); this
module only draws it. In the tree (:func:`lab_tree`) the lab name is the
root; each host is a branch carrying its kind, with its address, transports
and products beneath; the links come last, one line each. In the reach graph
(:func:`draw_reach_graph`) each host ends the branch of its own route from
otto. Every cell is a :class:`rich.text.Text`, so a bracket in a host id or
a product name prints as written.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from rich.console import Console
    from rich.text import Text
    from rich.tree import Tree

    from ..host.errors import ReachFailure
    from ..host.host import HostOverview
    from ..lab_view import LabView
    from ..labs.overview import LabOverview

VIA_OUTSIDE_NOTE = "(via hosts outside this lab)"
"""The note on a host reached through a hop outside the lab; it names no id (spec 7a)."""


def lab_tree(overview: "LabOverview", *, depth: int = 0) -> "Tree":
    """Build the tree for *overview*; *depth* levels below the lab name open (0 = all).

    Level 1 is a host's id and kind (and the ``links`` heading, which carries
    the link count while closed); level 2 is a host's address, transports and
    products, and each link.
    """
    from rich.text import Text
    from rich.tree import Tree

    from ..host.overview import draw_host_block, shows_details

    details = shows_details(depth)
    root = Tree(Text(f"lab {overview.name}", style="bold"), guide_style="dim")
    for host in overview.hosts:
        block = draw_host_block(host, depth)
        block.guide_style = root.guide_style
        root.children.append(block)
    if overview.links:
        heading = "links" if details else f"links ({len(overview.links)})"
        links = root.add(Text(heading, style="bold"))
        if details:
            for link in overview.links:
                row = Text(link.id, style="bold cyan")
                row.append(f"  {link.a} <-> {link.b}  ")
                row.append(link.protocol, style="dim")
                links.add(row)
    return root


def draw_reach_graph(overview: "LabOverview", lab: "LabView") -> "Tree":
    """Draw *overview*'s hosts as a trie of their reach paths, from otto outward.

    The paths are the library's answer (:attr:`HostOverview.reach
    <otto.host.host.HostOverview.reach>`): each host's path is one branch
    from the root, ending at the host, and paths that share a prefix share
    those nodes. So each host ends exactly one branch, its own route, and a
    hop that a second route also crosses repeats there as an intermediate
    node: no route is drawn that otto would not dial. The root is the built-in
    ``local`` host, matched by identity, so its containers sit beneath it and
    ``local`` never sits under ``local``. When a lab entry owns the id
    ``local`` instead, the root is a synthetic origin, ``this machine``, with
    that entry an ordinary node beneath it. A host whose path fails sits under
    the root with the reason; one reached through hops outside the lab carries
    a note. No id outside *lab* is drawn.
    """
    from rich.text import Text
    from rich.tree import Tree

    from ..host.builtin_hosts import BUILTIN_LOCAL_HOST_ID, is_builtin_host
    from ..host.overview import LOCAL_ADDRESS

    root_is_local = is_builtin_host(lab.hosts.get(BUILTIN_LOCAL_HOST_ID))
    root_label = _graph_label(BUILTIN_LOCAL_HOST_ID) if root_is_local else Text(LOCAL_ADDRESS)
    root = Tree(root_label, guide_style="dim")
    nodes: dict[tuple[str, ...], Tree] = {}
    for host in overview.hosts:
        if is_builtin_host(lab.hosts.get(host.id)):
            continue  # the root itself
        if host.reach is None:
            # A failed path is a leaf of its own: it shares no node with a route.
            root.children.append(Tree(_graph_label(host.id, _graph_note(host)), guide_style="dim"))
            continue
        end = _trie_branch(root, nodes, host.reach or [host.id])
        end.label = _graph_label(host.id, _graph_note(host))
    return root


def _trie_branch(root: "Tree", nodes: "dict[tuple[str, ...], Tree]", path: "list[str]") -> "Tree":
    """Add *path* below *root* as one branch, reusing the nodes of a shared prefix; return its end.

    *nodes* maps each drawn path to its node, so two hosts whose routes begin
    alike share those nodes, and a route is never grafted onto another.
    """
    from rich.tree import Tree

    above = root
    for end, host_id in enumerate(path, start=1):
        walked = tuple(path[:end])
        node = nodes.get(walked)
        if node is None:
            node = Tree(_graph_label(host_id), guide_style="dim")
            nodes[walked] = node
            above.children.append(node)
        above = node
    return above


def _graph_label(host_id: str, note: str = "") -> "Text":
    """Return a graph node's label: ``▶ <id>``, then *note* dim."""
    from rich.text import Text

    label = Text("▶ ")
    label.append(host_id, style="bold cyan")
    if note:
        label.append(f"  {note}", style="dim")
    return label


def _graph_note(host: "HostOverview") -> str:
    """Return a node's dim note: why its path fails, or that it crosses hosts outside the lab."""
    if host.reach_failure is not None:
        return f"(unreachable: {_failure_reason(host.reach_failure)})"
    return VIA_OUTSIDE_NOTE if host.via_outside else ""


def _failure_reason(failure: "ReachFailure") -> str:
    """Word *failure* from its kind and its ids, which the lab overview filtered to the lab."""
    if failure.kind == "hop_cycle":
        through = f" through {', '.join(failure.ids)}" if failure.ids else ""
        return f"its hops loop{through}"
    if failure.kind == "unknown_hop":
        return "a hop or console server is no host of this lab"
    if failure.kind == "hop_not_remote":
        return "a hop or console server is no remote host"
    if failure.kind == "unknown_parent":
        return "its parent is no host of this lab"
    return "it names itself as its console server"


def render_lab(
    lab: "LabView", *, depth: int = 0, graph: bool = False, console: "Console | None" = None
) -> None:
    """Print *lab* in a rounded panel: as a tree opened *depth* levels, or as the reach graph."""
    from rich import box, get_console
    from rich.panel import Panel
    from rich.text import Text

    from ..labs.overview import lab_overview

    out = console if console is not None else get_console()
    overview = lab_overview(lab)
    if graph:
        title = Text(f"lab {overview.name}", style="bold")
        out.print(
            Panel(draw_reach_graph(overview, lab), box=box.ROUNDED, expand=False, title=title)
        )
        return
    out.print(Panel(lab_tree(overview, depth=depth), box=box.ROUNDED, expand=False))
