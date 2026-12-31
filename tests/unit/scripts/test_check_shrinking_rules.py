"""The shrinking-rules list holds its contract: the tree against the list, and the list against
the list at the landing's base.

The script's main is fed the places a canned check finds; ``tests/unit/scripts/
test_kind_checks.py`` holds what the check finds.
"""

from collections import Counter
from pathlib import Path

import pytest

from scripts import check_shrinking_rules as gate
from scripts import committed_list
from scripts import kind_checks as kc
from tests._fixtures.gitrepo import TmpGitRepo

pytestmark = pytest.mark.interpreter_agnostic

LIST = "scripts/shrinking_rules_baseline.txt"
HOST = kc.HOST_RULE
TERM = kc.CONNECTION_RULE
VERSION = f"finder-version {kc.FINDER_VERSION}"


def _place(rule: str, kind: str, path: str, line: int) -> kc.Found:
    return kc.Found(rule, kind, path, line, f"if x is {kind}:")


PLACES = [
    _place(HOST, "UnixHost", "src/otto/b.py", 9),
    _place(HOST, "LocalHost", "src/otto/a.py", 3),
    _place(HOST, "LocalHost", "src/otto/a.py", 7),
    _place(TERM, "ssh", "src/otto/a.py", 5),
]
MATCHING = [
    f"{TERM} ssh src/otto/a.py 1",
    f"{HOST} LocalHost src/otto/a.py 2",
    f"{HOST} UnixHost src/otto/b.py 1",
]


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A checkout root whose list is ``scripts/shrinking_rules_baseline.txt`` under *tmp_path*."""
    (tmp_path / "scripts").mkdir()
    monkeypatch.setattr(gate, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(gate, "BASELINE", tmp_path / LIST)
    return tmp_path


def _finding(monkeypatch: pytest.MonkeyPatch, result: "kc.Result | None" = None) -> None:
    """Let the check find *result* (``PLACES`` when None) instead of reading the tree."""
    monkeypatch.setattr(gate.kind_checks, "scope_files", lambda _root: {})
    monkeypatch.setattr(gate.kind_checks, "check", lambda _files: result or kc.Result(PLACES, []))


def _list(*lines: str, version: str = VERSION) -> str:
    return f"{version}\n# header\n" + "".join(f"{line}\n" for line in lines)


# --- The tree against the list ---------------------------------------------------------------


def test_a_list_that_matches_the_tree_holds(checkout, monkeypatch, capsys):
    _finding(monkeypatch)
    gate.BASELINE.write_text(_list(*MATCHING))
    assert gate.main([]) == 0
    assert "4 places known, nothing new" in capsys.readouterr().out


def test_a_new_place_fails_with_every_place_of_its_rule_and_kind_in_the_file(
    checkout, monkeypatch, capsys
):
    _finding(monkeypatch)
    gate.BASELINE.write_text(_list(MATCHING[0], f"{HOST} LocalHost src/otto/a.py 1", MATCHING[2]))
    assert gate.main([]) == 1
    out = capsys.readouterr().out
    assert f"{HOST}: src/otto/a.py has 2 places of kind LocalHost, {LIST} allows 1:" in out
    assert "src/otto/a.py:3: if x is LocalHost:" in out
    assert "src/otto/a.py:7: if x is LocalHost:" in out
    assert "src/otto/b.py:9" not in out
    assert kc.MESSAGES[HOST] in out
    assert kc.MESSAGES[TERM] not in out
    assert "NOT_A_KIND" not in out, "no table can excuse a class"


def test_a_new_string_place_names_the_tables_for_a_lookalike(checkout, monkeypatch, capsys):
    _finding(monkeypatch)
    gate.BASELINE.write_text(_list(MATCHING[1], MATCHING[2]))
    assert gate.main([]) == 1
    out = capsys.readouterr().out
    assert f"{TERM}: src/otto/a.py has 1 place of kind ssh, {LIST} allows 0:" in out
    assert "NOT_A_KIND or NOT_A_KIND_BINDINGS" in out
    assert out.rstrip().endswith(f"({gate.DOCS}).")


def test_a_new_kind_named_fact_is_told_to_rename_it_not_to_add_a_row(checkout, monkeypatch, capsys):
    fact = _place(kc.FACT_RULE, "is_zephyr", "src/otto/c.py", 4)
    _finding(monkeypatch, kc.Result([*PLACES, fact], []))
    gate.BASELINE.write_text(_list(*MATCHING))
    assert gate.main([]) == 1
    out = capsys.readouterr().out
    assert kc.MESSAGES[kc.FACT_RULE] in out
    assert f"renamed after what the code needs to know ({gate.DOCS})" in out
    assert "NOT_A_KIND" not in out


def test_a_removed_place_fails_until_the_list_is_lowered(checkout, monkeypatch, capsys):
    _finding(monkeypatch)
    gate.BASELINE.write_text(
        _list(
            MATCHING[0],
            f"{HOST} LocalHost src/otto/a.py 3",
            f"{HOST} LocalHost src/otto/gone.py 2",
            MATCHING[2],
        )
    )
    assert gate.main([]) == 1
    out = capsys.readouterr().out
    assert f"write in {LIST}: {HOST} LocalHost src/otto/a.py 2" in out
    assert f"{HOST}: src/otto/gone.py has no place of kind LocalHost left; remove its line" in out
    assert "NOT_A_KIND" not in out, "the way out is for a new place"
    gate.BASELINE.write_text(_list(*MATCHING))
    assert gate.main([]) == 0


@pytest.mark.parametrize("version", [kc.FINDER_VERSION + 1, kc.FINDER_VERSION - 1])
def test_a_list_another_finder_wrote_is_refused_by_the_tree_check(
    checkout, monkeypatch, capsys, version
):
    """Only a change of FINDER_VERSION itself may change the list's first line."""
    _finding(monkeypatch)
    gate.BASELINE.write_text(_list(*MATCHING, version=f"finder-version {version}"))
    assert gate.main([]) == 1
    out = capsys.readouterr().out
    assert f"finder-version {version}" in out
    assert f"FINDER_VERSION is {kc.FINDER_VERSION}" in out
    assert "--write" in out


def test_the_committed_list_is_written_by_this_finder():
    assert gate.parse_baseline(gate.BASELINE.read_text())[0] == kc.FINDER_VERSION


def test_write_round_trips_through_the_check(checkout, monkeypatch, capsys):
    _finding(monkeypatch)
    assert gate.main(["--write"]) == 0
    text = gate.BASELINE.read_text()
    assert committed_list.list_lines(text) == [VERSION, *MATCHING]
    assert gate.parse_baseline(text) == (
        kc.FINDER_VERSION,
        Counter(
            {
                f"{TERM} ssh src/otto/a.py": 1,
                f"{HOST} LocalHost src/otto/a.py": 2,
                f"{HOST} UnixHost src/otto/b.py": 1,
            }
        ),
    )
    capsys.readouterr()
    assert gate.main([]) == 0


@pytest.mark.parametrize("args", [[], ["--write"]])
def test_a_chain_or_an_unreadable_file_fails_and_is_never_written(
    checkout, monkeypatch, capsys, args
):
    failed = "src/otto/p.py: SyntaxError: duplicate argument 'x' in function definition"
    chain = _place(TERM, "ssh", "src/otto/p.py", 4)
    _finding(monkeypatch, kc.Result([], [chain], [failed]))
    gate.BASELINE.write_text(_list(*MATCHING))
    before = gate.BASELINE.read_text()
    assert gate.main(args) == 1
    assert gate.BASELINE.read_text() == before
    out = capsys.readouterr().out
    assert failed in out
    assert "src/otto/p.py:4:" in out
    assert kc.MESSAGES[kc.CHAIN_RULE] in out


@pytest.mark.parametrize(
    ("text", "why"),
    [
        (f"{HOST} LocalHost src/otto/a.py 2\n", "finder-version"),
        (_list(f"{HOST} LocalHost src/otto/a.py two"), "rule-id kind path count"),
        (_list(f"{HOST} src/otto/a.py 2"), "rule-id kind path count"),
        (_list(f"{HOST} LocalHost src/otto/a.py 0"), "no place"),
        (_list(f"{HOST} LocalHost /src/otto/a.py 2"), "relative POSIX"),
        (_list(f"{HOST} LocalHost src/otto/../a.py 2"), "relative POSIX"),
        (_list(f"{HOST} LocalHost src\\otto\\a.py 2"), "relative POSIX"),
        (_list(f"{HOST} LocalHost src/otto/a.py 2", f"{HOST} LocalHost src/otto/a.py 1"), "twice"),
        (_list(f"{HOST} UnixHost src/otto/b.py 1", f"{HOST} LocalHost src/otto/a.py 2"), "sorted"),
    ],
    ids=[
        "no-version",
        "word",
        "three-fields",
        "zero",
        "absolute",
        "dotdot",
        "backslash",
        "twice",
        "order",
    ],
)
def test_a_list_that_is_not_canonical_is_refused(text, why):
    with pytest.raises(SystemExit, match=why):
        gate.parse_baseline(text)


# --- The list against the list at the base ---------------------------------------------------


def _counts(*lines: str) -> "Counter[str]":
    return gate.parse_baseline(_list(*lines))[1]


def test_against_refuses_a_higher_count_for_a_rule_and_kind_and_says_how_many_it_allows():
    then = _counts(f"{HOST} LocalHost src/otto/a.py 2")
    now = _counts(f"{HOST} LocalHost src/otto/a.py 2", f"{HOST} LocalHost src/otto/b.py 1")
    assert gate.against(now, then) == [
        f"{HOST}: 3 places of kind LocalHost, the list at the base allows 2"
    ]


def test_against_refuses_a_kind_or_a_rule_the_base_lacks():
    then = _counts(f"{HOST} LocalHost src/otto/a.py 2")
    now = _counts(
        f"{TERM} ssh src/otto/a.py 1",
        f"{HOST} LocalHost src/otto/a.py 1",
        f"{HOST} RemoteHost src/otto/a.py 1",
    )
    assert gate.against(now, then) == [
        f"{TERM}: 1 place of kind ssh, which the list at the base lacks",
        f"{HOST}: 1 place of kind RemoteHost, which the list at the base lacks",
    ]


def test_against_allows_a_move_between_files_a_like_exchange_and_a_fall():
    then = _counts(f"{TERM} ssh src/otto/a.py 1", f"{HOST} LocalHost src/otto/a.py 2")
    now = _counts(f"{HOST} LocalHost src/otto/a.py 1", f"{HOST} LocalHost src/otto/c.py 1")
    assert gate.against(now, then) == []


@pytest.fixture
def forked(checkout: Path) -> TmpGitRepo:
    """A list at the fork, ``main`` lowering it afterwards, and branch ``stale`` from the fork.

    ``fork`` counts 2 LocalHost places; ``main`` lowers them to 1; ``stale`` branches
    from ``fork``, keeps 2 and checks it out. ``before`` is a commit with no list.
    """
    repo = TmpGitRepo(checkout)
    repo.write("README", "before the list\n")
    repo.commit("no list yet")
    repo.git("tag", "before")
    repo.write(LIST, _list(f"{HOST} LocalHost src/otto/a.py 2"))
    repo.git("tag", "fork", repo.commit("the list"))
    repo.write(LIST, _list(f"{HOST} LocalHost src/otto/a.py 1"))
    repo.commit("main lowers it")
    repo.git("checkout", "-q", "-b", "stale", "fork")
    repo.write("stale.txt", "a change elsewhere\n")
    repo.commit("stale")
    return repo


def test_against_compares_with_the_merge_base_so_a_stale_branch_passes(forked, capsys):
    assert gate.main(["--against", "main"]) == 0
    assert "no rule counts more places of a kind than at main's merge base" in (
        capsys.readouterr().out
    )
    forked.write(LIST, _list(f"{HOST} LocalHost src/otto/a.py 3"))
    assert gate.main(["--against", "main"]) == 1
    out = capsys.readouterr().out
    assert "3 places of kind LocalHost, the list at the base allows 2" in out


def test_against_passes_when_the_merge_base_has_no_list(forked, capsys):
    forked.git("checkout", "-q", "before")
    forked.write(LIST, _list(f"{HOST} LocalHost src/otto/a.py 9"))
    assert gate.main(["--against", "main"]) == 0
    assert f"has no {LIST}, nothing to compare" in capsys.readouterr().out


def test_against_does_not_compare_lists_written_by_different_finders(forked, capsys, monkeypatch):
    """The finder was changed on this branch (FINDER_VERSION raised) and the list rewritten."""
    monkeypatch.setattr(kc, "FINDER_VERSION", kc.FINDER_VERSION + 1)
    forked.write(
        LIST,
        _list(f"{HOST} LocalHost src/otto/a.py 5", version=f"finder-version {kc.FINDER_VERSION}"),
    )
    assert gate.main(["--against", "main"]) == 0
    out = capsys.readouterr().out
    assert f"version {kc.FINDER_VERSION - 1}, now {kc.FINDER_VERSION}" in out
    assert "not compared with the base" in out
    assert "a change of policy the pull request names" in out
    assert gate.DOCS in out


@pytest.mark.parametrize("env", [{"GITHUB_ACTIONS": "true"}, {}])
def test_ci_annotates_a_comparison_skipped_for_a_new_finder(forked, capsys, monkeypatch, env):
    monkeypatch.setattr(kc, "FINDER_VERSION", kc.FINDER_VERSION + 1)
    forked.write(
        LIST,
        _list(f"{HOST} LocalHost src/otto/a.py 5", version=f"finder-version {kc.FINDER_VERSION}"),
    )
    assert gate.compare_with_base("main", env=env) == 0
    lines = capsys.readouterr().out.splitlines()
    warnings = [line for line in lines if line.startswith("::warning ")]
    if env:
        assert warnings == [f"::warning file=scripts/kind_checks.py::{lines[0]}"]
    else:
        assert warnings == []


def test_a_list_of_another_version_names_the_docs(checkout, monkeypatch, capsys):
    _finding(monkeypatch)
    gate.BASELINE.write_text(_list(*MATCHING, version=f"finder-version {kc.FINDER_VERSION + 1}"))
    assert gate.main([]) == 1
    assert gate.DOCS in capsys.readouterr().out


def test_against_a_ref_git_cannot_resolve_or_a_list_it_cannot_read_fails(forked):
    with pytest.raises(SystemExit, match="no-such-ref"):
        gate.main(["--against", "no-such-ref"])
    blob = forked.git("rev-parse", f"fork:{LIST}").strip()
    (forked.root / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    with pytest.raises(SystemExit, match="cannot be read"):
        gate.main(["--against", "main"])
