.DEFAULT_GOAL := all

# Not -j safe: several recipes share scratch dirs under reports/ — `dashboard`
# does `rm -rf reports/ts-e2e-cov/raw` while `coverage-ts` reads it, and
# coverage-python/coverage-ts both write reports/junit/ — and parallelism here
# lives INSIDE recipes (pytest -n, npm), not in `make -j`. Force serial so
# `make -j coverage` can't race the rm against the read. Global because GNU
# Make 4.3 has no target-scoped .NOTPARALLEL; harmless, as no target relies
# on -j.
.NOTPARALLEL:

.PHONY: help quick quick-guards gate-scope gate-tip gate-status land lock-check check-vocabulary all ci nox nox-release budget-delta nox-full nox-unit nox-integration nox-unix nox-embedded nox-hostless validate validate-python validate-ts clean-dist dev build coverage coverage-python coverage-unit coverage-integration coverage-unix coverage-embedded coverage-bed coverage-bed-unix coverage-bed-modules coverage-bed-guests coverage-hostless coverage-hostless-fold coverage-ts coverage-ts-unit docs docs-lint docs-prose docs-html docs-inventories docs-media docs-captures docs-captures-check agent-skills doctest doctest-src typecheck typecheck-python typecheck-ts lint lint-python lint-ts lint-arch check check-python check-ts format format-python format-ts schema monitor-fixtures clean changelog release release-preflight release-tag release-campaign stability stability-unit stability-cut-sweep stability-unix stability-tunnel stability-embedded console-release-bed chaos chaos-embedded repeat vm-health lab-reachability qemu-restart console-logout bed-status bed-lease bed-release bed-reap module-guests import-snapshot api-snapshot check-api-snapshot check-api-teaching api-surface-report check-breaking profile unit-outliers browsers dashboard dashboard-all dashboard-soak busybox busybox-preflight busybox-cache busybox-drift conformance conformance-bed conformance-bed-unix conformance-bed-guests shell-transcripts kmodcov kmodcov-nightly kmodcov-matrix release-kmodcov-matrix support-matrix web-install web web-dev test-ts wheel-check wheel-smoke check-api-keywords check-jsonnet-markers

# git-cliff's conventional-commit census decides the bump by default (see
# scripts/release_bump.py); BUMP= only RAISES it, never lowers it. Override
# on the command line:
#   make release BUMP=minor
BUMP ?=

# The range `check-breaking` scans for an unmarked public-API-golden deletion
# (scripts/check_breaking_marks.py). Default is what a branch carries beyond
# main; override to start further back — but the range must END AT HEAD, since
# the check decides whether a removed documented-import path still resolves by
# importing it from the tree that is checked out:
#   make check-breaking RANGE=v0.10.0..HEAD
RANGE ?= origin/main..HEAD

# Release-flow tools (git-cliff, bump-my-version) live in the project venv and
# are invoked DIRECTLY, never via `uv run` — `uv run` would sync and dirty
# uv.lock, which blocks the bump. The catch: when the venv isn't activated,
# .venv/bin isn't on PATH, so git-cliff fails with "git-cliff: not found"
# (bump-my-version happens to survive because `uv tool` also drops it in
# ~/.local/bin, but git-cliff has no such fallback). Prepend the venv's bin dir
# for the `changelog`/`release` recipes so the tools resolve either way. Honor
# an already-active venv ($VIRTUAL_ENV); otherwise fall back to ./.venv.
VENV_BIN := $(if $(VIRTUAL_ENV),$(VIRTUAL_ENV)/bin,$(CURDIR)/.venv/bin)

# Keep an inherited VIRTUAL_ENV out of the recipe environment (#325). When a
# venv from a DIFFERENT checkout is active — the classic case is main's `.venv`
# activated in the shell while `make` runs in a worktree — every `uv run` child
# prints "warning: VIRTUAL_ENV=... does not match the project environment path
# .venv and will be ignored; use --active to target the active environment
# instead". uv is already doing the right thing (it ignores the stale
# VIRTUAL_ENV and uses THIS tree's ./.venv); the warning is pure noise. NOT
# `--active`: that flag would make uv adopt AND re-sync the foreign venv,
# repointing that other checkout's editable install at this tree's src. Hiding
# the var from children makes uv resolve ./.venv silently. `unexport` only
# stops EXPORTING it — the Make-level `$(VIRTUAL_ENV)` above still reads its
# value, so VENV_BIN's honor-the-active-venv fallback for changelog/release is
# unaffected (those tools resolve via the explicit VENV_BIN PATH prepend).
unexport VIRTUAL_ENV

# npm's weekly "New major version of npm available!" notice goes to stderr,
# and the web gates fail on any stderr output (scripts/build_web_no_warnings.sh
# and the scripts that follow its rule), so a registry release would fail them
# on unchanged code. Those scripts switch the notifier off themselves, for a
# direct run; exporting it here covers every npm/npx any recipe runs.
export npm_config_update_notifier := false

# Drop the EMPTY colour-forcing variables from every recipe's environment.
#
# An empty FORCE_COLOR means "colour off" to a human, but to the programs that
# read it the variable is SET. GitHub Actions cannot unset an inherited
# variable, so .github/workflows/ci.yml's top-level env: block neutralises the
# runner's own settings by pairing NO_COLOR: "1" with FORCE_COLOR: "" (and
# CLICOLOR_FORCE / PY_COLORS / CLICOLOR: ""). Node's tty.getColorDepth() tests
# `env.FORCE_COLOR !== undefined`, so the empty string WINS: Node emits colour,
# IGNORES NO_COLOR, and says so on stderr --
#   Warning: The 'NO_COLOR' env is ignored due to the 'FORCE_COLOR' env being set.
# The web gates fail on any stderr output, so that one line killed five CI jobs
# in their web build step (#387, check-ts + docs + dashboard-e2e x3) -- and the
# env block was quietly not doing its job either, which is the worse half. No
# local shell sets FORCE_COLOR at all, so no local gate could ever see it.
#
# Fixing the CAUSE means making "" mean unset before any child starts, which
# `unexport` does (same mechanism as VIRTUAL_ENV above). A NON-empty value is
# someone deliberately asking for colour and is left exactly as it is -- hence
# the per-variable emptiness test rather than a blanket unexport. The three web
# scripts repeat this for their own direct callers (Read the Docs, humans), and
# tests/unit/test_ci_color_env.py pins ci.yml's empties against this list, the
# scripts' lists, and what a recipe's child actually receives.
COLOR_FORCE_VARS := FORCE_COLOR CLICOLOR_FORCE PY_COLORS CLICOLOR
$(foreach _cv,$(COLOR_FORCE_VARS),$(if $(value $(_cv)),,$(eval unexport $(_cv))))

# Coverage target invoked by `validate-python`. Defaults to the full Python
# gate (coverage-python); `ci` overrides this to `coverage-hostless` because
# GitHub Actions doesn't have the Vagrant VMs that integration/hops tests
# require. TS coverage (coverage-ts) is validated separately by validate-ts,
# so this variable is Python-only.
COVERAGE_TARGET ?= coverage-python

# Both floors are CODIFIED MINIMUMS, pinned by tests/unit/test_coverage_floors.py:
# lowering either one has to change that file's constant in the same diff.
# Both judge the COMBINED line+branch total: .coveragerc sets `branch = true`,
# so the console report carries Branch / BrPart columns and every
# --cov-fail-under below compares against lines and branch arcs together
# (the same test pins that setting — dropping it would raise every number
# here while measuring less). Measured 2026-09-11 with branches on, on this
# 3.10 dev VM: full fold 95.80% combined (lines 96.84%, branches 92.24%);
# hostless selection 95.08% combined (lines 96.17%, branches 91.33%). For the
# record, the lines-only history: full fold 96.27-96.31% (2026-08-25, four
# runs); hostless 95.21-95.29% across the five CI Pythons (since 2026-09-11
# only the PRIMARY (3.10) runs the full hostless selection, measured and gated;
# the canary (3.14) runs the unit and e2e tiers minus the `interpreter_agnostic`
# family, uninstrumented, and the interior versions the unit tier only;
# see noxfile.py HOSTLESS_E2E_CANARY_TEST_ARGS and HOSTLESS_MIDDLE_TEST_ARGS),
# 95.18-95.22% on a local 3.14 leg.
# The floors sit just under the measurements on purpose, so a change that
# sheds covered lines or branches argues with the gate rather than ratcheting
# the number down — and .coveragerc sets `precision = 2` so the comparison
# is to the number written here, not to a rounding of it (coverage's default
# precision of 0 would accept 95.60 against a floor of 96).
COVERAGE_THRESHOLD := 96
# CI runs the hostless selection only (integration/hops markers need Vagrant
# VMs that don't exist in GitHub Actions), so its achievable number is lower.
# The floor lives only here. Two recipes read it: `coverage-hostless` (by
# hand, `--cov-fail-under=`) and `coverage-hostless-fold` (CI, `--fail-under=`
# on the fold of the primary's three instrumented nox legs, each of which writes its slice
# at `--cov-fail-under=0`). tests/unit/test_coverage_floors.py pins both.
CI_COVERAGE_THRESHOLD := 94.75

# Worker count for `make coverage`'s main pytest leg (coverage-python) and for
# `coverage-bed`'s parallel leg (#797): one more than the CPU count, where
# pytest's `-n auto` would use exactly the CPU count.
# Much of that leg's e2e and integration time is spent waiting on lab-VM I/O, so
# the extra worker overlaps that wait. Measured on a 4-CPU, 7 GB VM, main-leg
# wall time over two runs per count: 4 workers 806 s (792/819), 5 workers 763 s
# (777/749), 6 workers 745 s (749/742) -- but +2 left under 1 GB of RAM free,
# too thin, so +1. Override with `make coverage COVERAGE_WORKERS=N` (a
# command-line variable: the run is then not stamped — see `coverage`).
# CPU count: nproc, else getconf, else 1.
COVERAGE_WORKERS ?= $(shell n=$$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null || echo 1); echo $$((n + 1)))

# Iteration count for `make repeat`. Override on the command line:
#   make repeat COUNT=50
COUNT ?= 10

# Iteration count for the `nox-*` targets. The shared COUNT default (10) is
# wrong for nox, so honor COUNT only when set explicitly on the command line;
# otherwise run the matrix once.
#   make nox-unit COUNT=5
NOX_COUNT := $(if $(filter command line,$(origin COUNT)),$(COUNT),1)

# Iteration count for `make stability-embedded`. Default is 1 (a single pass)
# so a standalone embedded run doesn't hammer the Zephyr board. When driven
# from `make stability` the parent explicitly passes COUNT=10 (or whatever the
# user set on the command line), so this resolves to the right value then.
STABILITY_EMBEDDED_COUNT := $(if $(filter command line,$(origin COUNT)),$(COUNT),1)

# Iteration count for `make stability-unit`. Default is 50 (soak run); honor
# COUNT only when explicitly passed on the command line so that the global
# COUNT ?= 10 default never silently overrides the documented 50-iteration
# contract.
STABILITY_UNIT_COUNT := $(if $(filter command line,$(origin COUNT)),$(COUNT),50)

# Iteration count for the Unix-VM leg `make stability-unix`. Default is 10;
# honor COUNT only when explicitly passed on the command line.
STABILITY_UNIX_COUNT := $(if $(filter command line,$(origin COUNT)),$(COUNT),10)

# Iteration count for `make stability-tunnel`. Default is 1 (the tests loop
# internally via OTTO_TUNNEL_SOAK_CYCLES); honor COUNT only when explicitly
# passed on the command line.
STABILITY_TUNNEL_COUNT := $(if $(filter command line,$(origin COUNT)),$(COUNT),1)

# Internal soak depth for `make stability-tunnel` (cycles per test). Default 5;
# override with CYCLES=N (a smoke run: CYCLES=2).
STABILITY_TUNNEL_CYCLES := $(if $(filter command line,$(origin CYCLES)),$(CYCLES),5)

# Two axes of test selection (see docs/contributing.md → Regression-test
# categories). Keep these in sync with noxfile.py.
#   Level (directory, cumulative) — selected by PATH, in the coverage-*/nox-*
#   targets below:
#     unit        — tests/unit
#     integration — tests/unit + tests/integration
#     (bare)      — all three tiers (tests/unit + tests/integration + tests/e2e)
#   Resource (marker, orthogonal) — selected by MARKER:
#     unix     — real telnet/SSH against the Linux Vagrant VMs (incl. multi-hop)
#     embedded — Zephyr/QEMU under the zephyr VM
#     hostless — needs no testbed at all (what CI gates on): tests/unit + the
#                no-VM e2e tests. Mirrors noxfile.py HOSTLESS_CLAUSES (the
#                tests_hostless_unit, tests_hostless_e2e and
#                tests_hostless_guards sessions).
# Both resource legs share a marker (`integration`/`embedded`) with the
# tier-3 chaos lane (tests/e2e/chaos/ is stamped `chaos` + `stability` + one
# of these two), and both are bare POSITIVE selectors — no catch-all's
# `not stability` protects them. Without `not stability and not chaos` here,
# `make coverage-unix` / `coverage-embedded` (and their nox twins) co-select
# chaos scenarios that soft-reboot the leased host and blackhole SSH
# mid-suite. `not stability` alone was the pre-existing gap (already true of
# the plain stability soak); `not chaos` closes the same hole for the newer
# chaos lane in the same change. See
# tests/unit/test_tier_marker_invariants.py's G7.
M_UNIX := integration and not embedded and not stability and not chaos and not kmodcov and not release_proof
M_EMBEDDED := embedded and not stability and not chaos and not kmodcov and not release_proof
M_HOSTLESS := not integration and not embedded and not stability and not browser and not busybox and not conformance and not kmodcov and not release_proof and not host_record_generation
# The coverage-python selection. One variable, because the census
# (tests/unit/test_lane_invariants.py) names the selection `make coverage` gates:
# two spellings would let it describe a selection the legs did not run. The serial twin is `serial_timing and
# $(M_COVERAGE)`; the parallel leg appends `and not serial_timing`.
M_COVERAGE := not stability and not browser and not busybox and not conformance and not kmodcov and not release_proof and not host_record_generation
# The bed half of that selection (#797): tests/integration, whose conftest
# marks every item, plus the e2e tests that declare integration or embedded.
# Built on M_COVERAGE so the two cannot drift apart; M_HOSTLESS is the other
# half by its own spelling and tests/unit/test_lane_invariants.py pins the
# partition.
M_COVERAGE_BED := (integration or embedded) and $(M_COVERAGE)
# Its three parts (#1769), by the hosts they need. The unix part reaches only test1,
# test2 and test3 and loads no kernel module, so a bed with only those hosts serves it.
# The modules part is every item marked `bed_modules`, which loads a module on a host. The
# guests part is every item that reaches a guest outside the unix lab (`embedded`: the
# Zephyr boards; `bed_guests`: the BusyBox guests, test4, ubu2404), which a view holding
# the unix, busybox, embedded and chaos labs serves. Each is a complement of the other
# two within M_COVERAGE_BED, so together they select it exactly, once
# (tests/unit/test_lane_invariants.py pins the spelling and a real
# collection); tests/_fixtures/bed_parts.py fails a misplaced item at collection.
M_COVERAGE_BED_UNIX := $(M_COVERAGE_BED) and not embedded and not bed_guests and not bed_modules
M_COVERAGE_BED_MODULES := bed_modules and $(M_COVERAGE_BED)
M_COVERAGE_BED_GUESTS := (bed_guests or embedded) and $(M_COVERAGE_BED)

# The scoped per-commit lane (#566). Tier exclusions only: the legs spell
# `serial_timing` like every other lane (parallel leg excludes it, the -n0
# twin re-appends it — makefile_serial_lane_gaps pins the pair), the
# `interpreter_agnostic` family runs in `quick-guards` instead, once, and
# `browser` (Playwright) tests are their own pytest process under
# `make dashboard`, never co-selected with the rest.
M_QUICK := not stability and not busybox and not conformance and not kmodcov and not release_proof and not host_record_generation and not browser and not interpreter_agnostic
# `not busybox` rides every CATCH-ALL selector below (and this one), for a
# reason unrelated to the bed: that tier downloads real artifacts from
# busybox.net and RAISES rather than skipping when it can't (deliberate — see
# tests/_fixtures/busybox.py), so left selected it makes an upstream outage a
# red on otto's own gates and pays a ~5 MB fetch per cold cache. `make
# busybox` is its opt-in lane.
#
# Positive selectors above need no exclusion TODAY, and that is a fact about
# where the tier is filed, not a property of the marker. It holds only while
# every busybox-marked test lives outside a tree whose conftest auto-stamps
# another marker. It has already been false once: Tier 1 was first written to
# tests/integration/busybox/, was auto-stamped `integration`, and M_UNIX —
# which no catch-all's exclusion protects — selected all fifteen of its tests
# and pulled a busybox.net fetch into the bed lane. The fix was to MOVE the
# tier (tests/busybox/), which nothing in these expressions records, so do not
# re-derive the claim from this comment: G8d re-derives it on every run from
# what each lane can actually select, and G8e pins that the tier is reachable
# by the path-less invocation `make busybox` uses. Pinned by
# tests/unit/test_tier_marker_invariants.py's G8/G8b/G8d/G8e.

# `not conformance` rides the same catch-alls, for the same SHAPE of reason and
# a different resource. The host-contract conformance suite
# (tests/conformance/) stands up a throwaway non-root sshd on 127.0.0.1 and
# runs the five pinned BusyBox artifacts as local subprocesses, one cell at a
# time. None of that belongs in `make coverage`, and none of it is deselected
# by the clauses above: a conformance test carries no integration/embedded/
# stability/browser/busybox marker, so it satisfies every `not X` in
# M_HOSTLESS and every catch-all below, and would be SELECTED by the ordinary
# gates. That became live the moment `tests/conformance` joined `testpaths`,
# which it had to: `make conformance` is `pytest -m conformance` with no path,
# and a tree outside `testpaths` is never collected at all (the same trap G8e
# records for the BusyBox tier, and the reason a lane that selects nothing
# exits 5 and aborts make).
#
# Positive selectors need no exclusion TODAY for the same contingent reason
# G8d re-derives for busybox: nothing under tests/conformance/ is stamped by
# another tree's conftest. Do not re-derive that claim from this comment.

# `not kmodcov` rides every selector here, catch-all AND positive: the otto_kmodcov
# toolchain tier (tests/e2e/cov/test_kmodcov_*) carries a resource marker of its
# own — `integration` for the bed matrix, `hostless` for the cross build — so
# M_UNIX would reach the matrix and M_HOSTLESS the cross build without it.
# Both need what only the dev VM has (six gccs and clang, the bed, a kernel
# source tree) and FAIL where it is absent, because a release must be able to
# trust a green. `make kmodcov` is the opt-in lane; `make release` runs it.
# Pinned by tests/unit/test_tier_marker_invariants.py's G12 family.
#
# `not release_proof` rides beside it, everywhere: a `release_proof` module is a bed
# proof that only its own lease-taking target runs, and `make release-campaign`
# invokes that target. One today: `make console-release-bed` (#386), whose about 16
# minutes must never ride coverage-bed or a tip. Pinned by
# tests/unit/test_tier_marker_invariants.py (the release_proof guards).

# `browser` (Playwright) tests always run as their own pytest process — sync
# Playwright keeps an event loop running in the worker main thread for the
# whole session, which breaks pytest-asyncio tests that share the process
# (see tests/e2e/monitor/dashboard's `browser` marker). `make dashboard` is
# that dedicated process; every multi-tier selection below that would
# otherwise co-select browser + async tests in one pytest invocation
# (`coverage`, `repeat`) excludes `browser` and, for `coverage`, chains
# `make dashboard` separately so the gate still runs those tests overall.

# Hard ceiling on the pytest invocation so a hung test (e.g. an integration
# test waiting on an unreachable VM) can't stall the pipeline indefinitely.
# It is a RUNAWAY GUARD, not a discriminator: nothing passes or fails because
# of where it sits, so it belongs far above the leg's runtime, never near it.
# It sat at 360s over a coverage-python leg measured at 273-296s on a quiet
# box — inside the leg's own spread — and on 2026-08-25 a second session's
# suite on the same VM halved the leg's speed and `timeout` killed it at 65%:
# exit 124, zero FAILED lines, a red build with no defect behind it. 900s was
# then 3x the quiet-box leg. The leg has since grown to 800-900s on the dev VM,
# and a second session's load pushed it past 900s on 2026-10-02 and 2026-10-12:
# killed with zero FAILED lines again (#566). 2400s is about 2.7x the leg, still
# catches a genuine hang inside forty minutes, and is floored at 1800s by
# tests/unit/test_declared_harness_bounds.py. That leg has since outgrown
# this cap too and now has its own, COVERAGE_TIMEOUT (below).
# The same test pins that every CI job invoking a wrapped lane sets its
# `timeout-minutes` above this cap plus its setup: a job limit at or under
# the wrap cancels the job before `timeout` can report exit 124, which is the
# attribution the wrap exists for.
# Two things dominate wall time: Docker integration tests are pinned to one
# xdist worker (xdist_group) because they share project1's staging trees in the
# parent's private staging root and can't safely parallelize compose_up's `rm -rf`
# of the staging dir; and the embedded Zephyr tests are serialized per-device (one telnet
# client per console — see tests/integration/host/conftest.py). The heavy
# stability/soak tests are excluded from `coverage` (the `stability` marker)
# and run only via `make stability` / `stability-embedded`.
# --kill-after escalates SIGTERM → SIGKILL if xdist workers don't drain.
# A slower machine raises the cap from the environment
# (`LANE_TIMEOUT=7200s make <lane>`, hence `?=`), which a stamped lane still
# stamps; on the make command line it marks the run overridden. It is
# not called PYTEST_TIMEOUT: make exports command-line variables to recipes,
# and pytest-timeout reads PYTEST_TIMEOUT as its per-test timeout, a plain
# number, so `PYTEST_TIMEOUT=7200s` aborted every leg at startup (#734).
LANE_TIMEOUT ?= 2400s
$(if $(strip $(LANE_TIMEOUT)),,$(error LANE_TIMEOUT is empty: unset it, or give a duration such as 7200s))
# The wrap's flags, the same for every lane cap (this one and the per-lane
# caps below); only the duration differs.
TIMEOUT_FLAGS := --foreground --kill-after=10s
TIMEOUT_CMD := timeout $(TIMEOUT_FLAGS) $(LANE_TIMEOUT)
# coverage-python's main leg outgrew LANE_TIMEOUT: at COVERAGE_WORKERS=3 (the
# release run on the dev VM) it took 2348s on 2026-12-08, and the run before it
# was killed at 2400s while writing its data after every test had passed --
# exit 124 with no defect behind it. So the coverage-python legs have their own
# cap, about 1.5x that leg; the floor is in
# tests/unit/test_declared_harness_bounds.py. No CI job runs coverage-python,
# so the CI jobs' limits stay pinned to LANE_TIMEOUT.
# A LANE_TIMEOUT set from the environment or the command line (a slower
# machine's profile exports one) is taken here too: COVERAGE_TIMEOUT then
# defaults to LANE_TIMEOUT's value, so an export written before this cap
# existed keeps covering coverage-python. That value may be under the 3600s
# default; set COVERAGE_TIMEOUT itself to decide this cap separately.
COVERAGE_TIMEOUT_DEFAULT := 3600s
COVERAGE_TIMEOUT ?= $(if $(filter file,$(origin LANE_TIMEOUT)),$(COVERAGE_TIMEOUT_DEFAULT),$(LANE_TIMEOUT))
$(if $(strip $(COVERAGE_TIMEOUT)),,$(error COVERAGE_TIMEOUT is empty: unset it, or give a duration such as 7200s))
COVERAGE_TIMEOUT_CMD := timeout $(TIMEOUT_FLAGS) $(COVERAGE_TIMEOUT)

# ═══ The bed lease ═══════════════════════════════════════════════════════════
# The lab bed is single-tenant: every target that touches it takes the cell's
# lease first and releases it last (docs/contributing.md, "The bed lease";
# scripts/bed_lease.py). A held lease fails the lane fast naming the holder;
# BED_LEASE_WAIT=<s> waits instead. The lease is per run — the make running the
# lane ($$PPID in a recipe) and every process group it starts — so a nested
# `$(MAKE)` re-enters and the outer make's release frees it, and a run killed
# mid-lane keeps the bed until its workers are gone. LAB_FILE names the cell:
# its directory is the cell, its `labs` table the labs whose resources the
# lease renders in otto's reservation format for `otto reservation check`. It is
# a Jsonnet entry that otto renders (scripts/_lab_document.py), never raw JSON.
# BED_LABS=a,b names the labs the run's bed has (its view, decided by
# scripts/_lab_document.py's resolve_labs): the lease reserves only those, the
# reap and the health probes read only their hosts. Empty, the whole bed. It
# reaches a nested `$(MAKE)` as a command-line variable or from the environment.
LAB_FILE := tests/_fixtures/lab_data/tech1/lab.jsonnet
BED_LABS ?=
# One shell word, single-quoted (a quote inside becomes '\''): a value with spaces, a
# leading dash or a quote is the script's to refuse, never more arguments or a command.
shell_word = '$(subst ','\'',$(1))'
LAB_FILE_ARG := $(call shell_word,$(LAB_FILE))
BED_LABS_ARG = $(if $(BED_LABS),--labs=$(call shell_word,$(BED_LABS)))
BED_LEASE := uv run python scripts/bed_lease.py --lab $(LAB_FILE_ARG) $(BED_LABS_ARG)
# A suite lane needs the whole bed (hosts outside any view: today's lanes go through test4; or
# work not yet split out to run on a narrower bed): `--whole-bed`
# refuses a named view, exported or on the command line, before any lease is taken, and says
# which commands accept one. The four that read or reap hosts take `bed_acquire_view`. A suite
# that touches only some labs' hosts (`coverage-bed-unix`: the unix lab; the guests parts,
# the stability soaks and the chaos and console-release lanes: several) takes
# `bed_acquire_lab`, which names those labs (a space-separated list, expanded to one
# `--needs-lab` each: a comma would end the macro's argument): a view without any one of
# them is refused before any lease. The lists are spelled once, here.
# `override`: a command-line or environment value (`make -e` too) cannot narrow a list, and an
# empty list is an error, so no lane can take a lease that asks for fewer labs than it uses.
override GUESTS_LABS := unix busybox embedded chaos
override STABILITY_UNIX_LABS := unix busybox
override STABILITY_EMBEDDED_LABS := embedded
override CHAOS_LABS := unix busybox chaos
override CHAOS_EMBEDDED_LABS := embedded
override CONSOLE_RELEASE_LABS := embedded
# The lab the module suites run in. It is the one definition's (tests/_fixtures/module_hosts.py):
# `modules`, the lab of the two module guests, on the local bed as on a runner.
# The lane takes it as its `--needs-lab`, so a view that holds the lab the run will use is served
# (none, which is the whole bed, always) and any other is refused before the lease. It is a
# recursive variable on purpose: it is read where a recipe uses it, never when make reads this file.
override MODULES_LAB = $(shell uv run python -m tests._fixtures.module_hosts lab)
# The labs the docs captures reach: the getting-started hosts, the quickstarts' hosts and the hosts
# that load the kernel quickstart's module.
override CAPTURES_LABS = $(sort unix busybox embedded $(MODULES_LAB))
bed_acquire = @$(BED_LEASE) acquire --whole-bed --pid $$PPID --purpose "$(1)"
bed_acquire_view = @$(BED_LEASE) acquire --pid $$PPID --purpose "$(1)"
bed_acquire_lab = @$(BED_LEASE) acquire $(if $(strip $(2)),$(foreach lab,$(2),--needs-lab $(lab)),$(error bed_acquire_lab: $(1) names no lab)) --pid $$PPID --purpose "$(1)"
bed_release = @$(BED_LEASE) release --pid $$PPID $(1)
# The bed reap (docs/contributing.md, "The bed reap"; scripts/bed_reap.py): every
# lane reaps what an earlier run left right after its acquire, and again at a
# green exit before its release; a red lane is reaped by the next start.
# `make bed-reap` is the hand run after a killed or interrupted run.
# BED_REAP names no view: its other user, `bed_fail`'s --guests-only, reads the
# held view from the lease record, so a failing lane never restates it.
BED_REAP := uv run python scripts/bed_reap.py --lab $(LAB_FILE_ARG)
# A FAILED REAP CARRIES NO `bed_fail`: the bed's state is unknown, so the lease is
# KEPT (scripts/gate_tip.py says the same); releasing would hand a dirty bed to the
# next acquirer. The reap also notes its failure on the lease record, and the
# release keeps a lease so noted: a reap that fails inside a nested `$(MAKE)`
# lane reaches the outer lane as a failed step, whose `bed_fail` then keeps it
# too. A bare `exit` in a guarded step would end the shell before `bed_fail`
# runs; pass a status on with `( exit $$rc )`. One failed reap does free the bed,
# by itself: exit 3, a clean bed on which a guest was restarted during the run.
# It takes trailing arguments (`$(call bed_reap) --full`).
bed_reap = @$(BED_REAP) $(BED_LABS_ARG) --pid $$PPID
# THE RELEASE ON FAILURE. `make` stops a recipe at its first failing line, so a
# step between the acquire and the release that fails would end the recipe with
# the lease still held by its own dead `make` (#1011). Every step in a lane's
# recipe that can fail ends in `$(call bed_fail)`: the step's own status is
# captured, the guest units systemd restarted during the run are named (the
# reap's `--guests-only`: a guest that crashed under the lane is restarted and
# looks healthy afterwards, so the red lane says so itself; it prints nothing
# when none did and never changes the status: a GREEN lane with such a guest
# is failed by its closing reap), the lease released (the drain
# and the kept-while-workers-run rule are the release's own) and the recipe
# exits with that status. A nested `$(MAKE)` lane's release is not its holder's,
# so it keeps the outer hold. $(1) is the classifier a conditional lease
# (`make quick`) passes on.
bed_fail = || { rc=$$?; $(BED_REAP) --pid $$PPID --guests-only $(1); $(BED_LEASE) release --pid $$PPID $(1); exit $$rc; }
# The module guests (`ubumod1`, `ubumod2`) start on demand, in the run that holds the lease, after
# its first reap and before the first leg that loads a kernel module (scripts/bed/module_guests.py:
# a start of a run without the lease is refused). Every such lane carries the line, ending in
# `$(call bed_fail)`; tests/unit/test_lane_invariants.py finds a lane that loads a module and has
# none, and one that has it and loads none. `make quick` adds `--if-selected` and its classifier:
# only a run that holds a module test starts them.
module_guests = @uv run python -m scripts.bed.module_guests start --lab $(LAB_FILE_ARG) $(BED_LABS_ARG) --pid $$PPID

# Arms the asyncio transport-leak detector (tests/conftest.py +
# tests/_fixtures/_transport_leaks.py). One token so "which lanes are armed"
# is a single grep, and so a lane can never be armed by accident of copy-paste
# while reading as if it were not. Costs nothing when nothing leaked: the scan
# walks only live tracked transports and never calls into gc.
#
# It reports a leak by attributing it to the test that CREATED the transport,
# then forcing the ResourceWarning out at that boundary so pytest's unraisable
# plugin errors the leaking test rather than an innocent later one.
#
# STATED BLIND SPOT, measured 2026-08-09: it only sees transports still tracked
# at the test boundary, and the registry holds them weakly. A transport that
# becomes unreachable when its loop is dropped is collected BEFORE the scan, so
# it vanishes from the registry and is reported by nobody — while its
# ResourceWarning still fires at some later gc point, which is the very flake
# this is meant to attribute. Verified twice: the LocalHost exec-timeout leak
# (fixed in dab13a7b) and a synthetic leak both went unreported here. So a
# clean run under this flag is NOT proof that nothing leaked.
#
# NOTHING here covers that gap, and an earlier version of this comment claimed
# the FD-watermark bracket (tests/_fixtures/fd_watermark.py) did. It does not:
# measured 2026-08-09 by mutating dab13a7b's fix back out behind a probe test
# that asserts nothing, the bracket stayed GREEN and only the unraisable plugin
# went red. A leaked transport is COLLECTABLE, and every bracket path collects
# before its verdict — deliberately, so collector timing cannot manufacture a
# red build — which closes the pipe before the descriptors are counted.
# Tightening the tolerance does not help; zero fails the same way.
#
# So the two boundary instruments cover DIFFERENT halves and neither covers
# this one. The registry attributes leaks whose transports stay REFERENCED; the
# FD bracket catches descriptors held by something still ALIVE at teardown, and
# now runs over all of tests/unit/host at tolerance 0 for no measurable cost
# (it collects only once a raw count already looks wrong). What actually pins
# the collectable class is a test that counts descriptors IN-TEST with the loop
# still open and no collect in between —
# test_timed_out_exec_does_not_leak_its_pipe_fds — plus the ast-grep rule that
# bans the API whose Process wrapper makes the leak unfixable. A per-transport
# finalizer would close the hole here too; not attempted.
LEAK_DETECT := OTTO_DETECT_ASYNCIO_LEAKS=1

# JUnit XML output. Every test target writes into its own subdirectory of
# reports/junit/ named after the target, so runs never clobber each other and
# `make clean` (rm -rf reports) removes them all. pytest creates the parent
# directory for --junitxml, so no mkdir is needed. The nox-* targets encode the
# same layout in noxfile.py (_junitxml). Usage: $(call junitxml,coverage-unit)
JUNIT_DIR := reports/junit
junitxml = --junitxml=$(JUNIT_DIR)/$(1)/$(1).xml

# The verify lanes' tail (conformance-bed, kmodcov): fold the run's observations
# into a CANDIDATE copy of the committed matrix and judge it, never touching
# schemas/. $(1) matrix path, $(2) collate module, $(3) candidate path. The
# fold is the collate script's `--matrix PATH --write`; the downgrade rule is
# scripts/check_matrix_downgrades.py, and $(4) its further arguments: the support
# matrix is compared with the file at the merge base (`--against origin/main`), since a
# landing that splits a row writes the new rows into the file itself.
# Usage: $(call verify_matrix,M,mod,C[,ARGS])
verify_matrix = mkdir -p $(dir $(3)) && cp $(1) $(3) && uv run python -m $(2) --matrix $(3) --write && uv run python scripts/check_matrix_downgrades.py --baseline $(1) --candidate $(3) $(4)

# min(4, nproc): a targeted run is short; more workers only add startup cost.
# `:=` probes nproc once, at parse (a recursive `?=` reran it at every reference); a
# command-line QUICK_WORKERS wins, one in the environment does not.
QUICK_WORKERS := $(if $(filter command line,$(origin QUICK_WORKERS)),$(QUICK_WORKERS),$(shell n=$$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null || echo 1); [ "$$n" -gt 4 ] && echo 4 || echo "$$n"))
# `quick`'s legs run in separate shells; this file carries "which legs
# selected nothing" between them. Under JUNIT_DIR so a JUNIT_DIR=… run keeps
# its state beside its reports.
QUICK_EMPTY := $(JUNIT_DIR)/quick/empty-legs
# `make quick` leases only for a bed path: the lease script classifies PATHS (one classifier, passed to the acquire, the reap, the failure release and the release).
QUICK_BED = --unless-all-under tests/unit -- $(PATHS)
# ═══ Recipe output convention ═══════════════════════════════════════════════
#
# Every recipe line is @-silenced, and each unit of work is announced by one
# $(SAY) banner. What reaches the terminal is therefore the banner plus the
# tool's OWN output — never make's echo of the shell plumbing behind it. The
# rules, so new targets stay in step:
#
#   1. @-silence every recipe line. No exceptions: an echoed `rm -rf`, `cp`, or
#      backslash-continued pytest invocation is noise the banner already covers.
#   2. Announce each distinct unit of work with exactly one $(SAY). A target
#      that runs two different tools (lint-ts = biome + knip) gets two; a target
#      that runs one tool in several invocations (lint-python = ruff check +
#      ruff format) gets one.
#   3. Say what is about to happen and any detail that varies at runtime
#      (browser set, worker count, iteration count, gate threshold) — those are
#      exactly what the suppressed command line would otherwise have shown.
#   4. Two kinds of line are NOT banners and stay plain: results/verdicts
#      (`wheel-check: OK — ...`) and the end-of-release instructions. A banner
#      is an action, and blurring that makes both harder to scan.
#   5. Pure-delegation recipes (a lone `$(MAKE) foo`) get no banner — the child
#      announces itself, and a second banner would just double every line.
#      Likewise, prerequisite-only aggregators (`validate`, `check`, `docs`)
#      have no recipe at all: a banner there would print AFTER the work it
#      claims to introduce, which is worse than silence.
#
# The exact command a target runs stays one keystroke away: `make -n <target>`.
# Colour matches what `make help` already emits.
SAY := printf '\033[1;36m==>\033[0m %s\n'

# ═══ Build & Release pipeline ═══════════════════════════════════════════════

all: ## (Build & Release) Run full pipeline against the dev VM (includes integration tests)
	$(call bed_acquire,all)
	@$(MAKE) web-install \
		&& $(MAKE) validate \
		&& $(MAKE) build $(call bed_fail)
	$(call bed_release)

ci: ## (Build & Release) Run pipeline without VM-dependent tests (used by GitHub Actions)
	@$(MAKE) web-install \
		&& $(MAKE) validate COVERAGE_TARGET=coverage-hostless \
		&& $(MAKE) build

changelog: export PATH := $(VENV_BIN):$(PATH)
changelog: ## (Build & Release) Regenerate the WHOLE of CHANGELOG.md from conventional commit history (released sections included — the file is generated, never hand-edited)
	@$(SAY) "git-cliff → CHANGELOG.md (whole file, released sections included)"
	@git-cliff -o CHANGELOG.md

# ═══ Release campaign ═══════════════════════════════════════════════════════
# Every lane the default gates exclude, run ONCE, so a release loses no test
# (issue #566): the stability tiers (all run, any red fails), the dashboard
# replay soak, hermetic conformance over EVERY cell (the lane's default samples
# 8), and the BusyBox artifact tier (CI runs it per push; a release is cut
# locally and runs it anyway — owner's call). NOT the chaos lanes: `chaos` and
# `chaos-embedded` are not part of the release, by owner decision (the nightly
# runs them; see docs/architecture/quality-gates.md), and the release census names them as its exemption. One plain `@$(MAKE)` line
# per lane: make aborts at the first
# non-zero line, so a red lane — or one that collected nothing (exit 5) — stops
# the release right there. COUNT=1 throughout: completeness is a selection
# property; multiplicity is nightly's (stability-unit ×100) and, for large
# risky changes, scripts/stability_campaign.py's 1→3→10 ladder. Pinned by
# tests/unit/test_tier_marker_invariants.py (G13) and exercised for real by
# tests/unit/test_make_release_lanes.py; the release census in
# tests/unit/test_lane_invariants.py proves no collected test is left out.
release-campaign: ## (Build & Release) Run every lane the default gates exclude, once each: stability (all tiers, COUNT=1), the console-release bed proof, dashboard-soak, hermetic conformance over EVERY cell, the BusyBox artifact tier, then the host-record lane on every Python — not the chaos lanes (the nightly runs them; see docs/architecture/quality-gates.md). Invoked by `make release`; dev VM only (lab VMs + Zephyr guests). Measured at COUNT=1 on the dev VM: stability ~7 min, dashboard-soak ~1 min, conformance ~30 s, busybox ~15 s (measured 2026-10-14); console-release-bed about 16 min — the whole campaign ≈ 25 min.
	$(call bed_acquire,release-campaign)
	@$(SAY) "release campaign: every excluded lane, once (stability, console-release-bed, soak, conformance=all, busybox, host-record; chaos runs in the nightly)"
	@$(MAKE) stability COUNT=1 $(call bed_fail)
	@$(MAKE) console-release-bed $(call bed_fail)
	@$(MAKE) dashboard-soak $(call bed_fail)
	@$(MAKE) conformance OTTO_CONFORMANCE_CELLS=all PYTEST_ADDOPTS= $(call bed_fail)
	@$(MAKE) busybox $(call bed_fail)
	@$(MAKE) host-record $(call bed_fail)
	$(call bed_release)

# WARNING: `make -n release` is NOT side-effect-free — the recipe is one
# backslash-continued line containing $(MAKE), so GNU make executes it under
# -n; the $(MAKE) sub-calls inherit -n and no-op, but the plain
# git-cliff/git-add/bump-my-version commands run for real (version bump +
# CHANGELOG staged), and so do the release record's writes, the start of
# GitHub's run (a real POST), the branch push and `gh pr create` (the
# `$(MAKE) gate-tip` before them no-ops green under -n). So the Makefile REFUSES a dry run
# (-n, --dry-run, --just-print: only the first word of MAKEFLAGS holds the single-letter
# flags, so a long option or a variable with an n in it does not count).
#
# A release needs the lab tests green on both beds. Directly after the pending
# record it starts GitHub's `bed` workflow on its branch for every hosted lane
# (scripts/release_bed.py start; the run's id goes into the record), and its own
# lanes run beside it. Before each long stage `release_bed.py check` judges the
# run once, so a red lane does not cost the stages after it; after the campaign
# `release_bed.py wait` waits for the run to complete (an event, bounded at four
# hours) and requires every lane green and the code to be the code GitHub
# tested. `make coverage` ALWAYS runs: nothing an earlier run left spares the
# release its own tests.
#
# What ties the release's tests to its commit is the commit itself, and
# `release-preflight` refuses before anything runs what could make them differ:
# a changed checkout, another interpreter than the primary, a command-line
# variable other than BUMP= and NEW_VERSION= ($(RELEASE_OVERRIDES)).
# An ambient PYTEST_ADDOPTS is cleared for the whole release with a
# target-specific `export override` (a plain `export` would lose to a command-line
# value, which the preflight refuses): `make stability` reads it, so an exported
# `--deselect` would leave a test out unseen.
#
# A recertification's CHANGELOG commit runs with the repo's hooks off
# (`git -c core.hooksPath=/dev/null commit`), as the matrix commits of
# release-matrix and release-kmodcov-matrix do: it is a tooling commit the
# release itself certifies. bump-my-version's commit (a new release) runs them.
#
# Whether to open a pull request is `release_record.py landing`: it prints
# tip-certified when HEAD is the fetched main (a recertification with nothing
# to merge) and pull-request otherwise, and a fetch it cannot make exits 1, so
# the chain stops with the record certified instead of guessing.
# Read when the makefile is, so no recipe line runs and no lease is taken (a recipe line would come
# after `bed_acquire`, which every leased target must open with).
ifneq ($(filter release,$(MAKECMDGOALS)),)
$(if $(and $(filter-out -%,$(firstword $(MAKEFLAGS))),$(findstring n,$(firstword $(MAKEFLAGS)))),$(error make release is refused in a dry run (-n): its one recipe line runs under -n while its stages do nothing, so it would start a real GitHub run of the bed lanes and certify without a local test))
endif
RELEASE_BED := uv run python scripts/release_bed.py
RELEASE_BED_WAIT_S := 14400
release: export PATH := $(VENV_BIN):$(PATH)
release: export override PYTEST_ADDOPTS :=
release: ## (Build & Release) The cheap stages first, so a cheap failure costs minutes, not the hour the test stages take: release-preflight (refuses main, a detached HEAD, a branch that is not main's tip, unpushed commits, untracked sources the release would read, a changed checkout, another Python than the primary and any command-line variable but BUMP=/NEW_VERSION=; clears stale run output), the pending record (release_record.py pending reads main's CI verdict on this tree once and refuses a red, running or missing run), the start of GitHub's run of the hosted bed lanes on this branch (release_bed.py start), clean-dist, clean-web-assets (the release tree's bundles are rebuilt once, through the dist rule), npm ci web/, the import-budget delta against the previous tag (budget-delta — growth stops the release unless tests/unit/import_budget/approved_growth.json approves it). Then make coverage, ALWAYS, nox-release (the canary's bed leg), the bed support matrix and otto_kmodcov toolchain proofs (release-matrix, release-kmodcov-matrix — they commit), the release campaign (every excluded lane once: stability, soak, conformance over every cell, busybox — never the chaos lanes), with a judgement of GitHub's run (release_bed.py check, never waiting) before each long stage and one that waits for its completion, bounded, after the campaign: the lab tests must be green on both beds. Then docs (built once, so it renders the matrices the release just certified), changelog, bump (no tag), wheel-check (which builds dist/) (git-cliff's conventional-commit census decides the version; BUMP=minor|major only RAISES it, never lowers it -- a lower BUMP= is refused; or NEW_VERSION=X.Y.Z[rcN] for prereleases, warned but never refused), then it certifies the head in reports/release/record.json and lands through a pull request: gate-tip, push the branch, gate-status, gh pr create (a recertification whose branch holds no commit certifies main's tip instead and opens nothing). The stages main's CI already proved on this tree (Python static checks, the first docs build, the hostless suites, the all-browser dashboard e2e, the TS gate) are not run again: the pending record reads main's verdict and scripts/release_stages.py names the evidence per leg, printing one skip line each. Runs on a release branch at main's tip, never on main. After the merge, `make release-tag` tags main's tip
	$(call bed_acquire,release)
	@$(MAKE) release-preflight \
		&& uv run python scripts/release_record.py pending --pid $$PPID --remote origin \
		&& $(RELEASE_BED) start --pid $$PPID --remote origin \
		&& $(MAKE) clean-dist \
		&& $(MAKE) clean-web-assets \
		&& $(MAKE) web-install \
		&& $(MAKE) budget-delta \
		&& $(RELEASE_BED) check --remote origin \
		&& $(MAKE) coverage \
		&& $(RELEASE_BED) check --remote origin \
		&& $(LEAK_DETECT) $(MAKE) nox-release \
		&& $(RELEASE_BED) check --remote origin \
		&& $(MAKE) release-matrix \
		&& $(RELEASE_BED) check --remote origin \
		&& $(MAKE) release-kmodcov-matrix \
		&& $(RELEASE_BED) check --remote origin \
		&& $(MAKE) release-campaign \
		&& $(RELEASE_BED) wait --remote origin --timeout-s $(RELEASE_BED_WAIT_S) \
		&& $(MAKE) docs \
		&& NEW_VERSION="$$(uv run python scripts/release_bump.py)" \
		&& MODE="$$(uv run python scripts/release_record.py mode --remote origin --census "$$NEW_VERSION")" \
		&& $(SAY) "targeting v$$NEW_VERSION ($$MODE)" \
		&& git-cliff --tag "v$$NEW_VERSION" -o CHANGELOG.md \
		&& if [ "$$MODE" = recertify ]; then git diff --quiet -- CHANGELOG.md || git -c core.hooksPath=/dev/null commit -q -m "docs(changelog): regenerate for v$$NEW_VERSION" -- CHANGELOG.md; else git add CHANGELOG.md && bump-my-version bump --verbose --allow-dirty --new-version "$$NEW_VERSION"; fi \
		&& $(MAKE) wheel-check \
		&& uv run python scripts/release_record.py certify --pid $$PPID --version "$$NEW_VERSION" \
		&& NEXT="$$(uv run python scripts/release_record.py landing --remote origin)" \
		&& if [ "$$NEXT" = tip-certified ]; then uv run python scripts/release_record.py tip-certified --pid $$PPID --version "$$NEW_VERSION" && echo "main's tip is certified; run: make release-tag"; else $(MAKE) gate-tip && git push -u origin "$$(git branch --show-current)" && $(MAKE) gate-status && body="$$(git-cliff --tag "v$$NEW_VERSION" --unreleased --strip header)" && url="$$(printf '%s\n' "$$body" | gh pr create --title "chore(release): v$$NEW_VERSION" --body-file -)" && uv run python scripts/release_record.py landed --pid $$PPID --url "$$url" && echo "opened $$url: rebase-merge it, then run: make release-tag"; fi $(call bed_fail)
	$(call bed_release)

release-preflight: ## (Build & Release) The release's first stage: refuse main and a detached HEAD (the release runs on a release branch and lands through a pull request), refuse commits not pushed to the branch's upstream and a branch that is not origin/main's tip, refuse untracked files under docs/, src/, tests/ and schemas/ (the release would build and test them though no commit carries them), refuse what ties its tests to something other than its commit: a modified or staged tracked file, an ignored Python source under a test root, a virtual environment on another Python than $(NOX_PRIMARY), and any variable on the make command line but BUMP= and NEW_VERSION=, then clear the gitignored run output it regenerates anyway (reports/*-observations, tests/project5/build, a src/otto/ package holding only __pycache__), then pin the live main ruleset and the repository's merge settings (needs `gh` auth and the network). Safe to run by hand before a release.
	@$(SAY) "release preflight: untracked sources and stale run output"
	@uv run python scripts/release_preflight.py --remote origin --primary "$(NOX_PRIMARY)" $(RELEASE_OVERRIDES)
	@OTTO_RULESET_CHECK=1 uv run pytest tests/unit/test_landing_ruleset.py -q -n0 -p no:randomly -p no:cacheprovider --no-cov

release-tag: ## (Build & Release) After the release pull request merged: tag main's tip when the record is certified, and main's tree and version are the record's (no wait for main's CI: the certified tree passed its gate and its pull request's CI); pushes the tag, which fires release.yml
	@uv run --locked python scripts/release_tag.py --remote origin

nox-unit: ## Run the unit suite across all supported Pythons (no VMs; the `interpreter_agnostic` family runs on 3.10 only). Fastest safe test. Override iterations with COUNT=N (default 1); JUnit XML lands in reports/junit/nox-unit/.
	@$(SAY) "nox: unit suite, all Pythons (x$(NOX_COUNT))"
	@uv run nox -s tests_unit -- --count=$(NOX_COUNT) --repeat-scope=session

nox-integration: ## Run the unit + integration level tiers across all supported Pythons (the `interpreter_agnostic` family runs on 3.10 only). Requires the full lab. Override COUNT=N (default 1); JUnit XML lands in reports/junit/nox-integration/.
	$(call bed_acquire,nox-integration)
	$(call bed_reap)
	@$(SAY) "nox: unit + integration tiers, all Pythons (x$(NOX_COUNT))"
	@uv run nox -s tests_integration -- --count=$(NOX_COUNT) --repeat-scope=session $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

nox-unix: ## Run the Unix-VM integration suite (incl. multi-hop) across all supported Pythons. Requires dev VM with Vagrant hosts up. Override COUNT=N (default 1); JUnit XML in reports/junit/nox-unix/.
	$(call bed_acquire,nox-unix)
	$(call bed_reap)
	@$(SAY) "nox: Unix-VM suite, all Pythons (x$(NOX_COUNT))"
	@uv run nox -s tests_unix -- --count=$(NOX_COUNT) --repeat-scope=session $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

nox-embedded: ## Run the embedded (Zephyr) suite across all supported Pythons. Requires Vagrant lab up. Override COUNT=N (default 1); JUnit XML in reports/junit/nox-embedded/.
	$(call bed_acquire,nox-embedded)
	$(call bed_reap)
	@$(SAY) "nox: embedded/Zephyr suite, all Pythons (x$(NOX_COUNT))"
	@uv run nox -s tests_embedded -- --count=$(NOX_COUNT) --repeat-scope=session $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

nox-hostless: ## Run the three no-testbed sessions across their Pythons: tests_hostless_unit (tests/unit minus the `interpreter_agnostic` family; instrumented on 3.10, no coverage on 3.11-3.14), tests_hostless_e2e (the no-VM e2e tier; instrumented on 3.10, no coverage on 3.14) and tests_hostless_guards (the family, 3.10 only). No VMs. Override COUNT=N (default 1); JUnit XML lands in reports/junit/nox-hostless/.
	@$(SAY) "nox: hostless CI gate, all Pythons (x$(NOX_COUNT))"
	@uv run nox -s $(HOSTLESS_NOX_SESSIONS) -- --count=$(NOX_COUNT) --repeat-scope=session

nox-unit-repeat: ## Repeat the tests/unit tree (minus the stateless `interpreter_agnostic` guards and the ~4 min shim differential, which it ignores by path) twice in one process — the test-isolation leak guard (registry/tmp-import/module-identity) that nightly runs. No VMs. JUnit XML lands in reports/junit/nox-unit-repeat/. (Count is fixed at 2; the check is pass/fail, not a soak.)
	@$(SAY) "nox: tests/unit twice in one process (isolation-leak guard)"
	@uv run nox -s tests_unit_repeat

# npm ci writes node_modules/.package-lock.json, so it doubles as the install
# stamp: gating on it re-runs `npm ci` when (and only when) the lockfile moves.
# That is what a checkout predating a new dependency needs — @xyflow landing
# with the topology work left `make web` dying on an unresolved import until
# node_modules caught up. Depending on the phony `web-install` directly would
# instead pay a full wipe-and-reinstall on every single build.
# (Defined here, ahead of its first use as a prerequisite: GNU Make expands
# prerequisites when the rule is READ, so a later definition would expand to
# nothing here and silently drop the dependency.)
WEB_NODE_MODULES := web/node_modules/.package-lock.json

DASHBOARD_DIST := src/otto/_webassets/monitor/dist/index.html
COVAPP_DIST := src/otto/_webassets/covapp/index.html

# Everything vite feeds into the two bundles: the app sources (including the
# committed api/*.gen.ts, which is the seam through which a pydantic-model
# change reaches the frontend — `make web` regenerates and diff-gates them),
# the html entries, the tsc/vite configs, and the dependency manifests. Biome's
# config and web/fixtures/ are deliberately absent: neither is a build input.
WEB_SRCS := $(shell find web/src -type f) \
            web/index.html               \
            web/covapp.html              \
            web/tsconfig.json            \
            web/vite.config.ts           \
            web/vite.covapp.config.ts    \
            web/package.json             \
            web/package-lock.json

$(DASHBOARD_DIST) $(COVAPP_DIST) &: $(WEB_SRCS) $(WEB_NODE_MODULES)
	@$(MAKE) web

# Interpreters for the tiered `nox` lane. PRIMARY (mirrors noxfile.py's
# PRIMARY_PYTHON — hand-kept pair) is the floor: the oldest supported
# interpreter, which the dev venv and release/build jobs run — its FULL-suite
# leg catches "requires newer Python" breaks everywhere. CANARY is the
# NEWEST interpreter and runs every product test (the `interpreter_agnostic`
# family is primary-only): with pytest's
# filterwarnings=error, a warning only fails on versions that actually RUN
# the affected tier. Import-time DeprecationWarnings are already caught by
# every version's unit/hostless legs; the canary exists for RUNTIME warnings
# in VM-backed code paths, which are version-specific and surface on the
# newest interpreter first (for a while only 3.14 emitted the asyncio
# resource-leak warnings) — so the newest keeps full VM-backed coverage as
# the early-warning leg. The MIDDLE versions run the TRIMMED hostless
# selection (noxfile.py HOSTLESS_MIDDLE_TEST_ARGS: the tests/unit tier with
# the `interpreter_agnostic` guards deselected, coverage off): interpreter-
# sensitive regressions live overwhelmingly in the unit code paths, while the
# VM-backed tiers, the e2e tier and the repo-scanning guards exercise
# behavior that does not vary across interior versions — and cross-version
# parallelism is not an option here because xdist_group pins are
# process-local while the lab testbed is machine-global (two concurrent
# sessions would race the fixed tunnel/impair topologies). The complete
# cross-version matrix stays available as `make nox-full`; nightly cannot
# absorb it (hostless-only, no lab VMs), so run nox-full on demand when a
# release touches interpreter-sensitive integration surface.
NOX_PRIMARY := 3.10
NOX_CANARY := 3.14
NOX_MIDDLE := 3.11 3.12 3.13

# The hostless selection's three nox sessions (one per tier), which `nox-hostless`
# runs across their Pythons. CI runs the unit session's primary leg as two parts
# (the first two of HOSTLESS_FOLD_SESSIONS below), which together select what it does.
HOSTLESS_NOX_SESSIONS := tests_hostless_unit tests_hostless_e2e tests_hostless_guards
# The legs CI runs instrumented on the primary Python: HOSTLESS_NOX_SESSIONS with
# the unit session as its two parts, without the guards session, which records no
# coverage. CI uploads each leg's `.coverage` under
# HOSTLESS_FOLD_DIR as coverage-<session>-$(NOX_PRIMARY)/.coverage, and
# `coverage-hostless-fold` combines exactly these three files — never a glob, so a
# stray sibling directory cannot enter the fold and a missing leg fails by name.
HOSTLESS_FOLD_SESSIONS := tests_hostless_unit_heavy tests_hostless_unit_rest tests_hostless_e2e
HOSTLESS_FOLD_DIR ?= reports/coverage/hostless
HOSTLESS_FOLD_FILES := $(foreach s,$(HOSTLESS_FOLD_SESSIONS),$(HOSTLESS_FOLD_DIR)/coverage-$(s)-$(NOX_PRIMARY)/.coverage)

nox: ## Run the full suite on the PRIMARY (3.10, the oldest supported interpreter, the `interpreter_agnostic` family included; uninstrumented — the coverage floor is `make coverage`'s) and the CANARY (3.14, newest — version-specific warnings; the family deselected, no coverage) Pythons, and the trimmed hostless slice on the middle versions. Requires dev VM with Vagrant hosts up. Not used by CI. Full cross-version matrix: `make nox-full`. Override COUNT=N (default 1); JUnit XML in reports/junit/nox/ + reports/junit/nox-hostless/.
	$(call bed_acquire,nox)
	$(call bed_reap)
	@$(SAY) "nox: full suite on $(NOX_PRIMARY) + $(NOX_CANARY), trimmed hostless on $(NOX_MIDDLE) (x$(NOX_COUNT))"
	@uv run nox -s tests_all-$(NOX_PRIMARY) tests_all-$(NOX_CANARY) $(foreach v,$(NOX_MIDDLE),tests_hostless_unit-$(v)) -- --count=$(NOX_COUNT) --repeat-scope=session $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

nox-release: $(COVAPP_DIST) ## (Build & Release) The release's canary bed leg: the bed half of `make coverage`'s selection on $(NOX_CANARY), uninstrumented, pass/fail; the canary's and the middle Pythons' hostless halves are CI's (`tests_hostless-3.1x`). Never the primary — `make coverage` is its run. Dev VM only (Vagrant hosts up). Override COUNT=N (default 1); JUnit XML in reports/junit/nox-bed/ + reports/junit/nox-bed-serial/.
	$(call bed_acquire,nox-release)
	$(call bed_reap)
	@$(SAY) "nox (release): the bed half on $(NOX_CANARY) (x$(NOX_COUNT))"
	@uv run nox -s tests_bed-$(NOX_CANARY) -- --count=$(NOX_COUNT) --repeat-scope=session $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

nox-full: ## Run the FULL test suite (all environments) on 3.10 and every product test (minus the `interpreter_agnostic` family, no coverage) on 3.11–3.14 — the complete matrix. Requires dev VM with Vagrant hosts up. Override COUNT=N (default 1); JUnit XML in reports/junit/nox/.
	$(call bed_acquire,nox-full)
	$(call bed_reap)
	@$(SAY) "nox: FULL matrix — every suite on 3.10, every product test on 3.11–3.14 (x$(NOX_COUNT))"
	@uv run nox -s tests_all -- --count=$(NOX_COUNT) --repeat-scope=session $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

validate: validate-python validate-ts ## (Build & Release) Validate ALL code (Python + TS): sub-targets validate-python + validate-ts

validate-python: ## (Build & Release) Python validation (clean-dist, static checks, coverage, docs) without building dist
	@$(MAKE) clean-dist \
		&& $(MAKE) check-python \
		&& $(MAKE) $(COVERAGE_TARGET) \
		&& $(MAKE) docs

validate-ts: check-ts coverage-ts ## (Build & Release) TypeScript validation: Biome+knip, tsc, merged coverage gate (unit floor runs inside it via test:coverage; CI's browserless slice is check-ts + coverage-ts-unit)

clean-dist:
	@$(SAY) "removing dist/"
	@rm -rf dist

# The netcat compatibility page is generated from tests/conformance/_nc_rungs.py and
# committed; tests/unit/docs/test_netcat_compatibility_page.py fails when it is stale.
.PHONY: netcat-compatibility
netcat-compatibility: ## (Docs) Regenerate docs/cli/host/netcat-compatibility.md from the netcat bed table
	@uv run python -m scripts.render_netcat_compatibility

# The "Acting as a user" pages are generated from the record under
# tests/unit/host_record/record/, which is itself generated by running otto against
# in-memory stand-ins; both are committed. tests/unit/host_record/test_record_is_current.py
# fails when the record is stale and tests/unit/docs/test_identity_page.py when a page is.
.PHONY: host-users
host-users: ## (Docs) Regenerate the host record and docs/cli/host/users.md with its pages from it
	@uv run python -m tests.unit.host_record
	@uv run python -m scripts.render_identity_page

# The host-record lane: regenerate the record and compare it with the committed one
# (`host_record_generation`-marked; deselected from every unit lane, which read the
# committed record instead). One nox session per supported Python, coverage off: CI's
# `host-record` job runs the primary's when a pull request's diff reaches the record,
# nightly every Python, and `make release-campaign` invokes this target.
.PHONY: host-record
host-record: ## Regenerate the host record on every supported Python and compare it with the committed one (`host_record_generation`-marked; excluded from every unit lane). Hostless, no coverage; `make host-users` rewrites the record when it differs. JUnit XML lands in reports/junit/host-record/.
	@$(SAY) "nox: the host-record lane on every Python (generation vs the committed record)"
	@uv run nox -s tests_host_record

.PHONY: clean-web-assets
clean-web-assets: ## (Build & Release) Remove the built web bundles (src/otto/_webassets/monitor, src/otto/_webassets/covapp) so the next consumer rebuilds them once through the dist rule; clean-dist leaves them alone
	@$(SAY) "removing the built web bundles"
	@rm -rf src/otto/_webassets/monitor src/otto/_webassets/covapp

# ═══ Dev environment ════════════════════════════════════════════════════════

dev: ## (Dev) Set up the dev environment (uv sync, git hooks, Chromium, web/ deps)
	@$(SAY) "uv sync"
	@uv sync
	@$(SAY) "git hooks → .githooks"
	@git config core.hooksPath .githooks
	@$(MAKE) browsers
	@$(MAKE) web-install
	@$(SAY) "dev environment ready"

browsers: ## (Setup) Install the Playwright Chromium + Firefox + WebKit binaries: the dashboard e2e suite runs on all three engines, and the docs media pipeline uses Chromium. On a box missing a browser's system libs, run `uv run playwright install-deps <chromium|firefox|webkit>` once — the Vagrantfile's dev-root provisioner carries the exact apt package list + how to regenerate it.
	@$(SAY) "playwright install: chromium firefox webkit"
	@uv run playwright install chromium firefox webkit

# web/ (React+TS monitor dashboard) build lanes. `make web` produces the
# dist/ that MonitorServer requires (see server.py's _dist_index_path()) —
# the legacy static dashboard was deleted at the Task 9 cutover, so dist/ is
# now the ONLY frontend and stays in place once built; the browser pin suite
# (tests/e2e/monitor/dashboard) runs against it. (Pre-cutover, a stray dist/
# left behind by a smoke build used to shadow the legacy dashboard.html —
# that's why `make clean-web-assets` exists, but it's no longer required after
# every build.)
# npm ci occasionally hits a transient registry ECONNRESET mid-download in CI
# (issue #107) that npm's own fetch-retries don't catch. Retry ONLY on
# network-class failures (up to 3 attempts, 5s/10s backoff); a deterministic
# error such as a package.json/lockfile drift still fails fast on attempt 1.
# The whole loop is @-silenced: echoing it is 11 lines of shell noise. npm's own
# log is buffered and replayed IN FULL on failure (that's the diagnostic); on
# success only its one-line tally is shown, so the routine case stays quiet.
# Warnings are errors here too: a successful npm ci that printed any
# `npm warn` line (a deprecated dependency, EBADENGINE, an unknown config
# key, ...) fails with those lines reprinted, rather than having them
# discarded along with the rest of the quiet log. A clean install prints none.
# The failure also deletes the install stamp (below), so the next make run
# retries web-install instead of trusting the warned-about node_modules.
web-install: ## (Dev) Install web/'s npm dependencies from the committed lockfile (npm ci)
	@$(SAY) "npm ci (web/)"
	@cd web && n=1 && while :; do \
	  log=$$(mktemp); \
	  npm ci >"$$log" 2>&1; rc=$$?; \
	  if [ $$rc -eq 0 ]; then \
	    grep -E '^(added|removed|changed|up to date)' "$$log" || cat "$$log"; \
	    if grep -iE '^npm warn' "$$log" >&2; then \
	      rm -f "$$log" node_modules/.package-lock.json; \
	      echo "web-install: npm ci printed the warning(s) above; warnings are errors here" >&2; exit 1; fi; \
	    rm -f "$$log"; break; fi; \
	  cat "$$log" >&2; \
	  if ! grep -qiE 'ECONNRESET|ETIMEDOUT|EAI_AGAIN|ENOTFOUND|ECONNREFUSED|socket hang up|npm (error|ERR!) network' "$$log"; then \
	    rm -f "$$log"; echo "web-install: npm ci failed (exit $$rc), not a network error - failing fast" >&2; exit $$rc; fi; \
	  rm -f "$$log"; \
	  if [ $$n -ge 3 ]; then echo "web-install: npm ci still failing after $$n network-error attempts (exit $$rc)" >&2; exit $$rc; fi; \
	  echo "web-install: npm ci hit a network error (attempt $$n); retrying in $$((n * 5))s" >&2; \
	  sleep $$((n * 5)); n=$$((n + 1)); \
	done

# Pure delegation, so no banner of its own (rule 5) — and the recipe must stay
# a lone `$(MAKE)` line: make runs `$(MAKE)` lines even under -n, and -n rides
# through MAKEFLAGS so the child dry-runs too. Adding any non-$(MAKE) command
# here (a $(SAY) included) would execute for real during `make -n`.
$(WEB_NODE_MODULES): web/package.json web/package-lock.json
	@$(MAKE) web-install

web: $(WEB_NODE_MODULES) ## (Build & Release) Build the web/ React dashboard + the covapp SPA (vite) into their static dist dirs, then gate both against absolute http(s) URLs (air-gap requirement — labs have no network access, see scripts/check_airgap.sh) and against a resolved-brand-color regression (scripts/check_brand_tokens.sh)
# Regenerate web/src/api/types.gen.ts and web/src/api/export.gen.ts from
# the live pydantic models (and web/src/api/eventStyle.gen.ts from the
# event-style registry, otto.models.event_style) and fail BEFORE the vite
# build if any committed file has drifted — a stale wire contract should be
# caught by its own diff, not surface later as a build or runtime type
# error with no clue which model changed.
	@$(SAY) "regenerating web/ API types from the live pydantic models"
	@scripts/gen_web_types.sh
	@git diff --exit-code web/src/api/types.gen.ts web/src/api/export.gen.ts web/src/api/eventStyle.gen.ts
# build_web_no_warnings.sh = vite with warnings-as-errors: the build fails
# if it writes ANYTHING to stderr. That rule is what enforces the chunk
# budget (Vite 8 reports a chunkSizeWarningLimit overrun on stderr) and what
# catches warnings with no marker at all (Vite's html-plugin notices,
# Tailwind's bare console.warn). A "(!)"/" WARN " scan over stdout is only a
# backstop for tools that print warnings there. The chunk budget itself
# lives in web/vite.config.ts (chunkSizeWarningLimit) /
# web/vite.covapp.config.ts.
	@$(SAY) "vite build: monitor dashboard (warnings are errors)"
	@scripts/build_web_no_warnings.sh build
	@$(SAY) "vite build: covapp (warnings are errors)"
	@scripts/build_web_no_warnings.sh build:covapp
	@$(SAY) "gating both bundles: air-gap + brand tokens"
	@scripts/check_airgap.sh
	@scripts/check_airgap.sh src/otto/_webassets/covapp
	@scripts/check_brand_tokens.sh
	@scripts/check_brand_tokens.sh src/otto/_webassets/covapp

web-dev: $(WEB_NODE_MODULES) ## (Dev) Run the web/ Vite dev server with hot reload; proxies /api to a running otto monitor (default target http://127.0.0.1:8080, override with VITE_OTTO_TARGET=http://host:port)
	@$(SAY) "vite dev server (web/) — proxying /api to $${VITE_OTTO_TARGET:-http://127.0.0.1:8080}"
	@cd web && npm run dev

# web/ quality lanes moved to the language-parity family (lint-ts /
# typecheck-ts / coverage-ts-unit / test-ts) in the Quality section below —
# one name per aspect, no web-* aliases. web-install/web/web-dev/clean-web-assets
# stay here: they are artifact/dev targets, not language-parity gates.

test-ts: $(WEB_NODE_MODULES) ## (Dev) Run the web/ vitest suite once — no coverage, the fast TS loop. (Deliberately no test-python twin and no bare `test`: the fast Python lane is `coverage-unit`.)
	@$(SAY) "vitest (web/) — no coverage (warnings are errors)"
	@scripts/build_web_no_warnings.sh test

# uv_build embeds the ENTIRE module tree (src/otto/**) into both the sdist and
# the wheel by default — unlike hatchling, it is not VCS-aware, so it doesn't
# care that _webassets/*/ is .gitignore'd (see the [tool.uv.build-backend]
# comment in pyproject.toml). That makes the embedding implicit rather than
# explicit config, so this target exists to pin it with a real assertion:
# build the dashboard, build the wheel, and fail loudly if the dashboard ever
# stops making it in (e.g. an overbroad wheel-exclude pattern — one narrow
# `**/*.map` exclude exists deliberately, see pyproject.toml — or a uv_build
# default change). Deliberately NOT wired into `coverage` — it rebuilds the frontend
# and a real wheel, which is release-flow overhead, not a per-commit gate.
# Prerequisite composition (clean-dist, the dist rule's bundles, build), not $(MAKE) calls in the
# recipe: `make -n wheel-check` must stay dry-run-safe, and GNU make only
# honors -n for prerequisite recursion, not for $(MAKE) invoked from inside a
# recipe line (see the release: warning above for what happens when that rule
# is violated).
# NOTE: prerequisites assume serial execution; do not run wheel-check under make -j.
wheel-check: clean-dist $(DASHBOARD_DIST) $(COVAPP_DIST) build ## (Build & Release) Build the wheel from the dist rule's dashboard and coverage-app outputs (rebuilt only when stale; the release forces a rebuild through clean-web-assets) and assert the wheel embeds both src/otto/_webassets/{monitor/dist,covapp}/ artifacts (air-gap requirement), the PEP 561 py.typed marker, the reserved Jsonnet library otto/templating/otto.libsonnet and the four agent skills under otto/.agents/skills/
	@$(SAY) "asserting dist/*.whl embeds the web assets"
	@for entry in monitor/dist/index.html covapp/index.html; do \
		dir="otto/_webassets/$${entry%%/*}/"; \
		count=$$(unzip -l dist/*.whl | grep -c "$$dir" || true); \
		if [ "$$count" -eq 0 ]; then \
			echo "wheel-check: FAIL — no $$dir entries in dist/*.whl; an air-gapped install would ship without this frontend." >&2; \
			exit 1; \
		fi; \
		if ! unzip -p dist/*.whl "otto/_webassets/$$entry" > /dev/null; then \
			echo "wheel-check: FAIL — otto/_webassets/$$entry missing from dist/*.whl." >&2; \
			exit 1; \
		fi; \
		echo "wheel-check: OK — $$count $$dir entries embedded (incl. $${entry#*/})."; \
	done
	@if ! unzip -l dist/*.whl | grep -q 'otto/py\.typed$$'; then \
		echo "wheel-check: FAIL — otto/py.typed missing from dist/*.whl; without it, type checkers treat \`import otto\` as untyped and every otto symbol becomes Any." >&2; \
		exit 1; \
	fi; \
	# 0 bytes here means "empty", not "absent" — relies on the presence check above having already exited on a missing entry. \
	if [ "$$(unzip -p dist/*.whl "otto/py.typed" | wc -c)" -ne 0 ]; then \
		echo "wheel-check: FAIL — otto/py.typed embedded in dist/*.whl is not empty (PEP 561 requires an empty marker file)." >&2; \
		exit 1; \
	fi; \
	echo "wheel-check: OK — otto/py.typed (PEP 561 marker) embedded."
	@if ! unzip -l dist/*.whl | grep -q 'otto/templating/otto\.libsonnet$$'; then \
		echo "wheel-check: FAIL — otto/templating/otto.libsonnet missing from dist/*.whl; every Jsonnet template that imports 'otto.libsonnet' would fail to render." >&2; \
		exit 1; \
	fi; \
	echo "wheel-check: OK — otto/templating/otto.libsonnet (the reserved Jsonnet library) embedded."
	@scripts/check_airgap.sh
	@if unzip -l dist/*.whl | grep -q '\.map$$'; then \
		echo "wheel-check: FAIL — sourcemap (*.map) files embedded in the wheel; the wheel-exclude in pyproject.toml [tool.uv.build-backend] should strip them." >&2; \
		exit 1; \
	fi; \
	echo "wheel-check: OK — no *.map files in the wheel."
	@if ! unzip -l dist/*.whl | grep -q 'otto/kmodcov/kmodcov\.h$$'; then \
		echo "wheel-check: FAIL — otto/kmodcov/kmodcov.h missing from dist/*.whl; the otto_kmodcov sources ship inside the package (otto cov kmodcov export/check read them from there), so an installed otto could export nothing." >&2; \
		exit 1; \
	fi; \
	echo "wheel-check: OK — otto/kmodcov/ library sources embedded (incl. kmodcov.h)."
	@if ! unzip -l dist/*.whl | grep -q 'otto/coverage/embedded_gcov/embedded-gcov-zephyr-gcc12plus\.patch$$'; then \
		echo "wheel-check: FAIL — otto/coverage/embedded_gcov/embedded-gcov-zephyr-gcc12plus.patch missing from dist/*.whl; the patch ships inside the package (otto cov embedded-gcov export/check read it from there), so an installed otto could export nothing." >&2; \
		exit 1; \
	fi; \
	echo "wheel-check: OK — otto/coverage/embedded_gcov/ patch embedded."
	@if ! unzip -l dist/*.whl | grep -q 'otto/coverage/embedded_gcov/starter/cov_entry\.c$$'; then \
		echo "wheel-check: FAIL — otto/coverage/embedded_gcov/starter/cov_entry.c missing from dist/*.whl; the starter source ships inside the package (otto init copies it from there)." >&2; \
		exit 1; \
	fi; \
	echo "wheel-check: OK — otto/coverage/embedded_gcov/ starter source embedded."
	@mode=$$(uv run python -c "import glob, zipfile; z = zipfile.ZipFile(glob.glob('dist/*.whl')[0]); i = z.NameToInfo.get('otto/kmodcov/build.sh'); print(oct(i.external_attr >> 16 & 0o777) if i else 'absent')"); \
	if [ "$$mode" != "0o755" ]; then \
		echo "wheel-check: FAIL — otto/kmodcov/build.sh is stored in dist/*.whl as $$mode, not 0o755; an exported copy would not be executable and the documented 'build.sh <build-dir>' could not be run." >&2; \
		exit 1; \
	fi; \
	echo "wheel-check: OK — otto/kmodcov/build.sh stored executable (0o755)."
	@for name in otto-instructions otto-labs otto-projects otto-tests; do \
		if ! unzip -l dist/*.whl | grep -q "otto/\.agents/skills/$$name/SKILL\.md$$"; then \
			echo "wheel-check: FAIL — otto/.agents/skills/$$name/SKILL.md missing from dist/*.whl; otto skill install would have no $$name skill to copy." >&2; \
			exit 1; \
		fi; \
	done; \
	echo "wheel-check: OK — otto/.agents/skills/ (the four agent skills) embedded."

wheel-smoke: wheel-check ## (Build & Release) Install the checked wheel over otto's RUNTIME dependencies only (no dev group, no editable src/), once locked and once with every direct dependency pinned to its declared floor (#1181), and smoke it from outside the checkout: every module imports, every third-party import statement in otto's source runs (function-local ones too), and the hostless CLI lists and runs tests with pytest's plugin autoload on and off (scripts/wheel_smoke.py, #593)
	@$(SAY) "wheel smoke: dist/*.whl over runtime dependencies only, locked then at their floors"
	@uv run nox -s wheel_smoke wheel_smoke_floors

docs-media: ## (Docs) Force-regenerate the build-time GUI media (screenshots, clips, termynal blocks) in docs/_static/generated/
	@$(SAY) "capturing docs GUI media (screenshots + clips)"
	@uv run python scripts/capture_docs_media.py --mode force
	@$(SAY) "capturing docs termynal blocks"
	@uv run python scripts/capture_docs_termynal.py --mode force

# THIS GATE ENFORCES FILE-OPERATION CEILINGS, NEVER WALL-CLOCK: a
# timing number fails for reasons outside the change (machine load, thermals,
# page cache), which is monitoring, not gating. The syscall counts this target
# enforces reproduced a real NFS deployment's cold start to the one
# significant figure that field observation carries (2,427 syscalls x 1.2 ms
# RTT ~ 2.9 s against an observed ~3 s), where a dev-box wall-clock number
# predicted nothing about that machine at all — and they repeat identically
# run to run. See docs/architecture/startup-performance.md.
profile: ## (Dev) Enforce the import budget (per-surface file-operation ceilings)
	@$(SAY) "import budget (per-surface file-operation ceilings)"
	@uv run python scripts/import_budget.py --check

# The release's import-budget delta: the previous tag against HEAD, in file
# operations per surface and per Python minor, measured in pristine worktrees
# by the tip's scripts/import_budget.py over each tree's own venv. Growth
# stops the release unless the committed approvals file
# (tests/unit/import_budget/approved_growth.json) approves it: each entry
# names the surface, the buckets and the amount each may grow by, and why;
# it holds until the next release tag. A stop prints the complete file to
# commit. The base's records are cached under
# reports/budget/<tag>/ (per checkout); the tip is measured on every run.
# Each side and minor is measured in $TMPDIR/otto-budget-delta/<side>-<minor>/
# (two worktrees and a venv, ~0.5 GB, removed before and after every
# measurement). The harness's bytecode cache,
# ~/.cache/otto/import-budget-pycache, persists and mirrors absolute paths;
# the stable holder path bounds it to one mirror per side and minor.
# Wired by tests/unit/test_make_release_lanes.py; the script by
# tests/unit/scripts/test_import_budget_delta.py.
BUDGET_DELTA := uv run python scripts/import_budget_delta.py
BUDGET_DELTA_MINORS := $(NOX_PRIMARY) $(NOX_MIDDLE) $(NOX_CANARY)

budget-delta: ## (Build & Release) The import-budget delta: the previous release tag vs HEAD, file operations per surface on every nox interpreter (primary first), in pristine worktrees; judges every interpreter, then STOPS once on growth that tests/unit/import_budget/approved_growth.json does not approve, printing the complete file to commit, or on a generated project the tag cannot run (no approval lifts that one). A stage of `make release`, after web-install. Two `uv sync`es per minor per pair (the base's skipped while its cache matches), up to three pairs per minor, each in $TMPDIR/otto-budget-delta/<side>-<minor>/ (removed per measurement; the harness's bytecode cache ~/.cache/otto/import-budget-pycache keeps one mirror per side and minor); elapsed seconds per step in reports/budget/run.log.
	@$(SAY) "import-budget delta ($(BUDGET_DELTA_MINORS))"
	@$(BUDGET_DELTA) measure --minors $(BUDGET_DELTA_MINORS)

build: ## (Build & Release) Build the project with uv
	@$(SAY) "uv build → dist/"
	@uv build

# ═══ Test & Coverage (Python tiers + TS legs) ═══════════════════════════════

# The dashboard lane feeds `coverage-python` (its browser-driven server/
# collector lines) and by default runs on Chromium ONLY: the coverage numbers
# are engine-independent, so one engine keeps the per-task `make coverage`
# gate fast — mirroring how `make coverage-python` pins a single Python while
# `make nox` spans them all. The full cross-engine run is `make dashboard-all`
# (Chromium + Firefox + WebKit), which `make release` invokes; CI runs the
# three engines as a parallel matrix (see the `dashboard` job / noxfile's
# parametrized session). Override ad hoc with
# DASHBOARD_BROWSERS="chromium firefox webkit".
# The one Safari-specific test is `@pytest.mark.only_browser("webkit")`, so it
# only runs when webkit is in the set (a skip, not silently absent, otherwise).
# Runs -n $(BROWSER_WORKERS): 2 (with OTTO_BROWSER_SHARD=1 for per-file
# groups) when the host passes the cores+RAM gate at the variable's
# definition, else the historical -n 1 serial pin — where the shard env
# stays unset so the e2e conftest's grouping policy keeps one group and
# extra workers would only sit idle emitting "No data was collected"
# coverage warnings. CI's dashboard jobs set the env themselves. Writes
# coverage DATA only: no lane but a coverage-* target's final leg asks for
# the html report (pyproject's addopts carries none), so a standalone run
# never stomps reports/coverage/html. Running first as `coverage-python`'s
# direct prerequisite (bare `coverage`'s only transitively, via
# coverage-python), its fresh data file is then extended by the main run's
# --cov-append, folding the browser-driven server/collector lines (e.g. the
# dashboard HTML route, UI event round-trips) into the gated report.
#
# Both suites — and the docs build, whose GUI media is photographed from the
# real shell (see docs/_build/html/index.html below) — drive real build
# artifacts: the React dashboard (src/otto/_webassets/monitor/dist/) and the
# coverage-report SPA (src/otto/_webassets/covapp/index.html).
# They exist only once `make web` has run (noxfile.py's `dashboard` session
# docstring documents this as `make dashboard`'s prerequisite). Declaring them
# as real file targets, built on demand by `make web`, lets a fresh checkout or
# worktree self-heal on the first `make coverage`/`make dashboard`/`make docs`
# instead of dying with "run `make web` first".
#
# They gate on the frontend SOURCES, not merely on the dist's existence. An
# existence-only gate keeps repeat runs fast but silently serves a stale
# bundle: every consumer here (browser e2e, coverage, docs media) drives the
# built dist, so a dist older than web/src/ means the gates photograph and
# assert against a frontend that no longer exists. That is not hypothetical —
# a dist five days behind web/src/ sailed through `make clean` (which did not
# remove it) and failed `make docs` in Playwright as a selector that "did not
# exist", when in truth it existed in the source and merely had never been
# built. Source prerequisites keep the fast path intact (unchanged sources =>
# dist is newer than all prereqs => no rebuild, exactly as before) while making
# the stale case impossible. `make web` is not incremental, but it does not
# need to be: it re-emits both bundles only when make has already decided
# something upstream moved.
#
# The `&:` grouped-target form (GNU Make 4.3+) runs the recipe once for both
# outputs together, not once per missing file. Same caveat as `release` above:
# because the recipe line names `$(MAKE)` literally, GNU Make always runs it
# for real even under `make -n`, so a dry run against a checkout with no dist
# yet will actually build it.
# ── serial_timing legs ──────────────────────────────────────────────────────
# Wall-clock discriminators (`-m serial_timing`) reject the slow path by
# elapsed time, and sibling xdist workers can counterfeit that path as a
# false red — so every parallel lane below excludes the marker and re-appends
# it in a paired `-n0` leg (never exclusion alone: a filtered-out offender is
# CI-invisible). Where a lane enforces a coverage gate, --cov-fail-under
# rides the LAST leg — the serial leg folds in via --cov-append, so only the
# final database holds the lane's whole run. The root conftest fails any
# serial_timing test that reaches an xdist worker, so a future lane that
# forgets the exclusion goes deterministically red, not flaky-green.
# Exclusion↔leg pairing is pinned by tests/unit/test_lane_invariants.py.
# `--cov-report=html` rides the LAST leg too, for the same reason: it is
# asked for here and not in pyproject's addopts, so the 291-file tree under
# reports/coverage/html is written once per coverage-* target rather than by
# every pytest invocation in the tree (each nox leg, each ad-hoc run).
# Pinned by tests/unit/test_coverage_html_placement.py.
coverage-python: dashboard ## Run the full Python suite (all tiers, pinned Python) and enforce the 96 gate (lines + branches); the browser (Playwright) suite runs first as its own process via the `dashboard` prerequisite — its coverage data is folded in via --cov-append. Requires lab VMs (+ `make browsers` once). JUnit XML lands in reports/junit/coverage-python/.
	$(call bed_acquire,coverage-python)
	$(call bed_reap)
	$(call module_guests) $(call bed_fail)
	@$(SAY) "pytest: all tiers, pinned Python (browser lane folded in)"
	@$(LEAK_DETECT) $(COVERAGE_TIMEOUT_CMD) uv run pytest -m "$(M_COVERAGE) and not serial_timing" -n $(COVERAGE_WORKERS) --cov-append --cov-fail-under=0 $(call junitxml,coverage-python) $(call bed_fail)
	@$(SAY) "pytest: serial_timing discriminators, -n0 (gate: $(COVERAGE_THRESHOLD)% lines+branches on the full fold)"
	@$(LEAK_DETECT) $(COVERAGE_TIMEOUT_CMD) uv run pytest -m "serial_timing and $(M_COVERAGE)" -n0 --cov-append --cov-fail-under=$(COVERAGE_THRESHOLD) --cov-report=html $(call junitxml,coverage-python-serial) $(call bed_fail)
	@$(SAY) "unit outliers, the ten slowest files (a report, never a gate; all of them: make unit-outliers)"
	@-$(call unit_outliers,--top 10)
	$(call bed_reap)
	$(call bed_release)

# The unit tree's slow tests (docs/contributing.md, "Where the test suite's time
# goes"), read from the last coverage-python leg's two JUnit XMLs (parallel and
# serial_timing); override UNIT_OUTLIERS_XML to read others. Every call is
# `-`-prefixed, so the report can never change a recipe's exit status.
UNIT_OUTLIERS_THRESHOLD ?= 1
UNIT_OUTLIERS_XML ?= $(JUNIT_DIR)/coverage-python/coverage-python.xml $(JUNIT_DIR)/coverage-python-serial/coverage-python-serial.xml
unit_outliers = uv run python scripts/junit_durations.py --outliers --threshold $(UNIT_OUTLIERS_THRESHOLD) $(1) $(UNIT_OUTLIERS_XML)

unit-outliers: ## (Quality) Report the unit tree's slow tests (>= UNIT_OUTLIERS_THRESHOLD s, default 1) from the last coverage-python JUnit XMLs, grouped by file, with the time distribution. A report, never a gate: it exits 0.
	@$(SAY) "unit outliers from $(UNIT_OUTLIERS_XML) (a report, never a gate)"
	@-$(call unit_outliers,)

# Every variable given on the command line, by name — whatever it is. The
# legs expand far more than the four gate variables (junitxml, LEAK_DETECT,
# TIMEOUT_CMD, LANE_TIMEOUT, BROWSER_WORKERS, …), so the honest rule is
# "any command-line variable makes the run not the declared gate", with an
# allowlist for the release's own knobs: the version it bumps to, and the
# import-budget approvals (they change what the delta accepts, never what
# `make coverage` gated). `release-preflight` refuses the others before the
# release runs anything; `gate-tip` refuses them too.
RELEASE_VARIABLES := BUMP NEW_VERSION
# Every variable whose $(origin) is `command line`, read from .VARIABLES at
# parse time — before a target-specific `export override` (release's and
# coverage's PYTEST_ADDOPTS) turns an origin into `override`, and unlike a split of
# $(MAKEOVERRIDES), which cuts a multi-word value
# (`PYTEST_ADDOPTS="-k x y=z"`) into a bogus second name. Reaches the
# recursive makes through MAKEFLAGS; an environment value never has this origin.
COMMAND_LINE_VARIABLES := $(sort $(foreach v,$(.VARIABLES),$(if $(filter command line,$(origin $(v))),$(v))))
RELEASE_OVERRIDES = $(foreach n,$(filter-out $(RELEASE_VARIABLES),$(COMMAND_LINE_VARIABLES)),--overridden $(n))

# `make coverage` builds the web assets the Python legs import (the two dist
# rules, first, so what the legs import is the build of this tree), then runs both
# language legs. An ambient PYTEST_ADDOPTS is cleared for them with a
# target-specific `export override` (inherited by every prerequisite; plain
# `export` would LOSE to `make coverage PYTEST_ADDOPTS=…` on the command line
# — measured), so an environment `-k`/`-m` cannot narrow the selection. A
# command-line PYTEST_ADDOPTS still rides MAKEFLAGS into the recursive makes
# (`$(MAKE) dashboard`), where it wins; `make release` refuses it before it runs
# anything (`release-preflight`). It leaves no record: a release always runs it.
# Wiring pinned by tests/unit/test_make_release_lanes.py.
coverage: export override PYTEST_ADDOPTS :=
coverage: $(DASHBOARD_DIST) $(COVAPP_DIST) coverage-python coverage-ts ## Run BOTH language coverage gates: coverage-python (full pytest, 96 floor over lines and branches) + coverage-ts (merged vitest+e2e floor). `make release` always runs it itself. The dashboard browser lane runs exactly once — coverage-python triggers it, and coverage-ts's artifact stamp sees it fresh.

coverage-unit: ## Run the unit level tier (tests/unit only; no testbed) with a coverage report (no gate — one tier can't meet the whole-repo floor). JUnit XML lands in reports/junit/coverage-unit/.
	@$(SAY) "pytest: tests/unit (no gate)"
	@$(LEAK_DETECT) $(TIMEOUT_CMD) uv run pytest tests/unit -m "not stability and not busybox and not conformance and not kmodcov and not release_proof and not host_record_generation and not serial_timing" $(call junitxml,coverage-unit)
	@$(LEAK_DETECT) $(TIMEOUT_CMD) uv run pytest tests/unit -m "serial_timing and not stability and not busybox and not conformance and not kmodcov and not release_proof and not host_record_generation" -n0 --cov-append --cov-report=html $(call junitxml,coverage-unit-serial)

coverage-integration: ## Run the unit + integration level tiers (tests/unit + tests/integration) with a coverage report (no gate). Requires the full lab. JUnit XML in reports/junit/coverage-integration/.
	$(call bed_acquire,coverage-integration)
	$(call bed_reap)
	@$(SAY) "pytest: tests/unit + tests/integration (no gate)"
	@$(LEAK_DETECT) $(TIMEOUT_CMD) uv run pytest tests/unit tests/integration -m "not stability and not busybox and not conformance and not kmodcov and not release_proof and not host_record_generation and not serial_timing" $(call junitxml,coverage-integration) $(call bed_fail)
	@$(LEAK_DETECT) $(TIMEOUT_CMD) uv run pytest tests/unit tests/integration -m "serial_timing and not stability and not busybox and not conformance and not kmodcov and not release_proof and not host_record_generation" -n0 --cov-append --cov-report=html $(call junitxml,coverage-integration-serial) $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

coverage-hostless: ## Run the no-testbed CI gate suite (tests/unit + no-VM e2e) and enforce the CI coverage gate. No VMs. JUnit XML lands in reports/junit/coverage-hostless/.
	@$(SAY) "pytest: hostless CI slice, no VMs"
	@$(LEAK_DETECT) $(TIMEOUT_CMD) uv run pytest tests/unit tests/e2e -m "$(M_HOSTLESS) and not serial_timing" --cov-fail-under=0 $(call junitxml,coverage-hostless)
	@$(SAY) "pytest: serial_timing discriminators, -n0 (gate: $(CI_COVERAGE_THRESHOLD)% lines+branches on the full fold)"
	@$(LEAK_DETECT) $(TIMEOUT_CMD) uv run pytest tests/unit tests/e2e -m "serial_timing and $(M_HOSTLESS)" -n0 --cov-append --cov-fail-under=$(CI_COVERAGE_THRESHOLD) --cov-report=html $(call junitxml,coverage-hostless-serial)

coverage-hostless-fold: ## CI's hostless floor: combine the primary's three instrumented nox legs' coverage data (HOSTLESS_FOLD_DIR/coverage-<session>-$(NOX_PRIMARY)/.coverage, exactly those three) and enforce CI_COVERAGE_THRESHOLD on the fold. Runs no tests; a missing leg fails by name. `make coverage-hostless` stays the by-hand floor. No VMs.
	@for f in $(HOSTLESS_FOLD_FILES); do test -f "$$f" || { echo "coverage-hostless-fold: missing $$f"; exit 1; }; done
	uv run coverage combine --keep $(HOSTLESS_FOLD_FILES)
	uv run coverage report --show-missing --fail-under=$(CI_COVERAGE_THRESHOLD)

collect-check: ## (Quality) Import every test module without running anything — the cheap half of what the pristine-runner lanes exist to catch (forgotten `git add`, a module that only imports because the dev tree has gitignored build artifacts). `--doctest-modules` is what makes collection IMPORT the non-test helpers under testpaths. No VMs.
	@$(SAY) "pytest: collect-only over the whole tree (imports, no execution)"
	@uv run pytest --collect-only -q -p no:randomly --no-cov --doctest-modules

check-vocabulary: ## (Quality) The vocabulary guard over every tracked file (the old project words are refused), uninstrumented and serial: exactly the test CI's hostless lane runs, seconds long. A working check; CI's `tests_hostless-3.10` decides a landing. No VMs.
	@$(SAY) "pytest: the vocabulary guard (no coverage, serial)"
	@uv run pytest tests/unit/test_vocabulary_guard.py --no-cov -n 0 -q -p no:cacheprovider

# The `|| { rc=$$?; if [ $$rc -eq 5 ] … }` shape: exit 5 (nothing collected)
# records the leg's name and the line succeeds; any other non-zero status is
# re-raised as itself, so make stops at that line and bed_fail releases the lease.
quick: ## (Dev) The scoped per-commit run: `make quick PATHS="<dirs or files>"` — those paths, uninstrumented, parallel plus the -n0 serial_timing twin. One leg selecting nothing is tolerated (and printed); both empty is red. `make gate-scope` prints the PATHS for your diff.
	@$(if $(and $(filter command line,$(origin PATHS)),$(PATHS)),true,$(error quick: PATHS is required on the command line (e.g. make quick PATHS="tests/unit/cli"); `make gate-scope` prints them for your diff))
	$(call bed_acquire,quick) $(QUICK_BED)
	$(call bed_reap) $(QUICK_BED)
	@mkdir -p $(JUNIT_DIR)/quick && rm -f $(QUICK_EMPTY) $(call bed_fail,$(QUICK_BED))
	$(call module_guests) --if-selected "$(M_QUICK)" $(QUICK_BED) $(call bed_fail,$(QUICK_BED))
	@$(SAY) "pytest: $(PATHS) (-n $(QUICK_WORKERS), no coverage)"
	@$(LEAK_DETECT) $(TIMEOUT_CMD) uv run pytest $(PATHS) -m "$(M_QUICK) and not serial_timing" --no-cov -n $(QUICK_WORKERS) $(call junitxml,quick) || { rc=$$?; if [ $$rc -eq 5 ]; then echo parallel >> $(QUICK_EMPTY); else ( exit $$rc ); fi; } $(call bed_fail,$(QUICK_BED))
	@$(SAY) "pytest: $(PATHS) serial_timing twin, -n0"
	@$(LEAK_DETECT) $(TIMEOUT_CMD) uv run pytest $(PATHS) -m "serial_timing and $(M_QUICK)" --no-cov -n0 $(call junitxml,quick-serial) || { rc=$$?; if [ $$rc -eq 5 ]; then echo serial >> $(QUICK_EMPTY); else ( exit $$rc ); fi; } $(call bed_fail,$(QUICK_BED))
	@if [ -e $(QUICK_EMPTY) ]; then $(SAY) "quick: the $$(tr '\n' ' ' < $(QUICK_EMPTY))leg selected no test"; [ "$$(wc -l < $(QUICK_EMPTY))" -lt 2 ] || { echo "quick: neither leg selected a test under PATHS='$(PATHS)'" >&2; false; }; fi $(call bed_fail,$(QUICK_BED))
	$(call bed_reap) $(QUICK_BED)
	$(call bed_release) $(QUICK_BED)

quick-guards: ## (Dev) The repository guards — the `interpreter_agnostic` family (build-file and lane census, API golden wiring, the script pins) over tests/unit, uninstrumented and parallel. The rider `make gate-scope` names for a src/, scripts/ or build-file change.
	@$(SAY) "pytest: the interpreter_agnostic family over tests/unit (-n $(QUICK_WORKERS), no coverage)"
	@$(LEAK_DETECT) $(TIMEOUT_CMD) uv run pytest tests/unit -m "interpreter_agnostic" --no-cov -n $(QUICK_WORKERS) $(call junitxml,quick-guards)

coverage-unix: ## Run the Unix-VM resource slice (incl. multi-hop) with a coverage report (no gate). Requires lab VMs. JUnit XML in reports/junit/coverage-unix/.
	$(call bed_acquire,coverage-unix)
	$(call bed_reap)
	$(call module_guests) $(call bed_fail)
	@$(SAY) "pytest: Unix-VM slice, incl. multi-hop (no gate)"
	@$(LEAK_DETECT) $(TIMEOUT_CMD) uv run pytest -m "$(M_UNIX) and not serial_timing" $(call junitxml,coverage-unix) $(call bed_fail)
	@$(LEAK_DETECT) $(TIMEOUT_CMD) uv run pytest -m "serial_timing and $(M_UNIX)" -n0 --cov-append --cov-report=html $(call junitxml,coverage-unix-serial) $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

coverage-embedded: ## Run the embedded (Zephyr) resource slice with a coverage report (no gate). Requires Vagrant lab up. JUnit XML in reports/junit/coverage-embedded/.
	$(call bed_acquire,coverage-embedded)
	$(call bed_reap)
	@$(SAY) "pytest: embedded/Zephyr slice (no gate)"
	@$(LEAK_DETECT) $(TIMEOUT_CMD) uv run pytest -m "$(M_EMBEDDED)" --cov-report=html $(call junitxml,coverage-embedded) $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

DASHBOARD_BROWSERS ?= chromium
# Browser-lane worker count. The suites are parallel-safe by construction
# (port=0 servers, pid+uuid coverage dumps — see the policy block in
# tests/e2e/conftest.py); the historical -n 1 pin was a RAM policy from the
# 3GB-dev-VM era, so the gate keys on the actual scarce resources: 2 workers
# when the host has >=2 CPUs AND >=6GiB physical RAM, else the serial
# fallback. Measured on the 8GB dev VM: 75 tests 51.5s -> 28.9s (1.8x);
# -n 3 adds nothing because test_review_shell alone is the wall-clock floor
# (per-FILE groups cannot split a module). Override with BROWSER_WORKERS=N.
BROWSER_WORKERS ?= $(shell if [ "$$(nproc)" -ge 2 ] && [ "$$(awk '/MemTotal/ {print $$2}' /proc/meminfo)" -ge 6291456 ]; then echo 2; else echo 1; fi)
# Sharding env must accompany >1 worker: without OTTO_BROWSER_SHARD=1 the
# suites share one serial xdist group and extra workers would sit idle.
# Recursive (=), not :=, so a command-line BROWSER_WORKERS override flows in.
BROWSER_SHARD_ENV = $(if $(filter-out 1,$(BROWSER_WORKERS)),OTTO_BROWSER_SHARD=1,)
# The bed half of `make coverage`'s selection, $(M_COVERAGE_BED) (#797; the
# partition note is at the variable). Uninstrumented like `quick` (`--no-cov` stops pytest-cov before the tracer
# starts, so pyproject's --cov addopts are inert, and the otto subprocesses
# the e2e tests launch start none either, since the harness passes
# COVERAGE_PROCESS_START only from a measuring process, #1689): this lane is a pass/fail gate
# for a src-leaf tip, never a floor — `make
# coverage` stays the release certificate. $(COVAPP_DIST) is a prerequisite
# because tests/e2e/cov's integration-marked SPA test asserts on the copied
# covapp bundle only when it is built: without it the test passes vacuously,
# and `make coverage` builds it (its own prerequisite). Make skips the build
# when the bundle is current, so it costs nothing on a built tree. The rule
# sits below the dist variables on purpose: Make expands a rule's
# prerequisites when it reads the rule, so a variable defined later is empty
# there (tests/unit/test_lane_invariants.py pins the order for every rule).
coverage-bed: $(COVAPP_DIST) ## Run the bed half of `make coverage`'s selection (tests/integration and the e2e tests marked integration or embedded), uninstrumented, pass/fail: no floor: the whole selection in one run; its parts are `coverage-bed-unix`, `coverage-bed-modules` and `coverage-bed-guests`; all three are hosted (GitHub's `bed` check runs them). A local run requires lab VMs. JUnit XML in reports/junit/coverage-bed/ and reports/junit/coverage-bed-serial/.
	$(call bed_acquire,coverage-bed)
	$(call bed_reap)
	$(call module_guests) $(call bed_fail)
	@$(SAY) "pytest: the bed half of the coverage selection (-n $(COVERAGE_WORKERS), no coverage)"
	@$(LEAK_DETECT) $(TIMEOUT_CMD) uv run pytest -m "$(M_COVERAGE_BED) and not serial_timing" -n $(COVERAGE_WORKERS) --no-cov $(call junitxml,coverage-bed) $(call bed_fail)
	@$(SAY) "pytest: serial_timing twin, -n0"
	@$(LEAK_DETECT) $(TIMEOUT_CMD) uv run pytest -m "serial_timing and $(M_COVERAGE_BED)" -n0 --no-cov $(call junitxml,coverage-bed-serial) $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

# The parts (#1769; the selection note is at M_COVERAGE_BED_UNIX). Each is a lane of
# its own, so a bed with only test1-3 can run the unix part. Each keeps the whole
# lane's shape: the covapp prerequisite (any part may hold the SPA test), its own lease
# and reap, a parallel leg and, but for the modules part, its -n0 serial_timing twin.
# The unix part touches only the unix lab's hosts, so it takes `bed_acquire_lab` and
# BED_LABS=unix (or any view holding unix) serves it. The modules part loads kernel
# modules in the module guests of the lab `modules`, which `make module-guests` starts, so its
# lab is MODULES_LAB (above). No module
# test is `serial_timing`, so the modules part runs one leg, which names no serial_timing
# at all (a -n0 twin would select nothing and exit 5);
# tests/unit/test_lane_invariants.py fails the day a module test carries the mark.
coverage-bed-unix: $(COVAPP_DIST) ## The unix part of `coverage-bed` (#1769): the bed-half tests that reach only test1, test2 and test3 and load no kernel module, which a bed with only those hosts serves (BED_LABS=unix). Uninstrumented, pass/fail. Hosted: GitHub's `bed` check runs it; a local run (`make gate-tip LOCAL_LANES=...` or by hand) needs lab VMs. JUnit XML in reports/junit/coverage-bed-unix/ and reports/junit/coverage-bed-unix-serial/.
	$(call bed_acquire_lab,coverage-bed-unix,unix)
	$(call bed_reap)
	@$(SAY) "pytest: the unix part of the bed selection (-n $(COVERAGE_WORKERS), no coverage)"
	@$(LEAK_DETECT) $(TIMEOUT_CMD) uv run pytest -m "$(M_COVERAGE_BED_UNIX) and not serial_timing" -n $(COVERAGE_WORKERS) --no-cov $(call junitxml,coverage-bed-unix) $(call bed_fail)
	@$(SAY) "pytest: serial_timing twin, -n0"
	@$(LEAK_DETECT) $(TIMEOUT_CMD) uv run pytest -m "serial_timing and $(M_COVERAGE_BED_UNIX)" -n0 --no-cov $(call junitxml,coverage-bed-unix-serial) $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

coverage-bed-modules: $(COVAPP_DIST) ## The modules part of `coverage-bed` (#1769): the bed-half tests marked `bed_modules`, which load a kernel module on a host. Uninstrumented, pass/fail. Hosted: GitHub's `bed` check runs it on the two module guests (BED_LABS=modules); a local run starts them (`make module-guests`) behind test1 and test2 (lab VMs). JUnit XML in reports/junit/coverage-bed-modules/.
	$(call bed_acquire_lab,coverage-bed-modules,$(MODULES_LAB))
	$(call bed_reap)
	$(call module_guests) $(call bed_fail)
	@$(SAY) "pytest: the modules part of the bed selection (-n $(COVERAGE_WORKERS), no coverage)"
	@$(LEAK_DETECT) $(TIMEOUT_CMD) uv run pytest -m "$(M_COVERAGE_BED_MODULES)" -n $(COVERAGE_WORKERS) --no-cov $(call junitxml,coverage-bed-modules) $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

coverage-bed-guests: $(COVAPP_DIST) ## The guests part of `coverage-bed` (#1769): the bed-half tests marked `embedded` or `bed_guests` (the Zephyr boards, the BusyBox guests, test4, ubu2404), which a view holding the unix, busybox, embedded and chaos labs serves. Uninstrumented, pass/fail. Hosted: GitHub's `bed` check runs it; a local run needs lab VMs. JUnit XML in reports/junit/coverage-bed-guests/ and reports/junit/coverage-bed-guests-serial/.
	$(call bed_acquire_lab,coverage-bed-guests,$(GUESTS_LABS))
	$(call bed_reap)
	@$(SAY) "pytest: the guests part of the bed selection (-n $(COVERAGE_WORKERS), no coverage)"
	@$(LEAK_DETECT) $(TIMEOUT_CMD) uv run pytest -m "$(M_COVERAGE_BED_GUESTS) and not serial_timing" -n $(COVERAGE_WORKERS) --no-cov $(call junitxml,coverage-bed-guests) $(call bed_fail)
	@$(SAY) "pytest: serial_timing twin, -n0"
	@$(LEAK_DETECT) $(TIMEOUT_CMD) uv run pytest -m "serial_timing and $(M_COVERAGE_BED_GUESTS)" -n0 --no-cov $(call junitxml,coverage-bed-guests-serial) $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

# Merged-TS-coverage inputs. The browser lane (dashboard) dumps raw Chromium
# V8 coverage (tests/_fixtures/_ts_coverage.py); its recipe touches the raw
# stamp. The istanbul artifact is source-stamped like DASHBOARD_DIST: a cold
# or stale `make coverage-ts` re-runs the (chromium) browser lane itself —
# honest, if heavy; the fast no-coverage loop is `make test-ts`. The stamp rule
# calls `$(MAKE) dashboard` for the same reason DASHBOARD_DIST calls
# `$(MAKE) web` (see its note above): `dashboard` is a .PHONY orchestrator, so
# it cannot be a plain freshness-gated prerequisite without re-running on every
# invocation. Same `make -n` caveat as DASHBOARD_DIST — the `$(MAKE)` line runs
# even under -n, but -n rides through MAKEFLAGS so the child `dashboard` also
# dry-runs and executes nothing. That safety holds only while this recipe stays
# a lone `$(MAKE)` line: do NOT chain another shell command onto it (the release
# warning above is the cautionary tale), and do not run this under `make -j`.
TS_E2E_RAW_STAMP := reports/ts-e2e-cov/raw/.stamp
TS_E2E_COV := reports/ts-e2e-cov/istanbul/coverage-final.json
# The two browser suites' own files, plus the shared tests/_fixtures/ modules
# they import (the harness, guard, fake collector, fixture-report builder, and
# the CDP-coverage collector) — editing any of these changes what the browser
# lane exercises, so the raw-coverage stamp must depend on them too.
BROWSER_TEST_SRCS := $(shell find tests/e2e/monitor/dashboard tests/e2e/cov/report_browser -name '*.py') \
                     tests/_fixtures/_ts_coverage.py       \
                     tests/_fixtures/_browser_guard.py      \
                     tests/_fixtures/_dashboard_harness.py  \
                     tests/_fixtures/_fake_collector.py     \
                     tests/_fixtures/_report_fixture.py

$(TS_E2E_RAW_STAMP): $(WEB_SRCS) $(BROWSER_TEST_SRCS)
	@$(MAKE) dashboard

$(TS_E2E_COV): $(TS_E2E_RAW_STAMP) $(WEB_NODE_MODULES) web/scripts/e2e_coverage_report.mjs
	@$(SAY) "merging raw V8 browser coverage → istanbul"
	@scripts/build_web_no_warnings.sh e2e:coverage-report

# The `-m "browser and not soak"` below MUST match noxfile.py's
# DASHBOARD_MARKER_EXPR (the `dashboard` session's marker, which is what
# CI's `dashboard-e2e` job actually runs via `uv run nox -k <browser>` — NOT
# this target). See that constant's comment for why the two can't share one
# literal source and for the concrete incident (soak ran on every push, on
# every engine, until nox's expression was brought back in line with this
# one) that makes keeping them in step worth a standing comment. If this
# expression changes, change noxfile.py's too. The same goes for
# `--output reports/playwright` here and in `dashboard-soak`: noxfile.py's
# PLAYWRIGHT_OUTPUT_DIR, which CI's failure-artifact upload reads.
dashboard: $(DASHBOARD_DIST) $(COVAPP_DIST) ## Run the browser e2e suites (monitor dashboard + coverage report) on DASHBOARD_BROWSERS (default: chromium — feeds `coverage`). Full matrix: `make dashboard-all`. Needs `make browsers` once; (re)builds web/'s dist bundles when missing or older than web/src/ (see `make web`). Excludes `soak` (see `dashboard-soak`) — minutes of pushing, not a per-task gate.
	@$(SAY) "playwright e2e: $(DASHBOARD_BROWSERS) — $(BROWSER_WORKERS) worker(s)"
	@rm -rf reports/ts-e2e-cov/raw
# OTTO_TS_COVERAGE arms the browser suites' CDP V8-coverage collection
# (tests/_fixtures/_ts_coverage.py). Only make sets it, so ad-hoc or `nox`
# runs of these suites don't append raw dumps outside this recipe's rm+stamp
# protocol — which would let `make coverage-ts` merge in a browser run make
# never scheduled.
	@$(BROWSER_SHARD_ENV) OTTO_TS_COVERAGE=1 $(TIMEOUT_CMD) uv run pytest tests/e2e/monitor/dashboard tests/e2e/cov/report_browser -m "browser and not soak" $(foreach b,$(DASHBOARD_BROWSERS),--browser $(b)) -n $(BROWSER_WORKERS) --cov-report= --screenshot only-on-failure --output reports/playwright $(call junitxml,dashboard)
	@mkdir -p reports/ts-e2e-cov/raw && touch $(TS_E2E_RAW_STAMP)

dashboard-all: ## Run the dashboard e2e on ALL engines (Chromium + Firefox + WebKit) by hand; CI's dashboard-e2e jobs run every engine and the release trusts them (the leg is named in scripts/release_stages.py). Needs `make browsers` once.
	@$(MAKE) dashboard DASHBOARD_BROWSERS="chromium firefox webkit"

# --browser chromium is intentionally hardcoded, not DASHBOARD_BROWSERS:
# measured directly, the soak passes on Chromium in ~15s but WebKit's main
# thread can't answer a single DOM read within Playwright's 60s action
# timeout under the ~180k-point SSE firehose (see test_replay_soak.py's
# module docstring for the measurement). The test itself now skips loudly
# on any non-chromium `browser_name`, so this flag is belt-and-suspenders,
# not the only guard.
# -n0, not -n 1: the lane's only test is a serial_timing discriminator (it
# bounds a DOM read's elapsed time), and the root conftest fails any such test
# that lands in an xdist worker — `-n 1` is one worker, not no workers. The
# usual exclusion+serial-leg pairing does not fit a single-test lane: the
# non-serial leg would select nothing and pytest would exit 5. This lane was
# already serial by intent, as the SAY line says; now it is serial in fact.
dashboard-soak: $(DASHBOARD_DIST) ## Run the dashboard replay soak (Tier-3, `soak`-marked; NOT part of `make dashboard`/`make coverage`) — drives FakeCollector at max rate in-process, no VM. Chromium only (see comment above). JUnit XML lands in reports/junit/dashboard-soak/.
	@$(SAY) "playwright soak: SSE replay (chromium, serial, no coverage)"
	@$(TIMEOUT_CMD) uv run pytest tests/e2e/monitor/dashboard/test_replay_soak.py -m "browser and soak" --browser chromium -n0 --no-cov --screenshot only-on-failure --output reports/playwright $(call junitxml,dashboard-soak)

# The BusyBox artifact tier's opt-in lane, and the only place `-m busybox` is
# selected — every catch-all excludes it (see the note above M_HOSTLESS). It
# needs the network on a cold cache and an interpreter for x86 userland
# (native on x86_64; qemu-user-static with binfmt elsewhere). Deliberately NOT
# a `coverage` prerequisite the way `dashboard` is: an upstream outage must
# not be able to red the per-task gate.
#
# ARTIFACTS ONLY, AND THAT IS THE WHOLE SCOPE NOW. What otto DOES to a BusyBox
# userland is measured on five live QEMU guests — `tests/integration/busybox_bed/`
# plus the busybox rows the generic host, transfer, stability and chaos suites
# carry — which ride `make coverage-unix`, `make stability-unix` and `make chaos`
# with every other first-party OS. What is left here is what needs no device:
# each pinned artifact still hashing to its committed SHA-256 and announcing
# the version it is filed under, and the argv spellings
# `src/otto/host/userland.py` probes for (`timeout`, `base64`, `stat`, `wc`,
# `nc`) measured per build. Same bytes the bed's guest images are built from
# (`scripts/build_busybox_guest_images.py`), which is why this lane still
# guards the bed even though it never touches it.
busybox: busybox-preflight ## Run the BusyBox artifact tier (`busybox`-marked; excluded from every default lane): SHA-256 pin + version-banner integrity and argv-level applet contracts, against the five pinned binaries the bed's guests are built from. Behaviour on a BusyBox userland is the live bed's, not this lane's. Fetches into ~/.cache/otto/busybox on a cold cache (override with OTTO_BUSYBOX_CACHE) from the ci-assets-busybox-1 release mirror, busybox.net behind it — or from busybox.net alone under OTTO_BUSYBOX_SOURCE=upstream, which is how nightly's `busybox-upstream-drift` job notices upstream rebuilding an artifact (nightly, not CI: drift cannot change a pinned byte, so it opens an issue rather than reddening a push); needs qemu-user-static registered on non-x86_64. JUnit XML lands in reports/junit/busybox/.
	@$(SAY) "pytest: BusyBox artifact tier (fetches + verifies real binaries)"
	@$(TIMEOUT_CMD) uv run pytest -m "busybox" --no-cov $(call junitxml,busybox)

# One probe, before the lane commits to anything. On a warm cache this opens
# no socket at all (it is five `stat` calls); on a cold one it fetches exactly
# ONE artifact to prove the source answers. That asymmetry is the point: the
# condition worth failing on is whether ANY host in the source order answers
# (the release mirror, busybox.net behind it), which is a property of the
# source and not of any one of the five entries, so paying the
# per-artifact retry budget five times to learn it once is pure latency. It
# also puts the failure BEFORE pytest starts, so the reader gets the priming
# instructions instead of them arriving under a collection banner.
#
# A prerequisite of `busybox` and of NOTHING ELSE. Inside a pytest run the
# same probe fires from `busybox_binary` itself, at the first fetch a test
# actually makes (tests/_fixtures/busybox.py), so the hermetic conformance
# cells are covered from inside the run and a run that fetches nothing reaches
# nothing (issue #264); wiring this target into a default lane would put a
# public mirror on the gate's critical path, which is issue #261.
busybox-preflight: ## Prove the BusyBox artifact source is reachable, or that the cache is already warm, before a lane commits to it. No-op (and no network) on a warm cache.
	@uv run python -c "from tests._fixtures.busybox import preflight; preflight()"

# Priming, split out from the lane above because the two need different
# things: this needs the NETWORK and no interpreter, `make busybox` needs an
# interpreter and (on a warm cache) no network. Separating them is what makes
# an air-gapped or offline-CI setup possible at all — prime on a networked box,
# copy ~/.cache/otto/busybox across (or point OTTO_BUSYBOX_CACHE at a shared
# dir), and the tier then runs with no egress. It is also the target the
# fixture's own fetch-failure message tells the reader to run, which
# tests/unit/host/test_busybox_artifacts.py pins against this line.
busybox-cache: ## Fetch + verify the BusyBox test artifacts into the local cache (~/.cache/otto/busybox, or OTTO_BUSYBOX_CACHE). Network required; no interpreter needed, so it works on any arch.
	@$(SAY) "priming the BusyBox artifact cache (release mirror first, busybox.net behind it)"
	@uv run python -c "from tests._fixtures.busybox import BUSYBOX_MATRIX, busybox_binary; [print(busybox_binary(r)) for r in BUSYBOX_MATRIX]"

# UPSTREAM DRIFT DETECTION, the one target that reads busybox.net's own bytes
# rather than the ci-assets-busybox-1 mirror — because a mirror in front of it
# would answer "still matches" about bytes upstream no longer serves. Forces
# the source policy, sweeps EVERY pin (not one probe the way `busybox-preflight`
# does — drift is a property of each FILE, reachability of the SOURCE), and
# downloads to a throwaway dir so nothing it fetches can reach the cache.
#
# NIGHTLY, never a push gate: upstream drift cannot change a byte this repo
# tests or ships, so it is monitoring, and monitoring enforced as a merge gate
# fails when a third party is down rather than when the change is bad. Exits 0
# on an unreachable upstream (a warning, not a failure) and non-zero only on a
# pin mismatch. tests/unit/host/test_busybox_artifacts.py pins all of it.
busybox-drift: ## Ask busybox.net whether it still serves the bytes busybox_pins.json was taken from. Network required; nightly's `busybox-upstream-drift` job runs this. Warns on an unreachable upstream, fails only on a pin mismatch.
	@OTTO_BUSYBOX_SOURCE=upstream uv run python scripts/check_busybox_upstream_drift.py

# The host-contract conformance suite's opt-in lane, and the only one CI runs
# — every catch-all excludes `-m conformance` (see the note above M_HOSTLESS),
# and the only other lane that selects it positively is `conformance-bed`
# below. Excluding a tier everywhere and running it nowhere is not an
# exclusion, it is a deletion, so this target is the other half of that change.
# Path-less on purpose: `-m conformance` reaches the tree through `testpaths`,
# which is the invocation shape the pyproject entry exists for.
#
# HERMETIC VENUE by default, and this target sets nothing to choose it — no
# lab, no VMs. The cells it builds are the runner's own userland, a throwaway
# non-root sshd on 127.0.0.1, and the five pinned BusyBox artifacts run as
# local subprocesses (`tests/conformance/_cells.py`). `OTTO_CONFORMANCE_BED=1`
# selects the bed venue instead — `make conformance-bed` below, which is the
# only lane that sets it.
#
# `and not conformance_bed` is what keeps that promise TRUE for the one kind of
# test in that tree the venue knob does not govern: the bed openers' witness
# (`tests/conformance/test_bed_opener_witness.py`) opens a real lab VM over ssh
# on every run, because an opener whose only check was a probe someone deleted
# is the defect it exists to prevent. This job runs nightly in CI with no lab
# attached, so selecting that test here would make it red for the one reason
# that says nothing about otto. The `conformance` marker keeps that test out of
# every DEFAULT gate; this clause keeps it out of the HERMETIC one.
#
# SAMPLED, not exhaustive: each run draws OTTO_CONFORMANCE_CELLS cells
# (default 8, `all` for the whole space) off pytest-randomly's session seed and
# logs both the draw and the space it came from. Reproduce a failing run with
# the `--randomly-seed=N` printed in its own header — the draw is a pure
# function of that number (`tests/conformance/_sample.py`).
conformance: ## Run the host-contract conformance suite (`conformance`-marked; excluded from every default lane): otto's shared exec/transfer/timeout contracts, asserted against a seeded sample of the (host, term, transfer) cells the HERMETIC venue can build here (OTTO_CONFORMANCE_CELLS=N|all, default 8) — no lab needed. JUnit XML lands in reports/junit/conformance/.
	@$(SAY) "pytest: host-contract conformance, hermetic venue"
	@OTTO_CONFORMANCE_BED= OTTO_CONFORMANCE_PART= OTTO_CONFORMANCE_RUN= \
	    $(TIMEOUT_CMD) uv run pytest -m "conformance and not conformance_bed" --no-cov $(call junitxml,conformance)

# The SAME suite against the REAL bed, and the venue knob is the whole
# difference: `OTTO_CONFORMANCE_BED=1` makes `resolve_space()` build its cells
# from the bed's own lab data instead of a loopback sshd and five local
# BusyBox artifacts (`tests/conformance/_bed.py`). Same contracts, same
# assertions, different far side.
#
# A SEPARATE TARGET AND NOT A FLAG ON `conformance`, because that name already
# means something in two places that have no lab: nightly's
# `conformance-hermetic` job, and `--help`'s promise of "no lab needed".
# Overloading it would make one name mean "hermetic" in CI and "needs this dev
# VM's bed" locally, and the failure mode of getting that wrong is a CI job
# that reaches for hardware it cannot see.
#
# DEV VM ONLY. This drives real hosts over a hop: Linux VMs, five BusyBox
# guests over telnet, and Zephyr guests whose consoles serve exactly ONE
# client. Nothing in CI runs it and nothing should — G11c's assertion that CI
# runs "the conformance lane" is satisfied by the hermetic one above, which is
# why this target's absence from every workflow is not a gap.
#
# EXHAUSTIVE BY DEFAULT, which is the opposite of the hermetic lane and is a
# deliberate difference rather than an oversight. The hermetic space is 8
# cells and the default budget is 8, so `make conformance` is exhaustive by
# arithmetic; the bed space is 49, so the same budget would measure one cell
# in six and this lane's whole claim is the CROSSING — the same contract over
# every (term, transfer) a host's menus permit, which is the one thing
# `tests/integration/host/` does not cover. Narrow it deliberately when
# iterating: `make conformance-bed CONFORMANCE_CELLS=8` samples off the
# session seed exactly as the hermetic lane does.
#
# ITS OWN WALL-CLOCK CAP, stated rather than inherited: 657 items reach real hardware here, the seven single-client
# console cells serialize against each other through
# `tests/conformance/_console_safety.py`'s exclusive lock, the BusyBox cells
# serialize against each other on that module's family lock, and the
# integration tree measured full one-group bed serialization at >450s.
# LANE_TIMEOUT is the cap for lanes whose slowest leg is a local VM; this
# one is not that lane.
#
# The item count was 284 until the support matrix's POSITIVE CONTROLS landed
# beside the contracts (one per surface, parametrized over the same cells), and
# the cap did NOT need raising with it: measured 2026-08-24 at start load 0.81,
# the whole 565-item lane was 91.65s -- the added items are mostly one or two
# extra commands on a session that was being opened anyway. Re-measured
# 2026-09-02 with the BusyBox family lock in place (`aa957c5d`): 657 items,
# 105.87s -- 14s over the 2026-08-24 figure, from the 92 added items and the
# new serialization together; nowhere near this cap.
#
# RAISED FROM 1200s TO 1500s on 2026-11-20. The lane had grown to 1509 items
# and four clean runs that day took 980 s, 1049 s, 1083 s and 1092 s: within
# two minutes of the old cap, so a slow guest would have ended a healthy run
# as a timeout (exit 124) with no failing test behind it.
#
# Re-measured 2026-11-24 with the netcat rung contract folded in
# (`tests/conformance/test_nc_rung_contract.py`, 66 items): 1577 items, pytest
# 991 s, the whole lane 1055 s.
#
# RAISED FROM 1500s TO 1650s when the netcat contract grew to every
# implementation and strategy on every netcat host (1650 items, 24 of them on
# the emulated Ubuntu 24.04 guest, where each session open costs 8 to 17 s).
# Three clean runs of the whole lane took 1377 s, 1296 s and 1290 s: the
# slowest was within about two minutes of the old cap. The step is 150 s over
# 1500 s for each started 150 s the slowest run is past 1350 s;
# tests/unit/test_declared_harness_bounds.py holds the floor.
#
# RAISED FROM 1650s TO 2250s on 2026-12-11, by that same step, with the frame
# contracts and the proxied-login leg folded in (2228 items). The whole lane
# took 1788 s on a quiet machine, 1980 s beside another session's emulated
# kernel build and 2083 s beside two other sessions' work, which is how a
# gate usually runs it; the slowest is the one the step is taken from. The four frame contracts are about 460 of
# the lane's 6900 worker-seconds, some two minutes of its wall time: the rest
# of the growth since the last raise came with the contracts that landed in
# between.
#
# RAISED FROM 2250s TO 2550s on 2026-12-13, by that same step taken twice,
# with the path contracts folded in (2586 items). On a quiet machine the whole
# lane took 2212 s and then 2311 s, the second 61 s past the old cap; no run
# beside other sessions' work has been measured with them yet. The two path
# modules are about 450 s of the lane at three workers: six contracts and six
# controls on 27 cells, each one a handful of transfers and a command per read.
#
# HELD AT 2550s on 2026-12-14 with the answer contracts folded in (2788 items):
# the whole lane took 2369 s on a quiet machine, which that same step still
# puts at 2550 s. The five answer modules are about 140 s of the lane at three
# workers.
#
# RAISED FROM 2550s TO 2700s on 2026-12-18, by that same step, with the
# failure contracts and the identity contract for commands folded in (2874
# items): pytest took 2481 s on a quiet machine. The identity module is about
# 630 s run on its own with one worker: it opens a setup session beside the
# judged one on every proxied leg and places and removes a file for each
# owner a denial is judged against, and one for root.
#
# RAISED FROM 2700s TO 2850s on 2026-12-19, by that same step, with the
# identity contract for login folded in (2930 items): pytest took 2600 s on a
# quiet machine. The login module is about 110 s run on its own with three
# workers: every login is a pseudo-terminal session, and a console login is
# followed by a reset of the line.
#
# RAISED FROM 2850s TO 3150s on 2026-12-20, by that same step, with the
# identity contract for transfers folded in (2982 items). The lane's pytest
# run was last measured at 2629 s without it, and the transfer module takes
# about 220 s run on its own with three workers, which puts the lane at about
# 2850 s: every denial is proved by repeating the transfer once the place is
# opened, with the place read before and after.
#
# RAISED FROM 3150s TO 3450s on 2026-12-20, by that same step, with the
# transfer contract's ftp cells and its own-credential leg folded in (3024
# items: the lane's 3006 and the nine ftp cells' item and control). The
# lane's pytest run was last measured at 2935 s without them, and the
# transfer module now takes 418 s run on its own with three workers on a
# quiet machine, against 303 s before, which puts the lane at about 3050 s:
# every ftp cell over ssh or telnet asks each user it names, the login, and
# its legs (three where its guest declares the proxy user the chained leg
# passes through, two on test4, none on the console cell), and every refused
# put is proved to have changed nothing.
#
# RAISED FROM 3450s TO 3750s on 2026-12-21, by that same step, with the put
# placement contract folded in (3120 items: the lane's 3024 and the 48 bed
# unix cells' item and control). The lane's pytest run was last measured at
# 2987 s without it, and the placement module takes about 196 s run on its
# own with three workers, which puts the lane at about 3185 s: every put is
# read as root before and after, and a running program is started, proved,
# stopped and proved gone. At 3450s the margin above that fell to 265 s,
# under the 295 s spread this lane has measured between a quiet machine and a
# shared one, so the cap moved; the floor stays where its rule puts it.
#
# RAISED FROM 3750s TO 4500s on 2027-01-01, with each conformance item asking
# for one route (4408 items): pytest took 4085 s with three workers on a quiet
# machine. A login, a leg or a terminal value that shared an item with others
# is now an item with its own session and its own control. 4500 s leaves 415 s
# above that run, more than the 295 s spread named above.
CONFORMANCE_CELLS ?= all
CONFORMANCE_BED_TIMEOUT := 4500s
MATRIX_CANDIDATE := reports/.support-matrix-candidate.json
# Where the suite writes its records by default. The lane empties it first: a record is named
# by what it measured, so one an earlier tree's item left would be folded beside this run's.
CONFORMANCE_OBSERVATIONS := reports/conformance-observations
# A VERIFY LANE: it folds the run into $(MATRIX_CANDIDATE), judges that against
# the committed matrix (a downgrade fails the lane) and leaves schemas/ alone;
# `make release-matrix` copies the judged candidate over the matrix. The fold
# STILL RUNS WHEN THE LANE IS RED: a contract that failed on a real guest is
# exactly what the matrix should publish, and a fold that only ran after a green
# lane could never record a `measured-broken`. The lane's own exit status
# still wins. The lane takes the bed lease, reaps and drives the real bed:
# do not dry-run it. THE WHOLE LANE IS NEVER A PART: it sets the part, the run id and the
# directory EMPTY (unset, and the records go to the default directory the fold reads), so an
# exported value cannot turn the certifying run into a partial one; CONFORMANCE_CELLS stays
# the by-hand sampling knob, and `release-matrix` forces it to `all` and empties PYTEST_ADDOPTS.
conformance-bed: ## Run the host-contract conformance suite against the REAL BED (dev VM only; needs the lab VMs and the Zephyr guests): the same exec/transfer/timeout contracts as `make conformance`, crossed over every (term, transfer) each bed host's menus permit. Exhaustive by default; CONFORMANCE_CELLS=N samples N cells off the session seed instead. Verifies against the committed matrix and leaves the tree clean: it folds what it measured into the candidate reports/.support-matrix-candidate.json and a downgrade fails the lane; `make release-matrix` copies the judged candidate over the matrix. The whole selection in one run; its parts are `conformance-bed-unix` and `conformance-bed-guests`, both hosted (GitHub's `bed` check runs them; the tip does not run this, the release and a run by hand do). JUnit XML lands in reports/junit/conformance-bed/.
	$(call bed_acquire,conformance-bed)
	$(call bed_reap)
	@$(SAY) "pytest: host-contract conformance, BED venue (real lab hosts, cells=$(CONFORMANCE_CELLS))"
	@rm -rf $(CONFORMANCE_OBSERVATIONS) $(call bed_fail)
	@OTTO_CONFORMANCE_BED=1 OTTO_CONFORMANCE_CELLS=$(CONFORMANCE_CELLS) \
	    OTTO_CONFORMANCE_PART= OTTO_CONFORMANCE_RUN= OTTO_CONFORMANCE_OBSERVATIONS= \
	    timeout $(TIMEOUT_FLAGS) $(CONFORMANCE_BED_TIMEOUT) \
	    uv run pytest -m "conformance" --no-cov $(call junitxml,conformance-bed); \
	  lane=$$?; $(call verify_matrix,schemas/support_matrix.json,scripts.collate_support_matrix,$(MATRIX_CANDIDATE),--against origin/main); verify=$$?; \
	  rc=$$lane; [ $$rc -ne 0 ] || rc=$$verify; ( exit $$rc ) $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

# THE TWO PARTS of `conformance-bed` (#1047): the unix part is for a bed with only test1,
# test2 and test3, and the guests part is the rest; docs/contributing.md, "The parts of
# `conformance-bed`", says what a part owns and how it is judged. `make conformance-bed` stays
# the whole selection in one run: the gate's lane until a part is held back, and the release's.
#
# THE PART, THE BUDGET, THE RUN AND AN EMPTY PYTEST_ADDOPTS ARE SET HERE and not read from the
# caller: a part that sampled, or that an exported `-k` narrowed, would read every item it did
# not run as lost. Each run writes into a NEW directory named by its run id (mkdir, not
# mkdir -p, so one that exists is refused) and the judge reads only that directory. The judge
# reads the committed matrix and writes nothing. A green judge removes the directory; a red
# one keeps it and names it. $(1) is the part. The judge STILL RUNS WHEN THE LANE IS RED, as
# `conformance-bed`'s fold does, and the lane's own status wins.
CONFORMANCE_PART_DIR := reports/conformance-part-observations
conformance_part = run=$$(date -u +%Y%m%dT%H%M%SZ)-$$$$; dir=$(CONFORMANCE_PART_DIR)/$(1)-$$run; \
	  mkdir -p $(CONFORMANCE_PART_DIR) && mkdir $$dir && \
	  OTTO_CONFORMANCE_BED=1 OTTO_CONFORMANCE_CELLS=all OTTO_CONFORMANCE_PART=$(1) \
	    OTTO_CONFORMANCE_RUN=$$run OTTO_CONFORMANCE_OBSERVATIONS=$$dir PYTEST_ADDOPTS= \
	    timeout $(TIMEOUT_FLAGS) $(CONFORMANCE_BED_TIMEOUT) \
	    uv run pytest -m "conformance" --no-cov $(call junitxml,conformance-bed-$(1)); \
	  lane=$$?; \
	  uv run python -m scripts.collate_support_matrix --records $$dir --part $(1) --run-id $$run; verify=$$?; \
	  rc=$$lane; [ $$rc -ne 0 ] || rc=$$verify; \
	  if [ $$rc -eq 0 ]; then rm -rf $$dir; else echo "conformance-bed-$(1): run $$run is red; its records are kept in $$dir"; fi; \
	  ( exit $$rc )

conformance-bed-unix: ## The unix part of `conformance-bed` (#1047): the items of test1, test2 and test3 (cells, the containers on them, their netcat cells, and the controls and the test2 opener witness that have no cell), which a bed with only those hosts serves (BED_LABS=unix). Exhaustive whatever CONFORMANCE_CELLS says. Judged on its own against the committed matrix, read-only (docs/contributing.md, The parts of conformance-bed). Hosted: GitHub's `bed` check runs it; a local run needs lab VMs. JUnit XML lands in reports/junit/conformance-bed-unix/.
	$(call bed_acquire_lab,conformance-bed-unix,unix)
	$(call bed_reap)
	@$(SAY) "pytest: host-contract conformance, BED venue, the unix part (real lab hosts)"
	@$(call conformance_part,unix) $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

conformance-bed-guests: ## The guests part of `conformance-bed` (#1047): every other item (the Zephyr boards, the BusyBox guests, test4 and ubu2404, the netcat cells of those, and the BusyBox opener witness), which a view holding the unix, busybox, embedded and chaos labs serves. Exhaustive whatever CONFORMANCE_CELLS says. Judged on its own against the committed matrix, read-only (docs/contributing.md, The parts of conformance-bed). Hosted: GitHub's `bed` check runs it; a local run needs lab VMs. JUnit XML lands in reports/junit/conformance-bed-guests/.
	$(call bed_acquire_lab,conformance-bed-guests,$(GUESTS_LABS))
	$(call bed_reap)
	@$(SAY) "pytest: host-contract conformance, BED venue, the guests part (real lab hosts)"
	@$(call conformance_part,guests) $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

shell-transcripts: ## Record the raw buffer every bed Zephyr guest, one BusyBox cell (it runs the bash frame) and test1's bash (run and pooled exec) send back per framed command, into tests/unit/host/shell_transcripts/ (dev VM only; holds the bed lease; restarts no guest).
	$(call bed_acquire,shell-transcripts)
	$(call bed_reap)
	@$(SAY) "capture: raw shell transcripts from the bed"
	@timeout $(TIMEOUT_FLAGS) 900 uv run python -m scripts.capture_shell_transcripts $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

# --- otto_kmodcov toolchain proofs ---------------------------------------------
#
# RARELY BY HAND, ALWAYS BEFORE A RELEASE (Chris, 2026-09-18). The routine
# kmod and docker coverage e2es already run under `make nox` at release with
# the system gcc; this lane is the rest of otto_kmodcov's promise — any gcc,
# clang, another ISA — and it is opt-in because it needs what only the dev
# VM has: gcc 9 to 14 and clang 18 installed, the module guests to load each build in,
# a prepared kernel source tree for the cross build, and the provisioned
# kernel set (scripts/provision_kmodcov_kernels.sh; docker with the
# qemu-x86_64 binfmt) for the per-kernel build columns. A compiler or tree
# that is missing FAILS the lane naming it; nothing skips, so a green here
# is one a release can trust. `make release` invokes this target right after
# `release-matrix` (both need the bed; make stages are sequential).
# `not kmodcov` rides every other selector in this file and noxfile.py —
# tests/unit/test_tier_marker_invariants.py's G12 family pins all of it.
#
# Wall-clock: about 85s for the bed matrix (measured 2026-09-18) plus about
# 65s for the seven build columns, the x86_64 cross build and the emulated
# 2.6.32 included (measured 2026-09-29); the cap is stated rather than
# inherited.
KMODCOV_TOOLCHAINS ?= gcc-9,gcc-10,gcc-11,gcc-12,gcc-13,gcc-14,clang
KMODCOV_CROSS_KDIR ?= /home/vagrant/build/linux-6.8
KMODCOV_KERNELS ?= x86_64-cross,2.6.16-x86_64,2.6.16-i386,2.6.25-x86_64,2.6.25-i386,2.6.32,2.6.32-guest,3.13,4.4,5.4,5.15,6.17
KMODCOV_KERNELS_DIR ?= /home/vagrant/build/kmodcov-kernels
# The guest cells: <guest>/<compiler>, each guest booted on test1 for its own tests.
# Empty, the suite takes its default set from the pins and the route-support
# table (tests/_fixtures/kmodcov_route_support.json): every published base
# guest's gcc cell, and its clang21 cell where that tree's route is supported.
KMODCOV_GUEST_CELLS ?=
# The kernel-gcov twins the paired module-vs-kernel-method run covers, by id.
# Empty, the suite takes every published twin.
KMODCOV_METHOD_GUESTS ?=
# 1 (the default) provisions each guest's build tree just before its cells and
# removes it after, so the lane never holds every tree at once; 0 uses the
# trees already provisioned under KMODCOV_KERNELS_DIR.
KMODCOV_STAGE_TREES ?= 1
# The bound on the whole lane: the measured run times 1.3, rounded up to 600 s.
# With every published guest, one run (2026-12-21) took 6136 s for 752 tests:
# the toolchain and kernel builds, the 22 plain cells' conformance suite and
# version controls, the eleven debug round trips (894 s, about 81 s a base),
# the method pairs and the guest-access tests. Two plain cells with their
# version controls took 300 s together.
# In the emulated module guests, one run (2027-01-01) took 7300 s for 780 tests: each
# compiler's round trip waits for a slower host.
# KMODCOV_GUEST_CELLS and KMODCOV_METHOD_GUESTS select a subset.
KMODCOV_TIMEOUT := 9600s
KMODCOV_MATRIX_CANDIDATE := reports/.kmodcov-matrix-candidate.json
# A VERIFY LANE, like `conformance-bed`: it folds into
# $(KMODCOV_MATRIX_CANDIDATE), judges that against the committed matrix (a
# downgrade fails the lane), leaves schemas/ alone, and folds even when the
# lane is red (the lane's own exit status still wins);
# `make release-kmodcov-matrix` copies the judged candidate over the matrix.
# The lane takes the bed lease, reaps and drives the real bed: do not dry-run it.
kmodcov: ## Run the otto_kmodcov toolchain proofs (`kmodcov`-marked; excluded from every default lane): rebuild the kernel-module fixture with each compiler in KMODCOV_TOOLCHAINS and run the kmod coverage e2e in the module guests per compiler, then build it for every kernel in KMODCOV_KERNELS: the x86_64 cross build from the source tree at KMODCOV_CROSS_KDIR on the host, and each provisioned kernel under KMODCOV_KERNELS_DIR inside a container image of its own era (scripts/provision_kmodcov_kernels.sh), then run the conformance suite and its four symbol-version controls on each plain guest cell in KMODCOV_GUEST_CELLS (one boot per cell and one per control, one guest at a time on test1), one round trip under the kernel's checks on each debug guest, and the paired module-vs-kernel-method run on each kernel-gcov twin in KMODCOV_METHOD_GUESTS. Each guest's build tree is staged just before its cells and removed after (KMODCOV_STAGE_TREES=1, the default; 0 uses the trees already provisioned). Dev VM only; a missing compiler, tree or image FAILS. Invoked through `make release-kmodcov-matrix` by `make release`. JUnit XML lands in reports/junit/kmodcov/. Verifies against the committed matrix and leaves the tree clean: it folds what it measured into the candidate reports/.kmodcov-matrix-candidate.json and a downgrade fails the lane; `make release-kmodcov-matrix` copies the judged candidate over the matrix.
	$(call bed_acquire,kmodcov)
	$(call bed_reap)
	$(call module_guests) $(call bed_fail)
	@$(SAY) "pytest: otto_kmodcov toolchain proofs ($(KMODCOV_TOOLCHAINS); kernels $(KMODCOV_KERNELS); guest cells $(or $(KMODCOV_GUEST_CELLS),the default set); method guests $(or $(KMODCOV_METHOD_GUESTS),every published twin); tree staging $(KMODCOV_STAGE_TREES); cross tree $(KMODCOV_CROSS_KDIR))"
	@OTTO_KMODCOV_TOOLCHAINS="$(KMODCOV_TOOLCHAINS)" OTTO_KMODCOV_CROSS_KDIR="$(KMODCOV_CROSS_KDIR)" OTTO_KMODCOV_KERNELS="$(KMODCOV_KERNELS)" OTTO_KMODCOV_KERNELS_DIR="$(KMODCOV_KERNELS_DIR)" OTTO_KMODCOV_GUEST_CELLS="$(KMODCOV_GUEST_CELLS)" OTTO_KMODCOV_METHOD_GUESTS="$(KMODCOV_METHOD_GUESTS)" OTTO_KMODCOV_STAGE_TREES="$(KMODCOV_STAGE_TREES)" \
	    timeout $(TIMEOUT_FLAGS) $(KMODCOV_STOP) $(KMODCOV_TIMEOUT) \
	    uv run pytest -m "kmodcov and not kmodcov_stability and not kmodcov_chaos" -n0 --no-cov $(call junitxml,kmodcov); \
	  lane=$$?; $(call verify_matrix,schemas/kmodcov_matrix.json,scripts.collate_kmodcov_matrix,$(KMODCOV_MATRIX_CANDIDATE)); verify=$$?; \
	  rc=$$lane; [ $$rc -ne 0 ] || rc=$$verify; ( exit $$rc ) $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

# The guests, the rounds of one boot and the scenarios of the two nightly lanes.
# Empty, every guest and scenario the lanes know, each guest at its own number of
# rounds. An unknown name fails at collection.
KMODCOV_GUESTS ?=
KMODCOV_ROUNDS ?=
KMODCOV_SCENARIOS ?=
# Bytes every stability round loses on purpose: such a run must fail its memory check, and
# the chaos lane, which has none, is left out of it.
KMODCOV_LEAK ?=
COMMA := ,
# The bound on each leg: a stop for a hung bed. The stability lane, the longer one, took
# up to 30,061 s for all 22 guests together (measured 2026-12-31).
KMODCOV_NIGHTLY_LEG_TIMEOUT := 36000s
# A run told to end first stops its guest and clears the build trees it staged.
KMODCOV_STOP := --kill-after=180s
# The second leg runs when the first failed, and either failure fails the target:
# one night's red stability guest must not hide what the chaos lane found.
# `--randomly-dont-reorganize` keeps a guest's tests together, so that its build tree is staged once.
kmodcov-nightly: ## Run otto_kmodcov's stability lane, then its chaos lane, on the old-kernel guests behind test1 (`kmodcov_stability` and `kmodcov_chaos`-marked; on demand, no other target runs them): rounds of load, exercise, dump, reset and unload on every plain and debug guest, then dumps and unloads under concurrent writers, races, full, read-only and removed coverage directories and failed allocations. Takes the bed lease; one guest at a time. KMODCOV_GUESTS, KMODCOV_ROUNDS and KMODCOV_SCENARIOS select a subset. JUnit XML lands in reports/junit/kmodcov-stability/ and reports/junit/kmodcov-chaos/.
	$(call bed_acquire,kmodcov-nightly)
	$(call bed_reap)
	@$(SAY) "pytest: otto_kmodcov stability and chaos lanes (guests $(or $(KMODCOV_GUESTS),every one); rounds $(or $(KMODCOV_ROUNDS),each guest's own); scenarios $(or $(KMODCOV_SCENARIOS),every one)$(if $(strip $(KMODCOV_LEAK)),; LOSING $(KMODCOV_LEAK) BYTES A ROUND ON PURPOSE$(COMMA) so the stability lane must fail and the chaos lane is left out); tree staging $(KMODCOV_STAGE_TREES))"
	@rm -rf reports/kmodcov-nightly/records $(call bed_fail)
	@export OTTO_KMODCOV_LANE_GUESTS="$(KMODCOV_GUESTS)" OTTO_KMODCOV_ROUNDS="$(KMODCOV_ROUNDS)" OTTO_KMODCOV_SCENARIOS="$(KMODCOV_SCENARIOS)" OTTO_KMODCOV_LEAK="$(KMODCOV_LEAK)" OTTO_KMODCOV_KERNELS_DIR="$(KMODCOV_KERNELS_DIR)" OTTO_KMODCOV_STAGE_TREES="$(KMODCOV_STAGE_TREES)"; \
	  timeout $(TIMEOUT_FLAGS) $(KMODCOV_STOP) $(KMODCOV_NIGHTLY_LEG_TIMEOUT) \
	    uv run pytest tests/e2e/cov/test_kmodcov_stability_e2e.py -m "kmodcov and kmodcov_stability" -n0 --randomly-dont-reorganize --no-cov $(call junitxml,kmodcov-stability); \
	  stability=$$?; \
	  [ -n "$(strip $(KMODCOV_LEAK))" ] || timeout $(TIMEOUT_FLAGS) $(KMODCOV_STOP) $(KMODCOV_NIGHTLY_LEG_TIMEOUT) \
	    uv run pytest tests/e2e/cov/test_kmodcov_chaos_e2e.py -m "kmodcov and kmodcov_chaos" -n0 --randomly-dont-reorganize --no-cov $(call junitxml,kmodcov-chaos); \
	  chaos=$$?; \
	  rc=$$stability; [ $$rc -ne 0 ] || rc=$$chaos; ( exit $$rc ) $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

kmodcov-matrix: ## Fold the kmodcov run's observation records into schemas/kmodcov_matrix.json (the ONLY writer of a `measured-*` verdict there). Reads reports/kmodcov-observations/, discards every record it cannot place loudly, writes a bed cell measured-ok only when the column's control passed in the same run, never downgrades a cell no run drew, and never commits. The by-hand fold, to accept a measured change in a commit of your own.
	@$(SAY) "collate: folding the kmodcov run's observations into schemas/kmodcov_matrix.json"
	@uv run python -m scripts.collate_kmodcov_matrix --write

release-kmodcov-matrix: ## (Build & Release) Run the kmodcov lane, which refuses a downgrade, then copy the lane's judged candidate over schemas/kmodcov_matrix.json and commit it; `as_of` is the date the cell was last measured; since only the release's matrix stages write a matrix on their own, that is normally the release that certified it (a by-hand fold or edit re-dates it in its own commit). The release's kmodcov stage; dev VM only.
	$(call bed_acquire,release-kmodcov-matrix)
	@$(SAY) "release: certifying the kmodcov compatibility matrix"
	@$(MAKE) --no-print-directory kmodcov $(call bed_fail)
	@cp $(KMODCOV_MATRIX_CANDIDATE) schemas/kmodcov_matrix.json $(call bed_fail)
	@if git diff --quiet -- schemas/kmodcov_matrix.json; then \
	    $(SAY) "release: the kmodcov matrix was already current"; \
	  else \
	    git add schemas/kmodcov_matrix.json \
	    && git -c core.hooksPath=/dev/null commit -q -m "chore(matrix): re-measure the kmodcov matrix" \
	    && $(SAY) "release: committed a refreshed kmodcov matrix"; \
	  fi $(call bed_fail)
	$(call bed_release)

# The collate step -- spec §5's fold of a run's observation records into the
# committed matrix. THE ONLY WRITER OF A `measured-*` VERDICT.
#
# HUNG OFF `conformance-bed` AND NOT `conformance`, which is a deliberate
# departure from this item's plan ("wire it to the end of `make conformance`")
# and from the wording nightly.yml still carries. The reason is the BED-ONLY
# ruling of 2026-08-24: the matrix's profile axis is built from the bed labs'
# 16 elements, and the hermetic venue's cells (`local`, `loopback`, the five
# BusyBox artifacts) have no lab entry at all -- `axes_for('local')` raises --
# so a hermetic record names an element no column holds and the collator
# DISCARDS it. Wired to `make conformance`, this step would print a 48-record
# discard on every run, change nothing, and do it inside CI's nightly
# `conformance-hermetic` job -- implying to anyone reading the workflow that CI
# collates the matrix. It does not, and it cannot: CI has no lab.
#
# THIS TARGET IS ONLY THE BY-HAND FOLD, to accept a measured change in a commit
# of your own. `conformance-bed` folds into a candidate instead (that fold runs
# even when the lane is red, and the downgrade check lives on that lane's tail),
# so this one is not part of any lane.
#
# NEVER COMMITS, and neither does CI. `--write` edits the file and stops, and no
# workflow invokes this target (`tests/unit/test_support_matrix.py` checks every
# workflow for it). Run this bare to see what a run WOULD change without
# touching the artifact:
#     uv run python -m scripts.collate_support_matrix
support-matrix: ## Fold the conformance run's observation records into schemas/support_matrix.json (the ONLY writer of a `measured-*` verdict). Reads reports/conformance-observations/, discards every non-bed record loudly, never downgrades a cell no run drew, and never commits. The by-hand fold, to accept a measured change in a commit of your own.
	@$(SAY) "collate: folding the bed run's observations into schemas/support_matrix.json"
	@uv run python -m scripts.collate_support_matrix --write

# The release's re-measure stage (Chris, 2026-08-25). `make release` is the only
# place the matrix CAN be refreshed: the collate step needs the bed, and the bed
# is reachable only from this dev VM. Every one of CI's jobs is `ubuntu-latest`
# and none is self-hosted, so a nightly refresh is not an option -- the release
# is not merely a convenient cadence, it is the only one available.
#
# THIS COMMITS, and it is the only thing in this file that does.
# `scripts/collate_support_matrix.py` still cannot: it holds no version-control
# vocabulary at all and a guard keeps it that way. What commits is this target,
# and only after `conformance-bed` has judged its candidate with
# `scripts/check_matrix_downgrades.py`: this target copies THAT judged candidate
# over the matrix. A new `measured-broken`, or a lost `measured-ok`, fails the
# lane and stops the release: that is either a regression that must not ship or
# a gap worth recording on purpose, and neither should ride into a release
# unread. The person spec §5 puts in front of every verdict is still there; they
# are now called only when the answer matters.
#
# ITS OWN COMMIT rather than riding the version bump, so the measurement diff is
# reviewable on its own terms and revertable without touching the version.
#
# RUNS BEFORE `docs` in the release, and that ordering is load-bearing:
# `SPHINX_SRCS` lists `schemas/support_matrix.json`, so `make docs` renders the
# support-matrix page from it. Re-measuring afterwards would publish a page that
# disagrees with the artifact committed in the same release
# (`tests/unit/test_support_matrix.py` pins the order).
#
# HOOKS ARE OFF for this one commit. A release runs on a terminal, and
# `make` wrote this commit's whole message, so no hook has anything to ask or
# add; turning them off keeps the commit non-interactive whatever
# `.githooks/` grows to prompt for next.
#
# IDEMPOTENT: run it by hand, review, commit, and the release's stage finds
# nothing to do. If the release aborts later, this commit stays -- it is a true
# statement about the bed either way.
release-matrix: ## (Build & Release) Run the conformance-bed lane, which refuses a downgrade, then copy the lane's judged candidate over schemas/support_matrix.json and commit it; `as_of` is the date the cell was last measured; since only the release's matrix stages write a matrix on their own, that is normally the release that certified it (a by-hand fold or edit re-dates it in its own commit). The release's matrix stage; needs the lab VMs (dev VM only).
	$(call bed_acquire,release-matrix)
	@$(SAY) "release: certifying the bed support matrix"
	@$(MAKE) --no-print-directory conformance-bed CONFORMANCE_CELLS=all PYTEST_ADDOPTS= $(call bed_fail)
	@cp $(MATRIX_CANDIDATE) schemas/support_matrix.json $(call bed_fail)
	@if git diff --quiet -- schemas/support_matrix.json; then 	    $(SAY) "release: the support matrix was already current"; 	  else 	    git add schemas/support_matrix.json 	    && git -c core.hooksPath=/dev/null commit -q -m "chore(matrix): re-measure the bed support matrix" 	    && $(SAY) "release: committed a refreshed support matrix"; 	  fi $(call bed_fail)
	$(call bed_release)

# Soak/stability + repeat targets disable coverage (--no-cov, overriding the
# --cov in pytest addopts). Coverage tracing adds overhead
# to every one of the COUNT-multiplied iterations and, on slow CI runners under
# xdist, helps push tight per-test timeouts over their wall-clock budget. These
# runs exist to flush flakes, not to measure coverage — that's `make coverage`.
# One leg, no serial_timing split: `serial_timing and concurrency` is empty
# (issue #229 converted its last two members to load-immune assertions), and a
# leg that selects nothing exits 5, which aborts this recipe and the nightly
# matrix behind it. Do NOT re-add an exclusion + `-n0` leg pair speculatively —
# add it back only when a test is actually both marked. Until then the guard is
# the root conftest, which errors any serial_timing test that reaches an xdist
# worker, so a future `concurrency`-and-`serial_timing` test fails here loudly
# rather than running where load can counterfeit it.
#
# Every `--count` soak below NAMES THE FILES it soaks, and that is load, not
# style (issue #429). pytest-repeat multiplies every COLLECTED item before `-m`
# deselects anything, so a path-less `-m concurrency --count=100` built 1.24M
# items per xdist worker to run 1,700 — ~4.3 GB each, four workers on a 16 GB
# runner. Collection alone took 12m40s, and the swapped heap then stalled
# Hypothesis's first gc.collect() for minutes on some workers, which is what
# the "runner freeze" timeouts on test_session_manager_property were (#408).
# Named, the same run collects in ~1 s at ~145 MB. Marking a new test
# `concurrency` (or `stability`) does NOT enroll it in a soak by itself — add
# its file here too. `test_every_count_leg_names_the_files_holding_its_selection`
# in tests/unit/test_lane_invariants.py reddens on a marked test these paths miss.
stability-unit: ## Run no-VM SessionManager concurrency/soak tests by marker. JUnit XML lands in reports/junit/stability-unit/. Override iterations with COUNT=N (default 50).
	@$(SAY) "pytest soak: concurrency marker, no VMs (x$(STABILITY_UNIT_COUNT), leak detector on)"
	@$(LEAK_DETECT) uv run pytest \
	    tests/unit/host/test_app_shell_concurrency.py \
	    tests/unit/host/test_session_concurrency.py \
	    tests/unit/host/test_unix_host.py \
	    tests/unit/monitor/test_collector_tunnel_soak.py \
	    -m "concurrency" \
	    --count=$(STABILITY_UNIT_COUNT) \
	    -p no:cacheprovider \
	    --no-cov \
	    $(call junitxml,stability-unit)

# The every-offset cut sweep (#853): each tail of the handshake, the resync
# probe, the recovery probe and the exec restore line, typed into a fresh
# interactive shell on a controlling pty, then the line whole once; the
# resend must answer. Deterministic, but exhaustive and slow (~50k cases, each a fresh shell plus the session's 0.5 s probe
# interval), so it is nightly's (`probe-cut-sweep`, four CUT_SWEEP_SHARD shards at CUT_SWEEP_WORKERS=16) and
# no release stage's; its fast fixed hazard cases run on every push
# (tests/unit/host/test_history_suppression_portability.py). Hostless: no bed
# lease. `-p no:randomly` keeps collection order deterministic. The default of
# 4 workers keeps the dev VM usable. The recipe sets CUT_SWEEP_SHARD itself
# (1/1, every case, unless the caller names a shard; `$(or …)` because an
# empty value from the environment must not turn the lane into a green run of
# skips): the variable is what asks for the sweep, and without it the tree
# builds no case and its tests skip, so no other run can select it by its
# marker expression (#1387).
CUT_SWEEP_WORKERS ?= 4

stability-cut-sweep: ## Run the nightly every-offset probe-line cut sweep (#853, `stability`-marked; hostless, no lease) over every installed shell. CUT_SWEEP_WORKERS=N sets xdist workers (default 4; nightly passes 16); CUT_SWEEP_SHARD=i/n runs one shard of a round-robin split (nightly runs four, each inside the default LANE_TIMEOUT); unset, every case runs (1/1), about two hours on the dev VM at the default, so a full local pass needs LANE_TIMEOUT=9000s. Only this target runs the sweep: any other run of tests/cut_sweep skips it. JUnit XML lands in reports/junit/stability-cut-sweep/.
	@$(SAY) "pytest sweep: every tail of the probe lines into each interactive shell (-n $(CUT_SWEEP_WORKERS))"
	@CUT_SWEEP_SHARD=$(or $(CUT_SWEEP_SHARD),1/1) $(TIMEOUT_CMD) uv run pytest \
	    tests/cut_sweep \
	    -m "stability" \
	    -p no:randomly \
	    -p no:cacheprovider \
	    --no-cov \
	    -n $(CUT_SWEEP_WORKERS) \
	    $(call junitxml,stability-cut-sweep)

stability-unix: ## Real telnet/SSH soak against the Unix Vagrant VMs (incl. multi-hop). Hosted (one pass, COUNT=1): GitHub's `bed` check runs it; a local run needs lab VMs. JUnit XML in reports/junit/stability-unix/. Override iterations with COUNT=N (default 10).
	$(call bed_acquire_lab,stability-unix,$(STABILITY_UNIX_LABS))
	$(call bed_reap)
	@$(SAY) "pytest soak: real telnet/SSH on the Unix VMs (x$(STABILITY_UNIX_COUNT), leak detector on)"
	@$(LEAK_DETECT) uv run pytest \
	    tests/integration/host/test_app_shell_stability_integration.py \
	    tests/integration/host/test_host_stability_contract.py \
	    tests/integration/host/test_proxy_user_stability_integration.py \
	    tests/integration/host/test_session_stability_integration.py \
	    -m "stability and integration and not embedded and not hops and not chaos" \
	    --count=$(STABILITY_UNIX_COUNT) \
	    -p no:cacheprovider \
	    --no-cov \
	    $(call junitxml,stability-unix) $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

# -n0 for the whole lane rather than an exclusion + serial leg. Every module
# under tests/e2e/tunnel_stability carries xdist_group("link_tunnels_e2e") and
# addopts sets --dist loadgroup, so all of these tests already land on ONE
# worker with its siblings idle: sibling counterfeiting was never possible
# here, and splitting the lane would only buy a second full live-bed
# setup/teardown. Same reasoning as dashboard-soak below.
stability-tunnel: ## Tunnel soak against the live bed (churn/concurrency/traffic/adversity/health/monitor-loop). Hosted (one pass, COUNT=1 CYCLES=2): GitHub's `bed` check runs it; a local run needs lab VMs. Its tests touch only test1, test2 and test3, so a bed with only the unix lab serves it (BED_LABS=unix). JUnit XML in reports/junit/stability-tunnel/. COUNT=N repeats the suite (default 1); CYCLES=N sets internal loop depth (default 5).
	$(call bed_acquire_lab,stability-tunnel,unix)
	$(call bed_reap)
	@$(SAY) "pytest soak: tunnels on the live bed (x$(STABILITY_TUNNEL_COUNT), $(STABILITY_TUNNEL_CYCLES) cycles/test)"
	@$(LEAK_DETECT) OTTO_TUNNEL_SOAK_CYCLES=$(STABILITY_TUNNEL_CYCLES) uv run pytest \
	    tests/e2e/tunnel_stability \
	    -m "stability and hops" \
	    --count=$(STABILITY_TUNNEL_COUNT) \
	    -n0 \
	    -p no:cacheprovider \
	    --no-cov \
	    $(call junitxml,stability-tunnel) $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

stability-embedded: ## Cross-OS stability contract against real telnet/SSH targets (Zephyr). Hosted (one pass, COUNT=1): GitHub's `bed` check runs it; a local run needs the Vagrant lab up. JUnit XML lands in reports/junit/stability-embedded/. Override iterations with COUNT=N (default 1).
	$(call bed_acquire_lab,stability-embedded,$(STABILITY_EMBEDDED_LABS))
	$(call bed_reap)
	@$(SAY) "pytest soak: cross-OS contract incl. Zephyr (x$(STABILITY_EMBEDDED_COUNT), leak detector on)"
	@$(LEAK_DETECT) uv run pytest \
	    tests/integration/host/test_host_stability_contract.py \
	    -m "stability and embedded and not chaos" \
	    -p no:cacheprovider \
	    --no-cov \
	    --count=$(STABILITY_EMBEDDED_COUNT) \
	    $(call junitxml,stability-embedded) $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

# The #386 bed proof; what it runs and how it judges a guest is its module's
# docstring (tests/integration/host/test_console_release_bed.py). It is a proof,
# not a soak, so it runs once, here, and `make release-campaign` invokes it. The
# `release_proof` marker keeps it out of every other lane (see `not release_proof`
# above). `-p no:randomly` keeps each guest's arms in file order. Each guest's
# arms run serially on one worker (the per-device xdist group); the guests run
# in parallel. The guests that also take the arms under packet loss take longest.
console-release-bed: ## Run the #386 console-release bed proof (`release_proof`-marked; excluded from every default lane; what it runs: tests/integration/host/test_console_release_bed.py). Takes the bed lease. About 16 min. Invoked by `make release-campaign`. JUnit XML lands in reports/junit/console-release-bed/.
	$(call bed_acquire_lab,console-release-bed,$(CONSOLE_RELEASE_LABS))
	$(call bed_reap)
	@$(SAY) "pytest: #386 console-release bed proof"
	@$(LEAK_DETECT) uv run pytest \
	    tests/integration/host/test_console_release_bed.py \
	    -m "release_proof and embedded" \
	    -p no:randomly \
	    -p no:cacheprovider \
	    -rP \
	    --no-cov \
	    $(call junitxml,console-release-bed) $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

chaos: ## Tier-3 chaos lane, unix legs: interrupt/SIGKILL/reboot scenarios on a leased bed host. Requires lab VMs and EXCLUSIVE bed use (never co-run with other bed lanes). JUnit XML in reports/junit/nox-chaos/.
	$(call bed_acquire_lab,chaos,$(CHAOS_LABS))
	$(call bed_reap)
	@$(SAY) "pytest chaos: tier-3 scenarios on the live bed (unix legs, leak detector on)"
	@$(LEAK_DETECT) uv run nox -s chaos $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

chaos-embedded: ## Tier-3 chaos lane, zephyr console leg (console-client-death). Can wedge a board — run deliberately; a failure may need a zephyr bed restart. JUnit XML in reports/junit/nox-chaos-embedded/.
	$(call bed_acquire_lab,chaos-embedded,$(CHAOS_EMBEDDED_LABS))
	$(call bed_reap)
	@$(SAY) "pytest chaos: zephyr console scenarios (leak detector on)"
	@$(LEAK_DETECT) uv run nox -s chaos_embedded $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

# Informational: which lab VMs answer a ping, so a tier that dies at fixture
# connect reads as "lab down" and not as a product failure. Its own target so
# `make stability`'s behaviour test can stub it like a tier (16 hosts × 1 s on
# a lab-less box is 16 s a test should not pay). Always exits 0. The addresses
# come from scripts/_lab_document.py's `reach`, which renders the cell through
# otto and prints one management address per line, never the document.
lab-reachability: ## (Lab) Ping every lab VM in the tech1 lab and say how many answered. Informational; always exits 0.
	@reachable=0; total=0; \
	ips=$$(uv run python scripts/_lab_document.py reach $(LAB_FILE_ARG) $(BED_LABS_ARG)) \
	    || { echo "  lab-reachability: could not read" $(LAB_FILE_ARG) >&2; exit 0; }; \
	for ip in $$ips; do \
	    total=$$((total+1)); \
	    if ping -c 1 -W 1 $$ip >/dev/null 2>&1; then \
	        reachable=$$((reachable+1)); \
	    fi; \
	done; \
	if [ $$reachable -eq 0 ]; then \
	    echo "  WARNING: 0/$$total test VMs responded — run 'vagrant up' in the lab if tests fail at fixture connect."; \
	else \
	    echo "  Reachable: $$reachable/$$total test VM(s)."; \
	fi

# Every tier runs whatever the earlier ones did, and the target fails at the
# END if any tier failed: a release (`make release-campaign`, #566) needs
# "ran everything" AND "says no". Each tier's exit is captured by `||`, so a
# killed tier (timeout's 124) counts like an assertion failure. One shell, so
# `failed` survives between tiers. Pinned by tests/unit/test_make_release_lanes.py.
stability: ## Run the full stability/soak suite: no-VM concurrency, then real telnet/SSH (Unix + embedded). Runs EVERY tier even when an earlier one is RED, and exits non-zero at the end naming the failed tiers. Requires lab VMs for tiers 2-3. Override iterations with COUNT=N.
	$(call bed_acquire,stability)
	@failed=""; \
	$(SAY) "Tier 1 — unit-level concurrency"; \
	$(MAKE) stability-unit COUNT=$(COUNT) || failed="$$failed stability-unit"; \
	echo; \
	$(SAY) "Tier 2 — real telnet/SSH"; \
	$(MAKE) lab-reachability; \
	$(MAKE) stability-unix COUNT=$(COUNT) || failed="$$failed stability-unix"; \
	echo; \
	$(SAY) "Tier 2b — tunnel soak"; \
	$(MAKE) stability-tunnel $(if $(filter command line,$(origin COUNT)),COUNT=$(COUNT)) $(if $(filter command line,$(origin CYCLES)),CYCLES=$(CYCLES)) || failed="$$failed stability-tunnel"; \
	echo; \
	$(SAY) "Tier 3 — cross-OS stability contract (includes embedded)"; \
	$(MAKE) stability-embedded COUNT=$(COUNT) || failed="$$failed stability-embedded"; \
	if [ -n "$$failed" ]; then \
	    echo "stability: FAILED tier(s):$$failed" >&2; \
	    false; \
	else \
	    $(SAY) "stability: every tier green"; \
	fi $(call bed_fail)
	$(call bed_release)

# `repeat` names its trees for the same reason as the stability soaks above
# (issue #429): only the three its `-m` can select from, so the busybox and
# conformance trees are not multiplied just to be deselected. The serial leg
# names the same three because a serial twin must share its parallel leg's
# roots (tests/unit/test_lane_invariants.py).
repeat: ## Run the full local suite (unit + integration + e2e) under pytest-repeat (excludes `browser` — see note above M_HOSTLESS; run its soak separately). Local only; requires VMs. JUnit XML in reports/junit/repeat/. Override COUNT=N (default 10).
	$(call bed_acquire,repeat)
	$(call bed_reap)
	$(call module_guests) $(call bed_fail)
	@$(SAY) "pytest soak: full local suite, no browser (x$(COUNT), leak detector on)"
	@$(LEAK_DETECT) uv run pytest \
	    tests/unit tests/integration tests/e2e \
	    -m "not browser and not chaos and not busybox and not conformance and not kmodcov and not release_proof and not host_record_generation and not serial_timing" \
	    --count=$(COUNT) \
	    -p no:cacheprovider \
	    --no-cov \
	    $(call junitxml,repeat) $(call bed_fail)
	@$(SAY) "pytest soak: serial_timing discriminators, -n0 (x$(COUNT))"
	@$(LEAK_DETECT) uv run pytest \
	    tests/unit tests/integration tests/e2e \
	    -m "serial_timing and not browser and not chaos and not busybox and not conformance and not kmodcov and not release_proof and not host_record_generation" \
	    -n0 \
	    --count=$(COUNT) \
	    -p no:cacheprovider \
	    --no-cov \
	    $(call junitxml,repeat-serial) $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

# ═══ Lab ════════════════════════════════════════════════════════════════════

vm-health: ## (Lab) Probe every lab VM + Zephyr/BusyBox QEMU + the chaos guest; prints per-host timestamps + clock drift. Requires the Vagrant lab up. BED_LABS=unix,chaos limits it to those labs of the bed.
	$(call bed_acquire_view,vm-health)
	@$(SAY) "probing lab VMs + Zephyr/BusyBox QEMU (timestamps + clock drift)"
	@uv run python scripts/lab_health.py --hosts $(LAB_FILE_ARG) $(BED_LABS_ARG) $(call bed_fail)
	$(call bed_release)

qemu-restart: ## (Lab) Restart the Zephyr + BusyBox + chaos guest QEMU and SNMP-relay units on the hop VM(s), then health-check (LOGOUT_CONSOLES=1 also resets logged-in consoles, as console-logout does). Use to recover a wedged embedded or BusyBox bed. BED_LABS=unix,chaos limits it to those labs of the bed.
	$(call bed_acquire_view,qemu-restart)
	@$(SAY) "restarting Zephyr + BusyBox QEMU + SNMP relay, then health-checking"
	@uv run python scripts/lab_health.py --hosts $(LAB_FILE_ARG) $(BED_LABS_ARG) --restart-qemu $(if $(LOGOUT_CONSOLES),--logout-consoles) $(call bed_fail)
	$(call bed_release)

console-logout: ## (Lab) Reset every logged-in bed console to its login prompt and report. BED_LABS=unix,chaos limits it to those labs of the bed.
	$(call bed_acquire_view,console-logout)
	@$(SAY) "resetting logged-in bed consoles to their login prompt and reporting"
	@uv run python scripts/lab_health.py --hosts $(LAB_FILE_ARG) $(BED_LABS_ARG) --logout-consoles $(call bed_fail)
	$(call bed_release)

bed-status: ## (Lab) Show who holds the bed cell (the lease every bed lane takes): owner, purpose, pid and process-group state, since, expires; `free` when nobody does. Always exits 0.
	@$(BED_LEASE) status

bed-lease: ## (Lab) Hold the bed from this shell for as long as the shell lives (the holder is the shell that ran make): `make bed-lease PURPOSE="..."`. The lanes you then run re-enter the hold. `make bed-release` frees it.
	@$(BED_LEASE) acquire --whole-bed --pid $$(ps -o ppid= -p $$PPID) --purpose "$(PURPOSE)"

bed-release: ## (Lab) Free the bed cell whoever holds it, naming what was evicted — the eviction of a run you KNOW is dead (a lease whose workers still run is kept by the lanes themselves).
	@$(BED_LEASE) release --pid $$PPID --force

module-guests: ## (Lab) Start the two module guests (ubumod1 behind test1, ubumod2 behind test2) and wait until both are ready: the lanes that load a kernel module do it themselves. Takes no lease and refuses without one: hold the bed first (`make bed-lease PURPOSE="..."`), stop them with `make bed-reap`. A bed whose guests were never provisioned is told the vagrant command to run.
	$(call module_guests)

bed-reap: ## (Lab) Clean the bed after a killed or interrupted run, under the lease: otto tunnels and tunnel-check echoes, impair timers and qdiscs, nc listeners, staging, orphan docker stacks and e2e images, a half-built coverage product, a console left logged in, then the whole-bed console health report (`RESTART_QEMU=1` also restarts the guests). Refuses a bed another live run holds. Every bed lane runs the same reap (without the health report) at its start and its green exit. BED_LABS=unix,chaos limits it to those labs of the bed.
	$(call bed_acquire_view,bed-reap)
	$(call bed_reap) --full $(if $(RESTART_QEMU),--restart-qemu)
	$(call bed_release)

# ═══ Quality: static analysis + autofix ═════════════════════════════════════

lint: lint-python lint-ts ## (Quality) Lint ALL code (Python + TS): sub-targets lint-python + lint-ts

# `lint-arch` is a PREREQUISITE here, not a separate thing to remember. CI's
# lint-python JOB is `nox -s lint`, which runs ruff AND tach AND ast-grep (see
# the session docstring in noxfile.py); this target is that job's local twin
# and has to match it — matched, not maximal, per the gate-twin rule. It ran
# ruff only until 2026-08-10, so the make target and the CI job of the same
# name disagreed, and a file could pass `make lint`, `make format` and every
# coverage lane while still carrying an architecture violation. Two did, and
# the pre-push hook is what stopped them.
#
# The arch rules mostly police TEST code (deadline polls, path arithmetic,
# module-scope env writes), so "it's only a test" is the case that needs this
# most. `check-python` therefore names `lint-python` alone: it already carries
# `lint-arch`.
lint-python: lint-arch ## (Quality) Ruff lint + format checks AND the architecture gates — local twin of CI's lint-python job (`nox -s lint`)
	@$(SAY) "ruff: lint + format check"
	@uv run ruff check .
	@uv run ruff format --check .
	@$(MAKE) --no-print-directory check-api-keywords

# lint-arch enforces the architecture rules ruff cannot express: tach.toml is
# the module-dependency ratchet baseline (its comments explain every DEBT
# edge and forbid `tach sync` as a "fix"). `--exact` also refuses a declared
# edge no import uses, so the file is the import graph, not a superset of it;
# .ast-grep/rules/ hold the
# scope-sensitive pattern rules. Policy background:
# todo/churn-and-design-review-2026-08-03.md §5.
#
# check-breaking is a live goal of its own (the hook and CI run it over the
# landing range), so lint-arch depends on the tree alone.
#
# The import rules are the one architecture rule ast-grep cannot express: a
# name's lazy-export status lives in its package's `_LAZY_ATTRS` /
# `_LAZY_EXPORTS` table, which a pattern cannot read. Four parse-only tests
# enforce them (docs/contributing.md, "Patching lazily exported names"). They
# also run in every pytest lane; this leg puts them in the per-change gate,
# where a targeted test run would never select them.
#
# tach itself refuses an import cycle (forbid_circular_dependencies = true).
# The layer test and the import-string audit ride the same leg for the same
# reason: tach cannot see a module left unlayered, a file no module owns, or
# an import made by string.
# So does the monitor boundary: tach cannot tell live.py from the other files
# of the otto.monitor module, and only live.py may read the lab. Its claim to
# count every import tach counts is about tach's behaviour, so
# scripts/monitor_boundary_tach_canary.py re-checks it against the installed
# tach beside the layer canary.
lint-arch: ## (Quality) Architecture gates: tach (module dependency contracts and layers) + the tach layer and monitor boundary canaries + the layer and import-string audits + ast-grep (pattern rules) + the duplicate-code ratchet (pylint similarities against scripts/duplicate_code_baseline.txt) + the lazy-export import rules + the shrinking rules (checks of a kind, found by scripts/kind_checks.py, against scripts/shrinking_rules_baseline.txt)
	@$(SAY) "tach: module dependency contracts (tach.toml)"
	@uv run --group lint tach check --exact
	@$(SAY) "tach: the installed tach still enforces the layer switch"
	@uv run --group lint python scripts/tach_layer_canary.py
	@$(SAY) "tach: the monitor boundary test still counts every import the installed tach counts"
	@uv run --group lint python scripts/monitor_boundary_tach_canary.py
	@$(SAY) "ast-grep: architecture pattern rules (.ast-grep/rules/)"
	@uv run --group lint ast-grep scan src/otto web/src tests scripts
	@$(SAY) "ast-grep: rule tests (.ast-grep/rule-tests/)"
	@uv run --group lint ast-grep test --skip-snapshot-tests
	@$(SAY) "duplicate code: no clone pair beyond scripts/duplicate_code_baseline.txt, and none it lists has gone"
	@uv run --group lint python scripts/check_duplicate_code.py
	@$(SAY) "import rules: lazy exports patched where defined, read at call time, moved names spelled once, imported from their defining module"
	@uv run pytest tests/unit/test_patch_targets.py tests/unit/test_no_import_time_lazy_exports.py tests/unit/test_moved_name_spellings.py tests/unit/test_internal_imports_skip_facades.py -q -n0 -p no:randomly -p no:cacheprovider --no-cov
	@$(SAY) "layers and import strings: layer coverage, string audit, monitor boundary"
	@uv run pytest tests/unit/test_tach_layers.py tests/unit/test_dynamic_import_audit.py tests/unit/test_monitor_service_reads_no_lab.py -q -n0 -p no:randomly -p no:cacheprovider --no-cov
	@$(SAY) "shrinking rules: no check of a kind beyond scripts/shrinking_rules_baseline.txt, and none it lists has gone"
	@uv run python scripts/check_shrinking_rules.py

# `biome check` = lint rules + formatting + ASSIST actions (organize-imports).
# `biome lint` + `biome format` together are STRICTLY WEAKER: neither reports
# an assist action, so unsorted imports pass both and fail `biome check`. That
# gap sat on main undetected while CI hand-listed sub-targets — see
# tests/unit/test_ci_web_gate.py, which pins this chain. This target is the
# single authoritative Biome gate; there is deliberately NO weaker TS lint.
# knip is the project-scope parity for what ruff's dead-code rules do on the
# Python side: unused exports/files/deps across web/src, scoped by
# web/knip.json (vendored Untitled UI source + generated wire types excluded,
# mirroring biome.json's files.includes). knip.json sets
# treatConfigHintsAsErrors: a "configuration hint" (a stale ignore entry,
# an unfollowed file type) is a warning about the gate's own scope, so it
# fails lint-ts rather than printing under a green exit. `project` includes
# CSS so knip follows the @import/@plugin lines that use the Tailwind and
# font packages, instead of each needing an ignoreDependencies entry.
# --error-on-warnings lives in web/package.json's `check` script, not here, so
# a bare `npm run check` in web/ enforces the same bar as CI. Biome exits 0 on
# warnings by default: 7 noNonNullAssertion warnings sat in tickets.test.ts
# under a green gate until 2026-07-28. There is no warn tier on the Python
# side (ruff errors only, pytest filterwarnings=error) and there is not one here.
lint-ts: $(WEB_NODE_MODULES) ## (Quality) Lint web/: the authoritative Biome gate (rules + format + assists) + knip (unused exports/files/deps)
	@$(SAY) "biome check (web/): rules + format + assists"
	@scripts/build_web_no_warnings.sh check
	@$(SAY) "knip (web/): unused exports, files, deps"
	@scripts/build_web_no_warnings.sh knip

format: format-python format-ts ## (Quality) Apply ALL safe autofixes (Python + TS): sub-targets format-python + format-ts

# "format" means: after this, everything auto-fixable that `make lint` gates
# is fixed — not merely reformatted. That is why the Python leg runs ruff's
# safe lint fixes before the formatter (fixes can need reformatting), and the
# TS leg runs `biome check --write` (biome format alone cannot apply assist
# actions like organize-imports, which lint-ts gates).
format-python: ## (Quality) Apply ruff safe lint autofixes + autoformat
	@$(SAY) "ruff: safe lint autofixes + format"
	@uv run ruff check --fix .
	@uv run ruff format .

format-ts: $(WEB_NODE_MODULES) ## (Quality) Apply Biome fixes to web/: rules + format + assists (`biome check --write`)
	@$(SAY) "biome check --write (web/): rules + format + assists"
	@cd web && npm run check:fix

typecheck: typecheck-python typecheck-ts ## (Quality) Type-check ALL code (Python + TS): sub-targets typecheck-python + typecheck-ts

typecheck-python: ## (Quality) Run ty type checker
	@$(SAY) "ty check"
	@uv run ty check
# The registry engine's, the options reads' and the fleet walks' typing fixtures: pyproject excludes tests from ty, so
# they are named file by file. A positive must check clean; a negative carries a
# rule-specific ignore on the line that must fail, and an unused ignore is an
# error, so a negative that stops failing turns this red.
	@uv run ty check tests/unit/registry/typing_fixtures/*.py tests/unit/options/typing_fixtures/*.py tests/unit/fleet/typing_fixtures/*.py --error unused-ignore-comment

# Routed through scripts/typecheck_web.sh rather than `npm run typecheck`
# because tsconfig cannot scope rules by directory: `exclude` only drops a
# file from the program's ROOT set, and a file reached through an import is
# checked anyway, so vendored Untitled UI source cannot be exempted in config.
# The script derives its vendored path list from web/untitledui.lock.json --
# the same source scripts/check_untitledui_hash.sh reads -- so the gate that
# forbids editing those files and the gate that stops grading them cannot
# disagree about which files those are. web/package.json's `typecheck` script
# stays the raw, unfiltered tsc for ad-hoc use.
typecheck-ts: $(WEB_NODE_MODULES) ## (Quality) Type-check web/ with tsc --noEmit (no build), vendored Untitled UI diagnostics filtered out
	@$(SAY) "tsc --noEmit (web/) — vendored Untitled UI diagnostics filtered"
	@scripts/typecheck_web.sh

check: check-python check-ts ## (Quality) ALL static analysis (Python + TS): sub-targets check-python + check-ts

lock-check: ## (Quality) The lock file matches pyproject.toml (uv lock --check); the first step of check-python and of CI's lint-python
	@$(SAY) "uv lock --check"
	@uv lock --check

# Reaches PyPI (uv pip compile), so `check-python` does not run it:
# CI's lint-python runs it once per pull request.
check-jsonnet-markers: ## (Quality) Fail unless pyproject.toml's markers install the documented Jsonnet binding on each target platform and Python, and the documented musl gap fails naming its binding (scripts/check_jsonnet_markers.py; reaches PyPI)
	@$(SAY) "Jsonnet binding markers: a binary-only uv pip compile per target and Python"
	@uv run python -m scripts.check_jsonnet_markers

check-python: ## (Quality) All Python static analysis, tree-pure: lock-check, then ruff with the architecture gates (lint-python), then ty (recipe lines, so the lock is checked first even under -j)
	@$(MAKE) lock-check
	@$(MAKE) lint-python
	@$(MAKE) typecheck-python

# The vendored-source leg is deliberately part of check-ts rather than a
# post-build gate like check_airgap.sh / check_brand_tokens.sh: it reads the
# committed tree, not a built artifact, so it needs no `make web` (and no
# node_modules, and no network) and belongs with the other static gates that
# run on every push. It is the cheap half of a two-part contract with
# scripts/check_untitledui_drift.sh — this one answers "did WE edit the
# vendored source?" in under a second; the weekly drift workflow answers
# "did UPSTREAM change?" over the network. The drift check alone cannot tell
# those apart, so without this leg a hand-edit here is reported as upstream
# drift, forever, under the wrong title (issue #177).
check-ts: lint-ts typecheck-ts ## (Quality) All TS static analysis: Biome + knip (lint-ts) + tsc + the vendored Untitled UI never-hand-edited gate
	@$(SAY) "untitledui vendored source: contentHash vs web/untitledui.lock.json"
	@scripts/check_untitledui_hash.sh

coverage-ts-unit: $(WEB_NODE_MODULES) ## (Quality) Run the web/ vitest suite with v8 coverage and enforce the UNIT-tier floor (the TS analogue of coverage-hostless's reduced CI gate; the full merged gate is coverage-ts)
	@$(SAY) "vitest coverage (web/) — unit-tier floor (warnings are errors)"
	@scripts/build_web_no_warnings.sh test:coverage

# The FULL TS coverage gate: vitest (unit) + the Playwright e2e leg, merged
# into ONE istanbul report and gated at the merged floor. The vitest-only
# floor (coverage-ts-unit, enforced inside vite.config.ts) is the reduced
# browserless tier CI runs — the exact analogue of coverage-hostless's 95 vs
# the full gate's 96 on the Python side.
coverage-ts: $(TS_E2E_COV) ## (Quality) Merged TS coverage gate: vitest + browser-e2e legs, one report, one floor (see also coverage-ts-unit)
	@$(SAY) "vitest coverage (web/) — unit leg (warnings are errors)"
	@scripts/build_web_no_warnings.sh test:coverage
	@$(SAY) "merging vitest + browser-e2e coverage — merged floor"
	@rm -rf reports/ts-cov/final && mkdir -p reports/ts-cov/final
	@cp web/coverage/coverage-final.json reports/ts-cov/final/vitest.json
	@cp $(TS_E2E_COV) reports/ts-cov/final/e2e.json
	@scripts/build_web_no_warnings.sh coverage:merged

schema: ## (Dev) Generate JSON Schema for lab.json / settings.toml / reservations into schemas/ (git-ignored; for editor autocomplete)
	@$(SAY) "exporting JSON Schema → schemas/"
	@uv run otto schema export --out schemas

monitor-fixtures: ## (Dev) Regenerate the committed monitor dummy-data fixtures in web/fixtures/ (spec 2026-07-10)
	@$(SAY) "regenerating monitor fixtures → web/fixtures/"
	@uv run python scripts/gen_monitor_fixtures.py web/fixtures

import-snapshot: ## (Dev) Regenerate every Python minor's file-operation ceilings (each file in tests/unit/import_budget/ceilings/), each measured in a venv synced for it under .venv-budget/; refuses up front, naming each, when uv finds no interpreter for a minor, and writes nothing unless every minor measures clean. ONLY=<key>[,<key>...] measures and rewrites just those surfaces' entries, keeping every other entry as it is
	@$(SAY) "regenerating every minor's file-operation ceilings"
	@uv run python scripts/import_budget.py --update$(if $(ONLY), --only $(ONLY))

api-snapshot: ## (Dev) Regenerate the public-API golden: the API dump of every namespace api/public.toml declares. Run after changing a declared name, signature, member or format, then review the diff
	@$(SAY) "updating public-API golden snapshot"
	@uv run python scripts/api_snapshot.py --manifest api/public.toml --update

check-api-snapshot: ## (Quality) Fail if the public-API golden is not, byte for byte, the API dump of the working tree, or a declared namespace disagrees with its runtime (`make api-snapshot` regenerates it)
	@$(SAY) "checking public-API golden snapshot"
	@uv run python scripts/api_snapshot.py --manifest api/public.toml --check

check-api-teaching: ## (Quality) Fail if the docs, README or a shipped example teach an otto name api/public.toml does not declare, call a public callable with more positional arguments than the API dump records (code blocks and prose spans alike), or a declared namespace disagrees with its runtime (scripts/api_teaching.py; spec 2026-10-04-public-api-manifest-design.md §6)
	@$(SAY) "checking every taught otto name against api/public.toml"
	@uv run python scripts/api_teaching.py --manifest api/public.toml

check-api-keywords: ## (Quality) Fail if a public callable takes a positional parameter api/public.toml's [symbols] table does not list, or an entry's shape, sources or why do not hold (scripts/check_api_keywords.py; spec 2026-11-07-keyword-only-public-interfaces-design.md §5)
	@$(SAY) "checking every public positional parameter against api/public.toml"
	@uv run python scripts/check_api_keywords.py --manifest api/public.toml

api-surface-report: ## (Dev) Measure the declared surface's open work without gating: agreement failures, validator findings and API-dump producer refusals against api/public.toml (`check-api-teaching` and `check-api-snapshot` are the gates). Always exits 0
	@uv run python scripts/api_teaching.py --manifest api/public.toml --report
	@uv run python scripts/api_snapshot.py --manifest api/public.toml --report

# The shrinking-rules leg compares the list with the list at the merge base of
# the range's start and HEAD (scripts/check_shrinking_rules.py --against resolves
# it): it rides here, where the pre-push hook (gate_scope's live line, with the
# landing's RANGE) and `make check-breaking` both reach it. CI's lint-python job
# runs it beside check_breaking_marks.py with the range that step computes.
check-breaking: ## (Quality) Refuse a RANGE commit (default origin/main..HEAD; RANGE must end at HEAD) that deletes a public-API golden line without a mark git-cliff's census counts, or carries a Corrects: footer that does not validate, or marks a commit breaking without a BREAKING CHANGE: remediation footer; and refuse a shrinking-rules list (scripts/shrinking_rules_baseline.txt) that counts more places of a rule and kind than the list at the merge base of RANGE's start and HEAD, or a rule and kind the list there lacks; and refuse a conformance promise that is gone or weaker than there without a `Conformance-loss:` footer that says why (scripts/check_conformance_losses.py)
	@$(SAY) "check-breaking-marks: $(RANGE)"
	@uv run python scripts/check_breaking_marks.py $(RANGE)
	@$(SAY) "shrinking rules: no rule counts more places of a kind than at the merge base of $(RANGE)"
	@uv run python scripts/check_shrinking_rules.py --against $(firstword $(subst .., ,$(RANGE)))
	@$(SAY) "conformance losses: no promise is gone or weaker than at the merge base of $(RANGE) without its line"
	@uv run python scripts/check_conformance_losses.py --against $(firstword $(subst .., ,$(RANGE)))

# BASE is honoured from the command line only (`$(origin BASE)` is `command line`):
# GNU Make imports the invoking shell's environment as variables, and one exported by a
# shell or an outer tool must not silently move the landing base.
gate-scope: ## (Quality) Classify the diff and print the exact gates for THIS commit and for the landing tip (BASE=origin/main). Refuses a dirty tracked tree: commit first.
	@uv run python scripts/gate_scope.py --base "$(if $(filter command line,$(origin BASE)),$(BASE),origin/main)"

# gate-tip refuses ANY command-line variable except the release's own knobs
# (RELEASE_VARIABLES: the release's own knobs, not a lane's behaviour). BASE is the
# runner's own control (the landing base), honoured from the command line like
# gate-scope's, and never a lane knob; the runner strips it from lane envs.
GATE_TIP_OVERRIDES = $(foreach n,$(filter-out BASE LOCAL_LANES $(RELEASE_VARIABLES),$(COMMAND_LINE_VARIABLES)),--overridden $(n))

# LOCAL_LANES="<lane key>;<lane key>" names hosted lanes (gate_scope.HOSTED_LANES keys; a whole lane
# stands for its hosted parts) to run here as well, under the lease and with a stamp like any bed lane; gate-tip
# refuses a value that is no hosted lane before it runs anything. It is a request to run more, never a
# knob of a lane, so the override guard above exempts it. Like BASE it counts only from the command
# line (an exported one is ignored), and it is passed as one shell word (a quote inside is escaped);
# gate_tip.py splits it at `;`.
LOCAL_LANE_ARGS = $(if $(filter command line,$(origin LOCAL_LANES)),$(if $(LOCAL_LANES),--local-lane $(call shell_word,$(LOCAL_LANES))))

gate-tip: ## (Quality) The landing's gate: run the oracle's tip lanes (the bed lanes that are neither hosted nor suspended) over merge-base(base, HEAD)..HEAD, the base being origin's main, fetched, unless BASE= names one, and stamp the committed tree per lane on green, then post the local-gate status. A tip that stamps no lane needs no local gate: it runs no lane, posts the status all the same, says so in one last line and exits 0 (GitHub posts the status for such a head once CI is green). The pre-push hook refuses an unstamped tip on every branch push, and any push to main; `make land` chains gate-tip, the push, the pull request and gate-status. Lanes already stamped for this tree are skipped. A hosted lane (`HOSTED_LANES`) is not required here: CI runs it and its `bed` check judges it. Refuses any other command-line variable. `LOCAL_LANES="<hosted lane key>;..."` also runs those hosted lanes here and posts their `bed-local/...` status. `uv run python scripts/gate_tip.py --force` re-runs, `--dry-run` only lists, `--timings [REV]` prints the stored lane timings of a rev's tree (the run ends with a table of the same shape).
	@uv run --locked python scripts/gate_tip.py --repo . --lab $(LAB_FILE_ARG) --remote origin --base "$(if $(filter command line,$(origin BASE)),$(BASE),)" $(GATE_TIP_OVERRIDES) $(LOCAL_LANE_ARGS)

gate-status: ## (Quality) Post the local-gate status for HEAD (every stamped lane green for its tree; no pull request needed), post the stamp store's bed-local/... evidence of the hosted lanes (`LOCAL_LANES=...` names more), and, when a pull request run exists, wait out or re-run its gate-admission job
	@uv run --locked python scripts/gate_tip.py --repo . --status --remote origin $(LOCAL_LANE_ARGS)

land: ## (Quality) The landing in one command, from a feature branch: gate-tip, push the branch, a DRAFT pull request (an existing pull request for the branch is left alone), then gate-status
	@b="$$(git branch --show-current)"; [ -n "$$b" ] && [ "$$b" != main ] || { echo "land: run on a feature branch (main takes no direct push)" >&2; exit 1; }
	@$(MAKE) gate-tip
	@git push -u origin "$$(git branch --show-current)"
	@gh pr view --json url -q .url >/dev/null 2>&1 || gh pr create --draft --fill
	@$(MAKE) gate-status

# ═══ Docs ═══════════════════════════════════════════════════════════════════

# schemas/support_matrix.json and its renderer are docs inputs like any page:
# docs/architecture/support-matrix.md is rendered from them at builder-inited, so a
# re-collated matrix has to re-trigger the build the same way editing a page does.
# The same renderer writes the command contract pages from the conformance
# contracts' `entries` markers, so tests/conformance/*.py are inputs too.
# schemas/kmodcov_matrix.json and its renderer are the same shape, for the
# instrumenting docs' kmodcov-matrix page: without both entries here, a release
# where `release-kmodcov-matrix` refreshes the artifact but no docs/** file
# changed leaves docs/_build/html/index.html newer than every listed input,
# `make docs` no-ops, and the release publishes a page disagreeing with the
# artifact it just committed. src/otto/check/proven.json and its renderer are the
# same shape again, for the setup checks' known-good environments page, and
# tach.toml with its renderer for the architecture docs' module dependencies page,
# and pyproject.toml with its renderer for the overview's supported-Python badge.
# The release-notes pages render from git history through scripts/render_release_notes.py,
# scripts/release_events.py and cliff.toml; history itself is docs/_build/.release-tags,
# a stamp rewritten only when the tag set changes (rule below), so a fetch that adds a
# tag rebuilds the docs and an ordinary commit does not.
# Every file under docs/examples is a literalinclude or a download-archive input,
# so editing one must rebuild the pages that show it (build output and bytecode
# excluded: they are not what a page shows). Only `.py` files under src/otto are globbed;
# any other file a page literalincludes (the starter, kmodcov.h, consumer.mk) is listed by
# name, and tests/unit/docs/test_sphinx_srcs_cover_included_sources.py fails on a missing one.
SPHINX_SRCS :=  docs/conf.py                        \
                $(shell find docs -name '*.rst')    \
                $(shell find docs -name '*.md')    \
                $(shell find docs/examples -type f -not -path '*/build/*' -not -path '*/__pycache__/*') \
                $(shell find src/otto -name '*.py') \
                src/otto/coverage/embedded_gcov/starter/cov_entry.c \
                src/otto/kmodcov/kmodcov.h          \
                src/otto/kmodcov/consumer.mk        \
                src/otto/templating/otto.libsonnet  \
                schemas/support_matrix.json         \
                scripts/render_support_matrix.py    \
                $(shell find tests/conformance -name '*.py') \
                tests/conformance/expected.toml     \
                schemas/kmodcov_matrix.json           \
                scripts/render_kmodcov_matrix.py      \
                src/otto/check/proven.json          \
                scripts/render_proven_range.py      \
                tach.toml                           \
                scripts/render_module_graph.py      \
                pyproject.toml                      \
                scripts/render_python_badge.py      \
                scripts/render_release_notes.py     \
                scripts/release_events.py           \
                scripts/docs_tree.py                \
                cliff.toml                          \
                docs/_build/.release-tags           \
                scripts/docs_api_reference.py       \
                scripts/docs_search.py              \
                scripts/check_docs_search.py        \
                $(shell find docs/_templates -type f) \
                docs/_static/custom.css             \
                scripts/build_example_archives.py   \
                api/public.toml                     \

docs: docs-lint docs-html doctest doctest-src ## (Docs) Build HTML docs + Sphinx & src doctests (sub-targets: docs-lint, docs-html, doctest, doctest-src, docs-inventories)

docs-lint:
	@$(SAY) "doc8 + markdown-doctest lint (docs/)"
	@uv run doc8 docs/
	@uv run python scripts/lint_markdown_doctests.py docs/
	@$(SAY) "version-literal + citation + dependency-table + air-gap wheel-matrix gates (docs/)"
	@uv run python scripts/lint_docs_versions.py docs/
	@uv run python scripts/lint_docs_citations.py
	@uv run python scripts/check_docs_dependency_table.py
	@uv run python scripts/check_docs_wheel_matrix.py
	@$(SAY) "docs example captures: labless drift check"
	@uv run python scripts/refresh_docs_captures.py --check --labless
	@$(SAY) "agent skills: generated SKILL.md drift check"
	@uv run python scripts/gen_agent_skills.py --check
	@$(SAY) "docs examples: hostless check"
	@uv run python scripts/check_docs_examples.py

docs-prose: ## (Docs) Vale prose lint on the docs lines this branch adds or edits since BASE (default origin/main); any finding fails (.vale.ini, scripts/vale_changed.py)
	@$(SAY) "vale: prose lint on changed docs lines"
	@uv run python scripts/vale_changed.py --base "$(if $(filter command line,$(origin BASE)),$(BASE),origin/main)"

docs-html: docs/_build/html/index.html
	@$(SAY) "api reference: stability marks and the pre-1.0 notice (built site)"
	@uv run python scripts/check_docs_api_marks.py docs/_build/html
	@$(SAY) "site search: finds pages from every directory depth (built site, headless Chromium)"
	@uv run python scripts/check_docs_search.py docs/_build/html
	@$(SAY) "agent-skill fragments: each shown on the page that includes it (built site)"
	@uv run python scripts/check_docs_fragments.py docs/_build/html

docs-inventories:
	@$(SAY) "fetching intersphinx inventories → docs/_inventories/"
	@mkdir -p docs/_inventories
	@curl -sSL --retry 3 -o docs/_inventories/python.inv     https://docs.python.org/3/objects.inv
	@curl -sSL --retry 3 -o docs/_inventories/typer.inv      https://typer.tiangolo.com/objects.inv
	@curl -sSL --retry 3 -o docs/_inventories/rich.inv       https://rich.readthedocs.io/en/stable/objects.inv
	@curl -sSL --retry 3 -o docs/_inventories/pydantic.inv   https://docs.pydantic.dev/latest/objects.inv
	@curl -sSL --retry 3 -o docs/_inventories/asyncssh.inv   https://asyncssh.readthedocs.io/en/stable/objects.inv
	@curl -sSL --retry 3 -o docs/_inventories/pytest.inv     https://docs.pytest.org/en/stable/objects.inv
	@curl -sSL --retry 3 -o docs/_inventories/telnetlib3.inv https://telnetlib3.readthedocs.io/en/latest/objects.inv
	@curl -sSL --retry 3 -o docs/_inventories/requests.inv   https://requests.readthedocs.io/en/latest/objects.inv

# -E (fresh env, no stale doctrees) + -a (write all) make a local build match
# CI's clean build, so incremental state can't mask or invent a warning. The
# output tree is removed first: -a rewrites every page but deletes none, and a
# page left behind by a moved or deleted .rst would be read by
# scripts/check_docs_api_marks.py, which checks every page of the built site.
#
# The dist prerequisites are load-bearing, not decorative: docs/conf.py runs
# scripts/capture_docs_media.py, which serves the built dist and photographs
# the REAL frontend through headless Chromium, so without these the docs build
# happily photographs whatever stale bundle is lying around — or, on a fresh
# worktree, none at all.
docs/_build/html/index.html: $(SPHINX_SRCS) $(DASHBOARD_DIST) $(COVAPP_DIST)
	@$(SAY) "sphinx-build html (clean rebuild, warnings are errors)"
	@rm -rf docs/_build/html
	@uv run sphinx-build -E -a -W -b html docs/ docs/_build/html

# The tag state the release-notes pages depend on, as the renderer itself spells it
# (--print-tag-state; never re-spell the git query here). The rule runs on every make
# (FORCE) but moves its output over the stamp only when the content differs, so the
# stamp's mtime, and with it the html rebuild above, moves only when a tag does.
docs/_build/.release-tags: FORCE
	@mkdir -p $(@D)
	@uv run python -m scripts.render_release_notes --print-tag-state > $@.tmp
	@if cmp -s $@.tmp $@; then rm -f $@.tmp; else mv $@.tmp $@; fi

FORCE:

doctest:
	@$(SAY) "sphinx-build doctest"
	@uv run sphinx-build -E -b doctest docs/ docs/_build/doctest

doctest-src:
	@$(SAY) "pytest --doctest-modules src/otto"
# `-p no:tach` re-stated: the -o override drops pyproject's addopts whole, and
# this venv can carry tach after a `uv run --group lint` (issue #193). Pinned
# by tests/unit/test_lane_invariants.py.
#
# HERMETIC, like the suite: collecting src/otto never loads tests/conftest.py,
# so its strip (every OTTO_* variable and OTTOPATH) does not run here, and a
# shell that sourced project_env hands the doctests OTTOPATH. No doctest reads a
# harness opt-in, so every OTTO_* variable and OTTOPATH go. `log_cli=false`
# because pytest's live-log handler re-installs its own capture stream over
# doctest's on every record: an example that logs at INFO loses the rest of its
# output ("Got nothing"). Both pinned
# by tests/unit/test_doctest_lane_hermeticity.py, as is the nox `docs` twin.
	@env $(foreach v,$(filter OTTO_% OTTOPATH,$(.VARIABLES)),-u $(v)) uv run pytest -p no:cacheprovider -o addopts="--doctest-modules -p no:tach" -o log_cli=false src/otto

agent-skills: ## (Docs) Regenerate src/otto/.agents/skills from scripts/agent_skills
	@$(SAY) "agent skills: regenerate from scripts/agent_skills"
	@uv run python scripts/gen_agent_skills.py

docs-captures: $(DASHBOARD_DIST) $(COVAPP_DIST) ## (Docs) Refresh EVERY docs example capture, bed included (needs the lab VMs)
	$(call bed_acquire_lab,docs-captures,$(CAPTURES_LABS))
	$(call bed_reap)
	$(call module_guests) $(call bed_fail)
	@$(SAY) "docs example captures: full refresh (bed)"
	@uv run python scripts/refresh_docs_captures.py $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

docs-captures-check: $(DASHBOARD_DIST) $(COVAPP_DIST) ## (Docs) Diff EVERY docs example capture against the bed. Hosted: GitHub runs it for src and example changes (`bed` check)
	$(call bed_acquire_lab,docs-captures-check,$(CAPTURES_LABS))
	$(call bed_reap)
	$(call module_guests) $(call bed_fail)
	@$(SAY) "docs example captures: full drift check (bed)"
	@uv run python scripts/refresh_docs_captures.py --check $(call bed_fail)
	$(call bed_reap)
	$(call bed_release)

# clean-web-assets is a prerequisite because the built frontend IS a generated
# artifact, and omitting it made this target quietly dishonest: a `make clean`
# followed by `make docs` used to keep serving a stale dashboard dist, because
# nothing in the clean removed it and the dist rule (see DASHBOARD_DIST) only
# rebuilt a MISSING bundle. Source-gated dist prerequisites now catch the stale
# case on their own, but "all generated artifacts" should still mean all of
# them. docs/_static/generated/ is the media capture's own output and is
# stamp-managed (it regenerates when its inputs move), so it stays.
clean: clean-web-assets ## (Dev) Remove all generated artifacts
	@$(SAY) "removing dist/ reports/ docs/_build/"
	@rm -rf dist
	@rm -rf reports
	@rm -rf docs/_build
# Reset the embedded-gcov submodule(s) to pristine. This discards the gcc-12+
# patch that product/build.sh applies; that patch is tracked
# (src/otto/coverage/embedded_gcov/) and re-applied idempotently on the next
# build, so resetting here keeps the submodule from drifting between builds (a
# stale patch/build is what desyncs .gcno and trips gcov's "stamp mismatch").
	@$(SAY) "resetting submodules to pristine"
	@git submodule foreach --recursive 'git reset --hard && git clean -fdx' >/dev/null

help: ## Show this help message
	@printf '\n\033[1mTesting\033[0m  (COUNT=N overrides iterations; omit the suffix to run all tiers)\n'
	@printf '  scope:  unit < integration < (all)   ·   unix · embedded   ·   hostless = no-VM CI gate\n'
	@printf '  \033[36m%-30s\033[0m %s\n' 'coverage-*'   'pinned Python + coverage    (bare coverage = BOTH languages: coverage-python, gated 96, + coverage-ts merged; hostless gated 94.75; coverage-bed = the bed half, uninstrumented pass/fail; its parts are coverage-bed-unix, -modules and -guests)'
	@printf '  \033[36m%-30s\033[0m %s\n' 'nox-*'        'every suffix, all Pythons   (bare nox = full on primary + hostless on rest; nox-full = full matrix)'
	@printf '  \033[36m%-30s\033[0m %s\n' 'stability-*'  'pytest-repeat soak          (unit · unix · tunnel · embedded; bare stability = all tiers)'
	@printf '  \033[36m%-30s\033[0m %s\n' 'chaos / chaos-embedded' 'tier-3 chaos lane (opt-in, bed-hostile; unix legs · zephyr console)'
	@printf '  \033[36m%-30s\033[0m %s\n' 'repeat'       'soak the full unit suite (pytest-repeat)'
	@awk 'BEGIN { FS=":.*?## "; n=split("Build & Release|Quality|Docs|Lab|Dev",order,"|") } /^[a-zA-Z_-]+:.*## \(/ { d=$$2; s=d; sub(/\).*/,"",s); sub(/^\(/,"",s); sub(/^\([^)]*\) */,"",d); items[s]=items[s] sprintf("  \033[36m%-16s\033[0m %s\n",$$1,d) } END { for(i=1;i<=n;i++) if(order[i] in items) printf "\n\033[1m%s\033[0m\n%s",order[i],items[order[i]] }' \
		$(MAKEFILE_LIST)
