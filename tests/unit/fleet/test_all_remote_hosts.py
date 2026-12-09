"""``all_remote_hosts()``: the fleet walk typed ``RemoteHost``, beside ``all_hosts()`` (#1869).

The walk decides nothing about selection itself: it forwards the walk options
to :meth:`OttoContext.all_hosts` (the one place selection is decided) and
narrows what comes back to :class:`~otto.host.remote_host.RemoteHost`. These
tests drive both walks with the same input and compare, and pin the one new
case the narrowing adds: an ``allow_empty=False`` selection that only the
narrowing emptied.
"""

import inspect
import re

import pytest

import otto
import otto.lab
from otto import fleet
from otto.config.scope import EmptySelectionError
from otto.context import OttoContext
from otto.host.options import SshOptions
from otto.host.remote_host import RemoteHost
from otto.run_context import WALK_SELECTION, ProjectContextView
from tests._fixtures.fleet import _lab, _project, add_builtin_local, install_scoped_context


def _container(parent, service):
    from otto.host.docker_host import DockerContainerHost

    host = DockerContainerHost(
        parent=parent,
        container_id=f"cid-{service}",
        project="r1",
        service=service,
        compose_project="otto-r1",
    )
    host.source_lab = parent.source_lab
    return host


def _owned_by(owner):
    from types import SimpleNamespace

    return SimpleNamespace(name="item", owner=owner)


@pytest.fixture
def ctx(tmp_path):
    """h1, h2 (lab a), h3 (lab b), the built-in runner, and two containers on h1.

    ``r1`` declares every host of lab ``a`` and owns a product on ``h1.r1.api``,
    so ``r1``'s own walk reaches that container without ``include_containers``.
    """
    lab = _lab(("h1", "a"), ("h2", "a"), ("h3", "b"))
    add_builtin_local(lab)
    context = install_scoped_context(lab, [_project(tmp_path, "r1", labs=["a", "b"])])
    owned = _container(lab.hosts["h1"], "api")
    owned.products = [_owned_by("r1")]
    lab.add_host(owned)
    lab.add_host(_container(lab.hosts["h1"], "db"))
    return context


def _ids(hosts):
    return [h.id for h in hosts]


# ── same input, same hosts ────────────────────────────────────────────────────


_SELECTIONS = [
    {},
    {"pattern": re.compile(r"h(1|3)")},
    {"filter": lambda h: h.id != "h2"},
    {"pattern": re.compile(r"h.*"), "filter": lambda h: h.id != "h1"},
    {"allow_empty": False},
    {"pattern": re.compile(r"h2"), "allow_empty": False},
]


@pytest.mark.parametrize("selection", _SELECTIONS)
def test_same_input_yields_the_same_hosts_as_all_hosts(ctx, selection):
    """The default fleet is already all RemoteHost, so the two walks agree host for host."""
    assert _ids(fleet.all_remote_hosts(**selection)) == _ids(fleet.all_hosts(**selection))
    assert _ids(ctx.all_remote_hosts(**selection)) == _ids(ctx.all_hosts(**selection))


def test_every_yielded_host_is_a_remote_host(ctx):
    walked = list(fleet.all_remote_hosts())
    assert _ids(walked) == ["h1", "h2", "h3"]
    assert all(isinstance(h, RemoteHost) for h in walked)


def test_overrides_reach_the_yielded_hosts_as_in_all_hosts(ctx):
    override = SshOptions(port=2222)
    walked = list(fleet.all_remote_hosts(ssh_options=override))
    assert _ids(walked) == ["h1", "h2", "h3"]
    assert all(h.ssh_options is override for h in walked)


def test_a_project_walk_drops_the_containers_it_owns_something_on(ctx):
    """A project's own walk admits its containers (#676); they are not RemoteHosts."""
    view = ctx.for_project(name="r1")
    assert _ids(view.all_hosts()) == ["h1", "h2", "h3", "h1.r1.api"]
    assert _ids(view.all_remote_hosts()) == ["h1", "h2", "h3"]


def test_the_filter_sees_only_remote_hosts(ctx):
    seen: list[object] = []

    def record(host) -> bool:
        seen.append(host)
        return True

    list(ctx.for_project(name="r1").all_remote_hosts(filter=record))
    assert _ids(seen) == ["h1", "h2", "h3"]


# ── allow_empty=False ─────────────────────────────────────────────────────────


def test_a_pattern_matching_nothing_refuses_as_all_hosts_does(ctx):
    with pytest.raises(EmptySelectionError) as remote:
        list(fleet.all_remote_hosts(pattern=re.compile("nope"), allow_empty=False))
    with pytest.raises(EmptySelectionError) as plain:
        list(fleet.all_hosts(pattern=re.compile("nope"), allow_empty=False))
    assert str(remote.value) == str(plain.value)
    assert remote.value.narrowed_to is None


def test_a_filter_rejecting_every_remote_host_is_named(ctx):
    def nothing(host) -> bool:
        return False

    with pytest.raises(EmptySelectionError) as caught:
        list(fleet.all_remote_hosts(filter=nothing, allow_empty=False))
    assert caught.value.rejected_by is nothing
    assert caught.value.matched_size == 3
    assert "'nothing'" in str(caught.value)


@pytest.mark.parametrize("pattern", [r"h1\.r1\..*", "local"])
def test_a_pattern_matching_only_non_remote_hosts_names_the_narrowing(ctx, pattern):
    """Containers and the runner are not RemoteHosts: no flag would admit them here."""
    with pytest.raises(EmptySelectionError) as caught:
        list(fleet.all_remote_hosts(pattern=re.compile(pattern), allow_empty=False))
    error = caught.value
    assert error.narrowed_to == "RemoteHost"
    assert error.rejected_by is None
    assert error.excluded_by == []
    assert "none of them\nis a RemoteHost" in str(error)
    assert "include_containers=True" in str(error)  # the all_hosts() remedy


def test_a_project_walk_holding_only_its_containers_names_the_narrowing(ctx):
    view = ctx.for_project(name="r1")
    with pytest.raises(EmptySelectionError) as caught:
        list(view.all_remote_hosts(pattern=re.compile(r"h1\.r1\.api"), allow_empty=False))
    assert caught.value.narrowed_to == "RemoteHost"
    assert caught.value.matched_size == 1


def test_allow_empty_true_yields_nothing_quietly(ctx):
    assert _ids(fleet.all_remote_hosts(pattern=re.compile("local"))) == []


# ── the existing walks are untouched, and the new one is exposed ──────────────


def test_the_new_walk_takes_the_selection_options_all_hosts_takes_bar_the_flags():
    """It forwards WALK_SELECTION minus the two flags that only admit non-remote hosts."""
    reference = inspect.signature(OttoContext.all_hosts).parameters
    wanted = [o for o in WALK_SELECTION if o not in ("include_containers", "include_local")]
    walks = (
        fleet.all_remote_hosts,
        OttoContext.all_remote_hosts,
        ProjectContextView.all_remote_hosts,
    )
    for walk in walks:
        params = inspect.signature(walk).parameters
        assert "include_containers" not in params
        assert "include_local" not in params
        for option in wanted:
            assert params[option].kind is inspect.Parameter.KEYWORD_ONLY
            assert params[option].default == reference[option].default


def test_exposed_wherever_all_hosts_is_public():
    assert otto.all_remote_hosts is fleet.all_remote_hosts
    assert otto.lab.all_remote_hosts is fleet.all_remote_hosts
    assert "all_remote_hosts" in otto.__all__
    assert "all_remote_hosts" in otto.lab.__all__
