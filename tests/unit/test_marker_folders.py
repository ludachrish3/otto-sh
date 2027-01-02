"""The folders a marker expression rules out, and the refusal of a test outside its folders."""

from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from tests import conftest
from tests._fixtures.marker_folders import MARKER_FOLDERS, may_select, misplaced
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic


@pytest.mark.parametrize(
    ("expression", "path", "expected"),
    [
        ("conformance", "tests/unit", False),
        ("conformance", "tests/unit/test_x.py", False),
        ("conformance", "tests/conformance", True),
        ("conformance and not conformance_bed", "tests/e2e", False),
        ("(integration or embedded) and not stability", "tests/unit", False),
        ("(integration or embedded) and not stability", "tests/e2e/cov", True),
        ("serial_timing and (integration or embedded)", "tests/conformance", False),
        # A folder that holds one of the marker's folders is read, its other parts are not.
        ("busybox", "tests/unit", True),
        ("busybox", "tests/unit/host", True),
        ("busybox", "tests/unit/cli", False),
        # What the table does not settle is read.
        ("not conformance", "tests/conformance", True),
        ("not conformance", "tests/unit", True),
        ("stability", "tests/unit", True),
        ("stability or conformance", "tests/unit", True),
        ("conformance(part='x')", "tests/unit", True),
        ("conformance and", "tests/unit", True),
        ("some-marker or conformance", "tests/unit", True),
        # pytest reads `a[b` as one name here, Python would read a subscript.
        ("not a[b or c] and busybox", "tests/e2e", True),
    ],
)
def test_a_path_is_skipped_only_when_nothing_in_it_can_match(expression, path, expected):
    assert may_select(expression, PurePosixPath(path)) is expected


_WHOLE = "import pytest\n\npytestmark = pytest.mark.interpreter_agnostic\n"
_ONE_TEST = "@pytest.mark.interpreter_agnostic\ndef test_a(): pass\n"
_NONE = "def test_a(): pass\n"


def _serial(source: str) -> str:
    return source.replace("interpreter_agnostic", "serial_timing")


@pytest.mark.parametrize(
    ("expression", "source", "expected"),
    [
        ("not integration and interpreter_agnostic", _NONE, False),
        ("not integration and interpreter_agnostic", _ONE_TEST, True),
        ("not integration and interpreter_agnostic", _WHOLE, True),
        ("not integration and not interpreter_agnostic", _NONE, True),
        ("not integration and not interpreter_agnostic", _ONE_TEST, True),
        ("not integration and not interpreter_agnostic", _WHOLE, False),
        ("not interpreter_agnostic", _WHOLE.replace("pytestmark", "    pytestmark"), True),
        ("slow or interpreter_agnostic", _NONE, True),
        ("interpreter_agnostic", None, True),
        ("serial_timing and not integration", _NONE, False),
        ("serial_timing and not integration", _serial(_ONE_TEST), True),
        ("serial_timing and not integration", _serial(_WHOLE), True),
        ("not serial_timing", _NONE, True),
        ("not serial_timing", _serial(_ONE_TEST), True),
        ("not serial_timing", _serial(_WHOLE), False),
        ("serial_timing and not interpreter_agnostic", _WHOLE, False),
    ],
)
def test_a_module_s_text_tells_whether_its_tests_carry_a_written_marker(
    expression, source, expected
):
    assert may_select(expression, PurePosixPath("tests/unit/test_x.py"), source) is expected


def test_a_module_marked_outside_the_unit_tree_is_read_so_that_it_is_refused():
    path = PurePosixPath("tests/e2e/test_x.py")
    assert may_select("not interpreter_agnostic", path, _WHOLE)
    assert misplaced(path, ["interpreter_agnostic"]) == ["interpreter_agnostic"]


def _config(expression: str = "", root: Path = CHECKOUT_ROOT) -> SimpleNamespace:
    return SimpleNamespace(
        rootpath=root,
        option=SimpleNamespace(markexpr=expression, collectonly=False),
        getini=lambda _name: ["tests/unit", "tests/conformance"],
    )


def test_the_collection_skips_what_the_expression_rules_out(tmp_path):
    def ignored(path: Path, config: SimpleNamespace) -> bool:
        return conftest.pytest_ignore_collect(path, config) is True

    unit = CHECKOUT_ROOT / "tests" / "unit"
    assert ignored(unit / "cli", _config("conformance"))
    assert ignored(Path(__file__), _config("conformance"))
    assert not ignored(CHECKOUT_ROOT / "tests" / "conformance", _config("conformance"))
    assert not ignored(unit / "cli", _config())
    assert not ignored(tmp_path, _config("conformance"))
    assert not ignored(unit / "cli", _config("conformance", root=tmp_path))
    # Beside the testpaths nothing is refused, so nothing is skipped either.
    assert not ignored(CHECKOUT_ROOT / "tests" / "project1", _config("conformance"))
    # This module is marked as a whole.
    assert ignored(Path(__file__), _config("not interpreter_agnostic"))
    assert not ignored(Path(__file__), _config("interpreter_agnostic"))
    assert not ignored(unit, _config("interpreter_agnostic"))


_PLACED = "tests/conformance/test_answer_backreference_contract.py"
_UNMARKED = "tests/unit/host/test_transfer_nc_put.py"
"""Two real modules, since the rule reads their text: neither names a written marker."""
_MARKED = "tests/unit/test_marker_folders.py"
"""This module, marked ``interpreter_agnostic`` as a whole."""


class _Item:
    """An item as the hooks read one."""

    def __init__(self, path: str, *markers: str) -> None:
        self.path = CHECKOUT_ROOT / path
        self.nodeid = f"{path}::test_x"
        self.markers = list(markers)
        self.stash = pytest.Stash()

    def iter_markers(self):
        return iter([SimpleNamespace(name=name) for name in self.markers])


def _collect(items: "list[_Item]", config: SimpleNamespace, during=lambda: None) -> None:
    """Run the collection hook over *items*, with *during* as every other hook of the phase."""
    hook = conftest.pytest_marker_folders_collection(config, items)
    next(hook)
    during()
    with pytest.raises(StopIteration):
        next(hook)


def test_a_test_outside_its_marker_s_folders_stops_the_run(monkeypatch):
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    placed = _Item(_PLACED, "conformance")
    late = _Item(_UNMARKED, "slow")
    _collect([placed, late], _config())
    with pytest.raises(
        pytest.UsageError, match=r"test_transfer_nc_put\.py: conformance \(read in tests/conf"
    ):
        # A marker that another hook adds counts too.
        _collect([placed, late], _config(), during=lambda: late.markers.append("conformance"))


@pytest.mark.parametrize(
    ("path", "markers"),
    [
        (_UNMARKED, ["interpreter_agnostic"]),
        (_UNMARKED, ["serial_timing"]),
        (_MARKED, ["slow"]),
    ],
)
def test_a_test_that_its_module_s_text_speaks_wrongly_of_stops_the_run(monkeypatch, path, markers):
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    _collect([_Item(_UNMARKED, "slow"), _Item(_MARKED, "interpreter_agnostic")], _config())
    with pytest.raises(pytest.UsageError, match="read from the module's text"):
        _collect([_Item(path, *markers)], _config())


def test_a_worker_fails_the_test_instead_and_no_expression_hides_it(monkeypatch):
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
    placed = _Item(_PLACED, "conformance")
    wrong = _Item(_UNMARKED, "conformance")
    items = [placed, wrong]
    _collect(items, _config(), during=lambda: items.remove(wrong))
    assert items == [placed, wrong]
    conftest.pytest_marker_folders_setup(placed)
    with pytest.raises(pytest.fail.Exception, match=r"nc_put\.py: conformance"):
        conftest.pytest_marker_folders_setup(wrong)


def test_a_project_of_the_fixtures_is_not_judged(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    _collect([_Item(_UNMARKED, "conformance")], _config(root=tmp_path))
    _collect([_Item("tests/project1/t.py", "conformance")], _config())


def test_every_folder_of_the_table_exists():
    folders = {f for homes in MARKER_FOLDERS.values() for f in homes}
    assert [f for f in sorted(folders) if not (CHECKOUT_ROOT / f).is_dir()] == []
