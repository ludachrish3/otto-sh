"""The old-kernel kmodcov guests' lab entries and their provisioner, with no bed.

``tests/_fixtures/lab_data/tech1/lab.jsonnet`` declares the twenty-eight QEMU guests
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

# id: (test1 side, guest side, TAP, console port) -- the one table both copies must equal.
TABLE = {
    "kg2616-64": ("203.0.113.65", "203.0.113.66", "kgeth-1", 2460),
    "kg2616-64-plain": ("203.0.113.193", "203.0.113.194", "kgeth-18", 2477),
    "kg2616-32": ("203.0.113.69", "203.0.113.70", "kgeth-2", 2461),
    "kg2616-32-plain": ("203.0.113.197", "203.0.113.198", "kgeth-19", 2478),
    "kg2625-64": ("203.0.113.73", "203.0.113.74", "kgeth-3", 2462),
    "kg2625-64-plain": ("203.0.113.201", "203.0.113.202", "kgeth-20", 2479),
    "kg2625-32": ("203.0.113.77", "203.0.113.78", "kgeth-4", 2463),
    "kg2625-32-plain": ("203.0.113.205", "203.0.113.206", "kgeth-21", 2480),
    "kg2632-64": ("203.0.113.81", "203.0.113.82", "kgeth-5", 2464),
    "kg2632-64-plain": ("203.0.113.209", "203.0.113.210", "kgeth-22", 2481),
    "kg313-64": ("203.0.113.129", "203.0.113.130", "kgeth-6", 2465),
    "kg313-64-gcov": ("203.0.113.133", "203.0.113.134", "kgeth-7", 2466),
    "kg313-64-plain": ("203.0.113.213", "203.0.113.214", "kgeth-23", 2482),
    "kg44-64": ("203.0.113.137", "203.0.113.138", "kgeth-8", 2467),
    "kg44-64-gcov": ("203.0.113.141", "203.0.113.142", "kgeth-9", 2468),
    "kg44-64-plain": ("203.0.113.217", "203.0.113.218", "kgeth-24", 2483),
    "kg54-64": ("203.0.113.145", "203.0.113.146", "kgeth-10", 2469),
    "kg54-64-gcov": ("203.0.113.149", "203.0.113.150", "kgeth-11", 2470),
    "kg54-64-plain": ("203.0.113.221", "203.0.113.222", "kgeth-25", 2484),
    "kg515-64": ("203.0.113.153", "203.0.113.154", "kgeth-12", 2471),
    "kg515-64-gcov": ("203.0.113.157", "203.0.113.158", "kgeth-13", 2472),
    "kg515-64-plain": ("203.0.113.225", "203.0.113.226", "kgeth-26", 2485),
    "kg515-32": ("203.0.113.161", "203.0.113.162", "kgeth-14", 2473),
    "kg515-32-gcov": ("203.0.113.165", "203.0.113.166", "kgeth-15", 2474),
    "kg515-32-plain": ("203.0.113.229", "203.0.113.230", "kgeth-27", 2486),
    "kg617-64": ("203.0.113.169", "203.0.113.170", "kgeth-16", 2475),
    "kg617-64-gcov": ("203.0.113.173", "203.0.113.174", "kgeth-17", 2476),
    "kg617-64-plain": ("203.0.113.233", "203.0.113.234", "kgeth-28", 2487),
}
FIVE = ("kg2616-64", "kg2616-32", "kg2625-64", "kg2625-32", "kg2632-64")

_BUILT_WITHOUT_32_BIT_TIME = {
    "kg515-32": "ci-assets-kmodcov-guests-2",
    "kg515-32-gcov": "ci-assets-kmodcov-guests-2",
    "kg515-32-plain": "ci-assets-kmodcov-guests-3",
}
"""The guests published without the 32-bit time calls, and the release holding that image."""

_PROVISIONER = re.compile(
    r'vm\.vm\.provision "shell", name: "kmodcov-guests".*?^\s*SHELL$', re.DOTALL | re.MULTILINE
)
_ENTRY = re.compile(r'"(kg\d{2,4}-\d{2}(?:-gcov|-plain)?):([\d.]+):([\d.]+):(kgeth-\d+):(\d+)"')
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


def _provisioner() -> str:
    match = _PROVISIONER.search((CHECKOUT_ROOT / "Vagrantfile").read_text())
    assert match, "the Vagrantfile has no provisioner named kmodcov-guests"
    return match.group(0)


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


def test_the_provisioner_table_is_the_lab_table():
    rows = _ENTRY.findall(_provisioner())
    recipe = load_guest_recipe()
    assert [r[0] for r in rows] == list(GUESTS)
    for gid, hop_ip, guest_ip, tap, port in rows:
        assert (hop_ip, guest_ip, tap, int(port)) == TABLE[gid]
        assert kernel_entry(recipe, gid)["arch"] in ("x86_64", "i386")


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
    return test1_run_sh(gid, hop_ip=hop_ip, guest_ip=guest_ip, tap=tap, port=port)


@pytest.mark.parametrize("gid", list(TABLE))
def test_run_sh_of_each_guest_is_its_golden(gid: str):
    assert _run_sh(gid, TABLE[gid]) == (_GOLDEN / f"{gid}.sh").read_text()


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
    shown = _cli("run-sh", "kg2616-64", "203.0.113.65", "203.0.113.66", "kgeth-1", "2460")
    assert (shown.returncode, shown.stderr) == (0, "")
    assert shown.stdout == (_GOLDEN / "kg2616-64.sh").read_text()
    listed = _cli("installed-assets", "kg515-32-gcov")
    assert (listed.returncode, listed.stdout) == (
        0,
        "kg515-32-gcov.bzImage\ninitramfs-32.cpio.gz\n",
    )
    wrong = _cli("run-sh", "kg2616-64")
    assert wrong.returncode == 2
    assert wrong.stderr.startswith("usage: kmodcov_guests.py asset|input <name> | ")
    unknown = _cli("run-sh", "kgX-64", "203.0.113.65", "203.0.113.66", "kgeth-1", "2460")
    assert unknown.returncode == 1
    assert unknown.stderr.startswith("kgX-64: ")


def test_the_provisioner_uses_the_helper_for_assets_and_run_sh():
    body = _provisioner()
    assert 'for asset in $(python3 -I "$FETCH" installed-assets "$id")' in body
    assert (
        'python3 -I "$FETCH" run-sh "$id" "$hip" "$gip" "$tap" "$port" > "$D/$id/run.sh.part"'
        in body
    )
    assert 'python3 -I "$FETCH" installed-assets "$id" > /dev/null' in body
    assert 'mv -f "$D/$id/run.sh.new" "$D/$id/run.sh"' in body
    repair = body.index('chown vagrant:vagrant "$D/$id/run.sh"')
    assert body.index('chmod 0755 "$D/$id/run.sh"') > repair > body.index("run.sh.new")
    for gone in ("exec qemu-system", "-m 256", "*-32) word=32"):
        assert gone not in body, gone
    assert "systemctl daemon-reload" in body
    assert "systemctl enable" not in body


def test_the_provisioner_boots_with_the_smoke_machine_options():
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
