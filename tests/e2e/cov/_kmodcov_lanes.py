"""What the otto_kmodcov stability and chaos lanes run, chosen at collection.

Each lane is one module. The stability lane's tests are named by guest and boot
(``kg54-64/boot-1``), the chaos lane's by guest and scenario (``kg54-64/full``); a compiler
other than the default stands between the two (``kg54-64/clang21/full``).
The declared variables ``OTTO_KMODCOV_LANE_GUESTS``, ``OTTO_KMODCOV_SCENARIOS`` and
``OTTO_KMODCOV_ROUNDS`` choose a subset; unset or empty, everything runs.
``OTTO_KMODCOV_COMPILER``, ``OTTO_KMODCOV_BOOTS`` and ``OTTO_KMODCOV_MEMORY_BOOT`` say what the
modules are built with and how often a guest is booted. A value that
names nothing the lane knows, or a choice that leaves no test, is an error at
collection, never a run that passes with nothing in it.
"""

from dataclasses import dataclass
from typing import Literal

from tests._ambient_env import ambient
from tests._fixtures.kmodcov_routes import ROUTES, SCENARIOS, chaos_guests, stability_guests
from tests.e2e.cov._kmodcov_memory import MIN_ROUNDS

DEFAULT_COMPILER = "gcc"

DEFAULT_BOOTS = 2
"""How often the stability lane boots each guest in one run that names no number."""

Workload = Literal["ordinary", "leaking", "memory"]
"""What a boot of the stability lane is for: the rounds; the same with a module beside them that
loses memory on purpose; or the memory check of a guest in :data:`MEMORY_BOOTS`."""

DEFAULT_TIMEOUT_S = 3600
TIMEOUTS_S: "dict[str, int]" = {"kg515-64": 5400, "kg617-64": 7200}
"""A guest's own bound on one lane test, where the measured time asks for another."""

DEFAULT_ROUNDS = 300
OWN_ROUNDS = {"kg617-64-plain": 1200}
"""The guests whose memory settles later than after :data:`DEFAULT_ROUNDS`.

6.17 maps its memory in pages of 2 MiB and splits them as the rounds go on, at a pace that
differs from boot to boot. Each split costs 4 KiB. By round 1,200 nearly all are split, and the
cost is almost the same in every boot (measured 2027-01-01)."""


@dataclass(frozen=True)
class Ceiling:
    """The most rounds one boot of a guest may run."""

    rounds: int
    why: str
    """What happens in a longer boot."""


_PROVER = "the lock prover turns itself off in a longer boot"
_THREADS = "every load leaves finished kernel threads, and in a longer boot no process can start"

CEILINGS = {
    "kg2616-64": Ceiling(300, _THREADS),
    "kg2616-64-plain": Ceiling(300, _THREADS),
    "kg2625-32": Ceiling(150, _PROVER),
    "kg2625-64": Ceiling(150, _PROVER),
    "kg2632-64": Ceiling(150, _PROVER),
    "kg313-64": Ceiling(150, _PROVER),
    "kg44-64": Ceiling(300, _PROVER),
    "kg54-64": Ceiling(300, _PROVER),
    "kg515-32": Ceiling(300, _PROVER),
    "kg515-64": Ceiling(300, _PROVER),
    "kg617-64": Ceiling(300, _PROVER),
}
"""The guests that cannot run any number of rounds, for one of two reasons.

Every load adds to the lock prover's tables, and it turns itself off when one is full: at round
306 on 2.6.25 and 320 on 2.6.32 (measured 2026-12-20), and after 199 to 233 on 3.13 (measured
2027-01-01). 4.4 and 5.4 held 400 rounds (measured 2026-12-20).

The 64-bit 2.6.16 kernel keeps 9 finished threads of its own a round, with or without the
library, and starts no process after about 450 rounds. The 32-bit one frees them and ran 600
(measured 2027-01-01)."""


@dataclass(frozen=True)
class MemoryBoot:
    """The boot a guest's memory is judged in, where its ordinary boots are too short for that.

    Its lock prover is off from before the first round, in the control boot too, so the
    guest's ceiling does not hold for it.
    """

    rounds: int
    timeout_s: int
    """As :data:`TIMEOUTS_S`. Under emulation 150 rounds of 3.13's debug guest took 380 s
    (measured 2026-12-31), and the first test also builds and runs the control boot."""


MEMORY_BOOTS = {"kg313-64": MemoryBoot(rounds=700, timeout_s=7200)}
"""The guests whose ordinary boots have no memory verdict.

3.13's debug guest stops at 150 rounds, and there half-empty pages of the leak detector's own
records weigh too much: 4 of 22 boots with gcc were over the limit, and far longer boots showed no
steady leak. The lock prover does not last that long (:data:`CEILINGS`). With it off, 16 boots ran
700 rounds and logged no fault; of 16 that ran 1,000, 8 filled another of its tables (measured
2027-01-01)."""

PLANTED_LEAKS = {"kg617-64-plain": 512, "kg54-64-plain": 4096}
"""The guests the memory check is proved on, and the bytes each round loses there on purpose.

Over the guest's own rounds that is more than its limit even in a boot that loses 256 KiB less
than its control, which is the most that was measured (2027-01-01)."""


def load_budget(guest: str) -> "int | None":
    """Return how many module loads one chaos boot of *guest* may make; None for no limit.

    A round of the ceiling is three loads, and the lane makes one of its own before the script
    runs. A load the module loader refuses because the module is there, or going, does not
    count: 1241 of them on 3.13 and 4959 on 2.6.25 left the prover on (measured 2026-12-28).
    """
    ceiling = CEILINGS.get(guest)
    return None if ceiling is None else 3 * ceiling.rounds - 1


EPOCHS = {
    "writers": 10,
    "two-consumers": 5,
    "unload-races": 20,
    "churn": 10,
    "full": 10,
    "read-only": 10,
    "removed": 5,
    "allocation-failure": 1,
}
"""How often each chaos scenario repeats in its boot. Together the epochs stay under the loads of
:data:`CEILINGS`, at three loads a round. The reloading ones come closest: they reload until a
race was seen, and one that used up its epoch's share first (:func:`load_budget`) fails."""

BYTE_UNSTABLE: "frozenset[str]" = frozenset()
"""Guests whose counter files differ between equal rounds, so that every round is decoded."""

DEFAULT_ROUND_BUDGET_S = 120.0
ROUND_BUDGETS_S: "dict[str, float]" = {}
"""How long one round may take before the guest counts as hung."""


def _name(guest: str, compiler: str, what: str) -> str:
    """Return a boot's name, which also names its directory: two kinds of boot never share one."""
    return "/".join([guest, *([] if compiler == DEFAULT_COMPILER else [compiler]), what])


def _memory_boot(guest: str, workload: Workload) -> "MemoryBoot | None":
    """Return the memory boot that a boot of *workload* on *guest* runs as; None for none.

    A leak planted on purpose is looked for where the guest's memory is judged, so it takes
    that boot's length and setting too.
    """
    return None if workload == "ordinary" else MEMORY_BOOTS.get(guest)


@dataclass(frozen=True)
class ControlKey:
    """What a control boot is good for: only a boot with an equal key is compared with it."""

    guest: str
    compiler: str
    rounds: int
    workload: Workload

    @property
    def id(self) -> str:
        kind = "" if self.workload == "ordinary" else f"{self.workload}-"
        return _name(self.guest, self.compiler, f"{kind}control")

    @property
    def proves_locking(self) -> bool:
        """Whether the kernel's lock prover stays on, where the guest has one."""
        return _memory_boot(self.guest, self.workload) is None


@dataclass(frozen=True)
class StabilityCase:
    """One boot of one guest."""

    guest: str
    boot: int
    rounds: int
    compiler: str
    workload: Workload
    leak: int = 0
    """How many bytes each round loses on purpose, in a ``leaking`` boot."""

    @property
    def id(self) -> str:
        kind = "boot" if self.workload == "ordinary" else self.workload
        return _name(self.guest, self.compiler, f"{kind}-{self.boot}")

    @property
    def control(self) -> ControlKey:
        """The control boot this one is compared with."""
        return ControlKey(self.guest, self.compiler, self.rounds, self.workload)

    @property
    def proves_locking(self) -> bool:
        """Whether the kernel's lock prover stays on: as in the control boot."""
        return self.control.proves_locking

    @property
    def memory_measured(self) -> bool:
        """Whether the boot is long enough for the memory check, and so has a control boot."""
        return self.rounds >= MIN_ROUNDS

    @property
    def memory_judged(self) -> bool:
        """Whether the boot's loss of memory is held against the guest's limit."""
        elsewhere = self.workload == "ordinary" and self.guest in MEMORY_BOOTS
        return self.memory_measured and not elsewhere


@dataclass(frozen=True)
class ChaosCase:
    """One scenario on one guest, in a boot of its own."""

    guest: str
    scenario: str
    compiler: str

    @property
    def id(self) -> str:
        return _name(self.guest, self.compiler, self.scenario)


def selected(names: "list[str]", variable: str) -> "list[str]":
    """Return the *names* that *variable* chooses, in the order of *names*; all when it is empty."""
    asked = [n.strip() for n in ambient(variable, "").split(",") if n.strip()]
    unknown = [n for n in asked if n not in names]
    if unknown:
        raise ValueError(f"{variable} names {', '.join(unknown)}; known are {', '.join(names)}")
    return [n for n in names if n in asked] if asked else list(names)


def _number_asked(variable: str, what: str) -> "int | None":
    """Return *variable* as a positive number of *what*; None when it is unset or empty."""
    text = ambient(variable, "").strip()
    if not text:
        return None
    if not (text.isascii() and text.isdigit()) or int(text) == 0:
        raise ValueError(f"{variable} is {text!r}, not a positive number of {what}")
    return int(text)


def compiler_asked() -> str:
    """Return the compiler the modules are built with, by its name in ``ROUTES``."""
    asked = ambient("OTTO_KMODCOV_COMPILER", "").strip() or DEFAULT_COMPILER
    if asked not in ROUTES:
        raise ValueError(f"OTTO_KMODCOV_COMPILER is {asked!r}; known are {', '.join(ROUTES)}")
    return asked


def boots_asked() -> int:
    """Return how often the stability lane boots each guest."""
    return _number_asked("OTTO_KMODCOV_BOOTS", "boots") or DEFAULT_BOOTS


def memory_boot_asked() -> bool:
    """Return whether the guests of :data:`MEMORY_BOOTS` are booted once more, for their memory."""
    asked = ambient("OTTO_KMODCOV_MEMORY_BOOT", "").strip()
    if asked not in ("", "0", "1"):
        raise ValueError(f"OTTO_KMODCOV_MEMORY_BOOT is {asked!r}, neither 1 nor 0")
    return asked == "1"


def rounds_asked() -> "int | None":
    """Return how many rounds a boot was asked to run; None for each guest's own number."""
    return _number_asked("OTTO_KMODCOV_ROUNDS", "rounds")


def leak_asked() -> "int | None":
    """Return how many bytes each round is to lose on purpose; None for an ordinary run.

    Such a run is there to fail: it shows that the memory check sees a loss of that size.
    """
    return _number_asked("OTTO_KMODCOV_LEAK", "bytes")


def rounds_for(guest: str, workload: Workload = "ordinary") -> int:
    """Return how many rounds one boot of *guest* runs: the number asked for, or its own.

    More than a guest's ceiling is refused, never cut down: a run of 300 rounds that
    was asked for 400 would be reported as what was asked. For the same reason a boot that
    runs as a memory boot takes no number but that one's.
    """
    asked = rounds_asked()
    memory = _memory_boot(guest, workload)
    if memory is not None:
        if asked not in (None, memory.rounds):
            raise ValueError(
                f"OTTO_KMODCOV_ROUNDS asks for {asked} rounds, and the memory of {guest} is "
                f"judged after {memory.rounds} only"
            )
        return memory.rounds
    ceiling = CEILINGS.get(guest)
    if asked is None:
        return ceiling.rounds if ceiling else OWN_ROUNDS.get(guest, DEFAULT_ROUNDS)
    if ceiling is not None and asked > ceiling.rounds:
        raise ValueError(
            f"OTTO_KMODCOV_ROUNDS asks for {asked} rounds, and {guest} runs at most "
            f"{ceiling.rounds}: {ceiling.why}"
        )
    return asked


def round_budget_s(guest: str) -> float:
    """How long one round on *guest* may take."""
    return ROUND_BUDGETS_S.get(guest, DEFAULT_ROUND_BUDGET_S)


def timeout_s(guest: str, workload: Workload = "ordinary") -> int:
    """How long one lane test on *guest* may take, its build and boots included."""
    memory = _memory_boot(guest, workload)
    return TIMEOUTS_S.get(guest, DEFAULT_TIMEOUT_S) if memory is None else memory.timeout_s


def stability_cases() -> "list[StabilityCase]":
    """Return the stability lane's cases: every chosen guest, each boot of it back to back."""
    guests = selected(stability_guests(), "OTTO_KMODCOV_LANE_GUESTS")
    compiler, boots, leak = compiler_asked(), boots_asked(), leak_asked()
    workload: Workload = "ordinary" if leak is None else "leaking"
    if memory_boot_asked() and rounds_asked() is not None:
        raise ValueError(
            "OTTO_KMODCOV_MEMORY_BOOT and OTTO_KMODCOV_ROUNDS cannot be used together: a memory "
            "boot runs its own number of rounds, which is more than the guest's other boots may"
        )
    for_memory = [g for g in guests if g in MEMORY_BOOTS] if memory_boot_asked() else []
    if memory_boot_asked() and not for_memory:
        raise ValueError(
            f"OTTO_KMODCOV_MEMORY_BOOT asks for a memory boot, and none of {', '.join(guests)} "
            f"has one; {', '.join(MEMORY_BOOTS)} has"
        )
    cases = []
    for g in guests:
        cases += [
            StabilityCase(g, boot, rounds_for(g, workload), compiler, workload, leak or 0)
            for boot in range(1, boots + 1)
        ]
        if g in for_memory:
            cases.append(StabilityCase(g, 1, rounds_for(g, "memory"), compiler, "memory"))
    if leak is not None and not all(c.memory_measured for c in cases):
        raise ValueError(
            f"OTTO_KMODCOV_LEAK needs boots of {MIN_ROUNDS} rounds or more: shorter ones have "
            "no memory check to fail"
        )
    return cases


def planted_leak_cases() -> "list[StabilityCase]":
    """Return the boots that prove the memory check: each chosen guest of :data:`PLANTED_LEAKS`.

    The leaks are sized for the guests' own rounds, and the check does not depend on the
    compiler, so a run with another number or another compiler has none. Neither has one that
    loses memory on purpose everywhere.
    """
    guests = selected(stability_guests(), "OTTO_KMODCOV_LANE_GUESTS")
    if compiler_asked() != DEFAULT_COMPILER or rounds_asked() or leak_asked():
        return []
    return [
        StabilityCase(g, 1, rounds_for(g, "leaking"), DEFAULT_COMPILER, "leaking", PLANTED_LEAKS[g])
        for g in guests
        if g in PLANTED_LEAKS
    ]


def chaos_cases() -> "list[ChaosCase]":
    """Return the chaos lane's cases: every chosen scenario of every chosen guest, by guest.

    A guest none of the chosen scenarios runs on is an error: it was asked for, and
    leaving it out would look like a pass.
    """
    scenarios = selected(list(SCENARIOS), "OTTO_KMODCOV_SCENARIOS")
    runs_on = {s: chaos_guests(s) for s in scenarios}
    guests = selected(stability_guests(), "OTTO_KMODCOV_LANE_GUESTS")
    compiler = compiler_asked()
    cases = [ChaosCase(g, s, compiler) for g in guests for s in scenarios if g in runs_on[s]]
    if ambient("OTTO_KMODCOV_LANE_GUESTS", "").strip():
        idle = [g for g in guests if not any(c.guest == g for c in cases)]
        if idle:
            raise ValueError(
                f"OTTO_KMODCOV_LANE_GUESTS names {', '.join(idle)}, which none of the scenarios "
                f"{', '.join(scenarios)} runs on"
            )
    return cases
