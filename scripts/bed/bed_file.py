"""What a bed that a runner brings up says about itself (``scripts/bed/runner_bed.py``).

``up`` writes the **bed file** last, and ``run`` names it to the lane as ``OTTO_BED_FILE``. The
tests read from it which of the local bed's locks this bed does not need, and the copies of a
guest (``scripts/bed/guest_copies.py``); ``run`` reads which start
of each guest it has to find again after the lane, and whether the bed is the one that an old
kernel's lane asks for. The local bed has no bed file.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from scripts.bed.guest_copies import Copy


@dataclass(frozen=True)
class GuestStart:
    """The start of a guest's systemd unit that became ready."""

    guest: str
    container: str
    unit: str
    invocation: str
    """Its ``InvocationID``: every start of a unit has its own, whoever made it."""


@dataclass(frozen=True)
class BedFile:
    """The facts of one bed."""

    own_bed: bool
    """The whole bed belongs to one run, so no other run can be on one of its consoles."""

    guests_share_cpu: bool
    """The guests that can run on KVM (BusyBox, Ubuntu) are emulated, and slow each other down on
    the processors of their host. The Zephyr guests are always emulated; this is not about them."""

    starts: tuple[GuestStart, ...] = ()

    copies: tuple[Copy, ...] = ()
    """Every copy of each guest that has several, copy 1 included."""

    kmodcov_kernel: str = ""
    """The one kernel whose old-kernel guests ``BED_KMODCOV_KERNEL`` asked for, or empty when it
    named none: then the bed has those of every kernel, if its view holds them at all."""

    accel: str = ""
    """What the guests that can run on KVM were asked to run on: ``kvm`` or ``tcg``."""


def write(path: Path, bed: BedFile) -> None:
    """Write *bed* to *path*."""
    path.write_text(json.dumps(asdict(bed), indent=2) + "\n", encoding="utf-8")


def read(path: Path) -> BedFile:
    """Read the bed file at *path*: OSError if unreadable, ValueError if it is not one."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        starts = tuple(GuestStart(**one) for one in raw.pop("starts"))
        copies = tuple(Copy(**one) for one in raw.pop("copies"))
        return BedFile(**raw, starts=starts, copies=copies)
    except (AttributeError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{path} is not a bed file: {exc!r}") from exc
