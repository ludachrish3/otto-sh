"""Pins for scripts/bed_reap.py: what the reap removes, refuses, reports, and in what order.

Everything the reap would do to a host is a module function the tests replace
and record (``remove_tunnels``, ``cancel_timers``, ``clear_qdisc``, ...), and the
hygiene oracle's snapshots are scripted; the lease underneath is the real one,
in a root of this test's own, with the drain stubbed (an xdist sibling is a
"survivor" of this process's group and would hold the drain otherwise).
"""

import asyncio
import contextlib
import dataclasses
import json
import os
import types
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

import pytest

from otto.link import manage, receive
from otto.link.hostio import LinkCommandFailedError
from otto.link.model import Link, LinkEndpoint
from otto.link.placement import LINK_SHOW_COMMAND
from otto.link.receive import OwnDevice
from otto.link.sitecore import ClearOutcome
from scripts import bed_lease, bed_reap
from scripts.bed import module_guests
from scripts.bed.ubuntu_ready import Answer
from scripts.render_chaos_guest_seed import module_guests as module_guest_rows
from tests._fixtures import bed_hygiene
from tests._fixtures.bed_hygiene import HygieneSnapshot, QdiscReads, ReceiveSides
from tests._fixtures.fleet import DoubleLab
from tests._fixtures.ip_link import LINK_LO
from tests._fixtures.labdata import lab_data_path
from tests._fixtures.lease_env import lease_free_environ
from tests.unit.link._receive_model import ReceiveHost
from tests.unit.link.test_manage_impair import FILTER_SCOPED_ONE, QDISC_SCOPED_ONE

pytestmark = pytest.mark.interpreter_agnostic

_real_repair_links = bed_reap.repair_links
LAB = lab_data_path("tech1")
ROOT = Path("/tmp/otto-bed-lease-test-root")
ME = os.getpid()
CLEAN_ROOT = "qdisc noqueue 0: root refcnt 2"
FOREIGN_ROOT = "qdisc tbf 8002: root refcnt 2 rate 1Mbit burst 10Kb lat 50ms"
"""A handle that is not the kernel default and a discipline otto never places: foreign."""
LEGACY_ROOT = "qdisc netem 8001: root refcnt 2 limit 1000 delay 50ms"
"""A whole netem root without otto's handle: otto's only on a netdev a lab link resolves to."""
MARKED_ROOT = "qdisc netem 6f74: root refcnt 2 limit 1000 delay 50ms"
RECEIVES = ReceiveSides(devices=frozenset({"ottoifb2", "ottoifb77"}))
"""Otto has a device for what ``eth1`` receives, and one whose interface is gone."""


class ModuleBed:
    """The two hops of the module guests as the reap asks them: one unit each, scripted.

    A unit starts absent (the bed was never provisioned with the guests).
    """

    def __init__(self) -> None:
        self.units = {g.hop: g.unit for g in module_guest_rows()}
        self.props = {
            hop: {
                "LoadState": "not-found",
                "UnitFileState": "",
                "ActiveState": "inactive",
                "NRestarts": "0",
                "InvocationID": "",
            }
            for hop in self.units
        }
        self.stops: list[str] = []
        self.after_stop: dict[str, str] = {}
        self.stop_answer: dict[str, Answer] = {}
        self.panic: dict[str, str] = {}
        self.unanswered: set[str] = set()

    def provision(self, hop: str, *, enabled: bool = False, running: str = "") -> None:
        """Install the unit of *hop*; *running* is its ``InvocationID`` when it runs."""
        self.props[hop].update(
            LoadState="loaded",
            UnitFileState="enabled" if enabled else "disabled",
            ActiveState="active" if running else "inactive",
            InvocationID=running,
        )

    def way(self, hop: str):
        def on(argv):
            if hop in self.unanswered:
                return Answer(255, "", "ssh: no answer")
            if argv[:2] == ["systemctl", "show"]:
                return Answer(0, "".join(f"{k}={v}\n" for k, v in self.props[hop].items()))
            if argv[:4] == ["sudo", "-n", "systemctl", "stop"]:
                self.stops.append(hop)
                if hop in self.stop_answer:
                    return self.stop_answer[hop]
                self.props[hop]["ActiveState"] = self.after_stop.get(hop, "inactive")
                return Answer(0, "")
            if argv[:3] == ["grep", "-m", "1"]:
                panic = self.panic.get(hop, "")
                return Answer(0 if panic else 1, panic)
            raise AssertionError(f"{hop}: {argv}")

        return on


@dataclass
class FakeHost:
    id: str
    os_type: str = "unix"
    hop: "str | None" = None
    closed: bool = False
    netem_capable: bool = True

    async def close(self) -> None:
        self.closed = True


@dataclass
class FakeLab:
    hosts: dict
    links: list = dataclasses.field(default_factory=list)


def _snap(**over) -> HygieneSnapshot:
    base = {
        "tunnel_procs": frozenset(),
        "impair_timers": frozenset(),
        "nc_listeners": frozenset(),
        "qdiscs": {"eth2": QdiscReads(CLEAN_ROOT)},
        "staging": frozenset(),
        "history_digest": "abc  -",
        "docker_containers": frozenset(),
        "docker_networks": frozenset(),
    }
    base.update(over)
    return HygieneSnapshot(**base)


class Doubles:
    """Every outward call recorded; the snapshots a host answers, in order."""

    def __init__(self) -> None:
        self.module: ModuleBed
        """The unit states of the module guests, and the stops asked of them."""
        self.calls: list = []
        self.snapshots: dict[str, list] = {}
        self.unreachable: set[str] = set()
        self.docker_parents: list[str] = []
        from otto.host.docker_cli import SweepReport

        self.sweep_report = SweepReport(["image sha256:x"], [])
        self.builds: list = []
        self.leased: list = []
        self.health_status = 0
        self.timers_cancelled = 2
        self.tunnel_ids = ["t-1"]
        self.repair_failures: list[str] = []
        self.consoles: list = []
        """What ``reset_logged_in_consoles`` answers: ``(element, result)`` pairs."""
        self.guest_units: list = []
        """What ``guest_unit_restarts`` answers: the units, then the hops that did not."""
        self.guest_hops_unread: list = []
        self.views: dict[str, "list[str] | None"] = {}
        """The view each script call was given, by call name: ``None`` is the whole bed."""
        self.link_state: dict[str, list[bool]] = {}
        """Each host's ``link_state`` argument, per snapshot taken."""
        self.own_devices = [
            OwnDevice("ottoifb2", "eth1", trial=False),
            OwnDevice("ottoifb77", None, trial=False),
        ]
        """What each host has of otto's ``ifb`` devices when the reap looks."""
        self.receive_kept: dict[str, str] = {}
        """device -> why it has to stay."""
        self.receive_cleared: set[str] = set()
        """The devices that have to stay, and whose impairment goes."""
        self.receive_failures: dict[str, str] = {}
        """device -> why its removal fails."""

    async def read_links(self, host, *, strict):
        assert strict, "a line that cannot be read may hide a device"
        self.calls.append(("read_links", host.id))
        return {}

    async def remove_entry(self, host, _impairer, own):
        self.calls.append(("remove_entry", host.id, own.name))
        if own.name in self.receive_failures:
            raise RuntimeError(self.receive_failures[own.name])
        kept = self.receive_kept.get(own.name, "")
        return ClearOutcome(not kept or own.name in self.receive_cleared, 0, kept)

    async def snapshot_host(self, host, *, link_state=True):
        self.link_state.setdefault(host.id, []).append(link_state)
        if host.id in self.unreachable:
            raise ConnectionError(f"{host.id} is down")
        queue = self.snapshots.setdefault(host.id, [_snap()])
        snap = queue.pop(0) if len(queue) > 1 else queue[0]
        if not link_state:  # the real snapshot reads no timers and no qdiscs then
            snap = dataclasses.replace(snap, impair_timers=frozenset(), qdiscs={})
        return snap

    def record(self, name):
        async def _call(*args, swept=None):
            self.calls.append((name, *[getattr(a, "id", a) for a in args]))
            if name == "remove_tunnels":
                return list(args[1])
            if name == "cancel_timers":
                return self.timers_cancelled
            if name == "repair_links":
                self.swept = set(swept)
                return list(self.repair_failures)
            return None

        return _call


@pytest.fixture
def doubles(monkeypatch, tmp_path):
    d = Doubles()
    d.module = ModuleBed()
    monkeypatch.setattr(module_guests, "reach", lambda cell: d.module.way)
    hygiene = types.SimpleNamespace(**{**vars(bed_hygiene), "snapshot_host": d.snapshot_host})
    monkeypatch.setattr(receive, "read_links", d.read_links)
    monkeypatch.setattr(receive, "own_devices", lambda _links: d.own_devices)
    monkeypatch.setattr(manage, "remove_entry", d.remove_entry)
    monkeypatch.setattr(bed_reap, "_hygiene", lambda: hygiene)
    for name in (
        "kill_echoes",
        "remove_tunnels",
        "cancel_timers",
        "repair_links",
        "clear_qdisc",
        "kill_listeners",
        "remove_staging",
    ):
        monkeypatch.setattr(bed_reap, name, d.record(name))

    async def run_lab_health(*, restart_qemu, labs, lab_file, root):
        d.calls.append(("run_lab_health", restart_qemu))
        d.views["run_lab_health"] = labs
        d.views["run_lab_health_cell"] = (lab_file, root)
        return d.health_status

    monkeypatch.setattr(bed_reap, "run_lab_health", run_lab_health)

    def reset_consoles(lab_file, labs=None):
        d.calls.append(("reset_logged_in_consoles", lab_file))
        d.views["reset_logged_in_consoles"] = labs
        return list(d.consoles)

    monkeypatch.setattr(bed_reap, "reset_logged_in_consoles", reset_consoles)

    def guest_unit_restarts(lab_file, labs=None):
        d.views["guest_unit_restarts"] = labs
        return [dict(u) for u in d.guest_units], list(d.guest_hops_unread)

    monkeypatch.setattr(bed_reap, "guest_unit_restarts", guest_unit_restarts)

    async def reap_docker(host):
        d.calls.append(("reap_docker", host.id))
        return ["container c1"]

    async def remove_labelled_images(host, label):
        d.calls.append(("remove_labelled_images", host.id, label))
        return ["sha256:img"]

    async def sweep_stale_scans(host):

        d.calls.append(("sweep_stale_scans", host.id))
        d.leased.append(("sweep", host.id))
        return d.sweep_report

    docker = types.SimpleNamespace(
        docker_parents=lambda hosts: list(d.docker_parents),
        reap_docker=reap_docker,
        remove_labelled_images=remove_labelled_images,
        sweep_stale_scans=sweep_stale_scans,
        E2E_IMAGE_LABEL="otto-e2e-699",
    )
    monkeypatch.setattr(bed_reap, "_docker", lambda: docker)

    @contextlib.contextmanager
    def lease_unix_host(candidates):
        d.leased.append(("enter", *candidates))
        try:
            yield candidates[0]
        finally:
            d.leased.append(("exit", *candidates))

    from tests._fixtures import _host_pool

    monkeypatch.setattr(_host_pool, "lease_unix_host", lease_unix_host)

    async def build_extension(build_dir, zver):
        d.calls.append(("build_extension", build_dir, zver))
        Path(build_dir, "zephyr").mkdir(parents=True)
        Path(build_dir, "zephyr", "x.stripped.llext").write_text("")

    builds = types.SimpleNamespace(
        declared_builds=lambda: list(d.builds), build_extension=build_extension
    )
    monkeypatch.setattr(bed_reap, "_builds", lambda: builds)
    monkeypatch.setattr(bed_lease, "drain", lambda record, budget: [])
    monkeypatch.setattr(
        bed_reap, "wait_for_hopped_ssh", lambda host, hops: {"ok": True, "status": "up", "info": ""}
    )
    return d


@pytest.fixture
def lab(monkeypatch):
    hosts = {
        "test1": FakeHost("test1"),
        "test3": FakeHost("test3"),
        "hopped": FakeHost("hopped", hop="test1"),
        "ubu2404-qemu": FakeHost("ubu2404-qemu", hop="test4"),
        "zephyr": FakeHost("zephyr", os_type="zephyr"),
    }
    fake = FakeLab(hosts)
    monkeypatch.setattr(bed_lease, "load_labs", lambda lab_file, names: fake)
    return fake


@pytest.fixture
def cell(tmp_path):
    return bed_lease.Cell("tech1", LAB, ["unix"], [], tmp_path / "lease")


def _reap(cell, capsys, **kw) -> tuple[int, str]:
    status = bed_reap.reap(cell, ME, **kw)
    return status, capsys.readouterr().out


def _names(doubles) -> list[str]:
    return [c[0] for c in doubles.calls]


# --- the hosts ------------------------------------------------------------------


def test_unix_bed_hosts_are_the_lab_files_direct_ssh_hosts_that_loaded(lab):
    """lab_health.py's one rule over the lab file, kept to the hosts the loaded lab carries."""
    ids = [h.id for h in bed_reap.unix_bed_hosts(lab, LAB)]
    assert ids == ["test1", "test3", "ubu2404-qemu"]


# --- the lease --------------------------------------------------------------------


def test_a_bed_another_live_run_holds_is_refused_before_any_probe(
    cell, doubles, lab, monkeypatch, capsys
):
    monkeypatch.setattr(bed_lease, "acquire", lambda cell, pid, purpose: bed_lease.EXIT_HELD)
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "held by another live run; no reap" in out
    assert doubles.calls == []


def test_this_runs_own_survivors_refuse_the_reap(cell, doubles, lab, monkeypatch, capsys):
    monkeypatch.setattr(bed_lease, "drain", lambda record, budget: [4242, 4243])
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "2 process(es) running (pids 4242 4243); no reap" in out
    assert doubles.calls == []


def test_a_lease_that_changed_hands_during_the_drain_is_a_refusal(
    cell, doubles, lab, monkeypatch, capsys
):
    other = bed_lease.Record(
        owner="x@y",
        user="x",
        pid=1,
        pid_started=1,
        groups=[],
        checkout="/x",
        since="2026-01-01T00:00:00+00:00",
        expires="2026-01-01T04:00:00+00:00",
        purpose="",
        resources=[],
    )
    monkeypatch.setattr(bed_lease, "drained_run", lambda cell, record, budget: (other, []))
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "changed hands under the reap; no reap" in out
    assert doubles.calls == []


def test_the_reap_acquires_for_the_run_and_leaves_the_lease_held(cell, doubles, lab, capsys):
    """The lane's release follows; the reap itself never frees the bed."""
    status, _ = _reap(cell, capsys)
    assert status == 0
    record = bed_lease.read_record(cell)
    assert record is not None
    assert record.pid == ME
    assert record.purpose == bed_reap.PURPOSE


# --- what is removed ----------------------------------------------------------------


def test_a_clean_bed_is_reported_clean_and_nothing_is_run(cell, doubles, lab, capsys):
    status, out = _reap(cell, capsys)
    assert status == 0
    assert out.strip().splitlines()[-1] == "bed-reap: clean"
    assert doubles.calls == [("reset_logged_in_consoles", LAB)], "only the console look"
    assert all(h.closed for h in bed_reap.unix_bed_hosts(lab, LAB))


def test_every_kind_of_leftover_is_removed_through_its_own_remover(cell, doubles, lab, capsys):
    dirty = _snap(
        tunnel_procs=frozenset({"100 t-1", "101 t-1", "102 t-2"}),
        impair_timers=frozenset({"200 edge eth1.100"}),
        nc_listeners=frozenset({"300 nc -l -w 30 9000", "301 nc -l 9001"}),
        staging=frozenset({"/tmp/otto-abc", "/tmp/otto_old"}),
        qdiscs={
            "eth1.100": QdiscReads(QDISC_SCOPED_ONE, FILTER_SCOPED_ONE),
            "eth2": QdiscReads(""),
        },
        check_echoes=frozenset({"401 otto-check:v1:5e8f68:-:tcp:segment:test1"}),
        receive=RECEIVES,
    )
    doubles.snapshots["test1"] = [dirty, _snap()]
    status, out = _reap(cell, capsys)
    assert status == 0, out
    assert doubles.calls == [
        ("remove_tunnels", lab, ["t-1", "t-2"]),
        ("read_links", "test1"),
        ("remove_entry", "test1", "ottoifb2"),
        ("remove_entry", "test1", "ottoifb77"),
        ("cancel_timers", "test1"),
        ("kill_listeners", "test1", [300, 301]),
        ("remove_staging", "test1", ["/tmp/otto-abc", "/tmp/otto_old"]),
        ("clear_qdisc", "test1", "eth1.100"),
        ("kill_echoes", "test1", [401]),
        ("repair_links", lab),
        ("reset_logged_in_consoles", LAB),
    ]
    for line in (
        "removed test1: otto-tunnel t-1",
        "removed test1: otto-tunnel t-2",
        "removed test1: 2 otto-impair timer(s)",
        "removed test1: nc listener pid 300",
        "removed test1: staging entry /tmp/otto_old",
        "removed test1: otto qdisc on eth1.100 (scoped)",
        "removed test1: otto ifb device ottoifb2 for eth1",
        "removed test1: otto ifb device ottoifb77 for no interface",
        "clean",
    ):
        assert f"bed-reap: {line}" in out, (line, out)


def test_one_device_that_cannot_be_removed_does_not_stop_the_others(cell, doubles, lab, capsys):
    doubles.snapshots["test1"] = [_snap(receive=RECEIVES), _snap()]
    doubles.receive_failures["ottoifb2"] = "the host said no"
    status, out = _reap(cell, capsys)
    assert status == 1, out
    assert "test1: otto ifb device ottoifb2 for eth1: the host said no" in out
    assert "removed test1: otto ifb device ottoifb77 for no interface" in out


def test_the_reap_says_what_it_left():
    """Against a host that has the devices, not a double of the removal."""
    host = ReceiveHost(id="test1")
    for device in ("ottoifb77", "ottoifb78"):
        host.rx.add(device)
    host.tree("ottoifb77").qdisc = "qdisc htb 1: root refcnt 2 r2q 10 default 0\n"
    out = bed_reap.Outcome()
    asyncio.run(bed_reap._reap_receive(host, out))
    what = "test1: otto ifb device ottoifb77 for no interface"
    assert out.failures == [f"{what} stays: ottoifb77 has a qdisc otto did not create"]
    assert out.removed == ["test1: otto ifb device ottoifb78 for no interface"]
    assert list(host.rx.ifbs) == ["ottoifb77"]


@pytest.mark.parametrize("hidden", ["ottoifb77", "ocka1b2c3"], ids=["the device", "a check's veth"])
def test_a_listing_of_devices_that_cannot_be_read_removes_nothing(hidden: str) -> None:
    host = ReceiveHost(id="test1", netdevs=["eth1", "ocka1b2c3"])
    host.rx.add("ottoifb77")
    host.rx.add("ottotry3")
    read = host._read

    def cut(cmd: str):
        answer = read(cmd)
        lines = answer.output.splitlines(keepends=True)
        return host._ok(cmd, "".join("3\n" if hidden in line else line for line in lines))

    host._read = cut
    with pytest.raises(LinkCommandFailedError, match="gave no usable answer"):
        asyncio.run(bed_reap._reap_receive(host, bed_reap.Outcome()))
    assert host.sudo_commands == []


@pytest.mark.parametrize("shown", ["50\n", ""], ids=["a part of its line", "no line"])
def test_a_snapshot_that_cannot_list_the_devices_reaps_nothing(shown: str) -> None:
    """The device would pass for an interface, and its tree for one that otto left on it."""
    host = ReceiveHost(id="test1")
    host.rx.add("ottoifb77")
    host.tree("ottoifb77").qdisc = f"{MARKED_ROOT}\nqdisc fq 8003: parent 6f74:1 limit 10000p\n"
    host.netem_capable = True
    read = host._read

    def cut(cmd: str):
        answer = read(cmd)
        lines = answer.output.splitlines(keepends=True)
        hidden = cmd == LINK_SHOW_COMMAND
        said = "".join(shown if hidden and "ottoifb77" in line else line for line in lines)
        return host._ok(cmd, said)

    host._read = cut
    out = bed_reap.Outcome()
    asyncio.run(bed_reap._reap_unix(DoubleLab(hosts={"test1": host}, links=[]), [host], out))
    assert host.sudo_commands == []
    [why] = out.unreachable
    assert "ip -o link show" in why


def test_a_device_that_has_to_stay_is_never_called_removed(cell, doubles, lab, capsys):
    doubles.snapshots["test1"] = [_snap(receive=RECEIVES), _snap()]
    for device in ("ottoifb2", "ottoifb77"):
        doubles.receive_kept[device] = "its ingress hook holds something otto did not create"
    status, out = _reap(cell, capsys)
    assert status == 1, out
    assert "test1: otto ifb device ottoifb2 for eth1 stays: its ingress hook holds" in out
    assert "removed test1" not in out


def test_an_impairment_that_went_and_a_device_that_stays_are_told_apart(cell, doubles, lab, capsys):
    doubles.snapshots["test1"] = [_snap(receive=RECEIVES), _snap()]
    doubles.receive_kept["ottoifb2"] = "eth1 has a clsact hook otto did not create"
    doubles.receive_cleared.add("ottoifb2")
    status, out = _reap(cell, capsys)
    assert status == 1, out
    assert "removed test1: impairment on otto ifb device ottoifb2 for eth1\n" in out
    assert "test1: otto ifb device ottoifb2 for eth1 stays: eth1 has a clsact hook" in out
    assert "removed test1: otto ifb device ottoifb2" not in out


def test_an_unflagged_host_is_reaped_but_its_link_state_is_never_read(cell, doubles, lab, capsys):
    """A host not marked ``netem_capable`` keeps its tunnel, listener and staging
    reap; its snapshot skips the ``tc`` and timer reads, so the timer-cancel and
    qdisc-clear branches are never reached for it (#596)."""
    lab.hosts["test3"].netem_capable = False
    dirty = _snap(
        tunnel_procs=frozenset({"100 t-1"}),
        impair_timers=frozenset({"200 edge eth1.100"}),
        staging=frozenset({"/tmp/otto-abc"}),
        qdiscs={"eth1.100": QdiscReads(QDISC_SCOPED_ONE, FILTER_SCOPED_ONE)},
    )
    doubles.snapshots["test3"] = [dirty, _snap()]
    status, out = _reap(cell, capsys)
    assert status == 0, out
    assert set(doubles.link_state["test3"]) == {False}
    assert set(doubles.link_state["test1"]) == {True}
    test3_calls = [c for c in doubles.calls if "test3" in c[1:]]
    assert test3_calls == [("remove_staging", "test3", ["/tmp/otto-abc"])]
    assert ("remove_tunnels", lab, ["t-1"]) in doubles.calls


def test_an_interrupted_runs_otto_check_echo_is_killed_by_the_reap(cell, doubles, lab, capsys):
    """#1131: a killed gate left an otto-check echo on test3; the next lane's reap kills it."""
    echo = "2101878 otto-check:v1:5e8f68:-:tcp:segment:test3"
    doubles.snapshots["test1"] = [_snap(check_echoes=frozenset({echo})), _snap()]
    status, out = _reap(cell, capsys)
    assert status == 0, out
    assert ("kill_echoes", "test1", [2101878]) in doubles.calls
    assert f"bed-reap: removed test1: tunnel-check echo {echo}" in out


def test_an_echo_that_survives_its_kill_is_a_failure_after_the_hosts_other_removers(
    cell, doubles, lab, monkeypatch, capsys
):
    echo = "2101878 otto-check:v1:5e8f68:-:tcp:segment:test3"
    stuck = _snap(check_echoes=frozenset({echo}), staging=frozenset({"/tmp/otto-x"}))
    doubles.snapshots["test1"] = [stuck, _snap(check_echoes=frozenset({echo}))]

    async def survives(host, pids):
        doubles.calls.append(("kill_echoes", host.id, pids))
        raise RuntimeError("otto-check echoes survived their kill: [2101878]")

    monkeypatch.setattr(bed_reap, "kill_echoes", survives)
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert ("remove_staging", "test1", ["/tmp/otto-x"]) in doubles.calls
    assert "bed-reap: failed test1: otto-check echoes survived their kill: [2101878]" in out


def test_the_reap_kills_echoes_with_the_tunnel_checks_own_confirmed_kill(monkeypatch):
    """One decision: the reap and ``otto tunnel check``'s sweep kill echoes the same way,
    and an echo that survives, or a ps that cannot say, is a failure."""
    from otto.tunnel import _tunnel_echoes

    answers = iter([set(), {7}, None])
    seen = []

    async def kill_confirmed(host, pids):
        seen.append((host, pids))
        return next(answers)

    monkeypatch.setattr(_tunnel_echoes, "kill_confirmed", kill_confirmed)
    asyncio.run(bed_reap.kill_echoes("h", [7, 8]))
    assert seen == [("h", [7, 8])]
    with pytest.raises(RuntimeError, match=r"survived their kill: \[7\]"):
        asyncio.run(bed_reap.kill_echoes("h", [7]))
    with pytest.raises(RuntimeError, match="could not list"):
        asyncio.run(bed_reap.kill_echoes("h", [7]))


def test_a_foreign_qdisc_is_kept_and_keeps_the_bed_dirty(cell, doubles, lab, capsys):
    foreign = _snap(qdiscs={"eth2": QdiscReads(FOREIGN_ROOT)})
    doubles.snapshots["test3"] = [foreign, foreign]
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "clear_qdisc" not in _names(doubles)
    assert "repair_links" not in _names(doubles)
    assert "test3 still carries 1 leftover(s)" in out
    assert "foreign qdisc (not otto's, kept)" in out
    assert "bed-reap: clean" not in out


def test_a_dirty_reap_is_noted_on_the_lease_and_a_clean_one_clears_it(cell, doubles, lab, capsys):
    """The release reads the note, so a reap that failed in a nested lane still keeps the lease."""
    stuck = _snap(nc_listeners=frozenset({"300 nc -l 9000"}))
    doubles.snapshots["test1"] = [stuck, stuck]
    assert _reap(cell, capsys)[0] == bed_reap.EXIT_DIRTY
    assert bed_lease.read_record(cell).reap_failed is True
    doubles.snapshots["test1"] = [_snap(), _snap()]
    assert _reap(cell, capsys)[0] == 0
    assert bed_lease.read_record(cell).reap_failed is False


def test_a_reap_that_raises_is_noted_as_failed(cell, doubles, lab, monkeypatch, capsys):
    def boom(*args, **kwargs):
        raise RuntimeError("the reap itself broke")

    monkeypatch.setattr(bed_reap, "_await_hopped_guests", boom)
    with pytest.raises(RuntimeError):
        _reap(cell, capsys)
    assert bed_lease.read_record(cell).reap_failed is True


def test_what_survives_its_removal_is_the_verdict(cell, doubles, lab, capsys):
    stuck = _snap(nc_listeners=frozenset({"300 nc -l 9000"}))
    doubles.snapshots["test1"] = [stuck, stuck]
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "removed test1: nc listener pid 300" in out
    assert "test1 still carries 1 leftover(s):\n  nc listener: 300 nc -l 9000" in out


def test_a_repair_failure_is_reported_as_failed(cell, doubles, lab, capsys):
    doubles.snapshots["test1"] = [_snap(impair_timers=frozenset({"200 edge eth1.100"})), _snap()]
    doubles.repair_failures = ["edge: clear did not take on test1"]
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "bed-reap: failed edge: clear did not take on test1" in out


def _hub_with_two_interfaces():
    """tech1's shape: a hop-derived link with a bare hub end, on a hub declaring two."""
    from tests.unit.link.test_resolve import BARE, _declaring

    lab = _declaring(eth2="192.168.1.11", **{"bbeth-1350": "198.51.100.18"})
    lab.hosts["test1"].ip = "10.10.201.11"
    return lab, BARE


def test_an_end_the_link_layer_cannot_place_is_no_reap_failure(capsys):
    """#1771: ``repair_all`` counts the link as not repaired; the reap's sweep covers the end."""
    lab, link = _hub_with_two_interfaces()
    assert asyncio.run(bed_reap.repair_links(lab, swept={"test1", "test2"})) == []
    out = capsys.readouterr().out
    assert f"bed-reap: unresolved, left to the qdisc sweep: {link.id}: " in out
    assert "ambiguous interface" in out


def test_an_unplaced_end_outside_the_sweep_still_fails_the_reap(capsys):
    lab, link = _hub_with_two_interfaces()
    (failure,) = asyncio.run(bed_reap.repair_links(lab, swept={"test2"}))
    assert failure.startswith(f"{link.id}: ")
    assert "does not sweep (test1)" in capsys.readouterr().out


def test_a_snapshot_without_link_state_is_not_a_sweep(cell, doubles, lab, capsys):
    lab.hosts["test3"].netem_capable = False
    doubles.snapshots["test1"] = [_snap(impair_timers=frozenset({"200 edge eth1.100"})), _snap()]
    status, out = _reap(cell, capsys)
    assert status == 0, out
    assert "test1" in doubles.swept
    assert "test3" not in doubles.swept


def test_an_unplaced_end_beside_a_host_that_does_not_answer_still_fails_the_reap(capsys):
    """A host that did not answer is a live miss: the whole link stays a reap failure."""
    from tests.unit.link.test_resolve import _route_lookup_unanswered

    lab, link = _hub_with_two_interfaces()
    _route_lookup_unanswered(lab.hosts["test2"])
    (failure,) = asyncio.run(bed_reap.repair_links(lab, swept={"test1", "test2"}))
    assert failure.startswith(f"{link.id}: ")
    assert "unresolved" not in capsys.readouterr().out


def test_a_host_whose_qdiscs_cannot_be_read_fails_the_reap(cell, doubles, monkeypatch, capsys):
    """The repair pass that follows a cancelled timer may have missed an impairment there."""
    from tests.unit.link.test_manage_impair import _bed

    links_lab, test1, *_ = _bed()
    monkeypatch.setattr(bed_lease, "load_labs", lambda *args: links_lab)
    monkeypatch.setattr(bed_reap, "repair_links", _real_repair_links)
    answered = test1.exec

    async def lost(cmd, **kw):
        if cmd == receive.ALL_QDISCS_COMMAND:
            raise ConnectionError("down")
        return await answered(cmd, **kw)

    test1.exec = lost
    doubles.snapshots["test2"] = [_snap(impair_timers=frozenset({"200 edge eth1.100"})), _snap()]
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "test1: could not be fully read for impairments no link places" in out


def test_a_sibling_link_sharing_the_id_keeps_its_live_failure(monkeypatch, capsys):
    """Defensive filter test for two failure messages sharing a link id."""
    from otto.link.manage import RepairAllReport

    unplaced = "a--b: host 'a': ambiguous interface, specify one of: eth1, eth2"
    live = "a--b: b/eth1: host 'b' unreachable"
    report = RepairAllReport(
        failures=[unplaced, live], unresolved_hosts={unplaced: frozenset({"a"})}
    )

    async def repair_all(*, lab):
        return report

    monkeypatch.setattr("otto.link.manage.repair_all", repair_all)
    assert asyncio.run(bed_reap.repair_links(object(), swept={"a"})) == [live]
    assert f"bed-reap: unresolved, left to the qdisc sweep: {unplaced}" in capsys.readouterr().out


def test_an_unreachable_host_is_reported_and_the_others_are_reaped(cell, doubles, lab, capsys):
    doubles.unreachable = {"test1"}
    doubles.snapshots["test3"] = [_snap(staging=frozenset({"/tmp/otto-x"})), _snap()]
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "bed-reap: unreachable test1: test1 is down" in out
    assert ("remove_staging", "test3", ["/tmp/otto-x"]) in doubles.calls
    assert "test1 still carries" not in out, "no after-snapshot of a host never reached"


def test_a_remover_that_raises_is_a_failure_and_the_host_is_still_judged(
    cell, doubles, lab, monkeypatch, capsys
):
    async def boom(host, pids):
        raise RuntimeError("kill: permission denied")

    monkeypatch.setattr(bed_reap, "kill_listeners", boom)
    stuck = _snap(nc_listeners=frozenset({"300 nc -l 9000"}))
    doubles.snapshots["test1"] = [stuck, stuck]
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "bed-reap: failed test1: kill: permission denied" in out
    assert "unreachable" not in out
    assert "test1 still carries 1 leftover(s)" in out, "the after-snapshot is still taken"


def test_the_verdict_is_taken_after_the_docker_and_product_steps(cell, doubles, lab, capsys):
    """An orphan stack the docker step removes is not residual: the after-snapshot comes last."""
    orphan = _snap(docker_containers=frozenset({"c1 unix-project1-e2e-1a2b-api-1"}))
    doubles.snapshots["test1"] = [orphan, orphan, _snap()]
    doubles.docker_parents = ["test1"]
    calls = doubles.calls

    async def reap_docker(host):
        calls.append(("reap_docker", host.id))
        doubles.snapshots["test1"].pop(0)  # the stack is gone from the next read
        return ["container c1"]

    doubles_docker = bed_reap._docker()
    doubles_docker.reap_docker = reap_docker
    status, out = _reap(cell, capsys, full=True)
    assert status == 0, out
    assert [c[0] for c in calls] == [
        "reap_docker",
        "remove_labelled_images",
        "sweep_stale_scans",
        "run_lab_health",
    ]
    assert "still carries" not in out


def test_a_failing_builds_or_parents_lookup_is_a_failure_not_a_crash(
    cell, doubles, lab, monkeypatch, capsys
):
    def boom():
        raise RuntimeError("no embedded product")

    monkeypatch.setattr(bed_reap._builds(), "declared_builds", boom)
    monkeypatch.setattr(
        bed_reap._docker(), "docker_parents", lambda hosts: (_ for _ in ()).throw(KeyError("x"))
    )
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "bed-reap: failed product builds: no embedded product" in out
    assert "bed-reap: failed docker parents: 'x'" in out


# --- docker, the product, the consoles ---------------------------------------------


def test_docker_is_reaped_on_the_parents_under_their_own_pool_lease(cell, doubles, lab, capsys):
    doubles.docker_parents = ["test1", "test3"]
    status, out = _reap(cell, capsys)
    assert status == 0, out
    assert doubles.leased == [
        ("enter", "test1"),
        ("sweep", "test1"),
        ("exit", "test1"),
        ("enter", "test3"),
        ("sweep", "test3"),
        ("exit", "test3"),
    ]
    assert ("reap_docker", "test1") in doubles.calls
    assert ("remove_labelled_images", "test3", "otto-e2e-699") in doubles.calls
    assert "removed test1: docker container c1" in out
    assert "removed test3: docker image sha256:img" in out


def test_the_reap_sweeps_stale_scans_on_each_parent_under_its_lease(cell, doubles, lab, capsys):
    doubles.docker_parents = ["test1"]
    status, out = _reap(cell, capsys)
    assert status == 0, out
    assert "removed test1: docker image sha256:x" in out
    assert doubles.leased == [("enter", "test1"), ("sweep", "test1"), ("exit", "test1")]


def test_a_sweep_error_is_a_failure_naming_the_parent(cell, doubles, lab, capsys):
    from otto.host.docker_cli import SweepReport

    doubles.docker_parents = ["test3"]
    doubles.sweep_report = SweepReport([], ["docker image rm -- sha256:x: permission denied"])
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "test3: docker scan sweep: docker image rm -- sha256:x: permission denied" in out


def test_the_reap_and_the_reader_share_one_sweep():
    import otto.host.docker_cli
    import tests._fixtures.docker_reap

    assert tests._fixtures.docker_reap.sweep_stale_scans is otto.host.docker_cli.sweep_stale_scans


def test_a_docker_failure_names_the_parent_and_the_reap_goes_on(
    cell, doubles, lab, monkeypatch, capsys
):
    async def boom(host):
        raise RuntimeError("daemon not running")

    doubles.docker_parents = ["test1"]
    monkeypatch.setattr(bed_reap._docker(), "reap_docker", boom)
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "bed-reap: failed test1: docker: daemon not running" in out
    assert doubles.leased[-1] == ("exit", "test1")


def _half_built(tmp_path):
    """A declared build with its directory and without its artifact: a cut build's remains."""
    build_dir = tmp_path / "b"
    (build_dir / "zephyr").mkdir(parents=True)
    return types.SimpleNamespace(
        os_version="3.7", build_dir=str(build_dir), zver="v3_7", artifact=build_dir / "zephyr/x"
    )


def test_a_declared_build_that_was_never_started_is_left_alone(
    cell, doubles, lab, tmp_path, capsys
):
    doubles.builds = [
        types.SimpleNamespace(
            os_version="3.7", build_dir=str(tmp_path / "b"), zver="v3_7", artifact=tmp_path / "b/x"
        )
    ]
    status, out = _reap(cell, capsys)
    assert status == 0, out
    assert "build_extension" not in _names(doubles)
    assert not (tmp_path / "b").exists()
    assert "product" not in out


def test_a_declared_build_whose_artifact_is_missing_is_rebuilt_from_scratch(
    cell, doubles, lab, tmp_path, capsys
):
    half = tmp_path / "build-3.7"
    (half / "zephyr").mkdir(parents=True)
    (half / "zephyr" / "stale.o").write_text("")
    whole = tmp_path / "build-4.4"
    (whole / "zephyr").mkdir(parents=True)
    (whole / "zephyr" / "x.stripped.llext").write_text("")
    doubles.builds = [
        types.SimpleNamespace(
            os_version="3.7",
            build_dir=str(half),
            zver="v3_7",
            artifact=half / "zephyr/x.stripped.llext",
        ),
        types.SimpleNamespace(
            os_version="4.4",
            build_dir=str(whole),
            zver="v4_4",
            artifact=whole / "zephyr/x.stripped.llext",
        ),
    ]
    status, out = _reap(cell, capsys)
    assert status == 0, out
    assert [c for c in doubles.calls if c[0] == "build_extension"] == [
        ("build_extension", str(half), "v3_7")
    ]
    assert not (half / "zephyr" / "stale.o").exists()
    assert f"removed product build dir {half} (artifact missing)" in out
    assert f"removed product 3.7 rebuilt into {half}" in out


def test_a_rebuild_that_fails_is_reported_as_failed(
    cell, doubles, lab, monkeypatch, tmp_path, capsys
):
    async def boom(build_dir, zver):
        raise RuntimeError("west: no toolchain")

    monkeypatch.setattr(bed_reap._builds(), "build_extension", boom)
    doubles.builds = [_half_built(tmp_path)]
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "bed-reap: failed product 3.7: west: no toolchain" in out


def test_the_console_step_runs_only_with_full_and_restart_qemu_passes_through(
    cell, doubles, lab, capsys
):
    _reap(cell, capsys)
    assert "run_lab_health" not in _names(doubles)
    _reap(cell, capsys, full=True)
    assert doubles.calls[-1] == ("run_lab_health", False)
    _reap(cell, capsys, full=True, restart_qemu=True)
    assert doubles.calls[-1] == ("run_lab_health", True)


def test_an_unhealthy_console_step_is_a_failure(cell, doubles, lab, capsys):
    doubles.health_status = 1
    status, out = _reap(cell, capsys, full=True)
    assert status == bed_reap.EXIT_DIRTY
    assert "bed-reap: failed the console step reported an unhealthy bed" in out


def _console(monkeypatch, out: str, rc: int = 0, err: str = "") -> dict:
    """What lab_health's own ``_check_console(logout=True)`` answers for the probe's *out*.

    The reap's console tests read real results, never hand-written ones, so a
    reworded result in lab_health fails here instead of going quiet.
    """
    from scripts import lab_health
    from tests.unit.scripts.test_lab_health import _SERVER, _console_entry, _fake_ssh

    _fake_ssh(monkeypatch, out, rc, err)
    return lab_health._check_console(_console_entry(creds=True), {"test1": _SERVER}, logout=True)


def test_a_console_left_logged_in_is_reset_by_every_reap_not_only_full(
    cell, doubles, lab, capsys, monkeypatch
):
    """#1124: an interrupted lane left a console logged in; the next lane's quick reap,
    and the reap an interrupted gate runs for itself, reset it instead of saying clean."""
    doubles.consoles = [("test2", _console(monkeypatch, "LOGGED-IN\nRESET-OK"))]
    status, out = _reap(cell, capsys)
    assert status == 0
    assert "bed-reap: removed test2: console reset from LOGGED-IN" in out
    assert ("reset_logged_in_consoles", cell.lab_file) in doubles.calls
    assert "run_lab_health" not in _names(doubles), "the full health report stays --full only"


def test_a_console_at_its_login_prompt_is_no_line_and_the_bed_is_clean(
    cell, doubles, lab, capsys, monkeypatch
):
    doubles.consoles = [("bb1350", _console(monkeypatch, "AT-LOGIN"))]
    status, out = _reap(cell, capsys)
    assert status == 0
    assert "console" not in out
    assert out.rstrip().endswith("bed-reap: clean")


@pytest.mark.parametrize(
    ("probe", "shown", "recovery"),
    [
        (
            ("LOGGED-IN\nRESET-FAILED '~ # '",),
            "LOGGED-IN (reset failed: '~ # ')",
            "`make console-logout`",
        ),
        (("SILENT",), "SILENT (no bytes)", "`make qemu-restart` (the guest is not answering)"),
        (
            ("CONNFAIL refused",),
            "DOWN (CONNFAIL refused)",
            "`make qemu-restart` (the guest is not answering)",
        ),
        (
            ("BUSY",),
            "BUSY (port held)",
            "`make bed-status` (another client holds the console port)",
        ),
        (
            ("", 255, ""),
            "HOP-FAIL (rc=255)",
            "`make vm-health` (the console server did not answer)",
        ),
    ],
)
def test_a_console_the_reap_cannot_bring_to_its_login_prompt_refuses_the_lane(
    cell, doubles, lab, capsys, monkeypatch, probe, shown, recovery
):
    """The lane refuses with the console named and what recovers it, never three red tests."""
    doubles.consoles = [("test2", _console(monkeypatch, *probe))]
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert f"bed-reap: failed console test2: {shown}; see {recovery}" in out
    assert "bed-reap: clean" not in out


def test_full_resets_the_consoles_through_the_makefile_not_twice(cell, doubles, lab, capsys):
    """#1124 review: with --full (and --restart-qemu) the reset is the Makefile run's own,
    after the guest restart, so a wedged guest is not judged before it is restarted."""
    status, out = _reap(cell, capsys, full=True, restart_qemu=True)
    assert status == 0, out
    assert "reset_logged_in_consoles" not in _names(doubles)
    assert doubles.calls[-1] == ("run_lab_health", True)


def test_run_lab_health_runs_the_makefiles_console_targets(monkeypatch):
    """The console lines live in the Makefile. The restart resets the consoles in its own
    run, so a console left logged in cannot fail the restart's report first (#1124 review)."""
    seen = []
    status = {"code": 0}

    class _Proc:
        async def wait(self):
            return status["code"]

    async def spawn(*argv, cwd, env):
        assert argv[:2] == ("make", "--no-print-directory")
        assert cwd == bed_reap.REPO_ROOT
        seen.append(argv[2:])
        return _Proc()

    monkeypatch.setattr(bed_reap.asyncio, "create_subprocess_exec", spawn)

    def health(*, restart_qemu):
        return asyncio.run(
            bed_reap.run_lab_health(restart_qemu=restart_qemu, labs=None, lab_file=LAB, root=ROOT)
        )

    assert health(restart_qemu=False) == 0
    assert health(restart_qemu=True) == 0
    assert seen == [
        ("console-logout", "BED_LABS=", f"LAB_FILE={LAB.absolute()}"),
        ("qemu-restart", "LOGOUT_CONSOLES=1", "BED_LABS=", f"LAB_FILE={LAB.absolute()}"),
    ]
    status["code"] = 2
    assert health(restart_qemu=True) == 2


def test_qemu_restart_with_logout_consoles_passes_lab_healths_logout_flag():
    """The Makefile line the reap's restart relies on: one lab_health run, both flags."""
    import subprocess

    out = subprocess.run(
        ["make", "-n", "--no-print-directory", "qemu-restart", "LOGOUT_CONSOLES=1"],
        cwd=bed_reap.REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    (line,) = [ln for ln in out.splitlines() if "scripts/lab_health.py" in ln]
    assert "--restart-qemu" in line
    assert "--logout-consoles" in line


# --- the CLI --------------------------------------------------------------------


def _main(root: Path, *argv: str) -> int:
    """Run the reap in-process against *root*, in a lease-free environment (#819)."""
    with mock.patch.dict(os.environ, lease_free_environ(BED_LEASE_ROOT=str(root)), clear=True):
        return bed_reap.main(["--lab", str(LAB), *argv])


def test_a_unit_only_quick_reaps_nothing(tmp_path, doubles, lab, capsys):
    status = _main(
        tmp_path, "--pid", str(ME), "--unless-all-under", "tests/unit", "--", "tests/unit/x.py"
    )
    assert status == 0
    assert "no bed path in PATHS, no reap" in capsys.readouterr().out
    assert doubles.calls == []
    assert not (tmp_path / "tech1.json").exists()


def test_restart_qemu_without_full_is_a_usage_error(tmp_path, doubles, lab, capsys):
    assert _main(tmp_path, "--pid", str(ME), "--restart-qemu") == bed_lease.EXIT_USAGE
    assert "--restart-qemu needs --full" in capsys.readouterr().err


def test_the_reap_shares_the_lease_verbs_argument_shape(tmp_path, doubles, lab, capsys):
    """One parser builder for the cell and the run: a stray PATHS is the lease's usage error."""
    assert _main(tmp_path, "--pid", str(ME), "tests/unit/x.py") == bed_lease.EXIT_USAGE
    assert "PATHS are only read after --unless-all-under" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        _main(tmp_path)  # --pid is required, as the lease's acquire and release require it


def test_a_pid_that_does_not_exist_is_a_usage_error(tmp_path, doubles, lab, capsys):
    proc_free = 2**22 - 1
    assert _main(tmp_path, "--pid", str(proc_free)) == bed_lease.EXIT_USAGE


def test_main_reaps_through_the_cell_the_lab_file_names(
    tmp_path, doubles, lab, monkeypatch, capsys
):
    monkeypatch.setattr(
        bed_lease,
        "load_cell",
        lambda lab_file, root, **kw: bed_lease.Cell("tech1", lab_file, ["unix"], [], root),
    )
    assert _main(tmp_path, "--pid", str(ME), "--full") == 0
    assert doubles.calls[-1] == ("run_lab_health", False)
    assert (tmp_path / "tech1.json").exists(), "the lease the lane releases after"


# --- the hopped guest -------------------------------------------------------------


def test_the_reap_reaches_the_hopped_guest_after_waiting_for_its_sshd(
    cell, doubles, lab, monkeypatch, capsys
):
    assert [h.id for h in bed_reap.unix_bed_hosts(lab, LAB)] == ["test1", "test3", "ubu2404-qemu"]
    polls = []

    def fake_wait(host, hops):
        polls.append(host["element"])
        return {"ok": True, "status": "up", "info": ""}

    monkeypatch.setattr(bed_reap, "wait_for_hopped_ssh", fake_wait)
    doubles.snapshots["ubu2404-qemu"] = [
        _snap(staging=frozenset({"/run/chaos/shutdown_hold"})),
        _snap(),
    ]
    status, out = _reap(cell, capsys)
    assert status == 0, out
    assert polls == ["ubu2404"]
    assert ("remove_staging", "ubu2404-qemu", ["/run/chaos/shutdown_hold"]) in doubles.calls
    assert lab.hosts["ubu2404-qemu"].closed


def test_a_hopped_guest_whose_sshd_never_answers_is_unreachable(
    cell, doubles, lab, monkeypatch, capsys
):
    monkeypatch.setattr(
        bed_reap,
        "wait_for_hopped_ssh",
        lambda host, hops: {"ok": False, "status": "DOWN", "info": "no sshd"},
    )
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "bed-reap: unreachable ubu2404-qemu: DOWN" in out
    assert "ubu2404-qemu" not in [c[1] for c in doubles.calls if len(c) > 1]


# --- the guest units systemd restarted (#1389) ----------------------------------------


def _unit(restarts: int, *, unit="zephyr-qemu-v4_4_lfs.service", hop="test4", log=()) -> dict:
    return {"hop": hop, "unit": unit, "restarts": restarts, "since": "Fri 05:10", "log": list(log)}


_CRASH = (">>> ZEPHYR FATAL ERROR 2: Stack overflow", "Current thread: 0x1 (shell_telnet)")
_KEY = "test4/zephyr-qemu-v4_4_lfs.service"


def test_the_first_look_names_what_restarted_before_the_run():
    lines = bed_reap.guest_restart_lines([_unit(0, unit="a.service"), _unit(3, log=_CRASH)], None)
    assert lines == [
        (
            "guest unit zephyr-qemu-v4_4_lfs.service on test4 was restarted by systemd 3 times "
            "before this run (up since Fri 05:10)"
        ),
        "    >>> ZEPHYR FATAL ERROR 2: Stack overflow",
        "    Current thread: 0x1 (shell_telnet)",
    ]


@pytest.mark.parametrize(
    ("before", "now", "said"),
    [
        ({_KEY: 3}, 3, None),
        ({_KEY: 3}, 4, "once DURING THIS RUN"),
        ({_KEY: 0}, 2, "2 times DURING THIS RUN"),
        ({}, 1, "once before this run"),  # the unit's own first look: nothing says when
        ({_KEY: 5}, 2, "2 times DURING THIS RUN"),  # started by hand since: all of it is new
        ({_KEY: 5}, 0, None),
    ],
)
def test_a_later_look_names_only_what_restarted_since_the_last_one(before, now, said):
    lines = bed_reap.guest_restart_lines([_unit(now)], before)
    if said is None:
        assert lines == []
    else:
        (line,) = lines
        assert f"was restarted by systemd {said} (up since" in line


def test_a_reap_keeps_each_guest_units_restart_count_on_the_lease(cell, doubles, lab, capsys):
    doubles.guest_units = [_unit(3, log=_CRASH), _unit(0, unit="busybox-qemu-1.16.1.service")]
    status, out = _reap(cell, capsys)
    assert status == 0, "restarts from before the run fail nothing"
    assert "bed-reap: guest unit zephyr-qemu-v4_4_lfs.service on test4 was restarted" in out
    assert "3 times before this run" in out
    assert out.strip().splitlines()[-1] == "bed-reap: clean"
    record = bed_lease.read_record(cell)
    assert record is not None
    assert record.guest_restarts == {_KEY: 3, "test4/busybox-qemu-1.16.1.service": 0}


def test_a_guest_that_restarts_under_a_lane_is_named_by_the_lanes_last_reap(
    cell, doubles, lab, capsys
):
    """The lane's first reap reads the counts; its last one names the unit that rose,
    quoting the crash, and fails the lane; the next reap of the same run does not say
    it again."""
    doubles.guest_units = [_unit(0)]
    _, first = _reap(cell, capsys)
    assert "guest unit" not in first
    doubles.guest_units = [_unit(1, log=_CRASH)]
    status, last = _reap(cell, capsys)
    assert status == bed_reap.EXIT_GUEST_RESTARTED
    assert last.strip().splitlines()[-2:] == [
        "bed-reap: clean",
        "bed-reap: a guest unit was restarted DURING THIS RUN: the lane fails (the bed is clean)",
    ]
    record = bed_lease.read_record(cell)
    assert record is not None
    assert not record.reap_failed, "the bed is clean: a release frees it"
    assert (
        "bed-reap: guest unit zephyr-qemu-v4_4_lfs.service on test4 was restarted by systemd "
        "once DURING THIS RUN (up since Fri 05:10)\n"
        "bed-reap:     >>> ZEPHYR FATAL ERROR 2: Stack overflow\n"
        "bed-reap:     Current thread: 0x1 (shell_telnet)\n"
    ) in last
    status, again = _reap(cell, capsys)
    assert status == 0
    assert "guest unit" not in again


def test_a_dirty_bed_outranks_a_guest_that_restarted(cell, doubles, lab, capsys):
    """Dirt keeps the lease; the guest's restart is still named."""
    doubles.guest_units = [_unit(0)]
    _reap(cell, capsys)
    doubles.guest_units = [_unit(1)]
    doubles.guest_hops_unread = []
    doubles.unreachable.add("test1")
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "once DURING THIS RUN" in out
    assert "the lane fails" not in out
    record = bed_lease.read_record(cell)
    assert record is not None
    assert record.reap_failed


def test_the_lanes_reap_step_frees_the_clean_bed_it_fails_on(
    tmp_path, doubles, lab, monkeypatch, capsys
):
    """A recipe stops at the failing reap, before its release: the step frees the bed."""
    cell = bed_lease.Cell("tech1", LAB, ["unix"], [], tmp_path)
    monkeypatch.setattr(bed_lease, "load_cell", lambda lab_file, root, **kw: cell)
    doubles.guest_units = [_unit(0)]
    assert _main(tmp_path, "--pid", str(ME)) == 0
    assert bed_lease.read_record(cell) is not None, "a clean reap leaves the release to the lane"
    doubles.guest_units = [_unit(1)]
    assert _main(tmp_path, "--pid", str(ME)) == bed_reap.EXIT_GUEST_RESTARTED
    assert bed_lease.read_record(cell) is None
    assert "the lane fails" in capsys.readouterr().out


def test_a_nested_lanes_reap_step_fails_and_leaves_the_outer_runs_lease(
    tmp_path, doubles, lab, monkeypatch, capsys
):
    """Under `make gate-tip`, another lane or a `make bed-lease` hold, the lease is the
    outer run's: the failing step frees nothing."""
    cell = bed_lease.Cell("tech1", LAB, ["unix"], [], tmp_path)
    monkeypatch.setattr(bed_lease, "load_cell", lambda lab_file, root, **kw: cell)
    outer = os.getppid()
    with mock.patch.dict(os.environ, lease_free_environ(BED_LEASE_ROOT=str(tmp_path)), clear=True):
        assert bed_lease.acquire(cell, outer, "an outer run") == 0
    doubles.guest_units = [_unit(0)]
    assert _main(tmp_path, "--pid", str(ME)) == 0
    doubles.guest_units = [_unit(1)]
    assert _main(tmp_path, "--pid", str(ME)) == bed_reap.EXIT_GUEST_RESTARTED
    record = bed_lease.read_record(cell)
    assert record is not None, "the outer run still holds the bed"
    assert record.pid == outer
    out = capsys.readouterr().out
    assert "the lane fails" in out
    assert f"not held by pid {ME}" in out, "the release itself refused"


def test_a_hop_that_did_not_answer_keeps_its_last_counts(cell, doubles, lab, capsys):
    doubles.guest_units = [_unit(2), _unit(0, unit="busybox-qemu-1.16.1.service", hop="test1")]
    _reap(cell, capsys)
    doubles.guest_units = [_unit(0, unit="busybox-qemu-1.16.1.service", hop="test1")]
    doubles.guest_hops_unread = [("test4", "ssh timed out after 25s")]
    status, out = _reap(cell, capsys)
    assert status == 0
    assert "bed-reap: guest units not read on test4: ssh timed out after 25s" in out
    record = bed_lease.read_record(cell)
    assert record is not None
    assert record.guest_restarts == {_KEY: 2, "test1/busybox-qemu-1.16.1.service": 0}


def test_a_hop_first_read_late_in_a_run_has_its_standing_restarts_named_as_before_the_run(
    cell, doubles, lab, capsys
):
    """A hop that was silent at the run's first look left no counts: its guests' old
    restarts are not this run's."""
    doubles.guest_hops_unread = [("test4", "ssh timed out after 25s")]
    _reap(cell, capsys)
    doubles.guest_hops_unread = []
    doubles.guest_units = [_unit(253)]
    _, out = _reap(cell, capsys)
    assert "253 times before this run" in out
    assert "DURING THIS RUN" not in out
    doubles.guest_units = [_unit(254)]
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_GUEST_RESTARTED
    assert "once DURING THIS RUN" in out


def test_a_unit_that_never_came_up_is_named_without_an_up_since():
    unit = {**_unit(2), "since": ""}
    (line,) = bed_reap.guest_restart_lines([unit], None)
    assert line.endswith("was restarted by systemd 2 times before this run")


def test_a_guest_unit_read_that_raises_is_a_line_and_the_reap_stays_clean(
    cell, doubles, lab, monkeypatch, capsys
):
    def boom(lab_file, labs=None):
        raise OSError("sshpass: not found")

    monkeypatch.setattr(bed_reap, "guest_unit_restarts", boom)
    status, out = _reap(cell, capsys)
    assert status == 0
    assert "bed-reap: guest units not read: sshpass: not found" in out


def test_guests_only_reports_for_the_run_that_holds_the_lease_and_reaps_nothing(
    tmp_path, doubles, lab, capsys
):
    """What a failing lane runs before its release: the report alone, always exit 0."""
    cell = bed_lease.Cell("tech1", LAB, [], [], tmp_path)
    assert bed_lease.acquire(cell, ME, "a lane") == 0
    bed_lease.record_guest_restarts(cell, {_KEY: 0})
    doubles.guest_units = [_unit(1, log=_CRASH)]
    capsys.readouterr()
    assert _main(tmp_path, "--pid", str(ME), "--guests-only") == 0
    out = capsys.readouterr().out
    assert "once DURING THIS RUN" in out
    assert "Current thread: 0x1 (shell_telnet)" in out
    assert "clean" not in out
    assert doubles.calls == [], "no remover, no console reset, no snapshot"
    record = bed_lease.read_record(cell)
    assert record is not None
    assert record.guest_restarts == {_KEY: 1}


def test_guests_only_says_nothing_when_the_run_does_not_hold_the_bed(
    tmp_path, doubles, lab, monkeypatch, capsys
):
    """A lane that failed before its acquire, or without a lease, has nothing to compare."""
    asked = []
    monkeypatch.setattr(
        bed_reap, "guest_unit_restarts", lambda lab_file, labs=None: asked.append(1)
    )
    assert _main(tmp_path, "--pid", str(ME), "--guests-only") == 0
    assert capsys.readouterr().out == ""
    assert asked == []
    assert not (tmp_path / "tech1.json").exists(), "it takes no lease"


def test_guests_only_does_not_load_the_lab(tmp_path, doubles, monkeypatch, capsys):
    """Like a release: a lab that does not load must not add a failure to a failing lane."""
    seen = {}
    real = bed_lease.load_cell

    def load_cell(lab_file, root, **kw):
        seen.update(kw)
        return real(lab_file, root, **kw)

    monkeypatch.setattr(bed_lease, "load_cell", load_cell)
    assert _main(tmp_path, "--pid", str(ME), "--guests-only") == 0
    assert seen == {"resources": False}


def test_guests_only_with_full_is_a_usage_error(tmp_path, doubles, lab, capsys):
    assert _main(tmp_path, "--pid", str(ME), "--guests-only", "--full") == bed_lease.EXIT_USAGE
    assert "--guests-only reports and reaps nothing" in capsys.readouterr().err


def test_a_unit_only_quick_that_fails_asks_no_hop(tmp_path, doubles, lab, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(
        bed_reap, "guest_unit_restarts", lambda lab_file, labs=None: asked.append(1)
    )
    status = _main(
        tmp_path,
        "--pid",
        str(ME),
        "--guests-only",
        "--unless-all-under",
        "tests/unit",
        "--",
        "tests/unit/x.py",
    )
    assert status == 0
    assert asked == []


def test_a_lease_record_written_before_the_guest_counts_reads_as_no_look_yet(cell):
    assert bed_lease.acquire(cell, ME, "a lane") == 0
    data = json.loads(cell.record_path.read_text())
    del data["guest_restarts"]
    cell.record_path.write_text(json.dumps(data))
    record = bed_lease.read_record(cell)
    assert record is not None
    assert record.guest_restarts is None


def _edge() -> Link:
    return Link(
        a=LinkEndpoint(host="test1", interface="eth1.100", ip="10.10.201.11"),
        b=LinkEndpoint(host="test3", interface="eth1.200", ip="10.10.202.13"),
        name="edge",
    )


def test_a_legacy_root_on_a_link_netdev_is_cleared(cell, doubles, lab, capsys):
    lab.links.append(_edge())
    dirty = _snap(qdiscs={"eth1.100": QdiscReads(LEGACY_ROOT)})
    doubles.snapshots["test1"] = [dirty, _snap()]
    status, out = _reap(cell, capsys)
    assert status == 0, out
    assert ("clear_qdisc", "test1", "eth1.100") in doubles.calls
    assert "bed-reap: removed test1: otto qdisc on eth1.100 (whole)" in out


def test_a_legacy_root_off_every_link_netdev_is_kept_and_keeps_the_bed_dirty(
    cell, doubles, lab, capsys
):
    lab.links.append(_edge())
    legacy = _snap(qdiscs={"eth2": QdiscReads(LEGACY_ROOT)})
    doubles.snapshots["test1"] = [legacy, legacy]
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "clear_qdisc" not in _names(doubles)
    assert f"eth2: foreign qdisc (not otto's, kept): {LEGACY_ROOT!r}" in out


def test_a_marked_root_is_cleared_wherever_it_is(cell, doubles, lab, capsys):
    dirty = _snap(qdiscs={"eth2": QdiscReads(MARKED_ROOT)})
    doubles.snapshots["test3"] = [dirty, _snap()]
    status, out = _reap(cell, capsys)
    assert status == 0, out
    assert ("clear_qdisc", "test3", "eth2") in doubles.calls


def test_link_netdevs_are_the_endpoint_netdevs_lab_data_places_on_a_host(lab):
    lab.links.append(_edge())
    lab.links.append(Link(a=_edge().a, b=_edge().b, name="dataplane", impair="test3"))
    assert bed_reap.link_netdevs(lab, "test1") == frozenset({"eth1.100"})
    assert bed_reap.link_netdevs(lab, "test3") == frozenset({"eth1.200"})
    assert bed_reap.link_netdevs(lab, "hopped") == frozenset()


def _inventory(monkeypatch, failures):
    from otto.result import CommandResult
    from otto.utils import Status

    calls = []

    async def execute(host, cmd, **kwargs):
        code = 0
        if cmd == bed_hygiene._NETDEV_PROBE and host.id == "test1":
            calls.append(cmd)
            rc = 2 if len(calls) in failures else 0
            proc = await asyncio.create_subprocess_exec(
                "sh", "-c", f"tc() {{ return {rc}; }}; {cmd}"
            )
            code = await proc.wait()
        return CommandResult(
            command=cmd,
            status=Status.Failed if code else Status.Success,
            retcode=code,
            output=LINK_LO if cmd == LINK_SHOW_COMMAND else "",
        )

    monkeypatch.setattr(bed_hygiene, "exec_own", execute)
    return calls


def test_netdev_listing_failure_reaches_snapshot(monkeypatch):
    calls = _inventory(monkeypatch, {1})
    host = FakeHost("test1")
    asyncio.run(bed_hygiene.snapshot_host(host, link_state=False))
    assert not calls
    with pytest.raises(bed_hygiene.ProbeFailedError, match="tc qdisc show"):
        asyncio.run(bed_hygiene.snapshot_host(host))


@pytest.mark.parametrize("failures", [{1}, {2}, {1, 2}])
def test_a_failed_inventory_prevents_a_clean_reap(cell, doubles, monkeypatch, capsys, failures):
    hub, _ = _hub_with_two_interfaces()
    monkeypatch.setattr(bed_lease, "load_labs", lambda *args: hub)
    monkeypatch.setattr(bed_reap, "repair_links", _real_repair_links)
    calls = _inventory(monkeypatch, failures)
    doubles.snapshots["test2"] = [_snap(impair_timers=frozenset({"200 edge eth1.100"})), _snap()]

    async def snapshot(host, *, link_state):
        if host.id == "test1":
            return await bed_hygiene.snapshot_host(host, link_state=link_state)
        return await doubles.snapshot_host(host, link_state=link_state)

    monkeypatch.setattr(bed_reap._hygiene(), "snapshot_host", snapshot)
    status, out = _reap(cell, capsys)
    assert status == 1, out
    assert "tc qdisc show" in out
    assert "bed-reap: clean" not in out
    assert "ambiguous interface" in out
    assert ("does not sweep" in out) == (1 in failures)
    assert len(calls) == (1 if 1 in failures else 2)


@pytest.mark.parametrize("shared_id", [False, True])
def test_a_siblings_failed_clear_survives_the_sweep(capsys, shared_id):
    from tests.unit.link.test_resolve import FULL

    hub, bare = _hub_with_two_interfaces()
    first = bare if shared_id else dataclasses.replace(bare, name="bare", id="")
    second = FULL if shared_id else dataclasses.replace(FULL, name="wired", id="")
    hub.links[:] = [first, second]
    host = hub.hosts["test1"]
    host.qdisc_texts = [MARKED_ROOT]
    host.fail_on = "tc qdisc del"
    (failure,) = asyncio.run(bed_reap.repair_links(hub, swept={"test1", "test2"}))
    assert failure.startswith(f"{second.id}: "), failure
    assert "impairment still present" in failure
    assert "tc qdisc del dev eth1.100 root" in host.sudo_commands
    assert f"sweep: {first.id}:" in capsys.readouterr().out


# --- the view: the labs a run's bed has ---------------------------------------------


@pytest.fixture
def whole_lab(monkeypatch):
    """A lab carrying every host of the lab file; what each load asked for is in ``.loaded``."""
    from scripts.lab_health import _host_id, _load_hosts

    hosts = {_host_id(h): FakeHost(_host_id(h), hop=h.get("hop")) for h in _load_hosts(LAB)}
    fake = FakeLab(hosts)
    fake.loaded = []
    monkeypatch.setattr(
        bed_lease, "load_labs", lambda lab_file, names: fake.loaded.append(list(names)) or fake
    )
    monkeypatch.setattr(bed_lease, "cell_resources", lambda lab_file, names: [])
    return fake


def _view_cell(tmp_path, *labs):
    return bed_lease.Cell("tech1", LAB, list(labs), [], tmp_path / "lease", list(labs))


@pytest.fixture
def hopped(monkeypatch, doubles):
    """The hopped guests ``wait_for_hopped_ssh`` was asked about."""
    waited: list[str] = []

    def wait(host, hops):
        waited.append(host["element"] if "element" in host else host["name"])
        return {"ok": True, "status": "up", "info": ""}

    monkeypatch.setattr(bed_reap, "wait_for_hopped_ssh", wait)
    return waited


def test_the_unix_view_reaps_test1_test2_test3_and_nothing_else(
    tmp_path, doubles, whole_lab, hopped, capsys
):
    doubles.builds = [_half_built(tmp_path)]
    status, out = _reap(_view_cell(tmp_path, "unix"), capsys)
    assert status == 0, out
    assert set(doubles.link_state) == {"test1", "test2", "test3"}
    assert hopped == [], "no hopped guest is waited for"
    assert whole_lab.loaded == [["unix"]]
    assert doubles.views == {
        "reset_logged_in_consoles": ["unix"],
        "guest_unit_restarts": ["unix"],
    }
    assert "build_extension" not in _names(doubles), "the product is the embedded lab's"


def test_the_embedded_view_rebuilds_the_product_and_reads_its_own_units(
    tmp_path, doubles, whole_lab, hopped, capsys
):
    doubles.builds = [_half_built(tmp_path)]
    status, out = _reap(_view_cell(tmp_path, "embedded"), capsys)
    assert status == 0, out
    assert set(doubles.link_state) == {"test4"}
    assert "build_extension" in _names(doubles)
    assert doubles.views["guest_unit_restarts"] == ["embedded"]


def test_the_chaos_view_waits_for_its_guest_and_rebuilds_no_product(
    tmp_path, doubles, whole_lab, hopped, capsys
):
    doubles.builds = [_half_built(tmp_path)]
    status, out = _reap(_view_cell(tmp_path, "chaos"), capsys)
    assert status == 0, out
    assert set(doubles.link_state) == {"test4", "ubu2404-qemu"}
    assert len(hopped) == 1
    assert "build_extension" not in _names(doubles)
    assert doubles.views["guest_unit_restarts"] == ["chaos"]


def test_no_view_reaps_every_host_and_calls_what_it_always_called(
    tmp_path, doubles, whole_lab, hopped, capsys
):
    """The differential: none of the lab_health calls is narrowed, the product is checked."""
    doubles.builds = [_half_built(tmp_path)]
    cell = bed_lease.Cell("tech1", LAB, ["unix", "embedded"], [], tmp_path / "lease")
    status, out = _reap(cell, capsys)
    assert status == 0, out
    assert doubles.views == {"reset_logged_in_consoles": None, "guest_unit_restarts": None}
    assert set(doubles.link_state) == {"test1", "test2", "test3", "test4", "ubu2404-qemu"}
    assert "build_extension" in _names(doubles)
    assert whole_lab.loaded == [["unix", "embedded"]]


def test_unix_bed_hosts_follow_the_view_and_no_view_is_the_whole_file(whole_lab):
    assert [h.id for h in bed_reap.unix_bed_hosts(whole_lab, LAB, ["unix"])] == [
        "test1",
        "test2",
        "test3",
    ]
    assert [h.id for h in bed_reap.unix_bed_hosts(whole_lab, LAB, ["chaos"])] == [
        "test4",
        "ubu2404-qemu",
    ]
    assert [h.id for h in bed_reap.unix_bed_hosts(whole_lab, LAB)] == [
        "test1",
        "test2",
        "test3",
        "test4",
        "ubu2404-qemu",
        "ubumod1-qemu",
        "ubumod2-qemu",
    ]
    assert bed_reap.unix_bed_hosts(whole_lab, LAB) == bed_reap.unix_bed_hosts(whole_lab, LAB, None)


def test_the_module_guests_are_reaped_by_the_whole_bed_and_the_view_that_names_them():
    from scripts.lab_health import _host_id, _load_hosts

    guests = ["ubumod1-qemu", "ubumod2-qemu"]
    every = {
        _host_id(h): FakeHost(_host_id(h), hop=h.get("hop"))
        for view in (None, ["modules"])
        for h in _load_hosts(LAB, view)
    }
    whole_lab = FakeLab(every)
    assert [h.id for h in bed_reap.unix_bed_hosts(whole_lab, LAB, ["modules"])] == [
        "test1",
        "test2",
        *guests,
    ]
    assert set(guests) <= {h.id for h in bed_reap.unix_bed_hosts(whole_lab, LAB)}
    for view in (["unix"], ["chaos"]):
        assert not set(guests) & {h.id for h in bed_reap.unix_bed_hosts(whole_lab, LAB, view)}


def test_the_full_reap_hands_the_view_to_the_console_step(tmp_path, monkeypatch):
    seen = []

    class _Proc:
        async def wait(self):
            return 0

    envs = []

    async def spawn(*argv, cwd, env):
        seen.append(argv[2:])
        envs.append(env)
        return _Proc()

    # conflicting values in the environment: the step must take the reap's, not these
    monkeypatch.setenv("BED_LABS", "embedded")
    monkeypatch.setenv("LAB_FILE", "/elsewhere/lab.jsonnet")
    monkeypatch.setenv(bed_lease.ROOT_ENV, "/elsewhere/lease")
    monkeypatch.setattr(bed_reap.asyncio, "create_subprocess_exec", spawn)

    def health(restart_qemu, labs):
        return asyncio.run(
            bed_reap.run_lab_health(restart_qemu=restart_qemu, labs=labs, lab_file=LAB, root=ROOT)
        )

    assert health(False, ["unix"]) == 0
    assert health(True, ["unix", "chaos"]) == 0
    assert health(False, None) == 0
    assert seen == [
        ("console-logout", "BED_LABS=unix", f"LAB_FILE={LAB.absolute()}"),
        ("qemu-restart", "LOGOUT_CONSOLES=1", "BED_LABS=unix,chaos", f"LAB_FILE={LAB.absolute()}"),
        ("console-logout", "BED_LABS=", f"LAB_FILE={LAB.absolute()}"),
    ], "the whole bed is said too, as an empty view"
    assert [e[bed_lease.ROOT_ENV] for e in envs] == [str(ROOT.absolute())] * 3


def test_a_full_reap_of_a_view_runs_the_console_step_for_that_view_only(
    tmp_path, doubles, whole_lab, hopped, capsys
):
    _reap(_view_cell(tmp_path, "unix"), capsys, full=True)
    assert doubles.views["run_lab_health"] == ["unix"]
    cell = bed_lease.Cell("tech1", LAB, ["unix"], [], tmp_path / "other")
    _reap(cell, capsys, full=True)
    assert doubles.views["run_lab_health"] is None, "no view: the whole bed, said explicitly"
    assert doubles.views["run_lab_health_cell"] == (LAB, tmp_path / "other")


def test_main_takes_the_view_and_refuses_a_bad_one(tmp_path, doubles, whole_lab, hopped, capsys):
    assert _main(tmp_path, "--labs", "nope", "--pid", str(ME)) == bed_lease.EXIT_USAGE
    assert "'nope'" in capsys.readouterr().err
    assert doubles.calls == []
    assert _main(tmp_path, "--labs", "", "--pid", str(ME)) == bed_lease.EXIT_USAGE
    assert doubles.calls == []
    assert _main(tmp_path, "--labs", "unix", "--pid", str(ME)) == 0
    record = bed_lease.read_record(bed_lease.load_cell(LAB, tmp_path, resources=False))
    assert record is not None
    assert record.labs == ["unix"]
    assert set(doubles.link_state) == {"test1", "test2", "test3"}


def test_a_reap_asking_for_a_wider_view_than_the_run_holds_is_refused(
    tmp_path, doubles, whole_lab, hopped, capsys
):
    assert _main(tmp_path, "--labs", "unix", "--pid", str(ME)) == 0
    doubles.calls.clear()
    doubles.link_state.clear()
    capsys.readouterr()
    assert _main(tmp_path, "--labs", "unix,chaos", "--pid", str(ME)) == bed_lease.EXIT_USAGE
    err = capsys.readouterr().err
    assert "chaos" in err
    assert "unix" in err
    assert doubles.calls == []
    assert doubles.link_state == {}, "no host was snapshotted"
    assert _main(tmp_path, "--pid", str(ME)) == bed_lease.EXIT_USAGE, "no view is every lab"
    assert doubles.link_state == {}


def test_guests_only_reads_the_held_view_from_the_record_and_refuses_labs(
    tmp_path, doubles, whole_lab, capsys
):
    cell = bed_lease.Cell(
        "tech1", LAB, ["unix", "embedded"], [], tmp_path, ["unix", "embedded"]
    )  # the root _main reads
    assert bed_lease.acquire(cell, ME, "a lane") == 0
    bed_lease.record_guest_restarts(cell, {_KEY: 0})
    assert _main(tmp_path, "--pid", str(ME), "--guests-only") == 0
    assert doubles.views["guest_unit_restarts"] == ["unix", "embedded"]
    refused = _main(tmp_path, "--labs", "unix", "--pid", str(ME), "--guests-only")
    assert refused == bed_lease.EXIT_USAGE
    assert "reads the view from the lease record" in capsys.readouterr().err


def test_guests_only_with_no_view_on_the_record_reads_the_whole_bed(
    tmp_path, doubles, whole_lab, capsys
):
    """A record from before views holds the whole bed: the unit look is not narrowed."""
    cell = bed_lease.Cell("tech1", LAB, ["unix"], [], tmp_path)
    assert bed_lease.acquire(cell, ME, "a lane") == 0
    bed_lease.record_guest_restarts(cell, {_KEY: 0})
    assert _main(tmp_path, "--pid", str(ME), "--guests-only") == 0
    assert doubles.views["guest_unit_restarts"] is None


def test_a_narrower_nested_look_leaves_the_outer_runs_other_counts_on_the_record(
    tmp_path, doubles, whole_lab, capsys
):
    """The embedded look reads test4's zephyr units; the chaos unit's count is the outer run's."""
    outer = _view_cell(tmp_path, "embedded", "chaos")
    assert bed_lease.acquire(outer, ME, "a lane") == 0
    chaos_key = "test4/chaos-qemu-1.service"
    bed_lease.record_guest_restarts(outer, {_KEY: 0, chaos_key: 4})
    nested = _view_cell(tmp_path, "embedded")
    doubles.guest_units = [_unit(0)]
    assert bed_reap._note_guest_restarts(nested, [], ["embedded"]) is False
    record = bed_lease.read_record(nested)
    assert record is not None
    assert record.guest_restarts == {_KEY: 0, chaos_key: 4}


def test_a_clean_narrower_reap_does_not_clear_a_wider_reaps_failure(
    tmp_path, doubles, whole_lab, hopped, capsys
):
    """The dirty host may be one the narrower reap never looked at: the lease stays kept."""
    whole = bed_lease.Cell("tech1", LAB, ["unix", "embedded"], [], tmp_path / "lease")
    stuck = _snap(nc_listeners=frozenset({"300 nc -l 9000"}))
    doubles.snapshots["test4"] = [stuck, stuck]
    assert _reap(whole, capsys)[0] == bed_reap.EXIT_DIRTY
    record = bed_lease.read_record(whole)
    assert record is not None
    assert record.reap_failed
    doubles.snapshots["test4"] = [_snap(), _snap()]
    assert _reap(_view_cell(tmp_path, "unix"), capsys)[0] == 0
    record = bed_lease.read_record(whole)
    assert record is not None
    assert record.reap_failed, "unix never looked at test4"
    assert bed_lease.release(whole, ME, force=False) == 0
    assert bed_lease.read_record(whole) is not None, "the release keeps the lease"
    assert "last reap failed" in capsys.readouterr().out
    assert _reap(whole, capsys)[0] == 0
    record = bed_lease.read_record(whole)
    assert record is not None
    assert not record.reap_failed, "a reap that covers the held view clears it"


def test_a_narrower_reaps_failure_is_always_noted(tmp_path, doubles, whole_lab, hopped, capsys):
    whole = bed_lease.Cell("tech1", LAB, ["unix", "embedded"], [], tmp_path / "lease")
    assert _reap(whole, capsys)[0] == 0
    stuck = _snap(nc_listeners=frozenset({"300 nc -l 9000"}))
    doubles.snapshots["test1"] = [stuck, stuck]
    assert _reap(_view_cell(tmp_path, "unix"), capsys)[0] == bed_reap.EXIT_DIRTY
    record = bed_lease.read_record(whole)
    assert record is not None
    assert record.reap_failed


@pytest.mark.parametrize(
    ("mine", "held", "covers"),
    [
        (None, None, True),
        (None, ["unix"], True),
        (["unix"], None, False),
        (["unix"], ["unix"], True),
        (["unix", "chaos"], ["unix"], True),
        (["unix"], ["unix", "chaos"], False),
    ],
)
def test_a_view_holds_another_when_it_holds_every_lab_of_it(mine, held, covers):
    assert bed_lease.view_holds(mine, held) is covers


def test_the_console_step_is_given_the_paths_as_the_reap_was_given_them(tmp_path, monkeypatch):
    """Absolute but never resolved: a symlink in the path would name another cell's lease."""
    real = tmp_path / "real-name"
    real.mkdir()
    link = tmp_path / "tech1"
    link.symlink_to(real, target_is_directory=True)
    lab_file = link / "lab.jsonnet"
    seen = []

    class _Proc:
        async def wait(self):
            return 0

    async def spawn(*argv, cwd, env):
        seen.append((argv, env))
        return _Proc()

    monkeypatch.setattr(bed_reap.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.chdir(tmp_path)
    asyncio.run(
        bed_reap.run_lab_health(
            restart_qemu=False, labs=None, lab_file=Path("tech1/lab.jsonnet"), root=Path("lease")
        )
    )
    [(argv, env)] = seen
    assert f"LAB_FILE={lab_file}" in argv, "the cell stays named `tech1`, not `real-name`"
    assert env[bed_lease.ROOT_ENV] == str(tmp_path / "lease")


def test_the_default_view_reads_a_module_guest_unit_and_so_does_the_modules_view(cell):
    unit = "test1/bed-guest-ubumod1.service"
    assert bed_reap._view_reads(cell, None)(unit) is True
    assert bed_reap._view_reads(cell, ["modules"])(unit) is True
    assert bed_reap._view_reads(cell, ["unix"])(unit) is False


# --- the module guests: on demand where nothing enables their unit ------------------------------

G1 = "test1/" + module_guest_rows()[0].unit
G2 = "test2/" + module_guest_rows()[1].unit
UBUMOD1 = "ubumod1-qemu"


@pytest.fixture
def guest_lab(monkeypatch, lab):
    """The default lab with the bed's other two hops and the two module guests behind them."""
    lab.hosts.update(
        {
            "test2": FakeHost("test2"),
            "test4": FakeHost("test4"),
            UBUMOD1: FakeHost(UBUMOD1, hop="test1"),
            "ubumod2-qemu": FakeHost("ubumod2-qemu", hop="test2"),
        }
    )
    return lab


def _noted(cell, **notes: str) -> None:
    """Take the lease and note the module guests' starts (``g1=`` and ``g2=``)."""
    assert bed_lease.acquire(cell, ME, "test") == 0
    named = {key: notes[name] for name, key in (("g1", G1), ("g2", G2)) if name in notes}
    assert bed_lease.record_module_guests(cell, named, bed_lease.read_record(cell))


def _notes(cell) -> "dict[str, str] | None":
    record = bed_lease.read_record(cell)
    assert record is not None
    return record.module_guests or None


def _snapshotted(doubles) -> "set[str]":
    return set(doubles.link_state)


def test_a_guest_on_demand_that_is_stopped_and_not_noted_is_nothing_to_reap(
    cell, doubles, guest_lab, capsys
):
    doubles.module.provision("test1")
    doubles.module.provision("test2")
    status, out = _reap(cell, capsys)
    assert status == 0
    assert out.strip().splitlines()[-1] == "bed-reap: clean"
    assert "module guest" not in out
    assert {UBUMOD1, "ubumod2-qemu"}.isdisjoint(_snapshotted(doubles)), "no host of it is reaped"
    assert doubles.module.stops == []


def test_a_guest_in_its_noted_start_is_stopped_and_the_run_stays_clean(
    cell, doubles, guest_lab, capsys
):
    doubles.module.provision("test1", running="s1")
    _noted(cell, g1="s1")
    status, out = _reap(cell, capsys)
    assert status == 0, out
    assert "bed-reap: removed module guest ubumod1 on test1: stopped" in out
    assert out.strip().splitlines()[-1] == "bed-reap: clean"
    assert doubles.module.stops == ["test1"]
    assert _notes(cell) is None, "the notes are gone after a settled reap"
    assert UBUMOD1 not in _snapshotted(doubles), "it was stopped: nothing of it is reaped"


def test_a_noted_guest_that_is_not_running_fails_the_lane_and_is_named(
    cell, doubles, guest_lab, capsys
):
    doubles.module.provision("test1")
    _noted(cell, g1="s1")
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_GUEST_RESTARTED
    assert "bed-reap: module guest ubumod1 on test1 ended DURING THIS RUN" in out
    assert "bed-reap: clean" in out, "the bed itself is clean"
    assert "a module guest ended DURING THIS RUN: the lane fails" in out
    assert "a guest unit was restarted" not in out
    record = bed_lease.read_record(cell)
    assert record is not None
    assert not record.reap_failed, "a release frees the clean bed"
    assert _notes(cell) is None


def test_a_noted_guest_in_another_start_is_stopped_and_fails_the_lane(
    cell, doubles, guest_lab, capsys
):
    doubles.module.provision("test1", running="other")
    _noted(cell, g1="s1")
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_GUEST_RESTARTED
    assert "removed module guest ubumod1 on test1: stopped" in out
    assert "module guest ubumod1 on test1 ended DURING THIS RUN" in out
    assert doubles.module.stops == ["test1"]


def test_a_guest_running_that_the_run_never_noted_is_stopped_and_the_run_is_green(
    cell, doubles, guest_lab, capsys
):
    doubles.module.provision("test1", running="by-hand")
    status, out = _reap(cell, capsys)
    assert status == 0
    assert "removed module guest ubumod1 on test1: stopped" in out
    assert "ended DURING" not in out


def test_an_enabled_guest_that_runs_is_left_running_and_swept_like_any_host(
    cell, doubles, guest_lab, capsys
):
    doubles.module.provision("test1", enabled=True, running="s1")
    _noted(cell, g1="s1")
    status, out = _reap(cell, capsys)
    assert status == 0, out
    assert doubles.module.stops == []
    assert "stopped" not in out
    assert UBUMOD1 in _snapshotted(doubles)
    assert _notes(cell) is None


def test_an_enabled_guest_that_is_dead_is_reported_unreachable_by_the_reap(
    cell, doubles, guest_lab, monkeypatch, capsys
):
    doubles.module.provision("test1", enabled=True)
    monkeypatch.setattr(
        bed_reap,
        "wait_for_hopped_ssh",
        lambda host, hops: {"status": "DOWN" if host["element"] == "ubumod1" else "up"},
    )
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "bed-reap: unreachable ubumod1-qemu: DOWN" in out
    assert doubles.module.stops == []


def test_a_guest_that_was_never_provisioned_is_nothing_to_reap(cell, doubles, guest_lab, capsys):
    status, out = _reap(cell, capsys)
    assert status == 0
    assert "module guest" not in out
    assert {UBUMOD1, "ubumod2-qemu"}.isdisjoint(_snapshotted(doubles))


def test_a_noted_guest_whose_unit_is_gone_fails_the_lane_and_is_named(
    cell, doubles, guest_lab, capsys
):
    _noted(cell, g1="s1")
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_GUEST_RESTARTED
    assert "module guest ubumod1 on test1 ended DURING THIS RUN" in out


def test_a_guest_that_ended_fails_the_lane_though_no_unit_was_restarted(
    cell, doubles, guest_lab, capsys
):
    """The restart look answers no rise; its answer is added to the verdict, never replaces it."""
    doubles.guest_units = [_unit(0)]
    _reap(cell, capsys)
    doubles.module.provision("test2")
    _noted(cell, g2="s2")
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_GUEST_RESTARTED
    assert "ubumod2 on test2 ended DURING THIS RUN" in out
    assert "was restarted by systemd" not in out


def test_a_guest_that_ended_and_a_unit_that_restarted_are_both_named(
    cell, doubles, guest_lab, capsys
):
    doubles.guest_units = [_unit(0)]
    _reap(cell, capsys)
    doubles.guest_units = [_unit(1)]
    doubles.module.provision("test2")
    _noted(cell, g2="s2")
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_GUEST_RESTARTED
    assert "ubumod2 on test2 ended DURING THIS RUN" in out
    assert "was restarted by systemd once DURING THIS RUN" in out


def test_a_narrow_nested_reap_keeps_the_notes_outside_its_view(cell, doubles, guest_lab, capsys):
    doubles.module.provision("test1", running="s1")
    _noted(cell, g1="s1")
    narrow = dataclasses.replace(cell, view=["unix"])
    status, out = _reap(narrow, capsys)
    assert status == 0, out
    assert _notes(cell) == {G1: "s1"}
    assert doubles.module.stops == []
    assert "module guest" not in out


def test_a_stop_that_reads_back_deactivating_fails_the_reap_and_its_note_is_gone(
    cell, doubles, guest_lab, capsys
):
    doubles.module.provision("test1", running="s1")
    doubles.module.after_stop["test1"] = "deactivating"
    _noted(cell, g1="s1")
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert f"{module_guest_rows()[0].unit} in test1 is deactivating after its stop" in out
    assert _notes(cell) is None
    record = bed_lease.read_record(cell)
    assert record is not None
    assert record.reap_failed


def test_a_loss_is_named_though_the_stop_of_the_other_guest_fails(cell, doubles, guest_lab, capsys):
    doubles.module.provision("test1")
    doubles.module.provision("test2", running="s2")
    doubles.module.after_stop["test2"] = "deactivating"
    _noted(cell, g1="s1", g2="s2")
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "bed-reap: module guest ubumod1 on test1 ended DURING THIS RUN" in out
    assert "failed module guest ubumod2 on test2 was not stopped" in out
    assert _notes(cell) is None


def test_a_loss_is_named_though_its_own_stop_fails(cell, doubles, guest_lab, capsys):
    doubles.module.provision("test1", running="another")
    doubles.module.stop_answer["test1"] = Answer(1, "", "sudo: a password is required")
    _noted(cell, g1="s1")
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "module guest ubumod1 on test1 ended DURING THIS RUN" in out
    assert "sudo: a password is required" in out
    assert _notes(cell) is None


def test_a_loss_is_named_on_a_bed_that_is_dirty_otherwise(cell, doubles, guest_lab, capsys):
    doubles.module.provision("test1")
    doubles.unreachable.add("test3")
    _noted(cell, g1="s1")
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "module guest ubumod1 on test1 ended DURING THIS RUN" in out


def test_a_second_reap_does_not_call_a_guest_the_first_one_stopped_lost(
    cell, doubles, guest_lab, capsys
):
    doubles.module.provision("test1", running="s1")
    doubles.module.after_stop["test1"] = "deactivating"
    _noted(cell, g1="s1")
    first, _ = _reap(cell, capsys)
    assert first == bed_reap.EXIT_DIRTY
    doubles.module.after_stop.clear()
    status, out = _reap(cell, capsys)
    assert status == 0, out
    assert "ended DURING" not in out
    assert "removed module guest ubumod1 on test1: stopped" in out


def test_a_reap_cut_after_the_first_guests_stop_and_run_again_finds_no_false_loss(
    cell, doubles, guest_lab, monkeypatch, capsys
):
    doubles.module.provision("test1", running="s1")
    doubles.module.provision("test2", running="s2")
    _noted(cell, g1="s1", g2="s2")
    way = doubles.module.way

    def cut(hop):
        if hop == "test2":
            raise KeyboardInterrupt
        return way(hop)

    monkeypatch.setattr(module_guests, "reach", lambda cell: cut)
    with pytest.raises(KeyboardInterrupt):
        bed_reap.reap(cell, ME)
    capsys.readouterr()
    assert doubles.module.stops == ["test1"]
    monkeypatch.setattr(module_guests, "reach", lambda cell: way)
    status, out = _reap(cell, capsys)
    assert status == 0, out
    assert "ended DURING" not in out
    assert doubles.module.stops == ["test1", "test2"]


def test_the_loss_line_is_printed_before_any_sweep_starts(
    cell, doubles, guest_lab, monkeypatch, capsys
):
    doubles.module.provision("test1")
    _noted(cell, g1="s1")
    said: list[str] = []
    real = bed_reap._reap_unix

    async def sweep(lab, hosts, out):
        said.append(capsys.readouterr().out)
        return await real(lab, hosts, out)

    monkeypatch.setattr(bed_reap, "_reap_unix", sweep)
    _reap(cell, capsys)
    assert "module guest ubumod1 on test1 ended DURING THIS RUN" in said[0]


def test_the_sweeps_get_the_lab_without_the_guests_that_are_down(
    cell, doubles, guest_lab, monkeypatch, capsys
):
    doubles.module.provision("test1")
    doubles.module.provision("test2", enabled=True, running="s2")
    seen: list[set[str]] = []
    real = bed_reap._reap_unix

    async def sweep(lab, hosts, out):
        seen.append(set(lab.hosts))
        return await real(lab, hosts, out)

    monkeypatch.setattr(bed_reap, "_reap_unix", sweep)
    _reap(cell, capsys)
    [hosts] = seen
    assert UBUMOD1 not in hosts
    assert "ubumod2-qemu" in hosts
    assert UBUMOD1 in guest_lab.hosts, "the lab object itself is not narrowed"


def test_a_hop_that_does_not_answer_fails_the_reap_when_a_start_is_noted_of_its_guest(
    cell, doubles, guest_lab, capsys
):
    doubles.module.provision("test1", running="s1")
    doubles.module.unanswered.add("test1")
    _noted(cell, g1="s1")
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "failed module guest ubumod1 on test1 not read" in out
    assert _notes(cell) == {G1: "s1"}, "the note stays for a look that can read it"


def test_a_unit_that_cannot_be_read_fails_the_reap_though_no_start_is_noted(
    cell, doubles, guest_lab, capsys
):
    """A failed lane releases its lease without stopping the guests: an unread unit may run."""
    doubles.module.unanswered.add("test2")
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "failed module guest ubumod2 on test2 not read" in out
    assert module_guest_rows()[1].unit in out, "it says which unit could not be read"


def test_a_guest_whose_kernel_panicked_after_the_last_test_is_a_loss_with_its_line(
    cell, doubles, guest_lab, capsys
):
    doubles.module.provision("test1", running="s1")
    doubles.module.panic["test1"] = "Kernel panic - not syncing: VFS"
    _noted(cell, g1="s1")
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_GUEST_RESTARTED
    assert (
        "bed-reap: module guest ubumod1 on test1 ended DURING THIS RUN: "
        "its console says: Kernel panic - not syncing: VFS"
    ) in out
    assert doubles.module.stops == ["test1"]


def test_a_lease_that_changed_hands_between_the_hold_and_the_settling_is_left_alone(
    cell, doubles, guest_lab, monkeypatch, capsys
):
    doubles.module.provision("test1", running="s1")
    _noted(cell, g1="s1")
    real = bed_reap._hold

    def hold_then_lose_it(cell, pid):
        refusal, held = real(cell, pid)
        record = bed_lease.read_record(cell)
        bed_lease.write_record(
            cell,
            dataclasses.replace(
                record, pid_started=record.pid_started + 1, module_guests={G1: "theirs"}
            ),
        )
        return refusal, held

    monkeypatch.setattr(bed_reap, "_hold", hold_then_lose_it)
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "the lease is no longer this run's" in out
    assert doubles.module.stops == []
    live = bed_lease.read_record(cell)
    assert live.module_guests == {G1: "theirs"}
    assert not live.reap_failed, "the other run's record is not marked by this reap"


def test_a_reap_that_learns_the_lease_is_anothers_goes_no_further(
    cell, doubles, guest_lab, monkeypatch, capsys
):
    doubles.module.provision("test1", running="s1")
    doubles.guest_units = [_unit(3, log=_CRASH)]
    _noted(cell, g1="s1")
    real = bed_reap._hold

    def hold_then_lose_it(cell, pid):
        refusal, held = real(cell, pid)
        record = bed_lease.read_record(cell)
        bed_lease.write_record(
            cell,
            dataclasses.replace(
                record,
                pid_started=record.pid_started + 1,
                module_guests={G1: "theirs"},
                guest_restarts={_KEY: 7},
            ),
        )
        return refusal, held

    monkeypatch.setattr(bed_reap, "_hold", hold_then_lose_it)
    status, out = _reap(cell, capsys)
    assert status == bed_reap.EXIT_DIRTY
    assert "the lease is no longer this run's" in out
    assert doubles.calls == [], "no later step of the reap ran"
    assert doubles.link_state == {}, "no host was looked at"
    assert bed_lease.read_record(cell).guest_restarts == {_KEY: 7}, "their counts are theirs"


def test_guests_only_names_the_guest_that_ended_and_changes_nothing(
    tmp_path, doubles, guest_lab, monkeypatch, capsys
):
    cell = bed_lease.Cell("tech1", LAB, ["unix"], [], tmp_path)
    monkeypatch.setattr(bed_lease, "load_cell", lambda lab_file, root, **kw: cell)
    doubles.module.provision("test1", running="other")
    _noted(cell, g1="s1")
    assert _main(tmp_path, "--pid", str(ME), "--guests-only") == 0
    out = capsys.readouterr().out
    assert "bed-reap: module guest ubumod1 on test1 ended DURING THIS RUN" in out
    assert doubles.module.stops == []
    assert doubles.module.props["test1"]["ActiveState"] == "active"
    assert _notes(cell) == {G1: "s1"}
    assert doubles.calls == [], "no host was reaped"


def test_guests_only_is_one_line_and_exit_0_when_the_settling_itself_fails(
    tmp_path, doubles, guest_lab, monkeypatch, capsys
):
    from otto.labs.errors import LabRepositoryError

    cell = bed_lease.Cell("tech1", LAB, ["unix"], [], tmp_path)
    monkeypatch.setattr(bed_lease, "load_cell", lambda lab_file, root, **kw: cell)
    _noted(cell, g1="s1")

    def broken(cell):
        raise LabRepositoryError("the lab file does not load")

    monkeypatch.setattr(module_guests, "reach", broken)
    assert _main(tmp_path, "--pid", str(ME), "--guests-only") == 0
    assert "the lab file does not load" in capsys.readouterr().out
