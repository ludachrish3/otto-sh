"""The netcat rung scripts, run for real under ``/bin/sh`` with stand-in tools.

Each script is run as built, with ``PATH`` scoped to a temp directory that
holds stand-ins for its tool and links to the helpers. Output is read as one
merged stream, which is what a pty session hands otto; a second run with
stderr apart proves every complaint went to ``/dev/null``.
"""

import os
import shutil
import socket
import subprocess
from pathlib import Path

import pytest

from otto.host.transfer.nc_scripts import (
    TOOL_FAILED,
    netstat_listener_script,
    netstat_port_script,
    proc_listener_script,
    proc_port_script,
    python_port_command,
    ss_listener_script,
    ss_port_script,
)
from tests._fixtures.nc_listings import (
    COMPLAINT,
    NETSTAT_HEADER,
    OTHER,
    PORT,
    SS_HEADER,
    TCP_HEADER,
    NoIpv6Error,
    _ipv4_listener_beside,
    _listening,
    listed_in_proc,
    listener_on_both_families,
    netstat_listing,
    netstat_rows,
    one_port,
    ss_by_family,
    ss_listing,
    tcp_row,
    two_listeners_on_one_family,
)

_HELPERS = ("sort", "tr", "sed", "grep", "cat", "printf")
_SS_LISTING = ss_listing(PORT)
_NETSTAT_LISTING = netstat_listing(PORT)


def _bin_dir(tmp_path: Path, stand_ins: dict[str, str]) -> Path:
    """A PATH directory: links to the helpers plus executable stand-ins."""
    d = tmp_path / "bin"
    d.mkdir()
    for name in _HELPERS:
        real = shutil.which(name)
        if real is not None and name not in stand_ins:
            (d / name).symlink_to(real)
    for name, body in stand_ins.items():
        tool = d / name
        tool.write_text("#!/bin/sh\n" + body)
        tool.chmod(0o755)
    return d


def _printing(stdout: str, *, status: int = 0, stderr: str = "") -> str:
    """A stand-in body that prints *stdout* (and *stderr*) and exits *status*."""
    body = f"cat <<'EOF'\n{stdout}EOF\n"
    if stderr:
        body = f"echo '{stderr}' >&2\n" + body
    return body + f"exit {status}\n"


def _run(script: str, path: Path) -> str:
    """Run *script* with one merged stream, and assert stderr alone is empty.

    A script exits 3 when it prints the sentinel, and only then.
    """
    merged = subprocess.run(
        ["/bin/sh", "-c", script],
        env={"PATH": str(path)},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=60,
        check=False,
    )
    apart = subprocess.run(
        ["/bin/sh", "-c", script],
        env={"PATH": str(path)},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert apart.stderr == "", f"stderr leaked: {apart.stderr!r}"
    for done in (merged, apart):
        assert (done.returncode == 3) == (done.stdout == f"{TOOL_FAILED}\n"), done
    return merged.stdout


_PORT_TOOLS = [
    pytest.param("ss", ss_port_script, id="ss"),
    pytest.param("netstat", netstat_port_script, id="netstat"),
]


def _netstat_lines_script(port: int) -> str:
    """The ``netstat`` count on a host whose ``/proc/net/tcp`` cannot be read."""
    return netstat_listener_script(port, proc_net="/nonexistent")


_LISTENER_TOOLS = [
    pytest.param("ss", ss_listener_script, id="ss"),
    pytest.param("netstat", _netstat_lines_script, id="netstat"),
]
_LISTINGS = {"ss": _SS_LISTING, "netstat": _NETSTAT_LISTING}
_HEADERS = {"ss": SS_HEADER, "netstat": NETSTAT_HEADER}


class TestAMissingToolGivesTheSentinel:
    @pytest.mark.parametrize(("tool", "build"), _PORT_TOOLS)
    def test_port_script(self, tool, build, tmp_path):
        out = _run(build(base_port=PORT, reserved=""), _bin_dir(tmp_path, {}))
        assert out == f"{TOOL_FAILED}\n"

    @pytest.mark.parametrize(("tool", "build"), _LISTENER_TOOLS)
    def test_listener_script(self, tool, build, tmp_path):
        out = _run(build(PORT), _bin_dir(tmp_path, {}))
        assert out == f"{TOOL_FAILED}\n"

    def test_proc_scripts_over_an_empty_directory(self, tmp_path):
        net = tmp_path / "net"
        net.mkdir()
        path = _bin_dir(tmp_path, {})
        assert _run(proc_port_script(base_port=PORT, reserved="", proc_net=str(net)), path) == (
            f"{TOOL_FAILED}\n"
        )
        assert _run(proc_listener_script(PORT, proc_net=str(net)), path) == f"{TOOL_FAILED}\n"

    @pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 file")
    def test_proc_scripts_over_an_unreadable_tcp(self, tmp_path):
        net = tmp_path / "net"
        net.mkdir()
        tcp = net / "tcp"
        tcp.write_text(TCP_HEADER + tcp_row(0, PORT))
        tcp.chmod(0)
        path = _bin_dir(tmp_path, {})
        try:
            port_out = _run(proc_port_script(base_port=PORT, reserved="", proc_net=str(net)), path)
            count_out = _run(proc_listener_script(PORT, proc_net=str(net)), path)
        finally:
            tcp.chmod(0o644)
        assert port_out == f"{TOOL_FAILED}\n"
        assert count_out == f"{TOOL_FAILED}\n"

    def test_python_without_an_interpreter(self, tmp_path):
        script = python_port_command("python")
        path = _bin_dir(tmp_path, {})
        merged = subprocess.run(
            ["/bin/sh", "-c", script],
            env={"PATH": str(path)},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=60,
            check=False,
        )
        assert merged.returncode != 0
        assert merged.stdout == ""


class TestAToolThatFailsAfterPrinting:
    @pytest.mark.parametrize(("tool", "build"), _PORT_TOOLS)
    def test_port_script(self, tool, build, tmp_path):
        path = _bin_dir(tmp_path, {tool: _printing(_LISTINGS[tool], status=1)})
        assert _run(build(base_port=PORT, reserved=""), path) == f"{TOOL_FAILED}\n"

    @pytest.mark.parametrize(("tool", "build"), _LISTENER_TOOLS)
    def test_listener_script(self, tool, build, tmp_path):
        path = _bin_dir(tmp_path, {tool: _printing(_LISTINGS[tool], status=1)})
        assert _run(build(PORT), path) == f"{TOOL_FAILED}\n"


class TestAToolThatSucceedsWithNothing:
    @pytest.mark.parametrize(("tool", "build"), _PORT_TOOLS)
    def test_port_script_takes_the_base_port(self, tool, build, tmp_path):
        path = _bin_dir(tmp_path, {tool: _printing(_HEADERS[tool])})
        assert _run(build(base_port=PORT, reserved=""), path) == f"{PORT}\n"

    @pytest.mark.parametrize(("tool", "build"), _LISTENER_TOOLS)
    def test_listener_script_counts_zero(self, tool, build, tmp_path):
        path = _bin_dir(tmp_path, {tool: _printing(_HEADERS[tool])})
        assert _run(build(PORT), path) == "0\n"


class TestAToolThatComplainsAndStillAnswers:
    @pytest.mark.parametrize(("tool", "build"), _PORT_TOOLS)
    def test_port_script_skips_the_listed_port(self, tool, build, tmp_path):
        path = _bin_dir(tmp_path, {tool: _printing(_LISTINGS[tool], stderr=COMPLAINT)})
        out = _run(build(base_port=PORT, reserved=""), path)
        assert one_port(out) != PORT

    @pytest.mark.parametrize(("tool", "build"), _LISTENER_TOOLS)
    def test_listener_script_counts_the_listed_port(self, tool, build, tmp_path):
        path = _bin_dir(tmp_path, {tool: _printing(_LISTINGS[tool], stderr=COMPLAINT)})
        assert _run(build(PORT), path) == "1\n"


class TestABackslashInTheListing:
    def test_does_not_cut_the_listing_short(self, tmp_path):
        """Dash's ``echo`` reads ``\\c`` as "stop here"; the listing is printed unchanged."""
        listing = (
            SS_HEADER
            + 'LISTEN 0 128 0.0.0.0:22 0.0.0.0:* users:(("a\\cb",pid=1,fd=3))\n'
            + f"LISTEN 0 128 0.0.0.0:{PORT} 0.0.0.0:*\n"
        )
        path = _bin_dir(tmp_path, {"ss": _printing(listing)})
        assert _run(ss_listener_script(PORT), path) == "1\n"


class TestProcWithoutIpv6:
    def _net(self, tmp_path: Path, *, v6_port: int | None = None) -> Path:
        net = tmp_path / "net"
        net.mkdir()
        (net / "tcp").write_text(TCP_HEADER + tcp_row(0, PORT) + tcp_row(1, 22))
        if v6_port is not None:
            (net / "tcp6").write_text(TCP_HEADER + tcp_row(0, v6_port, v6=True))
        return net

    def test_port_script_skips_a_listed_port(self, tmp_path):
        net = self._net(tmp_path)
        out = _run(
            proc_port_script(base_port=PORT, reserved="", proc_net=str(net)),
            _bin_dir(tmp_path, {}),
        )
        assert one_port(out) != PORT

    def test_listener_script_counts(self, tmp_path):
        net = self._net(tmp_path)
        path = _bin_dir(tmp_path, {})
        assert _run(proc_listener_script(PORT, proc_net=str(net)), path) == "1\n"
        assert _run(proc_listener_script(OTHER, proc_net=str(net)), path) == "0\n"

    def test_a_tcp6_listener_is_skipped_and_counted(self, tmp_path):
        net = self._net(tmp_path, v6_port=OTHER)
        path = _bin_dir(tmp_path, {})
        out = _run(proc_port_script(base_port=OTHER, reserved="", proc_net=str(net)), path)
        assert one_port(out) != OTHER
        assert _run(proc_listener_script(OTHER, proc_net=str(net)), path) == "1\n"


def _netstat_rows(*addresses: str) -> str:
    return _printing(netstat_rows(*addresses))


def _proc_net(tmp_path: Path, *, v4: int, v6: int) -> Path:
    """A ``/proc/net`` with *v4* LISTEN rows on PORT in ``tcp`` and *v6* in ``tcp6``."""
    net = tmp_path / "net"
    net.mkdir()
    (net / "tcp").write_text(TCP_HEADER + "".join(tcp_row(i, PORT) for i in range(v4)))
    (net / "tcp6").write_text(TCP_HEADER + "".join(tcp_row(i, PORT, v6=True) for i in range(v6)))
    return net


class TestOneListenerOnBothFamilies:
    """A netcat that binds an IPv4 and an IPv6 socket for its port is one listener.

    ``ncat -l -p PORT`` does: it listens on ``0.0.0.0`` and on ``::``. The
    count is of listeners that could take the stream, and the kernel hands a
    connection to one address family, so the count is the larger of the two
    families' counts.
    """

    @pytest.mark.parametrize(
        ("v4", "v6"),
        [
            pytest.param(f"0.0.0.0:{PORT}", f"[::]:{PORT}", id="iproute2"),
            pytest.param(f"*:{PORT}", f":::{PORT}", id="old-iproute2"),
            pytest.param(f"127.0.0.1:{PORT}", f"[::1]:{PORT}", id="loopback"),
        ],
    )
    def test_ss(self, v4, v6, tmp_path):
        path = _bin_dir(tmp_path, {"ss": ss_by_family([v4], [v6])})
        assert _run(ss_listener_script(PORT), path) == "1\n"

    @pytest.mark.parametrize("v6", [f":::{PORT}", f"::1:{PORT}"], ids=["any", "loopback"])
    def test_netstat(self, v6, tmp_path):
        path = _bin_dir(tmp_path, {"netstat": _netstat_rows(f"0.0.0.0:{PORT}", v6)})
        assert _run(_netstat_lines_script(PORT), path) == "1\n"

    def test_proc(self, tmp_path):
        net = _proc_net(tmp_path, v4=1, v6=1)
        path = _bin_dir(tmp_path, {})
        assert _run(proc_listener_script(PORT, proc_net=str(net)), path) == "1\n"


class TestTwoListenersOnOneFamily:
    """Two listeners of one address family on a port share it, on either family."""

    def test_ss_ipv4(self, tmp_path):
        rows = [f"0.0.0.0:{PORT}", f"0.0.0.0:{PORT}"]
        path = _bin_dir(tmp_path, {"ss": ss_by_family(rows, [])})
        assert _run(ss_listener_script(PORT), path) == "2\n"

    def test_ss_ipv6(self, tmp_path):
        rows = [f"*:{PORT}", f"[::]:{PORT}"]
        path = _bin_dir(tmp_path, {"ss": ss_by_family([], rows)})
        assert _run(ss_listener_script(PORT), path) == "2\n"

    def test_ss_two_of_each(self, tmp_path):
        v4 = [f"0.0.0.0:{PORT}", f"0.0.0.0:{PORT}"]
        v6 = [f"[::]:{PORT}", f"[::]:{PORT}"]
        path = _bin_dir(tmp_path, {"ss": ss_by_family(v4, v6)})
        assert _run(ss_listener_script(PORT), path) == "2\n"

    @pytest.mark.parametrize(
        "addresses",
        [(f"0.0.0.0:{PORT}", f"0.0.0.0:{PORT}"), (f":::{PORT}", f":::{PORT}")],
        ids=["ipv4", "ipv6"],
    )
    def test_netstat(self, addresses, tmp_path):
        path = _bin_dir(tmp_path, {"netstat": _netstat_rows(*addresses)})
        assert _run(_netstat_lines_script(PORT), path) == "2\n"

    @pytest.mark.parametrize(("v4", "v6"), [(2, 0), (0, 2), (2, 1)], ids=["ipv4", "ipv6", "mixed"])
    def test_proc(self, v4, v6, tmp_path):
        net = _proc_net(tmp_path, v4=v4, v6=v6)
        path = _bin_dir(tmp_path, {})
        assert _run(proc_listener_script(PORT, proc_net=str(net)), path) == "2\n"


class TestOneListenerListedTwice:
    """The kernel repeats a row of ``/proc/net/tcp`` when a socket opens during
    the read: one listener, however many rows."""

    @staticmethod
    def _repeated(tmp_path: Path, *, v6: bool) -> str:
        net = _proc_net(tmp_path, v4=0, v6=0)
        rows = "".join(tcp_row(sl, PORT, v6=v6, inode=77) for sl in range(4))
        (net / ("tcp6" if v6 else "tcp")).write_text(TCP_HEADER + rows)
        return str(net)

    @pytest.mark.parametrize("v6", [False, True], ids=["ipv4", "ipv6"])
    def test_proc(self, v6, tmp_path):
        net = self._repeated(tmp_path, v6=v6)
        assert _run(proc_listener_script(PORT, proc_net=net), _bin_dir(tmp_path, {})) == "1\n"

    @pytest.mark.parametrize("v6", [False, True], ids=["ipv4", "ipv6"])
    def test_netstat(self, v6, tmp_path):
        net = self._repeated(tmp_path, v6=v6)
        address = f":::{PORT}" if v6 else f"0.0.0.0:{PORT}"
        path = _bin_dir(tmp_path, {"netstat": _netstat_rows(*[address] * 4)})
        assert _run(netstat_listener_script(PORT, proc_net=net), path) == "1\n"


def test_the_netstat_count_is_of_one_reading(tmp_path):
    """Two listeners share the port in ``/proc``, and ``netstat`` would list one:
    the port is refused, each file is read once, and ``netstat`` is never asked."""
    net = _proc_net(tmp_path, v4=2, v6=0)
    asked = tmp_path / "netstat.ran"
    reads = tmp_path / "cat.args"
    real_cat = shutil.which("cat")
    body = f": > '{asked}'\n" + _netstat_rows(f"0.0.0.0:{PORT}")
    cat = f"echo \"$*\" >> '{reads}'\nexec '{real_cat}' \"$@\"\n"
    path = _bin_dir(tmp_path, {"netstat": body, "cat": cat})
    assert _run(netstat_listener_script(PORT, proc_net=str(net)), path) == "2\n"
    assert not asked.exists()
    # ``_run`` runs the script twice.
    assert reads.read_text().splitlines() == [f"{net}/tcp", f"{net}/tcp6"] * 2
    assert _run(_netstat_lines_script(PORT), path) == "1\n"
    assert asked.exists()


def test_a_netstat_count_that_cannot_read_tcp6_is_the_sentinel_and_exit_3(tmp_path):
    net = _proc_net(tmp_path, v4=2, v6=0)
    (net / "tcp6").unlink()
    (net / "tcp6").mkdir()  # ``cat`` of a directory fails, for root too
    rows = _netstat_rows(f"0.0.0.0:{PORT}", f"0.0.0.0:{PORT}")
    path = _bin_dir(tmp_path, {"netstat": rows})
    done = subprocess.run(
        ["/bin/sh", "-c", netstat_listener_script(PORT, proc_net=str(net))],
        env={"PATH": str(path)},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert (done.stdout, done.stderr, done.returncode) == (f"{TOOL_FAILED}\n", "", 3)


class TestAnSsWithoutIpv6:
    """``ss -6`` failing is a host without IPv6, not a broken tool."""

    def test_the_ipv4_count_stands(self, tmp_path):
        body = (
            'case " $* " in\n'
            '*" -6 "*) echo "ss: no IPv6" >&2; exit 1;;\n'
            f"*) cat <<'EOF'\n{SS_HEADER}LISTEN 0 10 0.0.0.0:{PORT} 0.0.0.0:*\nEOF\n;;\n"
            "esac\n"
        )
        path = _bin_dir(tmp_path, {"ss": body})
        assert _run(ss_listener_script(PORT), path) == "1\n"


@pytest.fixture
def dual_stack_port():
    """A port held by one dual-stack listener (``[::]``, ``IPV6_V6ONLY=0``)."""
    try:
        sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    except OSError as exc:
        pytest.skip(f"no IPv6 socket on this machine: {exc}")
    try:
        try:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            sock.bind(("::", 0))
        except OSError as exc:
            pytest.skip(f"no dual-stack listener on this machine: {exc}")
        sock.listen(1)
        yield sock.getsockname()[1]
    finally:
        sock.close()


def _real_rungs() -> list:
    rungs = [pytest.param("proc", id="proc")]
    rungs += [pytest.param(t, id=t) for t in ("ss", "netstat") if shutil.which(t)]
    return rungs


_READS_WITH = {"ss": "ss", "netstat": "cat", "proc": "cat"}
"""The tool each listener count reads its listing with, on a machine with ``/proc``."""


def _recording(tmp_path: Path, tool: str) -> tuple[str, Path]:
    """A ``PATH`` whose *tool* is the real one, its stdout also appended to a log.

    The log holds what the tool printed in the very run being judged, so a bad
    count is shown beside the listing that produced it.
    """
    real = shutil.which(tool)
    real_cat = shutil.which("cat")
    assert real is not None
    assert real_cat is not None
    wrap = tmp_path / "recording"
    wrap.mkdir()
    log = tmp_path / f"{tool}.log"
    out = tmp_path / f"{tool}.out"
    (wrap / tool).write_text(
        "#!/bin/sh\n"
        f'"{real}" "$@" > "{out}"; s=$?\n'
        f'"{real_cat}" "{out}"; "{real_cat}" "{out}" >> "{log}"\n'
        "exit $s\n"
    )
    (wrap / tool).chmod(0o755)
    return f"{wrap}{os.pathsep}{os.environ.get('PATH', '')}", log


def _expected(rung: str, listeners: int, listing: str, port: int) -> str:
    """The count *rung* must print beside *listeners* real ones on *port*.

    ``ss`` asks the kernel for the port, so it sees them all. The others read
    ``/proc``, where another worker's socket that closes during the read can
    hide a row, so their count is held against the *listing* they read.
    """
    return f"{listeners if rung == 'ss' else listed_in_proc(listing, port)}\n"


class TestADualStackListener:
    @pytest.mark.parametrize("rung", _real_rungs())
    def test_is_counted_once_and_skipped(self, rung, dual_stack_port, tmp_path):
        path, log = _recording(tmp_path, _READS_WITH[rung])
        listener = {
            "ss": ss_listener_script,
            "netstat": netstat_listener_script,
            "proc": proc_listener_script,
        }[rung]
        port_script = {
            "ss": ss_port_script,
            "netstat": netstat_port_script,
            "proc": proc_port_script,
        }[rung]
        count = subprocess.run(
            ["/bin/sh", "-c", listener(dual_stack_port)],
            env={"PATH": path},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=60,
            check=False,
        ).stdout
        listing = log.read_text() if log.exists() else "<the tool printed nothing>"
        assert count == _expected(rung, 1, listing, dual_stack_port), (
            f"counted {count!r} for port {dual_stack_port} from this listing:\n{listing}"
        )
        free = subprocess.run(
            ["/bin/sh", "-c", port_script(base_port=dual_stack_port, reserved="")],
            env={"PATH": path},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=60,
            check=False,
        ).stdout
        assert one_port(free) != dual_stack_port


def _count(rung: str, port: int, tmp_path: Path) -> tuple[str, str]:
    """What the real *rung* counts for *port*, and the listing it read."""
    path, log = _recording(tmp_path, _READS_WITH[rung])
    listener = {
        "ss": ss_listener_script,
        "netstat": netstat_listener_script,
        "proc": proc_listener_script,
    }[rung]
    out = subprocess.run(
        ["/bin/sh", "-c", listener(port)],
        env={"PATH": path},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=60,
        check=False,
    ).stdout
    return out, (log.read_text() if log.exists() else "<the tool printed nothing>")


class TestRealListenersOfThisMachine:
    """The same two shapes, bound for real and read by the machine's own tools."""

    @pytest.mark.parametrize("rung", _real_rungs())
    def test_one_listener_on_both_families_is_counted_once(self, rung, tmp_path):
        try:
            with listener_on_both_families() as port:
                count, listing = _count(rung, port, tmp_path)
        except NoIpv6Error as exc:
            pytest.skip(f"no IPv6 loopback on this machine: {exc}")
        expected = _expected(rung, 1, listing, port)
        assert count == expected, f"counted {count!r} for port {port} from this listing:\n{listing}"

    def test_the_one_netcat_shape_never_joins_a_port_two_netcats_share(self):
        # #1508: a sibling worker's two SO_REUSEPORT listeners held the port the
        # IPv6 half picked, and an IPv4 half that also set SO_REUSEPORT joined
        # them, so one netcat was counted 3. The IPv4 half must refuse that port.
        with two_listeners_on_one_family() as port:
            try:
                v6 = _listening(socket.AF_INET6, "::1", port, shares_port=False)
            except OSError as exc:
                pytest.skip(f"no IPv6 loopback on this port: {exc}")
            with v6:
                assert _ipv4_listener_beside(v6) is None

    @pytest.mark.parametrize("rung", _real_rungs())
    def test_two_listeners_on_one_family_are_counted_twice(self, rung, tmp_path):
        with two_listeners_on_one_family() as port:
            count, listing = _count(rung, port, tmp_path)
        expected = _expected(rung, 2, listing, port)
        assert count == expected, f"counted {count!r} for port {port} from this listing:\n{listing}"
