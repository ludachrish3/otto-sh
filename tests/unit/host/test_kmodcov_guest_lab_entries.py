"""The old-kernel kmodcov guests' lab entries and their provisioner, with no bed.

``tests/_fixtures/lab_data/tech1/lab.jsonnet`` declares the twenty-eight QEMU guests
behind test1 (lab ``kmodcov``), and the guest script ``scripts/bed/guests/kmodcov.sh`` installs
them: one TAP, one /30 and one console port per guest, which it asks the fetch helper for. The
lab and the helper's ``TEST1_NETS`` are hand-written copies of one table, so this module holds
them equal, holds the guest set to the helper's, and holds the script to the pin file as its only
source of image hashes. What the script writes is held by
``tests/unit/scripts/test_bed_guest_kmodcov.py``.
"""

import ast
import ipaddress
import json
import re
import subprocess
import sys

import pytest

import scripts.build_kmodcov_guest_images as builder
from otto.host.factory import create_host_from_dict
from otto.host.unix_host import UnixHost
from tests._fixtures import kmodcov_guests
from tests._fixtures.kmodcov_guests import (
    GUESTS,
    guest_ids,
    installed_assets,
    installed_name,
    kernel_cmdline,
    kernel_entry,
    load_guest_recipe,
    machine_options,
    qemu_binary,
    test1_run_sh,
)
from tests._fixtures.kmodcov_toolchain import guest_toolchain
from tests._fixtures.labdata import (
    element_of,
    entry_of,
    flat_hosts,
    load_tech_lab,
    register_custom_hosts,
    tech1_document,
)
from tests._fixtures.paths import CHECKOUT_ROOT, TESTS_ROOT

BLOCKS = (
    ipaddress.ip_network("203.0.113.64/27"),
    ipaddress.ip_network("203.0.113.128/26"),
    ipaddress.ip_network("203.0.113.192/26"),
)
"""The five 2.6 guests' block, the newer guests' block, then the plain guests' block."""
HOP = "test1"
LAB = "kmodcov"
KERNELS_DIR = "/home/vagrant/build/kmodcov-kernels"

TABLE = {
    gid: (net.hop_ip, net.guest_ip, net.tap, net.port)
    for gid, net in kmodcov_guests.TEST1_NETS.items()
}
"""id: (test1 side, guest side, TAP, console port), the helper's copy of the lab's table."""
FIVE = ("kg2616-64", "kg2616-32", "kg2625-64", "kg2625-32", "kg2632-64")

_BUILT_WITHOUT_32_BIT_TIME = {
    "kg515-32": "ci-assets-kmodcov-guests-2",
    "kg515-32-gcov": "ci-assets-kmodcov-guests-2",
    "kg515-32-plain": "ci-assets-kmodcov-guests-3",
}
"""The guests published without the 32-bit time calls, and the release holding that image."""

_GOLDEN = TESTS_ROOT / "unit/host/data/kmodcov_run_sh"
"""Each published guest's ``run.sh``. A 2.6 guest's is the text test1 got before the
helper rendered it: the Vagrantfile heredoc expanded for its row, so a comparison is
against the text the guest boots with, not the escaped source. A newer guest's was
rendered by the helper when the guest was published, and holds it from drifting."""


@pytest.fixture(autouse=True)
def _custom_hosts() -> None:
    """tech1 names a frame and a proxy from ``custom_hosts``; see :func:`register_custom_hosts`."""
    register_custom_hosts()


def _guests() -> "list[dict]":
    return [h for h in flat_hosts("tech1", with_labs=True) if h["element"] in GUESTS]


def _addresses(host: dict) -> "set[str]":
    found = {host["ip"]} if "ip" in host else set()
    return found | {i["ip"] for i in (host.get("interfaces") or {}).values()}


def _script() -> str:
    return (CHECKOUT_ROOT / "scripts/bed/guests/kmodcov.sh").read_text()


def test_the_lab_declares_every_guest_in_the_recipe_order():
    assert [g["element"] for g in _guests()] == list(GUESTS) == list(TABLE)
    assert list(GUESTS) == guest_ids(load_guest_recipe())


def test_each_guest_and_its_test1_side_are_the_two_hosts_of_its_slash_30():
    """The TAPs exist on test1 through the provisioner; the lab declares only the guest end
    (no ``links`` entry yet: links serve impairment, which these guests do not need yet)."""
    for g in _guests():
        hop_ip, guest_ip, _, _ = TABLE[g["element"]]
        net = ipaddress.ip_network(f"{hop_ip}/30", strict=False)
        gid = g["element"]
        block = 2 if gid.endswith("-plain") else 0 if gid in FIVE else 1
        assert net.subnet_of(BLOCKS[block])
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
        # QEMU's telnet listener leaves a 0xFF byte from the guest as it is.
        assert g["console_options"]["escapes_iac"] is False


def test_each_guest_is_behind_test1_in_the_kmodcov_lab_only():
    for g in _guests():
        assert g["hop"] == HOP
        assert g["labs"] == [LAB]
        assert g["os_type"] == "busybox"
        assert g["board"] == "qemu"
        assert g["valid_terms"] == ["telnet", "ssh", "console"]
        assert g["valid_transfers"] == ["shell", "nc"]
        assert g["creds"] == [{"login": "root", "password": "otto"}]
        assert g["toolchain"]["gcov"] == f"{KERNELS_DIR}/{guest_toolchain(g['element']).wrapper}"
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


def test_only_the_guests_whose_sleep_returns_at_once_declare_no_timeout():
    """A 32-bit guest from 5.1 on built without the 32-bit time calls says ``timeout`` is absent.

    Its BusyBox 1.21.1 ``sleep`` returns at once there, so ``timeout -t`` ends its
    command in milliseconds; the lab entry keeps otto from running a listener under it.
    Every other guest leaves the style for otto to probe.
    """
    declared = {g["element"]: g["userland_options"] for g in _guests() if "userland_options" in g}
    # Read from the pins, not from the recipe: test1 boots the published image the pins
    # name. The recipe says what the next build will hold, so it can ask for the option
    # while the installed image is still one built without it. When a guest is pinned to a
    # later release it is no longer affected, and its lab entry must go.
    pins = kmodcov_guests.load_pins()
    affected = [
        gid
        for gid, release in _BUILT_WITHOUT_32_BIT_TIME.items()
        if pins["asset_release"].get(f"{gid}-config", pins["release"]) == release
    ]
    assert declared == {gid: {"timeout_style": "absent"} for gid in affected}
    hosts = load_tech_lab(LAB).hosts
    for gid in affected:
        assert hosts[f"{gid}-qemu"].userland_options.timeout_style == "absent"


def test_the_loaded_kmodcov_lab_builds_test1_and_every_guest():
    lab = load_tech_lab(LAB)
    assert set(lab.hosts) - {"local"} == {HOP, *(f"{gid}-qemu" for gid in GUESTS)}


def test_the_table_has_a_tap_and_a_port_of_its_own_for_every_guest():
    assert len({row[2] for row in TABLE.values()}) == len(GUESTS)
    assert len({row[3] for row in TABLE.values()}) == len(GUESTS)
    assert all(re.fullmatch(r"kgeth-\d+", row[2]) for row in TABLE.values())


_KERNELS = {
    "kg2616-64": ["kg2616-64", "kg2616-64-plain"],
    "kg313-64": ["kg313-64", "kg313-64-gcov", "kg313-64-plain"],
    "kg515-32": ["kg515-32", "kg515-32-gcov", "kg515-32-plain"],
}


def test_the_guests_of_a_kernel_are_its_base_and_its_variants():
    for kernel, guests in _KERNELS.items():
        assert list(kmodcov_guests.guests_of_kernel(kernel)) == guests
    kernels = load_guest_recipe()["kernels"]
    assert len(kernels) == 11
    every = [gid for kernel in kernels for gid in kmodcov_guests.guests_of_kernel(kernel)]
    assert every == list(GUESTS), "together they are every guest, each once"
    assert kmodcov_guests.guests_of_kernel("") == tuple(GUESTS)


@pytest.mark.parametrize("name", ["kg999-64", "kg313-64-plain", "3.13"])
def test_a_name_that_is_no_kernel_is_an_error_that_names_it_and_the_kernels(name):
    with pytest.raises(KeyError, match=f"{name} is not a kernel.*kg313-64, kg44-64"):
        kmodcov_guests.guests_of_kernel(name)


def test_a_kernel_with_no_published_guest_is_an_error_not_an_empty_list(monkeypatch):
    monkeypatch.setattr(kmodcov_guests, "published_guests", lambda: ("kg2616-64",))
    with pytest.raises(KeyError, match="kg313-64 has no published guest"):
        kmodcov_guests.guests_of_kernel("kg313-64")


def test_the_2_6_guests_read_with_gcov_4_7_and_the_newer_with_their_column_s_gcov():
    gcov = {g["element"]: g["toolchain"]["gcov"].rsplit("/", 1)[1] for g in _guests()}
    assert {gcov[g] for g in FIVE} == {"gcov-4.7-wrapper"}
    assert gcov["kg313-64-gcov"] == "gcov-4.8-wrapper"
    assert gcov["kg515-32"] == "gcov-11-wrapper"
    assert gcov["kg617-64"] == "gcov-15-wrapper"
    assert gcov["kg2616-32-plain"] == "gcov-4.7-wrapper"
    assert gcov["kg617-64-plain"] == "gcov-15-wrapper"


def _run_sh(gid: str, row: "tuple[str, str, str, int]") -> str:
    hop_ip, guest_ip, tap, port = row
    return test1_run_sh(gid, hop_ip=hop_ip, guest_ip=guest_ip, tap=tap, port=port, accel="tcg")


@pytest.mark.parametrize("gid", list(TABLE))
def test_run_sh_of_each_guest_is_its_golden(gid: str):
    assert _run_sh(gid, TABLE[gid]) == (_GOLDEN / f"{gid}.sh").read_text()


_CPU = {"i386": "qemu32,vendor=GenuineIntel", "x86_64": "qemu64,vendor=AuthenticAMD"}


@pytest.mark.parametrize("gid", list(TABLE))
def test_with_kvm_a_guest_differs_from_its_golden_in_the_accelerator_and_the_cpu_alone(gid: str):
    hop_ip, guest_ip, tap, port = TABLE[gid]
    place = {"hop_ip": hop_ip, "guest_ip": guest_ip, "tap": tap, "port": port}
    golden = (_GOLDEN / f"{gid}.sh").read_text()
    start = f"exec {qemu_binary(gid)} \\\n"
    cpu = _CPU[kernel_entry(load_guest_recipe(), gid)["arch"]]
    asked = f"{start}    -accel kvm \\\n    -cpu {cpu} \\\n"
    assert test1_run_sh(gid, **place, accel="kvm") == golden.replace(start, asked)
    assert test1_run_sh(gid, **place, accel="tcg") == golden
    with pytest.raises(ValueError, match="hvf"):
        test1_run_sh(gid, **place, accel="hvf")


def test_a_guests_accelerator_is_never_assumed():
    hop_ip, guest_ip, tap, port = TABLE["kg2616-64"]
    with pytest.raises(TypeError, match="accel"):
        test1_run_sh("kg2616-64", hop_ip=hop_ip, guest_ip=guest_ip, tap=tap, port=port)


def test_run_sh_of_every_recipe_guest_uses_its_resolved_machine():
    recipe = load_guest_recipe()
    ids = guest_ids(recipe)
    assert len(ids) == 28
    for gid in ids:
        row = TABLE[gid]
        hop_ip, guest_ip = row[0], row[1]
        entry = kernel_entry(recipe, gid)
        text = _run_sh(gid, row)
        options = machine_options(entry)
        assert f"    -m {options[options.index('-m') + 1]} \\\n" in text, gid
        cmdline = kernel_cmdline(gid, entry, ip=guest_ip, mask="255.255.255.252", gw=hop_ip)
        assert f'    -append "{cmdline}" \\\n' in text, gid
        assert f"exec {qemu_binary(gid)} \\\n" in text, gid
        assert f"-device {builder.GUEST_NIC},netdev=n0" in text
        assert "-no-acpi" not in text  # kg2632-64 calibrates its clock through ACPI
    kg44 = _run_sh("kg44-64", TABLE["kg44-64"])
    assert "    -m 512 \\\n" in kg44
    assert kg44.count('otto.host=kg44-64 pci=noacpi debug_pagealloc=on" \\\n') == 1
    assert "exec qemu-system-i386 \\\n" in _run_sh("kg515-32-gcov", TABLE["kg515-32-gcov"])


def test_installed_assets_follow_the_word_size():
    assert installed_assets("kg515-32-gcov") == ["kg515-32-gcov.bzImage", "initramfs-32.cpio.gz"]
    assert [installed_name(a) for a in installed_assets("kg515-32")] == ["bzImage", "initramfs"]
    assert installed_assets("kg515-32") == ["kg515-32.bzImage", "initramfs-32.cpio.gz"]
    assert installed_assets("kg617-64-gcov")[1] == "initramfs-64.cpio.gz"
    for gid in guest_ids(load_guest_recipe()):
        assert not [a for a in installed_assets(gid) if a.endswith("-buildtree.tar.xz")], gid


def _cli(*args: str) -> "subprocess.CompletedProcess[str]":
    """The helper as test1 runs it: the system interpreter, isolated."""
    return subprocess.run(
        ["python3", "-I", kmodcov_guests.__file__, *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def test_the_cli_prints_and_refuses():
    place = ("203.0.113.65", "203.0.113.66", "kgeth-1", "2460")
    shown = _cli("run-sh", "kg2616-64", *place, "tcg")
    assert (shown.returncode, shown.stderr) == (0, "")
    assert shown.stdout == (_GOLDEN / "kg2616-64.sh").read_text()
    listed = _cli("installed-assets", "kg515-32-gcov")
    assert (listed.returncode, listed.stdout) == (
        0,
        "kg515-32-gcov.bzImage\tbzImage\ninitramfs-32.cpio.gz\tinitramfs\n",
    )
    assert "-accel kvm" in _cli("run-sh", "kg2616-64", *place, "kvm").stdout
    rows = _cli("test1-guests", "kg2616-64")
    assert (rows.returncode, rows.stdout) == (
        0,
        (
            "kg2616-64\t203.0.113.65\t203.0.113.66\tkgeth-1\t2460\n"
            "kg2616-64-plain\t203.0.113.193\t203.0.113.194\tkgeth-18\t2477\n"
        ),
    )
    assert len(_cli("test1-guests", "").stdout.splitlines()) == len(GUESTS)
    strange = _cli("test1-guests", "kg999-64")
    assert (strange.returncode, strange.stdout) == (1, "")
    assert "kg999-64 is not a kernel" in strange.stderr
    wrong = _cli("run-sh", "kg2616-64", *place)
    assert wrong.returncode == 2, "no accelerator is assumed"
    assert wrong.stderr.startswith("usage: kmodcov_guests.py asset|input <name> | ")
    unknown = _cli("run-sh", "kgX-64", *place, "tcg")
    assert unknown.returncode == 1
    assert unknown.stderr.startswith("kgX-64: ")


def test_the_script_restates_nothing_the_helper_knows():
    """A guest's id, its addresses, its assets and its machine are all asked of the helper."""
    text = _script()
    for gone in (
        "kg2616",
        "kg6",
        "203.0.113",
        "kgeth",
        "qemu-system-i386",
        "-m 256",
        "initramfs-64",
    ):
        assert gone not in text, gone


def test_a_guest_boots_with_the_smoke_machine_options():
    """The options the images were proven with, read from the smoke itself, in its order."""
    for gid, row in TABLE.items():
        text = _run_sh(gid, row)
        groups: "list[str]" = []
        for opt in machine_options(kernel_entry(load_guest_recipe(), gid)):
            if opt.startswith("-") or not groups:
                groups.append(opt)
            else:
                groups[-1] += f" {opt}"
        at = [text.find(f"    {g} \\\n") for g in groups]
        assert -1 not in at, dict(zip(groups, at, strict=True))
        assert at == sorted(at)


def test_the_console_log_keeps_every_boot_behind_a_marker():
    text = _run_sh("kg2616-64", TABLE["kg2616-64"])
    assert "logfile=/var/log/kmodcov-guests/kg2616-64.serial,logappend=on" in text
    marker = re.search(r'echo "(=== kmodcov-guest kg2616-64 boot [^"]*===)"', text)
    assert marker, "run.sh appends no boot marker to the console log"
    assert marker.group(1) == "=== kmodcov-guest kg2616-64 boot $(date -u +%Y-%m-%dT%H:%M:%SZ) ==="
    assert ">> /var/log/kmodcov-guests/kg2616-64.serial" in text


def test_the_template_unit_cannot_be_enabled():
    unit = _script().split("<<'EOF'\n[Unit]", 1)[1].split("\nEOF", 1)[0]
    assert "[Service]" in unit
    assert "[Install]" not in unit
    assert "WantedBy" not in unit


def test_the_tap_helper_refuses_a_device_that_is_not_vagrants_tap():
    body = _script()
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


def test_the_script_takes_every_hash_from_the_pin_file():
    """No second copy of a hash: the fetch helper reads and checks the pin file itself."""
    body = _script()
    assert "HELPER=$BED_ROOT/tests/_fixtures/kmodcov_guests.py" in body
    pins = json.loads((TESTS_ROOT / "_fixtures/kmodcov_guest_pins.json").read_text())
    assert not re.findall(r"[0-9a-f]{64}", body)
    assert "kg2616-32.bzImage" in pins["assets"]
    assert "initramfs-32.cpio.gz" in pins["assets"]
