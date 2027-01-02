"""The one declaration of which ``OTTO_*`` variables survive into the suite.

``tests/conftest.py`` strips every ``OTTO_``-prefixed variable from the
process environment at import time so ambient otto *product* configuration
can never leak into a test run (see its comment for the failure that guard
exists to prevent). A handful of variables are not product configuration at
all, though — they are **harness opt-ins**: knobs a Makefile target, a CI
job, or a developer sets to steer the harness itself. Those have to survive
the strip to reach their reader.

Getting that wrong fails *silently*, which is what makes it worth a module.
A stripped opt-in does not raise; its reader simply sees its own default and
the run continues, green, doing something other than what was asked:

- issue #192 — nightly's ``chaos-docker`` job exports
  ``OTTO_CHAOS_DOCKER=loopback``, the variable was undeclared and therefore
  stripped, ``docker_venue()`` returned its ``"test3"`` default, and the
  job spent four minutes trying to SSH to the bed host ``10.10.200.13`` from
  a GitHub runner. On the dev VM the same bug is invisible: test3 *is*
  reachable there, so the "loopback venue certified 9/9" run had in fact
  certified test3.
- ``OTTO_CHAOS_SEED`` is printed on every chaos run as the documented way to
  reproduce a failure; while stripped, re-running with the pinned seed drew a
  fresh random one instead.
- ``OTTO_CHAOS_BED_HOST`` is the opt-in that points tier-2 chaos at a leased
  bed host; while stripped, it silently kept using the loopback sshd.
- ``make stability-tunnel CYCLES=N`` passes ``OTTO_TUNNEL_SOAK_CYCLES``;
  while stripped, every soak ran at the default depth of 5 regardless.

One product variable is spared on purpose: ``OTTO_INIT_TIMEOUT``, the
readiness deadline a contributor on a slow machine raises for every lab
session (docs/contributing.md, label ``slower-machines``). It steers otto rather than
the harness, but a stripped value is exactly as silent: the lab tests fall
back to 10 s and the failures it exists to stop come back.

So: declare the variable in :data:`AMBIENT_OPT_INS` and read it through
:func:`ambient`, which rejects anything undeclared. Reading an undeclared
``OTTO_*`` variable straight from ``os.environ`` still fails quietly — the
registry cannot prevent that, it can only make the supported path the easy
one and keep the strip and its allowlist from drifting apart.

Pinned by ``tests/unit/test_env_hermeticity.py``.
"""

import os
from typing import overload

# name -> what it drives, and who sets it. Keep the reader's location in the
# note: the next person to touch the strip needs to know what breaks.
AMBIENT_OPT_INS: "dict[str, str]" = {
    "OTTO_DETECT_ASYNCIO_LEAKS": (
        "arms the asyncio leak detector (tests/conftest.py); set by the "
        "stability/repeat Makefile targets"
    ),
    "OTTO_TS_COVERAGE": (
        "arms the browser suites' CDP coverage collection "
        "(tests/_fixtures/_ts_coverage.py); set by `make dashboard`. Stripped, "
        "`make coverage-ts` fails far downstream on empty coverage"
    ),
    "OTTO_BROWSER_SHARD": (
        "relaxes the browser suites' single-worker pin to per-file xdist "
        "groups (tests/e2e/conftest.py, read at collection); set by ci.yml "
        "and nightly.yml's dashboard jobs"
    ),
    "OTTO_CHAOS_DOCKER": (
        "selects the docker chaos venue, `test3` (bed) or `loopback` "
        "(tests/e2e/chaos/_docker.py); set by nightly.yml's chaos-docker job"
    ),
    "OTTO_CHAOS_SEED": (
        "pins the chaos lane's injection offsets for reproduction "
        "(tests/e2e/chaos/_seed.py); set by hand from the seed a failing run "
        "printed"
    ),
    "OTTO_CHAOS_BED_HOST": (
        "opts tier-2 chaos onto a leased bed host instead of the loopback "
        "sshd (tests/integration/chaos/_target.py); set by hand on the lab"
    ),
    "OTTO_RULESET_CHECK": (
        "arms the live-ruleset pin (tests/unit/test_landing_ruleset.py, read at "
        "collection by its skipif); set by `make release-preflight`. Stripped, "
        "the pin skips and the release certifies a ruleset nobody read"
    ),
    "OTTO_CONFORMANCE_BED": (
        "selects the bed venue for the host-contract conformance suite "
        "instead of the default hermetic one (tests/conformance/_venue.py); "
        "set by hand on the dev VM, which is the only place the bed exists "
        "(spec item 4) -- `make conformance` runs the HERMETIC venue and does "
        "not set this"
    ),
    "OTTO_CONFORMANCE_CELLS": (
        "how many cells the conformance suite samples, an integer or `all` "
        "(tests/conformance/_venue.py); set by hand, by `make release-campaign` "
        "(`all`) and by `make conformance-bed` -- nightly deliberately runs at "
        "the default sample size (spec s4), so nothing in CI sets it"
    ),
    "OTTO_BED_FILE": (
        "the bed file of the bed a conformance run uses: which guests have copies, whether the "
        "bed is the run's own and whether its guests share a processor "
        "(tests/_fixtures/bed_facts.py, scripts/bed/bed_file.py); set by `runner_bed run`, "
        "never on the local bed. Stripped, every item uses copy 1 under the local bed's locks "
        "and the run ends green, only late"
    ),
    "OTTO_CONFORMANCE_PART": (
        "which part of the bed conformance selection a run takes, `unix` or "
        "`guests`; unset is the whole selection (tests/conformance/_venue.py, "
        "current_part, read at collection by tests/conformance/conftest.py); set "
        "by `make conformance-bed-unix` and `make conformance-bed-guests`, which "
        "set it themselves so an inherited value cannot narrow them. Stripped, a "
        "part would run the whole selection and judge it as a part"
    ),
    "OTTO_CONFORMANCE_RUN": (
        "the id of one conformance run, which every record carries "
        "(tests/conformance/_observation.py); set by `make conformance-bed` and its "
        "two halves. Stripped, records of two runs in one directory cannot be told apart"
    ),
    "OTTO_CONFORMANCE_OBSERVATIONS": (
        "where the conformance suite writes its records "
        "(tests/conformance/_observation.py); set by `make conformance-bed` and its two "
        "halves. Stripped, the run writes none and the judge has nothing to read"
    ),
    "OTTO_BUSYBOX_CACHE": (
        "redirects the BusyBox artifact cache off ~/.cache/otto/busybox "
        "(tests/_fixtures/busybox.py); set by `make busybox-cache` and by an "
        "air-gapped lab priming the cache by hand. Stripped, every run "
        "silently writes and reads the real cache instead"
    ),
    "OTTO_BUSYBOX_SOURCE": (
        "which host each BusyBox artifact fetch attempt asks, `mirror-first` "
        "(default: the ci-assets-busybox-1 release assets, then busybox.net) or "
        "`upstream` (tests/_fixtures/busybox.py); set ONLY by nightly's "
        "`busybox-upstream-drift` job and the `make busybox-drift` target behind "
        "it, which exist to notice upstream rebuilding an artifact in place and "
        "would read yesterday's bytes off the mirror. It sat on ci.yml's "
        "`busybox` job until efe03bd1 moved drift detection off the push gate. "
        "Stripped, the sweep asks the mirror and verifies nothing about "
        "upstream — though it now refuses to run rather than reporting a "
        "vacuous pass (scripts/check_busybox_upstream_drift.py)"
    ),
    "OTTO_KMODCOV_TOOLCHAINS": (
        "which compilers the otto_kmodcov toolchain matrix rebuilds the "
        "kernel-module fixture with, comma-separated "
        "(tests/e2e/cov/test_kmodcov_toolchains_e2e.py, read at collection); set "
        "by `make kmodcov` from KMODCOV_TOOLCHAINS. Stripped, the matrix collects "
        "one `default` parameter and certifies the system compiler alone while "
        "reporting green for the whole lane"
    ),
    "OTTO_KMODCOV_CROSS_KDIR": (
        "the prepared kernel source tree the x86_64 cross build compiles "
        "against (tests/e2e/cov/test_kmodcov_kernel_builds.py); set by `make "
        "kmodcov` from KMODCOV_CROSS_KDIR. Stripped, the default tree path "
        "/home/vagrant/build/linux-6.8 is used"
    ),
    "OTTO_KMODCOV_KERNELS": (
        "which kernels the otto_kmodcov kernel builds compile the library and "
        "the demo for, comma-separated column ids "
        "(tests/e2e/cov/test_kmodcov_kernel_builds.py, read at collection); set "
        "by `make kmodcov` from KMODCOV_KERNELS. Stripped, the module collects "
        "x86_64-cross alone and certifies one kernel while reporting green for "
        "the whole lane"
    ),
    "OTTO_KMODCOV_KERNELS_DIR": (
        "where scripts/provision_kmodcov_kernels.sh put the kernel set "
        "(tests/e2e/cov/test_kmodcov_kernel_builds.py); set by `make kmodcov` "
        "from KMODCOV_KERNELS_DIR. Stripped, the default "
        "/home/vagrant/build/kmodcov-kernels is used"
    ),
    "OTTO_KMODCOV_GUESTS": (
        "which old-kernel QEMU guests behind test1 the kmodcov guest tests boot, "
        "comma-separated guest ids (tests/e2e/cov/_kmodcov_guests.py, read at "
        "collection). Stripped, every published guest is booted, one at a time"
    ),
    "OTTO_KMODCOV_JOB": (
        "the one GitHub job a run of the kmodcov guest tests is, <kernel>/<part>, where the part "
        "is ordinary or a compiler of tests/_fixtures/kmodcov_routes.py ROUTES "
        "(tests/_fixtures/kmodcov_nightly_plan.py asked_job, read at collection by every module "
        "that runs on these guests; an unknown name is refused, and so is a job beside a variable "
        "that chooses tests by hand, CHOSEN_BY_HAND); set by the job's own command. Stripped or "
        "empty, a job would run every kernel's tests"
    ),
    "OTTO_KMODCOV_WEEKLY": (
        "=1 makes the job of OTTO_KMODCOV_JOB the weekly one: two stability boots on a debug "
        "guest, and the long boot that judges a guest's memory "
        "(tests/_fixtures/kmodcov_nightly_plan.py asked_job; refused without a job); set by the "
        "job's own command. Stripped, empty or 0, the nightly one"
    ),
    "OTTO_KMODCOV_LANE_GUESTS": (
        "which guests the kmodcov stability and chaos lanes run on, comma-separated "
        "guest ids (tests/e2e/cov/_kmodcov_lanes.py, read at collection); set by "
        "`make kmodcov-nightly` from KMODCOV_GUESTS. Its own variable, since the lanes "
        "refuse a kernel-gcov twin that OTTO_KMODCOV_GUESTS may name, and "
        "`make kmodcov` collects them all. Stripped or empty, they run on every guest"
    ),
    "OTTO_KMODCOV_COMPILER": (
        "which compiler builds the modules the kmodcov stability and chaos lanes load, a "
        "name from tests/_fixtures/kmodcov_routes.py ROUTES "
        "(tests/e2e/cov/_kmodcov_lanes.py, read at collection; an unknown name is "
        "refused); set by `make kmodcov-nightly` from KMODCOV_COMPILER. Stripped or "
        "empty, gcc"
    ),
    "OTTO_KMODCOV_BOOTS": (
        "how often the kmodcov stability lane boots each guest, a positive number "
        "(tests/e2e/cov/_kmodcov_lanes.py, read at collection); set by `make "
        "kmodcov-nightly` from KMODCOV_BOOTS. Stripped or empty, twice"
    ),
    "OTTO_KMODCOV_MEMORY_BOOT": (
        "=1 adds the long boot in which the kmodcov stability lane judges the memory of "
        "a guest whose ordinary boots are too short for it "
        "(tests/e2e/cov/_kmodcov_lanes.py MEMORY_BOOTS, read at collection; refused where "
        "no chosen guest has one, and together with OTTO_KMODCOV_ROUNDS); set by "
        "`make kmodcov-nightly` from KMODCOV_MEMORY_BOOT. Stripped, empty or 0, that "
        "guest's memory is not judged"
    ),
    "OTTO_KMODCOV_ROUNDS": (
        "how many rounds one boot of the kmodcov stability lane runs, a positive "
        "number (tests/e2e/cov/_kmodcov_lanes.py, read at collection); set by "
        "`make kmodcov-nightly` from KMODCOV_ROUNDS. Stripped or empty, each "
        "guest runs its own default"
    ),
    "OTTO_KMODCOV_LEAK": (
        "how many bytes each round of the kmodcov stability lane loses on purpose, a "
        "positive number (tests/e2e/cov/_kmodcov_lanes.py, read at collection); set "
        "by `make kmodcov-nightly` from KMODCOV_LEAK, to show that the memory check of a "
        "guest fails. Stripped or empty, nothing is lost on purpose"
    ),
    "OTTO_KMODCOV_SCENARIOS": (
        "which scenarios the kmodcov chaos lane runs, comma-separated names from "
        "tests/_fixtures/kmodcov_routes.py SCENARIOS (tests/e2e/cov/_kmodcov_lanes.py, "
        "read at collection; an unknown name is refused); set by `make "
        "kmodcov-nightly` from KMODCOV_SCENARIOS. Stripped or empty, every scenario "
        "on every guest it applies to"
    ),
    "OTTO_KMODCOV_GUEST_CELLS": (
        "which old-kernel guest cells the kmodcov conformance suite measures, "
        "comma-separated <guest>/<gcc|clang21> (tests/e2e/cov/_kmodcov_cells.py, "
        "read at collection); set by `make kmodcov` from KMODCOV_GUEST_CELLS. "
        "Stripped or empty, each published plain guest's gcc cell and its clang21 "
        "cell where tests/_fixtures/kmodcov_route_support.json records that tree's "
        "route supported, one guest at a time; a debug guest's cell runs only when named"
    ),
    "OTTO_KMODCOV_METHOD_GUESTS": (
        "which published kernel-gcov guests the kmodcov coverage-method comparison "
        "boots, comma-separated guest ids (tests/e2e/cov/_kmodcov_cells.py, "
        "method_guests_from_env, read at collection; any other id is refused). "
        "Stripped, every published kernel-gcov guest, one at a time"
    ),
    "OTTO_KMODCOV_STAGE_TREES": (
        "=1 stages each old-kernel guest's build tree around the kmodcov cells "
        "and methods pairs that build against it (tests/e2e/cov/_kmodcov_cells.py, "
        "kmodcov_tree_stage and TreeStager): an absent tree is provisioned by "
        "scripts/provision_kmodcov_kernels.sh and cleared after; a tree found "
        "prepared is kept. Set by hand. Stripped, nothing is provisioned or "
        "cleared and a missing tree fails its cell"
    ),
    "OTTO_KMODCOV_NO_PULL": (
        "=1 forbids every download and pull in scripts/provision_kmodcov_kernels.sh; "
        "spared so the staged tree provisioning the kmodcov cells run "
        "(tests/e2e/cov/_kmodcov_cells.py) passes it on. Set by hand. Stripped, "
        "a staged provision downloads what it lacks. A CI job of one old kernel sets it "
        "for the whole lane: a file its directory lacks then fails the test that reads it, "
        "named, and is not downloaded in the middle of a run"
    ),
    "OTTO_KMODCOV_GUEST_CACHE": (
        "the directory of verified old-kernel guest files that takes the place of "
        "~/.cache/otto/kmodcov-guests (tests/_fixtures/kmodcov_guests.py, cache_dir); set by "
        "a CI job of one old kernel, which fetched its files once. Stripped, the tests "
        "look in the user's own cache, which is empty there"
    ),
    "OTTO_KMODCOV_METHODS_PHASE": (
        "which phase of the coverage-method comparison's workload "
        "tests/project5/tests/test_kmod_guest.py runs (first, after_reset, final; "
        "phase_steps), passed by tests/e2e/cov/test_kmodcov_methods_e2e.py to each "
        "otto test run. Stripped, the one-run mix the conformance suite and the bed run"
    ),
    "OTTO_INIT_TIMEOUT": (
        "the PRODUCT readiness default of every host family, embedded included "
        "(src/otto/host/session.py, resolve_init_timeout), spared so a "
        "slow machine's lab and e2e runs get it: in-process sessions read it "
        "directly, and tests/e2e/_otto_subprocess.py forwards it to otto "
        "children. Set by hand (docs/contributing.md). Stripped, every lab "
        "session silently waits the 10 s default. Unit tests of the default "
        "remove it (tests/unit/host/conftest.py)"
    ),
    "OTTO_TUNNEL_SOAK_CYCLES": (
        "internal soak depth per tunnel stability test "
        "(tests/e2e/tunnel_stability/_harness.py); set by `make "
        "stability-tunnel CYCLES=N`"
    ),
    "OTTO_HOST_RECORD_REAL_TIME": (
        "=1 runs the host record's generation on the real clock instead of the "
        "virtual one (tests/unit/host_record/_install.py, _real_time); set by hand "
        "for the once-per-landing real-clock comparison of the host record"
    ),
}


def ambient_opt_ins() -> "frozenset[str]":
    """The declared harness opt-ins: every ``OTTO_*`` name the strip spares."""
    return frozenset(AMBIENT_OPT_INS)


@overload
def ambient(name: str, default: str) -> str: ...


@overload
def ambient(name: str, default: None = None) -> "str | None": ...


def ambient(name: str, default: "str | None" = None) -> "str | None":
    """Read a declared harness opt-in from the ambient environment.

    Raises on an undeclared name rather than returning ``None``: an opt-in
    that is read but not declared is stripped before its reader ever runs,
    and every symptom of that is silent (see the module docstring). Failing
    at the read is the only loud moment available.
    """
    if name not in AMBIENT_OPT_INS:
        raise KeyError(
            f"{name} is not a declared ambient harness opt-in, so "
            "tests/conftest.py strips it before this read — it would always "
            f"return {default!r}. Add it to AMBIENT_OPT_INS in "
            "tests/_ambient_env.py with a note on what it drives."
        )
    return os.environ.get(name, default)
