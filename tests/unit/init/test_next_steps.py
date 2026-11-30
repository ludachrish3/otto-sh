"""``otto.init.next_steps``: the Try-it commands are the library's answer; the CLI draws them."""

from pathlib import Path

import pytest

from otto.init.config import InitConfig
from otto.init.next_steps import probe_step_command, try_it_commands
from otto.init.scaffolder import scaffold
from otto.init.templates import EXAMPLE_HOST_ID, EXAMPLE_LAB_NAME, EXAMPLE_PROBE_COMMAND
from tests.unit.templating import conftest as _templating

# The binding proof every templated test file carries (tests/unit/templating/conftest.py).
jsonnet_binding_under_test = _templating.jsonnet_binding_under_test


def test_a_full_project_tries_the_example_lab_tests_and_instruction(tmp_path: Path) -> None:
    scaffold(
        InitConfig(tmp_path, "widget", "0.1.0"), areas=["settings", "lab", "tests", "instructions"]
    )
    assert try_it_commands(
        tmp_path,
        "third_party/otto_kmodcov",
        "third_party/embedded-gcov-patch",
        cwd=tmp_path,
        option_prefix="widget",
    ) == [
        "otto --lab example_lab --list-hosts",
        "otto test --list-tests",
        "otto --lab example_lab test TestExample",
        "otto --lab example_lab test test_example_function",
        "otto --lab example_lab run widget-smoke",
    ]


@pytest.mark.parametrize("inline_hosts", [False, True])
def test_inline_hosts_offers_the_same_commands_as_the_three_file_lab(
    tmp_path: Path, inline_hosts: bool
) -> None:
    scaffold(
        InitConfig(tmp_path, "widget", "0.1.0", inline_hosts=inline_hosts),
        areas=["settings", "lab", "tests", "instructions"],
    )
    assert try_it_commands(
        tmp_path,
        "third_party/otto_kmodcov",
        "third_party/embedded-gcov-patch",
        cwd=tmp_path,
        option_prefix="widget",
    ) == [
        "otto --lab example_lab --list-hosts",
        "otto test --list-tests",
        "otto --lab example_lab test TestExample",
        "otto --lab example_lab test test_example_function",
        "otto --lab example_lab run widget-smoke",
    ]


def test_next_steps_name_the_derived_smoke(tmp_path: Path) -> None:
    """The instruction offered is the scaffold's own, named with the project's prefix."""
    scaffold(
        InitConfig(tmp_path, "My_Proj 2.0", "0.1.0"),
        areas=["settings", "lab", "tests", "instructions"],
    )
    assert _tries(tmp_path, "my-proj-2-0")[-1] == "otto --lab example_lab run my-proj-2-0-smoke"


def _init_module(root: Path) -> Path:
    """The init module a ``widget`` scaffold wrote."""
    return root / "pylib" / "widget_instructions" / "__init__.py"


def test_a_0_20_0_scaffold_offers_its_own_smoke(tmp_path: Path) -> None:
    """A project scaffolded by 0.20.0 registers ``smoke``: that is offered, not ``widget-smoke``."""
    scaffold(
        InitConfig(tmp_path, "widget", "0.1.0"), areas=["settings", "lab", "tests", "instructions"]
    )
    _init_module(tmp_path).write_text(
        "from otto.instructions import instruction\n\n\n"
        "@instruction()\nasync def smoke() -> None:\n    pass\n"
    )
    assert _tries(tmp_path, "widget")[-1] == "otto --lab example_lab run smoke"


def test_no_sample_instruction_offers_none(tmp_path: Path) -> None:
    """An init module with neither instruction gets no ``run`` line, whatever its prefix."""
    scaffold(
        InitConfig(tmp_path, "widget", "0.1.0"), areas=["settings", "lab", "tests", "instructions"]
    )
    _init_module(tmp_path).write_text(
        "from otto.instructions import instruction\n\n\n"
        '@instruction("deploy")\nasync def widget_smoke() -> None:\n    pass\n'
    )
    assert not any(" run " in line for line in _tries(tmp_path, "widget"))


def test_the_prefix_offered_is_the_callers_not_the_settings_name(tmp_path: Path) -> None:
    """Settings name ``bar``; this run scaffolds with ``--name foo``: ``foo-smoke`` is offered."""
    from tests._fixtures.project_scaffold import make_project

    make_project(
        tmp_path,
        name="bar",
        extra=(
            'libs = ["pylib"]\ninit = ["bar_instructions"]\n\n'
            '[[lab.sources]]\nbackend = "json"\npaths = ["lab_data"]\n'
        ),
    )
    scaffold(InitConfig(tmp_path, "foo", "0.1.0"), areas=["lab", "instructions"])
    tried = _tries(tmp_path, "foo")
    assert tried[-1] == "otto --lab example_lab run foo-smoke"
    assert not any("bar-smoke" in line for line in tried)


def test_a_kmodcov_only_project_gets_only_the_library_check(tmp_path: Path) -> None:
    scaffold(InitConfig(tmp_path, "widget", "0.1.0"), areas=["kmodcov"])
    assert try_it_commands(
        tmp_path,
        "third_party/otto_kmodcov",
        "third_party/embedded-gcov-patch",
        cwd=tmp_path,
        option_prefix="widget",
    ) == ["otto cov kmodcov check third_party/otto_kmodcov"]


def test_the_library_path_is_absolute_when_the_cwd_is_elsewhere(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    scaffold(InitConfig(root, "widget", "0.1.0"), areas=["kmodcov"])
    elsewhere = tmp_path / "other"
    elsewhere.mkdir()
    assert try_it_commands(
        root,
        "third_party/otto_kmodcov",
        "third_party/embedded-gcov-patch",
        cwd=elsewhere,
        option_prefix="widget",
    ) == [f"otto cov kmodcov check {root / 'third_party' / 'otto_kmodcov'}"]


def test_an_empty_root_has_nothing_to_try(tmp_path: Path) -> None:
    assert (
        try_it_commands(
            tmp_path,
            "third_party/otto_kmodcov",
            "third_party/embedded-gcov-patch",
            cwd=tmp_path,
            option_prefix="widget",
        )
        == []
    )


def test_an_embedded_gcov_only_project_gets_only_the_patch_check(tmp_path: Path) -> None:
    scaffold(InitConfig(tmp_path, "widget", "0.1.0"), areas=["embedded-gcov"])
    assert try_it_commands(
        tmp_path,
        "third_party/otto_kmodcov",
        "third_party/embedded-gcov-patch",
        cwd=tmp_path,
        option_prefix="widget",
    ) == ["otto cov embedded-gcov check third_party/embedded-gcov-patch"]


def test_both_checks_are_offered_when_both_areas_are_present(tmp_path: Path) -> None:
    scaffold(InitConfig(tmp_path, "widget", "0.1.0"), areas=["kmodcov", "embedded-gcov"])
    assert try_it_commands(
        tmp_path,
        "third_party/otto_kmodcov",
        "third_party/embedded-gcov-patch",
        cwd=tmp_path,
        option_prefix="widget",
    ) == [
        "otto cov kmodcov check third_party/otto_kmodcov",
        "otto cov embedded-gcov check third_party/embedded-gcov-patch",
    ]


def test_the_patch_path_is_absolute_when_the_cwd_is_elsewhere(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    scaffold(InitConfig(root, "widget", "0.1.0"), areas=["embedded-gcov"])
    elsewhere = tmp_path / "other"
    elsewhere.mkdir()
    assert try_it_commands(
        root,
        "third_party/otto_kmodcov",
        "third_party/embedded-gcov-patch",
        cwd=elsewhere,
        option_prefix="widget",
    ) == [f"otto cov embedded-gcov check {root / 'third_party' / 'embedded-gcov-patch'}"]


def test_a_custom_embedded_gcov_dir_is_the_one_checked(tmp_path: Path) -> None:
    scaffold(
        InitConfig(tmp_path, "widget", "0.1.0", embedded_gcov_dir="vendor/egcov"),
        areas=["embedded-gcov"],
    )
    assert try_it_commands(
        tmp_path, "third_party/otto_kmodcov", "vendor/egcov", cwd=tmp_path, option_prefix="widget"
    ) == ["otto cov embedded-gcov check vendor/egcov"]


def _example_cmds(cmds: list[str]) -> list[str]:
    return [c for c in cmds if "TestExample" in c or "test_example_function" in c]


def _tries(root: Path, option_prefix: str = "") -> list[str]:
    return try_it_commands(
        root,
        "third_party/otto_kmodcov",
        "third_party/embedded-gcov-patch",
        cwd=root,
        option_prefix=option_prefix,
    )


def test_a_project_with_its_own_tests_is_not_told_to_run_template_names(tmp_path: Path) -> None:
    scaffold(InitConfig(tmp_path, "widget", "0.1.0"), areas=["settings", "lab"])
    (tmp_path / "tests").mkdir(exist_ok=True)
    (tmp_path / "tests" / "test_math.py").write_text("class TestMathops: ...\n")
    cmds = _tries(tmp_path)
    assert "otto test --list-tests" in cmds
    assert not _example_cmds(cmds)


def _unreadable(path: Path) -> None:
    path.unlink()
    path.mkdir()  # a directory named test_example.py: globbed, not readable


@pytest.mark.parametrize(
    "body",
    [
        "def test_other(): pass\n",
        "class TestExampleOld: ...\ndef test_example_function_old(): ...\n",
        "# class TestExample:\n# def test_example_function(): ...\n",
        "def TestExample(): ...\nclass test_example_function: ...\n",
        "class TestExample(:\n",
        None,
    ],
    ids=["edited", "renamed", "commented-out", "swapped-kinds", "invalid-syntax", "unreadable"],
)
def test_an_example_file_without_the_exact_template_names_is_not_suggested(
    tmp_path: Path, body: str | None
) -> None:
    scaffold(
        InitConfig(tmp_path, "widget", "0.1.0"), areas=["settings", "lab", "tests", "instructions"]
    )
    example = tmp_path / "tests" / "test_example.py"
    if body is None:
        _unreadable(example)
    else:
        example.write_text(body)
    cmds = _tries(tmp_path)
    assert "otto test --list-tests" in cmds
    assert not _example_cmds(cmds)


def test_the_probe_is_its_own_step_offered_only_when_the_lab_is_declared(tmp_path: Path) -> None:
    """A fresh scaffold's example host is a placeholder, so probing it is never a "Try it" command.

    The step names a literal ``<id>``: the quickstarts' ``example_lab`` has no
    ``example-device``, and the scaffold's own one is TEST-NET until edited.
    """
    labbed = tmp_path / "labbed"
    labbed.mkdir()
    scaffold(InitConfig(labbed, "widget", "0.1.0"), areas=["settings", "lab"])
    assert probe_step_command(labbed) == EXAMPLE_PROBE_COMMAND
    assert f"--lab {EXAMPLE_LAB_NAME} host <id> " in EXAMPLE_PROBE_COMMAND
    assert EXAMPLE_HOST_ID not in EXAMPLE_PROBE_COMMAND
    assert not [c for c in _tries(labbed) if "probe" in c]

    labless = tmp_path / "labless"
    labless.mkdir()
    scaffold(InitConfig(labless, "widget", "0.1.0"), areas=["settings", "tests"])
    assert probe_step_command(labless) is None


def test_next_steps_see_a_templated_example_lab(tmp_path: Path, monkeypatch) -> None:
    """A jsonnet source rendering ``example_lab`` counts through the CLI's view, and only then."""
    from otto.cli.init import _active_catalog
    from tests.unit.templating._doctor_project import catalog, sites_entry, templated

    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    entry = sites_entry().replace("'site-' + i.id.site", f"'{EXAMPLE_LAB_NAME}'")
    sut = templated(tmp_path / "proj", entry=entry)
    monkeypatch.setattr("otto.declared.get_projects", lambda: [sut])
    view = _active_catalog(sut.root)
    assert view is not None
    args = (sut.root, "third_party/otto_kmodcov", "third_party/embedded-gcov-patch")
    assert try_it_commands(*args, cwd=sut.root, view=view, option_prefix="widget") == [
        f"otto --lab {EXAMPLE_LAB_NAME} --list-hosts"
    ]
    assert probe_step_command(sut.root, view=view) == EXAMPLE_PROBE_COMMAND
    # Without the view, or outside the active projects, the entry declares nothing.
    assert try_it_commands(*args, cwd=sut.root, option_prefix="widget") == []
    assert probe_step_command(sut.root) is None
    other = templated(tmp_path / "other", name="other", entry=entry)
    elsewhere = catalog(other)
    assert try_it_commands(*args, cwd=sut.root, view=elsewhere, option_prefix="widget") == []
