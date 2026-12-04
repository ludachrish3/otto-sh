"""The module's product class: the ``kmod`` kind, with ``--kmod-line`` passed to insmod.

``.otto/settings.toml`` names it with ``class =``. The track page
(``docs/setup/tracks/kmod.md``, "Options") includes the marked section.
"""

# doc: begin product-class
import copy
import shlex

import otto
from otto.host import Host, KmodProduct, ProductPlan
from otto.result import Result


class QsWordcount(KmodProduct):
    """qs_wordcount, loaded with ``--kmod-line`` as its ``line`` parameter: it counts the line."""

    def _with_line(self) -> "QsWordcount":
        """Return this product, or a copy whose insmod parameters end with the line."""
        from .options import KmodOptions

        line = otto.get_options(KmodOptions).kmod_line  # a hook reads with get_options
        if not line:
            return self
        # copy.copy, not dataclasses.replace: ingest set attributes that are not fields.
        loaded = copy.copy(self)
        param = f'line="{line}"'  # the kernel strips the quotes; KmodOptions refuses one inside
        loaded.params = f"{self.params} {shlex.quote(param)}".strip()
        return loaded

    async def install(self, host: Host) -> Result:
        """Load the module as the kind does, with the line among its parameters."""
        return await KmodProduct.install(self._with_line(), host)

    def plan(self, host: Host) -> ProductPlan:
        """Plan the same insmod line, so ``otto -n run install --kmod-line ...`` shows it."""
        return KmodProduct.plan(self._with_line(), host)


# doc: end product-class
