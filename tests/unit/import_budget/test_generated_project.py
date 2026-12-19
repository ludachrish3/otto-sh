def test_realistic_project_is_shaped_like_a_real_one(tmp_path):
    import tomli

    from tests._fixtures.generated_project import generate_project
    from tests._fixtures.paths import BUDGET_PROJECT_LAB

    project = generate_project(tmp_path, files=4, dirs=2, realistic=True)
    top = (project / "tests" / "test_top0.py").read_text()
    assert "import pytest" in top
    assert "class TestTop0:" in top
    nested = next((project / "tests" / "sub0").glob("test_*.py")).read_text()
    assert "import pytest" not in nested  # nested files are walked and parsed, never executed
    init = (project / "pylib" / "genproject_instructions.py").read_text()
    assert "otto.monitor.parsers" in init
    assert "async def noop" in init
    settings = (project / ".otto" / "settings.toml").read_text()
    # A JSON lab source over the budget project's own lab, read in place, never a
    # render: the release delta generates this project under the previous
    # release's otto, and the file sits outside the fixture root (workspace).
    # Parsed, not searched: the lab path is absolute, and a checkout whose path
    # holds "jsonnet" would otherwise read as a jsonnet source.
    assert [source["backend"] for source in tomli.loads(settings)["lab"]["sources"]] == ["json"]
    assert f'paths = ["{BUDGET_PROJECT_LAB}"]' in settings
    assert not BUDGET_PROJECT_LAB.is_relative_to(tmp_path)


def test_generate_project_creates_requested_shape(tmp_path):
    from tests._fixtures.generated_project import generate_project

    project = generate_project(tmp_path, files=40, dirs=4, top_level=3)

    assert (project / ".otto" / "settings.toml").is_file()
    assert (project / "pylib" / "genproject_instructions.py").is_file()
    tests_dir = project / "tests"
    assert len(list(tests_dir.rglob("test_*.py"))) == 43
    assert len(list(tests_dir.glob("test_*.py"))) == 3
    assert len([d for d in tests_dir.iterdir() if d.is_dir()]) == 4
    assert sorted(p.name for p in tests_dir.glob("test_*.py")) == [
        "test_top0.py",
        "test_top1.py",
        "test_top2.py",
    ]


def test_ssh_lab_port_adds_a_closed_port_host(tmp_path):
    import json

    from tests._fixtures.generated_project import BUDGET_SSH_HOST, generate_project

    project = generate_project(tmp_path, files=2, dirs=1, realistic=True, ssh_lab_port=40123)
    lab = json.loads((project / "budget_lab" / "lab.json").read_text())
    [element] = lab["elements"]
    assert element["name"] == BUDGET_SSH_HOST == "budget-ssh"
    assert element["labs"] == ["unix"]
    [host] = element["hosts"]
    assert (host["ip"], host["ssh_options"]["port"]) == ("127.0.0.1", 40123)
    settings = (project / ".otto" / "settings.toml").read_text()
    assert settings.count("[[lab.sources]]") == 2
    assert str(project / "budget_lab") in settings


def test_the_realistic_init_imports_where_the_decorator_lives_beside_the_run_verb(
    tmp_path, monkeypatch
):
    """The release the import-budget delta compares with kept `instruction` in otto.cli.run.

    The tip's fixture measures both trees, so its init must import under either
    API. Every otto module the init names is stubbed: only the fallback is tested.
    """
    import runpy
    import sys
    import types

    from tests._fixtures.generated_project import generate_project

    project = generate_project(tmp_path, files=1, dirs=1, realistic=True)
    registered = []

    def instruction():
        def wrap(fn):
            registered.append(fn.__name__)
            return fn

        return wrap

    stubs = {
        "otto.instructions": {},
        "otto.cli.run": {"instruction": instruction},
        "otto.monitor.parsers": {"MetricParser": object},
        "otto.result": {"CommandResult": object},
        "otto.utils": {"Status": object},
    }
    for name, attrs in stubs.items():
        module = types.ModuleType(name)
        module.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, module)
    runpy.run_path(str(project / "pylib" / "genproject_instructions.py"))
    assert registered == ["noop", "with_option", "local_true"]
