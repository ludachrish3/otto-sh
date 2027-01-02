"""What a copy of a host keeps (:func:`otto.host.os_profile.copy_host`), and what it starts afresh.

``--term``, ``--transfer`` and ``get_host(..., term=...)`` act on a copy. A copy
takes every constructor field along; a field the constructor does not take is
taken along only when it says so, and :data:`RULED` holds the decision for
each one otto's host classes declare.
"""

import dataclasses
import inspect
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from otto import bootstrap
from otto.cli.main import app
from otto.host import (
    DockerContainerHost,
    Element,
    EmbeddedHost,
    LocalHost,
    RuntimeOnly,
    UnixHost,
    create_host_from_dict,
)
from otto.host.embedded_host import ZephyrHost
from otto.host.inventory_ref import InventoryRef
from otto.host.os_profile import ProfileFields, copy_host
from tests._fixtures.host_classes import host_classes_in_the_tree
from tests._fixtures.project_scaffold import make_project
from tests._fixtures.settings_toml import json_source
from tests.unit.templating._lab_project import write

KEPT = "kept"
COMPUTED = "computed"
FRESH = "fresh"

RULED: dict[str, tuple[str, str]] = {
    "source_lab": (KEPT, "the lab the host came from"),
    "_profile_fields": (KEPT, "the OS profile the host was built from"),
    "id": (COMPUTED, "from the element, board and slot, which the copy has"),
    "name": (COMPUTED, "fixed for the local host; from parent and service for a container"),
    "is_virtual": (COMPUTED, "always true for a container"),
    "_connections": (FRESH, "the copy dials by its own term and options"),
    "_session_mgr": (FRESH, "sessions belong to the host that opened them"),
    "_identity_mgrs": (FRESH, "sessions belong to the host that opened them"),
    "_file_transfer": (FRESH, "built for the copy's own transfer"),
    "_user_transfers": (FRESH, "built over the connections of one host"),
    "_owner_loop": (FRESH, "the loop of one host's connection"),
    "_served_loop": (FRESH, "the loop of one host's connection"),
    "_line_lock": (FRESH, "the turn of one host's default session"),
    "_generation": (FRESH, "counts one host's rebuilds"),
    "_switched_user": (FRESH, "switch_user() lasts until that host closes"),
    "_scope_key": (FRESH, "tells one host object from another"),
    "_ensure_lock": (FRESH, "guards one host's own container lookup"),
    "cached_login_home": (FRESH, "the home of a login the copy may not use"),
    "_own_elevated_via": (FRESH, "measured with a login and term the copy may not use"),
    "_own_root_login_works": (FRESH, "measured with a login and term the copy may not use"),
    "_userland_cache": (FRESH, "its probes run on the host it was built for"),
}
"""Each field of otto's host classes the constructor does not take, with the ruling and why."""


def _own_fields(cls: type) -> set[str]:
    return {f.name for f in dataclasses.fields(cls) if not f.init}


def _unix() -> UnixHost:
    return UnixHost(ip="192.0.2.1", element=Element(name="dut"), creds=[])


def _zephyr() -> ZephyrHost:
    return ZephyrHost(ip="192.0.2.1", element=Element(name="dut"))


def _container() -> DockerContainerHost:
    return DockerContainerHost(
        parent=_unix(), container_id="abc", project="p", service="api", compose_project="c"
    )


BUILDERS = {
    UnixHost: _unix,
    ZephyrHost: _zephyr,
    EmbeddedHost: lambda: EmbeddedHost(
        ip="192.0.2.1", element=Element(name="dut"), command_frame=_zephyr().command_frame
    ),
    LocalHost: LocalHost,
    DockerContainerHost: _container,
}
"""One of each host class otto builds hosts of."""


def test_every_field_the_constructor_does_not_take_is_ruled():
    """A new ``init=False`` field needs a ruling in :data:`RULED`, a new host class a builder."""
    classes = host_classes_in_the_tree()
    assert {cls for cls in classes if not inspect.isabstract(cls)} == BUILDERS.keys()
    assert set().union(*map(_own_fields, classes)) == RULED.keys()


@pytest.mark.parametrize("cls", BUILDERS, ids=lambda cls: cls.__name__)
def test_a_copy_treats_each_field_as_ruled(cls):
    host: Any = BUILDERS[cls]()
    marks: dict[str, object] = {name: object() for name in _own_fields(cls)}
    computed = {n: getattr(host, n) for n in marks if RULED[n][0] is COMPUTED}
    if "_profile_fields" in marks:
        marks["_profile_fields"] = ProfileFields(login_prompt="board login:")
    for name, mark in marks.items():
        object.__setattr__(host, name, mark)
    copy = copy_host(host)
    kept = {name for name, mark in marks.items() if getattr(copy, name) is mark}
    assert kept == {name for name in marks if RULED[name][0] is KEPT}
    assert {name: getattr(copy, name) for name in computed} == computed


def test_a_copy_of_a_copy_still_knows_its_lab_and_its_record():
    entry = {"ip": "192.0.2.1", "creds": [{"login": "u", "password": "p"}]}
    host = create_host_from_dict(
        entry,
        element=Element(name="dut"),
        lab_name="bench",
        inventory_ref=InventoryRef(name="physical", key="edge-17"),
    )
    copy = copy_host(copy_host(host, term="telnet"), transfer="sftp")
    assert (copy.source_lab, copy.inventory_ref) == ("bench", host.inventory_ref)
    other = InventoryRef(name="physical", key="edge-18")
    assert copy_host(host, inventory_ref=other).inventory_ref == other


@dataclasses.dataclass(slots=True, kw_only=True)
class _Gadget(UnixHost):
    """A project's own host class, with a field it fills in after construction of each kind."""

    serial: str = dataclasses.field(
        init=False, metadata={"otto": RuntimeOnly(reason="read at setup", kept_on_copy=True)}
    )
    readings: list[int] = dataclasses.field(
        default_factory=list,
        init=False,
        metadata={"otto": RuntimeOnly(reason="filled by our tests")},
    )


def test_a_projects_own_host_class_says_it_for_its_own_field():
    host = _Gadget(ip="192.0.2.1", element=Element(name="dut"), creds=[])
    assert not hasattr(copy_host(host), "serial")  # nothing to keep yet, and no error
    host.serial, host.readings = "SN-17", [4]
    copy = copy_host(host, term="telnet")
    assert (copy.serial, copy.readings) == ("SN-17", [])


@pytest.mark.parametrize("options", [[], ["--term", "telnet"], ["--transfer", "sftp"]])
def test_a_refused_impair_names_the_lab_to_edit(
    options, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The advice is to edit the lab's entry, also when the command picks the term or transfer."""
    root = make_project(tmp_path / "sut", extra=json_source(tmp_path / "sut" / "lab_data"))
    host = {"ip": "192.0.2.1", "os_type": "unix", "creds": [{"login": "u", "password": "p"}]}
    lab = {"labs": {"bench": {}}, "elements": [{"name": "dut", "labs": ["bench"], "hosts": [host]}]}
    write(root / "lab_data" / "lab.json", lab)
    monkeypatch.setenv("COLUMNS", "600")
    monkeypatch.setenv("OTTOPATH", str(root))
    monkeypatch.delenv("OTTO_LAB", raising=False)
    bootstrap._reset()
    args = ["-l", "bench", "host", *options, "dut", "impair", "--delay", "50ms"]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 1, result.output
    assert "add \"netem_capable\": true to its entry in lab 'bench'" in result.output
