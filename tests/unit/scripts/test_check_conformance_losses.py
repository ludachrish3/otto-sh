"""The loss check holds its contract: a promise that is gone or weaker needs its line."""

import dataclasses
import importlib.metadata
import json
import re
import sys
import tempfile
import venv
from pathlib import Path
from typing import Any

import pytest
from packaging.requirements import Requirement

from scripts import api_regen
from scripts import check_conformance_losses as gate
from tests._fixtures.gitrepo import TmpGitRepo
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.conformance._nc_rungs import BED_NETCAT, NC_CONTRACTS, NETCAT, nc_listed
from tests.conformance._promise import netcat_items
from tests.conformance._venue import VENUES

pytestmark = pytest.mark.interpreter_agnostic

LEAK = {"issue": 7, "places": ["console", "record"], "text": "_BEGIN__"}
WORKS: "dict[str, Any]" = {}
FAILS, HIDDEN, REFUSES = {"fails": 7}, {"hidden": 7}, {"refuses": "ConsoleError"}
NOT_COVERED = {"not_covered": True}
UNKNOWN = {"skipped": 7}
"""A state that only a later tree prints."""


def promise(**changed: Any) -> "dict[str, Any]":
    """One route on which its one part works, but for *changed*; ``put`` is that part's state."""
    made = {
        "venue": "bed",
        "behaviour": "transfer-mode",
        "route": "ssh",
        "axes": {"specimen": "bb1161", "profile": "busybox"},
        "drawn": True,
        "parts": {"put": changed.pop("put", {})},
        "leaks": {},
        "answer": None,
    }
    assert changed.keys() <= made.keys()
    return {**made, **changed}


def listed(*promises: "dict[str, Any]") -> gate.Listing:
    """A whole list: *promises*, and a route of each venue that never changes."""
    return gate.listing(_whole(*promises), Path("tree"))


def _whole(*promises: "dict[str, Any]") -> "list[dict[str, Any]]":
    return [*promises, *(promise(venue=venue, behaviour="other") for venue in VENUES)]


def lost(base: "list[dict[str, Any]]", head: "list[dict[str, Any]]") -> "list[tuple[str, str]]":
    """The channel and part of every loss."""
    losses, _ = gate.compare(listed(*base), listed(*head))
    return [(one.channel, one.part) for rows in losses.values() for one in rows]


def _put(state: "dict[str, Any] | None") -> "dict[str, Any]":
    """The state of ``put``, beside a part that always works; None where it is not asked."""
    return {"parts": {"get": {}} if state is None else {"get": {}, "put": state}}


def _leak(**changed: Any) -> "dict[str, Any]":
    return {"leaks": {"contract": {**LEAK, **changed}}}


@pytest.mark.parametrize(
    ("was", "now", "found"),
    [
        *(
            (_put(was), _put(now), ("part", "put"))
            for was, every in (
                (WORKS, (None, HIDDEN, NOT_COVERED, REFUSES, FAILS, UNKNOWN)),
                (HIDDEN, (None, NOT_COVERED, REFUSES, FAILS, {"hidden": 8})),
                (FAILS, (None, HIDDEN, {"fails": 8}, {**FAILS, **UNKNOWN})),
                (REFUSES, (None, WORKS, {"refuses": "unclassified"})),
            )
            for now in every
        ),
        *((_put(None), _put(now), ("part", "put")) for now in (HIDDEN, FAILS)),
        ({}, {"drawn": False}, ("drawn", "")),
        ({}, {"leaks": {"control": LEAK}}, ("leak", "control")),
        (_leak(), _leak(places=["log"]), ("leak", "contract")),
        (_leak(), _leak(text="_READY__"), ("leak", "contract")),
        *(
            ({"answer": {"put": 32}}, {"answer": now}, ("answer", ""))
            for now in ({"put": 64}, None)
        ),
    ],
)
def test_a_promise_that_is_weaker_is_a_loss(was, now, found):
    assert lost([promise(**was)], [promise(**now)]) == [found]


@pytest.mark.parametrize(
    ("was", "now"),
    [
        *((_put(was), _put(WORKS)) for was in (WORKS, FAILS, HIDDEN)),
        *((_put(NOT_COVERED), _put(now)) for now in (None, FAILS)),
        ({"drawn": False}, {}),
        (_leak(), {}),
        (_leak(), _leak(places=["record"])),
        ({}, {"parts": {"put": {}, "get": {}}}),
    ],
)
def test_a_promise_that_is_kept_or_better_is_none(was, now):
    assert lost([promise(**was)], [promise(**now)]) == []


@pytest.mark.parametrize(
    ("was", "found"),
    [
        ({"put": WORKS}, [("route", "")]),
        ({"put": HIDDEN}, [("route", "")]),
        ({"put": {"not_covered": False}}, [("route", "")]),
        ({"parts": {}}, [("route", "")]),
        ({"put": NOT_COVERED}, []),
    ],
)
def test_a_route_that_is_gone_is_one_loss_unless_nothing_was_covered(was, found):
    """Only what says so is uncovered: one that lists no part is broken."""
    assert lost([promise(**was)], []) == found


def test_a_route_lost_in_one_venue_is_a_loss_though_the_other_keeps_it():
    both = [promise(), promise(venue="hermetic")]
    assert lost(both, both[:1]) == [("route", "")]


@pytest.mark.parametrize(
    ("made", "found"),
    [
        ({}, []),
        ({"answer": {"put": 32}}, []),
        ({"drawn": False}, [("drawn", "")]),
        ({"put": FAILS}, [("part", "put")]),
        ({"put": NOT_COVERED}, [("part", "put")]),
        (_leak(), [("leak", "contract")]),
    ],
)
def test_a_new_route_has_to_work_unless_its_behaviour_machine_or_profile_is_new(made, found):
    assert lost([promise()], [promise(), promise(route="telnet", **made)]) == found
    for new in (
        {"behaviour": "new"},
        {"axes": {"specimen": "new", "profile": "busybox"}},
        {"axes": {"specimen": "bb1161", "profile": "new"}},
    ):
        one = promise(route="telnet", **made, **new)
        losses, added = gate.compare(listed(promise()), listed(promise(), one))
        assert (losses, added) == ({}, [one])


@pytest.mark.parametrize(
    ("dump", "said"),
    [
        (None, "prints no list"),
        ({"promises": []}, "prints no list"),
        ([promise(), promise()], "twice"),
    ],
)
def test_what_is_no_list_of_single_routes_is_refused(dump, said):
    with pytest.raises(gate.LossError, match=said):
        gate.listing(dump, Path("tree"))


@pytest.mark.parametrize("other", [[], [promise()]], ids=["empty", "one venue"])
def test_two_lists_that_are_not_of_the_same_venues_are_not_compared(other):
    whole, part = listed(), gate.listing(other, Path("tree"))
    for base, head in ((whole, part), (part, whole), (part, {})):
        with pytest.raises(gate.LossError, match="venues"):
            gate.compare(base, head)


def test_a_landing_may_add_to_what_a_dump_says_of_a_route():
    """The base's own copy does not print it yet."""
    new = [{**one, "cost": 3} for one in _whole(promise())]
    assert gate.compare(listed(promise()), gate.listing(new, Path("tree"))) == ({}, [])
    (row,) = gate.compare(gate.listing(new, Path("tree")), listed())[0]["transfer-mode"]
    assert row.was.keys() == {"drawn", "parts", "leaks", "answer"}


# --- The line ---------------------------------------------------------------------------------


def _owed(*head: "dict[str, Any]") -> str:
    (line,) = gate.owed(gate.compare(listed(promise(), promise(route="nc")), listed(*head))[0])
    return line


def test_the_line_names_the_very_losses():
    """As many losses of another route, part or kind have another digest."""
    weaker = [
        _owed(promise(put=FAILS), promise(route="nc")),
        _owed(promise(), promise(route="nc", put=FAILS)),
        _owed(promise(put=HIDDEN), promise(route="nc")),
        _owed(promise(drawn=False), promise(route="nc")),
    ]
    assert all(line.startswith("transfer-mode 1 ") for line in weaker)
    assert len(set(weaker)) == len(weaker)
    assert weaker[0] == _owed(promise(route="nc"), promise(put=FAILS)), "in any order"


@pytest.mark.parametrize(
    ("made", "bases"),
    [
        (_put(FAILS), [None, _put(None), {}]),
        ({"drawn": False}, [None, {}]),
        (_leak(), [None, {}, _leak(places=["log"])]),
    ],
    ids=["part", "drawn", "leak"],
)
def test_a_line_is_for_what_the_base_promised(made, bases):
    """No such route, no such part and a part that works are three: a line written for a gap of
    a new route does not pass once the base has that route working."""
    now = promise(route="telnet", **made)
    lines = {
        line
        for was in bases
        for base in [[] if was is None else [promise(route="telnet", **was)]]
        for line in gate.owed(gate.compare(listed(promise(), *base), listed(promise(), now))[0])
    }
    assert len(lines) == len(bases), lines
    assert all(line.startswith("transfer-mode 1 ") for line in lines)


def test_the_order_in_a_dump_is_no_part_of_the_line():
    answers = [{"put": 64, "get": 32}, {"get": 32, "put": 64}]
    made = [gate.compare(listed(promise()), listed(promise(answer=one)))[0] for one in answers]
    assert gate.owed(made[0]) == gate.owed(made[1])


def test_an_empty_answer_is_printed_as_one():
    was, now = listed(promise(answer={})), listed(promise())
    losses, _ = gate.compare(was, now)
    assert "  answer: {} -> nothing" in gate.report(losses, [])
    assert "  part put: works -> not asked" in gate.report(
        gate.compare(now, listed(promise(**_put(None))))[0], []
    )
    assert gate.report({}, [promise(answer={})]) == [
        "new: bed transfer-mode ssh: works, answers {}"
    ]


@pytest.mark.parametrize(
    ("lines", "said"),
    [
        (["a 1 0123456789ab: it is\n  right"], []),
        ([], ["no line for"]),
        (["a 1 0123456789ab: <why this is right>"], ["no reason", "no line for"]),
        (["a 1 0123456789ab:"], ["no reason", "no line for"]),
        (["a 2 0123456789ab: right"], ["stale", "no line for"]),
        (["a 1 0123456789ab: right", "b 1 0123456789ab: right"], ["stale"]),
        (["a 1 0123456789ab: right"] * 2, ["given twice"]),
    ],
)
def test_each_behaviour_has_its_one_line_and_no_line_is_about_anything_else(lines, said):
    wrong = gate.refusals(["a 1 0123456789ab"], lines)
    assert len(wrong) == len(said)
    assert all(map(str.startswith, wrong, said))


# --- A host that leaves -----------------------------------------------------------------------


def _on(specimen: str, route: str = "ssh", **changed: Any) -> "dict[str, Any]":
    axes = {"specimen": specimen, "profile": "gnu"}
    return promise(route=f"specimen={specimen};{route}", axes=axes, **changed)


_TWO_HOSTS = [
    _on("test2"),
    _on("test4"),
    _on("test4", "nc"),
    _on("test4", behaviour="netcat"),
]


def _lines(*head: "dict[str, Any]") -> "list[str]":
    return gate.owed(gate.compare(listed(*_TWO_HOSTS), listed(*head))[0])


def test_a_host_that_is_gone_has_one_line_for_all_it_promised():
    (line,) = _lines(_on("test2"))
    assert re.fullmatch("host test4 3 [0-9a-f]{12}", line)
    assert gate.refusals([line], [f"{line}: test2 keeps each"]) == []
    assert gate.refusals([line], [f"{line.removeprefix('host ')}: right"])


def test_the_line_of_a_host_answers_for_no_other_loss():
    """Not for a promise of another host, lost in the same landing, whatever its behaviour."""
    (alone,) = _lines(_on("test2"))
    for other in (_lines(_on("test2", put=FAILS)), _lines()):
        assert alone in other
        (more,) = {*other} - {alone}
        assert gate.refusals(other, [f"{alone}: right"]) == [f"no line for: {more}"]


def test_a_host_that_keeps_one_route_has_a_line_for_each_behaviour():
    lines = _lines(_on("test2"), _on("test4"))
    assert [line.rsplit(" ", 1)[0] for line in lines] == ["netcat 1", "transfer-mode 1"]


def test_a_host_named_in_another_s_route_is_not_the_host_that_is_gone():
    """A hop that is no longer measured still leads to what is: the axes say whose route it is."""
    behind = _on("zephyr", "path=test4")
    base = listed(*_TWO_HOSTS, behind)
    (line,) = gate.owed(gate.compare(base, listed(_on("test2"), behind))[0])
    assert line.startswith("host test4 3 ")
    lines = gate.owed(gate.compare(base, listed(_on("test2")))[0])
    assert [line.rsplit(" ", 1)[0] for line in lines] == ["host test4 3", "host zephyr 1"]


def test_a_route_that_is_still_listed_has_the_line_of_its_behaviour():
    """Whatever host the other tree says it is of: only a route that is gone is the host's."""
    here = _on("test2") | {"route": _on("test4")["route"]}
    lines = gate.owed(gate.compare(listed(_on("test4")), listed(here | {"drawn": False}))[0])
    assert [line.rsplit(" ", 1)[0] for line in lines] == ["transfer-mode 1"]


def test_the_line_of_a_host_says_which_behaviours_it_lost():
    """The same route of another behaviour is another loss."""
    head = listed(_on("test2"))
    one, other = (
        gate.owed(gate.compare(listed(_on("test2"), _on("test4", behaviour=name)), head)[0])
        for name in ("netcat", "transfer-mode")
    )
    assert one != other


# --- Against a commit -------------------------------------------------------------------------


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TmpGitRepo:
    """A repository whose own script prints the file ``dump.json``, committed once."""
    made = TmpGitRepo(tmp_path / "repo")
    made.write(gate.EXPECTED, "")
    made.write("pyproject.toml", "[project]\nname = 'x'\n")
    made.write("uv.lock", "a")
    script = "from pathlib import Path\nprint(Path(__file__).with_name('dump.json').read_text())\n"
    made.write("scripts/check_conformance_losses.py", script)
    _list(made, promise(answer={"put": 32}))
    made.commit("test: base")
    made.git("branch", "base")
    monkeypatch.setattr(gate, "REPO_ROOT", made.root)
    monkeypatch.setattr(api_regen, "_uv_version", lambda: "uv 1")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    return made


def _list(repo: TmpGitRepo, *promises: "dict[str, Any]") -> None:
    repo.write("scripts/dump.json", json.dumps(_whole(*promises)))


def test_every_loss_is_printed_with_its_line_and_the_line_lets_it_pass(
    repo, capsys, monkeypatch, tmp_path
):
    _list(repo)
    repo.commit("test: gone\n\nConformance-loss: not a line")
    assert gate.main(["--against", "base"]) == 1
    out = capsys.readouterr().out
    assert 'route: {"answer": {"put": 32}' in out, "printed though the line cannot be read"
    line = next(one for one in out.splitlines() if one.endswith(gate.REASON))
    repo.git("reset", "-q", "--soft", "base")
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    repo.commit(f"test: gone\n\n{line.replace(gate.REASON, 'nothing asks it')}")
    assert gate.main(["--against", "base"]) == 0
    assert capsys.readouterr().out.strip() in summary.read_text()


def _no_file(repo: TmpGitRepo) -> None:
    (repo.root / gate.EXPECTED).unlink()


def _broken(repo: TmpGitRepo) -> None:
    repo.write("scripts/check_conformance_losses.py", "raise SystemExit('it broke')\n")


def _shallow(repo: TmpGitRepo) -> None:
    repo.write(".git/shallow", repo.git("rev-parse", "base"))


@pytest.mark.parametrize(
    ("change", "ref", "ends", "said"),
    [
        (_no_file, "HEAD", 0, f"has no {gate.EXPECTED}, nothing to compare"),
        (_broken, "HEAD", 1, "crashed (exit 1): it broke"),
        (lambda repo: None, "no-such-ref", 1, "merge-base no-such-ref HEAD failed"),
        (_shallow, "base", 1, "the history is shallow"),
    ],
    ids=["no-file", "broken", "unknown-ref", "shallow"],
)
def test_only_a_base_without_the_file_has_nothing_to_compare(repo, capsys, change, ref, ends, said):
    change(repo)
    repo.commit("test: changed", allow_empty=True)
    assert gate.main(["--against", ref]) == ends
    assert said in "".join(capsys.readouterr())


def test_a_base_with_another_lock_runs_in_its_own_environment(repo, monkeypatch):
    ran: "list[str]" = []

    def python(_self: object, tree: Path) -> Path:
        ran.append((tree / "uv.lock").read_text())
        return Path(sys.executable)

    monkeypatch.setattr(api_regen.UvDepsEnv, "python", python)
    assert gate.main(["--against", "base"]) == 0
    assert ran == []
    repo.write("uv.lock", "b")
    repo.commit("test: another lock")
    assert gate.main(["--against", "base"]) == 0
    assert ran == ["a"]


def _runtime_only(root: Path) -> Path:
    """The interpreter of a new environment that has otto's runtime dependencies and no more."""
    venv.create(root, symlinks=True)
    (site,) = root.glob("lib/python*/site-packages")
    found, left = set(), ["otto-sh"]
    while left:
        dist = importlib.metadata.distribution(left.pop())
        for need in map(Requirement, dist.requires or ()):
            if need.name not in found and (
                need.marker is None or need.marker.evaluate({"extra": ""})
            ):
                found.add(need.name)
                left.append(need.name)
    for name in found:
        dist = importlib.metadata.distribution(name)
        for top in {file.parts[0] for file in dist.files or () if file.parts[0] != ".."}:
            if not (site / top).exists():
                (site / top).symlink_to(Path(str(dist.locate_file(top))))
    return root / "bin" / "python"


@pytest.mark.timeout(120)
def test_a_copy_of_this_tree_lists_the_same_with_the_runtime_dependencies_alone(tmp_path):
    """The paths copied from a base and the packages of its environment are enough for its code.

    The copy is a commit of this working tree, so an edit not committed yet is in both.
    """
    python = _runtime_only(tmp_path / "env")
    with pytest.raises(api_regen.EnvError, match="coverage"):
        api_regen.json_child(
            [str(python), "-c", "import coverage"],
            cwd=tmp_path,
            env=api_regen.child_env(tmp_path, "0"),
        )
    with tempfile.TemporaryDirectory(prefix="losses-") as root:
        copy, tree = TmpGitRepo(Path(root) / "repo"), Path(root) / "tree"
        copy.git("--work-tree", str(CHECKOUT_ROOT), "add", "--", *gate.COPIED)
        copy.git("commit", "-qm", "test: this tree")
        tree.mkdir()
        api_regen.archive_commit(copy.root, "HEAD", tree, paths=gate.COPIED)
        assert gate.dump_of(tree, python) == gate.listing(gate.dump(), CHECKOUT_ROOT)


# --- netcat, whose promises come from the bed's own table ---


_UBUNTU = BED_NETCAT["ubu2404"]


def _netcat_listing() -> gate.Listing:
    """What the head's dump says of netcat."""
    return gate.listing(
        [json.loads(json.dumps(dataclasses.asdict(one.promise))) for one in netcat_items()], Path()
    )


@pytest.mark.parametrize(
    ("element", "changed", "count", "change"),
    [
        (
            "ubu2404",
            {"implementations": _UBUNTU.implementations[:-1]},
            sum(
                (cell.element, cell.exec_name) == ("ubu2404", _UBUNTU.implementations[-1].exec_name)
                for cell, _ in nc_listed()
            ),
            '  route: {"answer": ',
        ),
        (
            "ubu2404",
            {"tools": _UBUNTU.tools - {"netstat"}},
            1 + len(_UBUNTU.implementations),
            '  part item: works -> {"listed": "tool absent"}',
        ),
        (
            "bb1350",
            {"route": "direct"},
            sum(cell.element == "bb1350" for cell, _ in nc_listed()),
            '  answer: {"reached": "tunnelled"} -> {"reached": "direct"}',
        ),
    ],
    ids=["a netcat", "a tool", "the hop"],
)
def test_a_weaker_row_of_the_netcat_table_is_a_loss(monkeypatch, element, changed, count, change):
    """A tool counts once as a port strategy and once for each netcat as a listener check. No test
    changes its name for the hop."""
    base = _netcat_listing()
    row = dataclasses.replace(BED_NETCAT[element], **changed)
    monkeypatch.setitem(BED_NETCAT, element, row)
    _are_losses(base, count, change)


def test_a_netcat_contract_that_goes_is_a_loss_on_each_host(monkeypatch):
    base = _netcat_listing()
    monkeypatch.delitem(NC_CONTRACTS, "test_the_host_has_exactly_the_tools_the_table_records")
    _are_losses(base, len(BED_NETCAT), '  route: {"answer": ')


def _are_losses(base: gate.Listing, count: int, change: str) -> None:
    losses, added = gate.compare(base, _netcat_listing())
    assert (added, [*losses], len(losses[NETCAT])) == ([], [NETCAT], count)
    said = gate.report(losses, added)
    assert next(line for line in said if line.startswith("  ")).startswith(change)
