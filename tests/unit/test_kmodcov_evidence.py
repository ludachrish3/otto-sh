"""What a failing kmodcov lane test keeps of its guest, with no bed."""

import shlex
import socket
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests._fixtures import kmodcov_monitor
from tests.e2e.cov import _kmodcov_evidence as evidence

# It tests the kernel-coverage lanes' helpers, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

REMOTE = Path("/tmp/kmodcov/rounds")


LISTS = (
    (
        "SysRq : Show State\r\n  task                PC stack   pid father\r\n"
        "init          S c02efe0c     0     1      0\r\n"
    ),
    (
        "sysrq: Show State\r\n  task                        PC stack   pid father\r\n"
        "init            S ffff88001a7bfb70     0     1      0 0x00000000\r\n"
    ),
    "[   41.5] sysrq: Show State\r\n[   41.6] task:init            state:S stack:0 pid:1\r\n",
)


class _Host:
    """A guest that hands over every file but the *lost* ones."""

    def __init__(self, lost: "tuple[str, ...]" = ()) -> None:
        self.lost = lost

    async def get(self, remote: Path, local: Path):
        ok = remote.name not in self.lost
        if ok:
            (local / remote.name).write_text(f"{remote}\n")
        return SimpleNamespace(status=SimpleNamespace(is_ok=ok), why="refused")

    async def close(self) -> None:
        pass


@pytest.fixture
def guest(monkeypatch):
    """The session, and the order in which its parts were asked."""
    asked: "list[str]" = []
    state = SimpleNamespace(asked=asked, hop=(0, "RIP=1\n"), host=_Host())
    state.serial = "=== kmodcov-guest kg54-64 boot x ===\n" + LISTS[0]

    def hop(command: str, *, timeout: float):
        asked.append("monitor")
        state.command = command
        return state.hop

    async def host_for(session):
        asked.append("guest")
        if isinstance(state.host, Exception):
            raise state.host
        return state.host

    def console(guest_id: str, dest: Path) -> None:
        asked.append("console")
        dest.write_text(state.serial)

    monkeypatch.setattr(evidence.guests, "_hop", hop)
    monkeypatch.setattr(evidence.guests, "_copy_console_log", console)
    monkeypatch.setattr(evidence, "host_for", host_for)
    monkeypatch.setattr(evidence, "image_checks", lambda g: SimpleNamespace(sysrq=True))
    state.session = SimpleNamespace(cell=SimpleNamespace(guest="kg54-64"))
    return state


def test_everything_is_kept_and_the_task_list_is_printed_before_the_console_is_copied(
    guest, tmp_path
):
    out = tmp_path / "evidence"
    assert evidence.collect_evidence(guest.session, out, remote=REMOTE, report="progress") == []
    assert {p.name for p in out.iterdir()} == {
        "registers.txt",
        "progress",
        "kernel.log",
        "kg54-64.serial",
        "evidence.txt",
    }
    assert guest.asked == ["monitor", "guest", "guest", "console"]
    assert shlex.split(guest.command)[-2:] == ["/run/kmodcov-guests/kg54-64.mon", "sysrq"]
    assert "missing" not in (out / "evidence.txt").read_text()


def test_a_task_list_of_an_earlier_boot_is_not_this_one(guest, tmp_path):
    guest.serial += "=== kmodcov-guest kg54-64 boot y ===\nlogin:\n"
    missing = evidence.collect_evidence(guest.session, tmp_path, remote=REMOTE, report="progress")
    assert [m.split(":")[0] for m in missing] == ["the task list in it"]


@pytest.mark.parametrize("said", LISTS)
def test_a_task_list_is_known_by_a_task_in_it(guest, tmp_path, said):
    guest.serial = said
    assert evidence.collect_evidence(guest.session, tmp_path, remote=REMOTE, report="p") == []
    guest.serial = "".join(said.splitlines(keepends=True)[:-1])
    (missing,) = evidence.collect_evidence(guest.session, tmp_path, remote=REMOTE, report="p")
    assert missing.startswith("the task list in it")


def test_a_guest_that_answers_nothing_still_leaves_the_rest(guest, tmp_path):
    guest.host = OSError("no route")
    missing = evidence.collect_evidence(guest.session, tmp_path, remote=REMOTE, report="progress")
    assert [m.split(":")[0] for m in missing] == ["the guest's progress", "the guest's kernel.log"]
    assert (tmp_path / "registers.txt").read_text() == "RIP=1\n"
    assert (tmp_path / "kg54-64.serial").exists()
    assert (
        "missing the guest's progress: OSError('no route')"
        in (tmp_path / "evidence.txt").read_text()
    )


def test_a_guest_that_hangs_does_not_hold_the_test(guest, tmp_path, monkeypatch):
    class _Hung(_Host):
        async def get(self, remote: Path, local: Path):
            await evidence.asyncio.sleep(60)

    guest.host = _Hung()
    monkeypatch.setattr(evidence, "GUEST_BUDGET_S", 0.05)
    missing = evidence.collect_evidence(guest.session, tmp_path, remote=REMOTE, report="progress")
    assert len(missing) == 2
    assert guest.asked[-1] == "console"


def test_a_monitor_that_fails_keeps_what_it_said(guest, tmp_path):
    guest.hop = (1, "Connection refused")
    (missing,) = evidence.collect_evidence(
        guest.session, tmp_path, remote=REMOTE, report="progress"
    )
    assert "exited 1" in missing
    assert (tmp_path / "registers.txt").read_text() == "Connection refused"


def test_a_refused_transfer_is_named(guest, tmp_path):
    guest.host = _Host(lost=("kernel.log",))
    (missing,) = evidence.collect_evidence(
        guest.session, tmp_path, remote=REMOTE, report="progress"
    )
    assert missing.startswith("the guest's kernel.log")


def test_the_monitor_program_runs_from_its_text_alone(tmp_path, monkeypatch):
    """As on the machine that hosts the guests: ``python3 -c``, with no package to import."""
    path = tmp_path / "g.mon"
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    server.listen(1)
    heard: "list[str]" = []
    console = socket.create_server(("127.0.0.1", 0))
    port = console.getsockname()[1]

    def qemu() -> None:
        conn, _ = server.accept()
        with conn:
            conn.sendall(b"QEMU monitor\r\n(qemu) ")
            while data := conn.recv(4096):
                for command in data.decode().splitlines():
                    heard.append(command)
                    said = f"con0: filename=disconnected:telnet:127.0.0.1:{port},server=on"
                    conn.sendall(f"{command}\r\n{said}\r\n(qemu) ".encode())

    playing = threading.Thread(target=qemu, daemon=True)
    playing.start()
    # The pauses are for a real guest; the text is otherwise what is sent.
    source = Path(kmodcov_monitor.__file__).read_text()
    source = source.replace("import time\n", "import time\ntime.sleep = lambda s: None\n", 1)
    done = subprocess.run(
        [sys.executable, "-I", "-c", source, str(path), "sysrq"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    playing.join(timeout=10)
    server.close()
    typed, _ = console.accept()
    with typed, console:
        assert typed.recv(16) == b"t"
    assert done.returncode == 0, done.stderr
    assert heard.count("info registers") == 2 * kmodcov_monitor.SAMPLES
    assert heard[-1] == "chardev-send-break con0"
    assert "### cpu 1" in done.stdout
