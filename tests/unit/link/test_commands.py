"""The one ordered builder of the tc commands that change an interface."""

import pytest

from otto.link.commands import (
    selector_clear_script,
    site_commands,
    timer_argv,
    whole_clear_script,
)
from otto.link.netem import NetEmImpairer
from otto.link.params import ImpairmentParams, LinkImpairer, ScopedState, Selector

DEV = "eth1.100"
imp = NetEmImpairer()
S, U = Selector(port=5201, proto="tcp"), Selector(port=53, proto="udp")
D200, L5 = ImpairmentParams(delay_ms=200.0), ImpairmentParams(loss_pct=5.0)
ROOT, CLEAR = imp.scoped_root_command(netdev=DEV), imp.clear_command(DEV)


def band(b, p):
    return imp.scoped_band_command(netdev=DEV, band=b, params=p)


def filt(b, s):
    return imp.scoped_filter_commands(netdev=DEV, band=b, selector=s)


def gone(b, s):
    return imp.scoped_clear_selector_commands(netdev=DEV, band=b, selector=s)


def cmds(current, target):
    return list(site_commands(imp, DEV, current=current, target=target))


one = ScopedState.from_selectors(selectors={S: (4, D200)})
two = ScopedState.from_selectors(selectors={S: (4, D200), U: (5, L5)})


def test_whole_is_one_replace_whatever_is_there():
    target = ScopedState.whole_link(params=D200)
    for current in (None, ScopedState.clean(), target, one):
        assert cmds(current, target) == [imp.apply_command(DEV, params=D200)]


def test_clean_is_one_delete_whatever_is_there():
    for current in (None, ScopedState.clean(), one, ScopedState.whole_link(params=D200)):
        assert cmds(current, ScopedState.clean()) == [CLEAR]


def test_first_selector_on_a_clean_netdev():
    assert cmds(ScopedState.clean(), one) == [ROOT, band(4, D200), *filt(4, S)]


def test_unknown_current_clears_before_rebuilding():
    assert cmds(None, two) == [CLEAR, ROOT, band(4, D200), *filt(4, S), band(5, L5), *filt(5, U)]


def test_a_second_selector_adds_only_its_band_and_filters():
    assert cmds(one, two) == [band(5, L5), *filt(5, U)]


def test_changed_params_replace_only_that_band():
    assert cmds(two, ScopedState.from_selectors(selectors={S: (4, L5), U: (5, L5)})) == [
        band(4, L5)
    ]


def test_an_identical_tree_sends_nothing():
    assert cmds(two, two) == []


def test_the_selector_being_written_is_always_re_sent():
    assert list(site_commands(imp, DEV, current=two, target=two, refresh=S)) == [band(4, D200)]


def test_removing_one_of_two_selectors_keeps_the_root():
    assert cmds(two, one) == gone(5, U)


def test_an_empty_scoped_tree_is_rebuilt_as_a_bare_root():
    empty = ScopedState.from_selectors(selectors={})
    assert cmds(None, empty) == [CLEAR, ROOT]
    assert cmds(ScopedState.clean(), empty) == [ROOT]


def test_a_foreign_target_is_refused():
    with pytest.raises(ValueError, match="foreign"):
        cmds(None, ScopedState.foreign())


def test_a_selector_never_changes_band():
    with pytest.raises(ValueError, match="band"):
        cmds(one, ScopedState.from_selectors(selectors={S: (6, D200)}))


def test_the_scripts_are_todays_bytes():
    assert timer_argv("X", 30) == ["bash", "-c", "sleep 30 && X"]
    assert whole_clear_script(imp, DEV) == "tc qdisc del dev eth1.100 root"
    assert selector_clear_script(imp, DEV, band=4, selector=S) == (
        " && ".join(gone(4, S))
        + ' && if [ -z "$('
        + imp.scoped_read_commands(netdev=DEV)[1]
        + ')" ]; then '
        + CLEAR
        + "; fi"
    )


class _NoSelectors(LinkImpairer):
    def apply_command(self, netdev, *, params):
        return f"apply {netdev} {params.describe()}"

    def read_command(self, netdev):
        return f"read {netdev}"

    def clear_command(self, netdev):
        return f"clear {netdev}"

    def parse_read(self, output):
        return None


def test_an_impairer_without_selectors_refuses_a_scoped_target():
    plain = _NoSelectors()
    with pytest.raises(ValueError, match="_NoSelectors"):
        list(site_commands(plain, DEV, current=None, target=one))
    whole = ScopedState.whole_link(params=D200)
    assert list(site_commands(plain, DEV, current=None, target=whole)) == [
        plain.apply_command(DEV, params=D200)
    ]
    assert list(site_commands(plain, DEV, current=None, target=ScopedState.clean())) == [
        plain.clear_command(DEV)
    ]


def test_several_filter_commands_keep_their_order_after_their_band():
    class Many(NetEmImpairer):
        def scoped_filter_commands(self, *, netdev, band, selector):
            return ["f1", "f2", "f3"]

    got = list(site_commands(Many(), DEV, current=ScopedState.clean(), target=one))
    assert got == [ROOT, band(4, D200), "f1", "f2", "f3"]


def test_a_builder_that_raises_has_already_yielded_what_precedes_it():
    class Boom(NetEmImpairer):
        def scoped_filter_commands(self, *, netdev, band, selector):
            raise RuntimeError("boom")

    stream = site_commands(Boom(), DEV, current=ScopedState.clean(), target=one)
    assert next(stream) == ROOT
    assert next(stream) == band(4, D200)
    with pytest.raises(RuntimeError, match="boom"):
        next(stream)


@pytest.mark.parametrize(
    "current",
    [ScopedState.whole_link(params=D200), ScopedState.foreign()],
    ids=["whole", "foreign"],
)
def test_a_whole_or_foreign_tree_is_cleared_before_the_scoped_root(current):
    assert cmds(current, one) == [CLEAR, ROOT, band(4, D200), *filt(4, S)]


def test_removals_come_first_then_the_new_selector():
    v = Selector(port=8080, proto="tcp")
    t = Selector(port=443, proto="tcp")
    current = ScopedState.from_selectors(selectors={S: (4, D200), t: (5, L5)})
    target = ScopedState.from_selectors(selectors={S: (4, D200), v: (6, L5)})
    assert cmds(current, target) == [*gone(5, t), band(6, L5), *filt(6, v)]


def test_a_whole_target_without_parameters_is_refused():
    with pytest.raises(ValueError, match="needs its parameters"):
        cmds(None, ScopedState("whole"))
