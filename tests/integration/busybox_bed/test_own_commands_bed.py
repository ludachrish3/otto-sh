"""otto's own commands escape the session's aliases on every BusyBox guest; the user's keep them.

A real ash on a real terminal, BusyBox 1.16.1 to 1.35.0, with aliases that
would break each own command that reaches them: ``rm='rm -i'`` (the file
stays), ``base64=false`` and ``uudecode=false`` (every transfer chunk decodes
to nothing). otto types its own commands inside the own-command wrapper
(:meth:`~otto.host.command_frame.BashFrame.own_body`), so none of these
reaches them; a command the user wrote is typed as it is, so the user's
aliases still apply to it.

The guests may not be mutated (``test_session_frame.py``'s note), so the
aliases come from a session-setup hook, registered as
``test_session_setup_bed.py`` registers one: it runs on every session otto
opens, the default one and each exec session, and nothing outlives the
session that defined it. Every test first asserts the alias is there, so a
hook that defined nothing cannot pass the rest.
"""

import hashlib
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

import pytest
import pytest_asyncio

from otto.host.host import exec_own, run_own
from otto.host.session_setup import SESSION_SETUPS, register_session_setup
from tests.integration.busybox_bed.conftest import GUESTS, _build_guest, _require_guest

pytestmark = [pytest.mark.asyncio]

_HOOK = "bed-own-commands-aliases"

# The interrupted command, for a duration no other bed test sleeps for, and the
# pattern that counts its survivors: the bed's `ps | grep -c '[s]leep ...'`
# idiom (test_session_frame.py), whose brackets keep grep from counting itself.
_SLEEP = "sleep 41"
_SLEEP_PATTERN = "[s]leep 41"
_ALIASES = "alias rm='rm -i'; alias base64=false; alias uudecode=false"

# Removed and recreated by each test that uses it, by otto's own commands, so
# a red run leaves a rerun clean on a guest whose filesystem lives in RAM.
_DIR = PurePosixPath("/tmp/otto-own-bed")

# 64 KiB, each 256-byte block rotated by its index, so a chunk out of order
# changes the bytes; every block holds NUL, LF, CR and 0xFF.
_PAYLOAD = b"".join(bytes((v + block) % 256 for v in range(256)) for block in range(256))


async def _define_aliases(session, ctx) -> None:
    await session.run(_ALIASES)


@pytest.fixture
def alias_hook() -> Iterator[str]:
    register_session_setup(_HOOK, _define_aliases, overwrite=True)
    yield _HOOK
    SESSION_SETUPS.unregister(name=_HOOK)


@pytest_asyncio.fixture(params=GUESTS)
async def aliased(request, alias_hook):
    """(host, version), every session of which defines :data:`_ALIASES`."""
    _require_guest(request.param)
    host, version = _build_guest(request.param, session_setup=alias_hook)
    try:
        alias = (await host.run("alias rm")).only
        assert alias.retcode == 0, (
            f"{host.element.name} (BusyBox {version}): the session-setup hook defined no "
            f"`rm` alias ({alias.output!r}), so nothing below would be measured"
        )
        yield host, version
    finally:
        await exec_own(host, f"rm -rf {_DIR}")
        await host.close()


async def _fresh_dir(host) -> PurePosixPath:
    res = await exec_own(host, f"rm -rf {_DIR} && mkdir -p {_DIR}")
    assert res.retcode == 0, f"could not stage {_DIR} on {host.element.name}: {res.output!r}"
    return _DIR


async def test_host_rm_removes_the_file_and_the_users_exec_keeps_it(aliased):
    host, version = aliased
    d = await _fresh_dir(host)
    f, g = d / "f", d / "g"
    made = await exec_own(host, f": > {f} && : > {g}")
    assert made.retcode == 0, f"{made.output!r}"

    removed = await host.rm(f)
    assert removed.status.is_ok, f"{host.element.name}: host.rm failed: {removed.msg!r}"
    assert (await exec_own(host, f"test -e {f}")).retcode == 1, (
        f"{host.element.name} (BusyBox {version}): host.rm reported success and left {f}: "
        f"the session's `rm -i` alias reached otto's own rm"
    )

    kept = await host.exec(f"rm {g}")
    assert kept.retcode == 0, f"{host.element.name}: the user's rm exited {kept.retcode}"
    assert (await exec_own(host, f"test -e {g}")).retcode == 0, (
        f"{host.element.name} (BusyBox {version}): the user's `rm {g}` removed the file, "
        f"so the session's `rm -i` alias did not reach a command the user wrote "
        f"({kept.output!r})"
    )


async def test_a_64k_transfer_is_byte_identical_with_the_codec_aliased(aliased, tmp_path: Path):
    """base64 and uudecode are aliased to ``false``; every chunk still decodes.

    1.16.1 has no base64 applet, so its row rides uuencode; the others ride
    base64 with the unquoted chunk (``printf %s <b64>``) at full size.
    """
    host, version = aliased
    src = tmp_path / "own.bin"
    src.write_bytes(_PAYLOAD)
    back = tmp_path / "back"
    back.mkdir()

    d = await _fresh_dir(host)
    put = await host.put(src, Path(d))
    assert put.status.is_ok, f"put failed on {host.element.name} (BusyBox {version}): {put}"
    got = await host.get(Path(d / src.name), back)
    assert got.status.is_ok, f"get failed on {host.element.name} (BusyBox {version}): {got}"

    sent = hashlib.sha256(_PAYLOAD).hexdigest()
    came = hashlib.sha256((back / src.name).read_bytes()).hexdigest()
    assert came == sent, (
        f"{host.element.name} (BusyBox {version}): the 64 KiB round trip came back as "
        f"sha256 {came}, not {sent}"
    )


async def test_ctrl_c_reaches_an_evald_command(aliased):
    """A timed-out own run is interrupted inside the wrapper's ``eval``, and the session lives.

    ``arm""ed`` prints ``armed`` only when the shell ran it: the echoed
    typed line carries the quotes, so ``armed`` in the output means the
    command started.
    """
    host, version = aliased
    timed = (await run_own(host, f'echo arm""ed; {_SLEEP}', timeout=2.0)).only
    assert timed.timed_out, f"{host.element.name}: expected a timeout, got {timed!r}"
    assert "armed" in timed.output, (
        f"{host.element.name} (BusyBox {version}): the own run timed out before it "
        f"started ({timed.output!r})"
    )

    own = (await run_own(host, "echo ok")).only
    assert own.output == "ok", f"{host.element.name}: own run after the interrupt: {own!r}"
    user = (await host.run("echo ok")).only
    assert user.output == "ok", f"{host.element.name}: run after the interrupt: {user!r}"
    left = (await host.run(f"ps | grep -c '{_SLEEP_PATTERN}'")).only
    assert left.output == "0", (
        f"{host.element.name} (BusyBox {version}): the interrupt did not reach the "
        f"eval'd `{_SLEEP}`; `ps | grep -c` counted {left.output!r}"
    )
    alias = (await host.run("alias rm")).only
    assert alias.retcode == 0, (
        f"{host.element.name} (BusyBox {version}): the session lost its `rm` alias "
        f"after the interrupt ({alias.output!r})"
    )


_TRAPPED_PID = "/tmp/otto-own-trapped-pid"
"""Where the INT-trapping own command writes its pid; removed before and after each run."""


async def test_an_int_trapping_own_command_is_gone_once_its_stop_returns(aliased):
    """A stopped own run that traps INT has exited by the time the stop returns.

    Its handler sleeps 2 s before it exits. Without the wrapper's INT trap,
    ``^C`` kills the wrapper's subshell at once, the shell answers otto's
    recovery, and the command is still in its handler when the next
    command runs. ``kill -0`` on the pid it recorded is the check, read by
    the very next command on the same session. A ``run``, not an ``exec``:
    a stopped exec's pooled session is closed, and the hang-up would end
    the command whether or not the stop waited for it.
    """
    host, version = aliased
    await host.run(f"rm -f {_TRAPPED_PID}; otto_same=yes")
    cmd = (
        f'sh -c \'trap "sleep 2; exit 0" INT; echo $$ > {_TRAPPED_PID}; '
        f'echo arm""ed; while :; do sleep 1; done\''
    )
    try:
        stopped = (await run_own(host, cmd, timeout=3.0)).only
        assert stopped.timed_out, f"{host.element.name}: expected a timeout, got {stopped!r}"
        assert "armed" in stopped.output, (
            f"{host.element.name} (BusyBox {version}): the own run timed out before it "
            f"started ({stopped.output!r})"
        )
        left = (
            await host.run(
                f"p=$(cat {_TRAPPED_PID}); case $p in ''|*[!0-9]*) echo NOPID;; *) "
                f"kill -0 $p 2>/dev/null && echo ALIVE || echo GONE;; esac; echo ${{otto_same-no}}"
            )
        ).only
        assert left.output.split() == ["GONE", "yes"], (
            f"{host.element.name} (BusyBox {version}): the INT-trapping own run was still "
            f"running when its stop returned, left no pid, or its session was replaced "
            f"({left.output!r})"
        )
    finally:
        await host.run(f"rm -f {_TRAPPED_PID}")


async def test_the_nested_exec_subshell_runs(aliased):
    """An own exec is the wrapper's subshell inside the exec frame's: both run."""
    host, version = aliased
    res = await exec_own(host, "echo $((1+2))")
    assert res.retcode == 0, f"{host.element.name} (BusyBox {version}): {res!r}"
    assert res.output == "3", f"{host.element.name} (BusyBox {version}): {res.output!r}"
