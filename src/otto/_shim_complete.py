"""Answer a bash TAB from the completion cache with the standard library alone.

Specified in section 4 of the shim-completion spec. This
module is imported by ``otto._shim`` BEFORE anything else in otto, on every TAB,
so it imports ``hashlib``, ``json``, ``os``, ``re``, ``shlex``, ``sys``, ``time``
and ``typing`` (already loaded by ``otto/__init__``, so free), plus one sibling,
:mod:`otto.home_root` (the one derivation of otto's home, which itself imports
only ``os`` and ``typing``), and nothing else: not
``dataclasses`` (which drags in ``inspect``, ``dis`` and ``ast``; measured +74 file
syscalls per TAB on an NFS home) and not ``pathlib`` (``os.path`` by design;
``.ruff.toml`` exempts this file from ``PTH``). ``subprocess`` is imported only by
:func:`spawn_refresh`, after the answer is written, and :mod:`otto.pre_lab_scope` (the
scope rule, which imports only ``re`` and ``typing``) only by a TAB the run's projects
can filter (a declared ``lab_patterns``, or an ``-I``/``-E`` word), or whose walk
reaches a command node that records a ``scoped`` value other than ``false``.
``tests/unit/test_shim.py`` pins
the warm module set; the shim's budget surfaces deny the module roots named by
``SHIM_DENY`` in ``scripts/import_budget.py``. Every function that mirrors
product code names what it mirrors; change both or neither:
``tests/unit/shim/test_differential.py`` is the net.

A test-name or ``-m`` TAB (a *tests site*) is answered from each project's per-file
table (``otto.config.collected_tests``), which pytest's collections write, with
the names pytest last recorded, and without a ``stat`` of anything the table
tracks: its file operations do not grow with the corpus. Once
:data:`CHECK_WINDOW_SECONDS` have passed since the tables were last checked, the
collect child is started behind the answer; it stats what they track and
re-reads what moved (design 2026-09-27 §9.2, as Chris revised it on
2026-09-28). A project with no table, a table whose ``env`` moved or one past its
TTL hands over: only a pytest collection can seed it.

The parser mirrored here is Typer's vendored click (``typer._click``); each rule
is cited by the function it lives in there.

Any case this module cannot answer raises :class:`Handover`; the caller then runs
today's path in-process, which is always right.
"""

# Spec: docs/superpowers/specs/2026-09-04-shim-completion-design.md, section 4.

import hashlib
import json
import os
import re
import shlex
import sys
import time
from typing import Any

from .home_root import HOME_ENV_VAR, home_dir

CACHE_FILENAME = "completion_cache.json"
SCHEMA = 39
"""Must equal ``otto.config.completion_cache.SCHEMA_VERSION`` (pinned by tests/unit/shim)."""
WINDOW_SECONDS = 60
"""How long the ``names`` marker vouches for the ``names`` key set."""
CHECK_WINDOW_SECONDS = 10 * 60
"""How long after the test tables were last checked a TAB starts the next check (Chris,
2026-09-28). The ``tests`` marker records the check: the collect child's start, and every
write of a table (each writer classified the whole table first)."""
MARKER_FILENAMES = {"names": "completion_cache.names.ok", "tests": "completion_cache.tests.ok"}


def marker_path(cache_dir: str, which: str) -> str:
    """Return the path of the *which* marker (``names`` or ``tests``) in the cache's *cache_dir*.

    The shim's one spelling of where a marker lives; ``scripts/import_budget.py`` backdates
    and checks the same file through it. ``otto.config``, which may not import the shim,
    joins through ``otto.config.cache_maintenance.marker_path``, pinned equal by tests/unit/shim.
    """
    return os.path.join(cache_dir, MARKER_FILENAMES[which])


TABLES_KEY = "__collected_tests__"
TABLE_SCHEMA = 6
"""``otto.config.collected_tests.RECORDS_SCHEMA_VERSION``."""
TABLE_TTL_SECONDS = 24 * 60 * 60
"""``otto.config.completion_cache.CACHE_TTL_SECONDS``, which a table's ``generated_at`` obeys."""
DOCKER_OBSERVED_KEY = "__docker_observed__"
DOCKER_OBSERVED_SCHEMA = 1
"""``otto.config.completion_cache.DOCKER_OBSERVED_SCHEMA_VERSION``."""
DOCKER_OBSERVED_CONTAINERS_TTL_SECONDS = 15 * 60
DOCKER_OBSERVED_IMAGES_TTL_SECONDS = 24 * 60 * 60
"""The two TTLs of ``__docker_observed__``, each sub-entry judged against its own."""
SETTINGS_RELPATH = os.path.join(".otto", "settings.toml")
"""``otto.config.scope.TOML_SETTINGS_PATH``: the ``settings`` stat of a table's ``env``."""
COLLECT_LOCK_FILENAME = ".completion_collect.lock"
COLLECT_LOCK_STALE_SECONDS = 15 + 30
COLLECT_COOLDOWN_FILENAME = ".completion_collect.failed"
COLLECT_COOLDOWN_SECONDS = 60
DUMP_TESTS_ENV_VAR = "_OTTO_DUMP_TEST_NAMES"
DUMP_TESTS_STORED = "1"
"""``otto.config.completion_cache.DUMP_TESTS_STORED``: the child's stored-tables mode."""
UNREADABLE_SIZE = "unreadable"
"""``otto.config.completion_tree.UNREADABLE_SIZE``: a stored triple's size slot for a path
that could not be stat'ed (``[path, None, "unreadable"]``; absent is ``[path, None, None]``)."""
COLLECT_OWNER_ENV_VAR = "_OTTO_COLLECT_OWNER"
OTTOPATH_VAR = "OTTOPATH"
_CHILD_PATH_VARS = (OTTOPATH_VAR, "OTTO_XDIR", HOME_ENV_VAR)
_NORMALIZE_RE = re.compile(r"[-_.]+")
"""Mirrors ``otto.pre_lab_scope.normalize``, for :func:`workspace_key`'s slug; change both."""
_PATH_LIST_SEP = re.compile(re.escape(os.pathsep))
"""``otto.utils._PATH_LIST_SEP``: path lists split on ``os.pathsep`` only."""
_MARKER_KEYWORDS = frozenset({"and", "or", "not"})


# A control-flow signal the caller catches, not an error: no "Error" suffix.
class Handover(Exception):  # noqa: N818
    """The shim cannot answer this TAB; the reason is for `otto cache info` and tests.

    ``stale`` is True when the CACHE is what failed (missing, expired, or a key
    path moved; on a tests site, a project's test table missing, expired or its
    ``env`` moved), so the full path should rebuild or seed it; False when the
    cache is fine and this TAB is simply one the shim does not model.
    """

    def __init__(self, reason: str, *, stale: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.stale = stale


# --- mirrors -----------------------------------------------------------------


def kept_path_spelling(entry: str) -> str:
    """Mirror ``otto.utils.kept_path_spelling``, verbatim."""
    path = os.path.expanduser(entry)
    return path if os.path.isabs(path) else os.path.join(os.getcwd(), path)


def collapse_path_list(entries: list[str]) -> list[str]:
    """Mirror ``otto.utils.collapse_path_list`` in behaviour.

    The product caches each key in ``otto.utils.root_key``; this stdlib-only copy does not.
    """
    if len(entries) <= 1:
        return list(entries)
    seen: set[str] = set()
    kept: list[str] = []
    for entry in entries:
        key = os.path.realpath(entry)
        if key not in seen:
            seen.add(key)
            kept.append(entry)
    return kept


def split_arg_string(string: str) -> list[str]:
    """Split as ``typer._click.shell_completion.split_arg_string`` does, verbatim."""
    lex = shlex.shlex(string, posix=True)
    lex.whitespace_split = True
    lex.commenters = ""
    out: list[str] = []
    try:
        # verbatim mirror: on an incomplete escape or quote the partial token is kept
        for token in lex:
            out.append(token)  # noqa: PERF402
    except ValueError:
        out.append(lex.token)
    return out


def workspace_key(roots: list[str]) -> str:
    """Mirror ``otto.config.home.workspace_key`` over raw ``OTTOPATH`` entries.

    The product sorts ``Path`` objects, which compare component-wise
    (``PurePath.__lt__``); a plain string sort orders by raw characters and so
    disagrees whenever a character below ``/`` (0x2F) -- notably ``-`` or ``.``
    -- appears where the shorter path ends a segment (e.g. ``a-b`` sorts before
    ``a/b`` as strings, but as components ``a`` < ``a-b`` puts ``a/b`` first).
    Splitting on ``os.sep`` before sorting reproduces the component-wise order
    without importing ``pathlib``.
    """
    resolved = sorted(
        {os.path.realpath(os.path.expanduser(d)) for d in roots}, key=lambda p: p.split(os.sep)
    )
    digest = hashlib.sha256("\n".join(resolved).encode()).hexdigest()
    names = "-".join(os.path.basename(p) for p in resolved)
    slug = _NORMALIZE_RE.sub("-", names.lower()) if resolved else "no-projects"
    return f"{digest[:8]}-{slug[:40]}"


def complete_separated_list(candidates: list[str], incomplete: str, sep: str = ",") -> list[str]:
    """Mirror ``otto.utils.complete_separated_list``, verbatim."""
    head, found, frag = incomplete.rpartition(sep)
    already = set(head.split(sep)) if found else set()
    prefix = head + found
    return [prefix + c for c in candidates if c.startswith(frag) and c not in already]


def complete_marker_expression(candidates: list[str], incomplete: str) -> list[str]:
    """Mirror ``otto.utils.complete_marker_expression``, verbatim."""
    cut = max(incomplete.rfind(" "), incomplete.rfind("\t"), incomplete.rfind("("))
    head, tail = incomplete[: cut + 1], incomplete[cut + 1 :]
    return [head + c for c in candidates if c.startswith(tail) and c not in _MARKER_KEYWORDS]


def parse_lab_values(values: list[str]) -> list[str] | None:
    """Mirror ``otto.cli.main.parse_lab_selection``: split on ``+`` and strip; empty means None."""
    if not values:
        return None
    labs: list[str] = []
    for value in values:
        for segment in value.split("+"):
            name = segment.strip()
            if not name:
                return None  # click swallows the callback's error under resilient parsing
            labs.append(name)
    return labs


def selected_labs(root_lab_values: list[str] | None, environ: dict[str, str]) -> list[str]:
    """Mirror ``otto.cli.completers.selected_lab_names``: ``ctx.params["labs"]`` as click fills it.

    The flag wins when given (a malformed value leaves the param ``None``: no env
    fallback, click already consumed the flag); else ``OTTO_LAB``, whitespace-split
    by click's ``multiple`` envvar rule, then ``+``-split by the callback. An empty
    envvar is unset.
    """
    if root_lab_values is not None:
        return parse_lab_values(root_lab_values) or []
    return parse_lab_values(environ.get("OTTO_LAB", "").split()) or []


# --- the walk (spec section 4.3) ------------------------------------------------


class Resolution:
    """Where the complete words (everything before the fragment) left the parser."""

    __slots__ = (
        "candidates",
        "dashdash",
        "given",
        "host_id",
        "last_token",
        "node",
        "option_values",
        "positional_words",
        "positionals",
        "root_exclude",
        "root_include",
        "root_lab_values",
        "run_scope",
        "seen_dashdash",
        "term",
        "unscoped",
    )

    def __init__(
        self,
        node: dict[str, Any],
        *,
        host_id: str | None = None,
        root_lab_values: list[str] | None = None,
        root_include: list[str] | None = None,
        root_exclude: list[str] | None = None,
        term: str | None = None,
        candidates: "dict[str, Any] | None" = None,
        run_scope: "_RunScope | None" = None,
        unscoped: bool = False,
    ) -> None:
        self.node = node
        # the names payload's ``option_candidates``: the rows a node's "candidates" name
        self.candidates = candidates
        # the run's projects, one for every descent of a TAB; None keeps every use
        self.run_scope = run_scope
        self.given: set[str] = set()  # options given a value on THIS command (COMMANDLINE source)
        self.positionals = 0  # positionals consumed on this command
        self.option_values: dict[str, str] = {}  # value-taking options' last value, by param name
        self.positional_words: list[str] = []  # the words this command's positionals consumed
        self.dashdash = False  # THIS command's parser saw `--`: its option parsing is over
        self.seen_dashdash = False  # `"--" in args`, textual: set once by resolve()
        self.host_id = host_id
        # the root's -l, -I and -E words as typed (_ROOT_SELECTION), each appended in turn
        self.root_lab_values = root_lab_values
        self.root_include = root_include
        self.root_exclude = root_exclude
        self.term = term
        self.last_token: str | None = None  # last complete word: click's textual pending rule
        # a command on the way here is "scoped": false, so nothing below it is filtered
        self.unscoped = unscoped


class _RunScope:
    """The run's offer (:func:`_offer_scope`), worked out at most once per TAB.

    One instance is shared by every :class:`Resolution` of a walk
    (:func:`_descend` copies it). The first node that names candidates asks
    for it, and by then the root's ``-l``, ``-I`` and ``-E`` words are
    complete: a group stops reading options at its first word that is not
    one. The answer asks again (:func:`_answer_items`) and gets the same.
    """

    __slots__ = ("asked", "environ", "names", "scope")

    def __init__(self, names: dict[str, Any], environ: dict[str, str]) -> None:
        self.names = names
        self.environ = environ
        self.asked = False
        self.scope: Any = None

    def of(self, res: Resolution) -> Any:
        """Return the run's ``OfferScope`` (:func:`_offer_scope`); ``None`` keeps every project."""
        if not self.asked:
            self.scope = _offer_scope(self.names, res, self.environ)
            self.asked = True
        return self.scope


def _params(node: dict[str, Any], res: Resolution) -> list[dict[str, Any]]:
    """Return *node*'s parameters, then the rows of each use it names that the run keeps.

    Mirrors the completion offer's union (``otto.cli.invoke._offer``): the
    node's own parameters first, then, for each use index the node lists
    under ``"candidates"``, the rows recorded under that use's ``key`` in
    *res*' ``candidates`` (the ``names`` payload's ``option_candidates``), a
    row whose name or any spelling is already taken left out (the first name
    and the first spelling win). The rows go at the node's ``candidates_at``,
    the place the writer recorded for them (``otto.config._typer.attached_position``,
    where the offer attaches them). The writer named the uses: this decides
    no coverage.

    A use counts only when its project takes part in the run: no project, or
    one the scope rule's walk admission keeps (``otto.pre_lab_scope.admitted``
    with ``ADMIT_WALK``, under *res*' ``run_scope``), as
    ``otto.params.covering`` keeps it in-process. A ``"scoped": false``
    command changes nothing here: flags follow the run's projects whatever
    the command (:func:`_filtering` is not asked). A ``project`` that is
    neither a name nor ``None`` is a stale cache.
    """
    own = node["params"]
    picked = node.get("candidates")
    candidates = res.candidates
    if not picked or not candidates:
        return own
    scope: Any = res.run_scope.of(res) if res.run_scope is not None else None
    leaf = None  # the scope rule, imported only when there is a scope to apply
    if scope is not None:
        from . import pre_lab_scope as leaf  # loaded already: _offer_scope returned a scope
    at = node.get("candidates_at", len(own))
    names = {p["name"] for p in own}
    words = {flag for p in own for flag in p["flags"]}
    uses, rows = candidates["uses"], candidates["rows"]
    added: list[dict[str, Any]] = []
    for index in picked:
        use = uses[index]
        project = use["project"]
        if project is not None and not isinstance(project, str):
            raise _bad_metadata("option_candidates")
        if leaf is not None and not leaf.admitted((project,), scope, kind=leaf.ADMIT_WALK):
            continue
        for row in rows.get(use["key"], []):
            if row["name"] in names or any(flag in words for flag in row["flags"]):
                continue
            names.add(row["name"])
            words.update(row["flags"])
            added.append(row)
    return [*own[:at], *added, *own[at:]]


def _options(node: dict[str, Any], res: Resolution) -> list[dict[str, Any]]:
    """Return *node*'s options, the kept candidates' included (:func:`_params`)."""
    return [p for p in _params(node, res) if p["flags"]]


def _positionals(node: dict[str, Any], res: Resolution) -> list[dict[str, Any]]:
    """Return *node*'s positionals, the kept candidates' included (:func:`_params`)."""
    return [p for p in _params(node, res) if not p["flags"]]


def _reject_multi_value(param: dict[str, Any]) -> None:
    """Hand over for an option that takes more than one word (spec section 10).

    click pops ``nargs`` words for it (``parser._get_value_from_state``) and looks
    ``nargs`` words BACK for the pending-value rule
    (``shell_completion._is_incomplete_option``); the shim models exactly one on
    both paths. No otto option has ``nargs > 1`` today, but ``param_synth``
    synthesises options from a third-party ``@otto.options`` class, where a
    ``tuple[int, int]`` field would produce one.
    """
    if param["nargs"] > 1:
        raise Handover(f"nargs={param['nargs']} option {param['name']}")


def _match_option(
    node: dict[str, Any], word: str, res: Resolution
) -> tuple[dict[str, Any], str | None]:
    """Mirror ``typer._click.parser``: an exact long flag, ``--long=value``, ``-svalue``.

    click matches NO prefix of a long option (``--la`` is ``NoSuchOption``) and
    stacks short flags (``-hv``); the shim hands over on both rather than guess.
    """
    options = _options(node, res)
    if word.startswith("--"):
        name, has_eq, value = word.partition("=")
        for param in options:
            if name in param["flags"]:
                _reject_multi_value(param)
                return param, (value if has_eq else None)
        raise Handover(f"unknown option {word!r}")
    name, value = word[:2], word[2:]
    for param in options:
        if name in param["flags"]:
            if value and not param["takes_value"]:
                raise Handover(f"stacked short flags {word!r}")
            _reject_multi_value(param)
            return param, (value or None)
    raise Handover(f"unknown option {word!r}")


def _view(
    tree: dict[str, Any], node: dict[str, Any], res: Resolution, classes: dict[str, str]
) -> dict[str, Any]:
    """Pick *node*'s subcommand map: the host's class view when the typed id's class is known."""
    if node.get("scoped_by") and res.host_id is not None:
        view = tree.get("host_classes", {}).get(classes.get(res.host_id))
        if isinstance(view, dict):
            return view
    return node["commands"]


def resolve(
    tree: dict[str, Any],
    args: list[str],
    classes: dict[str, str],
    candidates: "dict[str, Any] | None" = None,
    run_scope: "_RunScope | None" = None,
) -> Resolution:
    """Walk the complete words before the fragment; every unknown construct hands over.

    *candidates* is the names payload's ``option_candidates``: a node's
    parameters are its own and the rows of the uses it names that the run
    keeps (:func:`_params`, under *run_scope*; ``None`` keeps every use), on
    the walk and in the answer. So a flag of a project that takes no part
    is an unknown option on the line, as Typer refuses it.

    TWO parsers, not one. ``typer.core.TyperGroup`` sets
    ``allow_interspersed_args = False`` (typer/core.py:999) where a leaf
    ``TyperCommand`` inherits click's ``True`` (typer/_click/core.py:517), and
    ``typer._click.parser._OptionParser._process_args_for_options`` reads that flag:
    at a GROUP it stops at the FIRST word that is not an option (pushing it back),
    then ``_process_args_for_args`` fills the group's own arguments from what is left
    and ``TyperGroup.parse_args`` hands the remainder to ``resolve_command``. So an
    option-looking word AFTER a group's positional is never parsed as an option —
    ``resolve_command`` just finds no subcommand by that name and
    ``shell_completion._resolve_context`` leaves the context ON the group. That is why
    ``otto host dut1 --term <TAB>`` completes ``--term``'s values off the host GROUP
    (its textual ``_is_incomplete_option`` rule) and why ``otto host dut1 --help <TAB>``
    still offers ``--help``: the group's parser never saw it, so its parameter source
    is not ``COMMANDLINE``. At a LEAF options and positionals interleave freely.
    """
    res = Resolution(tree, candidates=candidates, run_scope=run_scope)
    index, total = 0, len(args)
    while index < total:
        # Indexed, never `.get`: "group" is a REQUIRED Node key, like "params" and
        # "commands". A payload without it (one written before the key existed,
        # under the same SCHEMA) must raise and hand over, not silently parse every
        # group with leaf semantics. `.get` is for the genuinely optional keys below
        # ("scoped_by", "host_classes").
        is_group = res.node["group"]
        while index < total:  # _process_args_for_options
            word = args[index]
            if not res.dashdash and word == "--":
                index += 1
                res.dashdash = True
                break
            if not res.dashdash and word.startswith("-") and len(word) > 1:
                param, value = _match_option(res.node, word, res)
                index += 1
                if not param["takes_value"]:
                    if value is not None:
                        # `--flag=value` (and bare `--flag=`): `_match_long_opt` raises
                        # BadOptionUsage (parser.py:360-361), and resilient parsing
                        # swallows it in `_OptionParser.parse_args` (parser.py:284-291)
                        # AFTER discarding `rargs` and without running
                        # `_process_args_for_args` — the WHOLE parse of that command is
                        # over, so every later word is dropped and even the positionals
                        # already seen are not recorded. Not modelled: hand over.
                        raise Handover(f"value given to flag {word!r}")
                    res.given.add(param["name"])
                elif value is not None:
                    _note_value(res, param, value)
                elif index < total:
                    _note_value(res, param, args[index])  # the value is the next word
                    index += 1
                # else: the value never arrived. click raises BadOptionUsage, which
                # resilient parsing swallows, and the option is NOT given.
                continue
            if is_group:
                break  # allow_interspersed_args=False: the parser stops here
            _consume_positional(res, word)
            index += 1
        if index >= total:
            break
        if not is_group:
            continue  # a leaf that just read `--`: the rest are positionals
        for param in _positionals(res.node, res):  # _process_args_for_args
            if index >= total:
                break
            if param["nargs"] > 1:
                raise Handover(f"nargs={param['nargs']} positional {param['name']}")
            if res.node.get("scoped_by") == param["name"]:
                res.host_id = args[index]
            if param["nargs"] == -1:
                res.positional_words.extend(args[index:])
                index = total  # the variadic absorbs the rest; no subcommand can follow
                break
            res.positional_words.append(args[index])
            res.positionals += 1
            index += 1
        if index >= total:
            break
        child = _descend(tree, res, args[index], classes)
        if child is None:
            break  # the context stays on this group; click ignores the leftover words
        res = child
        index += 1
    res.last_token = args[-1] if args else None
    # click's fragment rule reads the WHOLE line textually (`if "--" not in args`),
    # not what a parser consumed: a `--` sitting in a group's UNRESOLVED leftover
    # (`otto host dut1 -- <TAB>`) still suppresses option-name completion.
    res.seen_dashdash = "--" in args
    return res


def _consume_positional(res: Resolution, word: str) -> None:
    """Give *word* to this command's next argument (click's ``_process_args_for_args``)."""
    positionals = _positionals(res.node, res)
    if res.positionals < len(positionals):
        param = positionals[res.positionals]
        if param["nargs"] > 1:
            raise Handover(f"nargs={param['nargs']} positional {param['name']}")  # not modelled
        if res.node.get("scoped_by") == param["name"]:
            res.host_id = word
        res.positional_words.append(word)
        if param["nargs"] != -1:
            res.positionals += 1
        return
    if positionals and positionals[-1]["nargs"] == -1:
        res.positional_words.append(word)
        return  # the variadic absorbs everything that is not an option
    raise Handover(f"unknown command {word!r}")


def _descend(
    tree: dict[str, Any], res: Resolution, word: str, classes: dict[str, str]
) -> "Resolution | None":
    """Resolve *word* as this group's subcommand (``TyperGroup.resolve_command``).

    ``None`` means the walk stops HERE with the context still on this group.
    """
    if word == "--" or (word.startswith("-") and len(word) > 1):
        # No command is named `--x`, so resolve_command returns None and (under
        # resilient parsing) the context STAYS on this group. Modelled, not unknown.
        return None
    child = _view(tree, res.node, res, classes).get(word)
    if child is None:
        raise Handover(f"unknown command {word!r}")
    if child.get("scoped", False) is not False:
        # The writer stores only `"scoped": false`; anything else is the leaf's to judge.
        _check_entry_scope(child)
    return Resolution(
        child,
        host_id=res.host_id,
        root_lab_values=res.root_lab_values,
        root_include=res.root_include,
        root_exclude=res.root_exclude,
        term=res.term,
        candidates=res.candidates,
        run_scope=res.run_scope,
        unscoped=res.unscoped or child.get("scoped") is False,
    )


_ROOT_SELECTION = {
    "labs": "root_lab_values",
    "include_projects": "root_include",
    "exclude_projects": "root_exclude",
}
"""The root's selection parameters (``otto.cli.invoke.SELECTION_PARAMS``, in its order), each to
the :class:`Resolution` slot that keeps its words."""


def _note_value(res: Resolution, param: dict[str, Any], value: str) -> None:
    """Record a value-taking option's value: NOW it is given (click: COMMANDLINE source)."""
    res.given.add(param["name"])
    res.option_values[param["name"]] = value
    slot = _ROOT_SELECTION.get(param["name"])
    if slot is not None and res.node["name"] == "otto":
        setattr(res, slot, [*(getattr(res, slot) or []), value])
    if param["name"] == "term" and res.node.get("scoped_by"):
        # the host group's --term: `--user` narrows by it (cli.completers.filter_logins)
        res.term = value


# --- the answer (spec sections 3.4 and 4.3, fragment rules) ----------------------


class TestNames:
    """What the test tables offer a tests site, and whether a check of them is due."""

    __slots__ = ("check_due", "markers", "names")

    def __init__(self, names: list[str], markers: list[str], check_due: bool) -> None:
        self.names = names  # sorted, each once
        self.markers = markers  # sorted, each once
        self.check_due = check_due  # the collect child should stat what the tables track


class Payloads:
    """Payloads an answer reads: ``names`` always; the test tables' answer on a tests site."""

    __slots__ = ("names", "observed", "scope", "tests")

    def __init__(
        self,
        names: dict[str, Any],
        tests: TestNames | None = None,
        observed: Any = None,
        scope: Any = None,
    ) -> None:
        self.names = names
        self.tests = tests
        self.observed = observed  # the raw ``__docker_observed__`` namespace, or None
        # the run's offer (:func:`_offer_scope`); None filters nothing
        self.scope = scope


# --- the run's projects ------------------------------------------------------------
#
# Mirrors ``otto.cli.invoke.offered_scope`` and its readers (``offered_names``,
# ``otto.cli.completers.offered_values`` / ``offered_roots``) over the cached
# metadata; every decision is :mod:`otto.pre_lab_scope`'s, imported only by a TAB
# that something can filter.

_CHECKED_LISTS = frozenset({"labs", "offered_labs", "builtin_markers"})
"""The ``names`` lists checked element by element, as ``otto.config.completion_cache.NAMES_KEYS``
checks them (:func:`valid_str_list`)."""


def valid_str_list(obj: object) -> bool:
    """Mirror ``otto.pre_lab_scope.valid_str_list``, verbatim: a list of str, element by element.

    A named mirror rather than a call: a ``-l`` or ``-m`` TAB reads these lists
    whatever the run's projects declare, and must cost what its profile's
    measured TAB costs, which imports no leaf. Pinned equal by tests/unit/shim.
    """
    return isinstance(obj, list) and all(isinstance(x, str) for x in obj)


def _lab_list_key(res: "Resolution | None") -> str:
    """Name the ``names`` list ``-l <TAB>`` offers: ``labs`` (every lab) or ``offered_labs``.

    Mirrors ``otto.cli.main.lab_completer``: every lab once the root's ``-I``
    words name a project (the leaf's ``lab_universe_offered``). With no ``-I``
    word on the line nothing can name one, so the leaf is not imported: a
    ``-l`` TAB costs what it did.
    """
    if res is None or not res.root_include:
        return "offered_labs"
    from . import pre_lab_scope

    return "labs" if pre_lab_scope.lab_universe_offered(res.root_include) else "offered_labs"


def _bad_metadata(what: str) -> Handover:
    """Return the hand-over for scope metadata the leaf's validators refuse: a stale cache."""
    return Handover(f"malformed scope metadata: {what}", stale=True)


def _check_entry_scope(node: dict[str, Any]) -> None:
    """Hand over unless *node*'s ``admission``/``owners``/``scoped`` fields are usable."""
    from . import pre_lab_scope

    if not pre_lab_scope.valid_entry_scope(node):
        raise _bad_metadata(f"command {node.get('name')!r}")


def _str_list(names: dict[str, Any], key: str) -> list[str]:
    """Return the ``names`` list *key* (one of :data:`_CHECKED_LISTS`), checked element-wise."""
    value = names.get(key, [])
    if not valid_str_list(value):
        raise _bad_metadata(key)
    return value


def _offer_scope(names: dict[str, Any], res: Resolution, environ: dict[str, str]) -> Any:
    """Return the run's :class:`~otto.pre_lab_scope.OfferScope`; ``None`` keeps every project.

    Mirrors ``otto.cli.invoke.offered_scope``: the leaf's ``offer_scope`` over
    the cached ``project_scopes`` and the root's ``-l`` (``OTTO_LAB`` too,
    :func:`selected_labs`), ``-I`` and ``-E`` words, whatever command the walk
    reached (whether that command's entries and values are filtered is
    :func:`_filtering`'s to say; its flags always are, :func:`_params`).
    Asked once per TAB, through :class:`_RunScope`. ``None`` is the leaf's
    ``OfferScope(None, None)``. When nothing can be dropped (:func:`_can_drop`)
    the leaf is not imported at all, nor are the records validated: an
    unfiltered answer reads none of them.
    """
    records = names.get("project_scopes")
    if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
        raise _bad_metadata("project_scopes")
    labs = selected_labs(res.root_lab_values, environ)
    if not _can_drop(records, labs, res):
        return None
    from . import pre_lab_scope

    if not pre_lab_scope.valid_records(records):
        raise _bad_metadata("project_scopes")
    scope = pre_lab_scope.offer_scope(
        records,
        labs=labs,
        include=pre_lab_scope.split_project_list(res.root_include or []),
        exclude=pre_lab_scope.split_project_list(res.root_exclude or []),
    )
    return None if scope.kept is None else scope


def _can_drop(records: list[dict[str, Any]], labs: list[str], res: Resolution) -> bool:
    """Mirror ``otto.pre_lab_scope.can_drop`` without importing it: whether anything can drop.

    An ``-E`` word, or a lab selected (*labs*: ``-l`` or ``OTTO_LAB``) while
    some record declares ``lab_patterns`` (``declares_scope``). A named mirror
    rather than a call: a TAB nothing can filter must cost what it costs in a
    workspace with no scope, which imports no leaf. A record with no
    ``lab_patterns`` key counts as declaring, so the leaf's validator then
    sees it. Pinned equal by tests/unit/shim.
    """
    if res.root_exclude:
        return True
    return bool(labs) and not all(
        "lab_patterns" in r and r["lab_patterns"] is None for r in records
    )


def _filtering(scope: Any, res: "Resolution | None") -> Any:
    """Return *scope* when it filters the command *res* reached, else ``None``.

    Mirrors ``otto.cli.completers.payloads_filtered``: a ``"scoped": false``
    command's subtree offers every project's entries and values
    (``otto.cli.invoke.scoping_applies``).
    """
    return None if scope is None or (res is not None and res.unscoped) else scope


def _offered_values(
    names: dict[str, Any], key: str, values: list[str], scope: Any, qualifier: "str | None" = None
) -> list[str]:
    """Return the *values* of ``names`` key *key* no project outside *scope*'s ``kept`` owns.

    Mirrors ``otto.cli.completers.offered_values``: a value is offered when it
    is unowned or one of its owners is kept (``ADMIT_WALK``). The owners are
    ``owners[key]``, one level down under *qualifier* for a by-use-case key;
    a key that is not an owned payload's owns nothing. An ``owners`` the
    leaf's validator refuses (a key missing among them) hands over, as the
    Python reader does not install it. With no filter (*scope* ``None``) the
    *values* return before ``owners`` is validated, on purpose: an unfiltered
    answer reads no owner, so its words are the same either way, and checking
    would import the leaf on every TAB nothing filters.
    """
    if scope is None:
        return values
    from . import pre_lab_scope

    if key not in pre_lab_scope.OWNED_PAYLOAD_KEYS:
        return values
    owners = names.get("owners")
    if not pre_lab_scope.valid_owners(owners):
        raise _bad_metadata("owners")
    table = owners[key]
    if qualifier is not None:
        table = table.get(qualifier, {})
    walk = pre_lab_scope.ADMIT_WALK
    return [v for v in values if pre_lab_scope.admitted(table.get(v, []), scope, kind=walk)]


def _offered_commands(
    names: dict[str, Any], commands: list[str], view: dict[str, Any], scope: Any
) -> list[str]:
    """Return the *commands* of the menu *view* that *scope* admits, in order.

    Mirrors ``otto.cli.invoke.offered_names``: a child whose node records no
    ``admission`` is unowned; otherwise the leaf's ``admitted`` judges its
    ``owners`` by that kind, over every cached project's name.
    """
    if scope is None:
        return commands
    from . import pre_lab_scope

    known = pre_lab_scope.known_names(record["name"] for record in names["project_scopes"])
    shown = []
    for name in commands:
        node = view[name]
        _check_entry_scope(node)
        kind = node.get("admission")
        if kind is None or pre_lab_scope.admitted(
            node.get("owners", []), scope, kind=kind, known=known
        ):
            shown.append(name)
    return shown


def _kept_roots(names: dict[str, Any], scope: Any, res: Resolution) -> "list[str] | None":
    """Return the roots whose test tables the command *res* reached offers; ``None``: every one.

    Mirrors ``otto.cli.completers.offered_roots``.
    """
    scope = _filtering(scope, res)
    if scope is None:
        return None
    from . import pre_lab_scope

    return pre_lab_scope.kept_roots(names["project_scopes"], scope.kept)


def site_of(source: dict[str, Any]) -> str:
    """Name the key set a source reads: ``tests`` for the tests/markers kinds, else ``names``."""
    return "tests" if source.get("kind") in ("tests", "markers") else "names"


def _lab_host_set(names: dict[str, Any], labs: list[str], always: list[str]) -> set[str]:
    """Mirror ``lab_scoped_host_ids`` with a lab selected: built-ins plus the labs' buckets."""
    by_lab = names.get("hosts_by_lab", {})
    hosts = set(always)
    for lab in labs:
        hosts.update(by_lab.get(lab, []))
    return hosts


def _link_attaches(row: dict[str, Any], scoped: "set[str] | None", labs: list[str]) -> bool:
    """Mirror ``otto.link.derive.link_attaches`` over one cached ``links`` row.

    *scoped* is the selected labs' host set (``loaded_ids``), ``None`` with no
    lab selected; *labs* is the selection. A row's ``scope`` is the stored
    ``{"names", "prefixes"}`` of ``otto.labs.LabScope``, or ``None``.
    """
    if scoped is None:
        return True
    if not any(h in scoped for h in row.get("hosts", [])):
        return False
    scope = row.get("scope")
    if isinstance(scope, dict) and labs:
        names = scope.get("names", [])
        prefixes = scope.get("prefixes", [])
        return any(lab in names or any(lab.startswith(p) for p in prefixes) for lab in labs)
    return True


def _host_logins(
    source: dict[str, Any], names: dict[str, Any], host_id: str | None, term: str | None
) -> list[str]:
    """Mirror ``otto.cli.completers.filter_logins`` for the typed host, before the prefix cut.

    A login may appear under several protocol-scoped entries — one entry per
    login in the result.
    """
    if not host_id:
        return []
    entries = names.get("logins_by_host", {}).get(host_id, [])
    flavour = source.get("flavour")
    out = []
    for e in entries:
        if flavour == "direct" and e.get("proxy"):
            continue
        protocols = e.get("protocols") or []
        if source.get("term_scoped") and term and protocols and term not in protocols:
            continue
        login = str(e.get("login", ""))
        if login:
            out.append(login)
    return list(dict.fromkeys(out))


def _payload_values(
    source: dict[str, Any],
    names: dict[str, Any],
    labs: list[str],
    host_id: str | None = None,
    term: str | None = None,
    res: "Resolution | None" = None,
    scope: Any = None,
) -> list[str]:
    """Return a ``payload`` source's values; an owned key's, only those *scope* admits."""
    if source.get("host_scoped"):
        values = _host_logins(source, names, host_id, term)
        return sorted(values) if source.get("sort") else values
    key = source["key"]
    if key == "offered_labs":
        key = _lab_list_key(res)
    scope_param = source.get("by_positional")
    if scope_param:
        # Scoped by the word a sibling positional consumed (``docker compose up USE_CASE SERVICE``).
        if res is None:
            return []
        index = next(
            (i for i, p in enumerate(_positionals(res.node, res)) if p["name"] == scope_param),
            None,
        )
        if index is None or index >= len(res.positional_words):
            return []
        by_scope = names.get(key, {})
        word = res.positional_words[index]
        values = [str(v) for v in by_scope.get(word, [])] if isinstance(by_scope, dict) else []
        values = _offered_values(names, key, values, scope, qualifier=word)
        return sorted(values) if source.get("sort") else values
    scoped = None
    if labs and source.get("lab_scoped"):
        scoped = _lab_host_set(names, labs, source.get("always", []))
    if key == "hosts":
        values = sorted(scoped) if scoped is not None else list(names.get("hosts", []))
    elif key == "docker_hosts":
        values = [str(h) for h in names.get("docker_hosts", [])]
        if scoped is not None:
            values = [h for h in values if h in scoped]
    elif key == "links":
        # One id may have a row per scope; each is offered once.
        values = list(
            dict.fromkeys(
                str(e["id"]) for e in names.get("links", []) if _link_attaches(e, scoped, labs)
            )
        )
    elif key == "transfer_backends":
        values = [
            str(e["name"])
            for e in names.get("transfer_backends", [])
            if source.get("family") in e.get("host_families", [])
        ]
    elif key in _CHECKED_LISTS:
        values = list(_str_list(names, key))
    else:
        values = [str(v) for v in names.get(key, [])]
    values = _offered_values(names, key, values, scope)
    return sorted(values) if source.get("sort") else values


def _fresh_sub_entry(
    entry: Any, ttl: int, keys: tuple[str, str], now: float
) -> tuple[list[str], list[str]]:
    """Mirror ``completion_cache._fresh_lists``: both lists inside *ttl*, else two empty lists."""
    if not isinstance(entry, dict):
        return [], []
    observed_at = entry.get("observed_at")
    if not isinstance(observed_at, (int, float)) or now - observed_at > ttl:
        return [], []
    first, second = entry.get(keys[0]), entry.get(keys[1])
    if not isinstance(first, list) or not isinstance(second, list):
        return [], []
    return [str(v) for v in first], [str(v) for v in second]


def _observed_hosts(observed: Any) -> dict[str, Any]:
    """Mirror ``completion_cache._load_docker_observed_hosts`` on the already-read namespace."""
    if not isinstance(observed, dict) or observed.get("schema_version") != DOCKER_OBSERVED_SCHEMA:
        return {}
    hosts = observed.get("hosts")
    return hosts if isinstance(hosts, dict) else {}


def _default_parent(names: dict[str, Any], labs: list[str]) -> "str | None":
    """Return the parent the verb defaults to, from the names cache (the rule already ran there).

    A selected lab with no entry (the rule refuses for it) makes the answer ``None``.
    With no lab selected, the map's only distinct value is the answer.
    Mirrors ``otto.cli.docker._default_parent_for_tab``; change both or neither.
    """
    by_lab = names.get("docker_default_parent_by_lab")
    if not isinstance(by_lab, dict):
        return None
    if labs:
        found = {by_lab.get(lab) for lab in labs}
    else:
        found = {v for v in by_lab.values() if isinstance(v, str)}
    only = next(iter(found)) if len(found) == 1 else None
    return only if isinstance(only, str) else None


def _observed_values(
    source: dict[str, Any],
    payloads: Payloads,
    res: "Resolution | None",
    labs: list[str],
    now: float,
) -> list[str]:
    """Answer an ``observed`` site from the namespace alone (a hand-over only for bad metadata).

    The parent is the option's value on the line, else the one the verb would
    default to; its observed entry answers, an unknown parent answers nothing.
    A ``declared`` key names a names-payload list offered first, sorted, with
    each value once (``image rm IMAGE``: the declared images a project taking
    part declares, :func:`_offered_values`, then the observed references).
    Mirrors ``otto.cli.docker._image_ref_completer``.
    """
    declared: list[str] = []
    declared_key = source.get("declared")
    if declared_key:
        listed = [str(v) for v in payloads.names.get(declared_key, [])]
        scope = _filtering(payloads.scope, res)
        declared = sorted(_offered_values(payloads.names, declared_key, listed, scope))
    return list(
        dict.fromkeys([*declared, *_observed_entry_values(source, payloads, res, labs, now)])
    )


def _observed_entry_values(
    source: dict[str, Any],
    payloads: Payloads,
    res: "Resolution | None",
    labs: list[str],
    now: float,
) -> list[str]:
    """Answer an ``observed`` site's observed half from the parent's fresh sub-entry.

    The parent is the option's value on the line. Without one, a ``fleet`` key
    (``image rm``, a verb that runs on every docker host) unions every host of
    that lab-scoped payload, in its order, each value once; otherwise the
    parent the verb would default to answers, and no default answers nothing.
    """
    parent = res.option_values.get(source.get("by_option", "")) if res is not None else None
    if parent is None and source.get("fleet"):
        fleet = {"key": source["fleet"], "lab_scoped": True, "sort": True}
        hosts = _payload_values(fleet, payloads.names, labs)
        return list(
            dict.fromkeys(v for h in hosts for v in _host_observed(source, payloads, h, now))
        )
    if parent is None:
        parent = _default_parent(payloads.names, labs)
    if parent is None:
        return []
    return _host_observed(source, payloads, parent, now)


def _host_observed(source: dict[str, Any], payloads: Payloads, host: str, now: float) -> list[str]:
    """Return one host's fresh observed values for the site's key (containers or images)."""
    entry = _observed_hosts(payloads.observed).get(host)
    if source["key"] == "containers":
        sub = entry.get("containers") if isinstance(entry, dict) else None
        found, ids = _fresh_sub_entry(
            sub, DOCKER_OBSERVED_CONTAINERS_TTL_SECONDS, ("names", "ids"), now
        )
        return [*found, *ids]
    sub = entry.get("images") if isinstance(entry, dict) else None
    refs, _ids = _fresh_sub_entry(sub, DOCKER_OBSERVED_IMAGES_TTL_SECONDS, ("refs", "ids"), now)
    return refs


def _tests(payloads: Payloads) -> TestNames:
    if payloads.tests is None:
        raise Handover("no tables read for a tests site")
    return payloads.tests


def _static_values(source: dict[str, Any], frag: str) -> list[str]:
    """Return a ``static`` site's declared values the fragment prefixes."""
    if source.get("match_case"):
        # Answer in the fragment's case (lower-case fragment -> lower-case
        # names), then Typer's own prefix filter, which drops a mixed-case
        # fragment's upper-case answer: the completer's exact contract.
        low = frag.lower()
        hits = [v for v in source["values"] if v.lower().startswith(low)]
        answered = [v.lower() for v in hits] if frag.islower() else hits
        return [v for v in answered if v.startswith(frag)]
    if source.get("case_sensitive", True):
        return [v for v in source["values"] if v.startswith(frag)]
    low = frag.lower()
    return [v for v in source["values"] if v.lower().startswith(low)]


def _source_values(
    param: dict[str, Any],
    frag: str,
    labs: list[str],
    payloads: Payloads,
    res: "Resolution | None" = None,
    now: float | None = None,
) -> list[str]:
    """Produce a parameter's candidates; each kind filters by the fragment as a prefix."""
    source = param["source"]
    kind = source.get("kind")
    if kind == "live":
        raise Handover(f"live source for {param['name']}")
    if kind == "none":
        return []
    if kind == "echo":
        return [frag]
    if kind == "static":
        return _static_values(source, frag)
    if kind == "tests":
        names = _tests(payloads).names
        sep = source.get("sep")
        if sep:
            return complete_separated_list(names, frag, sep)
        return [n for n in names if n.startswith(frag)]
    if kind == "markers":
        # otto's own markers whichever projects take part (``otto.cli.test._markers_completer``)
        builtin = _str_list(payloads.names, "builtin_markers")
        markers = sorted({*_tests(payloads).markers, *builtin})
        return complete_marker_expression(markers, frag)
    if kind == "payload":
        sep = source.get("sep")
        if sep and source.get("live_past_sep") and sep in frag:
            raise Handover("list fragment past its first separator")
        values = _payload_values(
            source,
            payloads.names,
            labs,
            res.host_id if res else None,
            res.term if res else None,
            res,
            _filtering(payloads.scope, res),
        )
        if sep:
            return complete_separated_list(values, frag, sep)
        return [v for v in values if v.startswith(frag)]
    if kind == "observed":
        stamp = time.time() if now is None else now
        return [
            v for v in _observed_values(source, payloads, res, labs, stamp) if v.startswith(frag)
        ]
    raise Handover(f"unknown source kind {kind!r}")


def _target(res: Resolution, frag: str) -> tuple[str, dict[str, Any] | None, str]:
    """Mirror ``typer._click.shell_completion._resolve_incomplete``: decide what *frag* completes.

    ``("param", param, frag)`` for a parameter's values; ``("command", None, frag)``
    for the command's own menu. click's rules, in click's order: a bare ``=`` is an
    empty fragment; ``--x=val`` splits into the pending option's name and the value
    part, and click APPENDS that name to ``args`` rather than skipping its remaining
    rules, so the option-name rule below still runs on the value part (``--lab=-``
    completes option NAMES) while the pending rule, which reads ``args[-1]``, is
    answered by the appended name itself and never by the previous word (that is
    what ``eq`` suppresses); a fragment starting with ``-`` is an option NAME unless
    ``--`` appeared anywhere on the line; else the option named by the LAST complete
    word, read textually (``otto --xdir --lab <TAB>`` completes labs although the
    parser took ``--lab`` as ``--xdir``'s value); else the first positional that is
    variadic or not yet given; else the command.
    """
    node = res.node
    pending = None
    eq = False
    if frag == "=":
        frag = ""
    elif "=" in frag and frag.startswith("-"):
        name, _, frag = frag.partition("=")
        param, _ = _match_option(node, name, res)
        pending = param if param["takes_value"] else None
        eq = True
    if frag.startswith("-") and not res.seen_dashdash:
        return "command", None, frag  # runs after the split too: `args.append(name)` is not `--`
    if not eq and res.last_token is not None and res.last_token.startswith("-"):
        for param in _options(node, res):  # _is_incomplete_option: args[-1] in opts
            if param["takes_value"] and res.last_token in param["flags"]:
                _reject_multi_value(param)
                pending = param
                break
    if pending is not None:
        return "param", pending, frag
    for index, param in enumerate(_positionals(node, res)):
        if param["nargs"] > 1:
            raise Handover(f"nargs={param['nargs']} positional {param['name']}")
        if param["nargs"] == -1 or index >= res.positionals:
            return "param", param, frag
    return "command", None, frag


def complete(
    tree: dict[str, Any],
    res: Resolution,
    frag: str,
    environ: dict[str, str],
    payloads: Payloads,
    now: float | None = None,
) -> list[str]:
    """Compute the candidates for *frag* after the walk, in Typer's order.

    The menu and every owned payload offer only what the run's projects
    contribute (*payloads*' ``scope``, :func:`_filtering`); a hidden name typed
    in full still resolved on the walk (:func:`_descend` reads the whole view).
    """
    labs = selected_labs(res.root_lab_values, environ)
    kind, param, frag = _target(res, frag)
    if kind == "param" and param is not None:
        return _source_values(param, frag, labs, payloads, res=res, now=now)
    # TyperGroup.shell_complete: visible subcommands by prefix, then Command.shell_complete's
    # option names for a non-alphanumeric fragment (given non-multiple options excluded).
    view = _view(tree, res.node, res, payloads.names.get("host_classes_by_id", {}))
    items = _offered_commands(
        payloads.names,
        [name for name in view if name.startswith(frag)],
        view,
        _filtering(payloads.scope, res),
    )
    if frag and not frag[0].isalnum():
        items.extend(
            flag
            for p in _options(res.node, res)
            if p["multiple"] or p["name"] not in res.given
            for flag in p["flags"]
            if flag.startswith(frag)
        )
    return items


# --- locate and validate (spec sections 4.1-4.2) --------------------------------


def install_identity() -> dict[str, str]:
    """Mirror ``otto.config.completion_cache.install_identity``: no file is touched.

    This module is ``otto/_shim_complete.py``, so its directory is the
    ``otto`` package's as imported.
    """
    package = os.path.dirname(__file__)
    return {"package": package, "prefix": sys.prefix, "python": _python_version()}


def install_dirname(identity: dict[str, str]) -> str:
    """Mirror ``otto.config.completion_cache.install_dirname``."""
    fields = "\n".join(identity[key] for key in ("package", "prefix", "python"))
    return f"install-{hashlib.sha256(fields.encode()).hexdigest()[:8]}"


def locate_cache(environ: dict[str, str]) -> str:
    """Locate ``<OTTO_HOME or ~/.otto>/<workspace_key>/install-<hash8>/completion_cache.json``.

    From *environ*, and this install's identity (:func:`install_dirname`):
    installs sharing a home each read their own entry.

    An ``OTTOPATH`` that names no root is the project-free workspace: its key
    is the empty set's, where the full path stores otto's built-in commands
    (``otto.config.completion_cache.keeps_entries``). Roots that do not load
    find no file there and hand over, so the full path reports them.
    """
    raw = environ.get(OTTOPATH_VAR, "")
    roots = collapse_path_list([kept_path_spelling(p) for p in _PATH_LIST_SEP.split(raw) if p])
    install = install_dirname(install_identity())
    return os.path.join(home_dir(environ), workspace_key(roots), install, CACHE_FILENAME)


def servable_shim(data: Any, now: float) -> dict[str, Any]:
    """Return the shim payload iff the file, schema, taint and TTL allow (spec 4.2 step 1)."""
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise Handover("schema mismatch", stale=True)
    if data.get("install") != install_identity():
        raise Handover("another install's cache", stale=True)
    sections = data.get("sections")
    if not isinstance(sections, dict):
        raise Handover("no sections", stale=True)
    shim = sections.get("shim")
    if not isinstance(shim, dict) or not isinstance(shim.get("payload"), dict):
        raise Handover("no shim section", stale=True)
    _check_live(shim, now)
    names = sections.get("names")
    if not isinstance(names, dict) or not isinstance(names.get("payload"), dict):
        raise Handover("no names section", stale=True)
    # The shim serves `names` data too, so that entry must be live by its own stamps:
    # an expired names entry is never served, whatever the shim entry says.
    _check_live(names, now)
    return shim["payload"]


def _check_live(entry: dict[str, Any], now: float) -> None:
    """Hand over unless *entry* is untainted and inside its stored TTL.

    Mirrors the Python reader (``completion_cache._section_payload_if_fresh``
    over ``cache_sections.stored_ttl_seconds``): the TTL is the one the writer
    decided and stored (``write_sections``), never decided here, and only a
    non-bool ``int`` is a TTL; a bool or a float is a miss.
    """
    if entry.get("tainted"):
        raise Handover("tainted")
    at = entry.get("generated_at")
    ttl = entry.get("ttl_seconds")
    if not isinstance(ttl, int) or isinstance(ttl, bool):
        raise Handover("expired", stale=True)
    if not isinstance(at, (int, float)) or now - at > ttl:
        raise Handover("expired", stale=True)


def _stat_pass(triples: list[Any]) -> None:
    """Hand over unless every key path is in the class, and stat, it was stored with.

    Mirrors ``otto.config.corpus_snapshot.classify``: a stat is absent on
    ``ENOENT`` or ``ENOTDIR`` only, and unreadable on any other ``OSError``
    (``ELOOP``, ``EACCES``, ...). A key stored as absent (``[path, None,
    None]``) or unreadable (``[path, None, UNREADABLE_SIZE]``) that is still
    in that class is unchanged; a change of class, or of a real stat's mtime
    or size, hands over.
    """
    for path, mtime_ns, size in triples:
        try:
            st = os.stat(path)
        except (FileNotFoundError, NotADirectoryError):
            if mtime_ns is None and size is None:
                continue
            raise Handover(f"stale: {path} is gone", stale=True) from None
        except OSError:
            if mtime_ns is None and size == UNREADABLE_SIZE:
                continue
            raise Handover(f"stale: {path} cannot be read", stale=True) from None
        if mtime_ns is None:
            raise Handover(f"stale: {path} appeared", stale=True)
        if st.st_mtime_ns != mtime_ns or st.st_size != size:
            raise Handover(f"stale: {path} changed", stale=True)


def _inventory_pass(block: Any) -> None:
    kind = block.get("kind") if isinstance(block, dict) else None
    if kind == "none":
        return
    if kind == "stat":
        _stat_pass(block.get("files", []))
        return
    raise Handover("opaque inventory")


def _marker_fresh(marker: str, cache_mtime_ns: int, now: float) -> bool:
    try:
        st = os.stat(marker)
    except OSError:
        return False
    # A marker dated after `now` (the clock stepped back) is not "under a minute old".
    return st.st_mtime_ns >= cache_mtime_ns and 0 <= now - st.st_mtime < WINDOW_SECONDS


def _touch(marker: str) -> bool:
    """Touch *marker*, creating it if need be; ``False`` when it cannot be written."""
    # No contextlib.suppress: that import would be paid on every TAB.
    try:
        os.utime(marker, None)
    except FileNotFoundError:
        try:
            with open(marker, "a", encoding="utf-8"):
                pass
        except OSError:
            return False
    except OSError:
        return False
    return True


def _check_names(payload: dict[str, Any], cache_dir: str, cache_mtime_ns: int, now: float) -> str:
    """Check the ``names`` key set and the inventory, unless the marker window vouches for them."""
    marker = marker_path(cache_dir, "names")
    if _marker_fresh(marker, cache_mtime_ns, now):
        return "marker"
    _stat_pass(payload["keys"])
    _inventory_pass(payload.get("inventory"))
    _touch(marker)
    return "stat"


def validate_keys(cache_path: Any, data: dict[str, Any], now: float) -> str:
    """Validate the ``names`` key set (spec 4.2 steps 2-3).

    Returns ``"stat"`` if it needed a full stat pass (after which its marker
    is touched), else ``"marker"``.
    """
    payload = servable_shim(data, now)
    cache_path = str(cache_path)
    # The caller READ the file before this stat, so a rewrite landing between the
    # two makes this mtime the NEW entry's while `data` is the old one, and a
    # marker written after it looks fresh: one TAB can be answered from data up to
    # the window old. That is the window's own contract -- a fresh marker vouches
    # for nothing newer than WINDOW_SECONDS anyway -- and the next TAB re-stats,
    # so closing it would cost a second read for a staleness the design accepts.
    cache_mtime_ns = os.stat(cache_path).st_mtime_ns
    return _check_names(payload, os.path.dirname(cache_path), cache_mtime_ns, now)


# --- the test tables (design 2026-09-27 §9.2) -------------------------------------


def _stat_pair(path: str) -> list[int] | None:
    """Mirror ``otto.config.collected_tests._stat_pair``: ``[mtime_ns, size]``, or ``None``."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return [st.st_mtime_ns, st.st_size]


def selectable_names(classes: list[str], name: str) -> list[str]:
    """Mirror ``otto.config.project.selectable_names``, verbatim."""
    base = name.partition("[")[0]
    return [base, *classes, *([f"{classes[-1]}::{base}"] if classes else [])]


def _python_version() -> str:
    major, minor, micro = sys.version_info[:3]
    return f"{major}.{minor}.{micro}"


def _env_pass(root: str, env: dict[str, Any], stat: Any) -> None:
    """Mirror ``classify``'s ``env`` comparison (``collected_tests.current_env``), by stat.

    The interpreter's own fields are compared by value with the install's
    identity (:func:`install_identity`): the Python version, and
    ``sys.prefix``, the venv (worktree venvs share one Python and one
    ``OTTO_HOME``, and each keeps its own cache file, :func:`install_dirname`).
    The pytest and otto versions are not read here (that needs the installed
    distributions' metadata): installing either moves the stat of the
    site-packages directory it lands in, which is.
    """
    identity = install_identity()
    for field in ("python", "prefix"):
        if env.get(field) != identity[field]:
            raise Handover(f"test-names cache env moved: {field}", stale=True)
    watched = [
        *env["site_packages"].items(),
        *env["configs"].items(),
        (os.path.join(root, SETTINGS_RELPATH), env["settings"]),
    ]
    for path, before in watched:
        if stat(path) != before:
            raise Handover(f"test-names cache env moved: {path}", stale=True)


def _tables(
    data: dict[str, Any], payload: dict[str, Any], now: float, roots: "list[str] | None" = None
) -> list[Any]:
    """Every project's table, in the order the payload lists the projects; a cold one hands over.

    With *roots*, only those projects' tables: another project's is never
    read, so its being cold never hands over.
    """
    namespace = data.get(TABLES_KEY)
    namespace = namespace if isinstance(namespace, dict) else {}
    tables = []
    for root in payload["tables"]:
        if roots is not None and root not in roots:
            continue
        table = namespace.get(root)
        if not isinstance(table, dict) or table.get("schema_version") != TABLE_SCHEMA:
            raise Handover(f"no test-names cache for {root}", stale=True)
        at = table.get("generated_at")
        if not isinstance(at, int) or now - at > TABLE_TTL_SECONDS:
            raise Handover(f"test-names cache expired for {root}", stale=True)
        tables.append((root, table))
    return tables


def _check_age(marker: str, now: float) -> float | None:
    """Seconds since the tables were last checked, or ``None`` with no record of it.

    A marker dated after *now* (the clock stepped back) is no record.
    """
    try:
        age = now - os.stat(marker).st_mtime
    except OSError:
        return None
    return age if age >= 0 else None


def table_view(
    cache_path: str, data: dict[str, Any], now: float, roots: "list[str] | None" = None
) -> TestNames:
    """Answer a tests site from the tables, statting nothing they track.

    With *roots* (the projects taking part, :func:`_kept_roots`), only those
    projects' tables are read. With no table to read (none at *roots*, or no
    project at all) the answer is empty and no check is due, since no table
    could answer.

    Mirrors ``collected_tests.completion_view`` for a warm table.
    Every record offers what pytest last recorded in it, so a file edited,
    added or deleted since shows up one check later: the O(corpus) stat pass
    is the detached collect child's (``classify``), started when
    :data:`CHECK_WINDOW_SECONDS` have passed since the tables were last
    checked (:attr:`TestNames.check_due`). Every table's ``env`` is checked
    here, a handful of ``stat`` calls whatever the corpus size, because a
    table another interpreter, venv or pytest config wrote vouches for
    nothing.
    """
    payload = data["sections"]["shim"]["payload"]
    tables = _tables(data, payload, now, roots)
    if not tables:
        return TestNames([], [], False)
    names: set[str] = set()
    markers: set[str] = set()
    for root, table in tables:
        _env_pass(root, table["env"], _stat_pair)
        markers.update(table["registered_markers"])
        for record in table["files"].values():
            markers.update(record["markers"])
            for classes, name in record["tests"]:
                names.update(selectable_names(classes, name))
    marker = marker_path(os.path.dirname(cache_path), "tests")
    age = _check_age(marker, now)
    return TestNames(sorted(names), sorted(markers), age is None or age >= CHECK_WINDOW_SECONDS)


# --- the check behind the answer (design 2026-09-27 §9.2, Chris 2026-09-28) ------


def _younger_than(path: str, seconds: float, now: float) -> bool:
    """Mirror ``otto.config.completion_cache._younger_than`` (one ``stat``)."""
    try:
        return now - os.stat(path).st_mtime <= seconds
    except OSError:
        return False


def _child_environ(environ: dict[str, str]) -> dict[str, str]:
    """Mirror ``otto.config.completion_cache._collect_child_command``'s environment."""
    env = dict(environ)
    for var in ("_OTTO_COMPLETE", "COMP_WORDS", "COMP_CWORD"):
        env.pop(var, None)
    for var in _CHILD_PATH_VARS:
        if env.get(var):
            paths = [kept_path_spelling(p) for p in _PATH_LIST_SEP.split(env[var]) if p]
            if var == OTTOPATH_VAR:
                paths = collapse_path_list(paths)
            env[var] = os.pathsep.join(paths)
    env[DUMP_TESTS_ENV_VAR] = DUMP_TESTS_STORED
    env[COLLECT_OWNER_ENV_VAR] = f"{os.getpid()}-{time.monotonic_ns()}"
    return env


_started: list[Any] = []
"""The detached children this process started, held so none is reported as a leak."""


def spawn_refresh(cache_dir: str, environ: dict[str, str], now: float | None = None) -> bool:
    """Start the collect child detached; ``True`` when one started. Never raises.

    Mirrors ``otto.config.completion_cache.spawn_collect_child``: skipped
    while a collect child holds a fresh lock (the lock's ``stat`` first, so a
    burst of TABs starts one child) and during the cooldown after a failure.
    The child is the venv's ``otto`` in the collect mode, in its own session,
    with ``/dev/null`` for every stream and no inherited descriptors; it
    stats what the tables track, re-reads what moved and rewrites the tables
    for the next TAB. Starting it touches the ``tests`` marker, which starts
    the next :data:`CHECK_WINDOW_SECONDS`, so the TABs of a burst start one;
    a marker that cannot be touched starts no child at all.
    Called after the answer is written, which is why ``subprocess`` is
    imported here.
    """
    now = time.time() if now is None else now
    lock = os.path.join(cache_dir, COLLECT_LOCK_FILENAME)
    if _younger_than(lock, COLLECT_LOCK_STALE_SECONDS, now):
        return False
    cooldown = os.path.join(cache_dir, COLLECT_COOLDOWN_FILENAME)
    if _younger_than(cooldown, COLLECT_COOLDOWN_SECONDS, now):
        return False
    otto_bin = os.path.join(os.path.dirname(sys.executable), "otto")
    if not os.path.exists(otto_bin):
        return False
    if not _touch(marker_path(cache_dir, "tests")):
        # With no record of this check, every TAB of a burst would start one.
        return False
    import subprocess

    try:
        child = subprocess.Popen(  # noqa: S603 — venv otto binary, fixed argv, no shell
            [otto_bin],
            env=_child_environ(environ),
            cwd=os.path.abspath(cache_dir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    except (subprocess.SubprocessError, OSError):
        return False
    _started.append(child)
    return True


# --- entry ---------------------------------------------------------------------


def _load_cache(cache_path: str) -> dict[str, Any]:
    """Read and decode the cache file: one open, one read, nothing else.

    Its own function so the shim-versus-Typer differential can decode each
    distinct cache text once across thousands of TABs; a real TAB is one
    process and reads the file once whatever this is.
    """
    with open(cache_path, encoding="utf-8") as fh:
        return json.load(fh)


def _answer_items(environ: dict[str, str], now: float) -> tuple[list[str], str | None]:
    """Compute the candidates for this TAB and the cache dir to refresh, or raise :class:`Handover`.

    The second item is ``None`` unless a tests site found the tables' check due.
    """
    if environ.get("_OTTO_COMPLETE") != "complete_bash":
        raise Handover("not bash")
    words = split_arg_string(environ.get("COMP_WORDS", ""))
    cword = int(environ.get("COMP_CWORD", "1"))
    args = words[1:cword]
    frag = words[cword] if cword < len(words) else ""
    cache_path = locate_cache(environ)
    try:
        data = _load_cache(cache_path)
    except OSError:
        raise Handover("no cache file", stale=True) from None
    payload = servable_shim(data, now)
    names = data["sections"]["names"]["payload"]
    run_scope = _RunScope(names, environ)
    res = resolve(
        payload["tree"],
        args,
        names.get("host_classes_by_id", {}),
        names.get("option_candidates"),
        run_scope,
    )
    site = _site_for(res, frag)
    cache_mtime_ns = os.stat(cache_path).st_mtime_ns  # see validate_keys for the race
    _check_names(payload, os.path.dirname(cache_path), cache_mtime_ns, now)
    scope = run_scope.of(res)  # once per TAB: the walk's, when a node there asked
    tests = (
        table_view(cache_path, data, now, _kept_roots(names, scope, res))
        if site == "tests"
        else None
    )
    observed = data.get(DOCKER_OBSERVED_KEY)
    payloads = Payloads(names, tests, observed, scope)
    items = complete(payload["tree"], res, frag, environ, payloads, now=now)
    refresh = os.path.dirname(cache_path) if tests is not None and tests.check_due else None
    return items, refresh


class Outcome:
    """What the shim decided for one TAB: the candidates, or ``None`` and the reason."""

    __slots__ = ("items", "reason", "refresh", "stale")

    def __init__(
        self,
        items: list[str] | None,
        reason: str = "",
        stale: bool = False,
        refresh: str | None = None,
    ) -> None:
        self.items = items
        self.reason = reason  # empty when answered; for `otto cache info` and tests otherwise
        self.stale = stale  # True iff the CACHE (not just this TAB) needs a rebuild
        # The cache dir whose collect child to start once the answer is written
        # (spawn_refresh); None when nothing the answer read has moved.
        self.refresh = refresh


def answer_or_reason(environ: dict[str, str], now: float | None = None) -> Outcome:
    """Compute the candidates for this TAB, or ``None`` and why the shim hands over."""
    try:
        items, refresh = _answer_items(environ, time.time() if now is None else now)
    except Handover as e:
        return Outcome(None, e.reason, e.stale)
    except Exception as e:  # noqa: BLE001
        # a TAB never tracebacks; the full path decides
        return Outcome(None, f"error: {type(e).__name__}: {e}")
    return Outcome(items, refresh=refresh)


def _site_for(res: Resolution, frag: str) -> str:
    """Name the key set the answer will read: the ONE target rule ``complete`` applies."""
    kind, param, _ = _target(res, frag)
    return site_of(param["source"]) if kind == "param" and param is not None else "names"


def inspect_shim(cache_path: Any, now: float | None = None) -> str:
    """Describe, for ``otto cache info``, whether the NEXT names-site TAB would be served."""
    now = time.time() if now is None else now
    try:
        try:
            with open(str(cache_path), encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            raise Handover("no cache file", stale=True) from None
        how = validate_keys(cache_path, data, now)
        if how == "stat":
            return "served (validated now)"
        marker = marker_path(os.path.dirname(str(cache_path)), "names")
        ago = int(now - os.stat(marker).st_mtime)
    except Handover as e:
        return f"handing over — {e.reason}"
    except Exception as e:  # noqa: BLE001
        return f"handing over — error: {type(e).__name__}: {e}"
    return f"served (validated {ago}s ago)"


def inspect_tests(cache_path: Any, now: float | None = None) -> str:
    """Describe, for ``otto cache info``, what the NEXT test-name TAB would do.

    The same checks such a TAB runs (the ``names`` key set, then the test
    tables' ``env``), so a passing stat pass of the ``names`` key set touches
    the ``names`` marker as a TAB would; the ``tests`` marker is only read.
    The answer is served, with when the tables were last checked and when
    the next check is due, or handed over, and why. Whether a due check
    starts at once is the collect child's lock and cooldown to say, reported
    on their own line.
    """
    now = time.time() if now is None else now
    try:
        try:
            with open(str(cache_path), encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            raise Handover("no cache file", stale=True) from None
        validate_keys(cache_path, data, now)
        found = table_view(str(cache_path), data, now)
    except Handover as e:
        return f"handing over — {e.reason}"
    except Exception as e:  # noqa: BLE001
        return f"handing over — error: {type(e).__name__}: {e}"
    count = len(found.names)
    noun = "name" if count == 1 else "names"
    age = _check_age(marker_path(os.path.dirname(str(cache_path)), "tests"), now)
    if age is None:
        when = "no check recorded, a check is due"
    elif found.check_due:
        when = f"last checked {int(age)}s ago, a check is due"
    else:
        left = int(CHECK_WINDOW_SECONDS - age)
        when = f"checked {int(age)}s ago, the next check is due in {left}s"
    return f"served ({count} {noun}; {when})"
