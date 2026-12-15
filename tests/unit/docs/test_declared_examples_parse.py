"""Every shipped example project's declared entries load as otto reads them, so no page teaches
a shape otto refuses: each list file through the loader's own read (``read_list``, by the
doctor's :func:`~otto.config.declared_lists.declared_check`), each ``[[products]]`` /
``[[dev_tools]]`` array entry under the reserved-key rule, and each whole settings file as
settings load does. The examples teach the list files, so none of them keeps an array; the
test project ``tests/project_hier`` still does, and covers the array path here."""

from pathlib import Path
from typing import get_args

import pytest
import tomli

from otto.config.declared_lists import declared_check
from otto.config.project import compile_settings
from otto.config.scope import Seam, default_candidates
from otto.models.base import load_toml_settings
from otto.models.settings import DeclaredEntrySpec
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.templating import conftest as _templating

# The templating conftest's fixtures: the binding proof every templated test file
# carries, and a private OTTO_HOME for the render cache a .jsonnet read writes.
jsonnet_binding_under_test = _templating.jsonnet_binding_under_test
otto_home = _templating.otto_home

EXAMPLES = sorted((CHECKOUT_ROOT / "docs" / "examples").glob("**/.otto/settings.toml"))
PROJECTS = [*(p.parent.parent for p in EXAMPLES), CHECKOUT_ROOT / "tests" / "project_hier"]
LISTED = [
    project
    for project in PROJECTS
    if any(
        path.is_file() for seam in get_args(Seam) for path in default_candidates(project, seam=seam)
    )
]
"""The projects with a default list file, ``.jsonnet`` or ``.json``."""


def _name(project: Path) -> str:
    return str(project.relative_to(CHECKOUT_ROOT))


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: _name(p.parent.parent))
def test_no_example_teaches_the_deprecated_arrays(path: Path) -> None:
    data = tomli.loads(path.read_text())
    assert "products" not in data
    assert "dev_tools" not in data


@pytest.mark.parametrize("project", PROJECTS, ids=_name)
def test_array_entries_parse(project: Path) -> None:
    data = tomli.loads((project / ".otto" / "settings.toml").read_text())
    for raw in [*data.get("products", []), *data.get("dev_tools", [])]:
        DeclaredEntrySpec.model_validate(raw)


@pytest.mark.parametrize("project", LISTED, ids=_name)
def test_example_list_files_load(project: Path, otto_home: Path) -> None:
    """Each list file renders (or parses) and every entry validates, as the doctor reads it."""
    data = load_toml_settings((project / ".otto" / "settings.toml").read_text())
    check = declared_check(project, data)
    assert check is not None, "a list file exists, but the settings locate none"
    read = check.read_all()
    assert read
    assert all(read.values()), f"an empty list: {read}"


@pytest.mark.parametrize("project", PROJECTS, ids=_name)
def test_every_example_settings_file_validates(project: Path) -> None:
    """The whole file goes through the loader's own parse and compile, at its project root."""
    text = (project / ".otto" / "settings.toml").read_text()
    compile_settings(load_toml_settings(text), project)
