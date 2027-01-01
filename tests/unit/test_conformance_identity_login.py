"""The ``login`` identity contract's table, judges and terminal reading, on scripted doubles.

The contract itself runs only on the bed (``tests/conformance/_venue.py``):
here its table of logins (``logins_asked``), its known failure, its judges and
the way a typed command's value is read off a login's terminal
(``tests/conformance/_login_session.py``) are driven with values and a
scripted terminal, each in the direction that passes and the one that must not.
"""

import ast
import contextlib
import dataclasses
import functools
import importlib.util
import inspect
import re
import traceback
from pathlib import Path, PurePosixPath

import asyncssh
import pytest

from otto.host.identity import ROOT_LOGIN
from otto.host.login_proxy import _SU_PROMPT
from otto.result import CommandResult, Result, Results
from otto.utils import Status
from tests._fixtures import labdata
from tests._fixtures.profiles import Cell
from tests._fixtures.support_matrix import row_of
from tests.conformance import _login_seen, _login_session, _vocabulary
from tests.conformance import test_answer_expect_contract as answer_expect
from tests.conformance import test_identity_login_contract as login_contract
from tests.conformance._entry import PROXIED, asked_logins
from tests.conformance._identity import passing_directions, telnet_denial
from tests.conformance._login_seen import Printer
from tests.conformance._mints import watch_mints
from tests.conformance._obligations import selection_for
from tests.conformance._owned_files import OwnedFile, OwnedFileError, read_refusal
from tests.conformance._parts import PartsFailed
from tests.conformance._promise import known_failure
from tests.conformance._resolved import ProxyUser, ResolvedCell, SudoFact
from tests.conformance._vocabulary import BUSYBOX, POSIX, vocabulary_for

_LOGIN, _OTHER, _PROXY = "scripted", "scripted-other", "scripted-proxy"
_ITEM = "test_a_login_lands_as_the_user_it_names"
_LABEL = "scripted"


def _cell(**facts) -> ResolvedCell:
    """A unix ``ssh`` cell whose login reaches a second user, a proxy user and root by sudo,
    with no password declared for root; *facts* replaced."""

    def opener():
        raise AssertionError("a table test opens no host")

    base = ResolvedCell(
        cell=Cell("scripted", "ssh", "transfer"),
        kind="bed-unix",
        open_host=opener,
        remote_scratch=lambda _tmp: Path("/scripted-scratch"),
        vocabulary=POSIX,
        entry="login",
        family="unix",
        login=_LOGIN,
        switch_user=_OTHER,
        switch_user_direct=True,
        switch_user_sudo=SudoFact(False, True, True),
        login_sudo=SudoFact(False, True, True),
        proxy_users=(ProxyUser(login=_PROXY, proxy="sudo-su-shell", via=_LOGIN),),
    )
    return dataclasses.replace(base, **facts)


def _never_opened():
    raise AssertionError("this host is not to be opened")


def _logins_asked(resolved: ResolvedCell) -> "list[login_contract.Asked]":
    """What each login of *resolved*'s items owes, in the order the row asks them."""
    words = selection_for(row_of("identity-login")).logins
    owed = (login_contract.owed_login(resolved, user) for user in asked_logins(resolved, words))
    return [asked for asked in owed if asked is not None]


def _asking(resolved: ResolvedCell, user: "str | None") -> ResolvedCell:
    """*resolved* as the item that names *user* has it."""
    return dataclasses.replace(resolved, asked_login=user)


def _item_of(resolved: ResolvedCell, user: "str | None") -> "login_contract.Asked":
    """What the login of that item owes."""
    return login_contract.login_of(_asking(resolved, user))


def _offers(resolved: ResolvedCell, user: "str | None", seen=None):
    """The control's wrong offers for the login naming *user*, made from *seen*."""
    asked = _item_of(resolved, user)
    return login_contract.control_offers(resolved, asked, _OWN if seen is None else seen, _FILES)


def _root_login_cell() -> ResolvedCell:
    """A BusyBox-shaped cell: the login is root and declares no other user."""
    return _cell(login=ROOT_LOGIN, switch_user=None, proxy_users=(), login_sudo=None)


# --------------------------------------------------------------------------
# The table of logins, and what the filed defects break
# --------------------------------------------------------------------------


def test_the_table_asks_the_login_each_named_user_and_root_s_prompt_in_order():
    asked = _logins_asked(_cell())
    assert [(a.user, a.owed, a.denied, a.by_exit) for a in asked] == [
        (None, login_contract.Answer(_LOGIN), False, False),
        (_OTHER, login_contract.Answer(_OTHER), True, True),
        (_PROXY, login_contract.Answer(_PROXY), True, True),
        (ROOT_LOGIN, login_contract.Prompted(), False, False),
    ]
    names = [name for a in asked for name in login_contract.part_names(a)]
    assert names == [
        "login/is-user",
        "named/login/is-user",
        "named/login/denied",
        "named/login/left",
        "elevated/login/is-user",
        "elevated/login/denied",
        "elevated/login/left",
        "elevated/login/prompted",
    ]


_BARE = "scripted-bare"


def _bare_cell(term: str = "ssh", **facts) -> ResolvedCell:
    """:func:`_cell` declaring a login the server refuses, on one of the bed's hosts."""
    cell = Cell("test4", term, "transfer")
    return _cell(server_refused_users=(_BARE,), cell=cell, **facts)


def _bare_asked(resolved: ResolvedCell) -> "login_contract.Asked":
    return next(a for a in _logins_asked(resolved) if a.user == _BARE)


_BARE_REFUSED = _login_seen.LoginSeen(
    entered=False,
    code=1,
    terminal=f"error: scripted: login is authenticated as {_LOGIN!r}, but --user {_BARE!r} \r\n"
    f"resolves to a direct login of {_BARE!r}; starting a fresh connection as\r\n{_BARE!r} is not "
    "\r\nsupported.\r\n\r\nOutput directory: /tmp/run/xdir/host/login\r\n",
)
"""What otto shows today for a declared login the server refuses: it never dials.
Folded, and followed by the run's directory, as the bed's terminals were."""

_BARE_LINE = f"Permission denied for user {_BARE} on host 192.0.2.7"

_BARE_DENIED = dataclasses.replace(
    _BARE_REFUSED,
    terminal="\x1b[31m│\x1b[0m   conn = await conns.ssh()\r\n\x1b[1;31mPermissionDenied: \x1b[0m"
    f"Permission denied for user \r\n{_BARE} on host 192.0.2.7\r\n"
    "\r\nOutput directory: /tmp/run/xdir/host/login\r\n",
)
"""The server's own denial, as the ssh library words it, at the end of a crash's traceback."""


def _after(seen: "_login_seen.LoginSeen", printed: str) -> "_login_seen.LoginSeen":
    """*seen*, with *printed* on its terminal before the run's directory."""
    said, directory = seen.terminal.split("\r\n\r\nOutput")
    terminal = f"{said}\r\n{printed}\r\n\r\nOutput{directory}"
    return dataclasses.replace(seen, terminal=terminal)


def _before(seen: "_login_seen.LoginSeen", printed: str) -> "_login_seen.LoginSeen":
    """*seen*, with *printed* on its terminal first."""
    return dataclasses.replace(seen, terminal=f"{printed}\r\n{seen.terminal}")


@pytest.mark.parametrize("sudo", [True, False])
def test_a_user_the_server_refuses_is_owed_a_refusal_whatever_the_login_may_sudo(sudo):
    """One login, one part, asked before root; and declared broken, since otto never dials."""
    resolved = _bare_cell(login_sudo=SudoFact(True, sudo, True))
    asked = _logins_asked(resolved)
    assert [a.user for a in asked] == [None, _OTHER, _PROXY, _BARE, ROOT_LOGIN]
    bare = _bare_asked(resolved)
    assert bare.owed == _login_seen.RefusedLogin()
    assert (bare.by_exit, bare.denied) == (False, False)
    assert login_contract.part_names(bare) == ["refused/login/refused"]
    known = known_failure(_asking(resolved, _BARE), "identity-login")
    assert known is not None
    assert known.raises.parts == {"refused/login/refused"}
    assert "#1823" in known.reason


def _bare_judged(seen: "_login_seen.LoginSeen", term: str = "ssh") -> "tuple[bool, bool]":
    """Whether *seen* passes the part, and whether the filed defect absorbs its failure."""
    resolved = _bare_cell(term)
    asked = _bare_asked(resolved)
    (judge,) = login_contract.part_judges(resolved, asked, seen, None).values()
    absorbed = login_contract.surprise(resolved, asked, seen, None) is None
    return _login_seen.passes(judge), absorbed


def test_only_the_server_s_denial_passes_and_only_otto_s_own_refusal_is_absorbed():
    assert _bare_judged(_BARE_DENIED) == (True, True)
    spaced = _BARE_DENIED.terminal.replace("/tmp/run/", "/tmp/my run dir/")
    assert _bare_judged(dataclasses.replace(_BARE_DENIED, terminal=spaced)) == (True, True)
    assert _bare_judged(_BARE_REFUSED) == (False, True)


_SOURCE = """\
def typed(command, *rest, sudo=None, user=None):
    raise PermissionError("denied")


def login(sudo=None):
    return typed(
        "id",
        1,
        2,
        3,

        typed.__name__, "su", user="nocred"
    )


def outer(sudo=None):
    typed_as = login(
        sudo=sudo,
    )
    return typed_as


outer()
"""
"""A file whose frames name ``sudo`` and ``su`` on the later lines of a statement."""

_FIRST_LINES = """\
Traceback (most recent call last):
  File "{path}", line 23, in <module>
    outer()
  File "{path}", line 17, in outer
    typed_as = login(
  File "{path}", line 18, in outer
    sudo=sudo,
  File "{path}", line 6, in login
    return typed(
           ^^^^^^
"""
"""Its traceback with one source line a frame, as Python before 3.13 prints one."""

_WHOLE_STATEMENTS = """\
Traceback (most recent call last):
  File "{path}", line 23, in <module>
    outer()
    ~~~~~^^
  File "{path}", line 17, in outer
    typed_as = login(
        sudo=sudo,
    )
  File "{path}", line 6, in login
    return typed(
        "id",
    ...<4 lines>...
        typed.__name__, "su", user="nocred"
    )
"""
"""Its traceback as Python 3.13 and 3.14 printed it, but for the last frame."""

_MARKED_STATEMENTS = """\
Traceback (most recent call last):
  File "{path}", line 17, in outer
    typed_as = login(
               ^^^^^^
        sudo=sudo,
        ^^^^^^^^^^
    )
    ^
"""
"""The same where Python marks each line of the statement."""

_BOXED = (
    "\u256d\u2500 Traceback (most recent call last) \u2500\u256e\n"
    "\u2502 await typed(command, sudo=sudo)  # as su does \u2502\n"
    "\u2570\u2500\u2500\u256f\n"
)


@pytest.fixture(
    params=[_BOXED, _FIRST_LINES, _WHOLE_STATEMENTS, _MARKED_STATEMENTS],
    ids=["the command line's", "first lines", "whole statements", "marked statements"],
)
def frames(request, tmp_path) -> str:
    """The frames of a traceback whose source names ``sudo``, as a terminal shows them."""
    path = tmp_path / "source.py"
    path.write_text(_SOURCE)
    return request.param.replace("{path}", str(path)).replace("\n", "\r\n")


def test_a_source_line_in_a_traceback_is_no_other_road(frames):
    """A line of otto's own source that names sudo is no sign that sudo was asked. What came
    before the traceback is read, and so is the error that ends it."""
    told = dataclasses.replace(_BARE_DENIED, terminal=f"{frames}PermissionDenied: {_BARE_LINE}\r\n")
    assert _bare_judged(told) == (True, True)
    assert _bare_judged(_before(told, f"su - {_BARE}")) == (False, False)
    assert _bare_judged(_before(told, "sudo: a password is required")) == (False, False)
    more = told.terminal.replace(_BARE_LINE, f"{_BARE_LINE} once sudo was asked")
    assert _bare_judged(dataclasses.replace(told, terminal=more)) == (False, False)


@pytest.mark.parametrize(
    "first",
    [
        f"LoginProxyError: h: becoming {_BARE!r} asked for a password",
        f"LoginProxyError: h: becoming\r\n{_BARE!r} asked for a password",
        "RuntimeError: the switch ended:\r\n  sudo: a password is required",
        f"RuntimeError: [otto] proxying to\r\n{_BARE}...",
    ],
)
def test_every_error_of_a_chain_is_read_for_another_road(first, frames):
    """Only the frames are dropped: an earlier error that tells of a switch is still seen."""
    between = "\r\n\r\nDuring handling of the above exception, another exception occurred:\r\n\r\n"
    last = f"{frames}PermissionDenied: {_BARE_LINE}\r\n"
    chained = dataclasses.replace(_BARE_DENIED, terminal=f"{frames}{first}{between}{last}")
    assert _bare_judged(chained) == (False, False)
    harmless = f"{frames}KeyError: 'h'{between}{last}"
    assert _bare_judged(dataclasses.replace(chained, terminal=harmless)) == (True, True)


@pytest.mark.parametrize(
    "printed", [f"  [otto] proxying to {_BARE}...", f"  su - {_BARE}", "  sudo: a password", "  su"]
)
def test_a_line_printed_among_the_frames_is_no_frame(printed):
    """A frame is its ``File`` line and the source under it, not whatever is indented."""
    among = (
        'Traceback (most recent call last):\r\n  File "x.py", line 1, in login\r\n'
        f"    await login()\r\n{printed}\r\nPermissionDenied: {_BARE_LINE}\r\n"
    )
    assert _bare_judged(dataclasses.replace(_BARE_DENIED, terminal=among)) == (False, False)


def test_this_python_s_own_traceback_is_no_other_road(tmp_path):
    """Whichever way the Python that runs this lays a statement out."""
    path = tmp_path / "source.py"
    path.write_text(_SOURCE)
    spec = importlib.util.spec_from_file_location("login_source", path)
    assert spec is not None
    assert spec.loader is not None
    with pytest.raises(PermissionError) as raised:
        spec.loader.exec_module(importlib.util.module_from_spec(spec))
    tb = raised.value.__traceback__
    assert tb is not None
    printed = "".join(traceback.format_exception(None, raised.value, tb.tb_next))
    assert "in login" in printed
    assert _login_seen.other_road(printed) is None
    assert _login_seen.raised_last(printed, PermissionError, Printer.PYTHON) == "denied"


_HEADER = "Traceback (most recent call last):\r\n"
_SWITCHED = f"    su - {_BARE}\r\n"


@pytest.mark.parametrize(
    "shown",
    [
        f'{_HEADER}  File "<string>", line 1, in <module>\r\n{_SWITCHED}',
        f'{_HEADER}  File "/no/such/file.py", line 1, in login\r\n{_SWITCHED}',
        f'{_HEADER}  File "{{path}}", line 23, in <module>\r\n{_SWITCHED}',
        f'{_HEADER}  File "{{path}}", line 23, in <module>\r\n    outer()\r\n{_SWITCHED}',
        f'{_HEADER}  File "{{path}}", line 900, in <module>\r\n{_SWITCHED}',
        '  File "{path}", line 18, in outer\r\n    sudo=sudo,\r\n',
        f'{_HEADER}KeyError: 1\r\n  File "{{path}}", line 18, in outer\r\n    sudo=sudo,\r\n',
        _BOXED.split("\u2570", maxsplit=1)[0],
        _BOXED.replace("\u2570", "su - x\n\u2570"),
    ],
    ids=[
        *("no source", "a file not there", "for its source", "after its source", "past its end"),
        *("no header", "in a message", "an unclosed box", "a line in the box"),
    ],
)
def test_what_is_no_frame_is_read_for_another_road(shown, tmp_path):
    """A frame is what a traceback's block, or a closed box, holds, and its source is what the
    file it names says there."""
    path = tmp_path / "source.py"
    path.write_text(_SOURCE)
    told = f"{shown.replace('{path}', str(path))}PermissionDenied: {_BARE_LINE}\r\n"
    assert _login_seen.other_road(told) is not None
    assert _bare_judged(dataclasses.replace(_BARE_DENIED, terminal=told)) == (False, False)


@pytest.mark.parametrize("by", Printer)
def test_an_error_s_later_line_is_its_message_and_no_error(frames, by):
    """The error that ended a login is the first line after its traceback's frames."""
    said = f"PermissionDenied: {_BARE_LINE}\r\n"
    read = _login_seen.raised_last
    assert read(f"{frames}{said}", asyncssh.PermissionDenied, by) == _BARE_LINE
    wrapped = f"{frames}RuntimeError: wrapper failed\r\n{said}"
    assert read(wrapped, asyncssh.PermissionDenied, by) is None
    chained = f"{frames}KeyError: 1\r\n\r\nDuring handling:\r\n\r\n{frames}{said}"
    assert read(chained, asyncssh.PermissionDenied, by) == _BARE_LINE


@pytest.mark.parametrize(
    "head", ["re.error", "other.PermissionDenied", "misc.PermissionDenied", "asyncssh.error"]
)
def test_a_class_of_the_same_name_from_elsewhere_is_not_the_denial(head):
    said = dataclasses.replace(_BARE_DENIED, terminal=f"{head}: {_BARE_LINE}\r\n")
    assert _bare_judged(said) == (False, False)
    known = _BARE_REFUSED.terminal
    assert known.startswith("error: ")
    other = dataclasses.replace(_BARE_REFUSED, terminal=known.replace("error", "re.error", 1))
    assert _bare_judged(other) == (False, False)


@pytest.mark.parametrize("head", ["PermissionDenied", "asyncssh.misc.PermissionDenied", "error"])
def test_a_denial_is_read_under_each_head_an_error_is_printed_with(head):
    said = dataclasses.replace(_BARE_DENIED, terminal=f"{head}: {_BARE_LINE}\r\n")
    assert _bare_judged(said) == (True, True)


def test_a_console_owes_its_own_refusal_of_what_was_typed_and_telnet_another():
    typed = f"error: h: console s:4001 (dial=raw) login refused for {_BARE!r}\r\n"
    console = dataclasses.replace(_BARE_DENIED, terminal=typed)
    no_shell = f"ConnectionError: {telnet_denial(_BARE).spoken('h')}\r\n"
    telnet = dataclasses.replace(_BARE_DENIED, terminal=no_shell)
    own = {"ssh": _BARE_DENIED, "console": console, "telnet": telnet}
    for term in own:
        for route, seen in own.items():
            assert _bare_judged(seen, term) == ((route == term,) * 2), (term, route)


@pytest.mark.parametrize(
    "seen",
    [
        dataclasses.replace(
            _BARE_REFUSED,
            entered=True,
            code=0,
            terminal=f"{login_contract._BANNER}{_BARE}@h:~$ ",
            escaped=True,
        ),
        dataclasses.replace(
            _BARE_REFUSED,
            terminal=f"[otto] proxying to {_BARE}...\r\n{login_contract._BANNER}Password: ",
            code=0,
            escaped=True,
        ),
        dataclasses.replace(
            _BARE_REFUSED,
            terminal=f"[otto] proxying to {_BARE}...\r\nError: becoming {_BARE!r} asked for a "
            "password and this cred has none\r\n",
        ),
        dataclasses.replace(_BARE_REFUSED, terminal="Error: Connection refused\r\n"),
        dataclasses.replace(_BARE_REFUSED, terminal=f"ConnectionError: {_BARE}\r\n"),
        dataclasses.replace(_BARE_DENIED, code=0),
        dataclasses.replace(_BARE_REFUSED, code=0),
        dataclasses.replace(_BARE_REFUSED, code=None),
        dataclasses.replace(
            _BARE_DENIED, terminal=f"su - {_BARE}\r\nPassword: \r\n{_BARE_DENIED.terminal}"
        ),
        dataclasses.replace(
            _BARE_REFUSED, terminal=f"su - {_BARE}\r\nPassword: \r\n{_BARE_REFUSED.terminal}"
        ),
        _before(_BARE_DENIED, "sudo: a password is required"),
        _before(_BARE_REFUSED, "sudo: a password is required"),
        _after(_BARE_DENIED, "RuntimeError: closing failed"),
        _after(_BARE_DENIED, "\r\nRuntimeError: closing failed"),
        _after(_BARE_REFUSED, "RuntimeError: closing failed"),
        _after(_BARE_REFUSED, "\r\nRuntimeError: closing failed"),
        dataclasses.replace(
            _BARE_DENIED, terminal=f"RuntimeError: PermissionDenied: {_BARE_LINE}\r\n"
        ),
        dataclasses.replace(_BARE_DENIED, code=-15),
        dataclasses.replace(_BARE_REFUSED, code=143),
        dataclasses.replace(
            _BARE_REFUSED,
            terminal=_BARE_REFUSED.terminal.replace(f"of {_BARE!r}", "of 'root'").replace(
                f"{_BARE!r} is not", "'root' is not"
            ),
        ),
        dataclasses.replace(
            _BARE_REFUSED, terminal=_BARE_REFUSED.terminal.replace(repr(_LOGIN), "'someone'")
        ),
    ],
    ids=[
        *("a shell", "su's prompt", "su started, then refused", "another error"),
        *("an error naming them", "denied with 0", "refused with 0", "no end"),
        *("su typed, then denied", "su typed, then refused"),
        *("sudo asked, then denied", "sudo asked, then refused"),
        *("denied, then a fault", "denied, then a fault apart"),
        *("refused, then a fault", "refused, then a fault apart"),
        *("the denial in another error", "denied, ended by a signal", "refused, with 143"),
        *("a chain from root", "another connection"),
    ],
)
def test_anything_else_fails_the_part_and_is_never_absorbed(seen):
    assert _bare_judged(seen) == (False, False)


@pytest.mark.asyncio
async def test_the_refused_login_s_wrong_offers_are_all_refused_and_a_lax_judge_is_caught(
    monkeypatch,
):
    honest = dataclasses.replace(_SEEN, whoami=_value(_LOGIN))
    offers = _offers(_bare_cell(), _BARE, honest)
    named = [name for name in offers if name.endswith(f"offered as the refusal of {_BARE}")]
    assert len(named) == 26
    assert len(offers) == len(named)
    assert await passing_directions(offers) == []
    monkeypatch.setattr(_login_seen, "judge_refused_login", lambda *_args, **_by: None)
    assert await passing_directions(offers) == named


class _AccountHost:
    """A host whose account database answers *retcode* for every account."""

    def __init__(self, retcode: int) -> None:
        self.retcode, self.asked = retcode, []

    async def run(self, command: str, **_kwargs) -> Results:
        self.asked.append(command)
        output = _LOGIN if command == POSIX.whoami_command else ""
        code = 0 if command == POSIX.whoami_command else self.retcode
        status = Status.Success if code == 0 else Status.Failed
        return Results.collect(
            items=[CommandResult(status=status, output=output, command=command, retcode=code)]
        )


@pytest.mark.asyncio
async def test_a_missing_account_fails_the_login_item_before_any_login(monkeypatch, tmp_path):
    watch_mints()
    host = _AccountHost(2)

    async def no_login(*_args):
        raise AssertionError("a login was made")

    monkeypatch.setattr(login_contract, "see_login", no_login)
    resolved = _asking(_bare_cell(open_host=lambda: contextlib.nullcontext(host)), _BARE)
    with pytest.raises(OwnedFileError, match='vagrant provision zephyr --provision-with "common'):
        await login_contract.test_a_login_lands_as_the_user_it_names(
            resolved, Path("/scripted-scratch"), tmp_path
        )
    assert any(command == f"getent passwd {_BARE}" for command in host.asked)


@pytest.mark.asyncio
@pytest.mark.parametrize("term", ["ssh", "console"])
async def test_the_account_check_leaves_a_console_s_line_as_found(monkeypatch, term):
    watch_mints()
    line = _ConsoleLine("shell")
    monkeypatch.setattr(labdata, "make_console_host", line.host)
    host = _AccountHost(0)
    resolved = _asking(_bare_cell(term, open_host=lambda: contextlib.nullcontext(host)), _BARE)
    found: "list[str]" = []
    await login_contract.check_accounts(resolved, found)
    assert found == []
    assert line.resets == (1 if term == "console" else 0)


@pytest.mark.asyncio
async def test_the_account_check_opens_no_console_where_the_device_has_another_way_in(monkeypatch):
    """The accounts are read through the setup host, proved to be the login, and nothing else."""
    watch_mints()
    line, host = _ConsoleLine("shell"), _AccountHost(0)
    monkeypatch.setattr(labdata, "make_console_host", line.host)
    beside = _bare_cell(
        "console",
        open_host=_never_opened,
        open_setup_host=lambda: contextlib.nullcontext(host),
        setup_login=_LOGIN,
    )
    await login_contract.check_accounts(_asking(beside, _BARE), [])
    assert line.resets == 0
    assert host.asked[0] == POSIX.whoami_command
    assert any(command.startswith("getent passwd") for command in host.asked[1:])


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [None, _OTHER, _PROXY, ROOT_LOGIN])
async def test_an_item_naming_no_refused_user_opens_no_host_to_check(user):
    await login_contract.check_accounts(_asking(_bare_cell(), user), [])


def test_root_with_a_declared_password_is_asked_by_name():
    asked = _logins_asked(_cell(root_by_name=True))
    assert (asked[-1].user, asked[-1].owed) == (ROOT_LOGIN, login_contract.Answer(ROOT_LOGIN))
    assert login_contract.part_names(asked[-1]) == ["elevated/login/is-user", "elevated/login/left"]


def test_a_root_login_with_no_one_to_reach_makes_one_login():
    resolved = _root_login_cell()
    assert login_contract.applicable_cell(resolved)
    assert [a.user for a in _logins_asked(resolved)] == [None]
    assert known_failure(resolved, "identity-login") is None


def test_a_proxy_typed_from_root_is_not_left_by_exit():
    resolved = _cell(proxy_users=(ProxyUser(login=_PROXY, proxy="su", via=ROOT_LOGIN),))
    proxy = next(a for a in _logins_asked(resolved) if a.user == _PROXY)
    assert not proxy.by_exit


def test_a_hooked_cell_and_a_cell_with_nowhere_to_put_a_file_are_outside_the_domain():
    assert login_contract.applicable_cell(_cell())
    assert not login_contract.applicable_cell(_cell(hooked=True))
    assert not login_contract.applicable_cell(_cell(remote_scratch=None))
    assert not login_contract.applicable_cell(_cell(cell=Cell("scripted", "local", "transfer")))


@pytest.mark.parametrize(
    ("user", "parts", "issue"),
    [
        (
            _OTHER,
            {"named/login/is-user", "named/login/denied", "named/login/left"},
            1823,
        ),
        (ROOT_LOGIN, {"elevated/login/prompted"}, 1823),
        (_PROXY, {"elevated/login/left"}, 1995),
    ],
)
def test_the_known_failure_of_an_item_is_its_own_login_s_alone(user, parts, issue):
    """Every part of a refused login, and a proxied one's way out."""
    resolved = _asking(_cell(), user)
    known = known_failure(resolved, "identity-login")
    assert known is not None
    assert known.raises.parts == parts
    assert re.findall(r"#\d+", known.reason) == [f"#{issue}"]


def test_a_cell_is_asked_the_logins_of_its_table_and_no_other():
    asked = [None, _OTHER, _PROXY, _BARE, ROOT_LOGIN]
    assert [user for user in asked if login_contract.applicable_cell(_asking(_cell(), user))] == [
        None,
        _OTHER,
        _PROXY,
        ROOT_LOGIN,
    ]
    root = _root_login_cell()
    assert [u for u in asked if login_contract.applicable_cell(_asking(root, u))] == [None]


_PROXY_REFUSED = """
[[identity-login.known_failure]]
issue = 1823
says  = "a user whose chain starts from another account is refused"
where = {}
fails = ["elevated/login/*"]
"""
"""What a host no lab entry has is owed: a proxy user typed from an account that is not the
login's."""


def test_a_proxy_typed_from_another_account_does_not_land(own_entries):
    """Read off the first part of its login: the way out alone broken, it lands."""
    resolved = _cell(proxy_users=(ProxyUser(login=_PROXY, proxy="su", via=_OTHER),))
    lands = functools.partial(login_contract.reached_from_the_login, resolved)
    assert lands(_item_of(resolved, _PROXY))
    own_entries(_PROXY_REFUSED)
    assert not lands(_item_of(resolved, _PROXY))
    assert lands(_item_of(resolved, None))


# --------------------------------------------------------------------------
# A typed command's value, read off the terminal
# --------------------------------------------------------------------------


def test_the_typed_line_never_holds_its_own_lines_whole():
    line = _login_session.typed_value_line("id -un", "otto-cf-1234")
    assert "Botto-cf-1234" not in line
    assert "Eotto-cf-1234" not in line
    assert "B''otto-cf-1234" in line


@pytest.mark.parametrize(
    ("printed", "output", "status"),
    [
        (b"Btok\r\nscripted\r\nEtok:0\r\n", "scripted", 0),
        (b"Btok\r\nEtok:0\r\n", "", 0),
        (b"Btok\r\ncat: /f: Permission denied\r\nEtok:1\r\n", "cat: /f: Permission denied", 1),
        (b"Btok\r\n\x1b[1mtwo\x1b[0m\r\nlines\r\nEtok:0\r\n", "two\nlines", 0),
    ],
)
def test_a_value_is_read_between_its_two_lines(printed, output, status):
    echo = b"$ echo B''tok; id -un 2>&1; echo E''tok:$?\r\n"
    got = _login_session.value_of(echo + printed, "id -un", "tok")
    assert (got.output, got.retcode, got.timed_out) == (output, status, False)


def test_a_value_whose_closing_line_never_came_is_timed_out_holding_what_was_shown():
    got = _login_session.value_of(b"\r\nBtok\r\nscripted\r\n", "id -un", "tok")
    assert got.timed_out
    assert "scripted" in got.output


class _Terminal:
    """A scripted login terminal: what each typed line makes the shell print."""

    def __init__(self, answers: "dict[str, bytes]") -> None:
        self._answers = answers
        self._pending = b""
        self.terminal = b""
        self.typed: "list[str]" = []

    def sendline(self, line: str) -> None:
        self.typed.append(line)
        token = re.search(r"B''(\S+);", line)
        assert token is not None
        command = line.split("; ")[1].removesuffix(" 2>&1")
        printed = self._answers[command]
        self._pending += line.encode() + b"\r\n"
        if printed is not None:
            self._pending += b"B" + token.group(1).encode() + b"\r\n" + printed
            self._pending += b"E" + token.group(1).encode() + b":0\r\n"

    def expect(self, pattern: "re.Pattern[bytes]", *, timeout: float) -> bytes:
        if not pattern.search(self._pending):
            raise TimeoutError("not shown")
        self.terminal += self._pending
        taken, self._pending = self._pending, b""
        return taken


def test_typed_value_types_once_and_reads_its_value():
    terminal = _Terminal({"id -un": b"scripted\r\n"})
    got = _login_session.typed_value(terminal, "id -un")  # type: ignore[arg-type]
    assert (got.output, got.retcode) == ("scripted", 0)
    assert len(terminal.typed) == 1


# --------------------------------------------------------------------------
# The judges, each in both directions
# --------------------------------------------------------------------------


def _value(output: str, retcode: int = 0) -> CommandResult:
    status = Status.Success if retcode == 0 else Status.Failed
    return CommandResult(status=status, output=output, command="c", retcode=retcode)


_SECRET = OwnedFile(path=PurePosixPath("/s/a.secret"), token="otto-cf-aaaa", owner=_LOGIN)
_READABLE = OwnedFile(path=PurePosixPath("/s/b.secret"), token="otto-cf-bbbb", owner=_LOGIN)
_FILES = login_contract.Files(secret=_SECRET, readable=_READABLE)
_BANNER = login_contract._BANNER
_NOTICE = _login_seen.CLOSING_NOTICE

_SEEN = _login_seen.LoginSeen(
    entered=True,
    code=0,
    terminal=f"{_BANNER}$ ",
    whoami=_value(_OTHER),
    refused_read=_value(read_refusal(_SECRET.path), 1),
    allowed_read=_value(_READABLE.token),
    left=_login_seen.Left(ready=True, ended=True, code=0, after=f"exit\r\nlogout\r\n{_NOTICE}"),
)


_OWN = dataclasses.replace(_SEEN, whoami=_value(_LOGIN), refused_read=_value(_SECRET.token))
"""The login's own, which reads both files: what a control makes the honest one it needs from."""


@pytest.mark.parametrize(
    ("read", "got"),
    [
        ("refused_read", _value(read_refusal(_SECRET.path), 1)),
        ("refused_read", None),
        ("refused_read", _value(_READABLE.token)),
        ("allowed_read", _value(read_refusal(_READABLE.path), 1)),
        ("allowed_read", None),
    ],
)
def test_a_control_whose_owner_could_not_read_the_files_fails(read, got):
    """Before the refusal another account owes is made from it: a mode-600 file its owner cannot
    read either is refused for another reason than its mode."""
    _offers(_cell(), _OTHER)
    with pytest.raises(AssertionError, match="the owner's"):
        _offers(_cell(), _OTHER, dataclasses.replace(_OWN, **{read: got}))


def test_the_honest_login_passes_every_judge():
    _login_seen.judge_entered_as(_SEEN, _OTHER, _LABEL, "honest")
    login_contract.judge_denied(_SEEN, _FILES, _LABEL, "honest")
    _login_seen.judge_left(_cell(), _SEEN, _LABEL, "honest")


_PROMPTED = _login_seen.LoginSeen(
    entered=False,
    code=0,
    terminal=f"[otto] proxying to root...\r\n{_BANNER}Password: ",
    escaped=True,
    settled=True,
)


def test_an_honest_prompt_passes():
    login_contract.judge_prompted(_PROMPTED, _LABEL, "honest")


def test_the_prompt_is_read_with_otto_s_own_su_pattern():
    assert login_contract.PASSWORD_PROMPT.pattern.startswith(_SU_PROMPT.encode())


def _left(left: "_login_seen.Left") -> "_login_seen.LoginSeen":
    return dataclasses.replace(_SEEN, left=left)


@pytest.mark.parametrize(
    "wrong",
    [
        lambda: _login_seen.judge_entered_as(_SEEN, _LOGIN, _LABEL, "c"),
        lambda: _login_seen.judge_entered_as(_PROMPTED, _OTHER, _LABEL, "c"),
        lambda: _login_seen.judge_entered_as(
            dataclasses.replace(_SEEN, end_fault="stuck"), _OTHER, _LABEL, "c"
        ),
        lambda: login_contract.judge_denied(
            dataclasses.replace(_SEEN, refused_read=_SEEN.allowed_read), _FILES, _LABEL, "c"
        ),
        lambda: login_contract.judge_denied(
            dataclasses.replace(_SEEN, allowed_read=_SEEN.refused_read), _FILES, _LABEL, "c"
        ),
        lambda: login_contract.judge_denied(
            dataclasses.replace(_SEEN, refused_read=None), _FILES, _LABEL, "c"
        ),
        lambda: _login_seen.judge_left(_cell(), dataclasses.replace(_SEEN, left=None), _LABEL, "c"),
        lambda: _login_seen.judge_left(
            _cell(),
            _left(_login_seen.Left(ready=True, ended=False, code=None, after="exit\r\n$ ")),
            _LABEL,
            "c",
        ),
        lambda: _login_seen.judge_left(
            _cell(),
            _left(
                _login_seen.Left(ready=True, ended=True, code=0, after=f"exit\r\nv@h:~$ {_NOTICE}")
            ),
            _LABEL,
            "c",
        ),
        lambda: _login_seen.judge_left(
            _cell(),
            _left(_login_seen.Left(ready=True, ended=True, code=2, after="")),
            _LABEL,
            "c",
        ),
        lambda: login_contract.judge_prompted(_SEEN, _LABEL, "c"),
        lambda: login_contract.judge_prompted(
            dataclasses.replace(
                _PROMPTED,
                code=1,
                terminal="Error: scripted: unknown login 'root'; creds define: x\r\n",
            ),
            _LABEL,
            "c",
        ),
        lambda: login_contract.judge_prompted(
            dataclasses.replace(_PROMPTED, terminal=f"{_BANNER}Password: \r\nroot@host:~# "),
            _LABEL,
            "c",
        ),
        lambda: login_contract.judge_prompted(
            dataclasses.replace(_PROMPTED, terminal="vagrant@host's password: "), _LABEL, "c"
        ),
        lambda: login_contract.judge_prompted(
            dataclasses.replace(_PROMPTED, settled=False), _LABEL, "c"
        ),
    ],
    ids=[
        "another-user",
        "no-shell-as-a-user",
        "a-capture-that-could-not-end",
        "a-readable-file-as-refused",
        "a-refusal-as-read",
        "files-never-read",
        "never-left-by-exit",
        "still-open-after-exit",
        "a-prompt-before-the-notice",
        "non-zero-after-exit",
        "a-shell-offered-as-the-prompt",
        "otto-s-refusal-offered-as-the-prompt",
        "a-shell-prompt-after-the-password-prompt",
        "the-connection-s-own-password-challenge",
        "a-prompt-that-never-settled",
    ],
)
def test_each_judge_refuses_a_wrong_value(wrong):
    with pytest.raises(AssertionError):
        wrong()


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [None, _OTHER, _PROXY, _BARE, ROOT_LOGIN])
async def test_the_control_s_offered_values_are_all_refused(user):
    wrong = _offers(_bare_cell(), user)
    assert wrong
    assert await passing_directions(wrong) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("dropped", "offers"),
    [
        ("seen.refused_read is not None", ["a mode-600 file that was not read"]),
        ("seen.allowed_read is not None", ["a mode-644 file that was not read"]),
    ],
)
async def test_the_file_offers_reach_each_read(monkeypatch, dropped, offers):
    """The judge of the two reads refuses each offer of :func:`wrong_denials` on the read it
    changes: with that read taken from the honest login, it passes it."""
    honest = _SEEN
    field = "refused_read" if "refused" in dropped else "allowed_read"
    judged = login_contract.judge_denied

    def lax(seen, files, label, what):
        judged(dataclasses.replace(seen, **{field: getattr(honest, field)}), files, label, what)

    wrong = login_contract.wrong_denials(honest, _FILES, _LABEL)
    monkeypatch.setattr(login_contract, "judge_denied", lax)
    passed = await passing_directions(wrong)
    assert {name.split(",")[0] for name in passed} >= set(offers)
    assert len(passed) in (3, 4)
    assert len(passed) < len(wrong)


@pytest.mark.asyncio
async def test_a_lax_way_out_judge_is_caught_by_the_control(monkeypatch):
    wrong = _offers(_cell(), _PROXY)
    monkeypatch.setattr(_login_seen, "judge_left", lambda *_args: None)
    passed = await passing_directions(wrong)
    assert f"a drop to {_LOGIN}'s shell after exit" in passed
    assert "a shell prompt before otto's closing notice" in passed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("dropped", "offer"),
    [
        ("left.ready", "exit typed with no prompt settled"),
        ("exit_echoed(left)", "a closing notice with no exit echoed"),
        ("left.ended", "a login still open after exit"),
        ("left.code == 0", "a login that ended non-zero after exit"),
        (
            "not drawn_after_exit(resolved, left.after)",
            "a shell prompt before otto's closing notice",
        ),
        ("seen.end_fault is None", "an exit whose capture could not end"),
    ],
)
async def test_each_way_out_offer_is_refused_by_its_own_assertion_alone(
    monkeypatch, dropped, offer
):
    """The way-out judge without one assertion passes that assertion's offer, and only it."""
    wrong = _offers(_cell(), _PROXY)
    tree = ast.parse(inspect.getsource(_login_seen.judge_left))
    judge = tree.body[0]
    assert isinstance(judge, ast.FunctionDef)
    kept = [
        line
        for line in judge.body
        if not (isinstance(line, ast.Assert) and ast.unparse(line.test) == dropped)
    ]
    assert len(kept) == len(judge.body) - 1
    judge.body = kept
    scope = dict(vars(_login_seen))
    exec(compile(tree, "judge_left", "exec"), scope)  # noqa: S102 - the judge's own source
    monkeypatch.setattr(_login_seen, "judge_left", scope["judge_left"])
    assert await passing_directions(wrong) == [offer]


# --------------------------------------------------------------------------
# A prompt at the end of the terminal, by the cell's measured shape and account
# --------------------------------------------------------------------------


def test_only_a_prompt_ending_the_output_before_the_notice_is_a_returned_shell():
    resolved = _cell()
    assert _login_seen.drawn_after_exit(resolved, f"exit\r\nlogout\r\nv@h:~$ {_NOTICE}")
    assert not _login_seen.drawn_after_exit(resolved, f"exit\r\nlogout\r\n{_NOTICE}")
    assert not _login_seen.drawn_after_exit(resolved, "v@h:~$ exit\r\nlogout\r\n")
    saving = f"exit\r\nSaving history: 100%\r\nDone >\r\n{_NOTICE}"
    assert not _login_seen.drawn_after_exit(resolved, saving)


def test_the_prompt_names_its_account_where_the_cell_s_shape_does():
    assert _login_seen.prompt_account(_cell(), "exit\r\nv@h:~$ ") == "v"
    assert _login_seen.prompt_account(_cell(), "exit\r\n~ # ") is None
    assert _login_seen.prompt_account(_cell(vocabulary=BUSYBOX), "exit\r\n~ # ") is None


#: The console's drop after exit, as the bed showed it: bracketed paste off for the
#: echoed ``exit``, then on again straight before the login's prompt.
_CONSOLE_DROP = "exit\r\n\x1b[?2004l\rexit\r\n\x1b[?2004hvagrant@test2:~$ "

#: The same drop over ssh or telnet, with no escape before the prompt.
_REMOTE_DROP = "exit\r\nlogout\r\nvagrant@test2:~$ "


@pytest.mark.parametrize("after", [_CONSOLE_DROP, _REMOTE_DROP], ids=["console", "ssh-telnet"])
def test_the_account_is_read_past_the_terminal_s_escapes(after):
    assert _login_seen.prompt_account(_cell(), after) == "vagrant"
    assert _login_seen.shell_prompt(_cell()).search(after)
    drop = _login_seen.Left(
        ready=True,
        ended=False,
        code=None,
        after=after,
        dropped=True,
        account=_login_seen.prompt_account(_cell(), after),
        fallback=_login_seen.ESCAPE_ENDED,
    )
    asked = dataclasses.replace(_PROXIED, switched_from="vagrant")
    assert login_contract.surprise(_cell(), asked, _left(drop), _FILES) is None


def test_a_console_drop_before_the_notice_is_a_returned_shell():
    assert _login_seen.drawn_after_exit(_cell(), f"{_CONSOLE_DROP}{_NOTICE}")


def test_a_cell_with_no_measured_shape_keeps_the_generic_prompt():
    resolved = _cell(vocabulary=dataclasses.replace(POSIX, shell_prompt_pattern=None))
    assert _login_seen.shell_prompt(resolved).search("exit\r\n~ # ")


# --------------------------------------------------------------------------
# Only the filed defects' own evidence fails as their parts
# --------------------------------------------------------------------------

_SECOND = login_contract.Asked(
    _OTHER, login_contract.Answer(_OTHER), denied=True, switched_from=_LOGIN, role="named"
)
_ROOT = login_contract.Asked(
    ROOT_LOGIN, login_contract.Prompted(), switched_from=_LOGIN, role="elevated"
)
_PROXIED = login_contract.Asked(
    _PROXY, login_contract.Answer(_PROXY), denied=True, switched_from=_LOGIN, role="elevated"
)


def _refused_with(text: str, code: "int | None" = 1) -> "_login_seen.LoginSeen":
    return _login_seen.LoginSeen(entered=False, code=code, terminal=text)


_DIRECT = (
    f"error: scripted: login is authenticated as 'scripted', but --user '{_OTHER}' resolves to\r\n"
    "a direct login of 'scripted-other'; starting a fresh connection as 'scripted-other' is not "
    "\r\nsupported.\r\n\r\nOutput directory: /tmp/run/xdir/host/login\r\n"
)
_UNKNOWN = "error: unknown login 'root'; creds define: scripted, scripted-other\r\n"


def test_otto_s_measured_refusal_is_the_known_defect():
    assert login_contract.surprise(_cell(), _SECOND, _refused_with(_DIRECT), _FILES) is None
    assert login_contract.surprise(_cell(), _ROOT, _refused_with(_UNKNOWN), _FILES) is None


@pytest.mark.parametrize(
    ("asked", "seen"),
    [
        (_SECOND, dataclasses.replace(_SEEN, whoami=_value(_LOGIN))),
        (_SECOND, _refused_with("Traceback: something else\r\n")),
        (_SECOND, _refused_with(f"{_BANNER}v@h:~$ \r\n{_DIRECT}")),
        (_SECOND, _refused_with(_DIRECT.replace("login of 'scripted-other'", "login of 'root'"))),
        (_SECOND, _refused_with(_DIRECT.replace("\r\n\r\nO", "\r\nRuntimeError: x\r\n\r\nO"))),
        (_SECOND, _refused_with(f"[sudo] password for v: \r\n{_DIRECT}")),
        (_SECOND, _refused_with(_DIRECT, code=-9)),
        (_ROOT, _refused_with(f"{_UNKNOWN}RuntimeError: closing failed\r\n")),
        (_ROOT, _refused_with(_UNKNOWN, code=0)),
        (_ROOT, _refused_with(_UNKNOWN, code=None)),
        (_ROOT, dataclasses.replace(_PROMPTED, code=None)),
        (_ROOT, dataclasses.replace(_PROMPTED, settled=False)),
    ],
    ids=[
        "a-shell-as-another-account",
        "another-crash",
        "a-banner-then-the-refusal",
        "a-chain-from-root",
        "the-refusal-then-a-fault",
        "the-refusal-after-sudo",
        "the-refusal-ended-by-a-signal",
        "unknown-then-a-fault",
        "status-zero",
        "never-ended",
        "a-prompt-whose-login-did-not-end",
        "a-prompt-that-never-settled",
    ],
)
def test_anything_else_a_refused_login_does_is_a_surprise(asked, seen):
    assert login_contract.surprise(_cell(), asked, seen, _FILES) is not None


def test_a_fixed_login_is_no_surprise_and_turns_the_expected_failure_strictly_red():
    assert login_contract.surprise(_cell(), _SECOND, _SEEN, _FILES) is None
    assert login_contract.surprise(_cell(), _ROOT, _PROMPTED, _FILES) is None


@pytest.mark.parametrize(
    ("left", "known"),
    [
        (_login_seen.dropped_left(_cell(), _LOGIN), True),
        (dataclasses.replace(_login_seen.dropped_left(_cell(), _LOGIN), account=None), False),
        (_login_seen.dropped_left(_cell(), ROOT_LOGIN), False),
        (
            _login_seen.dropped_left(
                _cell(), _LOGIN, fallback=_login_seen.Ending(None, escaped=True, fault="stuck")
            ),
            False,
        ),
        (
            _login_seen.dropped_left(_cell(), _LOGIN, fallback=_login_seen.Ending(1, escaped=True)),
            False,
        ),
        (
            _login_seen.dropped_left(
                _cell(), _LOGIN, fallback=_login_seen.Ending(0, escaped=False)
            ),
            False,
        ),
        (
            _login_seen.dropped_left(
                _cell(), _LOGIN, fallback=_login_seen.Ending(0, escaped=True, fault="failed")
            ),
            False,
        ),
        (_login_seen.Left(ready=True, ended=False, code=None, after="exit\r\n"), False),
        (_login_seen.Left(ready=True, ended=True, code=1, after=f"exit\r\n{_NOTICE}"), False),
        (
            _login_seen.Left(ready=True, ended=True, code=0, after=f"exit\r\nv@h:~$ {_NOTICE}"),
            False,
        ),
        (
            _login_seen.Left(ready=True, ended=True, code=0, after=f"exit\r\nlogout\r\n{_NOTICE}"),
            True,
        ),
    ],
    ids=[
        "the-drop",
        "an-anonymous-prompt-on-a-cell-whose-prompt-names-its-account",
        "a-drop-to-another-account",
        "a-drop-the-escape-could-not-end",
        "a-drop-that-then-ended-non-zero",
        "a-drop-that-ended-without-the-escape",
        "a-drop-the-escape-ended-with-a-fault",
        "neither-ended-nor-prompted",
        "non-zero",
        "a-prompt-then-status-zero",
        "a-clean-end",
    ],
)
def test_only_a_drop_to_the_login_s_shell_is_the_known_way_out_defect(left, known):
    seen = dataclasses.replace(_SEEN, left=left)
    assert (login_contract.surprise(_cell(), _PROXIED, seen, _FILES) is None) is known


@pytest.mark.parametrize(
    ("asked", "seen", "surprised"),
    [
        (_SECOND, _refused_with(f"{_BANNER}v@h:~$ \r\n{_DIRECT}"), True),
        (_ROOT, dataclasses.replace(_PROMPTED, code=None), True),
        (
            _PROXIED,
            _left(
                _login_seen.Left(ready=True, ended=True, code=0, after=f"exit\r\nv@h:~$ {_NOTICE}")
            ),
            True,
        ),
        (_SECOND, _refused_with(_DIRECT), False),
    ],
    ids=["banner-then-refusal", "unended-prompt", "prompt-then-zero", "the-refusal"],
)
def test_a_failed_expected_part_is_absorbed_only_with_the_defect_seen(asked, seen, surprised):
    resolved = _cell()
    parts = login_contract.Parts(_LABEL)
    login_contract.judge_into(parts.bounded, resolved, asked, seen, _FILES)
    found = login_contract.surprise(resolved, asked, seen, _FILES)
    surprises = [found] if found is not None else []
    with pytest.raises(AssertionError) as raised:
        login_contract.finish(parts, surprises)
    assert isinstance(raised.value, PartsFailed) is not surprised


def test_a_surprise_fails_the_item_as_itself_beside_the_parts():
    parts = login_contract.Parts(_LABEL)
    with parts.bounded("x/login/is-user"):
        raise AssertionError("broken")
    with pytest.raises(AssertionError) as raised:
        login_contract.finish(parts, ["a surprise"])
    assert not isinstance(raised.value, PartsFailed)
    assert "a surprise" in str(raised.value)
    assert "broken" in str(raised.value)


# --------------------------------------------------------------------------
# One login, on a scripted terminal
# --------------------------------------------------------------------------


class _Scripted:
    """A login's terminal showing *shown* at once and *reads* one per read once a line is
    typed (at once where nothing is shown), then ending at *code* or staying open; where
    *escape* is ``"ignored"``, otto's escape does nothing, else it ends the login at
    *escape_code*."""

    def __init__(
        self,
        reads: "list[bytes]",
        code: "int | None",
        *,
        shown: bytes = b"",
        escape: str = "ends",
        escape_code: int = 0,
    ) -> None:
        self._reads = list(reads)
        self._code = code
        self._typed = not shown
        self._escape = escape
        self._escape_code = escape_code
        self.terminal = shown
        self.escaped = False
        self.exited = False

    def _next(self) -> bytes:
        if not self._typed:
            return b""
        fresh = self._reads.pop(0) if self._reads else b""
        self.terminal += fresh
        return fresh

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        self.exited = True

    def sendline(self, line: str) -> None:
        self._typed = True

    def drain(self, duration: float) -> bytes:
        return self._next()

    def expect(self, pattern, *, timeout: float) -> bytes:
        if isinstance(pattern, bytes):
            pattern = re.compile(re.escape(pattern))
        while not pattern.search(self.terminal) and self._reads and self._typed:
            self._next()
        if pattern.search(self.terminal):
            return self.terminal
        raise TimeoutError("not shown")

    def disconnect(self) -> None:
        self.escaped = True
        self._typed = True
        if self._escape == "ignored":
            return
        self._reads.append(b"[otto] disconnected from host.\r\n")
        self._code = self._escape_code

    def finish(self, timeout: float) -> int:
        self._next()
        if self._reads or self._code is None:
            raise TimeoutError("still open")
        return self._code


def test_a_returned_shell_after_exit_is_left_at_once_as_the_drop():
    terminal = _Scripted([b"exit\r\nlogout\r\n", b"v@h:~$ "], code=None, shown=b"v@h:~$ ")
    left = _login_seen.left_by_exit(terminal, _cell())  # type: ignore[arg-type]
    assert (left.ended, left.dropped, left.account) == (False, True, "v")
    assert terminal.escaped
    assert left.fallback == _login_seen.ESCAPE_ENDED
    assert _login_seen.known_drop(_cell(), "v", _left(left))


@pytest.mark.parametrize(
    ("options", "code"),
    [({"escape": "ignored"}, None), ({"escape_code": 1}, 1)],
    ids=["the-escape-fails", "a-non-zero-end"],
)
def test_a_drop_whose_escape_did_not_end_it_whole_is_not_the_known_one(options, code):
    terminal = _Scripted([b"exit\r\n", b"v@h:~$ "], code=None, shown=b"v@h:~$ ", **options)
    left = _login_seen.left_by_exit(terminal, _cell())  # type: ignore[arg-type]
    assert (left.dropped, left.account) == (True, "v")
    assert left.fallback is not None
    assert left.fallback.code == code
    assert (left.fallback.fault is None) is (code is not None)
    assert not _login_seen.known_drop(_cell(), "v", _left(left))


def test_a_drop_whose_capture_then_could_not_end_is_not_the_known_one():
    drop = _left(_login_seen.dropped_left(_cell(), _LOGIN))
    assert _login_seen.known_drop(_cell(), _LOGIN, drop)
    stuck = dataclasses.replace(drop, end_fault="session still runs")
    assert not _login_seen.known_drop(_cell(), _LOGIN, stuck)


def test_a_clean_end_after_exit_is_seen_ended():
    terminal = _Scripted([b"exit\r\nlogout\r\n"], code=0, shown=b"v@h:~$ ")
    left = _login_seen.left_by_exit(terminal, _cell())  # type: ignore[arg-type]
    assert (left.ended, left.code, left.dropped) == (True, 0, False)


def test_a_logout_whose_lines_end_in_prompt_characters_is_not_a_drop():
    reads = [b"exit\r\nSaving history: 100%\r\n", b"Done >\r\n", b""]
    terminal = _Scripted(reads, code=0, shown=b"v@h:~$ ")
    left = _login_seen.left_by_exit(terminal, _cell())  # type: ignore[arg-type]
    assert (left.ended, left.code, left.dropped) == (True, 0, False)
    assert not terminal.escaped


@pytest.mark.parametrize(
    ("reads", "settled"),
    [
        ([_BANNER.encode(), b"[otto] proxying to root...\r\nPass", b"word: "], True),
        ([_BANNER.encode(), b"Password: ", b"wrong\r\n"], False),
        ([_BANNER.encode(), b"Password: ", b"\r\nroot@h:~# "], False),
        ([b"vagrant@host's password: "], False),
    ],
    ids=["split-reads", "trailing-text", "a-shell-after-it", "the-connection-s-challenge"],
)
def test_the_prompt_is_judged_once_the_terminal_is_quiet(reads, settled, monkeypatch):
    monkeypatch.setattr(login_contract, "OPEN_S", 1.0)
    terminal = _Scripted(reads, code=None)
    seen = login_contract._seen_at_the_prompt(terminal, _cell())  # type: ignore[arg-type]
    assert seen.settled is settled
    passes = True
    try:
        login_contract.judge_prompted(seen, _LABEL, "c")
    except AssertionError:
        passes = False
    assert passes is settled


def test_a_login_that_never_opens_is_seen_ended_with_its_status():
    terminal = _Scripted([b"Error: refused\r\n"], code=1)
    asked = login_contract.Asked(_OTHER, login_contract.Answer(_OTHER), role="named")
    seen = login_contract.log_in(terminal, _cell(), asked, None)  # type: ignore[arg-type]
    assert (seen.entered, seen.code, seen.whoami, seen.escaped) == (False, 1, None, False)
    assert "refused" in seen.terminal


# --------------------------------------------------------------------------
# A login's whole life: its end recorded, the line recovered unless known free
# --------------------------------------------------------------------------


def _console_cell() -> ResolvedCell:
    return _cell(cell=Cell("scripted", "console", "transfer"))


class _ConsoleLine:
    """A scripted console line standing at *state* (``"shell"`` or ``"login"``), reset by the
    unprobed host's ``logout``; a probe, which logs in first, is refused on a line at a
    shell, as the console refuses it."""

    def __init__(self, state: str, *, breaks: bool = False) -> None:
        self.state = state
        self.resets = 0
        self.breaks = breaks
        self.order: "list[str]" = []
        self.found: "list[str]" = []

    def host(self, element: str):
        line = self

        class _Host:
            async def logout(self):
                line.order.append("reset")
                if line.breaks:
                    raise RuntimeError("the console did not answer the reset")
                line.resets += 1
                line.state = "login"
                return Result(status=Status.Success, msg="")

            async def close(self) -> None:
                pass

        return _Host()


def _probed(_resolved):
    raise AssertionError("a probed host logs in first, which a line at a shell refuses")


def _on_line(monkeypatch, line: _ConsoleLine) -> None:
    monkeypatch.setattr(labdata, "make_console_host", line.host)
    monkeypatch.setattr(login_contract, "setup_host_alone", _probed)


def _seen_by(monkeypatch, terminal, log_in=None, asked=_PROXIED, resolved=None):
    """The scripted line, and the login seen on *terminal*; what the login hands the
    collector is the line's ``found``."""
    line = _ConsoleLine("shell")
    _on_line(monkeypatch, line)

    async def capture(*_args, **_kwargs):
        return terminal

    monkeypatch.setattr(login_contract, "login_capture", capture)
    if log_in is not None:
        monkeypatch.setattr(login_contract, "log_in", log_in)
    cell = resolved if resolved is not None else _console_cell()
    return line, login_contract.see_login(cell, Path("/scripted"), asked, _FILES, line.found)


@pytest.mark.asyncio
async def test_recovery_brings_a_line_still_at_a_shell_to_its_login_prompt(monkeypatch):
    line = _ConsoleLine("shell")
    _on_line(monkeypatch, line)
    await login_contract.leave_line_as_found(_console_cell())
    assert (line.state, line.resets) == ("login", 1)


@pytest.mark.asyncio
async def test_every_console_login_that_may_have_dialled_is_reset(monkeypatch):
    plain = login_contract.Asked(None, login_contract.Answer(_LOGIN))

    def log_in(*_args):
        return dataclasses.replace(_SEEN, left=None, escaped=True, whoami=_value(_LOGIN))

    line, seeing = _seen_by(monkeypatch, _Scripted([], code=0), log_in, asked=plain)
    await seeing
    assert line.resets == 1


@pytest.mark.asyncio
async def test_a_refusal_before_dialling_and_a_login_off_the_console_are_not_reset(monkeypatch):
    def refused(*_args):
        return _refused_with(_DIRECT)

    line, seeing = _seen_by(monkeypatch, _Scripted([], code=1), refused, asked=_SECOND)
    await seeing
    assert line.resets == 0
    line, seeing = _seen_by(
        monkeypatch, _Scripted([], code=0), lambda *_args: _SEEN, resolved=_cell()
    )
    await seeing
    assert line.resets == 0


@pytest.mark.asyncio
async def test_a_child_that_ignores_the_escape_is_judged_and_the_line_recovered(monkeypatch):
    monkeypatch.setattr(_login_session, "END_S", 0.2)
    shown = f"{_BANNER}v@h:~$ ".encode()
    terminal = _Scripted([], code=None, shown=shown, escape="ignored")
    asked = login_contract.Asked(None, login_contract.Answer(_LOGIN))
    line, seeing = _seen_by(monkeypatch, terminal, asked=asked)
    monkeypatch.setattr(_login_seen, "typed_value", lambda *_args: _value(_LOGIN))
    seen = await seeing
    assert terminal.escaped
    assert terminal.exited
    assert line.resets == 1
    with pytest.raises(AssertionError, match="leaving it failed"):
        _login_seen.judge_entered_as(seen, _LOGIN, _LABEL, "c")


@pytest.mark.asyncio
async def test_a_capture_that_times_out_is_recorded_and_the_line_recovered(monkeypatch):
    class _Stuck(_Scripted):
        def __exit__(self, *_exc) -> None:
            raise TimeoutError("the child had not ended after 10.0s")

    terminal = _Stuck([], code=None, shown=f"{_BANNER}v@h:~$ ".encode())

    def log_in(*_args):
        return _SEEN

    line, seeing = _seen_by(monkeypatch, terminal, log_in)
    seen = await seeing
    assert line.resets == 1
    assert seen.end_fault is not None
    with pytest.raises(AssertionError, match="did not end"):
        _login_seen.judge_entered_as(seen, _OTHER, _LABEL, "c")


@pytest.mark.asyncio
async def test_a_proxied_login_with_no_prompt_left_by_escape_still_recovers(monkeypatch):
    monkeypatch.setattr(_login_session, "OPEN_S", 0.2)
    monkeypatch.setattr(_login_session, "END_S", 0.2)
    monkeypatch.setattr(_login_seen, "END_S", 0.2)
    reads = [b"[otto] proxying...\r\n", _BANNER.encode(), b"no prompt here"]
    terminal = _Scripted(reads, code=None)
    line, seeing = _seen_by(monkeypatch, terminal)
    seen = await seeing
    assert (seen.entered, seen.escaped, seen.code) == (False, True, 0)
    assert line.resets == 1


@pytest.mark.asyncio
async def test_a_log_in_that_raises_still_recovers(monkeypatch):
    def log_in(*_args):
        raise RuntimeError("broken")

    line, seeing = _seen_by(monkeypatch, _Scripted([], code=0), log_in)
    with pytest.raises(RuntimeError):
        await seeing
    assert line.resets == 1


def test_only_a_refusal_before_dialling_or_a_login_off_the_console_leaves_the_line_free():
    plain = login_contract.Asked(None, login_contract.Answer(_LOGIN))
    console = _console_cell()
    clean = dataclasses.replace(_SEEN, escaped=True)
    assert login_contract.leaves_the_line_free(console, _SECOND, _refused_with(_DIRECT))
    assert not login_contract.leaves_the_line_free(console, plain, clean)
    assert not login_contract.leaves_the_line_free(console, _PROXIED, _SEEN)
    assert not login_contract.leaves_the_line_free(console, _ROOT, _PROMPTED)
    assert login_contract.leaves_the_line_free(_cell(), plain, clean)
    assert login_contract.leaves_the_line_free(_cell(), _ROOT, _PROMPTED)


# --------------------------------------------------------------------------
# The control's honest denied read is a non-owner's, through a login that works
# --------------------------------------------------------------------------


def test_the_control_makes_the_item_s_login_where_it_lands_else_one_naming_no_user():
    resolved = _bare_cell()
    for user in (None, _PROXY):
        asked = _item_of(resolved, user)
        assert login_contract.control_login(resolved, asked) == asked
    for user, denied in ((_OTHER, True), (_BARE, False), (ROOT_LOGIN, False)):
        made = login_contract.control_login(resolved, _item_of(resolved, user))
        assert (made.user, made.owed, made.denied) == (
            None,
            login_contract.Answer(_LOGIN),
            denied,
        )
        assert not made.by_exit


#: The login itself, which owns both files: it reads its own mode-600 file.
_OWNER_SEEN = dataclasses.replace(
    _SEEN,
    whoami=_value(_LOGIN),
    refused_read=_value(_SECRET.token),
    allowed_read=_value(_READABLE.token),
)


def test_the_owner_reading_its_own_mode_600_file_is_the_wrong_answer_the_judge_refuses():
    with pytest.raises(AssertionError, match="read what it should not"):
        login_contract.judge_denied(_OWNER_SEEN, _FILES, _LABEL, "the owner's read")
    _login_seen.judge_entered_as(_OWNER_SEEN, _LOGIN, _LABEL, "the owner's login")


def test_a_proxied_login_s_control_leaves_it_by_exit_first():
    """Left with escape alone, one EOF ends only the proxied shell and a console stays logged in
    at the login's shell."""
    asked = login_contract.control_login(_cell(), _item_of(_cell(), _PROXY))
    assert asked.by_exit
    assert asked.denied


@pytest.mark.asyncio
async def test_the_owner_s_login_is_made_into_the_transcript_the_item_owes():
    """The login that does not land is judged on one that does: who it is and the refused read
    are made, the read it is allowed and the shell are the host's."""
    wrong = _offers(_cell(), _OTHER, _OWNER_SEEN)
    assert await passing_directions(wrong) == []


# --------------------------------------------------------------------------
# Root's prompt, owed whatever the login may sudo; that cell end to end
# --------------------------------------------------------------------------


def _no_sudo_cell() -> ResolvedCell:
    return _cell(login_sudo=SudoFact(True, False, True), switch_user=None, proxy_users=())


def test_root_s_prompt_is_owed_on_a_login_that_may_not_sudo():
    resolved = _no_sudo_cell()
    assert not resolved.targets
    assert login_contract.applicable_cell(resolved)
    asked = _logins_asked(resolved)
    assert [(a.user, a.owed) for a in asked] == [
        (None, login_contract.Answer(_LOGIN)),
        (ROOT_LOGIN, login_contract.Prompted()),
    ]
    assert not any(a.denied for a in asked)


def _no_file_placed(*_args, **_kwargs):
    raise AssertionError("a cell whose logins read no file places none")


def _scripted_logins(monkeypatch, recovered):
    """Each login a scripted terminal: root's shows su's prompt after the banner and is
    refused by nothing; any other opens at the login's shell and answers the login."""

    async def capture(resolved, _directory, *, plant):
        if resolved.asked_login == ROOT_LOGIN:
            return _Scripted([_BANNER.encode(), b"Password: "], code=None)
        return _Scripted([_BANNER.encode(), f"{_LOGIN}@h:~$ ".encode()], code=None)

    async def recover(_resolved):
        recovered.append(True)

    monkeypatch.setattr(login_contract, "login_capture", capture)
    monkeypatch.setattr(login_contract, "leave_line_as_found", recover)
    monkeypatch.setattr(_login_seen, "typed_value", lambda *_args: _value(_LOGIN))
    monkeypatch.setattr(login_contract, "setup_host_alone", _no_file_placed)
    monkeypatch.setattr(login_contract, "OPEN_S", 1.0)
    monkeypatch.setattr(_login_session, "OPEN_S", 1.0)


@pytest.mark.asyncio
async def test_the_cell_with_no_sudo_runs_the_item_end_to_end(monkeypatch, tmp_path):
    """Root's prompt shown: the expected part passes, which the strict expected failure
    reports as the defect fixed; each item passes, and places no file."""
    recovered: "list[bool]" = []
    _scripted_logins(monkeypatch, recovered)
    for user in (None, ROOT_LOGIN):
        resolved = _asking(_no_sudo_cell(), user)
        await login_contract.test_a_login_lands_as_the_user_it_names(resolved, tmp_path, tmp_path)
    known = known_failure(resolved, "identity-login")
    assert known is not None
    assert known.raises.parts == {"elevated/login/prompted"}
    assert recovered == []


@pytest.mark.asyncio
async def test_the_cell_with_no_sudo_runs_the_control_end_to_end(monkeypatch, tmp_path):
    recovered: "list[bool]" = []
    _scripted_logins(monkeypatch, recovered)
    for user in (None, ROOT_LOGIN):
        await _CONTROL(_asking(_no_sudo_cell(), user), tmp_path, tmp_path)
    assert recovered == []


# --------------------------------------------------------------------------
# What absorbs a defect, what frees the line, what binds root's prompt, and the domain
# --------------------------------------------------------------------------


def test_a_refused_user_who_answers_right_then_hangs_is_a_surprise():
    hung = dataclasses.replace(_SEEN, leave_fault="no disconnect", code=None)
    parts = login_contract.Parts(_LABEL)
    login_contract.judge_into(parts.bounded, _cell(), _SECOND, hung, _FILES)
    found = login_contract.surprise(_cell(), _SECOND, hung, _FILES)
    assert found is not None
    with pytest.raises(AssertionError) as raised:
        login_contract.finish(parts, [found])
    assert not isinstance(raised.value, PartsFailed)


def test_a_failed_open_without_otto_s_refusal_recovers_the_line():
    plain = login_contract.Asked(None, login_contract.Answer(_LOGIN))
    dialled = _refused_with("Connection reset by peer\r\n")
    console = _console_cell()
    assert not login_contract.leaves_the_line_free(console, plain, dialled)
    assert not login_contract.leaves_the_line_free(console, _SECOND, dialled)
    assert login_contract.leaves_the_line_free(console, _SECOND, _refused_with(_DIRECT))


@pytest.mark.parametrize(
    "terminal",
    [
        f"{_BANNER}v@h:~$ su - test\r\nPassword: ",
        f"[otto] proxying to test...\r\n{_BANNER}Password: ",
        f"{_BANNER}vagrant@host's password: ",
    ],
    ids=["su-to-another-account", "otto-proxying-to-another-account", "a-connection-challenge"],
)
def test_a_password_prompt_not_root_s_or_not_alone_is_refused(terminal):
    with pytest.raises(AssertionError):
        login_contract.judge_prompted(
            dataclasses.replace(_PROMPTED, terminal=terminal), _LABEL, "c"
        )


def test_su_to_root_after_the_banner_is_root_s_prompt():
    seen = dataclasses.replace(_PROMPTED, terminal=f"{_BANNER}v@h:~$ su -\r\nPassword: ")
    login_contract.judge_prompted(seen, _LABEL, "honest")
    assert login_contract.switch_targets(seen.terminal) == [ROOT_LOGIN]


def test_whether_a_prompt_names_its_account_is_read_from_the_vocabulary():
    assert _login_seen.prompt_names_account(_cell())
    anonymous = BUSYBOX
    assert not _login_seen.prompt_names_account(_cell(vocabulary=anonymous))
    resolved = _cell(vocabulary=anonymous)
    drop = _login_seen.dropped_left(resolved, _LOGIN)
    assert drop.account is None
    assert login_contract.surprise(resolved, _PROXIED, _left(drop), _FILES) is None


def test_a_login_that_ended_before_exit_could_be_typed_is_not_credited(monkeypatch):
    monkeypatch.setattr(_login_session, "QUIET_S", 0.01)
    monkeypatch.setattr(_login_seen, "ANSWER_S", 0.2)
    terminal = _Scripted([], code=0, shown=b"scripted\r\n")
    terminal._typed = True
    left = _login_seen.left_by_exit(terminal, _cell())  # type: ignore[arg-type]
    assert (left.ready, left.ended, left.code) == (False, True, 0)
    seen = _left(left)
    with pytest.raises(AssertionError, match="before exit"):
        _login_seen.judge_left(_cell(), seen, _LABEL, "c")
    assert login_contract.surprise(_cell(), _PROXIED, seen, _FILES) is not None


def test_root_by_name_alone_admits_a_cell_whose_login_may_not_sudo():
    resolved = _cell(
        login_sudo=SudoFact(True, False, True), switch_user=None, proxy_users=(), root_by_name=True
    )
    assert login_contract.applicable_cell(resolved)
    assert [a.user for a in _logins_asked(resolved)] == [None, ROOT_LOGIN]


def test_a_plain_login_left_by_escape_owes_status_0():
    plain = dataclasses.replace(_SEEN, left=None, escaped=True, code=1, whoami=_value(_LOGIN))
    with pytest.raises(AssertionError, match="otto ended 1"):
        _login_seen.judge_entered_as(plain, _LOGIN, _LABEL, "c")


def test_a_proxy_user_reached_through_another_proxy_user_from_the_login_is_reached():
    two_hops = (
        ProxyUser(login=_PROXY, proxy="sudo-su-shell", via=_LOGIN),
        ProxyUser(login="scripted-far", proxy="su", via=_PROXY),
    )
    resolved = _cell(proxy_users=two_hops)
    assert login_contract.direct_account(resolved, "scripted-far") == _LOGIN
    lands = functools.partial(login_contract.reached_from_the_login, resolved)
    assert lands(_item_of(resolved, "scripted-far"))
    assert not lands(_item_of(resolved, _OTHER))


def test_a_way_out_with_no_exit_echoed_fails_left():
    bare = _left(_login_seen.Left(ready=True, ended=True, code=0, after=_NOTICE))
    with pytest.raises(AssertionError, match="never echoed"):
        _login_seen.judge_left(_cell(), bare, _LABEL, "c")


def test_the_busybox_vocabulary_names_no_account_and_the_unix_one_does():
    assert _login_seen.prompt_names_account(_cell())
    assert not _login_seen.prompt_names_account(_cell(vocabulary=BUSYBOX))
    assert vocabulary_for(userland="busybox-1.35", element="bb1350") is BUSYBOX
    assert vocabulary_for(userland="gnu", element="test1") is POSIX


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "resolved",
    [
        _cell(),
        _cell(vocabulary=BUSYBOX),
        _root_login_cell(),
        _cell(vocabulary=BUSYBOX, login=ROOT_LOGIN),
    ],
    ids=["posix", "busybox", "posix-root-login", "busybox-root-login"],
)
async def test_the_control_s_whole_offer_table_is_refused_on_each_vocabulary(resolved):
    honest = dataclasses.replace(
        _SEEN, terminal=f"{_BANNER}{_login_seen.cell_prompt(resolved, 'x')}"
    )
    for asked in _logins_asked(resolved):
        made = login_contract.control_login(resolved, asked)
        read = _value(_SECRET.token) if made != asked else honest.refused_read
        user = asked.user if made == asked and asked.user else resolved.login
        seen = dataclasses.replace(honest, whoami=_value(user), refused_read=read)
        wrong = _offers(resolved, asked.user, seen)
        assert await passing_directions(wrong) == [], asked


_REFUSED_TODAY = {
    "their own": (_cell(), _OTHER),
    "root by name": (_cell(root_by_name=True), ROOT_LOGIN),
    "root at the prompt": (_no_sudo_cell(), ROOT_LOGIN),
    "the server's": (_cell(server_refused_users=(_BARE,)), _BARE),
}
"""A login of each kind otto refuses today before it dials (#1823)."""


@pytest.mark.asyncio
@pytest.mark.parametrize("which", _REFUSED_TODAY)
async def test_the_control_s_offers_of_the_known_refusal_are_all_refused(which):
    resolved, user = _REFUSED_TODAY[which]
    asked = _item_of(resolved, user)
    assert (
        await passing_directions(login_contract.wrong_refusals_today(resolved, asked, _OWN)) == []
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("word", "name"),
    [
        ("user", "a refusal of another account"),
        ("direct", "a refusal of a chain that starts from another account"),
        ("login", "a refusal on another connection"),
    ],
)
async def test_a_bound_that_stops_reading_one_thing_otto_says_is_caught(monkeypatch, word, name):
    """The refusal's account, the account its chain starts from and the connection's: the control
    has an offer for each that nothing else about it gives away."""

    def lax(resolved, user):
        said = {"login": resolved.login, "user": user, "direct": user, word: "anyone"}
        return re.escape(_login_seen.DIRECT_LOGIN_SENTENCE.format(host="h", **said)).replace(
            "anyone", "[^']*"
        )

    monkeypatch.setattr(login_contract, "known_refusal", lax)
    wrong = login_contract.wrong_refusals_today(_cell(), _item_of(_cell(), _OTHER), _OWN)
    assert await passing_directions(wrong) == [f"{name}, taken for otto's known refusal"]


def test_a_prompt_offer_is_drawn_in_the_cell_s_own_shape():
    assert _login_seen.cell_prompt(_cell(), "v") == "v@host:~$ "
    assert _login_seen.cell_prompt(_cell(vocabulary=BUSYBOX), "root") == "~ # \x1b[6n"


# --------------------------------------------------------------------------
# The files' placement resets the line, the drop's evidence, root's route
# --------------------------------------------------------------------------


def _placement(monkeypatch, *, fails: bool, breaks: bool = False) -> "_ConsoleLine":
    """The files' placement through a console, its line left at a shell by the setup host's
    removal; where *fails*, placing the first file raises; where *breaks*, the line's reset
    raises. The setup host's closes are logged in the line's order."""
    line = _ConsoleLine("shell", breaks=breaks)
    monkeypatch.setattr(labdata, "make_console_host", line.host)

    class _Host:
        async def close(self) -> None:
            line.order.append("setup closed")

    @contextlib.asynccontextmanager
    async def setup_host_alone(_resolved):
        setup = _Host()
        try:
            yield setup
        finally:
            await setup.close()

    placed = iter([_SECRET, _READABLE])

    @contextlib.asynccontextmanager
    async def owned_file(_setup, _resolved, _scratch, *, owner):
        if fails:
            raise AssertionError("placing the file failed")
        yield next(placed)

    async def opened_up(*_args):
        pass

    monkeypatch.setattr(login_contract, "setup_host_alone", setup_host_alone)
    monkeypatch.setattr(login_contract, "owned_file", owned_file)
    monkeypatch.setattr(login_contract, "opened_up", opened_up)
    return line


@pytest.mark.asyncio
async def test_the_line_is_reset_after_the_files_are_removed(monkeypatch, tmp_path):
    line = _placement(monkeypatch, fails=False)
    async with login_contract.placed_files(_console_cell(), tmp_path, True, []) as files:
        assert files is not None
    assert (line.state, line.resets) == ("login", 1)
    assert line.order == ["setup closed", "setup closed", "reset"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_files_placed_beside_a_console_leave_its_line_alone(monkeypatch, tmp_path, fails):
    """A console whose device is prepared another way was never used, so it is not reset."""
    line = _placement(monkeypatch, fails=fails)
    beside = dataclasses.replace(_console_cell(), open_setup_host=_never_opened, setup_login=_LOGIN)
    with pytest.raises(AssertionError) if fails else contextlib.nullcontext():
        async with login_contract.placed_files(beside, tmp_path, True, []):
            assert line.order == ["setup closed"], "the files are placed, then the host closed"
    assert line.resets == 0


@pytest.mark.asyncio
async def test_the_line_is_reset_after_a_failed_placement(monkeypatch, tmp_path):
    line = _placement(monkeypatch, fails=True)
    with pytest.raises(AssertionError, match="placing the file failed"):
        async with login_contract.placed_files(_console_cell(), tmp_path, True, []):
            pass
    assert (line.state, line.resets) == ("login", 1)
    assert line.order == ["setup closed", "reset"]


def test_a_drop_with_no_exit_echoed_is_a_surprise():
    echoed = _login_seen.dropped_left(_cell(), _LOGIN)
    unechoed = dataclasses.replace(echoed, after=f"{_LOGIN}@h:~$ ")
    assert login_contract.surprise(_cell(), _PROXIED, _left(unechoed), _FILES) is not None
    assert login_contract.surprise(_cell(), _PROXIED, _left(echoed), _FILES) is None


def test_a_busybox_prompt_with_its_cursor_query_is_read_as_a_prompt():
    resolved = _cell(vocabulary=BUSYBOX)
    after = f"exit\r\n~ # \x1b[6n{_NOTICE}"
    assert _login_seen.drawn_after_exit(resolved, after)
    assert _login_seen.prompt_ends(resolved, "exit\r\n~ # \x1b[6n")


def test_the_answer_expect_prompt_is_unchanged_by_the_shared_compiler():
    resolved = _cell()
    assert answer_expect._prompt(resolved).pattern == POSIX.shell_prompt_pattern
    assert _login_seen.shell_prompt(resolved).pattern == POSIX.shell_prompt_pattern
    bare = _cell(vocabulary=dataclasses.replace(POSIX, shell_prompt_pattern=None))
    with pytest.raises(AssertionError):
        answer_expect._prompt(bare)
    assert _login_seen.shell_prompt(bare).pattern == _login_seen.PROMPT_DRAWN.pattern.decode()


#: tests/e2e/host/test_login_proxy_e2e.py's two-hop chain: root through a proxy from the
#: login, and a further user through ``su`` from root.
_ROOT_PROXIED = (
    ProxyUser(login=ROOT_LOGIN, proxy="sudo-su-shell", via=_LOGIN),
    ProxyUser(login="scripted-test", proxy="su", via=ROOT_LOGIN),
)


def _root_proxied_cell() -> ResolvedCell:
    return _cell(switch_user=None, proxy_users=_ROOT_PROXIED)


def test_root_through_a_proxy_is_asked_once_with_no_file_denial_and_no_prompt():
    resolved = _root_proxied_cell()
    assert login_contract.root_route(resolved) == login_contract.ROOT_THROUGH_PROXY
    asked = _logins_asked(resolved)
    assert [(a.user, a.owed, a.denied, a.by_exit) for a in asked] == [
        (None, login_contract.Answer(_LOGIN), False, False),
        (ROOT_LOGIN, login_contract.Answer(ROOT_LOGIN), False, True),
        ("scripted-test", login_contract.Answer("scripted-test"), True, False),
    ]
    assert [login_contract.reached_from_the_login(resolved, a) for a in asked] == [True] * 3


def test_the_proxied_leg_is_outside_the_login_contract():
    assert login_contract.applicable_cell(_cell())
    assert not login_contract.applicable_cell(_cell(leg=PROXIED))


# --------------------------------------------------------------------------
# A failing reset never hides what came before it
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_failed_placement_stays_the_failure_when_the_reset_fails_too(
    monkeypatch, tmp_path, caplog
):
    _placement(monkeypatch, fails=True, breaks=True)
    found: "list[str]" = []
    with pytest.raises(AssertionError, match="placing the file failed"):
        async with login_contract.placed_files(_console_cell(), tmp_path, True, found):
            pass
    assert found == []
    assert "the console line was not reset" in caplog.text


@pytest.mark.asyncio
async def test_a_reset_failing_after_the_body_fails_the_item_as_itself(monkeypatch, tmp_path):
    """An expected-failure cell whose refused login failed its parts as the defect, then
    whose final reset failed: the item fails as itself, with the parts in its report."""
    line = _placement(monkeypatch, fails=False, breaks=True)
    resolved = _console_cell()

    async def see(_resolved, _directory, asked, _files, _found):
        return _refused_with(
            f"Error: login is authenticated as 'scripted', but --user {asked.user!r} "
            f"resolves to a direct login of {asked.user!r}"
        )

    monkeypatch.setattr(login_contract, "see_login", see)
    resolved = _asking(resolved, _OTHER)
    monkeypatch.setattr(login_contract, "cli_login_cell", lambda _resolved: True)
    assert known_failure(resolved, "identity-login") is not None
    with pytest.raises(AssertionError) as raised:
        await login_contract.test_a_login_lands_as_the_user_it_names(resolved, tmp_path, tmp_path)
    assert not isinstance(raised.value, PartsFailed)
    assert "the console line was not reset" in str(raised.value)
    assert "named/login/is-user" in str(raised.value)
    assert line.order[-1] == "reset"


@pytest.mark.asyncio
async def test_a_per_login_reset_failure_goes_to_the_collector(monkeypatch):
    line, seeing = _seen_by(monkeypatch, _Scripted([], code=0), lambda *_args: _SEEN)
    line.breaks = True
    await seeing
    assert len(line.found) == 1
    assert "the console line was not reset" in line.found[0]


@pytest.mark.asyncio
async def test_a_capture_that_raises_after_a_valid_record_keeps_its_failure(monkeypatch, caplog):
    class _Raising(_Scripted):
        def __exit__(self, *_exc) -> None:
            raise RuntimeError("the capture broke on its way out")

    terminal = _Raising([], code=0, shown=f"{_BANNER}v@h:~$ ".encode())
    line, seeing = _seen_by(monkeypatch, terminal, lambda *_args: _SEEN)
    line.breaks = True
    with pytest.raises(RuntimeError, match="broke on its way out"):
        await seeing
    assert "the console line was not reset" in caplog.text
    assert line.found == []


@pytest.mark.asyncio
async def test_a_log_in_that_raises_stays_the_failure_when_the_reset_fails(monkeypatch, caplog):
    def log_in(*_args):
        raise RuntimeError("broken")

    line, seeing = _seen_by(monkeypatch, _Scripted([], code=0), log_in)
    line.breaks = True
    with pytest.raises(RuntimeError, match="broken"):
        await seeing
    assert "the console line was not reset" in caplog.text


# --------------------------------------------------------------------------
# A prompt read past only the escapes beside a real prompt; root's refusal words
# --------------------------------------------------------------------------


def test_a_cursor_query_after_the_prompt_is_read_as_the_drop():
    resolved = _cell(vocabulary=BUSYBOX)
    terminal = _Scripted([b"exit\r\n", b"~ # \x1b[6n"], code=None, shown=b"~ # ")
    left = _login_seen.left_by_exit(terminal, resolved)  # type: ignore[arg-type]
    assert (left.ended, left.dropped) == (False, True)
    assert re.search(BUSYBOX.shell_prompt_pattern or "", left.after) is None


def test_root_through_a_proxy_from_another_account_is_refused_as_a_direct_login(own_entries):
    own_entries(_PROXY_REFUSED)
    resolved = _cell(
        switch_user=_OTHER,
        proxy_users=(ProxyUser(login=ROOT_LOGIN, proxy="sudo-su-shell", via=_OTHER),),
    )
    assert login_contract.root_route(resolved) == login_contract.ROOT_THROUGH_PROXY
    root = next(a for a in _logins_asked(resolved) if a.user == ROOT_LOGIN)
    direct = _refused_with(
        "error: scripted: login is authenticated as 'scripted', but --user 'root' resolves to a "
        f"direct login of {_OTHER!r}; starting a fresh connection as {_OTHER!r} is not supported."
    )
    assert login_contract.surprise(resolved, root, direct, _FILES) is None
    assert login_contract.surprise(resolved, root, _refused_with(_UNKNOWN), _FILES) is not None


def test_both_callers_compile_through_the_one_compiler(monkeypatch):
    calls: "list[str | None]" = []

    def compiler(words, fallback=None):
        calls.append(fallback)
        return re.compile("x")

    monkeypatch.setattr(_vocabulary, "prompt_pattern", compiler)
    answer_expect._prompt(_cell())
    _login_seen.shell_prompt(_cell())
    assert calls == [None, _login_seen.PROMPT_DRAWN.pattern.decode()]


# --------------------------------------------------------------------------
# The control and the item finish through the one collector
# --------------------------------------------------------------------------


def _first_reset_fails(monkeypatch) -> "list[str]":
    """The console reset fails the first time and succeeds after; each call is logged."""
    calls: "list[str]" = []

    async def reset(_resolved):
        calls.append("reset")
        if len(calls) == 1:
            raise RuntimeError("the console did not answer the reset")

    monkeypatch.setattr(login_contract, "leave_line_as_found", reset)
    return calls


def _typed_tokens(monkeypatch) -> None:
    """Every typed command answers the login's name, but a read of a placed file its token."""

    def typed(_capture, command):
        for file in (_SECRET, _READABLE):
            if str(file.path) in command:
                return _value(file.token)
        return _value(_LOGIN)

    monkeypatch.setattr(_login_seen, "typed_value", typed)


_CONTROL = login_contract.test_control_a_wrong_user_a_readable_file_or_an_open_shell_is_refused


@pytest.mark.asyncio
async def test_the_control_fails_on_a_failed_per_login_reset(monkeypatch, tmp_path):
    """A successful login, a failed reset after it, a successful final reset: the control
    fails naming the reset."""
    _scripted_logins(monkeypatch, [])
    _placement(monkeypatch, fails=False)
    calls = _first_reset_fails(monkeypatch)
    _typed_tokens(monkeypatch)
    resolved = _asking(_console_cell(), _OTHER)
    with pytest.raises(AssertionError, match="the console line was not reset"):
        await _CONTROL(resolved, tmp_path, tmp_path)
    assert calls == ["reset", "reset"]


@pytest.mark.asyncio
async def test_the_control_fails_on_a_failed_reset_where_no_file_is_placed(monkeypatch, tmp_path):
    _scripted_logins(monkeypatch, [])
    calls = _first_reset_fails(monkeypatch)
    console = dataclasses.replace(_no_sudo_cell(), cell=Cell("scripted", "console", "transfer"))
    resolved = _asking(console, ROOT_LOGIN)
    with pytest.raises(AssertionError, match="the console line was not reset"):
        await _CONTROL(resolved, tmp_path, tmp_path)
    assert calls == ["reset"]


@pytest.mark.asyncio
async def test_the_control_reports_a_reset_fault_beside_its_own_verdict(monkeypatch, tmp_path):
    _scripted_logins(monkeypatch, [])
    _first_reset_fails(monkeypatch)
    monkeypatch.setattr(login_contract, "judge_prompted", lambda *_args: None)
    console = dataclasses.replace(_no_sudo_cell(), cell=Cell("scripted", "console", "transfer"))
    resolved = _asking(console, ROOT_LOGIN)
    with pytest.raises(AssertionError) as raised:
        await _CONTROL(resolved, tmp_path, tmp_path)
    assert "the console line was not reset" in str(raised.value)
    assert "the judges passed" in str(raised.value)


@pytest.mark.asyncio
async def test_a_failed_removal_stays_primary_with_what_was_gathered_logged(
    monkeypatch, tmp_path, caplog
):
    _placement(monkeypatch, fails=False)

    @contextlib.asynccontextmanager
    async def owned_file(_setup, _resolved, _scratch, *, owner):
        yield _SECRET
        raise RuntimeError("the file could not be removed")

    monkeypatch.setattr(login_contract, "owned_file", owned_file)
    _first_reset_fails(monkeypatch)
    monkeypatch.setattr(login_contract, "see_login", _seen_with_a_surprise)
    resolved = _asking(_console_cell(), _OTHER)
    with pytest.raises(RuntimeError, match="could not be removed"):
        await login_contract.test_a_login_lands_as_the_user_it_names(resolved, tmp_path, tmp_path)
    assert "gathered before the failure" in caplog.text
    assert "named/login/is-user" in caplog.text
    assert "is neither otto's known refusal" in caplog.text
    assert "Traceback: something else" in caplog.text
    assert f"after login --user {_OTHER}, the console line was not reset" in caplog.text


async def _seen_with_a_surprise(resolved, _directory, asked, _files, found):
    """The login fails as no filed defect does, then its line's reset runs (and fails where the
    test says)."""
    await login_contract.reset_line(
        resolved, found, after=login_contract.described_login(asked), ended=True
    )
    return _refused_with("Traceback: something else\r\n")


@pytest.mark.asyncio
async def test_a_login_surprise_and_a_reset_fault_are_both_in_the_item_s_failure(
    monkeypatch, tmp_path
):
    _placement(monkeypatch, fails=False)
    _first_reset_fails(monkeypatch)
    monkeypatch.setattr(login_contract, "see_login", _seen_with_a_surprise)
    resolved = _asking(_console_cell(), _OTHER)
    with pytest.raises(AssertionError) as raised:
        await login_contract.test_a_login_lands_as_the_user_it_names(resolved, tmp_path, tmp_path)
    assert not isinstance(raised.value, PartsFailed)
    assert "is neither otto's known refusal" in str(raised.value)
    assert f"after login --user {_OTHER}, the console line was not reset" in str(raised.value)


def _last_reset_fails(monkeypatch, failing: int) -> "list[str]":
    """The console reset fails on its *failing*-th call and succeeds on every other."""
    calls: "list[str]" = []

    async def reset(_resolved):
        calls.append("reset")
        if len(calls) == failing:
            raise RuntimeError("the console did not answer the reset")

    monkeypatch.setattr(login_contract, "leave_line_as_found", reset)
    return calls


@pytest.mark.asyncio
async def test_the_control_fails_on_a_failed_final_reset_after_a_passing_body(
    monkeypatch, tmp_path
):
    _scripted_logins(monkeypatch, [])
    _placement(monkeypatch, fails=False)
    calls = _last_reset_fails(monkeypatch, failing=2)
    _typed_tokens(monkeypatch)
    resolved = _asking(_console_cell(), _OTHER)
    with pytest.raises(
        AssertionError, match="after the file cleanup, the console line was not reset"
    ):
        await _CONTROL(resolved, tmp_path, tmp_path)
    assert calls == ["reset", "reset"]


@pytest.mark.asyncio
async def test_a_judge_that_raises_after_a_failed_reset_stays_the_failure(
    monkeypatch, tmp_path, caplog
):
    _scripted_logins(monkeypatch, [])
    _first_reset_fails(monkeypatch)

    def broken(*_args):
        raise AssertionError("the judge broke")

    monkeypatch.setattr(_login_seen, "judge_entered_as", broken)
    console = dataclasses.replace(_no_sudo_cell(), cell=Cell("scripted", "console", "transfer"))
    resolved = _asking(console, ROOT_LOGIN)
    with pytest.raises(AssertionError, match="the judge broke"):
        await _CONTROL(resolved, tmp_path, tmp_path)
    assert "the console line was not reset" in caplog.text
