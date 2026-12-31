"""The guard that keeps each bed test in the part of `make coverage-bed` that has its hosts (#1769).

`coverage-bed` has three parts, so a bed that has only some of the lab's hosts can run
the part that fits it:

- `make coverage-bed-unix`: the bed half without `embedded`, `bed_guests` and `bed_modules`.
  It reaches test1, test2 and test3 and loads no kernel module, so a bed with only those
  hosts serves it.
- `make coverage-bed-modules`: the items marked `bed_modules`, which load a kernel module on
  a host (they need guests that can be rebooted and kernels they may break).
- `make coverage-bed-guests`: the items marked `embedded` or `bed_guests`, which reach a
  guest outside the unix lab: the Zephyr boards, the BusyBox guests, test4, ubu2404.

The three select the bed half exactly, once each. A test that sits in the wrong part passes
on the full bed, where every host is there, and fails on a smaller one. Nothing would say
so until that bed ran it, so this guard says so at collection, on every run that collects
it (`make collect-check` collects the whole tree at every Python tip). It refuses, naming
the item:

- an item that names a guest outside the unix lab and carries neither guest mark;
- an item that carries the marks of two parts;
- an item, whatever its marks, that names a guest sharing no lab with the Makefile's
  `GUESTS_LABS` (the old-kernel `kmodcov` guests): the guests part's bed holds exactly those
  labs, so it does not reserve that host; its own tier (`kmodcov`) takes it out of the
  bed half, or the lab joins the list;
- an item without `bed_modules` that loads or unloads a kernel module, or installs a `kmod`
  product, in its own function or in a fixture or helper it uses from `tests/`;
- an item without `bed_modules` that names a kernel-module guest (`ubumod1`, `ubumod2`) or the
  `modules` lab in a list of labs (`BED_LABS=modules`): the guests only a runner has are the
  modules part's hosts, so they are no guest of the guests part (`module_guest_tokens`).

What a test names is read independently of the marks it is checked against. Read, for an item:

- the parameter id components of its node id, and its parameter values (nested);
- the xdist groups it joins: a guest's group is the guest's lock;
- the strings of its function, decorators left out, of the fixtures it uses (for a guest not
  the autouse ones: a lab loader names test4 without dialling it; for a module, all of them),
  and of the `tests/` functions those call by name, docstrings left out.

And, for each bed test file: a guest name or a module command written anywhere in it outside
a docstring (a mapping, an f-string, a class attribute, a method reached through `self`) needs
at least one of the file's bed tests to carry the matching mark; otherwise the file is
refused, naming the string and its line. A guest of a lab outside `GUESTS_LABS` written in a
bed test file is refused whatever the file's marks, since no mark of a sibling makes it
reachable and a test that really reaches it belongs in its own tier. This rule runs only
where whole files were collected on purpose (`--collect-only` with no node id and no
`--lf`/`--ff`), since a node id leaves out the marked siblings it counts;
`make collect-check` runs it at every Python tip. A keyword argument or a dict entry with a
string value reads as `name = "value"`, so `DeclaredEntry(kind="kmod")` and
`{"kind": "kmod"}` are module declarations.

The guest tokens come from the lab file, not from a list: every element and host
`tests/_fixtures/lab_data/tech1/lab.jsonnet` puts outside the `unix` lab, by name, address and
host id, plus the parameter spellings `tests/conftest.py` gives them. The tokens of the
guests outside `GUESTS_LABS` are the same tokens, kept to the hosts none of whose labs is on
that list (:func:`unreserved_guest_tokens`).

Missed, and not tried: a guest that only a conftest's autouse fixture reaches (those fixtures
are not read); a guest or a module command that only a shared helper's constant holds; a wrong
test in a file that already has the mark; a lab chosen by name; a `kmod` product declared in a
settings file; a name built at run time; a guest outside `GUESTS_LABS` that only a helper
module with no bed test of its own spells (the file rule reads bed test files); and any code
outside `tests/`. Such a test passes on
the full bed and fails on one without that host, where it shows.
"""

from __future__ import annotations

import ast
import functools
import inspect
import re
import textwrap
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

from tests._fixtures.node_ids import param_id_parts, tokens_named
from tests._fixtures.paths import TESTS_ROOT

UNIX_LAB = "unix"
"""The lab a bed with only test1-3 carries; a host outside it is a guest."""

GUEST_MARKS = frozenset({"embedded", "bed_guests"})
"""The marks that put a bed-half item in `coverage-bed-guests`."""

MODULES_MARK = "bed_modules"
"""The mark that puts a bed-half item in `coverage-bed-modules`."""

MODULES_LAB = "modules"
"""The lab of the kernel-module guests. Its guests belong to the modules part, not the guests part:
a test that names one, or the lab, is judged by `bed_modules` (:func:`module_guest_tokens`)."""

PART_MARKS: dict[str, frozenset[str]] = {
    "guests": GUEST_MARKS,
    "modules": frozenset({MODULES_MARK}),
}
"""Each marked part's marks; the unix part is the rest of the bed half."""

COVERAGE_EXCLUDED = frozenset(
    {
        "stability",
        "browser",
        "busybox",
        "conformance",
        "kmodcov",
        "release_proof",
        "host_record_generation",
    }
)
"""The tiers the Makefile's M_COVERAGE deselects (tests/unit pins the two equal): an item
carrying one is in no part, so the guard leaves it to its own lane."""

NOT_A_HOST_READER = (
    "json",
    "tomllib",
    "tomli",
    "yaml",
    "pickle",
    "marshal",
    "plistlib",
    "CoverageStore",
    "Capture",
    "loader",
)
"""Receivers whose `load` reads a file and loads nothing into a kernel: the parsers, otto's
coverage store, capture and tracefile loader classes."""

_LOADS_A_MODULE_WORDS = (
    r"\b(?:insmod|rmmod|modprobe)\b"
    r"|\bkind\s*=\s*[\"']kmod(?:cov)?[\"']|[\"']kind[\"']\s*:\s*[\"']kmod(?:cov)?[\"']"
    r"|\.insmod\("
)
_LOADS_A_MODULE_ARGV = r"^host .+ load$"
_LOADS_A_MODULE_BY_RECEIVER = rf"(?s:^(?!(?:{'|'.join(NOT_A_HOST_READER)})\.load\($).*\.load\($)"
_LOADS_A_MODULE = re.compile(
    f"{_LOADS_A_MODULE_WORDS}|{_LOADS_A_MODULE_BY_RECEIVER}|{_LOADS_A_MODULE_ARGV}"
)
"""What loads or unloads a kernel module, or declares a `kmod` or `kmodcov` product or tool.

Besides the words and the declaration: a call of `.insmod(`; `.load(` on any receiver (a name, a
subscript, a call, an awaited result) but the readers of :data:`NOT_A_HOST_READER`; and the argv
form `"host", <id>, "load"` of `otto host`.
:func:`_strings` writes a call as its callee and `(`, and an argv list as `host <id> load`."""

_LOADS_A_MODULE_NOT_BY_CALL = re.compile(f"{_LOADS_A_MODULE_WORDS}|{_LOADS_A_MODULE_ARGV}")
"""What loads a module in a test marked `embedded`: the same, but `.load(` on a receiver is not.

A Zephyr board's `load(binary, name=...)` puts a binary on the board; it loads no kernel module,
and the mark cannot be put right (`bed_modules` is for hosts that run a kernel). The words, the
declarations and the argv form of `otto host` stay."""


def _module_pattern(marks: "set[str]") -> "re.Pattern[str]":
    """Return the pattern that says a test with *marks* loads a kernel module."""
    return _LOADS_A_MODULE_NOT_BY_CALL if "embedded" in marks else _LOADS_A_MODULE


def in_modules_lab_only(host: dict[str, Any]) -> bool:
    """Whether *host*, an entry of ``flat_hosts(tech, with_labs=True)``, is a module guest.

    A host of the `modules` lab and of no lab the bed otherwise carries: test1 and test2 are in
    that lab too, and are Unix VMs, so only the hosts that are in no other lab are guests.
    """
    return host.get("labs") == [MODULES_LAB]


def in_unix_lab(host: dict[str, Any]) -> bool:
    """Whether *host*, an entry of ``flat_hosts(tech, with_labs=True)``, is in the `unix` lab.

    The one place that says which hosts a bed with only test1-3 carries; the guard's guest
    tokens and the conformance suite's parts (:func:`unix_lab_elements`) both read it.
    """
    return UNIX_LAB in host.get("labs", [])


@functools.cache
def unix_lab_elements(tech: str = "tech1") -> frozenset[str]:
    """Return the elements of every host *tech*'s lab file puts in the `unix` lab.

    What `make conformance-bed-unix` owns: a cell of one of them, or a container on one.
    """
    from tests._fixtures.labdata import flat_hosts

    return frozenset(
        element
        for host in flat_hosts(tech, with_labs=True)
        if in_unix_lab(host) and isinstance(element := host.get("element"), str) and element
    )


def _host_tokens(host: dict[str, Any]) -> set[str]:
    """The names, address and host id of one flat lab entry; what a test writes to reach it."""
    from otto.host.remote_host import make_host_id

    tokens: set[str] = set()
    for key in ("element", "name", "ip"):
        value = host.get(key)
        if isinstance(value, str) and value:
            tokens.add(value)
    element = host.get("element")
    if isinstance(element, str) and element:
        tokens.add(make_host_id(element, host.get("board"), host.get("slot")))
    return tokens


@functools.cache
def module_guest_tokens(tech: str = "tech1") -> frozenset[str]:
    """Return the names, addresses and host ids of every kernel-module guest *tech*'s lab file has.

    They are in no lab the guests part reserves and are not Unix VMs of the unix part, so a test
    that reaches one is in the modules part: marked `bed_modules`, which is the part whose bed
    holds them (:func:`module_guest_evidence`).
    """
    from tests._fixtures.labdata import flat_hosts

    tokens: set[str] = set()
    for host in flat_hosts(tech, with_labs=True):
        if in_modules_lab_only(host):
            tokens |= _host_tokens(host)
    return frozenset(tokens)


@functools.cache
def lab_guest_tokens(
    tech: str = "tech1", *, sharing_no_lab_with: frozenset[str] | None = None
) -> frozenset[str]:
    """Return the names, addresses and host ids of every host *tech*'s lab file keeps out of `unix`.

    The module guests are left out: they have a part of their own (:func:`module_guest_tokens`).

    A host id is what the loader makes of the element, board and slot (`zephyr37-llext`), made
    by the function that makes it (`otto.host.remote_host.make_host_id`). With
    *sharing_no_lab_with*, only the hosts none of whose labs is among those: the guests a view
    holding exactly those labs does not carry (:func:`unreserved_guest_tokens`).
    """
    from tests._fixtures.labdata import flat_hosts

    tokens: set[str] = set()
    for host in flat_hosts(tech, with_labs=True):
        if in_unix_lab(host) or in_modules_lab_only(host):
            continue
        if sharing_no_lab_with is not None and sharing_no_lab_with & set(host.get("labs", [])):
            continue
        tokens |= _host_tokens(host)
    return frozenset(tokens)


@functools.cache
def _token_pattern(tokens: frozenset[str]) -> re.Pattern[str]:
    words = sorted(tokens, key=len, reverse=True)
    return re.compile(r"(?<![\w.])(?:" + "|".join(map(re.escape, words)) + r")(?![\w.])")


def _docstring_ids(node: ast.AST) -> set[int]:
    ids: set[int] = set()
    for owner in ast.walk(node):
        if isinstance(owner, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = owner.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                ids.add(id(body[0].value))
    return ids


def _strings(node: ast.AST) -> Iterator[tuple[str, int]]:
    """Yield ``(text, line)`` for what *node* writes as a string, leaving out every docstring.

    A string constant is itself; a keyword argument or a dict entry whose value is a string
    constant also yields `name = "value"`, so `DeclaredEntry(kind="kmod")` and `{"kind": "kmod"}`
    read as the declaration they are. A call of an attribute yields its callee and `(`
    (`host.load(`), so a verb called on a host is read as written; the argv `["host", id, "load"]`
    yields `host <id> load`.
    """
    docstrings = _docstring_ids(node)
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            if id(sub) not in docstrings:
                yield sub.value, sub.lineno
        elif isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute):
            yield f"{ast.unparse(sub.func)}(", sub.lineno
        elif isinstance(sub, ast.List | ast.Tuple) and _is_host_load_argv(sub.elts):
            yield f"host {ast.unparse(sub.elts[1])} load", sub.lineno
        elif isinstance(sub, ast.keyword) and sub.arg and _is_text(sub.value):
            yield f'{sub.arg} = "{sub.value.value}"', sub.value.lineno
        elif isinstance(sub, ast.Dict):
            for key, value in zip(sub.keys, sub.values, strict=True):
                if key is not None and _is_text(key) and _is_text(value):
                    yield f'{key.value} = "{value.value}"', value.lineno


def _is_host_load_argv(elts: "list[ast.expr]") -> bool:
    """Whether *elts* is the argv ``["host", <id>, "load", ...]``."""
    return (
        len(elts) >= 3
        and isinstance(elts[0], ast.Constant)
        and elts[0].value == "host"
        and isinstance(elts[2], ast.Constant)
        and elts[2].value == "load"
    )


def _is_text(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _under(path: str | None, root: Path) -> bool:
    if not path:
        return False
    try:
        Path(path).resolve().relative_to(root)
    except ValueError:
        return False
    return True


@functools.cache
def _tree_of(path: Path) -> ast.Module | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return None


def _function_tree(function: Callable[..., Any], root: Path) -> ast.AST | None:
    """Parse *function* when its file is under *root*, its decorators left out.

    A decorator runs once, at import: `@pytest.mark.parametrize` listing guests beside a Unix row
    says what the rows are, not what the body does, and the rows are judged by their parameters.
    """
    try:
        if not _under(inspect.getsourcefile(function), root):
            return None
        tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    except (OSError, TypeError, SyntaxError):
        return None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            node.decorator_list = []
    return tree


@functools.cache
def _read(
    function: Callable[..., Any], root: Path
) -> tuple[tuple[str, ...], tuple[Callable[..., Any], ...]]:
    """Return the strings *function* itself spells and the functions it calls by name."""
    tree = _function_tree(function, root)
    if tree is None:
        return (), ()
    scope = getattr(function, "__globals__", {})
    called = (scope.get(node.id) for node in ast.walk(tree) if isinstance(node, ast.Name))
    return (
        tuple(text for text, _line in _strings(tree)),
        tuple(value for value in called if inspect.isfunction(value)),
    )


@functools.cache
def _spelled(function: Callable[..., Any], pattern: re.Pattern[str], root: Path) -> str | None:
    """Return what *pattern* first finds in *function* or the `tests/` functions it calls by name.

    Asked once per function: thousands of items share their fixtures and their parametrized
    function, and parsing the source for each item doubled the time of every collection.
    """
    seen: set[Callable[..., Any]] = set()
    pending = [function]
    while pending:
        current = inspect.unwrap(pending.pop())
        if current in seen:
            continue
        seen.add(current)
        texts, called = _read(current, root)
        for text in texts:
            found = pattern.search(text)
            if found:
                return found.group(0)
        pending.extend(called)
    return None


def unreserved_guest_tokens(tech: str = "tech1") -> frozenset[str]:
    """Return the tokens of the guests whose lab the guests part does not reserve.

    The guests part runs on a bed whose view is the Makefile's ``GUESTS_LABS``
    (``scripts/bed_lease.py`` refuses a narrower one), so a host sharing no lab with that list
    is not on it. The list is read from the Makefile, the tokens from :func:`lab_guest_tokens`.
    """
    from tests._fixtures.lane_labs import needed_labs

    return lab_guest_tokens(tech, sharing_no_lab_with=frozenset(needed_labs("GUESTS_LABS")))


def _marks(item: Any) -> set[str]:
    return {mark.name for mark in item.iter_markers()}


def _fixture_functions(item: Any, *, for_guests: bool) -> list[Callable[..., Any]]:
    """Return the fixture functions *item* uses; for a guest, the autouse ones are left out."""
    info = getattr(item, "_fixtureinfo", None)
    defs = getattr(info, "name2fixturedefs", None) or {}
    return [
        chain[-1].func
        for chain in defs.values()
        if chain and not (for_guests and getattr(chain[-1], "_autouse", False))
    ]


def _code_of(item: Any, *, for_guests: bool) -> list[Callable[..., Any]]:
    function = getattr(item, "function", None)
    return ([function] if function is not None else []) + _fixture_functions(
        item, for_guests=for_guests
    )


def in_the_bed_half(item: Any) -> bool:
    """Whether *item* is in M_COVERAGE_BED: integration or embedded, and no excluded tier."""
    marks = _marks(item)
    if COVERAGE_EXCLUDED & marks:
        return False
    return bool({"integration", "embedded"} & marks)


def _item_evidence(
    item: Any,
    tokens: frozenset[str],
    pattern: re.Pattern[str],
    groups: frozenset[str],
    root: Path,
) -> tuple[str, str] | None:
    """Return ``(kind, what)`` for the first thing in *item* that names one of *tokens*, or None.

    THE one walk of an item's evidence, in order: the parametrize id, a parameter value, an
    ``xdist_group`` of *groups*, then the strings of the function, its fixtures and its helpers
    (a *pattern* match). The kinds are ``id``, ``value``, ``group`` and ``code``.
    """
    named = param_id_parts(item.nodeid) & tokens
    if named:
        return "id", ", ".join(sorted(named))
    callspec = getattr(item, "callspec", None)
    if callspec is not None:
        valued = set().union(*(tokens_named(v, tokens) for v in callspec.params.values()))
        if valued:
            return "value", ", ".join(sorted(valued))
    joined = {
        (mark.args[:1] or (mark.kwargs.get("name"),))[0]
        for mark in item.iter_markers(name="xdist_group")
    }
    held = joined & groups
    if held:
        return "group", ", ".join(sorted(held))
    for code in _code_of(item, for_guests=True):
        found = _spelled(code, pattern, root)
        if found:
            return "code", found
    return None


def guest_evidence(
    item: Any, tokens: frozenset[str], guest_groups: frozenset[str], root: Path = TESTS_ROOT
) -> str | None:
    """Return why *item* reaches a guest outside the unix lab, or None when nothing it names is."""
    found = _item_evidence(item, tokens, _token_pattern(tokens), guest_groups, root)
    if found is None:
        return None
    kind, what = found
    return {
        "id": f"its parameter id names {what}",
        "value": f"a parameter value names {what}",
        "group": f"it joins the guest xdist group {what}",
        "code": f"its function, a fixture or a helper spells {what!r}",
    }[kind]


def module_evidence(item: Any, root: Path = TESTS_ROOT) -> str | None:
    """Return what in *item*'s own code or fixtures loads a kernel module, or None."""
    for code in _code_of(item, for_guests=False):
        found = _spelled(code, _module_pattern(_marks(item)), root)
        if found:
            return found
    return None


_MODULES_LAB_NAMED = re.compile(
    rf"(?<=[=,]){re.escape(MODULES_LAB)}(?![\w.\-])|(?<![\w.\- ]){re.escape(MODULES_LAB)}(?=,)"
)
"""The modules lab named in a list of labs (`BED_LABS=modules`, `unix,modules`, `modules,unix`).

It follows `=` or `,` and may be followed by a space (`BED_LABS=modules make vm-health`). The bare
word is not read: a test spells it as the kbuild target (`make modules`), in `/proc/modules` and
in `/lib/modules`, in six bed files today, and none of them names the lab."""


@functools.cache
def module_guest_pattern(tech: str = "tech1") -> re.Pattern[str]:
    """What a string writes when it names a module guest or the modules lab."""
    tokens = module_guest_tokens(tech)
    words = [_token_pattern(tokens).pattern] if tokens else []
    return re.compile("|".join([*words, _MODULES_LAB_NAMED.pattern]))


def module_guest_evidence(item: Any, root: Path = TESTS_ROOT) -> str | None:
    """Return what in *item* names a module guest or the modules lab, or None.

    Read as a guest is (:func:`guest_evidence`, through :func:`_item_evidence`): the parametrize
    id, a parameter value, then the strings of the function and of the fixtures and helpers it
    calls (a conftest's autouse fixture is left out).
    """
    found = _item_evidence(item, module_guest_tokens(), module_guest_pattern(), frozenset(), root)
    return None if found is None else found[1]


def file_evidence(path: Path, pattern: re.Pattern[str]) -> tuple[str, int] | None:
    """Return the first string in *path* outside a docstring that *pattern* finds, and its line."""
    tree = _tree_of(path)
    for text, line in _strings(tree) if tree is not None else ():
        found = pattern.search(text)
        if found:
            return found.group(0), line
    return None


def _file_problems(
    bed: list[Any],
    guest_pattern: re.Pattern[str],
    root: Path,
    unreserved_pattern: re.Pattern[str] | None = None,
) -> list[tuple[Any, str]]:
    """Refuse a bed test file that writes a guest or a module command and has no matching mark.

    And one that writes a guest the guests part does not reserve, whatever its marks: a mark on the
    file's other tests cannot make that host reachable, so only the file's own tier can.
    """
    by_file: dict[Path, list[Any]] = {}
    for item in bed:
        path = Path(str(item.path))
        if _under(str(path), root):
            by_file.setdefault(path, []).append(item)
    found: list[tuple[Any, str]] = []
    for path, members in by_file.items():
        marks = set().union(*(_marks(item) for item in members))
        # A file is a board's only when each of its tests is: a host's load may sit in another.
        loads = _module_pattern(set.intersection(*(_marks(item) for item in members)))
        for pattern, wanted, mark in (
            (guest_pattern, GUEST_MARKS, "either guest mark"),
            (loads, frozenset({MODULES_MARK}), "`bed_modules`"),
            (module_guest_pattern(), frozenset({MODULES_MARK}), "`bed_modules`"),
        ):
            hit = None if wanted & marks else file_evidence(path, pattern)
            if hit:
                text, line = hit
                why = f"its file writes {text!r} at line {line}, "
                tail = _NOT_A_HOST if pattern is loads else ""
                message = f"{members[0].nodeid}: {why}but none of its bed tests has {mark}{tail}"
                found.append((members[0], message))
        hit = file_evidence(path, unreserved_pattern) if unreserved_pattern is not None else None
        if hit:
            text, line = hit
            why = f"its file writes {text!r} at line {line}"
            found.append((members[0], f"{members[0].nodeid}: {why}{_UNRESERVED_TAIL}"))
    return found


_NOT_A_HOST = " (a receiver that is no host goes on NOT_A_HOST_READER in bed_parts.py)"

_UNRESERVED_TAIL = (
    ", a guest in no lab of GUESTS_LABS, so the guests part does not reserve it. Mark the test "
    "with its own tier (`kmodcov` for the old-kernel guests), or add the lab to GUESTS_LABS "
    "in the Makefile"
)


def parts_of(item: Any) -> list[str]:
    """Return the marked parts *item* carries a mark of, in :data:`PART_MARKS` order."""
    marks = _marks(item)
    return [part for part, names in PART_MARKS.items() if names & marks]


def guard_items(
    items: list[Any],
    extra_tokens: Iterable[str],
    guest_groups: Iterable[str],
    root: Path = TESTS_ROOT,
    *,
    whole_files: bool = True,
) -> list[tuple[Any, str]]:
    """Return ``(item, line)`` for each bed item that sits in the wrong part; empty when all fit.

    Fixtures and helpers are read when their source is under *root*. The file rule (a bed test
    file that writes a guest or a module command and has no matching mark) is judged only when
    *whole_files* says every test of each file was collected on purpose: a selection by node id
    leaves out the marked siblings whose marks the rule counts.
    """
    bed = [item for item in items if in_the_bed_half(item)]
    if not bed:
        return []
    tokens = lab_guest_tokens() | frozenset(extra_tokens)
    unreserved = unreserved_guest_tokens()
    groups = frozenset(guest_groups)
    found: list[tuple[Any, str]] = []
    for item in bed:
        # No xdist group: those are the reserved guests' locks.
        away = guest_evidence(item, unreserved, frozenset(), root) if unreserved else None
        if away:
            found.append((item, f"{item.nodeid}: {away}{_UNRESERVED_TAIL}"))
            continue
        held = parts_of(item)
        if len(held) > 1:
            line = f"{item.nodeid}: it carries the marks of two parts, {' and '.join(held)}"
            found.append((item, line))
            continue
        if "guests" not in held:
            why = guest_evidence(item, tokens, groups, root)
            if why:
                found.append((item, f"{item.nodeid}: {why}, but it is marked neither guest mark"))
        if "modules" not in held:
            loaded = module_evidence(item, root) or module_guest_evidence(item, root)
            if loaded:
                reached = f"{item.nodeid}: it reaches {loaded!r}, but it is not `bed_modules`"
                found.append((item, reached + _NOT_A_HOST))
    if not whole_files:
        return found
    refused = {str(item.nodeid).partition("::")[0] for item, _line in found}
    rest = [item for item in bed if str(item.nodeid).partition("::")[0] not in refused]
    return found + _file_problems(
        rest, _token_pattern(tokens), root, _token_pattern(unreserved) if unreserved else None
    )


def report(problems: list[str]) -> str:
    """The collection error for *problems*: what is wrong and the ways to fix it."""
    return (
        "a bed test is in the wrong part of `make coverage-bed` (#1769, "
        "tests/_fixtures/bed_parts.py):\n  "
        + "\n  ".join(problems)
        + "\nMark one that reaches a guest outside the unix lab `@pytest.mark.bed_guests` and one "
        "that loads a kernel module `@pytest.mark.bed_modules` (or the module's `pytestmark`); "
        "stop naming the host or the module if the test does not reach it; never both marks."
    )
