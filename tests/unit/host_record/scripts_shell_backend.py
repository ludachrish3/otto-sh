"""Recognisers for what the shell transfer backend types (``otto.host.transfer.shell``).

The backend moves bytes as text through the login's own shell: a put decodes
``base64`` chunks into a temporary file beside the destination, checks it
(``md5sum``, else its size) and renames it over the destination with ``mv``;
a get sizes the remote file, reads it ``dd`` chunk by ``dd`` chunk through
``base64`` and checks it. Each text below is a copy of the product's, on
purpose (``test_scripts_shell_backend.py`` asserts each equals what the product
types, by driving the product); each is applied to the file model as the user
the shell runs as, every redirection and guard taken in order.

Sources of the answers (observed on this machine, GNU coreutils 9.4, bash 5.2.21,
dash as ``/bin/sh``, unless marked):

* a refused redirection: bash ``-c`` printed ``bash: line 1: <path>: Permission denied``
  (and ``No such file or directory``, ``Is a directory``) with status 1; dash printed
  ``sh: 1: cannot create <path>: Permission denied`` for ``>`` (``Directory
  nonexistent`` for a missing directory, ``Is a directory``) and ``sh: 1: cannot open
  <path>: No such file`` for ``<``, status 2. bash performs a command's
  redirections before it looks the command up, so a missing ``base64`` still leaves
  the file made. bash interactive (no ``line N``) and bash reading its input: answer
  not verified, worded as :func:`_shell.not_found` words them.
* ``stat -c %s -- <path>``: the size; ``stat: cannot statx '<path>': No such file or
  directory`` (or ``Permission denied``), status 1.
* ``md5sum -- <path>``: ``<hex>  <path>``; ``md5sum: <path>: Permission denied`` (or
  ``No such file or directory``), status 1. A name holding a backslash or newline is
  escaped by GNU md5sum: not rendered (no path the product sends here has one).
* ``base64`` (no flag): wraps at 76 columns (observed: 4096 bytes give 54 lines of 76
  and one of 68) and prints nothing for no input. ``base64 -d`` of otto's own
  ``b64encode`` text: the bytes. Invalid input is never sent; it faults.
* ``dd if=<path> ... 2>/dev/null``: a refused or missing input prints nothing (its
  complaint is dropped) and the pipeline's status is ``base64``'s, 0.
* ``mv -- <a> <b>``: a directory at ``<b>`` is moved into (no ``-T``); otherwise as
  :func:`scripts_transfer.mv_onto`. GNU ``mv`` without ``-f`` asks before replacing a
  file the user may not write when its standard input is a terminal (coreutils
  manual, ``mv`` invocation): that question is not modelled and faults.

Not modelled (faults if typed): the ``uuencode`` codec (every world here has
``base64``), ``wc -c < <path>`` sizing with a ``stat`` present (otto picks ``stat``).
"""

import base64
import binascii
import posixpath
import textwrap

from ._files import (
    ROOT,
    WRITE,
    DeniedError,
    Files,
    IsDirectoryError,
    MissingError,
    NotDirectoryError,
)
from ._record import GET, PUT, register_steps
from ._shell import (
    SCRIPT_MODULES,
    SCRIPTS,
    Script,
    Shell,
    has_tool,
    not_found,
    register_scripts,
)
from .scripts_transfer import (
    PATH,
    Result,
    absolute,
    granted,
    mv_onto,
    one_word,
    rm_file,
    stat_or_none,
)

# --- the texts, copied from otto.host.transfer.shell ---

CHUNK_BYTES = 4096
"""``shell._SHELL_CHUNK_BYTES``: a get's ``dd`` block, typed literally in its command."""

PUT_FIRST = "printf %s {data} | base64 {flag} > {temp}"
"""``Base64Codec._chunk_command`` for the first chunk of a put."""
PUT_MORE = "printf %s {data} | base64 {flag} >> {temp}"
"""The same for every later chunk: appended."""
PUT_EMPTY = ": > {temp}"
"""``_put_one``: the temporary file of a source with no bytes."""
SIZE = "stat -c %s -- {path}"
"""``_remote_size`` where the userland sizes with ``stat``."""
CHECKSUM = "md5sum -- {path}"
"""``_verify_integrity`` where the userland has ``md5sum``."""
MOVE = "mv -- {src} {dst}"
"""``_put_one``: the verified temporary file onto the destination."""
REMOVE = "rm -f -- {path}"
"""``_cleanup_temp``: the temporary file of a failed put."""
GET_CHUNK = f"dd {{operand}} bs={CHUNK_BYTES} skip={{k}} count=1 2>/dev/null | base64"
"""``Base64Codec.fetch_chunks``: one block of the source, encoded on the host."""

B64_TEXT = r"[A-Za-z0-9+/]+={0,2}"
"""``base64.b64encode``'s alphabet: what otto puts in a chunk, never empty."""
DECODE_FLAG = r"-d|--decode"
"""``Userland.base64_flag``'s spellings."""
IF_OPERAND = r"if=[A-Za-z0-9_@%+=:,./-]+|'if=[^']*'"
"""``shlex.quote(f"if={src}")``: bare, or single-quoted where the path needs it."""


# --- what the shell says about a redirection it could not make ---


def _bash_reason(exc: BaseException) -> str:
    if isinstance(exc, DeniedError):
        return "Permission denied"
    if isinstance(exc, IsDirectoryError):
        return "Is a directory"
    if isinstance(exc, (MissingError, NotDirectoryError)):
        return "No such file or directory"
    raise TypeError(exc)


def redirect_refused(shell: Shell, path: str, exc: BaseException, *, output: bool) -> Result:
    """What the shell reading the line prints, and its status, when a redirection fails.

    *output*: a ``>``/``>>`` (dash says ``cannot create``) rather than a ``<`` (``cannot
    open``). Worded by the reader as :func:`_shell.not_found` is (see the module's
    sources).
    """
    reader = shell.line_reader()
    if reader.shell == "bash":
        name = "-bash" if reader.login else "bash"
        where = "" if reader.mode == "interactive" else f"line {shell.line_number(reader)}: "
        return f"{name}: {where}{path}: {_bash_reason(exc)}\n", 1
    if reader.shell in ("sh", "dash"):
        if output:
            reason = (
                "Directory nonexistent"
                if isinstance(exc, (MissingError, NotDirectoryError))
                else _bash_reason(exc)
            )
            return f"sh: {shell.line_number(reader)}: cannot create {path}: {reason}\n", 2
        if isinstance(exc, MissingError):
            return f"sh: {shell.line_number(reader)}: cannot open {path}: No such file\n", 2
        return f"sh: {shell.line_number(reader)}: cannot open {path}: {_bash_reason(exc)}\n", 2
    raise shell.fault(f"no redirection wording for the shell {reader.shell!r}")


def open_for_output(shell: Shell, path: str, *, append: bool) -> Result | None:
    """The shell's ``>`` (or ``>>``) of *path* as the user: ``None``, or the refusal.

    Both open ``O_CREAT`` (``>``: ``O_WRONLY|O_CREAT|O_TRUNC``, observed with strace of
    dash; ``>>`` adds ``O_APPEND`` for ``O_TRUNC``), so ``fs.protected_regular`` applies.
    """
    files, who = shell.world.files, shell.who
    try:
        # ``>>`` keeps what is there (O_APPEND needs no read permission: the kernel's view).
        before = (
            _content(files, path) if append and stat_or_none(files, who, path) is not None else b""
        )
        files.write(who, path, before, umask=shell.umask, creat=True)
    except (DeniedError, IsDirectoryError, MissingError, NotDirectoryError) as exc:
        return redirect_refused(shell, path, exc, output=True)
    return None


def stat_reason(exc: BaseException) -> str:
    """The strerror text a refused stat of a path prints, for the file model's error *exc*."""
    if isinstance(exc, DeniedError):
        return "Permission denied"
    if isinstance(exc, NotDirectoryError):
        return "Not a directory"
    return "No such file or directory"


def _content(files: Files, path: str) -> bytes:
    """What a file holds, as the kernel knows it: for a write through an open descriptor."""
    node = files.stat(ROOT, path)
    return node.data if node.kind == "f" else b""


# --- the scripts ---


def _put_chunk(append: bool):
    def apply(shell: Shell, holes: dict[str, str]) -> Result:
        """``printf %s <b64> | base64 -d >[>] <temp>``: the redirection first, then base64."""
        temp = absolute(shell, one_word(shell, holes["temp"]))
        refused = open_for_output(shell, temp, append=append)
        if refused is not None:
            return refused
        if not has_tool(shell, "base64"):
            return not_found(shell, "base64")
        try:
            data = base64.b64decode(holes["data"], validate=True)
        except binascii.Error:
            raise shell.fault(f"base64 -d of text that is not base64: {holes['data']!r}") from None
        files, who = shell.world.files, shell.who
        # The bytes go through the descriptor the redirection opened: no second open.
        files.write(who, temp, _content(files, temp) + data, umask=shell.umask, creat=False)
        return "", 0

    apply.__name__ = "_put_more" if append else "_put_first"
    return apply


def _put_empty(shell: Shell, holes: dict[str, str]) -> Result:
    temp = absolute(shell, one_word(shell, holes["temp"]))
    refused = open_for_output(shell, temp, append=False)
    return refused if refused is not None else ("", 0)


def _size(shell: Shell, holes: dict[str, str]) -> Result:
    """``stat -c %s -- <path>``: the size of what the path names, links followed."""
    path = absolute(shell, one_word(shell, holes["path"]))
    if not has_tool(shell, "stat"):
        return not_found(shell, "stat")
    try:
        node = shell.world.files.stat(shell.who, path)
    except (DeniedError, MissingError, NotDirectoryError) as exc:
        return f"stat: cannot statx '{path}': {stat_reason(exc)}\n", 1
    if node.kind != "f":
        raise shell.fault(f"stat -c %s of {path!r}, no regular file: its size is not modelled")
    return f"{len(node.data)}\n", 0


def _checksum(shell: Shell, holes: dict[str, str]) -> Result:
    """``md5sum -- <path>``: the digest of the bytes the user may read."""
    import hashlib

    typed = one_word(shell, holes["path"])
    path = absolute(shell, typed)
    if not has_tool(shell, "md5sum"):
        return not_found(shell, "md5sum")
    try:
        data = shell.world.files.read(shell.who, path)
    except (DeniedError, MissingError, NotDirectoryError) as exc:
        return f"md5sum: {typed}: {stat_reason(exc)}\n", 1
    except IsDirectoryError:
        return f"md5sum: {typed}: Is a directory\n", 1
    return f"{hashlib.md5(data).hexdigest()}  {typed}\n", 0  # noqa: S324 -- md5sum's own digest


def _move(shell: Shell, holes: dict[str, str]) -> Result:
    """``mv -- <temp> <dst>``: a rename onto *dst*, or into it when it is a directory.

    GNU ``mv`` without ``-f`` would ask only with its stdin a terminal. The product types
    this line through ``exec_own`` with no expect pairs (``unix_host.py:666-669``), so
    ``exec_stdin_eof`` is true (``host.py:308``, read at ``host.py:3253``) and the frame gives
    the command ``</dev/null`` (``command_frame.py:1373``): ``shell.stdin_at_eof`` holds and no
    question is reached. The fault below stays for a path that would ask.
    """
    files, who = shell.world.files, shell.who
    src = absolute(shell, one_word(shell, holes["src"]))
    dst = absolute(shell, one_word(shell, holes["dst"]))
    there = stat_or_none(files, who, dst)
    if there is not None and there.kind == "d":
        dst = posixpath.join(dst, posixpath.basename(src))
        there = stat_or_none(files, who, dst)
    if (
        there is not None
        and not granted(files, who, dst, WRITE)
        and shell.terminal
        and not shell.stdin_at_eof
    ):
        raise shell.fault(f"mv without -f would ask before replacing {dst!r}: not modelled")
    return mv_onto(shell, src, dst)


def _remove(shell: Shell, holes: dict[str, str]) -> Result:
    return rm_file(shell, absolute(shell, one_word(shell, holes["path"])))


def _get_chunk(shell: Shell, holes: dict[str, str]) -> Result:
    """``dd if=<src> bs=4096 skip=<k> count=1 2>/dev/null | base64``: block *k*, encoded."""
    src = absolute(shell, one_word(shell, holes["operand"])[len("if=") :])
    block = b""
    try:
        data = shell.world.files.read(shell.who, src)
        k = int(holes["k"])
        block = data[k * CHUNK_BYTES : (k + 1) * CHUNK_BYTES]
    except (DeniedError, MissingError, NotDirectoryError, IsDirectoryError):
        pass  # dd's complaint goes to /dev/null; base64 encodes nothing
    if not has_tool(shell, "base64"):
        return not_found(shell, "base64")
    encoded = base64.b64encode(block).decode("ascii")
    return "".join(f"{line}\n" for line in textwrap.wrap(encoded, 76)), 0


_TEMP = {"temp": PATH}
_PUT_HOLES = {"data": B64_TEXT, "flag": DECODE_FLAG, "temp": PATH}

STEPS = ("shell-put-chunk", "shell-get-chunk")
"""The codec's chunks, each a carriage step of its own."""

SCRIPTS_SHELL_BACKEND: tuple[Script, ...] = (
    Script("shell-put-chunk", PUT_FIRST, _put_chunk(append=False), _PUT_HOLES, ("temp", PUT)),
    Script("shell-put-chunk", PUT_MORE, _put_chunk(append=True), _PUT_HOLES, ("temp", PUT)),
    Script("shell-put-chunk", PUT_EMPTY, _put_empty, _TEMP, ("temp", PUT)),
    Script("ran", SIZE, _size, {"path": PATH}),
    Script("ran", CHECKSUM, _checksum, {"path": PATH}),
    Script("ran", MOVE, _move, {"src": PATH, "dst": PATH}),
    Script("ran", REMOVE, _remove, {"path": PATH}),
    Script(
        "shell-get-chunk",
        GET_CHUNK,
        _get_chunk,
        {"operand": IF_OPERAND, "k": r"[0-9]+"},
        ("operand", GET),
    ),
)


def register() -> None:
    """Add the shell backend's recognisers and the steps its codec records."""
    register_steps(*STEPS)
    register_scripts(*SCRIPTS_SHELL_BACKEND)


def ensure_registered() -> None:
    """For a test run before this module is listed in ``SCRIPT_MODULES``: register it once."""
    if __name__.rsplit(".", 1)[-1] in SCRIPT_MODULES:
        return
    if not any(script in SCRIPTS for script in SCRIPTS_SHELL_BACKEND):
        register()
