"""A worked customization of the ``kmod`` product kind.

The module reads a data file from ``data_dir``: install loads the module and
then copies the file there from where the host's firmware package put it,
``is_installed`` asks both questions, and uninstall removes the copy after
unloading. Loaded only by ``custom_kmod.toml`` beside it, never by this
project's own ``settings.toml``. The docs page that teaches it
(``docs/configuration/declared-products-tools.md``) includes this file.
"""

# doc: begin example
from dataclasses import dataclass
from pathlib import PurePosixPath

from otto.host import Host, KmodProduct, ProductPlan
from otto.result import Result


@dataclass(kw_only=True)
class WordcountWithData(KmodProduct):
    """A kernel module that also needs a data file already on the host copied to ``data_dir``."""

    # Fields the subclass adds are settings keys of the entry.
    data_file: str = "/lib/firmware/qs_wordcount.bin"  # already on the host
    data_dir: str = "/opt/qs_wordcount"  # where the module reads it

    def _copied(self) -> str:
        return f"{self.data_dir}/{PurePosixPath(self.data_file).name}"

    def _copy(self) -> list[str]:
        return [f"mkdir -p {self.data_dir}", f"cp {self.data_file} {self._copied()}"]

    def _remove(self) -> str:
        return f"rm -f {self._copied()}"

    async def install(self, host: Host) -> Result:
        """Load the module as the kind does, then copy the data file."""
        result = await super().install(host)  # the kind's load: insmod
        if result.is_ok:
            result = await host.run(self._copy(), sudo=True)  # each command as root
        return result

    async def is_installed(self, host: Host) -> bool:
        """Answer true only when the module is loaded and the copy is there."""
        # Both halves: otto skips install when this is true, so answering from
        # the file alone would leave the module unloaded after a reboot.
        if not await super().is_installed(host):
            return False
        return (await host.run(f"test -f {self._copied()}")).is_ok

    async def uninstall(self, host: Host) -> Result:
        """Unload the module as the kind does, then remove the copy."""
        result = await super().uninstall(host)  # the kind's unload: rmmod
        if result.is_ok:
            result = await host.run(self._remove(), sudo=True)
        return result

    def plan(self, host: Host) -> ProductPlan:
        """Preview the kind's lines and the two added steps, so ``otto -n`` shows every step."""
        plan = super().plan(host)  # the kind's insmod and rmmod lines
        if not plan.install_refused:
            plan.install += [f"sudo {command}" for command in self._copy()]
        plan.uninstall.append(f"sudo {self._remove()}")
        return plan
