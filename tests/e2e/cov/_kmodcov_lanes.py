"""What the otto_kmodcov stability and chaos lanes run, chosen at collection.

Each lane is one module with one parametrized test: the stability lane's by guest and
boot (``kg54-64/boot-1``), the chaos lane's by guest and scenario (``kg54-64/full``).
The declared variables ``OTTO_KMODCOV_LANE_GUESTS``, ``OTTO_KMODCOV_SCENARIOS`` and
``OTTO_KMODCOV_ROUNDS`` choose a subset; unset or empty, everything runs. A value that
names nothing the lane knows, or a choice that leaves no test, is an error at
collection, never a run that passes with nothing in it.
"""

from dataclasses import dataclass

from tests._ambient_env import ambient
from tests._fixtures.kmodcov_routes import SCENARIOS, chaos_guests, stability_guests
from tests.e2e.cov._kmodcov_memory import MIN_ROUNDS

BOOTS = 2
"""How often the stability lane boots each guest in one run."""

DEFAULT_TIMEOUT_S = 7200
TIMEOUTS_S: "dict[str, int]" = {"kg515-64": 5400, "kg617-64": 7200}
"""A guest's own bound on one lane test, where the measured time asks for another."""

DEFAULT_ROUNDS = 300
CEILINGS = {
    "kg2625-32": 150,
    "kg2625-64": 150,
    "kg2632-64": 150,
    "kg313-64": 1000,
    "kg44-64": 300,
    "kg54-64": 300,
    "kg515-32": 300,
    "kg515-64": 300,
    "kg617-64": 300,
}
"""The most rounds one boot of a guest with the lock prover may run.

Every load adds to the prover's tables, and it turns itself off when one is full: at round
306 on 2.6.25, 320 on 2.6.32 and 260 on 3.13 (measured 2026-12-20). 4.4 and 5.4 held 400
rounds. A guest with no lock prover has no ceiling."""


def load_budget(guest: str) -> "int | None":
    """Return how many module loads one chaos boot of *guest* may make; None for no limit.

    A round of the ceiling is three loads, and the lane makes one of its own before the script
    runs. A load the module loader refuses because the module is there, or going, does not
    count: 1241 of them on 3.13 and 4959 on 2.6.25 left the prover on (measured 2026-12-28).
    """
    ceiling = CEILINGS.get(guest)
    return None if ceiling is None else 3 * ceiling - 1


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


@dataclass(frozen=True)
class StabilityCase:
    """One boot of one guest."""

    guest: str
    boot: int
    rounds: int

    @property
    def id(self) -> str:
        return f"{self.guest}/boot-{self.boot}"


@dataclass(frozen=True)
class ChaosCase:
    """One scenario on one guest, in a boot of its own."""

    guest: str
    scenario: str

    @property
    def id(self) -> str:
        return f"{self.guest}/{self.scenario}"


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


def rounds_asked() -> "int | None":
    """Return how many rounds a boot was asked to run; None for each guest's own number."""
    return _number_asked("OTTO_KMODCOV_ROUNDS", "rounds")


def leak_asked() -> "int | None":
    """Return how many bytes each round is to lose on purpose; None for an ordinary run.

    Such a run is there to fail: it shows that the memory check sees a loss of that size.
    """
    return _number_asked("OTTO_KMODCOV_LEAK", "bytes")


def rounds_for(guest: str) -> int:
    """Return how many rounds one boot of *guest* runs: the number asked for, or its own.

    More than a guest's ceiling is refused, never cut down: a run of 300 rounds that
    was asked for 400 would be reported as what was asked.
    """
    asked = rounds_asked()
    ceiling = CEILINGS.get(guest)
    if asked is None:
        return ceiling or DEFAULT_ROUNDS
    if ceiling is not None and asked > ceiling:
        raise ValueError(
            f"OTTO_KMODCOV_ROUNDS asks for {asked} rounds, and {guest}'s lock prover turns "
            f"itself off in a longer boot than {ceiling}"
        )
    return asked


def round_budget_s(guest: str) -> float:
    """How long one round on *guest* may take."""
    return ROUND_BUDGETS_S.get(guest, DEFAULT_ROUND_BUDGET_S)


def timeout_s(guest: str) -> int:
    """How long one lane test on *guest* may take, its build and boot included."""
    return TIMEOUTS_S.get(guest, DEFAULT_TIMEOUT_S)


def stability_cases() -> "list[StabilityCase]":
    """Return the stability lane's cases: every chosen guest, each boot of it back to back."""
    guests = selected(stability_guests(), "OTTO_KMODCOV_LANE_GUESTS")
    rounds = {g: rounds_for(g) for g in guests}
    if leak_asked() is not None and min(rounds.values()) < MIN_ROUNDS:
        raise ValueError(
            f"OTTO_KMODCOV_LEAK needs boots of {MIN_ROUNDS} rounds or more: shorter ones have "
            "no memory check to fail"
        )
    return [StabilityCase(g, boot, rounds[g]) for g in guests for boot in range(1, BOOTS + 1)]


def chaos_cases() -> "list[ChaosCase]":
    """Return the chaos lane's cases: every chosen scenario of every chosen guest, by guest.

    A guest none of the chosen scenarios runs on is an error: it was asked for, and
    leaving it out would look like a pass.
    """
    scenarios = selected(list(SCENARIOS), "OTTO_KMODCOV_SCENARIOS")
    runs_on = {s: chaos_guests(s) for s in scenarios}
    guests = selected(stability_guests(), "OTTO_KMODCOV_LANE_GUESTS")
    cases = [ChaosCase(g, s) for g in guests for s in scenarios if g in runs_on[s]]
    if ambient("OTTO_KMODCOV_LANE_GUESTS", "").strip():
        idle = [g for g in guests if not any(c.guest == g for c in cases)]
        if idle:
            raise ValueError(
                f"OTTO_KMODCOV_LANE_GUESTS names {', '.join(idle)}, which none of the scenarios "
                f"{', '.join(scenarios)} runs on"
            )
    return cases
