"""Pydantic boundary specs for ``.otto/settings.toml`` and the ``OTTO_*`` and ``OTTOPATH`` env.

These validate the settings dict (``extra='forbid'``) and build the **unchanged**
runtime objects (``DockerSettings``/``DockerImage``/``DockerCompose`` frozen
dataclasses, ``OsProfile``, the reservation backend) via ``to_runtime()`` — the
same two-type split the option/host specs use.

Config isolation: this module imports nothing from ``otto.config`` at module
scope (ast-grep rule ``models-no-module-scope-config-import``), so loading the
specs loads no ``otto.config`` module. The runtime types it builds live in the
foundation module :mod:`otto.config.scope` (spec 2026-10-11
placement-and-phases §3.6); they are imported inside ``to_runtime()``, and
under ``TYPE_CHECKING`` for annotations only.
"""

import dataclasses
import json
import posixpath
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    PrivateAttr,
    StrictBool,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from typing_extensions import final

# anchor_path lives in ..utils (stdlib-only, imports nothing from otto) so
# the runtime readers that need it (coverage, reservations) never have to
# import this pydantic-heavy module just to anchor a path — see the
# import-budget guard. parse_cache_ttl lives there for the mirror reason:
# beside the inventory record it would put the host specs, and the host
# classes under them, on every command that reads settings.
# otto.logger.levels is stdlib-only and is imported eagerly by otto.logger's
# package __init__ anyway; it costs this module nothing (no rich — `management`
# is a lazy PEP 562 export) and it is what keeps the accepted level names below
# from drifting out of the module that registers them.
from ..declared import DeclaredEntry, MatchLeaf, validate_match_table
from ..host.option_specs import (
    FtpOptionsSpec,
    NcOptionsSpec,
    RebootOptionsSpec,
    ScpOptionsSpec,
    SftpOptionsSpec,
    SshOptionsSpec,
    TelnetOptionsSpec,
    UserlandOptionsSpec,
)
from ..logger.levels import LEVEL_NAMES
from ..utils import (
    anchor_path,
    as_utc,
    collapse_path_list,
    kept_path_spelling,
    ottopath_entries,
    parse_cache_ttl,
)
from .base import OttoModel, version_re
from .color import validate_color
from .dependencies import clauses_satisfiable, normalize_name, parse_dependency_entry

if TYPE_CHECKING:
    from ..config.scope import (
        DockerCompose,
        DockerImage,
        DockerSettings,
        DockerUseCase,
        MonitorSettings,
    )


def anchor_to_project_root(v: Path, info: ValidationInfo) -> Path:
    """Expand ``~``, then anchor a still-relative path to the project root.

    ``settings.toml`` is committed and shared team-wide, so a CWD-relative
    value in it can never resolve stably. Absolute paths (including
    ``~``-rooted ones, already expanded here) pass through untouched.

    The project root arrives via pydantic's validation context, which
    ``Project.parse_settings`` supplies as ``{"root": ...}``. With no
    context the path is expanded but left relative so ``SettingsModel`` stays
    independently validatable.

    Deliberately does not ``resolve()``: that would collapse symlinks and
    change path identity for projects reached through symlinked checkouts.
    """
    root = (info.context or {}).get("root")
    if root is None:
        return v.expanduser()
    return anchor_path(v, Path(root))


ProjectPath = Annotated[Path, AfterValidator(anchor_to_project_root)]
"""A ``settings.toml`` path, ``~``-expanded and then anchored to the project root."""


def _settings_where(info: ValidationInfo) -> str:
    """Return the ``<root>/.otto/settings.toml: `` prefix a refusal names (``""`` without root).

    The one spelling of "which file said this" for the refusals in this module.
    """
    root = (info.context or {}).get("root")
    if root is None:
        return ""
    # Lazy, and only on this error path: this module must not import
    # otto.config at module scope (module docstring; ast-grep rule
    # models-no-module-scope-config-import).
    from ..config.scope import TOML_SETTINGS_PATH

    return f"{Path(root) / TOML_SETTINGS_PATH}: "


@final
class DockerImageSpec(OttoModel):
    """Boundary spec for a ``[[docker.images]]`` entry in ``settings.toml``.

    Validates the image name, Dockerfile path, build context, optional build stage target,
    and ``build_args`` dict (scalar TOML values are accepted and stringified). Builds a
    ``DockerImage`` runtime dataclass via ``to_runtime()``, with ``build_args`` normalised
    to a sorted, frozen tuple-of-pairs for hashability.
    """

    name: str
    dockerfile: ProjectPath
    context: ProjectPath
    target: str | None = None
    # dict[str, Any] (not dict[str, str]) for parity with the old TOML parser:
    # a build arg written as a bare scalar (``PORT = 8080``) stays accepted and
    # is stringified below, rather than rejected at validation.
    build_args: dict[str, Any] = Field(default_factory=dict)
    # Destination (relative to the context) -> source file or directory in the project.
    context_files: dict[str, ProjectPath] = Field(default_factory=dict)

    # The Dockerfile string as written, kept before ``ProjectPath`` anchors it: for
    # an archive context it is a path INSIDE the archive. A private attribute,
    # not a field, so the exported settings schema does not change.
    _dockerfile_as_written: str = PrivateAttr(default="")

    @model_validator(mode="wrap")
    @classmethod
    def _keep_the_dockerfile_as_written(
        cls, data: Any, handler: ModelWrapValidatorHandler["DockerImageSpec"]
    ) -> "DockerImageSpec":
        written = str(data.get("dockerfile", "")) if isinstance(data, dict) else ""
        spec = handler(data)
        spec._dockerfile_as_written = written  # noqa: SLF001 — the model's own private attribute
        return spec

    @field_validator("name")
    @classmethod
    def _name_carries_no_tag(cls, name: str) -> str:
        # Docker's reference grammar puts a tag after the LAST "/", so a ":" there
        # is a tag; one before it is a registry port and stays legal.
        if ":" in name.rsplit("/", 1)[-1]:
            raise ValueError(
                f"[[docker.images]] name {name!r} carries a tag: put the tag in `--tag`"
            )
        return name

    @model_validator(mode="after")
    def _context_files_name_safe_destinations(self, info: ValidationInfo) -> "DockerImageSpec":
        """Refuse ``context_files`` keys that cannot name one place inside a directory context.

        A key is a POSIX path relative to the context: not empty, not absolute, no
        backslash, and after normalization neither ``.`` nor reaching above the
        context. Two keys may not normalize to one destination, and no key may lie
        under another. An archive context accepts no ``context_files`` at all.
        """
        if not self.context_files:
            return self
        prefix = f"{_settings_where(info)}[[docker.images]] {self.name!r}: `context_files`"
        # Function-scope, as in to_runtime: this module must not import otto.config
        # at module scope.
        from ..config.scope import is_archive_context

        if is_archive_context(self.context):
            raise ValueError(
                f"{prefix} needs a directory context; {str(self.context)!r} is an archive, "
                f"and an archive context is shipped unopened"
            )
        by_destination: dict[str, str] = {}
        for key in self.context_files:
            if not key or key.startswith("/") or "\\" in key:
                raise ValueError(
                    f"{prefix} key {key!r} must be a non-empty relative POSIX path "
                    f"(no leading '/', no '\\')"
                )
            normal = posixpath.normpath(key)
            if normal in {".", ".."} or normal.startswith("../"):
                raise ValueError(
                    f"{prefix} key {key!r} must name a path inside the context "
                    f"(it normalizes to {normal!r})"
                )
            if normal in by_destination:
                raise ValueError(
                    f"{prefix} keys {by_destination[normal]!r} and {key!r} name one "
                    f"destination {normal!r}"
                )
            by_destination[normal] = key
        for normal, key in by_destination.items():
            parts = PurePosixPath(normal).parts
            for depth in range(1, len(parts)):
                ancestor = "/".join(parts[:depth])
                if ancestor in by_destination:
                    raise ValueError(
                        f"{prefix} key {key!r} lies under key "
                        f"{by_destination[ancestor]!r}: one destination may not hold another"
                    )
        return self

    def to_runtime(self) -> "DockerImage":
        """Build the ``DockerImage`` runtime dataclass from the validated spec fields."""
        from ..config.scope import DockerImage

        image = DockerImage(
            name=self.name,
            dockerfile=self.dockerfile,
            context=self.context,
            target=self.target,
            # frozen, sorted, all-string tuple-of-tuples so the runtime object
            # stays hashable and order-stable; ``str(v)`` coerces TOML
            # scalars (ints/bools) like the old parser.
            build_args=tuple((k, str(v)) for k, v in sorted(self.build_args.items())),
            context_files=tuple(
                sorted((posixpath.normpath(k), v) for k, v in self.context_files.items())
            ),
        )
        if image.is_archive:
            return replace(image, dockerfile_in_archive=self._dockerfile_as_written)
        return image


@final
class DockerComposeSpec(OttoModel):
    """Boundary spec for a ``[[docker.composes]]`` entry in ``settings.toml``.

    Validates the Compose file path and the list of services within the
    Compose project — a pure file inventory (spec §14): what deploys is named
    by ``[[docker.use_cases]]`` fragments, never here. Builds a ``DockerCompose``
    runtime dataclass via ``to_runtime()``. ``name`` is the handle
    ``[[docker.use_cases]]`` entries reference; defaults to the path stem.
    """

    name: str | None = None
    path: ProjectPath
    services: tuple[str, ...] = ()
    users: dict[str, str] = Field(default_factory=dict)

    @property
    def effective_name(self) -> str:
        """The handle this compose is known by -- ``name``, or the path stem when unset."""
        return self.name or self.path.stem

    @field_validator("name")
    @classmethod
    def _name_is_one_path_segment(cls, name: "str | None") -> "str | None":
        # The handle names the staged file on the parent (`<index>/<name>.yml`),
        # and a teardown reads that layout back, so a name that is a path would
        # deploy and then never tear down narrowly.
        if name is not None and ("/" in name or "\\" in name or name in {".", ".."}):
            raise ValueError(
                f"[[docker.composes]] name {name!r} must be one path segment "
                f"(no '/' or '\\', not '.' or '..'): it names the compose file "
                f"otto stages on the parent"
            )
        return name

    @model_validator(mode="after")
    def _users_name_declared_services(self) -> "DockerComposeSpec":
        unknown = [k for k in self.users if k not in self.services]
        if unknown:
            raise ValueError(
                f"[[docker.composes]] {self.effective_name!r}: users keys must name "
                f"declared services; unknown: {sorted(unknown)} "
                f"(declared: {sorted(self.services)})"
            )
        for svc, val in self.users.items():
            if not val or any(c.isspace() for c in val):
                raise ValueError(
                    f"[[docker.composes]] {self.effective_name!r}: users[{svc!r}] must "
                    f"be a non-empty string with no whitespace; got {val!r}"
                )
        return self

    def to_runtime(self) -> "DockerCompose":
        """Build the ``DockerCompose`` runtime dataclass from the validated spec fields."""
        from ..config.scope import DockerCompose

        return DockerCompose(
            name=self.effective_name,
            path=self.path,
            services=self.services,
            users=tuple(sorted(self.users.items())),
        )


class DockerUseCaseSpec(OttoModel):
    """Boundary spec for a ``[[docker.use_cases]]`` fragment (spec §3.1).

    A fragment is the atomic unit of participation. Same-named fragments
    across projects form one use-case; ``provides``/``priority`` enter the
    provider competition (spec §4). ``env`` accepts scalar TOML values and
    stringifies them, like ``build_args``. The removed ``role`` and
    ``placement`` keys are refused by name: a use-case deploys on one parent.
    """

    name: str
    composes: list[str] = Field(min_length=1)
    provides: str | None = None
    priority: int = 0
    env: dict[str, Any] = Field(default_factory=dict)
    pass_env: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _role_and_placement_are_gone(cls, data: Any) -> Any:
        if isinstance(data, dict):
            for key in ("role", "placement"):
                if key in data:
                    raise ValueError(
                        f"{key} is gone: a use-case deploys on one parent; name it with "
                        f"--parent or rank a host with docker_priority"
                    )
        return data

    @model_validator(mode="after")
    def _priority_requires_provides(self) -> "DockerUseCaseSpec":
        if self.priority != 0 and self.provides is None:
            raise ValueError(
                f"use_case {self.name!r}: priority is meaningful only on provider "
                f"fragments — set provides, or drop priority."
            )
        return self

    def to_runtime(self) -> "DockerUseCase":
        """Build the ``DockerUseCase`` runtime dataclass from the validated spec fields."""
        from ..config.scope import DockerUseCase

        return DockerUseCase(
            name=self.name,
            composes=tuple(self.composes),
            provides=self.provides,
            priority=self.priority,
            env={k: str(v) for k, v in self.env.items()},
            pass_env=tuple(self.pass_env),
        )


@final
class DockerSettingsSpec(OttoModel):
    """Boundary spec for the ``[docker]`` section of ``settings.toml``.

    Validates the lists of image and Compose specs and refuses the removed
    ``registry_url`` key by name.
    Builds a ``DockerSettings`` runtime dataclass (with images and composes as
    frozen tuples) via ``to_runtime()``.
    """

    images: list[DockerImageSpec] = Field(default_factory=list)
    composes: list[DockerComposeSpec] = Field(default_factory=list)
    use_cases: list[DockerUseCaseSpec] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _registry_url_is_gone(cls, data: Any) -> Any:
        if isinstance(data, dict) and "registry_url" in data:
            raise ValueError(
                "[docker] registry_url is no longer a setting: put the registry in the "
                'image `name` or pass `--tag` (for example name = "ghcr.io/me/api").'
            )
        return data

    @model_validator(mode="after")
    def _image_names_are_unique(self) -> "DockerSettingsSpec":
        names = [i.name for i in self.images]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"[[docker.images]] names must be unique; duplicated: {dupes}")
        return self

    @model_validator(mode="after")
    def _handles_resolve(self) -> "DockerSettingsSpec":
        names = [c.effective_name for c in self.composes]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"[[docker.composes]] handles must be unique; duplicated: {dupes}")
        known = set(names)
        for uc in self.use_cases:
            missing = [h for h in uc.composes if h not in known]
            if missing:
                raise ValueError(
                    f"use_case {uc.name!r} references unknown compose handle(s) "
                    f"{missing}; declared: {sorted(known)}"
                )
        return self

    def to_runtime(self) -> "DockerSettings":
        """Build the ``DockerSettings`` runtime dataclass from the validated spec fields."""
        from ..config.scope import DockerSettings

        return DockerSettings(
            images=tuple(i.to_runtime() for i in self.images),
            composes=tuple(c.to_runtime() for c in self.composes),
            use_cases=tuple(u.to_runtime() for u in self.use_cases),
        )


class MonitorSettingsSpec(OttoModel):
    """Boundary spec for the ``[monitor]`` section of ``settings.toml``.

    TLS for the dashboard server. Paths follow the settings-wide convention
    (``ProjectPath``): ``~``-expanded, then anchored to the project root if still
    relative. The committed value is shared by the whole team, so it
    conventionally points under ``~/.otto/tls/`` — identical text,
    per-user resolution. ``tls_key`` without ``tls_cert`` is rejected;
    ``tls_cert`` alone is fine (bundled PEM).
    """

    tls_cert: ProjectPath | None = None
    tls_key: ProjectPath | None = None

    @model_validator(mode="after")
    def _key_requires_cert(self) -> "MonitorSettingsSpec":
        if self.tls_key is not None and self.tls_cert is None:
            raise ValueError(
                "[monitor] tls_key is set but tls_cert is not — set tls_cert "
                "(it may be a combined PEM, making tls_key unnecessary)."
            )
        return self

    def to_runtime(self) -> "MonitorSettings":
        """Build the ``MonitorSettings`` runtime dataclass from the validated spec fields."""
        from ..config.scope import MonitorSettings

        return MonitorSettings(tls_cert=self.tls_cert, tls_key=self.tls_key)


@final
class OsProfileSpec(OttoModel):
    """A named ``[os_profiles.<name>]`` bundle: a ``base`` host-class plus raw default field values.

    ``extra='allow'`` collects the non-``base`` keys; the per-field typo guard
    runs after init, in :func:`~otto.host.os_profile.check_data_profiles`
    (against the base class's fields, which an init module may register), so
    the bundle stays raw here exactly as a ``lab.json`` entry would be.
    """

    model_config = ConfigDict(extra="allow")

    base: str

    @property
    def defaults(self) -> dict[str, Any]:
        """Return the non-``base`` extra fields as a plain dict of host field defaults."""
        return dict(self.model_extra or {})


@final
class ReservationConfigSpec(OttoModel):
    """The otto-owned ``[reservations]`` envelope: ``backend`` + optional ``url``.

    ``backend`` is required. A present ``[reservations]`` table is a specified
    checker, and a specified checker names its backend — ``"none"`` when there
    is no scheduler yet. Before this the key defaulted to ``"none"``, so a
    table holding only ``url`` or a backend sub-table (a typo'd or half-pasted
    config) silently resolved to the allow-all null backend, exactly where a
    gate was being asked for. Only an ABSENT table means no gate; see
    :attr:`SettingsModel.reservations`.

    ``extra='allow'`` keeps the backend-specific ``[reservations.<backend>]``
    sub-table open here: the backend's config model parses it.
    """

    model_config = ConfigDict(extra="allow")

    backend: str
    url: str | None = None


class _InventoryEnvelope(OttoModel):
    """The keys otto owns in an inventory table: ``backend`` and ``cache_ttl``.

    Shared by ``[inventory]`` and each ``[[inventories]]`` entry, so the two
    forms parse their common keys in one place. ``extra='allow'`` keeps the
    backend's own kwargs (``path``, ``url``, ``filter``…) open here —
    :func:`otto.inventory.compile_inventory` validates them knowing the backend.
    """

    model_config = ConfigDict(extra="allow")

    backend: str
    cache_ttl: str = "24h"

    @field_validator("cache_ttl")
    @classmethod
    def _cache_ttl_grammar(cls, v: str) -> str:
        parse_cache_ttl(v)  # raises ValueError with the grammar
        return v


class InventoryConfigSpec(_InventoryEnvelope):
    """The otto-owned ``[inventory]`` envelope (spec 2026-08-28 host-inventory §8).

    ``backend`` selects a registered inventory backend; ``cache_ttl`` is core,
    backend-independent (§9.5); credentials moved to the ``[creds]`` table
    (spec 2026-09-06 creds-store §4.4). Every other key, ``name`` and
    ``creds`` included, belongs to the backend.
    """

    @model_validator(mode="before")
    @classmethod
    def _creds_file_has_moved(cls, data: object) -> object:
        # extra="allow" would otherwise swallow the dead key as a backend kwarg
        # and surface it as the json backend's "unknown key" — or hand it to a
        # third-party constructor that never asked for it.
        if isinstance(data, dict) and "creds_file" in data:
            raise ValueError(
                'creds_file has moved: declare [creds] backend = "json" / path = "<the same '
                'path>" beside [inventory] (see '
                "https://otto-sh.readthedocs.io/en/stable/configuration/inventory.html#creds)"
            )
        return data


class CredsConfigSpec(OttoModel):
    """The otto-owned ``[creds]`` envelope (spec 2026-09-06 creds-store §4.1).

    ``backend`` selects a registered creds store; ``extra='allow'`` keeps the
    store's own kwargs (``path`` for json) open here —
    :func:`otto.creds.config.compile_creds` validates them knowing the backend,
    exactly as :class:`InventoryConfigSpec` defers to ``compile_inventory``.
    """

    model_config = ConfigDict(extra="allow")

    backend: str


class NamedInventorySpec(_InventoryEnvelope):
    """One ``[[inventories]]`` entry: a named inventory (#1176).

    The envelope reserves exactly ``name``, ``backend``, ``cache_ttl`` and
    ``creds``; every other key, ``creds_file`` included, belongs to the
    backend, so there is no ``creds_file`` guard here (the one on
    :class:`InventoryConfigSpec` is a migration pointer for the legacy table).
    """

    name: Annotated[str, Field(min_length=1)]
    """The inventory's process-wide name; ``"default"`` binds the bare-reference inventory."""
    creds: CredsConfigSpec | None = None
    """This entry's own creds store (``[inventories.creds]``); it binds to this entry only."""


def entry_name(entry: "NamedInventorySpec | Mapping[str, Any]") -> object:
    """Return an ``[[inventories]]`` entry's ``name``, whether it is parsed or still a raw table.

    The one reading of an entry's name: :func:`binds_default`,
    :func:`check_inventory_declarations` and the catalog walk in
    :mod:`otto.inventory.config` all call it. A raw table's value is returned
    as written, so it may not be a string.
    """
    return entry.name if isinstance(entry, NamedInventorySpec) else entry.get("name")


def _entry_has_creds(entry: "NamedInventorySpec | Mapping[str, Any]") -> bool:
    """Return whether an entry, parsed or raw, declares a ``creds`` sub-table."""
    creds = entry.creds if isinstance(entry, NamedInventorySpec) else entry.get("creds")
    return bool(creds)


def bound_table(raw: "Mapping[str, Any] | None") -> "Mapping[str, Any] | None":
    """Return *raw*, or ``None`` when the table is absent or empty.

    Raw tables (``InventoryDeclaration.table`` and ``creds_table``, as
    :func:`~otto.inventory.declarations.inventory_declaration` reads them) spell an
    absent table as ``{}``. :func:`binds_default` takes a table or
    ``None``, so every raw caller normalizes through here first: an empty
    table never binds ``default``.
    """
    return raw or None


def binds_default(
    *,
    inventory: object | None,
    inventories: "Sequence[NamedInventorySpec | Mapping[str, Any]]",
) -> bool:
    """Return whether one settings file binds the ``default`` inventory itself.

    It does when it declares ``[inventory]`` (*inventory* is not ``None``) or
    an ``[[inventories]]`` entry named ``default``. The one predicate the D6
    ``[creds]`` refusal, the bootstrap refusal and the bare-reference refusal
    (D1) all call. Entries may be parsed specs or raw tables.
    """
    # lazy: bootstrap loads this module, and the reference vocabulary is not
    # otherwise on its path (the import-budget guard's run_bootstrapped surface)
    from ..host.inventory_ref import DEFAULT_INVENTORY

    return inventory is not None or any(entry_name(e) == DEFAULT_INVENTORY for e in inventories)


def check_inventory_declarations(
    *,
    inventory: object | None,
    creds: object | None,
    inventories: "Sequence[NamedInventorySpec | Mapping[str, Any]]",
    project: bool,
) -> None:
    """Refuse a settings file whose inventory tables contradict each other.

    The one validator behind both settings models. It refuses a duplicate
    ``[[inventories]]`` name, ``[inventory]`` beside an entry named
    ``default``, and a ``default`` entry's ``creds`` sub-table beside
    ``[creds]``. With *project* set it also refuses (D6) a project that
    declares ``[[inventories]]`` and ``[creds]`` without binding ``default``
    itself: that ``[creds]`` would bind to the process ``default``, possibly
    the user's own inventory, instead of the entry the project meant.

    Raises:
        ValueError: The tables contradict each other; the message names the fix.
    """
    from ..host.inventory_ref import DEFAULT_INVENTORY  # lazy: see binds_default

    seen: set[object] = set()
    for entry in inventories:
        name = entry_name(entry)
        if name in seen:
            raise ValueError(
                f"[[inventories]] declares the name {name!r} more than once; "
                "each entry needs its own name"
            )
        seen.add(name)
    default_entries = [e for e in inventories if entry_name(e) == DEFAULT_INVENTORY]
    if inventory is not None and default_entries:
        raise ValueError(
            f"[inventory] and an [[inventories]] entry named {DEFAULT_INVENTORY!r} both bind "
            f"{DEFAULT_INVENTORY!r}; declare it once, in one form"
        )
    if creds is not None and any(_entry_has_creds(e) for e in default_entries):
        raise ValueError(
            f"[creds] and the {DEFAULT_INVENTORY!r} entry's `creds` sub-table both bind "
            f"{DEFAULT_INVENTORY!r}'s credentials; declare them once, in one place"
        )
    if (
        project
        and inventories
        and creds is not None
        and not binds_default(inventory=inventory, inventories=inventories)
    ):
        raise ValueError(
            "[creds] is refused: this project declares [[inventories]] without binding "
            f"{DEFAULT_INVENTORY!r}, so [creds] would bind to the process default; move it "
            "into the owning entry as its `creds` sub-table ([inventories.creds]), or bind "
            "default with [inventory]"
        )


#: Level names ``[logging.levels]`` accepts: the five stdlib names, plus otto's
#: aliases taken FROM the module that registers them rather than hand-copied —
#: a third alias in ``otto.logger.levels`` becomes configurable here with no
#: second edit, and a removed one stops validating instead of being accepted and
#: then crashing ``setLevel`` downstream. ``NOTSET`` is excluded: "inherit root"
#: is what an ABSENT entry already means.
_LOG_LEVEL_NAMES = frozenset(LEVEL_NAMES)


class LoggingConfigSpec(OttoModel):
    """Boundary spec for the ``[logging]`` section of ``settings.toml``.

    ``levels`` maps a logger name to the minimum level that ENTERS otto's
    funnel (design 2026-08-30 §4): otto's own defaults quiet known-noisy
    libraries, and an entry here overrides or extends them per logger. Sink
    levels (``--log-level``) still apply downstream, so the two knobs stay
    independent — ``asyncssh = "DEBUG"`` admits the records, and only
    ``--log-level DEBUG`` puts them on the console.

    ``capture`` is GONE — capture is automatic now that otto configures the
    root logger — and a config still carrying it is rejected with a pointer at
    the successor rather than silently ignored (``extra='forbid'`` alone would
    name the dead key without saying what replaced it).
    """

    levels: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _reject_removed_capture(cls, data: Any, info: ValidationInfo) -> Any:
        if isinstance(data, dict) and "capture" in data:
            raise ValueError(
                f"{_settings_where(info)}[logging] `capture` was removed: capture is automatic "
                "(otto logs through the root logger — every library's records "
                "are routed without registration). See the [logging.levels] "
                "section of the settings reference for per-library levels."
            )
        return data

    @field_validator("levels")
    @classmethod
    def _validate_levels(cls, v: dict[str, str]) -> dict[str, str]:
        for name, level in v.items():
            if name == "otto" or name.startswith("otto."):
                raise ValueError(
                    f"[logging.levels] {name!r}: otto's own verbosity is --log-level's job"
                )
            if level.upper() not in _LOG_LEVEL_NAMES:
                raise ValueError(
                    f"[logging.levels] {name} = {level!r}: not a level "
                    f"({', '.join(sorted(_LOG_LEVEL_NAMES))})"
                )
        return {name: level.upper() for name, level in v.items()}


USER_LAB_SOURCE_NAME_PATTERN: str = r"[a-z][a-z0-9_-]*"
"""The name a user lab source takes, and the ``key`` a project reference names it by."""


def _lab_source_schema_shapes(schema: dict[str, Any]) -> None:
    """Document a ``[[lab.sources]]`` entry's two shapes: a declaration or a reference.

    Only the schema says so: the runtime keeps a reference unjudged at settings
    parse and refuses a malformed one when it prepares the project's sources.
    """
    schema.setdefault("properties", {})["key"] = {
        "type": "string",
        "pattern": f"^{USER_LAB_SOURCE_NAME_PATTERN}$",
        "description": (
            "With no `backend`: this entry references the user lab source of this "
            "name, declared in ~/.otto/settings.toml. Beside a `backend` it is that "
            "backend's own option."
        ),
    }
    schema["oneOf"] = [
        {"required": ["backend"]},
        {"required": ["key"], "not": {"required": ["backend"]}, "maxProperties": 1},
    ]


class LabSourceSpec(OttoModel):
    """One ``[[lab.sources]]`` entry: a host-data source declaration.

    ``extra='allow'`` because everything beyond ``backend``/``name`` is the
    selected backend's options (the built-in ``json`` backend's ``paths``, a
    custom backend's connection settings). Settings parse keeps them as
    written (:func:`otto.labs.sources.compile_lab_sources`); the backend's
    registered config model parses them when otto prepares the source, after
    every project's init modules have run.

    A project entry with no ``backend`` is a reference to a user lab source
    (``key = "<name>"``). Settings parse keeps it unjudged, so a malformed
    reference never stops the project's settings from loading; it is refused
    when otto prepares the project's sources. The schema documents the two
    shapes so an editor flags a malformed reference first.
    """

    model_config = ConfigDict(extra="allow", json_schema_extra=_lab_source_schema_shapes)

    backend: str | None = None
    name: str | None = None


class LabConfigSpec(OttoModel):
    """The otto-owned ``[lab]`` envelope: the ordered ``sources`` list, nothing else.

    Backend selection and kwargs live inline in each ``[[lab.sources]]``
    entry; there is no per-process ``backend`` key and no ``[lab.<backend>]``
    kwarg tables (spec 2026-08-19 §4). ``extra='forbid'`` (inherited) is what
    turns a leftover ``[lab.cmdb]`` table into an error that names the key.
    """

    sources: list[LabSourceSpec]

    @model_validator(mode="before")
    @classmethod
    def _reject_removed_shape(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if "backend" in data:
                raise ValueError(
                    "[lab] `backend` was removed; select backends per source: "
                    '[[lab.sources]] backend = "<name>", with its kwargs inline '
                    "in the entry."
                )
            if not data.get("sources"):
                raise ValueError(
                    "the [lab] table declares no sources; add [[lab.sources]] "
                    "entries or delete the table."
                )
        return data


class UserLabSourceSpec(OttoModel):
    """One ``[[lab.sources]]`` entry of the user settings file: a named, declared source.

    It takes the keys a project's entry takes, with ``name`` required. Its
    options beyond ``name``/``backend`` are the backend's, kept as written.
    """

    model_config = ConfigDict(extra="allow")

    name: str = Field(pattern=f"^{USER_LAB_SOURCE_NAME_PATTERN}$")
    backend: str

    @model_validator(mode="before")
    @classmethod
    def _refuse_reference(cls, data: Any) -> Any:
        if isinstance(data, dict) and "backend" not in data:
            raise ValueError(
                "a user lab source needs a `backend`; a reference (`key` without "
                "`backend`) belongs in a project's settings, not the user file"
            )
        return data


class UserLabConfigSpec(OttoModel):
    """The user settings file's ``[lab]`` table: ``sources`` only, names unique."""

    sources: list[UserLabSourceSpec]

    @field_validator("sources")
    @classmethod
    def _unique_names(cls, v: list[UserLabSourceSpec]) -> list[UserLabSourceSpec]:
        names = [s.name for s in v]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"user lab source names must be unique; duplicated: {dupes}")
        return v


def user_lab_source_entry(*, name: str, path: str) -> str:
    """Render the user-file entry that declares *name* as a ``json`` source reading *path*.

    Strings are written by the TOML writer, not ``json.dumps``: JSON escapes a
    character above U+FFFF as a surrogate pair, which TOML forbids. Imported
    here so loading the settings models never loads the writer.
    """
    import tomlkit

    return (
        f'[[lab.sources]]\nname = {tomlkit.string(name).as_string()}\nbackend = "json"\n'
        f"paths = [{tomlkit.string(path).as_string()}]\n"
    )


def _iso8601_utc(value: object) -> object:
    """Normalize an ISO-8601 ``expires`` string: trailing ``Z`` → ``+00:00``; naive → UTC.

    Non-strings pass through unchanged so
    pydantic handles them (a ``datetime``/``None`` is valid; anything else fails
    the ``datetime | None`` type check) — this validator never swallows.
    """
    if not isinstance(value, str):
        return value
    normalized = value.replace("Z", "+00:00") if value.endswith("Z") else value
    return as_utc(datetime.fromisoformat(normalized))


@final
class ReservationEntry(OttoModel):
    """A single reservation record: the holder, the reserved resource names, and an optional expiry.

    The ``expires`` field accepts an ISO-8601 string from JSON (including trailing ``Z``)
    and normalises it to a timezone-aware ``datetime`` via ``_normalize_expires``.
    """

    user: str
    resources: list[str]
    expires: datetime | None = None

    @field_validator("expires", mode="before")
    @classmethod
    def _normalize_expires(cls, v: object) -> object:
        return _iso8601_utc(v)


@final
class ReservationFile(OttoModel):
    """The ``version: 1`` JSON reservation file the built-in JSON backend reads."""

    # The Literal's arguments are RESERVATIONS_READ_VERSIONS (otto.models.formats,
    # dump spec §13.1), spelled again: this module loads on budgeted CLI surfaces
    # and must not import the list. tests/unit/models/test_declared_version_fields.py
    # holds the two equal; add or drop a version in both places.
    version: Literal[1]
    reservations: list[ReservationEntry] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# SettingsModel — boundary model for .otto/settings.toml
# ---------------------------------------------------------------------------

# The option tables accepted under [host_preferences."<selector>"], each mapped
# to the spec that validates it. Keys mirror host.factory.OPTIONS_KEYS (a drift
# test keeps them in lockstep). All but the last two are per-protocol;
# userland_options describes the device itself, and is settable here so a
# product can answer for a whole class of hosts at once; reboot_options bounds
# the reboot verb.
_HOST_DEFAULT_OPTION_SPECS: dict[str, type[OttoModel]] = {
    "ssh_options": SshOptionsSpec,
    "telnet_options": TelnetOptionsSpec,
    "sftp_options": SftpOptionsSpec,
    "scp_options": ScpOptionsSpec,
    "ftp_options": FtpOptionsSpec,
    "nc_options": NcOptionsSpec,
    "userland_options": UserlandOptionsSpec,
    "reboot_options": RebootOptionsSpec,
}

# Capability names accepted inside a [host_preferences."<selector>"] table. Each
# names a menu-style host field (term/transfer/impairer) whose value is an
# ordered list of preferred backends; the resolver intersects the list with
# each host's menu at build time. Extend this set when a new menu-style
# capability gains a resolver.
_HOST_PREFERENCE_CAPABILITIES: frozenset[str] = frozenset({"term", "transfer", "impairer"})

# max_age format: "<days>d", e.g. "180d". No months/weeks — keep the unit
# unambiguous for the staleness calculation in the collection model.
_MAX_AGE_RE = re.compile(r"\d+d")


_TWO_WORD_LLVM_COV = re.compile(r"^\S*llvm-cov(?:-\d+)?\s+gcov$")
"""``llvm-cov gcov`` as every page spells the reader; the setting names the binary alone."""


class CoverageTierToolchainSpec(OttoModel):
    """One ``[coverage.tiers.<name>.toolchain]`` table: the tools a unit tier's captures run.

    Every field is optional; an empty table is the same as none. Whether a tool
    exists is checked when a report runs, never here: settings load on every
    command, and a missing coverage tool must not break ``otto run``.
    """

    coverage_tool: str | None = None
    """The executable that reads the build's coverage counters (``gcov``, ``gcov-13``,
    ``llvm-cov``, a wrapper script). Without a ``/`` it is a command looked up on
    ``PATH``; with one it is a path (``~`` expanded, a relative one anchored at the
    project root). Unset, the build's own stamps choose it."""

    @field_validator("coverage_tool")
    @classmethod
    def _validate_tool(cls, v: str | None) -> str | None:
        if v is not None and _TWO_WORD_LLVM_COV.match(v):
            raise ValueError(
                f"coverage_tool {v!r}: name the llvm-cov binary alone; otto adds `gcov` "
                f"itself, so write {v.split()[0]!r}"
            )
        return v


class CoverageTierSpec(OttoModel):
    """One ``[coverage.tiers.<name>]`` block: a declared coverage tier.

    A unit build directory is declared once, under the product it tests. The
    removed ``harvest_dirs`` is refused with a pointer at ``products``. An
    entry may be a glob pattern. Overlap is not judged at load: a report
    expands the patterns against the tree as it is then, refuses a dir two
    products share, and collapses equal or nested dirs within one product,
    because the capture reads every counter under a directory and would
    otherwise capture those counters twice.
    """

    kind: Literal["e2e", "unit", "manual"]
    precedence: int
    color: str | None = None
    max_age: str | None = None
    products: dict[str, list[Path]] = Field(
        default_factory=dict,
        description=(
            "unit-kind only: named product views, each its own run record, mapping a product "
            "name to its unit build directories. An entry may be a glob pattern (Python "
            "filesystem glob: * ? [abc] [!abc], a whole ** segment, hidden dirs only by a "
            "leading dot) expanded at report time. A dir shared by two products is refused "
            "at report time; equal or nested dirs within one product collapse to the outermost."
        ),
    )
    """``unit``-kind only: named product views, each its own run record —
    ``{"app": ["build/app-tests"]}``. Keys follow the product-name rule. An
    entry may be a glob pattern, expanded at report time (``["build/t*"]``).
    A dir shared by two products, equal or nested, is refused at report time;
    equal or nested dirs within one product collapse to the outermost."""
    toolchain: CoverageTierToolchainSpec | None = None
    """``unit``-kind only: the tools every directory of the tier is captured with."""

    @model_validator(mode="before")
    @classmethod
    def _harvest_dirs_was_removed(cls, data: Any, info: ValidationInfo) -> Any:
        if isinstance(data, dict) and "harvest_dirs" in data:
            dirs = data["harvest_dirs"]
            example = '["build"]'
            if isinstance(dirs, list) and dirs and all(isinstance(d, str) for d in dirs):
                example = "[" + ", ".join(json.dumps(d) for d in dirs) + "]"
            raise ValueError(
                f"{_settings_where(info)}`harvest_dirs` was removed: declare each unit "
                "build directory under `[coverage.tiers.<tier>.products]`, named for the "
                f"product it tests (for example `<product> = {example}`)"
            )
        return data

    @field_validator("color")
    @classmethod
    def _validate_color(cls, v: str | None) -> str | None:
        if v is None:
            return v
        return validate_color(v)

    @field_validator("max_age")
    @classmethod
    def _validate_max_age(cls, v: str | None) -> str | None:
        if v is not None and _MAX_AGE_RE.fullmatch(v) is None:
            raise ValueError(f"max_age {v!r} must be '<days>d', e.g. '180d'")
        return v

    @field_validator("products")
    @classmethod
    def _validate_products(cls, v: dict[str, list[Path]]) -> dict[str, list[Path]]:
        from ..layout import validate_product_name

        for name in v:
            validate_product_name(name)
        return v

    @model_validator(mode="after")
    def _products_need_unit_kind(self) -> "CoverageTierSpec":
        if self.products and self.kind != "unit":
            raise ValueError("`products` is only valid on a unit-kind tier")
        if self.toolchain is not None and self.kind != "unit":
            raise ValueError("`toolchain` is only valid on a unit-kind tier")
        return self


def _compilable_pattern(v: str) -> str:
    """Compile *v* here, at parse, so an unusable regex is a settings error.

    Same reason ``config.project`` compiles lab-source regexes at parse: the
    alternative is a coverage run that dies (or silently matches nothing)
    long after the config was accepted. ``load_exclusion_rules`` compiles
    again for its own use — the duplication is inherent to otto's
    validate-then-re-read-raw split, which already duplicates the
    exactly-one-matcher rule.
    """
    try:
        re.compile(v)
    except re.error as e:
        raise ValueError(f"invalid regex {v!r} ({e})") from e
    return v


class MarkerRuleSpec(OttoModel):
    """``kind = "marker"`` — a marker family named by its base."""

    kind: Literal["marker"]
    name: str
    stat: Literal["line", "branch"] = "line"

    @field_validator("name")
    @classmethod
    def _base_is_a_token(cls, v: str) -> str:
        """Refuse a base that is empty or holds whitespace.

        The derived members (``{base}_LINE`` and friends) are searched as
        bare substrings, so an empty base yields ``_LINE`` and matches
        inside ordinary identifiers like ``MAX_LINE_LEN``. Exclusion has no
        per-rule accounting by design, so the damage would be silent.
        Duplicated in ``coverage.exclusions.rules`` for the same reason
        every other rule check is: the coverage package re-reads the raw
        dict rather than this model.
        """
        if not v or any(c.isspace() for c in v):
            raise ValueError(f"marker name must be a non-empty token with no whitespace, got {v!r}")
        return v


class PreprocessorRuleSpec(OttoModel):
    """``kind = "preprocessor"`` — exactly one of ``pattern`` or ``macros``."""

    kind: Literal["preprocessor"]
    pattern: str | None = None
    macros: list[str] = Field(default_factory=list)
    stat: Literal["line", "branch"] = "line"

    @field_validator("pattern")
    @classmethod
    def _pattern_compiles(cls, v: str | None) -> str | None:
        return v if v is None else _compilable_pattern(v)

    @model_validator(mode="after")
    def _exactly_one_matcher(self) -> "PreprocessorRuleSpec":
        if bool(self.pattern) == bool(self.macros):
            raise ValueError("a preprocessor rule must set exactly one of 'pattern' or 'macros'")
        return self


class PathRuleSpec(OttoModel):
    """``kind = "path"`` — whole-file exclusion by glob."""

    kind: Literal["path"]
    patterns: list[str]
    stat: Literal["line", "branch"] = "line"


class RegexRuleSpec(OttoModel):
    """``kind = "regex"`` — exclude any source line matching the pattern."""

    kind: Literal["regex"]
    pattern: str
    stat: Literal["line", "branch"] = "line"

    @field_validator("pattern")
    @classmethod
    def _pattern_compiles(cls, v: str) -> str:
        return _compilable_pattern(v)


ExclusionRuleSpec = Annotated[
    MarkerRuleSpec | PreprocessorRuleSpec | PathRuleSpec | RegexRuleSpec,
    Field(discriminator="kind"),
]


class CoverageExclusionsSpec(OttoModel):
    """``[coverage.exclusions]`` — rules that remove lines from the data."""

    rules: list[ExclusionRuleSpec] = Field(default_factory=list)


class CoverageReportSpec(OttoModel):
    """``[coverage.report]`` — report rendering thresholds (design §4/§11) and the floor.

    gcovr-style percentage cutoffs: ``pct >= high`` renders green,
    ``pct >= medium`` yellow, below red. ``fail_under`` is the floor that
    fails ``otto cov report``.  Validation-only, like the other
    coverage specs — the runtime values are re-read from the raw settings
    dict by ``otto.coverage.report_config.load_report_thresholds`` and
    ``load_fail_under``.
    """

    # int bounds, float defaults: autodoc's annotation stringifier treats a
    # float literal inside Annotated metadata (``Le(100.0)``) as a dotted
    # py:class target and nitpicky -W fails on it; int literals never
    # xref (see docs/conf.py _EXTERNAL_DOC_LINKS notes). Same constraint.
    high: float = Field(default=80.0, ge=0, le=100)
    medium: float = Field(default=70.0, ge=0, le=100)
    fail_under: float | None = Field(default=None, ge=0, le=100)
    """The floor. ``otto cov report`` exits 1 when the overall line coverage it
    prints is below this percentage; ``None`` (the default) sets no floor."""

    @model_validator(mode="after")
    def _medium_not_above_high(self) -> "CoverageReportSpec":
        if self.medium > self.high:
            raise ValueError(
                f"[coverage.report] medium ({self.medium}) must not exceed high ({self.high})"
            )
        return self


class CoverageTicketsSpec(OttoModel):
    """``[coverage.tickets]`` — commit-message ticket attribution.

    Validation-only, like the other coverage specs — the runtime value is
    re-read from the raw settings dict by
    ``otto.coverage.tickets.load_ticket_spec``, which compiles ``pattern``
    and cross-checks ``url``'s named groups against it.
    """

    pattern: str
    url: str | None = None


class CoverageOverridesSpec(OttoModel):
    """``[coverage.overrides]`` — manual-testing override file location.

    Validation-only, like the other coverage specs — the runtime value is
    re-read from the raw settings dict by
    ``otto.coverage.overrides.load_override_config``, which parses and
    validates the override file itself.
    """

    file: str | None = None


class CoverageSettingsSpec(OttoModel):
    """Typed ``[coverage]`` table (was a free-form dict).

    ``hosts`` selects which hosts contribute; *where* counters are written is
    a property of each product (``[[products]].cov_dir``), never of this
    table. ``embedded`` stays a passthrough dict because its
    ``builds.<version>`` sub-tables carry dynamic version keys.
    """

    hosts: str | None = None
    embedded: dict[str, Any] = Field(default_factory=dict)
    tiers: dict[str, CoverageTierSpec] = Field(default_factory=dict)
    exclusions: CoverageExclusionsSpec = CoverageExclusionsSpec()
    report: CoverageReportSpec = CoverageReportSpec()
    tickets: CoverageTicketsSpec | None = None
    overrides: CoverageOverridesSpec | None = None


class DependenciesSpec(OttoModel):
    """``[dependencies]`` — inter-project dependencies on other ``OTTOPATH`` projects.

    Entries are ``"name"`` or ``"name <op> N[.N[.N]], ..."``; names match other
    projects' ``name`` fields PEP-503-normalized. Parsed here only to validate —
    the resolution pass re-parses via ``Project.declared_dependencies``.
    """

    required: list[str] = Field(default_factory=list)
    optional: list[str] = Field(default_factory=list)

    @field_validator("required", "optional")
    @classmethod
    def _validate_entries(cls, v: list[str], info: ValidationInfo) -> list[str]:
        for entry in v:
            parsed = parse_dependency_entry(entry, required=info.field_name == "required")
            if not clauses_satisfiable(parsed.clauses):
                raise ValueError(
                    f"dependency {entry!r} can never be satisfied: "
                    "its clauses are mutually exclusive"
                )
        return v


class ProjectScopeSpec(OttoModel):
    """``[project]`` — the labs and hosts this project is about (its "fleet of interest").

    A project declares its reach as regexes rather than names so a lab family
    (``tech-1``, ``tech-2``, …) is one line that keeps working as the lab set
    grows.  Both axes are matched with ``re.fullmatch`` at runtime, never
    ``re.search``: ``"bench"`` does not admit ``"bench-overflow"``.  Write
    ``".*"`` to mean everything — match-all is a visible choice here, never a
    default that quietly widens a project's fleet.

    ``lab_patterns`` is optional in the schema and required in practice for any
    project that registers product or dev-tool providers; that check runs at
    bootstrap phase 2, after init imports have registered them, so it can name
    what registered.  Leaving it unset does NOT mean "every lab" — it compiles
    to no patterns at all (see
    :class:`otto.config.scope.ProjectScopeConfig`).

    Patterns are compiled here, at settings parse, so an unclosed group fails
    the parse instead of silently fullmatching nothing on every later fleet
    walk.  The message names the pattern and the ``re`` complaint but not the
    project — the project is the caller's frame to add.
    """

    lab_patterns: list[str] | None = None
    """Labs this project applies to; a lab is applicable when ANY entry fullmatches."""

    host_patterns: list[str] = Field(default_factory=lambda: [".*"])
    """Hosts of interest within those labs; ORed, and defaulting to all of them."""

    @field_validator("lab_patterns", "host_patterns")
    @classmethod
    def _validate_patterns(cls, v: list[str] | None) -> list[str] | None:
        """Reject a pattern ``re`` cannot compile, naming it and the complaint.

        One ``try`` around the whole loop (not one per entry): ``re.error``
        carries the offending ``pattern`` itself, so the message loses nothing.
        Pydantic supplies the field name — the caller supplies the project.
        """
        try:
            for pattern in v or []:
                re.compile(pattern)
        except re.error as e:
            raise ValueError(
                f"[project] pattern {e.pattern!r} is not a valid regular expression: {e}"
            ) from None
        return v


def _install_order_refusal(name: object, seam: str) -> str:
    """Return the one refusal of ``install_order`` outside the products list."""
    return f"entry {name!r}: install_order is for products only, not {seam}"


def _forbid_install_order(schema: dict[str, Any]) -> None:
    """Mark ``install_order`` as forbidden in a ``[[dev_tools]]`` entry's JSON Schema."""
    schema.setdefault("properties", {})["install_order"] = False


class DeclaredEntrySpec(OttoModel):
    """Boundary spec for one ``[[products]]``/``[[dev_tools]]`` entry.

    The one sanctioned ``extra='allow'`` beyond the historical-data readers:
    every non-reserved key is a param for the entry's *kind*, whose factory —
    not this spec — knows the param schema. Reserved keys are ``name``,
    ``match``, ``variant``, ``install_order`` (products only) and exactly one of
    ``kind``/``class``; ``match`` is validated here, at parse, because a match table is static (the
    :class:`ProjectScopeSpec` compile-at-parse rule). Builds a
    :class:`~otto.declared.DeclaredEntry` via :meth:`to_runtime`; the caller
    supplies what the TOML cannot know — the declaring project, its root, and
    which array the entry came from.
    """

    model_config = ConfigDict(extra="allow")

    name: str
    kind: str | None = None
    cls: str | None = Field(default=None, alias="class")
    match: dict[str, MatchLeaf | list[MatchLeaf]] = Field(default_factory=dict)
    variant: str | None = None
    install_order: int | None = None
    """The install wave, for ``[[products]]`` entries only; ``None`` keeps the class default."""

    @model_validator(mode="before")
    @classmethod
    def _install_order_is_an_integer(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("install_order") is not None:
            value = data["install_order"]
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(
                    f"entry {data.get('name')!r}: install_order must be an integer, got {value!r}"
                )
        return data

    @model_validator(mode="after")
    def _validate_reserved_keys(self) -> "DeclaredEntrySpec":
        if (self.kind is None) == (self.cls is None):
            raise ValueError(f"entry {self.name!r}: set exactly one of `kind` or `class`")
        if self.cls is not None:
            module, sep, attr = self.cls.partition(":")
            if not sep or not module or not attr:
                raise ValueError(
                    f"entry {self.name!r}: class must be 'package.module:ClassName', "
                    f"got {self.cls!r}"
                )
        if self.variant is not None and self.variant not in ("debug", "field"):
            raise ValueError(
                f"entry {self.name!r}: variant must be 'debug' or 'field', got {self.variant!r}"
            )
        try:
            validate_match_table(self.match)
        except ValueError as e:
            raise ValueError(f"entry {self.name!r}: {e}") from e
        return self

    def to_runtime(
        self, *, owner: str, base_dir: Path, seam: str, origin: str = ""
    ) -> DeclaredEntry:
        """Build the runtime entry; extras become the kind's params, verbatim.

        *origin* is where the entry was written (:attr:`DeclaredEntry.origin`); empty
        names the seam's TOML array.
        """
        if self.install_order is not None and seam != "products":
            raise ValueError(_install_order_refusal(self.name, seam))
        return DeclaredEntry(
            name=self.name,
            kind=self.kind,
            cls=self.cls,
            variant=self.variant,
            install_order=self.install_order,
            seam=seam,
            owner=owner,
            base_dir=base_dir,
            match=dict(self.match),
            params=dict(self.model_extra or {}),
            origin=origin,
        )


class DevToolEntrySpec(DeclaredEntrySpec):
    """Boundary spec for one ``[[dev_tools]]`` entry: the products spec without ``install_order``.

    Dev tools install one after another, with no waves, so the key is refused
    at parse and marked forbidden in the exported JSON Schema, where an editor
    flags it as typed.
    """

    model_config = ConfigDict(extra="allow", json_schema_extra=_forbid_install_order)

    @model_validator(mode="before")
    @classmethod
    def _no_install_order(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("install_order") is not None:
            raise ValueError(_install_order_refusal(data.get("name"), "dev_tools"))
        return data


@dataclasses.dataclass(frozen=True)
class KeptOutPytestPlugin:
    """A pytest plugin ``otto test`` keeps out of every session: what it is called, and why."""

    package: str
    """Its top-level package. A ``pytest_plugins`` entry naming any module of
    it is refused, and so is an entry point that loads one."""
    names: tuple[str, ...]
    """Every name pytest loads it by, which is its ``pytest11`` entry-point name
    and its plugin module. The session blocks each with ``-p no:<name>``."""
    why: str
    """The reason, as the error refusing a ``pytest_plugins`` entry gives it."""


NEVER_LOADED_PYTEST_PLUGINS: tuple[KeptOutPytestPlugin, ...] = (
    KeptOutPytestPlugin(
        package="tach",
        names=("tach", "tach.pytest_plugin"),
        why=(
            "tach's pytest plugin installs a SIGINT handler when it is imported, and "
            "panics the second pytest session in one process (issue #193); otto test "
            "runs one session per project"
        ),
    ),
    KeptOutPytestPlugin(
        package="pytest_cov",
        names=("pytest_cov", "pytest_cov.plugin"),
        why=(
            "pytest-cov measures the Python process a session runs in, which is otto "
            "itself, not what the tests drive; otto test --cov collects the coverage "
            "of the products under test"
        ),
    ),
)
"""The pytest plugins ``otto test`` keeps out of every session: the one list.

The settings refuse a ``pytest_plugins`` entry naming one
(:func:`kept_out_pytest_plugin`), ``otto test`` refuses an entry point that
loads one (``otto.suite.run._project_pytest_plugins``), and every session
blocks each of their names (``otto.suite.run._session_plugin_args``).
Refused rather than switched off: ``-p`` imports a plugin before a later
``-p no:`` can unregister it, and the import is what the block prevents.
"""


def kept_out_pytest_plugin(name: str) -> KeptOutPytestPlugin | None:
    """Return the kept-out plugin *name* (an entry point or a module of its package) is, or None."""
    root = name.partition(".")[0]
    return next((p for p in NEVER_LOADED_PYTEST_PLUGINS if p.package == root), None)


@final
class DeclaredFilesSpec(OttoModel):
    """The ``[declared]`` table: where the products and dev-tool lists live (#2118).

    Each key names a ``.json`` / ``.jsonnet`` file in place of the default
    ``.otto/<seam>.jsonnet|.json``; ``import_paths`` are Jsonnet import
    directories searched after the project's ``.otto/lib``
    (:func:`~otto.config.declared_lists.list_import_roots`).
    """

    products: ProjectPath | None = None
    dev_tools: ProjectPath | None = None
    import_paths: list[ProjectPath] = Field(default_factory=list)

    @model_validator(mode="after")
    def _paths_are_usable(self, info: ValidationInfo) -> "DeclaredFilesSpec":
        """Refuse one file named for both lists, and an import path that holds ``.otto/``.

        Paths compare as written, normalized (``lib/../.otto`` is ``.otto``),
        never resolved. Every file under an import path is walked on each
        command to judge a cached render's freshness, and otto writes under
        ``.otto/`` (the coverage store among others): an import path that is,
        or contains, the project's ``.otto/``
        (:func:`~otto.config.scope.lists_dir`) would make each such write a
        miss. ``.otto/lib``, inside it, is always searched.
        """
        import os

        def normal(path: Path) -> Path:
            return Path(os.path.normpath(path))

        products, dev_tools = self.products, self.dev_tools
        if products is not None and dev_tools is not None and normal(products) == normal(dev_tools):
            raise ValueError(
                f"products and dev_tools both name {products}; each list needs its own file"
            )
        if not self.import_paths:
            # The class default (SettingsModel's ``declared``) is built at import
            # time, when this module must not load otto.config yet.
            return self
        # Lazy: this module must not import otto.config at module scope.
        from ..config.scope import lists_dir

        root = (info.context or {}).get("root")
        otto_dir = normal(lists_dir(Path(root) if root is not None else Path()))
        for path in self.import_paths:
            if normal(path) in (otto_dir, *otto_dir.parents):
                raise ValueError(
                    f"import_paths: {path} is or contains the project's .otto/ directory, "
                    "where otto writes (the coverage store among others), and every file "
                    "under an import path is walked on each command; put the files in "
                    ".otto/lib, which is always searched, or a directory outside .otto/"
                )
        return self


@final
class SettingsModel(OttoModel):
    """Boundary model for a project's ``.otto/settings.toml``.

    ``extra='forbid'`` turns a typo'd top-level key into an error.
    """

    # required identity
    name: str
    version: str

    coverage: CoverageSettingsSpec = CoverageSettingsSpec()

    # paths + module/name lists
    libs: list[ProjectPath] = Field(default_factory=list)
    tests: list[ProjectPath] = Field(default_factory=list)
    init: list[str] = Field(default_factory=list)
    pytest_plugins: list[str] = Field(default_factory=list)
    """Installed pytest plugins this project's ``otto test`` sessions load.

    Each entry is what pytest's ``-p`` takes: a plugin's entry-point name
    (``xdist``) or its module (``pytest_mock``). The session loads otto's own
    plugins and these, and no other installed plugin: pytest's plugin
    autoload is off in it."""

    halt_install_on_failure: StrictBool = False
    """Whether one host's install failure stops this project's later install waves.

    ``False`` (the default): the failed host drops out and the other hosts
    carry on through this project's later waves. ``True``: once any host
    fails during one of this project's install waves, no later wave starts on
    any host. Each project reads its own key, in its own
    :meth:`otto.project.ProjectActions.install`; a failed project still stops
    the walk before the projects after it. Strict, so ``"yes"`` or ``1`` is
    refused rather than read as true."""

    # structured sub-tables
    host_preferences: dict[str, dict[str, Any]] = Field(default_factory=dict)
    os_profiles: dict[str, OsProfileSpec] = Field(default_factory=dict)
    docker: DockerSettingsSpec = DockerSettingsSpec()
    monitor: MonitorSettingsSpec = MonitorSettingsSpec()
    lab: LabConfigSpec | None = None
    logging: LoggingConfigSpec = LoggingConfigSpec()
    reservations: ReservationConfigSpec | None = None
    """``None`` when the table is absent — no checker, no gate. A present
    table validates as :class:`ReservationConfigSpec`, whose ``backend`` is
    required, so ``[reservations]`` with nothing under it refuses the load."""
    inventory: InventoryConfigSpec | None = None
    """Per-project inventory override (spec 2026-08-28 host-inventory §8).

    ``~/.otto/settings.toml`` is the usual home — an inventory is a per-user
    fact; this key exists for the fractured phase where one project needs its own.
    """
    creds: CredsConfigSpec | None = None
    """Per-project creds-store override (spec 2026-09-06 creds-store §4.2). Same
    two homes and the same override rule as ``inventory``; resolved
    independently of it."""
    inventories: list[NamedInventorySpec] = Field(default_factory=list)
    """``[[inventories]]`` — named inventories (#1176). An entry named
    ``default`` binds ``default`` as ``[inventory]`` would; see
    :func:`check_inventory_declarations` for what one file may not combine."""
    dependencies: DependenciesSpec = DependenciesSpec()
    project: ProjectScopeSpec | None = None
    products: list[DeclaredEntrySpec] = Field(default_factory=list)
    """``[[products]]`` — settings-declared products (spec 2026-09-01
    declared-products-tools §2); converted per-project by ``Project.parse_settings``."""
    dev_tools: list[DevToolEntrySpec] = Field(default_factory=list)
    """``[[dev_tools]]`` — the identical schema feeding the dev-tool seam."""
    declared: DeclaredFilesSpec = DeclaredFilesSpec()

    @model_validator(mode="before")
    @classmethod
    def _reject_removed_keys(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if "host_defaults" in data:
                raise ValueError(
                    "[host_defaults] was removed; declare option values under "
                    '[host_preferences."<selector>".<opt>], e.g. '
                    '[host_preferences.".*".ssh_options].'
                )
            if "labs" in data:
                raise ValueError(
                    "`labs = [...]` was removed; declare host-data sources instead:\n"
                    '[[lab.sources]]\nbackend = "json"\npaths = ["lab_data"]'
                )
            if "lab_data_type" in data:
                raise ValueError(
                    "`lab_data_type` was removed; host-data sources are declared "
                    "as [[lab.sources]] entries."
                )
            if "env" in data:
                raise ValueError(
                    "[env] was removed: `otto env` always uses the uv installed with otto."
                )
        return data

    @field_validator("version")
    @classmethod
    def _validate_version_format(cls, v: str) -> str:
        if version_re.fullmatch(v) is None:
            raise ValueError(
                f"version {v!r} must be MAJOR.MINOR.PATCH with an optional "
                "'-', '+' or '.' suffix (e.g. 1.2.3, 1.2.3-rc1)"
            )
        return v

    @field_validator("pytest_plugins")
    @classmethod
    def _validate_pytest_plugins(cls, v: list[str]) -> list[str]:
        """Refuse an entry ``-p`` could not take as one plugin name, and a plugin kept out.

        A ``no:`` entry would switch a plugin off; the session loads no plugin
        that is not named, so the only ones it could switch off are otto's own.
        An entry starting with ``-`` is an option, not a plugin. A plugin of
        :data:`NEVER_LOADED_PYTEST_PLUGINS` is refused by its entry point or any
        module of its package.
        """
        for name in v:
            if not name or any(c.isspace() for c in name):
                raise ValueError(
                    f"pytest_plugins entry {name!r} is not a plugin name: give an "
                    "entry-point name such as 'xdist' or a module such as 'pytest_mock'"
                )
            if name.startswith("-"):
                raise ValueError(
                    f"pytest_plugins entry {name!r} is an option, not a plugin name: give "
                    "an entry-point name such as 'xdist' or a module such as 'pytest_mock'"
                )
            if name.startswith("no:"):
                raise ValueError(
                    f"pytest_plugins entry {name!r}: list the plugins to load; "
                    "otto test loads no installed plugin this list does not name"
                )
            kept_out = kept_out_pytest_plugin(name)
            if kept_out is not None:
                raise ValueError(
                    f"pytest_plugins entry {name!r}: otto test never loads it: {kept_out.why}"
                )
        return v

    @field_validator("host_preferences")
    @classmethod
    def _validate_host_preferences(cls, v: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """Validate each ``[host_preferences."<selector>"]`` block.

        The selector must be a compilable regex (``re.fullmatch`` against the host ``id``).
        Inner keys partition by name: a capability (``term``/``transfer``) takes
        an ordered ``list[str]``; an option table (``ssh_options`` …) takes a dict
        validated against its spec (only user-set keys kept, so the factory's
        per-key merge still applies stock defaults). Capability *values* are not
        registry-checked here (custom backends register after settings parse —
        an out-of-menu entry is skipped leniently at resolution).
        """
        cap_known = ", ".join(sorted(_HOST_PREFERENCE_CAPABILITIES))
        opt_known = ", ".join(sorted(_HOST_DEFAULT_OPTION_SPECS))
        out: dict[str, dict[str, Any]] = {}
        for selector, entries in v.items():
            try:
                re.compile(selector)
            except re.error as e:
                raise ValueError(
                    f"[host_preferences] selector {selector!r} is not a valid "
                    f"regular expression: {e}"
                ) from None
            validated: dict[str, Any] = {}
            for key, val in entries.items():
                if key in _HOST_PREFERENCE_CAPABILITIES:
                    if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                        raise ValueError(
                            f"[host_preferences] capability {key!r} under selector "
                            f"{selector!r} must be a list of backend names"
                        )
                    validated[key] = list(val)
                elif key in _HOST_DEFAULT_OPTION_SPECS:
                    spec_cls = _HOST_DEFAULT_OPTION_SPECS[key]
                    validated[key] = spec_cls.model_validate(val).model_dump(exclude_unset=True)
                else:
                    raise ValueError(
                        f"unknown [host_preferences] key {key!r} under selector "
                        f"{selector!r}. Valid selections: {cap_known}. "
                        f"Valid option tables: {opt_known}."
                    )
            out[selector] = validated
        return out

    @model_validator(mode="after")
    def _validate_dependency_names(self) -> "SettingsModel":
        """Self-dependency and required∩optional are author errors, caught here."""
        req = {
            parse_dependency_entry(e, required=True).normalized for e in self.dependencies.required
        }
        opt = {
            parse_dependency_entry(e, required=False).normalized for e in self.dependencies.optional
        }
        both = sorted(req & opt)
        if both:
            raise ValueError(f"dependencies declared both required and optional: {', '.join(both)}")
        if normalize_name(self.name) in req | opt:
            raise ValueError(f"project {self.name!r} cannot depend on itself")
        return self

    @model_validator(mode="after")
    def _check_inventory_declarations(self) -> "SettingsModel":
        """Refuse contradictory inventory tables, D6 included (a project file)."""
        check_inventory_declarations(
            inventory=self.inventory, creds=self.creds, inventories=self.inventories, project=True
        )
        return self


class CacheSettingsSpec(OttoModel):
    """The ``[cache]`` table of the user settings file: whether otto may use its caches.

    ``enabled = false`` turns every otto cache off (spec 2026-10-29 cache
    toggle). A table with no ``enabled`` key leaves them on.
    """

    enabled: bool = True


class UserSettingsModel(OttoModel):
    """Boundary model for the user-level ``~/.otto/settings.toml``.

    Spec 2026-08-28 host-inventory §8. A general per-user file —
    ``[inventory]`` is its first table, not its purpose. ``extra='forbid'``
    (inherited from :class:`~otto.models.base.OttoModel`) so a project-only table
    pasted here (``[reservations]``) errors naming the key instead of being
    silently ignored.
    """

    inventory: InventoryConfigSpec | None = None
    creds: CredsConfigSpec | None = None
    inventories: list[NamedInventorySpec] = Field(default_factory=list)
    """``[[inventories]]`` — the user's named inventories (#1176)."""
    cache: CacheSettingsSpec | None = None
    lab: Any = None
    """``[lab]`` — the user's named lab sources, kept raw.

    Judged (by :class:`UserLabConfigSpec`) only when an active project
    references one, so a mistake here cannot fail a project that references
    nothing nor turn the cache off."""

    @model_validator(mode="after")
    def _check_inventory_declarations(self) -> "UserSettingsModel":
        """Refuse contradictory inventory tables; D6 is a project rule, so it is skipped."""
        check_inventory_declarations(
            inventory=self.inventory, creds=self.creds, inventories=self.inventories, project=False
        )
        return self


# ---------------------------------------------------------------------------
# OttoEnvSettings — typed view of the OTTO_* and OTTOPATH environment surface
# ---------------------------------------------------------------------------


@final
class OttoEnvSettings(BaseSettings):
    """Typed view of the ``OTTO_*`` and ``OTTOPATH`` environment; the one source of otto's env vars.

    The six CLI-option vars are read by Typer's ``envvar=`` at parse time; this model
    documents the whole surface and is the reader for the non-CLI reads:
    ottopath (read from OTTOPATH), compose_suffix, and the completion-cache xdir.
    ``OTTO_HOME`` is the exception: :func:`otto.home_root.otto_home` is its one
    reader, in a foundation leaf the host layer can reach.

    The existence check on ottopath's roots is done by ``config.env.load_otto_env``, so a
    missing root raises ``FileNotFoundError`` (not a wrapped ValidationError).
    """

    # env_ignore_empty: an empty env var (e.g. ``OTTO_LOG_DAYS=``, a common
    # "cleared in my shell profile" case) means "unset" → use the field default,
    # rather than failing to parse "" as int/bool. Matches the historical reads
    # (os.environ.get(...) falsiness / Typer's envvar handling).
    model_config = SettingsConfigDict(env_prefix="OTTO_", extra="ignore", env_ignore_empty=True)

    # NoDecode: stop pydantic-settings from JSON-decoding this list field, so the
    # raw OTTOPATH value reaches the validator below.
    # An aliased field takes no env_prefix: the variable is exactly OTTOPATH.
    ottopath: Annotated[list[Path], NoDecode] = Field([], alias="OTTOPATH")
    lab: str | None = None
    xdir: Path | None = None
    log_days: int = 30
    log_level: str = "INFO"
    log_rich: bool = False
    teardown_deadline: float = 10.0
    """Seconds an interrupted command's graceful cleanup may run before it is
    abandoned (second Ctrl+C / SIGTERM abandons it sooner). OTTO_TEARDOWN_DEADLINE."""
    field_products: str | None = None
    compose_suffix: str | None = None

    @field_validator("ottopath", mode="before")
    @classmethod
    def _split_ottopath(cls, v: object) -> object:
        """Split OTTOPATH, keep each root's spelling, and collapse repeats.

        Done here rather than in the loader, so every construction of these
        settings (discovery, the workspace home, compose) sees one list.
        """
        if isinstance(v, str):
            return [Path(p) for p in ottopath_entries(v)]
        if isinstance(v, list):
            return [Path(p) for p in collapse_path_list([kept_path_spelling(str(p)) for p in v])]
        return v
