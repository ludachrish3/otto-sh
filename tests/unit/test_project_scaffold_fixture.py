"""Behavior pins for tests/_fixtures/project_scaffold.py — against the migration's
load-bearing properties, not the implementation."""

import pytest
import tomli

from otto.config.project import Project
from tests._fixtures.paths import BED_LAB_DIR, CUSTOM_HOSTS_DIR
from tests._fixtures.project_scaffold import make_project


def test_scaffold_loads_through_the_product_reader(tmp_path):
    """The point of the builder: what it writes IS a valid otto project."""
    root = make_project(tmp_path / "sut", tests=["tests"])
    project = Project(root=root)
    assert project.settings["name"] == "sut"
    assert project.settings["version"] == "1.0.0"


def test_extra_toml_is_carried_verbatim(tmp_path):
    """Dependency tables etc. must arrive byte-for-byte — sites carry their
    exact TOML through `extra`, and a re-encoding renderer would change what
    the migrated tests feed the parser."""
    extra = '[dependencies]\nrequired = ["b >= 1"]\noptional = []\n'
    root = make_project(tmp_path / "a", name="a", extra=extra)
    text = (root / ".otto" / "settings.toml").read_text()
    assert extra.rstrip("\n") in text
    parsed = tomli.loads(text)
    assert parsed["dependencies"]["required"] == ["b >= 1"]
    assert parsed["name"] == "a"


def test_tests_list_renders_only_when_given(tmp_path):
    with_tests = (
        make_project(tmp_path / "w", tests=["tests", "more"]) / ".otto" / "settings.toml"
    ).read_text()
    assert tomli.loads(with_tests)["tests"] == ["tests", "more"]
    without = (make_project(tmp_path / "wo") / ".otto" / "settings.toml").read_text()
    assert "tests" not in tomli.loads(without)


def test_files_are_written_under_root_with_parents(tmp_path):
    root = make_project(
        tmp_path / "sut",
        files={"tests/test_a.py": "def test_ok():\n    assert True\n"},
    )
    assert (root / "tests" / "test_a.py").read_text().startswith("def test_ok")


def test_empty_tests_list_renders_an_empty_array(tmp_path):
    """tests=[] is the third case: distinct from None (no line) and from
    a populated list."""
    text = (make_project(tmp_path / "e", tests=[]) / ".otto" / "settings.toml").read_text()
    assert tomli.loads(text)["tests"] == []


def test_files_cannot_escape_the_root_or_clobber_settings(tmp_path):
    """files= is a convenience, not a bypass: a traversal out of the project or
    a rewrite of the settings the scaffold just wrote must fail loudly (the
    drift guard cannot see writes routed through the fixture)."""
    with pytest.raises(ValueError, match="escapes the project root"):
        make_project(tmp_path / "a", files={"../evil.txt": "x"})
    with pytest.raises(ValueError, match="must not overwrite the settings"):
        make_project(tmp_path / "b", files={".otto/settings.toml": "PWNED\n"})


def test_unescapable_name_or_version_fails_loudly(tmp_path):
    """A quote or backslash in name/version would silently corrupt the TOML
    (name="a\\b" parses to a control char) — refuse instead."""
    with pytest.raises(ValueError, match="needs TOML escaping"):
        make_project(tmp_path / "a", name='say "hi"')
    with pytest.raises(ValueError, match="needs TOML escaping"):
        make_project(tmp_path / "b", version="1.0\\0")


def test_touch_settings_writes_one_empty_fingerprint_file(tmp_path):
    from tests._fixtures.project_scaffold import touch_settings

    settings = touch_settings(tmp_path / "stub")
    assert settings.read_text() == ""
    assert settings == tmp_path / "stub" / ".otto" / "settings.toml"
    # Stand-ins are re-touched freely (MagicMock projects recreate at will).
    assert touch_settings(tmp_path / "stub").read_text() == ""


def test_existing_root_fails_loudly(tmp_path):
    """Two scaffolds into one root would silently overwrite the first —
    mkdir(parents=True) without exist_ok makes the collision loud."""
    make_project(tmp_path / "sut")
    with pytest.raises(FileExistsError):
        make_project(tmp_path / "sut")


@pytest.mark.parametrize(
    "path",
    [str(BED_LAB_DIR), "tests/_fixtures/lab_data/tech1", f"{BED_LAB_DIR}/lab.jsonnet"],
)
def test_a_project_reading_the_bed_lab_without_custom_hosts_is_refused(tmp_path, path):
    """The bed lab names a frame and a login proxy only ``custom_hosts`` registers.

    A project that reads it without the package has an ``otto`` child that
    refuses to load the lab, far from the call that left it out, so the
    scaffold refuses here instead.
    """
    extra = f'[[lab.sources]]\nbackend = "jsonnet"\npaths = ["{path}"]\n'
    with pytest.raises(ValueError, match="custom_hosts=True"):
        make_project(tmp_path / "sut", extra=extra)
    make_project(tmp_path / "with", extra=extra, custom_hosts=True)


def test_another_lab_beside_the_bed_lab_needs_no_custom_hosts(tmp_path):
    """Only the bed lab's own directory is refused, not a sibling whose name starts with it."""
    extra = f'paths = ["{BED_LAB_DIR}-inventory"]\n'
    make_project(tmp_path / "sut", extra=extra)


def test_a_project_listing_the_package_itself_may_read_the_bed_lab(tmp_path):
    """An extra whose own ``init`` names ``custom_hosts`` already loads what the lab needs."""
    extra = f'libs = ["{CUSTOM_HOSTS_DIR}"]\ninit = ["custom_hosts"]\n\npaths = ["{BED_LAB_DIR}"]\n'
    make_project(tmp_path / "sut", extra=extra)


def test_an_init_over_several_lines_naming_the_package_is_read_as_toml(tmp_path):
    """A multi-line ``init`` array in single quotes still lists the package, as otto reads it."""
    extra = (
        f"libs = ['{CUSTOM_HOSTS_DIR}']\ninit = [\n    'other',\n    'custom_hosts',\n]\n"
        f'\n[[lab.sources]]\nbackend = "jsonnet"\npaths = ["{BED_LAB_DIR}"]\n'
    )
    make_project(tmp_path / "sut", extra=extra)
