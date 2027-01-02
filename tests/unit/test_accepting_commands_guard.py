"""No function that decides marking, attaching or completion coverage names a command.

Whether a command accepts registered options is its registration's answer
(``accepts_options``, else whether it uses the lab), never a list of command
names, and which classes cover a command is its path's answer
(``otto.params.covering``), the same for every command, ``host`` included. A
name typed into one of the functions that decide it would make one command
behave differently from another with the same declaration.

The scan reads the source, so it imports nothing it judges.
"""

import ast
import importlib.util
from pathlib import Path

from otto.cli.builtin_commands import builtin_command_names
from tests._fixtures.source_scan import spells_any


def _source(module: str) -> Path:
    spec = importlib.util.find_spec(module)
    assert spec is not None, module
    assert spec.origin is not None, module
    return Path(spec.origin)


SRC = _source("otto").parent

DECIDERS = {
    "otto.cli.invoke": [
        "spec_accepts_options",
        "leaf_accepts_options",
        "pending_options",
        "settle_options",
        "attached_params",
        "offered_options",
        "completion_candidates",
        "_cached_candidates",
        "live_candidates",
        "covering_uses",
        "offer_gate",
        "kept_projects",
        "prepare_command_options",
    ],
    "otto.cli.registry": ["collect_option_candidates"],
    "otto.params": ["covering", "entry_covers"],
    "otto._shim_complete": ["_params", "_options", "_positionals"],
}
"""Per module, the functions that decide whether a command marks, attaches or completes flags."""


def _functions(module: str) -> "dict[str, ast.FunctionDef]":
    tree = ast.parse(_source(module).read_text())
    return {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}


def test_every_decider_exists():
    """A renamed or removed function cannot silently leave the guard."""
    missing = [
        f"{module}.{name}"
        for module, names in DECIDERS.items()
        for functions in (_functions(module),)
        for name in names
        if name not in functions
    ]
    assert missing == []


def test_no_function_that_decides_marking_attaching_or_completion_names_a_command():
    names = set(builtin_command_names())
    found = [
        f"{module}.{function.name} names {node.value!r} (line {node.lineno})"
        for module, wanted in DECIDERS.items()
        for functions in (_functions(module),)
        for function in (functions[name] for name in wanted)
        for node in ast.walk(function)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in names
    ]
    assert found == []


_GONE = ("OPTION_GROUPS", "OPTION_VERBS", "option_group", "closed_to_options")


def test_option_groups_and_option_verbs_are_gone():
    """The fixed lists of command names that marked or closed a command are gone, and unread."""
    found = [
        f"{path.relative_to(SRC)}: {name}"
        for path in sorted(SRC.rglob("*.py"))
        for name in sorted(_identifiers_among(path.read_text(), _GONE))
    ]
    assert found == []


def test_the_scan_finds_a_gone_name_only_where_it_is_an_identifier():
    """Positive controls: a use is found, however spelled; a mention in a comment is not."""
    assert _identifiers_among("x = OPTION_GROUPS\n", _GONE) == {"OPTION_GROUPS"}
    assert _identifiers_among("from a.b import option_group\n", _GONE) == {"option_group"}
    assert _identifiers_among("def closed_to_options(): pass\n", _GONE) == {"closed_to_options"}
    # Python reads identifiers NFKC-normalised: a fullwidth letter is the same name.
    assert _identifiers_among("x = \uff2fPTION_VERBS\n", _GONE) == {"OPTION_VERBS"}
    assert _identifiers_among("# OPTION_GROUPS\nx = 'option_group'\n", _GONE) == set()


def _identifiers_among(text: str, names: "tuple[str, ...]") -> "set[str]":
    """Those of *names* that *text* uses as an identifier; parsed only if it spells one."""
    if not spells_any(text, names):
        return set()
    return _identifiers(ast.parse(text)) & set(names)


def _identifiers(tree: ast.Module) -> "set[str]":
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.alias):
            names.add(node.name.rpartition(".")[2])
    return names
