"""``otto init --all`` produces a project that otto immediately accepts end-to-end.

Runs the real ``otto`` binary via the shared subprocess harness
(:mod:`tests.e2e._otto_subprocess`) against a freshly scaffolded project — no
mocking, no hand-authored fixture project. This is the durable proof that the
scaffolded settings.toml / lab.json / tests / instructions module are
all mutually consistent with what otto's bootstrap actually expects, closing
out narrative-only "it works" claims from earlier tasks.
"""

from pathlib import Path

import pytest

from otto import layout
from tests.e2e._otto_subprocess import run_otto

pytestmark = pytest.mark.hostless


def test_init_then_full_verification_flow(tmp_path: Path) -> None:
    """``otto init --all`` then every command its own "Next steps" panel suggests."""
    project = tmp_path / "widget"
    project.mkdir()
    xdir = tmp_path / "xdir"
    xdir.mkdir()

    # otto init is lab_free and project-free: it operates purely on --path, never
    # on OTTOPATH/get_projects, so no `lab=` / `roots=` is needed here.
    r = run_otto(["init", "--all", "--name", "widget", "--path", str(project)], xdir=xdir)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "settings.toml" not in r.stderr  # sanity: no accidental error path

    # Every subsequent command needs OTTOPATH pointing at the scaffolded
    # project (init itself needed none) and --lab (otto test / otto run are NOT
    # lab_free — see otto.cli.invoke.ensure_lab_context — even though the
    # scaffolded tests/instruction never touch a real host).
    r = run_otto(["test", "--list-tests"], xdir=xdir, roots=project, lab="example_lab")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "TestExample" in r.stdout, r.stdout + r.stderr

    r = run_otto(["lab", "show", "example_lab", "--depth", "1"], xdir=xdir, roots=project)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "example-device" in r.stdout, r.stdout + r.stderr

    # Hostless tests exercised via the project-root conftest.py fixture
    # (project_marker) — proves the scaffolded conftest is discovered, not just
    # present on disk.
    r = run_otto(["test", "TestExample"], xdir=xdir, roots=project, lab="example_lab")
    assert r.returncode == 0, r.stdout + r.stderr
    # The first run a new user sees must not open with pytest deprecation
    # blocks from otto's OWN fixtures (pytest 10 turns them into errors).
    assert "PytestRemovedIn10Warning" not in (r.stdout + r.stderr), r.stdout + r.stderr

    r = run_otto(["test", "test_example_function"], xdir=xdir, roots=project, lab="example_lab")
    assert r.returncode == 0, r.stdout + r.stderr

    # Closes the gap left by Task B2: the scaffolded pylib/<name>_instructions
    # module registers a `widget-smoke` instruction via @instruction() — assert it is
    # actually importable and runnable through `otto run`, not just present on
    # disk. `otto run` is not lab_free either, so --lab is required here too.
    r = run_otto(["run", "widget-smoke"], xdir=xdir, roots=project, lab="example_lab")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "hello from widget" in (r.stdout + r.stderr)

    # The project-wide ProjectOptions flag rides every command (the init module
    # registers it with otto.EVERY_VERB), and SuiteOptions' --widget-note only
    # otto test: an unknown flag would exit 2 at parse time, and the test
    # writes the message it read via ctx.options into its test_dir, under the
    # file name --widget-note gave, so both flags demonstrably reached the test.
    r = run_otto(
        ["test", "TestExample", "--widget-message", "hi-from-e2e", "--widget-note", "note.txt"],
        xdir=xdir,
        roots=project,
        lab="example_lab",
    )
    assert r.returncode == 0, r.stdout + r.stderr
    notes = sorted(
        layout.command_output_dir(xdir, "test").glob(
            "*/test_example/TestExample/test_expect_and_artifacts/note.txt"
        )
    )
    assert notes, sorted(
        p.relative_to(xdir) for p in layout.command_output_dir(xdir, "test").rglob("*.txt")
    )
    assert notes[-1].read_text() == "hi-from-e2e"

    r = run_otto(
        ["run", "widget-smoke", "--widget-message", "hi-from-e2e"],
        xdir=xdir,
        roots=project,
        lab="example_lab",
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "hi-from-e2e" in (r.stdout + r.stderr)

    r = run_otto(
        ["run", "widget-smoke", "--widget-loud"], xdir=xdir, roots=project, lab="example_lab"
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "HELLO FROM WIDGET" in (r.stdout + r.stderr)

    # SmokeOptions' --widget-times is this instruction's alone: the body reads it
    # with ctx.options and logs the message that many times.
    r = run_otto(
        ["run", "widget-smoke", "--widget-message", "twice-from-e2e", "--widget-times", "2"],
        xdir=xdir,
        roots=project,
        lab="example_lab",
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.count("twice-from-e2e") == 2, r.stdout + r.stderr

    # Second init run: everything detected, doctor green (exit 0) — including
    # schema freshness, since the same otto generated them moments ago.
    r = run_otto(["init", "--all", "--name", "widget", "--path", str(project)], xdir=xdir)
    assert r.returncode == 0, r.stdout + r.stderr

    # The scaffolded lab.json carries $schema and still loads (tolerance is
    # in the runtime loader, proven by `otto lab show` above; sanity-check disk).
    assert (project / ".otto" / "schemas" / "lab.schema.json").is_file()
    assert (project / ".vscode" / "settings.json").is_file()


@pytest.mark.parametrize("area", ["--tests", "--instructions"])
def test_a_single_area_scaffold_runs(tmp_path: Path, area: str) -> None:
    """Every ``otto init`` flag alone leaves a project whose sample runs.

    The example tests read ``ProjectOptions`` through ``ctx.options``, which only
    the instructions (init) module registers, so ``--tests`` scaffolds that
    module too. A run needs a lab, which neither area writes, so ``--lab`` is
    scaffolded afterwards as a separate step — it adds no code.
    """
    project = tmp_path / "widget"
    project.mkdir()
    xdir = tmp_path / "xdir"
    xdir.mkdir()

    r = run_otto(["init", area, "--name", "widget", "--path", str(project)], xdir=xdir)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (project / "pylib" / "widget_instructions" / "__init__.py").is_file()
    r = run_otto(["init", "--lab", "--path", str(project)], xdir=xdir)
    assert r.returncode == 0, r.stdout + r.stderr

    if area == "--tests":
        r = run_otto(
            ["test", "TestExample", "--widget-message", "tests-alone"],
            xdir=xdir,
            roots=project,
            lab="example_lab",
        )
        assert r.returncode == 0, r.stdout + r.stderr
        [note] = layout.command_output_dir(xdir, "test").glob(
            "*/test_example/TestExample/test_expect_and_artifacts/message.txt"
        )
        assert note.read_text() == "tests-alone"
    else:
        assert not (project / "tests" / "test_example.py").exists()
        r = run_otto(
            ["run", "widget-smoke", "--widget-message", "instructions-alone"],
            xdir=xdir,
            roots=project,
            lab="example_lab",
        )
        assert r.returncode == 0, r.stdout + r.stderr
        assert "instructions-alone" in (r.stdout + r.stderr)
