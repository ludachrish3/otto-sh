"""``reach_path``: a host's place on the way out from otto, or why it has none.

Every lab here is hand-built; nothing is contacted. The failures are records,
and the dial walk raises exceptions carrying the same records, so the graph and
a real dial say the same thing.
"""

import pytest

from otto.host.docker_host import DockerContainerHost
from otto.host.element import Element
from otto.host.errors import ConsoleError, HopCycleError, ReachFailure, UnknownHopError
from otto.host.local_host import LocalHost
from otto.host.login_proxy import Cred
from otto.host.options import ConsoleOptions
from otto.host.overview import reach_path
from otto.host.unix_host import UnixHost
from otto.labs.loader import Lab
from otto.logger.mode import LogMode


def _unix(name: str, ip: str, **extra) -> UnixHost:
    return UnixHost(
        ip=ip,
        element=Element(name=name),
        creds=[Cred(login="user", password="pass")],
        log=LogMode.QUIET,
        **extra,
    )


def _console(name: str, ip: str, **opts) -> UnixHost:
    return _unix(
        name, ip, valid_terms=["console"], term="console", console_options=ConsoleOptions(**opts)
    )


def _container(parent, service: str) -> DockerContainerHost:
    return DockerContainerHost(
        parent=parent,
        container_id=f"cid-{service}",
        project="r1",
        service=service,
        compose_project="otto-r1",
    )


def _lab(*hosts) -> Lab:
    lab = Lab(name="reach")
    for host in hosts:
        lab.add_host(host)
    return lab


def _cycle_lab() -> tuple[UnixHost, UnixHost]:
    a = _unix("hosta", "10.0.0.1", hop="hostb")
    b = _unix("hostb", "10.0.0.2", hop="hosta")
    _lab(a, b)
    return a, b


def test_reach_ssh_host_without_hop_is_itself():
    target = _unix("target", "10.0.0.2")
    _lab(target)
    assert reach_path(target) == ["target"]


def test_reach_two_hop_chain_in_order():
    a = _unix("a", "10.0.0.1")
    b = _unix("b", "10.0.0.2", hop="a")
    c = _unix("c", "10.0.0.3", hop="b")
    _lab(a, b, c)
    assert reach_path(c) == ["a", "b", "c"]


def test_reach_ssh_host_not_duplicated():
    """An ssh host's own dial already ends with it: it is not appended twice."""
    b = _unix("b", "10.0.0.2")
    c = _unix("c", "10.0.0.3", hop="b")
    _lab(b, c)
    path = reach_path(c)
    assert path == ["b", "c"]
    assert path.count("c") == 1


def test_reach_console_ssh_host_sits_under_server():
    jump = _unix("jump", "10.0.0.1")
    server = _unix("server", "10.0.0.2", hop="jump")
    dev = _console("dev", "10.0.0.3", server="server", port=4001, dial="ssh")
    _lab(jump, server, dev)
    assert reach_path(dev) == ["jump", "server", "dev"]


def test_reach_container_appends_to_parent():
    jump = _unix("jump", "10.0.0.1")
    parent = _unix("dockerhost", "10.0.0.2", hop="jump")
    ctr = _container(parent, "web")
    lab = _lab(jump, parent)
    lab.add_host(ctr)
    assert reach_path(ctr) == ["jump", "dockerhost", ctr.id]


def test_reach_container_on_local_sits_under_the_root():
    local = LocalHost()
    ctr = _container(local, "web")
    _lab(local, ctr)
    assert reach_path(ctr) == [ctr.id]


def test_reach_builtin_local_is_empty():
    local = LocalHost()
    _lab(local)
    assert reach_path(local) == []


def test_reach_cycle_returns_hop_cycle_failure():
    a, _ = _cycle_lab()
    # The walk from hosta meets hostb, then hosta, then hostb again.
    assert reach_path(a) == ReachFailure("hop_cycle", ("hostb", "hosta"))


def test_reach_unknown_hop_returns_unknown_hop_failure():
    target = _unix("target", "10.0.0.2", hop="ghost")
    _lab(target)
    assert reach_path(target) == ReachFailure("unknown_hop", ("ghost",))


def test_reach_console_naming_self_returns_console_self_failure():
    dev = _console("dev", "10.0.0.3", server="dev", port=4001)
    _lab(dev)
    assert reach_path(dev) == ReachFailure("console_self", ("dev",))


def test_reach_console_server_not_in_lab_returns_unknown_hop_failure():
    dev = _console("dev", "10.0.0.3", server="ghost", port=4001)
    _lab(dev)
    assert reach_path(dev) == ReachFailure("unknown_hop", ("ghost",))


def test_reach_container_with_missing_parent_returns_unknown_parent():
    from otto.invocation import install_resolver, reset_binding

    parent = _unix("dockerhost", "10.0.0.2")  # never added to a lab
    ctr = _container(parent, "web")
    binding = install_resolver(_lab(ctr))
    try:
        assert reach_path(ctr) == ReachFailure("unknown_parent", ("dockerhost",))
    finally:
        reset_binding(binding)


def test_reach_container_whose_parent_has_no_lab_to_check_takes_the_parent_path():
    """No lab back-reference and no resolver: the parent cannot be checked, so it is trusted.

    The same degradation as a remote host's hop walk with no lab to resolve
    in (its own dial alone): the container sits under its parent's path.
    """
    parent = _unix("dockerhost", "10.0.0.2")  # never added to a lab
    ctr = _container(parent, "web")
    assert reach_path(ctr) == ["dockerhost", ctr.id]


def test_reach_container_on_cycling_parent_propagates_parent_failure():
    a, _ = _cycle_lab()
    ctr = _container(a, "web")
    a._lab.add_host(ctr)
    assert reach_path(ctr) == reach_path(a) == ReachFailure("hop_cycle", ("hostb", "hosta"))


@pytest.mark.asyncio
async def test_dial_walk_errors_carry_the_same_failure():
    """The dial list and the tunnel raise the record ``reach_path`` returns, with today's text."""
    a, _ = _cycle_lab()
    with pytest.raises(
        HopCycleError, match="Circular hop detected: 'hostb' already in chain"
    ) as dials:
        a.session_dials()
    assert dials.value.failure == reach_path(a)
    assert isinstance(dials.value, ValueError)

    with pytest.raises(HopCycleError) as tunnel:
        await a._connections._hop.get_tunnel()
    assert tunnel.value.failure == reach_path(a)


def test_unknown_hop_and_console_errors_carry_their_failure():
    target = _unix("target", "10.0.0.2", hop="ghost")
    _lab(target)
    with pytest.raises(UnknownHopError, match="hop 'ghost' not in lab 'reach'") as unknown:
        target.session_dials()
    assert isinstance(unknown.value, KeyError)
    # Unquoted, as every otto lookup error prints at the CLI boundary.
    assert str(unknown.value) == "hop 'ghost' not in lab 'reach'; available: ['target']"
    assert unknown.value.failure == ReachFailure("unknown_hop", ("ghost",))

    dev = _console("dev", "10.0.0.3", server="ghost", port=4001)
    _lab(dev)
    with pytest.raises(UnknownHopError, match="dev: console server 'ghost' not in lab") as server:
        dev.console_route()
    assert server.value.failure == ReachFailure("unknown_hop", ("ghost",))
    assert str(server.value).startswith("dev: console server 'ghost' not in lab")

    looped = _console("looped", "10.0.0.4", server="looped", port=4001)
    _lab(looped)
    with pytest.raises(ConsoleError, match="as its own console server") as console:
        looped.console_route()
    assert console.value.failure == ReachFailure("console_self", ("looped",))


def test_console_error_failure_defaults_to_none():
    """Other raisers of ``ConsoleError`` (a login that never came up) carry no reach record."""
    assert ConsoleError("dev: console busy").failure is None


def test_reach_hop_that_is_no_remote_host_is_a_structured_failure():
    """``hop: local`` names a lab host otto cannot hop through: a record, not an AttributeError."""
    target = _unix("target", "10.0.0.2", hop="local")
    _lab(LocalHost(), target)
    assert reach_path(target) == ReachFailure("hop_not_remote", ("local",))
    with pytest.raises(UnknownHopError, match="hop 'local' is a LocalHost") as raised:
        target.session_dials()
    assert raised.value.failure == ReachFailure("hop_not_remote", ("local",))


def test_reach_console_server_that_is_no_remote_host_is_a_structured_failure():
    dev = _console("dev", "10.0.0.3", server="local", port=4001, dial="ssh")
    _lab(LocalHost(), dev)
    assert reach_path(dev) == ReachFailure("hop_not_remote", ("local",))
    with pytest.raises(UnknownHopError, match="dev: console server 'local' is a LocalHost"):
        dev.console_route()


class _SecondRunner(LocalHost):
    """A ``LocalHost`` under another id: no remote host, and not the built-in runner."""

    def __post_init__(self) -> None:
        super().__post_init__()
        self.id = "runner2"


def test_reach_container_whose_non_remote_parent_is_missing_is_unknown_parent():
    """Any parent but the built-in runner is checked against the lab, as a remote one is."""
    from otto.invocation import install_resolver, reset_binding

    runner = _SecondRunner()
    ctr = _container(runner, "web")
    lab = _lab(ctr)  # runner, ctr's parent, is no lab host
    binding = install_resolver(lab)
    try:
        assert reach_path(ctr) == ReachFailure("unknown_parent", ("runner2",))
        lab.add_host(runner)
        assert reach_path(ctr) == ["runner2", ctr.id]
    finally:
        reset_binding(binding)
