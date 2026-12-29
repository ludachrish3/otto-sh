"""What an expire timer runs, literally, and what it does under a real shell.

The scripts here are spelled out: nothing of the product builds what they are
compared with. ``tc`` is a stub that answers from files and logs its calls.
"""

from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import pytest

from otto.host.command_frame import AshFrame
from otto.host.daemon import short_launch_command
from otto.host.element import Element
from otto.host.login_proxy import Cred
from otto.host.session import _synthetic_lines
from otto.host.unix_host import UnixHost
from otto.host.userland import ASH_ECHOING_LINE_MAX, PTY_TYPED_LINE_MAX
from otto.link.commands import selector_clear_script, timer_argv, whole_clear_script
from otto.link.model import Way
from otto.link.netem import NetEmImpairer
from otto.link.params import ScopedState, Selector
from otto.link.receive import clears_root
from otto.link.sentinel import timer_sentinel
from otto.link.site import Site
from otto.link.sitecore import WHOLE_CLEAR, clear_script
from otto.logger.mode import LogMode

from ._tc_render import GUARDED_ROOT_LINE, GUARDED_ROOT_LINE_OLD, ROOT_LINE
from .test_netem import _ALTERED, _altered
from .test_receive import Shell

imp = NetEmImpairer()
DEV = "eth1"
PORT = Selector(port=5201, proto="tcp")
SHOW = f"tc qdisc show dev {DEV}"
DELETE = f"tc qdisc del dev {DEV} root"
OWN_BAND = [
    f"tc filter del dev {DEV} parent 1: pref 240 protocol ip u32",
    f"tc filter del dev {DEV} parent 1: pref 1240 protocol ip u32",
    f"tc qdisc del dev {DEV} parent 1:4 handle 40:",
]

READ = (
    'q=$(tc qdisc show dev eth1 2>&1) && case "$q" in *"Dump was interrupted"*) false;; esac'
    ' && printf %s "$q" | tr -s "[:space:]" " " | '
)
READ_NO_LEAF = READ.replace('interrupted"*)', "interrupted\"*|*'parent 1:'*)")
WHOLE_ROOT = (
    "grep -Eq 'qdisc netem 6f74: root"
    "|qdisc prio 1: root [a-z0-9 ]*bands 3 priomap 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1( |$)'"
)
PORT_ROOT = (
    "grep -Eq 'qdisc prio 1: root [a-z0-9 ]*bands 11 priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1( |$)'"
)

WHOLE = "qdisc netem 6f74: root refcnt 2 limit 1000 delay 50ms\n"
UNMARKED = "qdisc netem 8001: root refcnt 2 limit 1000 delay 50ms\n"
TBF = "qdisc tbf 8002: root refcnt 2 rate 1Mbit burst 10Kb lat 50ms\n"
PLAIN = "qdisc prio 1: root refcnt 2 bands 3 priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1\n"
LEAF_2 = "qdisc netem 20: parent 1:2 limit 1000 delay 50ms\n"
LEAF_4 = "qdisc netem 40: parent 1:4 limit 1000 delay 50ms\n"
LEAF_5 = "qdisc netem 50: parent 1:5 limit 1000 delay 7ms\n"
OLD_ROOT_LINE = ROOT_LINE.replace("refcnt 2", "refcnt 3").replace("priomap ", "priomap  ")
CUT_OFF = "Dump was interrupted and may be inconsistent.\n"


def _whole() -> str:
    return whole_clear_script(imp, DEV)


def _port() -> str:
    return selector_clear_script(imp, DEV, band=4, selector=PORT)


def test_the_scripts_a_timer_is_started_with() -> None:
    assert _whole() == f"{READ}{WHOLE_ROOT} && {DELETE}"
    assert _port() == " && ".join([READ + PORT_ROOT, *OWN_BAND, READ_NO_LEAF + PORT_ROOT, DELETE])


@pytest.fixture
def shell(tmp_path: Path) -> Shell:
    return Shell(tmp_path, "bash")


class TestATimerLeavesAnotherRoot:
    @pytest.mark.parametrize(
        "root",
        [WHOLE, GUARDED_ROOT_LINE + LEAF_2, GUARDED_ROOT_LINE_OLD + LEAF_2],
        ids=["marked", "guarded", "guarded, old userland"],
    )
    def test_a_whole_clear_takes_its_own(self, root: str, shell: Shell) -> None:
        shell.answer(SHOW, root)
        assert shell.run(_whole()) == [DELETE]

    @pytest.mark.parametrize("root", [ROOT_LINE, OLD_ROOT_LINE], ids=["modern", "old userland"])
    def test_a_port_clear_takes_its_own(self, root: str, shell: Shell) -> None:
        shell.answer(SHOW, root + LEAF_4, nth=1)
        shell.answer(SHOW, root, nth=2)
        assert shell.run(_port()) == [*OWN_BAND, DELETE]

    @pytest.mark.parametrize("script", [_whole, _port], ids=["whole", "port"])
    @pytest.mark.parametrize(
        "root",
        [TBF, PLAIN, UNMARKED, "", "qdisc noqueue 0: root refcnt 2 \n"],
        ids=["tbf", "plain prio", "netem without the mark", "no text", "no root"],
    )
    def test_it_leaves_what_was_put_there_before_it_came_due(
        self, root: str, script: Callable[[], str], shell: Shell
    ) -> None:
        shell.answer(SHOW, root)
        assert shell.run(script()) == []

    def test_a_safety_timer_of_the_bed_tests_takes_either_kind(self, shell: Shell) -> None:
        script = whole_clear_script(imp, DEV, any_root=True)
        for root in (WHOLE, GUARDED_ROOT_LINE + LEAF_2, ROOT_LINE + LEAF_4):
            shell.answer(SHOW, root)
            assert shell.run(script) == [DELETE]
        for root in (TBF, PLAIN, UNMARKED):
            shell.answer(SHOW, root)
            assert shell.run(script) == []

    def test_it_leaves_an_impairment_of_the_other_kind(self, shell: Shell) -> None:
        shell.answer(SHOW, ROOT_LINE + LEAF_4)
        assert shell.run(_whole()) == []
        for whole in (WHOLE, GUARDED_ROOT_LINE + LEAF_2):
            shell.answer(SHOW, whole)
            assert shell.run(_port()) == []

    @pytest.mark.parametrize(
        "last",
        [TBF, PLAIN, WHOLE, GUARDED_ROOT_LINE, ROOT_LINE + LEAF_5, ""],
        ids=["tbf", "plain prio", "whole", "a lone guard", "another port", "nothing"],
    )
    def test_a_port_clear_looks_again_before_it_deletes_the_root(
        self, last: str, shell: Shell
    ) -> None:
        shell.answer(SHOW, ROOT_LINE + LEAF_4, nth=1)
        shell.answer(SHOW, last, nth=2)
        assert shell.run(_port()) == OWN_BAND

    def test_a_read_that_failed_counts_for_nothing(self, shell: Shell) -> None:
        """Its text is what a good one would say. Only the exit status tells."""
        shell.answer(SHOW, WHOLE)
        assert shell.run(_whole(), fail=f"1 {SHOW}") == []
        shell.answer(SHOW, ROOT_LINE)
        assert shell.run(_port(), fail=f"1 {SHOW}") == []
        assert shell.run(_port(), fail=f"2 {SHOW}") == OWN_BAND

    @pytest.mark.parametrize("stream", ["stdout", "stderr"])
    def test_a_read_that_was_cut_off_counts_for_nothing(self, stream: str, shell: Shell) -> None:
        """``tc`` exits 0 after it, and what is missing can be the leaf of another port."""

        def cut(text: str, nth: int) -> None:
            shell.answer(SHOW, text + (CUT_OFF if stream == "stdout" else ""), nth=nth)
            shell.complain(SHOW, CUT_OFF if stream == "stderr" else "", nth=nth)

        cut(WHOLE, 1)
        assert shell.run(_whole()) == []
        shell.answer(SHOW, ROOT_LINE + LEAF_4, nth=1)
        shell.complain(SHOW, "", nth=1)
        cut(ROOT_LINE, 2)
        assert shell.run(_port()) == OWN_BAND

    def test_a_delete_that_fails_ends_it(self, shell: Shell) -> None:
        shell.answer(SHOW, ROOT_LINE)
        assert shell.run(_port(), fail=f"1 {OWN_BAND[1]}") == OWN_BAND[:2]


ROOTS = {
    "marked": (WHOLE, "whole"),
    "guarded": (GUARDED_ROOT_LINE + LEAF_2, "whole"),
    "guarded, old userland": (GUARDED_ROOT_LINE_OLD + LEAF_2, "whole"),
    "ports": (ROOT_LINE + LEAF_4 + LEAF_5, "scoped"),
    "ports, old userland": (OLD_ROOT_LINE + LEAF_4, "scoped"),
    "netem without the mark": (UNMARKED, None),
    "plain prio": (PLAIN, None),
    "tbf": (TBF, None),
    "no root": ("qdisc noqueue 0: root refcnt 2 \n", None),
    "priomap goes on": (GUARDED_ROOT_LINE.rstrip("\n") + " 1\n", "whole"),
    "one more priomap digit": (ROOT_LINE.rstrip("\n") + "1\n", None),
    "a child has the shape": (
        TBF + "qdisc prio 1: parent 8002:1 bands 3 priomap 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1\n",
        None,
    ),
    "the bands of a child": (
        PLAIN + "qdisc prio 10: parent 1:1 bands 11 priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1\n",
        None,
    ),
}


def _says_the_parser(qdisc: str) -> str | None:
    """Which kind of root *qdisc* has by its first line, as the parser of otto's trees reads it."""
    from otto.link.netem import _prio_root_shape, _root_tokens

    tokens = _root_tokens(qdisc) or ["", "", ""]
    if tokens[1:3] == ["netem", "6f74:"]:
        return "whole"
    shape = _prio_root_shape(tokens)
    return {"scoped": "scoped", "guarded_whole": "whole", None: None}[shape]


@pytest.mark.parametrize("qdisc", [*ROOTS, *_ALTERED])
def test_the_pattern_and_the_parser_agree(qdisc: str, shell: Shell) -> None:
    """The shell judges by a pattern, and otto by a parser. Both have to see the same root."""
    if qdisc in ROOTS:
        text, kind = ROOTS[qdisc]
        assert _says_the_parser(text) == kind, "the premise"
    else:
        text = _altered(qdisc).qdisc
        kind = _says_the_parser(text)
    shell.answer(SHOW, text)
    assert (shell.run(_whole()) == [DELETE]) == (kind == "whole")
    assert (shell.run(_port())[:1] == OWN_BAND[:1]) == (kind == "scoped")
    assert clears_root(imp, text, port=False) == (kind == "whole")
    assert clears_root(imp, text, port=True) == (kind == "scoped")


class _NoMarks(NetEmImpairer):
    own_roots: list[str] = []  # noqa: RUF012 - as a class of a user has it
    own_leaf = ""

    def root_pattern(self, *, port: bool) -> str | None:
        return None


class _NoLeafText(_NoMarks):
    own_roots = ["qdisc netem 6f74: root", "qdisc  prio 1: root"]  # noqa: RUF012


class _CannotTellEmpty(_NoLeafText):
    def scoped_empty_condition(self, *, netdev: str) -> str | None:
        return None


class TestACustomTimer:
    def test_no_marks(self) -> None:
        """It has no way to look first, so it does what it always did."""
        assert whole_clear_script(_NoMarks(), DEV) == DELETE
        assert selector_clear_script(_NoMarks(), DEV, band=4, selector=PORT) == (
            f"{' && '.join(OWN_BAND)} && "
            f'if ! tc qdisc show dev {DEV} | grep -q ""; then {DELETE}; fi'
        )
        assert clears_root(_NoMarks(), TBF, port=False)

    @pytest.mark.parametrize("told", [False, True], ids=["whole only", "port only"])
    def test_a_pattern_for_one_kind_alone(self, told: bool, shell: Shell) -> None:
        """Each kind is looked at by itself. Only the other one is deleted without a look."""

        class One(_NoMarks):
            own_leaf = NetEmImpairer.own_leaf

            def root_pattern(self, *, port: bool) -> str | None:
                return imp.root_pattern(port=port) if port is told else None

        whole = whole_clear_script(One(), DEV)
        port = selector_clear_script(One(), DEV, band=4, selector=PORT)
        assert clears_root(One(), TBF, port=told) is False
        assert clears_root(One(), TBF, port=not told) is True
        shell.answer(SHOW, TBF)
        assert shell.run(port if told else whole) == []
        assert (whole == DELETE) is told
        assert port.startswith(OWN_BAND[0]) is not told
        assert whole_clear_script(One(), DEV, any_root=True) == DELETE, "it is told only one kind"

    @pytest.mark.parametrize(
        ("pattern", "takes"), [("limit 1000$", False), ("limit 1000 $", True), ("^qdisc x", True)]
    )
    def test_an_anchored_pattern_reads_one_text(
        self, pattern: str, takes: bool, shell: Shell
    ) -> None:
        """``tc`` ends its lines with a blank. What otto checks has it where the timer has it."""

        class Anchored(_NoMarks):
            def root_pattern(self, *, port: bool) -> str:
                return pattern

        text = "qdisc x 1: root\t refcnt 2   limit 1000 \n"
        shell.answer(SHOW, text)
        assert (shell.run(whole_clear_script(Anchored(), DEV)) == [DELETE]) is takes
        assert clears_root(Anchored(), text, port=False) is takes

    def test_marks_without_a_leaf_text(self, shell: Shell) -> None:
        """Its own test for an empty tree decides, over a root that is still its own."""

        class Told(_NoLeafText):
            def scoped_empty_condition(self, *, netdev: str) -> str:
                return f"tc qdisc show dev {netdev} empty || false"

        script = selector_clear_script(Told(), DEV, band=4, selector=PORT)
        shell.answer(SHOW, ROOT_LINE)
        assert shell.run(script) == [*OWN_BAND, DELETE]
        assert shell.run(script, fail=f"1 {SHOW} empty") == OWN_BAND
        shell.answer(SHOW, TBF, nth=2)
        assert shell.run(script) == OWN_BAND
        shell.answer(SHOW, TBF)
        assert shell.run(whole_clear_script(Told(), DEV)) == []

    def test_neither(self, shell: Shell) -> None:
        """The empty root stays. It impairs nothing, and nobody can tell that it is empty."""
        shell.answer(SHOW, ROOT_LINE)
        script = selector_clear_script(_CannotTellEmpty(), DEV, band=4, selector=PORT)
        assert shell.run(script) == OWN_BAND

    def test_its_texts_are_no_patterns(self) -> None:
        class Odd(_NoMarks):
            own_roots = ["qdisc x (1.2)* root"]  # noqa: RUF012

        assert clears_root(Odd(), "qdisc x (1.2)* root refcnt 2\n", port=False)
        assert not clears_root(Odd(), "qdisc x 1x2 root refcnt 2\n", port=False)


def _typed(line: str, *, su: bool) -> int:
    """How long the launch *line* is where it is typed, by a login that is not root."""
    host = UnixHost(
        ip="10.0.0.1",
        element=Element(name="box"),
        creds=[Cred(login="vagrant", password="v"), Cred(login="root", password="r")],
        log=LogMode.QUIET,
    )
    # Which one a host has is a question to the host. The rest is the product's own.
    with patch.object(UnixHost, "_elevation_mechanism", return_value="su" if su else "sudo"):
        asked = host._elevate(line).command
    assert asked.startswith("su -c " if su else "SUDO_PROMPT="), "the premise"
    return max(len(x) for x in _synthetic_lines(AshFrame(), asked, exec_input=None, owned=True))


class TestTheLaunchLine:
    """A terminal takes a line of 4095 characters, and BusyBox's shell 1022 where it echoes."""

    WIDE = Selector(port=1, end=65534)
    LONG = "enp0s31f6.10000"

    def _line(self, selector: Selector | None, way: Way) -> str:
        site, device = (
            Site("test1", self.LONG, way),
            self.LONG if way is Way.OUT else "ottoifb99999999",
        )
        clear = WHOLE_CLEAR if selector is None else (11, selector)
        script = clear_script(imp, site, device, clear)
        tag = timer_sentinel("a-link-with-a-longish-name", self.LONG, selector, way)
        return short_launch_command(tag, timer_argv(script, 86400))

    @pytest.mark.parametrize("su", [False, True], ids=["sudo", "su"])
    @pytest.mark.parametrize("way", list(Way), ids=lambda way: way.value)
    @pytest.mark.parametrize("selector", [None, WIDE], ids=["whole", "a wide range"])
    def test_every_terminal_takes_it(self, selector: Selector | None, way: Way, su: bool) -> None:
        assert _typed(self._line(selector, way), su=su) <= PTY_TYPED_LINE_MAX

    def test_a_shell_that_echoes_takes_that_of_a_whole_link(self) -> None:
        assert _typed(self._line(None, Way.OUT), su=False) <= ASH_ECHOING_LINE_MAX

    def test_a_shell_that_echoes_does_not_take_that_of_a_port(self) -> None:
        """`Host.run` refuses it there before the timer is started."""
        line = self._line(Selector(port=5201, proto="tcp"), Way.OUT)
        assert _typed(line, su=False) > ASH_ECHOING_LINE_MAX


def test_a_scoped_state_is_the_premise_of_the_roots() -> None:
    """The two texts the port cases stand on are trees otto reads as its own."""
    read = imp.parse_scoped(qdisc_output=ROOT_LINE, filter_output="")
    assert read == ScopedState.clean()
