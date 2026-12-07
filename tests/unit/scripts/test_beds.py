"""The lab beds (scripts/beds.py), their namespaces (scripts/bed_netns.py) and per-bed locks."""

import os
from pathlib import Path

import pytest

from scripts import bed_netns, bed_registry, beds, gate_scope
from tests._fixtures import bed_locks

_current_netns = beds.current_netns
"""The real probe: the unit tree's ``_on_no_bed`` replaces the module's for every test."""


class TestLaneLabs:
    def test_every_bed_lane_names_the_labs_it_needs_and_nothing_else_does(self):
        assert set(gate_scope.BED_GOAL_LABS) == set(gate_scope.BED_GOALS)

    def test_a_lane_needs_only_labs_tech1_declares(self):
        tech1 = set(beds.bed_labs("tech1"))
        for goal, labs in gate_scope.BED_GOAL_LABS.items():
            assert labs, goal
            assert labs <= tech1, goal

    def test_an_oracle_line_needs_the_labs_of_its_goals(self):
        assert beds.lane_labs("make stability-tunnel") == {"unix"}
        assert beds.lane_labs(gate_scope.STABILITY_UNIX) == {"unix", "busybox"}
        assert beds.lane_labs("make check-python") == frozenset()

    def test_unserved_names_the_missing_labs_sorted(self):
        assert beds.unserved("coverage-bed-guests", ["unix"]) == ["busybox", "chaos", "embedded"]
        assert beds.unserved("kmodcov", ["unix"]) == []


class TestTheBeds:
    def test_tech1_serves_every_bed_lane(self):
        assert beds.lanes_served("tech1") == gate_scope.BED_GOALS

    def test_slim_bed2_carries_the_unix_lab_alone_and_serves_its_lanes(self):
        assert beds.bed_labs("bed2") == ["unix"]
        # coverage-bed's unix half is the slim bed's gate lane (#1769)
        assert beds.lanes_served("bed2") == ["coverage-bed-unix", "stability-tunnel", "kmodcov"]

    def test_bed2_s_hosts_are_tech1_s_unix_hosts_verbatim(self):
        from tests._fixtures.labdata import lab_document

        def unix_elements(cell):
            elements = lab_document(cell)["elements"]
            return {e["name"]: e["hosts"] for e in elements if "unix" in e["labs"]}

        tech1, bed2 = unix_elements("tech1"), unix_elements("bed2")
        assert set(bed2) == {"test1", "test2", "test3"}
        for name, hosts in bed2.items():
            (want,), (got,) = tech1[name], hosts
            want = {k: v for k, v in want.items() if k != "interfaces"}
            got = {k: v for k, v in got.items() if k != "interfaces"}
            assert got == want, name

    def test_every_bed_has_a_lab_file_and_a_second_bed_its_network(self):
        for bed in beds.BEDS.values():
            assert bed.lab_file.is_file(), bed.name
            if bed.name != beds.DEFAULT_BED:
                assert bed.netns
                assert bed.netns.startswith(beds.NETNS_PREFIX)
                assert bed.mac
                assert bed.egress

    def test_the_vagrantfile_pins_the_mac_beds_finds_dev_s_nic_by(self):
        from tests._fixtures.paths import CHECKOUT_ROOT

        vagrantfile = (CHECKOUT_ROOT / "Vagrantfile").read_text()
        mac = beds.BEDS["bed2"].mac.replace(":", "").upper()
        assert f'dev_mac: "{mac}"' in vagrantfile

    def test_an_unknown_bed_is_named_with_the_declared_ones(self):
        with pytest.raises(beds.BedError, match="the beds are tech1, bed2"):
            beds.bed_named("tech2")

    def test_the_cli_table_answers_the_queue(self, capsys):
        import json

        assert beds.main(["table"]) == 0
        table = json.loads(capsys.readouterr().out)
        assert table["kmodcov"] == {"labs": ["unix"], "beds": ["tech1", "bed2"]}
        assert table["coverage-bed-guests"]["beds"] == ["tech1"]
        assert table["coverage-bed-unix"] == {"labs": ["unix"], "beds": ["tech1", "bed2"]}

    def test_the_cli_refuses_a_lane_that_is_not_a_bed_lane(self, capsys):
        assert beds.main(["serves", "quick"]) == 2
        assert "is not a bed lane" in capsys.readouterr().err


class TestTheNetwork:
    @staticmethod
    def _namespaces(tmp_path):
        """A fake /run/netns holding otto-bed-bed2, and a process namespace file."""
        netns = tmp_path / "netns"
        netns.mkdir()
        (netns / "otto-bed-bed2").write_text("")
        (netns / "unrelated").write_text("")
        return netns

    def test_a_process_in_a_bed_namespace_is_named_by_inode(self, tmp_path):
        netns = self._namespaces(tmp_path)
        me = tmp_path / "self"
        os.link(netns / "otto-bed-bed2", me)
        assert _current_netns(netns_dir=netns, self_ns=me) == "otto-bed-bed2"

    def test_any_other_namespace_is_none(self, tmp_path):
        netns = self._namespaces(tmp_path)
        other = tmp_path / "self"
        other.write_text("")
        assert _current_netns(netns_dir=netns, self_ns=other) is None
        os.link(netns / "unrelated", tmp_path / "self2")
        assert _current_netns(netns_dir=netns, self_ns=tmp_path / "self2") is None
        assert _current_netns(netns_dir=tmp_path / "absent", self_ns=other) is None

    def test_tech1_is_leased_only_outside_every_bed_namespace(self):
        beds.check_network("tech1", here=None)
        with pytest.raises(beds.BedError, match="root network namespace"):
            beds.check_network("tech1", here="otto-bed-bed2")

    def test_bed2_is_leased_only_inside_its_namespace(self):
        beds.check_network("bed2", here="otto-bed-bed2")
        with pytest.raises(beds.BedError, match=r"bed_netns\.py exec bed2"):
            beds.check_network("bed2", here=None)

    def test_an_otto_bed_naming_another_bed_is_refused(self, monkeypatch):
        monkeypatch.setattr(bed_registry, "named_bed", lambda: "bed2")
        with pytest.raises(beds.BedError, match="OTTO_BED=bed2 but this run is on bed tech1"):
            beds.check_network("tech1", here=None)

    def test_a_bed_goal_without_a_row_is_an_error_not_no_labs(self, monkeypatch):
        monkeypatch.delitem(gate_scope.BED_GOAL_LABS, "kmodcov")
        with pytest.raises(KeyError):
            beds.lane_labs("make kmodcov")

    def test_a_scratch_cell_is_not_checked(self):
        beds.check_network("some-test-cell", here="otto-bed-bed2")

    def test_the_lease_refuses_a_bed_from_the_wrong_network(self, monkeypatch, tmp_path):
        from scripts import bed_lease

        monkeypatch.setattr(bed_registry, "current_netns", lambda: None)
        cell = bed_lease.Cell("bed2", tmp_path / "lab.jsonnet", ["unix"], [], tmp_path)
        with pytest.raises(bed_lease.UsageError, match="its own network"):
            bed_lease.acquire(cell, os.getpid(), "test")
        assert not cell.record_path.exists()

    def test_exec_runs_as_the_caller_on_the_bed_s_network_with_otto_bed_set(self):
        argv = bed_netns.exec_argv(
            beds.BEDS["bed2"],
            ["make", "gate-tip"],
            uid=1000,
            gid=1000,
            path="/p:/q",
            identity={"HOME": "/home/v", "USER": "v"},
        )
        assert argv[:7] == ["sudo", "-n", "-E", "ip", "netns", "exec", "otto-bed-bed2"]
        assert "--reuid=1000" in argv
        assert "--regid=1000" in argv
        assert argv[-6:] == [
            "HOME=/home/v",
            "USER=v",
            "PATH=/p:/q",
            "OTTO_BED=bed2",
            "make",
            "gate-tip",
        ]
        assert "SUDO_USER" in argv

    def test_the_egress_never_forwards_to_the_lab_network(self):
        bed = beds.BEDS["bed2"]
        rules = bed_netns._egress_rules(bed, "eth0")
        reject = ("FORWARD", "-i", "obh-bed2", "-d", "10.10.200.0/24", "-j", "REJECT")
        assert rules[-1] == ("filter", reject, True)  # inserted last, so it is first
        local = ("INPUT", "-i", "obh-bed2", "-d", "10.10.200.0/24", "-j", "REJECT")
        assert ("filter", local, True) in rules
        accept = [r for t, r, _ in rules if r[0] == "FORWARD" and r[-1] == "ACCEPT" and "-i" in r]
        assert accept == [("FORWARD", "-i", "obh-bed2", "-o", "eth0", "-j", "ACCEPT")]
        assert bed_netns._egress_addresses(bed) == ("10.254.2.1/30", "10.254.2.2/30")

    def test_tech1_has_no_namespace_to_run_in(self, capsys):
        assert bed_netns.main(["status", "tech1"]) == 1
        assert "root namespace" in capsys.readouterr().err


class TestPerBedLocks:
    def test_tech1_keeps_its_lock_directory(self, monkeypatch, tmp_path):
        monkeypatch.delenv("BED_LOCK_ROOT", raising=False)
        monkeypatch.delenv("OTTO_BED", raising=False)
        made = []
        monkeypatch.setattr(Path, "mkdir", lambda self, **kw: made.append(self))
        root = bed_locks.bed_lock_root()
        assert root.name == f"otto-bed-locks-{bed_locks.getpass.getuser()}"

    def test_a_second_bed_locks_its_own_hosts(self, monkeypatch):
        monkeypatch.delenv("BED_LOCK_ROOT", raising=False)
        monkeypatch.setenv("OTTO_BED", "bed2")
        monkeypatch.setattr(Path, "mkdir", lambda self, **kw: None)
        root = bed_locks.bed_lock_root()
        assert root.name == f"otto-bed-locks-{bed_locks.getpass.getuser()}-bed2"
