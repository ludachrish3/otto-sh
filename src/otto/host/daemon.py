"""Sentinel-tagged daemons on remote hosts: launch, discover, reap.

``launch_command`` wraps an argv in ``bash -c 'exec -a "$1" "${@:2}"'`` so the
process's argv[0] IS the sentinel (discoverable via ``ps -eo args=``), launched
under ``systemd-run --user`` with a ``setsid`` fallback. Extracted from
``otto.tunnel.socat`` (#2b), renamed from ``otto.host.detached``
(2026-07-11): the module owns the daemon lifecycle vocabulary — launch,
discover (ps scan), reap, and now refuse
(``refuse_if_launch_wrapper_needs_bash``, the ``daemon-launch`` gap's raise
site) — shared by tunnels and link-impairment timers without a tunnel<->link
import edge.
"""

import contextlib
import re
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, TypeVar
from urllib.parse import quote, unquote

from .shell_quote import bash_script
from .userland import bounded_command, refuse_if_gapped

# Ceiling (seconds) on the *real* ``systemd-run --user`` invocation folded into
# the launch line below. ``systemd-run`` being present and even connecting
# to a user bus doesn't guarantee the unit actually starts promptly: a broken
# or half-configured user session (e.g. sudo'd root inheriting a stale/foreign
# ``XDG_RUNTIME_DIR``/dbus address from the login user's environment) can make
# ``systemd-run --user`` connect-and-hang instead of failing fast. The fold-
# through to the ``setsid`` fallback below only works when the broken branch
# fails FAST (see the centos:7 lesson two paragraphs down) — a HANG-shaped
# failure defeats it, since the caller's own timeout fires first. Bounding the
# probe degrades any hang-shaped breakage into a fast, fold-through-compatible
# failure (live-bed finding 2026-07-10). On a host without ``timeout`` the
# bounded line fails at once, and folds through too.
_SYSTEMD_RUN_PROBE_TIMEOUT = 5


def launch_command(sentinel: str, argv: list[str]) -> str:
    """Build the ``exec`` line for a detached, tagged, session-surviving daemon.

    ``bash -c 'exec -a "$1" "${@:2}"' _ <sentinel> <program argv…>`` sets the
    process's ``argv[0]`` to the sentinel (``exec -a`` — a bash builtin; bash is
    required on the target host, which is what
    :func:`refuse_if_launch_wrapper_needs_bash` refuses on rather than
    emitting). ``argv`` is the FULL program argv (its first element
    is the program to run, e.g. ``"socat"``), so the template must NOT hardcode a
    program name — hardcoding one runs ``prog prog <args…>`` and dies on the bogus
    duplicate.

    Surviving the ssh session is the subtle part (found via live-bed e2e). On a
    systemd host, a process left in the ssh session's scope is killed when that
    session ends, and ``setsid`` does NOT escape the session cgroup — so we
    launch it in the USER manager's scope via ``systemd-run --user`` (no sudo, no
    root; the transient unit is ``--collect``ed on exit). On a non-systemd host
    (older distros — the portability floor), ``systemd-run`` is absent and a
    plain ``setsid``-detached background process survives normally, so we fall
    back to that.

    ``systemd-run`` being present on ``PATH`` doesn't guarantee it *works*
    (found via live-bed e2e against a centos:7 container): the binary ships in
    the base image even though nothing runs an actual systemd/dbus user
    session inside the container, so invoking it fails fast with "Failed to
    create bus connection: Connection refused" rather than being absent. So
    the line asks nothing first: it runs the real invocation, and ``||`` takes
    any failure of it — missing binary or a present-but-unusable one — to the
    ``setsid`` branch. The
    real invocation is additionally bounded by ``_SYSTEMD_RUN_PROBE_TIMEOUT``
    so a hang-shaped breakage (not just a fast-failing one) still folds through.

    The whole script is wrapped in an outer
    ``bash -c '<body>'`` so the returned string is one opaque, quoted word —
    safe for a caller to compose into a larger command by naive textual
    prefixing (found via live-bed e2e: ``otto.host.privilege.PosixPrivilege
    ._elevate`` builds ``f"SUDO_PROMPT='x' sudo -S {cmd}"``; bash only recognizes ``if``
    as the reserved word that opens a conditional in command-start position,
    so splicing it in as ``sudo``'s trailing argument list demotes ``if`` to a
    literal word and leaves the later ``then``/``else``/``fi`` as syntax errors
    with no matching ``if``. bash then refuses to parse the *entire* input line
    — not just this fragment — so not even the caller's own sentinel echoes
    run, and the caller hangs until its own outer timeout. This is what
    ``otto.link``'s expire-timer launch (the only ``sudo=True`` caller of this
    function) was actually hitting, not a systemd-run/dbus stall: reproduced
    3/3 unpatched (12s bound, never completes) and 3/3 resolved by this wrap
    (sub-20ms, exit 0) against the live bed. A single outer ``bash -c`` layer
    is harmless to the survival mechanics — it only dispatches the real branch
    (``systemd-run --user --collect`` or the backgrounded ``setsid`` subshell)
    and exits; the final ``exec -a``'d process is unaffected either way).
    """
    return bash_script(_launch_body(bash_script(_TAG_SCRIPT, sentinel, *argv)))


def short_launch_command(sentinel: str, argv: list[str]) -> str:
    """Return the line that launches what :func:`launch_command` launches, with *argv* in it once.

    For an argv that is long, or full of quotes: the terminal a line is typed
    on takes only so much of it. The wrapper gets the sentinel and the argv as
    its own parameters, and hands them to whichever way of launching it takes.
    """
    return bash_script(_launch_body(f'{bash_script(_TAG_SCRIPT)} _ "$@"'), sentinel, *argv)


_TAG_SCRIPT = 'exec -a "$1" "${@:2}"'
"""Becomes the program ``$2``, with ``$1`` as the name it has in the process list."""


def _launch_body(tagged: str) -> str:
    """Return the bash script that runs *tagged* so that it outlives the login session."""
    # Linger is what lets the daemon outlive the LOGIN SESSIONS on the host:
    # without it, systemd stops the user manager — collecting its transient
    # units, i.e. this daemon — the moment the user's last session ends, so a
    # CLI-created tunnel died as soon as otto's own ssh session closed
    # (live-bed A/B 2026-07-11: linger on = survives, off = dies). Self-linger
    # needs no privilege for an active session (polkit set-self-linger) and is
    # deliberately best-effort: where it is denied the launch still proceeds,
    # degraded to session-bound lifetime. It persists on the host by design —
    # that is the fix — and is a no-op when already enabled.
    systemd = user_unit_command(tagged)
    # The fallback daemon would otherwise inherit the session mark of a shell
    # without a terminal, and a later timed-out command on that session would
    # stop it with everything else the session started. ``systemd-run`` needs
    # no such step: the user manager starts the unit with its own environment.
    setsid = detached_command(tagged)
    # After a Ctrl-C the script must end, not go on to its fallback: bash goes on when
    # the `timeout` it waited for caught the signal and exited with a status. A hang-up
    # needs no trap: it ends bash itself.
    return (
        f"trap exit INT; {{ loginctl enable-linger; {systemd}; }} >/dev/null 2>&1 || ( {setsid} )"
    )


def user_unit_command(command: str) -> str:
    """Return the bounded line that runs *command* as a unit of the user's own manager.

    The launcher runs it, and the tunnel check's fingerprint asks it which way
    the launcher would take. Neither has asked the host about its ``timeout``
    (:func:`~otto.host.userland.bounded_command` has the rule for that); one
    beside a ``systemd-run`` is GNU's as a rule.
    """
    return bounded_command(
        f"systemd-run --user --collect -- {command}",
        _SYSTEMD_RUN_PROBE_TIMEOUT,
        timeout_style="coreutils",
    )


def detached_command(command: str, *, prefix: str = "") -> str:
    """Return the shell line that starts *command* so it outlives the session that types it.

    The one spelling of otto's own detached launch (a daemon's fallback, a
    link check's echo listener). The session mark is cleared first: a shell
    session without a terminal exports it, and a later timed-out command on
    that session stops every process started with it set, ``setsid`` or not.
    ``setsid`` then leaves the session's process group, and the standard
    streams are redirected, so nothing holds the session's pipes. *prefix*
    is a command word put before ``setsid`` (``ip netns exec <ns> ``), its
    trailing space included. The line ends in ``&``: it returns at once.
    """
    # Function-scope: the stop module loads the session's command frame and the
    # host module, which a command that only imports these helpers should not pay for.
    from .process_stop import SESSION_MARK

    return f"unset {SESSION_MARK}; {prefix}setsid {command} </dev/null >/dev/null 2>&1 &"


def refuse_if_launch_wrapper_needs_bash(host: Any, *, attempted: str = "") -> None:
    """Refuse a tagged-daemon launch on a host that declares it has no bash.

    **The gap registry's second product call site.** Everything otto knows
    about this failure lives in the ``daemon-launch`` record in
    :data:`~otto.host.userland.GAPS`; this function supplies the only thing a
    record cannot -- whether THIS host is one the measurement covers -- and
    hands the raise back to :func:`~otto.host.userland.refuse_if_gapped` so the
    message is the record's and not a second, drifting copy of it. Downgrading
    that record to ``untested`` stops the refusal: the CALLER decides this host
    is in the measured class, the TABLE decides whether that class is refused
    at all.

    WHY IT IS A SEPARATE FUNCTION AND NOT A CHECK INSIDE
    :func:`launch_command`. That is a pure string builder and takes no host, so
    it cannot know. Every caller must call this first; the module docstring's
    launch/discover/reap vocabulary now has a fourth word, refuse, and this is
    it.

    WHAT IT KEYS ON: ``has_bash is False``, DECLARED on the host class
    (``UnixHost``/``LocalHost``/``DockerContainerHost`` default ``True``,
    ``EmbeddedHost`` ``False``) and set ``False`` by the ``busybox`` os_profile.
    It is free -- no probe, no userland resolution, no connection -- and
    ``otto.host.os_profile``'s ``_register_builtin_os_profiles`` already
    documents ``has_bash`` as a gate on this exact mechanism, so this completes
    a partially-built defence rather than inventing one. Three alternatives,
    each wrong for its own reason:

    * NOT :attr:`~otto.host.userland.Userland.command_frame`. The same trap
      :func:`otto.host.session.refuse_if_typed_line_would_be_cut` documents:
      on a host that declares no frame it is a probe's answer, and reading it
      would drag a whole userland resolution -- up to ``_RESOLVE_BUDGET_S``, 30 seconds against a
      host that will not answer -- onto a decision the lab entry has already
      made.
    * NOT ``isinstance(frame, AshFrame)``. Right for the line-length gap and
      wrong here: the failure is the ABSENCE OF BASH, not the presence of ash.
      A dash-only host has no bash, cannot run this wrapper either, and
      refusing it is CORRECT rather than a false positive -- keying on ash
      would miss it.
    * NOT the profile name. ``has_bash`` is the fact; ``busybox`` is one thing
      that sets it, and a plain ``unix`` lab entry may set it directly.

    A host that declares NOTHING is not refused (the ``getattr`` default is
    ``True``). That is the same asymmetry
    :func:`~otto.host.userland.refuse_if_gapped` is built on, one level up:
    refusing a host otto has no declaration for would turn "we were not told"
    into "does not work", which is the expensive direction.
    Note the ``getattr`` here is deliberate, and not what
    :mod:`otto.tunnel.discovery` does: that module's receivers come from
    ``Lab.hosts``, typed as the :class:`~otto.host.host.Host` protocol, which
    names ``has_bash``, so it reads the attribute plainly. This function takes
    ``host: Any``, and wants the OPPOSITE default anyway -- there the
    conservative answer is to leave a host out of a scan, here it is to leave
    it out of the refusal.

    *attempted* is the caller's own one-line description of the launch, since
    only the caller knows what the daemon was for and what the operator can do
    instead. It decorates the message and changes no verdict.

    Raises:
        ~otto.host.errors.UnsupportedOnUserlandError: *host* declares
            ``has_bash=False`` and the ``daemon-launch`` record is
            ``measured-broken``. Never raised for any other declaration, and
            never while that record says anything else.
    """
    if getattr(host, "has_bash", True) is not False:
        return
    refuse_if_gapped(
        "daemon-launch",
        host=str(getattr(host, "id", "")),
        attempted=attempted,
    )


_ETIME_MAX_FIELDS = 3
_MIN_PS_FIELDS = 3


_PREFIX_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
"""Sentinel prefixes are spliced into a single-quoted grep BRE (see below), so
they are restricted to characters that are inert in BOTH contexts."""


PS_FAILED = "@ps-failed"
"""The line a failure-marking scan prints when its ``ps`` or its ``grep`` failed, so
found-nothing and could-not-look read differently. The tunnel and link checks'
sweeps print it."""


def ps_failed(output: str) -> bool:
    """Say whether a failure-marking listing's *output* is :data:`PS_FAILED`: it could not look.

    The one reading of the marker, for every sweep that prints it: nothing is
    known about such a host's processes, which is not the same as none running.
    """
    return PS_FAILED in [line.strip() for line in output.splitlines()]


_PS_FIELDS = "-eo pid= -eo etime= -eo args="
_GROUP_FIELDS = "-eo pid= -eo pgid= -eo stat= -eo args="


def ps_listing(*, mark_failure: bool, fields: str = _PS_FIELDS) -> str:
    """Build the one portable ``ps`` listing every scan pipes into its ``grep``: pid, age, argv.

    *fields* replaces those three for :func:`group_listing`.

    Each field is its own ``-eo`` flag rather than one comma-joined
    ``-eo pid=,etime=,args=`` (found via live-bed e2e against a centos:7
    container): procps-ng 3.3.10 silently mis-parses the comma-combined form
    (columns bleed into each other), while the separate-flag form produces
    identical output on modern procps (4.x) too. Formatted ``etime`` (not
    ``etimes``) keeps 2.6.32-era userland working.

    ``-ww`` first, then the same listing without it: procps cuts ``args`` to
    ``COLUMNS`` when stdout is a pipe, and to the pty width on a telnet
    console, which turns a long sentinel into an undecodable stub, so a daemon
    vanishes from list and reap. BusyBox ``ps`` rejects ``-w`` but never cuts,
    so it takes the second leg (measured on every pinned BusyBox build).
    Without that fallback a rejected flag would read as an empty, falsely clean
    scan.

    With *mark_failure*, a ``ps`` that fails both legs (a BusyBox built without
    its desktop options rejects the fields) prints :data:`PS_FAILED` instead of
    nothing, so a sweep can say it could not look.
    """
    marker = f" || echo {PS_FAILED}" if mark_failure else ""
    return f"{{ ps -ww {fields} 2>/dev/null || ps {fields} 2>/dev/null{marker}; }}"


def scan_end(*, mark_failure: bool) -> str:
    """Return what follows a scan's ``grep``, so that a scan with no match is not a failed command.

    ``grep`` exits 1 when nothing matched, and above that when it could not
    search at all. With *mark_failure* only the 1 passes for an empty scan,
    and any other status prints :data:`PS_FAILED`. Without it both read as
    nothing found.
    """
    return f"|| [ $? -eq 1 ] || echo {PS_FAILED}" if mark_failure else "|| true"


def ps_scan_command(prefix: str, *, mark_failure: bool = False) -> str:
    r"""Portable ``ps`` scan for daemons whose argv[0] starts with ``<prefix>:``.

    The listing is :func:`ps_listing`'s (see it for the fields and ``-ww``);
    :func:`scan_end` so a no-match grep (exit 1) is not a command failure.

    ``\grep`` (backslash-escaped) is load-bearing: sessions that run an
    interactive login shell (telnet terms) apply the distro alias
    ``grep='grep --color=auto'``, and with the session PTY as stdout the ANSI
    color codes it injects corrupt the sentinel tokens — the scan goes blind
    on exactly those hosts while ssh (non-interactive) stays clean (live-bed
    finding 2026-07-11). The backslash suppresses alias expansion in every
    POSIX shell and is a no-op where no alias exists.

    *prefix* must match ``[A-Za-z0-9][A-Za-z0-9-]*``: it lands inside a
    single-quoted grep BRE, where a quote would break the shell line, a regex
    metacharacter would change match semantics, and the ``|| true`` tail would
    mask the resulting grep failure as an empty (falsely clean) scan.

    With *mark_failure*, a ``ps`` or a ``grep`` that failed reads as :data:`PS_FAILED`
    rather than as nothing found, and the reader asks :func:`ps_failed`
    before it takes an empty answer for "none".

    Raises:
        ValueError: If *prefix* contains characters outside that safe set.
    """
    if not _PREFIX_RE.fullmatch(prefix):
        raise ValueError(
            f"daemon sentinel prefix {prefix!r} must match [A-Za-z0-9][A-Za-z0-9-]* — "
            "it is spliced into a single-quoted grep pattern"
        )
    pattern = f"' {prefix}:'"
    if mark_failure:
        pattern = f"-e {pattern} -e '^{PS_FAILED}$'"
    return (
        f"{ps_listing(mark_failure=mark_failure)} | \\grep -a {pattern} "
        f"{scan_end(mark_failure=mark_failure)}"
    )


def group_listing() -> str:
    """Build the listing of every process with its group and state: pid, pgid, stat, argv.

    A daemon started by :func:`launch_command` leads a process group of its
    own, and what it starts stays in that group. So this listing says which
    processes belong to a daemon and whether each one is running, stopped or
    gone. A ``ps`` that fails prints :data:`PS_FAILED`.
    """
    return ps_listing(mark_failure=True, fields=_GROUP_FIELDS)


@dataclass(frozen=True, slots=True)
class GroupMember:
    """One process of a :func:`group_listing`."""

    pid: int
    group: int
    stat: str
    """The state as ``ps`` prints it; its first letter is the state itself."""
    args: str

    @property
    def stopped(self) -> bool:
        """Whether the process is stopped, so that it runs nothing until it is continued."""
        return self.stat[:1] in ("T", "t")

    @property
    def gone(self) -> bool:
        """Whether the process has exited and only waits for its parent to collect it."""
        return self.stat[:1] in ("Z", "X")


_GROUP_FIELD_COUNT = 4


def parse_group_listing(output: str) -> dict[int, list[GroupMember]]:
    """Read a :func:`group_listing`: each process group's members, in the order listed.

    A process that has exited (:attr:`GroupMember.gone`) is included; the
    reader decides what it means. Ask :func:`ps_failed` first: a listing that
    failed parses as no group at all.
    """
    groups: dict[int, list[GroupMember]] = {}
    for line in output.splitlines():
        fields = line.split(maxsplit=_GROUP_FIELD_COUNT - 1)
        if len(fields) < _GROUP_FIELD_COUNT - 1:
            continue
        if not (fields[0].isdigit() and fields[1].isdigit()):
            continue
        args = fields[3].rstrip() if len(fields) == _GROUP_FIELD_COUNT else ""
        member = GroupMember(pid=int(fields[0]), group=int(fields[1]), stat=fields[2], args=args)
        groups.setdefault(member.group, []).append(member)
    return groups


def signal_groups_command(signal: Literal["STOP", "CONT", "KILL"], groups: Iterable[int]) -> str:
    """``kill -<signal> -- -<group> …`` line signalling every process of each group.

    ``kill`` exits 1 when one of several groups is gone, although it signalled
    the rest, so its status says nothing about any one group: read the
    :func:`group_listing` back instead.

    Raises:
        ValueError: If *groups* is empty (a usage error on the host), or holds
            a number below 2: ``-0`` and ``-1`` name the caller's own group
            and every process there is.
    """
    ordered = sorted(groups)
    if not ordered or ordered[0] <= 1:
        raise ValueError(f"signal_groups_command needs process groups above 1, got {ordered}")
    return f"kill -{signal} -- {' '.join(f'-{group}' for group in ordered)}"


def etime_seconds(text: str) -> int | None:
    """Procps ``etime`` (``[[DD-]HH:]MM:SS`` or bare ``SS``) → seconds, or ``None``.

    ``None`` means the text is not an ``etime`` this parser can read: a caller
    that must tell "just started" from "no idea" (a sweep deciding whether a
    leftover is old enough to remove) needs the difference that
    :func:`parse_etime`'s ``0`` hides.
    """
    try:
        days = 0
        if "-" in text:
            d, _, text = text.partition("-")
            days = int(d)
        parts = [int(p) for p in text.split(":")]
    except ValueError:
        return None
    if len(parts) > _ETIME_MAX_FIELDS or min(parts) < 0:
        return None
    while len(parts) < _ETIME_MAX_FIELDS:
        parts.insert(0, 0)
    h, m, s = parts
    return days * 86400 + h * 3600 + m * 60 + s


def parse_etime(text: str) -> int:
    """Procps ``etime`` (``[[DD-]HH:]MM:SS`` or bare ``SS``) → seconds.

    Returns ``0`` for anything unparseable rather than raising — one host
    emitting a malformed ``etime`` must not take down a whole scan. Use
    :func:`etime_seconds` to tell that ``0`` from a process that just started.
    """
    seconds = etime_seconds(text)
    return 0 if seconds is None else seconds


@dataclass(frozen=True, slots=True)
class DaemonProcess:
    """One sentinel-tagged daemon seen in a ps scan (token not yet decoded)."""

    pid: int
    age_seconds: int
    token: str
    age_known: bool = True
    """``False`` when ``ps`` printed an ``etime`` :func:`etime_seconds` could not
    read; ``age_seconds`` is then ``0``, which does not mean young."""


def parse_ps_output(output: str, prefix: str) -> list[DaemonProcess]:
    """Reconstruct tagged daemons from :func:`ps_scan_command` output.

    Domain modules decode each :attr:`DaemonProcess.token` with their own
    sentinel parser; anything undecodable is theirs to skip.
    """
    needle = f"{prefix}:"
    out: list[DaemonProcess] = []
    for line in output.splitlines():
        fields = line.split()
        if len(fields) < _MIN_PS_FIELDS or not fields[0].isdigit():
            continue
        token = next((w for w in fields[2:] if w.startswith(needle)), None)
        if token is None:
            continue
        age = etime_seconds(fields[1])
        out.append(
            DaemonProcess(
                pid=int(fields[0]),
                age_seconds=0 if age is None else age,
                token=token,
                age_known=age is not None,
            )
        )
    return out


def kill_command(pids: Iterable[int]) -> str:
    """``kill <sorted pids>`` line for reaping tagged daemons on one host.

    Raises:
        ValueError: If *pids* is empty — a bare ``kill`` is a usage error on
            the host, so an empty reap set must be handled by the caller.
    """
    sorted_pids = sorted(pids)
    if not sorted_pids:
        raise ValueError("kill_command needs at least one pid")
    return f"kill {' '.join(str(p) for p in sorted_pids)}"


KILL_SETTLE_S = 1.0
"""How long, on the wall clock, killed daemons get to exit before one still listed is a survivor.

A daemon exits promptly on SIGTERM, but a ``ps`` scan sent straight after the
``kill`` can still list it for a moment, and one scan alone would then call it
a survivor. :func:`rescan_until_exited` repeats the scan until nothing it was
waiting for is listed, or this deadline passes. Every reap that verifies its
kills goes through it: ``otto tunnel remove`` and the tunnel check's echoes."""

KILL_RESCAN_INTERVAL_S = 0.2
"""How often a host is scanned again while a killed daemon is still listed."""

clock = time.monotonic
"""The settle deadline reads this clock, so tests can move it with their own waits."""


async def sleep(seconds: float) -> None:
    """Every settle wait goes through here, so tests can make it instant."""
    import asyncio

    await asyncio.sleep(seconds)


_Scan = TypeVar("_Scan")


async def rescan_until_exited(
    scan: Callable[[], Awaitable[_Scan]], still_listed: Callable[[_Scan], bool]
) -> _Scan:
    """Run *scan* after a kill until *still_listed* is false for it, and return that last scan.

    It also stops once :data:`KILL_SETTLE_S` has passed, and what is still
    listed then survived its kill. A first scan that lists nothing waited for
    costs that one scan and no wait. *still_listed* returns false for a scan
    that could not list processes, so nothing waits on a host that cannot
    answer. The poll is :func:`otto.utils.wait_for_async`'s, on this
    module's :data:`clock` and :func:`sleep`.
    """
    from ..utils import WaitTimeoutError, wait_for_async

    last: list[_Scan] = []

    async def exited() -> bool:
        last[:] = [await scan()]
        return not still_listed(last[0])

    with contextlib.suppress(WaitTimeoutError):
        await wait_for_async(
            exited,
            KILL_SETTLE_S,
            interval=KILL_RESCAN_INTERVAL_S,
            on_timeout="killed processes still listed",
            clock=clock,
            sleep=sleep,
        )
    return last[0]


def enc(value: str | int | None) -> str:
    """Percent-encode one sentinel segment (``safe=""``); ``None`` → empty."""
    return quote(str(value), safe="") if value is not None else ""


def dec(segment: str) -> str:
    """Decode one percent-encoded sentinel segment."""
    return unquote(segment)


def encode_token(prefix: str, version: str, segments: Sequence[str]) -> str:
    """``<prefix>:<version>:<payload segments joined with ':'>``.

    *segments* are the payload only and must be FINAL strings (already
    percent-encoded as the domain codec requires) — framing never re-encodes,
    so a domain is free to double-encode a compound segment.
    """
    return ":".join((prefix, version, *segments))


def split_token(token: str, prefix: str, version: str, count: int) -> list[str] | None:
    """Split a wire token; ``None`` for non-matching / other-version / malformed.

    *count* is the expected PAYLOAD segment count (prefix and version are
    checked separately). Unknown versions parse to ``None``, never an error —
    the stability contract lets old parsers ignore newer wire formats.
    """
    parts = token.split(":")
    if len(parts) != count + 2 or parts[0] != prefix or parts[1] != version:
        return None
    return parts[2:]
