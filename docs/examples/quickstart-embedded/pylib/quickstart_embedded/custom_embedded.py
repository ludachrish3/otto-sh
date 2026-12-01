"""A worked customization of the ``embedded`` product kind: one step before the unload.

Loaded only by ``custom_embedded.toml`` beside it, never by this project's
own ``settings.toml``. The docs page that teaches it
(``docs/configuration/declared-products-tools.md``) includes this file.
"""

# doc: begin example
from otto.host import EmbeddedProduct, Host, ProductPlan
from otto.result import Result

STOP_FN = "mathops_stop"  # a function the extension exports


class StoppedMathops(EmbeddedProduct):
    """An extension that must be told to stop its work before it is unloaded."""

    async def uninstall(self, host: Host) -> Result:
        """Call the extension's stop function, then unload it as the kind does."""
        stopped = await self.call(host, STOP_FN)  # sent the way call_after_load is
        if not stopped.is_ok:
            return stopped
        return await super().uninstall(host)  # the kind's unload

    def plan(self, host: Host) -> ProductPlan:
        """Preview the kind's lines with the stop call first, so ``otto -n`` shows every step."""
        plan = super().plan(host)  # the kind's load, call and unload lines
        line = self.call_line(host, STOP_FN)  # None on a host with no binary loader
        if line is not None:
            plan.uninstall.insert(0, line)
        return plan
