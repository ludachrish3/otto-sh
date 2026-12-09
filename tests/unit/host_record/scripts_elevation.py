"""Recognisers for ``sudo`` in both forms, and the baseline command; ``su`` is ``su_model``'s.

``su -`` gives the target's home, working directory and login environment;
plain ``su`` keeps the caller's. ``sudo`` sets ``SUDO_USER``. Who may
``sudo``, whether it asks, which form its sudoers admits and whether ``su``
asks are the world's facts; the model states the effect from them and never
copies it from otto.

A script that wraps another (``su -c``, ``sudo -S``, ``sh -c``) runs the
inner text through the same recognisers, as the user it reaches, and
restores the caller after.

A limit: a wrong password ends ``sudo`` here at the first try, where real ``sudo``
asks again (``passwd_tries``); rows that type a wrong password at sudo on a live
channel exist (``run``/``exec`` with ``sudo`` and ``user=`` on local, unix-telnet and
unix-console, and two unix-ssh variants), so those rows show one try, not three.
"""

import posixpath
import weakref
from collections.abc import Callable
from dataclasses import replace
from functools import partial

from otto.host.command_frame import SESSION_SHELL
from otto.host.privilege import SUDO_PROMPT_SHAPE

from ._record import register_steps
from ._shell import (
    ACCOUNT_NAME,
    Script,
    Shell,
    handed_tool_missing,
    has_tool,
    not_found,
    register_scripts,
)
from .su_model import (
    EOF_PREFIX,
    account_shell_refusal,
    as_user,
    inner,
    run_inner,
    wraps_command,
)

# ``run_inner`` and ``as_user`` live in ``su_model``; ``scripts_transfer`` and
# ``scripts_docker`` import them from here.

SUDO_ASKS = "[sudo] password for {user}: "
"""sudo's default ``passprompt``, ``[sudo] password for %p: ``: asked when no prompt is set."""

NOT_IN_SUDOERS = "{user} is not in the sudoers file."
"""``strings`` sudoers.so 1.9.15p5: ``%s is not in the sudoers file.`` (exit 1, man sudo EXIT
VALUE). No ``sudo: `` prefix: answer not verified (the front end adds prefixes; whether it
adds one here is not shown by ``strings``)."""
NOT_ALLOWED = "Sorry, user {user} is not allowed to execute '{command}' as root on box."
"""``strings`` sudoers.so: ``Sorry, user %s is not allowed to execute '%s%s%s%s' as %s%s%s on %s.``

Answer not verified: the host name (the model's host is ``box``) and how sudo spells the command.
"""
PASSWORD_REQUIRED = "sudo: a password is required"
"""``strings`` sudoers.so: ``a password is required`` (``sudo -n`` where a password is needed;
exit 1, man sudo). Answer not verified: the ``sudo: `` prefix (added by the sudo front end)."""
TRY_AGAIN = "Sorry, try again."
"""``strings`` sudoers.so: ``Sorry, try again.``, after each wrong password but the last."""
INCORRECT_ONE = "sudo: 1 incorrect password attempt"
"""``strings`` sudoers.so: ``%u incorrect password attempt`` (singular; ``%u incorrect password
attempts`` is the plural). Real sudo allows three tries; this line is the sequence where
input ends after one wrong answer: ``Sorry, try again.``, then the count of one. Answer not
verified: that sequence, and the ``sudo: `` prefix (added by the sudo front end)."""

NO_PASSWORD = "sudo: no password was provided"
"""What ``sudo -S`` says when its standard input ends before a password: man sudo,
``-S`` ("read the password from the standard input"); the message is in the dev VM's
``/usr/bin/sudo`` (``strings``, sudo 1.9.15p5), followed by :data:`PASSWORD_REQUIRED`
from ``/usr/libexec/sudo/sudoers.so``. Answer not verified: the dev VM's sudo does not ask
(``sudo -k -S true </dev/null`` printed nothing, status 0), so the pair, its order and
the status 1 (man sudo, EXIT VALUE) are not observed."""

COMMAND_NOT_FOUND = "sudo: {tool}: command not found"
"""sudo's answer, exit 1, when the command of an argv it runs is not there: the text
``%s: command not found`` is in the dev VM's ``/usr/libexec/sudo/sudoers.so`` (``strings``,
sudo 1.9.15p5); exit 1 from man sudo, EXIT VALUE ("if the given command cannot be
executed, sudo exits with a value of 1 ... the error string is printed to the standard
error"). Answer not verified: the ``sudo: `` prefix (added by the front end)."""

BASELINE_REST = 'pwd; umask; echo "HOME=$HOME USER=$USER LOGNAME=$LOGNAME SHELL=$SHELL"'
"""The baseline after its first command: where, the umask and the login environment."""

BASELINE = f"id -un; {BASELINE_REST}"
"""The command every command recipe runs (``calls_command.COMMAND``): who, then the rest.

A list, so a ``sudo`` typed in front of it elevates ``id -un`` alone, as a
shell would.
"""

_HELD: "weakref.WeakKeyDictionary[Shell, set[str]]" = weakref.WeakKeyDictionary()
"""The users each channel holds a ``sudo`` timestamp for."""


def _baseline(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    rest, status = _baseline_rest(shell, holes)
    return f"{shell.user}\n{rest}", status


def _baseline_rest(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    env = shell.env
    shell.recorder.step(
        "environment",
        channel=shell.channel,
        **{k: env.get(k) for k in ("HOME", "USER", "LOGNAME", "SHELL", "SUDO_USER")},
    )
    out = (
        f"{shell.cwd}\n{shell.umask:04o}\n"
        f"HOME={env.get('HOME', '')} USER={env.get('USER', '')} "
        f"LOGNAME={env.get('LOGNAME', '')} SHELL={env.get('SHELL', '')}\n"
    )
    return out, 0


# --- sudo ---


def deliver(shell: Shell, framed: bool, out: str, status: int) -> None:
    """What a script that asked prints once answered.

    A framed script's output and status are the command's, printed with its
    end record by the shell; a typed line's output is printed here.
    """
    if framed:
        entry = shell.open_entry()
        entry["output"], entry["status"] = out, status
    elif out:
        shell.print(out)


def _sudo(
    shell: Shell,
    prompt: str,
    then: "Callable[[], tuple[str, int]]",
    *,
    stdin_eof: bool = False,
    framed: bool = True,
    refused_status: int = 1,
    own_input: bool = False,
) -> tuple[str, int]:
    """``sudo -S`` as the shell's user: ask with *prompt* unless held or silent, then *then*.

    As sudo does, the caller is authenticated first and sudoers read after: a
    user not in sudoers is asked for their password, then refused. With
    *stdin_eof* (``sudo -n``) nothing is asked: a password needed is refused
    at once. A wrong password gets sudo's retry line and, no second answer
    coming, its count of incorrect attempts. Every refusal exits
    *refused_status*. ``-S`` reads the password from standard input: when
    that has ended (:attr:`Shell.stdin_at_eof`) sudo prints the prompt and
    :data:`NO_PASSWORD` and is refused, unless *own_input*: the form reads a
    descriptor it names (``<&3``), which otto keeps open. A right password holds a
    timestamp for the user on this channel, as sudo keeps one per terminal.

    Exit 1 on every refusal: man sudo(8), EXIT VALUE ("an authentication
    failure, a configuration/permission problem ... exits with a value of
    1"); ``-n``: man sudo, "will display an error message and exit".

    Answer not verified: that the password is asked before a user not in
    sudoers is refused (man sudoers states no order); that a right password
    holds a timestamp even when sudoers then refuses; that ``-S`` meets end
    of input after one wrong
    answer rather than prompting again.
    """
    world = shell.world
    user = shell.user
    if not has_tool(shell, "sudo"):
        return not_found(shell, "sudo")
    if user == "root":
        return then()
    rule = world.sudoers.get(user)
    allowed = rule is not None and rule.may

    def admitted() -> tuple[str, int]:
        if allowed:
            return then()
        shell.recorder.step("sudo-refused", channel=shell.channel, why="not in sudoers")
        return f"{NOT_IN_SUDOERS.format(user=user)}\n", refused_status

    asks = rule.asks if rule is not None else True
    if not asks or user in _HELD.get(shell, set()):
        return admitted()
    if stdin_eof:
        shell.recorder.step("sudo-refused", channel=shell.channel, why="a password is required")
        return f"{PASSWORD_REQUIRED}\n", refused_status
    if shell.stdin_at_eof and not own_input:
        shell.recorder.step("sudo-refused", channel=shell.channel, why="no password was provided")
        return f"{prompt}{NO_PASSWORD}\n{PASSWORD_REQUIRED}\n", refused_status

    def answer(password: str) -> None:
        credential = shell.recorder.credential_of(password)
        shell.recorder.step("prompt-answered", channel=shell.channel, credential=credential)
        if world.accepts(user, "sudo", password):
            _HELD.setdefault(shell, set()).add(user)
            out, status = admitted()
        else:
            shell.recorder.step("sudo-refused", channel=shell.channel, why="password")
            out, status = f"{TRY_AGAIN}\n{INCORRECT_ONE}\n", refused_status
        deliver(shell, framed, out, status)

    shell.ask(prompt, answer)
    return "", 1


def _shell_allowed(shell: Shell) -> bool:
    rule = shell.world.sudoers.get(shell.user)
    return shell.user == "root" or (rule is not None and rule.form != "validate")


def _as_root(shell: Shell, text: str, *, argv: bool = True, stdin: str = "terminal"):
    """*text* as root by sudo.

    An *argv* tail elevates the first command of a list only, and the rest
    runs as the caller, as a shell would; a script sudo hands a shell runs
    whole. An *argv* is run by sudo itself, no shell between: a command
    that is not there is sudo's :data:`COMMAND_NOT_FOUND`, where a shell
    form (``sudo -S "$SHELL" -c``) runs that shell, which reads *text*
    and answers its own way. An argv's missing command
    (:func:`_shell.handed_tool_missing`) is answered by sudo and nothing
    runs: man sudo, EXIT VALUE ("if the given command cannot be executed,
    sudo exits with a value of 1"). This is reached only from ``then``,
    after authentication and the sudoers check. Answer not verified: that
    order (sudo asks, or refuses by sudoers, before it finds the command
    missing); neither man sudo nor man sudoers states it.
    """
    first, rest = split_list(text) if argv else (text, None)
    tool = first.split(" ", 1)[0]
    if argv and handed_tool_missing(shell, tool):
        shell.recorder.step("sudo-refused", channel=shell.channel, why="command not found")
        out, status = f"{COMMAND_NOT_FOUND.format(tool=tool)}\n", 1
    else:
        reads = None if argv else posixpath.basename(shell.env.get("SHELL", "/bin/sh"))
        shell.recorder.step("elevated", channel=shell.channel, to="root", by="sudo", stdin=stdin)
        out, status = as_user(
            shell, "root", first, login=False, sudo_user=shell.user, read_by=reads
        )
    if rest is None:
        return out, status
    more, status = run_inner(shell, rest)
    return out + more, status


def split_list(text: str) -> tuple[str, str | None]:
    """*text* split at its first ``;`` outside quotes: the first command and the rest."""
    quote = ""
    for index, char in enumerate(text):
        if quote:
            if char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
        elif char == ";":
            return text[:index], text[index + 1 :].lstrip(" ")
    return text, None


@wraps_command
def _sudo_cmd(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    """``SUDO_PROMPT='…' sudo -S <cmd>``: *cmd* is an argv tail, run as root."""
    return _sudo(shell, holes["prompt"], lambda: _as_root(shell, holes["cmd"]))


@wraps_command
def _sudo_shell(shell: Shell, holes: dict[str, str], *, own_input: bool = False) -> tuple[str, int]:
    """The shell form: sudo runs the session's shell with ``-c``."""
    script, stdin = inner(shell, holes)
    given = f"{EOF_PREFIX}{script}" if stdin == "eof" else script

    def then() -> tuple[str, int]:
        if not _shell_allowed(shell):
            shell.recorder.step("sudo-refused", channel=shell.channel, why="the shell")
            command = f"{shell.env.get('SHELL', '/bin/sh')} -c {given}"
            return NOT_ALLOWED.format(user=shell.user, command=command) + "\n", 1
        return _as_root(shell, script, argv=False, stdin=stdin)

    return _sudo(shell, holes["prompt"], then, own_input=own_input)


def _sudo_list_shell(
    shell: Shell, holes: dict[str, str], *, own_input: bool = False
) -> tuple[str, int]:
    """``sudo -l <shell> || if sudo -n -v …``: may the user run the shell, else is one held."""

    def then() -> tuple[str, int]:
        if _shell_allowed(shell):
            return f"{shell.env.get('SHELL', '/bin/sh')}\n", 0
        return "", 100

    return _sudo(shell, holes["prompt"], then, refused_status=101, own_input=own_input)


def _asks(shell: Shell) -> bool:
    rule = shell.world.sudoers.get(shell.user)
    return rule is not None and rule.asks


@wraps_command
def _sudo_validate(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    """The validate form: ``sudo -S -v || exit; exec 3<&-; sudo -n <cmd>``."""

    def then() -> tuple[str, int]:
        return _as_root(shell, holes["cmd"])

    return _sudo(shell, holes["prompt"], then, own_input=True)


@wraps_command
def _sudo_n(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    """``sudo -n <cmd> </dev/null``: run as root only where sudo would not ask."""
    return _sudo(shell, "", lambda: _as_root(shell, holes["cmd"], stdin="eof"), stdin_eof=True)


def _sudo_i(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    """``sudo -i -u <user>``: a login shell as *user*, asked for the caller's own password."""
    target = holes["user"]
    caller = shell.user
    world = shell.world
    if target not in world.accounts:
        return f"sudo: unknown user {target}\n", 1

    def then() -> tuple[str, int]:
        # sudo's login mode runs the target's own shell: the session rule decides it.
        refused = account_shell_refusal(shell, target, world.accounts[target].shell)
        if refused is not None:
            return refused
        shell.push(target, login=True)
        shell.env = {**shell.env, "SUDO_USER": caller}
        shell.recorder.step("switched", channel=shell.channel, to=target, form="sudo -i")
        return "", 0

    return _sudo(shell, SUDO_ASKS.format(user=caller), then, framed=False)


def register() -> None:
    """Add the elevation recognisers and their steps."""
    register_steps("environment", "elevated", "sudo-refused")
    prompt = "SUDO_PROMPT='{prompt}' sudo -S"
    fd = "<&3 3<&- "
    eof = f"'{EOF_PREFIX}{{eof}}'"
    shell_fd = wraps_command(partial(_sudo_shell, own_input=True))
    scripts = (
        Script("ran", BASELINE, _baseline),
        Script("ran", BASELINE_REST, _baseline_rest),
        Script(
            "typed",
            f"{prompt} -l {SESSION_SHELL} || if sudo -n -v </dev/null 2>/dev/null; "
            "then (exit 100); else (exit 101); fi",
            _sudo_list_shell,
        ),
        Script(
            "typed",
            f"{fd}{prompt} -l {SESSION_SHELL} || if sudo -n -v </dev/null 2>/dev/null; "
            "then (exit 100); else (exit 101); fi",
            partial(_sudo_list_shell, own_input=True),
        ),
        Script("typed", f"<&3 {prompt} -v || exit; exec 3<&-; sudo -n {{cmd}}", _sudo_validate),
        Script("typed", f"{fd}{prompt} {SESSION_SHELL} -c {eof}", shell_fd),
        Script("typed", f"{fd}{prompt} {SESSION_SHELL} -c {{cmd}}", shell_fd),
        Script("typed", f"{prompt} {SESSION_SHELL} -c {eof}", _sudo_shell),
        Script("typed", f"{prompt} {SESSION_SHELL} -c {{cmd}}", _sudo_shell),
        Script("typed", "sudo -n {cmd} </dev/null", _sudo_n),
        Script("typed", "sudo -i -u {user}", _sudo_i),
        Script("typed", f"{prompt} {{cmd}}", _sudo_cmd),
    )
    register_scripts(*(replace(s, holes=declared_holes(s.text)) for s in scripts))


def declared_holes(text: str) -> dict[str, str] | None:
    """The holes *text* holds to a shape: an account name, and the product's sudo prompt."""
    shapes = {"user": ACCOUNT_NAME, "prompt": SUDO_PROMPT_SHAPE.pattern}
    holes = {name: shape for name, shape in shapes.items() if f"{{{name}}}" in text}
    return holes or None
