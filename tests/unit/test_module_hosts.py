"""The one definition of the module hosts (``tests/_fixtures/module_hosts.py``) and what reads it.

Pinned here: which hosts, lab, kernel and build tree each bed gets from its view; that a child
process, whose environment is built from scratch, decides as its parent did; the kernel check a
suite makes before it loads anything; and that project5's three host selections agree on both
beds without ever reaching ``test1`` or ``test2`` in the module guests' lab, where they are
members as hops.
"""

import asyncio
import os
import re
import subprocess
import sys
from types import SimpleNamespace

import pytest
import tomli

from otto.declared import host_matches
from otto.host.remote_host import make_host_id
from scripts.render_chaos_guest_seed import GUESTS
from tests._fixtures.labdata import flat_hosts
from tests._fixtures.module_hosts import (
    CHILD_ENV,
    ModuleHosts,
    check_kernel_releases,
    module_hosts,
    require_kernel_release,
)
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e._otto_subprocess import PROJECT5, otto_subprocess_env

LAUNCHED = sorted((g for g in GUESTS.values() if g.launcher), key=lambda g: g.hop)
GUEST_LAB = LAUNCHED[0].lab
GUEST_IDS = tuple(g.host_id for g in LAUNCHED)


def _lab_members(lab: str) -> set[str]:
    """The host ids the lab file puts in *lab*."""
    return {
        make_host_id(h["element"], h.get("board"), h.get("slot"))
        for h in flat_hosts("tech1", with_labs=True)
        if lab in h.get("labs", [])
    }


# ---- the view decides ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "environ",
    [
        {},
        {"BED_LABS": ""},
        {"BED_LABS": "unix"},
        {"BED_LABS": "unix,busybox"},
        {"BED_LABS": "guests"},
    ],
    ids=["unset", "empty", "unix", "unix-busybox", "other-lab"],
)
def test_the_local_bed_is_the_running_kernel_on_test1_and_test2(environ):
    hosts = module_hosts(environ)
    machine = os.uname()
    assert hosts.lab == "unix"
    assert hosts.ids == ("test1", "test2")
    assert hosts.kernel_release == machine.release
    assert hosts.arch == machine.machine
    assert str(hosts.build_tree) == f"/lib/modules/{machine.release}/build"


def test_the_local_hosts_are_the_hops_of_the_module_guests_and_members_of_the_lab():
    hosts = module_hosts({})
    assert hosts.ids == tuple(g.hop for g in LAUNCHED)
    assert set(hosts.ids) <= _lab_members(hosts.lab)


@pytest.mark.parametrize("view", ["modules", "unix,modules", "modules,unix"])
def test_a_view_that_names_the_guest_lab_gives_the_guests_their_kernel_and_headers(view):
    hosts = module_hosts({"BED_LABS": view})
    release = LAUNCHED[0].kernel_release
    assert hosts.lab == GUEST_LAB
    assert hosts.ids == GUEST_IDS
    assert hosts.kernel_release == release
    assert hosts.arch == os.uname().machine
    assert str(hosts.build_tree) == f"/usr/src/linux-headers-{release}"
    assert set(hosts.ids) <= _lab_members(hosts.lab)


def test_the_guests_run_one_kernel():
    assert len({g.kernel_release for g in LAUNCHED}) == 1


# ---- the child process ---------------------------------------------------------------------


def test_a_child_decodes_what_its_parent_resolved_without_the_view():
    parent = module_hosts({"BED_LABS": GUEST_LAB})
    assert module_hosts(parent.child_env()) == parent
    local = module_hosts({})
    assert module_hosts(local.child_env()) == local


def test_the_child_variable_decides_before_the_view():
    local = module_hosts({})
    assert module_hosts({**local.child_env(), "BED_LABS": GUEST_LAB}) == local


@pytest.mark.parametrize("raw", ["not json", "{}", '{"ids": ["only-one"]}', "[1, 2]"])
def test_a_malformed_child_variable_is_refused_by_name(raw):
    with pytest.raises(ValueError, match=CHILD_ENV):
        module_hosts({CHILD_ENV: raw})


def test_the_pattern_matches_exactly_the_ids():
    hosts = module_hosts({"BED_LABS": GUEST_LAB})
    assert [i for i in (*GUEST_IDS, "test1", "test3") if hosts.pattern.fullmatch(i)] == [*GUEST_IDS]


_CHILD_SCRIPT = """
import sys
sys.path.insert(0, {root!r})
from tests._fixtures.module_hosts import module_hosts
h = module_hosts()
print(h.lab, *h.ids, h.kernel_release, h.build_tree)
"""


def _child(extra_env: "dict[str, str]") -> "list[str]":
    """Start a real child with the environment ``otto test`` is started with; what it chose."""
    env = otto_subprocess_env(roots=None, extra_env=extra_env)
    out = subprocess.run(
        [sys.executable, "-I", "-c", _CHILD_SCRIPT.format(root=str(CHECKOUT_ROOT))],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    return out.stdout.split()


def test_a_real_child_chooses_the_guests_only_through_the_one_variable(monkeypatch):
    monkeypatch.setenv("BED_LABS", GUEST_LAB)
    parent = module_hosts()
    assert parent.lab == GUEST_LAB
    # Built from scratch, the child has no BED_LABS: left alone it would take the local bed.
    assert _child({})[0] == "unix"
    assert _child(parent.child_env()) == [
        parent.lab,
        *parent.ids,
        parent.kernel_release,
        str(parent.build_tree),
    ]


# ---- the check before anything is loaded ---------------------------------------------------

_HOSTS = ModuleHosts("modules", ("a-qemu", "b-qemu"), "6.8.0-147-generic", "x86_64", PROJECT5)


def test_hosts_on_the_definitions_kernel_pass():
    check_kernel_releases(_HOSTS, {"a-qemu": "6.8.0-147-generic", "b-qemu": "6.8.0-147-generic\n"})


def test_a_host_on_another_kernel_is_refused_naming_host_both_releases_and_the_fix():
    found = {"a-qemu": "6.8.0-147-generic", "b-qemu": "6.8.0-86-generic"}
    with pytest.raises(RuntimeError) as refused:
        check_kernel_releases(_HOSTS, found)
    message = str(refused.value)
    assert "b-qemu" in message
    assert "a-qemu" not in message
    assert "6.8.0-86-generic" in message
    assert "6.8.0-147-generic" in message
    assert "Nothing was loaded" in message
    assert "Bring b-qemu up on 6.8.0-147-generic" in message


def test_a_host_nobody_asked_is_refused():
    with pytest.raises(RuntimeError, match="b-qemu"):
        check_kernel_releases(_HOSTS, {"a-qemu": "6.8.0-147-generic"})


class _Machine:
    def __init__(self, host_id: str, output: str, ok: bool = True) -> None:
        self.id = host_id
        self.asked: list[str] = []
        self._answer = SimpleNamespace(is_ok=ok, only=SimpleNamespace(output=output))

    async def run(self, command: str) -> SimpleNamespace:
        self.asked.append(command)
        return self._answer


def test_every_host_is_asked_its_own_release():
    machines = [
        _Machine("a-qemu", "6.8.0-147-generic\n"),
        _Machine("b-qemu", "6.8.0-147-generic\n"),
    ]
    asyncio.run(require_kernel_release(_HOSTS, machines))
    assert [m.asked for m in machines] == [["uname -r"], ["uname -r"]]


def test_the_second_host_on_another_kernel_stops_the_run():
    machines = [_Machine("a-qemu", "6.8.0-147-generic\n"), _Machine("b-qemu", "6.8.0-86-generic\n")]
    with pytest.raises(RuntimeError, match=r"host b-qemu runs kernel '6\.8\.0-86-generic'"):
        asyncio.run(require_kernel_release(_HOSTS, machines))


def test_a_host_that_cannot_be_asked_stops_the_run():
    machines = [_Machine("a-qemu", "", ok=False), _Machine("b-qemu", "6.8.0-147-generic\n")]
    with pytest.raises(RuntimeError, match="could not ask host a-qemu"):
        asyncio.run(require_kernel_release(_HOSTS, machines))


# ---- project5's three selections -----------------------------------------------------------

_SETTINGS = tomli.loads((PROJECT5 / ".otto" / "settings.toml").read_text())
_KMOD_PRODUCTS = {"otto_kmod_demo", "otto_kmod_demo2"}


def _names(entries: "list[dict]", host_id: str, lab: str) -> set[str]:
    """The names of the entries whose match holds for *host_id* loaded from *lab*."""
    host = SimpleNamespace(id=host_id, source_lab=lab)
    return {e["name"] for e in entries if host_matches(e.get("match", {}), host)}


def _selected(host_id: str, lab: str) -> "tuple[set[str], set[str], bool]":
    """What project5 puts on one host: kmod products, dev tools, and whether coverage walks it."""
    products = _names(_SETTINGS["products"], host_id, lab) & _KMOD_PRODUCTS
    tools = _names(_SETTINGS["dev_tools"], host_id, lab)
    walked = re.fullmatch(_SETTINGS["coverage"]["hosts"], host_id) is not None
    return products, tools, walked


@pytest.mark.parametrize("environ", [{}, {"BED_LABS": GUEST_LAB}], ids=["local", "guests"])
def test_each_beds_hosts_get_both_products_the_library_and_coverage(environ):
    hosts = module_hosts(environ)
    for host_id in hosts.ids:
        assert _selected(host_id, hosts.lab) == (_KMOD_PRODUCTS, {"otto_kmodcov"}, True), host_id


@pytest.mark.parametrize("environ", [{}, {"BED_LABS": GUEST_LAB}], ids=["local", "guests"])
def test_only_the_beds_hosts_get_a_module_in_the_beds_lab(environ):
    hosts = module_hosts(environ)
    loaded = {
        host_id
        for host_id in _lab_members(hosts.lab)
        if _selected(host_id, hosts.lab)[0] or _selected(host_id, hosts.lab)[1]
    }
    assert loaded == set(hosts.ids)


def test_test1_and_test2_get_no_module_in_the_guest_lab_where_they_are_hops():
    for hop in (g.hop for g in LAUNCHED):
        assert hop in _lab_members(GUEST_LAB)
        assert _selected(hop, GUEST_LAB)[:2] == (set(), set()), hop


def test_in_every_lab_the_products_and_the_library_go_to_the_same_hosts():
    """otto refuses a host with a module product and no library, so the selections must agree."""
    labs = {lab for h in flat_hosts("tech1", with_labs=True) for lab in h.get("labs", [])}
    for lab in sorted(labs):
        for host_id in sorted(_lab_members(lab)):
            products, tools, _ = _selected(host_id, lab)
            assert bool(products) == bool(tools), (lab, host_id)
            assert products in (set(), _KMOD_PRODUCTS), (lab, host_id)
