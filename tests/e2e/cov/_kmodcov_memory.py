"""The stability lane's memory check: does the kernel lose memory round after round?

The guest's script reads the free memory after round :data:`FIRST_SAMPLE` and after the
last round, with every module of ours unloaded and nothing of the lane's left in the guest's
memory-backed files. What it lost between the two, less what a control boot loses, is held
against an allowance measured for that image. A control boot does the same work without the
library: it loads modules with no coverage, and its script writes the counter files.
"""

import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from tests.e2e.cov._kmodcov_cells import build_module_in_column

FIRST_SAMPLE = 50
"""Late enough to leave out what the first rounds alone cost, and early enough that most rounds
lie between the two samples. The kernel's own memory has not settled by then: 6.17's plain guest
goes on taking some until about round 1,200 (measured 2027-01-01), which is why a guest may run
more rounds than the others, and why a control boot's loss is taken off."""

MIN_ROUNDS = 100
"""Fewer rounds leave too few between the samples for a leak to stand out."""

IDLE_SRC = Path(__file__).with_name("kmodcov_idle")
IDLE_NAMES = ("kmodcov_idle_a", "kmodcov_idle_b", "kmodcov_idle_c", "kmodcov_idle_lib")
"""The coverage-free module under four names: in the control boot the first two take the
consumers' places and the last one the library's, so that a loss of the library's own load is
not taken off as the kernel's. The third is the one that leaks."""

PLANTED_TEXT = b"otto_lost_block"
"""What a block that ``kmodcov_idle.c`` loses on purpose begins with. No fill of one repeated byte
would do: the kernel marks memory with such bytes itself."""

ALLOWANCE_KB: "dict[str, int]" = {
    "kg2616-64": 256,
    "kg2616-64-plain": 256,
    "kg2616-32": 256,
    "kg2616-32-plain": 256,
    "kg2625-64": 256,
    "kg2625-64-plain": 256,
    "kg2625-32": 256,
    "kg2625-32-plain": 256,
    "kg2632-64": 256,
    "kg2632-64-plain": 256,
    "kg313-64": 256,
    "kg313-64-plain": 256,
    "kg44-64": 324,
    "kg44-64-plain": 256,
    "kg54-64": 256,
    "kg54-64-plain": 256,
    "kg515-64": 256,
    "kg515-64-plain": 256,
    "kg515-32": 256,
    "kg515-32-plain": 256,
    "kg617-64": 256,
    "kg617-64-plain": 256,
}
"""Per guest, the most a boot may lose beyond its control, in KiB.

One and a half times the largest loss of the two boots of a full run, and at least 256.
Where the two were more than 100 apart, six boots were measured (2026-12-30): 2.6.16's
32-bit plain and 64-bit debug guests, 4.4's debug guest and 5.15's 64-bit plain guest. 4.4's
lost between -208 and 216, and its three control boots alone were 192 apart. A loss that
keeps growing with the rounds is a leak to find, not a number to put here."""


@dataclass(frozen=True)
class Sample:
    """What the kernel had to give away after *round*, in KiB."""

    round: int
    free: int
    buffers: int
    cached: int
    kept: int
    """Free pages on the processors' own lists, which ``MemFree`` leaves out."""

    @property
    def available(self) -> int:
        """Free memory and the page cache, which the kernel gives up when asked."""
        return self.free + self.buffers + self.cached + self.kept


_SAMPLE = re.compile(r"^mem (\d+) (\d+) (\d+) (\d+) (\d+)$", re.MULTILINE)


def samples(progress: str) -> "list[Sample]":
    """Return the samples in the script's report, in its order."""
    return [Sample(*map(int, found)) for found in _SAMPLE.findall(progress)]


def growth_kb(progress: str, rounds: int) -> int:
    """Return how much memory the kernel lost between the two samples of a *rounds*-round boot."""
    taken = samples(progress)
    if [s.round for s in taken] != [FIRST_SAMPLE, rounds]:
        raise ValueError(
            f"the boot was sampled after rounds {[s.round for s in taken]}, "
            f"not after {FIRST_SAMPLE} and {rounds}"
        )
    return taken[0].available - taken[1].available


def memory_fault(guest: str, grown: int, control: int) -> "str | None":
    """Return why *guest* lost too much memory, or None.

    *grown* is the boot's own loss and *control* the control boot's, both in KiB.

    Raises:
        ValueError: *guest* has no allowance, so there is no verdict of either kind.
    """
    if guest not in ALLOWANCE_KB:
        raise ValueError(
            f"{guest} has no measured memory allowance; the boot lost {grown - control} KiB"
        )
    lost = grown - control
    if lost <= ALLOWANCE_KB[guest]:
        return None
    return (
        f"the kernel lost {lost} KiB more than in the control boot ({grown} against {control}), "
        f"where {guest} may lose {ALLOWANCE_KB[guest]}"
    )


def planted_loss_reported(report: str, size: int) -> bool:
    """Return whether the kernel's leak *report* names a planted block of exactly *size* bytes."""
    begins = re.compile(rf"hex dump [^\n]*\n\s*{PLANTED_TEXT.hex(' ')} ")
    return any(
        f"(size {size}):" in block and begins.search(block)
        for block in report.split("unreferenced object")
    )


def build_idle_modules(guest: str, scratch: Path) -> "list[Path]":
    """Build the coverage-free module for *guest* under each of its names."""
    out = scratch / "idle"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    source = (IDLE_SRC / "kmodcov_idle.c").read_text()
    for name in IDLE_NAMES:
        (out / f"{name}.c").write_text(source)
    (out / "Kbuild").write_text(f"obj-m := {' '.join(f'{n}.o' for n in IDLE_NAMES)}\n")
    said = build_module_in_column(guest, out)
    built = [out / f"{name}.ko" for name in IDLE_NAMES]
    missing = [ko.name for ko in built if not ko.exists()]
    assert not missing, f"{guest}: no {', '.join(missing)}\n{said}"
    return built
