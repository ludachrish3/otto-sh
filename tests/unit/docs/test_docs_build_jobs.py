"""The HTML site is built by one command, spelled once, with one job-count decision.

``scripts/build_docs_html.py`` spells the strict ``sphinx-build`` command and
decides how many processes it gets. ``make docs-html``, the nox ``docs`` session
(CI), the release workflow and Read the Docs all call it, so a change to the
build reaches all four. ``-W`` stays on the command: Sphinx warns and reads
serially when an extension does not say it is safe in parallel, so an extension
added without that declaration fails the build.
"""

import re
import sys
from pathlib import Path

import pytest

from scripts import build_docs_html
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

HELPER = "scripts/build_docs_html.py"
# Every file that builds the HTML site, with the comment prefix its lines use.
SITES = {
    "Makefile": "#",
    "noxfile.py": "#",
    ".github/workflows/ci.yml": "#",
    ".github/workflows/release.yml": "#",
    ".readthedocs.yaml": "#",
}
# A Sphinx invocation of any spelling: the console script, the module, the nox argv.
_SPHINX = re.compile(r"sphinx-build|-m\s+sphinx\b|[\"']sphinx[\"']")
_HTML = re.compile(r"-b[\"',\s]+html\b")
# A job count beside a call of the helper, in a shell line or a nox argv.
_JOBS_LITERAL = re.compile(r"--jobs[\"',=\s]+\d")


def _live_lines(name: str) -> list[str]:
    prefix = SITES[name]
    lines = (CHECKOUT_ROOT / name).read_text(encoding="utf-8").splitlines()
    return [line for line in lines if not line.lstrip().startswith(prefix)]


def html_build_offenders(name: str, lines: list[str]) -> list[str]:
    """Return each line of *lines* that builds the HTML site, or sets its job count, on its own."""
    found = []
    for line in lines:
        if _SPHINX.search(line) and _HTML.search(line):
            found.append(f"{name}: spells the HTML build itself: {line.strip()}")
        if HELPER in line and _JOBS_LITERAL.search(line):
            found.append(f"{name}: sets a job count of its own: {line.strip()}")
    return found


def test_no_site_spells_the_html_build_or_a_job_count_of_its_own():
    offenders = [o for name in SITES for o in html_build_offenders(name, _live_lines(name))]
    assert not offenders, "\n".join(offenders)


@pytest.mark.parametrize("name", ["Makefile", "noxfile.py", ".github/workflows/release.yml"])
def test_each_site_that_builds_the_site_calls_the_helper(name: str):
    assert any(HELPER in line for line in _live_lines(name)), f"{name} never runs {HELPER}"


def test_read_the_docs_builds_through_the_helper_into_its_own_output_directory():
    calls = [line.strip() for line in _live_lines(".readthedocs.yaml") if HELPER in line]
    assert calls == [f"- uv run python {HELPER} --out $READTHEDOCS_OUTPUT/html"]


def test_ci_builds_the_site_through_the_nox_session_alone():
    """``ci.yml`` has no HTML build of its own; its docs job runs the nox session."""
    lines = _live_lines(".github/workflows/ci.yml")
    assert any("nox -s docs" in line for line in lines)
    assert not any(HELPER in line for line in lines)


@pytest.mark.parametrize(
    "line",
    [
        "\t@uv run sphinx-build -E -a -W -b html docs/ docs/_build/html",
        '    session.run("sphinx-build", "-E", "-a", "-W", "-b", "html", "docs/", "out")',
        "        run: uv run python -m sphinx -b html docs/ out",
        '    session.run("python", "-m", "sphinx", "-b", "html", "docs/", "out")',
        "        run: uv run python scripts/build_docs_html.py --jobs 4",
        '    session.run("python", "scripts/build_docs_html.py", "--jobs", "3")',
    ],
)
def test_the_scanner_flags_a_second_spelling_and_a_local_job_count(line: str):
    assert html_build_offenders("x", [line])


@pytest.mark.parametrize(
    "line",
    [
        "\t@uv run sphinx-build -E -b doctest docs/ docs/_build/doctest",
        "\t@uv run python scripts/build_docs_html.py $(DOCS_JOBS_FLAG)",
        "        - uv run python scripts/build_docs_html.py --out $READTHEDOCS_OUTPUT/html",
    ],
)
def test_the_scanner_passes_the_doctest_build_and_a_call_of_the_helper(line: str):
    assert not html_build_offenders("x", [line])


def test_the_makefile_passes_a_job_count_only_from_its_command_line():
    """``make docs-html DOCS_JOBS=1``; with none given the helper decides."""
    makefile = (CHECKOUT_ROOT / "Makefile").read_text(encoding="utf-8")
    match = re.search(r"^DOCS_JOBS_FLAG := (.+)$", makefile, re.MULTILINE)
    assert match is not None, "Makefile defines no `DOCS_JOBS_FLAG :=`"
    assert match.group(1) == "$(if $(filter command line,$(origin DOCS_JOBS)),--jobs $(DOCS_JOBS))"
    assert f"@uv run python {HELPER} $(DOCS_JOBS_FLAG)" in makefile


def test_the_command_is_the_strict_clean_parallel_build():
    out = Path("/site")
    assert build_docs_html.command(out, 2) == [
        sys.executable,
        "-m",
        "sphinx",
        "-E",
        "-a",
        "-W",
        "-j",
        "2",
        "-b",
        "html",
        "docs/",
        "/site",
    ]


def test_two_jobs_unless_the_machine_has_one_cpu_or_the_caller_says():
    """Two is the most a machine that also runs gates gives one docs build."""
    assert build_docs_html.DEFAULT_JOBS == 2
    assert build_docs_html.jobs_for(None, cpus=16) == 2
    assert build_docs_html.jobs_for(None, cpus=4) == 2
    assert build_docs_html.jobs_for(None, cpus=1) == 1
    # An explicit count is the caller's decision, never lowered behind their back.
    assert build_docs_html.jobs_for(1, cpus=16) == 1
    assert build_docs_html.jobs_for(3, cpus=1) == 3


def test_a_build_clears_the_output_tree_and_returns_sphinxs_exit_code(tmp_path, monkeypatch):
    out = tmp_path / "html"
    (out / "moved").mkdir(parents=True)
    (out / "moved" / "left-behind.html").write_text("stale")
    ran = []

    def fake_run(argv, **kwargs):
        ran.append((argv, kwargs["cwd"], out.exists()))
        return type("Done", (), {"returncode": 7})()

    monkeypatch.setattr(build_docs_html.subprocess, "run", fake_run)
    assert build_docs_html.main(["--out", str(out), "--jobs", "1"]) == 7
    assert ran == [(build_docs_html.command(out, 1), build_docs_html.REPO_ROOT, False)]


def test_a_job_count_below_one_is_refused(capsys):
    with pytest.raises(SystemExit):
        build_docs_html.main(["--jobs", "0"])
    assert "--jobs" in capsys.readouterr().err


_REAL_RUN = build_docs_html.subprocess.run


class _Done:
    returncode = 0


def _git_only(sphinx):
    """Return a ``subprocess.run`` passing git through and answering Sphinx with *sphinx*."""

    def run(argv, **kwargs):
        if argv[0] == "git":
            return _REAL_RUN(argv, **kwargs)
        return sphinx()

    return run


@pytest.mark.parametrize(
    "out",
    [
        ".",
        "..",
        "docs",
        "docs/api",
        "docs/cli",
        "src",
        "src/otto",
        "scripts",
    ],
)
def test_an_output_tree_that_holds_or_is_a_source_is_refused_before_anything_is_removed(
    out, capsys, monkeypatch
):
    """The build removes its output tree first, so an output inside the sources would delete them.

    The repository, anything that holds it, and any directory holding a file git
    tracks are refused before ``rmtree`` or Sphinx runs.
    """
    removed = []
    monkeypatch.setattr(build_docs_html.shutil, "rmtree", lambda path, **kw: removed.append(path))
    monkeypatch.setattr(build_docs_html.subprocess, "run", _git_only(lambda: pytest.fail("built")))
    with pytest.raises(SystemExit):
        build_docs_html.main(["--out", str(build_docs_html.REPO_ROOT / out), "--jobs", "1"])
    assert removed == []
    assert "--out" in capsys.readouterr().err


@pytest.mark.parametrize("out", ["docs/_build/html", "docs/_build/other/html", "_readthedocs/html"])
def test_an_output_tree_that_holds_no_tracked_file_is_accepted(out, monkeypatch):
    """The local site, and Read the Docs' output inside its own checkout."""
    removed = []
    monkeypatch.setattr(build_docs_html.shutil, "rmtree", lambda path, **kw: removed.append(path))
    monkeypatch.setattr(build_docs_html.subprocess, "run", _git_only(_Done))
    assert build_docs_html.main(["--out", str(build_docs_html.REPO_ROOT / out), "--jobs", "1"]) == 0
    assert removed == [(build_docs_html.REPO_ROOT / out).resolve()]


def test_the_cpu_count_is_the_gate_scripts_own():
    """One decision, one place: the docs build asks the CPU count the gate lanes ask."""
    from scripts import gate_stamp_common

    assert build_docs_html.available_cpus is gate_stamp_common.nproc
