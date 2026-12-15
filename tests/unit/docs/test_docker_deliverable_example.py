"""The docker deliverable example keeps the shape its page teaches.

``docs/cli/docker/deliverable.md`` literalincludes the files of
``docs/examples/docker-deliverable/``: a Dockerfile that ``ADD``s a tarball
living elsewhere in the project, the ``[[docker.images]]`` entry whose
``context_files`` places it, and lab data reaching a plain compose file through
the use-case's ``env`` table; then the stack as a ``docker_compose`` product,
with a ``shell`` product in its container whose ``cov_dir`` is in a mounted
directory, in ``.otto/products.jsonnet``. Each test pins one sentence of that
page, and the dry-run tests hold the output the page shows to what otto prints.
The ``class`` customization
under ``pylib/deliverable/`` is the kind's worked example on
``docs/configuration/declared-products-tools.md``.

The ``otto run`` captures are written by the real CLI; after changing the
example, regenerate them with
``uv run python -m tests.unit.docs.test_docker_deliverable_example``.
"""

import dataclasses
import json
import re
import shutil
import sys
import tarfile
from pathlib import Path

import pytest
import tomli
import yaml

from otto.config.declared_lists import declared_check, entries_from_objects
from otto.config.project import Project
from otto.models.base import load_toml_settings
from scripts.build_example_archives import build
from tests._fixtures.declared_lists import example_list, list_objects
from tests._fixtures.entry_runner import run_entry
from tests._fixtures.example_project import copy_project, invoke_app
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.project_scaffold import make_project

EXAMPLE = CHECKOUT_ROOT / "docs" / "examples" / "docker-deliverable"
PAGE = CHECKOUT_ROOT / "docs" / "cli" / "docker" / "deliverable.md"
DRY_RUN = EXAMPLE / "output" / "compose-up-dry-run.txt"
SETTINGS = tomli.loads((EXAMPLE / ".otto" / "settings.toml").read_text())
[IMAGE] = SETTINGS["docker"]["images"]
[COMPOSE] = SETTINGS["docker"]["composes"]
[USE_CASE] = SETTINGS["docker"]["use_cases"]
PRODUCTS = example_list(EXAMPLE, "products")
REFERENCE = re.compile(r"\$\{otto:([^}]*)\}")


def test_the_dockerfile_adds_a_path_the_context_does_not_hold():
    """The ADD source is a context_files key, absent from the committed context."""
    dockerfile = (EXAMPLE / IMAGE["dockerfile"]).read_text()
    assert re.findall(r"(?m)^FROM (\S+)", dockerfile) == ["alpine:3.20"]
    [(source, _dest)] = re.findall(r"(?m)^ADD (\S+) (\S+)$", dockerfile)
    assert list(IMAGE["context_files"]) == [source]
    assert not (EXAMPLE / IMAGE["context"] / source).exists()


def test_the_tarball_lives_elsewhere_in_the_project_and_holds_the_sdk():
    [value] = IMAGE["context_files"].values()
    tarball = EXAMPLE / value
    assert not tarball.is_relative_to(EXAMPLE / IMAGE["context"])
    with tarfile.open(tarball) as archive:
        assert archive.getnames() == ["VERSION"]


def test_otto_reads_the_value_anchored_to_the_project_root():
    [image] = Project(root=EXAMPLE).docker_settings.images
    [(key, value)] = IMAGE["context_files"].items()
    assert image.context_files == ((key, EXAMPLE / value),)


def test_the_compose_file_reads_plain_variables_and_never_otto():
    """Every variable it reads comes from the use-case's env or the product's env_files."""
    text = (EXAMPLE / COMPOSE["path"]).read_text()
    assert "otto:" not in text
    read = set(re.findall(r"\$\{([A-Z_]+)\}", text))
    assert read == set(USE_CASE["env"]) | set(_env_file_keys())
    assert list(yaml.safe_load(text)["services"]) == COMPOSE["services"]


def test_every_env_value_is_a_reference_to_a_field_the_lab_file_writes():
    """Each reference is the path of a field in ``lab.json``, as the page's table says."""
    refs = [REFERENCE.fullmatch(v) for v in USE_CASE["env"].values()]
    assert all(refs), USE_CASE["env"]
    names = [m.group(1) for m in refs if m]
    assert names == [
        "host.edge.ip",
        "host.edge.interfaces.eth1.ip",
        "host.edge.metadata.vlan",
        "parent.ip",
    ]
    [edge] = _element("edge")["hosts"]
    assert edge["interfaces"]["eth1"] == "198.51.100.20"  # the short form of {"ip": ...}
    assert edge["metadata"]["vlan"] == 100


def test_the_page_includes_only_markers_the_settings_file_has():
    text = (EXAMPLE / ".otto" / "settings.toml").read_text()
    page = PAGE.read_text()
    used = set(re.findall(r":start-after: \"# doc: begin (\S+)\"", page))
    assert used == {"image", "compose", "coverage"}
    for marker in used:
        assert f"# doc: begin {marker}\n" in text
        assert f"# doc: end {marker}\n" in text


def test_the_dry_run_prints_what_the_page_shows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    copy_project(EXAMPLE, "docker-deliverable", tmp_path, monkeypatch)
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OTTO_XDIR", str(tmp_path / "xdir"))
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "me")
    monkeypatch.setenv("NO_COLOR", "1")
    result = invoke_app(
        "--lab", "example_lab", "-n", "docker", "compose", "up", "--build", "deliverable"
    )
    assert result.exit_code == 0, result.output
    flat = " ".join(result.output.split())
    shown = " ".join(DRY_RUN.read_text().split())
    start = flat.index("'deploy(deliverable)'")
    end = flat.index("--remove-orphans") + len("--remove-orphans")
    assert flat[start:end] == shown[shown.index("'deploy(") :], result.output


LAB = json.loads((EXAMPLE / "lab_data" / "lab.json").read_text())


def _element(name: str) -> dict:
    """The lab element called *name*."""
    [element] = [e for e in LAB["elements"] if e["name"] == name]
    return element


def _ip(host_id: str) -> str:
    """The ip of the one host of the lab element *host_id* (its host takes the element's name)."""
    [host] = _element(host_id)["hosts"]
    return host["ip"]


def test_the_example_ships_as_a_download_holding_every_file_the_page_names(tmp_path: Path):
    (built,) = build(EXAMPLE.parent, tmp_path, checkout=CHECKOUT_ROOT, only={"docker-deliverable"})
    with tarfile.open(built) as tar:
        names = set(tar.getnames())
    for member in (
        "lab_data/lab.json",
        ".otto/settings.toml",
        ".otto/products.jsonnet",
        IMAGE["dockerfile"],
        COMPOSE["path"],
        *IMAGE["context_files"].values(),
        *PRODUCTS[0]["env_files"],
        "src/agent/agent.c",
        "pylib/deliverable/__init__.py",
        "pylib/deliverable/custom_compose.py",
        "pylib/deliverable/custom_compose.jsonnet",
    ):
        assert f"docker-deliverable/{member}" in names, sorted(names)
    page = PAGE.read_text()
    assert "/_static/generated/examples/docker-deliverable.tar.gz" in page
    assert "tar xzf docker-deliverable.tar.gz && cd docker-deliverable" in page


def test_every_reference_names_parent_or_a_host_id_in_the_lab():
    ids = {e["name"] for e in LAB["elements"]}
    for value in USE_CASE["env"].values():
        [path] = REFERENCE.findall(value)
        parts = path.split(".")
        assert parts[0] in {"host", "parent"}, path
        if parts[0] == "host":
            assert parts[1] in ids, path


def test_the_values_the_page_states_are_the_lab_files_values():
    """The page's walk-through table pins each reference to the value lab.json holds."""
    page = " ".join(PAGE.read_text().split())
    capable = [e["name"] for e in LAB["elements"] if e["hosts"][0].get("docker_capable")]
    assert capable == ["docker-host"]
    [edge] = _element("edge")["hosts"]
    expected = {
        "EDGE_ADDR": _ip("edge"),
        "EDGE_DATA_ADDR": edge["interfaces"]["eth1"],
        "EDGE_VLAN": str(edge["metadata"]["vlan"]),
        "PARENT_ADDR": _ip("docker-host"),
    }
    for key, ip in expected.items():
        row = re.search(rf"\| `{key}` \|[^\n]*?`{re.escape(ip)}`", PAGE.read_text())
        assert row, (key, ip)
        assert f"{key}={ip}" in page
    assert page.count('"ip": "') == 0  # the page includes lab.json rather than retyping it


# ── the stack as a product ───────────────────────────────────────────────────

[STACK, AGENT] = PRODUCTS
OUTPUT = EXAMPLE / "output"
CUSTOM = EXAMPLE / "pylib" / "deliverable"
SHOWN_ROOT = "/home/you/docker-deliverable"
"""Where the captures show the project root, so they carry no temporary directory."""
SHOWN_STRIP = len(Path(SHOWN_ROOT).parts) - 1
"""``{gcov_prefix_strip}`` for a project at :data:`SHOWN_ROOT` (the default build root)."""
CAPTURES = {
    "install": OUTPUT / "run-install.dry-run.out",
    "cleanup": OUTPUT / "run-cleanup.dry-run.out",
}


def _env_file_keys() -> list[str]:
    """The keys the stack product's env_files give, read by otto's own env-file parser."""
    from otto.docker.deployment import _env_file_pairs

    return [key for name in STACK["env_files"] for key in _env_file_pairs(EXAMPLE / name)]


def _plan_text(output: str, root: Path) -> str:
    """The plan block of an ``otto -n run <verb>`` output, as a capture shows it.

    From the project's line to the line before the dry-run summary; the
    project root shows as :data:`SHOWN_ROOT` and the strip count as the one
    a project there gets.
    """
    lines = output.splitlines()
    start = lines.index("docker-deliverable")
    end = next(i for i, line in enumerate(lines) if line.startswith("dry run: "))
    text = "\n".join(lines[start:end]) + "\n"
    strip = len(root.parts) - 1
    text = text.replace(f"GCOV_PREFIX_STRIP={strip} ", f"GCOV_PREFIX_STRIP={SHOWN_STRIP} ")
    return text.replace(str(root), SHOWN_ROOT)


def _dry_run(root: Path, verb: str) -> str:
    """Run ``otto --lab example_lab -n run <verb>`` in the copied project; return it as shown."""
    with pytest.MonkeyPatch.context() as patch:
        # The console script's entry, as a shell runs it: otto's log lines and
        # its plan reach the capture in the order they were produced, and the
        # log queue is drained before the capture ends.
        result = run_entry(patch, ["--lab", "example_lab", "-n", "run", verb])
    assert result.exit_code == 0, result.output
    return f"$ otto --lab example_lab -n run {verb}\n{_plan_text(result.output, root)}"


def _copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of the example as ``OTTOPATH``'s only project, with the captures' environment."""
    root = copy_project(EXAMPLE, "docker-deliverable", tmp_path, monkeypatch)
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OTTO_XDIR", str(tmp_path / "xdir"))
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "me")
    monkeypatch.setenv("NO_COLOR", "1")
    return root


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return _copy(tmp_path, monkeypatch)


def _forget_example_package() -> None:
    """Drop the customization's package from ``sys.modules``, so no other test sees it."""
    for name in [n for n in sys.modules if n.split(".")[0] == "deliverable"]:
        sys.modules.pop(name)


def test_the_stack_product_names_the_use_case_and_a_docker_capable_host():
    assert STACK["kind"] == "docker_compose"
    assert STACK["use_case"] == USE_CASE["name"]
    capable = [e["name"] for e in LAB["elements"] if e["hosts"][0].get("docker_capable")]
    assert STACK["match"] == {"id": capable[0]}
    assert _env_file_keys() == ["LOG_LEVEL"]


def test_the_stack_entry_builds_a_docker_compose_product():
    from otto.bootstrap import _register_compose_kind as register_compose_kind
    from otto.docker import DockerComposeProduct
    from otto.host.product import PRODUCT_KIND_BUILDER

    register_compose_kind()
    check = declared_check(
        EXAMPLE, load_toml_settings((EXAMPLE / ".otto" / "settings.toml").read_text())
    )
    assert check is not None
    [entry, _agent] = check.read("products")
    entry = dataclasses.replace(entry, match={})  # built for any host, not matched to one
    (built,) = PRODUCT_KIND_BUILDER.build([entry], object())  # ty: ignore[invalid-argument-type]
    assert type(built) is DockerComposeProduct
    assert built.use_case == "deliverable"
    assert built.build is True
    assert built.env_files == (EXAMPLE / "docker" / "api" / "deliverable.env",)


def test_the_agent_lives_in_the_stacks_container_with_its_cov_dir_in_the_mount():
    """The agent's host is the api service's container, and its cov_dir is under a mount."""
    service = yaml.safe_load((EXAMPLE / COMPOSE["path"]).read_text())["services"]["api"]
    targets = [v.split(":")[1] for v in service["volumes"]]
    assert AGENT["kind"] == "shell"
    assert AGENT["match"] == {"id": rf"{STACK['match']['id']}\.{USE_CASE['name']}\.api"}
    assert any(Path(AGENT["cov_dir"]).is_relative_to(t) for t in targets)
    assert SETTINGS["coverage"]["hosts"] == AGENT["match"]["id"]


@pytest.mark.parametrize("verb", sorted(CAPTURES))
def test_the_run_dry_run_prints_what_the_page_shows(project: Path, verb: str):
    assert _dry_run(project, verb) == CAPTURES[verb].read_text()


def test_install_brings_the_stack_up_first_and_cleanup_takes_it_down_last(project: Path):
    install = _dry_run(project, "install")
    assert install.index("docker build") < install.index(" up -d ") < install.index("PUT ")
    cleanup = _dry_run(project, "cleanup")
    assert cleanup.index("rm -f /opt/deliverable/agent") < cleanup.index(" down ")


# ── the class = customization ────────────────────────────────────────────────


def _customized_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of the example that declares the customization in place of its products.

    The settings are scaffolded by ``make_project`` from the example's own, with
    ``libs`` naming ``pylib`` so the class imports, and the fragment is the
    copy's ``.otto/products.jsonnet``.
    """
    root = _copy(tmp_path, monkeypatch)
    shutil.rmtree(root / ".otto")
    text = (EXAMPLE / ".otto" / "settings.toml").read_text()
    body = text[text.index('version = "0.1.0"\n') + len('version = "0.1.0"\n') :]
    extra = 'libs = ["pylib"]\n' + body
    fragment = (CUSTOM / "custom_compose.jsonnet").read_text()
    return make_project(
        root,
        name="docker-deliverable",
        version="0.1.0",
        extra=extra,
        files={".otto/products.jsonnet": fragment},
    )


def _customized_dry_run(root: Path) -> str:
    try:
        return "\n".join(_dry_run(root, verb) for verb in ("install", "uninstall"))
    finally:
        _forget_example_package()


def test_the_class_entry_builds_the_subclass(monkeypatch: pytest.MonkeyPatch):
    from otto.bootstrap import _register_compose_kind as register_compose_kind
    from otto.docker import DockerComposeProduct
    from otto.host.product import PRODUCT_KIND_BUILDER

    register_compose_kind()
    fragment = CUSTOM / "custom_compose.jsonnet"
    (entry,) = entries_from_objects(
        list_objects(fragment),
        seam="products",
        owner="docker-deliverable",
        root=EXAMPLE,
        origin=fragment,
    )
    entry = dataclasses.replace(entry, match={})  # built for any host, not matched to one
    monkeypatch.syspath_prepend(str(EXAMPLE / "pylib"))
    try:
        (built,) = PRODUCT_KIND_BUILDER.build([entry], object())  # ty: ignore[invalid-argument-type]
    finally:
        _forget_example_package()
    assert isinstance(built, DockerComposeProduct)
    assert type(built).__module__ == "deliverable.custom_compose"
    assert type(built).__name__ == "PrunedStack"
    assert built.image == "deliverable-api:latest"  # ty: ignore[unresolved-attribute]


def test_the_class_entrys_dry_run_prints_what_the_page_shows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    want = (CUSTOM / "custom_compose.dry-run.out").read_text()
    assert _customized_dry_run(_customized_copy(tmp_path, monkeypatch)) == want


def test_the_kinds_section_includes_the_customization():
    page = (CHECKOUT_ROOT / "docs" / "configuration" / "declared-products-tools.md").read_text()
    for name in ("custom_compose.jsonnet", "custom_compose.py", "custom_compose.dry-run.out"):
        assert f"../examples/docker-deliverable/pylib/deliverable/{name}" in page, name


def _regenerate(scratch: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Write the captures from the real CLI."""
    for verb, path in CAPTURES.items():
        path.write_text(_dry_run(_copy(scratch / verb, monkeypatch), verb))
    shown = _customized_dry_run(_customized_copy(scratch / "custom", monkeypatch))
    (CUSTOM / "custom_compose.dry-run.out").write_text(shown)


if __name__ == "__main__":
    # After changing the example:
    # uv run python -m tests.unit.docs.test_docker_deliverable_example
    import tempfile

    with tempfile.TemporaryDirectory() as scratch, pytest.MonkeyPatch.context() as mp:
        _regenerate(Path(scratch), mp)
