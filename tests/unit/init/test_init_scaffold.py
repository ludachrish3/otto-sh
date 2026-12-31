"""Each init area scaffolds artifacts that otto's real ingestion accepts.

Every test drives :func:`otto.init.scaffold` (and the selection functions
beside it) directly; how ``otto init`` prompts for and renders a run is
pinned in ``tests/unit/cli/``.
"""

import json
import re
from pathlib import Path

import pytest
from pydantic import SecretStr

from otto.init import (
    AREA_NAMES,
    FileWrite,
    InitConfig,
    InitInputError,
    ScaffoldReport,
    check_project,
    detect_areas,
    scaffold,
    scaffold_candidates,
    scaffold_prerequisites,
)
from otto.init.templates import EXAMPLE_HOST_ID
from tests._fixtures.paths import GOLDENS
from tests._fixtures.project_scaffold import make_project


def _scaffold(root: Path, *areas: str, name: str = "widget") -> ScaffoldReport:
    return scaffold(InitConfig(root, name, "0.1.0"), areas=list(areas))


def _paths(report: ScaffoldReport, outcome: str = "created") -> list[Path]:
    return [w.path for w in report.writes if w.outcome == outcome]


def test_area_order_is_settings_first() -> None:
    assert AREA_NAMES == [
        "settings",
        "schemas",
        "lab",
        "tests",
        "instructions",
        "kmodcov",
        "embedded-gcov",
    ]


def test_settings_scaffold_parses_via_settings_model(tmp_path: Path) -> None:
    created = _paths(_scaffold(tmp_path, "settings"))
    settings = tmp_path / ".otto" / "settings.toml"
    assert settings in created
    import tomli

    from otto.models.settings import SettingsModel

    data = tomli.loads(settings.read_text())
    # adapt: match how Project parses
    model = SettingsModel.model_validate(data)
    assert model.name == "widget"
    # conventional paths pre-wired so later area scaffolds never edit settings
    assert data["lab"]["sources"] == [{"backend": "json", "paths": ["lab_data"]}]
    assert data["tests"] == ["tests"]
    assert data["libs"] == ["pylib"]
    assert data["init"] == ["widget_instructions"]


def test_settings_scaffold_has_commented_monitor_tls_block(tmp_path: Path) -> None:
    """The commented example sections include a `[monitor]` sibling to `[docker]`.

    Pins the raw template text alongside the two TLS keys
    `MonitorSettingsSpec` accepts, so a user uncommenting the block gets a
    working starting point. Commented-out TOML uses the no-space `#key`
    convention, so the template drift test, which uncomments every line, also
    validates the block against the real model.
    """
    _scaffold(tmp_path, "settings")
    text = (tmp_path / ".otto" / "settings.toml").read_text()
    assert "#[monitor]" in text
    assert '#tls_cert = "~/.otto/tls/monitor-cert.pem"' in text
    assert '#tls_key = "~/.otto/tls/monitor-key.pem"' in text


def test_settings_scaffold_has_commented_dependencies_block(tmp_path: Path) -> None:
    """The commented example sections include a `[dependencies]` block.

    Pins the raw template text alongside the two keys `DependenciesSpec`
    accepts, so a user uncommenting the block gets a working starting point.
    Commented-out TOML uses the no-space `#key` convention, so the template
    drift test, which uncomments every line, also validates the block against
    the real model.
    """
    _scaffold(tmp_path, "settings")
    text = (tmp_path / ".otto" / "settings.toml").read_text()
    assert "#[dependencies]" in text
    assert '#required = ["other-project >= 1.0"]' in text
    assert '#optional = ["nice-to-have-project"]' in text


def test_lab_scaffold_writes_three_files_that_resolve_to_one_host(tmp_path: Path) -> None:
    """Spec 2026-09-06 §8.1: lab.json references; inventory.json/creds.json answer under one key."""
    from otto.host.factory import validate_host_dict
    from otto.host.specs import UnixHostSpec
    from otto.init.doctor import _inventory_for
    from otto.inventory import resolve_host_entry
    from otto.models.lab import ElementSpec

    _scaffold(tmp_path, "settings")
    created = _paths(_scaffold(tmp_path, "lab"))
    lab_dir = tmp_path / "lab_data"
    assert set(created) == {
        lab_dir / "lab.json",
        lab_dir / "inventory.json",
        lab_dir / "creds.json",
        lab_dir / "README.md",
    }
    data = json.loads((lab_dir / "lab.json").read_text())
    assert data["links"] == []
    assert data["labs"] == {"example_lab": {"resources": ["example-device"]}}
    element = ElementSpec.model_validate(data["elements"][0])
    assert element.name == "example-device"
    host = element.hosts[0]
    assert host["inventory"] == "device-01.lab.example"
    assert "ip" not in host  # comes from inventory.json
    assert "creds" not in host  # comes from creds.json
    inventory = _inventory_for(tmp_path)
    assert inventory is not None
    resolved = resolve_host_entry(host, inventory=inventory, element=element.to_element()).host_data
    validate_host_dict(host_data=resolved, element=element.to_element())
    spec = UnixHostSpec.model_validate(resolved)
    assert spec.ip == "192.0.2.1"
    assert [(c.login, c.password) for c in spec.creds] == [("admin", SecretStr("CHANGE_ME"))]
    assert data["$schema"] == "../.otto/schemas/lab.schema.json"
    assert json.loads((lab_dir / "inventory.json").read_text())["$schema"] == (
        "../.otto/schemas/inventory.schema.json"
    )
    assert json.loads((lab_dir / "creds.json").read_text())["$schema"] == (
        "../.otto/schemas/creds.schema.json"
    )


# ── --inline-hosts: one lab file, hosts inline (#787) ────────────────────────


def _inline_scaffold(root: Path, *areas: str) -> ScaffoldReport:
    return scaffold(InitConfig(root, "widget", "0.1.0", inline_hosts=True), areas=list(areas))


def test_inline_hosts_over_kept_live_tables_keeps_them_and_says_how_to_finish(
    tmp_path: Path,
) -> None:
    # An existing project's settings are the user's: kept, never commented in
    # place — but its live tables point at stubs this run did not write, so
    # the run says so instead of leaving the doctor to report them missing.
    _scaffold(tmp_path, "settings")
    settings = tmp_path / ".otto" / "settings.toml"
    before = settings.read_bytes()
    report = _inline_scaffold(tmp_path, "lab")
    assert settings.read_bytes() == before
    assert not (tmp_path / "lab_data" / "inventory.json").exists()
    assert not (tmp_path / "lab_data" / "creds.json").exists()
    (notice,) = [n for n in report.notices if "[inventory]" in n]
    assert "[creds]" in notice
    assert ".otto/settings.toml" in notice


def test_inline_hosts_with_fresh_settings_prints_no_tables_notice(tmp_path: Path) -> None:
    report = _inline_scaffold(tmp_path, "settings", "lab")
    assert not [n for n in report.notices if "[inventory]" in n]


def test_default_lab_area_still_writes_the_inventory_and_creds_stubs(tmp_path: Path) -> None:
    # A guard: the three-file area stays the default, and the settings render
    # is byte-identical around the {inventory_tables} placeholder (#787).
    import stat

    import tomli

    _scaffold(tmp_path, "settings", "lab")
    lab_dir = tmp_path / "lab_data"
    assert sorted(p.name for p in lab_dir.iterdir()) == [
        "README.md",
        "creds.json",
        "inventory.json",
        "lab.json",
    ]
    assert stat.S_IMODE((lab_dir / "creds.json").stat().st_mode) == 0o600
    text = (tmp_path / ".otto" / "settings.toml").read_text()
    data = tomli.loads(text)
    assert data["inventory"]["path"] == "lab_data/inventory.json"
    assert data["creds"]["path"] == "lab_data/creds.json"
    assert 'supplies = ["ip"]\n\n# [creds] is optional' in text
    assert 'path = "lab_data/creds.json"\n\n# A NetBox inventory' in text
    assert "\n\n\n" not in text


def test_inline_hosts_writes_one_lab_file_that_loads_with_no_inventory(tmp_path: Path) -> None:
    import stat

    import tomli

    from otto.init.templates import INLINE_LAB_README_TEMPLATE
    from otto.labs.loader import load_lab

    report = _inline_scaffold(tmp_path, "settings", "lab")
    lab_dir = tmp_path / "lab_data"
    assert {p for p in _paths(report) if p.parent == lab_dir} == {
        lab_dir / "lab.json",
        lab_dir / "README.md",
    }
    assert sorted(p.name for p in lab_dir.iterdir()) == ["README.md", "lab.json"]
    assert (lab_dir / "README.md").read_text() == INLINE_LAB_README_TEMPLATE
    assert not (lab_dir / "inventory.json").exists()
    assert not (lab_dir / "creds.json").exists()
    text = (tmp_path / ".otto" / "settings.toml").read_text()
    data = tomli.loads(text)
    assert "inventory" not in data
    assert "creds" not in data
    assert "#[inventory]" in text
    assert "#[creds]" in text
    assert stat.S_IMODE((lab_dir / "lab.json").stat().st_mode) == 0o600
    lab = load_lab("example_lab", search_paths=[lab_dir])  # inventory=None
    host = lab.hosts["example-device"]
    assert host.ip == "192.0.2.1"
    assert [c.login for c in host.creds] == ["admin"]
    assert host.inventory_ref.referenced is False


_SAME_MACHINE_ATTRS = ["ip", "os_type", "valid_terms", "valid_transfers"]
"""The machine facts both lab layouts must agree on (cf. the getting-started twin's _ATTRS)."""


def test_inline_and_referenced_scaffolds_describe_the_same_machine(tmp_path: Path) -> None:
    # One input, two entry points: the referenced host resolved through its
    # inventory, and the inline host validated straight from lab.json.
    from otto.host.specs import UnixHostSpec
    from otto.init.doctor import _inventory_for
    from otto.inventory import resolve_host_entry
    from otto.models.lab import ElementSpec

    referenced_root = tmp_path / "referenced"
    inline_root = tmp_path / "inline"
    referenced_root.mkdir()
    inline_root.mkdir()
    _scaffold(referenced_root, "settings", "lab")
    _inline_scaffold(inline_root, "settings", "lab")

    data = json.loads((referenced_root / "lab_data" / "lab.json").read_text())
    element = ElementSpec.model_validate(data["elements"][0])
    inventory = _inventory_for(referenced_root)
    assert inventory is not None
    resolved = resolve_host_entry(
        element.hosts[0], inventory=inventory, element=element.to_element()
    ).host_data
    referenced = UnixHostSpec.model_validate(resolved)

    inline_data = json.loads((inline_root / "lab_data" / "lab.json").read_text())
    inline = UnixHostSpec.model_validate(inline_data["elements"][0]["hosts"][0])

    def facts(spec: UnixHostSpec) -> dict:
        return {
            **{k: getattr(spec, k) for k in _SAME_MACHINE_ATTRS},
            "creds": [(c.login, c.password) for c in spec.creds],
        }

    assert facts(inline) == facts(referenced)


def test_inline_hosts_requests_the_lab_area_through_the_requested_rule(tmp_path: Path) -> None:
    assert scaffold_candidates(tmp_path, inline_hosts=True) == ["lab"]
    # Prerequisites stay scaffold's job.
    assert scaffold_prerequisites(root=tmp_path, areas=["lab"]) == ["settings", "instructions"]
    assert scaffold_candidates(tmp_path) == []  # the False default adds nothing
    assert scaffold_candidates(tmp_path, requested=["lab"], inline_hosts=True).count("lab") == 1
    # A present lab is skipped, as requested=["lab"] skips it: it is not refreshable.
    _scaffold(tmp_path, "settings", "lab")
    assert "lab" not in scaffold_candidates(tmp_path, inline_hosts=True)
    assert "lab" not in scaffold_candidates(tmp_path, requested=["lab"], inline_hosts=True)


def test_creds_json_is_written_owner_only_and_nothing_is_overwritten(tmp_path: Path) -> None:
    import stat

    _scaffold(tmp_path, "settings")
    _scaffold(tmp_path, "lab")
    creds = tmp_path / "lab_data" / "creds.json"
    assert stat.S_IMODE(creds.stat().st_mode) == 0o600
    creds.write_text('{"mine": []}')
    inventory = tmp_path / "lab_data" / "inventory.json"
    inventory.write_text("{}")
    (tmp_path / "lab_data" / "lab.json").unlink()  # area missing again → scaffold runs
    report = _scaffold(tmp_path, "lab")
    assert _paths(report) == [tmp_path / "lab_data" / "lab.json"]
    assert creds in _paths(report, "kept")
    assert inventory in _paths(report, "kept")
    assert creds.read_text() == '{"mine": []}'
    assert inventory.read_text() == "{}"


def test_tests_scaffold_is_plain_pytest(tmp_path: Path) -> None:
    """The scaffold models the shapes the docs teach: a plain class that reads
    the project's options through `ctx.options`, a module logger, a classmethod
    class fixture, a test that uses `expect` and `test_dir`, a plain function —
    and none of the removed spellings."""
    _scaffold(tmp_path, "tests")
    src = (tmp_path / "tests" / "test_example.py").read_text()
    assert "class TestExample:" in src
    assert "ctx.options(ProjectOptions).widget_message" in src
    assert "ctx.options(SuiteOptions).widget_note" in src
    assert "from widget_instructions import ProjectOptions, SuiteOptions" in src
    assert "from otto import OttoContext" in src
    assert "def banner(cls, ctx: OttoContext)" in src
    assert "self, ctx: OttoContext, expect, test_dir" in src
    assert not re.search(r"\bctx[,)]", src)
    assert "logger = logging.getLogger(__name__)" in src
    assert '@pytest.fixture(scope="class", autouse=True)\n    @classmethod' in src
    assert "def test_example_function" in src
    assert "expect(" in src
    assert "test_dir" in src
    for old in (
        "OttoSuite",
        "suite_options",
        "Options = ",
        "self.logger",
        "self.expect",
        "testDir",
        "register_suite",
        "ensure_installed",
        "of old",
    ):
        assert old not in src, old
    conftest = (tmp_path / "tests" / "conftest.py").read_text()
    assert '@pytest_asyncio.fixture(scope="class")' in conftest
    assert 'loop_scope="session"' not in conftest  # the session loop is the default
    # The narrower-pin rule, stated where it will be copied: one shared host
    # instance stays on the session loop, fixtures carry the tests' pin, and a
    # wider-scoped fixture pinned to the class loop is pytest-asyncio's
    # ScopeMismatch.
    assert '@pytest_asyncio.fixture(scope="class", loop_scope="class")' in conftest
    assert "one shared instance per host" in conftest
    assert "ScopeMismatch" in conftest
    assert "opens its own host" not in conftest


_SELECTING_HOSTS_URL = "https://otto-sh.readthedocs.io/en/stable/setup/selecting-hosts.html"


def _fleet_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if "all_hosts(" in line]


def _assert_example_lines(text: str, *lines: str) -> None:
    """Each pinned line opens a line of *text*: only the example block has them, not the prose."""
    own_lines = text.splitlines()
    for pinned in lines:
        assert any(line.startswith(pinned) for line in own_lines), pinned


def test_the_conftest_shows_the_fleet_beside_one_host(tmp_path: Path) -> None:
    """Both ways to reach hosts are taught, commented out like the placeholder lab."""
    _scaffold(tmp_path, "tests")
    conftest = (tmp_path / "tests" / "conftest.py").read_text()
    assert "get_host(" in conftest
    assert f'get_host("{EXAMPLE_HOST_ID}")' in conftest
    assert "all_hosts(" in conftest
    assert _SELECTING_HOSTS_URL in conftest
    assert all(line.strip().startswith("#") for line in _fleet_lines(conftest))
    _assert_example_lines(
        conftest,
        '# @pytest.fixture(scope="class")',
        "# def fleet():",
        "#     return list(all_hosts(filter=lambda h:",
    )


def test_the_init_module_shows_walking_the_fleet(tmp_path: Path) -> None:
    """The fleet walk is taught as a commented, decorated instruction beside the real one."""
    _scaffold(tmp_path, "instructions")
    src = (tmp_path / "pylib" / "widget_instructions" / "__init__.py").read_text()
    assert _fleet_lines(src)
    assert _SELECTING_HOSTS_URL in src
    assert all(line.strip().startswith("#") for line in _fleet_lines(src))
    _assert_example_lines(
        src,
        "# @instruction()",
        "# async def uptime_everywhere",
        "#     for host in [h for h in all_hosts() if",
    )


def test_instructions_scaffold_imports(tmp_path: Path) -> None:
    _scaffold(tmp_path, "instructions")
    assert (tmp_path / "pylib" / "widget_instructions" / "__init__.py").exists()


@pytest.mark.parametrize("area", AREA_NAMES)
def test_detect_flips_after_scaffold(tmp_path: Path, area: str) -> None:
    """Each area, scaffolded alone into an empty project, is detected afterwards."""
    assert area not in detect_areas(root=tmp_path)
    _scaffold(tmp_path, area)
    assert area in detect_areas(root=tmp_path)


def test_the_tests_scaffold_writes_no_options_module(tmp_path: Path) -> None:
    """The example tests import ``ProjectOptions`` from the init module; no other module has it."""
    _scaffold(tmp_path, "settings")
    created = _paths(_scaffold(tmp_path, "tests"))
    assert created == [tmp_path / "tests" / "test_example.py", tmp_path / "tests" / "conftest.py"]
    assert not (tmp_path / "pylib" / "widget_options.py").exists()


def _init_source(root: Path) -> str:
    """Scaffold the instructions area for ``widget`` into *root*; return its init module."""
    created = _paths(_scaffold(root, "instructions"))
    init_file = root / "pylib" / "widget_instructions" / "__init__.py"
    assert [p for p in created if p.is_relative_to(root / "pylib")] == [init_file]
    return init_file.read_text()


def _import_init_module(
    root: Path, monkeypatch: pytest.MonkeyPatch, module: str = "widget_instructions"
):
    """Import *root*'s scaffolded init *module* by path, as bootstrap would."""
    import importlib.util
    import sys

    init_file = root / "pylib" / module / "__init__.py"
    spec = importlib.util.spec_from_file_location(module, init_file)
    assert spec is not None
    assert spec.loader is not None
    loaded = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, module, loaded)
    spec.loader.exec_module(loaded)
    return loaded


def test_the_init_module_declares_the_four_kinds(tmp_path: Path) -> None:
    """One class per kind, each registered by its own decorator, and two prefixed instructions."""
    src = _init_source(tmp_path)
    assert not (tmp_path / "pylib" / "widget_options.py").exists()
    for line in [
        "@otto.options(verbs=otto.EVERY_VERB)\nclass ProjectOptions:",
        '@otto.options(verbs=["test"])\nclass SuiteOptions:',
        '@otto.options(verbs=["run"])\nclass RunOptions:',
        '@otto.options(verbs=["run widget-smoke"])\nclass SmokeOptions:',
        '@instruction("widget-smoke")',
        '@instruction("widget-wave")',
        "widget_message",
    ]:
        assert line in src, line
    assert "register_options" not in src
    assert "hello from widget" in src
    # The decorator rejects a sync handler, so scaffolding one would make
    # `otto init` emit a project that cannot import.
    assert "\nasync def smoke(ctx: OttoContext) -> None:" in src
    assert "\nasync def wave(ctx: OttoContext) -> None:" in src
    assert "\nfrom otto import OttoContext\n" in src
    # Each instruction reads its classes with `ctx.options`, never by parameter injection.
    for read in [
        "message = ctx.options(ProjectOptions).widget_message",
        "loud = ctx.options(RunOptions).widget_loud",
        "for _ in range(ctx.options(SmokeOptions).widget_times):",
    ]:
        assert read in src, read
    assert src.count("loud = ctx.options(RunOptions).widget_loud") == 2
    assert "injected" not in src
    # The host-level read is the one commented line.
    assert "#     otto.get_options(ProjectOptions).widget_message" in src


def test_importing_the_init_module_registers_the_four_kinds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Importing the scaffolded init module is what registers its four classes.

    The root conftest's registry isolation drops the registrations (and the
    two instructions) when the test ends.
    """
    import otto
    from otto.params import verbs_for

    _scaffold(tmp_path, "instructions")
    m = _import_init_module(tmp_path, monkeypatch)
    assert [
        verbs_for(c) for c in (m.ProjectOptions, m.SuiteOptions, m.RunOptions, m.SmokeOptions)
    ] == [
        [otto.EVERY_VERB],
        ["test"],
        ["run"],
        ["run widget-smoke"],
    ]
    assert m.ProjectOptions().widget_message == "hello from widget"
    assert m.SuiteOptions().widget_note == "message.txt"
    assert m.RunOptions().widget_loud is False
    assert m.SmokeOptions().widget_times == 1


@pytest.mark.parametrize(("name", "prefix"), [("widget", "widget"), ("1x", "1x")])
def test_the_scaffolds_fields_spell_no_host_command_parameter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, prefix: str
) -> None:
    """``ProjectOptions`` covers every ``otto host`` command: no field may spell its flags.

    Each flag is spelled from the prefix, so a name that starts with a digit
    (field ``_1x_message``) still gets ``--1x-message``.
    """
    from otto.cli.expose import iter_exposed_verbs
    from otto.cli.param_synth import build_cli_binding
    from otto.params import flag_spellings, options_params

    cfg = InitConfig(tmp_path, name, "0.1.0")
    scaffold(cfg, areas=["instructions"])
    m = _import_init_module(tmp_path, monkeypatch, cfg.init_module)
    flags = {
        spelling
        for c in (m.ProjectOptions, m.SuiteOptions, m.RunOptions, m.SmokeOptions)
        for p in options_params(c)
        for spelling in flag_spellings(p)
    }
    assert flags == {
        f"--{prefix}-message",
        f"--{prefix}-note",
        f"--{prefix}-loud",
        f"--no-{prefix}-loud",
        f"--{prefix}-times",
    }
    spelled = {
        cli_name: {s for p in build_cli_binding(marks.signature).params for s in flag_spellings(p)}
        for cli_name, _attr, marks in iter_exposed_verbs()
    }
    assert "--timeout" in spelled["exec"]  # the reader sees a host command's own flags
    assert {verb: flags & words for verb, words in spelled.items() if flags & words} == {}


def test_the_notice_names_both_classes_the_tests_import(tmp_path: Path) -> None:
    """Tests scaffolded beside an instructions area otto did not write name what they read."""
    _scaffold(tmp_path, "settings")  # the settings template brings its init module
    assert (tmp_path / "pylib" / "widget_instructions" / "__init__.py").is_file()
    report = _scaffold(tmp_path, "tests")
    (notice,) = [n for n in report.notices if "example tests import" in n]
    assert "ProjectOptions.widget_message" in notice
    assert "SuiteOptions.widget_note" in notice
    assert "widget_instructions" in notice


def test_module_names_are_sanitized_identifiers(tmp_path: Path) -> None:
    cfg = InitConfig(tmp_path, "my-project 2.0", "0.1.0")
    assert cfg.module_base == "my_project_2_0"
    scaffold(cfg, areas=["settings", "instructions"])
    import tomli

    data = tomli.loads((tmp_path / ".otto" / "settings.toml").read_text())
    assert data["name"] == "my-project 2.0"  # display name keeps the raw value
    assert data["init"] == ["my_project_2_0_instructions"]
    assert (tmp_path / "pylib" / "my_project_2_0_instructions" / "__init__.py").exists()


def test_schemas_scaffold_writes_schema_files(tmp_path: Path) -> None:
    created = _paths(_scaffold(tmp_path, "schemas"))
    out = tmp_path / ".otto" / "schemas"
    for stem in ("settings", "lab", "link", "reservations", "inventory", "creds"):
        assert out / f"{stem}.schema.json" in created
    data = json.loads((out / "lab.schema.json").read_text())
    assert data["title"] == "otto lab.json"


def test_schemas_scaffold_writes_vscode_wiring_when_absent(tmp_path: Path) -> None:
    created = _paths(_scaffold(tmp_path, "schemas"))
    settings = tmp_path / ".vscode" / "settings.json"
    extensions = tmp_path / ".vscode" / "extensions.json"
    assert settings in created
    assert extensions in created
    wiring = json.loads(settings.read_text())
    urls = [entry["url"] for entry in wiring["json.schemas"]]
    assert "./.otto/schemas/lab.schema.json" in urls
    assert "./.otto/schemas/reservations.schema.json" in urls
    assert "./.otto/schemas/inventory.schema.json" in urls
    assert "./.otto/schemas/creds.schema.json" in urls
    matches = {entry["url"]: entry["fileMatch"] for entry in wiring["json.schemas"]}
    assert matches["./.otto/schemas/inventory.schema.json"] == ["**/inventory*.json"]
    assert matches["./.otto/schemas/creds.schema.json"] == ["**/creds*.json"]
    assert "evenBetterToml.schema.associations" in wiring
    toml_associations = wiring["evenBetterToml.schema.associations"]
    assert toml_associations[r".*/settings\.toml$"] == "./.otto/schemas/settings.schema.json"
    assert "tamasfe.even-better-toml" in json.loads(extensions.read_text())["recommendations"]


def test_schemas_scaffold_writes_generated_snippets(tmp_path: Path) -> None:
    """`.vscode/otto.code-snippets` rides with the schemas and is generated."""
    created = _paths(_scaffold(tmp_path, "schemas"))
    snippets = tmp_path / ".vscode" / "otto.code-snippets"
    assert snippets in created
    doc = json.loads(snippets.read_text())
    assert doc["otto unix host"]["prefix"] == "otto-unix-host"
    assert doc["otto element"]["prefix"] == "otto-element"


def test_snippets_are_refreshed_not_preserved(tmp_path: Path) -> None:
    """Unlike the user-owned .vscode/settings.json, a generated file is rewritten.

    The snippets are a product of the live models, so a stale copy from an
    older otto must not survive a refresh — the same rule the schemas follow.
    """
    _scaffold(tmp_path, "schemas")
    snippets = tmp_path / ".vscode" / "otto.code-snippets"
    snippets.write_text("{}")  # simulate a stale file from an older otto
    report = _scaffold(tmp_path, "schemas")
    assert snippets in _paths(report, "refreshed")
    assert json.loads(snippets.read_text()) != {}


def test_snippets_file_is_not_a_validated_artifact(tmp_path: Path) -> None:
    """The doctor must not fail a project over an editor convenience file."""
    _scaffold(tmp_path, "schemas")
    (tmp_path / ".vscode" / "otto.code-snippets").write_text("{not json")
    assert check_project(tmp_path).verdict(name="schemas").state == "ok"


def test_existing_vscode_settings_left_byte_for_byte_untouched(tmp_path: Path) -> None:
    vscode = tmp_path / ".vscode"
    vscode.mkdir()
    original = '// user file with comments\n{ "editor.rulers": [88] }\n'  # JSONC on purpose
    (vscode / "settings.json").write_text(original)
    report = _scaffold(tmp_path, "schemas")
    assert (vscode / "settings.json").read_text() == original
    assert vscode / "settings.json" in _paths(report, "kept")
    assert vscode / "extensions.json" in _paths(report)  # independent only-if-absent check


def _anchoring_project(tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
    """A project whose path lists mix relative, ``~``-rooted and absolute entries."""
    project = tmp_path / "proj"
    project.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    make_project(
        project,
        name="test",
        tests=["tests"],
        # [[lab.sources]] is a table-array header: every top-level key must
        # precede it or it swallows them as source kwargs.
        extra=(
            'libs = ["pylib"]\n'
            "\n"
            "[[lab.sources]]\n"
            'backend = "json"\n'
            'paths = ["lab_data", "~/custom_labs", "/abs/global.json"]\n'
        ),
    )
    return project, home


def test_settings_paths_anchors_relative_and_tilde_paths(tmp_path: Path, monkeypatch) -> None:
    """settings_paths anchors bare relative paths to root and expands ~ to home."""
    from otto.init.settings_file import settings_paths

    project, _home = _anchoring_project(tmp_path, monkeypatch)

    paths = settings_paths(project)
    assert paths is not None

    # Bare relative paths should anchor to project root
    assert paths["tests"][0] == project / "tests"
    assert paths["libs"][0] == project / "pylib"
    # Host data is NOT one of these lists — it is read through lab_files.
    assert set(paths) == {"tests", "libs"}


def test_lab_files_anchor_relative_expand_tilde_and_pass_absolutes_through(
    tmp_path: Path, monkeypatch
) -> None:
    """The lab files init checks come from [[lab.sources]], anchored like every path.

    Same three cases the runtime compiler pins (project-relative, ``~``-rooted,
    absolute), asserted through init's own reader so the doctor can never
    drift from what otto would actually load. Each file is CREATED because
    ``lab_files()`` lists the files a source reads: since ``paths`` entries may
    be globs (spec §2.4), an entry resolving to no file contributes nothing.
    """
    from otto.init.areas import lab_files

    project = tmp_path / "proj"
    project.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    absolute = tmp_path / "elsewhere" / "global.json"
    make_project(
        project,
        name="test",
        tests=["tests"],
        extra=(
            'libs = ["pylib"]\n'
            "\n"
            "[[lab.sources]]\n"
            'backend = "json"\n'
            f'paths = ["lab_data", "~/custom_labs", "{absolute}"]\n'
        ),
    )
    for lab_file in (
        project / "lab_data" / "lab.json",
        home / "custom_labs" / "lab.json",
        absolute,
    ):
        lab_file.parent.mkdir(parents=True, exist_ok=True)
        lab_file.write_text("{}")

    assert lab_files(project) == [
        project / "lab_data" / "lab.json",  # relative -> anchored to the project root
        home / "custom_labs" / "lab.json",  # ~ -> home, never the project
        absolute,  # absolute .json entry IS the lab file
    ]


def test_lab_files_falls_back_to_convention_without_settings(tmp_path: Path) -> None:
    """A project otto has not scaffolded yet still gets checked at lab_data/lab.json."""
    from otto.init.areas import lab_files

    assert lab_files(tmp_path) == [tmp_path / "lab_data" / "lab.json"]


def test_lab_files_empty_when_settings_declare_no_lab_table(tmp_path: Path) -> None:
    """Settings that declare no [lab] declare no host data — no conventional guess."""
    from otto.init.areas import lab_files

    project = tmp_path / "proj"
    make_project(project, name="test", tests=["tests"])
    (project / "lab_data").mkdir()
    (project / "lab_data" / "lab.json").write_text("{}")

    assert lab_files(project) == []


def test_area_order_ends_with_the_opt_in_areas() -> None:
    """kmodcov, then embedded-gcov, come last; that they are opt-in is pinned by the all-areas
    candidate test."""
    assert AREA_NAMES[-2:] == ["kmodcov", "embedded-gcov"]


def test_kmodcov_scaffold_exports_the_library_and_appends_the_wiring_entry(
    tmp_path: Path,
) -> None:
    from otto import kmodcov

    _scaffold(tmp_path, "settings")
    report = _scaffold(tmp_path, "kmodcov")
    vendored = tmp_path / "third_party" / "otto_kmodcov"
    assert kmodcov.check_tree(vendored).state == "current"
    assert vendored / "kmodcov.h" in _paths(report)
    settings = (tmp_path / ".otto" / "settings.toml").read_text()
    assert "#     kind: 'kmodcov'," in settings
    assert "#     source: 'third_party/otto_kmodcov'," in settings
    assert tmp_path / ".otto" / "settings.toml" in _paths(report, "appended")
    starter = tmp_path / "third_party" / "otto_kmodcov-consumer"
    assert (starter / "kmodcov_begin.c").read_text().strip().endswith("KMODCOV_SENTINEL_BEGIN;")
    assert (starter / "kmodcov_end.c").read_text().strip().endswith("KMODCOV_SENTINEL_END;")
    assert "include $(KMODCOV)/consumer.mk" in (starter / "Kbuild.example").read_text()
    assert "kernel-modules" in (starter / "README.md").read_text()
    assert "kmodcov" in detect_areas(root=tmp_path)


def test_kmodcov_scaffold_refreshes_the_library_but_never_the_starter_or_a_second_entry(
    tmp_path: Path,
) -> None:
    from otto import kmodcov

    _scaffold(tmp_path, "settings")
    _scaffold(tmp_path, "kmodcov")
    vendored = tmp_path / "third_party" / "otto_kmodcov"
    (vendored / "kmodcov.c").write_text("// edited\n")
    starter = tmp_path / "third_party" / "otto_kmodcov-consumer" / "README.md"
    starter.write_text("mine\n")
    before = (tmp_path / ".otto" / "settings.toml").read_text()
    report = _scaffold(tmp_path, "kmodcov")
    assert kmodcov.check_tree(vendored).state == "current"
    assert vendored / "kmodcov.c" in _paths(report, "refreshed")
    assert starter.read_text() == "mine\n"
    assert starter in _paths(report, "kept")
    assert (tmp_path / ".otto" / "settings.toml").read_text() == before


def test_kmodcov_scaffold_honours_the_configured_directory(tmp_path: Path) -> None:
    cfg = InitConfig(tmp_path, "widget", "0.1.0", kmodcov_dir="vendor/kmodcov")
    scaffold(cfg, areas=["settings"])
    scaffold(cfg, areas=["kmodcov"])
    assert (tmp_path / "vendor" / "kmodcov" / "kmodcov.h").is_file()
    assert "#     source: 'vendor/kmodcov'," in (tmp_path / ".otto" / "settings.toml").read_text()


def test_kmodcov_detects_a_declared_entry_without_the_default_directory(tmp_path: Path) -> None:
    bare = tmp_path / "bare"
    make_project(bare, name="widget", version="0.1.0")
    assert "kmodcov" not in detect_areas(root=bare)
    declared = tmp_path / "declared"
    make_project(
        declared,
        name="widget",
        version="0.1.0",
        extra=(
            '[[dev_tools]]\nname = "kmodcov-6.8"\nkind = "kmodcov"\n'
            'artifact = "build/otto_kmodcov.ko"\nsource = "vendor/kmodcov"\nmatch = { id = ".*" }\n'
        ),
    )
    assert "kmodcov" in detect_areas(root=declared)


def test_existing_tests_files_are_kept_byte_identical(tmp_path: Path) -> None:
    _scaffold(tmp_path, "settings")
    tests = tmp_path / "tests"
    (tests / "conftest.py").write_bytes(b"# mine\n")
    (tests / "test_example.py").write_bytes(b"def test_mine(): pass\n")
    report = _scaffold(tmp_path, "tests")
    assert {w.path.name: w.outcome for w in report.writes if w.path.parent == tests} == {
        "test_example.py": "kept",
        "conftest.py": "kept",
    }
    assert (tests / "conftest.py").read_bytes() == b"# mine\n"


def test_kmodcov_appends_the_documented_entry_to_existing_settings_once(tmp_path: Path) -> None:
    """``otto init --kmodcov`` on a project that already has settings (#675).

    The kernel-modules page says it appends a commented ``[[dev_tools]]``
    entry: the existing text is kept byte for byte, the template block is
    added after it, and nothing is printed to paste. A second run finds the
    block and appends nothing.
    """
    from otto.init.templates import KMODCOV_DEV_TOOL_TEMPLATE

    _scaffold(tmp_path, "settings")
    settings = tmp_path / ".otto" / "settings.toml"
    before = settings.read_text()
    report = _scaffold(tmp_path, "kmodcov")
    after = settings.read_text()
    assert after.startswith(before)
    block = KMODCOV_DEV_TOOL_TEMPLATE.format(kmodcov_dir="third_party/otto_kmodcov")
    assert after[len(before) :].strip("\n") == block.strip("\n")
    assert not [n for n in report.notices if "kind: 'kmodcov'" in n]
    # The appended block is TOML comments only: the settings still parse unchanged.
    import tomli

    assert tomli.loads(after) == tomli.loads(before)

    again = _scaffold(tmp_path, "kmodcov")
    assert settings.read_text() == after
    assert settings not in _paths(again, "appended")


def test_kmodcov_appends_after_a_settings_file_with_no_trailing_newline(tmp_path: Path) -> None:
    _scaffold(tmp_path, "settings")
    settings = tmp_path / ".otto" / "settings.toml"
    settings.write_text(settings.read_text().rstrip("\n"))  # scaffold-exempt: in-place edit
    _scaffold(tmp_path, "kmodcov")
    text = settings.read_text()
    assert "\n#     kind: 'kmodcov',\n" in text
    import tomli

    tomli.loads(text)


def test_kmodcov_block_uncommented_declares_no_toml_source(tmp_path: Path) -> None:
    """The appended block shows the entry for .otto/dev_tools.jsonnet as prose comments:
    removing every ``#`` a commented TOML key would lose (``#key``, ``#[table]``) declares
    no [[dev_tools]] array, so following the block never makes a deprecated array, nor a
    second source beside the list file."""
    import re

    import tomli

    from otto.config.project import compile_settings
    from otto.init.templates import KMODCOV_DEV_TOOL_TEMPLATE

    _scaffold(tmp_path, "settings")
    settings = tmp_path / ".otto" / "settings.toml"
    before = settings.read_text()
    _scaffold(tmp_path, "kmodcov")
    block = KMODCOV_DEV_TOOL_TEMPLATE.format(kmodcov_dir="third_party/otto_kmodcov")
    assert ".otto/dev_tools.jsonnet" in block
    commented = re.compile(r"^#(?![ :])")  # "#key" / "#[table]"; "# prose" stays prose
    uncommented = "\n".join(commented.sub("", line) for line in block.splitlines())
    assert uncommented == block.rstrip("\n")
    data = tomli.loads(before + uncommented)
    assert "dev_tools" not in data
    assert "products" not in data
    compiled = compile_settings(data, tmp_path)
    assert compiled.declared_dev_tools == []
    assert compiled.declared_sources == {}


def test_kmodcov_never_writes_through_a_symlinked_settings_file(tmp_path: Path) -> None:
    _scaffold(tmp_path, "settings")
    settings = tmp_path / ".otto" / "settings.toml"
    real = tmp_path / "real-settings.toml"
    settings.rename(real)
    settings.symlink_to(real)
    before = real.read_bytes()
    report = _scaffold(tmp_path, "kmodcov")
    assert real.read_bytes() == before
    assert settings in _paths(report, "kept")
    (notice,) = [n for n in report.notices if "kind: 'kmodcov'" in n]
    assert "#     kind: 'kmodcov'," in notice


def test_kmodcov_leaves_settings_alone_when_a_kmodcov_tool_is_declared(tmp_path: Path) -> None:
    root = tmp_path / "declared"
    make_project(
        root,
        name="widget",
        version="0.1.0",
        extra=(
            '[[dev_tools]]\nname = "kmodcov-6.8"\nkind = "kmodcov"\n'
            'artifact = "build/otto_kmodcov.ko"\nsource = "third_party/otto_kmodcov"\n'
            'match = { id = ".*" }\n'
        ),
    )
    settings = root / ".otto" / "settings.toml"
    before = settings.read_bytes()
    report = _scaffold(root, "kmodcov")
    assert settings.read_bytes() == before
    assert settings not in _paths(report, "appended")


def test_fresh_settings_scaffolded_with_kmodcov_carry_the_block_and_no_notice(
    tmp_path: Path,
) -> None:
    report = _scaffold(tmp_path, "kmodcov")
    assert "settings" in report.prerequisites
    assert "#     kind: 'kmodcov'," in (tmp_path / ".otto" / "settings.toml").read_text()
    assert not [n for n in report.notices if "kind: 'kmodcov'" in n]
    # The settings area wrote the block itself: the area must not append it a second time.
    assert tmp_path / ".otto" / "settings.toml" not in _paths(report, "appended")


def test_scaffolding_never_prints(tmp_path: Path, capsys) -> None:
    (tmp_path / ".vscode").mkdir()
    (tmp_path / ".vscode" / "settings.json").write_text("{}")
    scaffold(InitConfig(tmp_path, "widget", "0.1.0"), areas=[*AREA_NAMES])
    assert capsys.readouterr() == ("", "")


def test_all_writes_no_duplicate_beside_a_single_file_init_module(tmp_path: Path) -> None:
    make_project(
        tmp_path,
        name="widget",
        tests=["tests"],
        extra='libs = ["pylib"]\ninit = ["foo"]',
        files={"pylib/foo.py": ""},
    )
    assert "instructions" not in scaffold_candidates(tmp_path, all_areas=True)
    scaffold(
        InitConfig(tmp_path, "widget", "0.1.0"), areas=scaffold_candidates(tmp_path, all_areas=True)
    )
    assert sorted(p.name for p in (tmp_path / "pylib").iterdir()) == ["foo.py"]


@pytest.mark.parametrize("init_line", ["", "init = []"])
def test_all_does_not_offer_instructions_when_no_init_is_declared(
    tmp_path: Path, init_line: str
) -> None:
    make_project(tmp_path, name="widget", tests=["tests"], extra=init_line)
    assert "instructions" not in scaffold_candidates(tmp_path, all_areas=True)
    assert check_project(tmp_path).verdict(name="instructions").state == "absent"


def test_a_fresh_project_offers_instructions(tmp_path: Path) -> None:
    assert "instructions" in scaffold_candidates(tmp_path, all_areas=True)


def test_an_explicit_instructions_request_with_no_init_writes_and_says_to_declare_it(
    tmp_path: Path,
) -> None:
    make_project(tmp_path, name="widget", tests=["tests"], extra='libs = ["pylib"]')
    report = _scaffold(tmp_path, "instructions")
    assert (tmp_path / "pylib" / "widget_instructions" / "__init__.py").is_file()
    assert any('init = ["widget_instructions"]' in n for n in report.notices)


def test_tests_pulling_instructions_with_no_init_says_to_declare_it(tmp_path: Path) -> None:
    make_project(tmp_path, name="widget", tests=["tests"], extra='libs = ["pylib"]')
    report = _scaffold(tmp_path, "tests")
    assert report.prerequisites == ["instructions"]
    assert any('init = ["widget_instructions"]' in n for n in report.notices)


def test_no_declare_notice_when_the_settings_declare_the_module(tmp_path: Path) -> None:
    report = _scaffold(tmp_path, "tests")  # fresh: the settings template declares the module
    assert not any("init = [" in n for n in report.notices)


def test_a_declared_unresolved_init_scaffolds_that_module_under_the_first_lib(
    tmp_path: Path,
) -> None:
    make_project(
        tmp_path,
        name="widget",
        tests=["tests"],
        extra='libs = ["src", "pylib"]\ninit = ["acme.hooks"]',
    )
    report = _scaffold(tmp_path, "instructions")
    assert (tmp_path / "src" / "acme" / "__init__.py").is_file()
    assert "ProjectOptions" in (tmp_path / "src" / "acme" / "hooks" / "__init__.py").read_text()
    assert not (tmp_path / "pylib" / "widget_instructions").exists()
    assert not any("init = [" in n for n in report.notices)


def test_a_declared_init_that_is_no_module_name_is_never_written_as_a_path(tmp_path: Path) -> None:
    """An ``init`` entry is a module name, never a path: joined as one it could leave the
    project."""
    outside = tmp_path / "outside"
    project = tmp_path / "proj"
    make_project(project, name="widget", extra=f'libs = ["pylib"]\ninit = ["{outside}"]')
    report = _scaffold(project, "instructions")
    assert not outside.exists()
    assert all(w.path.is_relative_to(project) for w in report.writes)
    assert (project / "pylib" / "widget_instructions" / "__init__.py").is_file()


def test_settings_is_a_prerequisite_of_every_area(tmp_path: Path) -> None:
    for area in ("schemas", "lab", "tests", "instructions", "kmodcov", "embedded-gcov"):
        assert scaffold_prerequisites(root=tmp_path, areas=[area])[0] == "settings", area
    assert scaffold_prerequisites(root=tmp_path, areas=[]) == []


def test_writing_settings_pulls_in_the_init_module_it_declares(tmp_path: Path) -> None:
    """The template declares ``init = ["widget_instructions"]``: without it the project
    cannot load."""
    assert scaffold_prerequisites(root=tmp_path, areas=["lab"]) == ["settings", "instructions"]
    assert scaffold_prerequisites(root=tmp_path, areas=["settings"]) == ["instructions"]
    _scaffold(tmp_path, "lab")
    assert (tmp_path / "pylib" / "widget_instructions" / "__init__.py").is_file()
    assert check_project(tmp_path).ok


def test_existing_settings_pull_in_nothing_for_a_lab(tmp_path: Path) -> None:
    make_project(tmp_path, name="widget", tests=["tests"], extra="init = []")
    assert scaffold_prerequisites(root=tmp_path, areas=["lab"]) == []


def test_the_project_marker_notice_names_a_settings_prerequisite_only(tmp_path: Path) -> None:
    pulled, asked = tmp_path / "pulled", tmp_path / "asked"
    pulled.mkdir()
    asked.mkdir()
    assert any("project marker" in n for n in _scaffold(pulled, "lab").notices)
    assert not any("project marker" in n for n in _scaffold(asked, "settings", "lab").notices)


def test_an_unknown_area_is_refused_naming_areas(tmp_path: Path) -> None:
    with pytest.raises(InitInputError) as caught:
        scaffold_candidates(tmp_path, requested=["labs"])
    assert caught.value.field == "areas"
    with pytest.raises(InitInputError):
        _scaffold(tmp_path, "labs")


@pytest.mark.parametrize("areas", [("schemas",), ("schemas", "lab"), ("settings",)])
def test_an_existing_project_with_no_prefix_scaffolds_every_area_that_writes_none(
    tmp_path: Path, areas: "tuple[str, ...]"
) -> None:
    """``otto init --schemas`` in a project named ``---`` works, as it did in 0.20.0.

    The name is the existing settings' (``InitConfig.for_project``, as the CLI
    builds it); no area asked for spells the empty prefix.
    """
    make_project(tmp_path, name="---")
    config = InitConfig.for_project(tmp_path)
    assert (config.name, config.option_prefix) == ("---", "")
    report = scaffold(config, areas=list(areas))
    assert report.areas == list(areas)
    assert report.writes


@pytest.mark.parametrize(
    ("existing", "area"),
    [(False, "tests"), (False, "instructions"), (True, "tests"), (True, "instructions")],
)
def test_a_name_with_no_prefix_is_refused_where_a_prefixed_name_is_written(
    tmp_path: Path, existing: bool, area: str
) -> None:
    """The init module and the sample tests spell the prefix; refused, naming ``name``, unwritten.

    A new project too: its settings pull in the init module.
    """
    if existing:
        make_project(tmp_path, name="---")
    before = sorted(tmp_path.rglob("*"))
    with pytest.raises(InitInputError) as caught:
        scaffold(InitConfig(tmp_path, "---", "0.1.0"), areas=[area])
    assert caught.value.field == "name"
    assert "'---'" in str(caught.value)
    assert sorted(tmp_path.rglob("*")) == before


def test_a_new_project_with_no_prefix_is_refused_whatever_it_asks_for(tmp_path: Path) -> None:
    """A new project's settings declare an init module, which spells the prefix."""
    with pytest.raises(InitInputError) as caught:
        _scaffold(tmp_path, "schemas", name="---")
    assert caught.value.field == "name"
    assert list(tmp_path.iterdir()) == []


def test_the_otto_owned_areas_refresh_when_present_others_do_not(tmp_path: Path) -> None:
    _scaffold(tmp_path, *AREA_NAMES)
    requested = ["schemas", "kmodcov", "embedded-gcov", "lab", "tests"]
    assert scaffold_candidates(tmp_path, requested=requested) == [
        "schemas",
        "kmodcov",
        "embedded-gcov",
    ]


@pytest.mark.parametrize("area", ["kmodcov", "embedded-gcov"])
def test_an_opt_in_area_is_never_an_all_areas_candidate(tmp_path: Path, area: str) -> None:
    assert area not in scaffold_candidates(tmp_path, all_areas=True)


def test_an_orphan_schema_is_pruned_and_reported(tmp_path: Path) -> None:
    _scaffold(tmp_path, "schemas")
    orphan = tmp_path / ".otto" / "schemas" / "retired-host.schema.json"
    orphan.write_text("{}")
    report = _scaffold(tmp_path, "schemas")
    assert FileWrite(orphan, "pruned") in report.writes
    assert check_project(tmp_path).verdict(name="schemas").state == "ok"


def test_the_existing_vscode_settings_notice(tmp_path: Path) -> None:
    (tmp_path / ".vscode").mkdir()
    (tmp_path / ".vscode" / "settings.json").write_text("{}")
    report = _scaffold(tmp_path, "schemas")
    assert any("/cli/schema/editors.html#vs-code" in n for n in report.notices)


def test_scaffolding_instructions_beside_a_resolving_init_module_writes_nothing(
    tmp_path: Path,
) -> None:
    """A direct request must not shadow the user's single-file module with a package."""
    from otto.config.project import find_init_module

    make_project(
        tmp_path,
        name="widget",
        extra='libs = ["pylib"]\ninit = ["widget_hooks_xyz"]',
        files={"pylib/widget_hooks_xyz.py": ""},
    )
    module = tmp_path / "pylib" / "widget_hooks_xyz.py"
    report = _scaffold(tmp_path, "instructions")
    assert sorted(p.name for p in (tmp_path / "pylib").iterdir()) == ["widget_hooks_xyz.py"]
    assert report.writes == [FileWrite(module, "kept")]
    spec = find_init_module("widget_hooks_xyz", [tmp_path / "pylib"])
    assert spec is not None
    assert spec.origin == str(module)


def test_the_undeclared_init_module_goes_under_the_declared_libs(tmp_path: Path) -> None:
    """Following the notice yields a project whose instructions area the doctor passes."""
    make_project(tmp_path, name="widget", extra='libs = ["src"]')
    report = _scaffold(tmp_path, "instructions")
    assert (tmp_path / "src" / "widget_instructions" / "__init__.py").is_file()
    assert not (tmp_path / "pylib" / "widget_instructions").exists()
    (notice,) = [n for n in report.notices if "init = [" in n]
    assert "libs" not in notice
    settings = tmp_path / ".otto" / "settings.toml"
    with settings.open("a") as f:  # scaffold-exempt: following the scaffold's notice
        f.write('init = ["widget_instructions"]\n')
    assert check_project(tmp_path).verdict(name="instructions").state == "ok"


def test_with_no_libs_the_notice_also_names_the_libs_line(tmp_path: Path) -> None:
    make_project(tmp_path, name="widget")
    report = _scaffold(tmp_path, "instructions")
    assert (tmp_path / "pylib" / "widget_instructions" / "__init__.py").is_file()
    (notice,) = [n for n in report.notices if "init = [" in n]
    assert 'init = ["widget_instructions"]' in notice
    assert 'libs = ["pylib"]' in notice
    settings = tmp_path / ".otto" / "settings.toml"
    with settings.open("a") as f:  # scaffold-exempt: following the scaffold's notice
        f.write('init = ["widget_instructions"]\nlibs = ["pylib"]\n')
    assert check_project(tmp_path).verdict(name="instructions").state == "ok"


def test_the_example_tests_never_import_from_an_init_entry_that_is_no_module_name(
    tmp_path: Path,
) -> None:
    make_project(tmp_path, name="widget", extra='libs = ["pylib"]\ninit = ["bad-name"]')
    _scaffold(tmp_path, "tests")
    src = (tmp_path / "tests" / "test_example.py").read_text()
    assert "from widget_instructions import ProjectOptions" in src
    assert "bad-name" not in src


def test_a_declared_kmodcov_entry_needs_no_snippet_notice(tmp_path: Path) -> None:
    make_project(
        tmp_path,
        name="widget",
        extra=(
            '[[dev_tools]]\nname = "kmodcov-6.8"\nkind = "kmodcov"\n'
            'artifact = "build/otto_kmodcov.ko"\nsource = "third_party/otto_kmodcov"\n'
            'match = { id = ".*" }\n'
        ),
    )
    report = _scaffold(tmp_path, "kmodcov")
    assert not [n for n in report.notices if "kind: 'kmodcov'" in n]


def test_instructions_pulled_in_by_new_settings_say_why(tmp_path: Path) -> None:
    report = _scaffold(tmp_path, "lab")
    assert report.prerequisites == ["settings", "instructions"]
    assert any("init module the new settings.toml declares" in n for n in report.notices)
    assert not any("instructions area is a prerequisite" in n for n in report.notices)


def test_instructions_pulled_in_by_tests_keep_the_prerequisite_wording(tmp_path: Path) -> None:
    report = _scaffold(tmp_path, "tests")
    assert any("instructions area is a prerequisite" in n for n in report.notices)


def test_the_scaffolded_test_uses_the_fixture_the_scaffolded_conftest_defines() -> None:
    """Red before the fix: both still said the old fixture name. A rename of one
    without the other would scaffold a project whose own tests error."""
    from otto.init.templates import CONFTEST_TEMPLATE, TEST_EXAMPLE_TEMPLATE

    assert "def project_marker() -> str:" in CONFTEST_TEMPLATE
    assert "project_marker: str" in TEST_EXAMPLE_TEMPLATE
    assert "repo_marker" not in CONFTEST_TEMPLATE + TEST_EXAMPLE_TEMPLATE


# ── embedded-gcov ──────────────────────────────────────────────────────────────

_EGCOV = Path("third_party") / "embedded-gcov-patch"


def test_embedded_gcov_scaffold_exports_the_patch_and_writes_the_starter(tmp_path: Path) -> None:
    from otto.coverage.embedded_gcov.library import LIBRARY_DIR, STARTER_FILES, check_patch

    _scaffold(tmp_path, "settings")
    report = _scaffold(tmp_path, "embedded-gcov")
    vendored = tmp_path / _EGCOV
    assert check_patch(vendored).state == "current"
    assert vendored / "embedded-gcov-zephyr-gcc12plus.patch" in _paths(report)
    starter = tmp_path / "third_party" / "embedded-gcov-patch-consumer"
    assert (starter / "cov_entry.c").read_bytes() == (LIBRARY_DIR / STARTER_FILES[0]).read_bytes()
    assert "instrumenting/embedded.html" in (starter / "README.md").read_text()
    settings = (tmp_path / ".otto" / "settings.toml").read_text()
    assert "#[coverage.embedded]" in settings
    assert tmp_path / ".otto" / "settings.toml" in _paths(report, "appended")
    assert "embedded-gcov" in detect_areas(root=tmp_path)


def test_embedded_gcov_scaffold_refreshes_the_patch_but_never_the_starter_or_a_second_block(
    tmp_path: Path,
) -> None:
    from otto.coverage.embedded_gcov.library import check_patch

    _scaffold(tmp_path, "settings")
    _scaffold(tmp_path, "embedded-gcov")
    vendored = tmp_path / _EGCOV
    patch_file = vendored / "embedded-gcov-zephyr-gcc12plus.patch"
    patch_file.write_text("edited\n")
    starter = tmp_path / "third_party" / "embedded-gcov-patch-consumer" / "cov_entry.c"
    starter.write_text("// mine\n")
    before = (tmp_path / ".otto" / "settings.toml").read_text()
    report = _scaffold(tmp_path, "embedded-gcov")
    assert check_patch(vendored).state == "current"
    assert patch_file in _paths(report, "refreshed")
    assert starter.read_text() == "// mine\n"
    assert starter in _paths(report, "kept")
    assert (tmp_path / ".otto" / "settings.toml").read_text() == before


def test_embedded_gcov_scaffold_honours_the_configured_directory(tmp_path: Path) -> None:
    cfg = InitConfig(tmp_path, "widget", "0.1.0", embedded_gcov_dir="vendor/egcov")
    scaffold(cfg, areas=["settings"])
    scaffold(cfg, areas=["embedded-gcov"])
    assert (tmp_path / "vendor" / "egcov" / "embedded-gcov-zephyr-gcc12plus.patch").is_file()
    assert (tmp_path / "vendor" / "egcov-consumer" / "cov_entry.c").is_file()
    assert "vendor/egcov" in (tmp_path / ".otto" / "settings.toml").read_text()


def test_embedded_gcov_is_detected_only_by_the_patch_under_the_default_directory(
    tmp_path: Path,
) -> None:
    bare = tmp_path / "bare"
    make_project(bare, name="widget", version="0.1.0")
    assert "embedded-gcov" not in detect_areas(root=bare)
    custom = tmp_path / "custom"
    make_project(custom, name="widget", version="0.1.0")
    scaffold(
        InitConfig(custom, "widget", "0.1.0", embedded_gcov_dir="vendor/egcov"),
        areas=["embedded-gcov"],
    )
    assert "embedded-gcov" not in detect_areas(root=custom)
    default = tmp_path / "default"
    make_project(default, name="widget", version="0.1.0")
    _scaffold(default, "embedded-gcov")
    assert "embedded-gcov" in detect_areas(root=default)


def test_kmodcov_is_detected_by_the_library_header_under_its_default_directory(
    tmp_path: Path,
) -> None:
    from otto.init.config import DEFAULT_KMODCOV_DIR

    make_project(tmp_path, name="widget", version="0.1.0")
    library = tmp_path / DEFAULT_KMODCOV_DIR
    library.mkdir(parents=True)
    (library / "kmodcov.h").write_text("")
    assert "kmodcov" in detect_areas(root=tmp_path)


def test_embedded_gcov_appends_the_documented_block_to_existing_settings_once(
    tmp_path: Path,
) -> None:
    from otto.init.templates import EMBEDDED_GCOV_SETTINGS_TEMPLATE

    _scaffold(tmp_path, "settings")
    settings = tmp_path / ".otto" / "settings.toml"
    before = settings.read_text()
    report = _scaffold(tmp_path, "embedded-gcov")
    after = settings.read_text()
    assert after.startswith(before)
    block = EMBEDDED_GCOV_SETTINGS_TEMPLATE.format(
        embedded_gcov_dir="third_party/embedded-gcov-patch"
    )
    assert after[len(before) :].strip("\n") == block.strip("\n")
    assert not [n for n in report.notices if "[coverage.embedded]" in n]
    import tomli

    assert tomli.loads(after) == tomli.loads(before)
    again = _scaffold(tmp_path, "embedded-gcov")
    assert settings.read_text() == after
    assert settings not in _paths(again, "appended")


def test_embedded_gcov_never_writes_through_a_symlinked_settings_file(tmp_path: Path) -> None:
    _scaffold(tmp_path, "settings")
    settings = tmp_path / ".otto" / "settings.toml"
    real = tmp_path / "real-settings.toml"
    settings.rename(real)
    settings.symlink_to(real)
    before = real.read_bytes()
    report = _scaffold(tmp_path, "embedded-gcov")
    assert real.read_bytes() == before
    assert settings in _paths(report, "kept")
    (notice,) = [n for n in report.notices if "[coverage.embedded]" in n]
    assert "#[coverage.embedded]" in notice


def test_embedded_gcov_leaves_settings_alone_when_a_coverage_embedded_table_is_declared(
    tmp_path: Path,
) -> None:
    root = tmp_path / "declared"
    make_project(
        root,
        name="widget",
        version="0.1.0",
        extra='[coverage.embedded]\nbuild_dir = "build"\n',
    )
    settings = root / ".otto" / "settings.toml"
    before = settings.read_bytes()
    report = _scaffold(root, "embedded-gcov")
    assert settings.read_bytes() == before
    assert settings not in _paths(report, "appended")


def test_fresh_settings_scaffolded_with_both_areas_carry_both_blocks_once_and_no_notice(
    tmp_path: Path,
) -> None:
    report = _scaffold(tmp_path, "kmodcov", "embedded-gcov")
    text = (tmp_path / ".otto" / "settings.toml").read_text()
    assert text.count("#     kind: 'kmodcov',") == 1
    assert text.count("#[coverage.embedded]") == 1
    assert not [n for n in report.notices if "kind: 'kmodcov'" in n or "[coverage.embedded]" in n]
    assert (tmp_path / "third_party" / "otto_kmodcov" / "kmodcov.h").is_file()
    assert (tmp_path / _EGCOV / "embedded-gcov-zephyr-gcc12plus.patch").is_file()
    # The settings area wrote the block itself: the area must not append it a second time.
    assert tmp_path / ".otto" / "settings.toml" not in _paths(report, "appended")


def test_existing_settings_get_both_blocks_when_both_areas_run_together(tmp_path: Path) -> None:
    _scaffold(tmp_path, "settings")
    _scaffold(tmp_path, "kmodcov", "embedded-gcov")
    text = (tmp_path / ".otto" / "settings.toml").read_text()
    assert text.count("#     kind: 'kmodcov',") == 1
    assert text.count("#[coverage.embedded]") == 1


def test_fresh_settings_scaffolded_with_embedded_gcov_carry_the_block_and_no_notice(
    tmp_path: Path,
) -> None:
    report = _scaffold(tmp_path, "embedded-gcov")
    assert "settings" in report.prerequisites
    text = (tmp_path / ".otto" / "settings.toml").read_text()
    assert text.count("#[coverage.embedded]") == 1
    assert not [n for n in report.notices if "[coverage.embedded]" in n]
    # The settings area wrote the block itself: the area must not append it a second time.
    assert tmp_path / ".otto" / "settings.toml" not in _paths(report, "appended")


def test_a_commented_block_with_a_space_after_the_hash_counts_as_wired(tmp_path: Path) -> None:
    _scaffold(tmp_path, "settings")
    settings = tmp_path / ".otto" / "settings.toml"
    settings.write_text(  # scaffold-exempt: in-place edit
        settings.read_text() + "\n# [coverage.embedded]\n# build_dir = 'b'\n"
    )
    before = settings.read_text()
    report = _scaffold(tmp_path, "embedded-gcov")
    assert settings.read_text() == before
    assert settings not in _paths(report, "appended")


def test_an_unparseable_settings_file_declaring_the_table_is_left_alone(tmp_path: Path) -> None:
    _scaffold(tmp_path, "settings")
    settings = tmp_path / ".otto" / "settings.toml"
    settings.write_text(  # scaffold-exempt: in-place corruption
        settings.read_text() + "\n[coverage.embedded]\nbuild_dir = \n"
    )
    before = settings.read_text()
    _scaffold(tmp_path, "embedded-gcov")
    assert settings.read_text() == before


# ── the shared vendored-area core ──────────────────────────────────────────────

_VENDORED_AREAS = {
    "kmodcov": ("kmodcov_dir", "vendor/kmod", "#     kind: 'kmodcov',"),
    "embedded-gcov": ("embedded_gcov_dir", "vendor/egcov", "#[coverage.embedded]"),
}


@pytest.mark.parametrize("area", list(_VENDORED_AREAS))
def test_both_vendored_areas_run_through_one_core_with_the_same_input(
    tmp_path: Path, area: str
) -> None:
    """The same input drives both areas: outcomes, consumer-dir naming, append once, paste."""
    field, directory, marker = _VENDORED_AREAS[area]
    cfg = InitConfig(tmp_path, "widget", "0.1.0", **{field: directory})
    scaffold(cfg, areas=["settings"])
    settings = tmp_path / ".otto" / "settings.toml"
    first = scaffold(cfg, areas=[area])
    created = [w for w in first.writes if w.path.parent == tmp_path / directory]
    assert created
    assert {w.outcome for w in created} == {"created"}
    consumer = tmp_path / f"{directory}-consumer"
    assert {w.outcome for w in first.writes if w.path.parent == consumer} == {"created"}
    assert settings in _paths(first, "appended")
    assert settings.read_text().count(marker) == 1
    again = scaffold(cfg, areas=[area])
    assert {w.outcome for w in again.writes if w.path.parent == tmp_path / directory} == {
        "refreshed"
    }
    assert {w.outcome for w in again.writes if w.path.parent == consumer} == {"kept"}
    assert settings not in _paths(again, "appended")
    assert settings.read_text().count(marker) == 1


@pytest.mark.parametrize("area", list(_VENDORED_AREAS))
def test_both_vendored_areas_paste_instead_of_writing_through_a_symlink(
    tmp_path: Path, area: str
) -> None:
    _, _, marker = _VENDORED_AREAS[area]
    _scaffold(tmp_path, "settings")
    settings = tmp_path / ".otto" / "settings.toml"
    real = tmp_path / "real-settings.toml"
    settings.rename(real)
    settings.symlink_to(real)
    before = real.read_bytes()
    report = _scaffold(tmp_path, area)
    assert real.read_bytes() == before
    (notice,) = [n for n in report.notices if marker in n]
    assert notice.startswith("add this comment block to .otto/settings.toml:")


def test_an_unparseable_settings_file_declaring_a_kmodcov_entry_is_left_alone(
    tmp_path: Path,
) -> None:
    _scaffold(tmp_path, "settings")
    settings = tmp_path / ".otto" / "settings.toml"
    settings.write_text(  # scaffold-exempt: in-place corruption
        settings.read_text() + '\n[[dev_tools]]\nkind = "kmodcov"\nartifact = \n'
    )
    before = settings.read_text()
    _scaffold(tmp_path, "kmodcov")
    assert settings.read_text() == before


# ── otto init writes no ignore file ──────────────────────────────────────────


@pytest.mark.parametrize("areas", [["settings"], AREA_NAMES], ids=["settings", "every-area"])
def test_init_writes_no_ignore_file_for_any_area(tmp_path: Path, areas: list[str]) -> None:
    # Build-output ignores are the project's job (#787); the examples carry
    # their own. Runs land under $OTTO_HOME/otto-xdir by default, so a project
    # holds no run output, and under `--xdir .` the tree is ./<command>/, which
    # no fixed ignore line can name (#758). The every-area row covers kmodcov
    # and embedded-gcov, which write third_party/ trees. Kills: the old
    # otto-output/ scaffolding coming back, an area writing build ignores, or a
    # user's own ignore file being edited.
    existing = tmp_path / ".dockerignore"
    existing.write_bytes(b"build/\n*.o")
    report = _scaffold(tmp_path, *areas)
    assert sorted(tmp_path.rglob(".gitignore")) == []
    assert sorted(tmp_path.rglob(".dockerignore")) == [existing]
    assert existing.read_bytes() == b"build/\n*.o"
    written = {w.path.name for w in report.writes}
    assert not written & {".gitignore", ".dockerignore"}


# Without --lab-source the scaffold is the one otto scaffolded before user lab
# sources existed, byte for byte: the golden is that release's settings.toml for
# "widget", rendered once from its template (never regenerated from today's).
# The golden changes only when the template's own text does, edited by hand to
# match; a scaffold change that is not a template-text change fails this test.
_SETTINGS_GOLDEN = GOLDENS / "init_settings_widget.toml"


def test_without_the_flag_scaffold_is_byte_identical_to_today(tmp_path: Path) -> None:
    report = _scaffold(tmp_path, *scaffold_candidates(tmp_path, all_areas=True))
    assert "lab" in report.areas
    written = (tmp_path / ".otto" / "settings.toml").read_bytes()
    assert written == _SETTINGS_GOLDEN.read_bytes()
    for name in ("lab.json", "inventory.json", "creds.json", "README.md"):
        assert (tmp_path / "lab_data" / name).is_file(), name


def test_user_lab_source_leaves_the_lab_area_out(tmp_path: Path) -> None:
    assert "lab" in scaffold_candidates(tmp_path, all_areas=True)
    assert "lab" not in scaffold_candidates(tmp_path, all_areas=True, user_lab_source=True)
    with pytest.raises(InitInputError) as ei:
        scaffold_candidates(tmp_path, requested=["lab"], user_lab_source=True)
    assert ei.value.field == "lab_source"
