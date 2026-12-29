"""Pins for the scripts' one lab-document reader: what a view is, and the hosts it holds.

The cell is the real ``tech1`` lab file. ``flat_hosts(with_labs=True)`` is the
oracle for lab membership: it reads the declared ``labs`` patterns of the
document without loading a lab, so it does not share a decision with the code
under test.
"""

import argparse
import types

import pytest

from otto.labs.errors import LabRepositoryError
from scripts import _lab_document
from scripts._lab_document import (
    REQUESTED_ONLY,
    add_labs_argument,
    cell_hosts,
    default_labs,
    entry_host_id,
    management_addresses,
    read_cell_document,
    resolve_labs,
)
from tests._fixtures.labdata import flat_hosts, lab_data_path

pytestmark = pytest.mark.interpreter_agnostic

LAB = lab_data_path("tech1")


def _ids(hosts) -> list[str]:
    return [entry_host_id(h) for h in hosts]


def _members(lab: str) -> list[str]:
    return [entry_host_id(h) for h in flat_hosts("tech1", with_labs=True) if lab in h["labs"]]


# --- resolve_labs: the one decision of what a view is ------------------------------


def test_no_view_is_every_declared_lab_but_the_requested_only_ones():
    declared = list(read_cell_document(LAB)["labs"])
    assert resolve_labs(LAB, None) == [lab for lab in declared if lab != "modules"]
    assert default_labs(LAB) == resolve_labs(LAB, None)


def test_a_requested_only_lab_is_in_the_view_that_names_it():
    assert resolve_labs(LAB, ["modules"]) == ["modules"]
    assert resolve_labs(LAB, ["unix", "modules"]) == ["unix", "modules"]


def test_requested_only_is_data_of_the_lab_not_a_name_the_script_knows(monkeypatch):
    """Any lab whose metadata says so is left out of the whole bed, and no other is."""
    table = {
        "a": {"resources": []},
        "b": {"metadata": {REQUESTED_ONLY: True}},
        "c": {"metadata": {"description": "no key"}},
        "d": {"metadata": {REQUESTED_ONLY: False}},
    }
    monkeypatch.setattr(_lab_document, "read_cell_document", lambda path: {"labs": table})
    assert resolve_labs(LAB, None) == ["a", "c", "d"]
    assert resolve_labs(LAB, ["b"]) == ["b"]


def test_requested_only_labs_is_the_one_rule_over_any_document():
    document = {
        "labs": {
            "a": {"resources": []},
            "b": {"metadata": {REQUESTED_ONLY: True}},
            "c": {"metadata": {"description": "no key"}},
            "d": {"metadata": {REQUESTED_ONLY: False}},
            "e": {"metadata": {REQUESTED_ONLY: "yes"}},
        }
    }
    assert _lab_document.requested_only_labs(document) == {"b"}


def test_a_view_is_its_names_in_order_each_once():
    assert resolve_labs(LAB, ["unix"]) == ["unix"]
    assert resolve_labs(LAB, ["chaos", "unix", "chaos"]) == ["chaos", "unix"]


def test_an_unknown_name_is_refused_naming_it_and_the_declared_labs():
    with pytest.raises(LabRepositoryError) as caught:
        resolve_labs(LAB, ["unix", "nope"])
    text = str(caught.value)
    assert "'nope'" in text
    assert "'unix'" not in text, "only the unknown name is named as unknown"
    for declared in read_cell_document(LAB)["labs"]:
        assert declared in text


def test_an_empty_view_is_refused_not_read_as_all_or_none():
    with pytest.raises(LabRepositoryError, match="no lab named"):
        resolve_labs(LAB, [])


# --- cell_hosts and management_addresses -------------------------------------------


def _only_in_requested_labs(host) -> bool:
    """Whether *host*'s element is in no lab but ``modules``, the one requested-only lab."""
    return host["labs"] == ["modules"]


def test_no_view_is_the_whole_document_in_order():
    """The differential: no view is every entry of the document, as the fixtures flatten it,
    but the guests only a requested-only lab holds (the local bed has none)."""
    expected = [h for h in flat_hosts("tech1", with_labs=True) if not _only_in_requested_labs(h)]
    assert len(expected) == len(flat_hosts("tech1")) - 2

    def key(h):
        """Every key of the entry but the credentials, whose passwords each reader wraps itself,
        and the lab membership only the fixtures stamp on."""
        return {k: v for k, v in h.items() if k not in ("creds", "labs")}

    assert [key(h) for h in cell_hosts(LAB)] == [key(h) for h in expected]
    assert cell_hosts(LAB, None) == cell_hosts(LAB)
    assert management_addresses(LAB) == [h["ip"] for h in expected if "ip" in h]


def test_the_module_guests_are_in_the_view_that_names_them_and_in_no_other():
    named = _ids(cell_hosts(LAB, ["modules"]))
    assert named == ["test1", "test2", "ubumod1-qemu", "ubumod2-qemu"]
    guests = [i for i in named if i.startswith("ubumod")]
    for view in (None, ["unix"], ["busybox"], ["embedded"], ["chaos"], ["kmodcov"]):
        assert not set(guests) & set(_ids(cell_hosts(LAB, view))), view
        assert not set(management_addresses(LAB, view)) & {"203.0.113.9", "203.0.113.13"}, view
    assert set(management_addresses(LAB, ["modules"])) >= {"203.0.113.9", "203.0.113.13"}


def test_the_unix_view_holds_exactly_the_unix_vms():
    hosts = cell_hosts(LAB, ["unix"])
    assert _ids(hosts) == ["test1", "test2", "test3"]
    assert _ids(hosts) == _members("unix")
    assert management_addresses(LAB, ["unix"]) == [h["ip"] for h in hosts]


@pytest.mark.parametrize("lab", ["unix", "busybox", "embedded", "chaos", "kmodcov", "modules"])
def test_a_view_holds_what_the_document_declares_for_that_lab_in_document_order(lab):
    assert _ids(cell_hosts(LAB, [lab])) == _members(lab)


def test_a_view_of_two_labs_keeps_document_order_whatever_the_order_named():
    both = _ids(cell_hosts(LAB, ["chaos", "unix"]))
    assert both == _ids(cell_hosts(LAB, ["unix", "chaos"]))
    whole = _ids(cell_hosts(LAB))
    assert both == [i for i in whole if i in set(_members("unix")) | set(_members("chaos"))]


def test_a_bad_view_is_refused_by_the_host_walk_too():
    with pytest.raises(LabRepositoryError, match="'nope'"):
        cell_hosts(LAB, ["nope"])
    with pytest.raises(LabRepositoryError, match="no lab named"):
        management_addresses(LAB, [])


# --- the command line ---------------------------------------------------------------


def _parse(*argv):
    parser = argparse.ArgumentParser()
    add_labs_argument(parser)
    return parser.parse_args(list(argv)).labs


def test_labs_argument_is_a_comma_list_and_absent_is_none():
    assert _parse() is None
    assert _parse("--labs", "unix") == ["unix"]
    assert _parse("--labs", "unix,chaos") == ["unix", "chaos"]
    assert _parse("--labs", "") == [], "empty is the empty view, which resolve_labs refuses"


def test_reach_prints_the_views_addresses_and_refuses_a_bad_view(capsys):
    assert _lab_document.main(["reach", str(LAB)]) == 0
    whole = capsys.readouterr().out.split()
    assert whole == management_addresses(LAB)
    assert _lab_document.main(["reach", str(LAB), "--labs", "unix"]) == 0
    assert capsys.readouterr().out.split() == management_addresses(LAB, ["unix"])
    assert len(management_addresses(LAB, ["unix"])) == 3
    assert _lab_document.main(["reach", str(LAB), "--labs", "nope"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "'nope'" in captured.err


# --- the loader's built-in host and ids declared twice -----------------------------


def _fake_document(monkeypatch, elements, hosts_held):
    """A document of *elements* ``(name, [host dicts])`` whose loaded lab holds *hosts_held*."""
    document = {
        "labs": {"a": {}, "b": {}},
        "elements": [{"name": name, "hosts": hosts} for name, hosts in elements],
    }
    monkeypatch.setattr(_lab_document, "read_cell_document", lambda path: document)
    lab = types.SimpleNamespace(hosts=hosts_held)
    monkeypatch.setattr(_lab_document, "load_cell_labs", lambda path, names: lab)


def test_the_built_in_host_the_loader_injects_is_not_a_declaration(monkeypatch):
    """Lab ``b`` loads with the runner's ``local``; lab ``a``'s entry of that name is not in it."""
    from otto.host.builtin_hosts import make_builtin_local_host

    held = {"h2": types.SimpleNamespace(id="h2"), "local": make_builtin_local_host()}
    _fake_document(
        monkeypatch,
        [("local", [{"ip": "10.0.0.1"}]), ("h2", [{"ip": "10.0.0.2"}])],
        held,
    )
    assert [h["element"] for h in cell_hosts(LAB, ["b"])] == ["h2"]


def test_a_lab_that_declares_its_own_local_host_holds_it(monkeypatch):
    """An ordinary host under the id ``local`` is a declaration the view keeps."""
    held = {"h2": types.SimpleNamespace(id="h2"), "local": types.SimpleNamespace(id="local")}
    _fake_document(
        monkeypatch,
        [("local", [{"ip": "10.0.0.1"}]), ("h2", [{"ip": "10.0.0.2"}])],
        held,
    )
    assert [h["element"] for h in cell_hosts(LAB, ["b"])] == ["local", "h2"]


def test_a_host_id_declared_twice_is_refused_naming_it_when_a_view_is_given(monkeypatch):
    held = {"h2": types.SimpleNamespace(id="h2")}
    _fake_document(
        monkeypatch,
        [("h2", [{"ip": "10.0.0.2"}]), ("h2", [{"ip": "10.0.0.3"}])],
        held,
    )
    with pytest.raises(LabRepositoryError, match="'h2'"):
        cell_hosts(LAB, ["b"])
    assert len(cell_hosts(LAB)) == 2, "with no view the document is read as it is"


def test_a_duplicate_outside_the_view_does_not_refuse_it(monkeypatch):
    held = {"h3": types.SimpleNamespace(id="h3")}
    _fake_document(
        monkeypatch,
        [("h2", [{"ip": "1"}]), ("h2", [{"ip": "2"}]), ("h3", [{"ip": "3"}])],
        held,
    )
    assert [h["element"] for h in cell_hosts(LAB, ["b"])] == ["h3"]
