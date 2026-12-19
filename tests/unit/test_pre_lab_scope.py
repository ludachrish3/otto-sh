"""Truth tables for the stdlib pre-lab scope leaf, written independently of ``config.scope``."""

import re

import pytest

from otto.pre_lab_scope import (
    ADMIT_OWNER,
    ADMIT_WALK,
    OfferScope,
    admits_lab,
    admitted,
    can_drop,
    declares_scope,
    kept_roots,
    kept_scope,
    known_names,
    lab_universe_offered,
    normalised_edges,
    normalize,
    offer_scope,
    offered_labs,
    pre_lab_reason,
    required_by,
    split_project_list,
)
from otto.subcache import (
    NESTED_OWNER_KEYS,
    OWNED_PAYLOAD_KEYS,
    valid_entry_scope,
    valid_owner_map,
    valid_owners,
    valid_records,
)


def _rec(name, patterns=None, requires=()):
    return {
        "name": name,
        "root": "/r/" + name,
        "lab_patterns": patterns,
        "requires": list(requires),
    }


def test_normalize_collapses_runs_and_lowercases():
    assert normalize("My__Project.x") == "my-project-x"


def test_split_project_list_matches_the_root_callback():
    assert split_project_list(["a, b", "C_d", ",", " "]) == ["a", "b", "c-d"]


def test_admits_lab():
    assert admits_lab(None, "x")
    assert not admits_lab([], "x")
    assert admits_lab([re.compile("b.*")], "bench")
    assert not admits_lab([re.compile("b")], "bench")


def test_pre_lab_reason_truth_table():
    pats = [re.compile("bench")]
    kw = {"include": [], "exclude": []}
    assert pre_lab_reason("p", pats, labs=["other"], **kw) == "out_of_scope"
    assert pre_lab_reason("p", pats, labs=["bench"], **kw) is None
    assert pre_lab_reason("P", pats, labs=["other"], include=["p"], exclude=[]) is None
    assert pre_lab_reason("p", pats, labs=["other"], include=["p"], exclude=["P"]) == "excluded"
    assert pre_lab_reason("p", None, labs=["other"], **kw) is None
    assert pre_lab_reason("p", pats, labs=None, **kw) is None
    assert pre_lab_reason("p", pats, labs=[], **kw) is None
    assert pre_lab_reason("p", [], labs=["any"], **kw) == "out_of_scope"


def test_required_by_is_transitive_and_cycle_safe():
    edges = {"a": ["b"], "b": ["c"], "c": ["b"], "d": ["c"]}
    assert required_by(["a", "d"], edges) == {"b": ["a", "d"], "c": ["a", "d"]}
    assert required_by(["a"], {"a": ["a"]}) == {"a": ["a"]}
    assert required_by(["z"], edges) == {}


def test_normalised_edges_merge_names_that_normalise_alike():
    edges = [("My_Lib", ["Base.Kit"]), ("my-lib", ["extra"]), ("app", [])]
    assert normalised_edges(edges) == {"my-lib": ["base-kit", "extra"], "app": []}


def test_kept_scope_is_the_kept_names_and_their_closure():
    edges = [("App", ["Lib"]), ("lib", ["Base"]), ("other", ["x"])]
    assert kept_scope(["App", "app"], edges) == OfferScope(
        frozenset({"app"}), frozenset({"app", "lib", "base"})
    )
    assert kept_scope([], edges) == OfferScope(frozenset(), frozenset())


def test_offer_scope_kept_and_visible():
    records = [_rec("a", ["bench"], ["lib"]), _rec("lib", ["other"]), _rec("b", ["other"])]
    s = offer_scope(records, labs=["bench"], include=[], exclude=[])
    assert s == OfferScope(frozenset({"a"}), frozenset({"a", "lib"}))
    s = offer_scope(records, labs=["bench"], include=["b"], exclude=["a"])
    assert s.kept == frozenset({"b", "lib"} - {"lib"})
    assert offer_scope(records, labs=None, include=[], exclude=[]) == OfferScope(None, None)
    assert "kept=" in repr(s)


@pytest.mark.parametrize(
    ("labs", "exclude", "declared", "expected"),
    [
        ([], [], True, False),
        (["bench"], [], True, True),
        (["bench"], [], False, False),  # every project admits every lab
        ([], ["a"], False, True),
        (None, ["a"], True, True),
    ],
)
def test_can_drop_needs_an_exclude_or_a_lab_some_project_declares_against(
    labs, exclude, declared, expected
):
    asked: "list[bool]" = []

    def declares() -> bool:
        asked.append(declared)
        return declared

    assert can_drop(labs=labs, exclude=exclude, declared=declares) is expected
    # Asked only when it decides: a lab selected and no -E.
    assert asked == ([declared] if labs and not exclude else [])


def test_declares_scope_counts_an_empty_pattern_list():
    assert not declares_scope([_rec("a"), _rec("b")])
    assert declares_scope([_rec("a"), _rec("none", [])])
    assert declares_scope([_rec("a", ["x"])])


def test_a_lab_in_an_undeclared_workspace_filters_nothing():
    records = [_rec("a"), _rec("b")]
    assert offer_scope(records, labs=["bench"], include=[], exclude=[]) == OfferScope(None, None)


def test_known_names_and_kept_roots_read_the_records_normalised():
    records = [_rec("My_App"), _rec("lib"), _rec("b")]
    assert known_names(r["name"] for r in records) == frozenset({"my-app", "lib", "b"})
    assert known_names(["My_App", "my-app"]) == frozenset({"my-app"})
    assert kept_roots(records, frozenset({"b", "my-app"})) == ["/r/My_App", "/r/b"]
    assert kept_roots(records, frozenset()) == []


def test_admitted_by_kind():
    s = offer_scope(
        [_rec("a", None, ["lib"]), _rec("lib", ["x"])], labs=["l"], include=[], exclude=["zz"]
    )
    assert s.kept == frozenset({"a"})
    assert admitted(["lib"], s, kind=ADMIT_OWNER, known=frozenset({"a", "lib"}))
    assert not admitted(["lib"], s, kind=ADMIT_WALK)
    assert admitted(["a"], s, kind=ADMIT_WALK)
    assert admitted([None], s, kind=ADMIT_WALK)
    assert admitted([], s, kind=ADMIT_OWNER, known=frozenset())
    assert admitted(["lib"], OfferScope(None, None), kind=ADMIT_WALK)
    assert admitted(["stranger"], s, kind=ADMIT_OWNER, known=frozenset({"a", "lib"}))
    assert not admitted(["dropped"], s, kind=ADMIT_OWNER, known=frozenset({"a", "dropped"}))
    assert not admitted(["stranger"], s, kind=ADMIT_WALK, known=frozenset({"a"}))


def test_validators_reject_malformed():
    good = [_rec("a", ["x"], ["b"]), _rec("b")]
    assert valid_records(good)
    assert not valid_records([_rec("a", ["("])])
    assert not valid_records([{"name": "a", "root": "r", "lab_patterns": None}])
    assert not valid_records({"name": "a"})
    assert valid_owner_map({"x": ["a", None]})
    assert not valid_owner_map({"x": "a"})
    assert valid_owner_map({"s": {"x": ["a"]}}, nested=True)
    assert not valid_owner_map({"s": ["a"]}, nested=True)
    assert valid_entry_scope({"admission": ADMIT_WALK, "owners": ["a", None], "scoped": True})
    assert valid_entry_scope({})
    assert not valid_entry_scope({"owners": "a"})
    assert not valid_entry_scope({"scoped": "false"})
    assert not valid_entry_scope({"admission": "nope"})


def test_valid_owners_needs_every_owned_key_and_no_other():
    complete = {
        key: ({"u": {"x": ["a"]}} if key in NESTED_OWNER_KEYS else {}) for key in OWNED_PAYLOAD_KEYS
    }
    assert valid_owners(complete)
    assert not valid_owners({})
    assert not valid_owners({k: v for k, v in complete.items() if k != "hosts"})
    assert not valid_owners({**complete, "labs": {}})
    assert not valid_owners({**complete, "docker_services_by_use_case": {"x": ["a"]}})
    assert not valid_owners(None)


def test_offered_labs_are_the_labs_declared_patterns_match():
    records = [_rec("a", ["bench.*"]), _rec("b", ["solo"]), _rec("none", [])]
    by_project = {"a": ["bench1", "ghost"], "b": ["solo"], "none": ["ghost2"]}
    assert offered_labs(records, by_project) == ["bench1", "solo"]


def test_an_undeclared_project_offers_every_lab():
    """An undeclared project takes part under any lab, so every lab is one the line accepts."""
    records = [_rec("a", ["bench.*"]), _rec("u"), _rec("none", [])]
    by_project = {"a": ["bench1"], "u": ["solo"], "none": ["ghost"]}
    assert offered_labs(records, by_project) == ["bench1", "ghost", "solo"]


def test_an_include_name_offers_every_lab():
    assert not lab_universe_offered([])
    assert not lab_universe_offered(["", " , "])
    assert lab_universe_offered(["radio"])
    assert lab_universe_offered([" ,Radio_FW"])


def test_no_declared_project_offers_every_lab():
    records = [_rec("a"), _rec("b")]
    assert offered_labs(records, {"a": ["z", "m"], "b": ["m"], "c": ["q"]}) == ["m", "q", "z"]


def test_admitted_misuse_fails_loud():
    import pytest

    s = OfferScope(frozenset({"a"}), frozenset({"a"}))
    with pytest.raises(ValueError, match="known"):
        admitted(["x"], s, kind=ADMIT_OWNER)
    with pytest.raises(ValueError, match="kind"):
        admitted(["x"], s, kind="bogus")


@pytest.mark.parametrize(
    "module",
    [
        "otto.models.settings",
        "otto.models.dependencies",
        "otto.config.scope",
        "otto.session.projects",
        "otto.instruction_catalog",
        "otto.cli.main",
    ],
)
def test_importing_a_module_does_not_load_the_leaf(module: str) -> None:
    """The leaf loads only where a scope is decided, never as a side effect of an import.

    Every command loads settings, so a module-level import of the leaf would
    charge each one the leaf's file operations (the import budget's concern).
    """
    import subprocess
    import sys

    code = f"import sys, {module}; sys.exit(1 if 'otto.pre_lab_scope' in sys.modules else 0)"
    proc = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def test_a_scope_decision_loads_the_leaf() -> None:
    import subprocess
    import sys

    code = (
        "import sys; from otto.models.dependencies import normalize_name; "
        "assert 'otto.pre_lab_scope' not in sys.modules; "
        "assert normalize_name('A_b') == 'a-b'; "
        "assert 'otto.pre_lab_scope' in sys.modules"
    )
    proc = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def test_every_name_list_check_is_the_sub_caches(monkeypatch):
    """The test tables and the live child's output ask the one predicate the sub-caches' do."""
    from otto import subcache
    from otto.config import collected_tests as ct
    from otto.config import completion_cache as cc

    asked: "list[object]" = []

    def spy(obj: object) -> bool:
        asked.append(obj)
        return True

    monkeypatch.setattr(subcache, "valid_str_list", spy)
    assert ct._is_str_list([1])
    monkeypatch.setenv(cc.COLLECT_ROOTS_ENV_VAR, "[2]")
    assert cc.live_collect_roots() == [2]
    assert asked == [[1], [2]]
