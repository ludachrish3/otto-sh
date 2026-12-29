"""The one ordered builder of the tc commands that change an interface."""

import dataclasses

import pytest

from otto.link.commands import (
    earlier_selector_clear_script,
    earlier_whole_clear_script,
    single_command,
    site_commands,
    site_plan,
    timer_argv,
)
from otto.link.netem import NetEmImpairer
from otto.link.params import Guard, ImpairmentParams, LinkImpairer, ScopedState, Selector

from ._tc_render import apply_tc, filter_show_text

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


def test_the_scripts_of_an_earlier_otto_keep_their_bytes():
    # A timer that otto 0.23 started can be asleep across the upgrade, and an
    # impairer that cannot tell its roots still gets these. One that does not
    # name an empty-tree test has the plain one, for any filter on the root.
    class Registered(NetEmImpairer):
        def scoped_empty_condition(self, *, netdev):
            return LinkImpairer.scoped_empty_condition(self, netdev=netdev)

    assert timer_argv("X", 30) == ["bash", "-c", "sleep 30 && X"]
    assert earlier_whole_clear_script(imp, DEV) == "tc qdisc del dev eth1.100 root"
    assert earlier_selector_clear_script(Registered(), DEV, band=4, selector=S) == (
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


# Guarded trees: the guard goes in before any impairment, and stays while it changes.

GUARD = Guard(source_ports=frozenset({22}))
WIDER = Guard(source_ports=frozenset({22}), destination_ports=frozenset({2222}))
GROOT_WHOLE = imp.guarded_root_command(netdev=DEV, shape="whole")
GUARDS = imp.guard_filter_commands(netdev=DEV, guard=GUARD)


def leaf(p):
    return imp.guarded_leaf_command(netdev=DEV, params=p)


gwhole = ScopedState.whole_link(params=D200, guard=GUARD)
gone_sel = ScopedState.from_selectors(selectors={S: (4, D200)}, guard=GUARD)


class TestGuardedInstall:
    def test_order_root_guards_leaf(self):
        plan = site_plan(imp, DEV, current=ScopedState.clean(), target=gwhole)
        assert plan.guard_phase == (GROOT_WHOLE, *GUARDS)
        assert plan.impair_phase == (leaf(D200),)
        assert cmds(ScopedState.clean(), gwhole) == [GROOT_WHOLE, *GUARDS, leaf(D200)]

    def test_order_root_guards_bands_filters(self):
        plan = site_plan(imp, DEV, current=ScopedState.clean(), target=gone_sel)
        assert plan.guard_phase == (ROOT, *GUARDS)
        assert plan.impair_phase == (band(4, D200), *filt(4, S))

    def test_a_plain_target_has_no_guard_phase(self):
        plan = site_plan(imp, DEV, current=ScopedState.clean(), target=one)
        assert plan.guard_phase == ()
        assert plan.impair_phase == (ROOT, band(4, D200), *filt(4, S))


one_leaf = ScopedState.whole_link(params=D200)


class TestADeleteTheRestIsBuiltOn:
    """Over what is left without it, the filters would be there twice."""

    @pytest.mark.parametrize(
        "current",
        [None, ScopedState.foreign(), ScopedState.clean(guard=GUARD), one_leaf],
        ids=["unknown", "foreign", "a guard alone", "whole"],
    )
    def test_the_plan_names_it(self, current: ScopedState | None):
        plan = site_plan(imp, DEV, current=current, target=one)
        assert plan.clear_first == (CLEAR,)
        assert plan.impair_phase == (ROOT, band(4, D200), *filt(4, S))
        assert cmds(current, one) == [CLEAR, *plan.impair_phase]

    def test_there_is_none(self):
        for current, target in (
            (ScopedState.clean(), one),
            (one, ScopedState.clean()),
            (one, two),
            (None, one_leaf),
            (None, gwhole),
        ):
            assert site_plan(imp, DEV, current=current, target=target).clear_first == ()


class TestGuardedChange:
    def test_change_replaces_only_the_leaf(self):
        target = ScopedState.whole_link(params=L5, guard=GUARD)
        plan = site_plan(imp, DEV, current=gwhole, target=target)
        assert plan.guard_phase == ()
        assert plan.impair_phase == (leaf(L5),)

    def test_a_second_selector_behind_the_guard_adds_only_its_band(self):
        target = ScopedState.from_selectors(selectors={S: (4, D200), U: (5, L5)}, guard=GUARD)
        assert cmds(gone_sel, target) == [band(5, L5), *filt(5, U)]

    def test_guarding_a_live_scoped_tree_adds_the_guards_only(self):
        plan = site_plan(imp, DEV, current=one, target=gone_sel)
        assert plan.guard_phase == tuple(GUARDS)
        assert plan.impair_phase == ()


_SHAPES = {
    "plain whole": ScopedState.whole_link(params=D200),
    "guarded whole": ScopedState.whole_link(params=L5, guard=GUARD),
    "plain scoped": one,
    "guarded scoped": ScopedState.from_selectors(selectors={S: (4, L5)}, guard=GUARD),
}


def _replay(commands, qdisc="", filters=None, *, guarded=False):
    """Apply *commands* in order on the fake.

    When the tree is *guarded* before or after, no state in between may hold
    an impairment without every guard entry in front of it. An impairment
    is a netem root or any netem leaf.
    """
    filters = [] if filters is None else filters
    for command in commands:
        qdisc = apply_tc(qdisc, filters, command)
        impaired = "qdisc netem" in qdisc
        if guarded and impaired and "qdisc netem 6f74: root" not in qdisc:
            missing = [g for g in GUARDS if g not in filters]
            assert not missing, f"an impairment without its guards after {command!r}"
    return qdisc, filters


def _read(qdisc, filters):
    return imp.parse_scoped(qdisc_output=qdisc, filter_output=filter_show_text(filters))


class TestShapeChange:
    @pytest.mark.parametrize("before", list(_SHAPES))
    @pytest.mark.parametrize("after", list(_SHAPES))
    def test_every_shape_change(self, before, after):
        current, target = _SHAPES[before], _SHAPES[after]
        # A plain scoped tree being guarded was unguarded already; every other
        # move into a guarded shape must never show an unguarded impairment.
        guarded = before != "plain scoped"
        qdisc, filters = _replay(cmds(ScopedState.clean(), current), guarded="guarded" in before)
        assert _read(qdisc, filters) == current
        if before.startswith("guarded") and after.startswith("plain"):
            # A guard never leaves a live tree: the caller asks for the union.
            with pytest.raises(ValueError, match="only grows"):
                cmds(current, target)
            return
        if (before.endswith("scoped") and after == "guarded whole") or (
            before == "guarded whole" and after == "guarded scoped"
        ):
            # A live prio root is never replaced with another band count; whole
            # and scoped exclude each other upstream anyway.
            with pytest.raises(ValueError, match="band"):
                cmds(current, target)
            return
        sent = cmds(current, target)
        if {before, after} == {"plain whole", "guarded whole"}:
            assert sent[0] in (GROOT_WHOLE, imp.apply_command(DEV, params=D200))
            assert CLEAR not in sent
        if before.endswith("scoped") and after.endswith("scoped"):
            assert ROOT not in sent
            assert CLEAR not in sent
        qdisc, filters = _replay(sent, qdisc, filters, guarded=guarded and "guarded" in after)
        assert _read(qdisc, filters) == target

    def test_a_residual_guarded_root_is_deleted_before_an_install(self):
        residual = ScopedState.clean(guard=GUARD)
        assert cmds(residual, gone_sel) == [CLEAR, ROOT, *GUARDS, band(4, D200), *filt(4, S)]
        assert cmds(residual, one) == [CLEAR, ROOT, band(4, D200), *filt(4, S)]
        plan = site_plan(imp, DEV, current=residual, target=gwhole)
        assert plan.guard_phase == (CLEAR, GROOT_WHOLE, *GUARDS)


class TestGuardGrows:
    """On a live tree a guard only grows: one entry per new port, nothing deleted."""

    NEW_PORT = tuple(
        c for c in imp.guard_filter_commands(netdev=DEV, guard=WIDER) if c not in GUARDS
    )

    def test_the_new_port_is_one_add_and_nothing_else(self):
        assert len(self.NEW_PORT) == 1
        assert "pref 6" in self.NEW_PORT[0]
        assert "dport 2222" in self.NEW_PORT[0]

    @pytest.mark.parametrize("current", [gwhole, gone_sel], ids=["guarded whole", "guarded scoped"])
    def test_a_wider_guard_adds_only_its_new_port(self, current):
        target = dataclasses.replace(current, guard=WIDER)
        plan = site_plan(imp, DEV, current=current, target=target)
        assert plan.guard_phase == tuple(self.NEW_PORT)
        # A whole tree's leaf is always re-sent (one idempotent replace).
        assert plan.impair_phase == ((leaf(D200),) if current.kind == "whole" else ())
        qdisc, filters = _replay(cmds(ScopedState.clean(), current), guarded=True)
        qdisc, filters = _replay(cmds(current, target), qdisc, filters, guarded=True)
        assert _read(qdisc, filters) == target

    def test_a_wider_guard_with_a_leaf_change_sends_the_port_then_the_leaf(self):
        target = ScopedState.whole_link(params=L5, guard=WIDER)
        assert cmds(gwhole, target) == [*self.NEW_PORT, leaf(L5)]

    @pytest.mark.parametrize(
        "target",
        [
            ScopedState.whole_link(params=D200, guard=Guard(source_ports=frozenset({23}))),
            ScopedState.whole_link(params=D200),
            ScopedState.from_selectors(selectors={S: (4, D200)}),
        ],
        ids=["other port", "plain whole", "plain scoped"],
    )
    def test_a_guard_is_never_narrowed_on_a_live_tree(self, target):
        current = dataclasses.replace(gwhole if target.kind == "whole" else gone_sel, guard=WIDER)
        with pytest.raises(ValueError, match="only grows"):
            cmds(current, target)

    def test_removing_the_tree_takes_the_guard_with_it(self):
        assert cmds(gone_sel, ScopedState.clean()) == [CLEAR]


def test_unknown_current_clears_then_installs_guarded():
    plan = site_plan(imp, DEV, current=None, target=gwhole)
    assert plan.guard_phase == (CLEAR, GROOT_WHOLE, *GUARDS)
    assert plan.impair_phase == (leaf(D200),)


def test_an_earlier_selector_script_tests_leaves_not_filters():
    script = earlier_selector_clear_script(imp, DEV, band=4, selector=S)
    assert script == (
        " && ".join(gone(4, S))
        + ' && if ! tc qdisc show dev eth1.100 | grep -q "parent 1:"; then '
        + CLEAR
        + "; fi"
    )
    assert "tc filter show" not in script


def test_single_command_refuses_a_guarded_target():
    with pytest.raises(ValueError, match="guard"):
        single_command(imp, DEV, gwhole)
    assert single_command(imp, DEV, ScopedState.whole_link(params=D200)) == imp.apply_command(
        DEV, params=D200
    )


def test_an_impairer_without_a_guard_cannot_build_one():
    with pytest.raises(ValueError, match="_NoSelectors"):
        site_plan(_NoSelectors(), DEV, current=ScopedState.clean(), target=gwhole)
