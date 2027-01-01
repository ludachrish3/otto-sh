"""The entry a command reaches a conformance cell's host by.

No host is opened here: every cell is picked from ``bed_space()`` or
``hermetic_space()`` by its fields, and the conftest hook is driven through a
recording ``Metafunc`` the way ``tests/unit/test_conformance_bed.py`` drives it.
"""

import ast
import dataclasses
from types import SimpleNamespace

import pytest

from otto.host.factory import create_host_from_dict
from tests._fixtures.labdata import element_for, host_data
from tests.conformance import _entry, _spaces
from tests.conformance import conftest as _conformance_conftest
from tests.conformance._bed import BED_TECH, bed_space
from tests.conformance._cells import BUSYBOX_ARTIFACT, LOCAL, hermetic_space
from tests.conformance._entry import (
    EMBEDDED,
    EXEC,
    LOCAL_FAMILY,
    RUN,
    UNIX,
    Selection,
    entries_declared,
    entries_of,
    entries_of_node,
    has_terminal,
    hooked_leg,
    offers_no_terminal,
    password_sudo_on,
    project,
    proxied_on,
    space_for,
    with_entry,
)
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import _rank, cell_label, draw

# Its subject is the conformance suite's own plan and judges; the suite runs on one Python.
pytestmark = pytest.mark.interpreter_agnostic


def lab_entry(resolved: ResolvedCell) -> dict:
    return host_data(resolved.cell.element, BED_TECH)


def test_projection_keeps_one_cell_per_element_and_term():
    projected = project(bed_space())
    pairs = [(r.cell.element, r.cell.term) for r in projected]
    assert len(set(pairs)) == len(pairs)
    assert set(pairs) == {(r.cell.element, r.cell.term) for r in bed_space()}


def test_projection_keeps_the_space_order():
    space = bed_space()
    projected = project(space)
    assert projected == [r for r in space if r in projected]


def test_a_busybox_artifact_cell_has_no_exec_entry():
    local = next(r for r in hermetic_space() if r.kind == LOCAL)
    busybox = next(
        (r for r in hermetic_space() if r.kind == BUSYBOX_ARTIFACT),
        dataclasses.replace(local, kind=BUSYBOX_ARTIFACT),
    )
    assert entries_of(busybox) == [RUN]
    assert entries_of(local) == [RUN, EXEC]
    assert hooked_leg(busybox) is None


def test_a_network_hop_keeps_the_hooked_leg():
    hopped = next(r for r in bed_space() if r.cell.term == "ssh" and lab_entry(r).get("hop"))
    assert hopped.open_shell_host is not None
    leg = hooked_leg(hopped)
    assert leg is not None
    assert (leg.entry, leg.hooked) == (EXEC, True)


def test_an_ssh_exec_expects_a_terminal_proxied_or_not():
    plain = next(r for r in bed_space() if r.cell.term == "ssh")
    proxied = dataclasses.replace(plain, proxied_login=True)
    assert has_terminal(with_entry(proxied, EXEC)) is True
    assert has_terminal(with_entry(plain, EXEC)) is True


def space_for_all(resolved: ResolvedCell) -> "list[ResolvedCell]":
    """Every leg of *resolved*: each entry it admits, and its hooked leg."""
    legs = [with_entry(resolved, entry) for entry in entries_of(resolved)]
    leg = hooked_leg(resolved)
    return legs + ([leg] if leg is not None else [])


@pytest.mark.parametrize(
    ("facts", "terminal"),
    [
        pytest.param({}, True, id="plain-ssh-exec"),
        pytest.param({"hooked": True}, True, id="hooked"),
        pytest.param({"proxied_login": True}, True, id="proxied"),
        pytest.param({"entry": RUN}, True, id="run"),
        pytest.param({"family": LOCAL_FAMILY}, False, id="local-exec"),
        pytest.param({"family": LOCAL_FAMILY, "entry": RUN}, False, id="local-run"),
    ],
)
def test_has_terminal_is_read_off_the_cells_facts(facts, terminal):
    """An unset ``terminal`` is a terminal on every host but the local one, whatever else holds."""
    plain = with_entry(next(r for r in bed_space() if r.cell.term == "ssh"), EXEC)
    assert has_terminal(dataclasses.replace(plain, **facts)) is terminal


@pytest.mark.parametrize(
    ("facts", "offers"),
    [
        pytest.param({}, True, id="plain-ssh"),
        pytest.param({"entry": RUN}, True, id="plain-ssh-run"),
        pytest.param({"hooked": True}, False, id="hooked"),
        pytest.param({"proxied_login": True}, False, id="proxied"),
        pytest.param({"family": EMBEDDED}, False, id="embedded"),
        pytest.param({"family": LOCAL_FAMILY}, True, id="local"),
        pytest.param({"family": LOCAL_FAMILY, "hooked": True}, True, id="local-whatever-else"),
    ],
)
def test_whether_a_cell_offers_no_terminal_is_read_off_its_facts(facts, offers):
    """Each fact moves the answer alone; the entry does not, it is the host's ability."""
    plain = with_entry(next(r for r in bed_space() if r.cell.term == "ssh"), EXEC)
    assert offers_no_terminal(dataclasses.replace(plain, **facts)) is offers


@pytest.mark.parametrize("term", ["telnet", "console"])
def test_a_unix_telnet_or_console_cell_offers_no_session_without_a_terminal(term):
    resolved = next(r for r in bed_space() if r.family == "unix" and r.cell.term == term)
    assert offers_no_terminal(resolved) is False


@pytest.mark.parametrize("term", ["telnet", "console"])
def test_a_unix_telnet_or_console_exec_reads_a_terminal(term):
    resolved = next(r for r in bed_space() if r.family == "unix" and r.cell.term == term)
    assert has_terminal(with_entry(resolved, EXEC)) is True


def test_a_hooked_leg_has_a_label_of_its_own():
    resolved = next(r for r in bed_space() if r.open_shell_host is not None)
    leg = hooked_leg(resolved)
    assert leg is not None
    plain = cell_label(with_entry(resolved, EXEC))
    assert cell_label(leg) == plain.replace("[", "-hooked[", 1)
    assert cell_label(leg) != plain


def test_no_bed_cell_is_a_proxied_login_today():
    """So the row above is unit-only, and says so."""
    assert not any(r.proxied_login for r in bed_space())


def test_a_proxied_cred_is_read_as_a_proxied_login():
    """The positive control for the fact the venues read: a cred with a ``proxy``.

    Read off the lab entry, and checked against what otto itself resolves from
    the same entry, so the two can only agree by both being right.
    """
    entry = dict(host_data("test1", BED_TECH))
    entry["creds"] = [
        {"login": "root", "proxy": "su", "via": "vagrant"},
        {"login": "vagrant", "password": "vagrant"},
    ]
    direct = dict(host_data("test1", BED_TECH))
    assert proxied_on(entry, "ssh", family=UNIX) is True
    assert proxied_on(direct, "ssh", family=UNIX) is False
    host = create_host_from_dict(entry, element=element_for("test1", BED_TECH))
    assert host._connections.term == "ssh"
    assert host._connections.proxy_hops
    # A cred scoped to another protocol is not the ssh login's pick.
    scoped = dict(direct, creds=[{**entry["creds"][0], "protocols": ["telnet"]}, *direct["creds"]])
    assert proxied_on(scoped, "ssh", family=UNIX) is False
    assert proxied_on(scoped, "telnet", family=UNIX) is True


def test_proxied_on_fails_loudly_when_the_fact_is_missing():
    """A unix entry with no creds is an unreadable fact, not a direct login."""
    with pytest.raises(LookupError, match="declares no creds"):
        proxied_on({"name": "x"}, "ssh", family=UNIX)
    with pytest.raises(ValueError, match="unknown family"):
        proxied_on({"creds": []}, "ssh", family="mystery")
    # Families that cannot proxy answer without reading the entry.
    assert proxied_on({}, "console", family=EMBEDDED) is False
    assert proxied_on({}, "local", family=LOCAL_FAMILY) is False


def test_password_sudo_on_reads_the_login_s_password_and_identity():
    """A non-root login with a password is one sudo would ask; root, or no password, is not."""
    vagrant = {"creds": [{"login": "vagrant", "password": "vagrant"}]}
    assert password_sudo_on(vagrant, "ssh", family=UNIX) is True
    assert password_sudo_on({"creds": [{"login": "vagrant"}]}, "ssh", family=UNIX) is False
    root = {"creds": [{"login": "root", "password": "x"}]}
    assert password_sudo_on(root, "ssh", family=UNIX) is False
    proxied = {"creds": [{"login": "root", "proxy": "su", "via": "vagrant"}]}
    assert password_sudo_on(proxied, "ssh", family=UNIX) is False
    scoped = {"creds": [{"login": "root", "protocols": ["telnet"]}, *vagrant["creds"]]}
    assert password_sudo_on(scoped, "ssh", family=UNIX) is True
    assert password_sudo_on(scoped, "telnet", family=UNIX) is False
    assert password_sudo_on({}, "local", family=LOCAL_FAMILY) is False
    with pytest.raises(LookupError, match="declares no creds"):
        password_sudo_on({"name": "x"}, "ssh", family=UNIX)


def test_an_embedded_telnet_cell_has_both_entries():
    embedded = next(r for r in bed_space() if r.family == "embedded" and r.cell.term == "telnet")
    assert entries_of(embedded) == [RUN, EXEC]


@pytest.mark.parametrize("term", ["telnet", "console"])
def test_a_unix_non_ssh_cell_has_no_hooked_leg(term):
    resolved = next(r for r in bed_space() if r.family == "unix" and r.cell.term == term)
    assert entries_of(resolved) == [RUN, EXEC]
    assert resolved.open_shell_host is None
    assert hooked_leg(resolved) is None


def test_the_label_names_the_entry():
    resolved = bed_space()[0]
    assert cell_label(with_entry(resolved, EXEC)).endswith(":exec]")
    assert cell_label(resolved).count(":") == 2


def test_two_entries_of_one_cell_rank_independently():
    resolved = next(r for r in bed_space() if hooked_leg(r) is not None)
    legs = space_for_all(resolved)
    orders = {
        tuple(sorted(range(3), key=lambda i, seed=seed: _rank(seed, legs[i])))
        for seed in range(200)
    }
    assert len(orders) == 6, orders
    # And a draw of one keeps a single leg, not a cell's every entry.
    assert {len({r.entry for r in draw(legs, 1, seed)}) for seed in range(20)} == {1}


def test_the_entries_marker_is_read_by_ast():
    module = ast.parse(
        "import pytest\n"
        "@pytest.mark.entries('run', 'exec')\n"
        "def test_marked(): ...\n"
        "def test_unmarked(): ...\n"
        "@pytest.mark.entries('run', 'teleport')\n"
        "def test_misspelt(): ...\n"
    )
    marked, unmarked, misspelt = module.body[1:]
    assert entries_of_node(marked) == [RUN, EXEC]
    assert entries_of_node(unmarked) == []
    with pytest.raises(ValueError, match="teleport"):
        entries_of_node(misspelt)


def test_the_command_contracts_declare_their_entries():
    assert entries_declared(
        "tests/conformance/test_exec_contract.py::test_exec_reports_the_documented_exit_code"
    ) == [RUN, EXEC]
    assert entries_declared(
        "tests/conformance/test_exec_contract.py::test_a_failing_command_is_not_reported_as_success"
    ) == [RUN]
    assert (
        entries_declared(
            "tests/conformance/test_transfer_contract.py::test_put_get_roundtrip_preserves_content"
        )
        == []
    )
    assert entries_declared("tests/conformance/test_fabricated.py::test_contract") == []


def test_space_for_crosses_the_projection_with_the_declared_entries(monkeypatch):
    monkeypatch.setattr(_entry, "selection_of", lambda contract: Selection((RUN,)))
    space = bed_space()
    assert space_for("any::test", space) == [with_entry(r, RUN) for r in project(space)]


def test_space_for_adds_the_hooked_leg_right_after_the_exec_leg(monkeypatch):
    monkeypatch.setattr(_entry, "selection_of", lambda contract: Selection((RUN, EXEC)))
    space = bed_space()
    assert space_for("any::test", space) == [
        leg for r in project(space) for leg in space_for_all(r)
    ]
    hooked = [leg for leg in space_for("any::test", space) if leg.hooked]
    assert hooked, "no bed cell has a hooked leg: the hooked-ssh kind would be checked nowhere"
    assert {(leg.entry, leg.cell.term, leg.proxied_login) for leg in hooked} == {
        (EXEC, "ssh", False)
    }


class _RecordingMetafunc:
    """Enough ``Metafunc`` for the conftest hook; ``config`` answers no seed."""

    def __init__(self, nodeid: str = "tests/conformance/test_fabricated.py::test_contract"):
        self.fixturenames = ["resolved_cell"]
        self.config = SimpleNamespace(
            stash=pytest.Stash(), getoption=lambda name, default=None: default
        )
        self.definition = SimpleNamespace(
            nodeid=nodeid,
            name=nodeid.rpartition("::")[2],
            get_closest_marker=lambda _name: None,
        )
        self.module = SimpleNamespace(__name__="fabricated_contract")
        self.parametrized = None
        self.ids = None

    def parametrize(self, argname, argvalues, ids=None, indirect=False):
        self.parametrized = [param.values[0] for param in argvalues]
        self.ids = [ids(cell) for cell in self.parametrized]


def test_an_unmarked_contract_draws_full_cells(monkeypatch):
    space = bed_space()
    monkeypatch.setattr(_spaces, "_SPACE", space)
    metafunc = _RecordingMetafunc()
    _conformance_conftest.pytest_generate_tests(metafunc)
    assert metafunc.parametrized == space
    assert all(ident.count(":") == 2 for ident in metafunc.ids)


def test_a_marked_contract_draws_projected_cells_times_its_entries(monkeypatch):
    space = bed_space()
    monkeypatch.setattr(_spaces, "_SPACE", space)
    monkeypatch.setattr(_entry, "selection_of", lambda contract: Selection((RUN, EXEC)))
    metafunc = _RecordingMetafunc()
    _conformance_conftest.pytest_generate_tests(metafunc)
    assert metafunc.parametrized == [leg for r in project(space) for leg in space_for_all(r)]
    assert len(set(metafunc.ids)) == len(metafunc.ids)
    # The full draw is memoised apart: an unmarked contract in the same session
    # still gets the entry-less cells.
    monkeypatch.setattr(_entry, "selection_of", lambda contract: Selection())
    unmarked = _RecordingMetafunc()
    unmarked.config = metafunc.config
    _conformance_conftest.pytest_generate_tests(unmarked)
    assert unmarked.parametrized == space
