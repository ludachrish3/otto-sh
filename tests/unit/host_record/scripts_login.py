"""Recognisers for the ``login`` bridge: the hand-back of a terminal's echo, and ``false``.

A bridge with a session-setup hook (``interact._run_session_setup_on_bridge``)
types its session's restore line (``ShellSession._restore_line``) after the
proxy hops and again after the hook, so the person is not handed a terminal
with echo off. On a bash-family frame that line is
``BashFrame.restore_interactive()``: ``2>/dev/null stty echo || :``. The text is
taken from the product, never restated.

Only the hooked bridge types it: without a hook the bridge replays its hops
over ``_BridgeProxyIO`` and types no restore line (``interact._replay_proxy_hops``).

Sources: ``man stty`` (GNU coreutils): ``[-]echo`` "echo input characters";
``stty`` prints nothing when it sets a mode. The bridge's channel is a
terminal (``run_ssh_login`` opens it with ``request_pty="force"``; telnet and
console lines are terminals), so ``stty echo`` succeeds: no output, status 0.
Observed on this machine: under ``script -qc`` (a pty) the line prints nothing
and ``$?`` is 0; with no terminal (``</dev/null``) ``stty`` writes
``stty: 'standard input': Inappropriate ioctl for device`` to stderr, status 1,
which ``2>/dev/null`` discards and ``|| :`` turns into 0. Both cases answer
the same: no output, status 0. The model does not track echo, so nothing
else changes.
"""

from ._record import register_steps
from ._shell import Script, Shell, register_scripts


def _restore_echo(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    return "", 0


def _false(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    """``false``: man false(1), "do nothing, unsuccessfully": no output, status 1 (observed:
    ``false; echo $?`` prints ``1``). A line a person types to leave a failing status."""
    return "", 1


def register() -> None:
    """Add the bridge's restore line and its step."""
    from otto.host.command_frame import BashFrame

    register_steps("terminal-restored")
    register_scripts(
        Script("terminal-restored", BashFrame().restore_interactive(), _restore_echo),
        Script("ran", "false", _false),
    )
