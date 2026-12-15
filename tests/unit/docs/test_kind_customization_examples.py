"""Each kind's worked customization does what its plan says, and its page shows that plan.

``docs/configuration/declared-products-tools.md`` teaches one subclass per
product kind and dev-tool kind, from real files under ``docs/examples/``: the
class, and a list fragment beside it. For every example this suite

- renders the fragment, a ``.jsonnet`` list, and validates its one entry as the
  loader validates a list file, then builds it through the registry's
  ``class`` route;
- runs the class's real hooks against a host that records them in the plan's
  vocabulary, and expects exactly the lines :func:`~otto.host.product.plan_of`
  previews, with no note (the example overrides ``plan``);
- drives a plan the kind refuses, and expects no added install line;
- renders the ``otto -n`` block the page includes and compares it with the
  file beside the example, so the page cannot drift.

The ``.dry-run.out`` files are written by this module's ``render`` helper;
after changing an example, regenerate them with
``uv run python -m tests.unit.docs.test_kind_customization_examples``.
"""

import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from otto.config.declared_lists import entries_from_objects
from otto.config.scope import Seam
from otto.declared import DeclaredEntry
from otto.host import (  # noqa: F401 — imports register the kinds
    docker_image_kind,
    embedded_kind,
    kmod_kind,
    kmod_tool_kind,
)
from otto.host.dev_tool import DEV_TOOL_KIND_BUILDER
from otto.host.product import PRODUCT_KIND_BUILDER, ProductPlan, plan_of
from otto.kmodcov import INTERFACE
from otto.project.plan import HostPlan, ProductPlanEntry, ProjectPlan
from otto.project.render import render_plan
from tests._fixtures.declared_lists import list_objects
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.recording_hosts import EmbeddedPlanRecorder, PlanRecorder

_EXAMPLES = CHECKOUT_ROOT / "docs" / "examples"
_MODULES = "cat /proc/modules"
_DOCKER_PROBE = "command -v docker"
_HOST_ID = "dut"


@dataclass(frozen=True)
class Example:
    """One kind's worked customization: where it lives and how its hooks are driven."""

    kind: str
    project: str
    """The example project's directory under ``docs/examples``."""
    lib: str
    """The project's import root, relative to the project."""
    module: str
    """The example's dotted module name."""
    seam: "Seam"
    reads: tuple[str, ...] = ()
    """Commands a hook READS the host with (filtered out: a plan shows actions)."""
    resident: str | None = None
    """``/proc/modules`` output that makes the module resident, for an uninstall."""
    refused: dict = field(default_factory=dict)
    """Param changes that make the kind's plan refuse the install on a bare host."""

    @property
    def stem(self) -> str:
        return self.module.rsplit(".", 1)[1]

    @property
    def directory(self) -> Path:
        return _EXAMPLES / self.project / self.lib / Path(*self.module.split(".")[:-1])

    @property
    def fragment(self) -> Path:
        return self.directory / f"{self.stem}.jsonnet"

    @property
    def rendered(self) -> Path:
        return self.directory / f"{self.stem}.dry-run.out"


EXAMPLES = [
    Example(
        "shell product",
        "getting-started",
        "libs",
        "gs_example.custom_shell_product",
        "products",
        refused={"stage_dir": None},
    ),
    Example(
        "shell tool",
        "getting-started",
        "libs",
        "gs_example.custom_shell_tool",
        "dev_tools",
        refused={"stage_dir": None},
    ),
    Example(
        "kmod product",
        "quickstart-kmod",
        "pylib",
        "quickstart_kmod.custom_kmod",
        "products",
        reads=(_MODULES,),
        resident="qs_wordcount 16384 0 - Live 0x0\n",
        refused={"stage_dir": None},
    ),
    Example(
        "kmod tool",
        "quickstart-kmod",
        "pylib",
        "quickstart_kmod.custom_kmod_tool",
        "dev_tools",
        reads=(_MODULES,),
        resident="test_driver 16384 0 - Live 0x0\n",
        refused={"stage_dir": None},
    ),
    Example(
        "kmodcov tool",
        "quickstart-kmod",
        "pylib",
        "quickstart_kmod.custom_kmodcov_tool",
        "dev_tools",
        reads=(_MODULES,),
        resident="otto_kmodcov 16384 0 - Live 0x0\n",
        refused={"stage_dir": None},
    ),
    Example(
        "docker image product",
        "quickstart-docker",
        "pylib",
        "quickstart_docker.custom_docker_image",
        "products",
        reads=(_DOCKER_PROBE, "docker image inspect --format '{{.Id}}' quickstart-banner:latest"),
        refused={"image": "build/banner.tar"},
    ),
    Example(
        "embedded product",
        "quickstart-embedded",
        "pylib",
        "quickstart_embedded.custom_embedded",
        "products",
    ),
]


class _BareHost:
    """A host with no staging directory to name and no binary loader: every kind's plan refuses."""

    id = _HOST_ID
    name = _HOST_ID
    default_dest_dir = Path()
    cached_login_home = None
    loader = None
    dev_tools = ()

    def configured_login_user(self) -> str:
        return "tester"


def _entry(example: Example, base_dir: Path, **changes: object) -> DeclaredEntry:
    """The fragment's one entry, rendered and validated as a project's list file is."""
    (entry,) = entries_from_objects(
        list_objects(example.fragment),
        seam=example.seam,
        owner=example.project,
        root=base_dir,
        origin=example.fragment,
    )
    for key, value in changes.items():
        if value is None:
            entry.params.pop(key, None)
        else:
            entry.params[key] = value
    return entry


def _build(example: Example, entry: DeclaredEntry, host: object):
    """Build *entry* as the registry builds a ``class =`` entry."""
    assert entry.cls == f"{example.module}:{entry.cls.rsplit(':', 1)[1]}"
    builder = PRODUCT_KIND_BUILDER if example.seam == "products" else DEV_TOOL_KIND_BUILDER
    (built,) = builder.build([entry], host)
    assert type(built).__module__ == example.module
    return built


def _stub_artifacts(entry: DeclaredEntry, base_dir: Path) -> None:
    """Create the entry's local file, as a built project would have it."""
    local = entry.params.get("artifact")
    if local is not None:
        path = base_dir / str(local)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x7fELF")


def _host(example: Example) -> "PlanRecorder | EmbeddedPlanRecorder":
    host = EmbeddedPlanRecorder() if example.kind == "embedded product" else PlanRecorder()
    host.id = host.name = _HOST_ID
    return host


@pytest.fixture
def importable(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[Example], None]]:
    """Put an example project's import root on ``sys.path``, as its ``libs`` setting does."""
    packages: list[str] = []

    def add(example: Example) -> None:
        monkeypatch.syspath_prepend(str(_EXAMPLES / example.project / example.lib))
        packages.append(example.module.split(".")[0])

    yield add
    for name in [n for n in sys.modules if n.split(".")[0] in packages]:
        sys.modules.pop(name, None)


@pytest.fixture(autouse=True)
def _kmodcov_speaks_this_interface(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stub ``.ko`` has no MODULE_VERSION; the kmodcov kind reads it at build and install."""
    monkeypatch.setattr(
        "otto.kmodcov.library.modinfo_version", lambda _path: f"1.0+kmodcov{INTERFACE}"
    )


def _actions(lines: list[str], example: Example) -> list[str]:
    return [line for line in lines if line not in example.reads]


def render(example: Example, item: object, host: object, base_dir: Path) -> str:
    """The ``otto -n`` blocks of the example's install and uninstall, as the CLI renders them.

    The project root shows as ``/home/you/<project>`` so the page does not
    carry a temporary directory.
    """
    plan = plan_of(item, host)  # ty: ignore[invalid-argument-type]
    entry = ProductPlanEntry(item.name, plan)  # ty: ignore[unresolved-attribute]
    gaps = [f"{entry.name}: {line}" for line in plan.unchecked]
    if example.seam == "products":
        verbs = [("run install", "install", "products"), ("run uninstall", "uninstall", "products")]
    else:
        verbs = [
            ("run install-tools", "install-tools", "products"),
            ("run uninstall-tools", "uninstall-tools", "dev_tools"),
        ]
    blocks = []
    for command, verb, slot in verbs:
        host_plan = HostPlan(_HOST_ID, gaps=gaps, **{slot: [entry]})
        body = render_plan(verb, [ProjectPlan(example.project, hosts=[host_plan])])
        blocks.append(f"$ otto -n {command}\n{body}")
    text = "\n\n".join(blocks) + "\n"
    return text.replace(str(base_dir), f"/home/you/{example.project}")


async def _drive(example: Example, base_dir: Path):
    """Build the example on a recording host; return the host, the item and its plan."""
    entry = _entry(example, base_dir)
    _stub_artifacts(entry, base_dir)
    host = _host(example)
    if example.kind == "docker image product":
        host.script(_DOCKER_PROBE, "/usr/bin/docker")
        host.script(example.reads[1], "sha256:" + "f" * 64)
    item = _build(example, entry, host)
    return host, item, plan_of(item, host)


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda e: e.kind)
@pytest.mark.asyncio
async def test_the_examples_hooks_do_what_its_plan_says(example, importable, tmp_path):
    importable(example)
    host, item, plan = await _drive(example, tmp_path)
    assert not [line for line in plan.unchecked if "not previewed" in line]
    assert (await item.stage(host)).is_ok
    assert _actions(host.take(), example) == plan.stage
    assert (await item.install(host)).is_ok
    assert _actions(host.take(), example) == plan.install
    if example.resident is not None:
        host.script(_MODULES, example.resident)
    assert (await item.uninstall(host)).is_ok
    assert _actions(host.take(), example) == plan.uninstall


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda e: e.kind)
def test_a_refused_plan_carries_no_added_install_line(example, importable, tmp_path):
    importable(example)
    entry = _entry(example, tmp_path, **example.refused)
    _stub_artifacts(entry, tmp_path)
    item = _build(example, entry, _host(example))
    bare = _BareHost()
    plan = plan_of(item, bare)  # ty: ignore[invalid-argument-type]
    assert plan.install_refused
    kind_plan: ProductPlan = type(item).__mro__[1].plan(item, bare)  # the kind's own plan
    assert plan.install == kind_plan.install


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda e: e.kind)
@pytest.mark.asyncio
async def test_the_page_shows_the_examples_rendered_dry_run(example, importable, tmp_path):
    importable(example)
    host, item, _plan = await _drive(example, tmp_path)
    assert example.rendered.read_text(encoding="utf-8") == render(example, item, host, tmp_path)


def test_every_example_is_included_by_its_kinds_section():
    page = (CHECKOUT_ROOT / "docs" / "configuration" / "declared-products-tools.md").read_text(
        encoding="utf-8"
    )
    for example in EXAMPLES:
        relative = example.directory.relative_to(_EXAMPLES)
        for path in (example.fragment, example.rendered, example.directory / f"{example.stem}.py"):
            assert f"../examples/{relative}/{path.name}" in page, path


@pytest.mark.asyncio
async def test_a_module_coverage_products_plan_shows_the_kmodcov_examples_added_line(
    importable, tmp_path
):
    """The kmodcov page's claim: a consuming product's plan carries the example tool's line."""
    (example,) = [e for e in EXAMPLES if e.kind == "kmodcov tool"]
    importable(example)
    host, tool, tool_plan = await _drive(example, tmp_path)
    host.dev_tools = [tool]
    (tmp_path / "qs.ko").write_bytes(b"\x7fELF")
    product = DeclaredEntry(
        name="qs",
        kind="kmod",
        seam="products",
        owner=example.project,
        base_dir=tmp_path,
        match={},
        params={"artifact": "qs.ko", "coverage": "module", "stage_dir": "/tmp"},
    )
    (built,) = PRODUCT_KIND_BUILDER.build([product], host)
    added = tool_plan.install[-1]
    assert added == "cat /sys/module/otto_kmodcov/version"
    assert added in plan_of(built, host).install


def _regenerate() -> None:
    """Write every example's ``.dry-run.out`` from the real renderer."""
    import asyncio
    import tempfile

    import otto.kmodcov.library

    otto.kmodcov.library.modinfo_version = lambda _path: f"1.0+kmodcov{INTERFACE}"
    for example in EXAMPLES:
        sys.path.insert(0, str(_EXAMPLES / example.project / example.lib))
        with tempfile.TemporaryDirectory() as scratch:
            base_dir = Path(scratch)
            host, item, _plan = asyncio.run(_drive(example, base_dir))
            example.rendered.write_text(render(example, item, host, base_dir), encoding="utf-8")


if __name__ == "__main__":
    _regenerate()
