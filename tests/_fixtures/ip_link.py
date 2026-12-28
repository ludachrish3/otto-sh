"""``ip -o link show`` as a host prints it."""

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
