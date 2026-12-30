"""The expire timers launch exactly these command lines."""

import shlex

import pytest

from otto.link.commands import TimerScript, clear_script_in, timer_argv, timer_script_in
from otto.link.manage import impair_link
from otto.link.netem import NetEmImpairer
from otto.link.params import ImpairmentParams, ScopedState, Selector
from otto.link.site import Site, SiteOwner
from otto.link.sitecore import SiteChange, rebuild_tree

from .test_manage_impair import (
    DELAY_50_TEXT,
    FILTER_SCOPED_ONE,
    QDISC_SCOPED_ONE,
    FakeHost,
    _bed,
)

READ = (
    'q=$(tc qdisc show dev eth1.100 2>&1) && case "$q" in *"Dump was interrupted"*) false;; esac'
    ' && printf %s "$q" | tr -s "[:space:]" " " | '
)
WHOLE_SCRIPT = (
    READ + "grep -Eq 'qdisc netem 6f74: root"
    "|qdisc prio 1: root [a-z0-9 ]*bands 3 priomap 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1( |$)'"
    " && tc qdisc del dev eth1.100 root"
)
PORT_ROOT = (
    "grep -Eq 'qdisc prio 1: root [a-z0-9 ]*bands 11 priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1( |$)'"
)
PORT_SCRIPT = (
    READ + PORT_ROOT + " && tc filter del dev eth1.100 parent 1: pref 240 protocol ip u32"
    " && tc filter del dev eth1.100 parent 1: pref 1240 protocol ip u32"
    " && tc qdisc del dev eth1.100 parent 1:4 handle 40: && "
    + READ.replace('interrupted"*)', "interrupted\"*|*'parent 1:'*)")
    + PORT_ROOT
    + " && tc qdisc del dev eth1.100 root"
)


def _launched(host: FakeHost) -> list[list[str]]:
    """Return the program and its arguments of each launch line that *host* was sent, its tag off.

    The line hands them over as the parameters of its wrapper, once.
    """
    lines = [shlex.split(line) for line in host.sudo_commands if "exec -a" in line]
    return [words[words.index("_") + 2 :] for words in lines]


@pytest.mark.asyncio
async def test_a_whole_expire_looks_before_it_deletes_the_root() -> None:
    lab, test1, _, _ = _bed()
    test1.qdisc_texts = ["", DELAY_50_TEXT]
    await impair_link(
        lab, ident="edge", params=ImpairmentParams(delay_ms=50.0), from_host="test1", expire=30
    )
    assert _launched(test1) == [["bash", "-c", f"sleep 30 && {WHOLE_SCRIPT}"]]


@pytest.mark.asyncio
async def test_a_selector_expire_looks_before_each_end_of_its_clear() -> None:
    lab, test1, _, _ = _bed()
    test1.qdisc_texts = ["", QDISC_SCOPED_ONE]
    test1.filter_texts = ["", FILTER_SCOPED_ONE]
    selector = Selector(port=5201, proto="tcp")
    await impair_link(
        lab,
        ident="edge",
        params=ImpairmentParams(delay_ms=200.0),
        from_host="test1",
        selector=selector,
        expire=30,
    )
    assert _launched(test1) == [["bash", "-c", f"sleep 30 && {PORT_SCRIPT}"]]


@pytest.mark.asyncio
async def test_restoring_a_foreign_state_is_one_root_delete() -> None:
    host = FakeHost(id="test1", ip="10.10.200.11")
    site, owner = Site("test1", "eth1.100"), SiteOwner("edge", "edge", "a->b")
    change = SiteChange(host, NetEmImpairer(), site, owner)
    await rebuild_tree(change, "eth1.100", ScopedState.foreign(), ScopedState.clean())
    assert host.sudo_commands == ["tc qdisc del dev eth1.100 root"]


@pytest.mark.parametrize("clear", [WHOLE_SCRIPT, PORT_SCRIPT], ids=["whole", "port"])
def test_the_script_is_read_back(clear: str) -> None:
    _bash, *rest = timer_argv(clear, 45)
    line = " ".join(["otto-impair:v1:edge:eth1.100", *rest])
    assert timer_script_in(line) == TimerScript(sleep=45, clear=clear)
    assert clear_script_in(line) == clear


@pytest.mark.parametrize("line", ["", "sleep 45", "x -c sleep 45", "x -c sleep soon && true"])
def test_a_line_that_is_no_timer_has_no_script(line: str) -> None:
    assert timer_script_in(line) is None
    assert clear_script_in(line) is None
