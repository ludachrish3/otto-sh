"""The user-level ``~/.otto/settings.toml`` (spec 2026-08-28 host-inventory §8).

otto had only per-project settings; a machine inventory is a per-user fact, so
this file lives under ``otto.config.home.otto_home()`` (``OTTO_HOME``
relocates it; that module is not autodoc'd, hence the literal). Read once at
bootstrap by
:func:`otto.inventory.config.build_inventory`.
"""

import contextlib
import os
import stat as _stat
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import tomli
from pydantic import ValidationError
from typing_extensions import final

from ..models.base import compact_validation_error, load_toml_settings
from ..models.settings import (
    CacheSettingsSpec,
    UserLabConfigSpec,
    UserSettingsModel,
    user_lab_source_entry,
)
from .home import otto_home

if TYPE_CHECKING:
    from collections.abc import Callable

    import tomlkit

CACHE_TABLE = "cache"
"""The settings-file table (and :class:`UserSettingsModel` field) holding the cache setting."""

CACHE_ENABLED_KEY = "enabled"
"""The key inside ``[cache]`` that turns otto's caches on or off."""

# At most one entry, keyed on the unresolved default path (resolving would cost
# an lstat per component on every call): the file is read once per process
# however many callers ask, and a changed OTTO_HOME replaces the entry rather
# than adding one. A ValueError is never stored, so a broken file
# is reported on every ask; the None of an absent file is.
_memo: dict[Path, "UserSettingsModel | None"] = {}

# The one stat of the default path, taken by the load that reads it and kept
# even when the parse then fails (a broken file has a real identity too). The
# names digest and the shim's stored triple both read THIS observation, so they
# cannot disagree about the file and no second syscall is spent on it. A path
# that cannot be a settings file at all (see _stat_file) is recorded as None:
# the cache is then off, so nothing is stored for the shim to compare.
_stat_memo: dict[Path, "os.stat_result | None"] = {}


# The homes whose switch-off sentinel this process has already written or found
# current (_mirror_cache_off), forgotten with the file's memo.
_mirrored_off: set[str] = set()


def clear_user_settings_memo() -> None:
    """Forget the memoized default-path read, so the next load reads the file again."""
    _memo.clear()
    _stat_memo.clear()
    _mirrored_off.clear()


def _stat_file(p: Path) -> "os.stat_result | None":
    """Stat settings file *p*: ``None`` when it is absent, a :class:`ValueError` when it is broken.

    Absent and unreadable are :func:`otto.config.corpus_snapshot.classify`'s
    classes, the one rule the cache writer and the console-script shim share.
    An unreadable path (``ELOOP``, ``EACCES``, ...) or one that is not a
    regular file (a directory, a FIFO, which reading would block on) is a
    file the user must fix, named in one line, never silently "no settings".
    """
    from .corpus_snapshot import Unreadable, classify

    match classify(p):
        case None:
            return None
        case Unreadable(error=error):
            raise ValueError(f"{p}: {error.strerror or error}") from error
        case st if not _stat.S_ISREG(st.st_mode):
            raise ValueError(f"{p}: not a regular file")
        case st:
            return st


def user_settings_path() -> Path:
    """Return ``otto_home() / "settings.toml"`` — pure, never created here.

    Pure in the same sense as ``otto_home()`` itself: a read-only
    code path may ask where the file *would* be without one appearing.
    """
    from ..home_root import USER_SETTINGS_FILENAME

    return otto_home() / USER_SETTINGS_FILENAME


def load_user_settings(*, path: "Path | None" = None) -> "UserSettingsModel | None":
    """Parse the user settings file; ``None`` when it is absent.

    *path* defaults to :func:`user_settings_path`, so ordinary callers ask for
    "this user's settings" with no arguments and tests can pin a file. The
    default path is read once per process (see
    :func:`clear_user_settings_memo`); an explicit *path* always reads.

    Raises
    ------
    ValueError
        On a parse or validation error, or a path that cannot be read as a
        settings file (a directory, a FIFO, an ``EACCES`` stat), naming the
        file. A broken user file is a configuration error, not "no
        inventory" — silently degrading to the latter is how a typo'd
        ``[inventory]`` becomes an unexplained "no inventory is configured"
        much later in the run.
    """
    if path is not None:
        return _read_user_settings(path, _stat_file(path))[0]
    key = user_settings_path()
    if key not in _memo:
        clear_user_settings_memo()
        _stat_memo[key] = None  # what stays recorded when _stat_file raises
        st = _stat_memo[key] = _stat_file(key)
        _memo[key] = _read_user_settings(key, st)[0]
    return _memo[key]


def user_settings_stat() -> "os.stat_result | None":
    """Return the memoized stat of the default settings file; ``None`` when absent.

    The same observation :func:`load_user_settings` made (loading through the
    memo if nothing has yet), so a memo hit adds no syscall. A file that
    fails to parse still has its stat here; a path that cannot be a settings
    file at all (see :func:`load_user_settings`) is ``None``, and the cache is
    then off.
    """
    key = user_settings_path()
    if key not in _stat_memo:
        with contextlib.suppress(ValueError):
            load_user_settings()
    return _stat_memo.get(key)


def user_settings_identity() -> str:
    """``<path>:<mtime_ns>:<size>`` of the user settings file, or ``<path>:missing``.

    The one spelling of the file's identity every cache key folds in (the
    completion sections' shared tail, the tunnel scope key, the in-process
    enumeration memo), read from :func:`user_settings_stat`, so a memo hit
    costs no syscall.
    """
    st = user_settings_stat()
    path = user_settings_path()
    return f"{path}:missing" if st is None else f"{path}:{st.st_mtime_ns}:{st.st_size}"


def _read_user_settings(
    p: Path, st: "os.stat_result | None"
) -> "tuple[UserSettingsModel | None, str]":
    """Read and validate one settings file given its *st*, without the memo.

    Returns the model and the exact text it was validated from (``None`` and
    ``""`` when the file is absent): the one parse and validation behind both
    every load and :func:`set_cache_enabled`'s edit. The bytes are decoded
    without newline translation, so a CRLF file reaches the editor as CRLF.
    """
    if st is None:
        return None, ""
    try:
        text = p.read_bytes().decode()
        data = load_toml_settings(text)
    except (OSError, UnicodeDecodeError, tomli.TOMLDecodeError) as e:
        raise ValueError(f"{p}: {e}") from e
    try:
        return UserSettingsModel.model_validate(data), text
    except ValidationError as e:
        raise ValueError(f"{p}: {compact_validation_error(e)}") from e


@final
@dataclass(frozen=True)
class CacheSetting:
    """Whether otto's caches are on, and where that was decided."""

    on: bool
    source: str
    """``"default"``, ``"settings.toml: <path>"``, or the error text of an unreadable file."""


def _cache_on(settings: "UserSettingsModel | None") -> bool:
    """Whether a validated settings model leaves the caches on; the default is the model field's."""
    cache = settings.cache if settings is not None and settings.cache is not None else None
    return (cache or CacheSettingsSpec()).enabled


def cache_enabled() -> CacheSetting:
    """Resolve the ``[cache] enabled`` setting; on unless the user file says otherwise.

    An unreadable or invalid settings file resolves *off*, with the error as
    the source: a broken file must not leave caches the user meant to disable
    running. Not memoized itself — :func:`load_user_settings` is the
    per-process memo.

    A resolution to *off* is mirrored into the completion cache's sentinel
    (``_mirror_cache_off``), so a hand edit of the file reaches the TAB
    path at the next full otto command; *on* touches nothing (a stale
    sentinel is removed by its reader, :func:`otto.home_root.cache_disabled`).
    Either way the setting is known again in this process
    (:func:`otto.home_root.setting_resolved`).
    """
    try:
        settings = load_user_settings()
    except ValueError as e:
        setting = CacheSetting(on=False, source=str(e))
    else:
        source = "default" if settings is None or settings.cache is None else None
        setting = CacheSetting(
            on=_cache_on(settings), source=source or f"settings.toml: {user_settings_path()}"
        )
    if not setting.on:
        _mirror_cache_off()
    from ..home_root import setting_resolved

    setting_resolved()
    return setting


def _mirror_cache_off() -> None:
    """Write the completion cache's switch-off sentinel unless it is already current.

    The setting is the source of truth; the sentinel lets a TAB, which never
    reads the settings file, see *off* with one ``stat``. It records this
    process's one observation of the file (:func:`user_settings_stat`), so it
    cannot disagree with the setting resolved from it. Once per home per
    process, best effort: a home that cannot be written keeps whatever it
    has, and the setting still governs every full command.
    """
    from ..home_root import cache_disabled, write_cache_disabled

    home = otto_home()
    key = str(home)
    if key in _mirrored_off:
        return
    _mirrored_off.add(key)
    st = user_settings_stat()
    if st is None:
        # Not a settings file (a directory, a FIFO), yet a path the reader can stat
        # as it does a file (otto.home_root.cache_disabled): recorded against that.
        try:
            st = user_settings_path().stat()
        except OSError:  # absent or unreadable: nothing to record against
            return
    with contextlib.suppress(OSError):
        if cache_disabled(key) is not True:
            write_cache_disabled(key, st.st_mtime_ns, st.st_size)


def _edit_user_settings(
    change: "Callable[[tomlkit.TOMLDocument, UserSettingsModel | None], bool]",
) -> None:
    """Edit the user settings file in place through *change*: the one read-modify-write.

    The current file is validated first as a
    :class:`~otto.models.settings.UserSettingsModel` (which keeps ``[lab]``
    raw, so a table only the lab edit reads cannot block another edit): a
    broken file raises its :class:`ValueError` and stays untouched. *change*
    edits the parsed document and says whether anything changed. A changed
    document keeps every other byte of the file (comments, order, spelling,
    line endings), is validated again, and replaces the file atomically with
    its permission bits, creating otto's home as needed. The memo is dropped
    whether or not anything was written, since it may predate an edit made
    behind its back.
    """
    import tomlkit  # only the edits use it; every read goes through tomli

    from ..utils import atomic_write_bytes

    path = user_settings_path()
    st = _stat_file(path)  # ValueError propagates: nothing is written
    current, text = _read_user_settings(path, st)
    doc = tomlkit.parse(text)
    if change(doc, current):
        new_text = tomlkit.dumps(doc)
        UserSettingsModel.model_validate(load_toml_settings(new_text))
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(path, new_text.encode(), preserve=st)
    clear_user_settings_memo()


def set_cache_enabled(enabled: bool) -> CacheSetting:
    """Set ``[cache] enabled`` in the user settings file in place; return the new setting.

    The current file is validated first: a broken one raises its
    :class:`ValueError` (see :func:`load_user_settings`) and stays untouched,
    so a verb never rewrites a file it could not read. Turning the cache off
    creates the home, the file and the ``[cache]`` table as needed; turning it
    on only edits an existing ``[cache]`` table, since no table already means
    on (a bare ``[cache]`` table gets ``enabled = true`` written). Nothing is
    written when the setting already is what is asked and is spelled as a
    boolean (``enabled = "false"`` is rewritten). The edit keeps every other
    byte of the file (comments, order, spelling, line endings) and the file's
    permission bits, validates the edited document as a
    :class:`~otto.models.settings.UserSettingsModel`, and replaces the file
    atomically. The memo is dropped whether or not anything was written, so
    the returned :func:`cache_enabled` is what the next caller sees, even
    after an edit made behind the memo's back. The completion cache's
    switch-off sentinel follows: turning the cache off writes it (through
    that :func:`cache_enabled`, the one writer), turning it on removes it
    (:func:`otto.home_root.clear_cache_disabled`), so the next TAB reads the
    sub-caches without first finding a stale sentinel.
    """
    import tomlkit

    def change(doc: "tomlkit.TOMLDocument", current: "UserSettingsModel | None") -> bool:
        table = doc.get(CACHE_TABLE)
        # The state is the validated model's (pydantic coerces "false" to off). A coerced
        # string is rewritten as a real boolean even when the state already matches, and
        # a bare [cache] table gets the key written.
        raw = table.unwrap().get(CACHE_ENABLED_KEY) if table is not None else None
        if _cache_on(current) == enabled and (table is None or isinstance(raw, bool)):
            return False
        if table is None:
            table = tomlkit.table()
            doc[CACHE_TABLE] = table
        table[CACHE_ENABLED_KEY] = enabled
        return True

    _edit_user_settings(change)
    if enabled:
        from ..home_root import clear_cache_disabled

        clear_cache_disabled(str(otto_home()))
    return cache_enabled()


@final
@dataclass(frozen=True)
class UserLabSourceWrite:
    """What :func:`add_user_lab_source` did to the user settings file."""

    path: Path
    """The user settings file."""
    name: str
    """The lab source's name."""
    written: bool
    """``True`` when the entry was appended; ``False`` when *name* was already declared."""
    entry: str
    """The ``[[lab.sources]]`` entry for *name* as rendered (appended only when *written*)."""
    declared_paths: object = None
    """The kept entry's ``paths`` as the file has them; ``None`` when *written*."""

    @property
    def requested_paths(self) -> list[str]:
        """The ``paths`` the rendered *entry* reads, spelled as it writes them."""
        return tomli.loads(self.entry)["lab"]["sources"][0]["paths"]

    @property
    def differs(self) -> bool:
        """Whether a kept entry reads other paths than the ones asked for."""
        return not self.written and self.declared_paths != self.requested_paths


def _user_lab_table(lab: object, path: Path) -> UserLabConfigSpec | None:
    """Validate a raw user ``[lab]`` table, ``None`` when absent; a malformed one names *path*."""
    if lab is None:
        return None
    try:
        return UserLabConfigSpec.model_validate(lab)
    except ValidationError as e:
        raise ValueError(f"{path}: lab: {compact_validation_error(e)}") from e


def add_user_lab_source(*, name: str, path: str) -> UserLabSourceWrite:
    """Declare *name* as a ``json`` lab source reading *path* in the user settings file.

    An entry already named *name* is left alone (``written`` is ``False``;
    ``declared_paths`` holds what it reads).
    The edit goes through the same editor as :func:`set_cache_enabled`, so the
    rest of the file is kept byte for byte. Only this edit judges the ``[lab]``
    table: a malformed one raises a :class:`ValueError` naming the file, and
    nothing is appended to it.
    """
    import tomlkit
    from tomlkit.items import AoT

    file = user_settings_path()
    entry = user_lab_source_entry(name=name, path=path)
    written = False
    declared: object = None

    def change(doc: "tomlkit.TOMLDocument", current: "UserSettingsModel | None") -> bool:
        nonlocal written, declared
        lab = _user_lab_table(current.lab if current is not None else None, file)
        kept = [s for s in lab.sources if s.name == name] if lab is not None else []
        if kept:
            declared = (kept[0].model_extra or {}).get("paths")
            return False
        new = tomlkit.parse(entry)["lab"]["sources"][0]
        table = doc.get("lab")
        if table is None:
            table = tomlkit.table(is_super_table=True)
            doc["lab"] = table
        sources = table.get("sources")
        if sources is not None and not isinstance(sources, AoT):
            # Appending a table to an inline array writes TOML no reader accepts.
            raise ValueError(
                f"{file}: lab.sources is an inline array; convert it to [[lab.sources]] "
                "tables so otto can add a source"
            )
        if sources is None:
            sources = tomlkit.aot()
            table["sources"] = sources
        else:
            new.trivia.indent = "\n"  # a blank line after the entry it follows
        sources.append(new)
        _user_lab_table(doc.unwrap().get("lab"), file)
        written = True
        return True

    _edit_user_settings(change)
    return UserLabSourceWrite(
        path=file, name=name, written=written, entry=entry, declared_paths=declared
    )
