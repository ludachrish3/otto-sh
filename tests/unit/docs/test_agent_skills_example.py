"""The agent skills' example project passes its own tests, and its property test bites.

The skills quote this project (``docs/examples/agent-skills``) as working code:
its tests pass under ``otto --lab bench test --all``, driving only the built-in
``local`` host, and the Hypothesis property of its parser fails once the parser
is broken.
"""

import shutil
from pathlib import Path

import pytest

from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e._otto_subprocess import run_otto

pytestmark = pytest.mark.interpreter_agnostic

EXAMPLE = CHECKOUT_ROOT / "docs" / "examples" / "agent-skills"
PARSER = Path("pylib") / "acme" / "parse.py"


def _copy(tmp_path: Path) -> Path:
    project = tmp_path / "agent-skills"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("__pycache__", ".hypothesis"))
    return project


def _test_all(project: Path, tmp_path: Path):
    xdir = tmp_path / "xdir"
    xdir.mkdir()
    return run_otto(
        ["test", "--all"],
        roots=project,
        lab="bench",
        xdir=xdir,
        extra_env={"OTTO_HOME": str(tmp_path / "home")},
        timeout=170,
    )


def test_every_test_of_the_example_passes(tmp_path):
    done = _test_all(_copy(tmp_path), tmp_path)
    out = done.stdout + done.stderr
    assert done.returncode == 0, out
    assert "passed" in out


def test_the_property_test_fails_once_the_parser_drops_its_last_line(tmp_path):
    project = _copy(tmp_path)
    parser = project / PARSER
    parser.write_text("".join(parser.read_text().splitlines(keepends=True)[:-1]))
    done = _test_all(project, tmp_path)
    out = done.stdout + done.stderr
    assert done.returncode != 0, out
    assert "FAILED" in out, out
    assert "test_parse_property.py::" in out, out
    assert "1 failed, 2 passed" in out, out
