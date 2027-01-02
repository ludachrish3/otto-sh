"""Recognisers for what the nc transfer backend types (``otto.host.transfer.nc``, ``nc_scripts``).

The strategy probe, the port finder's and the listener check's rungs, the
listener a put starts, the sender a get starts, and the two ``stat`` reads.
Each text is a copy of the product's, on purpose; ``test_scripts_nc.py`` drives
the product's own builders (and its transfers) and asserts which recogniser
each typed line hits. Each is answered from the world: whether a tool is there
(``has_tool``), the file model as the shell's user, and the listeners the nc
double holds (``double_nc.current()``).

What a rung's script prints is what otto reads, so that is what is modelled: a
scan prints the first port from its start that no listener holds and none
otto reserved (``ss``/``netstat`` list the host's listening sockets; the
model's host has none in the scan's range but nc's own: the sockets of the
host's daemons, such as sshd's port 22, sit below nc's base port 9000); a count
prints how many listeners hold the port, the larger of its IPv4 and IPv6
counts (an OpenBSD ``nc -l -p`` binds one IPv4 socket: observed, ``ss -tln -4
sport = :P`` listed it and ``-6`` nothing). A missing tool makes the
script print ``OTTO_NC_TOOL_FAILED`` and exit 3, as the script says. The
``/proc/net`` rungs read ``/proc/net/tcp``; the model's file system has no
``/proc``, so a ``cat`` of it fails as for a missing file (answer not verified:
every real Linux host has it; a world reaching that rung would need it). The
python rung prints the port its kernel picked (answer not verified: the model
picks the first free one from 32768, the bottom of Linux's ephemeral range).

The listener's redirections are made by the shell before ``nc`` runs
(``scripts_shell_backend.redirect_refused`` words a refusal); ``2>/dev/null``
then silences nc's own complaints, a missing ``nc`` (127) included.
``timeout --foreground 3600 nc ...`` (the hard cap; its ``$(...)`` asks the host
whether its ``timeout`` has the option) runs ``nc`` as its child: the same
answers (a missing nc: ``timeout`` exits 127, observed with coreutils 9.4,
its complaint dropped).
"""

from ._files import DeniedError, IsDirectoryError, MissingError, NotDirectoryError
from ._shell import SCRIPT_MODULES, SCRIPTS, Script, Shell, has_tool, not_found, register_scripts
from .scripts_shell_backend import open_for_output, redirect_refused, stat_reason
from .scripts_transfer import PATH, Result, absolute, one_word

TOOL_FAILED = "OTTO_NC_TOOL_FAILED"
"""``nc_scripts.TOOL_FAILED``, copied: what a script prints when its tool fails."""

# --- the texts, copied from otto.host.transfer.nc_scripts and nc ---

PRESENCE_PROBE = (
    "port=proc; if command -v ss >/dev/null 2>&1; then port=ss; "
    "elif command -v netstat >/dev/null 2>&1; then port=netstat; "
    "elif command -v python >/dev/null 2>&1 || command -v python3 >/dev/null 2>&1; "
    "then port=python; fi; "
    "listener=proc; if command -v ss >/dev/null 2>&1; then listener=ss; "
    "elif command -v netstat >/dev/null 2>&1; then listener=netstat; fi; "
    'echo "$port $listener"'
)
"""``nc_scripts.presence_probe()``: the rung each ladder takes, the last untested."""

_SCAN = (
    'reserved=" {reserved} "; p={base}; while [ $p -le 65535 ]; do   '
    'case "$reserved" in *" $p "*) p=$((p+1)); continue;; esac;   '
    'case " $used " in *" $p "*) ;; *) echo $p; exit 0;; esac;   p=$((p+1)); done; exit 1;'
)
_LISTED_PORTS = (
    'printf \'%s\\n\' "$out" | { set -f; used=""; while read line; do set -- $line; '
    'used="$used ${4##*:}"; done; '
)
_FAILED = f"|| {{ echo {TOOL_FAILED}; exit 3; }}; "
_PROC = "cat /proc/net/tcp && { [ ! -e /proc/net/tcp6 ] || cat /proc/net/tcp6; }"

SS_PORT = f"( out=$(ss -tln) {_FAILED}{_LISTED_PORTS}{_SCAN} }} ) 2>/dev/null"
NETSTAT_PORT = f"( out=$(netstat -tln) {_FAILED}{_LISTED_PORTS}{_SCAN} }} ) 2>/dev/null"
PROC_PORT = (
    f"( out=$({_PROC}) {_FAILED}"
    'printf \'%s\\n\' "$out" | { set -f; used=""; while read line; do set -- $line; '
    'case $2 in *:*) used="$used $(printf "%d" "0x${2##*:}")";; esac; done; '
    f"{_SCAN} }} ) 2>/dev/null"
)
PYTHON_PORT = (
    "{exe} -c \"import socket; s=socket.socket(); s.bind(('',0)); "
    'print(s.getsockname()[1]); s.close()" 2>/dev/null'
)


def _ss_count(variable: str, hole: str) -> str:
    return (
        f"{variable}=$(printf '%s\\n' \"$out\" | {{ set -f; n=0; while read line; do "
        f"set -- $line; case ${{4##*:}} in {{{hole}}}) n=$((n+1));; esac; done; echo $n; }}); "
    )


_LARGER = "[ $n4 -gt $n6 ] && echo $n4 || echo $n6;"

SS_LISTENER = (
    f"( out=$(ss -tln -4 sport = :{{pa}}) {_FAILED}"
    + _ss_count("n4", "pb")
    + 'out=$(ss -tln -6 sport = :{pc}) || out=""; '
    + _ss_count("n6", "pd")
    + f"{_LARGER} ) 2>/dev/null"
)
_PROC_COUNT = (
    f"out=$({_PROC}) {_FAILED}"
    'printf \'%s\\n\' "$out" | { set -f; n4=0; n6=0; seen=" "; while read line; do '
    "set -- $line; case $4 in 0A) case $2 in *:{hex}) "
    'case "$seen" in *" ${10} "*) ;; *) seen="$seen${10} "; '
    "case $2 in ????????:*) n4=$((n4+1));; *) n6=$((n6+1));; esac;; esac;; esac;; esac; "
    f"done; {_LARGER} }}"
)
PROC_LISTENER = f"( {_PROC_COUNT} ) 2>/dev/null"
NETSTAT_LISTENER = (
    f"( if test -r /proc/net/tcp; then {_PROC_COUNT}; else out=$(netstat -tln) {_FAILED}"
    "printf '%s\\n' \"$out\" | { set -f; n4=0; n6=0; while read line; do set -- $line; "
    "case ${4##*:} in {port}) case ${4%:*} in *:*) n6=$((n6+1));; *) n4=$((n4+1));; esac;; "
    f"esac; done; {_LARGER} }}; fi ) 2>/dev/null"
)

LISTENER_CAP = 3600
"""``nc._NC_LISTENER_HARD_CAP_S``, typed literally in the capped listener."""
LISTENER = "nc -l -p {port} < /dev/null > {dst} 2>/dev/null"
"""``NcFileTransfer._listener_command`` for a put, with no cap (no ``timeout``)."""
LISTENER_CAPPED = (
    "timeout $(timeout --foreground --version >/dev/null 2>&1 && echo --foreground) "
    f"{LISTENER_CAP} {LISTENER}"
)
"""The same under coreutils' ``timeout``."""
LISTENER_CAPPED_T = f"timeout -t {LISTENER_CAP} {LISTENER}"
"""The same under an old BusyBox ``timeout -t``."""
SENDER = "nc {ip} {port} < {src} 2>/dev/null"
"""``_get_files_nc``'s sender on a direct route."""
GET_SIZE = "stat -L -c '%s %F' -- {path}"
"""``nc._NC_GET_STAT_FORMAT`` and the source: its size and its type, links followed."""
PUT_SIZE = "stat -c %s -- {path} 2>/dev/null || echo MISSING"
"""``_verify_nc_dest_size``: the size of what landed, or ``MISSING``."""

PORT = r"[0-9]{1,5}"
RESERVED = r"(?:[0-9]{1,5}(?: [0-9]{1,5})*)?"
"""``_reserved_str()``: the reserved ports, space separated, or nothing."""
HEX_PORT = r"[0-9A-F]{4}"
IP = r"[0-9]{1,3}(?:\.[0-9]{1,3}){3}"
PYTHONS = r"python|python3"


# --- answers from the world ---


def _listeners():
    from .double_nc import current

    return current()


def _presence(shell: Shell, holes: dict[str, str]) -> Result:
    """``echo "<port rung> <listener rung>"``: the first rung whose tool is there."""
    if has_tool(shell, "ss"):
        port = listener = "ss"
    elif has_tool(shell, "netstat"):
        port = listener = "netstat"
    else:
        listener = "proc"
        port = "python" if has_tool(shell, "python") or has_tool(shell, "python3") else "proc"
    return f"{port} {listener}\n", 0


def _proc_readable(shell: Shell) -> bool:
    """``cat /proc/net/tcp`` succeeds: the world's file system has it (none does here)."""
    try:
        shell.world.files.read(shell.who, "/proc/net/tcp")
    except (DeniedError, MissingError, NotDirectoryError, IsDirectoryError):
        return False
    raise shell.fault("/proc/net/tcp is in the world's files: its rows are not modelled")


def _scan(shell: Shell, holes: dict[str, str]) -> Result:
    reserved = {int(p) for p in holes["reserved"].split()}
    used = set(_listeners().listeners)
    for port in range(int(holes["base"]), 65536):
        if port not in reserved and port not in used:
            return f"{port}\n", 0
    return "", 1


def _tool_port(tool: str):
    def apply(shell: Shell, holes: dict[str, str]) -> Result:
        """The listing tool's scan: the first free port from the base, or the sentinel."""
        if not has_tool(shell, tool):
            return f"{TOOL_FAILED}\n", 3
        return _scan(shell, holes)

    apply.__name__ = f"_{tool}_port"
    return apply


def _proc_port(shell: Shell, holes: dict[str, str]) -> Result:
    if not _proc_readable(shell):
        return f"{TOOL_FAILED}\n", 3
    return _scan(shell, holes)


def _python_port(shell: Shell, holes: dict[str, str]) -> Result:
    """The port the interpreter's bind to port 0 got (see the module's note), or 127."""
    if not has_tool(shell, holes["exe"]):
        return "", 127
    used = set(_listeners().listeners)
    return f"{next(p for p in range(32768, 65536) if p not in used)}\n", 0


def _same(shell: Shell, holes: dict[str, str], names: str) -> str:
    values = {holes[n] for n in names}
    if len(values) != 1:
        raise shell.fault(f"a listener check names more than one port: {sorted(values)!r}")
    return values.pop()


def _ss_listener(shell: Shell, holes: dict[str, str]) -> Result:
    port = int(_same(shell, holes, ("pa", "pb", "pc", "pd")))
    if not has_tool(shell, "ss"):
        return f"{TOOL_FAILED}\n", 3
    return f"{_listeners().listening(port)}\n", 0


def _netstat_listener(shell: Shell, holes: dict[str, str]) -> Result:
    _proc_readable(shell)  # a world with the file is a fault: its rows are not modelled
    if not has_tool(shell, "netstat"):
        return f"{TOOL_FAILED}\n", 3
    if int(holes["port"]) != int(holes["hex"], 16):
        raise shell.fault(f"a listener check names more than one port: {holes!r}")
    return f"{_listeners().listening(int(holes['port']))}\n", 0


def _proc_listener(shell: Shell, holes: dict[str, str]) -> Result:
    if not _proc_readable(shell):
        return f"{TOOL_FAILED}\n", 3
    return f"{_listeners().listening(int(holes['hex'], 16))}\n", 0


def _listen(prefix_tool: str | None):
    def apply(shell: Shell, holes: dict[str, str]) -> Result:
        """``[timeout …] nc -l -p P < /dev/null > dst 2>/dev/null``: redirections, then nc."""
        dst = absolute(shell, one_word(shell, holes["dst"]))
        refused = open_for_output(shell, dst, append=False)
        if refused is not None:
            return refused
        if prefix_tool is not None and not has_tool(shell, prefix_tool):
            return "", 127  # the shell's not-found goes to the redirected /dev/null
        if not has_tool(shell, "nc"):
            return "", 127
        _listeners().listen(shell, int(holes["port"]), dst)
        return "", 0

    apply.__name__ = "_listen" if prefix_tool is None else "_listen_capped"
    return apply


def _send(shell: Shell, holes: dict[str, str]) -> Result:
    """``nc <ip> <port> < src 2>/dev/null``: the redirection reads src, then nc connects.

    A directory at src is answered "Is a directory" by the redirection here. A real shell
    opens a directory ``O_RDONLY`` without error and nc fails later on the read: answer not
    verified, and unreachable today (the get's ``stat -L`` refuses a directory first,
    ``_nc_get_stat_verdict``).
    """
    typed = one_word(shell, holes["src"])
    src = absolute(shell, typed)
    try:
        data = shell.world.files.read(shell.who, src)
    except (DeniedError, MissingError, NotDirectoryError, IsDirectoryError) as exc:
        return redirect_refused(shell, typed, exc, output=False)
    if not has_tool(shell, "nc"):
        return "", 127
    status = _listeners().sender(shell, holes["ip"], int(holes["port"]), src, data)
    return ("", status) if status is not None else ("", 0)


_STAT_TYPE = {"f": "regular file", "d": "directory", "l": "symbolic link"}


def _get_size(shell: Shell, holes: dict[str, str]) -> Result:
    """``stat -L -c '%s %F' -- src``: ``<size> <type>`` (GNU: ``regular empty file`` at 0)."""
    path = absolute(shell, one_word(shell, holes["path"]))
    if not has_tool(shell, "stat"):
        return not_found(shell, "stat")
    try:
        node = shell.world.files.stat(shell.who, path)
    except (DeniedError, MissingError, NotDirectoryError) as exc:
        return f"stat: cannot statx '{path}': {stat_reason(exc)}\n", 1
    if node.kind != "f":
        raise shell.fault(f"stat -L of {path!r}, no regular file: its size is not modelled")
    kind = "regular empty file" if not node.data else _STAT_TYPE["f"]
    return f"{len(node.data)} {kind}\n", 0


def _put_size(shell: Shell, holes: dict[str, str]) -> Result:
    """``stat -c %s -- dst 2>/dev/null || echo MISSING``."""
    path = absolute(shell, one_word(shell, holes["path"]))
    if not has_tool(shell, "stat"):
        return "MISSING\n", 0
    try:
        node = shell.world.files.stat(shell.who, path)
    except (DeniedError, MissingError, NotDirectoryError):
        return "MISSING\n", 0
    if node.kind != "f":
        raise shell.fault(f"stat -c %s of {path!r}, no regular file: its size is not modelled")
    return f"{len(node.data)}\n", 0


_SCAN_HOLES = {"base": PORT, "reserved": RESERVED}

SCRIPTS_NC: tuple[Script, ...] = (
    Script("ran", PRESENCE_PROBE, _presence, {}),
    Script("ran", SS_PORT, _tool_port("ss"), _SCAN_HOLES),
    Script("ran", NETSTAT_PORT, _tool_port("netstat"), _SCAN_HOLES),
    Script("ran", PROC_PORT, _proc_port, _SCAN_HOLES),
    Script("ran", PYTHON_PORT, _python_port, {"exe": PYTHONS}),
    Script("ran", SS_LISTENER, _ss_listener, dict.fromkeys(("pa", "pb", "pc", "pd"), PORT)),
    Script("ran", NETSTAT_LISTENER, _netstat_listener, {"port": PORT, "hex": HEX_PORT}),
    Script("ran", PROC_LISTENER, _proc_listener, {"hex": HEX_PORT}),
    Script("ran", LISTENER, _listen(None), {"port": PORT, "dst": PATH}),
    Script("ran", LISTENER_CAPPED, _listen("timeout"), {"port": PORT, "dst": PATH}),
    Script("ran", LISTENER_CAPPED_T, _listen("timeout"), {"port": PORT, "dst": PATH}),
    Script("ran", SENDER, _send, {"ip": IP, "port": PORT, "src": PATH}),
    Script("ran", GET_SIZE, _get_size, {"path": PATH}),
    Script("ran", PUT_SIZE, _put_size, {"path": PATH}),
)


def register() -> None:
    """Add the nc backend's recognisers."""
    register_scripts(*SCRIPTS_NC)


def ensure_registered() -> None:
    """For a test run before this module is listed in ``SCRIPT_MODULES``: register it once."""
    if __name__.rsplit(".", 1)[-1] in SCRIPT_MODULES:
        return
    if not any(script in SCRIPTS for script in SCRIPTS_NC):
        register()
