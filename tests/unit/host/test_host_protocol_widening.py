"""The Host protocol names every public member BaseHost gives all families.

Spec 2026-09-09 host-field-single-home §3.8: as_user, switch_user
and current_user were public in practice (every family answers them, the
docs teach them) but absent from the protocol; the protocol is the contract
the golden and the conformance asserter read, so it must name them.
"""

import pytest

from otto.host.host import BaseHost, Host

WIDENED = ("as_user", "switch_user")


@pytest.mark.parametrize("name", WIDENED)
def test_protocol_names_the_member_with_basehost_keyword_names(name):
    from otto.testing.conformance_host import _keyword_names

    assert name in vars(Host), f"Host protocol lacks {name}"
    assert _keyword_names(getattr(Host, name)) == _keyword_names(getattr(BaseHost, name))


def test_protocol_current_user_is_a_property_like_element():
    assert isinstance(vars(Host)["current_user"], property)
    assert isinstance(vars(BaseHost)["current_user"], property)


def test_basehost_as_user_default_is_an_async_context_manager_that_refuses():
    """The refusal has the REAL call shape: `async with host.as_user(...)`."""
    import asyncio

    from otto.host.local_host import LocalHost

    class Bare(BaseHost):  # a family without the posix mixin
        capabilities = LocalHost.capabilities

        async def _run_one(self, *a, **k):  # pragma: no cover - never called
            raise AssertionError

        async def get(self, *a, **k):  # pragma: no cover — transfer is not under test
            raise NotImplementedError

        async def put(self, *a, **k):  # pragma: no cover — transfer is not under test
            raise NotImplementedError

    inst = Bare.__new__(Bare)  # no __init__: only the method shape is under test
    cm = inst.as_user(user="root")
    assert hasattr(cm, "__aenter__"), "as_user() must return an async context manager"

    async def enter():
        async with cm:
            pass

    with pytest.raises(NotImplementedError, match="as_user is not supported on 'Bare'"):
        asyncio.run(enter())


@pytest.mark.parametrize("verb", ["put", "get"])
def test_concurrent_is_the_trailing_keyword_on_the_protocol_and_every_family(verb):
    """Additive by construction: the new name is LAST, so no existing name moves."""
    from otto.host.docker_host import DockerContainerHost
    from otto.host.embedded_host import EmbeddedHost
    from otto.host.local_host import LocalHost
    from otto.host.unix_host import UnixHost
    from otto.testing.conformance_host import _keyword_names

    for cls in (Host, BaseHost, UnixHost, LocalHost, DockerContainerHost, EmbeddedHost):
        names = _keyword_names(getattr(cls, verb))
        assert names[-2] == "concurrent", f"{cls.__name__}.{verb}: {names}"
        assert names[-3] == "recursive", f"{cls.__name__}.{verb}: {names}"
        assert names[:-2] == _keyword_names(getattr(Host, verb))[:-2], cls.__name__


@pytest.mark.parametrize("verb", ["put", "get"])
def test_expand_is_the_trailing_keyword_on_the_protocol_and_every_family(verb):
    """Added after ``concurrent``, so no existing name moves."""
    from otto.host.docker_host import DockerContainerHost
    from otto.host.embedded_host import EmbeddedHost
    from otto.host.local_host import LocalHost
    from otto.host.unix_host import UnixHost
    from otto.testing.conformance_host import _keyword_names

    for cls in (Host, BaseHost, UnixHost, LocalHost, DockerContainerHost, EmbeddedHost):
        names = _keyword_names(getattr(cls, verb))
        assert names[-1] == "expand", f"{cls.__name__}.{verb}: {names}"
        assert names == _keyword_names(getattr(Host, verb)), cls.__name__
