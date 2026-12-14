"""``make docs-html`` builds in parallel, with a job count the caller can lower.

The count is decided once, in ``DOCS_JOBS``, and the one ``sphinx-build`` recipe
for the HTML site reads it. ``-W`` stays on that command: Sphinx warns and reads
serially when an extension does not say it is safe in parallel, so under ``-W`` an
extension added without that declaration fails the build.
"""

import re

import pytest

from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.test_make_release_lanes import _rule

pytestmark = pytest.mark.interpreter_agnostic

_MAKEFILE = (CHECKOUT_ROOT / "Makefile").read_text()


def test_the_html_build_takes_its_job_count_from_docs_jobs():
    _, recipe = _rule(_MAKEFILE, "docs/_build/html/index.html")
    builds = [line for line in recipe if "sphinx-build" in line and "$(SAY)" not in line]
    assert builds == [
        "@uv run sphinx-build -E -a -W -j $(DOCS_JOBS) -b html docs/ docs/_build/html"
    ]


def test_docs_jobs_is_two_unless_the_command_line_says_otherwise():
    """Two is the most a machine that also runs gates gives one docs build."""
    match = re.search(r"^DOCS_JOBS := (.+)$", _MAKEFILE, re.MULTILINE)
    assert match is not None, "Makefile defines no `DOCS_JOBS :=`"
    assert match.group(1) == "$(if $(filter command line,$(origin DOCS_JOBS)),$(DOCS_JOBS),2)"


def test_the_html_build_is_spelled_once_in_the_makefile():
    live = [line for line in _MAKEFILE.splitlines() if not line.lstrip().startswith("#")]
    assert sum("sphinx-build" in line and "-b html" in line for line in live) == 1
