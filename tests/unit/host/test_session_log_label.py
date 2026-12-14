"""A user-named session's log lines carry its name beside the host's (#1591).

``@router1/aux   | ls`` and ``@router1/aux > | out``: one label function
(:func:`otto.logger.relay.host_log_label`) decides the text after ``@``, the
host's two log methods take the session's name, and
``otto.host.session._session_sinks`` binds it once per open. The default
session, the exec pool's sessions and an application shell's own session log
under the host alone.

Every check reads the records a host logged, as a sink renders them.
"""

import logging
import re
from types import SimpleNamespace
from typing import Any, cast

import pytest
from rich.text import Text

from otto.examples.app_shell import PyRepl
from otto.host import session as session_mod
from otto.host import session_setup as session_setup_mod
from otto.host.app_shell import AppShell
from otto.host.host import BaseHost, output_log_prefix
from otto.host.local_host import LocalHost
from otto.host.login_proxy import Cred
from otto.host.session import _APP_SHELL_PREFIX, _EXEC_POOL_PREFIX, _session_sinks, identity_fold
from otto.logger.mode import LogMode
from otto.logger.relay import host_command_prefix, host_log_label, host_output_prefix
from tests._fixtures.dialect_shell import DialectShell, opened_stream_session
from tests._fixtures.loopback_servers import telnet_device, telnet_host
from tests.unit.host._sessions import RecordingHostSession, _Factory, session_manager
from tests.unit.host.test_docker_host import _make_container

_POOL_NAME = f"{_EXEC_POOL_PREFIX}bob_1__"
"""A name the exec pool chose."""

_APP_NAME = f"{_APP_SHELL_PREFIX}mysql_abc123__"
"""A name an application shell chose for its own session."""

_NAMES = [("aux", "aux"), ("", ""), (_POOL_NAME, ""), (_APP_NAME, "")]
"""Each name a session may be opened under, and the session name its lines carry."""


def _records(caplog: pytest.LogCaptureFixture, host: BaseHost) -> list[str]:
    """The plain text of every record *host* logged, as a sink renders it."""
    return [
        Text.from_markup(r.getMessage()).plain
        for r in caplog.records
        if getattr(r, "host", None) is host
    ]


def _at(host: BaseHost, session: str = "") -> str:
    return f"@{host_log_label(host.name, session)}"


def _drive(pair: Any, caplog: pytest.LogCaptureFixture, host: BaseHost) -> list[str]:
    """Log one command and one output line through *pair*; return what *host* logged."""
    caplog.clear()
    log_command, log_output = pair
    log_command("c", LogMode.NORMAL)
    log_output("o", LogMode.NORMAL)
    return _records(caplog, host)


def _pair_lines(host: BaseHost, session: str) -> list[str]:
    return [f"{_at(host, session)}   | c", f"{_at(host, session)} > | o"]


def _host_manager(host: BaseHost, factory: _Factory, **kwargs: Any) -> Any:
    """A manager over *factory* that logs through *host*'s own two methods."""
    kwargs.setdefault("connections", cast("Any", SimpleNamespace(term="telnet")))
    return session_manager(
        session_factory=factory,
        log_command=host._log_command,
        log_output=host._log_output,
        **kwargs,
    )


@pytest.fixture
def logged(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.INFO, logger="otto")
    return caplog


# ---------------------------------------------------------------------------
# The label and the prefixes
# ---------------------------------------------------------------------------


def test_the_label_is_the_host_alone_or_host_slash_session() -> None:
    assert host_log_label("router1") == "router1"
    assert host_log_label("router1", "aux") == "router1/aux"
    assert host_log_label("carrier:web", "aux") == "carrier:web/aux"


def test_both_prefixes_read_the_label() -> None:
    assert host_command_prefix(host_log_label("h", "aux")) == "@h/aux   | "
    assert host_output_prefix(host_log_label("h", "aux")) == "@h/aux > | "


def test_the_output_prefix_of_a_host_is_built_once_not_for_every_line() -> None:
    """Every line a host prints starts with it; a name with brackets is escaped once too."""
    for name, session in (("h", ""), ("h", "aux"), ("h[x]", "")):
        assert output_log_prefix(name, session=session) is output_log_prefix(name, session=session)
    assert output_log_prefix("h[x]") == "[yellow]@h\\[x] > | "
    assert output_log_prefix("h", session="aux") != output_log_prefix("h")


def test_output_log_prefix_without_a_session_is_unchanged_and_with_one_carries_it() -> None:
    assert output_log_prefix("h") == "[yellow]@h > | "
    assert Text.from_markup(output_log_prefix("h", session="aux")).plain == "@h/aux > | "
    assert Text.from_markup(output_log_prefix("carrier:web", session="aux")).plain == (
        "@carrier:web/aux > | "
    )


def test_markup_in_a_session_name_is_shown_as_written() -> None:
    plain = Text.from_markup(output_log_prefix("h", session="[red]x")).plain
    assert plain == "@h/[red]x > | "


def test_the_host_methods_label_only_a_named_session(logged: pytest.LogCaptureFixture) -> None:
    host = LocalHost()
    host._log_command("ls")
    host._log_output("out")
    host._log_command("ls", session="aux")
    host._log_output("a\nb", session="aux")
    host._log_command("ls", session="[bold]x")
    h = host.name
    assert _records(logged, host) == [
        f"@{h}   | ls",
        f"@{h} > | out",
        f"@{h}/aux   | ls",
        f"@{h}/aux > | a",
        f"@{h}/aux > | b",
        f"@{h}/[bold]x   | ls",
    ]
    # The no-session text is today's markup, byte for byte.
    assert logged.records[0].getMessage() == f"[bold]@{h}   | ls"
    assert logged.records[1].getMessage() == f"[yellow]@{h} > | out"


# ---------------------------------------------------------------------------
# The binding function, the live handle and the declined handle
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "label"), _NAMES)
def test_the_binding_function_labels_only_a_user_named_session(
    name: str, label: str, logged: pytest.LogCaptureFixture
) -> None:
    host = LocalHost()
    pair = _session_sinks(host._log_command, host._log_output, name)
    assert _drive(pair, logged, host) == _pair_lines(host, label)


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "label"), _NAMES)
async def test_a_live_handle_logs_under_the_binding_functions_label(
    name: str, label: str, logged: pytest.LogCaptureFixture
) -> None:
    host = LocalHost()
    factory = _Factory()
    mgr = _host_manager(host, factory)
    try:
        handle = await mgr.open_session(name=name)
        logged.clear()
        assert (await handle.run("echo c")).status.is_ok
        factory.created[0]._on_output("o")
        records = _records(logged, host)
        assert f"{_at(host, label)}   | echo c" in records, records
        assert f"{_at(host, label)} > | o" in records, records
        if not label:
            assert not [r for r in records if r.startswith(f"@{host.name}/")], records
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "label"), _NAMES)
async def test_a_declined_handle_logs_under_the_binding_functions_label(
    name: str, label: str, logged: pytest.LogCaptureFixture
) -> None:
    host = LocalHost()
    declined = host._dry_run_session(name)
    logged.clear()
    await declined.send("c")
    assert _records(logged, host) == [f"{_at(host, label)}   | [DRY RUN] send('c')"]


def test_the_dry_run_banner_is_the_hosts_line(logged: pytest.LogCaptureFixture) -> None:
    host = LocalHost()
    host._dry_run_session("aux")
    assert _records(logged, host) == [
        f"@{host.name}   | [DRY RUN] open_session('aux') — no session opened"
    ]


def test_sinks_without_the_session_keyword_are_returned_as_given() -> None:
    def command(text: str, mode: LogMode) -> None: ...

    def output(text: str, mode: LogMode) -> None: ...

    assert _session_sinks(command, output, "aux") == (command, output)
    host = LocalHost()
    # One sink without the keyword is enough to keep the pair as given.
    assert _session_sinks(host._log_command, output, "aux") == (host._log_command, output)


@pytest.mark.asyncio
async def test_two_argument_sinks_log_a_named_session_under_the_host_only_and_raise_nothing() -> (
    None
):
    lines: list[tuple[str, str]] = []
    factory = _Factory()
    mgr = session_manager(
        connections=cast("Any", SimpleNamespace(term="telnet")),
        session_factory=factory,
        log_command=lambda text, _mode: lines.append(("cmd", text)),
        log_output=lambda text, _mode: lines.append(("out", text)),
    )
    try:
        handle = await mgr.open_session(name="aux")
        result = await handle.run("echo hi")
        factory.created[0]._on_output("o")
        # Nothing raised, and each line reached the plain sinks as it was:
        # they take no session, so there is nothing to label.
        assert result.status.is_ok, result
        assert ("cmd", "echo hi") in lines
        assert ("out", "o") in lines
    finally:
        await mgr.close_all()


# ---------------------------------------------------------------------------
# The open's steps, at manager level
# ---------------------------------------------------------------------------


class _Steps:
    """Logs one line through each step of an open, as that step's sinks route it.

    The proxy hop, the switch and the setup hook are reached only through
    these stand-ins, which drive the pair each was handed.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, caplog: Any, host: BaseHost) -> None:
        self.records: dict[str, list[str]] = {}

        async def run_proxy(io: Any, hop: Any, **_kw: Any) -> None:
            self.records["proxy"] = _drive((io._log_command, io._log_output), caplog, host)

        async def switch_and_stamp(*, io: Any, stamp: Any, user: str, **_kw: Any) -> None:
            self.records["switch"] = _drive((io._log_command, io._log_output), caplog, host)
            stamp(user)

        async def apply_session_setup(
            session: Any, handle: Any, ctx: Any, setup: Any, target: Any
        ) -> None:
            self.records["setup"] = _drive((handle._log_command, handle._log_output), caplog, host)

        async def prove_identity(*_a: Any, **_kw: Any) -> bool:
            return False  # a pooled session reached by the switch: marked unguarded

        monkeypatch.setattr(session_mod, "prove_identity", prove_identity)
        monkeypatch.setattr(session_mod, "run_proxy", run_proxy)
        monkeypatch.setattr(session_mod, "switch_and_stamp", switch_and_stamp)
        monkeypatch.setattr(session_setup_mod, "apply_session_setup", apply_session_setup)


def _stepped_manager(host: BaseHost, factory: _Factory) -> Any:
    hop = Cred(login="mysql", proxy="su", via="admin")
    conn = SimpleNamespace(
        term="telnet", proxy_hops=[hop], login_target="mysql", credentials=("admin", None)
    )
    mgr = _host_manager(host, factory, connections=cast("Any", conn))
    mgr._session_setup = SimpleNamespace(params={})
    return mgr


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "label"), [("aux", "aux"), (_POOL_NAME, "")])
async def test_each_step_of_a_named_open_logs_under_its_label(
    monkeypatch: pytest.MonkeyPatch, logged: pytest.LogCaptureFixture, name: str, label: str
) -> None:
    host = LocalHost()
    steps = _Steps(monkeypatch, logged, host)
    factory = _Factory()
    mgr = _stepped_manager(host, factory)
    try:
        await mgr.open_session(name=name, as_user="bob")
        expected = _pair_lines(host, label)
        assert steps.records == {"proxy": expected, "switch": expected, "setup": expected}
        # The output sink wired when the session was built.
        logged.clear()
        factory.created[0]._on_output("o")
        assert _records(logged, host) == [f"{_at(host, label)} > | o"]
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_the_default_sessions_steps_log_under_the_host(
    monkeypatch: pytest.MonkeyPatch, logged: pytest.LogCaptureFixture
) -> None:
    host = LocalHost()
    steps = _Steps(monkeypatch, logged, host)
    factory = _Factory()
    mgr = _stepped_manager(host, factory)
    try:
        await mgr._ensure_session()
        expected = _pair_lines(host, "")
        assert steps.records == {"proxy": expected, "setup": expected}
        logged.clear()
        factory.created[0]._on_output("o")
        assert _records(logged, host) == [f"@{host.name} > | o"]
    finally:
        await mgr.close_all()


# ---------------------------------------------------------------------------
# A container host's named session
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_container_hosts_named_session_shows_parent_service_and_name(
    logged: pytest.LogCaptureFixture,
) -> None:
    container = _make_container()
    assert ":" in container.name  # `<parent>:<service>`
    factory = _Factory()
    mgr = _host_manager(container, factory)
    try:
        handle = await mgr.open_session(name="aux")
        logged.clear()
        assert (await handle.run("echo c")).status.is_ok
        factory.created[0]._on_output("o")
        records = _records(logged, container)
        assert f"@{container.name}/aux   | echo c" in records, records
        assert f"@{container.name}/aux > | o" in records, records
    finally:
        await mgr.close_all()


# ---------------------------------------------------------------------------
# An application shell on a borrowed handle
# ---------------------------------------------------------------------------


class _Demo(AppShell):
    launch = "mysql"
    prompt = re.compile(r"mysql> \Z")
    quit_cmd = "quit"


@pytest.mark.asyncio
async def test_an_app_shell_on_a_borrowed_user_named_handle_is_labelled(
    logged: pytest.LogCaptureFixture,
) -> None:
    """The handle's pair carries the name, so the shell's launch and quit lines do too."""
    host = LocalHost()
    shell = DialectShell(
        app_launch="mysql\n", app_prompt="mysql> ", app_quit="quit\n", app_dies_on_interrupt=True
    )
    inner = await opened_stream_session(shell)
    log_command, log_output = _session_sinks(host._log_command, host._log_output, "aux")
    handle = RecordingHostSession(
        "aux",
        inner,
        log_command,
        log_output,
        lambda _name: None,
        shell=shell,
        fold_log=identity_fold,
    )
    logged.clear()
    async with _Demo(handle):
        pass
    records = _records(logged, host)
    assert f"{_at(host, 'aux')}   | mysql" in records, records
    assert f"{_at(host, 'aux')}   | quit" in records, records
    assert all(r.startswith(f"{_at(host, 'aux')} ") for r in records), records


# ---------------------------------------------------------------------------
# Through a host's own sinks: local, telnet and ssh
# ---------------------------------------------------------------------------


async def _named_and_the_hosts_own(
    host: Any, caplog: pytest.LogCaptureFixture, *, app: bool
) -> None:
    """A named session is labelled; the host's run, its exec and an app shell's own are not."""
    caplog.clear()
    async with await host.open_session("aux") as aux:
        assert (await aux.run("echo from-aux")).status.is_ok
    named = _records(caplog, host)
    caplog.clear()
    assert (await host.run("echo from-host")).status.is_ok
    assert (await host.exec("echo from-pool")).status.is_ok
    if app:
        async with PyRepl(host) as py:
            assert (await py.cmd("print('from-app')")).output == "from-app"
    own = _records(caplog, host)

    at = _at(host, "aux")
    assert f"{at}   | echo from-aux" in named, named
    assert f"{at} > | from-aux" in named, named
    h = f"@{host.name}"
    for word in ("host", "pool") + (("app",) if app else ()):
        assert any(r.startswith(f"{h} > | ") and f"from-{word}" in r for r in own), own
    assert any(r.startswith(f"{h}   | ") and "from-host" in r for r in own), own
    assert all(r.startswith((f"{h}   | ", f"{h} > | ")) for r in own), own
    assert not [r for r in own if r.startswith(f"{h}/")], own


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_on_a_local_host(logged: pytest.LogCaptureFixture) -> None:
    host = LocalHost()
    try:
        await _named_and_the_hosts_own(host, logged, app=True)
    finally:
        await host.close()


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_on_a_telnet_host(logged: pytest.LogCaptureFixture) -> None:
    # The loopback telnet device runs `echo` and nothing else, so no application
    # shell can be launched on it.
    async with telnet_device(["accept"]) as (port, _device):
        host = telnet_host(port)
        try:
            await _named_and_the_hosts_own(host, logged, app=False)
        finally:
            await host.close()


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_on_an_ssh_host(piped: Any, logged: pytest.LogCaptureFixture) -> None:
    host, _conn = piped
    await _named_and_the_hosts_own(host, logged, app=True)
