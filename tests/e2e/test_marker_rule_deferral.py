"""The e2e resource-marker rule fails the offender — it must not crash the controller.

``tests/e2e/conftest.py`` enforces the exactly-one-primary-resource-marker rule.
It originally raised ``pytest.UsageError`` from ``pytest_collection_modifyitems``,
which under this repository's default ``-n auto`` is an xdist **controller crash**, not
a clean failure: any exception from a hook that fires after a worker's
``pytest_sessionstart`` — which every collection-time hook does — kills the
controller with an ``INTERNALERROR`` (``AssertionError`` / ``RuntimeError`` in
``xdist/dsession.py``; the empirical write-up lives with the web-dist guard in
``tests/e2e/monitor/dashboard/conftest.py``). One mistagged test file and the
whole session's diagnosis is a distributed-session traceback instead of the
rule's own message.

The enforcement is therefore *deferred*: collection stamps each violation on the
offending item (and re-appends offenders that ``-m``/``-k`` filtering removed),
and the tryfirst ``pytest_runtest_setup`` hook fails that item at setup with the
violation text. These tests run a real nested pytest session (subprocess, so the
outer session's config cannot leak in — see
``reference: in-process Config inherits otto's addopts``) against a copy of the
REAL ``tests/e2e/conftest.py`` and pin three legs of the contract:

1. Under ``-n 2``, a mistagged test FAILS BY NAME with the rule's message while
   its well-tagged neighbour passes — and the session shows no INTERNALERROR.
   This test, run against the pre-fix conftest, is the standing reproduction of
   the controller crash (it was proven red exactly that way).
2. ``--collect-only`` exits clean: a run precondition must not fire when
   nothing runs — the doctrine from issue #196, where ``--collect-only``
   tripped the browser build gate.
3. A marker expression cannot deselect an offender into silence — the
   collection wrapper re-appends filtered offenders, so the stamp travels
   with the item onto every lane that runs anything.

The conftest is copied verbatim at runtime (not re-implemented) so the pin
follows the real hook through refactors. The probe directory is deliberately
NOT named ``tests/`` — ``python -m pytest`` puts the subprocess cwd on
``sys.path``, and a ``tests/`` namespace package there would shadow the real
``tests`` package that the copied conftest imports ``_ambient_env`` from.
"""

from pathlib import Path

import pytest

from tests._fixtures.paths import TESTS_ROOT
from tests._fixtures.root_conftest_pytester import isolate_inner_session

pytestmark = pytest.mark.hostless

pytest_plugins = ["pytester"]

REAL_E2E_CONFTEST = TESTS_ROOT / "e2e" / "conftest.py"

PROBE_SRC = """\
import pytest


@pytest.mark.hostless
def test_well_tagged():
    assert True


def test_mistagged():
    assert True
"""

# Registers the marker axes the copied conftest works with, nothing else: the
# probe session must stay inert (no addopts, no plugins beyond what the args
# pass) so the behaviour under test is the conftest's, not this repository's config.
PROBE_INI = """\
[pytest]
markers =
    hostless: probe
    integration: probe
    embedded: probe
    e2e: probe
    browser: probe
    hops: probe
"""

# `-p no:tach`: in a venv that carries the lint group, tach's pytest11 plugin
# auto-loads and its Rust Ctrl-C handler panics on repeated in-tree sessions
# (issue #193) — same guard the repository's addopts and the e2e child env use.
INNER_ARGS = ("-p", "no:tach", "-p", "no:cacheprovider")


@pytest.fixture
def probe_tree(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway pytest rootdir holding the real e2e conftest + one mistagged test."""
    # The inner session must not inherit the outer one's env-based config, and the copied
    # conftest's `from tests._ambient_env import ambient` must resolve against the real
    # checkout root: both are the shared helper's job.
    isolate_inner_session(pytester, monkeypatch)
    pytester.makeini(PROBE_INI)
    probe = pytester.path / "e2eprobe"
    probe.mkdir()
    (probe / "conftest.py").write_text(REAL_E2E_CONFTEST.read_text())
    (probe / "test_probe.py").write_text(PROBE_SRC)
    return probe


def test_mistagged_offender_fails_itself_not_the_controller(
    pytester: pytest.Pytester, probe_tree: Path
) -> None:
    """Under xdist, a marker-rule violation is the offender's own failure."""
    result = pytester.runpytest_subprocess(str(probe_tree), "-n", "2", *INNER_ARGS, timeout=180)
    combined = str(result.stdout) + str(result.stderr)
    assert "INTERNALERROR" not in combined, (
        "the marker rule crashed the xdist controller instead of failing the "
        f"offending test:\n{combined}"
    )
    result.assert_outcomes(passed=1, errors=1)
    assert "test_mistagged" in combined
    assert "resource-marker rule" in combined
    assert "need exactly one of" in combined


def test_collect_only_is_clean_when_nothing_runs(
    pytester: pytest.Pytester, probe_tree: Path
) -> None:
    """#196 doctrine: a run precondition must not fire when nothing runs."""
    result = pytester.runpytest_subprocess(
        str(probe_tree), "--collect-only", *INNER_ARGS, timeout=180
    )
    combined = str(result.stdout) + str(result.stderr)
    assert result.ret == 0, f"--collect-only failed on a mistagged item:\n{combined}"
    # Not vacuous: prove the copied conftest actually collected the probe —
    # a broken copy (import failure, wrong root) would also exit 0.
    assert "test_mistagged" in combined
    assert "2 tests collected" in combined


# The hostless CI lane's marker expression (noxfile tests_hostless / Makefile
# M_HOSTLESS). Copied literally: this test pins that the lane CANNOT deselect
# an offender into silence, so it must break if either side changes shape.
M_HOSTLESS = "not integration and not embedded and not stability and not browser"

DUAL_PROBE_SRC = """\
import pytest


@pytest.mark.hostless
@pytest.mark.integration
def test_double_tagged():
    assert True
"""


def test_marker_expression_cannot_hide_an_offender(
    pytester: pytest.Pytester, probe_tree: Path
) -> None:
    """A deselected offender is re-appended and still fails on the lane.

    The trap this pins: a test mistagged ``hostless`` + ``integration`` is
    DESELECTED by the hostless lane's ``-m`` expression — the only lane CI
    runs — so a purely run-time report would never fire there and the mistag
    would ship green forever. Collection therefore re-appends stamped
    offenders after the marker expression has done its filtering: an offender
    anywhere in tests/e2e fails every session, whatever the ``-m``.
    """
    (probe_tree / "test_probe_dual.py").write_text(DUAL_PROBE_SRC)
    result = pytester.runpytest_subprocess(
        str(probe_tree), "-m", M_HOSTLESS, *INNER_ARGS, timeout=180
    )
    combined = str(result.stdout) + str(result.stderr)
    # well_tagged passes; the unmarked offender runs and errors; the
    # double-tagged offender is deselected by -m yet still errors.
    result.assert_outcomes(passed=1, errors=2)
    assert "test_double_tagged" in combined
    assert "resource-marker rule" in combined


# ── The bed-parts guard rides the same deferral (#1769) ──────────────────────────────────
#
# tests/_fixtures/bed_parts_hooks.py judges the bed tests for the part of `make coverage-bed`
# they belong to. It raises where nothing runs or one process does, and defers under xdist
# through tests/_fixtures/deferred_violations.py, the mechanism the e2e rule above uses. The
# probe conftest builds the real hooks; only the BusyBox and Zephyr spellings the root conftest
# adds are left out.

PARTS_CONFTEST = """\
from pathlib import Path

from tests._fixtures.bed_parts_hooks import make_hooks

# the probe's own directory is the "tests tree" whose code the guard reads
pytest_bed_parts_collection, pytest_bed_parts_setup = make_hooks(
    extra_tokens=(), guest_groups=(), root=Path(__file__).resolve().parent
)
"""

PARTS_PROBE_SRC = """\
import pytest

pytestmark = pytest.mark.integration


def test_on_the_unix_hosts():
    assert "test1"


def test_misplaced():
    assert "test4"
"""

PARTS_INI = """\
[pytest]
markers =
    integration: probe
    embedded: probe
    bed_guests: probe
    bed_modules: probe
"""


@pytest.fixture
def parts_probe(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway rootdir holding the real bed-parts hooks and one misplaced bed test."""
    isolate_inner_session(pytester, monkeypatch)
    pytester.makeini(PARTS_INI)
    probe = pytester.path / "partsprobe"
    probe.mkdir()
    (probe / "conftest.py").write_text(PARTS_CONFTEST)
    (probe / "test_probe.py").write_text(PARTS_PROBE_SRC)
    return probe


def test_a_misplaced_bed_test_fails_itself_under_xdist_not_the_controller(
    pytester: pytest.Pytester, parts_probe: Path
) -> None:
    result = pytester.runpytest_subprocess(str(parts_probe), "-n", "2", *INNER_ARGS, timeout=180)
    combined = str(result.stdout) + str(result.stderr)
    assert "INTERNALERROR" not in combined, combined
    result.assert_outcomes(passed=1, errors=1)
    assert "test_misplaced" in combined
    assert "wrong part of `make coverage-bed`" in combined
    assert "neither guest mark" in combined


def test_a_deselected_misplaced_bed_test_still_fails_under_xdist(
    pytester: pytest.Pytester, parts_probe: Path
) -> None:
    result = pytester.runpytest_subprocess(
        str(parts_probe), "-n", "2", "-k", "on_the_unix_hosts", *INNER_ARGS, timeout=180
    )
    combined = str(result.stdout) + str(result.stderr)
    assert "INTERNALERROR" not in combined, combined
    result.assert_outcomes(passed=1, errors=1)
    assert "test_misplaced" in combined


@pytest.mark.parametrize("extra", [["--collect-only"], []], ids=["collect-only", "one-process"])
def test_a_misplaced_bed_test_aborts_a_session_with_no_worker(
    pytester: pytest.Pytester, parts_probe: Path, extra: list[str]
) -> None:
    result = pytester.runpytest_subprocess(str(parts_probe), *extra, *INNER_ARGS, timeout=180)
    combined = str(result.stdout) + str(result.stderr)
    assert result.ret == pytest.ExitCode.USAGE_ERROR, combined
    assert "test_misplaced" in combined
    assert "wrong part of `make coverage-bed`" in combined
    assert "passed" not in str(result.stdout), "nothing ran"


# A file that holds a module test beside a Unix one, as `test_install_dir_e2e.py` does. The
# module declaration is a module-level constant no test function names, so the per-item rule
# cannot see it: only the file rule, which runs when whole files are collected, refuses the
# unmarked file. A `whole_files_collected` that always said no would leave these tests green
# but for the refusal below.
MIXED_SRC = """\
import pytest

pytestmark = pytest.mark.integration

PRODUCT = 'kind = "kmod"'


def test_shell_on_the_unix_hosts():
    assert "test1"


{mark}def test_module_load():
    assert True
"""


@pytest.fixture
def mixed_probe(pytester: pytest.Pytester, parts_probe: Path) -> Path:
    (parts_probe / "test_probe.py").unlink()
    return parts_probe


def _mixed(probe: Path, *, marked: bool) -> str:
    path = probe / "test_mixed.py"
    path.write_text(MIXED_SRC.format(mark="@pytest.mark.bed_modules\n" if marked else ""))
    return str(path)


@pytest.mark.parametrize("extra", [["--collect-only"], []], ids=["collect-only", "normal"])
def test_the_unix_test_of_a_mixed_file_selected_by_node_id_is_accepted(
    pytester: pytest.Pytester, mixed_probe: Path, extra: list[str]
) -> None:
    file = _mixed(mixed_probe, marked=True)
    result = pytester.runpytest_subprocess(
        f"{file}::test_shell_on_the_unix_hosts", *extra, *INNER_ARGS, timeout=180
    )
    assert result.ret == pytest.ExitCode.OK, str(result.stdout)


def test_a_whole_file_with_its_module_mark_removed_is_refused_when_collecting(
    pytester: pytest.Pytester, mixed_probe: Path
) -> None:
    file = _mixed(mixed_probe, marked=False)
    result = pytester.runpytest_subprocess(file, "--collect-only", *INNER_ARGS, timeout=180)
    combined = str(result.stdout) + str(result.stderr)
    assert result.ret == pytest.ExitCode.USAGE_ERROR, combined
    assert "test_mixed.py" in combined
    assert "kmod" in combined
    assert "its file writes" in combined, "the file rule, not the per-item one"


def test_a_whole_marked_file_is_accepted_when_collecting(
    pytester: pytest.Pytester, mixed_probe: Path
) -> None:
    file = _mixed(mixed_probe, marked=True)
    result = pytester.runpytest_subprocess(file, "--collect-only", *INNER_ARGS, timeout=180)
    assert result.ret == pytest.ExitCode.OK, str(result.stdout)


def test_the_unix_test_of_a_mixed_file_named_in_an_argument_file_is_accepted(
    pytester: pytest.Pytester, mixed_probe: Path
) -> None:
    """An `@file` argument holds the node id, so the original arguments name none."""
    file = _mixed(mixed_probe, marked=False)
    args = pytester.path / "args.txt"
    args.write_text(f"{file}::test_shell_on_the_unix_hosts\n")
    result = pytester.runpytest_subprocess(f"@{args}", "--collect-only", *INNER_ARGS, timeout=180)
    assert result.ret == pytest.ExitCode.OK, str(result.stdout) + str(result.stderr)


def test_a_run_with_no_path_collects_whole_files(
    pytester: pytest.Pytester, mixed_probe: Path
) -> None:
    """No path argument (the configured test paths) collects whole files: the file rule runs."""
    _mixed(mixed_probe, marked=False)
    pytester.makeini(PARTS_INI + f"testpaths = {mixed_probe}\n")
    result = pytester.runpytest_subprocess("--collect-only", *INNER_ARGS, timeout=180)
    assert result.ret == pytest.ExitCode.USAGE_ERROR, str(result.stdout) + str(result.stderr)
    assert "its file writes" in str(result.stdout) + str(result.stderr)
