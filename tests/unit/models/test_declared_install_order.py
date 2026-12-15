"""The ``install_order`` key of a ``[[products]]`` entry: parse, refusal, stamping, schema."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from otto.host.product import PRODUCT_KIND_BUILDER, ShellProduct
from otto.models.jsonschema import build_schemas
from otto.models.settings import DeclaredEntrySpec

MOD = "tests.unit.models.test_declared_install_order"


class FiveProduct(ShellProduct):
    install_order = 5


class _Host:
    id = "h1"
    default_dest_dir = Path("/opt/stage")
    cached_login_home = None


def _build(**keys):
    spec = DeclaredEntrySpec.model_validate({"name": "a", "artifact": "x.bin", **keys})
    entry = spec.to_runtime(owner="r1", base_dir=Path("/sut"), seam="products")
    return PRODUCT_KIND_BUILDER.build([entry], _Host())[0]


def test_default_is_zero():
    assert _build(kind="shell").install_order == 0


def test_settings_value_wins():
    assert _build(kind="shell", install_order=2).install_order == 2


def test_negative_allowed():
    assert _build(kind="shell", install_order=-1).install_order == -1


def test_class_default_kept_when_unset():
    assert _build(**{"class": f"{MOD}:FiveProduct"}).install_order == 5
    assert _build(**{"class": f"{MOD}:FiveProduct"}, install_order=1).install_order == 1


@pytest.mark.parametrize("bad", [True, "1", 1.5])
def test_non_integer_refused_naming_the_entry(bad):
    with pytest.raises(ValidationError, match="entry 'a': install_order must be an integer"):
        DeclaredEntrySpec(name="a", kind="shell", install_order=bad)


def test_not_a_kind_param():
    spec = DeclaredEntrySpec(name="a", kind="shell", install_order=3, artifact="x")
    entry = spec.to_runtime(owner="r1", base_dir=Path("/sut"), seam="products")
    assert "install_order" not in entry.params
    assert entry.install_order == 3


def test_dev_tool_refused():
    spec = DeclaredEntrySpec(name="a", kind="shell", install_order=3)
    with pytest.raises(
        ValueError, match=r"entry 'a': install_order is for products only, not dev_tools"
    ):
        spec.to_runtime(owner="r1", base_dir=Path("/sut"), seam="dev_tools")


def test_schema_export_has_key():
    settings = build_schemas()["settings"]
    prop = settings["$defs"]["DeclaredEntrySpec"]["properties"]["install_order"]
    assert "integer" in str(prop)


def test_explicit_none_is_the_unset_value():
    spec = DeclaredEntrySpec(name="a", kind="shell", install_order=None)
    assert spec.install_order is None


def _item_def(settings: dict, array: str) -> dict:
    ref = settings["properties"][array]["items"]["$ref"].rsplit("/", 1)[-1]
    return settings["$defs"][ref]


def test_the_schema_refuses_install_order_on_a_dev_tool():
    """An editor flags the key as typed: the dev_tools entry schema forbids it."""
    settings = build_schemas()["settings"]
    assert _item_def(settings, "dev_tools")["properties"]["install_order"] is False
    assert "integer" in str(_item_def(settings, "products")["properties"]["install_order"])


def test_a_dev_tools_entry_with_install_order_fails_at_parse():
    from otto.models.settings import DevToolEntrySpec

    with pytest.raises(
        ValidationError, match=r"entry 't': install_order is for products only, not dev_tools"
    ):
        DevToolEntrySpec.model_validate({"name": "t", "kind": "shell", "install_order": 1})


def test_a_dev_tools_entry_without_it_parses_as_before():
    from otto.models.settings import DevToolEntrySpec

    spec = DevToolEntrySpec.model_validate({"name": "t", "kind": "shell", "artifact": "x"})
    entry = spec.to_runtime(owner="r1", base_dir=Path("/sut"), seam="dev_tools")
    assert entry.install_order is None
    assert entry.params == {"artifact": "x"}
