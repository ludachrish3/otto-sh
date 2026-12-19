"""Spec §6 end to end, through the installed binary: the first TAB builds its sub-caches,
a warm one answers from them, and an edit is served stale until the refresher's check."""

import time
from pathlib import Path

import pytest

from otto.subcache import BUILD_TIMEOUT_ENV_VAR, locate_workspace_dir, record_path, schema_dir
from tests._fixtures.labdata import write_lab_json
from tests._fixtures.recorded_tab import settle
from tests._fixtures.shim_project import CREDS, HOSTS, LINKS, make_shim_project
from tests._fixtures.subcache_records import rewrite_record
from tests.e2e._otto_subprocess import run_otto

pytestmark = pytest.mark.hostless


def _tab(project: Path, xdir: Path, words: str, cword: int) -> str:
    result = run_otto(
        [],
        xdir=xdir,
        roots=project,
        extra_env={
            "_OTTO_COMPLETE": "complete_bash",
            "COMP_WORDS": words,
            "COMP_CWORD": str(cword),
            # a loaded machine must not turn the first TAB's bounded build partial
            BUILD_TIMEOUT_ENV_VAR: "60",
        },
    )
    assert result.returncode == 0, result.stderr
    assert "Traceback" not in result.stderr
    return result.stdout


def _env(project: Path, xdir: Path) -> dict[str, str]:
    """What locates the workspace a TAB of :func:`_tab` reads."""
    return {"OTTOPATH": str(project), "OTTO_HOME": str(xdir / "otto-home")}


def test_cold_builds_warm_answers_an_edit_is_served_until_its_check(tmp_path: Path) -> None:
    project = make_shim_project(tmp_path)
    xdir = tmp_path / "xdir"
    xdir.mkdir()
    (xdir / "otto-home").mkdir()
    env = _env(project, xdir)
    directory = schema_dir(locate_workspace_dir(env))
    hosts = Path(record_path(directory, "labs_hosts"))

    cold = _tab(project, xdir, "otto host ", 2)
    assert {"dut1", "dut2", "box", "local"} <= set(cold.split())
    settle(env)
    assert hosts.is_file(), "the first host TAB had the labs_hosts sub-cache built"
    written = hosts.stat().st_mtime_ns

    warm = _tab(project, xdir, "otto host ", 2)
    assert warm == cold
    assert hosts.stat().st_mtime_ns == written, "the warm TAB rewrote its record"

    again = _tab(project, xdir, "otto host dut2 ", 3)
    assert "blink" in again.split()
    settle(env)
    assert hosts.stat().st_mtime_ns == written

    # An edit INSIDE the record's check window is served stale by design (spec §1
    # decision 8): add a host; this TAB neither sees it nor starts a refresh.
    lab = project / "lab" / "lab.json"
    new_host = {"ip": "10.0.0.4", "element": "new", "labs": ["west"], "creds": CREDS}
    write_lab_json(lab, [*HOSTS, new_host], links=LINKS)
    inside = _tab(project, xdir, "otto host ", 2)
    assert inside == cold
    assert "new" not in inside.split()
    settle(env)
    assert hosts.stat().st_mtime_ns == written, "inside the window nothing is checked"

    # Past the window the TAB still answers at once, from the record it has, and
    # queues the check behind the answer: the refresher finds the moved lab file
    # and rebuilds, so the next TAB offers the host.
    rewrite_record("labs_hosts", directory=directory, checked_at=time.time() - 3600)
    behind = _tab(project, xdir, "otto host ", 2)
    assert "new" not in behind.split(), "the check runs behind the answer, never before it"
    settle(env)
    assert hosts.stat().st_mtime_ns > written, "the refresher rebuilt the moved sub-cache"

    after_edit = _tab(project, xdir, "otto host ", 2)
    assert "new" in after_edit.split()
    served = _tab(project, xdir, "otto host ", 2)
    assert served == after_edit
