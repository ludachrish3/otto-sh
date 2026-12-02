"""Fact refs + env assembly. Pure — the source mapping is passed in."""

from __future__ import annotations

import json
import re
from unittest.mock import MagicMock, patch

import pytest

from otto.docker import resolve as resolve_mod
from otto.docker.resolve import (
    SelectedFragment,
    Selection,
    UseCaseResolutionError,
    assemble_env,
    build_facts,
    resolve_fact_refs,
)
from otto.host.element import Element
from otto.host.factory import create_host_from_dict
from otto.host.unix_host import UnixHost
from otto.labs.loader import Lab

from .test_resolve_select import _frag, _project


@pytest.fixture(autouse=True)
def _admit_all_scopes():
    """No `[project]` scope narrows anything.

    build_facts calls the real scope_for_project/host_targeted; without this,
    scope_for_project would reach for otto's config bootstrap, which unit tests
    don't have. Individual tests override this with a nested patch to
    exercise real scoping.
    """
    with patch.object(resolve_mod, "scope_for_project", return_value=None):
        yield


_EDGE = {
    "id": "edge",
    "ip": "10.0.0.20",
    "interfaces": {"eth1": {"ip": "10.1.0.20"}, "eth0.100": {"ip": "10.2.0.20"}},
    "metadata": {
        "vlan": 100,
        "debug": True,
        "ratio": 0.5,
        "suffix": "",
        "dns": ["10.0.0.1", "10.0.0.2"],
        "addr": "x",
        "nothing": None,
        "note": "see ${otto:x",
    },
}
_PARENT = {"id": "docker-host", "ip": "10.0.0.10"}


def _facts(**over):
    base = {
        "use_case": "stack",
        "compose_project": "p",
        "parent": _PARENT,
        "hosts": {"edge": _EDGE, "docker-host": _PARENT},
        "elements": {
            "rack-b4": {"name": "Rack B4", "metadata": {"site": "lab-2"}, "resources": []}
        },
        "files": {"core": "/project/docker/compose.yml"},
        "scratch_dir": "/tmp/scratch",
    }
    base.update(over)
    return base


def _ref(ref: str) -> str:
    return resolve_fact_refs({"X": f"${{otto:{ref}}}"}, _facts())["X"]


@pytest.mark.parametrize(
    ("ref", "want"),
    [
        ("host.edge.ip", "10.0.0.20"),
        ("parent.ip", "10.0.0.10"),
        ("parent.id", "docker-host"),
        ("host.edge.interfaces.eth1.ip", "10.1.0.20"),
        ("host.edge.interfaces.eth0.100.ip", "10.2.0.20"),
        ("host.edge.metadata.vlan", "100"),
        ("host.edge.metadata.debug", "true"),
        ("host.edge.metadata.ratio", "0.5"),
        ("host.edge.metadata.suffix", ""),
        ("host.edge.metadata.dns.1", "10.0.0.2"),
        ("host.edge.metadata.addr", "x"),
        ("element.rack-b4.metadata.site", "lab-2"),
        ("element.rack-b4.name", "Rack B4"),
        ("use_case", "stack"),
        ("compose_project", "p"),
    ],
)
def test_a_reference_reads_the_recorded_field(ref, want):
    assert _ref(ref) == want


def test_references_mix_with_text():
    env = {"MIXED": "http://${otto:parent.ip}:8080/${otto:host.edge.metadata.vlan}"}
    assert resolve_fact_refs(env, _facts()) == {"MIXED": "http://10.0.0.10:8080/100"}


@pytest.mark.parametrize(
    ("ref", "says"),
    [
        ("hosts.edge.ip", "host.<host id>.<path>"),
        ("files.core", "the forms are"),
        ("scratch_dir", "the forms are"),
        ("host", "the forms are"),
        ("element", "the forms are"),
        ("USE_CASE", "the forms are"),
        ("use_case.x", "the forms are"),
        ("host.nosuch.ip", "no host 'nosuch'"),
        ("element.nosuch.name", "no element 'nosuch'"),
        ("host.local.ip", "no host 'local'"),
        ("host.edge.addr", "${otto:host.edge.ip}"),
        ("parent.addr", "${otto:parent.ip}"),
        ("host.edge.creds.0.login", "cannot be referenced"),
        ("host.edge.ssh_options.extra.x", "cannot be referenced"),
        ("parent.snmp.community", "cannot be referenced"),
        ("host.edge.ssh_options.passphrase", "credentials and secrets cannot be referenced"),
        ("host.edge.metadata.password", "credentials and secrets cannot be referenced"),
        ("host.edge.metadata.a.passphrase.b", "credentials and secrets cannot be referenced"),
        ("element.rack-b4.metadata.password", "credentials and secrets cannot be referenced"),
        ("host.edge.os_name", "only fields the lab entry sets"),
        ("host.edge.metadata.nope", "vlan"),
        ("host.edge.metadata.dns.9", "length 2"),
        ("host.edge.metadata.dns.01", "length 2"),
        ("host.edge.metadata.dns.-1", "length 2"),
        ("host.edge.metadata.nothing", "null"),
        ("host.edge.metadata.vlan.x", "beneath a single value"),
        ("host.edge", "single value"),
        ("parent", "single value"),
        ("host.edge.metadata.dns", "length 2"),
        ("host.edge.interfaces", "eth0.100, eth1"),
    ],
)
def test_a_reference_that_cannot_resolve_is_refused(ref, says):
    with pytest.raises(UseCaseResolutionError) as e:
        resolve_fact_refs({"MY_KEY": f"${{otto:{ref}}}"}, _facts())
    msg = str(e.value)
    assert "'MY_KEY'" in msg
    assert f"${{otto:{ref}}}" in msg
    assert says in msg


def test_the_unknown_id_refusal_lists_the_ids():
    with pytest.raises(UseCaseResolutionError, match=r"host ids: docker-host, edge"):
        _ref("host.nosuch.ip")


def test_refusals_follow_the_fixed_order():
    """An unknown id outranks a denied path, which outranks a path that cannot be followed."""
    with pytest.raises(UseCaseResolutionError, match="no host 'ghost'"):
        _ref("host.ghost.addr")
    with pytest.raises(UseCaseResolutionError, match="cannot be referenced"):
        _ref("host.edge.creds")  # denied, though not in the record at all
    with pytest.raises(UseCaseResolutionError, match="element 'rack-b4' has no 'creds'"):
        _ref("element.rack-b4.creds")  # an element has no denied path: row 7
    with pytest.raises(UseCaseResolutionError, match="malformed otto fact ref"):
        _ref("role..x")  # malformed outranks the role refusal


def test_a_table_or_list_end_names_the_host_or_element():
    with pytest.raises(UseCaseResolutionError, match="host 'edge': a reference must name"):
        _ref("host.edge.metadata")
    with pytest.raises(UseCaseResolutionError, match="element 'rack-b4': a reference must name"):
        _ref("element.rack-b4.resources")


def test_a_null_value_names_the_whole_matched_key():
    record = {"id": "e", "interfaces": {"eth0.100": None}}
    with pytest.raises(UseCaseResolutionError, match=r"the value at 'eth0\.100' is null"):
        resolve_fact_refs({"X": "${otto:host.e.interfaces.eth0.100}"}, _facts(hosts={"e": record}))


def test_a_non_finite_float_is_refused():
    facts = _facts(hosts={"edge": {"id": "edge", "metadata": {"x": float("nan")}}})
    with pytest.raises(UseCaseResolutionError, match="not a finite number"):
        resolve_fact_refs({"X": "${otto:host.edge.metadata.x}"}, facts)


def test_non_otto_refs_pass_through_untouched():
    out = resolve_fact_refs({"V": "${PRODUCT_VAR:-x}", "W": "$plain"}, _facts())
    assert out == {"V": "${PRODUCT_VAR:-x}", "W": "$plain"}


@pytest.mark.parametrize("ref", ["role.edge.addr", "role.edge.host_id", "role.edge", "role.x.y.z"])
def test_role_refs_keep_their_refusal(ref):
    """A role ref of any shape names its replacement; none falls to another refusal."""
    with pytest.raises(UseCaseResolutionError) as e:
        resolve_fact_refs({"X": f"${{otto:{ref}}}"}, _facts())
    msg = str(e.value)
    assert f"${{otto:{ref}}}" in msg
    assert "role facts are gone; use ${otto:parent.<fact>}" in msg
    assert "a use-case deploys on one parent" in msg
    assert "the forms are" not in msg


@pytest.mark.parametrize(
    "value",
    [
        "${otto:",
        "${otto:}",
        "${otto:parent.ip",
        "${otto:host.edge..ip}",
        "${otto:host.edge.ip.}",
        "${otto:.ip}",
        "ok ${otto:parent.ip} then ${otto:",
    ],
)
def test_malformed_references_are_refused_on_the_value_as_written(value):
    with pytest.raises(UseCaseResolutionError, match="malformed otto fact ref"):
        resolve_fact_refs({"X": value}, _facts())


def test_a_substituted_value_containing_the_marker_is_passed_through():
    assert _ref("host.edge.metadata.note") == "see ${otto:x"


def test_longest_key_wins_and_is_not_retried():
    record = {"id": "e", "metadata": {"a.b": {"c": "long"}, "a": {"b": {"c": "short", "d": "x"}}}}
    facts = _facts(hosts={"e": record})
    assert resolve_fact_refs({"X": "${otto:host.e.metadata.a.b.c}"}, facts) == {"X": "long"}
    with pytest.raises(UseCaseResolutionError, match="has no 'd'"):
        resolve_fact_refs({"X": "${otto:host.e.metadata.a.b.d}"}, facts)


def test_unknown_id_lists_at_most_twenty_ids():
    hosts = {f"h{i:02d}": {"id": f"h{i:02d}"} for i in range(25)}
    with pytest.raises(UseCaseResolutionError) as e:
        resolve_fact_refs({"X": "${otto:host.nope.ip}"}, _facts(hosts=hosts))
    msg = str(e.value)
    assert "h19" in msg
    assert "h20" not in msg
    assert "and 5 more" in msg


def test_assemble_env_merges_fragments_then_pass_env():
    frags = [
        SelectedFragment(_project("a"), _frag(env={"A": "1", "SHARED": "from-a"})),
        SelectedFragment(
            _project("b"), _frag(env={"SHARED": "from-b"}, pass_env=("EDGE_TAG", "MISSING"))
        ),
    ]
    got = assemble_env(frags, _facts(), pass_env_source={"EDGE_TAG": "v9"})
    assert got.env == {"A": "1", "SHARED": "from-b", "EDGE_TAG": "v9"}
    assert got.missing_pass_env == ["MISSING"]


def test_assemble_env_pass_env_overrides_fragment_env_on_same_name():
    """Channel 1b (pass_env) wins over channel 1a (fragment env) — order matters."""
    frags = [
        SelectedFragment(
            _project("a"), _frag(env={"EDGE_TAG": "fragment-default"}, pass_env=("EDGE_TAG",))
        ),
    ]
    got = assemble_env(frags, _facts(), pass_env_source={"EDGE_TAG": "from-shell"})
    assert got.env == {"EDGE_TAG": "from-shell"}


def test_assemble_env_dedupes_missing_pass_env():
    frags = [
        SelectedFragment(_project("a"), _frag(pass_env=("MISSING",))),
        SelectedFragment(_project("b"), _frag(pass_env=("MISSING",))),
    ]
    got = assemble_env(frags, _facts(), pass_env_source={})
    assert got.missing_pass_env == ["MISSING"]


# -- build_facts, over hosts the factory built ---------------------------------


def _host(name, ip, *, os_type="unix", element=None, **entry):
    return create_host_from_dict(
        {"ip": ip, "os_type": os_type, **entry}, element=element or Element(name=name)
    )


def _lab(*hosts):
    lab = MagicMock(spec=Lab)
    lab.hosts = {h.id: h for h in hosts}
    return lab


def _build(lab, *, parent_id, projects=("a",)):
    sel = Selection(
        use_case="integration",
        fragments=[SelectedFragment(_project(p), _frag()) for p in projects],
    )
    return build_facts(
        sel,
        lab,
        compose_project="otto-integration-u",
        parent_id=parent_id,
        files={"core": "/x/compose.yml"},
        scratch_dir="/tmp/s",
    )


def test_build_facts_shape():
    parent = _host("test3", "10.10.200.13")
    other = _host("test1", "10.10.200.11", metadata={"vlan": 7})
    facts = _build(_lab(parent, other), parent_id="test3")
    assert facts["parent"] == {"id": "test3", "ip": "10.10.200.13", "os_type": "unix"}
    assert facts["hosts"]["test1"] == {
        "id": "test1",
        "ip": "10.10.200.11",
        "os_type": "unix",
        "metadata": {"vlan": 7},
    }
    assert facts["files"] == {"core": "/x/compose.yml"}
    assert "roles" not in facts, "a use-case is one parent: facts carry no role table"


def test_parent_equals_its_hosts_entry():
    facts = _build(_lab(_host("test3", "10.10.200.13")), parent_id="test3")
    assert facts["parent"] == facts["hosts"]["test3"]


def test_facts_hold_every_lab_host_in_scope_whatever_its_family():
    """A host that cannot run a container, and an embedded host, are in the namespace."""
    edge = _host("test3", "10.10.200.13")
    dut = _host("dut1", "10.10.200.19", docker_capable=False)
    mcu = _host("mcu", "10.10.200.30", os_type="zephyr")
    facts = _build(_lab(edge, dut, mcu), parent_id="test3")
    assert set(facts["hosts"]) == {"test3", "dut1", "mcu"}
    assert resolve_fact_refs({"X": "${otto:host.mcu.ip}"}, facts) == {"X": "10.10.200.30"}


def test_local_and_container_hosts_are_not_in_the_facts():
    from otto.host.docker_host import DockerContainerHost
    from otto.host.local_host import LocalHost

    parent = _host("test3", "10.10.200.13")
    container = DockerContainerHost(
        parent=parent, container_id="cid", project="r1", service="api", compose_project="otto-r1"
    )
    lab = MagicMock(spec=Lab)
    lab.hosts = {"test3": parent, "local": LocalHost(), container.id: container}
    facts = _build(lab, parent_id="test3")
    assert set(facts["hosts"]) == {"test3"}


def test_build_facts_hosts_scoped_to_union_of_participating_projects():
    """facts["hosts"] is the UNION of every participating project's scoped universe."""
    t1 = _host("test1", "10.10.200.11")
    t3 = _host("test3", "10.10.200.13")
    t9 = _host("test9", "10.10.200.19")
    with (
        patch.object(resolve_mod, "scope_for_project", side_effect=lambda name: name),
        patch.object(
            resolve_mod,
            "host_targeted",
            side_effect=lambda scope, host: (scope, host.id) in {("a", "test3"), ("b", "test1")},
        ),
    ):
        facts = _build(_lab(t1, t3, t9), parent_id="test3", projects=("a", "b"))
    assert set(facts["hosts"]) == {"test1", "test3"}


def test_the_parent_is_in_the_facts_even_out_of_scope():
    t1 = _host("test1", "10.10.200.11")
    t3 = _host("test3", "10.10.200.13")
    with patch.object(resolve_mod, "host_targeted", return_value=False):
        facts = _build(_lab(t1, t3), parent_id="test3")
    assert set(facts["hosts"]) == {"test3"}
    assert set(facts["elements"]) == {"test3"}


def test_elements_of_those_hosts_are_in_the_facts():
    rack = Element(name="Rack B4", id=0, metadata={"site": "lab-2"})
    a = _host("x", "10.0.0.1", element=rack, board="a")
    b = _host("x", "10.0.0.2", element=rack, board="b")
    parent = _host("test3", "10.10.200.13")
    facts = _build(_lab(a, b, parent), parent_id="test3")
    assert facts["elements"]["rack-b4"] == {
        "name": "Rack B4",
        "id": 0,
        "metadata": {"site": "lab-2"},
        "resources": [],
    }
    assert set(facts["elements"]) == {"rack-b4", "test3"}


def test_facts_are_json_able():
    edge = _host("test3", "10.10.200.13", default_dest_dir="/opt", resources=["r"])
    facts = _build(_lab(edge), parent_id="test3")
    assert json.loads(json.dumps(facts)) == facts


def test_a_host_with_no_address_does_not_stop_the_facts():
    nameless = UnixHost(ip="", element=Element(name="test9"))
    parent = _host("test3", "10.10.200.13")
    facts = _build(_lab(nameless, parent), parent_id="test3")
    assert facts["hosts"]["test9"] == {"id": "test9"}
    with pytest.raises(UseCaseResolutionError, match="only fields the lab entry sets"):
        resolve_fact_refs({"X": "${otto:host.test9.ip}"}, facts)


def test_a_parent_not_in_the_lab_is_still_refused():
    with pytest.raises(UseCaseResolutionError, match="is not in the active lab") as e:
        _build(_lab(_host("test3", "10.10.200.13")), parent_id="ghost")
    assert "'ghost'" in str(e.value)


def test_docker_facts_hosts_follow_the_real_scope():
    """Judged by the real predicate over a real declaration; a container is never in."""
    from otto.config.scope import ProjectScopeConfig
    from otto.host.docker_host import DockerContainerHost

    pinned = ProjectScopeConfig(
        lab_patterns=[re.compile("alpha")],
        host_patterns=[re.compile("a-dut"), re.compile(r"a-jump\..*")],
    )
    dut = _host("a-dut", "10.10.200.11")
    jump = _host("a-jump", "10.10.200.12")
    hosts = {"a-dut": dut, "a-jump": jump}
    for parent in (dut, jump):
        child = DockerContainerHost(
            parent=parent, container_id="c", project="r1", service="api", compose_project="o"
        )
        hosts[child.id] = child
    for host in hosts.values():
        host.source_lab = "alpha"
    lab = MagicMock(spec=Lab)
    lab.hosts = hosts
    with patch.object(resolve_mod, "scope_for_project", return_value=pinned):
        facts = _build(lab, parent_id="a-dut")
    assert set(facts["hosts"]) == {"a-dut"}


def test_keys_that_only_resemble_a_secret_key_resolve():
    record = {"id": "e", "metadata": {"password_policy": "strict", "Password": "shown"}}
    facts = _facts(hosts={"e": record})
    env = {"A": "${otto:host.e.metadata.password_policy}", "B": "${otto:host.e.metadata.Password}"}
    assert resolve_fact_refs(env, facts) == {"A": "strict", "B": "shown"}


def test_a_secret_key_inside_a_list_of_tables_is_refused_and_its_sibling_resolves():
    record = {"id": "e", "metadata": {"servers": [{"host": "a"}]}}
    facts = _facts(hosts={"e": record})
    assert resolve_fact_refs({"A": "${otto:host.e.metadata.servers.0.host}"}, facts) == {"A": "a"}
    with pytest.raises(
        UseCaseResolutionError, match="credentials and secrets cannot be referenced"
    ):
        resolve_fact_refs({"A": "${otto:host.e.metadata.servers.0.password}"}, facts)
