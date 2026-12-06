r"""Shell-like expansion of the remote path in ``get`` and ``put``.

A remote path in a transfer is read the way the host's shell reads one word,
which is what legacy scp gave every caller by handing the path to that shell:

- a leading ``~`` or ``~name`` is the home directory of the transfer's user
  or of *name*; a ``~name`` for no such user stays as written;
- ``*``, ``?`` and ``[...]`` match names on the host, in the shell's order;
- a backslash makes the next character literal (``a\*b`` is the file ``a*b``).

Nothing else the shell does applies: no splitting on spaces, no variables, no
command substitution. The host's shell expands only the parts above, and the
pattern reaches it as data in a variable, never as script text, so a space,
``;`` or ``$(...)`` in a path is part of the name. A path with no ``~``, glob
character or backslash costs nothing: it is transferred as it stands.

``expand=False`` on ``get``/``put`` skips all of this. Every path otto
itself passes (a walked tree, a haul of globbed logs, a staging path) is a
real name that must not be read as a pattern, so it goes with
:func:`literally`.
"""

import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, TypedDict

from ..result import Result
from ..utils import Status
from .host import _takes_own, exec_own, is_dry_run, refuse_unanswered_fact

Base = Literal["home", "root"] | None
"""Where a relative path starts: the user's home (``scp``/``sftp``), ``/``
(``docker cp``), or the process's own working directory (a local host)."""

_CD = {"home": "cd && ", "root": "cd / && ", None: ""}

_TILDE_NAME = re.compile(r"[A-Za-z0-9._][A-Za-z0-9._-]*\Z")
"""A login name the shell's tilde expansion looks up, spelled with characters
that need no quoting, so ``~name`` can be written into the command as is."""

_GLOB_CHARS = frozenset("*?[")

_SHOWN = 3
"""How many matches a refused ``put`` destination names before ``...``."""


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


def _word(path: "Path | str") -> _Word:
    text = str(path)
    tilde: str | None = None
    rest = text
    if text.startswith("~"):
        end = text.find("/")
        name = text[1:] if end < 0 else text[1:end]
        if name == "" or _TILDE_NAME.match(name):
            tilde, rest = name, text[1 + len(name) :]
    return _Word(text=text, tilde=tilde, rest=rest, glob=_has_glob(rest))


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


def needs_expansion(path: "Path | str") -> bool:
    r"""Answer whether *path* holds a leading ``~``, a glob character or a backslash.

    >>> from otto.host.remote_path import needs_expansion
    >>> needs_expansion("/var/log/app.log"), needs_expansion("~/core"), needs_expansion("a\\*b")
    (False, True, True)
    """
    return not _word(path).literal


def expansion_command(path: "Path | str", *, base: Base = "home") -> str:
    r"""Return the command that prints what *path* expands to on the host, one path per line.

    It runs in a subshell, so its ``IFS`` and ``cd`` never reach a session
    the host keeps open. A glob is matched by an unquoted ``$p`` with ``IFS``
    empty, which the shell expands as a pattern and never splits or runs;
    the home directory is the quoted ``"$h"`` in front of it, so a ``*`` in a
    home's own name matches only itself. A pattern that matches nothing
    prints nothing.

    >>> from otto.host.remote_path import expansion_command
    >>> print(expansion_command("~/a b/*.log"))  # doctest: +NORMALIZE_WHITESPACE
    (cd && IFS=; h=~; p='/a b/*.log'; for f in "$h"$p; do if [ -e "$f" ] || [ -L "$f" ];
    then printf '%s\n' "$f"; fi; done)
    """
    word = _word(path)
    home = f"~{word.tilde}" if word.tilde is not None else ""
    if not word.glob:
        return f"(h={home}; printf '%s\\n' \"$h\")"
    return (
        f"({_CD[base]}IFS=; h={home}; p={shlex.quote(word.rest)}; "
        'for f in "$h"$p; do if [ -e "$f" ] || [ -L "$f" ]; '
        "then printf '%s\\n' \"$f\"; fi; done)"
    )


async def _expand_one(
    host: object, word: _Word, *, user: str | None, base: Base, asked: str
) -> list[Path] | Result:
    """Return the paths *word* names on *host*, or an Error Result saying why there are none."""
    if word.tilde is None and not word.glob:
        return [Path(_unescape(word.text))]
    command = expansion_command(word.text, base=base)
    result = await (exec_own(host, command, user=user) if user else exec_own(host, command))
    refuse_unanswered_fact(result, host=str(getattr(host, "id", "")), asked=asked)
    if not result.status.is_ok:
        reason = result.output.strip() or f"exit status {result.retcode}"
        return Result(
            status=Status.Error, msg=f"{word.text}: could not expand on the host: {reason}"
        )
    lines = [line for line in result.output.splitlines() if line]
    if word.glob:
        if not lines:
            return Result(status=Status.Error, msg=f"{word.text}: no match on the host")
        return [Path(line) for line in lines]
    home = lines[0] if lines else word.text[: len(word.text) - len(word.rest)]
    return [Path(home + _unescape(word.rest))]


@dataclass
class SourceExpansion:
    """The sources a transfer moves, and how to report its result against the paths as passed.

    A path with no glob reports under the path as passed (``~/core``, not
    ``/home/me/core``); a glob reports each match under the match itself, and
    a glob that matched nothing reports its failure under the pattern.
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
        """Return *result* keyed by the paths as passed, each failed expansion its own entry."""
        from .transfer.base import aggregate_transfer

        if self.trivial:
            return result
        moved = result.value if isinstance(result.value, dict) else {}
        per_file: dict[Path, Result] = {}
        for original, group in self.groups:
            if isinstance(group, Result):
                per_file.setdefault(original, group)
                continue
            for key, concrete in group:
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
    base: Base = "home",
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
    base: Base = "home",
) -> Path | Result:
    """Expand ``put``'s remote *dest* on *host*: the one directory it names, or an Error Result.

    A glob must match exactly one path, as the shell's ``scp -t`` needed one
    target. Under a dry run, or with *expand* false, *dest* is returned as passed.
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
            f"a destination is one directory",
        )
    return expanded[0]


def dest_refused(sources: list[Path], refusal: Result) -> Result:
    """Return a ``put`` whose destination did not expand: every source fails with that reason."""
    from .transfer.base import aggregate_transfer

    return aggregate_transfer(per_file=dict.fromkeys(sources, refusal))


def leads_with_tilde(path: Path) -> bool:
    """Answer whether *path* starts with a ``~`` the shell would expand."""
    return _word(path).tilde is not None


def refuse_expansion(host_name: str, verb: str, paths: "list[Path]") -> None:
    """Refuse a ``~``, glob or backslash on a host with no POSIX shell to expand it.

    Raises:
        NotImplementedError: a path in *paths* needs expanding.
    """
    for path in paths:
        if needs_expansion(path):
            raise NotImplementedError(
                f"{host_name}: {verb} path {str(path)!r} needs a shell to expand its "
                f"'~', glob or backslash, and an embedded host has none; pass the "
                f"literal path, or expand=False (--no-expand) to send it as written"
            ) from None
