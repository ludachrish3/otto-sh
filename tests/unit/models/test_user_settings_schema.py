"""The exported user-settings schema checks ``~/.otto/settings.toml``, its lab sources included."""

import re

import pytest
import tomli
from jsonschema import Draft202012Validator

from otto.models.jsonschema import build_schemas
from otto.models.settings import USER_LAB_SOURCE_NAME_PATTERN, UserSettingsModel
from tests._fixtures.paths import CHECKOUT_ROOT

_SETTINGS_PAGE = CHECKOUT_ROOT / "docs" / "configuration" / "settings.md"


def _user_file_example() -> dict:
    """The TOML example under the settings page's "User-level settings" heading, parsed."""
    page = _SETTINGS_PAGE.read_text()
    section = page[page.index("### User-level settings") :]
    block = re.search(r"```toml\n(.*?)```", section, re.DOTALL)
    assert block is not None, "the User-level settings section lost its TOML example"
    return tomli.loads(block.group(1))


@pytest.fixture(scope="module")
def validator() -> Draft202012Validator:
    schema = build_schemas(builtins_only=True)["user-settings"]
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _errors(validator: Draft202012Validator, doc: dict) -> list[str]:
    return [e.message for e in validator.iter_errors(doc)]


def _failed_rules(validator: Draft202012Validator, doc: dict) -> set[str]:
    """The JSON Schema keywords *doc* fails, its nested failures included."""
    rules: set[str] = set()
    stack = list(validator.iter_errors(doc))
    while stack:
        error = stack.pop()
        rules.add(str(error.validator))
        stack.extend(error.context or [])
    return rules


def test_user_settings_is_an_exported_document():
    doc = build_schemas(builtins_only=True)["user-settings"]
    assert doc["title"] == "otto user settings.toml"
    assert doc["$id"].endswith("/user-settings.schema.json")


def test_the_documented_user_file_validates(validator):
    example = _user_file_example()
    assert "lab" in example, "the example should show a [[lab.sources]] entry"
    assert _errors(validator, example) == []


def test_a_lab_source_with_no_name_is_rejected(validator):
    doc = {"lab": {"sources": [{"backend": "json", "paths": ["~/labs"]}]}}
    assert _failed_rules(validator, doc) == {"required"}


@pytest.mark.parametrize("name", ["Site", "1labs", "site labs", ""])
def test_a_lab_source_name_outside_the_pattern_is_rejected(validator, name):
    assert not re.fullmatch(USER_LAB_SOURCE_NAME_PATTERN, name)
    doc = {"lab": {"sources": [{"name": name, "backend": "json", "paths": ["~/labs"]}]}}
    assert _failed_rules(validator, doc) == {"pattern"}


def test_a_lab_source_keeps_its_backend_options(validator):
    doc = {"lab": {"sources": [{"name": "cmdb", "backend": "netbox", "url": "https://x"}]}}
    assert _errors(validator, doc) == []


def test_a_reference_is_rejected_in_the_user_file(validator):
    # A project references a user source with `key`; the user file only declares.
    doc = {"lab": {"sources": [{"name": "site-labs", "key": "site-labs"}]}}
    assert _failed_rules(validator, doc) == {"required"}


def test_an_unknown_top_level_table_is_rejected(validator):
    assert _failed_rules(validator, {"reservations": {"backend": "json"}}) == {
        "additionalProperties"
    }


def test_an_unknown_key_in_the_lab_table_is_rejected(validator):
    doc = {"lab": {"backend": "json", "sources": [{"name": "a", "backend": "json"}]}}
    assert _failed_rules(validator, doc) == {"additionalProperties"}


def test_the_model_still_keeps_a_malformed_lab_table_unjudged():
    # The schema documents [lab]; loading the file still does not judge it.
    UserSettingsModel.model_validate({"lab": {"sources": [{"backend": "json"}], "junk": 1}})
