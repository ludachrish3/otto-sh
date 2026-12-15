"""Product-provider registry + ingest application (code-customization model)."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from otto.declared import DeclaredEntry
from otto.host.element import Element
from otto.host.product import apply_product_providers, register_product_provider
from tests._fixtures.bootstrap_seam import fail_composition


def _prod(name):
    """Minimal product double — apply_product_providers reads ``.name``/``.owner``."""
    return SimpleNamespace(name=name, owner=None)


def _host(**attrs):
    attrs.setdefault("products", [])
    # Ingest records a provider instance dropped for a taken name here.
    attrs.setdefault("shadowed_products", [])
    attrs.setdefault("shadowed_dev_tools", [])
    attrs.setdefault("id", "h1")
    # The ingest gate reads `source_lab`, so the double must carry it or it
    # would pin a shape no real host has. Empty is BaseHost's own default:
    # a host built outside the loader is unattributed.
    attrs.setdefault("source_lab", "")
    return SimpleNamespace(**attrs)


def test_registered_provider_attaches_products():
    register_product_provider(lambda host: [_prod("app")])
    host = _host()
    apply_product_providers(host)
    assert [p.name for p in host.products] == ["app"]


def test_provider_keys_on_host_attributes():
    register_product_provider(lambda host: [_prod("linux-app")] if host.os_type == "unix" else None)
    unix, embedded = _host(os_type="unix"), _host(os_type="embedded")
    apply_product_providers(unix)
    apply_product_providers(embedded)
    assert [p.name for p in unix.products] == ["linux-app"]
    assert embedded.products == []


def test_multiple_providers_aggregate_in_registration_order():
    register_product_provider(lambda host: [_prod("a")])
    register_product_provider(lambda host: [_prod("b")])
    host = _host()
    apply_product_providers(host)
    assert [p.name for p in host.products] == ["a", "b"]


def test_duplicate_name_from_two_providers_is_skipped():
    register_product_provider(lambda host: [_prod("dup")])
    register_product_provider(lambda host: [_prod("dup"), _prod("other")])
    host = _host()
    apply_product_providers(host)
    assert [p.name for p in host.products] == ["dup", "other"]


def test_duplicate_against_preexisting_product_is_skipped():
    register_product_provider(lambda host: [_prod("pre")])
    host = _host(products=[_prod("pre")])
    apply_product_providers(host)
    assert [p.name for p in host.products] == ["pre"]


def test_a_preexisting_product_is_never_stamped_by_a_provider_run():
    # Kills: stamping the host's WHOLE product list rather than the instances
    # this run attached — a sweep like `for p in host.products: p.owner = ...`
    # after the loop. That hands a product the host already carried (lab data,
    # a host class's own construction, an earlier project's ingest) to whichever
    # project happened to register a provider, and every owner-scoped verb then
    # acts on it. The dedup test above cannot see this: the NAMES are identical
    # either way, so only the owner stamp distinguishes them.
    #
    # NOT killed, and not a hole: a `seen`-based skip that stamped before it
    # `continue`d would stamp the PROVIDER'S instance — the one the skip
    # discards — so `preexisting.owner` stays None and nothing here could
    # observe the difference.
    from otto.registry import registering_project

    preexisting = _prod("pre")
    with registering_project("acme"):
        register_product_provider(lambda host: [_prod("pre"), _prod("fresh")])
    host = _host(products=[preexisting])
    apply_product_providers(host)
    assert preexisting.owner is None, "a product otto did not attach here is not otto's to own"
    assert [(p.name, p.owner) for p in host.products] == [("pre", None), ("fresh", "acme")]


def test_none_and_empty_returns_are_noops():
    register_product_provider(lambda host: None)
    register_product_provider(lambda host: [])
    host = _host()
    apply_product_providers(host)
    assert host.products == []


def test_provider_exception_propagates():
    def boom(host):
        raise RuntimeError("bad provider")

    register_product_provider(boom)
    with pytest.raises(RuntimeError, match="bad provider"):
        apply_product_providers(_host())


def test_no_providers_is_noop():
    host = _host()
    apply_product_providers(host)
    assert host.products == []


def test_public_reexports_available():
    import otto.host as host_pkg

    assert hasattr(host_pkg, "register_product_provider")
    assert hasattr(host_pkg, "ProductProvider")


def test_products_are_stamped_with_registering_project():
    # Kills: capturing the marker at APPLY time instead of REGISTER time —
    # apply runs at lab ingest, long after init imports, when the marker is
    # None, so every product would be unowned.
    from otto.registry import registering_project

    with registering_project("acme"):
        register_product_provider(lambda host: [_prod("app")])
    host = _host()
    apply_product_providers(host)
    assert host.products[0].owner == "acme"


def test_products_registered_outside_any_project_stay_unowned():
    register_product_provider(lambda host: [_prod("app")])
    host = _host()
    apply_product_providers(host)
    assert host.products[0].owner is None


def test_explicit_owner_is_not_clobbered():
    # Kills: unconditional stamping, which would erase a provider that
    # deliberately hands one project's product to another's ownership.
    from otto.registry import registering_project

    explicit = _prod("app")
    explicit.owner = "other"
    with registering_project("acme"):
        register_product_provider(lambda host: [explicit])
    host = _host()
    apply_product_providers(host)
    assert host.products[0].owner == "other"


# --------------------------------------------------------------------------
# Ingest gating (spec §5): a project's products stop at its declared universe.
#
# The gate is the ADMISSION half of the design — the fleet walks bound what a
# project may *reach*, this bounds what it may *attach*. Without it a project scoped
# to lab `a` still hangs its products on every host of lab `b` the moment both
# labs are loaded, and every owner-scoped verb then acts on them.
# --------------------------------------------------------------------------


def _scope(labs, hosts=(".*",)):
    """A compiled ``[project]`` declaration, without going through settings parse."""
    import re

    from otto.config.scope import ProjectScopeConfig

    return ProjectScopeConfig(
        lab_patterns=[re.compile(p) for p in labs],
        host_patterns=[re.compile(p) for p in hosts],
    )


@pytest.fixture
def scope_table(monkeypatch):
    """An owner -> declaration table the gate reads instead of the composed projects.

    Patched on ``otto.declared``, the module that defines the lookup: the gate
    imports it from there when it runs. An owner absent from the table resolves
    to ``None``, which is exactly the real lookup's "no such project / no
    ``[project]``" answer.
    """
    from otto import declared as declared_mod

    table = {}
    monkeypatch.setattr(declared_mod, "scope_for_project", table.get)
    return table


def test_provider_not_invoked_outside_its_projects_universe(scope_table):
    # Kills: gating AFTER the call — filtering the returned products instead of
    # skipping the provider. A provider that ran has already been handed a host
    # its project never declared: providers probe host attributes and some keep
    # their own per-host registries, so "called and discarded" still leaks the
    # fleet. `host.products` alone cannot tell the two apart, which is why the
    # invocation list is asserted as well.
    from otto.registry import registering_project

    scope_table["r1"] = _scope(["a"])
    invocations = []

    def provider(host):
        invocations.append(host.id)
        return [_prod("app")]

    with registering_project("r1"):
        register_product_provider(provider)
    host = _host(source_lab="b")

    apply_product_providers(host)

    assert invocations == []
    assert host.products == []


def test_provider_invoked_inside_its_projects_universe(scope_table):
    # The other half: the gate must not be a blanket refusal. Same declaration,
    # same provider — only the host's lab differs.
    from otto.registry import registering_project

    scope_table["r1"] = _scope(["a"])
    invocations = []

    def provider(host):
        invocations.append(host.id)
        return [_prod("app")]

    with registering_project("r1"):
        register_product_provider(provider)
    host = _host(source_lab="a")

    apply_product_providers(host)

    assert invocations == ["h1"]
    assert [(p.name, p.owner) for p in host.products] == [("app", "r1")]


def test_the_host_axis_gates_as_well_as_the_lab(scope_table):
    # Kills: gating on the lab alone. A project declared for lab `a` shares that
    # lab with every other project's hosts, so the host axis is what keeps its
    # products off the gateways sitting next to its sensors.
    from otto.registry import registering_project

    scope_table["r1"] = _scope(["a"], hosts=["sensor-.*"])
    invocations = []

    def provider(host):
        invocations.append(host.id)
        return [_prod("app")]

    with registering_project("r1"):
        register_product_provider(provider)
    host = _host(source_lab="a", id="gw-1")

    apply_product_providers(host)

    assert invocations == []
    assert host.products == []


def test_one_projects_exclusion_does_not_gate_another(scope_table):
    # Kills: gating on ANY registered declaration rather than the registering
    # one — a single per-apply verdict, or reading the wrong element of the
    # (provider, owner) pair. Both providers run on the same host in the same
    # apply, and exactly one of them belongs there.
    from otto.registry import registering_project

    scope_table["here"] = _scope(["a"])
    scope_table["elsewhere"] = _scope(["b"])
    with registering_project("here"):
        register_product_provider(lambda host: [_prod("mine")])
    with registering_project("elsewhere"):
        register_product_provider(lambda host: [_prod("theirs")])
    host = _host(source_lab="a")

    apply_product_providers(host)

    assert [p.name for p in host.products] == ["mine"]


def test_an_unstamped_host_admits_without_consulting_any_declaration(monkeypatch):
    # The carve-out, with the hostile condition injected rather than inherited:
    # the declaration on file EXCLUDES this host on both axes, and the host is
    # admitted anyway because it carries no lab attribution. Direct
    # `create_host_from_dict` use, container hosts and the built-in `local`
    # arrive this way, and they predate scoping.
    #
    # The lookup list is the second leg: an unattributed host must not even
    # reach the lookup, which composes lazily — asking would drag a full
    # composition root into bare library use.
    from otto import declared as declared_mod
    from otto.registry import registering_project

    lookups = []

    def _excluding(owner):
        lookups.append(owner)
        return _scope(["nowhere"], hosts=["nothing"])

    monkeypatch.setattr(declared_mod, "scope_for_project", _excluding)
    with registering_project("r1"):
        register_product_provider(lambda host: [_prod("app")])
    host = _host()  # no source_lab: BaseHost's unattributed default

    apply_product_providers(host)

    assert [p.name for p in host.products] == ["app"]
    assert lookups == [], "an unattributed host has no lab axis to be judged on"


def test_a_registration_made_outside_any_project_admits(monkeypatch):
    # Owner None, through the REAL lookup: a provider registered by library
    # code (or by a test) has no declaration to be bounded by, and refusing it
    # would break every such use. Composition is made hostile so a lookup that
    # consulted the projects for a None owner cannot pass this quietly.
    fail_composition(monkeypatch)
    register_product_provider(lambda host: [_prod("app")])
    host = _host(source_lab="b")

    apply_product_providers(host)

    assert [p.name for p in host.products] == ["app"]


def test_an_owner_config_cannot_resolve_admits(monkeypatch):
    # REAL `scope_for_project` here, with composition injected to raise: an
    # ingest that ran where the projects cannot be composed must attach exactly
    # what it attached before this gate existed. A gate that let the lookup's
    # failure propagate would turn an uncomposed process into an ingest crash.
    from otto.registry import registering_project

    fail_composition(monkeypatch)
    with registering_project("ghost"):
        register_product_provider(lambda host: [_prod("app")])
    host = _host(source_lab="b")

    apply_product_providers(host)

    assert [p.name for p in host.products] == ["app"]


def test_source_lab_is_stamped_before_the_providers_run():
    """The stamp must land before the apply, because the gate reads it.

    Kills: moving ``apply_product_providers`` above the ``source_lab``
    assignment in ``create_host_from_dict``. Every provider would then see
    ``""`` — the unattributed carve-out — and attach to every host of every
    lab, while every test of the gate above stayed green, because they call
    ``apply`` directly on an already-stamped double. The regression is silent
    admission, which is the failure this whole seam exists to prevent.
    """
    from otto.host.factory import create_host_from_dict

    seen = []

    def probe(host):
        # Records only; the implicit None return is the provider contract's
        # "no products", so the pin cannot pass through the attach path.
        seen.append(host.source_lab)

    register_product_provider(probe)
    create_host_from_dict(
        {
            "os_type": "unix",
            "ip": "10.0.0.9",
            "creds": [{"login": "admin", "password": "admin"}],
        },
        lab_name="somelab",
        element=Element(name="probe-box"),
    )

    assert seen == ["somelab"], "the provider ran before the lab stamp landed"


def _declared(name, owner="declrepo"):
    """A product the declared loop attached: origin 'declared', owner stamped."""
    entry = DeclaredEntry(name=name, kind="shell", seam="products", owner=owner, base_dir=Path())
    return SimpleNamespace(name=name, owner=owner, origin="declared", source_entry=entry)


def test_a_provider_name_held_by_a_declared_entry_is_refused_naming_both_sites():
    from otto.registry import registering_project

    def products(host):
        return [_prod("fw")]

    with registering_project("coderepo"):
        register_product_provider(products)
    host = _host(products=[_declared("fw")])
    with pytest.raises(ValueError, match=r"defined in data OR in code") as e:
        apply_product_providers(host)
    assert str(e.value) == (
        "[[products]] 'fw' (project declrepo) is also defined by provider "
        f"{products.__module__}:{products.__qualname__} (project coderepo) — a product is "
        "defined in data OR in code; to give a declared entry custom behaviour, give it a "
        "`class` of `pkg.mod:Class`"
    )


def test_a_provider_name_held_by_a_declared_entry_is_refused_on_the_first_host_both_reach():
    register_product_provider(lambda host: [_prod("fw")] if host.id == "h2" else [])
    # The provider returns nothing on h1, so the shared name is only met on h2.
    h1 = _host(id="h1", products=[_declared("fw")])
    apply_product_providers(h1)
    with pytest.raises(
        ValueError, match=r"\[\[products\]\] 'fw' \(project declrepo\) is also defined"
    ):
        apply_product_providers(_host(id="h2", products=[_declared("fw")]))


def test_two_providers_with_one_name_still_shadow_not_refuse():
    register_product_provider(lambda host: [_prod("dup")])
    register_product_provider(lambda host: [_prod("dup")])
    host = _host()
    apply_product_providers(host)
    assert [p.name for p in host.products] == ["dup"]
    assert [p.name for _h, p in host.shadowed_products] == ["dup"]


def test_a_preexisting_code_product_still_shadows_a_provider():
    # origin 'provider' (the Product default): code-vs-code ordering, as before.
    register_product_provider(lambda host: [_prod("pre")])
    host = _host(products=[SimpleNamespace(name="pre", owner=None, origin="provider")])
    apply_product_providers(host)
    assert [p.name for p in host.products] == ["pre"]
    assert len(host.shadowed_products) == 1


def test_a_provider_registered_outside_any_project_is_named_as_such_in_the_refusal():
    register_product_provider(lambda host: [_prod("fw")])
    host = _host(products=[_declared("fw")])
    with pytest.raises(
        ValueError, match=r"\(registered outside any project\) — a product is defined"
    ):
        apply_product_providers(host)
