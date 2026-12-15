"""Move a project's ``[[products]]`` / ``[[dev_tools]]`` arrays into list files (#2118).

``otto init --migrate-declared`` (:func:`migrate`) writes each array as
``.otto/<seam>.jsonnet`` (``.json`` where no Jsonnet binding is installed), a
flat list of the same entries in the same order, then removes the arrays
from ``settings.toml``. Removed with the arrays in otto 0.26.0.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from typing_extensions import final

from .scope import TOML_SETTINGS_PATH, Seam, toml_list_keys

if TYPE_CHECKING:
    from collections.abc import Collection

    from ..declared import DeclaredEntry
    from .declared_lists import DeclaredScope

ListFormat = Literal["json", "jsonnet"]
"""The format :func:`migrate` writes a list file in."""


@final
@dataclass(frozen=True)
class MigrationReport:
    """What :func:`migrate` wrote, or under a dry run would write."""

    written: "dict[Seam, Path]"
    """Each migrated seam's list file."""
    format: ListFormat
    """``"jsonnet"`` when a Jsonnet binding is installed, else ``"json"``."""
    text: "dict[Seam, str]"
    """Each list file's content, indented JSON (which is Jsonnet too), each secret as written."""
    shown: "dict[Seam, str]"
    """Each list file's content as it may be printed, :attr:`text` with each secret value
    shown as ``<redacted>`` (:func:`~otto.models.base.redacted_copy`)."""
    settings: Path
    """The project's ``settings.toml``."""
    settings_diff: str
    """The change to :attr:`settings`, as a unified diff that may be printed.

    A statement holding a secret, removed or kept, shows its value as ``<redacted>``."""


def migrate(root: Path, *, dry_run: bool) -> MigrationReport:
    """Move the ``[[products]]`` / ``[[dev_tools]]`` arrays of the project at *root* to list files.

    In order, everything checked before anything is written:

    1. ``settings.toml`` is read and parsed, and its entries compiled as the
       loader compiles them (which refuses a list declared twice, an
       existing target file among them);
    2. each array present is serialized as indented JSON, keys in TOML order,
       a secret value as its plain text;
    3. the new settings (the arrays removed, every other line and comment
       kept) must compile, hold every other key unchanged, and each list's
       text must read back as the array's entries;
    4. under *dry_run*, the report is returned here: what it may print (its
       :attr:`~MigrationReport.shown` lists and its diff) shows each secret
       value as ``<redacted>``;
    5. each list file is created, never replacing one;
    6. each is read back as bootstrap reads it (a ``.jsonnet`` file is the
       guarded render), and must equal the array's entries;
    7. ``settings.toml`` is read again and must still hold the bytes step 1
       read (an edit made meanwhile is refused: ``"<settings> changed during
       migration; nothing migrated"``);
    8. ``settings.toml`` is replaced, last.

    A failure in steps 5 to 8 re-raises. Before ``settings.toml`` is
    replaced, it also removes the files this run created, each only while
    it still holds what this run wrote, and ``settings.toml`` keeps its
    bytes. Once the replace has happened (a failure late in step 8, an
    interrupt included), the new settings and the list files both stay: the
    lists are then the only home of the entries.

    The root spelling the entries are compiled and read at, and the view a
    ``.jsonnet`` file renders under, are
    :func:`~otto.config.declared_lists.declared_scope`'s: the doctor's.

    Settings that declare no array (a project already migrated) are left
    alone: the report's :attr:`~MigrationReport.written` is empty.

    Raises:
        ValueError: The settings do not load, or declare a list twice; or a
            check failed (``"migration check failed: ..."``).
        FileExistsError: A target file appeared after the checks.
        OSError: A file could not be read or written.
    """
    from ..models.base import failure_reason, load_toml_settings
    from .declared_lists import declared_scope
    from .project import compile_settings

    settings = root.absolute() / TOML_SETTINGS_PATH
    old_bytes = settings.read_bytes()
    old_text = old_bytes.decode()
    old_data = load_toml_settings(old_text)
    seams = toml_list_keys(old_data)
    fmt = _list_format()
    if not seams:
        return MigrationReport(
            written={}, format=fmt, text={}, shown={}, settings=settings, settings_diff=""
        )
    scope = declared_scope(root)
    old = compile_settings(old_data, scope.root)
    expected: dict[Seam, list[DeclaredEntry]] = {
        seam: getattr(old, f"declared_{seam}") for seam in seams
    }
    text = {seam: _list_text(old_data[seam], seam=seam, settings=settings) for seam in seams}
    targets: dict[Seam, Path] = {seam: _target(scope.root, seam=seam, fmt=fmt) for seam in seams}
    new_text = _without_arrays(old_text, seams=seams)
    try:
        new_data = load_toml_settings(new_text)
        compile_settings(new_data, scope.root)
    except ValueError as e:
        raise ValueError(
            f"migration check failed: {settings} without the arrays does not load: "
            f"{failure_reason(e)}"
        ) from None
    if new_data != {key: value for key, value in old_data.items() if key not in seams}:
        raise ValueError(
            f"migration check failed: removing the arrays would change other settings in {settings}"
        )
    _staged_check(text, targets, expected=expected, owner=old.name, root=scope.root)
    report = MigrationReport(
        written=targets,
        format=fmt,
        text=text,
        shown={seam: _shown(content) for seam, content in text.items()},
        settings=settings,
        settings_diff=_diff(old_text, new_text, settings),
    )
    if dry_run:
        return report
    _write(report, old=old_bytes, new_text=new_text, expected=expected, scope=scope)
    return report


def _list_format() -> ListFormat:
    """``"jsonnet"`` when a Jsonnet binding loads, else ``"json"``."""
    from ..templating import render
    from ..templating.errors import TemplatingUnavailableError

    try:
        render.load_binding()
    except TemplatingUnavailableError:
        return "json"
    return "jsonnet"


def _target(root: Path, *, seam: Seam, fmt: ListFormat) -> Path:
    """Return *seam*'s default list file in *fmt*: one of its default candidates.

    The candidates are :func:`~otto.config.scope.default_candidates`'s.
    """
    from .scope import default_candidates

    jsonnet, json_path = default_candidates(root, seam=seam)
    return jsonnet if fmt == "jsonnet" else json_path


def _list_text(objects: Any, *, seam: Seam, settings: Path) -> str:
    """Return *objects*, the *seam* array as parsed, as indented JSON in its own key order.

    A secret value (wrapped by :func:`~otto.models.base.load_toml_settings`)
    is written as its plain text, as the TOML held it.
    """
    import json

    from pydantic import SecretStr

    from ..declared import toml_origin

    def plain(value: object) -> object:
        if isinstance(value, SecretStr):
            return value.get_secret_value()
        raise TypeError(f"a {type(value).__name__} value is not JSON")

    try:
        dumped = json.dumps(objects, indent=2, ensure_ascii=False, allow_nan=False, default=plain)
    except (TypeError, ValueError) as e:
        raise ValueError(
            f"{settings}: {toml_origin(seam)} holds a value JSON cannot: {e}"
        ) from None
    return dumped + "\n"


def _shown(text: str) -> str:
    """Return *text*, a list file's JSON, as it may be printed: each secret value redacted."""
    import json

    from ..models.base import redacted_copy

    shown = redacted_copy(json.loads(text)).document
    return json.dumps(shown, indent=2, ensure_ascii=False) + "\n"


def _without_arrays(text: str, *, seams: "Collection[str]") -> str:
    """Return the settings *text* without the *seams* arrays, every other line and comment kept.

    Removed: each ``[[<seam>]]`` table (and its ``[<seam>.<sub>]`` tables)
    from its header through its last key, with the comments between its
    keys; and a top-level ``<seam> = [...]`` statement, all its lines. Kept:
    everything else, so the comments after a table's last key, which belong
    to what follows, stay. A blank line left right after another by a
    removal is dropped.

    The scan reads TOML's line structure (headers, statements, multi-line
    strings and arrays), not its values; :func:`migrate` checks the result
    parses to the same settings without the arrays.
    """
    lines = _lines(text)
    removed = _removed_lines(lines, seams=seams)
    kept: list[str] = []
    gap = False
    for line, gone in zip(lines, removed, strict=True):
        if gone:
            gap = True
            continue
        if gap and not line.strip() and (not kept or not kept[-1].strip()):
            continue
        kept.append(line)
        gap = False
    return "".join(kept)


def _lines(text: str) -> list[str]:
    """Return *text*'s lines, each with its newline: TOML ends a line there and nowhere else.

    Not :meth:`str.splitlines`, which also splits at NEL, LINE SEPARATOR
    (U+2028) and the like, characters a TOML string or comment may hold.
    """
    parts = text.split("\n")
    return [part + "\n" for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def _removed_lines(lines: list[str], *, seams: "Collection[str]") -> list[bool]:
    """Return, per line of *lines*, whether :func:`_without_arrays` removes it."""
    removed = [False] * len(lines)
    scanner = _Scanner()
    top_level = True
    section: list[int] = []  # a seam table's header, then the last line of its last statement
    owned = False  # the statement being continued is a top-level seam array

    def close_section() -> None:
        if section:
            for i in range(section[0], section[-1] + 1):
                removed[i] = True
            section.clear()

    for i, line in enumerate(lines):
        if scanner.continuing:
            scanner.feed(line)
            if section:
                section[1:] = [i]
            removed[i] = removed[i] or owned
            continue
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("["):
            close_section()
            top_level = False
            owned = False
            if _first_key(stripped.lstrip("[").lstrip()) in seams:
                section.append(i)
            continue
        scanner.feed(line)
        owned = top_level and _first_key(stripped) in seams
        removed[i] = owned
        if section:
            section[1:] = [i]
    close_section()
    return removed


def _first_key(text: str) -> str:
    """Return the first segment of the key *text* starts with, unquoted."""
    if text[:1] in ('"', "'"):
        end = text.find(text[0], 1)
        return text[1:end] if end > 0 else text
    end = 0
    while end < len(text) and (text[end].isalnum() or text[end] in "_-"):
        end += 1
    return text[:end]


class _Scanner:
    """Follow a TOML statement across lines: open multi-line strings and brackets."""

    def __init__(self) -> None:
        self.quote = ""
        self.depth = 0

    @property
    def continuing(self) -> bool:
        """Whether the next line continues the statement fed last."""
        return bool(self.quote) or self.depth > 0

    def feed(self, line: str) -> None:
        """Advance over *line*, a statement's line or a continuation of one."""
        i = 0
        while i < len(line):
            if self.quote:
                if self.quote == '"""' and line[i] == "\\":
                    i += 2
                elif line.startswith(self.quote, i):
                    # Up to two more quotes close it too: they end the
                    # string's content (`"""say "hi""""`).
                    i += 3
                    for _ in range(2):
                        if line[i : i + 1] == self.quote[0]:
                            i += 1
                    self.quote = ""
                else:
                    i += 1
                continue
            c = line[i]
            if c == "#":
                return
            if line.startswith(('"""', "'''"), i):
                self.quote = line[i : i + 3]
                i += 3
            elif c == '"':
                i = _string_end(line, i, escapes=True)
            elif c == "'":
                i = _string_end(line, i, escapes=False)
            else:
                self.depth += (c in "[{") - (c in "]}")
                i += 1


def _string_end(line: str, start: int, *, escapes: bool) -> int:
    """Return the index after the one-line string opening at *line*[*start*]."""
    i = start + 1
    while i < len(line) and line[i] != line[start]:
        i += 2 if escapes and line[i] == "\\" else 1
    return i + 1


def _diff(old: str, new: str, settings: Path) -> str:
    """Return the change from *old* to *new*, the text of *settings*, as a unified diff.

    Both sides are :func:`_redacted`, so neither a removed line nor a kept
    one shown around it prints a secret.
    """
    import difflib

    return "".join(
        difflib.unified_diff(
            _redacted(_lines(old)),
            _redacted(_lines(new)),
            fromfile=str(settings),
            tofile=str(settings),
        )
    )


def _redacted(lines: list[str]) -> list[str]:
    """Return the settings *lines* as they may be printed: each secret statement as one line.

    A statement holds a secret when it, parsed alone, or the table its
    header opens, holds one (:func:`~otto.models.base.holds_secret`, the
    one rule); a statement that does not parse alone is treated as one. It
    prints as its key, then ``= <redacted>``; its continuation lines are left
    out. Every other line is kept as it is.
    """
    import tomli

    from ..models.base import REDACTED, holds_secret

    def secret(text: str) -> bool:
        try:
            return holds_secret(tomli.loads(text))
        except tomli.TOMLDecodeError:
            return True

    shown: list[str] = []
    in_secret_table = False
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "[")):
            if stripped.startswith("["):
                in_secret_table = secret(stripped + "\n")
            shown.append(line)
            i += 1
            continue
        end = _statement_end(lines, i)
        if in_secret_table or secret("".join(lines[i:end]) + "\n"):
            shown.append(f"{_key_text(line)} = {REDACTED}\n")
        else:
            shown.extend(lines[i:end])
        i = end
    return shown


def _statement_end(lines: list[str], start: int) -> int:
    """Return the index after the last line of the statement opening at *lines*[*start*]."""
    scanner = _Scanner()
    scanner.feed(lines[start])
    end = start + 1
    while scanner.continuing and end < len(lines):
        scanner.feed(lines[end])
        end += 1
    return end


def _key_text(line: str) -> str:
    """Return the key of the statement *line* opens, as written, indentation kept."""
    i = 0
    quote = ""
    while i < len(line):
        c = line[i]
        if quote:
            if c == quote:
                quote = ""
        elif c in ('"', "'"):
            quote = c
        elif c == "=":
            break
        i += 1
    return line[:i].rstrip()


def _staged_check(
    text: "dict[Seam, str]",
    targets: "dict[Seam, Path]",
    *,
    expected: "dict[Seam, list[DeclaredEntry]]",
    owner: str,
    root: Path,
) -> None:
    """Refuse a list whose *text* would not read back as its *expected* entries."""
    import json

    from .declared_lists import entries_from_objects

    for seam, content in text.items():
        got = entries_from_objects(
            json.loads(content), seam=seam, owner=owner, root=root, origin=targets[seam]
        )
        _same(got, expected[seam], target=targets[seam], seam=seam)


def _same(
    got: "list[DeclaredEntry]", expected: "list[DeclaredEntry]", *, target: Path, seam: Seam
) -> None:
    """Refuse *got*, the entries *target* reads as, unless they equal *seam*'s array's."""
    from ..declared import toml_origin

    if got != expected:
        raise ValueError(
            f"migration check failed: {target} reads as {len(got)} entries "
            f"that differ from the {len(expected)} in {toml_origin(seam)}"
        )


def _write(
    report: MigrationReport,
    *,
    old: bytes,
    new_text: str,
    expected: "dict[Seam, list[DeclaredEntry]]",
    scope: "DeclaredScope",
) -> None:
    """Create the list files, read them back as bootstrap does, then replace the settings.

    Each list file gets ``settings.toml``'s mode (and owner, as root). Just
    before the replace, ``settings.toml`` must still hold *old*, the bytes
    :func:`migrate` read: an edit made while the lists were written and read
    back is refused, never overwritten. (An edit in the instant between
    that read and the replace is not seen.)

    On any failure, ``KeyboardInterrupt`` included, the failure is
    re-raised after the list files this call wrote are removed, unless
    ``settings.toml`` already holds the new text (the failure came after
    the replace): the lists are then the only home of the entries, and stay.
    Each file is recorded before it is published, so an interrupt between
    its link and its write's return still removes it, and removed only
    while it holds the bytes this call wrote; a file another writer put
    there first (the exclusive create refused) is never recorded.
    """
    import contextlib

    from ..models.base import load_toml_settings
    from ..utils import atomic_write_bytes
    from .declared_lists import DeclaredCheck
    from .project import compile_settings

    published: dict[Path, bytes] = {}
    stat = report.settings.stat()
    try:
        for seam, path in report.written.items():
            payload = report.text[seam].encode()
            published[path] = payload  # before the write: its link may land, its return not
            try:
                # settings.toml's mode: a list holds what the settings held.
                atomic_write_bytes(path, payload, exclusive=True, preserve=stat)
            except FileExistsError:
                del published[path]  # another writer's file: never this run's to remove
                raise
        check = DeclaredCheck(
            root=scope.root,
            settings=compile_settings(load_toml_settings(new_text), scope.root),
            view=scope.view,
        )
        for seam, path in report.written.items():
            _same(check.read(seam), expected[seam], target=path, seam=seam)
        _refuse_if_changed(report.settings, old=old)
        atomic_write_bytes(report.settings, new_text.encode(), preserve=stat)
    except BaseException:
        if _holds(report.settings, new_text.encode()):
            raise  # the settings were replaced: they now need the lists
        for path, payload in published.items():
            if _holds(path, payload):
                with contextlib.suppress(OSError):  # the original failure is the one to report
                    path.unlink()
        raise


def _refuse_if_changed(settings: Path, *, old: bytes) -> None:
    """Refuse to replace *settings* unless it still holds *old*, the bytes the migration read."""
    if not _holds(settings, old):
        raise ValueError(f"{settings} changed during migration; nothing migrated")


def _holds(path: Path, payload: bytes) -> bool:
    """Whether the file at *path* holds exactly *payload*; ``False`` when it cannot be read."""
    try:
        return path.read_bytes() == payload
    except OSError:
        return False
