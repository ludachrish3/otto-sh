"""scripts/bed/guest_scripts.py: the guest scripts a host runs for a view.

The cell is the real ``tech1`` lab file. ``flat_hosts(with_labs=True)`` reads the declared
memberships without loading a lab, so the oracle below shares no decision with the code under test.
"""

import subprocess
import sys

import pytest

from otto.labs.errors import LabRepositoryError
from scripts.bed import guest_scripts as module
from scripts.bed.guest_scripts import GUEST_SCRIPTS, GuestScript, guest_scripts, main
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
    assert guest_scripts(LAB, ["busybox"]) == {"test1": ["busybox"]}


def test_the_zephyr_and_reboot_guests_are_started_inside_test4_zephyr_first():
    assert _hops_of("embedded") == ["test4"], "the oracle: every Zephyr guest hops through test4"
    assert _hops_of("chaos") == ["test4"], "the oracle: the reboot guest hops through test4"
    assert guest_scripts(LAB, ["embedded"]) == {"test4": ["zephyr"]}
    assert guest_scripts(LAB, ["chaos"]) == {"test4": ["chaos"]}
    assert guest_scripts(LAB, ["embedded", "chaos"]) == {"test4": ["zephyr", "chaos"]}


def test_the_reboot_guest_is_the_last_script_of_its_host():
    names = [script.name for script in GUEST_SCRIPTS]
    assert names.index("chaos") == len(names) - 1
    assert names.index("zephyr") < names.index("chaos")


@pytest.mark.parametrize(
    ("view", "expected"),
    [
        (None, {"test1": ["busybox"], "test4": ["zephyr", "chaos"]}),
        (["unix", "busybox"], {"test1": ["busybox"]}),
        (["busybox", "chaos"], {"test1": ["busybox"], "test4": ["chaos"]}),
        (
            ["unix", "busybox", "embedded", "chaos"],
            {"test1": ["busybox"], "test4": ["zephyr", "chaos"]},
        ),
    ],
)
def test_a_view_runs_the_scripts_of_the_guests_it_holds_and_no_others(view, expected):
    assert guest_scripts(LAB, view) == expected


@pytest.mark.parametrize("view", [["unix"], ["kmodcov"]])
def test_a_view_that_holds_none_of_the_guests_runs_nothing(view):
    assert guest_scripts(LAB, view) == {}


def test_an_unknown_lab_is_refused_by_the_one_reader_of_views():
    with pytest.raises(LabRepositoryError, match="nope"):
        guest_scripts(LAB, ["unix", "nope"])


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
    assert guest_scripts(LAB, None) == {"test4": ["first", "last"], "test1": ["busybox"]}
    assert guest_scripts(LAB, ["chaos"]) == {"test4": ["first", "last"]}
    assert guest_scripts(LAB, ["unix"]) == {}


def test_the_command_prints_one_line_per_host_with_its_scripts_in_order(capsys):
    assert main([str(LAB), "--labs", "unix,busybox"]) == 0
    assert capsys.readouterr().out == "test1 busybox\n"
    assert main([str(LAB), "--labs", "unix"]) == 0
    assert capsys.readouterr().out == ""
    assert main([str(LAB), "--labs", "embedded,chaos"]) == 0
    assert capsys.readouterr().out == "test4 zephyr chaos\n"


def test_the_command_refuses_an_unknown_lab_on_stderr(capsys):
    assert main([str(LAB), "--labs", "nope"]) == 1
    assert "nope" in capsys.readouterr().err


def test_the_command_runs_as_the_module_documents_it():
    """The documented line, with the interpreter of this run, from the checkout's root."""
    line = next(
        line.strip()
        for line in (module.__doc__ or "").splitlines()
        if "guest_scripts" in line and line.strip().startswith(("uv run python", "python"))
    )
    argv = line.removeprefix("uv run ").split()
    argv[0] = sys.executable
    argv = [str(LAB) if word == "LAB_FILE" else word for word in argv]
    done = subprocess.run(argv, capture_output=True, text=True, cwd=CHECKOUT_ROOT, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout == "test1 busybox\n"
