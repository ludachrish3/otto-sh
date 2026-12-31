"""scripts/bed/guests/ubuntu_modules.sh: the kernel-module guest of one bed host.

The real script runs in a scratch root with the system commands stubbed (see
``_chaos_guest_harness``, which also runs the reboot guest's script), against the real renderer
(with the cloud image's pin replaced by that of fake bytes). The sequence of refusals, seed, reseed
and restart is the one the reboot guest's script runs (``test_bed_guest_chaos.py`` drives it with
every cut-off); what is tested here is what this script adds: the guest it finds from the host's
key, the launcher it installs as the program of the unit, the accelerator it takes from the table,
and that nothing about the reboot guest or an installed test4 changes.
"""

import hashlib
import re
from pathlib import Path

import pytest

from scripts.render_chaos_guest_seed import (
    CHAOS_GUEST,
    GUESTS,
    IMAGES,
    machine_args,
    qemu_binary,
    render_meta_data,
    render_network_config,
    render_unit,
    render_user_data,
)
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._bed_guest_harness import restarts, seed_directory
from tests.unit.scripts._chaos_guest_harness import IMAGE_BYTES, LAUNCHER, ModuleGuestBed

pytestmark = pytest.mark.interpreter_agnostic

SCRIPT = CHECKOUT_ROOT / "scripts" / "bed" / "guests" / "ubuntu_modules.sh"
MODULE_GUESTS = [g for g in GUESTS.values() if g.launcher]
IMAGE = "ubuntu-24.04-server-cloudimg-amd64.img"
SEED_FILES = ("user-data", "meta-data", "network-config")


@pytest.fixture
def bed(tmp_path: Path) -> ModuleGuestBed:
    found = ModuleGuestBed(tmp_path)
    found.seed()
    return found


def _converged(bed: ModuleGuestBed, **env: str):
    install, start = bed.converge(**env)
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)
    return install, start


def _fingerprint(bed: ModuleGuestBed) -> str:
    files = [
        bed.program,
        bed.root / "etc/systemd/system" / bed.unit,
        *(bed.home / "seed" / name for name in SEED_FILES),
    ]
    return hashlib.sha256(b"".join(path.read_bytes() for path in files)).hexdigest()


# --- the guest of a host ------------------------------------------------------------------


def test_a_first_run_writes_the_guests_files_and_starts_it_once(bed):
    guest = bed.guest
    install, start = _converged(bed)
    assert bed.program.read_bytes() == (CHECKOUT_ROOT / LAUNCHER).read_bytes()
    assert bed.program.stat().st_mode & 0o777 == 0o755
    unit = bed.root / "etc/systemd/system" / bed.unit
    assert unit.read_text() == render_unit(guest, "amd64", "kvm")
    assert unit.stat().st_mode & 0o777 == 0o644
    assert (bed.state / "enabled" / bed.unit).exists()
    assert (bed.home / IMAGE).read_bytes() == IMAGE_BYTES
    seed = bed.home / "seed"
    assert (seed / "user-data").read_text() == render_user_data(guest, bed.host_key)
    assert (seed / "meta-data").read_text() == render_meta_data(guest)
    assert (seed / "network-config").read_text() == render_network_config(guest)
    assert (bed.home / "seed.iso").is_file()
    assert not (bed.home / f"{guest.element}.qcow2").exists(), "the unit makes the disk at a start"
    assert restarts(install) == []
    assert restarts(start) == [bed.unit]
    assert bed.record.read_text().strip() == _fingerprint(bed)


@pytest.mark.parametrize("guest", MODULE_GUESTS, ids=lambda g: g.element)
def test_each_hop_runs_the_guest_the_table_gives_it_and_no_other(tmp_path, guest):
    bed = ModuleGuestBed(tmp_path, hop=guest.hop)
    bed.seed()
    _converged(bed)
    assert bed.guest is guest
    assert bed.unit == guest.unit
    assert bed.exec_argv()[bed.exec_argv().index("--name") + 1] == guest.element
    others = [g.element for g in GUESTS.values() if g is not guest]
    for path in bed.tree():
        for element in others:
            assert element not in path, (path, "belongs to another guest")
    assert [
        c for c in bed.calls_matching(bed.run_guest("start"), "systemctl") if "chaos" in c
    ] == []


def test_the_unit_is_the_launcher_with_the_machine_of_the_hosts_architecture(tmp_path):
    for arch, qemu in (("amd64", "qemu-system-x86_64"), ("arm64", "qemu-system-aarch64")):
        bed = ModuleGuestBed(tmp_path / arch, arch=arch)
        bed.seed()
        _converged(bed)
        command = bed.exec_argv()
        assert command[:3] == ["/usr/bin/python3", "-B", bed.guest.wrapper]
        assert command[command.index("--") + 1 :] == [
            qemu_binary(arch),
            *machine_args(arch, None, bed.guest),
        ]
        assert command[command.index("--") + 1] == qemu
        assert command[command.index("--accel") + 1] == "kvm"


def test_a_change_of_the_launcher_under_the_guest_restarts_it_and_so_does_putting_it_back(bed):
    """The program the unit runs is in the record, as the unit and the seed are."""
    _converged(bed)
    disk = bed.home / f"{bed.guest.element}.qcow2"
    disk.write_text("the guest's disk\n")
    first = bed.record.read_text()
    bed.program.write_text(bed.program.read_text() + "# edited\n")
    start = bed.run_guest("start")
    assert start.returncode == 0, start.stderr
    assert restarts(start) == [bed.unit]
    assert f"systemctl stop {bed.unit}" not in start.calls
    assert bed.record.read_text() == _fingerprint(bed) + "\n" != first
    _, again = _converged(bed)
    assert bed.program.read_bytes() == (CHECKOUT_ROOT / LAUNCHER).read_bytes(), "put back"
    assert restarts(again) == [bed.unit]
    assert bed.record.read_text() == first
    assert disk.read_text() == "the guest's disk\n"


def test_a_second_run_restarts_nothing_stops_nothing_and_writes_nothing(bed):
    _converged(bed)
    before = bed.snapshot()
    _, start = _converged(bed)
    assert restarts(start) == []
    assert f"systemctl stop {bed.unit}" not in start.calls
    assert not [c for c in start.calls if c.startswith(("cloud-localds", "qemu-img"))]
    assert "systemctl daemon-reload" not in start.calls
    assert bed.snapshot() == before


def test_a_changed_unit_restarts_the_guest_and_start_leaves_a_file_at_the_overlay_path(bed):
    _converged(bed)
    disk = bed.home / f"{bed.guest.element}.qcow2"
    disk.write_text("the guest's disk\n")
    unit = bed.root / "etc/systemd/system" / bed.unit
    unit.write_text(unit.read_text() + "# edited\n")
    start = bed.run_guest("start")
    assert start.returncode == 0, start.stderr
    assert restarts(start) == [bed.unit]
    assert disk.read_text() == "the guest's disk\n"
    install = bed.run_guest("install")
    assert install.returncode == 0, install.stderr
    assert unit.read_text() == render_unit(bed.guest, "amd64", "kvm"), "install puts it back"


def test_a_changed_seed_stops_the_guest_and_drops_its_disk_and_makes_none(bed):
    _converged(bed)
    disk = bed.home / f"{bed.guest.element}.qcow2"
    disk.write_text("the guest's disk\n")
    live = bed.home / "seed" / "user-data"
    live.write_text(live.read_text() + "# an older seed\n")
    _, start = _converged(bed)
    assert f"systemctl stop {bed.unit}" in start.calls
    assert restarts(start) == [bed.unit]
    assert not disk.exists()
    assert bed.calls_matching(start, "qemu-img") == []
    assert live.read_text() == render_user_data(bed.guest, bed.host_key)


def test_a_unit_that_is_not_active_is_restarted_after_a_reload(bed):
    _converged(bed)
    bed.set_active(bed.unit, False)
    start = bed.run_guest("start")
    assert restarts(start) == [bed.unit]
    assert start.calls.index("systemctl daemon-reload") < start.calls.index(
        f"systemctl restart {bed.unit}"
    )


def test_a_unit_that_is_down_after_its_restart_fails_the_run(bed):
    _converged(bed)
    bed.set_active(bed.unit, False)
    start = bed.run_guest("start", restart_leaves_down=True)
    assert start.returncode == 1
    assert f"left down: {bed.unit}" in start.stderr


# --- the disk of each start, the host key, and a guest that is left stopped --------------


def _enabled(bed: ModuleGuestBed) -> bool:
    return (bed.state / "enabled" / bed.unit).exists()


def test_the_script_makes_no_overlay_for_a_fresh_disk_guest(bed):
    install, start = _converged(bed)
    assert bed.guest.fresh_disk
    assert bed.calls_matching(install, "qemu-img") == []
    assert bed.calls_matching(start, "qemu-img") == []
    assert not (bed.home / f"{bed.guest.element}.qcow2").exists()


def test_a_fresh_disk_guest_does_not_refuse_an_overlay_that_has_no_image(bed):
    """The overlay is the unit's, made over the image at each start: one left over from the last
    start is nothing to refuse, and a start that finds the image gone says to run install."""
    _converged(bed)
    (bed.home / f"{bed.guest.element}.qcow2").write_text("the last start's disk\n")
    (bed.home / IMAGE).unlink()
    start = bed.run_guest("start")
    assert start.returncode == 1
    assert f"{IMAGE} is missing; run install first" in start.stderr
    assert "has no image" not in start.stderr
    install = bed.run_guest("install")
    assert install.returncode == 0, install.stderr
    assert (bed.home / IMAGE).read_bytes() == IMAGE_BYTES


def test_the_image_is_held_to_its_pin_before_a_start_of_a_fresh_disk_guest_ends(bed):
    _converged(bed)
    (bed.home / f"{bed.guest.element}.qcow2").write_text("the last start's disk\n")
    (bed.home / IMAGE).write_bytes(b"not the pinned image")
    start = bed.run_guest("start")
    assert start.returncode == 1
    assert "is not the pinned image" in start.stderr
    assert restarts(start) == []


def test_the_host_key_is_made_once_and_kept(bed):
    first_install, _ = _converged(bed)
    key = bed.host_key.read_text()
    seed = (bed.home / "seed" / "user-data").read_text()
    [made] = bed.calls_matching(first_install, "ssh-keygen")
    assert "-t ed25519" in made
    assert f"-C {bed.guest.element}" in made
    assert bed.host_key.with_name(bed.host_key.name + ".pub").read_text() == "public key 1\n"
    assert not list(bed.home.glob("ssh_host_ed25519_key.part*"))
    second_install, second_start = _converged(bed)
    assert bed.calls_matching(second_install, "ssh-keygen") == []
    assert bed.host_key.read_text() == key
    assert (bed.home / "seed" / "user-data").read_text() == seed
    assert '"ed25519_private": "private key 1\\n"' in seed
    assert restarts(second_install) == []
    assert restarts(second_start) == []


def test_a_host_key_cut_off_before_it_was_whole_is_made_again(bed):
    _converged(bed)
    bed.host_key.unlink()
    part = bed.host_key.with_name(bed.host_key.name + ".part")
    part.write_text("half a key\n")
    part.with_name(part.name + ".pub").write_text("half a key\n")
    install = bed.run_guest("install")
    assert install.returncode == 0, install.stderr
    assert len(bed.calls_matching(install, "ssh-keygen")) == 1
    assert any(c.startswith("sudo -u vagrant ssh-keygen") for c in install.calls), (
        "the key is made by the login that owns the seed"
    )
    assert not list(bed.home.glob("ssh_host_ed25519_key.part*"))
    assert bed.host_key.read_text() == "private key 2\n"


def test_on_demand_leaves_the_unit_disabled_and_stopped(bed):
    install, start = _converged(bed, BED_ON_DEMAND="1")
    assert not _enabled(bed)
    assert bed.calls_matching(install, "systemctl enable") == []
    assert bed.calls_matching(start, "systemctl restart") == []
    assert bed.calls_matching(start, "systemctl start") == []
    assert "systemctl daemon-reload" in start.calls
    assert not bed.record.exists()
    assert not (bed.state / "active" / bed.unit).exists()
    assert (bed.root / "etc/systemd/system" / bed.unit).is_file(), "everything a start needs"
    assert bed.exec_argv()[bed.exec_argv().index("--accel") + 1] == "kvm"


def test_on_demand_disables_a_unit_that_was_enabled(bed):
    _converged(bed)
    assert _enabled(bed)
    install = bed.run_guest("install", BED_ON_DEMAND="1")
    assert install.returncode == 0, install.stderr
    assert f"systemctl disable {bed.unit}" in install.calls
    assert not _enabled(bed)


def test_on_demand_install_fails_naming_the_unit_when_its_state_cannot_be_read(bed):
    _converged(bed)
    assert _enabled(bed)
    install = bed.run_guest("install", BED_ON_DEMAND="1", STUB_ENABLED_FAILS="1")
    assert install.returncode != 0
    assert f"systemctl disable {bed.unit}" in install.calls, "disabled whatever is read back"
    assert bed.unit in install.stderr


def test_on_demand_stops_a_running_guest_before_its_seed_changes(bed):
    _converged(bed)
    assert bed.record.exists()
    live = bed.home / "seed" / "user-data"
    live.write_text(live.read_text() + "# an older seed\n")
    bed.set_active(bed.unit, True)
    assert bed.run_guest("install", BED_ON_DEMAND="1").returncode == 0
    start = bed.run_guest("start", BED_ON_DEMAND="1")
    assert start.returncode == 0, start.stderr
    stop = start.calls.index(f"systemctl stop {bed.unit}")
    assert stop < min(i for i, c in enumerate(start.calls) if c.startswith("cloud-localds")), (
        "the seed's iso is made after the guest was stopped"
    )
    assert live.read_text() == render_user_data(bed.guest, bed.host_key)
    assert not (bed.state / "active" / bed.unit).exists()
    assert not bed.record.exists()
    assert bed.calls_matching(start, "systemctl restart") == []


def test_on_demand_stops_an_enabled_running_guest_though_nothing_else_changed(bed):
    _converged(bed)
    assert _enabled(bed)
    assert (bed.state / "active" / bed.unit).exists()
    install = bed.run_guest("install", BED_ON_DEMAND="1")
    start = bed.run_guest("start", BED_ON_DEMAND="1")
    assert install.returncode == 0, install.stderr
    assert start.returncode == 0, start.stderr
    assert f"systemctl stop {bed.unit}" in start.calls
    assert not (bed.state / "active" / bed.unit).exists()
    assert not bed.record.exists()


def test_start_refuses_a_unit_with_no_prepare_step_before_it_changes_anything(bed):
    """A unit of the commit before the guests had a new disk at each start has no ExecStartPre."""
    _converged(bed)
    unit = bed.root / "etc/systemd/system" / bed.unit
    old = "".join(
        line for line in unit.read_text().splitlines(keepends=True) if "ExecStartPre=" not in line
    )
    unit.write_text(old)
    before = bed.snapshot()
    start = bed.run_guest("start")
    assert start.returncode == 1
    assert "ExecStartPre" in start.stderr
    assert "run install first" in start.stderr
    assert [c for c in start.calls if not c.startswith("sudo -u vagrant sh -c")] == []
    assert bed.snapshot() == before


def test_on_demand_must_be_1_or_unset(bed):
    run = bed.run_guest("install", BED_ON_DEMAND="yes")
    assert run.returncode == 1
    assert "BED_ON_DEMAND is 'yes'" in run.stderr
    assert run.calls == []


# --- which guest: the key of the host, never its name ------------------------------------


@pytest.mark.parametrize(
    ("key", "named"),
    [("", "BED_KEY"), ("test9", "test9"), ("test4", "test4"), ("zephyr", "zephyr")],
    ids=["unset", "unknown", "the reboot guests host", "a hostname"],
)
def test_a_host_with_no_module_guest_is_refused_naming_its_key_before_any_change(bed, key, named):
    before = bed.snapshot()
    for verb in ("install", "start"):
        run = bed.run_guest(verb, BED_KEY=key)
        assert run.returncode == 1, verb
        assert named in run.stderr
        assert run.calls == [], f"{verb} changed something: {run.calls}"
    assert bed.snapshot() == before
    assert not (bed.root / "home/vagrant/chaos-guest").exists()


def test_the_key_decides_and_the_hostname_does_not(bed):
    """A machine called test1 whose run file says test2 runs the guest of test2."""
    install = bed.run_guest("install", STUB_HOSTNAME="test1", BED_KEY="test2")
    assert install.returncode == 0, install.stderr
    assert (bed.root / "home/vagrant/bed-guest-ubumod2").is_dir()
    assert not (bed.root / "home/vagrant/bed-guest-ubumod1").exists()


def test_the_reboot_guest_is_never_started_by_this_script(bed):
    _converged(bed)
    assert not [c for c in bed.calls_matching(bed.run_guest("start"), "systemctl") if "chaos" in c]
    assert not (bed.root / "etc/systemd/system" / CHAOS_GUEST.unit).exists()


# --- the accelerator: the table's, and KVM or nothing ------------------------------------


@pytest.mark.parametrize("setting", ["", "1", "2", "garbage"])
def test_bed_kvm_is_not_read(tmp_path, setting):
    bed = ModuleGuestBed(tmp_path)
    bed.seed()
    _converged(bed, BED_KVM=setting)
    command = bed.exec_argv()
    assert command[command.index("--accel") + 1] == "kvm"


def test_emulation_is_only_taken_when_named(bed):
    bed.kvm(None)
    for verb in ("install", "start"):
        run = bed.run_guest(verb, BED_ACCEL="tcg")
        assert run.returncode == 0, (verb, run.stderr)
    command = bed.exec_argv()
    assert command[command.index("--accel") + 1] == "tcg"
    unset = bed.run_guest("install")
    assert unset.returncode == 1
    assert "/dev/kvm" in unset.stderr
    other = bed.run_guest("install", BED_ACCEL="qemu")
    assert other.returncode == 1
    assert "qemu" in other.stderr
    assert "BED_ACCEL" in other.stderr
    assert other.calls == []


def test_kvm_asked_for_by_name_is_the_default_and_still_needs_the_device(bed):
    run = bed.run_guest("install", BED_ACCEL="kvm")
    assert run.returncode == 0, run.stderr
    command = bed.exec_argv()
    assert command[command.index("--accel") + 1] == "kvm"
    bed.kvm(None)
    assert "/dev/kvm" in bed.run_guest("install", BED_ACCEL="kvm").stderr


@pytest.mark.parametrize("mode", [None, "busy"], ids=["absent", "unopenable"])
def test_a_host_without_a_usable_kvm_fails_naming_it_before_any_change(bed, mode):
    bed.kvm(mode)
    before = bed.snapshot()
    for verb in ("install", "start"):
        run = bed.run_guest(verb)
        assert run.returncode == 1, verb
        assert "/dev/kvm" in run.stderr
        assert bed.guest.element in run.stderr
        assert run.calls == [], f"{verb} changed something: {run.calls}"
    assert bed.snapshot() == before


def test_the_login_joins_the_group_that_owns_the_device_and_start_checks_it(bed):
    bed.kvm("join", gid=1234)
    install, start = _converged(bed)
    assert bed.calls_matching(install, "groupadd") == ["groupadd -g 1234 hostkvm"]
    assert bed.calls_matching(install, "usermod") == ["usermod -aG hostkvm vagrant"]
    assert restarts(start) == [bed.unit]


def test_a_device_the_login_still_cannot_open_after_joining_is_a_named_failure(bed):
    bed.kvm("never")
    run = bed.run_guest("install")
    assert run.returncode == 1
    assert "still cannot open /dev/kvm" in run.stderr
    assert not bed.program.exists()


# --- what it does not do -----------------------------------------------------------------


def test_the_script_downloads_nothing_and_has_no_fetch(bed):
    seed_directory(bed, {IMAGE: IMAGE_BYTES})
    install = bed.run_guest("install")
    assert install.returncode == 0, install.stderr
    assert bed.calls_matching(install, "curl") == []
    assert (bed.home / IMAGE).read_bytes() == IMAGE_BYTES
    fetch = bed.run_guest("fetch", str(bed.root / "out"))
    assert fetch.returncode == 2
    assert bed.calls_matching(fetch, "curl") == []


def test_an_image_the_directory_lacks_fails_the_run_naming_it(bed):
    seed_directory(bed, {"another-file": b"x"})
    run = bed.run_guest("install")
    assert run.returncode == 1
    assert f"has no {IMAGE}" in run.stderr
    assert "nothing is downloaded in its place" in run.stderr
    assert not (bed.home / IMAGE).exists()


def test_without_the_directory_the_image_is_the_reboot_guests_download(bed):
    run = bed.run_guest("install")
    assert run.returncode == 0, run.stderr
    pin = next(pin for pin in IMAGES if pin.arch == "amd64")
    assert bed.calls_matching(run, "curl") == [f"curl -fL -o {bed.home}/{IMAGE}.part {pin.url}"]


def test_it_caps_no_journal_and_restarts_none(bed):
    install, start = _converged(bed)
    assert not (bed.root / "etc/systemd/journald.conf.d").exists()
    # The test's own temporary directory is named after this test, so it says "journal" too.
    commands = [*install.calls, *start.calls]
    for prefix in (str(bed.root), str(bed.root.parent)):  # the longer first
        commands = [c.replace(prefix, "") for c in commands]
    assert [c for c in commands if "journal" in c] == []


def test_packages_need_no_host_and_no_key_and_are_the_qemu_of_the_architecture(tmp_path):
    bed = ModuleGuestBed(tmp_path)  # nothing installed yet: what is asked for is named
    run = bed.run_guest("packages", BED_KEY="")
    assert run.returncode == 0, run.stderr
    [install] = [c for c in run.calls if c.startswith("apt-get") and " install " in c]
    for package in ("python3", "curl", "cloud-image-utils", "qemu-utils", "qemu-system-x86"):
        assert package in install.split()
    assert "qemu-system-arm" not in install.split()


# --- the script is the renderer's, not a restatement of it --------------------------------


def test_the_script_restates_nothing_the_renderer_states():
    text = SCRIPT.read_text()
    assert "BED_KVM" not in re.sub(r"(?m)^#.*$", "", text), "the reboot guest's switch is not read"
    for g in GUESTS.values():
        for literal in (
            g.element,
            g.unit,
            g.home,
            g.wrapper,
            g.nat.mac,
            g.mgmt.mac,
            g.mgmt.guest_ip,
            g.mgmt.tap,
            f"{g.element}.qcow2",
        ):
            assert literal not in text, literal
    for literal in ("seed.iso", "AAVMF", "-no-reboot", "-serial", "-monitor", "tap,"):
        assert literal not in text, literal
    assert not re.search(r"(?<![\w-])-accel\b", text), "QEMU's -accel is the launcher's to write"
    for mode in ("--guest-on", "--launched", "--own-accel", "--unit", "--arch"):
        assert mode in text, mode


def test_the_script_and_the_reboot_guests_script_run_one_sequence():
    """No step of `install` or `start` is spelled in a script: both call the library's."""
    for name in ("chaos.sh", "ubuntu_modules.sh"):
        text = (SCRIPT.parent / name).read_text()
        for word in (
            "guest_start",
            "cloud-localds",
            "qemu-img",
            "ubuntu_reseed",
            "ubuntu_check_seed",
        ):
            assert word not in text, (name, word)
        assert "ubuntu_install\n" in text
        assert "ubuntu_start\n" in text
