"""Every CI job installs the uv that uv.lock names, and only ``main`` saves uv's cache.

A uv release changes what the environments it builds cost to import: the day
0.13.15 came out, the import-budget surfaces went over their ceilings on three
Python minors on pull requests that changed nothing they measure. The locked
version moves only in a pull request of its own, whose CI shows what it moves.

uv's package cache is about 160 MB per Linux job. A pull request's cache is
readable by that pull request alone, while ``main``'s is readable by every
pull request, so a pull request that saved one filled the repository's 10 GB
Actions cache with entries nothing else reads (7.2 GB of 10.6 GB on
2026-12-13). Every step therefore saves only on ``main`` and restores
everywhere; ``scripts/prune_actions_caches.py`` sweeps what a closed pull
request's other caches leave behind.
"""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.workflow_scripts import run_scripts

pytestmark = pytest.mark.interpreter_agnostic

_GITHUB = CHECKOUT_ROOT / ".github"
_FILES = sorted(
    [*(_GITHUB / "workflows").glob("*.yml"), *(_GITHUB / "actions").glob("*/action.yml")]
)


def _steps(doc: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Yield every step of a workflow's jobs, or of a composite action."""
    for job in doc.get("jobs", {}).values():
        yield from job.get("steps", [])
    yield from doc.get("runs", {}).get("steps", [])


def _setup_uv_steps(path: Path) -> list[dict[str, Any]]:
    doc = yaml.safe_load(path.read_text())
    return [s for s in _steps(doc) if s.get("uses", "").startswith("astral-sh/setup-uv@")]


def test_some_file_sets_up_uv() -> None:
    assert sum(len(_setup_uv_steps(path)) for path in _FILES) > 0


@pytest.mark.parametrize("path", _FILES, ids=lambda p: str(p.relative_to(_GITHUB)))
def test_every_uv_setup_step_installs_the_locked_version(path: Path) -> None:
    for step in _setup_uv_steps(path):
        given = step.get("with", {})
        assert given.get("version-file") == "uv.lock", step
        assert "version" not in given, step


SAVE_ON_MAIN_ONLY = "${{ github.ref == 'refs/heads/main' }}"
"""The one ``save-cache`` value every setup-uv step carries: ``main`` saves, the rest restore."""


@pytest.mark.parametrize("path", _FILES, ids=lambda p: str(p.relative_to(_GITHUB)))
def test_every_uv_setup_step_saves_its_cache_on_main_only(path: Path) -> None:
    for step in _setup_uv_steps(path):
        assert step.get("with", {}).get("save-cache") == SAVE_ON_MAIN_ONLY, step


@pytest.mark.parametrize("path", _FILES, ids=lambda p: str(p.relative_to(_GITHUB)))
def test_every_uv_setup_step_says_whether_it_caches(path: Path) -> None:
    # setup-uv's default ("auto") caches on GitHub-hosted runners, and its key is
    # the runner image and the lockfile, shared by every job on the image: a job
    # that installs next to nothing must say `false`, or its near-empty cache
    # becomes every other job's.
    for step in _setup_uv_steps(path):
        assert step.get("with", {}).get("enable-cache") in (True, False), step


def _uv_commands(job: dict[str, Any]) -> list[str]:
    """Every ``uv`` command line in *job*'s run steps (``uv python install`` aside)."""
    lines = "\n".join(run_scripts(job)).splitlines()
    return [
        line.strip()
        for line in lines
        if re.search(r"\buv\b", line) and "uv python install" not in line
    ]


def _light(job: dict[str, Any]) -> bool:
    """Whether *job* installs no project: its uv use is ``uv run --no-project`` without nox."""
    commands = "\n".join(run_scripts(job))
    if re.search(r"\bmake\b|\bnox\b|uv sync", commands):
        return False
    uv = _uv_commands(job)
    return bool(uv) and all("uv run --no-project" in line for line in uv)


@pytest.mark.parametrize("path", _FILES, ids=lambda p: str(p.relative_to(_GITHUB)))
def test_a_job_that_installs_no_project_does_not_cache(path: Path) -> None:
    # setup-uv saves one cache per runner image and lockfile, whichever job saves
    # first: a job that installs a package or two would save a near-empty one,
    # and every other job on the image would restore it and never save its own.
    doc = yaml.safe_load(path.read_text())
    for name, job in doc.get("jobs", {}).items():
        if not _light(job):
            continue
        for step in job.get("steps", []):
            if step.get("uses", "").startswith("astral-sh/setup-uv@"):
                assert step["with"]["enable-cache"] is False, (path.name, name)


def test_the_light_jobs_are_the_ones_known() -> None:
    # Premise of the rule above: it recognises a light job when it sees one.
    light = sorted(
        f"{path.name}:{name}"
        for path in _FILES
        for name, job in (yaml.safe_load(path.read_text()).get("jobs") or {}).items()
        if _light(job)
    )
    assert light == [
        "bed.yml:admission",
        "ci.yml:bed",
        "ci.yml:bed-scope",
        "ci.yml:budget-scope",
        "ci.yml:gate-admission",
        "ci.yml:playwright-version",
        "local-gate-stamp.yml:stamp",
        "nightly.yml:kmodcov-releases",
        "nightly.yml:playwright-version",
    ]


def test_the_lock_names_a_uv_version() -> None:
    lock = (CHECKOUT_ROOT / "uv.lock").read_text()
    assert '\nname = "uv"\nversion = "' in lock
