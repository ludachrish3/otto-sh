"""What a transfer gave back, read the one way the transfer contracts read it.

Shared by the transfer identity contract and the put placement contract: the one call a
fixture makes of ``put`` or ``get``, the local file it sends, whether it answered success
or failure, everything it said, the failed result a control offers, and the local
directory every item and control writes into.
"""

import shutil
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

from otto.host.host import BaseHost
from otto.result import Result, Status
from tests.conformance._file_results import Got, entry_of, failed, keyed_by
from tests.conformance._halves import fresh_dir, local_source
from tests.conformance._options import Refusal, caught_refusal, described, fresh_token
from tests.conformance._owned_files import file_bytes


async def transfer_call(
    host: BaseHost,
    verb: str,
    source: "Path | list[Path]",
    dest_dir: Path,
    user: "str | None",
) -> Result:
    """One ``put`` or ``get`` of *source*, a file or several, into *dest_dir*, naming *user*
    where one is given, with no progress bar: THE ONE CALL a transfer contract makes. Raises
    what it raises.

    Raises:
        TypeError: it returned something other than a result: an error returned is no refusal.
    """
    kwargs: "dict[str, Any]" = {"show_progress": False}
    if user is not None:
        kwargs["user"] = user
    got = await getattr(host, verb)(source, dest_dir, **kwargs)
    if not isinstance(got, Result):
        raise TypeError(f"{verb} returned {type(got).__name__}, which is no Result: {got}")
    return got


async def transfer_for(
    host: BaseHost,
    verb: str,
    source: "Path | list[Path]",
    dest_dir: Path,
    *,
    user: "str | None" = None,
    block: "str | None" = None,
    refusal: "Refusal | None" = None,
    making: "Callable[[], None]" = lambda: None,
) -> Got:
    """:func:`transfer_call` naming *user*, inside ``as_user()`` for *block* where one is
    given: its result, or the error it raised where that is of the class *refusal* names
    (:func:`~tests.conformance._options.caught_refusal`): THE ONE SEQUENCE of a transfer that
    may owe a refusal.

    Any other error is raised as itself, and so is one of entering or leaving the block.
    *making* is called as the transfer is made: a block that is not entered makes none. Only
    these are inside the block, since a fixture's own steps may run on this very host."""

    async def made() -> Got:
        making()
        try:
            return await transfer_call(host, verb, source, dest_dir, user)
        except Exception as error:  # noqa: BLE001 - caught_refusal raises what is not owed
            return caught_refusal(error, refusal)

    if block is None:
        return await made()
    async with host.as_user(user=block):
        return await made()


def token_source(work: Path, name: str, token: str) -> Path:
    """A local file *name* holding :func:`~tests.conformance._owned_files.file_bytes` of
    *token*, in a fresh directory of its own under *work*."""
    return local_source(work / fresh_token(), name, file_bytes(token))


def first_byte_changed(data: bytes) -> bytes:
    """*data* with its first byte changed and nothing else: as many bytes, so only a judge
    that reads them tells the two apart. THE ONE CORRUPTION a control or a modelled device
    offers as wrong bytes. *data* is not empty."""
    return bytes([data[0] ^ 0x01]) + data[1:]


def succeeded(got: Got) -> bool:
    """Whether *got* is a transfer that answered success: ``Success`` itself, never a
    ``Skipped`` that ``Result.is_ok`` also passes."""
    return isinstance(got, Result) and got.status == Status.Success


def transfer_text(got: Got) -> str:
    """Everything a transfer said: its message and each file's, or the error raised."""
    if isinstance(got, BaseException):
        return described(got)
    said = [got.msg]
    if isinstance(got.value, dict):
        said += [one.msg for one in got.value.values() if isinstance(one, Result)]
    return "; ".join(text for text in said if text)


def not_transferred(got: Got) -> str:
    """How a judge words that *got* did not answer success, after what was asked."""
    return f"did not transfer: {transfer_text(got)}"


def judge_transferred(got: Got, label: str, what: str) -> None:
    """*got* is a transfer that answered success."""
    assert succeeded(got), f"{label}: {what} {not_transferred(got)}"


def judge_failed(got: Got, label: str, what: str) -> None:
    """*got* is a transfer that answered failure."""
    assert failed(got), f"{label}: {what} was not refused: {transfer_text(got)}"


def refused_unchanged(got: Got, before: Any, after: Any) -> bool:
    """Whether a put answered failure and left the place as it was: only then is it opened
    up (or the program stopped) and the put repeated. Otherwise the place is no longer the
    fixture's to open, and the judge fails on what was seen."""
    return failed(got) and before is not None and after == before


def moved_exactly(got: Got, sources: "Iterable[Path]") -> bool:
    """Whether *got* answered success, with a success for each of *sources* and no other
    entry."""
    keys = list(sources)
    return (
        succeeded(got)
        and keyed_by(got, keys)
        and all(succeeded(entry_of(got, key)) for key in keys)
    )


def nc_listener_ended(status: str, listener: str = ".+") -> str:
    """nc's put whose remote listener's command ended with *status* before anything was sent, a
    message shape (:func:`~tests.conformance._file_results.shape_pattern`); *status* and
    *listener*, how the message names it, are regexes. THE ONE WORDING of it."""
    return (
        rf"nc put to {{path}}: the listener on {listener} ended before the transfer started: "
        rf"the listener command exited with status {status}"
    )


NC_PUT_REFUSAL = nc_listener_ended(r"[1-9]\d*")
"""nc's put whose listener's redirect onto the destination failed: a nonzero status, since
a netcat that exits 0 without connecting is not a refusal. The same shape for a permission
denial and for a running program's file (measured on the bed)."""

FTP_PUT_REFUSAL = (
    r"cannot write {path}: Waiting for \('1xx',\) but got 553 \[' Could not create file\.'\]\Z"
)
"""ftp's put the server refused to create: its whole ``553`` reply, after the remote path, to
the end of the message. The same for a permission denial and for a running program's file
(measured on the bed)."""


def done_result(source: Path) -> Result:
    """A transfer of *source* that answered success, as a carrier reports one: what a control
    or a modelled device offers as a success."""
    return Result(status=Status.Success, value={source: Result(status=Status.Success)})


def failed_result(source: Path, msg: str) -> Result:
    """A failed transfer of *source* saying *msg*, as a carrier reports one: what a control
    offers as a failure."""
    return Result(
        status=Status.Error, msg=msg, value={source: Result(status=Status.Error, msg=msg)}
    )


def local_bytes(path: Path) -> "bytes | None":
    """What the local file at *path* holds, or ``None`` where no file is there."""
    return path.read_bytes() if path.is_file() else None


def local_files(folder: Path) -> "tuple[tuple[str, bytes | None], ...]":
    """Each name in *folder*, sorted, with its bytes (``None``: not a file)."""
    return tuple((name, local_bytes(folder / name)) for name in local_entries(folder))


def local_entries(folder: Path) -> "list[str]":
    """The names in *folder*, sorted."""
    return sorted(path.name for path in folder.iterdir())


def local_work(tmp_path: Path) -> Iterator[Path]:
    """One local directory for everything an item or a control writes, removed after it.

    The removal is strict: one that fails raises. Run as a fixture's teardown
    (``transfer_work`` in ``tests/conformance/conftest.py``), so its failure is an error of
    its own beside the test's verdict: it never replaces a failed part, and an expected
    failure never absorbs it.
    """
    work = fresh_dir(tmp_path, fresh_token())
    yield work
    shutil.rmtree(work)
