"""``otto test`` node ids: a test file, or a node in one, selects as pytest's node ids do (#2003).

A word whose part before ``::`` ends in ``.py`` or holds a ``/`` names a file
(:func:`otto.suite.selection.node_id_file`); no test or class name can. When
every word is one, each project's session collects only the files its node
ids name: pytest still decides what those files hold, so the narrowing never
trusts the test-names cache (#592). Any plain name among them, or ``-m``
alone, keeps the whole-tree collection.

The narrowed and the whole-tree session are driven through one function
(``_run_pytest_session``) with the same words and the same decision, and
must select the same tests (:func:`test_a_narrowed_session_selects_what_the_whole_tree_does`).
"""

import dataclasses
import re
from pathlib import Path

import pytest

from otto.config.collected_tests import read_table
from otto.suite import RunOptions, UnknownSelectionError, run_tests
from otto.suite.run import _decide, _node_ids, _read_known, _run_pytest_session, selected_tests
from otto.suite.selection import NodeId, matches_name, node_id_file, selects
from tests._fixtures.import_log_project import ImportLogProject, logged_test

# ── the word rule ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "word",
    [
        "test_x",
        "TestA",
        "TestA::test_x",
        "TestOuter::TestInner::test_x",
        "test_x[a/b]",
        "TestA::test_x[p.py]",
    ],
)
def test_a_name_never_reads_as_a_node_id(word):
    assert node_id_file(word) is None


@pytest.mark.parametrize(
    ("word", "file"),
    [
        ("test_a.py", "test_a.py"),
        ("tests/test_a.py", "tests/test_a.py"),
        ("./tests/test_a.py::TestA", "./tests/test_a.py"),
        ("tests/test_a.py::TestA::test_x[a::b]", "tests/test_a.py"),
        ("tests/sub", "tests/sub"),
    ],
)
def test_a_word_naming_a_file_reads_as_a_node_id(word, file):
    assert node_id_file(word) == file


_FILE = "/p/tests/test_a.py"


@pytest.mark.parametrize(
    ("word", "classes", "name", "expected"),
    [
        ("tests/test_a.py", [], "test_x", True),
        ("tests/test_a.py", ["TestA", "TestInner"], "test_y[1]", True),
        ("tests/test_a.py::test_x", [], "test_x", True),
        ("tests/test_a.py::test_x", [], "test_x[1]", True),
        ("tests/test_a.py::test_x[1]", [], "test_x[1]", True),
        ("tests/test_a.py::test_x[1]", [], "test_x[2]", False),
        ("tests/test_a.py::test_x[a::b]", [], "test_x[a::b]", True),
        # The node path starts at the module, as pytest's does: no class is skipped.
        ("tests/test_a.py::test_x", ["TestA"], "test_x", False),
        ("tests/test_a.py::TestA", ["TestA"], "test_x", True),
        ("tests/test_a.py::TestA", ["TestA", "TestInner"], "test_x", True),
        ("tests/test_a.py::TestInner", ["TestA", "TestInner"], "test_x", False),
        ("tests/test_a.py::TestA::TestInner::test_x", ["TestA", "TestInner"], "test_x", True),
        ("tests/test_a.py::TestA::test_x::extra", ["TestA"], "test_x", False),
    ],
)
def test_node_id_forms(word, classes, name, expected):
    assert NodeId(word, Path(_FILE)).selects(_FILE, classes, name) is expected


def test_a_node_id_selects_nothing_in_another_file():
    node = NodeId("tests/test_a.py::test_x", Path(_FILE))
    assert not node.selects("/p/tests/test_b.py", [], "test_x")


def test_one_rule_for_names_and_node_ids():
    """``selects`` is the rule the session and the table's hints both apply."""
    node = NodeId("tests/test_a.py::TestA", Path(_FILE))
    assert selects(node, _FILE, ["TestA"], "test_x") is True
    assert selects("TestA", _FILE, ["TestA"], "test_x") is matches_name("TestA", ["TestA"], "x")


def test_a_node_id_is_the_word_as_written():
    node = NodeId("tests/test_a.py::TestA", Path(_FILE))
    assert node == "tests/test_a.py::TestA"
    assert {node: 1}["tests/test_a.py::TestA"] == 1
    assert repr(node) == "'tests/test_a.py::TestA'"
    assert node.spelled(["TestA"], "test_x") == "tests/test_a.py::TestA::test_x"


def test_a_node_id_survives_copy_pickle_and_asdict():
    """It travels in ``_Selection`` and ``RunOptions``: copying either must keep it whole."""
    import copy
    import pickle

    @dataclasses.dataclass
    class Holder:
        names: list[str]

    node = NodeId("tests/test_a.py::TestA::test_x[1]", Path(_FILE))
    for twin in (
        copy.copy(node),
        copy.deepcopy(node),
        pickle.loads(pickle.dumps(node)),  # noqa: S301 — our own bytes
        dataclasses.asdict(Holder([node]))["names"][0],
    ):
        assert isinstance(twin, NodeId)
        assert (twin, twin.file, twin.parts) == (node, node.file, node.parts)


@pytest.mark.parametrize(
    "word", ["tests/test_a.py::", "tests/test_a.py::::test_x", "tests/test_a.py::TestA::"]
)
def test_a_node_id_with_an_empty_part_is_refused(word):
    with pytest.raises(UnknownSelectionError, match=r"empty node"):
        NodeId(word, Path(_FILE))


def test_an_empty_part_is_refused_before_any_session(project, tmp_path, monkeypatch):
    import otto.suite.run as run_module

    def no_session(*_args, **_kwargs):
        raise AssertionError("no session may start")

    monkeypatch.setattr(run_module, "_run_pytest_session", no_session)
    with pytest.raises(UnknownSelectionError, match=r"'tests/test_beta\.py::' .*empty node"):
        _run(tmp_path, "tests/test_beta.py::")


# ── the project every session test below collects ─────────────────────────────

_CONFTEST = "import pytest\n\n@pytest.fixture\ndef base():\n    return 1\n"
_SUB_CONFTEST = "import pytest\n\n@pytest.fixture\ndef deeper(base):\n    return base + 1\n"
_ALPHA = (
    "import pytest\n\n"
    "class TestA:\n"
    "    @pytest.mark.parametrize('v', ['a::b', 'c'])\n"
    "    def test_p(self, v, base):\n        _ran('alpha.TestA.test_p')\n\n"
    "    @pytest.mark.slow\n"
    "    def test_x(self):\n        _ran('alpha.TestA.test_x')\n\n"
    "    class TestInner:\n"
    "        def test_x(self):\n            _ran('alpha.TestInner.test_x')\n\n"
    "def test_x(base):\n    _ran('alpha.test_x')\n"
)
_BETA = (
    "def test_x():\n    _ran('beta.test_x')\n\n"
    "class TestA:\n    def test_x(self):\n        _ran('beta.TestA.test_x')\n"
)
_GAMMA = "def test_g(base, deeper):\n    assert deeper == 2\n    _ran('gamma.test_g')\n"


@pytest.fixture
def project(one_project, tmp_path, monkeypatch) -> ImportLogProject:
    """``tests/test_{alpha,beta,broken}.py`` and ``tests/sub/test_gamma.py``; cwd is its root.

    Both conftests give fixtures: ``tests/conftest.py`` (``base``) is above
    every file, ``tests/sub/conftest.py`` (``deeper``) above ``test_gamma``
    only. ``test_x`` and ``TestA`` are in two files.
    """
    shell = ImportLogProject(tmp_path / "sut")
    shell.root = one_project(
        files={
            "tests/conftest.py": _CONFTEST,
            "tests/test_alpha.py": shell.module("test_alpha", _ALPHA),
            "tests/test_beta.py": shell.module("test_beta", _BETA),
            "tests/test_broken.py": "import nonexistent_mod_2003\n\ndef test_b():\n    pass\n",
            "tests/sub/conftest.py": _SUB_CONFTEST,
            "tests/sub/test_gamma.py": shell.module("test_gamma", _GAMMA),
            "pytest.ini": "[pytest]\nmarkers =\n    slow: slow\n",
        }
    )
    monkeypatch.chdir(shell.root)
    return shell


def _the_project():
    from otto.bootstrap import get_projects

    [only] = get_projects()
    return only


_FORMS = {
    "a file": (["tests/test_alpha.py"], ""),
    "a class": (["tests/test_alpha.py::TestA"], ""),
    "a nested class": (["tests/test_alpha.py::TestA::TestInner"], ""),
    "a parametrized test": (["tests/test_alpha.py::TestA::test_p"], ""),
    "one parametrization": (["tests/test_alpha.py::TestA::test_p[a::b]"], ""),
    "a module-level test beside a method of its name": (["tests/test_alpha.py::test_x"], ""),
    "a test whose name another file holds": (["tests/test_beta.py::test_x"], ""),
    "a file under a nested conftest": (["tests/sub/test_gamma.py"], ""),
    "an absolute path": ([str(Path("tests/test_beta.py"))], ""),
    "several node ids": (["tests/test_beta.py::TestA", "tests/test_alpha.py::test_x"], ""),
    "the same file twice": (["tests/test_beta.py", "./tests/test_beta.py::test_x"], ""),
    "with -m": (["tests/test_alpha.py"], "slow"),
    "a node id nothing matches": (["tests/test_alpha.py::test_nope"], ""),
    "a file that does not import": (["tests/test_broken.py"], ""),
}


@pytest.mark.parametrize("form", list(_FORMS))
def test_a_narrowed_session_selects_what_the_whole_tree_does(project, form):
    """One decision, two collections, one result: the narrowing never changes what is selected."""
    from otto.config.home import workspace_home

    words, markers = _FORMS[form]
    if form == "an absolute path":
        words = [str(project.root / words[0])]
    projects = [_the_project()]
    names, owners = _node_ids(words, projects, [])
    home = workspace_home()
    [(_, narrowed)] = _decide(names, _read_known(projects, home), markers, owners).sessions.items()
    whole = dataclasses.replace(narrowed, candidates=None, named=False)

    outcomes = {}
    for label, selection in (("narrowed", narrowed), ("whole", whole)):
        outcomes[label] = _run_pytest_session(projects[0], selection, home=home)
        project.next_run()

    assert narrowed.candidates is not None
    assert {str(c) for c in narrowed.candidates} >= {
        k for k in outcomes["narrowed"].records if not k.endswith("conftest.py")
    }, "the narrowed session read only the named files"
    assert outcomes["narrowed"].selected == outcomes["whole"].selected
    assert outcomes["narrowed"].unmatched_names == outcomes["whole"].unmatched_names
    if form == "a file that does not import":
        [broken] = [r for r in outcomes["narrowed"].records.values() if r.error]
        assert "nonexistent_mod_2003" in broken.error


# ── a run ───────────────────────────────────────────────────────────────────────

_NO_COV = RunOptions(cov=False, random_order=False)


def _run(tmp_path: Path, *names: str, markers: str = ""):
    options = dataclasses.replace(_NO_COV, markers=markers)
    return run_tests(names=list(names), run_options=options, output_dir=tmp_path / "out")


def test_a_node_id_run_imports_only_its_file(project, tmp_path):
    result = _run(tmp_path, "tests/test_beta.py::test_x")

    assert result.exit_code == 0
    assert project.imported() == ["test_beta"]
    assert project.ran_tests() == ["beta.test_x"]


def test_a_file_under_a_nested_conftest_gets_every_fixture_above_it(project, tmp_path):
    result = _run(tmp_path, "tests/sub/test_gamma.py")

    assert result.exit_code == 0
    assert project.ran_tests() == ["gamma.test_g"]


def test_a_name_beside_a_node_id_collects_the_whole_tree(project, tmp_path):
    result = _run(tmp_path, "tests/test_beta.py::TestA", "test_g")

    assert result.exit_code == 1, "the whole tree holds the file that does not import"
    assert project.imported() == ["test_alpha", "test_beta", "test_gamma"]
    assert project.ran_tests() == ["beta.TestA.test_x", "gamma.test_g"]


def test_an_unknown_node_id_runs_nothing_and_offers_the_files_tests(project, tmp_path):
    with pytest.raises(UnknownSelectionError) as caught:
        _run(tmp_path, "tests/test_beta.py::test_y", "tests/test_alpha.py::test_x")

    assert "no collected test matches: 'tests/test_beta.py::test_y'" in str(caught.value)
    assert "did you mean: tests/test_beta.py::test_x" in str(caught.value)
    assert project.ran_tests() == []
    assert project.imported() == ["test_alpha", "test_beta"]


def test_a_named_file_that_does_not_import_fails_the_run_naming_it(project, tmp_path):
    with pytest.raises(UnknownSelectionError, match=r"test_broken\.py did not collect"):
        _run(tmp_path, "tests/test_broken.py", "tests/test_beta.py")

    assert project.ran_tests() == []


@pytest.mark.parametrize(
    ("word", "message"),
    [
        ("tests/test_nothere.py", "'tests/test_nothere.py' is not there"),
        ("tests/sub", "'tests/sub' is a directory, not a test file"),
    ],
)
def test_a_node_id_with_no_test_file_is_refused_before_any_session(
    project, tmp_path, word, message, monkeypatch
):
    import otto.suite.run as run_module

    def no_session(*_args, **_kwargs):
        raise AssertionError("no session may start")

    monkeypatch.setattr(run_module, "_run_pytest_session", no_session)
    with pytest.raises(UnknownSelectionError, match=re.escape(message)):
        _run(tmp_path, word)


def test_a_file_outside_every_test_directory_is_refused(project, tmp_path):
    outside = project.root / "helper.py"
    outside.write_text("def test_outside():\n    pass\n")

    with pytest.raises(UnknownSelectionError, match=r"'helper\.py' is in no test directory"):
        _run(tmp_path, "helper.py")


@pytest.mark.parametrize("warm", [False, True], ids=["cold table", "warm table"])
@pytest.mark.parametrize("rel", ["tests/helpers.py", "tests/conftest.py"])
def test_a_named_file_pytest_collects_no_module_from_is_refused_saying_why(
    project, tmp_path, rel, warm
):
    """A whole-tree run never collects it, so a node id may not either: the error says why."""
    project.write("tests/helpers.py", project.module("helpers", "def test_h():\n    _ran('h')\n"))
    if warm:
        _run(tmp_path, "test_g")
        project.next_run()

    with pytest.raises(UnknownSelectionError) as caught:
        _run(tmp_path, rel, "tests/test_beta.py")

    message = str(caught.value)
    assert f"{rel!r} (pytest collects no test module from it" in message
    assert "python_files" in message
    assert project.ran_tests() == []


def test_a_cold_table_is_not_seeded_by_a_narrowed_session(project, tmp_path):
    """Only the named files were read: the table must still say it vouches for nothing."""
    assert _run(tmp_path, "tests/test_beta.py").exit_code == 0

    assert read_table(_the_project()) is None


def test_a_warm_table_takes_in_what_a_narrowed_session_read(project, tmp_path):
    from otto.config.collected_tests import classify

    _run(tmp_path, "test_g")  # whole tree: the table is seeded
    project.next_run()
    beta = project.root / "tests" / "test_beta.py"
    beta.write_text(project.module("test_beta", _BETA + "\ndef test_new():\n    _ran('new')\n"))

    assert _run(tmp_path, "tests/test_beta.py::test_new").exit_code == 0

    table = read_table(_the_project())
    assert table is not None
    assert "test_new" in table.names
    assert classify(_the_project(), table).is_current


def test_a_listing_narrows_as_a_run_does(project):
    listing = selected_tests(["tests/test_alpha.py::TestA::TestInner"])

    assert [(t.classes, t.name) for t in listing.tests["sut"]] == [
        (["TestA", "TestInner"], "test_x")
    ]
    assert project.imported() == ["test_alpha"]


# ── a symlinked test file ───────────────────────────────────────────────────────


@pytest.fixture
def linked(project) -> ImportLogProject:
    """``tests/test_link.py`` links outside ``tests/``; ``tests/test_inlink.py`` to test_beta.

    pytest reaches each link by its own name, so its node ids are the link's.
    """
    real = project.write(
        "shared/test_real.py", project.module("test_real", "def test_r():\n    pass\n")
    )
    (project.root / "tests" / "test_link.py").symlink_to(real)
    (project.root / "tests" / "test_inlink.py").symlink_to(project.root / "tests" / "test_beta.py")
    return project


def _ids(listing) -> set[tuple[Path, tuple[str, ...], str]]:
    return {(t.path, tuple(t.classes), t.name) for t in listing.tests["sut"]}


@pytest.mark.parametrize("link", ["tests/test_link.py", "tests/test_inlink.py"])
def test_a_symlinked_file_selects_what_a_whole_tree_run_collects_for_it(linked, link):
    whole = {t for t in _ids(selected_tests([])) if t[0].name == Path(link).name}
    linked.next_run()

    by_node_id = _ids(selected_tests([link]))

    assert whole, "a whole-tree run collects the link under its own name"
    assert by_node_id == whole


# ── several projects ────────────────────────────────────────────────────────────


@pytest.fixture
def two(two_projects, tmp_path, monkeypatch) -> list[ImportLogProject]:
    shells = [ImportLogProject(tmp_path / "project_a"), ImportLogProject(tmp_path / "project_b")]
    two_projects(
        a={"tests/test_ra.py": shells[0].module("test_ra", logged_test("test_in_a"))},
        b={"tests/test_rb.py": shells[1].module("test_rb", logged_test("test_in_b"))},
    )
    monkeypatch.chdir(tmp_path)
    return shells


def test_a_project_no_node_id_names_starts_no_session(two, tmp_path, monkeypatch):
    import otto.suite.run as run_module

    started: list[str] = []
    real = run_module._run_pytest_session

    def spy(project, selection, run=None, **kwargs):
        started.append(project.name)
        return real(project, selection, run, **kwargs)

    monkeypatch.setattr(run_module, "_run_pytest_session", spy)
    result = _run(tmp_path, "project_b/tests/test_rb.py")

    assert result.exit_code == 0
    assert started == ["project_b"]
    assert [p.name for p in result.junit_paths] == ["junit_project_b.xml"]
    assert two[1].ran_tests() == ["test_in_b"]


def test_node_ids_in_two_projects_each_run_where_they_live(two, tmp_path):
    result = _run(tmp_path, "project_a/tests/test_ra.py", "project_b/tests/test_rb.py::test_in_b")

    assert result.exit_code == 0
    assert two[0].ran_tests() == ["test_in_a"]
    assert two[1].ran_tests() == ["test_in_b"]


@pytest.fixture
def shared(tmp_path, monkeypatch, _generated_modules_evicted) -> ImportLogProject:
    """``project_b`` lists ``project_a``'s test directory as its own: one file, two projects."""
    from tests._fixtures.project_scaffold import make_project
    from tests._fixtures.run_projects import _wire_projects

    shell = ImportLogProject(tmp_path / "project_a")
    a = make_project(
        tmp_path / "project_a",
        name="project_a",
        tests=["tests"],
        files={"tests/test_s.py": shell.module("test_s", logged_test("test_shared"))},
    )
    b = make_project(tmp_path / "project_b", name="project_b", tests=[str(a / "tests")])
    _wire_projects(monkeypatch, [a, b])
    monkeypatch.chdir(tmp_path)
    return shell


def _sessions(monkeypatch) -> list[str]:
    import otto.suite.run as run_module

    started: list[str] = []
    real = run_module._run_pytest_session

    def spy(project, selection, run=None, **kwargs):
        started.append(project.name)
        return real(project, selection, run, **kwargs)

    monkeypatch.setattr(run_module, "_run_pytest_session", spy)
    return started


def test_a_file_two_projects_share_runs_in_each_as_a_name_run_does(shared, tmp_path, monkeypatch):
    started = _sessions(monkeypatch)
    by_name = _run(tmp_path, "test_shared")
    name_runs = (sorted(p.name for p in by_name.junit_paths), shared.ran_tests())
    shared.next_run()
    started.clear()

    by_node_id = _run(tmp_path / "again", "project_a/tests/test_s.py")

    assert by_node_id.exit_code == by_name.exit_code == 0
    assert (sorted(p.name for p in by_node_id.junit_paths), shared.ran_tests()) == name_runs


def test_an_unknown_node_id_in_one_project_runs_nothing_in_either(two, tmp_path):
    with pytest.raises(UnknownSelectionError, match=r"test_rb\.py::test_nope"):
        _run(tmp_path, "project_a/tests/test_ra.py", "project_b/tests/test_rb.py::test_nope")

    assert two[0].ran_tests() == []
    assert two[1].ran_tests() == []


# ── the decision, over synthetic tables ─────────────────────────────────────────


def _node(root: Path, rel: str, parts: str = "") -> NodeId:
    return NodeId(f"{rel}{'::' + parts if parts else ''}", root / rel)


def test_only_the_project_holding_a_node_ids_file_runs_and_reads_only_that_file(tmp_path):
    from tests.unit.suite.test_run_decision import _known

    a, b = tmp_path / "a", tmp_path / "b"
    node = _node(b, "test_b.py", "test_y")
    known = [_known(a, {"test_a.py": ["test_y"]}), _known(b, {"test_b.py": ["test_y"]})]

    decision = _decide([node], known, owners={node: {1: node}})

    assert decision.searching is None
    [(i, selection)] = decision.sessions.items()
    assert (i, selection.candidates, selection.named) == (1, [b / "test_b.py"], True)
    assert selection.must_match == [node]


def test_a_plain_name_beside_a_node_id_keeps_every_whole_tree_session(tmp_path):
    """``test_x`` may be in either project, so both collect whole; only ``b`` holds the node id."""
    from tests.unit.suite.test_run_decision import _known

    a, b = tmp_path / "a", tmp_path / "b"
    node = _node(b, "test_b.py")
    known = [_known(a, {"test_a.py": ["test_x"]}), _known(b, {"test_b.py": ["test_y"]})]

    decision = _decide(["test_x", node], known, owners={node: {1: node}})

    assert [(i, s.candidates, s.must_match) for i, s in decision.sessions.items()] == [
        (0, None, []),
        (1, None, [node]),
    ]


def test_unplaced_node_ids_in_two_projects_are_each_searched_before_any_test(tmp_path):
    """The first search must find every unplaced node id, so it stops; the next is the other's."""
    from tests.unit.suite.test_run_decision import _known

    a, b = tmp_path / "a", tmp_path / "b"
    in_a, in_b = _node(a, "test_a.py", "test_new"), _node(b, "test_b.py", "test_new")
    owners = {in_a: {0: in_a}, in_b: {1: in_b}}
    known = [_known(a, {"test_a.py": ["test_x"]}), _known(b, {"test_b.py": ["test_y"]})]

    first = _decide([in_a, in_b], known, owners=owners)

    assert first.searching == 0
    assert first.sessions[0].must_match == [in_a, in_b]
    known[0] = _known(a, {"test_a.py": ["test_x", "test_new"]}, found=(in_a,))

    second = _decide([in_a, in_b], known, owners=owners)

    assert second.searching == 1
    assert [(i, s.must_match) for i, s in second.sessions.items()] == [(1, [in_b]), (0, [in_a])]


def test_a_node_id_its_own_project_searched_for_is_unknown_whatever_else_is_unsearched(tmp_path):
    from tests.unit.suite.test_run_decision import _known

    a, b = tmp_path / "a", tmp_path / "b"
    node = _node(a, "test_a.py", "test_gone")
    known = [_known(a, {"test_a.py": ["test_x"]}, found=()), _known(b, {"test_b.py": ["test_y"]})]

    assert _decide([node], known, owners={node: {0: node}}).unknown == [node]
