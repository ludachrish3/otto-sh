"""Shared shell-liveness confirmation: prove a real shell is at its prompt.

One resend-until-deadline loop reused everywhere otto must confirm a shell is
responsive — the session readiness handshake, post-timeout recovery, and the
post-login-proxy-transition resync. Each caller supplies how to *render* a probe
and how to *recognize* its reply (delegated to the ``CommandFrame`` dialect),
plus a per-probe marker source; this module owns the timing (settle, then
resend a probe until confirmed or an overall deadline passes, never more
unanswered probes than the terminal's input queue holds) and the rule that a
probe is never logged (:data:`PROBE_LOG`).

It lives below both ``session.py`` and ``login_proxy.py`` (``session.py`` imports
``login_proxy``, so this cannot live in ``session.py`` without a cycle) and
depends only on ``command_frame``, the log mode + asyncio.
"""

import asyncio
import enum
import re
import uuid
from collections.abc import Awaitable, Callable

from typing_extensions import final

from ..logger.mode import LogMode
from .command_frame import SessionMarkers

PROBE_LOG = LogMode.NEVER
"""The log mode of a liveness probe and of what is read while waiting for its reply.

A probe and its reply carry otto's frame markers, which a person must not
see at INFO or above, nor in a command's output records (#1888). DEBUG
diagnostics of the handshake may still show them. The handshake and the
post-timeout recovery write their probes straight to the transport, which
logs nothing; a login-proxy resync sends through a handle that logs
(``ProxyIO``), so it passes this mode to that handle's ``send`` and
``expect``. One decision, both paths: a probe is unlogged.
"""


SESSION_ID_LEN = 12
"""Hex characters of a ``uuid4`` that make a marker id, and so the length of every marker.

A session's own id and a probe's own id are both this long. The session's
line-length guard sizes otto's framing before any session exists by rendering
against a synthetic marker set of exactly this shape."""


def new_session_id() -> str:
    """Return a new marker id: :data:`SESSION_ID_LEN` hex characters of a ``uuid4``."""
    return uuid.uuid4().hex[:SESSION_ID_LEN]


def probe_markers() -> SessionMarkers:
    """Return a marker set of its own, for one probe: no other probe's answer can match it."""
    return SessionMarkers.for_session(session_id=new_session_id())


@final
class Liveness(enum.Enum):
    """What :func:`confirm_live` learned of the shell, and of the line it left."""

    DEAD = "dead"
    """No probe was answered before the deadline."""

    CLEAN = "clean"
    """The shell answered, and every answer to otto's probes was read off the line."""

    UNSETTLED = "unsettled"
    """The shell answered, but an answer to an earlier probe may still be on the line.

    The closing probe that would have read the earlier answers off the line
    had no time left to be sent, or was not answered before the deadline.
    The next reader would be handed them, so no caller hands such a line to
    a reader: the handshake fails the open, a recovery retires the session,
    and a login proxy's resync raises."""


INPUT_QUEUE_BYTES = 4095
"""What a Linux terminal's input queue holds of lines not yet read (N_TTY's 4096, less one).

The probes :func:`confirm_live` has sent without an answer may all still be in
that queue, waiting for a shell that is not reading. Together they are kept
within it: a probe that reached a full queue would be cut where the queue ends,
and a probe cut inside a compound command leaves the shell at a continuation
prompt, where every later line, the closing probe included, is read as more of
that command."""


_WAIT_GROWTH = 4
"""The most a wait for an unanswered probe may grow by: this many times the wait before it."""


class ProbeAgain(asyncio.TimeoutError):
    """Raised by a caller's read to say the shell took what was sent as something else.

    A login prompt that read the waiting probes as its answer is the case. The
    probes sent so far are no longer waiting in the input queue, so
    :func:`confirm_live` counts none of them and sends a new one at once.
    """


async def confirm_live(
    send: Callable[[str], Awaitable[None]],
    expect: Callable[[re.Pattern[str], float], Awaitable[str]],
    render: Callable[[SessionMarkers], str],
    pattern: Callable[[SessionMarkers], re.Pattern[str]],
    new_markers: Callable[[], SessionMarkers],
    *,
    settle: float,
    probe_timeout: float,
    deadline: float,
) -> Liveness:
    """Prove a real shell is at its prompt by probing until confirmed or timed out.

    Sleeps ``settle`` (absorbing any transition tty-flush), then repeatedly takes
    markers from ``new_markers``, sends ``render(markers)``, and waits for
    ``pattern(markers)`` to match, at first for ``probe_timeout``. Returns
    :attr:`Liveness.DEAD` if ``deadline`` elapses first. Every read is bounded
    by the same stop time, and the time a read may take is what is left after
    its send; a send itself is not bounded. A per-probe timeout is swallowed
    and the probe sent again while it fits (below); other read errors propagate.

    The probes sent and not yet answered stay within :data:`INPUT_QUEUE_BYTES`
    together, and the first probe is sent whatever its length. The first is
    waited for ``probe_timeout``. From the second on, the probes that still
    fit are spread evenly over what is left of the deadline, never closer
    than ``probe_timeout`` and each wait at most four times the one before.
    Probes short enough to fit at that interval keep it to the end. A long
    one (a session's handshake line) is sent a few times: the early ones
    close together, for a shell that only lost the first, and the last
    seconds later, for a shell that discards its input that long (a login
    that flushes the line when the shell starts). A longer deadline moves
    the later ones later, as far as the growth of the waits allows. Once no
    probe fits, none is sent and the last one's answer is waited for until
    the deadline. A read that raises :class:`ProbeAgain` says what was sent
    is gone: the count and the wait start over.

    A shell slower than ``probe_timeout`` is not deaf: it answers every probe
    it was sent. When the probe that matched carried the same markers as an
    earlier probe of this call, the match may be an earlier probe's answer,
    and the later answers are still to come. Then one closing probe follows,
    carrying markers of its own (:func:`probe_markers`), and the line is read
    up to its answer within what is left of ``deadline``. A shell runs its
    input in order, so every earlier answer comes before the closing one and
    that read takes it: the result is :attr:`Liveness.CLEAN`. If no time is
    left to send the closing probe, or its answer does not come before the
    deadline, or its send raises a timeout, the result is :attr:`Liveness.UNSETTLED`:
    the shell answered, and earlier answers may still be on the line. A caller whose probes each
    carry fresh markers never needs the closing probe, since the read that
    matched the last probe has read past every earlier answer; nor does a
    probe answered the first time.
    """
    await asyncio.sleep(settle)
    loop = asyncio.get_running_loop()
    stop = loop.time() + deadline
    sent: list[SessionMarkers] = []
    unanswered = 0
    wait = probe_timeout
    while loop.time() < stop:
        markers = new_markers()
        probe = render(markers)
        size = len(probe.encode())
        fits = not unanswered or unanswered + size <= INPUT_QUEUE_BYTES
        if fits:
            repeated = markers in sent
            sent.append(markers)
            unanswered += size
            await send(probe)
        else:
            markers = sent[-1]
            repeated = sent.count(markers) > 1
        remaining = stop - loop.time()
        if remaining <= 0:
            break
        try:
            await expect(pattern(markers), min(wait, remaining) if fits else remaining)
        except ProbeAgain:
            unanswered = 0
            wait = probe_timeout
            continue
        except (TimeoutError, asyncio.TimeoutError):
            if fits:
                # The wait after the NEXT probe: the probes that will still fit
                # after it, spread over what is left of the deadline, and at
                # most _WAIT_GROWTH times this one.
                later = max(0, (INPUT_QUEUE_BYTES - unanswered) // max(size, 1) - 1)
                share = (stop - loop.time()) / (later + 1)
                wait = max(probe_timeout, min(_WAIT_GROWTH * wait, share))
            continue
        if not repeated:
            return Liveness.CLEAN
        return await _take_later_answers(send, expect, render, pattern, stop)
    return Liveness.DEAD


async def _take_later_answers(
    send: Callable[[str], Awaitable[None]],
    expect: Callable[[re.Pattern[str], float], Awaitable[str]],
    render: Callable[[SessionMarkers], str],
    pattern: Callable[[SessionMarkers], re.Pattern[str]],
    stop: float,
) -> Liveness:
    """Send one closing probe and read up to its answer, by the loop time *stop*.

    Its timeouts are its own: a shell that has answered is never probed
    again as if it had not.
    """
    loop = asyncio.get_running_loop()
    if stop - loop.time() <= 0:
        return Liveness.UNSETTLED
    closing = probe_markers()
    try:
        await send(render(closing))
        remaining = stop - loop.time()
        if remaining <= 0:
            return Liveness.UNSETTLED
        await expect(pattern(closing), remaining)
    except (TimeoutError, asyncio.TimeoutError):
        return Liveness.UNSETTLED
    return Liveness.CLEAN
