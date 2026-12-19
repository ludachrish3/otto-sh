"""Answer a bash TAB from the completion sub-caches with the standard library alone.

Specified in section 4 of the shim-completion spec, on the sub-cache layout of
the TAB-cache design (2026-12-16, "The TAB path"). This module is imported by
``otto._shim`` BEFORE anything else in otto, on every TAB, so it imports ``os``,
``shlex``, ``sys``, ``time`` and ``typing`` (already loaded by ``otto/__init__``,
so free), plus two siblings: :mod:`otto.home_root` (the one derivation of otto's
home, which itself imports only ``os`` and ``typing``) and :mod:`otto.subcache`
(the sub-caches' registry and reader, a stdlib leaf), and nothing else: not
``dataclasses`` (which drags in ``inspect``, ``dis`` and ``ast``; measured +74 file
syscalls per TAB on an NFS home) and not ``pathlib`` (``os.path`` by design;
``.ruff.toml`` exempts this file from ``PTH``). :mod:`otto.subcache_refresh`
(and ``subprocess`` with it) is imported only when a sub-cache is missing (the
bounded build, :func:`otto.subcache.answer_with_builds`) or, by ``otto._shim``,
after the answer is written when one is due. :mod:`otto.pre_lab_scope` (the
scope rule, which imports only ``re`` and ``typing``) is imported only by a TAB
the run's projects can filter (an ``-E`` word, or a selected lab while a
project declares ``lab_patterns``), or whose walk reaches a command node that
records a ``scoped`` value other than ``false``. ``tests/unit/test_shim.py``
pins the warm module set; the shim's budget surfaces deny the module roots
named by ``SHIM_DENY`` in ``scripts/import_budget.py``. Every function that
mirrors product code names what it mirrors; change both or neither:
``tests/unit/shim/test_differential.py`` is the net.

A TAB opens only the sub-cache records its words need (:class:`otto.subcache.NamesView`:
``builtin`` and ``registered`` for the walk, ``labs_hosts`` for a host id or a
lab name, ``projects`` only when something can be filtered or a test-name site
needs the roots, a project's ``tests-<key>`` table for its test names) and
stats nothing they track. A record is served whatever its age; one past its
TTL or its check window is queued for the background refresher after the
answer is written (``otto._shim``). A missing one is built by the refresher
while the TAB waits, bounded (:data:`otto.subcache.FIRST_BUILD_DEADLINE_SECONDS`,
:data:`otto.subcache.TABLE_FIRST_BUILD_DEADLINE_SECONDS` for a test table);
past the deadline the TAB answers with what is there. A test table whose
interpreter, venv or installation moved (another venv wrote it) vouches for
nothing and counts as missing; its pytest configs are the refresher's to check.

The parser mirrored here is Typer's vendored click (``typer._click``); each rule
is cited by the function it lives in there.

Any case this module cannot answer raises :class:`Handover`; the caller then runs
today's path in-process, which is always right. The cache switched off
(``otto cache disable``) hands every TAB over.
"""

# Spec: docs/superpowers/specs/2026-09-04-shim-completion-design.md, section 4.

import os
import shlex
import sys
import time
from typing import TYPE_CHECKING, Any

from .subcache import (
    BUILD_TIMEOUT_ENV_VAR,
    DOCKER_OBSERVED_KEY,
    FIRST_BUILD_DEADLINE_SECONDS,
    OWNED_PAYLOAD_KEYS,
    SPECS,
    TABLE_FIRST_BUILD_DEADLINE_SECONDS,
    NamesView,
    answer_with_builds,
    full_row,
    key_readable,
    locate_workspace_dir,
    seconds_from_env,
    table_id,
    valid_entry_scope,
    workspace_roots,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

TABLE_SCHEMA = 6
"""``otto.config.collected_tests.RECORDS_SCHEMA_VERSION``."""
DOCKER_OBSERVED_SCHEMA = 1
"""``otto.config.completion_cache.DOCKER_OBSERVED_SCHEMA_VERSION``."""
DOCKER_OBSERVED_CONTAINERS_TTL_SECONDS = 15 * 60
DOCKER_OBSERVED_IMAGES_TTL_SECONDS = 24 * 60 * 60
"""The two TTLs of ``__docker_observed__``, each sub-entry judged against its own."""
SETTINGS_RELPATH = os.path.join(".otto", "settings.toml")
"""``otto.config.scope.TOML_SETTINGS_PATH``: the ``settings`` stat of a table's ``env``."""
_MARKER_KEYWORDS = frozenset({"and", "or", "not"})


# A control-flow signal the caller catches, not an error: no "Error" suffix.
class Handover(Exception):  # noqa: N818
    """The shim cannot answer this TAB; the reason is for tests and the hand-over's caller."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# --- mirrors -----------------------------------------------------------------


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
        candidates: "Callable[[], dict[str, Any] | None] | None" = None,
        run_scope: "_RunScope | None" = None,
        unscoped: bool = False,
    ) -> None:
        self.node = node
        # reads the names payload's ``option_candidates`` (the rows a node's
        # "candidates" name), called only once a node on the walk names some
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

    def __init__(self, names: Any, environ: dict[str, str]) -> None:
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
    *res*' ``candidates`` (the ``names`` payload's ``option_candidates``, read
    only here, once the node names a use), a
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
    own = [full_row(p) for p in node["params"]]
    picked = node.get("candidates")
    if not picked or res.candidates is None:
        return own
    candidates = res.candidates()
    if not candidates:
        return own
    if not key_readable("option_candidates", candidates):
        raise _bad_metadata("option_candidates")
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
        if leaf is not None and not leaf.admitted((project,), scope, kind=leaf.ADMIT_WALK):
            continue
        for row in rows.get(use["key"], []):
            if row["name"] in names or any(flag in words for flag in row["flags"]):
                continue
            names.add(row["name"])
            words.update(row["flags"])
            added.append(full_row(row))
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
    tree: dict[str, Any],
    node: dict[str, Any],
    res: Resolution,
    host_class: "Callable[[str], str | None]",
) -> dict[str, Any]:
    """Pick *node*'s subcommand map: the host's class view when the typed id's class is known.

    *host_class* looks a host id's class up (``host_classes_by_id``); it is
    called only once a host id is typed at a node ``scoped_by`` it.
    """
    if node.get("scoped_by") and res.host_id is not None:
        view = tree.get("host_classes", {}).get(host_class(res.host_id))
        if isinstance(view, dict):
            return view
    return node["commands"]


def resolve(
    tree: dict[str, Any],
    args: list[str],
    host_class: "Callable[[str], str | None]",
    candidates: "Callable[[], dict[str, Any] | None] | None" = None,
    run_scope: "_RunScope | None" = None,
) -> Resolution:
    """Walk the complete words before the fragment; every unknown construct hands over.

    *host_class* looks a typed host id's class up (:func:`_view`).
    *candidates* reads the names payload's ``option_candidates``: a node's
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
        child = _descend(tree, res, args[index], host_class)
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
    tree: dict[str, Any], res: Resolution, word: str, host_class: "Callable[[str], str | None]"
) -> "Resolution | None":
    """Resolve *word* as this group's subcommand (``TyperGroup.resolve_command``).

    ``None`` means the walk stops HERE with the context still on this group.
    """
    if word == "--" or (word.startswith("-") and len(word) > 1):
        # No command is named `--x`, so resolve_command returns None and (under
        # resilient parsing) the context STAYS on this group. Modelled, not unknown.
        return None
    child = _view(tree, res.node, res, host_class).get(word)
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
    """What the test tables offer a tests site."""

    __slots__ = ("markers", "names")

    def __init__(self, names: list[str], markers: list[str]) -> None:
        self.names = names  # sorted, each once
        self.markers = markers  # sorted, each once


class Payloads:
    """Payloads an answer reads: ``names`` always; the test tables' answer on a tests site.

    ``names`` is the TAB's :class:`otto.subcache.NamesView` (any mapping with
    ``get`` and ``[]`` reads the same: the tests' plain dicts), so a key's
    sub-cache is opened only when the answer reads it.
    """

    __slots__ = ("names", "scope", "tests")

    def __init__(self, names: Any, tests: TestNames | None = None, scope: Any = None) -> None:
        self.names = names
        self.tests = tests
        # the run's offer (:func:`_offer_scope`); None filters nothing
        self.scope = scope


# --- the run's projects ------------------------------------------------------------
#
# Mirrors ``otto.cli.invoke.offered_scope`` and its readers (``offered_names``,
# ``otto.cli.completers.offered_values`` / ``offered_roots``) over the cached
# metadata; every decision is :mod:`otto.pre_lab_scope`'s, imported only by a TAB
# that something can filter.

_CHECKED_LISTS = frozenset({"labs", "offered_labs", "builtin_markers"})
"""The ``names`` lists offered as they are stored, each checked element by element
(:func:`otto.subcache.key_readable`)."""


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
    """Return the hand-over for stored metadata :data:`otto.subcache.PAYLOAD_CHECKS` refuses.

    Through a :class:`~otto.subcache.NamesView` (every TAB) it never fires:
    the view checks each key as it reads it, by the same table, and reads a
    refused one as absent with its record marked for the build. It guards a
    payload handed in as a plain mapping.
    """
    return Handover(f"malformed scope metadata: {what}")


def _check_entry_scope(node: dict[str, Any]) -> None:
    """Hand over unless *node*'s ``admission``/``owners``/``scoped`` fields are usable."""
    if not valid_entry_scope(node):
        raise _bad_metadata(f"command {node.get('name')!r}")


def _str_list(names: Any, key: str) -> list[str]:
    """Return the ``names`` list *key* (one of :data:`_CHECKED_LISTS`), checked element-wise."""
    value = names.get(key, [])
    if not key_readable(key, value):
        raise _bad_metadata(key)
    return value


def _offer_scope(names: Any, res: Resolution, environ: dict[str, str]) -> Any:
    """Return the run's :class:`~otto.pre_lab_scope.OfferScope`; ``None`` keeps every project.

    Mirrors ``otto.cli.invoke.offered_scope``: the leaf's ``offer_scope`` over
    the cached ``project_scopes`` and the root's ``-l`` (``OTTO_LAB`` too,
    :func:`selected_labs`), ``-I`` and ``-E`` words, whatever command the walk
    reached (whether that command's entries and values are filtered is
    :func:`_filtering`'s to say; its flags always are, :func:`_params`).
    Asked once per TAB, through :class:`_RunScope`. ``None`` is the leaf's
    ``OfferScope(None, None)``. With no ``-E`` word and no lab selected
    nothing can be dropped, so the records are not even read (their
    ``projects`` sub-cache is not opened); otherwise their ``lab_patterns``
    decide (:func:`_can_drop`). When nothing can be dropped the leaf is not
    imported at all, nor are the records validated: an unfiltered answer
    reads none of them.
    """
    labs = selected_labs(res.root_lab_values, environ)
    if not res.root_exclude and not labs:
        return None
    records = names.get("project_scopes")
    if not key_readable("project_scopes", records):
        raise _bad_metadata("project_scopes")
    if not _can_drop(records, labs, res):
        return None
    from . import pre_lab_scope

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
    names: Any, key: str, values: list[str], scope: Any, qualifier: "str | None" = None
) -> list[str]:
    """Return the *values* of ``names`` key *key* no project outside *scope*'s ``kept`` owns.

    Mirrors ``otto.cli.completers.offered_values``: a value is offered when it
    is unowned or one of its owners is kept (``ADMIT_WALK``). The owners are
    ``owners[key]``, one level down under *qualifier* for a by-use-case key;
    a key that is not an owned payload's owns nothing. Only *key*'s owner map
    is read (``owners`` is a per-key view, each map in the sub-cache that holds
    its key); one the leaf's validator refuses, or that is missing, hands
    over. With no filter (*scope* ``None``) the *values* return before any
    owner is read, on purpose: an unfiltered answer reads no owner, so its
    words are the same either way, and checking would import the leaf on
    every TAB nothing filters.
    """
    if scope is None:
        return values
    from . import pre_lab_scope

    if key not in OWNED_PAYLOAD_KEYS:
        return values
    lookup = getattr(names.get("owners"), "get", None)  # a per-key view, or a plain map
    table = lookup(key) if callable(lookup) else None
    if table is None or not key_readable(f"owners.{key}", table):
        raise _bad_metadata("owners")
    if qualifier is not None:
        table = table.get(qualifier, {})
    walk = pre_lab_scope.ADMIT_WALK
    return [v for v in values if pre_lab_scope.admitted(table.get(v, []), scope, kind=walk)]


def _offered_commands(
    names: Any, commands: list[str], view: dict[str, Any], scope: Any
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


def every_root(names: Any) -> list[str]:
    """Return every project's root, in project order, as ``project_scopes`` lists them.

    The roots a test-name site reads tables of when nothing is filtered, for
    the shim (:func:`_kept_roots`) and the Typer path
    (``otto.config.collected_tests.completion_view``) alike. Raises
    :class:`Handover` when the records are malformed.
    """
    records = names.get("project_scopes")
    if not key_readable("project_scopes", records):
        raise _bad_metadata("project_scopes")
    return [r["root"] for r in records]


def _kept_roots(names: Any, scope: Any, res: Resolution) -> list[str]:
    """Return the roots whose test tables the command *res* reached offers, in project order.

    Mirrors ``otto.cli.completers.offered_roots``: with no filter, every
    project's root (:func:`every_root`).
    """
    roots = every_root(names)
    scope = _filtering(scope, res)
    if scope is None:
        return roots
    records = names.get("project_scopes")
    from . import pre_lab_scope

    return pre_lab_scope.kept_roots(records, scope.kept)


def site_of(source: dict[str, Any]) -> str:
    """Name the key set a source reads: ``tests`` for the tests/markers kinds, else ``names``."""
    return "tests" if source.get("kind") in ("tests", "markers") else "names"


def _lab_host_set(names: Any, labs: list[str], always: list[str]) -> set[str]:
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
    source: dict[str, Any], names: Any, host_id: str | None, term: str | None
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
    names: Any,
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


def _default_parent(names: Any, labs: list[str]) -> "str | None":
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
    entry = _observed_hosts(payloads.names.get(DOCKER_OBSERVED_KEY)).get(host)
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
            # Read the value's record first: the Typer pass this hands over to
            # answers from it, so an absent one is built within the deadline.
            key = source.get("key")
            if isinstance(key, str):
                payloads.names.get(key)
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
    view = _view(tree, res.node, res, _host_class_lookup(payloads.names))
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


def _host_class_lookup(names: Any) -> "Callable[[str], str | None]":
    """Return the lookup of a host id's class: ``host_classes_by_id``, read at the first call."""

    def host_class(host_id: str) -> "str | None":
        found = names.get("host_classes_by_id", {})
        return found.get(host_id) if isinstance(found, dict) else None

    return host_class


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


def _env_moved(root: str, env: dict[str, Any], stat: Any) -> "str | None":
    """Whether the table's *env* is this interpreter's: what moved, or ``None`` when it holds.

    The identity half of ``classify``'s ``env`` comparison
    (``collected_tests.current_env``). The interpreter's own fields are
    compared by value: the Python version, and ``sys.prefix``, the venv
    (worktree venvs share one Python and one ``OTTO_HOME``, and each keeps its
    own table, so a venv switch is never served another venv's). The pytest
    and otto versions are not read here (that needs the installed
    distributions' metadata): installing either moves the stat of the
    site-packages directory it lands in, which is. The pytest config files
    are not stat'ed: they are the table record's inputs
    (``collected_tests.table_inputs``), checked by the refresher at the
    table's check window as the test files are.
    """
    for field, now in (("python", _python_version()), ("prefix", sys.prefix)):
        if env.get(field) != now:
            return field
    watched = [
        *env["site_packages"].items(),
        (os.path.join(root, SETTINGS_RELPATH), env["settings"]),
    ]
    for path, before in watched:
        if stat(path) != before:
            return path
    return None


def table_view(names: NamesView, roots: list[str]) -> TestNames:
    """Answer a tests site from the tables of the projects at *roots*, statting nothing they track.

    Mirrors ``collected_tests.completion_view`` for warm tables. Each root's
    table is its own sub-cache (``tests-<key>``), opened here and nowhere
    else. Every table offers what pytest last recorded in it, so a file
    edited, added or deleted since shows up one check later: the O(corpus)
    stat pass is the refresher's (``classify``), queued once the table's
    check window lapses. Every table's interpreter and venv are checked here
    (:func:`_env_moved`), a handful of ``stat`` calls whatever the corpus
    size, because a table another interpreter or venv wrote vouches for
    nothing: it counts
    as missing (:meth:`~otto.subcache.NamesView.mark_missing`), so the
    refresher builds it within the TAB's deadline, as does one from another
    table schema. A missing table offers nothing.
    """
    found_names: set[str] = set()
    markers: set[str] = set()
    for root in roots:
        record = names.table(root)
        if record is None:
            continue
        table = record.payload.get("table")
        if (
            not isinstance(table, dict)
            or table.get("schema_version") != TABLE_SCHEMA
            or _env_moved(root, table["env"], _stat_pair) is not None
        ):
            names.mark_missing(table_id(root))
            continue
        markers.update(table["registered_markers"])
        for entry in table["files"].values():
            markers.update(entry["markers"])
            for classes, name in entry["tests"]:
                found_names.update(selectable_names(classes, name))
    return TestNames(sorted(found_names), sorted(markers))


# --- entry ---------------------------------------------------------------------


def _site_for(res: Resolution, frag: str) -> str:
    """Name the key set the answer will read: the ONE target rule ``complete`` applies."""
    kind, param, _ = _target(res, frag)
    return site_of(param["source"]) if kind == "param" and param is not None else "names"


def _walk(
    names: NamesView, tree: dict[str, Any], args: list[str], run_scope: _RunScope
) -> Resolution:
    """Resolve *args* over *tree* as the TAB's answer does: the one walk of the words."""
    return resolve(
        tree,
        args,
        _host_class_lookup(names),
        lambda: names.get("option_candidates"),
        run_scope,
    )


def answer_from(
    names: NamesView, args: list[str], frag: str, environ: dict[str, str], now: float
) -> list[str]:
    """Compute one TAB's candidates from *names*; ``[]`` while ``builtin`` is missing.

    The tree is composed from ``builtin`` and ``registered``
    (:meth:`~otto.subcache.NamesView.tree`); every other sub-cache is opened
    only when the walk or the answer reads one of its keys. A walk that
    cannot go on while a sub-cache is missing (a project's command, whose node
    ``registered`` holds) answers nothing rather than hand over: the caller
    builds what is missing and asks again (:func:`otto.subcache.answer_with_builds`).
    """
    tree = names.tree()
    if tree is None:
        return []
    try:
        run_scope = _RunScope(names, environ)
        res = _walk(names, tree, args, run_scope)
        scope = run_scope.of(res)  # once per TAB: the walk's, when a node there asked
        tests = (
            table_view(names, _kept_roots(names, scope, res))
            if _site_for(res, frag) == "tests"
            else None
        )
        return complete(tree, res, frag, environ, Payloads(names, tests, scope), now=now)
    except Handover:
        if names.missing:
            return []
        raise


class Outcome:
    """What the shim decided for one TAB: the candidates, or ``None`` and the reason."""

    __slots__ = ("items", "reason", "refresh", "workspace")

    def __init__(
        self,
        items: list[str] | None,
        reason: str = "",
        refresh: "dict[str, str] | None" = None,
        workspace: str = "",
    ) -> None:
        self.items = items
        self.reason = reason  # empty when answered; for tests and the hand-over otherwise
        # The sub-caches the answer found due, each with why: queued for the
        # refresher once the answer is written (``otto._shim``).
        self.refresh: dict[str, str] = {} if refresh is None else refresh
        self.workspace = workspace  # the workspace home the answer read


def _answer(environ: dict[str, str], now: float) -> Outcome:
    if environ.get("_OTTO_COMPLETE") != "complete_bash":
        raise Handover("not bash")
    words = split_arg_string(environ.get("COMP_WORDS", ""))
    cword = int(environ.get("COMP_CWORD", "1"))
    args = words[1:cword]
    frag = words[cword] if cword < len(words) else ""
    read: list[NamesView] = []

    def answer_reading(names: NamesView, *rest: Any) -> list[str]:
        read[:] = [names]
        return answer_from(names, *rest)

    started = time.monotonic()
    try:
        answer = answer_words(args, frag, environ, now, answer=answer_reading, started=started)
    except Handover:
        # The Typer path answers next, from what was read and on what is left of the deadline.
        _handed[:] = [Handed(view, started) for view in read]
        raise
    if answer is None:
        raise Handover("cache off")
    return Outcome(answer.items, refresh=dict(answer.view.due), workspace=answer.workspace)


def probe_from(
    names: NamesView, args: list[str], frag: str, environ: dict[str, str], now: float
) -> list[str]:
    """:func:`answer_from`, where a case the shim cannot answer is ``[]`` instead of a hand-over.

    The Typer path's pass (``otto.cli.main``): it answers through click, so
    what it needs from this module is the sub-caches the words read, opened
    and built as a bash TAB's are, never the shim's own answer. A value no
    reader can use was refused by the view as it read it, its record marked
    for the build as an absent one is (:data:`otto.subcache.PAYLOAD_CHECKS`).
    Never raises.
    """
    try:
        return answer_from(names, args, frag, environ, now)
    except Exception:  # noqa: BLE001 — a probe never fails: click answers, from what is there
        return []


class WordsAnswer:
    """What :func:`answer_words` computed: the items, the view its last pass read, the workspace."""

    __slots__ = ("items", "view", "workspace")

    def __init__(self, items: list[str], view: NamesView, workspace: str) -> None:
        self.items = items
        self.view = view
        self.workspace = workspace


def answer_words(
    args: list[str],
    frag: str,
    environ: dict[str, str],
    now: float,
    *,
    answer: "Callable[[NamesView, list[str], str, dict[str, str], float], list[str]]" = answer_from,
    handed: "Handed | None" = None,
    started: "float | None" = None,
) -> "WordsAnswer | None":
    """Answer the TAB words *args* and *frag* from the sub-caches, building missing ones, bounded.

    THE TAB's read of the sub-caches, for the shim and the Typer path alike
    (``otto.cli.main._cached_names_payload``): the workspace
    (:func:`~otto.subcache.locate_workspace_dir`), the deadlines
    (:data:`~otto.subcache.FIRST_BUILD_DEADLINE_SECONDS`, or
    :data:`~otto.subcache.TABLE_FIRST_BUILD_DEADLINE_SECONDS` for a test
    table, both under :data:`~otto.subcache.BUILD_TIMEOUT_ENV_VAR`), the
    prefetch and the bounded build (:func:`otto.subcache.answer_with_builds`).
    *answer* computes a pass's items (:func:`answer_from`, or
    :func:`probe_from` for the Typer path, which answers through click).
    *handed* is what the shim left when it handed this TAB over
    (:func:`take_handed`): the view it read, so the Typer path reads no
    record twice, and when the TAB started, so its deadlines are the ones
    the shim began, never begun again. *started* is that instant
    (``time.monotonic()``) for a first reader; default now.
    ``None`` when the cache is off.
    """
    workspace = locate_workspace_dir(environ)
    if handed is not None:
        started = handed.started
    elif started is None:
        started = time.monotonic()
    found = answer_with_builds(
        lambda names: answer(names, args, frag, environ, now),
        workspace,
        environ,
        now,
        await_build=_await_build,
        prefetch=lambda names: _prefetch(names, args, frag, environ),
        deadline_at=started
        + seconds_from_env(environ, BUILD_TIMEOUT_ENV_VAR, FIRST_BUILD_DEADLINE_SECONDS),
        table_deadline_at=started
        + seconds_from_env(environ, BUILD_TIMEOUT_ENV_VAR, TABLE_FIRST_BUILD_DEADLINE_SECONDS),
        carry=None if handed is None else handed.view,
    )
    return None if found is None else WordsAnswer(found.items, found.view, workspace)


class Handed:
    """What the shim leaves the Typer path when it hands a TAB over: one TAB, one session.

    *view* is the view its last pass read; *started* is when the TAB's
    answer began (``time.monotonic()``), so the deadlines carry over.
    """

    __slots__ = ("started", "view")

    def __init__(self, view: NamesView, started: float) -> None:
        self.view = view
        self.started = started


_handed: "list[Handed]" = []
"""What the shim left when it handed the TAB over, until the Typer path takes it
(:func:`take_handed`)."""


def take_handed() -> "Handed | None":
    """Return, once, what the shim left when it handed this process's TAB over.

    The full CLI answers the TAB the shim handed over in the same process
    (``otto.cli.main._cached_names_payload``); the records the shim read are
    served to it unread (:meth:`otto.subcache.NamesView.carry`), and it waits
    only for what is left of the shim's deadlines. ``None`` when the shim
    handed nothing over, or it was taken already.
    """
    return _handed.pop() if _handed else None


def _await_build(
    workspace_dir: str,
    ids: list[str],
    environ: "Mapping[str, str]",
    deadline_at: float,
    **wait: Any,
) -> bool:
    """Have the refresher build *ids* (``otto.subcache_refresh.await_build``), imported here.

    Only a TAB that found a sub-cache missing loads the refresher's module.
    """
    from .subcache_refresh import await_build

    return await_build(workspace_dir, ids, environ, deadline_at, **wait)


def _prefetch(names: NamesView, args: list[str], frag: str, environ: dict[str, str]) -> list[str]:
    """Return what a cold TAB on *args* has built with what it found missing, in one refresher.

    Every fixed sub-cache the refresher builds, and, when the words reach a
    test-name site, the test table of each project the answer would read
    there (:func:`_tables_reached`): what a later pass of this TAB could
    find missing, so it never needs a second refresher. A test table named
    here also puts the pass's wait on the table deadline
    (:func:`otto.subcache.answer_with_builds`).
    """
    ids = [spec.id for spec in SPECS if spec.refreshable]
    ids += [table_id(root) for root in _tables_reached(names, args, frag, environ)]
    return ids


def _tables_reached(
    names: NamesView, args: list[str], frag: str, environ: dict[str, str]
) -> list[str]:
    """Return the roots whose test tables the answer to *args* reads, judged by its own walk.

    Over *names* (the pass's view, so no record is read twice) the words are
    resolved as :func:`answer_from` resolves them: at a test-name site, the
    projects the run keeps (:func:`_kept_roots`, the answer's own scope), so
    an excluded project's table is never built for it; elsewhere none
    (``otto host test <TAB>`` reaches a host site). Without a tree
    (``builtin`` absent: the first TAB of a cold workspace) or a walk that
    cannot go on until a missing record is built, the words cannot be
    resolved; the ``test`` word anywhere among them is then the hint, a
    superset that at most builds a table early: every workspace root.
    """
    tree = names.tree()
    if tree is not None:
        try:
            run_scope = _RunScope(names, environ)
            res = _walk(names, tree, args, run_scope)
            if _site_for(res, frag) != "tests":
                return []
            return _kept_roots(names, run_scope.of(res), res)
        except Handover:
            pass
    return workspace_roots(environ) if "test" in args else []


def answer_or_reason(environ: dict[str, str], now: float | None = None) -> Outcome:
    """Compute the candidates for this TAB, or ``None`` and why the shim hands over."""
    try:
        return _answer(environ, time.time() if now is None else now)
    except Handover as e:
        return Outcome(None, e.reason)
    except Exception as e:  # noqa: BLE001
        # a TAB never tracebacks; the full path decides
        return Outcome(None, f"error: {type(e).__name__}: {e}")
