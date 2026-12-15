"""The declared-products page's worked example renders what the page says, and lists as shown.

``docs/configuration/declared-products-tools.md`` literalincludes the project
``docs/examples/templating/boards/``: a ``.otto/products.jsonnet`` that imports
a board table from ``.otto/lib/boards.libsonnet`` and writes one firmware entry
per image and build, the line card in slot 1 first. The page shows what
``otto --field --list-products`` prints for its two labs, and what a default
(``--debug``) run lists for the real one, from the files under
``docs/examples/templating/output/boards/``. Each listing test copies the
project to a scratch directory and runs the command through the root app over
the copy, as the templating example's tests do.
"""

import re
from pathlib import Path

import pytest

from tests._fixtures.declared_lists import example_list
from tests._fixtures.example_project import copy_project, invoke_app
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.templating import conftest as _templating

# The templating conftest's fixtures: the binding proof every templated test
# file carries, and a private OTTO_HOME.
jsonnet_binding_under_test = _templating.jsonnet_binding_under_test
otto_home = _templating.otto_home

EXAMPLE = CHECKOUT_ROOT / "docs" / "examples" / "templating" / "boards"
OUTPUT = CHECKOUT_ROOT / "docs" / "examples" / "templating" / "output" / "boards"
WIDTH = "128"
"""Wide enough that the listing's artifact column never folds."""


@pytest.fixture
def boards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, otto_home: Path) -> Path:
    """A scratch copy of the worked example, as ``boards/``, listed at :data:`WIDTH`."""
    root = copy_project(EXAMPLE, "boards", tmp_path, monkeypatch)
    monkeypatch.setenv("COLUMNS", WIDTH)
    return root


def test_the_list_renders_one_entry_per_image_and_build_the_special_slot_first() -> None:
    entries = example_list(EXAMPLE, "products")
    assert len(entries) == 9  # three images by three builds
    assert entries[0] == {
        "name": "firmware",
        "kind": "shell",
        "variant": "debug",
        "artifact": "build/debug/lc-primary-4.1.3.bin",
        "match": {"board": "lc", "slot": 1},
    }
    assert entries[-1] == {
        "name": "firmware",
        "kind": "shell",
        "variant": "field",
        "artifact": "build/sealed/ctl-4.2.0.bin",
        "match": {"board": "ctl", "is_virtual": False},
    }


def _listing(lab: str, variant: str) -> str:
    """Return what ``otto --lab LAB --VARIANT --list-products`` prints, as the page shows it."""
    result = invoke_app("--lab", lab, f"--{variant}", "--list-products")
    assert result.exit_code == 0, result.output
    return "\n".join(line.rstrip() for line in result.output.splitlines()).strip("\n")


def _shown(name: str) -> str:
    return (OUTPUT / name).read_text(encoding="utf-8").strip("\n")


@pytest.mark.parametrize("lab", ["shelf", "sim"])
def test_a_field_run_lists_each_labs_builds_as_the_page_shows(boards: Path, lab: str) -> None:
    assert _listing(lab, "field") == _shown(f"{lab}-field.txt")


def test_a_default_run_lists_the_debug_build_on_every_board_as_the_page_shows(
    boards: Path,
) -> None:
    listing = _listing("shelf", "debug")
    assert listing == _shown("shelf-debug.txt")
    rows = [line for line in listing.splitlines() if line.startswith("│ firmware")]
    assert len(rows) == 3  # one per board of the shelf
    assert all("│ debug " in row and "build/debug/" in row for row in rows)


def test_the_page_includes_every_file_of_the_project_and_every_output() -> None:
    """A reader builds the example from the page alone, so the page shows every file but two:
    the settings, which hold nothing the list relies on but the lab source, and the lab
    itself (``lab_data/lab.jsonnet``), which the page describes in prose (a shelf of real
    boards and the same shelf as virtual machines)."""
    page = (CHECKOUT_ROOT / "docs" / "configuration" / "declared-products-tools.md").read_text()
    included = set(
        re.findall(r"^```\{literalinclude\} \.\./examples/templating/(\S+)$", page, re.MULTILINE)
    )
    root = EXAMPLE.parent
    shown = {
        path.relative_to(root).as_posix()
        for directory in (EXAMPLE, OUTPUT)
        for path in directory.rglob("*")
        if path.is_file() and path.name not in ("settings.toml", "lab.jsonnet")
    }
    assert included == shown
