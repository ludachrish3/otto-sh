"""A host's lab record: the plain-data fields its lab entry set, secrets removed."""

import json

import pydantic
import pytest
from pydantic import Secret, SecretBytes, SecretStr

from otto.host.element import Element
from otto.host.factory import create_host_from_dict, host_context
from otto.host.lab_record import (
    DENIED_PATHS,
    build_record,
    denied,
    element_record,
    host_record,
)
from otto.host.os_profile import OsProfile, ProfileContext, ProfileFields, copy_host
from otto.host.unix_host import UnixHost
from otto.registry import FrozenMap

ELEMENT = Element(name="edge")


def _via_factory(entry, **kw):
    return create_host_from_dict(entry, element=ELEMENT, **kw)


def _via_context(entry, **kw):
    hc = host_context(entry, element=ELEMENT, **kw)
    return hc.spec.to_host(ready=hc.spec.validate_in(hc.context))


@pytest.fixture(params=[_via_factory, _via_context], ids=["factory", "host_context"])
def build(request):
    """Build a host from an entry through each host-building route."""
    return request.param


def _profiles(**defaults):
    profile = OsProfile("p", "unix", ProfileFields(defaults=FrozenMap.freeze_json(value=defaults)))
    return ProfileContext(
        profiles=FrozenMap(mapping={"p": profile}), owners=FrozenMap(mapping={"p": "proj"})
    )


def test_only_the_keys_the_entry_wrote_are_recorded(build):
    host = build({"ip": "10.0.0.5", "metadata": {"vlan": 100}})
    # os_type was injected by the factory, never written: not recorded
    assert host_record(host) == {"id": host.id, "ip": "10.0.0.5", "metadata": {"vlan": 100}}


def test_a_written_os_type_is_recorded(build):
    host = build({"ip": "10.0.0.5", "os_type": "unix"})
    assert host_record(host)["os_type"] == "unix"


def test_interface_shorthand_is_normalised(build):
    host = build({"ip": "10.0.0.5", "interfaces": {"eth1": "10.0.0.6"}})
    assert host_record(host)["interfaces"] == {"eth1": {"ip": "10.0.0.6"}}


def test_a_dotted_interface_name_is_one_key(build):
    host = build({"ip": "10.0.0.5", "interfaces": {"eth0.100": {"ip": "10.1.0.1"}}})
    assert host_record(host)["interfaces"] == {"eth0.100": {"ip": "10.1.0.1"}}


def test_an_options_table_keeps_only_written_keys(build):
    host = build({"ip": "10.0.0.5", "ssh_options": {"port": 2222}})
    assert host_record(host)["ssh_options"] == {"port": 2222}


def test_a_preference_does_not_replace_the_entrys_value(build):
    prefs = {".*": {"ssh_options": {"port": 22, "known_hosts": "/k"}}}
    host = build({"ip": "10.0.0.5", "ssh_options": {"port": 2222}}, preferences=prefs)
    assert host_record(host)["ssh_options"] == {"port": 2222}
    bare = build({"ip": "10.0.0.5"}, preferences=prefs)
    assert "ssh_options" not in host_record(bare)


def test_a_profile_default_is_not_recorded_but_a_profile_ip_is(build):
    host = build({"os_type": "p"}, profiles=_profiles(ip="10.9.9.9", board="x"))
    record = host_record(host)
    assert record["ip"] == "10.9.9.9"
    assert "board" not in record
    assert host.board == "x"


def test_an_empty_address_is_not_recorded():
    host = UnixHost(ip="", element=ELEMENT)
    assert host_record(host) == {"id": host.id}


@pytest.fixture
def _session_setup():
    from otto.host.session_setup import SESSION_SETUPS, register_session_setup

    async def _hook(session, ctx) -> None:
        return None

    register_session_setup("t-record-hook", _hook, overwrite=True)
    yield
    SESSION_SETUPS.unregister(name="t-record-hook")


@pytest.mark.usefixtures("_session_setup")
def test_secrets_are_removed_not_masked(build):
    host = build(
        {
            "ip": "10.0.0.5",
            "creds": [{"login": "root", "password": "pw"}],
            "ssh_options": {"port": 2222, "passphrase": "pp", "extra": {"k": "v"}},
            "sftp_options": {"env": {"TOKEN": "t"}},
            "ftp_options": {"ssl": True, "port": 21},
            "snmp": {"community": "c0mm", "port": 161},
            "power_control": {"type": "command", "on_cmd": "on", "off_cmd": "off"},
            "session_setup": "t-record-hook",
            "metadata": {"password": SecretStr("hidden"), "vlan": 7},
        }
    )
    record = host_record(host)
    assert "creds" not in record
    assert record["ssh_options"] == {"port": 2222}
    assert "sftp_options" not in record  # its one written key was denied: the table goes too
    assert record["ftp_options"] == {"port": 21}
    assert record["snmp"] == {"port": 161}
    assert "power_control" not in record
    assert "session_setup" not in record
    assert record["metadata"] == {"vlan": 7}
    dumped = json.dumps(record)
    assert "**********" not in dumped
    for secret in ("pw", "pp", "c0mm", "hidden", "TOKEN"):
        assert f'"{secret}"' not in dumped


def test_everything_else_in_metadata_survives(build):
    metadata = {"t": {"a": [1, {"b": "c"}]}, "e": "", "z": 0, "f": False, "n": None, "x": 1.5}
    host = build({"ip": "10.0.0.5", "metadata": metadata})
    assert host_record(host)["metadata"] == metadata


def test_values_are_plain_data(build):
    host = build(
        {
            "ip": "10.0.0.5",
            "default_dest_dir": "/opt/x",
            "resources": ["b", "a"],
            "log": "normal",
            "slot": "03",
            "telnet_options": {"login_prompt": "login: "},
        }
    )
    record = host_record(host)
    assert json.loads(json.dumps(record)) == record
    assert record["default_dest_dir"] == "/opt/x"
    assert record["resources"] == ["a", "b"]
    assert record["slot"] == 3
    assert record["log"] == "normal"
    assert record["telnet_options"] == {"login_prompt": "login: "}


def test_a_python_built_host_records_id_and_ip():
    host = UnixHost(ip="10.0.0.7", element=ELEMENT)
    assert host.lab_entry is None
    assert host_record(host) == {"id": host.id, "ip": "10.0.0.7"}


def test_local_and_container_hosts_have_no_record():
    from otto.host.docker_host import DockerContainerHost
    from otto.host.local_host import LocalHost

    assert host_record(LocalHost()) is None
    parent = UnixHost(ip="10.0.0.7", element=ELEMENT)
    container = DockerContainerHost(
        parent=parent, container_id="cid", project="r1", service="api", compose_project="otto-r1"
    )
    assert host_record(container) is None


def test_element_record_always_has_name_metadata_resources():
    assert element_record(Element(name="rack b4")) == {
        "name": "rack b4",
        "metadata": {},
        "resources": [],
    }
    record = element_record(
        Element(name="r", id=0, metadata={"site": "x"}, resources=frozenset({"z", "a"}))
    )
    assert record == {"name": "r", "id": 0, "metadata": {"site": "x"}, "resources": ["a", "z"]}


def test_a_list_directly_holding_a_secret_is_removed_whole():
    element = Element(name="r", metadata={"keys": ["a", SecretStr("s"), "b"], "keep": ["a"]})
    assert element_record(element)["metadata"] == {"keep": ["a"]}


def test_secret_bytes_and_secret_values_are_removed_too():
    element = Element(name="r", metadata={"b": SecretBytes(b"x"), "s": Secret[str]("y"), "ok": "z"})
    assert element_record(element)["metadata"] == {"ok": "z"}


def test_a_toolchain_tool_keeps_only_its_written_keys(build):
    tool = {"name": "t", "source": "/s", "dest": "/d"}
    host = build({"ip": "10.0.0.5", "toolchain": {"tools": [tool]}})
    assert host_record(host)["toolchain"] == {"tools": [tool]}


def test_an_ssh_forward_entry_keeps_only_its_written_keys(build):
    forward = {"listen_host": "127.0.0.1", "listen_port": 8080, "dest_host": "h", "dest_port": 80}
    host = build({"ip": "10.0.0.5", "ssh_options": {"local_forwards": [forward]}})
    assert host_record(host)["ssh_options"] == {"local_forwards": [forward]}


def test_a_value_that_is_not_plain_data_is_left_out():
    element = Element(name="r", metadata={"obj": object(), "ok": 1})
    assert element_record(element)["metadata"] == {"ok": 1}
    host = create_host_from_dict(
        {"ip": "10.0.0.5", "metadata": {"obj": object(), "ok": 1}}, element=ELEMENT
    )
    assert host_record(host)["metadata"] == {"ok": 1}


def test_comment_keys_and_the_inventory_reference_are_not_recorded(build):
    host = build({"ip": "10.0.0.5", "_comment": "hi", "inventory": None, "metadata": {}})
    record = host_record(host)
    assert "_comment" not in record
    assert "inventory" not in record


def test_an_inventory_supplied_field_is_recorded():
    from otto.inventory import resolve_host_entry
    from tests.unit.inventory.test_resolve import FakeInventory  # the suite's existing double

    inv = FakeInventory({"k": {"ip": "10.0.0.9", "board": "b1"}}, supplies={"ip", "board"})
    resolved = resolve_host_entry({"inventory": "k"}, inventory=inv, element=ELEMENT)
    host = create_host_from_dict(resolved.host_data, element=ELEMENT)
    record = host_record(host)
    assert record["ip"] == "10.0.0.9"
    assert record["board"] == "b1"
    assert "inventory" not in record


def test_a_copied_host_keeps_its_record(build):
    host = build({"ip": "10.0.0.5", "metadata": {"vlan": 1}})
    copied = copy_host(host)
    assert host_record(copied) == host_record(host)


def test_host_record_is_a_fresh_copy(build):
    host = build({"ip": "10.0.0.5", "metadata": {"t": {"a": 1}}})
    host_record(host)["metadata"]["t"]["a"] = 2
    assert host_record(host)["metadata"] == {"t": {"a": 1}}


def test_denied_matches_each_path_and_everything_beneath_it():
    assert len(DENIED_PATHS) == len(set(DENIED_PATHS))
    assert denied(("creds",))
    assert denied(("creds", "0", "password"))
    assert denied(("telnet_options", "extra", "x"))
    assert denied(("console_options", "extra"))
    assert not denied(("ssh_options", "port"))
    assert not denied(("snmp",))
    assert not denied(("metadata", "creds"))


def test_build_record_adds_the_id():
    hc = host_context({"ip": "10.0.0.5"}, element=ELEMENT)
    assert build_record({"ip": "10.0.0.5"}, hc.spec, host_id="x") == {"ip": "10.0.0.5", "id": "x"}


def test_a_table_whose_only_key_is_a_secret_is_left_out(build):
    host = build({"ip": "10.0.0.5", "ssh_options": {"passphrase": "pp"}, "metadata": {"e": {}}})
    record = host_record(host)
    assert "ssh_options" not in record
    assert record["metadata"] == {"e": {}}


def test_the_raw_entry_never_shows(build):
    host = build({"ip": "10.0.0.5", "creds": [{"login": "root", "password": "s3cret-pw"}]})
    assert host.lab_entry is not None
    assert "s3cret-pw" not in repr(host)
    assert "s3cret-pw" not in repr(host.lab_entry)
    assert "lab_entry" not in repr(host)


def test_the_lab_entry_takes_no_part_in_equality():
    import dataclasses

    from otto.host.remote_host import RemoteHost

    (lab_entry,) = [f for f in dataclasses.fields(RemoteHost) if f.name == "lab_entry"]
    assert lab_entry.compare is False
    assert lab_entry.repr is False


def test_bytes_tuples_and_sets_become_plain_data(build):
    host = build(
        {
            "ip": "10.0.0.5",
            "telnet_options": {"login_prompt": "user: "},
            "ftp_options": {"passive_commands": ["pasv"]},
            "snmp": {"oids": ["1.3.6"]},
            "resources": ["z", "a"],
            "toolchain": {"sysroot": "/sys"},
        }
    )
    assert isinstance(host.telnet_options.login_prompt, bytes)
    record = host_record(host)
    assert record["telnet_options"] == {"login_prompt": "user: "}
    assert record["ftp_options"] == {"passive_commands": ["pasv"]}
    assert record["snmp"] == {"oids": ["1.3.6"]}
    assert record["resources"] == ["a", "z"]
    assert record["toolchain"] == {"sysroot": "/sys"}


def test_a_class_capability_list_the_entry_did_not_write_is_not_recorded(build):
    host = build({"ip": "10.0.0.5"})
    assert host.valid_terms
    record = host_record(host)
    assert "valid_terms" not in record
    assert "term" not in record


def test_a_changed_caller_dict_does_not_change_the_record(build):
    entry = {"ip": "10.0.0.5", "metadata": {"t": {"a": 1}}}
    host = build(entry)
    assert host.lab_entry.entry is not entry  # the readiness copy, not the caller's dict
    entry["metadata"]["t"]["a"] = 2
    entry["metadata"]["new"] = 3
    assert host_record(host)["metadata"] == {"t": {"a": 1}}


def test_every_supplier_names_a_context_attribute():
    import dataclasses
    from typing import get_args

    from otto.host.construction import HostContext, Supplier

    names = {f.name for f in dataclasses.fields(HostContext)}
    assert set(get_args(Supplier)) <= names


class _Item(pydantic.BaseModel):
    token: SecretStr | None = None
    name: str | None = None


class _Stub(pydantic.BaseModel):
    table: dict[str, int] = {}
    items: list[int] = []
    objects: list[_Item] = []

    @pydantic.field_validator("table")
    @classmethod
    def _add_key(cls, v):
        return {**v, "added": 9}

    @pydantic.field_validator("items")
    @classmethod
    def _add_item(cls, v):
        return [*v, 9]


def test_keys_and_items_a_validator_added_are_not_recorded():
    entry = {"table": {"a": 1}, "items": [1]}
    record = build_record(entry, _Stub.model_validate(entry), host_id="x")
    assert record == {"table": {"a": 1}, "items": [1], "id": "x"}


def test_an_emptied_schema_item_keeps_its_place():
    entry = {"objects": [{"token": "t"}, {"name": "n"}]}
    record = build_record(entry, _Stub.model_validate(entry), host_id="x")
    assert record["objects"] == [{}, {"name": "n"}]


@pytest.mark.parametrize(
    "metadata",
    [
        {"password": "plain", "ok": 1},
        {"password": 1234, "ok": 1},
        {"passphrase": ["a"], "ok": 1},
    ],
    ids=["plain-string", "integer", "list"],
)
def test_a_value_under_a_secret_key_is_removed_whatever_its_type(build, metadata):
    host = build({"ip": "10.0.0.5", "metadata": metadata})
    assert host_record(host)["metadata"] == {"ok": 1}


def test_a_nested_secret_key_is_removed(build):
    host = build({"ip": "10.0.0.5", "metadata": {"a": {"passphrase": "p", "b": 2}}})
    assert host_record(host)["metadata"] == {"a": {"b": 2}}


def test_an_element_secret_key_is_removed_whatever_its_type():
    element = Element(name="r", metadata={"password": 1234, "a": {"passphrase": "p"}})
    assert element_record(element)["metadata"] == {"a": {}}


def test_a_real_lab_files_passwords_reach_neither_the_record_nor_the_facts():
    """The docs example's lab.json, its entries handed to the factory as parsed, unwrapped."""
    from unittest.mock import MagicMock, patch

    from otto.docker import resolve as resolve_mod
    from otto.docker.resolve import SelectedFragment, Selection, build_facts
    from otto.labs.loader import Lab
    from tests._fixtures.paths import CHECKOUT_ROOT
    from tests.unit.docker.test_resolve_select import _frag, _project

    path = CHECKOUT_ROOT / "docs" / "examples" / "docker-deliverable" / "lab_data" / "lab.json"
    data = json.loads(path.read_text())
    hosts = {}
    for element_data in data["elements"]:
        element = Element(name=element_data["name"])
        for entry in element_data["hosts"]:
            host = create_host_from_dict(entry, element=element)
            hosts[host.id] = host
    assert "changeme" in path.read_text()
    for host in hosts.values():
        assert "changeme" not in json.dumps(host_record(host))
    lab = MagicMock(spec=Lab)
    lab.hosts = hosts
    selection = Selection(
        use_case="deliverable", fragments=[SelectedFragment(_project("a"), _frag())]
    )
    with patch.object(resolve_mod, "scope_for_project", return_value=None):
        facts = build_facts(
            selection,
            lab,
            compose_project="p",
            parent_id="docker-host",
            files={},
            scratch_dir="/s",
        )
    assert set(facts["hosts"]) == {"docker-host", "edge"}
    assert "changeme" not in json.dumps(facts)


def test_a_secret_key_inside_a_list_of_tables_is_removed_and_its_siblings_kept(build):
    servers = [{"host": "a", "password": "p"}, {"host": "b"}]
    host = build({"ip": "10.0.0.5", "metadata": {"servers": servers}})
    assert host_record(host)["metadata"] == {"servers": [{"host": "a"}, {"host": "b"}]}


def test_a_null_under_a_secret_key_is_removed(build):
    host = build({"ip": "10.0.0.5", "metadata": {"password": None, "ok": 1}})
    assert host_record(host)["metadata"] == {"ok": 1}


def test_keys_that_only_resemble_a_secret_key_stay(build):
    metadata = {"password_policy": "strict", "Password": "shown"}
    host = build({"ip": "10.0.0.5", "metadata": metadata})
    assert host_record(host)["metadata"] == metadata
