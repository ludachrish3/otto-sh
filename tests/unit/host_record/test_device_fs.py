"""The device's ``fs`` commands: copies of the product's, and their effect on the device's files."""

import pytest

from . import device_fs
from ._generate import run_call
from ._outcome import COMPLETED
from .calls import Call
from .scenarios import scenarios
from .scenarios_line import DEVICE_FILESYSTEM


def _product_filesystem():
    from otto.host.embedded_filesystem import build_filesystem

    return build_filesystem(DEVICE_FILESYSTEM)


def test_each_recognised_command_is_the_text_the_product_builds():
    fs = _product_filesystem()
    assert fs.write_command("{path}", offset="{offset}", hexbytes="{hexbytes}") == device_fs.WRITE
    assert fs.trunc_command("{path}", length="{length}") == device_fs.TRUNC
    assert fs.read_command("{path}") == device_fs.READ
    assert fs.rm_command("{path}") == device_fs.RM


def test_the_hexdump_is_what_the_products_decoder_reads_back():
    from otto.host.transfer.console import ConsoleFileTransfer

    data = bytes(range(40)) + b"host-record \xff"
    dump = f"File size: {len(data)}\n" + device_fs.hexdump(data)
    assert ConsoleFileTransfer._decode_hexdump(dump) == data


def test_a_line_looks_like_zephyrs_own():
    # subsys/fs/shell.c cmd_read: "%08X  ", "%02X " per byte, padding, one space, the gutter.
    assert device_fs.hexdump(b"AB\n") == "00000000  41 42 0A " + "   " * 13 + " AB.\n"


async def _round_trip(host, scenario, kind):
    from pathlib import Path

    from ._outcome import Transfer
    from .calls_transfer import current_world
    from .double_local import local_dir

    source = local_dir() / "file.bin"
    source.write_bytes(b"x" * 40)
    into = local_dir() / "in"
    into.mkdir()
    put = await host.put(source, Path("/lfs"))
    assert put.is_ok, put
    got = await host.get(Path("/lfs/file.bin"), into)
    return Transfer(
        got, current_world(), local_dir(), fetched={into / "file.bin": "/lfs/file.bin"}, before={}
    )


@pytest.mark.asyncio
async def test_a_put_then_a_get_on_the_device_moves_the_bytes_both_ways():
    scenario = scenarios()["embedded-telnet"]
    call = Call("probe", "get", None, "baseline", "", _round_trip)
    part, _clock = await run_call(scenario, call, dry_run=False, backend="console")
    assert part["outcome"]["outcome"] == COMPLETED, part["outcome"]
    names = [s["step"] for s in part["outside"]]
    assert names.count("device-fs-write") == 2  # 40 bytes in 32-byte chunks
    assert "device-fs-trunc" in names
    assert "device-fs-read" in names


async def _outside_a_mount(host, scenario, kind):
    from pathlib import Path

    from ._outcome import Transfer
    from .calls_transfer import current_world
    from .double_local import local_dir

    source = local_dir() / "file.bin"
    source.write_bytes(b"x")
    result = await host.put(source, Path("/tmp"))
    wanted = {"/tmp/file.bin": (b"x", None)}
    return Transfer(
        result, current_world(), local_dir(), put=wanted, before={"/tmp/file.bin": None}
    )


@pytest.mark.asyncio
async def test_a_put_outside_every_mount_point_fails_as_zephyr_does():
    scenario = scenarios()["embedded-telnet"]
    call = Call("probe", "put", None, "baseline", "", _outside_a_mount)
    part, _clock = await run_call(scenario, call, dry_run=False, backend="console")
    assert part["outcome"]["outcome"] == "failed", part["outcome"]
    [message] = part["outcome"]["messages"]
    assert message.endswith("Failed to open /tmp/file.bin (-2)")


def test_a_relative_name_is_joined_to_the_shells_working_directory():
    # subsys/fs/shell.c:85 cwd "/", create_abs_path: one slash at the root.
    assert device_fs.absolute("file.bin") == "/file.bin"
    assert device_fs.absolute("file.bin", "/lfs") == "/lfs/file.bin"
    assert device_fs.absolute("/lfs/x") == "/lfs/x"


def test_an_empty_file_is_one_write_of_no_bytes():
    fs = _product_filesystem()
    line = fs.write_command("/lfs/empty", offset=0, hexbytes="")
    script, holes = device_fs.recognise(line)
    assert (script.step, holes["hexbytes"]) == ("device-fs-write", "")


def test_a_written_chunk_the_product_cannot_send_is_no_command():
    assert device_fs.recognise("fs write /lfs/x -o 0 4") is None  # a byte is two hex digits
    assert device_fs.recognise("fs write /lfs/x 41") is None  # no -o


def test_only_the_stated_mount_is_mounted():
    from ._files import ROOT
    from .scenarios_line import build_device_world

    world = build_device_world("base")
    world.files.add("/data", "d", 0, 0, 0o777)  # a top-level directory that is no mount
    script, holes = device_fs.recognise("fs write /data/x -o 0 41")
    assert script.apply(world, holes) == ("Failed to open /data/x (-2)\n", device_fs.ENOEXEC)
    script, holes = device_fs.recognise("fs write /lfs/x -o 0 41")
    assert script.apply(world, holes) == ("", 0)
    assert world.files.read(ROOT, "/lfs/x") == b"A"
