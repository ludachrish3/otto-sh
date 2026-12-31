"""Checks of a kind: where code asks a host, a frame or a connection which kind it is.

``scripts/check_shrinking_rules.py`` counts what this module finds per rule, kind
and file against ``scripts/shrinking_rules_baseline.txt``. The contract, held
row by row by ``tests/unit/scripts/test_kind_checks.py``:

1. Scope: every ``.py`` file under :data:`SCOPE`.
2. A stock value is a host or frame class otto ships (:data:`HOST_CLASSES`,
   :data:`FRAME_CLASSES`), an attribute of one (``BashFrame.type_name``), or a
   connection, host family or frame name it registers, as any string literal.
   A name is a stock class only when it resolves to one: imported from the
   module that defines it or a package above that module, or read in that
   module. A name holds a stock value when it is bound exactly once at module
   level, by a plain assignment or by unpacking a literal, to a value that
   holds one; or when it is imported (a function's own imports included) from
   an in-tree module where it is so bound. A parameter or a local named like a
   module constant is not the constant.
3. A place is a comparison, whatever its operators; a call to ``isinstance``
   or ``issubclass`` (both operands); or a ``case`` pattern (a bare
   ``case name:`` captures). It holds a stock value in an operand: itself, or a
   member of a tuple, list, set, dict's keys, ``|`` union, starred item or
   ``frozenset``/``set``/``tuple``/``list`` call. Each distinct stock value of
   a place counts once, under its kind. A comparison chain that holds one is
   refused outright. Two more spellings are places: a name ``is_<kind>`` or
   ``_is_<kind>`` (a function, a parameter, or an assignment, annotation,
   unpacking or ``:=`` target, a name or an attribute) under ``src/otto``, and
   a function named ``applicable_cell`` under ``tests/conformance``.
4. A value that only shares a stock spelling is named, with its reason, in
   :data:`NOT_A_KIND` (by what the other operand ends in) or
   :data:`NOT_A_KIND_BINDINGS` (a module binding, for the strings it names).
5. A file the check cannot read or analyse fails the check by name, with its
   error; it is never counted as clean.

Not followed, and review owns it: a name bound more than once or anywhere but
at the top of its module; an attribute of anything but a stock class or a
module (a class's own attributes included); a function's return, string
building and ``getattr``; a lookup keyed by a kind (``{"ssh": f}[host.term]``,
``.get(host.term)``); a method on a kind's name (``host.term.startswith(...)``,
``type(host).__name__ == "UnixHost"``). Three local forms are still read as the module's
constant of the same name: a ``nonlocal`` name, a comprehension's target read from a lambda
inside it, and a ``case [first, *rest]`` capture.
"""

import ast
import importlib.util
import itertools
import re
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath

FINDER_VERSION = 1
"""Raised when the finder starts to see places it did not: a change of policy, named in
the pull request. ``--against`` does not compare lists written by different finders."""

FACT_SCOPE = "src/otto"
"""Where a fact named after a kind is a place."""
CELL_SCOPE = "tests/conformance"
"""Where a hand-written ``applicable_cell`` is a place."""
SCOPE = (FACT_SCOPE, CELL_SCOPE)
"""The directories whose ``.py`` files are checked, relative to the checkout."""

HOST_CLASSES: "Mapping[str, str]" = {
    "DockerContainerHost": "otto.host.docker_host",
    "EmbeddedHost": "otto.host.embedded_host",
    "LocalHost": "otto.host.local_host",
    "RemoteHost": "otto.host.remote_host",
    "UnixHost": "otto.host.unix_host",
    "ZephyrHost": "otto.host.embedded_host",
}
"""The host classes otto ships, each with the module that defines it."""
FRAME_CLASSES: "Mapping[str, str]" = {
    "AshFrame": "otto.host.command_frame",
    "BashFrame": "otto.host.command_frame",
    "RawFrame": "otto.host.command_frame",
    "ZephyrFrame": "otto.host.command_frame",
    "ZephyrSerialFrame": "otto.host.command_frame",
}
"""The command frame classes otto ships, each with the module that defines it."""
CONNECTION_NAMES = frozenset(
    {"console", "ftp", "nc", "scp", "sftp", "shell", "ssh", "telnet", "tftp"}
)
FAMILY_NAMES = frozenset({"busybox", "container", "embedded", "local", "unix", "zephyr"})
FRAME_NAMES = frozenset({"ash", "bash", "raw", "zephyr-serial"})
"""The registered frame names less "zephyr", which is a family name too and counts as one."""

HOST_RULE = "no-host-class-check"
FRAME_RULE = "no-frame-class-check"
CONNECTION_RULE = "no-connection-name-compare"
FAMILY_RULE = "no-host-family-name-compare"
FRAME_NAME_RULE = "no-frame-name-compare"
FACT_RULE = "no-kind-named-fact"
CELL_RULE = "no-handwritten-applicable-cell"
CHAIN_RULE = "no-chained-kind-compare"

_FACT_HOST = (
    "Read a named fact from the host instead: a field or property with a default, which the "
    "host entry, the OS profile and the host class can override."
)
_FACT_CLASS = "Read a named fact from the {0} instead: a property of its class with a default."
_ADD = (
    " If there is none, add it to the class that owns it, named after what this code needs to "
    "know, not after the {0}."
)
_UNDECIDED = (
    "A branch on a kind is written for the kinds its author knew: {0} that a project registers "
    "lands on whichever side it happens to match ({1}), and nobody decided which. "
)
MESSAGES: "Mapping[str, str]" = {
    HOST_RULE: "this asks which host class otto shipped the host as. "
    + _UNDECIDED.format(
        "a host class", "by inheriting a checked class or by falling to the default"
    )
    + _FACT_HOST
    + _ADD.format("class"),
    FRAME_RULE: "this asks which command frame class otto shipped. "
    + _UNDECIDED.format("a frame", "by inheriting a checked class or by falling to the default")
    + _FACT_CLASS.format("frame")
    + _ADD.format("class"),
    CONNECTION_RULE: "this compares with the registered name of a connection or transfer type "
    "otto ships. "
    + _UNDECIDED.format("a connection type", "usually the default")
    + _FACT_CLASS.format("connection")
    + _ADD.format("name"),
    FAMILY_RULE: "this compares with a host family otto ships (an os_type, host class name or "
    "OS profile). "
    + _UNDECIDED.format("a host class or OS profile", "usually the default")
    + _FACT_HOST
    + _ADD.format("family"),
    FRAME_NAME_RULE: "this compares with the registered name of a command frame otto ships. "
    + _UNDECIDED.format("a frame", "usually the default")
    + _FACT_CLASS.format("frame")
    + _ADD.format("name"),
    FACT_RULE: "this fact is named after a kind, so the code that reads it branches on that "
    "kind. "
    + _UNDECIDED.format("a class", "by whatever the fact's author wrote")
    + "Name the fact after what the code needs to know (does the shell print an exit status) "
    "and give it a default on the class that owns it; for a host, the host entry, the OS "
    "profile and the host class can override it.",
    CELL_RULE: "this conformance module writes its own function deciding which cells its "
    "contract applies to, read from whatever its author chose, so a new kind of host is judged "
    "by what that author knew and a fix in one module reaches no other. Declare what the "
    "contract needs where the cells are drawn; if a host does not state such a fact yet, add "
    "it to the class that owns it, named after what the contract needs to know.",
    CHAIN_RULE: "this chained comparison holds a stock value, so it makes more than one check "
    "in one expression, and the list, which counts each stock value of a comparison, would "
    "hide the second. Split it into separate comparisons, or better, read a named fact.",
}
"""Each rule's message: what to do instead."""

CLASS_RULES: "Mapping[str, Mapping[str, str]]" = {
    HOST_RULE: HOST_CLASSES,
    FRAME_RULE: FRAME_CLASSES,
}
STRING_RULES: "Mapping[str, frozenset[str]]" = {
    CONNECTION_RULE: CONNECTION_NAMES,
    FAMILY_RULE: FAMILY_NAMES,
    FRAME_NAME_RULE: FRAME_NAMES,
}
VOCABULARIES: "Mapping[str, frozenset[str]]" = {
    **{rule: frozenset(classes) for rule, classes in CLASS_RULES.items()},
    **STRING_RULES,
}
"""Each comparison rule and the stock values it counts."""

_CLASS_RULE = {name: rule for rule, classes in CLASS_RULES.items() for name in classes}
_CLASS_MODULE = {
    name: module for classes in CLASS_RULES.values() for name, module in classes.items()
}
_STRING_RULE = {word: rule for rule, words in STRING_RULES.items() for word in words}


def _words(name: str, suffix: str) -> "set[str]":
    """Every run of a class name's snake-case words, its *suffix* dropped."""
    words = re.findall(r"[A-Z][a-z]*", name.removesuffix(suffix))
    return {
        "_".join(words[i:j]).lower() for i, j in itertools.combinations(range(len(words) + 1), 2)
    }


FACT_WORDS = frozenset(
    set().union(*(_words(c, "Host") for c in HOST_CLASSES))
    | set().union(*(_words(c, "Frame") for c in FRAME_CLASSES))
    | FAMILY_NAMES
    | {f.replace("-", "_") for f in FRAME_NAMES}
    | CONNECTION_NAMES
)
"""The kinds a fact must not be named after: the tables' words, and every run of a class's."""
_FACT = re.compile(rf"^_?is_({'|'.join(sorted(FACT_WORDS))})(_host|_frame|_term)?$")


@dataclass(frozen=True)
class NotAKind:
    """An operand that holds a value spelled like a stock name and is something else."""

    ends_in: str
    """``.attr`` for an attribute, ``name`` for a bare name, ``name()`` for a call to a
    name or attribute."""
    words: "frozenset[str]"
    """The stock words the row excuses, as few as the tree needs."""
    reason: str

    def matches(self, operand: ast.expr) -> bool:
        """Whether *operand* ends in what this row names."""
        if self.ends_in.startswith("."):
            return isinstance(operand, ast.Attribute) and operand.attr == self.ends_in[1:]
        if self.ends_in.endswith("()"):
            return isinstance(operand, ast.Call) and _last_name(operand.func) == self.ends_in[:-2]
        return isinstance(operand, ast.Name) and operand.id == self.ends_in


NOT_A_KIND: "tuple[NotAKind, ...]" = (
    NotAKind(".dial", frozenset({"ssh"}), "a console server's dial mode (ssh or direct)"),
    NotAKind(".service", frozenset({"ftp", "ssh", "telnet"}), "a service named from a banner"),
    NotAKind("connection_protocol()", frozenset({"ssh"}), "a transfer's underlying protocol"),
    NotAKind(".kind", frozenset({"embedded"}), "a product's kind: how it is built"),
    NotAKind(
        "coverage",
        frozenset({"embedded"}),
        "the settings' [coverage] table, whose sections are settings keys",
    ),
)
"""Operands whose other side is not a kind check for the string vocabularies, with the reason."""


@dataclass(frozen=True)
class NotAKindBinding:
    """A module binding that holds stock spellings for something else."""

    words: "frozenset[str]"
    """The stock strings it holds for that: the only ones it exempts."""
    reason: str


NOT_A_KIND_BINDINGS: "Mapping[str, NotAKindBinding]" = {
    "otto.host.userland.SUDO_FORM_SHELL": NotAKindBinding(
        frozenset({"shell"}), "a sudo form: how sudo runs the shell"
    ),
    "otto.host.userland.PROBED_APPLETS": NotAKindBinding(
        frozenset({"nc", "scp"}), "the applets a userland probe looks for"
    ),
    "otto.check.proven.ORDERED_COMPONENTS": NotAKindBinding(
        frozenset({"bash"}), "software components whose versions are ordered"
    ),
    "otto.logger.management._NOT_FORWARDED": NotAKindBinding(
        frozenset({"raw"}), "attribute names a stream does not forward"
    ),
    "otto.tunnel._tunnel_rows._ADD_TOOLS": NotAKindBinding(
        frozenset({"bash"}), "the programs every tunnel hop must have"
    ),
    "otto.host.survey.owners._BUSYBOX": NotAKindBinding(
        frozenset({"busybox"}), "the busybox binary, in a process owner's name"
    ),
    "otto.link.container._CONTAINER_MODE": NotAKindBinding(
        frozenset({"container"}),
        "docker's network mode text (host, container:<id>), not a host's kind",
    ),
    "otto.host.builtin_hosts.BUILTIN_LOCAL_HOST_ID": NotAKindBinding(
        frozenset({"local"}), "the built-in local host's id"
    ),
    "tests.conformance._venue.PARTS": NotAKindBinding(
        frozenset({"unix"}), "the names of the bed's parts"
    ),
    "tests.conformance._login_child.CONTAINER": NotAKindBinding(
        frozenset({"container"}), "a login wrapper's argv word for its container form"
    ),
}
"""Module bindings (``module.NAME``) that hold stock strings for something else: a comparison
with one is no check of a kind for those strings."""


@dataclass(frozen=True)
class Stock:
    """One stock value found: the rule that counts it, and its kind."""

    rule: str
    kind: str


@dataclass(frozen=True)
class Found:
    """A place, or a refused chain: a rule, a kind, where it is, and its first source line."""

    rule: str
    kind: str
    path: str
    line: int
    source: str

    @property
    def key(self) -> str:
        """The list line this place counts toward, without its count."""
        return f"{self.rule} {self.kind} {self.path}"


# --- Names and scopes ---------------------------------------------------------------------


def module_name(rel: str) -> str:
    """Return *rel*'s module: ``src/otto/a.py`` is ``otto.a``, ``tests/x/c.py`` ``tests.x.c``."""
    parts = list(PurePosixPath(rel).with_suffix("").parts)
    if parts[0] == "src":
        parts = parts[1:]
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _imports(statement: ast.stmt, package: str) -> "dict[str, tuple[str, str | None]]":
    """Return the names *statement* imports, each with (module, name); ``None``: the module."""
    found: dict[str, tuple[str, str | None]] = {}
    if isinstance(statement, ast.Import):
        for alias in statement.names:
            if alias.asname:
                found[alias.asname] = (alias.name, None)
            else:
                head = alias.name.split(".")[0]
                found[head] = (head, None)
    elif isinstance(statement, ast.ImportFrom):
        base = statement.module or ""
        if statement.level:
            parent = package.split(".")
            parent = parent[: len(parent) - statement.level + 1]
            base = ".".join([*parent, base] if base else parent)
        for alias in statement.names:
            if alias.name != "*":
                found[alias.asname or alias.name] = (base, alias.name)
    return found


_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


@dataclass(frozen=True)
class Scope:
    """What a module, function or class body binds, read from its own nodes."""

    kind: str
    """``module``, ``function`` or ``class``."""
    counts: "Counter[str]"
    """How many times each name is bound in this scope, nested scopes left out."""
    imports: "Mapping[str, tuple[str, str | None]]"
    """The names this scope binds by an import, each with its last (module, name)."""
    declared_global: "frozenset[str]" = frozenset()


def _arguments(args: ast.arguments) -> "list[ast.arg]":
    every = [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
    return [a for a in every if a is not None]


def read_scope(node: ast.AST, package: str) -> Scope:
    """Return what *node* (a module, a function, a lambda or a class) binds in its own scope.

    The walk is iterative and does not enter a nested function, lambda, class or
    comprehension, whose own names are theirs; what such a node binds here is its name,
    and what it evaluates here (decorators, defaults, bases, a first iterable) is walked.
    """
    counts: Counter[str] = Counter()
    imports: dict[str, tuple[str, str | None]] = {}
    declared: set[str] = set()
    if isinstance(node, (*_FUNCTIONS, ast.Lambda)):
        counts.update(a.arg for a in _arguments(node.args))
    body = getattr(node, "body", [])
    todo: list[ast.AST | None] = list(body) if isinstance(body, list) else [body]
    while todo:
        inner = todo.pop()
        if inner is None:  # a keyword-only argument without a default
            continue
        if isinstance(inner, (*_FUNCTIONS, ast.ClassDef)):
            counts[inner.name] += 1
            todo += inner.decorator_list
            todo += (
                [*inner.args.defaults, *inner.args.kw_defaults]
                if isinstance(inner, _FUNCTIONS)
                else [*inner.bases, *inner.keywords]
            )
        elif isinstance(inner, ast.Lambda):
            todo += [*inner.args.defaults, *inner.args.kw_defaults]
        elif isinstance(inner, _COMPREHENSIONS):
            todo.append(inner.generators[0].iter)
        elif isinstance(inner, (ast.Import, ast.ImportFrom)):
            bound = _imports(inner, package)
            counts.update(bound.keys())
            imports.update(bound)
        elif isinstance(inner, (ast.Global, ast.Nonlocal)):
            declared.update(inner.names)
        else:
            if isinstance(inner, ast.Name) and isinstance(inner.ctx, (ast.Store, ast.Del)):
                counts[inner.id] += 1
            name = getattr(inner, "name", None)
            if isinstance(name, str) and isinstance(inner, (ast.ExceptHandler, ast.MatchAs)):
                counts[name] += 1
            todo += ast.iter_child_nodes(inner)
    for name in declared:
        counts.pop(name, None)
    kind = "module" if isinstance(node, ast.Module) else "class"
    if isinstance(node, (*_FUNCTIONS, ast.Lambda)):
        kind = "function"
    return Scope(kind, counts, imports, frozenset(declared))


def assigned(statement: ast.stmt) -> "Iterator[tuple[str, ast.expr]]":
    """Yield the names a plain assignment binds with their values, literal unpacking split."""
    pairs: list[tuple[ast.expr, ast.expr]] = []
    if isinstance(statement, ast.Assign):
        pairs = [(target, statement.value) for target in statement.targets]
    elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
        pairs = [(statement.target, statement.value)]
    while pairs:
        target, value = pairs.pop(0)
        if isinstance(target, ast.Name):
            yield target.id, value
        elif (
            isinstance(target, (ast.Tuple, ast.List))
            and isinstance(value, (ast.Tuple, ast.List))
            and len(target.elts) == len(value.elts)
            and not any(isinstance(e, ast.Starred) for e in (*target.elts, *value.elts))
        ):
            pairs += list(zip(target.elts, value.elts, strict=True))


@dataclass
class Module:
    """One file: its tree, and the module-level names this check follows."""

    name: str
    tree: ast.Module
    package: str
    scope: Scope
    values: "dict[str, ast.expr]" = field(default_factory=dict)
    """Names bound exactly once, by a plain assignment or a literal unpacking at the top."""
    imported: "dict[str, tuple[str, str | None]]" = field(default_factory=dict)
    """Names bound exactly once, by an import."""


def read_module(rel: str, tree: ast.Module) -> Module:
    """Read *tree*'s module-level names: the ones bound once, and how."""
    name = module_name(rel)
    package = name if rel.endswith("__init__.py") else name.rpartition(".")[0]
    scope = read_scope(tree, package)
    module = Module(name, tree, package, scope)
    for statement in tree.body:
        for bound, value in assigned(statement):
            if scope.counts[bound] == 1:
                module.values[bound] = value
    for bound, target in scope.imports.items():
        if scope.counts[bound] == 1:
            module.imported[bound] = target
    return module


def _is_stock_class(name: str, module: str) -> bool:
    """Whether *name*, imported from or read in *module*, is the stock class it spells."""
    home = _CLASS_MODULE.get(name)
    return home is not None and (module == home or home.startswith(f"{module}."))


class Table:
    """Every module's followed names, resolved on demand to the stock values they hold."""

    def __init__(self, modules: "Iterable[Module]") -> None:
        self.modules = {m.name: m for m in modules}
        self._packages = {
            ".".join(name.split(".")[:i])
            for name in self.modules
            for i in range(1, name.count(".") + 2)
        }
        self._stocks: dict[tuple[str, str], frozenset[Stock]] = {}
        self._classes: dict[tuple[str, str], frozenset[str]] = {}
        self.excused: dict[str, set[str]] = {}
        """Each NOT_A_KIND_BINDINGS entry resolved, with the strings it exempted."""
        self.reached: dict[str, set[str]] = {}
        """Each NOT_A_KIND row, by what it ends in, with the words it excused."""

    def is_module(self, name: str) -> bool:
        """Whether *name* is an in-tree module or package."""
        return name in self._packages

    def module_of(self, target: "tuple[str, str | None]") -> "str | None":
        """Return the in-tree module an import *target* names, if it names one."""
        dotted = target[0] if target[1] is None else f"{target[0]}.{target[1]}"
        return dotted if self.is_module(dotted) else None

    def target_classes(self, target: "tuple[str, str | None]") -> "frozenset[str]":
        """Return the stock class an import *target* is, if it is one."""
        module, name = target
        if name is None:
            return frozenset()
        if _is_stock_class(name, module):
            return frozenset({name})
        return self.classes(module, name)

    def target_stocks(self, target: "tuple[str, str | None]") -> "frozenset[Stock]":
        """Return the stock values an import *target* holds."""
        module, name = target
        if name is None or self.module_of(target) is not None:
            return frozenset()
        if _is_stock_class(name, module):
            return frozenset({Stock(_CLASS_RULE[name], name)})
        return self.stocks(module, name)

    def classes(self, module: str, name: str) -> "frozenset[str]":
        """Return the stock class *module*'s once-bound *name* is, if any."""
        key = (module, name)
        if key not in self._classes:
            self._classes[key] = frozenset()  # a cycle holds nothing
            mod = self.modules.get(module)
            value = mod.values.get(name) if mod else None
            if mod is not None and value is not None:
                self._classes[key] = Context(self, mod).stock_classes(value)
        return self._classes[key]

    def stocks(self, module: str, name: str) -> "frozenset[Stock]":
        """Return the stock values *module*'s once-bound *name* holds, less its exemption."""
        key = (module, name)
        if key not in self._stocks:
            self._stocks[key] = frozenset()  # a cycle holds nothing
            mod = self.modules.get(module)
            value = mod.values.get(name) if mod else None
            if mod is not None and value is not None:
                self._stocks[key] = self._exempted(
                    f"{module}.{name}", Context(self, mod).values(value)
                )
        return self._stocks[key]

    def _exempted(self, binding: str, held: "frozenset[Stock]") -> "frozenset[Stock]":
        exemption = NOT_A_KIND_BINDINGS.get(binding)
        if exemption is None:
            return held
        dropped = {s for s in held if s.rule in STRING_RULES and s.kind in exemption.words}
        self.excused.setdefault(binding, set()).update(s.kind for s in dropped)
        return held - dropped


@dataclass(frozen=True)
class Context:
    """Where an expression is read: its module, the scopes around it, its comprehension names."""

    table: Table
    module: Module
    scopes: "tuple[Scope, ...]" = ()
    """The function and class scopes around the expression, outermost first."""
    shadowed: "frozenset[str]" = frozenset()

    def _ref(self, name: str) -> "tuple[str, str | None] | None":
        """Return the (module, name) bare *name* reads; ``None``: not followed."""
        if name in self.shadowed:
            return None
        for depth, scope in enumerate(reversed(self.scopes)):
            if name in scope.declared_global:
                break
            if scope.kind == "class":
                if depth == 0 and name in scope.counts:
                    return None  # a class's own name
                continue  # a class body does not enclose the functions in it
            if name in scope.counts:
                own_import = depth == 0 and scope.counts[name] == 1 and name in scope.imports
                return scope.imports[name] if own_import else None
        mod = self.module
        if name in mod.imported:
            return mod.imported[name]
        return (mod.name, name)

    def module_of(self, node: ast.expr) -> "str | None":
        """Return the in-tree module *node* (a name or a dotted name) is, if any."""
        if isinstance(node, ast.Name):
            ref = self._ref(node.id)
            return (
                self.table.module_of(ref)
                if ref is not None and ref[0] != self.module.name
                else None
            )
        if isinstance(node, ast.Attribute):
            base = self.module_of(node.value)
            if base is not None and self.table.is_module(f"{base}.{node.attr}"):
                return f"{base}.{node.attr}"
        return None

    def stock_classes(self, node: ast.expr) -> "frozenset[str]":
        """Return the stock class *node* is, when it resolves to one."""
        if isinstance(node, ast.Name):
            ref = self._ref(node.id)
            if ref is None:
                return frozenset()
            return self.table.target_classes(ref)
        if isinstance(node, ast.Attribute):
            module = self.module_of(node.value)
            if module is not None:
                return self.table.target_classes((module, node.attr))
        return frozenset()

    def values(self, node: ast.expr) -> "frozenset[Stock]":
        """Return every stock value *node* holds, through collection members and names."""
        text = _literal(node)
        if text is not None:
            rule = _STRING_RULE.get(text)
            return frozenset({Stock(rule, text)}) if rule else frozenset()
        parts = _members(node)
        if parts is not None:
            return frozenset().union(*(self.values(part) for part in parts))
        if isinstance(node, ast.Name):
            ref = self._ref(node.id)
            return self.table.target_stocks(ref) if ref is not None else frozenset()
        if isinstance(node, ast.Attribute):
            classes = self.stock_classes(node)
            if classes:
                return frozenset(Stock(_CLASS_RULE[c], c) for c in classes)
            owners = self.stock_classes(node.value)
            if owners:
                return frozenset(Stock(_CLASS_RULE[o], f"{o}.{node.attr}") for o in owners)
            module = self.module_of(node.value)
            if module is not None:
                return self.table.target_stocks((module, node.attr))
        return frozenset()


def _literal(node: ast.expr) -> "str | None":
    """Return *node*'s text when it is a string literal, or an f-string with no placeholder."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr) and all(isinstance(v, ast.Constant) for v in node.values):
        return "".join(str(v.value) for v in node.values if isinstance(v, ast.Constant))
    return None


def _chain(node: ast.expr, op: "type[ast.operator] | None" = None) -> "list[ast.expr]":
    """Return the operands of a left-nested chain of binary operations, without recursion.

    Only the operations of type *op* when given (``a | b | c``), else of any operator.
    """
    rights: list[ast.expr] = []
    while isinstance(node, ast.BinOp) and (op is None or isinstance(node.op, op)):
        rights.append(node.right)
        node = node.left
    return [node, *reversed(rights)]


def _members(node: ast.expr) -> "list[ast.expr] | None":
    """Return what a collection *node* is made of; ``None`` when it is no collection."""
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return list(node.elts)
    if isinstance(node, ast.Starred):
        return [node.value]
    if isinstance(node, ast.Dict):
        return [k for k in node.keys if k is not None]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _chain(node, ast.BitOr)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"frozenset", "set", "tuple", "list"}
        and len(node.args) == 1
        and not node.keywords
    ):
        return [node.args[0]]
    return None


def _last_name(node: ast.expr) -> "str | None":
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Call):
        return _last_name(node.func)
    return None


# --- The places ---------------------------------------------------------------------------


def _lazy_annotations(tree: ast.Module) -> bool:
    """Whether *tree* has ``from __future__ import annotations``: annotations never run."""
    return any(
        isinstance(statement, ast.ImportFrom)
        and statement.module == "__future__"
        and any(alias.name == "annotations" for alias in statement.names)
        for statement in tree.body
    )


def _targets(node: ast.expr) -> "Iterator[str]":
    """Yield the names an assignment target binds: names and attributes, unpacked too."""
    todo = [node]
    while todo:
        inner = todo.pop()
        if isinstance(inner, ast.Name):
            yield inner.id
        elif isinstance(inner, ast.Attribute):
            yield inner.attr
        elif isinstance(inner, ast.Starred):
            todo.append(inner.value)
        elif isinstance(inner, (ast.Tuple, ast.List)):
            todo += inner.elts


class _Visitor(ast.NodeVisitor):
    def __init__(self, ctx: Context, path: str, lines: "list[str]") -> None:
        self.ctx = ctx
        self.path = path
        self.lines = lines
        self.annotations = not _lazy_annotations(ctx.module.tree)
        self.facts = path.startswith(f"{FACT_SCOPE}/")
        self.cells = path.startswith(f"{CELL_SCOPE}/")
        self.places: list[Found] = []
        self.chains: list[Found] = []

    def _found(self, node: ast.AST, stock: Stock) -> Found:
        line = getattr(node, "lineno", 1)
        return Found(stock.rule, stock.kind, self.path, line, self.lines[line - 1].strip())

    def _place(self, node: ast.AST, stocks: "Iterable[Stock]") -> None:
        self.places += [self._found(node, s) for s in sorted(set(stocks), key=_order)]

    def _fact(self, node: ast.AST, names: "Iterable[str]") -> None:
        if self.facts:
            self._place(node, [Stock(FACT_RULE, n) for n in names if _FACT.match(n)])

    def _kept(self, stocks: "frozenset[Stock]", other: "ast.expr | None") -> "list[Stock]":
        """*stocks* less the strings that the *other* operand says are something else."""
        kept = []
        for stock in stocks:
            rows = [
                row
                for row in NOT_A_KIND
                if stock.rule in STRING_RULES
                and other is not None
                and stock.kind in row.words
                and row.matches(other)
            ]
            for row in rows:
                self.ctx.table.reached.setdefault(row.ends_in, set()).add(stock.kind)
            if not rows:
                kept.append(stock)
        return kept

    def _pair(self, a: ast.expr, b: ast.expr) -> "list[Stock]":
        """Return the stock values the pair *a*, *b* keeps, each side judged by the other."""
        return self._kept(self.ctx.values(a), b) + self._kept(self.ctx.values(b), a)

    def _visit_all(self, nodes: "Iterable[ast.AST | None]") -> None:
        for node in nodes:
            if node is not None:
                self.visit(node)

    def _inside(self, scope: Scope, body: "Iterable[ast.AST]") -> None:
        outer = self.ctx
        self.ctx = replace(outer, scopes=(*outer.scopes, scope), shadowed=frozenset())
        self._visit_all(body)
        self.ctx = outer

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._function(node)

    def _function(self, node: "ast.FunctionDef | ast.AsyncFunctionDef") -> None:
        if self.cells and node.name == "applicable_cell":
            self._place(node, [Stock(CELL_RULE, node.name)])
        self._fact(node, [node.name, *(a.arg for a in _arguments(node.args))])
        self._visit_all([*node.decorator_list, *node.args.defaults, *node.args.kw_defaults])
        if self.annotations:
            self._visit_all([a.annotation for a in _arguments(node.args)])
            self._visit_all([node.returns])
        self._inside(read_scope(node, self.ctx.module.package), node.body)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self._fact(node, [a.arg for a in _arguments(node.args)])
        self._visit_all([*node.args.defaults, *node.args.kw_defaults])
        self._inside(read_scope(node, self.ctx.module.package), [node.body])

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._visit_all([*node.decorator_list, *node.bases, *node.keywords])
        self._inside(read_scope(node, self.ctx.module.package), node.body)

    def _comprehension(
        self, node: "ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp"
    ) -> None:
        first, *rest = node.generators
        self.visit(first.iter)
        outer = self.ctx
        targets = {
            n.id for g in node.generators for n in ast.walk(g.target) if isinstance(n, ast.Name)
        }
        self.ctx = replace(outer, shadowed=outer.shadowed | targets)
        self._visit_all([*first.ifs, *(n for g in rest for n in (g.iter, *g.ifs))])
        if isinstance(node, ast.DictComp):
            self._visit_all([node.key, node.value])
        else:
            self.visit(node.elt)
        self.ctx = outer

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._comprehension(node)

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self._comprehension(node)

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._comprehension(node)

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self._comprehension(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        self._fact(node, [n for t in node.targets for n in _targets(t)])
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._fact(node, _targets(node.target))
        self._visit_all([node.target, node.annotation if self.annotations else None, node.value])

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self._fact(node, [node.target.id])
        self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp) -> None:
        """Visit a chain of binary operations without recursing once per operator."""
        self._visit_all(_chain(node))

    def visit_Compare(self, node: ast.Compare) -> None:
        operands = [node.left, *node.comparators]
        stocks = [s for a, b in itertools.pairwise(operands) for s in self._pair(a, b)]
        if stocks and len(node.ops) > 1:
            self.chains += [self._found(node, s) for s in sorted(set(stocks), key=_order)]
        else:
            self._place(node, stocks)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if (
            isinstance(node.func, ast.Name)
            and node.func.id in {"isinstance", "issubclass"}
            and len(node.args) == _ISINSTANCE_ARGS
            and not any(isinstance(a, ast.Starred) for a in node.args)
        ):
            self._place(node, self._pair(*node.args))
        self.generic_visit(node)

    def visit_Match(self, node: ast.Match) -> None:
        for case in node.cases:
            self._place(case.pattern, self._pattern(case.pattern, node.subject))
        self.generic_visit(node)

    def _pattern(self, pattern: ast.pattern, subject: "ast.expr | None") -> "list[Stock]":
        """Return the stock values *pattern* checks, judged against *subject* (None: unknown)."""
        if isinstance(pattern, ast.MatchValue):
            return self._kept(self.ctx.values(pattern.value), subject)
        if isinstance(pattern, ast.MatchSequence):
            return [s for p in pattern.patterns for s in self._pattern(p, None)]
        if isinstance(pattern, ast.MatchMapping):
            keys = [s for k in pattern.keys for s in self.ctx.values(k)]
            return keys + [s for p in pattern.patterns for s in self._pattern(p, None)]
        if isinstance(pattern, ast.MatchClass):
            head = [Stock(_CLASS_RULE[c], c) for c in self.ctx.stock_classes(pattern.cls)]
            inner = [*pattern.patterns, *pattern.kwd_patterns]
            return head + [s for p in inner for s in self._pattern(p, None)]
        if isinstance(pattern, ast.MatchOr):
            return [s for p in pattern.patterns for s in self._pattern(p, subject)]
        if isinstance(pattern, ast.MatchAs) and pattern.pattern is not None:
            return self._pattern(pattern.pattern, subject)
        return []  # a capture, a wildcard, a star or a singleton checks no kind


_ISINSTANCE_ARGS = 2
"""The object and the class."""


def _order(stock: Stock) -> "tuple[str, str]":
    return stock.rule, stock.kind


@dataclass(frozen=True)
class Result:
    """What the check found: the places, the chains it refuses, and the files it could not read."""

    places: "list[Found]"
    chains: "list[Found]"
    failed: "list[str]" = field(default_factory=list)
    """One line per file the check could not read or analyse, naming it and the error."""
    excused: "Mapping[str, frozenset[str]]" = field(default_factory=dict)
    """Each NOT_A_KIND_BINDINGS entry a place resolved, with the strings it exempted."""
    reached: "Mapping[str, frozenset[str]]" = field(default_factory=dict)
    """Each NOT_A_KIND row, by what it ends in, with the words it excused."""


_ANALYSIS_ERRORS = (
    ArithmeticError,
    AttributeError,
    LookupError,
    MemoryError,
    OSError,
    RuntimeError,
    SyntaxError,
    TypeError,
    ValueError,
)
"""What reading one file can raise: a path that cannot be read (an ``OSError``), bytes that
are not its encoding (a ``ValueError``), syntax, or an expression nested past the
interpreter's recursion limit (a ``RuntimeError``)."""


def _failure(rel: str, error: BaseException) -> str:
    return f"{rel}: {type(error).__name__}: {error}".splitlines()[0]


def _read(rel: str, data: "str | bytes | Path") -> "tuple[Module, str] | str":
    """Return *rel*'s module and text, or the line that says why it cannot be read."""
    try:
        raw = data.read_bytes() if isinstance(data, Path) else data
        text = raw if isinstance(raw, str) else importlib.util.decode_source(raw)
        return read_module(rel, ast.parse(text, filename=rel)), text
    except _ANALYSIS_ERRORS as error:
        return _failure(rel, error)


def _visit(table: Table, module: Module, rel: str, text: str) -> "_Visitor | str":
    """Return *rel*'s visitor after it found the places, or why it could not."""
    visitor = _Visitor(Context(table, module), rel, text.splitlines())
    try:
        visitor.visit(module.tree)
    except _ANALYSIS_ERRORS as error:
        return _failure(rel, error)
    return visitor


def check(sources: "Mapping[str, str | bytes | Path]") -> Result:
    """Check *sources* (checkout-relative path -> text, bytes or the file), read into one table.

    A file that cannot be read or analysed is named in :attr:`Result.failed`, the others
    are checked, and its places are not counted, so the check fails rather than pass it.
    """
    read = {rel: _read(rel, data) for rel, data in sources.items()}
    failed = [r for r in read.values() if isinstance(r, str)]
    opened = {rel: r for rel, r in read.items() if not isinstance(r, str)}
    table = Table(module for module, _ in opened.values())
    places: list[Found] = []
    chains: list[Found] = []
    for rel, (module, text) in sorted(opened.items()):
        visitor = _visit(table, module, rel, text)
        if isinstance(visitor, str):
            failed.append(visitor)
            continue
        places += visitor.places
        chains += visitor.chains
    return Result(
        places,
        chains,
        sorted(failed),
        {k: frozenset(v) for k, v in table.excused.items()},
        {k: frozenset(v) for k, v in table.reached.items()},
    )


def scope_files(root: Path) -> "dict[str, Path]":
    """Every ``.py`` path :data:`SCOPE` reaches under *root*: relative path -> path.

    Read by :func:`check`, inside its guard, so a path that cannot be read is a failure.
    """
    return {
        path.relative_to(root).as_posix(): path
        for base in SCOPE
        for path in sorted((root / base).rglob("*.py"))
    }
