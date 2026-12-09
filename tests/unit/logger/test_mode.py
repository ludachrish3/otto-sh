from otto.logger.mode import LogMode, effective_mode, resolve_mode


def test_logmode_values():
    assert LogMode.NORMAL.value == "normal"
    assert LogMode.QUIET.value == "quiet"
    assert LogMode.NEVER.value == "never"


def test_logmode_rank_orders_normal_quiet_never():
    assert LogMode.NORMAL.rank < LogMode.QUIET.rank < LogMode.NEVER.rank


def test_effective_mode_is_most_restrictive():
    assert effective_mode(LogMode.NORMAL, LogMode.QUIET) is LogMode.QUIET
    assert effective_mode(LogMode.QUIET, LogMode.NEVER) is LogMode.NEVER
    assert effective_mode(LogMode.NORMAL, LogMode.NORMAL) is LogMode.NORMAL


def test_effective_mode_no_args_is_normal():
    assert effective_mode() is LogMode.NORMAL


# ---------------------------------------------------------------------------
# resolve_mode: an unset layer inherits, the nearest set layer decides, NEVER holds
# ---------------------------------------------------------------------------


def test_resolve_mode_with_every_layer_unset_is_the_default():
    assert resolve_mode(None, None, default=LogMode.QUIET) is LogMode.QUIET
    assert resolve_mode(default=LogMode.NORMAL) is LogMode.NORMAL


def test_resolve_mode_an_explicit_normal_opts_back_in_over_a_quiet_default():
    assert resolve_mode(None, LogMode.NORMAL, default=LogMode.QUIET) is LogMode.NORMAL


def test_resolve_mode_the_innermost_set_layer_decides():
    # layers run outermost first: host, then call
    assert resolve_mode(LogMode.QUIET, LogMode.NORMAL, default=LogMode.QUIET) is LogMode.NORMAL
    assert resolve_mode(LogMode.NORMAL, LogMode.QUIET, default=LogMode.NORMAL) is LogMode.QUIET
    assert resolve_mode(LogMode.NORMAL, None, default=LogMode.QUIET) is LogMode.NORMAL


def test_resolve_mode_never_is_never_loosened_from_any_layer():
    assert resolve_mode(LogMode.NEVER, LogMode.NORMAL, default=LogMode.NORMAL) is LogMode.NEVER
    assert resolve_mode(LogMode.NORMAL, LogMode.NEVER, default=LogMode.NORMAL) is LogMode.NEVER
    assert resolve_mode(LogMode.NEVER, None, LogMode.QUIET, default=LogMode.NORMAL) is LogMode.NEVER
