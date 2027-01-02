"""The dial tier: a TCP connect and a bounded banner read, from where the real path connects.

Direct hosts are dialed from the controller. A hopped host is dialed ON the
hop, over the hop's existing session, so the observation is made from the
same vantage the connect path uses. Banners decide the service; an open port
with no banner is open and unclassified, never folded into a timeout.
"""

import asyncio
import re
import shlex
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from ..connections import teardown_step
from ..shell_quote import bash_script, shell_operand
from ..userland import bounded_command, whole_seconds

if TYPE_CHECKING:
    from ...result import CommandResult
    from ..userland import Userland

_BANNER_BYTES = 256
HOP_DIAL_BASH = (
    'exec 3<>/dev/tcp/"$1"/"$2" && echo OTTO_STATE=open >&2 && { LC_ALL=C; '
    'for i in 1 2 3 4; do IFS= read -r -n1 -d "" b <&3 || break; '
    '[ -n "$b" ] && printf %s "$b" || printf "\\0"; done; '
    f"exec dd bs={_BANNER_BYTES - 4} count=1 <&3 2>/dev/null; }}"
)
"""The bash arm's script: connect, say so on stderr, then become the reader of the banner.

The address and port reach it as ``$1`` and ``$2``
(:func:`~otto.host.shell_quote.bash_script`), so a value from lab data is
never part of the script text. bash reads the first four bytes itself, one at
a time (an empty value is a NUL): they tell the service, and a greeting
can arrive in pieces. They are out before the limit ends bash, and no child
outlives it. ``dd`` then makes one read: a service greets and waits for the
client, so a reader that waits for more would sit out the whole limit.

:func:`hop_dial_script` puts one time cap on the connect and the read
together; only a port that sends fewer than five bytes or never answers
reaches it. The state and the exit status go to stderr, past the ``od`` that
prints the banner.
"""
HOP_DIAL_NC = "nc -z -w {t} {ip} {port}"
"""The applet fallback: ``nc -z`` is zero-I/O by construction, so no banner.

*ip* arrives quoted as one operand (:func:`~otto.host.shell_quote.shell_operand`).

Nothing here reads bytes, and the ``open (... no banner read)`` detail says so
rather than claiming a banner failed to arrive. Reading one would
cost a SECOND connect to the port (a BusyBox ``nc`` that is not in ``-z``
mode gives no separable exit status once it is in a pipeline), and a second
client on a port whose first verdict is already in hand is precisely what
the embedded sweep was corrected NOT to do.
"""
_CLOSED_BY_PEER = "open, closed by peer before any banner"
_RC = re.compile(r"^OTTO_RC=(\d+)$")
_TIMEOUT_RCS = {"124", "143", "271"}
"""``timeout``'s own status, then a ``TERM``'s as most shells report it, and as ksh93 does."""
_WATCHED = (
    "(n={n}; while [ $n -gt 0 ]; do sleep 1; kill -0 $$ || exit; n=$((n-1)); done; kill $$) "
    '</dev/null >/dev/null 2>&1 & exec "$@"'
)
"""The ``sh`` script that becomes its arguments, beside a watcher that ends them after *n* seconds.

The command stays in the terminal's foreground, where a Ctrl-C and a hang-up
reach it. The watcher looks once a second and is gone within one of the
command.
"""


@dataclass(frozen=True, slots=True)
class DialOutcome:
    """What one dial (direct or hop-side) found at one (ip, port).

    ``open``, ``closed``, ``timeout`` or ``not-checkable``, plus the banner, if any.
    """

    state: Literal["open", "closed", "timeout", "not-checkable"]
    service: str | None = None
    banner: str = ""
    detail: str = ""


def classify_banner(data: bytes) -> str | None:
    """``ssh`` / ``ftp`` / ``telnet`` from the first bytes a server sends, else ``None``."""
    if data.startswith(b"SSH-"):
        return "ssh"
    if data.startswith(b"220"):
        return "ftp"
    if data[:1] == b"\xff":
        return "telnet"
    return None


async def dial_direct(ip: str, port: int, *, timeout: float) -> DialOutcome:
    """Connect from the controller and read up to 256 banner bytes within *timeout*."""
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout)
    except ConnectionRefusedError:
        return DialOutcome(state="closed", detail="connection refused")
    except (TimeoutError, asyncio.TimeoutError):
        return DialOutcome(state="timeout", detail=f"no connect within {timeout:g}s")
    except OSError as exc:
        return DialOutcome(state="not-checkable", detail=f"{type(exc).__name__}: {exc}")
    reset = False
    eof = False
    try:
        data = await asyncio.wait_for(reader.read(_BANNER_BYTES), timeout)
        # An empty read is a clean EOF, not a silent service: the peer accepted
        # and then hung up (tcpwrappers, a single-client console refusing the
        # second client). Saying "no banner within Ns" about it reports a
        # timeout that did not happen.
        eof = not data
    except (TimeoutError, asyncio.TimeoutError):
        data = b""
    except OSError:
        # The port accepted the connection, so the dial itself succeeded — a
        # mid-read reset (sshd at MaxStartups, tcpwrappers, a busy embedded
        # stack) is honestly `open`, never an exception escaping the tier.
        data = b""
        reset = True
    finally:
        # Reads a banner to classify a port, not a console session: plain close, never a drain.
        with teardown_step("survey", "dial close"):
            writer.close()
    with teardown_step("survey", "dial wait_closed"):
        await writer.wait_closed()
    if not data:
        if reset:
            detail = "reset after connect"
        elif eof:
            detail = _CLOSED_BY_PEER
        else:
            detail = f"open, no banner within {timeout:g}s"
        return DialOutcome(state="open", detail=detail)
    text = data.decode("utf-8", "replace")
    detail = text.strip().splitlines()[0][:80] if text.strip() else ""
    return DialOutcome(state="open", service=classify_banner(data), banner=text, detail=detail)


def _bounded(command: str, seconds: int, timeout_style: "str | None") -> str:
    """:func:`bounded_command`, with a watcher where that gives no cap."""
    capped = bounded_command(command, seconds, timeout_style=timeout_style)
    if capped != command:
        return capped
    return f"sh -c {shlex.quote(_WATCHED.format(n=seconds))} _ {command}"


def hop_dial_script(
    ip: str, port: int, *, timeout: float, userland: "Userland | None"
) -> str | None:
    """Return the command the hop runs, or ``None`` when the hop offers no dial tool."""
    t = whole_seconds(timeout)
    style = None if userland is None else userland.timeout_style
    # `&& … || …` on both arms: the login shell may have `set -e` on, where a failing
    # command alone would end the line, and may hold any variable name read-only.
    # Every frame but ash dials with bash: a project's own frame over a bash shell
    # is declared under its own name.
    if userland is None or userland.command_frame != "ash":
        dial = _bounded(bash_script(HOP_DIAL_BASH, ip, str(port)), t, style)
        return (
            f"{{ {{ {dial} && echo OTTO_RC=0 >&2 || echo OTTO_RC=$? >&2; }}"
            " | od -An -v -tx1; } 2>&1"
        )
    if userland.has_applet(applet="nc") == "present":
        nc = HOP_DIAL_NC.format(t=t, ip=shell_operand(ip), port=port)
        return f"{_bounded(nc, t, style)} 2>&1 && echo OTTO_RC=0 || echo OTTO_RC=$?"
    return None


_HEX_BYTE_WIDTH = 2


def _is_hex_byte(word: str) -> bool:
    return len(word) == _HEX_BYTE_WIDTH and all(c in "0123456789abcdef" for c in word)


def _decode_hex(lines: list[str]) -> bytes:
    """Decode ``od -An -v -tx1`` lines: a banner line is ALL hex-pair words, or it is not one.

    Restricted per line (not scavenged word-by-word across the merged
    ``2>&1`` stream) so a stray two-character hex-looking token inside an
    unrelated stderr line — ``bash: ab cd: command not found`` — can never
    contribute banner bytes.
    """
    hexes: list[str] = []
    for line in lines:
        words = line.split()
        if words and all(_is_hex_byte(word) for word in words):
            hexes.extend(words)
    return bytes(int(h, 16) for h in hexes)


def _outcome_from_hop_output(text: str, hop_id: str, timeout: float) -> DialOutcome:
    """Classify the hop's raw stdout+rc-marker text into one :class:`DialOutcome`."""
    lines = [line.strip() for line in text.splitlines()]
    rc = ""
    for line in lines:
        rc_match = _RC.match(line)
        if rc_match:
            rc = rc_match.group(1)
            break
    body = [line for line in lines if not line.startswith("OTTO_")]
    if any(line == "OTTO_STATE=open" for line in lines):
        data = _decode_hex(body)
        banner = data.decode("utf-8", "replace")
        if data:
            detail = banner.strip().splitlines()[0][:80] if banner.strip() else ""
            if rc and rc != "0" and rc not in _TIMEOUT_RCS:  # a hop without `dd`, say
                detail += f" (hop {hop_id} could not read the rest, exit status {rc})"
        elif rc == "0":
            detail = _CLOSED_BY_PEER
        elif rc in _TIMEOUT_RCS:
            detail = f"open, no banner within {timeout:g}s"
        else:
            detail = f"open, but hop {hop_id} could not read a banner (exit status {rc or '?'})"
        service = classify_banner(data)
        return DialOutcome(state="open", service=service, banner=banner, detail=detail)
    if rc in _TIMEOUT_RCS:
        detail = f"no connect within {timeout:g}s (from hop {hop_id})"
        return DialOutcome(state="timeout", detail=detail)
    if rc == "0":
        return DialOutcome(state="open", detail=f"open (nc -z from hop {hop_id}, no banner read)")
    if "refused" in text.lower():
        return DialOutcome(state="closed", detail=f"connection refused (from hop {hop_id})")
    first = body[0] if body else f"rc {rc or '?'}"
    return DialOutcome(state="not-checkable", detail=f"hop {hop_id}: {first[:80]}")


async def dial_via_hop(
    run: "Callable[[str], Awaitable[CommandResult]]",
    hop_id: str,
    ip: str,
    port: int,
    *,
    timeout: float,
    userland: "Userland | None",
) -> DialOutcome:
    """Dial *ip*:*port* from the hop and classify what came back."""
    try:
        script = hop_dial_script(ip, port, timeout=timeout, userland=userland)
    except ValueError as exc:  # an address the nc arm refuses to pass as an operand
        return DialOutcome(state="not-checkable", detail=f"hop {hop_id}: {exc}")
    if script is None:
        return DialOutcome(state="not-checkable", detail=f"hop {hop_id} offers no dial tool")
    try:
        result = await run(script)
    # A hop that cannot even run the dial is not-checkable, with its reason.
    except Exception as exc:  # noqa: BLE001
        detail = f"hop {hop_id}: {type(exc).__name__}: {exc}"
        return DialOutcome(state="not-checkable", detail=detail)
    text = result.output
    return _outcome_from_hop_output(text, hop_id, whole_seconds(timeout))
