"""End-to-end tests for the :class:`otto.AppShell` REPL abstraction.

Two application REPLs are driven for real, end to end:

- ``python3 -u -i`` on the local machine (:class:`~otto.host.local_host.LocalHost`,
  no bed) — proves the AppShell lifecycle end to end with zero network
  transport. ``test_python_repl_roundtrip`` drives the host form
  of the constructor (launch, prompt-framed :meth:`~otto.AppShell.cmd`, typed
  :class:`~otto.Parsed` result, clean quit) and confirms the host stays usable
  afterwards; ``test_run_blocked_while_attached`` is the recovery proof — it
  shows the attached session's sentinel-framed ``run`` is locked out while a
  shell is attached AND that the SAME session's POSIX shell is usable again
  after the shell detaches;
- ``mysql`` on the live mysql-provisioned Unix bed, reached only through a
  root-mediated ``sudo su -s /bin/bash mysql`` login proxy (the same proxy the
  login-proxy e2e uses) — the full story: proxy in, launch the client, CREATE a
  table, INSERT rows, and SELECT them back parsed into a nested
  ``Select``/``Row``/``QueryStats`` object graph authored against the *real*
  bordered ``mysql`` table output.

Containment (mirrors ``test_login_proxy_e2e.py``)
-------------------------------------------------
``CredSpec`` validates a cred's ``proxy`` against the ``LOGIN_PROXIES`` registry
at ingest, so a proxy-referencing cred must never be written to shared lab data
(that would break every unit context that loads it without the proxy
registered). This module is therefore self-contained: it registers the
``sudo-su-shell`` proxy at module scope (``overwrite=True`` so re-import under
xdist and co-import with the login-proxy e2e are both idempotent) and builds its
mysql host from an INLINE dict, reading only the leased VM's IP read-only from
``tech1/lab.jsonnet`` — never its creds. Zero shared-file mutation.

mysql connection note
---------------------
The ``mysql`` client resolves its *default* DB user from the terminal login name
(``getlogin()`` / utmp = the SSH login, ``vagrant``), NOT from the ``su``'d euid
(``mysql``), so a bare ``mysql`` connects as ``vagrant@localhost`` and is
denied. The launch therefore passes ``-u mysql`` explicitly; combined with the
``mysql`` OS user's socket peer-credential, ``auth_socket`` authenticates
``mysql@localhost`` with no password. ``--pager=cat`` makes the interactive
client dump results directly instead of paging through ``less``.
"""

import asyncio
import contextlib
import logging
import re
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
import pytest_asyncio

from otto import AppShell, Parsed, register_login_proxy
from otto.host.app_shell import (
    AppShellActiveError,
    AppShellExitedError,
    AppShellLaunchError,
    AppShellTimeoutError,
)
from otto.host.element import Element
from otto.host.factory import create_host_from_dict
from otto.host.local_host import LocalHost
from tests._fixtures._host_pool import UNIX_POOL as _UNIX_POOL
from tests._fixtures._host_pool import lease_unix_host
from tests._fixtures.labdata import host_data

# ---------------------------------------------------------------------------
# python3 REPL — runs hostless on LocalHost (no bed)
# ---------------------------------------------------------------------------


class PyRepl(AppShell):
    """The stock CPython interactive interpreter as an :class:`otto.AppShell`."""

    launch = "python3 -u -i"
    prompt = re.compile(r">>> \Z")
    quit_cmd = "exit()"


class Version(Parsed):
    """``major.minor`` extracted from a ``sys.version_info`` print."""

    pattern = re.compile(r"(?P<major>\d+)\.(?P<minor>\d+)")
    major: int
    minor: int


@pytest_asyncio.fixture
async def local_host() -> AsyncIterator[LocalHost]:
    """A :class:`~otto.host.local_host.LocalHost`, closed on teardown."""
    host = LocalHost()
    try:
        yield host
    finally:
        await host.close()


@pytest.mark.hostless
@pytest.mark.asyncio
async def test_python_repl_roundtrip(local_host: LocalHost) -> None:
    """Drive python3 end to end through ``PyRepl(host)`` and parse a typed result.

    Exercises the primary user-facing entry point: ``async with
    PyRepl(local_host)`` launches ``python3 -u -i`` on the local
    machine, runs one line printing the interpreter's ``major.minor`` version,
    and parses it into a typed :class:`Version`.

    ``host.app_shell`` opens — and on exit closes — its OWN dedicated session for
    the REPL, so this test cannot observe that session's post-quit shell recovery
    (the session is gone by the time the block exits); that same-session recovery
    proof lives in :func:`test_run_blocked_while_attached`. What the closing
    ``host.run`` assertion adds here is that the *host* stays usable after a full
    app-shell lifecycle — ``host.run`` uses the host's SEPARATE default session,
    so its success shows the app-shell round trip did not globally corrupt the
    host, not that the REPL's own session recovered.
    """
    async with PyRepl(local_host) as py:
        result = await py.cmd(
            "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')",
            parse=Version,
        )
        assert result, f"parse failed: {result.msg} (output={result.output!r})"
        assert result.parsed.major == 3

    # host.run uses the host's default session — a DIFFERENT shell process from
    # the dedicated session app_shell opened (and closed) for the REPL. Its
    # success proves the app-shell lifecycle left the host uncorrupted, NOT that
    # the REPL's own session recovered (see test_run_blocked_while_attached).
    assert (await local_host.run("echo back")).only.output == "back"


class _Acknowledging(logging.Handler):
    """Creates *flag* when the record relaying the line *line* is logged."""

    def __init__(self, line: str, flag: Path) -> None:
        super().__init__(level=logging.DEBUG)
        self._line = line
        self._flag = flag

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(record, "relayed", None) == self._line:
            self._flag.touch()


@pytest.mark.hostless
@pytest.mark.asyncio
async def test_a_slow_cmd_is_logged_while_it_runs(local_host: LocalHost, tmp_path: Path) -> None:
    """The first line of a ``cmd`` is logged before the application prints its second.

    The application prints ``tick 0``, then waits for a file that the host
    log's handler creates when ``tick 0`` is logged, then prints ``tick 1`` if
    the file came (``never logged`` if not, after a wait that only a log that
    holds the line back until the call returns can run out). The order is the
    test's own event, so no machine load changes the outcome.
    """
    flag = tmp_path / "tick-0-logged"
    ack = _Acknowledging("tick 0", flag)
    line = (
        f"import os, time; P = {str(flag)!r}; print('tick 0', flush=True); "
        "_ = [time.sleep(0.05) for _ in range(400) if not os.path.exists(P)]; "
        "print('tick 1' if os.path.exists(P) else 'never logged', flush=True)"
    )
    host_logger = logging.getLogger("otto.host.host")
    saved_level = host_logger.level
    host_logger.addHandler(ack)
    host_logger.setLevel(logging.DEBUG)
    try:
        async with PyRepl(local_host) as py:
            result = await py.cmd(line)
    finally:
        host_logger.removeHandler(ack)
        host_logger.setLevel(saved_level)
    assert result.output == "tick 0\ntick 1"


class PlainPy(AppShell):
    """``python3`` as a user types it: no flag that forces it interactive."""

    launch = "python3"
    prompt = re.compile(r">>> \Z")
    quit_cmd = "exit()"


@pytest.mark.hostless
@pytest.mark.asyncio
async def test_a_plain_python_prompts_on_a_local_session(local_host: LocalHost) -> None:
    """An application that prompts only on a terminal starts and answers on the local host."""
    async with PlainPy(local_host, timeout=10.0) as py:
        result = await py.cmd("print(6 * 7)")
        assert result.output == "42"
    assert (await local_host.run("echo back")).only.output == "back"


@pytest.mark.hostless
@pytest.mark.asyncio
async def test_a_session_without_a_terminal_says_to_open_one_with_a_terminal(
    local_host: LocalHost,
) -> None:
    """A plain ``python3`` on a pipe prints no prompt: the timeout names ``terminal=True``."""
    session = await local_host.open_session("appshell_no_terminal", terminal=False)
    try:
        with pytest.raises(AppShellTimeoutError, match=r"terminal=True"):
            async with PlainPy(session, timeout=2.0):
                pytest.fail("the body must not run without a prompt")
    finally:
        await session.close()


@pytest.mark.hostless
@pytest.mark.asyncio
async def test_run_blocked_while_attached(local_host: LocalHost) -> None:
    """Lock-out while attached AND the POSIX-shell recovery proof after detach.

    Two guarantees, both asserted on ONE explicitly-opened session. Unlike
    an AppShell constructed on the host — which hides its dedicated session —
    ``open_session`` + an AppShell constructed on that session keeps a handle on the
    exact session the REPL runs in, so the after-detach check lands on the SAME
    shell process the app was driven in:

    1. While ``PyRepl`` is attached, that session's sentinel-framed ``run``
       raises :class:`AppShellActiveError` — the command frame must never be
       typed into the app.
    2. After the block exits (``AppShell._exit`` sends ``quit_cmd``, then reads
       the application's END record), the SAME session's ``run``
       succeeds again — proving the underlying POSIX shell was restored.

    This is the suite's recovery proof, and a genuine one rather than an
    incidental pass: a :class:`~otto.host.session.HostSession` holds a fixed
    underlying ``ShellSession`` and never transparently re-establishes it
    (auto-rebuild-on-dead lives only in ``SessionManager._ensure_session``, on
    the host's default/named-build path, not on an already-obtained session). So
    a broken recovery cannot hide behind a fresh session: ``_recover_session``
    swallows its own failure (sets ``_alive=False`` and returns silently, and
    ``_exit`` ignores that), so if it had left the shell wedged inside python3,
    the ``echo ok`` command frame would be typed into the dead REPL, the bash end
    sentinel would never return, and this ``run`` would TIME OUT and fail the
    assertion — not pass.
    """
    session = await local_host.open_session("appshell_lock_probe")
    try:
        async with PyRepl(session):
            # (1) run is locked out while the app shell holds the session.
            with pytest.raises(AppShellActiveError):
                await session.run("echo nope")
        # (2) Recovery proof: the SAME session's run works after detach. A broken
        # _recover_session would leave the shell wedged, timing this run out.
        assert (await session.run("echo ok")).only.output == "ok"
    finally:
        await session.close()


class NoSuchApp(AppShell):
    """An AppShell whose launch command does not exist."""

    launch = "otto-no-such-app --version"
    prompt = re.compile(r"nosuch> \Z")


@pytest.mark.hostless
@pytest.mark.asyncio
async def test_a_launch_that_fails_raises_at_once_and_leaves_the_session_usable(local_host):
    session = await local_host.open_session("appshell_failed_launch")
    try:
        with pytest.raises(AppShellLaunchError) as caught:
            async with NoSuchApp(session):
                pytest.fail("the body must not run when the launch fails")
        error = caught.value
        assert (error.launch, error.retcode) == (NoSuchApp.launch, 127)
        assert "not found" in error.output
        # A stale end record would show on the second run.
        assert (await session.run("echo one")).only.output == "one"
        assert (await session.run("echo two")).only.output == "two"
    finally:
        await session.close()


@pytest.mark.hostless
@pytest.mark.asyncio
async def test_a_caller_owned_attach_leaves_no_stray_output_for_later_runs(local_host):
    session = await local_host.open_session("appshell_caller_owned")
    try:
        async with PyRepl(session) as py:
            assert (await py.cmd("print(6 * 7)")).output == "42"
        assert (await session.run("echo one")).only.output == "one"
        assert (await session.run("echo two")).only.output == "two"
    finally:
        await session.close()


@pytest.mark.hostless
@pytest.mark.asyncio
async def test_a_cmd_that_ends_the_app_raises_at_once_and_leaves_the_session_usable(local_host):
    session = await local_host.open_session("appshell_exited_app")
    try:
        async with PyRepl(session) as py:
            with pytest.raises(AppShellExitedError) as caught:
                await py.cmd("import os; os._exit(3)")
            assert (caught.value.command, caught.value.retcode) == ("import os; os._exit(3)", 3)
        # A stale end record would show on the second run.
        assert (await session.run("echo one")).only.output == "one"
        assert (await session.run("echo two")).only.output == "two"
    finally:
        await session.close()


@pytest.mark.hostless
@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", [False, True], ids=["pipe", "terminal"])
async def test_an_app_killed_from_another_session_is_left_without_typing(
    local_host: LocalHost, tmp_path: Path, terminal: bool
) -> None:
    """An application that already ended is left with nothing typed, and its status is kept.

    The quit line here is a shell command that leaves a file behind: had the
    leave typed it, the shell (the application being gone) would have run it.
    """
    typed = tmp_path / "quit-reached-the-shell"

    class Marking(PyRepl):
        quit_cmd = f"touch {typed}"

    name = f"appshell_killed_{'terminal' if terminal else 'pipe'}"
    session = await local_host.open_session(name, terminal=terminal)
    try:
        async with Marking(session) as py:
            pid = (await py.cmd("import os; os.getpid()")).output
            await local_host.run(f"kill -9 {pid}")
            # Wait until the shell's END record for the launch has arrived,
            # without consuming it: the match is the empty text before it.
            end_prefix = session._session.markers.end_prefix
            await session.expect(re.compile(rf"(?={re.escape(end_prefix)}\d+__)"), timeout=10.0)
        assert py.exit_status == 137
        assert (await session.run("echo ok")).only.output == "ok"
        assert not typed.exists()
    finally:
        await session.close()


class NeverPrompts(AppShell):
    """An AppShell whose launch runs, never prints its prompt, and dies on SIGINT."""

    launch = "sleep 600"
    prompt = re.compile(r"never> \Z")


@pytest.mark.hostless
@pytest.mark.asyncio
async def test_a_launch_timeout_recovers_the_shell_and_leaves_exact_runs(local_host):
    session = await local_host.open_session("appshell_launch_timeout")
    try:
        # The prompt never comes: this bound is expected to expire.
        with pytest.raises(AppShellTimeoutError):
            async with NeverPrompts(session, timeout=1.0):
                pytest.fail("the body must not run when the launch never prompts")
        # The stop interrupted ``sleep`` and recovered the shell: a stale end
        # record would show on the second run.
        assert (await session.run("echo one")).only.output == "one"
        assert (await session.run("echo two")).only.output == "two"
    finally:
        await session.close()


# ---------------------------------------------------------------------------
# mysql full story — runs on the live mysql-provisioned Unix bed
# ---------------------------------------------------------------------------


async def _sudo_su_shell(io, ctx):
    # Root-mediated: non-root `su -s` is silently ignored for restricted-shell
    # targets (util-linux). vagrant is passwordless sudo on the test VMs. The
    # post-transition resync lives in the shared engine, not here.
    await io.send(f"sudo su -s /bin/bash {ctx.target.login}\n")


async def _sudo_su_shell_undo(io, ctx):
    await io.send("exit\n")


register_login_proxy("sudo-su-shell", _sudo_su_shell, undo=_sudo_su_shell_undo, overwrite=True)


_MYSQL_CREDS: list[dict[str, str]] = [
    {"login": "vagrant", "password": "vagrant"},
    {"login": "mysql", "password": "Password1", "proxy": "sudo-su-shell", "via": "vagrant"},
]


def _mysql_host_dict(ip: str, element: str, **overrides: object) -> dict[str, object]:
    """Build an inline host dict carrying the mysql proxied cred (default user vagrant)."""
    data: dict[str, object] = {
        "ip": ip,
        "creds": [dict(c) for c in _MYSQL_CREDS],
    }
    data.update(overrides)
    return data


class MySql(AppShell):
    """The interactive ``mysql`` client on the ``otto_test`` DB, as an app shell.

    ``user='mysql'`` makes the shell's entry switch the
    session to the ``mysql`` OS user (via the ``sudo-su-shell`` proxy) before
    launching the client. See the module docstring for why ``-u mysql`` is
    required on the launch line.
    """

    launch = "mysql -u mysql --pager=cat otto_test"
    prompt = re.compile(r"mysql> \Z")
    quit_cmd = "quit"
    user = "mysql"


class Row(Parsed):
    """One data row of a bordered ``mysql`` result: ``|  1 | Alice | Smith |``.

    The ``id`` group is anchored to digits, so this pattern never matches the
    header row (``| id | first_name | last_name |``) or the ``+---+`` borders.
    """

    pattern = re.compile(
        r"\|\s*(?P<id>\d+)\s*\|\s*(?P<first_name>[^|]*?)\s*\|\s*(?P<last_name>[^|]*?)\s*\|"
    )
    id: int
    first_name: str
    last_name: str


class QueryStats(Parsed):
    """The ``N rows in set (X.XX sec)`` footer of an interactive SELECT."""

    pattern = re.compile(r"(?P<count>\d+)\s+rows?\s+in\s+set")
    count: int


class Select(Parsed):
    r"""A whole interactive ``mysql`` SELECT result — data rows plus the footer.

    Real ``mysql --pager=cat`` output is a border, a HEADER row, another border,
    the DATA rows, a closing border, then ``N rows in set (X.XX sec)``. A naive
    "first contiguous pipe run" grabs the header alone; this pattern instead
    matches the contiguous pipe-block that is *immediately followed by a closing
    border and the stats line* — i.e. the DATA block — so ``rows`` never
    includes the header or the borders. ``rows`` is parsed as ``list[Row]`` and
    ``stats`` recursively as :class:`QueryStats`.
    """

    pattern = re.compile(
        r"(?P<rows>(?:^\|[^\n]*\|[ \t]*\r?\n)+)"  # contiguous data-row block
        r"\+[-+]+\+[ \t]*\r?\n"  # closing border (not captured)
        r"(?P<stats>\d+\s+rows?\s+in\s+set[^\r\n]*)",  # footer stats line
        re.MULTILINE,
    )
    rows: list[Row]
    stats: QueryStats


@pytest.fixture
def leased_host() -> Iterator[tuple[str, str]]:
    """Lease one Unix host from the pool; yield ``(element, ip)`` (IP read-only)."""
    with lease_unix_host(_UNIX_POOL) as element:
        yield element, host_data(element)["ip"]


async def _assert_sshd_reachable(element: str, ip: str) -> None:
    """Fail LOUD (host-named) if sshd isn't reachable on :22 — never skip."""
    try:
        _reader, writer = await asyncio.wait_for(asyncio.open_connection(ip, 22), timeout=10)
    except (OSError, asyncio.TimeoutError) as exc:
        raise RuntimeError(
            f"{element} ({ip}) unreachable on :22 — bed down? "
            f"(AppShell mysql e2e must fail loud on host-down, never skip): {exc!r}"
        ) from exc
    writer.close()
    with contextlib.suppress(OSError):
        await writer.wait_closed()


@pytest.mark.integration
@pytest.mark.xdist_group("app_shell_e2e")
@pytest.mark.asyncio
async def test_mysql_appshell_full_story(leased_host: tuple[str, str]) -> None:
    """CREATE + INSERT + parsed SELECT through a proxied ``mysql`` app shell.

    Proxies to the ``mysql`` OS user, launches the interactive client on
    ``otto_test``, then via :meth:`~otto.AppShell.cmd`: drops any leftover table
    (idempotency), creates it, inserts three known rows, and SELECTs them back
    parsed into a nested :class:`Select`. Asserts the concrete row contents and
    the ``N rows in set`` count against the real bordered output, then drops the
    table again so a re-run is clean. A SQL error surfaces as ``ERROR ...`` in
    the (un-parsed) command output — asserted absent — since an un-parsed
    ``cmd`` only fails on a prompt timeout, not on mysql's own error text.
    """
    element, ip = leased_host
    await _assert_sshd_reachable(element, ip)

    host = create_host_from_dict(
        _mysql_host_dict(ip, element), element=Element(name=element)
    )  # default user: vagrant
    try:
        async with MySql(host) as sql:
            # Literal table name inline (no interpolation) — the table is a fixed
            # test fixture, and an f-string here would trip ruff's SQL-injection
            # lint (S608) for no real benefit.
            drop = await sql.cmd("DROP TABLE IF EXISTS otto_appshell_people;")
            assert "ERROR" not in drop.output, drop.output

            create = await sql.cmd(
                "CREATE TABLE otto_appshell_people "
                "(id INT PRIMARY KEY, first_name VARCHAR(32), last_name VARCHAR(32));"
            )
            assert "ERROR" not in create.output, create.output
            assert "Query OK" in create.output, create.output

            insert = await sql.cmd(
                "INSERT INTO otto_appshell_people VALUES "
                "(1,'Alice','Smith'),(2,'Bob','Jones'),(3,'Carol','Nguyen');"
            )
            assert "ERROR" not in insert.output, insert.output
            assert "3 rows affected" in insert.output, insert.output

            selected = await sql.cmd(
                "SELECT id, first_name, last_name FROM otto_appshell_people ORDER BY id;",
                parse=Select,
            )
            assert selected, f"SELECT parse failed: {selected.msg} (output={selected.output!r})"
            result: Select = selected.parsed
            assert result.stats.count == 3
            assert [(r.id, r.first_name, r.last_name) for r in result.rows] == [
                (1, "Alice", "Smith"),
                (2, "Bob", "Jones"),
                (3, "Carol", "Nguyen"),
            ]

            # Leave the bed clean so a second run starts from a known state.
            cleanup = await sql.cmd("DROP TABLE IF EXISTS otto_appshell_people;")
            assert "ERROR" not in cleanup.output, cleanup.output
    finally:
        await host.close()
