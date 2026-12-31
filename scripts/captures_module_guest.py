"""The docs captures that load a kernel module: they load it in the first module guest.

``tests/_fixtures/module_hosts.py`` decides where modules are loaded and which kernel tree they are
built against: the module guests, on the local bed as on a runner. The example's bed overlay names
the first guest's address, and :func:`module_guest` makes the example reach it:

- **A port of this machine leads to the guest's sshd.** The example's lab holds one host, ``dut``,
  and its captures print what a lab of one host prints. A hop would be a second host of that lab:
  another fleet, another host to install on, other captures. So the guest is reached through an
  ``ssh -L`` that lives as long as the run, and the lab still holds ``dut`` alone.
- **The module is built for the guest's kernel**: ``KDIR``, which the example's Makefile and the
  coverage library's build script read.
"""

import contextlib
import dataclasses
import json
import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from otto.utils import WaitTimeoutError, wait_for

_FORWARD_S = 60.0
"""A backstop: the wait ends when the port answers or when ssh exits."""

_STOP_S = 10.0
"""How long ssh has to end when it is asked to, before it is killed."""

LOOPBACK = "127.0.0.1"


class ModuleGuestError(RuntimeError):
    """The way to the module guest could not be opened."""


@dataclasses.dataclass(frozen=True)
class ModuleGuest:
    """The guest as a capture reaches it: a port of this machine, and the tree to build against."""

    port: int
    build_tree: Path

    def env(self) -> dict[str, str]:
        """Return what a build for the guest's kernel needs in its environment."""
        return {"KDIR": str(self.build_tree)}

    def point_lab(self, lab_file: Path) -> None:
        """Rewrite the scratch copy's *lab_file* so that its one host is the guest.

        Every other option of the host stays as the overlay has it. The guest answers on a port
        of this machine that is another one in each run, so its host key is recorded beside the
        scratch copy (outside the project, whose tree a capture checks), never in the user's own
        file.

        Raises:
            ModuleGuestError: The lab does not hold exactly one host.
        """
        lab: dict[str, Any] = json.loads(lab_file.read_text())
        hosts = [host for element in lab["elements"] for host in element["hosts"]]
        if len(hosts) != 1:
            raise ModuleGuestError(f"{lab_file} holds {len(hosts)} hosts, not the one to load on")
        hosts[0]["ip"] = LOOPBACK
        hosts[0]["ssh_options"] = {
            **hosts[0].get("ssh_options", {}),
            "port": self.port,
            "known_hosts": str(lab_file.parents[2] / "module_guest_known_hosts"),
        }
        lab_file.write_text(json.dumps(lab, indent=2) + "\n")


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind((LOOPBACK, 0))
        return probe.getsockname()[1]


def _answers(port: int) -> bool:
    try:
        with socket.create_connection((LOOPBACK, port), timeout=5) as conn:
            return conn.recv(4) == b"SSH-"
    except OSError:
        return False


@contextlib.contextmanager
def module_guest() -> "Iterator[ModuleGuest]":
    """Open the way to the first module guest.

    Raises:
        ModuleGuestError: The guests are not up (the message says what to run), ssh ended, or the
            guest's sshd did not answer through it.
    """
    from scripts._lab_document import cell_hosts
    from scripts.lab_health import DEFAULT_HOSTS, _hop_index, forward_command
    from tests._fixtures.module_hosts import GuestsNotReadyError, module_hosts, require_guests

    try:
        require_guests()
    except GuestsNotReadyError as exc:
        raise ModuleGuestError(str(exc)) from exc
    where = module_hosts()
    root = Path(__file__).resolve().parent.parent
    hosts = _hop_index(cell_hosts(root / DEFAULT_HOSTS, [where.lab]))
    guest = hosts[where.ids[0]]
    port = _free_port()
    command = forward_command(hosts[guest["hop"]], f"{LOOPBACK}:{port}:{guest['ip']}:22")
    forward = subprocess.Popen(command)  # noqa: S603 -- the bed's own hosts
    try:
        with contextlib.suppress(WaitTimeoutError):
            wait_for(
                lambda: forward.poll() is not None or _answers(port),
                _FORWARD_S,
                interval=0.2,
                on_timeout="the guest's sshd did not answer",
            )
        if forward.poll() is not None or not _answers(port):
            raise ModuleGuestError(
                f"no way to {where.ids[0]} through {guest['hop']}: ssh "
                + ("still runs" if forward.poll() is None else f"exited {forward.returncode}")
                + f" and {LOOPBACK}:{port} gave no SSH banner"
            )
        yield ModuleGuest(port=port, build_tree=where.build_tree)
    finally:
        if forward.poll() is not None:  # why a capture that needed it was refused
            print(
                f"docs captures: the way to {where.ids[0]} had already ended: "
                f"ssh exited {forward.returncode}",
                file=sys.stderr,
            )
        forward.terminate()
        try:
            forward.wait(timeout=_STOP_S)
        except subprocess.TimeoutExpired:
            forward.kill()
            forward.wait()
