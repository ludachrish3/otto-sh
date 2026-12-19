"""A TAB that finds a sub-cache missing has it built, so the next TAB is served by the shim.

The test table above all: the first test-name TAB of a workspace waits for the
refresher's collection, and the table it writes is current on arrival."""

import os
import subprocess
import sys
from pathlib import Path

from otto.config.env import is_otto_env_var
from otto.subcache import BUILD_TIMEOUT_ENV_VAR, locate_workspace_dir
from tests._fixtures.generated_project import generate_project
from tests._fixtures.recorded_tab import settle
from tests._fixtures.subcache_records import warm_subcaches

_OTTO = Path(sys.executable).with_name("otto")


def _env(project: Path, home: Path) -> dict[str, str]:
    # Bytecode writing stays ON, as in a real shell, whatever the parent's
    # environment says: the repair must hold without anyone switching it off.
    env = {
        k: v
        for k, v in os.environ.items()
        if not is_otto_env_var(k) and k != "PYTHONDONTWRITEBYTECODE"
    }
    env.update(OTTOPATH=str(project), OTTO_HOME=str(home))
    env[BUILD_TIMEOUT_ENV_VAR] = "60"  # a loaded machine must not turn the first TAB partial
    return env


def _tab(env: dict[str, str], words: str, cword: int) -> subprocess.CompletedProcess:
    complete_env = {
        **env,
        "_OTTO_COMPLETE": "complete_bash",
        "COMP_WORDS": words,
        "COMP_CWORD": str(cword),
    }
    return subprocess.run(
        [str(_OTTO)],
        env=complete_env,
        capture_output=True,
        text=True,
        check=False,
    )


def _tests_site_outcome(env: dict[str, str]):
    from otto import _shim_complete as sc

    environ = {
        **env,
        "_OTTO_COMPLETE": "complete_bash",
        "COMP_WORDS": "otto test ",
        "COMP_CWORD": "2",
    }
    return sc.answer_or_reason(environ)


def _table_is_current(project: Path, home: Path) -> bool:
    """What the refresher's check would find: nothing the table tracks has moved."""
    from otto.config import collected_tests as ct
    from otto.config.project import Project

    workspace = Path(locate_workspace_dir({"OTTOPATH": str(project), "OTTO_HOME": str(home)}))
    live = Project(root=project)
    table = ct.read_tables([live], home=workspace).get(str(project))
    return table is not None and ct.classify(live, table).is_current


def _arm_bootstrap_sentinel(project: Path) -> Path:
    """Make the project's init module touch a sentinel file when bootstrap imports it.

    Only ``otto.config.project.discover()``'s registration pass imports init
    modules; the completion names fast path's ``_cached_names_payload``
    reads the cached ``names`` section and never runs any project code at all.
    So the sentinel reappearing is proof a FULL bootstrap ran, not merely
    that a cache was consulted — a cache write's mtime moving is not enough
    on its own, since a cache that was already valid is never rewritten
    even when bootstrap runs. Anchored on the INIT module rather than a
    top-level test file: a later task in this plan makes test files load
    lazily, and bootstrap will keep importing init modules regardless.
    """
    marker = project / "bootstrap-ran"
    (project / "pylib" / "genproject_instructions.py").write_text(
        f"open({str(marker)!r}, 'a').close()\n"
    )
    return marker


def test_the_first_tests_tab_has_the_table_built(tmp_path):
    """A workspace with no test table: the first test-name TAB waits for the refresher to
    build it, answers from it, and the next one is the shim's to answer with no check due.

    No pytest config of its own, as a fresh workspace has: the refresher's collection
    must not write `.pytest_cache/` or `__pycache__/` into the tracked tests dir, or
    the table it writes has moved on arrival (#456).
    """
    project = generate_project(tmp_path, files=12, dirs=3)
    env = _env(project, tmp_path / "home")

    tab = _tab(env, "otto test ", 2)
    assert tab.returncode == 0, tab.stderr
    assert "test_x" in tab.stdout.split()
    settle(env)

    warm = _tests_site_outcome(env)
    assert warm.items is not None, f"the first TAB did not build the table: {warm.reason}"
    assert "test_x" in warm.items
    assert warm.refresh == {}, "the build started every check window"
    assert _table_is_current(project, tmp_path / "home"), "the table the TAB wrote moved on arrival"


def test_a_non_stale_handover_does_not_bootstrap(tmp_path):
    """``otto nope <TAB>`` is a resolution handover (unknown command) the shim itself
    cannot answer, but the caches are fine: `entry()` must serve the fallback from the
    installed ``names`` snapshot alone, never running bootstrap.

    ``otto tunnel remove <TAB>`` would NOT prove this: its own completer
    (``_tunnel_id_completer``) calls ``get_projects()`` unconditionally to list live
    tunnels, so it bootstraps regardless — that is a property of
    a LIVE source, not of this task's repair mechanism. ``otto nope <TAB>``
    instead falls back to the top-level command LISTING, which
    ``_OttoGroup.list_commands``/``_cached_stub`` serve from the sub-cache view
    `entry()` installs (see ``_cached_names_payload``), with no live completer
    and so no bootstrap on a cache hit.
    """
    project = generate_project(tmp_path, files=4, dirs=2)
    marker = _arm_bootstrap_sentinel(project)
    env = _env(project, tmp_path / "home")
    subprocess.run([str(_OTTO), "--help"], env=env, capture_output=True, check=True)
    warm_subcaches(env, tables=False)  # the shim's records, built by the refresher
    assert marker.exists(), "the seeding --help call never bootstrapped"
    marker.unlink()

    tab = _tab(env, "otto nope ", 2)
    assert tab.returncode == 0, tab.stderr
    assert not marker.exists(), "a non-stale handover must not bootstrap"


def test_a_seeding_tab_that_writes_bytecode_stays_current(tmp_path):
    """A seeding TAB with bytecode on must not move the table it writes.

    With bytecode on, as in a real shell (see
    ``argv_writing_test_file_bytecode``), importing a test file would create
    ``tests/__pycache__``, moving the mtime of a tests dir the table stats.
    The refresher's collection writes no bytecode, so the table it stores is
    current on arrival and the next test-name TAB asks for no refresh.
    """
    from tests._fixtures.generated_project import argv_writing_test_file_bytecode

    project = generate_project(tmp_path, files=12, dirs=3)
    env = _env(project, tmp_path / "home")
    argv = argv_writing_test_file_bytecode("from otto._shim import main; main()")
    seeded = subprocess.run([*argv, "--help"], env=env, capture_output=True, check=False)
    assert seeded.returncode == 0, seeded.stderr

    tab_env = {
        **env,
        "_OTTO_COMPLETE": "complete_bash",
        "COMP_WORDS": "otto test ",
        "COMP_CWORD": "2",
    }
    tab = subprocess.run(argv, env=tab_env, capture_output=True, text=True, check=False)
    assert tab.returncode == 0, tab.stderr
    settle(env)
    assert not list((project / "tests").rglob("__pycache__")), "the seeding TAB wrote bytecode"

    outcome = _tests_site_outcome(env)
    assert outcome.items is not None, f"the seeded table was not served: {outcome.reason}"
    assert outcome.refresh == {}
    assert _table_is_current(project, tmp_path / "home"), "the seeded table moved on arrival"
