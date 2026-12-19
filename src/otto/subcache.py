"""The TAB-completion sub-caches: their registry, their record files and the rules a reader applies.

The completion cache is one record file per sub-cache, under a directory named
for the cache schema and the installation
(``<workspace>/completion/v<SCHEMA>-<hash>/``, :func:`otto.home_root.store_name`),
so otto installations sharing one ``OTTO_HOME`` (another version, or another
install location) each keep their own. Each
sub-cache's id, payload keys, TTL and check window are declared once, in
:data:`SPECS`; a project's test table is a sub-cache of its own, ``tests-<key>``
(:func:`table_id`).

A record (:class:`Record`, ``<id>.json``) holds what a TAB needs: its payload,
when it was built and last checked, its TTL, its generation, the retry flag,
the reason it was last found stale and a short history of reasons. A reader
opens that one file (:func:`read_record`) and judges it by :func:`due` without
a ``stat`` of anything it tracks. The stat triples of its inputs are in a
sidecar beside it (``<id>.inputs.json``, :func:`inputs_path`), which only the
refresher's check (:func:`read_inputs`, :func:`moved_input`) and ``otto cache
info`` read: a TAB never stats its inputs, so it never reads them either. A
sidecar is not a record. Writes go through ``otto.config.subcache_store``,
which writes the sidecar first, then the record, each atomically.

A leaf on purpose: the completion shim reads it on a TAB, so it imports the
standard library and :mod:`otto.home_root` only (the bounded wait, :func:`poll`, is
a mirror of ``otto.utils.wait_for``), and no
``dataclasses``, ``pathlib``, ``contextlib`` or ``inspect`` (each costs file
operations per TAB; see ``otto._shim_complete``). ``tests/unit/test_shim.py``
pins it. Where the records live (``SCHEMA``, ``schema_dir``, ``record_path``)
and the daily TTL are :mod:`otto.home_root`'s, used here as their own: an
ordinary command asks whether a record is missing or a day old without
loading this module (``otto.config.completion_cache.fill_due``).
"""

import json
import math
import os
import re
import sys
import time
from typing import TYPE_CHECKING, Any, TypeGuard

# SHA-256 from the interpreter's built-in module, never through ``hashlib``:
# importing ``hashlib`` reads its source and OpenSSL's configuration file, four
# file operations on every TAB for one digest, where a built-in module costs
# none. Named from ``sys.builtin_module_names``, so no import searches the path
# for a module this interpreter does not have (``_sha2`` from 3.12, ``_sha256``
# before); the digest is the same, and ``hashlib`` is the fallback.
if "_sha2" in sys.builtin_module_names:
    from _sha2 import sha256  # ty: ignore[import-not-found]
elif "_sha256" in sys.builtin_module_names:
    from _sha256 import sha256  # ty: ignore[import-not-found]
else:  # pragma: no cover - an interpreter built without it
    from hashlib import sha256

from .home_root import (
    DAY_TTL_SECONDS,
    SCHEMA,
    cache_disabled,
    collapse_path_list,
    home_dir,
    kept_path_spelling,
    record_path,
    schema_dir,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

CHECK_WINDOW_SECONDS = 60
"""How long after a check a sub-cache's inputs are trusted without another."""

TABLE_CHECK_WINDOW_SECONDS = 10 * 60
"""A test table's check window, ten minutes, as the old collect child's was."""

LIVE_TTL_SECONDS = 5 * 60
"""The TTL of live data (a networked inventory, reservation holders)."""

TUNNELS_TTL_SECONDS = 120
"""The dynamic tunnels' TTL, as today."""

FIRST_BUILD_DEADLINE_SECONDS = 2.0
"""How long a TAB waits for the sub-caches it finds missing, the host-enumeration deadline."""

TABLE_FIRST_BUILD_DEADLINE_SECONDS = 17.0
"""How long a test-name TAB waits for a missing table, the collect timeout and its kill grace."""

REASON_HISTORY_LENGTH = 20
"""How many stale or failure reasons a record keeps, newest last."""

BUILD_TIMEOUT_ENV_VAR = "OTTO_COMPLETION_BUILD_TIMEOUT"
"""Overrides both first-build deadlines when set to a positive number of seconds."""

UNREADABLE_SIZE = "unreadable"
"""``otto.config.completion_tree.UNREADABLE_SIZE``: a stored triple's size slot for a path
that could not be stat'ed (``[path, None, "unreadable"]``; absent is ``[path, None, None]``)."""

TABLE_PREFIX = "tests-"
"""The id prefix of a project's test-table sub-cache (:func:`table_id`)."""

TUNNELS_KEY = "__dynamic_tunnels__"
"""The ``tunnels`` sub-cache's one payload key: ``otto tunnel list``'s namespace, as before.

``otto.config.completion_cache.DYNAMIC_TUNNELS_KEY``, pinned equal by tests/unit/subcache."""

DOCKER_OBSERVED_KEY = "__docker_observed__"
"""The ``docker_observed`` sub-cache's one payload key: what the docker daemons last said.

``otto.config.completion_cache.DOCKER_OBSERVED_KEY``, pinned equal by tests/unit/subcache."""


class Spec:
    """One sub-cache: its id, the payload keys it holds, its TTL and its check window.

    *window_seconds* is ``None`` for a sub-cache no input check applies to
    (only its TTL ages it). *refreshable* is whether the refresher builds it;
    one that is not is written only by the commands that observe it.
    """

    __slots__ = ("id", "keys", "refreshable", "ttl_seconds", "window_seconds")

    def __init__(
        self,
        id: str,  # noqa: A002 - the sub-cache's id, the name every caller uses
        keys: "tuple[str, ...]",
        ttl_seconds: int,
        window_seconds: "int | None",
        refreshable: bool,
    ) -> None:
        self.id = id
        self.keys = keys
        self.ttl_seconds = ttl_seconds
        self.window_seconds = window_seconds
        self.refreshable = refreshable


SPECS: "tuple[Spec, ...]" = (
    Spec("builtin", ("tree", "builtin_markers"), DAY_TTL_SECONDS, CHECK_WINDOW_SECONDS, True),
    Spec(
        "registered",
        (
            "instructions",
            "commands",
            "grafts",
            "node_candidates",
            "term_backends",
            "transfer_backends",
            "option_candidates",
            "holders_source",
        ),
        DAY_TTL_SECONDS,
        CHECK_WINDOW_SECONDS,
        True,
    ),
    # The host-class views: a host verb's subcommands per class, read only once a TAB
    # types a host id (NamesView.tree), so no other TAB parses them.
    Spec("host_views", ("host_class_views",), DAY_TTL_SECONDS, CHECK_WINDOW_SECONDS, True),
    Spec(
        "projects",
        ("projects", "active_projects", "project_scopes", "owners.active_projects"),
        DAY_TTL_SECONDS,
        CHECK_WINDOW_SECONDS,
        True,
    ),
    Spec(
        "labs_hosts",
        (
            "labs",
            "offered_labs",
            "hosts",
            "hosts_by_lab",
            "host_drops",
            "logins_by_host",
            "links",
            "docker_hosts",
            "docker_default_parent_by_lab",
            "inventory_names",
            "host_classes_by_id",
            "owners.hosts",
            "owners.inventory_names",
        ),
        DAY_TTL_SECONDS,
        CHECK_WINDOW_SECONDS,
        True,
    ),
    Spec(
        "docker_decl",
        (
            "docker_use_cases",
            "docker_images",
            "docker_services_by_use_case",
            "owners.docker_use_cases",
            "owners.docker_images",
            "owners.docker_services_by_use_case",
        ),
        DAY_TTL_SECONDS,
        CHECK_WINDOW_SECONDS,
        True,
    ),
    Spec("holders", ("usernames",), LIVE_TTL_SECONDS, CHECK_WINDOW_SECONDS, True),
    Spec("tunnels", (TUNNELS_KEY,), TUNNELS_TTL_SECONDS, None, False),
    # Each sub-entry is judged against its own TTL (15 min containers, 24 h
    # images); the record's TTL is the longer, a backstop only.
    Spec("docker_observed", (DOCKER_OBSERVED_KEY,), DAY_TTL_SECONDS, None, False),
)
"""Every fixed sub-cache, in build order. A project's test table is not here (:func:`spec_of`).

A payload key is in exactly one sub-cache. ``owners`` is split by the
sub-cache that holds each owned key (``owners.<key>``).
"""

_GATED: "dict[str, str]" = {"holders": "holders_source"}
"""A sub-cache read only when a payload key of another says it has a source (decision 9).

With no reservation backend that completes holders, ``holders`` is never
built, so a reader that asked for it would wait for a file that never comes.
"""


def gate_of(sub_id: str) -> "str | None":
    """Return the payload key that says whether *sub_id* has a source, or ``None`` (always has).

    A gated sub-cache (``_GATED``) is read, and built, only while that key
    (held by another sub-cache) is true.
    """
    return _GATED.get(sub_id)


def gate_open(value: object) -> bool:
    """Report whether a gate key's *value* (:func:`gate_of`) opens its sub-cache: only ``True``.

    THE one test, for a TAB's view (:meth:`NamesView.get`) and ``otto cache
    info`` (:func:`describe`) alike; an absent or unreadable gate is closed.
    """
    return value is True


_BY_ID: "dict[str, Spec]" = {spec.id: spec for spec in SPECS}
_BY_KEY: "dict[str, Spec]" = {key: spec for spec in SPECS for key in spec.keys}


def table_id(root: str) -> str:
    """Return the sub-cache id of the test table of the project at *root*."""
    return TABLE_PREFIX + sha256(root.encode()).hexdigest()[:16]


def is_table(sub_id: str) -> bool:
    """Whether *sub_id* names a test table (:func:`table_id`): THE routing of a table's id."""
    return sub_id.startswith(TABLE_PREFIX)


def spec_of(sub_id: str) -> Spec:
    """Return the :class:`Spec` of sub-cache *sub_id*, a test table's included.

    Raises:
        KeyError: *sub_id* names no sub-cache.
    """
    if is_table(sub_id):
        return Spec(sub_id, (), DAY_TTL_SECONDS, TABLE_CHECK_WINDOW_SECONDS, True)
    return _BY_ID[sub_id]


def spec_for_key(key: str) -> Spec:
    """Return the :class:`Spec` of the sub-cache that holds payload key *key*.

    An owner map is keyed ``owners.<owned key>``.

    Raises:
        KeyError: no sub-cache holds *key*.
    """
    return _BY_KEY[key]


# --- where a workspace's sub-caches live -------------------------------------------------

_NORMALIZE_RE = re.compile(r"[-_.]+")
"""Mirrors ``otto.pre_lab_scope.normalize``, for :func:`workspace_key`'s slug; change both."""

_PATH_LIST_SEP = re.compile(re.escape(os.pathsep))
"""``otto.utils._PATH_LIST_SEP``: path lists split on ``os.pathsep`` only."""


def workspace_key(roots: "list[str]") -> str:
    """Mirror ``otto.config.home.workspace_key`` over raw ``OTTOPATH`` entries.

    The product sorts ``Path`` objects, which compare component-wise
    (``PurePath.__lt__``); a plain string sort orders by raw characters and so
    disagrees whenever a character below ``/`` (0x2F) -- notably ``-`` or ``.``
    -- appears where the shorter path ends a segment (e.g. ``a-b`` sorts before
    ``a/b`` as strings, but as components ``a`` < ``a-b`` puts ``a/b`` first).
    Splitting on ``os.sep`` before sorting reproduces the component-wise order
    without importing ``pathlib``. No roots is the ``no-projects`` key, as there.
    """
    resolved = sorted(
        {os.path.realpath(os.path.expanduser(d)) for d in roots}, key=lambda p: p.split(os.sep)
    )
    digest = sha256("\n".join(resolved).encode()).hexdigest()
    names = "-".join(os.path.basename(p) for p in resolved)
    slug = _NORMALIZE_RE.sub("-", names.lower()) if resolved else "no-projects"
    return f"{digest[:8]}-{slug[:40]}"


def workspace_roots(environ: "Mapping[str, str]") -> "list[str]":
    """Return the project roots ``OTTOPATH`` names in *environ*, as the product spells them.

    Each entry is given its kept spelling and a repeat is collapsed, as the
    product's discovery spells them.
    """
    raw = environ.get("OTTOPATH", "")
    return collapse_path_list([kept_path_spelling(p) for p in _PATH_LIST_SEP.split(raw) if p])


def locate_workspace_dir(environ: "Mapping[str, str]") -> str:
    """Return the workspace home a TAB in *environ* reads: ``<OTTO_HOME>/<workspace_key>``.

    Keyed on :func:`workspace_roots`; with none, the workspace is the
    ``no-projects`` one (:func:`workspace_key`).
    """
    return os.path.join(home_dir(environ), workspace_key(workspace_roots(environ)))


INPUTS_SUFFIX = ".inputs.json"
"""The suffix of a record's inputs sidecar (:func:`inputs_path`); a file so named is no record."""


def inputs_path(schema_dir: str, sub_id: str) -> str:
    """Return the path of the inputs sidecar of sub-cache *sub_id*'s record in *schema_dir*."""
    return os.path.join(schema_dir, f"{sub_id}{INPUTS_SUFFIX}")


def record_ids(schema_dir: str) -> "list[str]":
    """Return the id of every record file in *schema_dir*, sorted; ``[]`` when there is none.

    The one listing of an installation's records directory
    (``otto.home_root.schema_dir``): an inputs sidecar
    (:data:`INPUTS_SUFFIX`) and any other file whose name is no sub-cache's
    (the refresher's state file) are no record.
    """
    try:
        names = os.listdir(schema_dir)
    except OSError:
        return []
    ids = []
    for name in names:
        if not name.endswith(".json") or name.endswith(INPUTS_SUFFIX):
            continue
        sub_id = name[: -len(".json")]
        try:
            spec_of(sub_id)
        except KeyError:
            continue
        ids.append(sub_id)
    return sorted(ids)


FAILED_SUFFIX = ".failed"
"""The suffix of the file a failed build leaves (:func:`failure_path`); a file so named is no
record."""


def failure_path(schema_dir: str, sub_id: str) -> str:
    """Return the path of the file a failed build of *sub_id* leaves in *schema_dir*."""
    return os.path.join(schema_dir, f"{sub_id}{FAILED_SUFFIX}")


def read_failure(schema_dir: str, sub_id: str) -> "dict[str, Any] | None":
    """Return the last failed build of *sub_id* in *schema_dir*: ``{"reason", "at"}``, or ``None``.

    The one reader of the ``.failed`` file ``otto.config.subcache_store.record_failure``
    writes: ``None`` when it is absent, unreadable or malformed. The refresher's
    cooldown (``otto.subcache_refresh.in_cooldown``) and ``otto cache info`` read it.
    """
    try:
        with open(failure_path(schema_dir, sub_id), "rb") as f:
            obj = json.loads(f.read())
    except (OSError, ValueError, RecursionError):
        return None
    if not (
        isinstance(obj, dict) and isinstance(obj.get("reason"), str) and _is_number(obj.get("at"))
    ):
        return None
    return obj


# --- the record --------------------------------------------------------------


class Record:
    """One sub-cache's record file: its payload and what a reader needs to judge it.

    ``generation`` is a token minted by the build that wrote the payload;
    ``built_at`` and ``checked_at`` are the writer's ``time.time()``;
    ``build_seconds`` is how long that build took; ``reason`` and
    ``reason_at`` say why it was last found stale or failed, and ``history``
    holds the last :data:`REASON_HISTORY_LENGTH` of those as
    ``{"text", "at"}``, newest last. ``retry`` marks a build made under
    contained errors. ``otto_version`` is the writer's. The stat triples the
    builder observed are not here: they are the record's inputs sidecar
    (:func:`inputs_json`, :func:`read_inputs`).
    """

    __slots__ = (
        "build_seconds",
        "built_at",
        "checked_at",
        "generation",
        "history",
        "otto_version",
        "payload",
        "reason",
        "reason_at",
        "retry",
        "ttl_seconds",
    )

    def __init__(  # noqa: PLR0913 - one keyword per field of the record file
        self,
        *,
        payload: "dict[str, Any]",
        generation: str,
        built_at: float,
        build_seconds: float,
        ttl_seconds: int,
        checked_at: float,
        reason: "str | None" = None,
        reason_at: "float | None" = None,
        history: "list[dict[str, Any]] | None" = None,
        retry: bool = False,
        otto_version: str = "",
    ) -> None:
        self.payload = payload
        self.generation = generation
        self.built_at = built_at
        self.build_seconds = build_seconds
        self.ttl_seconds = ttl_seconds
        self.checked_at = checked_at
        self.reason = reason
        self.reason_at = reason_at
        self.history = [] if history is None else history
        self.retry = retry
        self.otto_version = otto_version

    def replace(self, **changes: Any) -> "Record":
        """Return a copy of this record with *changes* applied."""
        fields = {name: getattr(self, name) for name in self.__slots__}
        fields.update(changes)
        return Record(**fields)

    def to_json(self) -> "dict[str, Any]":
        """Return the record as the JSON object its file holds, stamped with the schema.

        The schema is :data:`otto.home_root.SCHEMA`.
        """
        obj: dict[str, Any] = {"schema": SCHEMA}
        obj.update((name, getattr(self, name)) for name in self.__slots__)
        return obj


def _is_number(value: object) -> bool:
    """Report whether *value* is a finite int or float, not a bool (``json`` reads ``NaN``)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _optional(value: object, check: Any) -> bool:
    return value is None or check(value)


_TRIPLE_LENGTH = 3
"""A stat triple is ``[path, mtime_ns, size]``."""


def _valid_triples(value: object) -> bool:
    return isinstance(value, list) and all(
        isinstance(t, list) and len(t) == _TRIPLE_LENGTH and isinstance(t[0], str) for t in value
    )


def _valid_history(value: object) -> bool:
    return isinstance(value, list) and all(
        isinstance(e, dict) and isinstance(e.get("text"), str) and _is_number(e.get("at"))
        for e in value
    )


def record_from_json(obj: object) -> "Record | None":
    """Return the :class:`Record` *obj* holds; ``None`` when it is another schema or malformed."""
    if not isinstance(obj, dict) or obj.get("schema") != SCHEMA:
        return None
    ttl = obj.get("ttl_seconds")
    if not (
        isinstance(obj.get("payload"), dict)
        and isinstance(obj.get("generation"), str)
        and _is_number(obj.get("built_at"))
        and _is_number(obj.get("build_seconds"))
        and isinstance(ttl, int)
        and not isinstance(ttl, bool)
        and _is_number(obj.get("checked_at"))
        and _optional(obj.get("reason"), lambda v: isinstance(v, str))
        and _optional(obj.get("reason_at"), _is_number)
        and _valid_history(obj.get("history"))
        and isinstance(obj.get("retry"), bool)
        and isinstance(obj.get("otto_version"), str)
    ):
        return None
    # Each required field was checked above; an absent nullable one (reason, reason_at) is None.
    fields: "dict[str, Any]" = {name: obj.get(name) for name in Record.__slots__}
    return Record(**fields)


def read_record(path: str) -> "Record | None":
    """Read the record at *path* with one open.

    ``None`` when it is absent, unreadable, another schema's or malformed.
    """
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        return None
    try:
        obj = json.loads(raw)
    except (ValueError, RecursionError):  # JSONDecodeError and UnicodeDecodeError are ValueErrors
        return None
    return record_from_json(obj)


def inputs_json(record: Record, inputs: "list[list[Any]]") -> "dict[str, Any]":
    """Return the inputs sidecar of *record*'s build: its stat *inputs*, keyed by its generation."""
    return {"schema": SCHEMA, "generation": record.generation, "inputs": inputs}


def read_inputs(schema_dir: str, sub_id: str, record: Record) -> "list[list[Any]] | None":
    """Return the stat triples *record*'s build observed, from its sidecar; ``None``: unknown.

    Unknown when the sidecar is absent, unreadable, malformed, another
    schema's or another build's (its ``generation`` is not *record*'s): the
    check then rebuilds. The refresher's and ``otto cache info``'s read; a TAB
    never calls it.
    """
    try:
        with open(inputs_path(schema_dir, sub_id), "rb") as f:
            obj = json.loads(f.read())
    except (OSError, ValueError, RecursionError):
        return None
    if (
        not isinstance(obj, dict)
        or obj.get("schema") != SCHEMA
        or obj.get("generation") != record.generation
        or not _valid_triples(obj.get("inputs"))
    ):
        return None
    return obj["inputs"]


def _age(stamp: float, now: float, ttl: int) -> "float | None":
    """Return *stamp*'s age at *now*: 0 when ahead by at most *ttl*, ``None`` when ahead by more."""
    ahead = stamp - now
    if ahead > ttl:
        return None
    return max(0.0, -ahead)


WINDOW_LAPSED = "check window lapsed"
""":func:`due`'s reason for a record whose inputs are only to be checked, not rebuilt.

Named once: the refresher branches on it (a check, not a build)."""


def due(record: Record, spec: Spec, now: float) -> "str | None":
    """Return why *record* is due for the refresher at *now*, or ``None`` when it is not.

    ``"stamped in the future"`` when its ``built_at`` or ``checked_at`` is
    ahead of *now* by more than its TTL (a stamp ahead by less counts as age 0,
    so a host whose clock runs behind serves another host's fresh record for
    at most the skew); ``"expired"`` when it was built more than its TTL ago;
    :data:`WINDOW_LAPSED` when *spec*'s check window has passed since it
    was last checked. A reader never stats an input to decide this.
    """
    ttl = record.ttl_seconds
    built_age = _age(record.built_at, now, ttl)
    checked_age = _age(record.checked_at, now, ttl)
    if built_age is None or checked_age is None:
        return "stamped in the future"
    if built_age > ttl:
        return "expired"
    if spec.window_seconds is not None and checked_age >= spec.window_seconds:
        return WINDOW_LAPSED
    return None


def moved_input(triples: "list[list[Any]]") -> "str | None":
    """Return why one of the stored stat *triples* no longer holds, or ``None`` when all do.

    The refresher's input check, and the one stat-triple comparison on the
    sub-caches: it mirrors ``otto.config.corpus_snapshot.classify``, which
    ``tests/unit/subcache/test_records.py`` drives through the same triples. A
    stat is absent on
    ``ENOENT`` or ``ENOTDIR`` only, and unreadable on any other ``OSError``
    (``ELOOP``, ``EACCES``, ...). A path stored as absent (``[path, None,
    None]``) or unreadable (``[path, None, UNREADABLE_SIZE]``) that is still
    in that class is unchanged; a change of class, or of a real stat's mtime
    or size, is the reason (``"<path> is gone"``, ``"<path> cannot be
    read"``, ``"<path> appeared"``, ``"<path> changed"``).
    """
    for path, mtime_ns, size in triples:
        try:
            st = os.stat(path)
        except (FileNotFoundError, NotADirectoryError):
            if mtime_ns is None and size is None:
                continue
            return f"{path} is gone"
        except OSError:
            if mtime_ns is None and size == UNREADABLE_SIZE:
                continue
            return f"{path} cannot be read"
        if mtime_ns is None:
            return f"{path} appeared"
        if st.st_mtime_ns != mtime_ns or st.st_size != size:
            return f"{path} changed"
    return None


# --- what otto cache info shows ----------------------------------------------------------


class SubcacheStatus:
    """One sub-cache's standing, as ``otto cache info`` shows it (:func:`describe`).

    ``present``: a readable record of this schema is on disk; ``on_disk``: a
    record file is, readable or not. ``ttl_seconds`` is the record's TTL, the
    sub-cache's declared one with no record. ``age`` (since it was built),
    ``checked_ago``, ``reason_ago`` and ``failure_ago`` are seconds before the
    *now* :func:`describe` was given, never negative (a stamp another host's
    clock put ahead counts as 0, and ``due`` says so). ``build_seconds`` is
    how long its last build took; ``reason`` why it was last found stale;
    ``due`` why the refresher would check or rebuild it now (:func:`due`);
    ``inputs`` how many inputs its build tracks (its sidecar,
    :func:`read_inputs`); ``failure`` its last failed build's text. ``None``
    where there is nothing to say. ``built_for_tab`` is whether a TAB that
    reads it has it built (a refreshable sub-cache whose gate, if any, is
    open); ``gate`` is the payload key that gates it (:func:`gate_of`).
    """

    __slots__ = (
        "age",
        "build_seconds",
        "built_for_tab",
        "checked_ago",
        "due",
        "failure",
        "failure_ago",
        "gate",
        "id",
        "inputs",
        "on_disk",
        "present",
        "reason",
        "reason_ago",
        "ttl_seconds",
    )

    def __init__(self, sub_id: str, ttl_seconds: int) -> None:
        self.id = sub_id
        self.present = False
        self.on_disk = False
        self.ttl_seconds = ttl_seconds
        self.age: float | None = None
        self.checked_ago: float | None = None
        self.reason: str | None = None
        self.reason_ago: float | None = None
        self.build_seconds: float | None = None
        self.due: str | None = None
        self.inputs: int | None = None
        self.failure: str | None = None
        self.failure_ago: float | None = None
        self.gate: str | None = gate_of(sub_id)
        self.built_for_tab = spec_of(sub_id).refreshable


def _failed_ids(schema_dir: str) -> "list[str]":
    """Return the id of every sub-cache whose failed build left a file in *schema_dir*."""
    try:
        names = os.listdir(schema_dir)
    except OSError:
        return []
    ids = []
    for name in names:
        if not name.endswith(FAILED_SUFFIX):
            continue
        sub_id = name[: -len(FAILED_SUFFIX)]
        try:
            spec_of(sub_id)
        except KeyError:
            continue
        ids.append(sub_id)
    return ids


def describe(schema_dir: str, now: float) -> "list[SubcacheStatus]":
    """Return the standing of every sub-cache in *schema_dir* at *now*, for ``otto cache info``.

    Every fixed sub-cache (:data:`SPECS`, in build order, present or not),
    then each test table with a record or a failed build, sorted. Read from
    the records, their inputs sidecars (:func:`read_inputs`) and failure files
    (:func:`read_failure`) alone, and judged by :func:`due`: no input is
    ``stat``-ed, so this runs no check of its own.
    """
    on_disk = record_ids(schema_dir)
    tables = sorted({i for i in [*on_disk, *_failed_ids(schema_dir)] if i not in _BY_ID})
    statuses = []
    gates: dict[str, bool] = {}
    for sub_id in [*(spec.id for spec in SPECS), *tables]:
        spec = spec_of(sub_id)
        status = SubcacheStatus(sub_id, spec.ttl_seconds)
        if status.gate is not None:
            if status.gate not in gates:
                holder = read_record(record_path(schema_dir, spec_for_key(status.gate).id))
                value = None if holder is None else holder.payload.get(status.gate)
                gates[status.gate] = gate_open(value)
            status.built_for_tab = status.built_for_tab and gates[status.gate]
        status.on_disk = sub_id in on_disk
        record = read_record(record_path(schema_dir, sub_id)) if status.on_disk else None
        if record is not None:
            status.present = True
            status.ttl_seconds = record.ttl_seconds
            status.age = max(0.0, now - record.built_at)
            status.checked_ago = max(0.0, now - record.checked_at)
            status.build_seconds = record.build_seconds
            status.reason = record.reason
            if record.reason_at is not None:
                status.reason_ago = max(0.0, now - record.reason_at)
            status.due = due(record, spec, now)
            inputs = read_inputs(schema_dir, sub_id, record)
            status.inputs = None if inputs is None else len(inputs)
        failed = read_failure(schema_dir, sub_id)
        if failed is not None:
            status.failure = failed["reason"]
            status.failure_ago = max(0.0, now - failed["at"])
        statuses.append(status)
    return statuses


def seconds_from_env(environ: "Mapping[str, str]", name: str, default: float) -> float:
    """Return the positive number of seconds *environ*'s *name* holds, else *default*.

    Unset, empty, unparseable, zero, negative or NaN all read as *default*.
    Mirrors ``otto.config.completion_cache._host_summary_deadline``'s parse,
    which keeps its own so a host enumeration loads no completion leaf; change
    both or neither: ``tests/unit/subcache/test_records.py``
    (``test_seconds_from_env_reads_a_positive_number_else_the_default``) drives
    both through the same values.
    """
    raw = environ.get(name)
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


# --- the command tree ------------------------------------------------------------------


PARAM_ROW_DEFAULTS: "dict[str, Any]" = {
    "multiple": False,
    "nargs": 1,
    "sep": None,
    "source": {"kind": "none"},
}
"""A parameter row's fields a record leaves out when they hold these values.

A tree node's parameters, and the option-candidate rows, are most of every
TAB's bytes, and nearly every row is a single-valued parameter that completes
nothing: stored in full, these four fields were a third of each tree record.
The one writer (:func:`compact_row`) and every reader (:func:`full_row`) go
through here."""


def compact_row(row: "dict[str, Any]") -> "dict[str, Any]":
    """Return parameter *row* as a record stores it, each :data:`PARAM_ROW_DEFAULTS` value out."""
    return {
        k: v for k, v in row.items() if k not in PARAM_ROW_DEFAULTS or v != PARAM_ROW_DEFAULTS[k]
    }


def full_row(row: "dict[str, Any]") -> "dict[str, Any]":
    """Return a stored parameter *row* with every field :func:`compact_row` left out put back."""
    if all(k in row for k in PARAM_ROW_DEFAULTS):
        return row
    return {**PARAM_ROW_DEFAULTS, "source": dict(PARAM_ROW_DEFAULTS["source"]), **row}


def tree_path_key(path: "tuple[str, ...] | list[str]") -> str:
    """Return the key a command *path* is stored under in ``registered``: its words, space-joined.

    ``""`` is the root. A command name is one shell word, so it holds no space.
    """
    return " ".join(path)


def compose_tree(builtin: "dict[str, Any]", registered: "Mapping[str, Any]") -> "dict[str, Any]":
    """Return the full command tree: ``builtin``'s tree with ``registered``'s parts put back.

    The inverse of ``otto.config.completion_tree.split_tree``: each graft is
    hung under its parent, the parent's children in the order they were
    serialised (a built-in child the stored order does not name, from a newer
    ``builtin``, goes last); each node's ``candidates`` are restored; the
    root's ``host_classes`` are the ``host_class_views``. Only the nodes on a
    path to a change are copied; the rest are *builtin*'s own, so the result
    is read, never mutated.
    """
    grafts = registered.get("grafts") or {}
    candidates = registered.get("node_candidates") or {}
    touched = {""}
    for key in (*grafts, *candidates):
        words = key.split(" ") if key else []
        touched.update(" ".join(words[:end]) for end in range(len(words) + 1))

    def walk(node: "dict[str, Any]", key: str) -> "dict[str, Any]":
        if key not in touched:
            return node
        out = dict(node)
        out.update(candidates.get(key, {}))
        prefix = f"{key} " if key else ""
        children = {
            name: walk(child, prefix + name) for name, child in node.get("commands", {}).items()
        }
        graft = grafts.get(key)
        if graft:
            children.update(graft["nodes"])
            ordered = {name: children[name] for name in graft["order"] if name in children}
            children = {**ordered, **children}
        out["commands"] = children
        return out

    tree = walk(builtin, "")
    tree["host_classes"] = registered.get("host_class_views") or {}
    return tree


# --- the bounded wait ------------------------------------------------------------------


def open_view(workspace_dir: str, environ: "Mapping[str, str]", now: float) -> "NamesView | None":
    """Return a fresh view of *workspace_dir*'s sub-caches; ``None`` when the cache is not read.

    THE open of the sub-caches for a reader, root help and every pass of
    :func:`answer_with_builds` alike: the cache-off gate
    (:func:`otto.home_root.cache_disabled`, a stale sentinel counting as off),
    then the view over the workspace's records directory.
    """
    if cache_disabled(home_dir(environ)) is not False:
        return None
    return NamesView(schema_dir(workspace_dir), now)


def poll(
    predicate: "Callable[[], bool]",
    timeout: float,
    *,
    interval: "float | Callable[[int], float]" = 0.1,
    probe_first: bool = True,
) -> bool:
    """Probe *predicate* until it holds (``True``) or *timeout* seconds pass (``False``).

    Mirrors ``otto.utils.wait_for``, the one poll-until-deadline decision,
    for the completion leaves that may not import :mod:`otto.utils`; change
    both or neither: ``tests/unit/subcache/test_polling.py`` drives both
    through the same inputs. The one difference is the expiry: ``False``
    here where ``wait_for`` raises ``WaitTimeoutError``. A probe before the
    clock is consulted (``probe_first``), a final sleep capped to the
    remaining budget with one last probe at the deadline edge, *interval* as
    a number or a callable of the 0-based sleep index, ``time.monotonic``;
    a NaN *timeout* and a negative or NaN interval raise ``ValueError``.
    """
    if math.isnan(timeout):
        raise ValueError("wait_for timeout must not be NaN")
    deadline = time.monotonic() + timeout
    if probe_first and predicate():
        return True
    sleeps = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        value = interval if isinstance(interval, int | float) else interval(sleeps)
        if not value >= 0:
            raise ValueError(
                f"wait_for interval must be non-negative, got {value!r} (sleep {sleeps})"
            )
        time.sleep(min(value, remaining))
        sleeps += 1
        if predicate():
            return True


# --- what a reader can use --------------------------------------------------------------

ADMISSION_KINDS: "frozenset[str]" = frozenset({"walk", "owner"})
"""A row's or node's ``admission`` kinds: ``otto.pre_lab_scope``'s ``ADMIT_WALK`` and
``ADMIT_OWNER``, pinned equal by ``tests/unit/subcache/test_readable.py``. The leaf
checks every node a TAB reads, and importing the scope module to do it would cost
every TAB its file operations."""

OWNED_PAYLOAD_KEYS: "tuple[str, ...]" = (
    "docker_use_cases",
    "docker_images",
    "docker_services_by_use_case",
    "active_projects",
    "inventory_names",
    "hosts",
)
"""The payload keys whose values projects own, in the order the owner maps are written.

Each one's owner map is the payload key ``owners.<key>``, held by the same
sub-cache (:func:`valid_owners`); a TAB filters these payloads' values by the
run's projects, and no other. ``otto.config.completion_cache.PAYLOAD_OWNERS``
holds each one's attributed enumeration, pinned to this tuple by a test.
"""

NESTED_OWNER_KEYS: "frozenset[str]" = frozenset({"docker_services_by_use_case"})
"""The :data:`OWNED_PAYLOAD_KEYS` whose owner map is nested one level (by use-case)."""


def _is_list(obj: object) -> bool:
    return isinstance(obj, list)


def _is_dict(obj: object) -> bool:
    return isinstance(obj, dict)


def _is_bool(obj: object) -> bool:
    return isinstance(obj, bool)


def _is_name_list(obj: object) -> bool:
    return isinstance(obj, list) and all(x is None or isinstance(x, str) for x in obj)


def _compiles(pattern: str) -> bool:
    try:
        re.compile(pattern)
    except re.error:
        return False
    return True


def valid_str_list(obj: object) -> "TypeGuard[list[str]]":
    """Report whether *obj* is a list of str, element by element: THE check of a name list.

    A lab or marker list, a scope record's patterns and requires, a test
    table's strings, the live collect child's printed names.
    """
    return isinstance(obj, list) and all(isinstance(x, str) for x in obj)


def valid_records(obj: object) -> bool:
    """Report whether *obj* is a list of usable scope records (every pattern compiles).

    Each a dict with a str ``name`` and ``root``, ``lab_patterns`` ``None`` or
    a list of compiling patterns, and ``requires`` a list of str
    (``otto.pre_lab_scope.ScopeRecord``).
    """
    if not isinstance(obj, list):
        return False
    for record in obj:
        if not isinstance(record, dict):
            return False
        if not isinstance(record.get("name"), str) or not isinstance(record.get("root"), str):
            return False
        patterns = record.get("lab_patterns", ...)
        if patterns is not None and not (
            valid_str_list(patterns) and all(map(_compiles, patterns))
        ):
            return False
        if not valid_str_list(record.get("requires")):
            return False
    return True


def valid_owner_map(obj: object, *, nested: bool = False) -> bool:
    """Report whether *obj* maps names to owner lists, one level deeper when *nested*."""
    if not isinstance(obj, dict):
        return False
    for value in obj.values():
        if nested:
            if not isinstance(value, dict) or not all(_is_name_list(v) for v in value.values()):
                return False
        elif not _is_name_list(value):
            return False
    return True


def valid_owner_map_of(key: str, obj: object) -> bool:
    """Report whether *obj* is a usable owner map of owned payload key *key*.

    :func:`valid_owner_map`, nested for a :data:`NESTED_OWNER_KEYS` key.
    """
    return valid_owner_map(obj, nested=key in NESTED_OWNER_KEYS)


def valid_owners(obj: object) -> "TypeGuard[dict[str, Any]]":
    """Report whether *obj* is a usable whole ``owners`` value: an owner map for every owned key.

    Exactly the :data:`OWNED_PAYLOAD_KEYS`, none missing and none other, each
    passing :func:`valid_owner_map_of`. A map missing a key is refused, not
    read as owning nothing there: its readers could not tell an unowned value
    from an unrecorded one.
    """
    if not isinstance(obj, dict) or set(obj) != set(OWNED_PAYLOAD_KEYS):
        return False
    return all(valid_owner_map_of(key, obj[key]) for key in obj)


def valid_entry_scope(obj: "Mapping[str, object]") -> bool:
    """Report whether a row's or node's optional scope fields are usable.

    ``admission`` is one of :data:`ADMISSION_KINDS`, ``owners`` a list of
    str/``None``, and ``scoped`` a bool.
    """
    if "admission" in obj and not (
        isinstance(obj["admission"], str) and obj["admission"] in ADMISSION_KINDS
    ):
        return False
    if "owners" in obj and not _is_name_list(obj["owners"]):
        return False
    return not ("scoped" in obj and not isinstance(obj["scoped"], bool))


def valid_entry_rows(obj: object) -> bool:
    """Report whether *obj* is a list of rows, children included, with usable scope fields.

    Each row is a dict passing :func:`valid_entry_scope`; a row's ``commands``,
    when present, is a list of rows by the same rule. Instruction rows and
    command rows both.
    """
    if not isinstance(obj, list):
        return False
    for row in obj:
        if not isinstance(row, dict) or not valid_entry_scope(row):
            return False
        if "commands" in row and not valid_entry_rows(row["commands"]):
            return False
    return True


def valid_tree_node(obj: object) -> bool:
    """Report whether *obj* is a tree node whose scope fields, its children's too, are usable.

    The tree's own shape is the shim's to judge (it hands over on a missing
    key); this reads the scope fields (:func:`valid_entry_scope`), recursively
    through ``commands`` and the root's ``host_classes`` views.
    """
    if not isinstance(obj, dict) or not valid_entry_scope(obj):
        return False
    children = obj.get("commands", {})
    views = obj.get("host_classes", {})
    if not isinstance(children, dict) or not _valid_host_class_views(views):
        return False
    return all(valid_tree_node(child) for child in children.values())


def _valid_host_class_views(obj: object) -> bool:
    """Report whether *obj* maps each host class to its verbs, each a usable node."""
    if not isinstance(obj, dict):
        return False
    for view in obj.values():
        if not isinstance(view, dict) or not all(map(valid_tree_node, view.values())):
            return False
    return True


def _valid_grafts(obj: object) -> bool:
    """Report whether *obj* maps each parent's path to its ``order`` list and usable ``nodes``."""
    if not isinstance(obj, dict):
        return False
    for graft in obj.values():
        if not isinstance(graft, dict) or not isinstance(graft.get("order"), list):
            return False
        nodes = graft.get("nodes")
        if not isinstance(nodes, dict) or not all(map(valid_tree_node, nodes.values())):
            return False
    return True


def _valid_node_candidates(obj: object) -> bool:
    """Report whether *obj* maps each node's path to its candidate fields, and nothing else.

    ``candidates`` a list of indexes, ``candidates_at`` an int: merged into the
    node by :func:`compose_tree`, so nothing else may be there.
    """
    if not isinstance(obj, dict):
        return False
    for fields in obj.values():
        if not isinstance(fields, dict) or not set(fields) <= {"candidates", "candidates_at"}:
            return False
        indexes = fields.get("candidates", [])
        if not isinstance(indexes, list) or not all(type(i) is int for i in indexes):
            return False
        if "candidates_at" in fields and type(fields["candidates_at"]) is not int:
            return False
    return True


def _valid_option_candidates(obj: object) -> bool:
    """Report whether *obj* holds rows (a dict) and uses (dicts, each ``project`` a str or None)."""
    if not isinstance(obj, dict):
        return False
    uses = obj.get("uses", [])
    if not isinstance(obj.get("rows", {}), dict) or not isinstance(uses, list):
        return False
    return all(
        isinstance(use, dict) and (use.get("project") is None or isinstance(use["project"], str))
        for use in uses
    )


PAYLOAD_CHECKS: "dict[str, Callable[[object], bool]]" = {
    # builtin
    "tree": valid_tree_node,
    "builtin_markers": valid_str_list,
    # registered
    "instructions": valid_entry_rows,
    "commands": valid_entry_rows,
    "grafts": _valid_grafts,
    "node_candidates": _valid_node_candidates,
    "term_backends": _is_list,
    "transfer_backends": _is_list,
    "option_candidates": _valid_option_candidates,
    "holders_source": _is_bool,
    # host_views
    "host_class_views": _valid_host_class_views,
    # projects
    "projects": _is_list,
    "active_projects": _is_list,
    "project_scopes": valid_records,
    # labs_hosts
    "labs": valid_str_list,
    "offered_labs": valid_str_list,
    "hosts": _is_list,
    "hosts_by_lab": _is_dict,
    "host_drops": _is_list,
    "logins_by_host": _is_dict,
    "links": _is_list,
    "docker_hosts": _is_list,
    "docker_default_parent_by_lab": _is_dict,
    "inventory_names": _is_list,
    "host_classes_by_id": _is_dict,
    # docker_decl
    "docker_use_cases": _is_list,
    "docker_images": _is_list,
    "docker_services_by_use_case": _is_dict,
    # holders
    "usernames": _is_list,
    # a whole ``owners`` value, as a payload a caller assembled holds it
    "owners": valid_owners,
    **{
        f"owners.{key}": (lambda obj, key=key: valid_owner_map_of(key, obj))
        for key in OWNED_PAYLOAD_KEYS
    },
}
"""THE readability check of every payload key a refreshable sub-cache holds, one each.

Every reader asks it through :func:`key_readable`: :class:`NamesView` as it
reads a key (so the shim's walk and click's completers only ever see values
that pass, and a refused one marks exactly the record that holds it), and
the refresher through :func:`unreadable_key`. ``tests/unit/subcache/test_readable.py``
pins that every key of every refreshable :data:`SPECS` entry is here.
"""


def key_readable(key: str, value: object) -> bool:
    """Report whether payload *key*'s stored *value* is one this otto can use.

    A key with no entry in :data:`PAYLOAD_CHECKS` (a sub-cache no refresher
    builds) is taken as it is.
    """
    check = PAYLOAD_CHECKS.get(key)
    return check is None or check(value)


def _owner_map_missing(key: str, payload: "Mapping[str, Any]") -> bool:
    """Whether *payload* holds owned key *key*'s values but not its ``owners.<key>`` map."""
    return key in OWNED_PAYLOAD_KEYS and key in payload and f"owners.{key}" not in payload


def unreadable_key(payload: "Mapping[str, Any]", sub_id: "str | None" = None) -> "str | None":
    """Return the first key of a record's *payload* a reader would refuse; ``None`` when none.

    A value :func:`key_readable` refuses, or an owned key's values without
    their owner map (``owners.<key>``, named); with *sub_id*, a refreshable
    sub-cache's, also a key its spec holds that the payload lacks (every
    key of :data:`SPECS` is required: a reader refuses a record missing one,
    :meth:`NamesView.get`). The refresher's judgement of a record that
    parses (``otto.config.refresher.check_and_build`` rebuilds it, and
    refuses to publish a build that has one): the same checks a reader
    makes, so a record a reader refused is one the refresher rebuilds.
    """
    if sub_id is not None:
        try:
            spec = spec_of(sub_id)
        except KeyError:
            spec = None
        if spec is not None and spec.refreshable:
            for key in spec.keys:
                if key not in payload:
                    return key
    for key, value in payload.items():
        if not key_readable(key, value):
            return key
    for key in OWNED_PAYLOAD_KEYS:
        if _owner_map_missing(key, payload):
            return f"owners.{key}"
    return None


# --- the reader ----------------------------------------------------------------------------


class _Owners:
    """``owners`` as a reader sees it: one owner map per owned key, each from its own sub-cache.

    ``owners[key]`` opens only the sub-cache that holds ``owners.<key>``.
    """

    __slots__ = ("_view",)

    def __init__(self, view: "NamesView") -> None:
        self._view = view

    def get(self, key: str, default: Any = None) -> Any:
        return self._view.get(f"owners.{key}", default)

    def __getitem__(self, key: str) -> Any:
        return self._view[f"owners.{key}"]

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and f"owners.{key}" in self._view


_ABSENT = object()


class NamesView:
    """The completion payload a reader sees: each key read from its sub-cache's record, lazily.

    A key's record is opened the first time a key it holds is read, and once
    (:func:`spec_for_key`); nothing else is opened, and nothing it tracks is
    stat'ed. A record is served whatever its age: one the refresher should
    look at is noted in :attr:`due` (id to reason, :func:`due`), and one that
    is absent or unreadable in :attr:`missing`, both for the caller to act on
    after its answer. :attr:`opened` lists the ids read, in order. A key
    nobody holds, or whose record is absent, reads as the default. Sub-caches
    no refresher builds (``tunnels``, ``docker_observed``) are never due or
    missing: absent, they answer nothing.
    """

    __slots__ = ("_records", "due", "missing", "now", "opened", "schema_dir")

    def __init__(self, schema_dir: str, now: float) -> None:
        self.schema_dir = schema_dir
        self.now = now
        self.opened: list[str] = []
        self.due: dict[str, str] = {}
        self.missing: list[str] = []
        self._records: dict[str, Record | None] = {}

    def record(self, sub_id: str) -> "Record | None":
        """Return sub-cache *sub_id*'s record, read once; ``None`` when absent or unreadable."""
        if sub_id in self._records:
            return self._records[sub_id]
        spec = spec_of(sub_id)
        self.opened.append(sub_id)
        found = read_record(record_path(self.schema_dir, sub_id))
        self._records[sub_id] = found
        if spec.refreshable:
            if found is None:
                self.missing.append(sub_id)
            else:
                reason = due(found, spec, self.now)
                if reason is not None:
                    self.due[sub_id] = reason
        return found

    def carry(self, previous: "NamesView") -> None:
        """Serve every record *previous* read and kept from it, unread: one TAB's later pass.

        A record a pass read is the one the answer is built from, so the next
        pass of the same TAB (:func:`answer_with_builds`) reads only what was
        missing or refused then. Its due reason comes with it.
        """
        for sub_id, found in previous._records.items():  # noqa: SLF001 - one class
            if found is not None and sub_id not in self._records:
                self._records[sub_id] = found
                if sub_id in previous.due:
                    self.due[sub_id] = previous.due[sub_id]

    def mark_missing(self, sub_id: str) -> None:
        """Treat *sub_id*'s record as absent: it vouches for nothing (a table's ``env`` moved)."""
        self._records[sub_id] = None
        self.due.pop(sub_id, None)
        if sub_id not in self.missing:
            self.missing.append(sub_id)

    def mark_unreadable(self, key: str) -> None:
        """Treat the record holding payload *key* as absent: this otto cannot use its value.

        THE one reaction of every reader to a value its check refuses, the
        shim's (``otto._shim_complete.probe_from``) and click's
        (``otto.cli.completers``) alike: the record is missing, so the bounded
        build and the queue apply as they do to an absent one, and the
        refresher, which refuses the same values (:func:`unreadable_key`),
        rebuilds it. A view refuses a value it reads itself (:data:`PAYLOAD_CHECKS`);
        this is for a payload checked elsewhere. Owner
        maps are keyed ``owners.<owned key>``; a key no sub-cache holds is
        ignored.
        """
        try:
            spec = spec_for_key(key)
        except KeyError:
            return
        self.mark_missing(spec.id)

    def _value(self, key: str) -> Any:
        try:
            spec = spec_for_key(key)
        except KeyError:
            return _ABSENT
        gate = gate_of(spec.id)
        if gate is not None and not gate_open(self.get(gate)):
            return _ABSENT
        found = self.record(spec.id)
        if found is None:
            return _ABSENT
        value = found.payload.get(key, _ABSENT)
        # A refreshable record lacks none of its keys (unreadable_key, the refresher's
        # judgement of it): one missing is refused, as an unusable value is.
        refused = spec.refreshable if value is _ABSENT else not key_readable(key, value)
        if refused:
            # Unreadable by this otto: the record vouches for nothing, as an absent one.
            self.mark_missing(spec.id)
            return _ABSENT
        return value

    def get(self, key: str, default: Any = None) -> Any:
        """Return payload *key*'s value, else *default*; ``owners`` is a per-key view."""
        if key == "owners":
            return _Owners(self)
        value = self._value(key)
        return default if value is _ABSENT else value

    def __getitem__(self, key: str) -> Any:
        value = self.get(key, _ABSENT)
        if value is _ABSENT:
            raise KeyError(key)
        return value

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and self.get(key, _ABSENT) is not _ABSENT

    def table(self, root: str) -> "Record | None":
        """Return the test-table record of the project at *root* (:func:`table_id`)."""
        return self.record(table_id(root))

    def tree(self) -> "dict[str, Any] | None":
        """Return the full command tree (:func:`compose_tree`); ``None`` while ``builtin`` is gone.

        With ``registered`` absent it is otto's own tree alone: no project
        command and no host verb, which is what a reader can answer then. The
        root's ``host_classes`` read the ``host_views`` sub-cache on their
        first lookup, which only a TAB that typed a host id makes.
        """
        builtin = self.get("tree")
        # Read before the verdict, so a TAB that finds both missing builds both at once;
        # each part through the check every key's read passes.
        parts = {key: self.get(key) for key in ("grafts", "node_candidates")}
        if not isinstance(builtin, dict):
            return None
        tree = compose_tree(builtin, {key: value for key, value in parts.items() if value})
        tree["host_classes"] = _HostViews(self)  # compose_tree copied the root: ours to set
        return tree


class _HostViews:
    """The root's ``host_classes`` of a :meth:`NamesView.tree`: ``host_views`` read on first use."""

    __slots__ = ("_names",)

    def __init__(self, names: NamesView) -> None:
        self._names = names

    def get(self, host_class: Any, default: Any = None) -> Any:
        if host_class is None:
            return default  # a host id with no known class: the union menu, no view read
        views = self._names.get("host_class_views")
        return views.get(host_class, default) if isinstance(views, dict) else default


class Answer:
    """What :func:`answer_with_builds` computed: the items, and the view the last pass read."""

    __slots__ = ("items", "view")

    def __init__(self, items: "list[str]", view: NamesView) -> None:
        self.items = items
        self.view = view


def answer_with_builds(
    compute: "Callable[[NamesView], list[str]]",
    workspace_dir: str,
    environ: "Mapping[str, str]",
    now: float,
    *,
    await_build: "Callable[..., bool]",
    deadline_at: float,
    table_deadline_at: "float | None" = None,
    prefetch: "Callable[[NamesView], Iterable[str]]" = lambda _view: (),
    carry: "NamesView | None" = None,
) -> "Answer | None":
    """Answer through *compute* from the sub-caches, building the missing ones within a deadline.

    ``None`` when the cache is not to be read: switched off, or its switch-off
    sentinel found stale (:func:`otto.home_root.cache_disabled`), before the
    first pass or after a build the refresher found the setting off for; the
    caller answers live. Otherwise a pass computes the answer from a fresh
    :class:`NamesView`, which serves every record an earlier pass read
    without reading it again (:meth:`NamesView.carry`), so each record is
    read once per TAB however many passes the build takes; when it found
    sub-caches missing that no earlier pass
    asked for, *await_build* (``otto.subcache_refresh.await_build``, which
    imports this module, so the caller hands it in) has the refresher build
    them, and the answer is computed again once a pass of *compute* would
    accept them (its own "missing", so a record that exists but vouches for
    nothing is waited for too) or the deadline passes. Passes stop when
    nothing new is missing; the last pass's answer is returned, built from
    whatever was present; past the deadline each wait returns at once.

    ONE TAB STARTS ONE REFRESHER AT MOST, so a cold TAB costs one bootstrap:
    the first start is handed every id *prefetch* returns for the pass's view
    whose record is absent besides what the pass found missing (what a later
    pass would find missing), and what the view served due (what the queue
    after the answer would start a refresher for), and a later pass only
    requests what it finds, into the running
    refresher, and waits on the same readiness pipe (``otto.subcache_refresh``),
    never polling. *deadline_at* is a ``time.monotonic()`` instant;
    *table_deadline_at* replaces it for a pass that waits on a test table, or
    whose *prefetch* names one: a TAB that reads tables waits on that deadline
    for the records that name their roots too (default: *deadline_at*).
    *prefetch* is asked on every pass that found something missing, never on
    one that found nothing. *carry* is a view an earlier reader of the same
    TAB read (the shim's, before it handed over): its records are served to
    the first pass too.
    """
    directory = schema_dir(workspace_dir)
    asked: set[str] = set()
    started = False
    previous = carry
    while True:
        # Every pass opens through the gate: a build may have found the setting
        # off (the refresher writes the sentinel when a bootstrap resolves it),
        # and then nothing was built and the caller answers live. A record an
        # earlier pass read is served again unread (NamesView.carry).
        view = open_view(workspace_dir, environ, now)
        if view is None:
            return None
        if previous is not None:
            view.carry(previous)
        previous = view
        items = compute(view)
        wanted = [i for i in view.missing if i not in asked]
        if not wanted:
            return Answer(items, view)
        # The prefetch's walk is the one decision of whether this TAB reads test
        # tables: when it does, every wait is a table's, the records that name
        # their roots included (a slow bootstrap outlasts the fixed deadline).
        ahead = list(prefetch(view))
        until = deadline_at
        if table_deadline_at is not None and any(is_table(i) for i in (*wanted, *ahead)):
            until = max(until, table_deadline_at)
        # Past *until*, await_build still starts or requests the build (it finishes
        # behind this TAB) and returns at once; *asked* only grows, so the passes end.
        asked.update(wanted)
        build = list(wanted)
        if not started:
            build += [
                i for i in ahead if i not in asked and not os.path.exists(record_path(directory, i))
            ]
            # What the view served past its window or TTL goes to the same refresher: the
            # queue after the answer then finds it refreshed and starts no second one.
            build += [i for i in view.due if i not in build]

        def accepted(needed: "list[str]", view: NamesView = view) -> bool:
            probe = NamesView(directory, now)
            probe.carry(view)
            compute(probe)
            return not any(i in probe.missing for i in needed)

        started = (
            await_build(
                workspace_dir,
                build,
                environ,
                until,
                wait_for=wanted,
                ready=accepted,
                spawn=not started,
            )
            or started
        )
