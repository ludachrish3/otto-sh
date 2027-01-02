"""Dial tier: banners decide; direct and hop-side arms share one outcome type."""

import asyncio
import contextlib
import os
import shutil
import socket
import struct
import subprocess
from functools import partial
from pathlib import Path

import pytest

from otto.host.shell_quote import bash_script
from otto.host.survey.dial import (
    HOP_DIAL_BASH,
    HOP_DIAL_NC,
    DialOutcome,
    classify_banner,
    dial_direct,
    dial_via_hop,
    hop_dial_script,
)
from otto.host.userland import bounded_command
from otto.result import CommandResult
from otto.utils import Status, wait_for_async
from tests._fixtures.interactive_shell import SHELLS
from tests._fixtures.loopback_servers import closed_port


@pytest.mark.parametrize(
    ("data", "service"),
    [
        (b"SSH-2.0-OpenSSH_9.6\r\n", "ssh"),
        (b"220 (vsFTPd 3.0.5)\r\n", "ftp"),
        (b"\xff\xfd\x18\xff\xfd ", "telnet"),
        (b"HTTP/1.1 400\r\n", None),
        (b"", None),
    ],
)
def test_classify_banner(data, service):
    assert classify_banner(data) == service


def _unread(address: "tuple[str, int]") -> int:
    """How many bytes the socket at *address* of this machine has received and not read yet."""
    local = f":{address[1]:04X}"
    rows = [row.split() for row in Path("/proc/net/tcp").read_text().splitlines()[1:]]
    return sum(int(row[4].split(":")[1], 16) for row in rows if row[1].endswith(local))


async def _serve(banner: bytes | None, *, hold: bool = False, more: "tuple[bytes, ...]" = ()):
    """A loopback server. With a banner: writes it, then hangs around briefly before closing.

    With ``banner=None``: holds the connection open FOREVER (blocks on an
    ``asyncio.Event`` that is never set) — a genuinely silent port, not one
    that merely closes fast. ``_close`` cancels the handler task at
    teardown; nothing here ever times out on its own.

    ``hold=True`` with a banner is the shape a REAL service has: it sends its
    greeting and then waits for the client, forever. That combination is what
    the hop script has to survive — a reader that only ever sees the bytes
    arrive, never EOF. Each piece of *more* follows once the client has read
    what came before it.
    """
    handlers: set[asyncio.Task] = set()

    async def handler(reader, writer):
        task = asyncio.current_task()
        assert task is not None
        handlers.add(task)
        try:
            if banner is not None:
                writer.write(banner)
                await writer.drain()
                client = writer.get_extra_info("peername")
                for piece in more:
                    await wait_for_async(
                        lambda: _unread(client) == 0, 10, interval=0.01, on_timeout="never read"
                    )
                    writer.write(piece)
                    await writer.drain()
                if hold:
                    await asyncio.Event().wait()
                else:
                    await asyncio.sleep(0.2)
            else:
                await asyncio.Event().wait()
        finally:
            writer.close()
            handlers.discard(task)

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    server._test_handlers = handlers
    return server, server.sockets[0].getsockname()[1]


async def _close(server) -> None:
    """Close the server AND drain its still-sleeping handler task.

    A handler that is still mid ``asyncio.sleep(0.2)`` when the test's own
    connect+read already finished is a pending task pytest-asyncio's
    per-test loop would otherwise tear down uncancelled — leaking its
    socket to a bare ``__del__`` that turns into a hard error under this
    project's ``filterwarnings = ["error"]``. Same shape as
    ``tests/unit/host/test_console_release_on_failed_init.py``'s fake server.
    """
    server.close()
    for task in list(server._test_handlers):
        task.cancel()
    if server._test_handlers:
        await asyncio.gather(*server._test_handlers, return_exceptions=True)
    await server.wait_closed()


@pytest.mark.asyncio
async def test_direct_dial_reads_and_classifies_the_banner():
    server, port = await _serve(b"SSH-2.0-test\r\n")
    try:
        out = await dial_direct("127.0.0.1", port, timeout=2.0)
    finally:
        await _close(server)
    assert out.state == "open"
    assert out.service == "ssh"
    assert out.banner.startswith("SSH-2.0-test")


@pytest.mark.asyncio
async def test_direct_dial_open_without_banner_is_open_and_unclassified():
    """Mutation: fold a silent open port into `timeout` and telnetd-without-IAC servers vanish.

    The server holds the connection open forever (see ``_serve``), so the
    read genuinely times out here — it does not hit EOF, which would leave
    the ``except (TimeoutError, ...)`` arm this test exists to guard
    unexercised (deleting that arm would still leave every test green).
    """
    server, port = await _serve(None)
    try:
        out = await dial_direct("127.0.0.1", port, timeout=0.1)
    finally:
        await _close(server)
    assert out == DialOutcome(
        state="open", service=None, banner="", detail="open, no banner within 0.1s"
    )


@pytest.mark.asyncio
async def test_direct_dial_eof_before_a_banner_says_the_peer_closed_it():
    """A clean EOF is not a timeout, and the detail must not claim one.

    accept-then-close is a real shape — tcpwrappers, a single-client console
    refusing the second client. Reporting ``no banner within 2s`` about a
    connection the peer dropped in a millisecond states an observation that
    was never made (mutation: drop the ``eof`` arm and this reads the timeout
    wording while the 2 s never elapsed).
    """

    async def handler(_reader, writer):
        writer.close()

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        out = await dial_direct("127.0.0.1", port, timeout=2.0)
    finally:
        server.close()
        await server.wait_closed()
    assert out == DialOutcome(
        state="open", service=None, banner="", detail="open, closed by peer before any banner"
    )


@pytest.mark.asyncio
async def test_direct_dial_refused_is_closed():
    with closed_port() as port:
        out = await dial_direct("127.0.0.1", port, timeout=2.0)
    assert out.state == "closed"


@pytest.mark.asyncio
async def test_direct_dial_timeout_is_timeout_not_closed(monkeypatch):
    """Mutation: catch TimeoutError as closed and a filtered port reads as dead."""

    async def never(*_a, **_k):
        await asyncio.sleep(10)

    monkeypatch.setattr(asyncio, "open_connection", never)
    out = await dial_direct("192.0.2.1", 23, timeout=0.05)
    assert out.state == "timeout"


@pytest.mark.asyncio
async def test_direct_dial_reset_mid_read_is_open_not_an_escaping_exception():
    """Mutation: catching only TimeoutError around the read lets a mid-read reset escape.

    accept-then-RST would otherwise raise out of ``dial_direct`` instead of
    returning a ``DialOutcome`` — and skip ``writer.wait_closed()`` on the
    way out, leaking the transport under ``filterwarnings=error``.
    """

    async def handler(reader, writer):
        sock = writer.get_extra_info("socket")
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        writer.close()

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        out = await dial_direct("127.0.0.1", port, timeout=2.0)
    finally:
        server.close()
        await server.wait_closed()
    assert out.state == "open"
    assert "reset" in out.detail


class _Userland:
    def __init__(self, dialect="bash", nc=True, timeout_style="coreutils"):
        self.command_frame = dialect
        self.timeout_style = timeout_style
        self._nc = nc

    def has_applet(self, *, applet):
        assert applet == "nc"
        return "present" if self._nc else "absent"


def test_hop_script_prefers_bash_dev_tcp_then_nc_z_then_none():
    """Mutation: pick nc before bash and every hop loses its banner."""

    def script(userland):
        return hop_dial_script("192.0.2.1", 23, timeout=2.0, userland=userland)

    bash = bounded_command(
        bash_script(HOP_DIAL_BASH, "192.0.2.1", "23"), 2, timeout_style="coreutils"
    )
    assert bash in script(_Userland())
    nc = HOP_DIAL_NC.format(t=2, ip="192.0.2.1", port=23)
    ash = _Userland(dialect="ash", nc=True, timeout_style="dash-t")
    assert script(ash) == f"timeout -t 2 {nc} 2>&1 && echo OTTO_RC=0 || echo OTTO_RC=$?"
    assert script(_Userland(dialect="ash", nc=False)) is None
    # Nobody measured the hop's `timeout`: the watcher needs none.
    assert script(None) == script(_Userland(timeout_style="absent"))
    # A project's own frame over a bash shell is declared under its own name.
    assert script(_Userland(dialect="mybash")) == script(_Userland())


def test_a_limit_below_a_second_is_a_whole_one_on_both_arms():
    """An old BusyBox ``timeout -t`` refuses ``0.5``, which is what the embedded sweep asks."""
    bash = hop_dial_script("192.0.2.1", 23, timeout=0.5, userland=_Userland(timeout_style="dash-t"))
    nc = hop_dial_script(
        "192.0.2.1", 23, timeout=0.5, userland=_Userland("ash", timeout_style="dash-t")
    )
    assert bash is not None
    assert "timeout -t 1 bash -c " in bash
    assert nc is not None
    assert nc.startswith("timeout -t 1 nc -z -w 1 192.0.2.1 23 ")


@pytest.mark.parametrize("dialect", ["bash", "ash"])
@pytest.mark.parametrize("name", [name for name, _ in SHELLS])
def test_the_status_comes_back_from_a_login_shell_with_settings_of_its_own(name, dialect, tmp_path):
    """Under ``set -e`` the line must not end at the dial; and it may assign no variable."""
    for program in ("bash", "nc"):
        stub = tmp_path / program
        stub.write_text("#!/bin/sh\nexit 3\n")
        stub.chmod(0o755)
    argv = dict(SHELLS)[name]
    shell = shutil.which(argv[0])
    assert shell is not None
    script = hop_dial_script("192.0.2.1", 23, timeout=2.0, userland=_Userland(dialect))
    done = subprocess.run(
        [shell, *argv[1:], "-c", f"set -eu\nreadonly rc=7\n{script}"],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    # BusyBox may run its own `nc` for the stub, which then refuses `-z`: any failure serves.
    assert done.stdout.splitlines()[-1].strip() in ("OTTO_RC=3", "OTTO_RC=1"), done


class _HopRun:
    def __init__(self, text, retcode=0):
        self.text, self.retcode, self.cmds = text, retcode, []

    async def __call__(self, cmd):
        self.cmds.append(cmd)
        return CommandResult(
            status=Status.Success, output=self.text, command=cmd, retcode=self.retcode
        )


@pytest.mark.asyncio
async def test_hop_dial_decodes_the_hex_banner():
    hex_banner = " 53 53 48 2d 32 2e 30 2d 78 0d 0a\n"
    run = _HopRun("OTTO_STATE=open\n" + hex_banner + "OTTO_RC=0\n")
    out = await dial_via_hop(run, "test4", "192.0.2.1", 22, timeout=2.0, userland=_Userland())
    assert out.state == "open"
    assert out.service == "ssh"
    assert out.banner == "SSH-2.0-x\r\n"
    assert run.cmds == [hop_dial_script("192.0.2.1", 22, timeout=2.0, userland=_Userland())]


@pytest.mark.asyncio
async def test_a_read_that_fails_is_told_from_a_silent_port():
    run = _HopRun("OTTO_STATE=open\nOTTO_RC=1\n")
    out = await dial_via_hop(run, "test4", "192.0.2.1", 23, timeout=2.0, userland=_Userland())
    detail = "open, but hop test4 could not read a banner (exit status 1)"
    assert out == DialOutcome(state="open", detail=detail)


@pytest.mark.asyncio
async def test_a_blank_line_from_a_service_is_not_reported_as_silence_or_a_close():
    run = _HopRun("OTTO_STATE=open\n 0d 0a\nOTTO_RC=0\n")
    out = await dial_via_hop(run, "test4", "192.0.2.1", 23, timeout=2.0, userland=_Userland())
    assert out == DialOutcome(state="open", banner="\r\n", detail="")


@pytest.mark.asyncio
async def test_hop_dial_the_cap_s_status_is_timeout_and_refused_is_closed():
    """Mutation: treat every non-zero rc as closed and a Zephyr 3.7 dead port lies."""
    for rc in (124, 143, 271):  # `timeout`'s own, a TERM's, a TERM's as ksh93 reports it
        capped = _HopRun(f"OTTO_RC={rc}\n")
        out = await dial_via_hop(
            capped, "test4", "192.0.2.1", 2323, timeout=0.5, userland=_Userland()
        )
        assert out.state == "timeout", rc
    refused = _HopRun("bash: connect: Connection refused\nOTTO_RC=1\n")
    out = await dial_via_hop(refused, "test4", "192.0.2.29", 22, timeout=0.5, userland=_Userland())
    assert out.state == "closed"


@pytest.mark.asyncio
async def test_hop_rc_marker_survives_a_cr_terminated_line():
    """Mutation: a `$`-anchored regex under MULTILINE misses a CRLF marker line.

    A CR-terminated hop reply would otherwise silently degrade to
    not-checkable instead of reading its real rc.
    """
    out = await dial_via_hop(
        _HopRun("OTTO_RC=124\r\n"), "test4", "192.0.2.1", 23, timeout=0.5, userland=_Userland()
    )
    assert out.state == "timeout"
    ash = _Userland(dialect="ash", nc=True)
    run = _HopRun("OTTO_RC=0\r\n")
    out = await dial_via_hop(run, "carrot", "198.51.100.1", 23, timeout=2.0, userland=ash)
    assert out.state == "open"


@pytest.mark.asyncio
async def test_hop_echoed_command_does_not_false_positive_as_open():
    """Mutation: a whole-text substring match on OTTO_STATE=open matches the echoed command too.

    The script itself contains the literal ``echo OTTO_STATE=open``; a
    vantage that echoes its command back would turn a refused dial into a
    false open — the worst error this tier can make.
    """
    echoed_cmd = hop_dial_script("192.0.2.1", 23, timeout=2.0, userland=_Userland())
    text = f"{echoed_cmd}\nbash: connect: Connection refused\nOTTO_RC=1\n"
    run = _HopRun(text)
    out = await dial_via_hop(run, "test4", "192.0.2.1", 23, timeout=2.0, userland=_Userland())
    assert out.state == "closed"


@pytest.mark.asyncio
async def test_hop_hex_decode_ignores_stray_hex_words_in_unrelated_stderr():
    """Mutation: scavenging any 2-char hex word out of the merged stream fabricates banner bytes.

    A stray stderr token that happens to look like a hex pair must not
    contribute to the decoded banner.
    """
    text = "OTTO_STATE=open\nbash: ab cd: command not found\nOTTO_RC=0\n"
    run = _HopRun(text)
    out = await dial_via_hop(run, "test4", "192.0.2.1", 22, timeout=2.0, userland=_Userland())
    assert out.state == "open"
    assert out.banner == ""
    assert out.service is None


@pytest.mark.asyncio
async def test_hop_without_a_dial_tool_is_not_checkable_naming_the_hop():
    run = _HopRun("")
    no_nc = _Userland(dialect="ash", nc=False)
    out = await dial_via_hop(run, "carrot", "198.51.100.1", 23, timeout=2.0, userland=no_nc)
    assert out == DialOutcome(state="not-checkable", detail="hop carrot offers no dial tool")
    assert run.cmds == []


@pytest.mark.asyncio
async def test_hop_nc_z_open_has_no_banner_but_is_open():
    has_nc = _Userland(dialect="ash", nc=True)
    run = _HopRun("OTTO_RC=0\n")
    out = await dial_via_hop(run, "carrot", "198.51.100.1", 23, timeout=2.0, userland=has_nc)
    assert out.state == "open"
    assert out.service is None


@pytest.mark.asyncio
async def test_hop_wire_failure_is_not_checkable_with_the_reason():
    async def boom(_cmd):
        raise ConnectionError("hop session died")

    out = await dial_via_hop(boom, "test4", "192.0.2.1", 23, timeout=2.0, userland=_Userland())
    assert out.state == "not-checkable"
    assert "hop session died" in out.detail


_HELD_BANNER = b"SSH-2.0-OpenSSH_9.6p1 Ubuntu-3ubuntu13.14\r\n\x00\xff"
"""What a service sends and then waits, and not all of it text."""

_TIMEOUTS = ["gnu", "busybox", "absent"]


def _hop_path(timeout: str, bin_dir: Path) -> str:
    """A ``PATH`` in *bin_dir* with the dial's tools and *timeout*'s kind of ``timeout``."""
    found = {tool: tool for tool in ("bash", "sh", "dd", "od", "sleep")}
    if timeout != "absent":
        found["timeout"] = "timeout" if timeout == "gnu" else "busybox"
    for tool, program in found.items():
        real = shutil.which(program)
        if real is None:
            pytest.skip(f"{program} is not installed")
        (bin_dir / tool).symlink_to(real)
    return str(bin_dir)


async def _hop_run(cmd: str, *, shell: str = "bash", path: "str | None" = None):
    """Run the hop script HERE, with *shell*, exactly as a hop session would run it.

    How the cap, ``dd`` and ``od`` compose shows in no scripted ``run``
    double. Nothing is contacted but this process's own loopback server.
    """
    program = shutil.which(shell)
    assert program is not None
    proc = await asyncio.create_subprocess_exec(
        program,
        "-c",
        cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=None if path is None else {"PATH": path},
    )
    out, _ = await proc.communicate()
    return CommandResult(
        status=Status.Success,
        output=out.decode("utf-8", "replace"),
        command=cmd,
        retcode=proc.returncode or 0,
    )


def _userland_for(timeout: str) -> _Userland:
    return _Userland(timeout_style="absent" if timeout == "absent" else "coreutils")


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", _TIMEOUTS)
async def test_the_real_hop_script_reads_a_banner_from_a_service_that_holds_the_port(
    timeout, tmp_path
):
    """ssh, ftp and telnet greet and then WAIT: the dial ends with the greeting, not its limit."""
    run = partial(_hop_run, path=_hop_path(timeout, tmp_path))
    server, port = await _serve(_HELD_BANNER, hold=True)
    try:
        dial = dial_via_hop(
            run, "local", "127.0.0.1", port, timeout=60.0, userland=_userland_for(timeout)
        )
        out = await asyncio.wait_for(dial, 20)
    finally:
        await _close(server)
    assert (out.state, out.service) == ("open", "ssh"), out
    assert out.banner == _HELD_BANNER.decode("utf-8", "replace")


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", _TIMEOUTS)
@pytest.mark.parametrize(
    ("service", "pieces", "limit"),
    [
        pytest.param("ssh", [b"SS", b"H-2.0-x\r\n"], 20.0, id="ssh"),
        pytest.param("ftp", [b"2", b"2", b"0 ready\r\n"], 20.0, id="ftp"),
        pytest.param("telnet", [b"\xff", b"\xfd\x18\xff\xfd\x80"], 20.0, id="telnet"),
        pytest.param(None, [b"\r\n", b"\r\n login: "], 20.0, id="newlines"),
        pytest.param(None, [b"\x00\xff\x01\x02\x03"], 20.0, id="a-nul-is-no-telnet"),
        pytest.param(None, [b"2\x0020\x00\x00"], 20.0, id="a-nul-is-no-ftp"),
        pytest.param("telnet", [b"\xff\xfd\x18"], 1.0, id="three-bytes-and-no-more"),
    ],
)
async def test_a_greeting_in_pieces_is_read_whole(service, pieces, limit, timeout, tmp_path):
    server, port = await _serve(pieces[0], hold=True, more=tuple(pieces[1:]))
    try:
        out = await dial_via_hop(
            partial(_hop_run, path=_hop_path(timeout, tmp_path)),
            "local",
            "127.0.0.1",
            port,
            timeout=limit,
            userland=_userland_for(timeout),
        )
    finally:
        await _close(server)
    assert (out.state, out.service) == ("open", service), out
    assert out.banner == b"".join(pieces).decode("utf-8", "replace")


@pytest.mark.asyncio
@pytest.mark.parametrize("shell", [n for n in ("bash", "ksh") if shutil.which(n)])
@pytest.mark.parametrize("timeout", _TIMEOUTS)
async def test_a_connect_that_hangs_is_a_timeout(timeout, shell, tmp_path):
    """A listener whose queue is full answers no connect, as a firewall that drops does."""
    run = partial(_hop_run, shell=shell, path=_hop_path(timeout, tmp_path))
    with contextlib.ExitStack() as held:
        listener = held.enter_context(socket.socket())
        listener.bind(("127.0.0.1", 0))
        listener.listen(0)
        address = listener.getsockname()
        held.enter_context(socket.create_connection(address))  # fills the queue
        out = await dial_via_hop(
            run, "local", *address, timeout=1.0, userland=_userland_for(timeout)
        )
    assert out.state == "timeout", out


@pytest.mark.asyncio
async def test_a_hanging_nc_ends_at_the_limit_on_a_host_without_timeout(tmp_path):
    path = _hop_path("absent", tmp_path)
    nc = tmp_path / "nc"
    nc.write_text("#!/bin/sh\nexec sleep 300\n")
    nc.chmod(0o755)
    dial = dial_via_hop(
        partial(_hop_run, path=path),
        "local",
        "127.0.0.1",
        23,
        timeout=0.5,
        userland=_Userland("ash", timeout_style="absent"),
    )
    out = await asyncio.wait_for(dial, 20)
    assert out == DialOutcome(state="timeout", detail="no connect within 1s (from hop local)")


@pytest.mark.asyncio
async def test_the_real_hop_script_calls_a_silent_held_open_port_open_with_no_banner():
    """Mutation: fold the empty read into `timeout` and a silent listener disappears."""
    server, port = await _serve(None)
    try:
        out = await dial_via_hop(
            _hop_run, "local", "127.0.0.1", port, timeout=1.0, userland=_Userland()
        )
    finally:
        await _close(server)
    assert out.state == "open", out
    assert out.service is None, out
    assert out.banner == "", out
    assert out.detail == "open, no banner within 1s", out


@pytest.mark.asyncio
async def test_the_real_hop_script_says_that_the_peer_closed_before_any_banner():
    """No time ran out: the words are the direct dial's."""
    server = await asyncio.start_server(lambda _reader, writer: writer.close(), "127.0.0.1", 0)
    try:
        out = await dial_via_hop(
            _hop_run, "local", *server.sockets[0].getsockname(), timeout=20.0, userland=_Userland()
        )
    finally:
        server.close()
        await server.wait_closed()
    assert out == DialOutcome(state="open", detail="open, closed by peer before any banner")


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", _TIMEOUTS)
async def test_a_hop_without_dd_says_that_it_read_only_the_start_of_the_banner(timeout, tmp_path):
    path = _hop_path(timeout, tmp_path)
    (tmp_path / "dd").unlink()
    server, port = await _serve(_HELD_BANNER, hold=True)
    try:
        out = await dial_via_hop(
            partial(_hop_run, path=path),
            "local",
            "127.0.0.1",
            port,
            timeout=20.0,
            userland=_userland_for(timeout),
        )
    finally:
        await _close(server)
    detail = "SSH- (hop local could not read the rest, exit status 127)"
    assert out == DialOutcome(state="open", service="ssh", banner="SSH-", detail=detail)


@pytest.mark.asyncio
async def test_the_real_hop_script_reports_a_refused_port_as_closed():
    """The rc semantics the restructure had to preserve: no OTTO_STATE, and bash's own rc."""
    with closed_port() as port:
        out = await dial_via_hop(
            _hop_run, "local", "127.0.0.1", port, timeout=1.0, userland=_Userland()
        )
    assert out.state == "closed", out
