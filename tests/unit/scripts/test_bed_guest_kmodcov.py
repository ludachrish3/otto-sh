"""scripts/bed/guests/kmodcov.sh: what the old-kernel guests' script installs on a VM and in test1's
container, and that it starts no guest.

The real script runs in a scratch root with the system commands stubbed (see
``_bed_guest_harness``), against the real guest table, build recipe and pins. Only a guest's two
downloaded files are stood in for: the stub ``python3`` answers the helper's ``asset`` verb with a
file that holds the asset's name.

``data/kmodcov_guests`` holds what test1's provisioning wrote when its text was in the
Vagrantfile: the script was held to it when it took that text over, and is held to it since.
"""

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from scripts.bed import runner_bed
from tests._fixtures.kmodcov_guests import (
    GUESTS,
    TEST1_NETS,
    installed_assets,
    kernel_entry,
    load_guest_recipe,
)
from tests._fixtures.paths import TESTS_ROOT
from tests.unit.scripts._bed_guest_harness import KVM_STUBS, GuestScriptBed, exec_command
from tests.unit.scripts.test_bed_provision import _evaluate, _need_tool
from tests.unit.scripts.test_runner_bed import _happy

pytestmark = pytest.mark.interpreter_agnostic

HELPER = "tests/_fixtures/kmodcov_guests.py"
READS = (
    HELPER,
    "tests/_fixtures/kmodcov_guest_pins.json",
    "scripts/kmodcov_guests/recipe.json",
)
SOURCED = ("scripts/bed/guests/_kvm.sh", "scripts/bed/guests/_seed.sh")
HOME = "home/vagrant/kmodcov-guests"
DATA = TESTS_ROOT / "unit" / "scripts" / "data" / "kmodcov_guests"
RUN_SH = TESTS_ROOT / "unit" / "host" / "data" / "kmodcov_run_sh"
KERNELS = {
    kernel: sorted([kernel, *(f"{kernel}-{name}" for name in entry.get("variants", {}))])
    for kernel, entry in load_guest_recipe()["kernels"].items()
}
"""Each kernel of the build recipe and its guests, read from the recipe's own text."""
TAP_HELPER = "usr/local/sbin/kmodcov-guest-tap"
TEMPLATE = "etc/systemd/system/kmodcov-guest@.service"

_STUBS = {
    **KVM_STUBS,
    # As the real one does, it gives the command none of the caller's variables of this kind.
    "sudo": "unset OTTO_KMODCOV_NO_PULL OTTO_KMODCOV_GUEST_CACHE\n" + KVM_STUBS["sudo"],
    # A guest's files are downloaded by one verb of the helper; the rest of the helper is real.
    "python3": """
echo "python3 $*" >> "$STUB_STATE/log"
if [ "$2" = asset ]; then
    echo "cache=${OTTO_KMODCOV_GUEST_CACHE-unset}" >> "$STUB_STATE/log"
    echo "asset $3 no_pull=${OTTO_KMODCOV_NO_PULL-unset}" >> "$STUB_STATE/log"
    [ -z "$STUB_REAL_ASSETS" ] || exec /usr/bin/python3 "$@"
    [ "$3" != "$STUB_NO_ASSET" ] || { echo "$3: no such release" >&2; exit 1; }
    mkdir -p "$STUB_STATE/assets"
    echo "the bytes of $3" > "$STUB_STATE/assets/$3"
    echo "$STUB_STATE/assets/$3"
    exit 0
fi
exec /usr/bin/python3 "$@"
""",
    # The machine of the tests has no login `vagrant` to give a file to: the owner is logged.
    "install": """
echo "install $*" >> "$STUB_STATE/log"
dir= mode=0755
while :; do
    case "$1" in
    -d) dir=1; shift ;;
    -o | -g) shift 2 ;;
    -m) mode=$2; shift 2 ;;
    *) break ;;
    esac
done
[ -z "$dir" ] || exec mkdir -p "$@"
exec /usr/bin/install -m "$mode" "$@"
""",
    # Every TAP is absent until it is made; base.sh reads the host's own addresses.
    "ip": """
echo "ip $*" >> "$STUB_STATE/log"
[ "$1 $2" != "link show" ] || exit 1
[ "$1" != -o ] || cat "$STUB_STATE/ip.out"
""",
    # The logins' passwords, which base.sh reads, and the groups, which _kvm.sh reads.
    "getent": """
echo "getent $*" >> "$STUB_STATE/log"
case "$1" in
shadow) [ -e "$STUB_STATE/shadow/$2" ] && echo "$2:$(cat "$STUB_STATE/shadow/$2"):19000::::::" ;;
group) [ -e "$STUB_STATE/group-ids/$2" ] && echo "$(cat "$STUB_STATE/group-ids/$2"):x:$2:" ;;
*) exit 2 ;;
esac
""",
}


class KmodcovBed(GuestScriptBed):
    """A bare test1 with kmodcov.sh's checkout."""

    def __init__(self, root: Path, *, checkout: "Path | None" = None) -> None:
        super().__init__(root, "kmodcov.sh", files=READS, stubs=_STUBS, checkout=checkout)
        for directory in ("dev", "home/vagrant", "usr/local/sbin"):
            (self.root / directory).mkdir(parents=True, exist_ok=True)
        (self.state / "installed").write_text("python3\nqemu-system-x86\n")

    @property
    def guests(self) -> "list[str]":
        """The ids of the guests that are installed."""
        home = self.root / HOME
        return sorted(path.name for path in home.iterdir()) if home.is_dir() else []

    def run_sh(self, gid: str) -> str:
        return (self.root / HOME / gid / "run.sh").read_text()


def _installed(bed: KmodcovBed) -> "dict[str, list[str]]":
    """Every file the guests' provisioning left: its mode, its owner and the hash of its bytes.

    A ``run.sh`` has no hash: its bytes are held by the text goldens of ``RUN_SH`` alone, so a
    change of a guest's command line changes one golden."""
    given = set()
    for call in bed._calls():
        words = call.split()
        if words[0] == "chown" or (words[0] == "install" and "vagrant" in words):
            given |= {word.removesuffix(".part").removesuffix(".new") for word in words}
    found = {}
    for top in (HOME, "usr/local/sbin", "etc/systemd/system"):
        for path in sorted((bed.root / top).rglob("*")):
            if path.is_file():
                row = [
                    oct(path.stat().st_mode & 0o777),
                    "vagrant" if str(path) in given else "root",
                ]
                if path.name != "run.sh":
                    body = path.read_bytes().replace(str(bed.root).encode(), b"")
                    row.append(hashlib.sha256(body).hexdigest())
                found[f"/{path.relative_to(bed.root)}"] = row
    return found


def _assert_the_vms_files(bed: KmodcovBed) -> None:
    """The bed holds exactly what the provisioning always left on test1, and no other file."""
    assert bed.guests == sorted(GUESTS)
    for gid in GUESTS:
        assert bed.run_sh(gid) == (RUN_SH / f"{gid}.sh").read_text(), gid
    for written in (TAP_HELPER, TEMPLATE):
        assert (bed.root / written).read_text() == (DATA / Path(written).name).read_text()
    golden = json.loads((DATA / "installed.json").read_text())
    assert len(golden) == 4 * len(GUESTS) + 2, "four files a guest, the TAP helper and the unit"
    assert _installed(bed) == golden


def _provisioner() -> str:
    """The shell of test1's provisioner ``kmodcov-guests``, as Ruby renders the Vagrantfile's."""
    _need_tool("ruby")
    with tempfile.TemporaryDirectory() as scratch:
        out, _warning = _evaluate(Path(scratch), "test1")
    [inline] = [text for name, text in out["inline"]["test1"] if name == "kmodcov-guests"]
    return inline


@pytest.fixture
def bed(tmp_path: Path) -> KmodcovBed:
    return KmodcovBed(tmp_path)


def _started(calls: "list[str]") -> "list[str]":
    """The calls that start, restart or enable a unit."""
    return [c for c in calls if re.match(r"systemctl (start|restart|enable)\b", c)]


# --- the VM -------------------------------------------------------------------------------


def test_on_the_vm_every_guest_gets_the_bytes_the_provisioning_always_wrote(bed):
    """The provisioner's own shell, as Vagrant runs it: every file of the twenty-eight guests, the
    TAP helper and the unit have the bytes, the mode and the owner they had before."""
    run = bed.run_inline(_provisioner())
    assert run.returncode == 0, run.stderr
    _assert_the_vms_files(bed)
    made = [c for c in run.calls if c.startswith("install -d ")]
    owned = f"install -d -o vagrant -g vagrant {bed.root}/{HOME}"
    assert made == [owned, *(f"{owned}/{gid}" for gid in GUESTS)], "vagrant's, the parent first"


def test_asked_for_emulation_the_files_are_the_vms(bed):
    assert [run.returncode for run in bed.converge(BED_ACCEL="tcg")] == [0, 0]
    _assert_the_vms_files(bed)


def test_the_vm_starts_and_enables_no_guest_and_has_every_guests_tap(bed):
    run = bed.run_inline(_provisioner())
    assert _started(run.calls) == []
    assert "systemctl daemon-reload" in run.calls, "systemd knows the template"
    made = [c.split()[4] for c in run.calls if c.startswith("ip tuntap add dev")]
    assert sorted(made) == sorted(f"kgeth-{n}" for n in range(1, len(GUESTS) + 1))
    addressed = [c for c in run.calls if c.startswith("ip addr replace")]
    assert addressed == [
        f"ip addr replace {TEST1_NETS[gid].hop_ip}/30 dev {TEST1_NETS[gid].tap}" for gid in GUESTS
    ], "test1's side of each guest's /30"


def test_a_second_run_writes_no_file_and_reloads_nothing(bed):
    bed.converge()
    before = bed.snapshot()
    install, start = bed.converge()
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)
    assert bed.snapshot() == before
    assert "systemctl daemon-reload" not in install.calls + start.calls


def test_the_provisioner_checks_for_every_file_the_script_reads():
    inline = _provisioner()
    assert "bash /vagrant/scripts/bed/guests/kmodcov.sh install ''" in inline
    assert inline.index("kmodcov.sh install") < inline.index("kmodcov.sh start")
    checked = re.search(r"for f in (.*?); do", inline).group(1).split()
    assert {*READS, "scripts/bed/guests/kmodcov.sh", *SOURCED} <= set(checked)


def test_an_image_that_changed_is_replaced_and_one_that_did_not_is_left(bed):
    bed.converge()
    stale = bed.root / HOME / "kg54-64" / "bzImage"
    stale.write_text("an older kernel\n")
    run = bed.run_guest("install")
    assert run.returncode == 0, run.stderr
    assert stale.read_text() == "the bytes of kg54-64.bzImage\n"
    copied = [c for c in run.calls if c.startswith("install -m")]
    assert len(copied) == 1, copied
    assert copied[0].endswith(f"{stale}.part"), "beside it, then renamed"


# --- packages -----------------------------------------------------------------------------


def test_a_qemu_that_is_there_is_never_installed_again_and_no_service_is_restarted(bed):
    """test1 runs the BusyBox guests under the same QEMU: an upgrade of it had needrestart
    restart them."""
    assert not [c for c in bed.run_guest("install").calls if c.startswith("apt-get")]
    (bed.state / "installed").write_text("python3\n")
    (bed.stubs / "apt-get").write_text(
        '#!/bin/sh\necho "apt-get $* suspend=$NEEDRESTART_SUSPEND" >> "$STUB_STATE/log"\n'
    )
    run = bed.run_guest("packages")
    assert run.returncode == 0, run.stderr
    [install] = [c for c in run.calls if " install " in c]
    assert install.endswith("install qemu-system-x86 suspend=1")


# --- the kernel ---------------------------------------------------------------------------


@pytest.mark.parametrize("kernel", list(KERNELS))
def test_a_named_kernel_installs_its_own_guests_and_no_other(bed, kernel):
    install, start = bed.converge(BED_KMODCOV_KERNEL=kernel)
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)
    assert bed.guests == KERNELS[kernel]
    made = [c for c in start.calls if c.startswith("ip tuntap add dev")]
    assert len(made) == len(KERNELS[kernel])


@pytest.mark.parametrize("kernel", ["kg999-64", "kg54-64-plain", "5.4"])
def test_an_unknown_kernel_fails_either_verb_naming_it_and_writes_nothing(bed, kernel):
    for verb in ("install", "start"):
        run = bed.run_guest(verb, BED_KMODCOV_KERNEL=kernel)
        assert run.returncode == 1
        assert f"{kernel} is not a kernel" in run.stderr
    assert bed.guests == []
    assert _installed(bed) == {}


def test_a_download_that_fails_fails_the_install(bed):
    run = bed.run_guest("install", STUB_NO_ASSET="kg54-64.bzImage", BED_KMODCOV_KERNEL="kg54-64")
    assert run.returncode == 1
    assert "no such release" in run.stderr
    assert not (bed.root / HOME / "kg54-64" / "bzImage").exists()


@pytest.mark.parametrize(("given", "seen"), [({}, "unset"), ({"OTTO_KMODCOV_NO_PULL": "1"}, "1")])
def test_a_refusal_of_downloads_reaches_the_helper_that_runs_as_vagrant(bed, given, seen):
    run = bed.run_guest("install", BED_KMODCOV_KERNEL="kg44-64", **given)
    assert run.returncode == 0, run.stderr
    asked = [c for c in run.calls if c.startswith("asset ")]
    assert len(asked) == 2 * len(KERNELS["kg44-64"])
    assert {c.split()[-1] for c in asked} == {f"no_pull={seen}"}
    assert len([c for c in run.calls if c.startswith("sudo -u vagrant ")]) == len(asked)


# --- the directory of a runner's job ----------------------------------------------------------

LANE = {"BED_KMODCOV_KERNEL": "kg44-64", "OTTO_KMODCOV_NO_PULL": "1"}


def _pinned_directory(bed: KmodcovBed, kernel: str) -> Path:
    """The mounted directory of *kernel*'s files, and a checkout whose pins are those files'."""
    where = bed.root / runner_bed.guest_files_mount().lstrip("/")
    where.mkdir(parents=True)
    pins_file = bed.checkout / "tests/_fixtures/kmodcov_guest_pins.json"
    pins = json.loads(pins_file.read_text())
    for gid in KERNELS[kernel]:
        for name in installed_assets(gid):
            body = f"the bytes of {name}\n".encode()
            (where / name).write_bytes(body)
            pins["assets"][name] = hashlib.sha256(body).hexdigest()
    pins_file.write_text(json.dumps(pins))
    return where


def _in_a_container(bed: KmodcovBed) -> None:
    run_file = bed.root / runner_bed.RUN_FILE.lstrip("/")
    run_file.parent.mkdir(parents=True)
    run_file.write_text("test1 kmodcov\n")


def test_the_files_come_from_the_directory_that_is_mounted_and_it_stays_as_it_is(bed):
    _in_a_container(bed)
    where = _pinned_directory(bed, "kg44-64")
    before = {path.name: path.stat().st_mtime_ns for path in where.iterdir()}
    run = bed.run_guest("install", STUB_REAL_ASSETS="1", **LANE)
    assert run.returncode == 0, run.stderr
    assert {c for c in run.calls if c.startswith("cache=")} == {f"cache={where}"}
    assert bed.guests == KERNELS["kg44-64"]
    for gid in bed.guests:
        kernel = (bed.root / HOME / gid / "bzImage").read_text()
        assert kernel == f"the bytes of {gid}.bzImage\n"
    assert {path.name: path.stat().st_mtime_ns for path in where.iterdir()} == before


@pytest.mark.parametrize("trouble", ["missing", "changed"])
def test_a_file_the_directory_lacks_or_has_wrong_fails_the_install_naming_it(bed, trouble):
    _in_a_container(bed)
    name = "kg44-64-gcov.bzImage"
    path = _pinned_directory(bed, "kg44-64") / name
    pin = hashlib.sha256(path.read_bytes()).hexdigest()
    path.unlink()
    if trouble == "changed":
        path.write_bytes(b"another kernel")
    run = bed.run_guest("install", STUB_REAL_ASSETS="1", **LANE)
    assert run.returncode == 1
    found = {"missing": "no such file", "changed": hashlib.sha256(b"another kernel").hexdigest()}
    for said in (name, pin, found[trouble]):
        assert said in run.stderr
    assert not (bed.root / HOME / "kg44-64-gcov" / "bzImage").exists()


def test_a_container_told_to_download_nothing_fails_without_the_directory(bed):
    _in_a_container(bed)
    run = bed.run_guest("install", **LANE)
    assert run.returncode == 1
    assert "guest-files" in run.stderr
    assert "is not mounted" in run.stderr
    assert not [c for c in run.calls if c.startswith("asset ")]


def test_a_vm_keeps_its_logins_own_cache(bed):
    """It has no directory and no run file, and a refusal of downloads changes nothing in that."""
    for given in ({"BED_KMODCOV_KERNEL": "kg44-64"}, LANE):
        run = bed.run_guest("install", **given)
        assert run.returncode == 0, run.stderr
        assert {c for c in run.calls if c.startswith("cache=")} == {"cache=unset"}


# --- start: a check, and no guest started ---------------------------------------------------


def test_start_starts_no_guest(bed):
    install, start = bed.converge()
    assert _started(install.calls + start.calls) == []
    assert not (bed.state / "active").exists()


@pytest.mark.parametrize("gone", ["bzImage", "initramfs", "run.sh", "tap.env"])
def test_start_names_a_guest_that_is_not_installed(bed, gone):
    bed.run_guest("install", BED_KMODCOV_KERNEL="kg313-64")
    (bed.root / HOME / "kg313-64-gcov" / gone).unlink()
    run = bed.run_guest("start", BED_KMODCOV_KERNEL="kg313-64")
    assert run.returncode == 1
    assert f"kg313-64-gcov/{gone}" in run.stderr
    assert "run install" in run.stderr


def test_start_asks_only_for_the_guests_of_the_kernel_it_is_given(bed):
    bed.run_guest("install", BED_KMODCOV_KERNEL="kg313-64")
    assert bed.run_guest("start", BED_KMODCOV_KERNEL="kg313-64").returncode == 0
    every = bed.run_guest("start")
    assert every.returncode == 1
    assert "kg2616-64/" in every.stderr


# --- KVM ------------------------------------------------------------------------------------


def test_with_kvm_every_guest_runs_on_it_with_the_cpu_and_vendor_of_its_architecture(bed):
    bed.kvm("join")
    install, start = bed.converge(BED_ACCEL="kvm")
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)
    cpus = {"i386": "qemu32,vendor=GenuineIntel", "x86_64": "qemu64,vendor=AuthenticAMD"}
    recipe = load_guest_recipe()
    for gid in GUESTS:
        arch = kernel_entry(recipe, gid)["arch"]
        command = exec_command(bed.run_sh(gid))
        assert command[1:6] == [f"qemu-system-{arch}", "-accel", "kvm", "-cpu", cpus[arch]], gid
        emulated = exec_command((RUN_SH / f"{gid}.sh").read_text())
        assert [*command[:2], *command[6:]] == emulated, "nothing else differs"
    assert "usermod -aG hostkvm vagrant" in install.calls


@pytest.mark.parametrize(
    ("mode", "said"),
    [(None, "does not exist"), ("never", "still cannot open"), ("busy", "not even by root")],
)
def test_with_kvm_and_no_usable_device_the_run_fails_naming_it_and_installs_no_guest(
    bed, mode, said
):
    bed.kvm(mode)
    run = bed.run_guest("install", BED_ACCEL="kvm")
    assert run.returncode == 1
    assert "BED_ACCEL=kvm but" in run.stderr
    assert "/dev/kvm" in run.stderr
    assert said in run.stderr
    assert bed.guests == []


def test_start_refuses_a_device_the_login_lost(bed):
    bed.kvm("open")
    bed.run_guest("install", BED_ACCEL="kvm")
    bed.kvm("never")
    run = bed.run_guest("start", BED_ACCEL="kvm")
    assert run.returncode == 1
    assert "/dev/kvm" in run.stderr


@pytest.mark.parametrize(("wrote", "asked"), [("tcg", "kvm"), ("kvm", "tcg")])
def test_start_refuses_guests_installed_for_the_other_accelerator(bed, wrote, asked):
    bed.kvm("open")
    assert bed.run_guest("install", BED_ACCEL=wrote).returncode == 0
    run = bed.run_guest("start", BED_ACCEL=asked)
    assert run.returncode == 1
    assert f"for BED_ACCEL={asked}" in run.stderr


def test_an_accelerator_that_is_neither_is_refused(bed):
    run = bed.run_guest("install", BED_ACCEL="hvf")
    assert run.returncode == 1
    assert "BED_ACCEL is 'hvf'" in run.stderr


def test_the_script_runs_on_a_bed_host_only(bed):
    for verb in ("install", "start"):
        run = bed.run_guest(verb, STUB_HOSTNAME="otto")
        assert run.returncode == 1
        assert "is not a host of the bed" in run.stderr
    assert bed.guests == []


# --- from the lane to the container -----------------------------------------------------------


def _boot(bed: KmodcovBed, run_file: Path) -> "subprocess.CompletedProcess[str]":
    """Boot test1's container with *run_file*: the real boot script, roles and guest script."""
    for path in ("scripts/bed/provision", "scripts/bed/hosts.py", "scripts/bed/image/boot.sh"):
        bed.copy_into_checkout(path)
    mounted = bed.root / runner_bed.RUN_FILE.lstrip("/")
    mounted.parent.mkdir(parents=True)
    shutil.copy(run_file, mounted)
    return subprocess.run(
        ["bash", str(bed.checkout / "scripts/bed/image/boot.sh")],
        capture_output=True,
        text=True,
        check=False,
        cwd=bed.root,
        env={
            "PATH": f"{bed.stubs}:/usr/bin:/bin",
            "BED_SYSROOT": str(bed.root),
            "STUB_STATE": str(bed.state),
            "STUB_MACHINE": "x86_64",
            "LC_ALL": "C",
        },
    )


@pytest.mark.parametrize("kernel", ["", "kg2616-32", "kg313-64"])
def test_the_lanes_kernel_ends_as_exactly_its_guests_in_the_container(
    bed, tmp_path, monkeypatch, kernel
):
    """Through the run file the bring-up writes and the boot script that reads it."""
    monkeypatch.setattr(runner_bed, "RUN_DIR", tmp_path / "run")
    monkeypatch.setattr(runner_bed, "BED_FILE", tmp_path / "run" / "bed.json")
    monkeypatch.setenv("BED_LABS", "kmodcov")
    monkeypatch.setenv("BED_KMODCOV_KERNEL", kernel)
    for name in ("BED_ACCEL", "BED_COPIES"):
        monkeypatch.delenv(name, raising=False)
    runner_bed.up(_happy(["test1"]), timeout_s=5, poll_s=0.01)
    bed.kvm("join")
    done = _boot(bed, tmp_path / "run" / "test1")
    assert done.returncode == 0, done.stderr
    assert bed.guests == (KERNELS[kernel] if kernel else sorted(GUESTS))
    assert all("    -accel kvm \\\n" in bed.run_sh(gid) for gid in bed.guests)
    assert "otto-bed: kmodcov start" in done.stdout
    assert not [c for c in _started(bed._calls()) if "kmodcov" in c]
