"""Integration tests for the completion fast path over the sub-caches.

These tests invoke the installed ``otto`` entrypoint as a subprocess with the
``_OTTO_COMPLETE`` environment variable set, exercising the real
shell-completion code path.  (The installed entrypoint rather than ``python -m
otto``: Click matches ``_OTTO_COMPLETE`` against ``sys.argv[0]``, which ``-m``
sets to ``__main__``.)  The controlled environment and subprocess-coverage
wiring come from :func:`tests.e2e._otto_subprocess.run_otto`. Every sub-cache a
TAB reads is built first by the real refresher (:func:`_seed`), so each TAB here
answers from its records.
"""

import os
import subprocess
from pathlib import Path

import pytest

from otto.config.home import workspace_key
from otto.config.remote_completion_cache import REMOTE_CACHE_FILENAME
from tests.e2e._otto_subprocess import PROJECT1, PROJECT_E2E, run_otto

pytestmark = [pytest.mark.hostless, pytest.mark.xdist_group("completion_cache")]


def _run_otto(
    argv: list[str],
    *,
    xdir: Path | None,
    comp_words: str | None = None,
    comp_cword: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``otto ARGV`` against the project1 fixture, optionally in completion mode.

    *comp_words* / *comp_cword* add the trio a completing shell would export;
    everything else (clean env, subprocess coverage, ``OTTO_XDIR``) comes from
    the shared runner.
    """
    env: dict[str, str] = {}
    if comp_words is not None:
        env["_OTTO_COMPLETE"] = "complete_bash"
        env["COMP_WORDS"] = comp_words
        env["COMP_CWORD"] = comp_cword or "1"
    if extra_env:
        env.update(extra_env)

    # Pin the user-level home under the test's own tmp dir. The completion
    # cache lives in the WORKSPACE HOME now, not the xdir, so without this
    # every test here would read and write the developer's real ~/.otto.
    if xdir is not None:
        env.setdefault("OTTO_HOME", str(_home(xdir)))
    return run_otto(argv, xdir=xdir, roots=PROJECT1, extra_env=env)


def _home(xdir: Path) -> Path:
    """This test's private OTTO_HOME, kept beside its xdir."""
    return xdir / "otto-home"


def _seed(xdir: Path, extra_env: dict[str, str] | None = None) -> None:
    """Have the refresher build every sub-cache, test tables included, and wait it out."""
    from tests._fixtures.subcache_records import warm_subcaches

    env = {**os.environ, "OTTOPATH": str(PROJECT1), "OTTO_HOME": str(_home(xdir))}
    warm_subcaches({**env, **(extra_env or {})})


def _registered(xdir: Path) -> dict:
    """The ``registered`` record's payload in this test's workspace."""
    from otto.subcache import locate_workspace_dir, read_record, record_path, schema_dir

    env = {"OTTOPATH": str(PROJECT1), "OTTO_HOME": str(_home(xdir))}
    record = read_record(record_path(schema_dir(locate_workspace_dir(env)), "registered"))
    assert record is not None
    return record.payload


def _cache_file(xdir: Path) -> Path:
    """Where the cache lands: the workspace home, keyed by the project-root set.

    Derived through ``workspace_key`` rather than spelled out, so this helper
    cannot drift from the product's own keying -- which is the whole reason the
    cache moved out of the xdir.
    """
    return _home(xdir) / workspace_key([PROJECT1]) / "completion_cache.json"


def test_the_registered_record_carries_option_schemas(tmp_path: Path) -> None:
    """Recorded instructions carry their option schemas for reconstruction."""
    _seed(tmp_path)

    payload = _registered(tmp_path)
    # An instruction we know has an own options class — project1's test-instruction.
    instruction = next(i for i in payload["instructions"] if i["name"] == "test-instruction")
    opts = instruction["options"]
    assert opts, "expected test-instruction to have cached options"
    option_names = {o["name"] for o in opts}
    # Its own field plus the inherited ProjectOptions ones.
    assert {"debug", "lab_env"} <= option_names
    # `otto test`'s run flags belong to that command, not an instruction.
    assert option_names.isdisjoint(
        {"markers", "iterations", "duration", "threshold", "results"},
    )
    # Each option dict carries the keys the rebuilder needs
    first = opts[0]
    assert set(first.keys()) >= {"name", "flags", "kind", "default", "help"}
    assert first["kind"] in {"str", "int", "float", "bool", "path", "str_list"}


def test_fast_path_uses_cache_for_top_level_completion(tmp_path: Path) -> None:
    """After the cache is seeded, `otto <TAB>` returns the known subcommands."""
    _seed(tmp_path)

    result = _run_otto(
        [],
        xdir=tmp_path,
        comp_words="otto ",
        comp_cword="1",
    )
    assert result.returncode == 0, result.stderr
    # Click completion emits one candidate per line as "plain,<name>".
    names = {line.split(",", 1)[-1] for line in result.stdout.splitlines() if line}
    assert {"run", "test", "monitor", "cov", "host"} <= names


def test_fast_path_returns_cached_instructions(tmp_path: Path) -> None:
    """`otto run <TAB>` should list instructions from the cache."""
    _seed(tmp_path)

    result = _run_otto(
        [],
        xdir=tmp_path,
        comp_words="otto run ",
        comp_cword="2",
    )
    assert result.returncode == 0, result.stderr
    assert "test-instruction" in result.stdout


def test_fast_path_returns_cached_test_names(tmp_path: Path) -> None:
    """`otto test <TAB>` lists test and class names from the static parse."""
    _seed(tmp_path)

    result = _run_otto(
        [],
        xdir=tmp_path,
        comp_words="otto test ",
        comp_cword="2",
    )
    assert result.returncode == 0, result.stderr
    assert "TestDevice" in result.stdout
    assert "TestCoverageProduct" in result.stdout


def _host_completions(result: subprocess.CompletedProcess[str]) -> set[str]:
    """Parse Click's ``plain,<name>`` completion lines into a name set."""
    return {line.split(",", 1)[-1] for line in result.stdout.splitlines() if line}


# tech1/lab.jsonnet splits into two labs: `unix` (test1/test2/test3) and
# `embedded` (test4/zephyr*). Lab-scoped `otto host <TAB>` must show one, not both.
_UNIX = {"test1", "test2", "test3"}
# Every Zephyr element carries an underscore (`zephyr37_lfs`) and slugs to a
# hyphen (`zephyr37-lfs`) under the host-id rules: an underscore *inside* an
# element folds to a hyphen; only the `_` between element and board survives.
# None of these hosts declares a board, so every id here is the slug of the
# element alone.
_EMBEDDED = {"test4", "zephyr37-fat", "zephyr27-fat", "zephyr37-lfs"}


def test_host_completion_scoped_by_lab_flag(tmp_path: Path) -> None:
    """`otto -l unix host <TAB>` offers only the unix lab's hosts."""
    _seed(tmp_path)

    result = _run_otto(
        [],
        xdir=tmp_path,
        comp_words="otto -l unix host ",
        comp_cword="4",
    )
    assert result.returncode == 0, result.stderr
    names = _host_completions(result)
    # unix members + the always-present built-in `local` are offered;
    # embedded-lab hosts are filtered out.
    assert names >= _UNIX
    assert "local" in names
    assert names.isdisjoint(_EMBEDDED), f"embedded hosts leaked: {names & _EMBEDDED}"


def test_host_completion_scoped_by_lab_envvar(tmp_path: Path) -> None:
    """`OTTO_LAB=embedded otto host <TAB>` offers only the embedded lab's hosts."""
    _seed(tmp_path)

    result = _run_otto(
        [],
        xdir=tmp_path,
        comp_words="otto host ",
        comp_cword="2",
        extra_env={"OTTO_LAB": "embedded"},
    )
    assert result.returncode == 0, result.stderr
    names = _host_completions(result)
    assert names >= _EMBEDDED
    assert "local" in names
    assert names.isdisjoint(_UNIX), f"unix hosts leaked: {names & _UNIX}"


def test_host_completion_unscoped_shows_all_hosts(tmp_path: Path) -> None:
    """Without a lab, `otto host <TAB>` still offers the whole fleet."""
    _seed(tmp_path)

    result = _run_otto([], xdir=tmp_path, comp_words="otto host ", comp_cword="2")
    assert result.returncode == 0, result.stderr
    names = _host_completions(result)
    assert names >= (_UNIX | _EMBEDDED | {"local"})


def test_no_xdir_still_caches(tmp_path: Path) -> None:
    """Without OTTO_XDIR the cache still works -- it lives in the workspace home.

    THIS TEST ONCE ASSERTED THE OPPOSITE, and the inversion is the point.
    The cache used to be stored under the xdir, so no xdir meant completion
    caching silently disabled on every invocation -- paying the slow path
    forever without being told. The workspace home is a stable per-user
    location derived from ``OTTOPATH`` alone, so that case no longer
    exists: a TAB with no xdir has its sub-caches built there.
    """
    from otto.home_root import SCHEMA_DIRNAME
    from otto.subcache import BUILD_TIMEOUT_ENV_VAR
    from tests._fixtures.recorded_tab import settle

    home = tmp_path / "otto-home"
    result = _run_otto(
        [],
        xdir=None,
        comp_words="otto ",
        comp_cword="1",
        extra_env={"OTTO_HOME": str(home), BUILD_TIMEOUT_ENV_VAR: "60"},
    )
    assert result.returncode == 0, result.stderr
    settle({"OTTOPATH": str(PROJECT1), "OTTO_HOME": str(home)})
    assert [p for p in home.rglob("*.json") if SCHEMA_DIRNAME in p.parts], (
        f"no sub-cache written under {home}; no-xdir must not disable caching"
    )


def test_a_tab_on_an_empty_home_builds_its_sub_caches(tmp_path: Path) -> None:
    """Completion with an empty home still answers: the TAB has its sub-caches built."""
    from otto.subcache import BUILD_TIMEOUT_ENV_VAR, locate_workspace_dir, record_path, schema_dir
    from tests._fixtures.recorded_tab import settle

    result = _run_otto(
        [],
        xdir=tmp_path,
        comp_words="otto ",
        comp_cword="1",
        extra_env={BUILD_TIMEOUT_ENV_VAR: "60"},
    )
    assert result.returncode == 0, result.stderr
    names = {line.split(",", 1)[-1] for line in result.stdout.splitlines() if line}
    assert {"run", "test"} <= names
    env = {"OTTOPATH": str(PROJECT1), "OTTO_HOME": str(_home(tmp_path))}
    settle(env)
    directory = schema_dir(locate_workspace_dir(env))
    assert Path(record_path(directory, "registered")).is_file()


def test_fast_path_completes_plugin_group_children(tmp_path: Path) -> None:
    """`otto e2etool <TAB>` on the FAST path lists the plugin group's children.

    Bootstrap is skipped during completion, so the plugin's Typer app never
    materializes — the children must come back from the cache's serialized
    child metadata (closing the boundary previously documented in
    extending-cli.md).
    """
    plugin_project = {"OTTOPATH": str(PROJECT_E2E)}
    _seed(tmp_path, plugin_project)

    result = _run_otto(
        [],
        xdir=tmp_path,
        comp_words="otto e2etool ",
        comp_cword="2",
        extra_env=plugin_project,
    )
    assert result.returncode == 0, result.stderr
    assert "ping" in result.stdout
    assert "pong" in result.stdout


def test_slow_path_descends_into_subcommand(tmp_path: Path) -> None:
    """`otto run <TAB>` on a cache miss must list live instruction names.

    Pins that completion descent resolves the real run group via the
    pending-token snapshot alone (no cache, no COMP_WORDS token sniffing).
    The miss is built within the TAB's deadline, given room as every cold
    TAB here is: a loaded runner must not turn the answer empty.
    """
    from otto.subcache import BUILD_TIMEOUT_ENV_VAR
    from tests._fixtures.recorded_tab import settle

    result = _run_otto(
        [],
        xdir=tmp_path,
        comp_words="otto run ",
        comp_cword="2",
        extra_env={BUILD_TIMEOUT_ENV_VAR: "60"},
    )
    settle({"OTTOPATH": str(PROJECT1), "OTTO_HOME": str(_home(tmp_path))})
    assert result.returncode == 0, result.stderr
    assert "test-instruction" in result.stdout


def test_fast_path_returns_static_parent_options(tmp_path: Path) -> None:
    """`otto test --<TAB>` must include parent-callback options like --cov.

    Regression guard: the old fast path attached empty placeholder sub-Typers
    that stripped these options from the completion surface.
    """
    _seed(tmp_path)

    result = _run_otto(
        [],
        xdir=tmp_path,
        comp_words="otto test --",
        comp_cword="2",
    )
    assert result.returncode == 0, result.stderr
    flags = set(result.stdout.splitlines())
    # Click emits "plain,--flag\n"; match on substring to cover both shapes.
    blob = result.stdout
    # Run flags (--markers / --iterations / --threshold / ...) live on the
    # ``otto test`` command alongside --cov / --cov-dir / --list-tests.
    for flag in (
        "--cov",
        "--cov-dir",
        "--list-tests",
        "--markers",
        "--iterations",
        "--duration",
        "--threshold",
        "--results",
    ):
        assert flag in blob, f"{flag!r} missing from: {flags!r}"


def test_fast_path_offers_run_flags_after_a_name(tmp_path: Path) -> None:
    """`otto test TestDevice --<TAB>`: a name is a positional, so every flag still applies."""
    _seed(tmp_path)

    result = _run_otto(
        [],
        xdir=tmp_path,
        comp_words="otto test TestDevice --",
        comp_cword="3",
    )
    assert result.returncode == 0, result.stderr
    blob = result.stdout
    for flag in ("--markers", "--iterations", "--threshold", "--list-tests"):
        assert flag in blob, f"{flag!r} missing after a name: {blob!r}"


def test_fast_path_returns_host_ids_for_host_subcommand(tmp_path: Path) -> None:
    """`otto host <TAB>` must complete host IDs from the configured lab.json.

    The completer in ``otto.cli.host`` runs during completion before
    :func:`otto.bootstrap.bootstrap` registers project init modules — this test
    proves host IDs reach the shell.
    """
    _seed(tmp_path)

    result = _run_otto(
        [],
        xdir=tmp_path,
        comp_words="otto host ",
        comp_cword="2",
    )
    assert result.returncode == 0, result.stderr
    # tech1/lab.jsonnet in project1 defines test1, test2, test3.
    blob = result.stdout
    for host_id in ("test1", "test2", "test3"):
        assert host_id in blob, f"{host_id!r} missing from: {blob!r}"


def test_cache_clear_removes_both_cache_files(tmp_path: Path) -> None:
    """`otto cache clear` (successor to the removed root flag) unlinks BOTH cache files."""
    cache_file = _cache_file(tmp_path)
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text("{}")  # the observed-state file a docker or tunnel listing writes

    # The remote-path sidecar is only written by a live remote listing; seed
    # it directly rather than driving that path for real.
    sidecar = cache_file.with_name(REMOTE_CACHE_FILENAME)
    sidecar.write_text("{}")

    result = _run_otto(["cache", "clear"], xdir=tmp_path)
    assert result.returncode == 0, result.stderr
    assert not cache_file.exists()
    assert not sidecar.exists(), "sidecar survived otto cache clear"


@pytest.mark.serial_timing
def test_a_record_past_its_ttl_is_served_then_rebuilt(tmp_path: Path) -> None:
    """A sub-cache record older than its TTL still answers the TAB, which queues its rebuild.

    The successor of the old layout's TTL miss: a TAB never waits on an
    expired record; it answers from it and the refresher renews it after.
    """
    import time as _time

    from otto.subcache import locate_workspace_dir, read_record, record_path, schema_dir
    from tests._fixtures.recorded_tab import settle
    from tests._fixtures.subcache_records import rewrite_record

    _seed(tmp_path)
    env = {"OTTOPATH": str(PROJECT1), "OTTO_HOME": str(_home(tmp_path))}
    directory = schema_dir(locate_workspace_dir(env))
    stale = _time.time() - 25 * 60 * 60  # past the 24h TTL
    rewrite_record("registered", directory=directory, built_at=stale, checked_at=stale)

    result = _run_otto([], xdir=tmp_path, comp_words="otto ", comp_cword="1")
    assert result.returncode == 0, result.stderr
    assert "run" in result.stdout.split(), result.stdout  # answered from the expired record

    settle(env)
    record = read_record(record_path(directory, "registered"))
    assert record is not None
    assert abs(record.built_at - _time.time()) < 120, "the expired record was not rebuilt"
