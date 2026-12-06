"""A caller's expect that matches inside otto's marker lines, on a real local shell (no bed).

Every command is framed by a BEGIN line and an END record that hold the
session's id and the fixed words ``BEGIN`` and ``END``. An unescaped
``[y/N]`` is a character class that matches the ``N`` of both: the read must
still find the markers, and answer the question the command asks, exactly as
the escaped pattern does.
"""

import pytest

from otto.host.session import LocalSession

pytestmark = pytest.mark.hostless

_ASKS = "printf 'sure? [y/N] '; read x; echo got-$x"


async def _asked(terminal: bool, pattern: str):
    s = LocalSession(terminal=terminal)
    try:
        return await s.run_cmd(cmd=_ASKS, expects=[(pattern, "y\n")], timeout=30.0)
    finally:
        await s.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", [False, True], ids=["pipe", "terminal"])
async def test_an_unescaped_question_pattern_reads_the_command_as_the_escaped_one_does(terminal):
    escaped = await _asked(terminal, r"\[y/N\]")
    unescaped = await _asked(terminal, "[y/N]")
    assert not escaped.timed_out
    assert "got-y" in escaped.output
    assert not unescaped.timed_out
    assert unescaped.output == escaped.output
    assert unescaped.retcode == escaped.retcode == 0
