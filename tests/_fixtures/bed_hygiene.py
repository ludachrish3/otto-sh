"""BedHygiene: per-host snapshot/diff oracle for the tier-3 chaos lane.

Consolidates the piecemeal leftover checks (chaos spec, Tier 3): otto-tagged
tunnel daemons, tunnel-check echoes, impair timers, nc listeners, tc qdisc
state, /tmp/otto* staging entries, shell-history digest, and docker
container, network and e2e-image probes —
probed over a FRESH connection, snapshot before / diff after, failure naming
the host and each leftover. Pre-existing dirt is snapshotted out (the
tunnel_bed.py pattern): a dirty bed going in is never blamed on the scenario,
and never masks a NEW leftover of the same kind.

Docker probes run on Plan 5 scenarios; they tolerate docker-less hosts by
collapsing to empty sets. Local-side leaks (transports, loops, fds) stay with
the existing suite-wide detectors; this module is remote-state only.
"""

import dataclasses
import re
from typing import TYPE_CHECKING

from otto.host.daemon import parse_ps_output, ps_failed
from otto.host.host import exec_own
from otto.link.netem import NetEmImpairer, parse_scoped_outputs
from otto.link.placement import LINK_SHOW_COMMAND, parse_ip_link
from otto.link.receive import (
    ALL_QDISCS_COMMAND,
    HookKind,
    ReceiveSide,
    filter_command,
    ifb_name,
    is_reserved_name,
    own_devices,
    parse_receive_side,
    qdisc_command,
    qdiscs_by_device,
)
from otto.link.sentinel import IMPAIR_PS_COMMAND, ImpairTimer, parse_impair_ps
from otto.logger.mode import LogMode
from otto.result import CommandResult, Result, Results, ShellResult
from otto.tunnel.check_probes import CHECK_PREFIX, PS_FAILED, SWEEP_COMMAND
from otto.tunnel.discovery import DISCOVERY_PS_COMMAND, parse_process_discovery
from tests._fixtures.docker_reap import E2E_IMAGE_LABEL, ORPHAN_FRAGMENTS, image_ids_command
from tests._fixtures.netcat_names import NETCAT_EXEC_NAMES

if TYPE_CHECKING:
    from otto.host.host import BaseHost


def argv_pattern(needle: str) -> str:
    """Bracket-trick ``needle`` for a ``pgrep -f``/``pkill -f`` pattern.

    The remote side runs every probe through a shell whose OWN argv carries
    the full command text — so a plain ``pkill -f 'sleep 313'`` matches (and
    kills) its own wrapper shell, which dies mid-command and reports
    ``Failed/retcode=-1``. Wrapping the first char in a regex class breaks
    the adjacency inside the wrapper's argv (``[s]leep 313`` never matches
    the literal text ``[s]leep 313``) while still matching the real target's
    ``sleep 313``. Before the G5 probe contract these self-kills were
    REPORTED as failures nobody read.

    One spelling for every lane: Wave 14 retired the last hand-rolled
    siblings outside the chaos lanes (tunnel_stability's ``cancel_auto_cont``,
    the tunnel/link e2e socat cleanups, and the session-stability
    ``grep -v "$$"`` nc-probe mirrors, which now use ``_NC_LISTENER_PROBE``
    below). Total by contract: the needle must be non-empty and start with a
    character that is literal inside a regex class — every real needle starts
    with a letter.
    """
    if not needle or not needle[0].isalnum():
        raise ValueError(f"argv_pattern needs a needle starting alphanumeric, got {needle!r}")
    return f"[{needle[0]}]{needle[1:]}"


# Every netdev the host lists, not a fixed pair: eth2 carries the declared
# data-plane link, eth1 (mgmt) must stay impairment-free ALWAYS (a qdisc there
# means a placement guard failed), and the link e2e creates VLAN links whose
# qdiscs a fixed list would never see. Per netdev the probe reads the qdisc
# and filter pair `NetEmImpairer.scoped_read_commands` reads, because a scoped
# otto tree classifies as foreign without its filters.
_NETDEV_PROBE = ALL_QDISCS_COMMAND
_IMPAIRER = NetEmImpairer()
# Bracket-tricked so the probe's own wrapper shell can never appear in (or be
# filtered from) the listener list: the old `| grep -v "$$"` self-filter also
# dropped any REAL listener whose line contained the wrapper's pid as a
# substring (e.g. wrapper pid 1520 vs a listener on port 15200) — the same
# "oracle reads clean" class the G5 contract exists to kill.
# WIDENED because the GET direction used to spawn ``nc -Nl``, which ``nc -l``
# cannot match: for as long as this probe existed it saw only half the
# listeners it exists to find. Proved 2026-08-10 — a sweep with a wider pattern
# turned three leaked pairs on test2 into six, the invisible half all ``-Nl``.
# Matching the flag cluster — ``l`` anywhere in it, not just last — rather than
# listing spellings keeps a new one from re-opening the same hole silently. `l`
# last was the first attempt and still missed ``nc -lp PORT``, the standard GNU
# netcat listener spelling: a narrower fix for a blind spot is still a blind
# spot. The cluster reading paid off again on 2026-08-25, when otto's listener
# became ``nc -l -p PORT`` in both directions: this pattern needed no edit to
# keep matching it, nor to keep matching the ``-Nl`` orphans an older build may
# still have left on the bed. ``tests/unit/test_bed_hygiene.py`` carries all
# three eras as rows.
#
# Every netcat implementation's executable name (`NETCAT_EXEC_NAMES`, the one
# list) is an alternative, each bracket-tricked and `re.escape`d (the dot in
# `nc.openbsd` is literal). The name must start the argv or follow a space or
# a slash, so `concat -l -p 9000` is not an `ncat` listener.
#
# TWO STAGES, because no single pgrep spelling works on every bed host
# (measured, #1320). BusyBox 1.16.1 and 1.21.1 `pgrep` have no `-a` (they print
# a usage text and exit 0, so a leak there was never reported), and 1.16.1's
# pgrep reads its pattern as a BASIC regular expression: grouping, alternation
# and `$` find nothing, even the old flag-cluster tail. `-f` exists everywhere
# and every bed host is Linux, so:
#   1. `pgrep -f` gets only a coarse prefilter, "a dash, letters, then `l`",
#      the flag cluster every listener spelling has, which means the same
#      thing as a basic and as an extended expression. `[-]` also keeps it from
#      being read as an option. It may over-match (the next stage decides) and
#      must never under-match; `_FLAG_LETTERS` is the one spelling of the
#      cluster, used by both stages.
#   2. Each candidate's command line is read from /proc/<pid>/cmdline and the
#      exact pattern (`_NETCAT_EXEC_PATTERN`) is applied with `grep -E`.
# Output stays one `<pid> <full command line>` line per listener. The only
# tolerated pgrep outcome is "nothing matched" (exit 1, no output); a refusal
# of its options (exit 2 on procps, usage text on BusyBox) or a non-pid word
# exits 2, which the consumers already treat as a failed probe. A pid whose
# command line cannot be read is skipped only when /proc/<pid> is gone (it
# exited between the two reads): its stderr is sent to /dev/null BEFORE the
# `<` is opened, so the shell's own "cannot open" never reaches the output.
# A read that fails while the process is still there, and a `grep` that
# errors (status above 1) rather than finding no match, exit 2.
# The loop runs in a subshell so `exit` cannot end a session shell the probe is
# typed into. The pgrep pattern starts with `[`, so the probe's own wrapper
# shell cannot be mistaken for a listener by it; and if it ever were a
# candidate, the exact pattern (bracket-tricked per name) rejects it.
_FLAG_LETTERS = "[A-Za-z]*l"
_NC_PREFILTER = f"[-]{_FLAG_LETTERS}"
_NETCAT_EXEC_PATTERN = (
    "(^|[ /])("
    + "|".join(argv_pattern(re.escape(n)) for n in NETCAT_EXEC_NAMES)
    + f") -{_FLAG_LETTERS}[A-Za-z]*( |$)"
)
_NC_LISTENER_PROBE = (
    # Spelled out, not `_NC_PREFILTER`: the honesty scan (test_bed_oracle_honesty) needs a
    # literal `[` right after the pgrep option; test_pgrep_is_given_only_a_coarse_prefilter
    # pins the two spellings together.
    f'(o=$(pgrep -f "[-]{_FLAG_LETTERS}" 2>&1); '
    "r=$?; "
    'if [ "$r" -gt 1 ] || { [ "$r" -eq 1 ] && [ -n "$o" ]; }; then echo "$o" >&2; exit 2; fi; '
    "for p in $o; do "
    'case "$p" in *[!0-9]*) echo "$o" >&2; exit 2;; esac; '
    "c=$(tr '\\0' ' ' 2>/dev/null < /proc/$p/cmdline) || { [ -d /proc/$p ] && exit 2; continue; }; "
    "c=${c% }; "
    f'printf "%s\\n" "$c" | grep -qE "{_NETCAT_EXEC_PATTERN}"; '
    "g=$?; "
    'if [ "$g" -eq 0 ]; then echo "$p $c"; elif [ "$g" -gt 1 ]; then exit 2; fi; '
    "done)"
)
_STAGING_PROBE = "ls -d /tmp/otto-* /tmp/otto_* /run/chaos/shutdown_hold 2>/dev/null || true"
_HISTORY_PROBE = "cat ~/.bash_history 2>/dev/null | sha256sum || true"
# Docker accumulation probes (Plan 5). `-a` deliberately: exited containers
# are accumulation too (the pile-up failure mode). Tolerant of docker-less
# hosts — the guard collapses to empty output, never an error.
_DOCKER_PS_PROBE = (
    "command -v docker >/dev/null 2>&1 && docker ps -a --format '{{.ID}} {{.Names}}' || true"
)
_DOCKER_NET_PROBE = (
    "command -v docker >/dev/null 2>&1 && docker network ls --format '{{.Name}}' || true"
)
_DOCKER_IMAGES_PROBE = (
    f"command -v docker >/dev/null 2>&1 && {image_ids_command(f'label={E2E_IMAGE_LABEL}')} || true"
)
_PROBE_TIMEOUT = 30


def probe_lines(text: str) -> list[str]:
    """The lines of a line-per-item probe's exact ``output``; ``[]`` when it printed nothing.

    ``split("\\n")``, not ``splitlines()``: ``splitlines()`` drops one trailing
    newline, so a stray empty line (#711) would vanish instead of surfacing as
    an ``""`` item that a before/after comparison reports.
    """
    return text.split("\n") if text else []


async def netcat_listeners(host: "BaseHost", label: str) -> list[str]:
    """The netcat listeners on *host*, as :data:`_NC_LISTENER_PROBE` lists them; one per line.

    The one way a bed test asks a host for its netcat listeners. A probe that
    fails fails the test, named by *label*.
    """
    answered = await exec_own(host, _NC_LISTENER_PROBE)
    assert answered.retcode == 0, f"{label}: the orphan-listener probe failed: {answered}"
    return probe_lines(answered.output)


def local_nc_listeners() -> list[str]:
    """netcat listeners on THIS box, as ``<pid> <command line>`` lines.

    The local counterpart of running :data:`_NC_LISTENER_PROBE` on a bed host,
    and deliberately the same probe text rather than a second spelling: the
    flag-cluster pattern is the accumulated answer to ``-Nl``, ``-lp`` and
    ``nc -l -p PORT``, and a hand-rolled local ``pgrep -af "nc -l"`` re-opens
    every hole that comment records. Running it through ``sh -c`` is what lets
    the probe stay one string; the bracket trick in :func:`argv_pattern` is
    what keeps that wrapper shell — whose own argv carries the pattern — from
    matching itself.

    Returns the raw lines. Callers compare a BEFORE list against an AFTER one:
    an absolute "no listeners exist" assertion inherits every orphan the box
    was already carrying, which is not this test's leak and reddens it for
    reasons no run of it can fix.
    """
    import subprocess

    proc = subprocess.run(
        ["sh", "-c", _NC_LISTENER_PROBE],
        capture_output=True,
        text=True,
        check=False,
        timeout=_PROBE_TIMEOUT,
    )
    if proc.returncode != 0:
        raise ProbeFailedError(
            f"local listener probe failed (exit {proc.returncode}): {proc.stderr.strip()!r}"
        )
    return proc.stdout.strip().splitlines()


class ProbeFailedError(RuntimeError):
    """A bed probe itself failed — its answer is MISSING, not clean.

    Raised instead of letting a non-ok ``host.exec`` result flow into an
    oracle: a timed-out probe's ``output`` is the error text ("Command timed
    out after 30s"), which the snapshot parsers happily turn into empty sets
    and phantom entries — i.e. a clean-looking bed manufactured by the exact
    failure (SSH blackhole, reboot) the chaos lane exists to create.
    """


def check_probe_result(host_name: str, result: Result) -> None:
    """Raise :class:`ProbeFailedError` for a non-ok probe ``Result``.

    The single spelling of the status check (G5): both ``snapshot_host`` and
    the tier-3 ``run_probe``/``probe_text`` route through here. The check
    binds the HELPERS — a factory that unwraps ``.output`` before returning
    forfeits it, which is why the honesty pins also carry an AST scan over
    the chaos lanes banning exactly that shape (and unbracketed pattern
    kills). Consumer spellings outside those two scans remain review
    territory, stated per the quality-gates page's blind-spot rule.
    """
    if result.is_ok:
        return
    command = getattr(result, "command", "") or "<no command recorded>"
    # A chaos factory may hand back any Result: a command's carries its text in
    # ``output``, a run of several is its commands' results, and a transfer's or
    # a product's carries its payload in ``value``.
    shown: object
    if isinstance(result, Results):
        shown = list(result)
    elif isinstance(result, (CommandResult, ShellResult)):
        shown = result.output
    else:
        shown = result.value
    raise ProbeFailedError(
        f"probe on {host_name} failed (status={result.status.name}): {command!r} -> {shown!r}"
    )


@dataclasses.dataclass(frozen=True)
class QdiscReads:
    """One netdev's raw ``tc qdisc show`` and ``tc filter show ... parent 1:`` outputs."""

    qdisc: str
    filters: str = ""


@dataclasses.dataclass(frozen=True)
class ReceiveSides:
    """What one host has on the receiving side of its interfaces, otto's or not."""

    sides: dict = dataclasses.field(default_factory=dict)
    """netdev -> ``ReceiveSide``, for each netdev with a hook or a device otto made for it."""

    unused: frozenset = frozenset()
    """The devices of otto's that serve no interface."""

    devices: frozenset = frozenset()
    """Every ``ifb`` device otto made on the host."""


@dataclasses.dataclass(frozen=True)
class HygieneSnapshot:
    tunnel_procs: frozenset  # str lines: "pid tunnel-id" from sentinel parse
    impair_timers: frozenset  # str lines: "pid link-id netdev [selector]"
    nc_listeners: frozenset  # raw pgrep lines
    qdiscs: dict  # netdev -> QdiscReads (exact values)
    staging: frozenset  # /tmp/otto* entries
    history_digest: str  # sha256 line of ~/.bash_history
    docker_containers: frozenset  # docker ps lines: "id names"
    docker_networks: frozenset  # docker network names
    docker_images: frozenset = frozenset()  # full ids of the e2e-labelled images
    check_echoes: frozenset = frozenset()  # "pid token" per otto-check echo the tunnel sweep sees
    receive: ReceiveSides = dataclasses.field(default_factory=ReceiveSides)


async def read_receive_sides(host, netdevs: "list[str] | None" = None) -> ReceiveSides:
    """Read every receive hook and every ``ifb`` device of otto's on *host*; never mutates anything.

    *netdevs* are the ones to look at (what a bare ``tc qdisc show`` named,
    which is asked for when they are not given).
    """

    async def _out(cmd: str) -> str:
        result = await exec_own(host, cmd, timeout=_PROBE_TIMEOUT, log=LogMode.QUIET)
        check_probe_result(getattr(host, "id", "<unknown host>"), result)
        return result.output

    if netdevs is None:
        netdevs = netdevs_listed(await _out(_NETDEV_PROBE))
    # A device of otto's that this does not show would pass for an interface of the host's own.
    failed = f"probe on {getattr(host, 'id', '<unknown host>')} failed: {LINK_SHOW_COMMAND!r}"
    try:
        links = parse_ip_link(await _out(LINK_SHOW_COMMAND), strict=True)
    except ValueError as e:
        raise ProbeFailedError(f"{failed}: {e}") from e
    unshown = [dev for dev in netdevs if is_reserved_name(dev) and dev not in links]
    if unshown:
        raise ProbeFailedError(f"{failed} does not have {unshown}, which {_NETDEV_PROBE!r} has")
    own = own_devices(links)
    names = frozenset(device.name for device in own)
    serving = [device.netdev for device in own if device.netdev and not device.trial]
    sides: dict[str, ReceiveSide] = {}
    for dev in dict.fromkeys([*netdevs, *serving]):
        if dev in names or dev not in links:
            continue
        side = parse_receive_side(
            ifb_name(links[dev].index),
            links,
            qdisc_output=await _out(qdisc_command(dev)),
            filter_output=await _out(filter_command(dev)),
        )
        if side.hook is not HookKind.NONE or side.info is not None:
            sides[dev] = side
    unused = frozenset(device.name for device in own if device.trial or device.netdev is None)
    return ReceiveSides(sides, unused, names)


def netdevs_listed(qdisc_show: str) -> list[str]:
    """The netdevs a bare ``tc qdisc show`` names, in first-seen order."""
    return list(qdiscs_by_device(qdisc_show))


async def snapshot_host(host, *, link_state: bool = True) -> HygieneSnapshot:
    """Probe one host over its (fresh) connection; never mutates anything.

    *link_state* false skips the impairment reads (the timer scan and every
    ``tc`` read): otto sends those only to a host marked ``netem_capable``, so
    an unflagged host's snapshot carries no timers and no qdiscs.

    Raises :class:`ProbeFailedError` (host- and probe-named) when any probe
    comes back non-ok — a snapshot built from failed probes is not a
    snapshot, and diffing one reports "clean" for the exact scenarios the
    chaos lane manufactures.
    """

    async def _out(cmd: str) -> str:
        result = await exec_own(host, cmd, timeout=_PROBE_TIMEOUT, log=LogMode.QUIET)
        check_probe_result(getattr(host, "id", "<unknown host>"), result)
        return result.output

    echoes = check_echo_procs(await _out(SWEEP_COMMAND), getattr(host, "id", "<unknown host>"))
    tunnel_raw = await _out(DISCOVERY_PS_COMMAND)
    impair_raw = await _out(IMPAIR_PS_COMMAND) if link_state else ""
    qdiscs, receive = {}, ReceiveSides()
    if link_state:
        listed = netdevs_listed(await _out(_NETDEV_PROBE))
        receive = await read_receive_sides(host, listed)
        for dev in listed:
            if dev in receive.devices:
                continue  # its tree goes with it, and only with the redirect to it
            qdisc_cmd, filter_cmd = _IMPAIRER.scoped_read_commands(netdev=dev)
            qdiscs[dev] = QdiscReads(await _out(qdisc_cmd), await _out(filter_cmd))
    return HygieneSnapshot(
        tunnel_procs=frozenset(
            f"{o.pid} {o.parsed.tunnel.id}" for o in parse_process_discovery(tunnel_raw)
        ),
        impair_timers=frozenset(
            f"{t.pid} {t.link_id} {t.netdev}{t.way.mark} "
            f"{t.selector.describe() if t.selector else ''}".strip()
            for t in impair_timers_listed(impair_raw, getattr(host, "id", "<unknown host>"))
        ),
        nc_listeners=frozenset(probe_lines(await _out(_NC_LISTENER_PROBE))),
        qdiscs=qdiscs,
        staging=frozenset(probe_lines(await _out(_STAGING_PROBE))),
        history_digest=await _out(_HISTORY_PROBE),
        docker_containers=frozenset(probe_lines(await _out(_DOCKER_PS_PROBE))),
        docker_networks=frozenset(probe_lines(await _out(_DOCKER_NET_PROBE))),
        docker_images=frozenset(probe_lines(await _out(_DOCKER_IMAGES_PROBE))),
        check_echoes=frozenset(f"{pid} {token}" for pid, token in echoes),
        receive=receive,
    )


CONTAINER_TIMER_NETDEV = "oldos0"
"""The interface that a timer in a disposable container of a test names. No host has it."""


def impair_timers_listed(scan_output: str, host_id: str) -> list[ImpairTimer]:
    """Every expire timer an :data:`IMPAIR_PS_COMMAND` output on *host_id* lists.

    The one test-side reading of "a timer is on the bed". A ``ps`` that could
    not list raises :class:`ProbeFailedError`: nothing is known about that
    host's timers, which is not the same as none.

    A host's ``ps`` also lists the processes of its containers. A timer that a
    test runs in one (:data:`CONTAINER_TIMER_NETDEV`) ends with the container, so
    it is not counted: it is no leftover of the host, whoever looks meanwhile.
    """
    if ps_failed(scan_output):
        raise ProbeFailedError(
            f"bed probe failed on {host_id}: "
            f"{IMPAIR_PS_COMMAND!r} -> {PS_FAILED!r} (ps could not list processes)"
        )
    return [t for t in parse_impair_ps(scan_output) if t.netdev != CONTAINER_TIMER_NETDEV]


CHECK_ECHO_TAG = re.compile(rf"^{CHECK_PREFIX}:v\d+:")
"""A tunnel-check echo's ``argv[0]``: the prefix, then a version segment, any version."""


def check_echo_procs(sweep_output: str, host_id: str) -> list[tuple[int, str]]:
    """Every tunnel-check echo a :data:`SWEEP_COMMAND` output on *host_id* lists: ``(pid, token)``.

    The one test-side reading of "an echo is on the bed", for the bed oracle
    and ``tests/e2e/test_tunnel_check_e2e.py``'s module bracket alike. It uses
    the generic daemon parser, not the check's own sentinel parser, so an echo
    of any version counts (a killed run of a branch that bumped the version
    left one too). The version segment is required: the scan's own ``grep``
    carries the bare ``otto-check:`` needle and shows up in its ``ps``
    listing. A ``ps`` that could not list raises :class:`ProbeFailedError`:
    nothing is known about that host's echoes, which is not the same as none.
    """
    if ps_failed(sweep_output):
        raise ProbeFailedError(
            f"bed probe failed on {host_id}: "
            f"{SWEEP_COMMAND!r} -> {PS_FAILED!r} (ps could not list processes)"
        )
    return [
        (proc.pid, proc.token)
        for proc in parse_ps_output(sweep_output, CHECK_PREFIX)
        if CHECK_ECHO_TAG.match(proc.token)
    ]


def echo_pids(snapshot: HygieneSnapshot) -> list[int]:
    """The pids a snapshot's ``check_echoes`` lines name, ascending (the line's inverse)."""
    return sorted(int(line.split(" ", 1)[0]) for line in snapshot.check_echoes)


def tunnel_ids(snapshot: HygieneSnapshot) -> list[str]:
    """The tunnel ids a snapshot's ``tunnel_procs`` lines name (the formatter above's inverse)."""
    return sorted({line.split(maxsplit=1)[1] for line in snapshot.tunnel_procs if " " in line})


def listener_pids(snapshot: HygieneSnapshot) -> list[int]:
    """The pids of a snapshot's nc listeners: pgrep's leading field on each line."""
    pids = []
    for line in snapshot.nc_listeners:
        head = line.split(maxsplit=1)[0] if line.strip() else ""
        if head.isdigit():
            pids.append(int(head))
    return sorted(pids)


def _short_digest(digest: str) -> str:
    """First 12 chars of a ``sha256sum`` line's hash column.

    Safe on empty/malformed input: ``digest`` is only ``""`` when the probe
    itself produced no output (a timed-out or failed ``host.exec`` — exactly
    what an SSH-blackhole or reboot scenario manufactures), never a real
    sha256sum of anything. ``.split()[0][:12]`` on that would raise
    ``IndexError`` — INSIDE the diff, which would kill the autouse bracket
    with a bare traceback instead of the oracle's host-named report.
    """
    if not digest:
        return "<none>"
    return digest.split(maxsplit=1)[0][:12]


def diff_snapshots(before: HygieneSnapshot, after: HygieneSnapshot) -> list:
    """Human-readable leftover lines; empty means clean. New-only semantics."""
    leftovers = []
    for label, b, a in (
        ("otto-tunnel daemon", before.tunnel_procs, after.tunnel_procs),
        ("tunnel-check echo", before.check_echoes, after.check_echoes),
        ("otto-impair timer", before.impair_timers, after.impair_timers),
        ("nc listener", before.nc_listeners, after.nc_listeners),
        ("staging entry", before.staging, after.staging),
        ("docker container", before.docker_containers, after.docker_containers),
        ("docker network", before.docker_networks, after.docker_networks),
        ("docker image", before.docker_images, after.docker_images),
        ("unused otto ifb device", before.receive.unused, after.receive.unused),
    ):
        leftovers.extend(f"new {label}: {item}" for item in sorted(a - b))
    # Every netdev either side lists. One a scenario added or removed (a veth,
    # a VLAN) is a change only when the tree on it is not the kernel's default:
    # the netdev itself is the link layer's business, its qdisc is ours.
    for dev in sorted(set(before.qdiscs) | set(after.qdiscs)):
        b, a = before.qdiscs.get(dev), after.qdiscs.get(dev)
        if a == b:
            continue
        if (a is None or b is None) and _kind(a if b is None else b) == "clean":
            continue
        leftovers.append(f"{dev}: qdisc changed: before={b!r} after={a!r}")
    for dev in sorted(set(before.receive.sides) | set(after.receive.sides)):
        was, now = before.receive.sides.get(dev), after.receive.sides.get(dev)
        if was != now:
            leftovers.append(f"{dev}: receiving side changed: before={was!r} after={now!r}")
    before_empty = not before.history_digest
    after_empty = not after.history_digest
    if before_empty != after_empty:
        # Exactly one side came back empty: the PROBE failed to read history
        # on that side (host unreachable, command timed out) — it is not
        # evidence the history changed, and calling it "digest changed" would
        # misattribute a probe failure as a scenario leftover. Say what
        # actually happened instead.
        leftovers.append(
            "shell history probe returned no output on one side "
            f"(before={_short_digest(before.history_digest)} "
            f"after={_short_digest(after.history_digest)}) — probe/read "
            "failure, not a confirmed digest change"
        )
    elif not before_empty and after.history_digest != before.history_digest:
        leftovers.append(
            f"shell history digest changed ({_short_digest(before.history_digest)} -> "
            f"{_short_digest(after.history_digest)}) — suppression leak?"
        )
    return leftovers


def _kind(reads: "QdiscReads | None") -> str:
    """The impairer's classification of one netdev's reads (``clean`` for none)."""
    return "clean" if reads is None else parse_scoped_outputs(reads.qdisc, reads.filters).kind


def qdisc_kind(reads: "QdiscReads | None", *, on_link: bool) -> str:
    """Whose tree one netdev holds: ``clean``, ``whole``, ``scoped`` or ``foreign``.

    A netem root with otto's handle is otto's wherever it is found, and so is
    a guarded tree: its root, bands and guard filters are otto's exact
    layout. A guarded root whose impairment is gone (guards, no leaf) is
    still otto's tree, reported by its shape so the reap removes it. A netem
    root without the handle is the legacy form: otto's only when *on_link*
    (the netdev is one a lab link resolves to), and ``foreign`` elsewhere, so
    the reap reports it and leaves it alone.
    """
    if reads is None:
        return "clean"
    state = parse_scoped_outputs(reads.qdisc, reads.filters)
    if state.legacy and not on_link:
        return "foreign"
    if state.kind == "clean" and state.guard is not None:
        return "whole" if " bands 3 " in reads.qdisc else "scoped"
    return state.kind


def format_hygiene_report(element: str, leftovers: list) -> str:
    lines = "\n  ".join(leftovers)
    return (
        f"BedHygiene: scenario left {element} dirty ({len(leftovers)} leftover(s)):\n"
        f"  {lines}\n"
        f"Pre-existing state was snapshotted out — these appeared DURING the scenario."
    )


def _orphan_named(name_line: str) -> bool:
    return any(fragment in name_line for fragment in ORPHAN_FRAGMENTS)


def residual_dirt(
    snapshot: HygieneSnapshot, *, link_netdevs: frozenset[str] = frozenset()
) -> list[str]:
    """Everything on the host that is the test suite's to remove: the ABSOLUTE predicate.

    :func:`diff_snapshots` is new-only (the chaos bracket must never blame a
    scenario for dirt it inherited); the bed reap asks the other question,
    "what is still here", and this answers it: every otto-tunnel daemon and
    otto-check echo,
    otto-impair timer, nc listener the probe lists and ``/tmp/otto*`` staging
    entry (the bed hosts are the suite's fixtures, and those namespaces are
    the suite's by the oracle's definition); every docker container and
    network whose name carries an orphan fragment; every e2e-labelled image;
    and, per netdev, a qdisc tree otto placed (``whole`` or ``scoped`` by the
    classifier ``netem.py`` already has, through :func:`qdisc_kind`, with
    *link_netdevs* the netdevs a lab link resolves to). A ``foreign`` tree is reported too,
    marked as such: the reap never deletes what otto did not create, but a
    bed is not clean while it is there. A ``clean`` netdev is silent. The
    receiving side is judged the same way: what otto made there is dirt, and
    so is a hook of somebody else's, which stays.
    """
    found: list[str] = []
    for label, items in (
        ("otto-tunnel daemon", snapshot.tunnel_procs),
        ("tunnel-check echo", snapshot.check_echoes),
        ("otto-impair timer", snapshot.impair_timers),
        ("nc listener", snapshot.nc_listeners),
        ("staging entry", snapshot.staging),
        ("docker image", snapshot.docker_images),
    ):
        found.extend(f"{label}: {item}" for item in sorted(items))
    for label, items in (
        ("docker container", snapshot.docker_containers),
        ("docker network", snapshot.docker_networks),
    ):
        found.extend(f"{label}: {item}" for item in sorted(items) if _orphan_named(item))
    for dev in sorted(snapshot.qdiscs):
        reads = snapshot.qdiscs[dev]
        kind = qdisc_kind(reads, on_link=dev in link_netdevs)
        if kind in ("whole", "scoped"):
            found.append(f"{dev}: otto qdisc ({kind}): {reads.qdisc.strip()!r}")
        elif kind == "foreign":
            found.append(f"{dev}: foreign qdisc (not otto's, kept): {reads.qdisc.strip()!r}")
    for dev, side in sorted(snapshot.receive.sides.items()):
        device = f"otto ifb device {side.device}" if side.info is not None else ""
        if side.hook is HookKind.FOREIGN:
            kept = f", with {device}" if device else ""
            found.append(f"{dev}: foreign ingress hook (not otto's, kept){kept}")
        elif side.hook is HookKind.EMPTY and not device:
            found.append(f"{dev}: empty ingress hook (nobody's, kept)")
        else:
            found.append(f"{dev}: {device}")
    found.extend(f"unused otto ifb device: {dev}" for dev in sorted(snapshot.receive.unused))
    return found


def format_residual_report(host: str, leftovers: list) -> str:
    """The absolute report: what is STILL on *host*, pre-existing or not."""
    lines = "\n  ".join(leftovers)
    return f"bed-reap: {host} still carries {len(leftovers)} leftover(s):\n  {lines}"
