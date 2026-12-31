"""End-to-end: impairing the network of a container on test3.

Each test starts its own ``alpine:3.20`` containers (test3's setup pulls the image,
``images`` of scripts/bed/hosts.json) with the labels that compose gives the containers of a
service, in docker networks of its own. The delay is measured by a ping through the container's
interface, and which way it is on is shown by the counters of the ``netem`` qdiscs, because a
round trip is as slow either way.

Every name carries ``-e2e-`` and a random suffix, so the bed's reap finds what a killed run
leaves.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest

from otto.host.docker_host import DockerContainerHost
from otto.host.host import BaseHost
from otto.link.container import networks_of, target_of
from otto.link.container_sweep import read_containers, repair_containers
from otto.link.hostio import ImpairmentRefusedError, exec_result
from otto.link.probes import parse_ping, ping_command
from otto.link.target import NetworkTarget
from otto.logger.mode import LogMode
from otto.utils import wait_for_async
from tests._fixtures._host_pool import DOCKER_HOST, docker_host_lease
from tests._fixtures.bed_images import ALPINE
from tests._fixtures.fleet import DoubleLab

from ._containers import cleaned_up_by, on_docker_host, remove_each, start_container

pytestmark = [pytest.mark.integration, pytest.mark.xdist_group("docker_e2e")]

DELAY_MS = 100.0
SLOW_ONE_WAY_MS = 75.0
SLOW_BOTH_WAYS_MS = 150.0
"""The least round trip with the delay on one way or on both: three quarters of what was asked,
because this is about which way is slow and not about how exact ``netem`` is."""

PINGS = 5
_TIMEOUT = 60
"""How long one command on test3 may take: a runaway bound, read by no assertion."""


@dataclass
class _Stack:
    """The containers and networks of one test."""

    project: str = field(default_factory=lambda: f"otto-impair-e2e-{uuid.uuid4().hex[:8]}")
    services: list[str] = field(default_factory=list)
    networks: list[str] = field(default_factory=list)

    def name(self, what: str) -> str:
        return f"{self.project}-{what}"

    async def network(self, parent: BaseHost, what: str) -> str:
        """Make a docker network and return its name."""
        self.networks.append(self.name(what))
        await _docker(parent, f"network create {self.name(what)}")
        return self.name(what)

    async def start(
        self, parent: BaseHost, service: str, network: str, options: str = ""
    ) -> DockerContainerHost:
        """Start the container of *service*, labelled as compose does, and return its host."""
        self.services.append(service)
        label = "--label com.docker.compose"
        labels = f"{label}.project={self.project} {label}.service={service} {label}.oneoff=False"
        await start_container(
            parent,
            ALPINE,
            self.name(service),
            options=f"{labels} --network {network} {options}".rstrip(),
        )
        return DockerContainerHost(
            parent=parent,  # type: ignore[arg-type]
            container_id=self.name(service),
            project="project1",
            service=service,
            compose_project=self.project,
            log=LogMode.QUIET,
        )

    async def remove(self, parent: BaseHost) -> None:
        """Remove all of it, each thing whatever another's removal did."""
        failed = await remove_each(parent, [self.name(service) for service in self.services])
        for network in self.networks:
            result = await parent.exec(f"docker network rm {network}", timeout=_TIMEOUT)
            if not result.is_ok and "not found" not in result.output.lower():
                failed[network] = result.output
        assert not failed, failed


async def _docker(parent: BaseHost, words: str) -> str:
    result = await parent.exec(f"docker {words}", timeout=_TIMEOUT)
    assert result.is_ok, f"docker {words}: {result.output}"
    return result.output


@pytest.fixture
def on_stack() -> Iterator[Callable[[Callable[[BaseHost, _Stack], Awaitable[None]]], None]]:
    """Lease test3, and yield what runs a test's body there; remove all it started afterwards."""
    stack = _Stack()

    def run(body: Callable[[BaseHost, _Stack], Awaitable[None]]) -> None:
        asyncio.run(on_docker_host(lambda parent: body(parent, stack)))

    with docker_host_lease(), cleaned_up_by(lambda: asyncio.run(on_docker_host(stack.remove))):
        yield run


async def _address(host: DockerContainerHost, network: str) -> str:
    shown = await _docker(
        host.parent,
        f"inspect -f '{{{{(index .NetworkSettings.Networks \"{network}\").IPAddress}}}}' "
        f"{host.container_id}",
    )
    return shown.strip()


async def _rtt(sender: Any, address: str) -> float:
    """Return the median round trip from *sender* to *address*, in milliseconds."""
    command = ping_command(address, count=PINGS, interval=0.2)
    shown = await sender.exec(command, timeout=_TIMEOUT)
    stats = parse_ping(shown.output)
    assert stats is not None, shown.output
    assert len(stats.rtts) == PINGS, shown.output
    return sorted(stats.rtts)[PINGS // 2]


async def _inside(host: DockerContainerHost) -> NetworkTarget:
    [network] = await networks_of(host)
    return target_of(host).bound(network.network_file, network.container_id)


async def _delayed_packets(host: DockerContainerHost) -> dict[str, int]:
    """Return, for each interface in *host* with a ``netem``, how many packets that has sent on."""
    shown = (await exec_result(await _inside(host), "tc -s qdisc show")).output
    found = re.finditer(r"qdisc netem \S+ dev (\S+) .*\n\s*Sent \d+ bytes (\d+) pkt", shown)
    return {match[1]: int(match[2]) for match in found}


def test_only_this_container_is_slow_and_each_way_is_its_own(on_stack) -> None:
    async def body(parent: BaseHost, stack: _Stack) -> None:
        front = await stack.network(parent, "front")
        web = await stack.start(parent, "web", front)
        other = await stack.start(parent, "other", front)
        there, beside = await _address(web, front), await _address(other, front)

        await web.impair(delay=DELAY_MS, direction="out")
        assert await _rtt(other, there) >= SLOW_ONE_WAY_MS
        assert await _rtt(parent, beside) < DELAY_MS / 2
        sent = await _delayed_packets(web)
        assert list(sent) == ["eth0"]
        assert sent["eth0"] >= PINGS

        await web.repair()
        await web.impair(delay=DELAY_MS, direction="in")
        assert await _rtt(other, there) >= SLOW_ONE_WAY_MS
        [(device, received)] = (await _delayed_packets(web)).items()
        assert device.startswith("ottoifb")
        assert received >= PINGS

        await web.impair(delay=DELAY_MS)
        assert await _rtt(other, there) >= SLOW_BOTH_WAYS_MS
        assert await _rtt(web, beside) >= SLOW_BOTH_WAYS_MS
        await web.repair()
        assert await _rtt(other, there) < DELAY_MS / 2
        assert await _delayed_packets(web) == {}

    on_stack(body)


def test_a_container_in_two_networks(on_stack) -> None:
    async def body(parent: BaseHost, stack: _Stack) -> None:
        front, back = [await stack.network(parent, what) for what in ("front", "back")]
        web = await stack.start(parent, "web", front)
        await _docker(parent, f"network connect {back} {stack.name('web')}")
        with pytest.raises(ImpairmentRefusedError, match="name one with -i"):
            await web.impair(delay=DELAY_MS)
        report = await web.impair(delay=DELAY_MS, interface=back)
        assert {entry.netdev for entry in report.applied} == {"eth1"}
        assert await _rtt(parent, await _address(web, back)) >= SLOW_BOTH_WAYS_MS
        assert await _rtt(parent, await _address(web, front)) < DELAY_MS / 2
        assert (await web.impairments(interface=front)).entries == ()

    on_stack(body)


def test_an_expiry_is_refused_and_nothing_is_changed(on_stack) -> None:
    async def body(parent: BaseHost, stack: _Stack) -> None:
        front = await stack.network(parent, "front")
        web = await stack.start(parent, "web", front)
        with pytest.raises(ImpairmentRefusedError, match="keeps no expire timer"):
            await web.impair(delay=DELAY_MS, expire=5)
        assert await _delayed_packets(web) == {}

    on_stack(body)


def test_a_port_is_the_one_inside_the_container(on_stack) -> None:
    """The published port is another one. All that is sent to port 80 is dropped."""

    async def body(parent: BaseHost, stack: _Stack) -> None:
        front = await stack.network(parent, "front")
        web = await stack.start(parent, "web", front, "-p 127.0.0.1::80")
        shown = await _docker(parent, f"port {stack.name('web')} 80/tcp")
        published = shown.strip().splitlines()[0].rpartition(":")[2]
        assert published != "80"
        # The BusyBox of the image has an ``nc`` with ``-lk`` and ``-e``; others may lack them.
        serve = "nohup nc -lk -p 80 -e echo served >/dev/null 2>&1 </dev/null &"
        assert (await web.exec(serve, timeout=_TIMEOUT)).is_ok
        fetch = f"timeout 5 bash -c 'cat </dev/tcp/127.0.0.1/{published}'"

        async def served() -> bool:
            return "served" in (await parent.exec(fetch, timeout=_TIMEOUT)).output

        await wait_for_async(
            served, timeout=_TIMEOUT, interval=0.5, on_timeout="the server does not answer"
        )
        await web.impair(loss=100, port=published, proto="tcp", direction="in")
        assert await served()
        await web.impair(loss=100, port="80", proto="tcp", direction="in")
        assert not await served()
        await web.repair()
        assert await served()

    on_stack(body)


@pytest.mark.parametrize("lose", ["restart", "reconnect"])
def test_a_new_network_in_a_block_has_no_impairment(on_stack, lose: str) -> None:
    async def body(parent: BaseHost, stack: _Stack) -> None:
        front = await stack.network(parent, "front")
        web = await stack.start(parent, "web", front)
        name = stack.name("web")
        async with web.impaired(delay=DELAY_MS):
            assert await _rtt(parent, await _address(web, front)) >= SLOW_BOTH_WAYS_MS
            if lose == "restart":
                await _docker(parent, f"restart -t 0 {name}")
            else:
                await _docker(parent, f"network disconnect {front} {name}")
                await _docker(parent, f"network connect {front} {name}")
        assert await _rtt(parent, await _address(web, front)) < DELAY_MS / 2
        await web.repair()
        assert (await web.impairments()).entries == ()

    on_stack(body)


def test_the_listing_and_the_sweep(on_stack) -> None:
    async def body(parent: BaseHost, stack: _Stack) -> None:
        front = await stack.network(parent, "front")
        web = await stack.start(parent, "web", front)
        gone = await stack.start(parent, "gone", front)
        lab = DoubleLab({host.id: host for host in (parent, web, gone)})
        for host in (web, gone):
            await host.impair(delay=DELAY_MS)
        await _docker(parent, f"stop -t 0 {stack.name('gone')}")

        found = {(one.host_id, one.netdev, one.dirty) for one in await read_containers(lab)}
        assert (web.id, "eth0", True) in found
        assert gone.id not in {host_id for host_id, _netdev, _dirty in found}

        swept = await repair_containers(lab)
        assert not swept.failures
        assert f"{web.id}/eth0" in swept.cleared
        assert not [one for one in swept.cleared if one.startswith(gone.id)]
        assert await _delayed_packets(web) == {}
        shown = await _docker(parent, f"inspect -f '{{{{.State.Running}}}}' {stack.name('gone')}")
        assert shown.strip() == "false", "a sweep starts no container"

    on_stack(body)


def test_the_network_of_the_docker_host_is_refused(on_stack) -> None:
    async def body(parent: BaseHost, stack: _Stack) -> None:
        web = await stack.start(parent, "web", "host")
        with pytest.raises(ImpairmentRefusedError, match=f"use 'otto host {DOCKER_HOST} impair'"):
            await web.impair(delay=DELAY_MS)

    on_stack(body)
