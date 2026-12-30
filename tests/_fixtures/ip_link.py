"""``ip -o link show`` as a host prints it."""

from collections.abc import Iterable

LINK_LO = (
    "1: lo: <LOOPBACK,UP,LOWER_UP> mtu 65536 qdisc noqueue state UNKNOWN mode DEFAULT group "
    "default qlen 1000\\    link/loopback 00:00:00:00:00:00 brd 00:00:00:00:00:00\n"
)
"""What it prints on every host, whatever else that has."""


def link_line(
    index: int,
    name: str,
    *,
    flags: str = "BROADCAST,MULTICAST,UP,LOWER_UP",
    qdisc: str = "noqueue",
    state: str = "UP",
    qlen: int = 1000,
    address: str = "52:54:00:12:34:56",
) -> str:
    """One line of ``ip -o link show``."""
    return (
        f"{index}: {name}: <{flags}> mtu 1500 qdisc {qdisc} state {state} mode DEFAULT group "
        f"default qlen {qlen}\\    link/ether {address} brd ff:ff:ff:ff:ff:ff\n"
    )


def links_with(links: str, *, addresses: str, routed: Iterable[str] = ()) -> str:
    """Return the listing *links* with a line for every other device a host shows elsewhere.

    *addresses* is what its ``ip -o addr show`` answers, and *routed* are the devices
    its routes name. A host lists all of them.
    """
    held = {line.split(": ")[1].partition("@")[0] for line in links.splitlines()}
    shown = [line.split()[1].rstrip(":") for line in addresses.splitlines()]
    more = [dev for dev in dict.fromkeys([*shown, *routed]) if dev not in held]
    return links + "".join(link_line(n, dev) for n, dev in enumerate(more, start=50))
