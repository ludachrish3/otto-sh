"""Where a wrapped password becomes the text a transport writes.

Traceback locals stay on in the CLI and the logs, so a password otto holds as
a plain string in any frame is printed when that frame is on a failing stack.
otto therefore carries a password as a pydantic ``SecretStr`` down to the
transport, and the transport's write unwraps it inside the call expression:
``process.stdin.write(reveal(data).encode())``. The raw value then lives only
in the library's own frame, never in an otto local, parameter or attribute.

These helpers are that unwrap, decided once. Each takes the wrapped value and
returns the raw text as its result, so its own frame holds only the wrapper.

When a password is typed at a prompt otto matched is decided here too
(:func:`settle_before_password`).
"""

import asyncio
import re

from pydantic import SecretBytes, SecretStr

__all__ = ["reveal", "reveal_bytes", "scrubbed", "settle_before_password", "shown"]

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
"""A C0 control character, ESC included, or DEL."""

# MEASURED. BusyBox 1.21.1 `su -c true` as a non-root login on a bed guest,
# eight sessions at once, four busy loops on the guest and four more guests
# working beside it (issue #1898, labq tickets 197 and 199): answered at once,
# 9 passwords in 1280 were discarded; after 0.02 s, 0.05 s and 0.1 s, none in
# 1280 each. The value is two and a half times the shortest wait that lost
# nothing. It is paid once for each password otto types at a matched prompt,
# so it is not larger: 0.3 s added a third to the time the whole host record
# waits.
_PASSWORD_PROMPT_SETTLE = 0.05
"""Seconds otto waits between reading a matched password prompt and typing the answer."""


async def settle_before_password() -> None:
    """Wait out the input flush that may follow a password prompt otto did not choose.

    THE ONE answer to "when is a password typed at a prompt that was matched".
    Every such answer waits here first: a login's (``TelnetClient.login``,
    ``ConsoleClient``'s), a switch's (``login_proxy._resync_shell``) and an
    elevated command's ``su`` (``CredentialExpect.settles``, typed by
    ``ShellSession._answer_expect``).

    BusyBox 1.21 and 1.22 ``su`` and ``login`` print the prompt and only then
    discard pending terminal input (``bb_askpass.c``: prompt, ``tcflush``,
    echo off, read; 1.23 and later flush first). A password typed the instant
    the prompt is read can so arrive ahead of the flush and be thrown away,
    and the program then waits for a password nobody will type: an elevated
    command hangs to its timeout, a switch has its first probe read as the
    password and fails as another user, and a login exits on what follows.
    It needs the program to lose the processor between its prompt and its
    flush for longer than the answer takes to arrive, which a busy host does.

    It is not a retry: a discarded password leaves nothing to detect but
    silence, which a slow ``su`` and a quiet command also are, and typing the
    password again into either would type it into a shell. ``sudo``'s prompt
    is otto's own and ``sudo`` sets the terminal before it prompts, so its
    answer does not wait.
    """
    await asyncio.sleep(_PASSWORD_PROMPT_SETTLE)


def reveal(text: str | SecretStr | None, newline: str = "\n") -> str:
    r"""Return what writing *text* puts on the wire.

    A ``str`` is written as it is. A ``SecretStr`` is an answer to a prompt:
    its value followed by *newline* (``"\r"`` on a telnet line), so a caller
    hands over the cred's own ``SecretStr`` rather than wrapping a formatted
    string, which would wrap the mask instead of the password. ``None``, a
    cred with no password, answers the prompt with an empty line.

    Call it only inside the transport's write expression.
    """
    if text is None:
        return newline
    if isinstance(text, SecretStr):
        return text.get_secret_value() + newline
    return text


def reveal_bytes(data: bytes | SecretBytes) -> bytes:
    """Return the raw bytes of *data*; call it only inside the transport's write expression."""
    if isinstance(data, SecretBytes):
        return data.get_secret_value()
    return data


def shown(text: str | SecretStr) -> str:
    """Return *text* as a log line may show it: a ``SecretStr`` as its mask."""
    return text if isinstance(text, str) else str(text)


def scrubbed(text: str, password: SecretStr | None) -> str:
    """Return *text* with *password* shown as ``***``, for a message or log line that quotes it.

    A line the far side printed after a password was typed may echo it (a
    getty or serial app that leaves echo on, a ``su`` that echoes what it then
    rejects). ``""`` when *password* holds a C0 control character, ESC or DEL:
    ANSI stripping can cut such a password before the scrub sees it, and a tty
    echoes such a character as ``^X``, so the scrub cannot be proven and the
    line shows nothing.
    """
    if password and _CONTROL_RE.search(password.get_secret_value()):
        return ""
    if password:
        return text.replace(password.get_secret_value(), "***")
    return text
