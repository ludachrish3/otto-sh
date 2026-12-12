import asyncio
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import otto
from otto.cli import remote_completion as rc
from otto.cli.remote_completion import (
    SplitPath,
    listing_command,
    parse_listing,
    present,
    split_incomplete,
)
from otto.config.remote_completion_cache import ListingEntry
from otto.result import CommandResult
from otto.utils import Status
from tests._fixtures.bootstrap_seam import patch_bootstrap
from tests._fixtures.clickctx import chain
from tests._fixtures.fake_project import fake_project


@pytest.mark.parametrize(
    ("incomplete", "directory", "prefix"),
    [
        ("", "~", ""),
        ("~", "~", ""),
        ("~/", "~", ""),
        ("~/lo", "~", "lo"),
        ("/var/log/", "/var/log", ""),
        ("/var/log/sys", "/var/log", "sys"),
        ("/", "/", ""),
        ("rel/pa", "rel", "pa"),
        ("justname", "~", "justname"),
    ],
)
def test_split_incomplete(incomplete, directory, prefix):
    assert split_incomplete(incomplete) == SplitPath(directory=directory, prefix=prefix)


def test_listing_command_quotes_plain_paths():
    assert listing_command("/var/my logs") == "LC_ALL=C ls -1ALp -- '/var/my logs'"


def test_listing_command_home():
    assert listing_command("~") == 'LC_ALL=C ls -1ALp -- "$HOME"'


def test_listing_command_home_relative_expands_home_only():
    # Leading ~/ becomes "$HOME"/ so the shell expands it; the rest is quoted.
    assert listing_command("~/my logs") == "LC_ALL=C ls -1ALp -- \"$HOME\"/'my logs'"


def test_listing_command_never_interpolates_metacharacters():
    cmd = listing_command("/tmp/$(reboot)`x`")
    assert "$(reboot)" not in cmd.replace("'/tmp/$(reboot)`x`'", "")


def test_parse_listing_marks_dirs_and_skips_blank_lines():
    out = "logs/\nREADME\n\nkernel.bin\n"
    assert parse_listing(out) == [
        ListingEntry(name="logs", is_dir=True),
        ListingEntry(name="README", is_dir=False),
        ListingEntry(name="kernel.bin", is_dir=False),
    ]


ENTRIES = [
    ListingEntry(name="logs", is_dir=True),
    ListingEntry(name="README", is_dir=False),
    ListingEntry(name=".ssh", is_dir=True),
    ListingEntry(name=".bashrc", is_dir=False),
]


def test_present_joins_directory_and_marks_dirs():
    got = present(ENTRIES, SplitPath(directory="/home/u", prefix=""), kind="any")
    assert got == ["/home/u/README", "/home/u/logs/"]


def test_present_dir_kind_offers_only_directories():
    got = present(ENTRIES, SplitPath(directory="/home/u", prefix=""), kind="dir")
    assert got == ["/home/u/logs/"]


def test_present_prefix_filters():
    got = present(ENTRIES, SplitPath(directory="/home/u", prefix="RE"), kind="any")
    assert got == ["/home/u/README"]


def test_present_dotfiles_only_with_dot_prefix():
    got = present(ENTRIES, SplitPath(directory="/home/u", prefix="."), kind="any")
    assert got == ["/home/u/.bashrc", "/home/u/.ssh/"]


def test_present_home_directory_keeps_tilde():
    got = present(ENTRIES, SplitPath(directory="~", prefix="lo"), kind="any")
    assert got == ["~/logs/"]


####################
#  The completer: context walk, gate, listing
####################


def _ctx(host_id="dut1", labs=("unix",), holder=None, exclude_projects=None, include_projects=None):
    """A Click context chain as a TAB builds it: leaf -> `otto host` group -> otto's root."""
    leaf = chain(
        "otto",
        "host",
        "get",
        root_params={
            "labs": list(labs),
            "holder": holder,
            "exclude_projects": exclude_projects,
            "include_projects": include_projects,
        },
    )
    leaf.parent.params = {"host_id": host_id, "hop": "", "term": None}
    return leaf


class _FakeHost:
    term = "ssh"
    id = "dut1"


def _patch_happy(monkeypatch, listing):
    monkeypatch.setattr(rc, "_load_host", lambda chain: (_FakeHost(), object()))
    monkeypatch.setattr(rc, "_reservation_allows", lambda chain: True)
    monkeypatch.setattr(rc, "_live_listing", lambda host, directory: listing)
    monkeypatch.setattr(rc, "_cached_listing_for", lambda host_id, directory: None)
    monkeypatch.setattr(rc, "_store_listing_for", lambda host_id, directory, entries: None)
    monkeypatch.setattr(rc, "_release_context", lambda token: None)


def test_chain_walk_takes_each_key_from_the_innermost_context_that_has_it():
    chain = rc._collect_chain_params(_ctx(host_id="dut2", labs=("unix",), holder="carol"))
    assert chain.host_id == "dut2"
    assert chain.labs == ["unix"]
    assert chain.holder == "carol"


def _root_completion_parse(args):
    """The root's context after a completion parse of *args*: its parameter callbacks ran."""
    import typer

    from otto.cli.main import app

    return typer.main.get_command(app).make_context("otto", list(args), resilient_parsing=True)


def test_chain_walk_takes_the_excluded_projects_split_on_commas():
    """``-E r2,r3 -E r4`` reaches the gate as three names: the root's callback split them."""
    chain = rc._collect_chain_params(_root_completion_parse(["-E", "r2, r3", "-E", "r4"]))
    assert chain.exclude_projects == ["r2", "r3", "r4"]


def test_chain_walk_takes_the_included_projects_split_on_commas():
    params = rc._collect_chain_params(_root_completion_parse(["-I", "a,b", "-I", "c"]))
    assert params.include_projects == ["a", "b", "c"]


def test_chain_walk_of_a_chain_whose_root_is_not_ottos_finds_no_selection():
    leaf = chain("host", "get")
    leaf.parent.params = {"labs": ["unix"], "include_projects": ["a"]}
    assert rc._collect_chain_params(leaf) == rc._ChainParams(
        host_id="", hop="", term=None, labs=[], holder=None
    )


def test_happy_path_lists_and_filters(monkeypatch):
    _patch_happy(monkeypatch, [ListingEntry("logs", True), ListingEntry("app.bin", False)])
    got = rc.remote_path_completer(_ctx(), "/var/lo", kind="any")
    assert got == ["/var/logs/"]


def test_no_host_id_returns_empty(monkeypatch):
    # A non-empty listing behind the seams, so dropping the guard would show.
    _patch_happy(monkeypatch, [ListingEntry("logs", True)])
    assert rc.remote_path_completer(_ctx(host_id=""), "/var/") == []


def test_no_lab_returns_empty(monkeypatch):
    _patch_happy(monkeypatch, [ListingEntry("logs", True)])
    assert rc.remote_path_completer(_ctx(labs=()), "/var/") == []


def test_non_ssh_host_returns_empty(monkeypatch):
    _patch_happy(monkeypatch, [ListingEntry("logs", True)])

    class _Telnet:
        term = "telnet"
        id = "dut1"

    monkeypatch.setattr(rc, "_load_host", lambda chain: (_Telnet(), object()))
    assert rc.remote_path_completer(_ctx(), "/var/") == []


def test_gate_refusal_blocks_and_never_lists(monkeypatch):
    calls = []
    _patch_happy(monkeypatch, [ListingEntry("logs", True)])
    monkeypatch.setattr(rc, "_reservation_allows", lambda chain: False)
    monkeypatch.setattr(rc, "_live_listing", lambda host, directory: calls.append(directory))
    assert rc.remote_path_completer(_ctx(), "/var/") == []
    assert calls == []


def test_gate_runs_before_host_load(monkeypatch):
    """Refused gate must mean zero lab contact — not even host construction."""
    order = []
    _patch_happy(monkeypatch, [])
    monkeypatch.setattr(rc, "_reservation_allows", lambda chain: (order.append("gate"), False)[1])
    monkeypatch.setattr(
        rc, "_load_host", lambda chain: (order.append("host"), (_FakeHost(), object()))[1]
    )
    assert rc.remote_path_completer(_ctx(), "/var/") == []
    assert order == ["gate"]


def test_listing_cache_hit_skips_live(monkeypatch):
    _patch_happy(monkeypatch, [])
    monkeypatch.setattr(
        rc, "_cached_listing_for", lambda host_id, directory: [ListingEntry("hit", False)]
    )
    monkeypatch.setattr(
        rc, "_live_listing", lambda host, directory: (_ for _ in ()).throw(AssertionError)
    )
    assert rc.remote_path_completer(_ctx(), "/var/h") == ["/var/hit"]


def test_cached_empty_directory_is_a_hit_not_a_miss(monkeypatch):
    """`cached_listing` returns [] for a cached-empty dir — truthiness would re-list.

    Asserted on the *call*, not the output: an empty cached dir and a
    needlessly re-listed one both complete to ``[]``, so only "did the live
    listing run?" can tell a ``is None`` test from a truthiness test.
    """
    live = []
    _patch_happy(monkeypatch, [ListingEntry("stale", False)])
    monkeypatch.setattr(rc, "_cached_listing_for", lambda host_id, directory: [])
    monkeypatch.setattr(rc, "_live_listing", lambda host, directory: live.append(directory) or [])
    assert rc.remote_path_completer(_ctx(), "/var/") == []
    assert live == []


def test_live_listing_result_is_stored(monkeypatch):
    stored = []
    _patch_happy(monkeypatch, [ListingEntry("logs", True)])
    monkeypatch.setattr(
        rc,
        "_store_listing_for",
        lambda host_id, directory, entries: stored.append((host_id, directory, entries)),
    )
    rc.remote_path_completer(_ctx(), "/var/")
    assert stored == [("dut1", "/var", [ListingEntry("logs", True)])]


def test_context_is_released_even_when_listing_raises(monkeypatch):
    released = []
    _patch_happy(monkeypatch, [])
    monkeypatch.setattr(
        rc, "_live_listing", lambda host, directory: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    monkeypatch.setattr(rc, "_release_context", released.append)
    assert rc.remote_path_completer(_ctx(), "/var/") == []
    assert len(released) == 1


def test_any_exception_yields_empty(monkeypatch):
    monkeypatch.setattr(
        rc, "_reservation_allows", lambda chain: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    assert rc.remote_path_completer(_ctx(), "/var/") == []


####################
#  The completion-side reservation gate
####################


def _chain(holder="carol", labs=("unix",), host_id="dut1", exclude_projects=()):
    return rc._ChainParams(
        host_id=host_id,
        hop="",
        term=None,
        labs=list(labs),
        holder=holder,
        exclude_projects=list(exclude_projects),
    )


@pytest.fixture
def gate_env(monkeypatch, tmp_path):
    """Point the sidecar cache at tmp_path and stub the gate's local inputs."""
    main = tmp_path / ".otto" / "completion_cache.json"
    main.parent.mkdir(parents=True)
    monkeypatch.setattr("otto.config.completion_cache._cache_path", lambda: main)
    monkeypatch.setattr(
        "otto.declared.get_projects",
        lambda: [fake_project(settings={"reservations": {"backend": "json"}})],
    )
    monkeypatch.setattr(
        "otto.reservations.identity.resolve_username",
        lambda holder: SimpleNamespace(username="carol", source="$USER"),
    )
    monkeypatch.setattr(rc, "_required_for", lambda chain: {"r1"})
    return main


def _ago(hours):
    return datetime.now(tz=timezone.utc) - timedelta(hours=hours)


def _ahead(hours):
    return datetime.now(tz=timezone.utc) + timedelta(hours=hours)


def _res(resource, start=None, end=None):
    from otto.reservations import Reservation

    return Reservation(user="carol", resource=resource, start=start, end=end)


def _install_backend(monkeypatch, backend):
    monkeypatch.setattr(
        "otto.reservations.factory.build_reservation_gate",
        lambda *a, **k: SimpleNamespace(backend=backend),
    )


class _Backend:
    """A backend double exposing only what the gate is allowed to touch.

    The gate reaches the rows through ``active_reservations``, which reads the
    ``reservations`` attribute — the member the ``ReservationBackend``
    Protocol deliberately omits. Nothing here defines ``fetch_reservations``,
    so a gate that tried to query live would fail loudly rather than pass.
    """

    def __init__(self, reservations):
        self.reservations = list(reservations)

    def backend_name(self):
        return "double"


def test_gate_no_reservation_config_allows(monkeypatch, gate_env):
    monkeypatch.setattr("otto.declared.get_projects", lambda: [fake_project()])
    _install_backend(monkeypatch, _Backend([]))  # would refuse if it were ever consulted
    assert rc._reservation_allows(_chain()) is True


def test_gate_no_required_resources_allows(monkeypatch, gate_env):
    monkeypatch.setattr(rc, "_required_for", lambda chain: set())
    _install_backend(monkeypatch, _Backend([]))
    assert rc._reservation_allows(_chain()) is True


def test_gate_null_backend_allows(monkeypatch, gate_env):
    from otto.reservations.null_backend import NullReservationBackend

    _install_backend(monkeypatch, NullReservationBackend())
    assert rc._reservation_allows(_chain()) is True


def test_gate_missing_backend_allows(monkeypatch, gate_env):
    _install_backend(monkeypatch, None)
    assert rc._reservation_allows(_chain()) is True


def test_gate_allows_when_window_is_active(monkeypatch, gate_env):
    _install_backend(monkeypatch, _Backend([_res("r1", start=_ago(1), end=_ahead(1))]))
    assert rc._reservation_allows(_chain()) is True


def test_gate_refuses_when_window_has_not_started(monkeypatch, gate_env):
    _install_backend(monkeypatch, _Backend([_res("r1", start=_ahead(1), end=_ahead(2))]))
    assert rc._reservation_allows(_chain()) is False


def test_gate_refuses_when_resource_is_not_covered(monkeypatch, gate_env):
    _install_backend(monkeypatch, _Backend([_res("other", start=_ago(1), end=_ahead(1))]))
    assert rc._reservation_allows(_chain()) is False


def test_gate_open_ended_reservation_allows(monkeypatch, gate_env):
    """``end=None`` is an open-ended booking: held now, and held indefinitely."""
    _install_backend(monkeypatch, _Backend([_res("r1", start=_ago(1))]))
    assert rc._reservation_allows(_chain()) is True


def test_gate_wholly_unbounded_reservation_allows(monkeypatch, gate_env):
    """Neither bound known is still a held resource, not an unusable row."""
    _install_backend(monkeypatch, _Backend([_res("r1")]))
    assert rc._reservation_allows(_chain()) is True


def test_gate_refuses_when_resource_is_not_held(monkeypatch, gate_env):
    _install_backend(monkeypatch, _Backend([_res("r2")]))
    assert rc._reservation_allows(_chain()) is False


def test_gate_open_ended_reservation_round_trips_through_the_cache(monkeypatch, gate_env):
    """The stored row must read back as active — ``null`` bounds mean unbounded.

    Writer and reader are separate code, and an open-ended booking that
    serialized correctly but read back as dropped would silently refuse
    completions the user is entitled to.
    """
    from otto.config.remote_completion_cache import cached_reservation_ok

    now = datetime.now(tz=timezone.utc)
    _install_backend(monkeypatch, _Backend([_res("r1")]))
    assert rc._reservation_allows(_chain()) is True
    assert cached_reservation_ok("carol", {"r1"}, now) is True


def test_gate_backend_error_propagates_to_the_catch_all(monkeypatch, gate_env):
    from otto.reservations.check import ReservationBackendError

    def _boom(*a, **k):
        raise ReservationBackendError("scheduler down")

    monkeypatch.setattr("otto.reservations.factory.build_reservation_gate", _boom)
    with pytest.raises(ReservationBackendError):
        rc._reservation_allows(_chain())


def test_gate_backend_error_stores_no_cache_entry(monkeypatch, gate_env):
    from otto.config.remote_completion_cache import cached_reservation_ok
    from otto.reservations.check import ReservationBackendError

    def _boom(*a, **k):
        raise ReservationBackendError("scheduler down")

    monkeypatch.setattr("otto.reservations.factory.build_reservation_gate", _boom)
    with pytest.raises(ReservationBackendError):
        rc._reservation_allows(_chain())
    assert cached_reservation_ok("carol", {"r1"}, datetime.now(tz=timezone.utc)) is None


def test_gate_query_is_cached(monkeypatch, gate_env):
    from otto.config.remote_completion_cache import cached_reservation_ok

    now = datetime.now(tz=timezone.utc)
    _install_backend(monkeypatch, _Backend([_res("r1", start=_ago(1), end=_ahead(1))]))
    assert rc._reservation_allows(_chain()) is True
    assert cached_reservation_ok("carol", {"r1"}, now) is True


def test_gate_cache_hit_never_builds_backend(monkeypatch, gate_env):
    from otto.config import remote_completion_cache as rcc

    now = datetime.now(tz=timezone.utc)
    rcc.store_reservations("carol", [_res("r1", start=_ago(1), end=_ahead(1))], now)
    monkeypatch.setattr(
        "otto.reservations.factory.build_reservation_gate",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("backend built on cache hit")),
    )
    assert rc._reservation_allows(_chain()) is True


def test_gate_cached_refusal_is_honoured(monkeypatch, gate_env):
    from otto.config import remote_completion_cache as rcc

    now = datetime.now(tz=timezone.utc)
    rcc.store_reservations("carol", [_res("r2", start=_ago(1), end=_ahead(1))], now)
    monkeypatch.setattr(
        "otto.reservations.factory.build_reservation_gate",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("backend built on cache hit")),
    )
    assert rc._reservation_allows(_chain()) is False


def test_required_for_is_scoped_to_the_fleet_of_interest(monkeypatch, tmp_path):
    """Completion demands what the COMMAND would, not the whole lab.

    Spec 2026-08-28 three-level-reservations §5.

    Deliberately not on ``gate_env``: that fixture stubs ``_required_for``
    itself, so it cannot say anything about what ``_required_for`` computes.
    Mutation: drop the ``host_ids=`` argument in ``_required_for`` and this
    goes red with ``slot-2`` — the resource on the host no project declared.
    """
    from tests._fixtures.fleet import _lab as fleet_lab
    from tests._fixtures.fleet import _project

    lab = fleet_lab(("slot1", "rig"), ("slot2", "rig"))
    lab.hosts["slot1"].resources = frozenset({"slot-1"})
    lab.hosts["slot2"].resources = frozenset({"slot-2"})
    project = _project(tmp_path, "r1", labs=["rig"], hosts=["slot1"])
    patch_bootstrap(monkeypatch, [project])
    monkeypatch.setattr("otto.session.lab.build_lab", lambda projects, labs, **_kw: lab)

    assert rc._required_for(_chain(labs=("rig",))) == {"slot-1"}


def test_required_for_drops_the_hosts_of_an_excluded_project(monkeypatch, tmp_path):
    """A TAB under ``-E r2`` demands what the run would: ``r2``'s host is out of play.

    Without the switch the same chain demands both slots, so the narrowing is
    the switch's doing.
    """
    from tests._fixtures.fleet import _lab as fleet_lab
    from tests._fixtures.fleet import _project

    lab = fleet_lab(("slot1", "rig"), ("slot2", "rig"))
    lab.hosts["slot1"].resources = frozenset({"slot-1"})
    lab.hosts["slot2"].resources = frozenset({"slot-2"})
    projects = [
        _project(tmp_path, "r1", labs=["rig"], hosts=["slot1"]),
        _project(tmp_path, "r2", labs=["rig"], hosts=["slot2"]),
    ]
    patch_bootstrap(monkeypatch, projects)
    monkeypatch.setattr("otto.session.lab.build_lab", lambda projects, labs, **_kw: lab)

    assert rc._required_for(_chain(labs=("rig",), host_id="")) == {"slot-1", "slot-2"}
    excluded = _chain(labs=("rig",), host_id="", exclude_projects=["r2"])
    assert rc._required_for(excluded) == {"slot-1"}


def test_required_for_adds_the_targeted_host_when_it_is_outside_the_fleet(monkeypatch, tmp_path):
    """A TAB about to contact ``slot2`` demands ``slot2``'s slot, fleet or no fleet.

    ``otto host <id>`` is unscoped by design, and ``_load_host`` connects to
    exactly ``chain.host_id`` — so scoping the requirement to the declared
    fleet alone would let completion open a session to a host whose slot
    nobody holds. The fleet here declares ``slot1`` only; the chain targets
    ``slot2``.

    Red before the named-host union: the requirement came back ``{'slot-1'}``
    and ``slot-2`` was never demanded.
    """
    from tests._fixtures.fleet import _lab as fleet_lab
    from tests._fixtures.fleet import _project

    lab = fleet_lab(("slot1", "rig"), ("slot2", "rig"))
    lab.hosts["slot1"].resources = frozenset({"slot-1"})
    lab.hosts["slot2"].resources = frozenset({"slot-2"})
    project = _project(tmp_path, "r1", labs=["rig"], hosts=["slot1"])
    patch_bootstrap(monkeypatch, [project])
    monkeypatch.setattr("otto.session.lab.build_lab", lambda projects, labs, **_kw: lab)

    assert rc._required_for(_chain(labs=("rig",), host_id="slot2")) == {"slot-1", "slot-2"}


def test_required_for_ignores_a_target_the_lab_does_not_hold(monkeypatch, tmp_path):
    """An id outside the lab is dropped, not walked: a dead TAB explains nothing.

    ``required_resource_origins`` raises ``ValueError`` on an id the lab does
    not contain, and ``remote_path_completer``'s catch-all would turn that into
    an empty completion with no message anywhere. A typo must leave the fleet's
    requirement standing.

    Mutation: drop the ``if host is not None`` filter on the resolved names and
    this goes red with ``AttributeError: 'NoneType' object has no attribute
    'id'``.
    """
    from tests._fixtures.fleet import _lab as fleet_lab
    from tests._fixtures.fleet import _project

    lab = fleet_lab(("slot1", "rig"), ("slot2", "rig"))
    lab.hosts["slot1"].resources = frozenset({"slot-1"})
    project = _project(tmp_path, "r1", labs=["rig"], hosts=["slot1"])
    patch_bootstrap(monkeypatch, [project])
    monkeypatch.setattr("otto.session.lab.build_lab", lambda projects, labs, **_kw: lab)

    assert rc._required_for(_chain(labs=("rig",), host_id="typo9")) == {"slot-1"}


def test_required_for_adds_the_hop_when_it_is_outside_the_fleet(monkeypatch, tmp_path):
    """The ``--hop`` is a named host too — ``_load_host`` opens a jump through it.

    The target here is IN the fleet and the hop is not, which is the shape that
    makes the point: reaching a host you hold through a jump box you do not
    hold is still using the jump box.

    Red before the hop joined the union: the requirement came back
    ``{'slot-1'}``.
    """
    from tests._fixtures.fleet import _lab as fleet_lab
    from tests._fixtures.fleet import _project

    lab = fleet_lab(("slot1", "rig"), ("slot2", "rig"))
    lab.hosts["slot1"].resources = frozenset({"slot-1"})
    lab.hosts["slot2"].resources = frozenset({"slot-2"})
    project = _project(tmp_path, "r1", labs=["rig"], hosts=["slot1"])
    patch_bootstrap(monkeypatch, [project])
    monkeypatch.setattr("otto.session.lab.build_lab", lambda projects, labs, **_kw: lab)

    chain = rc._ChainParams(host_id="slot1", hop="slot2", term=None, labs=["rig"], holder="carol")
    assert rc._required_for(chain) == {"slot-1", "slot-2"}


def test_required_for_under_an_empty_declared_fleet_returns_the_lab_level_set(
    monkeypatch, tmp_path
):
    """A completion must never abort: zero hosts in play is an answer, not a refusal.

    ``remote_path_completer``'s catch-all would swallow a ``ProjectScopeError``
    into ``[]``, so the failure would be an unexplained dead TAB rather than a
    traceback — which is exactly why the read has to be non-raising here rather
    than merely survivable.

    Mutation: pass ``require_nonempty=True`` at ``_required_for``'s
    ``admissible_ids`` call and this goes red with ``ProjectScopeError``.
    """
    from tests._fixtures.fleet import _lab as fleet_lab
    from tests._fixtures.fleet import _project

    lab = fleet_lab(("slot1", "rig"), ("slot2", "rig"))
    lab.resources = {"rack-1"}
    lab.hosts["slot1"].resources = frozenset({"slot-1"})
    project = _project(tmp_path, "r1", labs=["rig"], hosts=["nothing-matches"])
    patch_bootstrap(monkeypatch, [project])
    monkeypatch.setattr("otto.session.lab.build_lab", lambda projects, labs, **_kw: lab)

    assert rc._required_for(_chain(labs=("rig",))) == {"rack-1"}


def test_required_for_judges_a_named_container_on_the_runner_like_the_runner(monkeypatch):
    """Naming a container on the built-in runner demands what naming the runner does.

    Neither is ever a host in play: the derived set leaves the runner side out,
    so the named-host exemption must use the same rule, as the command gate's
    ``check_hosts`` does. Otherwise a TAB on the container demands its own
    slot while the command it completes would not.

    Red before: the container's chain came back ``{'rack-1', 'slot-api'}``.
    """
    from otto.host.docker_host import DockerContainerHost
    from otto.labs.loader import Lab
    from tests._fixtures.fleet import add_builtin_local

    lab = add_builtin_local(Lab(name="rig"))
    container = DockerContainerHost(
        parent=lab.hosts["local"],
        container_id="cid-api",
        project="r1",
        service="api",
        compose_project="otto-r1",
    )
    container.resources = frozenset({"slot-api"})
    lab.add_host(container)
    lab.resources = {"rack-1"}  # a lab-level requirement, so each answer is non-empty
    patch_bootstrap(monkeypatch, [])
    monkeypatch.setattr("otto.session.lab.build_lab", lambda projects, labs, **_kw: lab)

    as_runner = rc._required_for(_chain(labs=("rig",), host_id="local"))
    as_container = rc._required_for(_chain(labs=("rig",), host_id=container.id))
    assert as_runner == {"rack-1"}
    assert as_container == as_runner


def test_gate_never_skips_under_dash_r(monkeypatch, gate_env):
    """-R must not reach the completion gate: the backend is always constructed."""
    seen = {}

    def _build(projects, *, holder, skip_reservation_check, cwd_fallback):
        seen["skip"] = skip_reservation_check
        return SimpleNamespace(backend=_Backend([_res("r1")]))

    monkeypatch.setattr("otto.reservations.factory.build_reservation_gate", _build)
    assert rc._reservation_allows(_chain()) is True
    assert seen["skip"] is False


####################
#  Owner ruling: the reservation cache is completion-only
####################


def test_reservation_cache_is_completion_only():
    """Owner ruling: only the completion path may import the reservation cache."""
    import ast
    import pathlib

    src = pathlib.Path(otto.__file__).parent
    offenders = []
    for py in src.rglob("*.py"):
        rel = py.relative_to(src).as_posix()
        if rel in ("cli/remote_completion.py", "config/remote_completion_cache.py"):
            continue
        for node in ast.walk(ast.parse(py.read_text())):
            if isinstance(node, ast.ImportFrom) and "remote_completion_cache" in (
                node.module or ""
            ):
                names = {a.name for a in node.names}
                offenders.append(f"{rel}: {sorted(names)}")
            elif isinstance(node, ast.Import) and any(
                "remote_completion_cache" in a.name for a in node.names
            ):
                # `import otto.config.remote_completion_cache`
                offenders.append(rel)
            elif isinstance(node, ast.ImportFrom) and any(
                a.name == "remote_completion_cache" for a in node.names
            ):
                # `from ..config import remote_completion_cache`
                offenders.append(rel)
    assert offenders == []


####################
#  The live listing
####################


class _ExecHost:
    """A host whose exec seam is scripted; records the command and the close."""

    term = "ssh"
    id = "dut1"

    def __init__(self, result=None, delay=0.0):
        self._result = result
        self._delay = delay
        self.cmds = []
        self.timeouts = []
        self.closed = 0

    async def exec(self, cmd, timeout=None, log=None):
        self.cmds.append((cmd, log))
        self.timeouts.append(timeout)
        if self._delay:
            await asyncio.sleep(self._delay)
        return self._result

    async def close(self):
        self.closed += 1


def test_live_listing_parses_a_successful_exec():
    host = _ExecHost(CommandResult(status=Status.Success, output="logs/\napp.bin\n", command="ls"))
    assert rc._live_listing(host, "/var") == [
        ListingEntry(name="logs", is_dir=True),
        ListingEntry(name="app.bin", is_dir=False),
    ]
    assert host.cmds[0][0] == listing_command("/var")
    assert host.closed == 1


def test_live_listing_is_redacted_from_every_sink():
    """NEVER, not QUIET: QUIET still writes the command I/O to verbose.log."""
    from otto.logger.mode import LogMode

    host = _ExecHost(CommandResult(status=Status.Success, output="", command="ls"))
    rc._live_listing(host, "/var")
    assert host.cmds[0][1] is LogMode.NEVER


def test_live_listing_signals_a_failed_exec_as_none():
    """None, not [] — a failure must be distinguishable from an empty directory."""
    host = _ExecHost(CommandResult(status=Status.Failed, output="junk\n", command="ls", retcode=2))
    assert rc._live_listing(host, "/nope") is None


def test_live_listing_returns_empty_list_for_a_genuinely_empty_directory():
    host = _ExecHost(CommandResult(status=Status.Success, output="", command="ls"))
    assert rc._live_listing(host, "/empty") == []


def test_live_listing_passes_the_deadline_to_exec():
    """`wait_for` is the backstop; the host layer gets to unwind on its own terms."""
    host = _ExecHost(CommandResult(status=Status.Success, output="", command="ls"))
    rc._live_listing(host, "/var")
    assert host.timeouts == [rc.LIST_DEADLINE_SECONDS]


def test_live_listing_closes_the_connection_when_exec_times_out(monkeypatch):
    monkeypatch.setattr(rc, "LIST_DEADLINE_SECONDS", 0.01)
    host = _ExecHost(CommandResult(status=Status.Success, output="", command="ls"), delay=5.0)
    # asyncio.TimeoutError is only an alias of the builtin from 3.11 on.
    with pytest.raises(asyncio.TimeoutError):
        rc._live_listing(host, "/var")
    assert host.closed == 1


def test_live_listing_deadline_failure_reaches_the_user_as_no_completions(monkeypatch):
    monkeypatch.setattr(rc, "LIST_DEADLINE_SECONDS", 0.01)
    host = _ExecHost(CommandResult(status=Status.Success, output="", command="ls"), delay=5.0)
    monkeypatch.setattr(rc, "_load_host", lambda chain: (host, object()))
    monkeypatch.setattr(rc, "_reservation_allows", lambda chain: True)
    monkeypatch.setattr(rc, "_cached_listing_for", lambda host_id, directory: None)
    monkeypatch.setattr(rc, "_release_context", lambda token: None)
    assert rc.remote_path_completer(_ctx(), "/var/") == []


def test_live_listing_runs_under_the_lifecycle_not_a_bare_asyncio_run(monkeypatch):
    """The house rule (tests/unit/test_no_bare_asyncio_run.py) asserted behaviourally.

    Also pins the teardown deadline: a completion process must not hold the
    shell for otto's 10s command default while a connection refuses to die.
    """
    from otto import lifecycle

    seen = {}
    real = lifecycle.run_command

    def _spy(coro, **kwargs):
        seen.update(kwargs)
        return real(coro, **kwargs)

    monkeypatch.setattr(lifecycle, "run_command", _spy)
    host = _ExecHost(CommandResult(status=Status.Success, output="logs/\n", command="ls"))
    assert rc._live_listing(host, "/var") == [ListingEntry(name="logs", is_dir=True)]
    assert seen == {"teardown_deadline": rc.LIST_DEADLINE_SECONDS}


def test_live_listing_lets_the_command_boundary_close_the_connection():
    """``run_command``'s cleanup boundary closes the hosts registered on the
    command loop, context or not, so a host that connected on that loop is
    closed at loop exit as well as explicitly (belt and suspenders). A bare
    ``asyncio.run`` would close it once, never sweeping."""
    from tests._fixtures.registry import register_duck

    class _ClaimingHost(_ExecHost):
        async def exec(self, cmd, timeout=None, log=None):
            # What a real host's loop claim does on its first connection.
            register_duck(self, asyncio.get_running_loop())
            return await super().exec(cmd, timeout=timeout, log=log)

    host = _ClaimingHost(CommandResult(status=Status.Success, output="", command="ls"))
    assert rc._live_listing(host, "/var") == []
    assert host.closed == 2, "expected the explicit close AND the loop's sweep"


def _interrupt_run_command(monkeypatch):
    """Make ``run_command`` answer with ``SystemExit(130)``, as a ^C does.

    Patched at the lifecycle seam rather than raised from inside the coroutine:
    a ``SystemExit`` raised *in a Task* is hard-aborted by asyncio itself (the
    loop unwinds mid-run, leaving tasks destroyed) — that is not the path a
    real interrupt takes. ``run_command`` catches ``_InterruptedCommand`` after
    its sweep and raises ``SystemExit(128 + signum)`` from the outside, which
    is exactly what this stub reproduces.
    """
    from otto import lifecycle

    def _interrupted(coro, **kwargs):
        coro.close()  # the real path never leaves the coroutine un-awaited either
        raise SystemExit(130)

    monkeypatch.setattr(lifecycle, "run_command", _interrupted)


def test_live_listing_degrades_an_interrupt_to_no_listing(monkeypatch):
    """``run_command`` answers a signal with ``SystemExit`` — a BaseException the
    completer's catch-all does not catch. The narrow guard turns it into
    "no listing", i.e. no completions, never a traceback mid-TAB."""
    _interrupt_run_command(monkeypatch)
    assert rc._live_listing(_ExecHost(None), "/var") is None


def test_interrupt_during_completion_reaches_the_user_as_no_completions(monkeypatch):
    """The same, end to end at the completer level: SystemExit degrades to []."""
    _interrupt_run_command(monkeypatch)
    monkeypatch.setattr(rc, "_load_host", lambda chain: (_ExecHost(None), object()))
    monkeypatch.setattr(rc, "_reservation_allows", lambda chain: True)
    monkeypatch.setattr(rc, "_cached_listing_for", lambda host_id, directory: None)
    monkeypatch.setattr(rc, "_release_context", lambda token: None)
    stored = []
    monkeypatch.setattr(
        rc, "_store_listing_for", lambda host_id, directory, entries: stored.append(directory)
    )
    assert rc.remote_path_completer(_ctx(), "/var/") == []
    assert stored == [], "an interrupted listing must not be cached"


def test_live_listing_swallows_a_failing_close():
    class _BadClose(_ExecHost):
        async def close(self):
            raise RuntimeError("connection already gone")

    host = _BadClose(CommandResult(status=Status.Success, output="logs/\n", command="ls"))
    assert rc._live_listing(host, "/var") == [ListingEntry(name="logs", is_dir=True)]


####################
#  What reaches the cache, and what reaches the terminal
####################


@pytest.fixture
def real_listing_cache(monkeypatch, tmp_path):
    """Wire the sidecar cache to tmp_path and leave the store/read seams REAL.

    The completer tests above stub `_store_listing_for`; these ones must not,
    because the whole question is what ends up in the cache file.
    """
    main = tmp_path / ".otto" / "completion_cache.json"
    main.parent.mkdir(parents=True)
    monkeypatch.setattr("otto.config.completion_cache._cache_path", lambda: main)
    monkeypatch.setattr(rc, "_reservation_allows", lambda chain: True)
    monkeypatch.setattr(rc, "_release_context", lambda token: None)
    return main


def _cached(directory):
    from otto.config.remote_completion_cache import cached_listing

    return cached_listing("dut1", directory, datetime.now(tz=timezone.utc))


def test_failed_listing_is_not_cached(monkeypatch, real_listing_cache):
    """A transient `ls` failure must not poison the directory for the whole TTL."""
    host = _ExecHost(CommandResult(status=Status.Failed, output="", command="ls", retcode=2))
    monkeypatch.setattr(rc, "_load_host", lambda chain: (host, object()))
    assert rc.remote_path_completer(_ctx(), "/var/") == []
    assert _cached("/var") is None


def test_genuinely_empty_directory_is_cached_as_empty(monkeypatch, real_listing_cache):
    """The counterpart: a successful empty listing IS cached, as []."""
    host = _ExecHost(CommandResult(status=Status.Success, output="", command="ls"))
    monkeypatch.setattr(rc, "_load_host", lambda chain: (host, object()))
    assert rc.remote_path_completer(_ctx(), "/var/") == []
    assert _cached("/var") == []


def test_successful_listing_is_cached(monkeypatch, real_listing_cache):
    host = _ExecHost(CommandResult(status=Status.Success, output="logs/\n", command="ls"))
    monkeypatch.setattr(rc, "_load_host", lambda chain: (host, object()))
    assert rc.remote_path_completer(_ctx(), "/var/") == ["/var/logs/"]
    assert _cached("/var") == [ListingEntry(name="logs", is_dir=True)]


NEVER_PRINTS_PROGRAM = """
import logging, sys
from types import SimpleNamespace

from otto.cli import remote_completion as rc
from otto.config.remote_completion_cache import ListingEntry

# The premise of the whole test: a real completion process has no logging
# configured, so the root logger is bare and logging.lastResort is live. If a
# future import chain starts installing a root handler this assert fails
# loudly rather than letting the test go quietly vacuous.
assert logging.getLogger().handlers == [], logging.getLogger().handlers

# Deliberately a THIRD-PARTY logger. `otto` carries a library-citizen
# NullHandler from import (src/otto/__init__.py), so its own records never
# reach lastResort; asyncssh -- which is what actually runs underneath the
# completer's exec -- has no handler and propagates straight to the bare root.
assert logging.getLogger("asyncssh").handlers == []


def _warn_then_list(host, directory):
    logging.getLogger("asyncssh").warning("connection reset by peer")
    logging.getLogger("otto.host").warning("connection retried")
    return [ListingEntry("logs", True)]


rc._load_host = lambda chain: (SimpleNamespace(term="ssh", id="dut1"), object())
rc._reservation_allows = lambda chain: True
rc._cached_listing_for = lambda host_id, directory: None
rc._store_listing_for = lambda host_id, directory, entries: None
rc._release_context = lambda token: None
rc._live_listing = _warn_then_list

import click

from otto.cli.invoke import OTTO_ROOT_ATTR

root_command = click.Group("otto")
setattr(root_command, OTTO_ROOT_ATTR, True)
root = click.Context(root_command, info_name="otto")
root.params = {"labs": ["unix"], "holder": None}
group = click.Context(click.Group("host"), parent=root, info_name="host")
group.params = {"host_id": "dut1"}
leaf = click.Context(click.Command("get"), parent=group, info_name="get")
got = rc.remote_path_completer(leaf, "/var/")
assert got == ["/var/logs/"], got
"""


def test_a_warning_logged_during_completion_never_reaches_the_terminal(tmp_path):
    """The reachable print: unconfigured logging + a WARNING = lastResort -> stderr.

    Must run in a subprocess. Under pytest the logging plugin keeps handlers on
    both the root and the ``otto`` logger for the whole test call, so
    ``lastResort`` can never fire and an in-process capsys assertion of this
    would be vacuous no matter how the fixture is written. Only a genuinely
    unconfigured interpreter reproduces the TAB-time conditions.
    """
    proc = subprocess.run(
        [sys.executable, "-c", NEVER_PRINTS_PROGRAM],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=60,
        check=False,  # the assertion below reports proc.stderr, which `check` would hide
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""
    assert proc.stdout == ""


def test_silenced_installs_a_root_handler_and_removes_it_again():
    """The mechanism behind the subprocess test, asserted directly."""
    import logging

    root = logging.getLogger()
    before = root.handlers[:]
    with rc._silenced():
        added = [h for h in root.handlers if h not in before]
        assert len(added) == 1
        assert isinstance(added[0], logging.NullHandler)
    assert root.handlers == before


def test_silenced_restores_the_handler_list_when_the_body_raises():
    import logging

    root = logging.getLogger()
    before = root.handlers[:]
    with pytest.raises(RuntimeError), rc._silenced():
        raise RuntimeError("boom")
    assert root.handlers == before


def test_completer_prints_nothing_on_the_happy_path(monkeypatch, capsys):
    """Catches a stray print/rich write; the lastResort case needs the subprocess test."""
    _patch_happy(monkeypatch, [ListingEntry("logs", True)])
    assert rc.remote_path_completer(_ctx(), "/var/") == ["/var/logs/"]
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_completer_prints_nothing_when_the_listing_fails(monkeypatch, capsys):
    _patch_happy(monkeypatch, [])
    monkeypatch.setattr(
        rc, "_live_listing", lambda host, directory: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    assert rc.remote_path_completer(_ctx(), "/var/") == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_failed_listing_is_never_handed_to_the_cache(monkeypatch, real_listing_cache):
    """Asserted on the call: `store_listing(None)` would also raise its way to no entry."""
    stored = []
    host = _ExecHost(CommandResult(status=Status.Failed, output="", command="ls", retcode=2))
    monkeypatch.setattr(rc, "_load_host", lambda chain: (host, object()))
    monkeypatch.setattr(
        rc,
        "_store_listing_for",
        lambda host_id, directory, entries: stored.append((host_id, directory, entries)),
    )
    assert rc.remote_path_completer(_ctx(), "/var/") == []
    assert stored == []


def _opted_out_leaf() -> None:
    """A host verb that opted out of project scope."""


_opted_out_leaf.__cli_scoped__ = False  # ty: ignore[missing-attribute] — the scope switch, set as a plugin sets it


def test_the_chain_carries_the_leafs_own_scope_verdict():
    """The verdict is the leaf's, read as dispatch reads it (#1410)."""
    assert rc._collect_chain_params(_ctx()).scoped is True
    leaf = _ctx()
    leaf.command.callback = _opted_out_leaf
    assert rc._collect_chain_params(leaf).scoped is False


@pytest.mark.parametrize("scoped", [True, False], ids=["ordinary", "opted-out"])
def test_an_out_of_scope_target_resolves_for_an_opted_out_verb_only(tmp_path, monkeypatch, scoped):
    """``h2`` is in the lab but no project targets it: only an opted-out verb's TAB reaches it.

    The lookup context carries the chain's verdict, so completion refuses only
    what dispatch would refuse (#1410).
    """
    from otto.config.scope import HostOutOfScopeError
    from otto.run_context import new_run_context
    from tests._fixtures.bootstrap_seam import fake_bootstrap_result
    from tests._fixtures.fleet import _lab, _project

    lab = _lab(("h1", "a"), ("h2", "a"))
    projects = [_project(tmp_path, "r1", labs=["a"], hosts=["h1"])]
    monkeypatch.setattr("otto.declared.get_projects", lambda: projects)
    monkeypatch.setattr("otto.session.lab.build_lab", lambda projects, labs, **_kw: lab)
    monkeypatch.setattr(
        "otto.run_context.new_run_context",
        lambda **kw: new_run_context(**{**kw, "bootstrap": fake_bootstrap_result(projects)}),
    )
    target = rc._ChainParams(
        host_id="h2", hop="", term=None, labs=["a"], holder=None, scoped=scoped
    )
    if scoped:
        with pytest.raises(HostOutOfScopeError):
            rc._load_host(target)
        return
    host, token = rc._load_host(target)
    rc._release_context(token)
    assert host.id == "h2"
