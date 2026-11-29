"""The shim filters TAB by the run's projects, as ``otto.cli.invoke.offered_scope`` does.

A hand-built tree and ``names`` payload: ``a`` (``alpha.*``, requires ``lib``),
``b`` (``beta.*``) and ``lib`` (``gamma.*``). The ``-l``/``-I``/``-E`` words
the walk records, and ``OTTO_LAB``, decide the offer (``sc._offer_scope``, the
leaf's ``offer_scope`` over the cached ``project_scopes``). Menus drop the
entries the offer does not admit by their node's ``admission``/``owners``;
owned payloads drop the values no kept project owns; a ``"scoped": false``
command's subtree is filtered by neither. The real-workspace agreement with
cold Typer is ``test_differential.py``'s scoped world.
"""

import copy
from typing import Any

import pytest

from otto import _shim_complete as sc


def _param(flags, name, *, takes_value=True, multiple=False, nargs=1, source=None):
    return {
        "flags": flags,
        "name": name,
        "takes_value": takes_value,
        "multiple": multiple,
        "nargs": nargs,
        "sep": None,
        "source": source or {"kind": "none"},
    }


def _leaf(name, params=(), **scope):
    return {"name": name, "params": list(params), "commands": {}, "group": False, **scope}


def _group(name, commands, params=(), **scope):
    return {"name": name, "params": list(params), "commands": commands, "group": True, **scope}


def _walk(*owners):
    return {"admission": "walk", "owners": list(owners)}


def _owner(*owners):
    return {"admission": "owner", "owners": list(owners)}


USE_CASE = {"kind": "payload", "key": "docker_use_cases", "sort": True}


def _use_case_option():
    return _param(["--use-case"], "use_case", source=USE_CASE)


def _tree() -> "dict[str, Any]":
    run = _group(
        "run",
        {
            "install": _leaf("install"),
            "a-flash": _leaf("a-flash", [_param(["--level"], "level")], **_walk("a")),
            "b-flash": _leaf("b-flash", **_walk("b")),
            "lib-flash": _leaf("lib-flash", **_walk("lib")),
            "a-tool": _leaf("a-tool", **_owner("a")),
            "lib-tool": _leaf("lib-tool", **_owner("lib")),
        },
    )
    docker = _group(
        "docker",
        {
            "build": _leaf(
                "build",
                [
                    _param(
                        ["--project"],
                        "project",
                        source={"kind": "payload", "key": "active_projects", "sort": True},
                    )
                ],
            ),
            "compose": _group(
                "compose",
                {
                    "up": _leaf(
                        "up",
                        [
                            _param([], "use_case", source=USE_CASE),
                            _param(
                                [],
                                "service",
                                source={
                                    "kind": "payload",
                                    "key": "docker_services_by_use_case",
                                    "by_positional": "use_case",
                                    "sort": True,
                                },
                            ),
                        ],
                    )
                },
            ),
        },
    )
    return _group(
        "otto",
        {
            "run": run,
            "docker": docker,
            "host": _group(
                "host",
                {},
                [
                    _param(
                        [],
                        "host_id",
                        source={
                            "kind": "payload",
                            "key": "hosts",
                            "lab_scoped": True,
                            "sort": True,
                            "always": ["local"],
                        },
                    )
                ],
            ),
            "test": _leaf(
                "test",
                [
                    _param([], "names", nargs=-1, source={"kind": "tests"}),
                    _param(["-m"], "markers", source={"kind": "markers"}),
                ],
            ),
            "a-verb": _leaf("a-verb", **_owner("a")),
            # b's verb registered scoped=False: hidden while b takes no part, unfiltered inside
            "wide": _leaf("wide", [_use_case_option()], **_owner("b"), scoped=False),
            # b's scoped group with one `__cli_scoped__ = False` leaf
            "grp": _group(
                "grp",
                {
                    "open": _leaf("open", [_use_case_option()], **_owner("b"), scoped=False),
                    "closed": _leaf("closed", [_use_case_option()], **_owner("b")),
                },
                **_owner("b"),
            ),
        },
        [
            _param(
                ["--lab", "-l"],
                "labs",
                multiple=True,
                source={"kind": "payload", "key": "offered_labs", "sort": True, "sep": "+"},
            ),
            _param(["--include-projects", "-I"], "include_projects", multiple=True),
            _param(["--exclude-projects", "-E"], "exclude_projects", multiple=True),
        ],
    )


def _record(name, patterns, requires=()):
    return {
        "name": name,
        "root": f"/projects/{name}",
        "lab_patterns": patterns,
        "requires": list(requires),
    }


NAMES: "dict[str, Any]" = {
    "project_scopes": [
        _record("a", ["alpha.*"], ["lib"]),
        _record("b", ["beta.*"]),
        _record("lib", ["gamma.*"]),
    ],
    "offered_labs": ["alpha1", "beta1", "gamma1"],
    "labs": ["alpha1", "beta1", "delta1", "gamma1"],
    "builtin_markers": ["otto_builtin"],
    "hosts": ["alpha1-dut", "c.a", "c.b", "local"],
    "hosts_by_lab": {"alpha1": ["alpha1-dut", "c.a", "c.b"]},
    "docker_use_cases": ["a-stack", "b-stack", "lib-stack"],
    "docker_services_by_use_case": {"a-stack": ["web"], "b-stack": ["web", "cache"]},
    "active_projects": ["a", "b", "lib"],
    "owners": {
        "docker_use_cases": {"a-stack": ["a"], "b-stack": ["b"], "lib-stack": ["lib", "lib"]},
        "docker_services_by_use_case": {
            "a-stack": {"web": ["a"]},
            "b-stack": {"web": ["b"], "cache": ["a"]},
        },
        "docker_images": {},
        "active_projects": {"a": ["a"], "b": ["b"], "lib": ["lib"]},
        "inventory_names": {},
        "hosts": {"c.a": ["a"], "c.b": ["b"]},
    },
}
TESTS = sc.TestNames(names=["test_a"], markers=["amark"], check_due=False)


def _answer(
    words: str,
    env: "dict[str, str] | None" = None,
    names: "dict[str, Any] | None" = None,
    tree: "dict[str, Any] | None" = None,
    tests: "sc.TestNames | None" = TESTS,
) -> "list[str]":
    """Answer the TAB on *words* (bash's split: a trailing space completes a new word)."""
    parts = sc.split_arg_string(words)
    cword = len(parts) - (0 if words.endswith(" ") else 1)
    args, frag = parts[1:cword], (parts[cword] if cword < len(parts) else "")
    tree = tree or _tree()
    names = NAMES if names is None else names
    environ = env or {}
    res = sc.resolve(tree, args, {})
    scope = sc._offer_scope(names, res, environ)
    return sc.complete(tree, res, frag, environ, sc.Payloads(names, tests, scope=scope))


def _offer(words: str, env: "dict[str, str] | None" = None) -> "sc.OfferScope | None":
    res = sc.resolve(_tree(), sc.split_arg_string(words)[1:], {})
    return sc._offer_scope(NAMES, res, env or {})


# --- the switches the walk records ----------------------------------------------


def test_repeated_and_comma_switches():
    comma = _answer("otto -E a,b run ")
    assert comma == _answer("otto -E a -E b run ")
    assert comma == _answer("otto --exclude-projects=a --exclude-projects b run ")
    assert comma == ["install", "lib-flash", "lib-tool"]
    offer = _offer("otto -E a,b run")
    assert offer is not None
    assert offer.kept == frozenset({"lib"})
    # The names are normalised: `-E A` is `-E a`.
    assert _answer("otto -E A run ") == _answer("otto -E a run ")


def test_switch_after_lab():
    after = _answer("otto -l beta1 -I a run ")
    assert after == _answer("otto -I a -l beta1 run ")
    # -I a forces a on against the lab; a requires lib, so lib's standalone is offered too
    assert after == ["install", "a-flash", "b-flash", "a-tool", "lib-tool"]
    offer = _offer("otto -I a -l beta1 run")
    assert offer is not None
    assert offer.kept == frozenset({"a", "b"})
    assert offer.visible == frozenset({"a", "b", "lib"})


def test_otto_lab_env_with_switch():
    env = {"OTTO_LAB": "beta1"}
    assert _answer("otto -I a run ", env) == _answer("otto -l beta1 -I a run ")
    assert _answer("otto run ", env) == ["install", "b-flash"]
    # the flag wins over the envvar
    assert _answer("otto -l alpha1 run ", env) == ["install", "a-flash", "a-tool", "lib-tool"]


def test_no_switch_and_no_lab_filters_nothing():
    assert _offer("otto run") is None
    assert _offer("otto -I a run") is None  # -I alone drops nothing
    assert _answer("otto run ") == [
        "install",
        "a-flash",
        "b-flash",
        "lib-flash",
        "a-tool",
        "lib-tool",
    ]


def test_nested_descent_keeps_switches():
    assert _answer("otto -E a docker build --project ") == ["b", "lib"]
    assert _answer("otto -E a docker compose up ") == ["b-stack", "lib-stack"]
    # a service follows its own use-case's owner, one level down
    assert _answer("otto -l beta1 docker compose up b-stack ") == ["web"]
    assert _answer("otto -l alpha1 docker compose up b-stack ") == ["cache"]


def test_container_ids_follow_their_project():
    assert _answer("otto -l alpha1 host ") == ["alpha1-dut", "c.a", "local"]
    assert _answer("otto -E a host ") == ["alpha1-dut", "c.b", "local"]
    assert _answer("otto host ") == ["alpha1-dut", "c.a", "c.b", "local"]


def test_the_root_menu_hides_a_dropped_projects_verbs_scoped_or_not():
    assert _answer("otto -l alpha1 ") == ["run", "docker", "host", "test", "a-verb"]
    assert _answer("otto -l beta1 ") == ["run", "docker", "host", "test", "wide", "grp"]


def test_unscoped_subtree_unfiltered():
    every = ["a-stack", "b-stack", "lib-stack"]
    # a root verb registered scoped=False
    assert _answer("otto -l alpha1 wide --use-case ") == every
    # one `__cli_scoped__ = False` leaf under a scoped group, beside a scoped one
    assert _answer("otto -l alpha1 grp open --use-case ") == every
    assert _answer("otto -l alpha1 grp closed --use-case ") == ["a-stack"]


def test_unscoped_verb_still_computes_the_scope():
    tree = _tree()
    res = sc.resolve(tree, ["-E", "a", "wide", "--use-case"], {})
    assert res.unscoped
    offer = sc._offer_scope(NAMES, res, {})
    assert offer is not None
    assert "a" not in offer.kept
    payloads = sc.Payloads(NAMES, TESTS, scope=offer)
    assert sc.complete(tree, res, "", {}, payloads) == ["a-stack", "b-stack", "lib-stack"]


def test_typed_hidden_name_descends():
    assert "a-flash" not in _answer("otto -l beta1 run ")
    assert _answer("otto -l beta1 run a-flash --") == ["--level"]


def test_lab_tab_offers_the_writers_offered_labs_and_every_lab_under_an_include():
    assert _answer("otto -l ") == ["alpha1", "beta1", "gamma1"]
    assert _answer("otto -E a -l ") == ["alpha1", "beta1", "gamma1"]
    # An -I name forces its project on under any lab, so every lab is offered.
    every = ["alpha1", "beta1", "delta1", "gamma1"]
    assert _answer("otto -I a -l ") == every
    assert _answer("otto -I a -E b -l ") == every
    # An -I with no name in it forces nothing on.
    assert _answer("otto -I , -l ") == ["alpha1", "beta1", "gamma1"]


def test_markers_keep_the_builtin_markers():
    assert _answer("otto test -m ") == ["amark", "otto_builtin"]
    none_kept = sc.TestNames(names=[], markers=[], check_due=False)
    assert _answer("otto -E a,b,lib test -m ", tests=none_kept) == ["otto_builtin"]


# --- one decision, one place ----------------------------------------------------


def test_the_root_selection_params_are_the_clis():
    from otto.cli.invoke import SELECTION_PARAMS

    assert tuple(sc._ROOT_SELECTION) == SELECTION_PARAMS


_UNDECLARED = [{"name": "u", "root": "/u", "lab_patterns": None, "requires": []}]


@pytest.mark.parametrize("records", [NAMES["project_scopes"], _UNDECLARED], ids=["declared", "not"])
@pytest.mark.parametrize(
    "words", ["otto ", "otto -l beta1 ", "otto -E a ", "otto -I a ", "otto -I a -l beta1 "]
)
@pytest.mark.parametrize("env", [{}, {"OTTO_LAB": "alpha1"}], ids=["no-env", "otto-lab"])
def test_the_can_drop_mirror_is_the_leafs(records, words, env):
    from otto.pre_lab_scope import can_drop, declares_scope

    res = sc.resolve(_tree(), sc.split_arg_string(words)[1:], {})
    labs = sc.selected_labs(res.root_lab_values, env)
    exclude = res.root_exclude or []
    leaf = can_drop(labs=labs, exclude=exclude, declared=lambda: declares_scope(records))
    assert sc._can_drop(records, labs, res) is leaf


@pytest.mark.parametrize(
    "value", [[], ["a", "b"], ["a", 3], [None], "ab", None, {"a": 1}, ("a",), [["a"]]]
)
def test_the_str_list_mirror_is_the_leafs(value):
    from otto.pre_lab_scope import valid_str_list

    assert sc.valid_str_list(value) is valid_str_list(value)


def test_the_element_checked_lists_are_the_caches():
    from otto.config import completion_cache as cc

    checked = {k for k, spec in cc.NAMES_KEYS.items() if spec.valid is cc._valid_str_list}
    assert checked == sc._CHECKED_LISTS


# --- malformed metadata hands over ----------------------------------------------


def _with(path: "tuple[str, ...]", value: Any) -> "dict[str, Any]":
    names = copy.deepcopy(NAMES)
    target = names
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return names


def _tree_with(path: "tuple[str, ...]", key: str, value: Any) -> "dict[str, Any]":
    tree = _tree()
    node = tree
    for name in path:
        node = node["commands"][name]
    node[key] = value
    return tree


@pytest.mark.parametrize(
    ("words", "names", "tree"),
    [
        pytest.param("otto run ", _with(("project_scopes",), {"a": 1}), None, id="scopes-not-list"),
        pytest.param("otto run ", _with(("project_scopes",), ["a"]), None, id="scope-not-dict"),
        pytest.param(
            "otto -l alpha1 run ",
            _with(("project_scopes", 0, "lab_patterns"), ["("]),
            None,
            id="pattern-does-not-compile",
        ),
        pytest.param(
            "otto -E a run ",
            _with(("project_scopes", 0, "requires"), "lib"),
            None,
            id="requires-not-list",
        ),
        pytest.param(
            "otto -l alpha1 docker compose up ",
            _with(("owners", "docker_use_cases", "a-stack"), "a"),
            None,
            id="owner-list-not-list",
        ),
        pytest.param(
            "otto -l alpha1 docker compose up b-stack ",
            _with(("owners", "docker_services_by_use_case"), {"b-stack": ["b"]}),
            None,
            id="nested-owner-map-flat",
        ),
        pytest.param("otto -l alpha1 host ", _with(("owners",), []), None, id="owners-not-dict"),
        pytest.param(
            "otto -l alpha1 docker compose up ",
            _with(("owners",), {k: v for k, v in NAMES["owners"].items() if k != "hosts"}),
            None,
            id="owners-missing-a-key",
        ),
        pytest.param(
            "otto -l alpha1 docker compose up ",
            _with(("owners", "no_such_payload"), {}),
            None,
            id="owners-unknown-key",
        ),
        pytest.param("otto -l ", _with(("offered_labs",), ["alpha1", 3]), None, id="offered-labs"),
        pytest.param("otto -I a -l ", _with(("labs",), ["alpha1", 3]), None, id="labs"),
        pytest.param(
            "otto test -m ", _with(("builtin_markers",), [None]), None, id="builtin-markers"
        ),
        pytest.param(
            "otto -l alpha1 run ",
            None,
            _tree_with(("run", "a-flash"), "admission", "bogus"),
            id="node-admission",
        ),
        pytest.param(
            "otto -l alpha1 run ",
            None,
            _tree_with(("run", "a-flash"), "owners", "a"),
            id="node-owners",
        ),
        pytest.param(
            "otto -l alpha1 wide --use-case ",
            None,
            _tree_with(("wide",), "scoped", "no"),
            id="node-scoped",
        ),
    ],
)
def test_malformed_scope_metadata_hands_over(words, names, tree):
    with pytest.raises(sc.Handover) as raised:
        _answer(words, names=names, tree=tree)
    assert raised.value.stale, raised.value.reason
