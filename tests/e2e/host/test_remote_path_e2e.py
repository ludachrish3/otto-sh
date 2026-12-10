"""``otto host <vm> get/put`` expand ``~`` and globs on a real host whose ``sh`` is dash.

The expansion script is plain POSIX ``sh``; on the lab's Ubuntu guests that is
dash, which treats a backslash in an unquoted expanded pattern its own way.
Driven through the real ``otto`` entry point and the host's own transfer, so
the CLI's quoting, the match and the transfer all answer together.

These tests require the live Vagrant bed. On bed-unreachable they FAIL with a
clear host-named error; they never skip.
"""

import subprocess
import uuid
from pathlib import Path

import pytest

from tests._fixtures._host_pool import UNIX_POOL as _UNIX_POOL
from tests._fixtures._host_pool import lease_unix_host
from tests.e2e._otto_subprocess import PROJECT1, run_otto

pytestmark = [pytest.mark.integration, pytest.mark.xdist_group("host_transfer_e2e")]

_LAB = "unix"


def _otto(*args: str, xdir: Path) -> subprocess.CompletedProcess[str]:
    return run_otto(
        list(args), xdir=xdir, roots=PROJECT1, lab=_LAB, extra_argv_prefix=["-R"], timeout=180
    )


def _ok(proc: subprocess.CompletedProcess[str], what: str) -> None:
    assert proc.returncode == 0, f"{what}:\nstdout: {proc.stdout}\nstderr: {proc.stderr}"


@pytest.fixture
def unix_host() -> str:  # type: ignore[type-arg]
    with lease_unix_host(_UNIX_POOL) as element:
        yield element


def test_get_and_put_expand_on_a_dash_host(unix_host: str, tmp_path: Path) -> None:
    tag = f"otto_e2e_path_{uuid.uuid4().hex}"
    remote = f"/tmp/{tag}"
    stage = (
        f"mkdir -p {remote} ~/{tag} && "
        "for n in 'a*1.log' ab1.log c.log 'app[1].txt' app1.txt; do "
        f'printf %s "$n" > {remote}/"$n"; done && '
        f'n=$(printf \'x\\rb.log\') && printf %s "$n" > {remote}/"$n" && '
        "readlink -f /bin/sh"
    )
    try:
        staged = _otto("host", unix_host, "exec", stage, xdir=tmp_path)
        _ok(staged, f"staging {remote} on {unix_host}")
        assert "dash" in staged.stdout, (
            f"{unix_host}: /bin/sh is not dash ({staged.stdout!r}), so this test "
            f"would not measure what it says"
        )

        # A backslash makes the `*` a name; the `?` still matches.
        escaped = tmp_path / "escaped"
        escaped.mkdir()
        _ok(
            _otto("host", unix_host, "get", f"{remote}/a\\*?.log", str(escaped), xdir=tmp_path),
            "get of an escaped glob",
        )
        assert [p.name for p in escaped.iterdir()] == ["a*1.log"]

        # Every match comes back whole; `[!x]` leaves out the CR-named decoy.
        every = tmp_path / "every"
        every.mkdir()
        _ok(
            _otto("host", unix_host, "get", f"{remote}/[!x]*.log", str(every), xdir=tmp_path),
            "get of a glob",
        )
        assert sorted(p.name for p in every.iterdir()) == sorted(["a*1.log", "ab1.log", "c.log"])
        for f in every.iterdir():
            assert f.read_bytes() == f.name.encode(), f"{f.name!r} came back as another file"

        # --no-expand: `[1]` is part of the name.
        literal = tmp_path / "literal"
        literal.mkdir()
        _ok(
            _otto(
                "host",
                unix_host,
                "get",
                "--no-expand",
                f"{remote}/app[1].txt",
                str(literal),
                xdir=tmp_path,
            ),
            "get --no-expand",
        )
        assert (literal / "app[1].txt").read_bytes() == b"app[1].txt"

        # `~` is the login's home, both ways.
        payload = tmp_path / "home.txt"
        payload.write_text("home")
        _ok(_otto("host", unix_host, "put", str(payload), f"~/{tag}", xdir=tmp_path), "put ~")
        home = tmp_path / "home"
        home.mkdir()
        _ok(
            _otto("host", unix_host, "get", f"~/{tag}/home.txt", str(home), xdir=tmp_path),
            "get ~",
        )
        assert (home / "home.txt").read_text() == "home"
    finally:
        _otto("host", unix_host, "exec", f"rm -rf {remote} ~/{tag}", xdir=tmp_path)
