"""The guard that keeps a guest-reaching bed test out of `make coverage-bed-unix` (#1769).

`coverage-bed` runs in two halves so a slim bed (the unix lab alone: test1, test2,
test3) can run one of them:

- `make coverage-bed-unix` selects the bed half minus `embedded` and `bed_guests`;
- `make coverage-bed-guests` selects the bed half's `embedded` or `bed_guests` items.

A test that reaches a guest outside the unix lab (a BusyBox guest, test4 or a Zephyr
board behind it, ubu2404) and carries neither mark lands in the unix half. On tech1 it
passes, because tech1 has every guest; on a slim bed it fails. Nothing would say so
until a slim bed ran it, so this guard says so at collection, on every run that
collects it (`make collect-check` collects the whole tree at every Python tip).

The evidence is read independently of the stamps it checks. The stamps
(`tests/integration/busybox_bed/conftest.py` by directory,
`tests/integration/host/conftest.py` by parameter VALUE, and the hand-declared
`pytestmark`s) decide the mark; this reads what a test names:

- its nodeid's parameter id components;
- the xdist groups it joins: a guest's group is the guest's lock;
- the string constants its function (and its decorators) spell, docstring left out.

Each is matched against the guests' tokens, derived from the lab file rather than
listed: every element and host the tech1 lab file puts outside the `unix` lab, by
name and by address, plus the parameter spellings tests/conftest.py gives them.

One more rule, per module: a bed-half module whose string constants name a guest
anywhere (a helper, a module constant) must mark at least one of its items, so a
new module that reaches test4 through a helper does not pass unremarked.

The residual gaps, named: a test that reaches a guest only through a fixture, helper,
class attribute or module constant that spells the guest elsewhere (another module,
or a module where some other item is already marked) is invisible here, and so is a
guest the lab file does not declare. None is silent: on a slim bed such a test fails,
loudly, since the guest is not there. RFC 5737 addresses are no evidence (the guests
sit there, but so do the addresses tests dial to reach nothing); names are.
"""

from __future__ import annotations

import ast
import functools
import inspect
import ipaddress
import re
import textwrap
from collections.abc import Iterable
from pathlib import Path
from typing import Any

UNIX_LAB = "unix"
"""The lab a slim bed carries; a host outside it is a guest (`gate_scope.BED_GOAL_LABS`)."""

MARKS = frozenset({"embedded", "bed_guests"})
"""The marks that put a bed-half item in `coverage-bed-guests`."""

COVERAGE_EXCLUDED = frozenset(
    {"stability", "browser", "busybox", "conformance", "kmodcov", "release_proof"}
)
"""The tiers the Makefile's M_COVERAGE deselects (tests/unit pins the two equal): an item
carrying one is in neither half, so the guard leaves it to its own lane."""

_NODEID_ID = re.compile(r"\[([^\[\]]*)\](?:@[^\[\]]*)?$")


_DOCUMENTATION_NETS = tuple(
    ipaddress.ip_network(net) for net in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")
)
"""RFC 5737's example ranges. The guests behind test1 and test4 sit there, and so do the
throwaway addresses many tests dial to reach nothing, so an address there is no evidence."""


def _is_evidence_address(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return not any(address in net for net in _DOCUMENTATION_NETS)


@functools.cache
def lab_guest_tokens(tech: str = "tech1") -> frozenset[str]:
    """Return the names of every host *tech*'s lab file keeps out of `unix`, and the
    addresses of those reached on the lab network (test4's), not RFC 5737's."""
    from tests._fixtures.labdata import flat_hosts

    tokens: set[str] = set()
    for host in flat_hosts(tech, with_labs=True):
        if UNIX_LAB in host.get("labs", []):
            continue
        for key in ("element", "name"):
            value = host.get(key)
            if isinstance(value, str) and value:
                tokens.add(value)
        ip = host.get("ip")
        if isinstance(ip, str) and _is_evidence_address(ip):
            tokens.add(ip)
    return frozenset(tokens)


@functools.cache
def _token_pattern(tokens: frozenset[str]) -> re.Pattern[str]:
    words = sorted(tokens, key=len, reverse=True)
    return re.compile(r"(?<![\w.])(?:" + "|".join(map(re.escape, words)) + r")(?![\w.])")


def marks_of(item: Any) -> set[str]:
    """The names of *item*'s marks: what `-m` reads (``keywords`` also holds node names)."""
    return {mark.name for mark in item.iter_markers()}


def _strings(node: ast.AST) -> Iterable[str]:
    """Yield the string constants under *node*, leaving out every docstring."""
    docstrings: set[int] = set()
    for owner in ast.walk(node):
        if isinstance(owner, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = owner.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                docstrings.add(id(body[0].value))
    for sub in ast.walk(node):
        if (
            isinstance(sub, ast.Constant)
            and isinstance(sub.value, str)
            and id(sub) not in docstrings
        ):
            yield sub.value


@functools.cache
def _module_tree(path: Path) -> ast.Module | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return None


def _function_strings(item: Any) -> tuple[str, ...]:
    function = getattr(item, "function", None)
    if function is None:
        return ()
    return _strings_of_function(function)


@functools.cache
def _strings_of_function(function: Any) -> tuple[str, ...]:
    """One parse per function, however many parametrized items share it."""
    try:
        source = textwrap.dedent(inspect.getsource(function))
        tree = ast.parse(source)
    except (OSError, TypeError, SyntaxError):
        return ()
    return tuple(_strings(tree))


def item_evidence(item: Any, tokens: frozenset[str], guest_groups: frozenset[str]) -> str | None:
    """Return why *item* reaches a guest, or None when nothing it names is a guest's."""
    pattern = _token_pattern(tokens)
    match = _NODEID_ID.search(item.nodeid)
    if match:
        # whole components however they are joined: `-`, `:`, `[`; never inside a word
        named = sorted(set(pattern.findall(match.group(1))))
        if named:
            return f"its parameter id names {', '.join(named)}"
    groups = {
        (mark.args[:1] or (mark.kwargs.get("name"),))[0]
        for mark in item.iter_markers(name="xdist_group")
    }
    held = groups & guest_groups
    if held:
        return f"it joins the guest xdist group {', '.join(sorted(held))}"
    for text in _function_strings(item):
        found = pattern.search(text)
        if found:
            return f"its function spells {found.group(0)!r}"
    return None


def _module_evidence(path: Path, tokens: frozenset[str]) -> str | None:
    tree = _module_tree(path)
    if tree is None:
        return None
    pattern = _token_pattern(tokens)
    for text in _strings(tree):
        found = pattern.search(text)
        if found:
            return found.group(0)
    return None


def in_the_bed_half(item: Any) -> bool:
    """Whether *item* is in M_COVERAGE_BED: integration or embedded, and no excluded tier."""
    marks = marks_of(item)
    if COVERAGE_EXCLUDED & marks:
        return False
    return "integration" in marks or "embedded" in marks


def guard(items: list[Any], extra_tokens: Iterable[str], guest_groups: Iterable[str]) -> list[str]:
    """Return one line per bed item that reaches a guest unmarked; empty when every one is."""
    bed = [item for item in items if in_the_bed_half(item)]
    if not bed:
        return []
    tokens = lab_guest_tokens() | frozenset(extra_tokens)
    groups = frozenset(guest_groups)
    problems: list[str] = []
    by_module: dict[Path, list[Any]] = {}
    for item in bed:
        by_module.setdefault(Path(item.path), []).append(item)
        if MARKS & marks_of(item):
            continue
        why = item_evidence(item, tokens, groups)
        if why:
            problems.append(f"{item.nodeid}: {why}")
    for path, members in by_module.items():
        if any(MARKS & marks_of(item) for item in members):
            continue
        named = _module_evidence(path, tokens)
        if named:
            problems.append(
                f"{path.as_posix()}: the module spells {named!r} and none of its bed items "
                f"is marked"
            )
    return problems


def report(problems: list[str]) -> str:
    """The collection error for *problems*: what is wrong and the two ways to fix it."""
    return (
        "a bed test reaches a lab guest outside the unix lab but is marked neither "
        "`bed_guests` nor `embedded`, so `make coverage-bed-unix` would run it on a slim "
        "bed that has no such guest (#1769, tests/_fixtures/bed_guests.py):\n  "
        + "\n  ".join(problems)
        + "\nMark it `@pytest.mark.bed_guests` (or the module's `pytestmark`), or stop "
        "naming the guest if the test does not reach it."
    )
