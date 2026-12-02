"""Composition registers the ``docker_compose`` product kind, so every lab path can build one.

A declared product reaches a host only from a composed project, and the
composition root registers the kind before any project's init module runs:
every path that builds hosts from a lab (the run's lab, the listing and
doctor paths, a repository read directly) finds it. The kind's module is
imported only when an entry names the kind: a lab without one (an ordinary
``class =`` product included) never imports it.
"""

import sys
import textwrap

import pytest

from otto import bootstrap
from tests._fixtures.labdata import write_lab_json
from tests._fixtures.project_scaffold import make_project

_SOURCES = '[[lab.sources]]\nbackend = "json"\npaths = ["lab"]\n'
_KIND_MODULE = "otto.docker.compose_kind"

_COMPOSE = '[[products]]\nname = "stack"\nkind = "docker_compose"\nuse_case = "integration"\n'
_SHELL = (
    '[[products]]\nname = "tool"\nkind = "shell"\nartifact = "bin/tool"\n'
    'install = "true"\nuninstall = "true"\ncheck = "true"\n'
)
_CLASS = (
    '[[products]]\nname = "fw"\nclass = "tests._fixtures.class_products:EmptyShell"\n'
    'artifact = "bin/fw"\ninstall = "true"\nuninstall = "true"\ncheck = "true"\n'
)
_OWN_KIND = """
    from otto.host.product import register_product_kind


    def own_kind(entry, host):
        raise AssertionError("never built here")


    register_product_kind("docker_compose", own_kind)
"""


@pytest.fixture(autouse=True)
def _nothing_composed_and_no_kind():
    """Start from no composition and no ``docker_compose`` registration.

    The root conftest's ``_isolate_registries`` restores every registry after
    each test; the precondition is established here all the same.
    """
    from otto.host.product import PRODUCT_KINDS

    bootstrap.invalidate()
    if "docker_compose" in PRODUCT_KINDS:
        PRODUCT_KINDS.unregister(name="docker_compose")
    yield
    bootstrap.invalidate()


def _composed(tmp_path, monkeypatch, products: str, *, init: "str | None" = None):
    """Compose one real project declaring *products* over a one-host lab; return its projects."""
    extra = f'[project]\nlab_patterns = [".*"]\n\n{_SOURCES}\n{products}'
    files = {}
    if init is not None:
        extra = f'init = ["own_compose_kind"]\nlibs = ["pylib"]\n{extra}'
        files["pylib/own_compose_kind.py"] = textwrap.dedent(init)
    root = make_project(tmp_path / "r1", name="r1", extra=extra, files=files)
    write_lab_json(
        root / "lab" / "lab.json",
        [
            {
                "ip": "10.0.0.1",
                "element": "alt1",
                "creds": [{"login": "u", "password": "p"}],
                "resources": ["alt1"],
                "labs": ["merged"],
            }
        ],
    )
    monkeypatch.setenv("OTTOPATH", str(root))
    result = bootstrap.bootstrap()
    assert not result.errors, result.errors
    return result.projects


def _through_the_run(projects):
    from otto.session.lab import load_lab_and_view

    return load_lab_and_view(projects, labs=["merged"]).lab


def _through_the_repository(projects):
    """What the conformance kit and a library caller do: the source's own ``load_lab``."""
    from otto.labs.sources import build_lab_sources

    return build_lab_sources(projects=projects).load_lab("merged")


def _through_a_view(projects):
    """What the lab listing and doctor paths do: ``load_lab_through`` an inventory view."""
    from otto.inventory.config import build_inventory_view
    from otto.labs import load_lab_through
    from otto.labs.sources import build_lab_sources

    return load_lab_through(
        repository=build_lab_sources(projects=projects),
        name="merged",
        view=build_inventory_view(projects=projects),
    )


_ENTRIES = [_through_the_run, _through_the_repository, _through_a_view]


@pytest.fixture
def _kind_module_unloaded(monkeypatch):
    import otto.docker

    monkeypatch.delitem(sys.modules, _KIND_MODULE, raising=False)
    monkeypatch.delattr(otto.docker, "compose_kind", raising=False)


@pytest.mark.usefixtures("_kind_module_unloaded")
@pytest.mark.parametrize("load", _ENTRIES, ids=lambda f: f.__name__.removeprefix("_through_"))
def test_every_lab_path_builds_a_compose_product(tmp_path, monkeypatch, load):
    lab = load(_composed(tmp_path, monkeypatch, _COMPOSE))
    (product,) = lab.hosts["alt1"].products
    assert type(product).__name__ == "DockerComposeProduct"
    assert type(product).__module__ == _KIND_MODULE
    assert product.use_case == "integration"


@pytest.mark.usefixtures("_kind_module_unloaded")
@pytest.mark.parametrize("load", _ENTRIES, ids=lambda f: f.__name__.removeprefix("_through_"))
@pytest.mark.parametrize("products", ["", _SHELL, _CLASS], ids=["none", "shell", "class"])
def test_a_lab_without_one_never_imports_the_kind(tmp_path, monkeypatch, load, products):
    load(_composed(tmp_path, monkeypatch, products))
    assert _KIND_MODULE not in sys.modules


def test_composition_registers_the_kind_before_any_init_module(tmp_path, monkeypatch):
    from otto.host.product import PRODUCT_KINDS

    _composed(tmp_path, monkeypatch, "")
    assert "docker_compose" in PRODUCT_KINDS


def test_a_projects_own_docker_compose_kind_replaces_otto_s(tmp_path, monkeypatch, caplog):
    """otto's entry yields: a project's plain registration of the name wins, with a warning."""
    from otto.host.product import PRODUCT_KINDS

    _composed(tmp_path, monkeypatch, "", init=_OWN_KIND)
    factory = dict(PRODUCT_KINDS.raw_items())["docker_compose"].factory
    assert getattr(factory, "__name__", "") == "own_kind"


def test_composing_again_keeps_a_projects_own_kind(tmp_path, monkeypatch):
    from otto.host.product import PRODUCT_KINDS

    _composed(tmp_path, monkeypatch, "", init=_OWN_KIND)
    own = dict(PRODUCT_KINDS.raw_items())["docker_compose"]
    bootstrap.invalidate()
    bootstrap.bootstrap()
    assert dict(PRODUCT_KINDS.raw_items())["docker_compose"] is own
