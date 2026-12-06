r"""Shell-like expansion of the remote path in ``get`` and ``put``.

A remote path in a transfer is read the way the host's shell reads one word,
which is what legacy scp gave every caller by handing the path to that shell:

- a leading ``~`` or ``~name`` is the home directory of the transfer's user
  or of *name*; a ``~name`` for no such user stays as written;
- ``*``, ``?`` and ``[...]`` match names on the host, in the shell's order;
- a backslash makes the next character literal (``a\*b`` is the file ``a*b``).

Nothing else the shell does applies: no splitting on spaces, no variables, no
command substitution. The matching runs in a fixed ``sh -c`` script that
receives the pattern as an argument, never as script text, so a space, ``;``
or ``$(...)`` in a path is part of the name, and neither the login shell
(zsh does not glob a parameter) nor a session's own options (``set -f``)
changes the answer. A path with no ``~`` or glob character costs no command.

The script reports each name NUL-terminated, as octal bytes (``od -bv``), so
no byte a filename may hold (LF, CR, U+2028, ...) can be read as a separator,
and no terminal between the host and otto can rewrite one.

Three readings, one per kind of path:

- a caller's path, ``expand=True`` (the default): all of the above;
- a caller's path, ``expand=False``: exactly as written;
- a path otto computed itself (a walked tree, a haul of globbed logs, a
  staging path) or configured (``default_dest_dir``): a leading ``~`` is
  still the home, as it always was, and the rest is exactly as written, so
  ``app[1].log`` is never a pattern. otto marks its own calls with
  :func:`literal_paths`, a context, not a keyword, so it reaches the
  inherited ``get``/``put`` through any override, whatever its signature.
"""

import re
import shlex
from collections.abc import Awaitable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import TypeVar

from ..errors import OttoError
from ..result import Result
from ..utils import Status

HOME = "~"
"""The ``base`` that starts a relative path in the user's home, as scp and sftp do.

Any other ``base`` is an absolute directory: ``/`` for a container (``docker
cp`` reads a relative path from there), or the controller's working directory
for the local host.
"""

_TILDE_NAME = re.compile(r"(?!\d+\Z)[A-Za-z0-9._][A-Za-z0-9._-]*\Z")
"""A login name the shell's tilde expansion looks up, spelled with characters
that need no quoting, so ``~name`` can be written into the script as is. An
all-digit name is not one: bash reads ``~0`` as its directory stack."""

_GLOB_CHARS = frozenset("*?[")

_MARK = "otto-expansion:"
"""Printed just before the octal answer, which is read only after its last copy.

A login shell may print something of its own first (bash's ``setlocale``
warning for a forwarded ``LC_ALL`` the host lacks); that text is not part of
the answer and must not make it unreadable. The scripts spell it as is."""

_SHOWN = 3
"""How many matches a refused ``put`` destination names before ``...``."""

_LITERAL: "ContextVar[str | None]" = ContextVar("otto_remote_path_literal", default=None)
"""The reading :func:`literal_paths` set, ``home`` or ``none``; ``None`` outside it."""

_MATCH_SCRIPT = """set +f; IFS=
case $h$2 in
/*) ;;
*) if [ "$1" = '~' ]; then cd || exit 3; else cd -- "$1" || exit 3; fi;;
esac
p=$2
printf 'otto-expansion:'
{
  printf '%s\\000' "$h"
  for f in "$h"$p; do
    if [ -e "$f" ] || [ -L "$f" ]; then
      case $f in /*) ;; *) case $PWD in /) f=/$f;; *) f=$PWD/$f;; esac;; esac
      printf '%s\\000' "$f"
    fi
  done
} | od -bv"""
"""Print the home ``$h``, then each match of ``"$h"$2`` as an absolute path.

Every record ends in a NUL and the whole stream goes through ``od -bv``
(POSIX, and in every BusyBox build, compact or not), so the answer is
offsets and octal bytes only: nothing in a name can split it,
and a terminal's CR/LF rewriting cannot touch it. ``$2`` unquoted with
``IFS`` empty is matched as a pattern and never split or run; ``"$h"``, the
home in front of it, is quoted, so a ``*`` in a home's own name matches only
itself. The script enters ``$1`` only for a relative pattern, so an
unreadable home never blocks ``/var/log/*.log``.
"""

_HOME_SCRIPT = "printf 'otto-expansion:'; printf '%s\\000' \"$h\" | od -bv"
"""Print the home ``$h`` alone, NUL-terminated, through ``od``: a ``~`` with no glob."""


@contextmanager
def literal_paths(*, resolved: bool = False) -> Generator[None]:
    """Within the block, every remote path otto's ``get``/``put`` receive is otto's own.

    Such a path is a real name (a walked tree's file, a ``glob`` match, a
    staging path, a configured directory): its leading ``~`` is still the
    home, and the rest is never a pattern. A context rather than a keyword,
    so the inherited ``get``/``put`` see it through an override that forwards
    with ``super()`` and never heard of ``expand``.

    *resolved* marks a path a ``get``/``put`` already read once (a recursive
    transfer's walked files and levels, a container's staging leg): it is
    sent exactly as written, its ``~`` included, so it is never read twice.

    >>> from otto.host.remote_path import literal_paths, _mode
    >>> with literal_paths():
    ...     _mode(expand=True)
    'home'
    >>> with literal_paths(resolved=True):
    ...     _mode(expand=True)
    'none'
    """
    token = _LITERAL.set("none" if resolved else "home")
    try:
        yield
    finally:
        _LITERAL.reset(token)


_T = TypeVar("_T")


async def literally(call: "Awaitable[_T]") -> _T:
    """Await *call*, otto's own ``get``/``put``, with :func:`literal_paths` in force.

    ``await literally(host.get(paths, dest))``: the call's body runs when it
    is awaited, here, so it sees the context, and so does every ``get`` or
    ``put`` it makes in turn, through any override in between.
    """
    with literal_paths():
        return await call


async def resolved(call: "Awaitable[_T]") -> _T:
    """Await *call*, a ``get``/``put`` of paths already read once: sent as written.

    See :func:`literal_paths`'s *resolved*.
    """
    with literal_paths(resolved=True):
        return await call


def _mode(*, expand: bool) -> str:
    """Return how a ``get``/``put`` reads its remote path: ``shell``, ``home`` or ``none``."""
    if not expand:
        return "none"
    return _LITERAL.get() or "shell"


@dataclass(frozen=True)
class _Word:
    text: str
    tilde: str | None
    """The name after a leading ``~`` (``""`` for ``~`` alone); ``None`` when there is none."""
    rest: str
    """The text after the tilde prefix; all of it when there is no prefix."""
    glob: bool

    @property
    def literal(self) -> bool:
        """Answer whether the word is exactly the path it names."""
        return self.tilde is None and not self.glob and "\\" not in self.text

    @property
    def needs_host(self) -> bool:
        """Answer whether only the host can say what the word names."""
        return self.tilde is not None or self.glob

    @property
    def as_written(self) -> Path:
        """The path the shell leaves when nothing expands: tilde prefix kept, escapes removed."""
        return Path(self.text[: len(self.text) - len(self.rest)] + _unescape(self.rest))


def _has_glob(text: str) -> bool:
    escaped = False
    for c in text:
        if escaped:
            escaped = False
        elif c == "\\":
            escaped = True
        elif c in _GLOB_CHARS:
            return True
    return False


def _unescape(text: str) -> str:
    """Remove the backslash before each escaped character, as the shell's quote removal does."""
    return re.sub(r"\\(.)", r"\1", text, flags=re.DOTALL)


class UnportablePatternError(OttoError, ValueError):
    """A glob whose escapes no shell otto matches with reads the same way."""


def _bracket_end(text: str, start: int) -> "int | None":
    """Return the index of the ``]`` closing the bracket expression at *start*, or ``None``.

    A ``]`` first in the expression (after an optional ``!`` or ``^``) is a
    member, not the end; a ``/`` before the end means the ``[`` is literal,
    as in pathname matching.
    """
    i = start + 1
    if i < len(text) and text[i] in "!^":
        i += 1
    if i < len(text) and text[i] == "]":
        i += 1
    while i < len(text):
        if text[i] == "]":
            return i
        if text[i] == "/":
            return None
        i += 1
    return None


def _portable_glob(text: str) -> str:
    r"""Spell the glob *text* so every shell otto matches with reads it the same way.

    A backslash before a pattern character is not honoured by BusyBox ash up
    to 1.28 when the pattern comes from a variable, as the match script's
    does: ``a\*?.log`` there looks for a literal backslash and matches
    nothing. A one-character bracket expression is read the same by every
    shell, so ``\*``, ``\?`` and ``\[`` become ``[*]``, ``[?]`` and ``[[]``,
    and any other escaped character is itself. An escaped backslash, or a
    backslash inside ``[...]``, has no spelling all of them agree on, so it
    is refused (:class:`UnportablePatternError`): ``expand=False`` sends such
    a name as written.

    >>> from otto.host.remote_path import _portable_glob
    >>> print(_portable_glob(r"/x/a\*?.log"), _portable_glob(r"\[1]*"), _portable_glob("[!a]*"))
    /x/a[*]?.log [[]1]* [!a]*
    """
    out: list[str] = []
    i = 0
    while i < len(text):
        c = text[i]
        if c == "\\":
            if i + 1 == len(text) or text[i + 1] == "\\":
                raise UnportablePatternError("a backslash that is part of the name")
            nxt = text[i + 1]
            out.append(f"[{nxt}]" if nxt in _GLOB_CHARS else nxt)
            i += 2
            continue
        if c == "[":
            end = _bracket_end(text, i)
            if end is None:
                out.append("[[]")
                i += 1
                continue
            if "\\" in text[i : end + 1]:
                raise UnportablePatternError("a backslash inside [...]")
            out.append(text[i : end + 1])
            i = end + 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _text(path: "PurePath | str") -> str:
    """Return *path* with ``/`` separators, whatever the controller's own are."""
    return path.as_posix() if isinstance(path, PurePath) else str(path)


def _plain_slashes(text: str) -> str:
    r"""Spell each escaped ``\/`` as ``/``, which is all it is to the shell.

    So an escaped absolute path is still absolute where the script decides
    whether to enter the base, and where ``default_dest_dir`` is joined.
    """
    return re.sub(r"\\(.)", lambda m: "/" if m[1] == "/" else m[0], text, flags=re.DOTALL)


def _word(path: "PurePath | str") -> _Word:
    text = _plain_slashes(_text(path))
    tilde: str | None = None
    rest = text
    if text.startswith("~"):
        end = text.find("/")
        name = text[1:] if end < 0 else text[1:end]
        if name == "" or _TILDE_NAME.match(name):
            tilde, rest = name, text[1 + len(name) :]
    return _Word(text=text, tilde=tilde, rest=rest, glob=_has_glob(rest))


def _escape_all(text: str) -> str:
    text = re.sub(r"([\\*?\[])", r"\\\1", text)
    return "\\" + text if text.startswith("~") else text


def escape(path: "PurePath | str") -> str:
    r"""Return *path* spelled so that expansion reads it back as exactly itself.

    >>> from otto.host.remote_path import escape
    >>> print(escape("/srv/drop[1]"), escape("~x"))
    /srv/drop\[1] \~x
    """
    return _escape_all(_text(path))


def keep_home(path: "PurePath | str") -> str:
    r"""Return *path* spelled so that only its leading ``~`` or ``~name`` expands.

    The reading of a path otto computed or was configured with: the home is
    the home, the rest is a name.

    >>> from otto.host.remote_path import keep_home
    >>> print(keep_home("~/drop[1]"), keep_home("/srv/*"), keep_home("~0/x"))
    ~/drop\[1] /srv/\* \~0/x
    """
    word = _word(path)
    if word.tilde is None:
        return _escape_all(word.text)
    prefix = word.text[: len(word.text) - len(word.rest)]
    return prefix + re.sub(r"([\\*?\[])", r"\\\1", word.rest)


def _pattern(path: "PurePath | str", mode: str) -> str:
    """Return the text the expansion reads for *path* under *mode* (see :func:`_mode`)."""
    if mode == "shell":
        return _text(path)
    return keep_home(path) if mode == "home" else escape(path)


def needs_expansion(path: "PurePath | str") -> bool:
    r"""Answer whether *path* holds a leading ``~``, a glob character or a backslash.

    >>> from otto.host.remote_path import needs_expansion
    >>> needs_expansion("/var/log/app.log"), needs_expansion("~/core"), needs_expansion("a\\*b")
    (False, True, True)
    """
    return not _word(path).literal


def expansion_command(path: "PurePath | str", *, base: str = HOME) -> str:
    """Return the command that prints what *path* names on the host, as octal bytes.

    A fixed ``sh -c`` script, with *base* and the pattern as its arguments
    (see ``_MATCH_SCRIPT``): the login shell only starts it, so its own
    dialect and options never decide a match, and nothing reaches a session
    the host keeps open. The answer is the home (empty without a ``~``) and
    then each match, every one NUL-terminated, through ``od``; read it with
    :func:`decode_answer`. A pattern that matches nothing prints the home
    alone; a relative pattern whose *base* cannot be entered exits 3. The
    glob's escapes are respelled by :func:`_portable_glob`, which raises
    :class:`UnportablePatternError` for one no shell spelling agrees on.

    >>> from otto.host.remote_path import expansion_command
    >>> expansion_command("~/a b/*.log").endswith("sh '~' '/a b/*.log'")
    True
    """
    word = _word(path)
    home = f"h=~{word.tilde}" if word.tilde is not None else "h="
    if not word.glob:
        return f"sh -c {shlex.quote(home + '; ' + _HOME_SCRIPT)}"
    script = f"{home}\n{_MATCH_SCRIPT}"
    pattern = _portable_glob(word.rest)
    return f"sh -c {shlex.quote(script)} sh {shlex.quote(base)} {shlex.quote(pattern)}"


_OCTAL_BYTE = re.compile(r"[0-3][0-7]{2}\Z")


def decode_answer(output: str) -> "list[str] | None":
    r"""Return the records :func:`expansion_command` printed, or ``None`` when they cannot be read.

    The answer follows the last ``otto-expansion:`` marker (anything a login
    shell printed before it is not the answer) and is ``od -bv`` lines: an
    octal offset, then octal bytes. Every offset must equal the bytes read so
    far, the last line is the total alone, and the bytes end in a NUL; an
    answer cut short or holding anything else is never guessed at.

    >>> from otto.host.remote_path import decode_answer
    >>> decode_answer("otto-expansion:0000000 057 141 012 142 000 057 143 000\n0000010\n")
    ['/a\nb', '/c']
    >>> decode_answer("sh: warning\notto-expansion:0000000 000\n0000001\n")
    ['']
    >>> decode_answer("otto-expansion:0000000 057 141\n0000002\n"), decode_answer("od: x")
    (None, None)
    """
    _, mark, answer = output.rpartition(_MARK)
    if not mark:
        return None
    raw = bytearray()
    lines = [line.split() for line in answer.splitlines() if line.strip()]
    for i, (offset, *octets) in enumerate(lines):
        last = i == len(lines) - 1
        if not offset.isdigit() or int(offset, 8) != len(raw) or bool(octets) == last:
            return None
        if not all(_OCTAL_BYTE.match(o) for o in octets):
            return None
        raw.extend(int(o, 8) for o in octets)
    if not raw.endswith(b"\0"):
        return None
    return [r.decode("utf-8", "surrogateescape") for r in bytes(raw[:-1]).split(b"\0")]


def _absolute(text: str) -> Path:
    """Return a printed path as a Path, with a home of ``/`` (``//x``) folded to ``/x``."""
    return Path(re.sub(r"\A//+", "/", text))


def _expanded_home(record: str) -> "str | None":
    """Return the home the script printed, or ``None`` where the shell left ``~name`` as written."""
    return record if record.startswith("/") else None


async def _expand_one(
    host: object, word: _Word, *, user: str | None, base: str, asked: str, dest: bool
) -> list[Path] | Result:
    """Return the paths *word* names on *host*, or an Error Result saying why there are none.

    A ``get`` source (*dest* false) that matches nothing is an error; a
    ``put`` destination is then the pattern as written, as the shell leaves
    an unmatched word (a directory the transfer is about to create).
    """
    if not word.needs_host:
        return [Path(_unescape(word.text))]
    try:
        command = expansion_command(word.text, base=base)
    except UnportablePatternError as e:
        return Result(
            status=Status.Error,
            msg=f"{word.text}: cannot be matched the same way on every shell ({e}); "
            "send the name as written with expand=False (--no-expand)",
        )
    from ..logger.mode import LogMode
    from .host import exec_own, refuse_unanswered_fact

    # QUIET, as every other fact probe: an octal dump is no one's reading.
    if user:
        result = await exec_own(host, command, log=LogMode.QUIET, user=user)
    else:
        result = await exec_own(host, command, log=LogMode.QUIET)
    refuse_unanswered_fact(result, host=str(getattr(host, "id", "")), asked=asked)
    if not result.status.is_ok:
        reason = result.output.strip() or f"exit status {result.retcode}"
        return Result(
            status=Status.Error, msg=f"{word.text}: could not expand on the host: {reason}"
        )
    records = decode_answer(result.output)
    if not records or (word.tilde is None and records[0]):
        return _unreadable(word, result.output)
    home = _expanded_home(records[0]) if word.tilde is not None else ""
    if word.glob:
        matches = records[1:]
        if any(not m.startswith("/") for m in matches):
            return _unreadable(word, result.output)
        if matches:
            return [_absolute(m) for m in matches]
        if not dest:
            return Result(status=Status.Error, msg=f"{word.text}: no match on the host")
    elif len(records) != 1:
        return _unreadable(word, result.output)
    if home is None:
        # No such user: the shell leaves `~name` as written, and so does otto.
        return [word.as_written]
    return [_absolute((home.rstrip("/") + _unescape(word.rest)) or "/")]


def _unreadable(word: _Word, output: str) -> Result:
    shown = output.strip()[:80]
    return Result(
        status=Status.Error,
        msg=f"{word.text}: could not expand on the host: its answer could not be read ({shown!r})",
    )


@dataclass
class SourceExpansion:
    """The sources a transfer moves, and how to report its result against the paths as passed.

    A path with no glob reports under the path as passed (``~/core``, not
    ``/home/me/core``); a glob reports each match under the absolute match,
    and a glob that matched nothing reports its failure under the pattern.
    """

    sources: list[Path]
    groups: list[tuple[Path, list[tuple[Path, Path]] | Result]] = field(default_factory=list)

    @property
    def trivial(self) -> bool:
        """Answer whether the result needs no re-keying: every source was transferred as passed."""
        return not self.groups

    @property
    def nothing_to_transfer(self) -> bool:
        """Answer whether every source failed to expand, so no transfer should run."""
        return not self.trivial and not self.sources

    def fold(self, result: Result) -> Result:
        r"""Return *result* keyed by the paths as passed, each failed expansion its own entry.

        Two sources that report under one key but moved different files (the
        glob ``a*`` matching a file named ``a\*``, and the escaped ``a\*``
        naming ``a*``) would hide one outcome behind the other, so that key
        is an error naming both instead.
        """
        from .transfer.base import aggregate_transfer

        if self.trivial:
            return result
        moved = result.value if isinstance(result.value, dict) else {}
        per_file: dict[Path, Result] = {}
        owner: dict[Path, Path] = {}
        for original, group in self.groups:
            if isinstance(group, Result):
                per_file.setdefault(original, group)
                continue
            for key, concrete in group:
                first = owner.setdefault(key, concrete)
                if first != concrete:
                    per_file[key] = Result(
                        status=Status.Error,
                        msg=f"{key}: names both {first} and {concrete}; "
                        f"transfer them in separate calls",
                    )
                    continue
                entry = moved.get(concrete)
                if entry is None:
                    entry = Result(status=result.status, msg=result.msg)
                per_file.setdefault(key, entry)
        return aggregate_transfer(per_file=per_file)

    def refused(self) -> Result:
        """Return the result of a transfer that had nothing left to move."""
        return self.fold(Result(status=Status.Success, value={}))


async def expand_sources(
    host: object,
    sources: list[Path],
    *,
    expand: bool,
    user: str | None = None,
    base: str = HOME,
) -> SourceExpansion:
    """Expand each of ``get``'s remote *sources* on *host*; see the module docstring.

    Under a dry run nothing is expanded: the preview shows the paths as
    passed, since finding what a pattern matches needs a command.

    Raises:
        ~otto.host.errors.HostUnreachableError: the host never answered an
            expansion, so whether a pattern matched is unknown.
    """
    # host.py is imported here, not at the top: this module must stay cheap
    # to import from every host family.
    from .host import is_dry_run

    mode = _mode(expand=expand)
    if mode == "none" or is_dry_run():
        return SourceExpansion(sources=list(sources))
    words = [(source, _word(_pattern(source, mode))) for source in sources]
    if all(word.literal or (mode == "home" and not word.needs_host) for _, word in words):
        return SourceExpansion(sources=list(sources))
    expansion = SourceExpansion(sources=[])
    seen: set[Path] = set()
    for source, word in words:
        if word.literal:
            expanded: list[Path] | Result = [source]
        else:
            asked = f"get({_text(source)!r})"
            expanded = await _expand_one(host, word, user=user, base=base, asked=asked, dest=False)
        if isinstance(expanded, Result):
            expansion.groups.append((source, expanded))
            continue
        pairs = [(p if word.glob else source, p) for p in expanded]
        expansion.groups.append((source, pairs))
        for p in expanded:
            if p not in seen:
                seen.add(p)
                expansion.sources.append(p)
    return expansion


def _join(prefix: str, rest: str) -> str:
    """Join two patterns as ``Path(prefix) / rest`` joins paths: an absolute *rest* wins."""
    if rest.startswith("/") or prefix in ("", "."):
        return rest
    if rest in ("", "."):
        return prefix
    return prefix.rstrip("/") + "/" + rest if prefix.rstrip("/") else "/" + rest


async def expand_dest(
    host: object,
    dest: Path,
    *,
    expand: bool,
    user: str | None = None,
    base: str = HOME,
    default: "PurePath | None" = None,
) -> Path | Result:
    """Expand ``put``'s remote *dest* on *host*: the one path it names, or an Error Result.

    A glob must match exactly one path, as the shell's ``scp -t`` needed one
    target; one that matches nothing is the pattern as written, a directory
    the transfer creates. With *default* (a unix host's ``default_dest_dir``)
    a relative *dest* that does not start with ``~`` is joined under it, the
    default read as otto's own path: its leading ``~`` is the home, even with
    *expand* false, and the rest is a name. Under a dry run nothing is
    looked up, and *dest* is returned as it would be sent.

    Raises:
        ~otto.host.errors.HostUnreachableError: the host never answered the
            expansion.
    """
    from .host import is_dry_run  # here, not at the top: see expand_sources

    pattern = _plain_slashes(_pattern(dest, _mode(expand=expand)))
    if default is not None and _word(pattern).tilde is None:
        pattern = _join(keep_home(default), pattern)
    word = _word(pattern)
    if is_dry_run() or not word.needs_host:
        return word.as_written
    asked = f"put(dest={_text(dest)!r})"
    expanded = await _expand_one(host, word, user=user, base=base, asked=asked, dest=True)
    if isinstance(expanded, Result):
        return expanded
    if len(expanded) != 1:
        shown = ", ".join(str(p) for p in expanded[:_SHOWN])
        more = ", ..." if len(expanded) > _SHOWN else ""
        return Result(
            status=Status.Error,
            msg=f"{_text(dest)}: matches {len(expanded)} paths ({shown}{more}); "
            f"a destination is one path",
        )
    return expanded[0]


def dest_refused(sources: list[Path], refusal: Result) -> Result:
    """Return a ``put`` whose destination did not expand: every source fails with that reason."""
    from .transfer.base import aggregate_transfer

    return aggregate_transfer(per_file=dict.fromkeys(sources, refusal))


EMBEDDED_HAS_NO_SHELL = "an embedded host has no POSIX shell to expand it"
FTP_IS_ANOTHER_LOGIN = (
    "the ftp transfer logs in with its own credentials, and may see another "
    "filesystem than the shell that would expand it"
)


def refuse_expansion(
    host_name: str, verb: str, paths: "list[Path]", *, why: str, expand: bool = True
) -> None:
    """Refuse a ``~``, glob or backslash where no shell can expand it for the transfer.

    Only a caller's path read as the shell would (*expand*, outside
    :func:`literal_paths`) is refused. otto's own paths go as written there,
    as they always did. A path that is not refused is sent as written.

    Raises:
        NotImplementedError: a path in *paths* needs expanding.
    """
    if _mode(expand=expand) != "shell":
        return
    for path in paths:
        if needs_expansion(path):
            raise NotImplementedError(
                f"{host_name}: {verb} path {_text(path)!r} needs a shell to expand its "
                f"'~', glob or backslash, and {why}; pass the literal path, or "
                f"expand=False (--no-expand) to send it as written"
            ) from None
