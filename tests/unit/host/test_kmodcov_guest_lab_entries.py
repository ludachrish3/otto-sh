"""The old-kernel kmodcov guests' lab entries and their provisioner, with no bed.

``tests/_fixtures/lab_data/tech1/lab.jsonnet`` declares the five QEMU guests
behind test1 (lab ``kmodcov``), and the Vagrantfile's ``kmodcov-guests``
provisioner stands them up: one TAP, one /30 and one console port per guest.
Both are hand-written copies of one table, so this module holds them equal,
holds the guest set to the fetch helper's, and holds the provisioner to the
pin file as its only source of image hashes.
"""

import ast
import ipaddress
import json
import re
import sys

import pytest

import scripts.build_kmodcov_guest_images as builder
from otto.host.factory import create_host_from_dict
from otto.host.unix_host import UnixHost
from tests._fixtures.kmodcov_guests import GUESTS
from tests._fixtures.labdata import (
    element_of,
    entry_of,
    flat_hosts,
    load_tech_lab,
    register_custom_hosts,
    tech1_document,
)
from tests._fixtures.paths import CHECKOUT_ROOT, TESTS_ROOT

BLOCK = ipaddress.ip_network("203.0.113.64/27")
HOP = "test1"
LAB = "kmodcov"
GCOV = "/home/vagrant/build/kmodcov-kernels/gcov-4.7-wrapper"

# id: (test1 side, guest side, TAP, console port) -- the one table both copies must equal.
TABLE = {
    "kg2616-64": ("203.0.113.65", "203.0.113.66", "kgeth-1", 2460),
    "kg2616-32": ("203.0.113.69", "203.0.113.70", "kgeth-2", 2461),
    "kg2625-64": ("203.0.113.73", "203.0.113.74", "kgeth-3", 2462),
    "kg2625-32": ("203.0.113.77", "203.0.113.78", "kgeth-4", 2463),
    "kg2632-64": ("203.0.113.81", "203.0.113.82", "kgeth-5", 2464),
}

_PROVISIONER = re.compile(
    r'vm\.vm\.provision "shell", name: "kmodcov-guests".*?^\s*SHELL$', re.DOTALL | re.MULTILINE
)
_ENTRY = re.compile(r'"(kg\d{4}-\d{2}):(x86_64|i386):([\d.]+):([\d.]+):(kgeth-\d+):(\d+)"')


@pytest.fixture(autouse=True)
def _custom_hosts() -> None:
    """tech1 names a frame and a proxy from ``custom_hosts``; see :func:`register_custom_hosts`."""
    register_custom_hosts()


def _guests() -> "list[dict]":
    return [h for h in flat_hosts("tech1", with_labs=True) if h["element"] in GUESTS]


def _addresses(host: dict) -> "set[str]":
    found = {host["ip"]} if "ip" in host else set()
    return found | {i["ip"] for i in (host.get("interfaces") or {}).values()}


def _provisioner() -> str:
    match = _PROVISIONER.search((CHECKOUT_ROOT / "Vagrantfile").read_text())
    assert match, "the Vagrantfile has no provisioner named kmodcov-guests"
    return match.group(0)


def _recipe() -> dict:
    return json.loads((CHECKOUT_ROOT / "scripts/kmodcov_guests/recipe.json").read_text())["kernels"]


def test_the_lab_declares_the_five_guests_in_the_recipe_order():
    assert [g["element"] for g in _guests()] == list(GUESTS) == list(TABLE)


def test_each_guest_and_its_test1_side_are_the_two_hosts_of_its_slash_30():
    """The TAPs exist on test1 through the provisioner; the lab declares only the guest end
    (no ``links`` entry yet: links serve impairment, which these guests do not need yet)."""
    for g in _guests():
        hop_ip, guest_ip, _, _ = TABLE[g["element"]]
        net = ipaddress.ip_network(f"{hop_ip}/30", strict=False)
        assert net.subnet_of(BLOCK)
        assert [str(h) for h in net.hosts()] == [hop_ip, guest_ip]
        assert g["ip"] == guest_ip
        assert g["interfaces"] == {"eth0": {"ip": guest_ip, "subnet": str(net)}}
    nets = {ipaddress.ip_network(f"{v[0]}/30", strict=False) for v in TABLE.values()}
    assert len(nets) == len(TABLE)


def test_no_guest_address_collides_with_another_host():
    mine = {g["element"] for g in _guests()}
    others = set()
    for h in flat_hosts("tech1"):
        if h["element"] in mine:
            continue
        found = _addresses(h)
        others |= found
    for g in _guests():
        assert not _addresses(g) & others, g["element"]
    assert not {v[0] for v in TABLE.values()} & others


def test_console_ports_are_unique_across_the_lab():
    ports = [
        (h["console_options"]["server"], h["console_options"]["port"])
        for h in flat_hosts("tech1")
        if h.get("console_options")
    ]
    assert len(ports) == len(set(ports)), ports
    for g in _guests():
        assert g["console_options"]["server"] == HOP
        assert g["console_options"]["port"] == TABLE[g["element"]][3]


def test_each_guest_is_behind_test1_in_the_kmodcov_lab_only():
    for g in _guests():
        assert g["hop"] == HOP
        assert g["labs"] == [LAB]
        assert g["os_type"] == "busybox"
        assert g["board"] == "qemu"
        assert g["valid_terms"] == ["telnet", "ssh", "console"]
        assert g["valid_transfers"] == ["shell", "nc"]
        assert g["creds"] == [{"login": "root", "password": "otto"}]
        assert g["toolchain"]["gcov"] == GCOV
    assert (
        LAB in next(h for h in flat_hosts("tech1", with_labs=True) if h["element"] == HOP)["labs"]
    )
    assert tech1_document()["labs"][LAB]["resources"] == [HOP, *GUESTS]


def test_each_guest_entry_builds_a_busybox_host():
    for g in _guests():
        data = {k: v for k, v in g.items() if k != "labs"}
        host = create_host_from_dict(entry_of(data), lab_name=LAB, element=element_of(data))
        assert isinstance(host, UnixHost)
        assert host.id == f"{g['element']}-qemu"
        assert host.hop == HOP


def test_the_loaded_kmodcov_lab_builds_test1_and_the_five_guests():
    lab = load_tech_lab(LAB)
    assert set(lab.hosts) - {"local"} == {HOP, *(f"{gid}-qemu" for gid in GUESTS)}


def test_the_provisioner_table_is_the_lab_table():
    rows = _ENTRY.findall(_provisioner())
    recipe = _recipe()
    assert [r[0] for r in rows] == list(GUESTS)
    for gid, arch, hop_ip, guest_ip, tap, port in rows:
        assert (hop_ip, guest_ip, tap, int(port)) == TABLE[gid]
        assert arch == recipe[gid]["arch"]


def test_the_provisioner_boots_with_the_smoke_machine_options():
    """The options the images were proven with, read from the smoke itself."""
    body = _provisioner()
    run_sh = body.split('cat > "$D/$id/run.sh"', 1)[1].split("\nEOF", 1)[0]
    groups: "list[str]" = []
    for opt in builder.MACHINE_OPTIONS:
        if opt.startswith("-") or not groups:
            groups.append(opt)
        else:
            groups[-1] += f" {opt}"
    at = [run_sh.find(f"    {g} \\\\\\\\\n") for g in groups]
    assert -1 not in at, dict(zip(groups, at, strict=True))
    assert at == sorted(at)
    assert f"-device {builder.GUEST_NIC},netdev=n0" in body
    assert "-no-acpi" not in body  # kg2632-64 calibrates its clock through ACPI
    assert "qemu-system-${arch}" in body
    assert "otto.ip=${gip} otto.mask=255.255.255.252 otto.gw=${hip}" in body
    assert "systemctl daemon-reload" in body
    assert "systemctl enable" not in body


def test_the_console_log_keeps_every_boot_behind_a_marker():
    body = _provisioner()
    assert "logfile=/var/log/kmodcov-guests/${id}.serial,logappend=on" in body
    marker = re.search(r'echo "(=== kmodcov-guest \$id boot [^"]*===)"', body)
    assert marker, "run.sh appends no boot marker to the console log"
    assert marker.group(1) == "=== kmodcov-guest $id boot \\\\$(date -u +%Y-%m-%dT%H:%M:%SZ) ==="
    assert ">> /var/log/kmodcov-guests/$id.serial" in body


def test_the_template_unit_cannot_be_enabled():
    unit = _provisioner().split("kmodcov-guest@.service <<'EOF'", 1)[1].split("\nEOF", 1)[0]
    assert "[Service]" in unit
    assert "[Install]" not in unit
    assert "WantedBy" not in unit


def test_the_provisioner_updates_apt_and_installs_images_atomically():
    body = _provisioner()
    assert body.index("apt-get update") < body.index("install --no-upgrade qemu-system-x86")
    assert 'mv -f "$dest.part" "$dest"' in body


def test_the_tap_helper_refuses_a_device_that_is_not_vagrants_tap():
    body = _provisioner()
    assert "/sys/class/net/$1/tun_flags" in body
    assert "/sys/class/net/$1/owner" in body
    assert "is not a tap device owned by vagrant" in body


def test_the_fetch_helper_imports_only_the_standard_library():
    """test1 runs it under its system python3, with no otto environment."""
    tree = ast.parse((TESTS_ROOT / "_fixtures/kmodcov_guests.py").read_text())
    names = {
        (node.module if isinstance(node, ast.ImportFrom) else alias.name).split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    assert names, "no imports found"
    assert names <= set(sys.stdlib_module_names), names - set(sys.stdlib_module_names)


def test_the_provisioner_takes_every_hash_from_the_pin_file():
    """No second copy of a hash: the fetch helper reads and checks the pin file itself."""
    body = _provisioner()
    assert "FETCH=/vagrant/tests/_fixtures/kmodcov_guests.py" in body
    assert 'python3 "$FETCH" asset' in body
    pins = json.loads((TESTS_ROOT / "_fixtures/kmodcov_guest_pins.json").read_text())
    assert not set(re.findall(r"[0-9a-f]{64}", body)) & set(pins["assets"].values())
    assert "kg2616-32.bzImage" in pins["assets"]
    assert "initramfs-32.cpio.gz" in pins["assets"]


def test_the_provisioner_installs_qemu_only_when_missing_and_restarts_nothing():
    """test1 runs the BusyBox bed's guests under the same QEMU: an upgrade restarts them."""
    body = _provisioner()
    install = body.index("install --no-upgrade qemu-system-x86")
    guard = body.rindex("if ! command -v qemu-system-x86_64", 0, install)
    assert "qemu-system-i386" in body[guard:install]
    line_end = body.index("\n", install)
    assert body[line_end + 1 :].lstrip().startswith("fi\n"), "the install does not end the guard"
    assert not re.search(r"apt-get\s+(?:-\S+\s+)*(?:upgrade|dist-upgrade|full-upgrade)\b", body)
    assert body.index("export NEEDRESTART_SUSPEND=1") < guard
    assert body.count("apt-get -y install") == 1
