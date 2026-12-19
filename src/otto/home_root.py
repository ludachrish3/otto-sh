"""otto's user-level home root and the default xdir: the one reader of ``OTTO_HOME``.

The home is ``$OTTO_HOME`` when that is set and non-empty, else ``~/.otto``,
with ``~`` expanded either way. Every path under the home starts here: the
workspace keying below it is :mod:`otto.config.home`'s, and the default run
tree, :func:`default_xdir`, is ``<home>/otto-xdir``. The amended contract is
that everything under the home is derived state otto may delete and rebuild,
EXCEPT ``otto-xdir/``, which holds run outputs and is pruned only by
``--log-days`` retention, inside itself, and ``tls/``, the per-user location a
``[monitor]`` table's certificate settings point at, which otto never creates.

A foundation leaf on purpose. The host layer (``Host.log_dest``) needs the
default xdir and sits below the configuration layer, so the owner lives down
here rather than being derived twice. It imports only :mod:`os` and
:mod:`typing` at module level, because the completion shim calls
:func:`home_dir` on every TAB and must not pay for :mod:`pathlib`
(``.ruff.toml`` exempts this file from ``PTH``); the functions that return a
:class:`~pathlib.Path` import it when they run. It also holds the completion
cache's switch-off sentinel (:func:`cache_disabled`), for the same reason:
the TAB reads it, and every surface already loads this module. Its writer
imports :mod:`otto.atomic_file` when it runs. Where the completion
sub-caches' records live under a workspace home (:func:`schema_dir`,
:func:`record_path`) and the daily TTL are here too, for the same reason: an
ordinary command asks whether a record it could fill is missing or a day
old (``otto.config.completion_cache.fill_due``) without loading
:mod:`otto.subcache`, which holds the rest of the format.
"""

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

HOME_ENV_VAR = "OTTO_HOME"
"""The environment variable that relocates otto's home wholesale."""

XDIR_DIRNAME = "otto-xdir"
"""The directory under the home that is the default xdir (run outputs, never derived state)."""

USER_SETTINGS_FILENAME = "settings.toml"
"""The user settings file's name directly under the home.

``otto.config.user_settings.user_settings_path`` joins it, and the completion
cache's switch-off sentinel (:func:`cache_disabled`) records its stat.
"""

DISABLED_SENTINEL = "completion.disabled"
"""The file under the home that says ``[cache] enabled`` resolved off.

A mirror of the user setting for the TAB path, which never reads the
settings file: :func:`write_cache_disabled` writes it, only when the setting
resolves off, recording the settings file's ``mtime_ns`` and size;
:func:`cache_disabled` reads it. Here, because this module is already loaded
on every surface: a cache-on command pays nothing for the switch.
"""

SCHEMA = 40
"""The completion cache's schema, which versions the record format and the sub-cache split.

A bump is a new directory (:func:`schema_dir`)."""

OTTO_VERSION = "0.23.0"
"""This otto's version as a constant, which the release bump rewrites with ``pyproject.toml``.

Only :func:`store_name` reads it, so a TAB names its records without reading
the distribution's metadata (a file op on every warm surface);
``otto.version.get_version`` stays the answer everywhere else.
"""

INSTALL_DIR = os.path.dirname(os.path.abspath(__file__))
"""The ``otto`` package's directory, where this otto is installed (``__file__``: no file op)."""


def _fnv1a(text: str) -> str:
    """Return the 64-bit FNV-1a hash of *text* as 16 hex digits: a short, stable name.

    Not ``hashlib``, which would cost every surface its import; a name, not a
    security boundary.
    """
    value = 0xCBF29CE484222325
    for byte in text.encode("utf-8", "surrogateescape"):
        value = ((value ^ byte) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return f"{value:016x}"


def store_name(version: "str | None" = None, install_dir: "str | None" = None) -> str:
    """Return the name of this installation's directory of records: ``v<SCHEMA>-<8 hex>``.

    THE ONE DECISION of which records an otto reads and writes, so two
    installations sharing one ``OTTO_HOME`` (two virtualenvs, two machines'
    installs, two releases) each keep their own and never rebuild the
    other's: their records' inputs (otto's own files, site-packages) are
    per-installation paths. The hex is a short hash of the otto *version*
    (default :data:`OTTO_VERSION`) and *install_dir*, where the ``otto``
    package is installed (default :data:`INSTALL_DIR`); the cache schema
    leads the name. Computed from constants, so it costs no file op. It also
    tags the refresher's requests and its lock owner
    (``otto.subcache_refresh``).
    """
    which = f"{OTTO_VERSION if version is None else version}\0"
    which += INSTALL_DIR if install_dir is None else install_dir
    return f"v{SCHEMA}-{_fnv1a(which)[:8]}"


SCHEMA_DIRNAME = "completion"
"""The directory under a workspace home that holds every installation's records directory."""

DAY_TTL_SECONDS = 24 * 60 * 60
"""The TTL of every tracked sub-cache, which rebuilds at least daily whatever its inputs say."""


def day_old(stamp: float, now: float) -> bool:
    """Whether *stamp* is at least :data:`DAY_TTL_SECONDS` before *now*: THE day-old rule.

    What a command's fill asks of a record (``otto.config.completion_cache.fill_due``
    of its file's mtime, then ``otto.config.subcache_store.fill_if_due`` of the
    record it read), so the two never disagree.
    """
    return now - stamp >= DAY_TTL_SECONDS


_DEFAULT_HOME = os.path.join("~", ".otto")


def home_dir(environ: "Mapping[str, str]") -> str:
    """Return the home *environ* names: ``OTTO_HOME``, else ``~/.otto``, ``~`` expanded.

    The one derivation, over an injected environment so the completion shim
    can hand it the environment it was given. An empty ``OTTO_HOME`` counts as
    unset, as an empty ``OTTO_*`` variable does everywhere else in otto.
    """
    return os.path.expanduser(environ.get(HOME_ENV_VAR) or _DEFAULT_HOME)


def home_from_env() -> "Path | None":
    """Return ``$OTTO_HOME`` expanded, or ``None`` when it is unset or empty.

    The answer to "did ``OTTO_HOME`` decide the home", for a caller that labels
    where the home came from.
    """
    from pathlib import Path

    if not os.environ.get(HOME_ENV_VAR):
        return None
    return Path(home_dir(os.environ)).expanduser()


def otto_home() -> "Path":
    """Return otto's user-level home: ``$OTTO_HOME`` if set, else ``~/.otto``.

    PURE -- never creates the directory. Creation belongs to whoever writes
    into it, at the moment it writes, so a read-only code path (completion,
    ``--help``) can ask where the home *would* be without making one.

    Raises:
        RuntimeError: ``~`` cannot be resolved (no ``HOME`` and no passwd
            entry); :meth:`pathlib.Path.expanduser` refuses what
            :func:`os.path.expanduser` would leave unexpanded.
    """
    from pathlib import Path

    return Path(home_dir(os.environ)).expanduser()


def default_xdir() -> "Path":
    """Return the default xdir, ``<home>/otto-xdir``, for the CLI and library calls alike.

    Read per call, so a changed ``OTTO_HOME`` is a new answer. PURE: the
    directory is created by the first run that writes into it.
    """
    return otto_home() / XDIR_DIRNAME


def schema_dir(workspace_dir: str) -> str:
    """Return this installation's directory of records under the workspace home *workspace_dir*.

    ``<workspace>/completion/<store_name()>``: the shim, the full CLI, the
    refresher and ``otto cache`` all call this, so they agree.
    """
    return os.path.join(workspace_dir, SCHEMA_DIRNAME, store_name())


def record_path(schema_dir: str, sub_id: str) -> str:
    """Return the path of sub-cache *sub_id*'s record in *schema_dir*."""
    return os.path.join(schema_dir, f"{sub_id}.json")


def kept_path_spelling(entry: str) -> str:
    """Mirror ``otto.utils.kept_path_spelling``, verbatim: ``~`` expanded, a relative entry joined.

    Here, in the standard library leaf every surface loads, for the completion
    shim and the child environment it and the refresher build
    (:func:`otto.subcache_refresh.spawn_environ`); change both or neither
    (``tests/unit/config/test_ottopath_spelling.py`` drives both).
    """
    path = os.path.expanduser(entry)
    return path if os.path.isabs(path) else os.path.join(os.getcwd(), path)


def collapse_path_list(entries: "list[str]") -> "list[str]":
    """Mirror ``otto.utils.collapse_path_list`` in behaviour: a repeated entry is dropped.

    The product caches each key in ``otto.utils.root_key``; this copy does not.
    """
    if len(entries) <= 1:
        return list(entries)
    seen: set[str] = set()
    kept: list[str] = []
    for entry in entries:
        key = os.path.realpath(entry)
        if key not in seen:
            seen.add(key)
            kept.append(entry)
    return kept


_setting_unknown: "list[bool]" = [False]
"""Whether this process found the switch-off sentinel stale and removed it, unresolved since.

Until the setting is resolved (:func:`setting_resolved`), the sentinel's
absence says nothing: :func:`cache_disabled` keeps answering ``None``, so the
full CLI a TAB is handed over to resolves the setting before it reads a
record, instead of taking the missing sentinel for *on*."""


def cache_disabled(home: str) -> "bool | None":
    """Read the completion cache's switch-off sentinel under *home* (:data:`DISABLED_SENTINEL`).

    ``False`` when there is none (one ``stat``: the cache is on, or was never
    switched off). ``True`` while it records the user settings file's current
    ``mtime_ns`` and size. ``None`` when it is stale (the file was edited, or
    the sentinel is unreadable): it is removed, and the setting is unknown
    until a full command resolves it again (``otto.config.user_settings.cache_enabled``,
    which writes it back only if the setting is still off); ``None`` again
    for the rest of this process until then (:func:`setting_unknown`).
    """
    if _setting_unknown[0]:
        return None
    sentinel = os.path.join(home, DISABLED_SENTINEL)
    try:
        os.stat(sentinel)
    except OSError:
        return False
    try:
        with open(sentinel, "rb") as f:
            recorded = f.read().split()
        st = os.stat(os.path.join(home, USER_SETTINGS_FILENAME))
        if [int(n) for n in recorded] == [st.st_mtime_ns, st.st_size]:
            return True
    except (OSError, ValueError):
        pass
    clear_cache_disabled(home)
    _setting_unknown[0] = True
    return None


def setting_unknown() -> bool:
    """Whether this process removed a stale sentinel and has not resolved the setting since."""
    return _setting_unknown[0]


def setting_resolved() -> None:
    """Note that this process resolved the cache setting (and mirrored it when off)."""
    _setting_unknown[0] = False


def clear_cache_disabled(home: str) -> None:
    """Remove the switch-off sentinel under *home*, if there is one; never raises.

    The one removal: its reader drops a stale one (:func:`cache_disabled`) and
    ``otto cache enable`` drops a current one
    (``otto.config.user_settings.set_cache_enabled``).
    """
    try:
        os.unlink(os.path.join(home, DISABLED_SENTINEL))
    except OSError:
        pass


def write_cache_disabled(home: str, mtime_ns: int, size: int) -> None:
    """Write the switch-off sentinel under *home*, recording the settings file's stat.

    *mtime_ns* and *size* are the user settings file's, as resolved.

    Raises:
        OSError: the sentinel cannot be written.
    """
    from .atomic_file import write_then_rename  # only a resolved "off" writes it

    write_then_rename(os.path.join(home, DISABLED_SENTINEL), f"{mtime_ns} {size}\n".encode())
