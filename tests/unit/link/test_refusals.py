"""Whoever asks for a change can tell that otto declined from everything that went wrong."""

from collections.abc import Awaitable, Callable
from typing import Any, ClassVar

import pytest

from otto.link.hostio import ImpairmentRefusedError, LinkCommandFailedError
from otto.link.manage import launch_timer
from otto.link.model import Way
from otto.link.netem import NetEmImpairer
from otto.link.params import Guard, ImpairmentParams, LinkImpairer, ScopedState, Selector
from otto.link.protect import ProtectedTraffic
from otto.link.receive import ReceiveUnsupportedError
from otto.link.roots import Ownership
from otto.link.site import Site, SiteOwner
from otto.link.sitecore import SiteChange, clear_site, impair_sites

from ._receive_model import SECOND_FILTER, Ifb, ReceiveHost
from ._tc_render import ROOT_LINE, KernelHost
from ._timer_host import install_clock

imp = NetEmImpairer()
DEV, IFB, TRIAL = "eth1.100", "ottoifb2", "ottotry2"
OWNER = SiteOwner("edge", "edge", "a->b")
D50 = ImpairmentParams(delay_ms=50.0)
PORT = Selector(port=5201, proto="tcp")
SSH = Guard(source_ports=frozenset({22}))
FOREIGN = "qdisc tbf 8002: root refcnt 2 rate 1Mbit burst 10Kb lat 50ms\n"
CHILD_OF_A_DEFAULT_ROOT = "qdisc mq 0: root \nqdisc fq 8003: parent :1 limit 10000p\n"
JITTER = ImpairmentParams(jitter_ms=5.0)
"""It needs a delay, and only the merge with what is there shows that there is none."""


@pytest.fixture(autouse=True)
def _virtual_time(monkeypatch: pytest.MonkeyPatch) -> None:
    install_clock(monkeypatch)


class _WholeOnly(NetEmImpairer):
    supports_selectors: ClassVar[bool] = False
    supports_guard: ClassVar[bool] = False
    supports_ingress: ClassVar[bool] = False


def _protected(refusal: str | None = None) -> ProtectedTraffic:
    return ProtectedTraffic(
        host_id="test1", netdev=DEV, legs=[], guard=SSH, refusal=refusal, management=None
    )


async def _impair(
    host: KernelHost,
    params: ImpairmentParams = D50,
    selector: Selector | None = None,
    *,
    way: Way = Way.OUT,
    impairer: LinkImpairer = imp,
    protection: ProtectedTraffic | None = None,
    **kw: Any,
) -> None:
    change = SiteChange(host, impairer, Site("test1", DEV, way), OWNER, selector, protection, **kw)
    await impair_sites([change], params, expire=None, launch=launch_timer, made="done")


async def _clear(host: KernelHost, selector: Selector | None = None, *, way: Way = Way.OUT) -> None:
    await clear_site(SiteChange(host, imp, Site("test1", DEV, way), OWNER, selector))


async def _received(change: Callable[[ReceiveHost], None], **kw: Any) -> None:
    """Impair what an interface receives, on a host that *change* prepared."""
    host = ReceiveHost(id="test1")
    change(host)
    await _impair(host, way=Way.IN, **kw)


async def _full() -> None:
    host = KernelHost()
    for port in range(6001, 6010):
        await _impair(host, selector=Selector(port=port))


async def _after(selector: Selector | None, then: Callable[[KernelHost], Awaitable[None]]) -> None:
    """Impair *selector* or the whole interface first, and *then* ask for something else."""
    host = KernelHost()
    await _impair(host, selector=selector)
    await then(host)


def _add_a_hook(host: ReceiveHost) -> None:
    host.rx.hooks[DEV] = []
    host.rx.foreign[DEV] = SECOND_FILTER


def _add_a_strange_device(name: str) -> Callable[[ReceiveHost], None]:
    return lambda host: host.rx.ifbs.update({name: Ifb("52:54:00:00:00:01", index=9)})


def _set_it_down(host: ReceiveHost) -> None:
    host.rx.install(IFB, DEV)
    host.rx.ifbs[IFB].up = False


def _put_a_tree_on_it(host: ReceiveHost) -> None:
    host.rx.install(IFB, DEV)
    host.tree(IFB).qdisc = FOREIGN


def _put_a_hook_on_it(host: ReceiveHost) -> None:
    host.rx.install(IFB, DEV)
    host.rx.hooks[IFB] = []


async def _clear_a_redirect_to_nothing() -> None:
    host = ReceiveHost(id="test1")
    host.rx.hooks[DEV] = ["*"]
    await _clear(host, way=Way.IN)


REFUSED: dict[str, tuple[Callable[[], Awaitable[None]], str]] = {
    "an impairer without ports": (
        lambda: _impair(KernelHost(), selector=PORT, impairer=_WholeOnly()),
        "does not support port-scoped",
    ),
    "an impairer without a guard": (
        lambda: _impair(KernelHost(), protection=_protected(), impairer=_WholeOnly()),
        "cannot build a guard",
    ),
    "what the protection says": (
        lambda: _impair(KernelHost(), protection=_protected("refusing: it is IPv6")),
        "it is IPv6",
    ),
    "a protected port": (
        lambda: _impair(
            KernelHost(), selector=Selector(port=22, proto="tcp"), protection=_protected()
        ),
        "kept unimpaired",
    ),
    "no queue": (
        lambda: _impair(KernelHost(qlen=0), protection=_protected()),
        "transmit queue length is 0",
    ),
    "a foreign root": (lambda: _impair(KernelHost(qdisc=FOREIGN)), "foreign qdisc"),
    "a foreign root, cleared": (lambda: _clear(KernelHost(qdisc=FOREIGN)), "foreign qdisc"),
    "a root that is not to be written to": (
        lambda: _impair(
            KernelHost(qdisc=CHILD_OF_A_DEFAULT_ROOT), ownership=Ownership.MARK, complete=True
        ),
        "foreign qdisc",
    ),
    "ports there": (lambda: _after(PORT, _impair), "has port-scoped impairments"),
    "a whole one there": (
        lambda: _after(None, lambda host: _impair(host, selector=PORT)),
        "repair it first",
    ),
    "a whole one there, one port cleared": (
        lambda: _after(None, lambda host: _clear(host, PORT)),
        "repair it without --port",
    ),
    "a collision": (
        lambda: _after(
            Selector(port=5200, end=5201),
            lambda host: _impair(host, selector=Selector(port=5201, end=5202)),
        ),
        "collides with",
    ),
    "no band left": (_full, "already has 8 port-scoped impairments"),
    "a merge that is not valid": (lambda: _impair(KernelHost(), JITTER), "jitter requires a delay"),
    "a merge that is not valid, of a port": (
        lambda: _impair(KernelHost(), JITTER, PORT),
        "jitter requires a delay",
    ),
    "an impairer that only sends": (
        lambda: _received(lambda _host: None, impairer=_WholeOnly()),
        "can only impair what it sends",
    ),
    "a foreign hook": (lambda: _received(_add_a_hook), "ingress hook otto did not create"),
    "a foreign device": (
        lambda: _received(_add_a_strange_device(IFB)),
        f"has a device {IFB} otto did not create",
    ),
    "a foreign trial device": (
        lambda: _received(_add_a_strange_device(TRIAL)),
        f"has a device {TRIAL} otto did not create",
    ),
    "a device that is down": (lambda: _received(_set_it_down), "everything eth1.100 receives"),
    "a foreign tree on it": (lambda: _received(_put_a_tree_on_it), "foreign qdisc"),
    "a device that has to stay": (
        lambda: _received(_put_a_hook_on_it),
        "has an ingress hook of its own",
    ),
    "a trial that is rejected": (
        lambda: _received(lambda host: setattr(host, "broken", "netem")),
        "impair only the direction it sends",
    ),
    "a redirect to nothing": (_clear_a_redirect_to_nothing, "is gone"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", REFUSED)
async def test_each_refusal_has_the_class(case: str) -> None:
    ask, says = REFUSED[case]
    with pytest.raises(ImpairmentRefusedError, match=says) as refused:
        await ask()
    assert isinstance(refused.value, ValueError), "who caught that before still does"


def test_a_host_that_lacks_something_is_one_of_them() -> None:
    assert issubclass(ReceiveUnsupportedError, ImpairmentRefusedError)


class _Unreadable(NetEmImpairer):
    def parse_scoped(self, *, qdisc_output: str, filter_output: str) -> ScopedState:
        raise ValueError(f"cannot read {qdisc_output!r}")


@pytest.mark.asyncio
@pytest.mark.parametrize("ownership", list(Ownership), ids=lambda value: value.name)
async def test_an_answer_that_cannot_be_read_is_no_refusal(ownership: Ownership) -> None:
    """Otto did not decline. It does not know what is there."""
    host = KernelHost(qdisc=ROOT_LINE)
    with pytest.raises((ValueError, LinkCommandFailedError), match="cannot read") as failed:
        await _impair(host, impairer=_Unreadable(), ownership=ownership)
    assert not isinstance(failed.value, ImpairmentRefusedError)
    assert isinstance(failed.value, LinkCommandFailedError) == (ownership is Ownership.MARK)
