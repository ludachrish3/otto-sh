"""Unit tests for an application's launch line: environment, the application, its arguments.

``CommandFrame.launch_line`` builds the line an application shell types:
a POSIX frame (bash, ash) quotes each value and argument; a frame that
knows no quoting refuses an environment and any argument that would need
it. ``_refuse_launch_parts`` refuses, for every frame, what no frame can
place on one line.
"""

import re
import shlex
from collections.abc import Sequence
from typing import ClassVar

import pytest
from typing_extensions import override

from otto.host.app_shell import AppShell
from otto.host.command_frame import (
    AshFrame,
    BashFrame,
    CommandFrame,
    RawFrame,
    SessionMarkers,
    ZephyrFrame,
    _refuse_launch_parts,
)
from otto.host.errors import UnsupportedOptionError
from tests.unit.host._sessions import app_session
from tests.unit.host.test_app_shell import _launch_writes, _writes

_ARGS = ["--pager=cat", "a b", "it's", "$HOME"]
_ENV = {"LANG": "C", "PW": "p w"}
_BUILT = "LANG=C PW='p w' mysql --pager=cat 'a b' 'it'\"'\"'s' '$HOME'"


class _PlainFrame(CommandFrame):
    """A frame written directly on ``CommandFrame``: the default launch line."""

    type_name = "plain-launch-test"

    def handshake(self, m: SessionMarkers, *, prefix: str = "") -> str:
        return ""

    def frame(self, cmd: str, *, m: SessionMarkers) -> str:
        return cmd + "\n"

    def recover(self, m: SessionMarkers) -> str:
        return ""

    def end_pattern(self, m: SessionMarkers) -> re.Pattern[str]:
        return re.compile(r"(?!)")

    def marks_begin(self, data: str, *, m: SessionMarkers) -> bool:
        return False

    def parse_output(self, buffer: str, *, cmd: str, m: SessionMarkers) -> str:
        return buffer

    def extract_retcode(self, buffer: str, *, m: SessionMarkers) -> int:
        return 0


class _UnbracketedBash(BashFrame):
    """A bash frame whose ``frame()`` is its own, so its launch is not bracketed."""

    def frame(self, cmd: str, *, m: SessionMarkers) -> str:
        return f'echo "{m.begin}"; {cmd}; echo "{m.end_prefix}$?__"\n'


_POSIX = [BashFrame(), AshFrame(), _UnbracketedBash()]
_UNQUOTING = [ZephyrFrame(), RawFrame(), _PlainFrame()]
_EVERY = [*_POSIX, *_UNQUOTING]


def _ids(frames: Sequence[CommandFrame]) -> list[str]:
    return [type(f).__name__ for f in frames]


# --------------------------------------------------------------------------- #
# a POSIX frame quotes
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("frame", _POSIX, ids=_ids(_POSIX))
def test_a_posix_frame_writes_env_then_launch_then_quoted_args(frame):
    line = frame.launch_line(launch="mysql", args=_ARGS, env=_ENV)
    assert line == _BUILT
    assert shlex.split(line) == ["LANG=C", "PW=p w", "mysql", *_ARGS]


@pytest.mark.parametrize("frame", _EVERY, ids=_ids(_EVERY))
def test_no_args_and_no_env_give_the_launch_unchanged(frame):
    assert frame.launch_line(launch="mysql", args=[], env={}) == "mysql"
    assert frame.launch_line(launch="mysql --batch", args=(), env={}) == "mysql --batch"


@pytest.mark.parametrize("frame", _POSIX, ids=_ids(_POSIX))
def test_a_launch_holding_arguments_stays_as_written(frame):
    line = frame.launch_line(launch="mysql --batch", args=["a b"], env={})
    assert line == "mysql --batch 'a b'"


# --------------------------------------------------------------------------- #
# a frame that knows no quoting
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("frame", _UNQUOTING, ids=_ids(_UNQUOTING))
def test_an_unquoting_frame_refuses_env(frame):
    name = type(frame).__name__
    with pytest.raises(
        UnsupportedOptionError, match=f"^{name}: env= is not supported on this command frame: "
    ) as caught:
        frame.launch_line(launch="app", args=[], env={"LANG": "C"})
    assert caught.value.option == "env"
    assert caught.value.host == name


@pytest.mark.parametrize("frame", _UNQUOTING, ids=_ids(_UNQUOTING))
@pytest.mark.parametrize("arg", ["a b", "it's", "$HOME"])
def test_an_unquoting_frame_refuses_an_argument_needing_quotes(frame, arg):
    name = type(frame).__name__
    with pytest.raises(
        UnsupportedOptionError, match=f"^{name}: args= is not supported on this command frame: "
    ) as caught:
        frame.launch_line(launch="app", args=["ok", arg], env={})
    assert str(caught.value).endswith(f"it cannot quote the argument {arg!r}")


@pytest.mark.parametrize("frame", _UNQUOTING, ids=_ids(_UNQUOTING))
def test_an_unquoting_frame_refuses_an_empty_argument(frame):
    name = type(frame).__name__
    with pytest.raises(
        UnsupportedOptionError,
        match=f"^{name}: args= is not supported on this command frame: "
        "it cannot pass an empty argument$",
    ):
        frame.launch_line(launch="app", args=["ok", ""], env={})


@pytest.mark.parametrize("frame", _UNQUOTING, ids=_ids(_UNQUOTING))
def test_an_unquoting_frame_joins_plain_arguments_with_spaces(frame):
    line = frame.launch_line(launch="app", args=["-v", "--pager=cat", "x/y"], env={})
    assert line == "app -v --pager=cat x/y"


# --------------------------------------------------------------------------- #
# refused on every frame
# --------------------------------------------------------------------------- #
_REFUSED = [
    pytest.param({"args": [], "env": {"A B": "v"}}, ValueError, id="name-with-space"),
    pytest.param({"args": [], "env": {"1X": "v"}}, ValueError, id="name-with-digit-first"),
    pytest.param({"args": ["a\nb"], "env": {}}, ValueError, id="lf-in-argument"),
    pytest.param({"args": ["a\rb"], "env": {}}, ValueError, id="cr-in-argument"),
    pytest.param({"args": [], "env": {"A": "a\nb"}}, ValueError, id="lf-in-value"),
    pytest.param({"args": [], "env": {"A": "a\rb"}}, ValueError, id="cr-in-value"),
    pytest.param({"args": "--batch", "env": {}}, TypeError, id="bare-str-args"),
]


@pytest.mark.parametrize("frame", _EVERY, ids=_ids(_EVERY))
@pytest.mark.parametrize(("parts", "raised"), _REFUSED)
def test_every_frame_refuses_what_no_frame_can_place(frame, parts, raised):
    with pytest.raises(raised):
        frame.launch_line(launch="app", **parts)
    with pytest.raises(raised):
        _refuse_launch_parts(**parts)


@pytest.mark.parametrize("frame", _EVERY, ids=_ids(_EVERY))
def test_every_frame_refuses_an_int_env_value_naming_its_key(frame):
    with pytest.raises(TypeError, match=r"^launch env 'PORT' is a int, not a str$"):
        frame.launch_line(launch="app", args=[], env={"PORT": 3306})


@pytest.mark.parametrize("frame", _EVERY, ids=_ids(_EVERY))
def test_every_frame_refuses_an_int_argument_naming_its_position(frame):
    with pytest.raises(TypeError, match=r"^launch argument 1 is a int, not a str$"):
        frame.launch_line(launch="app", args=["-P", 3306], env={})


# --------------------------------------------------------------------------- #
# a custom frame's own launch_line
# --------------------------------------------------------------------------- #
class _OwnLaunchFrame(BashFrame):
    """A bash frame with its own launch line: it ignores the arguments, and records the call."""

    calls: ClassVar[list[tuple[str, tuple[str, ...], dict[str, str]]]] = []

    @override
    def launch_line(self, *, launch, args, env):
        type(self).calls.append((launch, tuple(args), dict(env)))
        return launch


class _ArgShell(AppShell):
    launch = "mysql"
    prompt = re.compile(r"mysql> \Z")
    quit_cmd = "quit"
    args = ("--batch",)


@pytest.mark.asyncio
async def test_a_custom_frame_s_launch_line_is_used():
    _OwnLaunchFrame.calls = []
    session, inner = (await app_session(command_frame=_OwnLaunchFrame()))[:2]
    async with _ArgShell(session, args=["a b"], env={"A": "1"}):
        pass
    assert _OwnLaunchFrame.calls == [("mysql", ("--batch", "a b"), {"A": "1"})]
    assert len(_launch_writes(_writes(inner))) == 1


@pytest.mark.asyncio
async def test_the_shared_refusals_run_before_a_custom_frame_s_launch_line():
    _OwnLaunchFrame.calls = []
    session, inner = (await app_session(command_frame=_OwnLaunchFrame()))[:2]
    before = list(_writes(inner))
    with pytest.raises(ValueError, match="not a shell variable name"):
        async with _ArgShell(session, env={"1X": "v"}):
            pytest.fail("the body must not run")
    assert _OwnLaunchFrame.calls == []
    assert _writes(inner) == before
    assert inner._app_shell is None
