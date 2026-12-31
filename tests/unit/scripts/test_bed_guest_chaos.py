"""scripts/bed/guests/chaos.sh: what the reboot guest's script writes, reseeds and restarts.

The real script runs in a scratch root with the system commands stubbed (see
``_chaos_guest_harness``), against the real renderer (with the cloud image's pin replaced by that
of fake bytes). The guards that once read the Vagrantfile's inline provisioner (the order of its
stop, its removals and its seed move, its reseed condition, its restart condition, its disk
admission) are replaced by tests of what the script does in a run, each with the cut-offs that
leave a half-done state behind.
"""

import hashlib
import re
from pathlib import Path

import pytest

from scripts.render_chaos_guest_seed import (
    CHAOS_GUEST,
    IMAGES,
    data_nic,
    render_meta_data,
    render_network_config,
    render_unit,
    render_user_data,
    render_wrapper,
)
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._bed_guest_harness import restarts as _restarts
from tests.unit.scripts._bed_guest_harness import seed_directory
from tests.unit.scripts._chaos_guest_harness import (
    HOME,
    IMAGE_BYTES,
    UNIT,
    WRAPPER,
    ChaosGuestBed,
)

pytestmark = pytest.mark.interpreter_agnostic

GUESTS_DIR = CHECKOUT_ROOT / "scripts" / "bed" / "guests"
SCRIPT = GUESTS_DIR / "chaos.sh"
LIBRARY = GUESTS_DIR / "_ubuntu.sh"
GOLDEN = CHECKOUT_ROOT / "tests" / "unit" / "scripts" / "data" / "ubu2404_golden"
STOP = f"systemctl stop {UNIT}"
RESTART = f"systemctl restart {UNIT}"


def restarts(run) -> "list[str]":
    """The units of the guest a run restarted (the journal's restart is its own, and tested)."""
    return [unit for unit in _restarts(run) if unit != "systemd-journald"]


@pytest.fixture
def bed(tmp_path: Path) -> ChaosGuestBed:
    found = ChaosGuestBed(tmp_path)
    found.seed()
    return found


def _converged(bed: ChaosGuestBed, **env: str):
    install, start = bed.converge(**env)
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)
    return install, start


def _fingerprint(bed: ChaosGuestBed) -> str:
    files = [
        bed.root / WRAPPER,
        bed.root / "etc/systemd/system" / UNIT,
        *(bed.home / "seed" / name for name in ("user-data", "meta-data", "network-config")),
    ]
    return hashlib.sha256(b"".join(path.read_bytes() for path in files)).hexdigest()


# --- the files it writes ------------------------------------------------------------------


def test_a_first_run_writes_the_guests_files_and_starts_it_once(bed):
    install, start = _converged(bed)
    assert (bed.root / WRAPPER).read_text() == render_wrapper("amd64")
    assert (bed.root / WRAPPER).stat().st_mode & 0o777 == 0o755
    unit = bed.root / "etc/systemd/system" / UNIT
    assert unit.read_text() == render_unit()
    assert unit.stat().st_mode & 0o777 == 0o644
    assert (bed.state / "enabled" / UNIT).exists()
    assert (
        bed.home / "ubuntu-24.04-server-cloudimg-amd64.img"
    ).read_bytes() == b"cloud image bytes"
    seed = bed.home / "seed"
    assert (seed / "user-data").read_text() == render_user_data()
    assert (seed / "meta-data").read_text() == render_meta_data()
    assert (seed / "network-config").read_text() == render_network_config()
    assert not (bed.home / "seed.new").exists()
    assert (bed.home / "seed.iso").is_file()
    assert (bed.home / "ubu2404.qcow2").is_file()
    assert restarts(start) == [UNIT]
    assert bed.record.read_text().strip() == _fingerprint(bed)
    assert restarts(install) == []


def test_install_starts_stops_restarts_and_reloads_nothing(bed):
    install = bed.run_guest("install")
    assert install.returncode == 0, install.stderr
    assert [c for c in install.calls if re.match(r"systemctl (start|stop|restart|daemon)", c)] == []
    assert [c for c in install.calls if c.startswith(("cloud-localds", "qemu-img"))] == []
    assert not (bed.home / "ubu2404.qcow2").exists()
    assert (bed.home / "seed.new").is_dir(), "the seed waits, staged, for start"


@pytest.mark.parametrize(
    ("arch", "package"), [("amd64", "qemu-system-x86"), ("arm64", "qemu-system-arm")]
)
def test_each_host_gets_the_qemu_of_its_architecture_and_a_guest_of_it(tmp_path, arch, package):
    bed = ChaosGuestBed(tmp_path, arch=arch)  # nothing installed yet: what is asked for is named
    _converged(bed)
    installed = (bed.state / "installed").read_text().split()
    assert package in installed
    other = {"qemu-system-x86", "qemu-system-arm"} - {package}
    assert not other & set(installed)
    assert (bed.root / WRAPPER).read_text() == render_wrapper(arch)
    assert (bed.home / f"ubuntu-24.04-server-cloudimg-{arch}.img").is_file()


def test_the_journal_is_capped_and_restarted_only_when_the_cap_changed(bed):
    _, first = _converged(bed)
    conf = bed.root / "etc/systemd/journald.conf.d/otto-chaos.conf"
    assert conf.read_text() == "[Journal]\nSystemMaxUse=200M\n"
    assert "systemctl restart systemd-journald" in first.calls
    assert "journalctl --vacuum-size=200M" in first.calls
    _, second = _converged(bed)
    assert "systemctl restart systemd-journald" not in second.calls
    assert "journalctl --vacuum-size=200M" in second.calls
    conf.write_text("[Journal]\nSystemMaxUse=1G\n")
    _, third = _converged(bed)
    assert conf.read_text() == "[Journal]\nSystemMaxUse=200M\n"
    assert "systemctl restart systemd-journald" in third.calls


def test_the_script_restates_nothing_the_renderer_states():
    text = SCRIPT.read_text() + LIBRARY.read_text()
    g = CHAOS_GUEST
    for literal in (
        g.element,
        g.unit,
        g.home,
        g.wrapper,
        g.nat.mac,
        g.mgmt.mac,
        data_nic(g).mac,
        g.mgmt.guest_ip,
        data_nic(g).guest_ip,
        g.mgmt.tap,
        data_nic(g).tap,
        "seed.iso",
        f"{g.element}.qcow2",
        "AAVMF",
        "-no-reboot",
        "thread=multi",
    ):
        assert literal not in text, literal
    for mode in ("--facts", "--image-pin", "--wrapper", "--unit", "--dest"):
        assert len(re.findall(rf"(?<![\w-]){re.escape(mode)}(?![\w-])", text)) >= 1, mode


# --- when the guest restarts --------------------------------------------------------------


def test_a_second_run_restarts_nothing_stops_nothing_and_writes_nothing(bed):
    _converged(bed)
    before = bed.snapshot()
    _, start = _converged(bed)
    assert restarts(start) == []
    assert STOP not in start.calls
    assert not [c for c in start.calls if c.startswith(("cloud-localds", "qemu-img"))]
    assert "systemctl daemon-reload" not in start.calls
    assert bed.snapshot() == before


def test_a_guest_that_was_provisioned_before_the_record_is_restarted_once_and_keeps_its_disk(bed):
    _converged(bed)
    (bed.home / "ubu2404.qcow2").write_text("the guest's disk, written by the guest\n")
    bed.record.unlink()
    _, start = _converged(bed)
    assert restarts(start) == [UNIT]
    assert STOP not in start.calls
    assert (bed.home / "ubu2404.qcow2").read_text() == "the guest's disk, written by the guest\n"
    _, again = _converged(bed)
    assert restarts(again) == []


def test_a_stopped_guest_is_restarted_after_a_reload(bed):
    _converged(bed)
    bed.set_active(UNIT, False)
    start = bed.run_guest("start")
    assert restarts(start) == [UNIT]
    assert start.calls.index("systemctl daemon-reload") < start.calls.index(RESTART)


def test_a_restart_that_fails_fails_the_run(bed):
    _converged(bed)
    bed.set_active(UNIT, False)
    start = bed.run_guest("start", fail_on=RESTART)
    assert start.returncode != 0


def test_a_wrapper_changed_under_the_guest_restarts_it_and_keeps_its_disk(bed):
    _converged(bed)
    (bed.home / "ubu2404.qcow2").write_text("the guest's disk\n")
    path = bed.root / WRAPPER
    path.write_text(path.read_text() + "# edited\n")
    start = bed.run_guest("start")
    assert restarts(start) == [UNIT]
    assert STOP not in start.calls
    assert (bed.home / "ubu2404.qcow2").read_text() == "the guest's disk\n"


# --- reseed -------------------------------------------------------------------------------


def test_a_seed_that_changed_stops_the_guest_drops_its_disk_and_makes_it_anew(bed):
    _converged(bed)
    (bed.home / "ubu2404.qcow2").write_text("the guest's disk\n")
    install, start = bed.converge(FAKE_INSTANCE_ID="ubu2404-chaos-2")
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)
    assert start.calls.index(STOP) < start.calls.index(RESTART)
    assert "instance-id: ubu2404-chaos-2" in (bed.home / "seed/meta-data").read_text()
    assert (bed.home / "ubu2404.qcow2").read_text().startswith("fresh overlay on ")
    assert "instance-id: ubu2404-chaos-2" in (bed.home / "seed.iso").read_text()
    assert restarts(start) == [UNIT]
    assert not (bed.home / "seed.new").exists()
    assert bed.record.read_text().strip() == _fingerprint(bed)


def test_the_overlay_is_made_over_the_image_and_sized_by_the_renderer(bed):
    _, start = _converged(bed)
    (call,) = bed.calls_matching(start, "qemu-img")
    image = f"/{HOME}/ubuntu-24.04-server-cloudimg-amd64.img"
    assert re.fullmatch(
        rf"qemu-img create -f qcow2 -b {re.escape(image)} -F qcow2 \S+ {CHAOS_GUEST.disk_gb}G", call
    ), call


def test_a_missing_seed_is_made_again_with_its_disk(bed):
    _converged(bed)
    seed = bed.home / "seed"
    for path in seed.iterdir():
        path.unlink()
    seed.rmdir()
    _, start = _converged(bed)
    assert start.calls.index(STOP) < start.calls.index(RESTART)
    assert (seed / "user-data").is_file()


CUTS = {
    "stop": STOP,
    "rm-disk": "rm -f {home}/ubu2404.qcow2 {home}/seed.iso",
    "seed-aside": "mv {home}/seed {home}/seed.discard",
    "mv-seed": "mv {home}/seed.new {home}/seed",
    "rm-aside": "rm -rf {home}/seed.discard",
    "cloud-localds": "cloud-localds",
    "chown-iso": "chown vagrant:vagrant {home}/seed.iso.part",
    "qemu-img": "qemu-img",
    "chown-overlay": "chown vagrant:vagrant {home}/ubu2404.qcow2.part",
    "restart": RESTART,
}
"""Where a reseed is cut off: the command the run is killed at, instead of running it."""

# What the guest's home holds right after each cut (the command never ran): name -> there or not.
CUT_STATE = {
    "stop": {"ubu2404.qcow2": True, "seed.iso": True},
    "rm-disk": {"ubu2404.qcow2": True, "seed.iso": True},
    "seed-aside": {"ubu2404.qcow2": False, "seed": True, "seed.new": True},
    "mv-seed": {"seed": False, "seed.discard": True, "seed.new": True},
    "rm-aside": {"seed": True, "seed.new": False, "seed.discard": True},
    "cloud-localds": {"seed.iso": False, "seed.iso.part": False},
    "chown-iso": {"seed.iso": False, "seed.iso.part": True},
    "qemu-img": {"seed.iso": True, "ubu2404.qcow2": False, "ubu2404.qcow2.part": False},
    "chown-overlay": {"ubu2404.qcow2": False, "ubu2404.qcow2.part": True},
    "restart": {"ubu2404.qcow2": True, "seed.iso": True},
}
UNIT_ACTIVE_AFTER_CUT = {"stop": True, "restart": False}
"""Whether the unit is up right after a cut at its stop (it never ran) or its restart."""


@pytest.mark.parametrize(("label", "cut"), CUTS.items(), ids=CUTS.keys())
def test_a_reseed_cut_off_anywhere_is_finished_by_the_next_run(tmp_path, label, cut):
    reference = ChaosGuestBed(tmp_path / "reference")
    reference.seed()
    _converged(reference)
    _converged(reference, FAKE_INSTANCE_ID="ubu2404-chaos-2")

    bed = ChaosGuestBed(tmp_path / "cut")
    bed.seed()
    _converged(bed)
    bed.run_guest("install", FAKE_INSTANCE_ID="ubu2404-chaos-2")
    killed = bed.run_guest(
        "start", kill_on=cut.format(home=bed.home), FAKE_INSTANCE_ID="ubu2404-chaos-2"
    )
    assert killed.returncode == -9, "the cut was not reached"
    for file, there in CUT_STATE[label].items():
        assert (bed.home / file).exists() is there, f"right after the cut: {file}"
    if label in UNIT_ACTIVE_AFTER_CUT:
        assert (bed.state / "active" / UNIT).exists() is UNIT_ACTIVE_AFTER_CUT[label], label
    _, start = _converged(bed, FAKE_INSTANCE_ID="ubu2404-chaos-2")

    assert restarts(start) == [UNIT]
    assert (bed.home / "seed.iso").is_file()
    assert (bed.home / "ubu2404.qcow2").read_text().startswith("fresh overlay on ")
    assert bed.record.read_text().strip() == _fingerprint(bed)
    assert bed.tree().keys() == reference.tree().keys()
    for name, text in bed.tree().items():
        if "stub-state" not in name and "/ubu2404.qcow2" not in name:
            assert text == reference.tree()[name], name


def test_a_cut_after_the_seed_moved_in_restarts_the_guest_even_though_the_seed_now_matches(bed):
    _converged(bed)
    bed.run_guest("install", FAKE_INSTANCE_ID="ubu2404-chaos-2")
    bed.run_guest("start", kill_on="cloud-localds", FAKE_INSTANCE_ID="ubu2404-chaos-2")
    bed.set_active(UNIT, False)
    moved = (bed.home / "seed/meta-data").stat().st_mtime_ns
    _, start = bed.converge(FAKE_INSTANCE_ID="ubu2404-chaos-2")
    assert restarts(start) == [UNIT]
    assert (bed.home / "seed/meta-data").stat().st_mtime_ns == moved, (
        "the seed matches: no second move"
    )
    assert (bed.home / "ubu2404.qcow2").is_file()
    assert (bed.home / "seed.iso").is_file()


@pytest.mark.parametrize("name", ["seed.iso", "ubu2404.qcow2"])
def test_the_iso_and_the_overlay_are_owned_by_vagrant_before_they_are_moved_into_place(bed, name):
    _, start = _converged(bed)
    part = f"{bed.home}/{name}.part"
    owned = f"chown vagrant:vagrant {part}"
    moved = f"mv {part} {bed.home}/{name}"
    assert start.calls.index(owned) < start.calls.index(moved)


def test_the_image_is_owned_by_vagrant_before_it_is_moved_into_place(bed):
    install = bed.run_guest("install")
    part = f"{bed.home}/ubuntu-24.04-server-cloudimg-amd64.img.part"
    owned = f"chown vagrant:vagrant {part}"
    moved = f"mv {part} {bed.home}/ubuntu-24.04-server-cloudimg-amd64.img"
    assert install.calls.index(owned) < install.calls.index(moved)


def test_a_download_cut_off_before_the_image_is_moved_is_repaired_by_the_next_run(bed):
    part = f"{bed.home}/ubuntu-24.04-server-cloudimg-amd64.img.part"
    cut = bed.run_guest("install", kill_on=f"chown vagrant:vagrant {part}")
    assert cut.returncode == -9, "the cut was not reached"
    assert not (bed.home / "ubuntu-24.04-server-cloudimg-amd64.img").exists()
    _converged(bed)
    assert (
        bed.home / "ubuntu-24.04-server-cloudimg-amd64.img"
    ).read_bytes() == b"cloud image bytes"
    assert not list(bed.home.glob("*.part"))


def test_a_guest_whose_overlay_was_deleted_is_stopped_and_restarted_onto_the_new_one(bed):
    _converged(bed)
    (bed.home / "ubu2404.qcow2").unlink()
    _, start = _converged(bed)
    assert start.calls.index(STOP) < start.calls.index(RESTART)
    assert restarts(start) == [UNIT]
    assert (bed.home / "ubu2404.qcow2").read_text().startswith("fresh overlay on ")


def test_a_start_alone_after_a_cut_in_the_removal_of_the_staged_seed_touches_no_guest(bed):
    _converged(bed)
    (bed.home / "ubu2404.qcow2").write_text("the guest's disk\n")
    bed.run_guest("install")
    cut = bed.run_guest("start", kill_on=f"rm -rf {bed.home}/seed.staging", STUB_RM_HALF="1")
    assert cut.returncode == -9, "the cut was not reached"
    start = bed.run_guest("start")
    assert start.returncode == 0, start.stderr
    assert STOP not in start.calls
    assert restarts(start) == []
    assert (bed.home / "ubu2404.qcow2").read_text() == "the guest's disk\n"
    assert bed.run_guest("install").returncode == 0
    assert not (bed.home / "seed.staging").exists()


# --- the accelerator a wrapper was written for ----------------------------------------------


@pytest.mark.parametrize(
    ("installed", "started"), [(None, "1"), ("1", None)], ids=["tcg-kvm", "kvm-tcg"]
)
def test_start_refuses_a_wrapper_written_for_the_other_accelerator_before_any_change(
    bed, installed, started
):
    bed.kvm("open")
    env = {"BED_KVM": installed} if installed else {}
    _converged(bed, **env)
    before = bed.snapshot()
    record = bed.record.read_text()
    run = bed.run_guest("start", **({"BED_KVM": started} if started else {}))
    assert run.returncode == 1
    assert "run install with the same BED_KVM" in run.stderr
    assert [c for c in run.calls if c.startswith(("systemctl", "journalctl"))] == []
    assert bed.record.read_text() == record
    assert bed.snapshot() == before


# --- every refusal of start is made before it changes anything -------------------------------


def _changes(run) -> "list[str]":
    return [
        c
        for c in run.calls
        if c.startswith(("systemctl", "journalctl", "rm ", "mv ", "cloud-localds", "qemu-img"))
    ]


def test_start_with_a_changed_seed_and_a_missing_image_stops_and_deletes_nothing(bed):
    _converged(bed)
    bed.run_guest("install", FAKE_INSTANCE_ID="ubu2404-chaos-2")
    (bed.home / IMG).unlink()
    before = bed.snapshot()
    run = bed.run_guest("start", FAKE_INSTANCE_ID="ubu2404-chaos-2")
    assert run.returncode == 1
    assert "delete both" in run.stderr
    assert _changes(run) == []
    assert bed.snapshot() == before


@pytest.mark.parametrize("gone", [WRAPPER, f"etc/systemd/system/{UNIT}"])
def test_start_with_a_missing_wrapper_or_unit_restarts_no_journal_and_changes_nothing(bed, gone):
    _converged(bed)
    (bed.root / gone).unlink()
    before = bed.snapshot()
    run = bed.run_guest("start")
    assert run.returncode == 1
    assert "run install first" in run.stderr
    assert _changes(run) == []
    assert bed.snapshot() == before


def test_a_refusal_of_install_comes_before_the_group_is_joined(bed):
    bed.kvm("join")
    bed.set_free_mb(100)
    run = bed.run_guest("install", BED_KVM="1")
    assert run.returncode == 1
    assert "need 3072 MB" in run.stderr
    assert bed.calls_matching(run, "groupadd") == []
    assert bed.calls_matching(run, "usermod") == []


# --- the image is the pin, or the run refuses -----------------------------------------------

IMG = "ubuntu-24.04-server-cloudimg-amd64.img"
WAY = "delete both"


def test_a_settled_start_hashes_no_image(bed):
    _converged(bed)
    (bed.home / IMG).write_bytes(b"not hashed on a settled start")
    start = bed.run_guest("start")
    assert start.returncode == 0, start.stderr


def test_a_start_that_makes_an_overlay_hashes_the_image_first(bed):
    _converged(bed)
    assert bed.run_guest("install", FAKE_INSTANCE_ID="ubu2404-chaos-2").returncode == 0
    (bed.home / IMG).write_bytes(b"overwritten by hand")
    assert (bed.home / "seed.new").is_dir(), "a new seed is staged"
    before = bed.snapshot()
    run = bed.run_guest("start", FAKE_INSTANCE_ID="ubu2404-chaos-2")
    assert run.returncode == 1
    assert "is not the pinned image" in run.stderr
    assert WAY in run.stderr
    assert _changes(run) == []
    assert bed.snapshot() == before


def test_a_start_that_must_make_the_overlay_of_a_deleted_one_hashes_the_image_too(bed):
    _converged(bed)
    (bed.home / "ubu2404.qcow2").unlink()
    (bed.home / IMG).write_bytes(b"overwritten by hand")
    before = bed.snapshot()
    run = bed.run_guest("start")
    assert run.returncode == 1
    assert "is not the pinned image" in run.stderr
    assert _changes(run) == []
    assert bed.snapshot() == before


def test_the_documented_way_out_with_a_running_guest_ends_in_a_new_guest(bed):
    _converged(bed)
    (bed.home / "ubu2404.qcow2").write_text("the old disk\n")
    (bed.home / IMG).write_bytes(b"another image")
    bed.run_guest("install")  # refused: the way out is named
    (bed.home / IMG).unlink()
    (bed.home / "ubu2404.qcow2").unlink()
    bed.set_free_mb(3072)
    install = bed.run_guest("install")
    assert install.returncode == 0, install.stderr
    assert len(bed.calls_matching(install, "curl")) == 1
    start = bed.run_guest("start")
    assert start.returncode == 0, start.stderr
    assert STOP in start.calls
    assert restarts(start) == [UNIT]
    assert (bed.home / IMG).read_bytes() == IMAGE_BYTES
    assert (bed.home / "ubu2404.qcow2").read_text().startswith("fresh overlay on ")
    assert STOP not in bed.run_guest("start").calls


def test_a_start_with_no_image_and_no_overlay_says_to_run_install(bed):
    _converged(bed)
    (bed.home / IMG).unlink()
    (bed.home / "ubu2404.qcow2").unlink()
    before = bed.snapshot()
    run = bed.run_guest("start")
    assert run.returncode == 1
    assert "run install first" in run.stderr
    assert _changes(run) == []
    assert bed.snapshot() == before


def test_the_guest_of_a_live_vm_keeps_its_disk_with_no_special_case(bed):
    """An overlay over the right image, and no other record than the restart's: what a VM made
    before this script has. Nothing is made, hashed or restarted over it."""
    _converged(bed)
    disk = "the guest's disk, written by the guest\n"
    (bed.home / "ubu2404.qcow2").write_text(disk)
    install, start = bed.converge()
    assert (install.returncode, start.returncode) == (0, 0)
    assert (bed.home / "ubu2404.qcow2").read_text() == disk
    assert STOP not in start.calls


def test_a_cut_in_the_removal_of_the_staged_seed_by_install_leaves_no_seed_start_reads(bed):
    _converged(bed)
    (bed.home / "ubu2404.qcow2").write_text("the guest's disk\n")
    assert bed.run_guest("install").returncode == 0
    cut = bed.run_guest("install", kill_on=f"rm -rf {bed.home}/seed.discard", STUB_RM_HALF="1")
    assert cut.returncode == -9, "the cut was not reached"
    start = bed.run_guest("start")
    assert start.returncode == 0, start.stderr
    assert STOP not in start.calls
    assert restarts(start) == []
    assert (bed.home / "ubu2404.qcow2").read_text() == "the guest's disk\n"


# --- the cloud image ----------------------------------------------------------------------


def test_an_image_that_does_not_match_its_pin_is_never_moved_into_place(bed):
    run = bed.run_guest("install", FAKE_IMAGE_SHA="0" * 64)
    assert run.returncode == 1
    assert "pinned checksum" in run.stderr
    assert sorted(path.name for path in bed.home.iterdir() if "cloudimg" in path.name) == []


def test_a_download_cut_off_leaves_no_image_and_the_next_run_fetches_it_whole(bed):
    cut = bed.run_guest("install", kill_on="curl")
    assert cut.returncode == -9, "the cut was not reached"
    image = bed.home / "ubuntu-24.04-server-cloudimg-amd64.img"
    assert not image.exists()
    _converged(bed)
    assert image.read_bytes() == b"cloud image bytes"


def _writes(run) -> "list[str]":
    """What a run called other than the room it measured."""
    return [call for call in run.calls if not call.startswith("df ")]


def test_an_image_that_is_there_and_wrong_is_refused_before_anything_is_written(bed):
    _converged(bed)
    image = bed.home / "ubuntu-24.04-server-cloudimg-amd64.img"
    image.write_bytes(b"something else")
    before = bed.snapshot()
    run = bed.run_guest("install", FAKE_INSTANCE_ID="ubu2404-chaos-2")
    assert run.returncode == 1
    assert WAY in run.stderr
    assert image.read_bytes() == b"something else"
    assert _writes(run) == []
    assert bed.snapshot() == before


def test_too_little_room_is_refused_before_anything_is_written_downloaded_or_made(bed):
    bed.set_free_mb(3071)
    before = bed.snapshot()
    run = bed.run_guest("install")
    assert run.returncode == 1
    assert "need 3072 MB free under /home/vagrant, have 3071 MB" in run.stderr
    assert _writes(run) == []
    assert bed.snapshot() == before
    bed.set_free_mb(3072)
    assert bed.run_guest("install").returncode == 0


def test_room_is_not_asked_once_the_image_and_the_overlay_are_there(bed):
    _converged(bed)
    bed.set_free_mb(10)
    run = bed.run_guest("install")
    assert run.returncode == 0, run.stderr


def test_a_renderer_that_fails_half_way_leaves_no_file_behind(bed):
    run = bed.run_guest("install", FAKE_RENDERER_FAILS="--wrapper")
    assert run.returncode == 1
    assert "the renderer failed: --wrapper" in run.stderr
    assert not (bed.root / WRAPPER).exists()


# --- the accelerator ----------------------------------------------------------------------


def _accel(bed) -> "tuple[str, str, str]":
    argv = bed.exec_argv()
    machine = argv[argv.index("-M") + 1]
    return argv[argv.index("-accel") + 1], argv[argv.index("-cpu") + 1], machine


@pytest.mark.parametrize("mode", [None, "open", "join", "never"])
def test_unset_means_tcg_whatever_the_host_could_do(bed, mode):
    bed.kvm(mode)
    install, _ = _converged(bed)
    assert (bed.root / WRAPPER).read_text() == render_wrapper("amd64")
    assert _accel(bed) == ("tcg,thread=multi", "max", "q35")
    assert bed.calls_matching(install, "usermod") == []
    assert bed.calls_matching(install, "sudo -u vagrant sh") == [], "the device is not probed"


def test_an_empty_setting_is_unset(bed):
    bed.kvm("open")
    _converged(bed, BED_KVM="")
    assert _accel(bed)[0] == "tcg,thread=multi"


def test_the_arm_guest_on_kvm_takes_the_hosts_cpu_and_interrupt_controller(tmp_path):
    bed = ChaosGuestBed(tmp_path, arch="arm64")
    bed.seed()
    bed.kvm("open")
    _converged(bed, BED_KVM="1")
    assert _accel(bed) == ("kvm", "host", "virt,gic-version=host")


def test_a_guest_started_on_tcg_is_restarted_once_when_kvm_is_asked_for(bed):
    bed.kvm("open")
    _converged(bed)
    _, start = _converged(bed, BED_KVM="1")
    assert restarts(start) == [UNIT]
    assert _accel(bed)[0] == "kvm"


@pytest.mark.parametrize("mode", [None, "busy"], ids=["absent", "unopenable"])
def test_kvm_asked_for_and_not_openable_fails_naming_it_before_any_change(bed, mode):
    bed.kvm(mode)
    before = bed.snapshot()
    for verb in ("install", "start"):
        run = bed.run_guest(verb, BED_KVM="1")
        assert run.returncode == 1, verb
        assert "BED_KVM=1" in run.stderr
        assert "/dev/kvm" in run.stderr
        assert run.calls == [], f"{verb} changed something: {run.calls}"
    assert bed.snapshot() == before


def test_kvm_makes_the_login_a_member_of_the_group_that_owns_the_device(bed):
    bed.kvm("join", gid=1234)
    install, start = _converged(bed, BED_KVM="1")
    assert bed.calls_matching(install, "groupadd") == ["groupadd -g 1234 hostkvm"]
    assert bed.calls_matching(install, "usermod") == ["usermod -aG hostkvm vagrant"]
    assert _accel(bed)[0] == "kvm"
    assert restarts(start) == [UNIT]


def test_kvm_joins_the_group_that_already_has_the_devices_number(bed):
    bed.kvm("join", gid=104, group="kvm")
    install, _ = _converged(bed, BED_KVM="1")
    assert bed.calls_matching(install, "groupadd") == []
    assert bed.calls_matching(install, "usermod") == ["usermod -aG kvm vagrant"]


def test_kvm_does_not_join_a_group_when_the_login_can_already_open_the_device(bed):
    bed.kvm("open")
    install, _ = _converged(bed, BED_KVM="1")
    assert bed.calls_matching(install, "usermod") == []
    assert _accel(bed)[0] == "kvm"


def test_kvm_and_still_closed_after_joining_the_group_is_a_named_failure(bed):
    bed.kvm("never")
    run = bed.run_guest("install", BED_KVM="1")
    assert run.returncode == 1
    assert "still cannot open /dev/kvm" in run.stderr
    assert not (bed.root / WRAPPER).exists()


def test_kvm_never_adds_the_login_to_roots_group(bed):
    bed.kvm("join", gid=0)
    run = bed.run_guest("install", BED_KVM="1")
    assert run.returncode == 1
    assert "root's group" in run.stderr
    assert bed.calls_matching(run, "usermod") == []


def test_start_with_kvm_does_not_change_groups(bed):
    bed.kvm("join")
    bed.run_guest("install", BED_KVM="1")
    (bed.state / "kvm-open").unlink()
    start = bed.run_guest("start", BED_KVM="1")
    assert start.returncode == 1
    assert "run install first" in start.stderr
    assert bed.calls_matching(start, "usermod") == []
    assert restarts(start) == []


@pytest.mark.parametrize("value", ["yes", "0", "required", "auto", "true"])
def test_any_other_setting_is_refused_before_anything_is_done(bed, value):
    bed.kvm("open")
    run = bed.run_guest("install", BED_KVM=value)
    assert run.returncode == 1
    assert "unset (TCG) or 1 (KVM)" in run.stderr
    assert run.calls == []


# --- a machine that is not the bed's is never changed -------------------------------------


@pytest.mark.parametrize("verb", ["install", "start"])
@pytest.mark.parametrize("name", ["otto", "otto.dev", ""])
def test_a_machine_that_is_not_a_bed_host_is_refused_by_install_and_start_before_any_change(
    bed, verb, name
):
    before = bed.snapshot()
    run = bed.run_guest(verb, STUB_HOSTNAME=name)
    assert run.returncode == 1
    assert "is not a host of the bed" in run.stderr
    assert [c for c in run.calls if not c.startswith("uname")] == []
    assert bed.snapshot() == before


def test_packages_has_no_guard_because_an_image_build_runs_it(bed):
    run = bed.run_guest("packages", STUB_HOSTNAME="otto")
    assert run.returncode == 0, run.stderr


def test_a_bed_hosts_name_with_a_domain_is_accepted(bed):
    install, start = bed.converge(STUB_HOSTNAME="test1.lab")
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)


# --- an overlay whose image is gone -------------------------------------------------------


def _drop_the_image_of_a_guest_that_has_run(bed) -> bytes:
    _converged(bed)
    disk = f"fresh overlay on /{HOME}/{IMG}\nthe guest's disk\n"
    (bed.home / "ubu2404.qcow2").write_text(disk)
    (bed.home / IMG).unlink()
    return disk.encode()


def test_an_overlay_with_no_image_is_refused_by_install_before_any_download(bed):
    _drop_the_image_of_a_guest_that_has_run(bed)
    before = bed.snapshot()
    run = bed.run_guest("install")
    assert run.returncode == 1
    assert WAY in run.stderr
    assert f"stop {UNIT}" in run.stderr
    assert str(bed.home / IMG) in run.stderr
    assert str(bed.home / "ubu2404.qcow2") in run.stderr
    assert bed.calls_matching(run, "curl") == []
    assert not (bed.home / IMG).exists()
    assert bed.snapshot() == before


# --- a guest that does not stop is never robbed of its disk -------------------------------


def test_a_stop_that_fails_leaves_the_guests_disk_iso_image_and_records_in_place(bed):
    _converged(bed)
    bed.run_guest("install", FAKE_INSTANCE_ID="ubu2404-chaos-2")
    before = bed.snapshot()
    run = bed.run_guest("start", fail_on=STOP, FAKE_INSTANCE_ID="ubu2404-chaos-2")
    assert run.returncode == 1
    assert "not inactive or failed" in run.stderr
    assert [c for c in run.calls if c.startswith(("rm ", "mv "))] == []
    assert bed.snapshot() == before


def test_a_unit_that_is_not_active_after_the_stop_lets_the_reseed_go_on(bed):
    _converged(bed)
    bed.set_active(UNIT, False)
    bed.run_guest("install", FAKE_INSTANCE_ID="ubu2404-chaos-2")
    run = bed.run_guest("start", FAKE_INSTANCE_ID="ubu2404-chaos-2")
    assert run.returncode == 0, run.stderr


# --- the seed is compared by the files cloud-localds reads --------------------------------


@pytest.mark.parametrize("where", ["seed.new", "seed"])
def test_an_incomplete_seed_is_refused_before_any_change_with_a_healthy_disk(bed, where):
    _converged(bed)
    bed.run_guest("install", FAKE_INSTANCE_ID="ubu2404-chaos-2")
    (bed.home / where / "network-config").unlink()
    before = bed.snapshot()
    run = bed.run_guest("start", FAKE_INSTANCE_ID="ubu2404-chaos-2")
    assert run.returncode == 1
    assert f"{where} is incomplete" in run.stderr
    assert _changes(run) == []
    assert bed.snapshot() == before


def test_a_comparison_that_fails_is_not_read_as_a_changed_seed(bed):
    _converged(bed)
    (bed.home / "ubu2404.qcow2").write_text("the guest's disk\n")
    assert bed.run_guest("install").returncode == 0
    before = bed.snapshot()
    run = bed.run_guest("start", STUB_CMP_FAILS="1")
    assert run.returncode == 1
    assert "cannot compare" in run.stderr
    assert _changes(run) == []
    assert bed.snapshot() == before


def test_a_stray_file_in_the_live_seed_is_no_change(bed):
    _converged(bed)
    (bed.home / "ubu2404.qcow2").write_text("the guest's disk\n")
    (bed.home / "seed" / "left-by-hand").write_text("x\n")
    assert bed.run_guest("install").returncode == 0
    start = bed.run_guest("start")
    assert start.returncode == 0, start.stderr
    assert STOP not in start.calls
    assert restarts(start) == []
    assert (bed.home / "ubu2404.qcow2").read_text() == "the guest's disk\n"


# --- room, with a download that was cut off -----------------------------------------------


def test_the_part_of_a_cut_off_download_is_removed_before_the_room_is_measured(bed):
    name = f"{IMG}.part"
    (bed.home).mkdir(parents=True)
    (bed.home / name).write_bytes(b"x" * 100)
    bed.set_free_mb(10)
    run = bed.run_guest("install")
    assert run.returncode == 1
    assert "MB free" in run.stderr
    assert not (bed.home / name).exists()


# --- the state of a stopped guest is read, not assumed ------------------------------------


@pytest.mark.parametrize(
    "env",
    [{"STUB_SHOW_FAILS": "1"}, {"STUB_SHOW_STATE": "deactivating"}, {"STUB_SHOW_STATE": ""}],
    ids=["query-fails", "deactivating", "empty-answer"],
)
def test_a_guest_not_read_as_inactive_or_failed_after_the_stop_keeps_everything(bed, env):
    _converged(bed)
    bed.run_guest("install", FAKE_INSTANCE_ID="ubu2404-chaos-2")
    # The marker reads inactive: an answer that was dropped or defaulted to the marker would let
    # the reseed go on, so the refusal proves the answer itself was read.
    bed.set_active(UNIT, False)
    before = bed.snapshot()
    run = bed.run_guest("start", fail_on=STOP, FAKE_INSTANCE_ID="ubu2404-chaos-2", **env)
    assert run.returncode == 1
    assert "not inactive or failed" in run.stderr
    assert [c for c in run.calls if c.startswith(("rm ", "mv "))] == []
    assert bed.snapshot() == before


def test_a_failed_unit_is_stopped_enough_for_the_reseed(bed):
    _converged(bed)
    bed.run_guest("install", FAKE_INSTANCE_ID="ubu2404-chaos-2")
    run = bed.run_guest("start", STUB_SHOW_STATE="failed", FAKE_INSTANCE_ID="ubu2404-chaos-2")
    assert run.returncode == 0, run.stderr


# --- a seed that is not a directory -------------------------------------------------------


@pytest.mark.parametrize("name", ["seed", "seed.new"])
@pytest.mark.parametrize("kind", ["file", "dangling-link"])
def test_a_seed_that_is_not_a_directory_is_refused_before_the_reseed_decision(bed, name, kind):
    _converged(bed)
    bed.run_guest("install", FAKE_INSTANCE_ID="ubu2404-chaos-2")
    target = bed.home / name
    for child in target.iterdir():
        child.unlink()
    target.rmdir()
    if kind == "file":
        target.write_text("not a seed\n")
    else:
        target.symlink_to(bed.home / "nowhere")
    before = bed.snapshot()
    run = bed.run_guest("start", FAKE_INSTANCE_ID="ubu2404-chaos-2")
    assert run.returncode == 1
    assert "is not a directory" in run.stderr
    assert _changes(run) == []
    assert bed.snapshot() == before
    for survivor in ("ubu2404.qcow2", "seed.iso"):
        assert (bed.home / survivor).exists()


# --- a waiting image counts whenever the image is gone ------------------------------------


# --- the guest-files directory: a runner downloads nothing ----------------------------------

IMAGE = "ubuntu-24.04-server-cloudimg-amd64.img"


def _updates(run) -> "list[str]":
    return [c for c in run.calls if c.startswith("apt-get") and c.endswith(" update")]


def test_with_the_directory_the_image_is_copied_from_it_and_nothing_is_downloaded(bed):
    seed_directory(bed, {IMAGE: IMAGE_BYTES})
    run = bed.run_guest("install")
    assert run.returncode == 0, run.stderr
    assert bed.calls_matching(run, "curl") == []
    assert _updates(run) == []
    assert (bed.home / IMAGE).read_bytes() == IMAGE_BYTES
    assert not list(bed.home.glob("*.part"))
    assert f"chown vagrant:vagrant {bed.home}/{IMAGE}.part" in run.calls


def test_with_the_directory_the_whole_run_is_what_a_download_makes(tmp_path):
    """The directory changes where the image comes from and nothing else: the files of the run."""
    seeded, plain = ChaosGuestBed(tmp_path / "a"), ChaosGuestBed(tmp_path / "b")
    for bed in (seeded, plain):
        bed.seed()
    seed_directory(seeded, {IMAGE: IMAGE_BYTES})
    _converged(seeded)
    _converged(plain)
    left = {k: v for k, v in seeded.tree().items() if "guest-files" not in k}
    assert left.keys() == plain.tree().keys()
    assert left == plain.tree()


def test_without_the_directory_the_image_is_downloaded_as_it_always_was(bed):
    run = bed.run_guest("install")
    assert run.returncode == 0, run.stderr
    pin = next(pin for pin in IMAGES if pin.arch == "amd64")
    assert bed.calls_matching(run, "curl") == [f"curl -fL -o {bed.home}/{IMAGE}.part {pin.url}"]


def test_an_image_the_directory_lacks_fails_the_run_naming_it_and_downloads_nothing(bed):
    seed_directory(bed, {"another-file": b"x"})
    run = bed.run_guest("install")
    assert run.returncode == 1
    assert f"has no {IMAGE}" in run.stderr
    assert "nothing is downloaded in its place" in run.stderr
    assert bed.calls_matching(run, "curl") == []
    assert not (bed.home / IMAGE).exists()


def test_a_directory_with_no_manifest_is_refused_naming_it(bed):
    directory = seed_directory(bed, {IMAGE: IMAGE_BYTES})
    (directory / "manifest.sha256").unlink()
    run = bed.run_guest("install")
    assert run.returncode == 1
    assert "has no manifest.sha256" in run.stderr
    assert list(bed.home.glob("ubuntu*")) == []


def test_an_image_that_is_not_its_manifest_sum_is_refused_and_its_copy_removed(bed):
    seed_directory(bed, {IMAGE: IMAGE_BYTES}, sums={IMAGE: "0" * 64})
    run = bed.run_guest("install")
    assert run.returncode == 1
    assert "not the file its manifest records" in run.stderr
    assert list(bed.home.glob("ubuntu*")) == []


def test_an_image_the_manifest_vouches_for_but_the_pin_does_not_is_refused_and_removed(bed):
    seed_directory(bed, {IMAGE: b"another image"})
    run = bed.run_guest("install")
    assert run.returncode == 1
    assert "does not match its pinned checksum" in run.stderr
    assert list(bed.home.glob("ubuntu*")) == []
    assert bed.calls_matching(run, "curl") == []


def test_an_image_already_in_place_is_not_taken_again(bed):
    seed_directory(bed, {IMAGE: IMAGE_BYTES})
    _converged(bed)
    again = bed.run_guest("install")
    assert again.returncode == 0, again.stderr
    assert bed.calls_matching(again, "curl") == []
    assert f"chown vagrant:vagrant {bed.home}/{IMAGE}.part" not in again.calls


def test_fetch_downloads_the_pinned_image_into_the_directory_it_is_given(bed, tmp_path):
    out = tmp_path / "out"
    run = bed.run_guest("fetch", str(out))
    assert run.returncode == 0, run.stderr
    pin = next(pin for pin in IMAGES if pin.arch == "amd64")
    assert bed.calls_matching(run, "curl") == [f"curl -fL -o {out}/{IMAGE} {pin.url}"]
    assert (out / IMAGE).read_bytes() == IMAGE_BYTES
    assert not bed.home.exists() or not (bed.home / IMAGE).exists(), "fetch installs nothing"


def test_fetch_refuses_an_image_that_misses_its_pin_and_removes_it(bed, tmp_path):
    (bed.state / "curl-gives").write_bytes(b"not the image")
    out = tmp_path / "out"
    run = bed.run_guest("fetch", str(out))
    assert run.returncode == 1
    assert "does not match its pinned checksum" in run.stderr
    assert not (out / IMAGE).exists()


def test_fetch_needs_a_directory(bed):
    run = bed.run_guest("fetch")
    assert run.returncode == 1
    assert "usage: chaos.sh fetch DIR" in run.stderr


# --- a test4 that was provisioned before the module guests existed -----------------------


def _golden(name: str) -> str:
    return (GOLDEN / name).read_text()


def _provisioned_before_the_module_guests(bed: ChaosGuestBed) -> str:
    """Make *bed* what the old script left on an arm64 test4 that runs the guest on TCG.

    The files are the goldens (what the renderer wrote before the module guests joined the table),
    the record is their hash as `_lib.sh` took it, written here without the script's own
    functions, and the unit is active. Returns that record's text.
    """
    home = bed.home
    seed = home / "seed"
    seed.mkdir(parents=True)
    (home / "ubuntu-24.04-server-cloudimg-arm64.img").write_bytes(IMAGE_BYTES)
    (home / "ubu2404.qcow2").write_text("the guest's disk\n")
    (home / "seed.iso").write_text("the seed iso\n")
    wrapper = bed.root / WRAPPER
    wrapper.write_text(_golden("wrapper-arm64-tcg.sh"))
    wrapper.chmod(0o755)
    unit = bed.root / "etc/systemd/system" / UNIT
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text(_golden("unit.service"))
    for name in ("user-data", "meta-data", "network-config"):
        (seed / name).write_text(_golden(name))
    conf = bed.root / "etc/systemd/journald.conf.d/otto-chaos.conf"
    conf.parent.mkdir(parents=True, exist_ok=True)
    conf.write_text("[Journal]\nSystemMaxUse=200M\n")
    (bed.state / "enabled").mkdir()
    (bed.state / "enabled" / UNIT).write_text("")
    bed.set_active(UNIT, True)
    parts = [wrapper, unit, seed / "user-data", seed / "meta-data", seed / "network-config"]
    record = hashlib.sha256(b"".join(path.read_bytes() for path in parts)).hexdigest() + "\n"
    bed.record.write_text(record)
    for path in (unit, conf, bed.record):
        path.chmod(0o644)  # as the script leaves them, whatever the umask of this run
    return record


def test_an_active_old_installation_sees_no_stop_restart_reseed_or_new_disk(tmp_path):
    bed = ChaosGuestBed(tmp_path, arch="arm64")
    bed.seed()
    record = _provisioned_before_the_module_guests(bed)
    before = bed.snapshot()
    install, start = _converged(bed)
    assert bed.record.read_text() == record, "the record's bytes are as they were"
    assert _fingerprint(bed) == record.strip(), "the files hash as they did"
    calls = [*install.calls, *start.calls]
    # bed_put removes its own temporary file (the unit's name and a dot and six characters)
    # when the text it was given is the text that is there: that is no change of the unit.
    own_temp = re.compile(r"rm -f \S*\.service\.\w{6}")
    assert [
        c
        for c in calls
        if UNIT in c and not c.startswith("systemctl is-") and not own_temp.fullmatch(c)
    ] == []
    assert [c for c in calls if re.match(r"systemctl (stop|restart|start|daemon-reload)", c)] == [
        "systemctl start systemd-journald"
    ], "the journal is started as it always was; no guest and no reload"
    assert [c for c in calls if c.startswith(("cloud-localds", "qemu-img", "curl"))] == []
    assert [c for c in calls if c.startswith("rm ") and ("qcow2" in c or ".iso" in c)] == []
    assert bed.snapshot() == before, "no file is written, replaced or touched"
