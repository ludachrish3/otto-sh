"""``otto cache`` — the Typer surface over ``otto.config.cache_maintenance``.

Driven directly with typer's ``CliRunner`` against ``cache_app`` (the shape
``tests/unit/cli/test_schema_cli.py`` and ``test_inventory_cli.py`` use for
the other settings-only, lab-free groups) rather than the root ``app``: every
verb here is a plain ``def``, so there is no lifecycle-bridge/dispatch
machinery to exercise, and going through the sub-app directly keeps
``OTTO_HOME`` the only thing under test.

``_mk_workspace``/``OLD``/``YOUNG`` are Task 1's fixture helper, promoted to
``tests/_fixtures/cache_workspace.py`` (fix round 1) since it is now shared
across two DIFFERENT test directories (``tests/unit/config`` and
``tests/unit/cli``) — the repository convention for that is ``tests/_fixtures/``,
not one test module importing a private helper out of another.

Every presentation assertion below is anchored on the phrase/character the
guard exists for (never a bare word a locals dump or the fixture's own key
could satisfy) precisely so it can be mutation-proven — see the fix-round-1
report for the six-mutation sweep these assertions were built to catch.
"""

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests._fixtures.cache_workspace import OLD, SUBCACHES, YOUNG, _mk_workspace
from tests._fixtures.user_settings import set_cache_enabled

runner = CliRunner()


def _home(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("OTTO_HOME", str(home))
    return home


def test_clear_bare_clears_only_current_workspace(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app
    from otto.config.home import workspace_key

    home = _home(monkeypatch, tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("OTTOPATH", str(project))
    current = _mk_workspace(
        home, workspace_key([project]), cache_age=YOUNG, legacy=True, sidecar=True
    )
    other = _mk_workspace(home, "99999999-other", cache_age=YOUNG, legacy=True)

    result = runner.invoke(cache_app, ["clear"])

    assert result.exit_code == 0
    assert not (current / "completion_cache.json").exists()
    assert not (current / "remote_completion_cache.json").exists()
    assert not (current / SUBCACHES).exists()
    assert (other / "completion_cache.json").is_file()
    assert (other / SUBCACHES).is_dir()
    assert current.exists()  # bare clear never removes the dir


def test_clear_bare_removes_the_bytecode_and_pytests_cache_too(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app
    from otto.config.home import workspace_key

    home = _home(monkeypatch, tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("OTTOPATH", str(project))
    current = _mk_workspace(home, workspace_key([project]), cache_age=YOUNG, session_dirs=True)

    result = runner.invoke(cache_app, ["clear"])

    assert result.exit_code == 0
    assert not (current / "pycache").exists()
    assert not (current / "pytest-cache").exists()
    assert f"removed {current / 'pycache'}" in result.output


def test_clear_bare_reports_nothing_to_remove_when_empty(tmp_path, monkeypatch):
    _home(monkeypatch, tmp_path)
    from otto.cli.cache import cache_app

    result = runner.invoke(cache_app, ["clear"])

    assert result.exit_code == 0
    assert "nothing to remove" in result.output


def test_clear_all_removes_a_recorded_lab_name_record(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app
    from otto.config.home import lab_names_cache_dir
    from otto.labs.last_good import last_good, record_last_good

    _home(monkeypatch, tmp_path)
    record_last_good(identity="abc", names=["router-lab.east"])
    record = lab_names_cache_dir() / "abc.json"
    assert record.is_file()

    bare = runner.invoke(cache_app, ["clear"])  # this workspace only: never the home level
    assert bare.exit_code == 0
    assert record.is_file()
    result = runner.invoke(cache_app, ["clear", "--all"])

    assert result.exit_code == 0
    assert not record.exists()
    assert f"removed {record}" in result.output
    assert last_good(identity="abc") == []


def test_clear_all_clears_every_workspace_and_rmdirs_empty(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app

    home = _home(monkeypatch, tmp_path)
    bare = _mk_workspace(home, "aaaaaaaa-bare", cache_age=YOUNG)
    withenv = _mk_workspace(home, "bbbbbbbb-env", cache_age=YOUNG, env=True)

    result = runner.invoke(cache_app, ["clear", "--all"])

    assert result.exit_code == 0
    assert not bare.exists()  # emptied -> rmdir'd
    assert withenv.exists()  # env/ keeps the dir
    assert not (withenv / "completion_cache.json").exists()
    # `--all` runs the full prune engine (age_blind) underneath; a removed
    # directory must be SAID, not just done — this is the exact case
    # (two dirs, one rmdir'd) fix round 1 caught with zero signal in the output.
    assert "1 dir(s) removed" in result.output
    # [Fix wave 3] withenv survived a failed rmdir (env/, not age -- `--all` is
    # age-blind) -- the why-split must say "non-empty", never "young", for it.
    assert "1 workspace(s) kept: 1 non-empty" in result.output
    assert "young" not in result.output


def test_info_home_line_annotates_from_otto_home_when_env_pins_it(tmp_path, monkeypatch):
    """[Fix wave 3] `info`'s home line must say whether $OTTO_HOME determined
    the resolved path -- pinned case. Anchored on the exact annotated line
    (not just the substring "from $OTTO_HOME" anywhere in output), so a
    mutation that prints the right words on the wrong line still fails this."""
    from otto.cli.cache import cache_app

    home = _home(monkeypatch, tmp_path)  # sets OTTO_HOME explicitly

    result = runner.invoke(cache_app, ["info"])

    assert result.exit_code == 0
    assert f"home: {home} (from $OTTO_HOME)" in result.output
    (home_line,) = [ln for ln in result.output.splitlines() if ln.startswith("home:")]
    assert "(default)" not in home_line


def test_info_home_line_annotates_default_when_env_is_unset(monkeypatch, tmp_path):
    """[Fix wave 3] Unpinned case: no $OTTO_HOME at all -- must read "default",
    never "from $OTTO_HOME".

    HOME is pinned too: the default is ``~/.otto``, and ``cache info`` walks
    every workspace in it — the developer's real one held 8,974 and took 9 s
    per call here (2026-09-11)."""
    from otto.cli.cache import cache_app

    monkeypatch.delenv("OTTO_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))

    result = runner.invoke(cache_app, ["info"])

    assert result.exit_code == 0
    (home_line,) = [ln for ln in result.output.splitlines() if ln.startswith("home:")]
    assert home_line.endswith("(default)")
    assert "(from $OTTO_HOME)" not in result.output


def test_info_home_line_treats_empty_otto_home_as_unset(monkeypatch, tmp_path):
    """`otto.home_root` treats `OTTO_HOME=""` as unset, for the origin label
    and `otto_home()` alike -- this is the nuance a naive
    "is the var present in os.environ" check would get wrong. Pinning it to
    the empty string, rather than deleting it, is what makes this test
    different from the unset case above. HOME is pinned for the same reason
    as there: an unset home resolves to the real ``~/.otto``."""
    from otto.cli.cache import cache_app

    monkeypatch.setenv("OTTO_HOME", "")
    monkeypatch.setenv("HOME", str(tmp_path))

    result = runner.invoke(cache_app, ["info"])

    assert result.exit_code == 0
    (home_line,) = [ln for ln in result.output.splitlines() if ln.startswith("home:")]
    assert home_line.endswith("(default)")
    assert "(from $OTTO_HOME)" not in result.output


@pytest.mark.parametrize("case", ["set", "empty", "unset"])
def test_the_home_origin_label_agrees_with_otto_home(monkeypatch, tmp_path, case):
    """The label and the home printed beside it come from the one reader of OTTO_HOME.

    Whatever ``otto_home()`` resolves, ``info`` prints, and it says "from
    $OTTO_HOME" exactly when ``home_from_env()`` saw a value.
    """
    from otto.cli.cache import cache_app
    from otto.home_root import home_from_env, otto_home

    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    if case == "set":
        monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    elif case == "empty":
        monkeypatch.setenv("OTTO_HOME", "")
    else:
        monkeypatch.delenv("OTTO_HOME", raising=False)

    result = runner.invoke(cache_app, ["info"])

    assert result.exit_code == 0
    origin = "from $OTTO_HOME" if home_from_env() is not None else "default"
    assert origin == ("from $OTTO_HOME" if case == "set" else "default")
    (home_line,) = [ln for ln in result.output.splitlines() if ln.startswith("home:")]
    assert home_line == f"home: {otto_home()} ({origin})"


def test_info_lists_workspaces_oldest_first(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app

    home = _home(monkeypatch, tmp_path)
    _mk_workspace(home, "11111111-young", cache_age=YOUNG)
    _mk_workspace(home, "22222222-old", cache_age=OLD, env=True)
    # [Fix round 2, controller ruling B1] A mixed-age workspace: its OLDEST
    # file (70d, older than "old"'s 61d) must sort it FIRST, even though its
    # FRESHEST file (1d, the sidecar) is the youngest of the three — proving
    # the sort key (oldest_cache_mtime) and the rendered age column are the
    # SAME number, not two fields that happen to usually agree.
    _mk_workspace(home, "33333333-mixed", cache_age=70 * 86400, sidecar=True, sidecar_age=1 * 86400)

    result = runner.invoke(cache_app, ["info"])

    assert result.exit_code == 0
    assert str(home) in result.output
    assert (
        result.output.index("33333333-mixed")
        < result.output.index("22222222-old")
        < result.output.index("11111111-young")
    )

    # The rounded table actually rendered (a real rich.table.Table with
    # box=box.ROUNDED — not just some rows of plain text): assert on a
    # box-drawing character unique to that box style, never on Table
    # internals.
    assert "╭" in result.output

    # env marker appears on the env-bearing row only — assert on the
    # rendered CELL (its own line), not just "yes" appearing anywhere in
    # the screen.
    lines = result.output.splitlines()
    mixed_line = next(line for line in lines if "33333333-mixed" in line)
    old_line = next(line for line in lines if "22222222-old" in line)
    young_line = next(line for line in lines if "11111111-young" in line)
    assert "yes" in old_line
    assert "yes" not in mixed_line
    assert "yes" not in young_line

    # The rendered age is each row's OLDEST file, and the three rows read
    # monotonically top-to-bottom (70d, 61d, 59d) — the literal "renders
    # oldest first" claim, not just a row-order claim divorced from what the
    # age column actually says.
    assert "70d" in mixed_line
    assert "61d" in old_line
    assert "59d" in young_line

    # Totals + over-threshold caption: mixed (70d) and old (61d) are past the
    # 60d default cutoff, young (59d) is not.
    assert "3 workspace(s)" in result.output
    assert "2 older than 60" in result.output

    empty = runner.invoke(cache_app, ["info"], env={"OTTO_HOME": str(tmp_path / "ghost")})
    assert empty.exit_code == 0  # empty/missing home is not an error


def test_info_mixed_age_workspace_counts_over_threshold_by_oldest_file(tmp_path, monkeypatch):
    """[Controller ruling, fix round 1] `info` must read the OLDEST cache file's
    age, not the newest — `prune` decides per file, so a workspace with a
    61-day-old primary and a 1-day-old sidecar is still something a prune
    would touch, even though its freshest file looks young."""
    from otto.cli.cache import cache_app

    home = _home(monkeypatch, tmp_path)
    _mk_workspace(home, "ffffffff-mixed", cache_age=OLD, sidecar=True, sidecar_age=1 * 86400)

    result = runner.invoke(cache_app, ["info"])

    assert result.exit_code == 0
    assert "1 older than 60" in result.output
    line = next(line for line in result.output.splitlines() if "ffffffff-mixed" in line)
    assert "61d" in line  # the OLDEST file's age — not "1d", the sidecar's


def test_prune_default_60d_and_flags(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app

    home = _home(monkeypatch, tmp_path)
    old = _mk_workspace(home, "cccccccc-old", cache_age=OLD)
    young = _mk_workspace(home, "dddddddd-young", cache_age=2 * 86400)

    result = runner.invoke(cache_app, ["prune"])
    assert result.exit_code == 0
    assert not old.exists()
    assert (young / SUBCACHES).is_dir()
    # young's cache file is well under the 60d cutoff -> retained_young ->
    # the kept count must say so, and say WHY (young, not non-empty).
    assert "1 workspace(s) kept: 1 young" in result.output

    dry = runner.invoke(cache_app, ["prune", "--age", "1", "--dry-run"])
    assert dry.exit_code == 0
    assert (young / SUBCACHES).is_dir()  # dry-run removed nothing
    assert "dddddddd-young" in dry.output  # but reported it
    assert "would remove" in dry.output  # tensed as hypothetical, not done
    # [Fix round 2] EVERY clause in the summary line must be tensed under
    # --dry-run, not just the per-file verb: young's directory would also
    # empty out (its only cache file goes), so both the bytes clause and the
    # dir clause must read as hypothetical too.
    assert "would free" in dry.output
    assert "would be removed" in dry.output

    result = runner.invoke(cache_app, ["prune", "--age", "1"])
    assert result.exit_code == 0
    assert not young.exists()
    # Real run: the same two clauses, un-tensed, and no "would" anywhere —
    # the mirror image of the dry-run assertions above.
    assert "freed" in result.output
    assert "would" not in result.output


def test_prune_kept_summary_shows_why_split_in_dry_run_and_real_mode(tmp_path, monkeypatch):
    """[Fix wave 3] The merged "N workspace(s) kept" count must split its why:
    young (age-protected) vs non-empty (env/ survived a failed rmdir).
    Covers both `--dry-run` and the real prune -- the summary line is shared
    code (`_print_prune_report`), and the split must read identically in
    both: "kept" is stative, not an action verb, so only the removal clauses
    (already covered above) tense under `--dry-run`, never this one.

    Deliberately ASYMMETRIC counts (2 young, 1 non-empty): a mutation that
    swaps the two bucket sources (`retained_young`/`retained_nonempty`) is
    invisible at 1-and-1 -- the rendered text would read the same either way
    -- so this test carries its own mutation-catching power independent of
    the other single-cause assertions in this file."""
    from otto.cli.cache import cache_app

    home = _home(monkeypatch, tmp_path)
    _mk_workspace(home, "11111111-young1", cache_age=YOUNG)
    _mk_workspace(home, "44444444-young2", cache_age=YOUNG)
    _mk_workspace(home, "22222222-envold", cache_age=OLD, env=True)
    _mk_workspace(home, "33333333-old", cache_age=OLD)

    dry = runner.invoke(cache_app, ["prune", "--dry-run"])
    assert dry.exit_code == 0
    assert "3 workspace(s) kept: 2 young, 1 non-empty" in dry.output

    result = runner.invoke(cache_app, ["prune"])
    assert result.exit_code == 0
    assert "3 workspace(s) kept: 2 young, 1 non-empty" in result.output


def _settings_text():
    from otto.config.user_settings import user_settings_path

    return user_settings_path().read_text()


def test_disable_prints_state_source_and_path(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app
    from otto.config.user_settings import user_settings_path

    _home(monkeypatch, tmp_path)
    result = runner.invoke(cache_app, ["disable"])
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0] == f"cache: off (settings.toml: {user_settings_path()})"
    assert lines[1] == str(user_settings_path())
    assert "enabled = false" in _settings_text()


def test_enable_prints_state_and_source(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app

    _home(monkeypatch, tmp_path)
    assert runner.invoke(cache_app, ["disable"]).exit_code == 0
    result = runner.invoke(cache_app, ["enable"])
    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[0].startswith("cache: on (settings.toml: ")
    assert "enabled = true" in _settings_text()


def test_enable_with_no_settings_says_default(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app

    _home(monkeypatch, tmp_path)
    result = runner.invoke(cache_app, ["enable"])
    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[0] == "cache: on (default)"


def test_disable_leaves_every_workspace_in_place(tmp_path, monkeypatch):
    """Off bypasses the cache; it deletes nothing. Old files stay until `clear` / `prune`."""
    from otto.cli.cache import cache_app
    from otto.home_root import DISABLED_SENTINEL

    home = _home(monkeypatch, tmp_path)
    one = _mk_workspace(home, "aaaaaaaa-one", cache_age=OLD, session_dirs=True)
    (one / ".completion_collect.failed").write_text("x")
    before = sorted(p.relative_to(home) for p in home.rglob("*"))
    result = runner.invoke(cache_app, ["disable"])
    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[0].startswith("cache: off (")
    switch = {"settings.toml", DISABLED_SENTINEL}  # the setting and the completion cache's sentinel
    after = sorted(p.relative_to(home) for p in home.rglob("*") if p.name not in switch)
    assert after == before
    assert (home / DISABLED_SENTINEL).exists()
    assert "removed" not in result.output


def test_disable_refuses_a_broken_file_with_exit_1(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from otto.cli.cache import cache_app
    from otto.config.user_settings import user_settings_path

    _home(monkeypatch, tmp_path)
    path = user_settings_path()
    path.write_text("[cache\n")
    result = CliRunner().invoke(cache_app, ["disable"])
    assert result.exit_code == 1
    assert "settings.toml" in result.stderr
    assert "Traceback" not in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert path.read_text() == "[cache\n"


def test_disable_reports_an_unwritable_home_cleanly(tmp_path, monkeypatch):
    import os

    import pytest

    from otto.cli.cache import cache_app
    from otto.config.user_settings import user_settings_path

    if os.geteuid() == 0:
        pytest.skip("root ignores directory modes")
    home = _home(monkeypatch, tmp_path)
    home.chmod(0o500)
    try:
        result = runner.invoke(cache_app, ["disable"])
    finally:
        home.chmod(0o700)
    assert result.exit_code == 1
    assert "Traceback" not in result.output
    # ast-grep-ignore: no-stripped-command-value -- CliRunner output, not a command's result
    assert len(result.output.strip().splitlines()) == 1
    assert str(user_settings_path()) in result.output


def test_info_first_line_reports_the_default(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app

    _home(monkeypatch, tmp_path)
    result = runner.invoke(cache_app, ["info"])
    assert result.output.splitlines()[0] == "cache: on (default)"


def test_info_first_line_reports_the_settings_file(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app
    from otto.config.user_settings import user_settings_path

    _home(monkeypatch, tmp_path)
    set_cache_enabled(False)
    result = runner.invoke(cache_app, ["info"])
    assert result.output.splitlines()[0] == f"cache: off (settings.toml: {user_settings_path()})"


def test_info_first_line_reports_an_unreadable_file(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app
    from otto.config.user_settings import user_settings_path

    _home(monkeypatch, tmp_path)
    user_settings_path().write_text("[cache\n")  # scaffold-exempt
    result = runner.invoke(cache_app, ["info"])
    first = result.output.splitlines()[0]
    assert first.startswith("cache: off (")
    assert "settings.toml" in first


def test_clear_and_prune_work_when_off(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app

    home = _home(monkeypatch, tmp_path)
    assert runner.invoke(cache_app, ["disable"]).exit_code == 0
    cleared = _mk_workspace(home, "dddddddd-off", cache_age=OLD, session_dirs=True)
    assert runner.invoke(cache_app, ["clear", "--all"]).exit_code == 0
    assert not cleared.exists()
    pruned = _mk_workspace(home, "eeeeeeee-off", cache_age=OLD, sidecar=True)
    assert runner.invoke(cache_app, ["prune", "--dry-run"]).exit_code == 0
    assert (pruned / SUBCACHES).is_dir()
    assert runner.invoke(cache_app, ["prune"]).exit_code == 0
    assert not pruned.exists()


def test_enable_on_a_coerced_string_writes_a_boolean_and_reports_on(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app
    from otto.config.user_settings import user_settings_path

    _home(monkeypatch, tmp_path)
    user_settings_path().write_text('[cache]\nenabled = "false"\n')  # scaffold-exempt
    result = runner.invoke(cache_app, ["enable"])
    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[0].startswith("cache: on (")
    assert _settings_text() == "[cache]\nenabled = true\n"


def _read_only_workspace(home):
    import os

    import pytest

    if os.geteuid() == 0:
        pytest.skip("root ignores directory modes")
    ws = _mk_workspace(home, "ffffffff-ro", cache_age=None, legacy=True)
    ws.chmod(0o500)
    return ws


def test_bare_clear_names_each_file_it_could_not_remove_and_exits_1(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app

    home = _home(monkeypatch, tmp_path)
    ws = _read_only_workspace(home)
    monkeypatch.setattr("otto.config.home.workspace_home", lambda: ws)
    try:
        result = runner.invoke(cache_app, ["clear"])
    finally:
        ws.chmod(0o700)
    assert result.exit_code == 1, result.output
    assert f"could not remove {ws / 'completion_cache.json'}" in result.stderr
    assert "nothing to remove" not in result.output


def test_both_verbs_refuse_a_settings_path_that_is_a_directory(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app
    from otto.config.user_settings import user_settings_path

    _home(monkeypatch, tmp_path)
    user_settings_path().mkdir()
    for verb in ("enable", "disable"):
        result = runner.invoke(cache_app, [verb])
        assert result.exit_code == 1, result.output
        # ast-grep-ignore: no-stripped-command-value -- CliRunner output, not a command's result
        assert result.output.strip() == f"{user_settings_path()}: not a regular file"
        assert user_settings_path().is_dir()
    info = runner.invoke(cache_app, ["info"])
    assert info.output.splitlines()[0] == f"cache: off ({user_settings_path()}: not a regular file)"


def test_enable_on_a_bare_cache_table_writes_the_key(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app
    from otto.config.user_settings import user_settings_path

    _home(monkeypatch, tmp_path)
    user_settings_path().write_text("[cache]\n")  # scaffold-exempt
    result = runner.invoke(cache_app, ["enable"])
    assert result.exit_code == 0, result.output
    assert _settings_text() == "[cache]\nenabled = true\n"


def _lab_project(tmp_path, *, lab: str):
    from otto.config.project import Project
    from tests._fixtures.project_scaffold import make_project

    project = Project(root=make_project(tmp_path / "p", name="p", extra=lab))
    project.parse_settings()
    return project


def _described(project):
    from otto.config.cache_sections import describe_lab_sources
    from otto.host.os_profile import ProfileContext

    return describe_lab_sources(project, profiles=ProfileContext.from_projects(projects=[project]))


def test_cache_info_marks_a_user_source_and_lists_its_files(tmp_path, user_file):
    from otto.home_root import otto_home
    from tests._fixtures.labdata import write_lab_json
    from tests._fixtures.user_lab import one_host_in

    path = user_file('[[lab.sources]]\nname = "site"\nbackend = "json"\npaths = ["labs"]\n')
    lab_json = write_lab_json(otto_home() / "labs" / "lab.json", one_host_in("lab1"))
    project = _lab_project(tmp_path, lab='[[lab.sources]]\nkey = "site"\n')
    assert _described(project) == [("p/site", f"user source 'site' ({path}): {lab_json}")]


def test_cache_info_rows_of_project_sources_are_unchanged(tmp_path, user_file):
    from tests._fixtures.labdata import write_lab_json
    from tests._fixtures.user_lab import one_host_in

    user_file('[[lab.sources]]\nname = "site"\nbackend = "json"\npaths = ["labs"]\n')
    lab_json = write_lab_json(tmp_path / "p" / "lab" / "lab.json", one_host_in("lab1"))
    project = _lab_project(tmp_path, lab='[[lab.sources]]\nbackend = "json"\npaths = ["lab"]\n')
    assert _described(project) == [("p/json#1", str(lab_json))]


def _declared_record(home, project):
    from otto.config.declared_cache import RecordKey, snapshot, store

    entry = project / ".otto" / "products.jsonnet"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text("[]")
    key = RecordKey(project, "products", entry, (project,), "c")
    store(key, "[]", snapshot(key), read=[entry])
    return next((home / "declared-lists").iterdir())


def test_bare_clear_removes_this_workspaces_declared_lists(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app

    home = _home(monkeypatch, tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("OTTOPATH", str(project))
    record = _declared_record(home, project)
    result = runner.invoke(cache_app, ["clear"])
    assert result.exit_code == 0, result.output
    assert f"removed {record}" in result.output
    assert "nothing to remove" not in result.output
    assert not record.exists()


def test_bare_clear_leaves_another_projects_declared_list(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app

    home = _home(monkeypatch, tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setenv("OTTOPATH", str(project))
    record = _declared_record(home, other)
    result = runner.invoke(cache_app, ["clear"])
    assert result.exit_code == 0, result.output
    assert "nothing to remove" in result.output
    assert record.is_file()


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory modes")
def test_bare_clear_exits_1_naming_a_declared_list_it_could_not_remove(tmp_path, monkeypatch):
    from otto.cli.cache import cache_app

    home = _home(monkeypatch, tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("OTTOPATH", str(project))
    record = _declared_record(home, project)
    record.parent.chmod(0o500)
    try:
        result = runner.invoke(cache_app, ["clear"])
    finally:
        record.parent.chmod(0o700)
    assert result.exit_code == 1, result.output
    assert f"could not remove {record}" in result.stderr
    assert "nothing to remove" not in result.output


# ── the switch: one global sentinel the TAB reads ──────────────────────────────


def _with_records(home, name):
    """A workspace *name* under *home* holding this schema's ``builtin`` record."""
    from otto.home_root import schema_dir
    from tests._fixtures.subcache_records import write_fake_record

    ws = home / name
    now = __import__("time").time()
    write_fake_record(schema_dir(str(ws)), "builtin", {"tree": {}}, built_at=now, checked_at=now)
    return ws


def test_disable_writes_one_global_sentinel_and_no_workspace_is_read_after_it(
    tmp_path, monkeypatch
):
    from otto import subcache
    from otto.cli.cache import cache_app
    from otto.home_root import DISABLED_SENTINEL, record_path, schema_dir

    home = _home(monkeypatch, tmp_path)
    workspaces = [_with_records(home, "aaaaaaaa-one"), _with_records(home, "bbbbbbbb-two")]
    environ = {"OTTO_HOME": str(home)}
    assert all(subcache.open_view(str(ws), environ, 0.0) is not None for ws in workspaces)

    assert runner.invoke(cache_app, ["disable"]).exit_code == 0

    assert [p.name for p in home.iterdir() if p.is_file()].count(DISABLED_SENTINEL) == 1
    assert not any((ws / DISABLED_SENTINEL).exists() for ws in workspaces)
    opened: list[str] = []
    monkeypatch.setattr(subcache, "NamesView", lambda directory, _now: opened.append(directory))
    for ws in workspaces:
        assert subcache.open_view(str(ws), environ, 0.0) is None
        assert Path(record_path(schema_dir(str(ws)), "builtin")).is_file(), "records stay"
    assert opened == []


def test_enable_removes_the_sentinel(tmp_path, monkeypatch):
    from otto import subcache
    from otto.cli.cache import cache_app
    from otto.home_root import DISABLED_SENTINEL, cache_disabled

    home = _home(monkeypatch, tmp_path)
    ws = _with_records(home, "aaaaaaaa-one")
    assert runner.invoke(cache_app, ["disable"]).exit_code == 0
    assert (home / DISABLED_SENTINEL).exists()

    assert runner.invoke(cache_app, ["enable"]).exit_code == 0

    assert not (home / DISABLED_SENTINEL).exists()
    assert cache_disabled(str(home)) is False  # one stat: on, not "unknown"
    assert subcache.open_view(str(ws), {"OTTO_HOME": str(home)}, 0.0) is not None


def test_a_hand_edited_disable_is_seen_by_the_next_refresher(tmp_path, monkeypatch):
    """No `otto cache disable` ran: the refresher resolves the setting, writes the sentinel
    and builds nothing; the records stay, unread by the next TAB."""
    from otto import subcache
    from otto import subcache_refresh as sr
    from otto.config import refresher
    from otto.config.home import workspace_home
    from otto.home_root import DISABLED_SENTINEL

    home = _home(monkeypatch, tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("OTTOPATH", str(project))
    ws = workspace_home()
    _with_records(ws.parent, ws.name)
    set_cache_enabled(False)  # by hand: the file alone, no sentinel
    assert not (home / DISABLED_SENTINEL).exists()
    lock = sr.workspace_lock(str(ws))
    generation = lock.claim(os.getpid())
    assert generation is not None
    monkeypatch.setenv(sr.GENERATION_ENV_VAR, generation)
    monkeypatch.setenv(sr.REFRESH_IDS_ENV_VAR, "builtin")
    monkeypatch.setattr(os, "nice", lambda _increment: 0)

    def no_bootstrap():
        raise AssertionError("the cache is off: nothing is built")

    assert refresher.refresher_main(no_bootstrap, lambda _projects: None) == 0

    assert (home / DISABLED_SENTINEL).exists()
    assert lock.owner() is None, "the claim it was handed is freed"
    assert (ws / SUBCACHES / "builtin.json").is_file()
    assert subcache.open_view(str(ws), {"OTTO_HOME": str(home)}, 0.0) is None
