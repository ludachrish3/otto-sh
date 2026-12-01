"""Kind-class subclasses a ``class =`` entry can name, for the class-factory tests."""

from dataclasses import dataclass, field
from pathlib import Path

from otto.host.dev_tool import ShellTool
from otto.host.docker_image_kind import DockerImageProduct
from otto.host.embedded_kind import EmbeddedProduct
from otto.host.kmod_kind import KmodProduct
from otto.host.kmod_tool_kind import KmodcovTool, KmodTool
from otto.host.product import ShellProduct
from otto.result import Result
from otto.utils import Status

KIND_CLASSES = {
    "Shell": ShellProduct,
    "Kmod": KmodProduct,
    "Docker": DockerImageProduct,
    "Embedded": EmbeddedProduct,
    "ShellTool": ShellTool,
    "KmodTool": KmodTool,
    "KmodcovTool": KmodcovTool,
}
"""Each kind class under a short stem; per stem this module defines ``Empty<stem>`` (overrides
nothing), ``Defaulted<stem>`` (adds ``slot: int = 7``) and ``Required<stem>`` (adds a required
``channel: str``)."""

for _stem, _base in KIND_CLASSES.items():
    globals()[f"Empty{_stem}"] = type(f"Empty{_stem}", (_base,), {"__module__": __name__})
    globals()[f"Defaulted{_stem}"] = dataclass(kw_only=True)(
        type(
            f"Defaulted{_stem}",
            (_base,),
            {"__module__": __name__, "__annotations__": {"slot": int}, "slot": 7},
        )
    )
    globals()[f"Required{_stem}"] = dataclass(kw_only=True)(
        type(
            f"Required{_stem}",
            (_base,),
            {"__module__": __name__, "__annotations__": {"channel": str}},
        )
    )


class AlwaysResidentKmod(KmodProduct):
    """A kmod subclass whose ``is_installed`` always answers True."""

    async def is_installed(self, host):
        return True


class KmodcovWithExtraStep(KmodcovTool):
    """A kmodcov subclass that adds an install step and describes it in its plan."""

    def plan(self, host):
        plan = super().plan(host)
        if not plan.install_refused:
            plan.install.append("echo extra-kmodcov-step")
        return plan


class ProviderShell(ShellProduct):
    """A provider-built ShellProduct subclass that defines its three hooks itself."""

    async def install(self, host):
        return await host.run("prov-install")

    async def uninstall(self, host):
        return await host.run("prov-uninstall")

    async def is_installed(self, host):
        return False


class OverridesInstall(ShellProduct):
    async def install(self, host):
        return await host.run(f"fwload {self.stage_dir}/{self.artifact.name}")


class ToolOverridesInstall(ShellTool):
    async def install(self, host):
        return await host.run(f"probe-load {self.stage_dir}/{self.artifact.name}")


@dataclass
class WithFields(ShellProduct):
    slot: int = 0
    label: str = "none"
    strict: bool = False
    extra_dir: Path = Path("/tmp")
    tags: list[str] = field(default_factory=list)
    whatever: object = None


@dataclass
class WithComputed(ShellProduct):
    slot: int = 0
    computed: int = field(init=False, default=0)


@dataclass(kw_only=True)
class RequiredField(ShellProduct):
    channel: str  # no default: the entry must set it


@dataclass(kw_only=True)
class ToolRequiredField(ShellTool):
    channel: str


class Undecorated(ShellProduct):
    slot: int = 0  # annotated, but the class is no dataclass: no field


class NotAProduct:
    pass


def not_a_class(entry, host):
    return Result(status=Status.Success)


class AcmeDriver(KmodProduct):
    """A kmod subclass that replaces ``install`` and leaves the kind's plan."""

    async def install(self, host):
        return await super().install(host)


class AcmeDriverPlanned(AcmeDriver):
    """The same override, described by its own ``plan``: taken at its word."""

    def plan(self, host):
        plan = super().plan(host)
        plan.install.append("echo acme")
        return plan


class KmodcovInstallOverride(KmodcovTool):
    """A kmodcov subclass that replaces ``install`` without describing it."""

    async def install(self, host):
        return await super().install(host)
