"""A ``class = "pkg.mod:Sub"`` entry builds the named kind-class subclass from its keys."""

from pathlib import Path

import pytest

from otto.declared import DeclaredEntry, KindBuilder
from otto.host import shell_kind
from otto.host.dev_tool import DEV_TOOL_KIND_BUILDER, DEV_TOOL_KINDS, ShellTool
from otto.host.product import PRODUCT_KIND_BUILDER, PRODUCT_KINDS, ShellProduct
from tests._fixtures import class_products

MOD = "tests._fixtures.class_products"


class _Host:
    id = "h1"
    default_dest_dir = Path("/opt/stage")
    cached_login_home = None


def _entry(cls, *, seam="products", match=None, kind=None, **params):
    params.setdefault("artifact", "build/fw.bin")
    return DeclaredEntry(
        name="fw",
        kind=kind,
        seam=seam,
        owner="r1",
        base_dir=Path("/sut"),
        params=params,
        cls=cls,
        match=match or {},
    )


def test_a_class_entry_builds_the_named_subclass_with_the_shell_keys():
    built = PRODUCT_KIND_BUILDER.build(
        [_entry(f"{MOD}:OverridesInstall", stage_dir="/opt/fw", check="test -f x")], _Host()
    )[0]
    assert type(built) is class_products.OverridesInstall
    assert (built.artifact, built.stage_dir, built.check_cmd) == (
        Path("/sut/build/fw.bin"),
        Path("/opt/fw"),
        "test -f x",
    )
    assert (built.kind, built.origin, built.owner) == (f"{MOD}:OverridesInstall", "declared", "r1")


def test_a_dev_tools_class_entry_lands_through_the_dev_tool_registry():
    built = DEV_TOOL_KIND_BUILDER.build(
        [_entry(f"{MOD}:ToolOverridesInstall", seam="dev_tools", check="test -x p")], _Host()
    )[0]
    assert type(built) is class_products.ToolOverridesInstall
    assert isinstance(built, ShellTool)
    assert built.check_cmd == "test -x p"


def test_a_product_class_in_dev_tools_is_told_to_subclass_the_tool_class():
    with pytest.raises(
        ValueError,
        match=rf"\[\[dev_tools\]\] 'fw': class '{MOD}:OverridesInstall' subclasses ShellProduct, "
        r"which is not a dev-tool class; subclass otto\.host\.ShellTool",
    ):
        DEV_TOOL_KIND_BUILDER.build([_entry(f"{MOD}:OverridesInstall", seam="dev_tools")], _Host())


def test_a_tool_class_in_products_is_told_to_subclass_the_product_class():
    with pytest.raises(
        ValueError,
        match=rf"\[\[products\]\] 'fw': class '{MOD}:ToolOverridesInstall' subclasses ShellTool, "
        r"which is not a product class; subclass otto\.host\.ShellProduct",
    ):
        PRODUCT_KIND_BUILDER.build([_entry(f"{MOD}:ToolOverridesInstall")], _Host())


def test_a_class_that_still_uses_the_removed_name_is_refused_with_the_fix():
    with pytest.raises(ValueError, match="DeclaredProduct was removed") as caught:
        PRODUCT_KIND_BUILDER.build([_entry("tests._fixtures.class_products_removed:Old")], _Host())
    assert str(caught.value) == (
        "[[products]] 'fw': class 'tests._fixtures.class_products_removed:Old' — "
        "DeclaredProduct was removed in otto 0.21.0: subclass otto.host.ShellProduct for a "
        "[[products]] class, or otto.host.ShellTool for a [[dev_tools]] class"
    )


def test_a_class_whose_dataclass_definition_raises_is_a_named_refusal():
    with pytest.raises(
        ValueError,
        match=r"\[\[products\]\] 'fw': class 'tests\._fixtures\.class_products_bad_dataclass:Bad' "
        r"— non-default argument 'second' follows default argument",
    ):
        PRODUCT_KIND_BUILDER.build(
            [_entry("tests._fixtures.class_products_bad_dataclass:Bad")], _Host()
        )


def test_a_field_on_a_class_without_dataclass_is_refused_saying_so():
    with pytest.raises(
        ValueError,
        match=rf"\[\[products\]\] 'fw': class '{MOD}:Undecorated': 'slot' is annotated on "
        r"Undecorated, which is not a dataclass.*@dataclass\(kw_only=True\)",
    ):
        PRODUCT_KIND_BUILDER.build([_entry(f"{MOD}:Undecorated", slot=2)], _Host())


def test_a_class_without_dataclass_still_builds_when_no_key_names_its_annotations():
    built = PRODUCT_KIND_BUILDER.build([_entry(f"{MOD}:Undecorated")], _Host())[0]
    assert type(built) is class_products.Undecorated


@pytest.mark.parametrize(
    ("seam", "attr"), [("products", "RequiredField"), ("dev_tools", "ToolRequiredField")]
)
def test_a_required_field_on_a_kw_only_subclass_is_read(seam, attr):
    builder = PRODUCT_KIND_BUILDER if seam == "products" else DEV_TOOL_KIND_BUILDER
    built = builder.build([_entry(f"{MOD}:{attr}", seam=seam, channel="beta")], _Host())[0]
    assert built.channel == "beta"


def test_subclass_fields_are_set_from_the_entry_by_annotation():
    built = PRODUCT_KIND_BUILDER.build(
        [
            _entry(
                f"{MOD}:WithFields",
                slot=3,
                label="rev2",
                strict=True,
                extra_dir="/var/x",
                tags=["a", "b"],
                whatever={"k": 1},
            )
        ],
        _Host(),
    )[0]
    assert (built.slot, built.label, built.strict) == (3, "rev2", True)
    assert built.extra_dir == Path("/var/x")
    assert built.tags == ["a", "b"]
    assert built.whatever == {"k": 1}  # an annotation the mapping does not know passes through


def test_a_subclass_field_with_a_default_may_be_omitted():
    built = PRODUCT_KIND_BUILDER.build([_entry(f"{MOD}:WithFields")], _Host())[0]
    assert (built.slot, built.label, built.tags) == (0, "none", [])


@pytest.mark.parametrize(
    ("params", "fragment"),
    [
        ({"slot": "3"}, r"'slot' must be an integer, got '3'"),
        ({"slot": True}, r"'slot' must be an integer, got True"),
        ({"label": 3}, r"'label' must be a string, got 3"),
        ({"strict": "yes"}, r"'strict' must be a bool, got 'yes'"),
        ({"extra_dir": 7}, r"'extra_dir' must be a path string, got 7"),
        ({"tags": "a"}, r"'tags' must be a list of strings, got 'a'"),
    ],
)
def test_a_subclass_field_of_the_wrong_shape_is_refused_naming_entry_and_field(params, fragment):
    with pytest.raises(
        ValueError, match=rf"\[\[products\]\] 'fw': class '{MOD}:WithFields': {fragment}"
    ):
        PRODUCT_KIND_BUILDER.build([_entry(f"{MOD}:WithFields", **params)], _Host())


def test_an_unknown_key_is_refused_listing_the_classs_valid_keys():
    with pytest.raises(ValueError, match="unknown param") as e:
        PRODUCT_KIND_BUILDER.build([_entry(f"{MOD}:WithFields", bogus=1)], _Host())
    text = str(e.value)
    assert text.startswith(
        f"[[products]] 'fw': class '{MOD}:WithFields' got unknown param(s): ['bogus']; valid: "
    )
    assert (
        "artifact, stage_dir, install_dir, install, uninstall, check, cov_dir, "
        "debug_log_globs, instrumented" in text
    )
    assert text.endswith(", slot, label, strict, extra_dir, tags, whatever")


def test_string_annotations_and_a_classvar_do_not_defeat_field_mapping():
    built = PRODUCT_KIND_BUILDER.build(
        [_entry("tests._fixtures.class_products_future:Stringy", slot=4)], _Host()
    )[0]
    assert (built.slot, built.LIMIT) == (4, 3)


def test_an_init_false_field_is_never_settable_from_the_entry():
    ok = PRODUCT_KIND_BUILDER.build([_entry(f"{MOD}:WithComputed", slot=2)], _Host())[0]
    assert (ok.slot, ok.computed) == (2, 0)
    with pytest.raises(ValueError, match="unknown param") as e:
        PRODUCT_KIND_BUILDER.build([_entry(f"{MOD}:WithComputed", computed=1)], _Host())
    assert str(e.value).endswith(", slot")


def test_a_colonless_class_path_is_refused_naming_the_entry_and_the_path():
    with pytest.raises(ValueError, match=r"\[\[products\]\] 'fw': class 'nocolon' — "):
        PRODUCT_KIND_BUILDER.build([_entry("nocolon")], _Host())


def test_a_required_subclass_field_left_unset_is_refused_naming_it():
    with pytest.raises(
        ValueError,
        match=rf"\[\[products\]\] 'fw': class '{MOD}:RequiredField' requires a 'channel' key",
    ):
        PRODUCT_KIND_BUILDER.build([_entry(f"{MOD}:RequiredField")], _Host())


def test_an_import_failure_is_refused_naming_the_entry_and_the_path():
    with pytest.raises(
        ValueError,
        match=r"\[\[products\]\] 'fw': class 'no_such_pkg.mod:Thing' — "
        r"No module named 'no_such_pkg'",
    ):
        PRODUCT_KIND_BUILDER.build([_entry("no_such_pkg.mod:Thing")], _Host())


def test_a_missing_attribute_is_refused_naming_the_entry_and_the_path():
    with pytest.raises(ValueError, match=rf"\[\[products\]\] 'fw': class '{MOD}:Nope' — .*Nope"):
        PRODUCT_KIND_BUILDER.build([_entry(f"{MOD}:Nope")], _Host())


@pytest.mark.parametrize("attr", ["NotAProduct", "not_a_class"])
def test_something_that_is_not_a_kind_class_subclass_is_refused(attr):
    with pytest.raises(
        ValueError,
        match=rf"\[\[products\]\] 'fw': class '{MOD}:{attr}' is not a subclass of a product "
        r"kind class \(got .*\); subclass one of: otto\.host\.ShellProduct, "
        r"otto\.host\.KmodProduct, otto\.host\.DockerImageProduct, otto\.host\.EmbeddedProduct$",
    ):
        PRODUCT_KIND_BUILDER.build([_entry(f"{MOD}:{attr}")], _Host())


def test_a_class_entry_fails_every_ingest_even_when_the_match_misses():
    entry = _entry("no_such_pkg.mod:Thing", match={"id": "matches-no-host"})
    with pytest.raises(ValueError, match=r"No module named 'no_such_pkg'"):
        PRODUCT_KIND_BUILDER.build([entry], _Host())


def test_a_non_subclass_fails_every_ingest_even_when_the_match_misses():
    entry = _entry(f"{MOD}:NotAProduct", match={"id": "matches-no-host"})
    with pytest.raises(ValueError, match=r"is not a subclass of a product kind class"):
        PRODUCT_KIND_BUILDER.build([entry], _Host())


def test_the_shell_kind_and_the_class_route_build_the_same_product_from_the_same_keys():
    params = {
        "stage_dir": "/opt/fw",
        "install": "make {name}",
        "check": "test -f {cov_dir}/x",
        "cov_dir": "/var/cov",
        "debug_log_globs": ["*.log"],
        "instrumented": False,
    }
    via_kind = DeclaredEntry(
        name="fw",
        kind="shell",
        seam="products",
        owner="r1",
        base_dir=Path("/sut"),
        params={"artifact": "build/fw.bin", **params},
    )
    via_class = _entry("otto.host.product:ShellProduct", **params)
    a = PRODUCT_KIND_BUILDER.build([via_kind], _Host())[0]
    b = PRODUCT_KIND_BUILDER.build([via_class], _Host())[0]
    assert type(a) is type(b) is ShellProduct
    assert {k: v for k, v in vars(a).items() if k not in ("kind", "source_entry")} == {
        k: v for k, v in vars(b).items() if k not in ("kind", "source_entry")
    }
    assert (a.kind, b.kind) == ("shell", "otto.host.product:ShellProduct")
    assert a.plan(_Host()) == b.plan(_Host())


def test_each_seam_has_its_own_class_factory():
    assert PRODUCT_KIND_BUILDER.class_factory() is shell_kind.build_product_class
    assert DEV_TOOL_KIND_BUILDER.class_factory() is shell_kind.build_dev_tool_class


def test_each_seam_has_its_own_class_resolver():
    assert PRODUCT_KIND_BUILDER.class_resolver() is shell_kind.resolve_product_class
    assert DEV_TOOL_KIND_BUILDER.class_resolver() is shell_kind.resolve_dev_tool_class


def test_the_registries_record_the_module_that_built_them():
    # The kind registries are plain Registry constructions in their seam modules,
    # so the engine records each seam module as the owner, not otto.declared.
    assert PRODUCT_KINDS.defined_in == "otto.host.product"
    assert DEV_TOOL_KINDS.defined_in == "otto.host.dev_tool"


def test_a_class_entry_without_an_artifact_is_refused_naming_the_class():
    entry = DeclaredEntry(
        name="fw",
        kind=None,
        seam="products",
        owner="r1",
        base_dir=Path("/sut"),
        params={},
        cls=f"{MOD}:OverridesInstall",
    )
    with pytest.raises(
        ValueError,
        match=rf"\[\[products\]\] 'fw': class '{MOD}:OverridesInstall' requires an 'artifact'",
    ):
        PRODUCT_KIND_BUILDER.build([entry], _Host())


# ── every kind class: the kind route and the class route are one parsing ─────


class _AnyHost:
    """A host every built-in kind accepts: module verbs, a binary loader, a stage dir."""

    id = "h1"
    default_dest_dir = Path("/opt/stage")
    cached_login_home = None

    def __init__(self):
        from unittest.mock import AsyncMock

        from otto.host.binary_loader import LlextHexLoader
        from otto.result import Result
        from otto.utils import Status

        self.loader = LlextHexLoader()
        self.load = AsyncMock(return_value=Result(status=Status.Success))
        self.unload = AsyncMock(return_value=Result(status=Status.Success))
        self.insmod = AsyncMock(return_value=Result(status=Status.Success))
        self.lsmod = AsyncMock(return_value=Result(status=Status.Success, value=[]))
        self.dev_tools: list = []
        self.products: list = []

    def configured_login_user(self):
        return "tester"


# stem -> (seam, kind, the keys a minimal entry of the kind needs)
_KINDS = {
    "Shell": ("products", "shell", {"artifact": "build/fw.bin", "install": "make {name}"}),
    "Kmod": ("products", "kmod", {"artifact": "build/m-1.ko", "params": "n={name}"}),
    "Docker": ("products", "docker_image", {"image": "app:1", "pull": True}),
    "Embedded": ("products", "embedded", {"artifact": "build/x.llext"}),
    "ShellTool": ("dev_tools", "shell", {"artifact": "build/p.bin", "check": "test -x p"}),
    "KmodTool": ("dev_tools", "kmod", {"artifact": "build/t.ko", "params": "debug=1"}),
    "KmodcovTool": ("dev_tools", "kmodcov", {"artifact": "build/otto_kmodcov.ko"}),
}
_STEMS = list(_KINDS)


def _builder(seam):
    return PRODUCT_KIND_BUILDER if seam == "products" else DEV_TOOL_KIND_BUILDER


def _kind_entry(stem, **extra):
    seam, kind, params = _KINDS[stem]
    return DeclaredEntry(
        name="fw",
        kind=kind,
        seam=seam,
        owner="r1",
        base_dir=Path("/sut"),
        params={**params, **extra},
    )


def _class_entry(stem, prefix, **extra):
    seam, _kind, params = _KINDS[stem]
    return DeclaredEntry(
        name="fw",
        kind=None,
        seam=seam,
        owner="r1",
        base_dir=Path("/sut"),
        params={**params, **extra},
        cls=f"{MOD}:{prefix}{stem}",
    )


def _fields(obj):
    return {k: v for k, v in vars(obj).items() if k not in ("kind", "source_entry")}


def _build_one(entry, host=None):
    return _builder(entry.seam).build([entry], host or _AnyHost())[0]


def _refusal(entry, host=None):
    with pytest.raises(ValueError, match=r"\[\[") as caught:
        _build_one(entry, host)
    return str(caught.value)


@pytest.mark.parametrize("stem", _STEMS)
def test_each_kind_and_an_empty_subclass_build_the_same_fields_and_plan(stem):
    host = _AnyHost()
    a = _build_one(_kind_entry(stem), host)
    b = _build_one(_class_entry(stem, "Empty"), host)
    assert type(a) is class_products.KIND_CLASSES[stem]
    assert type(b) is getattr(class_products, f"Empty{stem}")
    assert _fields(a) == _fields(b)
    assert a.plan(host) == b.plan(host)


@pytest.mark.parametrize("stem", _STEMS)
def test_an_unknown_key_is_refused_alike_on_both_routes_but_for_the_entrys_name(stem):
    kind_text = _refusal(_kind_entry(stem, bogus=1))
    class_text = _refusal(_class_entry(stem, "Empty", bogus=1))
    _seam, kind, _params = _KINDS[stem]
    assert "unknown param(s): ['bogus']" in kind_text
    assert kind_text.replace(f"kind {kind!r}", "<entry>") == class_text.replace(
        f"class '{MOD}:Empty{stem}'", "<entry>"
    )


@pytest.mark.parametrize("stem", _STEMS)
def test_an_added_defaulted_field_is_read_or_defaulted_on_each_kind(stem):
    assert _build_one(_class_entry(stem, "Defaulted")).slot == 7
    assert _build_one(_class_entry(stem, "Defaulted", slot=3)).slot == 3


@pytest.mark.parametrize("stem", _STEMS)
def test_an_added_field_is_listed_among_the_valid_keys_on_each_kind(stem):
    text = _refusal(_class_entry(stem, "Defaulted", bogus=1))
    assert text.endswith(", slot")


@pytest.mark.parametrize("stem", _STEMS)
def test_an_added_required_field_is_read_and_required_on_each_kind(stem):
    assert _build_one(_class_entry(stem, "Required", channel="beta")).channel == "beta"
    seam = _KINDS[stem][0]
    assert _refusal(_class_entry(stem, "Required")) == (
        f"[[{seam}]] 'fw': class '{MOD}:Required{stem}' requires a 'channel' key"
    )


@pytest.mark.parametrize("stem", _STEMS)
def test_a_wrong_typed_added_field_is_refused_naming_the_entry_on_each_kind(stem):
    seam = _KINDS[stem][0]
    assert _refusal(_class_entry(stem, "Defaulted", slot="x")) == (
        f"[[{seam}]] 'fw': class '{MOD}:Defaulted{stem}': 'slot' must be an integer, got 'x'"
    )
    assert _refusal(_class_entry(stem, "Required", channel=3)) == (
        f"[[{seam}]] 'fw': class '{MOD}:Required{stem}': 'channel' must be a string, got 3"
    )


@pytest.mark.parametrize("stem", _STEMS)
def test_a_class_entry_lists_its_class_path_as_its_kind(stem):
    from otto.host.listing import _kind_cell

    entry = _class_entry(stem, "Empty")
    built = _build_one(entry)
    assert built.kind == f"{MOD}:Empty{stem}"
    assert _kind_cell(built) == f"{MOD}:Empty{stem}"
    assert entry.kind_label == f"{MOD}:Empty{stem}"


def test_an_embedded_subclass_on_a_host_without_a_loader_is_refused_as_the_kind_is():
    host = _AnyHost()
    host.loader = None
    kind_text = _refusal(_kind_entry("Embedded"), host)
    class_text = _refusal(_class_entry("Embedded", "Empty"), host)
    assert "no binary loader" in kind_text
    assert kind_text.replace("kind 'embedded'", "<e>") == class_text.replace(
        f"class '{MOD}:EmptyEmbedded'", "<e>"
    )


@pytest.mark.parametrize("stem", ["Kmod", "KmodTool", "KmodcovTool"])
def test_a_kmod_subclass_on_a_host_without_module_verbs_is_refused_as_the_kind_is(stem):
    host = _AnyHost()
    host.lsmod = None
    kind_text = _refusal(_kind_entry(stem), host)
    class_text = _refusal(_class_entry(stem, "Empty"), host)
    kind = _KINDS[stem][1]
    assert "no load/unload/lsmod" in kind_text
    assert kind_text.replace(f"kind {kind!r}", "<e>") == class_text.replace(
        f"class '{MOD}:Empty{stem}'", "<e>"
    )


def test_a_kmodcov_subclass_still_runs_the_interface_check_at_build(tmp_path):
    ko = tmp_path / "otto_kmodcov.ko"
    ko.write_bytes(b"\x7fELF\x00version=1.0.0+kmodcov999\x00")
    text = _refusal(_class_entry("KmodcovTool", "Empty", artifact=str(ko)))
    assert text.startswith(
        f"[[dev_tools]] fw: {ko} reports 1.0.0+kmodcov999 (interface kmodcov999)"
    )


def _kmodcov_on(host, cls=None):
    from otto.host.kmod_tool_kind import KmodcovTool

    tool = (cls or KmodcovTool)(name="kc", artifact=Path("/sut/otto_kmodcov.ko"))
    host.dev_tools.append(tool)
    return tool


def test_a_kmod_subclass_with_module_coverage_binds_to_the_hosts_kmodcov_tool():
    from otto.host.kmod_tool_kind import check_kmodcov_bindings

    host = _AnyHost()
    product = _build_one(
        _entry(f"{MOD}:AlwaysResidentKmod", artifact="build/m.ko", coverage="module", match=None),
        host,
    )
    host.products.append(product)
    with pytest.raises(ValueError, match="needs otto_kmodcov"):
        check_kmodcov_bindings(host)
    _kmodcov_on(host)
    check_kmodcov_bindings(host)
    plan = product.plan(host)
    assert any("otto_kmodcov.ko" in line for line in plan.install)
    assert not plan.install_refused


@pytest.mark.asyncio
async def test_an_always_installed_kmod_subclass_still_reads_residency_from_the_module():
    host = _AnyHost()
    product = _build_one(
        _entry(f"{MOD}:AlwaysResidentKmod", artifact="build/m.ko", coverage="module"), host
    )
    assert await product.is_installed(host) is True
    loaded = await product._module_loaded(host)
    assert loaded.value is False


def test_a_consuming_kmod_plan_carries_the_lines_a_kmodcov_subclass_adds():
    host = _AnyHost()
    _kmodcov_on(host, class_products.KmodcovWithExtraStep)
    product = _build_one(_kind_entry("Kmod", coverage="module", params=""), host)
    plan = product.plan(host)
    assert "echo extra-kmodcov-step" in plan.install
    assert plan.install.index("echo extra-kmodcov-step") < len(plan.install) - 1


class _NoStageHost:
    """A host with no stage dir to name: every staging kind's plan refuses the install."""

    id = "h0"
    default_dest_dir = Path()
    cached_login_home = None
    loader = None
    dev_tools = ()

    def configured_login_user(self):
        return "tester"


@pytest.mark.parametrize(
    ("stem", "extra"),
    [
        ("Kmod", {}),
        ("Docker", {"image": "docker/app.tar", "pull": False}),
        ("Embedded", {}),
        ("KmodTool", {}),
        ("KmodcovTool", {}),
    ],
)
def test_each_kinds_refused_plan_says_so(stem, extra):
    host = _AnyHost()
    built = _build_one(_kind_entry(stem, **extra), host)
    assert built.plan(host).install_refused is False
    assert built.plan(_NoStageHost()).install_refused is True


def test_a_kmod_without_its_kmodcov_tool_plans_a_refused_install():
    host = _AnyHost()
    product = _build_one(_kind_entry("Kmod", coverage="module", params=""), host)
    assert product.plan(host).install_refused is True


@pytest.mark.parametrize("stem", ["Shell", "ShellTool", "KmodTool", "KmodcovTool"])
def test_planned_stage_dir_names_the_plans_directory_on_every_staging_class(stem):
    built = _build_one(_kind_entry(stem))
    assert built.planned_stage_dir(_AnyHost()) == "/opt/stage"
    assert built.planned_stage_dir(_NoStageHost()) is None


@pytest.mark.parametrize(
    ("stem", "extra", "expected"),
    [
        ("Embedded", {}, None),
        ("Docker", {}, None),
        ("Docker", {"image": "build/app.tar", "pull": False}, "/opt/stage"),
        ("Kmod", {}, "/opt/stage"),
    ],
    ids=["embedded", "docker-reference", "docker-tarball", "kmod"],
)
def test_planned_stage_dir_is_none_for_a_kind_that_stages_nothing(stem, extra, expected):
    """The load is the transfer (embedded) and a reference is pulled: no stage directory."""
    built = _build_one(_kind_entry(stem, **extra))
    assert built.planned_stage_dir(_AnyHost()) == expected


@pytest.mark.asyncio
async def test_a_provider_built_shell_subclass_defining_its_three_hooks_runs_and_plans():
    calls = []

    class _RunHost(_AnyHost):
        async def run(self, cmd, **kw):
            from otto.result import Result
            from otto.utils import Status

            calls.append(cmd)
            return Result(status=Status.Success)

    host = _RunHost()
    product = class_products.ProviderShell(artifact=Path("/sut/fw.bin"), name="fw")
    assert (await product.install(host)).is_ok
    assert (await product.uninstall(host)).is_ok
    assert await product.is_installed(host) is False
    assert calls == ["prov-install", "prov-uninstall"]
    plan = product.plan(host)
    assert plan.stage
    assert not plan.install_refused


# ── a kind registered with its class: a ``class =`` entry may subclass it ─────

EXT = "tests._fixtures.class_products_external"
UNIMPORTED = "tests._fixtures.class_products_unimported"


def _register_external(kind_class):
    from otto.host.product import register_product_kind
    from otto.registry import Ref

    register_product_kind("external", Ref(target=f"{EXT}:external_kind"), kind_class=kind_class)


@pytest.mark.parametrize("by_ref", [True, False], ids=["ref", "class"])
def test_a_class_entry_subclassing_a_registered_kind_class_is_built_as_that_kind(by_ref):
    from otto.registry import Ref
    from tests._fixtures import class_products_external as ext

    _register_external(Ref(target=f"{EXT}:ExternalProduct") if by_ref else ext.ExternalProduct)
    built = PRODUCT_KIND_BUILDER.build([_entry(f"{EXT}:SubOfExternal")], _Host())[0]
    assert type(built) is ext.SubOfExternal
    assert shell_kind.kind_class_of(ext.SubOfExternal) is ext.ExternalProduct
    assert shell_kind.product_kind_classes()["external"] is ext.ExternalProduct


def test_a_class_subclassing_no_kind_is_refused_naming_every_kind_by_its_facade_path():
    from otto.host.product import register_product_kind
    from otto.registry import Ref

    register_product_kind(
        "compose",
        Ref(target="otto.docker.compose_kind:_compose_kind"),
        kind_class=Ref(target="otto.docker.compose_kind:DockerComposeProduct"),
    )
    _register_external(Ref(target=f"{EXT}:ExternalProduct"))
    with pytest.raises(ValueError, match="is not a subclass") as caught:
        PRODUCT_KIND_BUILDER.build([_entry(f"{MOD}:NotAProduct")], _Host())
    assert str(caught.value).endswith(
        "subclass one of: otto.host.ShellProduct, otto.host.KmodProduct, "
        "otto.host.DockerImageProduct, otto.host.EmbeddedProduct, "
        f"otto.docker.DockerComposeProduct, {EXT}:ExternalProduct"
    )


def test_resolving_ordinary_class_entries_never_imports_an_unrelated_kind_module():
    import sys

    from otto.host.dev_tool import register_dev_tool_kind
    from otto.host.product import register_product_kind
    from otto.registry import Ref

    sys.modules.pop(UNIMPORTED, None)
    register_product_kind(
        "unimported",
        Ref(target=f"{UNIMPORTED}:unimported_kind"),
        kind_class=Ref(target=f"{UNIMPORTED}:UnimportedProduct"),
    )
    register_dev_tool_kind(
        "unimported",
        Ref(target=f"{UNIMPORTED}:unimported_kind"),
        kind_class=Ref(target=f"{UNIMPORTED}:UnimportedTool"),
    )
    PRODUCT_KIND_BUILDER.build([_entry(f"{MOD}:OverridesInstall")], _Host())
    DEV_TOOL_KIND_BUILDER.build(
        [_entry(f"{MOD}:ToolOverridesInstall", seam="dev_tools", check="test -x p")], _Host()
    )
    assert UNIMPORTED not in sys.modules


@pytest.mark.parametrize("by_ref", [True, False], ids=["ref", "class"])
def test_a_kind_class_without_from_entry_is_refused_naming_it(by_ref):
    from otto.host.product import register_product_kind
    from otto.registry import Ref
    from tests._fixtures import class_products_external as ext

    kind_class = Ref(target=f"{EXT}:NoFromEntry") if by_ref else ext.NoFromEntry
    refusal = r"kind 'bad': kind class .*NoFromEntry.* has no from_entry"
    if by_ref:  # a Ref'd class is checked once imported, at the kind's first read
        register_product_kind("bad", Ref(target=f"{EXT}:external_kind"), kind_class=kind_class)
        with pytest.raises(TypeError, match=refusal):
            PRODUCT_KINDS.get("bad")
    else:
        with pytest.raises(TypeError, match=refusal):
            register_product_kind("bad", Ref(target=f"{EXT}:external_kind"), kind_class=kind_class)


def test_restoring_the_registry_restores_the_kind_class_list():
    from otto.registry import Ref

    before = dict(shell_kind.product_kind_classes())
    state = PRODUCT_KINDS._snapshot()
    _register_external(Ref(target=f"{EXT}:ExternalProduct"))
    assert "external" in shell_kind.product_kind_classes()
    PRODUCT_KINDS._restore(state)
    assert shell_kind.product_kind_classes() == before


def test_the_built_in_kinds_carry_their_classes_on_the_registry():
    from otto.registry import Ref

    for registry in (PRODUCT_KINDS, DEV_TOOL_KINDS):
        for _name, entry in registry.raw_items():
            assert isinstance(entry.kind_class, (type, Ref))


# ── install_dir: taken by the shell and kmod kind classes only (#1647) ────────


def _file_host():
    from otto.host.local_host import LocalHost

    return LocalHost()


def test_install_dir_must_be_absolute():
    with pytest.raises(ValueError, match=r"'install_dir' must be an absolute path.*got 'bin'"):
        PRODUCT_KIND_BUILDER.build(
            [_entry(f"{MOD}:OverridesInstall", install_dir="bin")], _file_host()
        )


def test_a_class_subclassing_shell_product_takes_install_dir():
    built = PRODUCT_KIND_BUILDER.build(
        [_entry(f"{MOD}:OverridesInstall", install_dir="/usr/local/bin")], _file_host()
    )[0]
    assert built.install_dir == Path("/usr/local/bin")


def test_a_shell_dev_tool_takes_install_dir():
    built = DEV_TOOL_KIND_BUILDER.build(
        [_entry(None, seam="dev_tools", kind="shell", install_dir="/opt/bin")], _file_host()
    )[0]
    assert built.install_dir == Path("/opt/bin")


def test_install_dir_on_a_docker_image_entry_is_refused_naming_shell_and_kmod():
    entry = _entry(None, kind="docker_image", image="app:1", install_dir="/opt/x")
    with pytest.raises(
        ValueError,
        match=r"\[\[products\]\] 'fw': install_dir is taken by kinds 'shell' and 'kmod' only, "
        r"not 'docker_image'",
    ):
        PRODUCT_KIND_BUILDER.build([entry], _file_host())


def test_install_dir_on_a_factory_only_kind_is_refused():
    _register_external(None)
    with pytest.raises(ValueError, match="install_dir is taken by kinds 'shell' and 'kmod' only"):
        PRODUCT_KIND_BUILDER.build(
            [_entry(None, kind="external", install_dir="/opt/x")], _file_host()
        )


def test_install_dir_on_a_host_without_file_commands_is_refused():
    with pytest.raises(
        ValueError, match=r"install_dir needs a host that runs `mkdir` and `mv`.*h1"
    ):
        PRODUCT_KIND_BUILDER.build(
            [_entry(f"{MOD}:OverridesInstall", install_dir="/usr/local/bin")], _Host()
        )


def test_a_duck_typed_kind_class_taking_install_dir_is_refused_clearly():
    """A plugin kind class taking install_dir but no Product/DevTool gets a ValueError."""

    class _Duck:
        takes_install_dir = True

    entry = _entry(f"{MOD}:OverridesInstall", install_dir="/usr/local/bin")
    with pytest.raises(ValueError, match=r"'_Duck' sets takes_install_dir but is not a Product"):
        KindBuilder._require_file_commands(entry, _file_host(), _Duck)


def test_an_empty_install_dir_is_unset_on_a_kind_that_takes_it():
    built = PRODUCT_KIND_BUILDER.build(
        [_entry(f"{MOD}:OverridesInstall", install_dir="")], _file_host()
    )[0]
    assert built.install_dir is None


def test_an_empty_install_dir_passes_admission_on_a_docker_image_entry():
    # Admission lets it through; the kind's own unknown-key refusal is what answers.
    entry = _entry(None, kind="docker_image", image="app:1", install_dir="")
    with pytest.raises(ValueError, match="unknown param") as caught:
        PRODUCT_KIND_BUILDER.build([entry], _file_host())
    assert "taken by kinds" not in str(caught.value)


def test_an_empty_install_dir_is_not_refused_on_a_host_without_file_commands():
    built = PRODUCT_KIND_BUILDER.build(
        [_entry(f"{MOD}:OverridesInstall", install_dir="")], _Host()
    )[0]
    assert built.install_dir is None
