"""One batched probe per host: what a check needs to know before it tests anything.

Every line the probe prints is ``key=value``; the parser keeps what it
recognises and ignores the rest, so a chatty login banner cannot break it.
Tool presence uses the same ``command -v`` idiom as userland detection
(``otto.host.userland``), and a tool whose resolved path is a BusyBox
multi-call binary is recorded as such, because BusyBox ``tc`` and ``ping``
are different programs from their GNU namesakes.
"""

import re
import shlex
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from ..host.daemon import user_unit_command
from ..host.errors import (
    UnsupportedOnUserlandError,
    exec_or_raise,
    exec_or_unreachable,
    root_run,
    root_run_or_unreachable,
)
from ..host.identity import is_root
from ..host.survey import own_commands as _own_commands
from ..result import CommandResult
from .errors import CheckCommandFailedError, CheckHostUnreachableError

CHECK_HOST_TIMEOUT = 30.0
LINK_TOOLS = _own_commands.LINK_TOOLS
LINK_VERSIONS = {"iproute2": "tc -V 2>&1 | head -n1"}

TUNNEL_TOOLS = _own_commands.TUNNEL_TOOLS
"""Tools the tunnel check's probes run on a hop; socat plays every role (spec §5.1).

The list is the one ``otto.host.survey.own_commands`` defines, where the
survey builds its list of every utility otto's own commands run from it."""

TUNNEL_VERSIONS = {
    "socat": "socat -V 2>/dev/null | grep 'socat version' | head -n1",
    "bash": "bash -c 'echo $BASH_VERSION' 2>/dev/null",
    "epochrealtime": "bash -c 'echo ${EPOCHREALTIME:+yes}' 2>/dev/null",
    "launcher": (
        f"if command -v systemd-run >/dev/null 2>&1 && {user_unit_command('true')}"
        " >/dev/null 2>&1; then echo systemd-run; else echo setsid; fi"
    ),
}
"""One single-line fact each. ``launcher`` asks the same question as
:func:`otto.host.daemon.launch_command`'s branch, without enabling linger."""

_IPROUTE2_RE = re.compile(r"iproute2-((?:ss\d{6})|(?:\d+(?:\.\d+)*))")
_SOCAT_RE = re.compile(r"socat version (\S+)")
_BASH_RE = re.compile(r"^(\d+(?:\.\d+)+)")
"""``$BASH_VERSION``'s dotted release: ``5.2.21(1)-release`` is ``5.2.21``. The patch
level and ``-release`` tag only widen the facts line; the proven range keys on the
dotted part anyway."""
_EXTRACTORS = {"iproute2": _IPROUTE2_RE, "socat": _SOCAT_RE, "bash": _BASH_RE}


@dataclass(frozen=True)
class HostFingerprint:
    """What one host is, as far as a check is concerned."""

    host_id: str
    address: str
    kernel: str | None
    isa: str | None
    userland: str
    user: str | None
    privileged: bool
    """Whether otto can run commands as root here. The read-only probe only
    knows a root login; :func:`~otto.check.fingerprint.probe_elevation` asks
    otto's own elevation and the check records its answer here."""
    netns: bool
    netem_module: bool | None
    """``True`` loaded, built in or installed; ``False`` when ``modinfo`` says
    the module does not exist; ``None`` when the host cannot tell."""
    tools: dict[str, bool]
    versions: dict[str, str | None]
    raw: str


async def check_exec(host: Any, cmd: str) -> CommandResult:
    """Run read-only *cmd* on *host*; a down host or failed read raises host-named."""
    return await exec_or_raise(
        host,
        cmd,
        timeout=CHECK_HOST_TIMEOUT,
        unreachable=CheckHostUnreachableError,
        failed=CheckCommandFailedError,
    )


def one_command(cmd: str) -> str:
    """Wrap shell *cmd* as ``sh -c <cmd>``: one word an elevation prefix cannot split.

    Otto elevates by prefixing (``SUDO_PROMPT='…' sudo -S <cmd>``), which only covers a
    single simple command. Anything else a check sends — a ``for`` loop, a
    ``;`` list, a pipe, a redirection, a trailing ``&`` — would otherwise be
    split by the login shell: a syntax error, the tail run unelevated, or the
    redirections applied to ``sudo`` itself (so ``sudo -S`` reads its password
    from ``/dev/null``). ``sh`` may be dash or BusyBox ash, so a command that
    needs bash features carries its own ``bash -c`` layer inside.
    """
    return f"sh -c {shlex.quote(cmd)}"


async def check_read(host: Any, cmd: str) -> CommandResult:
    """Run read-only *cmd* on *host*; a failed command is RETURNED, not raised.

    For the reads inside a check whose failure is a row's verdict rather
    than the end of the run. Only a down host or a timed-out command raises
    :class:`~otto.check.errors.CheckHostUnreachableError`, host-named
    (:func:`~otto.host.errors.exec_or_unreachable`).
    """
    return await exec_or_unreachable(
        host, cmd, timeout=CHECK_HOST_TIMEOUT, unreachable=CheckHostUnreachableError
    )


async def _wrapped(
    runner: Callable[..., Awaitable[CommandResult]], host: Any, cmd: str, timeout: float
) -> CommandResult:
    """Run privileged *cmd* with *runner* as :func:`one_command`, an error naming *cmd* itself.

    The one spelling of how a check hands its compound probes to the host
    layer's root runners (:func:`~otto.host.errors.root_run` and
    :func:`~otto.host.errors.root_run_or_unreachable`).
    """
    return await runner(
        host, one_command(cmd), timeout=timeout, unreachable=CheckHostUnreachableError, named=cmd
    )


async def _elevated(host: Any, cmd: str, timeout: float) -> CommandResult:
    """Run privileged *cmd* on *host* as :func:`one_command`; a timeout is returned.

    :func:`~otto.host.errors.root_run`, as :func:`check_root_run` uses it.

    Only a transport failure raises
    :class:`~otto.check.errors.CheckHostUnreachableError`, host-named.
    """
    return await _wrapped(root_run, host, cmd, timeout)


async def check_root_run(
    host: Any, cmd: str, *, timeout: float = CHECK_HOST_TIMEOUT
) -> CommandResult:
    """Run a privileged *cmd* on *host*, sudo'd unless already root.

    :func:`~otto.host.errors.root_run_or_unreachable` with *cmd* as
    :func:`one_command` — a check's privileged commands are compound scripts,
    and wrapped sudo'd or not, so the root and the sudo paths run exactly the
    same shell text. An error still names *cmd* itself.

    Unlike :func:`~otto.check.check_exec`, this NEVER raises on a non-ok result: a
    rejected ``tc`` command is a verdict the caller judges, not a transport
    failure. Only a down host or a command still running after *timeout*
    raises :class:`~otto.check.errors.CheckHostUnreachableError`, host-named.
    """
    return await _wrapped(root_run_or_unreachable, host, cmd, timeout)


def _netem_probe(sys_root: str = "/sys", lib_root: str = "/lib") -> str:
    """Build the ``netem=1|0|?`` probe; the roots are parameters only so tests can fake them.

    ``1``: loaded, built in (``modules.builtin``) or installed (``modinfo``).
    ``0`` only where a module tree exists for the module to be missing from
    and ``modinfo`` searched it. A kernel with no tree (monolithic, custom) or
    a host without ``modinfo`` gives ``?``: otto cannot tell.
    """
    tree = f"{lib_root}/modules/$(uname -r)"
    return (
        f"if [ -d {sys_root}/module/sch_netem ] || "
        f'grep -qs sch_netem "{tree}/modules.builtin" || '
        "modinfo sch_netem >/dev/null 2>&1; then echo netem=1; "
        f'elif [ -d "{tree}" ] && command -v modinfo >/dev/null 2>&1; then echo netem=0; '
        "else echo netem=?; fi"
    )


def fingerprint_command(tools: list[str], versions: dict[str, str]) -> str:
    """Build the single batched shell command behind :func:`probe_fingerprint`."""
    names = " ".join(tools)
    parts = [
        'echo "kernel=$(uname -r)"',
        'echo "isa=$(uname -m)"',
        'echo "user=$(id -un 2>/dev/null)"',
        (
            f'for t in {names}; do p=$(command -v "$t" 2>/dev/null); '
            'if [ -n "$p" ]; then echo "tool:$t=1"; '
            'case "$(readlink -f "$p" 2>/dev/null)" in *busybox*) echo "busybox:$t=1";; esac; '
            'else echo "tool:$t=0"; fi; done'
        ),
        "ip netns list >/dev/null 2>&1 && echo netns=1 || echo netns=0",
        _netem_probe(),
    ]
    parts += [f'echo "ver:{name}=$({cmd})"' for name, cmd in versions.items()]
    return "; ".join(parts)


def _extract_version(component: str, raw: str) -> str | None:
    pattern = _EXTRACTORS.get(component)
    if pattern is None:
        return raw.strip() or None
    match = pattern.search(raw)
    return match.group(1) if match else None


def parse_fingerprint(host_id: str, address: str, output: str) -> HostFingerprint:
    """Parse :func:`fingerprint_command` output; unknown lines are ignored."""
    fields: dict[str, str] = {}
    tools: dict[str, bool] = {}
    busybox: set[str] = set()
    versions: dict[str, str | None] = {}
    for line in output.splitlines():
        key, sep, value = line.partition("=")
        if not sep:
            continue
        if key.startswith("tool:") and value in ("0", "1"):
            tools[key[5:]] = value == "1"
        elif key.startswith("busybox:") and value == "1":
            busybox.add(key[8:])
        elif key.startswith("ver:"):
            versions[key[4:]] = _extract_version(key[4:], value)
        elif key in ("kernel", "isa", "user", "netns", "netem"):
            fields[key] = value.strip()
    present = [t for t, ok in tools.items() if ok]
    if busybox:
        userland = "busybox"
    elif present:
        userland = "gnu"
    else:
        userland = "unknown"
    user = fields.get("user") or None
    return HostFingerprint(
        host_id=host_id,
        address=address,
        kernel=fields.get("kernel") or None,
        isa=fields.get("isa") or None,
        userland=userland,
        user=user,
        privileged=is_root(user or ""),
        netns=fields.get("netns") == "1",
        netem_module={"1": True, "0": False}.get(fields.get("netem", "?")),
        tools=tools,
        versions=versions,
        raw=output,
    )


ELEVATION_PROBE = "id -u"
"""What :func:`probe_elevation` runs through otto's own elevation: root prints ``0``."""

ELEVATION_TIMEOUT_S = 8.0
"""How long :func:`probe_elevation` waits for ``id -u``: a root shell answers at once."""

CREDS_DOCS = (
    "https://otto-sh.readthedocs.io/en/stable/configuration/lab/host-fields.html#common-optional"
)


@dataclass(frozen=True)
class Elevation:
    """Whether otto could become root on one host, and what it saw trying."""

    ok: bool
    command: str
    output: str | None
    hint: str | None = None
    """Why it failed, when otto can tell more than the output says."""


async def probe_elevation(host: Any) -> Elevation:
    """Ask *host* whether otto can run commands as root, the way every check command runs.

    :func:`check_root_run` elevates through the host's own mechanism (``sudo``
    or ``su``, answering a password prompt from the lab's credentials), so a
    sudo that asks for a password counts, and so does a BusyBox host with only
    ``su``. A host whose userland offers neither is not root either.

    The probe waits only :data:`ELEVATION_TIMEOUT_S`: a prompt the lab has no
    password for never answers, and that host is not root, not unreachable.
    A host that drops the connection still raises
    :class:`~otto.check.errors.CheckHostUnreachableError`.
    """
    try:
        result = await _elevated(host, ELEVATION_PROBE, ELEVATION_TIMEOUT_S)
    except (UnsupportedOnUserlandError, NotImplementedError) as e:
        return Elevation(False, ELEVATION_PROBE, str(e))
    output = result.output.strip()
    if result.timed_out:
        # The host answered the session but not the command: sudo or su is
        # sitting at a password prompt otto had no password to answer. The
        # session interrupts it (Ctrl-C) when the run times out.
        return Elevation(
            False,
            ELEVATION_PROBE,
            output or None,
            hint=(
                f"`{ELEVATION_PROBE}` got no answer within {ELEVATION_TIMEOUT_S:g} s — sudo "
                "or su is likely waiting for a password the lab does not declare; declare it "
                f"in the host's creds (see {CREDS_DOCS})"
            ),
        )
    last = output.splitlines()[-1].strip() if output else ""
    return Elevation(result.is_ok and last == "0", ELEVATION_PROBE, output or None)


async def probe_fingerprint(
    host: Any, *, tools: list[str], versions: dict[str, str]
) -> HostFingerprint:
    """Fingerprint *host* with one batched read-only command."""
    result = await check_exec(host, fingerprint_command(tools, versions))
    return parse_fingerprint(host.id, getattr(host, "ip", ""), result.output)
