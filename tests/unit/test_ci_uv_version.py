"""Every CI job installs the uv that uv.lock names, never the newest release.

A uv release changes what the environments it builds cost to import: the day
0.13.15 came out, the import-budget surfaces went over their ceilings on three
Python minors on pull requests that changed nothing they measure. The locked
version moves only in a pull request of its own, whose CI shows what it moves.
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests._fixtures.paths import CHECKOUT_ROOT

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


def test_the_lock_names_a_uv_version() -> None:
    lock = (CHECKOUT_ROOT / "uv.lock").read_text()
    assert '\nname = "uv"\nversion = "' in lock
