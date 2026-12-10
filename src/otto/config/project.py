"""Project settings loading, parsing, and test-collection helpers for projects.

Its last section is discovery, phase 1 of composition: the environment and every
project's settings parsed, cached until :func:`clear_discovery` (spec 2026-10-11
placement-and-phases §3.9).
"""

import importlib
import logging
import sys
from dataclasses import (
    dataclass,
    field,
)
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    get_args,
)

from typing_extensions import final

from ..errors import is_containable
from .scope import (
    TOML_SETTINGS_PATH,
    BootstrapError,
    DockerSettings,
    DuplicateProjectError,
    MonitorSettings,
    ProjectScopeConfig,
    Seam,
    applies_to_any,
    applies_to_lab,
    present_defaults,
    toml_list_keys,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from importlib.machinery import ModuleSpec

    import pytest
    from rich.panel import Panel
    from rich.text import Text

    import otto.config.version

    from ..declared import DeclaredEntry
    from ..inventory.view import InventoryView
    from ..invocation import RunPolicy
    from ..labs.composite import LabStatusReport
    from ..labs.sources import DeclaredLabSource
    from ..models.dependencies import ParsedDependency
    from ..models.settings import OsProfileSpec, OttoEnvSettings
    from ..registry import RegistrationRefused
    from .declared_lists import ListSource
    from .dependencies import ResolvedDependency

logger = logging.getLogger(__name__)


def selectable_names(classes: list[str], name: str) -> list[str]:
    """Return the names one test answers to: its base name, its classes, ``Class::test``.

    *name* is collapsed to its base (``test_x[a]`` → ``test_x``); ``Class`` in
    the pair is the class the test is defined in directly, at whatever depth
    that class is nested. Completion (static and collected) and the
    did-you-mean hint of an unknown name all offer exactly these, so they
    cannot disagree on shape.
    """
    base = name.partition("[")[0]
    return [base, *classes, *([f"{classes[-1]}::{base}"] if classes else [])]


def classes_from_nodeid(nodeid: str, name: str) -> list[str]:
    """Return the classes a collected test is nested in, outermost first, from its node ID.

    ``tests/t.py::TestOuter::TestInner::test_x[a::b]`` with *name*
    ``test_x[a::b]`` gives ``["TestOuter", "TestInner"]``. The test's own
    *name* is cut off the end first, so a parametrization id that itself
    contains ``::`` never reads as a class.
    """
    head = nodeid.removesuffix(name).removesuffix("::")
    return head.split("::")[1:]


def collect_failure_reason(report: "pytest.CollectReport") -> str:
    """Say in one line why a failed collection *report* failed.

    The last line of pytest's report is the exception itself
    (``E   SyntaxError: ...``); the traceback above it is noise in a one-line
    log record or a cache entry.
    """
    lines = report.longreprtext.strip().splitlines()
    return lines[-1].removeprefix("E").strip() if lines else "no detail"


def registration_refusal(exc: BaseException) -> "RegistrationRefused | None":
    """Return the registration refusal behind *exc*, if a refused registration is what failed.

    A conftest's own exception reaches pytest wrapped in
    ``ConftestImportFailure``, whose ``cause`` is the original.
    """
    from ..registry import RegistrationRefused

    cause = getattr(exc, "cause", exc)
    return cause if isinstance(cause, RegistrationRefused) else None


def marker_name(entry: str) -> str:
    """Reduce one ``markers`` ini line to the marker's name.

    ``"slow: marks slow tests"`` and ``"timeout(timeout, method=None)"`` give
    ``slow`` and ``timeout``; a blank entry gives ``""``.
    """
    return entry.split(":", 1)[0].split("(", 1)[0].strip()


#: Every filename pytest looks for its config in, in ITS order —
#: `_pytest.config.findpaths`'s `config_names`. otto parses none of them: each
#: is a stat key of a test table's `env`, so editing, adding or removing any
#: one of them sends the table back to a whole-tree collection.
PYTEST_CONFIG_NAMES: tuple[str, ...] = (
    "pytest.toml",
    ".pytest.toml",
    "pytest.ini",
    ".pytest.ini",
    "pyproject.toml",
    "tox.ini",
    "setup.cfg",
)


def pytest_config_paths(root: Path) -> list[Path]:
    """Every file pytest may read its config from in *root*, existing or not.

    Non-existent paths are included on purpose: a test table stores a
    ``None`` stat for each, which is what lets it see someone ADD a
    ``pytest.ini``.
    """
    return [root / name for name in PYTEST_CONFIG_NAMES]


@dataclass(frozen=True)
class CompiledSettings:
    """Every value :meth:`Project.parse_settings` assigns, compiled from one settings document.

    Produced by :func:`compile_settings`, which registers nothing: the OS
    profiles travel as validated specs, and only ``Project.parse_settings``
    registers them.
    """

    name: str
    version: "otto.config.version.Version"
    lab_sources: list["DeclaredLabSource"]
    project_scope: ProjectScopeConfig | None
    libs: list[Path]
    tests: list[Path]
    init: list[str]
    halt_install_on_failure: bool
    declared_dependencies: list["ParsedDependency"]
    host_preferences: dict[str, dict[str, Any]]
    logging_levels: dict[str, str]
    synchronous_log: bool
    os_profiles: dict[str, "OsProfileSpec"]
    docker_settings: DockerSettings
    monitor_settings: MonitorSettings
    declared_products: list["DeclaredEntry"]
    declared_dev_tools: list["DeclaredEntry"]
    declared_sources: dict["Seam", "ListSource"]
    """File sources only (a ``[[products]]`` array is not listed)."""
    declared_import_paths: list[Path]


def compile_settings(data: dict[str, Any], root: Path) -> CompiledSettings:
    """Validate and compile one parsed ``.otto/settings.toml`` exactly as the loader does.

    Pure: reads no file of its own, registers nothing. The loader
    (:meth:`Project.parse_settings`) and ``otto init``'s doctor
    (:func:`validate_settings`) both call it, so a project the doctor passes is
    a project that loads.

    Raises:
        pydantic_core.ValidationError: the document does not match ``SettingsModel``.
        ValueError: a later compile step refused it — duplicate lab-source
            labels or a dependency entry. A lab source's own options are not
            parsed here: that happens when the source is prepared, after init
            (:func:`otto.labs.sources.prepared_lab_sources`). Nor is what an
            ``[os_profiles]`` table means: its shape is checked here, and its
            base and defaults after init
            (:func:`otto.host.os_profile.check_data_profiles`).
    """
    # Function-local: the settings parsers load only when a project's settings
    # are read.
    from ..labs.sources import compile_lab_sources
    from ..models.dependencies import parse_dependency_entry
    from ..models.settings import SettingsModel

    model = SettingsModel.model_validate(data, context={"root": root})
    lab_sources = compile_lab_sources(model.lab, project_name=model.name, root=root)
    # Compiled here, at parse, so an unusable regex is a settings error rather
    # than a fleet walk that silently matches nothing later on.
    project_scope = ProjectScopeConfig.from_spec(model.project) if model.project else None
    declared_dependencies = [
        parse_dependency_entry(e, required=True) for e in model.dependencies.required
    ] + [parse_dependency_entry(e, required=False) for e in model.dependencies.optional]
    from .version import Version

    declared_sources: dict[Seam, ListSource] = {}
    declared: dict[Seam, list[DeclaredEntry]] = {seam: [] for seam in get_args(Seam)}
    present = present_defaults(root)
    in_toml = toml_list_keys(data)
    overrides: dict[Seam, Path | None] = {
        seam: getattr(model.declared, seam) for seam in get_args(Seam)
    }
    # Nothing to locate (no default file, no array, no override): every list is
    # empty, and the lists' module, which most projects never need, stays unloaded.
    if present or in_toml or any(overrides.values()):
        from .declared_lists import locate_list, runtime_entries

        for seam, override in overrides.items():
            source = locate_list(
                root,
                seam=seam,
                toml_key_present=seam in in_toml,
                override=override,
                present=present,
            )
            if source is not None and source.format != "toml":
                declared_sources[seam] = source
            declared[seam] = runtime_entries(
                getattr(model, seam), seam=seam, owner=model.name, root=root
            )

    return CompiledSettings(
        name=model.name,
        version=Version(model.version),
        lab_sources=lab_sources,
        project_scope=project_scope,
        libs=list(model.libs),
        tests=list(model.tests),
        init=list(model.init),
        halt_install_on_failure=model.halt_install_on_failure,
        declared_dependencies=declared_dependencies,
        host_preferences={
            sel: {k: (list(v) if isinstance(v, list) else dict(v)) for k, v in entries.items()}
            for sel, entries in model.host_preferences.items()
        },
        logging_levels=dict(model.logging.levels),
        synchronous_log=model.logging.synchronous_log,
        os_profiles=dict(model.os_profiles),
        docker_settings=model.docker.to_runtime(),
        monitor_settings=model.monitor.to_runtime(),
        declared_products=declared["products"],
        declared_dev_tools=declared["dev_tools"],
        declared_sources=declared_sources,
        declared_import_paths=list(model.declared.import_paths),
    )


def validate_settings(
    root: Path, *, view: "Callable[[], InventoryView] | None" = None
) -> list[str]:
    """Return ``[]`` when *root*'s settings load, else one problem line naming the file.

    Reads ``.otto/settings.toml`` and runs :func:`compile_settings` — the
    loader's own compile, so ``otto init``'s doctor cannot pass settings the
    loader refuses. The line carries the TOML parse error, the pydantic error
    (rendered by :func:`~otto.models.base.compact_validation_error`, never
    ``str(ValidationError)``, whose ``input_value=`` can echo a secret), or
    the compile error.

    A products or dev-tools list file is then read as bootstrap reads it
    (:func:`~otto.config.declared_lists.read_declared`), at the root spelling
    and under the view :func:`~otto.config.declared_lists.declared_check`
    gives, unless *view* builds another: the protection bootstrap renders
    under, never an operation's active catalog. Its line leads with
    the list file. A project with no list file reads nothing more.
    """
    from pydantic import ValidationError

    from ..models.base import compact_validation_error, failure_reason, load_toml_settings

    # Absolute, as ``Project.__post_init__`` makes it, so anchored paths and the
    # file named in the problem line match what the loader sees.
    root = root.absolute()
    import tomli

    path = root / TOML_SETTINGS_PATH
    try:
        data = load_toml_settings(path.read_bytes().decode())
    except (tomli.TOMLDecodeError, UnicodeDecodeError, OSError) as e:
        return [f"{path}: {e}"]
    try:
        compiled = compile_settings(data, root)
    except ValidationError as e:
        return [f"{path}: {compact_validation_error(e)}"]
    except ValueError as e:
        return [f"{path}: {e}"]
    if not compiled.declared_sources:
        return []
    from .declared_lists import declared_check, list_failure_line

    try:
        check = declared_check(root, data)
        if check is not None:
            check.read_all(view=view)
    except BootstrapError as e:  # a list failed to load (read_declared's frame)
        return [list_failure_line(Path(e.root), e.source, e.__cause__ or e)]
    except BaseException as e:  # discovery, or the project at *root*, could not be read
        if not is_containable(e):
            raise
        return [f"{path}: {failure_reason(e)}"]
    return []


def find_init_module(name: str, libs: list[Path]) -> "ModuleSpec | None":
    """Find init module *name* the way the loader will import it, executing nothing.

    The loader appends each ``libs`` directory to ``sys.path`` and calls
    :func:`importlib.import_module`; this asks the same finder,
    :class:`importlib.machinery.PathFinder`, over ``[*sys.path, *libs]`` —
    ``sys.path`` first, then ``libs``, because bootstrap appends them. A
    dotted name is walked one segment at a time through each parent's
    ``submodule_search_locations``, so a package, a single-file module, a
    dotted name and a namespace package all resolve, and a name whose parent
    is a plain module does not. Returns ``None`` when nothing matches. Only
    ``PathFinder`` is asked, so built-in and frozen modules resolve to
    ``None`` too (no init module is built in).

    ``importlib.invalidate_caches()`` runs first: ``otto init`` writes a
    module and checks it in one process, and FileFinder's cached directory
    listing is keyed on an mtime a fast write can leave unchanged. The
    empty-segment check before it is a shortcut that skips that invalidation
    for a name no finder could match.
    """
    from importlib.machinery import PathFinder

    parts = name.split(".")
    if not all(parts):
        return None
    importlib.invalidate_caches()
    search = sys.path + [str(lib) for lib in libs]
    spec = None
    for depth in range(1, len(parts) + 1):
        spec = PathFinder.find_spec(".".join(parts[:depth]), search)
        if spec is None:
            return None
        if depth < len(parts):
            if spec.submodule_search_locations is None:
                return None
            search = list(spec.submodule_search_locations)
    return spec


@final
@dataclass(kw_only=True)
class Project:
    """Runtime representation of a single project, loaded from its project root.

    Parsed from ``.otto/settings.toml`` at construction time (via
    ``__post_init__``).  Holds the resolved paths for lab data, test
    directories, and init modules, plus Docker and OS-profile settings
    contributed by that project.  Multiple ``Project`` instances are managed by
    the config package when ``OTTOPATH`` lists more than one
    directory.
    """

    root: Path
    """The project root the settings came from."""

    name: str = field(init=False)
    """Product/project name"""

    version: "otto.config.version.Version" = field(init=False)
    """Product version"""

    lab_sources: list["DeclaredLabSource"] = field(default_factory=list, init=False)
    """The ``[[lab.sources]]`` declarations, in declaration order, as settings parsing leaves them.

    Built by :func:`otto.labs.sources.compile_lab_sources` at parse, which
    checks only each entry's envelope (its backend name and a unique label);
    an entry with no ``backend`` is kept as an unjudged
    :class:`~otto.labs.sources.LabSourceReference` to a user lab source.
    A source's own options are parsed when it is prepared, after every project's
    init modules have run (:func:`otto.labs.sources.prepared_lab_sources`),
    because its backend may be registered by any of them. The single input to
    the process-wide ``build_lab_sources`` construction seam and to the
    completion cache writer's lab key paths."""

    project_scope: ProjectScopeConfig | None = field(default=None, init=False)
    """Compiled ``[project]`` declaration — the labs and hosts this project targets.

    ``None`` when the project declares no ``[project]`` table, which every
    consumer reads through :func:`otto.config.scope.host_targeted` as "targets
    everything"; that is what the whole-lab fallback for product-less projects is
    built on. Membership is never re-derived from this by hand — the predicate
    is the only reader of the patterns."""

    libs: list[Path] = field(default_factory=list[Path], init=False)
    """Extra paths to add to the PYTHONPATH"""

    init: list[str] = field(default_factory=list[str], init=False)
    """Module paths that need to be imported during `otto` init.

    Modules containing instructions are an example of modules that need to be imported eagerly.
    """

    tests: list[Path] = field(default_factory=list[Path], init=False)
    """Directories that contain test suites."""

    halt_install_on_failure: bool = field(default=False, init=False)
    """The ``halt_install_on_failure`` key: whether one host's install failure
    stops this project's later install waves on every host
    (:meth:`otto.project.ProjectActions.install`). ``False`` by default: the
    failed host drops out and the other hosts carry on."""

    declared_dependencies: list["ParsedDependency"] = field(default_factory=list, init=False)
    """Parsed ``[dependencies]`` entries — required first, then optional, declaration order."""

    declared_products: list["DeclaredEntry"] = field(default_factory=list, init=False)
    """The declared product entries, in runtime form (``owner``/``base_dir`` stamped).

    A ``[[products]]`` array's are parsed with the settings; a list file's
    (:attr:`declared_sources`) are read by :meth:`load_declared_files`, which
    bootstrap calls after discovery, so until then this list is empty for a
    file-sourced project. Consumed by :func:`otto.declared.declared_for_host`."""

    declared_dev_tools: list["DeclaredEntry"] = field(default_factory=list, init=False)
    """The identical schema's ``[[dev_tools]]`` twin — see :attr:`declared_products`."""

    declared_sources: dict["Seam", "ListSource"] = field(default_factory=dict, init=False)
    """Each seam's ``.json`` / ``.jsonnet`` list file, when it has one."""

    declared_import_paths: list[Path] = field(default_factory=list, init=False)
    """``[declared].import_paths``, anchored: extra Jsonnet import directories."""

    dependencies: list["ResolvedDependency"] = field(default_factory=list, init=False)
    """Per-dependency resolution outcome; populated by bootstrap's dependency pass.

    This list is the runtime query surface: ``bootstrap().projects`` gives global
    name→version, this gives the structured per-project view. Statuses reflect
    the *discovered* set only, not registration success: a ``"satisfied"``
    optional dependency whose provider project was itself skipped (unsatisfied
    required deps of its own, or a dependency cycle) still shows
    ``"satisfied"`` here — that gap surfaces separately as a startup
    ``BootstrapWarning``, not as a status change."""

    host_preferences: dict[str, dict[str, Any]] = field(
        default_factory=dict,
        init=False,
    )
    """Unified per-selector product preferences:
    ``{regex_selector: {capability: [ordered backends] | option_table: {key: val}}}``.
    The factory matches each host's ``id`` against the selectors
    (definition-order cascade) and partitions the result into capability
    selections (forwarded to the resolver) and option-value defaults (applied
    per-key, product-wins)."""

    os_profiles: dict[str, "OsProfileSpec"] = field(
        default_factory=dict,
        init=False,
    )
    """This project's ``[os_profiles]`` tables as parsed, keyed by profile name.

    Data, never registered: a :class:`~otto.host.os_profile.ProfileContext`
    built from the selected projects carries them to every reader that resolves
    an ``os_type``, and :func:`~otto.host.os_profile.check_data_profiles`
    checks them once every init module has run. See
    :doc:`/configuration/os-profiles`."""

    logging_levels: dict[str, str] = field(default_factory=dict[str, str], init=False)
    """This project's ``[logging.levels]`` table: logger name → the minimum level
    that ENTERS otto's funnel, overriding or extending
    :data:`otto.logger.management.DEFAULT_LIBRARY_LEVELS`. There is no capture
    list — otto configures the root logger, so every logger is captured; this
    only quiets or un-quiets. Merged across projects by ``otto.cli.invoke``."""

    synchronous_log: bool = field(default=True, init=False)
    """This project's ``[logging] synchronous_log`` key: ``False`` asks for a run
    without ``synchronous.log``. Combined across projects by
    ``otto.session.logs.synchronous_log_wanted``."""

    settings: dict[str, Any] = field(default_factory=dict[str, Any])
    """Project settings dict as parsed from the `settings.toml` file"""

    docker_settings: DockerSettings = field(
        default_factory=DockerSettings,
        init=False,
    )
    """Parsed `[docker]` table — image build definitions, compose files, and
    registry URL. Defaults to an empty :class:`DockerSettings` when the
    section is absent."""

    monitor_settings: MonitorSettings = field(
        default_factory=MonitorSettings,
        init=False,
    )
    """Parsed `[monitor]` table — optional TLS cert/key for the dashboard server."""

    def __post_init__(self) -> None:
        # ``anchor_path`` needs an absolute root to anchor relative settings
        # paths against, so ``root`` is made absolute here, before
        # ``parse_settings`` runs. Deliberately ``.absolute()``, not
        # ``.resolve()``: this must not collapse symlinks or ``..`` (see
        # ``anchor_to_project_root``).
        self.root = self.root.absolute()
        self.parse_settings()

    def get_lab_panel(
        self,
        *,
        report: "LabStatusReport | Exception | None" = None,
        view: "InventoryView | None" = None,
        listed_labs: frozenset[str] = frozenset(),
        absence_provable: bool = False,
    ) -> "Panel":
        """Build a Rich panel listing the labs this project applies to.

        With *report* (``otto lab list`` builds one over every project's
        sources), the rows are the labs some source of this project declares
        that its ``[project] lab_patterns`` admit (every one when it declares
        none), as *report* decided them: ``• name`` for an available lab,
        ``• name — unavailable: reason`` otherwise, then one
        ``⚠ source X unavailable: reason`` row for each of this project's
        sources that failed. Without one, the project's own sources are built
        alone and asked for their own report through *view*
        (:func:`~otto.labs.sources.project_lab_outcome`; by default a deferred
        view of this project alone); a failure of either shows ``⚠ host
        source unavailable: <error>`` in place of the labs. *report* may also
        be that error, as :meth:`~otto.labs.sources.LabListing.outcome`
        returns it, and shows the same row. *view* is not used when *report*
        is given. Listing promises a lab's status only: loading it can still
        fail.

        *listed_labs* is every lab the whole listing knows, from every
        project's sources, and *absence_provable* says whether that is
        everything the sources declare (no source failed, one combined
        report): together they let ``_lab_rows`` tell a project whose
        patterns match no lab anywhere from one whose labs another project's
        sources declare.
        """
        from rich.panel import Panel
        from rich.text import Text

        if not self.lab_sources:
            lab_name_text = Text("no [[lab.sources]] declared", style="dim")
        else:
            if report is None:
                from ..labs.sources import project_lab_outcome

                report = project_lab_outcome(self, view=view)
            if isinstance(report, Exception):
                # Panel rendering must never crash on a misconfigured/unreachable
                # host source; surface the reason in-panel instead of a traceback.
                lab_name_text = Text(f"⚠ host source unavailable: {report}", style="red")
            else:
                lab_name_text = _lab_rows(
                    report=report,
                    project_root=self.root,
                    scope=self.project_scope,
                    listed_labs=listed_labs,
                    absence_provable=absence_provable,
                )

        return Panel(
            lab_name_text,
            title=Text(f"{self.name} {self.version}", style="bold not dim"),
            subtitle=self.dependencies_summary(),
            subtitle_align="left",
            border_style="dim",
            padding=(1, 5, 1, 1),
            expand=True,
        )

    def dependencies_summary(self) -> "Text | None":
        """One-line per-dependency status summary, or ``None`` when none are declared.

        Reads :attr:`dependencies` (populated by bootstrap's resolution pass),
        so statuses reflect the discovered set, not registration success.
        Rendered as a panel subtitle — dep-free projects keep their panels
        byte-identical.
        """
        from rich.text import Text

        if not self.dependencies:
            return None
        parts: list[Text] = []
        for dep in self.dependencies:
            if dep.status == "satisfied":
                parts.append(Text(f"✓ {dep.name} {dep.provider_version}", style="green"))
            elif not dep.required and dep.status == "missing":
                parts.append(Text(f"○ {dep.name} (absent)", style="dim"))
            else:
                detail = (
                    f"found {dep.provider_version}" if dep.status == "incompatible" else dep.status
                )
                symbol, style = ("✗", "red") if dep.required else ("⚠", "yellow")
                parts.append(Text(f"{symbol} {dep.name} ({detail})", style=style))
        return Text(" · ").join(parts)

    def get_instructions_panel(self, *, names: "Sequence[str] | None" = None) -> "Panel":
        """Build a Rich panel listing *names*, the instructions this project's panel shows.

        ``otto run --list-instructions`` hands the listing's answer
        (:func:`otto.cli.run.listed_instructions`: the ones this project owns
        or contributes that the run admits). With no *names*, every
        instruction this project owns or contributes, whatever a run would
        select: each name whose contributors
        (:func:`~otto.instruction_catalog.contributing_projects`, over this
        project alone) include it, in registration order.
        """
        from rich.text import Text

        if names is None:
            from ..instruction_catalog import INSTRUCTIONS, contributing_projects

            names = [
                name
                for name in INSTRUCTIONS.names()
                if self.name in contributing_projects(name, [self])
            ]
        lines = [f"• {n}" for n in names]
        content = Text("\n".join(lines)) if lines else Text("no instructions found", style="dim")
        return self._make_test_panel(f"{self.name} {self.version}", content)

    def _make_test_panel(self, title: str, content: "Text") -> "Panel":
        from rich.panel import Panel
        from rich.text import Text

        return Panel(
            content,
            title=Text(title, style="bold not dim"),
            subtitle=self.dependencies_summary(),
            subtitle_align="left",
            border_style="dim",
            padding=(1, 5, 1, 1),
            expand=True,
        )

    def get_markers_panel(self, *, markers: list[str]) -> "Panel":
        """Rich panel listing *markers*, the markers that are this project's own."""
        from rich.text import Text

        lines = [f"• {m}" for m in markers]
        content = Text("\n".join(lines)) if lines else Text("(none of its own)", style="dim")
        return self._make_test_panel(f"{self.name} {self.version}", content)

    def get_otto_settings_path(
        self,
    ) -> Path:
        """
        Create the path to the `otto` settings TOML file.

        Returns
        -------
        Path to the `otto` settings TOML file.

        Raises
        ------
        FileNotFoundError
            If the TOML file is not found.
        """
        otto_settings_path = self.root / TOML_SETTINGS_PATH
        if not otto_settings_path.exists():
            raise FileNotFoundError(
                f"The project root {self.root} does not have the required TOML file, {TOML_SETTINGS_PATH}"  # noqa: E501 — long error message f-string
            ) from None

        return otto_settings_path

    def read_settings(
        self,
    ) -> str:
        """Read and return the raw text of this project's ``.otto/settings.toml`` file."""
        otto_settings_path = self.get_otto_settings_path()

        with otto_settings_path.open(encoding="utf-8") as otto_settings_file:
            return otto_settings_file.read()

    def parse_settings(self) -> None:
        """Parse + validate the project's ``.otto/settings.toml`` via :func:`compile_settings`."""
        from ..models.base import load_toml_settings

        # Raw (secrets wrapped): coverage/reservation read it. Never bound to a
        # local first — a traceback's locals would show the file text.
        self.settings = load_toml_settings(self.read_settings())

        compiled = compile_settings(self.settings, self.root)

        self.name = compiled.name
        self.version = compiled.version
        self.lab_sources = compiled.lab_sources
        self.project_scope = compiled.project_scope
        self.libs = compiled.libs
        self.tests = compiled.tests
        self.init = compiled.init
        self.halt_install_on_failure = compiled.halt_install_on_failure
        self.declared_dependencies = compiled.declared_dependencies
        self.host_preferences = compiled.host_preferences
        self.logging_levels = compiled.logging_levels
        self.synchronous_log = compiled.synchronous_log
        self.os_profiles = compiled.os_profiles
        self.docker_settings = compiled.docker_settings
        self.monitor_settings = compiled.monitor_settings
        self.declared_products = compiled.declared_products
        self.declared_dev_tools = compiled.declared_dev_tools
        self.declared_sources = compiled.declared_sources
        self.declared_import_paths = compiled.declared_import_paths

    @property
    def reservation_settings(self) -> dict[str, Any]:
        """Return the raw ``[reservations]`` settings sub-dict.

        Returns an empty dict when the section is absent. Values are the
        literal parsed TOML — no path expansion or anchoring is applied.
        """
        return self.settings.get("reservations", {}) or {}

    @property
    def inventory_settings(self) -> dict[str, Any]:
        """Return the raw ``[inventory]`` sub-dict — the per-project override.

        Spec 2026-08-28 host-inventory §8. Empty when the section is absent.
        Literal parsed TOML, exactly like ``reservation_settings``: a plain
        dict, so this module never has to import :mod:`otto.inventory` (which
        would invert the layering). The backend's configuration model parses
        and anchors the backend's keys in :func:`otto.inventory.config.compile_inventory`.

        A raw view only: bootstrap and the doctor read a project's inventory
        tables through :func:`otto.inventory.declarations.inventory_declaration`,
        which also reads ``[[inventories]]`` and refuses a table of the wrong
        shape. This property skips those checks.
        """
        return self.settings.get("inventory", {}) or {}

    @property
    def creds_settings(self) -> dict[str, Any]:
        """Return the raw ``[creds]`` sub-dict — the per-project creds-store override.

        Spec 2026-09-06 creds-store §4.2. Empty when absent; literal parsed
        TOML like ``inventory_settings``, so this module never imports
        :mod:`otto.creds`. The store's configuration model parses and anchors
        its keys in :func:`otto.creds.config.compile_creds`.

        A raw view only, like ``inventory_settings``: bootstrap reads
        ``[creds]`` through :func:`otto.inventory.declarations.inventory_declaration`,
        whose shape checks this property skips.
        """
        return self.settings.get("creds", {}) or {}

    def add_libs_to_pythonpath(self) -> None:
        """Add configured library directories to the PYTHONPATH."""
        for lib in self.libs:
            sys.path.append(f"{lib}")

    def load_declared_files(self, *, view: "Callable[[], InventoryView]") -> None:
        """Replace each list a ``.json`` / ``.jsonnet`` file declares with that file's entries.

        Bootstrap calls it right after discovery (which never renders). *view*
        builds the declared lists' view
        (:func:`~otto.config.declared_lists.lazy_declared_view`), and only a
        ``.jsonnet`` list calls it. Every file is read before any list is
        replaced (:func:`~otto.config.declared_lists.read_declared`), so a
        failure leaves both lists as they were. With no file sources it does
        nothing.

        Raises:
            BootstrapError: A list failed to load, naming the list file.
        """
        if not self.declared_sources:
            return
        from .declared_lists import read_declared

        read = read_declared(
            self.declared_sources,
            owner=self.name,
            root=self.root,
            import_paths=self.declared_import_paths,
            view=view,
        )
        self.declared_products = read.get("products", self.declared_products)
        self.declared_dev_tools = read.get("dev_tools", self.declared_dev_tools)

    def import_init_modules(self) -> None:
        """Import each module path listed in ``self.init``.

        Importing these modules triggers any registration side effects they
        perform at module level — e.g. registering custom hosts, products, or
        term/transfer backends, or defining ``@instruction`` commands.
        """
        for mod in self.init:
            importlib.import_module(mod)


def load_projects(
    roots: list[Path],
) -> list[Project]:
    """Create `Project` objects from the list of provided project roots.

    Parameters
    ----------
    roots : List of project roots, one per project.

    Returns
    -------
        List of `Project` objects

    Raises
    ------
    FileNotFoundError
        If a project's settings TOML file is not found.
    """
    return [Project(root=root) for root in roots]


# ── Discovery (phase 1 of composition) ─────────────────────────────────────────
#
# Phase 1 of composition, defined with the parsing it drives (see ``discover``).
# The result is cached until ``clear_discovery()``, which
# ``otto.bootstrap.invalidate()`` calls.


@dataclass(frozen=True)
class DiscoveryResult:
    """Everything phase 1 produced: environment, projects, contained errors.

    Separate from :class:`~otto.declared.BootstrapResult` rather than reused:
    ``warnings`` comes from the dependency pass, which runs inside
    :func:`otto.bootstrap.bootstrap` after discovery has returned, so a shared type
    would carry a field that is structurally always empty on this path.
    """

    env: "OttoEnvSettings"
    projects: list[Project]
    errors: list[BootstrapError] = field(default_factory=list)


@dataclass
class _Discovery:
    """The discovery cache: the last discovery's result, until it is cleared."""

    result: "DiscoveryResult | None" = None


_discovery = _Discovery()
"""Written only by :func:`discover` and :func:`clear_discovery`."""


def _duplicate_root_errors(projects: "list[Project]") -> "list[DuplicateProjectError]":
    """One error per root of every normalized name that two or more parsed roots share."""
    from ..models.dependencies import normalize_name

    by_name: dict[str, list[Project]] = {}
    for project in projects:
        by_name.setdefault(normalize_name(project.name), []).append(project)
    return [
        DuplicateProjectError(project.root, name, [p.root for p in group])
        for name, group in by_name.items()
        if len(group) > 1
        for project in group
    ]


def project_at(projects: "Sequence[Project]", *, root: Path) -> "Project | None":
    """Return the project of *projects* rooted at *root*, or ``None``: THE membership predicate.

    Roots compare by :func:`~otto.utils.root_key`, so a symlink spelling of a
    project's root finds it. The project returned is the one *projects*
    holds, carrying its own spelling of the root.
    """
    from ..utils import root_key

    key = root_key(str(root))
    return next((project for project in projects if root_key(str(project.root)) == key), None)


def discover() -> DiscoveryResult:
    """Phase 1: env + project discovery (settings parse only — no user code). Cached.

    Nothing renders here: a project's ``.jsonnet`` / ``.json`` list files are
    located (:attr:`Project.declared_sources`) but read only by bootstrap
    (:meth:`Project.load_declared_files`), so warm TAB and root help, which
    call this before the completion cache, never render or load a binding.

    Per-project config-data failures (unreadable or malformed ``settings.toml``)
    get the same containment as phase-2 user-code failures: the project is
    skipped and a framed :class:`~otto.config.scope.BootstrapError` is
    recorded, surfacing via ``bootstrap().errors`` (help degrades, real
    dispatch fails loud). Env-level failures (bad ``OTTOPATH`` / OTTO_*
    values) still raise — with no environment there is nothing to degrade to.
    Two parsed roots whose names normalize alike are both refused with a
    :class:`~otto.config.scope.DuplicateProjectError`, before the result is
    cached.

    The errors ride the cached result itself: recomputing discovery (after
    :func:`clear_discovery`) necessarily recomputes them, so a stale error
    cannot outlive the discovery that produced it.
    """
    if _discovery.result is None:
        from ..models.base import validation_message
        from .env import load_otto_env

        env = load_otto_env()
        projects: list[Project] = []
        errors: list[BootstrapError] = []
        for root in env.ottopath:
            try:
                projects.append(Project(root=root))
            except BaseException as e:  # noqa: PERF203 — containment seam: per-item resilience, ANY config-data failure becomes a framed error
                if not is_containable(e):
                    raise
                errors.append(
                    BootstrapError(
                        root,
                        source=str(TOML_SETTINGS_PATH),
                        cause=e,
                        reason=validation_message(e),
                    )
                )
        duplicates = _duplicate_root_errors(projects)
        if duplicates:
            refused = {str(e.root) for e in duplicates}
            projects = [p for p in projects if str(p.root) not in refused]
            errors.extend(duplicates)
        _discovery.result = DiscoveryResult(env=env, projects=projects, errors=errors)
    return _discovery.result


def no_project_found_message() -> str:
    """Say, in one line, why discovery found no project, in the terms discovery works by.

    Discovery reads ``OTTOPATH`` and nothing else: the current directory is
    never searched, even when it is a project root. So the message names
    ``OTTOPATH`` as it stands -- unset, set to no directory, or naming roots
    none of which loaded (a root may be a real project whose settings failed to
    parse, or a duplicate, so the message points at the startup warnings rather
    than guessing) -- and, when the current directory IS a project
    root, the ``export`` that would make it one. Callers decide that no
    project was found; this only says why. One message for every surface
    that needs a project (the root listings, a lab build), so they cannot
    drift into different explanations.
    """
    import os
    import shlex

    from ..utils import ottopath_entries
    from .env import OTTOPATH_ENV_VAR

    var = OTTOPATH_ENV_VAR
    head = "no otto project found: "
    raw = os.environ.get(var)
    cwd = Path.cwd()
    set_it = f"set {var} to your project root, the directory holding {TOML_SETTINGS_PATH}"
    if raw is None:
        if (cwd / TOML_SETTINGS_PATH).is_file():
            return (
                f"{head}{var} is unset, and otto finds projects only through {var}, never "
                f"the current directory; {cwd} is a project root: "
                f"export {var}={shlex.quote(str(cwd))}"
            )
        return (
            f"{head}{var} is unset and {cwd} is not a project root (otto finds projects "
            f"only through {var}, never the current directory); {set_it}"
        )
    roots = ottopath_entries(raw)
    if not roots:
        return f"{head}{var} is set but names no directory ({raw!r}); {set_it}"
    return (
        f"{head}none of the {var} roots loaded as a project ({', '.join(roots)}); "
        "see the warnings above for why"
    )


def clear_discovery() -> None:
    """Drop the cached discovery, so the next :func:`discover` reads everything again."""
    _discovery.result = None


def get_env() -> "OttoEnvSettings":
    """Return the startup environment settings (runs discovery lazily, never composition)."""
    return discover().env


def discovered_teardown_deadline() -> "float | None":
    """``OTTO_TEARDOWN_DEADLINE`` as discovery parsed it, or ``None`` when discovery fails.

    Read once, when a run is prepared (the CLI root callback,
    ``open_context``, library ``run_tests``), into the run's policy. With no
    policy installed, every reader sees the policy's 10-second default.
    """
    try:
        return get_env().teardown_deadline
    except Exception:  # noqa: BLE001 — discovery unavailable (bare library use): the default stands
        return None


def _env_concurrency() -> "bool | None":
    """``OTTO_CONCURRENCY`` as discovery parsed it, or ``None`` (unset, or discovery fails)."""
    try:
        return get_env().concurrency
    except Exception:  # noqa: BLE001 — discovery unavailable (bare library use): the default stands
        return None


def settings_concurrency() -> "bool | None":
    """Return the ``concurrency`` key of the user settings file, or ``None`` for none.

    A user settings file that cannot be read states nothing here: whoever
    needs that file reports its error.
    """
    from .user_settings import (
        load_user_settings,  # function-scope: only a run that fans out reads the file
    )

    try:
        settings = load_user_settings()
    except ValueError:
        return None
    return None if settings is None else settings.concurrency


def fill_discovered(policy: "RunPolicy", *, concurrency: "bool | None" = None) -> None:
    """Fill *policy* with what the environment states: the teardown deadline and ``concurrency``.

    The one step every preparer of a run runs once discovery can answer: the
    CLI root callback, the CLI's lab context when no callback ran,
    ``open_context`` and the library ``run_tests``. The deadline is
    ``OTTO_TEARDOWN_DEADLINE``; when discovery fails, *policy*'s is left as
    it is (10 s from a fresh policy), and another policy's is never read.
    *concurrency* is the caller's explicit choice (``--concurrency`` or
    ``--no-concurrency``, ``open_context(concurrency=...)``) and wins; ``None``
    takes ``OTTO_CONCURRENCY``. When neither states it, the user settings' key
    is left on *policy* as its pending statement
    (:attr:`~otto.context.RunPolicy.concurrency_pending`), which the first
    fan-out asks: the settings file is not opened for a command that never
    fans out.
    """
    deadline = discovered_teardown_deadline()
    if deadline is not None:
        policy.teardown_deadline = deadline
    stated = _env_concurrency() if concurrency is None else concurrency
    if stated is None:
        policy.concurrency_pending = settings_concurrency
    else:
        policy.concurrency = stated
        policy.concurrency_pending = None


def _lab_rows(
    *,
    report: "LabStatusReport",
    project_root: Path,
    scope: ProjectScopeConfig | None,
    listed_labs: frozenset[str],
    absence_provable: bool,
) -> "Text":
    """Return the lab rows of the panel of the project at *project_root*, as *report* decided.

    A lab row stays only when *scope* applies to the lab
    (:func:`~otto.config.scope.applies_to_lab`), available or not; the
    ``⚠ source X unavailable`` rows describe a source, not a lab, and stay. A
    declared *scope* that applies to none of *listed_labs* (every lab the
    whole listing knows) earns a warning row when *absence_provable*; one
    that applies to some other project's lab and has no row of its own says
    where its labs come from.
    """
    from rich.text import Text

    lines: list[Text] = []
    for status in report.statuses_declared_in(project_root=project_root):
        if not applies_to_lab(scope, status.name):
            continue
        if status.unavailable is None:
            lines.append(Text(f"• {status.name}"))
        else:
            lines.append(Text(f"• {status.name} — unavailable: {status.unavailable.reason}"))
    lines.extend(
        Text(
            f"⚠ source {outage.source.label} unavailable: {outage.diagnostic.reason}",
            style="red",
        )
        for outage in report.unavailable_sources
        if outage.source.project_root == project_root
    )
    if scope is not None:
        if absence_provable and not applies_to_any(scope, listed_labs):
            patterns = ", ".join(p.pattern for p in scope.lab_patterns)
            lines.append(
                Text(
                    f"⚠ no lab listed: lab_patterns ({patterns}) in this project's "
                    ".otto/settings.toml match no lab any source declares",
                    style="yellow",
                )
            )
        elif not lines and applies_to_any(scope, listed_labs):
            lines.append(Text("its labs come from another project's lab sources", style="dim"))
    return Text("\n").join(lines)
