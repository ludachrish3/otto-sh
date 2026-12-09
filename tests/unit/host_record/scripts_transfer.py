"""Recognisers for what a transfer types: the elevated transfer's scripts and the plain commands
around a transfer (``chmod``, ``chown``, ``mv``, ``mkdir -p``, the account and ``/tmp`` reads,
the tree walk).

Each script is its whole literal text, copied from the product on purpose, with named holes
for what varies (a path, a user, an owner, a mode), each declared to match only what the
product puts there. The copy is the tripwire: an imported text would follow a changed product
script and model it with the old effect; a copied one stops matching.
``test_scripts_transfer.py::test_each_copied_script_is_the_products_text`` names the drift
before generation does. Each is applied to the file model as the user it
runs as (``shell.user``: the login, root under ``sudo``/``su``, or the named user under root's
``su -s /bin/sh``), and evaluated as the shell would: every test and guard in the script is
taken in order against the file model, never assumed to pass.

Messages are what the programs print, observed on this machine (GNU coreutils 9.4, dash as
``/bin/sh``) unless a docstring marks one "answer not verified". A branch whose answer is not
established is a fault, not a guess.
"""

import contextlib
import posixpath
import shlex
from collections.abc import Callable

from ._files import (
    READ,
    ROOT,
    SEARCH,
    DeniedError,
    ExistsError,
    Files,
    IsDirectoryError,
    MissingError,
    NotDirectoryError,
    NotEmptyError,
    NotPermittedError,
    Who,
)
from ._shell import ACCOUNT_NAME, SCRIPT_MODULES, SCRIPTS, Script, Shell, register_scripts

# --- the elevated transfer's scripts (otto.host.elevated_transfer), copied literally ---

MAKE_ROOT_DIR = (
    'mkdir -m 0711 -- "$1" || exit; '
    'if mkdir -m 0700 -- "$1/in" && mkdir -m 0700 -- "$1/hold" && mkdir -m 0700 -- "$1/new" '
    '&& chmod 0711 -- "$1" && chmod 0700 -- "$1/in" "$1/hold" "$1/new" '
    '&& chown -h "$2" -- "$1/in"; then exit 0; fi; '
    'rm -rf -- "$1"; exit 1'
)
EMPTY_DIR = 'cd -- "$1" 2>/dev/null || exit 0; rm -rf -- ./* ./.[!.]* ./..?*; exit 0'
REMOVE_ROOT_DIR = (
    '[ -n "$(find "$1" -prune -type d -user 0 2>/dev/null)" ] || exit 0; '
    'chown -h 0:0 -- "$1/in" 2>/dev/null; chmod 0700 -- "$1/in" 2>/dev/null; '
    "left=; "
    "for d in in hold new; do "
    'for e in "$1/$d"/* "$1/$d"/.[!.]* "$1/$d"/..?*; do '
    '[ -e "$e" ] || [ -L "$e" ] || continue; '
    'if [ -d "$e" ] && [ ! -L "$e" ]; then left="$left $e"; else rm -f -- "$e"; fi; '
    "done; "
    'rmdir -- "$1/$d" 2>/dev/null; '
    "done; "
    'rmdir -- "$1" && exit 0; '
    'echo "left behind:${left:- (unknown)}" >&2; exit 1'
)
TAKE_OWN_FILE = (
    'mv -f -T -- "$1" "$2" || exit; '
    'if [ -n "$(find "$2" -prune -type f -links 1)" ]; then exit 0; fi; '
    'echo "$1 is not a regular file with one link" >&2; '
    'mv -f -T -- "$2" "$1" 2>/dev/null; exit 3'
)
FRESH_COPY = 'cp -- "$1" "$2" || exit; exec rm -f -- "$1"'
WRITE_ONTO = 'exec cat -- "$1" > "$2"'
COPY_REGULAR = (
    "umask 077; "
    'if [ ! -f "$1" ]; then echo "$1 is not a regular file" >&2; exit 3; fi; '
    'cp -- "$1" "$2" || exit; exec chmod 600 -- "$2"'
)

# --- the reads and commands around a transfer, copied literally ---

ACCOUNT = "id -u {ua} && id -g {ub} && printf '%s\\n' ~{uc}"
"""``elevated_transfer.account``: the named user's UID, GID and home."""

OWNERSHIP = (
    "id -u; for p in {paths}; do "
    'd="${p%/*}/"; '
    'if [ -e "$p" ] || [ -L "$p" ]; then '
    'stat -c \'%F %u %a\' "$p" 2>/dev/null || ls -ldn "$p" 2>/dev/null || echo unreadable; '
    'elif [ -d "$d" ] && [ -x "$d" ]; then echo missing; '
    'elif [ -e "$d" ]; then echo unreadable; '
    "else echo missing; fi; done"
)
"""``docker_host.probe_ownership`` without a create: the session's UID, then each path's
``stat -c '%F %u %a'``."""

WALK = (
    'w() { for p in "$1"/* "$1"/.[!.]* "$1"/..?*; do '
    '[ -e "$p" ] || [ -L "$p" ] || continue; '
    'if [ -d "$p" ] && [ ! -L "$p" ]; then printf \'d %s\\n\' "$p"; c=$((c+1)); '
    'if [ -r "$p" ] && [ -x "$p" ]; then w "$p"; '
    "else printf 'e %s\\n' \"$p\"; c=$((c+1)); fi; "
    'elif [ -f "$p" ]; then printf \'f %s\\n\' "$p"; c=$((c+1)); fi; '
    "done; }; c=0; "
    "if [ -d {ra} ]; then printf 't d\\n'; "
    "if [ -r {rb} ] && [ -x {rc} ]; then w {rd}; "
    "else printf 'e %s\\n' {re}; c=$((c+1)); fi; "
    "elif [ -e {rf} ] || [ -L {rg} ]; then printf 't f\\n'; "
    "else a={rh}; while :; do "
    'case $a in */*) a=${a%/*};; *) a=.;; esac; [ -n "$a" ] || a=/; '
    'if [ -e "$a" ] || [ "$a" = / ]; then break; fi; done; '
    "if [ -x \"$a\" ]; then printf 't -\\n'; else printf 't ?\\n'; fi; "
    "fi; "
    "printf 'n %s\\n' \"$c\""
)
"""``recursive_transfer.walk_script``: the root operand eight times, each its own hole."""

CHMOD = "chmod {mode} -- {paths}"
"""``transfer.chmod_command`` and the elevated transfer's ``chmod 600``/``chmod 0711``."""
CHOWN = "chown -h {owner} -- {paths}"
MOVE = "mv -f -T -- {src} {dst}"
MKDIR_ALL = "mkdir -p -- {paths}"
"""``elevated_transfer.mkdir_all``, run as the named user."""
MKDIR_ALL_PLAIN = "mkdir -p {paths}"
"""``PosixFileOps._mkdir_all``."""
TRUE = "true"
"""The usability probe of ``sudo`` and ``su`` (``elevated_transfer._sudo_usable``)."""


def sh_c(script: str, holes: str) -> str:
    """``sh -c <script> sh <holes>``: how the elevated transfer types a script with arguments."""
    return f"sh -c {shlex.quote(script)} sh {holes}"


Result = tuple[str, int]

LQ, RQ = chr(0x2018), chr(0x2019)
"""The quotes GNU ``mkdir`` and ``id`` put around a name in a UTF-8 locale (observed)."""


# --- the file model as the shell's user ---


def absolute(shell: Shell, path: str) -> str:
    """*path* as the shell resolves it: as given when absolute, else against its cwd."""
    return path if path.startswith("/") else posixpath.normpath(posixpath.join(shell.cwd, path))


def one_word(shell: Shell, text: str) -> str:
    """The one word *text* holds as ``sh`` splits it; anything else is a fault."""
    words = shlex.split(text)
    if len(words) != 1:
        raise shell.fault(f"expected one path, got {text!r}")
    return words[0]


def _words(shell: Shell, text: str) -> list[str]:
    words = shlex.split(text)
    if not words:
        raise shell.fault(f"expected paths, got {text!r}")
    return words


def stat_or_none(files: Files, who: Who, path: str):
    """``stat`` as *who*, or ``None`` where the path is missing or may not be reached."""
    try:
        return files.stat(who, path)
    except (MissingError, DeniedError, NotDirectoryError):
        return None


def granted(files: Files, who: Who, path: str, bit: int) -> bool:
    """``test -r``/``-x`` as *who*: the path is reached, and its mode grants *bit*."""
    try:
        return files.may(who, path, bit)
    except (MissingError, DeniedError, NotDirectoryError):
        return False


def _entries(files: Files, who: Who, directory: str) -> list[str]:
    """What the globs ``dir/* dir/.[!.]* dir/..?*`` expand to: the names in *directory*.

    In the shell's order, each pattern's matches sorted; nothing where the
    directory may not be read (each pattern then stays itself and fails ``[ -e ]``).
    """
    try:
        names = files.listdir(who, directory)
    except (MissingError, DeniedError, NotDirectoryError):
        return []
    prefix = directory.rstrip("/") + "/"
    plain = [n for n in names if not n.startswith(".")]
    dotted = [n for n in names if n.startswith(".") and not n.startswith("..")]
    double = [n for n in names if n.startswith("..") and len(n) > 2]
    return [prefix + n for n in (*plain, *dotted, *double)]


def _children(files: Files, path: str) -> bool:
    """Whether the directory *path* has entries: what the kernel knows, whoever asks."""
    try:
        return bool(files.listdir(ROOT, path))
    except (MissingError, NotDirectoryError):
        return False


def _mkdir(shell: Shell, path: str, mode: int) -> Result:
    """``mkdir -m MODE -- path``: the mode exact, whatever the umask."""
    files, who = shell.world.files, shell.who
    try:
        files.mkdir(who, path, mode, umask=0)
    except ExistsError:
        return f"mkdir: cannot create directory {LQ}{path}{RQ}: File exists\n", 1
    except DeniedError:
        return f"mkdir: cannot create directory {LQ}{path}{RQ}: Permission denied\n", 1
    except MissingError:
        return f"mkdir: cannot create directory {LQ}{path}{RQ}: No such file or directory\n", 1
    return "", 0


def _chmod_one(shell: Shell, path: str, mode: int) -> Result:
    files, who = shell.world.files, shell.who
    try:
        files.stat(who, path)
    except MissingError:
        return f"chmod: cannot access '{path}': No such file or directory\n", 1
    except DeniedError:
        raise shell.fault(f"chmod of {path!r} through a directory it may not search") from None
    try:
        files.chmod(who, path, mode)
    except DeniedError:
        return f"chmod: changing permissions of '{path}': Operation not permitted\n", 1
    return "", 0


def _chown_one(shell: Shell, path: str, owner: str) -> Result:
    """``chown -h UID[:GID]``: a UID alone keeps the group. Root only, as the model has it."""
    files, who = shell.world.files, shell.who
    uid, _, gid = owner.partition(":")
    if not uid.isdigit() or (gid and not gid.isdigit()):
        raise shell.fault(f"chown to {owner!r}, which is no UID[:GID]")
    node = stat_or_none(files, who, path)
    if node is None:
        raise shell.fault(f"chown of {path!r}, which it may not reach: not modelled")
    try:
        files.chown(who, path, int(uid), int(gid) if gid else node.gid)
    except DeniedError:
        return f"chown: changing ownership of '{path}': Operation not permitted\n", 1
    return "", 0


def _each(shell: Shell, paths: list[str], one: Callable[[str], Result]) -> Result:
    out, status = "", 0
    for path in paths:
        said, code = one(absolute(shell, path))
        out += said
        status = status or code
    return out, status


def mv_onto(shell: Shell, src: str, dst: str) -> Result:
    """``mv -f -T -- src dst``: what it prints and its status, onto the name *dst*.

    The file model answers as rename(2). Observed (GNU mv 9.4): EACCES is
    ``cannot move 'A' to 'B': Permission denied``, a file onto a directory
    ``cannot overwrite directory 'B' with non-directory``. The sticky rule
    is EPERM: the same line with ``Operation not permitted``, composed from
    the observed line and EPERM's strerror (``os.strerror(errno.EPERM)``
    here; ``chmod`` prints it too). Answer not verified: not observed for
    ``mv`` itself, which needs another user's file. ENOTDIR, ENOTEMPTY and EINVAL are not
    reached by a transfer and fault.
    """
    files, who = shell.world.files, shell.who
    if stat_or_none(files, who, src) is None:
        try:
            files.stat(who, src)
        except MissingError:
            return f"mv: cannot stat '{src}': No such file or directory\n", 1
        except DeniedError:
            raise shell.fault(f"mv of {src!r} through a directory it may not search") from None
    try:
        files.rename(who, src, dst)
    except IsDirectoryError:
        return f"mv: cannot overwrite directory '{dst}' with non-directory\n", 1
    except DeniedError:
        return f"mv: cannot move '{src}' to '{dst}': Permission denied\n", 1
    except NotPermittedError:
        return f"mv: cannot move '{src}' to '{dst}': Operation not permitted\n", 1
    except MissingError:
        raise shell.fault(f"mv to {dst!r}, whose directory is missing: not modelled") from None
    return "", 0


def _copy(shell: Shell, src: str, dst: str, umask: int) -> Result:
    """``cp -- src dst``: a new file gets the source's mode less *umask*; one there keeps its own.

    A directory at *dst* is copied into (``dst/<name of src>``), as ``cp``
    does without ``-T``. Observed (strace of GNU ``cp`` 9.4): a file already
    there is opened ``O_WRONLY|O_TRUNC``, without ``O_CREAT``, so
    ``fs.protected_regular`` does not apply; a new one ``O_WRONLY|O_CREAT|O_EXCL``
    with the source's mode (less the umask, which the kernel applies).
    """
    files, who = shell.world.files, shell.who
    try:
        node = files.stat(who, src)
        data = files.read(who, src)
    except MissingError:
        return f"cp: cannot stat '{src}': No such file or directory\n", 1
    except DeniedError:
        if stat_or_none(files, who, src) is None:
            raise shell.fault(f"cp of {src!r} through a directory it may not search") from None
        return f"cp: cannot open '{src}' for reading: Permission denied\n", 1
    there = stat_or_none(files, who, dst)
    if there is not None and there.kind == "d":
        dst = posixpath.join(dst, posixpath.basename(src))
        there = stat_or_none(files, who, dst)
    existed = there is not None
    try:
        files.write(who, dst, data, umask=umask, creat=not existed)
        if not existed:
            files.chmod(who, dst, node.mode & 0o777 & ~umask)
    except DeniedError:
        return f"cp: cannot create regular file '{dst}': Permission denied\n", 1
    except IsDirectoryError:
        raise shell.fault(
            f"cp onto the directory {dst!r} inside a directory: not modelled"
        ) from None
    except MissingError:
        raise shell.fault(f"cp to {dst!r}, whose directory is missing: not modelled") from None
    return "", 0


def rm_file(shell: Shell, path: str) -> Result:
    """``rm -f -- path`` of a file: what it prints and its status; silent when not there."""
    files, who = shell.world.files, shell.who
    if stat_or_none(files, who, path) is None:
        return "", 0
    try:
        files.unlink(who, path)
    except DeniedError:
        return f"rm: cannot remove '{path}': Permission denied\n", 1
    except NotPermittedError:
        # The sticky rule (EPERM). Answer not verified: the observed EACCES line with
        # EPERM's strerror, not observed for rm itself (it needs another user's file).
        return f"rm: cannot remove '{path}': Operation not permitted\n", 1
    return "", 0


def _rm_rf(shell: Shell, path: str, shown: str) -> str:
    """``rm -rf`` of one entry, depth first; what it prints."""
    files, who = shell.world.files, shell.who
    node = stat_or_none(files, who, path)
    if node is None:
        return ""
    out = ""
    if node.kind == "d":
        if _children(files, path) and not (
            granted(files, who, path, READ) and granted(files, who, path, SEARCH)
        ):
            raise shell.fault(f"rm -rf of {shown!r}, which it may not list: not modelled")
        for child in _entries(files, who, path):
            out += _rm_rf(shell, child, shown + child[len(path) :])
        if _children(files, path):
            raise shell.fault(f"rm -rf of {shown!r} left it not empty: not modelled")
    try:
        files.unlink(who, path)
    except DeniedError:
        out += f"rm: cannot remove '{shown}': Permission denied\n"
    except NotPermittedError:
        # The sticky rule (EPERM). Answer not verified, as in rm_file.
        out += f"rm: cannot remove '{shown}': Operation not permitted\n"
    return out


# --- the scripts ---


def _make_root_dir(shell: Shell, holes: dict[str, str]) -> Result:
    root, owner = one_word(shell, holes["dir"]), one_word(shell, holes["owner"])
    out, status = _mkdir(shell, root, 0o711)
    if status:
        return out, status
    steps: list[Callable[[], Result]] = [
        lambda: _mkdir(shell, f"{root}/in", 0o700),
        lambda: _mkdir(shell, f"{root}/hold", 0o700),
        lambda: _mkdir(shell, f"{root}/new", 0o700),
        lambda: _chmod_one(shell, root, 0o711),
        lambda: _each(
            shell,
            [f"{root}/in", f"{root}/hold", f"{root}/new"],
            lambda p: _chmod_one(shell, p, 0o700),
        ),
        lambda: _chown_one(shell, f"{root}/in", owner),
    ]
    for step in steps:
        said, code = step()
        out += said
        if code:
            return out + _rm_rf(shell, root, root), 1
    return out, 0


def _empty_dir(shell: Shell, holes: dict[str, str]) -> Result:
    """Run as the inbox's owner: ``cd`` there (or nothing), remove everything in it, exit 0."""
    files, who = shell.world.files, shell.who
    directory = one_word(shell, holes["dir"])
    node = stat_or_none(files, who, directory)
    if node is None or node.kind != "d" or not granted(files, who, directory, SEARCH):
        return "", 0
    out = ""
    for entry in _entries(files, who, directory):
        out += _rm_rf(shell, entry, "." + entry[len(directory) :])
    return out, 0


def _remove_root_dir(shell: Shell, holes: dict[str, str]) -> Result:
    """Root's cleanup, as the shell evaluates it: the guard first, then no recursion.

    Nothing is touched unless ``$1`` itself (not followed) is a directory
    root owns. The inbox is taken back; each entry of ``in``, ``hold`` and
    ``new`` that is a directory (and no link) is left and named, any other
    is unlinked; each of the three is removed only when empty; ``$1`` last.
    ``rmdir``'s own refusal of ``$1`` is not silenced, so it is printed.
    """
    files, who = shell.world.files, shell.who
    root = one_word(shell, holes["dir"])
    found = stat_or_none(files, who, root)
    if found is None or found.kind != "d" or found.uid != 0:
        return "", 0
    inbox = f"{root}/in"
    if stat_or_none(files, who, inbox) is not None:
        _chown_one(shell, inbox, "0:0")
        _chmod_one(shell, inbox, 0o700)
    out, left = "", ""
    for sub in ("in", "hold", "new"):
        for entry in _entries(files, who, f"{root}/{sub}"):
            node = stat_or_none(files, who, entry)
            if node is None:
                continue
            if node.kind == "d":
                left += f" {entry}"
            else:
                out += rm_file(shell, entry)[0]
        if stat_or_none(files, who, f"{root}/{sub}") is not None and not _children(
            files, f"{root}/{sub}"
        ):
            with contextlib.suppress(DeniedError, NotPermittedError, NotEmptyError):  # 2>/dev/null
                files.unlink(who, f"{root}/{sub}")
    try:
        files.unlink(who, root)
    except NotEmptyError:
        out += f"rmdir: failed to remove '{root}': Directory not empty\n"
        return out + f"left behind:{left or ' (unknown)'}\n", 1
    return out, 0


def _take_own_file(shell: Shell, holes: dict[str, str]) -> Result:
    """Rename into ``hold`` and keep only a regular file (the model has no second hard link)."""
    files, who = shell.world.files, shell.who
    src, dst = one_word(shell, holes["src"]), one_word(shell, holes["dst"])
    out, status = mv_onto(shell, src, dst)
    if status:
        return out, status
    node = stat_or_none(files, who, dst)
    if node is not None and node.kind == "f":
        return "", 0
    mv_onto(shell, dst, src)
    return f"{src} is not a regular file with one link\n", 3


def _fresh_copy(shell: Shell, holes: dict[str, str]) -> Result:
    src, dst = one_word(shell, holes["src"]), one_word(shell, holes["dst"])
    out, status = _copy(shell, src, dst, shell.umask)
    if status:
        return out, status
    return rm_file(shell, src)


def _write_onto(shell: Shell, holes: dict[str, str]) -> Result:
    """``exec cat -- "$1" > "$2"``: the redirection makes or truncates ``$2`` first, as the user.

    An existing file keeps its owner and mode. A refused read leaves ``$2``
    made and empty, as a shell's redirection does.
    """
    files, who = shell.world.files, shell.who
    src, dst = one_word(shell, holes["src"]), one_word(shell, holes["dst"])
    try:
        # The shell's `>`: O_WRONLY|O_CREAT|O_TRUNC (observed: strace of dash).
        files.write(who, dst, b"", umask=shell.umask, creat=True)
    except DeniedError:
        return f"sh: 1: cannot create {dst}: Permission denied\n", 2
    except IsDirectoryError:
        return f"sh: 1: cannot create {dst}: Is a directory\n", 2
    except MissingError:
        return f"sh: 1: cannot create {dst}: Directory nonexistent\n", 2
    try:
        data = files.read(who, src)
    except DeniedError:
        return f"cat: {src}: Permission denied\n", 1
    except MissingError:
        return f"cat: {src}: No such file or directory\n", 1
    # The bytes cat writes go through the descriptor the redirection opened: no second open.
    files.write(who, dst, data, umask=shell.umask, creat=False)
    return "", 0


def _copy_regular(shell: Shell, holes: dict[str, str]) -> Result:
    files, who = shell.world.files, shell.who
    src, dst = one_word(shell, holes["src"]), one_word(shell, holes["dst"])
    node = stat_or_none(files, who, src)
    if node is None or node.kind != "f":
        return f"{src} is not a regular file\n", 3
    out, status = _copy(shell, src, dst, 0o077)
    if status:
        return out, status
    return _chmod_one(shell, dst, 0o600)


def _account(shell: Shell, holes: dict[str, str]) -> Result:
    names = {holes["ua"], holes["ub"], holes["uc"]}
    if len(names) != 1:
        raise shell.fault(f"the account read names more than one user: {sorted(names)!r}")
    user = names.pop()
    account = shell.world.accounts.get(user)
    if account is None:
        return f"id: {LQ}{user}{RQ}: no such user\n", 1
    return f"{account.uid}\n{account.gid}\n{account.home}\n", 0


_STAT_KIND = {"d": "directory", "f": "regular file", "l": "symbolic link"}


def _ownership(shell: Shell, holes: dict[str, str]) -> Result:
    """The session's UID, then ``stat -c '%F %u %a'`` of each path, or ``missing``."""
    files, who = shell.world.files, shell.who
    out = f"{who.uid}\n"
    for path in _words(shell, holes["paths"]):
        node = stat_or_none(files, who, path)
        if node is not None:
            kind = _STAT_KIND[node.kind]
            if node.kind == "f" and not node.data:
                kind = "regular empty file"
            out += f"{kind} {node.uid} {node.mode & 0o7777:o}\n"
            continue
        parent = path.rsplit("/", 1)[0] + "/"
        above = stat_or_none(files, who, parent)
        if above is not None and above.kind == "d" and granted(files, who, parent, SEARCH):
            out += "missing\n"
        elif above is not None and above.kind == "d":
            out += "unreadable\n"
        else:
            out += "missing\n"
    return out, 0


def _chmod(shell: Shell, holes: dict[str, str]) -> Result:
    mode = holes["mode"]
    if not mode.isdigit() or set(mode) - set("01234567") or len(mode) > 4:
        raise shell.fault(f"chmod to {mode!r}, which is no octal mode")
    return _each(shell, _words(shell, holes["paths"]), lambda p: _chmod_one(shell, p, int(mode, 8)))


def _chown(shell: Shell, holes: dict[str, str]) -> Result:
    return _each(
        shell, _words(shell, holes["paths"]), lambda p: _chown_one(shell, p, holes["owner"])
    )


def _move(shell: Shell, holes: dict[str, str]) -> Result:
    src, dst = one_word(shell, holes["src"]), one_word(shell, holes["dst"])
    return mv_onto(shell, absolute(shell, src), absolute(shell, dst))


def _mkdir_p(shell: Shell, holes: dict[str, str]) -> Result:
    """``mkdir -p``: each missing directory made as the user, mode 0777 less the umask.

    A directory already there keeps its owner. Answer not verified: GNU
    ``mkdir -p`` gives a made parent ``u+wx`` beyond the umask; with the
    model's umasks (022, 077) that changes nothing.
    """
    files, who = shell.world.files, shell.who
    out, status = "", 0
    for typed in _words(shell, holes["paths"]):
        path = absolute(shell, typed)
        current = ""
        for part in path.split("/")[1:]:
            current += "/" + part
            node = stat_or_none(files, who, current)
            if node is not None:
                if node.kind != "d":
                    out += f"mkdir: cannot create directory {LQ}{current}{RQ}: Not a directory\n"
                    status = 1
                    break
                continue
            if not granted(files, who, posixpath.dirname(current), SEARCH):
                raise shell.fault(f"mkdir -p of {typed!r} through a directory it may not search")
            try:
                files.mkdir(who, current, 0o777, umask=shell.umask)
            except DeniedError:
                out += f"mkdir: cannot create directory {LQ}{current}{RQ}: Permission denied\n"
                status = 1
                break
    return out, status


def _walk_in_sh_c(shell: Shell, holes: dict[str, str]) -> Result:
    """The walk inside ``sh -c '…'``: each quote of the root's own quoting is ``'"'"'`` there."""
    return _walk(shell, {k: v.replace(ESCAPED_QUOTE, "'") for k, v in holes.items()})


def _walk(shell: Shell, holes: dict[str, str]) -> Result:
    """``walk_script``: the listing as the shell's user, ``t``, entries, then ``n``."""
    files, who = shell.world.files, shell.who
    roots = {holes[f"r{n}"] for n in "abcdefgh"}
    if len(roots) != 1:
        raise shell.fault(f"the walk names more than one root: {sorted(roots)!r}")
    root = absolute(shell, one_word(shell, roots.pop()))
    lines: list[str] = []

    def walk(directory: str) -> None:
        for entry in _entries(files, who, directory):
            node = stat_or_none(files, who, entry)
            if node is None:
                continue
            if node.kind == "d":
                lines.append(f"d {entry}")
                if granted(files, who, entry, READ) and granted(files, who, entry, SEARCH):
                    walk(entry)
                else:
                    lines.append(f"e {entry}")
            elif node.kind == "f":
                lines.append(f"f {entry}")

    node = stat_or_none(files, who, root)
    if node is not None and node.kind == "d":
        head = "t d"
        if granted(files, who, root, READ) and granted(files, who, root, SEARCH):
            walk(root)
        else:
            lines.append(f"e {root}")
    elif node is not None:
        head = "t f"
    else:
        above = root
        while True:
            above = above.rsplit("/", 1)[0] if "/" in above else "."
            above = above or "/"
            if stat_or_none(files, who, above) is not None or above == "/":
                break
        head = "t -" if granted(files, who, above, SEARCH) else "t ?"
    return "\n".join([head, *lines, f"n {len(lines)}"]) + "\n", 0


def _true(shell: Shell, holes: dict[str, str]) -> Result:
    return "", 0


SAFE_WORD = r"[A-Za-z0-9_@%+=:,./][A-Za-z0-9_@%+=:,./-]*"
"""A word ``shlex.quote`` leaves bare (its safe characters), never one that begins with ``-``."""
QUOTED_WORD = "'[^']*'(?:\"'\"'[^']*')*"
"""A word ``shlex.quote`` wraps: single quotes, each inner quote spelled ``'"'"'``."""
PATH = f"(?:{SAFE_WORD}|{QUOTED_WORD})"
"""One path as the product quotes it (``shell_quote.path_operand`` over ``shlex.quote``)."""
PATHS = f"{PATH}(?: {PATH})*"
"""A space-separated run of such paths."""
ESCAPED_QUOTE = "'\"'\"'"
"""A single quote as ``shlex.quote`` spells it inside the single-quoted word it makes."""
IN_SH_C = f"(?:{SAFE_WORD}|{ESCAPED_QUOTE}[^']*{ESCAPED_QUOTE})"
"""A root as it sits inside ``sh -c '<walk>'``: bare, or ``path_operand``'s quoting of a path
with no quote of its own, re-escaped by the outer ``shlex.quote``. A root holding a quote
itself is the harness's limit: it is not recognised, and the transfer faults."""
MODE = r"[0-7]{1,4}"
"""``chmod``'s mode as the product renders it (``f"{mode:o}"``: 0o7 is ``7``) or types it."""
OWNER = r"[0-9]+(?::[0-9]+)?"
"""``chown``'s owner as otto types it: a UID, or ``UID:GID``."""

_ONE = {"dir": PATH}
_TWO = {"src": PATH, "dst": PATH}
_ROOTS = "abcdefgh"

SCRIPTS_TRANSFER: tuple[Script, ...] = (
    Script(
        "ran",
        sh_c(MAKE_ROOT_DIR, "{dir} {owner}"),
        _make_root_dir,
        {"dir": PATH, "owner": r"[0-9]+"},
    ),
    Script("ran", sh_c(EMPTY_DIR, "{dir}"), _empty_dir, _ONE),
    Script("ran", sh_c(REMOVE_ROOT_DIR, "{dir}"), _remove_root_dir, _ONE),
    Script("ran", sh_c(TAKE_OWN_FILE, "{src} {dst}"), _take_own_file, _TWO),
    Script("ran", sh_c(FRESH_COPY, "{src} {dst}"), _fresh_copy, _TWO),
    Script("ran", sh_c(WRITE_ONTO, "{src} {dst}"), _write_onto, _TWO),
    Script("ran", sh_c(COPY_REGULAR, "{src} {dst}"), _copy_regular, _TWO),
    Script("ran", ACCOUNT, _account, dict.fromkeys(("ua", "ub", "uc"), ACCOUNT_NAME)),
    Script("ran", OWNERSHIP, _ownership, {"paths": PATHS}),
    Script("ran", WALK, _walk, {f"r{h}": PATH for h in _ROOTS}),
    Script("ran", f"sh -c {shlex.quote(WALK)}", _walk_in_sh_c, {f"r{h}": IN_SH_C for h in _ROOTS}),
    Script("ran", CHMOD, _chmod, {"mode": MODE, "paths": PATHS}),
    Script("ran", CHOWN, _chown, {"owner": OWNER, "paths": PATHS}),
    Script("ran", MOVE, _move, _TWO),
    Script("ran", MKDIR_ALL, _mkdir_p, {"paths": PATHS}),
    Script("ran", MKDIR_ALL_PLAIN, _mkdir_p, {"paths": PATHS}),
    Script("ran", TRUE, _true, {}),
)


def register() -> None:
    """Add the transfer recognisers."""
    register_scripts(*SCRIPTS_TRANSFER)


def ensure_registered() -> None:
    """For a test run before this module is listed in ``SCRIPT_MODULES``: register it once."""
    if __name__.rsplit(".", 1)[-1] in SCRIPT_MODULES:
        return
    if not any(script in SCRIPTS for script in SCRIPTS_TRANSFER):
        register()
