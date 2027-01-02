"""Login proxies: registered multi-step user-switch sequences.

A cred entry may declare that its login cannot be reached by direct
authentication: to *become* it, otto authenticates (or starts) as another
account (``via``) and replays the named proxy's send/expect steps. Proxies
are async callables registered by libraries from ``init`` modules via
:func:`register_login_proxy`, mirroring the term/transfer registries. The
built-in ``"su"`` proxy is the default user-switch mechanism (it replaces
the old hardcoded su-switch helper that ``switch_user``/``as_user`` used to
call directly).
"""

import asyncio
import contextlib
import re
import shlex
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Protocol, TypeVar, runtime_checkable

from pydantic import SecretStr
from typing_extensions import final

from ..errors import OttoError
from ..logger.mode import LogMode
from ..models.base import Cred, cred_identity
from ..registry import Registry, registration_boundary
from .command_frame import (
    RECOVER_SUFFIX,
    BashFrame,
    SessionMarkers,
    WorkShellLines,
    led,
    whole_line_echo,
)
from .identity import ROOT_LOGIN, is_root
from .options import DEFAULT_COMMAND_TIMEOUT
from .secret_wire import scrubbed, settle_before_password
from .shell_liveness import PROBE_LOG, Liveness, ProbeAgain, confirm_live, probe_markers
from .terminal_mapping import establish_exec_state

if TYPE_CHECKING:
    from .session import ShellSession

__all__ = [
    "LOGIN_PROXIES",
    "Cred",
    "ProxyContext",
    "ProxyIO",
    "register_login_proxy",
    "resolve_chain",
]


@runtime_checkable
class ProxyIO(Protocol):
    """Minimal I/O handle a proxy drives.

    Satisfied by hosts, ``HostSession`` instances, the raw-session adapter
    used at session establishment, and the interact bridge adapter.
    """

    async def send(self, text: str | SecretStr, *, log: LogMode = LogMode.NORMAL) -> None:
        """Send text to the proxy IO.

        A ``SecretStr`` is a password answering a prompt: sent as its value
        and a newline, and unwrapped only inside the transport's write.
        """
        ...

    async def expect(
        self,
        pattern: str | re.Pattern[str],
        *,
        timeout: float = DEFAULT_COMMAND_TIMEOUT,
        log: LogMode = LogMode.NORMAL,
    ) -> str:
        """Expect a pattern and return the matched output, logging the read under *log*."""
        ...


@final
@dataclass(frozen=True)
class ProxyContext:
    """Everything a proxy step may need.

    Deliberately NOT the host object — running commands mid-proxy on the
    session being established deadlocks.
    """

    target: Cred
    via: Cred
    host_id: str


LoginProxyFn = Callable[[ProxyIO, ProxyContext], Awaitable[None]]
"""An async callable that drives one proxy's steps: ``async def proxy(io, ctx)``."""


@dataclass(frozen=True)
class LoginProxy:
    """A registered proxy: the steps, an optional reversal, an optional prompt."""

    fn: LoginProxyFn
    undo: LoginProxyFn | None = None

    prompt: str | None = None
    """Credential prompt this proxy's mechanism may raise, or None.

    OPT-IN, and that is a safety property rather than a preference. Declaring
    a prompt authorizes the engine to type this cred's password at whatever
    matches it during the post-hop resync (``_resync_shell``). A proxy
    that answers its own prompt must NOT declare one: the prompt text it
    already consumed would still be sitting in the buffer, the engine would
    answer it a second time, and by then ``su`` has moved on — so the password
    would be typed into the new shell AS A COMMAND, landing in its history and
    in ``ps``. Silence is therefore the default, and the built-in ``"su"``
    proxy (which deliberately does not answer for itself) is what opts in.
    """


class LoginProxyError(OttoError, ConnectionError):
    """A proxy step failed or a chain could not be resolved."""


LOGIN_PROXIES: "Registry[LoginProxy]" = Registry(
    "login proxy",
    entry=LoginProxy,
    register_hint="otto.register_login_proxy()",
)
"""The login proxies a host's login chain can name, keyed by proxy name."""


@registration_boundary
def register_login_proxy(
    name: str,
    fn: LoginProxyFn,
    *,
    undo: LoginProxyFn | None = None,
    prompt: str | None = None,
    overwrite: bool = False,
) -> None:
    """Register a login proxy under *name* (see :data:`LoginProxyFn`).

    *undo* reverses the steps for ``as_user`` restore; None means the
    default reversal (send ``exit``), correct for any su/sudo-style nested
    shell.

    *prompt* declares a credential prompt the engine may answer on this
    proxy's behalf, and defaults to None — see :attr:`LoginProxy.prompt` for
    why not declaring one is the safe default, and why a proxy that answers
    its own prompt must leave this unset.
    """
    LOGIN_PROXIES.register(name=name, entry=LoginProxy(fn, undo, prompt), overwrite=overwrite)


# How `su` spells the prompt it asks for credentials at. Not locale-
# independent, and there is no `su` flag that would make it so — sudo's `-p`
# has no counterpart — so both capitals are matched and nothing more. Shared
# with `otto.host.privilege.PosixPrivilege._elevate`, which auto-answers the
# same prompt through the expect channel when a host's resolved elevation is
# `su`: one fact, one spelling, so the interactive switch and the one-shot
# elevation cannot drift apart.
_SU_PROMPT = r"[Pp]assword:"


def _may_challenge(hop: Cred, via: Cred) -> bool:
    """Whether *hop* can raise a credential prompt when reached from *via*.

    Whether ``su`` challenges is a property of WHO IS ASKING, not of the cred:
    root is not authenticated (``pam_rootok`` on util-linux, an explicit
    ``getuid() != 0`` guard in BusyBox's applet), everyone else is. otto knows
    which case it is in without watching for anything, because the previous
    hop's resync ASSERTED the identity it left the shell in -- so the answer is
    already in hand and costs no clock -- when it is known at all: an
    unidentified caller is NOT assumed to be root (see the guard below).

    That matters because the watch is not free. A hop that waits out
    ``_PROMPT_WATCH`` for a prompt that never comes pays the whole of it, about
    five seconds; skipping it where none can come saves that on every
    root-to-service-account switch, while the challenged path is unchanged,
    since a real prompt ends the watch in milliseconds.

    Returning False also DISARMS answering for that hop rather than merely
    skipping the wait, and that is the safety half. If this prediction is ever
    wrong -- a host whose PAM stack drops ``pam_rootok`` -- otto must not type a
    password at a shell whose state it has mispredicted: by then ``su`` may have
    flushed the probe and moved on, and the password would land in the parent
    shell as a command, in its history and in ``ps``. So a wrong prediction
    surfaces as the resync's identity error, which is loud, safe and carries the
    override. Set ``params={"expect_prompt": True}`` on the cred to force the
    watch back on for such a host.
    """
    forced = hop.params.get("expect_prompt")
    if forced is not None:
        return bool(forced)
    # POSITIVE identification of root only. An empty via login means otto does
    # not know who it is (a session whose identity was never established), and
    # `via.login or ROOT_LOGIN` would quietly read that as "we are root" -- the
    # unsafe direction, since it disarms answering for a hop that may well be
    # challenged. Unknown therefore falls through to True, which costs the
    # watch and nothing else.
    return not is_root(via.login)


async def _su_proxy(io: ProxyIO, ctx: ProxyContext) -> None:
    """Built-in single-step ``su`` exchange (the pre-proxy default).

    Sends the LOGIN-SHELL form, ``su - <login>``. A proxy exists to *become*
    an account, and the accounts that need one are service accounts whose
    whole reason for existing is their own environment: ``su`` without ``-``
    hands them the caller's ``PATH``, ``HOME`` and ``USER`` and never sources
    their profile, so the target's own tooling is frequently not on ``PATH``
    at all.

    Spelled ``-``, never ``-l``, and that is a PORTABILITY choice rather than
    a stylistic one. The oldest BusyBox otto keeps a conformance artifact for
    (1.16.1) documents ``su [OPTIONS] [-] [USERNAME]`` and does not offer
    ``-l`` at all; every later BusyBox and util-linux accept both spellings,
    so ``-`` is the only one that reaches all of them. BusyBox is what makes
    that matter: such a userland frequently has no ``sudo`` for otto to fall
    back on (see :attr:`~otto.host.userland.Userland.elevation`).

    Two consequences worth naming, because they are real behavior and not
    side effects: the new shell starts in the TARGET's home directory rather
    than the caller's cwd, and the environment is reset rather than
    inherited. A cred that needs the old inheriting form sets
    ``params={"login_shell": False}`` (see :attr:`Cred.params`) rather than
    registering a whole custom proxy — the one knob this proxy interprets.

    Not changed by any of that: the password prompt (``su`` asks the same way
    either way, see :data:`_SU_PROMPT`), the target's shell (both forms run
    the account's passwd shell, so a restricted-shell target still needs a
    custom proxy), and the default ``exit`` undo, which leaves a login shell
    exactly as it leaves a non-login one.

    **This function does not wait for the password prompt, and that is the
    point.** Whether ``su`` challenges is a property of WHO IS ASKING, not of
    the cred: the same ``mysql`` entry prompts when reached from an
    unprivileged account and stays silent when reached from ``root``, and a
    cred cannot know which hop it is on. A proxy that waited whenever a
    password was configured would therefore stall every switch the host was
    willing to perform for free — which it did, for the whole of a command
    timeout, before this was moved.

    So the prompt is answered where otto is already listening:
    ``_resync_shell``, which every hop runs anyway, watches for it before
    its first probe and recognizes it in every probe after that. The password
    is sent only when it is wanted, sent exactly once when it is, and the cred
    that has none gets told which account asked instead of having otto's own
    probes spend authentication attempts against it.

    The watch is not free -- waiting one out costs ``_PROMPT_WATCH`` -- so it
    is armed only for hops that can actually be challenged, which
    ``_may_challenge`` decides from the caller's identity rather than by
    watching. That saves the whole watch on a root-to-service-account switch
    and leaves a challenged switch as it was, since a real prompt ends the
    watch in milliseconds.

    What is deliberately NOT done is shortening the watch itself. A prompt
    arriving just after a too-short one would be met by otto's first probe, and
    a probe typed at a live password prompt IS an authentication attempt --
    exactly the lockout this design exists to avoid. The saving comes from not
    waiting where nothing can arrive, never from waiting too briefly where
    something can.
    """
    login = ctx.target.login
    dash = " -" if bool(ctx.target.params.get("login_shell", True)) else ""
    cmd = f"su{dash}" if not login else f"su{dash} {shlex.quote(login)}"
    await io.send(cmd + "\n")


register_login_proxy("su", _su_proxy, prompt=_SU_PROMPT)


def _default_direct(creds: list[Cred], protocol: str | None) -> Cred | None:
    """Pick the first proxy-less cred a via-less chain may start from.

    With *protocol*, the first proxy-less cred scoped to it wins, else the
    first proxy-less unscoped cred — a cred scoped elsewhere is never a
    candidate. Without one, the first proxy-less unscoped cred, else the
    first proxy-less cred of any scope: the unconditional fallback a
    via-less chain always had, for a list with no unscoped entry at all.
    """
    if protocol is not None:
        scoped = next((c for c in creds if c.proxy is None and protocol in c.protocols), None)
        if scoped is not None:
            return scoped
        return next((c for c in creds if c.proxy is None and not c.protocols), None)
    unscoped = next((c for c in creds if c.proxy is None and not c.protocols), None)
    if unscoped is not None:
        return unscoped
    return next((c for c in creds if c.proxy is None), None)


def cred_for(creds: list[Cred], login: str, protocol: str | None = None) -> Cred | None:
    """Look up a cred by login (None when absent).

    With *protocol*, the entry scoped to it wins over the unscoped entry with
    the same login, and an entry scoped elsewhere is never returned. Without
    one, the unscoped entry with that login, else the first match in list
    order — the form used only where no protocol is in play; on a list with
    no scoped entries (every cred written before scope existed) it is the
    same first-match-by-login it always was.
    """
    if protocol is not None:
        scoped = next((c for c in creds if c.login == login and protocol in c.protocols), None)
        if scoped is not None:
            return scoped
        return next((c for c in creds if c.login == login and not c.protocols), None)
    unscoped = next((c for c in creds if c.login == login and not c.protocols), None)
    if unscoped is not None:
        return unscoped
    return next((c for c in creds if c.login == login), None)


class HasVia(Protocol):
    """What ``via_cred`` needs of an entry: ``Cred`` and ``CredSpec`` both satisfy it."""

    @property
    def login(self) -> str:
        """The account name."""
        ...

    @property
    def via(self) -> str | None:
        """Login of the account to switch from, or None."""
        ...

    @property
    def protocols(self) -> list[str]:
        """Protocols this entry is scoped to, or ``[]`` when unscoped."""
        ...


_E = TypeVar("_E", bound=HasVia)


def via_cred(creds: list[_E], cred: HasVia) -> _E | None:
    """Resolve *cred*'s ``via``: same scope first, else the unscoped entry with that login.

    Spec 2026-09-13 cred-scope §3.3.
    """
    same = next(
        (c for c in creds if c.login == cred.via and sorted(c.protocols) == sorted(cred.protocols)),
        None,
    )
    if same is not None:
        return same
    return next((c for c in creds if c.login == cred.via and not c.protocols), None)


def default_login(creds: list[Cred], protocol: str) -> str:
    """Return the login *protocol* authenticates as (spec 2026-09-13 cred-scope §3.2).

    The first cred in list order that applies to *protocol* — unscoped, or
    scoped to it. ``""`` when none does (an empty list, or every entry scoped
    elsewhere): the loginless value the connection manager already
    understands. Order is the author's whole statement; there is no pin.
    """
    for c in creds:
        if not c.protocols or protocol in c.protocols:
            return c.login
    return ""


# DEBT(no-tuple-return): target credential plus hop chain.
# ast-grep-ignore: no-tuple-return
def resolve_chain(
    creds: list[Cred], *, target_login: str, protocol: str | None = None
) -> tuple[Cred, list[Cred]]:
    """Resolve the direct-auth cred and the hop list for *target_login*.

    Returns ``(direct, hops)`` where *direct* is the cred to authenticate
    the transport as and *hops* are the proxied creds to apply afterwards,
    outermost (first to run) first. *protocol* selects among same-login
    creds of different scope (spec 2026-09-13 cred-scope §3.3); ``None``
    keeps the by-login lookup. Spec validation guarantees termination; the
    ``seen`` set is a runtime backstop against hand-built cred lists.
    """
    cred = cred_for(creds, target_login, protocol)
    if cred is None:
        known = ", ".join(cred_identity(c.login, c.protocols) for c in creds) or "<none>"
        raise LoginProxyError(f"unknown login {target_login!r}; creds define: {known}")
    hops: list[Cred] = []
    seen = {cred_identity(cred.login, cred.protocols)}
    while cred.proxy is not None:
        hops.append(cred)
        nxt = via_cred(creds, cred) if cred.via is not None else _default_direct(creds, protocol)
        if nxt is None or cred_identity(nxt.login, nxt.protocols) in seen:
            raise LoginProxyError(
                f"cred {cred.login!r}: cannot resolve a directly-loginable "
                f"via-chain (missing or cyclic 'via')"
            )
        seen.add(cred_identity(nxt.login, nxt.protocols))
        cred = nxt
    return cred, list(reversed(hops))


def _get_proxy(hop: Cred) -> LoginProxy:
    return LOGIN_PROXIES.get(hop.proxy or "su")


# Post-transition resync. A su/sudo/exit hop is a foreground-process handoff on
# the pty: su/login/sudo flush pending terminal input across the privilege
# boundary (a typeahead-attack defense), so the first probe written back-to-back
# with the transition is silently dropped (verified 40/40 on the live bed).
# _RESYNC_SETTLE absorbs that flush; confirm_live then resends an echo-proof
# exit-code probe (BashFrame.recover), as often as its input queue allows, until the shell answers
# with the digit form or RESYNC_DEADLINE passes — decoupling per-probe wait from
# the overall budget so a slow round-trip under load no longer exhausts a fixed
# attempt count (the 3.13 flake). See otto.host.shell_liveness.confirm_live.
_RESYNC_SETTLE = 0.3
_RESYNC_PROBE_TIMEOUT = 0.5
RESYNC_DEADLINE = 10.0
"""How long a resync resends its probe before it gives up.

Read through this module when it is used, so a caller sizing a wait on a
resync (:meth:`~otto.host.session.SessionManager.open_budget`) and a test that
shortens it see the same value."""

# When a proxy declares a credential prompt, the settle doubles as the watch for
# it — and THAT job wants a longer window than absorbing a tty flush does. A
# prompt that arrives after the watch closes is what the first probe gets typed
# into: one real failed authentication against the account, and then an identity
# mismatch that blames a rejected password for a password otto never sent.
#
# So the window is its own number rather than a second use of the settle: the
# two answer different questions, and tuning the flush window should not
# silently retune how long otto will wait for a credential prompt.
#
# The value is MEASURED, not guessed. Timing `su - test` to its prompt 40x on
# a live bed VM: min 2.2ms, median 2.7ms, p95 7.6ms, max 10.2ms — a prompt is
# effectively immediate, because PAM is local and nothing is on the wire. 0.5s
# is ~50x the slowest observed, which is headroom for a loaded host rather
# than an estimate of one.
#
# It is deliberately not larger. This is paid IN FULL by exactly the host that
# has a password configured and is not asked for it, on every hop, forever —
# so a generous-sounding multi-second window is a permanent tax levied to
# insure against something measured in single-digit milliseconds. It is paid
# only by a proxy that declares a prompt, and only until the prompt appears: a
# host that does challenge waits ~3ms here, not 500.
# How long to wait for a credential prompt that IS expected -- and it is only
# ever waited for when `_may_challenge` says one is coming, so this is time
# spent on the event otto is actually waiting for rather than a poll.
#
# Generous ON PURPOSE, and the reason is a race rather than politeness. Give up
# early and the resync's first probe goes out while `su` is still starting up;
# a slow host then raises its prompt underneath that probe, and whether the
# probe is DISCARDED (su flushes typeahead before reading, the usual case) or
# EATEN AS THE PASSWORD is a matter of microseconds. In the eaten case `su`
# reports an auth failure and EXITS, so the prompt otto reads next is stale and
# the shell behind it is the caller's -- and answering it would type the
# password into that shell as a command, into its history and into `ps`. The
# identity assertion catches the failed switch, but catching it does not
# un-send the password. Waiting for a prompt that is genuinely coming costs
# nothing when it arrives promptly, which is the normal case.
#
# A host where a NON-root caller is somehow not challenged (a `pam_wheel`
# trust, a NOPASSWD su rule) is the only one that pays this in full, once per
# hop, and it opts out with `params={"expect_prompt": False}`.
_PROMPT_WATCH = 5.0
_RESYNC_FRAME = BashFrame()


# The resync probe carries an IDENTITY assertion as well as a liveness one: it
# prints `<recover>$?__$(id -un)__`, with the marker split across a variable
# the line's first statement sets (see _identity_probe). Liveness alone cannot
# tell "the switch worked" from "the switch failed and the shell I am talking
# to is the one I started in" -- a rejected `su` password prints `Authentication failure` and
# EXITS back to the via shell, which then answers the probe perfectly well. So
# every hop proves WHO it is talking to, not merely that someone is there.
# `id -un` is portable to every userland otto drives (measured on BusyBox
# 1.16.1/1.21.1/1.35.0 and util-linux), and `$(...)` keeps the probe
# echo-proof exactly as `$?` does: a literal echo cannot expand it.
#
# A userland where it is somehow absent expands `$(id -un)` to NOTHING, so the
# reply still matches (the capture is non-greedy) and arrives with an empty
# identity, which the check below skips. That degradation is deliberate and in
# this direction on purpose: a shell that cannot say who it is leaves otto
# exactly as well off as it was before identity was proven at all, whereas
# treating "no answer" as "wrong answer" would refuse every switch on a
# userland the probe simply cannot interrogate.
_IDENTITY_TAIL = r"(\d+)__(.*?)__"

# The entry proof of a work shell reads two more fields after the identity:
# the answering shell's `$-`, whose `r` says it is restricted (bash, ksh93,
# mksh and zsh all show one there, and no other option letter is `r`), then
# the frame's readback (WorkShellLines.readback), `1` where the shell owns the
# work mark and nothing elsewhere, then a `.` that ends the reply. The `.` is
# what makes the readback checked: a reply cut before it does not match, so
# an empty field always means "not owned", never "not yet read". The proof
# reads `$-` itself, not the frame, so every frame's entry is checked.
_WORK_MARK_TAIL = r"([0-9A-Za-z]*)__(1?)\."


@final
@dataclass(frozen=True, kw_only=True)
class _ResyncAnswer:
    """What the shell that answered a resync said about itself."""

    user: str
    """The user it named, ``""`` where the shell gave none (a userland with no ``id``)."""

    in_work_shell: bool = False
    """Whether it owns the work mark; read only when the probe was an entry proof."""

    restricted: bool = False
    """Whether it is a restricted shell (``r`` in its ``$-``); read only for an entry proof."""


_SWITCH_MISMATCH_CAUSE = (
    "A rejected password is the usual cause: `su` reports the failure and exits back to "
    "the calling shell, which then answers otto's probe perfectly well, so liveness alone "
    "cannot see it."
)
"""Why a switch's identity proof usually fails: what :func:`_resync_shell` says by default."""

_SETUP_MISMATCH_CAUSE = (
    "The session_setup hook is the likely cause: it changed or replaced the shell (a raw "
    "`sudo -i` or `exec` typed with send, say) after otto switched it; scope a switch with "
    "the handle's as_user."
)
"""Why the post-setup proof (:func:`prove_identity`) usually fails."""

_LANDING_MISMATCH_CAUSE = (
    "The shell the login landed in is not the account the transport authenticated as: "
    "its profile or the login program started another one."
)
"""Why the landing proof (:func:`prove_landing`) fails."""


def _identity_probe(
    m: SessionMarkers,
    shell_prefix: str,
    marking: str = "",
    work: WorkShellLines | None = None,
) -> str:
    """Render the liveness+identity probe for markers *m*.

    Anchored like the handshake (:func:`~otto.host.command_frame.whole_line_echo`):
    su flushes the tty the same way login(1) does, and a probe whose head
    was flushed must print no identity reply, or otto would accept a shell
    that skipped the shell prefix riding after the anchor.

    It also establishes the exec frame's variables where the shell has none
    (:func:`~otto.host.terminal_mapping.establish_exec_state` without
    *replace*): every forward switch and every undo resyncs through here, so
    a fresh shell gets its terminal record, the terminal as it is at the
    transition, and a shell that already holds one (the outer shell a
    rejected ``su`` returned to, the one an undo lands back in) keeps it.

    *marking* is a statement that rides the same line (a pooled session's
    identity mark, :func:`prove_identity`), so the shell that answers the
    proof is the shell that ran it.

    *work*, a frame's work-shell lines, makes the probe a work shell's entry
    proof: its :attr:`~otto.host.command_frame.WorkShellLines.proof` leads the
    statements and its :attr:`~otto.host.command_frame.WorkShellLines.readback`
    follows the identity on the echo, then a ``.``
    (:func:`_identity_pattern` with *reads_work_mark*). The proof carries the
    history suppression itself, where the shell owns the mark, so
    *shell_prefix* must then be empty. The line starts with the lines'
    :attr:`~otto.host.command_frame.WorkShellLines.lead`, as every line otto
    types into the person's shell does: where no work shell started, the
    proof runs there.

    Raises:
        ValueError: *work* is given with a non-empty *shell_prefix*.
    """
    if work is not None and shell_prefix:
        raise ValueError(
            "an entry proof carries its history suppression in its proof; "
            f"shell_prefix must be empty, got {shell_prefix!r}"
        )
    marked = f"{marking}; " if marking else ""
    first = work.proof if work is not None else shell_prefix
    after = "$?__$(id -un)__" + (f"$-__{work.readback}." if work is not None else "")
    statements = f"{first}{establish_exec_state(replace=False)}; {marked}"
    return led(work, whole_line_echo(m.recover, RECOVER_SUFFIX, statements, after=after))


def _identity_pattern(m: SessionMarkers, *, reads_work_mark: bool = False) -> re.Pattern[str]:
    """Match the probe's reply, capturing the exit code and the reporting user.

    The user has to be INSIDE the match: a real ``expect`` returns text only
    up to the end of what it matched, so a pattern that stopped at the exit
    code would hand back a string with the identity still unread. With
    *reads_work_mark*, the entry proof's ``$-`` is captured as well (group
    3), then its readback (group 4, ``1`` or empty), up to the ``.`` that
    ends it.
    """
    tail = _IDENTITY_TAIL + (_WORK_MARK_TAIL if reads_work_mark else "")
    return re.compile(re.escape(m.recover) + tail)


_PROBE_RUN = 8
"""Characters in a row a line may share with a probe before it is taken for a piece of one."""


def _from_a_probe(line: str, probes: list[str]) -> bool:
    """Whether *line* may hold a piece of one of *probes*, or of a probe's reply.

    Fail-safe by design: a line that shares :data:`_PROBE_RUN` characters in a
    row with any probe sent so far (a wrapped, delayed or prompt-prefixed echo
    of an earlier one included), other than a run of only letters and spaces,
    is dropped, and so is a line of any length found whole in one. Dropping a line
    of the shell's own only costs a quote.
    """
    if "__otto" in line.lower() or any(line in probe for probe in probes):
        return True
    if len(line) < _PROBE_RUN:
        return False
    runs = {line[i : i + _PROBE_RUN] for i in range(len(line) - _PROBE_RUN + 1)}
    # A run of plain words ("command ") is English, not a piece of code: a
    # probe's own words would otherwise drop `su: command not found`.
    coded = {run for run in runs if not all(c.isalpha() or c == " " for c in run)}
    return any(run in probe for probe in probes for run in coded)


def _heard(read: str, probes: list[str], password: SecretStr | None) -> list[str]:
    """Return the lines of *read* that are the shell's own: no probe, no reply, no password.

    A probe and its reply are read unlogged (:data:`PROBE_LOG`), so anything
    else the shell printed in that read (``su: account is locked``, a late
    prompt) would be lost with them. A failure quotes the lines kept here, so
    each is scrubbed of the password the transition may have echoed
    (:func:`~otto.host.secret_wire.scrubbed`) and filtered by
    :func:`_from_a_probe`.
    """
    kept = (scrubbed(line, password).strip() for line in read.replace("\r", "\n").split("\n"))
    return [line for line in kept if line and not _from_a_probe(line, probes)]


async def _resync_shell(  # noqa: PLR0913 — one resync loop: each keyword is one way a caller proves a shell
    io: ProxyIO,
    host_id: str,
    hop_login: str,
    shell_prefix: str = "",
    *,
    prompt: str | None = None,
    password: SecretStr | None = None,
    expect_user: str | None = None,
    marking: str = "",
    settle: float | None = None,
    mismatch_cause: str | None = None,
    work: WorkShellLines | None = None,
) -> _ResyncAnswer:
    """Resync with the shell after a su/sudo/exit transition, and prove who it is.

    *shell_prefix* is the caller's already-resolved statements for a new shell
    (:func:`~otto.host.command_frame.shell_prefix`: the script-line options, then
    history suppression when asked), or ``""`` to leave the new shell as it is. It rides
    the probe rather than following it: a ``su`` starts a fresh shell that re-reads rc
    files and so resets ``HISTFILE``, and anything sent after the resync would mean
    otto's own probes had already been recorded in the elevated user's history.

    Drives the shared :func:`~otto.host.shell_liveness.confirm_live` loop with
    a fresh :class:`~otto.host.command_frame.SessionMarkers` per probe. The
    probe bakes ``$?`` into its own marker, so only a real shell -- never an
    echo of the probe text itself -- can produce the digit form the pattern
    requires; that holds in both echo modes a login proxy runs in (the echo-ON
    ``login --user`` bridge and the echo-OFF ``switch_user``/``as_user``
    path), which is why no echo-mode discrimination is needed.

    **Everything the prompt needs is done in the `expect` ADAPTER below**
    rather than by widening ``confirm_live``, which the session handshake and
    the post-timeout recovery also use: none of this is their concern, and a
    shared loop that could type a credential is a worse object than a local
    wrapper that can. The adapter gets three jobs, and each exists because of
    a specific way this goes wrong:

    * *answer a prompt, once.* Only when *prompt* is declared by the proxy
      (:attr:`LoginProxy.prompt`) -- never for a proxy that answers its own.
    * *re-settle after answering.* The tty flush this settle exists to absorb
      happens when the privilege boundary is crossed, and with a password that
      is AFTER the password is accepted, not after the `su` line. Probing
      immediately would feed the first probe straight into the flush.
    * *check the identity.* See the note above :func:`_identity_probe`.

    *work*, a frame's work-shell lines, makes each probe the work shell's
    entry proof (:func:`_identity_probe`): the answer then says whether the
    shell that ran it owns the work mark. A session's entry into a work shell
    and a user switch so prove a shell through the same loop.

    Returns the answer of the shell that answered last: the user it named and,
    for an entry proof, whether it owns the work mark and whether it is restricted.

    Raises :class:`LoginProxyError` if the shell never resyncs before
    :data:`RESYNC_DEADLINE`, if a declared prompt appears with no password to
    answer it, or if the shell that answers is not *expect_user*.
    """
    answered = False
    answers: list[_ResyncAnswer] = []
    # What the shell said around the probes (_heard), for a failure to quote.
    heard: list[str] = []
    probes: list[str] = []

    def said() -> str:
        return f" The shell said: {' | '.join(heard)!r}." if heard else ""

    async def answer() -> None:
        nonlocal answered
        if password is None:
            raise LoginProxyError(
                f"{host_id}: becoming {hop_login!r} asked for a password and this cred "
                f"has none. Give the {hop_login!r} cred a 'password', or use a login "
                f"proxy that does not need one — otto will not answer a credential "
                f"prompt with its own probes."
            )
        if answered:
            raise LoginProxyError(
                f"{host_id}: {hop_login!r} asked for a password again after one was "
                f"sent — the configured password for {hop_login!r} was not accepted. "
                f"otto will not retry it: a second attempt cannot succeed where the "
                f"first failed, and would spend another authentication attempt."
            )
        answered = True
        await settle_before_password()
        await io.send(password, log=LogMode.NEVER)

    prompt_re = re.compile(prompt) if prompt else None

    async def expect(pattern: re.Pattern[str], timeout: float) -> str:
        wanted = (
            re.compile(
                f"(?:{pattern.pattern})|(?:{prompt_re.pattern})", pattern.flags | prompt_re.flags
            )
            if prompt_re
            else pattern
        )
        matched = await io.expect(wanted, timeout=timeout, log=PROBE_LOG)
        heard.extend(_heard(matched, probes, password))
        hit = pattern.search(matched)
        if hit is None:
            # Identify the prompt POSITIVELY. "Did not match the probe" is not
            # the same as "is a credential prompt", and treating it as one
            # would type a password at whatever happened to be in the buffer.
            if prompt_re is None or not prompt_re.search(matched):
                raise asyncio.TimeoutError("neither the probe reply nor a prompt")
            # Answer it, let the transition settle, then report a timeout so
            # confirm_live retries with a FRESH marker rather than reusing one
            # this reply already consumed.
            await answer()
            await asyncio.sleep(_RESYNC_SETTLE)
            raise ProbeAgain("credential prompt answered; probe again")
        seen_user = hit.group(2)
        answers.append(
            _ResyncAnswer(
                user=seen_user,
                in_work_shell=hit.group(4) == "1",
                restricted="r" in hit.group(3),
            )
            if work is not None
            else _ResyncAnswer(user=seen_user)
        )
        # A non-empty answer must be the expected user. An EMPTY one (a
        # userland with no `id`) proves liveness only: a switch accepts it, as
        # it always has; the caller reads it from the return value and decides
        # what an unproven identity is worth (prove_identity: nothing).
        if expect_user and seen_user and seen_user != expect_user:
            raise LoginProxyError(
                f"{host_id}: after becoming {hop_login!r} the shell answered as "
                f"{seen_user!r}, not {expect_user!r} — the transition did not take."
                + said()
                + " "
                + (mismatch_cause or _SWITCH_MISMATCH_CAUSE)
            )
        return matched

    # SPEND THE SETTLE WATCHING, not sleeping -- but only when this proxy
    # declared a prompt. The settle exists to let the transition's own output
    # land before otto writes anything, and a credential prompt IS that
    # output; waiting for it here is what stops the first probe being typed
    # into a live password prompt, where it would be consumed as a failed
    # authentication. When a prompt does come, the privilege boundary is
    # crossed AFTER the password is accepted, so the flush the settle exists
    # for has not happened yet -- hence the second settle before probing.
    settle = _RESYNC_SETTLE if settle is None else settle
    if prompt_re is not None:
        settle = 0.0
        with contextlib.suppress(TimeoutError, asyncio.TimeoutError):
            seen = await io.expect(prompt_re, timeout=_PROMPT_WATCH)
            if prompt_re.search(seen):
                await answer()
                await asyncio.sleep(_RESYNC_SETTLE)

    async def send(text: str) -> None:
        probes.append(text)
        await io.send(text, log=PROBE_LOG)

    liveness = await confirm_live(
        send,
        expect,
        lambda m: _identity_probe(m, shell_prefix, marking, work),
        lambda m: _identity_pattern(m, reads_work_mark=work is not None),
        probe_markers,
        settle=settle,
        probe_timeout=_RESYNC_PROBE_TIMEOUT,
        deadline=RESYNC_DEADLINE,
    )
    if liveness is Liveness.DEAD:
        raise LoginProxyError(
            f"{host_id}: shell did not resync after a login-proxy transition "
            f"({hop_login!r}) — su/sudo/exit flushed the next command.{said()}"
        )
    if liveness is Liveness.UNSETTLED:
        # Each probe here carries markers of its own, so this cannot happen
        # today; a resync that resent one marker could, and a line whose
        # earlier answers were not read off it is never handed to a reader.
        raise LoginProxyError(
            f"{host_id}: shell answered the resync after a login-proxy transition "
            f"({hop_login!r}) only after it was sent again, and its earlier answers "
            f"could not be cleared from the line in time.{said()}"
        )
    return answers[-1] if answers else _ResyncAnswer(user="")


def _proxy_failed(host_id: str, hop: Cred, error: Exception) -> LoginProxyError:
    """Return the error for *hop*'s proxy failing with *error*, naming the host and the proxy."""
    return LoginProxyError(
        f"{host_id}: login proxy failed becoming {hop.login!r} via proxy "
        f"{hop.proxy or 'su'!r}: {error}"
    )


async def run_proxy(
    io: ProxyIO, hop: Cred, via: Cred, host_id: str, shell_prefix: str = ""
) -> None:
    """Run *hop*'s proxy steps over *io*, wrapping failures with context.

    Ends with a post-transition shell resync (``_resync_shell``) so the
    next sentinel-wrapped command otto writes can't land in the transition's
    tty-flush window and be silently discarded (see that function's
    docstring). A resync failure surfaces through the same wrapping as any
    other proxy-step failure below.
    """
    try:
        proxy = _get_proxy(hop)
        await proxy.fn(io, ProxyContext(target=hop, via=via, host_id=host_id))
        await _resync_shell(
            io,
            host_id,
            hop.login,
            shell_prefix,
            prompt=proxy.prompt if _may_challenge(hop, via) else None,
            password=hop.password,
            expect_user=hop.login or ROOT_LOGIN,
        )
    except LoginProxyError:
        raise
    except Exception as e:
        raise _proxy_failed(host_id, hop, e) from e


async def run_undo(io: ProxyIO, hop: Cred, via: Cred, host_id: str, shell_prefix: str = "") -> None:
    """Reverse *hop*: the registered undo, or the default ``exit``.

    Also ends with a post-transition shell resync, like :func:`run_proxy` —
    the ``exit`` back to the prior shell is the same kind of foreground
    handoff a su/sudo switch is, and races the next command the same way.
    Failures are wrapped in :class:`LoginProxyError` with context, like
    :func:`run_proxy`.
    """
    name = hop.proxy or "su"
    try:
        proxy = _get_proxy(hop)
        if proxy.undo is None:
            await io.send("exit\n")
        else:
            await proxy.undo(io, ProxyContext(target=hop, via=via, host_id=host_id))
        # No `prompt` on the undo: `exit` asks for nothing, so there is no
        # credential for the engine to offer and nothing it should answer.
        # The identity check still applies -- an undo that silently failed to
        # leave the elevated shell is exactly as wrong as a switch that never
        # entered one, and strands the session as the wrong user.
        #
        # But it applies only when the shell we are returning TO has a name.
        # An empty `via.login` means "whoever the session logged in as", which
        # otto does not necessarily know; the forward path may default a
        # nameless target to root (bare `su` really does go there), yet the
        # same default backwards would assert we land on root after leaving
        # root -- failing every undo out of a session whose login user was
        # never recorded. An unknown identity is not checkable, so it is not
        # checked.
        await _resync_shell(io, host_id, hop.login, shell_prefix, expect_user=via.login)
    except LoginProxyError:
        raise
    except Exception as e:
        raise LoginProxyError(
            f"{host_id}: login-proxy undo failed leaving {hop.login!r} via proxy {name!r}: {e}"
        ) from e


def _switch_hops(
    creds: list[Cred],
    user: str,
    password: str | SecretStr | None,
    current_user: str,
    host_id: str,
    protocol: str | None,
) -> list[Cred]:
    """Return the hops from *current_user* to *user*, in order, typing nothing.

    The one resolution of a switch's ``via`` chain (:func:`perform_switch` says
    how). A hop whose proxy is not registered is refused here, before any is typed.
    """
    cred = cred_for(creds, user, protocol) if user else None
    if cred is None:
        cred = Cred(login=user)
    if password is not None:
        cred = replace(cred, password=password)
    try:
        _get_proxy(cred)
    except Exception as e:
        raise _proxy_failed(host_id, cred, e) from e
    if cred.via is None or cred.via == current_user:
        return [cred]
    return [*_switch_hops(creds, cred.via, None, current_user, host_id, protocol), cred]


async def perform_switch(
    io: ProxyIO,
    creds: list[Cred],
    user: str,
    password: str | SecretStr | None,
    current_user: str,
    host_id: str,
    shell_prefix: str = "",
    protocol: str | None = None,
) -> list[Cred]:
    """Become *user* from *current_user*; return the hops applied, in order.

    Semantics preserved from the pre-proxy ``switch_user``: ``user=""``
    targets root via an argument-less ``su``; an explicit *password*
    overrides the creds entry; a user with no creds entry is an ad-hoc ``su``
    target. Both of those go through the built-in ``"su"`` proxy like any
    other hop, so both get its login shell (``su -``) — an ad-hoc target has
    no ``params`` to opt out with, which is the one place the default is not
    overridable.
    A cred whose ``via`` differs from *current_user* first switches to the
    via account (and so on, ``_switch_hops``), so ``as_user`` can undo hop-by-hop.

    *protocol* is the session's own protocol (its term), and selects among
    same-login creds of different scope (spec 2026-09-13 cred-scope §3.3) for
    BOTH lookups here — the target and the via account. A switch happens
    inside a term session, so the password that answers its prompt is the one
    scoped to that term; without it a ``root`` with a telnet-scoped password
    would be sent the unix one, and the undo (which does pass the term) would
    disagree with the forward path it is supposed to mirror. ``None`` keeps
    the by-login lookup, for the term-less hosts this engine also serves.
    """
    hops = _switch_hops(creds, user, password, current_user, host_id, protocol)
    for hop in hops:
        via = cred_for(creds, current_user, protocol) or Cred(login=current_user)
        await run_proxy(io, hop, via=via, host_id=host_id, shell_prefix=shell_prefix)
        current_user = hop.login
    return hops


class _SwitchedSessionGoneError(LoginProxyError):
    """The switched session ended, and the switch with it: an undo has nothing more to type."""


@final
class _BoundIO:
    """*io* while *switched* is the session it types into; refused from then on.

    The caller holds the turn of that line, so between the check and the typing *io* waits
    for nothing, and *io* never opens a session in place of *switched*.
    """

    __slots__ = ("_io", "_live", "_switched")

    def __init__(
        self, io: ProxyIO, switched: "ShellSession", live: Callable[[], "ShellSession | None"]
    ) -> None:
        self._io = io
        self._switched = switched
        self._live = live

    def require(self) -> None:
        """Raise once the session is gone."""
        if self._live() is not self._switched:
            raise _SwitchedSessionGoneError("the switched session has ended")

    async def send(self, text: str | SecretStr, *, log: LogMode = LogMode.NORMAL) -> None:
        self.require()
        await self._io.send(text, log=log)

    async def expect(
        self,
        pattern: str | re.Pattern[str],
        *,
        timeout: float = DEFAULT_COMMAND_TIMEOUT,
        log: LogMode = LogMode.NORMAL,
    ) -> str:
        self.require()
        return await self._io.expect(pattern, timeout=timeout, log=log)


async def undo_switch(
    *,
    io: ProxyIO,
    creds: Callable[[], list[Cred]],
    applied: list[Cred],
    prev: str,
    host_id: str,
    shell_prefix: Callable[[], str],
    term: str | None,
    switched: "ShellSession",
    live: Callable[[], "ShellSession | None"],
    turn: Callable[[], contextlib.AbstractAsyncContextManager[None]],
) -> None:
    """Undo *applied*, the hops of a switch of *switched* from *prev*, and record *prev* there.

    The one undo of a scoped switch (the host's and a named session's ``as_user``),
    innermost hop first (:func:`run_undo`), in *turn*. Once *switched* is no longer the
    session that *live* returns, the switch died with it: nothing more is typed, and that is
    no error. An undo that fails or is cut short ends the session, whose shell may still be
    another user's; what the caller looks up for it is callables, so that failing counts. Each via
    account is looked up under *term*, as :func:`perform_switch` looked it up: a custom undo
    that needs its password gets the one the switch used.

    Raises:
        LoginProxyError: a hop was not undone.
    """
    undone = False
    try:
        async with turn():
            bound = _BoundIO(io, switched, live)
            for i, hop in enumerate(reversed(applied)):
                bound.require()
                via_login = applied[-i - 2].login if i + 1 < len(applied) else prev
                via = cred_for(creds(), via_login, term) or Cred(login=via_login)
                await run_undo(bound, hop, via, host_id, shell_prefix())
        undone = True
    except _SwitchedSessionGoneError:
        undone = True
    finally:
        if not undone:
            switched._alive = False  # noqa: SLF001 — the session this module switches
        switched.current_user = prev


async def switch_and_stamp(
    *,
    io: ProxyIO,
    creds: list[Cred],
    user: str,
    password: str | SecretStr | None,
    current_user: str,
    stamp: Callable[[str], None],
    host_id: str,
    shell_prefix: str,
    term: str | None,
    session: Callable[[], "ShellSession | None"] | None,
) -> list[Cred]:
    """Switch to *user* from *current_user* through *io*, then *stamp* who it now is.

    The one switch-and-record step: every entry point that changes a
    session's user calls it (``HostSession.switch_user``/``as_user``,
    ``SessionManager.open_session`` for a pooled session opened for another
    user, and ``PosixPrivilege.switch_user``/``as_user`` on the host's default
    session), so the identity a switch lands on is decided once: the last
    hop's login, or root for an argument-less ``su``. :func:`perform_switch`
    runs the hops and stamps nothing.

    Args:
        io: what the hops are typed through.
        creds: the host's creds the target and via accounts are looked up in.
        user: the user to become; ``""`` is root.
        password: overrides the target cred's password when given.
        current_user: who the session is before the switch.
        stamp: records the identity the switch landed on.
        host_id: the host, for the hops' messages.
        shell_prefix: the statements each new shell is told first
            (:func:`~otto.host.command_frame.shell_prefix`).
        term: the session's term, which picks among same-login creds.
        session: the session the switch was typed into, asked for only after
            a refusal or a cancel: it may be at a password prompt then, or
            past it. A cancel goes on once the session is dealt with. It is kept where
            its shell names *current_user* afterwards, and ended otherwise; a
            hop already made is not undone, and its shell names another user.
            ``None`` where the caller closes the session of a refused switch.

    Raises:
        LoginProxyError: a hop failed.
    """
    # Refused here, nothing was typed: the session is as it was.
    _switch_hops(creds, user, password, current_user, host_id, term)
    try:
        applied = await perform_switch(
            io, creds, user, password, current_user, host_id, shell_prefix, protocol=term
        )
    except (LoginProxyError, asyncio.CancelledError) as exc:
        typed_into = session() if session is not None else None
        if typed_into is not None:
            from ..lifecycle import compensate, held_cancellation  # only a failed switch needs it

            await compensate(
                typed_into._leave_refused_switch(  # noqa: SLF001 — the session this module switches
                    lambda: prove_identity(io, host_id=host_id, user=current_user, marking="")
                ),
                what=f"{host_id}: leave a switch to {user or ROOT_LOGIN!r} that did not finish",
                held=held_cancellation(exc),
            )
        raise
    stamp(applied[-1].login or ROOT_LOGIN)
    return applied


async def prove_identity(
    io: ProxyIO, *, host_id: str, user: str, marking: str, shell_prefix: str = ""
) -> bool:
    """Prove the shell on *io* is *user*, running *marking* on the proof's own line.

    The switch's own identity proof (:func:`_resync_shell`), typed once more
    with no settle: what a pooled session opened by a switch uses after its
    setup hook, so the mark (*marking*) lands in the shell that answers as
    *user*, and in no other. Returns whether the shell named itself: an empty
    answer (a userland with no ``id``) is no proof, nor is any answer where
    *user* is not known (empty), and the caller must not rely on the mark.

    Raises:
        LoginProxyError: the shell answered as someone else, or not at all.
    """
    answer = await _resync_shell(
        io,
        host_id,
        user,
        shell_prefix,
        expect_user=user,
        marking=marking,
        settle=0.0,
        mismatch_cause=_SETUP_MISMATCH_CAUSE,
    )
    return bool(user) and answer.user == user


async def prove_landing(io: ProxyIO, *, host_id: str, user: str) -> None:
    """Prove a fresh login's shell is *user* and reading its input, before any hop is typed.

    A transport's login returns once the password is written
    (:meth:`~otto.host.telnet.TelnetClient.login`), while ``login(1)`` is
    still opening the session and printing the message of the day. A line
    typed then is thrown away unechoed, so a hop's ``su`` sent at once never
    runs: its resync probe is answered by this very shell, and the switch is
    refused as one that "did not take" (#2080). A session's own handshake is
    this proof on every other path; the ``login --user`` bridge, which has no
    session, runs it here.

    The switch's identity proof (:func:`_resync_shell`) with no settle:
    nothing was typed that a transition could flush. Its probes carry fresh
    markers, so only the shell that ran one answers it, and once one is
    answered the shell is reading: a line typed after it reaches that shell,
    in order. An empty *user* is not checked.

    Raises:
        LoginProxyError: the shell answered as someone else, or not at all.
    """
    await _resync_shell(
        io,
        host_id,
        user,
        expect_user=user,
        settle=0.0,
        mismatch_cause=_LANDING_MISMATCH_CAUSE,
    )
