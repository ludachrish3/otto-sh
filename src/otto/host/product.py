"""
Product lifecycle strategy for hosts.

A :class:`Product` is a unit of software-under-test deployed to a host — the
lifecycle analog of :class:`~otto.host.binary_loader.BinaryLoader`. It is a
**behavior contract** (an ``ABC``): projects subclass it and inject instances
via :attr:`~otto.host.host.BaseHost.products`. The host orchestrates; the
product knows how to stage/install/uninstall/check itself.

It is intentionally **not** a pydantic model — that would force every project
product into pydantic and diverge from the sibling host strategies
(:class:`~otto.host.command_frame.CommandFrame`,
:class:`~otto.host.binary_loader.BinaryLoader`,
:class:`~otto.host.embedded_filesystem.EmbeddedFileSystem`).
Concrete subclasses pick their own data representation (``@dataclass`` or an
``OttoModel``).

Products are customized in project config or code, never lab data: an
entry in ``.otto/products.jsonnet`` declares the common cases
(see :mod:`otto.declared` and :func:`register_product_kind`), and a
:func:`register_product_provider` callback from a ``.otto`` init module
remains the code route for whatever the match table cannot express. A product
is defined in data OR in code: a provider product whose name a declared entry
holds is refused at ingest, naming both (:func:`defined_twice`). Lab data stays product-agnostic and
evolves independently of product code; declaring products *in* lab data is
deliberately **not** supported.
"""

import logging
import os
import posixpath
import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Generator, Iterable, Sequence
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from stat import S_ISREG
from typing import TYPE_CHECKING, Any, ClassVar, Literal, NoReturn, Protocol, TypeVar

from typing_extensions import Self, TypeIs, final, override

from .. import layout
from ..declared import (
    DeclaredEntry,
    KindBuilder,
    KindEntry,
    KindFactory,
    _check_resolved_kind_entry,
    _validate_kind_entry,
    declared_for_host,
    entry_origin,
)
from ..registry import Ref, Registry, Subscription, registration_boundary
from ..result import Result
from ..utils import Status

if TYPE_CHECKING:
    from ..result import CommandResult, Results
    from .dev_tool import DevTool
    from .file_ops import PosixFileOps
    from .host import Host

__all__ = [
    "ArtifactProduct",
    "DeclaredEntry",
    "Product",
    "ProductPlan",
    "ShellProduct",
    "ensure_stage_dir",
    "gcov_prefix_strip",
    "mkdir_line",
    "planned_final_path",
    "planned_stage_dir",
    "put_line",
    "register_product_kind",
    "register_product_provider",
    "stage_lines",
    "staged_file",
    "staged_path",
    "sudo_line",
    "unplanned",
]

logger = logging.getLogger(__name__)


LOGIN_HOME = "the host's login home"
"""How an undiscovered login home is named in a lab-load message.

:func:`stage_dir_key` runs at lab ingest, where nothing is connected and the
real home cannot be asked for. It stands in for the answer
:func:`resolve_stage_dir` gets at run time."""


LOGIN_HOME_PLACEHOLDER = "<login home>"
"""How a plan names a staging directory that only a connected host can answer."""


@final
@dataclass
class ProductPlan:
    """What a product's hooks would do on one host, from configuration alone."""

    stage: list[str] = field(default_factory=list)
    """One line per transfer or command ``stage`` makes, in order."""

    install: list[str] = field(default_factory=list)
    """One line per transfer or command ``install`` makes, in order."""

    uninstall: list[str] = field(default_factory=list)
    """One line per transfer or command ``uninstall`` makes, in order."""

    unchecked: list[str] = field(default_factory=list)
    """One line per fact a real run reads off the host that this preview could
    not; each says what the missing read decides."""

    install_refused: bool = False
    """Whether the kind's plan found that the install will not run on this host.

    Set on every path where a real run refuses the install (no staging
    directory, no loader, no ``kmodcov`` tool, ...). A subclass that adds its
    own install step to its kind's plan appends it only when this is false,
    since the run never reaches that step otherwise. Nothing renders it."""


@dataclass
class StageDirPlan:
    """A staging directory as a plan names it, with the gap when it is the login home."""

    directory: str
    """The staging directory as plan lines name it, a path or ``LOGIN_HOME_PLACEHOLDER``."""

    unchecked: str | None = None
    """The gap line when *directory* is the placeholder; ``None`` when the directory is known."""

    refusal: str | None = None
    """Why a real run refuses to stage here, or ``None`` when it does not.

    Set when the host has no login home to fall back on. A plan whose staging
    is refused has no transfer and no command to show: it returns this line
    alone as its ``unchecked``, as the embedded kind does for a host without a
    loader."""


def put_line(*, local: Path, remote_dir: str) -> str:
    """Return the plan's line for ``host.put(local, remote_dir)``."""
    return f"PUT {local} -> {remote_dir}"


def mkdir_line(*, directory: str) -> str:
    """Return the plan's line for :func:`ensure_stage_dir` making *directory*.

    Quoted as the host's ``mkdir`` quotes it; :data:`LOGIN_HOME_PLACEHOLDER`
    is shown as is, since it names a directory rather than spelling one.
    """
    from .shell_quote import path_operand  # function-local: off the host import path

    shown = directory if directory == LOGIN_HOME_PLACEHOLDER else path_operand(directory)
    return f"mkdir -p {shown}"


def move_commands(*, staged: str, install_dir: str) -> list[str]:
    """Return the two commands that move a staged file into *install_dir*.

    ``mkdir -p`` the directory, then ``mv -f`` the file into it: two separate
    commands, so a ``sudo`` prefix elevates each (never ``sudo a && b``, which
    would elevate only the first). The one source of both the live move
    (``move_to_install_dir``) and the preview (:func:`stage_lines`).
    """
    from .shell_quote import path_operand  # function-local: off the host import path

    target = path_operand(install_dir)
    return [mkdir_line(directory=install_dir), f"mv -f {path_operand(staged)} {target}/"]


def stage_lines(
    *,
    host: "Host",
    local: Path,
    directory: str,
    install_dir: Path | None = None,
    elevated: bool = False,
) -> list[str]:
    """Return the plan's lines for staging *local* into *directory* on *host*.

    The ``mkdir -p`` :func:`ensure_stage_dir` runs first, on a host that has a
    shell ``mkdir``, then the transfer. When the file moves
    (``moves_to_install_dir``), the ``move_commands`` follow, each
    ``sudo_line_when``-prefixed by *elevated* (``move_to_install_dir``
    runs them the way ``live_root_work`` says).
    """
    made = [mkdir_line(directory=directory)] if _creates_stage_dir(host) else []
    lines = [*made, put_line(local=local, remote_dir=directory)]
    if install_dir is not None and moves_to_install_dir(install_dir, directory):
        staged = str(staged_file(directory, local))
        moves = move_commands(staged=staged, install_dir=str(install_dir))
        lines.extend(sudo_line_when(m, elevated=elevated) for m in moves)
    return lines


def sudo_line(*, command: str) -> str:
    """Return the plan's line for ``host.run(command, sudo=True)``."""
    return f"sudo {command}"


def sudo_line_when(command: str, *, elevated: bool) -> str:
    """Return the plan's line for *command*: :func:`sudo_line` when *elevated*, else as is.

    The one "prefix ``sudo`` when the work elevates" a preview spells, for
    ``insmod``/``rmmod``, the move into ``install_dir`` and cleanup's removal.
    """
    return sudo_line(command=command) if elevated else command


def planned_stage_dir(*, stage_dir: Path, host: "Host", who: str) -> StageDirPlan:
    """Name the staging directory a plan can know, and the gap when it cannot.

    The same precedence as :func:`resolve_stage_dir`, never contacting *host*:
    a declared value, the host's ``default_dest_dir``, a login home the host
    has already cached. An undiscovered login home becomes
    :data:`LOGIN_HOME_PLACEHOLDER` plus one ``unchecked`` line; a host with no
    login home at all (an embedded target) is the refusal
    :func:`resolve_stage_dir` raises, so it comes back with a ``refusal``.
    """
    known = _declared_or_default(stage_dir, host, who)
    if known is not None:
        return StageDirPlan(str(known))
    cached = getattr(host, "cached_login_home", None)
    if cached is not None:
        return StageDirPlan(str(cached))
    host_id = getattr(host, "id", "?")
    if getattr(host, "login_home", None) is None:
        return StageDirPlan(
            LOGIN_HOME_PLACEHOLDER,
            refusal=(
                f"{who} declares no stage_dir and {host_id} no default_dest_dir, and {host_id} "
                "has no login home to fall back on: the install is refused"
            ),
        )
    return StageDirPlan(
        LOGIN_HOME_PLACEHOLDER,
        f"the login home — {who} declares no stage_dir and {host_id} no default_dest_dir",
    )


def unplanned(*, obj: object) -> ProductPlan:
    """Return the plan of a product or tool that does not describe itself.

    Empty step lists and one ``unchecked`` line naming *obj*'s class: the
    shared body of :meth:`Product.plan` and
    :meth:`~otto.host.dev_tool.DevTool.plan`, so the two bases cannot drift.
    """
    cls = type(obj)
    return ProductPlan(
        unchecked=[
            (
                f"`{cls.__module__}.{cls.__qualname__}`: stage, install and uninstall are "
                "Python code and are not previewed; implement plan() to describe them"
            )
        ]
    )


_STAGE_DIR_REMEDY = (
    "A relative path (or a '~' the transfer layer never expands) means a different "
    "directory to the transfer that puts the artifact and to the command that names it "
    "afterwards. Leave it empty to stage in the host's default_dest_dir, or in the login "
    "user's home when the host declares none."
)


def _refuse_relative(
    value: "Path | str", who: str, *, field: str = "stage_dir", remedy: str = _STAGE_DIR_REMEDY
) -> NoReturn:
    """Refuse a host directory *field* that is not absolute, naming *who* declared it."""
    from .errors import HostDirectoryError  # function-local: off the product import path

    raise HostDirectoryError(
        f"{who}: {field!r} must be an absolute path on the host, got {str(value)!r}. {remedy}"
    )


def validate_stage_dir(stage_dir: Path, who: str) -> Path:
    """Return *stage_dir* if it is empty or absolute; refuse anything else.

    Called by every built-in kind's factory, so a bad value is a lab-load
    error naming the entry rather than a wrong path discovered on the device.
    """
    if str(stage_dir) in ("", "."):
        return stage_dir
    if not stage_dir.is_absolute():
        _refuse_relative(stage_dir, who)
    return stage_dir


def _declared_or_default(stage_dir: Path, host: "Host", who: str) -> Path | None:
    """Return the staging directory as far as it is knowable without touching *host*.

    An absolute declared value, else the host's ``default_dest_dir`` when it
    declares one, else ``None`` — meaning "the login user's home", which only
    a connected host can answer.
    """
    if str(stage_dir) not in ("", "."):
        if not stage_dir.is_absolute():
            _refuse_relative(stage_dir, who)
        return stage_dir
    default = getattr(host, "default_dest_dir", None) or Path()
    if not isinstance(default, Path):
        default = Path(default)
    if str(default) in ("", "."):
        return None
    if not default.is_absolute():
        from .errors import HostDirectoryError  # function-local: off the product import path

        raise HostDirectoryError(
            f"host {getattr(host, 'id', '?')}: 'default_dest_dir' is {str(default)!r}, which is "
            "not absolute, so it cannot be used as a staging directory — the transfer joins a "
            "relative value onto the login directory while a command resolves it against the "
            "shell's own. Make it absolute, or give the product an absolute 'stage_dir'."
        )
    return default


def stage_dir_key(stage_dir: Path, host: "Host", who: str) -> str:
    """Return the staging directory as a comparable KEY, without connecting to *host*.

    The lab-load half of :func:`resolve_stage_dir`, for the per-host collision
    check: same inputs, same precedence, but an undiscovered login home comes
    back as :data:`LOGIN_HOME` rather than a path. Two entries that both fall
    through to the home therefore share a key — which is the collision that
    matters — and a host whose home IS already known keys on the real path.
    """
    known = _declared_or_default(stage_dir, host, who)
    if known is not None:
        return str(known)
    cached = getattr(host, "cached_login_home", None)
    return str(cached) if cached is not None else LOGIN_HOME


async def resolve_stage_dir(stage_dir: Path, host: "Host", who: str = "product") -> Path:
    """Resolve a declared staging directory to an ABSOLUTE path on *host*.

    One rule, every kind, in precedence order:

    1. a declared ``stage_dir`` — which must be absolute (:func:`validate_stage_dir`);
    2. the host's ``default_dest_dir``, when it declares one (absolute too);
    3. the login user's home, discovered once per host object
       (``host.login_home()``).

    The answer is always absolute, deliberately. A relative destination is
    resolved by whoever reads it, and the readers disagree: a transfer lands
    it in the login/SFTP directory while a command resolves it against the
    SHELL's current directory, which a ``session_setup`` hook or a proxied
    login can move away from the login directory. An absolute path removes
    the question instead of encoding an answer that two layers would read
    differently.

    Raises
    ------
    ~otto.host.errors.HostDirectoryError
        A ``ValueError``. If a declared value is relative, if ``default_dest_dir`` is relative,
        or if the host has no login-home concept at all (an embedded target
        with no filesystem) and declares no ``default_dest_dir`` — there is
        then nothing this could honestly answer. ``ValueError`` because every
        one of those is a statement the LAB or the entry made and the reader
        has to go and edit; the host-side failure of step 3 is a command that
        did not answer, and ``login_home`` raises
        :class:`~otto.result.HostCommandError` for it — the taxonomy's
        own split between "your config is wrong" and "the device said no".
    """
    known = _declared_or_default(stage_dir, host, who)
    if known is not None:
        return known
    discover = getattr(host, "login_home", None)
    if discover is None:
        from .errors import HostDirectoryError  # function-local: off the product import path

        raise HostDirectoryError(
            f"host {getattr(host, 'id', '?')}: cannot stage an artifact — this host has no "
            "login home to fall back on. Declare an absolute 'default_dest_dir' on the host, "
            "or an absolute 'stage_dir' on the entry."
        )
    return await discover()


class StagedEntry(Protocol):
    """What a staging product or dev tool has: a name, artifact, stage dir and lab-load key.

    The shape :func:`staged_path`, :func:`has_stage_destination` and
    :func:`~otto.host.staged_files.staged_entries` work over: a shell-class
    product, a tarball ``docker_image`` product, ``kmod``, the kernel-module
    dev tools. Neither base class has ``artifact``, so a check by shape
    (:func:`~otto.host.staged_files.staged_entries`) narrows to this.
    """

    name: str
    artifact: Path
    stage_dir: Path
    install_dir: Path | None

    async def resolved_stage_dir(self, host: "Host") -> Path:
        """Return :attr:`stage_dir` resolved against *host* (:func:`resolve_stage_dir`)."""
        ...

    def stage_key(self, *, host: "Host") -> str:
        """Return :attr:`stage_dir` as a lab-load key (:func:`stage_dir_key`)."""
        ...


def staged_file(directory: "Path | str", artifact: "Path | str") -> Path:
    """Return where *artifact* lands once staged into *directory*: ``<directory>/<basename>``.

    THE ONE answer to "where is this staged file". Every built-in kind stages
    under the artifact's own basename, so ``put``, ``docker load -i``,
    ``insmod`` and cleanup's removal all name this path. *directory* is a
    host directory (already resolved, or a plan's placeholder); *artifact*
    is the local file, of which only the basename is used.
    """
    return Path(directory) / Path(artifact).name


async def staged_path(item: StagedEntry, host: "Host") -> Path:
    """Return where *item*'s staged file ends up on *host*: its ``install_dir``, else its stage dir.

    The path a product's or dev tool's own ``install`` names, in a class that
    subclasses a staging kind (``await staged_path(self, host)``): the file's
    FINAL place, the same path otto's own staging, install and cleanup use.
    With ``install_dir`` set it is ``<install_dir>/<artifact basename>`` (the
    file moves there after staging, ``move_to_install_dir``); otherwise it
    is the resolved stage directory, then the file name. The latter is right
    when the entry omits ``stage_dir``, since the directory is then asked of
    the host (its login home).

    :func:`staged_file` over :meth:`Product.resolved_stage_dir` (a dev tool
    has the same method), so it raises what :func:`resolve_stage_dir` raises.
    """
    if item.install_dir is not None:
        return staged_file(item.install_dir, item.artifact)
    return staged_file(await item.resolved_stage_dir(host), item.artifact)


def planned_final_path(item: StagedEntry, host: "Host") -> str:
    """Return the final path of *item*'s file as a plan names it, never contacting *host*.

    :func:`staged_path`'s preview twin, for a class's own ``plan`` (which may
    not read the host): ``plan.install.append(f"{planned_final_path(self, host)} --version")``.
    ``<install_dir>/<basename>`` when set, else the planned stage directory
    (:func:`planned_stage_dir`, whose undiscovered login home is
    :data:`LOGIN_HOME_PLACEHOLDER`) and the name.
    """
    if item.install_dir is not None:
        return str(staged_file(item.install_dir, item.artifact))
    where = planned_stage_dir(stage_dir=item.stage_dir, host=host, who=f"entry {item.name!r}")
    return str(staged_file(where.directory, item.artifact))


def places_staged_file(item: object) -> "TypeIs[StagedEntry]":
    """Whether *item* puts a file in a directory: it stages one, with an artifact and a key.

    ``stages_artifact`` true, an ``artifact``, and a ``stage_key``: the one
    test of "this entry places a file", asked by
    :func:`~otto.host.product.check_stage_collisions` (two entries, one file)
    and :func:`~otto.host.staged_files.staged_entries` (cleanup's removal).
    """
    return (
        bool(getattr(item, "stages_artifact", False))
        and getattr(item, "artifact", None) is not None
        and hasattr(item, "stage_key")
    )


def final_dir_key(item: StagedEntry, *, host: "Host") -> str:
    """Return the lab-load key of the directory *item*'s file ends in, never contacting *host*.

    :func:`staged_path`'s lab-load twin: ``install_dir`` when set, else the
    stage key (:meth:`StagedEntry.stage_key`). What
    :func:`check_stage_collisions` compares for two entries that END at one path.
    """
    if item.install_dir is not None:
        return str(item.install_dir)
    return item.stage_key(host=host)


def check_stage_collisions(host: "Host | Any") -> None:
    """Refuse two things on THIS host whose files would land on one path.

    Three checks, each over the artifact's basename: two entries that STAGE
    into one directory (the second ``put`` lands on the first's file); two
    that END in one directory (``final_dir_key``: ``install_dir`` when
    set, so two moves, or one move onto another's staged file, meet there);
    and one that stages into the directory another's file was moved to (its
    ``put`` overwrites that file, though each has its own ``install_dir``).
    Whichever installed later would silently get the other's build — two
    ``demo.ko`` from different trees, two ``app.tar`` images. The stage key
    is the RESOLVED staging directory plus the artifact's basename
    (:meth:`~otto.host.product.Product.resolved_stage_dir`), so the same
    basename under different directories is fine, and so is the same product
    on two hosts: a per-board build of one name is the normal shape, not a
    collision. Anything that places no file at all
    (:attr:`~otto.host.product.Product.stages_artifact`) is skipped — an
    ``llext`` extension and a pulled image have nothing to overwrite.

    BOTH seams are checked together. A ``kmod`` dev tool stages its ``.ko``
    through the very same ``host.load(dest_dir=...)`` a ``kmod`` product
    does, and by the time this runs both lists are populated — checking
    products alone would let a tool and a product overwrite each other in
    exactly the way this exists to stop. The message names each side's seam
    so the entry is findable.

    Runs at lab load, where nothing is connected: an entry that falls back to
    the login home is keyed on :data:`LOGIN_HOME` and meets only another
    fallback entry. It runs again from :func:`resolve_entry_stage_dir` once the
    home is known (``cached_login_home`` is then the real path), which is when
    an entry declaring that very directory is caught too.
    """
    from .errors import StageCollisionError  # function-local: off the product import path

    entries = _staged_file_entries(host)
    seen: dict[tuple[str, str], str] = {}
    ended: dict[tuple[str, str], tuple[int, str]] = {}
    for item, seam in entries:
        key = (item.stage_key(host=host), Path(item.artifact).name)
        first = seen.get(key)
        if first is not None:
            raise StageCollisionError(
                f"host {host.id}: {first} and {seam} {item.name!r} both stage "
                f"{key[1]!r} into {key[0]} — one would overwrite the other; give one of them "
                "its own 'stage_dir'"
            )
        seen[key] = f"{seam} {item.name!r}"
        # The same collision one step later: install_dir moves the staged file
        # to <install_dir>/<basename>, so two entries can end at one path
        # though they staged apart (or one's move lands on the other's file).
        final = (final_dir_key(item, host=host), key[1])
        other = ended.get(final)
        if other is not None:
            raise StageCollisionError(
                f"host {host.id}: {other[1]} and {seam} {item.name!r} both end at "
                f"'{final[0]}/{final[1]}' — one would overwrite the other; give one of them "
                "its own 'install_dir'"
            )
        ended[final] = (id(item), f"{seam} {item.name!r}")
    # One entry's put onto the path another's file was moved to: neither
    # check above meets it when each has its own install_dir.
    for item, seam in entries:
        staged = (item.stage_key(host=host), Path(item.artifact).name)
        owner = ended.get(staged)
        if owner is not None and owner[0] != id(item):
            raise StageCollisionError(
                f"host {host.id}: {seam} {item.name!r} stages {staged[1]!r} into "
                f"{staged[0]}, where {owner[1]}'s file ends — its put would overwrite that "
                "file; give one of them its own 'stage_dir' or 'install_dir'"
            )


def _staged_file_entries(host: "Host | Any") -> "list[tuple[StagedEntry, str]]":
    """Return every entry on *host* that places a file, with its seam, products then dev tools.

    The one population :func:`check_stage_collisions` compares and
    :func:`resolve_entry_stage_dir` asks about, so the two cannot disagree on
    which entries count. A host that carries neither list (a product author's
    stand-in in their own test) has no entries, so nothing can collide on it.
    """
    entries = [(p, "product") for p in getattr(host, "products", [])] + [
        (t, "dev tool") for t in getattr(host, "dev_tools", [])
    ]
    return [(item, seam) for item, seam in entries if places_staged_file(item)]


async def resolve_entry_stage_dir(item: object, stage_dir: Path, host: "Host", who: str) -> Path:
    """Resolve *item*'s staging directory, first refusing a collision that needs the home to see.

    The entry-level twin of :func:`resolve_stage_dir`, called by
    :meth:`Product.resolved_stage_dir` and the dev tool's, so every staging
    and cleanup path goes through it. At lab load an entry that falls back to
    the login home is keyed on a placeholder, so a pair where one falls back
    and the other declares the home's real path passes. A collision is
    possible only when this entry and another staged-file entry share an
    artifact basename and exactly one of them falls back; the question is
    answered in memory. Only then is the home read (``host.login_home()``,
    cached per host object) so :func:`check_stage_collisions` can compare real
    paths. An entry that falls back is checked too, since it reads the home
    anyway. An ordinary install therefore costs no extra host command.

    The check repeats on every call, because the home is cached after the
    first read and a refusal made once would let the next attempt through. An
    ad-hoc ``host.load`` with no ``dest_dir`` belongs to no entry and calls
    :func:`resolve_stage_dir` alone.
    """
    if places_staged_file(item) and _may_collide_through_home(item, host, who):
        discover = getattr(host, "login_home", None)
        if discover is not None:
            await discover()
        check_stage_collisions(host)
    return await resolve_stage_dir(stage_dir, host, who)


def _may_collide_through_home(item: StagedEntry, host: "Host", who: str) -> bool:
    """Whether *item* could share a file with another entry only once the login home is known.

    That is when it falls back to the home, or when another staged-file entry
    with the same artifact basename does while *item* does not.
    """
    if _declared_or_default(item.stage_dir, host, who) is None:
        return True
    name = Path(item.artifact).name
    return any(
        other is not item
        and Path(other.artifact).name == name
        and _declared_or_default(other.stage_dir, host, f"entry {other.name!r}") is None
        for other, _seam in _staged_file_entries(host)
    )


def has_stage_destination(item: StagedEntry, host: "Host") -> bool:
    """Whether the declaration and *host*'s capabilities give *item* a staging directory at all.

    ``False`` only for an entry with no declared ``stage_dir``, on a host with
    no ``default_dest_dir`` and no login-home concept: nothing was ever staged
    there, and :func:`resolve_stage_dir` would refuse. A host that HAS a login
    home answers ``True`` even when the home is not discovered yet; failing to
    discover it is a failure of whoever resolves, never "nothing staged".
    Never contacts *host*.
    """
    known = _declared_or_default(item.stage_dir, host, f"entry {item.name!r}")
    return known is not None or getattr(host, "login_home", None) is not None


def _creates_stage_dir(host: object) -> "TypeIs[PosixFileOps]":
    """Return whether staging on *host* makes a missing directory first (a shell ``mkdir``).

    The one predicate :func:`ensure_stage_dir` and :func:`stage_lines` share, so
    the plan names the ``mkdir -p`` exactly when the hook runs it.
    """
    from .file_ops import PosixFileOps  # local: keeps the host graph off the product import path

    return isinstance(host, PosixFileOps)


async def ensure_stage_dir(*, host: "Host", directory: Path, who: str) -> Result:
    """Create the resolved staging *directory* on *host* (``mkdir -p``) before a transfer.

    A remote transfer to a directory that does not exist writes the artifact
    ONTO that path as a file, and the next step (``chmod``, ``insmod``,
    ``docker load``) then fails far from the cause. Every staging kind calls
    this with the directory it is about to hand ``put`` or ``load``, so a
    missing ``stage_dir`` is made rather than clobbered; only a failed
    creation is an error, and its ``msg`` carries the shell's reason.

    Hosts without a shell ``mkdir`` (embedded targets) are left alone, as is a
    dry run: the transfer that follows announces the staging itself.
    """
    from .host import is_dry_run  # local: keeps the host graph off the product import path

    if not _creates_stage_dir(host) or is_dry_run():
        return Result(status=Status.Success)
    made = await host.mkdir(directory)
    if made.is_ok:
        return Result(status=Status.Success)
    reason = made.msg.strip() or f"mkdir exited {made.status.name}"
    return Result(
        status=made.status,
        msg=(
            f"{who}: cannot create stage_dir {str(directory)!r} on host "
            f"{getattr(host, 'id', '?')}: {reason}"
        ),
    )


class Product(ABC):
    """A unit of software-under-test deployed to a host (behavior contract)."""

    takes_install_dir: ClassVar[bool] = False
    """Whether a declared entry may name an ``install_dir``: the file moves there after
    staging. ``True`` on the ``shell`` and ``kmod`` kind classes (a ``class =``
    subclass inherits it); every other kind refuses the key at build."""

    @staticmethod
    def _moves_on(host: object) -> bool:
        """Whether *host* runs the ``mkdir``/``mv`` that moves the file into ``install_dir``.

        Asked by the declared build on the class an entry builds, so the
        foundation layer never imports this module; ``_creates_stage_dir``
        decides.
        """
        return _creates_stage_dir(host)

    install_dir: Path | None = None
    """Absolute directory the staged file is moved into, in the HOST's path domain;
    ``None`` leaves it in :attr:`stage_dir`. See ``move_to_install_dir``."""

    stage_dir: Path = Path()
    """Directory on the host this product's artifact is staged into, in the
    HOST's path domain. Empty (the default) means the host's own
    ``default_dest_dir`` -- see :meth:`resolved_stage_dir`. Every kind reads
    the same field: a ``shell`` product's artifact STAYS there (it is the
    product), while the transient kinds (``kmod``, ``docker_image``, the
    kernel-module dev tools) delete their staged copy once it is consumed."""

    name: str
    """Logical identity — used for logging, ``is_installed`` lookups, dedup,
    and as the ``<product>`` segment of the run tree (see :mod:`otto.layout`):
    a single path segment, never ``debug``."""

    owner: str | None = None
    """Owning project's name, stamped at lab ingest from the registering-project
    marker (see :func:`otto.registry.registering_project`). ``None`` = attached
    outside any project's init import. Default per-project actions filter on this."""

    cov_dir: str | None = None
    """Host-side directory this product writes its coverage counters under —
    the value it hands to ``GCOV_PREFIX``. A string in the HOST's path domain
    (it only ever appears in shell commands), distinct from the local
    staged ``<run>/cov`` root. ``None`` means the default ``/tmp/<name>``,
    which ingest stamps (:func:`stamp_cov_dir`) so a code product can read
    ``self.cov_dir`` when composing its install or run command.

    It must be absolute, normalized and at least two components deep
    (``/tmp/x``, never ``/tmp``), and no two products on one host may share
    it or nest one inside the other: ingest refuses the lab otherwise
    (:func:`validate_cov_dir`, :func:`~otto.host.factory.check_cov_dir_overlaps`).
    Uninstall leaves it alone; the counter reset removes the ``.gcda``
    counters under it, the directories they leave empty, and the directory
    itself once nothing at all is left in it (:func:`gcda_prune_files`);
    cleanup removes the counters and every empty directory
    (:mod:`otto.host.cov_sweep`)."""

    build_root: PurePosixPath | None = None
    """The directory this product's build ran in, as the build machine saw it.

    The one input to :attr:`gcov_prefix_strip`: an instrumented binary bakes
    each ``.gcda`` path in under this directory, and stripping its components
    leaves the counters at their build-relative paths under :attr:`cov_dir`.
    A declared product always has one (the ``build_root`` param, else the
    declaring project's root); ``None`` (the default) is a code product that
    did not say, and reading :attr:`gcov_prefix_strip` on it raises."""

    cov_dir_root_owned: ClassVar[bool] = False
    """Whether this kind's :attr:`cov_dir` is written as root, so it is cleared elevated.

    A property of the kind, never of one product: ``docker_image`` (docker
    creates the bind-mount source as root) and ``kmod`` (the kernel writes
    the counters) set it. The counter reset (:meth:`reset_coverage`) and the
    cleanup sweep both read it, so the dir has one answer to "who may delete
    here". The sweep's probe still asks unelevated first: a readable
    root-owned dir needs no sudo to look into."""

    uses_cov_dir: ClassVar[bool] = True
    """Whether this kind has a :attr:`cov_dir` at all.

    A kind that writes no coverage counters of its own sets it ``False``:
    ingest then leaves its :attr:`cov_dir` unset, unchecked, and out of the
    one-host overlap check, so its default ``/tmp/<name>`` never collides
    with a real product's directory. Such a kind must also answer
    :meth:`instrumented` ``False``: the coverage readers go by that."""

    creates_hosts: ClassVar[bool] = False
    """Whether installing this product brings up lab hosts that other products are installed on.

    The host carrying such a product is installed first and torn down last
    by the project-wide phases."""

    cov_dir_bind_mounted: ClassVar[bool] = False
    """Whether this kind's :attr:`cov_dir` is the source of a running container's bind mount.

    A property of the kind: ``docker_image`` sets it (its ``docker run``
    mounts :attr:`cov_dir` at the same path). The counter reset then keeps
    the emptied :attr:`cov_dir` instead of removing it
    (:func:`gcda_prune_files`'s *keep_cov_dir*): removing a bind mount's
    source leaves the container writing into a deleted directory, where
    every counter it writes afterwards fails and is lost."""

    install_order: int = 0
    """The install wave. Products install in ascending order, equal orders together.

    Set per product by ``install_order`` in its ``[[products]]`` entry, or as a
    subclass's class default. How the waves run is in
    :ref:`install-waves`; the key's rules are in :ref:`install-order-key`."""

    kind: str = "code"
    """The declared kind that built this product (``"shell"``, ``"kmod"``, ...),
    stamped by :meth:`~otto.declared.KindBuilder.build`; ``"code"`` for a
    product a provider constructed. Read by ``otto --list-products``."""

    origin: str = "provider"
    """The origin of this product, ``"declared"`` (a ``[[products]]`` entry) or
    ``"provider"`` (a :func:`register_product_provider` callback). Stamped at
    ingest; read by ``otto --list-products``."""

    source_entry: "DeclaredEntry | None" = None
    """The ``[[products]]`` entry that built this product, stamped by
    :meth:`~otto.declared.KindBuilder.build`; ``None`` for a provider product.
    ``otto --list-products`` uses it to tell which entries built somewhere."""

    debug_log_globs: Sequence[str] = ()
    """Host paths (literal or glob) of this product's own debug logs, hauled
    into ``logs/<host>/<name>/debug/`` by :meth:`get_debug_logs`. An immutable
    empty default on the ABC; subclasses assign their own list."""

    @property
    def gcov_prefix_strip(self) -> int:
        """The ``GCOV_PREFIX_STRIP`` that pairs with :attr:`build_root` (:func:`gcov_prefix_strip`).

        Raises:
            ValueError: :attr:`build_root` is ``None`` -- the strip is never a
                silent 0 -- or is not absolute, or contains ``..``.
        """
        if self.build_root is None:
            raise ValueError(
                f"product {self.name!r} has no build_root, so otto cannot compute "
                "GCOV_PREFIX_STRIP; set Product.build_root to the directory its build ran in"
            )
        try:
            return gcov_prefix_strip(build_root=self.build_root)
        except ValueError as e:
            raise ValueError(f"product {self.name!r}: {e} (got {str(self.build_root)!r})") from e

    @property
    def stages_artifact(self) -> bool:
        """Whether this product puts a FILE at ``<stage_dir>/<artifact basename>``.

        False on the base: a product is free to install itself from a package
        feed, a container registry or the device's own loader and place no
        file at all. The per-host staging-collision check
        (:func:`otto.host.factory.apply_providers`) keys on this -- two
        products that stage nothing cannot overwrite each other.
        """
        return False

    async def resolved_stage_dir(self, host: "Host") -> Path:
        """Return :attr:`stage_dir` resolved against *host* (:func:`resolve_stage_dir`).

        The single seam every kind goes through, so a kind's ``install`` can
        never name a different directory than its ``stage`` put the artifact
        in. Async because the fallback is the host's login home, which only
        the host can answer (read once per host object and cached; see
        :meth:`~otto.host.unix_host.UnixHost.login_home`).

        THE ONE OWNER of resolution: what this returns is absolute and is
        handed to ``put`` / ``host.load`` / a command line as-is. Nothing
        downstream resolves it again — applying the rule twice is how a
        relative answer became ``<home>/<home>/x.ko``.
        """
        return await resolve_entry_stage_dir(
            self, self.stage_dir, host, who=f"product {self.name!r}"
        )

    def stage_key(self, *, host: "Host") -> str:
        """:attr:`stage_dir` as a comparable key at lab load (:func:`stage_dir_key`)."""
        return stage_dir_key(self.stage_dir, host, who=f"product {self.name!r}")

    def plan(self, host: "Host") -> ProductPlan:
        """Describe what ``stage``, ``install`` and ``uninstall`` would do on *host*.

        Pure and synchronous: built from configuration and *host*'s declared
        attributes, never from a command. The base does not guess: empty step
        lists and one ``unchecked`` line naming this class, so a code-defined
        product shows as an honest gap until its author describes it. The
        built-in kinds override this, and a unit test runs their real hooks
        against a recording host to keep the description equal to the deed.
        """
        del host  # the base describes the class, not the host
        return unplanned(obj=self)

    @abstractmethod
    async def stage(self, host: "Host") -> Result:
        """Transfer/place this product's artifacts onto *host* (no install).

        Return any :class:`~otto.result.Result` — a bare one, or the
        :class:`~otto.result.CommandResult` of the command that did the work,
        whose retcode and output then reach the CLI's exit code untouched.
        """
        ...

    @abstractmethod
    async def install(self, host: "Host") -> Result:
        """Install this product's already-staged artifacts on *host*."""
        ...

    @abstractmethod
    async def uninstall(self, host: "Host") -> Result:
        """Remove this product from *host*."""
        ...

    @abstractmethod
    async def is_installed(self, host: "Host") -> bool:
        """Return True when this product is currently installed on *host*."""
        ...

    async def is_current(self, host: "Host") -> bool:  # noqa: ARG002 — required by the Product.is_current hook signature; overrides use host, this always-current default does not
        """Return whether this product's copy on *host* is made from the inputs held here now.

        "Here" is the machine running otto. Asked only of a product whose
        :meth:`is_installed` answered True, and only by the install-skip
        decision and status. An installed product that is not current is
        staged and installed again. Default: True, so an installed product is
        always passed over. Override for a product that can tell its
        installed copy is out of date.
        """
        return True

    async def get_logs(self, host: "Host", *, dest: Path) -> Result:  # noqa: ARG002 — required by the Product.get_logs hook signature; overrides use host/dest, this retrieves-nothing default does not
        """Retrieve this product's log files into local directory *dest*.

        Default: retrieves nothing, successfully — zero logs is not a
        failure. Override when the product produces logs; retrieval need
        not run on *host* (an external mechanism is fine). Write files
        under *dest*; the caller owns the directory layout above it.
        """
        return Result(status=Status.Success)

    async def get_debug_logs(self, host: "Host", *, dest: Path) -> Result:
        """Fetch :attr:`debug_log_globs` matches into local directory *dest*.

        Same rules as the host-level haul: literal entries fetched as declared,
        a glob needs the host's ``glob`` and fails loud without it, zero logs
        is success. Override for a product whose debug logs come another way.
        """
        from .log_haul import haul_globs  # a haul only: off the startup graph

        return await haul_globs(host, self.debug_log_globs, dest, who=f"product {self.name!r}")

    def instrumented(self) -> bool | None:
        """Whether this product's build carries coverage instrumentation.

        ``True``/``False`` when known, ``None`` when this product cannot tell
        (the ABC default — a code product that is not an :class:`ArtifactProduct`
        overrides this, typically by scanning its artifact with
        :func:`scan_for_instrumentation`). Local and synchronous: it runs
        before anything executes, over the artifact on the otto machine.
        """
        return None

    async def prepare_coverage(self, host: "Host") -> Result:  # noqa: ARG002 — hook signature; the default touches nothing on the host
        """Put this product's counters on disk under ``cov_dir`` before a fetch.

        Default: nothing to do, success — a user-space build writes its
        ``.gcda`` files as it runs. A kind whose counters live somewhere else
        first (a kernel module's live in the kernel) overrides this to
        materialise them; a failure skips the product for that run and is
        logged with host and product.
        """
        return Result(status=Status.Success)

    async def reset_coverage(self, host: "Host") -> Result:
        """Zero this product's counters on *host*.

        Default: delete every ``.gcda`` under ``cov_dir``, the dirs
        below it those deletions left empty, and ``cov_dir`` itself when
        nothing at all is left in it
        (:func:`~otto.host.product.gcda_prune_files`), then check that none
        is left — the pre-run ``--cov-clean``, the post-fetch clean and
        ``otto cov clean`` all come through here. A ``cov_dir`` that does
        not exist yet has nothing to clear and succeeds (see
        :func:`~otto.host.product.gcda_delete_cmd`); a counter that survives
        the removal, or a check that fails, is an Error naming it
        (:func:`~otto.host.product.gcda_check_cmd`). A kind whose counters
        also live elsewhere overrides this to zero them first, then awaits
        this default to finish.

        Raises:
            ValueError: ``name`` is not a single safe path segment;
                checked before any command is issued.
        """
        return await _clear_gcda(self, host)


_OwnedT = TypeVar("_OwnedT", "Product", "DevTool")
"""Either owner-stamped host attachment; both share :func:`_owned_by`."""


def _owned_by(items: "Iterable[_OwnedT]", owner: str | None) -> "list[_OwnedT]":
    """Return the *items* (products or dev tools) stamped with *owner*; ``None`` keeps them all.

    THE ONE owner filter. The host verbs call it
    (:meth:`~otto.host.host.BaseHost._owned_products`,
    :meth:`~otto.host.host.BaseHost._owned_dev_tools`), as do the wave runner
    (``otto.host.waves``) and the project questions and preview
    (:mod:`otto.project.actions`, :mod:`otto.project.plan`), which always pass
    a project's name: an unowned attachment belongs to no project's actions.
    ``None`` is "every item", not "the items with no owner": the pre-owner
    callers (``otto host <id> install-tools``, ``cleanup``) are host-global.
    """
    if owner is None:
        return list(items)
    return [item for item in items if item.owner == owner]


def cov_dir_of_name(name: str) -> str:
    """Return the default :attr:`Product.cov_dir` for a product called *name*."""
    return f"/tmp/{name}"  # noqa: S108 — the documented default


def cov_dir_of(product: Product) -> str:
    """*product*'s effective :attr:`Product.cov_dir`: the explicit value, else ``/tmp/<name>``."""
    return product.cov_dir or cov_dir_of_name(product.name)


def gcov_prefix_strip(*, build_root: PurePosixPath) -> int:
    """Return the ``GCOV_PREFIX_STRIP`` for a build that ran in *build_root*.

    THE ONE RESOLVER: every component of *build_root* is stripped, so a
    counter's baked path lands under ``GCOV_PREFIX`` at its path relative to
    the build root. Pure: the path is never resolved and no filesystem is
    read, because it names a directory on the build machine, which need not
    be this one.

    Raises:
        ValueError: *build_root* is relative (there is no count to take) or
            contains ``..`` (its depth is not the depth the compiler baked).
            The message names the rule, not the value: each caller quotes the
            value as its user wrote it.
    """
    if not build_root.is_absolute():
        raise ValueError("'build_root' must be absolute")
    if ".." in build_root.parts:
        raise ValueError(
            "'build_root' must not contain '..': otto never resolves it, so write the "
            "directory the build ran in"
        )
    return len(build_root.parts) - 1


def is_instrumented(product: Product) -> bool:
    """Whether *product*'s build is known to be instrumented: ``instrumented() is True``.

    A product that cannot tell (``None``) is not. The one predicate behind
    :func:`instrumented_products`, and behind every other place that acts on
    a product's coverage only when otto will also clean and fetch it.
    """
    return product.instrumented() is True


def instrumented_products(host: Any, products: Iterable[Product] | None = None) -> list[Product]:
    """*host*'s products whose build is known to be instrumented (``is_instrumented``).

    The counter reset, the fetch and the cleanup sweep all ask this one
    predicate. *products* narrows the question to a subset of the host's
    products (one owner's, say); ``None`` means all of them.
    """
    return [p for p in (host.products if products is None else products) if is_instrumented(p)]


def instrumented_by_host(hosts: Iterable[Any]) -> "list[tuple[Any, list[Product]]]":
    """Each of *hosts* with its :func:`instrumented_products`, in one walk.

    Every host builds its own instance of a product the fleet shares, so the
    walk runs inside one :func:`sharing_scans` block: an artifact is read
    once for the walk, not once per host that carries it. The block is the
    walk's alone, so the next call reads again and sees a rebuilt artifact.
    """
    with sharing_scans():
        return [(host, instrumented_products(host)) for host in hosts]


def any_instrumented(hosts: Iterable[Any]) -> bool:
    """Whether any product of any of *hosts* :func:`is_instrumented`, in one walk.

    :func:`instrumented_by_host`'s walk and reads, stopping at the first yes.
    """
    with sharing_scans():
        return any(is_instrumented(p) for host in hosts for p in host.products)


def product_verdicts(hosts: Iterable[Any]) -> "list[tuple[Any, Product, bool | None]]":
    """Every product of every one of *hosts* with its ``instrumented()`` verdict, in one walk.

    Host then declaration order, the verdict as the product gives it
    (``None`` included). :func:`instrumented_by_host`'s walk and reads.
    """
    with sharing_scans():
        return [(host, p, p.instrumented()) for host in hosts for p in host.products]


def cov_dir_products(host: Any, products: Iterable[Product]) -> list[Product]:
    """Those of *products* that have a ``cov_dir`` on *host* for coverage to probe or sweep.

    :func:`instrumented_products` first, then the two exclusions the counter
    reset does not need: an :class:`~otto.host.embedded_host.EmbeddedHost`
    has no host directory at all (its counters live in the firmware), and
    neither does a ``kind = "embedded"`` product. The presence probe, the
    leftover probe, the cleanup sweep and its preview all ask this one
    predicate, so a shell command never reaches a Zephyr console.
    """
    from .embedded_host import EmbeddedHost  # function-local: off the host import path

    if isinstance(host, EmbeddedHost):
        return []
    return [p for p in instrumented_products(host, products) if p.kind != "embedded"]


def stamp_cov_dir(product: Product) -> None:
    """Make :attr:`Product.cov_dir` concrete (ingest does this once per product)."""
    if product.cov_dir is None:
        product.cov_dir = cov_dir_of(product)


_COV_DIR_MIN_PARTS = 3
"""``/`` plus two components: ``PurePosixPath("/tmp/x").parts`` is ``("/", "tmp", "x")``."""


def is_top_level_dir(path: str) -> bool:
    """Whether the absolute *path* is ``/`` or one component below it (``/tmp``, ``/opt``).

    The one answer to "too shallow to be ours alone", shared by
    :func:`validate_cov_dir` and the stage directories cleanup tries to remove
    (:func:`~otto.host.staged_files.declared_stage_dirs`). A relative path is
    never top level: it is under a login home.
    """
    parts = PurePosixPath(path).parts
    return path.startswith("/") and len(parts) < _COV_DIR_MIN_PARTS


def validate_cov_dir(cov_dir: str, who: str) -> None:
    """Refuse a :attr:`Product.cov_dir` that is not absolute, normalized and two components deep.

    Ingest calls it right after :func:`stamp_cov_dir`, for every product.
    The rule keeps the coverage sweep's start path the directory the product
    meant: no ``..``, ``.``, ``//`` or trailing slash for ``find`` to read
    differently, and never ``/`` or a top-level directory such as ``/tmp``,
    whose counters could belong to anything on the host.
    """
    if not cov_dir.startswith("/"):
        _refuse_relative(
            cov_dir,
            who,
            field="cov_dir",
            remedy=(
                "Give the absolute host directory the product writes its counters under, "
                "for example /tmp/<name>."
            ),
        )
    if (
        cov_dir != posixpath.normpath(cov_dir)
        or cov_dir.startswith("//")
        or is_top_level_dir(cov_dir)
    ):
        raise ValueError(
            f"{who}: 'cov_dir' must be absolute, normalized, at least two components "
            f"(e.g. /tmp/x), got {cov_dir!r}: no '..', '.', '//' or trailing '/'"
        )


def gcda_find_cmd(cov_dir: str) -> str:
    """``find <cov_dir> -name '*.gcda' -type f``, with *cov_dir* shell-quoted.

    The one spelling of "the counters under *cov_dir*": the removal
    (:func:`gcda_remove_files`) appends ``-exec rm``, which the reset's
    removal (:func:`gcda_prune_files`) extends to prune the dirs it emptied,
    and the listing (:func:`gcda_list_cmd`) appends ``-print``. The quoting is load-bearing:
    an unquoted ``/opt/My App/cov`` would reach ``find`` as TWO start points,
    the second of them relative to the shell's cwd.
    """
    from .shell_quote import path_operand  # function-local: off the host import path

    return f"find {path_operand(cov_dir)} -name '*.gcda' -type f"


def gcda_remove_files(cov_dir: str) -> str:
    r"""Remove every ``.gcda`` regular file under *cov_dir*, one ``rm`` per file.

    ``find <cov_dir> -name '*.gcda' -type f -exec rm -f {} \;``. POSIX
    ``-exec``, never ``-delete``: that is a GNU/BusyBox extension a BusyBox
    build may compile out (the distro's 1.36.1 does, #842). ``{} \;``, never
    ``{} +``: BusyBox 1.36.1's ``+`` ignores ``ARG_MAX``, passes a fraction of
    a large tree's paths and still exits 0 (measured; see the 2026-11-04
    coverage and docker bed batch spec). ``\;`` does not carry ``rm``'s
    status, so a zero exit proves nothing: every caller verifies afterwards
    (:func:`gcda_check_cmd`).
    """
    return f"{gcda_find_cmd(cov_dir)} -exec rm -f {{}} \\;"


_NEWLINE_GLOB = "'*\n*'"
"""``find -path``'s pattern for "a path holding a newline", single-quoted with a literal newline.

A literal newline, never ``[[:cntrl:]]``: BusyBox 1.16.1 and 1.21.1 accept
the class and never match it (measured). Single quotes carry it through
:func:`~otto.host.privilege.run_sh_elevated`'s :func:`shlex.quote` intact."""


def gcda_prune_files(cov_dir: str, *, keep_cov_dir: bool = False) -> str:
    r"""Remove every ``.gcda`` under *cov_dir*, the dirs that left empty, then *cov_dir* if empty.

    The counter reset's removal: :func:`gcda_remove_files` with
    ``! -path '*<newline>*' -print`` appended, which prints a counter only
    once its ``rm`` succeeded, and never one whose path holds a newline.
    Each printed path's ancestor dirs strictly below *cov_dir* are listed by
    shell builtins alone (``case`` against the quoted *cov_dir*, the test
    :func:`path_under` makes, which relies on :func:`validate_cov_dir`
    refusing a trailing ``/`` that ``path_under`` strips and ``case`` does not, then
    ``${d%/*}``), sorted once with ``LC_ALL=C sort -ru`` so a child comes
    before its parent, and ``rmdir`` is tried on each:

    ``{ __otto_gcda_rc=$( { { <gcda_remove_files> ! -path '*<newline>*'
    -print; echo "$?" >&3; } | <ancestors> | { LC_ALL=C sort -ru 2>/dev/null || <drain>; }
    | while IFS= read -r d; do rmdir "$d" 2>/dev/null; done; } 3>&1 );
    rmdir <cov_dir> 2>/dev/null; test "$__otto_gcda_rc" = 0; }``

    One ``rm`` per counter, as cleanup's removal; one ``sort``, and one
    ``rmdir`` per distinct dir, per reset. ``rmdir`` refuses a dir that
    still holds anything, so a dir with a file of its own stays, and so do
    its parents. Only an ancestor of a removed counter is tried, so a dir
    below *cov_dir* that was already empty is not removed (it is content,
    and keeps *cov_dir* too), and the ``case`` bound keeps *cov_dir* itself
    and everything above it out of the list for every path ``find``
    printed. Cleanup, which owns every trace *cov_dir* included, sweeps
    every empty dir with :func:`gcda_remove_dirs` instead.

    Last, once the walk has finished, one ``rmdir`` of the quoted *cov_dir*
    itself, whatever it held before: it succeeds only when nothing at all is
    left in it, so a *cov_dir* holding any file or dir stays, and nothing
    above it is ever tried. Its status is never read. The next run's
    counters recreate it (libgcov, ``otto_kmodcov`` and the kernel method's
    copy all create the dirs they write into), and the pre-run presence
    probe (:func:`~otto.host.cov_sweep.probe_presence`) asks after the
    reset, so a *cov_dir* this removed is never mistaken for one lost.
    *keep_cov_dir* leaves that ``rmdir`` out, for a kind whose *cov_dir* is
    a running container's bind-mount source
    (:attr:`~Product.cov_dir_bind_mounted`). The operand is *cov_dir* as
    configured, never a line ``find`` printed, so no counter's name can
    forge it, and ``rmdir`` (one ``rmdir(2)``) refuses a symlink with
    ``ENOTDIR`` rather than follow it: a *cov_dir* that is a symlink stays,
    and so does the dir it names.

    The bound is textual: it holds only because each line read is one path
    ``find`` printed, and ``find`` never follows a symlink below its start.
    A counter whose path holds a newline would be read as two lines, the
    second a forged path that could lead ``rmdir`` through a symlink to an
    empty dir anywhere on the host (as root, for an elevated kind). So a
    counter whose path holds a newline (``_NEWLINE_GLOB``) is removed but
    never printed, and its dirs are left for cleanup.

    Removing a dir is best effort and never stops the counter removal: an
    ``rmdir`` that fails (a permission error, a dir something wrote into
    meanwhile) is silent, and a ``sort`` that fails is silent too and
    followed by a builtin-only drain of its input, so nothing upstream is killed by
    ``SIGPIPE`` with counters left to remove. A POSIX ``sh`` pipeline exits
    with its last stage's status, so ``find``'s own status is carried out
    on fd 3 and is the line's status: a ``find`` that cannot start or walk
    *cov_dir* still fails the removal. The variable that carries it keeps
    an ``__otto_`` prefix because it lands in the host's session shell.
    """
    from .shell_quote import path_operand  # function-local: off the host import path

    q = path_operand(cov_dir)
    find = f"{gcda_remove_files(cov_dir)} ! -path {_NEWLINE_GLOB} -print"
    ancestors = (
        "while IFS= read -r f; do d=${f%/*}; "
        f"while case $d in {q}/*) true;; *) false;; esac; "
        "do printf '%s\\n' \"$d\"; d=${d%/*}; done; done"
    )
    order = "{ LC_ALL=C sort -ru 2>/dev/null || while IFS= read -r _; do :; done; }"
    prune = 'while IFS= read -r d; do rmdir "$d" 2>/dev/null; done'
    root = "" if keep_cov_dir else f"rmdir {q} 2>/dev/null; "
    return (
        f'{{ __otto_gcda_rc=$( {{ {{ {find}; echo "$?" >&3; }} | '
        f"{ancestors} | {order} | {prune}; }} 3>&1 ); "
        f'{root}test "$__otto_gcda_rc" = 0; }}'
    )


def cov_dir_absent_test(cov_dir: str) -> str:
    """Build the shell test that holds only when *cov_dir* provably does not exist.

    ``{ __otto_d=<cov_dir>; while ! test -e "$__otto_d" && ! test -L
    "$__otto_d"; do __otto_d=${__otto_d%/*}; __otto_d=${__otto_d:-/}; done;
    test "$__otto_d" != <cov_dir> && { ! test -d "$__otto_d" || test -x
    "$__otto_d"; }; }``: climb from *cov_dir* to the nearest path that
    exists (``/`` always does), then hold when that is not *cov_dir* itself
    and nothing below it could be hidden: it is not a directory (a file, a
    dangling symlink), or it is one this user may search. The one guard of
    the counter reset's removal (:func:`gcda_delete_cmd`) and its check
    (:func:`gcda_check_cmd`), so an absent *cov_dir* (the normal state after
    a reset that removed it) is answered by the shell and ``find`` never
    runs on it. ``test -d <cov_dir>`` alone would not do: it is false for a
    dir behind an unreadable ancestor too, and a check guarded by it would
    report "clean" for a dir nobody could look into. Here that ancestor is
    the nearest path that exists, and it is not searchable, so the test is
    false and ``find`` runs, and says what stopped it. Builtins only; the
    variable keeps an ``__otto_`` prefix because it lands in the host's
    session shell, and *cov_dir* is quoted. Shared with the fetch's archive
    guard (:mod:`otto.coverage.fetcher.remote`), so "absent" means the
    same thing to the reset and the fetch, and with the staged-file question
    (:func:`~otto.host.staged_files.probe_script`), which asks it of any
    absolute path, not only a ``cov_dir``.

    Raises:
        ValueError: *cov_dir* is not absolute: the climb ends at ``/``, and
            a relative path would never reach it.
    """
    from .shell_quote import path_operand  # function-local: off the host import path

    if not cov_dir.startswith("/"):
        raise ValueError(f"cov_dir must be absolute, got {cov_dir!r}")

    q = path_operand(cov_dir)
    return (
        f'{{ __otto_d={q}; while ! test -e "$__otto_d" && ! test -L "$__otto_d"; '
        "do __otto_d=${__otto_d%/*}; __otto_d=${__otto_d:-/}; done; "
        f'test "$__otto_d" != {q} && {{ ! test -d "$__otto_d" || test -x "$__otto_d"; }}; }}'
    )


def gcda_delete_cmd(cov_dir: str, *, keep_cov_dir: bool = False) -> str:
    r"""Build the counter reset's removal line: :func:`gcda_prune_files`, guarded.

    ``<cov_dir_absent_test> || <gcda_prune_files>``: a directory that does
    not exist yet has nothing to clear and exits 0 — the default
    ``/tmp/<name>`` is gone after a reboot, and gcov only creates it when
    the product first exits. A ``find`` that cannot start or walk *cov_dir*
    (a permission error, an unreadable ancestor) exits non-zero, and
    :func:`gcda_prune_files` makes that the line's status; a counter that
    ``rm`` could not remove does not, which is what the reset's check
    (:func:`gcda_check_cmd`) is for. The line uses ``!``, ``||`` and pipes,
    so it needs a shell; an elevated caller must wrap it whole
    (:func:`~otto.host.privilege.run_sh_elevated`), and the emptied dirs,
    *cov_dir* included unless *keep_cov_dir*, are then removed under the
    same elevation as the counters. The guard also means the final
    ``rmdir`` of *cov_dir* never runs for one that did not exist.
    """
    removal = gcda_prune_files(cov_dir, keep_cov_dir=keep_cov_dir)
    return f"{cov_dir_absent_test(cov_dir)} || {removal}"


def gcda_list_cmd(cov_dir: str) -> str:
    """``find <cov_dir> -name '*.gcda' -type f -print``: list the counters under *cov_dir*.

    The one spelling of the listing, unguarded: the reset's check
    (:func:`gcda_check_cmd`) and the cleanup sweep's probe
    (:mod:`otto.host.cov_sweep`) both run it.
    """
    return f"{gcda_find_cmd(cov_dir)} -print"


def gcda_remove_dirs(cov_dir: str) -> str:
    r"""Remove every directory under *cov_dir*, *cov_dir* included, that is empty.

    ``find <cov_dir> -depth -type d -exec rmdir {} \;``: children first
    (``-depth``), so a tree that held only counters goes up to and including
    *cov_dir*. ``rmdir`` refuses a non-empty directory, which is the point:
    a dir that still holds anything stays, and so do its parents. Cleanup
    only (:func:`~otto.host.cov_sweep.remove_coverage`), after
    :func:`gcda_remove_files`; the counter reset never runs it (it removes
    only the dirs it emptied, and *cov_dir* once empty: :func:`gcda_prune_files`). Its status
    is meaningless (every refusal fails it) and is never read.
    """
    from .shell_quote import path_operand  # function-local: off the host import path

    return f"find {path_operand(cov_dir)} -depth -type d -exec rmdir {{}} \\;"


def marker_cmd(mark: str) -> str:
    r"""Build ``printf '\n%s\n' <mark>``: the line that opens a framed answer.

    A command's output on a host session is one merged stream, and whatever
    runs before the script (sudo's warnings, its answered prompt, PAM, a
    login shell) lands in it first. A framed script prints *mark* before its
    real answer, and :func:`after_marker` discards everything up to it. The
    leading newline puts a prompt that has no newline of its own (sudo on a
    LocalHost, whose stdin is a pipe) on a line apart from the answer.
    """
    return f"printf '\\n%s\\n' {mark}"


def after_marker(value: str, mark: str) -> str | None:
    """Return what follows the FIRST occurrence of *mark* in *value*; ``None`` if it never appears.

    The occurrence is matched anywhere, never as a whole line: a prompt
    without a trailing newline can share the marker's line. What precedes it
    was printed before the script ran, so it is never the script's answer.
    The reader of what follows classifies it fail-closed.
    """
    index = value.find(mark)
    return None if index < 0 else value[index + len(mark) :]


def failure_detail(output: str, retcode: int) -> str:
    """Render a failed command for a message: its output, or ``exit <rc>, no output``."""
    return output.strip() or f"exit {retcode}, no output"


_GCDA_CHECK_MARK = "otto-gcda-check"
"""The marker :func:`gcda_check_cmd` prints before ``find``'s answer."""

_GCDA_ABSENT_MARK = "otto-gcda-absent"
"""What :func:`gcda_check_cmd` prints, after its marker, for a provably absent ``cov_dir``."""


def gcda_check_cmd(cov_dir: str) -> str:
    r"""Build the reset's postcondition: list the ``.gcda`` files left under *cov_dir*.

    ``printf '\n%s\n' otto-gcda-check; if <cov_dir_absent_test>; then echo
    otto-gcda-absent; else LC_ALL=C find <cov_dir> -name '*.gcda' -type f
    -print 2>&1; fi``. The marker (:func:`marker_cmd`) frames the answer so
    what the session printed first is never read as ``find``'s. The guard is
    the removal's own (:func:`cov_dir_absent_test`): a *cov_dir* the reset
    removed, or that never existed, is answered by the shell, and the exit
    status is otherwise ``find``'s. The guard holds only when *cov_dir* is
    provably absent, so a dir behind an unreadable ancestor still reaches
    ``find``, which says what stopped it; :func:`classify_gcda_check` reads
    either answer. ``LC_ALL=C`` keeps the "No such file or directory" text
    that :func:`enoent_for_start` matches, for a *cov_dir* that vanished
    between the guard and ``find``.
    """
    return (
        f"{marker_cmd(_GCDA_CHECK_MARK)}; if {cov_dir_absent_test(cov_dir)}; "
        f"then echo {_GCDA_ABSENT_MARK}; else LC_ALL=C {gcda_list_cmd(cov_dir)} 2>&1; fi"
    )


_FIND_ENOENT = re.compile(r"^(?P<prog>\S+): (?P<path>.*): No such file or directory$")


_C_ESCAPES = {
    0x07: "\\a",
    0x08: "\\b",
    0x09: "\\t",
    0x0A: "\\n",
    0x0B: "\\v",
    0x0C: "\\f",
    0x0D: "\\r",
    0x27: "\\'",
    0x5C: "\\\\",
}
"""The bytes GNU's C-locale quoting renders as a C escape, not as octal."""

_PRINTABLE_FIRST, _PRINTABLE_LAST = 0x20, 0x7E
"""Printable ASCII, the bytes GNU's C-locale quoting leaves as they are (space to ``~``)."""


def _gnu_c_quoted(path: str) -> str:
    r"""*path* as GNU findutils quotes it in a C-locale diagnostic, byte for byte.

    gnulib's locale quoting in the C locale, measured on findutils 4.9.0:
    single quotes around; ``'`` and ``\`` backslashed; ``\a \b \t \n \v
    \f \r`` as C escapes; every other byte outside printable ASCII
    (control bytes, DEL, each byte of a UTF-8 character) as a three-digit
    octal escape, so ``café`` is ``'caf\303\251'``.
    """
    out = []
    for byte in os.fsencode(path):
        if byte in _C_ESCAPES:
            out.append(_C_ESCAPES[byte])
        elif _PRINTABLE_FIRST <= byte <= _PRINTABLE_LAST:
            out.append(chr(byte))
        else:
            out.append(f"\\{byte:03o}")
    return "'" + "".join(out) + "'"


def enoent_for_start(line: str, cov_dir: str) -> bool:
    """Whether *line* is ``find`` saying the start path *cov_dir* itself does not exist.

    The one matcher for "absent", shared by every probe of a ``cov_dir``. It
    accepts ``<prog>: <path>: No such file or directory`` where ``<prog>``
    is ``find`` or a path ending ``/find`` (GNU prints its ``argv[0]``), and
    ``<path>`` is *cov_dir* rendered the way a measured ``find`` renders it:
    bare (BusyBox) or GNU findutils' C-locale quoting (``_gnu_c_quoted``).
    A descendant's path, another path, or a path that merely contains the
    text does not match, and neither does a rendering no measured ``find``
    produces — that reads as an error, never as absent.
    """
    match = _FIND_ENOENT.match(line)
    if match is None:
        return False
    prog = match["prog"]
    if prog != "find" and not prog.endswith("/find"):
        return False
    return match["path"] in (cov_dir, _gnu_c_quoted(cov_dir))


@dataclass(frozen=True)
class GcdaFindError:
    """A ``find`` over a ``cov_dir`` failed: the tagged answer, never a bare string.

    Tagged so no command output — not even one that prints exactly
    ``absent`` — can collide with :func:`classify_gcda_check`'s ``"absent"``.
    """

    detail: str
    """What ``find`` printed, or ``exit <rc>, no output`` when silent (:func:`failure_detail`)."""


def path_under(line: str, cov_dir: str) -> bool:
    """Whether *line* is a path strictly below *cov_dir*, by path component."""
    return line.startswith(cov_dir.rstrip("/") + "/")


def classify_gcda_listing(
    cov_dir: str, lines: "list[str]", retcode: int
) -> "list[str] | Literal['absent'] | GcdaFindError":
    """Read ``find <cov_dir> -name '*.gcda' -type f -print``'s answer, fail-closed.

    The one reading of a counter listing (:func:`gcda_list_cmd`), shared by
    the reset's postcondition (:func:`classify_gcda_check`) and cleanup's
    probe (:mod:`otto.host.cov_sweep`). *lines* are ``find``'s non-empty
    output lines, *retcode* its exit status:

    - exit 0: the counters left (empty means clean), provided EVERY line is a
      path under *cov_dir* (:func:`path_under`) ending ``.gcda``; any other
      line is a :class:`GcdaFindError`, never a phantom counter;
    - non-zero, and exactly one line for which :func:`enoent_for_start`
      holds: ``"absent"``, nothing to check;
    - anything else: a :class:`GcdaFindError` carrying ``find``'s output.
    """
    text = "\n".join(lines)
    if retcode == 0:
        if all(path_under(line, cov_dir) and line.endswith(".gcda") for line in lines):
            return lines
        return GcdaFindError(text)
    if len(lines) == 1 and enoent_for_start(lines[0], cov_dir):
        return "absent"
    return GcdaFindError(failure_detail(text, retcode))


def classify_gcda_check(
    cov_dir: str, cmd: "CommandResult"
) -> "list[str] | Literal['absent'] | GcdaFindError":
    """Read the answer to :func:`gcda_check_cmd` for *cov_dir*, fail-closed.

    Only what follows the check's marker (:func:`after_marker`) is read; no
    marker at all is a :class:`GcdaFindError` carrying the whole output, and
    so is a zero exit otto marked failed. A zero exit whose one line is the
    guard's ``otto-gcda-absent`` is ``"absent"``; anything else that follows
    the marker is :func:`classify_gcda_listing`'s to read.

    A :class:`~otto.result.NotRunResult` has no output to read: the caller
    handles a decline before asking.
    """
    body = after_marker(cmd.output, _GCDA_CHECK_MARK)
    if body is None:
        return GcdaFindError(failure_detail(cmd.output, cmd.retcode))
    if cmd.retcode == 0 and not cmd.is_ok:
        return GcdaFindError(failure_detail(body, cmd.retcode))
    lines = [line for line in body.splitlines() if line]
    if cmd.retcode == 0 and lines == [_GCDA_ABSENT_MARK]:
        return "absent"  # the guard's answer: never a path under cov_dir, so never a listing
    return classify_gcda_listing(cov_dir, lines, cmd.retcode)


LEFTOVERS_SHOWN = 3
"""How many leftovers a failed reset or cleanup sweep names per product."""


# Spec: docs/superpowers/specs/2026-08-15-dry-run-contract-design.md
async def _clear_gcda(product: Product, host: "Host") -> Result:
    """Reset the counters: remove every ``.gcda`` under the product's ``cov_dir``, then check.

    Validates :attr:`Product.name` first. Runs :func:`gcda_delete_cmd`, then
    :func:`gcda_check_cmd`, both through the same runner — :func:`~otto.host.host.exec_own`, or
    for a kind whose :attr:`~Product.cov_dir_root_owned` is set,
    :func:`~otto.host.privilege.run_sh_elevated`, which wraps each line whole
    in ``sh -c`` (sudo takes an argv tail, so unwrapped it would run only
    ``!`` and the ``find`` after ``||`` would run unelevated) — so the check
    sees what the removal could. A ``--dry-run`` decline of either answers
    :attr:`~otto.utils.Status.NotRun`, never Error
    (:doc:`/extend/dry-run-contract`). Success means the removal ran **and**
    the check found no counter (or no ``cov_dir``); a counter left behind,
    or a check that failed, is an Error naming it, so stale counts never
    reach the next collection.
    """
    layout.validate_product_name(product.name)
    cov_dir = cov_dir_of(product)
    sudo = type(product).cov_dir_root_owned

    async def _run(script: str) -> "CommandResult | None":
        """*script*'s one command result, or ``None`` when the session declined it."""
        from .host import exec_own  # function-local: off the host import path

        if sudo:
            from .privilege import run_sh_elevated  # function-local: off the host import path

            results = await run_sh_elevated(host, script, timeout=60)
            return None if results.status is Status.NotRun else results.only
        result = await exec_own(host, script, timeout=60)
        return None if result.status is Status.NotRun else result

    removal = await _run(gcda_delete_cmd(cov_dir, keep_cov_dir=type(product).cov_dir_bind_mounted))
    if removal is None:
        return Result(status=Status.NotRun)
    # No product name in the messages: every consumer prefixes `<host>/<product>: `.
    if not removal.is_ok:
        detail = failure_detail(removal.output, removal.retcode)
        return Result(status=Status.Error, msg=f"deleting .gcda under {cov_dir} failed: {detail}")
    check = await _run(gcda_check_cmd(cov_dir))
    if check is None:
        return Result(status=Status.NotRun)
    answer = classify_gcda_check(cov_dir, check)
    if isinstance(answer, GcdaFindError):
        return Result(
            status=Status.Error, msg=f"checking .gcda under {cov_dir} failed: {answer.detail}"
        )
    if answer == "absent" or not answer:
        return Result(status=Status.Success)
    shown = ", ".join(answer[:LEFTOVERS_SHOWN])
    return Result(
        status=Status.Error,
        msg=f"deleting .gcda under {cov_dir} left {len(answer)} file(s): {shown}",
    )


INSTRUMENTATION_MARKERS: tuple[bytes, ...] = (b".gcda", b"__gcov_", b"__llvm_gcov")
"""Byte strings a coverage build leaves in its objects. ``.gcda`` is the
load-bearing one: GCC and clang both embed each translation unit's ``.gcda``
filename, and it survives ``strip``; the symbol prefixes catch unstripped
binaries whose filename strings were relocated."""

_SCAN_CHUNK = 1 << 20

ARCHIVE_SUFFIXES: tuple[str, ...] = (
    ".tar",
    ".tar.gz",
    ".tgz",
    ".tar.xz",
    ".tar.bz2",
    ".zip",
    ".gz",
    ".xz",
    ".bz2",
    ".zst",
)
"""Artifact names the scan never opens. An archive's bytes say nothing about
the objects inside it — a compressed one hides every marker, an uncompressed
one may show a marker from a file that is not the product — so it answers
``None`` (unknown), which is what puts the ``instrumented = true`` remedy in
front of the reader."""


def _scan_file(path: Path) -> bool | None:
    """Scan one file, or ``None`` when it cannot be read (permissions, races)."""
    overlap = max(len(m) for m in INSTRUMENTATION_MARKERS) - 1
    tail = b""
    try:
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(_SCAN_CHUNK)
                if not chunk:
                    return False
                window = tail + chunk
                if any(marker in window for marker in INSTRUMENTATION_MARKERS):
                    return True
                tail = window[-overlap:]
    except OSError:
        return None


_ScanKey = tuple[str, int, int, int, int, int]
"""A file and the state its bytes were read in: path, device, inode, size, mtime and ctime (ns)."""


class _ScanShare:
    """The answers of one :func:`sharing_scans` block, and whether it has ended.

    The context variable holds the holder, not the answers: a task created
    inside the block copies the context and so keeps a reference after the
    block ends. The block's exit marks the holder ended and empties it, so
    that reference neither serves nor stores an answer.
    """

    __slots__ = ("answers", "ended")

    def __init__(self) -> None:
        self.answers: dict[_ScanKey, bool] = {}
        self.ended = False

    def end(self) -> None:
        """End the block: serve and store nothing from now on."""
        self.ended = True
        self.answers.clear()


_shared_scans: ContextVar["_ScanShare | None"] = ContextVar("otto_shared_scans", default=None)
"""The holder of the :func:`sharing_scans` block this context runs in, or ``None``."""


def _open_share() -> "_ScanShare | None":
    """Return the holder of the block open here: ``None`` outside one or under an ended one."""
    share = _shared_scans.get()
    return None if share is None or share.ended else share


@contextmanager
def sharing_scans() -> Generator[None]:
    """Read each file once for every :func:`scan_for_instrumentation` inside the block.

    For one walk that asks one question of many items
    (:func:`product_verdicts`, :func:`instrumented_by_host`,
    :func:`any_instrumented`, or a per-host fan-out opened inside the
    block). Each host builds its own instance of a shared product, so
    without this an artifact is read once per host that carries it. Scope a
    block to one walk, never to a run: a product rebuilt between two walks
    must be read again.

    What is shared is exactly this: a file's answer, for the state ``stat``
    reported when it was read — path, device, inode, size, mtime and ctime.
    Every scan still stats the file, and a different value of any of them
    reads it again. A change ``stat`` does not report is not seen: bytes
    written through a shared ``mmap`` after the page's first write fault
    (the kernel stamps the times once per dirtying, not once per write), and
    a same-size rewrite, or a delete and recreate that reuses the inode,
    within one tick of the timestamp clock (a coarse-timestamp filesystem
    such as NFS or FAT, or a kernel that stamps times from its coarse clock
    without multigrain timestamps). Such a file answers, for the rest of
    the block, as it did at its first read: the answer one read at that
    moment gives, not the one a read at the later moment would. An
    unreadable file is not an answer and is tried again. A nested block
    joins the open one.

    Nothing outlives the block. A task created inside it inherits the block
    while it is open; once the block ends, a scan in that task reads as it
    would outside any block, and a block the task opens is a fresh one.
    Leaving the block never raises, even from a context other than the one
    it was entered in (a block held across a ``yield``).
    """
    if _open_share() is not None:
        yield
        return
    share = _ScanShare()
    token = _shared_scans.set(share)
    try:
        yield
    finally:
        share.end()
        # Left from another context the token cannot be reset; the holder is
        # already ended, so what that context still references is inert.
        with suppress(ValueError):
            _shared_scans.reset(token)


def _regular_file_state(path: Path) -> "os.stat_result | bool":
    """Answer ``path.is_file()``, as the stat behind a yes.

    One ``stat`` serves both the question and :func:`_scan_regular_file`'s
    sharing. When it fails, ``is_file`` itself answers, so a path that cannot
    be statted means what it always meant; ``True`` is then a file that
    appeared between the two calls, whose state is not known.
    """
    try:
        st = path.stat()
    except (OSError, ValueError):
        return path.is_file()
    return st if S_ISREG(st.st_mode) else False


def _scan_regular_file(path: Path, state: "os.stat_result | bool") -> bool | None:
    """Return :func:`_scan_file` of *path*, shared inside a :func:`sharing_scans`.

    *state* is :func:`_regular_file_state`'s yes for *path*.
    """
    share = _open_share()
    if share is None or isinstance(state, bool):
        return _scan_file(path)
    shared = share.answers
    key = (
        os.fspath(path),
        state.st_dev,
        state.st_ino,
        state.st_size,
        state.st_mtime_ns,
        state.st_ctime_ns,
    )
    found = shared.get(key)
    if found is None:
        found = _scan_file(path)
        if found is not None:
            shared[key] = found
    return found


def scan_for_instrumentation(path: Path) -> bool | None:
    """Scan *path* for :data:`INSTRUMENTATION_MARKERS`.

    A regular file answers ``True``/``False``, or ``None`` when it cannot be
    read (permissions, a race with deletion) or when its name ends in one of
    :data:`ARCHIVE_SUFFIXES` — the scan cannot see inside archives, so the
    tri-state means "cannot tell", not "clean".
    A directory answers ``True`` when any regular file under it hits, else
    ``None`` — an unreadable member is skipped rather than raised, so a clean
    directory is unknown, not clean.
    A missing path is ``None``.

    Inside a :func:`sharing_scans` block a file ``stat`` reports unchanged
    since it was read in the block is not read again, and answers as at that
    read. A change ``stat`` cannot see (a write through a shared ``mmap``, a
    same-size rewrite within one timestamp tick) is therefore not seen until
    the block ends: :func:`sharing_scans` states the limit exactly.
    """
    state = _regular_file_state(path)
    if state is not False:
        if path.name.lower().endswith(ARCHIVE_SUFFIXES):
            return None
        return _scan_regular_file(path, state)
    if path.is_dir():
        for candidate in sorted(path.rglob("*")):
            state = _regular_file_state(candidate)
            if state is not False and _scan_regular_file(candidate, state) is True:
                return True
        return None
    return None


def hook_owner(obj: object, hook: str) -> type:
    """Return the class that defines *hook* for *obj*: the first in its MRO with it in ``vars``.

    The one "which class defines this hook" lookup: a plan asks it to tell a
    kind's own step from one a subclass replaced, and staged-file cleanup asks
    it whether a ``class =`` subclass replaced ``stage``.
    """
    return next(c for c in type(obj).__mro__ if hook in vars(c))


def stage_replaced(item: object, kind: type) -> bool:
    """Whether *item*'s class replaced the ``stage`` of *kind*, the kind class it subclasses.

    The one rule (over :func:`hook_owner`) by which a plan drops the kind's
    staging lines (:func:`shell_plan`, the kmod plans) and staged-file
    cleanup leaves a ``class =`` entry's file alone: a ``stage`` defined
    below every class of *kind*'s MRO is the subclass's own code.
    """
    return hook_owner(item, "stage") not in kind.__mro__


async def run_declared_command(host: "Host", command: str | None) -> Result:
    """Run a declared ``install``/``uninstall`` string on *host*; no string is a success.

    The shell product's and the shell dev tool's install and uninstall: with
    no command, staging already placed the artifact and there is nothing to run.
    """
    if command is None:
        return Result(status=Status.Success)
    return await host.run(command)


async def declared_check(host: "Host", command: str | None) -> bool:
    """Run a declared ``check`` string on *host*: installed when it succeeds.

    No string means "not installed": otto then stages and installs again, which
    is safe for the single-artifact cases the shell kind serves.
    """
    if command is None:
        return False
    return (await host.run(command)).status is Status.Success


async def stage_artifact(item: "StagedEntry", host: "Host", *, who: str) -> Result:
    """Put *item*'s artifact into its resolved stage directory, returning ``host.put``'s result.

    ``put`` is handed the RESOLVED, absolute directory: ``put``'s own
    ``_resolve_dest`` knows the host's ``default_dest_dir`` but not the
    login-home fallback, so passing the raw value would land the artifact
    somewhere the installing command does not name. A missing directory is
    created first (:func:`ensure_stage_dir`). Shared by every product and dev
    tool that stages one file with ``host.put``.
    """
    directory = await item.resolved_stage_dir(host)
    made = await ensure_stage_dir(host=host, directory=directory, who=who)
    if not made.is_ok:
        return made
    put = await host.put(item.artifact, directory)
    if not put.is_ok:
        return put
    moved = await move_to_install_dir(item, host, who=who, directory=directory)
    return put if moved.status is Status.Success else moved


def moves_to_install_dir(install_dir: Path | None, directory: "Path | str | None") -> bool:
    """Whether a file staged in *directory* is moved: there is an *install_dir*, and it differs.

    THE "is the file moved" answer: ``move_to_install_dir`` skips on it,
    cleanup's elevation and the cleanup preview ask it, and so does
    :func:`stage_lines`. *directory* ``None`` is a stage directory a plan
    could not name: moved. A plan's ``<login home>`` placeholder never equals
    an absolute ``install_dir``, so it is moved too.
    """
    if install_dir is None:
        return False
    return directory is None or Path(install_dir) != Path(directory)


@dataclass(frozen=True)
class RootWork:
    """How root-only file work runs on a host: :func:`root_work`'s answer.

    *user* is the account a one-shot ``exec`` runs it as (``ROOT_LOGIN`` on a
    container, where staging and cleanup already run as root that way), else
    ``None``: the session's own user, ``sudo``-elevated when *sudo*.
    """

    sudo: bool
    user: str | None = None


def root_work(host: object, *, session_is_root: bool) -> RootWork:
    """Return how root-only file work runs on *host*: THE decision.

    The move into ``install_dir``, cleanup's removals (the elevated ones and,
    on a container, the batch) and both previews ask it. A container runs it
    as ``ROOT_LOGIN`` through a one-shot ``exec`` (the way its transfer's
    ``mkdir``, ``chmod`` and ``chown`` run), never ``sudo``: a root-only
    image need not carry ``sudo``. Every other host runs it in the session,
    under ``sudo`` unless *session_is_root*. A live run passes the live
    session's answer (``live_root_work``), a plan the configured login's
    (:func:`elevates`).
    """
    from .docker_host import DockerContainerHost  # function-local: off the host import path
    from .identity import ROOT_LOGIN

    if isinstance(host, DockerContainerHost):
        return RootWork(sudo=False, user=ROOT_LOGIN)
    return RootWork(sudo=not session_is_root)


def live_root_work(host: "Host") -> RootWork:
    """Return :func:`root_work` for *host*'s live session (``host.root_work_needs_sudo()``).

    Read off the host, as :func:`elevates` reads ``configured_login_user``:
    every :class:`~otto.host.privilege.PosixPrivilege` host answers it. A
    host with file commands but no privilege model has no sudo to ask for,
    so its session counts as root.
    """
    needs = getattr(host, "root_work_needs_sudo", None)
    needs_sudo = bool(needs()) if callable(needs) else False
    return root_work(host, session_is_root=not needs_sudo)


SUDO_ASSUMED = (
    "sudo is assumed because the login user is not root; a real run measures how {host} elevates"
)
"""The plan's gap line for the ``sudo`` :func:`elevates` assumes: ``insmod``, ``rmmod``, a move."""


def elevates(host: Any) -> bool:
    """Whether a plan shows ``sudo`` on root-only work on *host*: the preview's rule, every kind.

    :func:`root_work`'s ``sudo`` for the login the lab data configures, which
    is all a plan may read (:meth:`~otto.host.host.BaseHost.configured_login_user`,
    no host contact): the ``insmod``/``rmmod`` lines, the move into
    ``install_dir`` and cleanup's removal. A host that names no login is
    treated as not root; a container shows no ``sudo``.
    """
    from .identity import is_root

    configured = getattr(host, "configured_login_user", None)
    login = configured() if callable(configured) else ""
    return root_work(host, session_is_root=is_root(login)).sudo


async def root_work_results(
    host: "Host", command: str, *, timeout: float | None = None
) -> "Results":
    """Run *command*, ONE simple root-only command otto wrote, as ``live_root_work`` says.

    The one dispatch of root work on a host: on a container,
    ``exec_own(..., user=ROOT_LOGIN)``; elsewhere ``run_own(..., sudo=...)``,
    elevated only when the session is not already root. The elevation
    prefixes the one command (the sudo or su choice, the prompt, the
    password), so it must stay a single simple command. Returns what ran,
    unread: a dry run's decline included. :func:`run_root_work` reads it.
    """
    from ..result import Results
    from .host import exec_own, run_own, run_turn  # function-local: off the host import path

    work = live_root_work(host)
    if work.user is not None:
        if timeout is None:
            one = await exec_own(host, command, user=work.user)
        else:
            one = await exec_own(host, command, user=work.user, timeout=timeout)
        return Results.collect(items=[one])
    async with run_turn(host):
        sudo = live_root_work(host).sudo  # read again: another task may have switched the user
        if timeout is None:
            return await run_own(host, command, sudo=sudo)
        return await run_own(host, command, sudo=sudo, timeout=timeout)


async def run_root_work(host: "Host", command: str, *, timeout: float | None = None) -> Result:
    """Run *command* as :func:`root_work_results` does, and read the outcome.

    Success; ``NotRun`` for a dry run's decline; else an Error whose ``msg``
    is :func:`failure_detail` of what the command said.
    """
    results = await root_work_results(host, command, timeout=timeout)
    status = results.status
    # A declined command has no output to read: answer before touching it.
    if status is Status.NotRun or status.is_ok:
        return Result(status=status)
    first = results[0] if len(results) else None
    output, retcode = (first.output, first.retcode) if first is not None else ("", -1)
    return Result(status=status, msg=failure_detail(output, retcode))


async def move_to_install_dir(
    item: "StagedEntry", host: "Host", *, who: str, directory: Path | None = None
) -> Result:
    """Move *item*'s staged file from its stage directory into its ``install_dir``.

    Nothing is sent, and the answer is success, when ``install_dir`` is unset
    or is the resolved stage directory. Otherwise each of
    ``move_commands`` runs in order through :func:`run_root_work` (``sudo``
    unless the session is root; as root, no ``sudo``, on a container), and
    the first failure stops the rest. A dry run's decline passes through as
    ``NotRun``; a failure is an Error naming *who*, both paths and the output.
    *directory* is the stage directory the caller already resolved
    (``stage_artifact``'s); left out, it is resolved here.
    """
    if item.install_dir is None:
        return Result(status=Status.Success)
    if directory is None:
        directory = await item.resolved_stage_dir(host)
    if not moves_to_install_dir(item.install_dir, directory):
        return Result(status=Status.Success)
    staged = staged_file(directory, item.artifact)
    for command in move_commands(staged=str(staged), install_dir=str(item.install_dir)):
        ran = await run_root_work(host, command)
        if ran.status is Status.NotRun:
            return ran
        if not ran.is_ok:
            return Result(
                status=ran.status,
                msg=(
                    f"{who}: cannot move {str(staged)!r} into install_dir "
                    f"{str(item.install_dir)!r}: {ran.msg}"
                ),
            )
    return Result(status=Status.Success)


def stage_dir_of_plan(*, stage_dir: Path, host: "Host", who: str) -> str | None:
    """Return the directory a plan names for *stage_dir* on *host*; ``None`` when refused.

    :func:`planned_stage_dir`'s directory (the login-home placeholder when it
    falls through), without its gap and refusal lines: the answer the
    ``planned_stage_dir`` methods give a subclass writing its own plan.
    """
    where = planned_stage_dir(stage_dir=stage_dir, host=host, who=who)
    return None if where.refusal is not None else where.directory


def _code_note(cls: type, hook: str) -> str:
    """Name a *hook* defined in code by *cls* that the plan has no lines for."""
    return f"{hook}: {cls.__name__}.{hook} (code, not previewed); override plan() to describe it"


def _replaced_note(owner: type, kind: type, hook: str) -> str:
    """Name a *hook* *owner* defines over the *kind* class whose lines the plan shows."""
    return (
        f"{hook}: {owner.__name__}.{hook} replaces {kind.__name__}.{hook} (code, not previewed); "
        f"the {hook} steps shown run only if it calls super().{hook}(); "
        "override plan() to describe it"
    )


_NOTED_HOOKS = ("stage", "install", "uninstall")
"""The hooks :func:`plan_of` notes when a class the plan does not know defines them."""


def plan_of(item: "Product | DevTool", host: "Host") -> ProductPlan:
    """Return the plan of a product or dev tool, noting each hook the plan does not describe.

    Every plan is requested through here. The plan is *item*'s own
    ``plan(host)``. For ``stage``, ``install`` and ``uninstall``, a hook a
    subclass replaced without overriding ``plan`` gets one note in
    ``unchecked`` (:func:`override_note`): the kind's lines for that hook
    stay, and the note says they run only through ``super()``; with no
    lines, the note names the method alone. A class whose ``plan`` is the
    abstract base's already says nothing is previewed, and gets no note.
    """
    plan = item.plan(host)
    # A copy: a plan() that returns a cached object must not gather notes per call.
    plan = replace(plan, unchecked=[*plan.unchecked])
    for hook in _NOTED_HOOKS:
        note = override_note(item, hook, plan)
        if note is not None:
            plan.unchecked.append(note)
    return plan


def override_note(item: object, hook: str, plan: ProductPlan) -> str | None:
    """Return the note :func:`plan_of` adds to *plan* for *item*'s *hook*, or ``None``.

    The one place the note rule lives: *hook* is noted when the class that
    defines it comes earlier in ``type(item).__mro__`` than the class that
    defines ``plan``, and ``plan`` is not the abstract base's. A caller that
    later drops a hook's lines (an embedded library plan) asks this to drop
    that hook's note too.
    """
    from .dev_tool import DevTool

    if not isinstance(item, (Product, DevTool)):
        return None  # a duck-typed stand-in has no class hierarchy to read
    plan_owner = hook_owner(item, "plan")
    if plan_owner in (Product, DevTool):
        return None
    mro = type(item).__mro__
    owner = hook_owner(item, hook)
    at = mro.index(owner)
    if at >= mro.index(plan_owner):
        return None
    # Every hook is declared on Product or DevTool, so a real kind always has a
    # next definer; None is only a hand-built class with no base hook.
    kind = next((c for c in mro[at + 1 :] if hook in vars(c)), None)
    if getattr(plan, hook) and kind is not None:
        return _replaced_note(owner, kind, hook)
    return _code_note(owner, hook)


def shell_plan(item: Any, host: "Host", *, kind_cls: type, noun: str) -> ProductPlan:
    """Plan a shell product or shell dev tool: its staging and its declared command strings.

    *kind_cls* is the kind class (:class:`ShellProduct` or
    :class:`~otto.host.dev_tool.ShellTool`) and *noun* how messages name the
    item (``"product"``, ``"dev tool"``). A ``stage`` a subclass replaced is
    not previewed: its staging lines and the stage-directory lookup are
    dropped, since its code need not stage there. A replaced ``install`` or
    ``uninstall`` keeps the declared string. :func:`plan_of` notes each
    replaced hook.
    """
    unchecked: list[str] = []
    staging: list[str] = []
    if not stage_replaced(item, kind_cls):
        where = planned_stage_dir(stage_dir=item.stage_dir, host=host, who=f"{noun} {item.name!r}")
        if where.refusal is not None:
            return ProductPlan(unchecked=[where.refusal], install_refused=True)
        if where.unchecked is not None:
            unchecked.append(where.unchecked)
        elevated = elevates(host)
        staging = stage_lines(
            host=host,
            local=item.artifact,
            directory=where.directory,
            install_dir=item.install_dir,
            elevated=elevated,
        )
        if elevated and moves_to_install_dir(item.install_dir, where.directory):
            unchecked.append(SUDO_ASSUMED.format(host=getattr(host, "id", "?")))
    return ProductPlan(
        stage=staging,
        install=[] if item.install_cmd is None else [item.install_cmd],
        uninstall=[] if item.uninstall_cmd is None else [item.uninstall_cmd],
        unchecked=unchecked,
    )


@dataclass(kw_only=True)
class ArtifactProduct(Product):
    """Base for a product that *is* a single artifact file, staged with ``host.put``.

    Every built-in product kind inherits it. ``stage()`` transfers the
    artifact via :meth:`~otto.host.host.Host.put`. ``name`` defaults to the
    artifact's basename. ``install``/``uninstall``/``is_installed`` remain
    abstract: each kind, or a project's own subclass, says what they do.
    """

    artifact: Path
    """Local path to the artifact file to stage onto the host."""

    name: str = ""
    """Logical name; defaults to ``artifact.name`` when left empty."""

    stage_dir: Path = field(default_factory=Path)
    """See :attr:`Product.stage_dir <otto.host.product.Product.stage_dir>`; a
    dataclass field so kinds can pass it. Empty is resolved against the host's
    ``default_dest_dir`` by :meth:`~otto.host.host.Host.put` and, identically,
    by :meth:`~otto.host.product.Product.resolved_stage_dir`."""

    install_dir: Path | None = None
    """See :attr:`Product.install_dir <otto.host.product.Product.install_dir>`; a
    dataclass field so kinds can pass it."""

    cov_dir: str | None = None
    """See :attr:`Product.cov_dir <otto.host.product.Product.cov_dir>`; a dataclass
    field so kinds can pass it."""

    build_root: PurePosixPath | None = None
    """See :attr:`Product.build_root <otto.host.product.Product.build_root>`; a
    dataclass field so kinds can pass it."""

    debug_log_globs: Sequence[str] = field(default_factory=list)
    """See :attr:`Product.debug_log_globs <otto.host.product.Product.debug_log_globs>`."""

    instrumented_override: bool | None = None
    """Forces :meth:`instrumented() <otto.host.product.Product.instrumented>`'s
    verdict when the scan cannot answer — an archive the scan cannot see
    inside, or a build whose provenance is known out of band. ``None`` = scan
    the artifact. Every declared kind's ``instrumented`` param lands here,
    which is why it lives on the base."""

    def __post_init__(self) -> None:
        if not self.name:
            self.name = self.artifact.name

    @property
    @override
    def stages_artifact(self) -> bool:
        """Answer True — the artifact IS the product, and it lands under ``stage_dir``."""
        return True

    def planned_stage_dir(self, host: "Host") -> str | None:
        """Return the stage directory the kind's plan names on *host*, or ``None`` when refused.

        Pure, like :meth:`~otto.host.product.Product.plan`: a declared
        ``stage_dir``, the host's ``default_dest_dir`` or an already-known
        login home, else the ``<login home>`` placeholder. ``None`` means the
        kind's plan refuses the install for want of a directory, or that the
        kind stages nothing (:attr:`stages_artifact` is false: an embedded
        extension, whose load is the transfer, or a docker image pulled by
        reference). A subclass names its staged file in its own plan with
        this, since a plan may not ask the host. It is this item's directory
        string; the module function :func:`~otto.host.product.planned_stage_dir`
        is the internal resolver it is built on.
        """
        if not self.stages_artifact:
            return None
        return stage_dir_of_plan(stage_dir=self.stage_dir, host=host, who=f"product {self.name!r}")

    @override
    async def stage(self, host: "Host") -> Result:
        """Transfer the artifact, returning ``host.put``'s result (``stage_artifact``)."""
        return await stage_artifact(self, host, who=f"product {self.name!r}")

    @override
    def instrumented(self) -> bool | None:
        """Return :attr:`instrumented_override` when set, else scan the artifact.

        The scan is :func:`scan_for_instrumentation` over :attr:`artifact`.
        """
        if self.instrumented_override is not None:
            return self.instrumented_override
        return scan_for_instrumentation(self.artifact)


@dataclass(kw_only=True)
class ShellProduct(ArtifactProduct):
    """The ``shell`` product kind: one artifact staged with ``host.put``, and three command strings.

    ``install``, ``uninstall`` and ``is_installed`` run :attr:`install_cmd`,
    :attr:`uninstall_cmd` and :attr:`check_cmd` on the host. Without an
    install command, install is a success (staging placed the artifact);
    without a check command, :meth:`is_installed` answers False, so otto
    stages and installs again. A ``kind = "shell"`` entry builds this class;
    a ``class = "pkg.mod:Sub"`` entry naming a subclass builds that subclass
    from the same keys (:meth:`from_entry`), and the subclass overrides any
    hook.
    """

    takes_install_dir: ClassVar[bool] = True

    install_cmd: str | None = None
    """The ``install`` command string, placeholders filled; ``None`` = nothing to run."""

    uninstall_cmd: str | None = None
    """The ``uninstall`` command string; ``None`` = nothing to run."""

    check_cmd: str | None = None
    """The ``check`` command string; installed when it succeeds, ``None`` = never installed."""

    @classmethod
    def from_entry(cls, entry: DeclaredEntry, host: "Host") -> Self:
        """Build *cls* from a ``[[products]]`` entry's keys: the ``shell`` kind's parsing.

        The ``shell`` kind and a ``class =`` entry naming a subclass both
        come here, so a key means the same thing on both routes. A field the
        subclass adds is read from the key of the same name.

        A subclass rarely overrides this; one that does calls
        ``super().from_entry(entry, host)`` to keep the kind's parsing and returns
        that instance. *entry* is read-only (never mutate ``entry.params``), and the
        fields a subclass adds with ``@dataclass`` are already read here.
        """
        from .shell_kind import shell_args  # function-local: shell_kind imports this module

        del host  # the shell kind reads nothing off the host
        return cls(**shell_args(entry, cls, ShellProduct))

    @override
    async def install(self, host: "Host") -> Result:
        """Run :attr:`install_cmd` on *host*; no command is a success."""
        return await run_declared_command(host, self.install_cmd)

    @override
    async def uninstall(self, host: "Host") -> Result:
        """Run :attr:`uninstall_cmd` on *host*; no command is a success."""
        return await run_declared_command(host, self.uninstall_cmd)

    @override
    async def is_installed(self, host: "Host") -> bool:
        """Run :attr:`check_cmd` on *host*: installed when it succeeds; no command is False."""
        return await declared_check(host, self.check_cmd)

    @override
    def plan(self, host: "Host") -> ProductPlan:
        """Plan the staging and the declared command strings (``shell_plan``)."""
        return shell_plan(self, host, kind_cls=ShellProduct, noun="product")


ProductProvider = Callable[["Host"], Iterable[Product] | None]
"""A function that, given a host, returns the products it should carry.

Registered from a ``.otto`` init module via :func:`register_product_provider`
and run once per lab-ingested host. All product knowledge stays in project
code; lab data never names a product."""

PRODUCT_PROVIDERS: "Subscription[ProductProvider]" = Subscription(
    "product provider", register_hint="otto.host.register_product_provider()"
)
"""The registered product providers in registration order, each with its registering project."""


def registered_product_providers() -> list[tuple[ProductProvider, str | None]]:
    """Return a snapshot of the registered product providers, in registration order.

    Each item pairs the provider with the name of the project that registered it
    (``None`` for a registration made outside any project's init import). A
    snapshot list built from the subscription.
    """
    return [(s.value, s.project) for s in PRODUCT_PROVIDERS.items()]


@registration_boundary
def register_product_provider(provider: ProductProvider) -> None:
    """Register a function that decides which products a host carries.

    Call from an init module listed in ``.otto/settings.toml`` — the same
    extension hook the other host strategies use. The provider runs once per
    lab-ingested host; inspect the host's product-agnostic attributes
    (``element.name``, ``element.id``, ``element.metadata``,
    ``element.resources``, ``os_type``, ``id``, ``ip``, ``source_lab``,
    ``metadata``)
    and return the products that host should carry (or ``None``/``[]`` for
    none). Behavior lives in code; lab data stays product-agnostic.

    The registering project is captured **here**, not at ingest: this call runs
    inside that project's init import, whereas the provider runs long after,
    when the marker is gone.

    A returned instance must accept ``kind``, ``origin`` and ``owner``
    attribute assignment: ingest stamps all three on it.
    """
    PRODUCT_PROVIDERS.subscribe(value=provider)


PRODUCT_KINDS: "Registry[KindEntry[Product]]" = Registry(
    "product kind",
    entry=KindEntry,
    register_hint="otto.host.product.register_product_kind()",
    validate=_validate_kind_entry,
    check_resolved=_check_resolved_kind_entry,
)
"""Named factories for settings-declared products (spec 2026-09-01 §5-§6).

Separate from :data:`otto.host.dev_tool.DEV_TOOL_KINDS` on purpose — each
seam owns its registry, the same two-list reasoning as the providers.

The built-in kinds are registered below by :class:`~otto.registry.Ref`, so no
kind module is imported until a declared entry names it.
:data:`PRODUCT_KIND_BUILDER` builds the declared entries from it."""

PRODUCT_KIND_BUILDER: "KindBuilder[Product]" = KindBuilder(
    PRODUCT_KINDS,
    class_factory=Ref(target="otto.host.shell_kind:build_product_class"),
    class_resolver=Ref(target="otto.host.shell_kind:resolve_product_class"),
)
"""Builds the ``[[products]]`` entries a host matches, from :data:`PRODUCT_KINDS`."""


@registration_boundary
def register_product_kind(
    name: str,
    factory: "KindFactory[Product] | Ref",
    *,
    overwrite: bool = False,
    kind_class: "type[Product] | Ref | None" = None,
) -> None:
    """Register a product *kind* — the code a ``[[products]]`` entry binds to.

    Call from an init module listed in ``.otto/settings.toml``, the same
    extension hook :func:`register_product_provider` uses. The factory
    receives the parsed :class:`~otto.declared.DeclaredEntry` (whose
    ``params`` carry every non-reserved TOML key) and the matched host, and
    returns the :class:`Product` to attach; it should validate its params and
    raise ``ValueError`` naming the entry on a bad one — a misdeclared entry
    fails ingest loudly, exactly as a misconfigured provider does.

    *factory* may be a :class:`~otto.registry.Ref` (``"module:function"``),
    imported and checked when a declared entry first names the kind.

    *kind_class* is the kind's :class:`Product` class, so a ``[[products]]``
    ``class =`` entry may subclass it and be built by its ``from_entry``
    classmethod. A :class:`~otto.registry.Ref` must name the class's
    defining module (``"pkg.mod:Class"``); it is matched against a
    ``class =`` class's bases by that name, so resolving a ``class =`` entry
    imports no other kind's module.

    Raises
    ------
    TypeError
        If *factory* is not callable, or *kind_class* has no ``from_entry``
        classmethod (a ``Ref``'d one is checked once imported).
    """
    PRODUCT_KINDS.register(
        name=name, entry=KindEntry(factory, kind_class=kind_class), overwrite=overwrite
    )


def apply_declared_products(host: "Host") -> None:
    """Attach the settings-declared products admitted for *host*.

    Called at the ingest chokepoint BEFORE :func:`apply_product_providers`:
    running first is what lets the provider loop enforce the one-definition
    rule: a provider instance whose name a declared entry holds is refused,
    naming both. Entry collection and the §5
    ``[project]`` gate live in :func:`otto.declared.declared_for_host`;
    matching, first-match-wins and owner stamping in
    :meth:`~otto.declared.KindBuilder.build`. A product whose name the host
    already carries is skipped, the provider loop's identical guard.
    """
    seen = {p.name for p in host.products}
    for product in PRODUCT_KIND_BUILDER.build(declared_for_host(host, "declared_products"), host):
        if product.name in seen:
            logger.debug(
                "declared product: skipping duplicate %r on host %s", product.name, host.id
            )
            continue
        host.products.append(product)
        seen.add(product.name)


def defined_twice(
    seam: str, holder: Any, provider: Callable[..., Any], provider_owner: str | None
) -> str:
    """Return the one-definition refusal: a name a declared entry holds, a provider returns too.

    Names both sites — the entry by seam, name and declaring project; the provider
    by ``module:qualname`` and registering project — and says what to do instead.
    Shared by both seams so the sentence is written once.
    """
    where = (
        f"{getattr(provider, '__module__', '<unknown>')}:"
        f"{getattr(provider, '__qualname__', repr(provider))}"
    )
    noun = "dev tool" if seam == "dev_tools" else "product"
    registered = f"project {provider_owner}" if provider_owner else "registered outside any project"
    origin = entry_origin(holder.source_entry)
    return (
        f"{origin} {holder.name!r} (project {holder.owner}) is also defined by provider "
        f"{where} ({registered}) — a {noun} is defined in data OR in code; to give "
        "a declared entry custom behaviour, give it a `class` of `pkg.mod:Class`"
    )


def apply_product_providers(host: "Host") -> None:
    """Run every registered provider against *host*, attaching their products.

    Called at the single lab-ingest chokepoint
    (:func:`otto.host.factory.create_host_from_dict`). Providers run in
    registration order and their results are concatenated onto
    ``host.products``. A product whose :attr:`Product.name` already appears on
    the host is skipped (deduplication guards two overlapping providers) —
    unless the holder is a declared entry, which is a refusal: a name is
    defined in data OR in code (:func:`defined_twice`). A
    provider that raises propagates — a misconfigured provider fails ingest
    loudly.

    Each attached product is stamped with :attr:`Product.owner` — the project that
    registered the provider — unless the product already names an owner, which
    lets one project hand a product to another's ownership deliberately. It is
    also stamped ``kind = "code"`` and ``origin = "provider"``. A product
    dropped because its name was taken is appended, with the host's id, to
    ``host.shadowed_products`` (stamped the same way) so the listing can say so.

    A provider is SKIPPED — not called — when its registering project's
    ``[project]`` declaration does not target the host
    (:func:`~otto.config.scope.host_targeted`, spec §5): a container is
    judged by its parent, so it gets a project's products exactly when the
    host it runs on would. This is the admission half of scoping: the fleet walks bound
    which hosts a project may reach, and without this a project declared for one lab
    still hangs its products on every host of every other lab the run happens
    to load. Skipping before the call rather than filtering the return is the
    point — a provider that ran has already been handed a machine its project
    never declared, and providers inspect hosts and keep their own state.

    Two carve-outs admit, both because a gate that cannot compute a narrowing
    must narrow nothing. An UNSTAMPED host (``source_lab == ""``) is not
    judged at all: hosts built outside the loader — direct
    :func:`~otto.host.factory.create_host_from_dict` use, a container whose
    parent was unstamped, the built-in ``local`` — predate scoping and behave
    exactly as before. And an
    owner whose declaration cannot be resolved admits, which
    :func:`~otto.declared.scope_for_project` decides and documents.
    """
    from ..config.scope import host_targeted  # function-scope: import-light seam
    from ..declared import (
        scope_for_project,
    )  # at call time: a patch of the owner reaches both seams

    seen = {p.name for p in host.products}
    for provider, provider_owner in registered_product_providers():
        if host.source_lab and not host_targeted(scope_for_project(provider_owner), host):
            logger.debug(
                "product provider: project %r does not target host %s of lab %r — not run",
                provider_owner,
                host.id,
                host.source_lab,
            )
            continue
        for product in provider(host) or ():
            if product.owner is None:
                product.owner = provider_owner
            product.kind = "code"
            product.origin = "provider"
            if product.name in seen:
                holder = next((p for p in host.products if p.name == product.name), None)
                if holder is not None and getattr(holder, "origin", "provider") == "declared":
                    raise ValueError(defined_twice("products", holder, provider, provider_owner))
                logger.debug(
                    "product provider: skipping duplicate %r on host %s",
                    product.name,
                    host.id,
                )
                # Kept, not just logged: `otto --list-products` reports a
                # product that was supplied and then dropped for a taken name.
                host.shadowed_products.append((host.id, product))
                continue
            host.products.append(product)
            seen.add(product.name)


def _register_builtin_kinds() -> None:
    """Register otto's built-in kinds by reference; no kind module is imported here."""
    for kind, module, factory, cls in [
        ("shell", "otto.host.shell_kind", "_shell_kind", "otto.host.product:ShellProduct"),
        ("kmod", "otto.host.kmod_kind", "_kmod_kind", "otto.host.kmod_kind:KmodProduct"),
        (
            "docker_image",
            "otto.host.docker_image_kind",
            "_docker_image_kind",
            "otto.host.docker_image_kind:DockerImageProduct",
        ),
        (
            "embedded",
            "otto.host.embedded_kind",
            "_embedded_kind",
            "otto.host.embedded_kind:EmbeddedProduct",
        ),
    ]:
        PRODUCT_KINDS.register(
            name=kind,
            entry=KindEntry(Ref(target=f"{module}:{factory}"), kind_class=Ref(target=cls)),
        )


_register_builtin_kinds()
