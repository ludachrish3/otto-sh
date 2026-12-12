"""Every project that loads the bed lab loads it in an ``otto`` child process of its own.

The bed lab (``tests/_fixtures/lab_data/tech1``) names a frame and a login
proxy (``sudo-su-shell``, for the unix guests' ``mysql`` user) that only the
shared ``tests/custom_hosts`` package registers. This test process has them
registered by the root conftest, so an in-process load cannot show that a
project forgot the package: only a child process, which loads nothing but
the project's own ``init``, can. Each case runs ``otto --lab unix --show-lab``,
which builds the lab's hosts and contacts none.
"""

from pathlib import Path

import pytest

from tests._fixtures.labdata import tech1_lab_source
from tests._fixtures.paths import TESTS_ROOT
from tests._fixtures.project_scaffold import make_project
from tests._fixtures.tunnel_bed import cli_project_root
from tests.e2e._otto_subprocess import run_otto


def _projects_reading_the_bed_lab() -> list[Path]:
    """Every checked-in project whose settings name the bed lab's directory."""
    return sorted(
        settings.parent.parent
        for settings in TESTS_ROOT.glob("*/.otto/settings.toml")
        if '_fixtures/lab_data/tech1"' in settings.read_text()
    )


def _show_unix_lab(root: Path, tmp_path: Path):
    xdir = tmp_path / "xdir"
    xdir.mkdir(exist_ok=True)
    return run_otto(["--show-lab"], xdir=xdir, roots=root, lab="unix")


def test_the_checked_in_projects_reading_the_bed_lab_are_found():
    names = {root.name for root in _projects_reading_the_bed_lab()}
    expected = {"project1", "project3", "project5", "project_e2e", "project_ctr", "project_hier"}
    assert expected <= names


@pytest.mark.parametrize("root", _projects_reading_the_bed_lab(), ids=lambda root: root.name)
def test_a_checked_in_project_loads_the_bed_lab_in_a_child(root, tmp_path):
    result = _show_unix_lab(root, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_scaffold_marked_as_holding_the_bed_lab_loads_it_in_a_child(tmp_path):
    root = make_project(tmp_path / "sut", extra=tech1_lab_source(), custom_hosts=True)
    result = _show_unix_lab(root, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_scaffold_without_the_package_is_refused_naming_the_proxy(tmp_path):
    """The control: the child really does refuse the lab without the package.

    The scaffold refuses such a project itself, so the bed lab is written
    into its settings after it is made.
    """
    root = make_project(tmp_path / "sut")
    settings = root / ".otto" / "settings.toml"
    settings.write_text(  # scaffold-exempt: the project make_project refuses, on purpose
        settings.read_text() + "\n" + tech1_lab_source()
    )
    result = _show_unix_lab(root, tmp_path)
    assert result.returncode != 0
    assert "sudo-su-shell" in result.stdout + result.stderr


def test_the_tunnel_cli_scaffold_loads_the_bed_lab_in_a_child(tmp_path):
    result = _show_unix_lab(cli_project_root(tmp_path), tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_scaffold_cannot_take_the_package_twice(tmp_path):
    with pytest.raises(ValueError, match="custom_hosts=True writes libs and init"):
        make_project(tmp_path / "sut", extra='libs = ["pylib"]\n', custom_hosts=True)
