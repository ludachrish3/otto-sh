"""The frame protocol of ``tests/conformance/conftest.py``, run in a real inner pytest session.

Every conformance item is captured (``_frame_capture``), and its frame verdict
is delivered on the teardown report after pytest has settled the item's other
expectations (``deliver_frame_verdict``). Whether a conftest wrapper sees the
report before or after ``_pytest.skipping`` rewrites it is a fact of pluggy's
ordering, not of this code, so it is pinned here by running the conftest's own
hooks and fixture, imported, under an inner session and reading every phase
report back.

Also pinned: how the observation classifies each verdict
(``_observation.outcome_of``), who may carry ``frame_leak_expected``, and that
a contract's draw is keyed by its whole selection.
"""

import ast
import json
from types import SimpleNamespace

import pytest

from tests._fixtures.root_conftest_pytester import INNER_ARGS, isolate_inner_session
from tests.conformance import _entry, _spaces
from tests.conformance import conftest as _conformance_conftest
from tests.conformance._bed import bed_space
from tests.conformance._cells import hermetic_space
from tests.conformance._controls import (
    FRAME_LEAK_EXPECTED_MARK,
    FRAME_LEAK_INJECTORS,
    discover_controls,
    frame_leak_expected_users,
    mark_users,
)
from tests.conformance._entry import RUN, Selection, selection_of, with_entry
from tests.conformance._framing import PERSON_PLACES, Finding
from tests.conformance._login_capture import LOGIN_PLACES
from tests.conformance._sample import cell_label

# Its subject is the conformance suite's own plan and judges; the suite runs on one Python.
pytestmark = pytest.mark.interpreter_agnostic

pytest_plugins = ["pytester"]

_PROBE_INI = """\
[pytest]
markers =
    frame_leak_expected(reason): a probe that leaks on purpose
"""

_PROBE_CONFTEST = """\
import ast
import json
import os

import pytest

from tests.conformance import _controls, _framing
from tests.conformance.conftest import (  # noqa: F401
    _frame_capture,
    pytest_runtest_makereport,
    pytest_runtest_setup,
)
from tests.conformance._observation import failure_summary, outcome_of

# The probes stand in for the injecting controls; the refusal of an unlisted
# test is read from this same constant.
_controls.FRAME_LEAK_INJECTORS = (
    "test_probes.py::test_marker_leak",
    "test_probes.py::test_marker_clean",
    "test_probes.py::test_marker_empty",
    "test_probes.py::test_marker_console_only",
    "test_probes.py::test_marker_and_another",
    "test_probes.py::test_marker_missing_with_another",
    "test_probes.py::test_login_marker_in_both",
    "test_probes.py::test_login_marker_on_the_terminal_only",
    "test_probes.py::test_login_planted_but_never_printed",
    "test_green.py::test_marker_leak",
)

_REPORTS = {}


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item, nextitem):
    try:
        return (yield)
    finally:
        item.user_properties.append(("mark_after", _framing._ITEM_MARK[0]))


def pytest_runtest_logreport(report):
    # Under xdist the controller writes the rows, from the reports it received.
    if os.environ.get("PYTEST_XDIST_WORKER") or "FRAME_PROBE_OUT" not in os.environ:
        return
    reports = _REPORTS.setdefault(report.nodeid, {})
    reports[report.when] = report
    if report.when != "teardown":
        return
    row = {
        "name": report.nodeid.split("::", 1)[1].split("[", 1)[0],
        "outcome": outcome_of(reports),
        "summary": failure_summary(reports),
        "properties": dict(report.user_properties),
    }
    for when, phase in reports.items():
        row[when] = {
            "outcome": phase.outcome,
            "wasxfail": getattr(phase, "wasxfail", None),
            "text": phase.longreprtext,
        }
    with open(os.environ["FRAME_PROBE_OUT"], "a") as out:
        out.write(json.dumps(row) + "\\n")
"""

_PROBE_HEAD = """\
import asyncio
import logging

import pytest

from otto.host.command_frame import SessionMarkers
from otto.result import CommandResult
from otto.utils import Status
from tests.conformance import _framing
from tests.conformance._cells import hermetic_space
from tests.conformance._framing import PERSON_PLACES, Finding
from tests.conformance._login_capture import LOGIN_PLACES
from tests.conformance._sinks import KnownLeak

CELL = hermetic_space()[0]


def leak():
    markers = SessionMarkers.for_session(session_id="a1b2c3d4e5f6")
    logging.getLogger("otto").warning("frame %s", markers.begin)


def inject(session_id="f1f2f3f4f5f6"):
    markers = SessionMarkers.for_session(session_id=session_id)
    _framing.declare_injection(markers)
    logging.getLogger("otto").warning("frame %s", markers.begin)
    return markers


def child_leak(session_id="a7a7a7a7a7a7", places=("terminal",)):
    marker = f"__OTTO_{session_id}_"
    found = [Finding(place, marker, f"child {marker}BEGIN__") for place in places]
    _framing.add_child_findings(found)


def value_of(text):
    return CommandResult(command="c", output=text, status=Status.Success, retcode=0)


class CleanupHost:
    name = "probe"

    async def exec(self, command):
        return value_of(SessionMarkers.for_session(session_id="d9d8d7d6d5d4").begin)


def expected_frame_leak(resolved, test_name):
    if test_name == "test_hook_bound_to_records":
        return KnownLeak(reason="known leak by hook", places=("record",), text="_BEGIN__")
    if test_name.startswith("test_hook_"):
        return KnownLeak(
            reason="known leak by hook", places=(*PERSON_PLACES, "record"), text="_BEGIN__"
        )
    return None


@pytest.fixture
def broken_cleanup():
    yield
    leak()
    raise RuntimeError("cleanup broke")
"""

_GREEN = """\


def test_pass_clean():
    pass


@pytest.mark.xfail(reason="body defect", strict=True)
def test_xfail_fails_clean():
    assert False, "body broke"


@pytest.mark.parametrize("resolved_cell", [CELL])
def test_hook_leak(resolved_cell):
    leak()


@pytest.mark.frame_leak_expected("injected on purpose")
def test_marker_leak():
    inject()
"""

_ONE_LEAK = """\


def test_pass_leak():
    leak()
"""

_PROBES = """\


def test_pass_clean():
    pass


def test_mark_is_set_in_the_body():
    assert _framing._ITEM_MARK[0] is not None


def test_pass_leak():
    leak()


def test_fail_leak():
    leak()
    assert False, "body broke"


@pytest.mark.xfail(reason="body defect", strict=True)
def test_xfail_fails_leak():
    leak()
    assert False, "body broke"


@pytest.mark.xfail(reason="body defect", strict=True)
def test_xfail_passes_leak():
    leak()


@pytest.mark.xfail(reason="body defect", strict=True)
def test_xfail_fails_clean():
    assert False, "body broke"


@pytest.mark.xfail(reason="body defect", strict=True)
def test_xfail_cleanup_error_leak(broken_cleanup):
    assert False, "body broke"


@pytest.mark.parametrize("resolved_cell", [CELL])
def test_hook_leak(resolved_cell):
    leak()


@pytest.mark.parametrize("resolved_cell", [CELL])
def test_hook_clean(resolved_cell):
    pass


@pytest.mark.parametrize("resolved_cell", [CELL])
def test_hook_fails_leak(resolved_cell):
    leak()
    assert False, "body broke"


@pytest.mark.parametrize("resolved_cell", [CELL])
def test_hook_cleanup_error_leak(resolved_cell, broken_cleanup):
    pass


@pytest.mark.parametrize("resolved_cell", [CELL])
@pytest.mark.frame_leak_expected("injected on purpose")
def test_hook_and_marker(resolved_cell):
    leak()


@pytest.mark.frame_leak_expected("injected on purpose")
def test_marker_leak():
    inject()


@pytest.mark.frame_leak_expected("injected on purpose")
def test_marker_clean():
    pass


@pytest.mark.frame_leak_expected("injected on purpose")
def test_marker_console_only():
    from otto.console import CONSOLE

    markers = SessionMarkers.for_session(session_id="c1c2c3c4c5c6")
    _framing.declare_injection(markers)
    CONSOLE.print(markers.begin)


@pytest.mark.frame_leak_expected("injected on purpose")
def test_marker_and_another():
    inject()
    leak()


@pytest.mark.frame_leak_expected("injected on purpose")
def test_marker_missing_with_another():
    from otto.console import CONSOLE

    markers = SessionMarkers.for_session(session_id="e1e2e3e4e5e6")
    _framing.declare_injection(markers)
    CONSOLE.print(markers.begin)
    leak()


@pytest.mark.xfail(reason="body defect", strict=True)
def test_xfail_value_leak():
    markers = SessionMarkers.for_session(session_id="b9b8b7b6b5b4")
    _framing.clean_labelled(value_of(markers.begin), "probe", "c")


@pytest.mark.xfail(reason="body defect", strict=True)
def test_xfail_cleanup_value_leak():
    removals = []
    try:
        assert False, "body broke"
    finally:
        asyncio.run(_framing.remove_keeping_value(CleanupHost(), "rm -f x", removals))


@pytest.mark.parametrize("resolved_cell", [CELL])
def test_hook_bound_to_records(resolved_cell):
    leak()


@pytest.mark.frame_leak_expected("")
def test_marker_empty():
    leak()


@pytest.mark.frame_leak_expected("injected on purpose")
def test_marker_unlisted():
    leak()


@pytest.fixture
def broken_setup():
    leak()
    raise RuntimeError("setup broke")


def test_setup_error_leak(broken_setup):
    pass


def test_cleanup_error_leak(broken_cleanup):
    pass


@pytest.fixture(scope="module")
def module_host():
    SessionMarkers.for_session(session_id="0123456789ab")


def test_wide_fixture(module_host):
    pass


@pytest.fixture(scope="module")
def module_sizing():
    SessionMarkers.for_session(session_id="0" * 12)


def test_sizing_fixture(module_sizing):
    pass


@pytest.mark.xfail(reason="body defect", strict=True)
def test_xfail_child_leak():
    child_leak()
    assert False, "body broke"


def test_child_leak_after_the_body_raised():
    try:
        raise RuntimeError("body broke first")
    finally:
        child_leak()


@pytest.mark.frame_leak_expected("injected on purpose")
def test_login_marker_in_both():
    markers = SessionMarkers.for_session(session_id="a6a6a6a6a6a6")
    _framing.declare_injection(markers, places=LOGIN_PLACES)
    child_leak("a6a6a6a6a6a6", LOGIN_PLACES)


@pytest.mark.frame_leak_expected("injected on purpose")
def test_login_marker_on_the_terminal_only():
    markers = SessionMarkers.for_session(session_id="a5a5a5a5a5a5")
    _framing.declare_injection(markers, places=LOGIN_PLACES)
    child_leak("a5a5a5a5a5a5", ("terminal",))


@pytest.mark.frame_leak_expected("injected on purpose")
def test_login_planted_but_never_printed(tmp_path):
    # The login control's shape through the real capture: the child records a
    # planted id, as the login child does under --plant, and never prints it.
    import sys

    from tests.conformance._login_capture import LoginCapture

    directory = tmp_path / "login"
    script = f"open({str(directory / 'mints')!r}, 'a').write('a4a4a4a4a4a4\\\\n')"
    child = [sys.executable, "-c", script]
    with LoginCapture([], directory=directory, plant=True, _program=child) as capture:
        capture.finish(10)
    markers = SessionMarkers.for_session(session_id=capture.planted)
    _framing.declare_injection(markers, places=LOGIN_PLACES)


HELD = []


def test_held_mint():
    HELD.append(SessionMarkers.for_session(session_id="b1b2b3b4b5b6"))


def test_held_leak():
    logging.getLogger("otto").warning("frame %s", HELD[0].begin)
"""

_LEAK_LINE = "record otto WARN: frame __OTTO_a1b2c3d4e5f6_BEGIN__"


def _inner(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, **modules: str) -> None:
    """Write the isolated inner rootdir: ini, the probe conftest and *modules* after the head."""
    isolate_inner_session(pytester, monkeypatch)
    monkeypatch.setenv("OTTO_CONFORMANCE_OBSERVATIONS", str(pytester.path / "observations"))
    pytester.makeini(_PROBE_INI)
    pytester.makeconftest(_PROBE_CONFTEST)
    pytester.makepyfile(**{name: _PROBE_HEAD + body for name, body in modules.items()})


@pytest.fixture(scope="module")
def _probe_session_rows() -> "dict[str, dict]":
    """Where the one inner session's rows are kept for every test of this module in a process."""
    return {}


@pytest.fixture
def rows(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    _probe_session_rows: "dict[str, dict]",
) -> "dict[str, dict]":
    """Every probe's row, read on the controller of an ``-n 1`` inner session.

    Under xdist the rows are built from the reports the controller received,
    so the verdict is pinned across the worker-to-controller transport.
    """
    if _probe_session_rows:
        return _probe_session_rows
    _inner(pytester, monkeypatch, test_probes=_PROBES)
    out = pytester.path / "rows.jsonl"
    monkeypatch.setenv("FRAME_PROBE_OUT", str(out))
    result = pytester.runpytest_subprocess(*INNER_ARGS, "-p", "no:randomly", "-n", "1", "-rA")
    assert out.exists(), result.stdout.str()
    for line in out.read_text().splitlines():
        row = json.loads(line)
        _probe_session_rows[row["name"]] = row
    assert result.ret == 1, result.stdout.str()
    return _probe_session_rows


def test_a_session_of_green_shapes_exits_zero(pytester, monkeypatch):
    _inner(pytester, monkeypatch, test_green=_GREEN)
    result = pytester.runpytest_subprocess(*INNER_ARGS, "-p", "no:randomly")
    assert result.ret == 0, result.stdout.str()
    result.assert_outcomes(passed=3, xfailed=2)


def test_a_session_with_one_leak_exits_one(pytester, monkeypatch):
    _inner(pytester, monkeypatch, test_leak=_ONE_LEAK)
    result = pytester.runpytest_subprocess(*INNER_ARGS, "-p", "no:randomly")
    assert result.ret == 1, result.stdout.str()
    result.assert_outcomes(passed=1, errors=1)


def test_the_item_mark_is_set_in_the_body_and_reset_after(rows):
    assert rows["test_mark_is_set_in_the_body"]["outcome"] == "passed"
    assert all(row["properties"]["mark_after"] is None for row in rows.values())


def test_an_xfail_marked_item_whose_cleanup_raises_and_leaks_is_red(rows):
    # The one shape where the wrapper's order matters: skipping turns a
    # teardown exception under an xfail mark into an expected failure, and the
    # verdict must be delivered after that, dropping `wasxfail`.
    row = rows["test_xfail_cleanup_error_leak"]
    assert row["teardown"]["outcome"] == "failed"
    assert row["teardown"]["wasxfail"] is None
    assert "cleanup broke" in row["teardown"]["text"]
    assert _LEAK_LINE in row["teardown"]["text"]
    assert row["outcome"] == "failed"


def test_an_expected_leak_does_not_hide_a_cleanup_exception(rows):
    row = rows["test_hook_cleanup_error_leak"]
    assert row["teardown"]["outcome"] == "failed"
    assert "cleanup broke" in row["teardown"]["text"]


def test_a_failing_body_with_its_expected_leak_is_summarised_by_the_body(rows):
    row = rows["test_hook_fails_leak"]
    assert row["outcome"] == "failed"
    assert row["teardown"]["outcome"] == "skipped"
    assert row["summary"].startswith("call: "), row["summary"]


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("test_hook_and_marker", "declare it once"),
        ("test_marker_empty", "takes one non-empty string"),
        ("test_marker_unlisted", "FRAME_LEAK_INJECTORS"),
    ],
)
def test_a_wrong_frame_declaration_is_an_error_of_its_item(rows, name, message):
    row = rows[name]
    assert row["setup"]["outcome"] == "failed"
    assert message in row["setup"]["text"]


def test_the_sizing_id_minted_by_a_wide_fixture_is_not_refused(rows):
    assert rows["test_sizing_fixture"]["outcome"] == "passed"


def test_frame_text_of_a_session_opened_in_an_earlier_item_fails_the_item_it_appears_in(rows):
    assert rows["test_held_mint"]["outcome"] == "passed"
    row = rows["test_held_leak"]
    assert row["teardown"]["outcome"] == "failed"
    text = row["teardown"]["text"]
    assert "frame text of a session opened outside this item's capture" in text
    assert "__OTTO_b1b2b3b4b5b6_BEGIN__" in text
    assert "frame text reached a person" not in text


def test_a_clean_item_is_untouched(rows):
    row = rows["test_pass_clean"]
    assert row["teardown"]["outcome"] == "passed"
    assert row["outcome"] == "passed"


def test_a_leak_fails_a_passing_item_at_teardown(rows):
    row = rows["test_pass_leak"]
    assert row["call"]["outcome"] == "passed"
    assert row["teardown"]["outcome"] == "failed"
    assert "frame text reached a person" in row["teardown"]["text"]
    assert _LEAK_LINE in row["teardown"]["text"]
    assert "__OTTO_a1b2c3d4e5f6_BEGIN__" in row["teardown"]["text"]
    # A leak is the contract failing, not the run erroring.
    assert row["outcome"] == "failed"


def test_a_failing_body_and_a_leak_both_show(rows):
    row = rows["test_fail_leak"]
    assert row["call"]["outcome"] == "failed"
    assert "body broke" in row["call"]["text"]
    assert row["teardown"]["outcome"] == "failed"
    assert _LEAK_LINE in row["teardown"]["text"]


def test_a_strict_xfail_does_not_absorb_a_leak_when_the_body_fails(rows):
    row = rows["test_xfail_fails_leak"]
    assert row["call"]["outcome"] == "skipped"
    assert row["call"]["wasxfail"] == "body defect"
    assert row["teardown"]["outcome"] == "failed"
    assert row["teardown"]["wasxfail"] is None
    assert _LEAK_LINE in row["teardown"]["text"]
    assert row["outcome"] == "failed"
    assert row["summary"].startswith("teardown: "), row["summary"]
    assert "__OTTO_a1b2c3d4e5f6_BEGIN__" in row["summary"]


def test_a_strict_xfail_whose_body_passes_names_both(rows):
    row = rows["test_xfail_passes_leak"]
    assert row["call"]["outcome"] == "failed"
    assert "[XPASS(strict)] body defect" in row["call"]["text"]
    assert row["teardown"]["outcome"] == "failed"
    assert _LEAK_LINE in row["teardown"]["text"]
    assert row["outcome"] == "failed"


def test_a_strict_xfail_with_no_leak_stays_an_expected_failure(rows):
    row = rows["test_xfail_fails_clean"]
    assert row["call"]["outcome"] == "skipped"
    assert row["teardown"]["outcome"] == "passed"
    assert row["outcome"] == "xfailed"


def test_a_known_leak_declared_by_the_module_found_is_an_expected_failure(rows):
    row = rows["test_hook_leak"]
    reason = "known leak by hook"
    assert row["call"]["outcome"] == "passed"
    assert row["teardown"]["outcome"] == "skipped"
    assert row["teardown"]["wasxfail"] == reason
    assert row["outcome"] == "xfailed"
    assert row["summary"] == f"teardown: expected failure -- frame leak: {reason}"


def test_a_control_whose_injected_leak_reaches_every_place_passes(rows):
    # The collator counts only a control that PASSED as backing a cell.
    row = rows["test_marker_leak"]
    assert row["call"]["outcome"] == "passed"
    assert row["teardown"]["outcome"] == "passed"
    assert row["teardown"]["wasxfail"] is None
    assert row["outcome"] == "passed"
    assert row["summary"] is None


@pytest.mark.parametrize("name", ["test_hook_clean", "test_marker_clean"])
def test_an_expected_leak_not_found_fails(rows, name):
    row = rows[name]
    reason = "known leak by hook" if "hook" in name else "injected on purpose"
    assert row["teardown"]["outcome"] == "failed"
    assert f"expected a frame leak ({reason}) and found none" in row["teardown"]["text"]
    assert row["outcome"] == "failed"


def test_a_control_whose_frame_misses_a_place_a_person_reads_fails_naming_it(rows):
    # Printed straight to the console, so neither file holds it; a control proves all three.
    row = rows["test_marker_console_only"]
    assert row["teardown"]["outcome"] == "failed"
    text = row["teardown"]["text"]
    assert "expected the frame in console.log, verbose.log (injected on purpose)" in text
    assert "console: " in text
    assert row["outcome"] == "failed"


@pytest.mark.parametrize(
    ("probe", "backed"),
    [("test_marker_leak", True), ("test_marker_console_only", False)],
    ids=["leak in every place", "leak in the console only"],
)
def test_a_frame_control_record_backs_its_cell_exactly_when_its_leak_reached_every_place(
    rows, probe, backed
):
    """The collator pairs a contract's pass with a control that PASSED on the same cell.

    The control's outcome is the one the inner session's real reports gave,
    filed as the observation record files it (``_observation.outcome_of``).
    """
    from scripts.collate_support_matrix import _passed_controls, _unbacked_passes
    from tests.conformance._controls import positive_control_for
    from tests.conformance._observation import PASSED

    cell = "bed-unix[test1:ssh:scp:run]"
    control = {
        "outcome": rows[probe]["outcome"],
        "nodeid": f"{positive_control_for('frame-output')}[{cell}]",
        "cell_label": cell,
    }
    passed, refusal = _passed_controls("frame-output", [control])
    assert refusal is None
    unbacked = _unbacked_passes([{"cell_label": cell, "outcome": PASSED}], passed)
    assert unbacked == ([] if backed else [cell])


def test_a_control_whose_frame_reaches_every_place_misses_nothing(rows):
    assert rows["test_marker_leak"]["outcome"] == "passed"
    assert not _conformance_conftest.frame_places_missing(_FOUND, _DECLARED)


_INJECTED = "__OTTO_f1f2f3f4f5f6_"
_DECLARED = {_INJECTED: PERSON_PLACES}
_FOUND = [Finding(place, _INJECTED, "frame") for place in ("console", "console.log", "verbose.log")]


@pytest.mark.parametrize(
    ("found", "injected", "missing"),
    [
        (_FOUND, _DECLARED, []),
        (_FOUND[:1], _DECLARED, ["console.log", "verbose.log"]),
        ([Finding("record otto WARN", _INJECTED, "frame")], _DECLARED, list(PERSON_PLACES)),
        (
            [Finding(f.place, "__OTTO_a1b2c3d4e5f6_", "frame") for f in _FOUND],
            _DECLARED,
            list(PERSON_PLACES),
        ),
        ([], {}, list(PERSON_PLACES)),
        ([Finding("terminal", _INJECTED, "frame")], {_INJECTED: LOGIN_PLACES}, ["session.log"]),
        ([Finding(p, _INJECTED, "frame") for p in LOGIN_PLACES], {_INJECTED: LOGIN_PLACES}, []),
    ],
    ids=[
        "everywhere",
        "console only",
        "a record only",
        "another marker",
        "nothing declared",
        "login places, terminal only",
        "login places, both",
    ],
)
def test_the_places_a_control_missed_are_those_its_own_marker_did_not_reach(
    found, injected, missing
):
    assert _conformance_conftest.frame_places_missing(found, injected) == missing


def test_a_control_holding_its_injection_and_another_marker_fails(rows):
    row = rows["test_marker_and_another"]
    assert row["teardown"]["outcome"] == "failed"
    text = row["teardown"]["text"]
    assert "frame text the control did not inject" in text
    assert "__OTTO_a1b2c3d4e5f6_BEGIN__" in text
    assert row["outcome"] == "failed"


def test_a_control_whose_own_marker_misses_a_sink_fails_though_another_is_there(rows):
    row = rows["test_marker_missing_with_another"]
    assert row["teardown"]["outcome"] == "failed"
    assert "expected the frame in console.log, verbose.log" in row["teardown"]["text"]
    assert row["outcome"] == "failed"


def test_a_value_only_leak_under_a_strict_xfail_fails(rows):
    row = rows["test_xfail_value_leak"]
    assert row["call"]["outcome"] == "skipped"
    assert row["teardown"]["outcome"] == "failed"
    assert "value: " in row["teardown"]["text"]
    assert "__OTTO_b9b8b7b6b5b4_BEGIN__" in row["teardown"]["text"]
    assert row["outcome"] == "failed"


def test_a_leaking_cleanup_value_after_an_expected_body_failure_fails(rows):
    row = rows["test_xfail_cleanup_value_leak"]
    assert row["call"]["outcome"] == "skipped"
    assert row["teardown"]["outcome"] == "failed"
    assert "__OTTO_d9d8d7d6d5d4_BEGIN__" in row["teardown"]["text"]
    assert row["outcome"] == "failed"


def test_a_known_leak_outside_the_places_its_hook_bounds_fails(rows):
    row = rows["test_hook_bound_to_records"]
    assert row["teardown"]["outcome"] == "failed"
    text = row["teardown"]["text"]
    assert "frame text reached a person" in text
    assert "console: " in text
    assert row["outcome"] == "failed"


def test_a_setup_error_with_a_leak_reports_both(rows):
    row = rows["test_setup_error_leak"]
    assert row["setup"]["outcome"] == "failed"
    assert "setup broke" in row["setup"]["text"]
    assert row["teardown"]["outcome"] == "failed"
    assert _LEAK_LINE in row["teardown"]["text"]


def test_a_cleanup_exception_with_a_leak_reports_both(rows):
    row = rows["test_cleanup_error_leak"]
    assert row["teardown"]["outcome"] == "failed"
    assert "cleanup broke" in row["teardown"]["text"]
    assert _LEAK_LINE in row["teardown"]["text"]


def test_a_session_opened_by_a_wider_fixture_is_refused(rows):
    row = rows["test_wide_fixture"]
    assert row["setup"]["outcome"] == "failed"
    assert "a fixture set up before the frame capture opened a session" in row["setup"]["text"]
    assert "0123456789ab" in row["setup"]["text"]


def test_only_the_injecting_controls_carry_frame_leak_expected():
    users = frame_leak_expected_users()
    assert users == list(FRAME_LEAK_INJECTORS)
    controls = {control.nodeid for control in discover_controls()}
    assert set(users) <= controls, "frame_leak_expected is for positive controls only"


_MARK = f'pytest.mark.{FRAME_LEAK_EXPECTED_MARK}("on purpose")'


@pytest.mark.parametrize(
    ("source", "users"),
    [
        (f"@{_MARK}\ndef test_a(): pass\ndef test_b(): pass", ["f.py::test_a"]),
        (f"pytestmark = [pytest.mark.asyncio, {_MARK}]\ndef test_a(): pass", ["f.py::test_a"]),
        (f"pytestmark: list = [{_MARK}]\ndef test_a(): pass", ["f.py::test_a"]),
        (
            f"@{_MARK}\nclass TestX:\n    def test_a(self): pass\ndef test_b(): pass",
            ["f.py::TestX::test_a"],
        ),
        (
            f"class TestX:\n    pytestmark = {_MARK}\n    def test_a(self): pass",
            ["f.py::TestX::test_a"],
        ),
        (
            (
                f'@pytest.mark.parametrize("x", [1, pytest.param(2, marks={_MARK})])\n'
                "def test_a(x): pass"
            ),
            ["f.py::test_a"],
        ),
        ('@pytest.mark.other("x")\ndef test_a(): pass', []),
        (f"@something.mark.{FRAME_LEAK_EXPECTED_MARK}('x')\ndef test_a(): pass", []),
    ],
    ids=[
        "decorator",
        "module pytestmark",
        "annotated pytestmark",
        "class decorator",
        "class pytestmark",
        "param marks",
        "another marker",
        "not pytest",
    ],
)
def test_every_way_a_marker_reaches_a_test_is_read_off_source(source, users):
    assert mark_users(ast.parse(source), "f.py", FRAME_LEAK_EXPECTED_MARK) == users


def test_legs_without_entries_keep_every_transfer(monkeypatch):
    """A transfer contract's legs: each entry-less cell, then each leg it has, none projected
    away and none dropped."""
    monkeypatch.setattr(_entry, "legs_declared", lambda contract: list(_entry.ALL_LEGS))
    space = bed_space()
    cells = _entry.space_for("any::test", space, venue="bed")
    assert [cell for cell in cells if not cell.leg] == space
    assert {cell.entry for cell in cells} == {""}
    for leg in _entry.ALL_LEGS:
        owed = [cell_label(built) for r in space if (built := _entry.leg_of(r, leg)) is not None]
        assert owed
        assert [cell_label(cell) for cell in cells if cell.leg == leg] == owed


def test_a_leg_adds_a_cell_only_where_the_cell_has_one(monkeypatch):
    """Asked for, the proxied leg adds one cell per cell that has it and none elsewhere."""
    space = hermetic_space()
    monkeypatch.setattr(_entry, "entries_declared", lambda contract: [RUN])
    plain = _entry.space_for("any::test", space)
    monkeypatch.setattr(_entry, "legs_declared", lambda contract: ["proxied"])
    with_legs = _entry.space_for("any::test", space)
    assert [cell for cell in with_legs if not cell.leg] == plain
    assert [cell_label(cell) for cell in with_legs if cell.leg] == [
        cell_label(_entry.proxied_leg(cell)) for cell in plain if cell.proxied is not None
    ]
    assert any(cell.proxied is None for cell in plain), "every hermetic cell has a leg"


def test_a_leg_is_inserted_after_the_entry_it_derives_from(monkeypatch):
    space = hermetic_space()
    monkeypatch.setattr(_entry, "entries_declared", lambda contract: [RUN])
    monkeypatch.setattr(_entry, "legs_declared", lambda contract: ["proxied"])
    monkeypatch.setattr(
        _entry, "leg_of", lambda resolved, leg: with_entry(resolved, f"{resolved.entry}+{leg}")
    )
    crossed = _entry.space_for("any::test", space)
    assert [cell.entry for cell in crossed] == ["run", "run+proxied"] * len(_entry.project(space))


def _config() -> SimpleNamespace:
    return SimpleNamespace(stash=pytest.Stash(), getoption=lambda name, default=None: default)


@pytest.mark.parametrize("order", [("legs", "plain"), ("plain", "legs")])
def test_a_legs_contract_and_a_plain_one_each_get_their_own_draw(monkeypatch, order):
    monkeypatch.setattr(_spaces, "_SPACE", hermetic_space())
    monkeypatch.setattr(_entry, "entries_declared", lambda contract: [RUN])
    monkeypatch.setattr(
        _entry, "legs_declared", lambda contract: ["proxied"] if contract == "legs" else []
    )
    monkeypatch.setattr(
        _entry, "leg_of", lambda resolved, leg: with_entry(resolved, f"{resolved.entry}+{leg}")
    )
    config = _config()
    drawn = {name: _conformance_conftest._drawn_for(config, name) for name in order}
    assert {cell.entry for cell in drawn["plain"]} == {"run"}
    assert {cell.entry for cell in drawn["legs"]} == {"run", "run+proxied"}
    memo = config.stash[_conformance_conftest._DRAWN_FOR_SELECTION_KEY]
    assert set(memo) == {
        (Selection(("run",), ()), None),
        (Selection(("run",), ("proxied",)), None),
    }


def _function(source: str) -> "ast.FunctionDef":
    node = ast.parse(source).body[0]
    assert isinstance(node, ast.FunctionDef)
    return node


def test_the_legs_marker_is_read_off_source_and_an_unknown_leg_is_refused():
    marked = _function('@pytest.mark.legs("proxied")\ndef test_x(): pass')
    assert _entry._marked_names(marked, _entry.LEGS_MARK, _entry.ALL_LEGS) == ["proxied"]
    unknown = _function('@pytest.mark.legs("tunnelled")\ndef test_x(): pass')
    with pytest.raises(ValueError, match="tunnelled"):
        _entry._marked_names(unknown, _entry.LEGS_MARK, _entry.ALL_LEGS)
    with pytest.raises(ValueError, match="unknown leg"):
        _entry.leg_of(hermetic_space()[0], "tunnelled")


def test_a_child_leak_fails_an_item_under_an_unrelated_strict_xfail(rows):
    row = rows["test_xfail_child_leak"]
    assert row["call"]["outcome"] == "skipped"
    assert row["call"]["wasxfail"] == "body defect"
    assert row["teardown"]["outcome"] == "failed"
    assert row["teardown"]["wasxfail"] is None
    assert "terminal: child __OTTO_a7a7a7a7a7a7_BEGIN__" in row["teardown"]["text"]
    assert row["outcome"] == "failed"


def test_a_child_leak_fails_an_item_whose_body_raised_first(rows):
    row = rows["test_child_leak_after_the_body_raised"]
    assert row["call"]["outcome"] == "failed"
    assert "body broke first" in row["call"]["text"]
    assert row["teardown"]["outcome"] == "failed"
    assert "__OTTO_a7a7a7a7a7a7_" in row["teardown"]["text"]
    assert row["outcome"] == "failed"


def test_a_login_control_passes_when_its_marker_is_in_both_login_places(rows):
    row = rows["test_login_marker_in_both"]
    assert row["teardown"]["outcome"] == "passed"
    assert row["outcome"] == "passed"


def test_a_login_control_missing_a_login_place_fails_naming_it(rows):
    row = rows["test_login_marker_on_the_terminal_only"]
    assert row["teardown"]["outcome"] == "failed"
    text = row["teardown"]["text"]
    assert "expected the frame in session.log (injected on purpose)" in text
    assert row["outcome"] == "failed"


def test_a_login_control_whose_child_never_printed_its_marker_fails_naming_both_places(rows):
    """The login control's other direction, through :class:`LoginCapture` itself.

    The child records a planted id and prints nothing, so neither the terminal
    nor ``session.log`` holds the marker the item declared: the verdict fails
    and names both places.
    """
    row = rows["test_login_planted_but_never_printed"]
    assert row["call"]["outcome"] == "passed"
    assert row["teardown"]["outcome"] == "failed"
    text = row["teardown"]["text"]
    places = ", ".join(LOGIN_PLACES)
    assert f"expected the frame in {places} (injected on purpose) and found it in none" in text
    assert row["outcome"] == "failed"


_BOTH = """\
from tests.conformance._parts import parts_failed

KNOWN = parts_failed("run-codes", "run-answers")
OTHER = parts_failed("run-codes")


@pytest.mark.xfail(reason="body defect", strict=True, raises=KNOWN)
@pytest.mark.parametrize("resolved_cell", [CELL])
def test_hook_both_present(resolved_cell):
    leak()
    raise KNOWN("lagged")


@pytest.mark.xfail(reason="body defect", strict=True, raises=KNOWN)
@pytest.mark.parametrize("resolved_cell", [CELL])
def test_hook_both_body_fixed(resolved_cell):
    leak()


@pytest.mark.xfail(reason="body defect", strict=True, raises=KNOWN)
@pytest.mark.parametrize("resolved_cell", [CELL])
def test_hook_both_leak_fixed(resolved_cell):
    raise KNOWN("lagged")


@pytest.mark.xfail(reason="body defect", strict=True, raises=KNOWN)
@pytest.mark.parametrize("resolved_cell", [CELL])
def test_hook_both_wrong_parts(resolved_cell):
    leak()
    raise OTHER("only the codes")


@pytest.mark.xfail(reason="body defect", strict=True, raises=KNOWN)
@pytest.mark.parametrize("resolved_cell", [CELL])
def test_hook_both_extra_leak(resolved_cell):
    leak()
    child_leak()
    raise KNOWN("lagged")
"""


def test_a_body_expectation_and_a_leak_expectation_stand_apart(pytester, monkeypatch):
    """An item with a strict body failure and a known leak reports both, and each change fails.

    Both present: two expected failures. The body fixed, the leak gone, the
    body failing with other parts, or a leak the known one does not cover:
    each fails, and only in its own phase.
    """
    _inner(pytester, monkeypatch, test_both=_BOTH)
    out = pytester.path / "rows.jsonl"
    monkeypatch.setenv("FRAME_PROBE_OUT", str(out))
    result = pytester.runpytest_subprocess(*INNER_ARGS, "-p", "no:randomly", "-rA")
    lines = out.read_text().splitlines()
    found = {row["name"]: row for row in map(json.loads, lines)}
    assert result.ret == 1, result.stdout.str()
    both = found["test_hook_both_present"]
    assert both["call"]["wasxfail"] == "body defect"
    assert both["teardown"]["wasxfail"] == "known leak by hook"
    body_fixed = found["test_hook_both_body_fixed"]
    assert body_fixed["call"]["outcome"] == "failed"
    assert body_fixed["teardown"]["wasxfail"] == "known leak by hook"
    leak_fixed = found["test_hook_both_leak_fixed"]
    assert leak_fixed["call"]["wasxfail"] == "body defect"
    assert leak_fixed["teardown"]["outcome"] == "failed"
    assert "found none" in leak_fixed["teardown"]["text"]
    wrong = found["test_hook_both_wrong_parts"]
    assert wrong["call"]["outcome"] == "failed"
    assert wrong["teardown"]["wasxfail"] == "known leak by hook"
    extra = found["test_hook_both_extra_leak"]
    assert extra["call"]["wasxfail"] == "body defect"
    assert extra["teardown"]["outcome"] == "failed"


def test_the_traced_contracts_expect_only_their_own_leak():
    """Each traced module's known leak covers its marker in the logs, never one in a value."""
    from tests.conformance import test_answer_contract as follow_up_module
    from tests.conformance import test_answer_traced_at_open_contract as at_open_module
    from tests.conformance import test_answer_traced_contract as prior_module

    cell = hermetic_space()[0]
    prior = prior_module.expected_frame_leak(cell, "test_a_prior_set_x_leaves_each_answer_its_own")
    assert prior.covers(
        Finding(place="console", marker="__OTTO_ab12_", quote="__OTTO_ab12_BEGIN__", kind="BEGIN")
    )
    assert not prior.covers(
        Finding(place="value", marker="__OTTO_ab12_", quote="__OTTO_ab12_BEGIN__", kind="BEGIN")
    )
    assert not prior.covers(
        Finding(place="console", marker="__OTTO_ab12_", quote="__OTTO_ab12_READY__", kind="READY")
    )
    control = "test_control_a_wrong_code_a_missing_token_or_a_frame_line_is_refused"
    assert prior_module.expected_frame_leak(cell, control) is None
    for name in (
        "test_a_shell_traced_at_open_leaves_each_answer_its_own",
        "test_control_a_shell_traced_through_the_hook_is_seen",
    ):
        at_open = at_open_module.expected_frame_leak(cell, name)
        assert at_open.covers(
            Finding(
                place="verbose.log", marker="__OTTO_ab_", quote="__OTTO_ab_READY__", kind="READY"
            )
        )
        assert not at_open.covers(
            Finding(place="value", marker="__OTTO_ab_", quote="__OTTO_ab_BEGIN__", kind="BEGIN")
        )
    name = "test_a_follow_up_returns_only_its_own_answer"
    assert follow_up_module.expected_frame_leak(cell, name) is None


def test_a_command_contract_naming_the_own_credential_leg_is_refused(monkeypatch):
    """No command goes another way on it, so only a contract with no entries may name it."""
    monkeypatch.setattr(_entry, "legs_declared", lambda _contract: ["own-credential"])
    assert selection_of("any::test").legs == ("own-credential",)
    monkeypatch.setattr(_entry, "entries_declared", lambda _contract: [RUN])
    with pytest.raises(ValueError, match="own-credential"):
        selection_of("any::test")
    assert _entry.OWN_CREDENTIAL not in _entry.PATH_LEGS
