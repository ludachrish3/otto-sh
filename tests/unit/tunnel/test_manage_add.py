"""``add_tunnel``: ports, launch order, rollback, and post-add verify (spec §6-§7)."""

import asyncio
import re
from dataclasses import dataclass, field, replace
from itertools import count
from typing import Any

import pytest

from otto.host.errors import HostCommandError, HostUnreachableError
from otto.result import CommandResult
from otto.tunnel import manage
from otto.tunnel.discovery import DISCOVERY_PS_COMMAND
from otto.tunnel.manage import (
    AddedTunnel,
    ResolvedHop,
    _kill_tunnel_on,
    _require_tools,
    _verify_chain,
    add_tunnel,
    add_tunnels,
    probe_port_budget,
)
from otto.tunnel.model import Direction, ProcKey, Role, Tunnel, TunnelHop, TunnelSetup
from otto.tunnel.sentinel import ParsedSentinel, encode_sentinel, parse_sentinel
from otto.tunnel.socat import FREE_PORT_PROBE_COMMAND, SocatCarrier, socket_dump_command
from otto.utils import Status
from tests._fixtures.fleet import DoubleLab
from tests.conftest import active_context

_LAUNCH_PREFIX = "bash -c 'if command -v systemd-run"
_SENTINEL_RE = re.compile(r"otto-tunnel:v2:\S+")

_LO = 49152


class _PickRNG:
    """Stub for the ``random.Random`` seam :mod:`otto.tunnel.manage` draws carrier ports from.

    ``choice`` returns the lowest candidate by default, so a test can name
    the exact carrier ports an add launches. A test proving the pick is genuinely random pins a
    preferred value with ``pick=`` — honored only while it is still a
    candidate, so a caller that correctly excludes an already-chosen port
    (e.g. ``carrier_fwd`` when picking ``carrier_rev``) is still exercised
    rather than masked by a stub that ignores the candidate list.
    """

    def __init__(self, pick: int | None = None) -> None:
        self.pick = pick
        self.seen: list[list[int]] = []
        """Every call's candidates, in call order: ``carrier_fwd``'s, then ``carrier_rev``'s."""

    def choice(self, seq: list[int]) -> int:
        self.seen.append(list(seq))
        if self.pick is not None and self.pick in seq:
            return self.pick
        return min(seq)


@pytest.fixture(autouse=True)
def _lowest_first_carrier_rng(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test in this module gets lowest-first carrier ports unless it overrides this.

    ``add_tunnel`` draws its two carrier ports at random
    (:func:`~otto.tunnel.socat.pick_random_free_port`), so this whole file's
    exact ``_LO``/``_LO + 1``-style port expectations would otherwise be a
    coin flip. Pinning the seam here, not weakening any assertion, keeps
    them exact.
    """
    monkeypatch.setattr(manage, "_carrier_rng", _PickRNG())


@dataclass
class FakeHost:
    """Scripted host: tool-check / port-probe / launch / discovery-scan, in that
    dispatch order, keyed off the exact command text each phase sends.

    ``ps_texts`` is a small queue consumed by every ``DISCOVERY_PS_COMMAND``
    call (conflict-check scan, verify scan(s), rollback scan): while more than
    one entry remains, each call pops the next one; once a single entry is
    left, it repeats forever. That lets a test express "empty, then this
    forever" or "empty, then incomplete, then complete" with a plain list.
    """

    id: str
    ip: str = ""
    interfaces: dict = field(default_factory=dict)
    has_bash: bool = True
    tools_ok: bool = True
    tools_output: str | None = None
    """Verbatim tools-probe reply; overrides the ``tools_ok`` ok/no shorthand."""
    tools_timeout: bool = False
    """The tools-probe ``exec`` comes back ``timed_out=True`` instead of a reply."""
    probe_ports: str = ""
    socket_dump: str = ""
    """All-states dump served to the failure-path port diagnosis (#284)."""
    probe_ok: bool = True
    probe_timeout: bool = False
    launch_fail_at: int | None = None
    launch_hang_at: int | None = None
    """Launch-call index (this host's own launch counter) that comes back
    ``timed_out=True`` instead of ok — simulates an ack that never arrives
    even though the command may have reached the host (``exec`` itself
    enforces the timeout now; the fake mirrors its returned result)."""
    scan_fail: bool = False
    """Raise instead of answering the discovery scan (host unreachable)."""
    kill_fail: bool = False
    """Raise instead of acking a rollback ``kill`` command."""
    kill_exit_non_zero: bool = False
    """Answer the ``kill`` with a non-zero exit (one pid had already exited)."""
    ps_texts: list = field(default_factory=lambda: [""])
    commands: list = field(default_factory=list)
    calls: list | None = None
    _launch_calls: int = field(default=0, init=False, repr=False)

    async def exec(self, cmd: str, timeout: float | None = None, **_: object) -> CommandResult:
        self.commands.append(cmd)
        if self.calls is not None:
            self.calls.append((self.id, cmd))

        def _timed_out() -> CommandResult:
            return CommandResult(
                status=Status.Error,
                output=f"Command timed out after {timeout}s",
                command=cmd,
                retcode=-1,
                timed_out=True,
            )

        if "command -v socat" in cmd:
            if self.tools_timeout:
                result = _timed_out()
            elif self.tools_output is not None:
                result = CommandResult(status=Status.Success, output=self.tools_output, command=cmd)
            else:
                result = CommandResult(
                    status=Status.Success, output="ok" if self.tools_ok else "no", command=cmd
                )
        elif cmd == FREE_PORT_PROBE_COMMAND:
            if self.probe_timeout:
                result = _timed_out()
            elif not self.probe_ok:
                result = CommandResult(status=Status.Failed, output="boom", command=cmd, retcode=1)
            else:
                result = CommandResult(status=Status.Success, output=self.probe_ports, command=cmd)
        elif cmd in (socket_dump_command("tcp"), socket_dump_command("udp")):
            result = CommandResult(status=Status.Success, output=self.socket_dump, command=cmd)
        elif cmd == DISCOVERY_PS_COMMAND:
            if self.scan_fail:
                raise ConnectionError("host is unreachable")
            text = self.ps_texts.pop(0) if len(self.ps_texts) > 1 else self.ps_texts[0]
            result = CommandResult(status=Status.Success, output=text, command=cmd)
        elif cmd.startswith("kill "):
            if self.kill_fail:
                raise ConnectionError("kill failed")
            if self.kill_exit_non_zero:
                output = "kill: (101) - No such process"
                result = CommandResult(status=Status.Failed, output=output, command=cmd, retcode=1)
            else:
                result = CommandResult(status=Status.Success, output="", command=cmd)
        else:
            # Anything else is a launch command.
            idx = self._launch_calls
            self._launch_calls += 1
            if self.launch_hang_at == idx:
                result = _timed_out()
            elif self.launch_fail_at == idx:
                result = CommandResult(status=Status.Failed, output="boom", command=cmd, retcode=1)
            else:
                result = CommandResult(status=Status.Success, output="", command=cmd)
        return result


FakeLab = DoubleLab


def _lab(**hosts: Any) -> FakeLab:
    return FakeLab(hosts=dict(hosts))


def _ps_line(
    tunnel: Tunnel, direction: Direction, role: Role, hop_index: int, carrier: int, pid: int
) -> str:
    token = encode_sentinel(
        tunnel=tunnel, direction=direction, role=role, hop_index=hop_index, carrier_port=carrier
    )
    return f"  {pid} 00:10 {token} socat TCP4-LISTEN:{carrier},fork ..."


def _full_ps(
    tunnel: Tunnel,
    host_id: str,
    carrier_fwd: int,
    carrier_rev: int,
    pid_start: int = 100,
    omit: frozenset = frozenset(),
) -> str:
    """Every expected process for *host_id*, minus any keys in *omit*."""
    hop_index = next(i for i, h in enumerate(tunnel.path) if h.host == host_id)
    lines = []
    pid = pid_start
    for key in tunnel.expected_processes():
        host, direction, role = key
        if host != host_id or key in omit:
            continue
        carrier = carrier_fwd if direction is Direction.FWD else carrier_rev
        lines.append(_ps_line(tunnel, direction, role, hop_index, carrier, pid))
        pid += 1
    return "\n".join(lines)


def _extract_sentinel(cmd: str) -> ParsedSentinel:
    match = _SENTINEL_RE.search(cmd)
    assert match, f"no sentinel token found in launch command: {cmd!r}"
    parsed = parse_sentinel(token=match.group(0))
    assert parsed is not None, f"sentinel token failed to parse: {match.group(0)!r}"
    return parsed


def _launches(calls: list) -> list:
    """(host_id, ParsedSentinel) for every launch command, in call order."""
    return [(host, _extract_sentinel(cmd)) for host, cmd in calls if cmd.startswith(_LAUNCH_PREFIX)]


def _pair(port: int = 8080, protocol: str = "tcp") -> tuple[FakeLab, list, Tunnel]:
    """A bare a/b pair with a shared ``calls`` log and the tunnel they'll form."""
    calls: list = []
    a = FakeHost("a", ip="10.0.0.1", calls=calls)
    b = FakeHost("b", ip="10.0.0.2", calls=calls)
    tunnel = Tunnel(protocol=protocol, service_port=port, path=(TunnelHop("a"), TunnelHop("b")))
    return _lab(a=a, b=b), calls, tunnel


class TestAddDirectPair:
    def test_add_direct_pair_launches_four_processes_in_order(self) -> None:
        lab, calls, tunnel = _pair()
        a, b = lab.hosts["a"], lab.hosts["b"]
        carrier_fwd, carrier_rev = _LO, _LO + 1
        a.ps_texts = ["", _full_ps(tunnel, "a", carrier_fwd, carrier_rev)]
        b.ps_texts = ["", _full_ps(tunnel, "b", carrier_fwd, carrier_rev)]

        added = asyncio.run(add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080))

        assert isinstance(added, AddedTunnel)
        assert added.tunnel.id == tunnel.id
        assert {added.carrier_fwd, added.carrier_rev} == {carrier_fwd, carrier_rev}
        assert added.carrier_fwd != added.carrier_rev
        for carrier in (added.carrier_fwd, added.carrier_rev):
            assert 49152 <= carrier <= 65535
            assert carrier != 8080

        launches = _launches(calls)
        assert len(launches) == 4
        hosts_in_order = [h for h, _p in launches]
        assert hosts_in_order == ["b", "a", "a", "b"]
        assert (launches[0][1].direction, launches[0][1].role) == (Direction.FWD, Role.EGRESS)
        assert (launches[1][1].direction, launches[1][1].role) == (Direction.FWD, Role.INGRESS)
        assert (launches[2][1].direction, launches[2][1].role) == (Direction.REV, Role.EGRESS)
        assert (launches[3][1].direction, launches[3][1].role) == (Direction.REV, Role.INGRESS)
        for _host, parsed in launches:
            assert parsed.tunnel.id == tunnel.id


_AB = [("a", None), ("b", None)]
_SOCAT = TunnelSetup(carrier="socat", delivery="127.0.0.1")
"""What a plain ``add_tunnel(lab, hosts=_AB, port=8080)`` records: socat, never idle
out, delivered to the last hop's loopback."""


def _up(tunnel: Tunnel, setup: TunnelSetup | None = _SOCAT, fwd: int = 50001) -> list[str]:
    """Each of a and b's ``ps`` reply for *tunnel* fully up, recorded with *setup*."""
    live = replace(tunnel, setup=setup)
    return [_full_ps(live, host, fwd, fwd + 1) for host in ("a", "b")]


class TestExistOk:
    """``exist_ok`` / ``ensure`` (#1621): a tunnel already up is returned, refused or rebuilt."""

    def test_a_healthy_match_is_returned_and_nothing_is_launched(self) -> None:
        lab, calls, tunnel = _pair()
        lab.hosts["a"].ps_texts, lab.hosts["b"].ps_texts = ([text] for text in _up(tunnel))
        added = asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, exist_ok=True))
        assert added.created is False
        assert added.tunnel.id == tunnel.id
        assert (added.carrier_fwd, added.carrier_rev) == (50001, 50002)
        assert _launches(calls) == []
        assert all("command -v socat" not in cmd for _h, cmd in calls)

    def test_without_exist_ok_it_is_refused_as_before(self) -> None:
        lab, _calls, tunnel = _pair()
        lab.hosts["a"].ps_texts, lab.hosts["b"].ps_texts = ([text] for text in _up(tunnel))
        with pytest.raises(ValueError, match=r"already exists on this path\+port"):
            asyncio.run(add_tunnel(lab, hosts=_AB, port=8080))

    def test_a_different_idle_timeout_is_refused_naming_it(self) -> None:
        lab, calls, tunnel = _pair()
        lab.hosts["a"].ps_texts, lab.hosts["b"].ps_texts = ([text] for text in _up(tunnel))
        with pytest.raises(ValueError, match="idle timeout: wanted 30 s, live never"):
            asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, idle_timeout=30, exist_ok=True))
        assert _launches(calls) == []

    def test_a_tunnel_without_a_recorded_setup_is_refused(self) -> None:
        """An otto before 0.22 wrote ``v1`` tags, which carry no carrier or idle timeout."""
        lab, calls, tunnel = _pair()
        a, b = _up(tunnel, setup=None)
        lab.hosts["a"].ps_texts, lab.hosts["b"].ps_texts = [a], [b]
        with pytest.raises(ValueError, match=r"before 0\.22"):
            asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, ensure=True))
        assert _launches(calls) == []

    def test_a_degraded_match_is_refused_naming_its_health(self) -> None:
        lab, calls, tunnel = _pair()
        lab.hosts["a"].ps_texts = [_up(tunnel)[0]]
        with pytest.raises(ValueError, match=r"degraded \(2/4\).*--ensure"):
            asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, exist_ok=True))
        assert _launches(calls) == []

    def test_ensure_clears_a_degraded_match_and_builds_it_again(self) -> None:
        lab, calls, tunnel = _pair()
        a, b = lab.hosts["a"], lab.hosts["b"]
        new = _up(tunnel, fwd=_LO)
        # a: the degraded tunnel (add's scan, then the reap's own), gone after the
        # kill (its verify, and the re-discovery), then the new one up. b never had it.
        a.ps_texts = [_up(tunnel)[0], _up(tunnel)[0], "", "", new[0]]
        b.ps_texts = ["", "", "", new[1]]
        added = asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, ensure=True))
        assert added.created is True
        assert any(cmd.startswith("kill ") for cmd in a.commands)
        assert len(_launches(calls)) == 4

    def test_ensure_rebuilds_when_the_clearing_kill_exits_non_zero(self) -> None:
        """One pid of a degraded tunnel had already exited, so ``kill`` exits 1 (#1645).

        The host answered and the re-scan finds it clean: the tunnel is rebuilt,
        never refused as if the hop had not answered.
        """
        lab, calls, tunnel = _pair()
        a, b = lab.hosts["a"], lab.hosts["b"]
        new = _up(tunnel, fwd=_LO)
        a.ps_texts = [_up(tunnel)[0], _up(tunnel)[0], "", "", new[0]]
        a.kill_exit_non_zero = True
        b.ps_texts = ["", "", "", new[1]]
        added = asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, ensure=True))
        assert added.created is True
        assert len(_launches(calls)) == 4

    def test_ensure_names_survivors_of_a_non_zero_kill_as_a_command_error(
        self, settle_clock
    ) -> None:
        """Answered, non-zero, processes still there: ``HostCommandError``, not unreachable."""
        lab, calls, tunnel = _pair()
        a = lab.hosts["a"]
        a.ps_texts = [_up(tunnel)[0]]
        a.kill_exit_non_zero = True
        with pytest.raises(
            HostCommandError, match=r"could not clear degraded tunnel.*pid \d+ on a"
        ):
            asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, ensure=True))
        assert _launches(calls) == []

    def test_a_match_with_a_silent_hop_is_refused_even_with_ensure(self) -> None:
        lab, calls, tunnel = _pair()
        lab.hosts["a"].ps_texts = [_up(tunnel)[0]]
        lab.hosts["b"].scan_fail = True
        with pytest.raises(ValueError, match="health is unknown"):
            asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, ensure=True))
        assert _launches(calls) == []

    def test_every_differing_setting_is_named(self) -> None:
        path = (TunnelHop("a"), TunnelHop("b"))
        wanted = Tunnel("tcp", 8080, path, dest="c", setup=TunnelSetup("socat", 30, "10.0.0.3"))
        live = Tunnel("tcp", 8080, path, setup=TunnelSetup("other", None, "127.0.0.1"))
        assert manage._differences(wanted, live) == [
            "dest: wanted c, live loopback on the last hop",
            "carrier: wanted socat, live other",
            "idle timeout: wanted 30 s, live never",
            "delivery address: wanted 10.0.0.3, live 127.0.0.1",
        ]

    def test_the_same_dest_on_another_address_differs(self) -> None:
        """The dest host's other interface, or a container dest back on a new address."""
        path = (TunnelHop("a"), TunnelHop("b"))
        wanted = Tunnel("tcp", 8080, path, dest="c", setup=TunnelSetup("socat", None, "10.0.1.3"))
        live = Tunnel("tcp", 8080, path, dest="c", setup=TunnelSetup("socat", None, "10.0.0.3"))
        assert manage._differences(wanted, live) == [
            "delivery address: wanted 10.0.1.3, live 10.0.0.3"
        ]

    def test_ensure_touches_nothing_when_a_later_step_refuses(self) -> None:
        """The degraded tunnel is cleared only once the whole add is known to go ahead."""
        lab, calls, tunnel = _pair()
        lab.hosts["a"].ps_texts = [_up(tunnel)[0]]
        lab.hosts["a"].tools_ok = False
        with pytest.raises(HostCommandError, match="missing"):
            asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, ensure=True))
        assert not any(cmd.startswith("kill ") for _h, cmd in calls)
        assert _launches(calls) == []

    def test_ensure_says_so_when_the_degraded_tunnel_cannot_be_cleared(self) -> None:
        lab, calls, tunnel = _pair()
        a = lab.hosts["a"]
        a.ps_texts = [_up(tunnel)[0]]
        a.kill_fail = True
        with pytest.raises(HostUnreachableError, match="could not clear degraded tunnel"):
            asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, ensure=True))
        assert _launches(calls) == []

    def test_launched_processes_record_the_carrier_and_idle_timeout(self) -> None:
        lab, calls, tunnel = _pair()
        live = replace(tunnel, setup=TunnelSetup("socat", 30, "127.0.0.1"))
        lab.hosts["a"].ps_texts = ["", _full_ps(live, "a", _LO, _LO + 1)]
        lab.hosts["b"].ps_texts = ["", _full_ps(live, "b", _LO, _LO + 1)]
        asyncio.run(add_tunnel(lab, hosts=_AB, port=8080, idle_timeout=30))
        assert {parsed.tunnel.setup for _host, parsed in _launches(calls)} == {live.setup}


def _burst_ps(ports: list[int], host: str, setup: TunnelSetup = _SOCAT) -> str:
    """*host*'s ``ps`` reply with a burst's tunnels up, carrier pairs lowest-first from _LO."""
    lines = []
    for i, port in enumerate(ports):
        tunnel = Tunnel("tcp", port, (TunnelHop("a"), TunnelHop("b")), setup=setup)
        fwd = _LO + 2 * i
        lines.append(_full_ps(tunnel, host, fwd, fwd + 1, pid_start=100 + 10 * i))
    return "\n".join(lines)


class TestAddTunnels:
    """``add_tunnels`` (#1619): one tunnel per port, the shared steps run once."""

    def test_a_range_builds_every_tunnel_and_runs_each_shared_step_once(self) -> None:
        lab, calls, _tunnel = _pair()
        ports = [9001, 9002, 9003]
        for host in ("a", "b"):
            lab.hosts[host].ps_texts = ["", _burst_ps(ports, host)]
        added = asyncio.run(add_tunnels(lab, hosts=_AB, ports=ports))
        assert [a.tunnel.service_port for a in added] == ports
        assert all(a.created for a in added)
        pairs = {(a.carrier_fwd, a.carrier_rev) for a in added}
        assert pairs == {(_LO, _LO + 1), (_LO + 2, _LO + 3), (_LO + 4, _LO + 5)}
        assert len(_launches(calls)) == 12
        for host in ("a", "b"):
            sent = lab.hosts[host].commands
            assert sum("command -v socat" in cmd for cmd in sent) == 1
            assert sent.count(FREE_PORT_PROBE_COMMAND) == 1
            assert sent.count(DISCOVERY_PS_COMMAND) == 2  # the conflict scan and one verify

    def test_a_port_named_twice_is_refused_before_any_host(self) -> None:
        lab, calls, _tunnel = _pair()
        with pytest.raises(ValueError, match="9001 named more than once"):
            asyncio.run(add_tunnels(lab, hosts=_AB, ports=[9001, 9002, 9001]))
        assert calls == []

    def test_exist_ok_returns_a_tunnel_already_up_and_builds_the_rest(self) -> None:
        lab, calls, _tunnel = _pair()
        up = Tunnel("tcp", 9001, (TunnelHop("a"), TunnelHop("b")), setup=_SOCAT)
        for host in ("a", "b"):
            old = _full_ps(up, host, 50001, 50002, pid_start=900)
            lab.hosts[host].ps_texts = [old, old + "\n" + _burst_ps([9002], host)]
        added = asyncio.run(add_tunnels(lab, hosts=_AB, ports=[9001, 9002], exist_ok=True))
        assert [(a.tunnel.service_port, a.created) for a in added] == [(9001, False), (9002, True)]
        assert {host for host, parsed in _launches(calls)} == {"a", "b"}
        assert {parsed.tunnel.service_port for _h, parsed in _launches(calls)} == {9002}

    def test_more_ports_than_one_add_takes_are_refused_before_any_host(self) -> None:
        lab, calls, _tunnel = _pair()
        cap = SocatCarrier.max_ports
        with pytest.raises(
            ValueError, match=rf"{cap + 1} ports is more than one add takes with carrier 'socat'"
        ):
            asyncio.run(add_tunnels(lab, hosts=_AB, ports=range(1, cap + 2)))
        assert calls == []

    def test_an_ensure_burst_clears_nothing_when_another_port_is_refused(self) -> None:
        """9001 is degraded (ensure would rebuild it), but 9002 differs: nothing changes."""
        lab, calls, _tunnel = _pair()
        path = (TunnelHop("a"), TunnelHop("b"))
        degraded = Tunnel("tcp", 9001, path, setup=_SOCAT)
        differs = Tunnel("tcp", 9002, path, setup=TunnelSetup("socat", 60, "127.0.0.1"))
        lab.hosts["a"].ps_texts = [
            _full_ps(degraded, "a", 50001, 50002) + "\n" + _full_ps(differs, "a", 50003, 50004)
        ]
        lab.hosts["b"].ps_texts = [_full_ps(differs, "b", 50003, 50004, pid_start=300)]
        with pytest.raises(ValueError, match="idle timeout: wanted never, live 60 s"):
            asyncio.run(add_tunnels(lab, hosts=_AB, ports=[9001, 9002], ensure=True))
        assert not any(cmd.startswith("kill ") for _h, cmd in calls)
        assert _launches(calls) == []

    def test_a_failed_verify_rolls_back_every_tunnel_of_the_burst(self, monkeypatch) -> None:
        monkeypatch.setattr(manage, "_VERIFY_RETRY_DELAY", 0.0)
        lab, _calls, _tunnel = _pair()
        a, b = lab.hosts["a"], lab.hosts["b"]
        # Only 9001 ever shows up: 9002's processes never come up.
        a.ps_texts, b.ps_texts = ["", _burst_ps([9001], "a")], ["", _burst_ps([9001], "b")]
        with pytest.raises(RuntimeError, match="9002"):
            asyncio.run(add_tunnels(lab, hosts=_AB, ports=[9001, 9002]))
        assert any(cmd.startswith("kill ") for cmd in a.commands)
        assert any(cmd.startswith("kill ") for cmd in b.commands)

    def test_a_failed_launch_rolls_back_every_tunnel_of_the_burst(self) -> None:
        lab, _calls, _tunnel = _pair()
        a, b = lab.hosts["a"], lab.hosts["b"]
        a.launch_fail_at = 2  # a's third launch: the second tunnel's first process there
        first_up = [_burst_ps([9001], "a"), _burst_ps([9001], "b")]
        a.ps_texts, b.ps_texts = ["", first_up[0]], ["", first_up[1]]
        with pytest.raises(RuntimeError):
            asyncio.run(add_tunnels(lab, hosts=_AB, ports=[9001, 9002]))
        assert any(cmd.startswith("kill ") for cmd in a.commands)
        assert any(cmd.startswith("kill ") for cmd in b.commands)


class TestProtocolCase:
    def test_protocol_uppercased_accepted(self) -> None:
        """``--protocol UDP`` (spec §11 shows ``udp|tcp``) must be normalized
        to lowercase before it reaches the library, so the stored
        ``Tunnel.protocol``/sentinel/id stay consistently lowercase."""
        lab, _calls, tunnel = _pair(protocol="udp")
        a, b = lab.hosts["a"], lab.hosts["b"]
        carrier_fwd, carrier_rev = _LO, _LO + 1
        a.ps_texts = ["", _full_ps(tunnel, "a", carrier_fwd, carrier_rev)]
        b.ps_texts = ["", _full_ps(tunnel, "b", carrier_fwd, carrier_rev)]

        added = asyncio.run(
            add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080, protocol="UDP")
        )

        assert added.tunnel.id == tunnel.id
        assert added.tunnel.protocol == "udp"


class TestAddThreeHop:
    def test_add_three_hop_launches_six(self) -> None:
        calls: list = []
        a = FakeHost("a", ip="10.0.0.1", calls=calls)
        b = FakeHost("b", ip="10.0.0.2", calls=calls)
        c = FakeHost("c", ip="10.0.0.3", calls=calls)
        lab = _lab(a=a, b=b, c=c)
        tunnel = Tunnel(
            protocol="tcp", service_port=8080, path=(TunnelHop("a"), TunnelHop("b"), TunnelHop("c"))
        )
        carrier_fwd, carrier_rev = _LO, _LO + 1
        for host_id, host in (("a", a), ("b", b), ("c", c)):
            host.ps_texts = ["", _full_ps(tunnel, host_id, carrier_fwd, carrier_rev)]

        added = asyncio.run(
            add_tunnel(lab, hosts=[("a", None), ("b", None), ("c", None)], port=8080)
        )

        assert added.tunnel.id == tunnel.id
        launches = _launches(calls)
        assert len(launches) == 6
        got = [(h, p.direction, p.role) for h, p in launches]
        assert got == [
            ("c", Direction.FWD, Role.EGRESS),
            ("b", Direction.FWD, Role.RELAY),
            ("a", Direction.FWD, Role.INGRESS),
            ("a", Direction.REV, Role.EGRESS),
            ("b", Direction.REV, Role.RELAY),
            ("c", Direction.REV, Role.INGRESS),
        ]


class TestRejectedBeforeLaunch:
    def test_unsupported_protocol_rejected(self) -> None:
        lab, calls, _tunnel = _pair()
        with pytest.raises(ValueError, match="carrier 'socat' does not support protocol 'icmp'"):
            asyncio.run(
                add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080, protocol="icmp")
            )
        assert calls == []

    def test_conflict_id_rejected_before_launch(self) -> None:
        lab, calls, tunnel = _pair()
        a, b = lab.hosts["a"], lab.hosts["b"]
        # host a already reports a live process for the SAME tunnel id.
        a.ps_texts = [_full_ps(tunnel, "a", _LO, _LO + 1)]
        b.ps_texts = [""]

        with pytest.raises(ValueError, match="already exists"):
            asyncio.run(add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080))

        assert all("command -v socat" not in cmd for _h, cmd in calls)
        assert all(not cmd.startswith(_LAUNCH_PREFIX) for _h, cmd in calls)
        assert all(cmd != FREE_PORT_PROBE_COMMAND for _h, cmd in calls)

    def test_add_tunnel_conflict_scan_reads_whole_lab(self, monkeypatch) -> None:
        """The conflict scan covers the whole lab, past any project scope.

        A live tunnel on a host no project targets still holds its id and its
        service port. ``add_tunnel`` is handed the a/b pair, which
        ``otto.lab_view.whole_lab`` maps to a lab holding a third host too, so
        the lab the scan is handed shows which one it read.
        """
        narrow, calls, _tunnel = _pair()
        whole = _lab(**narrow.hosts, c=FakeHost("c", ip="10.0.0.3", calls=calls))
        scanned = []

        class _ScannedError(Exception):
            """Stops the add at its conflict scan, before any launch."""

        async def _scan(lab):
            scanned.append(lab)
            raise _ScannedError

        monkeypatch.setattr("otto.lab_view.whole_lab", lambda lab: whole if lab is narrow else lab)
        monkeypatch.setattr(manage, "discover_tunnels", _scan)
        with pytest.raises(_ScannedError):
            asyncio.run(add_tunnel(narrow, hosts=[("a", None), ("b", None)], port=8080))
        assert len(scanned) == 1
        assert scanned[0] is whole

    def test_dest_in_chain_rejected(self) -> None:
        """``--dest`` naming a chain host would deliver into the reverse
        ingress and form a loop the post-add verify cannot detect (spec
        §6.3) — must be rejected before any host is touched."""
        lab, calls, _tunnel = _pair()

        with pytest.raises(ValueError, match="--dest") as exc_info:
            asyncio.run(
                add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080, dest=("a", None))
            )

        message = str(exc_info.value)
        assert "path" in message
        assert "--dest" in message
        assert calls == []  # guard fired before any launch/probe/tools-check


class TestPortProbe:
    def test_port_probe_union_excludes_used_everywhere(self) -> None:
        lab, _calls, tunnel = _pair()
        a, b = lab.hosts["a"], lab.hosts["b"]
        a.probe_ports = "LISTEN 0 128 0.0.0.0:49152 0.0.0.0:*\n"
        b.probe_ports = "LISTEN 0 128 0.0.0.0:49153 0.0.0.0:*\n"
        carrier_fwd, carrier_rev = _LO + 2, _LO + 3
        a.ps_texts = ["", _full_ps(tunnel, "a", carrier_fwd, carrier_rev)]
        b.ps_texts = ["", _full_ps(tunnel, "b", carrier_fwd, carrier_rev)]

        added = asyncio.run(add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080))

        assert added.carrier_fwd == _LO + 2
        assert added.carrier_rev == _LO + 3

    def test_probe_command_failure_tolerated(self) -> None:
        lab, _calls, tunnel = _pair()
        a, b = lab.hosts["a"], lab.hosts["b"]
        a.probe_ok = False  # a returns a Failed CommandResult for the probe
        carrier_fwd, carrier_rev = _LO, _LO + 1
        a.ps_texts = ["", _full_ps(tunnel, "a", carrier_fwd, carrier_rev)]
        b.ps_texts = ["", _full_ps(tunnel, "b", carrier_fwd, carrier_rev)]

        added = asyncio.run(add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080))

        assert added.carrier_fwd == carrier_fwd
        assert added.carrier_rev == carrier_rev

    def test_probe_timeout_raises_host_named(self) -> None:
        lab, calls, _tunnel = _pair()
        lab.hosts["b"].probe_timeout = True

        with pytest.raises(HostUnreachableError, match="host 'b' timed out probing"):
            asyncio.run(add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080))

        assert all(not cmd.startswith(_LAUNCH_PREFIX) for _h, cmd in calls)
        assert all(not cmd.startswith("kill ") for _h, cmd in calls)


class TestCarrierPortRandomness:
    """The real carrier-port pick goes through the RNG seam, with every exclusion intact.

    Two DIFFERENT tunnels' adds share no lock, so lowest-first carrier
    picking made them collide on the first free port whenever their probes
    landed close together. These prove ``add_tunnel`` really asks its
    module-level ``manage._carrier_rng`` for each carrier port — not a
    reimplementation of ``pick_free_port``'s lowest-first search — and that
    every exclusion the old path had (the probed ``used`` set, ``--port``,
    the ephemeral floor, and ``carrier_fwd`` once it's chosen) still reaches
    the picker.
    """

    def test_the_carrier_ports_are_drawn_from_the_whole_budget_not_hardcoded_to_the_floor(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        lab, _calls, tunnel = _pair()
        a, b = lab.hosts["a"], lab.hosts["b"]
        far_fwd = _LO + 12000
        a.ps_texts = ["", _full_ps(tunnel, "a", far_fwd, _LO)]
        b.ps_texts = ["", _full_ps(tunnel, "b", far_fwd, _LO)]
        # Prefers far_fwd while it's still a candidate, else the lowest free
        # one — so a fixed pick, not a coincidence, proves the seam reaches
        # `add_tunnel`, and a lowest-first fallback (once far_fwd is excluded
        # for carrier_rev) proves carrier_fwd's own exclusion still works.
        monkeypatch.setattr(manage, "_carrier_rng", _PickRNG(pick=far_fwd))

        added = asyncio.run(add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080))

        assert added.carrier_fwd == far_fwd
        assert added.carrier_rev == _LO

    def test_the_probed_used_set_and_port_and_floor_still_exclude_candidates(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        lab, _calls, tunnel = _pair(port=61050)
        a, b = lab.hosts["a"], lab.hosts["b"]
        a.probe_ports = "otto-ephemeral 32768\t60999\nLISTEN 0 128 0.0.0.0:61000 0.0.0.0:*\n"
        b.probe_ports = "LISTEN 0 128 0.0.0.0:61001 0.0.0.0:*\n"
        rng = _PickRNG()  # lowest-first, so the excluded floor/ports show up as gaps
        monkeypatch.setattr(manage, "_carrier_rng", rng)
        carrier_fwd, carrier_rev = 61002, 61003
        a.ps_texts = ["", _full_ps(tunnel, "a", carrier_fwd, carrier_rev)]
        b.ps_texts = ["", _full_ps(tunnel, "b", carrier_fwd, carrier_rev)]

        added = asyncio.run(add_tunnel(lab, hosts=[("a", None), ("b", None)], port=61050))

        assert added.carrier_fwd == carrier_fwd  # 61000, 61001 and 61050 (--port) excluded
        assert added.carrier_rev == carrier_rev  # carrier_fwd (61002) excluded too
        fwd_candidates, rev_candidates = rng.seen
        for candidates in (fwd_candidates, rev_candidates):
            assert 61000 not in candidates
            assert 61001 not in candidates
            assert 61050 not in candidates  # --port
            # The ephemeral ceiling (60999) itself is excluded by raising the floor,
            # not by adding it to `used` — the lowest candidate must clear it.
            assert min(candidates) >= 61000
        assert carrier_fwd in fwd_candidates
        assert carrier_fwd not in rev_candidates


class TestRequireTools:
    def test_require_tools_missing_socat_raises_host_named(self) -> None:
        lab, calls, _tunnel = _pair()
        lab.hosts["b"].tools_ok = False

        with pytest.raises(HostCommandError, match="host 'b' is missing socat"):
            asyncio.run(add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080))

        assert all(cmd != FREE_PORT_PROBE_COMMAND for _h, cmd in calls)
        assert all(not cmd.startswith(_LAUNCH_PREFIX) for _h, cmd in calls)


class TestRollback:
    def test_launch_failure_rolls_back(self) -> None:
        lab, _calls, tunnel = _pair()
        a, b = lab.hosts["a"], lab.hosts["b"]
        carrier_fwd, carrier_rev = _LO, _LO + 1
        # Launch order for a pair: FWD egress@b (1st), FWD ingress@a (2nd),
        # REV egress@a (3rd), REV ingress@b (4th). Fail a's FIRST launch call
        # (its own launch index 0), i.e. the 2nd launch overall.
        a.launch_fail_at = 0
        # a's process never actually started -> its scans always come up empty.
        a.ps_texts = ["", ""]
        # b's first launch (FWD egress) DID succeed -> its rollback scan shows it running.
        b.ps_texts = [
            "",
            _full_ps(
                tunnel,
                "b",
                carrier_fwd,
                carrier_rev,
                omit=frozenset({("b", Direction.REV, Role.INGRESS)}),
            ),
        ]

        with pytest.raises(HostCommandError, match="host 'a' failed to launch"):
            asyncio.run(add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080))

        assert not any(cmd.startswith("kill ") for cmd in a.commands)
        assert any(cmd.startswith("kill ") for cmd in b.commands)

    @pytest.mark.parametrize("bad", [0, -1])
    def test_a_bad_idle_timeout_is_refused_before_any_host(self, bad: int) -> None:
        lab, calls, _tunnel = _pair()

        with pytest.raises(ValueError, match="idle timeout"):
            asyncio.run(
                add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080, idle_timeout=bad)
            )

        assert calls == []
        assert all(not h.commands for h in lab.hosts.values())

    def test_verify_missing_process_rolls_back_and_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(manage, "_VERIFY_RETRY_DELAY", 0.0)
        verify_calls: list = []
        original = manage._verify_chain

        async def counting_verify_chain(resolved: Any, t: list[Tunnel]) -> Any:
            verify_calls.append(1)
            return await original(resolved, t)

        monkeypatch.setattr(manage, "_verify_chain", counting_verify_chain)

        lab, _calls, tunnel = _pair()
        a, b = lab.hosts["a"], lab.hosts["b"]
        carrier_fwd, carrier_rev = _LO, _LO + 1
        a.ps_texts = ["", _full_ps(tunnel, "a", carrier_fwd, carrier_rev)]
        # b's REV ingress process never shows up, on either verify attempt.
        missing_key: ProcKey = ("b", Direction.REV, Role.INGRESS)
        incomplete = _full_ps(tunnel, "b", carrier_fwd, carrier_rev, omit=frozenset({missing_key}))
        b.ps_texts = ["", incomplete]

        with pytest.raises(HostCommandError, match=r"not running: .*b/rev/ingress") as exc_info:
            asyncio.run(manage.add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080))

        assert "b/rev/ingress" in str(exc_info.value)
        assert len(verify_calls) == 2  # initial + exactly one retry, then gives up
        # Rollback: a had both procs running -> killed; b had 1 of 2 -> killed too.
        assert any(cmd.startswith("kill ") for cmd in a.commands)
        assert any(cmd.startswith("kill ") for cmd in b.commands)

    def test_verify_failure_names_what_holds_the_port(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#284: "not running" alone cost a whole archaeology session.

        The launch is detached, so the daemon's stderr has nowhere synchronous
        to go; reading the port back off the host is what turns a bare "not
        running" into a diagnosis.
        """
        monkeypatch.setattr(manage, "_VERIFY_RETRY_DELAY", 0.0)
        lab, _calls, tunnel = _pair()
        a, b = lab.hosts["a"], lab.hosts["b"]
        carrier_fwd, carrier_rev = _LO, _LO + 1
        a.ps_texts = ["", _full_ps(tunnel, "a", carrier_fwd, carrier_rev)]
        missing_key: ProcKey = ("b", Direction.FWD, Role.EGRESS)
        b.ps_texts = [
            "",
            _full_ps(tunnel, "b", carrier_fwd, carrier_rev, omit=frozenset({missing_key})),
        ]
        # Someone else's outbound connection is sitting on the fwd carrier port
        # — invisible to `ss -Htln`, which is exactly how #284 stayed a mystery.
        b.socket_dump = (
            f"LISTEN 0 4096 0.0.0.0:22 0.0.0.0:*\n"
            f"ESTAB  0 0    10.0.0.2:{carrier_fwd} 10.0.0.9:443\n"
        )

        with pytest.raises(HostCommandError) as exc_info:
            asyncio.run(manage.add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080))

        message = str(exc_info.value)
        assert "b/fwd/egress" in message
        assert f"port {carrier_fwd}" in message
        assert "port held by" in message
        assert f"10.0.0.2:{carrier_fwd}" in message, "must name the actual holder"
        assert socket_dump_command("tcp") in b.commands
        assert socket_dump_command("udp") not in b.commands

    def test_a_udp_verify_failure_names_the_udp_holder(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A UDP carrier port lost to a UDP socket is named; a TCP-only dump would call it free."""
        monkeypatch.setattr(manage, "_VERIFY_RETRY_DELAY", 0.0)
        lab, _calls, tunnel = _pair(protocol="udp")
        a, b = lab.hosts["a"], lab.hosts["b"]
        carrier_fwd, carrier_rev = _LO, _LO + 1
        a.ps_texts = ["", _full_ps(tunnel, "a", carrier_fwd, carrier_rev)]
        missing_key: ProcKey = ("b", Direction.FWD, Role.EGRESS)
        b.ps_texts = [
            "",
            _full_ps(tunnel, "b", carrier_fwd, carrier_rev, omit=frozenset({missing_key})),
        ]
        b.socket_dump = f"UNCONN 0 0 0.0.0.0:{carrier_fwd} 0.0.0.0:*\n"

        with pytest.raises(HostCommandError) as exc_info:
            asyncio.run(
                manage.add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080, protocol="udp")
            )

        message = str(exc_info.value)
        assert f"port held by UNCONN 0 0 0.0.0.0:{carrier_fwd}" in message
        assert socket_dump_command("udp") in b.commands
        assert socket_dump_command("tcp") not in b.commands

    def test_verify_failure_says_so_when_the_port_is_free(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The other half of the discriminator: rules the port race OUT."""
        monkeypatch.setattr(manage, "_VERIFY_RETRY_DELAY", 0.0)
        lab, _calls, tunnel = _pair()
        a, b = lab.hosts["a"], lab.hosts["b"]
        carrier_fwd, carrier_rev = _LO, _LO + 1
        a.ps_texts = ["", _full_ps(tunnel, "a", carrier_fwd, carrier_rev)]
        missing_key: ProcKey = ("b", Direction.FWD, Role.EGRESS)
        b.ps_texts = [
            "",
            _full_ps(tunnel, "b", carrier_fwd, carrier_rev, omit=frozenset({missing_key})),
        ]
        b.socket_dump = "LISTEN 0 4096 0.0.0.0:22 0.0.0.0:*\n"

        with pytest.raises(HostCommandError) as exc_info:
            asyncio.run(manage.add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080))
        assert "port is free" in str(exc_info.value)

    def test_verify_failure_stays_raisable_when_diagnosis_is_unobtainable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A silent host must not turn into a false "the port is free" claim."""
        monkeypatch.setattr(manage, "_VERIFY_RETRY_DELAY", 0.0)
        lab, _calls, tunnel = _pair()
        a, b = lab.hosts["a"], lab.hosts["b"]
        carrier_fwd, carrier_rev = _LO, _LO + 1
        a.ps_texts = ["", _full_ps(tunnel, "a", carrier_fwd, carrier_rev)]
        missing_key: ProcKey = ("b", Direction.FWD, Role.EGRESS)
        b.ps_texts = [
            "",
            _full_ps(tunnel, "b", carrier_fwd, carrier_rev, omit=frozenset({missing_key})),
        ]
        b.socket_dump = ""  # host said nothing

        with pytest.raises(HostCommandError) as exc_info:
            asyncio.run(manage.add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080))
        message = str(exc_info.value)
        assert "b/fwd/egress" in message, "the original failure survives intact"
        assert "port is free" not in message
        assert "port held by" not in message

    def test_verify_retries_once_before_failing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(manage, "_VERIFY_RETRY_DELAY", 0.0)
        verify_calls: list = []
        original = manage._verify_chain

        async def counting_verify_chain(resolved: Any, t: list[Tunnel]) -> Any:
            verify_calls.append(1)
            return await original(resolved, t)

        monkeypatch.setattr(manage, "_verify_chain", counting_verify_chain)

        lab, _calls, tunnel = _pair()
        a, b = lab.hosts["a"], lab.hosts["b"]
        carrier_fwd, carrier_rev = _LO, _LO + 1
        a.ps_texts = ["", _full_ps(tunnel, "a", carrier_fwd, carrier_rev)]
        settling_key: ProcKey = ("b", Direction.REV, Role.INGRESS)
        incomplete = _full_ps(tunnel, "b", carrier_fwd, carrier_rev, omit=frozenset({settling_key}))
        complete = _full_ps(tunnel, "b", carrier_fwd, carrier_rev)
        b.ps_texts = ["", incomplete, complete]

        added = asyncio.run(manage.add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080))

        assert added.tunnel.id == tunnel.id
        assert len(verify_calls) == 2
        assert not any(cmd.startswith("kill ") for cmd in a.commands)
        assert not any(cmd.startswith("kill ") for cmd in b.commands)

    def test_first_launch_timeout_rolls_back(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A timed-out FIRST launch bounds the ack, not the send: the command
        may have already reached the host, so rollback must still run
        (spec §6.4 — no half-tunnels survive a failed add)."""
        monkeypatch.setattr(manage, "_TUNNEL_HOST_TIMEOUT", 0.05)
        lab, calls, tunnel = _pair()
        a, b = lab.hosts["a"], lab.hosts["b"]
        carrier_fwd = _LO
        # First launch overall is b's FWD egress (launch index 0 on b) — hang it.
        b.launch_hang_at = 0
        # Rollback scan on b reports the process DID actually start.
        b.ps_texts = ["", _ps_line(tunnel, Direction.FWD, Role.EGRESS, 1, carrier_fwd, 999)]
        a.ps_texts = ["", ""]

        with pytest.raises(HostUnreachableError, match="host 'b' timed out spawning"):
            asyncio.run(add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080))

        launch_idx = next(i for i, (_h, cmd) in enumerate(calls) if cmd.startswith(_LAUNCH_PREFIX))
        scan_idx = next(
            i for i, (_h, cmd) in enumerate(calls) if cmd == DISCOVERY_PS_COMMAND and i > launch_idx
        )
        assert scan_idx > launch_idx  # rollback scan happened AFTER the failed launch
        assert any(cmd.startswith("kill ") for _h, cmd in calls[scan_idx:])

    @pytest.mark.asyncio
    async def test_cancel_during_rollback_still_reaps(self) -> None:
        """A cancellation landing DURING the rollback reap must not tear it
        (lifecycle.compensate shield): the kill still reaches the host that
        actually launched a process (spec §6.4 — no half-tunnels)."""
        lab, _calls, tunnel = _pair()
        a, b = lab.hosts["a"], lab.hosts["b"]
        # Rollback scans: a never started anything; b's FWD egress is running.
        a.ps_texts = ["", ""]
        b.ps_texts = ["", _ps_line(tunnel, Direction.FWD, Role.EGRESS, 1, _LO, 999)]

        launch_started = asyncio.Event()
        rollback_scanning = asyncio.Event()

        def _gate(host) -> None:
            orig = host.exec  # bound method of the FakeHost instance

            async def gated(cmd: str, timeout: "float | None" = None, **kw: object):
                if cmd == DISCOVERY_PS_COMMAND and launch_started.is_set():
                    # The rollback's reap scan: rendezvous so the test can
                    # deliver the second cancel mid-rollback, then proceed.
                    rollback_scanning.set()
                    await asyncio.sleep(0)
                elif not (
                    "command -v socat" in cmd
                    or cmd in (FREE_PORT_PROBE_COMMAND, DISCOVERY_PS_COMMAND)
                    or cmd.startswith("kill ")
                ):
                    # A launch command: park until the test cancels the add.
                    launch_started.set()
                    await asyncio.Event().wait()
                return await orig(cmd, timeout=timeout, **kw)

            host.exec = gated  # type: ignore[method-assign]

        _gate(a)
        _gate(b)

        task = asyncio.ensure_future(add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080))
        await launch_started.wait()
        task.cancel()  # 1st cancel: tears the parked launch, triggers rollback
        await rollback_scanning.wait()
        task.cancel()  # 2nd cancel: lands inside the shielded reap — must be held
        with pytest.raises(asyncio.CancelledError):
            await task
        assert any(cmd.startswith("kill ") for cmd in b.commands), (
            "the second cancel tore the rollback reap"
        )


class TestInternals:
    def test_require_tools_ok_host_passes(self) -> None:
        host = FakeHost("a", ip="10.0.0.1")
        asyncio.run(_require_tools(host, SocatCarrier()))  # no raise

    def test_require_tools_rejects_ok_substring_in_failure_output(self) -> None:
        # The carrier contract is "prints ok on a line of its own iff
        # satisfied": failure text that merely CONTAINS the substring "ok"
        # (e.g. "not ok", "broken") must not pass the fail-fast tools check.
        host = FakeHost("a", ip="10.0.0.1", tools_output="tools not ok")
        with pytest.raises(HostCommandError, match="missing socat and/or bash"):
            asyncio.run(_require_tools(host, SocatCarrier()))

    def test_require_tools_accepts_a_bare_ok_line_among_noise(self) -> None:
        # Session output may surround the probe's reply with other lines; a
        # bare `ok` line anywhere satisfies the contract.
        host = FakeHost("a", ip="10.0.0.1", tools_output="motd banner\nok\n")
        asyncio.run(_require_tools(host, SocatCarrier()))  # no raise

    def test_require_tools_timeout_raises_host_named(self) -> None:
        # The probe exec times out (CommandResult.timed_out) rather than
        # raising asyncio.TimeoutError — _require_tools must still convert
        # that into the same host-named message it always raised.
        host = FakeHost("a", ip="10.0.0.1", tools_timeout=True)
        with pytest.raises(HostUnreachableError, match="host 'a' timed out checking for socat"):
            asyncio.run(_require_tools(host, SocatCarrier()))

    def testprobe_port_budget_gathers_across_hosts(self) -> None:
        a = FakeHost("a", ip="10.0.0.1", probe_ports="LISTEN 0 0.0.0.0:49200 *:*\n")
        b = FakeHost("b", ip="10.0.0.2", probe_ports="LISTEN 0 0.0.0.0:49201 *:*\n")

        resolved = [
            ResolvedHop(hop=TunnelHop("a"), ip="10.0.0.1", host=a),
            ResolvedHop(hop=TunnelHop("b"), ip="10.0.0.2", host=b),
        ]
        budget = asyncio.run(probe_port_budget(resolved))
        assert budget.used == {49200, 49201}
        assert budget.floor == 49152, "a chain that reports no range keeps the legacy floor"

    def testprobe_port_budget_clears_the_highest_ephemeral_ceiling(self) -> None:
        """#284: carrier ports must start above every chain kernel's range."""
        a = FakeHost(
            "a",
            ip="10.0.0.1",
            probe_ports="otto-ephemeral 32768\t60999\nLISTEN 0 0.0.0.0:49200 *:*\n",
        )
        b = FakeHost(
            "b",
            ip="10.0.0.2",
            probe_ports="otto-ephemeral 32768\t61234\nLISTEN 0 0.0.0.0:49201 *:*\n",
        )

        resolved = [
            ResolvedHop(hop=TunnelHop("a"), ip="10.0.0.1", host=a),
            ResolvedHop(hop=TunnelHop("b"), ip="10.0.0.2", host=b),
        ]
        budget = asyncio.run(probe_port_budget(resolved))
        assert budget.used == {49200, 49201}
        assert budget.floor == 61235

    def testprobe_port_budget_ignores_a_silent_host(self) -> None:
        """One host without /proc must not drag the chain back into the range."""
        a = FakeHost(
            "a",
            ip="10.0.0.1",
            probe_ports="otto-ephemeral 32768\t60999\nLISTEN 0 0.0.0.0:49200 *:*\n",
        )
        b = FakeHost("b", ip="10.0.0.2", probe_ports="LISTEN 0 0.0.0.0:49201 *:*\n")

        resolved = [
            ResolvedHop(hop=TunnelHop("a"), ip="10.0.0.1", host=a),
            ResolvedHop(hop=TunnelHop("b"), ip="10.0.0.2", host=b),
        ]
        assert asyncio.run(probe_port_budget(resolved)).floor == 61000

    def test_kill_tunnel_on_is_best_effort_on_dead_host(self) -> None:
        """A host that raises during the rollback scan/kill must not blow up rollback."""

        @dataclass
        class ExplodingHost:
            id: str

            async def exec(self, cmd: str, timeout: float | None = None, **_: object) -> Any:
                raise ConnectionError("host is gone")

        asyncio.run(_kill_tunnel_on([ExplodingHost("ghost")], "tun-deadbeefdead-8080"))  # no raise

    def test_kill_tunnel_on_swallows_kill_failure(self) -> None:
        """Scan succeeds and finds a live process, but the ``kill`` itself
        raises — the per-host kill guard (not the scan guard) must swallow it."""
        tunnel = Tunnel(protocol="tcp", service_port=8080, path=(TunnelHop("a"), TunnelHop("b")))
        host = FakeHost(
            "a",
            ip="10.0.0.1",
            ps_texts=[_full_ps(tunnel, "a", _LO, _LO + 1)],
            kill_fail=True,
        )

        asyncio.run(_kill_tunnel_on([host], tunnel.id))  # no raise

        assert any(cmd.startswith("kill ") for cmd in host.commands)

    def test_verify_chain_reports_present_and_unreachable(self) -> None:
        tunnel = Tunnel(protocol="tcp", service_port=8080, path=(TunnelHop("a"), TunnelHop("b")))
        a = FakeHost("a", ip="10.0.0.1", ps_texts=[_full_ps(tunnel, "a", _LO, _LO + 1)])
        b = FakeHost("b", ip="10.0.0.2", scan_fail=True)

        resolved = [
            ResolvedHop(hop=TunnelHop("a"), ip="10.0.0.1", host=a),
            ResolvedHop(hop=TunnelHop("b"), ip="10.0.0.2", host=b),
        ]
        present, unreachable = asyncio.run(_verify_chain(resolved, [tunnel]))
        assert unreachable == ["b"]
        assert ("a", Direction.FWD, Role.INGRESS) in present[tunnel.id]
        assert ("b", Direction.FWD, Role.EGRESS) not in present[tunnel.id]

    def test_raise_verify_failure_includes_unreachable_note(self) -> None:
        tunnel = Tunnel(protocol="tcp", service_port=8080, path=(TunnelHop("a"), TunnelHop("b")))
        missing: set = {("b", Direction.REV, Role.INGRESS)}

        with pytest.raises(HostCommandError, match="unreachable during verify: b"):
            manage._raise_verify_failure(tunnel, missing, ["b"])


@dataclass
class _RaceHost:
    """A host double whose discovery scan reflects a SHARED, ground-truth
    process registry — not a scripted call-count queue like ``FakeHost``.

    A scripted queue (``ps_texts``) can't distinguish "``add_tunnel`` actually
    serializes same-id racers" from "the second scan just happened to be the
    queue's Nth call": with only two entries (empty, then full) the second
    scan on a host returns "full" regardless of whether anything real has
    launched yet, so the assertion would pass whether or not the lock exists
    — a false-negative regression guard. Tracking real launched/killed state
    keyed by :class:`~otto.tunnel.model.ProcKey` makes the scan truthful
    under genuine interleaving: unserialized, both racers' conflict checks
    see the registry empty (reproducing the live two-winners bug); serialized,
    the second entrant's conflict check finds the first's real processes.
    """

    id: str
    ip: str
    registry: dict
    pids: Any
    tunnel: Tunnel
    carrier_fwd: int
    carrier_rev: int
    has_bash: bool = True
    commands: list = field(default_factory=list)

    def _ps_line_for(self, key: ProcKey, pid: int) -> str:
        host, direction, role = key
        hop_index = next(i for i, h in enumerate(self.tunnel.path) if h.host == host)
        carrier = self.carrier_fwd if direction is Direction.FWD else self.carrier_rev
        return _ps_line(self.tunnel, direction, role, hop_index, carrier, pid)

    async def exec(self, cmd: str, timeout: float | None = None, **_: object) -> CommandResult:
        self.commands.append(cmd)
        if "command -v socat" in cmd:
            return CommandResult(status=Status.Success, output="ok", command=cmd)
        if cmd == FREE_PORT_PROBE_COMMAND:
            return CommandResult(status=Status.Success, output="", command=cmd)
        if cmd == DISCOVERY_PS_COMMAND:
            lines = [self._ps_line_for(k, p) for k, p in self.registry.items() if k[0] == self.id]
            return CommandResult(status=Status.Success, output="\n".join(lines), command=cmd)
        if cmd.startswith("kill "):
            dead = {int(p) for p in cmd.split()[1:]}
            for key in [k for k, p in self.registry.items() if p in dead]:
                del self.registry[key]
            return CommandResult(status=Status.Success, output="", command=cmd)
        # Anything else is a launch command.
        parsed = _extract_sentinel(cmd)
        self.registry[(self.id, parsed.direction, parsed.role)] = next(self.pids)
        return CommandResult(status=Status.Success, output="", command=cmd)


class TestRacingAdds:
    @pytest.mark.asyncio
    async def test_racing_same_spec_adds_exactly_one_wins(self) -> None:
        """Same (chain, port) raced in-process: one AddedTunnel, one ValueError."""
        tunnel = Tunnel(protocol="udp", service_port=15999, path=(TunnelHop("a"), TunnelHop("b")))
        carrier_fwd, carrier_rev = _LO, _LO + 1
        registry: dict = {}  # shared ground truth between both hosts and both racers
        pids = count(100)
        a = _RaceHost("a", "10.0.0.1", registry, pids, tunnel, carrier_fwd, carrier_rev)
        b = _RaceHost("b", "10.0.0.2", registry, pids, tunnel, carrier_fwd, carrier_rev)
        lab = _lab(a=a, b=b)
        chain = [("a", None), ("b", None)]

        results = await asyncio.gather(
            add_tunnel(lab, hosts=chain, port=15999, protocol="udp"),
            add_tunnel(lab, hosts=chain, port=15999, protocol="udp"),
            return_exceptions=True,
        )
        winners = [r for r in results if isinstance(r, AddedTunnel)]
        losers = [r for r in results if isinstance(r, BaseException)]
        assert len(winners) == 1, repr(results)
        assert len(losers) == 1, repr(results)
        assert isinstance(losers[0], ValueError)  # the duplicate-id conflict, loud


class TestCarrierSelection:
    def test_unknown_carrier_is_a_rich_error_before_any_host_io(self) -> None:
        with pytest.raises(ValueError, match="Unknown carrier 'wireguard'"):
            asyncio.run(
                add_tunnel(_lab(), hosts=[("a", None), ("b", None)], port=8080, carrier="wireguard")
            )

    def test_protocol_unsupported_by_carrier_names_the_carrier(self) -> None:
        with pytest.raises(ValueError, match="carrier 'socat' does not support protocol 'sctp'"):
            asyncio.run(
                add_tunnel(_lab(), hosts=[("a", None), ("b", None)], port=8080, protocol="sctp")
            )


# ── --dry-run: the preview, and what it refuses to claim ─────────────────────


class TestAddDryRunPlansInsteadOfAccusing:
    """A dry run of `add` previews; it does not measure and does not accuse.

    What it replaces, measured through the real dispatch seam against the
    `unix` lab: `otto -n tunnel add --hosts test1@eth2,test2@eth2
    --port 8080` printed `host 'test1' is missing socat and/or bash
    (required for tunnels)` and exited 1 — `_require_tools` looks for a bare
    `ok` LINE and the synthetic reply has none.
    """

    def _dry_add(self, lab, specs, **kw):
        with active_context(dry_run=True):
            return asyncio.run(add_tunnel(lab, hosts=specs, **kw))

    def test_it_previews_every_argv_and_launches_nothing(self) -> None:
        lab, calls, tunnel = _pair()

        added = self._dry_add(lab, [("a", None), ("b", None)], port=8080)

        assert calls == []
        assert added.plan is not None
        assert added.tunnel.id == tunnel.id
        would = "\n".join(added.plan.would)
        # 2n argv, exact, with the real bind/deliver addresses from lab data.
        assert "a fwd/ingress: socat TCP4-LISTEN:8080,bind=10.0.0.1,fork,reuseaddr" in would
        assert f"TCP4:10.0.0.2:{_LO}" in would
        assert f"b fwd/egress: socat TCP4-LISTEN:{_LO},fork,reuseaddr TCP4:127.0.0.1:8080" in would
        assert "b rev/ingress: socat TCP4-LISTEN:8080,bind=10.0.0.2," in would
        assert sum(line.count("socat") for line in added.plan.would) == 4

    @pytest.mark.parametrize(
        ("flags", "degraded"),
        [({"exist_ok": True}, "refuse it"), ({"ensure": True}, "remove it and build it again")],
    )
    def test_exist_ok_previews_looking_for_the_live_tunnel_first(self, flags, degraded) -> None:
        lab, calls, tunnel = _pair()
        added = self._dry_add(lab, _AB, port=8080, **flags)
        assert calls == []
        first = added.plan.would[0]
        assert first.startswith(f"first look for a live {tunnel.id}: return it as it is")
        assert f"{degraded} when it is degraded" in first

    def test_a_range_previews_each_tunnel_with_its_own_carrier_ports(self) -> None:
        lab, calls, _tunnel = _pair()
        with active_context(dry_run=True):
            planned = asyncio.run(add_tunnels(lab, hosts=_AB, ports=[9001, 9002]))
        assert calls == []
        carried = [next(w for w in p.plan.would if w.startswith("carry")) for p in planned]
        assert carried[0] != carried[1]

    def test_without_exist_ok_the_preview_does_not_look_first(self) -> None:
        lab, _calls, _tunnel = _pair()
        added = self._dry_add(lab, _AB, port=8080)
        assert not any(line.startswith("first look") for line in added.plan.would)

    def test_the_carrier_ports_are_marked_provisional_and_kept_off_the_report(self) -> None:
        lab, _calls, _tunnel = _pair()

        added = self._dry_add(lab, [("a", None), ("b", None)], port=8080)

        # NOT presented as an allocation: a real run picks these from every
        # hop's listening ports, and this one probed nobody.
        assert added.carrier_fwd is None
        assert added.carrier_rev is None
        would = "\n".join(added.plan.would)
        assert f"carry fwd traffic on port {_LO} and rev on {_LO + 1}" in would
        assert "PROVISIONAL" in would
        assert any("`ss -Htln`" in line and "PROVISIONAL" in line for line in added.plan.unchecked)

    def test_it_names_the_four_reads_it_did_not_make(self) -> None:
        lab, _calls, _tunnel = _pair()
        plan = self._dry_add(lab, [("a", None), ("b", None)], port=8080).plan
        joined = "\n".join(plan.unchecked)
        assert "which ports are already bound" in joined
        assert "whether this tunnel already exists" in joined
        assert "socat and/or bash" in joined
        assert "the 4 launches themselves and the post-add verify" in joined
        # BOTH SECTIONS OR NEITHER: `would` alone reads as a verified promise.
        assert plan.would
        assert plan.unchecked

    def test_a_real_add_still_reports_measured_ports_and_no_plan(self) -> None:
        """Positive control on the same bed — the preview did not eat the product."""
        lab, _calls, tunnel = _pair()
        a, b = lab.hosts["a"], lab.hosts["b"]
        a.ps_texts = ["", _full_ps(tunnel, "a", _LO, _LO + 1)]
        b.ps_texts = ["", _full_ps(tunnel, "b", _LO, _LO + 1)]

        added = asyncio.run(add_tunnel(lab, hosts=[("a", None), ("b", None)], port=8080))

        assert added.plan is None
        assert {added.carrier_fwd, added.carrier_rev} == {_LO, _LO + 1}

    def test_a_bad_protocol_is_still_refused_before_the_short_circuit(self) -> None:
        lab, _calls, _tunnel = _pair()
        with pytest.raises(ValueError, match="does not support protocol"):
            self._dry_add(lab, [("a", None), ("b", None)], port=8080, protocol="sctp")

    def test_a_dest_inside_the_chain_is_still_refused(self) -> None:
        calls: list = []
        lab = _lab(
            a=FakeHost("a", ip="10.0.0.1", calls=calls),
            b=FakeHost("b", ip="10.0.0.2", calls=calls),
        )
        with pytest.raises(ValueError, match="must be a host OUTSIDE"):
            self._dry_add(lab, [("a", None), ("b", None)], port=8080, dest=("b", None))

    def test_a_dest_outside_the_chain_becomes_the_egress_delivery_address(self) -> None:
        calls: list = []
        lab = _lab(
            a=FakeHost("a", ip="10.0.0.1", calls=calls),
            b=FakeHost("b", ip="10.0.0.2", calls=calls),
            far=FakeHost("far", ip="10.0.0.9", calls=calls),
        )
        added = self._dry_add(lab, [("a", None), ("b", None)], port=8080, dest=("far", None))
        would = "\n".join(added.plan.would)
        assert "delivering to far (10.0.0.9)" in would
        assert "b fwd/egress: socat" in would
        assert "TCP4:10.0.0.9:8080" in would
        assert calls == []

    def test_the_preview_shows_an_opted_in_idle_timeout(self) -> None:
        lab, calls, _tunnel = _pair()
        added = self._dry_add(lab, [("a", None), ("b", None)], port=8080, idle_timeout=30)
        assert calls == []
        would = "\n".join(added.plan.would)
        assert would.count("socat -T 30 ") == 4

    @pytest.mark.parametrize("bad", [0, -1, True, 1.5])
    def test_a_bad_idle_timeout_is_refused_before_any_host(self, bad: object) -> None:
        """``True`` is an ``int`` in Python — without the ``isinstance(bool)``
        clause it would slip through and become ``socat -T True``. ``1.5`` is
        the ordinary not-a-whole-number case."""
        lab, calls, _tunnel = _pair()
        with pytest.raises(ValueError, match="idle timeout"):
            self._dry_add(lab, [("a", None), ("b", None)], port=8080, idle_timeout=bad)
        assert calls == []


class TestAddDryRunWithAContainerEndpoint:
    """A container's address needs `docker inspect`, so the argv cannot be shown.

    Before this, the probe's synthetic reply made the container read as
    RUNNING and `docker inspect`'s made the literal string `"[DRY RUN] Command
    not executed"` the container's IP — which then flowed into a socat argv.
    """

    def _lab(self):
        from tests.unit.tunnel.test_manage_resolve import _container

        parent = FakeHost("test1", ip="10.10.200.11")
        ctr = _container("test1.project2.oldos", parent)
        other = FakeHost("test2-soil", ip="10.10.200.12")
        return _lab_from(parent, ctr, other), parent, ctr, other

    def test_the_chain_and_id_are_named_but_no_argv_is_shown(self) -> None:
        lab, parent, ctr, other = self._lab()
        with active_context(dry_run=True):
            added = asyncio.run(
                add_tunnel(
                    lab, hosts=[(other.id, None), (parent.id, None), (ctr.id, None)], port=8080
                )
            )
        assert ctr.parent.calls == []
        would = "\n".join(added.plan.would)
        # The id IS knowable: it hashes path+protocol+port, none of it read.
        assert added.tunnel.id in would
        assert ctr.id in would
        assert "socat" not in would
        assert any("every process argv" in line and ctr.id in line for line in added.plan.unchecked)

    def test_a_resolvable_chain_on_the_same_bed_does_show_argv(self) -> None:
        """Positive control: the missing argv is the CONTAINER's doing, not the mode's."""
        lab, parent, _ctr, other = self._lab()
        with active_context(dry_run=True):
            added = asyncio.run(
                add_tunnel(lab, hosts=[(other.id, None), (parent.id, None)], port=8080)
            )
        assert "socat" in "\n".join(added.plan.would)


def _lab_from(*hosts) -> "FakeLab":
    """A FakeLab keyed by each host's own id — for mixed unix/container beds."""
    return _lab(**{h.id: h for h in hosts})


def test_the_add_lock_serves_a_second_event_loop(monkeypatch):
    """Two adds of one tunnel contend its lock on one loop, then on another.

    The lock map is process state; a library caller's second ``asyncio.run``
    must not inherit a lock bound to the first.
    """
    monkeypatch.setattr(manage, "_ADD_LOCKS", {})

    async def hold() -> None:
        async with manage._add_lock("t1"):
            await asyncio.sleep(0)  # the other add now has to wait

    async def both() -> None:
        await asyncio.gather(hold(), hold())

    asyncio.run(both())
    asyncio.run(both())  # raised "bound to a different event loop" before the fix
