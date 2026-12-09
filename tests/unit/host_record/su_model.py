"""One model of ``su``, and the reading of a wrapped command, for every ``su`` text otto types.

:func:`su` decides what ``su`` does from the caller, the target, the
options (``-``, ``-s <shell>``, ``-c <command>``) and the world; each
recogniser in :data:`SU_SCRIPTS` is a thin text over it with declared holes.

Its own module, imported by ``scripts_core`` (which registers
:data:`SU_SCRIPTS` where its plain ``su`` used to be) and by
``scripts_elevation`` (whose ``sudo`` runs its argv through
:func:`run_inner` and :func:`as_user`): it imports only the shell model,
so neither recogniser module imports the other.

Sources: ``man su`` (util-linux 2.39) and ``strings`` on ``/bin/su`` and
``/usr/sbin/nologin`` on the dev VM. Every answer not found there is marked
"answer not verified".
"""

import posixpath
import shlex

from ._shell import (
    ACCOUNT_NAME,
    Script,
    Shell,
    has_tool,
    login_env,
    not_found,
    pattern_of,
    recognise,
)

SU_PROMPT = "Password: "
"""The prompt ``su`` asks the caller at. Answer not verified: PAM's wording, not su's own."""

AUTHENTICATION_FAILURE = "su: Authentication failure"
"""After a wrong password, exit 1. Answer not verified: PAM's ``pam_strerror`` text."""

NO_SUCH_USER = (
    "su: user {user} does not exist or the user entry does not contain all the required fields"
)
"""``strings /bin/su``: ``user %s does not exist or the user entry …`` (exit 1, man su EXIT
STATUS). Answer not verified: the ``su: `` prefix (su's warning format)."""

NOT_AVAILABLE = "This account is currently not available."
"""``strings /usr/sbin/nologin``. Its exit status 1: answer not verified (man nologin says
"exits non-zero")."""

NOLOGIN = "/usr/sbin/nologin"
"""The login shell that refuses every session; not in /etc/shells, so restricted."""

LISTED_SHELLS = frozenset({"/bin/sh", "/usr/bin/sh", "/bin/bash", "/usr/bin/bash", "/bin/rbash"})
"""The model's stand-in for the host's /etc/shells: the shells the worlds use, each read
from the dev VM's ``/etc/shells`` (Ubuntu 24.04). The world states no /etc/shells of its
own. Listed is not run: ``/bin/rbash`` is listed, so ``-s`` is honoured for its users, but
the model does not run it (:data:`RUN_SHELLS`) and a switch that would faults."""

RUN_SHELLS = frozenset({"/bin/sh", "/usr/bin/sh", "/bin/bash", "/usr/bin/bash"})
"""The shells the model runs after a switch: the unrestricted ones."""


def account_shell_refusal(shell: Shell, target: str, runs: str) -> tuple[str, int] | None:
    """How *target*'s session starts when it runs *runs*: the one rule for sshd, a line's
    login, su and ``sudo -i`` (each authenticates its own way first).

    ``None``: the model runs that shell. ``nologin`` refuses the session: its message and
    exit 1, recorded as ``switch-refused``. Any other shell faults (:func:`modelled_shell`).
    """
    modelled_shell(shell, target, runs)
    if runs == NOLOGIN:
        shell.recorder.step("switch-refused", channel=shell.channel, to=target, why="nologin shell")
        return f"{NOT_AVAILABLE}\n", 1
    return None


def modelled_shell(shell: Shell, target: str, runs: str) -> None:
    """Fault unless *runs* is a shell the model runs or ``nologin``."""
    if runs != NOLOGIN and runs not in RUN_SHELLS:
        raise shell.fault(f"a session as {target} runs {runs}, which the model does not run")


EOF_PREFIX = "exec </dev/null; "
"""What otto puts ahead of an exec's command so it reads end of file."""

SH_C = "sh -c {script}"
"""``sh -c`` and one quoted word: read only inside a wrapper, never registered for a typed line."""


def su(
    shell: Shell,
    target: str,
    *,
    login: bool,
    shell_path: str | None = None,
    command: str | None = None,
    stdin: str = "terminal",
    framed: bool,
) -> tuple[str, int]:
    """``su [-] [-s SHELL] TARGET [-c COMMAND]`` typed by the shell's current user.

    - The tool: without ``su`` among the world's tools, the shell's not-found answer.
    - The target: one the host lacks is refused (:data:`NO_SUCH_USER`).
    - Who is asked: root is not; anyone else is asked for the *target*'s
      password, unless the world says ``su`` does not ask. A wrong one is
      :data:`AUTHENTICATION_FAILURE`, exit 1, and nothing changes.
    - The shell it runs (man su, ``--shell``): *shell_path* (``-s``), else the
      target's passwd shell. "If the target user has a restricted shell
      (i.e., not listed in /etc/shells), the --shell option ... [is] ignored
      unless the calling user is root." Listed shells are
      :data:`LISTED_SHELLS`. Running ``nologin`` refuses
      (:data:`NOT_AVAILABLE`, exit 1); any shell not in :data:`RUN_SHELLS`
      (``rbash`` among them) is not modelled and faults.
    - The result is the shell model's ``push``: *login* (``-``) gives the
      target's home as working directory, umask 022 and the target's login
      environment (``HOME``, ``USER``, ``LOGNAME``, ``SHELL`` only);
      without it the caller's working directory and umask stay and the
      environment is ``push``'s non-login one. Not modelled: a login
      switch keeps ``TERM`` and resets ``PATH`` (man su, ``--login``); the
      model's environment has neither.
    - Without *command* the switch stays (a nested shell ``exit`` leaves);
      with it, *command* runs as the target through the recognisers and the
      caller is back after.

    *framed*: the line was typed inside a command frame (an answer after a
    prompt is the command's output and status) or as a raw line (an answer
    after a prompt is printed). Without a prompt the answer is returned
    either way, and the shell prints a raw line's.
    *stdin* is what *command* reads: ``"terminal"`` or ``"eof"``.

    Exit 1 for su's own refusals: man su(1), EXIT STATUS ("1: generic error
    before executing the requested command").
    """
    world = shell.world
    if not has_tool(shell, "su"):
        return not_found(shell, "su")
    account = world.accounts.get(target)
    if account is None:
        shell.recorder.step("switch-refused", channel=shell.channel, to=target, why="no such user")
        return f"{NO_SUCH_USER.format(user=target)}\n", 1
    runs = (
        shell_path
        if shell_path is not None and (shell.user == "root" or account.shell in LISTED_SHELLS)
        else account.shell
    )
    modelled_shell(shell, target, runs)

    def run(asked: bool) -> tuple[str, int]:
        refused = account_shell_refusal(shell, target, runs)
        if refused is not None:
            return refused
        if command is None:
            shell.push(target, login=login, shell_path=runs)
            shell.recorder.step("switched", channel=shell.channel, to=target, asked=asked)
            return "", 0
        shell.recorder.step("switched", channel=shell.channel, to=target, form="su -c", stdin=stdin)
        return as_user(
            shell,
            target,
            command,
            login=login,
            read_by=posixpath.basename(runs),
            shell_path=runs,
        )

    if shell.user == "root" or not world.su_asks:
        return run(asked=False)

    def answer(password: str) -> None:
        credential = shell.recorder.credential_of(password)
        shell.recorder.step("prompt-answered", channel=shell.channel, credential=credential)
        if world.accepts(target, "su", password):
            out, status = run(asked=True)
        else:
            shell.recorder.step("switch-refused", channel=shell.channel, to=target, why="password")
            out, status = f"{AUTHENTICATION_FAILURE}\n", 1
        if framed:
            entry = shell.open_entry()
            entry["output"], entry["status"] = out, status
        elif out:
            shell.print(out)

    shell.ask(SU_PROMPT, answer)
    return "", 1 if command is not None else 0


# --- reading a wrapped command ---


WRAPPERS: set[object] = set()
"""Every recogniser's ``apply`` that runs a command it was handed through :func:`run_inner`."""


def wraps_command(apply):
    """Mark *apply* as one that hands its ``{cmd}`` or ``{eof}`` hole to :func:`run_inner`."""
    WRAPPERS.add(apply)
    return apply


def run_inner(shell: Shell, text: str) -> tuple[str, int]:
    """Run *text* as the shell's current user, through the recognisers; unknown text faults.

    ``sh -c <one word>`` that no recogniser knows whole runs its word; a
    typed ``sh -c`` line is never answered here, so another module's
    recogniser of a whole ``sh -c`` script is never pre-empted.
    """
    found = recognise(text)
    if found is None:
        words = _sh_c_words(text)
        if words is None:
            raise shell.fault(f"no recogniser for the wrapped command {text!r}")
        shell.recorder.step("ran", channel=shell.channel, command=text, **{"as": shell.user})
        with shell.read_by("sh"):
            return run_inner(shell, words)
    script, holes = found
    shell.recorder.step(script.step, channel=shell.channel, command=text, **{"as": shell.user})
    output, status = script.apply(shell, holes)
    if shell.pending is not None:
        raise shell.fault(f"the wrapped command {text!r} asked for input")
    return output, status


def as_user(
    shell: Shell,
    user: str,
    text: str,
    *,
    login: bool,
    sudo_user: str | None = None,
    read_by: str | None = None,
    shell_path: str | None = None,
):
    """Run *text* as *user* in a nested shell that ends when it does.

    With *sudo_user*, the environment is sudo's: the target's ``HOME``,
    ``USER``, ``LOGNAME`` and ``SHELL``, and ``SUDO_USER`` the caller; the
    working directory and umask stay the caller's. *read_by* is the shell
    that reads *text*, started ``-c`` (su runs the target's shell, or ``-s``'s,
    with ``-c``); ``None``: no shell reads it (sudo runs an argv itself).
    *shell_path* is the nested shell (``Shell.push``).
    """
    shell.push(user, login=login, shell_path=shell_path)
    if sudo_user is not None:
        shell.env = {**login_env(shell.world, user), "SUDO_USER": sudo_user}
    try:
        if read_by is None:
            return run_inner(shell, text)
        with shell.read_by(read_by):
            return run_inner(shell, text)
    finally:
        shell.pop()


def word(shell: Shell, quoted: str) -> str:
    """One shell word, unquoted; anything but exactly one word faults."""
    words = shlex.split(quoted)
    if len(words) != 1:
        raise shell.fault(f"expected one quoted word, got {quoted!r}")
    return words[0]


def inner(shell: Shell, holes: dict[str, str]) -> tuple[str, str]:
    """The script a wrapper runs, and its stdin, from the shape it was recognised by.

    Each wrapper is registered twice: once with ``{cmd}`` (one quoted word,
    stdin the terminal) and once with ``'exec </dev/null; {eof}'`` (the
    rest of that word, stdin at end of file).
    """
    if "eof" in holes:
        whole = word(shell, f"'{EOF_PREFIX}{holes['eof']}'")
        return whole[len(EOF_PREFIX) :], "eof"
    return word(shell, holes["cmd"]), "terminal"


def _sh_c_words(text: str) -> str | None:
    """The script of :data:`SH_C` when *text* is that whole text and its hole one quoted word."""
    match = pattern_of(SH_C).fullmatch(text)
    if match is None:
        return None
    quoted = match.group("script")
    try:
        words = shlex.split(quoted)
    except ValueError:
        return None
    if len(words) != 1 or shlex.quote(words[0]) != quoted:
        return None
    return words[0]


# --- the su texts ---


def _su_login(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    return su(shell, holes["user"], login=True, framed=False)


def _su_plain(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    return su(shell, holes["user"], login=False, framed=False)


def _su_root(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    return su(shell, "root", login=False, framed=False)


def _su_root_login(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    return su(shell, "root", login=True, framed=False)


@wraps_command
def _su_c(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    command, stdin = inner(shell, holes)
    return su(shell, "root", login=False, command=command, stdin=stdin, framed=True)


@wraps_command
def _su_s(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    """``su -s /bin/sh <user> -c <cmd>``, as root's transfer helper types it."""
    command = word(shell, holes["cmd"])
    return su(shell, holes["user"], login=False, shell_path="/bin/sh", command=command, framed=True)


_FD = "<&3 3<&- "
_EOF = f"'{EOF_PREFIX}{{eof}}'"
_USER = {"user": ACCOUNT_NAME}

SU_SCRIPTS = (
    Script("typed", "su - {user}", _su_login, holes=_USER),
    Script("typed", f"{_FD}su -c {_EOF}", _su_c),
    Script("typed", f"{_FD}su -c {{cmd}}", _su_c),
    Script("typed", "su -s /bin/sh {user} -c {cmd}", _su_s, holes=_USER),
    Script("typed", f"su -c {_EOF}", _su_c),
    Script("typed", "su -c {cmd}", _su_c),
    Script("typed", "su", _su_root),
    Script("typed", "su -", _su_root_login),
    Script("typed", "su {user}", _su_plain, holes=_USER),
)
"""Every ``su`` text otto types, each a thin text over :func:`su`."""
