"""The route each conformance cell states: every axis filled, and no two cells alike.

Hostless: a route is read off hosts otto builds from the lab data, none of them opened.
"""

import dataclasses
import getpass
import importlib
import socket

import pytest

from otto.host.host import BaseHost
from otto.testing.route import AXES, Route, whole_key
from tests._fixtures.support_matrix import MAIN, SURFACES, Surface
from tests.conformance import _answer, _path_domain
from tests.conformance._bed import bed_space
from tests.conformance._cells import hermetic_space
from tests.conformance._container_cells import all_container_cells
from tests.conformance._entry import (
    APP_SHELL,
    CHAINED,
    EXEC,
    LOGIN,
    MARKING_SETUP_HOOK,
    OWN_CREDENTIAL,
    PROXIED,
    RUN,
    crossed,
    entries_of,
    hooked_leg,
    leg_of,
    selection_of,
    space_for,
    switches_from,
)
from tests.conformance._ftp_jail_cell import all_ftp_jail_cells
from tests.conformance._login_session import cli_argv
from tests.conformance._obligations import applicability, key_of, module_of, selection_for
from tests.conformance._resolved import ResolvedCell
from tests.conformance._route import NONE, login_and_chain, route_of
from tests.conformance._sample import cell_label
from tests.conformance._spaces import EXTRA_CELLS, extras_of, space_of
from tests.conformance._venue import BED, BED_ONLY_MODULES, HERMETIC

# Its subject is the conformance suite's own plan and judges; the suite runs on one Python.
pytestmark = pytest.mark.interpreter_agnostic


@pytest.fixture(scope="module")
def bed() -> "list[ResolvedCell]":
    return bed_space()


def _cell(space: "list[ResolvedCell]", element: str, term: str, transfer: str) -> ResolvedCell:
    (found,) = [
        resolved
        for resolved in space
        if (resolved.cell.element, resolved.cell.term, resolved.cell.transfer)
        == (element, term, transfer)
    ]
    return found


def _legs(resolved: ResolvedCell) -> "list[ResolvedCell]":
    legs = [leg_of(resolved, leg) for leg in (PROXIED, CHAINED, OWN_CREDENTIAL)]
    return [leg for leg in legs if leg is not None]


def _bed_routes(bed: "list[ResolvedCell]") -> "list[Route]":
    """The route of every way a contract reaches the bed: each cell, extra cell, leg and
    hooked cell, by each entry it has."""
    routes = []
    for resolved in (*bed, *all_container_cells(), *all_ftp_jail_cells()):
        for reached in (resolved, *_legs(resolved)):
            routes += [route_of(reached, entry=entry) for entry in entries_of(reached)]
        hooked = hooked_leg(resolved)
        if hooked is not None:
            routes.append(route_of(hooked, entry=EXEC))
    return routes


def test_every_cell_of_every_space_has_a_route(bed):
    hermetic = [
        route_of(resolved, entry=entry)
        for resolved in hermetic_space()
        for entry in entries_of(resolved)
    ]
    assert hermetic
    for route in (*hermetic, *_bed_routes(bed)):
        for axis in AXES:
            assert getattr(route, axis) not in ("", None), (axis, route)
            assert "" not in route.path, route


def test_two_cells_never_share_a_whole_key(bed):
    keys = [whole_key(route) for route in _bed_routes(bed)]
    assert len(set(keys)) == len(keys)
    base = [route_of(resolved, entry=entry) for resolved in bed for entry in entries_of(resolved)]
    assert len({whole_key(route) for route in base}) == 2 * len(bed)


@pytest.mark.parametrize(
    ("element", "term", "path"),
    [
        ("test1", "ssh", ()),
        ("test2", "ssh", ()),
        ("test2", "console", ("test1",)),
        ("bb1161", "telnet", ("test1",)),
        ("zephyr37_fat", "telnet", ("test4",)),
    ],
)
def test_a_path_is_what_the_term_dials(bed, element, term, path):
    """A console's path is its server's, which the host's own hop does not say."""
    found = [r for r in bed if (r.cell.element, r.cell.term) == (element, term)]
    assert found
    assert {route_of(resolved, entry=RUN).path for resolved in found} == {path}


def test_a_busybox_element_is_of_the_unix_class_and_a_board_of_the_zephyr_class(bed):
    classes = {
        r.cell.element: route_of(r, entry=RUN).host_class
        for r in bed
        if r.cell.element in ("bb1350", "zephyr37_fat")
    }
    assert classes == {"bb1350": "unix", "zephyr37_fat": "zephyr"}


def test_a_container_route_names_its_parent_and_no_minted_name():
    routes = {cell.parent: route_of(cell, entry=EXEC) for cell in all_container_cells()}
    assert set(routes) == {"test1", "test3"}
    for parent, route in routes.items():
        assert route.path == ("parent", f"{parent}/{parent}")
        assert route.specimen.endswith(f"-on-{parent}/{parent}.project1.api")
        assert (route.host_class, route.login, route.profile) == ("container", NONE, NONE)


def test_a_hooked_route_names_the_declared_hook_not_the_registered_one(bed):
    hooked = hooked_leg(_cell(bed, "test1", "ssh", "scp"))
    assert hooked is not None
    assert route_of(hooked, entry=EXEC).landing == f"bash+{MARKING_SETUP_HOOK}"


def test_a_leg_names_its_whole_chain_with_its_proxies(bed):
    base = _cell(bed, "test1", "ssh", "scp")
    chains = {leg.leg: route_of(leg, entry=RUN).login for leg in _legs(base)}
    assert route_of(base, entry=RUN).login == "vagrant"
    assert chains == {
        PROXIED: "vagrant>su:test",
        CHAINED: "vagrant>sudo-su-shell:mysql>su:test",
    }


def test_a_login_by_the_command_line_names_the_user_the_command_line_names(bed):
    """The login a cell is asked for is the one its command line names, and the route follows
    it; asked for none, both are the cell's own login's."""
    base = _cell(bed, "test1", "ssh", "scp")
    assert "--user" not in cli_argv(base)
    assert route_of(base, entry=LOGIN).login == "vagrant"
    asked = dataclasses.replace(base, asked_login="mysql")
    assert cli_argv(asked)[-2:] == ["--user", "mysql"]
    assert route_of(asked, entry=LOGIN).login == "vagrant>sudo-su-shell:mysql"


@pytest.mark.parametrize(
    ("leg", "asked", "chain"),
    [
        ("", "vagrant", "vagrant"),
        ("", "test", "test"),
        ("", "mysql", "vagrant>sudo-su-shell:mysql"),
        ("", "root", "vagrant>su:root"),
        (PROXIED, "test", "vagrant>su:test"),
        (CHAINED, "test", "vagrant>sudo-su-shell:mysql>su:test"),
    ],
)
def test_a_login_that_names_an_account_walks_that_accounts_chain(bed, leg, asked, chain):
    """Whether or not it lands: a session's own login is reached as the session is, any other
    account as the lab entry declares it, and root, which it does not declare, by ``su``."""
    base = _cell(bed, "test1", "ssh", "scp")
    cell = leg_of(base, leg) if leg else base
    assert cell is not None
    assert cell.route_facts is not None
    login, walked = login_and_chain(cell, cell.route_facts, asked, LOGIN)
    assert (login, ">".join(walked or ())) == (asked, chain)


@pytest.mark.parametrize(
    ("leg", "asked", "chain"),
    [
        ("", None, "vagrant"),
        ("", "mysql", "vagrant>sudo-su-shell:mysql"),
        ("", "test", "vagrant>su:test"),
        (PROXIED, "mysql", "vagrant>su:test>su:vagrant>sudo-su-shell:mysql"),
        (PROXIED, "root", "vagrant>su:test>su:root"),
        (CHAINED, "mysql", "vagrant>sudo-su-shell:mysql>su:test>su:vagrant>sudo-su-shell:mysql"),
    ],
)
def test_an_application_shell_switches_from_the_login_its_session_is_open_as(
    bed, leg, asked, chain
):
    """``AppShell`` opens the host's session first and then becomes its ``user``, so on a leg it
    does not walk the account's own chain: an account reached ``via`` another than the one the
    session is open as is switched to from that one, itself switched to first."""
    base = _cell(bed, "test1", "ssh", "scp")
    cell = leg_of(base, leg) if leg else base
    assert cell is not None
    by_shell = dataclasses.replace(cell, asked_login=asked)
    assert route_of(by_shell, entry=APP_SHELL).login == chain


@pytest.mark.parametrize(
    ("creds", "why"),
    [
        ([("a", "b"), ("b", "a")], "comes back to itself"),
        ([("a", "a")], "comes back to itself"),
        ([("a", "gone")], "has no cred over ssh"),
    ],
)
def test_a_switch_whose_way_never_reaches_the_login_is_refused(creds, why):
    """A lab entry that says so has no route to state, and must not be walked for ever."""
    ways = [{"login": login, "proxy": "su", "via": via} for login, via in creds]
    entry = {"creds": [{"login": "me", "password": "x"}, *ways]}
    with pytest.raises(ValueError, match=why):
        switches_from(entry, "me", "ssh")


def test_the_terminal_of_a_route_is_the_one_the_item_asks_for(bed):
    base = _cell(bed, "test1", "ssh", "scp")
    asked = {
        value: route_of(dataclasses.replace(base, terminal=value), entry=RUN).terminal
        for value in (None, True, False)
    }
    assert asked == {None: "unset", True: "on", False: "off"}


def test_a_transfer_that_signs_in_names_its_account_on_the_transfer_axis_alone(bed):
    """On a base cell too, where the cell itself leaves ``transfer_login`` unset."""
    base = _cell(bed, "test1", "ssh", "ftp")
    own = leg_of(base, OWN_CREDENTIAL)
    assert base.transfer_login is None
    assert own is not None
    routes = [route_of(resolved, entry=NONE) for resolved in (base, own)]
    assert [route.transfer for route in routes] == ["ftp+login:vagrant", "ftp+login:test"]
    assert {route.login for route in routes} == {"vagrant"}
    assert route_of(_cell(bed, "test1", "ssh", "scp"), entry=NONE).transfer == "scp"


def test_the_jail_is_reached_as_its_parent_and_signs_in_for_itself():
    (jail,) = all_ftp_jail_cells()
    route = route_of(jail, entry=NONE)
    assert route.specimen == "test3-ftpjail/test3"
    assert (route.path, route.host_class) == ((), "unix")
    assert (route.login, route.transfer) == ("vagrant", "ftp+login:vagrant")


def test_the_loopback_route_names_the_user_the_run_is():
    loopback = [cell for cell in hermetic_space() if cell.proxied is not None]
    assert loopback
    user = getpass.getuser()
    for resolved in loopback:
        assert route_of(resolved, entry=RUN).login == user
        leg = leg_of(resolved, PROXIED)
        assert leg is not None
        assert route_of(leg, entry=RUN).login == f"{user}>su:{leg.login}"


def test_a_cell_no_venue_resolved_has_no_route():
    modelled = dataclasses.replace(hermetic_space()[0], route_facts=None)
    with pytest.raises(ValueError, match="no route facts"):
        route_of(modelled, entry=RUN)


def test_a_login_that_does_not_resolve_is_refused_not_named_none(bed):
    """``none`` says nobody logs in; a chain otto refuses to walk is not that."""
    leg = leg_of(_cell(bed, "test1", "ssh", "scp"), PROXIED)
    assert leg is not None
    assert leg.route_facts is not None
    for entry, asked, field, unresolved in (
        (RUN, None, "login_chain", None),
        (LOGIN, "mysql", "declared_chains", {"mysql": None}),
    ):
        broken = dataclasses.replace(
            leg,
            asked_login=asked,
            route_facts=dataclasses.replace(leg.route_facts, **{field: unresolved}),
        )
        with pytest.raises(ValueError, match="resolves to no account"):
            route_of(broken, entry=entry)


def test_no_route_opens_a_host(monkeypatch):
    def opened(*args, **kwargs):
        raise AssertionError("a route was read from an open host")

    monkeypatch.setattr(BaseHost, "__aenter__", opened)
    monkeypatch.setattr(socket.socket, "connect", opened)
    assert _bed_routes(bed_space())
    assert [route_of(resolved, entry=RUN) for resolved in hermetic_space()]


def test_the_venue_is_recorded(bed):
    assert {route.venue for route in _bed_routes(bed)} == {"bed"}
    assert {route_of(cell, entry=RUN).venue for cell in hermetic_space()} == {"hermetic"}


def test_every_label_has_one_route_facts(bed):
    """A leg's facts are its own: none is left holding its base cell's chain or account."""
    for resolved in bed:
        for leg in _legs(resolved):
            assert leg.route_facts is not None, cell_label(leg)
            assert leg.route_facts != resolved.route_facts, cell_label(leg)
            assert leg.route_facts.transfer_login == leg.transfer_login, cell_label(leg)


# --- what each row observes, and where it is asked ------------------------------------------

_BY_ROW = pytest.mark.parametrize("row", SURFACES, ids=lambda row: row.id)

_DRAWING_MODULES = [
    "test_answer_contract",
    "test_answer_traced_contract",
    "test_answer_traced_at_open_contract",
    "test_answer_expect_contract",
    "test_answer_backreference_contract",
    "test_path_contract",
    "test_path_home_contract",
    "test_path_home_user_contract",
    "test_path_home_user_console_contract",
]


def _by_key(row: Surface, cells: "list[ResolvedCell]") -> "dict[str, set[bool]]":
    """The key of each of *cells* for *row*, with every answer its rule gives there."""
    rule = applicability(module_of(row.contract))
    answers: "dict[str, set[bool]]" = {}
    for cell in cells:
        key = key_of(row.contract, cell)
        answers.setdefault(key, set()).add(rule is None or bool(rule.applies(cell)))
    return answers


@_BY_ROW
def test_a_row_observes_axes_of_a_route(row):
    assert row.observes <= set(AXES)


@_BY_ROW
@pytest.mark.parametrize("venue", [BED, HERMETIC])
def test_two_routes_with_one_key_get_one_answer(row, venue):
    """Over every transfer, also where collection keeps one: else the row observes too little."""
    selection = selection_for(row)
    answers = _by_key(row, crossed(space_of(venue, row.domain.spaces), selection))
    assert answers
    assert {key: found for key, found in answers.items() if len(found) > 1} == {}


@_BY_ROW
def test_every_rows_domain_is_what_collection_does(row):
    """The markers and flags stay the source of a collection; the row says the same."""
    extras = extras_of(vars(module_of(row.contract)))
    assert row.domain.spaces == (MAIN, *(EXTRA_CELLS[name][1] for name in extras))
    assert selection_for(row) == selection_of(row.contract)


@_BY_ROW
def test_keeping_one_transfer_loses_no_key_and_changes_no_answer(row):
    """What ``space_for`` leaves out holds nothing the row could have seen: a key of an account
    only a transfer signs in as would be one asked and never collected."""
    space = space_of(BED, row.domain.spaces)
    every = crossed(space, selection_for(row))
    kept = space_for(row.contract, space, venue=BED)
    assert len(kept) < len(every) or not row.domain.entries
    assert _by_key(row, kept) == _by_key(row, every)


@pytest.mark.parametrize("name", _DRAWING_MODULES)
@pytest.mark.parametrize("venue", [BED, HERMETIC])
def test_applies_and_drawn_is_the_predicate(name, venue, monkeypatch):
    """A module with a draw says its rule and its draw apart, and collects by both."""
    module = importlib.import_module(f"tests.conformance.{name}")
    (row, *_) = [row for row in SURFACES if module_of(row.contract) is module]
    space = space_of(venue, row.domain.spaces)
    monkeypatch.setattr(_answer, "_venue_domain", lambda draw: draw(space, venue))
    monkeypatch.setattr(
        _path_domain, "_venue_domain", lambda _extras: _path_domain.path_domain(space)
    )
    kept = module.drawn(space, venue)
    both = [cell_label(cell) for cell in space if module.applies(cell) and cell_label(cell) in kept]
    assert both or (venue == HERMETIC and f"{name}.py" in BED_ONLY_MODULES)
    assert [cell_label(cell) for cell in space if module.applicable_cell(cell)] == both


def test_a_small_hermetic_sample_always_holds_a_cell_traced_at_open():
    """Few hermetic cells have a hook; a sample with none of them would fail collection."""
    (row,) = [row for row in SURFACES if row.id == "answer-traced-at-open"]
    module = module_of(row.contract)
    cells = space_for(row.contract, space_of(HERMETIC, row.domain.spaces), venue=HERMETIC)
    assert cells
    assert all(module.applies(cell) for cell in cells)


def test_the_two_extra_answer_cells_are_decided_in_the_draw_alone(bed, monkeypatch):
    """What the draw drops is dropped from collection too: there is no second list."""
    module = importlib.import_module("tests.conformance.test_answer_expect_contract")
    extra = module.PROMPT_AND_ANSWER_IN_ROUND_ONE
    monkeypatch.setattr(_answer, "_venue_domain", lambda draw: draw(bed, BED))
    cells = [cell for cell in bed if cell_label(cell) in extra]
    assert [module.applicable_cell(cell) for cell in cells] == [True, True]
    monkeypatch.setattr(module, "drawn", _answer.answer_domain)
    assert [module.applicable_cell(cell) for cell in cells] == [False, False]


def test_every_module_with_a_draw_says_both_halves():
    modules = {module_of(row.contract) for row in SURFACES}
    halves = {
        half: {m.__name__.rpartition(".")[2] for m in modules if hasattr(m, half)}
        for half in ("applies", "drawn")
    }
    assert halves == {"applies": set(_DRAWING_MODULES), "drawn": set(_DRAWING_MODULES)}


def test_the_long_command_is_asked_of_busybox_over_ssh_whatever_the_transfer(bed):
    """The answer does not depend on how files move, so the rule does not either."""
    row = next(row for row in SURFACES if row.id == "failure-long-exec")
    module = module_of(row.contract)
    cells = crossed(bed, selection_for(row))
    asked = [cell_label(cell) for cell in cells if module.applicable_cell(cell)]
    assert asked == ["bed-busybox[bb1350:ssh:shell:exec]", "bed-busybox[bb1350:ssh:nc:exec]"]
