"""Pattern classification and anchor-safe expansion of unit build-dir entries (#1755)."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

from otto.config.coverage_settings import CoverageConfigError
from otto.coverage.unit_dirs import expand_entry, expand_tier, is_dir_pattern


def mk(root: Path, *dirs: str, files: tuple[str, ...] = ()) -> None:
    for d in dirs:
        (root / d).mkdir(parents=True, exist_ok=True)
    for f in files:
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        (root / f).write_text("x")


def found(entry: str, root: Path) -> list[str]:
    result = expand_entry("app", Path(entry), root)
    return [str(m.path.relative_to(root)) for m in result.matches]


def test_pattern_characters() -> None:
    for p in ("build/test_*", "build/t?", "build/[ab]", "build/a["):
        assert is_dir_pattern(p)
    assert not is_dir_pattern("build/app")


def test_star_stays_in_one_segment(tmp_path: Path) -> None:
    mk(tmp_path, "build/a/x", "build/b")
    assert found("build/*", tmp_path) == ["build/a", "build/b"]


def test_question_and_classes(tmp_path: Path) -> None:
    mk(tmp_path, "build/t1", "build/t10", "build/t2", "build/t3", "build/*")
    assert found("build/t?", tmp_path) == ["build/t1", "build/t2", "build/t3"]
    assert found("build/t[!1]", tmp_path) == ["build/t2", "build/t3"]
    assert found("build/t[1-2]", tmp_path) == ["build/t1", "build/t2"]
    assert found("build/[*]", tmp_path) == ["build/*"]


def test_double_star_any_depth(tmp_path: Path) -> None:
    mk(tmp_path, "build/tests", "build/a/tests", "build/a/b/tests")
    assert found("build/**/tests", tmp_path) == [
        "build/a/b/tests",
        "build/a/tests",
        "build/tests",
    ]


def test_double_star_follows_acyclic_dir_symlinks(tmp_path: Path) -> None:
    mk(tmp_path, "elsewhere/tests", "build")
    (tmp_path / "build/linked").symlink_to("../elsewhere")
    assert "build/linked/tests" in found("build/**/tests", tmp_path)


def test_double_star_stops_on_a_symlink_cycle(tmp_path: Path) -> None:
    mk(tmp_path, "build/tests")
    (tmp_path / "build/loop").symlink_to(".")
    got = found("build/**/tests", tmp_path)
    assert "build/tests" in got
    assert all(g.count("loop") <= 1 for g in got)


def test_hidden_dirs_need_a_literal_dot(tmp_path: Path) -> None:
    mk(tmp_path, "build/.cache", "build/a")
    assert found("build/*", tmp_path) == ["build/a"]
    assert found("build/.*", tmp_path) == ["build/.cache"]


def test_files_are_not_matches(tmp_path: Path) -> None:
    mk(tmp_path, "build/a", files=("build/README",))
    assert found("build/*", tmp_path) == ["build/a"]


def test_missing_or_file_prefix_matches_nothing(tmp_path: Path) -> None:
    mk(tmp_path, "build", files=("build/README",))
    assert found("missing/*", tmp_path) == []
    assert found("build/README/*", tmp_path) == []


def test_dotdot_segments_are_kept_as_walked(tmp_path: Path) -> None:
    mk(tmp_path, "build/a", "build/tests")
    assert found("build/*/../tests", tmp_path) == ["build/a/../tests", "build/tests/../tests"]
    (view,) = tier(tmp_path, app=["build/*/../tests"])
    assert [str(c.path) for c in view.roots] == rel(tmp_path, "build/a/../tests")


def test_literal_capture_path_is_as_written(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    mk(tmp_path, "external/subdir", "external/tests", "proj/build/tests")
    (project / "build/link").symlink_to(tmp_path / "external/subdir")
    (view,) = tier(project, app=["build/link/../tests"])
    (root,) = view.roots
    assert root.path == project / "build/link/../tests"
    assert root.key == tmp_path / "external/tests"


def test_glob_capture_path_is_as_walked(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    mk(tmp_path, "external/subdir", "external/tests", "proj/build/tests")
    (project / "build/link").symlink_to(tmp_path / "external/subdir")
    (view,) = tier(project, app=["build/l*/../tests"])
    (root,) = view.roots
    assert root.path == project / "build/link/../tests"
    assert root.key == tmp_path / "external/tests"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 dir")
def test_unsearchable_dir_under_a_pattern_matches_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    mk(tmp_path, "build/locked/tests", "build/open/tests")
    locked = tmp_path / "build/locked"
    locked.chmod(0o000)
    try:
        with caplog.at_level(logging.DEBUG, logger="otto.coverage.unit_dirs"):
            assert found("build/*/tests", tmp_path) == ["build/open/tests"]
    finally:
        locked.chmod(0o755)
    assert any(
        r.levelno == logging.DEBUG and str(locked / "tests") in r.getMessage()
        for r in caplog.records
    )


def test_unreadable_dir_matches_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    mk(tmp_path, "build/a")

    def deny(path: object) -> None:
        raise PermissionError(13, "denied", str(path))

    monkeypatch.setattr(os, "scandir", deny)
    with caplog.at_level(logging.DEBUG, logger="otto.coverage.unit_dirs"):
        assert found("build/*", tmp_path) == []
    assert len([r for r in caplog.records if r.levelno == logging.DEBUG]) == 1


def test_literal_entry_is_kept_even_when_missing(tmp_path: Path) -> None:
    result = expand_entry("app", Path("build/none"), tmp_path)
    assert [m.path for m in result.matches] == [tmp_path / "build/none"]
    assert result.matches[0].problem == "does not exist"
    assert not result.from_pattern


def test_matches_sort_as_strings(tmp_path: Path) -> None:
    mk(tmp_path, "build/t2", "build/t10", "build/t1")
    assert found("build/t*", tmp_path) == ["build/t1", "build/t10", "build/t2"]


def test_root_with_glob_characters_is_literal(tmp_path: Path) -> None:
    root = tmp_path / "w[x]"
    mk(root, "build/t1")
    assert found("build/t*", root) == ["build/t1"]
    literal = expand_entry("app", Path("build/t1"), root)
    assert literal.matches[0].path == root / "build/t1"


def test_tilde_home_with_glob_characters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "h[1]"
    mk(home, "b/x", "b/y")
    monkeypatch.setenv("HOME", str(home))
    result = expand_entry("app", Path("~/b/*"), tmp_path)
    assert [m.path for m in result.matches] == [home / "b/x", home / "b/y"]


def test_absolute_pattern(tmp_path: Path) -> None:
    mk(tmp_path, "abs/a", "abs/b")
    result = expand_entry("app", Path(str(tmp_path / "abs") + "/*"), Path("/nowhere"))
    assert [m.path for m in result.matches] == [tmp_path / "abs/a", tmp_path / "abs/b"]


def test_spaces_and_dash(tmp_path: Path) -> None:
    mk(tmp_path, "build/my tests", "build/-x")
    assert found("build/*", tmp_path) == ["build/-x", "build/my tests"]


def test_unknown_user_tilde_raises_value_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="cannot expand"):
        expand_entry("app", Path("~nosuchuser_otto/x*"), tmp_path)


def tier(root: Path, **products: list[str]):
    return expand_tier("unit", {k: [Path(e) for e in v] for k, v in products.items()}, root)


def roots(views, product: str = "app") -> list[str]:
    (view,) = [v for v in views if v.product == product]
    return [str(c.path) for c in view.roots]


def rel(root: Path, *names: str) -> list[str]:
    return [str(root / n) for n in names]


def infos(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]


def test_glob_reaching_another_products_dir_is_refused(tmp_path: Path) -> None:
    mk(tmp_path, "build/tool", "build/other")
    with pytest.raises(CoverageConfigError) as exc:
        tier(tmp_path, app=["build/*"], tool=["build/tool"])
    msg = str(exc.value)
    assert msg.startswith("[coverage.tiers.unit] ")
    for needle in ("'app'", "'tool'", "build/*", "build/tool"):
        assert needle in msg
    assert "declare each unit build directory under one product" in msg


def test_matched_outer_collides_with_missing_literal_descendant(tmp_path: Path) -> None:
    mk(tmp_path, "build/x")
    with pytest.raises(CoverageConfigError):
        tier(tmp_path, app=["build/*"], tool=["build/x/y"])


def test_unmatched_glob_collides_with_nothing(tmp_path: Path) -> None:
    mk(tmp_path, "build")
    views = tier(tmp_path, app=["build/*"], tool=["build/tool"])
    assert roots(views, "app") == []
    assert roots(views, "tool") == rel(tmp_path, "build/tool")


def test_literal_overlap_without_disk_is_refused(tmp_path: Path) -> None:
    with pytest.raises(CoverageConfigError):
        tier(tmp_path, app=["build"], tool=["build/tool"])


def test_equal_dirs_across_products_are_refused(tmp_path: Path) -> None:
    with pytest.raises(CoverageConfigError):
        tier(tmp_path, app=["build"], tool=["build"])


def test_absolute_and_relative_overlap(tmp_path: Path) -> None:
    with pytest.raises(CoverageConfigError):
        tier(tmp_path, app=[str(tmp_path / "build")], tool=["build/tool"])


def test_tilde_overlap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    with pytest.raises(CoverageConfigError):
        tier(tmp_path, app=["~/b"], tool=["~/b/t"])


def test_dotdot_is_folded(tmp_path: Path) -> None:
    with pytest.raises(CoverageConfigError):
        tier(tmp_path, app=["build/a/../b"], tool=["build/b/t"])


def test_string_prefix_siblings_are_disjoint(tmp_path: Path) -> None:
    views = tier(tmp_path, app=["build/app"], tool=["build/app-tests"])
    assert roots(views, "app") == rel(tmp_path, "build/app")
    assert roots(views, "tool") == rel(tmp_path, "build/app-tests")


def test_within_product_nested_collapses_to_outer(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    mk(tmp_path, "build/app/test_a")
    caplog.set_level(logging.INFO)
    (view,) = tier(tmp_path, app=["build/*", "build/app/test_*"])
    assert [str(c.path) for c in view.roots] == rel(tmp_path, "build/app")
    assert [str(c.path) for c in view.folded] == rel(tmp_path, "build/app/test_a")
    lines = infos(caplog)
    assert len(lines) == 1
    assert "build/app" in lines[0]
    assert "build/app/test_a" in lines[0]
    assert "unit unit/app" in lines[0]


def test_outer_written_after_child_still_wins(tmp_path: Path) -> None:
    (view,) = tier(tmp_path, app=["build/a/tests", "build/a"])
    assert [str(c.path) for c in view.roots] == rel(tmp_path, "build/a")
    assert [str(c.path) for c in view.folded] == rel(tmp_path, "build/a/tests")


def test_roots_keep_first_appearance_order(tmp_path: Path) -> None:
    views = tier(tmp_path, app=["build/deep/tests", "other"])
    assert roots(views) == rel(tmp_path, "build/deep/tests", "other")


@pytest.mark.parametrize(
    "entries",
    [["build/t1", "build/t*"], ["build/t1", "build/t1"], ["build/t*", "build/t?"]],
)
def test_equal_entries_fold_with_info(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, entries: list[str]
) -> None:
    mk(tmp_path, "build/t1")
    caplog.set_level(logging.INFO)
    (view,) = tier(tmp_path, app=entries)
    assert [str(c.path) for c in view.roots] == rel(tmp_path, "build/t1")
    assert view.roots[0].literal is any("*" not in e and "?" not in e for e in entries)
    assert len(infos(caplog)) == 1


@pytest.mark.parametrize("entries", [["build/t1", "build/t*"], ["build/t*", "build/t1"]])
def test_literal_origin_wins_in_either_order(tmp_path: Path, entries: list[str]) -> None:
    mk(tmp_path, "build/t1")
    (view,) = tier(tmp_path, app=entries)
    assert view.roots[0].literal is True


def test_double_star_nested_matches_collapse(tmp_path: Path) -> None:
    mk(tmp_path, "build/tests/x/tests")
    (view,) = tier(tmp_path, app=["build/**/tests"])
    assert [str(c.path) for c in view.roots] == rel(tmp_path, "build/tests")
    assert [str(c.path) for c in view.folded] == rel(tmp_path, "build/tests/x/tests")


def test_debug_lines_list_every_match(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    mk(tmp_path, "build/a", "build/b")
    caplog.set_level(logging.DEBUG)
    tier(tmp_path, app=["build/*", "nothing/*"])
    text = [r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG]
    assert any("build/* matched 2 directories" in t for t in text)
    assert any(t.endswith("build/a") for t in text)
    assert any(t.endswith("build/b") for t in text)
    assert any("nothing/* matched 0 directories" in t for t in text)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_double_star_through_a_symlink_alias_counts_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    mk(tmp_path, "build/real/tests")
    (tmp_path / "build/link").symlink_to("real")
    caplog.set_level(logging.INFO)
    (view,) = tier(tmp_path, app=["build/**/tests"])
    assert [str(c.path) for c in view.roots] == rel(tmp_path, "build/link/tests")
    assert view.folded == ()
    (line,) = infos(caplog)
    assert line == (
        f"unit unit/app: {tmp_path / 'build/real/tests'} (build/**/tests) is the same "
        f"directory as {tmp_path / 'build/link/tests'}; counted once"
    )


def test_two_literals_naming_one_dir_through_a_symlink_count_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    mk(tmp_path, "build/real")
    (tmp_path / "build/link").symlink_to("real")
    caplog.set_level(logging.INFO)
    (view,) = tier(tmp_path, app=["build/real", "build/link"])
    assert [str(c.path) for c in view.roots] == rel(tmp_path, "build/real")
    assert view.folded == ()
    assert len(infos(caplog)) == 1


def test_physically_inside_folds_to_the_outer_written_later(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    mk(tmp_path, "build/real/tests")
    (tmp_path / "alias").symlink_to("build/real/tests")
    caplog.set_level(logging.INFO)
    (view,) = tier(tmp_path, app=["alias", "build/real"])
    assert [str(c.path) for c in view.roots] == rel(tmp_path, "build/real")
    assert [str(c.path) for c in view.folded] == rel(tmp_path, "alias")
    (line,) = infos(caplog)
    assert (
        line
        == f"unit unit/app: {tmp_path / 'alias'} is inside {tmp_path / 'build/real'}; counted once"
    )


def test_missing_dirs_are_compared_by_path_only(tmp_path: Path) -> None:
    (view,) = tier(tmp_path, app=["build/a", "build/b", "build/a/x/../t"])
    assert [str(c.path) for c in view.roots] == rel(tmp_path, "build/a", "build/b")
    assert [str(c.path) for c in view.folded] == rel(tmp_path, "build/a/x/../t")


def test_external_link_under_double_star_is_its_own_root(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    mk(tmp_path, "elsewhere/tests", "proj/build")
    (project / "build/link").symlink_to(tmp_path / "elsewhere")
    (view,) = tier(project, app=["build/**"])
    assert [str(c.path) for c in view.roots] == rel(project, "build", "build/link")
    assert [str(c.path) for c in view.folded] == rel(project, "build/link/tests")


def test_internal_link_under_double_star_folds(tmp_path: Path) -> None:
    mk(tmp_path, "build/real/tests")
    (tmp_path / "build/link").symlink_to("real")
    (view,) = tier(tmp_path, app=["build/**"])
    assert [str(c.path) for c in view.roots] == rel(tmp_path, "build")


def test_cross_product_symlink_alias_is_not_refused(tmp_path: Path) -> None:
    mk(tmp_path, "build/real")
    (tmp_path / "build/link").symlink_to("real")
    views = tier(tmp_path, app=["build/real"], tool=["build/link"])
    assert roots(views, "app") == rel(tmp_path, "build/real")
    assert roots(views, "tool") == rel(tmp_path, "build/link")


def test_double_star_skips_hidden_dirs(tmp_path: Path) -> None:
    mk(tmp_path, "build/.cache/tests", "build/a/tests")
    assert found("build/**/tests", tmp_path) == ["build/a/tests"]


def test_trailing_double_star_matches_its_base(tmp_path: Path) -> None:
    mk(tmp_path, "build/a/b")
    assert found("build/**", tmp_path) == ["build", "build/a", "build/a/b"]


def test_pattern_in_tilde_segment_is_relative(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    mk(tmp_path, "~user/x", "home/x")
    assert found("~us*/x", tmp_path) == ["~user/x"]


def test_fold_line_names_the_retained_cover(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    mk(tmp_path, "build/tests")
    caplog.set_level(logging.INFO)
    entries = ["build/missing/../tests", "build/tests", "build/tests/missing_child"]
    (view,) = tier(tmp_path, app=entries)
    assert [str(c.path) for c in view.roots] == rel(tmp_path, "build/tests")
    child = [line for line in infos(caplog) if "missing_child" in line]
    assert child == [
        (
            f"unit unit/app: {tmp_path / 'build/tests/missing_child'} is inside "
            f"{tmp_path / 'build/tests'}; counted once"
        )
    ]


def test_many_matched_dirs_expand_near_linearly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2000 matched dirs over two products: both halves look each path up once, no pairs.

    The cross-product check makes one ancestor lookup per match and the fold
    one per candidate (2n + 1 of each), and the fold's pairwise test runs only
    on what a lookup returned. A return to comparing every pair, in either
    half, skips the lookups or multiplies the comparisons, and fails here.
    """
    from otto.coverage import unit_dirs

    n = 1000
    mk(tmp_path, *(f"a/d{i:04}" for i in range(n)), *(f"b/d{i:04}" for i in range(n)))
    lookups = 0
    comparisons = 0
    real_lookup, real_is_under = unit_dirs._at_or_above, unit_dirs.is_under

    def counting_lookup(index, path):
        nonlocal lookups
        lookups += 1
        return real_lookup(index, path)

    def counting_is_under(path, base):
        nonlocal comparisons
        comparisons += 1
        return real_is_under(path, base)

    monkeypatch.setattr(unit_dirs, "_at_or_above", counting_lookup)
    monkeypatch.setattr(unit_dirs, "is_under", counting_is_under)
    views = tier(tmp_path, app=["a", "a/*"], tool=["b/*"])
    assert roots(views, "app") == rel(tmp_path, "a")
    assert len(roots(views, "tool")) == n
    assert lookups == 2 * (2 * n + 1)
    assert comparisons <= 2 * (2 * n + 1)
