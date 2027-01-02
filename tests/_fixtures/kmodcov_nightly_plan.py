"""What each nightly GitHub job runs on the old-kernel guests: the one plan.

A kernel (an entry of the guests' build recipe) has three jobs: its ordinary guest tests, and the
stability and chaos lanes with each compiler of ``kmodcov_routes.ROUTES``. :func:`jobs` lists them
for a night, or for the weekly night, which boots the debug guests twice and judges the memory of
the guests in ``MEMORY_BOOTS``. The job rows, their time limits, what ``make kmodcov-nightly-job``
runs (:func:`main`) and the collection of the tests all come from here.

Collection asks for its job by two variables, ``OTTO_KMODCOV_JOB=<kernel>/<part>`` and
``OTTO_KMODCOV_WEEKLY=1`` (:func:`asked_job`). Three things keep a job to its own tests and to all
of them. A module that has nothing to run in the job is an error when it is collected
(:meth:`Job.guests_of`), never a run with no test. So is a run whose modules are not exactly
those of one of :attr:`Job.legs` (:meth:`Job.leg_of`), or that was told to take some of their tests.
And a test of a job that is skipped fails. ``tests/e2e/cov/conftest.py`` asks for the last two.

The script that writes the job rows runs without the project's environment, so this file and all
it imports need the standard library alone.
"""

import argparse
import math
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from tests._ambient_env import ambient
from tests._fixtures import kmodcov_guests
from tests._fixtures.kmodcov_routes import (
    MEMORY_BOOTS,
    ROUTES,
    SCENARIOS,
    chaos_guests,
    conformance_guests,
    method_guests,
    planted_leak_guests,
    round_trip_guests,
    stability_guests,
)

JOB_VARIABLE = "OTTO_KMODCOV_JOB"
WEEKLY_VARIABLE = "OTTO_KMODCOV_WEEKLY"
CHOSEN_BY_HAND = (
    "OTTO_KMODCOV_GUESTS",
    "OTTO_KMODCOV_GUEST_CELLS",
    "OTTO_KMODCOV_METHOD_GUESTS",
    "OTTO_KMODCOV_LANE_GUESTS",
    "OTTO_KMODCOV_COMPILER",
    "OTTO_KMODCOV_BOOTS",
    "OTTO_KMODCOV_MEMORY_BOOT",
    "OTTO_KMODCOV_ROUNDS",
    "OTTO_KMODCOV_LEAK",
    "OTTO_KMODCOV_SCENARIOS",
)
"""What a run by hand chooses its tests with. A job decides all of it, so it takes none of them."""

ORDINARY = "ordinary"
PARTS = (ORDINARY, *ROUTES)
"""The jobs of one kernel: the ordinary tests, then the lanes with each compiler."""


def _every_chaos_guest() -> "list[str]":
    chosen = {g for s in SCENARIOS for g in chaos_guests(s)}
    return [g for g in stability_guests() if g in chosen]


@dataclass(frozen=True)
class Module:
    """One test module of the plan."""

    path: str
    leg: str
    """The run of pytest it belongs to (:data:`LEGS`)."""
    guests: "Callable[[], list[str]]"
    """Every guest it runs on, over all kernels."""
    needs: str
    """What a kernel must have for it, to say why a job leaves it out."""


MODULES = {
    "conformance": Module(
        "tests/e2e/cov/test_kmodcov_conformance_e2e.py",
        ORDINARY,
        conformance_guests,
        "plain guest",
    ),
    "versions": Module(
        "tests/e2e/cov/test_kmodcov_versions_e2e.py", ORDINARY, conformance_guests, "plain guest"
    ),
    "methods": Module(
        "tests/e2e/cov/test_kmodcov_methods_e2e.py", ORDINARY, method_guests, "kernel-gcov twin"
    ),
    "round-trip": Module(
        "tests/e2e/cov/test_kmodcov_debug_round_trip_e2e.py",
        ORDINARY,
        round_trip_guests,
        "debug guest",
    ),
    "access": Module(
        "tests/e2e/cov/test_kmodcov_guest_access_e2e.py",
        ORDINARY,
        lambda: list(kmodcov_guests.published_guests()),
        "published guest",
    ),
    "stability": Module(
        "tests/e2e/cov/test_kmodcov_stability_e2e.py",
        "stability",
        stability_guests,
        "guest that takes modules",
    ),
    "chaos": Module(
        "tests/e2e/cov/test_kmodcov_chaos_e2e.py",
        "chaos",
        _every_chaos_guest,
        "guest a scenario runs on",
    ),
}
"""The test modules that run on the old-kernel guests."""

NOT_AT_NIGHT = {
    "tests/e2e/cov/test_kmodcov_toolchains_e2e.py": (
        "it loads each compiler's build in the module guests, and needs every compiler of the "
        "developer's machine"
    ),
    "tests/e2e/cov/test_kmodcov_kernel_builds.py": (
        "it compiles for every kernel at once and starts no guest"
    ),
}
"""The modules of ``make kmodcov`` that no job runs, and why. Neither starts an old-kernel guest."""

LEGS = {
    ORDINARY: "kmodcov and not kmodcov_stability and not kmodcov_chaos",
    "stability": "kmodcov and kmodcov_stability",
    "chaos": "kmodcov and kmodcov_chaos",
}
"""The runs of pytest a job is made of, in their order, and the markers each one selects."""

TEST_MINUTES = {
    "kg2616-32": {"ordinary": 4.1, "gcc": 18.8, "clang21": 19.7},
    "kg2616-64": {"ordinary": 3.7, "gcc": 18.4, "clang21": 17.8},
    "kg2625-32": {"ordinary": 4.2, "gcc": 21.3, "clang21": 22.2},
    "kg2625-64": {"ordinary": 3.7, "gcc": 21.0, "clang21": 20.7},
    "kg2632-64": {"ordinary": 3.0, "gcc": 23.8, "clang21": 23.8},
    "kg313-64": {"ordinary": 5.7, "gcc": 20.7, "clang21": 20.0},
    "kg44-64": {"ordinary": 6.2, "gcc": 22.3, "clang21": 23.4},
    "kg54-64": {"ordinary": 6.7, "gcc": 25.1, "clang21": 24.9},
    "kg515-32": {"ordinary": 5.6, "gcc": 22.0, "clang21": 22.2},
    "kg515-64": {"ordinary": 6.6, "gcc": 26.5, "clang21": 27.1},
    "kg617-64": {"ordinary": 6.8, "gcc": 29.0, "clang21": 28.0},
}
"""The minutes of tests of each job, measured on GitHub's machines with KVM on 2027-01-01.

A lanes' job has one stability boot and its control boot on each guest, and every chaos scenario.
2.6.32's Clang figure is GCC's: its own, 18.9, lacks a control boot that stopped early. What the
jobs do since is added from :data:`LONGER_BOOTS_MIN`, :data:`SECOND_BOOT_MIN`,
:data:`MEMORY_BOOT_MIN` and :data:`LEAK_PROOF_MIN`, from the same day's runs."""

STABILITY_SHARE = 0.67
CHAOS_SHARE = 0.49
"""How much of a lanes' job each of the two lanes is planned with.

They are more than the whole together, on purpose: the lanes do not divide a job alike on every
kernel. The chaos lane took from 33 to 49 % of it (with gcc, the same day, in the bed's own
container), and each share is the most that its lane took."""
LONGER_BOOTS_MIN = {"kg617-64-plain": 1.5}
"""What a guest's boot and control boot take more since they run more rounds than were measured."""
SECOND_BOOT_MIN = 5.5
"""A second stability boot on a debug guest: 2 to 5.5 minutes."""
MEMORY_BOOT_MIN = 10
"""A boot of ``MEMORY_BOOTS`` and its control boot: 20 minutes for both compilers together."""
LEAK_PROOF_MIN = 7
"""The proof of the memory check: two boots on a plain guest, of 2 to 3.5 minutes each."""

# The limits below are room for what happens around the tests, not measured times.
OPEN_S = 120
"""What the target does before its first leg: the lease, the first reap, the start of uv."""
CLOSE_S = 60
"""What it does after its last one: the second reap and the return of the lease."""
STOP_S = 180
"""How long a leg told to end has to stop its guest and clear its build trees: the Makefile's
``KMODCOV_STOP``, after which the leg is killed."""
TEARDOWN_S = 120
"""From a test's own limit to its leg's, for the first test of a leg: it fails by itself, keeps
its evidence and stops its guest, and the leg goes on to report it."""
# The limits of the workflow's steps around the one that runs the tests (``guests-lane`` in
# .github/workflows/bed.yml). A step that hangs ends at its own, and the job still saves what it
# has. The set-up took 1 to 3 minutes where it was measured: these are no estimate of it.
CACHE_RESTORE_MIN = 5
"""The kernel's files from the cache, 100 to 260 MB."""
CACHE_SAVE_MIN = 5
"""The same files into the cache, after a night that downloaded them."""
FILES_MIN = 10
"""The download of the kernel's files."""
STAGING_MIN = 10
"""The build trees and the compilers."""
BRING_UP_MIN = 20
"""The bed."""
OTHER_SET_UP_MIN = 5
"""Every step before the tests that has no limit there, all together: the checkout, the tools,
the base images, and the checks of the kernel's files. It is room and no limit: one of them that
hangs is ended by the job's."""
SET_UP_MIN = (
    CACHE_RESTORE_MIN + FILES_MIN + CACHE_SAVE_MIN + STAGING_MIN + BRING_UP_MIN + OTHER_SET_UP_MIN
)
DIAGNOSTICS_MIN = 5
RESULTS_MIN = 5
"""The upload of every job's results."""
EVIDENCE_MIN = 5
"""The upload of a failed job's evidence."""
UPLOAD_MIN = RESULTS_MIN + EVIDENCE_MIN


@dataclass(frozen=True)
class Leg:
    """One run of pytest in a job."""

    name: str
    modules: "tuple[str, ...]"
    """The test modules it names on its command line, so that it runs no other."""
    markers: str
    planned_minutes: float

    @property
    def limit_s(self) -> int:
        """Its limit: twice what is planned."""
        return math.ceil(round(2 * 60 * self.planned_minutes, 3))


@dataclass(frozen=True)
class Job:
    """One kernel's share of a night's tests, as one GitHub job."""

    kernel: str
    part: str
    guests: "tuple[str, ...]"
    weekly: bool

    @property
    def selector(self) -> str:
        """The job as :data:`JOB_VARIABLE` names it."""
        return f"{self.kernel}/{self.part}"

    @property
    def name(self) -> str:
        return f"kmodcov-{self.kernel}-{self.part}" + ("-weekly" if self.weekly else "")

    @property
    def command(self) -> str:
        """The line a runner runs."""
        weekly = " WEEKLY=1" if self.weekly else ""
        return f"make kmodcov-nightly-job KERNEL={self.kernel} PART={self.part}{weekly}"

    @property
    def compiler(self) -> str:
        """The compiler of a lanes' job, by its name in ``ROUTES``."""
        if self.part not in ROUTES:
            raise ValueError(f"{self.selector} has no one compiler: its tests build with each")
        return self.part

    @property
    def _leg_names(self) -> "tuple[str, ...]":
        return tuple(leg for leg in LEGS if (leg == ORDINARY) == (self.part == ORDINARY))

    def _of(self, module: Module) -> "tuple[str, ...]":
        everywhere = module.guests()
        return tuple(g for g in self.guests if g in everywhere)

    @property
    def left_out(self) -> "dict[str, str]":
        """The modules of this part that the kernel has no guest for, each with the reason."""
        return {
            name: f"{self.kernel} has no {module.needs}"
            for name, module in MODULES.items()
            if module.leg in self._leg_names and not self._of(module)
        }

    def guests_of(self, module: str) -> "tuple[str, ...]":
        """Return the guests that *module* (a name of :data:`MODULES`) runs on in this job.

        Raises:
            ValueError: The job does not run the module. So a module collected in a job that
                has nothing for it is an error and not an empty, green run.
        """
        why = self.left_out.get(module)
        if MODULES[module].leg not in self._leg_names:
            why = f"its tests are {', '.join(self._leg_names)}"
        if why is not None:
            raise ValueError(f"{JOB_VARIABLE} {self.selector} does not run {module}: {why}")
        return self._of(MODULES[module])

    def boots_of(self, guest: str) -> int:
        """Return the stability lane's boots of *guest*: two of a debug one in the weekly run."""
        return 2 if self.weekly and guest in round_trip_guests() else 1

    @property
    def memory_boot(self) -> bool:
        """Whether the run has the long boot that judges a guest of ``MEMORY_BOOTS``."""
        return self.weekly and any(g in MEMORY_BOOTS for g in self.guests)

    def _planned_minutes(self, leg: str) -> float:
        """Return the minutes of tests planned for one leg."""
        measured = TEST_MINUTES[self.kernel][self.part]
        if leg == ORDINARY:
            return measured
        if leg == "chaos":
            return measured * CHAOS_SHARE
        return (
            measured * STABILITY_SHARE
            + sum(LONGER_BOOTS_MIN.get(g, 0) for g in self.guests)
            + SECOND_BOOT_MIN * sum(self.boots_of(g) - 1 for g in self.guests)
            + (MEMORY_BOOT_MIN if self.memory_boot else 0)
            + sum(
                LEAK_PROOF_MIN + LONGER_BOOTS_MIN.get(g, 0)
                for g in planted_leak_guests(self.compiler)
                if g in self.guests
            )
        )

    @property
    def legs(self) -> "tuple[Leg, ...]":
        """The runs of pytest that :attr:`command` makes, one after the other."""
        return tuple(
            Leg(
                leg,
                tuple(m.path for m in MODULES.values() if m.leg == leg and self._of(m)),
                LEGS[leg],
                self._planned_minutes(leg),
            )
            for leg in self._leg_names
        )

    def leg_of(self, collected: "Iterable[str]") -> Leg:
        """Return the leg whose modules are exactly the *collected* ones, given by their paths.

        Raises:
            ValueError: No leg has these modules. A run of some of them would pass with the
                others' tests missing, and nothing else would say so.
        """
        found = sorted(set(collected))
        for leg in self.legs:
            if sorted(leg.modules) == found:
                return leg
        legs = "; or ".join(", ".join(sorted(leg.modules)) for leg in self.legs)
        raise ValueError(
            f"{JOB_VARIABLE} {self.selector}: the modules collected are "
            f"{', '.join(found) or 'none'}; a run of this job has exactly {legs}"
        )

    # Each limit holds the one before it and the room for what comes around it.

    @property
    def test_limit_s(self) -> int:
        """The most one test may take, in any leg of the job.

        It comes from the shorter leg, the chaos lane's, and still has to hold the longest test: the
        stability lane's first, with the control boot that it runs before its own. A later one
        that hangs may meet the leg's limit first: pytest is then told to end, which stops the run
        and names no failed test.
        """
        return min(leg.limit_s for leg in self.legs) - TEARDOWN_S

    @property
    def step_minutes(self) -> int:
        """The limit of the step that runs :attr:`command`."""
        legs_s = sum(leg.limit_s + STOP_S for leg in self.legs)
        return math.ceil((OPEN_S + legs_s + CLOSE_S) / 60)

    @property
    def limit_minutes(self) -> int:
        """The limit of the whole job, rounded up to ten minutes: every step's own, added up."""
        around = SET_UP_MIN + DIAGNOSTICS_MIN + UPLOAD_MIN
        return math.ceil((self.step_minutes + around) / 10) * 10


def kernels() -> "list[str]":
    """Return the kernels that have jobs, in the order of the guests' build recipe.

    A new kernel is in the recipe before its guests are built and published. Until then it has no
    job: the table of every lane of the bed is made from this list, so an error here would stop
    the lanes that have nothing to do with these guests.
    """
    published = set(kmodcov_guests.published_guests())
    return [
        kernel
        for kernel, entry in kmodcov_guests.load_guest_recipe()["kernels"].items()
        if published.intersection(kmodcov_guests.guest_ids({"kernels": {kernel: entry}}))
    ]


def job(kernel: str, part: str, *, weekly: bool = False) -> Job:
    """Return one job.

    Raises:
        ValueError: The recipe has no such kernel, none of its guests is published, or *part*
            is none of :data:`PARTS`.
    """
    if not kernel:
        # An empty name asks guests_of_kernel for the guests of every kernel.
        raise ValueError(f"it names no kernel; the kernels are {', '.join(kernels())}")
    try:
        published = kmodcov_guests.guests_of_kernel(kernel)
    except KeyError as exc:
        raise ValueError(exc.args[0]) from None
    if part not in PARTS:
        raise ValueError(f"{part!r} is no part of a kernel's work; they are {', '.join(PARTS)}")
    everywhere = MODULES["access" if part == ORDINARY else "stability"].guests()
    return Job(kernel, part, tuple(g for g in published if g in everywhere), weekly)


def jobs(weekly: bool) -> "tuple[Job, ...]":
    """Return the jobs of a night, or of the weekly one: each kernel's three, in recipe order."""
    return tuple(job(kernel, part, weekly=weekly) for kernel in kernels() for part in PARTS)


def switch(variable: str) -> bool:
    """Return whether *variable* is on: 1, where unset, empty and 0 are off."""
    asked = ambient(variable, "").strip()
    if asked not in ("", "0", "1"):
        raise ValueError(f"{variable} is {asked!r}, neither 1 nor 0")
    return asked == "1"


def asked_job() -> "Job | None":
    """Return the job this process collects for; None where no job is named.

    A name the plan does not have is a ValueError, and so is a job beside a variable of
    :data:`CHOSEN_BY_HAND`: the run would be neither the job nor the choice.
    """
    asked, weekly = ambient(JOB_VARIABLE, "").strip(), switch(WEEKLY_VARIABLE)
    if not asked:
        if weekly:
            raise ValueError(f"{WEEKLY_VARIABLE} is 1, and {JOB_VARIABLE} names no job")
        return None
    by_hand = [v for v in CHOSEN_BY_HAND if ambient(v, "").strip()]
    if by_hand:
        raise ValueError(
            f"{JOB_VARIABLE} is {asked!r}, and the job decides what {', '.join(by_hand)} would: "
            "set one or the other"
        )
    kernel, _, part = asked.partition("/")
    try:
        return job(kernel, part, weekly=weekly)
    except ValueError as exc:
        raise ValueError(f"{JOB_VARIABLE} is {asked!r}: {exc}") from None


def guests_asked(module: str) -> "tuple[str, ...] | None":
    """Return the guests *module* runs on in the job this process collects for; None for no job."""
    asked = asked_job()
    return None if asked is None else asked.guests_of(module)


def main(argv: "Sequence[str] | None" = None) -> int:
    """Print the legs of the job the two variables name, one a line; return the exit status.

    The fields of a line are the leg's name, its limit in seconds, its markers and its modules,
    with a tab between two of them. A job the plan does not have, or none, is refused on stderr.
    """
    parser = argparse.ArgumentParser(description=main.__doc__.splitlines()[0])  # type: ignore[union-attr]
    parser.add_argument("verb", choices=["legs"])
    parser.parse_args(argv)
    why = f"{JOB_VARIABLE} names no job"
    try:
        asked = asked_job()
    except ValueError as exc:
        asked, why = None, str(exc)
    if asked is None:
        sys.stderr.write(f"kmodcov_nightly_plan: {why}\n")
        return 2
    for leg in asked.legs:
        fields = (leg.name, str(leg.limit_s), leg.markers, " ".join(leg.modules))
        sys.stdout.write("\t".join(fields) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
