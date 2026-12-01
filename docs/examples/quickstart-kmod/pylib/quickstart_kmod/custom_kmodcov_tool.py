"""A worked customization of the ``kmodcov`` dev-tool kind: one step after the load.

Loaded only by ``custom_kmodcov_tool.toml`` beside it, never by this
project's own ``settings.toml``. The docs page that teaches it
(``docs/configuration/declared-products-tools.md``) includes this file.
"""

# doc: begin example
from otto.host import Host, KmodcovTool, ProductPlan
from otto.result import Result

_SHOW_VERSION = "cat /sys/module/otto_kmodcov/version"


class LoggedKmodcov(KmodcovTool):
    """otto's kernel coverage library, with the loaded version printed into the run's log."""

    async def install(self, host: Host) -> Result:
        """Check and load the library as the kind does, then print its version."""
        result = await super().install(host)  # the kind's interface check and load
        if result.is_ok:
            result = await host.run(_SHOW_VERSION)
        return result

    def plan(self, host: Host) -> ProductPlan:
        """Preview the kind's lines and the added step, so ``otto -n`` shows every step."""
        plan = super().plan(host)  # the kind's insmod and rmmod lines
        if not plan.install_refused:
            plan.install.append(_SHOW_VERSION)
        return plan
