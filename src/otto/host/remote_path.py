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

``expand=False`` on ``get``/``put`` skips all of this. Every path otto
itself passes (a walked tree, a haul of globbed logs, a staging path) is a
real name that must not be read as a pattern, so it goes with
:func:`literally`.
"""

import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import TypedDict

from ..result import Result
from ..utils import Status
from .host import _takes_own, exec_own, is_dry_run, refuse_unanswered_fact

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

_SHOWN = 3
"""How many matches a refused ``put`` destination names before ``...``."""

_NEWLINE_EXIT = 4

_MATCH_SCRIPT = """set +f; IFS=
nl='
'
if [ "$1" = '~' ]; then cd || exit 3; else cd -- "$1" || exit 3; fi
p=$2
for f in "$h"$p; do
  if [ -e "$f" ] || [ -L "$f" ]; then
    case $f in *"$nl"*) printf 'a match holds a newline\\n'; exit 4;; esac
    case $f in /*) ;; *) case $PWD in /) f=/$f;; *) f=$PWD/$f;; esac;; esac
    printf '%s\\n' "$f"
  fi
done"""
"""Print each match of ``"$h"$2`` under ``$1``, as an absolute path, one per line.

``$2`` unquoted with ``IFS`` empty is matched as a pattern and never split or
run; ``"$h"``, the home in front of it, is quoted, so a ``*`` in a home's own
name matches only itself. Each match is printed absolute, so every backend
reads the same file whatever its own working directory. A name holding a
newline cannot be told apart from two names here, so it refuses the source.
"""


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


def _text(path: "PurePath | str") -> str:
    """Return *path* with ``/`` separators, whatever the controller's own are."""
    return path.as_posix() if isinstance(path, PurePath) else str(path)


def _word(path: "PurePath | str") -> _Word:
    text = _text(path)
    tilde: str | None = None
    rest = text
    if text.startswith("~"):
        end = text.find("/")
        name = text[1:] if end < 0 else text[1:end]
        if name == "" or _TILDE_NAME.match(name):
            tilde, rest = name, text[1 + len(name) :]
    return _Word(text=text, tilde=tilde, rest=rest, glob=_has_glob(rest))


def _absolute(text: str) -> Path:
    """Return a printed path as a Path, with a home of ``/`` (``//x``) folded to ``/x``."""
    return Path(re.sub(r"\A//+", "/", text))


class Literally(TypedDict, total=False):
    """The keywords :func:`literally` returns: ``expand``, or none."""

    expand: bool


def literally(method: object) -> Literally:
    """Return the keyword that sends a path otto computed as written: ``expand=False`` where taken.

    For otto's own ``get``/``put`` calls with a real name (a walked tree's
    file, a ``glob`` match, a staging path), which a ``[`` or ``*`` must not
    turn into a pattern. A custom family whose *method* does not declare
    ``expand`` never expands, so it gets no keyword it did not ask for:
    ``host.get(paths, dest, **literally(host.get))``.
    """
    return Literally(expand=False) if _takes_own(method, "expand") else Literally()


def escape(path: "PurePath | str") -> str:
    r"""Return *path* spelled so that expansion reads it back as exactly itself.

    For a prefix otto joins in front of a caller's path, such as a host's
    ``default_dest_dir``: config, not a pattern.

    >>> from otto.host.remote_path import escape
    >>> print(escape("/srv/drop[1]"), escape("~x"))
    /srv/drop\[1] \~x
    """
    text = re.sub(r"([\\*?\[])", r"\\\1", _text(path))
    return "\\" + text if text.startswith("~") else text


def needs_expansion(path: "PurePath | str") -> bool:
    r"""Answer whether *path* holds a leading ``~``, a glob character or a backslash.

    >>> from otto.host.remote_path import needs_expansion
    >>> needs_expansion("/var/log/app.log"), needs_expansion("~/core"), needs_expansion("a\\*b")
    (False, True, True)
    """
    return not _word(path).literal


def expansion_command(path: "PurePath | str", *, base: str = HOME) -> str:
    """Return the command that prints what *path* names on the host, one absolute path per line.

    A fixed ``sh -c`` script, with *base* and the pattern as its arguments
    (see ``_MATCH_SCRIPT``): the login shell only starts it, so its own
    dialect and options never decide a match, and nothing reaches a session
    the host keeps open. A pattern that matches nothing prints nothing; a
    match whose name holds a newline exits 4.

    >>> from otto.host.remote_path import expansion_command
    >>> expansion_command("~/a b/*.log").endswith("sh '~' '/a b/*.log'")
    True
    """
    word = _word(path)
    home = f"h=~{word.tilde}" if word.tilde is not None else "h="
    if not word.glob:
        script = home + "; printf '%s\\n' \"$h\""
        return f"sh -c {shlex.quote(script)}"
    script = f"{home}\n{_MATCH_SCRIPT}"
    return f"sh -c {shlex.quote(script)} sh {shlex.quote(base)} {shlex.quote(word.rest)}"


async def _expand_one(
    host: object, word: _Word, *, user: str | None, base: str, asked: str
) -> list[Path] | Result:
    """Return the paths *word* names on *host*, or an Error Result saying why there are none."""
    if not word.needs_host:
        return [Path(_unescape(word.text))]
    command = expansion_command(word.text, base=base)
    result = await (exec_own(host, command, user=user) if user else exec_own(host, command))
    refuse_unanswered_fact(result, host=str(getattr(host, "id", "")), asked=asked)
    if not result.status.is_ok:
        if result.retcode == _NEWLINE_EXIT:
            reason = "a match holds a newline, which a transfer cannot name; pass it with --no-expand"
        else:
            reason = result.output.strip() or f"exit status {result.retcode}"
        return Result(
            status=Status.Error, msg=f"{word.text}: could not expand on the host: {reason}"
        )
    lines = [line for line in result.output.splitlines() if line]
    if word.glob:
        if not lines:
            return Result(status=Status.Error, msg=f"{word.text}: no match on the host")
        return [_absolute(line) for line in lines]
    if not lines or lines[0].startswith("~"):
        # No such user: the shell leaves `~name` as written, and so does otto.
        return [Path(word.text[: len(word.text) - len(word.rest)] + _unescape(word.rest))]
    return [_absolute((lines[0].rstrip("/") + _unescape(word.rest)) or "/")]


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
    if not expand or is_dry_run() or all(_word(s).literal for s in sources):
        return SourceExpansion(sources=list(sources))
    expansion = SourceExpansion(sources=[])
    seen: set[Path] = set()
    for source in sources:
        word = _word(source)
        if word.literal:
            expanded: list[Path] | Result = [source]
        else:
            asked = f"get({word.text!r})"
            expanded = await _expand_one(host, word, user=user, base=base, asked=asked)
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


async def expand_dest(
    host: object,
    dest: Path,
    *,
    expand: bool,
    user: str | None = None,
    base: str = HOME,
) -> Path | Result:
    """Expand ``put``'s remote *dest* on *host*: the one path it names, or an Error Result.

    A glob must match exactly one path, as the shell's ``scp -t`` needed one
    target. Under a dry run, or with *expand* false, *dest* is returned as passed.

    Raises:
        ~otto.host.errors.HostUnreachableError: the host never answered the
            expansion.
    """
    word = _word(dest)
    if not expand or is_dry_run() or word.literal:
        return dest
    asked = f"put(dest={word.text!r})"
    expanded = await _expand_one(host, word, user=user, base=base, asked=asked)
    if isinstance(expanded, Result):
        return expanded
    if len(expanded) != 1:
        shown = ", ".join(str(p) for p in expanded[:_SHOWN])
        more = ", ..." if len(expanded) > _SHOWN else ""
        return Result(
            status=Status.Error,
            msg=f"{word.text}: matches {len(expanded)} paths ({shown}{more}); "
            f"a destination is one path",
        )
    return expanded[0]


def dest_refused(sources: list[Path], refusal: Result) -> Result:
    """Return a ``put`` whose destination did not expand: every source fails with that reason."""
    from .transfer.base import aggregate_transfer

    return aggregate_transfer(per_file=dict.fromkeys(sources, refusal))


def leads_with_tilde(path: Path) -> bool:
    """Answer whether *path* starts with a ``~`` the shell would expand."""
    return _word(path).tilde is not None


EMBEDDED_HAS_NO_SHELL = "an embedded host has no POSIX shell to expand it"
FTP_IS_ANOTHER_LOGIN = (
    "the ftp transfer logs in with its own credentials, and may see another "
    "filesystem than the shell that would expand it"
)


def refuse_expansion(host_name: str, verb: str, paths: "list[Path]", *, why: str) -> None:
    """Refuse a ``~``, glob or backslash where no shell can expand it for the transfer.

    Raises:
        NotImplementedError: a path in *paths* needs expanding.
    """
    for path in paths:
        if needs_expansion(path):
            raise NotImplementedError(
                f"{host_name}: {verb} path {_text(path)!r} needs a shell to expand its "
                f"'~', glob or backslash, and {why}; pass the literal path, or "
                f"expand=False (--no-expand) to send it as written"
            ) from None
