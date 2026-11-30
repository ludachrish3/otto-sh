"""otto init prompt/flag semantics."""

import json
import os
from pathlib import Path

from otto.cli.init import init_command
from otto.init.templates import EXAMPLE_PROBE_COMMAND
from tests._fixtures.dispatch import DispatchRunner

# init_command is a plain async function loader: DispatchRunner's dispatch
# seam wraps it in a single-command Typer named "init", which flattens to a
# bare leaf (Typer 0.26 single-command behavior) — no "init" subcommand token
# is expected on the invoked argv — and the leaf-invoke wrapper bridges the
# async body through run_command, exactly like a real `otto init` dispatch.
runner = DispatchRunner()


def _invoke(args, **kwargs):
    return runner.invoke(init_command, args, spec_name="init", **kwargs)


def test_interactive_prompts_per_missing_area(tmp_path: Path) -> None:
    # name, version, then y/n per area: settings=y, schemas=y, lab=y, tests=n, instructions=n
    result = _invoke(["--path", str(tmp_path)], input="widget\n0.1.0\ny\ny\ny\nn\nn\n")
    assert result.exit_code == 0, result.output
    assert (tmp_path / ".otto" / "settings.toml").is_file()
    assert (tmp_path / ".otto" / "schemas" / "settings.schema.json").is_file()
    assert (tmp_path / "lab_data" / "lab.json").is_file()
    assert not (tmp_path / "tests" / "test_example.py").exists()


def test_all_flag_scaffolds_everything_without_prompts(tmp_path: Path) -> None:
    result = _invoke(["--all", "--name", "widget", "--path", str(tmp_path)])
    assert result.exit_code == 0, result.output
    for artifact in (
        ".otto/settings.toml",
        ".otto/schemas/settings.schema.json",
        ".otto/schemas/lab.schema.json",
        "lab_data/lab.json",
        "lab_data/inventory.json",
        "lab_data/creds.json",
        "lab_data/README.md",
        "tests/test_example.py",
        "tests/conftest.py",
        "pylib/widget_instructions/__init__.py",
        ".vscode/settings.json",
        ".vscode/extensions.json",
    ):
        assert (tmp_path / artifact).exists(), artifact
    assert sorted(p.name for p in (tmp_path / "pylib").iterdir()) == ["widget_instructions"]


def test_area_flag_pulls_in_missing_settings_with_note(tmp_path: Path) -> None:
    result = _invoke(["--lab", "--name", "widget", "--path", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert (tmp_path / ".otto" / "settings.toml").is_file()
    assert (tmp_path / "lab_data" / "lab.json").is_file()
    assert not (tmp_path / "tests" / "test_example.py").exists()
    assert "project marker" in result.output


def test_tests_pull_in_the_init_module_that_registers_their_options(tmp_path: Path) -> None:
    """``--tests`` alone also scaffolds the instructions module, with a note.

    The example tests import ``ProjectOptions`` from the init module, which
    declares and registers it, so a tests-only project would fail at run time.
    """
    result = _invoke(["--tests", "--name", "widget", "--path", str(tmp_path)])
    assert result.exit_code == 0, result.output
    init_module = tmp_path / "pylib" / "widget_instructions" / "__init__.py"
    assert "@otto.options(verbs=otto.EVERY_VERB)" in init_module.read_text()
    assert "instructions area is a prerequisite" in result.output


def test_the_tests_area_interactively_scaffolds_instructions_without_asking(
    tmp_path: Path,
) -> None:
    # name, version, then y/n per area: settings=y, schemas=n, lab=n, tests=y — and
    # no prompt for instructions: the tests need it, so it is not offered.
    result = _invoke(["--path", str(tmp_path)], input="widget\n0.1.0\ny\nn\nn\ny\n")
    assert result.exit_code == 0, result.output
    assert (tmp_path / "tests" / "test_example.py").is_file()
    assert (tmp_path / "pylib" / "widget_instructions" / "__init__.py").is_file()
    assert "Scaffold the instructions area?" not in result.output


def test_tests_beside_an_existing_instructions_area_name_the_registration(tmp_path: Path) -> None:
    """The instructions area is there already: otto does not read it, and says what it needs."""
    _invoke(["--all", "--name", "widget", "--path", str(tmp_path)])
    for scaffolded in (tmp_path / "tests").iterdir():
        scaffolded.unlink()

    result = _invoke(["--tests", "--name", "widget", "--path", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert (tmp_path / "tests" / "test_example.py").is_file()
    assert "import ProjectOptions and SuiteOptions from widget_instructions" in result.output
    assert "ProjectOptions.widget_message" in result.output
    assert "SuiteOptions.widget_note" in result.output
    assert "prerequisite" not in result.output


def test_tests_beside_an_init_module_of_another_name_import_from_it(tmp_path: Path) -> None:
    """The example tests import ``ProjectOptions`` from the project's real init module.

    ``init = ["foo"]`` already exists, so the instructions area is found and
    not scaffolded: the tests must import from ``foo``, and the note must name
    ``foo`` and what to add to it, never a module the project does not have.
    """
    from tests._fixtures.project_scaffold import make_project

    make_project(
        tmp_path,
        name="widget",
        tests=["tests"],
        extra='libs = ["pylib"]\ninit = ["foo"]',
        files={"pylib/foo/__init__.py": ""},
    )

    result = _invoke(["--tests", "--path", str(tmp_path)])

    assert result.exit_code == 0, result.output
    test_src = (tmp_path / "tests" / "test_example.py").read_text()
    assert "from foo import ProjectOptions, SuiteOptions" in test_src
    assert "widget_instructions" not in test_src
    assert "import ProjectOptions and SuiteOptions from foo" in result.output
    assert "ProjectOptions.widget_message" in result.output
    assert "SuiteOptions.widget_note" in result.output
    assert "widget_instructions" not in result.output
    assert not (tmp_path / "pylib" / "widget_instructions").exists()


def test_all_scaffolds_instructions_without_the_prerequisite_note(tmp_path: Path) -> None:
    result = _invoke(["--all", "--name", "widget", "--path", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "prerequisite" not in result.output


def test_existing_area_is_never_rewritten(tmp_path: Path) -> None:
    _invoke(["--all", "--name", "widget", "--path", str(tmp_path)])
    settings = tmp_path / ".otto" / "settings.toml"
    before = settings.read_text() + "# user edit\n"
    settings.write_text(  # scaffold-exempt: user-edit of a scaffolded file IS the subject
        before
    )
    result = _invoke(["--all", "--name", "other", "--path", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert settings.read_text() == before


def test_later_area_uses_existing_settings_name(tmp_path: Path) -> None:
    # scaffold settings (+ everything) under an explicit name that differs from the dir
    _invoke(["--all", "--name", "widget", "--path", str(tmp_path)])
    import shutil

    shutil.rmtree(tmp_path / "pylib")
    result = _invoke(["--instructions", "--path", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "pylib" / "widget_instructions" / "__init__.py").exists()
    assert not (tmp_path / "pylib" / f"{tmp_path.name}_instructions").exists()


def test_epilogue_prints_next_steps(tmp_path: Path) -> None:
    result = _invoke(["--all", "--name", "widget", "--path", str(tmp_path)])
    assert f"export OTTOPATH={tmp_path.resolve()}" in result.output
    assert "otto --install-completion" in result.output
    # Installing the completion script does not activate it in the current
    # shell; the panel has to say so (see test_init_banner.py).
    assert "source ~/.bash_completions/otto.sh" in result.output
    assert "otto test --list-tests" in result.output
    # These need a lab to run; the printed lines must name it (like
    # `otto --lab example_lab --list-hosts`) or they fail as printed with
    # "Missing option '--lab'".
    assert EXAMPLE_PROBE_COMMAND in result.output
    assert "otto --lab example_lab test TestExample" in result.output
    assert "otto --lab example_lab test test_example_function" in result.output
    assert "otto --lab example_lab run widget-smoke" in result.output


def test_epilogue_skips_project_roots_when_already_set(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OTTOPATH", str(tmp_path))
    result = _invoke(["--all", "--name", "widget", "--path", str(tmp_path)])
    assert "export OTTOPATH" not in result.output
    # Not vacuous: the block itself was printed.
    assert "source ~/.bash_completions/otto.sh" in result.output


def test_second_run_is_pure_report(tmp_path: Path) -> None:
    _invoke(["--all", "--name", "widget", "--path", str(tmp_path)])
    hosts = tmp_path / "lab_data" / "lab.json"
    mtime = hosts.stat().st_mtime_ns
    result = _invoke(["--all", "--path", str(tmp_path)])
    assert result.exit_code == 0
    assert hosts.stat().st_mtime_ns == mtime
    assert "scaffolded" not in result.output  # nothing new was written


def test_epilogue_skips_project_roots_when_pathsep_separated(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OTTOPATH", f"/somewhere/else{os.pathsep}{tmp_path}")
    result = _invoke(["--all", "--name", "widget", "--path", str(tmp_path)])
    assert "export OTTOPATH" not in result.output
    # Not vacuous: the block itself was printed.
    assert "source ~/.bash_completions/otto.sh" in result.output


def test_epilogue_keeps_project_roots_when_comma_separated(tmp_path: Path, monkeypatch) -> None:
    """A comma does not separate: ``/somewhere/else,<root>`` is one path, not the project."""
    monkeypatch.setenv("OTTOPATH", f"/somewhere/else,{tmp_path}")
    result = _invoke(["--all", "--name", "widget", "--path", str(tmp_path)])
    assert f"export OTTOPATH={tmp_path.resolve()}" in result.output


def test_epilogue_keeps_project_roots_when_the_entry_has_a_leading_space(
    tmp_path: Path, monkeypatch
) -> None:
    """The loader reads ``<sep> <root>`` as ``" <root>"``, a path that does not exist."""
    monkeypatch.setenv("OTTOPATH", f"/somewhere/else{os.pathsep} {tmp_path}")
    result = _invoke(["--all", "--name", "widget", "--path", str(tmp_path)])
    assert f"export OTTOPATH={tmp_path.resolve()}" in result.output


def test_schemas_flag_refreshes_stale_files(tmp_path: Path) -> None:
    result = _invoke(["--all", "--name", "widget", "--path", str(tmp_path)])
    assert result.exit_code == 0, result.output
    lab_schema = tmp_path / ".otto" / "schemas" / "lab.schema.json"
    lab_schema.write_text("{}")  # simulate stale/tampered
    result = _invoke(["--schemas", "--path", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert json.loads(lab_schema.read_text()).get("title") == "otto lab.json"


def test_every_prompt_comes_before_any_write(tmp_path: Path, monkeypatch) -> None:
    import typer

    seen: list[list[str]] = []
    real_confirm, real_prompt = typer.confirm, typer.prompt

    def spy(real):
        def wrapped(*args, **kwargs):
            seen.append(sorted(p.name for p in tmp_path.iterdir()))
            return real(*args, **kwargs)

        return wrapped

    monkeypatch.setattr(typer, "confirm", spy(real_confirm))
    monkeypatch.setattr(typer, "prompt", spy(real_prompt))
    # One spare answer: a leaf that writes before asking changes what it asks
    # (instructions stops being a prerequisite once it exists), and the spare
    # keeps that run alive to reach the listing assertion.
    result = _invoke(["--path", str(tmp_path)], input="widget\n0.1.0\ny\ny\ny\ny\ny\n")
    assert result.exit_code == 0, result.output
    assert seen
    assert all(listing == [] for listing in seen), seen
    assert (tmp_path / ".otto" / "settings.toml").is_file()


def test_declining_every_area_writes_nothing_and_still_reports(tmp_path: Path) -> None:
    result = _invoke(["--path", str(tmp_path)], input="widget\n0.1.0\nn\nn\nn\nn\nn\n")
    assert result.exit_code == 0, result.output
    assert list(tmp_path.iterdir()) == []
    assert "project marker" not in result.output
    assert "— scaffolding it" not in result.output
    assert "otto init —" in result.output
    assert "Next steps" in result.output


def test_settings_is_pulled_in_when_declined_but_another_area_is_chosen(tmp_path: Path) -> None:
    result = _invoke(["--path", str(tmp_path)], input="widget\n0.1.0\nn\nn\ny\nn\nn\n")
    assert result.exit_code == 0, result.output
    assert (tmp_path / ".otto" / "settings.toml").is_file()
    assert "project marker" in result.output


def test_schemas_flag_works_in_a_project_whose_name_gives_no_prefix(tmp_path: Path) -> None:
    """0.20.0 refreshed a ``---`` project's schemas; an empty prefix refuses prefixed areas only."""
    from tests._fixtures.project_scaffold import make_project

    make_project(tmp_path, name="---")
    result = _invoke(["--schemas", "--path", str(tmp_path)])
    assert "letter or digit" not in result.output, result.output
    assert (tmp_path / ".otto" / "schemas" / "settings.schema.json").is_file()
    refused = _invoke(["--instructions", "--path", str(tmp_path)])
    assert refused.exit_code == 2, refused.output
    assert "--name" in refused.output
    assert "'---' has no letter or digit" in refused.output
    assert not (tmp_path / "pylib").exists()
