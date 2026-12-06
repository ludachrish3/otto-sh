"""``netem_capable`` is a field of every host, false unless lab data or a default sets it (#596)."""

import dataclasses

import pytest

from otto.host import Element, EmbeddedHostSpec, HostValidationError, register_host_class
from otto.host.docker_host import DockerContainerHost
from otto.host.embedded_host import EmbeddedHost, ZephyrHost
from otto.host.factory import create_host_from_dict, validate_host_dict
from otto.host.local_host import LocalHost
from otto.host.os_profile import register_os_profile
from otto.host.specs import HostSpec, UnixHostSpec
from otto.host.unix_host import UnixHost

_CREDS = [{"login": "u", "password": "p"}]
_UNIX = {"ip": "10.0.0.1", "creds": _CREDS}
_EMBEDDED = {"ip": "192.0.2.1", "os_type": "embedded", "command_frame": "zephyr"}


def _build(entry: dict):
    return create_host_from_dict(dict(entry), element=Element(name="e"))


@pytest.mark.parametrize(
    "cls", [UnixHost, EmbeddedHost, ZephyrHost, LocalHost, DockerContainerHost]
)
def test_every_host_class_declares_it_false(cls):
    declared = {f.name: f for f in dataclasses.fields(cls)}["netem_capable"]
    assert declared.default is False
    assert declared.kw_only


def test_the_base_spec_declares_it_false():
    assert HostSpec.model_fields["netem_capable"].default is False
    assert UnixHostSpec.model_validate({"ip": "1.1.1.1"}).netem_capable is False


def test_local_host_is_not_netem_capable():
    assert LocalHost().netem_capable is False


def test_a_built_host_defaults_to_false():
    assert _build(_UNIX).netem_capable is False
    assert _build(_EMBEDDED).netem_capable is False


def test_an_entry_s_true_reaches_the_host():
    assert _build({**_UNIX, "netem_capable": True}).netem_capable is True


@dataclasses.dataclass(slots=True, kw_only=True)
class _NetemByDefault(UnixHost):
    netem_capable: bool = True


def test_a_host_class_default_applies_and_an_entry_s_false_beats_it():
    register_host_class("t-netem-default", _NetemByDefault)
    entry = {**_UNIX, "os_type": "t-netem-default"}
    assert _build(entry).netem_capable is True
    assert _build({**entry, "netem_capable": False}).netem_capable is False


def test_a_profile_default_applies_and_an_entry_s_false_beats_it():
    register_os_profile("t-netem-profile", base="unix", defaults={"netem_capable": True})
    entry = {**_UNIX, "os_type": "t-netem-profile"}
    assert _build(entry).netem_capable is True
    assert _build({**entry, "netem_capable": False}).netem_capable is False


_MESSAGE = r"netem_capable .*'embedded'"


def test_true_on_an_embedded_entry_is_a_load_error_naming_the_family():
    with pytest.raises(HostValidationError, match=_MESSAGE):
        _build({**_EMBEDDED, "netem_capable": True})
    with pytest.raises(HostValidationError, match=_MESSAGE):
        validate_host_dict(
            host_data={**_EMBEDDED, "netem_capable": True}, element=Element(name="e")
        )


def test_an_embedded_entry_s_false_loads():
    assert _build({**_EMBEDDED, "netem_capable": False}).netem_capable is False


def test_an_embedded_profile_default_of_true_is_a_load_error():
    register_os_profile(
        "t-netem-embedded",
        base="embedded",
        defaults={"netem_capable": True, "command_frame": "zephyr"},
    )
    with pytest.raises(HostValidationError, match=_MESSAGE):
        _build({"ip": "192.0.2.1", "os_type": "t-netem-embedded"})


@dataclasses.dataclass(slots=True, kw_only=True)
class _EmbeddedNetemByDefault(EmbeddedHost):
    netem_capable: bool = True


def test_an_embedded_class_default_of_true_is_a_load_error():
    register_host_class("t-netem-embedded-cls", _EmbeddedNetemByDefault, spec=EmbeddedHostSpec)
    entry = {"ip": "192.0.2.1", "os_type": "t-netem-embedded-cls", "command_frame": "zephyr"}
    with pytest.raises(HostValidationError, match=_MESSAGE):
        _build(entry)
    assert _build({**entry, "netem_capable": False}).netem_capable is False
