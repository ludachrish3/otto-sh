"""Host abstraction, concrete host families, and transfer/terminal backends.

Exports the :class:`Host` base protocol, the concrete host classes
(:class:`RemoteHost`, :class:`UnixHost`, :class:`EmbeddedHost`,
:class:`ZephyrHost`, :class:`LocalHost`, :class:`DockerContainerHost`),
session and connection primitives (:class:`SessionManager`,
:class:`ConnectionManager`), and the transfer and terminal backend
registries (:func:`register_transfer_backend`, :func:`register_term_backend`).

Every name is exported lazily (PEP 562): ``from otto.host import LocalHost``
imports ``otto.host.local_host`` and what it needs, not the other host
families, sessions and backends this package also names. The package is the
parent of every ``otto.host.*`` module, so anything it imported eagerly would
be paid by every one of them, including ``import otto.host.os_profile`` on a
path that never builds a host. Built-in registry entries do not rely on this
package being imported either: each registry names its built-ins by reference
in its own module.

The resolver does not write a resolved name back into the module dict; see
``otto.config``'s ``__dir__`` for why.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..declared import DeclaredEntry as DeclaredEntry
    from ..result import CommandResult as CommandResult
    from ..result import Results as Results
    from .capability_grid import HostCapabilities as HostCapabilities
    from .capability_grid import OptionSupport as OptionSupport
    from .capability_grid import SessionIdentity as SessionIdentity
    from .capability_grid import UserSupport as UserSupport
    from .command_frame import BashFrame as BashFrame
    from .command_frame import CommandFrame as CommandFrame
    from .command_frame import RawFrame as RawFrame
    from .command_frame import SessionMarkers as SessionMarkers
    from .command_frame import WorkShellLines as WorkShellLines
    from .command_frame import ZephyrFrame as ZephyrFrame
    from .command_frame import build_command_frame as build_command_frame
    from .command_frame import register_command_frame as register_command_frame
    from .connections import ConnectionManager as ConnectionManager
    from .connections import SessionEnds as SessionEnds
    from .connections import TermBackendError as TermBackendError
    from .connections import TermConstructionError as TermConstructionError
    from .connections import TermContext as TermContext
    from .connections import TermMetadata as TermMetadata
    from .connections import build_term_backend as build_term_backend
    from .connections import register_term_backend as register_term_backend
    from .construction import Consume as Consume
    from .construction import Convert as Convert
    from .construction import FlatPreferences as FlatPreferences
    from .construction import HostBuild as HostBuild
    from .construction import HostContext as HostContext
    from .construction import HostReadiness as HostReadiness
    from .construction import HostSpecInContext as HostSpecInContext
    from .construction import HostValidationError as HostValidationError
    from .construction import Omit as Omit
    from .construction import Pass as Pass
    from .construction import Resolve as Resolve
    from .construction import RuntimeOnly as RuntimeOnly
    from .dev_tool import DevTool as DevTool
    from .dev_tool import DevToolProvider as DevToolProvider
    from .dev_tool import ShellTool as ShellTool
    from .dev_tool import register_dev_tool_provider as register_dev_tool_provider
    from .dev_tool import registered_dev_tool_providers as registered_dev_tool_providers
    from .docker_host import DockerContainerHost as DockerContainerHost
    from .docker_image_kind import DockerImageProduct as DockerImageProduct
    from .element import Element as Element
    from .embedded_host import EmbeddedHost as EmbeddedHost
    from .embedded_host import ZephyrHost as ZephyrHost
    from .embedded_kind import EmbeddedProduct as EmbeddedProduct
    from .errors import HostKeyRefusal as HostKeyRefusal
    from .errors import HostKeyRefusedError as HostKeyRefusedError
    from .errors import MountNotFoundError as MountNotFoundError
    from .errors import RawLandingError as RawLandingError
    from .errors import SessionNameInUseError as SessionNameInUseError
    from .errors import SessionSetupError as SessionSetupError
    from .errors import SwitchedSessionEndedError as SwitchedSessionEndedError
    from .errors import UnsupportedOptionError as UnsupportedOptionError
    from .factory import create_host_from_dict as create_host_from_dict
    from .factory import host_context as host_context
    from .factory import host_identity as host_identity
    from .factory import validate_host_dict as validate_host_dict
    from .file_ops import PosixFileOps as PosixFileOps
    from .host import BaseHost as BaseHost
    from .host import Host as Host
    from .host import ShellCommand as ShellCommand
    from .host import SuppressCommandOutput as SuppressCommandOutput
    from .host import is_dry_run as is_dry_run
    from .kmod_kind import KmodProduct as KmodProduct
    from .kmod_tool_kind import KmodcovTool as KmodcovTool
    from .kmod_tool_kind import KmodTool as KmodTool
    from .local_host import LocalHost as LocalHost
    from .loop_owner import HostLoopError as HostLoopError
    from .loop_owner import HostLoopForcedError as HostLoopForcedError
    from .mount import Mount as Mount
    from .mount import mount_for as mount_for
    from .os_profile import HostClassEntry as HostClassEntry
    from .os_profile import OsProfile as OsProfile
    from .os_profile import ProfileContext as ProfileContext
    from .os_profile import ProfileFields as ProfileFields
    from .os_profile import build_host_class as build_host_class
    from .os_profile import build_os_profile as build_os_profile
    from .os_profile import check_data_profiles as check_data_profiles
    from .os_profile import check_os_profile as check_os_profile
    from .os_profile import get_host_class as get_host_class
    from .os_profile import get_os_profile as get_os_profile
    from .os_profile import register_host_class as register_host_class
    from .os_profile import register_os_profile as register_os_profile
    from .os_profile import resolve_os_profile as resolve_os_profile
    from .output_codec import ReadMatch as ReadMatch
    from .power import CommandPowerConfig as CommandPowerConfig
    from .power import PowerConstructionError as PowerConstructionError
    from .power import PowerControlError as PowerControlError
    from .power import PowerController as PowerController
    from .power import PowerEnv as PowerEnv
    from .power import PowerState as PowerState
    from .power import build_power_controller as build_power_controller
    from .power import power_control_from_spec as power_control_from_spec
    from .power import register_power_controller as register_power_controller
    from .privilege import PosixPrivilege as PosixPrivilege
    from .product import ArtifactProduct as ArtifactProduct
    from .product import Product as Product
    from .product import ProductPlan as ProductPlan
    from .product import ProductProvider as ProductProvider
    from .product import ShellProduct as ShellProduct
    from .product import planned_final_path as planned_final_path
    from .product import register_product_provider as register_product_provider
    from .product import registered_product_providers as registered_product_providers
    from .product import staged_file as staged_file
    from .product import staged_path as staged_path
    from .remote_host import ConsoleRoute as ConsoleRoute
    from .remote_host import Dial as Dial
    from .remote_host import OsType as OsType
    from .remote_host import RemoteHost as RemoteHost
    from .session import Expect as Expect
    from .session import HostSession as HostSession
    from .session import LocalSession as LocalSession
    from .session import SessionManager as SessionManager
    from .session import ShellSession as ShellSession
    from .session import TelnetSession as TelnetSession
    from .specs import EmbeddedHostSpec as EmbeddedHostSpec
    from .specs import HostSpec as HostSpec
    from .specs import PowerControlSpec as PowerControlSpec
    from .specs import UnixHostSpec as UnixHostSpec
    from .toolchain import Toolchain as Toolchain
    from .toolchain import ToolchainTool as ToolchainTool
    from .transfer.base import NcListenerCheck as NcListenerCheck
    from .transfer.base import NcPortStrategy as NcPortStrategy
    from .transfer.base import TransferProgressHandler as TransferProgressHandler
    from .transfer.embedded_base import EmbeddedFileTransfer as EmbeddedFileTransfer
    from .transfer.progress import make_rich_progress_handler as make_rich_progress_handler
    from .transfer.progress import make_transfer_progress as make_transfer_progress
    from .transfer.registry import TransferBackendError as TransferBackendError
    from .transfer.registry import TransferConstructionError as TransferConstructionError
    from .transfer.registry import TransferMetadata as TransferMetadata
    from .transfer.registry import build_transfer_backend as build_transfer_backend
    from .transfer.registry import register_transfer_backend as register_transfer_backend
    from .transport import HopTransport as HopTransport
    from .unix_host import UnixHost as UnixHost
    from .userland import Userland as Userland

# name -> the module that defines it, imported on first access by __getattr__.
_LAZY_ATTRS: dict[str, str] = {
    "HostCapabilities": "otto.host.capability_grid",
    "OptionSupport": "otto.host.capability_grid",
    "SessionIdentity": "otto.host.capability_grid",
    "UserSupport": "otto.host.capability_grid",
    "BashFrame": "otto.host.command_frame",
    "CommandFrame": "otto.host.command_frame",
    "RawFrame": "otto.host.command_frame",
    "SessionMarkers": "otto.host.command_frame",
    "WorkShellLines": "otto.host.command_frame",
    "ZephyrFrame": "otto.host.command_frame",
    "build_command_frame": "otto.host.command_frame",
    "register_command_frame": "otto.host.command_frame",
    "ConnectionManager": "otto.host.connections",
    "SessionEnds": "otto.host.connections",
    "TermBackendError": "otto.host.connections",
    "TermConstructionError": "otto.host.connections",
    "TermContext": "otto.host.connections",
    "TermMetadata": "otto.host.connections",
    "build_term_backend": "otto.host.connections",
    "register_term_backend": "otto.host.connections",
    "Consume": "otto.host.construction",
    "Convert": "otto.host.construction",
    "FlatPreferences": "otto.host.construction",
    "HostBuild": "otto.host.construction",
    "HostContext": "otto.host.construction",
    "HostReadiness": "otto.host.construction",
    "HostSpecInContext": "otto.host.construction",
    "HostValidationError": "otto.host.construction",
    "Omit": "otto.host.construction",
    "Pass": "otto.host.construction",
    "Resolve": "otto.host.construction",
    "RuntimeOnly": "otto.host.construction",
    "DevTool": "otto.host.dev_tool",
    "ShellTool": "otto.host.dev_tool",
    "DevToolProvider": "otto.host.dev_tool",
    "register_dev_tool_provider": "otto.host.dev_tool",
    "registered_dev_tool_providers": "otto.host.dev_tool",
    "DockerContainerHost": "otto.host.docker_host",
    "Element": "otto.host.element",
    "EmbeddedHost": "otto.host.embedded_host",
    "ZephyrHost": "otto.host.embedded_host",
    "HostKeyRefusal": "otto.host.errors",
    "HostKeyRefusedError": "otto.host.errors",
    "UnsupportedOptionError": "otto.host.errors",
    "MountNotFoundError": "otto.host.errors",
    "RawLandingError": "otto.host.errors",
    "SessionNameInUseError": "otto.host.errors",
    "SessionSetupError": "otto.host.errors",
    "SwitchedSessionEndedError": "otto.host.errors",
    "create_host_from_dict": "otto.host.factory",
    "host_context": "otto.host.factory",
    "host_identity": "otto.host.factory",
    "validate_host_dict": "otto.host.factory",
    "PosixFileOps": "otto.host.file_ops",
    "BaseHost": "otto.host.host",
    "Host": "otto.host.host",
    "ShellCommand": "otto.host.host",
    "SuppressCommandOutput": "otto.host.host",
    "is_dry_run": "otto.host.host",
    "LocalHost": "otto.host.local_host",
    "HostLoopError": "otto.host.loop_owner",
    "HostLoopForcedError": "otto.host.loop_owner",
    "Mount": "otto.host.mount",
    "mount_for": "otto.host.mount",
    "OsProfile": "otto.host.os_profile",
    "HostClassEntry": "otto.host.os_profile",
    "ProfileContext": "otto.host.os_profile",
    "ProfileFields": "otto.host.os_profile",
    "check_data_profiles": "otto.host.os_profile",
    "resolve_os_profile": "otto.host.os_profile",
    "build_host_class": "otto.host.os_profile",
    "build_os_profile": "otto.host.os_profile",
    "check_os_profile": "otto.host.os_profile",
    "get_host_class": "otto.host.os_profile",
    "get_os_profile": "otto.host.os_profile",
    "register_host_class": "otto.host.os_profile",
    "register_os_profile": "otto.host.os_profile",
    "PowerController": "otto.host.power",
    "PowerState": "otto.host.power",
    "PowerConstructionError": "otto.host.power",
    "PowerControlError": "otto.host.power",
    "PowerEnv": "otto.host.power",
    "CommandPowerConfig": "otto.host.power",
    "build_power_controller": "otto.host.power",
    "power_control_from_spec": "otto.host.power",
    "register_power_controller": "otto.host.power",
    "PosixPrivilege": "otto.host.privilege",
    "Product": "otto.host.product",
    "ProductProvider": "otto.host.product",
    "ShellProduct": "otto.host.product",
    "ArtifactProduct": "otto.host.product",
    "DeclaredEntry": "otto.declared",
    "KmodProduct": "otto.host.kmod_kind",
    "DockerImageProduct": "otto.host.docker_image_kind",
    "EmbeddedProduct": "otto.host.embedded_kind",
    "KmodTool": "otto.host.kmod_tool_kind",
    "KmodcovTool": "otto.host.kmod_tool_kind",
    "ProductPlan": "otto.host.product",
    "register_product_provider": "otto.host.product",
    "registered_product_providers": "otto.host.product",
    "staged_file": "otto.host.product",
    "staged_path": "otto.host.product",
    "ReadMatch": "otto.host.output_codec",
    "planned_final_path": "otto.host.product",
    "ConsoleRoute": "otto.host.remote_host",
    "Dial": "otto.host.remote_host",
    "OsType": "otto.host.remote_host",
    "RemoteHost": "otto.host.remote_host",
    "Expect": "otto.host.session",
    "HostSession": "otto.host.session",
    "LocalSession": "otto.host.session",
    "SessionManager": "otto.host.session",
    "ShellSession": "otto.host.session",
    "TelnetSession": "otto.host.session",
    "Toolchain": "otto.host.toolchain",
    "ToolchainTool": "otto.host.toolchain",
    "NcListenerCheck": "otto.host.transfer.base",
    "NcPortStrategy": "otto.host.transfer.base",
    "TransferProgressHandler": "otto.host.transfer.base",
    "EmbeddedFileTransfer": "otto.host.transfer.embedded_base",
    "make_rich_progress_handler": "otto.host.transfer.progress",
    "make_transfer_progress": "otto.host.transfer.progress",
    "TransferBackendError": "otto.host.transfer.registry",
    "TransferConstructionError": "otto.host.transfer.registry",
    "TransferMetadata": "otto.host.transfer.registry",
    "build_transfer_backend": "otto.host.transfer.registry",
    "register_transfer_backend": "otto.host.transfer.registry",
    "HopTransport": "otto.host.transport",
    "UnixHost": "otto.host.unix_host",
    "Userland": "otto.host.userland",
    "CommandResult": "otto.result",
    "Results": "otto.result",
    "EmbeddedHostSpec": "otto.host.specs",
    "HostSpec": "otto.host.specs",
    "PowerControlSpec": "otto.host.specs",
    "UnixHostSpec": "otto.host.specs",
}


def __getattr__(name: str) -> object:
    """PEP 562 lazy resolver for otto.host's public exports."""
    import importlib

    if name in _LAZY_ATTRS:
        return getattr(importlib.import_module(_LAZY_ATTRS[name]), name)
    if name == "DeclaredProduct":
        from .declared_product import REMOVED_MESSAGE

        raise ImportError(REMOVED_MESSAGE, name=name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    """Include the lazy exports in dir()/tab-completion; the module dict holds none of them."""
    return sorted(set(globals()) | set(_LAZY_ATTRS))


__all__ = [
    "ArtifactProduct",
    "BaseHost",
    "BashFrame",
    "CommandFrame",
    "CommandPowerConfig",
    "CommandResult",
    "ConnectionManager",
    "ConsoleRoute",
    "Consume",
    "Convert",
    "DeclaredEntry",
    "DevTool",
    "DevToolProvider",
    "Dial",
    "DockerContainerHost",
    "DockerImageProduct",
    "Element",
    "EmbeddedFileTransfer",
    "EmbeddedHost",
    "EmbeddedHostSpec",
    "EmbeddedProduct",
    "Expect",
    "FlatPreferences",
    "HopTransport",
    "Host",
    "HostBuild",
    "HostCapabilities",
    "HostClassEntry",
    "HostContext",
    "HostKeyRefusal",
    "HostKeyRefusedError",
    "HostLoopError",
    "HostLoopForcedError",
    "HostReadiness",
    "HostSession",
    "HostSpec",
    "HostSpecInContext",
    "HostValidationError",
    "KmodProduct",
    "KmodTool",
    "KmodcovTool",
    "LocalHost",
    "LocalSession",
    "Mount",
    "MountNotFoundError",
    "NcListenerCheck",
    "NcPortStrategy",
    "Omit",
    "OptionSupport",
    "OsProfile",
    "OsType",
    "Pass",
    "PosixFileOps",
    "PosixPrivilege",
    "PowerConstructionError",
    "PowerControlError",
    "PowerControlSpec",
    "PowerController",
    "PowerEnv",
    "PowerState",
    "Product",
    "ProductPlan",
    "ProductProvider",
    "ProfileContext",
    "ProfileFields",
    "RawFrame",
    "RawLandingError",
    "ReadMatch",
    "RemoteHost",
    "Resolve",
    "Results",
    "RuntimeOnly",
    "SessionEnds",
    "SessionIdentity",
    "SessionManager",
    "SessionMarkers",
    "SessionNameInUseError",
    "SessionSetupError",
    "ShellCommand",
    "ShellProduct",
    "ShellSession",
    "ShellTool",
    "SuppressCommandOutput",
    "SwitchedSessionEndedError",
    "TelnetSession",
    "TermBackendError",
    "TermConstructionError",
    "TermContext",
    "TermMetadata",
    "Toolchain",
    "ToolchainTool",
    "TransferBackendError",
    "TransferConstructionError",
    "TransferMetadata",
    "TransferProgressHandler",
    "UnixHost",
    "UnixHostSpec",
    "UnsupportedOptionError",
    "UserSupport",
    "Userland",
    "WorkShellLines",
    "ZephyrFrame",
    "ZephyrHost",
    "build_command_frame",
    "build_host_class",
    "build_os_profile",
    "build_power_controller",
    "build_term_backend",
    "build_transfer_backend",
    "check_data_profiles",
    "check_os_profile",
    "create_host_from_dict",
    "get_host_class",
    "get_os_profile",
    "host_context",
    "host_identity",
    "is_dry_run",
    "make_rich_progress_handler",
    "make_transfer_progress",
    "mount_for",
    "planned_final_path",
    "power_control_from_spec",
    "register_command_frame",
    "register_dev_tool_provider",
    "register_host_class",
    "register_os_profile",
    "register_power_controller",
    "register_product_provider",
    "register_term_backend",
    "register_transfer_backend",
    "registered_dev_tool_providers",
    "registered_product_providers",
    "resolve_os_profile",
    "staged_file",
    "staged_path",
    "validate_host_dict",
]
