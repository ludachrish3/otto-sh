"""The areas of an otto project, and how ``otto init`` tells which are present.

An *area* is one unit of project setup the doctor checks and the scaffolder
writes: ``settings``, ``schemas``, ``lab``, ``tests``, ``instructions``,
``kmodcov`` and ``embedded-gcov``, in that order (:data:`AREA_NAMES`). Detection only asks "is
this area here?" — whether it is any good is the doctor's question
(:func:`otto.init.doctor.check_project`). Scaffolding writes one area's files
through :func:`~otto.init.write_policy.write_file` (:func:`scaffold_area`);
which areas a run writes is :mod:`otto.init.scaffolder`'s question.
"""

import dataclasses
import json
import re
from collections.abc import Callable
from importlib.machinery import ModuleSpec
from pathlib import Path
from typing import TYPE_CHECKING

from .area_dirs import DEFAULT_EMBEDDED_GCOV_DIR, DEFAULT_KMODCOV_DIR
from .config import InitConfig, LabSourceArg
from .settings_file import declared_init, settings_data, settings_path, settings_paths
from .templates import (
    CONFTEST_TEMPLATE,
    CREDS_JSON_TEMPLATE,
    EMBEDDED_GCOV_SETTINGS_TEMPLATE,
    EMBEDDED_GCOV_STARTER_README_TEMPLATE,
    EXAMPLE_HOST_ID,
    INLINE_LAB_JSON_TEMPLATE,
    INLINE_LAB_README_TEMPLATE,
    INSTRUCTIONS_TEMPLATE,
    INVENTORY_JSON_TEMPLATE,
    INVENTORY_TABLES_TEMPLATE,
    KMODCOV_DEV_TOOL_TEMPLATE,
    KMODCOV_STARTER_KBUILD_TEMPLATE,
    KMODCOV_STARTER_README_TEMPLATE,
    LAB_JSON_TEMPLATE,
    LAB_README_TEMPLATE,
    LAB_SOURCE_REFERENCE_TEMPLATE,
    PROJECT_LAB_SOURCE_TEMPLATE,
    SETTINGS_TEMPLATE,
    TEST_EXAMPLE_TEMPLATE,
    VSCODE_EXTENSIONS_TEMPLATE,
    VSCODE_SETTINGS_TEMPLATE,
)
from .write_policy import FileWrite, append_block, write_file

if TYPE_CHECKING:
    import ast

    from ..declared import DeclaredEntry
    from ..labs.sources import LabSourceState


def lab_source_states(root: Path) -> "list[LabSourceState] | None":
    """Return this project's lab sources, each prepared against the backends registered now.

    ``None`` when there is no readable ``settings.toml``. Settings that parse
    but declare no ``[lab]`` table declare no source. ``otto init`` runs no
    init module, so a source whose backend an init module registers is
    unknown here (deferred); the built-in ``json`` backend is always known.

    Raises:
        ValueError: The ``[lab]`` envelope does not validate, two sources
            share a label, or a known source's options do not prepare
            (:class:`~otto.labs.errors.LabSourceConstructionError`).
    """
    from ..host.os_profile import ProfileContext
    from ..labs.sources import compile_lab_sources, prepare_lab_sources
    from ..models.settings import LabConfigSpec

    data = settings_data(root)
    if data is None:
        return None
    lab = data.get("lab")
    if lab is None:
        return []
    # pydantic's ValidationError IS a ValueError, so a caller's one arm covers
    # the envelope check, the label check and a source's preparation.
    pending = compile_lab_sources(
        LabConfigSpec.model_validate(lab),
        project_name=str(data.get("name") or root.name),
        root=root,
    )
    # No data profiles: these states are asked which files they read, and no
    # source is built from them, so no host resolves an os_type here.
    return prepare_lab_sources(pending, profiles=ProfileContext.empty())


@dataclasses.dataclass(frozen=True, kw_only=True)
class SourceFiles:
    """One file-backed lab source of a project and the lab files it names."""

    state: "LabSourceState | None"
    """The source, prepared; ``None`` for the conventional ``lab_data/lab.json`` fallback."""
    files: tuple[Path, ...]
    """The lab files the source names, by its own rule, in order."""

    @property
    def is_jsonnet(self) -> bool:
        """Whether the source renders Jsonnet entries, its file rule being the jsonnet backend's.

        Told by :data:`~otto.labs.sources.JSONNET_FILE_RULE`, the rule a
        source's facts carry, never by a file's name.
        """
        from ..labs.sources import JSONNET_FILE_RULE

        return self.state is not None and self.state.file_rule() == JSONNET_FILE_RULE


def lab_file_groups(root: Path) -> list[SourceFiles]:
    """Every lab file the project's file-backed ``[[lab.sources]]`` name, ONE GROUP PER SOURCE.

    THE single reader of a project's host-data declaration inside ``otto init``:
    detection and validation both go through it (via :func:`lab_files`), so
    the doctor can never disagree with the runtime — or with itself — about
    which files hold this project's hosts. Checks the entries with the SAME
    :func:`otto.labs.sources.compile_lab_sources` ``Project.parse_settings``
    uses, prepares each one whose backend is registered, then asks each
    file-backed source for its files, by the source's own rule
    (:meth:`~otto.labs.sources.LabSourceState.lab_files`: for a json source,
    a directory entry contributes its ``lab.json``, a ``.json`` entry IS the
    file, a glob contributes every match). A source whose backend is not registered yet is left to
    :func:`deferred_lab_sources`. Each group carries its source
    (:class:`SourceFiles`), so a reader can tell a ``jsonnet`` source's
    entries (:attr:`SourceFiles.is_jsonnet`) from hand-written files.

    The grouping is load-bearing for the duplicate rules, which are per SOURCE:
    two files of ONE source declaring the same lab is a typo, the same
    declaration in two SOURCES is the documented override seam (spec §2.4).
    Callers that only need "which files exist" flatten it through
    :func:`lab_files`.

    Falls back to the conventional ``lab_data/lab.json`` only when there is no
    readable ``settings.toml`` at all — init must work on a project it has not
    scaffolded yet. Settings that parse but declare no ``[lab]`` table declare
    no host data, so they yield no files. A ``[lab]`` table whose sources do
    not check or prepare raises that ``ValueError``: the doctor reports it
    once, under the lab area.
    """
    from ..labs.sources import JSON_FILE_RULE

    states = lab_source_states(root)
    if states is None:
        return [SourceFiles(state=None, files=(root / "lab_data" / JSON_FILE_RULE.directory_file,))]
    return file_groups(states)


def file_groups(states: "list[LabSourceState]") -> list[SourceFiles]:
    """Group the files of each known, file-backed source among *states*, in order.

    The rule :func:`lab_file_groups` applies, for a caller that already holds
    the prepared states (:func:`lab_source_states`) and must not prepare again.
    """
    return [
        SourceFiles(state=state, files=tuple(state.lab_files()))
        for state in states
        if state.is_known() and state.is_file_backed()
    ]


def deferred_lab_sources(root: Path) -> list[str]:
    """Describe every source whose backend is not registered before init, in order.

    ``otto init`` runs no init module, so such a source cannot be checked
    here; otto checks it when it prepares the source, after init. Raises
    what :func:`lab_file_groups` raises.
    """
    return deferred_sources(lab_source_states(root) or [])


def deferred_sources(states: "list[LabSourceState]") -> list[str]:
    """Describe each source among *states* whose backend is not registered, in order."""
    return [
        f"{state.pending.label} (backend {state.pending.backend!r})"
        for state in states
        if not state.is_known()
    ]


def lab_files(root: Path) -> list[Path]:
    """Every lab file this project's json sources name, flattened in source order.

    The "does this project have host data, and where" view, for detection and for
    any caller that does not care which source a file came from. See
    :func:`lab_file_groups` for the per-source view the duplicate rules need,
    and for the ``ValueError`` both raise when the lab sources do not prepare.
    """
    return [lab_file for group in lab_file_groups(root) for lab_file in group.files]


def instruction_libs(root: Path) -> list[Path]:
    """Return the directories init modules are looked up in, anchored to *root*.

    The settings' ``libs``, else the conventional ``pylib`` when there is no
    readable settings file.
    """
    paths = settings_paths(root)
    return paths["libs"] if paths is not None else [root / "pylib"]


def _is_module_name(name: str) -> bool:
    """Return True for a dotted name of identifiers.

    Anything else could not be imported, and joined onto a path piece by
    piece (``"../x"`` splits into ``["", "", "/x"]``) it could land outside
    the project.
    """
    return all(part.isidentifier() for part in name.split("."))


def _first_declared_module(root: Path) -> str | None:
    """Return the first declared init module, when it is a module name at all.

    A first entry that is not one is the settings area's problem to report;
    the scaffold then behaves as if none were declared.
    """
    declared = declared_init(root) or []
    return declared[0] if declared and _is_module_name(declared[0]) else None


def tests_init_module(root: Path, config: InitConfig) -> str:
    """The init module the example tests import ``ProjectOptions`` and ``SuiteOptions`` from.

    The first declared init module — it is imported at startup and is the one
    a found instructions area holds — else the module the scaffold writes.
    """
    return _first_declared_module(root) or config.init_module


def kmodcov_entries(root: Path) -> "list[DeclaredEntry]":
    """Every dev-tools entry of kind ``kmodcov`` the project declares, as the loader builds it.

    One read, as :meth:`~otto.config.project.Project.load_declared_files`
    takes the lists: the settings compiled by the loader's own compile
    (:func:`~otto.config.project.compile_settings`), whose
    ``[[dev_tools]]`` entries a ``.otto/dev_tools.jsonnet`` / ``.json`` file
    replaces when the settings locate one, read by the loader's own reader
    (:meth:`~otto.config.declared_lists.DeclaredCheck.read`). ``[]`` when
    there is no readable settings file — mirrors
    :func:`~otto.init.settings_file.settings_data` — or the settings or the
    list do not load, which the settings area reports
    (:func:`~otto.config.project.validate_settings`).
    """
    data = settings_data(root)
    if data is None:
        return []
    from ..config.declared_lists import declared_check
    from ..config.project import compile_settings
    from ..errors import is_containable

    try:
        compiled = compile_settings(data, root.absolute())
        tools = compiled.declared_dev_tools
        if "dev_tools" in compiled.declared_sources:
            check = declared_check(root, data)
            tools = [] if check is None else check.read("dev_tools")
    except BaseException as e:  # the settings area reports why
        if not is_containable(e):
            raise
        return []
    return [entry for entry in tools if entry.kind == "kmodcov"]


def _detect_settings(root: Path) -> bool:
    return settings_path(root).is_file()


def _detect_schemas(root: Path) -> bool:
    return next((root / ".otto" / "schemas").glob("*.schema.json"), None) is not None


def _detect_lab(root: Path) -> bool:
    """Report a lab file present — or lab sources that do not compile.

    A broken declaration counts as present so the scaffolder never writes
    lab files beside it; the doctor reads the lab area as blocked.
    """
    try:
        return any(lab_file.is_file() for lab_file in lab_files(root))
    except ValueError:
        return True


TEMPLATE_TEST_FILE = "test_example.py"
"""The file name of the example tests ``otto init`` scaffolds into a test directory."""
TEMPLATE_TEST_CLASS = "TestExample"
"""The example test class that file defines, and that ``init``'s next steps suggest."""
TEMPLATE_TEST_FUNCTION = "test_example_function"
"""The example test function that file defines, and that ``init``'s next steps suggest."""


def tests_dirs(root: Path) -> list[Path]:
    """Return the project's test directories: the configured ones, else ``root/tests``.

    The one place that decides them: area detection, the doctor's tests check
    and :func:`template_tests_present` all read it.
    """
    paths = settings_paths(root)
    return paths["tests"] if paths is not None else [root / "tests"]


def template_tests_present(root: Path) -> bool:
    """Report whether a test directory holds the file ``init`` scaffolds, names intact.

    True when a :data:`TEMPLATE_TEST_FILE` there defines, at top level, a class
    :data:`TEMPLATE_TEST_CLASS` and a function :data:`TEMPLATE_TEST_FUNCTION`.
    Read leniently without importing: an unreadable or unparsable file, a
    renamed definition, or a name only in a comment or string counts as absent.
    """
    import ast

    for tests_dir in tests_dirs(root):
        example = tests_dir / TEMPLATE_TEST_FILE
        try:
            tree = ast.parse(example.read_bytes(), filename=str(example))
        except (SyntaxError, ValueError, OSError):
            continue
        classes = {n.name for n in tree.body if isinstance(n, ast.ClassDef)}
        functions = {
            n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        if TEMPLATE_TEST_CLASS in classes and TEMPLATE_TEST_FUNCTION in functions:
            return True
    return False


def scaffolded_smoke(root: Path, option_prefix: str) -> str | None:
    """Return the sample instruction *root*'s init modules register, else ``None``.

    ``<option_prefix>-smoke``, the one the scaffold writes now, else
    ``smoke``, the one a 0.20.0 scaffold wrote. *option_prefix* is the
    scaffold's own (:attr:`~otto.init.config.InitConfig.option_prefix`),
    given by the caller; an empty one asks for ``smoke`` alone. Read as
    :func:`template_tests_present` reads the tests, without importing: each
    declared init module that resolves is parsed, and an ``instruction``
    decorator call on a top-level function names an instruction (its string
    argument or ``name=``, else the function's name with ``_`` turned into
    ``-``). An unreadable or unparsable module registers nothing here.
    """
    import ast

    from ..config.project import find_init_module

    libs = instruction_libs(root)
    names: set[str] = set()
    for module in declared_init(root) or []:
        spec = find_init_module(module, libs) if _is_module_name(module) else None
        if spec is None:
            continue
        path = _module_path(spec)
        try:
            tree = ast.parse(path.read_bytes(), filename=str(path))
        except (SyntaxError, ValueError, OSError):
            continue
        names |= _instruction_names(tree)
    wanted = [f"{option_prefix}-smoke"] if option_prefix else []
    return next((name for name in [*wanted, "smoke"] if name in names), None)


def _instruction_names(tree: "ast.Module") -> set[str]:
    """Return the names the top-level ``@instruction(...)`` functions of *tree* register."""
    import ast

    found: set[str] = set()
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for deco in node.decorator_list:
            if not isinstance(deco, ast.Call):
                continue
            callee = deco.func
            called = (
                callee.id
                if isinstance(callee, ast.Name)
                else callee.attr
                if isinstance(callee, ast.Attribute)
                else None
            )
            if called != "instruction":
                continue
            given = [*deco.args[:1], *(k.value for k in deco.keywords if k.arg == "name")]
            named = [g.value for g in given if isinstance(g, ast.Constant)]
            text = [n for n in named if isinstance(n, str)]
            found.add(text[0] if text else node.name.replace("_", "-"))
    return found


def _detect_tests(root: Path) -> bool:
    return any(next(d.glob("test_*.py"), None) is not None for d in tests_dirs(root))


def _detect_instructions(root: Path) -> bool:
    """Report the area present when ``init`` is declared and at least one entry resolves."""
    from ..config.project import find_init_module

    modules = declared_init(root) or []
    libs = instruction_libs(root)
    return any(find_init_module(module, libs) is not None for module in modules)


def _detect_kmodcov(root: Path) -> bool:
    return bool(kmodcov_entries(root)) or library_present(root / DEFAULT_KMODCOV_DIR)


def _detect_embedded_gcov(root: Path) -> bool:
    """Report the patch present under :data:`~otto.init.area_dirs.DEFAULT_EMBEDDED_GCOV_DIR`.

    No settings key names the patch directory, so a copy under a custom
    ``--embedded-gcov-dir`` is not detected.
    """
    return patch_present(root / DEFAULT_EMBEDDED_GCOV_DIR)


_DETECT: dict[str, Callable[[Path], bool]] = {
    "settings": _detect_settings,
    "schemas": _detect_schemas,
    "lab": _detect_lab,
    "tests": _detect_tests,
    "instructions": _detect_instructions,
    "kmodcov": _detect_kmodcov,
    "embedded-gcov": _detect_embedded_gcov,
}

AREA_NAMES: list[str] = list(_DETECT)
"""Every area, in the order the doctor reports and the scaffolder writes them."""


def detect_areas(*, root: Path) -> list[str]:
    """Return the areas present in *root*, in :data:`AREA_NAMES` order."""
    return [name for name, detect in _DETECT.items() if detect(root)]


@dataclasses.dataclass(frozen=True)
class AreaWrite:
    """What scaffolding one area wrote, and what it needs to tell the user."""

    writes: list[FileWrite]
    notices: list[str] = dataclasses.field(default_factory=list)


_VSCODE_SETTINGS_KEPT = (
    "existing .vscode/settings.json left untouched — for the schema associations see "
    "https://otto-sh.readthedocs.io/en/stable/cli/schema/editors.html#vs-code"
)


_INLINE_TABLES_KEPT = (
    "existing .otto/settings.toml left untouched — its live [inventory] and [creds] "
    "tables still point at lab_data/inventory.json and creds.json, which --inline-hosts "
    "does not write; comment out or delete both tables so the doctor stops looking for them"
)


def _commented(block: str) -> str:
    """*block* with every TOML line commented the template's way (#key), prose and blanks kept."""
    return "".join(
        line if not line.strip() or line.startswith("#") else "#" + line
        for line in block.splitlines(keepends=True)
    )


def lab_source_reference(name: str) -> str:
    """Return the ``[[lab.sources]]`` entry that references user lab source *name*."""
    return f"[[lab.sources]]\nkey = {json.dumps(name)}\n"


def lab_sources_block(lab_source: LabSourceArg | None) -> str:
    """Return the settings' ``[[lab.sources]]`` block: the example source, or a reference.

    With *lab_source* the reference stands alone, and the example source is
    shown commented out, to add when the project has lab data of its own.
    """
    if lab_source is None:
        return PROJECT_LAB_SOURCE_TEMPLATE
    return LAB_SOURCE_REFERENCE_TEMPLATE.format(
        name=lab_source.name,
        reference=lab_source_reference(lab_source.name),
        project_source=_commented(PROJECT_LAB_SOURCE_TEMPLATE),
    )


def _scaffold_settings(config: InitConfig, areas: list[str]) -> AreaWrite:
    """Write the settings template, plus the commented block of each coverage area in the run.

    With ``config.inline_hosts`` the ``[inventory]`` and ``[creds]`` tables are
    written commented out: the inline lab names no inventory or creds file.
    With ``config.lab_source`` the settings reference that user lab source
    alone (see :func:`lab_sources_block`), the same tables are commented out,
    and no ``lab_data`` directory is made.
    """
    # Both lab layouts other than the default name no inventory or creds file.
    no_example_files = config.inline_hosts or config.lab_source is not None
    tables = (
        _commented(INVENTORY_TABLES_TEMPLATE) if no_example_files else INVENTORY_TABLES_TEMPLATE
    )
    text = SETTINGS_TEMPLATE.format(
        name=config.name,
        version=config.version,
        init_module=config.init_module,
        lab_sources=lab_sources_block(config.lab_source),
        inventory_tables=tables,
        example_host_id=EXAMPLE_HOST_ID,
    )
    if "kmodcov" in areas:
        text += KMODCOV_DEV_TOOL_TEMPLATE.format(kmodcov_dir=config.kmodcov_dir)
    if "embedded-gcov" in areas:
        text += EMBEDDED_GCOV_SETTINGS_TEMPLATE.format(embedded_gcov_dir=config.embedded_gcov_dir)
    write = write_file(settings_path(config.root), text, "user")
    # Pre-wired paths must exist so later areas (and bootstrap) never trip
    # over a missing conventional directory.
    for directory in ("tests", "pylib") if config.lab_source else ("lab_data", "tests", "pylib"):
        (config.root / directory).mkdir(exist_ok=True)
    return AreaWrite([write])


def _scaffold_schemas(config: InitConfig, areas: list[str]) -> AreaWrite:  # noqa: ARG001 — uniform signature
    """Write the editor schemas (otto-owned, orphans pruned), then the ``.vscode`` wiring.

    VS Code settings are JSONC (comments, trailing commas): merging risks
    corrupting a user file, so an existing ``settings.json`` is kept and the
    notice points at the docs that carry the associations. The snippets file
    is generated from the live models and auto-loaded by VS Code, so it is
    otto's to refresh.
    """
    from ..models.jsonschema import write_schemas
    from ..models.snippets import build_snippets

    out = config.root / ".otto" / "schemas"
    before = set(out.glob("*.schema.json")) if out.is_dir() else set()
    result = write_schemas(out)
    writes = [FileWrite(p, "refreshed" if p in before else "created") for p in result.written]
    writes += [FileWrite(p, "pruned") for p in result.pruned]
    vscode = config.root / ".vscode"
    wiring = write_file(vscode / "settings.json", VSCODE_SETTINGS_TEMPLATE, "user")
    writes.append(wiring)
    writes.append(write_file(vscode / "extensions.json", VSCODE_EXTENSIONS_TEMPLATE, "user"))
    snippets = json.dumps(build_snippets(), indent=2) + "\n"
    writes.append(write_file(vscode / "otto.code-snippets", snippets, "otto"))
    notices = [_VSCODE_SETTINGS_KEPT] if wiring.outcome == "kept" else []
    return AreaWrite(writes, notices)


def _scaffold_lab(config: InitConfig, areas: list[str]) -> AreaWrite:  # noqa: ARG001 — uniform signature
    """Write the lab area: three files by key (spec 2026-09-06 §8.1), or one inline lab.json.

    ``creds.json`` is 0o600; with ``config.inline_hosts`` there is no inventory
    or creds file, and ``lab.json`` itself carries the creds, so it is 0o600.
    """
    lab_dir = config.root / "lab_data"
    inline = config.inline_hosts
    lab = INLINE_LAB_JSON_TEMPLATE if inline else LAB_JSON_TEMPLATE
    # The inline lab.json carries creds: 0o600, through the same write_file(mode=)
    # the creds.json write below uses.
    writes = [
        write_file(
            lab_dir / "lab.json",
            json.dumps(lab, indent=4) + "\n",
            "user",
            mode=0o600 if inline else None,
        )
    ]
    if not inline:
        writes += [
            write_file(
                lab_dir / "inventory.json",
                json.dumps(INVENTORY_JSON_TEMPLATE, indent=4) + "\n",
                "user",
            ),
            write_file(
                lab_dir / "creds.json",
                json.dumps(CREDS_JSON_TEMPLATE, indent=4) + "\n",
                "user",
                mode=0o600,
            ),
        ]
    readme = INLINE_LAB_README_TEMPLATE if inline else LAB_README_TEMPLATE
    writes.append(write_file(lab_dir / "README.md", readme, "user"))
    # The settings area runs first, so a settings file written this run already
    # carries the tables commented; live ones here are a kept user file's.
    data = settings_data(config.root) or {}
    if inline and ("inventory" in data or "creds" in data):
        return AreaWrite(writes, [_INLINE_TABLES_KEPT])
    return AreaWrite(writes)


def _scaffold_tests(config: InitConfig, areas: list[str]) -> AreaWrite:  # noqa: ARG001 — uniform signature
    """Write the example tests; they import their options classes from :func:`tests_init_module`.

    Their fields carry :attr:`~otto.init.config.InitConfig.field_prefix`, as the
    scaffolded init module's do.
    """
    tests_dir = config.root / "tests"
    example = TEST_EXAMPLE_TEMPLATE.format(
        init_module=tests_init_module(config.root, config),
        option_prefix=config.option_prefix,
        field_prefix=config.field_prefix,
    )
    return AreaWrite(
        [
            write_file(tests_dir / TEMPLATE_TEST_FILE, example, "user"),
            write_file(tests_dir / "conftest.py", CONFTEST_TEMPLATE, "user"),
        ]
    )


def _scaffold_instructions(config: InitConfig, areas: list[str]) -> AreaWrite:  # noqa: ARG001 — uniform signature
    """Write the init module the settings declare, else ``config.init_module``.

    Either goes under the first ``libs`` directory (``pylib`` when the
    settings name none), a dotted name as nested packages. A declared module
    that already resolves is the user's: nothing is written, and its file is
    reported ``kept`` — a package written beside ``foo.py`` would shadow it.
    A dotted declared module whose parent is a namespace package spread over
    several ``libs`` becomes a regular package in the first one.

    A module the settings do not declare would never be imported, so the
    notice says which lines to set — ``libs`` too, when the settings name
    none, or the doctor would not find the module under ``pylib``.
    """
    from ..config.project import find_init_module

    root = config.root
    declared = _first_declared_module(root)
    libs = instruction_libs(root)
    if declared is not None:
        spec = find_init_module(declared, libs)
        if spec is not None:
            return AreaWrite([FileWrite(_module_path(spec), "kept")])
    module = declared or config.init_module
    base = libs[0] if libs else root / "pylib"
    parts = module.split(".")
    # A dotted name's parents are written as plain packages so it imports.
    writes = [
        write_file(base.joinpath(*parts[:depth], "__init__.py"), "", "user")
        for depth in range(1, len(parts))
    ]
    writes.append(
        write_file(
            base.joinpath(*parts, "__init__.py"),
            INSTRUCTIONS_TEMPLATE.format(
                name=config.name,
                option_prefix=config.option_prefix,
                field_prefix=config.field_prefix,
            ),
            "user",
        )
    )
    notices = []
    if declared is None and settings_path(root).is_file():
        lines = f'init = ["{module}"]' + ("" if libs else ' and libs = ["pylib"]')
        notices.append(
            f"{module} is not in the settings' init list, so otto will not import it: "
            f"set {lines} in .otto/settings.toml"
        )
    return AreaWrite(writes, notices)


def _module_path(spec: ModuleSpec) -> Path:
    """Return the file (or a namespace package's first directory) *spec* imports from."""
    if spec.origin is not None and spec.has_location:
        return Path(spec.origin)
    return Path(next(iter(spec.submodule_search_locations or []), spec.name))


def library_present(directory: Path) -> bool:
    """Return True when *directory* holds the vendored otto_kmodcov library (its header)."""
    return (directory / "kmodcov.h").is_file()


def patch_present(directory: Path) -> bool:
    """Return True when *directory* holds any of the shipped embedded-gcov patch files."""
    from ..coverage.embedded_gcov.library import check_patch

    return check_patch(directory).state != "absent"


def _text_declares(root: Path, pattern: str) -> bool:
    """Return True when a line of the settings file matches *pattern*.

    Decoded leniently: a settings file that is not UTF-8 is the settings
    area's problem to report, never a scaffold traceback.
    """
    text = settings_path(root).read_bytes().decode(errors="replace")
    return re.search(pattern, text, re.MULTILINE) is not None


_KMODCOV_KIND_LINE = r"""^\s*#?\s*kind\s*[=:]\s*["']kmodcov["']"""
"""A settings line naming the kmodcov kind, commented or not: the TOML key (``kind = "kmodcov"``,
which an earlier otto's appended block holds) or the Jsonnet one of today's block
(``#     kind: 'kmodcov',``)."""


def _kmodcov_wired(root: Path) -> bool:
    """Return True when the project declares a kmodcov entry or its settings carry the block."""
    return bool(kmodcov_entries(root)) or _text_declares(root, _KMODCOV_KIND_LINE)


def _embedded_gcov_wired(root: Path) -> bool:
    """Return True when the settings declare ``[coverage.embedded]``, commented or not.

    The text fallback also covers a settings file that does not parse, where
    the parsed table is unavailable.
    """
    data = settings_data(root)
    coverage = data.get("coverage") if data is not None else None
    if isinstance(coverage, dict) and "embedded" in coverage:
        return True
    return _text_declares(root, r"^\s*#?\s*\[coverage\.embedded\]")


def _scaffold_vendored_area(
    config: InitConfig,
    *,
    vendored: Path,
    shipped: list[Path],
    export: Callable[[Path], object],
    starter: dict[str, str],
    block: str,
    wired: Callable[[Path], bool],
) -> AreaWrite:
    """Scaffold one vendored area: export (otto-owned), starter (user-owned), settings block.

    *export* writes the area's files into *vendored*; each of *shipped* is
    listed ``created`` or ``refreshed`` by whether it was there before. The
    *starter* files (name to text) go to ``<vendored>-consumer/`` and are
    never edited once written. When ``settings.toml`` exists and *wired* says
    it holds no declaration of the area (commented or not), *block* is
    appended to it (:func:`~otto.init.write_policy.append_block`), the one edit
    ``init`` makes to a user-owned file, so a second run appends nothing. A
    symlinked settings file is never written through: the notice says what to
    paste.
    """
    existed = {path: path.exists() for path in shipped}
    export(vendored)
    writes = [FileWrite(path, "refreshed" if existed[path] else "created") for path in shipped]
    consumer = vendored.parent / f"{vendored.name}-consumer"
    writes.extend(write_file(consumer / name, text, "user") for name, text in starter.items())
    settings = settings_path(config.root)
    if settings.is_file() and not wired(config.root):
        appended = append_block(settings, block)
        writes.append(appended)
        if appended.outcome == "kept":
            paste = f"add this comment block to .otto/settings.toml:\n{block.strip()}"
            return AreaWrite(writes, [paste])
    return AreaWrite(writes)


def _scaffold_kmodcov(config: InitConfig, areas: list[str]) -> AreaWrite:  # noqa: ARG001 — uniform signature
    """Export the library (otto-owned, refreshed whole), then the consumer starter (user-owned)."""
    from ..kmodcov.library import SHIPPED_FILES, VERSION_HEADER, export_tree

    vendored = config.kmodcov_path
    return _scaffold_vendored_area(
        config,
        vendored=vendored,
        shipped=[vendored / name for name in (*SHIPPED_FILES, VERSION_HEADER)],
        export=export_tree,
        starter={
            "kmodcov_begin.c": '#include "kmodcov.h"\nKMODCOV_SENTINEL_BEGIN;\n',
            "kmodcov_end.c": '#include "kmodcov.h"\nKMODCOV_SENTINEL_END;\n',
            "Kbuild.example": KMODCOV_STARTER_KBUILD_TEMPLATE.format(
                kmodcov_dir_name=vendored.name
            ),
            "README.md": KMODCOV_STARTER_README_TEMPLATE.format(kmodcov_dir=config.kmodcov_dir),
        },
        block=KMODCOV_DEV_TOOL_TEMPLATE.format(kmodcov_dir=config.kmodcov_dir),
        wired=_kmodcov_wired,
    )


def _scaffold_embedded_gcov(config: InitConfig, areas: list[str]) -> AreaWrite:  # noqa: ARG001 — uniform signature
    """Export the patch (otto-owned, refreshed whole), then the consumer starter (user-owned).

    The starter is a copy of the shipped ``cov_entry.c`` (ASCII with LF, so
    the text round trip is byte for byte).
    """
    from ..coverage.embedded_gcov.library import (
        LIBRARY_DIR,
        SHIPPED_FILES,
        STARTER_FILES,
        export_patch,
    )

    vendored = config.embedded_gcov_path
    starter = {
        Path(name).name: (LIBRARY_DIR / name).read_text(encoding="utf-8") for name in STARTER_FILES
    }
    starter["README.md"] = EMBEDDED_GCOV_STARTER_README_TEMPLATE.format(
        embedded_gcov_dir=config.embedded_gcov_dir
    )
    return _scaffold_vendored_area(
        config,
        vendored=vendored,
        shipped=[vendored / name for name in SHIPPED_FILES],
        export=export_patch,
        starter=starter,
        block=EMBEDDED_GCOV_SETTINGS_TEMPLATE.format(embedded_gcov_dir=config.embedded_gcov_dir),
        wired=_embedded_gcov_wired,
    )


_SCAFFOLD: dict[str, Callable[[InitConfig, list[str]], AreaWrite]] = {
    "settings": _scaffold_settings,
    "schemas": _scaffold_schemas,
    "lab": _scaffold_lab,
    "tests": _scaffold_tests,
    "instructions": _scaffold_instructions,
    "kmodcov": _scaffold_kmodcov,
    "embedded-gcov": _scaffold_embedded_gcov,
}


def scaffold_area(name: str, config: InitConfig, areas: list[str]) -> AreaWrite:
    """Scaffold area *name*; *areas* is everything this call writes (settings reads it)."""
    return _SCAFFOLD[name](config, areas)
