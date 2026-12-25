"""scripts/bed/guests/busybox.sh: what the BusyBox guest script writes and when it restarts a guest.

The real script runs in a scratch root with the system commands stubbed (see
``_bed_guest_harness``), against the real image builder's own table and pin. The guards that
once compared the Vagrantfile's hand-written copy of the table with the builder's are replaced
by tests of the files the script writes from that table.
"""

import hashlib
import re
import shlex
import subprocess
from pathlib import Path

import pytest

from scripts.build_busybox_guest_images import DROPBEAR_PIN, GUEST_TABLE
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._bed_guest_harness import BED_DIR, GuestBed, dropbear_tarball

pytestmark = pytest.mark.interpreter_agnostic

SCRIPT = CHECKOUT_ROOT / "scripts" / "bed" / "guests" / "busybox.sh"
UNITS = [f"busybox-qemu-{g.version}.service" for g in GUEST_TABLE]


@pytest.fixture
def bed(tmp_path: Path) -> GuestBed:
    found = GuestBed(tmp_path)
    found.seed()
    return found


def _restarts(run) -> "list[str]":
    return [call.split()[-1] for call in run.calls if call.startswith("systemctl restart")]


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


def _exec_command(wrapper: str) -> "list[str]":
    """The wrapper's one command as the shell reads it: continuation lines joined."""
    code = "\n".join(
        line for line in wrapper.splitlines() if not line.startswith("#") and line.strip()
    )
    joined = code.replace("\\\n", " ")
    return shlex.split(joined.splitlines()[-1])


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
    assert _exec_command(wrapper) == [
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
        "console=ttyS0 rdinit=/init panic=-1",
        "-nic",
        f"tap,model=e1000,script=no,downscript=no,ifname={guest.tap}",
    ]


def test_no_wrapper_gives_a_guest_user_mode_networking(bed):
    """Every ``-nic`` is a tap, and no slirp spelling survives: a guest handed two NICs
    configures whichever the kernel enumerates as eth0."""
    bed.converge()
    for guest in GUEST_TABLE:
        command = _exec_command(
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
    assert _restarts(start) == UNITS
    assert start.calls.index("systemctl daemon-reload") < start.calls.index(
        f"systemctl restart {UNITS[0]}"
    )


def test_the_guest_script_has_the_roles_contract_and_installs_what_it_names(tmp_path):
    bed = GuestBed(tmp_path)  # unseeded: nothing is installed yet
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
    assert _restarts(start) == []
    assert not [call for call in start.calls if call.startswith("systemctl daemon-reload")]
    assert [c for c in install.calls if c.startswith(("curl", "apt-get download"))] == []


# --- only a changed or stopped guest is restarted -------------------------------------------


def test_only_the_guest_whose_image_changed_is_restarted(bed):
    bed.converge()
    install, start = bed.converge(FAKE_SALT_VERSION="1.28.1")
    assert (install.returncode, start.returncode) == (0, 0)
    assert _restarts(start) == ["busybox-qemu-1.28.1.service"]


def test_only_the_guest_whose_unit_changed_is_restarted_after_a_reload(bed):
    bed.converge()
    _install, start = bed.converge(FAKE_TAP_SUFFIX="x")
    assert _restarts(start) == [f"systemctl restart {UNITS[0]}".split()[-1]]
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
    assert _restarts(start) == [UNITS[3]]
    assert "systemctl daemon-reload" in start.calls


def test_a_changed_kernel_restarts_every_guest(bed):
    bed.converge()
    (bed.bed / "vmlinuz").write_text("a newer kernel")
    start = bed.run_guest("start")
    assert _restarts(start) == UNITS


def test_a_stopped_guest_is_restarted_and_the_others_are_left_alone(bed):
    bed.converge()
    bed.set_active(UNITS[2], False)
    start = bed.run_guest("start")
    assert _restarts(start) == [UNITS[2]]


def test_a_guest_that_did_not_come_up_is_not_recorded_as_started(bed):
    bed.run_guest("install")
    (bed.state / "active").mkdir(exist_ok=True)
    # a systemctl whose restart leaves the unit down
    stub = bed.stubs / "systemctl"
    stub.write_text(stub.read_text().replace("start | restart)", "start)"))
    start = bed.run_guest("start")
    assert start.returncode == 0
    assert not list(bed.bed.glob("started-*"))
    again = bed.run_guest("start")
    assert _restarts(again) == UNITS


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
    assert _restarts(start) == [changed_unit]
    settled = bed.converge(**env)
    assert _restarts(settled[1]) == []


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
    assert _restarts(start) == [UNITS[0]]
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


def test_the_image_is_built_as_vagrant_into_the_beds_cache_and_the_readers_write_no_bytecode(bed):
    install = bed.run_guest("install")
    assert install.returncode == 0, install.stderr
    builder = f"{bed.checkout}/scripts/build_busybox_guest_images.py"
    (built,) = [c for c in install.calls if c.startswith("sudo ")]
    assert built.startswith(f"sudo -u vagrant env OTTO_BUSYBOX_CACHE={bed.bed}/cache python3 ")
    assert f" {builder} --dest {bed.bed} " in built
    # run as root, these two import the checkout's modules: they must not leave bytecode in it
    for flag in ("--table", "--dropbear-pin"):
        assert f"python3 -B {builder} {flag}" in install.calls


def test_a_run_cut_off_between_two_restarts_restarts_only_the_rest(bed):
    bed.converge()
    bed.run_guest("install", FAKE_SALT_VERSION="1.28.1", FAKE_TAP_SUFFIX="x")
    cut = bed.run_guest(
        "start", kill_on="systemctl restart busybox-qemu-1.28.1.service", FAKE_TAP_SUFFIX="x"
    )
    assert cut.returncode == -9
    assert _restarts(cut) == ["busybox-qemu-1.16.1.service", "busybox-qemu-1.28.1.service"]
    again = bed.run_guest("start", FAKE_TAP_SUFFIX="x")
    assert _restarts(again) == ["busybox-qemu-1.28.1.service"]


# --- absent pins and a malformed table are refused before anything is written ---------------


@pytest.mark.parametrize(
    ("mode", "says"),
    [
        ("no-pin", "dropbear pin"),
        ("short-pin", "dropbear pin"),
        ("bad-checksum", "sha256"),
        ("empty-table", "guest table is empty"),
        ("short-row", "seven fields"),
    ],
)
def test_an_absent_or_malformed_pin_or_table_is_refused_and_nothing_is_written(
    tmp_path, mode, says
):
    bed = GuestBed(tmp_path)  # nothing seeded: a run that went on would download everything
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
    bed = GuestBed(tmp_path)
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
    bed = GuestBed(tmp_path, arch="arm64")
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
    bed = GuestBed(tmp_path)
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
    bed = GuestBed(tmp_path)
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
    bed = GuestBed(tmp_path)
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
