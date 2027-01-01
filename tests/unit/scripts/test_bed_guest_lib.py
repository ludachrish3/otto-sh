"""scripts/bed/guests/_lib.sh: the one rule for when a guest restarts, driven through the scripts.

The BusyBox, Zephyr and reboot-guest scripts decide a restart through the same functions; each case
below is given to both with the same input, and a script that decided it for itself would answer
one of them differently. What each script writes and the details of its guests are tested beside
each script (``test_bed_guest_busybox``, ``test_bed_guest_zephyr``, ``test_bed_guest_chaos``).
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from scripts.build_busybox_guest_images import GUEST_TABLE
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._bed_guest_harness import GuestBed, GuestScriptBed, seed_directory
from tests.unit.scripts._bed_guest_harness import restarts as _restarts
from tests.unit.scripts._chaos_guest_harness import UNIT as CHAOS_UNIT
from tests.unit.scripts._chaos_guest_harness import ChaosGuestBed, ModuleGuestBed
from tests.unit.scripts._zephyr_guest_harness import GUESTS, ZephyrGuestBed

pytestmark = pytest.mark.interpreter_agnostic


def restarts(run) -> "list[str]":
    """The guests' units a run restarted: the journal's restart (the reboot guest's script caps it)
    is not a guest."""
    return [unit for unit in _restarts(run) if unit != "systemd-journald"]


@dataclass
class Case:
    """A bed with guests, the units they run, and what the case's script calls its two verbs."""

    bed: GuestScriptBed
    units: "list[str]"
    install: str
    start: str
    index: int
    """Which guest a case edits."""
    record: "Callable[[int], Path]"
    """Where the record of the guest at an index is."""

    def unit_file(self) -> Path:
        return self.bed.root / "etc/systemd/system" / self.units[self.index]

    def converge(self, **env: str):
        return (
            self.bed.run_guest(self.install, **env),
            self.bed.run_guest(self.start, **env),
        )

    def restart_call(self) -> str:
        return f"systemctl restart {self.units[self.index]}"


def _busybox(tmp_path: Path) -> Case:
    bed = GuestBed(tmp_path)
    bed.seed()
    units = [f"busybox-qemu-{guest.version}.service" for guest in GUEST_TABLE]
    versions = [guest.version for guest in GUEST_TABLE]
    return Case(bed, units, "install", "start", 2, lambda i: bed.bed / f"started-{versions[i]}")


def _zephyr(tmp_path: Path) -> Case:
    bed = ZephyrGuestBed(tmp_path)
    bed.prepare()
    units = [f"zephyr-qemu-{guest['unit']}.service" for guest in GUESTS]
    return Case(
        bed, units, "install-guests", "start-guests", 2, lambda i: bed.record(GUESTS[i]["unit"])
    )


def _chaos(tmp_path: Path) -> Case:
    bed = ChaosGuestBed(tmp_path)
    bed.seed()
    return Case(bed, [CHAOS_UNIT], "install", "start", 0, lambda i: bed.record)


@pytest.fixture(params=[_busybox, _zephyr, _chaos], ids=["busybox", "zephyr", "chaos"])
def case(request, tmp_path) -> Case:
    found = request.param(tmp_path)
    install, start = found.converge()
    assert (install.returncode, start.returncode) == (0, 0), (install.stderr, start.stderr)
    assert restarts(start) == found.units, "a first start restarts every guest"
    return found


def test_a_second_run_restarts_nothing_loads_nothing_and_writes_nothing(case):
    before = case.bed.snapshot()
    install, start = case.converge()
    assert (install.returncode, start.returncode) == (0, 0)
    assert restarts(start) == []
    assert [c for c in start.calls if c.startswith("systemctl daemon-reload")] == []
    assert case.bed.snapshot() == before


def test_an_edited_unit_file_restarts_that_guest_alone_after_a_reload(case):
    path = case.unit_file()
    path.write_text(path.read_text() + "# edited\n")
    start = case.bed.run_guest(case.start)
    assert restarts(start) == [case.units[case.index]]
    assert start.calls.index("systemctl daemon-reload") < start.calls.index(case.restart_call())


def test_a_stopped_guest_is_restarted_alone_after_a_reload(case):
    case.bed.set_active(case.units[case.index], False)
    start = case.bed.run_guest(case.start)
    assert restarts(start) == [case.units[case.index]]
    assert start.calls.index("systemctl daemon-reload") < start.calls.index(case.restart_call())


def test_a_failed_restart_then_a_revert_reloads_before_restarting(case):
    path = case.unit_file()
    original = path.read_text()
    path.write_text(original + "# edited\n")
    failed = case.bed.run_guest(case.start, fail_on=case.restart_call())
    assert failed.returncode != 0
    path.write_text(original)
    start = case.bed.run_guest(case.start)
    assert start.returncode == 0, start.stderr
    assert restarts(start) == [case.units[case.index]]
    assert start.calls.index("systemctl daemon-reload") < start.calls.index(case.restart_call())


def test_a_start_cut_off_after_the_restart_restarts_the_guest_again_after_a_revert(case):
    path = case.unit_file()
    original = path.read_text()
    path.write_text(original + "# edited\n")
    cut = case.bed.run_guest(case.start, kill_after=case.restart_call())
    assert cut.returncode == -9, "the cut was not reached"
    path.write_text(original)
    start = case.bed.run_guest(case.start)
    assert restarts(start) == [case.units[case.index]]
    assert "systemctl daemon-reload" in start.calls


def test_a_start_cut_off_at_the_reload_is_repaired_by_the_next(case):
    path = case.unit_file()
    path.write_text(path.read_text() + "# edited\n")
    cut = case.bed.run_guest(case.start, kill_on="systemctl daemon-reload")
    assert cut.returncode == -9, "the cut was not reached"
    start = case.bed.run_guest(case.start)
    assert restarts(start) == [case.units[case.index]]
    assert restarts(case.bed.run_guest(case.start)) == []


def test_a_missing_file_stops_start_naming_it_before_any_unit_or_record_is_touched(case):
    path = case.unit_file()
    before = case.bed.snapshot()
    path.unlink()
    run = case.bed.run_guest(case.start)
    assert run.returncode == 1
    assert path.name in run.stderr
    assert [c for c in run.calls if c.startswith("systemctl")] == []
    gone = path.relative_to(case.bed.root).as_posix()
    assert case.bed.snapshot() == {name: row for name, row in before.items() if name != gone}


def test_a_guest_that_did_not_come_up_is_not_recorded_as_started(case):
    path = case.unit_file()
    path.write_text(path.read_text() + "# edited\n")
    case.bed.set_active(case.units[case.index], False)
    start = case.bed.run_guest(case.start, restart_leaves_down=True)
    assert start.returncode == 1, "a guest left down is a failed provision"
    unit = case.units[case.index]
    assert f"{unit} is not active after its restart" in start.stderr
    assert restarts(start) == [unit]
    assert not case.record(case.index).exists()
    if len(case.units) > 1:
        assert case.record(0).exists(), "the guests that are up keep their records"
    again = case.bed.run_guest(case.start)
    assert restarts(again) == [case.units[case.index]]


# --- only a bed host is changed (guest_need_bed_host) ---------------------------------------------

_BED_HOSTS = sorted(
    host["name"]
    for host in json.loads((CHECKOUT_ROOT / "scripts/bed/hosts.json").read_text())["host"].values()
)
_VERBS = {
    "busybox": ("install", "start"),
    "zephyr": ("install", "start", "install-guests", "start-guests"),
    "chaos": ("install", "start"),
}
"""The verbs that change a machine ask the guard; `packages` does not (an image build runs it)."""


def _fresh(tmp_path: Path, which: str) -> Case:
    """A bed of that script before its first run."""
    return {"busybox": _busybox, "zephyr": _zephyr, "chaos": _chaos}[which](tmp_path)


@pytest.mark.parametrize("which", ["busybox", "zephyr", "chaos"])
@pytest.mark.parametrize("name", ["otto", "otto.dev", "", "nonsense", "test10", "TEST1"])
def test_a_machine_that_is_not_a_bed_host_is_refused_before_anything_is_touched(
    tmp_path, which, name
):
    found = _fresh(tmp_path, which)
    before = found.bed.snapshot()
    for verb in _VERBS[which]:
        run = found.bed.run_guest(verb, STUB_HOSTNAME=name)
        assert run.returncode == 1, (verb, run.stderr)
        assert f"'{name.split('.')[0]}' is not a host of the bed" in run.stderr, verb
        assert run.calls == [], verb
    assert found.bed.snapshot() == before


@pytest.mark.parametrize("which", ["busybox", "zephyr", "chaos"])
@pytest.mark.parametrize("name", [*_BED_HOSTS, "test1.lab.example"])
def test_each_bed_hosts_own_name_passes_the_guard_with_or_without_a_domain(tmp_path, which, name):
    found = _fresh(tmp_path, which)
    run = found.bed.run_guest(_VERBS[which][0], STUB_HOSTNAME=name)
    assert "is not a host of the bed" not in run.stderr
    assert "hosts.json is missing" not in run.stderr


@pytest.mark.parametrize(
    "spaced",
    ['"name" : "{n}"', '"name"\t:\t"{n}"', '"name":"{n}"', '"name"  :\n   "{n}"'],
    ids=["space", "tab", "none", "newline"],
)
@pytest.mark.parametrize("which", ["busybox", "zephyr", "chaos"])
def test_the_guard_reads_any_whitespace_around_the_colon_and_still_the_whole_name(
    tmp_path, which, spaced
):
    found = _fresh(tmp_path, which)
    path = found.bed.checkout / "scripts/bed/hosts.json"
    path.write_text('{"host": {"k": {' + spaced.format(n="otto") + "}}}")
    ok = found.bed.run_guest(_VERBS[which][0], STUB_HOSTNAME="otto")
    assert "is not a host of the bed" not in ok.stderr
    for name in ("ott", "otto2", "ottoo"):
        run = found.bed.run_guest(_VERBS[which][0], STUB_HOSTNAME=name)
        assert run.returncode == 1, name
        assert "is not a host of the bed" in run.stderr, name


@pytest.mark.parametrize("which", ["busybox", "zephyr", "chaos"])
@pytest.mark.parametrize("name", ["buildkitsandbox", "otto", ""])
def test_packages_passes_the_guard_on_any_machine_even_with_no_host_list(tmp_path, which, name):
    """An image build runs `packages` on a machine that is no bed host and has no hosts.json."""
    found = _fresh(tmp_path, which)
    (found.bed.checkout / "scripts/bed/hosts.json").unlink()
    run = found.bed.run_guest("packages", STUB_HOSTNAME=name)
    assert run.returncode == 0, run.stderr
    assert "not a host of the bed" not in run.stderr
    assert "hosts.json is missing" not in run.stderr


@pytest.mark.parametrize("which", ["busybox", "zephyr", "chaos"])
def test_a_missing_host_list_refuses_every_verb_before_anything_is_touched(tmp_path, which):
    found = _fresh(tmp_path, which)
    (found.bed.checkout / "scripts/bed/hosts.json").unlink()
    before = found.bed.snapshot()
    for verb in _VERBS[which]:
        run = found.bed.run_guest(verb)
        assert run.returncode == 1, verb
        assert "hosts.json is missing" in run.stderr, verb
        assert run.calls == [], verb
    assert found.bed.snapshot() == before


# --- the shared stubs: what the tests of the scripts rely on ------------------------------------


def _units(bed, **files: str) -> None:
    directory = bed.root / "etc/systemd/system"
    directory.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (directory / name).write_text(text)


def test_a_failing_stop_leaves_the_unit_active_and_any_other_failing_command_leaves_it_down(
    tmp_path,
):
    bed = ZephyrGuestBed(tmp_path)
    bed.set_active("a.service", True)
    stop = bed.run_inline("systemctl stop a.service", STUB_FAIL_ON="systemctl stop a.service")
    assert stop.returncode == 1
    assert (bed.state / "active/a.service").exists()
    restart = bed.run_inline(
        "systemctl restart a.service", STUB_FAIL_ON="systemctl restart a.service"
    )
    assert restart.returncode == 1
    assert not (bed.state / "active/a.service").exists()


def test_starting_a_unit_starts_the_units_it_requires_and_stopping_one_stops_its_dependents(
    tmp_path,
):
    bed = ZephyrGuestBed(tmp_path)
    _units(
        bed,
        **{
            "guest.service": "[Unit]\n",
            "relay.service": "[Unit]\nRequires=guest.service\n",
            "server.service": "[Unit]\n",
        },
    )
    drop_in = bed.root / "etc/systemd/system/server.service.d"
    drop_in.mkdir()
    (drop_in / "override.conf").write_text("[Unit]\nRequires=guest.service\n")
    assert bed.run_inline("systemctl restart relay.service").returncode == 0
    assert (bed.state / "active/guest.service").exists()
    assert bed.started_by_requires() == ["guest.service"]
    bed.run_inline("systemctl restart server.service")
    assert bed.started_by_requires() == ["guest.service"], "an active requirement is left alone"
    bed.set_active("relay.service", True)
    bed.set_active("server.service", True)
    bed.run_inline("systemctl stop guest.service")
    for unit in ("guest.service", "relay.service", "server.service"):
        assert not (bed.state / "active" / unit).exists(), unit
    bed.run_inline("systemctl restart relay.service")
    bed.run_inline("systemctl restart guest.service")
    assert (bed.state / "active/relay.service").exists(), "a restart keeps its dependents up"


@pytest.mark.parametrize(
    "line",
    [
        "Requires = guest.service",
        "Requires=other.target guest.service",
        "Requires=other.target \\\n  guest.service",
        "Requires=other.target \\\n# a comment\n  guest.service",
    ],
    ids=["spaced", "several", "continued", "continued-over-a-comment"],
)
def test_the_stub_reads_requires_in_the_forms_systemd_does(tmp_path, line):
    bed = ZephyrGuestBed(tmp_path)
    _units(bed, **{"guest.service": "[Unit]\n", "relay.service": f"[Unit]\n{line}\n"})
    assert bed.run_inline("systemctl restart relay.service").returncode == 0
    assert "guest.service" in bed.started_by_requires()
    bed.run_inline("systemctl stop guest.service")
    assert not (bed.state / "active/relay.service").exists()


def test_systemctl_show_reads_the_marker_unless_told_an_answer_even_an_empty_one(tmp_path):
    bed = ZephyrGuestBed(tmp_path)
    show = "systemctl show -p ActiveState --value a.service > out"
    bed.set_active("a.service", True)
    assert bed.run_inline(show).returncode == 0
    assert (bed.root / "out").read_text().strip() == "active"
    bed.set_active("a.service", False)
    bed.run_inline(show)
    assert (bed.root / "out").read_text().strip() == "inactive"
    bed.run_inline(show, STUB_SHOW_STATE="deactivating")
    assert (bed.root / "out").read_text().strip() == "deactivating"
    bed.set_active("a.service", True)
    bed.run_inline(show, STUB_SHOW_STATE="")
    assert (bed.root / "out").read_text() == "\n", "an explicitly empty answer is empty"
    assert bed.run_inline(show, STUB_SHOW_FAILS="1").returncode == 1


def test_a_cut_after_a_command_does_that_command_once_and_then_dies(tmp_path):
    bed = ZephyrGuestBed(tmp_path)
    bed.set_active("a.service", True)
    stop = bed.run_inline("systemctl stop a.service", STUB_KILL_AFTER="systemctl stop a.service")
    assert stop.returncode == -9
    assert not (bed.state / "active/a.service").exists(), "the stop was done before the cut"
    restart = bed.run_inline(
        "systemctl restart a.service", STUB_KILL_AFTER="systemctl restart a.service"
    )
    assert restart.returncode == -9
    assert (bed.state / "active/a.service").exists(), "the restart was done before the cut"


def test_restart_leaves_down_makes_every_start_succeed_and_leave_its_unit_down(tmp_path):
    bed = ZephyrGuestBed(tmp_path)
    bed.set_active("a.service", True)
    run = bed.run_inline(
        "systemctl restart a.service && systemctl start b.service", STUB_RESTART_DOWN="1"
    )
    assert run.returncode == 0
    assert not (bed.state / "active/a.service").exists()
    assert not (bed.state / "active/b.service").exists()


def test_uname_names_a_bed_host_by_default_and_is_the_real_one_otherwise(tmp_path):
    bed = ZephyrGuestBed(tmp_path)
    run = bed.run_inline("uname -n > name; uname -m > arch")
    assert run.returncode == 0, run.stderr
    assert (bed.root / "name").read_text().strip() == "test1"
    assert (bed.root / "arch").read_text().strip() == "x86_64", "a controlled architecture"
    bed.run_inline("uname -m > arch", STUB_MACHINE="aarch64")
    assert (bed.root / "arch").read_text().strip() == "aarch64"
    bed.run_inline("uname -n > name", STUB_HOSTNAME="otto")
    assert (bed.root / "name").read_text().strip() == "otto"


# --- the guest-files directory, the one rule of the scripts that download -------------------


def _first_download_busybox(tmp_path: Path) -> GuestScriptBed:
    bed = GuestBed(tmp_path)
    bed.seed(kernel=False, dropbear=False)
    return bed


def _first_download_chaos(tmp_path: Path) -> GuestScriptBed:
    bed = ChaosGuestBed(tmp_path)
    bed.seed()
    return bed


def _first_download_modules(tmp_path: Path) -> GuestScriptBed:
    bed = ModuleGuestBed(tmp_path)
    bed.seed()
    return bed


@pytest.mark.parametrize(
    "make", [_first_download_busybox, _first_download_chaos, _first_download_modules]
)
def test_a_directory_with_none_of_a_scripts_files_fails_its_install_and_downloads_nothing(
    tmp_path, make
):
    """The same input to every script: with the directory present, a missing file is a failure
    that names where it was looked for, and no download, package list or `apt-get download`
    is made in its place."""
    bed = make(tmp_path)
    directory = seed_directory(bed, {"unrelated": b"x"})
    run = bed.run_guest("install")
    assert run.returncode == 1
    assert str(directory) in run.stderr
    assert "nothing is downloaded in its place" in run.stderr
    assert [c for c in run.calls if c.startswith(("curl", "apt-get download", "apt-cache"))] == []
    assert [c for c in run.calls if c.startswith("apt-get") and c.endswith(" update")] == []


@pytest.mark.parametrize(
    "make", [_first_download_busybox, _first_download_chaos, _first_download_modules]
)
def test_the_scripts_read_the_directorys_path_from_hosts_json_and_restate_it_nowhere(
    tmp_path, make
):
    bed = make(tmp_path)
    hosts = bed.checkout / "scripts/bed/hosts.json"
    where = json.loads(hosts.read_text())["bed"]["guest_files_dir"]
    hosts.write_text(hosts.read_text().replace(where, "/srv/elsewhere"))
    elsewhere = bed.root / "srv/elsewhere"
    elsewhere.mkdir(parents=True)
    (elsewhere / "manifest.sha256").write_text("")
    run = bed.run_guest("install")
    assert run.returncode == 1
    assert str(elsewhere) in run.stderr
    for script in (
        "_kvm.sh",
        "_lib.sh",
        "_seed.sh",
        "_ubuntu.sh",
        "busybox.sh",
        "chaos.sh",
        "ubuntu_modules.sh",
    ):
        assert where not in (CHECKOUT_ROOT / "scripts/bed/guests" / script).read_text()


@pytest.mark.parametrize(
    "make", [_first_download_busybox, _first_download_chaos, _first_download_modules]
)
def test_a_runner_container_that_does_not_find_the_directory_fails_and_downloads_nothing(
    tmp_path, make
):
    """runner_bed mounts the directory in every container that runs these scripts, and puts the run
    file there: a run file and no directory is a mount that failed, never a machine to download."""
    bed = make(tmp_path)
    run_file = bed.root / "etc/otto-bed/run"
    run_file.parent.mkdir(parents=True)
    run_file.write_text("test1 busybox\n")
    run = bed.run_guest("install")
    assert run.returncode == 1
    assert "is not mounted: nothing is downloaded in its place" in run.stderr
    assert [c for c in run.calls if c.startswith(("curl", "apt-get", "apt-cache"))] == []


def test_the_seed_mechanism_is_no_part_of_the_firmware_recipe():
    """The Zephyr firmware's cache key and the local bed's `zephyr_build.sh verify` hash the recipe
    files; a seed function there would make every edit of it a firmware rebuild."""
    from scripts.bed import zephyr_guests

    assert "scripts/bed/guests/_seed.sh" not in zephyr_guests.RECIPE
    for relative in zephyr_guests.RECIPE:
        text = (CHECKOUT_ROOT / relative).read_text()
        for word in ("guest_seed_", "guest_fetch_verb", "guest_files_dir", "_seed.sh"):
            assert word not in text, (relative, word)
