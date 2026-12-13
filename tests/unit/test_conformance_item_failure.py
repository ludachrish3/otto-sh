"""A contract module's per-item expected failure, run in a real inner pytest session.

``expected_item_failure`` marks one item on one cell ``xfail(strict=True)``,
bounded by the exception the defect raises. Pinned here with a fabricated
declaration and ``tests/conformance/conftest.py``'s own mark builder: the
marked item xfails when its assertion fails, fails as XPASS when it passes,
stays a failure when it fails some other way, and the control and another cell
are unmarked.
"""

from types import SimpleNamespace

from tests._fixtures.root_conftest_pytester import INNER_ARGS, isolate_inner_session
from tests.conformance import conftest as _conformance_conftest
from tests.conformance._known_failure import KnownFailure

pytest_plugins = ["pytester"]

_CONTRACT = "test_contract"
_CONTROL = "test_control"


class _DefectError(AssertionError):
    """The one failure the fabricated defect raises."""


def _declared(resolved, test_name):
    if test_name != _CONTRACT or (resolved.cell.element, resolved.cell.term) != ("h1", "console"):
        return None
    return KnownFailure(reason="#0: fabricated defect", raises=_DefectError)


def _cell(element: str, term: str) -> SimpleNamespace:
    return SimpleNamespace(cell=SimpleNamespace(element=element, term=term))


_PROBES = """\
from types import SimpleNamespace

import pytest

from tests.conformance._known_failure import KnownFailure
from tests.conformance.conftest import _expected_item_failure_marks


class DefectError(AssertionError):
    pass


def declared(resolved, test_name):
    if test_name != "test_contract" or resolved.cell.term != "console":
        return None
    return KnownFailure(reason="#0: fabricated defect", raises=DefectError)


CELL = SimpleNamespace(cell=SimpleNamespace(element="h1", term="console"))


def marks(name):
    return _expected_item_failure_marks(declared, CELL, name)


@pytest.mark.parametrize("x", [pytest.param(0, marks=marks("test_contract"))])
def test_contract_defect(x):
    raise DefectError("the defect")


@pytest.mark.parametrize("x", [pytest.param(0, marks=marks("test_contract"))])
def test_contract_passes(x):
    pass


@pytest.mark.parametrize("x", [pytest.param(0, marks=marks("test_contract"))])
def test_contract_other_failure(x):
    raise AssertionError("another failure")


@pytest.mark.parametrize("x", [pytest.param(0, marks=marks("test_control"))])
def test_control_defect(x):
    raise DefectError("the defect")
"""


def test_only_the_declared_item_on_the_declared_cell_is_marked():
    marks = _conformance_conftest._expected_item_failure_marks
    (mark,) = marks(_declared, _cell("h1", "console"), _CONTRACT)
    assert mark.name == "xfail"
    assert mark.kwargs == {
        "reason": "#0: fabricated defect",
        "strict": True,
        "raises": _DefectError,
    }
    assert marks(_declared, _cell("h1", "console"), _CONTROL) == []
    assert marks(_declared, _cell("h1", "ssh"), _CONTRACT) == []
    assert marks(_declared, _cell("h2", "console"), _CONTRACT) == []


def test_a_module_declaring_no_item_failure_marks_nothing():
    marks = _conformance_conftest._expected_item_failure_marks
    assert marks(None, _cell("h1", "console"), _CONTRACT) == []


def test_the_marked_item_xfails_only_on_its_own_failure(pytester, monkeypatch):
    isolate_inner_session(pytester, monkeypatch)
    pytester.makepyfile(test_probes=_PROBES)
    result = pytester.runpytest_subprocess(*INNER_ARGS, "-p", "no:randomly", "-rA")
    result.assert_outcomes(xfailed=1, failed=3)
    out = result.stdout.str()
    assert "XFAIL test_probes.py::test_contract_defect" in out
    assert "FAILED test_probes.py::test_contract_passes" in out
    assert "XPASS(strict)" in out
    assert "FAILED test_probes.py::test_contract_other_failure" in out
    assert "FAILED test_probes.py::test_control_defect" in out
