"""scp's get moves several files over one ``scp -f`` channel, and reports exactly what it did.

Every scp channel costs the device an ``scp`` process and the link several
round trips, and ``asyncssh.scp`` opens one per source, so a 200-file get paid
200 of them (#455). A concurrent get of plain-word sources now sends them as
one multi-word remote source per batch, cut by
:func:`~otto.host.transfer.scp.plan_get_batches`. What it must not change: the
words the device's shell reads (#1671 stays exactly as open as it was), the
missing-directory target (#1842), the per-file results and messages, and one
progress bar per file.
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import asyncssh
import pytest

from otto.host.options import ScpOptions
from otto.host.transfer.scp import GET_BATCH_COMMAND_BYTES, ScpFileTransfer, plan_get_batches
from otto.utils import Status


class _Connections:
    def __init__(self, conn: object) -> None:
        self.conn = conn

    async def ssh(self) -> object:
        return self.conn


def _backend(conn: object, **options: Any) -> ScpFileTransfer:
    return ScpFileTransfer(
        connections=_Connections(conn),  # type: ignore[arg-type]
        name="dut",
        exec_cmd=AsyncMock(),
        scp_options=ScpOptions(**options),
        userland=None,
    )


class _ScpRecorder:
    """Stands in for ``asyncssh.scp``: keeps each call, drives its progress, fails on cue."""

    def __init__(self, *, fail_batches_with: str | None = None) -> None:
        self.calls: list[tuple[Any, Any]] = []
        self.fail_batches_with = fail_batches_with

    async def __call__(self, srcpaths: Any, dstpath: Any, **kwargs: Any) -> None:
        self.calls.append((srcpaths, dstpath))
        words = srcpaths[1].split(" ")
        failing = self.fail_batches_with is not None and len(words) > 1
        if failing and any(Path(w).name == self.fail_batches_with for w in words):
            raise asyncssh.SFTPFailure("scp: no such file")
        handler = kwargs.get("progress_handler")
        for word in words:
            name = Path(word).name.encode()
            if handler is not None:
                handler(name, str(Path(dstpath) / Path(word).name).encode(), 0, 4)
                handler(name, str(Path(dstpath) / Path(word).name).encode(), 4, 4)


def _remote(n: int) -> list[Path]:
    return [Path(f"/var/log/f{i:03d}.log") for i in range(n)]


# --- the plan -----------------------------------------------------------------


def test_plain_sources_are_cut_in_order_into_at_most_limit_batches(tmp_path: Path) -> None:
    batches = plan_get_batches(_remote(10), dest_dir=tmp_path, limit=4)
    assert batches == [_remote(10)[0:3], _remote(10)[3:6], _remote(10)[6:9], _remote(10)[9:10]]


@pytest.mark.parametrize(
    "odd",
    ["/log/a b.log", "/log/x;touch INJ", "~/a.log", "/log/*.log", "-a.log", "/log/q'uote", "/"],
)
def test_a_source_the_shell_would_read_differently_is_never_batched(
    odd: str, tmp_path: Path
) -> None:
    """Unquoted, as the per-file get sends it (#1671): only words the shell leaves alone batch."""
    batches = plan_get_batches([Path(odd), *_remote(4)], dest_dir=tmp_path, limit=1)
    assert [Path(odd)] in batches
    assert _remote(4) in batches


def test_sources_sharing_a_basename_are_never_batched(tmp_path: Path) -> None:
    twins = [Path("/a/same.log"), Path("/b/same.log")]
    batches = plan_get_batches([*twins, *_remote(2)], dest_dir=tmp_path, limit=1)
    assert batches == [_remote(2), [twins[0]], [twins[1]]]


def test_a_missing_destination_directory_batches_nothing(tmp_path: Path) -> None:
    """A batch targets the directory; one file to a missing one would land AS it (#1842)."""
    batches = plan_get_batches(_remote(5), dest_dir=tmp_path / "missing", limit=1)
    assert batches == [[src] for src in _remote(5)]


def test_a_batch_is_cut_before_its_command_line_grows_past_the_cap(tmp_path: Path) -> None:
    long = [Path("/" + "d" * 200 + f"/f{i:04d}") for i in range(300)]
    batches = plan_get_batches(long, dest_dir=tmp_path, limit=1)
    assert len(batches) > 1
    assert [src for batch in batches for src in batch] == long
    for batch in batches:
        assert len(" ".join(str(src) for src in batch).encode()) <= GET_BATCH_COMMAND_BYTES


# --- the get ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_get_sends_each_batch_as_one_scp_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    recorder = _ScpRecorder()
    monkeypatch.setattr(asyncssh, "scp", recorder)
    conn = object()
    files = _remote(8)
    result = await _backend(conn, max_concurrent_transfers=2).get_files(
        src_files=files, dest_dir=tmp_path, show_progress=False
    )
    assert result.is_ok, result.msg
    assert recorder.calls == [
        ((conn, " ".join(str(src) for src in files[:4])), tmp_path),
        ((conn, " ".join(str(src) for src in files[4:])), tmp_path),
    ]
    assert list(result.value) == files
    assert {src: r.value for src, r in result.value.items()} == {
        src: tmp_path / src.name for src in files
    }


@pytest.mark.asyncio
async def test_no_concurrent_still_gets_one_file_per_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    recorder = _ScpRecorder()
    monkeypatch.setattr(asyncssh, "scp", recorder)
    conn = object()
    files = _remote(3)
    await _backend(conn).get_files(
        src_files=files, dest_dir=tmp_path, show_progress=False, concurrent=False
    )
    assert recorder.calls == [((conn, str(src)), tmp_path / src.name) for src in files]


@pytest.mark.asyncio
async def test_a_failed_batch_reports_what_the_per_file_get_reports(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The batch fails; its files are fetched one by one, and each answers for itself."""
    recorder = _ScpRecorder(fail_batches_with="f001.log")
    monkeypatch.setattr(asyncssh, "scp", recorder)
    conn = object()
    files = _remote(4)
    result = await _backend(conn, max_concurrent_transfers=2).get_files(
        src_files=files, dest_dir=tmp_path, show_progress=False
    )
    assert result.is_ok, result.msg
    batches = [((conn, " ".join(map(str, files[:2]))), tmp_path)]
    batches.append(((conn, " ".join(map(str, files[2:]))), tmp_path))
    redo = [((conn, str(src)), tmp_path / src.name) for src in files[:2]]
    assert sorted(map(repr, recorder.calls)) == sorted(map(repr, batches + redo)), (
        "both batches tried once, and only the failed one's files fetched one by one"
    )


@pytest.mark.asyncio
async def test_each_file_keeps_one_progress_handler_through_a_batch_and_its_redo(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """One bar per file: the batch routes each file's bytes to that file's handler, and a
    redo reuses it rather than making a second."""
    made: list[list[tuple[str, int, int]]] = []

    def factory() -> Any:
        seen: list[tuple[str, int, int]] = []
        made.append(seen)
        return lambda src, dst, done, total: seen.append((src, done, total))

    class _ProgressThenFail(_ScpRecorder):
        async def __call__(self, srcpaths: Any, dstpath: Any, **kwargs: Any) -> None:
            self.calls.append((srcpaths, dstpath))
            words = srcpaths[1].split(" ")
            handler = kwargs["progress_handler"]
            for word in words:
                handler(Path(word).name.encode(), b"d", 4, 4)
            if len(words) > 1 and any(Path(w).name == "f002.log" for w in words):
                raise asyncssh.SFTPFailure("scp: lost")

    monkeypatch.setattr(asyncssh, "scp", _ProgressThenFail())
    files = _remote(3)
    backend = _backend(object(), max_concurrent_transfers=1)
    per_file = await backend.run_get(files, tmp_path, progress_factory=factory)
    assert all(r.status is Status.Success for r in per_file.values())
    assert len(made) == 3, f"{len(made)} handlers for 3 files"
    assert sorted(seen[0][0] for seen in made) == ["f000.log", "f001.log", "f002.log"]
    assert all(len(seen) == 2 for seen in made), "each file's handler saw the batch and the redo"


# --- a real asyncssh server ---------------------------------------------------


@contextlib.asynccontextmanager
async def _scp_server(root: Path) -> AsyncIterator[asyncssh.SSHClientConnection]:
    """asyncssh's own scp server on loopback, and a client connection to it.

    It takes one path per ``scp -f``: a batch reads to it as one name nothing
    matches, and it sends nothing. What this proves is the redo against a real
    server, not the batch itself (OpenSSH's and dropbear's ``scp`` take many
    sources, and the bed's conformance cells carry the batch).
    """

    class _Open(asyncssh.SSHServer):
        def begin_auth(self, username: str) -> bool:
            return False

    server = await asyncssh.create_server(
        _Open,
        "127.0.0.1",
        0,
        server_host_keys=[asyncssh.generate_private_key("ssh-ed25519")],
        sftp_factory=True,
        allow_scp=True,
    )
    port = server.sockets[0].getsockname()[1]
    conn = await asyncssh.connect("127.0.0.1", port, known_hosts=None, username="u")
    try:
        yield conn
    finally:
        conn.close()
        await conn.wait_closed()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_a_server_that_refuses_the_batch_still_gets_every_file(tmp_path: Path) -> None:
    remote = tmp_path / "remote"
    remote.mkdir()
    files = []
    for i in range(5):
        src = remote / f"f{i}.bin"
        src.write_bytes(bytes([i]) * 100)
        files.append(src)
    dest = tmp_path / "local"
    dest.mkdir()
    async with _scp_server(remote) as conn:
        result = await asyncio.wait_for(
            _backend(conn).get_files(src_files=files, dest_dir=dest, show_progress=False),
            timeout=30,
        )
    assert result.is_ok, result.msg
    for src in files:
        assert (dest / src.name).read_bytes() == src.read_bytes()


@pytest.mark.asyncio
async def test_a_batch_that_exits_clean_without_sending_every_file_is_redone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """asyncssh's own scp server answers a multi-word source with nothing and exit 0.

    Measured on asyncssh 2.24: the batch "succeeded" and no file landed. A file
    the device never reported sending is not counted as moved.
    """
    calls: list[str] = []

    async def scp(srcpaths: Any, dstpath: Any, **kwargs: Any) -> None:
        calls.append(srcpaths[1])
        words = srcpaths[1].split(" ")
        handler = kwargs["progress_handler"]
        if len(words) == 1 and handler is not None:
            handler(Path(words[0]).name.encode(), b"d", 1, 1)

    monkeypatch.setattr(asyncssh, "scp", scp)
    files = _remote(4)
    result = await _backend(object(), max_concurrent_transfers=1).get_files(
        src_files=files, dest_dir=tmp_path, show_progress=False
    )
    assert result.is_ok, result.msg
    assert calls == [" ".join(map(str, files)), *map(str, files)]
