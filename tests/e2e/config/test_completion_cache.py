"""Integration tests for the completion cache fast path.

These tests invoke the installed ``otto`` entrypoint as a subprocess with the
``_OTTO_COMPLETE`` environment variable set, exercising the real
shell-completion code path.  (The installed entrypoint rather than ``python -m
otto``: Click matches ``_OTTO_COMPLETE`` against ``sys.argv[0]``, which ``-m``
sets to ``__main__``.)  The controlled environment and subprocess-coverage
wiring come from :func:`tests.e2e._otto_subprocess.run_otto`.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

from otto.config.completion_cache import SCHEMA_VERSION
from otto.config.home import workspace_key
from otto.config.remote_completion_cache import REMOTE_CACHE_FILENAME
from otto.home_root import install_dirname
from tests.e2e._otto_subprocess import PROJECT1, PROJECT_E2E, assert_no_output_dir, run_otto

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


def _cache_file(xdir: Path) -> Path:
    """Where the cache lands: the workspace home, keyed by the project-root set.

    Derived through ``workspace_key`` and ``install_dirname`` (the otto under test
    is this interpreter's install) rather than spelled out, so this helper
    cannot drift from the product's own keying -- which is the whole reason the
    cache moved out of the xdir.
    """
    return _home(xdir) / workspace_key([PROJECT1]) / install_dirname() / "completion_cache.json"


def _read_cache(xdir: Path) -> dict:
    return json.loads(_cache_file(xdir).read_text())


def test_slow_path_seeds_cache(tmp_path: Path) -> None:
    """A non-completion invocation writes the cache for the next run."""
    result = _run_otto(["--help"], xdir=tmp_path)
    assert result.returncode == 0, result.stderr

    cache = _read_cache(tmp_path)
    # Freshly seeded cache carries the current top-level schema stamp;
    # stale-version invalidation is separately pinned by the unit test that
    # writes SCHEMA_VERSION - 1 (tests/unit/config/test_completion_cache_unit.py).
    assert cache["schema"] == SCHEMA_VERSION
    sections = cache["sections"]
    assert set(sections) == {"names", "shim"}
    names = sections["names"]
    assert isinstance(names["generated_at"], int)
    assert names["tainted"] is False
    payload = names["payload"]
    instruction_names = {i["name"] for i in payload["instructions"]}
    assert "test-instruction" in instruction_names
    # `otto test` has no per-test subcommands: its names come from the
    # per-file test tables a pytest collection writes, never from `names`,
    # and a `--help` rebuild collects nothing.
    assert "suites" not in payload
    assert "__collected_tests__" not in cache
    # Host IDs from tests/_fixtures/lab_data/tech1/lab.jsonnet — co-cached
    # alongside instructions so `otto host <TAB>` hits the fast path.
    assert {"test1", "test2", "test3"} <= set(payload["hosts"])
    # docker-capable parents are cached separately so `otto docker --parent <TAB>`
    # only suggests hosts that can actually run containers. All three unix
    # VMs are docker-capable (test1/test2 gained docker for the e2e pool).
    assert payload["docker_hosts"] == ["test1", "test2", "test3"]
    # `otto --help` is informational (it seeds the completion cache under
    # the workspace home, not an output dir) — no per-invocation run dir is created.
    assert_no_output_dir(tmp_path)


def test_slow_path_seeds_cache_with_option_schemas(tmp_path: Path) -> None:
    """Cached instructions carry their option schemas for reconstruction."""
    result = _run_otto(["--help"], xdir=tmp_path)
    assert result.returncode == 0, result.stderr

    payload = _read_cache(tmp_path)["sections"]["names"]["payload"]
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
    seed = _run_otto(["--help"], xdir=tmp_path)
    assert seed.returncode == 0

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
    _run_otto(["--help"], xdir=tmp_path)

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
    _run_otto(["--help"], xdir=tmp_path)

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
    seed = _run_otto(["--help"], xdir=tmp_path)
    assert seed.returncode == 0, seed.stderr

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
    seed = _run_otto(["--help"], xdir=tmp_path)
    assert seed.returncode == 0, seed.stderr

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
    seed = _run_otto(["--help"], xdir=tmp_path)
    assert seed.returncode == 0, seed.stderr

    result = _run_otto([], xdir=tmp_path, comp_words="otto host ", comp_cword="2")
    assert result.returncode == 0, result.stderr
    names = _host_completions(result)
    assert names >= (_UNIX | _EMBEDDED | {"local"})


def test_touching_a_test_file_leaves_the_names_section_valid(tmp_path: Path) -> None:
    """A test file keys no section, so root help keeps serving ``names``.

    No test file can register anything, so an edit to one never moves the
    ``names`` digest, and root help (which reads ``names`` alone) neither
    rebuilds nor rewrites the cache. The per-file test table sees the edit
    through the file's own stat, and the next test-name TAB refreshes it
    behind its answer (``tests/unit/shim/test_differential.py``).
    """
    _run_otto(["--help"], xdir=tmp_path)
    before = _read_cache(tmp_path)["sections"]

    # Bump mtime of a tracked file (the digests use path|mtime_ns|size).
    tracked = PROJECT1 / "tests" / "test_example.py"
    st = tracked.stat()
    new_mtime = st.st_mtime_ns + 1_000_000_000  # +1s in ns
    os.utime(tracked, ns=(st.st_atime_ns, new_mtime))
    try:
        _run_otto(["--help"], xdir=tmp_path)
        after = _read_cache(tmp_path)["sections"]
        assert after["names"]["fingerprint"] == before["names"]["fingerprint"], (
            "a test-file edit moved the names digest"
        )
        assert after == before, "root help rewrote the cache for a test-file edit"
    finally:
        os.utime(tracked, ns=(st.st_atime_ns, st.st_mtime_ns))


def test_no_xdir_still_caches(tmp_path: Path) -> None:
    """Without OTTO_XDIR the cache still works -- it lives in the workspace home.

    THIS TEST PREVIOUSLY ASSERTED THE OPPOSITE, and the inversion is the point.
    The cache used to be stored under the xdir, so ``_cache_path`` returned
    None when no xdir was set and an operator who never set one had completion
    caching silently disabled on every invocation -- paying the slow path
    forever without being told. The workspace home is a stable per-user
    location derived from ``OTTOPATH`` alone, so that case no longer
    exists.
    """
    home = tmp_path / "otto-home"
    result = _run_otto(["--help"], xdir=None, extra_env={"OTTO_HOME": str(home)})
    assert result.returncode == 0, result.stderr
    assert list(home.rglob("completion_cache.json")), (
        f"no cache written under {home}; no-xdir must no longer disable caching"
    )


def test_fast_path_without_matching_cache_falls_through(tmp_path: Path) -> None:
    """Completion with an empty xdir should still succeed (cache miss → slow path)."""
    result = _run_otto(
        [],
        xdir=tmp_path,
        comp_words="otto ",
        comp_cword="1",
    )
    assert result.returncode == 0, result.stderr
    names = {line.split(",", 1)[-1] for line in result.stdout.splitlines() if line}
    assert {"run", "test"} <= names
    # Slow path should have written the cache on the way out.
    assert _cache_file(tmp_path).exists()


def test_fast_path_completes_plugin_group_children(tmp_path: Path) -> None:
    """`otto e2etool <TAB>` on the FAST path lists the plugin group's children.

    Bootstrap is skipped during completion, so the plugin's Typer app never
    materializes — the children must come back from the cache's serialized
    child metadata (closing the boundary previously documented in
    extending-cli.md).
    """
    plugin_project = {"OTTOPATH": str(PROJECT_E2E)}
    seed = _run_otto(["--help"], xdir=tmp_path, extra_env=plugin_project)
    assert seed.returncode == 0, seed.stderr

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
    """
    result = _run_otto(
        [],
        xdir=tmp_path,
        comp_words="otto run ",
        comp_cword="2",
    )
    assert result.returncode == 0, result.stderr
    assert "test-instruction" in result.stdout


def test_fast_path_returns_static_parent_options(tmp_path: Path) -> None:
    """`otto test --<TAB>` must include parent-callback options like --cov.

    Regression guard: the old fast path attached empty placeholder sub-Typers
    that stripped these options from the completion surface.
    """
    _run_otto(["--help"], xdir=tmp_path)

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
    _run_otto(["--help"], xdir=tmp_path)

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
    _run_otto(["--help"], xdir=tmp_path)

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
    _run_otto(["--help"], xdir=tmp_path)
    cache_file = _cache_file(tmp_path)
    assert cache_file.exists()

    # The remote-path sidecar is only written by a live remote listing; seed
    # it directly rather than driving that path for real.
    sidecar = cache_file.with_name(REMOTE_CACHE_FILENAME)
    sidecar.write_text("{}")

    result = _run_otto(["cache", "clear"], xdir=tmp_path)
    assert result.returncode == 0, result.stderr
    assert not cache_file.exists()
    assert not sidecar.exists(), "sidecar survived otto cache clear"


@pytest.mark.serial_timing
def test_ttl_expiry_invalidates_cache(tmp_path: Path) -> None:
    """Cache entries older than the TTL are treated as a miss."""
    import time as _time

    _run_otto(["--help"], xdir=tmp_path)
    data = _read_cache(tmp_path)
    # Push every section 25h into the past — past the 24h TTL.
    stale_ts = int(_time.time()) - 25 * 60 * 60
    for section in data["sections"].values():
        section["generated_at"] = stale_ts
    _cache_file(tmp_path).write_text(json.dumps(data))

    # Run completion; fast path must reject the stale sections and rewrite.
    result = _run_otto(
        [],
        xdir=tmp_path,
        comp_words="otto ",
        comp_cword="1",
    )
    assert result.returncode == 0, result.stderr

    refreshed = _read_cache(tmp_path)["sections"]
    now = int(_time.time())
    # At least one section must carry a fresh generated_at. Using "any"
    # rather than pinning both keeps the test robust against sibling tests
    # that race to bump tracked file mtimes.
    assert any(abs(s["generated_at"] - now) < 60 for s in refreshed.values()), (
        f"no refreshed section after TTL expiry: {refreshed!r}"
    )
