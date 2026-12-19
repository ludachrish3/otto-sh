"""A discovered stage primed once and resumed by several tests stays as it was primed.

The root conftest's ``_restore_composition_state`` restores the composition
record by reference, so a module-scoped fixture's discovered result is what
every test of the module starts from. Resuming it (phase 2) must leave that
result as discovery made it: an init module's error belongs to the resumed
composition, never to the discovered one, or the next test that resumes it
would find the error already there and report it twice.
"""

import os
import textwrap

import pytest

from otto import bootstrap as bs
from tests._fixtures.project_scaffold import make_project

pytestmark = pytest.mark.xdist_group("bootstrap-resume-isolation")


@pytest.fixture(scope="module")
def discovered(tmp_path_factory):
    """A discovered stage over a project whose init module fails, primed once for the module."""
    root = tmp_path_factory.mktemp("resume")
    project = make_project(
        root / "failing",
        name="failing",
        extra='libs = ["lib"]\ninit = ["failing_resume_init"]\n',
        files={"lib/failing_resume_init.py": textwrap.dedent("raise ImportError('gone')\n")},
    )
    saved = os.environ.get("OTTOPATH")
    os.environ["OTTOPATH"] = str(project)
    bs.invalidate()
    result = bs.discover_only()
    yield result
    bs.invalidate()
    if saved is None:
        os.environ.pop("OTTOPATH", None)
    else:
        os.environ["OTTOPATH"] = saved


@pytest.mark.parametrize("attempt", [1, 2])
def test_resuming_a_primed_discovered_stage_reports_the_init_error_once(discovered, attempt):
    assert discovered.errors == [], f"attempt {attempt}: the discovered result carries init errors"

    result = bs.bootstrap()

    assert len(result.errors) == 1, [str(e) for e in result.errors]
    assert "failed to load failing_resume_init" in str(result.errors[0])
    assert discovered.errors == [], "resuming wrote the init error into the discovered result"
