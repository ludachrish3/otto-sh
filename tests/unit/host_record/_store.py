"""The record on disk: a variant stored against its base, the shared steps table, loading.

Pure file work: nothing here makes a generation (``_generate`` does).
"""

import json
from pathlib import Path
from typing import Any

from ._ledger import HarnessFault
from ._record import canonical, row_key

RECORD_DIR = Path(__file__).parent / "record"


def not_run_of(record: dict[str, Any]) -> dict[str, list[str]]:
    """A record's ``not_run`` (``{reason: [id, ...]}``, empty when it has none): the one read."""
    return record["scenario"].get("not_run", {})


STEPS_FILE = "_steps.json"
"""The steps table every scenario's file refers to."""


def _path(out_dir: Path, scenario_id: str) -> Path:
    return out_dir / f"{scenario_id}.json"


def scenario_text(record: dict[str, Any]) -> str:
    """A scenario's file: its record without the steps, which go to the shared table."""
    return canonical({k: v for k, v in record.items() if k != "steps"})


SAME_AS_BASE = "same_as_base"
"""A variant's rows whose whole row (live and dry) is its base's row, by :func:`row_key`."""

NOT_RUN = "not_run"
"""A variant's base's rows the variant does not make, by :func:`row_key`."""

ORDER = "order"
"""A variant's rows in generation order, by :func:`row_key`: how :func:`resolved` orders them."""


def based(record: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    """*record* as a variant of *base* stores it: only the rows that differ.

    Rows are matched by :func:`row_key` (call, and backend for a per-backend
    call). A row equal to the base's is listed under :data:`SAME_AS_BASE`; a
    differing row or one the base lacks is stored whole; a base row the
    variant lacks is listed under :data:`NOT_RUN`; :data:`ORDER` keeps the
    generation order. Only the sequences, outcomes and steps the stored rows
    use are kept.
    """
    theirs = {row_key(row): row for row in base["calls"]}
    ours = [row_key(row) for row in record["calls"]]
    stored = [row for row in record["calls"] if theirs.get(row_key(row)) != row]
    same = [row_key(row) for row in record["calls"] if theirs.get(row_key(row)) == row]
    sequences: dict[str, Any] = {}
    outcomes: dict[str, Any] = {}
    for row in stored:
        for run in ("live", "dry"):
            part = row.get(run)
            if part is None:
                continue
            outcomes[part["outcome"]] = record["outcomes"][part["outcome"]]
            for key, value in part.items():
                if key != "outcome" and isinstance(value, str) and value in record["sequences"]:
                    sequences[value] = record["sequences"][value]
    used = {step for ids in sequences.values() for step in ids}
    return {
        "scenario": {**record["scenario"], "base": base["scenario"]["id"]},
        "steps": {k: v for k, v in record["steps"].items() if k in used},
        "sequences": sequences,
        "outcomes": outcomes,
        "calls": stored,
        SAME_AS_BASE: same,
        NOT_RUN: [key for key in theirs if key not in set(ours)],
        ORDER: ours,
    }


def resolved(variant: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    """A variant's stored record with its base's rows put back: every row it runs.

    Rows come in the variant's generation order (:data:`ORDER`). A row listed
    the same as the base's that the base lacks, or a row in the order that is
    neither stored nor listed, is a fault: the variant was written against
    another base.
    """
    own = {row_key(row): row for row in variant["calls"]}
    theirs = {row_key(row): row for row in base["calls"]}
    same = set(variant.get(SAME_AS_BASE, []))
    lacking = sorted(same - set(theirs))
    if lacking:
        raise HarnessFault(
            f"{variant['scenario']['id']}: same as base rows its base lacks: {lacking}"
        )
    calls = []
    order = variant.get(ORDER)
    if order is None:
        raise HarnessFault(f"{variant['scenario']['id']}: a variant file with no {ORDER}")
    dropped = sorted(set(own) - set(order))
    if dropped:
        raise HarnessFault(f"{variant['scenario']['id']}: stored rows not in {ORDER}: {dropped}")
    for key in order:
        if key in own:
            calls.append(own[key])
        elif key in same:
            calls.append(theirs[key])
        else:
            raise HarnessFault(f"{variant['scenario']['id']}: row {key} is neither stored nor same")
    scenario = {k: v for k, v in variant["scenario"].items() if k != "base"}
    used = {
        value
        for row in calls
        for run in ("live", "dry")
        if row.get(run) is not None
        for value in row[run].values()
        if isinstance(value, str)
    }
    pool_q = {**base["sequences"], **variant["sequences"]}
    pool_o = {**base["outcomes"], **variant["outcomes"]}
    return {
        "scenario": scenario,
        "sequences": {k: v for k, v in pool_q.items() if k in used},
        "outcomes": {k: v for k, v in pool_o.items() if k in used},
        "calls": calls,
    }


def load(scenario_id: str, out_dir: Path = RECORD_DIR) -> dict[str, Any]:
    """*scenario_id*'s committed record, resolved to its full set of rows."""
    record = json.loads(_path(out_dir, scenario_id).read_text(encoding="utf-8"))
    base_id = record["scenario"].get("base")
    if base_id is None:
        return record
    return resolved(record, load(base_id, out_dir))


def committed_records(out_dir: Path = RECORD_DIR) -> dict[str, dict[str, Any]]:
    """Every scenario's committed record, resolved to its full set of rows, each with the
    whole steps table under ``steps``, in scenario order: what a generation's record holds
    (its ``steps`` a subset of this table), read in milliseconds.

    The one loader of the committed record for its readers (the reading tests, the pages).
    A test that only judges a record reads it here instead of generating: sound because
    the host-record lane's ``test_record_is_current`` proves the committed files are what
    the code generates.
    """
    from .scenarios import scenarios

    steps = read_steps(out_dir)
    return {sid: {**load(sid, out_dir), "steps": steps} for sid in scenarios()}


def read_steps(out_dir: Path) -> dict[str, Any]:
    path = out_dir / STEPS_FILE
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _write_steps(out_dir: Path, steps: dict[str, Any]) -> None:
    (out_dir / STEPS_FILE).write_text(canonical(steps) if steps else "{}\n", encoding="utf-8")


def merge_steps(table: dict[str, Any], new: dict[str, Any]) -> None:
    """Add *new* to *table*; one id naming two different steps is a fault."""
    for key, step in new.items():
        if key in table and table[key] != step:
            raise HarnessFault(f"step id {key} names two different steps")
        table[key] = step


def check_steps(out_dir: Path = RECORD_DIR) -> tuple[list[str], list[str]]:
    """(orphans, missing): steps no scenario file uses, and ids a file uses the table lacks."""
    table = read_steps(out_dir)
    used: set[str] = set()
    for path in sorted(out_dir.glob("*.json")):
        if path.name == STEPS_FILE:
            continue
        record = json.loads(path.read_text(encoding="utf-8"))
        # A variant's file holds its own sequences; the rows it shares with its
        # base use the base file's, so every file's own table covers what it uses.
        for ids in record.get("sequences", {}).values():
            used.update(ids)
    return sorted(set(table) - used), sorted(used - set(table))
