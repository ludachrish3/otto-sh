"""
Unit tests for ConsoleFileTransfer — console file transfer for embedded hosts.

The tests drive the real :class:`ConsoleFileTransfer` against a
``FakeZephyrFs`` double: an in-memory model of a Zephyr target's ``fs`` shell
that interprets ``fs read``/``fs write``/``fs trunc``/``fs rm`` and renders ``fs read``
output in the device's real hexdump format. No connection is involved, so the
hexdump encode/decode and the chunked-write logic are exercised end to end.
"""

from pathlib import Path

import pytest

from otto.host.embedded_filesystem import (
    EmbeddedFileSystem,
    FatRamFileSystem,
    NoFileSystem,
)
from otto.host.transfer import aggregate_transfer, validate_filename_lengths
from otto.host.transfer.console import (
    _NO_FILESYSTEM_MSG,
    _WRITE_CHUNK,
    ConsoleFileTransfer,
    _label_errno,
)
from otto.host.transfer.tftp import _TftpFileTransfer
from otto.result import CommandResult
from otto.utils import Status
from tests._fixtures.progress import ProgressEvent, assert_progress_invariants

# A Zephyr filesystem mount path — the destination directory for `put`.
RAM = Path("/RAM:")


def _cs(command: str, output: str, status: Status, retcode: int) -> CommandResult:
    """Build a :class:`~otto.result.CommandResult` mirroring the device shell's reply.

    The console backend reads the command output from ``.value``; this keeps the
    same positional ``(command, output, status, retcode)`` call shape the
    ``FakeZephyrFs`` uses, mapping ``output`` onto ``value``.
    """
    return CommandResult(command=command, output=output, status=status, retcode=retcode)


def _sm(result) -> tuple[Status, str]:
    """Unwrap ``(status, msg)`` from a transfer aggregate :class:`~otto.result.Result`."""
    return result.status, result.msg


def _pf(per_file: dict, src: Path) -> tuple[Status, str]:
    """Unwrap the single per-file ``(status, msg)`` from a ``_run_*`` mapping."""
    r = per_file[src]
    return r.status, r.msg


# ---------------------------------------------------------------------------
# Test double: an in-memory Zephyr `fs` shell
# ---------------------------------------------------------------------------


def _hexdump(data: bytes) -> str:
    """Render bytes as a Zephyr ``fs read`` hexdump (16 bytes/line, tab gutter)."""
    if not data:
        return ""
    lines = []
    for off in range(0, len(data), 16):
        chunk = data[off : off + 16]
        hexpart = " ".join(f"{b:02X}" for b in chunk)
        ascii_part = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"{off:08X}  {hexpart}\t{ascii_part}")
    return "\n".join(lines)


class FakeZephyrFs:
    """In-memory stand-in for a Zephyr target's ``fs`` shell.

    Models just enough of ``fs read``/``fs write``/``fs trunc``/``fs rm`` to
    round-trip files. ``failed`` records every command the device answered
    with a failure: on the real device each one is logged to the console about
    a second later (#972), so a sunny-day put must leave it empty.

    There is no "fs shell missing" mode — that case is now declared statically via the
    host's ``filesystem`` field
    (:class:`~otto.host.embedded_filesystem.NoFileSystem`), and the transfer
    short-circuits before ever reaching this fake.
    """

    def __init__(self, *, mounted: bool = True) -> None:
        self.store: dict[str, bytearray] = {}
        self.calls: list[str] = []
        self.failed: list[str] = []
        self.mounted = mounted

    async def exec_cmd(self, cmd: str, timeout: float | None = None) -> CommandResult:
        self.calls.append(cmd)
        result = await self._answer(cmd)
        if not result.status.is_ok:
            self.failed.append(cmd)
        return result

    async def _answer(self, cmd: str) -> CommandResult:  # noqa: PLR0911 — one return per modelled subcommand
        parts = cmd.split()
        sub = parts[1]

        if sub == "statvfs":
            if self.mounted:
                return _cs(cmd, "bsize 512, frsize 512, blocks 64, bfree 60", Status.Success, 0)
            # The device also logs `<err> fs: mount point not found!!` (#1684).
            return _cs(cmd, f"statvfs failed ({parts[2]})", Status.Failed, -2)

        if sub == "ls" and parts[2] == "/":
            # Zephyr lists the VFS root from its mount table and logs nothing
            # for an unmounted filesystem: an empty listing, still a success.
            return _cs(cmd, "RAM:/" if self.mounted else "", Status.Success, 0)

        if sub == "mount":
            if self.mounted:
                # Zephyr 3.7 behavior: the shell k_mallocs the mount-point
                # string, fs_mount fails -EBUSY, and the failure path LEAKS
                # the allocation (fixed upstream in 4.4). otto must therefore
                # never issue a mount against an already-mounted filesystem.
                return _cs(cmd, "Error mounting FAT fs. Error Code [-16]", Status.Failed, -16)
            self.mounted = True
            return _cs(cmd, "Successfully mounted fat fs:/RAM:", Status.Success, 0)

        if sub == "read":
            path = parts[2]
            if path not in self.store:
                return _cs(cmd, f"Failed to open {path} (-2)", Status.Failed, -2)
            return _cs(cmd, _hexdump(bytes(self.store[path])), Status.Success, 0)

        if sub == "write":
            # Zephyr 3.7's fs write syntax: `fs write <path> [-o <offset>] <byte>...`
            # otto always passes `-o <offset>` (the bare-integer form is
            # interpreted as a literal byte by Zephyr, which we found the
            # hard way against the live target).
            path = parts[2]
            if len(parts) >= 5 and parts[3] == "-o":
                offset = int(parts[4])
                hex_bytes = parts[5:]
            else:
                # Legacy form (no `-o`): all args after path are bytes,
                # implicit offset 0. Kept for completeness with the real
                # Zephyr shell's behavior, though otto no longer emits this.
                offset = 0
                hex_bytes = parts[3:]
            data = bytes(int(t, 16) for t in hex_bytes)
            buf = self.store.setdefault(path, bytearray())
            if offset + len(data) > len(buf):
                buf.extend(b"\x00" * (offset + len(data) - len(buf)))
            buf[offset : offset + len(data)] = data
            return _cs(cmd, "", Status.Success, 0)

        if sub == "trunc":
            # An existing file only: an absent one is an error, as on the device.
            path = parts[2]
            if path not in self.store:
                return _cs(cmd, f"fs: file open error ({path}) (-2)", Status.Failed, -2)
            length = int(parts[3])
            buf = self.store[path]
            del buf[length:]
            buf.extend(b"\x00" * (length - len(buf)))
            return _cs(cmd, "", Status.Success, 0)

        if sub == "rm":
            path = parts[2]
            if path in self.store:
                del self.store[path]
                return _cs(cmd, "", Status.Success, 0)
            return _cs(cmd, f"Failed to remove {path} (-2)", Status.Failed, -2)

        return _cs(cmd, f"{sub}: unknown subcommand", Status.Failed, -22)


def _console_transfer(
    fake: FakeZephyrFs,
    filesystem: EmbeddedFileSystem | None = None,
) -> ConsoleFileTransfer:
    return ConsoleFileTransfer(
        name="zephyr37_fat",
        exec_cmd=fake.exec_cmd,
        filesystem=filesystem or FatRamFileSystem(),
    )


# ---------------------------------------------------------------------------
# Round-trip
# ---------------------------------------------------------------------------


class TestRoundTrip:
    @pytest.mark.asyncio
    async def test_small_text_file(self, tmp_path):
        fake = FakeZephyrFs()
        xfer = _console_transfer(fake)
        src = tmp_path / "hello.txt"
        src.write_bytes(b"hello zephyr\n")

        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Success, err

        dest_dir = tmp_path / "pulled"
        dest_dir.mkdir()
        status, err = _sm(await xfer.get_files(src_files=[RAM / "hello.txt"], dest_dir=dest_dir))
        assert status == Status.Success, err
        assert (dest_dir / "hello.txt").read_bytes() == b"hello zephyr\n"

    @pytest.mark.asyncio
    async def test_multichunk_file(self, tmp_path):
        """A file larger than _WRITE_CHUNK is split across several fs writes."""
        fake = FakeZephyrFs()
        xfer = _console_transfer(fake)
        payload = bytes(range(100))  # 100 > _WRITE_CHUNK
        src = tmp_path / "blob.bin"
        src.write_bytes(payload)

        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Success, err
        assert bytes(fake.store["/RAM:/blob.bin"]) == payload

        writes = [c for c in fake.calls if c.startswith("fs write")]
        assert len(writes) == -(-len(payload) // _WRITE_CHUNK)  # ceil division

        status, err = _sm(await xfer.get_files(src_files=[RAM / "blob.bin"], dest_dir=tmp_path))
        assert status == Status.Success, err
        assert (tmp_path / "blob.bin").read_bytes() == payload

    @pytest.mark.asyncio
    async def test_all_byte_values(self, tmp_path):
        """A partial last line (262 bytes) and every byte value round-trip."""
        fake = FakeZephyrFs()
        xfer = _console_transfer(fake)
        payload = bytes(range(256)) + b"\x00\xff\x10\x7f\x80\x41"
        src = tmp_path / "full.bin"
        src.write_bytes(payload)

        await xfer.put_files(src_files=[src], dest_dir=RAM)
        await xfer.get_files(src_files=[RAM / "full.bin"], dest_dir=tmp_path)
        assert (tmp_path / "full.bin").read_bytes() == payload

    @pytest.mark.asyncio
    async def test_empty_file(self, tmp_path):
        fake = FakeZephyrFs()
        xfer = _console_transfer(fake)
        src = tmp_path / "empty.txt"
        src.write_bytes(b"")

        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Success, err
        assert "/RAM:/empty.txt" in fake.store

        status, err = _sm(await xfer.get_files(src_files=[RAM / "empty.txt"], dest_dir=tmp_path))
        assert status == Status.Success, err
        assert (tmp_path / "empty.txt").read_bytes() == b""


# ---------------------------------------------------------------------------
# put — chunking and ordering
# ---------------------------------------------------------------------------


class TestMountBehavior:
    """otto must never issue a doomed re-mount against a mounted filesystem.

    Zephyr 3.7's shell leaks a k_malloc'd mount-point string on every FAILED
    ``fs mount`` (fixed upstream in 4.4 with an early -EBUSY guard + k_free).
    The old always-mount-and-ignore-errors approach bled the 16 KB system
    heap dry one host object at a time on long-lived FAT beds (live-diagnosed
    on `zephyr37_fat`: 12,228 bytes consumed while the fstab-auto-mounted LittleFS
    twins sat at zero). The probe order pinned here: the read-only root
    listing (``fs ls /``) first; ``fs mount`` only when it does not name the
    mount. Never ``fs statvfs``: on an unmounted filesystem it makes the
    device log an error for a put that succeeds (#1684).
    """

    @pytest.mark.asyncio
    async def test_already_mounted_fs_never_gets_a_mount_command(self, tmp_path):
        fake = FakeZephyrFs(mounted=True)
        transfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"hi")

        await transfer.put_files(src_files=[src], dest_dir=RAM)

        assert not [c for c in fake.calls if " mount " in c or c.endswith(" mount")], (
            f"a mount command was issued against a mounted FS: {fake.calls}"
        )
        assert "fs ls /" in fake.calls, "expected the read-only root-listing probe"

    @pytest.mark.asyncio
    async def test_unmounted_fs_gets_mounted_once(self, tmp_path):
        fake = FakeZephyrFs(mounted=False)
        transfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"hi")

        await transfer.put_files(src_files=[src], dest_dir=RAM)

        mounts = [c for c in fake.calls if c.startswith("fs mount")]
        assert mounts == ["fs mount fat /RAM:"]
        assert fake.mounted

    @pytest.mark.asyncio
    async def test_a_get_from_an_unmounted_fs_mounts_it_once_first(self, tmp_path):
        """A get mounts the disk itself, as a put does: the conformance suite mounts first,
        so only this test notices a get that stops asking."""
        fake = FakeZephyrFs(mounted=False)
        fake.store["/RAM:/f.bin"] = bytearray(b"hi")
        transfer = _console_transfer(fake)

        result = await transfer.get_files(src_files=[Path("/RAM:/f.bin")], dest_dir=tmp_path)

        assert result.status == Status.Success, result.msg
        mounts = [c for c in fake.calls if c.startswith("fs mount")]
        assert mounts == ["fs mount fat /RAM:"]
        assert fake.calls.index("fs mount fat /RAM:") < min(
            i for i, c in enumerate(fake.calls) if c.startswith("fs read")
        )

    @pytest.mark.asyncio
    async def test_a_put_onto_an_unmounted_fs_runs_no_failing_command(self, tmp_path):
        """A freshly booted device: the put mounts the FS and fails nothing on the way (#1684).

        Each failing ``fs`` command is logged by the device as an error; the old
        ``fs statvfs`` probe was one, on every put onto a not-yet-mounted FS.
        """
        fake = FakeZephyrFs(mounted=False)
        transfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"hi")

        result = await transfer.put_files(src_files=[src], dest_dir=RAM)

        assert result.status == Status.Success, result.msg
        assert fake.failed == []
        assert not [c for c in fake.calls if "statvfs" in c]

    @pytest.mark.asyncio
    async def test_mount_state_probed_at_most_once_per_transfer(self, tmp_path):
        fake = FakeZephyrFs(mounted=True)
        transfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"hi")

        await transfer.put_files(src_files=[src], dest_dir=RAM)
        await transfer.put_files(src_files=[src], dest_dir=RAM)

        assert fake.calls.count("fs ls /") == 1

    @pytest.mark.asyncio
    async def test_fs_without_statvfs_still_probes_and_never_remounts(self, tmp_path):
        """The probe is the root listing, so a FS without ``fs statvfs`` keeps it."""

        class _NoStatvfsFat(FatRamFileSystem):
            @property
            def supports_disk_metric(self) -> bool:
                return False

        fake = FakeZephyrFs(mounted=True)
        transfer = _console_transfer(fake, filesystem=_NoStatvfsFat())
        src = tmp_path / "f.bin"
        src.write_bytes(b"hi")

        await transfer.put_files(src_files=[src], dest_dir=RAM)

        assert "fs ls /" in fake.calls
        assert not [c for c in fake.calls if c.startswith("fs mount")]

    @pytest.mark.asyncio
    async def test_fs_without_a_probe_falls_back_to_blind_mount(self, tmp_path):
        class _NoProbeFat(FatRamFileSystem):
            def mount_probe_command(self) -> str | None:
                return None

        fake = FakeZephyrFs(mounted=True)
        transfer = _console_transfer(fake, filesystem=_NoProbeFat())
        src = tmp_path / "f.bin"
        src.write_bytes(b"hi")

        await transfer.put_files(src_files=[src], dest_dir=RAM)

        # No probe: the pre-fix behavior (mount, accept the expected
        # already-mounted failure) is the only option left.
        assert "fs ls /" not in fake.calls
        assert [c for c in fake.calls if c.startswith("fs mount")] == ["fs mount fat /RAM:"]


class TestPut:
    @pytest.mark.asyncio
    async def test_put_truncates_after_the_last_write_and_never_removes_first(self, tmp_path):
        """fs write never truncates, so put truncates to the written length after the writes.

        It must not remove the destination first: that `fs rm` fails on a new
        file, and the device logs the failure to the console where a close
        can land on it (#972).
        """
        fake = FakeZephyrFs()
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"data")

        await xfer.put_files(src_files=[src], dest_dir=RAM)
        assert not [c for c in fake.calls if c.startswith("fs rm")]
        last_write = max(i for i, c in enumerate(fake.calls) if c.startswith("fs write"))
        assert fake.calls[last_write + 1 :] == ["fs trunc /RAM:/f.bin 4"]

    @pytest.mark.asyncio
    async def test_put_of_a_new_file_issues_no_failing_command(self, tmp_path):
        """#972: a sunny-day put of a new file triggers no device error line."""
        fake = FakeZephyrFs()
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"x" * 70)

        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Success, err
        assert fake.failed == []
        assert bytes(fake.store["/RAM:/f.bin"]) == b"x" * 70

    @pytest.mark.asyncio
    async def test_empty_file_over_a_non_empty_one_leaves_it_empty(self, tmp_path):
        fake = FakeZephyrFs()
        fake.store["/RAM:/f.bin"] = bytearray(b"old contents")
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"")

        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Success, err
        assert bytes(fake.store["/RAM:/f.bin"]) == b""
        assert fake.failed == []

    @pytest.mark.asyncio
    async def test_empty_new_file_is_created_without_a_failure(self, tmp_path):
        fake = FakeZephyrFs()
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"")

        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Success, err
        assert fake.store["/RAM:/f.bin"] == bytearray()
        assert fake.failed == []

    @pytest.mark.asyncio
    async def test_failed_truncate_is_recovered_by_the_remove_then_write_pass(self, tmp_path):
        class TruncFails(FakeZephyrFs):
            async def exec_cmd(self, cmd, timeout=None):
                if cmd.startswith("fs trunc"):
                    self.calls.append(cmd)
                    self.failed.append(cmd)
                    return _cs(cmd, "fs: truncate error (-5)", Status.Failed, -8)
                return await super().exec_cmd(cmd, timeout)

        fake = TruncFails()
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"abc")

        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Success, err
        assert bytes(fake.store["/RAM:/f.bin"]) == b"abc"
        assert fake.calls.count("fs trunc /RAM:/f.bin 3") == 1

    @pytest.mark.asyncio
    async def test_filesystem_without_truncate_removes_the_destination_first(self, tmp_path):
        class NoTrunc(FatRamFileSystem):
            def trunc_command(self, path, *, length):
                return None

        fake = FakeZephyrFs()
        fake.store["/RAM:/f.bin"] = bytearray(b"X" * 80)
        xfer = _console_transfer(fake, filesystem=NoTrunc())
        src = tmp_path / "f.bin"
        src.write_bytes(b"short")

        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Success, err
        assert bytes(fake.store["/RAM:/f.bin"]) == b"short"
        assert not [c for c in fake.calls if c.startswith("fs trunc")]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("existing", [None, b"O" * 200])
    async def test_shell_without_trunc_falls_back_to_remove_then_write(self, tmp_path, existing):
        """A vendor shell that rejects ``fs trunc`` still ends with the right file."""

        class UnknownTrunc(FakeZephyrFs):
            async def _answer(self, cmd):
                if cmd.startswith("fs trunc"):
                    return _cs(cmd, "trunc: command not found", Status.Failed, -1)
                return await super()._answer(cmd)

        fake = UnknownTrunc()
        if existing is not None:
            fake.store["/RAM:/f.bin"] = bytearray(existing)
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"n" * 40)

        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Success, err
        assert bytes(fake.store["/RAM:/f.bin"]) == b"n" * 40
        kinds = [c.split()[1] for c in fake.calls if c.split()[1] in ("write", "trunc", "rm")]
        assert kinds == ["write", "write", "trunc", "rm", "write", "write"]

    @pytest.mark.asyncio
    async def test_failed_truncate_then_failed_rewrite_fails_with_the_rewrites_error(
        self, tmp_path
    ):
        class Broken(FakeZephyrFs):
            def __init__(self):
                super().__init__()
                self.trunced = False

            async def _answer(self, cmd):
                if cmd.startswith("fs trunc"):
                    self.trunced = True
                    return _cs(cmd, "trunc: command not found", Status.Failed, -1)
                if cmd.startswith("fs write") and self.trunced:
                    return _cs(cmd, "Failed to write /RAM:/f.bin (-5)", Status.Failed, -8)
                return await super()._answer(cmd)

        fake = Broken()
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"n" * 40)

        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Error
        assert "fs write" in err
        assert "fs trunc" not in err
        assert len([c for c in fake.calls if c.startswith("fs trunc")]) == 1
        assert fake.calls[-1] == "fs rm /RAM:/f.bin"
        assert "/RAM:/f.bin" not in fake.store

    @pytest.mark.asyncio
    async def test_stale_tail_does_not_survive_overwrite(self, tmp_path):
        """Overwriting a longer file with a shorter one leaves no stale bytes."""
        fake = FakeZephyrFs()
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"X" * 80)
        await xfer.put_files(src_files=[src], dest_dir=RAM)

        src.write_bytes(b"short")
        await xfer.put_files(src_files=[src], dest_dir=RAM)
        assert bytes(fake.store["/RAM:/f.bin"]) == b"short"

    @pytest.mark.asyncio
    async def test_multiple_files_are_sequential(self, tmp_path):
        """Files transfer one fully before the next — a single console."""
        fake = FakeZephyrFs()
        xfer = _console_transfer(fake)
        a = tmp_path / "a.bin"
        b = tmp_path / "b.bin"
        a.write_bytes(b"aaa")
        b.write_bytes(b"bbb")

        await xfer.put_files(src_files=[a, b], dest_dir=RAM)
        last_a = max(i for i, c in enumerate(fake.calls) if "/RAM:/a.bin" in c)
        first_b = min(i for i, c in enumerate(fake.calls) if "/RAM:/b.bin" in c)
        assert last_a < first_b


# ---------------------------------------------------------------------------
# Progress emission (PUT per-chunk, GET single-completion)
# ---------------------------------------------------------------------------


def _spy_handler():
    """Return ``(handler, calls)`` where calls captures (src, dst, done, total) tuples."""
    calls: list[tuple[str, str, int, int]] = []

    def handler(src, dst, done, total):
        calls.append((src, dst, done, total))

    return handler, calls


def _spy_factory(calls):
    """Return a TransferProgressFactory whose handlers all append to ``calls``.
    Mirrors the per-file factory pattern: each `factory()` call returns a
    fresh handler with its own (src, dst, done, total) appended events."""

    def factory():
        _, _ = _spy_handler()

        # rewrap so all handlers feed the same `calls` list — sufficient for
        # these tests since they only assert on per-file completion events.
        def shared(src, dst, done, total):
            calls.append((src, dst, done, total))

        return shared

    return factory


def _events(calls) -> list[ProgressEvent]:
    """The ``(src, dst, done, total)`` tuples the spy records, as ProgressEvents."""
    return [ProgressEvent(src=s, dst=d, done=done, total=total) for s, d, done, total in calls]


class TestPutProgress:
    """``EmbeddedFileTransfer`` emits per-32-byte-chunk progress events
    through the factory provided by ``BaseFileTransfer.put_files``."""

    @pytest.mark.asyncio
    async def test_per_chunk_emission_count_matches_ceiling(self, tmp_path):
        """A 100-byte file = ceil(100 / 32) = 4 chunks = 4 progress events."""
        fake = FakeZephyrFs()
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"x" * 100)

        calls: list = []
        status, err = _pf(await xfer.run_put([src], RAM, progress_factory=_spy_factory(calls)), src)
        assert status == Status.Success, err
        assert len(calls) == 4
        # Bytes-done monotonically increases up to bytes-total.
        bytes_done = [done for _src, _dst, done, _total in calls]
        assert bytes_done == [32, 64, 96, 100]
        assert all(total == 100 for *_, total in calls)
        assert_progress_invariants(
            _events(calls),
            src=str(src),
            total=100,
            granularity=ConsoleFileTransfer.progress_granularity.put,
        )

    @pytest.mark.asyncio
    async def test_final_emission_is_at_completion(self, tmp_path):
        """Last progress event has bytes_done == bytes_total — the
        BaseFileTransfer contract that lets every file reach 100%."""
        fake = FakeZephyrFs()
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"y" * 50)

        calls: list = []
        await xfer.run_put([src], RAM, progress_factory=_spy_factory(calls))
        assert calls[-1][2] == calls[-1][3] == 50
        assert_progress_invariants(
            _events(calls),
            src=str(src),
            total=50,
            granularity=ConsoleFileTransfer.progress_granularity.put,
        )

    @pytest.mark.asyncio
    async def test_empty_file_emits_one_zero_event(self, tmp_path):
        """An empty file is a single ``fs write -o 0`` — emit one (0, 0)
        event so the progress bar still appears and completes."""
        fake = FakeZephyrFs()
        xfer = _console_transfer(fake)
        src = tmp_path / "empty.bin"
        src.write_bytes(b"")

        calls: list = []
        status, err = _pf(await xfer.run_put([src], RAM, progress_factory=_spy_factory(calls)), src)
        assert status == Status.Success, err
        assert calls == [(str(src), "/RAM:/empty.bin", 0, 0)]

    @pytest.mark.asyncio
    async def test_show_progress_false_runs_without_factory(self, tmp_path):
        """The public ``put_files(show_progress=False)`` path: BaseFileTransfer
        passes ``None``, ``_console_put_one`` short-circuits its handler
        check, no progress events fire — but the transfer still succeeds."""
        fake = FakeZephyrFs()
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"data")

        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM, show_progress=False))
        assert status == Status.Success, err
        # The factory was never built, so we can't directly capture "no events";
        # the success of put with no handler param is the contract.


class TestGetProgress:
    """GET is one monolithic ``fs read`` — single completion event per file."""

    @pytest.mark.asyncio
    async def test_single_completion_event_per_file(self, tmp_path):
        fake = FakeZephyrFs()
        fake.store["/RAM:/a.bin"] = bytearray(b"aaaa")
        fake.store["/RAM:/b.bin"] = bytearray(b"bbbbbb")
        xfer = _console_transfer(fake)

        calls: list = []
        status, err = _sm(
            aggregate_transfer(
                per_file=await xfer.run_get(
                    [RAM / "a.bin", RAM / "b.bin"],
                    tmp_path,
                    progress_factory=_spy_factory(calls),
                )
            )
        )
        assert status == Status.Success, err
        assert len(calls) == 2
        # Each event reports bytes_done == bytes_total (file-complete signal).
        for _src, _dst, done, total in calls:
            assert done == total > 0
        # One `run_get`, two files: ONE list holding TWO streams. The
        # invariant is per file -- clause 2 refuses a foreign src rather than
        # filtering it -- so the events are split by src and each stream is
        # checked against its own size.
        by_src: dict[str, list[ProgressEvent]] = {}
        for event in _events(calls):
            by_src.setdefault(event.src, []).append(event)
        sizes = {(RAM / "a.bin").as_posix(): 4, (RAM / "b.bin").as_posix(): 6}
        assert sorted(by_src) == sorted(sizes), by_src
        for one_src, size in sizes.items():
            assert_progress_invariants(
                by_src[one_src],
                src=one_src,
                total=size,
                granularity=ConsoleFileTransfer.progress_granularity.get,
            )


class TestGet:
    @pytest.mark.asyncio
    async def test_missing_file_is_a_file_error(self, tmp_path):
        """A missing file fails with the file-level error from the shell —
        distinct from the FS-misconfigured short-circuit."""
        fake = FakeZephyrFs()
        xfer = _console_transfer(fake)
        status, err = _sm(await xfer.get_files(src_files=[RAM / "nope.txt"], dest_dir=tmp_path))
        assert status == Status.Error
        assert err != _NO_FILESYSTEM_MSG
        assert "fs read" in err

    @pytest.mark.asyncio
    async def test_a_failed_file_does_not_skip_its_siblings(self, tmp_path):
        """A file that fails is its own entry; the ones beside it still land.

        The failure is provoked the way
        ``test_missing_file_is_a_file_error`` provokes it -- a path the
        device has no file for -- and the file after it is present, so the
        only thing separating them is whether the backend kept going.
        """
        fake = FakeZephyrFs()
        fake.store["/RAM:/b.bin"] = bytearray(b"bbb")
        xfer = _console_transfer(fake)
        missing = RAM / "a.bin"
        present = RAM / "b.bin"

        result = await xfer.get_files(src_files=[missing, present], dest_dir=tmp_path)

        assert not result.value[missing].is_ok
        assert result.value[present].is_ok, result.value[present].msg
        assert not any(r.status is Status.Skipped for r in result.value.values())
        assert (tmp_path / "b.bin").read_bytes() == b"bbb"
        reads = [c for c in fake.calls if c.startswith("fs read")]
        assert [c.split()[-1] for c in reads] == ["/RAM:/a.bin", "/RAM:/b.bin"], (
            f"b.bin's read must be issued AFTER a.bin's failed one: {fake.calls}"
        )

    @pytest.mark.asyncio
    async def test_corrupt_hexdump_gap_is_reported(self, tmp_path):
        """A dropped hexdump line is caught, not silently mis-decoded."""

        async def gappy_exec(cmd: str, timeout: float | None = None) -> CommandResult:
            # Line at offset 0x10 is missing — 0x00 then 0x20.
            dump = "00000000  " + " ".join("41" for _ in range(16)) + "\tAAAA\n00000020  42 42\tBB"
            return _cs(cmd, dump, Status.Success, 0)

        xfer = ConsoleFileTransfer(
            name="zephyr37_fat",
            exec_cmd=gappy_exec,
            filesystem=FatRamFileSystem(),
        )
        status, err = _sm(await xfer.get_files(src_files=[RAM / "x.bin"], dest_dir=tmp_path))
        assert status == Status.Error
        assert "gap or overlap" in err

    @pytest.mark.asyncio
    async def test_a_short_hexdump_preserves_the_existing_destination(self, tmp_path):
        async def short_exec(cmd: str, timeout: float | None = None) -> CommandResult:
            return _cs(cmd, "File size: 17\n" + _hexdump(b"a" * 16), Status.Success, 0)

        xfer = ConsoleFileTransfer(
            name="zephyr37_fat", exec_cmd=short_exec, filesystem=FatRamFileSystem()
        )
        dest = tmp_path / "x.bin"
        dest.write_bytes(b"previous contents")

        status, err = _sm(await xfer.get_files(src_files=[RAM / "x.bin"], dest_dir=tmp_path))

        assert status == Status.Error
        assert "expected 17 bytes, decoded 16" in err
        assert dest.read_bytes() == b"previous contents"


# ---------------------------------------------------------------------------
# NoFileSystem host — transfer short-circuits before any shell command
# ---------------------------------------------------------------------------


class TestNoFileSystem:
    """A host whose lab-data ``filesystem`` is ``"none"`` (``NoFileSystem``)
    must surface a clear, actionable error before any ``fs`` command runs —
    not hang, not write garbage, not fall through to a confusing retcode."""

    @pytest.mark.asyncio
    async def test_get_reports_no_filesystem_error(self, tmp_path):
        fake = FakeZephyrFs()
        xfer = _console_transfer(fake, filesystem=NoFileSystem())
        status, err = _sm(await xfer.get_files(src_files=[RAM / "f"], dest_dir=tmp_path))
        assert status == Status.Error
        assert err == _NO_FILESYSTEM_MSG
        # The short-circuit fires before any shell call.
        assert fake.calls == []

    @pytest.mark.asyncio
    async def test_put_reports_no_filesystem_error(self, tmp_path):
        fake = FakeZephyrFs()
        xfer = _console_transfer(fake, filesystem=NoFileSystem())
        src = tmp_path / "f"
        src.write_bytes(b"data")
        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Error
        assert err == _NO_FILESYSTEM_MSG
        assert fake.calls == []


# ---------------------------------------------------------------------------
# Errno translation — symbolic name + description on signed retcodes
# ---------------------------------------------------------------------------


class TestLabelErrno:
    """Zephyr's errnos are POSIX-aligned, so Python's stdlib ``errno`` is an
    authoritative source for symbol + description. ``_label_errno`` renders
    a signed retcode as ``-N (-NAME, description)`` so users don't have to
    grep ``errno.h`` to interpret ``(-22)`` vs ``(-28)``."""

    def test_negative_known_errno_labeled(self):
        # -22 = -EINVAL (the "Failed to seek" case from the user's report).
        assert _label_errno(-22) == "-22 (-EINVAL, Invalid argument)"

    def test_no_space_labeled(self):
        # -28 = -ENOSPC (the LittleFS out-of-space case).
        assert _label_errno(-28) == "-28 (-ENOSPC, No space left on device)"

    def test_negative_unknown_falls_back(self):
        # Sentinel that's deliberately outside any POSIX errno table.
        result = _label_errno(-9999)
        assert result == "-9999"  # no parens, no fabricated symbol

    def test_positive_passthrough(self):
        # Positive values aren't errnos — render as plain integer.
        assert _label_errno(0) == "0"
        assert _label_errno(127) == "127"

    @pytest.mark.asyncio
    async def test_write_error_message_includes_symbolic_errno(self, tmp_path):
        """End-to-end: a Zephyr ``fs write`` failure surfaces ``-N (-NAME, …)``
        in the user-facing error string instead of bare ``-N``."""

        class FailingFs(FakeZephyrFs):
            async def exec_cmd(self, cmd, timeout=None):
                if cmd.startswith("fs write"):
                    return _cs(
                        cmd,
                        "Failed to seek /RAM:/f (-22)",
                        Status.Failed,
                        -8,
                    )
                return await super().exec_cmd(cmd, timeout)

        # Note: Zephyr returns -8 (-ENOEXEC) from the shell when a builtin
        # itself fails — the actual filesystem errno (-22) is in the
        # output text. _label_errno labels whatever it gets; verify it
        # decorates the shell retcode in the same message shape.
        fake = FailingFs()
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"x" * 64)
        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Error
        assert "-ENOEXEC" in err
        assert "Exec format error" in err


# ---------------------------------------------------------------------------
# Cleanup hook — partial dest file is removed on mid-transfer failure
# ---------------------------------------------------------------------------


class TestCleanupOnFailure:
    """A failed ``fs write`` mid-loop leaves a partial file on the device.
    On a capacity-bound filesystem (FAT/RAM, LittleFS) those leftover bytes
    block any retry — the next put tries to write the same file, gets the
    same -ENOSPC because the previous attempt's bytes are still there.
    The cleanup hook issues a best-effort ``fs rm <dest>`` so the next
    attempt starts from a clean slate."""

    class _FailAfterNWrites(FakeZephyrFs):
        """Fake whose Nth ``fs write`` returns -ENOSPC; earlier writes
        succeed normally. Models the "ran out of space mid-transfer"
        case from the user's report."""

        def __init__(self, fail_after: int) -> None:
            super().__init__()
            self.fail_after = fail_after
            self.write_count = 0

        async def exec_cmd(self, cmd, timeout=None):
            if cmd.startswith("fs write"):
                self.write_count += 1
                if self.write_count > self.fail_after:
                    self.calls.append(cmd)
                    return _cs(
                        cmd,
                        "Failed to write /RAM:/f.bin (-28)",
                        Status.Failed,
                        -8,
                    )
            return await super().exec_cmd(cmd, timeout)

    @pytest.mark.asyncio
    async def test_partial_write_triggers_cleanup_rm(self, tmp_path):
        """When ``fs write`` fails mid-loop, ``_console_put_one`` issues a
        final ``fs rm <dest>`` before returning the error."""
        fake = self._FailAfterNWrites(fail_after=2)  # 3rd write fails
        xfer = _console_transfer(fake)
        # 4 chunks worth of data (32 * 4 = 128 bytes) — the 3rd chunk write
        # triggers the simulated -ENOSPC, leaving 64 bytes already on the FS.
        src = tmp_path / "f.bin"
        src.write_bytes(b"x" * 128)

        status, _err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Error
        # A put no longer starts with an rm (#972). The failure here is
        # -ENOSPC, so the put removes the destination and retries once
        # (rm #1); the retry fails too and the cleanup rm follows (rm #2).
        rm_calls = [c for c in fake.calls if c == "fs rm /RAM:/f.bin"]
        assert len(rm_calls) == 2, f"expected fallback rm + cleanup rm, got: {fake.calls}"
        assert fake.calls[-1] == "fs rm /RAM:/f.bin"

    @pytest.mark.asyncio
    async def test_cleanup_failure_does_not_mask_real_error(self, tmp_path):
        """If the cleanup ``fs rm`` itself errors (e.g. session dead), the
        original transfer error must still propagate — cleanup is
        best-effort, not a precondition for reporting failure."""

        class FlakyCleanupFs(self._FailAfterNWrites):
            async def exec_cmd(self, cmd, timeout=None):
                # The first rm is the no-space fallback; the second is the cleanup.
                if cmd.startswith("fs rm"):
                    self.rms = getattr(self, "rms", 0) + 1
                    if self.rms == 2:
                        raise RuntimeError("device went away")
                return await super().exec_cmd(cmd, timeout)

        fake = FlakyCleanupFs(fail_after=1)
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"x" * 64)

        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        # The original -ENOSPC error wins; the cleanup exception is logged
        # and swallowed.
        assert status == Status.Error
        assert "Failed to write" in err or "-ENOSPC" in err

    @pytest.mark.asyncio
    async def test_successful_write_does_not_cleanup(self, tmp_path):
        """No spurious cleanup when the write succeeds — the happy path
        issues no ``fs rm`` at all."""
        fake = FakeZephyrFs()
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"x" * 50)
        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Success, err
        rm_calls = [c for c in fake.calls if c.startswith("fs rm")]
        assert rm_calls == [], f"happy path should issue no rm; got: {rm_calls}"


class TestWriteRaises:
    """An exception mid-put must not leave the new bytes over the old tail."""

    @pytest.mark.asyncio
    async def test_raising_write_cleans_up_best_effort_and_reraises(self, tmp_path):
        class Raises(FakeZephyrFs):
            def __init__(self):
                super().__init__()
                self.writes = 0

            async def exec_cmd(self, cmd, timeout=None):
                if cmd.startswith("fs write"):
                    self.writes += 1
                    if self.writes == 2:
                        self.calls.append(cmd)
                        raise RuntimeError("console dropped")
                return await super().exec_cmd(cmd, timeout)

        fake = Raises()
        fake.store["/RAM:/f.bin"] = bytearray(b"O" * 200)
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"n" * 70)

        with pytest.raises(RuntimeError, match="console dropped"):
            await xfer._console_put_one(src, RAM)
        assert fake.calls[-1] == "fs rm /RAM:/f.bin"
        assert "/RAM:/f.bin" not in fake.store

    @pytest.mark.asyncio
    async def test_failing_cleanup_does_not_mask_the_original_exception(self, tmp_path):
        class Raises(FakeZephyrFs):
            async def exec_cmd(self, cmd, timeout=None):
                if cmd.startswith("fs write"):
                    raise RuntimeError("console dropped")
                if cmd.startswith("fs rm"):
                    raise ValueError("cleanup died")
                return await super().exec_cmd(cmd, timeout)

        xfer = _console_transfer(Raises())
        src = tmp_path / "f.bin"
        src.write_bytes(b"n")

        with pytest.raises(RuntimeError, match="console dropped"):
            await xfer._console_put_one(src, RAM)


class TestFallbackHardening:
    """The fallback's remove, the no-space reading, cleanup and progress under replay."""

    @pytest.mark.asyncio
    async def test_failed_fallback_remove_after_a_failed_truncate_fails_the_put(self, tmp_path):
        class Stubborn(FakeZephyrFs):
            async def _answer(self, cmd):
                if cmd.startswith("fs trunc"):
                    return _cs(cmd, "fs: truncate error (-5)", Status.Failed, -8)
                if cmd.startswith("fs rm"):
                    return _cs(cmd, "Failed to remove /RAM:/f.bin (-16)", Status.Failed, -16)
                return await super()._answer(cmd)

        fake = Stubborn()
        fake.store["/RAM:/f.bin"] = bytearray(b"old contents")
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"new")

        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Error
        assert "fs rm /RAM:/f.bin failed" in err
        # the fallback's remove, then the cleanup's remove
        assert fake.calls.count("fs rm /RAM:/f.bin") == 2

    @pytest.mark.asyncio
    async def test_failed_remove_after_no_space_fails_the_put(self, tmp_path):
        class Full(FakeZephyrFs):
            async def _answer(self, cmd):
                if cmd.startswith("fs write"):
                    return _cs(cmd, f"Failed to write {cmd.split()[2]} (-28)", Status.Failed, -8)
                if cmd.startswith("fs rm"):
                    return _cs(cmd, "Failed to remove /RAM:/f.bin (-16)", Status.Failed, -16)
                return await super()._answer(cmd)

        fake = Full()
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"new")

        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Error
        assert "fs rm /RAM:/f.bin failed" in err
        assert len([c for c in fake.calls if c.startswith("fs write")]) == 1

    @pytest.mark.asyncio
    async def test_no_space_line_followed_by_another_log_line_is_no_space(self, tmp_path):
        class Chatty(FakeZephyrFs):
            def __init__(self):
                super().__init__()
                self.seen = 0

            async def _answer(self, cmd):
                if cmd.startswith("fs write"):
                    self.seen += 1
                    if self.seen == 1:
                        out = f"Failed to write {cmd.split()[2]} (-28)\n<err> os: late line (-5)"
                        return _cs(cmd, out, Status.Failed, -8)
                return await super()._answer(cmd)

        fake = Chatty()
        fake.store["/RAM:/f.bin"] = bytearray(b"old")
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"new")

        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Success, err
        assert fake.calls.count("fs rm /RAM:/f.bin") == 1

    @pytest.mark.asyncio
    async def test_unrelated_late_line_ending_in_no_space_is_not_no_space(self, tmp_path):
        class Late(FakeZephyrFs):
            async def _answer(self, cmd):
                if cmd.startswith("fs write"):
                    out = f"Failed to write {cmd.split()[2]} (-22)\n<err> os: other thing (-28)"
                    return _cs(cmd, out, Status.Failed, -8)
                return await super()._answer(cmd)

        fake = Late()
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"new")

        status, _err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Error
        assert len([c for c in fake.calls if c.startswith("fs write")]) == 1

    @pytest.mark.asyncio
    async def test_raising_rm_command_does_not_mask_the_original_exception(self, tmp_path):
        class BadRm(FatRamFileSystem):
            def rm_command(self, path):
                raise ValueError("no rm for you")

        class Raises(FakeZephyrFs):
            async def exec_cmd(self, cmd, timeout=None):
                if cmd.startswith("fs write"):
                    raise RuntimeError("console dropped")
                return await super().exec_cmd(cmd, timeout)

        xfer = _console_transfer(Raises(), filesystem=BadRm())
        src = tmp_path / "f.bin"
        src.write_bytes(b"n")

        with pytest.raises(RuntimeError, match="console dropped"):
            await xfer._console_put_one(src, RAM)

    @pytest.mark.asyncio
    async def test_progress_never_goes_back_when_a_later_chunk_has_no_space(self, tmp_path):
        class LaterFull(FakeZephyrFs):
            def __init__(self):
                super().__init__()
                self.seen = 0

            async def _answer(self, cmd):
                if cmd.startswith("fs write"):
                    self.seen += 1
                    if self.seen == 2:
                        return _cs(
                            cmd, f"Failed to write {cmd.split()[2]} (-28)", Status.Failed, -8
                        )
                return await super()._answer(cmd)

        fake = LaterFull()
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"n" * 70)
        calls: list = []

        status, err = _pf(await xfer.run_put([src], RAM, progress_factory=_spy_factory(calls)), src)
        assert status == Status.Success, err
        done = [d for _s, _d, d, _t in calls]
        assert done == sorted(done)
        assert max(done) <= 70
        assert done[-1] == 70

    @pytest.mark.asyncio
    async def test_progress_never_goes_back_when_the_truncate_fails(self, tmp_path):
        class TruncFails(FakeZephyrFs):
            async def _answer(self, cmd):
                if cmd.startswith("fs trunc"):
                    return _cs(cmd, "fs: truncate error (-5)", Status.Failed, -8)
                return await super()._answer(cmd)

        fake = TruncFails()
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"n" * 70)
        calls: list = []

        status, err = _pf(await xfer.run_put([src], RAM, progress_factory=_spy_factory(calls)), src)
        assert status == Status.Success, err
        done = [d for _s, _d, d, _t in calls]
        assert done == sorted(done)
        assert max(done) <= 70
        assert done[-1] == 70

    @pytest.mark.asyncio
    async def test_truncate_error_text_is_in_the_debug_log(self, tmp_path, caplog):
        class TruncFails(FakeZephyrFs):
            async def _answer(self, cmd):
                if cmd.startswith("fs trunc"):
                    return _cs(cmd, "fs: truncate error (-5)", Status.Failed, -8)
                return await super()._answer(cmd)

        xfer = _console_transfer(TruncFails())
        src = tmp_path / "f.bin"
        src.write_bytes(b"abc")
        with caplog.at_level("DEBUG", logger="otto.host.transfer.console"):
            await xfer.put_files(src_files=[src], dest_dir=RAM)
        assert "truncate error (-5)" in caplog.text


class TestNoSpaceFallback:
    """A nearly full copy-on-write filesystem: the old file's space is only
    freed by removing it, so a no-space failure removes the destination and
    retries the whole write once, never more."""

    class _NoSpace(FakeZephyrFs):
        """Fake whose first ``fail_writes`` ``fs write`` calls report -ENOSPC."""

        def __init__(self, fail_writes: int, *, code: int = -28) -> None:
            super().__init__()
            self.fail_writes = fail_writes
            self.code = code
            self.seen = 0

        async def exec_cmd(self, cmd, timeout=None):
            if cmd.startswith("fs write"):
                self.seen += 1
                if self.seen <= self.fail_writes:
                    self.calls.append(cmd)
                    self.failed.append(cmd)
                    return _cs(
                        cmd,
                        f"Failed to write {cmd.split()[2]} ({self.code})",
                        Status.Failed,
                        -8,
                    )
            return await super().exec_cmd(cmd, timeout)

    @pytest.mark.asyncio
    async def test_no_space_removes_the_old_file_and_retries_once(self, tmp_path):
        fake = self._NoSpace(fail_writes=1)
        fake.store["/RAM:/f.bin"] = bytearray(b"O" * 200)
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"n" * 70)
        calls: list = []

        status, err = _pf(await xfer.run_put([src], RAM, progress_factory=_spy_factory(calls)), src)
        assert status == Status.Success, err
        assert bytes(fake.store["/RAM:/f.bin"]) == b"n" * 70
        assert fake.calls.count("fs rm /RAM:/f.bin") == 1
        # The retry replays the writes from offset 0; the bar never goes back.
        assert [done for _s, _d, done, _t in calls] == [32, 64, 70]
        assert_progress_invariants(
            _events(calls),
            src=str(src),
            total=70,
            granularity=ConsoleFileTransfer.progress_granularity.put,
        )

    @pytest.mark.asyncio
    async def test_second_no_space_returns_the_error_without_a_third_attempt(self, tmp_path):
        fake = self._NoSpace(fail_writes=99)
        fake.store["/RAM:/f.bin"] = bytearray(b"O" * 200)
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"n" * 70)

        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Error
        assert "(-28)" in err
        assert len([c for c in fake.calls if c.startswith("fs write")]) == 2
        assert "/RAM:/f.bin" not in fake.store

    @pytest.mark.asyncio
    async def test_other_write_failure_does_not_retry(self, tmp_path):
        fake = self._NoSpace(fail_writes=99, code=-22)
        xfer = _console_transfer(fake)
        src = tmp_path / "f.bin"
        src.write_bytes(b"n" * 70)

        status, _err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Error
        assert len([c for c in fake.calls if c.startswith("fs write")]) == 1
        assert fake.calls.count("fs rm /RAM:/f.bin") == 1  # the cleanup only

    @pytest.mark.asyncio
    async def test_a_path_containing_the_no_space_text_is_not_a_no_space_failure(self, tmp_path):
        fake = self._NoSpace(fail_writes=99, code=-22)
        xfer = _console_transfer(fake)
        src = tmp_path / "a(-28).bin"
        src.write_bytes(b"n" * 70)

        status, _err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Error
        assert len([c for c in fake.calls if c.startswith("fs write")]) == 1


# ---------------------------------------------------------------------------
# Shared validator (used by FileTransfer and EmbeddedFileTransfer alike)
# ---------------------------------------------------------------------------


class TestValidateFilenameLengths:
    """Direct coverage for the shared helper — both Unix and embedded
    transfer paths call it, so the contract is unit-pinned here once and
    every backend inherits the same error shape."""

    def test_under_limit_returns_success(self):
        result = validate_filename_lengths(
            files=[Path("/a/short.bin")],
            limit=255,
            host_name="h",
        )
        assert result.status == Status.Success
        assert result.msg == ""

    def test_at_limit_is_accepted(self):
        name = "x" * 255  # exactly at the limit
        result = validate_filename_lengths(
            files=[Path("/a") / name],
            limit=255,
            host_name="h",
        )
        assert result.status == Status.Success, result.msg

    def test_over_limit_reports_offending_name_and_host(self):
        name = "x" * 256
        result = validate_filename_lengths(
            files=[Path("/a") / name],
            limit=255,
            host_name="myhost",
        )
        assert result.status == Status.Error
        assert name in result.msg
        assert "255-character" in result.msg
        assert "myhost" in result.msg

    def test_first_offender_short_circuits(self):
        """The first over-limit file in the list is what gets reported; the
        helper does not enumerate every offender (the user fixes one, retries,
        sees the next). This keeps the message focused."""
        ok = Path("/a/ok.bin")
        bad = Path("/a") / ("x" * 100)
        result = validate_filename_lengths(
            files=[ok, bad],
            limit=50,
            host_name="h",
        )
        assert result.status == Status.Error
        assert "x" * 100 in result.msg


# ---------------------------------------------------------------------------
# Per-host filename length limit
# ---------------------------------------------------------------------------


class TestMaxFilenameLen:
    """``max_filename_len`` exists so a target that rejects long names (FAT
    8.3 without ``CONFIG_FS_FATFS_LFN``) surfaces a clear, actionable error
    instead of the device's opaque ``Failed to open … (-2)``."""

    @pytest.mark.asyncio
    async def test_put_rejects_over_limit_basename_with_clear_message(
        self,
        tmp_path,
    ):
        fake = FakeZephyrFs()
        xfer = ConsoleFileTransfer(
            name="zephyr37_fat",
            exec_cmd=fake.exec_cmd,
            filesystem=FatRamFileSystem(),
            max_filename_len=12,
        )
        # 14 chars > 12: should be rejected before any fs command runs.
        src = tmp_path / "concurrent.bin"
        src.write_bytes(b"x")
        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Error
        assert "concurrent.bin" in err
        assert "12-character" in err
        assert "zephyr37_fat" in err
        # The fake's store stays empty — the check fires before fs_write.
        assert fake.store == {}

    @pytest.mark.asyncio
    async def test_get_rejects_over_limit_basename(self, tmp_path):
        fake = FakeZephyrFs()
        xfer = ConsoleFileTransfer(
            name="zephyr37_fat",
            exec_cmd=fake.exec_cmd,
            filesystem=FatRamFileSystem(),
            max_filename_len=12,
        )
        status, err = _sm(
            await xfer.get_files(src_files=[RAM / "concurrent.bin"], dest_dir=tmp_path)
        )
        assert status == Status.Error
        assert "concurrent.bin" in err

    @pytest.mark.asyncio
    async def test_at_limit_basename_is_accepted(self, tmp_path):
        """A name exactly at the limit must be accepted — off-by-one matters
        because the existing contract test uses ``contract.bin`` (12 chars)."""
        fake = FakeZephyrFs()
        xfer = ConsoleFileTransfer(
            name="zephyr37_fat",
            exec_cmd=fake.exec_cmd,
            filesystem=FatRamFileSystem(),
            max_filename_len=12,
        )
        src = tmp_path / "contract.bin"  # 12 chars exactly
        src.write_bytes(b"ok")
        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Success, err

    @pytest.mark.asyncio
    async def test_default_limit_accepts_typical_filenames(self, tmp_path):
        """Default limit (255 — Linux ``NAME_MAX``) accommodates any name a
        normal filesystem will accept, so the default is essentially a
        runaway-guard rather than a real constraint for realistic workloads."""
        fake = FakeZephyrFs()
        xfer = _console_transfer(fake)  # default max_filename_len=255
        src = tmp_path / "some_quite_long_filename.bin"
        src.write_bytes(b"ok")
        status, err = _sm(await xfer.put_files(src_files=[src], dest_dir=RAM))
        assert status == Status.Success, err

    @pytest.mark.asyncio
    async def test_default_limit_rejects_runaway_filename(self):
        """A pathologically long name (over 255 chars) is rejected even with
        no per-host override — the default catches obvious bugs everywhere.

        The check inspects ``path.name`` only and never touches the host
        filesystem, so the source Path doesn't need a real file behind it
        (which is good — the host's own filesystem also caps at 255)."""
        fake = FakeZephyrFs()
        xfer = _console_transfer(fake)  # default max_filename_len=255
        runaway = Path("/nowhere") / ("x" * 260 + ".bin")
        status, err = _sm(await xfer.put_files(src_files=[runaway], dest_dir=RAM))
        assert status == Status.Error
        assert "255-character" in err


# ---------------------------------------------------------------------------
# tftp — reserved, not implemented
# ---------------------------------------------------------------------------


class TestTftp:
    @pytest.mark.asyncio
    async def test_get_raises_not_implemented(self, tmp_path):
        xfer = _TftpFileTransfer(name="zephyr37_fat")
        with pytest.raises(NotImplementedError):
            await xfer.get_files(src_files=[RAM / "f"], dest_dir=tmp_path)

    @pytest.mark.asyncio
    async def test_put_raises_not_implemented(self, tmp_path):
        xfer = _TftpFileTransfer(name="zephyr37_fat")
        src = tmp_path / "f"
        src.write_bytes(b"data")
        with pytest.raises(NotImplementedError):
            await xfer.put_files(src_files=[src], dest_dir=RAM)


# ---------------------------------------------------------------------------
# Hexdump decoding (the static method, directly)
# ---------------------------------------------------------------------------


class TestDecodeHexdump:
    def test_empty(self):
        assert ConsoleFileTransfer._decode_hexdump("") == b""

    def test_partial_last_line(self):
        data = b"0123456789ABCDEF" + b"GHIJ"  # 16 + 4
        assert ConsoleFileTransfer._decode_hexdump(_hexdump(data)) == data

    def test_no_tab_fixed_column_fallback(self):
        """A hexdump with no tab gutter still decodes via the fixed hex field."""
        chunk = b"hello"
        hex_field = "".join(f"{b:02X} " for b in chunk) + "   " * (16 - len(chunk))
        line = f"00000000  {hex_field}hello"
        assert ConsoleFileTransfer._decode_hexdump(line) == chunk

    def test_gap_raises_value_error(self):
        dump = (
            "00000000  " + " ".join("41" for _ in range(16)) + "\tAAAA\n"
            "00000020  42\tB"  # should be 00000010
        )
        with pytest.raises(ValueError, match="gap or overlap"):
            ConsoleFileTransfer._decode_hexdump(dump)


# ---------------------------------------------------------------------------
# The documented one-at-a-time bound
# ---------------------------------------------------------------------------


def test_console_transfer_is_one_file_at_a_time() -> None:
    """A console transfer keeps exactly one file in flight.

    Inheritance from the base makes it true today; the point of writing it
    down is that a future override fails HERE, beside the promise. The
    families table in ``docs/api/host/transfer.rst`` and both
    ``Host.put``/``Host.get`` docstrings name this backend as one that runs
    one file at a time whatever ``concurrent`` says, and nothing else checks
    that claim against the class.
    """
    xfer = _console_transfer(FakeZephyrFs())

    assert xfer.concurrency_limit == 1
