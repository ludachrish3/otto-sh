"""Contract tests for the BedHygiene diff — canned probe outputs, no bed.

The oracle's one hard rule: PRE-EXISTING DIRT IS SNAPSHOTTED OUT. A leftover
is a line present after that was absent before; something dirty going in must
never be blamed on the scenario (2026-07-21 misattribution class), and must
never mask a NEW leftover of the same kind either.
"""

import re
from dataclasses import dataclass, field

import pytest

from otto.link.netem import NetEmImpairer
from otto.link.params import Guard, ImpairmentParams
from otto.link.placement import LINK_SHOW_COMMAND, parse_ip_link
from otto.link.receive import IFB_ADDRESS, HookKind, ReceiveSide
from otto.logger.mode import LogMode
from otto.result import CommandResult
from otto.utils import Status
from tests._fixtures.bed_hygiene import (
    _DOCKER_IMAGES_PROBE,
    _DOCKER_NET_PROBE,
    _DOCKER_PS_PROBE,
    _NC_LISTENER_PROBE,
    _NETDEV_PROBE,
    CONTAINER_TIMER_NETDEV,
    HygieneSnapshot,
    ProbeFailedError,
    QdiscReads,
    ReceiveSides,
    diff_snapshots,
    echo_pids,
    format_hygiene_report,
    format_residual_report,
    impair_timers_listed,
    listener_pids,
    netcat_listeners,
    netdevs_listed,
    probe_lines,
    qdisc_kind,
    residual_dirt,
    snapshot_host,
    tunnel_ids,
)
from tests._fixtures.ip_link import LINK_LO, link_line
from tests._fixtures.own_exec_fakes import StockOwnHost, patch_public_exec
from tests.unit.link.test_manage_impair import FILTER_SCOPED_ONE, QDISC_SCOPED_ONE

CLEAN_ROOT = "qdisc noqueue 0: root refcnt 2"
NETEM_ROOT = "qdisc netem 6f74: root refcnt 2 limit 1000 delay 50ms"
LEGACY_ROOT = "qdisc netem 8001: root refcnt 2 limit 1000 delay 50ms"
FOREIGN_ROOT = "qdisc tbf 8002: root refcnt 2 rate 1Mbit burst 10Kb lat 50ms"


def _snap(**over):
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


def test_identical_snapshots_diff_empty():
    assert diff_snapshots(_snap(), _snap()) == []


def test_new_listener_named_old_listener_ignored():
    before = _snap(nc_listeners=frozenset({"111 nc -l -w 30 9000"}))
    after = _snap(nc_listeners=frozenset({"111 nc -l -w 30 9000", "222 nc -l -w 30 9001"}))
    leftovers = diff_snapshots(before, after)
    assert len(leftovers) == 1
    assert "222" in leftovers[0]
    assert "111" not in leftovers[0]


def test_qdisc_change_reported_with_device_and_both_states():
    before = _snap()
    after = _snap(qdiscs={"eth2": QdiscReads("qdisc prio 1: root refcnt 2 bands 11")})
    leftovers = diff_snapshots(before, after)
    assert len(leftovers) == 1
    assert "eth2" in leftovers[0]
    assert "prio" in leftovers[0]


def test_a_filter_change_under_the_same_root_is_a_qdisc_change():
    """The scoped reads are the pair: a selector added under an unchanged root shows."""
    before = _snap(qdiscs={"eth2": QdiscReads(QDISC_SCOPED_ONE, "")})
    after = _snap(qdiscs={"eth2": QdiscReads(QDISC_SCOPED_ONE, FILTER_SCOPED_ONE)})
    leftovers = diff_snapshots(before, after)
    assert len(leftovers) == 1
    assert leftovers[0].startswith("eth2: qdisc changed")


def test_a_netdev_that_came_or_went_is_a_change_only_with_a_tree_on_it():
    """A veth or VLAN a scenario adds is the link layer's; a qdisc on it is ours to notice."""
    clean = QdiscReads(CLEAN_ROOT)
    assert diff_snapshots(_snap(), _snap(qdiscs={"eth2": clean, "veth9": clean})) == []
    assert diff_snapshots(_snap(qdiscs={"eth2": clean, "veth9": clean}), _snap()) == []
    assert diff_snapshots(_snap(), _snap(qdiscs={"eth2": clean, "veth9": QdiscReads("")})) == []
    added = diff_snapshots(_snap(), _snap(qdiscs={"eth2": clean, "veth9": QdiscReads(NETEM_ROOT)}))
    assert added == [f"veth9: qdisc changed: before=None after={QdiscReads(NETEM_ROOT)!r}"]
    for tree in (FOREIGN_ROOT, NETEM_ROOT):
        gone = diff_snapshots(_snap(qdiscs={"eth2": clean, "veth9": QdiscReads(tree)}), _snap())
        assert gone == [f"veth9: qdisc changed: before={QdiscReads(tree)!r} after=None"]
    scoped = QdiscReads(QDISC_SCOPED_ONE, FILTER_SCOPED_ONE)
    gone = diff_snapshots(_snap(qdiscs={"eth2": clean, "veth9": scoped}), _snap())
    assert gone == [f"veth9: qdisc changed: before={scoped!r} after=None"]


def test_a_new_e2e_image_is_reported_an_old_one_ignored():
    before = _snap(docker_images=frozenset({"sha256:old"}))
    after = _snap(docker_images=frozenset({"sha256:old", "sha256:new"}))
    assert diff_snapshots(before, after) == ["new docker image: sha256:new"]


def test_history_digest_change_reported():
    leftovers = diff_snapshots(_snap(), _snap(history_digest="def  -"))
    assert len(leftovers) == 1
    assert "history" in leftovers[0]


def test_history_digest_empty_both_sides_no_crash_and_clean():
    # "" only happens when the probe itself returned nothing (timed-out or
    # failed exec) — with nothing on either side there is nothing to compare,
    # so this must not raise and must not be reported as a leftover.
    assert diff_snapshots(_snap(history_digest=""), _snap(history_digest="")) == []


def test_history_digest_empty_after_side_reported_as_probe_failure_not_change():
    # after-probe returned nothing (e.g. host unreachable post-scenario): this
    # is a probe/read failure, not evidence the history changed — must not
    # crash on the old `.split()[0]` and must not say "digest changed".
    leftovers = diff_snapshots(_snap(history_digest="abc  -"), _snap(history_digest=""))
    assert len(leftovers) == 1
    assert "probe" in leftovers[0]
    assert "suppression leak" not in leftovers[0]


def test_history_digest_empty_before_side_reported_as_probe_failure_not_change():
    # Symmetric case: before-probe returned nothing, after has a real digest.
    leftovers = diff_snapshots(_snap(history_digest=""), _snap(history_digest="def  -"))
    assert len(leftovers) == 1
    assert "probe" in leftovers[0]
    assert "suppression leak" not in leftovers[0]


def test_report_names_host_and_lists_leftovers():
    report = format_hygiene_report("test2", ["eth2: qdisc changed", "new nc listener"])
    assert "test2" in report
    assert "eth2: qdisc changed" in report
    assert "new nc listener" in report


def test_diff_reports_new_docker_containers_only():
    before = _snap(docker_containers=frozenset({"old x"}))
    after = _snap(docker_containers=frozenset({"old x", "abc123 otto-project1-e2e-x-api-1"}))
    leftovers = diff_snapshots(before, after)
    joined = "\n".join(str(item) for item in leftovers)
    assert "abc123 otto-project1-e2e-x-api-1" in joined
    assert "old x" not in joined


def test_diff_reports_new_docker_networks_only():
    before = _snap(docker_networks=frozenset({"bridge"}))
    after = _snap(docker_networks=frozenset({"bridge", "otto-project1-e2e-x_default"}))
    leftovers = diff_snapshots(before, after)
    joined = "\n".join(str(item) for item in leftovers)
    assert "otto-project1-e2e-x_default" in joined
    assert "bridge" not in joined


# ---------------------------------------------------------------------------
# Snapshot-level tests: verify snapshot_host correctly runs probes and
# populates fields. Uses canned-output stub host.
# ---------------------------------------------------------------------------


@dataclass
class _ScriptedHost:
    """Stub host returning canned output keyed by exact command string."""

    canned_outputs: dict[str, str] = field(default_factory=dict)

    async def exec(self, cmd: str, timeout: float | None = None, **_: object) -> CommandResult:
        output = {LINK_SHOW_COMMAND: LINK_LO, **self.canned_outputs}.get(cmd, "")
        return CommandResult(status=Status.Success, output=output, command=cmd)


@pytest.mark.asyncio
async def test_snapshot_host_captures_docker_containers_and_networks():
    host = _ScriptedHost(
        canned_outputs={
            _DOCKER_PS_PROBE: "abc123 otto-project1-e2e-x-api-1\ndef456 otto-project1-e2e-x-db-1",
            _DOCKER_NET_PROBE: "bridge\notto-project1-e2e-x_default",
        }
    )
    snap = await snapshot_host(host)
    assert snap.docker_containers == frozenset(
        {"abc123 otto-project1-e2e-x-api-1", "def456 otto-project1-e2e-x-db-1"}
    )
    assert snap.docker_networks == frozenset({"bridge", "otto-project1-e2e-x_default"})


@pytest.mark.parametrize(
    ("value", "lines"),
    [("", []), ("a", ["a"]), ("a\nb", ["a", "b"]), ("a\n", ["a", ""])],
)
def test_probe_lines_surfaces_a_stray_empty_line(value, lines):
    """A trailing newline in an exact value is a stray line, so it shows as ``""``."""
    assert probe_lines(value) == lines


@pytest.mark.asyncio
async def test_snapshot_host_keeps_a_stray_empty_line_visible():
    """A value ending in a newline has a stray empty line, and the snapshot must show it."""
    host = _ScriptedHost(canned_outputs={_DOCKER_NET_PROBE: "bridge\n"})
    snap = await snapshot_host(host)
    assert snap.docker_networks == frozenset({"bridge", ""})


@pytest.mark.asyncio
async def test_snapshot_host_reads_every_listed_netdev_as_a_qdisc_and_filter_pair():
    """A bare `tc qdisc show` names the netdevs; each is then read with the impairer's pair."""
    qdisc_cmd, filter_cmd = NetEmImpairer().scoped_read_commands(netdev="eth1.100")
    host = _ScriptedHost(
        canned_outputs={
            _NETDEV_PROBE: (
                "qdisc noqueue 0: dev lo root refcnt 2\n"
                f"{QDISC_SCOPED_ONE.splitlines()[0]} dev eth1.100\n"
                "qdisc netem 40: dev eth1.100 parent 1:4 limit 1000 delay 200ms\n"
            ),
            qdisc_cmd: QDISC_SCOPED_ONE,
            filter_cmd: FILTER_SCOPED_ONE,
            _DOCKER_IMAGES_PROBE: "sha256:a\n",
        }
    )
    snap = await snapshot_host(host)
    assert sorted(snap.qdiscs) == ["eth1.100", "lo"]
    assert snap.qdiscs["eth1.100"] == QdiscReads(QDISC_SCOPED_ONE, FILTER_SCOPED_ONE)
    assert snap.qdiscs["lo"] == QdiscReads("", "")
    assert snap.docker_images == frozenset({"sha256:a", ""})


@pytest.mark.asyncio
async def test_a_probe_asks_for_no_terminal_where_the_host_offers_one(monkeypatch):
    """Pins: a probe reaches an otto host through its private entry (no terminal), never the
    public ``exec`` (a terminal where offered), and keeps the probe's own keywords."""
    patch_public_exec(monkeypatch)
    host = StockOwnHost()
    await snapshot_host(host)
    await netcat_listeners(host, "own1")
    assert host.public_calls == []
    assert len(host.own_calls) > 5
    assert host.own_calls[0][1] == {"timeout": 30, "log": LogMode.QUIET}
    assert host.own_calls[-1][1] == {}, "netcat_listeners passes no keyword of its own"


@dataclass
class _TerminalOnlyHost:
    """A telnet-like stand-in whose own ``exec`` refuses ``terminal=...`` by name."""

    id: str = "tel1"
    calls: list = field(default_factory=list)

    async def exec(self, cmd: str, **kw: object) -> CommandResult:
        assert "terminal" not in kw, f"a terminal-only host refuses terminal=..., got {kw}"
        self.calls.append((cmd, kw))
        output = LINK_LO if cmd == LINK_SHOW_COMMAND else ""
        return CommandResult(status=Status.Success, output=output, command=cmd, retcode=0)


@pytest.mark.asyncio
async def test_a_probe_on_a_terminal_only_host_leaves_the_terminal_unset():
    """Pins: a host whose exec is not otto's own gets the call with no `terminal` keyword."""
    host = _TerminalOnlyHost()
    snap = await snapshot_host(host)
    await netcat_listeners(host, "tel1")
    assert snap.nc_listeners == frozenset()
    assert len(host.calls) > 5


@pytest.mark.asyncio
async def test_netdevs_from_a_coloured_listing_are_never_typed(monkeypatch):
    """Pins #1398 end to end: a listing coloured on a terminal must not reach the next command."""
    patch_public_exec(monkeypatch)
    host = StockOwnHost(
        plain={_NETDEV_PROBE: "qdisc noqueue 0: dev lo root refcnt 2"},
        coloured={_NETDEV_PROBE: "qdisc noqueue 0: dev \x1b[1;36mlo\x1b[0m root refcnt 2"},
    )
    snap = await snapshot_host(host)
    assert sorted(snap.qdiscs) == ["lo"]
    assert not [c for c in host.commands if "\x1b" in c], host.commands


LINKS = (
    LINK_LO
    + link_line(2, "eth1")
    + link_line(5, "ottoifb2", address=IFB_ADDRESS)
    + link_line(6, "ottotry2", address=IFB_ADDRESS)
    + link_line(7, "ottoifb77", address=IFB_ADDRESS)
)
LEFT = ReceiveSide(hook=HookKind.NONE, device="ottoifb2", info=parse_ip_link(LINKS)["ottoifb2"])
FOREIGN_HOOK = ReceiveSide(hook=HookKind.FOREIGN, device="ottoifb3")
EMPTY_HOOK = ReceiveSide(hook=HookKind.EMPTY, device="ottoifb4")


@pytest.mark.asyncio
async def test_snapshot_host_reads_each_receiving_side_and_ottos_devices_apart():
    """An ifb device of otto's goes with its redirect, so it is no qdisc of its own."""
    listing = "".join(
        f"qdisc noqueue 0: dev {dev} root refcnt 2\n" for dev in ("lo", "eth1", "ottoifb2")
    )
    snap = await snapshot_host(
        _ScriptedHost(canned_outputs={LINK_SHOW_COMMAND: LINKS, _NETDEV_PROBE: listing})
    )
    assert sorted(snap.qdiscs) == ["eth1", "lo"]
    assert snap.receive == ReceiveSides(
        sides={"eth1": LEFT},
        unused=frozenset({"ottotry2", "ottoifb77"}),
        devices=frozenset({"ottoifb2", "ottotry2", "ottoifb77"}),
    )


def test_a_new_receiving_side_is_a_leftover_and_an_old_one_is_not():
    left = ReceiveSides(sides={"eth1": LEFT}, unused=frozenset({"ottoifb77"}))
    joined = "\n".join(diff_snapshots(_snap(), _snap(receive=left)))
    assert "eth1: receiving side changed" in joined
    assert "ottoifb77" in joined
    assert diff_snapshots(_snap(receive=left), _snap(receive=left)) == []


def test_every_receiving_side_is_residual_and_a_foreign_hook_is_said_to_stay():
    dirt = residual_dirt(
        _snap(
            receive=ReceiveSides(
                sides={"eth1": LEFT, "eth2": FOREIGN_HOOK, "eth3": EMPTY_HOOK},
                unused=frozenset({"ottoifb77"}),
            )
        )
    )
    assert dirt == [
        "eth1: otto ifb device ottoifb2",
        "eth2: foreign ingress hook (not otto's, kept)",
        "eth3: empty ingress hook (nobody's, kept)",
        "unused otto ifb device: ottoifb77",
    ]


def test_tunnel_ids_and_listener_pids_read_the_snapshots_own_lines():
    """The reap reads the snapshot through these, the inverse of the lines snapshot_host writes."""
    snap = _snap(
        tunnel_procs=frozenset({"100 t-1", "101 t-1", "102 t-2", "garbage"}),
        nc_listeners=frozenset({"300 nc -l 9000", "7 nc -lk 1", "x nc", ""}),
    )
    assert tunnel_ids(snap) == ["t-1", "t-2"]
    assert listener_pids(snap) == [7, 300]
    assert tunnel_ids(_snap()) == []
    assert listener_pids(_snap()) == []


def test_netdevs_listed_in_first_seen_order_once_each():
    text = (
        "qdisc noqueue 0: dev lo root refcnt 2\n"
        "qdisc prio 1: dev eth2 root refcnt 2 bands 11\n"
        "qdisc netem 40: dev eth2 parent 1:4 limit 1000\n"
        "qdisc fq_codel 0: dev eth1 root refcnt 2\n"
        "not a qdisc line dev\n"
    )
    assert netdevs_listed(text) == ["lo", "eth2", "eth1"]
    assert netdevs_listed("") == []


# ---------------------------------------------------------------------------
# residual_dirt: the ABSOLUTE predicate the bed reap judges by (not new-only)
# ---------------------------------------------------------------------------


def test_a_clean_snapshot_has_no_residual_dirt():
    assert residual_dirt(_snap()) == []
    assert (
        residual_dirt(_snap(docker_containers=frozenset({"abc otto-project1-live-x_api_1"}))) == []
    )


def test_every_suite_owned_namespace_is_residual_whatever_came_before():
    dirt = residual_dirt(
        _snap(
            tunnel_procs=frozenset({"100 t-1"}),
            impair_timers=frozenset({"200 edge eth1.100"}),
            nc_listeners=frozenset({"300 nc -l 9000"}),
            staging=frozenset({"/tmp/otto-x"}),
            docker_images=frozenset({"sha256:a"}),
            docker_containers=frozenset({"abc unix-project1-e2e-1a2b-api-1", "def keep-me"}),
            docker_networks=frozenset({"unix-project1-noexist-x_default", "bridge"}),
        )
    )
    assert dirt == [
        "otto-tunnel daemon: 100 t-1",
        "otto-impair timer: 200 edge eth1.100",
        "nc listener: 300 nc -l 9000",
        "staging entry: /tmp/otto-x",
        "docker image: sha256:a",
        "docker container: abc unix-project1-e2e-1a2b-api-1",
        "docker network: unix-project1-noexist-x_default",
    ]


@pytest.mark.parametrize(
    ("reads", "expected"),
    [
        (QdiscReads(CLEAN_ROOT), []),
        (QdiscReads(""), []),
        (QdiscReads(NETEM_ROOT), [f"eth2: otto qdisc (whole): {NETEM_ROOT!r}"]),
        (
            QdiscReads(QDISC_SCOPED_ONE, FILTER_SCOPED_ONE),
            [f"eth2: otto qdisc (scoped): {QDISC_SCOPED_ONE.strip()!r}"],
        ),
        (QdiscReads(FOREIGN_ROOT), [f"eth2: foreign qdisc (not otto's, kept): {FOREIGN_ROOT!r}"]),
    ],
)
def test_residual_qdiscs_are_classified_by_the_impairers_own_parser(reads, expected):
    assert residual_dirt(_snap(qdiscs={"eth2": reads})) == expected


@pytest.mark.parametrize(
    ("reads", "on_link", "kind"),
    [
        (QdiscReads(NETEM_ROOT), False, "whole"),
        (QdiscReads(NETEM_ROOT), True, "whole"),
        (QdiscReads(LEGACY_ROOT), True, "whole"),
        (QdiscReads(LEGACY_ROOT), False, "foreign"),
        (QdiscReads(QDISC_SCOPED_ONE, FILTER_SCOPED_ONE), False, "scoped"),
        (QdiscReads(FOREIGN_ROOT), True, "foreign"),
        (None, False, "clean"),
    ],
    ids=[
        "marked-elsewhere",
        "marked-on-link",
        "legacy-on-link",
        "legacy-elsewhere",
        "scoped",
        "foreign",
        "absent",
    ],
)
def test_a_marked_root_is_otto_anywhere_an_unmarked_one_only_on_a_link_netdev(reads, on_link, kind):
    assert qdisc_kind(reads, on_link=on_link) == kind


def _guarded(shape: str, *, leaf: bool) -> QdiscReads:
    """A guarded tree as the kernel model reads it back, with or without its whole leaf."""
    from tests.unit.link._tc_render import apply_tc, filter_show_text

    imp = NetEmImpairer()
    commands = [
        imp.guarded_root_command(netdev="eth2", shape=shape),
        *imp.guard_filter_commands(netdev="eth2", guard=Guard(source_ports=frozenset({22}))),
    ]
    if leaf:
        commands.append(
            imp.guarded_leaf_command(netdev="eth2", params=ImpairmentParams(loss_pct=100.0))
        )
    qdisc: str = ""
    filters: list[str] = []
    for command in commands:
        qdisc = apply_tc(qdisc, filters, command)
    return QdiscReads(qdisc, filter_show_text(filters))


@pytest.mark.parametrize("on_link", [True, False], ids=["on-link", "elsewhere"])
@pytest.mark.parametrize(
    ("shape", "leaf"),
    [("whole", True), ("whole", False), ("scoped", False)],
    ids=["guarded-whole", "residual-guarded-whole", "residual-guarded-scoped"],
)
def test_a_guarded_tree_is_otto_anywhere(shape, leaf, on_link):
    """A guarded tree is otto's exact layout, so the reap removes it wherever it is found.

    A guarded root whose impairment is gone still holds otto's root and
    guards: the bed is not clean while it is there.
    """
    reads = _guarded(shape, leaf=leaf)
    assert qdisc_kind(reads, on_link=on_link) == shape
    assert residual_dirt(_snap(qdiscs={"eth2": reads})) == [
        f"eth2: otto qdisc ({shape}): {reads.qdisc.strip()!r}"
    ]


def test_residual_dirt_keeps_a_legacy_root_off_a_link_netdev_as_not_otto():
    snap = _snap(qdiscs={"eth1.100": QdiscReads(LEGACY_ROOT), "eth2": QdiscReads(LEGACY_ROOT)})
    assert residual_dirt(snap, link_netdevs=frozenset({"eth1.100"})) == [
        f"eth1.100: otto qdisc (whole): {LEGACY_ROOT!r}",
        f"eth2: foreign qdisc (not otto's, kept): {LEGACY_ROOT!r}",
    ]


def test_the_residual_report_names_the_host_and_counts():
    report = format_residual_report("test1", ["nc listener: 300 nc", "staging entry: /tmp/otto-x"])
    assert report == (
        "bed-reap: test1 still carries 2 leftover(s):\n  nc listener: 300 nc\n"
        "  staging entry: /tmp/otto-x"
    )


@pytest.mark.asyncio
async def test_snapshot_host_on_dockerless_host_yields_empty_sets():
    # Docker-less host: both probes return empty
    host = _ScriptedHost(canned_outputs={_DOCKER_PS_PROBE: "", _DOCKER_NET_PROBE: ""})
    snap = await snapshot_host(host)
    assert snap.docker_containers == frozenset()
    assert snap.docker_networks == frozenset()


# ---------------------------------------------------------------------------
# Tier-3 bracket laziness: the bed lease must not be instantiated for tests
# that opt out via @pytest.mark.no_hygiene_bracket. On a GitHub runner
# (loopback docker venue) there is no bed route at all, so an eager
# `chaos_bed` parameter would fail every opted-out test at fixture setup.
# ---------------------------------------------------------------------------


class _StubNode:
    def __init__(self, marker: object) -> None:
        self._marker = marker

    def get_closest_marker(self, name: str) -> object:
        assert name == "no_hygiene_bracket"
        return self._marker


class _StubRequest:
    def __init__(self, marker: object) -> None:
        self.node = _StubNode(marker)
        self.fixture_requests: list[str] = []

    def getfixturevalue(self, name: str):
        self.fixture_requests.append(name)
        raise _LeaseTouchedError(name)


class _LeaseTouchedError(Exception):
    pass


def test_opted_out_bracket_never_touches_the_bed_lease():
    import pytest

    from tests.e2e.chaos.conftest import _hygiene_bracket_impl

    request = _StubRequest(marker=object())  # marker present -> opt out
    gen = _hygiene_bracket_impl(request)
    next(gen)  # runs to the bare yield without requesting any fixture
    assert request.fixture_requests == []
    with pytest.raises(StopIteration):
        next(gen)


def test_bracketed_test_requests_the_lease_lazily():
    import pytest

    from tests.e2e.chaos.conftest import _hygiene_bracket_impl

    request = _StubRequest(marker=None)  # no marker -> bracket engages
    gen = _hygiene_bracket_impl(request)
    with pytest.raises(_LeaseTouchedError):
        next(gen)  # first thing the engaged branch does is request chaos_bed
    assert request.fixture_requests == ["chaos_bed"]


# ── nc listener probe: every spelling otto has ever spawned ──────────────────
#
# Regression guard for a blind spot the probe carried from the day it was
# written: it matched `nc -l` only, so every `nc -Nl` listener — the whole GET
# direction of the nc transfer backend at the time — was invisible to the
# authority whose job is finding leaked listeners. Found 2026-08-10 when a
# wider sweep turned three leaked pairs on a lab host into six.
#
# THE ARGV TABLE BELOW IS IN THREE GROUPS, and the split is load-bearing
# rather than tidy. otto's listener spelling CHANGED on 2026-08-25 (every
# listener is `nc -l -p PORT` now, in both directions, and no `-N` is emitted
# anywhere), so the table has to carry both what otto spawns today and what it
# used to spawn: an orphan outlives the code that made it, and a listener a
# July build leaked onto the bed is exactly the leftover this probe exists to
# find. The third group is spellings otto never emits at all — a human's, or
# another tool's — which the probe must still catch on a shared lab host.
# Matching the flag CLUSTER rather than a list of spellings is what makes all
# three groups fall out of one pattern; `test_the_probe_is_falsifiable_on_the_
# current_spelling` is the check that the newest group is not passing by
# accident of the widest row.


def _probe_regex() -> re.Pattern[str]:
    """The pattern `_NC_LISTENER_PROBE` hands to `pgrep -af`, as Python regex.

    Extracted from the real constant rather than restated, so a probe edit that
    reopens the hole fails here instead of quietly passing a copy of itself.

    Pulled out by splitting on the quotes rather than by matching the literal
    command text: the checkout-wide scan (`test_no_unbracketed_pkill_patterns`)
    rejects any source line carrying a `pgrep -f` pattern that is not built by
    an inline `argv_pattern(...)` call, and it cannot tell a line that BUILDS a
    probe from one that PARSES it. Writing the command text here to reach the
    pattern would trip a guard that is right to be blunt.
    """
    _, sep, rest = _NC_LISTENER_PROBE.partition('grep -qE "')
    assert sep, f"probe no longer applies an exact pattern with grep -E: {_NC_LISTENER_PROBE!r}"
    pattern, sep, _ = rest.partition('"')
    assert sep, f"probe no longer has a quoted pattern: {_NC_LISTENER_PROBE!r}"
    return re.compile(pattern)


# What otto spawns TODAY. Both directions emit the same universal listener
# (`src/otto/host/transfer/nc.py`: `-l -p PORT` is the one form every measured
# netcat accepts), so unlike every earlier era there is no second otto
# spelling to miss.
_CURRENT_SPELLINGS = [
    "nc -l -p 9000",  # PUT's receiver, `< /dev/null > dst`
    "nc -l -p 9001",  # the tunnelled GET's sender, `< src` — same argv
    "bash -c nc -l -p 9002 < /etc/hostname",  # the wrapper shell
    # The hard-cap wrapper (`_capped_listener_command`), which since 2026-08-10 is
    # the NORMAL argv on every host that has a `timeout`. On GNU the wrapper
    # stays resident as the listener's parent and wears this argv; the `nc`
    # child wears the bare form above.
    "timeout --foreground 3600 nc -l -p 9000",  # GNU coreutils from 8.13
    "timeout 3600 nc -l -p 9000",  # an older one, and BusyBox from 1.31.0
    "timeout -t 3600 nc -l -p 9001",  # BusyBox up to 1.28.1
    # BusyBox >= 1.30 execs the program IN PLACE (measured: the pid ends up
    # with argv `nc …`, no wrapper) and forks a detached watchdog that setsids
    # and reparents to init wearing the full command. So on a BusyBox host the
    # listener itself matches the bare rows above, and this row is the
    # watchdog — a second hit per listener, which is the right way round for a
    # probe whose job is finding leftovers.
    "/usr/bin/busybox timeout 3600 nc -l -p 9001",
    # Every other netcat implementation the bed carries wears its own
    # executable name (`tests/_fixtures/netcat_names.py`).
    "ncat -l -p 9000",
    "nc.openbsd -l -p 9000",
    "nc.traditional -l -p 9000",
    "timeout 3600 ncat -l -p 9000",
    "/usr/bin/nc.traditional -l -p 9001",
]

# RETIRED on 2026-08-25 with the universal spelling, and STILL REQUIRED TO
# MATCH: a leaked listener outlives the otto build that spawned it. These are
# what the bed's own orphans wear — including the three leaked pairs the
# 2026-08-10 sweep found, which were all `-Nl`.
_RETIRED_SPELLINGS = [
    "nc -l -w 30 9000",  # PUT's receiver until 2026-08-25
    "nc -Nl -w 30 9001",  # the tunnelled GET's — the spelling that was invisible
    "bash -c nc -Nl -w 30 9002 < /etc/hostname",  # the wrapper shell
    "timeout 3600 nc -l -w 30 9000",  # GNU coreutils
    "timeout -t 3600 nc -Nl -w 30 9001",  # BusyBox up to 1.28.1
    "/usr/bin/busybox timeout 3600 nc -Nl -w 30 9001",  # the BusyBox >= 1.30 watchdog
]

# Never otto's, and never allowed to be invisible either: this probe reads a
# SHARED lab host, so a listener a person or another tool left behind is a
# leftover the bed's before/after diff has to see.
_FOREIGN_SPELLINGS = [
    "nc -l 9000",  # no -w and no -p at all
    "nc -lp 9000",  # GNU netcat spelling: `l` is not the last flag letter
    "nc -klv 9000",  # multiple flags around the `l`
]


@pytest.mark.parametrize(
    "argv",
    [
        *(pytest.param(a, id=f"current-{i}") for i, a in enumerate(_CURRENT_SPELLINGS)),
        *(pytest.param(a, id=f"retired-{i}") for i, a in enumerate(_RETIRED_SPELLINGS)),
        *(pytest.param(a, id=f"foreign-{i}") for i, a in enumerate(_FOREIGN_SPELLINGS)),
    ],
)
def test_probe_matches_every_listener_spelling(argv):
    assert _probe_regex().search(argv), f"probe would not find a leaked {argv!r}"


def test_the_probe_is_falsifiable_on_the_current_spelling():
    """The current group is not carried by the retired one, proved by mutation.

    Every row above passes against today's pattern, which is the state a table
    can reach by being written after the fact — so the rows that were ADDED
    when the spelling changed have to be shown to be load-bearing, not decor.
    A pattern that admits ` -w` or a bare port after the flag cluster matches
    every retired and foreign row and NO current one, because `-l -p 9000` puts
    an option where those expect a number.

    TWO ASSERTIONS PER CURRENT ROW, and the second is why this test reddens on
    a narrowing rather than only describing one. The mutation half is a
    statement about a regex this test wrote, which cannot fail when
    `_NC_LISTENER_PROBE` changes; the real-probe half reads the CONSTANT, so a
    future narrowing that reopens the hole for `-l -p` fails here as well as
    in `test_probe_matches_every_listener_spelling` above.
    """
    narrowed = re.compile(r"[n]c -[A-Za-z]*l[A-Za-z]*( -w| [0-9]|$)")
    for argv in _RETIRED_SPELLINGS + _FOREIGN_SPELLINGS:
        assert narrowed.search(argv), f"the mutation was meant to keep {argv!r}"
    for argv in _CURRENT_SPELLINGS:
        assert _probe_regex().search(argv), (
            f"the real probe does not match {argv!r}, so the isolation below is "
            f"about a spelling this probe would leak rather than find"
        )
        assert not narrowed.search(argv), (
            f"the mutation still matches {argv!r}, so it does not isolate the "
            f"current spelling and proves nothing about the rows that carry it"
        )


@pytest.mark.parametrize(
    "argv",
    [
        "nc 10.0.0.1 9000",  # a CLIENT, not a listener — must not match
        "ncat 10.0.0.1 9000",  # a client of another implementation
        "ncXopenbsd -l -p 9000",  # the dot in `nc.openbsd` is literal
        "concat -l -p 9000",  # `ncat` inside another word
        "sleep 30",
    ],
)
def test_probe_ignores_non_listeners(argv):
    assert not _probe_regex().search(argv), f"probe would misreport {argv!r} as a listener"


def test_probe_matches_an_ncat_listener_without_dash_p():
    """A leaked `ncat -l PORT` is a leftover too.

    Its own test rather than a `_FOREIGN_SPELLINGS` row: the mutation test
    needs every foreign row to match an `nc`-only narrowed pattern.
    """
    assert _probe_regex().search("ncat -l 9000")


def test_probe_and_orphan_finder_use_the_one_list_of_netcat_names():
    from scripts import find_test_orphans
    from tests._fixtures.netcat_names import NETCAT_EXEC_NAMES

    for name in NETCAT_EXEC_NAMES:
        assert _probe_regex().search(f"{name} -l -p 9000"), name
        assert name in find_test_orphans._DAEMON_COMMS, name


def test_the_orphan_finder_loads_its_names_without_touching_sys_path():
    """A worker that imports the script must not inherit the fixtures directory on its path."""
    import importlib
    import sys

    from scripts import find_test_orphans

    before = list(sys.path)
    importlib.reload(find_test_orphans)
    assert sys.path == before
    assert not any(p.endswith("_fixtures") for p in sys.path)


def test_probe_cannot_match_its_own_wrapper_shell():
    """The bracket trick must survive the widening.

    The remote wrapper's argv carries the probe text verbatim; if the pattern
    matched itself, every run would report a phantom listener. `argv_pattern`
    exists for this, and widening the flag cluster must not have bypassed it.
    """
    assert not _probe_regex().search(_NC_LISTENER_PROBE)


def test_the_staging_probe_lists_the_chaos_hold_file():
    from tests._fixtures import bed_hygiene

    assert "/run/chaos/shutdown_hold" in bed_hygiene._STAGING_PROBE


# -- otto-check echoes (#1131) ------------------------------------------------


# The issue's own ps line (#1131): the sentinel IS argv[0], socat's arguments follow.
_ECHO_TOKEN = "otto-check:v1:5e8f68:-:tcp:segment:test3"
_ECHO_LINE = (
    f"2101878 01:02:03 {_ECHO_TOKEN} -b 65535 "
    "TCP4-LISTEN:64910,bind=10.10.200.13,fork,reuseaddr PIPE"
)
# The sweep's own grep, always in its own ps listing, carrying the bare needle.
_SWEEP_GREP_LINE = "2101990 00:00:00 grep -a -e  otto-check: -e ^@ps-failed$"


@pytest.mark.asyncio
async def test_snapshot_host_lists_the_tunnel_check_echoes_and_not_the_sweeps_own_grep():
    from otto.tunnel.check_probes import SWEEP_COMMAND

    future = "4242 00:00:09 otto-check:v9:abcdef:-:udp:fwd-echo:test2 -b 65535 UDP4-LISTEN:1 PIPE"
    host = _ScriptedHost(
        canned_outputs={SWEEP_COMMAND: f"{_ECHO_LINE}\n{_SWEEP_GREP_LINE}\n{future}"}
    )
    snap = await snapshot_host(host)
    assert snap.check_echoes == frozenset(
        {f"2101878 {_ECHO_TOKEN}", "4242 otto-check:v9:abcdef:-:udp:fwd-echo:test2"}
    ), "any version counts, the scan's grep does not"
    assert echo_pids(snap) == [4242, 2101878]


def test_check_echo_procs_is_the_one_reading_of_a_sweep():
    """The reap's oracle and tests/e2e/test_tunnel_check_e2e.py's bracket both call it."""
    from tests._fixtures.bed_hygiene import check_echo_procs

    assert check_echo_procs(f"{_ECHO_LINE}\n{_SWEEP_GREP_LINE}", "test3") == [
        (2101878, _ECHO_TOKEN)
    ]
    with pytest.raises(ProbeFailedError, match=r"test3.*@ps-failed"):
        check_echo_procs("@ps-failed", "test3")


@pytest.mark.asyncio
async def test_a_sweep_that_cannot_list_processes_is_a_failed_probe_not_a_clean_host():
    from otto.tunnel.check_probes import PS_FAILED, SWEEP_COMMAND

    host = _ScriptedHost(canned_outputs={SWEEP_COMMAND: PS_FAILED})
    with pytest.raises(ProbeFailedError, match=r"otto-check.*@ps-failed"):
        await snapshot_host(host)


@pytest.mark.asyncio
async def test_a_timer_scan_that_cannot_list_processes_is_a_failed_probe_not_no_timers():
    from otto.host.daemon import PS_FAILED
    from otto.link.sentinel import IMPAIR_PS_COMMAND

    host = _ScriptedHost(canned_outputs={IMPAIR_PS_COMMAND: PS_FAILED})
    with pytest.raises(ProbeFailedError, match=r"otto-impair.*@ps-failed"):
        await snapshot_host(host)


def test_a_timer_of_a_disposable_container_is_no_leftover_of_its_host():
    """A host's ``ps`` lists the processes of its containers, and two tests can run at once."""
    from otto.link.sentinel import timer_sentinel

    lines = [
        f"{pid} 00:01 {timer_sentinel('e2e', netdev, None)} -c sleep 600"
        for pid, netdev in ((101, CONTAINER_TIMER_NETDEV), (102, "eth2"))
    ]
    found = impair_timers_listed("\n".join(lines), "test1")
    assert [(t.pid, t.netdev) for t in found] == [(102, "eth2")]


def test_an_echo_is_residual_dirt_and_a_new_one_is_a_leftover():
    line = f"2101878 {_ECHO_TOKEN}"
    assert residual_dirt(_snap(check_echoes=frozenset({line}))) == [f"tunnel-check echo: {line}"]
    assert diff_snapshots(_snap(), _snap(check_echoes=frozenset({line}))) == [
        f"new tunnel-check echo: {line}"
    ]


def test_the_probe_does_not_ask_pgrep_for_dash_a():
    """BusyBox 1.16.1 and 1.21.1 `pgrep` has no `-a` (#1320).

    Its applet answers `-af` with a usage text and exit 0, which compared equal
    before and after, so a leaked listener there was never reported. The probe
    reads the command line from /proc instead, and only `-f` is asked of pgrep.
    """
    pgrep_options = re.findall(r"pgrep (-\w+)", _NC_LISTENER_PROBE)
    assert pgrep_options == ["-f"], _NC_LISTENER_PROBE


def test_pgrep_is_given_only_a_coarse_prefilter_without_ere_syntax():
    """BusyBox 1.16.1 `pgrep` is BRE-only (#1320): `(`, `|` and `$` find nothing there.

    So pgrep gets a dash-letters-`l` prefilter that reads the same as a basic
    and an extended expression, and `grep -E` applies the exact pattern.
    """
    from tests._fixtures.bed_hygiene import _NC_PREFILTER

    given = re.findall(r'pgrep -\w+ "([^"]*)"', _NC_LISTENER_PROBE)
    assert given == [_NC_PREFILTER], given
    assert not set("(|$)+?{") & set(_NC_PREFILTER), _NC_PREFILTER


def test_the_prefilter_matches_every_spelling_the_exact_pattern_matches():
    """No false negative: a row the exact pattern finds must reach it past pgrep."""
    from tests._fixtures.bed_hygiene import _NC_PREFILTER

    prefilter = re.compile(_NC_PREFILTER)
    for argv in [*_CURRENT_SPELLINGS, *_RETIRED_SPELLINGS, *_FOREIGN_SPELLINGS, "ncat -l 9000"]:
        assert _probe_regex().search(argv), argv
        assert prefilter.search(argv), f"the prefilter would hide {argv!r} from the exact pattern"


def _plant_listener(port: int):
    """A live process whose argv carries ``nc -l -p <port>``, and that argv."""
    import subprocess
    import sys

    argv = [sys.executable, "-c", "import time; time.sleep(60)", "nc", "-l", "-p", str(port)]
    return subprocess.Popen(argv), argv


def test_the_real_probe_reports_a_planted_listener_as_one_pid_and_argv_line():
    from tests._fixtures.bed_hygiene import local_nc_listeners

    # Keyed by the plant's own pid, never by its port: other runs of this test
    # (the repeat lane, other sessions on the box) plant the same argv.
    proc, argv = _plant_listener(39417)

    def ours() -> list[str]:
        return [line for line in local_nc_listeners() if line.split(" ", 1)[0] == str(proc.pid)]

    try:
        assert ours() == [f"{proc.pid} {' '.join(argv)}"]
    finally:
        proc.kill()
        proc.wait()
    assert ours() == []


_BB_USAGE = "echo 'Usage: pgrep [-flnovx] [-s SID|-P PPID|PATTERN]'"


@pytest.mark.parametrize(
    ("stream", "status"),
    [
        pytest.param("echo 'pgrep: invalid option' >&2", 2, id="procps-bad-usage"),
        pytest.param(_BB_USAGE, 1, id="busybox-usage"),
        pytest.param(_BB_USAGE, 0, id="busybox-usage-ok"),
    ],
)
def test_a_pgrep_that_refuses_its_options_is_a_failed_probe_not_no_listeners(
    tmp_path, monkeypatch, stream, status
):
    from tests._fixtures.bed_hygiene import local_nc_listeners

    fake = tmp_path / "pgrep"
    fake.write_text(f"#!/bin/sh\n{stream}\nexit {status}\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    with pytest.raises(ProbeFailedError):
        local_nc_listeners()


@pytest.mark.parametrize("argv", ["ls -l", "ps -el"])
def test_a_flag_cluster_that_is_not_a_netcat_is_not_reported(argv):
    """The prefilter passes these; the exact pattern must drop them."""
    import subprocess
    import sys

    from tests._fixtures.bed_hygiene import _NC_PREFILTER, local_nc_listeners

    port = 39418
    code = "import time; time.sleep(60)"
    proc = subprocess.Popen([sys.executable, "-c", code, *argv.split(), "-p", str(port)])
    try:
        # Positive control: the planted process IS a prefilter candidate, so it
        # is the exact stage that drops it, not a probe that sees nothing.
        candidates = subprocess.run(
            ["pgrep", "-f", _NC_PREFILTER], capture_output=True, text=True, check=False
        ).stdout.split()
        assert str(proc.pid) in candidates
        assert not [line for line in local_nc_listeners() if f"-p {port}" in line]
    finally:
        proc.kill()
        proc.wait()


def _run_probe_with(tmp_path, shell: str, **tools: str):
    """Run the real probe under *shell* with *tools* (name -> script body) first on PATH."""
    import subprocess

    from tests._fixtures.bed_hygiene import _NC_LISTENER_PROBE

    for name, body in tools.items():
        fake = tmp_path / name
        fake.write_text(f"#!/bin/sh\n{body}\n")
        fake.chmod(0o755)
    return subprocess.run(
        [shell, "-c", _NC_LISTENER_PROBE],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
    )


_SHELLS = pytest.mark.parametrize("shell", ["dash", "bash"])


@_SHELLS
def test_a_candidate_pid_that_has_gone_is_skipped_silently(tmp_path, shell):
    """The failed `<` of a gone pid must not leak a shell error into the output."""
    gone = 2**22 + 1  # above every Linux pid_max, so never a live process
    done = _run_probe_with(tmp_path, shell, pgrep=f"echo {gone}")
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")


@_SHELLS
def test_a_grep_that_errors_is_a_failed_probe_not_no_match(tmp_path, shell):
    import os

    done = _run_probe_with(tmp_path, shell, pgrep=f"echo {os.getpid()}", grep="exit 2")
    assert done.returncode == 2, done


@_SHELLS
def test_a_command_line_that_cannot_be_read_on_a_live_pid_is_a_failed_probe(tmp_path, shell):
    import os

    done = _run_probe_with(tmp_path, shell, pgrep=f"echo {os.getpid()}", tr="exit 1")
    assert done.returncode == 2, done


def test_a_pgrep_that_matches_nothing_is_an_empty_answer(tmp_path, monkeypatch):
    from tests._fixtures.bed_hygiene import local_nc_listeners

    fake = tmp_path / "pgrep"
    fake.write_text("#!/bin/sh\nexit 1\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    assert local_nc_listeners() == []
