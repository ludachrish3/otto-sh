"""Remote path expansion on every BusyBox guest: ash matches, ``od`` frames, names come back whole.

The expansion script (``otto.host.remote_path``) is plain POSIX ``sh`` with
an ``od`` at the end of its pipe. ash is not dash or bash: how it treats a
backslash in an unquoted expanded pattern, and which ``od`` options an old
BusyBox build takes, are its own. So every guest, 1.16.1 to 1.35.0, answers
here for itself, on its default term and transfer.

Each test stages its names in a directory it recreates, so a red run leaves
a rerun clean on a guest whose filesystem lives in RAM.
"""

from pathlib import Path, PurePosixPath

import pytest

from otto.host.host import exec_own
from otto.host.remote_path import decode_answer, expansion_command, literally

pytestmark = [pytest.mark.asyncio]

_DIR = PurePosixPath("/tmp/otto-path-bed")
_CR_NAME = "x\rb.log"

# Each file holds its own name; the CR one is made through printf, the one
# spelling of a carriage return every ash takes.
_STAGE = (
    f"rm -rf {_DIR} && mkdir -p {_DIR} && "
    "for n in 'a*1.log' ab1.log c.log 'app[1].txt' app1.txt; do "
    f'printf %s "$n" > {_DIR}/"$n"; done && '
    f'n=$(printf \'x\\rb.log\') && printf %s "$n" > {_DIR}/"$n"'
)


async def _stage(host) -> None:
    res = await exec_own(host, _STAGE)
    assert res.retcode == 0, f"could not stage {_DIR} on {host.element.name}: {res.output!r}"


async def _answer(host, pattern: str) -> "list[str] | None":
    res = await exec_own(host, expansion_command(pattern))
    assert res.retcode == 0, f"{host.element.name}: the expansion exited {res.retcode}: {res!r}"
    return decode_answer(res.output)


async def test_ash_matches_and_od_frames_every_name(guest):
    host, version = guest
    try:
        await _stage(host)

        escaped = await _answer(host, f"{_DIR}/a\\*?.log")
        every = await _answer(host, f"{_DIR}/*.log")
    finally:
        await exec_own(host, f"rm -rf {_DIR}")

    assert escaped == ["", f"{_DIR}/a*1.log"], (
        f"{host.element.name} (BusyBox {version}): `a\\*?.log` should match only `a*1.log`"
    )
    assert every is not None, f"{host.element.name} (BusyBox {version}): unreadable answer"
    assert every[0] == ""
    assert sorted(every[1:]) == sorted(
        f"{_DIR}/{n}" for n in ("a*1.log", "ab1.log", "c.log", _CR_NAME)
    ), f"{host.element.name} (BusyBox {version}): {every!r}"


async def test_the_home_is_the_sessions_home(guest):
    host, version = guest
    home = await exec_own(host, 'printf %s "$HOME"')
    assert home.retcode == 0, f"{host.element.name}: {home!r}"

    assert await _answer(host, "~") == [home.output], (
        f"{host.element.name} (BusyBox {version}): `~` did not expand to $HOME"
    )


async def test_a_glob_get_fetches_each_name_whole(guest, tmp_path: Path):
    host, version = guest
    back = tmp_path / "back"
    back.mkdir()
    try:
        await _stage(host)
        # `[!x]` leaves out the CR name, which the shell transfer cannot type
        # into a terminal; the answer test above reads it back whole.
        got = await host.get([Path(f"{_DIR}/[!x]*.log")], back)
    finally:
        await exec_own(host, f"rm -rf {_DIR}")

    assert got.status.is_ok, f"{host.element.name} (BusyBox {version}): {got}"
    assert sorted(p.name for p in back.iterdir()) == sorted(["a*1.log", "ab1.log", "c.log"])
    for f in back.iterdir():
        assert f.read_bytes() == f.name.encode(), (
            f"{host.element.name}: {f.name!r} came back as another file"
        )


async def test_otto_own_name_is_never_a_pattern(guest, tmp_path: Path):
    """``app[1].txt`` from a walk or a haul is that file, not ``app1.txt``."""
    host, version = guest
    back = tmp_path / "back"
    back.mkdir()
    try:
        await _stage(host)
        got = await literally(host.get([Path(f"{_DIR}/app[1].txt")], back))
    finally:
        await exec_own(host, f"rm -rf {_DIR}")

    assert got.status.is_ok, f"{host.element.name} (BusyBox {version}): {got}"
    assert [p.name for p in back.iterdir()] == ["app[1].txt"]
    assert (back / "app[1].txt").read_bytes() == b"app[1].txt"
