"""Read ``hosts.json``, what differs per host on the lab bed.

The provision scripts and the image build ask for one value by its dotted path::

    python3 scripts/bed/hosts.py get host.test1.mgmt_ip

A list prints one element a line, and a table is refused. A path that is not in the file
exits 1 saying so, never an empty answer. The Vagrantfile reads ``hosts.json`` itself, with
Ruby's own JSON, and starts no Python.

The file's fields. ``bed``: the three networks a host has, each by interface name and
subnet (``nat_*``, the VM's NAT NIC; ``mgmt_*``, the lab network; ``data_*``, the data plane
that ``base.sh`` checks each host holds), and the two addresses the machine running pytest has
on the last two (``runner_mgmt_ip``, ``runner_data_ip``; ``scripts/bed/runner_bed.py`` gives
them to a runner). ``console``: test2's serial console is a null-modem made of socat over
the lab network, served on ``port`` by ser2net on ``server``; ``host`` listens for the far end
on ``link_port``. Per ``host.<id>`` (the lab's id, test1 to test4): ``name`` (the machine name;
the lab calls test4 ``zephyr``), ``group`` (``unix`` for the three interchangeable Unix hosts,
``embedded`` for test4), ``mgmt_ip``, ``data_ip``, ``sudo`` (the lines of the ``test`` login's
sudoers file; none means ``test`` is no sudoer) and ``roles`` (scripts of
``scripts/bed/provision/`` run after ``base.sh``, in this order), and for a docker host
``images`` (the images its daemon holds before a test runs; ``docker.sh start`` pulls what is
missing, so a rebuilt VM and a fresh container both get them). What only a Vagrant VM has
(its memory, the BusyBox and kernel-module guests) is in the Vagrantfile alone.
"""

import json
import sys
from pathlib import Path
from typing import Any

HOSTS_FILE = Path(__file__).resolve().with_name("hosts.json")


def read_hosts(path: Path = HOSTS_FILE) -> "dict[str, Any]":
    """Return the whole table of *path*."""
    return json.loads(path.read_text(encoding="utf-8"))


def lookup(table: "dict[str, Any]", dotted: str) -> Any:
    """Return the value at *dotted* (``host.test1.mgmt_ip``) in *table*.

    Raises:
        KeyError: no such path.
    """
    node: Any = table
    for key in dotted.split("."):
        if not isinstance(node, dict) or key not in node:
            raise KeyError(dotted)
        node = node[key]
    return node


def render(value: Any) -> str:
    """Return *value* as shell text: a list one element a line, a scalar as it reads.

    Raises:
        TypeError: *value* is a table.
    """
    if isinstance(value, dict):
        raise TypeError("a table has no single text form; name one of its keys")
    if isinstance(value, list):
        return "\n".join(str(item) for item in value)
    return str(value)


def main(argv: "list[str] | None" = None) -> int:
    """Run the command line; return its exit status."""
    args = sys.argv[1:] if argv is None else argv
    command, *rest = args or [""]
    if command == "get" and len(rest) == 1:
        try:
            text = render(lookup(read_hosts(), rest[0]))
        except (KeyError, TypeError) as exc:
            print(
                f"hosts.py: {HOSTS_FILE.name} has no value at {rest[0]!r} ({exc})", file=sys.stderr
            )
            return 1
        if text:
            print(text)
        return 0
    print("usage: hosts.py get <dotted.path>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
