"""What the recorded cases of ``test_resolution_characterisation`` cannot show of the overlay.

They show what a host comes to. These show the layer the overlay names for
every value, which no output prints in full, and that a host is the same
through both ways of building one.
"""

from pathlib import Path

from otto.host import Element, UnixHostSpec, create_host_from_dict
from otto.host.os_profile import OsProfile, ProfileContext, ProfileFields
from otto.host.provenance import EntryKey, entry_scope, recording
from otto.host.resolution import (
    CLASS_RANK,
    HOST_RANK,
    PREFERENCE_RANK,
    PROFILE_RANK,
    overlay,
)
from otto.registry import FrozenMap
from tests._fixtures.host_build import build_host
from tests.unit.host._resolution_corpus import CorpusHost, register_extensions

_DEFAULTS = {
    "has_bash": False,
    "term": "telnet",
    "transfer": "sftp",
    "ssh_options": {"port": 1022, "keepalive_count_max": 3, "connect_timeout": 1.0},
}
_SITE = OsProfile(
    "site", "t-corpus", ProfileFields(defaults=FrozenMap.freeze_json(value=_DEFAULTS))
)
_PROFILES = ProfileContext(
    profiles=FrozenMap(mapping={"site": _SITE}), owners=FrozenMap(mapping={"site": "corpus"})
)
_ENTRY = {
    "ip": "192.0.2.1",
    "os_type": "site",
    "valid_terms": ["ssh", "telnet"],
    "ssh_options": {"port": 2022, "connect_timeout": 2.0},
}
_PREFERRED = {"ssh_options": {"connect_timeout": 3.0}}


def test_the_overlay_names_the_layer_of_every_value():
    overlaid = overlay(_ENTRY, _PREFERRED, _SITE, UnixHostSpec, host_cls=CorpusHost)
    assert overlaid.ranks == {
        "valid_transfers": CLASS_RANK,
        "has_bash": PROFILE_RANK,
        "transfer": PROFILE_RANK,
        "ssh_options.keepalive_count_max": PROFILE_RANK,
        "ip": HOST_RANK,
        "os_type": HOST_RANK,
        "valid_terms": HOST_RANK,
        "ssh_options.port": HOST_RANK,
        "ssh_options.connect_timeout": PREFERENCE_RANK,
    }
    assert {name.partition(".")[0] for name in overlaid.ranks} == overlaid.values.keys()


def test_a_list_of_the_host_class_has_no_winner_in_a_recorded_build():
    register_extensions()
    key = EntryKey(source="corpus", origin=Path("lab.json"), element="dut", index=0)
    with recording() as trace, entry_scope(key):
        host = create_host_from_dict(_ENTRY, element=Element(name="dut"), profiles=_PROFILES)
    assert host.valid_transfers == ["ftp", "scp", "sftp"]
    assert trace.entries[0].winner(field="valid_transfers") is None


def test_both_ways_of_building_a_host_give_the_same_host():
    register_extensions()
    known = {
        "element": Element(name="dut"),
        "profiles": _PROFILES,
        "preferences": {".*": _PREFERRED | {"term": ["telnet"]}},
    }
    made, built = create_host_from_dict(_ENTRY, **known), build_host(_ENTRY, **known)
    for name in ("term", "transfer", "valid_terms", "valid_transfers", "has_bash", "ssh_options"):
        assert getattr(made, name) == getattr(built, name), name
    assert (made.term, made.ssh_options.connect_timeout) == ("telnet", 3.0)
