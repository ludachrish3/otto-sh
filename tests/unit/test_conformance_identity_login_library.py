"""The library login's identity contract, on scripted logins: no host and no child.

The contract itself runs only on the bed (``tests/conformance/_venue.py``). Here its table
of logins, its known failure and each part's judge are driven with a login seen as the bed
showed it and with each way it could go wrong, and the item and its control are run whole on
those. The machinery it shares with the command line's login contract is tested in
``test_conformance_identity_login.py``, and the child's library form at the end of this file.
"""

import contextlib
import dataclasses
import functools
import json
import re

import pytest

from otto.host.identity import ROOT_LOGIN
from otto.result import CommandResult, Results
from otto.utils import Status
from tests._fixtures.leg_cells import modelled_leg
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.profiles import Cell
from tests._fixtures.support_matrix import row_of
from tests.conformance import _bed, _login_child, _login_seen, _login_session
from tests.conformance import test_identity_login_as_user_contract as block_contract
from tests.conformance import test_identity_login_library_contract as contract
from tests.conformance._bed import bed_space
from tests.conformance._entry import CHAINED, OWN_CREDENTIAL, PROXIED, leg_of, project
from tests.conformance._expected import ExpectedError
from tests.conformance._halves import InstrumentError
from tests.conformance._login_seen import (
    CLOSING_NOTICE,
    ESCAPE_ENDED,
    Ending,
    Left,
    LoginSeen,
    dropped_left,
)
from tests.conformance._mints import watch_mints
from tests.conformance._obligations import items_of
from tests.conformance._owned_files import OwnedFileError
from tests.conformance._parts import NOT_THE_KNOWN, Parts, PartsFailed
from tests.conformance._promise import known_failure
from tests.conformance._resolved import ProxyUser, ResolvedCell, SudoFact
from tests.conformance._vocabulary import POSIX, ZEPHYR_SHELLS

_LOGIN, _OTHER, _MIDDLE = "scripted", "scripted-other", "scripted-middle"
_BARE = "scripted-bare"
_ROWS = {
    contract: "identity-login-library",
    block_contract: "identity-login-library-as-user",
}
_CONTROL = contract.test_control_another_account_a_skipped_hop_or_an_open_shell_is_refused
_RUN = contract.test_a_library_login_lands_as_the_user_it_is_for
_BLOCK_RUN = block_contract.test_a_library_login_inside_as_user_is_the_blocks_user
_BLOCK_CONTROL = block_contract.test_control_the_hosts_own_login_is_not_the_blocks_user


def _unopened():
    raise AssertionError("these tests open no host")


def _cell(*, legs: "tuple[str, ...]" = (PROXIED, CHAINED), **facts) -> ResolvedCell:
    """A unix ``ssh`` cell whose login reaches a second user and a proxy user, with *legs*."""
    sudo = SudoFact(asks_password=False, may_sudo=True, keeps_timestamp=True)
    base = ResolvedCell(
        cell=Cell("scripted", "ssh", "transfer"),
        kind="bed-unix",
        open_host=_unopened,
        remote_scratch=None,
        vocabulary=POSIX,
        entry="login",
        family="unix",
        login=_LOGIN,
        switch_user=_OTHER,
        switch_user_direct=True,
        switch_user_sudo=sudo,
        login_sudo=sudo,
        proxy_users=(ProxyUser(login=_MIDDLE, proxy="sudo-su-shell", via=_LOGIN),),
    )
    base = dataclasses.replace(base, **facts)
    built = {leg: modelled_leg(base, leg, _unopened, middle=_MIDDLE) for leg in legs}
    return dataclasses.replace(base, proxied=built.get(PROXIED), chained=built.get(CHAINED))


def _items(resolved: ResolvedCell) -> "list[ResolvedCell]":
    """The cells of the library row's items on *resolved*."""
    return items_of(row_of("identity-login-library"), [resolved])


def _logins_made(resolved: ResolvedCell) -> "list[contract.LibraryLogin]":
    """The login of each of those items, then that of the ``as_user()`` row's."""
    made = [contract.login_of(cell) for cell in _items(resolved)]
    if block_contract.applicable_cell(resolved):
        made.append(contract.block_login(resolved))
    return [login for login in made if login is not None]


def _made(resolved: ResolvedCell) -> "dict[tuple[str, str], contract.LibraryLogin]":
    """Each login by its leg and its prefix: two legs' logins have one prefix."""
    return {_key(login): login for login in _logins_made(resolved)}


def _key(login: "contract.LibraryLogin") -> "tuple[str, str]":
    return login.cell.leg, login.prefix


_ON_PROXIED, _ON_CHAINED, _IN_BLOCK = (
    (PROXIED, "login"),
    (CHAINED, "login"),
    ("", "block/login"),
)
_REFUSED = ("", "refused/login")

# --------------------------------------------------------------------------
# The table of logins, its parts, its domain and what the filed defects break
# --------------------------------------------------------------------------


def test_each_path_leg_and_the_block_is_an_item_and_names_its_parts():
    made = _logins_made(_cell())
    assert [(_key(m), m.owed, m.block, m.switched_from) for m in made] == [
        (_ON_PROXIED, _OTHER, None, _LOGIN),
        (_ON_CHAINED, _OTHER, None, _MIDDLE),
        (_IN_BLOCK, _OTHER, _OTHER, None),
    ]
    names = [contract.part_name(m, kind) for m in made for kind in contract.part_kinds(m)]
    assert names == [
        *(f"login/{kind}" for kind in ("is-user", "path", "left")),
        *(f"login/{kind}" for kind in ("is-user", "path", "left")),
        "block/login/is-user",
    ]


def test_the_own_credential_leg_makes_no_login():
    base = _cell()
    own = modelled_leg(base, OWN_CREDENTIAL, _unopened)
    with_own = dataclasses.replace(base, own_credential=own)
    assert [_key(m) for m in _logins_made(with_own)] == [*_made(base)]


@pytest.mark.parametrize("second", [ROOT_LOGIN, _LOGIN, None], ids=["root", "login", "none"])
def test_the_block_s_user_is_another_with_a_login_of_their_own(second):
    """Never root, the cell's own login, or the proxy user the cell names beside them."""
    assert contract.block_user(_cell(legs=())) == _OTHER
    assert contract.block_user(_cell(legs=(), switch_user=second)) is None


@pytest.mark.parametrize(
    ("module", "at", "part", "issue"),
    [
        (contract, 1, "login/left", 1995),
        (contract, 2, "login/left", 1995),
        (contract, 0, "refused/login/refused", 1823),
        (block_contract, 0, "block/login/is-user", 2320),
    ],
    ids=["proxied", "chained", "refused", "block"],
)
def test_the_known_failure_of_an_item_is_its_own_login_s_one_part(module, at, part, issue):
    resolved = _bare_cell()
    cell = _items(resolved)[at] if module is contract else resolved
    known = known_failure(cell, _ROWS[module])
    assert known is not None
    assert known.raises.parts == {part}
    assert re.findall(r"#\d+", known.reason) == [f"#{issue}"]


def test_the_domain_leaves_out_a_hooked_cell_and_a_cell_with_no_login_to_make():
    """The cell's own login is the command line's contract's; the block is asked on it alone."""
    base = _cell()
    assert not contract.applicable_cell(base)
    assert block_contract.applicable_cell(base)
    for leg in _items(base):
        assert leg.leg
        assert not contract.applicable_cell(dataclasses.replace(leg, hooked=True))
        assert not block_contract.applicable_cell(leg)
    assert not block_contract.applicable_cell(dataclasses.replace(base, hooked=True))
    nobody = _cell(legs=(), switch_user=None, proxy_users=())
    assert not _made(nobody)


def test_the_bed_s_cells_are_the_unix_guests_over_ssh_and_telnet():
    """The unix consoles are out though a user could be named there, and BusyBox reaches no
    one. Every Zephyr board owes the one login it can be asked."""
    within = [cell for cell in project(bed_space()) if _made(cell)]
    found = {(c.cell.element, c.cell.term): [*_made(c)] for c in within}
    made = [_REFUSED, _ON_PROXIED, _ON_CHAINED, _IN_BLOCK]
    boards = {(c.cell.element, c.cell.term) for c in bed_space() if c.kind == _bed.BED_ZEPHYR}
    assert len(boards) == 7
    assert found == {
        **{(guest, term): made for guest in ("test1", "test2", "test3") for term in _TERMS},
        **{board: [("", "login")] for board in boards},
    }


def _bare_cell(**facts) -> ResolvedCell:
    """:func:`_cell` declaring a login the server refuses."""
    return _cell(server_refused_users=(_BARE,), **facts)


def _board() -> ResolvedCell:
    """An embedded host: no login, no other user, one client."""
    return ResolvedCell(
        cell=Cell("scripted-board", "telnet", "console"),
        kind="bed-zephyr",
        open_host=_unopened,
        remote_scratch=None,
        vocabulary=next(iter(ZEPHYR_SHELLS.values())),
        entry="login",
        family="embedded",
    )


def test_a_user_the_server_refuses_is_named_on_the_cell_s_own_login_and_owed_a_refusal():
    """One part."""
    bare = _made(_bare_cell())[_REFUSED]
    assert (bare.named, bare.block, bare.cell.leg, bare.by_exit) == (_BARE, None, "", False)
    assert contract.part_kinds(bare) == ["refused"]


def test_an_embedded_host_owes_one_login_that_opens_and_no_failure_of_it_is_expected():
    board = _board()
    (login,) = _logins_made(board)
    assert (login.prefix, login.owed, login.by_exit) == ("login", None, False)
    assert contract.part_kinds(login) == ["opens"]
    assert contract.applicable_cell(board)
    assert known_failure(board, "identity-login-library") is None


_TERMS = ("ssh", "telnet")

# --------------------------------------------------------------------------
# A login seen, honest and as the filed defects leave it
# --------------------------------------------------------------------------


def _value(output: str, *, timed_out: bool = False) -> CommandResult:
    status = Status.Error if timed_out else Status.Success
    return CommandResult(
        status=status,
        output=output,
        command="c",
        retcode=-1 if timed_out else 0,
        timed_out=timed_out,
    )


_ENDED = Left(ready=True, ended=True, code=0, after=f"exit\r\nlogout\r\n{CLOSING_NOTICE}")


def _drop(account: str, *, fallback: Ending = ESCAPE_ENDED) -> Left:
    """The drop as the bed showed it: a logout, then *account*'s prompt, and otto's escape
    ending the login with status 0 unless *fallback* says otherwise."""
    return dropped_left(_cell(legs=()), account, fallback=fallback)


def _walk(login: "contract.LibraryLogin") -> str:
    """The measured shape of a leg's ancestry: each account's shell, ``su`` between them."""
    accounts = [login.owed, *reversed(login.cell.hops)]
    shells = "\nroot su\n".join(f"{account} bash" for account in accounts)
    return f"{shells}\n{accounts[-1]} sshd\nroot sshd"


def _fixed(login: "contract.LibraryLogin") -> LoginSeen:
    """*login* with neither defect: whole."""
    on_leg = login.block is None
    return LoginSeen(
        entered=True,
        code=0,
        terminal="shown",
        whoami=_value(login.owed),
        walked=_value(_walk(login)) if on_leg else None,
        left=_ENDED if on_leg else None,
        escaped=not on_leg,
    )


def _today(login: "contract.LibraryLogin") -> LoginSeen:
    """*login* as the bed showed it: a leg's drops, a block's answers the host's login."""
    if login.block is not None:
        return dataclasses.replace(_fixed(login), whoami=_value(login.cell.login or ""))
    assert login.switched_from is not None
    return dataclasses.replace(_fixed(login), left=_drop(login.switched_from), code=None)


_REFUSED_BARE = LoginSeen(
    entered=False,
    code=1,
    terminal="Traceback (most recent call last):\r\n  ...\r\notto.host.login_proxy."
    f"LoginProxyError: scripted: login is authenticated as {_LOGIN!r}, but --user "
    f"{_BARE!r} resolves to a direct login of {_BARE!r}; starting a fresh connection as "
    f"{_BARE!r} is not supported.\r\n",
)
_CHAINED = (
    "\r\nDuring handling of the above exception, another exception occurred:\r\n\r\n"
    "RuntimeError: closing failed\r\n"
)
"""What Python prints after an error, where another was raised while it was handled."""
_ON_A_BOARD = LoginSeen(
    entered=True, code=0, terminal="uart:~$ ", answered=True, echoed=True, escaped=True
)


def _failed_parts(login: "contract.LibraryLogin", seen: LoginSeen) -> "frozenset[str]":
    """The names of the parts *seen* fails."""
    parts = Parts("scripted")
    contract.judge_into(parts, login, seen)
    try:
        parts.finish()
    except PartsFailed as failed:
        return failed.parts
    return frozenset()


def test_a_whole_login_fails_no_part():
    for login in _logins_made(_cell()):
        assert _failed_parts(login, _fixed(login)) == frozenset(), _key(login)


def test_each_login_as_the_bed_showed_it_fails_its_defect_s_part_alone():
    found = {_key(m): _failed_parts(m, _today(m)) for m in _logins_made(_cell())}
    assert found == {
        _ON_PROXIED: {"login/left"},
        _ON_CHAINED: {"login/left"},
        _IN_BLOCK: {"block/login/is-user"},
    }


def test_only_the_server_s_denial_passes_and_only_otto_s_own_refusal_is_the_known_break():
    bare = _made(_bare_cell())[_REFUSED]
    part = "refused/login/refused"
    denial = f"asyncssh.misc.PermissionDenied: Permission denied for user {_BARE} on host 192.0.2.7"
    denied = dataclasses.replace(_REFUSED_BARE, terminal=f"{denial}\r\n")
    assert _failed_parts(bare, denied) == frozenset()
    assert _failed_parts(bare, _REFUSED_BARE) == {part}
    said = _REFUSED_BARE.terminal
    for terminal in (
        "ConnectionError: refused\r\n",
        f"{said}{_CHAINED}",
        said.replace("LoginProxyError", "RuntimeError"),
        f"[otto] proxying to {_BARE}...\r\n{said}",
        f"{_login_seen.BANNER.decode()} h.\r\n{said}",
        f"sudo: a password is required\r\n{said}",
        said.replace(f"login of {_BARE!r}", "login of 'root'"),
        said.replace(repr(_LOGIN), "'someone'"),
        f"RuntimeError: {said.splitlines()[-1]}\r\n",
        said.replace("otto.host.login_proxy.LoginProxyError", "error"),
        said.replace("otto.host.login_proxy", "other"),
        denied.terminal.replace("asyncssh.misc", "other"),
        denied.terminal.replace("asyncssh.misc.PermissionDenied", "error"),
        f"{said}RuntimeError: closing failed\r\n",
    ):
        other = dataclasses.replace(_REFUSED_BARE, terminal=terminal)
        assert _failed_parts(bare, other) == {part + NOT_THE_KNOWN}, terminal


@pytest.mark.parametrize(
    ("changed", "failed"),
    [
        ({}, set()),
        ({"answered": False}, {"login/opens"}),
        ({"echoed": False}, {"login/opens"}),
        ({"code": 1}, {"login/opens"}),
        ({"entered": False}, {"login/opens"}),
    ],
    ids=["opens", "silent", "not-echoed", "non-zero", "refused"],
)
def test_an_embedded_login_opens_or_fails_under_its_own_name(changed, failed):
    """No defect is filed against it, so every failure of the part is the part's own."""
    (login,) = _logins_made(_board())
    assert _failed_parts(login, dataclasses.replace(_ON_A_BOARD, **changed)) == failed


def _skips_the_middle(login: "contract.LibraryLogin") -> CommandResult:
    kept = [line for line in _walk(login).splitlines() if not line.startswith(_MIDDLE)]
    return _value("\n".join(kept))


@pytest.mark.parametrize(
    ("key", "changed", "failed"),
    [
        (_ON_CHAINED, lambda _m: {"whoami": _value(_MIDDLE)}, "is-user"),
        (_ON_CHAINED, lambda m: {"walked": _skips_the_middle(m)}, "path"),
        (_ON_CHAINED, lambda _m: {"left": _drop(_LOGIN)}, f"left{NOT_THE_KNOWN}"),
        (_ON_PROXIED, lambda _m: {"left": _drop(_OTHER)}, f"left{NOT_THE_KNOWN}"),
        (
            _ON_PROXIED,
            lambda _m: {"left": Left(ready=True, ended=False, code=None, after="exit\r\n")},
            f"left{NOT_THE_KNOWN}",
        ),
        (
            _ON_PROXIED,
            lambda _m: {"left": dataclasses.replace(_ENDED, code=1)},
            f"left{NOT_THE_KNOWN}",
        ),
        (_IN_BLOCK, lambda _m: {"whoami": _value(_MIDDLE)}, f"is-user{NOT_THE_KNOWN}"),
        (
            _IN_BLOCK,
            lambda _m: {"whoami": _value(_LOGIN, timed_out=True)},
            f"is-user{NOT_THE_KNOWN}",
        ),
        (
            _IN_BLOCK,
            lambda _m: {"whoami": _value(_LOGIN), "code": 1},
            f"is-user{NOT_THE_KNOWN}",
        ),
        (
            _IN_BLOCK,
            lambda _m: {"entered": False, "whoami": None, "code": 1},
            f"is-user{NOT_THE_KNOWN}",
        ),
        (
            _IN_BLOCK,
            lambda _m: {"whoami": _value(_LOGIN), "leave_fault": "no closing notice"},
            f"is-user{NOT_THE_KNOWN}",
        ),
        (
            _IN_BLOCK,
            lambda _m: {"whoami": _value(_LOGIN), "end_fault": "still running"},
            f"is-user{NOT_THE_KNOWN}",
        ),
        (
            _ON_PROXIED,
            lambda _m: {"left": _drop(_LOGIN, fallback=Ending(None, escaped=True, fault="stuck"))},
            f"left{NOT_THE_KNOWN}",
        ),
        (
            _ON_PROXIED,
            lambda _m: {"left": _drop(_LOGIN, fallback=Ending(1, escaped=True))},
            f"left{NOT_THE_KNOWN}",
        ),
    ],
    ids=[
        "the-middle-account",
        "a-skipped-hop",
        "a-drop-past-the-middle-account",
        "a-drop-to-the-leg-s-own-login",
        "open-with-no-prompt",
        "a-non-zero-end",
        "a-third-account-in-the-block",
        "the-host-s-login-in-an-answer-that-timed-out",
        "the-host-s-login-and-a-non-zero-end",
        "a-block-s-login-that-never-opened",
        "the-host-s-login-and-a-leave-fault",
        "the-host-s-login-and-an-end-fault",
        "the-known-drop-the-escape-could-not-end",
        "the-known-drop-ended-non-zero",
    ],
)
def test_each_wrong_result_fails_its_own_part_and_no_other(key, changed, failed):
    login = _made(_cell())[key]
    seen = dataclasses.replace(_fixed(login), **changed(login))
    assert _failed_parts(login, seen) == {f"{key[1]}/{failed}"}


def test_a_walk_that_never_reached_the_connection_is_no_part_s_failure():
    login = _made(_cell())[_ON_PROXIED]
    seen = dataclasses.replace(_fixed(login), walked=_value(f"{_OTHER} bash"))
    with pytest.raises(InstrumentError):
        _failed_parts(login, seen)


def test_a_leg_s_login_that_never_opened_fails_every_part_of_it():
    login = _made(_cell())[_ON_PROXIED]
    seen = LoginSeen(entered=False, code=1, terminal="refused")
    assert _failed_parts(login, seen) == {
        "login/is-user",
        "login/path",
        f"login/left{NOT_THE_KNOWN}",
    }


# --------------------------------------------------------------------------
# One login made: what is typed, how it is left, and through which capture
# --------------------------------------------------------------------------


@pytest.mark.parametrize("key", [_ON_PROXIED, _ON_CHAINED, _IN_BLOCK])
def test_a_login_types_its_commands_and_is_left_as_its_table_says(monkeypatch, tmp_path, key):
    login = _made(_cell())[key]
    calls: "dict[str, object]" = {}

    def capture(resolved, directory, *, as_user, user):
        calls["capture"] = (resolved, directory, as_user, user)
        return contextlib.nullcontext()

    def enter_and_ask(_capture, resolved, typed, *, by_exit):
        calls["asked"] = (resolved, [*typed], by_exit)
        return _fixed(login)

    monkeypatch.setattr(contract, "library_capture", capture)
    monkeypatch.setattr(contract, "enter_and_ask", enter_and_ask)
    contract.see_login(login, tmp_path)
    on_leg = login.block is None
    assert calls == {
        "capture": (login.cell, tmp_path, login.block, None),
        "asked": (login.cell, ["whoami", *(["walked"] if on_leg else [])], on_leg),
    }


def test_a_refused_login_names_its_user_and_types_nothing(monkeypatch, tmp_path):
    bare = _made(_bare_cell())[_REFUSED]
    made: "list[object]" = []

    def capture(resolved, _directory, *, as_user, user):
        made.append((resolved.leg, as_user, user))
        return contextlib.nullcontext()

    def enter_and_ask(_capture, _resolved, typed, *, by_exit):
        made.append((dict(typed), by_exit))
        return _REFUSED_BARE

    monkeypatch.setattr(contract, "library_capture", capture)
    monkeypatch.setattr(contract, "enter_and_ask", enter_and_ask)
    assert contract.see_login(bare, tmp_path) is _REFUSED_BARE
    assert made == [("", None, _BARE), ({}, False)]


def _recorded_answer(word: str) -> str:
    """What a board's shell was recorded printing for a word it does not know, colours and
    all, with *word* in place of the recorded one."""
    folder = CHECKOUT_ROOT / "tests/unit/host/shell_transcripts"
    recorded = json.loads((folder / "zephyr37_llext-console.json").read_text())
    begin, raw = recorded["markers"]["begin"], recorded["commands"][0]["raw"]
    (answer,) = re.findall(rf"(?<=\r\n)[^\r\n]*{begin}: command not found\r\n(?:\x1b\[m)?", raw)
    assert answer.startswith("\x1b[1;31m")
    return answer.replace(begin, word)


class _BoardTerminal:
    """A board's login terminal: a banner, a prompt, and each typed word answered as a Zephyr
    shell was recorded answering one it does not know, unless *silent*."""

    def __init__(self, *, silent: bool = False) -> None:
        self.silent, self.terminal, self.pending = silent, b"", b""
        self.typed: "list[str]" = []
        self._show(_login_seen.BANNER + b" board (telnet).\r\nuart:~$ ")

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        return None

    def _show(self, text: bytes) -> None:
        self.pending += text

    def drain(self, _seconds: float) -> bytes:
        taken, self.pending = self.pending, b""
        self.terminal += taken
        return taken

    def expect(self, pattern, *, timeout: float) -> bytes:
        wanted = re.compile(re.escape(pattern)) if isinstance(pattern, bytes) else pattern
        match = wanted.search(self.pending)
        if match is None:
            raise TimeoutError("not shown")
        taken, self.pending = self.pending[: match.end()], self.pending[match.end() :]
        self.terminal += taken
        return taken

    def sendline(self, line: str) -> None:
        self.typed.append(line)
        answer = b"" if self.silent else _recorded_answer(line).encode()
        self._show(f"{line}\r\n".encode() + answer + b"\x1b[1;32muart:~$ \x1b[m")

    def disconnect(self) -> None:
        self._show(b"\r\n" + _login_seen.DISCONNECTED + b" board.\r\n")

    def finish(self, _seconds: float) -> int:
        return 0


@pytest.mark.parametrize("silent", [False, True])
def test_a_board_s_login_is_asked_a_fresh_word_and_left_by_the_escape(
    monkeypatch, tmp_path, silent
):
    (login,) = _logins_made(_board())
    terminal = _BoardTerminal(silent=silent)
    monkeypatch.setattr(contract, "library_capture", lambda *_args, **_kwargs: terminal)
    seen = contract.see_login(login, tmp_path)
    assert len(terminal.typed) == 1
    assert (seen.entered, seen.answered, seen.code, seen.escaped) == (True, not silent, 0, True)
    assert _failed_parts(login, seen) == ({"login/opens"} if silent else set())


# --------------------------------------------------------------------------
# The item and the control, whole
# --------------------------------------------------------------------------


def _logins_seen(monkeypatch, seen_of) -> None:
    monkeypatch.setattr(contract, "see_login", lambda login, _directory: seen_of(login))


@pytest.mark.asyncio
async def test_the_item_fails_as_its_known_failure_today_and_passes_once_fixed(
    monkeypatch, tmp_path
):
    resolved = _cell()
    items = [(contract, _RUN, cell) for cell in _items(resolved)]
    assert len(items) == 2
    for module, run, cell in [*items, (block_contract, _BLOCK_RUN, resolved)]:
        known = known_failure(cell, _ROWS[module])
        assert known is not None
        _logins_seen(monkeypatch, _today)
        with pytest.raises(known.raises):
            await run(cell, tmp_path)
        _logins_seen(monkeypatch, _fixed)
        await run(cell, tmp_path)


@pytest.mark.asyncio
async def test_a_board_s_item_and_control_pass_on_a_login_that_opens_and_fail_on_one_refused(
    monkeypatch, tmp_path
):
    board = _board()
    _logins_seen(monkeypatch, lambda _asked: _ON_A_BOARD)
    await _RUN(board, tmp_path)
    await _CONTROL(board, tmp_path)
    refused = LoginSeen(entered=False, code=1, terminal="refused\r\n")
    _logins_seen(monkeypatch, lambda _asked: refused)
    with pytest.raises(PartsFailed) as failed:
        await _RUN(board, tmp_path)
    assert failed.value.parts == {"login/opens"}
    with pytest.raises(AssertionError, match="the honest login opened no shell"):
        await _CONTROL(board, tmp_path)


@pytest.mark.asyncio
async def test_a_lax_judge_of_a_board_s_login_is_caught_by_the_control(monkeypatch, tmp_path):
    _logins_seen(monkeypatch, lambda _asked: _ON_A_BOARD)
    monkeypatch.setattr(contract, "judge_opened", lambda *_args: None)
    with pytest.raises(AssertionError, match="the judges passed") as raised:
        await _CONTROL(_board(), tmp_path)
    assert "a shell that did not answer, offered as an opened login" in str(raised.value)


def test_each_wrong_offer_of_a_board_s_login_changes_one_thing(monkeypatch):
    """So the judge that refuses it is shown to read that one thing."""
    offered: "list[LoginSeen]" = []
    monkeypatch.setattr(contract, "judge_opened", lambda made, *_args: offered.append(made))
    (login,) = _logins_made(_board())
    for offer in contract.embedded_offers(login, _ON_A_BOARD).values():
        offer()
    changed = [
        [
            field.name
            for field in dataclasses.fields(LoginSeen)
            if getattr(made, field.name) != getattr(_ON_A_BOARD, field.name)
        ]
        for made in offered
    ]
    assert sorted(changed) == [
        ["answered"],
        ["code"],
        ["echoed"],
        ["end_fault"],
        ["entered"],
        ["leave_fault"],
    ]


@pytest.mark.asyncio
async def test_a_missing_account_fails_the_item_before_any_login(monkeypatch, tmp_path):
    watch_mints()

    class NoAccount:
        async def run(self, command, **_kwargs):
            known = command == POSIX.whoami_command
            result = CommandResult(
                status=Status.Success if known else Status.Failed,
                output=_LOGIN if known else "",
                command=command,
                retcode=0 if known else 2,
            )
            return Results.collect(items=[result])

    resolved = _bare_cell(
        cell=Cell("test3", "ssh", "scp"), open_host=lambda: contextlib.nullcontext(NoAccount())
    )
    monkeypatch.setattr(contract, "see_login", None)
    with pytest.raises(OwnedFileError, match='vagrant provision test3 --provision-with "common'):
        await _RUN(dataclasses.replace(resolved, asked_login=_BARE), tmp_path)


@pytest.mark.asyncio
async def test_the_control_offers_a_refused_login_s_wrong_endings(monkeypatch, tmp_path):
    _logins_seen(monkeypatch, _honest)
    asked = dataclasses.replace(_bare_cell(), asked_login=_BARE)
    await _CONTROL(asked, tmp_path)
    monkeypatch.setattr(_login_seen, "judge_refused_login", lambda *_args, **_by: None)
    with pytest.raises(AssertionError, match=f"offered as the refusal of {_BARE}"):
        await _CONTROL(asked, tmp_path)


def _honest(login: "contract.LibraryLogin") -> LoginSeen:
    """*login* today, or whole where it is the cell's own, in no block: no defect meets it."""
    if login.block is None and not login.cell.hops:
        whole = _fixed(dataclasses.replace(login, block=login.owed))
        return dataclasses.replace(whole, whoami=_value(login.owed or ""))
    return _today(login)


@pytest.mark.asyncio
async def test_a_fault_reading_one_part_is_logged_beside_the_part_already_failed(
    monkeypatch, tmp_path, caplog
):
    def seen_of(login):
        fixed = _fixed(login)
        return dataclasses.replace(fixed, whoami=_value(_LOGIN), walked=_value("nothing"))

    _logins_seen(monkeypatch, seen_of)
    proxied, _chained = _items(_cell())
    with pytest.raises(InstrumentError):
        await _RUN(proxied, tmp_path)
    assert "login/is-user" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("filed", [True, False], ids=["filed", "no entry"])
@pytest.mark.parametrize("seen_of", [_honest, _fixed], ids=["today", "fixed"])
async def test_each_item_s_control_passes_on_an_honest_login(
    monkeypatch, tmp_path, own_entries, seen_of, filed
):
    """Whether or not the defects are still in the file: their shapes stay proved."""
    if not filed:
        own_entries("")
    resolved = _bare_cell()

    def seen(login):
        return seen_of(login) if login.cell.hops else _honest(login)

    _logins_seen(monkeypatch, seen)
    for cell in _items(resolved):
        await _CONTROL(cell, tmp_path)
    await _BLOCK_CONTROL(resolved, tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("asks", "module", "judge", "lax", "passed"),
    [
        ("block", contract, "judge_entered_as", None, "the host's login inside as_user()"),
        ("block", _login_seen, "judge_entered_as", None, "another user's who-am-I"),
        ("block", contract, "has_known_shape", True, "a third account taken for the known break"),
        (0, contract, "judge_entered_as", None, "the who-am-I of the account the last switch"),
        (1, contract, "has_known_shape", True, "a drop to another account taken for the known one"),
        (0, _login_seen, "judge_entered_as", None, "no shell, offered as"),
        (0, _login_seen, "judge_left", None, f"a drop to {_LOGIN}'s shell after exit"),
        (1, contract, "has_known_shape", True, "a drop otto's escape could not end"),
        (0, contract, "judge_walked", None, f"the hop through {_LOGIN!r} left out"),
        (1, contract, "judge_walked", None, f"the hop through {_MIDDLE!r} left out"),
    ],
)
async def test_each_judge_made_lax_lets_its_wrong_offers_through_the_control(
    monkeypatch, tmp_path, asks, module, judge, lax, passed
):
    _logins_seen(monkeypatch, _honest)
    monkeypatch.setattr(module, judge, lambda *_args: lax)
    resolved = _cell()
    control = (
        _BLOCK_CONTROL(resolved, tmp_path)
        if asks == "block"
        else _CONTROL(_items(resolved)[asks], tmp_path)
    )
    with pytest.raises(AssertionError, match="the judges passed") as raised:
        await control
    assert passed in str(raised.value)


def test_a_defect_claimed_for_a_part_without_a_measured_shape_is_an_error(own_entries):
    own_entries(
        '[[identity-login-library.known_failure]]\nissue = 1\nsays = "made up"\nwhere = {}\n'
        'fails = ["login/is-user"]\n'
    )
    login = _made(_cell())[_ON_CHAINED]
    with pytest.raises(ExpectedError, match="login/is-user: no shape of a defect"):
        contract.is_known_break(login, contract.IS_USER, _fixed(login))


# --------------------------------------------------------------------------
# The child's library form: its arguments, the cell they find, and its sequence
# --------------------------------------------------------------------------


def _parsed(*rest: str):
    return _login_child._parse(["--mints", "m", *rest])


def test_the_library_form_parses_what_the_capture_writes(tmp_path):
    login = _made(_cell())[_ON_CHAINED]
    argv = _login_child.library_argv(login.cell, tmp_path)
    assert argv == ["scripted", "ssh", "transfer", CHAINED, "-", "-", str(tmp_path)]
    assert _parsed("library", *argv)[2:] == ("library", argv)
    in_block = _login_child.library_argv(_cell(), tmp_path, as_user=_OTHER)
    assert in_block == ["scripted", "ssh", "transfer", "-", _OTHER, "-", str(tmp_path)]
    named = _login_child.library_argv(_cell(), tmp_path, user=_BARE)
    assert named == ["scripted", "ssh", "transfer", "-", "-", _BARE, str(tmp_path)]


@pytest.mark.parametrize(
    "rest",
    [
        (),
        ("e", "ssh", "scp", "-", "-", "out"),
        ("e", "ssh", "scp", "-", "-", "-", "out", "more"),
    ],
)
def test_the_library_form_refuses_any_other_number_of_arguments(rest):
    with pytest.raises(SystemExit, match="usage"):
        _parsed("library", *rest)


def test_the_capture_runs_the_child_s_library_form(monkeypatch, tmp_path):
    made: "dict[str, object]" = {}
    monkeypatch.setattr(
        _login_session, "LoginCapture", lambda argv, **options: made.update(options, argv=argv)
    )
    _login_session.library_capture(_cell(), tmp_path, as_user=_OTHER)
    assert made["form"] == _login_child.LIBRARY
    run_dir = _login_session.login_run_dir(tmp_path)
    argv = made["argv"]
    assert isinstance(argv, list)
    assert argv[:-1] == _login_child.library_argv(_cell(), run_dir, as_user=_OTHER)[:-1]
    _login_session.library_capture(_cell(), tmp_path / "named", user=_BARE)
    argv = made["argv"]
    assert isinstance(argv, list)
    assert argv[4:6] == ["-", _BARE]


def test_every_login_the_item_could_make_on_the_bed_is_found_again_from_its_arguments(
    monkeypatch, tmp_path
):
    """On every transfer, not only the one the item's projection keeps. The space is resolved
    once for all of them; the child resolves it once each."""
    space = bed_space()
    monkeypatch.setattr(_bed, "bed_space", lambda: space)
    within = [cell for cell in space if _made(cell)]
    unix = {cell.cell.element for cell in within if cell.kind != _bed.BED_ZEPHYR}
    assert unix == {"test1", "test2", "test3"}
    assert unix != {cell.cell.element for cell in within}
    assert len(within) > len(project(within))
    for cell in within:
        for login in _logins_made(cell):
            argv = _login_child.library_argv(
                login.cell, tmp_path, as_user=login.block, user=login.named
            )
            *where, _block, _user, _out = argv
            found = _login_child.cell_at(*where)
            facts = (found.cell, found.leg, found.login, found.hops)
            assert facts == (login.cell.cell, login.cell.leg, login.cell.login, login.cell.hops)


def _first_of_test1() -> ResolvedCell:
    return next(cell for cell in _bed.bed_space() if cell.cell.element == "test1")


def test_a_cell_or_a_leg_the_bed_has_not_is_refused(monkeypatch):
    """A host whose lab entry declares no user reached through a proxy has a proxied leg and no
    chained one, and every other user and login is as it was. Every unix host of the bed declares
    such a user, so here each is without."""
    usual = _first_of_test1()
    entry_of = _bed.lab_entry

    def without_proxy_users(element: str, tech: str) -> dict:
        entry = dict(entry_of(element, tech=tech))
        return entry | {"creds": [one for one in entry.get("creds", ()) if "proxy" not in one]}

    monkeypatch.setattr(_bed, "lab_entry", without_proxy_users)
    space = bed_space()
    monkeypatch.setattr(_bed, "bed_space", lambda: space)
    guest = _first_of_test1()
    for now, before in ((guest, usual), (leg_of(guest, PROXIED), leg_of(usual, PROXIED))):
        assert now.targets == tuple(one for one in before.targets if one.via is None)
        assert now.targets != before.targets
    assert [*_made(guest)] == [_REFUSED, _ON_PROXIED, _IN_BLOCK]
    where = (guest.cell.element, guest.cell.term, guest.cell.transfer)
    assert leg_of(guest, CHAINED) is None
    with pytest.raises(ValueError, match="has no leg 'chained'"):
        _login_child.cell_at(*where, CHAINED)
    with pytest.raises(ValueError, match="offers 0 cells nowhere:ssh:scp"):
        _login_child.cell_at("nowhere", "ssh", "scp", "-")


def test_a_cell_the_bed_offers_twice_is_refused(monkeypatch):
    twice = [_cell(), _cell()]
    monkeypatch.setattr(_bed, "bed_space", lambda: twice)
    with pytest.raises(ValueError, match="offers 2 cells scripted:ssh:transfer"):
        _bed.resolved_bed_cell("scripted", "ssh", "transfer")


class _Policy:
    output_dir = None


class _Host:
    """A host whose ``login`` notes the block it is in and the run directory in force."""

    def __init__(self, policy: _Policy) -> None:
        self.policy = policy
        self.block: "str | None" = None
        self.logins: "list[tuple[str | None, str | None, object]]" = []

    @contextlib.asynccontextmanager
    async def as_user(self, *, user: str):
        self.block = user
        yield self
        self.block = None

    async def login(self, *, user: "str | None" = None) -> None:
        self.logins.append((self.block, user, self.policy.output_dir))


@pytest.mark.parametrize(
    ("words", "block", "user"),
    [(("-", "-"), None, None), ((_OTHER, "-"), _OTHER, None), (("-", _BARE), None, _BARE)],
)
def test_the_library_form_logs_in_inside_the_block_and_as_the_user_it_was_given(
    monkeypatch, tmp_path, words, block, user
):
    policy = _Policy()
    host = _Host(policy)
    opener = functools.partial(contextlib.nullcontext, host)
    resolved = dataclasses.replace(_cell(), open_host=opener)
    monkeypatch.setattr(_login_child, "cell_at", lambda *_where: resolved)
    monkeypatch.setattr("otto.invocation.installed_policy", lambda: policy)
    monkeypatch.setattr("otto.session.logs.install_logging", lambda **_options: None)
    monkeypatch.setattr("otto.logger.management.reset", lambda: None)
    out = tmp_path / "run"
    _login_child._library_login("e", "ssh", "scp", "-", *words, str(out))
    assert host.logins == [(block, user, out)]
    assert out.is_dir()
