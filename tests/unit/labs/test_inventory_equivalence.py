"""Referenced ≡ inline: the worked example (spec §20) builds the SAME hosts as tech1 (spec §14).

Two comparisons. The resolved entry dicts must be EQUAL to the inline
flattened dicts — exact, field for field. Then the built hosts must agree on
the attributes a test can see. A mutation that drops one fill (remove
``interfaces`` from ``supplies`` in ``user-settings.toml``) turns both red.

One cred is left out of both comparisons: the ``mysql`` service account tech1's
unix guests declare for the bed's own tests, reached through the
``sudo-su-shell`` proxy that only ``tests/custom_hosts`` registers. The twin is
the inventory guide's worked example, whose ``creds.json`` the guide prints, so
it does not carry a proxy a reader has never registered.
"""

import pytest

from otto.config.user_settings import load_user_settings
from otto.inventory import build_inventory_from_declarations, resolve_host_entry
from otto.labs.loader import lab_source_for_paths, load_lab, search_paths_view
from tests._fixtures.labdata import lab_data_dir, lab_data_path, load_tech_lab
from tests._fixtures.paths import ensure_custom_hosts_on_path

ensure_custom_hosts_on_path()
from custom_hosts import SUDO_SU_SHELL

_UNIX = ["test1", "test2", "test3"]
_ATTRS = [
    "id",
    "ip",
    "element",
    "is_virtual",
    "site",
    "rack",
    "shelf",
    "docker_capable",
    "valid_terms",
    "valid_transfers",
    "source_lab",
    "lab_info",
    "hop",
]


@pytest.fixture
def inventory():
    root = lab_data_dir() / "tech1-inventory"
    settings_file = root / "user-settings.toml"
    user = load_user_settings(path=settings_file)
    assert user is not None
    assert user.inventory is not None
    # [] project declarations: nothing overrides the user file, so both
    # [inventory] and [creds] resolve from it, exactly as build_inventory
    # resolves a real process with no project of its own declaring either.
    return build_inventory_from_declarations(
        declarations=[], user_settings=user, user_settings_file=settings_file
    )


def _entries(tech):
    # The fixture's parsed elements, exactly as the loader sees them: the first
    # host entry of each, paired with the element it belongs to. tech1's file is
    # its Jsonnet entry, rendered under the view load_lab renders it under.
    repository = lab_source_for_paths([lab_data_path(tech)])
    docs = repository._load_documents(best_effort=False, view=search_paths_view())
    return {
        el.name: (el.hosts[0], el.to_element())
        for doc in docs
        for el in doc.elements
        if el.name in _UNIX
    }


def _is_the_bed_proxy_user(login, proxy) -> bool:
    """Whether a cred is tech1's ``mysql`` user through ``sudo-su-shell``: the one left out."""
    return (login, proxy) == ("mysql", SUDO_SU_SHELL)


def _without_the_bed_proxy_user(entry):
    """*entry* without its ``mysql`` proxy cred, which must be there exactly once."""
    # tech1's input lab file gained this cred; the twin's creds.json is printed
    # on a user docs page, so it does not carry a proxy readers never register.
    creds = [c for c in entry["creds"] if not _is_the_bed_proxy_user(c["login"], c.get("proxy"))]
    assert len(creds) == len(entry["creds"]) - 1, "tech1 no longer declares its proxy user"
    return {**entry, "creds": creds}


def test_resolved_entries_equal_the_inline_entries(inventory):
    inline = _entries("tech1")
    referenced = _entries("tech1-inventory")
    for name in _UNIX:
        entry, element = referenced[name]
        assert resolve_host_entry(
            entry, inventory=inventory, element=element
        ).host_data == _without_the_bed_proxy_user(inline[name][0]), name


def test_built_hosts_agree(inventory):
    inline = load_tech_lab("unix")
    referenced = load_lab(
        "unix", search_paths=[lab_data_dir() / "tech1-inventory"], inventory=inventory
    )
    assert set(inline.hosts) == set(referenced.hosts)
    for name in _UNIX:
        a, b = inline.hosts[name], referenced.hosts[name]
        assert {k: getattr(a, k) for k in _ATTRS} == {k: getattr(b, k) for k in _ATTRS}, name
        # tech1's input lab file gained the mysql proxy cred; the twin's creds.json
        # is printed on a user docs page, so it does not carry it.
        kept = [c for c in a.creds if not _is_the_bed_proxy_user(c.login, c.proxy)]
        assert len(kept) == len(a.creds) - 1, f"{name}: tech1 no longer declares its proxy user"
        assert [(c.login, c.password) for c in kept] == [(c.login, c.password) for c in b.creds], (
            name
        )
        assert {k: (i.ip, i.subnet) for k, i in a.interfaces.items()} == {
            k: (i.ip, i.subnet) for k, i in b.interfaces.items()
        }, name
        assert b.inventory_ref.key == name
        assert b.inventory_ref.backend.startswith("json:")
        assert a.inventory_ref.referenced is False
    assert referenced.hosts["test1"].inventory_ref.extra == {"asset_tag": "VM-0011"}
