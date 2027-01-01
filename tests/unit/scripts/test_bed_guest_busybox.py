"""scripts/bed/guests/busybox.sh: what the BusyBox guest script writes and when it restarts a guest.

The real script runs in a scratch root with the system commands stubbed (see
``_bed_guest_harness``), against the real image builder's own table and pin. The guards that
once compared the Vagrantfile's hand-written copy of the table with the builder's are replaced
by tests of the files the script writes from that table.
"""

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.build_busybox_guest_images import DROPBEAR_PIN, GUEST_TABLE, artifact_releases
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._bed_guest_harness import (
    BED_DIR,
    CRYPT_DEBS,
    KERNEL_DEB,
    MODULES_DEB,
    TARBALL,
    GuestBed,
    dropbear_tarball,
    exec_command,
    guest_files_dir,
    restarts,
    seed_directory,
)

pytestmark = pytest.mark.interpreter_agnostic

SCRIPT = CHECKOUT_ROOT / "scripts" / "bed" / "guests" / "busybox.sh"
UNITS = [f"busybox-qemu-{g.version}.service" for g in GUEST_TABLE]


def _new_bed(tmp_path: Path, **kwargs) -> GuestBed:
    """A scratch bed whose machine is a bed host: the scripts refuse any other."""
    found = GuestBed(tmp_path, **kwargs)
    hosts = found.checkout / "scripts" / "bed" / "hosts.json"
    if not hosts.exists():
        shutil.copy(CHECKOUT_ROOT / "scripts" / "bed" / "hosts.json", hosts)
    _set_machine_name(found, "test1")
    return found


def _set_machine_name(bed: GuestBed, name: str) -> None:
    stub = bed.stubs / "uname"
    stub.write_text(f"#!/bin/sh\necho {name}\n")
    stub.chmod(0o755)


@pytest.fixture
def bed(tmp_path: Path) -> GuestBed:
    found = _new_bed(tmp_path)
    found.seed()
    return found


def _written(bed: GuestBed) -> "dict[str, tuple[int, str]]":
    return bed.snapshot()


# --- the files it writes ------------------------------------------------------------------


def test_a_first_run_writes_every_guests_image_wrapper_and_unit(bed):
    install, start = bed.converge()
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)
    for guest in GUEST_TABLE:
        assert (bed.bed / f"initramfs-{guest.version}.cpio.gz").is_file()
        wrapper = bed.root / f"home/vagrant/run-busybox-qemu-{guest.version}.sh"
        assert wrapper.stat().st_mode & 0o777 == 0o755
        unit = bed.root / f"etc/systemd/system/busybox-qemu-{guest.version}.service"
        assert unit.stat().st_mode & 0o777 == 0o644
        assert (bed.state / "enabled" / unit.name).exists()


@pytest.mark.parametrize("guest", GUEST_TABLE, ids=lambda g: g.element)
def test_each_wrapper_runs_qemu_on_the_guests_own_tap_and_files(bed, guest):
    bed.converge()
    wrapper = (bed.root / f"home/vagrant/run-busybox-qemu-{guest.version}.sh").read_text()
    assert wrapper.startswith("#!/usr/bin/env bash\n")
    assert "\nset -euo pipefail\n" in wrapper
    console = (
        ["-serial", f"telnet:127.0.0.1:{guest.console_port},server,nowait"]
        if guest.console_port
        else []
    )
    assert exec_command(wrapper) == [
        "exec",
        "qemu-system-x86_64",
        "-m",
        "96",
        "-display",
        "none",
        "-parallel",
        "none",
        "-no-reboot",
        "-serial",
        "mon:stdio",
        *console,
        "-kernel",
        f"/{BED_DIR}/vmlinuz",
        "-initrd",
        f"/{BED_DIR}/initramfs-{guest.version}.cpio.gz",
        "-append",
        f"console=ttyS0 rdinit=/init panic=-1 otto.guest_ip={guest.ip}",
        "-nic",
        f"tap,model=e1000,script=no,downscript=no,ifname={guest.tap}",
    ]


def test_no_wrapper_gives_a_guest_user_mode_networking(bed):
    """Every ``-nic`` is a tap, and no slirp spelling survives: a guest handed two NICs
    configures whichever the kernel enumerates as eth0."""
    bed.converge()
    for guest in GUEST_TABLE:
        command = exec_command(
            (bed.root / f"home/vagrant/run-busybox-qemu-{guest.version}.sh").read_text()
        )
        nics = [command[i + 1] for i, word in enumerate(command) if word == "-nic"]
        assert len(nics) == 1, command
        assert nics[0].startswith("tap,"), command
        assert not {"-netdev", "-net"} & set(command), command
        assert not any("hostfwd" in word or "10.0.2." in word for word in command)


@pytest.mark.parametrize("guest", GUEST_TABLE, ids=lambda g: g.element)
def test_each_unit_makes_and_removes_its_own_tap_with_its_own_addresses(bed, guest):
    bed.converge()
    unit = (bed.root / f"etc/systemd/system/busybox-qemu-{guest.version}.service").read_text()
    lines = unit.splitlines()
    assert (
        f"ExecStartPre=+/bin/sh -c 'ip link del {guest.tap} 2>/dev/null; "
        f"ip tuntap add {guest.tap} mode tap user vagrant && ip link set {guest.tap} up && "
        f"ip addr add {guest.host_ip}/30 dev {guest.tap}'"
    ) in lines
    assert (
        f"ExecStopPost=+/bin/sh -c 'ip link set {guest.tap} down 2>/dev/null; "
        f"ip tuntap del {guest.tap} mode tap 2>/dev/null; true'"
    ) in lines
    assert f"ExecStart=/home/vagrant/run-busybox-qemu-{guest.version}.sh" in lines
    assert {"User=vagrant", "Restart=always", "RestartSec=2", "WantedBy=multi-user.target"} <= set(
        lines
    )
    description = next(line for line in lines if line.startswith("Description="))
    assert f"on {guest.tap} (telnet {guest.ip}:23" in description
    assert (f"ssh {guest.ip}:22" in description) == (guest.sshd == "dropbear")
    assert (f"console 127.0.0.1:{guest.console_port}" in description) == bool(guest.console_port)


def test_every_guest_is_enabled_and_no_other_unit_is(bed):
    bed.converge()
    assert sorted(path.name for path in (bed.state / "enabled").iterdir()) == sorted(UNITS)


# --- install writes and downloads; start is what touches a live guest -----------------------


def test_install_stops_starts_reloads_and_restarts_nothing(bed):
    install = bed.run_guest("install")
    assert install.returncode == 0, install.stderr
    live = [
        call
        for call in install.calls
        if re.match(r"systemctl (start|restart|stop|daemon-reload|reload)", call)
    ]
    assert live == []
    assert not (bed.state / "active").exists()


def test_start_is_where_every_guest_is_loaded_and_started(bed):
    bed.run_guest("install")
    start = bed.run_guest("start")
    assert start.returncode == 0, start.stderr
    assert "systemctl daemon-reload" in start.calls
    assert restarts(start) == UNITS
    assert start.calls.index("systemctl daemon-reload") < start.calls.index(
        f"systemctl restart {UNITS[0]}"
    )


def test_the_guest_script_has_the_roles_contract_and_installs_what_it_names(tmp_path):
    bed = _new_bed(tmp_path)  # unseeded: nothing is installed yet
    packages = bed.run_guest("packages")
    assert packages.returncode == 0
    wanted = (bed.state / "installed").read_text().split()
    assert {"qemu-system-x86", "zstd", "bzip2", "curl"} <= set(wanted)
    # the dropbear build's packages too, so that a prepared image finds nothing to fetch
    assert {"build-essential", "gcc-x86-64-linux-gnu", "libc6-dev-amd64-cross"} <= set(wanted)


# --- a second run writes nothing and restarts nothing --------------------------------------


def test_a_second_run_writes_no_file_and_restarts_no_guest(bed):
    bed.converge()
    before = _written(bed)
    install, start = bed.converge()
    assert (install.returncode, start.returncode) == (0, 0)
    assert _written(bed) == before
    assert restarts(start) == []
    assert not [call for call in start.calls if call.startswith("systemctl daemon-reload")]
    assert [c for c in install.calls if c.startswith(("curl", "apt-get download"))] == []


# --- only a changed or stopped guest is restarted -------------------------------------------


def test_only_the_guest_whose_image_changed_is_restarted(bed):
    bed.converge()
    install, start = bed.converge(FAKE_SALT_VERSION="1.28.1")
    assert (install.returncode, start.returncode) == (0, 0)
    assert restarts(start) == ["busybox-qemu-1.28.1.service"]


def test_only_the_guest_whose_unit_changed_is_restarted_after_a_reload(bed):
    bed.converge()
    _install, start = bed.converge(FAKE_TAP_SUFFIX="x")
    assert restarts(start) == [f"systemctl restart {UNITS[0]}".split()[-1]]
    assert "systemctl daemon-reload" in start.calls
    assert (
        f"ip link del {GUEST_TABLE[0].tap}x"
        in (bed.root / f"etc/systemd/system/{UNITS[0]}").read_text()
    )


@pytest.mark.parametrize("kind", ["unit", "wrapper"])
def test_start_restarts_a_guest_whose_unit_or_wrapper_differs_from_its_record_after_a_reload(
    bed, kind
):
    bed.converge()
    edited = {
        "unit": bed.root / f"etc/systemd/system/{UNITS[3]}",
        "wrapper": bed.root / "home/vagrant/run-busybox-qemu-1.31.0.sh",
    }[kind]
    edited.write_text(edited.read_text() + "# edited\n")
    start = bed.run_guest("start")
    assert restarts(start) == [UNITS[3]]
    assert "systemctl daemon-reload" in start.calls


def test_a_changed_kernel_restarts_every_guest(bed):
    bed.converge()
    (bed.bed / "vmlinuz").write_text("a newer kernel")
    start = bed.run_guest("start")
    assert restarts(start) == UNITS


def test_a_stopped_guest_is_restarted_and_the_others_are_left_alone(bed):
    bed.converge()
    bed.set_active(UNITS[2], False)
    start = bed.run_guest("start")
    assert restarts(start) == [UNITS[2]]


def test_a_guest_that_did_not_come_up_is_not_recorded_as_started(bed):
    bed.run_guest("install")
    (bed.state / "active").mkdir(exist_ok=True)
    start = bed.run_guest("start", restart_leaves_down=True)
    assert start.returncode == 1, "a guest left down is a failed provision"
    for unit in UNITS:
        assert f"{unit} is not active after its restart" in start.stderr
    assert not list(bed.bed.glob("started-*"))
    again = bed.run_guest("start")
    assert restarts(again) == UNITS


# --- an interrupted run is repaired by the next ---------------------------------------------

_IMAGE = ({"FAKE_SALT_VERSION": "1.28.1"}, "busybox-qemu-1.28.1.service")
_UNIT = ({"FAKE_TAP_SUFFIX": "x"}, "busybox-qemu-1.16.1.service")
_CUTS = [
    # the image is replaced, then the run stops before any file of a guest is written
    pytest.param(
        _IMAGE,
        "chown vagrant:vagrant {root}/home/vagrant/run-busybox-qemu-1.16.1.sh",
        id="image-then-cut-before-the-unit-files",
    ),
    pytest.param(_IMAGE, "systemctl daemon-reload", id="image-then-cut-at-the-reload"),
    pytest.param(
        _IMAGE, "systemctl restart busybox-qemu-1.28.1.service", id="image-then-cut-at-the-restart"
    ),
    # the wrapper and unit file are replaced, then the run stops before the restart
    pytest.param(
        _UNIT,
        "chown vagrant:vagrant {root}/home/vagrant/run-busybox-qemu-1.21.1.sh",
        id="unit-then-cut-after-its-files",
    ),
    pytest.param(_UNIT, "systemctl daemon-reload", id="unit-then-cut-at-the-reload"),
    pytest.param(
        _UNIT, "systemctl restart busybox-qemu-1.16.1.service", id="unit-then-cut-at-the-restart"
    ),
]


@pytest.mark.parametrize(("change", "cut"), _CUTS)
def test_a_run_cut_off_after_a_file_was_replaced_is_repaired_by_the_next(bed, change, cut):
    """The record of what a guest was last started with is written only once it is up, so
    whichever step a run is cut off at, the guest whose file was replaced still differs from its
    record and the next run restarts it."""
    env, changed_unit = change
    bed.converge()
    cut = cut.format(root=bed.root)
    install = bed.run_guest("install", kill_on=cut, **env)
    if install.returncode == 0:
        assert bed.run_guest("start", kill_on=cut, **env).returncode == -9, (
            "the cut was not reached"
        )
    else:
        assert install.returncode == -9, install.stderr
    install, start = bed.converge(**env)
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)
    assert restarts(start) == [changed_unit]
    settled = bed.converge(**env)
    assert restarts(settled[1]) == []


_RESTART_1161 = "systemctl restart busybox-qemu-1.16.1.service"


def test_a_failed_start_of_a_changed_unit_then_a_revert_reloads_before_restarting(bed):
    """The new unit was loaded and its restart failed; the change is then reverted. The hash
    equals the old record again, but systemd still holds the new unit: a reload must come first."""
    bed.converge()
    bed.run_guest("install", FAKE_TAP_SUFFIX="x")
    failed = bed.run_guest("start", fail_on=_RESTART_1161, FAKE_TAP_SUFFIX="x")
    assert failed.returncode != 0
    install, start = bed.converge()
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)
    assert "systemctl daemon-reload" in start.calls
    assert start.calls.index("systemctl daemon-reload") < start.calls.index(_RESTART_1161)


def test_a_start_cut_off_after_the_restart_then_a_revert_restarts_the_guest_again(bed):
    """The guest runs the changed files but the record was never rewritten; reverting makes the
    hash equal the old record, and the guest still has to be restarted onto the reverted files."""
    bed.converge()
    bed.run_guest("install", FAKE_TAP_SUFFIX="x")
    cut = bed.run_guest("start", kill_after=_RESTART_1161, FAKE_TAP_SUFFIX="x")
    assert cut.returncode == -9
    _install, start = bed.converge()
    assert restarts(start) == [UNITS[0]]
    assert "systemctl daemon-reload" in start.calls


def test_a_stopped_guest_is_restarted_from_freshly_loaded_units(bed):
    """Its hash matches its record, but the unit systemd holds may be older than the file."""
    bed.converge()
    bed.set_active(UNITS[2], False)
    start = bed.run_guest("start")
    assert "systemctl daemon-reload" in start.calls
    assert start.calls.index("systemctl daemon-reload") < start.calls.index(
        f"systemctl restart {UNITS[2]}"
    )


@pytest.mark.parametrize("gone", ["vmlinuz", "initramfs-1.28.1.cpio.gz"])
def test_start_refuses_a_missing_input_naming_it_before_any_restart_or_record(bed, gone):
    bed.converge()
    before = {path.name: path.read_text() for path in bed.bed.glob("started-*")}
    (bed.bed / gone).unlink()
    (bed.bed / "started-1.31.0").write_text("older")
    before["started-1.31.0"] = "older"
    run = bed.run_guest("start")
    assert run.returncode == 1
    assert gone in run.stderr
    assert [c for c in run.calls if c.startswith("systemctl")] == []
    assert {path.name: path.read_text() for path in bed.bed.glob("started-*")} == before


def test_the_image_is_built_as_vagrant_into_the_beds_cache_and_no_call_writes_bytecode(bed):
    install = bed.run_guest("install")
    assert install.returncode == 0, install.stderr
    builder = f"{bed.checkout}/scripts/build_busybox_guest_images.py"
    (built,) = [c for c in install.calls if c.startswith("sudo ")]
    assert built.startswith(f"sudo -u vagrant env OTTO_BUSYBOX_CACHE={bed.bed}/cache python3 -B ")
    assert f" {builder} --dest {bed.bed} " in built
    # all three import the checkout's modules: they must not leave bytecode in it
    for flag in ("--table --copies ", "--dropbear-pin"):
        assert f"python3 -B {builder} {flag}" in install.calls


def test_a_run_cut_off_between_two_restarts_restarts_only_the_rest(bed):
    bed.converge()
    bed.run_guest("install", FAKE_SALT_VERSION="1.28.1", FAKE_TAP_SUFFIX="x")
    cut = bed.run_guest(
        "start", kill_on="systemctl restart busybox-qemu-1.28.1.service", FAKE_TAP_SUFFIX="x"
    )
    assert cut.returncode == -9
    assert restarts(cut) == ["busybox-qemu-1.16.1.service", "busybox-qemu-1.28.1.service"]
    again = bed.run_guest("start", FAKE_TAP_SUFFIX="x")
    assert restarts(again) == ["busybox-qemu-1.28.1.service"]


# --- absent pins and a malformed table are refused before anything is written ---------------


@pytest.mark.parametrize(
    ("mode", "says"),
    [
        ("no-pin", "dropbear pin"),
        ("short-pin", "dropbear pin"),
        ("bad-checksum", "sha256"),
        ("empty-table", "guest table is empty"),
        ("short-row", "eight fields"),
    ],
)
def test_an_absent_or_malformed_pin_or_table_is_refused_and_nothing_is_written(
    tmp_path, mode, says
):
    bed = _new_bed(tmp_path)  # nothing seeded: a run that went on would download everything
    before = _written(bed)
    run = bed.run_guest("install", FAKE_BUILDER_MODE=mode)
    assert run.returncode == 1
    assert says in run.stderr
    assert _written(bed) == before
    assert [
        c for c in run.calls if c.startswith(("curl", "apt-get download", "make", "sudo"))
    ] == []


def test_start_refuses_a_malformed_table_without_touching_a_guest(bed):
    bed.converge()
    run = bed.run_guest("start", FAKE_BUILDER_MODE="short-row")
    assert run.returncode == 1
    assert [c for c in run.calls if c.startswith("systemctl")] == []


# --- the kernel ---------------------------------------------------------------------------


def test_a_missing_kernel_is_fetched_for_amd64_through_the_unqualified_version(tmp_path):
    bed = _new_bed(tmp_path)
    bed.seed(kernel=False)
    run = bed.run_guest("install")
    assert run.returncode == 0, run.stderr
    assert (
        "apt-get download linux-image-6.8.0-51-generic:amd64 linux-modules-6.8.0-51-generic:amd64"
        in run.calls
    )
    assert (bed.bed / "vmlinuz").read_text() == "kernel"
    assert (bed.bed / "e1000.ko").read_text() == "module"
    assert not list(bed.bed.glob("*.part"))
    assert run.calls.index("apt-get -o DPkg::Lock::Timeout=600 update") < next(
        i for i, c in enumerate(run.calls) if c.startswith("apt-get download")
    )


def test_a_present_kernel_is_not_fetched_again_and_the_lists_are_not_refreshed(bed):
    run = bed.run_guest("install")
    assert [c for c in run.calls if "apt-get" in c and "update" in c] == []
    assert [c for c in run.calls if c.startswith(("apt-cache", "apt-get download"))] == []


# --- the apt sources ----------------------------------------------------------------------


def test_on_an_arm64_host_amd64_is_a_foreign_arch_from_its_own_source(tmp_path):
    bed = _new_bed(tmp_path, arch="arm64")
    bed.seed()
    run = bed.run_guest("install")
    assert run.returncode == 0, run.stderr
    assert "dpkg --add-architecture amd64" in run.calls
    sources = bed.read("/etc/apt/sources.list.d/ubuntu.sources")
    assert sources.count("Architectures: arm64") == 1
    assert "Architectures: amd64" in bed.read("/etc/apt/sources.list.d/amd64-archive.sources")
    before = bed.snapshot()
    again = bed.run_guest("install")
    assert "dpkg --add-architecture amd64" not in again.calls
    assert bed.snapshot() == before, "a second run rewrites neither source"


def test_an_arm64_setup_left_by_an_earlier_run_is_undone_on_an_amd64_host(tmp_path):
    bed = _new_bed(tmp_path)
    bed.seed()
    sources = bed.root / "etc/apt/sources.list.d"
    (sources / "ubuntu.sources").write_text("Types: deb\nComponents: main\nArchitectures: arm64\n")
    (sources / "amd64-archive.sources").write_text("Architectures: amd64\n")
    run = bed.run_guest("install")
    assert run.returncode == 0
    assert "Architectures" not in (sources / "ubuntu.sources").read_text()
    assert not (sources / "amd64-archive.sources").exists()


# --- dropbear -----------------------------------------------------------------------------


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_dropbear_is_built_from_the_pinned_tarball_once_and_its_key_is_minted_once(tmp_path):
    bed = _new_bed(tmp_path)
    bed.seed(dropbear=False)
    pin = {"FAKE_PIN_SHA256": _sha(dropbear_tarball())}
    run = bed.run_guest("install", **pin)
    assert run.returncode == 0, run.stderr
    part = f"{bed.bed}/cache/dropbear-{DROPBEAR_PIN.version}.tar.bz2.part"
    assert f"curl -fsSL -o {part} {DROPBEAR_PIN.url}" in run.calls
    assert (bed.bed / "dropbear").is_file()
    assert (bed.bed / "dropbear_rsa_host_key").is_file()
    assert not list(bed.bed.glob("*.part"))
    key = (bed.bed / "dropbear_rsa_host_key").read_text()
    # the cache directory is made for vagrant, who writes into it later
    assert f"install -d -o vagrant -g vagrant {bed.bed}/cache" in run.calls
    # a second run builds nothing; with the daemon gone and the key kept, the key survives a rebuild
    again = bed.run_guest("install", **pin)
    assert [c for c in again.calls if c.startswith(("make", "curl"))] == []
    (bed.bed / "dropbear").unlink()
    (bed.bed / "dropbear_rsa_host_key").write_text("the key a guest already presented")
    rebuilt = bed.run_guest("install", **pin)
    assert [c for c in rebuilt.calls if c.startswith("curl")] == [], "the tarball is kept"
    assert (bed.bed / "dropbear").is_file()
    assert (bed.bed / "dropbear_rsa_host_key").read_text() == "the key a guest already presented"
    assert key != "the key a guest already presented"


def test_a_tarball_that_misses_its_checksum_is_refused_removed_and_nothing_is_built(tmp_path):
    bed = _new_bed(tmp_path)
    bed.seed(dropbear=False)
    run = bed.run_guest("install", FAKE_PIN_SHA256="0" * 64)
    assert run.returncode == 1
    assert "pinned checksum" in run.stderr
    assert not list((bed.bed / "cache").glob("*.bz2*"))
    assert not (bed.bed / "dropbear").exists()
    assert [c for c in run.calls if c.startswith(("make", "sudo"))] == []


def test_a_downloaded_tarball_is_only_ever_named_by_the_pins_version_and_url(tmp_path):
    text = SCRIPT.read_text()
    assert not re.search(r"\b[0-9a-f]{64}\b", text), "the pin's checksum is restated"
    assert not re.search(r"dropbear-\d{4}\.\d+", text), "the pin's version is restated"
    assert "matt.ucc.asn.au" not in text, "the pin's url is restated"


def test_the_script_restates_no_guest_of_the_table():
    text = SCRIPT.read_text()
    for guest in GUEST_TABLE:
        for value in (guest.version, guest.element, guest.ip, guest.host_ip, guest.tap):
            assert value not in text, f"{value} of the guest table is restated in busybox.sh"


# --- the script is the provisioner --------------------------------------------------------


def test_the_script_parses_and_its_install_verb_never_starts_a_guest():
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)
    text = SCRIPT.read_text()
    install = text[text.index("role_install()") : text.index("role_start()")]
    for word in ("systemctl start", "systemctl restart", "systemctl daemon-reload", "bed_up"):
        assert word not in install


# --- a machine that is not a bed host is refused -------------------------------------------


@pytest.mark.parametrize("verb", ["install", "start"])
@pytest.mark.parametrize("name", ["otto", "otto.dev", "", "nobody"])
def test_install_and_start_refuse_a_machine_that_is_not_a_bed_host_before_changing_anything(
    tmp_path, verb, name
):
    bed = _new_bed(tmp_path)
    bed.seed()
    _set_machine_name(bed, name)
    before = bed.snapshot()
    run = bed.run_guest(verb)
    assert run.returncode == 1
    assert "not a host of the bed" in run.stderr
    assert bed.snapshot() == before
    assert run.calls == []


@pytest.mark.parametrize("name", ["buildkitsandbox", "otto", ""])
def test_packages_runs_on_any_machine_because_an_image_build_runs_it(tmp_path, name):
    bed = _new_bed(tmp_path)
    _set_machine_name(bed, name)
    run = bed.run_guest("packages")
    assert run.returncode == 0, run.stderr
    assert "not a host of the bed" not in run.stderr


# --- the kernel and its module are one publication -----------------------------------------


def test_a_run_cut_off_between_the_kernel_and_module_moves_fetches_both_the_next_time(tmp_path):
    """The module of another kernel is in place and the kernel is missing: a cut after the
    kernel's move must not leave a pair that both exist and do not belong together."""
    bed = _new_bed(tmp_path)
    bed.seed(kernel=False)
    (bed.bed / "e1000.ko").write_text("the module of another kernel")
    mv = bed.stubs / "mv"
    mv.write_text(
        '#!/bin/sh\necho "mv $*" >> "$STUB_STATE/log"\n'
        'if [ "mv $*" = "$STUB_KILL_ON" ]; then kill -9 $PPID; exit 1; fi\n'
        'exec /bin/mv "$@"\n'
    )
    mv.chmod(0o755)
    cut = bed.run_guest("install", kill_on=f"mv {bed.bed}/e1000.ko.part {bed.bed}/e1000.ko")
    assert cut.returncode != 0
    assert (bed.bed / "vmlinuz").exists(), "the kernel was moved before the cut"
    assert (bed.bed / "e1000.ko.part").exists(), "the module's move did not happen"
    assert not (bed.bed / "e1000.ko").exists(), "the old module went before the first move"
    again = bed.run_guest("install")
    assert again.returncode == 0, again.stderr
    assert (bed.bed / "vmlinuz").read_text() == "kernel"
    assert (bed.bed / "e1000.ko").read_text() == "module"


# --- every release has a pin before anything changes -----------------------------------------


def _pins_from(bed: GuestBed) -> None:
    """The stand-in builder reads the pins file named by FAKE_PINS."""
    path = bed.checkout / "scripts" / "build_busybox_guest_images.py"
    text = path.read_text()
    marker = "args = sys.argv[1:]"
    assert marker in text
    path.write_text(
        text.replace(
            marker,
            'if os.environ.get("FAKE_PINS"):\n'
            '    sys.modules["tests._fixtures.busybox"]._PINS = Path(os.environ["FAKE_PINS"])\n'
            + marker,
        )
    )


@pytest.mark.parametrize(
    "pins", [None, "{}", '{"busybox-1.28.1-x86_64": ""}'], ids=["no-file", "no-entry", "empty"]
)
def test_install_refuses_a_release_without_a_pin_before_changing_anything(tmp_path, pins):
    bed = _new_bed(tmp_path)  # nothing seeded: a run that went on would download everything
    _pins_from(bed)
    pins_file = tmp_path / "pins.json"
    if pins is not None:
        pins_file.write_text(pins)
    before = _written(bed)
    run = bed.run_guest("install", FAKE_PINS=str(pins_file))
    assert run.returncode == 1
    assert "no pin" in run.stderr
    assert _written(bed) == before
    assert [
        c for c in run.calls if c.startswith(("curl", "apt-get download", "make", "sudo"))
    ] == []


# --- the guest-files directory: a runner downloads nothing ----------------------------------

DOWNLOADS = ("curl", "apt-get download", "apt-cache")


def _seed_files() -> "dict[str, bytes]":
    """What a fill leaves for these guests: the debs, the tarball and one file per binary."""
    files = dict.fromkeys((KERNEL_DEB, MODULES_DEB, *CRYPT_DEBS), b"")
    files[TARBALL] = dropbear_tarball()
    files.update({release.filename: b"binary" for release in artifact_releases()})
    return files


def _seeded_bed(tmp_path: Path, files: "dict[str, bytes] | None" = None, **sums: str) -> GuestBed:
    """A first run's bed (no kernel, no dropbear, nothing built) with the directory beside it."""
    bed = _new_bed(tmp_path)
    bed.seed(kernel=False, dropbear=False)
    seed_directory(bed, _seed_files() if files is None else files, sums=sums)
    return bed


def _pin() -> "dict[str, str]":
    return {"FAKE_PIN_SHA256": _sha(dropbear_tarball())}


def _updates(run) -> "list[str]":
    return [c for c in run.calls if c.startswith("apt-get") and c.endswith(" update")]


def test_the_tarball_is_named_by_the_last_part_of_its_pin_url():
    assert DROPBEAR_PIN.url.rsplit("/", 1)[1] == TARBALL


def test_with_the_directory_install_makes_every_file_and_downloads_nothing(tmp_path):
    bed = _seeded_bed(tmp_path)
    run = bed.run_guest("install", **_pin())
    assert run.returncode == 0, run.stderr
    assert [c for c in run.calls if c.startswith(DOWNLOADS)] == []
    assert _updates(run) == []
    assert (bed.bed / "vmlinuz").read_text() == "kernel"
    assert (bed.bed / "e1000.ko").is_file()
    assert (bed.bed / "dropbear").is_file()
    assert (bed.bed / "dropbear_rsa_host_key").is_file()
    assert {path.name for path in (bed.bed / "cache").iterdir()} == {TARBALL}
    (built,) = [c for c in run.calls if c.startswith("sudo ")]
    assert built.endswith(f" --seed {bed.root / guest_files_dir().lstrip('/')}")
    assert all((bed.bed / f"initramfs-{g.version}.cpio.gz").is_file() for g in GUEST_TABLE)
    assert f"chown vagrant:vagrant {bed.bed}/cache/{TARBALL}" in run.calls


def test_with_the_directory_a_second_run_changes_nothing_and_restarts_nothing(tmp_path):
    bed = _seeded_bed(tmp_path)
    first = bed.run_guest("install", **_pin())
    assert first.returncode == 0, first.stderr
    assert bed.run_guest("start").returncode == 0
    before = _written(bed)
    install, start = bed.run_guest("install", **_pin()), bed.run_guest("start")
    assert (install.returncode, start.returncode) == (0, 0)
    assert _written(bed) == before
    assert restarts(start) == []
    assert [c for c in install.calls if c.startswith(DOWNLOADS)] == []


def test_without_the_directory_the_downloads_are_the_ones_it_always_made(tmp_path):
    bed = _new_bed(tmp_path)
    bed.seed(kernel=False, dropbear=False)
    run = bed.run_guest("install", **_pin())
    assert run.returncode == 0, run.stderr
    part = f"{bed.bed}/cache/{TARBALL}.part"
    assert [c for c in run.calls if c.startswith(("curl", "apt-get", "apt-cache"))] == [
        "apt-get -o DPkg::Lock::Timeout=600 update",
        "apt-cache depends linux-image-virtual:amd64",
        "apt-get download linux-image-6.8.0-51-generic:amd64 linux-modules-6.8.0-51-generic:amd64",
        f"curl -fsSL -o {part} {DROPBEAR_PIN.url}",
        "apt-get download libcrypt-dev:amd64 libcrypt1:amd64",
    ]


@pytest.mark.parametrize(
    ("missing", "says"),
    [
        (KERNEL_DEB, "linux-image-*_amd64.deb"),
        (MODULES_DEB, "linux-modules-6.8.0-51-generic_*_amd64.deb"),
        (CRYPT_DEBS[0], "libcrypt-dev_*_amd64.deb"),
        (CRYPT_DEBS[1], "libcrypt1_*_amd64.deb"),
        (TARBALL, f"has no {TARBALL}"),
        (artifact_releases()[2].filename, f"{artifact_releases()[2].filename} is missing from"),
    ],
)
def test_a_file_the_directory_lacks_fails_the_run_naming_it_and_downloads_nothing(
    tmp_path, missing, says
):
    files = {name: body for name, body in _seed_files().items() if name != missing}
    bed = _seeded_bed(tmp_path, files)
    run = bed.run_guest("install", **_pin())
    assert run.returncode != 0
    assert says in run.stderr
    assert [c for c in run.calls if c.startswith(DOWNLOADS)] == []
    assert _updates(run) == []


def test_two_kernels_in_the_directory_are_refused_not_chosen_between(tmp_path):
    files = {**_seed_files(), "linux-image-6.8.0-52-generic_1_amd64.deb": b""}
    run = _seeded_bed(tmp_path, files).run_guest("install", **_pin())
    assert run.returncode == 1
    assert "holds 2 files that match linux-image-*_amd64.deb" in run.stderr


def test_a_modules_deb_of_another_kernel_is_refused(tmp_path):
    files = _seed_files()
    files["linux-modules-6.8.0-52-generic_1_amd64.deb"] = files.pop(MODULES_DEB)
    run = _seeded_bed(tmp_path, files).run_guest("install", **_pin())
    assert run.returncode == 1
    assert "linux-modules-6.8.0-51-generic_*_amd64.deb" in run.stderr


def test_a_file_that_is_not_its_manifest_sum_is_refused_and_its_copy_removed(tmp_path):
    bed = _seeded_bed(tmp_path, **{TARBALL: "0" * 64})
    run = bed.run_guest("install", **_pin())
    assert run.returncode == 1
    assert "not the file its manifest records" in run.stderr
    assert not list((bed.bed / "cache").glob("*dropbear*"))
    assert not (bed.bed / "dropbear").exists()


def test_a_file_with_no_sum_in_the_manifest_is_refused(tmp_path):
    bed = _seeded_bed(tmp_path)
    manifest = bed.root / guest_files_dir().lstrip("/") / "manifest.sha256"
    manifest.write_text(
        "".join(line + "\n" for line in manifest.read_text().splitlines() if TARBALL not in line)
    )
    run = bed.run_guest("install", **_pin())
    assert run.returncode == 1
    assert f"has no sum for {TARBALL}" in run.stderr


def test_a_tarball_the_manifest_vouches_for_but_the_pin_does_not_is_still_refused(tmp_path):
    files = {**_seed_files(), TARBALL: b"another tarball"}
    bed = _seeded_bed(tmp_path, files)
    run = bed.run_guest("install", **_pin())
    assert run.returncode == 1
    assert "pinned checksum" in run.stderr
    assert not list((bed.bed / "cache").glob("*dropbear*"))


def test_fetch_downloads_what_install_would_into_the_directory_it_is_given(tmp_path):
    bed = _new_bed(tmp_path)
    bed.seed(kernel=False, dropbear=False)
    out = tmp_path / "out"
    run = bed.run_guest("fetch", str(out), **_pin())
    assert run.returncode == 0, run.stderr
    assert sorted(path.name for path in out.iterdir()) == sorted(
        [KERNEL_DEB, MODULES_DEB, *CRYPT_DEBS, TARBALL]
    )
    assert [c for c in run.calls if c.startswith(("curl", "apt-get", "apt-cache"))] == [
        "apt-get -o DPkg::Lock::Timeout=600 update",
        f"curl -fsSL -o {out}/{TARBALL}.part {DROPBEAR_PIN.url}",
        "apt-cache depends linux-image-virtual:amd64",
        "apt-get download linux-image-6.8.0-51-generic:amd64 linux-modules-6.8.0-51-generic:amd64",
        "apt-get download libcrypt-dev:amd64 libcrypt1:amd64",
    ]
    assert not (bed.bed / "vmlinuz").exists(), "fetch installs nothing"


def test_fetch_refuses_a_tarball_that_misses_its_pin_and_removes_it(tmp_path):
    bed = _new_bed(tmp_path)
    bed.seed(kernel=False, dropbear=False)
    out = tmp_path / "out"
    run = bed.run_guest("fetch", str(out), FAKE_PIN_SHA256="0" * 64)
    assert run.returncode == 1
    assert "pinned checksum" in run.stderr
    assert not (out / TARBALL).exists()


def test_fetch_runs_on_an_amd64_machine_only_and_needs_a_directory(tmp_path):
    arm = GuestBed(tmp_path / "arm", arch="arm64")
    arm.seed()
    run = arm.run_guest("fetch", str(tmp_path / "out"))
    assert run.returncode == 1
    assert "amd64 machine" in run.stderr
    bare = _new_bed(tmp_path / "bare")
    assert "usage: busybox.sh fetch DIR" in bare.run_guest("fetch").stderr


# --- copies and the accelerator -------------------------------------------------------------

_1350_EXEC = """\
set -euo pipefail
exec qemu-system-x86_64 \\
    -m 96 \\
    -display none \\
    -parallel none \\
    -no-reboot \\
    -serial mon:stdio \\
    -serial telnet:127.0.0.1:2450,server,nowait \\
    -kernel /home/vagrant/busybox-bed/vmlinuz \\
    -initrd /home/vagrant/busybox-bed/initramfs-1.35.0.cpio.gz \\
    -append "console=ttyS0 rdinit=/init panic=-1 otto.guest_ip=198.51.100.17" \\
    -nic tap,model=e1000,script=no,downscript=no,ifname=bbeth-1350
"""

_1350_UNIT = """\
[Unit]
Description=BusyBox 1.35.0 bed guest under QEMU on bbeth-1350 (telnet 198.51.100.17:23, ssh \
198.51.100.17:22, console 127.0.0.1:2450)
After=network.target

[Service]
Type=simple
User=vagrant
ExecStartPre=+/bin/sh -c 'ip link del bbeth-1350 2>/dev/null; ip tuntap add bbeth-1350 mode tap \
user vagrant && ip link set bbeth-1350 up && ip addr add 198.51.100.18/30 dev bbeth-1350'
ExecStart=/home/vagrant/run-busybox-qemu-1.35.0.sh
ExecStopPost=+/bin/sh -c 'ip link set bbeth-1350 down 2>/dev/null; ip tuntap del bbeth-1350 mode \
tap 2>/dev/null; true'
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
"""

COPY_KEYS = ["1.35.0", "1.35.0-2", "1.35.0-3"]


def _wrapper(bed: GuestBed, key: str) -> str:
    return (bed.root / f"home/vagrant/run-busybox-qemu-{key}.sh").read_text()


@pytest.mark.parametrize("env", [{}, {"BED_ACCEL": "tcg"}, {"BED_COPIES": ""}], ids=str)
def test_without_copies_or_kvm_the_files_are_what_they_were_but_for_the_address(bed, env):
    bed.converge(**env)
    wrapper = _wrapper(bed, "1.35.0")
    assert wrapper[wrapper.index("set -euo pipefail") :] == _1350_EXEC
    unit = (bed.root / "etc/systemd/system/busybox-qemu-1.35.0.service").read_text()
    assert unit == _1350_UNIT
    written = sorted(p.name for p in (bed.root / "etc/systemd/system").glob("busybox-*"))
    assert written == sorted(UNITS)
    assert not [c for c in bed._calls() if c.startswith(("usermod", "groupadd"))]


def test_each_copy_has_its_own_unit_wrapper_and_record_and_one_image(bed):
    install, start = bed.converge(BED_COPIES="bb1350=3")
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)
    assert sorted(restarts(start)) == sorted(
        [*UNITS, "busybox-qemu-1.35.0-2.service", "busybox-qemu-1.35.0-3.service"]
    )
    images = sorted(p.name for p in bed.bed.glob("initramfs-*.cpio.gz"))
    assert images == sorted(f"initramfs-{g.version}.cpio.gz" for g in GUEST_TABLE)
    for key, ip, port, tap in [
        ("1.35.0-2", "198.51.100.109", 2451, "bbeth-1350-2"),
        ("1.35.0-3", "198.51.100.113", 2452, "bbeth-1350-3"),
    ]:
        command = exec_command(_wrapper(bed, key))
        assert f"telnet:127.0.0.1:{port},server,nowait" in command
        assert f"/{BED_DIR}/initramfs-1.35.0.cpio.gz" in command
        assert f"console=ttyS0 rdinit=/init panic=-1 otto.guest_ip={ip}" in command
        assert command[-1].endswith(f"ifname={tap}")
        unit = (bed.root / f"etc/systemd/system/busybox-qemu-{key}.service").read_text()
        assert f"ExecStart=/home/vagrant/run-busybox-qemu-{key}.sh\n" in unit
        assert (bed.bed / f"started-{key}").is_file()
    again = bed.run_guest("start", BED_COPIES="bb1350=3")
    assert (again.returncode, restarts(again)) == (0, []), again.stderr


def test_with_kvm_every_wrapper_asks_for_it_and_vagrant_joins_the_devices_group(bed):
    bed.kvm("join")
    install, start = bed.converge(BED_ACCEL="kvm", BED_COPIES="bb1350=3")
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)
    for key in [*(g.version for g in GUEST_TABLE), *COPY_KEYS]:
        command = exec_command(_wrapper(bed, key))
        assert command[command.index("-accel") + 1] == "kvm"
    assert "usermod -aG hostkvm vagrant" in install.calls


@pytest.mark.parametrize(
    ("mode", "said"),
    [(None, "does not exist"), ("never", "still cannot open"), ("busy", "not even by root")],
)
def test_with_kvm_and_no_usable_device_the_run_fails_and_writes_no_guest(bed, mode, said):
    bed.kvm(mode)
    run = bed.run_guest("install", BED_ACCEL="kvm")
    assert run.returncode == 1
    assert "BED_ACCEL=kvm but" in run.stderr
    assert said in run.stderr
    assert not list((bed.root / "home/vagrant").glob("run-busybox-*"))


def test_start_refuses_wrappers_written_for_the_other_accelerator(bed):
    bed.converge()
    bed.kvm("open")
    start = bed.run_guest("start", BED_ACCEL="kvm")
    assert start.returncode == 1
    assert "run install with the same BED_ACCEL" in start.stderr
    assert restarts(start) == []


def test_an_accelerator_that_is_neither_is_refused(bed):
    run = bed.run_guest("install", BED_ACCEL="hvf")
    assert run.returncode == 1
    assert "BED_ACCEL is 'hvf'" in run.stderr


def test_a_second_guest_with_copies_is_refused_before_anything_is_written(bed):
    run = bed.run_guest("install", BED_COPIES="bb1350=2,bb1161=2")
    assert run.returncode == 1
    assert "only one guest" in run.stderr
    assert not list((bed.root / "home/vagrant").glob("run-busybox-*"))
