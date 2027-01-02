"""The product / dev-tool listing library: what projects declare, what each host gets.

The listing reads facts the ingest chokepoint recorded (``kind``, ``origin``,
``shadowed_*``) and derives the rest from the declared entries and the lab, so
none of it may contact a host. The lab is built the way ingest builds it --
``apply_providers`` against host doubles -- so the rows are checked against
what the real loops attached, not against a second implementation of them.
"""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from otto.config.scope import ProjectScopeConfig
from otto.declared import DeclaredEntry
from otto.host import dev_tool as dev_tool_mod
from otto.host import listing
from otto.host import product as product_mod
from otto.host.dev_tool import DevTool, register_dev_tool_provider
from otto.host.factory import apply_providers
from otto.host.product import Product, ShellProduct, register_product_provider
from otto.registry import registering_project
from otto.result import Result
from otto.utils import Status
from tests._fixtures.bootstrap_seam import publish_projects
from tests._fixtures.fake_project import fake_project

ROOT1 = Path("/work/project1")
ROOT2 = Path("/work/project2")


class ProbeProduct(Product):
    """A code product with no artifact."""

    def __init__(self, name: str) -> None:
        self.name = name

    async def stage(self, host):
        return Result(status=Status.Success)

    async def install(self, host):
        return Result(status=Status.Success)

    async def uninstall(self, host):
        return Result(status=Status.Success)

    async def is_installed(self, host):
        return True


class ProbeTool(DevTool):
    def __init__(self, name: str) -> None:
        self.name = name

    async def stage(self, host):
        return Result(status=Status.Success)

    async def install(self, host):
        return Result(status=Status.Success)

    async def uninstall(self, host):
        return Result(status=Status.Success)

    async def is_installed(self, host):
        return True


class ArtifactProduct(ShellProduct):
    """A code product that stages a file."""

    async def install(self, host):
        return Result(status=Status.Success)

    async def uninstall(self, host):
        return Result(status=Status.Success)

    async def is_installed(self, host):
        return True


class WaveThreeProduct(ArtifactProduct):
    """A product class whose own default puts it in wave 3."""

    install_order = 3


MOD = "tests.unit.host.test_listing"


def _entry(
    project,
    name,
    kind="shell",
    *,
    seam="products",
    match=None,
    variant=None,
    install_order=None,
    cls=None,
    **params,
):
    root = ROOT1 if project == "project1" else ROOT2
    return DeclaredEntry(
        name=name,
        kind=None if cls else kind,
        seam=seam,
        owner=project,
        base_dir=root,
        match=match or {},
        params=params,
        variant=variant,
        install_order=install_order,
        cls=cls,
    )


def _project(name, products=(), dev_tools=(), scope=None):
    return fake_project(
        name,
        root=ROOT1 if name == "project1" else ROOT2,
        declared_products=list(products),
        declared_dev_tools=list(dev_tools),
        project_scope=scope,
    )


def _host(hid, *, lab="labA", default_dest_dir=None, **attrs):
    host = SimpleNamespace(
        id=hid,
        source_lab=lab,
        products=[],
        dev_tools=[],
        shadowed_products=[],
        shadowed_dev_tools=[],
        default_dest_dir=default_dest_dir,
        cached_login_home=None,
        ip="10.0.0.1",
        loader=object(),
    )
    for k, v in attrs.items():
        setattr(host, k, v)
    return host


@pytest.fixture
def ingest():
    """Return a function that ingests *hosts* against *projects* the way a lab load does."""

    def go(projects, hosts):
        publish_projects(projects)
        for host in hosts:
            apply_providers(host)
        return SimpleNamespace(name="labA", hosts={h.id: h for h in hosts})

    return go


# ── No lab: what the projects declare ────────────────────────────────────────────


def test_declared_rows_follow_project_then_declaration_order():
    projects = [
        _project(
            "project1",
            products=[
                _entry("project1", "agent", artifact="build/agent.tar.gz"),
                _entry("project1", "kcov", "kmod", artifact="build/kcov.ko"),
            ],
        ),
        _project("project2", products=[_entry("project2", "fw", "embedded", artifact="out/fw.o")]),
    ]
    rows = listing.declared_rows(projects, "products")
    assert [(r.name, r.kind, r.project, r.artifact) for r in rows] == [
        ("agent", "shell", "project1", "build/agent.tar.gz"),
        ("kcov", "kmod", "project1", "build/kcov.ko"),
        ("fw", "embedded", "project2", "out/fw.o"),
    ]


def test_empty_match_reads_any_host_and_a_selector_is_rendered_compactly():
    projects = [
        _project(
            "project1",
            products=[
                _entry("project1", "a", artifact="a"),
                _entry(
                    "project1",
                    "b",
                    artifact="b",
                    match={"id": "bb.*", "os_name": ["debian", "ubuntu"], "metadata.n": 3},
                ),
            ],
        )
    ]
    rows = listing.declared_rows(projects, "products")
    assert rows[0].match == "any host"
    assert rows[1].match == "id=bb.*, os_name=[debian, ubuntu], metadata.n=3"


def test_docker_image_artifact_is_the_image_and_other_kinds_without_one_are_empty():
    projects = [
        _project(
            "project1",
            products=[
                _entry("project1", "img", "docker_image", image="registry/app:1"),
                _entry("project1", "custom", "mykind"),
            ],
        )
    ]
    rows = listing.declared_rows(projects, "products")
    assert [r.artifact for r in rows] == ["registry/app:1", ""]


def test_dev_tools_seam_reads_the_dev_tool_entries():
    projects = [
        _project(
            "project1",
            products=[_entry("project1", "p", artifact="p")],
            dev_tools=[_entry("project1", "t", seam="dev_tools", artifact="tools/t.sh")],
        )
    ]
    assert [r.name for r in listing.declared_rows(projects, "dev_tools")] == ["t"]
    assert [r.name for r in listing.declared_rows(projects, "products")] == ["p"]


def test_a_declared_products_wave_is_the_one_the_dry_run_prints():
    """The entry's install_order, else its class's default, else 0; dev tools have none."""
    projects = [
        _project(
            "project1",
            products=[
                _entry("project1", "plain", artifact="p"),
                _entry("project1", "set", artifact="s", install_order=-1),
                _entry("project1", "classed", cls=f"{MOD}:WaveThreeProduct", artifact="c"),
                _entry(
                    "project1", "both", cls=f"{MOD}:WaveThreeProduct", artifact="b", install_order=7
                ),
            ],
            dev_tools=[_entry("project1", "t", seam="dev_tools", artifact="tools/t.sh")],
        )
    ]
    rows = listing.declared_rows(projects, "products")
    assert [(r.name, r.wave) for r in rows] == [
        ("plain", "0"),
        ("set", "-1"),
        ("classed", "3"),
        ("both", "7"),
    ]
    assert [r.wave for r in listing.declared_rows(projects, "dev_tools")] == [""]


def test_provider_note_names_module_and_qualname_per_registering_project():
    def supply(host):
        return None

    with registering_project("project2"):
        register_product_provider(supply)
    with registering_project("project1"):
        register_dev_tool_provider(supply)
    projects = [_project("project1"), _project("project2")]
    [note] = listing.provider_notes(projects, "products")
    assert note == (
        f"project2 also registers a product provider ({supply.__module__}.{supply.__qualname__}); "
        "what it supplies depends on the host, so it is listed only with --lab."
    )
    [tool_note] = listing.provider_notes(projects, "dev_tools")
    assert tool_note.startswith("project1 also registers a dev tool provider (")


def test_providers_of_projects_outside_the_listing_are_not_noted():
    def supply(host):
        return None

    with registering_project("elsewhere"):
        register_product_provider(supply)
    assert listing.provider_notes([_project("project1")], "products") == []


def test_the_public_provider_accessors_are_read_only_snapshots():
    def supply(host):
        return None

    with registering_project("project1"):
        register_product_provider(supply)
        register_dev_tool_provider(supply)
    got = product_mod.registered_product_providers()
    assert (supply, "project1") in got
    got.clear()
    assert (supply, "project1") in product_mod.registered_product_providers()
    assert (supply, "project1") in dev_tool_mod.registered_dev_tool_providers()


# ── Stamped facts ─────────────────────────────────────────────────────────────


def test_declared_instances_carry_kind_origin_and_their_source_entry(ingest):
    host = _host("test1")
    entry = _entry("project1", "agent", artifact="a")
    ingest([_project("project1", products=[entry])], [host])
    [p] = host.products
    assert (p.kind, p.origin) == ("shell", "declared")
    assert p.source_entry is entry


def test_provider_instances_carry_code_kind_and_provider_origin(ingest):
    with registering_project("project2"):
        register_product_provider(lambda host: [ProbeProduct("probe")])
        register_dev_tool_provider(lambda host: [ProbeTool("tool")])
    host = _host("test1")
    ingest([_project("project2")], [host])
    assert (host.products[0].kind, host.products[0].origin) == ("code", "provider")
    assert (host.dev_tools[0].kind, host.dev_tools[0].origin) == ("code", "provider")
    assert host.products[0].source_entry is None


def test_a_provider_dropped_for_a_taken_name_is_recorded_on_the_host(ingest):
    with registering_project("project1"):
        register_product_provider(lambda host: [ProbeProduct("agent")])
        register_dev_tool_provider(lambda host: [ProbeTool("t")])
    with registering_project("project2"):
        register_product_provider(lambda host: [ProbeProduct("agent")])
        register_dev_tool_provider(lambda host: [ProbeTool("t")])
    host = _host("test1")
    ingest([_project("project1"), _project("project2")], [host])
    assert [(hid, p.name, p.owner) for hid, p in host.shadowed_products] == [
        ("test1", "agent", "project2")
    ]
    assert [(hid, t.name, t.owner) for hid, t in host.shadowed_dev_tools] == [
        ("test1", "t", "project2")
    ]
    assert [p.owner for p in host.products] == ["project1"]


# ── With a lab: what each host gets ───────────────────────────────────────────


def test_a_product_on_two_hosts_is_one_row_listing_both_in_lab_order(ingest):
    projects = [
        _project("project1", products=[_entry("project1", "agent", artifact="build/agent.tar.gz")])
    ]
    lab = ingest(projects, [_host("test2"), _host("test1")])
    result = listing.lab_rows(lab, projects, "products")
    [row] = result.rows
    assert (row.name, row.kind, row.project, row.artifact) == (
        "agent",
        "shell",
        "project1",
        "build/agent.tar.gz",
    )
    assert row.hosts == ["test2", "test1"]
    assert result.unused == []


def test_the_instance_artifact_is_shown_relative_to_its_project_root(ingest):
    projects = [
        _project("project1", products=[_entry("project1", "agent", artifact="build/agent.tar.gz")])
    ]
    lab = ingest(projects, [_host("test1")])
    # The shell kind anchors the declared path under the project root; the listing
    # shows it the way it was written.
    assert Path(lab.hosts["test1"].products[0].artifact).is_absolute()
    assert listing.lab_rows(lab, projects, "products").rows[0].artifact == "build/agent.tar.gz"


def test_a_provider_product_shows_code_and_its_class_name(ingest):
    with registering_project("project2"):
        register_product_provider(lambda host: [ProbeProduct("probe")])
    projects = [_project("project2")]
    lab = ingest(projects, [_host("test3")])
    [row] = listing.lab_rows(lab, projects, "products").rows
    assert (row.name, row.kind, row.project, row.artifact, row.stage_dir) == (
        "probe",
        "code (ProbeProduct)",
        "project2",
        "",
        "",
    )


def test_stage_dir_is_the_declared_dir_else_the_host_default_else_login_home(ingest):
    projects = [
        _project(
            "project1",
            products=[
                _entry("project1", "declared", artifact="a", stage_dir="/opt/stage"),
                _entry("project1", "defaulted", artifact="b", match={"id": "test2"}),
                _entry("project1", "home", artifact="c", match={"id": "test1"}),
            ],
        )
    ]
    lab = ingest(
        projects,
        [_host("test1"), _host("test2", default_dest_dir=Path("/srv/drop"))],
    )
    rows = {r.name: r for r in listing.lab_rows(lab, projects, "products").rows}
    assert rows["declared"].stage_dir == "/opt/stage"
    assert rows["declared"].hosts == ["test1", "test2"]
    assert rows["defaulted"].stage_dir == "/srv/drop"
    assert rows["home"].stage_dir == "login home"


def test_a_kind_that_stages_nothing_leaves_the_stage_dir_empty(ingest):
    projects = [
        _project(
            "project1",
            products=[
                _entry("project1", "img", "docker_image", image="registry/app:1"),
                _entry("project1", "fw", "embedded", artifact="out/fw.o"),
            ],
        )
    ]
    lab = ingest(projects, [_host("test1")])
    rows = listing.lab_rows(lab, projects, "products").rows
    assert [(r.name, r.artifact, r.stage_dir) for r in rows] == [
        ("img", "registry/app:1", ""),
        ("fw", "out/fw.o", ""),
    ]


def test_one_product_with_different_stage_dirs_per_host_is_two_rows(ingest):
    projects = [_project("project1", products=[_entry("project1", "agent", artifact="a")])]
    lab = ingest(
        projects,
        [
            _host("test1", default_dest_dir=Path("/one")),
            _host("test2", default_dest_dir=Path("/two")),
        ],
    )
    rows = listing.lab_rows(lab, projects, "products").rows
    assert [(r.hosts, r.stage_dir) for r in rows] == [(["test1"], "/one"), (["test2"], "/two")]


def test_dev_tools_seam_lists_the_dev_tool_rows(ingest):
    projects = [
        _project(
            "project1",
            products=[_entry("project1", "p", artifact="p")],
            dev_tools=[_entry("project1", "t", seam="dev_tools", artifact="tools/t.sh")],
        )
    ]
    lab = ingest(projects, [_host("test1")])
    assert [r.name for r in listing.lab_rows(lab, projects, "dev_tools").rows] == ["t"]
    assert [r.wave for r in listing.lab_rows(lab, projects, "dev_tools").rows] == [""]


WAVE_CASES = [
    {},
    {"install_order": 2},
    {"install_order": -1},
    {"cls": f"{MOD}:WaveThreeProduct"},
    {"cls": f"{MOD}:WaveThreeProduct", "install_order": 7},
]


@pytest.mark.parametrize("keys", WAVE_CASES)
def test_both_views_print_the_same_wave_for_one_entry(ingest, keys):
    """The settings view predicts the wave the lab view reads off the built product."""
    projects = [_project("project1", products=[_entry("project1", "p", artifact="p", **keys)])]
    [declared] = listing.declared_rows(projects, "products")
    [built] = listing.lab_rows(ingest(projects, [_host("test1")]), projects, "products").rows
    assert declared.wave == built.wave


@pytest.mark.parametrize(
    "keys", [{"cls": f"{MOD}:NoSuchClass"}, {"kind": "no_such_kind"}], ids=["class", "kind"]
)
def test_an_entry_whose_class_or_kind_does_not_resolve_reads_unknown(keys):
    projects = [_project("project1", products=[_entry("project1", "p", artifact="p", **keys)])]
    assert [r.wave for r in listing.declared_rows(projects, "products")] == [listing.UNKNOWN_WAVE]


def test_the_settings_view_imports_no_kind_an_entry_does_not_name(monkeypatch):
    import sys

    from otto.host.product import register_product_kind
    from otto.registry import Ref

    unimported = "tests._fixtures.class_products_unimported"
    monkeypatch.delitem(sys.modules, unimported, raising=False)
    register_product_kind(
        "unimported",
        Ref(target=f"{unimported}:unimported_kind"),
        kind_class=Ref(target=f"{unimported}:UnimportedProduct"),
    )
    projects = [_project("project1", products=[_entry("project1", "p", artifact="p")])]
    assert [r.wave for r in listing.declared_rows(projects, "products")] == ["0"]
    assert unimported not in sys.modules


def test_a_built_products_wave_is_its_install_order(ingest):
    projects = [
        _project(
            "project1",
            products=[
                _entry("project1", "plain", artifact="p"),
                _entry("project1", "late", artifact="l", install_order=2),
                _entry("project1", "classed", cls=f"{MOD}:WaveThreeProduct", artifact="c"),
            ],
        )
    ]
    lab = ingest(projects, [_host("test1")])
    rows = listing.lab_rows(lab, projects, "products").rows
    assert [(r.name, r.wave) for r in rows] == [("plain", "0"), ("late", "2"), ("classed", "3")]


# ── The three "not used" reasons, and the shadowed provider ───────────────────


def test_an_entry_no_host_matches_is_not_used_with_that_reason(ingest):
    projects = [
        _project(
            "project2",
            products=[_entry("project2", "fw", "embedded", artifact="o", match={"id": "nope"})],
        )
    ]
    lab = ingest(projects, [_host("test1")])
    result = listing.lab_rows(lab, projects, "products")
    assert result.rows == []
    assert [(u.name, u.kind, u.project, u.reason) for u in result.unused] == [
        ("fw", "embedded", "project2", "no host matches")
    ]


def test_an_entry_outside_the_projects_project_scope_says_so(ingest):
    """A project kept with ``-I`` whose scope admits no host of the lab (the CLI drives ``-I``)."""
    scope = ProjectScopeConfig([re.compile("otherlab")], [re.compile(".*")])
    projects = [
        _project("project1", products=[_entry("project1", "agent", artifact="a")], scope=scope)
    ]
    lab = ingest(projects, [_host("test1"), _host("test2")])
    result = listing.lab_rows(lab, projects, "products")
    assert result.rows == []
    assert [(u.name, u.reason) for u in result.unused] == [
        ("agent", "outside project1's [project] scope")
    ]


def test_scope_that_admits_a_host_is_not_reported_as_outside(ingest):
    scope = ProjectScopeConfig([re.compile("labA")], [re.compile("test1")])
    projects = [
        _project(
            "project1",
            products=[_entry("project1", "agent", artifact="a", match={"id": "test2"})],
            scope=scope,
        )
    ]
    lab = ingest(projects, [_host("test1"), _host("test2")])
    [unused] = listing.lab_rows(lab, projects, "products").unused
    assert unused.reason == "no host matches"


def test_a_later_entry_with_a_taken_name_is_shadowed_and_listed_once(ingest):
    projects = [
        _project(
            "project1",
            products=[
                _entry("project1", "probe", artifact="first"),
                _entry("project1", "probe", artifact="second"),
            ],
        )
    ]
    lab = ingest(projects, [_host("test1"), _host("test2")])
    result = listing.lab_rows(lab, projects, "products")
    assert [r.artifact for r in result.rows] == ["first"]
    assert [(u.name, u.reason) for u in result.unused] == [
        ("probe", "shadowed by an earlier entry named 'probe'")
    ]


def test_a_fallback_entry_used_on_some_host_is_not_reported_unused(ingest):
    projects = [
        _project(
            "project1",
            products=[
                _entry("project1", "fw", artifact="rev2", match={"id": "test1"}),
                _entry("project1", "fw", artifact="generic"),
            ],
        )
    ]
    lab = ingest(projects, [_host("test1"), _host("test2")])
    result = listing.lab_rows(lab, projects, "products")
    assert [(r.artifact, r.hosts) for r in result.rows] == [
        ("rev2", ["test1"]),
        ("generic", ["test2"]),
    ]
    assert result.unused == []


def test_a_provider_product_with_a_declared_name_refuses_the_ingest(ingest):
    with registering_project("project2"):
        register_product_provider(lambda host: [ProbeProduct("agent")])
    projects = [
        _project("project1", products=[_entry("project1", "agent", artifact="a")]),
        _project("project2"),
    ]
    with pytest.raises(
        ValueError,
        match=r"\[\[products\]\] 'agent' \(project project1\) is also defined by provider",
    ):
        ingest(projects, [_host("test1")])


def test_a_provider_product_dropped_for_an_earlier_provider_reads_an_earlier_entry(ingest):
    with registering_project("project1"):
        register_product_provider(lambda host: [ProbeProduct("probe")])
    with registering_project("project2"):
        register_product_provider(lambda host: [ProbeProduct("probe")])
    projects = [_project("project1"), _project("project2")]
    lab = ingest(projects, [_host("test1")])
    result = listing.lab_rows(lab, projects, "products")
    assert [(u.project, u.reason) for u in result.unused] == [
        ("project2", "shadowed by an earlier entry named 'probe'")
    ]


def test_a_provider_product_shadowed_on_several_hosts_is_listed_once(ingest):
    with registering_project("project1"):
        register_product_provider(lambda host: [ProbeProduct("probe")])
    with registering_project("project2"):
        register_product_provider(lambda host: [ProbeProduct("probe")])
    projects = [_project("project1"), _project("project2")]
    lab = ingest(projects, [_host("test1"), _host("test2")])
    result = listing.lab_rows(lab, projects, "products")
    # project2's product is dropped on test1 and on test2 and reported once.
    assert [(u.project, u.reason) for u in result.unused] == [
        ("project2", "shadowed by an earlier entry named 'probe'")
    ]


def test_the_scope_verdict_comes_from_declared_for_host(ingest, monkeypatch):
    """A gate added to ``declared_for_host`` reaches the listing: no second copy of it."""
    scope = ProjectScopeConfig([re.compile(".*")], [re.compile(".*")])
    projects = [
        _project(
            "project1",
            products=[_entry("project1", "agent", artifact="a", match={"id": "nope"})],
            scope=scope,
        )
    ]
    lab = ingest(projects, [_host("test1")])
    assert [u.reason for u in listing.lab_rows(lab, projects, "products").unused] == [
        "no host matches"
    ]
    monkeypatch.setattr(listing, "declared_for_host", lambda host, attr: [])
    assert [u.reason for u in listing.lab_rows(lab, projects, "products").unused] == [
        "outside project1's [project] scope"
    ]


def test_an_entry_the_ingest_built_is_never_reported_whatever_the_gate_says(ingest, monkeypatch):
    """What built is read off the recorded stamp, not recomputed."""
    projects = [_project("project1", products=[_entry("project1", "agent", artifact="a")])]
    lab = ingest(projects, [_host("test1")])
    monkeypatch.setattr(listing, "declared_for_host", lambda host, attr: [])
    assert listing.lab_rows(lab, projects, "products").unused == []


def test_a_provider_product_that_lands_elsewhere_is_not_reported_shadowed(ingest):
    with registering_project("project1"):
        register_product_provider(
            lambda host: [ProbeProduct("agent")] if host.id == "test1" else []
        )
    with registering_project("project2"):
        register_product_provider(lambda host: [ProbeProduct("agent")])
    projects = [_project("project1"), _project("project2")]
    lab = ingest(projects, [_host("test1"), _host("test2")])
    result = listing.lab_rows(lab, projects, "products")
    assert sorted((r.project, r.hosts[0]) for r in result.rows) == [
        ("project1", "test1"),
        ("project2", "test2"),
    ]
    assert result.unused == []


# ── No host contact ───────────────────────────────────────────────────────────


def _forbid(*_a, **_k):
    raise AssertionError("the listing contacted a host")


def test_listing_never_contacts_a_host(ingest):
    projects = [
        _project(
            "project1",
            products=[_entry("project1", "agent", artifact="a")],
            dev_tools=[_entry("project1", "t", seam="dev_tools", artifact="t")],
        )
    ]
    hosts = [
        _host(
            "test1",
            exec=_forbid,
            run=_forbid,
            login_home=_forbid,
            put=_forbid,
            get=_forbid,
            connect=_forbid,
            open=_forbid,
        )
    ]
    lab = ingest(projects, hosts)
    for seam in ("products", "dev_tools"):
        rows = listing.lab_rows(lab, projects, seam).rows
        declared = listing.declared_rows(projects, seam)
        assert len(rows) == len(declared) == 1
        for row in (*rows, *declared):
            assert (row.variant, row.instrumented) == (listing.ANY_VARIANT, "missing")


# ── variant and instrumented cells ───────────────────────────────────────────


def _artifact(tmp_path, name, body: bytes):
    path = tmp_path / name
    path.write_bytes(body)
    return path


def _shell(tmp_path, name, **params):
    return DeclaredEntry(
        name=name,
        kind="shell",
        seam="products",
        owner="project1",
        base_dir=tmp_path,
        params=params,
    )


def test_declared_rows_show_the_variant_or_any():
    entries = [
        _entry("project1", "fw", artifact="a", variant="field"),
        _entry("project1", "fw", artifact="b"),
    ]
    rows = listing.declared_rows([_project("project1", products=entries)], "products")
    assert [r.variant for r in rows] == ["field", listing.ANY_VARIANT]


def test_declared_rows_scan_the_anchored_artifact(tmp_path):
    from otto.host.product import INSTRUMENTATION_MARKERS

    instrumented = _artifact(
        tmp_path, "yes.bin", b"\x00" + next(iter(INSTRUMENTATION_MARKERS)) + b"\x00"
    )
    clean = _artifact(tmp_path, "no.bin", b"plain")
    (tmp_path / "fw.tar.gz").write_bytes(b"archive")
    project = fake_project(
        "project1",
        root=tmp_path,
        project_scope=None,
        declared_dev_tools=[],
        declared_products=[
            _shell(tmp_path, "a", artifact=instrumented.name),
            _shell(tmp_path, "b", artifact=clean.name),
            _shell(tmp_path, "c", artifact="not-built.bin"),
            _shell(tmp_path, "d", artifact="fw.tar.gz"),
            DeclaredEntry(
                name="e",
                kind="docker_image",
                seam="products",
                owner="project1",
                base_dir=tmp_path,
                params={"image": "img"},
            ),
            _shell(tmp_path, "f", artifact=clean.name, instrumented=True),
        ],
    )
    rows = listing.declared_rows([project], "products")
    assert [(r.name, r.instrumented) for r in rows] == [
        ("a", "yes"),
        ("b", "no"),
        ("c", "missing"),
        ("d", "unknown"),
        ("e", "unknown"),
        ("f", "yes"),
    ]


def test_lab_rows_answer_instrumented_from_the_built_product(ingest, tmp_path):
    from otto.host.product import INSTRUMENTATION_MARKERS

    hit = _artifact(tmp_path, "hit.bin", next(iter(INSTRUMENTATION_MARKERS)))
    entries = [
        _shell(tmp_path, "agent", artifact=hit.name),
        _shell(tmp_path, "gone", artifact="gone.bin"),
    ]
    projects = [
        fake_project(
            "project1",
            root=tmp_path,
            project_scope=None,
            declared_products=entries,
            declared_dev_tools=[],
        )
    ]
    with registering_project("project1"):
        register_product_provider(lambda host: [ProbeProduct("probe")])
    lab = ingest(projects, [_host("test1")])
    rows = listing.lab_rows(lab, projects, "products").rows
    assert [(r.name, r.instrumented, r.variant) for r in rows] == [
        ("agent", "yes", listing.ANY_VARIANT),
        ("gone", "missing", listing.ANY_VARIANT),
        # the ABC default: a code product that cannot tell
        ("probe", "unknown", listing.ANY_VARIANT),
    ]


def test_lab_rows_show_the_variant_the_entry_declared(ingest):
    from otto.invocation import RunPolicy, install_policy, reset_binding

    field = _entry("project1", "fw", artifact="field.bin", variant="field")
    projects = [
        _project("project1", products=[field, _entry("project1", "fw", artifact="any.bin")])
    ]
    binding = install_policy(RunPolicy(variant="field"))  # the run's variant, as ingest reads it
    try:
        lab = ingest(projects, [_host("test1")])
        rows = listing.lab_rows(lab, projects, "products").rows
    finally:
        reset_binding(binding)
    assert [(r.name, r.variant, r.artifact) for r in rows] == [("fw", "field", "field.bin")]


def test_a_variant_skipped_entry_is_unused_with_the_run_named(ingest):
    from otto.invocation import RunPolicy, install_policy, reset_binding

    field = _entry("project1", "fw", artifact="field.bin", variant="field")
    projects = [
        _project("project1", products=[field, _entry("project1", "fw", artifact="any.bin")])
    ]
    binding = install_policy(RunPolicy(variant="debug"))  # the run's variant, as ingest reads it
    try:
        lab = ingest(projects, [_host("test1")])
        result = listing.lab_rows(lab, projects, "products")
    finally:
        reset_binding(binding)
    assert [(u.name, u.reason) for u in result.unused] == [("fw", "variant 'field' (run is debug)")]


def test_a_product_on_three_hosts_is_scanned_once_per_listing(ingest):
    calls = []

    class CountedProduct(ProbeProduct):
        def instrumented(self):
            calls.append(self.name)
            return True

    with registering_project("project1"):
        register_product_provider(lambda host: [CountedProduct("agent")])
    projects = [_project("project1")]
    lab = ingest(projects, [_host("test1"), _host("test2"), _host("test3")])
    calls.clear()  # ingest itself may ask; count only the listing's scans
    (row,) = listing.lab_rows(lab, projects, "products").rows
    assert (row.instrumented, row.hosts) == ("yes", ["test1", "test2", "test3"])
    assert calls == ["agent"]


def test_two_provider_products_of_one_class_keep_their_own_verdicts(ingest):
    # The memo is per definition, never per class: a shared verdict here would
    # be a measurement the listing never made.
    class Verdict(ProbeProduct):
        def __init__(self, name, answer):
            super().__init__(name)
            self.answer = answer

        def instrumented(self):
            return self.answer

    with registering_project("project1"):
        register_product_provider(lambda host: [Verdict("a", True), Verdict("b", False)])
    projects = [_project("project1")]
    lab = ingest(projects, [_host("test1")])
    rows = listing.lab_rows(lab, projects, "products").rows
    assert [(r.name, r.instrumented) for r in rows] == [("a", "yes"), ("b", "no")]


def _counting_reads(monkeypatch, after_first=None) -> list:
    """Every path ``_scan_file`` opens, in order; *after_first* runs once, after the first."""
    import otto.host.product as product_mod

    opened: list = []
    real = product_mod._scan_file

    def counting(path):
        found = real(path)
        opened.append(path)
        if after_first is not None and len(opened) == 1:
            after_first()
        return found

    monkeypatch.setattr(product_mod, "_scan_file", counting)
    return opened


def _declared_on_three_hosts(ingest, tmp_path, artifact):
    projects = [
        fake_project(
            "project1",
            root=tmp_path,
            project_scope=None,
            declared_dev_tools=[],
            declared_products=[_shell(tmp_path, "agent", artifact=artifact.name)],
        )
    ]
    lab = ingest(projects, [_host("test1"), _host("test2"), _host("test3")])
    return lambda: listing.lab_rows(lab, projects, "products").rows


def test_a_declared_product_on_three_hosts_reads_its_artifact_once(ingest, tmp_path, monkeypatch):
    artifact = _artifact(tmp_path, "agent.bin", b"plain")
    rows = _declared_on_three_hosts(ingest, tmp_path, artifact)
    opened = _counting_reads(monkeypatch)
    (row,) = rows()
    assert (row.instrumented, row.hosts) == ("no", ["test1", "test2", "test3"])
    assert opened == [artifact]


def test_a_later_listing_sees_a_rebuilt_artifact(ingest, tmp_path, monkeypatch):
    artifact = _artifact(tmp_path, "agent.bin", b"plain")
    rows = _declared_on_three_hosts(ingest, tmp_path, artifact)
    opened = _counting_reads(monkeypatch)
    assert [r.instrumented for r in rows()] == ["no"]
    artifact.write_bytes(b"rebuilt __gcov_init")
    assert [r.instrumented for r in rows()] == ["yes"]
    assert opened == [artifact, artifact]


def test_an_artifact_rebuilt_during_a_listing_is_shown_as_each_host_read_it(
    ingest, tmp_path, monkeypatch
):
    # The verdict is shared for the file's state, never for the definition: a
    # rebuild between two hosts is read again, as an unshared scan would.
    artifact = _artifact(tmp_path, "agent.bin", b"plain")
    rows = _declared_on_three_hosts(ingest, tmp_path, artifact)
    opened = _counting_reads(
        monkeypatch, after_first=lambda: artifact.write_bytes(b"rebuilt __gcov_init")
    )
    assert [(r.instrumented, r.hosts) for r in rows()] == [
        ("no", ["test1"]),
        ("yes", ["test2", "test3"]),
    ]
    assert opened == [artifact, artifact]


def test_instrumented_cell_for_a_code_dev_tool_that_says_so(ingest):
    class InstrumentedTool(ProbeTool):
        def instrumented(self):
            return True

    with registering_project("project1"):
        register_dev_tool_provider(lambda host: [InstrumentedTool("kcov")])
    projects = [_project("project1")]
    lab = ingest(projects, [_host("test1")])
    (row,) = listing.lab_rows(lab, projects, "dev_tools").rows
    assert row.instrumented == "yes"


class _CellItem:
    """A built item double: just what :func:`listing.instrumented_cell` reads."""

    def __init__(self, artifact, *, stages, verdict="absent"):
        self.artifact = artifact
        self.stages_artifact = stages
        if verdict != "absent":
            self.instrumented = lambda: verdict


def test_a_registry_reference_is_unknown_not_missing():
    item = _CellItem(Path("registry.local/app:1.0"), stages=False, verdict=None)
    assert listing.instrumented_cell(item) == "unknown"


def test_a_declared_verdict_answers_even_for_a_registry_reference():
    item = _CellItem(Path("registry.local/app:1.0"), stages=False, verdict=True)
    assert listing.instrumented_cell(item) == "yes"


def test_a_declared_verdict_beats_an_absent_artifact():
    item = _CellItem(Path("/nowhere/fw.bin"), stages=True, verdict=True)
    assert listing.instrumented_cell(item) == "yes"


def test_a_staged_artifact_that_is_absent_and_undecided_is_missing():
    item = _CellItem(Path("/nowhere/fw.bin"), stages=True, verdict=None)
    assert listing.instrumented_cell(item) == "missing"


def test_a_built_item_without_instrumented_is_scanned_like_the_declared_view(tmp_path):
    from otto.host.product import INSTRUMENTATION_MARKERS

    hit = _artifact(tmp_path, "hit.ko", b"\x00" + next(iter(INSTRUMENTATION_MARKERS)) + b"\x00")
    clean = _artifact(tmp_path, "clean.ko", b"plain")
    absent = tmp_path / "absent.ko"
    cells = [
        listing.instrumented_cell(_CellItem(hit, stages=True)),
        listing.instrumented_cell(_CellItem(clean, stages=True)),
        listing.instrumented_cell(_CellItem(absent, stages=True)),
    ]
    assert cells == ["yes", "no", "missing"]


def test_a_plain_dev_tool_is_scanned_through_the_lab_rows(ingest, tmp_path):
    from otto.host.product import INSTRUMENTATION_MARKERS

    hit = _artifact(tmp_path, "hit.ko", next(iter(INSTRUMENTATION_MARKERS)))

    class ScannedTool(ProbeTool):
        artifact = hit
        stages_artifact = True

    with registering_project("project1"):
        register_dev_tool_provider(lambda host: [ScannedTool("kmodlike")])
    projects = [_project("project1")]
    lab = ingest(projects, [_host("test1")])
    (row,) = listing.lab_rows(lab, projects, "dev_tools").rows
    assert row.instrumented == "yes"


# ── Only the participating projects ──────────────────────────────────────────────


def test_list_products_lab_view_skips_non_participating_owner(ingest):
    projects = [
        _project("project1", products=[_entry("project1", "agent", artifact="a")]),
        _project("project2", products=[_entry("project2", "fw", artifact="f")]),
    ]
    lab = ingest(projects, [_host("test1")])
    result = listing.lab_rows(lab, projects[:1], "products")
    assert [r.name for r in result.rows] == ["agent"]
    assert [u.name for u in result.unused] == []
    assert [r.name for r in listing.lab_rows(lab, projects, "products").rows] == ["agent", "fw"]


def test_list_products_unused_list_participants_only(ingest):
    with registering_project("project1"):
        register_product_provider(lambda host: [ProbeProduct("agent")])
    with registering_project("project2"):
        register_product_provider(lambda host: [ProbeProduct("agent")])
    projects = [_project("project1"), _project("project2")]
    lab = ingest(projects, [_host("test1")])
    assert [u.project for u in listing.lab_rows(lab, projects, "products").unused] == ["project2"]
    assert listing.lab_rows(lab, projects[:1], "products").unused == []


def test_unused_declared_and_providers_over_targetable(ingest):
    """What is unused is judged over the hosts the run may target, not the whole lab."""
    with registering_project("project1"):
        register_product_provider(lambda host: [ProbeProduct("agent")] if host.id == "out" else [])
    with registering_project("project2"):
        register_product_provider(lambda host: [ProbeProduct("agent")] if host.id == "out" else [])
    projects = [
        _project(
            "project1", products=[_entry("project1", "fw", artifact="f", match={"id": "out"})]
        ),
        _project("project2"),
    ]
    whole = ingest(projects, [_host("in"), _host("out")])
    view = SimpleNamespace(name=whole.name, hosts={"in": whole.hosts["in"]})

    # Declared, matching only ``out``: built there, so unused only when ``out`` is not read.
    assert listing.lab_rows(whole, projects, "products").unused == [
        listing.UnusedEntry(
            "agent", "code (ProbeProduct)", "project2", "shadowed by an earlier entry named 'agent'"
        )
    ]
    assert listing.lab_rows(view, projects, "products").unused == [
        listing.UnusedEntry("fw", "shell", "project1", "no host matches")
    ]


def test_lab_rows_show_the_install_dir(ingest, monkeypatch):
    monkeypatch.setattr(product_mod, "_creates_stage_dir", lambda host: True)
    projects = [
        _project(
            "project1",
            products=[
                _entry("project1", "placed", artifact="a", install_dir="/usr/local/bin"),
                _entry("project1", "plain", artifact="b"),
            ],
        )
    ]
    lab = ingest(projects, [_host("test1")])
    rows = {r.name: r for r in listing.lab_rows(lab, projects, "products").rows}
    assert rows["placed"].install_dir == "/usr/local/bin"
    assert rows["plain"].install_dir == ""


def test_declared_rows_show_the_install_dir():
    projects = [
        _project(
            "project1",
            products=[
                _entry("project1", "placed", artifact="a", install_dir="/usr/local/bin"),
                _entry("project1", "plain", artifact="b"),
            ],
        )
    ]
    rows = listing.declared_rows(projects, "products")
    assert [(r.name, r.install_dir) for r in rows] == [("placed", "/usr/local/bin"), ("plain", "")]


def test_both_views_print_the_same_install_dir_for_one_entry(ingest, monkeypatch):
    monkeypatch.setattr(product_mod, "_creates_stage_dir", lambda host: True)
    projects = [
        _project(
            "project1",
            products=[_entry("project1", "placed", artifact="a", install_dir="/opt/bin")],
        )
    ]
    lab = ingest(projects, [_host("test1")])
    declared = listing.declared_rows(projects, "products")[0]
    built = listing.lab_rows(lab, projects, "products").rows[0]
    assert declared.install_dir == built.install_dir == "/opt/bin"


def test_the_install_dir_column_shows_only_when_a_row_sets_one():
    plain = [_project("project1", products=[_entry("project1", "plain", artifact="b")])]
    placed = [
        _project(
            "project1",
            products=[
                _entry("project1", "plain", artifact="b"),
                _entry("project1", "placed", artifact="a", install_dir="/opt/bin"),
            ],
        )
    ]
    assert not listing.has_install_dirs(listing.declared_rows(plain, "products"))
    assert listing.has_install_dirs(listing.declared_rows(placed, "products"))
    assert not listing.has_install_dirs([])
