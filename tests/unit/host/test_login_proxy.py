import asyncio
import re
from dataclasses import replace

import pytest

from otto.host import login_proxy
from otto.host.command_frame import RECOVER_SUFFIX, BashFrame, SessionMarkers, whole_line_echo
from otto.host.login_proxy import (
    LOGIN_PROXIES,
    Cred,
    LoginProxyError,
    _identity_pattern,
    _identity_probe,
    _resync_shell,
    cred_for,
    cred_identity,
    default_login,
    perform_switch,
    register_login_proxy,
    resolve_chain,
    run_proxy,
    run_undo,
)
from otto.host.secret_wire import SecretStr, reveal
from otto.host.terminal_mapping import establish_exec_state
from otto.logger.mode import LogMode
from otto.utils import wait_for_async
from tests._fixtures.clock import stepped_loop_clock
from tests._fixtures.fake_shell import ModelIO, ShellModel, is_resync, probe_marker


@pytest.fixture(autouse=True)
def _fast_resync_settle(monkeypatch: pytest.MonkeyPatch) -> None:
    """Zero the post-transition resync settle so unit tests don't pay its wall-clock.

    ``_resync_shell`` passes ``_RESYNC_SETTLE`` to ``confirm_live`` as its
    ``settle`` (absorbing the su/sudo/exit tty-flush window before the first
    probe); every ``perform_switch``/``run_undo`` test would otherwise add
    that real delay. The settle behavior itself is covered by
    ``test_settles_before_first_probe`` in ``test_shell_liveness.py``.
    """
    monkeypatch.setattr(login_proxy, "_RESYNC_SETTLE", 0.0)


# Every run_proxy/run_undo call now ends with a post-transition resync (a
# confirm_live probe printing `__OTTO_<id>_RECOVER__<rc>__<user>__`) — see
# otto.host.login_proxy._resync_shell. Filter it out of `sent` before
# asserting on the exact send sequence a test cares about, so these
# assertions stay meaningful (and don't just re-pin the resync's own noise).

# The settle as SHIPPED, read at import time -- the autouse fixture above
# zeroes the module's copy, and one test needs the real window back.
_REAL_SETTLE = login_proxy._RESYNC_SETTLE

# The resync probe's anchor: the line's first statement (#761).
_RESYNC_ANCHOR = f"__otto_probe={RECOVER_SUFFIX}; "


def _without_resync(
    sent: list[tuple[str, LogMode]],
) -> list[tuple[str, LogMode]]:
    """Drop the engine's post-transition resync echo probes from a `sent` log."""
    return [s for s in sent if not is_resync(s[0])]


class RecorderIO:
    """ProxyIO fake: records sends, replays canned expect output.

    Probe replies are delegated to a :class:`ShellModel` so they carry the
    marker AND the current user, which is what the engine's resync actually
    checks -- a stub string satisfied "expect did not raise" but proved
    nothing about who answered. The model also tracks the `su` lines it is
    sent, so the identity it reports follows the switch under test rather than
    being pinned per test.

    ``replies`` remains for tests that want to hand a hop a canned prompt.
    """

    def __init__(
        self, replies: list[str] | None = None, user: str = "admin", prompts: bool = False
    ) -> None:
        self.sent: list[tuple[str, LogMode]] = []
        self.expected_logs: list[LogMode] = []
        self._replies = list(replies or [])
        # *user* is for proxies whose mechanism this model cannot infer (a
        # custom proxy that sends nothing, or something that is not a `su`
        # line): the switch still happened, so the shell has to report it.
        # *prompts* models a shell that challenges on a switch, for the tests
        # about WHETHER otto arms itself to answer one.
        self.shell = ShellModel(user=user, challenges=prompts)

    async def send(self, text: str, *, log: LogMode = LogMode.NORMAL) -> None:

        text = reveal(text)  # what the transport writes
        self.sent.append((text, log))
        self.shell.wrote(text)

    async def expect(self, pattern, timeout: float = 10.0, *, log: LogMode = LogMode.NORMAL) -> str:
        self.expected_logs.append(log)
        if self.sent and is_resync(self.sent[-1][0]):
            reply = self.shell.reply()
            return reply if reply is not None else ""
        return self._replies.pop(0) if self._replies else ""

    def resync_probes(self) -> list[str]:
        """Just the post-transition resync probes, in send order."""
        return [t for t, _ in self.sent if is_resync(t)]


ADMIN = Cred(login="admin", password="hunter2")
MYSQL = Cred(login="mysql", password="sqlpw", proxy="su", via="admin")
# Same login as the telnet-scoped cred the protocol-threading tests pair it
# with, so the scope is the only thing that can choose between them.
ADMIN_UNIX = Cred(login="admin", password="unix-pw")


def test_resolve_chain_direct():
    direct, hops = resolve_chain([ADMIN, MYSQL], target_login="admin")
    assert direct == ADMIN
    assert hops == []


def test_resolve_chain_one_hop():
    direct, hops = resolve_chain([ADMIN, MYSQL], target_login="mysql")
    assert direct == ADMIN
    assert hops == [MYSQL]


def test_resolve_chain_default_via_is_first_directly_loginable():
    orphan = Cred(login="svc", proxy="su")  # no via
    direct, hops = resolve_chain([ADMIN, orphan], target_login="svc")
    assert direct == ADMIN
    assert hops == [orphan]


def test_resolve_chain_unknown_login_is_loud():
    with pytest.raises(LoginProxyError, match="admin"):
        resolve_chain([ADMIN], target_login="nobody")


@pytest.mark.asyncio
async def test_su_proxy_sends_su_and_password():
    io = RecorderIO(replies=["Password:"])
    await run_proxy(io, MYSQL, via=ADMIN, host_id="h1")
    assert io.sent[0] == ("su - mysql\n", LogMode.NORMAL)
    assert io.sent[1] == ("sqlpw\n", LogMode.NEVER)


@pytest.mark.asyncio
async def test_su_proxy_passwordless_skips_expect():
    io = RecorderIO()
    await run_proxy(io, Cred(login="svc"), via=ADMIN, host_id="h1")
    assert _without_resync(io.sent) == [("su - svc\n", LogMode.NORMAL)]


@pytest.mark.asyncio
async def test_su_proxy_root_default():
    io = RecorderIO()
    await run_proxy(io, Cred(login=""), via=ADMIN, host_id="h1")
    assert _without_resync(io.sent) == [("su -\n", LogMode.NORMAL)]


@pytest.mark.asyncio
async def test_su_proxy_login_shell_opt_out_sends_bare_su():
    """``params={"login_shell": False}`` reverts one cred to the pre-login-shell form.

    The escape hatch for the ``su -`` default: a cred that must keep the
    caller's environment and cwd (the old bare-``su`` behavior) opts out here
    rather than having to register a whole custom proxy.
    """
    io = RecorderIO()
    cred = Cred(login="svc", proxy="su", params={"login_shell": False})
    await run_proxy(io, cred, via=ADMIN, host_id="h1")
    assert _without_resync(io.sent) == [("su svc\n", LogMode.NORMAL)]


@pytest.mark.asyncio
async def test_su_proxy_login_shell_opt_out_root_default():
    """The opt-out reaches the bare-``su``-to-root form too, not just named logins."""
    io = RecorderIO()
    cred = Cred(login="", proxy="su", params={"login_shell": False})
    await run_proxy(io, cred, via=ADMIN, host_id="h1")
    assert _without_resync(io.sent) == [("su\n", LogMode.NORMAL)]


@pytest.mark.asyncio
async def test_su_proxy_login_shell_true_is_the_default_spelling():
    """An explicit ``login_shell: True`` is the same as omitting it."""
    io = RecorderIO()
    cred = Cred(login="svc", proxy="su", params={"login_shell": True})
    await run_proxy(io, cred, via=ADMIN, host_id="h1")
    assert _without_resync(io.sent) == [("su - svc\n", LogMode.NORMAL)]


def _passwords(io: ModelIO) -> list[str]:
    # A probe is unlogged too (PROBE_LOG); a password is the unlogged send that is not one.
    return [t for t, mode in io.sent if mode is LogMode.NEVER and not is_resync(t)]


@pytest.mark.asyncio
async def test_no_prompt_means_the_password_is_never_sent():
    """A known password must not be typed at a `su` that did not ask for one."""
    io = ModelIO(ShellModel(user="admin", challenges=False))
    await run_proxy(io, MYSQL, via=ADMIN, host_id="h1")
    assert _passwords(io) == []
    assert io.shell.user == "mysql"


@pytest.mark.asyncio
async def test_a_prompt_is_answered_and_the_switch_takes():
    """The common case: `su` challenges, the password answers it, we are mysql."""
    io = ModelIO(ShellModel(user="admin", password="sqlpw", challenges=True))
    await run_proxy(io, MYSQL, via=ADMIN, host_id="h1")
    assert _passwords(io) == ["sqlpw\n"]
    assert io.shell.user == "mysql"


@pytest.mark.asyncio
async def test_a_prompt_with_no_password_names_the_account():
    """Refuse loudly rather than spend authentication attempts guessing."""
    io = ModelIO(ShellModel(user="admin", password="x", challenges=True))
    with pytest.raises(LoginProxyError, match=r"'svc' asked for a password"):
        await run_proxy(io, Cred(login="svc", proxy="su"), via=ADMIN, host_id="h1")
    assert _passwords(io) == []


@pytest.mark.asyncio
async def test_a_rejected_password_is_not_reported_as_success():
    """THE regression the identity probe exists for.

    A wrong password makes `su` report the failure and EXIT, so the shell that
    answers the next liveness probe is the one we started in -- alive, correct,
    and the wrong user. Liveness alone calls that a successful switch; the
    identity in the probe is what makes it a failure.
    """
    io = ModelIO(ShellModel(user="admin", password="the-right-one", challenges=True))
    wrong = Cred(login="mysql", password="the-wrong-one", proxy="su", via="admin")
    with pytest.raises(LoginProxyError, match=r"answered as 'admin', not 'mysql'"):
        await run_proxy(io, wrong, via=ADMIN, host_id="h1")
    assert io.shell.auth_failures == 1, "exactly one attempt, never a retry loop"
    # The probe the outer shell answered establishes only what is missing, so it
    # keeps the outer shell's terminal record (test_exec_terminal.py, on a pty).
    probes = [t for t, _mode in io.sent if is_resync(t)]
    assert probes
    assert all(establish_exec_state(replace=False) in t for t in probes)


@pytest.mark.asyncio
async def test_a_proxy_that_declares_no_prompt_is_never_answered_for():
    """A custom proxy answering its own prompt must not be answered for again.

    Left to the engine, the prompt text the proxy already dealt with is still
    in the buffer; answering it a second time types the password into the new
    shell AS A COMMAND, where it lands in history and in `ps`. Opt-in is what
    prevents that, so this pins that a proxy declaring no prompt gets no
    credential typed on its behalf.
    """
    io = ModelIO(ShellModel(user="admin", challenges=False))

    async def quiet(io_, ctx):
        await io_.send(f"become {ctx.target.login}\n")

    register_login_proxy("quiet-test", quiet)  # no prompt= declared
    try:
        hop = Cred(login="mysql", password="sqlpw", proxy="quiet-test", via="admin")
        io.shell.user = "mysql"  # the proxy's own mechanism did the switch
        await run_proxy(io, hop, via=ADMIN, host_id="h1")
    finally:
        LOGIN_PROXIES.unregister(name="quiet-test")
    assert _passwords(io) == [], "the engine typed a credential for a proxy that never asked"


@pytest.mark.asyncio
async def test_undo_does_not_answer_prompts():
    """`exit` has nothing to ask, so the undo path never offers a credential."""
    io = ModelIO(ShellModel(user="mysql", password="sqlpw", challenges=True))
    io.shell.user = "admin"  # exit landed us back at admin
    await run_undo(io, MYSQL, via=ADMIN, host_id="h1")
    assert _passwords(io) == []


@pytest.mark.asyncio
async def test_run_proxy_wraps_failure_with_context():
    async def boom(io, ctx):
        raise TimeoutError("no prompt")

    register_login_proxy("boom", boom)
    try:
        with pytest.raises(LoginProxyError, match=r"h1.*mysql.*boom"):
            await run_proxy(
                io=RecorderIO(), hop=Cred(login="mysql", proxy="boom"), via=ADMIN, host_id="h1"
            )
    finally:
        LOGIN_PROXIES.unregister(name="boom")


@pytest.mark.asyncio
async def test_run_proxy_unknown_proxy_name_raises_login_proxy_error():
    with pytest.raises(LoginProxyError, match=r"h1.*no-such-proxy"):
        await run_proxy(
            RecorderIO(), Cred(login="mysql", proxy="no-such-proxy"), via=ADMIN, host_id="h1"
        )


@pytest.mark.asyncio
async def test_run_undo_failure_wrapped_with_context():
    async def enter(io, ctx): ...

    async def bad_leave(io, ctx):
        raise RuntimeError("undo went sideways")

    register_login_proxy("bad-undo", enter, undo=bad_leave)
    try:
        with pytest.raises(LoginProxyError, match=r"h1.*mysql.*bad-undo"):
            await run_undo(
                RecorderIO(), Cred(login="mysql", proxy="bad-undo"), via=ADMIN, host_id="h1"
            )
    finally:
        LOGIN_PROXIES.unregister(name="bad-undo")


@pytest.mark.asyncio
async def test_default_undo_sends_exit():
    io = RecorderIO()
    await run_undo(io, MYSQL, via=ADMIN, host_id="h1")
    assert _without_resync(io.sent) == [("exit\n", LogMode.NORMAL)]


@pytest.mark.asyncio
async def test_custom_undo_used_when_registered():
    steps: list[str] = []

    async def enter(io, ctx):
        steps.append("enter")

    async def leave(io, ctx):
        steps.append("leave")

    register_login_proxy("custom", enter, undo=leave)
    try:
        hop = Cred(login="x", proxy="custom")
        await run_proxy(RecorderIO(user="x"), hop, via=ADMIN, host_id="h1")
        await run_undo(RecorderIO(user="admin"), hop, via=ADMIN, host_id="h1")
    finally:
        LOGIN_PROXIES.unregister(name="custom")
    assert steps == ["enter", "leave"]


def test_duplicate_registration_is_loud():
    async def p(io, ctx): ...

    register_login_proxy("dup-test", p)
    try:
        with pytest.raises(ValueError, match="already registered"):
            register_login_proxy("dup-test", p)
    finally:
        LOGIN_PROXIES.unregister(name="dup-test")


@pytest.mark.asyncio
async def test_perform_switch_plain_su_known_cred():
    io = RecorderIO(replies=["Password:"])
    applied = await perform_switch(
        io, [ADMIN], user="admin", password=None, current_user="operator", host_id="h1"
    )
    assert [c.login for c in applied] == ["admin"]
    assert io.sent[0] == ("su - admin\n", LogMode.NORMAL)
    assert io.sent[1] == ("hunter2\n", LogMode.NEVER)


@pytest.mark.asyncio
async def test_perform_switch_unknown_user_ad_hoc():
    io = RecorderIO()
    applied = await perform_switch(
        io, [ADMIN], user="ghost", password=None, current_user="admin", host_id="h1"
    )
    assert [c.login for c in applied] == ["ghost"]
    assert _without_resync(io.sent) == [("su - ghost\n", LogMode.NORMAL)]  # no password known


@pytest.mark.asyncio
async def test_perform_switch_explicit_password_overrides():
    io = RecorderIO(replies=["Password:"])
    await perform_switch(
        io, [ADMIN], user="admin", password="other", current_user="operator", host_id="h1"
    )
    assert io.sent[1] == ("other\n", LogMode.NEVER)


@pytest.mark.asyncio
async def test_perform_switch_recurses_through_via():
    io = RecorderIO(replies=["Password:", "Password:"])
    applied = await perform_switch(
        io, [ADMIN, MYSQL], user="mysql", password=None, current_user="operator", host_id="h1"
    )
    assert [c.login for c in applied] == ["admin", "mysql"]
    meaningful = _without_resync(io.sent)
    assert meaningful[0][0] == "su - admin\n"  # via first
    assert meaningful[2][0] == "su - mysql\n"  # then the proxy


@pytest.mark.asyncio
async def test_perform_switch_resolves_the_target_under_the_given_protocol():
    """One login, two scopes: the term decides which password answers `su`.

    A switch happens inside a term session, so `admin` with a telnet-scoped
    password must be sent THAT password over telnet. Without the protocol the
    lookup returns the unscoped entry and the unix password is typed at the
    telnet session's prompt -- a failed switch, and a password sent to a
    prompt it does not open.
    """
    tn_admin = Cred(login="admin", password="tn-pw", protocols=["telnet"])
    io = RecorderIO(replies=["Password:"])
    await perform_switch(
        io,
        [ADMIN_UNIX, tn_admin],
        user="admin",
        password=None,
        current_user="operator",
        host_id="h1",
        protocol="telnet",
    )
    assert io.sent[1] == ("tn-pw\n", LogMode.NEVER)


@pytest.mark.asyncio
async def test_perform_switch_without_a_protocol_keeps_the_by_login_lookup():
    tn_admin = Cred(login="admin", password="tn-pw", protocols=["telnet"])
    io = RecorderIO(replies=["Password:"])
    await perform_switch(
        io,
        [ADMIN_UNIX, tn_admin],
        user="admin",
        password=None,
        current_user="operator",
        host_id="h1",
    )
    assert io.sent[1] == ("unix-pw\n", LogMode.NEVER)


@pytest.mark.asyncio
async def test_perform_switch_skips_via_when_already_there():
    io = RecorderIO(replies=["Password:"])
    applied = await perform_switch(
        io, [ADMIN, MYSQL], user="mysql", password=None, current_user="admin", host_id="h1"
    )
    assert [c.login for c in applied] == ["mysql"]


# ---------------------------------------------------------------------------
# _resync_shell — the post-transition marker-echo handshake itself
# ---------------------------------------------------------------------------


class _FlakyResyncIO:
    """ProxyIO fake whose expect() times out a fixed number of times first.

    Each send() is recorded so a test can confirm one echo probe is sent per
    attempt; expect() alternates between the two suppressed timeout types
    (``TimeoutError`` and ``asyncio.TimeoutError``) while "failing", proving
    ``_resync_shell`` tolerates either.

    ``sleep_on_fail`` makes a "failing" call actually await ``timeout`` before
    raising, like a real round-trip that timed out — needed for a deadline
    test: without it, this fake's instant (non-sleeping) failures let
    ``confirm_live``'s tight retry loop burn through any fixed ``fail_times``
    faster than a short deadline elapses, reaching a spurious "success" on the
    call after (mirrors ``_FakeIO.sleep_on_fail`` in ``test_shell_liveness.py``).
    """

    def __init__(self, fail_times: int, sleep_on_fail: bool = False) -> None:
        self.sent: list[str] = []
        self._fail_times = fail_times
        self._calls = 0
        self._sleep_on_fail = sleep_on_fail

    async def send(self, text: str, *, log: LogMode = LogMode.NORMAL) -> None:

        text = reveal(text)  # what the transport writes
        self.sent.append(text)

    async def expect(
        self, pattern: str, timeout: float = 10.0, *, log: LogMode = LogMode.NORMAL
    ) -> str:
        self._calls += 1
        if self._calls <= self._fail_times:
            if self._sleep_on_fail:
                await asyncio.sleep(timeout)
            if self._calls % 2:
                raise TimeoutError("prompt lost in the flush window")
            raise asyncio.TimeoutError("prompt lost in the flush window")
        # A REAL reply, rendered from the marker the caller is asking about.
        # Echoing the pattern object back satisfied "expect returned", but the
        # engine now reads what it gets -- it has to tell a probe reply from a
        # credential prompt -- so a fake that answers with a regex's repr
        # would never confirm.
        marker = re.search(r"__OTTO_[0-9a-f]+_RECOVER__", pattern.pattern)
        assert marker, f"not a resync probe pattern: {pattern.pattern!r}"
        return f"\n{marker.group(0)}0__admin__\n"


@pytest.mark.asyncio
async def test_resync_shell_retries_past_timeouts_then_succeeds():
    io = _FlakyResyncIO(fail_times=2)
    await _resync_shell(io, host_id="h1", hop_login="mysql")
    # 2 failed attempts, the one that landed, and the closing probe's read:
    # the attempts shared one marker, so the match may have been an earlier
    # send's answer, and the closing probe reads the later ones off the line.
    assert io._calls == 4
    assert len(io.sent) == 4
    assert len(set(io.sent[:3])) == 1, "every resend of one resync carries the same marker"
    assert io.sent[3] != io.sent[0], "the closing probe carries markers of its own"


@pytest.mark.asyncio
async def test_resync_shell_raises_login_proxy_error_when_deadline_elapses(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(login_proxy, "RESYNC_DEADLINE", 0.05)  # short deadline for the test
    # sleep_on_fail: each failed attempt consumes real wall-clock time (like a
    # genuine timed-out round-trip), so the retry loop can't spin past
    # fail_times faster than the deadline elapses — see the fake's docstring.
    io = _FlakyResyncIO(fail_times=999, sleep_on_fail=True)  # never lands
    with pytest.raises(LoginProxyError, match=r"h1.*resync.*mysql"):
        await _resync_shell(io, host_id="h1", hop_login="mysql")
    assert io._calls >= 1  # it probed; the deadline (not a fixed count) ended it


def test_the_resync_answer_reads_the_work_mark():
    """The entry proof reads the shell's ``$-``, then its readback (``1`` or empty), then ``.``."""
    m = SessionMarkers.for_session(session_id="cafef00d")
    reads = _identity_pattern(m, reads_work_mark=True)
    owned = reads.search(f"{m.recover}0__u__569XZim__1.")
    unowned = reads.search(f"{m.recover}0__u__himrBH__.")
    assert owned is not None
    assert unowned is not None
    assert (owned.group(2), owned.group(3), owned.group(4)) == ("u", "569XZim", "1")
    assert (unowned.group(2), unowned.group(3), unowned.group(4)) == ("u", "himrBH", "")
    assert reads.search(f"{m.recover}0__u__im__") is None  # cut before its end: not yet read
    lines = BashFrame().work_shell(prefix="")
    with pytest.raises(ValueError, match="shell_prefix must be empty"):
        _identity_probe(m, "p; ", work=lines)
    # Without the lines, the probe and its pattern are the switch's, byte for byte.
    assert _identity_pattern(m).pattern == re.escape(m.recover) + r"(\d+)__(.*?)__"
    assert _identity_probe(m, "p; ") == whole_line_echo(
        m.recover,
        RECOVER_SUFFIX,
        f"p; {establish_exec_state(replace=False)}; ",
        after="$?__$(id -un)__",
    )
    # The entry proof leads, as every line typed into the person's shell does.
    assert _identity_probe(m, "", work=lines) == lines.lead + whole_line_echo(
        m.recover,
        RECOVER_SUFFIX,
        f"{lines.proof}{establish_exec_state(replace=False)}; ",
        after=f"$?__$(id -un)__$-__{lines.readback}.",
    )


# ---------------------------------------------------------------------------
# History suppression across a login-proxy transition
# ---------------------------------------------------------------------------

_QUIET = BashFrame().quiet_history()


def _anchored_and_quiet(probe: str) -> bool:
    """The probe opens with its anchor, and suppression rides right after it."""
    return (
        probe.startswith(_RESYNC_ANCHOR)
        and probe.index(_QUIET) == len(_RESYNC_ANCHOR)
        and probe.endswith("$?__$(id -un)__; unset __otto_probe\n")
    )


@pytest.mark.asyncio
async def test_resync_probe_opens_with_the_anchor_and_carries_suppression_after_it():
    # `su` spawns a NEW shell that re-reads rc files, so HISTFILE resets to its
    # default. The payload has to RIDE the probe: sent afterwards, otto's own
    # resync echoes would already be in the elevated user's history. It rides
    # AFTER the anchor, so a probe whose head su flushed prints no marker at
    # all and is sent again whole, suppression included (#761).
    io = RecorderIO(["Password:"])
    await run_proxy(io, MYSQL, via=ADMIN, host_id="h1", shell_prefix=_QUIET)
    probes = io.resync_probes()
    assert probes
    assert all(_anchored_and_quiet(p) for p in probes), probes


@pytest.mark.asyncio
async def test_resync_probe_still_ends_in_the_echo_proof_probe():
    # Suppression must not displace the exit-code probe confirm_live matches on.
    io = RecorderIO(["Password:"])
    await run_proxy(io, MYSQL, via=ADMIN, host_id="h1", shell_prefix=_QUIET)
    # Still echo-proof ($? cannot be faked by an echo of the probe text), and
    # now also identity-bearing -- both must survive the suppression prefix.
    assert all(
        p.rstrip("\n").endswith("$?__$(id -un)__; unset __otto_probe") for p in io.resync_probes()
    )


@pytest.mark.asyncio
async def test_resync_probe_untouched_by_default():
    # With history kept, the probe is the anchor and the echo, nothing else.
    io = RecorderIO(["Password:"])
    await run_proxy(io, MYSQL, via=ADMIN, host_id="h1")
    probes = io.resync_probes()
    assert probes
    assert all(p.startswith(_RESYNC_ANCHOR) and "HISTFILE" not in p for p in probes)
    # A probe and the read that waits for its reply are unlogged (#1888).
    assert all(mode is LogMode.NEVER for text, mode in io.sent if is_resync(text))
    assert LogMode.NEVER in io.expected_logs


@pytest.mark.asyncio
async def test_undo_resync_also_carries_suppression():
    # Returning via `exit` lands in a shell otto already quieted, but the undo
    # path shares the resync and the payload is idempotent — so it rides along
    # rather than special-casing direction.
    io = RecorderIO()
    await run_undo(io, MYSQL, via=ADMIN, host_id="h1", shell_prefix=_QUIET)
    assert all(_anchored_and_quiet(p) for p in io.resync_probes())


@pytest.mark.asyncio
async def test_perform_switch_threads_suppression_through_every_hop():
    # A multi-hop via-chain must quiet each new shell, not just the last.
    io = RecorderIO(["Password:", "Password:"])
    await perform_switch(io, [ADMIN, MYSQL], "mysql", None, "admin", "h1", shell_prefix=_QUIET)
    probes = io.resync_probes()
    assert probes
    assert all(_anchored_and_quiet(p) for p in probes)


@pytest.mark.asyncio
async def test_a_prompt_slower_than_the_settle_is_still_waited_for(monkeypatch):
    """A `su` that challenges LATE must not have a probe typed at its prompt.

    The prompt watch is deliberately longer than the tty-flush settle, for
    exactly this: a loaded host, or a PAM stack that takes its time, raises the
    prompt after the flush window has closed. If otto probed at that moment the
    probe line would be read AS THE PASSWORD -- one real authentication failure
    on the account, followed by an identity mismatch blaming a rejected
    password for a password that was never sent.

    The real settle is restored here (the module fixture zeroes it for speed
    everywhere else) so the two windows are the ones that ship, and the shell
    stays silent for a span that falls BETWEEN them. Shortening the watch back
    to the settle sends a probe first and turns this red.
    """
    monkeypatch.setattr(login_proxy, "_RESYNC_SETTLE", _REAL_SETTLE)
    late = (_REAL_SETTLE + login_proxy._PROMPT_WATCH) / 2
    assert _REAL_SETTLE < late < login_proxy._PROMPT_WATCH

    class LatePromptIO(ModelIO):
        """A shell whose `su` takes its time to challenge."""

        def __init__(self) -> None:
            super().__init__(ShellModel(user="admin", password="sqlpw", challenges=True))
            self.opened = asyncio.get_running_loop().time()

        async def expect(
            self, pattern, timeout: float = 10.0, *, log: LogMode = LogMode.NORMAL
        ) -> str:
            # SILENT until `late`, then whatever the shell has to say -- and it
            # must not time out on the caller's behalf before then. Raising
            # early is what a shell does when it will never speak, and the
            # engine reads that as "no prompt is coming" and starts probing:
            # the fake would have hidden the very window under test.
            elapsed = asyncio.get_running_loop().time() - self.opened
            remaining = timeout - max(0.0, late - elapsed)
            if remaining <= 0:  # the caller gives up before this shell speaks
                await asyncio.wait_for(asyncio.Event().wait(), timeout)
                raise AssertionError("unreachable")
            if elapsed < late:
                await asyncio.sleep(late - elapsed)
            return await super().expect(pattern, remaining)

    io = LatePromptIO()
    await run_proxy(io, MYSQL, via=ADMIN, host_id="h1")

    assert _passwords(io) == ["sqlpw\n"]
    assert io.shell.user == "mysql"
    assert io.shell.auth_failures == 0

    written = [t for t, _ in io.sent]
    first_probe = next((i for i, t in enumerate(written) if is_resync(t)), len(written))
    assert written.index("sqlpw\n") < first_probe, (
        f"a probe was typed at the password prompt: {written}"
    )


@pytest.mark.asyncio
async def test_a_shell_that_cannot_name_itself_still_resyncs():
    """A userland with no `id -un` degrades to liveness, it does not fail.

    ``$(id -un)`` expands to NOTHING where the applet is missing, so the reply
    arrives well-formed but anonymous. That must leave otto exactly where it
    stood before identity was proven at all — refusing the switch instead
    would break every host the probe simply cannot interrogate, which is the
    opposite of what an added check is for.
    """

    class AnonymousIO(RecorderIO):
        """A shell that answers probes but will not say who it is."""

        async def expect(
            self, pattern, timeout: float = 10.0, *, log: LogMode = LogMode.NORMAL
        ) -> str:
            reply = await super().expect(pattern, timeout)
            return re.sub(r"__[^_]*__$", "____", reply) if reply else reply

    io = AnonymousIO()
    await run_proxy(io, MYSQL, via=ADMIN, host_id="h1")  # must not raise
    assert io.resync_probes()


@pytest.mark.asyncio
async def test_a_root_caller_is_not_watched_for_a_prompt_it_cannot_get():
    """From root, `su` does not challenge — so otto must not wait to find out.

    The wait is the whole cost: measured on the bed, arming it for a hop that
    cannot be challenged added ~0.2s to every such switch. Whether `su` asks is
    a property of WHO IS ASKING, and otto already knows that, so this is a
    decision rather than an observation.
    """
    io = RecorderIO(user="root")
    await run_proxy(io, MYSQL, via=Cred(login="root"), host_id="h1")
    assert not any(text == f"{MYSQL.password.get_secret_value()}\n" for text, _ in io.sent), (
        "sent a password to a `su` that never asks"
    )


@pytest.mark.asyncio
async def test_an_unknown_caller_is_still_watched():
    """An empty via login is UNKNOWN, and must never be read as root.

    `via.login or "root"` makes those two indistinguishable, and defaults the
    unknown case to the unsafe side: answering disarmed for a hop that is in
    fact challenged. Unknown costs the watch; that is the right price.
    """
    io = RecorderIO(replies=["Password:"], user="", prompts=True)
    await run_proxy(io, MYSQL, via=Cred(login=""), host_id="h1")
    assert any(text == f"{MYSQL.password.get_secret_value()}\n" for text, _ in io.sent), (
        "an unidentified caller was treated as root and left unanswered"
    )


@pytest.mark.asyncio
async def test_a_host_that_challenges_root_can_force_the_watch_back_on():
    """The escape hatch for a PAM stack without `pam_rootok`."""
    forced = replace(MYSQL, params={**MYSQL.params, "expect_prompt": True})
    io = RecorderIO(replies=["Password:"], user="root", prompts=True)
    await run_proxy(io, forced, via=Cred(login="root"), host_id="h1")
    assert any(text == f"{forced.password.get_secret_value()}\n" for text, _ in io.sent), (
        "params={'expect_prompt': True} did not re-arm the prompt watch"
    )


class _SlowPromptIO:
    """A host that raises its credential prompt LATE, after a startup pause.

    Models the window that matters: between otto's ``su`` line and the prompt,
    ``su`` is starting up and its terminal is live. Anything otto writes into
    that window is either discarded by su's typeahead flush or read AS THE
    PASSWORD, and which one happens is a matter of microseconds.
    """

    def __init__(self, delay: float, target: str = "mysql") -> None:
        self.delay, self.target = delay, target
        self.sent: list[str] = []
        self.wrote_into_startup_window: list[str] = []
        self._su_at: float | None = None
        self._prompted = False

    async def send(self, text: str, *, log: LogMode = LogMode.NORMAL) -> None:

        text = reveal(text)  # what the transport writes
        self.sent.append(text)
        if text.startswith("su"):
            self._su_at = asyncio.get_running_loop().time()
        elif self._su_at is not None and not self._prompted:
            self.wrote_into_startup_window.append(text)

    def _reply_now(self, pattern) -> str | None:
        """What this host has to say RIGHT NOW, or None while it is still quiet.

        Split out from the wait so the waiting itself can be
        :func:`~otto.utils.wait_for_async` rather than a hand-rolled poll: the
        state machine is the interesting part, the loop is not (gate G6).
        """
        loop = asyncio.get_running_loop()
        if self._su_at is None or loop.time() - self._su_at < self.delay:
            return None  # su is still starting up; the prompt is not out yet
        if not self._prompted:
            self._prompted = True
            return "Password:" if pattern.search("Password:") else None
        if not any(t.strip() == "sqlpw" for t in self.sent):
            return None
        for text in reversed(self.sent):
            if is_resync(text):
                reply = f"{probe_marker(text)}0__{self.target}__"
                return reply if pattern.search(reply) else None
        return None

    async def expect(self, pattern, timeout: float = 10.0, *, log: LogMode = LogMode.NORMAL) -> str:
        seen: list[str] = []

        def answered() -> bool:
            reply = self._reply_now(pattern)
            if reply is None:
                return False
            seen.append(reply)
            return True

        # WaitTimeoutError IS a TimeoutError, which is what a real `expect`
        # raises and what the resync suppresses — so expiry stays in contract.
        await wait_for_async(
            answered,
            timeout,
            interval=0.005,
            on_timeout=lambda: "slow-prompt host said nothing before the deadline",
        )
        return seen[0]


@pytest.mark.asyncio
async def test_a_slow_prompt_is_waited_for_rather_than_probed_over():
    """otto must not write into the window where `su` is still starting up.

    A host that takes a moment to raise its prompt used to get otto's first
    resync probe typed into that window. Two things could then happen, decided
    by microseconds: `su` flushes the typeahead and all is well, or it reads
    the probe AS THE PASSWORD, fails the authentication and EXITS -- leaving a
    stale `Password:` on screen with the CALLER's shell behind it. Answering
    that stale prompt puts the password into the caller's shell as a command,
    in its history and in `ps`.

    The identity assertion notices the failed switch, but noticing does not
    un-send a password. So the guarantee has to be that nothing is written
    before the prompt is due at all -- which is affordable precisely because
    otto only waits when it knows a prompt is coming.
    """
    io = _SlowPromptIO(delay=0.7)
    await run_proxy(io, MYSQL, via=Cred(login="admin"), host_id="h1")

    assert io.wrote_into_startup_window == [], (
        "otto wrote into su's startup window, where the write can be eaten as "
        f"the password: {io.wrote_into_startup_window}"
    )
    assert sum(1 for t in io.sent if t.strip() == "sqlpw") == 1, "password not sent exactly once"


@pytest.mark.asyncio
async def test_a_prompt_that_comes_once_no_probe_fits_is_still_probed_past(monkeypatch):
    """A credential prompt that appears while the resync can only wait.

    The resync sends only as many unanswered probes as fit the terminal's input
    queue, then waits for the last one's answer. A prompt that appears during
    that wait took the waiting probe as its answer: the password is typed, and
    a new probe must follow it, or the resync ends with the switch never proved.
    """
    monkeypatch.setattr(login_proxy, "_PROMPT_WATCH", 0.0)

    class LatePrompt:
        """Silent for the one probe that fits, a prompt in the wait after it, then a real shell."""

        def __init__(self, clock) -> None:
            self.clock = clock
            self.sent: list[str] = []
            self.reads_since_probe = 0
            self.prompted_in_a_wait_of: float | None = None

        async def send(self, text, *, log: LogMode = LogMode.NORMAL) -> None:
            self.sent.append(reveal(text))

        async def expect(self, pattern, timeout: float = 10.0, *, log=LogMode.NORMAL) -> str:
            if "sqlpw\n" in self.sent and is_resync(self.sent[-1]):
                return f"{probe_marker(self.sent[-1])}0__mysql__"
            if any(is_resync(t) for t in self.sent):
                self.reads_since_probe += 1
            if self.reads_since_probe == 2 and self.prompted_in_a_wait_of is None:
                self.prompted_in_a_wait_of = timeout
                return "Password:"
            self.clock.advance(timeout)
            raise asyncio.TimeoutError

    with stepped_loop_clock() as clock:
        io = LatePrompt(clock)
        answer = await _resync_shell(
            io,
            host_id="h1",
            hop_login="mysql",
            shell_prefix=f": {'x' * 2800}; ",  # a probe of which one fits the queue
            prompt="Password:",
            password=SecretStr("sqlpw"),
        )
    assert answer.user == "mysql"
    probes = [t for t in io.sent if is_resync(t)]
    assert 2 * len(probes[0].encode()) > 4095  # no second one fitted beside the first
    # The prompt came in the read that only waits: it had what was left of the
    # deadline, not one probe interval.
    assert io.prompted_in_a_wait_of is not None
    assert io.prompted_in_a_wait_of > 2 * login_proxy._RESYNC_PROBE_TIMEOUT
    assert io.sent.count("sqlpw\n") == 1
    after = io.sent[io.sent.index("sqlpw\n") + 1 :]
    assert len(after) == 1, after
    assert is_resync(after[0]), after
    assert len(probes) == 2


# ---------------------------------------------------------------------------
# Per-protocol scope (spec 2026-09-13 cred-scope §3)
# ---------------------------------------------------------------------------

UNIX_ADMIN = Cred(login="admin", password="unix-pw")
UNIX_MYSQL = Cred(login="mysql", password=None, proxy="su", via="admin")
FTP_ADMIN = Cred(login="admin", password="ftp-pw", protocols=["ftp"])
FTP_USER = Cred(login="ftpuser", password="ftp-only", protocols=["ftp"])
TELNET_ROOT = Cred(login="root", password="tn", protocols=["telnet"])


def test_cred_defaults_to_unscoped_list():
    assert Cred(login="x").protocols == []
    assert isinstance(Cred(login="x").protocols, list)


def test_cred_identity_is_login_when_unscoped_and_login_plus_sorted_scope_otherwise():
    assert cred_identity("admin", []) == "admin"
    assert cred_identity("admin", ["ftp"]) == "admin [ftp]"
    assert cred_identity("root", ["telnet", "ssh"]) == "root [ssh, telnet]"


class TestDefaultLogin:
    def test_first_entry_wins_with_no_scope(self):
        assert default_login([UNIX_ADMIN, UNIX_MYSQL], "ssh") == "admin"
        assert default_login([UNIX_ADMIN, UNIX_MYSQL], "ftp") == "admin"

    def test_scoped_entry_ahead_of_an_unscoped_one_wins_its_protocol_only(self):
        assert default_login([FTP_USER, UNIX_ADMIN], "ftp") == "ftpuser"
        assert default_login([FTP_USER, UNIX_ADMIN], "ssh") == "admin"

    def test_scoped_entry_behind_an_unscoped_one_is_never_the_default(self):
        assert default_login([UNIX_ADMIN, FTP_USER], "ftp") == "admin"
        assert default_login([UNIX_ADMIN, FTP_USER], "ssh") == "admin"

    def test_a_protocol_nothing_applies_to_is_loginless(self):
        assert default_login([], "ssh") == ""
        assert default_login([FTP_USER], "ssh") == ""
        assert default_login([FTP_USER, TELNET_ROOT], "ssh") == ""

    def test_order_decides_between_two_entries_that_both_apply(self):
        assert default_login([TELNET_ROOT, UNIX_ADMIN], "telnet") == "root"
        assert default_login([UNIX_ADMIN, TELNET_ROOT], "telnet") == "admin"

    def test_cred_for_resolves_a_same_login_pair_per_protocol(self):
        # The pick is a LOGIN, and this pair spells it the same way twice, so
        # which of the two creds (and so which password) that login stands for
        # is the scope-aware lookup's answer, not the order rule's.
        creds = [FTP_ADMIN, UNIX_ADMIN]
        assert cred_for(creds, "admin", protocol="ftp") is FTP_ADMIN
        assert cred_for(creds, "admin", protocol="ssh") is UNIX_ADMIN


class TestScopeAwareLookup:
    def test_cred_for_without_a_protocol_prefers_the_unscoped_entry_then_first_match(self):
        assert cred_for([FTP_ADMIN, UNIX_ADMIN], "admin") is UNIX_ADMIN
        assert cred_for([FTP_ADMIN], "admin") is FTP_ADMIN
        assert cred_for([UNIX_ADMIN], "ghost") is None

    def test_cred_for_with_a_protocol_prefers_the_scoped_entry_then_the_unscoped(self):
        assert cred_for([UNIX_ADMIN, FTP_ADMIN], "admin", protocol="ftp") is FTP_ADMIN
        assert cred_for([UNIX_ADMIN, FTP_ADMIN], "admin", protocol="telnet") is UNIX_ADMIN
        assert cred_for([FTP_ADMIN], "admin", protocol="telnet") is None

    def test_via_resolves_same_scope_first_then_unscoped(self):
        tn_admin = Cred(login="admin", password="tn-pw", protocols=["telnet"])
        tn_root = Cred(login="root", proxy="su", via="admin", protocols=["telnet"])
        direct, hops = resolve_chain(
            [UNIX_ADMIN, tn_admin, tn_root], target_login="root", protocol="telnet"
        )
        assert direct is tn_admin
        assert hops == [tn_root]
        # No same-scope admin: falls to the unscoped one.
        direct, _ = resolve_chain([UNIX_ADMIN, tn_root], target_login="root", protocol="telnet")
        assert direct is UNIX_ADMIN

    def test_via_existing_only_in_a_foreign_scope_fails_loud(self):
        tn_root = Cred(login="root", proxy="su", via="admin", protocols=["telnet"])
        with pytest.raises(LoginProxyError, match="missing or cyclic 'via'"):
            resolve_chain([FTP_ADMIN, tn_root], target_login="root", protocol="telnet")

    def test_a_proxied_cred_scoped_to_ftp_resolves_to_its_direct_end(self):
        ftp_svc = Cred(login="svc", proxy="su", via="admin", protocols=["ftp"])
        direct, hops = resolve_chain([UNIX_ADMIN, ftp_svc], target_login="svc", protocol="ftp")
        assert direct is UNIX_ADMIN
        assert hops == [ftp_svc]

    def test_default_direct_prefers_a_candidate_for_the_protocol(self):
        # via omitted: the chain starts from the first proxy-less CANDIDATE, scoped first.
        tn_admin = Cred(login="tadmin", password="tn", protocols=["telnet"])
        tn_root = Cred(login="root", proxy="su", protocols=["telnet"])
        direct, _ = resolve_chain(
            [UNIX_ADMIN, tn_admin, tn_root], target_login="root", protocol="telnet"
        )
        assert direct is tn_admin
        direct, _ = resolve_chain([UNIX_ADMIN, tn_root], target_login="root", protocol="telnet")
        assert direct is UNIX_ADMIN

    def test_default_direct_without_a_protocol_falls_back_to_any_proxyless_cred(self):
        # No protocol and no unscoped proxy-less cred: the old unconditional
        # fallback still applies rather than leaving the chain unresolved.
        ftpadmin = Cred(login="ftpadmin", password="x", protocols=["ftp"])
        root = Cred(login="root", proxy="su", protocols=["ftp"])
        direct, hops = resolve_chain([ftpadmin, root], target_login="root")
        assert direct is ftpadmin
        assert hops == [root]
