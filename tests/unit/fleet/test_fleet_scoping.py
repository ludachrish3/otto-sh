"""The ambient project universe in both fleet surfaces (spec §6, D6, §10 row 5).

Fleet walks stopped iterating "every host in the loaded lab" and started
iterating "every host some project declared an interest in". These tests count
CONTACTS — the set a walk actually reaches, asserted with ``==`` — rather than
inspecting results, because the failure this design exists to prevent is a walk
that is quietly too WIDE, and a wrongly-widened walk succeeds on every host it
should never have touched.

Real ``Project`` objects (parsed from a real ``settings.toml``) and real hosts
(built by the factory, which is what stamps ``source_lab``) throughout: the
scoping chain reads what settings parsing and lab loading produced, so a stub of
either would pin the stub's shape instead of the chain's.
"""

import logging
import re

import pytest

from otto.bootstrap import ProjectScopeError
from otto.config.scope import EmptySelectionError, scopes_of
from otto.context import OttoContext
from otto.labs.loader import Lab
from tests._fixtures.fleet import (
    _host,
    _lab,
    _project,
    add_builtin_local,
    install_scoped_context,
    scope_workspace,
)


@pytest.fixture
def scoped_context():
    """Build and install an ``OttoContext`` whose scopes resolve over given projects.

    A thin wrapper over :func:`tests._fixtures.fleet.install_scoped_context`,
    which is where the construction lives now that the reservation gate needs
    the same one — see that function for why installation is not undone.
    """

    def _install(lab, projects, *, exclude_projects=()):
        return install_scoped_context(lab, projects, exclude_projects=exclude_projects)

    return _install


async def _contacted(ctx, **kwargs):
    """Ids a ``do_for_all_hosts`` walk actually reached, in walk order."""
    seen: list[str] = []

    async def _touch(host):
        seen.append(host.id)
        return host.id

    await ctx.do_for_all_hosts(_touch, **kwargs)
    return seen


# ── the base set ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_walk_contacts_exactly_the_universe(tmp_path, scoped_context):
    """Three hosts across two labs; one project declares one of them — the walk hits it alone."""
    lab = _lab(("h1", "a"), ("h2", "a"), ("h3", "b"))
    project = _project(tmp_path, "r1", labs=["a"], hosts=["h1"])
    ctx = scoped_context(lab, [project])

    assert await _contacted(ctx) == ["h1"]


@pytest.mark.asyncio
async def test_no_declarations_means_whole_lab(tmp_path, scoped_context):
    """The §6 fallback: no project declares ``[project]`` → every host, exactly as before."""
    lab = _lab(("h1", "a"), ("h2", "a"), ("h3", "b"))
    project = _project(tmp_path, "r1")
    ctx = scoped_context(lab, [project])

    assert not scopes_of(ctx)["r1"].declared
    assert sorted(await _contacted(ctx)) == ["h1", "h2", "h3"]


@pytest.mark.asyncio
async def test_a_visible_undeclared_project_demands_nothing_new_from_hosts(
    tmp_path, scoped_context
):
    """Zero declarations must not read ``source_lab`` — only a declaration raises the bar.

    Projects are routinely VISIBLE to tests and library code without declaring a
    ``[project]`` table: the integration tree's session fixture leaves
    ``OTTOPATH`` pointing at ``tests/project1`` for the rest of its worker,
    so any later fleet walk resolves scopes over real, undeclared projects. Before
    this feature no fleet walk read any host attribute beyond ``id``; a lab of
    pre-scoping host objects (or protocol-thin test doubles) must keep walking
    exactly as it did. The host below deliberately lacks ``source_lab`` — a
    ``resolve_scopes`` that evaluates ``host.source_lab`` for an UNDECLARED
    project crashes here with AttributeError, which is how this regression
    surfaced (make coverage, integration-primed worker, two victims in
    ``test_context.py``).
    """

    class _PreScopingHost:
        """A host as the world looked before [project] existed: id and a verb."""

        def __init__(self, host_id):
            self.id = host_id
            self.contacted = []

        async def poke(self):
            self.contacted.append(self.id)

    lab = Lab(name="a")
    bare = _PreScopingHost("h1")
    lab.hosts["h1"] = bare
    ctx = scoped_context(lab, [_project(tmp_path, "r1")])

    assert not scopes_of(ctx)["r1"].declared
    assert scopes_of(ctx)["r1"].universe == frozenset({"h1"})

    async def _verb(host):
        await host.poke()

    await ctx.do_for_all_hosts(_verb)
    assert bare.contacted == ["h1"]


@pytest.mark.asyncio
async def test_union_for_plain_context(tmp_path, scoped_context):
    """Two projects with disjoint universes — the plain context walks their union (D7).

    ``h3`` is in neither universe, so the assertion cannot pass by accident on a
    walk that simply stopped filtering.
    """
    lab = _lab(("h1", "a"), ("h2", "a"), ("h3", "a"))
    projects = [
        _project(tmp_path, "r1", labs=["a"], hosts=["h1"]),
        _project(tmp_path, "r2", labs=["a"], hosts=["h2"]),
    ]
    ctx = scoped_context(lab, projects)

    assert sorted(await _contacted(ctx)) == ["h1", "h2"]


@pytest.mark.asyncio
async def test_undeclared_project_alongside_a_declaring_one_does_not_widen_the_fleet(
    tmp_path, scoped_context
):
    """The fallback is "NO project declares", not "some project did not".

    An undeclared project scopes nothing out for ITSELF (``project_targets(None, …)``
    is True for every host), so a union that folded its verdict in would
    silently restore the whole lab the moment a product-less project shared a run.
    """
    lab = _lab(("h1", "a"), ("h2", "a"))
    projects = [_project(tmp_path, "r1", labs=["a"], hosts=["h1"]), _project(tmp_path, "r2")]
    ctx = scoped_context(lab, projects)

    assert await _contacted(ctx) == ["h1"]


@pytest.mark.asyncio
async def test_owner_scopes_the_walk_to_that_projects_universe(tmp_path, scoped_context):
    """``_scope_owner`` picks ONE project's universe out of the union.

    The seam the project-scoped context view (spec §7) is built on: which host set
    a walk gets comes from which OBJECT the call goes through, so this is the
    only place the owner is spelled as an argument.
    """
    lab = _lab(("h1", "a"), ("h2", "a"))
    projects = [
        _project(tmp_path, "r1", labs=["a"], hosts=["h1"]),
        _project(tmp_path, "r2", labs=["a"], hosts=["h2"]),
    ]
    ctx = scoped_context(lab, projects)

    assert await _contacted(ctx, _scope_owner="r1") == ["h1"]
    assert await _contacted(ctx, _scope_owner="r2") == ["h2"]


@pytest.mark.asyncio
async def test_lab_axis_bounds_the_universe_too(tmp_path, scoped_context):
    """Two labs, both hosts admitted on the host axis — ``lab_patterns`` separates them."""
    lab = _lab(("gw-1", "a"), ("gw-2", "b"))
    project = _project(tmp_path, "r1", labs=["a"], hosts=[".*"])
    ctx = scoped_context(lab, [project])

    assert await _contacted(ctx) == ["gw-1"]


# ── pattern= is a fullmatch WITHIN the base set (D6) ──────────────────────────


def test_pattern_is_fullmatch_not_search(tmp_path, scoped_context):
    """``h`` no longer selects ``h1``; ``h.*`` does. The deliberate break (§9)."""
    lab = _lab(("h1", "a"), ("h2", "a"))
    ctx = scoped_context(lab, [_project(tmp_path, "r1")])

    with pytest.raises(EmptySelectionError):
        list(ctx.all_hosts(pattern=re.compile("h"), allow_empty=False))
    assert sorted(h.id for h in ctx.all_hosts(pattern=re.compile("h.*"))) == ["h1", "h2"]


def test_pattern_selects_within_the_universe_never_beyond_it(tmp_path, scoped_context):
    """A pattern picks a SUBSET of the universe — never a superset (§1).

    ``h.*`` fullmatches both hosts; only the declared one is contacted, so this
    reds for a surface that applies the pattern to the lab instead.
    """
    lab = _lab(("h1", "a"), ("h2", "a"))
    project = _project(tmp_path, "r1", labs=["a"], hosts=["h1"])
    ctx = scoped_context(lab, [project])

    assert [h.id for h in ctx.all_hosts(pattern=re.compile("h.*"))] == ["h1"]


def test_zero_match_error_names_pattern_and_hint(tmp_path, scoped_context):
    """The D6 guard's message: the pattern, the base-set size, and the ``.*`` hint."""
    lab = _lab(("h1", "a"), ("h2", "a"))
    ctx = scoped_context(lab, [_project(tmp_path, "r1")])

    with pytest.raises(EmptySelectionError, match=r"h\b.*\.\*") as excinfo:
        list(ctx.all_hosts(pattern=re.compile("h"), allow_empty=False))
    message = str(excinfo.value)
    assert "'h'" in message
    assert "'h.*'" in message  # the actionable hint, not just the word "wildcard"
    assert "2" in message  # the base-set size the pattern was matched against


@pytest.mark.asyncio
async def test_zero_match_guard_fires_on_do_for_all_hosts_too(tmp_path, scoped_context):
    """The dispatch surface must not be the quiet one — it walks through ``all_hosts``."""
    lab = _lab(("h1", "a"), ("h2", "a"))
    ctx = scoped_context(lab, [_project(tmp_path, "r1")])

    with pytest.raises(EmptySelectionError):
        await _contacted(ctx, pattern=re.compile("h"), allow_empty=False)


def test_no_pattern_never_raises_on_an_empty_lab(scoped_context):
    """No pattern, no selection — an empty walk fails only when something SELECTED."""
    ctx = scoped_context(Lab(name="empty"), [])

    assert list(ctx.all_hosts()) == []


def test_a_pattern_over_an_empty_lab_does_not_blame_the_pattern(scoped_context):
    """An empty BASE SET is not a bad selection, and must not be reported as one.

    Nothing declared here, so the fleet is the lab and the lab is empty — the
    long-standing "no hosts, no walk" behavior every lab-less CLI path relies
    on to reach its own validation. Blaming the regex would send the reader to
    rewrite a pattern that was never the problem.
    """
    ctx = scoped_context(Lab(name="empty"), [])

    assert list(ctx.all_hosts(pattern=re.compile(".*"))) == []


# ── §10 row 5: an empty effective fleet is loud ───────────────────────────────


def test_empty_base_set_with_a_declaring_project_raises(tmp_path, scoped_context):
    """Every contributing project excluded → the D3 error, not a silent no-op walk."""
    lab = _lab(("h1", "a"), ("h2", "a"))
    project = _project(tmp_path, "r1", labs=["some-other-lab"], hosts=[".*"])
    ctx = scoped_context(lab, [project])

    with pytest.raises(ProjectScopeError) as excinfo:
        list(ctx.all_hosts())
    message = str(excinfo.value)
    assert "r1" in message
    assert "loaded labs" in message


@pytest.mark.parametrize("allow_empty", [True, False])
def test_a_scope_admitting_nothing_raises_whatever_allow_empty_says(
    tmp_path, scoped_context, allow_empty
):
    """``allow_empty`` is about a SELECTION; an empty ``[project]`` scope always refuses."""
    lab = _lab(("h1", "a"))
    project = _project(tmp_path, "r1", labs=["some-other-lab"], hosts=[".*"])
    ctx = scoped_context(lab, [project])

    with pytest.raises(ProjectScopeError):
        list(ctx.all_hosts(allow_empty=allow_empty))
    with pytest.raises(ProjectScopeError):
        list(ctx.all_hosts(pattern=re.compile("h.*"), allow_empty=allow_empty))


def test_owner_bound_empty_walk_blames_the_owner_not_the_fleet(tmp_path, scoped_context):
    """One project's empty fleet is reported as ONE project's, with its own file to edit.

    The union here is healthy — ``r1`` walks ``h1`` fine — so the fleet-shaped
    "every fleet walk would be empty" would be a false statement that also
    lists ``r1`` as a suspect and points at ``r1``'s settings.toml. The reader
    of an ``r2``-bound walk must be sent to ``r2``.
    """
    lab = _lab(("h1", "a"), ("h2", "a"))
    project1 = _project(tmp_path, "r1", labs=["a"], hosts=["h1"])
    project2 = _project(tmp_path, "r2", labs=["a"], hosts=["nothing-here"])
    ctx = scoped_context(lab, [project1, project2])

    with pytest.raises(ProjectScopeError) as excinfo:
        list(ctx.all_hosts(_scope_owner="r2"))
    message = str(excinfo.value)
    assert "r2" in message
    assert "nothing-here" in message  # r2's OWN host_patterns
    # Whitespace-normalized: the template line-wraps mid-phrase, so a raw
    # substring check can never fire (review nit — a guard that cannot fail).
    assert "every fleet walk would be empty" not in " ".join(message.split())
    assert "project 'r1'" not in message
    assert str(project1.root) not in message  # not the file to edit
    assert excinfo.value.root == str(project2.root)


def test_owner_bound_walk_with_no_applicable_lab_gets_the_lab_axis_message(
    tmp_path, scoped_context
):
    """The owner framing keeps D3's two-message split — wrong lab is not wrong hosts.

    Sibling of the test above with the failure moved to the OTHER axis, because
    a single "your scope is empty" message would send this reader to widen
    host_patterns when the lab is what does not match.
    """
    lab = _lab(("h1", "a"))
    projects = [
        _project(tmp_path, "r1", labs=["a"], hosts=[".*"]),
        _project(tmp_path, "r2", labs=["some-other-lab"], hosts=[".*"]),
    ]
    ctx = scoped_context(lab, projects)

    with pytest.raises(ProjectScopeError) as excinfo:
        list(ctx.all_hosts(_scope_owner="r2"))
    message = str(excinfo.value)
    assert "lab_patterns" in message
    assert "some-other-lab" in message
    assert "host_patterns" not in message  # the host axis is not the problem


def test_unknown_owner_refuses_rather_than_widening(tmp_path, scoped_context):
    """A walk bound to a project otto never resolved must not quietly become a lab-wide walk.

    The fallback is right for a KNOWN project that declared nothing (its own
    verdict admits everything); for a name that is not in the resolved set at
    all it converts a caller's typo into the silent widening this whole design
    exists to prevent.
    """
    lab = _lab(("h1", "a"), ("h2", "a"))
    ctx = scoped_context(lab, [_project(tmp_path, "r1", labs=["a"], hosts=["h1"])])

    with pytest.raises(ProjectScopeError) as excinfo:
        list(ctx.all_hosts(_scope_owner="typo"))
    message = str(excinfo.value)
    assert "typo" in message
    assert "r1" in message  # the resolved names, so a typo is diagnosable


@pytest.mark.asyncio
async def test_a_known_owner_that_declared_nothing_still_gets_the_whole_lab(
    tmp_path, scoped_context
):
    """Undeclared is the fallback, even by name — the unknown-owner refusal must not eat it.

    ``r2`` has no ``[project]`` table, so its universe genuinely IS everything;
    refusing it, or narrowing it to ``r1``'s fleet, would both be wrong.
    """
    lab = _lab(("h1", "a"), ("h2", "a"))
    projects = [_project(tmp_path, "r1", labs=["a"], hosts=["h1"]), _project(tmp_path, "r2")]
    ctx = scoped_context(lab, projects)

    assert sorted(await _contacted(ctx, _scope_owner="r2")) == ["h1", "h2"]


def test_an_unresolvable_project_set_refuses_an_owner_bound_walk(monkeypatch):
    """Spec 4 Rule 2: a walk whose projects cannot be read refuses, bound or not."""

    def _boom():
        raise RuntimeError("no bootstrap here")

    monkeypatch.setattr("otto.bootstrap.bootstrap", _boom)
    ctx = OttoContext(lab=_lab(("h1", "a"), ("h2", "a")))
    with pytest.raises(RuntimeError, match="no bootstrap here"):
        list(ctx.all_hosts(_scope_owner="anything"))


# ── -E takes a project's hosts out of play ────────────────────────────────────


@pytest.mark.asyncio
async def test_an_excluded_project_takes_its_hosts_out_of_the_fleet(tmp_path, scoped_context):
    """``-E r2`` drops the hosts only ``r2`` declared, from walks and the in-play set alike."""
    lab = _lab(("h1", "a"), ("h2", "a"))
    projects = [
        _project(tmp_path, "r1", labs=["a"], hosts=["h1"]),
        _project(tmp_path, "r2", labs=["a"], hosts=["h2"]),
    ]
    ctx = scoped_context(lab, projects, exclude_projects=["r2"])

    assert await _contacted(ctx) == ["h1"]
    assert ctx.admissible_ids(require_nonempty=False) == {"h1"}


@pytest.mark.asyncio
async def test_a_host_an_active_project_also_declares_stays_in_play(tmp_path, scoped_context):
    """Exclusion removes ``r2``'s CLAIM, not the host: ``r1`` still wants ``h2``.

    Does not pin the narrowing itself; it guards against OVER-narrowing, i.e.
    an implementation that drops every host an excluded project names.
    """
    lab = _lab(("h1", "a"), ("h2", "a"))
    projects = [
        _project(tmp_path, "r1", labs=["a"], hosts=["h1", "h2"]),
        _project(tmp_path, "r2", labs=["a"], hosts=["h2"]),
    ]
    ctx = scoped_context(lab, projects, exclude_projects=["r2"])

    assert sorted(await _contacted(ctx)) == ["h1", "h2"]


def test_the_exclusion_matches_the_way_active_does(tmp_path, scoped_context):
    """``-E My_Project`` excludes ``my-project``: compared normalized, as ``active`` does."""
    lab = _lab(("h1", "a"), ("h2", "a"))
    projects = [
        _project(tmp_path, "r1", labs=["a"], hosts=["h1"]),
        _project(tmp_path, "my-project", labs=["a"], hosts=["h2"]),
    ]
    ctx = scoped_context(lab, projects, exclude_projects=["My_Project"])

    assert ctx.admissible_ids(require_nonempty=False) == {"h1"}


def test_excluding_every_declaring_project_leaves_nothing_in_play(tmp_path, scoped_context):
    """Never the whole-lab fallback: that is for "nothing declared", not "all switched off".

    Falling back here would WIDEN the run — every host in the lab, and every
    resource on them, demanded because the user asked for less.
    """
    lab = _lab(("h1", "a"), ("h2", "a"))
    projects = [_project(tmp_path, "r1", labs=["a"], hosts=["h1"]), _project(tmp_path, "r2")]
    ctx = scoped_context(lab, projects, exclude_projects=["r1"])

    assert ctx.admissible_ids(require_nonempty=False) == set()


def test_a_walk_emptied_by_exclusion_names_the_switch(tmp_path, scoped_context):
    """The refusal blames ``-E``, not the declarations — widening patterns is the wrong fix."""
    lab = _lab(("h1", "a"))
    project = _project(tmp_path, "r1", labs=["a"], hosts=["h1"])
    ctx = scoped_context(lab, [project], exclude_projects=["r1"])

    with pytest.raises(ProjectScopeError) as excinfo:
        list(ctx.all_hosts())
    message = " ".join(str(excinfo.value).split())
    assert "--exclude-projects" in message
    assert "r1" in message
    assert "host_patterns" not in message


def test_a_lab_inactive_declarer_does_not_take_the_blame_for_an_exclusion(tmp_path, scoped_context):
    """``r2`` applies to another lab and admits nothing here; ``-E r1`` emptied the walk.

    The refusal names the switch and ``r1``. Naming ``r2``'s declaration would
    send the reader to edit a settings.toml that is not the cause.
    """
    lab = _lab(("h1", "a"))
    projects = [
        _project(tmp_path, "r1", labs=["a"], hosts=["h1"]),
        _project(tmp_path, "r2", labs=["some-other-lab"], hosts=[".*"]),
    ]
    ctx = scoped_context(lab, projects, exclude_projects=["r1"])

    with pytest.raises(ProjectScopeError) as excinfo:
        list(ctx.all_hosts())
    message = " ".join(str(excinfo.value).split())
    assert "--exclude-projects" in message
    assert "switched off: r1" in message
    assert "r2" not in message


def test_an_exclusion_that_emptied_nothing_leaves_the_declarations_to_blame(
    tmp_path, scoped_context
):
    """``-E r2`` of a project that admitted no host did not empty the walk: ``r1``'s patterns did.

    The fleet-shaped message lists only the projects still contributing.
    """
    lab = _lab(("h1", "a"))
    projects = [
        _project(tmp_path, "r1", labs=["a"], hosts=["nothing-here"]),
        _project(tmp_path, "r2", labs=["a"], hosts=["nothing-either"]),
    ]
    ctx = scoped_context(lab, projects, exclude_projects=["r2"])

    with pytest.raises(ProjectScopeError) as excinfo:
        list(ctx.all_hosts())
    message = " ".join(str(excinfo.value).split())
    assert "--exclude-projects" not in message
    assert "r1 (lab_patterns" in message
    assert "r2 (lab_patterns" not in message


def test_an_undeclared_owners_empty_lab_is_not_blamed_on_the_switch(tmp_path, scoped_context):
    """An undeclared owner walks the whole lab; an empty one says the LAB is empty, -E or not."""
    lab = _lab(component_names=["a"])
    projects = [_project(tmp_path, "r1", labs=["a"], hosts=[".*"]), _project(tmp_path, "r2")]
    ctx = scoped_context(lab, projects, exclude_projects=["r1"])

    with pytest.raises(ProjectScopeError) as excinfo:
        list(ctx.all_hosts(_scope_owner="r2"))
    assert "--exclude-projects" not in " ".join(str(excinfo.value).split())


@pytest.mark.asyncio
async def test_an_owner_bound_walk_ignores_the_switch(tmp_path, scoped_context):
    """A walk bound to ``r2`` is ``r2``'s own: ``-E`` narrows the union, not a project's view.

    A switched-off project is never walked in practice, but the owner view must not
    be silently emptied by a switch that is about the run's shared fleet.
    """
    lab = _lab(("h1", "a"), ("h2", "a"))
    projects = [
        _project(tmp_path, "r1", labs=["a"], hosts=["h1"]),
        _project(tmp_path, "r2", labs=["a"], hosts=["h2"]),
    ]
    ctx = scoped_context(lab, projects, exclude_projects=["r2"])

    assert await _contacted(ctx, _scope_owner="r2") == ["h2"]


# ── live re-evaluation, not the resolver's snapshot ───────────────────────────


def _container(parent, service, source_lab):
    from otto.host.docker_host import DockerContainerHost

    host = DockerContainerHost(
        parent=parent,
        container_id=f"cid-{service}",
        project="r1",
        service=service,
        compose_project="otto-r1",
    )
    host.source_lab = source_lab
    return host


@pytest.mark.asyncio
async def test_late_joining_container_is_scoped_live(tmp_path, scoped_context):
    """A container that joins AFTER context creation is scoped, not frozen out (§5).

    The resolver's ``universe`` is a snapshot taken at context creation; a walk
    that iterated it would miss every ``otto docker compose up`` container. Both
    containers register the same way after creation, one on a targeted parent
    and one on a parent no project targets, so the pair discriminates "scoped
    live" from "not scoped at all".
    """
    lab = _lab(("h1", "a"), ("h2", "a"))
    project = _project(tmp_path, "r1", labs=["a"], hosts=["h1"])
    ctx = scoped_context(lab, [project])
    assert scopes_of(ctx)["r1"].universe == frozenset({"h1"})  # the snapshot, pre-container

    lab.add_host(_container(lab.hosts["h1"], "api", "a"))
    lab.add_host(_container(lab.hosts["h2"], "db", "a"))

    contacted = await _contacted(ctx, include_containers=True)
    assert sorted(contacted) == ["h1", "h1.r1.api"]


# ── include_local / include_containers stay the walk's own knobs (§6) ─────────


def _universes(ctx):
    return {name: scope.universe for name, scope in scopes_of(ctx).items()}


def test_builtin_local_in_no_universe(tmp_path):
    """The built-in runner is in no project's universe, the undeclared one's included.

    ``plain`` declares nothing, so its universe is the whole lab by
    construction: that is the hostile condition, a universe that really would
    hold the runner if anything but its identity kept it out.
    """
    ws = scope_workspace(tmp_path, labs=("alpha", "beta"), mixed=True)

    assert "local" in ws.lab.hosts
    assert _universes(ws.ctx) == {
        "inscope": {"a-dut"},
        "outscope": {"b-dut"},
        "plain": {"a-dut", "a-jump", "b-dut", "b-jump"},
    }


def test_runner_container_in_no_universe(tmp_path):
    """A container on the built-in runner follows the runner: it is in no universe.

    It is judged by its parent's identity, so the undeclared ``plain`` (the
    whole lab) leaves it out, while a container on an ordinary host joins
    every universe its parent is in.
    """
    from otto.host.builtin_hosts import builtin_ids

    ws = scope_workspace(tmp_path, mixed=True)
    ws.lab.add_host(_container(ws.lab.hosts["local"], "api", "alpha"))
    ws.lab.add_host(_container(ws.lab.hosts["a-dut"], "db", "alpha"))

    assert builtin_ids(ws.lab.hosts) == {"local", "local.r1.api"}
    assert _universes(ws.ctx) == {
        "inscope": {"a-dut", "a-dut.r1.db"},
        "outscope": set(),
        "plain": {"a-dut", "a-jump", "a-dut.r1.db"},
    }


def test_lab_host_named_local_is_scoped(tmp_path, caplog):
    """A lab entry reusing the id ``local`` is an ordinary host, not the runner.

    ``load_lab`` injects nothing over it, so it is in the universes its
    patterns admit it to (the undeclared ``plain``'s, here), and outside a
    declared union it is named like any other host.
    """
    lab_local = _host("local", "alpha", 9, subnet="192.0.2")
    ws = scope_workspace(tmp_path, mixed=True, local_host=False, extra_hosts=[lab_local])

    with caplog.at_level(logging.INFO, logger="otto.context"):
        universes = _universes(ws.ctx)
    assert universes == {
        "inscope": {"a-dut"},
        "outscope": set(),
        "plain": {"a-dut", "a-jump", "local"},
    }
    (line,) = _fleet_lines(caplog)
    assert line == (
        "fleet of interest: 1 of 3 lab hosts (3 project(s), 1 excluded); "
        "outside it: a-jump, local (no declared project targets it)"
    )


@pytest.mark.parametrize("exclude", [(), ("outscope",)], ids=["none-off", "outscope-off"])
def test_component_order_does_not_change_universes(tmp_path, exclude):
    """``-l alpha+beta`` and ``-l beta+alpha`` resolve the same universes.

    The runner's ``source_lab`` stamp is the first component, so the two orders
    really do stamp it (and the container on it) differently. ``wide`` admits
    every host of ``alpha``, so a membership rule that let the stamp decide
    would put the runner side in its universe under one order only: an
    exclusion keyed on the id ``local`` still splits the orders on the
    container, and no exclusion at all splits them on the runner too.
    """
    resolved = []
    for labs in (("alpha", "beta"), ("beta", "alpha")):
        root = tmp_path / "+".join(labs)
        root.mkdir()
        ws = scope_workspace(root, labs=labs, exclude_projects=exclude)
        runner = ws.lab.hosts["local"]
        assert runner.source_lab == labs[0]
        ws.lab.add_host(_container(runner, "api", runner.source_lab))
        wide = _project(root, "wide", labs=["alpha"], hosts=[".*"])
        ctx = install_scoped_context(
            ws.lab, [ws.inscope, ws.outscope, wide], exclude_projects=exclude
        )
        resolved.append(_universes(ctx))

    forward, backward = resolved
    assert forward == backward
    assert forward == {"inscope": {"a-dut"}, "outscope": {"b-dut"}, "wide": {"a-dut", "a-jump"}}


@pytest.mark.parametrize("exclude", [(), ("outscope",)], ids=["none-off", "outscope-off"])
@pytest.mark.parametrize(
    "labs", [("alpha", "beta"), ("beta", "alpha")], ids=["alpha+beta", "beta+alpha"]
)
def test_runner_container_membership_independent_of_order(tmp_path, labs, exclude):
    """The runner and its container join a walk by the walk's flags, in either ``-l`` order.

    ``wide`` admits every ``alpha`` host, so under ``alpha+beta`` the runner's
    stamp (and its container's) matches ``wide`` and under ``beta+alpha`` it
    does not: a rule that let the stamp decide splits the two orders on the
    union walk, the owner-bound walk, the query and the in-play set alike.
    """
    from otto.fleet import fleet_of_interest, get_hosts_in_play

    ws = scope_workspace(tmp_path, labs=labs, exclude_projects=exclude)
    runner = ws.lab.hosts["local"]
    ws.lab.add_host(_container(runner, "api", runner.source_lab))
    wide = _project(tmp_path, "wide", labs=["alpha"], hosts=[".*"])
    projects = [ws.inscope, ws.outscope, wide]
    ctx = install_scoped_context(ws.lab, projects, exclude_projects=exclude)
    union = {"a-dut", "a-jump"} | (set() if exclude else {"b-dut"})
    owned = {"a-dut", "a-jump"}
    runner_side = {"local", "local.r1.api"}

    for include_local in (False, True):
        flags = {"include_containers": True, "include_local": include_local}
        with_runner = runner_side if include_local else set()
        assert {h.id for h in ctx.all_hosts(**flags)} == union | with_runner
        assert {
            h.id for h in ctx.for_project(name="wide").all_hosts(**flags)
        } == owned | with_runner
        query = {"lab": ws.lab, "projects": projects, "exclude_projects": list(exclude), **flags}
        assert set(fleet_of_interest(**query)) == union | with_runner
        assert set(fleet_of_interest(**query, owner="wide")) == owned | with_runner
    # The runner's container still needs include_containers as well.
    assert {h.id for h in ctx.all_hosts(include_local=True)} == union | {"local"}
    assert get_hosts_in_play() == union


def test_runner_admitted_by_identity_under_declaration(tmp_path):
    """Under a declaration whose patterns miss ``local``, ``include_local`` still reaches it.

    The runner is admitted by identity (the owner's ruling), so the walk's own
    flag is the only thing that decides; without it the runner stays out, and
    it is never in play.
    """
    from otto.fleet import fleet_of_interest, get_hosts_in_play

    ws = scope_workspace(tmp_path)
    projects = [ws.inscope, ws.outscope]

    assert [h.id for h in ws.ctx.all_hosts()] == ["a-dut"]
    assert [h.id for h in ws.ctx.all_hosts(include_local=True)] == ["a-dut", "local"]
    owner_walk = ws.ctx.for_project(name="inscope").all_hosts(include_local=True)
    assert [h.id for h in owner_walk] == ["a-dut", "local"]
    assert fleet_of_interest(ws.lab, projects=projects, include_local=True) == ["a-dut", "local"]
    assert fleet_of_interest(ws.lab, projects=projects, owner="inscope", include_local=True) == [
        "a-dut",
        "local",
    ]
    assert get_hosts_in_play() == {"a-dut"}


def test_empty_fleet_refusal_ignores_runner(tmp_path):
    """A declaration that admits only the runner leaves nothing in play: the walk refuses.

    The runner is admitted by identity whatever the patterns say, so counting
    it would make every declaration look non-empty in a lab that holds it.
    """
    ws = scope_workspace(tmp_path)
    runner_only = _project(tmp_path, "runner-only", labs=["alpha"], hosts=["local"])
    ctx = install_scoped_context(ws.lab, [runner_only])

    with pytest.raises(ProjectScopeError, match="runner-only"):
        list(ctx.all_hosts(include_local=True))
    with pytest.raises(ProjectScopeError, match="runner-only"):
        list(ctx.for_project(name="runner-only").all_hosts(include_local=True))
    assert ctx.admissible_ids(require_nonempty=False) == {"local"}

    # An undeclared owner over a lab that holds only the runner, while another
    # project declares: its base set is the whole lab, the runner alone, so
    # nothing is in play and its walk gets the fleet-shaped refusal.
    runner_lab = add_builtin_local(Lab(name="alpha"))
    ctx = install_scoped_context(runner_lab, [runner_only, _project(tmp_path, "plain")])
    with pytest.raises(ProjectScopeError, match=r"every fleet\s+walk would be empty"):
        list(ctx.for_project(name="plain").all_hosts(include_local=True))


def test_owner_walk_nonempty_while_union_empty(tmp_path):
    """An owner switched off with ``-E`` keeps its own walk: the refusal judges the OWNER's set.

    The union is empty (``inscope`` is off and ``outscope``'s lab is not
    loaded), so a refusal fed the union would refuse a walk that has a host.
    """
    ws = scope_workspace(tmp_path, exclude_projects=("inscope",))

    with pytest.raises(ProjectScopeError):
        list(ws.ctx.all_hosts())
    assert [h.id for h in ws.ctx.for_project(name="inscope").all_hosts()] == ["a-dut"]


# ── a container is in scope exactly when its parent is ────────────────────────

_PINNED = ["a-dut", r"a-jump\..*"]
"""``a-dut`` exactly, and every container on ``a-jump`` by its id but not ``a-jump``.

The pair tells "judged by its parent" from "judged by its own id": the
container on ``a-dut`` matches no pattern itself, and the container on
``a-jump`` matches one while its parent matches none.
"""


def _pinned(tmp_path, *, before_resolve=False):
    """``pinned`` (``_PINNED`` on ``alpha``) installed over the workspace, with two containers.

    The containers join after the verdicts were first read unless
    *before_resolve*, which is how a declared placeholder joins: at lab build.
    """
    ws = scope_workspace(tmp_path)
    pinned = _project(tmp_path, "pinned", labs=["alpha"], hosts=_PINNED)
    ctx = install_scoped_context(ws.lab, [pinned])
    containers = [
        _container(ws.lab.hosts["a-dut"], "api", "alpha"),
        _container(ws.lab.hosts["a-jump"], "api", "alpha"),
    ]
    if not before_resolve:
        scopes_of(ctx)
    for container in containers:
        ws.lab.add_host(container)
    return ctx, ws.lab, [pinned]


def test_container_admitted_with_its_parent(tmp_path):
    from otto.fleet import fleet_of_interest

    ctx, lab, projects = _pinned(tmp_path)

    assert "a-dut.r1.api" in ctx.admissible_ids()
    assert [h.id for h in ctx.all_hosts(include_containers=True)] == ["a-dut", "a-dut.r1.api"]
    owner_walk = ctx.for_project(name="pinned").all_hosts(include_containers=True)
    assert [h.id for h in owner_walk] == ["a-dut", "a-dut.r1.api"]
    assert fleet_of_interest(lab, projects=projects, include_containers=True) == [
        "a-dut",
        "a-dut.r1.api",
    ]


def test_container_of_out_of_scope_parent_refused(tmp_path):
    from otto.fleet import fleet_of_interest

    ctx, lab, projects = _pinned(tmp_path)

    assert "a-jump.r1.api" not in ctx.admissible_ids()
    assert "a-jump.r1.api" not in {h.id for h in ctx.all_hosts(include_containers=True)}
    assert "a-jump.r1.api" not in fleet_of_interest(
        lab, projects=projects, owner="pinned", include_containers=True
    )


def test_placeholder_in_universe_at_resolve_time(tmp_path):
    """A container registered before resolution is in its parent's universes, and only those."""
    ctx, _, _ = _pinned(tmp_path, before_resolve=True)

    assert _universes(ctx) == {"pinned": {"a-dut", "a-dut.r1.api"}}


@pytest.mark.asyncio
async def test_include_local_still_opts_in_under_scoping(tmp_path, scoped_context):
    """Scoping does not take ``include_local=True`` away — the flag applies after it."""
    from otto.host.builtin_hosts import BUILTIN_LOCAL_HOST_ID, make_builtin_local_host

    lab = _lab(("h1", "a"))
    lab.add_host(make_builtin_local_host())
    project = _project(tmp_path, "r1", labs=["a"], hosts=[".*"])
    ctx = scoped_context(lab, [project])

    assert await _contacted(ctx) == ["h1"]
    assert sorted(await _contacted(ctx, include_local=True)) == ["h1", BUILTIN_LOCAL_HOST_ID]


# ── the module-level surface inherits all of it ───────────────────────────────


@pytest.mark.asyncio
async def test_module_level_fleet_surface_is_scoped_too(tmp_path, scoped_context):
    """``otto.fleet.all_hosts`` reads the active context — same universe, same guard."""
    from otto.fleet import all_hosts as fleet_all_hosts

    lab = _lab(("h1", "a"), ("h2", "a"))
    project = _project(tmp_path, "r1", labs=["a"], hosts=["h1"])
    scoped_context(lab, [project])

    assert [h.id for h in fleet_all_hosts()] == ["h1"]
    with pytest.raises(EmptySelectionError):
        list(fleet_all_hosts(pattern=re.compile("h"), allow_empty=False))


def test_module_level_get_hosts_in_play_reads_the_active_context(tmp_path, scoped_context):
    """The hosts in play, for readers that may not import ``otto.context``.

    ``otto.reservations`` is exactly that reader (``tach.toml`` does not allow
    it the context module), so this accessor is the seam its gate goes through
    — and it must return the SAME set ``all_hosts`` walks, not the whole lab.

    Imported from ``otto.fleet``, not ``otto.lab`` or ``otto``: the tolerant
    reader is deliberately kept out of the public re-exports, so a walk
    cannot reach it by the most discoverable spelling.
    """
    from otto.fleet import get_hosts_in_play

    lab = _lab(("h1", "a"), ("h2", "a"))
    ctx = scoped_context(lab, [_project(tmp_path, "r1", labs=["a"], hosts=["h1"])])

    assert get_hosts_in_play() == {"h1"}
    assert get_hosts_in_play() == ctx.admissible_ids()


def test_get_hosts_in_play_excludes_the_builtin_local_host(tmp_path, scoped_context):
    """The runner is never in play (spec 2026-08-28 three-level-reservations §5).

    otto can always run on localhost, so a reservation standing between a user
    and ``otto host local <verb>`` is a footgun with no upside. The exclusion
    lives HERE, in the reservation readers' accessor, and not in
    ``scoped_ids``: ``include_local=True`` is a fleet WALK's own opt-in and must
    keep working, which the second assert pins.
    """
    from otto.fleet import get_hosts_in_play

    lab = add_builtin_local(_lab(("h1", "a"), ("h2", "a")), resources={"rack-a"})
    ctx = scoped_context(lab, [_project(tmp_path, "r1")])

    assert get_hosts_in_play() == {"h1", "h2"}
    assert ctx.admissible_ids() == {"h1", "h2", "local"}


def test_get_hosts_in_play_keeps_a_lab_that_declares_its_own_local_host(tmp_path, scoped_context):
    """The word "built-in" is load-bearing, and it is not the id string.

    A lab may define its own ``local`` entry, in which case ``load_lab``
    injects nothing and that entry is an ordinary host — the user asked for it
    by writing it down. An exclusion keyed on ``id == "local"`` would silently
    drop its resources from every requirement; this is the test that would fail.
    """
    from otto.fleet import get_hosts_in_play

    lab = _lab(("local", "a"), ("h2", "a"))
    assert "local" in lab.hosts, sorted(lab.hosts)  # the factory's id, not an assumption
    scoped_context(lab, [_project(tmp_path, "r1")])

    assert get_hosts_in_play() == {"local", "h2"}


def test_the_tolerant_fleet_reader_is_not_re_exported_from_otto_lab_or_otto(
    tmp_path, scoped_context
):
    """``otto.lab`` and ``otto`` offer only the fleet spellings a WALK may safely use.

    ``get_hosts_in_play`` bakes in ``require_nonempty=False``, so a caller who
    found it beside ``all_hosts``/``get_host`` and looped over it would get a
    walk that silently touches nothing on an empty declared fleet. Keeping it
    off the re-export is the guard; this pins that decision so a later
    convenience edit has to argue with a test.
    """
    import otto
    import otto.lab

    for facade in [otto.lab, otto]:
        assert not hasattr(facade, "get_hosts_in_play"), facade.__name__
        assert not hasattr(facade, "get_admissible_ids"), facade.__name__


def test_require_nonempty_false_reads_an_empty_fleet_as_zero_hosts(tmp_path, scoped_context):
    """The reservation readers' opt-out: an empty declared fleet is a legal answer.

    The refusal is the WALK's — ``test_empty_base_set_with_a_declaring_project_raises``
    above pins that ``all_hosts()`` still aborts on this very condition — so a
    reader that only needs "which hosts are in play" gets ``set()`` rather than
    a new abort surface. The default is unchanged, which is the first assert.
    """
    lab = _lab(("h1", "a"), ("h2", "a"))
    ctx = scoped_context(lab, [_project(tmp_path, "r1", labs=["some-other-lab"], hosts=[".*"])])

    with pytest.raises(ProjectScopeError):
        ctx.admissible_ids()
    assert ctx.admissible_ids(require_nonempty=False) == set()


def test_require_nonempty_false_still_refuses_an_unknown_owner(tmp_path, scoped_context):
    """The opt-out covers the empty fleet, never a caller's typo.

    An owner otto never resolved falls back to the WHOLE lab, which is the
    silent widening the scoping exists to prevent — so that refusal lives in
    ``scoped_ids`` and fires regardless of this flag.
    """
    lab = _lab(("h1", "a"), ("h2", "a"))
    ctx = scoped_context(lab, [_project(tmp_path, "r1", labs=["a"], hosts=["h1"])])

    with pytest.raises(ProjectScopeError, match="typo"):
        ctx.admissible_ids(owner="typo", require_nonempty=False)


# ── otto host's unknown-id listing: the targetable hosts ──────────────────────


def test_the_otto_host_available_listing_is_the_targetable_hosts(tmp_path, scoped_context, capsys):
    """``otto host <id>``'s "did you mean" offers exactly the hosts ``get_host`` resolves.

    A scoped command resolves only the hosts the run targets, so the listing
    that fires when an id is wrong offers those and no other: offering ``h2``,
    which no project targets, would send the user to an id that refuses.
    Iterating the fleet generator here would also let this ERROR path raise
    the fleet's own empty-universe complaint in place of the message the user
    came for.
    """
    import typer

    from otto.cli.host import _resolve_target

    lab = _lab(("h1", "a"), ("h2", "a"))
    scoped_context(lab, [_project(tmp_path, "r1", labs=["a"], hosts=["h1"])])

    with pytest.raises(typer.Exit) as excinfo:
        _resolve_target("nope")
    assert excinfo.value.exit_code == 1  # a refusal, not a bare typer.Exit()'s 0
    listed = capsys.readouterr().out
    assert "  - h1" in listed
    assert "h2" not in listed


def test_the_available_hosts_listing_prints_each_id_literally(
    tmp_path, scoped_context, capsys, monkeypatch
):
    """#785: a host id is user data, so ``  - <id>`` prints it as written, on one line.

    The fixture's factory slugs an element into its id, so the hostile keys are
    planted in the lab's mapping, the one this listing reads.
    """
    import typer

    from otto.cli.host import _resolve_target
    from tests._fixtures.literal_text import HOSTILE, assert_one_verbatim_line

    monkeypatch.setenv("COLUMNS", "40")
    lab = _lab(("h1", "a"), ("h2", "a"))
    scoped_context(lab, [_project(tmp_path, "r1", labs=["a"], hosts=[".*"])])
    lab.hosts[HOSTILE] = lab.hosts.pop("h1")
    lab.hosts["b:smile:"] = lab.hosts.pop("h2")

    with pytest.raises(typer.Exit) as excinfo:
        _resolve_target("nope")
    assert excinfo.value.exit_code == 1
    listed = capsys.readouterr().out
    assert_one_verbatim_line(listed, f"  - {HOSTILE}")
    assert_one_verbatim_line(listed, "  - b:smile:")


# ── no config, no scoping ─────────────────────────────────────────────────────


def test_library_context_has_no_scopes_and_walks_everything():
    """The FD-model library context never bootstraps — it keeps today's behavior."""
    from otto.run_context import LIBRARY_LAB_NAME

    lab = _lab(("h1", "a"), ("h2", "a"))
    lab.name = LIBRARY_LAB_NAME
    ctx = OttoContext(lab=lab)

    assert scopes_of(ctx) == {}
    assert sorted(h.id for h in ctx.all_hosts()) == ["h1", "h2"]


def test_an_unavailable_bootstrap_refuses_instead_of_walking_the_whole_lab(monkeypatch):
    def _boom():
        raise RuntimeError("no bootstrap here")

    monkeypatch.setattr("otto.bootstrap.bootstrap", _boom)
    ctx = OttoContext(lab=_lab(("h1", "a"), ("h2", "a")))
    with pytest.raises(RuntimeError, match="no bootstrap here"):
        list(ctx.all_hosts())


# ── observability ─────────────────────────────────────────────────────────────


def _fleet_lines(caplog) -> "list[str]":
    return [r.message for r in caplog.records if "fleet of interest" in r.message]


def test_declaring_run_logs_the_fleet_of_interest_once_and_unchanged_when_nothing_is_left_out(
    tmp_path, scoped_context, caplog
):
    """One line, at resolution; with no host left out it is byte-identical to before #790."""
    lab = _lab(("h1", "a"), ("h2", "a"), ("h3", "b"))
    project = _project(tmp_path, "r1", labs=["a", "b"], hosts=["h1", "h2", "h3"])
    ctx = scoped_context(lab, [project])

    with caplog.at_level(logging.INFO, logger="otto.context"):
        first = scopes_of(ctx)
        second = scopes_of(ctx)
    assert first is second  # resolution is cached, so the line cannot repeat
    assert _fleet_lines(caplog) == [
        "fleet of interest: 3 of 3 lab hosts (1 project(s), 0 excluded)"
    ]


def test_declaring_run_names_the_hosts_no_project_targets(tmp_path, scoped_context, caplog):
    """A host in no declared universe is named, with why, after the unchanged counts."""
    lab = _lab(("h1", "a"), ("h2", "a"), ("h3", "b"))
    project = _project(tmp_path, "r1", labs=["a"], hosts=["h1"])
    ctx = scoped_context(lab, [project])

    with caplog.at_level(logging.INFO, logger="otto.context"):
        scopes_of(ctx)
    (line,) = _fleet_lines(caplog)
    assert line == (
        "fleet of interest: 1 of 3 lab hosts (1 project(s), 0 excluded); "
        "outside it: h2, h3 (no declared project targets it)"
    )


def test_hosts_left_out_are_named_with_their_reason(tmp_path, scoped_context, caplog):
    """A switched-off project's host and an untargeted host each get their own reason."""
    lab = _lab(("h1", "a"), ("h2", "a"), ("h3", "b"))
    projects = [
        _project(tmp_path, "r1", labs=["a"], hosts=["h1"]),
        _project(tmp_path, "r2", labs=["a"], hosts=["h2"]),
    ]
    ctx = scoped_context(lab, projects, exclude_projects=("r2",))

    with caplog.at_level(logging.INFO, logger="otto.context"):
        scopes_of(ctx)
    (line,) = _fleet_lines(caplog)
    assert line == (
        "fleet of interest: 1 of 3 lab hosts (2 project(s), 0 excluded); "
        "outside it: h2 (only switched-off projects target it); "
        "h3 (no declared project targets it)"
    )


def test_local_is_never_named(tmp_path, scoped_context, caplog):
    """``local`` is the runner and in no universe by construction, so it is never 'outside'."""
    from otto.host.builtin_hosts import make_builtin_local_host

    lab = _lab(("h1", "a"))
    lab.add_host(make_builtin_local_host())
    ctx = scoped_context(lab, [_project(tmp_path, "r1", labs=["a"], hosts=["h1"])])

    with caplog.at_level(logging.INFO, logger="otto.context"):
        scopes_of(ctx)
    (line,) = _fleet_lines(caplog)
    assert line == "fleet of interest: 1 of 2 lab hosts (1 project(s), 0 excluded)"


def test_undeclared_run_says_nothing(tmp_path, scoped_context, caplog):
    """No declaration, no narrowing, no line — the fallback is not news."""
    ctx = scoped_context(_lab(("h1", "a")), [_project(tmp_path, "r1")])

    with caplog.at_level(logging.INFO, logger="otto.context"):
        assert scopes_of(ctx)["r1"].declared is False
    assert not [r for r in caplog.records if "fleet of interest" in r.message]


# ── the project-scoped view (§7) ─────────────────────────────────────────────────


async def _verb_saw(walker, **kwargs):
    """``(host id, owner)`` pairs the verb dispatched through *walker* actually received.

    The owner is read off the VERB, never off the walk. The view's whole claim
    is that ``owner=`` reaches an owner-accepting host verb without any call
    site naming it, so a recorder that ignored its own kwargs would certify the
    membership and miss the injection entirely.
    """
    seen = []

    async def _verb(host, owner=None):
        seen.append((host.id, owner))
        return host.id

    await walker.do_for_all_hosts(_verb, **kwargs)
    return seen


@pytest.mark.asyncio
async def test_view_walk_supplies_owner_to_host_verbs(tmp_path, scoped_context):
    """A walk through ``for_project`` hands each verb its owner, with no owner at the call site.

    The project here targets EVERY host, so nothing about the universe can carry
    this assertion — what is being pinned is the injection alone.
    """
    lab = _lab(("h1", "a"), ("h2", "a"))
    ctx = scoped_context(lab, [_project(tmp_path, "r1", labs=["a"], hosts=[".*"])])

    assert sorted(await _verb_saw(ctx.for_project(name="r1"))) == [("h1", "r1"), ("h2", "r1")]


@pytest.mark.asyncio
async def test_view_walk_is_universe_bounded(tmp_path, scoped_context):
    """The view's walk contacts ITS project's universe — the other project's host is not touched.

    ``h2`` belongs to ``r2`` and is present in the lab throughout, so contact
    equality here fails for a view that bound no owner and inherited the plain
    context's union.
    """
    lab = _lab(("h1", "a"), ("h2", "a"))
    projects = [
        _project(tmp_path, "r1", labs=["a"], hosts=["h1"]),
        _project(tmp_path, "r2", labs=["a"], hosts=["h2"]),
    ]
    ctx = scoped_context(lab, projects)

    assert [host_id for host_id, _ in await _verb_saw(ctx.for_project(name="r1"))] == ["h1"]


@pytest.mark.asyncio
async def test_view_all_hosts_is_universe_bounded_too(tmp_path, scoped_context):
    """The ITERATION surface is bound as well, and it is a separate override.

    ``ProjectActions.status``/``is_clean``/``owns_products`` read
    ``ctx.all_hosts()`` directly rather than dispatching, so a view that bound
    only its dispatch seam would answer those three questions about the whole
    union while every ACTION stayed correctly scoped.
    """
    lab = _lab(("h1", "a"), ("h2", "a"))
    projects = [
        _project(tmp_path, "r1", labs=["a"], hosts=["h1"]),
        _project(tmp_path, "r2", labs=["a"], hosts=["h2"]),
    ]
    ctx = scoped_context(lab, projects)

    assert [host.id for host in ctx.for_project(name="r1").all_hosts()] == ["h1"]


@pytest.mark.asyncio
async def test_view_run_on_all_hosts_is_universe_bounded(tmp_path, scoped_context, monkeypatch):
    """The command surface is bound too — one unscoped walk on a scoped facade is a trap.

    ``run_on_all_hosts`` is the fleet API a subclass reaches for when no host
    verb fits, and it is reachable on the view like everything else. Delegating
    it untouched would run the command across the whole union from an object
    whose entire purpose is to bound the fleet.
    """
    lab = _lab(("h1", "a"), ("h2", "a"))
    projects = [
        _project(tmp_path, "r1", labs=["a"], hosts=["h1"]),
        _project(tmp_path, "r2", labs=["a"], hosts=["h2"]),
    ]
    ctx = scoped_context(lab, projects)
    ran = []

    async def _run(self, cmds, timeout=None):
        ran.append(self.id)
        return []

    monkeypatch.setattr(type(lab.hosts["h1"]), "run", _run)

    assert sorted(await ctx.for_project(name="r1").run_on_all_hosts("uname -a")) == ["h1"]
    assert ran == ["h1"]


@pytest.mark.asyncio
async def test_with_owner_false_dispatches_an_ownerless_verb(tmp_path, scoped_context):
    """The explicit opt-out for host verbs that take no owner (``host.cleanup`` and kin).

    ASSERTED ON THE VALUES, deliberately. ``do_for_all_hosts`` captures a
    per-host exception AS A VALUE in the mapping it returns, so an injected
    ``owner=`` would land here as a ``TypeError`` sitting quietly in the
    results — a test that merely awaited the walk would pass either way.
    """
    lab = _lab(("h1", "a"))
    ctx = scoped_context(lab, [_project(tmp_path, "r1", labs=["a"], hosts=[".*"])])

    async def _ownerless(host):  # the shape of a host verb that takes no owner
        return f"swept:{host.id}"

    results = await ctx.for_project(name="r1").do_for_all_hosts(_ownerless, with_owner=False)
    assert results == {"h1": "swept:h1"}


@pytest.mark.asyncio
async def test_a_mismatched_owner_through_the_view_refuses(tmp_path, scoped_context):
    """Naming another project's owner through a project's view is a caller bug, said out loud.

    Overwriting it would be the SAFE direction — the walk would act for ``r1``,
    never for ``r2`` — and that is exactly what makes silence wrong here: the
    caller keeps their belief that they acted for ``r2``, and a healthy-looking
    results mapping never contradicts them. A matching owner is redundant
    rather than wrong (``super().install()`` from a subclass that still spells
    the old argument), so it passes through.
    """
    lab = _lab(("h1", "a"), ("h2", "a"))
    projects = [
        _project(tmp_path, "r1", labs=["a"], hosts=["h1"]),
        _project(tmp_path, "r2", labs=["a"], hosts=["h2"]),
    ]
    ctx = scoped_context(lab, projects)

    contacted: list[str] = []

    async def _verb(host, owner=None):
        # Record, don't raise: do_for_all_hosts gathers with
        # return_exceptions=True, so a raising probe is CAPTURED as a mapping
        # value and a walk-then-raise mutant sails past pytest.raises
        # (re-review N1 — the mutant passed 35/35 against the raising shape).
        contacted.append(host.id)

    with pytest.raises(ProjectScopeError) as excinfo:
        await ctx.for_project(name="r1").do_for_all_hosts(_verb, owner="r2")
    message = str(excinfo.value)
    assert "'r1'" in message  # the view's project
    assert "'r2'" in message  # and the one that was asked for
    assert contacted == []  # refused BEFORE the walk — no host was reached

    assert await _verb_saw(ctx.for_project(name="r1"), owner="r1") == [("h1", "r1")]


@pytest.mark.asyncio
async def test_plain_context_walks_the_union_and_names_no_owner(tmp_path, scoped_context):
    """The negative control for both halves: the plain context is neither bound nor owned.

    Same lab and same projects as the view tests above. A plain walk reaches the
    union (D7) and hands the verb NO owner — scoping and owner-stamping come
    from which object the call went through, so an implementation that moved
    either one onto the context itself is caught here.
    """
    lab = _lab(("h1", "a"), ("h2", "a"))
    projects = [
        _project(tmp_path, "r1", labs=["a"], hosts=["h1"]),
        _project(tmp_path, "r2", labs=["a"], hosts=["h2"]),
    ]
    ctx = scoped_context(lab, projects)

    assert sorted(await _verb_saw(ctx)) == [("h1", None), ("h2", None)]


def test_view_get_host_is_scoped_like_the_context(tmp_path, scoped_context):
    """The view's ``get_host`` is the context's: only the hosts this run targets resolve.

    ``h2`` is in the lab and in no declaration, so both spellings refuse it
    with the same out-of-scope text, and both resolve ``h1``.
    """
    from otto.lab import HostOutOfScopeError

    lab = _lab(("h1", "a"), ("h2", "a"))
    ctx = scoped_context(lab, [_project(tmp_path, "r1", labs=["a"], hosts=["h1"])])
    view = ctx.for_project(name="r1")

    assert view.get_host("h1") is lab.hosts["h1"]
    with pytest.raises(HostOutOfScopeError) as through_view:
        view.get_host("h2")
    with pytest.raises(HostOutOfScopeError) as through_context:
        ctx.get_host("h2")
    assert str(through_view.value) == str(through_context.value)


# ── a project's own containers join its walk (#676) ───────────────────────────


def _owned_by(owner):
    from types import SimpleNamespace

    return SimpleNamespace(name="item", owner=owner)


def _containers_with_attachments(lab):
    parent = lab.hosts["h1"]
    product_on = _container(parent, "api", "a")
    product_on.products = [_owned_by("r1")]
    tool_on = _container(parent, "tools", "a")
    tool_on.dev_tools = [_owned_by("r1")]
    other_project = _container(parent, "db", "a")
    other_project.products = [_owned_by("r2")]
    bare = _container(parent, "cache", "a")
    for host in (product_on, tool_on, other_project, bare):
        lab.add_host(host)


@pytest.mark.asyncio
async def test_a_project_walk_includes_the_containers_it_owns_something_on(
    tmp_path, scoped_context
):
    """`run status` used to skip containers, so a product on one read as installed after
    the stack was gone. A container joins a project's walk when that project owns a
    product or dev tool on it; one carrying another project's, or nothing, stays out."""
    lab = _lab(("h1", "a"))
    ctx = scoped_context(lab, [_project(tmp_path, "r1", labs=["a"], hosts=[r"h1(\..*)?"])])
    _containers_with_attachments(lab)

    view = ctx.for_project(name="r1")
    assert sorted(h.id for h in view.all_hosts()) == ["h1", "h1.r1.api", "h1.r1.tools"]
    assert sorted(host_id for host_id, _ in await _verb_saw(view)) == [
        "h1",
        "h1.r1.api",
        "h1.r1.tools",
    ]


@pytest.mark.asyncio
async def test_the_lab_wide_walk_still_holds_every_container_out(tmp_path, scoped_context):
    """Host-global steps (debug sweep, toolchain, monitor) walk the plain context: no containers."""
    lab = _lab(("h1", "a"))
    ctx = scoped_context(lab, [_project(tmp_path, "r1", labs=["a"], hosts=[r"h1(\..*)?"])])
    _containers_with_attachments(lab)

    assert [h.id for h in ctx.all_hosts()] == ["h1"]
    assert await _contacted(ctx) == ["h1"]


@pytest.mark.asyncio
async def test_include_containers_on_a_project_walk_still_means_every_container(
    tmp_path, scoped_context
):
    lab = _lab(("h1", "a"))
    ctx = scoped_context(lab, [_project(tmp_path, "r1", labs=["a"], hosts=[r"h1(\..*)?"])])
    _containers_with_attachments(lab)

    ids = sorted(h.id for h in ctx.for_project(name="r1").all_hosts(include_containers=True))
    assert ids == ["h1", "h1.r1.api", "h1.r1.cache", "h1.r1.db", "h1.r1.tools"]


def test_owner_walk_drops_its_own_runner_container_without_include_local(tmp_path):
    """A container on the runner that the owner owns something on follows the runner.

    The owner's walk admits its own containers without ``include_containers``,
    but one on the runner still needs ``include_local``; the walk and the query
    agree both ways.
    """
    from otto.fleet import fleet_of_interest

    ws = scope_workspace(tmp_path)
    owned = _container(ws.lab.hosts["local"], "api", "alpha")
    owned.products = [_owned_by("inscope")]
    ws.lab.add_host(owned)
    projects = [ws.inscope, ws.outscope]

    for include_local, expected in (
        (False, ["a-dut"]),
        (True, ["a-dut", "local", "local.r1.api"]),
    ):
        walk = ws.ctx.for_project(name="inscope").all_hosts(include_local=include_local)
        query = fleet_of_interest(
            ws.lab, projects=projects, owner="inscope", include_local=include_local
        )
        assert [h.id for h in walk] == query == expected, include_local


@pytest.mark.asyncio
async def test_a_pattern_naming_an_owned_container_selects_it(tmp_path, scoped_context):
    """The empty-selection prediction applies the same rule as the walk: a pattern that
    matches only the project's own container is not "hidden by include_containers"."""
    import re

    lab = _lab(("h1", "a"))
    ctx = scoped_context(lab, [_project(tmp_path, "r1", labs=["a"], hosts=[r"h1(\..*)?"])])
    _containers_with_attachments(lab)

    ids = [h.id for h in ctx.for_project(name="r1").all_hosts(pattern=re.compile(r"h1\.r1\.api"))]
    assert ids == ["h1.r1.api"]
