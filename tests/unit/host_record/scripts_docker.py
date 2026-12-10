"""Recognisers: ``docker`` lines typed on a container's parent, and a container channel's
opening command.

A container is reached through its parent: a one-shot ``docker exec -i``
line on one of the parent's shells (``exec``), or a channel of the parent's
ssh connection opened with ``docker exec -it ... sh`` in place of the login
shell (``run``, a named session), or with ``docker exec -it ... /bin/sh``
(``login``). Either way the command inside runs on the
same shell model as a host's, over the container's own world (its accounts,
files and tools), as the user ``docker exec`` chose: ``-u``, else the
image's ``USER``. Who it ran as is read back from that model.

The container's facts are the parent world's :attr:`~._world.World.containers`,
keyed by id; each must carry ``running``, ``workdir`` and ``inside`` (the
container's own world).

Sources, checked with Docker 29.1.3 (client and daemon) on an ``alpine:3.20``
container, ``docker exec`` with and without ``-u``, ``-i`` and ``-it``:

* no ``-u``: the image's ``USER``; the working directory is the image's
  ``WORKDIR`` (``/`` when unset); the umask ``0022``; ``HOME`` is the
  user's home from the container's passwd, and ``USER``, ``LOGNAME`` and
  ``SHELL`` are unset (observed: ``HOME=/root USER= LOGNAME= SHELL=``).
* ``-u <user>`` the container does not have: :data:`NO_SUCH_USER`, status 1,
  and with ``-it`` the same words before the channel ends (observed).
* a container that is not running: :data:`NOT_RUNNING`, status 1 (observed;
  the daemon names the container's full id, which is the world's id here).
* an id the daemon does not know: :data:`NO_SUCH_CONTAINER`, status 1 (observed).
* no ``docker`` on the parent: the core's ``_shell.not_found``, worded by
  the shell that reads the line as it reads it: a framed line by the
  session's shell; a channel's opening command by ``<login shell> -c``
  (sshd), so bash says ``bash: line 1: docker: command not found``; 127.
* ``-t`` (answer not verified, read from the Docker CLI reference): docker
  gives the exec'd process a terminal and sets ``TERM`` in its environment;
  the model renders neither (no echo, no CR/LF mapping, no ``TERM``), as for
  every terminal in the core model. ``docker exec -it`` whose own input is
  not a terminal prints ``the input device is not a TTY`` and exits 1
  (observed); the model faults on a ``-it`` line on a channel with no
  terminal instead of answering it.

An application an ``AppShell`` launches inside the container is started by
the core shell model from the container's ``World.programs``; nothing here.
"""

import shlex
from typing import Any

from ._record import register_steps
from ._shell import ACCOUNT_NAME, Script, Shell, has_tool, not_found, register_scripts
from ._world import AFTER_FIRST_LINE, World

NO_SUCH_USER = (
    "Error response from daemon: unable to find user {user}: no matching entries in passwd file"
)
NOT_RUNNING = "Error response from daemon: container {id} is not running"
NO_SUCH_CONTAINER = "Error response from daemon: No such container: {id}"
DAEMON_REFUSED = 1
"""``docker exec``'s status when the daemon refuses it (observed)."""

EXEC_AS = "docker exec -i -u {user} {cid} sh -c 'exec 2>&1; {cmd}'"
EXEC = "docker exec -i {cid} sh -c 'exec 2>&1; {cmd}'"
"""``DockerContainerHost._docker_exec``: a one-shot command, stderr joined to stdout."""
SHELL_AS = "docker exec -it -e TERM=dumb -u {user} {cid} sh"
SHELL = "docker exec -it -e TERM=dumb {cid} sh"
"""``_DockerSshSession.open_transport``: a channel's opening command."""
LOGIN_AS = "docker exec -it -u {user} {cid} /bin/sh"
LOGIN = "docker exec -it {cid} /bin/sh"
"""``DockerContainerHost.run_login``: the ssh process's command for ``login``.

Answered as a session's channel is (:func:`_channel`)."""

ID_SHAPE = r"[0-9a-f]{64}"
"""A container's full id, as ``docker compose ps -q`` gives it and otto types it."""
HOLES = {"cid": ID_SHAPE}
"""What the holes of :data:`EXEC`, :data:`SHELL` and :data:`LOGIN` must match."""
USER_HOLES = {"cid": ID_SHAPE, "user": ACCOUNT_NAME}
"""What the holes of :data:`EXEC_AS`, :data:`SHELL_AS` and :data:`LOGIN_AS` must match."""


def _container(shell: Shell, cid: str) -> Any:
    """The parent world's facts of container *cid*; ``None`` when the daemon has none."""
    facts = shell.world.containers.get(cid)
    if facts is None:
        return None
    if facts.inside is None:
        raise shell.fault(f"the world's container {cid!r} states no world inside it")
    return facts


def _refused(shell: Shell, why: str, said: str) -> tuple[str, int]:
    shell.recorder.step("docker-refused", channel=shell.channel, why=why)
    return f"{said}\n", DAEMON_REFUSED


def _admit(shell: Shell, cid: str, user: str | None) -> tuple[Any, str] | tuple[str, int]:
    """The container and the user ``docker exec`` runs as, or the refusal it prints."""
    if not has_tool(shell, "docker"):
        said, status = not_found(shell, "docker")
        shell.recorder.step("docker-refused", channel=shell.channel, why="no docker", said=said)
        return said, status
    facts = _container(shell, cid)
    if facts is None:
        return _refused(shell, "no such container", NO_SUCH_CONTAINER.format(id=cid))
    if not facts.running:
        return _refused(shell, "not running", NOT_RUNNING.format(id=facts.id))
    who = user if user is not None else facts.image_user
    if who not in facts.inside.accounts:
        return _refused(shell, "no such user", NO_SUCH_USER.format(user=who))
    return facts, who


def as_docker_starts(shell: Shell, world: World, user: str, workdir: str) -> None:
    """Make *shell* the process ``docker exec`` starts in *world*: as *user*, at *workdir*."""
    shell.world = world
    shell.user = user
    shell.stack.clear()
    shell.cwd = workdir
    shell.umask = 0o022
    shell.env = {"HOME": world.accounts[user].home}


def _unquoted(shell: Shell, cmd: str) -> str:
    """The command inside ``sh -c '...'``, as ``shlex.quote`` placed it there."""
    body = cmd.replace("'\"'\"'", "'")
    if shlex.quote(f"exec 2>&1; {body}") != f"'exec 2>&1; {cmd}'":
        raise shell.fault(f"not one shlex-quoted word: {cmd!r}")
    return body


def _exec(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    from .scripts_elevation import run_inner

    user = holes.get("user")
    body = _unquoted(shell, holes["cmd"])
    admitted = _admit(shell, holes["cid"], user)
    if isinstance(admitted[1], int):
        return admitted  # type: ignore[return-value]
    facts, who = admitted
    inner = Shell(
        facts.inside,
        shell.recorder,
        shell.ledger,
        user=who,
        channel=f"{shell.channel}.{facts.service}",
    )
    as_docker_starts(inner, facts.inside, who, facts.workdir)
    ran_as = {"user": inner.user, "cwd": inner.cwd, "umask": inner.umask, "env": dict(inner.env)}
    # The product types ``sh -c``: ``sh`` reads the body, not the account's passwd shell.
    with inner.read_by("sh"):
        output, status = run_inner(inner, body)
    shell.recorder.ran.append({"command": body, **ran_as, "output": output, "status": status})
    return output, status


def _refuse_channel(shell: Shell, said: str, status: int, arrives: str) -> None:
    """``docker exec -it`` refused: the daemon's words, then the channel ends from the far side.

    It ends as the program the channel was opened with exits, with that
    program's *status* (``channel-exit``): docker's 1 for the daemon's refusals
    (observed), the shell's 127 for no ``docker``. Whether the words arrive
    before or after otto's first typed line is the container's world fact
    (``Container.refusal_arrives``): the two race on a real network. Answer not
    verified: the order was not observed, only the words and statuses.
    """

    def ended(_line: str = "") -> None:
        shell.print(said)
        shell.program_exited(status)

    if arrives == AFTER_FIRST_LINE:
        shell.take_next_line(ended)
    else:
        ended()


def _channel(shell: Shell, holes: dict[str, str]) -> tuple[str, int]:
    """A channel opened with ``docker exec -it``: its shell becomes the container's.

    A ``-it`` line on a channel with no terminal faults: docker would refuse it
    (``the input device is not a TTY``), and the model does not answer as if
    it had one.
    """
    if not shell.terminal:
        raise shell.fault("docker exec -it on a channel with no terminal")
    user = holes.get("user")
    admitted = _admit(shell, holes["cid"], user)
    if isinstance(admitted[1], int):
        said, status = admitted
        facts = shell.world.containers.get(holes["cid"])
        if facts is None:
            raise shell.fault(f"a channel to a container the world lacks: {holes['cid']!r}")
        _refuse_channel(shell, str(said), int(status), facts.refusal_arrives)
        return admitted  # type: ignore[return-value]
    facts, who = admitted
    as_docker_starts(shell, facts.inside, who, facts.workdir)
    shell.recorder.step("docker-shell", channel=shell.channel, **{"as": who})
    # Every channel script is ``-it ... sh`` or ``-it ... /bin/sh``: docker execs an
    # interactive sh on the terminal, which prints its own prompt. The ``-i`` lines
    # (exec) run ``sh -c``, which reads no lines and prints no prompt.
    shell.exec_interactive("sh")
    return "", 0


def register() -> None:
    """Add the docker recognisers and their steps; programs are the core shell model's."""

    register_steps("docker-exec", "docker-refused", "docker-shell")
    register_scripts(
        Script("docker-exec", EXEC_AS, _exec, holes=USER_HOLES),
        Script("docker-exec", EXEC, _exec, holes=HOLES),
        Script("docker-exec", SHELL_AS, _channel, holes=USER_HOLES),
        Script("docker-exec", SHELL, _channel, holes=HOLES),
        Script("docker-exec", LOGIN_AS, _channel, holes=USER_HOLES),
        Script("docker-exec", LOGIN, _channel, holes=HOLES),
    )
