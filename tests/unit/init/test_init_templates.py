"""Drift guards: the scaffolded settings.toml must cover SettingsModel exactly."""

import json
import re

import tomli

from otto.host.os_profile import BUILTIN_PROFILES, registered_host_specs
from otto.init.templates import (
    CREDS_JSON_TEMPLATE,
    EXAMPLE_HOST_ENTRY,
    EXAMPLE_HOST_ID,
    EXAMPLE_INVENTORY_KEY,
    EXAMPLE_LAB_NAME,
    EXAMPLE_PROBE_COMMAND,
    INLINE_HOST_ENTRY,
    INLINE_LAB_JSON_TEMPLATE,
    INLINE_LAB_README_TEMPLATE,
    INVENTORY_JSON_TEMPLATE,
    INVENTORY_TABLES_TEMPLATE,
    LAB_JSON_TEMPLATE,
    LAB_README_TEMPLATE,
    PROJECT_LAB_SOURCE_TEMPLATE,
    SETTINGS_TEMPLATE,
)
from otto.models.settings import (
    CoverageSettingsSpec,
    CoverageTierSpec,
    CoverageTierToolchainSpec,
    DeclaredFilesSpec,
    DependenciesSpec,
    DockerSettingsSpec,
    LabConfigSpec,
    LoggingConfigSpec,
    MonitorSettingsSpec,
    ProjectScopeSpec,
    ReservationConfigSpec,
    SettingsModel,
)

# Commented-out TOML is "#key" / "#[table]" (no space after #); prose is "# ".
# The "#:schema" editor directive is excluded by its ":".
_COMMENTED = re.compile(r"^#(?![ :])")

# Every top-level SettingsModel field is templated except the deprecated
# [[products]] / [[dev_tools]] arrays: the template teaches the list files
# (.otto/products.jsonnet, .otto/dev_tools.jsonnet) instead.
_OMITTED_TOP_LEVEL: set[str] = {"products", "dev_tools"}
# Per-section omissions: free-form sub-tables pointed at docs instead.
#
# [inventory]/[creds] are NOT here: unlike every other section below, they are
# LIVE (spec 2026-09-06 §8.1), so their table is a working json-backend
# example, not a commented reference enumerating every field — `extra="allow"`
# kwargs (`path`, `supplies`) legitimately sit beside the declared ones. Their
# own coverage is test_uncommented_template_is_settings_model_valid's spot
# checks, not this exhaustiveness sweep.
_SECTION_SPECS = {
    "lab": (LabConfigSpec, set()),
    "logging": (LoggingConfigSpec, set()),
    "monitor": (MonitorSettingsSpec, set()),
    "reservations": (ReservationConfigSpec, set()),
    "coverage": (CoverageSettingsSpec, {"embedded"}),
    "docker": (DockerSettingsSpec, set()),
    "dependencies": (DependenciesSpec, set()),
    "project": (ProjectScopeSpec, set()),
    # The two path overrides are prose, not commented keys: uncommented, each would
    # name a list file the scaffold does not create, which compile_settings refuses.
    "declared": (DeclaredFilesSpec, {"products", "dev_tools"}),
}


def _uncommented() -> dict:
    rendered = SETTINGS_TEMPLATE.format(
        name="widget",
        version="0.1.0",
        init_module="widget_instructions",
        lab_sources=PROJECT_LAB_SOURCE_TEMPLATE,
        inventory_tables=INVENTORY_TABLES_TEMPLATE,
        example_host_id=EXAMPLE_HOST_ID,
    )
    text = "\n".join(_COMMENTED.sub("", line) for line in rendered.splitlines())
    return tomli.loads(text)


def test_the_settings_template_names_the_example_host_from_the_constant() -> None:
    rendered = SETTINGS_TEMPLATE.format(
        name="widget",
        version="0.1.0",
        init_module="widget_instructions",
        lab_sources=PROJECT_LAB_SOURCE_TEMPLATE,
        inventory_tables=INVENTORY_TABLES_TEMPLATE,
        example_host_id=EXAMPLE_HOST_ID,
    )
    assert f'#hosts = "{EXAMPLE_HOST_ID}"' in rendered


def test_uncommented_template_is_settings_model_valid() -> None:
    model = SettingsModel.model_validate(_uncommented())
    assert model.name == "widget"
    # spot-check each section survived into the model, not just parsed
    assert model.lab is not None
    assert [(s.backend, s.model_extra) for s in model.lab.sources] == [
        ("json", {"paths": ["lab_data"]})
    ]
    assert model.reservations.backend == "none"
    assert "nightly" in model.coverage.tiers
    assert model.docker.images[0].name == "widget-test"
    assert model.host_preferences[".*"]["term"] == ["ssh", "telnet"]
    assert model.os_profiles["my-os"].base == "unix"
    assert model.inventory is not None
    assert model.inventory.model_extra["path"] == "lab_data/inventory.json"
    assert model.inventory.model_extra["supplies"] == ["ip"]
    assert model.creds is not None
    assert model.creds.model_extra["path"] == "lab_data/creds.json"


def test_template_mentions_every_top_level_settings_field() -> None:
    data = _uncommented()
    model_fields = set(SettingsModel.model_fields)
    assert model_fields - set(data) == _OMITTED_TOP_LEVEL
    assert set(data) <= model_fields  # no keys the model doesn't know


def test_template_mentions_every_fixed_section_field() -> None:
    data = _uncommented()
    for section, (spec, omitted) in _SECTION_SPECS.items():
        assert set(spec.model_fields) - set(data[section]) == omitted, section
        assert set(data[section]) <= set(spec.model_fields), section


def test_template_shows_every_coverage_tier_field_and_the_unit_toolchain() -> None:
    """One tier of each kind, so every tier field shows where it is legal; the unit tier
    carries its own toolchain table with every field."""
    tiers = _uncommented()["coverage"]["tiers"]
    shown = set().union(*(set(tier) for tier in tiers.values()))
    assert shown == set(CoverageTierSpec.model_fields)
    assert set(tiers["unit"]["toolchain"]) == set(CoverageTierToolchainSpec.model_fields)


def test_lab_template_parses_through_the_runtime_parsers_and_joins_its_siblings(tmp_path) -> None:
    """The scaffolded files are accepted by the SAME parsers and join the loader uses."""
    from otto.creds.json_store import _JsonCredsStore
    from otto.host.specs import UnixHostSpec
    from otto.inventory import CredsOverlay, JsonInventory, resolve_host_entry
    from otto.labs.json_repository import parse_elements, parse_lab_entries, parse_lab_sections
    from otto.models.lab import HOISTED_HOST_KEYS

    sections = parse_lab_sections(LAB_JSON_TEMPLATE, "lab.json")
    entries = parse_lab_entries(sections["labs"], "lab.json")
    (element,) = parse_elements(sections["elements"], "lab.json")
    assert entries["example_lab"].resources == {EXAMPLE_HOST_ID}
    assert element.matches("example_lab")
    (tmp_path / "inventory.json").write_text(json.dumps(INVENTORY_JSON_TEMPLATE))
    (tmp_path / "creds.json").write_text(json.dumps(CREDS_JSON_TEMPLATE))
    inventory = CredsOverlay(
        JsonInventory(tmp_path / "inventory.json", supplies=["ip"]),
        store=_JsonCredsStore(tmp_path / "creds.json"),
    )
    resolved = resolve_host_entry(
        element.hosts[0], inventory=inventory, element=element.to_element()
    ).host_data
    spec = UnixHostSpec.model_validate(resolved)
    assert spec.ip == "192.0.2.1"
    assert EXAMPLE_HOST_ENTRY["inventory"] == EXAMPLE_INVENTORY_KEY
    assert EXAMPLE_INVENTORY_KEY != EXAMPLE_HOST_ID  # a key is the machine's name, never an otto id
    # `element`/`element_id`/`labs` are element-level in v2; not `resources`
    # (it came back to the host entry with spec 2026-08-28
    # three-level-reservations, so it is no longer a hoisted key). Driven off
    # the live set, so this follows the rule rather than restating it.
    assert set(EXAMPLE_HOST_ENTRY) & HOISTED_HOST_KEYS == set()


def test_lab_readme_documents_the_v2_shape_and_the_migration() -> None:
    """The scaffolded README is the first lab-file reference a user reads."""
    for section in ("## The `labs` table", "## Fields in the example element"):
        assert section in LAB_README_TEMPLATE
    for field in ("`resources`", "`metadata`", "`labs`", "`name`", "`id`", "`hosts`"):
        assert field in LAB_README_TEMPLATE
    # The hard cutover has to be named, not implied — a reader arriving from a
    # v1 project needs to be told where their `hosts` array went.
    assert "lab/migrating.html#migrating-from-the-hosts-array" in LAB_README_TEMPLATE
    assert "are NOT host fields" in LAB_README_TEMPLATE
    for phrase in ("inventory.json", "creds.json", "inventory key", "lab.json over"):
        assert phrase in LAB_README_TEMPLATE


def test_both_lab_readmes_end_by_probing_each_unix_host_after_listing_them() -> None:
    """The README's last next step, after listing the hosts, is probing each Unix host."""
    for readme in (LAB_README_TEMPLATE, INLINE_LAB_README_TEMPLATE):
        steps = readme.split("## Where to go next", 1)[1]
        listed = steps.index(f"`otto lab show {EXAMPLE_LAB_NAME} --depth 1`")
        probed = steps.index(f"`{EXAMPLE_PROBE_COMMAND}`")
        assert listed < probed
        assert "BusyBox included" in steps[listed:]
        assert "configuration/lab/probing-hosts.html" in steps[listed:]


def test_inline_lab_template_differs_from_the_referenced_one_only_in_the_host_and_comments() -> (
    None
):
    from otto.models.lab import HOISTED_HOST_KEYS

    assert INLINE_LAB_JSON_TEMPLATE["labs"] == LAB_JSON_TEMPLATE["labs"]
    assert INLINE_HOST_ENTRY["ip"] == INVENTORY_JSON_TEMPLATE[EXAMPLE_INVENTORY_KEY]["ip"]
    assert INLINE_HOST_ENTRY["creds"] == CREDS_JSON_TEMPLATE[EXAMPLE_INVENTORY_KEY]
    assert "inventory" not in INLINE_HOST_ENTRY
    assert set(INLINE_HOST_ENTRY) & HOISTED_HOST_KEYS == set()
    assert INVENTORY_TABLES_TEMPLATE.endswith('path = "lab_data/creds.json"\n')


def test_commented_inventory_tables_uncomment_to_the_default_tables() -> None:
    # The inline render comments the [inventory]/[creds] tables the template's
    # way (#key), so the drift test's uncommenting restores exactly the default.
    from otto.init.areas import _commented

    def uncommented(tables: str) -> dict:
        rendered = SETTINGS_TEMPLATE.format(
            name="widget",
            version="0.1.0",
            init_module="widget_instructions",
            lab_sources=PROJECT_LAB_SOURCE_TEMPLATE,
            inventory_tables=tables,
            example_host_id=EXAMPLE_HOST_ID,
        )
        return tomli.loads("\n".join(_COMMENTED.sub("", line) for line in rendered.splitlines()))

    inline = _commented(INVENTORY_TABLES_TEMPLATE)
    assert "#[inventory]" in inline
    assert "#[creds]" in inline
    assert uncommented(inline) == uncommented(INVENTORY_TABLES_TEMPLATE)


def test_the_settings_template_names_every_builtin_profile():
    for name in [*registered_host_specs(builtins_only=True), *BUILTIN_PROFILES]:
        assert f'"{name}"' in SETTINGS_TEMPLATE, name


def test_settings_template_validates_both_ways() -> None:
    # {lab_sources} filled each way: the example source, or a reference with the
    # example commented out. Uncommented, the reference keeps the example after it.
    from otto.init.areas import _commented, lab_sources_block
    from otto.init.config import LabSourceArg

    def model(lab_sources: str, tables: str) -> SettingsModel:
        rendered = SETTINGS_TEMPLATE.format(
            name="widget",
            version="0.1.0",
            init_module="widget_instructions",
            lab_sources=lab_sources,
            inventory_tables=tables,
            example_host_id=EXAMPLE_HOST_ID,
        )
        assert tomli.loads(rendered)  # valid as written, too
        text = "\n".join(_COMMENTED.sub("", line) for line in rendered.splitlines())
        return SettingsModel.model_validate(tomli.loads(text))

    assert lab_sources_block(None) == PROJECT_LAB_SOURCE_TEMPLATE
    plain = model(lab_sources_block(None), INVENTORY_TABLES_TEMPLATE)
    assert [s.backend for s in plain.lab.sources] == ["json"]
    reference = lab_sources_block(LabSourceArg(name="site-labs", path="/srv/labs"))
    written = tomli.loads(reference)
    assert written == {"lab": {"sources": [{"key": "site-labs"}]}}
    both = model(reference, _commented(INVENTORY_TABLES_TEMPLATE))
    assert [(s.backend, s.model_extra) for s in both.lab.sources] == [
        (None, {"key": "site-labs"}),
        ("json", {"paths": ["lab_data"]}),
    ]


def _section(text: str, header: str) -> str:
    """The comment block of SETTINGS_TEMPLATE from *header* to the next `# ---` banner."""
    start = text.index(header)
    end = text.find("\n# ---", start + len(header))
    return text[start : end if end != -1 else len(text)]


def test_the_scaffold_says_a_declared_product_or_dev_tool_needs_the_project_table() -> None:
    """#1515: bootstrap refuses a declared product or dev tool with no [project]
    table, so the scaffold names that condition, not only a provider."""
    project = _section(SETTINGS_TEMPLATE, "# --- [project]")
    assert "declares a product or dev tool" in project
    assert "REQUIRED" in project
    declared = _section(SETTINGS_TEMPLATE, "# --- Products and dev tools")
    assert "requires the [project]" in declared


def test_the_scaffold_teaches_the_list_files_not_the_deprecated_arrays() -> None:
    """#2118: the arrays are deprecated, so no line of the template declares one,
    commented or not; the products section names the two list files."""
    assert "[[products]]" not in SETTINGS_TEMPLATE
    assert "[[dev_tools]]" not in SETTINGS_TEMPLATE
    declared = _section(SETTINGS_TEMPLATE, "# --- Products and dev tools")
    assert ".otto/products.jsonnet" in declared
    assert ".otto/dev_tools.jsonnet" in declared


def test_uncommented_template_compiles_as_the_loader_compiles_it(tmp_path) -> None:
    """Every commented key enabled at once still loads: no list is declared in two places."""
    from otto.config.project import compile_settings

    compiled = compile_settings(_uncommented(), tmp_path)
    assert compiled.declared_sources == {}
    assert compiled.declared_products == []
    assert compiled.declared_import_paths == [tmp_path / "lab_data" / "lib"]
