"""scripts/bed/guests/zephyr.sh: what the Zephyr guest script writes, refuses and restarts.

The real script runs in a scratch root with the system commands stubbed (see
``_zephyr_guest_harness``), against the real table, reader and build script: whether a firmware
directory is complete is ``zephyr_build.sh verify``'s answer, and the guests, ports, addresses and
TAPs are the table's. The guards that once compared the Vagrantfile's four hand-written tables with
the table are replaced by tests of the files the script writes from it.
"""

import json
import re
import shutil
import subprocess

import pytest

from scripts.bed import hosts
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._bed_guest_harness import exec_command, restarts
from tests.unit.scripts._zephyr_guest_harness import (
    ARM,
    GUESTS,
    INSTALL_ROOT,
    PACKAGES,
    TABLE,
    X86,
    ZephyrGuestBed,
)

pytestmark = pytest.mark.interpreter_agnostic

SCRIPT = CHECKOUT_ROOT / "scripts" / "bed" / "guests" / "zephyr.sh"
UNITS = [f"zephyr-qemu-{g['unit']}.service" for g in GUESTS]
X86_UNITS = [f"zephyr-qemu-{g['unit']}.service" for g in X86]
ARM_UNITS = [f"zephyr-qemu-{g['unit']}.service" for g in ARM]
RELAYS = [f"zephyr-snmp-relay-{g['unit']}.service" for g in X86]
TFTP = "tftpd-hpa.service"
RESTART_LFS = "systemctl restart zephyr-qemu-v3_7_lfs.service"
FIRMWARE = f"/{INSTALL_ROOT}/firmware"


@pytest.fixture
def bed(tmp_path) -> ZephyrGuestBed:
    found = ZephyrGuestBed(tmp_path)
    found.prepare()
    return found


def _live(run) -> "list[str]":
    """What a run did to a live guest, a unit or a device."""
    pattern = r"(systemctl (start|restart|stop|disable|daemon-reload|reload)|ip (link del|tuntap))"
    return [call for call in run.calls if re.match(pattern, call)]


def _deleted_devices(*runs) -> "list[str]":
    calls = [call for run in runs for call in run.calls]
    return [call.split()[-1] for call in calls if call.startswith("ip link del")]


# --- the files it writes ------------------------------------------------------------------


def test_a_first_run_writes_every_wrapper_unit_relay_and_the_tftp_files_and_enables_the_units(bed):
    install, start = bed.converge()
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)
    for guest in GUESTS:
        assert bed.wrapper(guest["unit"]).stat().st_mode & 0o777 == 0o755
        assert bed.unit_file(guest["unit"]).stat().st_mode & 0o777 == 0o644
    for guest in X86:
        assert bed.relay_file(guest["unit"]).stat().st_mode & 0o777 == 0o644
    for guest in ARM:
        assert not bed.relay_file(guest["unit"]).exists()
    enabled = sorted(path.name for path in (bed.state / "enabled").iterdir())
    assert enabled == sorted([*UNITS, *RELAYS, "tftpd-hpa"])


@pytest.mark.parametrize("guest", X86, ids=lambda g: g["unit"])
def test_each_x86_wrapper_runs_the_pinned_sdk_qemu_on_the_guests_own_tap_and_firmware(bed, guest):
    bed.converge()
    wrapper = bed.wrapper(guest["unit"]).read_text()
    assert wrapper.startswith("#!/usr/bin/env bash\n")
    assert "\nset -euo pipefail\n" in wrapper
    assert exec_command(wrapper) == [
        "exec",
        bed.sdk_qemu_logical,
        "-m",
        "256",
        "-cpu",
        "qemu32,+nx,+pae",
        *guest["qemu_machine"],
        "-device",
        "isa-debug-exit,iobase=0xf4,iosize=0x04",
        "-no-reboot",
        "-nographic",
        "-chardev",
        "stdio,id=con,mux=on",
        "-serial",
        "chardev:con",
        "-mon",
        "chardev=con,mode=readline",
        "-nic",
        f"tap,model=e1000,script=no,downscript=no,ifname={guest['tap']}",
        "-kernel",
        f"{FIRMWARE}/{guest['unit']}.elf",
    ]


@pytest.mark.parametrize("guest", ARM, ids=lambda g: g["unit"])
def test_each_arm_wrapper_runs_the_distributions_qemu_with_its_console_and_protocol_ports(
    bed, guest
):
    bed.converge()
    wrapper = bed.wrapper(guest["unit"]).read_text()
    assert wrapper.startswith("#!/usr/bin/env bash\n")
    assert "\nset -euo pipefail\n" in wrapper
    protocol = (
        ["-serial", f"tcp:{guest['address']}:{guest['protocol_port']},server=on,wait=off"]
        if guest["protocol_port"]
        else []
    )
    assert exec_command(wrapper) == [
        "exec",
        str(bed.arm_qemu),
        *guest["qemu_machine"],
        "-display",
        "none",
        "-monitor",
        "none",
        "-serial",
        f"telnet:127.0.0.1:{guest['console_port']},server,nowait",
        *protocol,
        "-kernel",
        f"{FIRMWARE}/{guest['unit']}.elf",
    ]


def test_the_x86_guests_never_run_the_distributions_i386_qemu(bed):
    stub = bed.stubs / "qemu-system-i386"
    stub.write_text("#!/bin/sh\nexit 0\n")
    stub.chmod(0o755)
    bed.converge()
    for guest in X86:
        command = exec_command(bed.wrapper(guest["unit"]).read_text())
        assert command[1] == bed.sdk_qemu_logical
        assert str(stub) not in command


@pytest.mark.parametrize("guest", X86, ids=lambda g: g["unit"])
def test_each_x86_unit_makes_and_removes_its_own_tap_with_its_own_addresses(bed, guest):
    bed.converge()
    lines = bed.unit_file(guest["unit"]).read_text().splitlines()
    tap = guest["tap"]
    assert (
        f"ExecStartPre=+/bin/sh -c 'ip link del {tap} 2>/dev/null; "
        f"ip tuntap add {tap} mode tap user vagrant && ip link set {tap} up && "
        f"ip addr add {guest['host_ip']}/30 dev {tap}'"
    ) in lines
    assert (
        f"ExecStopPost=+/bin/sh -c 'ip link set {tap} down 2>/dev/null; "
        f"ip tuntap del {tap} mode tap 2>/dev/null; true'"
    ) in lines
    assert f"ExecStart=/{INSTALL_ROOT}/run-zephyr-qemu-{guest['unit']}.sh" in lines
    stated = {"User=vagrant", "Restart=on-failure", "RestartSec=2", "WantedBy=multi-user.target"}
    assert stated <= set(lines)
    assert f"Description=Zephyr shell sample ({guest['unit']}) under QEMU on {tap}" in lines


@pytest.mark.parametrize("guest", ARM, ids=lambda g: g["unit"])
def test_each_arm_unit_puts_its_loopback_alias_on_lo_and_makes_no_tap(bed, guest):
    bed.converge()
    text = bed.unit_file(guest["unit"]).read_text()
    lines = text.splitlines()
    assert (
        f"ExecStartPre=+/bin/sh -c 'ip addr add {guest['address']}/32 dev lo 2>/dev/null; true'"
    ) in lines
    assert f"ExecStart=/{INSTALL_ROOT}/run-zephyr-qemu-{guest['unit']}.sh" in lines
    assert "tuntap" not in text
    assert {"User=vagrant", "Restart=on-failure", "RestartSec=2"} <= set(lines)


@pytest.mark.parametrize("guest", X86, ids=lambda g: g["unit"])
def test_each_relay_forwards_its_port_on_the_hosts_own_address_to_the_guests_agent(bed, guest):
    bed.converge()
    bind = hosts.read_hosts()["host"]["test4"]["mgmt_ip"]
    port, address, unit = guest["snmp_relay_port"], guest["address"], guest["unit"]
    lines = bed.relay_file(unit).read_text().splitlines()
    assert (
        f"ExecStart=/usr/bin/socat -T15 UDP4-LISTEN:{port},bind={bind},fork,reuseaddr "
        f"UDP4:{address}:161"
    ) in lines
    assert f"After=zephyr-qemu-{unit}.service" in lines
    assert f"Requires=zephyr-qemu-{unit}.service" in lines
    assert f"Description=SNMP UDP relay for Zephyr {unit} ({bind}:{port} -> {address}:161)" in lines


def test_the_tftp_server_binds_the_tftp_guests_host_address_and_follows_its_unit(bed):
    bed.converge()
    tftp = TABLE["tftp"]
    (guest,) = [g for g in GUESTS if g["unit"] == tftp["unit"]]
    assert (
        f'TFTP_ADDRESS="{guest["host_ip"]}:{tftp["port"]}"'
        in bed.read("/etc/default/tftpd-hpa").splitlines()
    )
    override = bed.read("/etc/systemd/system/tftpd-hpa.service.d/override.conf").splitlines()
    assert f"After=zephyr-qemu-{guest['unit']}.service" in override
    assert f"Requires=zephyr-qemu-{guest['unit']}.service" in override
    assert (bed.root / "srv/tftp").stat().st_mode & 0o777 == 0o777


def test_the_script_restates_no_fact_of_the_table_or_the_hosts_file():
    text = SCRIPT.read_text()
    for guest in GUESTS:
        for field in ("tap", "host_ip", "address"):
            if guest[field]:
                assert guest[field] not in text, (guest["unit"], field)
        for field in ("console_port", "protocol_port", "snmp_relay_port"):
            if guest[field]:
                assert str(guest[field]) not in text, (guest["unit"], field)
    for tap in TABLE["retired_taps"]:
        assert tap not in text
    assert "192.0.2" not in text
    assert TABLE["groups"]["x86"]["qemu_sdk"] not in text, "the qemu pin is the table's"
    assert hosts.read_hosts()["host"]["test4"]["mgmt_ip"] not in text


# --- the firmware: complete as the build says, or refused before anything changes ------------


def _unlink_elf(bed, group, unit):
    (bed.firmware / f"{unit}.elf").unlink()


def _other_bytes(bed, group, unit):
    (bed.firmware / f"{unit}.elf").write_bytes(b"not what the build recorded\n")


def _other_inputs(bed, group, unit):
    overlay = "common/otto-overlay.conf" if group == "x86" else "configs/cov_an385/overlay.conf"
    with (bed.checkout / "tests/firmware/zephyr" / overlay).open("a") as handle:
        handle.write("# edited after the firmware was built\n")


def _no_manifest(bed, group, unit):
    (bed.firmware / f"{group}.manifest").unlink()


def _no_checksums(bed, group, unit):
    (bed.firmware / f"{group}.sha256").unlink()


_REFUSALS = [
    pytest.param("x86", _unlink_elf, "v3_7_lfs.elf is missing", id="x86-a-missing-elf"),
    pytest.param("arm", _unlink_elf, "cov44.elf is missing", id="arm-a-missing-elf"),
    pytest.param("x86", _other_bytes, "v3_7_lfs.elf is not the firmware", id="x86-wrong-checksum"),
    pytest.param("arm", _other_bytes, "cov44.elf is not the firmware", id="arm-wrong-checksum"),
    pytest.param("x86", _other_inputs, "built from other inputs", id="x86-another-checkouts"),
    pytest.param("arm", _other_inputs, "built from other inputs", id="arm-another-checkouts"),
    pytest.param("x86", _no_manifest, "x86.manifest is missing", id="x86-a-cut-off-build"),
    pytest.param("arm", _no_checksums, "arm.sha256 is missing", id="arm-no-checksums"),
]
_DAMAGED = {"x86": "v3_7_lfs", "arm": "cov44"}


@pytest.mark.parametrize("verb", ["install", "start"])
@pytest.mark.parametrize(("group", "damage", "says"), _REFUSALS)
def test_firmware_the_build_would_not_accept_is_refused_before_anything_changes(
    bed, verb, group, damage, says
):
    """A missing elf, a wrong checksum and a manifest that is not this checkout's are the build
    script's refusals; the install and the start name the group and the file, and touch nothing."""
    if verb == "start":
        bed.converge()
    damage(bed, group, _DAMAGED[group])
    before = bed.snapshot()
    run = bed.run_guest(verb, group)
    assert run.returncode == 1, run.stderr
    assert group in run.stderr
    assert says in run.stderr
    assert bed.snapshot() == before
    assert [c for c in run.calls if c.startswith(("systemctl", "apt-get", "chown", "ip "))] == []


def test_only_the_group_being_installed_is_held_to_its_firmware(bed):
    (bed.firmware / "cov.elf").unlink()
    assert bed.run_guest("install", "x86").returncode == 0
    assert bed.run_guest("install-guests", "x86").returncode == 0
    refused = bed.run_guest("install", "arm")
    assert refused.returncode == 1
    assert "cov.elf" in refused.stderr
    assert bed.run_guest("install").returncode == 1, "all seven are required of a whole run"


def test_a_given_firmware_directory_is_the_one_the_guests_are_written_for_and_started_from(bed):
    given = bed.root / INSTALL_ROOT / "artifact"
    bed.build_firmware(given, v3_7_lfs="given")
    shutil.rmtree(bed.firmware)
    args = ("--firmware", f"/{INSTALL_ROOT}/artifact")
    install = bed.run_guest("install", *args)
    assert install.returncode == 0, install.stderr
    for guest in GUESTS:
        command = exec_command(bed.wrapper(guest["unit"]).read_text())
        kernel = command[command.index("-kernel") + 1]
        assert kernel == f"/{INSTALL_ROOT}/artifact/{guest['unit']}.elf"
    start = bed.run_guest("start", *args)
    assert start.returncode == 0, start.stderr
    assert restarts(start) == [*UNITS, *RELAYS, TFTP]
    assert bed.run_guest("start").returncode == 1, "the default directory holds no firmware"
    bed.build_firmware(given, v3_7_lfs="given again")
    again = bed.run_guest("start", *args)
    assert restarts(again) == ["zephyr-qemu-v3_7_lfs.service"]


# --- the qemu ----------------------------------------------------------------------------


def test_a_missing_pinned_qemu_is_refused_naming_its_path_before_anything_is_written(tmp_path):
    bed = ZephyrGuestBed(tmp_path)
    bed.seed()
    bed.build_firmware()
    before = bed.snapshot()
    run = bed.run_guest("install", "x86")
    assert run.returncode == 1
    assert bed.sdk_qemu_logical in run.stderr
    assert "qemu-system-i386" in run.stderr
    assert bed.snapshot() == before
    assert bed.run_guest("install", "arm").returncode == 0, "the ARM guests need no SDK"


def test_a_start_whose_pinned_qemu_has_gone_is_refused_before_a_unit_is_touched(bed):
    bed.converge()
    bed.sdk_qemu.unlink()
    run = bed.run_guest("start", "x86")
    assert run.returncode == 1
    assert bed.sdk_qemu_logical in run.stderr
    assert [c for c in run.calls if c.startswith(("systemctl", "ip "))] == []


# --- one directory, one qemu: what start verifies is what the wrapper boots ------------------


def _two_complete_directories(bed):
    """The default directory and another, both complete and with other bytes."""
    bed.build_firmware(bed.root / INSTALL_ROOT / "other", v3_7_lfs="other")
    return f"/{INSTALL_ROOT}/other"


def _starts_nothing(bed, run, records):
    assert run.returncode == 1
    assert [c for c in run.calls if c.startswith(("systemctl", "ip ", "chown"))] == []
    assert bed.records() == records


def test_start_refuses_a_guest_whose_wrapper_boots_another_firmware_directory_than_its_own(bed):
    logical = _two_complete_directories(bed)
    assert bed.run_guest("install", "--firmware", logical).returncode == 0
    run = bed.run_guest("start")
    _starts_nothing(bed, run, {})
    assert logical in run.stderr
    assert FIRMWARE in run.stderr
    assert "start takes the firmware directory that install took" in run.stderr


def test_start_refuses_the_other_way_round_too(bed):
    logical = _two_complete_directories(bed)
    assert bed.run_guest("install").returncode == 0
    run = bed.run_guest("start", "--firmware", logical)
    _starts_nothing(bed, run, {})
    assert FIRMWARE in run.stderr
    assert logical in run.stderr


def test_start_refuses_a_wrapper_written_for_another_qemu_than_the_one_it_resolved(bed):
    bed.converge()
    wrapper = bed.wrapper("v3_7_lfs")
    wrapper.write_text(wrapper.read_text().replace(bed.sdk_qemu_logical, "/usr/bin/qemu-other"))
    records = bed.records()
    run = bed.run_guest("start", "x86")
    _starts_nothing(bed, run, records)
    assert bed.sdk_qemu_logical in run.stderr
    assert "run install again" in run.stderr


def test_the_given_firmware_directory_is_taken_by_both_verbs_alike(bed):
    logical = _two_complete_directories(bed)
    assert bed.run_guest("install", "--firmware", logical).returncode == 0
    assert bed.run_guest("start", "--firmware", logical).returncode == 0


# --- every refusal of a run comes before its first change, for all its parts together --------


def test_start_of_everything_refuses_a_missing_relay_unit_before_any_guest_is_restarted(bed):
    bed.converge()
    bed.relay_file("v4_4_lfs").unlink()
    bed.build_firmware(v3_7_lfs="new")
    records = bed.records()
    run = bed.run_guest("start")
    _starts_nothing(bed, run, records)
    assert "zephyr-snmp-relay-v4_4_lfs.service is missing" in run.stderr


def test_start_of_everything_refuses_a_missing_server_file_before_any_guest_is_restarted(bed):
    bed.converge()
    (bed.root / "etc/default/tftpd-hpa").unlink()
    bed.build_firmware(v3_7_lfs="new")
    records = bed.records()
    run = bed.run_guest("start")
    _starts_nothing(bed, run, records)


def test_install_of_everything_refuses_a_missing_sdk_qemu_before_apt_runs(tmp_path):
    bed = ZephyrGuestBed(tmp_path)
    bed.seed(packages="python3")  # the one package the reader needs before any check
    bed.build_firmware()
    before = bed.snapshot()
    run = bed.run_guest("install")
    assert run.returncode == 1
    assert bed.sdk_qemu_logical in run.stderr
    assert [c for c in run.calls if c.startswith(("apt-get", "apt ", "chown"))] == []
    assert bed.snapshot() == before


def test_install_of_everything_refuses_a_host_without_a_management_address_before_it_writes(bed):
    path = bed.checkout / "scripts/bed/hosts.json"
    data = json.loads(path.read_text())
    del data["host"]["test4"]["mgmt_ip"]
    path.write_text(json.dumps(data))
    before = bed.snapshot()
    run = bed.run_guest("install")
    assert run.returncode == 1
    assert "management address" in run.stderr
    assert bed.snapshot() == before


def test_the_distributions_qemu_is_checked_after_the_packages_that_bring_it_and_before_a_write(
    tmp_path,
):
    bed = ZephyrGuestBed(tmp_path)
    bed.seed(packages="python3 libpixman-1-0 libfdt1 socat tftpd-hpa")
    bed.stubs.joinpath("qemu-system-arm").unlink()
    bed.install_sdk_qemu()
    bed.build_firmware()
    before = bed.snapshot()
    run = bed.run_guest("install", "arm")
    assert run.returncode == 1
    assert "qemu-system-arm is not installed" in run.stderr
    assert bed.snapshot() == before


# --- a table row the script cannot read is refused ---------------------------------------------


def _edit_table(bed, mutate):
    path = bed.checkout / "scripts/bed/zephyr_guests.json"
    table = json.loads(path.read_text())
    mutate(table)
    path.write_text(json.dumps(table))


@pytest.mark.parametrize("verb", ["install", "start"])
def test_a_guest_named_like_a_relays_or_the_servers_record_is_refused(bed, verb):
    _edit_table(bed, lambda table: table["guests"][1].update(unit="tftp"))
    before = bed.snapshot()
    run = bed.run_guest(verb)
    assert run.returncode == 1
    assert "tftp" in run.stderr
    assert "record" in run.stderr
    assert bed.snapshot() == before


def test_a_guest_named_for_a_relay_is_refused(bed):
    _edit_table(bed, lambda table: table["guests"][1].update(unit="relay-x"))
    run = bed.run_guest("install")
    assert run.returncode == 1
    assert "relay-x" in run.stderr


def test_a_row_that_is_not_the_fields_the_script_reads_is_refused_naming_the_count(bed):
    _edit_table(bed, lambda table: table["guests"][0].update(board="mps2\tan385"))
    before = bed.snapshot()
    run = bed.run_guest("install")
    assert run.returncode == 1
    assert "is not 12 fields" in run.stderr
    assert bed.snapshot() == before


def test_a_net_guest_whose_group_pins_no_sdk_is_refused_not_given_the_arm_qemu(bed):
    """A reader that lets a group lose its pin must not make an x86 guest run qemu-system-arm."""
    _edit_table(bed, lambda table: table["groups"]["x86"].pop("qemu_sdk"))
    bed.build_firmware()
    before = bed.snapshot()
    run = bed.run_guest("install", "x86")
    assert run.returncode == 1
    assert "pins no SDK" in run.stderr
    assert bed.snapshot() == before


# --- install writes; start is what touches a live guest ------------------------------------


def test_install_stops_starts_reloads_and_restarts_nothing_and_deletes_no_device(bed):
    first = bed.run_guest("install")
    assert first.returncode == 0, first.stderr
    assert _live(first) == []
    assert not (bed.state / "active").exists()
    for name in [*(g["tap"] for g in X86), *TABLE["retired_taps"]]:
        bed.add_device(name)
    bed.run_guest("start")
    bed.build_firmware(v3_7_fat_ram="new")
    devices, records = bed.devices(), bed.records()
    legacy = bed.root / "etc/systemd/system/zephyr-qemu.service"
    legacy.write_text("the first layout's unit")
    again = bed.run_guest("install")
    assert again.returncode == 0, again.stderr
    assert _live(again) == []
    assert [c for c in again.calls if c.startswith("ip ")] == []
    assert (bed.devices(), bed.records()) == (devices, records)
    assert legacy.exists()


def test_start_is_where_every_guest_relay_and_the_server_is_loaded_and_started(bed):
    bed.run_guest("install")
    start = bed.run_guest("start")
    assert start.returncode == 0, start.stderr
    assert restarts(start) == [*UNITS, *RELAYS, TFTP]
    assert start.calls.index("systemctl daemon-reload") < start.calls.index(
        f"systemctl restart {UNITS[0]}"
    )
    expected = {f"started-{g['unit']}" for g in GUESTS}
    expected |= {f"started-relay-{g['unit']}" for g in X86} | {"started-tftp"}
    assert set(bed.records()) == expected


# --- a second run writes nothing, restarts nothing and deletes no device --------------------


def test_a_second_full_run_writes_nothing_restarts_nothing_and_deletes_no_device(bed):
    for name in [*(g["tap"] for g in X86), *TABLE["retired_taps"]]:
        bed.add_device(name)
    first = bed.converge()
    after_first = bed.devices()
    before = bed.snapshot()
    install, start = bed.converge()
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)
    assert bed.snapshot() == before
    assert restarts(start) == []
    assert not [c for c in start.calls if c.startswith("systemctl daemon-reload")]
    assert _deleted_devices(install, start) == []
    assert bed.devices() == after_first
    assert sorted(after_first) == sorted(g["tap"] for g in X86), (
        "the devices the first run kept are the live ones",
        _deleted_devices(*first),
    )
    assert [c for c in install.calls if c.startswith(("apt-get", "curl"))] == []


def test_the_clean_up_deletes_only_the_retired_devices_that_exist_and_never_a_live_one(bed):
    retired = TABLE["retired_taps"]
    present = [retired[0], retired[-1]]
    live = [g["tap"] for g in X86]
    for name in [*live, *present, "eth0"]:
        bed.add_device(name)
    install, start = bed.converge()
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)
    assert sorted(_deleted_devices(install, start)) == sorted(present)
    assert bed.devices() == sorted([*live, "eth0"])


def test_start_of_the_arm_group_cleans_up_no_device_and_no_legacy_unit(bed):
    bed.add_device(TABLE["retired_taps"][0])
    legacy = bed.root / "etc/systemd/system/zephyr-qemu.service"
    legacy.write_text("the first layout's unit")
    bed.run_guest("install", "arm")
    start = bed.run_guest("start", "arm")
    assert start.returncode == 0, start.stderr
    assert bed.devices() == [TABLE["retired_taps"][0]]
    assert legacy.exists()
    touched = ("ip ", "systemctl stop", "systemctl disable")
    assert [c for c in start.calls if c.startswith(touched)] == []


def test_the_first_layouts_single_unit_is_removed_by_start_and_not_by_install(bed):
    legacy = bed.root / "etc/systemd/system/zephyr-qemu.service"
    wrapper = bed.root / INSTALL_ROOT / "run-zephyr-qemu.sh"
    legacy.write_text("the first layout's unit")
    wrapper.write_text("its wrapper")
    install = bed.run_guest("install")
    assert install.returncode == 0, install.stderr
    assert legacy.exists()
    assert wrapper.exists()
    start = bed.run_guest("start")
    assert start.returncode == 0, start.stderr
    assert "systemctl stop zephyr-qemu.service" in start.calls
    assert "systemctl disable zephyr-qemu.service" in start.calls
    assert not legacy.exists()
    assert not wrapper.exists()
    again = bed.run_guest("start")
    assert [c for c in again.calls if "zephyr-qemu.service" in c] == []


# --- only a changed or stopped guest is restarted -------------------------------------------


def test_only_the_guest_whose_elf_changed_is_restarted(bed):
    bed.converge()
    bed.build_firmware(v3_7_lfs="new")
    install, start = bed.converge()
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)
    assert restarts(start) == ["zephyr-qemu-v3_7_lfs.service"]
    assert restarts(bed.converge()[1]) == []


@pytest.mark.parametrize("kind", ["unit", "wrapper"])
def test_a_guest_whose_unit_or_wrapper_differs_from_its_record_is_restarted_after_a_reload(
    bed, kind
):
    bed.converge()
    edited = {"unit": bed.unit_file("cov44"), "wrapper": bed.wrapper("cov44")}[kind]
    edited.write_text(edited.read_text() + "# edited\n")
    start = bed.run_guest("start")
    assert restarts(start) == ["zephyr-qemu-cov44.service"]
    assert "systemctl daemon-reload" in start.calls


def test_a_new_sdk_qemu_restarts_the_x86_guests_and_no_other(bed):
    bed.converge()
    bed.install_sdk_qemu("2")
    assert restarts(bed.run_guest("start")) == X86_UNITS


def test_a_new_distribution_qemu_restarts_the_arm_guests_and_no_other(bed):
    bed.converge()
    bed.set_arm_qemu("2")
    assert restarts(bed.run_guest("start")) == ARM_UNITS


def test_a_stopped_guest_is_restarted_from_freshly_loaded_units_and_the_others_are_left_alone(bed):
    bed.converge()
    bed.set_active("zephyr-qemu-cov44.service", False)
    start = bed.run_guest("start")
    assert restarts(start) == ["zephyr-qemu-cov44.service"]
    assert start.calls.index("systemctl daemon-reload") < start.calls.index(
        "systemctl restart zephyr-qemu-cov44.service"
    )


@pytest.mark.parametrize("unit", [*RELAYS, TFTP])
def test_a_stopped_relay_or_server_is_restarted_alone(bed, unit):
    bed.converge()
    bed.set_active(unit, False)
    assert restarts(bed.run_guest("start")) == [unit]


def test_a_changed_relay_unit_or_tftp_file_restarts_that_one_alone(bed):
    bed.converge()
    relay = bed.relay_file("v2_7_fat_ram")
    relay.write_text(relay.read_text() + "# edited\n")
    assert restarts(bed.run_guest("start")) == ["zephyr-snmp-relay-v2_7_fat_ram.service"]
    config = bed.root / "etc/default/tftpd-hpa"
    config.write_text(config.read_text() + "# edited\n")
    assert restarts(bed.run_guest("start")) == [TFTP]


# --- an interrupted run is repaired by the next ---------------------------------------------


@pytest.mark.parametrize(
    "cut",
    [
        pytest.param("systemctl daemon-reload", id="cut-at-the-reload"),
        pytest.param(RESTART_LFS, id="cut-at-the-restart"),
    ],
)
def test_a_start_cut_off_after_the_elf_was_replaced_is_repaired_by_the_next(bed, cut):
    bed.converge()
    bed.build_firmware(v3_7_lfs="new")
    assert bed.run_guest("install").returncode == 0
    assert bed.run_guest("start", kill_on=cut).returncode == -9, "the cut was not reached"
    install, start = bed.converge()
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)
    assert restarts(start) == ["zephyr-qemu-v3_7_lfs.service"]
    assert restarts(bed.converge()[1]) == []


def test_a_start_cut_off_after_the_restart_restarts_the_guest_again_even_if_the_elf_goes_back(bed):
    """The guest runs the new elf but the record was never rewritten; with the old elf put back
    the hash equals the old record, and the guest still has to be restarted onto it."""
    bed.converge()
    bed.build_firmware(v3_7_lfs="new")
    bed.run_guest("install")
    cut = bed.run_guest("start", kill_after=RESTART_LFS)
    assert cut.returncode == -9
    bed.build_firmware()
    _install, start = bed.converge()
    assert restarts(start) == ["zephyr-qemu-v3_7_lfs.service"]
    assert "systemctl daemon-reload" in start.calls


def test_a_failed_restart_then_a_revert_reloads_before_restarting(bed):
    """The new elf was loaded and its restart failed; the elf is then put back. The hash equals
    the old record again, but systemd may hold the failed state: a reload must come first."""
    bed.converge()
    bed.build_firmware(v3_7_lfs="new")
    bed.run_guest("install")
    failed = bed.run_guest("start", fail_on=RESTART_LFS)
    assert failed.returncode != 0
    bed.build_firmware()
    install, start = bed.converge()
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)
    assert start.calls.index("systemctl daemon-reload") < start.calls.index(RESTART_LFS)
    assert restarts(start) == ["zephyr-qemu-v3_7_lfs.service"]


def test_a_guest_that_did_not_come_up_is_not_recorded_as_started(bed):
    bed.run_guest("install")
    start = bed.run_guest("start", restart_leaves_down=True)
    assert start.returncode == 1, "a guest left down is a failed provision"
    for unit in [*UNITS, *RELAYS, TFTP]:
        assert f"{unit} is not active after its restart" in start.stderr
    assert restarts(start) == [*UNITS, *RELAYS, TFTP], "every part still ran"
    assert bed.records() == {}
    assert restarts(bed.run_guest("start")) == [*UNITS, *RELAYS, TFTP]


@pytest.mark.parametrize("gone", ["wrapper", "unit", "elf", "qemu"])
def test_start_refuses_a_missing_input_naming_it_before_any_unit_or_record_is_touched(bed, gone):
    bed.converge()
    target = {
        "wrapper": bed.wrapper("v2_7_fat_ram"),
        "unit": bed.unit_file("v2_7_fat_ram"),
        "elf": bed.firmware / "v2_7_fat_ram.elf",
        "qemu": bed.sdk_qemu,
    }[gone]
    target.unlink()
    records = bed.records()
    run = bed.run_guest("start", "x86")
    assert run.returncode == 1
    assert target.name in run.stderr
    assert [c for c in run.calls if c.startswith(("systemctl", "ip "))] == []
    assert bed.records() == records


def test_start_of_the_relays_refuses_a_missing_relay_unit_naming_it(bed):
    bed.converge()
    bed.relay_file("v4_4_lfs").unlink()
    run = bed.run_guest("start-relays")
    assert run.returncode == 1
    assert "zephyr-snmp-relay-v4_4_lfs.service is missing" in run.stderr
    assert [c for c in run.calls if c.startswith("systemctl")] == []


# --- the parts a Vagrant provisioner runs alone ----------------------------------------------


def test_install_guests_of_one_group_writes_that_groups_guests_alone(bed):
    run = bed.run_guest("install-guests", "x86")
    assert run.returncode == 0, run.stderr
    for guest in X86:
        assert bed.wrapper(guest["unit"]).exists()
        assert bed.unit_file(guest["unit"]).exists()
    for guest in ARM:
        assert not bed.wrapper(guest["unit"]).exists()
    assert not list((bed.root / "etc/systemd/system").glob("zephyr-snmp-relay-*"))
    assert not bed.exists("/etc/default/tftpd-hpa")


def test_start_guests_of_one_group_starts_that_groups_guests_alone(bed):
    bed.run_guest("install")
    start = bed.run_guest("start-guests", "arm")
    assert start.returncode == 0, start.stderr
    assert restarts(start) == ARM_UNITS
    assert set(bed.records()) == {f"started-{g['unit']}" for g in ARM}


def test_the_relays_and_the_server_have_their_own_parts(bed):
    assert bed.run_guest("install-relays").returncode == 0
    assert not bed.exists("/etc/default/tftpd-hpa")
    assert bed.relay_file("v3_7_lfs").exists()
    assert bed.run_guest("install-tftp").returncode == 0
    assert bed.exists("/etc/default/tftpd-hpa")
    bed.run_guest("install-guests")
    assert bed.run_guest("start-guests").returncode == 0
    assert restarts(bed.run_guest("start-relays")) == RELAYS
    assert restarts(bed.run_guest("start-tftp")) == [TFTP]


def test_the_server_is_not_installed_for_groups_that_do_not_hold_its_guest(bed):
    run = bed.run_guest("install-tftp", "arm")
    assert run.returncode == 0, run.stderr
    assert not bed.exists("/etc/default/tftpd-hpa")
    assert bed.run_guest("start-tftp", "arm").returncode == 0


def test_the_provisioners_parts_in_the_vagrantfiles_order_leave_what_the_whole_run_leaves(
    bed, tmp_path
):
    whole = ZephyrGuestBed(tmp_path / "whole")
    whole.prepare()
    parts = [
        ("install-guests", "x86"),
        ("start-guests", "x86"),
        ("install-guests", "arm"),
        ("start-guests", "arm"),
        ("install-relays",),
        ("start-relays",),
        ("install-tftp",),
        ("start-tftp",),
    ]
    restarted = []
    for part in parts:
        run = bed.run_guest(*part)
        assert run.returncode == 0, (part, run.stderr)
        restarted += restarts(run)
    _install, start = whole.converge()
    assert sorted(restarted) == sorted(restarts(start))
    assert sorted(bed.snapshot()) == sorted(whole.snapshot())
    for name in bed.snapshot():
        # the distribution's qemu sits where each scratch root's stubs are
        if name.endswith(tuple(f"run-zephyr-qemu-{g['unit']}.sh" for g in ARM)):
            continue
        if name.startswith(f"{INSTALL_ROOT}/zephyr-bed/started-") and any(
            f"started-{g['unit']}" in name for g in ARM
        ):
            continue
        assert bed.snapshot()[name][1] == whole.snapshot()[name][1], name


# --- the relays and the server require guests: they never start one unchecked -----------------


def _stop_the_lfs_guest(bed):
    bed.converge()
    bed.set_active("zephyr-qemu-v3_7_lfs.service", False)
    bed.set_active("zephyr-snmp-relay-v3_7_lfs.service", False)


@pytest.mark.parametrize("verb", ["start-relays", "start-tftp"])
def test_the_relays_and_the_server_are_not_started_while_a_guest_they_require_is_down(bed, verb):
    bed.converge()
    unit = f"zephyr-qemu-{TABLE['tftp']['unit']}.service" if verb == "start-tftp" else UNITS[1]
    bed.set_active(unit, False)
    bed.set_active("tftpd-hpa.service", False)
    bed.set_active(RELAYS[1], False)
    run = bed.run_guest(verb)
    assert run.returncode == 1
    assert unit in run.stderr
    assert "zephyr.sh start-guests x86" in run.stderr, "the command to run, with the group"
    assert [c for c in run.calls if c.startswith("systemctl") and "is-active" not in c] == []
    assert bed.started_by_requires() == []


@pytest.mark.parametrize(
    ("verb", "unit"),
    [
        ("start-relays", "zephyr-snmp-relay-v3_7_lfs.service"),
        ("start-tftp", "tftpd-hpa.service.d/override.conf"),
    ],
)
def test_a_relay_or_server_unit_that_requires_another_guest_than_the_tables_is_refused(
    bed, verb, unit
):
    """A table that changed since install: the installed unit would start the wrong guest."""
    bed.converge()
    path = bed.root / "etc/systemd/system" / unit
    path.write_text(path.read_text().replace("Requires=zephyr-qemu-", "Requires=zephyr-qemu-old-"))
    before = bed.snapshot()
    run = bed.run_guest(verb)
    assert run.returncode == 1
    assert "requires" in run.stderr
    assert "zephyr-qemu-old-" in run.stderr
    install = "install-relays" if verb == "start-relays" else "install-tftp"
    assert f"zephyr.sh {install}" in run.stderr
    assert [c for c in run.calls if c.startswith("systemctl") and "is-active" not in c] == []
    assert bed.snapshot() == before


@pytest.mark.parametrize(
    ("verb", "dropins"),
    [
        ("start-relays", "zephyr-snmp-relay-v3_7_lfs.service.d"),
        ("start-tftp", "tftpd-hpa.service.d"),
    ],
)
@pytest.mark.parametrize(
    "extra",
    [
        "Requires=zephyr-qemu-old.service",
        "Requires = a.target zephyr-qemu-old.service",
        "Requires=a.target \\\n  b.target \\\n  zephyr-qemu-old.service",
        "Requires=a.target \\\n# a comment\n  zephyr-qemu-old.service",
        "Wants=zephyr-qemu-old.service",
        "BindsTo=zephyr-qemu-old.service",
    ],
    ids=["plain", "spaced-with-others", "continued", "continued-over-a-comment", "wants", "binds"],
)
def test_an_extra_dropin_that_requires_another_guest_is_refused_before_it_is_started(
    bed, verb, dropins, extra
):
    bed.converge()
    directory = bed.root / "etc/systemd/system" / dropins
    directory.mkdir(exist_ok=True)
    (directory / "zz-extra.conf").write_text(f"[Unit]\n{extra}\n")
    for unit in (
        UNITS[1],
        TABLE["tftp"]["unit"] and f"zephyr-qemu-{TABLE['tftp']['unit']}.service",
    ):
        bed.set_active(unit, False)
    before = bed.snapshot()
    run = bed.run_guest(verb)
    assert run.returncode == 1
    assert "zephyr-qemu-old.service" in run.stderr
    assert " requires " in run.stderr, "refused for what it requires, not for a guest being down"
    assert [c for c in run.calls if c.startswith("systemctl") and "is-active" not in c] == []
    assert bed.started_by_requires() == []
    assert bed.snapshot() == before


def test_a_spaced_requires_naming_the_one_guest_is_accepted_and_a_changed_dropin_restarts(bed):
    bed.converge()
    path = bed.relay_file("v3_7_lfs")
    path.write_text(path.read_text().replace("Requires=", "Requires = "))
    run = bed.run_guest("start-relays")
    assert run.returncode == 0, run.stderr
    assert restarts(run) == [RELAYS[1]], "the unit's text changed"
    directory = bed.root / "etc/systemd/system/zephyr-snmp-relay-v3_7_lfs.service.d"
    directory.mkdir()
    (directory / "tuning.conf").write_text(
        "# not zephyr-qemu-old.service\n[Unit]\nAfter=zephyr-qemu-old.service\n"
    )
    again = bed.run_guest("start-relays")
    assert restarts(again) == [RELAYS[1]], "a drop-in is one of the unit's inputs"


def test_the_command_to_run_carries_the_firmware_directory_that_was_given(bed):
    other = f"/{INSTALL_ROOT}/other"
    bed.build_firmware(bed.root / INSTALL_ROOT / "other")
    assert bed.run_guest("install", "--firmware", other).returncode == 0
    assert bed.run_guest("start", "--firmware", other).returncode == 0
    bed.set_active(UNITS[1], False)
    run = bed.run_guest("start-relays", "--firmware", other)
    assert run.returncode == 1
    assert f"zephyr.sh start-guests x86 --firmware {other}" in run.stderr
    plain = bed.run_guest("start-relays")
    assert "start-guests x86" in plain.stderr
    assert "--firmware" not in plain.stderr.split("Run:")[1]


def test_the_unit_files_the_install_verbs_write_pass_the_requires_check(bed):
    bed.converge()
    assert bed.run_guest("start-relays").returncode == 0
    assert bed.run_guest("start-tftp").returncode == 0


def test_a_run_that_starts_the_guests_itself_may_start_the_relays_and_the_server(bed):
    _stop_the_lfs_guest(bed)
    run = bed.run_guest("start")
    assert run.returncode == 0, run.stderr
    assert "zephyr-qemu-v3_7_lfs.service" in restarts(run)
    assert "zephyr-snmp-relay-v3_7_lfs.service" in restarts(run)


def test_a_relay_whose_guest_is_up_is_started_alone(bed):
    bed.converge()
    bed.set_active(RELAYS[1], False)
    run = bed.run_guest("start-relays")
    assert run.returncode == 0, run.stderr
    assert restarts(run) == [RELAYS[1]]


# --- the firmware directory is written unquoted into a shell command ---------------------------


@pytest.mark.parametrize("path", ["fw builds", "fw'builds", "fw$x", "fw;x", "fw*", "fw\\x"])
@pytest.mark.parametrize("verb", ["install", "start"])
def test_a_firmware_directory_with_a_character_the_shell_would_read_is_refused(bed, verb, path):
    given = bed.root / INSTALL_ROOT / path
    bed.build_firmware(given)
    before = bed.snapshot()
    run = bed.run_guest(verb, "--firmware", f"/{INSTALL_ROOT}/{path}")
    assert run.returncode == 1
    assert "character outside" in run.stderr
    assert bed.snapshot() == before
    assert [c for c in run.calls if c.startswith(("systemctl", "apt-get", "chown", "ip "))] == []


def test_a_firmware_directory_of_plain_characters_is_taken(bed):
    plain = "fw_Builds-1.0+x"
    bed.build_firmware(bed.root / INSTALL_ROOT / plain)
    assert bed.run_guest("install", "--firmware", f"/{INSTALL_ROOT}/{plain}").returncode == 0


# --- only a bed host is changed ----------------------------------------------------------------

_EVERY_VERB = [
    ("install",),
    ("start",),
    ("install-guests", "x86"),
    ("install-relays",),
    ("install-tftp",),
    ("start-guests", "x86"),
    ("start-relays",),
    ("start-tftp",),
]


@pytest.mark.parametrize("verb", _EVERY_VERB, ids=lambda v: v[0])
def test_every_verb_that_changes_something_refuses_a_machine_that_is_not_a_bed_host(bed, verb):
    before = bed.snapshot()
    run = bed.run_guest(*verb, STUB_HOSTNAME="otto")
    assert run.returncode == 1
    assert "'otto' is not a host of the bed" in run.stderr
    assert run.calls == []
    assert bed.snapshot() == before


# --- the command line --------------------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [("",), ("nope",), ("install", "--firmware"), ("install", "--bogus"), ("start-nothing",)],
)
def test_a_bad_verb_or_option_is_a_usage_error_before_anything_is_touched(bed, args):
    before = bed.snapshot()
    run = bed.run_guest(*args)
    assert run.returncode == 2
    assert "usage:" in run.stderr
    assert bed.snapshot() == before
    assert run.calls == []


def test_an_unknown_group_is_refused_naming_it(bed):
    run = bed.run_guest("install", "mips")
    assert run.returncode == 2
    assert "mips" in run.stderr


# --- the packages -----------------------------------------------------------------------


@pytest.mark.parametrize("name", ["buildkitsandbox", "otto", ""])
def test_packages_runs_on_any_machine_because_an_image_build_runs_it(tmp_path, name):
    bare = ZephyrGuestBed(tmp_path)
    run = bare.run_guest("packages", STUB_HOSTNAME=name)
    assert run.returncode == 0, run.stderr
    assert "not a host of the bed" not in run.stderr


def test_packages_installs_what_every_part_needs_and_nothing_else(tmp_path):
    bare = ZephyrGuestBed(tmp_path)
    run = bare.run_guest("packages")
    assert run.returncode == 0, run.stderr
    assert set((bare.state / "installed").read_text().split()) == set(PACKAGES.split())
    assert [c for c in run.calls if c.startswith("systemctl")] == []


@pytest.mark.parametrize(
    ("verb", "group", "installed"),
    [
        ("install-relays", None, {"python3", "socat"}),
        ("install-tftp", None, {"python3", "tftpd-hpa"}),
        ("install-guests", "x86", {"python3", "qemu-system-arm", "libpixman-1-0", "libfdt1"}),
    ],
)
def test_each_part_installs_only_its_own_packages(tmp_path, verb, group, installed):
    bare = ZephyrGuestBed(tmp_path)
    bare.install_sdk_qemu()
    bare.build_firmware()
    run = bare.run_guest(verb, *([group] if group else []))
    assert run.returncode == 0, run.stderr
    assert set((bare.state / "installed").read_text().split()) == installed


def test_the_script_parses():
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)
