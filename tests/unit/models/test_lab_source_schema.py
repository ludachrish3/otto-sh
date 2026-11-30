"""The settings schema documents a ``[[lab.sources]]`` entry's two shapes."""

import re

from otto.models.jsonschema import build_schemas
from otto.models.settings import USER_LAB_SOURCE_NAME_PATTERN


def _lab_source_def(doc: dict) -> dict:
    return doc["$defs"]["LabSourceSpec"]


def test_settings_schema_documents_the_reference_shape():
    spec = _lab_source_def(build_schemas(builtins_only=True)["settings"])
    assert spec["properties"]["key"]["pattern"] == f"^{USER_LAB_SOURCE_NAME_PATTERN}$"
    assert {"required": ["backend"]} in spec["oneOf"]
    ref = next(s for s in spec["oneOf"] if s.get("required") == ["key"])
    assert ref["not"] == {"required": ["backend"]}
    assert ref["maxProperties"] == 1


def test_reference_key_pattern_is_anchored():
    pattern = _lab_source_def(build_schemas(builtins_only=True)["settings"])["properties"]["key"]
    assert re.search(pattern["pattern"], "site-labs")
    assert not re.search(pattern["pattern"], "Site Labs")
