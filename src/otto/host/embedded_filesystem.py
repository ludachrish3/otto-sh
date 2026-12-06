"""
On-device filesystem abstraction for :class:`~otto.host.embedded_host.EmbeddedHost`.

Embedded targets are not homogeneous: a Zephyr build may expose FAT on a RAM
disk, LittleFS on simulated flash, or no filesystem at all. Console file
transfer, the disk-equivalent monitor parser, and lab-data validation all
need to know *which* of those a host has — not just "embedded yes/no". This
module is otto's typed representation of that fact.

Each subclass is a small, stateless value object: it carries the mount path,
the optional ``fs mount …`` command needed to bring the FS up, and the
command-formation hooks (``read_command``, ``write_command``, etc.) that
:class:`~otto.host.transfer.EmbeddedFileTransfer` and the embedded
monitor's disk parser call when they need to drive the device shell. The
defaults assume the stock Zephyr ``fs`` shell; a custom filesystem can
override any subset of the hooks.

Lab data declares the variant by string — ``"filesystem": "fat-ram"`` etc. —
and :func:`otto.host.factory.create_host_from_dict` instantiates the
right class. A project can register additional types via
:func:`register_filesystem`; see :doc:`/extend/extending-embedded`
for the extension walkthrough.

Built-in variants
-----------------

- :class:`NoFileSystem` (``"none"``) — the host has no on-device FS. Console
  transfer fails fast with a clear error; the disk parser yields nothing.
- :class:`FatRamFileSystem` (``"fat-ram"``) — FAT on a RAM disk, mounted at
  ``/RAM:``. Used by the ``zephyr37_fat`` test target. Requires an explicit
  ``fs mount fat /RAM:`` because Zephyr 3.7's ``zephyr,fstab`` does not bind
  to FAT.
- :class:`LittleFsFileSystem` (``"littlefs"``) — LittleFS on simulated
  flash, mounted at ``/lfs``. Auto-mounted via ``zephyr,fstab``, so no
  ``mount_cmd``.
"""

from abc import ABC
from typing import ClassVar

from ..registry import ClassEntry, Ref, Registry, registration_boundary, resolved

__all__ = ["EmbeddedFileSystem", "register_filesystem"]


class EmbeddedFileSystem(ABC):
    """Abstract base for on-device filesystem variants.

    Concrete subclasses set the class-level constants (``type_name``,
    ``mount``, ``mount_cmd``) and may override the command-formation methods
    if their target shell uses a different syntax than stock Zephyr ``fs``.

    Default command hooks
    ---------------------
    The default ``*_command`` methods assume the Zephyr ``fs`` shell. A
    project introducing a vendor filesystem with different syntax (e.g.
    ``myfs read`` instead of ``fs read``) should override only the relevant
    methods; the transfer code and monitor parser call these methods
    rather than hardcoding the literal command strings, so the seam is real.
    """

    type_name: ClassVar[str]
    """Lab-data string for this variant (e.g. ``'fat-ram'``).

    Looked up against ``FILESYSTEM_CLASSES`` by the host factory.
    Must be unique across all registered subclasses.
    """

    mount: ClassVar[str | None]
    """Mount path of this filesystem on the device, or ``None`` when the
    target has no FS. Also used as the default ``default_dest_dir`` for an
    :class:`~otto.host.embedded_host.EmbeddedHost` that doesn't override it
    explicitly."""

    mount_cmd: ClassVar[str | None] = None
    """Optional one-shot ``fs mount …`` command. Needed for filesystems
    Zephyr cannot auto-mount via ``zephyr,fstab`` (notably FAT, in 3.7 LTS).
    ``None`` for auto-mounted filesystems and for :class:`NoFileSystem`."""

    @property
    def supports_transfer(self) -> bool:
        """True when console file transfer can target this filesystem.

        Equivalent to ``mount is not None`` — every FS with a mount path
        supports ``fs read`` / ``fs write``; a :class:`NoFileSystem` host
        does not.
        """
        return self.mount is not None

    @property
    def supports_disk_metric(self) -> bool:
        """True when ``fs statvfs`` is reachable on this filesystem.

        Defaults to ``supports_transfer`` because every Zephyr ``fs`` shell
        with a mount also exposes ``fs statvfs``. Override to ``False`` on
        a custom filesystem that lacks the statvfs subcommand.
        """
        return self.supports_transfer

    # -- Command-formation hooks -------------------------------------------------

    def read_command(self, path: str) -> str:
        """Render the shell command that reads *path* as a hexdump."""
        return f"fs read {path}"

    def write_command(self, path: str, *, offset: int, hexbytes: str) -> str:
        """Render the chunked-write command for *path*.

        *hexbytes* is the already-space-separated lower-case hex of the
        chunk (e.g. ``"41 42 43"``). Zephyr 3.7's ``fs write`` requires the
        ``-o <offset>`` flag for positional offset (live-verified, see
        :mod:`otto.host.transfer`); a vendor FS that uses a
        positional offset can override this method.
        """
        return f"fs write {path} -o {offset} {hexbytes}"

    def rm_command(self, path: str) -> str:
        """Render the command that removes *path*."""
        return f"fs rm {path}"

    def trunc_command(self, path: str, *, length: int) -> str | None:
        """Render the command that truncates *path* to *length* bytes.

        A console ``put`` writes the file and then truncates it to the written
        length, so a longer previous file leaves no stale tail and no failing
        ``fs rm`` is issued on the sunny-day path. Return ``None`` when the
        device shell has no truncate: the put then removes the destination and
        writes the whole file from the start. A shell whose truncate fails (or
        is missing) but that still returns a command gets the same
        remove-then-write once per put, after one failing command and a double
        write.
        """
        return f"fs trunc {path} {length}"

    def ls_command(self, path: str) -> str:
        """Render the command that lists *path*."""
        return f"fs ls {path}"

    def mount_probe_command(self) -> str | None:
        """Render the read-only command that shows whether :attr:`mount` is mounted.

        ``None`` when there is no mount. Default: ``fs ls /``. Zephyr lists
        the VFS root from its mount table, before any mount-point lookup, so
        the listing names every mounted filesystem and logs nothing for one
        that is not. ``fs statvfs`` on an unmounted path would make the
        device log ``<err> fs: mount point not found!!`` (#1684). Read the
        output with :meth:`lists_mount`.
        """
        if self.mount is None:
            return None
        return self.ls_command("/")

    def lists_mount(self, listing: str) -> bool:
        """Whether *listing*, the output of :meth:`mount_probe_command`, names :attr:`mount`.

        Zephyr prints each mount point as the last field of its line, with a
        trailing ``/``: ``RAM:/`` for ``/RAM:``, ``lfs/`` for ``/lfs``
        (``0 lfs/`` on Zephyr 4.4, which adds a size column).
        """
        if self.mount is None:
            return False
        wanted = self.mount.strip("/")
        return any(
            fields[-1].rstrip("/") == wanted
            for fields in (line.split() for line in listing.splitlines())
            if fields
        )

    def statvfs_command(self) -> str | None:
        """Render the filesystem usage stats command, or ``None`` when unavailable.

        No FS or no statvfs builtin → ``None``. Default: ``None`` when no mount,
        ``fs statvfs <mount>`` otherwise.
        """
        if not self.supports_disk_metric or self.mount is None:
            return None
        return f"fs statvfs {self.mount}"


class NoFileSystem(EmbeddedFileSystem):
    """The target has no on-device filesystem.

    Set as the default for an :class:`~otto.host.embedded_host.EmbeddedHost`
    when ``"filesystem"`` is absent from lab data. Console transfer and the
    disk parser both short-circuit to a clear no-op / clear error — never
    a hang or a garbled response from running ``fs`` against a target that
    doesn't have it.
    """

    type_name = "none"
    mount = None


class FatRamFileSystem(EmbeddedFileSystem):
    """FAT on a RAM disk, mounted at ``/RAM:``.

    Used by the ``zephyr37_fat`` test target on Zephyr 3.7. The ``mount_cmd`` is
    required because the ``zephyr,fstab`` binding in 3.7 LTS does not
    handle FAT — otto issues ``fs mount fat /RAM:`` once on first transfer.
    """

    type_name = "fat-ram"
    mount = "/RAM:"
    mount_cmd = "fs mount fat /RAM:"


class LittleFsFileSystem(EmbeddedFileSystem):
    """LittleFS on simulated flash, mounted at ``/lfs``.

    Used by the ``zephyr37_lfs`` test target. Auto-mounted via
    ``zephyr,fstab`` at boot, so no ``mount_cmd`` is needed.
    """

    type_name = "littlefs"
    mount = "/lfs"


def _check_filesystem_class(type_name: str, cls: object) -> None:
    """Refuse anything but an :class:`EmbeddedFileSystem` subclass whose ``type_name`` is its name.

    The registry key and the class constant should agree; a mismatch is a
    likely bug. One check, two call sites: ``validate`` runs it on a class
    registered eagerly, ``check_resolved`` on the class a ``Ref`` names.
    """
    if not (isinstance(cls, type) and issubclass(cls, EmbeddedFileSystem)):
        raise TypeError(
            f"register_filesystem({type_name!r}): {cls!r} is not an EmbeddedFileSystem subclass"
        )
    if cls.type_name != type_name:
        raise ValueError(
            f"register_filesystem: type_name {type_name!r} doesn't match "
            f"{cls.__name__}.type_name = {cls.type_name!r}"
        )


def _validate_filesystem_entry(
    type_name: str, entry: "ClassEntry[EmbeddedFileSystem]", _proposed: object
) -> None:
    if not isinstance(entry.cls, Ref):
        _check_filesystem_class(type_name, entry.cls)


FILESYSTEM_CLASSES: "Registry[ClassEntry[EmbeddedFileSystem]]" = Registry(
    "embedded filesystem type",
    entry=ClassEntry,
    register_hint="otto.host.embedded_filesystem.register_filesystem()",
    validate=_validate_filesystem_entry,
    check_resolved=lambda name, entry: _check_filesystem_class(name, resolved(entry.cls)),
)
"""The embedded filesystem classes lab data can name, keyed by type name."""


@registration_boundary
def register_filesystem(
    type_name: str, cls: "type[EmbeddedFileSystem] | Ref", *, overwrite: bool = False
) -> None:
    """Make a custom :class:`EmbeddedFileSystem` subclass available to lab data.

    Call from an init module listed in ``.otto/settings.toml`` — the same
    pattern :func:`otto.monitor.parsers.register_host_parsers` follows.
    Once registered, lab-data entries can reference the subclass by
    *type_name* in the ``filesystem`` field, and
    :func:`otto.host.factory.create_host_from_dict` will instantiate it.

    *cls* may be a :class:`~otto.registry.Ref` (``"module:Class"``), imported
    and checked when lab data first builds the filesystem.

    *overwrite* replaces an existing registration under *type_name*
    deliberately (e.g. a built-in); by default a duplicate name raises.

    Raises
    ------
    TypeError
        If *cls* is not an :class:`EmbeddedFileSystem` subclass.
    ValueError
        If *type_name* doesn't match ``cls.type_name`` (a likely-bug mismatch —
        the registry key and the class constant should agree).
    """
    FILESYSTEM_CLASSES.register(name=type_name, entry=ClassEntry(cls=cls), overwrite=overwrite)


def build_filesystem(type_name: str) -> EmbeddedFileSystem:
    """Construct the :class:`EmbeddedFileSystem` registered under *type_name*.

    Used by :func:`otto.host.factory.create_host_from_dict` to resolve
    the lab-data ``filesystem`` string into a typed instance.

    Raises
    ------
    ValueError
        If *type_name* is not registered. The error lists the currently
        registered types so a typo (``'fatram'`` vs ``'fat-ram'``) is
        diagnosable from the message alone.
    """
    return resolved(FILESYSTEM_CLASSES.get(type_name).cls)()


def _register_builtin_filesystems() -> None:
    for name, target in [
        ("none", "otto.host.embedded_filesystem:NoFileSystem"),
        ("fat-ram", "otto.host.embedded_filesystem:FatRamFileSystem"),
        ("littlefs", "otto.host.embedded_filesystem:LittleFsFileSystem"),
    ]:
        FILESYSTEM_CLASSES.register(name=name, entry=ClassEntry(cls=Ref(target=target)))


_register_builtin_filesystems()
