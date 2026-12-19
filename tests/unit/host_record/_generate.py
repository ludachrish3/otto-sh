"""Generate a scenario's record: every call, live and under a dry run, each on a fresh host.

A harness fault in any call or its cleanup fails generation.
"""

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import _outcome
from ._facts import (
    NOT_MODELLED,
    PASSWORD_SOURCES,
    UNNAMED,
    host_facts,
    host_login,
    kind_facts,
    offered_backends,
    password_facts,
    work_for,
)
from ._install import Clock, installed, settle
from ._ledger import HarnessFault, Ledger
from ._record import Recorder, key_of, record_file, row_key, symbolised
from ._store import (
    NOT_RUN,
    ORDER,
    RECORD_DIR,
    SAME_AS_BASE,
    STEPS_FILE,
    _path,
    _write_steps,
    based,
    check_steps,
    load,
    merge_steps,
    not_run_of,
    read_steps,
    resolved,
    scenario_text,
)
from .calls import ENABLED_BACKENDS, Call, all_calls, calls_for, raised_by_recipe, watching
from .calls_command import ROLES, ScenarioRoles
from .scenarios import Scenario, scenarios


@dataclass
class Generation:
    """One scenario's record, and the waits otto asked for while it was made."""

    record: dict[str, Any]
    clocks: list[Clock] = field(default_factory=list)
    faults: list[str] = field(default_factory=list)
    unexplained: list[str] = field(default_factory=list)
    """Each expired timeout in a call whose outcome is not a timeout of otto's own, at a
    site no table names: a harness fault, raised by :func:`generate` beside the faults."""
    passwords: dict[str, Any] = field(default_factory=dict)
    """What each secret name the steps carry is (:func:`password_facts`), over every row."""

    @property
    def asked(self) -> float:
        """Every delay otto asked for, summed."""
        return sum(clock.asked for clock in self.clocks)

    @property
    def virtual_seconds(self) -> float:
        """How far the virtual clock jumped: the waits that cost no real time."""
        return sum(clock.virtual_seconds for clock in self.clocks)

    @property
    def expired(self) -> list[str]:
        """The site of every timeout that expired."""
        return [site for clock in self.clocks for site in clock.expired]


def name_world_secrets(
    recorder: Recorder, world: Any, *, skip: frozenset[str] = frozenset()
) -> None:
    """Name every password the world holds, one name per password: the account alone when
    it has one password, else the account with every protocol that password is its for.
    *skip*: passwords named elsewhere (a scenario's or a call's own)."""
    by_account: dict[str, set[str]] = {}
    protocols_of: dict[tuple[str, str], list[str]] = {}
    for (account, protocol), password in world.passwords.items():
        by_account.setdefault(account, set()).add(password)
        protocols_of.setdefault((account, password), []).append(protocol)
    for (account, password), protocols in protocols_of.items():
        if password in skip:
            continue
        name = account
        if len(by_account[account]) > 1:
            name = f"{account}@{'+'.join(sorted(protocols))}"
        recorder.name_secret(password, name)


def _name_secrets(recorder: Recorder, scenario: Scenario, world: Any, call: Call) -> None:
    named_here = frozenset(password for password, _name in (*scenario.secrets, *call.secrets))
    name_world_secrets(recorder, world, skip=named_here)
    for password, name in scenario.secrets:
        recorder.name_secret(password, name)
    for password, name in call.secrets:
        recorder.name_secret(password, name, given="call")


def _merge_passwords(into: dict[str, Any], facts: dict[str, Any], ledger_where: str) -> None:
    """Add one call's password facts to the scenario's; one name meaning two things faults."""
    for name, entry in facts.items():
        if into.setdefault(name, entry) != entry:
            raise HarnessFault(f"{ledger_where}: {name} is {into[name]} and {entry}")


async def _attempt(
    call: Call, host: Any, scenario: Scenario, ledger: Ledger
) -> tuple[object, BaseException | None, bool]:
    """Run *call*'s recipe once: its result or error, and whether it entered ``reached()``.

    An exception raised in a recipe's own code (:func:`calls.raised_by_recipe`) is a
    harness fault with its text, never otto's answer.
    """
    kind = scenario.kind(call.kind) if call.kind is not None else None
    assert call.run is not None
    returned: object = None
    raised: BaseException | None = None
    with watching() as reach:
        try:
            returned = await call.run(host, scenario, kind)
        except Exception as exc:  # noqa: BLE001 -- otto's answer, judged by the caller
            raised = exc
            where = raised_by_recipe(exc)
            if where is not None:
                ledger.fault("recipe", f"{call.id} raised {type(exc).__name__}: {exc} at {where}")
    return returned, raised, reach.entered


def _reached(
    call: Call, entered: bool, raised: BaseException | None, *, dry_run: bool, ledger: Ledger
) -> bool:
    """Whether *call* got as far as its verb, holding its recipe to what ``call.setup`` says.

    A recipe without setup that enters ``reached()``, and one with setup that
    never enters it in a live run where otto raised nothing, are faults.
    """
    if not call.setup:
        if entered:
            ledger.fault("recipe", f"{call.id} enters reached() but does not declare setup")
        return True
    if not entered and not dry_run and raised is None:
        ledger.fault("recipe", f"{call.id} declares setup but never reached its verb")
    return entered


def _judge(
    *,
    dry_run: bool,
    returned: object,
    raised: BaseException | None,
    asked: bool,
    ran: list[dict[str, Any]],
    setup_declined: bool,
    recorder: Recorder,
    ledger: Ledger,
) -> dict[str, Any]:
    if dry_run:
        return _outcome.dry(
            raised=raised,
            asked=asked,
            setup_declined=setup_declined,
            recorder=recorder,
            ledger=ledger,
        )
    return _outcome.live(
        returned=returned, raised=raised, asked=asked, ran=ran, recorder=recorder, ledger=ledger
    )


async def _close(host: Any, ledger: Ledger) -> None:
    try:
        await host.close()
    except Exception as exc:  # noqa: BLE001 -- a cleanup that raises is a fault
        ledger.fault("cleanup", f"{type(exc).__name__}: {exc}")


async def run_call(
    scenario: Scenario,
    call: Call,
    *,
    dry_run: bool,
    variant: str = "base",
    backend: str | None = None,
    by_id: dict[str, Call] | None = None,
    passwords: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], Clock]:
    """Make *call* once on a fresh host and return what it asked and how it ended.

    Its history calls are made first on the same host, each as its own kind
    of user, and each one's outcome is kept, in order, under ``history``.
    *passwords*: filled with what each secret name its steps carry is
    (:func:`password_facts`).
    """
    from tests.conftest import active_context

    world = scenario.build_world(variant)
    ledger = Ledger()
    recorder = Recorder(ledger)
    _name_secrets(recorder, scenario, world, call)
    history: list[dict[str, Any]] = []
    where = f"{scenario.id} {call.id} ({'dry' if dry_run else 'live'})"
    with (
        installed(world, recorder, ledger, where=where) as clock,
        active_context(dry_run=dry_run),
    ):
        host = scenario.build_host(world, variant, backend)
        closed = False
        try:
            for earlier in call.history:
                previous = (by_id or {})[earlier]
                before = recorder.mark()
                returned, raised, entered = await _attempt(previous, host, scenario, ledger)
                recorder.frames_left_open()
                got_there = _reached(previous, entered, raised, dry_run=dry_run, ledger=ledger)
                asked = bool(recorder.since(before)[0])
                outcome = _judge(
                    dry_run=dry_run,
                    returned=returned,
                    raised=raised,
                    asked=asked,
                    ran=recorder.ran_since(before),
                    setup_declined=not got_there,
                    recorder=recorder,
                    ledger=ledger,
                )
                history.append({"id": earlier, "outcome": outcome["outcome"]})
            start = recorder.mark()
            returned, raised, entered = await _attempt(call, host, scenario, ledger)
            recorder.frames_left_open()
            got_there = _reached(call, entered, raised, dry_run=dry_run, ledger=ledger)
            outside, internal = recorder.since(start)
            setup_declined = not got_there or any(
                h["outcome"] != _outcome.COMPLETED for h in history
            )
            outcome = _judge(
                dry_run=dry_run,
                returned=returned,
                raised=raised,
                asked=bool(outside),
                ran=recorder.ran_since(start),
                setup_declined=setup_declined,
                recorder=recorder,
                ledger=ledger,
            )
            before_cleanup = recorder.mark()
            closed = True
            await _close(host, ledger)
            cleanup, cleanup_internal = recorder.since(before_cleanup)
            if passwords is not None:
                used = {s["credential"] for s in (*outside, *cleanup) if s.get("credential")}
                _merge_passwords(
                    passwords,
                    password_facts(world, host, recorder, used),
                    f"{scenario.id} {call.id}",
                )
        finally:
            # A call cancelled midway still closes its host and ends what it left running,
            # while the doubles are in place.
            if not closed:
                await _close(host, ledger)
            await settle(clock, ledger)
    # A task or timer the call left running (``settle``) is a fault too.
    if ledger.faults and outcome.get("outcome") != _outcome.HARNESS_FAULT:
        outcome = _outcome.faulted(ledger, recorder, "cleanup")
    if clock.expired and _outcome.timed_out(outcome, returned, raised, asked=bool(outside)):
        outcome = {**outcome, "timed_out": True}
    part: dict[str, Any] = {
        "outside": outside,
        "internal": internal + cleanup_internal,
        "cleanup": cleanup,
        "outcome": outcome,
    }
    if history:
        part["history"] = history
    return symbolised(part), clock


async def _row(
    scenario: Scenario,
    call: Call,
    backend: str | None,
    builds_with: str | None,
    by_id: dict[str, Call],
    generation: Generation,
) -> dict[str, Any]:
    """One row: *call* made live then dry, on a host built with *builds_with*."""
    kind = scenario.kind(call.kind) if call.kind is not None else None
    variant = kind.variant if kind is not None else "base"
    row: dict[str, Any] = {
        "id": call.id,
        "verb": call.verb,
        "kind": call.kind,
        "varied": call.varied,
        "reason": call.reason,
        "variant": variant,
        "for": row_for(scenario, call),
    }
    if backend is not None:
        row["backend"] = backend  # omitted for a call that moves no file
    if call.run is None:
        row["live"] = {"outcome": {"outcome": _outcome.NO_SUCH_OPTION}}
        row["dry"] = None
        return row
    for name, dry_run in (("live", False), ("dry", True)):
        part, clock = await run_call(
            scenario,
            call,
            dry_run=dry_run,
            variant=variant,
            backend=builds_with,
            by_id=by_id,
            passwords=generation.passwords,
        )
        generation.clocks.append(clock)
        where = f"{scenario.id} {row_key(row)} ({name})"
        if clock.expired and not part["outcome"].get("timed_out"):
            generation.unexplained.extend(f"{where}: {site}" for site in clock.expired)
        if part["outcome"]["outcome"] == _outcome.HARNESS_FAULT:
            generation.faults.extend(f"{where}: {fault}" for fault in part["outcome"]["faults"])
        row[name] = part
    return row


NO_BACKEND = "no transfer backend of this scenario has a double"
"""Why a per-backend call has no row on a scenario: listed in its file, never silently absent."""
NOT_ITS_BACKEND = "none of the backends this call is made with is one of this scenario's"
"""Why a call naming its backends (``Call.backends``) has no row on a scenario that has
enabled backends, none of them the call's."""


def row_backends(scenario: Scenario, call: Call) -> list[str | None]:
    """The backends *call* is made with on *scenario*, one row each: the one decision.

    ``[None]`` for a call that moves no file; each enabled backend of the scenario
    for a per-backend call; ``[]`` when the scenario has none (listed as not run).
    """
    if not call.per_backend:
        return [None]
    return [
        b
        for b in scenario.backends
        if b in ENABLED_BACKENDS and (call.backends is None or b in call.backends)
    ]


def not_run(scenario: Scenario, calls: list[Call]) -> dict[str, list[str]]:
    """The scenario's ``not_run``: every row the product would have that it lacks, by reason.

    A per-backend call with no row is listed by its id (:func:`not_run_reason`); a backend
    the product offers on the host and enables here but the scenario does not model is
    listed as ``call@backend`` (:data:`NOT_MODELLED`). Read it with :func:`not_run_of`.
    """
    grouped: dict[str, list[str]] = {}
    for dropped in all_calls(scenario):
        if dropped.not_made is not None:
            grouped.setdefault(dropped.not_made, []).append(dropped.id)
    made_verbs = {call.verb for call in calls}
    for verb in sorted(verbs_of_host(scenario) - made_verbs):
        grouped.setdefault(NOT_SIMULATED, []).append(verb)
    users = ScenarioRoles(scenario)
    missing = [role for role in ROLES if users.kind_with(role) is None]
    if missing:
        grouped[KINDS_NOT_DECLARED] = missing
    offered = [
        b
        for b in offered_backends(scenario)
        if b in ENABLED_BACKENDS and b not in scenario.backends
    ]
    for call in calls:
        reason = not_run_reason(scenario, call)
        if reason is not None:
            grouped.setdefault(reason, []).append(call.id)
        if not call.per_backend:
            continue
        for backend in offered:
            if call.backends is None or backend in call.backends:
                grouped.setdefault(NOT_MODELLED, []).append(key_of(call.id, backend))
    return grouped


NOT_SIMULATED = "the host has this verb; these runs do not simulate it yet"
"""Why a verb the host's class has makes no row on a scenario (its ``not_run``)."""
KINDS_NOT_DECLARED = "kinds of user this scenario does not declare"
"""The roles (``calls_command.ROLES``) no kind of user of the scenario has."""
VERB_METHODS = {
    "run": "run",
    "exec": "exec",
    "handle": "open_session",
    "put": "put",
    "get": "get",
    "login": "login",
}
"""Each verb of the record and the host method it is made through."""


def verbs_of_host(scenario: Scenario) -> set[str]:
    """The verbs *scenario*'s host class has (:data:`VERB_METHODS`), read from the class."""
    host = scenario.build_host(scenario.build_world("base"), "base", None)
    return {
        verb for verb, name in VERB_METHODS.items() if callable(getattr(type(host), name, None))
    }


def row_for(scenario: Scenario, call: Call) -> dict[str, Any]:
    """Whom the row's work is for, stated once from the recipe's own objects: ``user`` (by
    the promise's order, ``_facts.work_for``), ``named`` (how, ``calls.NAMED_BY``),
    ``block`` (the enclosing ``as_user()``'s account) and ``supplied`` (where a password
    was handed, ``calls.SUPPLIED_AT``, or ``None``)."""
    if (call.supplied is None) != (not call.secrets):
        raise HarnessFault(f"{call.id}: a call hands a password exactly where it says")
    kind = scenario.kind(call.kind) if call.kind is not None else None
    named = kind.account if kind is not None else call.named_account
    block = scenario.kind(call.block).account if call.block is not None else None
    return {
        "user": work_for(scenario, named=named, block=block),
        "named": call.named_by or ("call" if named is not None else "none"),
        "block": block,
        "supplied": call.supplied,
    }


def not_run_reason(scenario: Scenario, call: Call) -> str | None:
    """Why *call* has no row on *scenario*, or ``None`` when it has one: listed in its file."""
    if row_backends(scenario, call):
        return None
    if call.backends is not None and any(b in ENABLED_BACKENDS for b in scenario.backends):
        return NOT_ITS_BACKEND
    return NO_BACKEND


def row_keys(scenario: Scenario, calls: list[Call]) -> list[str]:
    """The row keys generation makes for *calls* on *scenario*, in order."""
    return [key_of(call.id, backend) for call in calls for backend in row_backends(scenario, call)]


REFUSE_COLLECT: str | None = None
"""Set (to the test's id) while a test outside the generation group runs: it may only
read the committed record (``_store.committed_records``), never make a scenario."""


def refuse_outside_the_lane(scenario_id: str) -> None:
    """The one check every way of handing out a generation makes first (``collect``,
    ``collected``): a test outside the generation group gets none, made or cached."""
    if REFUSE_COLLECT is not None:
        raise HarnessFault(
            f"{REFUSE_COLLECT} asked for the scenario {scenario_id}: a test outside the "
            "generation group reads the committed record (_store.committed_records)"
        )


async def collect(scenario_id: str) -> Generation:
    """Every call of *scenario_id*, live then dry, without failing on a fault."""
    refuse_outside_the_lane(scenario_id)
    scenario = scenarios()[scenario_id]
    calls = calls_for(scenario)
    by_id = {call.id: call for call in calls}
    generation = Generation(record={})
    rows = []
    # A call that moves no file cannot depend on the backend; its host is built with
    # the scenario's first, and its row names none.
    default = scenario.backends[0] if scenario.backends else None
    listed_not_run = not_run(scenario, calls)
    for call in calls:
        for backend in row_backends(scenario, call):
            row = await _row(scenario, call, backend, backend or default, by_id, generation)
            rows.append(row)
    about: dict[str, Any] = {
        "id": scenario.id,
        "family": scenario.family,
        "backends": list(scenario.backends),
    }
    if listed_not_run:
        about["not_run"] = listed_not_run
    about.update(host_facts(scenario))
    if generation.passwords:
        about["passwords"] = dict(sorted(generation.passwords.items()))
    about["kinds"] = [
        {"kind": k.kind, "account": k.account, "variant": k.variant, **kind_facts(scenario, k)}
        for k in scenario.kinds
    ]
    generation.record = record_file(about, rows)
    return generation


@dataclass(frozen=True)
class Timing:
    """What one scenario's generation waited: measurements, never part of its record."""

    asked: float
    """Every delay otto asked for, in seconds."""
    virtual_seconds: float
    """How far the virtual clock jumped: the waits that cost no real time."""
    rows: int = 0
    """Call rows generated (a variant's whole set, before it is stored against its base)."""

    @classmethod
    def of(cls, generation: Generation) -> "Timing":
        return cls(generation.asked, generation.virtual_seconds, len(generation.record["calls"]))

    def line(self, scenario_id: str) -> str:
        """The summary line the CLI prints."""
        return f"{scenario_id}: asked {self.asked:.2f}s, virtual {self.virtual_seconds:.2f}s"


@dataclass(frozen=True)
class Measured:
    """The five figures the record's budgets bound (``test_record_budgets``)."""

    total_bytes: int
    steps_file_bytes: int
    largest_scenario_file_bytes: int
    rows: int
    virtual_seconds: float

    def lines(self) -> list[str]:
        """What the CLI prints after a whole write or check."""
        return [
            f"total bytes {self.total_bytes}",
            f"steps file bytes {self.steps_file_bytes}",
            f"largest scenario file bytes {self.largest_scenario_file_bytes}",
            f"rows {self.rows}",
            f"virtual seconds {self.virtual_seconds:.2f}",
        ]


def file_sizes(out_dir: Path) -> tuple[int, int, int]:
    """The record's bytes on disk: every file, the steps table, the largest scenario file."""
    sizes = {path.name: path.stat().st_size for path in sorted(out_dir.glob("*.json"))}
    largest = max((size for name, size in sizes.items() if name != STEPS_FILE), default=0)
    return sum(sizes.values()), sizes.get(STEPS_FILE, 0), largest


def measured(out_dir: Path, timings: dict[str, Timing]) -> Measured:
    """The five figures, from the files on disk and every scenario's :class:`Timing`."""
    total, steps, largest = file_sizes(out_dir)
    return Measured(
        total,
        steps,
        largest,
        sum(t.rows for t in timings.values()),
        sum(t.virtual_seconds for t in timings.values()),
    )


async def generate(scenario_id: str, timings: dict[str, Timing] | None = None) -> dict[str, Any]:
    """The record of *scenario_id*; raises :class:`HarnessFault` naming every fault.

    *timings*, when given, gets the scenario's :class:`Timing`.
    """
    return _record_of(scenario_id, await collect(scenario_id), timings)


_COLLECTED: dict[str, Generation] = {}
"""Each scenario's :func:`collect`, made once per process (per xdist worker) for the tests."""


async def collected(scenario_id: str) -> Generation:
    """*scenario_id*'s :func:`collect`, made once per process: the tests' one shared generation.

    A whole generation costs tens of seconds; every test that needs one reads it
    here, so a test session makes each scenario at most once per worker. Each
    caller gets its own deep copy, so a test that changes what it was handed cannot
    change what another reads (a copy costs milliseconds; a generation, seconds).
    """
    refuse_outside_the_lane(scenario_id)
    if scenario_id not in _COLLECTED:
        _COLLECTED[scenario_id] = await collect(scenario_id)
    return copy.deepcopy(_COLLECTED[scenario_id])


def _record_of(
    scenario_id: str, generation: Generation, timings: dict[str, Timing] | None
) -> dict[str, Any]:
    """*generation*'s record; raises :class:`HarnessFault` naming every fault."""
    if timings is not None:
        timings[scenario_id] = Timing.of(generation)
    problems = [*generation.faults, *(f"unexplained expiry: {u}" for u in generation.unexplained)]
    if problems:
        raise HarnessFault("\n".join(problems))
    return generation.record


class Generated:
    """Each scenario's record generated once per write or check, its base's too."""

    def __init__(self, timings: dict[str, Timing] | None, *, cached: bool = False) -> None:
        """*cached*: read each generation from :func:`collected` (the tests) instead of
        making it afresh (the CLI)."""
        self.full: dict[str, dict[str, Any]] = {}
        self.timings = timings
        self.cached = cached

    async def __call__(self, scenario_id: str) -> dict[str, Any]:
        """*scenario_id*'s record as its file stores it (a variant's: what differs)."""
        record = await self.whole(scenario_id)
        base_id = scenarios()[scenario_id].base
        if base_id is None:
            return record
        return based(record, await self.whole(base_id))

    async def whole(self, scenario_id: str) -> dict[str, Any]:
        if scenario_id not in self.full:
            make = collected if self.cached else collect
            generation = await make(scenario_id)
            self.full[scenario_id] = _record_of(scenario_id, generation, self.timings)
        return self.full[scenario_id]


async def write_all(
    out_dir: Path = RECORD_DIR,
    only: str | None = None,
    timings: dict[str, Timing] | None = None,
) -> list[Path]:
    """Write each scenario's record (or *only* one) under *out_dir*, and the steps table.

    Writing every scenario rewrites the table from scratch, from what they
    hold, so it carries no orphan. Writing one adds its steps and removes
    nothing; it says when the table is left with steps no scenario uses.
    Writing a base rewrites its variants too: their files are stored against it.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    steps = read_steps(out_dir) if only is not None else {}
    generated = Generated(timings)
    every = scenarios()
    wanted = None if only is None else {only} | _variants_of(every, only)
    for scenario_id in every:
        if wanted is not None and scenario_id not in wanted:
            continue
        record = await generated(scenario_id)
        merge_steps(steps, record["steps"])
        path = _path(out_dir, scenario_id)
        path.write_text(scenario_text(record), encoding="utf-8")
        written.append(path)
    _write_steps(out_dir, steps)
    if only is not None:
        orphans, _missing = check_steps(out_dir)
        if orphans:
            print(  # noqa: T201 -- the writer's own report
                f"{STEPS_FILE}: {len(orphans)} steps no scenario uses; "
                "regenerate every scenario to drop them"
            )
    return [*written, out_dir / STEPS_FILE]


def _variants_of(every: dict[str, Scenario], scenario_id: str) -> set[str]:
    return {key for key, scenario in every.items() if scenario.base == scenario_id}


async def check_all(
    out_dir: Path = RECORD_DIR,
    only: str | None = None,
    timings: dict[str, Timing] | None = None,
) -> list[str]:
    """The scenarios whose file differs from a fresh generation, or whose steps the table lacks.

    ``_steps.json`` is listed too when it holds a step no file uses or lacks
    one a file uses. Checking one variant checks its base's file too, since
    the variant's file means nothing beside a stale base; checking a base
    checks its variants, stored against it. Nothing is written.
    """
    stale = []
    table = read_steps(out_dir)
    generated = Generated(timings)
    every = scenarios()
    wanted = (
        None if only is None else ({only, every[only].base} | _variants_of(every, only)) - {None}
    )
    for scenario_id in every:
        if wanted is not None and scenario_id not in wanted:
            continue
        if is_stale(out_dir, scenario_id, await generated(scenario_id), table):
            stale.append(scenario_id)
    orphans, missing_ids = check_steps(out_dir)
    if orphans or missing_ids:
        stale.append(STEPS_FILE)
    return stale


def is_stale(
    out_dir: Path, scenario_id: str, record: dict[str, Any], table: dict[str, Any]
) -> bool:
    """Whether *scenario_id*'s file differs from *record* (as its file stores it), or the
    steps *table* lacks or differs on a step *record* holds."""
    path = _path(out_dir, scenario_id)
    missing = [k for k, v in record["steps"].items() if table.get(k) != v]
    fresh = scenario_text(record)
    return not path.is_file() or path.read_text(encoding="utf-8") != fresh or bool(missing)


__all__ = [
    # what readers of the record import from here; the facts and the files live in
    # ``_facts`` and ``_store``
    "NOT_ITS_BACKEND",
    "NOT_MODELLED",
    "NOT_RUN",
    "NO_BACKEND",
    "ORDER",
    "PASSWORD_SOURCES",
    "RECORD_DIR",
    "SAME_AS_BASE",
    "STEPS_FILE",
    "UNNAMED",
    "Generated",
    "Generation",
    "Measured",
    "Timing",
    "based",
    "check_all",
    "check_steps",
    "collect",
    "collected",
    "file_sizes",
    "generate",
    "host_facts",
    "host_login",
    "is_stale",
    "kind_facts",
    "load",
    "measured",
    "merge_steps",
    "name_world_secrets",
    "not_run",
    "not_run_of",
    "offered_backends",
    "password_facts",
    "read_steps",
    "resolved",
    "row_backends",
    "row_keys",
    "run_call",
    "scenario_text",
    "scenarios",
    "write_all",
]
