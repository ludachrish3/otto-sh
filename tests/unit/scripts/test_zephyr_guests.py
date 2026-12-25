"""scripts/bed/zephyr_guests.json and its reader: the one copy of the Zephyr guests' facts.

The table replaces the guest tables that the Vagrantfile spelled four times and the version map it
spelled twice. What the lab file states about a guest (address, ports, SNMP port, version) is held
equal to ``lab.jsonnet``'s rendering; the tables that still stand inline in the Vagrantfile until
the guest installer moves are held equal to the table, and those guards go with them.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.bed import hosts, zephyr_guests
from scripts.bed.zephyr_guests import RefusalError, TableError, read_table, run
from tests._fixtures.paths import CHECKOUT_ROOT, TECH1_GOLDEN

pytestmark = pytest.mark.interpreter_agnostic

READER = CHECKOUT_ROOT / "scripts" / "bed" / "zephyr_guests.py"
TABLE_FILE = CHECKOUT_ROOT / "scripts" / "bed" / "zephyr_guests.json"
FIRMWARE = CHECKOUT_ROOT / "tests" / "firmware" / "zephyr"


def _table() -> dict:
    return json.loads(TABLE_FILE.read_text())


def _guests() -> "list[dict]":
    return _table()["guests"]


def _lab_elements() -> "dict[str, dict]":
    golden = json.loads(TECH1_GOLDEN.read_text())
    return {e["name"]: e["hosts"][0] for e in golden["elements"] if e["name"].startswith("zephyr")}


def _vagrantfile() -> str:
    return (CHECKOUT_ROOT / "Vagrantfile").read_text()


def _provisioner(name: str) -> str:
    """The shell text of the zephyr VM's provisioner *name*, up to the next provisioner."""
    text = _vagrantfile()
    start = text.index(f'name: "{name}"')
    ends = [
        text.find(marker, start) for marker in ("zephyr.vm.provision", "provision_zephyr_build(")
    ]
    end = min((e for e in ends if e != -1), default=len(text))
    return text[start:end]


def _cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-B", str(READER), *args],
        capture_output=True,
        text=True,
        check=False,
        cwd="/",
    )


# --- the table's shape ----------------------------------------------------------------------


def test_the_table_holds_four_x86_and_three_arm_guests_each_once():
    guests = _guests()
    assert [g["group"] for g in guests].count("x86") == 4
    assert [g["group"] for g in guests].count("arm") == 3
    for field in ("element", "unit", "build_dir"):
        assert len({g[field] for g in guests}) == 7, field
    assert set(_table()["groups"]) == {"x86", "arm"}


def test_every_guest_has_the_same_fields():
    fields = {tuple(sorted(g)) for g in _guests()}
    assert len(fields) == 1, fields
    assert set(fields.pop()) == {
        "element",
        "unit",
        "group",
        "version",
        "board",
        "sample",
        "overlays",
        "build_dir",
        "tap",
        "host_ip",
        "address",
        "qemu_machine",
        "console_port",
        "protocol_port",
        "snmp_relay_port",
    }


def test_the_reader_returns_the_committed_table_unchanged():
    assert read_table() == _table()


# --- the table against the lab file --------------------------------------------------------


def test_the_guests_are_the_zephyr_elements_of_the_lab_file():
    assert {g["element"] for g in _guests()} == set(_lab_elements())


@pytest.mark.parametrize("guest", _guests(), ids=lambda g: g["element"])
def test_a_guest_has_the_address_ports_and_version_the_lab_file_states(guest):
    lab = _lab_elements()[guest["element"]]
    assert guest["address"] == lab["ip"]
    tag = _table()["versions"][guest["version"]]["tag"]
    assert lab["os_version"] == tag.lstrip("v").rsplit(".", 1)[0]
    if "snmp" in lab:
        assert guest["snmp_relay_port"] == lab["snmp"]["port"]
        assert lab["snmp"]["address"] == hosts.read_hosts()["host"]["test4"]["mgmt_ip"]
    if "console_options" in lab:
        assert guest["console_port"] == lab["console_options"]["port"]
        assert lab["console_options"]["server"] == "test4"
    else:
        assert guest["console_port"] is None


def test_the_lab_files_toolchains_are_the_sdks_of_the_guests_versions():
    versions = _table()["versions"]
    for guest in _guests():
        toolchain = _lab_elements()[guest["element"]].get("toolchain")
        if toolchain:
            sdk = versions[guest["version"]]["sdk"]
            assert f"/zephyr-sdk-{sdk}/" in toolchain["sysroot"], guest["element"]


def test_the_hop_journals_unit_table_is_the_tables_x86_units():
    text = (CHECKOUT_ROOT / "tests" / "integration" / "host" / "_hop_journal.py").read_text()
    named = set(re.findall(r'"zephyr-qemu-(\w+)\.service"', text))
    assert named == {g["unit"] for g in _guests() if g["group"] == "x86"}


# --- the table against the inline tables that stand until the installer moves ------------------


def test_the_x86_units_taps_and_host_addresses_are_the_zephyr_qemu_tables():
    inline = re.findall(r'"(\w+):(\w+):([\d.]+)"', _provisioner("zephyr-qemu"))
    assert inline, "the zephyr-qemu table is not found"
    x86 = [g for g in _guests() if g["group"] == "x86"]
    assert [(g["unit"], g["tap"], g["host_ip"]) for g in x86] == [
        (unit, f"zeth-{short}", host_ip) for unit, short, host_ip in inline
    ]


def test_the_x86_machine_flags_are_the_ones_the_wrapper_picks_by_version():
    text = _provisioner("zephyr-qemu")
    assert 'v2_7_*) machine_flags="-no-acpi"' in text
    assert '*)      machine_flags="-machine q35,acpi=off"' in text
    for guest in _guests():
        if guest["group"] == "x86":
            expected = ["-no-acpi"] if guest["version"] == "v2_7" else ["-machine", "q35,acpi=off"]
            assert guest["qemu_machine"] == expected, guest["unit"]


def test_the_relay_ports_and_device_addresses_are_the_snmp_relay_table():
    inline = re.findall(r'"(\w+):([\d.]+):(\d+)"', _provisioner("zephyr-snmp-relay"))
    assert inline
    x86 = [g for g in _guests() if g["group"] == "x86"]
    assert [(g["unit"], g["address"], g["snmp_relay_port"]) for g in x86] == [
        (unit, address, int(port)) for unit, address, port in inline
    ]


def test_the_arm_rows_are_the_cov_unit_table():
    section = _provisioner("zephyr-qemu-cov-unit")
    rows = re.search(r"<<'ARM_INSTANCES'\n(.*?)\nARM_INSTANCES\n", section, re.DOTALL)
    assert rows, "the ARM_INSTANCES table is not found"
    versions = _table()["versions"]
    expected = []
    for row in rows.group(1).splitlines():
        unit, version, sdk, board, build_dir, address, port, protocol, sample, overlay = row.split(
            "|"
        )
        assert versions[version]["sdk"] == sdk
        expected.append(
            (
                unit,
                version,
                board,
                build_dir,
                address,
                int(port),
                None if protocol == "-" else int(protocol),
                sample,
                [f"configs/{overlay}/overlay.conf"],
            )
        )
    arm = [g for g in _guests() if g["group"] == "arm"]
    assert [
        (
            g["unit"],
            g["version"],
            g["board"],
            f"{_table()['install_root']}/{g['build_dir']}",
            g["address"],
            g["console_port"],
            g["protocol_port"],
            f"{g['sample']}",
            g["overlays"],
        )
        for g in arm
    ] == [
        (unit, version, board, build_dir, address, port, protocol, sample, overlays)
        for unit, version, board, build_dir, address, port, protocol, sample, overlays in expected
    ]
    assert all(g["qemu_machine"] == ["-machine", "mps2-an385"] for g in arm)
    assert "-machine mps2-an385" in section


def test_the_x86_build_dirs_are_the_ones_the_unit_wrappers_boot_from():
    text = _provisioner("zephyr-qemu")
    assert "-kernel /home/vagrant/build/${cfg}/zephyr/zephyr.elf" in text
    for guest in _guests():
        if guest["group"] == "x86":
            assert guest["build_dir"] == f"build/{guest['unit']}"


def test_the_tftp_unit_and_address_are_the_fat_guests():
    tftp = _table()["tftp"]
    section = _provisioner("zephyr-tftp")
    (guest,) = [g for g in _guests() if g["unit"] == tftp["unit"]]
    assert f'TFTP_ADDRESS="{guest["host_ip"]}:{tftp["port"]}"' in section
    assert f"After=zephyr-qemu-{guest['unit']}.service" in section
    assert guest["element"] == "zephyr37_fat"


def test_the_retired_taps_are_what_the_clean_up_loop_names_less_the_live_ones():
    """The loop deletes four TAPs that a guest is running on; the table names only the retired."""
    loop = re.search(r"for iface in (.*?); do", _provisioner("zephyr-qemu"), re.DOTALL)
    assert loop
    named = loop.group(1).replace("\\", " ").split()
    live = {g["tap"] for g in _guests() if g["tap"]}
    assert live < set(named), "the inline loop no longer holds the live ones; this guard has lapsed"
    retired = _table()["retired_taps"]
    assert set(retired) == set(named) - live
    assert not set(retired) & live


# --- the overlays are what the build used to find by looking at the disk ---------------------


@pytest.mark.parametrize("guest", _guests(), ids=lambda g: g["unit"])
def test_the_listed_overlays_are_exactly_the_files_the_old_implicit_rule_picked(guest):
    """The build used to take the shared overlay, a per-version supplement if the file existed, the
    config's overlay, and a devicetree overlay if the config had one. The list states them, so a
    new supplement or devicetree overlay that nobody listed would be dropped silently: this
    fails."""
    if guest["group"] == "arm":
        assert guest["overlays"] == [f"configs/{guest['overlays'][0].split('/')[1]}/overlay.conf"]
        return
    config = f"configs/{guest['unit']}"
    expected = ["common/otto-overlay.conf"]
    supplement = f"common/otto-overlay-{guest['version']}.conf"
    if (FIRMWARE / supplement).is_file():
        expected.append(supplement)
    expected.append(f"{config}/overlay.conf")
    if (FIRMWARE / config / "app.overlay").is_file():
        expected.append(f"{config}/app.overlay")
    assert guest["overlays"] == expected


def test_every_listed_overlay_exists():
    for guest in _guests():
        for overlay in guest["overlays"]:
            assert (FIRMWARE / overlay).is_file(), (guest["unit"], overlay)


# --- the SDKs and the qemu pin ----------------------------------------------------------------


def test_every_versions_sdk_has_a_checksum_for_both_host_architectures():
    table = _table()
    for sdk in {row["sdk"] for row in table["versions"].values()}:
        for arch in ("linux-x86_64", "linux-aarch64"):
            assert re.fullmatch(r"[0-9a-f]{64}", table["sdks"][sdk][arch]["minimal"]), (sdk, arch)


def test_the_x86_qemu_is_pinned_to_one_sdk_that_x86_guests_use_and_has_a_hosttools_checksum():
    table = _table()
    pin = table["groups"]["x86"]["qemu_sdk"]
    assert pin == "0.16.8"
    used = {table["versions"][g["version"]]["sdk"] for g in _guests() if g["group"] == "x86"}
    assert pin in used
    for arch in ("linux-x86_64", "linux-aarch64"):
        assert re.fullmatch(r"[0-9a-f]{64}", table["sdks"][pin][arch]["hosttools"])


def test_the_dev_vms_sdks_are_the_tables_not_a_second_list():
    text = _vagrantfile()
    assert '["0.16.8", "1.0.1"]' not in text
    assert "v2_7|v2.7.6" not in text


# --- the reader ------------------------------------------------------------------------------


def _write_table(tmp_path: Path, mutate) -> Path:
    table = _table()
    mutate(table)
    path = tmp_path / "zephyr_guests.json"
    path.write_text(json.dumps(table))
    return path


def _drop_field(table):
    del table["guests"][0]["board"]


def _unknown_version(table):
    table["guests"][0]["version"] = "v9_9"


def _duplicate_unit(table):
    table["guests"][1]["unit"] = table["guests"][0]["unit"]


def _duplicate_tap(table):
    table["guests"][1]["tap"] = table["guests"][0]["tap"]


def _duplicate_port(table):
    table["guests"][1]["snmp_relay_port"] = table["guests"][0]["snmp_relay_port"]


def _unknown_group(table):
    table["guests"][0]["group"] = "mips"


def _unknown_sdk(table):
    table["versions"]["v3_7"]["sdk"] = "9.9.9"


def _bad_checksum(table):
    table["sdks"]["0.16.8"]["linux-x86_64"]["minimal"] = "abc"


def _qemu_pin_outside_the_sdks(table):
    table["groups"]["x86"]["qemu_sdk"] = "9.9.9"


def _unknown_tftp_unit(table):
    table["tftp"]["unit"] = "nope"


def _live_tap_retired(table):
    table["retired_taps"].append(table["guests"][0]["tap"])


def _group_without_a_guest(table):
    table["groups"]["mips"] = {
        "toolchain": "mips-zephyr-elf",
        "modules": ["tests/firmware/zephyr/ext_svc"],
    }


@pytest.mark.parametrize(
    ("mutate", "fragment"),
    [
        (_drop_field, "board"),
        (_unknown_version, "v9_9"),
        (_duplicate_unit, "unit"),
        (_duplicate_tap, "tap"),
        (_duplicate_port, "snmp_relay_port"),
        (_unknown_group, "mips"),
        (_unknown_sdk, "9.9.9"),
        (_bad_checksum, "abc"),
        (_qemu_pin_outside_the_sdks, "9.9.9"),
        (_unknown_tftp_unit, "nope"),
        (_live_tap_retired, "retired_taps"),
        (_group_without_a_guest, "mips"),
    ],
    ids=lambda v: v.__name__ if callable(v) else v,
)
def test_a_table_that_contradicts_itself_is_refused_naming_what(tmp_path, mutate, fragment):
    path = _write_table(tmp_path, mutate)
    with pytest.raises(TableError, match=fragment):
        read_table(path)


def test_a_file_that_is_not_json_is_refused(tmp_path):
    path = tmp_path / "zephyr_guests.json"
    path.write_text("{not json")
    with pytest.raises(TableError, match=r"zephyr_guests\.json"):
        read_table(path)


def test_the_guest_rows_print_one_tab_separated_line_each_in_the_tables_order():
    result = _cli("guests", "x86")
    assert result.returncode == 0, result.stderr
    rows = [line.split("\t") for line in result.stdout.splitlines()]
    x86 = [g for g in _guests() if g["group"] == "x86"]
    assert [row[:5] for row in rows] == [
        [g["unit"], g["version"], g["board"], g["sample"], g["build_dir"]] for g in x86
    ]
    both = _cli("guests", "x86", "arm").stdout.splitlines()
    assert [row.split("\t")[0] for row in both] == [g["unit"] for g in _guests()]
    assert _cli("guests").stdout.splitlines() == both, "no group names both"


def test_the_groups_print_in_the_tables_order():
    assert _cli("groups").stdout.splitlines() == list(_table()["groups"])


def test_the_version_rows_print_id_tag_and_sdk_in_the_tables_order():
    result = _cli("versions")
    assert result.returncode == 0, result.stderr
    assert [line.split("\t") for line in result.stdout.splitlines()] == [
        [key, row["tag"], row["sdk"]] for key, row in _table()["versions"].items()
    ]


def test_the_overlays_of_a_unit_print_as_absolute_paths_by_kind_in_order():
    result = _cli("overlays", "v3_7_lfs")
    assert result.returncode == 0, result.stderr
    assert [line.split("\t") for line in result.stdout.splitlines()] == [
        ["conf", str(FIRMWARE / "common/otto-overlay.conf")],
        ["conf", str(FIRMWARE / "common/otto-overlay-v3_7.conf")],
        ["conf", str(FIRMWARE / "configs/v3_7_lfs/overlay.conf")],
        ["dt", str(FIRMWARE / "configs/v3_7_lfs/app.overlay")],
    ]


def test_the_patches_of_a_version_print_in_name_order_and_a_version_with_none_prints_nothing():
    result = _cli("patches", "v3_7")
    names = [Path(line).name for line in result.stdout.splitlines()]
    assert names == sorted(p.name for p in (FIRMWARE / "patches").glob("v3_7-*.patch"))
    assert names, "the oracle: 3.7 has patches"
    empty = _cli("patches", "v4_4")
    assert (empty.returncode, empty.stdout) == (0, "")


def test_a_value_is_read_by_its_dotted_path_and_a_missing_one_is_refused_never_empty():
    assert _cli("get", "install_root").stdout == "/home/vagrant\n"
    assert _cli("get", "groups.x86.toolchain").stdout == "x86_64-zephyr-elf\n"
    missing = _cli("get", "groups.mips.toolchain")
    assert missing.returncode == 1
    assert "groups.mips.toolchain" in missing.stderr
    assert missing.stdout == ""


def test_an_sdk_checksum_is_read_by_sdk_host_and_kind():
    sdk = _table()["sdks"]["0.16.8"]
    result = _cli("sdk-sum", "0.16.8", "linux-aarch64", "minimal")
    assert result.stdout == sdk["linux-aarch64"]["minimal"] + "\n"
    bad = _cli("sdk-sum", "0.16.8", "linux-riscv", "minimal")
    assert bad.returncode == 1
    assert "linux-riscv" in bad.stderr


def test_an_unknown_command_or_group_exits_two_with_the_usage():
    assert _cli("nope").returncode == 2
    result = _cli("guests", "mips")
    assert result.returncode == 2
    assert "mips" in result.stderr


# --- the board of a group's guests for a version ---------------------------------------------


def test_the_board_of_a_groups_version_is_the_one_its_guests_are_built_for():
    boards = {(g["group"], g["version"]): g["board"] for g in _guests()}
    for version in ("v3_7", "v4_4"):
        result = _cli("board", "arm", version)
        assert result.returncode == 0, result.stderr
        assert result.stdout == boards["arm", version] + "\n"
    assert _cli("board", "arm", "v3_7").stdout != _cli("board", "arm", "v4_4").stdout, (
        "the oracle: 4.4 names its ARM board in the other spelling"
    )


def test_guests_of_one_version_on_one_board_make_that_board_the_answer():
    result = _cli("board", "x86", "v3_7")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "qemu_x86\n"


def test_a_version_the_group_has_no_guest_for_is_refused_naming_both():
    result = _cli("board", "arm", "v2_7")
    assert result.returncode == 1
    assert result.stdout == ""
    assert "arm" in result.stderr
    assert "v2_7" in result.stderr


def test_a_version_whose_guests_are_on_two_boards_is_refused_naming_them(monkeypatch):
    table = _table()
    extra = dict(next(g for g in table["guests"] if g["group"] == "arm" and g["version"] == "v3_7"))
    extra["board"] = "another_board"
    table["guests"].append(extra)
    monkeypatch.setattr(zephyr_guests, "read_table", lambda: table)
    with pytest.raises(RefusalError, match="another_board") as raised:
        run(["board", "arm", "v3_7"])
    assert "mps2_an385" in str(raised.value)


def test_a_board_command_with_an_unknown_group_or_version_exits_with_a_reason():
    assert "mips" in _cli("board", "mips", "v3_7").stderr
    assert _cli("board", "mips", "v3_7").returncode == 2
    result = _cli("board", "arm", "v9_9")
    assert result.returncode == 1
    assert "v9_9" in result.stderr
    assert _cli("board", "arm").returncode == 2
