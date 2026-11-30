"""The commands ``otto init``'s Next steps panel offers to try, from what the project holds.

A pure read of the project root: lab files, detected areas, the vendored
kmodcov library and embedded-gcov patch. The CLI draws the answer
(:func:`otto.cli.init.next_steps_panel`).
"""

from pathlib import Path
from typing import TYPE_CHECKING

from .areas import (
    TEMPLATE_TEST_CLASS,
    TEMPLATE_TEST_FUNCTION,
    SourceFiles,
    detect_areas,
    lab_file_groups,
    library_present,
    patch_present,
    scaffolded_smoke,
    template_tests_present,
)
from .settings_file import settings_data
from .templates import EXAMPLE_LAB_NAME, EXAMPLE_PROBE_COMMAND

if TYPE_CHECKING:
    from ..inventory.view import InventoryView

PROBE_STEP_LEAD = (
    "Once `lab_data/lab.json` names your real hosts, probe each Unix host"
    " (BusyBox included) and paste the pin it prints into its entry:"
)
"""The prose that leads the panel's probe step, before :data:`EXAMPLE_PROBE_COMMAND`."""

USER_LAB_SOURCE_HINT = "Shared lab data? otto init --lab-source NAME=PATH"
"""The panel's one-line hint for a project that references no user lab source.

Its explanation and the rule it follows live in the ``otto init`` docs.
"""


def references_user_lab_source(root: Path) -> bool:
    """Return whether the settings of the project at *root* reference a user lab source.

    Asked of the loader's own compile (:func:`otto.config.project.compile_settings`)
    and its one test of a reference (:func:`otto.labs.sources.lab_source_references`).
    Settings that do not read or compile reference nothing here: reporting
    them is the doctor's job.
    """
    from ..config.project import compile_settings
    from ..labs.sources import lab_source_references

    data = settings_data(root)
    if data is None:
        return False
    try:
        declared = compile_settings(data, root).lab_sources
    except ValueError:  # pydantic's ValidationError included
        return False
    return bool(lab_source_references(declared))


def declares_lab(root: Path, name: str, *, view: "InventoryView | None" = None) -> bool:
    """Return whether a lab file of the project at *root* declares the lab *name*.

    Each hand-written file is read by the one lab-document reader
    (:func:`otto.labs.documents.read_lab_document`), leniently: a file the
    loader refuses declares nothing here; reporting it is the doctor's job.
    A file otto does not decode itself
    (:func:`otto.labs.documents.otto_decodes`) is skipped: its backend reads
    it.

    A ``jsonnet`` source's labs are known only from a render, which needs an
    operation's inventory view: with *view*, the active catalog *root* is a
    member of (:func:`~otto.init.doctor.catalog_membership`), the source
    declares *name* when ``otto --list-labs``' listing
    (:func:`~otto.labs.sources.lab_listing`) shows it available and declared
    by one of *root*'s jsonnet sources. Without one, or outside the
    catalog's projects, a jsonnet entry declares nothing, as any file the
    reader cannot read.
    """
    from ..labs import documents
    from ..labs.errors import LabRepositoryError

    try:
        groups = lab_file_groups(root)
    except ValueError:
        return False
    jsonnet = [group for group in groups if group.is_jsonnet]
    for lab_file in (f for group in groups if not group.is_jsonnet for f in group.files):
        if not documents.otto_decodes(lab_file):
            continue
        try:
            labs = documents.read_lab_document(lab_file).sections["labs"]
        except LabRepositoryError:
            continue
        if name in labs:
            return True
    return bool(jsonnet) and view is not None and _templated_declares(root, name, jsonnet, view)


def _templated_declares(
    root: Path, name: str, jsonnet: list[SourceFiles], view: "InventoryView"
) -> bool:
    """Return whether one of *jsonnet*, *root*'s jsonnet sources, declares *name* via *view*.

    The doctor's own read of them (:func:`~otto.init.doctor.templated_outcome`),
    the lab counting only when the listing shows it available.
    """
    from .doctor import templated_outcome

    statuses = templated_outcome(view, root=root, sources=jsonnet).statuses
    return any(status.name == name and status.available for status in statuses)


def _shown(path: Path, cwd: Path) -> Path:
    """Return *path* relative to *cwd* when it lies beneath it, else as given."""
    here = cwd.resolve()
    resolved = path.resolve()
    return resolved.relative_to(here) if resolved.is_relative_to(here) else path


def try_it_commands(
    root: Path,
    kmodcov_dir: str,
    embedded_gcov_dir: str,
    *,
    cwd: Path,
    view: "InventoryView | None" = None,
    option_prefix: str,
) -> list[str]:
    """Return the commands worth trying in *root*: only those whose lab, tests or library it has.

    ``otto init --kmodcov`` on an empty directory scaffolds settings and the
    library but no lab and no tests, so it is never told to run against an
    ``example_lab`` it does not have. The library check names *kmodcov_dir*, and
    the patch check *embedded_gcov_dir*, relative to *cwd* when it lies beneath
    it, else absolute. *view* is the active catalog, through which a
    templated example lab counts (:func:`declares_lab`). The instruction offered
    is the one the init module registers (:func:`~otto.init.areas.scaffolded_smoke`):
    the scaffold's ``<option_prefix>-smoke``, *option_prefix* being the
    caller's scaffold prefix (:attr:`~otto.init.config.InitConfig.option_prefix`),
    else a 0.20.0 scaffold's ``smoke``; with neither, no instruction is offered.
    """
    areas = detect_areas(root=root)
    lab = declares_lab(root, EXAMPLE_LAB_NAME, view=view)
    commands: list[str] = []
    if lab:
        commands.append(f"otto --lab {EXAMPLE_LAB_NAME} --list-hosts")
    if "tests" in areas:
        commands.append("otto test --list-tests")
        if lab and template_tests_present(root):
            commands.append(f"otto --lab {EXAMPLE_LAB_NAME} test {TEMPLATE_TEST_CLASS}")
            commands.append(f"otto --lab {EXAMPLE_LAB_NAME} test {TEMPLATE_TEST_FUNCTION}")
    smoke = scaffolded_smoke(root, option_prefix) if lab and "instructions" in areas else None
    if smoke is not None:
        commands.append(f"otto --lab {EXAMPLE_LAB_NAME} run {smoke}")
    library = root / kmodcov_dir
    if library_present(library):
        commands.append(f"otto cov kmodcov check {_shown(library, cwd)}")
    patch = root / embedded_gcov_dir
    if patch_present(patch):
        commands.append(f"otto cov embedded-gcov check {_shown(patch, cwd)}")
    return commands


def probe_step_command(root: Path, *, view: "InventoryView | None" = None) -> str | None:
    """Return the probe command for the panel's probe step, or ``None`` when *root* has no lab.

    The step is its own, after "Try it": those commands work on a fresh
    scaffold, and a probe of its placeholder host stalls until it gives up.
    *view* is as :func:`declares_lab` reads it.
    """
    return EXAMPLE_PROBE_COMMAND if declares_lab(root, EXAMPLE_LAB_NAME, view=view) else None
