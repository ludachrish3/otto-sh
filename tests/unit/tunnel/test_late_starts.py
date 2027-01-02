"""A tunnel that is stopped while it starts leaves no process behind.

One hop runs the launch line for real, in a shell on a terminal of its own, with
a stand-in for ``systemd-run``. That hop's name is this test's alone and is part
of the tag every process of the tunnel carries, so the hop lists, and the test
ends, only processes of this test.
"""

import asyncio
import contextlib
import os
import secrets
import signal
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest

from otto.host.command_frame import ExecInput, ExecRestore
from otto.result import CommandResult
from otto.tunnel import add_tunnel, manage
from otto.utils import wait_for_async
from tests.unit.host._pty_session import PtySession, pty_session

from .test_manage_add import FakeHost, _lab

_SYSTEMD_RUN = """\
#!/bin/sh
cd "${0%/*}" || exit
while [ "$1" != -- ]; do shift; done
shift
: >accepted
until [ -e go ]; do sleep 0.05; done
setsid "$@" </dev/null >/dev/null 2>&1 &
"""


@dataclass
class _RealHop(FakeHost):
    """A hop that answers the questions before the launches, and runs the rest in *shell*."""

    shell: PtySession | None = None
    log: list[str] = field(default_factory=list)
    """Each launch once its line has ended, and each scan and kill as it is sent."""

    async def exec(self, cmd: str, timeout: float | None = None, **_: object) -> CommandResult:
        is_launch, is_scan = cmd.startswith("bash -c"), cmd.startswith("{ ps")
        if not (is_launch or is_scan or cmd.startswith("kill ")):
            return await super().exec(cmd, timeout=timeout)
        assert self.shell is not None
        if not is_launch:
            self.log.append("scan" if is_scan else "kill")
        plain = ExecInput(stdin_eof=True, restore=ExecRestore.BASELINE)
        result = await self.shell.run_cmd(
            cmd=cmd, exec_input=plain, owned=True, timeout=timeout or 5
        )
        if is_launch:
            self.log.append("launched")
        if is_scan:
            # Another tunnel on this machine is not this hop's, and must never be killed.
            own = [line for line in result.output.splitlines() if self.id in line]
            result = replace(result, output="\n".join(own))
        return result


def _running(mark: str) -> list[int]:
    """Return the processes that carry *mark* in their command line."""
    listing = subprocess.run(
        ["ps", "-ww", "-eo", "pid=,args="], check=True, capture_output=True, text=True
    )
    return [int(line.split()[0]) for line in listing.stdout.splitlines() if mark in line]


@pytest.fixture
def mark() -> Iterator[str]:
    """Name the hop for this test alone; whatever still carries the name afterwards is ended."""
    name = f"late-{secrets.token_hex(8)}"
    yield name
    for pid in _running(name):
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


@pytest.mark.asyncio
async def test_an_interrupt_waits_for_the_launch_and_then_takes_it_back(
    mark: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It comes once the user manager has the unit, whose process does not show yet."""
    for tool, script in {"loginctl": "#!/bin/sh\n", "systemd-run": _SYSTEMD_RUN}.items():
        (tmp_path / tool).write_text(script)
        (tmp_path / tool).chmod(0o755)
    real = manage.launch_command
    # A harmless program in place of socat; the line around it is the product's.
    monkeypatch.setattr(manage, "launch_command", lambda tag, _argv: real(tag, ["sleep", "300"]))
    async with pty_session("bash", env={"PATH": f"{tmp_path}:{os.environ['PATH']}"}) as shell:
        hop = _RealHop(mark, ip="10.0.0.2", shell=shell)
        lab = _lab(**{"a": FakeHost("a", ip="10.0.0.1"), mark: hop})
        adding = asyncio.ensure_future(
            add_tunnel(lab, hosts=[("a", None), (mark, None)], port=8080)
        )
        accepted = (tmp_path / "accepted").exists
        await wait_for_async(accepted, 5, on_timeout="systemd-run was never asked")
        adding.cancel()
        (tmp_path / "go").touch()
        with pytest.raises(asyncio.CancelledError):
            await adding
    # The scan before the launch, then the rollback's, which saw what it had to end.
    assert hop.log[:4] == ["scan", "launched", "scan", "kill"]
    assert _running(mark) == []
