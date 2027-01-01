"""Several copies of one bed guest: their addresses, their lab entries and the bed file.

Copy 1 is the lab file's guest. Every other copy gets a /30, a TAP, a console port and a key of
its own, and its lab entry is the guest's with those laid over it. The **bed file** is what the
bed tells the tests about the guests it started.

Only the standard library is imported: the guest script's table call runs this under the system
Python of the host container.
"""

from __future__ import annotations

import copy as copying
import ipaddress
import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Any

MAX_COPIES = 8
"""The most copies one guest may have, itself included."""

_COPY_BLOCK = "198.51.100."
"""The copies' addresses: copy k's /30 starts at ``100 + 4k`` of this block."""

_TAP_LIMIT = 15
"""The longest interface name Linux takes."""


@dataclass(frozen=True)
class Copy:
    """One copy of a bed guest."""

    element: str
    number: int
    """1 is the lab file's guest."""

    ip: str
    host_ip: str
    tap: str
    console_port: int | None
    key: str
    """Names the unit, wrapper, lookup and start record: ``1.35.0``, then ``1.35.0-2``."""


@dataclass(frozen=True)
class BedFile:
    """The guests a bed started, as the tests need to know them."""

    copies: tuple[Copy, ...]
    shared_cpu: dict[str, str]
    """Element to the name of the group it shares a scarce processor with; absent: none."""

    own_bed: bool
    """The whole bed belongs to this run."""


def parse_counts(text: str) -> dict[str, int]:
    """Read ``element=count`` pairs joined by commas; empty text is no pair at all."""
    counts: dict[str, int] = {}
    if not text:
        return counts
    for part in text.split(","):
        found = re.fullmatch(r"([^=\s]+)=([0-9]+)", part)
        if found is None or not 1 <= int(found[2]) <= MAX_COPIES or found[1] in counts:
            raise ValueError(
                f"bad copy count {part!r}: each part is one element=N, with N in 1..{MAX_COPIES}"
            )
        counts[found[1]] = int(found[2])
    return counts


def expand(first: Copy, count: int) -> tuple[Copy, ...]:
    """*first* and the ``count - 1`` copies made from it."""
    if first.number != 1:
        raise ValueError(f"only copy number 1 expands, not {first.number} of {first.element}")
    if not 1 <= count <= MAX_COPIES:
        raise ValueError(f"{first.element} takes 1 to {MAX_COPIES} copies, not {count}")
    return (first, *(_nth(first, number) for number in range(2, count + 1)))


def _nth(first: Copy, number: int) -> Copy:
    tap = f"{first.tap}-{number}"
    if len(tap) > _TAP_LIMIT:
        raise ValueError(f"TAP name {tap!r} is longer than {_TAP_LIMIT} characters")
    network = 100 + 4 * number
    return replace(
        first,
        number=number,
        ip=f"{_COPY_BLOCK}{network + 1}",
        host_ip=f"{_COPY_BLOCK}{network + 2}",
        tap=tap,
        console_port=None if first.console_port is None else first.console_port + number - 1,
        key=f"{first.key}-{number}",
    )


def overlay(entry: dict[str, Any], copy: Copy) -> dict[str, Any]:
    """Lay *copy*'s addresses over a deep copy of the guest's lab *entry*; copy 1 changes nothing.

    Replaced are ``ip``, the address and subnet of the one interface that holds the old ``ip``,
    and ``console_options.port`` when the entry has one. An entry that holds the old address
    anywhere else is refused: that place would still reach copy 1.
    """
    laid = copying.deepcopy(entry)
    if copy.number == 1:
        return laid
    old = laid["ip"]
    laid["ip"] = copy.ip
    for interface in laid.get("interfaces", {}).values():
        if isinstance(interface, dict) and interface.get("ip") == old:
            interface["ip"] = copy.ip
            interface["subnet"] = str(ipaddress.ip_network(f"{copy.ip}/30", strict=False))
            break
    console = laid.get("console_options")
    if console and "port" in console:
        if copy.console_port is None:
            raise ValueError(f"the entry has a console port and copy {copy.key} has none")
        console["port"] = copy.console_port
    if _holds(laid, re.compile(rf"(?<!\d)(?<!\d\.){re.escape(old)}(?!\.?\d)")):
        raise ValueError(
            f"the entry of {copy.element} holds {old} outside ip and one interface: "
            f"copy {copy.number} would reach copy 1 there"
        )
    return laid


def _holds(node: object, address: re.Pattern[str]) -> bool:
    if isinstance(node, dict):
        return any(_holds(part, address) for pair in node.items() for part in pair)
    if isinstance(node, (list, tuple)):
        return any(_holds(part, address) for part in node)
    return isinstance(node, str) and address.search(node) is not None


def write(path: Path, bed: BedFile) -> None:
    """Put *bed* at *path* in one step: a reader sees the old file or the whole new one."""
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    staged = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(asdict(bed), stream)
        staged.chmod(0o644)  # mkstemp's 0600 would hide it from a lane run as another user
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def read(path: Path) -> BedFile:
    """Read the bed file at *path*: OSError if unreadable, ValueError if it is not one."""
    text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(text)
        _check_fields(data, BedFile)
        copies = data["copies"]
        shared_cpu = data["shared_cpu"]
        _check(isinstance(copies, list), "copies is no list")
        for one in copies:
            _check_fields(one, Copy)
            _check(type(one["number"]) is int, "number is no integer")
            _check(type(one["console_port"]) in (int, type(None)), "console_port is no port")
            for name in ("element", "ip", "host_ip", "tap", "key"):
                _check(isinstance(one[name], str), f"{name} is no text")
        _check(
            isinstance(shared_cpu, dict) and all(isinstance(v, str) for v in shared_cpu.values()),
            "shared_cpu is no table of names",
        )
        _check(type(data["own_bed"]) is bool, "own_bed is no truth value")
    except ValueError as error:
        raise ValueError(f"{path} is not a bed file: {error}") from error
    return BedFile(
        copies=tuple(Copy(**one) for one in copies),
        shared_cpu=shared_cpu,
        own_bed=data["own_bed"],
    )


def _check(holds: bool, problem: str) -> None:
    if not holds:
        raise ValueError(problem)


def _check_fields(data: object, record: type[Copy | BedFile]) -> None:
    names = {field.name for field in fields(record)}
    _check(
        isinstance(data, dict) and set(data) == names,
        f"a {record.__name__} has exactly the fields {sorted(names)}",
    )
