#!/usr/bin/env python3
"""A second bed's network namespace on the dev VM: set it up, and run a command in it.

Every bed answers on the same addresses (``scripts/beds.py``). tech1 is on dev's
host-only NIC in the root namespace; a second bed is on a VirtualBox internal
network that dev joins with one more NIC (the Vagrantfile pins its MAC and leaves it
unconfigured). ``up`` moves that NIC into the namespace ``otto-bed-<bed>`` and gives
it dev's lab address there, ``10.10.200.100/24``, so inside the namespace
``10.10.200.11`` is the bed's own test1, and tech1 cannot be reached at all. A veth
pair to the root namespace, NATed, carries everything else (GitHub, PyPI); the root
namespace rejects anything from it bound for the lab's own /24, so a bed whose NIC
is down fails loudly instead of reaching tech1.

Usage (on the dev VM)::

    sudo python3 scripts/bed_netns.py up bed2      # idempotent; after every dev boot
    sudo python3 scripts/bed_netns.py down bed2
    python3 scripts/bed_netns.py status bed2
    python3 scripts/bed_netns.py exec bed2 -- make gate-tip

``exec`` runs the command as the calling user, with the calling environment and
``OTTO_BED=<bed>``, inside the namespace (through ``sudo ip netns exec`` and
``setpriv``; dev's ``vagrant`` sudoes without a password). Standard library only, so
root runs it with the system ``python3``.
"""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts.bed_registry import BED_ENV, NETNS_DIR, Bed, BedError, bed_named

DEV_ADDRESS = "10.10.200.100/24"
"""dev's address on every bed's lab network: tech1's eth1 has it in the root namespace."""
LAB_NET = "10.10.200.0/24"
"""The lab network every bed carries; the egress never forwards to it."""
RESOLV_SOURCE = Path("/run/systemd/resolve/resolv.conf")
"""The upstream servers systemd-resolved uses: the root namespace's 127.0.0.53 is not
reachable from the namespace, so it gets these instead (``/etc/netns/<ns>/resolv.conf``)."""


class NetnsError(Exception):
    """A step failed, or the namespace is not up."""


def _netns(bed: Bed) -> str:
    """Return *bed*'s namespace; tech1, on the root namespace, has none."""
    if bed.netns is None:
        raise NetnsError(f"bed {bed.name} runs in the root namespace: it has no namespace")
    return bed.netns


def _mac(bed: Bed) -> str:
    """Return the MAC of dev's NIC on *bed*'s network."""
    if bed.mac is None:
        raise NetnsError(f"bed {bed.name} names no NIC MAC")
    return bed.mac


def _egress(bed: Bed) -> str:
    """Return the /30 *bed*'s namespace reaches the uplink by."""
    if bed.egress is None:
        raise NetnsError(f"bed {bed.name} names no egress /30")
    return bed.egress


def _run(*argv: str, check: bool = True, ns: "str | None" = None) -> subprocess.CompletedProcess:
    cmd = ["ip", "netns", "exec", ns, *argv] if ns else list(argv)
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603 -- fixed ip argv, no shell
    if check and result.returncode != 0:
        raise NetnsError(f"{' '.join(cmd)}: {result.stderr.strip() or result.returncode}")
    return result


def _veth(bed: Bed) -> "tuple[str, str]":
    """Return the veth pair's root and namespace ends (IFNAMSIZ: 15 characters)."""
    return f"obh-{bed.name}"[:15], f"obn-{bed.name}"[:15]


def _egress_addresses(bed: Bed) -> "tuple[str, str]":
    """Return the root and namespace ends' addresses, the /30's first and second hosts."""
    egress = _egress(bed)
    net, _, prefix = egress.partition("/")
    a, b, c, d = (int(x) for x in net.split("."))
    return f"{a}.{b}.{c}.{d + 1}/{prefix}", f"{a}.{b}.{c}.{d + 2}/{prefix}"


def _nic_by_mac(mac: str, ns: "str | None" = None) -> "str | None":
    """Return the interface carrying *mac*, in the root namespace or in *ns*."""
    out = _run("ip", "-o", "link", "show", ns=ns).stdout
    for line in out.splitlines():
        if mac.lower() in line.lower():
            return line.split(":", 2)[1].strip().split("@")[0]
    return None


def _delete_rule(table: str, rule: "tuple[str, ...]") -> None:
    """Delete every copy of *rule*."""
    chain, *rest = rule
    while _run("iptables", "-t", table, "-D", chain, *rest, check=False).returncode == 0:
        pass


def _place_rule(table: str, rule: "tuple[str, ...]", insert: bool) -> None:
    """Put *rule* in place once: an inserted rule is re-inserted, so it is at the top again.

    docker inserts its own jumps at the top of FORWARD when it restarts; re-inserting on
    every ``up`` puts the lab reject back above them.
    """
    chain, *rest = rule
    if insert:
        _delete_rule(table, rule)
    elif _run("iptables", "-t", table, "-C", chain, *rest, check=False).returncode == 0:
        return
    _run("iptables", "-t", table, "-I" if insert else "-A", chain, *rest)


def _uplink() -> str:
    """Return the root namespace's default-route interface: the egress leaves by it alone."""
    out = _run("ip", "-o", "route", "show", "default").stdout.split()
    if "dev" not in out:
        raise NetnsError("the dev VM has no default route for the bed's egress")
    return out[out.index("dev") + 1]


def _egress_rules(bed: Bed, uplink: str = "eth0") -> "list[tuple[str, tuple[str, ...], bool]]":
    """Return the rules ``up`` places, in order; an inserted rule ends on top: the last is first."""
    host_end, _ = _veth(bed)
    egress = _egress(bed)
    return [
        ("nat", ("POSTROUTING", "-s", egress, "-o", uplink, "-j", "MASQUERADE"), False),
        ("filter", ("FORWARD", "-i", host_end, "-o", uplink, "-j", "ACCEPT"), True),
        (
            "filter",
            (
                "FORWARD",
                "-o",
                host_end,
                "-m",
                "conntrack",
                "--ctstate",
                "RELATED,ESTABLISHED",
                "-j",
                "ACCEPT",
            ),
            True,
        ),
        # dev's own tech1 address (10.10.200.100) is local, so INPUT, not FORWARD
        ("filter", ("INPUT", "-i", host_end, "-d", LAB_NET, "-j", "REJECT"), True),
        # inserted last, so first: nothing from the namespace reaches tech1
        ("filter", ("FORWARD", "-i", host_end, "-d", LAB_NET, "-j", "REJECT"), True),
    ]


def _second_bed(name: str) -> Bed:
    bed = bed_named(name)
    if bed.netns is None or bed.mac is None or bed.egress is None:
        raise BedError(f"bed {name} is reached from the root namespace; it has no namespace")
    return bed


def up(bed: Bed) -> None:
    """Make the namespace, move the bed NIC in, address it, and give it NATed egress."""
    ns = _netns(bed)
    mac = _mac(bed)
    if not (NETNS_DIR / ns).exists():
        _run("ip", "netns", "add", ns)
    nic = _nic_by_mac(mac, ns)
    if nic is None:
        root_nic = _nic_by_mac(mac)
        if root_nic is None:
            raise NetnsError(
                f"no NIC with MAC {mac} on this VM: dev needs its {bed.name} NIC, which "
                f"the Vagrantfile adds with OTTO_BED2 set (then `vagrant reload dev`)"
            )
        _run("ip", "link", "set", root_nic, "netns", ns)
        nic = root_nic
    _run("ip", "link", "set", "lo", "up", ns=ns)
    if DEV_ADDRESS not in _run("ip", "-o", "addr", "show", "dev", nic, ns=ns).stdout:
        _run("ip", "addr", "add", DEV_ADDRESS, "dev", nic, ns=ns)
    _run("ip", "link", "set", nic, "up", ns=ns)
    host_end, ns_end = _veth(bed)
    host_addr, ns_addr = _egress_addresses(bed)
    if _run("ip", "link", "show", host_end, check=False).returncode != 0:
        _run("ip", "link", "add", host_end, "type", "veth", "peer", "name", ns_end)
        _run("ip", "link", "set", ns_end, "netns", ns)
    if host_addr not in _run("ip", "-o", "addr", "show", "dev", host_end).stdout:
        _run("ip", "addr", "add", host_addr, "dev", host_end)
    _run("ip", "link", "set", host_end, "up")
    if ns_addr not in _run("ip", "-o", "addr", "show", "dev", ns_end, ns=ns).stdout:
        _run("ip", "addr", "add", ns_addr, "dev", ns_end, ns=ns)
    _run("ip", "link", "set", ns_end, "up", ns=ns)
    _run("ip", "route", "replace", "default", "via", host_addr.split("/")[0], ns=ns)
    Path("/proc/sys/net/ipv4/ip_forward").write_text("1\n")
    for table, rule, insert in _egress_rules(bed, _uplink()):
        _place_rule(table, rule, insert)
    if not RESOLV_SOURCE.is_file():
        raise NetnsError(
            f"{RESOLV_SOURCE} is missing (is systemd-resolved up?): the namespace has no DNS"
        )
    resolv = Path("/etc/netns") / ns / "resolv.conf"
    resolv.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(RESOLV_SOURCE, resolv)
    print(f"bed-netns: {bed.name} up: {nic} {DEV_ADDRESS} in {ns}, egress {host_end}")


def down(bed: Bed) -> None:
    """Undo ``up``: the rules, the veth pair and the namespace (its NIC goes back to root).

    Refused while anything runs inside: a process left in a deleted namespace keeps it,
    and its NIC, so the next ``up`` would find no NIC to move.
    """
    ns = _netns(bed)
    if (NETNS_DIR / ns).exists():
        pids = _run("ip", "netns", "pids", ns).stdout.split()
        if pids:
            raise NetnsError(f"{ns} still runs pids {' '.join(pids)}: stop them first")
    for table, rule, _insert in _egress_rules(bed, _uplink()):
        _delete_rule(table, rule)
    host_end, _ = _veth(bed)
    _run("ip", "link", "del", host_end, check=False)
    if (NETNS_DIR / ns).exists():
        _run("ip", "netns", "del", ns)
    shutil.rmtree(Path("/etc/netns") / ns, ignore_errors=True)
    print(f"bed-netns: {bed.name} down")


def status(bed: Bed) -> int:
    """Say whether the namespace is up with the bed NIC addressed; 0 up, 1 not."""
    ns = _netns(bed)
    if not (NETNS_DIR / ns).exists():
        print(f"bed-netns: {bed.name} down (no namespace {ns})")
        return 1
    print(
        f"bed-netns: {bed.name}: namespace {ns} exists (`sudo python3 {__file__} up "
        f"{bed.name}` is idempotent)"
    )
    return 0


def exec_argv(
    bed: Bed,
    command: "list[str]",
    *,
    uid: int,
    gid: int,
    path: str,
    identity: "dict[str, str] | None" = None,
) -> "list[str]":
    """Return the argv running *command* as *uid*/*gid* in the bed's namespace, ``OTTO_BED`` set.

    ``sudo -E`` keeps the caller's environment, but sudo's ``secure_path`` replaces
    ``PATH`` and sudo may reset ``HOME`` and the user names, so ``env`` puts the
    caller's back (*identity*: ``HOME``, ``USER``, ``LOGNAME``), and drops sudo's own.
    """
    ns = _netns(bed)
    return [
        "sudo", "-n", "-E", "ip", "netns", "exec", ns,
        "setpriv", f"--reuid={uid}", f"--regid={gid}", "--init-groups",
        "--inh-caps=-all", "--bounding-set=-all",
        "env", "-u", "SUDO_USER", "-u", "SUDO_UID", "-u", "SUDO_GID", "-u", "SUDO_COMMAND",
        *(f"{k}={v}" for k, v in (identity or {}).items()),
        f"PATH={path}", f"{BED_ENV}={bed.name}", *command,
    ]  # fmt: skip


def main(argv: "list[str] | None" = None) -> int:
    """Run a verb; 0 done, 1 failed or down, 2 usage."""
    parser = argparse.ArgumentParser(description="a second bed's network namespace on dev")
    verbs = parser.add_subparsers(dest="verb", required=True)
    for verb in ("up", "down", "status"):
        verbs.add_parser(verb).add_argument("bed")
    run = verbs.add_parser("exec", help="run a command on the bed's network, as you")
    run.add_argument("bed")
    run.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.verb == "exec":
        args.command = args.command[1:] if args.command[:1] == ["--"] else args.command
        if not args.command:
            parser.error("exec needs a command after --")
    try:
        return _run_verb(
            args.verb, _second_bed(args.bed), args.command if args.verb == "exec" else []
        )
    except (BedError, NetnsError) as exc:
        print(f"bed-netns: {exc}", file=sys.stderr)
        return 1


def _run_verb(verb: str, bed: Bed, command: "list[str]") -> int:
    """Run *verb* on *bed*; ``exec`` replaces this process and does not return."""
    if verb == "exec":
        if not (NETNS_DIR / _netns(bed)).exists():
            up_cmd = f"sudo python3 {__file__} up {bed.name}"
            raise NetnsError(f"bed {bed.name}'s namespace is not up: {up_cmd}")
        identity = {k: os.environ[k] for k in ("HOME", "USER", "LOGNAME") if k in os.environ}
        argv = exec_argv(
            bed, command, uid=os.getuid(), gid=os.getgid(),
            path=os.environ.get("PATH", "/usr/bin:/bin"), identity=identity,
        )  # fmt: skip
        os.execvp("sudo", argv)  # noqa: S606, S607 -- sudo by PATH, as the operator would run it
    if verb == "status":
        return status(bed)
    if os.geteuid() != 0:
        raise NetnsError(f"{verb} changes the VM's network: run it with sudo")
    if verb == "up":
        up(bed)
    else:
        down(bed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
