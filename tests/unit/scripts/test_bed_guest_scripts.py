"""scripts/bed/guest_scripts.py: the hosts, guests and guest scripts of a view.

The cell is the real ``tech1`` lab file. ``flat_hosts(with_labs=True)`` reads the declared
memberships without loading a lab, so the oracle below shares no decision with the code under test.
"""

import fnmatch
import re
from pathlib import Path

import pytest

from otto.labs.errors import LabRepositoryError
from scripts.bed import guest_scripts as module
from scripts.bed.guest_files import READERS, RECIPE, takes_files
from scripts.bed.guest_scripts import GUEST_SCRIPTS, GuestScript, bed_view
from tests._fixtures.kmodcov_guests import test1_run_sh
from tests._fixtures.labdata import flat_hosts, lab_data_path
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

LAB = lab_data_path("tech1")


def _hops_of(lab: str) -> "list[str]":
    """The hosts that the guests declared in *lab* hop through, from the document's own text."""
    return sorted(
        {h["hop"] for h in flat_hosts("tech1", with_labs=True) if lab in h["labs"] and h.get("hop")}
    )


def test_the_busybox_guests_are_started_inside_the_host_they_hop_through():
    assert _hops_of("busybox") == ["test1"], "the oracle: every BusyBox guest hops through test1"
    assert bed_view(LAB, ["busybox"]).scripts() == {"test1": ["busybox"]}


def test_the_zephyr_and_reboot_guests_are_started_inside_test4_zephyr_first():
    assert _hops_of("embedded") == ["test4"], "the oracle: every Zephyr guest hops through test4"
    assert _hops_of("chaos") == ["test4"], "the oracle: the reboot guest hops through test4"
    assert bed_view(LAB, ["embedded"]).scripts() == {"test4": ["zephyr"]}
    assert bed_view(LAB, ["chaos"]).scripts() == {"test4": ["chaos"]}
    assert bed_view(LAB, ["embedded", "chaos"]).scripts() == {"test4": ["zephyr", "chaos"]}


def test_the_reboot_guest_is_the_last_script_of_its_host():
    names = [script.name for script in GUEST_SCRIPTS]
    assert names.index("chaos") == len(names) - 1
    assert names.index("zephyr") < names.index("chaos")


@pytest.mark.parametrize(
    ("view", "expected"),
    [
        (
            None,
            {
                "test1": ["busybox", "kmodcov", "ubuntu_modules"],
                "test2": ["ubuntu_modules"],
                "test4": ["zephyr", "chaos"],
            },
        ),
        (["unix", "busybox"], {"test1": ["busybox"]}),
        (["busybox", "chaos"], {"test1": ["busybox"], "test4": ["chaos"]}),
        (
            ["unix", "busybox", "embedded", "chaos"],
            {"test1": ["busybox"], "test4": ["zephyr", "chaos"]},
        ),
    ],
)
def test_a_view_runs_the_scripts_of_the_guests_it_holds_and_no_others(view, expected):
    assert bed_view(LAB, view).scripts() == expected


def test_a_view_that_holds_none_of_the_guests_runs_nothing():
    assert bed_view(LAB, ["unix"]).scripts() == {}


@pytest.mark.parametrize("view", [["kmodcov"], ["unix", "kmodcov"]])
def test_the_old_kernel_guests_are_installed_inside_the_host_they_hop_through(view):
    assert _hops_of("kmodcov") == ["test1"], "the oracle: every one of them hops through test1"
    assert bed_view(LAB, view).scripts() == {"test1": ["kmodcov"]}
    assert bed_view(LAB, view).unserved == ()


_BED_HOSTS = {"test1", "test2", "test3", "test4"}


@pytest.mark.parametrize(
    ("view", "expected"),
    [
        (["unix"], {"test1", "test2", "test3"}),
        (["busybox"], {"test1"}),
        (["chaos"], {"test4"}),
        (["embedded"], {"test4"}),
        (["unix", "chaos"], {"test1", "test2", "test3", "test4"}),
        (["unix", "busybox", "embedded", "chaos"], _BED_HOSTS),
    ],
)
def test_a_view_brings_up_the_hosts_it_holds_and_those_its_guests_hop_through(view, expected):
    assert bed_view(LAB, view).hosts & _BED_HOSTS == expected


@pytest.mark.parametrize("view", [["unix"], ["busybox", "chaos"]])
def test_a_view_of_guests_the_scripts_start_has_none_unserved(view):
    assert bed_view(LAB, view).unserved == ()


@pytest.mark.parametrize("view", [["busybox"], ["unix", "busybox"]])
def test_the_view_names_the_guests_no_script_starts(view, monkeypatch):
    """The BusyBox lab, in a table whose row for it is missing."""
    rows = tuple(row for row in GUEST_SCRIPTS if row.lab != "busybox")
    monkeypatch.setattr(module, "GUEST_SCRIPTS", rows)
    declared = [
        h["element"]
        for h in flat_hosts("tech1", with_labs=True)
        if "busybox" in h["labs"] and h.get("hop")
    ]
    unserved = bed_view(LAB, view).unserved
    assert declared
    assert sorted(unserved) == sorted(f"{element}-qemu" for element in declared)


def test_only_the_old_kernel_guests_are_started_on_demand():
    """Every other guest starts with the bed, which a row says by saying nothing."""
    assert {script.name for script in GUEST_SCRIPTS if script.on_demand} == {"kmodcov"}
    assert GuestScript("another", "lab").on_demand is False
    guests = bed_view(LAB, ["busybox", "kmodcov"]).guests
    assert {(g.script, g.on_demand) for g in guests} == {("busybox", False), ("kmodcov", True)}


def test_the_whole_bed_holds_the_module_guests_and_so_does_their_view():
    whole = bed_view(LAB)
    assert {"ubumod1-qemu", "ubumod2-qemu"} <= whole.hosts
    assert not {"ubumod1-qemu", "ubumod2-qemu"} & set(whole.unserved)
    assert {"ubumod1-qemu", "ubumod2-qemu"} <= bed_view(LAB, ["modules"]).hosts


def test_a_view_with_no_guest_reads_no_guest_lab(monkeypatch):
    """A guest lab that does not load must not stop a bed that has no guest."""
    asked = []
    real = module.cell_hosts

    def watch(path, labs):
        asked.append(labs)
        return real(path, labs)

    monkeypatch.setattr(module, "cell_hosts", watch)
    assert bed_view(LAB, ["unix"]).hosts == {"test1", "test2", "test3"}
    assert asked == [["unix"]]


def test_the_view_holds_each_guest_with_its_script_hop_and_lab_entry():
    guests = bed_view(LAB, ["busybox", "chaos"]).guests
    assert [(g.script, g.hop) for g in guests] == [("busybox", "test1")] * 5 + [("chaos", "test4")]
    assert {g.entry["ip"] for g in guests if g.script == "chaos"} == {"203.0.113.1"}


def test_an_unknown_lab_is_refused_by_the_one_reader_of_views():
    with pytest.raises(LabRepositoryError, match="nope"):
        bed_view(LAB, ["unix", "nope"]).scripts()


def test_the_table_names_a_script_file_that_exists_for_each_row():
    for script in GUEST_SCRIPTS:
        assert (CHECKOUT_ROOT / "scripts" / "bed" / "guests" / f"{script.name}.sh").is_file()


def test_another_lab_and_script_is_a_row_of_the_table_and_runs_in_the_tables_order(monkeypatch):
    """What the next guest scripts add: a row each, with no other change to this module."""
    monkeypatch.setattr(
        module,
        "GUEST_SCRIPTS",
        (
            GuestScript("first", "chaos"),
            GuestScript("busybox", "busybox"),
            GuestScript("last", "chaos"),
        ),
    )
    assert _hops_of("chaos") == ["test4"]
    assert bed_view(LAB, None).scripts() == {"test4": ["first", "last"], "test1": ["busybox"]}
    assert bed_view(LAB, ["chaos"]).scripts() == {"test4": ["first", "last"]}
    assert bed_view(LAB, ["unix"]).scripts() == {}


def test_the_scripts_that_download_files_are_the_busybox_and_reboot_guests():
    assert sorted(RECIPE) == ["busybox.sh", "chaos.sh"]
    assert takes_files(["busybox"])
    assert takes_files(["zephyr", "chaos"])
    assert not takes_files(["zephyr"])
    assert not takes_files([])


def test_the_module_guests_script_reads_the_image_the_reboot_guests_script_downloads():
    """One download serves both: the module script is a reader, with no row and no `fetch`."""
    assert READERS == ("ubuntu_modules",)
    assert "ubuntu_modules.sh" not in RECIPE
    assert takes_files(["ubuntu_modules"])
    assert takes_files(["busybox", "ubuntu_modules"])
    assert set(READERS) <= {script.name for script in GUEST_SCRIPTS}


def test_a_script_starts_cloud_images_exactly_when_it_runs_a_cloud_image_guest():
    assert {script.name for script in GUEST_SCRIPTS if script.cloud_init} == {
        "ubuntu_modules",
        "chaos",
    }
    guests = bed_view(LAB, ["busybox", "chaos", "modules"]).guests
    assert {(g.script, g.cloud_init) for g in guests} == {
        ("busybox", False),
        ("chaos", True),
        ("ubuntu_modules", True),
    }


def test_the_module_guests_script_runs_before_the_reboot_guests_and_after_busybox():
    names = [script.name for script in GUEST_SCRIPTS]
    assert names.index("busybox") < names.index("ubuntu_modules") < names.index("chaos")


@pytest.mark.parametrize(
    ("view", "expected"),
    [
        (["modules"], {"test1": ["ubuntu_modules"], "test2": ["ubuntu_modules"]}),
        (
            ["busybox", "modules"],
            {"test1": ["busybox", "ubuntu_modules"], "test2": ["ubuntu_modules"]},
        ),
        (["unix", "modules"], {"test1": ["ubuntu_modules"], "test2": ["ubuntu_modules"]}),
    ],
)
def test_a_view_that_names_the_modules_runs_one_module_script_in_each_host_it_hops_through(
    view, expected
):
    assert bed_view(LAB, view).scripts() == expected
    assert bed_view(LAB, view).unserved == ()


def test_a_script_has_a_fetch_verb_exactly_when_the_recipe_says_it_downloads_files():
    """The guest-files job runs ``<script>.sh fetch``; a script the recipe does not list has none,
    so a download added to one is a row of the recipe and a ``role_fetch`` together."""
    for script in GUEST_SCRIPTS:
        text = (CHECKOUT_ROOT / "scripts" / "bed" / "guests" / f"{script.name}.sh").read_text()
        assert ("\nrole_fetch() {\n" in text) is (f"{script.name}.sh" in RECIPE), script.name


def test_the_on_demand_guests_units_and_serial_logs_are_where_the_row_says():
    """The diagnostics read them by these two facts, and would save nothing for a wrong one."""
    (row,) = [script for script in GUEST_SCRIPTS if script.on_demand]
    template = Path(__file__).parent / "data" / "kmodcov_guests" / "kmodcov-guest@.service"
    assert template.is_file()
    for gid in ("kg313-64", "kg313-64-plain"):
        assert fnmatch.fnmatchcase(template.name.replace("@", f"@{gid}"), row.demand_units)
        run_sh = test1_run_sh(
            gid, hop_ip="10.0.0.1", guest_ip="10.0.0.2", tap="t0", port=1, accel="kvm"
        )
        (log,) = re.findall(r"logfile=([^,]+),", run_sh)
        assert fnmatch.fnmatchcase(log, row.serial_logs)
