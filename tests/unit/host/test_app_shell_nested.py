"""One :class:`~otto.AppShell` inside another on the same session (#1899), over real bash.

Hostless: every test drives real ``bash`` (and ``python3``) through
:class:`~otto.host.local_host.LocalHost`. Each rule of the issue has its test:
the lock is a stack, the inner is launched through the outer (a launch that
fails, its ``args``/``env`` quoted only where the outer is a POSIX shell),
leaving reads to the outer's prompt (a broken inner interrupted, a timeout
marking the outer broken), an inner's ``exit_status`` is ``None``, an inner's
``user=`` is refused, and the depth is not limited.
"""

import re
import time
from collections.abc import AsyncIterator
from types import MappingProxyType

import pytest
import pytest_asyncio

from otto import AppShell
from otto.host import app_shell
from otto.host.app_shell import (
    AppShellActiveError,
    AppShellLaunchError,
    AppShellTimeoutError,
)
from otto.host.errors import UnsupportedOptionError
from otto.host.local_host import LocalHost
from otto.host.session import HostSession


class OuterShell(AppShell):
    """An interactive bash with its own prompt: a POSIX shell, so what runs in it is quoted."""

    launch = "bash"
    args = ("--norc", "--noprofile", "-i")
    env = MappingProxyType({"PS1": "outer> "})
    prompt = re.compile(r"outer> \Z")
    quit_cmd = "exit"
    posix_shell = True


class InnerShell(AppShell):
    """A second interactive bash, launched inside :class:`OuterShell`."""

    launch = "bash"
    args = ("--norc", "--noprofile", "-i")
    env = MappingProxyType({"PS1": "inner> "})
    prompt = re.compile(r"inner> \Z")
    quit_cmd = "exit"
    posix_shell = True


class PyRepl(AppShell):
    """The CPython REPL: not a POSIX shell."""

    launch = "python3 -u -i -q"
    prompt = re.compile(r">>> \Z")
    quit_cmd = "exit()"


class PlainOuter(OuterShell):
    """:class:`OuterShell` as if otto did not know it is a POSIX shell."""

    posix_shell = False


@pytest_asyncio.fixture
async def session() -> AsyncIterator[HostSession]:
    """A session of its own on a :class:`LocalHost`, closed (with the host) on teardown."""
    host = LocalHost()
    opened = await host.open_session("nested_appshell")
    try:
        yield opened
    finally:
        await opened.close()
        await host.close()


@pytest.mark.asyncio
async def test_inner_runs_inside_the_outer_and_hands_it_back(session: HostSession) -> None:
    """The issue's example: the inner runs in the outer, then the outer prompt is back."""
    async with OuterShell(session) as outer:
        await outer.cmd("export WHERE=outer-only")
        async with InnerShell(outer) as inner:
            assert inner.session is session
            # A child of the outer bash: it inherited the outer's exported variable.
            assert (await inner.cmd("echo $WHERE $PS1")).output == "outer-only inner>"
            assert session.last_app is inner
        assert (await outer.cmd("echo back at the outer prompt")).output == (
            "back at the outer prompt"
        )
    assert (await session.run("echo shell")).only.output == "shell"


@pytest.mark.asyncio
async def test_the_lock_is_a_stack(session: HostSession) -> None:
    """While the inner is attached the outer's cmd() and run() are refused; then they work."""
    async with OuterShell(session) as outer:
        async with InnerShell(outer) as inner:
            with pytest.raises(AppShellActiveError, match="InnerShell"):
                await outer.cmd("echo typed into the inner")
            with pytest.raises(AppShellActiveError, match="InnerShell"):
                await session.run("echo nope")
            # Nothing was typed by the refusals: the inner answers its own line.
            assert (await inner.cmd("echo still inner")).output == "still inner"
        assert (await outer.cmd("echo outer again")).output == "outer again"
        with pytest.raises(AppShellActiveError, match="OuterShell"):
            await session.run("echo nope")


@pytest.mark.asyncio
async def test_an_app_on_the_session_is_still_refused(session: HostSession) -> None:
    """A second application on the SESSION (not on the outer) is refused, pointing at the outer."""
    async with OuterShell(session) as outer:
        with pytest.raises(AppShellActiveError, match="OuterShell"):
            async with InnerShell(session):
                pass
        assert (await outer.cmd("echo outer")).output == "outer"


@pytest.mark.asyncio
async def test_an_outer_that_is_not_attached_is_refused(session: HostSession) -> None:
    """The target application must be inside its block: before and after it, nothing is typed."""
    outer = OuterShell(session)
    with pytest.raises(RuntimeError, match="OuterShell is not inside its async with block"):
        async with InnerShell(outer):
            pass
    assert (await session.run("echo untouched")).only.output == "untouched"


@pytest.mark.asyncio
async def test_two_inners_in_one_outer_are_refused(session: HostSession) -> None:
    """Only the innermost application can be a target: the outer's line has a new owner."""
    async with OuterShell(session) as outer, InnerShell(outer):
        with pytest.raises(AppShellActiveError, match="InnerShell"):
            async with InnerShell(outer):
                pass


@pytest.mark.asyncio
async def test_args_and_env_are_quoted_through_a_posix_outer(session: HostSession) -> None:
    """Inside a POSIX shell an inner's env is quoted as the session's shell quotes it."""
    async with OuterShell(session) as outer:
        async with InnerShell(outer, env={"GREETING": "hello  'quoted' world"}) as inner:
            assert (await inner.cmd('echo "$GREETING"')).output == "hello  'quoted' world"
        assert (await outer.cmd("echo outer")).output == "outer"


@pytest.mark.asyncio
async def test_env_is_refused_inside_an_outer_that_is_no_posix_shell(session: HostSession) -> None:
    """Inside an application otto does not know as a POSIX shell, env is refused, nothing typed."""
    async with PlainOuter(session) as outer:
        with pytest.raises(UnsupportedOptionError, match="PlainOuter"):
            async with InnerShell(outer):
                pass
        # A launch with no env and plain args needs no quoting: it runs.
        async with PyRepl(outer) as py:
            assert (await py.cmd("print(6 * 7)")).output == "42"
        assert (await outer.cmd("echo outer")).output == "outer"


@pytest.mark.asyncio
async def test_a_launch_that_fails_gives_the_outer_back(session: HostSession) -> None:
    """The outer's prompt coming back first means the inner never started: the outer is usable."""

    class Missing(AppShell):
        launch = "otto_no_such_program_1899"
        prompt = re.compile(r"never> \Z")

    async with OuterShell(session) as outer:
        with pytest.raises(AppShellLaunchError) as raised:
            async with Missing(outer):
                pass
        assert raised.value.retcode is None
        assert raised.value.launch == "otto_no_such_program_1899"
        assert "not found" in raised.value.output
        assert session.last_app is outer
        assert (await outer.cmd("echo outer")).output == "outer"


@pytest.mark.asyncio
async def test_a_timed_out_inner_is_interrupted_and_left(session: HostSession) -> None:
    """A cmd() that times out marks the inner broken: its leave interrupts it, then quits it."""
    async with OuterShell(session) as outer:
        async with InnerShell(outer) as inner:
            with pytest.raises(AppShellTimeoutError):
                await inner.cmd("sleep 30", timeout=0.5)
        assert inner.exit_status is None
        assert (await outer.cmd("echo outer")).output == "outer"
    assert (await session.run("echo shell")).only.output == "shell"


@pytest.mark.asyncio
async def test_a_leave_that_times_out_marks_the_outer_broken(
    session: HostSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An inner whose quit line does not end it: the leave times out and the outer is broken."""
    monkeypatch.setattr(app_shell, "_EXIT_RECOVERY_TIMEOUT", 1.0)

    class Stubborn(InnerShell):
        quit_cmd = "true"

    async with OuterShell(session) as outer:
        with pytest.raises(AppShellTimeoutError, match="OuterShell"):
            async with Stubborn(outer):
                pass
        # The outer is broken: its cmd() still types, but its leave will
        # interrupt it and never type its quit line.
        assert outer._broken


@pytest.mark.asyncio
async def test_the_outer_cannot_leave_with_an_inner_attached(session: HostSession) -> None:
    """Leaving the outer first is refused with nothing typed; it leaves once the inner has."""
    outer = OuterShell(session)
    await outer.__aenter__()
    inner = InnerShell(outer)
    await inner.__aenter__()
    with pytest.raises(AppShellActiveError, match="InnerShell"):
        await outer.__aexit__(None, None, None)
    assert (await inner.cmd("echo inner")).output == "inner"
    await inner.__aexit__(None, None, None)
    assert (await outer.cmd("echo outer")).output == "outer"
    await outer.__aexit__(None, None, None)
    assert (await session.run("echo shell")).only.output == "shell"


@pytest.mark.asyncio
async def test_an_inner_exit_status_is_none(session: HostSession) -> None:
    """Only the application on otto's own shell is bracketed: an inner's status is not known."""
    async with OuterShell(session) as outer:
        async with InnerShell(outer) as inner:
            await inner.cmd("false")
        assert inner.exit_status is None
        assert inner.raise_for_status() is inner


def test_user_on_an_inner_is_refused() -> None:
    """``user=`` on an inner, given or declared, is refused when it is constructed."""

    class Root(InnerShell):
        user = "root"

    outer = OuterShell(LocalHost())
    with pytest.raises(NotImplementedError, match="InnerShell"):
        InnerShell(outer, user="root")
    with pytest.raises(NotImplementedError, match="Root"):
        Root(outer)


@pytest.mark.asyncio
async def test_depth_is_not_limited(session: HostSession) -> None:
    """A third application runs inside the inner, and each level is handed back in turn."""
    started = time.monotonic()
    async with OuterShell(session) as outer:
        async with InnerShell(outer) as inner:
            async with PyRepl(inner) as py:
                assert (await py.cmd("print('third')")).output == "third"
                with pytest.raises(AppShellActiveError, match="PyRepl"):
                    await inner.cmd("echo nope")
            assert (await inner.cmd("echo $PS1")).output == "inner>"
        assert (await outer.cmd("echo $PS1")).output == "outer>"
    assert (await session.run("echo shell")).only.output == "shell"
    # Every level answered at its prompt: no leave waited out a timeout.
    assert time.monotonic() - started < 10


class DashShell(AppShell):
    """``sh`` (dash or bash as sh): a third kind of inner application."""

    launch = "sh"
    args = ("-i",)
    env = MappingProxyType({"PS1": "dash> "})
    prompt = re.compile(r"dash> \Z")
    quit_cmd = "exit"


class Workbench(OuterShell):
    """An outer shell whose own methods choose, at run time, which application to run inside it."""

    async def evaluate(self, expression: str) -> str:
        """Evaluate *expression* in python3 when the machine has it, else in ``sh``'s ``$(( ))``."""
        found = await self.cmd("command -v python3 >/dev/null && echo yes || echo no")
        if found.output == "yes":
            async with PyRepl(self) as py:
                return (await py.cmd(f"print({expression})")).output
        async with DashShell(self) as sh:
            return (await sh.cmd(f"echo $(({expression}))")).output


@pytest.mark.asyncio
async def test_a_loop_runs_a_different_inner_application_per_step(session: HostSession) -> None:
    """One outer, many inners in turn: which class runs is decided by Python on each step."""
    steps: list[tuple[type[AppShell], str]] = [
        (PyRepl, "print('python')"),
        (InnerShell, "echo bash"),
        (DashShell, "echo dash"),
        (PyRepl, "print('python again')"),
    ]
    said = []
    async with OuterShell(session) as outer:
        for shell_class, line in steps:
            async with shell_class(outer) as inner:
                said.append((await inner.cmd(line)).output)
            # Between two inners the outer has its line back.
            assert (await outer.cmd("echo $PS1")).output == "outer>"
    assert said == ["python", "bash", "dash", "python again"]
    assert session.last_app is not None
    assert type(session.last_app) is PyRepl


@pytest.mark.asyncio
async def test_what_an_inner_printed_picks_the_next_inner(session: HostSession) -> None:
    """Branch on a reply: the inner that runs next, and how deep, depends on what one said."""
    async with OuterShell(session) as outer:
        async with PyRepl(outer) as py:
            choice = (await py.cmd("print('deep' if 2 > 1 else 'flat')")).output
        if choice == "deep":
            async with InnerShell(outer) as inner, DashShell(inner) as sh:
                where = (await sh.cmd("echo $PS1")).output
        else:
            async with DashShell(outer) as sh:
                where = (await sh.cmd("echo $PS1")).output
        assert (choice, where) == ("deep", "dash>")
        assert (await outer.cmd("echo outer")).output == "outer"


@pytest.mark.asyncio
async def test_an_outer_method_chooses_its_inner_application(session: HostSession) -> None:
    """A subclass method nests whichever application fits, as the issue's ``sub()`` does."""
    async with Workbench(session) as bench:
        assert await bench.evaluate("6 * 7") == "42"
        assert await bench.evaluate("2 + 3") == "5"
        assert (await bench.cmd("echo $PS1")).output == "outer>"


@pytest.mark.asyncio
async def test_each_inner_gets_its_own_env_chosen_at_run_time(session: HostSession) -> None:
    """The same inner class, constructed per item with different ``env=`` and ``args=``."""
    async with OuterShell(session) as outer:
        seen = []
        for name in ("alpha", "beta  gamma", "it's"):
            async with InnerShell(outer, env={"ITEM": name}) as inner:
                seen.append((await inner.cmd('echo "$ITEM"')).output)
    assert seen == ["alpha", "beta  gamma", "it's"]


# --- One launch that starts several shells (``starts``) -------------------------
#
# ``Deep``, ``Top`` and ``Mid`` each declare their own prompt only. ``Mid``'s
# launch is bash whose rc file starts bash (top>), whose rc file starts bash
# (deep>): one launch, three shells.


class Deep(AppShell):
    """The third shell: started by :class:`Top`'s rc file, not by otto."""

    launch = "bash --norc --noprofile -i"
    prompt = re.compile(r"deep> \Z")


class Top(AppShell):
    """The second shell: started by :class:`Mid`'s rc file; it starts :class:`Deep`."""

    launch = "bash --norc --noprofile -i"
    prompt = re.compile(r"top> \Z")
    starts = Deep
    posix_shell = True


class Mid(AppShell):
    """One launch, three shells: bash (mid>) starts :class:`Top`, which starts :class:`Deep`."""

    launch = "bash --rcfile {rc} -i"  # the rc path is filled in per test
    prompt = re.compile(r"mid> \Z")
    starts = Top
    posix_shell = True


@pytest.fixture
def mid(tmp_path) -> type[Mid]:
    """:class:`Mid` with rc files that start the second and the third bash."""
    rc_top = tmp_path / "rc_top"
    rc_top.write_text("PS1='top> '\nPS1='deep> ' bash --norc --noprofile -i\n")
    rc_mid = tmp_path / "rc_mid"
    rc_mid.write_text(f"PS1='mid> '\nbash --rcfile {rc_top} -i\n")

    class ThisMid(Mid):
        launch = f"bash --rcfile {rc_mid} -i"

    return ThisMid


@pytest.mark.asyncio
async def test_each_shell_a_launch_starts_is_its_own_appshell(
    session: HostSession, mid: type[Mid]
) -> None:
    """No prompt names a deeper one, and each level quits its own shell with its own exit."""
    started = time.monotonic()
    async with mid(session) as m:
        async with Top(m) as top:
            async with Deep(top) as deep:
                deepest = (await deep.cmd("echo $PS1 $SHLVL")).output
            middle = (await top.cmd("echo $PS1 $SHLVL")).output
        outer = (await m.cmd("echo $PS1 $SHLVL")).output
    assert [deepest.split()[0], middle.split()[0], outer.split()[0]] == ["deep>", "top>", "mid>"]
    levels = [int(text.split()[1]) for text in (deepest, middle, outer)]
    assert levels == [levels[2] + 2, levels[2] + 1, levels[2]]
    assert (m.exit_status, top.exit_status, deep.exit_status) == (0, None, None)
    assert (await session.run("echo $SHLVL")).only.output == str(levels[2] - 1)
    # Every leave read its prompt at once: none waited out a timeout.
    assert time.monotonic() - started < 10


@pytest.mark.asyncio
async def test_the_started_shell_has_the_line_until_it_is_entered(
    session: HostSession, mid: type[Mid]
) -> None:
    """Until Top is entered, Mid's cmd() and any other application inside it are refused."""
    async with mid(session) as m:
        with pytest.raises(AppShellActiveError, match="also started Top"):
            await m.cmd("echo typed into deep")
        with pytest.raises(AppShellActiveError, match="also started Top"):
            async with InnerShell(m):
                pass
        with pytest.raises(TypeError, match="already running"):
            async with Top(m, env={"X": "1"}):
                pass
        async with Top(m) as top:
            with pytest.raises(AppShellActiveError, match="also started Deep"):
                await top.cmd("echo typed into deep")
            async with Deep(top) as deep:
                assert (await deep.cmd("echo $PS1")).output == "deep>"


@pytest.mark.asyncio
async def test_leaving_the_launch_quits_every_shell_it_started(
    session: HostSession, mid: type[Mid]
) -> None:
    """Nothing entered: Mid's leave quits deep, then top, then itself, each with its own exit."""
    started = time.monotonic()
    async with mid(session) as m:
        pass
    assert m.exit_status == 0
    assert (await session.run("echo shell")).only.output == "shell"
    assert time.monotonic() - started < 10


@pytest.mark.asyncio
async def test_leaving_a_started_shell_quits_what_it_started(
    session: HostSession, mid: type[Mid]
) -> None:
    """Top entered, Deep never: Top's leave quits deep first, and Mid has its prompt back."""
    async with mid(session) as m:
        async with Top(m):
            pass
        assert (await m.cmd("echo $PS1")).output == "mid>"
    assert (await session.run("echo shell")).only.output == "shell"


@pytest.mark.asyncio
async def test_a_launch_that_starts_shells_runs_inside_another(
    session: HostSession, mid: type[Mid]
) -> None:
    """The same chain launched inside an outer application: the outer has its prompt back."""
    async with OuterShell(session) as outer:
        async with mid(outer) as m, Top(m) as top, Deep(top) as deep:
            assert (await deep.cmd("echo $PS1")).output == "deep>"
        assert (await outer.cmd("echo $PS1")).output == "outer>"


def test_starts_must_name_an_appshell_class() -> None:
    """``starts`` is refused at class definition unless it is an AppShell class."""
    with pytest.raises(TypeError, match="starts must be an AppShell class"):

        class Wrong(AppShell):
            launch = "bash"
            prompt = re.compile(r"x> \Z")
            starts = "Top"  # type: ignore[assignment]


@pytest.mark.asyncio
async def test_a_starts_chain_that_loops_is_refused_before_typing(session: HostSession) -> None:
    """A chain that comes back to a class in it is refused, with nothing typed."""

    class Loop(AppShell):
        launch = "bash"
        prompt = re.compile(r"loop> \Z")

    Loop.starts = Loop
    with pytest.raises(TypeError, match="comes back to Loop"):
        async with Loop(session):
            pass
    assert (await session.run("echo untouched")).only.output == "untouched"
