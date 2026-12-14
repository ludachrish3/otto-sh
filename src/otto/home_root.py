"""otto's user-level home root and the default xdir: the one reader of ``OTTO_HOME``.

The home is ``$OTTO_HOME`` when that is set and non-empty, else ``~/.otto``,
with ``~`` expanded either way. Every path under the home starts here: the
workspace keying below it is :mod:`otto.config.home`'s, and the default run
tree, :func:`default_xdir`, is ``<home>/otto-xdir``. The amended contract is
that everything under the home is derived state otto may delete and rebuild,
EXCEPT ``otto-xdir/``, which holds run outputs and is pruned only by
``--log-days`` retention, inside itself, and ``tls/``, the per-user location a
``[monitor]`` table's certificate settings point at, which otto never creates.

Below each workspace's directory, every install of otto keeps its own entry
directory, named by :func:`install_dirname` from :func:`install_identity`: the one
derivation the completion cache's writers (``otto.config.completion_cache``)
and the completion shim (``otto._shim_complete``) both call, so the shim
always looks in the directory the writer used.

A foundation leaf on purpose. The host layer (``Host.log_dest``) needs the
default xdir and sits below the configuration layer, so the owner lives down
here rather than being derived twice. It imports only :mod:`os`, :mod:`sys`
(always loaded) and :mod:`typing` at module level, because the completion shim
calls :func:`home_dir` and :func:`install_identity` on every TAB and must not pay
for :mod:`pathlib` (``.ruff.toml`` exempts this file from ``PTH``); the functions
that return a :class:`~pathlib.Path` import it when they run, and
:func:`install_dirname` imports :mod:`hashlib` when it runs.
"""

import os
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

HOME_ENV_VAR = "OTTO_HOME"
"""The environment variable that relocates otto's home wholesale."""

XDIR_DIRNAME = "otto-xdir"
"""The directory under the home that is the default xdir (run outputs, never derived state)."""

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


def install_identity() -> dict[str, str]:
    """Return what tells this install of otto from another sharing the same home, by value.

    ``package``: the directory the ``otto`` package is imported from, as
    imported (this module's directory; no file is touched to find it).
    ``prefix``: ``sys.prefix``, the venv. ``python``: the interpreter's
    version. Two worktree venvs, a pipx copy and another otto version differ in
    at least one, and an entry one of them wrote describes ITS command tree and
    ITS test tables, never another's.

    The one decision of "this entry belongs to this install": it names the
    entry's directory (:func:`install_dirname`), is stored in the file by every
    writer (``otto.config.completion_cache.write_sections``) and compared by
    every reader, the full path's and the shim's; the test tables' ``env``
    (``otto.config.collected_tests.current_env``) takes its interpreter
    fields from it.

    It does not see an upgrade made in place (the same directory, venv and
    Python): there the project-free entry's key set, otto's own module files
    (``otto.config.cache_sections.otto_source_paths``), stales it, and a
    project's entry is dropped only by
    ``otto.config.completion_cache.SCHEMA_VERSION`` or its TTL.
    """
    major, minor, micro = sys.version_info[:3]
    return {
        "package": os.path.dirname(__file__),
        "prefix": sys.prefix,
        "python": f"{major}.{minor}.{micro}",
    }


def install_dirname(identity: "dict[str, str] | None" = None) -> str:
    """Return the workspace home's directory for *identity*'s entry (default: this install's).

    ``install-`` and the first eight hex digits of the SHA-256 of the
    identity's fields, one per line, so two installs sharing a home keep
    separate entries instead of overwriting each other's. A collision is
    harmless: the stored identity is compared before anything is served.
    """
    import hashlib

    ident = install_identity() if identity is None else identity
    fields = "\n".join(ident[key] for key in ("package", "prefix", "python"))
    return f"install-{hashlib.sha256(fields.encode()).hexdigest()[:8]}"
