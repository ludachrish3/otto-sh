"""World facts refuse what they cannot mean."""

import pytest

from ._world import DeviceFacts, Line, SudoRule

FACTS = DeviceFacts(identity="zephyr", prompt="uart:~$ ", commands={"retval": ("0\n", 0)})


def test_a_device_line_without_facts_is_refused():
    with pytest.raises(ValueError, match="needs device facts"):
        Line("device", single_client=True)
    assert Line("device", single_client=True, device=FACTS).device is FACTS


def test_a_line_that_is_not_a_device_with_facts_is_refused():
    with pytest.raises(ValueError, match="has no device facts"):
        Line("telnetd", single_client=False, device=FACTS)
    assert Line("getty", single_client=True).device is None


def test_an_unknown_sudo_form_is_refused():
    with pytest.raises(ValueError, match="probed"):
        SudoRule(may=True, asks=True, form="probed")
    assert SudoRule(may=True, asks=True, form="validate").form == "validate"


def test_device_facts_are_sorted_and_read_only():
    facts = DeviceFacts("d", "> ", {"b": ("", 0), "a": ("", 1)})
    assert list(facts.commands) == ["a", "b"]
    with pytest.raises(TypeError):
        facts.commands["c"] = ("", 0)
    assert hash(facts) == hash(DeviceFacts("d", "> ", {"a": ("", 1), "b": ("", 0)}))


def _every_build_plain() -> list:
    """Every scenario, variant and backend, unmarked."""
    return [pytest.param(*p.values, id=p.id) for p in _every_build()]


def _every_build() -> list:
    from .scenarios import scenarios

    out = []
    for scenario_id, scenario in scenarios().items():
        variants = sorted({"base", *(k.variant for k in scenario.kinds)})
        for variant in variants:
            out.extend(
                pytest.param(scenario_id, variant, backend, id=f"{scenario_id}-{variant}-{backend}")
                for backend in scenario.backends or (None,)
            )
    return out


@pytest.mark.parametrize(("scenario_id", "variant", "backend"), _every_build())
def test_every_credential_is_scoped_within_the_products_vocabulary(scenario_id, variant, backend):
    """A scenario declares nothing a lab could not: the host-spec validator's vocabulary."""
    from otto.host.capability import authenticating_protocols

    from .scenarios import scenarios

    scenario = scenarios()[scenario_id]
    host = scenario.build_host(scenario.build_world(variant), variant, backend)
    vocabulary = set(authenticating_protocols())
    from otto.host.docker_host import DockerContainerHost

    if isinstance(host, DockerContainerHost):
        host = host.parent  # a container has no credentials of its own: its parent's
        if host is None or not hasattr(host, "creds"):
            return  # a local parent declares none
    for cred in host.creds:
        assert set(cred.protocols) <= vocabulary, (cred.login, cred.protocols)


@pytest.mark.parametrize(("scenario_id", "variant", "backend"), _every_build_plain())
def test_every_world_whose_host_is_dialled_states_its_address(scenario_id, variant, backend):
    """Decided by the kind of host built, never by comparing the world with what was
    built from it: a dialled host (or a container on one) needs a string address, the
    local host (or a container on it) none."""
    from .scenarios import scenarios

    scenario = scenarios()[scenario_id]
    world = scenario.build_world(variant)
    assert _address_problem(world, scenario.build_host(world, variant, backend)) is None


def _address_problem(world, host) -> str | None:
    """What is wrong with *world*'s address for the kind of *host*, or ``None``."""
    from otto.host.docker_host import DockerContainerHost
    from otto.host.local_host import LocalHost

    reached = host.parent if isinstance(host, DockerContainerHost) else host
    if isinstance(reached, LocalHost):
        return None if world.address is None else f"a local host with address {world.address!r}"
    if not isinstance(world.address, str):
        return f"a dialled {type(reached).__name__} with no address"
    if getattr(reached, "ip", None) != world.address:
        return f"the host dials {reached.ip!r}, the world says {world.address!r}"
    return None


def test_a_builder_that_forgets_the_address_fails_the_check():
    import dataclasses

    from .scenarios import scenarios

    scenario = scenarios()["unix-ssh"]
    world = dataclasses.replace(scenario.build_world("base"), address=None)
    host = scenario.build_host(world, "base", scenario.backends[0])
    assert _address_problem(world, host) == "a dialled UnixHost with no address"


def test_a_dial_reaches_the_host_only_at_its_own_address():
    import dataclasses

    from ._world import Line
    from .scenarios_ssh import build_world

    world = dataclasses.replace(build_world("base"), address="10.9.9.9")
    assert world.is_dialled_at("10.9.9.9")
    assert not world.is_dialled_at("10.0.0.1")
    assert not world.is_dialled_at(None)
    nowhere = dataclasses.replace(world, address=None)
    assert not nowhere.is_dialled_at("10.9.9.9")
    assert not nowhere.is_dialled_at(None)
    own = Line("getty", single_client=True, address="10.9.9.20")
    assert world.is_dialled_at("10.9.9.20", line=own)
    assert not world.is_dialled_at("10.9.9.9", line=own)  # the line's address wins
    plain = Line("telnetd", single_client=False)
    assert world.is_dialled_at("10.9.9.9", line=plain)
    assert not world.is_dialled_at("10.9.9.20", line=plain)


def test_a_world_without_owners_states_its_mount_and_only_it():
    import dataclasses

    from .scenarios_ssh import build_world

    world = build_world("base")
    with pytest.raises(ValueError, match="states its mount"):
        dataclasses.replace(world, owners=False)
    with pytest.raises(ValueError, match="states its mount"):
        dataclasses.replace(world, mount="/lfs")
    assert dataclasses.replace(world, owners=False, mount="/lfs").mount == "/lfs"


@pytest.mark.parametrize("mount", ["/", "/lfs/", "lfs", "/lfs/../x"])
def test_a_mount_is_a_normalised_absolute_directory_that_is_not_the_root(mount):
    import dataclasses

    from .scenarios_ssh import build_world

    with pytest.raises(ValueError, match="not the root"):
        dataclasses.replace(build_world("base"), owners=False, mount=mount)
