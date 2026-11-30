"""``InitConfig`` owns ``otto init``'s input rules; its refusals name a field, never a flag."""

from pathlib import Path

import pytest

from otto.errors import FieldError
from otto.init import InitConfig, InitInputError
from tests._fixtures.project_scaffold import make_project


def test_a_root_that_is_not_a_directory_is_refused_naming_root(tmp_path: Path) -> None:
    missing = tmp_path / "nope"
    with pytest.raises(InitInputError) as caught:
        InitConfig(missing, "widget", "0.1.0")
    assert caught.value.field == "root"
    assert str(missing) in str(caught.value)


@pytest.mark.parametrize("kmodcov_dir", ["/etc/kmodcov", "../escaped", ".", ""])
def test_a_kmodcov_dir_outside_or_onto_the_root_is_refused(
    tmp_path: Path, kmodcov_dir: str
) -> None:
    with pytest.raises(InitInputError) as caught:
        InitConfig(tmp_path, "widget", "0.1.0", kmodcov_dir=kmodcov_dir)
    assert caught.value.field == "kmodcov_dir"
    assert repr(kmodcov_dir) in str(caught.value)
    assert "--" not in str(caught.value)  # the library never spells a CLI flag


@pytest.mark.parametrize("kmodcov_dir", ["third_party/otto_kmodcov", "vendor/kmodcov/", "a/../b"])
def test_a_kmodcov_dir_strictly_inside_the_root_is_accepted(
    tmp_path: Path, kmodcov_dir: str
) -> None:
    cfg = InitConfig(tmp_path, "widget", "0.1.0", kmodcov_dir=kmodcov_dir)
    assert cfg.kmodcov_path == tmp_path / kmodcov_dir


@pytest.mark.parametrize("embedded_gcov_dir", ["/etc/egcov", "../escaped", ".", ""])
def test_an_embedded_gcov_dir_outside_or_onto_the_root_is_refused(
    tmp_path: Path, embedded_gcov_dir: str
) -> None:
    with pytest.raises(InitInputError) as caught:
        InitConfig(tmp_path, "widget", "0.1.0", embedded_gcov_dir=embedded_gcov_dir)
    assert caught.value.field == "embedded_gcov_dir"
    assert repr(embedded_gcov_dir) in str(caught.value)
    assert "--" not in str(caught.value)


@pytest.mark.parametrize("embedded_gcov_dir", ["third_party/embedded-gcov-patch", "vendor/egcov/"])
def test_an_embedded_gcov_dir_strictly_inside_the_root_is_accepted(
    tmp_path: Path, embedded_gcov_dir: str
) -> None:
    cfg = InitConfig(tmp_path, "widget", "0.1.0", embedded_gcov_dir=embedded_gcov_dir)
    assert cfg.embedded_gcov_path == tmp_path / embedded_gcov_dir


def test_init_input_error_is_a_field_error() -> None:
    assert issubclass(InitInputError, FieldError)


def test_for_project_defaults_the_name_to_the_settings_name(tmp_path: Path) -> None:
    make_project(tmp_path, name="acme", version="1.0.0")
    assert InitConfig.for_project(tmp_path).name == "acme"


def test_for_project_defaults_the_name_to_the_directory_without_settings(tmp_path: Path) -> None:
    project = tmp_path / "widget"
    project.mkdir()
    assert InitConfig.for_project(project).name == "widget"


def test_for_project_prefers_an_explicit_name_and_resolves_the_root(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    cfg = InitConfig.for_project(Path(), name="given", version="2.0.0")
    assert (cfg.root, cfg.name, cfg.version) == (tmp_path.resolve(), "given", "2.0.0")


def test_for_project_still_refuses_a_missing_root(tmp_path: Path) -> None:
    with pytest.raises(InitInputError) as caught:
        InitConfig.for_project(tmp_path / "nope")
    assert caught.value.field == "root"


@pytest.mark.parametrize(
    ("name", "option_prefix", "field_prefix"),
    [
        ("widget", "widget", "widget"),
        ("my-project 2.0", "my-project-2-0", "my_project_2_0"),
        ("My_Proj", "my-proj", "my_proj"),
        ("1x", "1x", "_1x"),
    ],
)
def test_the_prefix_is_the_project_name_normalised_as_otto_normalises_it(
    tmp_path: Path, name: str, option_prefix: str, field_prefix: str
) -> None:
    """The scaffold's flag and instruction prefix is otto's own project-name normalisation."""
    from otto.pre_lab_scope import normalize

    cfg = InitConfig(tmp_path, name, "0.1.0")
    assert (cfg.option_prefix, cfg.field_prefix) == (option_prefix, field_prefix)
    assert cfg.option_prefix == normalize(cfg.option_prefix)


@pytest.mark.parametrize("name", ["___", "-.-", "  ", "---"])
def test_a_name_with_no_letter_or_digit_still_makes_a_config(tmp_path: Path, name: str) -> None:
    """Such a name has an empty prefix, but it is refused only where a prefix is written.

    0.20.0 accepted it, and an existing project so named keeps every area
    that writes no prefixed name (``tests/unit/init/test_init_scaffold.py``).
    """
    assert InitConfig(tmp_path, name, "0.1.0").option_prefix == ""


@pytest.mark.parametrize("name", ["___", "-.-", "  "])
def test_a_name_with_no_letter_or_digit_is_refused_naming_name(tmp_path: Path, name: str) -> None:
    """Asked for its prefix, such a name refuses: each flag and instruction would begin ``-``."""
    with pytest.raises(InitInputError) as caught:
        InitConfig(tmp_path, name, "0.1.0").require_option_prefix()
    assert caught.value.field == "name"
    assert repr(name) in str(caught.value)
