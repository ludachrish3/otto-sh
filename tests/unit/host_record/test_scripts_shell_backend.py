"""The shell backend's scripts: each the product's text, each applied as the user it runs as."""

import base64
import hashlib
from pathlib import Path

import pytest

from ._files import ROOT, Who
from ._ledger import Ledger
from ._record import Recorder
from ._shell import Shell, load_scripts, recognise
from .scenarios_ssh import build_world
from .scripts_shell_backend import (
    SCRIPTS_SHELL_BACKEND,
    ensure_registered,
    redirect_refused,
)
from .su_model import run_inner

DROP = "/srv/drop"
"""A directory every account may write, without the sticky bit: mode bits alone decide."""
DATA = b"host-record transfer bytes\n"


def _shell(user: str) -> tuple[Shell, Ledger]:
    load_scripts()
    ensure_registered()
    world = build_world("base")
    world.files.add("/srv", "d", 0, 0, 0o755)
    world.files.add(DROP, "d", 0, 0, 0o777)
    ledger = Ledger()
    return Shell(world, Recorder(ledger), ledger, user=user, channel="c1.ch1"), ledger


def _who(shell: Shell, user: str) -> Who:
    return shell.world.accounts[user].who


def _put_lines(temp: str, dst: str, data: bytes = DATA) -> list[str]:
    encoded = base64.b64encode(data).decode()
    return [
        f"printf %s {encoded} | base64 -d > {temp}",
        f"md5sum -- {temp}",
        f"mv -- {temp} {dst}",
    ]


# --- the named test ---


def test_the_shell_backends_put_onto_an_existing_file_replaces_it_by_rename():
    """frank's file, which alice may not write, is replaced by alice's verified temp: the
    rename needs only the directory, and the file is now alice's, with the temp's mode."""
    shell, ledger = _shell("alice")
    files = shell.world.files
    frank = _who(shell, "frank")
    files.add(f"{DROP}/file.bin", "f", frank.uid, frank.gid, 0o640, b"theirs")
    temp = f"{DROP}/file.bin.otto-00000001"
    out = [run_inner(shell, line) for line in _put_lines(temp, f"{DROP}/file.bin")]
    assert [status for _out, status in out] == [0, 0, 0]
    node = files.stat(ROOT, f"{DROP}/file.bin")
    # The temp's mode (0666 less umask 022) and alice's group: not frank's 0640 and gid 1005.
    assert (node.data, node.uid, node.gid, node.mode & 0o777) == (DATA, 1000, 1000, 0o644)
    assert files.listdir(ROOT, DROP) == ["file.bin"]
    assert not ledger.faults


def test_in_sticky_tmp_the_rename_over_another_users_file_is_refused():
    """The sticky rule (EPERM) stops the rename; frank's file is unchanged, the temp stays."""
    shell, _ledger = _shell("alice")
    files = shell.world.files
    frank = _who(shell, "frank")
    files.add("/tmp/file.bin", "f", frank.uid, frank.gid, 0o644, b"theirs")
    temp = "/tmp/file.bin.otto-00000001"
    *_, (said, status) = [run_inner(shell, line) for line in _put_lines(temp, "/tmp/file.bin")]
    assert status == 1
    assert said == f"mv: cannot move '{temp}' to '/tmp/file.bin': Operation not permitted\n"
    assert files.stat(ROOT, "/tmp/file.bin").data == b"theirs"


def test_the_checksum_is_md5sums_line():
    shell, _ledger = _shell("alice")
    shell.world.files.add("/tmp/f", "f", 1000, 1000, 0o600, DATA)
    assert run_inner(shell, "md5sum -- /tmp/f") == (f"{hashlib.md5(DATA).hexdigest()}  /tmp/f\n", 0)  # noqa: S324


def test_a_file_the_user_may_not_read_has_no_checksum():
    shell, _ledger = _shell("alice")
    shell.world.files.add("/tmp/f", "f", 1001, 1001, 0o600, DATA)
    assert run_inner(shell, "md5sum -- /tmp/f") == ("md5sum: /tmp/f: Permission denied\n", 1)


def test_appended_chunks_reassemble_in_order():
    shell, _ledger = _shell("alice")
    first, second = base64.b64encode(b"abc").decode(), base64.b64encode(b"def").decode()
    run_inner(shell, f"printf %s {first} | base64 -d > /tmp/t")
    run_inner(shell, f"printf %s {second} | base64 -d >> /tmp/t")
    assert shell.world.files.stat(ROOT, "/tmp/t").data == b"abcdef"


def test_a_refused_redirection_is_the_reading_shells_words_and_base64_does_not_run():
    shell, _ledger = _shell("alice")
    with shell.read_by("bash"):
        said = run_inner(
            shell, f"printf %s {base64.b64encode(DATA).decode()} | base64 -d > /root/t"
        )
    assert said == ("bash: line 1: /root/t: Permission denied\n", 1)


def _denied() -> Exception:
    from ._files import DeniedError

    return DeniedError("/root/t")


def test_dash_words_a_refused_redirection_its_own_way():
    shell, _ledger = _shell("dave")  # /bin/sh
    with shell.read_by("sh"):
        assert redirect_refused(shell, "/root/t", _denied(), output=True) == (
            "sh: 1: cannot create /root/t: Permission denied\n",
            2,
        )
        assert redirect_refused(shell, "/root/t", _denied(), output=False) == (
            "sh: 1: cannot open /root/t: Permission denied\n",
            2,
        )


def test_a_missing_base64_still_leaves_the_redirection_made():
    shell, _ledger = _shell("alice")
    shell.world.tools = shell.world.tools - {"base64"}
    with shell.read_by("bash"):
        out, status = run_inner(shell, "printf %s YWJj | base64 -d > /tmp/t")
    assert status == 127
    assert "base64" in out
    assert shell.world.files.stat(ROOT, "/tmp/t").data == b""


def test_a_get_chunk_of_a_file_the_user_may_not_read_prints_nothing_and_succeeds():
    """dd's refusal goes to /dev/null; the pipeline's status is base64's."""
    shell, _ledger = _shell("alice")
    shell.world.files.add("/tmp/f", "f", 1001, 1001, 0o600, DATA)
    line = "dd if=/tmp/f bs=4096 skip=0 count=1 2>/dev/null | base64"
    assert run_inner(shell, line) == ("", 0)


def test_a_get_chunk_is_wrapped_at_76_columns():
    shell, _ledger = _shell("alice")
    data = bytes(range(256)) * 20
    shell.world.files.add("/tmp/f", "f", 1000, 1000, 0o600, data)
    out, status = run_inner(shell, "dd if=/tmp/f bs=4096 skip=1 count=1 2>/dev/null | base64")
    assert status == 0
    assert {len(line) for line in out.splitlines()[:-1]} == {76}
    assert base64.b64decode("".join(out.split())) == data[4096:8192]


def test_the_size_of_a_missing_file_is_stats_refusal():
    shell, _ledger = _shell("alice")
    assert run_inner(shell, "stat -c %s -- /tmp/none") == (
        "stat: cannot statx '/tmp/none': No such file or directory\n",
        1,
    )


def test_mv_without_f_asking_on_a_terminal_is_a_fault():
    shell, ledger = _shell("alice")
    files = shell.world.files
    files.add(f"{DROP}/file.bin", "f", 1005, 1005, 0o644, b"theirs")
    files.add(f"{DROP}/t", "f", 1000, 1000, 0o644, DATA)
    shell.terminal = True
    with pytest.raises(Exception, match="would ask"):
        run_inner(shell, f"mv -- {DROP}/t {DROP}/file.bin")
    assert ledger.faults


# --- the copies are the product's: drive the product's own transfer ---


class _Userland:
    """What the shell backend asks of the host's userland: a GNU host with md5sum."""

    base64_flag = "-d"
    checksum = "md5sum"
    stat_size = "stat"

    async def resolve(self) -> None:
        return None

    def is_settled(self, *, name: str) -> bool:
        return True


async def _typed_by_the_product(shell: Shell) -> tuple:
    """Drive ``ShellFileTransfer.run_put``/``run_get`` against the shell model; each line it
    typed, by the call."""
    from otto.host.transfer.shell import ShellFileTransfer
    from otto.result import CommandResult
    from otto.utils import Status

    typed: list[tuple[str, str]] = []
    call = [""]

    async def exec_cmd(command: str, **options: object) -> CommandResult:
        typed.append((call[0], command))
        with shell.read_by("bash"):  # as sshd runs a channel's command: bash -c
            out, status = run_inner(shell, command)
        return CommandResult(
            status=Status.Success if status == 0 else Status.Failed, output=out, retcode=status
        )

    backend = ShellFileTransfer(
        connections=None,  # type: ignore[arg-type] -- not reached by run_put/run_get
        name="box",
        exec_cmd=exec_cmd,
        userland=_Userland(),  # type: ignore[arg-type]
    )
    return typed, call, backend


@pytest.mark.asyncio
async def test_every_line_the_product_types_is_recognised_and_every_recogniser_is_pinned(
    tmp_path: Path,
):
    shell, ledger = _shell("alice")
    files = shell.world.files
    files.add("/tmp/remote.bin", "f", 1000, 1000, 0o600, DATA)
    files.add("/tmp/blocked", "d", 0, 0, 0o755)
    typed, call, backend = await _typed_by_the_product(shell)
    full = tmp_path / "full.bin"
    full.write_bytes(DATA * 200)  # two chunks
    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")
    blocked = tmp_path / "blocked.bin"
    blocked.write_bytes(DATA)
    for name, run in (
        ("put", lambda: backend.run_put([full], Path("/tmp"), progress_factory=None)),
        ("put empty", lambda: backend.run_put([empty], Path("/tmp"), progress_factory=None)),
        (
            "put refused",
            lambda: backend.run_put([blocked], Path("/tmp/blocked"), progress_factory=None),
        ),
        (
            "get",
            lambda: backend.run_get([Path("/tmp/remote.bin")], tmp_path, progress_factory=None),
        ),
    ):
        call[0] = name
        await run()
    seen: dict[str, list[str]] = {}
    for name, line in typed:
        found = recognise(line)
        assert found is not None, line
        assert found[0] in SCRIPTS_SHELL_BACKEND, line
        seen.setdefault(name, []).append(found[0].apply.__name__.lstrip("_"))
    assert seen == {
        "put": ["put_first", "put_more", "checksum", "move"],
        "put empty": ["put_empty", "checksum", "move"],
        "put refused": ["put_first", "remove"],
        "get": ["size", "get_chunk", "checksum"],
    }
    assert {s.apply.__name__.lstrip("_") for s in SCRIPTS_SHELL_BACKEND} == {
        name for names in seen.values() for name in names
    }
    assert files.stat(ROOT, "/tmp/full.bin").data == DATA * 200
    assert (tmp_path / "remote.bin").read_bytes() == DATA
    assert not ledger.faults
