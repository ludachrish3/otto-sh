"""The folders a marker expression rules out, and the refusal of a test outside its folders."""

from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from tests import conftest
from tests._fixtures.marker_folders import MARKER_FOLDERS, may_select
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
    placed = _Item("tests/conformance/test_x.py", "conformance")
    late = _Item("tests/unit/test_y.py", "slow")
    _collect([placed, late], _config())
    with pytest.raises(
        pytest.UsageError, match=r"tests/unit/test_y\.py: conformance \(read in tests/conf"
    ):
        # A marker that another hook adds counts too.
        _collect([placed, late], _config(), during=lambda: late.markers.append("conformance"))


def test_a_worker_fails_the_test_instead_and_no_expression_hides_it(monkeypatch):
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
    placed = _Item("tests/conformance/test_x.py", "conformance")
    wrong = _Item("tests/unit/test_y.py", "conformance")
    items = [placed, wrong]
    _collect(items, _config(), during=lambda: items.remove(wrong))
    assert items == [placed, wrong]
    conftest.pytest_marker_folders_setup(placed)
    with pytest.raises(pytest.fail.Exception, match=r"test_y\.py: conformance"):
        conftest.pytest_marker_folders_setup(wrong)


def test_a_project_of_the_fixtures_is_not_judged(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    _collect([_Item("tests/unit/test_y.py", "conformance")], _config(root=tmp_path))
    _collect([_Item("tests/project1/t.py", "conformance")], _config())


def test_every_folder_of_the_table_exists():
    folders = {f for homes in MARKER_FOLDERS.values() for f in homes}
    assert [f for f in sorted(folders) if not (CHECKOUT_ROOT / f).is_dir()] == []
