"""A lab that declares a ``docker_compose`` product: what its load refuses and registers.

The placeholder walk (:func:`~otto.docker.compose.register_declared_container_hosts`)
checks every such product before anything else it decides, so a bad
declaration is refused at load, naming the product and its host, even in a
lab whose default-parent rule refuses. The product's own host gets the
use-case's placeholders whether or not it is the default parent.
"""

import pytest

from otto.docker.compose import register_declared_container_hosts
from otto.docker.compose_kind import DockerComposeProduct
from otto.docker.resolve import UseCaseResolutionError
from otto.host.docker_host import DockerContainerHost

from .deploy_doubles import _compose_file, _host, _lab, _project
from .test_resolve_select import _frag


@pytest.fixture(autouse=True)
def _suffix(monkeypatch):
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")


def _frag_core(tmp_path, name, use_case):
    """Project *name* declaring use-case *use_case* over one compose (service ``api``)."""
    compose = _compose_file(tmp_path, f"core-{name}")
    return _project(name, _frag(use_case, composes=(compose.name,)), composes=[compose])


def _product(name="stack", use_case="web", owner="a", **kw):
    product = DockerComposeProduct(name=name, use_case=use_case, **kw)
    product.owner = owner  # what lab ingest stamps from the registering project
    return product


def _tied_lab(*, products_on_h2=()):
    """Two docker-capable hosts at one priority: the default-parent rule refuses."""
    h1 = _host("h1", "10.0.0.1")
    h2 = _host("h2", "10.0.0.2")
    h2.products = list(products_on_h2)
    return _lab(h1, h2)


def _containers(lab):
    return {hid for hid, h in lab.hosts.items() if isinstance(h, DockerContainerHost)}


def test_the_product_host_gets_placeholders_where_the_default_rule_refuses(tmp_path):
    lab = _tied_lab(products_on_h2=[_product()])
    count = register_declared_container_hosts(lab, [_frag_core(tmp_path, "a", "web")])
    assert _containers(lab) == {"h2.web.api"}
    assert count == 1


def test_the_product_host_gets_placeholders_beside_the_default_parent(tmp_path):
    h1 = _host("h1", "10.0.0.1")
    h1.docker_priority = 5
    h2 = _host("h2", "10.0.0.2")
    h2.products = [_product()]
    lab = _lab(h1, h2)
    register_declared_container_hosts(lab, [_frag_core(tmp_path, "a", "web")])
    assert _containers(lab) == {"h1.web.api", "h2.web.api"}


def test_only_the_named_use_case_is_registered_under_the_product_host(tmp_path):
    a = _project(
        "a",
        _frag("web", composes=("core",)),
        _frag("other", composes=("core",)),
        composes=[_compose_file(tmp_path, "core")],
    )
    lab = _tied_lab(products_on_h2=[_product()])
    register_declared_container_hosts(lab, [a])
    assert _containers(lab) == {"h2.web.api"}


def test_every_participating_project_contributes_to_the_product_host(tmp_path):
    a = _frag_core(tmp_path, "a", "web")
    b = _project(
        "b",
        _frag("web", composes=("db",)),
        composes=[_compose_file(tmp_path, "db", services=("db",))],
    )
    lab = _tied_lab(products_on_h2=[_product()])
    register_declared_container_hosts(lab, [a, b])
    assert _containers(lab) == {"h2.web.api", "h2.web.db"}


def test_a_missing_env_file_is_refused(tmp_path):
    missing = tmp_path / "nope.env"
    lab = _tied_lab(products_on_h2=[_product(env_files=(missing,))])
    with pytest.raises(
        UseCaseResolutionError,
        match=r"'stack'.*'h2'.*nope\.env.*create it, or remove it from the product's env_files",
    ):
        register_declared_container_hosts(lab, [_frag_core(tmp_path, "a", "web")])


def test_an_env_file_on_disk_is_accepted(tmp_path):
    present = tmp_path / "ok.env"
    present.write_text("A=1\n")
    lab = _tied_lab(products_on_h2=[_product(env_files=(present,))])
    register_declared_container_hosts(lab, [_frag_core(tmp_path, "a", "web")])
    assert _containers(lab) == {"h2.web.api"}


def test_an_undeclared_use_case_is_refused_naming_the_declared_ones(tmp_path):
    lab = _tied_lab(products_on_h2=[_product(use_case="nope")])
    with pytest.raises(UseCaseResolutionError, match=r"'stack'.*'h2'.*'nope'.*\['web'\]"):
        register_declared_container_hosts(lab, [_frag_core(tmp_path, "a", "web")])


def test_a_use_case_its_owning_project_declares_no_fragment_of_is_refused(tmp_path):
    a = _frag_core(tmp_path, "a", "web")
    b = _frag_core(tmp_path, "b", "other")
    lab = _tied_lab(products_on_h2=[_product(owner="b")])
    with pytest.raises(UseCaseResolutionError, match=r"'stack'.*'h2'.*project 'b'"):
        register_declared_container_hosts(lab, [a, b])


def test_a_host_that_is_not_docker_capable_is_refused(tmp_path):
    h1 = _host("h1", "10.0.0.1")
    h3 = _host("h3", "10.0.0.3")
    h3.docker_capable = False
    h3.products = [_product()]
    lab = _lab(h1, h3)
    with pytest.raises(
        UseCaseResolutionError, match=r"'stack'.*'h3'.*docker.*set docker_capable on the host"
    ):
        register_declared_container_hosts(lab, [_frag_core(tmp_path, "a", "web")])


def test_two_products_naming_one_use_case_on_a_host_are_refused_across_projects(tmp_path):
    a = _frag_core(tmp_path, "a", "web")
    b = _frag_core(tmp_path, "b", "web")
    lab = _tied_lab(
        products_on_h2=[_product(name="one", owner="a"), _product(name="two", owner="b")]
    )
    with pytest.raises(UseCaseResolutionError, match=r"'one'.*'two'.*'h2'|'two'.*'one'.*'h2'"):
        register_declared_container_hosts(lab, [a, b])


def test_the_same_use_case_on_two_hosts_is_not_a_clash(tmp_path):
    h1 = _host("h1", "10.0.0.1")
    h1.products = [_product(name="one")]
    h2 = _host("h2", "10.0.0.2")
    h2.products = [_product(name="two")]
    lab = _lab(h1, h2)
    register_declared_container_hosts(lab, [_frag_core(tmp_path, "a", "web")])
    assert _containers(lab) == {"h1.web.api", "h2.web.api"}


def test_a_lab_with_no_compose_product_registers_what_it_did_before(tmp_path):
    """No ``docker_compose`` product: only the default parent's placeholders."""
    h1 = _host("h1", "10.0.0.1")
    h1.docker_priority = 5
    h2 = _host("h2", "10.0.0.2")
    lab = _lab(h1, h2)
    assert register_declared_container_hosts(lab, [_frag_core(tmp_path, "a", "web")]) == 1
    assert _containers(lab) == {"h1.web.api"}
    tied = _tied_lab()
    assert register_declared_container_hosts(tied, [_frag_core(tmp_path, "a", "web")]) == 0
    assert _containers(tied) == set()
