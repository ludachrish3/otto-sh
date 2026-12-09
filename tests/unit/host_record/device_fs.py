"""Zephyr's ``fs`` shell commands, as otto's console transfer types them on a device line.

Each command is recognised by its whole text, a copy of what the product's
filesystem builds (``otto.host.embedded_filesystem.EmbeddedFileSystem``:
``write_command``, ``trunc_command``, ``read_command``, ``rm_command``); a
test drives the product's builders and compares. The effect is applied to the
device's files in the world's file model, as root: a Zephyr ``fs`` has no
users, so every node a device holds is declared root's, and no row reads an
owner or a mode from it.

Sources (Zephyr 3.7, ``~/zephyrproject-v3_7/zephyr``):

- ``subsys/fs/shell.c``: ``cmd_write`` (opens with ``FS_O_CREATE | FS_O_WRITE``,
  seeks to ``-o``, writes; "Failed to open %s (%d)" and ``-ENOEXEC``),
  ``cmd_trunc`` (opens with ``FS_O_WRITE`` only, "Failed to open %s (%d)" /
  "Failed to truncate %s (%d)"), ``cmd_read`` ("Failed to obtain file %s (err:
  %d)", "Not a file %s", "File size: %zd", then lines of ``%08X  `` and
  ``%02X `` per byte, padding, one space and the ASCII gutter, ``.`` outside 32..127),
  ``cmd_rm`` ("Failed to remove %s (%d)"). Every failure returns ``-ENOEXEC``.
- ``subsys/fs/shell.c:85-110``: ``cwd`` starts at ``/``; ``create_abs_path`` joins a
  relative name to it; every command prints the joined path in its errors.
- ``subsys/shell/shell_cmds.c`` ``cmd_get_retval``: ``retval`` prints the last
  command's return value as ``%d``.
- ``subsys/fs/fs.c`` ``fs_open``: a path under no mount point is ``-ENOENT``
  (``fs_get_mnt_point``) after a ``LOG_ERR("mount point not found!!")``.
- ``subsys/fs/littlefs_fs.c`` ``lfs_to_errno``: a missing entry is ``-ENOENT``,
  a directory ``-EISDIR``.

Not rendered (answer not verified): the ``<err> fs: ...`` log lines a device
prints through its log backend beside a failure, their colour, and whether
littlefs answers a missing parent directory with ``-ENOENT`` (taken as the
missing-entry case). A truncate beyond the end pads with zero bytes (POSIX
ftruncate; littlefs's ``lfs_file_truncate``: answer not verified). ``fs rm`` of an empty
directory succeeds on a device (littlefs unlinks it); the model's unlink rule is used as it
stands, and otto never sends it: answer not verified.
"""

import errno
from typing import TYPE_CHECKING

from ._files import (
    ROOT,
    DeniedError,
    IsDirectoryError,
    MissingError,
    NotDirectoryError,
    NotEmptyError,
)
from ._record import GET, PUT
from ._shell import Script

if TYPE_CHECKING:
    from ._world import World

STEPS = ("device-fs-write", "device-fs-trunc", "device-fs-read", "device-fs-rm")

ENOEXEC = -errno.ENOEXEC
"""What every failing ``fs`` command returns to the shell (``retval``)."""

_PATH = r"\S+"
_COUNT = r"[0-9]+"
_HEX = r"(?:[0-9a-f]{2}(?: [0-9a-f]{2})*)?"
"""The chunk's bytes; empty only for an empty file, which the product writes as one
``fs write <path> -o 0 `` (``ConsoleFileTransfer._write_pass``, ``range(1)``)."""

WRITE = "fs write {path} -o {offset} {hexbytes}"
TRUNC = "fs trunc {path} {length}"
READ = "fs read {path}"
RM = "fs rm {path}"


START_CWD = "/"
"""The ``fs`` shell's working directory at boot (subsys/fs/shell.c:85, ``cwd[] = "/"``).
otto never types ``fs cd``, so it stays there."""


def absolute(name: str, cwd: str = START_CWD) -> str:
    """``create_abs_path`` (subsys/fs/shell.c:87): an absolute name as given; a relative one
    joined to *cwd* with one ``/`` (no doubled slash at the root)."""
    if name.startswith("/"):
        return name
    return f"/{name}" if cwd == "/" else f"{cwd}/{name}"


def _mounted(world: "World", path: str) -> bool:
    """Whether *path* is strictly under the device's mount point, the world's stated fact."""
    mount = world.mount
    return mount is not None and path.startswith(mount.rstrip("/") + "/")


def _errno_of(world: "World", path: str, exc: Exception | None = None) -> int:
    if not _mounted(world, path):
        return -errno.ENOENT
    if isinstance(exc, IsDirectoryError):
        return -errno.EISDIR
    if isinstance(exc, NotDirectoryError):
        return -errno.ENOTDIR
    return -errno.ENOENT


def _write(world: "World", holes: dict[str, str]) -> tuple[str, int]:
    holes = {**holes, "path": absolute(holes["path"])}
    path, offset = holes["path"], int(holes["offset"])
    data = bytes(int(b, 16) for b in holes["hexbytes"].split())
    if not _mounted(world, path):
        return f"Failed to open {path} ({-errno.ENOENT})\n", ENOEXEC
    try:
        old = world.files.read(ROOT, path)
        existed = True
    except MissingError:
        old, existed = b"", False
    except (IsDirectoryError, NotDirectoryError) as exc:
        return f"Failed to open {path} ({_errno_of(world, path, exc)})\n", ENOEXEC
    new = old[:offset].ljust(offset, b"\0") + data + old[offset + len(data) :]
    try:
        world.files.write(ROOT, path, new, creat=not existed)
    except (MissingError, NotDirectoryError, DeniedError) as exc:
        return f"Failed to open {path} ({_errno_of(world, path, exc)})\n", ENOEXEC
    return "", 0


def _trunc(world: "World", holes: dict[str, str]) -> tuple[str, int]:
    holes = {**holes, "path": absolute(holes["path"])}
    path, length = holes["path"], int(holes["length"])
    try:
        old = world.files.read(ROOT, path)
    except (MissingError, IsDirectoryError, NotDirectoryError) as exc:
        return f"Failed to open {path} ({_errno_of(world, path, exc)})\n", ENOEXEC
    world.files.write(ROOT, path, old[:length].ljust(length, b"\0"), creat=False)
    return "", 0


def hexdump(data: bytes) -> str:
    """``cmd_read``'s lines for *data*: offset, 16 hex columns, one space, the ASCII gutter."""
    lines = []
    for at in range(0, len(data), 16):
        chunk = data[at : at + 16]
        cols = "".join(f"{b:02X} " for b in chunk) + "   " * (16 - len(chunk))
        gutter = "".join("." if b < 32 or b > 127 else chr(b) for b in chunk)
        lines.append(f"{at:08X}  {cols} {gutter}\n")
    return "".join(lines)


def _read(world: "World", holes: dict[str, str]) -> tuple[str, int]:
    holes = {**holes, "path": absolute(holes["path"])}
    path = holes["path"]
    try:
        node = world.files.stat(ROOT, path)
    except (MissingError, NotDirectoryError) as exc:
        return f"Failed to obtain file {path} (err: {_errno_of(world, path, exc)})\n", ENOEXEC
    if node.kind != "f":
        return f"Not a file {path}\n", ENOEXEC
    return f"File size: {len(node.data)}\n" + hexdump(node.data), 0


def _rm(world: "World", holes: dict[str, str]) -> tuple[str, int]:
    holes = {**holes, "path": absolute(holes["path"])}
    path = holes["path"]
    try:
        world.files.unlink(ROOT, path)
    except (MissingError, IsDirectoryError, NotDirectoryError, NotEmptyError, DeniedError) as exc:
        return f"Failed to remove {path} ({_errno_of(world, path, exc)})\n", ENOEXEC
    return "", 0


SCRIPTS = (
    Script(
        "device-fs-write",
        WRITE,
        _write,  # type: ignore[arg-type] -- a device answer takes the world, not a Shell
        holes={"path": _PATH, "offset": _COUNT, "hexbytes": _HEX},
        carries=("path", PUT),
    ),
    Script("device-fs-trunc", TRUNC, _trunc, holes={"path": _PATH, "length": _COUNT}),  # type: ignore[arg-type]
    Script("device-fs-read", READ, _read, holes={"path": _PATH}, carries=("path", GET)),  # type: ignore[arg-type]
    Script("device-fs-rm", RM, _rm, holes={"path": _PATH}),  # type: ignore[arg-type]
)


def recognise(line: str) -> tuple[Script, dict[str, str]] | None:
    """The ``fs`` command whose whole text is *line*, and its holes."""
    for script in SCRIPTS:
        match = script.pattern.fullmatch(line)
        if match is not None:
            return script, match.groupdict()
    return None
