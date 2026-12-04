"""
Pluggable *binary load* strategy for embedded hosts.

Loading a binary into a device's executable runtime — Zephyr's LLEXT
``llext load_hex`` is the first example — is **not** a file transfer: there is
no destination file or filesystem, the binary goes straight into the kernel's
loader. A :class:`BinaryLoader` is a small **stateless value object** (mirroring
:class:`~otto.host.command_frame.CommandFrame`) that formats the device's
load/unload commands and reads their output. The host executes; the loader never
touches the session.

A project can register additional loaders via :func:`register_binary_loader`
from a ``.otto`` init module — the same extension hook
:func:`otto.host.command_frame.register_command_frame` follows.
"""

import re
from abc import ABC, abstractmethod
from typing import ClassVar

from typing_extensions import override

from ..registry import ClassEntry, Ref, Registry, registration_boundary, resolved


class BinaryLoader(ABC):
    """How to load/unload a binary into an embedded target's runtime."""

    type_name: ClassVar[str]
    """Lab-data string for this loader (e.g. ``'llext-hex'``); unique across loaders."""

    max_unload_rounds: ClassVar[int] = 16
    """Cap on the unload-to-eviction loop the host drives (see
    :meth:`otto.host.embedded_host.EmbeddedHost.unload`). Some loaders (LLEXT)
    refcount a resident binary, so one unload may decrement without evicting."""

    @abstractmethod
    def load_command(self, name: str, payload: bytes) -> str:
        """Return the device command that loads *payload* under *name*."""
        ...

    @abstractmethod
    # DEBT(no-tuple-return): (ok, detail) is a Result in disguise.
    # ast-grep-ignore: no-tuple-return
    def check_loaded(self, output: str) -> tuple[bool, str]:
        """Return ``(ok, reason)`` from a load command's output.

        ``reason`` is the failure text when ``ok`` is False, ``""`` otherwise.
        """
        ...

    @abstractmethod
    def unload_command(self, name: str) -> str:
        """Return the device command that unloads (one round of) *name*."""
        ...

    @abstractmethod
    def is_fully_unloaded(self, output: str) -> bool:
        """Return True when an unload round's output shows *name* no longer resident."""
        ...

    @abstractmethod
    def list_command(self) -> str:
        """Return the device command that lists resident binaries."""
        ...

    @abstractmethod
    def is_loaded(self, name: str, output: str) -> bool:
        """Return True when *output* (from :meth:`list_command`) shows *name* resident."""
        ...

    @abstractmethod
    def call_command(self, name: str, fn: str) -> str:
        """Return the device command that calls exported function *fn* of *name*."""
        ...

    def reports_not_loaded(self, output: str, name: str) -> bool:  # noqa: ARG002 — the override's parameters; this conservative default reads neither
        """Return True when *output* (from :meth:`call_command`) says *name* is not resident.

        A positive match only: a loader that cannot recognise its device's
        "not loaded" answer keeps this default, and every call it makes is
        judged on its status alone.
        """
        return False


class LlextHexLoader(BinaryLoader):
    """Zephyr LLEXT shell loader: ``llext load_hex`` / ``llext unload``.

    ``load_hex`` takes the hex-encoded ELF inline as one shell-command argument.
    LLEXT refcounts a resident extension, so a full eviction may need several
    ``unload`` rounds — :meth:`is_fully_unloaded` is True only once the shell
    reports ``No such extension``.
    """

    type_name = "llext-hex"

    @override
    def load_command(self, name: str, payload: bytes) -> str:
        return f"llext load_hex {name} {payload.hex()}"

    @override
    # DEBT(no-tuple-return): sibling implementation of the same ABC method.
    # ast-grep-ignore: no-tuple-return
    def check_loaded(self, output: str) -> tuple[bool, str]:
        ok = "Successfully loaded extension" in output
        return (True, "") if ok else (False, output.strip())

    @override
    def unload_command(self, name: str) -> str:
        return f"llext unload {name}"

    @override
    def is_fully_unloaded(self, output: str) -> bool:
        return "No such extension" in output

    @override
    def list_command(self) -> str:
        return "llext list"

    @override
    def is_loaded(self, name: str, output: str) -> bool:
        """Match *name* as a whole token, so ``cov_ext_two`` is not ``cov_ext``.

        The shell prints one name per line today and may print a table
        tomorrow; a token match reads both, where a substring test would
        claim a longer extension's name as this one's.
        """
        return re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", output) is not None

    @override
    def call_command(self, name: str, fn: str) -> str:
        return f"llext call_fn {name} {fn}"

    @override
    def reports_not_loaded(self, output: str, name: str) -> bool:
        """Match the shell's own line for an absent extension, ``No such extension <name>``.

        Zephyr 3.7 and 4.4 print that line (and return ``-ENOENT``) from
        ``llext call_fn`` when no extension of that name is resident. The
        whole line has to match, so ``cov_ext_two``'s absence is not
        ``cov_ext``'s, and the line may follow other output.

        Measured (``llext/shell.c``, 3.7 and 4.4): the shell prints that line
        uncoloured. *output* is a command's ``output``, which the Zephyr frame
        has already cleared of the shell's message-level colouring
        (``otto.host.command_frame.strip_zephyr_levels``), so a build that
        prints the line through ``shell_error`` still reads bare here; this
        reader removes nothing itself.
        """
        line = f"No such extension {name}"
        return any(raw.strip() == line for raw in output.splitlines())


def _check_loader_class(type_name: str, cls: object) -> None:
    """Refuse anything but a :class:`BinaryLoader` subclass whose ``type_name`` is its name.

    One check, two call sites: ``validate`` runs it on a class registered
    eagerly, ``check_resolved`` on the class a ``Ref`` names, once imported.
    """
    if not (isinstance(cls, type) and issubclass(cls, BinaryLoader)):
        raise TypeError(
            f"register_binary_loader({type_name!r}): {cls!r} is not a BinaryLoader subclass"
        )
    if cls.type_name != type_name:
        raise ValueError(
            f"register_binary_loader: type_name {type_name!r} doesn't match "
            f"{cls.__name__}.type_name = {cls.type_name!r}"
        )


def _validate_loader_entry(
    type_name: str, entry: "ClassEntry[BinaryLoader]", _proposed: object
) -> None:
    if not isinstance(entry.cls, Ref):
        _check_loader_class(type_name, entry.cls)


LOADER_CLASSES: "Registry[ClassEntry[BinaryLoader]]" = Registry(
    "binary loader",
    entry=ClassEntry,
    register_hint="otto.host.binary_loader.register_binary_loader()",
    validate=_validate_loader_entry,
    check_resolved=lambda name, entry: _check_loader_class(name, resolved(entry.cls)),
)
"""The binary-loader classes lab data can name, keyed by loader name."""
LOADER_CLASSES.register(
    name="llext-hex", entry=ClassEntry(cls=Ref(target="otto.host.binary_loader:LlextHexLoader"))
)


@registration_boundary
def register_binary_loader(
    type_name: str, cls: "type[BinaryLoader] | Ref", *, overwrite: bool = False
) -> None:
    """Make a custom :class:`BinaryLoader` subclass available to lab data.

    Call from an init module listed in ``.otto/settings.toml`` — the same
    pattern :func:`otto.host.command_frame.register_command_frame` follows.
    *cls* may be a :class:`~otto.registry.Ref` (``"module:Class"``), imported
    and checked when lab data first builds the loader.

    *overwrite* replaces an existing registration under *type_name*
    deliberately (e.g. a built-in); by default a duplicate name raises.

    Raises
    ------
    TypeError
        If *cls* is not a :class:`BinaryLoader` subclass.
    ValueError
        If *type_name* doesn't match ``cls.type_name``.
    """
    LOADER_CLASSES.register(name=type_name, entry=ClassEntry(cls=cls), overwrite=overwrite)


def build_binary_loader(type_name: str) -> BinaryLoader:
    """Construct the :class:`BinaryLoader` registered under *type_name*."""
    return resolved(LOADER_CLASSES.get(type_name).cls)()
