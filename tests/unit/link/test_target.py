"""Every command for a container's network enters it whole, on its docker host and as root."""

import shlex
import subprocess
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from otto.link.hostio import (
    LinkCommandFailedError,
    LinkHostUnreachableError,
    LinkNotMeasuredError,
    MisnamedError,
    NetworkNotEnteredError,
    exec_read,
    exec_result,
    root_run,
)
from otto.link.model import TargetId
from otto.link.netem import NetEmImpairer
from otto.link.params import ImpairmentParams, Selector
from otto.link.rollback import impair_again, repair_command
from otto.link.site import HostOwner, Site
from otto.link.sitecore import SiteChange
from otto.link.target import NetworkTarget, by_hand, enter, has_timers, runner_of
from otto.result import CommandResult, Results, Status
from tests._fixtures.ip_link import link_line
from tests.conftest import active_context

FILE = "/var/run/docker/netns/7282e698a223"


@dataclass
class Parent:
    """A docker host that logs what it is sent, and answers all of it alike."""

    id: str = "test3"
    current_user: str = "vagrant"
    netem_capable: bool = True
    impairer: str = "netem"
    _leaves_expiry_timers: bool = True
    retcode: int = 0
    output: str = ""
    status: Status | None = None
    sent: list[tuple[str, str]] = field(default_factory=list)

    def _answer(self, cmd: str) -> CommandResult:
        status = self.status or (Status.Failed if self.retcode else Status.Success)
        return CommandResult(status=status, output=self.output, command=cmd, retcode=self.retcode)

    async def exec(self, cmd: str, timeout: float | None = None, **_: object) -> CommandResult:
        self.sent.append(("exec", cmd))
        return self._answer(cmd)

    async def run(self, cmd: str, sudo: bool = False, **_: object) -> Results:
        self.sent.append(("sudo" if sudo else "run", cmd))
        return Results.collect(items=[self._answer(cmd)])


def _target(parent: Any) -> NetworkTarget:
    return NetworkTarget("test3.shop.web", parent).bound(FILE, "453e8ce46485")


####################
#  The one builder
####################


@pytest.mark.parametrize(
    "text",
    [
        "tc qdisc show && ip -o link show",
        """printf %s "it's $HOME" 'a "b" $c' \\\\ | tr -s ' ' '_'; echo $((1 + 1))""",
        "echo `echo one`; false || echo 'two\nthree'",
    ],
    ids=["a list", "quotes", "a substitution"],
)
def test_the_whole_text_is_one_argument_of_one_command(text: str, tmp_path: Path) -> None:
    seen = tmp_path / "argv"
    nsenter = tmp_path / "nsenter"
    nsenter.write_text(f'#!/bin/sh\nprintf "%s\\0" "$@" >> {seen}\nshift\nexec "$@"\n')
    nsenter.chmod(0o755)

    def printed(line: str) -> str:
        env = {"PATH": f"{tmp_path}:/usr/bin:/bin", "HOME": "/home/somebody"}
        done = subprocess.run(
            ["sh", "-c", line], env=env, capture_output=True, text=True, check=False
        )
        return done.stdout + done.stderr

    entered = printed(enter(FILE, text))

    assert seen.read_text().split("\0") == [f"--net={FILE}", "sh", "-c", text, ""]
    assert entered == printed(text) != ""


def test_a_file_with_odd_characters_is_one_word() -> None:
    assert shlex.split(enter("/run/a b;c", "true"))[1] == "--net=/run/a b;c"


@pytest.mark.parametrize("call", [exec_read, exec_result])
@pytest.mark.asyncio
async def test_without_a_file_nothing_is_sent(call: Any) -> None:
    parent = Parent()
    with pytest.raises(ValueError, match="no network to enter"):
        await call(NetworkTarget("test3.shop.web", parent), "tc qdisc show")
    assert parent.sent == []


####################
#  Where each command goes
####################


@pytest.mark.parametrize("call", [exec_read, exec_result])
@pytest.mark.asyncio
async def test_a_command_for_a_container_runs_inside_and_as_root(call: Any) -> None:
    parent = Parent(output="said")
    result = await call(_target(parent), "a && b")
    assert result.output == "said"
    assert parent.sent == [("sudo", f"nsenter --net={FILE} sh -c 'a && b'")]


@pytest.mark.parametrize("call", [exec_read, exec_result])
@pytest.mark.asyncio
async def test_no_command_is_sent_to_an_index_that_is_the_name_of_another_device(call: Any) -> None:
    """``tc`` would take that device. Any other index still works, in the same network."""
    parent = Parent(output="7: if4: <UP> mtu 1500 qlen 1000\\    link/ether 02:00:00:00:00:07")
    target = _target(parent)
    await call(target, "ip -o link show")
    parent.sent.clear()
    with pytest.raises(MisnamedError, match="another interface called 'if4'"):
        await call(target, "tc qdisc show dev if4")
    assert parent.sent == []
    await call(target, "tc qdisc show dev if44")
    assert len(parent.sent) == 1


@pytest.mark.asyncio
async def test_a_session_that_is_root_needs_no_sudo() -> None:
    parent = Parent(current_user="root")
    await exec_read(_target(parent), "a")
    assert parent.sent == [("run", f"nsenter --net={FILE} sh -c a")]


@pytest.mark.parametrize(
    ("call", "how"),
    [
        (exec_read, "exec"),
        (exec_result, "exec"),
        (root_run, "sudo"),
    ],
)
@pytest.mark.asyncio
async def test_any_other_host_gets_its_command_as_it_is(call: Any, how: str) -> None:
    host = Parent()
    await call(host, "a && b")
    assert host.sent == [(how, "a && b")]


def test_timers_are_looked_for_where_the_host_may_leave_them() -> None:
    """One fact says it: the host's own, and for a container's network that of the container."""
    parent = Parent()
    assert has_timers(parent)
    assert not has_timers(replace(parent, _leaves_expiry_timers=False))
    assert not has_timers(_target(parent))
    assert has_timers(replace(_target(parent), _leaves_expiry_timers=True))


@pytest.mark.parametrize("call", [exec_read, exec_result])
@pytest.mark.asyncio
async def test_a_dry_run_reads_nothing(call: Any) -> None:
    parent = Parent()
    with active_context(dry_run=True), pytest.raises(LinkNotMeasuredError):
        await call(_target(parent), "a")
    assert parent.sent == []


####################
#  What the docker host answers
####################

MAY_NOT = r"otto's login on test3 may not run nsenter as root, .* network of test3\.shop\.web: "


@pytest.mark.parametrize("call", [exec_read, exec_result])
@pytest.mark.parametrize(
    ("said", "why"),
    [
        ("sudo: a password is required", MAY_NOT),
        (
            "Sorry, user vagrant is not allowed to execute '/usr/bin/nsenter' as root on test3.",
            MAY_NOT,
        ),
        ("vagrant is not in the sudoers file.", MAY_NOT),
        (f"nsenter: cannot open {FILE}: Permission denied", MAY_NOT),
        ("sudo: nsenter: command not found", "nsenter not found on test3"),
        ("bash: line 1: nsenter: command not found", "nsenter not found on test3"),
        ("sh: nsenter: not found", "nsenter not found on test3"),
    ],
)
@pytest.mark.asyncio
async def test_a_docker_host_that_lets_nobody_in(call: Any, said: str, why: str) -> None:
    with pytest.raises(NetworkNotEnteredError, match=why):
        await call(_target(Parent(retcode=1, output=said)), "a")


@pytest.mark.asyncio
async def test_a_network_that_is_gone_is_the_failure_it_is() -> None:
    parent = Parent(retcode=1, output=f"nsenter: cannot open {FILE}: No such file or directory")
    result = await exec_result(_target(parent), "a")
    assert not result.is_ok
    with pytest.raises(LinkCommandFailedError, match=r"test3\.shop\.web.*No such file") as raised:
        await exec_read(_target(parent), "a")
    assert not isinstance(raised.value, NetworkNotEnteredError)


@pytest.mark.asyncio
async def test_what_a_command_inside_says_is_no_refusal_of_the_docker_host() -> None:
    parent = Parent(retcode=2, output="RTNETLINK answers: Operation not permitted")
    assert (await exec_result(_target(parent), "a")).retcode == 2


@pytest.mark.asyncio
async def test_a_tool_that_is_missing_is_missing_on_the_docker_host() -> None:
    parent = Parent(retcode=127, output="sh: 1: tc: not found")
    with pytest.raises(LinkCommandFailedError, match=r"^tc not found on test3$"):
        await exec_read(_target(parent), "tc qdisc show")


@pytest.mark.asyncio
async def test_a_docker_host_that_does_not_answer() -> None:
    class Gone(Parent):
        async def run(self, cmd: str, sudo: bool = False, **_: object) -> Results:
            raise ConnectionError("no route")

    with pytest.raises(LinkHostUnreachableError, match="test3"):
        await exec_read(_target(Gone()), "tc qdisc show")


####################
#  What the docker host decides, and what a person is told
####################


def test_the_docker_host_says_what_is_possible() -> None:
    target = _target(Parent(netem_capable=False, impairer="other"))
    assert (target.id, target.netem_capable) == ("test3.shop.web", False)
    assert target.impairer == "other"
    bare = NetworkTarget("local.shop.web", object())
    assert (bare.netem_capable, bare.impairer) == (False, None)


def test_what_a_person_runs_enters_the_network_too() -> None:
    parent = Parent()
    command = "tc qdisc show dev if4"
    assert by_hand(parent, command) == f"'sudo {command}' on test3"
    assert by_hand(parent, command, root=False) == f"'{command}' on test3"
    entered = f"'sudo nsenter --net={FILE} {command}' on test3"
    assert by_hand(_target(parent), command) == entered
    assert by_hand(_target(parent), command, root=False) == entered
    assert runner_of(_target(parent)) is parent
    assert runner_of(parent) is parent


def test_the_commands_of_a_host_go_to_its_parent_where_its_fact_says_so() -> None:
    @dataclass
    class Changed:
        id: str
        parent: Any
        _interfaces_changed_from_parent: bool

    parent = Parent()
    assert runner_of(Changed("test3.shop.web", parent, True)) is parent
    alone = Changed("test4", parent, False)
    assert runner_of(alone) is alone
    assert by_hand(alone, "tc qdisc show") == "'sudo tc qdisc show' on test4"


def test_what_a_message_says_to_run_calls_the_interface_as_it_is_called_now() -> None:
    """A container's interface is bound by its index, which it keeps when it gets a new name."""
    port = Selector(port=80, proto="tcp")
    target = NetworkTarget("test1.store.web", SimpleNamespace(id="test1"), FILE, "24f0cc1019d2")
    site = Site("test1.store.web", "eth0", target=TargetId("24f0cc1019d2", FILE, 2))
    change = SiteChange(target, NetEmImpairer(), site, HostOwner(site), port)
    assert " -i eth0 " in repair_command(change, port)
    target.note_listing(link_line(1, "lo") + link_line(2, "lan0") + link_line(3, "eth0"))
    told = [
        repair_command(change, port),
        impair_again(change, ImpairmentParams(delay_ms=50.0), None),
    ]
    assert all(" -i lan0 " in line for line in told), told
    assert not [line for line in told if "eth0" in line], told
