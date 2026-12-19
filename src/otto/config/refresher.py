"""The completion refresher: the detached process that checks and builds the sub-caches.

Started by a TAB (:func:`otto.subcache_refresh.queue`,
:func:`otto.subcache_refresh.await_build`) under the workspace lock it
claimed, as the venv's ``otto`` with :data:`otto.subcache_refresh.REFRESH_ENV_VAR`
set; ``otto.cli.main.entry`` runs :func:`refresher_main`. It lowers its own
priority, confirms the lock is still the generation it was handed, and drains:
the ids it was started for, then every request of its own schema, ids with no
record first. Each id is checked and, when due, built (:func:`check_and_build`)
under :data:`otto.subcache_refresh.BUILD_TIMEOUT_SECONDS`, its finish reported
on the readiness pipe when a waiting TAB gave one, best effort. It releases
the lock only when no request is left, and records what it did in
:data:`otto.subcache_refresh.STATE_FILENAME`.

It bootstraps at most once, and only when a sub-cache that needs the projects
(:func:`bootstrap_built`: the fixed ones of :data:`BOOTSTRAP_BUILT` and every
test table) is built: :class:`BuildContext` loads on the first
read. A request for such a sub-cache whose inputs moved after that bootstrap
began is deferred to a successor, which bootstraps after the move.
"""

import contextlib
import itertools
import json
import os
import time
import types
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, TypeVar

from .. import subcache_refresh as sr
from ..errors import RefreshTimeout
from ..home_root import store_name
from ..subcache import (
    TABLE_PREFIX,
    WINDOW_LAPSED,
    Record,
    due,
    is_table,
    moved_input,
    read_inputs,
    read_record,
    record_path,
    schema_dir,
    spec_of,
    unreadable_key,
)
from ..utils import file_clock_ns
from . import completion_cache
from . import subcache_store as store
from .completion_cache import _atomic_write_json
from .completion_tree import stat_triple

# The builders and checks are declared once, in otto.config.subcache_builders (which
# reads this module's types lazily); BUILDERS and CHECKS are its tables, the same dicts.
from .subcache_builders import BUILDERS as BUILDERS  # noqa: PLC0414 - re-exported: the drain's tables
from .subcache_builders import CHECKS as CHECKS  # noqa: PLC0414
from .subcache_builders import FRESH_CHECKS as FRESH_CHECKS  # noqa: PLC0414
from .subcache_builders import build_table_by_id, known_inputs

if TYPE_CHECKING:
    from ..declared import BootstrapResult
    from .cache_sections import CliCollectors
    from .project import Project
    from .scope import BootstrapError

BOOTSTRAP_BUILT = frozenset(
    {"registered", "host_views", "projects", "labs_hosts", "docker_decl", "holders"}
)
"""The fixed sub-caches built from the bootstrapped projects; ``builtin`` is built without them.

Every test table is built from them too (:func:`bootstrap_built`): its
collection needs each project's ``libs`` on the path, as a run's does. A
bootstrap that times out or fails ends each of these and every test table
for this refresher (recorded failed, with its cooldown); ``builtin`` goes on.
"""


def bootstrap_built(sub_id: str) -> bool:
    """Whether sub-cache *sub_id* is built from the bootstrapped projects: the one rule.

    :data:`BOOTSTRAP_BUILT`, or any test table. A failed bootstrap fails such
    a build, and one made under the bootstrap's contained errors is written
    with ``retry``. Only the fixed ones are deferred when an input moved
    after the bootstrap began: the bootstrap reads their inputs, while a
    table's (its pytest configs) are read by its collection, which runs
    after the bootstrap and sees the edit.
    """
    return sub_id in BOOTSTRAP_BUILT or is_table(sub_id)


class _BootstrapFailedError(Exception):
    """This refresher's one bootstrap already failed; its reason is the message."""


def _loaded_already() -> "BootstrapResult":
    raise AssertionError("a ready BuildContext never bootstraps")


class BuildContext:
    """What a builder reads: the bootstrapped projects, their contained errors and the CLI's walks.

    The bootstrap runs on the first read of :attr:`projects`, :attr:`errors`
    or :attr:`cli`, at most once: a bootstrap that failed (or timed out)
    makes every later read raise again, with the same reason. Just before it,
    the stat triples of every input known in advance are taken into
    :attr:`observed` (immutable), so a build records what was true before
    the bootstrap, never a stat taken after an edit it did not load. The
    observation begins when the context is made (:attr:`bootstrap_started_ns`),
    at the refresher's start: an input modified since then is stored as
    unknown, however early in the run discovery read it.
    """

    def __init__(
        self,
        load: "Callable[[], BootstrapResult]",
        collectors: "Callable[[list[Project]], CliCollectors]",
        known_inputs: "Callable[[], Iterable[str]]" = tuple,
    ) -> None:
        self._load = load
        self._collectors = collectors
        self._known_inputs = known_inputs
        self._loaded: tuple[list[Project], list[BootstrapError], CliCollectors] | None = None
        self._failure: str | None = None
        self.bootstrap_started_ns = 0
        """When the bootstrap's observation began, on the file times' clock
        (``utils.file_clock_ns``); else 0. That is when this context was made, at the
        refresher's start: before any check or build could run discovery, which is
        memoized for the run, so an edit after it is never taken as loaded."""
        self._began_ns = file_clock_ns()
        self.observed: Mapping[str, list[Any]] = types.MappingProxyType({})
        """The pre-bootstrap stat triples ``[path, mtime_ns, size]``, by path."""
        self.memo: dict[str, Any] = {}
        """What one build computes for another in this run (the bootstrapped tree's split)."""

    @classmethod
    def ready(
        cls,
        projects: "list[Project]",
        errors: "list[BootstrapError]",
        cli: "CliCollectors",
        *,
        observed: "Mapping[str, list[Any]] | None" = None,
        bootstrap_started_ns: int = 0,
    ) -> "BuildContext":
        """Return a context already bootstrapped, with *projects*, *errors* and *cli* in hand."""
        ctx = cls(_loaded_already, lambda _projects: cli)
        ctx._loaded = (projects, errors, cli)
        ctx.observed = types.MappingProxyType(dict(observed or {}))
        ctx.bootstrap_started_ns = bootstrap_started_ns
        return ctx

    @property
    def bootstrapped(self) -> bool:
        """Whether the bootstrap has run and succeeded."""
        return self._loaded is not None

    def _bootstrap(self) -> "tuple[list[Project], list[BootstrapError], CliCollectors]":
        if self._loaded is not None:
            return self._loaded
        if self._failure is not None:
            raise _BootstrapFailedError(self._failure)
        self.bootstrap_started_ns = self._began_ns
        observed = {}
        for path in self._known_inputs():
            triple = stat_triple(Path(path))
            # Modified since the run began: discovery may have read it before the edit.
            observed[path] = (
                [path, None, None] if _modified_since_bootstrap(self, triple) else triple
            )
        self.observed = types.MappingProxyType(observed)
        try:
            result = self._load()
            self._loaded = (result.projects, result.errors, self._collectors(result.projects))
        except RefreshTimeout:
            self._failure = "timed out"
            raise
        except Exception as exc:
            self._failure = f"{type(exc).__name__}: {exc}"
            raise
        return self._loaded

    def own_cli(self) -> "CliCollectors":
        """Return the CLI's walks without bootstrapping: over no project before the bootstrap.

        What a builder that needs only otto's own app reads (``builtin``):
        before the bootstrap the app holds otto's commands alone; after it,
        the bootstrapped walks are returned and the builder splits off what
        the bootstrap added.
        """
        if self._loaded is not None:
            return self._loaded[2]
        return self._collectors([])

    @property
    def projects(self) -> "list[Project]":
        """The bootstrapped projects."""
        return self._bootstrap()[0]

    @property
    def errors(self) -> "list[BootstrapError]":
        """The bootstrap's contained errors (a broken init module, an unparsable settings file)."""
        return self._bootstrap()[1]

    @property
    def cli(self) -> "CliCollectors":
        """The CLI's walks of its own command tree, over the bootstrapped app."""
        return self._bootstrap()[2]


class Built(NamedTuple):
    """One builder's result: the payload and what it was built from."""

    payload: "dict[str, Any]"
    inputs: "list[list[Any]]"
    """The stat triples observed for its inputs (:func:`observe`), never paths."""
    ttl_seconds: "int | None" = None
    """``None``: its sub-cache's own (``otto.subcache.Spec.ttl_seconds``); a builder sets
    one only when the data says otherwise (``labs_hosts``' live TTL)."""
    reason: "str | None" = None
    """Why the build is not clean (contained errors), stored as the record's reason."""
    retry: bool = False
    """Built under contained errors: checked again at its next window, on the live TTL."""

    def ttl_for(self, sub_id: str) -> int:
        """Return the TTL a record of *sub_id* is written with: its own, else the spec's."""
        return spec_of(sub_id).ttl_seconds if self.ttl_seconds is None else self.ttl_seconds


Check = Callable[[BuildContext, Record, "list[list[Any]]"], "str | None"]
"""A sub-cache's check: why *record* is stale (a moved input), or ``None`` when it holds.

Handed the stat triples of the record's build, read from its sidecar
(:func:`otto.subcache.read_inputs`)."""

Builder = Callable[[BuildContext], "Built | None"]
"""A sub-cache's builder; ``None`` when there is nothing to write (no record is made)."""


def _modified_since_bootstrap(ctx: BuildContext, triple: "list[Any]") -> bool:
    """Whether *triple*, a stat taken now, was last modified after *ctx*'s bootstrap began."""
    return triple[1] is not None and triple[1] >= ctx.bootstrap_started_ns


def observe(ctx: BuildContext, paths: "Iterable[Path]") -> "list[list[Any]]":
    """Return each of *paths*' stat triple: the one observed before the bootstrap, else now.

    A path not observed before the bootstrap whose file was modified after it
    began is stored as unknown (``[path, None, None]``, decision 11): the
    bootstrap may have loaded it before the edit or after, so the next check
    finds it moved (``"<path> appeared"``) and rebuilds. A context that holds
    no bootstrap start (``bootstrap_started_ns`` 0: nothing bootstrapped yet,
    or a command's own context) stores every stat as taken.
    """
    triples = []
    for path in paths:
        seen = ctx.observed.get(str(path))
        if seen is not None:
            triples.append(list(seen))
            continue
        now = stat_triple(path)
        if ctx.bootstrap_started_ns and _modified_since_bootstrap(ctx, now):
            now = [str(path), None, None]
        triples.append(now)
    return triples


_T = TypeVar("_T")


def _stored_inputs_check(
    _ctx: BuildContext, _record: Record, inputs: "list[list[Any]]"
) -> "str | None":
    return moved_input(inputs)


TableBuilder = Callable[[BuildContext, str], "Built | None"]
"""A test table's builder: it is handed the table's sub-cache id, which names its project."""


def _lookup(table: "Mapping[str, _T]", sub_id: str) -> "_T | None":
    """Return *sub_id*'s entry in *table*: its own, else a test table's (keyed ``TABLE_PREFIX``)."""
    if sub_id in table:
        return table[sub_id]
    return table.get(TABLE_PREFIX) if is_table(sub_id) else None


def _builder_for(
    builders: "Mapping[str, Builder]", sub_id: str, table_builder: TableBuilder
) -> "Builder | None":
    """Return *sub_id*'s builder: its own, else a test table's, handed the id (:func:`_lookup`)."""
    return _lookup({**builders, TABLE_PREFIX: lambda ctx: table_builder(ctx, sub_id)}, sub_id)


def _moved_since_bootstrap(ctx: BuildContext, inputs: "list[list[Any]]") -> bool:
    """Whether one of a record's *inputs* moved after *ctx*'s bootstrap began (decision 11)."""
    for path, *_ in inputs:
        now = stat_triple(Path(path))
        seen = ctx.observed.get(path)
        if seen is not None:
            if now != list(seen):
                return True
        elif _modified_since_bootstrap(ctx, now):
            return True
    return False


def failure_text(exc: BaseException) -> str:
    """Return how a failed build is recorded: timed out, the bootstrap's reason, or the error."""
    if isinstance(exc, RefreshTimeout):
        return "timed out"
    if isinstance(exc, _BootstrapFailedError):
        return str(exc)
    return f"{type(exc).__name__}: {exc}"


def check_and_build(
    directory: Path,
    sub_id: str,
    ctx: BuildContext,
    now: float,
    *,
    builders: "Mapping[str, Builder]" = BUILDERS,
    checks: "Mapping[str, Check]" = CHECKS,
    fresh_checks: "Mapping[str, Check]" = FRESH_CHECKS,
    table_builder: TableBuilder = build_table_by_id,
    still_owner: "Callable[[], bool] | None" = None,
) -> str:
    """Check sub-cache *sub_id* in the schema *directory* and build it when due; the outcome.

    No record, one a reader refuses (:func:`otto.subcache.unreadable_key`)
    or one past its TTL: built, and a build a reader would refuse fails rather
    than publish. A lapsed check window: its check
    (:data:`CHECKS`; by default whether a stored input moved) decides, and a
    record that holds is marked checked. A record inside its window is left
    alone, unless its *fresh_checks* entry (:data:`FRESH_CHECKS`) finds it
    vouches for nothing here (a test table another venv wrote): it is rebuilt.
    A check reads the record's inputs sidecar; one that is missing, unreadable
    or another build's is ``"inputs unknown"``, and the record is rebuilt.
    A bootstrap-built sub-cache whose input moved after *ctx*'s
    bootstrap began is not built from it (``"deferred"``). A build that
    raises (its timeout included) keeps the old record, notes the failure in
    it and starts the cooldown. A build made under contained bootstrap errors
    is written with ``retry`` and those errors as its reason, on the live TTL.
    *still_owner* is checked before each write (the refresher's lock). A
    test table with no builder of its own in *builders* is built by
    *table_builder*.

    Returns ``"fresh"``, ``"rebuilt"``, ``"deferred"``, ``"skipped"`` (the
    builder had nothing to write) or ``"failed: <reason>"``.

    Raises:
        KeyError: *sub_id* names no sub-cache.
    """
    return _check_and_build(
        directory,
        sub_id,
        ctx,
        now,
        read_record(record_path(str(directory), sub_id)),
        builders=builders,
        checks=checks,
        fresh_checks=fresh_checks,
        table_builder=table_builder,
        still_owner=still_owner,
    )


def _check_and_build(
    directory: Path,
    sub_id: str,
    ctx: BuildContext,
    now: float,
    previous: "Record | None",
    *,
    builders: "Mapping[str, Builder]" = BUILDERS,
    checks: "Mapping[str, Check]" = CHECKS,
    fresh_checks: "Mapping[str, Check]" = FRESH_CHECKS,
    table_builder: TableBuilder = build_table_by_id,
    still_owner: "Callable[[], bool] | None" = None,
) -> str:
    """:func:`check_and_build` of *previous*, the record on disk its caller read."""
    spec = spec_of(sub_id)
    refused = None if previous is None else unreadable_key(previous.payload, sub_id)
    if previous is None:
        reason = "missing"
    elif refused is not None:
        reason = f"unreadable: {refused}"  # a reader refuses it, so it vouches for nothing
    else:
        reason = due(previous, spec, now)
        fresh_check = _lookup(fresh_checks, sub_id) if reason is None else None
        if reason is None and fresh_check is None:
            return "fresh"
        if reason is None or reason == WINDOW_LAPSED:
            inputs = read_inputs(str(directory), sub_id, previous)
            if inputs is None:
                reason = "inputs unknown"  # no sidecar of this build: nothing to check against
            elif fresh_check is not None:
                reason = fresh_check(ctx, previous, inputs)
                if reason is None:
                    return "fresh"
            else:
                check = _lookup(checks, sub_id) or _stored_inputs_check
                moved = check(ctx, previous, inputs)
                if moved is None:
                    store.mark_checked(directory, sub_id, previous, now, still_owner=still_owner)
                    return "fresh"
                if (
                    sub_id in BOOTSTRAP_BUILT
                    and ctx.bootstrapped
                    and _moved_since_bootstrap(ctx, inputs)
                ):
                    return "deferred"
                reason = moved
    builder = _builder_for(builders, sub_id, table_builder)
    if builder is None:
        return "failed: no builder"
    started = time.monotonic()
    try:
        built = builder(ctx)
    except (RefreshTimeout, Exception) as exc:  # noqa: BLE001 - any failed build keeps the old record
        failure = f"failed: {failure_text(exc)}"
        store.record_failure(
            directory, sub_id, failure, time.time(), previous=previous, still_owner=still_owner
        )
        return failure
    if built is None:
        return "skipped"
    return store.publish_built(
        directory,
        sub_id,
        built,
        errors=ctx.errors if bootstrap_built(sub_id) and ctx.bootstrapped else [],
        build_seconds=time.monotonic() - started,
        reason=reason,
        previous=previous,
        now=now,
        still_owner=still_owner,
    )


# --- the drain loop --------------------------------------------------------------------


class _Notifier:
    """The readiness pipe a waiting TAB gave: each finished id, one line each, best effort."""

    def __init__(self, raw: "str | None") -> None:
        self.fd = int(raw) if raw is not None and raw.isdigit() else None

    def send(self, sub_id: str) -> None:
        if self.fd is None:
            return
        try:
            os.write(self.fd, f"{sub_id}\n".encode())
        except OSError:
            # BrokenPipeError: the TAB passed its deadline and exited. Stop
            # notifying; the drain goes on.
            self.close()

    def close(self) -> None:
        if self.fd is not None:
            with contextlib.suppress(OSError):
                os.close(self.fd)
            self.fd = None


def _expire() -> None:
    raise RefreshTimeout


def _handle(
    directory: Path, sub_id: str, ctx: BuildContext, still_owner: "Callable[[], bool]"
) -> str:
    """Check and build one id under its deadline; the outcome, never an exception."""
    from .collected_tests import _deadline

    try:
        spec_of(sub_id)
    except KeyError:
        return "failed: unknown sub-cache"
    # Read before the deadline, so a failure recorded past the build's own handling
    # (a timeout that fires as its publication returns) is of this record: one this
    # build already replaced is never marked failed.
    previous = read_record(record_path(str(directory), sub_id))
    try:
        with _deadline(sr.BUILD_TIMEOUT_SECONDS, on_expiry=_expire):
            return _check_and_build(
                directory, sub_id, ctx, time.time(), previous, still_owner=still_owner
            )
    except BaseException as exc:  # one id's failure never ends the drain; an exit does
        # Past the build's own handling: the check, or a write, ran out of time or failed,
        # or the build exited (sys.exit, an interrupted collection): recorded, then raised.
        failure = f"failed: {failure_text(exc)}"
        store.record_failure(
            directory, sub_id, failure, time.time(), previous=previous, still_owner=still_owner
        )
        if not isinstance(exc, (RefreshTimeout, Exception)):
            raise
        return failure


def _stored_inputs(directory: Path) -> "list[str]":
    """Every input path stored by the bootstrap-built records in *directory*."""
    paths: dict[str, None] = {}
    for sub_id in sorted(BOOTSTRAP_BUILT):
        record = read_record(record_path(str(directory), sub_id))
        inputs = None if record is None else read_inputs(str(directory), sub_id, record)
        if inputs is not None:
            paths.update((path, None) for path, *_ in inputs)
    return list(paths)


def _ordered(ids: "list[str]", directory: Path) -> "list[str]":
    """*ids* with those that have no record first (a TAB may be waiting on them), else as given."""
    return sorted(ids, key=lambda i: Path(record_path(str(directory), i)).exists())


class _Drain:
    """One refresher run's state: the lock generation it holds and what it did."""

    def __init__(self, workspace_dir: str, generation: str) -> None:
        self.workspace_dir = workspace_dir
        self.lock = sr.workspace_lock(workspace_dir)
        self.generation = generation
        self.directory = Path(schema_dir(workspace_dir))
        self.handled: dict[str, str] = {}
        self.deferred: list[str] = []
        self.error: str | None = None

    def still_owner(self) -> bool:
        return self.lock.still_mine(self.generation)

    def _requests(self) -> "list[str]":
        """Take the requests filed for this installation: those neither deferred nor cooling down.

        One filed before a failure of its id was recorded (its TAB judged it
        out of its cooldown then) waits its cooldown out like any other.
        """
        taken = sr.take_requests(self.workspace_dir, store_name())
        now = time.time()
        return [
            i
            for i in taken
            if i not in self.deferred and not sr.in_cooldown(str(self.directory), i, now)
        ]

    def run(self, ids: "list[str]", ctx: BuildContext, notifier: _Notifier) -> bool:
        """Drain *ids* and every request; ``False`` when evicted from the lock.

        Released when no request is left. A request filed while it releases
        makes it take the lock again and drain once more; one it then cannot
        take (a request file it may not remove) ends the run instead of
        retaking the lock for it again and again.
        """
        runnable = list(dict.fromkeys(ids))
        retaken = False
        while True:
            runnable = list(dict.fromkeys([*runnable, *self._requests()]))
            if retaken and not runnable:
                self.lock.release(self.generation)
                return True
            ordered = _ordered(runnable, self.directory)
            for index, sub_id in enumerate(ordered):
                if not self.lock.beat(self.generation):
                    # Evicted: the ids not handled go back as requests for the new holder.
                    sr.request(self.workspace_dir, store_name(), ordered[index:])
                    return False
                outcome = _handle(self.directory, sub_id, ctx, self.still_owner)
                if outcome == "deferred" and sub_id not in self.deferred:
                    self.deferred.append(sub_id)
                self.handled[sub_id] = outcome
                notifier.send(sub_id)
            runnable = self._requests()
            if runnable:
                continue
            generation = sr.release_unless_requested(
                self.lock, self.generation, self.workspace_dir, self.deferred
            )
            if generation is None:
                return True  # nothing waits, or another refresher holds the lock and drains it
            self.generation = generation
            retaken = True

    def hand_on_deferred(self, environ: "Mapping[str, str]") -> None:
        """Start a successor for the deferred ids, which bootstraps after their move."""
        if not self.deferred:
            return
        generation = sr.take(self.lock, time.time())
        if generation is None or not sr.start(
            self.workspace_dir, self.deferred, environ, generation
        ):
            sr.request(self.workspace_dir, store_name(), self.deferred)

    def write_state(self, started: float) -> None:
        """Record what this run did, unless a later run already recorded its own.

        Written after the lock is let go, so a successor may have started and
        finished meanwhile: the state file is the latest run's, by start.
        """
        state = {
            "pid": os.getpid(),
            "host": sr.this_host(),
            "started": started,
            "finished": time.time(),
            "handled": self.handled,
            "error": self.error,
        }
        path = self.directory / sr.STATE_FILENAME
        try:
            recorded = json.loads(path.read_bytes())
        except (OSError, ValueError):
            recorded = None
        later = recorded.get("started") if isinstance(recorded, dict) else None
        if isinstance(later, (int, float)) and later > started:
            return
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            _atomic_write_json(path, state)
        except OSError:
            pass  # a report only


def _release_handed(generation: str) -> None:
    """Free the claim *generation* this refresher was handed, when it cannot run at all.

    The cache is off, or the workspace could not be resolved: the claim is
    found from the workspace home, best effort, so no TAB or later refresher
    waits on a run that builds nothing.
    """
    from .home import workspace_home

    with contextlib.suppress(Exception):
        sr.workspace_lock(str(workspace_home())).release(generation)


def refresher_main(
    load: "Callable[[], BootstrapResult]",
    collectors: "Callable[[list[Project]], CliCollectors]",
) -> int:
    """Run the refresher this process was started as; its exit code.

    *load* bootstraps (``otto.bootstrap.bootstrap``) and *collectors* returns
    the CLI's walks over the bootstrapped projects; both run only when a
    bootstrap-built sub-cache is built. Exits 0 at once when the lock is not
    the generation it was handed (a takeover won meanwhile), or the cache is
    off (releasing the claim it was handed); 1 when the drain ended on an
    unexpected error (recorded in the state file).
    """
    started = time.time()
    with contextlib.suppress(OSError):  # a priority it may not lower is still a refresher
        os.nice(10)
    # The hand-off is this process's alone: read once, then removed, so no
    # otto an init module or a builder starts inherits the live generation
    # (it would pass the ownership check, drain beside this one and release
    # its lock) or the readiness pipe.
    handed = {
        var: os.environ.pop(var, None)
        for var in (
            sr.REFRESH_ENV_VAR,
            sr.GENERATION_ENV_VAR,
            sr.REFRESH_IDS_ENV_VAR,
            sr.READY_FD_ENV_VAR,
        )
    }
    environ = dict(os.environ)
    generation = handed[sr.GENERATION_ENV_VAR] or ""
    try:
        home = completion_cache.workspace_cache_home()
    except Exception:
        # Its settings do not validate: nothing can be built, and the claim is freed.
        _release_handed(generation)
        raise
    if home is None:
        # The cache is off (resolving it wrote the sentinel a TAB reads): free the
        # claim handed on, so no TAB or later refresher waits on a run that builds nothing.
        _release_handed(generation)
        return 0
    drain = _Drain(str(home), generation)
    ids = [i for i in (handed[sr.REFRESH_IDS_ENV_VAR] or "").split(",") if i]
    if not drain.still_owner():
        # Taken over before it began: the ids it was handed go to the new holder.
        sr.request(str(home), store_name(), ids)
        return 0
    notifier = _Notifier(handed[sr.READY_FD_ENV_VAR])
    # The stored inputs first, then the settings files and lab key paths
    # (known_inputs), each statted as it is reached: before the bootstrap.
    ctx = BuildContext(
        load, collectors, lambda: itertools.chain(_stored_inputs(drain.directory), known_inputs())
    )
    code = 0
    try:
        if drain.run(ids, ctx, notifier):
            drain.hand_on_deferred(environ)
        else:
            drain.error = "evicted"
    except BaseException as exc:
        # Recorded in the state file and the lock freed, on any exit: an error, or an
        # exit a build raised (sys.exit in an init module, an interrupted collection).
        drain.error = f"{type(exc).__name__}: {exc}"
        drain.lock.release(drain.generation)
        if not isinstance(exc, Exception):
            drain.write_state(started)
            raise
        code = 1
    finally:
        notifier.close()
    drain.write_state(started)
    return code
