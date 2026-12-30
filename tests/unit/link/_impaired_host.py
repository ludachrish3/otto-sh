"""The bed of the parity tests with one marked host, driven inside one event loop.

``eth1`` of the model host ``test1`` is impaired, by the host itself or as one end
of the link ``edge``. Time passes only when a test says so, and an expire timer
comes due only when a test says so.
"""

from collections.abc import Callable
from typing import Any

import pytest

from otto.link.params import ImpairmentParams, ScopedState, Selector
from otto.link.rollback import part_of
from otto.link.sentinel import parse_impair_timer

from ._tc_render import tree_state
from .test_link_host_parity import IFB, Bed

D50 = ImpairmentParams(delay_ms=50.0)
L5 = ImpairmentParams(loss_pct=5.0)
BOTH = L5.merged_over(base=D50)
D7 = ImpairmentParams(delay_ms=7.0)
PORT = Selector(port=5201, proto="tcp")
SIBLING = Selector(port=53, proto="udp")

Options = dict[str, Any]
Act = Callable[["Host"], object]

FORMS = pytest.mark.parametrize("form", ["host", "link"])
WAYS = pytest.mark.parametrize("way", ["out", "in"])
SCOPES = pytest.mark.parametrize("port", [False, True], ids=["whole", "port"])
AT_PORT: Options = {"port": 5201, "proto": "tcp"}
AT_SIBLING: Options = {"port": 53, "proto": "udp"}


class Host(Bed):
    """The bed, asked for what one way across ``eth1`` holds."""

    async def impair(self, form: str = "host", way: str | None = None, **options: Any) -> list[int]:
        """Impair without a block, and return the timers that were started."""
        before = self.timers.alive()
        call = self._host_call if form == "host" else self._link_call
        await call("impair", options, way)
        return [group for group in self.timers.alive() if group not in before]

    @property
    def timers(self) -> Any:
        return self.model.timers

    def device(self, way: str) -> str:
        return "eth1" if way == "out" else IFB

    def tree(self, way: str) -> ScopedState:
        return tree_state(self.model.tree(self.device(way)))

    def own(self, way: str, selector: Selector | None = None) -> object:
        """What is impaired for *selector*, or the whole site; ``None`` for nothing."""
        return part_of(self.tree(way), selector).params

    def both(self) -> list[object]:
        return [self.own("out"), self.own("in")]

    def tc(self, way: str, line: str) -> None:
        """Have somebody else run *line* on the tree of *way*."""
        assert self.model._tc(line.format(dev=self.device(way))), line

    def ends(self) -> dict[int, tuple[str, Selector | None, float]]:
        """Return for each timer the way and the port it clears, and when its sleep ends."""
        found: dict[int, tuple[str, Selector | None, float]] = {}
        for shell in [p for p in self.timers.procs if p.pid == p.group]:
            timer = parse_impair_timer(shell.pid, shell.args.split(maxsplit=1)[0])
            assert timer is not None
            found[shell.pid] = (timer.way.value, timer.selector, self.timers.ends_at(shell.pid))
        return found

    def assert_none_is_paused(self) -> None:
        assert self.timers.running() == self.timers.alive()

    def there(self) -> tuple[Any, ...]:
        """Everything on the host, to compare a moment with another."""
        trees = {d: (t.qdisc, sorted(t.filters)) for d, t in self.model.trees.items() if t.qdisc}
        return trees, dict(self.model.rx.hooks), sorted(self.model.rx.ifbs), self.timers.alive()
