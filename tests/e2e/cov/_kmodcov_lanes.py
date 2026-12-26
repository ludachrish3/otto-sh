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

BOOTS = 2
"""How often the stability lane boots each guest in one run."""

DEFAULT_TIMEOUT_S = 3600
TIMEOUTS_S: "dict[str, int]" = {}
"""A guest's own bound on one lane test, where the measured time asks for another."""


@dataclass(frozen=True)
class StabilityCase:
    """One boot of one guest."""

    guest: str
    boot: int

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


def rounds_asked() -> "int | None":
    """Return ``OTTO_KMODCOV_ROUNDS`` as a positive number; None when it is unset or empty."""
    text = ambient("OTTO_KMODCOV_ROUNDS", "").strip()
    if not text:
        return None
    if not (text.isascii() and text.isdigit()) or int(text) == 0:
        raise ValueError(f"OTTO_KMODCOV_ROUNDS is {text!r}, not a positive number of rounds")
    return int(text)


def timeout_s(guest: str) -> int:
    """How long one lane test on *guest* may take, its build and boot included."""
    return TIMEOUTS_S.get(guest, DEFAULT_TIMEOUT_S)


def stability_cases() -> "list[StabilityCase]":
    """Return the stability lane's cases: every chosen guest, each boot of it back to back."""
    guests = selected(stability_guests(), "OTTO_KMODCOV_LANE_GUESTS")
    return [StabilityCase(g, boot) for g in guests for boot in range(1, BOOTS + 1)]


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
