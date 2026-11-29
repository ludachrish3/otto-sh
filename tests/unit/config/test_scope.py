"""project_targets is the ONLY membership logic (spec §5); these pin its semantics."""

import re
import textwrap

import pytest
from pydantic import ValidationError

from otto.config.project import Project
from otto.config.scope import (
    DroppedProject,
    InactiveReason,
    Participation,
    ProjectScopeConfig,
    ScopeSelection,
    active,
    announce_dropped,
    applies_to_any,
    applies_to_lab,
    host_targeted,
    inactive_reason,
    not_searched_line,
    participating,
    pre_lab_inactive_reason,
    pre_lab_reason_record,
    project_targets,
    resolve_scopes,
    scoped_ids,
    scopes_of,
    switched_off,
    union_admits,
)
from otto.context import OttoContext
from otto.host.element import Element
from otto.labs.loader import Lab
from tests._fixtures.bootstrap_seam import fake_bootstrap_result, seed_scope_verdicts
from tests._fixtures.project_scaffold import make_project
from tests._fixtures.scoping import verdict


def _cfg(labs, hosts=(".*",)):
    return ProjectScopeConfig(
        lab_patterns=[re.compile(p) for p in labs],
        host_patterns=[re.compile(p) for p in hosts],
    )


class _Untouchable:
    """A host that fails the test on any attribute read, ``id`` and ``parent`` included."""

    def __getattribute__(self, name):
        raise AssertionError(f"an undeclared verdict read host.{name}")


def test_host_targeted_undeclared_reads_no_attribute():
    """No declaration admits a host before reading anything off it.

    Load-bearing, not an optimization: hosts built before scoping carry no
    ``source_lab``, and a world with zero declarations must not demand one.
    The three functions driven over it (``resolve_scopes``, ``union_admits``
    and ``scoped_ids``) inherit the short-circuit rather than restating it.
    The walk's real base set reads more (each host's type and ``parent``, to
    find the built-in runner), so it is not driven here.
    """
    host = _Untouchable()
    plain = type("P", (), {"name": "plain", "root": "/p", "project_scope": None})()

    assert host_targeted(None, host)
    scopes = resolve_scopes([plain], ["a"], {"h": host})
    assert scopes["plain"].universe == frozenset({"h"})
    assert union_admits(host, scopes, exclude_projects=())
    assert scoped_ids({"h": host}, scopes, None) == {"h"}
    assert scoped_ids({"h": host}, scopes, "plain") == {"h"}


def test_fullmatch_not_search_on_lab_names():
    # `bench` must NOT match `bench-overflow` — fullmatch, not substring (D6).
    assert project_targets(_cfg(["bench"]), "bench", "h1")
    assert not project_targets(_cfg(["bench"]), "bench-overflow", "h1")


def test_fullmatch_not_search_on_host_ids():
    cfg = _cfg([".*"], hosts=["host-1"])
    assert project_targets(cfg, "lab", "host-1")
    assert not project_targets(cfg, "lab", "host-10")


def test_host_patterns_or_together():
    cfg = _cfg([".*"], hosts=["sensor-.*", r"gw-\d+"])
    assert project_targets(cfg, "lab", "sensor-3")
    assert project_targets(cfg, "lab", "gw-7")
    assert not project_targets(cfg, "lab", "camera-1")


def test_both_axes_must_pass():
    cfg = _cfg(["tech-.*"], hosts=["sensor-.*"])
    assert project_targets(cfg, "tech-1", "sensor-1")
    assert not project_targets(cfg, "other", "sensor-1")  # lab fails
    assert not project_targets(cfg, "tech-1", "gw-1")  # host fails


def test_none_scope_targets_everything():
    # An undeclared project scopes nothing out (fallback feeds off this).
    assert project_targets(None, "any-lab", "any-host")


def test_no_lab_patterns_targets_nothing():
    # `[project]` with only host_patterns admits no lab: an empty pattern list
    # cannot fullmatch anything. D2's bootstrap check is what turns that into a
    # loud error; the predicate itself stays total and silent.
    assert not project_targets(_cfg([], hosts=[".*"]), "any-lab", "any-host")


def test_from_spec_compiles_both_axes():
    from otto.models.settings import ProjectScopeSpec

    spec = ProjectScopeSpec.model_validate(
        {"lab_patterns": ["tech-.*"], "host_patterns": [r"gw-\d+"]}
    )
    cfg = ProjectScopeConfig.from_spec(spec)
    assert project_targets(cfg, "tech-1", "gw-2")
    assert not project_targets(cfg, "tech-1", "gw-x")


def test_from_spec_none_lab_patterns_compiles_to_empty():
    # `lab_patterns` unset is not "match all" — from_spec must not invent one.
    from otto.models.settings import ProjectScopeSpec

    spec = ProjectScopeSpec.model_validate({})
    cfg = ProjectScopeConfig.from_spec(spec)
    assert cfg.lab_patterns == []
    assert not project_targets(cfg, "any-lab", "any-host")


def _project(tmp_path, settings_body=""):
    sut = make_project(tmp_path / "proj", name="tmp_project", extra=textwrap.dedent(settings_body))
    return Project(root=sut)


def test_project_without_project_block_has_no_scope(tmp_path):
    # No `[project]` ⇒ None, which project_targets reads as "targets everything".
    assert _project(tmp_path).project_scope is None


def test_the_project_block_compiles_into_scope(tmp_path):
    project = _project(
        tmp_path,
        """
        [project]
        lab_patterns = ["tech-.*"]
        host_patterns = ["sensor-.*", 'gw-\\d+']  # TOML literal string: keeps the backslash
        """,
    )

    assert project.project_scope is not None
    assert project_targets(project.project_scope, "tech-1", "gw-7")
    assert not project_targets(project.project_scope, "tech-1", "camera-1")
    assert not project_targets(project.project_scope, "bench", "gw-7")


def test_the_project_block_defaults_host_patterns_to_all(tmp_path):
    project = _project(
        tmp_path,
        """
        [project]
        lab_patterns = ["bench"]
        """,
    )

    assert project.project_scope is not None
    assert project_targets(project.project_scope, "bench", "anything-at-all")
    assert not project_targets(project.project_scope, "bench-overflow", "anything-at-all")


BAD_LAB_PATTERN = """
    [project]
    lab_patterns = ["("]
    """


def test_project_invalid_pattern_fails_the_parse(tmp_path, monkeypatch):
    """A bad regex must fail settings parse, not surface later as a silent non-match.

    Second leg: and the failure must reach the user carrying the project it came
    from. Pydantic names the FIELD (``project.lab_patterns``) and nothing else,
    which in a fleet of a dozen projects leaves the reader hunting; bootstrap's
    phase-1 project-load containment is what supplies the frame. The identity it
    can name is the ``root`` — the parse died before ``name`` was read out of
    the same file — so the directory, not the declared name, is what is pinned
    (they are deliberately different here so the assertion cannot pass on the
    wrong one).
    """
    with pytest.raises(ValidationError, match="lab_patterns"):
        _project(tmp_path, BAD_LAB_PATTERN)

    from otto import bootstrap as bs

    sut = make_project(
        tmp_path / "sensor-fleet-project", name="sensors", extra=textwrap.dedent(BAD_LAB_PATTERN)
    )
    monkeypatch.setenv("OTTOPATH", str(sut))
    bs.invalidate()  # a prior test's cached discovery would answer instead
    (surfaced,) = bs.bootstrap().errors  # what `otto <anything>` prints at startup
    assert "sensor-fleet-project" in str(surfaced)
    assert "lab_patterns" in str(surfaced)


# --------------------------------------------------------------------------
# Resolver (spec §5) and its D3 verdicts.
#
# Real ``Project`` objects and real hosts throughout: the resolver's whole job is
# to read what settings parsing and lab loading produced, so a hand-built stub
# of either would pin the stub's shape rather than the chain's.
# --------------------------------------------------------------------------


def _toml_list(patterns):
    # TOML literal strings (single quotes) keep backslashes verbatim — a
    # double-quoted `gw-\d+` would arrive as an escape error, not a regex.
    return "[" + ", ".join(f"'{p}'" for p in patterns) + "]"


def _scoped_project(tmp_path, name, *, labs=None, hosts=None):
    """A real ``Project`` whose ``[project]`` block declares *labs* / *hosts*."""
    body = ""
    if labs is not None or hosts is not None:
        lines = ["[project]"]
        if labs is not None:
            lines.append(f"lab_patterns = {_toml_list(labs)}")
        if hosts is not None:
            lines.append(f"host_patterns = {_toml_list(hosts)}")
        body = "\n".join(lines)
    sut = make_project(tmp_path / name, name=name, extra=body)
    return Project(root=sut)


def _fleet(*pairs):
    """``{host_id: host}`` from ``(element, lab)`` pairs, stamped by the factory."""
    from otto.host.factory import create_host_from_dict

    hosts = {}
    for index, (element, lab_name) in enumerate(pairs, start=1):
        host = create_host_from_dict(
            {
                "os_type": "unix",
                "ip": f"10.0.0.{index}",
                "creds": [{"login": "admin", "password": "admin"}],
            },
            lab_name=lab_name,
            element=Element(name=element),
        )
        hosts[host.id] = host
    return hosts


def test_declared_and_matching_labs_scopes_to_the_matching_subset(tmp_path):
    from otto.config.scope import resolve_scopes

    project = _scoped_project(tmp_path, "sensors", labs=["tech-.*"])
    hosts = _fleet(("gw-1", "tech-1"), ("sensor-1", "bench"))

    scope = resolve_scopes([project], ["tech-1", "bench"], hosts)["sensors"]

    assert scope.project_name == "sensors"
    assert scope.declared is True
    assert scope.excluded is False
    assert scope.applicable_labs == frozenset({"tech-1"})
    assert scope.universe == frozenset({"gw-1"})


def test_declared_zero_applicable_labs_is_excluded(tmp_path):
    # D3's dependency-exclusion / current-abort condition, as a flag.
    from otto.config.scope import resolve_scopes

    project = _scoped_project(tmp_path, "sensors", labs=["sensor-fleet"])

    scope = resolve_scopes([project], ["bench"], _fleet(("sensor-1", "bench")))["sensors"]

    assert scope.excluded is True
    assert scope.applicable_labs == frozenset()
    assert scope.universe == frozenset()


def test_declared_labs_with_zero_matching_hosts_is_not_excluded(tmp_path):
    # The lab applies, so the project is NOT out of scope for this run — its
    # universe is merely empty, which is a different verdict with a different
    # message. Collapsing the two would tell a user to load another lab when
    # the lab was right and the host pattern was wrong.
    from otto.config.scope import resolve_scopes

    project = _scoped_project(tmp_path, "sensors", labs=["bench"], hosts=[r"gw-\d+"])

    scope = resolve_scopes([project], ["bench"], _fleet(("sensor-1", "bench")))["sensors"]

    assert scope.excluded is False
    assert scope.applicable_labs == frozenset({"bench"})
    assert scope.universe == frozenset()


def test_undeclared_project_feeds_the_whole_lab_fallback(tmp_path):
    # §6's fallback: a project with no `[project]` scopes nothing out, so its
    # universe is every loaded host — that set is what the fallback iterates.
    from otto.config.scope import resolve_scopes

    project = _scoped_project(tmp_path, "plain")
    hosts = _fleet(("gw-1", "tech-1"), ("sensor-1", "bench"))

    scope = resolve_scopes([project], ["tech-1", "bench"], hosts)["plain"]

    assert scope.declared is False
    assert scope.excluded is False
    assert scope.applicable_labs == frozenset({"tech-1", "bench"})
    assert scope.universe == frozenset(hosts)


def test_partial_match_in_a_two_lab_combo_keeps_only_the_matching_component(tmp_path):
    # `otto -l a+b` loads one composite Lab whose components are ["a", "b"];
    # a project declaring only `a` applies to that component alone, and the host
    # from `b` stays out even though `host_patterns` would admit it.
    from otto.config.scope import resolve_scopes

    project = _scoped_project(tmp_path, "sensors", labs=["a"], hosts=[".*"])
    hosts = _fleet(("h-a", "a"), ("h-b", "b"))

    scope = resolve_scopes([project], ["a", "b"], hosts)["sensors"]

    assert scope.applicable_labs == frozenset({"a"})
    assert scope.universe == frozenset({"h-a"})


def test_exclude_ids_removes_a_host_the_patterns_admit(tmp_path):
    """The built-in ``local`` leaves every universe — by the caller's list, not by name.

    Both legs on purpose: the first INJECTS the hostile condition (``.*`` over
    a lab that holds ``local`` really does admit it), so the second proves
    ``exclude_ids`` is what removes it. Without the first leg the assertion
    would pass just as well against a resolver that never saw the host.

    Why the mechanism is a caller-supplied id set rather than a check for the
    built-in runner in here: ``otto.config`` must not import ``otto.host``, and
    the runner's ``source_lab`` stamp is CLI-order-dependent under ``-l a+b``,
    so keying its membership on that stamp would make ``a+b`` and ``b+a``
    resolve differently. The list is the one the real caller passes,
    ``builtin_ids``, which judges the runner by identity.
    """
    from otto.config.scope import resolve_scopes
    from otto.host.builtin_hosts import BUILTIN_LOCAL_HOST_ID, builtin_ids, make_builtin_local_host

    project = _scoped_project(tmp_path, "sensors", labs=["bench"], hosts=[".*"])
    local = make_builtin_local_host()
    local.source_lab = "bench"
    hosts = {**_fleet(("sensor-1", "bench")), local.id: local}

    admitted = resolve_scopes([project], ["bench"], hosts)["sensors"]
    assert BUILTIN_LOCAL_HOST_ID in admitted.universe

    scoped = resolve_scopes([project], ["bench"], hosts, exclude_ids=builtin_ids(hosts))["sensors"]
    assert scoped.universe == frozenset({"sensor-1"})


def test_excluded_current_project_aborts_naming_loaded_labs_and_its_patterns(tmp_path):
    from otto.bootstrap import ProjectScopeError
    from otto.config.scope import require_current_scope, resolve_scopes

    project = _scoped_project(tmp_path, "sensors", labs=["sensor-fleet", "tech-.*"])
    scopes = resolve_scopes([project], ["bench", "lab-2"], _fleet(("sensor-1", "bench")))

    with pytest.raises(ProjectScopeError) as excinfo:
        require_current_scope(scopes, "sensors")

    message = str(excinfo.value)
    assert "sensors" in message  # whose declaration is wrong
    assert "bench" in message  # what was loaded
    assert "lab-2" in message
    assert "sensor-fleet" in message  # what was declared
    assert "tech-.*" in message
    assert "settings.toml" in message  # what to change


def test_current_project_with_empty_universe_aborts_naming_the_host_patterns(tmp_path):
    from otto.bootstrap import ProjectScopeError
    from otto.config.scope import require_current_scope, resolve_scopes

    project = _scoped_project(tmp_path, "sensors", labs=["bench"], hosts=[r"gw-\d+", "cam-.*"])
    scopes = resolve_scopes([project], ["bench"], _fleet(("sensor-1", "bench")))

    with pytest.raises(ProjectScopeError) as excinfo:
        require_current_scope(scopes, "sensors")

    message = str(excinfo.value)
    assert r"gw-\d+" in message  # the patterns that matched nothing
    assert "cam-.*" in message
    assert "bench" in message  # the lab they were applied to
    assert "settings.toml" in message


def test_healthy_current_project_returns_none(tmp_path):
    from otto.config.scope import require_current_scope, resolve_scopes

    project = _scoped_project(tmp_path, "sensors", labs=["bench"], hosts=["sensor-.*"])
    scopes = resolve_scopes([project], ["bench"], _fleet(("sensor-1", "bench")))

    assert require_current_scope(scopes, "sensors") is None


def test_undeclared_current_project_never_aborts_even_with_an_empty_fleet(tmp_path):
    # The hostile condition injected deliberately: an undeclared project's
    # universe is empty here because the lab is. That is the fallback's
    # business (§6), not an abort — a product-less project must keep working
    # exactly as it did before `[project]` existed.
    from otto.config.scope import require_current_scope, resolve_scopes

    project = _scoped_project(tmp_path, "plain")
    scopes = resolve_scopes([project], ["bench"], {})

    assert scopes["plain"].universe == frozenset()
    assert require_current_scope(scopes, "plain") is None


def test_excluded_dependency_does_not_abort_the_current_project(tmp_path):
    # D3's asymmetry: a dependency out of scope is skipped (the flag the
    # orchestrator reads), only the CURRENT project aborts.
    from otto.config.scope import require_current_scope, resolve_scopes

    current = _scoped_project(tmp_path, "app", labs=["bench"])
    dependency = _scoped_project(tmp_path, "dep", labs=["nowhere"])
    scopes = resolve_scopes([current, dependency], ["bench"], _fleet(("sensor-1", "bench")))

    assert scopes["dep"].excluded is True
    assert require_current_scope(scopes, "app") is None


@pytest.mark.parametrize(
    ("name", "declaration", "lab_hosts", "unusable"),
    [
        ("healthy", {"labs": ["bench"], "hosts": ["sensor-.*"]}, (("sensor-1", "bench"),), False),
        ("excluded", {"labs": ["nowhere"]}, (("sensor-1", "bench"),), True),
        ("starved", {"labs": ["bench"], "hosts": [r"gw-\d+"]}, (("sensor-1", "bench"),), True),
        ("undeclared", {}, (("sensor-1", "bench"),), False),
        ("undeclared_over_an_empty_lab", {}, (), False),
    ],
)
def test_the_abort_and_the_skip_read_one_predicate(
    tmp_path, name, declaration, lab_hosts, unusable
):
    """``unusable_scope`` must answer exactly what ``require_current_scope`` aborts on.

    THE TWO SITES ARE A PAIR AND MUST NOT DRIFT. D3 aborts the current project
    and skips a dependency on the SAME condition — declared, and either no
    loaded lab applies or no host in the applicable ones matches — so the
    orchestrator's skip reads this predicate rather than a second copy of the
    condition, exactly as both sites already render one
    ``_unusable_scope_message``. Re-inlining either half here (dropping the
    universe clause, say, or letting the undeclared fallback through) reds this
    row-by-row agreement, whichever end it was inlined at.

    The last two rows are the carve-out that makes the predicate more than
    ``not universe``: an undeclared project is the whole-lab fallback (§6) even
    when the lab it falls back to is empty.
    """
    from otto.bootstrap import ProjectScopeError
    from otto.config.scope import require_current_scope, resolve_scopes, unusable_scope

    project = _scoped_project(tmp_path, name, **declaration)
    scopes = resolve_scopes([project], ["bench"], _fleet(*lab_hosts))

    aborted = False
    try:
        require_current_scope(scopes, name)
    except ProjectScopeError:
        aborted = True

    assert unusable_scope(scopes[name]) is unusable
    assert aborted is unusable


def test_unknown_current_project_name_returns_none(tmp_path):
    # No verdict was resolved for that name (a project bootstrap skipped, say), so
    # there is nothing to enforce — and inventing an abort here would turn an
    # already-reported bootstrap failure into a second, more confusing one.
    from otto.config.scope import require_current_scope

    assert require_current_scope({}, "absent") is None


def _ctx(include=(), exclude=(), scopes=None):
    ctx = OttoContext(
        lab=Lab(name="t"),
        include_projects=tuple(include),
        exclude_projects=tuple(exclude),
        bootstrap=fake_bootstrap_result([]),
    )
    seed_scope_verdicts(ctx, scopes or {})
    return ctx


class TestActive:
    """Every cell of (switch state x labs-loaded x scope verdict) — spec section 1."""

    def test_exclude_switch_wins_over_everything(self):
        ctx = _ctx(exclude=("proj-a",), scopes={"proj_a": verdict("proj_a")})
        assert active("proj_a", ctx) is False

    def test_exclude_matches_pep503_normalized(self):
        # The stored tuple is normalized; the queried name is raw.
        assert active("Proj.A", _ctx(exclude=("proj-a",))) is False

    def test_include_switch_overrides_an_excluded_verdict(self):
        ctx = _ctx(include=("proj-a",), scopes={"proj_a": verdict("proj_a", excluded=True)})
        assert active("proj_a", ctx) is True

    def test_exclude_beats_include_when_both_name_the_project(self):
        # Branch ORDER, pinned. Task 2's CLI rejects the combination as a usage
        # error, but that is a different layer's rule; nothing should be able to
        # swap these two branches here and stay green.
        ctx = _ctx(include=("proj-a",), exclude=("proj-a",))
        assert active("proj-a", ctx) is False

    def test_the_verdict_lookup_uses_the_raw_project_name(self):
        # `scopes_of(ctx)` is keyed by `Project.name` as written, so the lookup must NOT
        # normalize — and the name here is deliberately not normalization-invariant
        # (`proj_a` -> `proj-a`) with no switch set, so the verdict branch is the
        # one under test. A normalized lookup misses the verdict entirely and
        # resolves ACTIVE: the silent widening, with the suite otherwise green.
        ctx = _ctx(scopes={"proj_a": verdict("proj_a", excluded=True)})
        assert active("proj_a", ctx) is False

    def test_a_non_normalized_stored_exclude_still_matches(self):
        # Nothing normalizes on WRITE, so `active` must normalize what it READS.
        # An explicit switch that silently does nothing is the fail-open case.
        ctx = _ctx(exclude=("My_Project",))
        assert active("my_project", ctx) is False
        assert active("My_Project", ctx) is False

    def test_a_non_normalized_stored_include_still_matches(self):
        # The include tuple gets the same read-side treatment; without it the
        # switch is ignored and the excluded verdict below wins.
        ctx = _ctx(
            include=("My_Project",), scopes={"my_project": verdict("my_project", excluded=True)}
        )
        assert active("my_project", ctx) is True

    def test_no_labs_loaded_means_everything_active(self):
        assert active("anything", _ctx()) is True

    def test_usable_verdict_is_active(self):
        assert active("r", _ctx(scopes={"r": verdict("r")})) is True

    def test_excluded_verdict_is_inactive(self):
        assert active("r", _ctx(scopes={"r": verdict("r", excluded=True)})) is False

    def test_host_starved_verdict_is_inactive(self):
        assert active("r", _ctx(scopes={"r": verdict("r", universe=())})) is False

    def test_undeclared_project_keeps_the_whole_lab_fallback(self):
        assert active("r", _ctx(scopes={"r": verdict("r", declared=False, universe=())})) is True

    def test_missing_verdict_is_active(self):
        assert active("stranger", _ctx(scopes={"r": verdict("r")})) is True


class TestSwitchedOff:
    def test_true_only_for_excluded_names(self):
        ctx = _ctx(exclude=("proj-a",))
        assert switched_off("Proj.A", ctx) is True
        assert switched_off("proj_b", ctx) is False

    def test_a_non_normalized_stored_exclude_still_attributes(self):
        # Same read-side normalization as `active`, and it has to be the same or
        # a message would name the switch for one project while the verdict named
        # the lab for it.
        ctx = _ctx(exclude=("My_Project",))
        assert switched_off("my_project", ctx) is True
        assert switched_off("My_Project", ctx) is True


#: One project name per spelling class the two predicates must agree about: one
#: already normalized, and one whose raw form differs. ``active`` keys its
#: ``scopes_of(ctx)`` lookup RAW while both switch tests normalize — that asymmetry
#: is the seam where a disagreement between them would hide.
_INVARIANT_NAMES = ["proj-a", "Proj_A"]


class TestInactiveImpliesAttributable:
    """Whenever ``active`` says False, the CALLER can always say WHY.

    ``otto.session.check_instruction_active`` reads
    ``scopes_of(ctx)[owner]`` — subscript, not ``.get`` — on the arm where
    :func:`active` returned False and :func:`switched_off` returned False. That
    is sound only because of an invariant spanning the two functions: ``active``
    reaches False either through the ``_switched(exclude)`` test (which IS
    ``switched_off``'s body) or through ``unusable_scope(verdict)``, which it
    can only reach after ``scopes_of(ctx).get(project_name)`` returned a verdict. So
    "inactive and not switched off" implies "a verdict is present under that
    exact key".

    Nothing enforced that. A third False path added ahead of the ``.get`` — a
    "declares no hosts at all" short-circuit, say — would keep both functions
    individually correct and turn the check's subscript into a ``KeyError``
    escaping the leaf preamble as a traceback. This class is the enforcement:
    it asserts the IMPLICATION over the whole table rather than the two
    functions separately, so the invariant fails here, in a scope unit test,
    rather than in a CLI refusal a user is looking at.

    The fix if it ever fires is a new ``reason`` literal on
    :class:`~otto.session.InstructionInactiveError` plus a CLI rendering arm for
    it, NOT a blank fallback: a refusal that names no cause is a plausible,
    content-free error, which is worse than the loud failure it replaced.
    """

    def _verdicts(self, name):
        """Every verdict shape ``resolve_scopes`` can produce, plus 'no verdict'."""
        return {
            "absent": None,
            "healthy": verdict(name),
            "excluded": verdict(name, excluded=True),
            "host-starved": verdict(name, universe=()),
            "undeclared": verdict(name, declared=False, universe=()),
        }

    def test_inactive_is_always_either_switched_off_or_carries_a_verdict(self):
        import itertools

        checked = 0
        inactive_seen = 0
        for name in _INVARIANT_NAMES:
            for verdict_kind, scope in self._verdicts(name).items():
                # Both the declared key and a foreign one, so a table that only
                # ever stored the project under test cannot hide a missing key.
                scope_sets = {"own-key": {} if scope is None else {name: scope}}
                scope_sets["foreign-key-only"] = {"someone-else": verdict("someone-else")}
                for switches, (scope_label, scopes) in itertools.product(
                    [
                        ((), ()),
                        ((name,), ()),
                        ((), (name,)),
                        ((name,), (name,)),
                        (("proj-a",), ()),
                        ((), ("proj-a",)),
                    ],
                    scope_sets.items(),
                ):
                    include, exclude = switches
                    ctx = _ctx(include=include, exclude=exclude, scopes=scopes)
                    checked += 1
                    if active(name, ctx):
                        continue
                    inactive_seen += 1
                    where = (
                        f"name={name!r} verdict={verdict_kind} scopes={scope_label} "
                        f"include={include} exclude={exclude}"
                    )
                    assert switched_off(name, ctx) or name in scopes_of(ctx), (
                        f"active() returned False with no attributable cause ({where}). "
                        "check_instruction_active subscripts scopes_of(ctx)[owner] on "
                        "exactly this arm and would raise KeyError at the user."
                    )
        # The loop above is an IMPLICATION, so it passes vacuously if nothing in
        # the table is ever inactive — the exact way this guard could rot into
        # one that cannot fail. Both counts are asserted: the table is the size
        # it should be, and it really does exercise the arm under test.
        assert checked == 120, checked
        assert inactive_seen > 0, "no cell was inactive — the implication held vacuously"


def _lab_cfg(*labs):
    return ProjectScopeConfig(lab_patterns=[re.compile(p) for p in labs], host_patterns=[])


def test_applies_to_lab_fullmatch():
    cfg = _lab_cfg("bench")
    assert applies_to_lab(cfg, "bench") is True
    assert applies_to_lab(cfg, "bench-overflow") is False


def test_applies_to_lab_none_scope_applies():
    assert applies_to_lab(None, "anything") is True


def test_applies_to_any_any_match():
    cfg = _lab_cfg("bench")
    assert applies_to_any(cfg, ["other", "bench"]) is True
    assert applies_to_any(cfg, iter(["other", "bench-overflow"])) is False
    assert applies_to_any(None, []) is True


def test_applies_to_any_empty_names_false():
    assert applies_to_any(_lab_cfg("bench"), []) is False


def _pre_lab(project, *, labs=None, include=(), exclude=()):
    return pre_lab_inactive_reason(project, labs=labs, include=include, exclude=exclude)


def test_pre_lab_reason_excluded_wins_over_include(tmp_path):
    project = _scoped_project(tmp_path, "proj", labs=["bench"])
    assert _pre_lab(project, labs=["bench"], include=["proj"], exclude=["proj"]) == "excluded"


def test_pre_lab_reason_normalises_switch_spelling(tmp_path):
    project = _scoped_project(tmp_path, "My.Proj", labs=["bench"])
    assert _pre_lab(project, exclude=["my_proj"]) == "excluded"
    other = _scoped_project(tmp_path, "My_Other", labs=["bench"])
    assert _pre_lab(other, labs=["lab-x"], include=["my-other"]) is None


def test_pre_lab_reason_out_of_scope(tmp_path):
    project = _scoped_project(tmp_path, "proj", labs=["bench"])
    assert _pre_lab(project, labs=["other"]) == "out_of_scope"
    assert _pre_lab(project, labs=["other"], include=["proj"]) is None


def test_pre_lab_reason_no_labs_is_active(tmp_path):
    project = _scoped_project(tmp_path, "proj", labs=["bench"])
    assert _pre_lab(project, labs=None) is None
    assert _pre_lab(project, labs=[]) is None


@pytest.mark.parametrize("labs", [["bench"], ["other"], ["bench", "other"]])
@pytest.mark.parametrize("include", [(), ("proj",)])
@pytest.mark.parametrize("exclude", [(), ("proj",)])
def test_pre_lab_matches_active_on_lab_axis(tmp_path, labs, include, exclude):
    project = _scoped_project(tmp_path, "proj", labs=["bench"])
    applies = applies_to_any(project.project_scope, labs)
    ctx = _ctx(
        include=include,
        exclude=exclude,
        scopes={"proj": verdict("proj", excluded=not applies)},
    )
    reason = _pre_lab(project, labs=labs, include=include, exclude=exclude)
    assert (reason is not None) == (not active("proj", ctx))


def test_inactive_reason_active_is_none():
    assert inactive_reason("acme", _ctx()) is None
    assert inactive_reason("acme", _ctx(scopes={"acme": verdict("acme")})) is None


def test_inactive_reason_excluded():
    reason = inactive_reason("Acme_Proj", _ctx(exclude=("acme-proj",)))
    assert reason == InactiveReason(
        project="Acme_Proj",
        normalized="acme-proj",
        reason="excluded",
        loaded_labs=(),
        lab_patterns=(),
        host_patterns=(),
        applicable_labs=(),
    )


def test_inactive_reason_out_of_lab_scope():
    reason = inactive_reason("acme", _ctx(scopes={"acme": verdict("acme", excluded=True)}))
    assert reason == InactiveReason(
        project="acme",
        normalized="acme",
        reason="out_of_lab_scope",
        loaded_labs=("bench",),
        lab_patterns=("acme-lab",),
        host_patterns=(".*",),
        applicable_labs=(),
    )


def test_inactive_reason_host_starved():
    reason = inactive_reason("acme", _ctx(scopes={"acme": verdict("acme", universe=())}))
    assert reason is not None
    assert reason.reason == "host_starved"
    assert reason.applicable_labs == ("bench",)
    assert reason.host_patterns == (".*",)


def test_inactive_reason_switch_beats_verdict():
    ctx = _ctx(exclude=("acme",), scopes={"acme": verdict("acme", excluded=True)})
    reason = inactive_reason("acme", ctx)
    assert reason is not None
    assert reason.reason == "excluded"


def test_pre_lab_reason_record_maps_without_deciding(tmp_path):
    project = _scoped_project(tmp_path, "proj", labs=["bench", "other"])
    out = pre_lab_reason_record(project, "out_of_scope", labs=["x", "y"])
    assert out.reason == "out_of_lab_scope"
    assert out.loaded_labs == ("x", "y")
    assert out.lab_patterns == ("bench", "other")
    assert out.applicable_labs == ()
    off = pre_lab_reason_record(project, "excluded", labs=["x"])
    assert (off.reason, off.normalized, off.loaded_labs) == ("excluded", "proj", ())


def test_not_searched_line_each_reason():
    def rec(kind, **kw):
        base = {
            "project": "acme",
            "normalized": "acme",
            "reason": kind,
            "loaded_labs": (),
            "lab_patterns": (),
            "host_patterns": (),
            "applicable_labs": (),
        }
        return InactiveReason(**{**base, **kw})

    assert not_searched_line(
        rec("out_of_lab_scope", loaded_labs=("a", "b"), lab_patterns=("x.*", "y"))
    ) == (
        "project acme was not searched: its lab_patterns (x.*, y) do not match the "
        "loaded lab(s) a, b. Use -I acme to search it anyway."
    )
    assert not_searched_line(
        rec("host_starved", loaded_labs=("a", "b"), host_patterns=("h1", "h2"))
    ) == (
        "project acme was not searched: its host_patterns (h1, h2) match no host in the "
        "loaded lab(s) a, b. Use -I acme to search it anyway."
    )
    assert not_searched_line(rec("excluded")) == (
        "project acme was not searched: it was switched off with -E acme. "
        "Remove -E acme to search it."
    )


# -- participating: THE answer to "which projects take part" ------------------


def _named(*names):
    from tests._fixtures.fake_project import fake_project

    return [fake_project(n) for n in names]


def test_participating_lab_tier_uses_active():
    projects = _named("a", "b")
    ctx = _ctx(scopes={"a": verdict("a"), "b": verdict("b", excluded=True)}, exclude=())
    out = participating(projects, ctx=ctx)
    assert isinstance(out, Participation)
    assert out.tier == "lab"
    assert [p.name for p in out.kept] == ["a"]
    assert [d.project.name for d in out.dropped] == ["b"]
    assert out.dropped[0].reason == inactive_reason("b", ctx)


def test_participating_pre_lab_tier(tmp_path):
    scoped = _scoped_project(tmp_path, "scoped", labs=["x"])
    plain = _scoped_project(tmp_path, "plain")
    sel = ScopeSelection(labs=("y",), include=(), exclude=())
    out = participating([scoped, plain], selection=sel)
    assert out.tier == "pre_lab"
    assert [p.name for p in out.kept] == ["plain"]
    (dropped,) = out.dropped
    assert isinstance(dropped, DroppedProject)
    assert dropped.reason == pre_lab_reason_record(scoped, "out_of_scope", labs=["y"])
    forced = participating(
        [scoped], selection=ScopeSelection(labs=("y",), include=("scoped",), exclude=())
    )
    assert [p.name for p in forced.kept] == ["scoped"]
    off = participating([plain], selection=ScopeSelection(labs=(), include=(), exclude=("plain",)))
    assert off.dropped[0].reason.reason == "excluded"


def test_participating_preserves_order():
    projects = _named("d", "c", "b", "a")
    ctx = _ctx(scopes={n: verdict(n, excluded=n in {"c", "a"}) for n in "abcd"})
    out = participating(projects, ctx=ctx)
    assert [p.name for p in out.kept] == ["d", "b"]
    assert [d.project.name for d in out.dropped] == ["c", "a"]


@pytest.mark.parametrize("pattern", ["a", "b"])
def test_participating_merged_lab_component_match(tmp_path, pattern):
    # `-l a+b` arrives as ("a", "b"); a pattern matching either component admits it.
    project = _scoped_project(tmp_path, "proj", labs=[pattern])
    out = participating(
        [project], selection=ScopeSelection(labs=("a", "b"), include=(), exclude=())
    )
    assert [p.name for p in out.kept] == ["proj"]
    miss = participating(
        [project], selection=ScopeSelection(labs=("c", "d"), include=(), exclude=())
    )
    assert [d.project.name for d in miss.dropped] == ["proj"]


def test_participating_requires_exactly_one_source():
    sel = ScopeSelection(labs=(), include=(), exclude=())
    with pytest.raises(TypeError):
        participating([])
    with pytest.raises(TypeError):
        participating([], ctx=_ctx(), selection=sel)


def test_announce_dropped_one_warning_each(caplog):
    import logging

    projects = _named("a", "b")
    ctx = _ctx(exclude=("a", "b"))
    out = participating(projects, ctx=ctx)
    with caplog.at_level(logging.WARNING):
        announce_dropped(out.dropped, verb="build", log=logging.getLogger("otto.test"))
    said = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert said == [
        "project 'a' switched off for this run (--exclude-projects a) — skipping it for build",
        "project 'b' switched off for this run (--exclude-projects b) — skipping it for build",
    ]


def test_skip_message_built_from_record():
    from otto.config.scope import _skip_message

    def rec(kind, **kw):
        base = {
            "project": "Acme",
            "normalized": "acme",
            "reason": kind,
            "loaded_labs": ("a", "b"),
            "lab_patterns": ("x",),
            "host_patterns": ("h",),
            "applicable_labs": ("b", "a"),
        }
        return InactiveReason(**{**base, **kw})

    assert _skip_message(rec("out_of_lab_scope"), "build") == (
        "project 'Acme' is not applicable to the loaded lab(s) [a, b] "
        "(lab_patterns: x) — skipping it for build"
    )
    assert _skip_message(rec("host_starved"), "build") == (
        "project 'Acme' applies to lab(s) [a, b] but its [project] "
        "host_patterns (h) match no host there — skipping it for build"
    )
    assert _skip_message(rec("excluded"), "build") == (
        "project 'Acme' switched off for this run (--exclude-projects acme) — skipping it for build"
    )


# -- the record path: a project's scope record and its offer ------------------


_WORLD_SELECTIONS = [
    ScopeSelection(labs=(), include=(), exclude=()),
    ScopeSelection(labs=("alpha1",), include=(), exclude=()),
    ScopeSelection(labs=("beta1",), include=(), exclude=()),
    ScopeSelection(labs=("gamma1",), include=(), exclude=()),
    ScopeSelection(labs=("delta1",), include=(), exclude=()),
    ScopeSelection(labs=("alpha1", "beta1"), include=(), exclude=()),
    ScopeSelection(labs=("beta1",), include=("a",), exclude=()),
    ScopeSelection(labs=("alpha1",), include=(), exclude=("a",)),
    ScopeSelection(labs=("alpha1",), include=(), exclude=("lib",)),
    ScopeSelection(labs=(), include=(), exclude=("B",)),
    ScopeSelection(labs=(), include=("lib",), exclude=()),
]
"""Selections over ``scope_world``: ``a`` (alpha.*, requires lib), ``b`` (beta.*), ``lib``."""


@pytest.mark.parametrize("selection", _WORLD_SELECTIONS, ids=repr)
def test_record_path_equals_object_path(scope_world, selection):
    """The records' offer is the objects' verdict: ``kept`` is who takes part, ``visible`` adds
    exactly the dropped projects a kept one requires.

    The pairing the completion shim depends on: it computes from the records
    what ``participating`` and ``required_by_active`` decide from the projects.
    """
    from otto.config.scope import offer_scope_of, scope_records
    from otto.pre_lab_scope import normalize
    from otto.session.projects import required_by_active

    projects = scope_world.projects
    scope = offer_scope_of(scope_records(projects), selection)
    taking_part = participating(projects, selection=selection)
    kept = {normalize(p.name) for p in taking_part.kept}
    required = {
        normalize(d.project.name)
        for d in taking_part.dropped
        if required_by_active(d.project.name, active=taking_part.kept, projects=projects)
    }

    if scope.kept is None:
        assert scope.visible is None
        assert taking_part.dropped == [], "no filter only when nothing can drop a project"
    else:
        assert scope.kept == kept
        assert scope.visible == kept | required


def test_scope_record_is_the_project_in_memory(scope_world, recording_repository, tmp_path):
    from otto.config.scope import scope_record

    undeclared = _scoped_project(tmp_path, "plain")

    assert [scope_record(p) for p in scope_world.projects] == [
        {"name": "a", "root": "/projects/a", "lab_patterns": ["alpha.*"], "requires": ["lib"]},
        {"name": "b", "root": "/projects/b", "lab_patterns": ["beta.*"], "requires": []},
        {"name": "lib", "root": "/projects/lib", "lab_patterns": ["gamma.*"], "requires": []},
    ]
    assert scope_record(undeclared)["lab_patterns"] is None


def test_scope_record_reads_no_lab_source(scope_world, recording_repository):
    from otto.config.scope import scope_record

    for project in scope_world.projects:
        scope_record(project)

    assert recording_repository.reads == []


def _dep(name, *, required=True, status="satisfied"):
    from otto.config.dependencies import ResolvedDependency

    return ResolvedDependency(
        name=name,
        normalized=name.lower().replace("_", "-"),
        constraint="",
        required=required,
        status=status,
        provider_version=None,
    )


def test_required_edges_keep_only_satisfied_required_dependencies():
    from otto.config.scope import required_edges
    from tests._fixtures.fake_project import fake_project

    app = fake_project(
        "App",
        dependencies=[
            _dep("Lib_X"),
            _dep("gone", status="missing"),
            _dep("old", status="incompatible"),
            _dep("nice", required=False),
        ],
    )
    plain = fake_project("plain")

    assert required_edges([app, plain]) == {"App": ["Lib_X"], "plain": []}


def test_offer_scope_from_reads_the_verdict_it_is_given(scope_world):
    """Tier L or P alike: ``kept`` is the verdict's; ``visible`` adds what the kept ones require."""
    from otto.config.scope import offer_scope_from

    a, b, _lib = scope_world.projects

    def verdict_of(*kept):
        return Participation(kept=list(kept), dropped=[], tier="lab")

    assert offer_scope_from(verdict_of(a), scope_world.projects).kept == {"a"}
    assert offer_scope_from(verdict_of(a), scope_world.projects).visible == {"a", "lib"}
    assert offer_scope_from(verdict_of(b), scope_world.projects).visible == {"b"}
