"""Where each declared list (products, dev tools) comes from (#2118).

A list is declared in exactly one place: the ``[[products]]`` /
``[[dev_tools]]`` array in ``settings.toml``, or a ``.otto/<seam>.jsonnet`` /
``.otto/<seam>.json`` file, or a file named by the ``[declared]`` table.
:func:`locate_list` is the one decision; it reads no file's contents.
"""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from typing_extensions import final

from .scope import (
    TOML_SETTINGS_PATH,
    BootstrapError,
    BootstrapWarning,
    Seam,
    default_candidates,
    lists_dir,
    toml_list_keys,
)

if TYPE_CHECKING:
    from ..declared import DeclaredEntry
    from ..inventory.view import InventoryView
    from ..models.settings import DeclaredEntrySpec
    from .project import CompiledSettings, Project


@final
@dataclass(frozen=True)
class ListSource:
    """Where one seam's list is declared."""

    seam: Seam
    format: Literal["toml", "json", "jsonnet"]
    path: Path
    """The file; ``settings.toml`` for ``"toml"``."""


def list_import_roots(root: Path, *, import_paths: Sequence[Path]) -> list[Path]:
    """Return the import roots a ``.jsonnet`` list of the project at *root* renders under, in order.

    The project's ``.otto/lib`` directory, whether or not it exists, then the
    ``[declared]`` *import_paths*. Not the list's own directory: otto writes
    under ``.otto/`` (the coverage store among others), and every file under an
    import root is walked to judge a render's freshness, so a root there would
    make each write a miss. A file beside the list is therefore not
    importable; ``.otto/lib`` mirrors a lab source's default ``lab_data/lib``.

    The one decision: the render (:func:`read_list`) and the completion cache's
    key paths (``otto.config.cache_sections.declared_dependency_paths``)
    both take it from here, so the files a render may read and the files that
    key the cache cannot drift apart.
    """
    return [lists_dir(root) / "lib", *import_paths]


def locate_list(
    root: Path,
    *,
    seam: Seam,
    toml_key_present: bool,
    override: Path | None,
    present: Collection[Path],
) -> ListSource | None:
    """Return the one source declaring *seam*'s list, or ``None`` when nothing does.

    *toml_key_present* is whether the settings document has the ``seam`` key at
    all (an empty array counts). *override* is the ``[declared]`` table's path.
    *present* is :func:`~otto.config.scope.present_defaults` for *root*: which default
    files exist.

    Raises:
        ValueError: *override* is missing or not ``.json`` / ``.jsonnet``, or the
            list is declared in more than one place.
    """
    found: list[ListSource] = []
    jsonnet, json_path = default_candidates(root, seam=seam)
    if override is not None:
        if override.suffix not in (".json", ".jsonnet"):
            raise ValueError(f"{seam}: {override} must end in .json or .jsonnet")
        if not override.is_file():
            raise ValueError(f"{seam}: {override} is not a file")
        found.append(
            ListSource(seam, "jsonnet" if override.suffix == ".jsonnet" else "json", override)
        )
    if jsonnet in present and jsonnet != override:
        found.append(ListSource(seam, "jsonnet", jsonnet))
    if json_path in present and json_path != override:
        found.append(ListSource(seam, "json", json_path))
    if toml_key_present:
        found.append(ListSource(seam, "toml", root / TOML_SETTINGS_PATH))
    if len(found) > 1:
        raise ValueError(
            f"{seam}: declared in both {' and '.join(str(f.path) for f in found)}; keep one"
        )
    return found[0] if found else None


def runtime_entries(
    specs: "Sequence[DeclaredEntrySpec]",
    *,
    seam: Seam,
    owner: str,
    root: Path,
    origins: Sequence[str] | None = None,
) -> "list[DeclaredEntry]":
    """Return *specs* as runtime entries: the one build every source ends in.

    *origins* is each spec's :attr:`~otto.declared.DeclaredEntry.origin`, one per
    spec; ``None`` names the seam's TOML array for all of them.
    """
    from ..declared import toml_origin

    labels = origins if origins is not None else [toml_origin(seam)] * len(specs)
    return [
        spec.to_runtime(owner=owner, base_dir=root, seam=seam, origin=label)
        for spec, label in zip(specs, labels, strict=True)
    ]


def entries_from_objects(
    objects: object, *, seam: Seam, owner: str, root: Path, origin: Path
) -> "list[DeclaredEntry]":
    """Return the runtime entries *objects* declares, as read from the file at *origin*.

    *objects* is a file's parsed JSON, or its Jsonnet evaluation: an array of
    entry objects, each the same table a ``[[<seam>]]`` array holds. Secret values
    are wrapped here, in place (:func:`~otto.models.base.wrap_secret_values`), the boundary
    ``settings.toml`` load applies, then every element is validated by the seam's
    spec and built by :func:`runtime_entries`, so a file entry and a TOML entry of
    the same content are equal.

    Raises:
        ValueError: *objects* is not an array of objects, or an element is invalid;
            the message names *origin* as :func:`list_label` spells it (relative to
            *root*), and the element's index.
    """
    from pydantic import ValidationError

    from ..models.base import compact_validation_error, wrap_secret_values
    from ..models.settings import DeclaredEntrySpec, DevToolEntrySpec

    relative = list_label(origin, root=root)
    if not isinstance(objects, list) or not all(isinstance(o, dict) for o in objects):
        found = (
            "an array of non-objects"
            if isinstance(objects, list)
            else {
                dict: "object",
                str: "string",
                bool: "boolean",
                int: "number",
                float: "number",
                type(None): "null",
            }.get(type(objects), type(objects).__name__)
        )
        raise ValueError(f"{relative}: must evaluate to an array of objects, got {found}")
    wrap_secret_values(objects)
    spec_type = DeclaredEntrySpec if seam == "products" else DevToolEntrySpec

    def validated(i: int, obj: object) -> "DeclaredEntrySpec":
        try:
            return spec_type.model_validate(obj, context={"root": root})
        except ValidationError as e:
            raise ValueError(f"{relative}[{i}]: {compact_validation_error(e) or str(e)}") from None

    specs = [validated(i, obj) for i, obj in enumerate(objects)]
    return runtime_entries(
        specs,
        seam=seam,
        owner=owner,
        root=root,
        origins=[f"{relative}[{i}]" for i in range(len(specs))],
    )


def list_label(path: Path, *, root: Path) -> str:
    """Return how a list file is named to its project: relative to *root*, else as given.

    The one spelling of a list file in an entry's origin and its validation errors
    (:func:`entries_from_objects`) and in a load error's source (:func:`read_declared`).
    """
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def declared_view(projects: "Sequence[Project]") -> "InventoryView":
    """Return the view a declared list renders under: THE protection policy for declared lists.

    A deferred view (:func:`~otto.inventory.config.deferred_inventory_view`) over
    *projects*, which every caller passes as every **discovered** project
    (``discover().projects``), before any hydration drops one: a project whose
    list failed to load still declares inventory files no list may read.
    Callers reach it through :func:`lazy_declared_view`, so only a ``.jsonnet``
    list builds it.
    """
    from ..inventory.config import deferred_inventory_view

    return deferred_inventory_view(projects=projects)


def lazy_declared_view(projects: "Sequence[Project]") -> "Callable[[], InventoryView]":
    """Return a function building :func:`declared_view` of *projects* on its first call, once.

    Only a ``.jsonnet`` list calls it (:func:`read_list`): a ``.json`` list
    never consults the protection, so it loads even when the view cannot be
    built. A build that fails is kept: every later call raises that same
    failure rather than building again. A failure no containment may frame
    (:func:`otto.errors.is_containable`) is not kept.
    """
    from ..errors import is_containable

    built: list[InventoryView] = []
    failed: list[BaseException] = []

    def view() -> "InventoryView":
        if failed:
            raise failed[0]
        if not built:
            try:
                built.append(declared_view(projects))
            except BaseException as e:
                if is_containable(e):
                    failed.append(e)
                raise
        return built[0]

    return view


@final
@dataclass(frozen=True)
class DeclaredCheck:
    """A project's list files as a check outside bootstrap reads them (:func:`declared_check`)."""

    root: Path
    """The project's root as bootstrap spells it, which its render records are keyed under."""
    settings: "CompiledSettings"
    """The settings document compiled at :attr:`root`; it locates at least one list file."""
    view: "Callable[[], InventoryView]"
    """Builds the declared lists' view (:func:`lazy_declared_view`), for a ``.jsonnet`` list."""

    def read(self, seam: Seam) -> "list[DeclaredEntry]":
        """Return the entries *seam*'s list file declares (:func:`read_list`); ``[]`` without one.

        Raises what :func:`read_list` raises, unframed.
        """
        source = self.settings.declared_sources.get(seam)
        if source is None:
            return []
        return read_list(
            source,
            owner=self.settings.name,
            root=self.root,
            import_paths=self.settings.declared_import_paths,
            view=self.view,
        )

    def read_all(
        self, *, view: "Callable[[], InventoryView] | None" = None
    ) -> "dict[Seam, list[DeclaredEntry]]":
        """Return every list file's entries (:func:`read_declared`), under *view* if one is given.

        Raises:
            BootstrapError: A list failed to load, naming the list file.
        """
        return read_declared(
            self.settings.declared_sources,
            owner=self.settings.name,
            root=self.root,
            import_paths=self.settings.declared_import_paths,
            view=view if view is not None else self.view,
        )


@final
@dataclass(frozen=True)
class DeclaredScope:
    """Where a check outside bootstrap reads a project's lists (:func:`declared_scope`)."""

    root: Path
    """The project's root as bootstrap spells it, which its render records are keyed under."""
    view: "Callable[[], InventoryView]"
    """Builds the declared lists' view (:func:`lazy_declared_view`), for a ``.jsonnet`` list."""


def declared_scope(root: Path) -> DeclaredScope:
    """Return the root spelling and the view a check of the project at *root* reads its lists under.

    The one decision of both, for :func:`declared_check` and migration
    (:func:`otto.config.declared_migrate.migrate`), which compiles its
    settings before any list file exists. The root is the active project's
    own :attr:`~otto.config.project.Project.root` when *root* is one of the
    discovered projects (:func:`~otto.config.project.project_at`), the
    spelling bootstrap keys its render records and anchors its entries
    under, else *root* made absolute.

    The view is over every discovered project, and the project at *root*
    appended when it is not one of them, so a root outside ``OTTOPATH``
    protects its own settings too; never an operation's active catalog,
    which leaves out a project whose list failed to load.
    """
    from .project import Project, discover, project_at

    absolute = root.absolute()
    projects = list(discover().projects)
    checked = project_at(projects, root=absolute)
    if checked is None:
        checked = Project(root=absolute)
        projects.append(checked)
    return DeclaredScope(root=checked.root, view=lazy_declared_view(projects))


def declared_check(root: Path, data: "dict[str, Any]") -> "DeclaredCheck | None":
    """Return how a check of the project at *root*, whose settings are *data*, reads its lists.

    ``None`` when *data* locates no list file: nothing more is read, and
    discovery is not consulted. For the doctor
    (:func:`~otto.config.project.validate_settings` and its kmodcov area) and
    migration.

    The root and the view are :func:`declared_scope`'s. *data* is compiled
    at that root (:func:`~otto.config.project.compile_settings`), so the list
    files and import paths are spelled as bootstrap spells them. It is
    *data* that is compiled, not the discovered project's fields: discovery
    is cached for the process, and a check judges the settings file as it is
    now (``otto init`` writes it, then checks it). The compile at *root* made
    absolute is reused when the two spellings agree.

    Raises:
        ValueError: *data* does not compile (``pydantic.ValidationError`` included).
    """
    from .project import compile_settings

    absolute = root.absolute()
    settings = compile_settings(data, absolute)
    if not settings.declared_sources:
        return None
    scope = declared_scope(absolute)
    if scope.root != absolute:
        settings = compile_settings(data, scope.root)
    return DeclaredCheck(root=scope.root, settings=settings, view=scope.view)


def _decoded(text: str, path: Path, *, root: Path) -> object:
    """Return *text*, a list's JSON as read from *path*, decoded; an error names *path*.

    *path* is named as :func:`list_label` spells it, relative to *root*.
    """
    import json

    try:
        return json.loads(text)
    except ValueError as e:
        raise ValueError(f"{list_label(path, root=root)}: not valid JSON: {e}") from None


def read_list(
    source: ListSource,
    *,
    owner: str,
    root: Path,
    import_paths: Sequence[Path],
    view: "Callable[[], InventoryView]",
) -> "list[DeclaredEntry]":
    """Return the runtime entries the list file *source* declares, validated.

    *root* is the declaring project's root as ``OTTOPATH`` spells it
    (:attr:`~otto.config.project.Project.root`). *view* builds the declared
    lists' view (:func:`lazy_declared_view`); only a ``.jsonnet`` list calls
    it. A ``.json`` list is read and decoded. A ``.jsonnet`` list is, in order:

    1. guarded (:func:`~otto.templating.guarded.guard`): a protected entry, or
       a catalog that refuses to render, is refused before any cache is read;
    2. looked up in the disk cache (:func:`~otto.config.declared_cache.lookup`),
       under a key holding the catalog's identity, a record that read a file
       the catalog now protects missing; a fresh record is decoded and
       validated as a render's text is, and nothing renders;
    3. on a miss, rendered: the binding is loaded first, so a platform with
       none fails with the templating's own error and the ``.json`` alternative;
       then :func:`~otto.templating.guarded.render_guarded`, through *view*'s
       memo, under :func:`list_import_roots` (``.otto/lib``, then *import_paths*);
    4. decoded and validated (:func:`entries_from_objects`), then stored, with
       the fingerprints taken just before the evaluation and the files the
       render read, but only when this call evaluated (a memo hit served an
       earlier evaluation whose inputs this call did not observe) and the list
       holds no secret (:func:`~otto.models.base.holds_secret`): a rendered
       secret is never written to disk, so such a list renders every time.

    Raises:
        ValueError: The file is unreadable, not JSON, or not a valid list; the
            message names the file.
        TemplatingError: The list is protected, the catalog refuses to render,
            no binding is installed, or the render failed; the message names
            the file (and the line, for an error in the Jsonnet).
        InventoryError: *view* could not be built.
    """
    if source.format == "json":
        try:
            text = source.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise ValueError(f"{list_label(source.path, root=root)}: {e}") from None
        objects = _decoded(text, source.path, root=root)
        return entries_from_objects(
            objects, seam=source.seam, owner=owner, root=root, origin=source.path
        )
    if source.format != "jsonnet":
        raise ValueError(
            f"{list_label(source.path, root=root)}: not a list file; the settings hold this list"
        )
    from ..templating import render
    from ..templating.errors import RenderCancelled, TemplatingError, TemplatingUnavailableError
    from ..templating.guarded import catalog_identity, guard, render_guarded
    from .declared_cache import RecordKey, lookup, snapshot, store

    entry = source.path
    operation = view()
    protected = guard(entry, view=operation)
    roots = tuple(list_import_roots(root, import_paths=import_paths))
    key = RecordKey(
        project_root=root,
        seam=source.seam,
        entry=entry,
        roots=roots,
        catalog=catalog_identity(protected),
    )
    cached = lookup(key, protected=protected)
    if cached is not None:
        return entries_from_objects(
            _decoded(cached, entry, root=root),
            seam=source.seam,
            owner=owner,
            root=root,
            origin=entry,
        )
    try:
        render.load_binding()
    except TemplatingUnavailableError as e:
        raise TemplatingUnavailableError(
            f"{e} Or write this list as plain JSON in {entry.with_suffix('.json')}."
        ) from e
    taken: list[list[str]] = []
    outcome = render_guarded(
        entry,
        scope=root,
        protected=protected,
        import_roots=roots,
        view=operation,
        tla=lambda: None,
        key_extra=source.seam,
        on_evaluate=lambda: taken.append(snapshot(key)),
    )
    if outcome.result is None:
        failed = RenderCancelled if outcome.timed_out else TemplatingError
        raise failed(outcome.error or f"{entry}: the render failed without a message")
    from ..models.base import holds_secret

    text = outcome.result.text
    objects = _decoded(text, entry, root=root)
    # Before entries_from_objects, which wraps each secret in place: a value
    # under a secret key, wrapped or not, keeps the whole text off the disk.
    secret = holds_secret(objects)
    entries = entries_from_objects(objects, seam=source.seam, owner=owner, root=root, origin=entry)
    if taken and not secret:
        store(key, text, taken[0], read=outcome.result.read)
    return entries


def read_declared(
    sources: "dict[Seam, ListSource]",
    *,
    owner: str,
    root: Path,
    import_paths: Sequence[Path],
    view: "Callable[[], InventoryView]",
) -> "dict[Seam, list[DeclaredEntry]]":
    """Return each of *sources*' entries (:func:`read_list`) by seam: THE read of a project's files.

    Every source is read before any is returned, so a caller assigns all or
    nothing. *view* is :func:`read_list`'s: only a ``.jsonnet`` source calls
    it, inside this containment, so a view that cannot be built fails only the
    ``.jsonnet`` lists, each framed against its own file. The loader
    (:meth:`~otto.config.project.Project.load_declared_files`), the doctor
    (:func:`~otto.config.project.validate_settings`) and its kmodcov check
    read through it or :func:`read_list`.

    Raises:
        BootstrapError: A list failed to load, framed as the project's load
            error naming the list file (:func:`list_load_error`); the failure
            is its ``__cause__``. A failure no containment may frame
            (:func:`otto.errors.is_containable`) propagates as it is.
    """
    from ..errors import is_containable

    read: dict[Seam, list[DeclaredEntry]] = {}
    for seam, source in sources.items():
        try:
            read[seam] = read_list(
                source, owner=owner, root=root, import_paths=import_paths, view=view
            )
        except BaseException as e:  # noqa: PERF203 — containment seam: one list file's failure
            if not is_containable(e):
                raise
            raise list_load_error(root, source, e)  # noqa: B904 — the frame sets its own __cause__
    return read


def list_failure_line(root: Path, label: str, cause: BaseException) -> str:
    """Return why the list file *label* of the project at *root* did not load, naming it once.

    *label* is the file as :func:`list_label` spells it. The line is *cause*'s
    reason (:func:`~otto.models.base.failure_reason`) when that already leads
    with the file, in either spelling, followed by its location (an entry's
    ``[index]``, a Jsonnet ``:line``) or a colon; else the reason prefixed
    with *label* and a colon. The one wording of a list's failure: the bootstrap frame
    (:func:`list_load_error`) ends with it and the doctor
    (:func:`~otto.config.project.validate_settings`) prints it.
    """
    from ..models.base import failure_reason

    reason = failure_reason(cause)
    for spelling in (label, str(root / label)):
        if reason.startswith(spelling) and reason[len(spelling) : len(spelling) + 1] in (":", "["):
            return reason
    return f"{label}: {reason}"


def list_load_error(root: Path, source: ListSource, cause: BaseException) -> BootstrapError:
    """Frame *cause*, why *source* did not load, as the load error of the project at *root*.

    The frame's source is the file's :func:`list_label`, and it ends with
    :func:`list_failure_line`, never *cause*'s ``repr``.
    """
    label = list_label(source.path, root=root)
    return BootstrapError(
        root, source=label, cause=cause, reason=list_failure_line(root, label, cause)
    )


def deprecation_warnings(project: "Project") -> list[BootstrapWarning]:
    """Return one warning per ``[[products]]`` / ``[[dev_tools]]`` key in *project*'s settings.

    The key's presence counts, an empty array included. The arrays still load
    exactly as before; they are removed in otto 0.26.0.
    """
    from ..declared import toml_origin

    settings = project.root / TOML_SETTINGS_PATH
    return [
        BootstrapWarning(
            project.root,
            f"{settings}: {toml_origin(seam)} is deprecated and will be removed in otto 0.26.0; "
            f"move it to .otto/{seam}.jsonnet (or .json) with `otto init --migrate-declared`",
        )
        for seam in toml_list_keys(project.settings)
    ]
