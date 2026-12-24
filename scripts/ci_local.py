#!/usr/bin/env python3
"""Run CI's hostless jobs locally, read from ``.github/workflows/ci.yml`` itself.

``make ci-local`` is an optional pre-check: it runs the jobs a pull request's
CI runs, on the dev VM and with no lab, so that a red CI round shows up before
the push (docs/contributing.md, "Running CI's jobs locally"). It is not a gate,
and ``make gate-tip`` does not run it.

The jobs are not copied here. This script reads the workflow and runs each
job's own ``run:`` steps, with the workflow's, the job's and the step's
``env:`` plus ``CI=true`` and ``GITHUB_ACTIONS=true``, so a step CI changes runs
here as changed. What it cannot reproduce is named:

- ``SKIPPED``: the jobs it never runs, each with the reason;
- ``NO_OP_ACTIONS``: ``uses:`` steps the dev VM's provisioning stands in for (a
  local composite action is pinned in ``COMPOSITE_PINS`` to its file's digest);
  ``upload-artifact`` and ``download-artifact`` are copied through
  ``reports/ci-local/artifacts/``, which is how ``coverage-hostless`` gets the
  ``tests-primary`` legs' coverage data;
- ``SETUP_SKIPS``: ``run:`` steps that would install system packages;
- ``OVERRIDES``: steps that only make sense on a runner (they detach HEAD, or
  need root). Each is pinned to a digest of CI's step text, so an edit to the
  step fails the census until its override is read again.

Any other step whose text reaches for root or the system's apt configuration
(``DENIED``) is a census error, never a silent skip: ``CI=true`` is what lets
``scripts/ci_drop_unused_apt_sources.sh`` delete apt sources.

The census (``--check``, and the start of every run) fails when the workflow
holds a job, step, action, expression or condition the above does not account
for. ``tests/unit/scripts/test_ci_local.py`` runs it in the unit suite.

Three things differ from a runner on purpose:

- the checkout is the working tree at ``HEAD``, not a merge commit, so every
  range a step reads is ``merge-base(BASE, HEAD)..HEAD`` (``CHANGED_TESTS_RANGE``
  for the changed-test repeat, the base for ``check-breaking``, the prose lint
  and the import-budget delta);
- the web assets are removed first, as a fresh checkout has none, and the jobs
  that build them (``ASSET_BUILDERS``) run after every other job, so
  ``collect-check`` and the hostless lanes see the tree CI's do;
- a job not in ``LIGHT_JOBS`` (a test suite, a docs or wheel build, a measurement)
  never shares the VM with another such job,
  so a ``serial_timing`` leg is not starved; up to ``--jobs`` units run at once.

Usage::

    uv run python scripts/ci_local.py                  # the primary Python's checks
    uv run python scripts/ci_local.py --pythons all    # every Python's legs
    uv run python scripts/ci_local.py --only docs,lint-python
    uv run python scripts/ci_local.py --list           # what runs, what is skipped
    uv run python scripts/ci_local.py --check          # the census only

Exit status: 0 every check passed, 1 a check failed, 2 the census or the setup failed.
"""

import argparse
import contextlib
import fnmatch
import hashlib
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
from scripts.process_group import (  # noqa: E402 -- path set up above
    UndrainedError,
    drain_after_kill,
    group_alive,
    signal_group,
)
from tests._fixtures.gha_matrix import matrix_rows, render  # noqa: E402 -- path set up above

WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
OUT_DIR = REPO_ROOT / "reports" / "ci-local"
ARTIFACTS = OUT_DIR / "artifacts"
PRIMARY = "3.10"
"""The primary Python, noxfile.py's PRIMARY_PYTHON: the only one run by default."""
DEFAULT_TIMEOUT_MINUTES = 360
"""GitHub's limit for a job that names none."""
DEFAULT_WORKERS = 2
"""The xdist workers a ``-n auto`` leg starts here (``WORKERS=N``); a runner starts 4."""
TIMEOUT_SCALE = 3
"""A job's ``timeout-minutes`` is scaled by this here. CI's limit is set for a GitHub runner,
and the dev VM's four shared vCPUs run the unit suite several times slower (a full suite
timed out at CI's 60 minutes while other work shared the VM). A timeout here only stops a
hung job; it is no verdict about CI's limit."""
PULL_REQUEST_REF = "refs/pull/0/merge"
"""What ``github.ref`` reads: a pull request's, never ``main``'s."""

_CERTIFICATE = "a certificate over other jobs' results; this run's summary is the verdict"
SKIPPED: "dict[str, str]" = {
    "gate-admission": "waits for the local-gate status on GitHub; `make gate-tip` posts it",
    "playwright-version": "names the browser container for `dashboard`, which is skipped",
    "dashboard": "browser e2e in the Playwright container, three engines: `make dashboard`",
    "busybox": "the BusyBox artifact matrix, cold cache, x86_64 and arm64: `make busybox`",
    "hostless-primary": _CERTIFICATE,
    "hostless-canary": _CERTIFICATE,
    "hostless-interior": _CERTIFICATE,
    "import-budget": _CERTIFICATE,
    "report-failure": "files an issue when CI fails on main",
}
"""Every job ci-local never runs, and why; any other job is run, or fails the census."""

NO_OP_ACTIONS = (
    "actions/checkout@",
    "astral-sh/setup-uv@",
    "actions/setup-node@",
    "actions/cache@",
    "actions/cache/restore@",
    "actions/cache/save@",
    "./.github/actions/hostless-setup",
)
"""Actions the dev VM stands in for. The checkout is the working tree; the
Vagrantfile and ``make dev`` install uv, the Pythons, Node, strace and the
kmodcov compilers. A cache only saves a runner time (the import-budget base's
records stay under ``reports/budget/`` between local runs anyway)."""
COMPOSITE_PINS: "dict[str, str]" = {
    "./.github/actions/hostless-setup": "f51483bd4b63",
}
"""Each local composite action treated as a no-op, pinned to its ``action.yml``'s digest."""
UPLOAD = "actions/upload-artifact@"
DOWNLOAD = "actions/download-artifact@"

SETUP_SKIPS: "dict[str, str]" = {
    r"scripts/ci_apt_install\.sh graphviz": "the dev VM's provisioning installs graphviz",
}
"""``run:`` steps (full-text regexes) that install system packages, and why the VM needs none."""
DENIED = re.compile(
    r"\bsudo\b|\bapt-get\b|/etc/|ci_drop_unused_apt_sources|ci_apt_install"
    r"|\bgit\s+(?:checkout|switch|reset|clean|stash|config\s+--global)\b"
)
"""Text no ``run:`` step may run locally unless SETUP_SKIPS or OVERRIDES account for it:
root and the system's apt configuration, and git commands that move or rewrite the
developer's checkout (a runner's checkout is thrown away; this one is not)."""
RUNNER_VARIABLES = frozenset(
    {
        "GITHUB_OUTPUT",
        "GITHUB_ACTIONS",
        "GITHUB_EVENT_NAME",
        "GITHUB_SHA",
        "GITHUB_REF",
        "GITHUB_BASE_REF",
        "GITHUB_WORKSPACE",
        "RUNNER_TEMP",
    }
)
"""The ``$GITHUB_*``/``$RUNNER_*`` variables ci-local sets; reading another fails the census."""
_RUNNER_VARIABLE = re.compile(r"\$\{?((?:GITHUB|RUNNER)_[A-Z_]+)")


@dataclass(frozen=True)
class Override:
    """A local stand-in for one CI step, pinned to the step it replaces."""

    pin: str
    """The first 12 hex digits of sha256 over CI's ``run:`` text."""
    run: str
    why: str


OVERRIDES: "dict[tuple[str, str], Override]" = {
    ("lint-python", "check-breaking-marks — a public-API golden deletion must be marked"): Override(
        pin="23391af391c5",
        why="CI picks the range from the event and may detach HEAD; locally it is BASE..HEAD",
        run="""\
golden="$(mktemp)"
trap 'rm -f "$golden"' EXIT
if git show "HEAD:tests/unit/api_snapshot/public_api.txt" > "$golden" 2>/dev/null \\
    && grep -qxE '[[:space:]]*# api-snapshot v2[[:space:]]*' "$golden" \\
    && ! { [ "$(sed -n 1p "$golden")" = "# api-snapshot v2" ] \\
      && sed -n 2p "$golden" | grep -qxE '# producer-schema [0-9]+'; }; then
  echo "tests/unit/api_snapshot/public_api.txt: a v2 golden starts with" \\
    "'# api-snapshot v2' and then '# producer-schema <n>'; regenerate it with make api-snapshot"
  exit 1
fi
uv run python scripts/check_breaking_marks.py "$CI_LOCAL_BASE..HEAD"
""",
    ),
    (
        "budget-scope",
        "Ask gate_scope whether the diff can move the budget, and the delta which tag is the base",
    ): Override(
        pin="e0c7ce3a64b2",
        why="CI checks the head out detached; locally the head is HEAD and the base is BASE",
        run="""\
uv run --no-project --with tomli python scripts/gate_scope.py --budget-eligible \\
  --base "$CI_LOCAL_BASE" --tip HEAD >> "$GITHUB_OUTPUT"
REACH="$(uv run --no-project --with tomli python scripts/gate_scope.py --host-record-eligible \\
  --base "$CI_LOCAL_BASE" --tip HEAD)"
echo "host_record=${REACH#run=}" >> "$GITHUB_OUTPUT"
TAG="$(uv run --no-project --with tomli python scripts/import_budget_delta.py base-tag \\
  --rev "$CI_LOCAL_BASE")"
{
  echo "tag=$TAG"
  echo "base=$CI_LOCAL_BASE"
  echo "head=$(git rev-parse HEAD)"
} >> "$GITHUB_OUTPUT"
""",
    ),
    ("docs", "scripts/ci_drop_unused_apt_sources.sh"): Override(
        pin="3208f6401927",
        why="`--with-deps` and the apt clean-up need root; the dev VM has Chromium's libraries",
        run="uv run playwright install chromium\n",
    ),
}
"""Steps replaced locally, keyed by (job, ``step_key``): the step's name, else its first line."""

LIGHT_JOBS = frozenset(
    {"lint-python", "typecheck-python", "api-dump-invariance", "budget-scope", "coverage-hostless"}
)
"""Jobs that may run beside a heavy one: static checks and a coverage fold. Every
other job is heavy, a new one included, and heavy jobs run one at a time, so a
``serial_timing`` leg (wall-clock discriminators, run ``-n0``) never shares the
VM with a test suite, a docs build, venv builds or a measurement. The
``tests-primary`` rows must not overlap for a second reason: each writes
``reports/coverage/.coverage``."""
ASSET_BUILDERS = frozenset({"docs", "wheel-smoke"})
"""Jobs that build the web assets (``make web``; ``make wheel-smoke`` through the
dist rule). They start once every other unit has ended: CI's other jobs see a
checkout without the assets, and ``collect-check`` is there to prove it. A job
outside this set whose step names ``BUILDS_ASSETS`` fails the census."""
BUILDS_ASSETS = re.compile(
    r"\bmake(?:[ \t]+[^\s;&|]+)*?[ \t]+"
    r"(web|docs|docs-html|wheel-check|wheel-smoke|all|ci)(?=[\s;&|]|$)"
)
"""A make goal that builds the web assets."""
COMMAND_LINE_ONLY = ("PYTHONS", "JOBS", "ONLY", "BASE", "WORKERS")
"""``make ci-local``'s own variables. Make exports a command-line variable to the
recipe, and ``ONLY`` and ``BASE`` mean something to other targets, so no step sees them."""
PRIVATE_TMP = frozenset({"import-budget-delta"})
"""Jobs given a TMPDIR of their own: the delta measures under
``$TMPDIR/otto-budget-delta/<side>-<minor>/`` and removes what it finds there, so
two checkouts on one machine would remove each other's venvs."""
PRELUDE = (
    "make clean-web-assets",
    "rm -f reports/coverage/.coverage reports/coverage/.coverage.*",
)
"""Run once, before every job: a fresh checkout has no built web assets and no coverage data
(an earlier run's ``.coverage`` would satisfy a leg's ``test -f`` and be uploaded as its own)."""
LOCK_CHECK = "uv lock --check"
"""Run before anything else: with a stale lock, the first ``uv run`` of any job would rewrite
``uv.lock`` in the checkout, and lint-python's lock-check would then pass here and fail in CI."""
RUNNER_ONLY_ENV: "dict[str, str]" = {
    "OTTO_TEST_JSONNET_BINDING": "names the binding the markers install on x86_64 Linux",
}
"""Job env that holds only on a machine like CI's runners (x86_64 Linux); dropped elsewhere."""

_EXPR = re.compile(r"\$\{\{\s*(.*?)\s*\}\}")
_MINOR = re.compile(r"\b3\.1\d\b")
_IF_TERM = re.compile(r"^(?P<lhs>[\w.-]+)\s*(?P<op>==|!=)\s*'(?P<rhs>[^']*)'$")
_STEP_OUTPUT = re.compile(r"\$\{\{\s*steps\.([\w-]+)\.outputs\.([\w-]+)\s*\}\}")


class CensusError(Exception):
    """The workflow holds something ci-local cannot reproduce or account for."""


def pin_of(text: "str | bytes") -> str:
    """Return the 12-digit digest a pin compares."""
    data = text.encode() if isinstance(text, str) else text
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()[:12]


def load_workflow(path: Path = WORKFLOW) -> dict:
    """Return the workflow, parsed."""
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@dataclass
class Context:
    """What an expression or a condition resolves against."""

    row: "Mapping[str, object]" = field(default_factory=dict)
    base: str = "BASE"
    outputs: "Mapping[str, Mapping[str, str]]" = field(default_factory=dict)
    """Each ended job's outputs."""
    census: bool = False
    """In the census, a needed job's output is a placeholder: no job has run."""


def resolve(expr: str, ctx: Context) -> str:
    """Return the value of one ``${{ }}`` expression in a run step, an env value or an input."""
    if expr.startswith("matrix."):
        key = expr.removeprefix("matrix.")
        if key not in ctx.row:
            raise CensusError(f"${{{{ {expr} }}}}: the matrix row has no {key!r}")
        return str(ctx.row[key])
    if expr == "github.event_name":
        return "pull_request"
    if expr == "github.event.pull_request.base.sha":
        return ctx.base
    m = re.fullmatch(r"needs\.([\w-]+)\.outputs\.([\w-]+)", expr)
    if m:
        job, key = m.groups()
        if ctx.census:
            return f"<{job}.{key}>"
        return ctx.outputs.get(job, {}).get(key, "")
    raise CensusError(f"${{{{ {expr} }}}}: an expression ci-local does not reproduce")


def substitute(text: str, ctx: Context) -> str:
    """*text* with every ``${{ }}`` expression resolved."""
    return _EXPR.sub(lambda m: resolve(m.group(1), ctx), text)


def condition(text: "str | None", ctx: Context, *, failed: bool) -> bool:
    """Evaluate a job's or a step's ``if:`` for the terms CI's jobs use.

    Terms are joined by ``&&``. *failed* says whether an earlier step of the job
    (for a job: a needed job) failed; with no status term the condition holds
    only when nothing failed, as GitHub's implied ``success()``. A term
    ci-local cannot read is a census error.
    """
    expr = (text or "success()").strip()
    m = _EXPR.fullmatch(expr)
    if m:
        expr = m.group(1)
    status_seen = False
    verdict = True
    for raw in expr.split("&&"):
        term = raw.strip()
        if term in {"always()", "!cancelled()"}:
            status_seen = True
        elif term == "success()":
            status_seen = True
            verdict = verdict and not failed
        elif term == "failure()":
            status_seen = True
            verdict = verdict and failed
        else:
            t = _IF_TERM.match(term)
            if not t:
                raise CensusError(f"if: {text!r}: ci-local does not evaluate {term!r}")
            lhs, rhs = t.group("lhs"), t.group("rhs")
            if lhs == "github.ref":
                value = PULL_REQUEST_REF
            elif lhs.startswith("needs.") and ctx.census:
                resolve(lhs, ctx)
                value = rhs
            elif lhs.startswith(("matrix.", "needs.")) or lhs == "github.event_name":
                value = resolve(lhs, ctx)
            else:
                raise CensusError(f"if: {text!r}: ci-local does not know the value of {lhs!r}")
            equal = value == rhs
            verdict = verdict and (equal if t.group("op") == "==" else not equal)
    if not status_seen:
        verdict = verdict and not failed
    return verdict


def row_python(job_id: str, job: dict, row: "Mapping[str, object]") -> str:
    """Return the Python a row of *job* runs: its ``python``, else the one minor the job names."""
    if "python" in row:
        return str(row["python"])
    # An action's version (setup-node@v7.3.12) is no Python: leave `uses:` out.
    steps = [{k: v for k, v in s.items() if k != "uses"} for s in job.get("steps") or []]
    bare = {k: v for k, v in job.items() if k not in {"env", "steps"}}
    text = render(yaml.safe_dump({**bare, "steps": steps}), dict(row))
    minors = set(_MINOR.findall(text))
    if len(minors) > 1:
        raise CensusError(
            f"{job_id}: a row names {sorted(minors)}; ci-local cannot tell its Python"
        )
    return minors.pop() if minors else PRIMARY


def unit_name(job_id: str, job: dict, row: "Mapping[str, object]") -> str:
    """Return the check-run name GitHub shows for one row of *job*."""
    base = job.get("name", job_id)
    if not row:
        return base
    if "${{ matrix." in base:
        return render(base, dict(row))
    return f"{base} ({', '.join(str(v) for v in row.values())})"


@dataclass
class Step:
    """One step as ci-local runs it."""

    label: str
    kind: str
    """``run``, ``upload``, ``download``, ``no-op`` or ``setup-skip``."""
    run: str = ""
    env: "dict[str, str]" = field(default_factory=dict)
    if_: "str | None" = None
    id: "str | None" = None
    with_: "dict[str, str]" = field(default_factory=dict)
    note: str = ""


@dataclass
class Unit:
    """One row of one job: what CI shows as one check."""

    job_id: str
    name: str
    python: str
    row: "dict[str, object]"
    job: dict
    steps: "list[Step]"


def scalar(value: object) -> str:
    """Return a YAML scalar as GitHub reads it into a string: a boolean is ``true``/``false``."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def needs_of(job: dict) -> "list[str]":
    """Return the jobs *job* needs: ``needs:`` is a list or one name."""
    needs = job.get("needs") or []
    return [needs] if isinstance(needs, str) else [str(n) for n in needs]


def step_key(step: dict) -> str:
    """Return the step's name, else the first line of its ``run:`` (or its ``uses:``)."""
    if step.get("name"):
        return str(step["name"])
    lines = str(step.get("run") or "").strip().splitlines()
    return lines[0] if lines else str(step.get("uses", ""))


def classify_step(job_id: str, step: dict, ctx: Context) -> Step:
    """Classify one step, or raise CensusError naming what ci-local cannot reproduce."""
    label = substitute(
        step_key(step) if "run" in step else str(step.get("name") or step["uses"]), ctx
    )
    for key in ("shell", "working-directory", "continue-on-error", "timeout-minutes"):
        if key in step:
            raise CensusError(f"{job_id}: step {label!r}: ci-local does not reproduce `{key}:`")
    env = {str(k): scalar(v) for k, v in (step.get("env") or {}).items()}
    for value in env.values():
        substitute(value, ctx)  # an unknown expression fails here, in the census
    if_ = step.get("if")
    condition(if_, ctx, failed=False)  # an unreadable term fails here, in the census
    common = {"label": label, "env": env, "if_": if_, "id": step.get("id")}
    if "uses" in step:
        uses = str(step["uses"])
        if uses.startswith((UPLOAD, DOWNLOAD)):
            with_ = {str(k): scalar(v) for k, v in (step.get("with") or {}).items()}
            for value in with_.values():
                substitute(value, ctx)
            return Step(
                kind="upload" if uses.startswith(UPLOAD) else "download", with_=with_, **common
            )
        if uses.startswith(NO_OP_ACTIONS):
            if uses.startswith("./"):
                pinned = COMPOSITE_PINS.get(uses)
                actual = pin_of((REPO_ROOT / uses / "action.yml").read_bytes())
                if pinned != actual:
                    raise CensusError(
                        f"{job_id}: the composite action {uses} changed (digest {actual}, pinned "
                        f"{pinned}): check the dev VM still provides what it installs, then "
                        "update COMPOSITE_PINS in scripts/ci_local.py"
                    )
            return Step(kind="no-op", note=uses, **common)
        raise CensusError(
            f"{job_id}: step {label!r}: ci-local does not account for the action {uses!r}"
        )
    text = str(step["run"])
    override = OVERRIDES.get((job_id, step_key(step)))
    if override is not None:
        if pin_of(text) != override.pin:
            raise CensusError(
                f"{job_id}: step {label!r} changed in ci.yml (digest {pin_of(text)}, override "
                f"pinned {override.pin}): read the step again, then update its override and pin "
                "in OVERRIDES (scripts/ci_local.py)"
            )
        return Step(kind="run", run=override.run, note=f"replaced: {override.why}", **common)
    for pattern, why in SETUP_SKIPS.items():
        if re.fullmatch(pattern, text.strip()):
            return Step(kind="setup-skip", note=why, **common)
    if DENIED.search(text):
        raise CensusError(
            f"{job_id}: step {label!r} reaches for root, the system's apt configuration or "
            "the checkout's git state; ci-local runs no such step: add it to SETUP_SKIPS or "
            "OVERRIDES (scripts/ci_local.py)"
        )
    unknown = sorted(set(_RUNNER_VARIABLE.findall(text)) - RUNNER_VARIABLES)
    if unknown:
        raise CensusError(
            f"{job_id}: step {label!r} reads {', '.join(unknown)}, which ci-local does not set "
            "(RUNNER_VARIABLES in scripts/ci_local.py)"
        )
    substitute(text, ctx)
    return Step(kind="run", run=text, **common)


def plan(
    workflow: dict, *, pythons: "Iterable[str] | None" = None, base: str = "BASE"
) -> "list[Unit]":
    """Return the units of the run jobs for *pythons* (every one when None), in workflow order.

    Every row of every job is classified whatever *pythons* is, so this is the
    census: it raises CensusError for anything ci-local does not account for.
    """
    jobs = workflow["jobs"]
    stale = sorted(set(SKIPPED) - set(jobs))
    if stale:
        raise CensusError(f"SKIPPED names jobs ci.yml no longer has: {stale}")
    stale = sorted((ASSET_BUILDERS | LIGHT_JOBS | PRIVATE_TMP) - set(jobs))
    if stale:
        raise CensusError(f"scripts/ci_local.py names jobs ci.yml no longer has: {stale}")
    for key in ("defaults",):
        if key in workflow:
            raise CensusError(f"ci.yml: ci-local does not reproduce a workflow-level `{key}:`")
    for value in (workflow.get("env") or {}).values():
        if _EXPR.search(scalar(value)):
            raise CensusError(
                f"ci.yml: a workflow-level env value ci-local cannot resolve: {value!r}"
            )
    used: "set[tuple[str, str]]" = set()
    units = []
    for job_id, job in jobs.items():
        if job_id in SKIPPED:
            continue
        try:
            units.extend(_plan_job(job_id, job, jobs, pythons, base, used))
        except CensusError as exc:
            raise CensusError(
                str(exc) if str(exc).startswith(f"{job_id}:") else f"{job_id}: {exc}"
            ) from None
    unused = sorted(k for k in OVERRIDES if k not in used)
    if unused:
        raise CensusError(f"OVERRIDES names steps ci.yml no longer has: {unused}")
    return units


def _plan_job(
    job_id: str,
    job: dict,
    jobs: dict,
    pythons: "Iterable[str] | None",
    base: str,
    used: "set[tuple[str, str]]",
) -> "list[Unit]":
    """One run job's units; adds the override keys its steps use to *used*."""
    units = []
    for key in ("container", "services", "continue-on-error", "defaults", "uses"):
        if key in job:
            raise CensusError(
                f"{job_id}: ci-local does not reproduce `{key}:`; skip the job or support it"
            )
    if not job.get("steps"):
        raise CensusError(f"{job_id}: a job with no steps; ci-local would report it green unrun")
    if "exclude" in ((job.get("strategy") or {}).get("matrix") or {}):
        raise CensusError(f"{job_id}: ci-local does not reproduce a matrix `exclude:`")
    if not str(job.get("runs-on", "")).startswith("ubuntu-"):
        raise CensusError(
            f"{job_id}: runs on {job.get('runs-on')!r}; ci-local runs Ubuntu jobs only"
        )
    if job_id not in ASSET_BUILDERS:
        for step in job["steps"]:
            if BUILDS_ASSETS.search(str(step.get("run") or "")):
                raise CensusError(
                    f"{job_id}: step {step_key(step)!r} builds the web assets; add the job to "
                    "ASSET_BUILDERS (scripts/ci_local.py) so it runs after the rest"
                )
    for need in needs_of(job):
        if need not in jobs:
            raise CensusError(f"{job_id}: needs an unknown job {need!r}")
    condition(job.get("if"), Context(census=True, base=base), failed=False)
    for key, value in (job.get("outputs") or {}).items():
        if not _STEP_OUTPUT.fullmatch(str(value)):
            raise CensusError(f"{job_id}: output {key!r} is not one step's output: {value!r}")
    for row in matrix_rows(job) or [{}]:
        ctx = Context(row=row, base=base, census=True)
        python = row_python(job_id, job, row)
        for value in (job.get("env") or {}).values():
            substitute(scalar(value), ctx)
        steps = [classify_step(job_id, s, ctx) for s in job.get("steps") or []]
        used.update((job_id, step_key(s)) for s in job.get("steps") or [] if "run" in s)
        if pythons is None or python in pythons:
            units.append(Unit(job_id, unit_name(job_id, job, row), python, dict(row), job, steps))
    return units


def census(workflow: "dict | None" = None) -> "list[Unit]":
    """Check that ci-local accounts for every job and step, on every Python; return every unit."""
    return plan(workflow if workflow is not None else load_workflow())


def all_minors(units: "Iterable[Unit]") -> "list[str]":
    """Every Python the units name, oldest first."""
    return sorted({u.python for u in units}, key=lambda v: tuple(int(p) for p in v.split(".")))


def with_needs(
    chosen: "list[Unit]", everything: "list[Unit]", pythons: "Iterable[str]"
) -> "list[Unit]":
    """Return *chosen* and the units of every job they need, in plan order.

    A needed job runs on the chosen Pythons where it has rows for them, and on
    every row where it has none (``budget-scope`` runs once, for every leg).
    """
    wanted = set(pythons)
    jobs_of = {u.job_id: u.job for u in everything}
    needed: "set[str]" = set()
    todo = [u.job_id for u in chosen]
    while todo:
        for need in needs_of(jobs_of[todo.pop()]):
            if need in jobs_of and need not in needed:
                needed.add(need)
                todo.append(need)
    keep = {id(u) for u in chosen}
    for job_id in needed:
        rows = [u for u in everything if u.job_id == job_id]
        on_wanted = [u for u in rows if u.python in wanted]
        keep.update(id(u) for u in (on_wanted or rows))
    return [u for u in everything if id(u) in keep]


# ─── running ────────────────────────────────────────────────────────────────


def git(*args: str) -> str:
    """Run git in the checkout and return its stripped stdout."""
    # A fixed git command line, no shell.
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def base_env(
    workflow: dict,
    base: str,
    *,
    head: str = "HEAD",
    base_ref: str = "main",
    workers: int = DEFAULT_WORKERS,
) -> "dict[str, str]":
    """Return the environment every step starts from: ours, the workflow's, a runner's."""
    env = dict(os.environ)
    for name in ("MAKELEVEL", "MAKEFLAGS", "MFLAGS", "GITHUB_OUTPUT", *COMMAND_LINE_ONLY):
        env.pop(name, None)
    for k, v in (workflow.get("env") or {}).items():
        env[str(k)] = scalar(v)  # an empty value stays set and empty, as on a runner
    env.update(
        {
            "CI": "true",
            "GITHUB_ACTIONS": "true",
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_SHA": head,
            "GITHUB_REF": PULL_REQUEST_REF,
            "GITHUB_BASE_REF": base_ref,
            "GITHUB_WORKSPACE": str(REPO_ROOT),
            "RUNNER_TEMP": str(OUT_DIR / "runner-temp"),
            "CI_LOCAL_BASE": base,
            # A pull request's checkout is the merge commit, and the repeat reads its
            # first parent; here the pull request's files are BASE..HEAD.
            "CHANGED_TESTS_RANGE": f"{base}..HEAD",
            # What the repo-wide `-n auto` starts: a runner's 4 workers, ~650 MB each on the
            # unit suite, outgrow dev's shared ottodev memory cap (3.5 GB) and are OOM-killed.
            "PYTEST_XDIST_AUTO_NUM_WORKERS": str(workers),
        }
    )
    return env


def upload(step: Step, log: "Callable[[str], None]") -> bool:
    """``actions/upload-artifact``: copy the matched files into the artifact's directory."""
    name = step.with_["name"]
    patterns = step.with_["path"].split()
    found = sorted({p for pattern in patterns for p in REPO_ROOT.glob(pattern)})
    if step.with_.get("include-hidden-files", "false") != "true":
        found = [p for p in found if not p.name.startswith(".")]
    dest = ARTIFACTS / name
    shutil.rmtree(dest, ignore_errors=True)
    if not found:
        log(f"upload {name}: no file matches {patterns}\n")
        return step.with_.get("if-no-files-found", "warn") != "error"
    dest.mkdir(parents=True)
    for p in found:
        if p.is_dir():
            shutil.copytree(p, dest / p.name, dirs_exist_ok=True)
        else:
            shutil.copy2(p, dest / p.name)
    log(f"upload {name}: {len(found)} path(s) -> {dest.relative_to(REPO_ROOT)}\n")
    return True


def download(step: Step, log: "Callable[[str], None]") -> bool:
    """``actions/download-artifact``: copy each matching artifact into ``<path>/<name>/``."""
    pattern = step.with_.get("pattern") or step.with_.get("name") or "*"
    dest = REPO_ROOT / step.with_.get("path", ".")
    names = sorted(p.name for p in ARTIFACTS.glob("*") if fnmatch.fnmatchcase(p.name, pattern))
    if not names:
        log(f"download {pattern}: no artifact matches\n")
        return False
    for name in names:
        shutil.rmtree(dest / name, ignore_errors=True)
        shutil.copytree(ARTIFACTS / name, dest / name)
    log(f"download {pattern}: {', '.join(names)} -> {dest.relative_to(REPO_ROOT)}\n")
    return True


@dataclass
class Result:
    """How one unit ended."""

    unit: Unit
    verdict: str
    """``ok``, ``failed``, ``timeout`` or ``skipped``."""
    seconds: float = 0.0
    log: "Path | None" = None
    reason: str = ""
    outputs: "dict[str, str]" = field(default_factory=dict)


def slug(name: str) -> str:
    """Return a file-name-safe form of a check name."""
    return re.sub(r"[^\w.-]+", "_", name).strip("_")


def parse_outputs(text: str) -> "dict[str, str]":
    """Return the outputs a step wrote: ``key=value`` lines and ``key<<DELIMITER`` blocks."""
    outputs: "dict[str, str]" = {}
    lines = iter(text.splitlines())
    for line in lines:
        key, sep, value = line.partition("=")
        if "<<" in line and (not sep or "<<" in key):
            key, _, delimiter = line.partition("<<")
            body = []
            for inner in lines:
                if inner == delimiter:
                    break
                body.append(inner)
            outputs[key.strip()] = "\n".join(body)
        elif sep:
            outputs[key.strip()] = value
    return outputs


_LIVE: "set[subprocess.Popen[bytes]]" = set()
_LIVE_LOCK = threading.Lock()
_STOPPING = threading.Event()


TERM_GRACE_S = 10.0
"""How long a step's process group has to leave after SIGTERM before SIGKILL."""


def _end_group(proc: "subprocess.Popen[bytes]") -> None:
    """Stop every process left in *proc*'s group: TERM, then the shared SIGKILL drain.

    The wait reaps the step's own shell as it goes: unreaped, it is a zombie
    that keeps its group alive, and the grace would always run out. Past the
    grace, scripts/process_group.py's :func:`drain_after_kill` kills and drains
    the group, raising :class:`UndrainedError` naming what survived.
    """
    from otto.utils import WaitTimeoutError, wait_for  # the one poll-until-deadline spelling

    def gone() -> bool:
        return proc.poll() is not None and not group_alive(proc.pid)

    with contextlib.suppress(PermissionError):  # a member we may not signal: the drain names it
        signal_group(proc.pid, signal.SIGTERM)
    try:
        wait_for(gone, TERM_GRACE_S, on_timeout="step group still running after SIGTERM")
    except WaitTimeoutError:
        drain_after_kill(proc)


def bash(script: str, env: "Mapping[str, str]", out: IO[str], timeout: float) -> int:
    """Run *script* as GitHub runs a ``run:`` step (``bash -eo pipefail``) in the checkout.

    The step gets a process group of its own, ended with the step as a runner
    ends a job's processes, so a pytest worker it leaves behind or a timeout
    cannot keep running beside the next step. Raises TimeoutExpired after *timeout*.
    """
    with _LIVE_LOCK:
        if _STOPPING.is_set():
            raise KeyboardInterrupt
        # The workflow's own step text: running it is this script's purpose.
        proc = subprocess.Popen(  # noqa: S603
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],  # noqa: S607
            cwd=REPO_ROOT,
            env=dict(env),
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        _LIVE.add(proc)
    try:
        return proc.wait(timeout=max(timeout, 1))
    finally:
        _end_group(proc)
        with _LIVE_LOCK:
            _LIVE.discard(proc)


def end_every_step() -> None:
    """End every running step's process group, and start no other (an interrupted run)."""
    with _LIVE_LOCK:
        _STOPPING.set()
        procs = list(_LIVE)
    for proc in procs:
        _end_group_reporting(proc)


def _end_group_reporting(proc: "subprocess.Popen[bytes]") -> None:
    """:func:`_end_group`, printing an undrained group so the other steps still get ended."""
    try:
        _end_group(proc)
    except UndrainedError as exc:
        print(f"ci-local: {exc}", file=sys.stderr)


def run_unit(unit: Unit, env0: "Mapping[str, str]", ctx: Context, stop: threading.Event) -> Result:
    """Run one unit's steps as GitHub would, logging to ``reports/ci-local/<check>.log``."""
    log_path = OUT_DIR / f"{slug(unit.name)}.log"
    timeout = 60 * TIMEOUT_SCALE * int(unit.job.get("timeout-minutes", DEFAULT_TIMEOUT_MINUTES))
    start = time.monotonic()
    failed_at = ""
    step_outputs: "dict[str, dict[str, str]]" = {}
    private_tmp = tempfile.mkdtemp(prefix="ci-local-") if unit.job_id in PRIVATE_TMP else None
    try:
        with log_path.open("w", encoding="utf-8") as fh:

            def log(text: str) -> None:
                fh.write(text)
                fh.flush()

            env = dict(env0)
            env.update(
                {str(k): substitute(scalar(v), ctx) for k, v in (unit.job.get("env") or {}).items()}
            )
            if not (sys.platform == "linux" and platform.machine() == "x86_64"):
                for name in RUNNER_ONLY_ENV:
                    env.pop(name, None)
            if private_tmp:
                env["TMPDIR"] = private_tmp
            for n, step in enumerate(unit.steps):
                if stop.is_set():
                    return Result(
                        unit, "skipped", time.monotonic() - start, log_path, "interrupted"
                    )
                if not condition(step.if_, ctx, failed=bool(failed_at)):
                    why = f"if: {step.if_}" if step.if_ else "an earlier step failed"
                    log(f"\n=== skipped ({why}): {step.label}\n")
                    continue
                if step.kind in {"no-op", "setup-skip"}:
                    log(f"\n=== {step.kind}: {step.label} ({step.note})\n")
                    continue
                log(f"\n=== {step.label}" + (f" ({step.note})" if step.note else "") + "\n")
                if step.kind in {"upload", "download"}:
                    with_ = {k: substitute(v, ctx) for k, v in step.with_.items()}
                    resolved = Step(label=step.label, kind=step.kind, with_=with_)
                    ok = (upload if step.kind == "upload" else download)(resolved, log)
                else:
                    output_file = OUT_DIR / "outputs" / f"{slug(unit.name)}-{n}.txt"
                    output_file.parent.mkdir(parents=True, exist_ok=True)
                    output_file.write_text("")
                    try:
                        step_env = {k: substitute(v, ctx) for k, v in step.env.items()}
                        rc = bash(
                            substitute(step.run, ctx),
                            {**env, **step_env, "GITHUB_OUTPUT": str(output_file)},
                            fh,
                            timeout - (time.monotonic() - start),
                        )
                    except subprocess.TimeoutExpired:
                        limit = f"{timeout // 60} min, {TIMEOUT_SCALE}x CI's limit"
                        log(f"\n=== timed out after {limit}\n")
                        return Result(
                            unit, "timeout", time.monotonic() - start, log_path, step.label
                        )
                    if step.id:
                        step_outputs[step.id] = parse_outputs(output_file.read_text())
                    ok = rc == 0
                    if not ok:
                        log(f"\n=== exit {rc}: {step.label}\n")
                if not ok and not failed_at:
                    failed_at = step.label
    finally:
        if private_tmp:
            shutil.rmtree(private_tmp, ignore_errors=True)
    outputs = {}
    for key, value in (unit.job.get("outputs") or {}).items():
        m = _STEP_OUTPUT.fullmatch(str(value))
        if m:
            outputs[key] = step_outputs.get(m.group(1), {}).get(m.group(2), "")
    verdict = "failed" if failed_at else "ok"
    return Result(unit, verdict, time.monotonic() - start, log_path, failed_at, outputs)


class Scheduler:
    """Run units over the DAG of ``needs:``, *jobs* at a time, one heavy unit at a time."""

    def __init__(
        self,
        units: "list[Unit]",
        *,
        env: "Mapping[str, str]",
        base: str,
        jobs: int,
        say: "Callable[[str], None]",
    ) -> None:
        self.units = units
        self.env = env
        self.base = base
        self.jobs = max(1, jobs)
        self.say = say
        self.results: "dict[int, Result]" = {}
        self.cond = threading.Condition()
        self.heavy_busy = False
        self.stop = threading.Event()
        self.t0 = time.monotonic()
        self.planned_jobs = {u.job_id for u in units}
        self.after_builders = self._dependents(ASSET_BUILDERS)

    def _dependents(self, roots: "Iterable[str]") -> "set[str]":
        """Return the planned jobs that need any of *roots*, directly or through others."""
        found: "set[str]" = set()
        frontier = set(roots)
        while frontier:
            frontier = {
                u.job_id
                for u in self.units
                if u.job_id not in found and set(needs_of(u.job)) & frontier
            }
            found |= frontier
        return found

    def ctx(self, unit: Unit) -> Context:
        """Return what *unit* resolves against: its row and the outputs of every job that ended."""
        outputs: "dict[str, dict[str, str]]" = {}
        for i, r in self.results.items():
            outputs.setdefault(self.units[i].job_id, {}).update(r.outputs)
        return Context(row=unit.row, base=self.base, outputs=outputs)

    def state(self, i: int) -> "tuple[bool, str | None]":
        """(ready, skip reason). Ready once every planned unit of every needed job ended."""
        unit = self.units[i]
        needs = [n for n in needs_of(unit.job) if n in self.planned_jobs]
        failed_need = False
        for j, other in enumerate(self.units):
            if other.job_id in needs:
                if j not in self.results:
                    return False, None
                failed_need = failed_need or self.results[j].verdict != "ok"
        if unit.job_id in ASSET_BUILDERS and any(
            j not in self.results
            for j, u in enumerate(self.units)
            if u.job_id not in ASSET_BUILDERS and u.job_id not in self.after_builders
        ):
            return False, None
        if not condition(unit.job.get("if"), self.ctx(unit), failed=failed_need):
            return True, ("a needed job failed" if failed_need else f"if: {unit.job.get('if')}")
        return True, None

    def stamp(self) -> str:
        """Minutes and seconds since the run started."""
        s = int(time.monotonic() - self.t0)
        return f"[{s // 60:02d}:{s % 60:02d}]"

    def run(self) -> "list[Result]":
        """Run every unit; return their results in plan order."""
        pending = list(range(len(self.units)))
        running: "set[int]" = set()

        def work(i: int, ctx: Context) -> None:
            unit = self.units[i]
            try:
                result = run_unit(unit, self.env, ctx, self.stop)
            except Exception as exc:  # noqa: BLE001 -- a crash in one unit is that unit's red
                result = Result(unit, "failed", reason=f"ci-local crashed: {exc!r}")
            with self.cond:
                self.results[i] = result
                running.discard(i)
                if unit.job_id not in LIGHT_JOBS:
                    self.heavy_busy = False
                why = f"  ({result.reason})" if result.reason else ""
                self.say(
                    f"{self.stamp()} {result.verdict:<7} {unit.name}  {result.seconds:.0f}s{why}"
                )
                self.cond.notify_all()

        try:
            with self.cond:
                while pending or running:
                    progressed = False
                    for i in list(pending):
                        if len(running) >= self.jobs:
                            break
                        ready, skip = self.state(i)
                        if not ready:
                            continue
                        unit = self.units[i]
                        if skip is not None:
                            pending.remove(i)
                            self.results[i] = Result(unit, "skipped", reason=skip)
                            self.say(f"{self.stamp()} skipped {unit.name}  ({skip})")
                            progressed = True
                            continue
                        heavy = unit.job_id not in LIGHT_JOBS
                        if heavy and self.heavy_busy:
                            continue
                        self.heavy_busy = self.heavy_busy or heavy
                        pending.remove(i)
                        running.add(i)
                        self.say(f"{self.stamp()} start   {unit.name}")
                        threading.Thread(target=work, args=(i, self.ctx(unit)), daemon=True).start()
                        progressed = True
                    if not progressed and not running:
                        # Nothing runs and nothing can start: never wait forever.
                        for i in pending:
                            self.results[i] = Result(
                                self.units[i], "failed", reason="ci-local could not schedule it"
                            )
                        pending.clear()
                    elif not progressed:
                        self.cond.wait()
        except KeyboardInterrupt:
            self.stop.set()
            end_every_step()
            raise
        return [self.results[i] for i in range(len(self.units))]


def print_plan(units: "list[Unit]", workflow: dict, say: "Callable[[str], None]") -> None:
    """Print what a run would do: the checks and their steps, then what is skipped and why."""
    say("Runs (one line per CI check; --pythons all adds the other Pythons' legs):")
    for unit in units:
        ctx = Context(row=unit.row)
        steps = [
            s.label
            for s in unit.steps
            if s.kind in {"run", "upload", "download"} and condition(s.if_, ctx, failed=False)
        ]
        say(f"  {unit.name}  [Python {unit.python}]: {' · '.join(steps)}")
    say("Skips:")
    for job_id in workflow["jobs"]:
        if job_id in SKIPPED:
            say(f"  {job_id}: {SKIPPED[job_id]}")
    say(f"First, once: {', '.join(PRELUDE)} (a fresh checkout has no built web assets)")
    say(
        f"Last, after every other check: {', '.join(sorted(ASSET_BUILDERS))} "
        "(they build the web assets)"
    )
    for (job_id, name), o in OVERRIDES.items():
        say(f"Replaced: {job_id} / {name or '(unnamed step)'}: {o.why}")


def summary(results: "list[Result]", wall: float, say: "Callable[[str], None]") -> int:
    """Print the verdict table and the red checks' log tails; return the exit status."""
    say("")
    say(f"{'verdict':<8} {'seconds':>7}  check")
    for r in results:
        say(
            f"{r.verdict:<8} {r.seconds:>7.0f}  {r.unit.name}"
            + (f"  ({r.reason})" if r.reason else "")
        )
    red = [r for r in results if r.verdict in {"failed", "timeout"}]
    for r in red:
        if r.log and r.log.exists():
            say(f"\n--- {r.unit.name}: the end of {r.log.relative_to(REPO_ROOT)}")
            for line in r.log.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]:
                say(f"    {line}")
    m, s = divmod(int(wall), 60)
    skipped = sum(r.verdict == "skipped" for r in results)
    say(
        f"\nci-local: {'red' if red else 'green'}: {len(red)} red, {skipped} skipped, "
        f"{len(results) - len(red) - skipped} green, {m}m{s:02d}s"
    )
    return 1 if red else 0


def parse_pythons(value: str, minors: "list[str]") -> "list[str]":
    """``all``, or a comma- or space-separated list of minors the workflow runs."""
    if value.strip() == "all":
        return minors
    chosen = [v for v in re.split(r"[,\s]+", value.strip()) if v]
    unknown = sorted(set(chosen) - set(minors))
    if unknown:
        raise SystemExit(
            f"ci-local: no CI check runs Python {', '.join(unknown)} (they run {', '.join(minors)})"
        )
    return chosen


def main(argv: "list[str] | None" = None) -> int:
    """Run the census, then CI's hostless jobs; see the module docstring."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--pythons", default=PRIMARY, help=f"`all` or a list of minors (default {PRIMARY})"
    )
    parser.add_argument(
        "--only", default="", help="comma-separated job ids or check names, plus what they need"
    )
    parser.add_argument(
        "--jobs", type=int, default=2, help="checks at a time (default 2; one heavy at a time)"
    )
    parser.add_argument("--base", default="origin/main", help="diff against merge-base(BASE, HEAD)")
    parser.add_argument(
        "--no-fetch", action="store_true", help="use the local origin/ ref without fetching it"
    )
    parser.add_argument(
        "--list", action="store_true", help="print what would run and what is skipped"
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"xdist workers for a `-n auto` leg (default {DEFAULT_WORKERS}; a runner starts 4)",
    )
    parser.add_argument("--check", action="store_true", help="run the census only")
    args = parser.parse_args(argv)

    def say(text: str) -> None:
        print(text, flush=True)

    workflow = load_workflow()
    try:
        everything = census(workflow)
    except CensusError as exc:
        say(f"ci-local: census failed: {exc}")
        return 2
    if args.check:
        say(
            f"ci-local: census ok: {len(everything)} checks "
            f"from {len(workflow['jobs'])} jobs accounted for"
        )
        return 0
    pythons = parse_pythons(args.pythons, all_minors(everything))
    units = [u for u in everything if u.python in pythons]
    if args.only:
        wanted = {w.strip() for w in args.only.split(",") if w.strip()}
        unknown = sorted(wanted - {u.job_id for u in everything} - {u.name for u in everything})
        if unknown:
            say(f"ci-local: --only names no job or check: {', '.join(unknown)}")
            say(f"  jobs: {', '.join(dict.fromkeys(u.job_id for u in everything))}")
            return 2
        units = [u for u in units if u.job_id in wanted or u.name in wanted]
        if not units:
            say(f"ci-local: --only {args.only} names no check on Python {', '.join(pythons)}")
            return 2
    units = with_needs(units, everything, pythons)
    if args.list:
        print_plan(units, workflow, say)
        return 0

    if not args.no_fetch and args.base.startswith("origin/"):
        branch = args.base.removeprefix("origin/")
        try:
            git("fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
        except subprocess.CalledProcessError as exc:
            say(f"ci-local: could not fetch {args.base}, using the local ref: {exc.stderr.strip()}")
    try:
        base = git("merge-base", args.base, "HEAD")
    except subprocess.CalledProcessError as exc:
        say(f"ci-local: no merge base with {args.base}: {exc.stderr.strip()}")
        return 2
    tracked_before = git("status", "--porcelain", "--untracked-files=no")
    if tracked_before:
        say("ci-local: the tree has uncommitted changes. The tests see them; check-breaking, the")
        say("  prose lint, the import-budget delta and the changed-test repeat read commits only.")
    shutil.rmtree(OUT_DIR, ignore_errors=True)
    OUT_DIR.mkdir(parents=True)
    env = base_env(
        workflow,
        base,
        head=git("rev-parse", "HEAD"),
        base_ref=args.base.rpartition("/")[2],
        workers=args.workers,
    )
    (OUT_DIR / "runner-temp").mkdir()
    untracked = git("ls-files", "--others", "--exclude-standard", "--", "src", "tests", "scripts")
    if untracked:
        say("ci-local: untracked files the tests see and CI's checkout lacks (`git add`?):")
        say("\n".join(f"    {line}" for line in untracked.splitlines()[:20]))
    say(
        f"ci-local: {len(units)} checks on Python {', '.join(pythons)}, "
        f"base {base[:12]} (merge-base with {args.base})"
    )
    say(
        f"ci-local: logs in {OUT_DIR.relative_to(REPO_ROOT)}/; "
        f"skipped: {', '.join(SKIPPED)} (--list says why)"
    )
    t0 = time.monotonic()
    with (OUT_DIR / "prelude-lock-check.log").open("w", encoding="utf-8") as fh:
        if bash(LOCK_CHECK, env, fh, 300) != 0:
            say("ci-local: uv.lock does not match pyproject.toml, so CI's lint-python fails at")
            say("  lock-check, and every `uv run` here would rewrite uv.lock.")
            say("  Run `uv lock` and commit the lock first.")
            return 2
    for step in PRELUDE:
        with (OUT_DIR / f"prelude-{slug(step)}.log").open("w", encoding="utf-8") as fh:
            rc = bash(step, env, fh, 600)
        if rc != 0:
            say(
                f"ci-local: `{step}` failed (exit {rc}); "
                f"see reports/ci-local/prelude-{slug(step)}.log"
            )
            return 2

    def interrupted(signum: int, _frame: object) -> None:
        raise KeyboardInterrupt(signal.Signals(signum).name)

    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    try:
        results = Scheduler(units, env=env, base=base, jobs=args.jobs, say=say).run()
    except KeyboardInterrupt:
        say("ci-local: interrupted; every running step was ended")
        return 130
    status = summary(results, time.monotonic() - t0, say)
    tracked_after = git("status", "--porcelain", "--untracked-files=no")
    if tracked_after != tracked_before:
        say("ci-local: a check changed tracked files (CI's runner would discard them):")
        say("\n".join(f"    {line}" for line in tracked_after.splitlines()))
    return status


if __name__ == "__main__":
    sys.exit(main())
