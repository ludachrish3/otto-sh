"""The file of expected results: what cannot be written in it, what an entry means on a route, and
that everything the committed file says is said of a route and a part that exist."""

import dataclasses
import subprocess
import sys
from collections.abc import Callable

import pytest

from otto.testing.route import AXES
from tests._fixtures.expected_entries import asked_cells
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.support_matrix import SURFACES
from tests.conformance import _expected, _expected_at, _obligations, _promise
from tests.conformance._answer import LEAK_PLACES
from tests.conformance._entry import EXEC, RUN
from tests.conformance._expected import (
    KINDS,
    LEG,
    Entry,
    ExpectedError,
    covers,
    load,
)
from tests.conformance._expected_at import axes_of, matching
from tests.conformance._obligations import asked_items, module_of
from tests.conformance._promise import RoutePromise
from tests.conformance._venue import BED, HERMETIC, VENUES

# Its subject is the conformance suite's own file; the suite runs on one Python.
pytestmark = pytest.mark.interpreter_agnostic

DEFECT = "[[b.known_failure]]\nissue = 7\nsays = 'it breaks'\nwhere = {}\nfails = ['put']\n"
SPACE = "transfer-path-space"


def _entry(issue: int, fields: str, where: str = "{}") -> str:
    """An entry of :data:`SPACE`, whose parts are ``put`` and ``get``."""
    return (
        f"[[{SPACE}.known_failure]]\nissue = {issue}\nsays = 'case {issue}'\n"
        f"where = {where}\n{fields}\n"
    )


# ---- what cannot be written


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("b = 1", "b: holds no entry"),
        ("[b]", "b: holds no entry"),
        ("[b]\nknown_failure = [1]", r"b.known_failure: write each entry as \[\[b.known"),
        ("[[b.breaks]]\nsays = 'x'\nwhere = {}", "b: no kind 'breaks'"),
        ("[[b.cannot]]\nsays = 'x'\nwhere = {}", "b: `cannot` is reserved"),
        ("[b.known_failure]\nissue = 7", r"b.known_failure: write each entry as \[\[b.known"),
        (DEFECT.replace("where = {}\n", ""), r"b.known_failure, #7: no \['where'\]"),
        (DEFECT.replace("says = 'it breaks'\n", ""), r"b.known_failure, #7: no \['says'\]"),
        (DEFECT.replace("issue = 7\n", ""), r"b.known_failure, 'it breaks': no \['issue'\]"),
        (DEFECT.replace("issue = 7", "issue = '#7'"), "`issue` is '#7', not an issue number"),
        (DEFECT.replace("issue = 7", "issue = true"), "`issue` is True, not an issue number"),
        (DEFECT + "until = 'x'", r"b.known_failure, #7: no such field: \['until'\]"),
        (DEFECT.replace("it breaks", "It breaks"), "`says` is 'It breaks', not a sentence"),
        (DEFECT.replace("it breaks", "it breaks."), "`says` is 'it breaks.', not a sentence"),
        (DEFECT.replace("{}", "{ host = ['a'] }"), "no axis 'host'; the axes are"),
        (DEFECT.replace("{}", "{ leg = [] }"), r"`where.leg` is \[\], not a list of texts"),
        (DEFECT.replace("{}", "{ leg = 'a' }"), "`where.leg` is 'a', not a list of texts"),
        (DEFECT.replace("['put']", "[]"), r"`fails` is \[\], not a list of texts"),
        (DEFECT.replace("fails = ['put']", ""), "says neither what fails nor what leaks"),
        (DEFECT + "item = 'body'", "`item` is 'body', not an item"),
        (DEFECT + "item = 'control'", "a control's body passes"),
        (
            DEFECT.replace("fails", "leaks = { places = ['a'], text = 'x' }\nhides"),
            "hides parts and fails none",
        ),
        (DEFECT + "leaks = { places = ['a'] }", "`leaks` is .*, not places and a text"),
        (DEFECT + "leaks = { places = ['a'], text = '' }", "`leaks` is .*, not places and a text"),
        (DEFECT + "leaks = { places = ['a'], text = '(' }", "`leaks` is .*, not places and a text"),
        ("[[b.refuses]]\nsays = 'x'\nwhere = {}\nparts = ['p']", r"no \['class'\]"),
        ("[[b.not_covered]]\nsays = 'x'\nwhere = {}", r"no \['parts'\]"),
        ("[[b.expects]]\nsays = 'x'\nwhere = {}", r"no \['answer'\]"),
        ("[[b.expects]]\nsays = 'x'\nwhere = {}\nanswer = 1", "`answer` is 1, not a table"),
    ],
)
def test_an_entry_nobody_could_read_is_refused_by_name(text: str, said: str) -> None:
    with pytest.raises(ExpectedError, match=said):
        load(text)


def test_a_star_is_any_text_and_every_other_character_is_itself() -> None:
    assert covers(["named/*", "login/*"], "login/put/lands")
    assert covers(["*/lands"], "block/put/several/lands")
    assert not covers(["login/put", "login/p.t/lands"], "login/put/lands")


# ---- what an entry means on a route


def test_two_entries_give_the_union_and_each_its_sentence(
    own_entries: "Callable[[str], None]",
) -> None:
    own_entries(_entry(2, "fails = ['put']") + _entry(1, "fails = ['get']"))
    known = _promise.known_failure(asked_cells()[SPACE][0], SPACE)
    assert known is not None
    assert known.raises.parts == {"put", "get"}
    assert known.reason == "case 2 (#2); case 1 (#1)"


LEAKS = "leaks = { places = ['console'], text = 'x' }"


@pytest.mark.parametrize(
    ("first", "second", "said"),
    [
        ("fails = ['put']", "fails = ['p*']", r"two entries for 'put': 'case 1 \(#1\)' and"),
        ("fails = ['get']\nhides = ['put']", "fails = ['put']", "both fails and hides 'put'"),
        (LEAKS, LEAKS, "two entries that leak"),
    ],
    ids=["one part failed twice", "failed and hidden", "leaked twice"],
)
def test_two_entries_for_one_thing_are_an_error_drawn_or_not(
    own_entries: "Callable[[str], None]", first: str, second: str, said: str
) -> None:
    """On a route that no run draws too: only the dump would meet it there."""
    undrawn = next(
        one
        for one in _promise.promises(BED)
        if not one.drawn and {"put", "get"} <= one.parts.keys()
    )
    where = ", ".join(f"{axis} = [{value!r}]" for axis, value in undrawn.axes.items())
    both = _entry(1, first, f"{{ {where} }}") + _entry(2, second, f"{{ {where} }}")
    own_entries(both.replace(SPACE, undrawn.behaviour))
    with pytest.raises(ExpectedError, match=said):
        _promise.promises(BED)


def test_two_entries_for_the_part_asked_for_are_an_error(
    own_entries: "Callable[[str], None]",
) -> None:
    own_entries(_entry(1, "fails = ['put']") + _entry(2, "fails = ['p*']"))
    with pytest.raises(ExpectedError, match="'put' is in 2 entries"):
        _expected_at.breaks(asked_cells()[SPACE][0], SPACE, "put")


def test_a_hidden_part_keeps_the_issue_that_hides_it(own_entries: "Callable[[str], None]") -> None:
    own_entries(_entry(3, "fails = ['get']\nhides = ['put']"))
    made = next(one for one in _promise.promises(HERMETIC) if one.behaviour == SPACE)
    assert (made.parts["put"], made.parts["get"]) == ({"hidden": 3}, {"fails": 3})


def test_a_leak_of_the_control_alone_is_a_known_failure_of_its_routes(
    own_entries: "Callable[[str], None]",
) -> None:
    """Where the contract has the same issue, the contract's sentence says it."""
    control = _entry(4, f"item = 'control'\n{LEAKS}")
    own_entries(control)
    assert {entry.item for entry, _ in _promise.failing_routes(HERMETIC)} == {"control"}
    own_entries(_entry(4, "fails = ['put']") + control)
    assert {entry.item for entry, _ in _promise.failing_routes(HERMETIC)} == {"contract"}


def test_an_item_with_no_named_parts_cannot_be_said_to_fail(
    own_entries: "Callable[[str], None]",
) -> None:
    own_entries(DEFECT.replace("b.", "exec-output-exact.").replace("'put'", "'item'"))
    with pytest.raises(ExpectedError, match="has no named parts"):
        _promise.known_failure(asked_cells()["exec-output-exact"][0], "exec-output-exact")


def test_a_behaviour_no_row_is_cannot_be_asked_about_or_named(
    own_entries: "Callable[[str], None]",
) -> None:
    cell = asked_cells()[SPACE][0]
    for ask in (
        lambda: _expected_at.refusal(cell, "transfer-spaces"),
        lambda: _promise.known_failure(cell, "transfer-spaces"),
        lambda: _promise.declared_parts(cell, "transfer-spaces"),
    ):
        with pytest.raises(ExpectedError, match="no behaviour 'transfer-spaces'"):
            ask()
    own_entries(DEFECT.replace("b.", "transfer-spaces."))
    with pytest.raises(ExpectedError, match="no behaviour 'transfer-spaces'"):
        _promise.promises(HERMETIC)


def test_a_made_cell_answers_what_it_states_and_refuses_the_rest(
    own_entries: "Callable[[str], None]",
) -> None:
    real = next(cell for cell in asked_cells()[SPACE] if cell.cell.transfer == "nc")
    made = dataclasses.replace(real, route_facts=None)

    def ask(where: str) -> "Entry | None":
        own_entries(_entry(7, "fails = ['put']", where))
        return _expected_at.breaks(made, SPACE, "put")

    assert ask("{ transfer = ['nc'], host_class = ['unix'] }") is not None
    assert ask("{ transfer = ['scp'], profile = ['gnu'] }") is None
    with pytest.raises(ExpectedError, match=r"does not state its \['profile'\]"):
        ask("{ transfer = ['nc'], profile = ['gnu'] }")


# ---- the committed file


def _listed() -> "list[Entry]":
    return [entry for listed in _expected.entries().values() for entry in listed]


def test_the_axes_are_those_of_a_route() -> None:
    assert (*AXES, "venue", LEG) == _expected.AXES


def test_every_entry_is_about_routes_and_parts_that_are_asked() -> None:
    """Each entry has a route, each value of its ``where`` one of those, each pattern a part."""
    for entry in _listed():
        routes = [
            cell
            for cell in asked_cells()[entry.behaviour]
            if entry in matching(cell, entry.behaviour, entry.kind, entry.item)
        ]
        about = f"{entry.behaviour}.{entry.kind}: {entry.sentence}"
        assert routes, f"{about}: no asked route"
        for axis, values in entry.where.items():
            assert set(values) == {axes_of(cell)[axis] for cell in routes}, f"{about}: {axis}"
        names = {part for cell in routes for part in _promise.declared_parts(cell, entry.behaviour)}
        for pattern in (*entry.parts, *entry.hides):
            assert any(covers([pattern], name) for name in names), (
                f"{about}: {pattern!r} is none of the parts {sorted(names)}"
            )


_ONE_ENUMERATION = pytest.mark.xdist_group("every_promise")
"""Keeps the tests over :func:`promised` on one worker, so it is made once."""


@pytest.fixture(scope="module")
def promised() -> "dict[str, list[RoutePromise]]":
    return {venue: _promise.promises(venue) for venue in VENUES}


@_ONE_ENUMERATION
def test_every_route_has_one_promise_for_each_part(promised) -> None:
    """Made whole, so an entry that two routes' items read differently, or two entries for one
    part, is found here and not in a run. Every promise has a part."""
    for made in promised.values():
        assert made
        assert [one.route for one in made if not one.parts] == []


@_ONE_ENUMERATION
def test_sudo_s_refusal_is_drawn_on_the_one_host_that_refuses_it(promised) -> None:
    """test2 is the only host where sudo refuses a user, so nothing else would show that one of
    these is no longer asked: the second user, named on each term, and the leg's own login."""
    refused = {
        (one.axes["specimen"], one.axes["connection"], one.axes["entry"], part)
        for one in promised[BED]
        for part, state in one.parts.items()
        if part.endswith("/sudo/refused") and one.drawn and not state
    }
    user, login = "named/sudo/refused", "login/sudo/refused"
    terms = {user: ("ssh", "telnet", "console"), login: ("ssh", "telnet")}
    assert refused == {
        ("test2", term, entry, part)
        for part, found in terms.items()
        for term in found
        for entry in (RUN, EXEC)
    }


def test_the_file_is_in_the_order_it_says() -> None:
    order = [row.id for row in SURFACES]
    found = [(order.index(e.behaviour), KINDS.index(e.kind), e.issue or 0) for e in _listed()]
    for at, (one, right) in enumerate(zip(found, sorted(found), strict=True)):
        entry = _listed()[at]
        assert one == right, f"out of place: {entry.behaviour}.{entry.kind}: {entry.sentence}"


def test_a_leak_is_never_in_a_value() -> None:
    """Frame text in what a call returns is a failed part, which the entry has to name."""
    leaking = [entry for entry in _listed() if entry.leaks]
    assert leaking
    for entry in leaking:
        assert entry.leaks is not None
        assert set(entry.leaks.places) <= set(LEAK_PLACES)


def test_the_file_is_read_without_pytest_or_otto() -> None:
    read = (
        "import sys; from tests.conformance import _expected; assert _expected.entries(); "
        "print([one for one in ('pytest', 'otto') if one in sys.modules])"
    )
    ran = subprocess.run(
        [sys.executable, "-c", read], cwd=CHECKOUT_ROOT, capture_output=True, text=True, check=True
    )
    assert ran.stdout.strip() == "[]"


def test_listing_parts_never_asks_with_the_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever lists an item's parts asks for one part by name: one that asked with the parts
    would call itself."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("asked with the parts while they are being listed")

    monkeypatch.setattr(_promise, "_claimed", refuse)
    for venue in VENUES:
        for row, cell, _ in asked_items(venue):
            listed = getattr(module_of(row.contract), "asked_parts", None)
            if listed is not None:
                assert listed(cell, row.contract.partition("::")[2])
        assert _obligations.obligations(venue)
