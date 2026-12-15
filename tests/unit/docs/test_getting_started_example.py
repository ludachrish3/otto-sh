"""The Getting Started example project is a real otto project (spec 2026-08-27 §3, §4 tier 1).

Everything the pages include is a fragment of these files, so they must load
through the same code every user's project loads through: ``Project`` parses the
settings, ``build_lab`` renders the project's lab template and builds every lab,
and a stray key fails here before it can fail for a reader.
"""

import ast
import subprocess
import sys
import tarfile
from pathlib import Path, PurePosixPath

import pytest

from otto.config.project import Project
from otto.host.product import gcov_prefix_strip, plan_of
from otto.reservations import SupportsResourceHolders
from otto.session import build_lab
from otto.testing import assert_reservation_backend_conforms
from scripts.build_example_archives import build
from tests._fixtures.gitrepo import git_env
from tests._fixtures.gs_example import EXAMPLE, load_example_lab
from tests._fixtures.gs_example import LIBS as _LIBS
from tests._fixtures.gs_example import import_gs_example as _import_gs_example
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.templating import conftest as _templating

# The binding proof every templated test file carries: these labs render.
jsonnet_binding_under_test = _templating.jsonnet_binding_under_test

TWIN = CHECKOUT_ROOT / "docs" / "examples" / "getting-started-inventory"
_MIRROR_SOURCE = CHECKOUT_ROOT / "tests" / "custom_hosts" / "custom_hosts" / "zephyr_inline.py"
_API_SAMPLE = CHECKOUT_ROOT / "src" / "otto" / "examples" / "session_setup.py"
_UNIX = ["test1", "test2", "test3"]
_ATTRS = [
    "id",
    "ip",
    "element",
    "is_virtual",
    "site",
    "rack",
    "shelf",
    "docker_capable",
    "valid_terms",
    "valid_transfers",
    "console_options",
    "source_lab",
    "lab_info",
    "hop",
    "resources",
]


def test_settings_parse_as_a_real_project() -> None:
    project = Project(root=EXAMPLE)
    assert project.name == "gs"
    assert [s.backend for s in project.lab_sources] == ["jsonnet"]


@pytest.mark.parametrize("lab", ["unix", "busybox", "embedded", "pyrepl"])
def test_every_lab_loads(lab: str) -> None:
    built = load_example_lab(lab)
    assert built.hosts, lab


def test_the_bed_is_all_there() -> None:
    # otto's `slug()` (src/otto/host/remote_host.py) replaces every run of
    # non-[a-z0-9] characters -- including `_` -- with a single `-` when
    # composing an id from an element name; a locked stability contract, so
    # these element names (copied verbatim from the bed fixture) slug to
    # hyphenated ids below even though the source data spells them with `_`.
    ids = set(load_example_lab("unix+busybox+embedded").hosts) - {"local"}
    assert ids == {
        "test1",
        "test2",
        "test3",
        "test4",
        "zephyr37-fat",
        "zephyr37-lfs",
        "zephyr37-nofs",
        "zephyr27-fat",
        "zephyr44-lfs",
        "zephyr37-llext",
        "zephyr44-llext",
        "bb1161-qemu",
        "bb1211-qemu",
        "bb1281-qemu",
        "bb1310-qemu",
        "bb1350-qemu",
    }


def test_the_example_console_hosts_mirror_the_bed() -> None:
    """Every console the bed wires, the example declares the same way (server, port)."""
    hosts = load_example_lab("unix+busybox+embedded").hosts
    for host_id, server, port in (
        ("test2", "test1", 4001),
        ("bb1350-qemu", "test1", 2450),
        ("zephyr37-nofs", "test4", 2325),
        ("zephyr37-llext", "test4", 2323),
        ("zephyr44-llext", "test4", 2324),
    ):
        host = hosts[host_id]
        assert "console" in host.valid_terms, host_id
        assert (host.console_options.server, host.console_options.port) == (server, port), host_id


def _drop_leading_docstring(body: list[ast.stmt]) -> list[ast.stmt]:
    """Drop *body*'s leading ``Expr(Constant(str))`` docstring statement, if any."""
    first = body[0] if body else None
    if (
        isinstance(first, ast.Expr)
        and isinstance(first.value, ast.Constant)
        and isinstance(first.value.value, str)
    ):
        return body[1:]
    return body


def _strip_docstrings(node: ast.ClassDef) -> ast.ClassDef:
    """Drop the class docstring and every method's docstring from *node*, in place.

    The guard compares behaviour, not prose: prose (docstrings) may differ
    between the mirror and the copy; behaviour may not.
    """
    node.body = _drop_leading_docstring(node.body)
    for child in node.body:
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
            child.body = _drop_leading_docstring(child.body)
    return node


def _frame_nodes(path: Path) -> list[str]:
    tree = ast.parse(path.read_text())
    keep = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "ZephyrInlineRetcodeFrame":
            keep.append(ast.dump(_strip_docstrings(node), include_attributes=False))
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "_RETCODE_RE" for t in node.targets
        ):
            keep.append(ast.dump(node, include_attributes=False))
    assert len(keep) == 2, f"{path}: expected the class and _RETCODE_RE, found {len(keep)} nodes"
    return keep


def test_the_zephyr_27_frame_mirrors_the_bed_module() -> None:
    """Ruling 3: copyable example, zero drift -- compared by AST with
    docstrings stripped, so prose may differ; behaviour may not.
    """
    assert _frame_nodes(_LIBS / "gs_example" / "zephyr_inline.py") == _frame_nodes(_MIRROR_SOURCE)


def _enter_python_node(path: Path) -> str:
    """Return *path*'s ``enter_python`` definition as an AST dump, docstring dropped.

    Same contract as ``_frame_nodes`` above and for the same reason: the two
    copies are a copyable example and the API sample it was copied from, so
    prose may differ between them and behaviour may not.
    """
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "enter_python":
            node.body = _drop_leading_docstring(node.body)
            return ast.dump(node, include_attributes=False)
    raise AssertionError(f"{path}: no `enter_python` definition to compare")


def test_the_example_enter_python_mirrors_the_api_sample() -> None:
    """The example project's two-dialect hook IS ``otto.examples.session_setup``'s."""
    assert _enter_python_node(_LIBS / "gs_example" / "enter_python.py") == _enter_python_node(
        _API_SAMPLE
    )


def test_the_referenced_twin_builds_the_same_unix_lab() -> None:
    """Spec §3: two states of one lab, allowed only because this proves them equal.

    The twin is built as its own project, so its ``[inventory]`` and
    ``[creds]`` tables and its template's qualified references resolve as
    they do for a user.
    """
    # Explicit, not leaned on as a side effect of the `load_example_lab` call
    # below: the REFERENCED load needs the example project's init module
    # registered too, and spelling that out here means this test's own
    # dependency does not hide behind another line's incidental import.
    _import_gs_example()
    inline = load_example_lab("unix")
    referenced = build_lab([Project(root=TWIN)], labs=["unix"])
    assert set(inline.hosts) == set(referenced.hosts)
    for name in _UNIX:
        a, b = inline.hosts[name], referenced.hosts[name]
        assert {k: getattr(a, k) for k in _ATTRS} == {k: getattr(b, k) for k in _ATTRS}, name
        # Every cred, proxied ones included: the twin's template carries the
        # route (and two login-only placeholders that pin the order), the creds
        # store the passwords, and the merge composes them (spec 2026-09-06 §6.4).
        assert [(c.login, c.password, c.proxy, c.via, c.params) for c in a.creds] == [
            (c.login, c.password, c.proxy, c.via, c.params) for c in b.creds
        ], name
        assert {k: (i.ip, i.subnet) for k, i in a.interfaces.items()} == {
            k: (i.ip, i.subnet) for k, i in b.interfaces.items()
        }, name
        assert b.inventory_ref.key == name
        assert a.inventory_ref.referenced is False


def _team_file_backend(username: str = "chris"):
    _import_gs_example()
    from gs_example.reservations import TeamFileBackend

    return TeamFileBackend(project_root=EXAMPLE, username=username, path="team-reservations.txt")


def test_the_example_reservation_backend_conforms() -> None:
    assert_reservation_backend_conforms(
        _team_file_backend(),
        known_user="chris",
        known_resources=["bb-bench", "bb1350-chassis", "bb1350-slot"],
        # The example IS meant to answer the inverted query, so assert the
        # capability set rather than letting its absence skip the holder rules.
        expect_holders=True,
    )


def test_the_example_reservation_backend_answers_the_inverted_query() -> None:
    """``expect_holders=True`` above pins that the capability EXISTS; this pins
    what it answers -- the multi-holder shape the refusal message renders.
    """
    backend = _team_file_backend()
    assert isinstance(backend, SupportsResourceHolders)
    # bb-bench is held by two people -- the multi-holder case the refusal renders.
    assert sorted(h.user for h in backend.holders("bb-bench")) == ["chris", "dana"]
    assert backend.holders("not-a-resource") == []


def test_the_example_reservation_backend_reports_open_ended_rows() -> None:
    """The file records no times, so every row says so with None -- not a sentinel."""
    rows = _team_file_backend().reservations
    assert [r.resource for r in rows] == ["bb-bench", "bb1350-chassis", "bb1350-slot"]
    assert all(r.start is None and r.end is None for r in rows)


def test_the_twin_is_a_real_project_that_shares_the_examples_project_code() -> None:
    project = Project(root=TWIN)
    assert project.init == ["gs_example"]
    assert [p.name for p in project.libs] == ["libs"]  # ../getting-started/libs, anchored
    assert project.libs[0].resolve() == (TWIN / "../getting-started/libs").resolve()
    assert project.creds_settings["backend"] == "json"


def test_the_download_ships_both_projects_side_by_side(tmp_path) -> None:
    """One archive, so the twin's ``../getting-started/libs`` resolves where a reader unpacks."""
    (built,) = build(EXAMPLE.parent, tmp_path, checkout=CHECKOUT_ROOT, only={"getting-started"})
    assert built.name == "getting-started.tar.gz"
    with tarfile.open(built) as tar:
        names = sorted(tar.getnames())
    tracked = subprocess.run(
        [
            "git",
            "-C",
            str(CHECKOUT_ROOT),
            "ls-files",
            "--",
            str(EXAMPLE.relative_to(CHECKOUT_ROOT)),
            str(TWIN.relative_to(CHECKOUT_ROOT)),
        ],
        capture_output=True,
        text=True,
        check=True,
        env=git_env(tmp_path / "home"),
    ).stdout.split()
    assert names == sorted(
        PurePosixPath(p).relative_to("docs/examples").as_posix() for p in tracked
    )
    assert "getting-started-inventory/.otto/settings.toml" in names
    assert "getting-started/libs/gs_example/__init__.py" in names


def _loaded() -> Project:
    """The example project with its list files read, as bootstrap reads them after discovery."""
    from otto.config.declared_lists import lazy_declared_view

    project = Project(root=EXAMPLE)
    project.load_declared_files(view=lazy_declared_view([project]))
    return project


def test_the_worked_examples_agent_is_a_declared_class_entry() -> None:
    from otto.host.product import ShellProduct

    project = _loaded()
    (agent,) = [e for e in project.declared_products if e.name == "agent"]
    assert agent.cls == "gs_example.products:AgentBinary"
    assert agent.kind is None
    assert agent.params["artifact"] == "build/agent"
    assert agent.params["cov_dir"] == "/var/cov/agent"
    assert "gs_example.products" not in project.init
    # The dev tool is data too: a shell entry, with no provider module left in init.
    (probe,) = [e for e in project.declared_dev_tools if e.name == "trace-probe"]
    assert probe.kind == "shell"
    assert probe.cls is None
    assert "gs_example.dev_tools" not in project.init
    _import_gs_example()
    from otto.host.product import PRODUCT_KIND_BUILDER

    host = type(
        "H",
        (),
        {
            "id": "bb1350-qemu",
            "source_lab": "",
            "os_type": "busybox",
            "default_dest_dir": None,
            "cached_login_home": None,
        },
    )()
    (built,) = PRODUCT_KIND_BUILDER.build([agent], host)
    assert isinstance(built, ShellProduct)
    assert type(built).__name__ == "AgentBinary"
    assert plan_of(built, host).unchecked == [
        "install: AgentBinary.install (code, not previewed); override plan() to describe it"
    ]


def test_the_versions_fragment_is_a_working_provider() -> None:
    # Imported INSIDE the test: the module registers its provider at import,
    # which is the complete pattern the page shows; a module-scope import would
    # run at collection inside the test-load guard. The registry snapshot
    # fixture in the root conftest drops the registration afterwards.
    from otto import context
    from otto.host import product as product_mod

    _import_gs_example()
    try:
        import importlib

        versions = importlib.import_module("gs_example.versions")
        host = type(
            "H",
            (),
            {
                "id": "test1",
                "os_type": "unix",
                "element": type("E", (), {"metadata": {"agent_versions": ["1.2", "1.3"]}})(),
            },
        )()
        token = context.set_variant(value="field")
        try:
            built = versions.agents_for(host)
        finally:
            context.reset_variant(token=token)
        assert [p.name for p in built] == ["agent-1.2", "agent-1.3"]
        assert all(str(p.artifact).endswith("-field") for p in built)
        assert all(p.artifact.is_absolute() for p in built)
        assert any(
            fn is versions.agents_for for fn, _owner in product_mod.registered_product_providers()
        )
    finally:
        sys.modules.pop("gs_example.versions", None)


@pytest.mark.parametrize(
    ("element_metadata", "role"),
    [({"role": "hub"}, "hub"), ({}, "node"), (None, "node")],
    ids=["hub", "no-role", "no-element"],
)
def test_the_agent_install_passes_the_elements_role(element_metadata, role) -> None:
    import asyncio

    from otto.host.product import PRODUCT_KIND_BUILDER
    from otto.result import CommandResult, Results
    from otto.utils import Status

    project = _loaded()
    (entry,) = [e for e in project.declared_products if e.name == "agent"]
    _import_gs_example()
    ran: list[str] = []
    element = None
    if element_metadata is not None:
        element = type("E", (), {"metadata": element_metadata})()

    class FakeHost:
        id = "bb1350-qemu"
        source_lab = ""
        os_type = "busybox"
        default_dest_dir = "/opt/agent"
        cached_login_home = "/root"

        async def run(self, cmd):
            ran.append(cmd)
            return Results.collect(
                items=[CommandResult(status=Status.Success, output="", command=cmd)]
            )

    FakeHost.element = element
    host = FakeHost()
    (agent,) = PRODUCT_KIND_BUILDER.build([entry], host)
    result = asyncio.run(agent.install(host))
    assert result.is_ok
    expected = (
        "chmod +x /opt/agent/agent && GCOV_PREFIX=/var/cov/agent "
        f"GCOV_PREFIX_STRIP={gcov_prefix_strip(build_root=PurePosixPath(EXAMPLE))} "
        f"/opt/agent/agent --install --role {role}"
    )
    assert ran == [expected]
