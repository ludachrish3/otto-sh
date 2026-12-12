"""Shared shell-liveness confirmation: prove a real shell is at its prompt.

One resend-until-deadline loop reused everywhere otto must confirm a shell is
responsive — the session readiness handshake, post-timeout recovery, and the
post-login-proxy-transition resync. Each caller supplies how to *render* a probe
and how to *recognize* its reply (delegated to the ``CommandFrame`` dialect),
plus the markers the probe carries; this module owns the timing (settle, then
resend the probe on a short interval until confirmed or an overall deadline passes)
and the rule that a probe is never logged (:data:`PROBE_LOG`).

It lives below both ``session.py`` and ``login_proxy.py`` (``session.py`` imports
``login_proxy``, so this cannot live in ``session.py`` without a cycle) and
depends only on ``command_frame``, the log mode + asyncio.
"""

import asyncio
import contextlib
import re
from collections.abc import Awaitable, Callable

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


async def confirm_live(
    send: Callable[[str], Awaitable[None]],
    expect: Callable[[re.Pattern[str], float], Awaitable[str]],
    render: Callable[[SessionMarkers], str],
    pattern: Callable[[SessionMarkers], re.Pattern[str]],
    markers: SessionMarkers,
    *,
    settle: float,
    probe_timeout: float,
    deadline: float,
) -> bool:
    """Prove a real shell is at its prompt by probing until confirmed or timed out.

    Sleeps ``settle`` (absorbing any transition tty-flush), then repeatedly
    sends ``render(markers)`` and waits up to ``min(probe_timeout, remaining)``
    for ``pattern(markers)`` to match. Returns ``True`` on the first match,
    ``False`` if ``deadline`` elapses first. A per-probe timeout is swallowed
    and retried; other read errors propagate.

    Every resend carries the SAME *markers*, so the answer to any send
    confirms. A probe that is not lost but slow -- a shell on a starved CPU
    that needs longer than *probe_timeout* to run it -- answers after its
    window, and a resend that waited only for its own fresh marker would
    read past that answer; when every probe takes longer than the interval,
    the shell falls further behind with each resend and no wait ever sees
    its own answer in time (#1904). A probe lost to a tty flush prints
    nothing, so sharing the marker costs the resend nothing.
    """
    await asyncio.sleep(settle)
    loop = asyncio.get_running_loop()
    stop = loop.time() + deadline
    probe = render(markers)
    answer = pattern(markers)
    while loop.time() < stop:
        await send(probe)
        remaining = stop - loop.time()
        if remaining <= 0:
            break
        with contextlib.suppress(TimeoutError, asyncio.TimeoutError):
            await expect(answer, min(probe_timeout, remaining))
            return True
    return False
