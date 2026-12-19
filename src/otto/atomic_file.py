"""Replace a file so a reader sees the old content or the new, never a mix: standard library only.

:func:`write_then_rename` mirrors :func:`otto.utils.atomic_write_bytes`, otto's
write-then-rename decision, for the completion leaves, which may not import
:mod:`otto.utils` (it would cost a TAB its imports). Change both or neither:
``tests/unit/subcache/test_atomic_file.py`` drives both through the same
inputs. A mirror rather than a shared core, so a command that writes a file
loads no module it did not load before.

A leaf on purpose: a TAB may reach it, so it imports ``os`` and nothing else at
run time (no ``tempfile``, no ``pathlib``). ``tests/unit/test_shim.py`` pins it.
"""

import os

_CREATE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
_CREATE_ATTEMPTS = 100
"""How many unique names to try before giving up, as ``tempfile.mkstemp`` does."""


def _create_temporary(directory: str, name: str, dir_fd: "int | None") -> "tuple[int, str]":
    """Create a mode-0600 file ``.<name>.<random>.tmp`` in *directory*; return its fd and path.

    With *dir_fd*, the directory is that open directory and the path returned
    is relative to it.
    """
    for _ in range(_CREATE_ATTEMPTS):
        tmp = os.path.join(directory, f".{name}.{os.urandom(6).hex()}.tmp")
        try:
            return os.open(tmp, _CREATE_FLAGS, 0o600, dir_fd=dir_fd), tmp
        except FileExistsError:
            continue
    raise FileExistsError(f"no unique temporary name for {name!r} in {directory}")


def write_then_rename(
    path: str,
    data: bytes,
    *,
    pending: "set[str] | None" = None,
    dir_fd: "int | None" = None,
    durable: bool = True,
) -> None:
    """Replace *path*'s content with *data*: a unique temporary beside it, then a rename.

    Mirrors :func:`otto.utils.atomic_write_bytes` with its defaults (no
    *preserve*, *follow_umask* or *exclusive*, and *path* used as given
    rather than resolved through a symlink): a mode-0600 temporary in
    *path*'s directory (two writers never share a name, and a rename is
    atomic only within one filesystem), every byte written (a short write is
    resumed) and ``fsync``'d before the rename, so a crash cannot leave an
    empty file in place. On any failure, ``KeyboardInterrupt`` included, the
    temporary is removed and *path* is untouched. The directory must exist.
    *pending* holds the temporary's name while it exists, for a caller that
    may leave by ``os._exit`` mid-write and must remove it first.

    Two keywords :func:`otto.utils.atomic_write_bytes` does not have, for the
    refresher's lock (``otto.subcache_refresh``) alone, and outside the
    mirror: *dir_fd*, an open directory *path* is relative to, so the write
    lands in that directory even when its name was given to another one
    meanwhile (a lock taken over); and *durable* ``False``, which skips the
    ``fsync`` (a lock's files need no durability: one emptied by a crash
    reads as a lock with no owner, which the stale-lock rule recovers).

    Raises:
        OSError: the temporary cannot be created, written or renamed.
    """
    directory, name = os.path.split(path)
    fd, tmp = _create_temporary(directory or os.curdir, name, dir_fd)
    if pending is not None:
        pending.add(tmp)
    try:
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view) :]
            if durable:
                os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        # Including KeyboardInterrupt: a temporary left beside the file is
        # litter every later reader of the directory has to ignore. No
        # contextlib.suppress: that import would be paid on a TAB.
        try:
            os.unlink(tmp, dir_fd=dir_fd)
        except OSError:
            pass  # the original error is the one to report
        raise
    finally:
        if pending is not None:
            pending.discard(tmp)
