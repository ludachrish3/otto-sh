import pytest

from otto.logger.mode import LogMode, effective_mode, nearest_mode, resolve_mode

D = LogMode.DEFAULT


def test_logmode_values():
    assert LogMode.NORMAL.value == "normal"
    assert LogMode.QUIET.value == "quiet"
    assert LogMode.NEVER.value == "never"
    assert LogMode.DEFAULT.value == "default"


def test_default_is_parsed_from_its_name_like_the_other_modes():
    assert LogMode("default") is LogMode.DEFAULT


def test_default_has_no_rank_until_it_is_resolved():
    with pytest.raises(ValueError, match="resolve it first"):
        _ = LogMode.DEFAULT.rank


def test_nearest_mode_is_default_when_no_layer_sets_one():
    assert nearest_mode(D, D, D) is LogMode.DEFAULT
    assert nearest_mode() is LogMode.DEFAULT
    assert nearest_mode(LogMode.QUIET, D) is LogMode.QUIET


def test_resolve_mode_refuses_default_as_its_default():
    with pytest.raises(ValueError, match="concrete default"):
        resolve_mode(LogMode.NORMAL, default=LogMode.DEFAULT)


def test_logmode_rank_orders_normal_quiet_never():
    assert LogMode.NORMAL.rank < LogMode.QUIET.rank < LogMode.NEVER.rank


def test_effective_mode_is_most_restrictive():
    assert effective_mode(LogMode.NORMAL, LogMode.QUIET) is LogMode.QUIET
    assert effective_mode(LogMode.QUIET, LogMode.NEVER) is LogMode.NEVER
    assert effective_mode(LogMode.NORMAL, LogMode.NORMAL) is LogMode.NORMAL


def test_effective_mode_no_args_is_normal():
    assert effective_mode() is LogMode.NORMAL


# ---------------------------------------------------------------------------
# resolve_mode: a DEFAULT layer inherits, the nearest set layer decides, NEVER holds
# ---------------------------------------------------------------------------


def test_resolve_mode_with_every_layer_unset_is_the_default():
    assert resolve_mode(D, D, default=LogMode.QUIET) is LogMode.QUIET
    assert resolve_mode(default=LogMode.NORMAL) is LogMode.NORMAL


def test_resolve_mode_an_explicit_normal_opts_back_in_over_a_quiet_default():
    assert resolve_mode(D, LogMode.NORMAL, default=LogMode.QUIET) is LogMode.NORMAL


def test_resolve_mode_the_innermost_set_layer_decides():
    # layers run outermost first: host, then call
    assert resolve_mode(LogMode.QUIET, LogMode.NORMAL, default=LogMode.QUIET) is LogMode.NORMAL
    assert resolve_mode(LogMode.NORMAL, LogMode.QUIET, default=LogMode.NORMAL) is LogMode.QUIET
    assert resolve_mode(LogMode.NORMAL, D, default=LogMode.QUIET) is LogMode.NORMAL


def test_resolve_mode_never_is_never_loosened_from_any_layer():
    assert resolve_mode(LogMode.NEVER, LogMode.NORMAL, default=LogMode.NORMAL) is LogMode.NEVER
    assert resolve_mode(LogMode.NORMAL, LogMode.NEVER, default=LogMode.NORMAL) is LogMode.NEVER
    assert resolve_mode(LogMode.NEVER, D, LogMode.QUIET, default=LogMode.NORMAL) is LogMode.NEVER
