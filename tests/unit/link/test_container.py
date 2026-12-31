"""Which network a container has, which of its interfaces is meant, and if it is still there."""

import json
import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from otto.host.docker_host import DockerContainerHost, compose_container_probe
from otto.link.container import (
    ComposeService,
    ContainerNetwork,
    NetworkOwner,
    Presence,
    Whose,
    ensure_has_interface,
    ensure_no_index_names,
    ensure_one_container,
    ensure_own_network,
    interface_named,
    is_its_own,
    networks_of,
    presence,
    read_networks,
    service_of,
    target_of,
)
from otto.link.hostio import (
    ImpairmentRefusedError,
    LinkCommandFailedError,
    LinkHostUnreachableError,
    exec_read,
    root_run,
)
from otto.link.manage import (
    impair_link,
    read_link_state,
    read_link_states,
    repair_link,
    unaccounted_sites,
)
from otto.link.model import Link, LinkEndpoint
from otto.link.netem import NetEmImpairer
from otto.link.params import ImpairmentParams
from otto.link.placement import parse_ip_link
from otto.link.rollback import ends_timers
from otto.link.site import Site, SiteOwner, TargetId
from otto.link.sitecore import SiteChange
from otto.link.target import by_hand, changed_from_parent
from otto.result import CommandResult, Results, Status
from tests._fixtures.fleet import DoubleLab
from tests._fixtures.ip_link import LINK_LO, link_line

from ._timer_host import install_clock, never_whole

# What Docker 29.1.3 printed of real containers.
ONE = (
    '{"id":"453e8ce46485b1e81e6da67cf50c78683fade15ad31f23ab00d595dfff08a6fa","running":true,'
    '"project":"shop","service":"web","mode":"ottobuild-front",'
    '"file":"/var/run/docker/netns/7282e698a223",'
    '"networks":{"ottobuild-front":"46:30:92:04:21:c2","":""}}'
)
TWO = (
    '{"id":"24f0cc1019d2684cf28eef21e63ca565b0d5eec1291358433cf6d86c6e56ab9e","running":true,'
    '"project":"shop","service":"two","mode":"ottobuild-front",'
    '"file":"/var/run/docker/netns/f8ca6c2b9469",'
    '"networks":{"ottobuild-back":"1e:ea:2e:e0:0c:59","ottobuild-front":"6e:cc:70:0a:9c:53","":""}}'
)
HOST = (
    '{"id":"4a644d19f57c4e95f5c23e4def5b3d50d4fc530edddf54a7cdbe5104c5324860","running":true,'
    '"project":"shop","service":"hosty","mode":"host","file":"/var/run/docker/netns/default",'
    '"networks":{"host":"","":""}}'
)
JOINED = (
    '{"id":"82f41edcd39d5c6a7bfd8f194ba1cb69b27418963850dffadefd0959ca044181","running":true,'
    '"project":"shop","service":"side",'
    '"mode":"container:453e8ce46485b1e81e6da67cf50c78683fade15ad31f23ab00d595dfff08a6fa",'
    '"file":"","networks":{"":""}}'
)
NONE = (
    '{"id":"564339a9b14c5988d108a5fd9d00b653761ca68465711484a2699eb27cea94ff","running":true,'
    '"project":"shop","service":"alone","mode":"none",'
    '"file":"/var/run/docker/netns/53107ad85fc2","networks":{"none":"","":""}}'
)
STOPPED = (
    '{"id":"458f0f2a91fdd4879febdc4f08425b646000c4fe6b147f90fd62fca068617ec7","running":false,'
    '"project":"shop","service":"down","mode":"ottobuild-front","file":"",'
    '"networks":{"ottobuild-front":"","":""}}'
)
PAUSED = (
    '{"id":"d425516e372009290e6a8601c27f114e69768ae565fc398f7666590c2230f913","running":true,'
    '"project":"shop","service":"nap","mode":"ottobuild-front",'
    '"file":"/var/run/docker/netns/d5d00c77c11f",'
    '"networks":{"ottobuild-front":"aa:64:f7:be:51:41","":""}}'
)
NO_SUCH = "Error response from daemon: No such container: 453e8ce46485"
LINKS_TWO = (
    LINK_LO
    + "2: eth0@if9351: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc noqueue state UP mode "
    "DEFAULT group default \\    link/ether 6e:cc:70:0a:9c:53 brd ff:ff:ff:ff:ff:ff "
    "link-netnsid 0\n"
    "3: eth1@if9352: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc noqueue state UP mode "
    "DEFAULT group default \\    link/ether 1e:ea:2e:e0:0c:59 brd ff:ff:ff:ff:ff:ff "
    "link-netnsid 0\n"
)


class Parent:
    """A docker host whose answers are given, one for each command it is sent."""

    id = "test3"
    current_user = "vagrant"
    netem_capable = True

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.sent: list[str] = []

    def _next(self, cmd: str) -> CommandResult:
        self.sent.append(cmd)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        output, retcode = answer if isinstance(answer, tuple) else (answer, 0)
        status = Status.Failed if retcode else Status.Success
        return CommandResult(status=status, output=output, command=cmd, retcode=retcode)

    async def exec(self, cmd: str, timeout: float | None = None, **_: object) -> CommandResult:
        return self._next(cmd)

    async def run(self, cmd: str, sudo: bool = False, **_: object) -> Results:
        return Results.collect(items=[self._next(cmd)])


def _host(*answers: Any, service: str = "web") -> DockerContainerHost:
    return DockerContainerHost(
        parent=Parent(*answers),  # ty: ignore[invalid-argument-type]
        container_id="an-id-from-before",
        project="store",
        service=service,
        compose_project="shop",
    )


def _network(line: str) -> ContainerNetwork:
    said = json.loads(line)
    return ContainerNetwork(
        container_id=said["id"],
        network_file=said["file"],
        mode=said["mode"],
        interfaces={
            name: mac for name, mac in said["networks"].items() if name not in ("", "host", "none")
        },
    )


####################
#  Asking docker
####################


@pytest.mark.parametrize("line", [ONE, TWO, HOST, JOINED, NONE, PAUSED])
@pytest.mark.asyncio
async def test_what_docker_reports_of_a_container_that_runs(line: str) -> None:
    host = _host(line, service=json.loads(line)["service"])
    assert await networks_of(host) == [_network(line)]


@pytest.mark.asyncio
async def test_one_command_for_one_container_and_not_the_id_from_before() -> None:
    host = _host(ONE)
    await networks_of(host)
    [sent] = host.parent.sent  # ty: ignore[unresolved-attribute]
    assert sent.startswith(f"ids=$({compose_container_probe('shop', 'web')}) && ")
    assert "an-id-from-before" not in sent
    assert "docker inspect --type container" in sent


@pytest.mark.asyncio
async def test_the_command_is_shell_text_that_lists_and_then_describes(tmp_path: Path) -> None:
    """Run by a real shell, with a docker that says what it was asked."""
    docker = tmp_path / "docker"
    docker.write_text(
        '#!/bin/sh\nif [ "$1" = ps ]; then echo "$LISTED"; else shift 5; echo "inspected $*"; fi\n'
    )
    docker.chmod(0o755)
    host = _host("")
    await networks_of(host)
    [sent] = host.parent.sent  # ty: ignore[unresolved-attribute]

    def printed(listed: str) -> str:
        env = {"PATH": f"{tmp_path}:/usr/bin:/bin", "LISTED": listed}
        return subprocess.run(
            ["sh", "-c", sent], env=env, capture_output=True, text=True, check=True
        ).stdout

    assert printed("one\ntwo") == "inspected one two\n"
    assert printed("") == ""


@pytest.mark.asyncio
async def test_a_service_that_does_not_run_has_none() -> None:
    assert await networks_of(_host("")) == []
    assert await networks_of(_host(STOPPED, service="down")) == []
    assert await networks_of(_host((NO_SUCH, 1))) == []


@pytest.mark.asyncio
async def test_the_replicas_of_a_service_come_in_one_order() -> None:
    second = ONE.replace("453e8ce4", "123e8ce4").replace("7282e698a223", "aaaa")
    found = await networks_of(_host(f"{ONE}\n{second}"))
    assert found == [_network(second), _network(ONE)]


@pytest.mark.asyncio
async def test_all_services_of_a_docker_host_take_one_command() -> None:
    parent = Parent(f"{TWO}\n{ONE}\n{HOST}\n{STOPPED}")
    web, two, down = (ComposeService("shop", name) for name in ("web", "two", "down"))
    found = await read_networks(parent, [web, two, down])
    assert found == {web: [_network(ONE)], two: [_network(TWO)], down: []}
    [sent] = parent.sent
    assert "label=com.docker.compose.oneoff=False" in sent


@pytest.mark.asyncio
async def test_without_a_service_docker_is_not_asked() -> None:
    parent = Parent()
    assert await read_networks(parent, []) == {}
    assert parent.sent == []


@pytest.mark.parametrize(
    "answer",
    [
        ("Cannot connect to the Docker daemon at unix:///var/run/docker.sock.", 1),
        ("bash: docker: command not found", 127),
        ONE[:-20],
        '{"id": 3}',
        "{}",
        (f"{ONE}\n{NO_SUCH}\npermission denied", 1),
        ("", 1),
    ],
)
@pytest.mark.asyncio
async def test_docker_that_cannot_say_is_no_container_that_does_not_run(answer: Any) -> None:
    with pytest.raises(LinkCommandFailedError, match="docker on test3"):
        await networks_of(_host(answer))


@pytest.mark.asyncio
async def test_a_docker_host_that_does_not_answer() -> None:
    with pytest.raises(LinkHostUnreachableError, match="test3"):
        await networks_of(_host(ConnectionError("no route")))


@pytest.mark.asyncio
async def test_a_container_that_went_away_while_docker_was_asked() -> None:
    assert await networks_of(_host((f"{ONE}\n{NO_SUCH}", 1))) == [_network(ONE)]


@pytest.mark.asyncio
async def test_a_warning_of_docker_is_no_container() -> None:
    assert await networks_of(_host(f"WARNING: no config\n{ONE}")) == [_network(ONE)]


####################
#  Refusals
####################


@pytest.mark.parametrize(
    ("line", "why"),
    [
        (HOST, r"network of its docker host 'test3'.*use 'otto host test3 repair' instead"),
        (JOINED, r"in the network of container 453e8ce46485.*run 'repair' on that container "),
        (STOPPED, r"is not running.*otto docker compose up store"),
    ],
    ids=["host", "joined", "no network now"],
)
def test_a_network_that_is_not_the_containers(line: str, why: str) -> None:
    with pytest.raises(ImpairmentRefusedError, match=why):
        ensure_own_network(_host(), [_network(line)], "repair")


@pytest.mark.parametrize(
    ("line", "said"),
    [
        (HOST, "use 'otto host test3 impairments' instead"),
        (JOINED, "run 'impairments' on that container instead"),
    ],
    ids=["host", "joined"],
)
def test_the_listing_is_refused_with_a_command_that_exists(line: str, said: str) -> None:
    with pytest.raises(ImpairmentRefusedError) as raised:
        ensure_own_network(_host(), [_network(line)], "impairments")
    assert said in str(raised.value)


@pytest.mark.parametrize("line", [HOST, JOINED, STOPPED, ONE, TWO, NONE, PAUSED])
def test_a_change_and_the_sweep_decide_alike_whose_network_it_is(line: str) -> None:
    """The sweep repairs only the networks that :func:`ensure_own_network` lets be changed."""
    network = _network(line)
    try:
        ensure_own_network(_host(), [network], "repair")
    except ImpairmentRefusedError:
        refused = True
    else:
        refused = False
    assert is_its_own(network) is not refused


@pytest.mark.parametrize(
    ("mode", "owner"),
    [
        ("host", NetworkOwner(Whose.DOCKER_HOST)),
        ("container:abc123", NetworkOwner(Whose.ANOTHER_CONTAINER, "abc123")),
        ("none", NetworkOwner(Whose.ITS_OWN)),
        ("shop_front", NetworkOwner(Whose.ITS_OWN)),
        ("container-net", NetworkOwner(Whose.ITS_OWN)),
    ],
)
def test_whose_network_it_is(mode: str, owner: NetworkOwner) -> None:
    assert ContainerNetwork(container_id="c1", network_file="/f", mode=mode).owner == owner


def test_a_container_that_does_not_run() -> None:
    with pytest.raises(ImpairmentRefusedError, match=r"'test3\.store\.web' is not running"):
        ensure_own_network(_host(), [], "impair")


def test_what_has_its_own_network_is_not_refused() -> None:
    for line in (ONE, TWO, NONE, PAUSED):
        ensure_own_network(_host(), [_network(line)], "impair")


def test_replicas_and_no_docker_network_are_only_refused_where_one_interface_is_meant() -> None:
    both = [_network(ONE), _network(TWO)]
    ensure_own_network(_host(), both, "repair")
    with pytest.raises(ImpairmentRefusedError, match=r"2 replicas \(453e8ce46485, 24f0cc1019d2\)"):
        ensure_one_container(_host(), both)
    assert ensure_one_container(_host(), both[:1]) == both[0]
    with pytest.raises(ImpairmentRefusedError, match="is in no docker network"):
        ensure_has_interface(_host(), _network(NONE))
    ensure_has_interface(_host(), both[0])


####################
#  Which interface
####################


def _named(name: str | None, line: str = TWO, links: str = LINKS_TWO) -> str:
    return interface_named("c", name, _network(line), parse_ip_link(links, strict=True))


def test_a_docker_network_or_an_interface() -> None:
    assert _named("ottobuild-back") == "eth1"
    assert _named("ottobuild-front") == "eth0"
    assert _named("eth1") == "eth1"
    assert _named("eth7") == "eth7"
    assert _named("ottobuild-front", TWO.replace("6e:cc", "6E:CC")) == "eth0"


def test_without_a_name_it_is_the_only_docker_network() -> None:
    only = ONE.replace("46:30:92:04:21:c2", "1e:ea:2e:e0:0c:59")
    assert _named(None, only) == "eth1"
    with pytest.raises(ImpairmentRefusedError, match="ottobuild-back, ottobuild-front; name one"):
        _named(None)


@pytest.mark.parametrize("address", ["46:30:92:04:21:c2", ""])
def test_an_address_that_no_interface_has(address: str) -> None:
    with pytest.raises(LinkCommandFailedError, match=r"'ottobuild-front'.*none has it"):
        _named(None, ONE.replace("46:30:92:04:21:c2", address))


def test_an_address_that_two_interfaces_have() -> None:
    twice = LINKS_TWO + link_line(4, "vlan1", address="6e:cc:70:0a:9c:53")
    with pytest.raises(LinkCommandFailedError, match="2 interfaces have it: eth0, vlan1"):
        _named("ottobuild-front", links=twice)


def test_a_name_for_a_network_and_for_another_interface() -> None:
    called = TWO.replace("ottobuild-front", "eth1")
    with pytest.raises(ImpairmentRefusedError, match="with -i eth0"):
        _named("eth1", called)
    assert _named("eth0", TWO.replace("ottobuild-front", "eth0")) == "eth0"


@pytest.mark.parametrize("name", ["if4", "if12"])
def test_a_device_that_tc_would_take_for_an_index(name: str) -> None:
    for links in (
        LINKS_TWO + link_line(9, name),
        LINKS_TWO + link_line(9, "x").rstrip("\n") + f"\\    altname {name}\n",
    ):
        with pytest.raises(ImpairmentRefusedError, match=f"interface called '{name}'"):
            ensure_no_index_names("c", parse_ip_link(links, strict=True))


def test_other_names_are_no_index() -> None:
    links = LINKS_TWO + link_line(9, "if4x") + link_line(10, "ottoifb4") + link_line(11, "if")
    ensure_no_index_names("c", parse_ip_link(links, strict=True))


####################
#  Whether it is still there
####################

BOUND = TargetId(json.loads(TWO)["id"], json.loads(TWO)["file"], 3)
WHOLE = f"{LINKS_TWO}listed all\n"


async def _present(*answers: Any) -> tuple[Presence, list[str]]:
    host = _host(*answers)
    target = target_of(host).bound(BOUND.network_file, BOUND.container_id)
    return await presence(target, BOUND.index), host.parent.sent  # ty: ignore[unresolved-attribute]


@pytest.mark.asyncio
async def test_the_index_in_the_same_network_is_there() -> None:
    there, sent = await _present(TWO, WHOLE)
    assert there is Presence.THERE
    assert sent[0].endswith(f" {BOUND.container_id}")
    assert shlex.split(sent[1])[:4] == ["nsenter", f"--net={BOUND.network_file}", "sh", "-c"]


@pytest.mark.parametrize(
    "answers",
    [
        [(f"Error response from daemon: No such container: {BOUND.container_id}", 1)],
        [TWO.replace("true", "false")],
        [TWO.replace("f8ca6c2b9469", "000000000000")],
        [TWO, WHOLE.replace("\n3: ", "\n7: ")],
    ],
    ids=["no container", "stopped", "another network", "another index"],
)
@pytest.mark.asyncio
async def test_gone_is_what_was_confirmed(answers: list[Any]) -> None:
    assert (await _present(*answers))[0] is Presence.GONE


@pytest.mark.parametrize(
    "answers",
    [
        [("Cannot connect to the Docker daemon", 1)],
        [ConnectionError("no route")],
        [""],
        [TWO, LINKS_TWO],
        [TWO, LINK_LO],
        [TWO, ("nsenter: cannot open: No such file or directory", 1)],
        [TWO, ""],
        [(NO_SUCH, 1)],
        [ONE],
        [f"{TWO}\n{TWO.replace('true', 'false')}"],
        [TWO.replace("true", '"false"')],
        [TWO.replace("true", "null")],
        [TWO.replace("true", "0")],
        [TWO.replace('"file":"/var/run/docker/netns/f8ca6c2b9469"', '"file":7')],
        [TWO.replace("/var/run/docker/netns/f8ca6c2b9469", "")],
        [TWO.replace('"mode":"ottobuild-front"', '"mode":["x"]')],
        [TWO.replace('"1e:ea:2e:e0:0c:59"', "5")],
        [TWO, WHOLE.replace("\n3: ", "\n3x: ")],
        [TWO, WHOLE.replace("\n3: eth1@if9352: ", "\neth1@if9352: ")],
        [TWO, f"{LINK_LO}3: eth1\nlisted all\n"],
        [TWO, f"{LINK_LO}something else\nlisted all\n"],
    ],
    ids=[
        "docker",
        "no answer",
        "silence",
        "cut after",
        "cut",
        "no entry",
        "empty",
        "no other container",
        "another container",
        "two answers",
        "running is a text",
        "running is null",
        "running is a number",
        "the file is a number",
        "running without a file",
        "the mode is a list",
        "an address is a number",
        "an index is no number",
        "a line without an index",
        "a line that was cut off",
        "a line of something else",
    ],
)
@pytest.mark.asyncio
async def test_anything_else_is_not_known(answers: list[Any]) -> None:
    assert (await _present(*answers))[0] is Presence.UNKNOWN


@pytest.mark.asyncio
async def test_an_interrupted_listing_is_asked_for_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """The index is there once the listing is whole, and is not known if it never is."""
    install_clock(monkeypatch)
    cut = f"{LINK_LO}Dump was interrupted\nlisted all\n"
    there, sent = await _present(TWO, cut, cut, WHOLE)
    assert (there, len(sent)) == (Presence.THERE, 4)
    never_whole(monkeypatch)
    there, sent = await _present(TWO, cut)
    assert (there, len(sent)) == (Presence.UNKNOWN, 2)


def test_a_container_is_told_from_any_other_host() -> None:
    host = _host()
    assert changed_from_parent(host)
    assert not changed_from_parent(host.parent)
    assert service_of(host) == ("shop", "web")
    target = target_of(host)
    assert (target.id, target.parent, target.network_file) == ("test3.store.web", host.parent, "")


####################
#  The container itself, and not its network
####################


def _itself(monkeypatch: pytest.MonkeyPatch, *said: str) -> tuple[DockerContainerHost, list[Any]]:
    """Return a container whose own ``exec`` and ``run`` answer *said*, and what they were given."""
    host, sent, answers = _host(), [], iter(said)

    def result(cmd: str) -> CommandResult:
        return CommandResult(command=cmd, output=next(answers, ""), status=Status.Success)

    async def execute(self: object, cmd: str, **_kw: object) -> CommandResult:
        sent.append((cmd, "exec"))
        return result(cmd)

    async def run(self: object, cmd: str, *, sudo: bool = False, **_kw: object) -> Results:
        sent.append((cmd, sudo))
        return Results.collect(items=[result(cmd)])

    monkeypatch.setattr(DockerContainerHost, "exec", execute)
    monkeypatch.setattr(DockerContainerHost, "run", run)
    return host, sent


@pytest.mark.parametrize("user", ["app", "root"])
@pytest.mark.asyncio
async def test_a_command_for_the_container_itself_runs_in_it_elevated_as_on_any_host(
    monkeypatch: pytest.MonkeyPatch, user: str
) -> None:
    """Only a target enters a network from the docker host. An expire timer of a container is one
    of its own processes."""
    host, sent = _itself(monkeypatch, "", "PID")
    monkeypatch.setattr(DockerContainerHost, "current_user", user)
    assert (await root_run(host, "kill -STOP 7")).is_ok
    assert (await exec_read(host, "ps")).output == "PID"
    assert sent == [("kill -STOP 7", user != "root"), ("ps", "exec")]
    assert host.parent.sent == []  # ty: ignore[unresolved-attribute]
    assert by_hand(host, "tc qdisc show") == f"'sudo tc qdisc show' on {host.id}"


def _wire_from(host: Any, interface: str | None) -> tuple[DoubleLab, Link]:
    """Return a lab whose one link ends at *host*, which is marked itself, and that link."""
    host.netem_capable = True
    far = SimpleNamespace(id="far", netem_capable=False)
    link = Link(
        a=LinkEndpoint(host=host.id, ip="172.17.0.2", interface=interface),
        b=LinkEndpoint(host="far", ip="10.0.0.9"),
        name="wire",
    )
    return DoubleLab(hosts={host.id: host, "far": far}, links=[link]), link


@pytest.mark.parametrize("interface", [None, "eth0"])
@pytest.mark.parametrize("verb", ["impair", "repair"])
@pytest.mark.asyncio
async def test_a_link_that_ends_at_a_container_is_refused_with_a_reason(
    monkeypatch: pytest.MonkeyPatch, verb: str, interface: str | None
) -> None:
    """A program can mark the container itself. It still has no impairer of its own."""
    host, _sent = _itself(monkeypatch, *["10.0.0.9 dev eth0 src 172.17.0.2"] * 4)
    lab, _link = _wire_from(host, interface)
    if verb == "impair":
        call = impair_link(lab, ident="wire", params=ImpairmentParams(delay_ms=10.0))
    else:
        call = repair_link(lab, ident="wire")
    with pytest.raises(ImpairmentRefusedError, match="has no impairer support"):
        await call


@pytest.mark.parametrize("interface", [None, "eth0"])
@pytest.mark.asyncio
async def test_the_listing_says_of_such_a_link_what_it_says_for_any_host_without_an_impairer(
    monkeypatch: pytest.MonkeyPatch, interface: str | None
) -> None:
    host, _sent = _itself(monkeypatch, *["10.0.0.9 dev eth0 src 172.17.0.2"] * 8)
    host.parent.netem_capable = False  # so that no network of a container is looked into
    plain = Parent(*["10.0.0.9 dev eth0 src 172.17.0.2"] * 8)
    plain.id = host.id
    told = []
    for end in (host, plain):
        lab, link = _wire_from(end, interface)
        [state] = await read_link_states(lab)
        assert await unaccounted_sites(lab, [state]) == []
        one = await read_link_state(lab, link)
        told.append([(s.by_direction, s.impairable, s.refusal, s.unresolved) for s in (state, one)])
    assert told[0] == told[1]
    assert "has no impairer support" in str(told[0])


def test_a_kill_by_hand_is_said_to_run_where_otto_would_send_it() -> None:
    """The timers of a container are in it, and those of a target are its docker host's."""

    class Unlisted(NetEmImpairer):
        supports_host_scan = False

    host = _host()
    site = Site(host.id, "eth0")
    owner = SiteOwner("wire", None, "", finds_timers=False)

    def said(for_: Any) -> str:
        return ends_timers(SiteChange(for_, Unlisted(), site, owner, None), [70])

    assert said(host) == f"'sudo kill -KILL -- -70' on {host.id} ends that"
    assert said(target_of(host)) == "'sudo kill -KILL -- -70' on test3 ends that"
