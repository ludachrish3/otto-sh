"""What a conformance run leaves behind: one small record for each item it ran on a route.

A record says what happened in the item's body, in its frame check and in its setup or
clean-up, each apart, so that none can hide another. It is made from pytest's own reports once
the item is over (``_recording.py``), never by a test, and it judges nothing: what the route
promises is in ``tests/conformance/expected.toml``, or for netcat in ``_nc_rungs.py``, and
``scripts/conformance_results.py`` holds the one to the other.

Records are written only where ``OTTO_CONFORMANCE_OBSERVATIONS`` names a directory. This module
imports no pytest, so the code that only reads records needs none.
"""

import hashlib
import itertools
import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from otto.utils import atomic_write_bytes
from tests._ambient_env import ambient
from tests._fixtures.support_matrix import SURFACES, Surface

PASSED = "passed"
FAILED = "failed"
KNOWN = "known"
XPASSED = "xpassed"
SKIPPED = "skipped"
NOT_RUN = "not run"

CLEAN = "clean"
"""The frame check found nothing, or a control's own marker in each place it declared."""
LEAKED = "leaked"
"""Frame text reached a place where none was expected."""
EXPECTED = "expected"
"""The expected leak was found, and nothing else."""
MISSING = "missing"
"""The body ran, and the expected leak was not found, or a control's marker not everywhere."""
UNASKED = "unasked"
"""The check says nothing: the body did not run, or the item was never captured."""


@dataclass(frozen=True)
class Record:
    """What one item left."""

    run: str
    """``OTTO_CONFORMANCE_RUN``: one for all the workers of a run."""

    behaviour: str
    route: str
    """The whole key (``otto.testing.route.whole_key``); of netcat, the name of the check."""

    item: str
    """``contract``, or ``control`` for the positive control beside it."""

    body: str
    """:data:`PASSED`, :data:`FAILED`, :data:`KNOWN` (it failed with the parts the expected
    results name), :data:`XPASSED` (it was to fail and passed), :data:`SKIPPED` or
    :data:`NOT_RUN`."""

    failed: "list[str]" = field(default_factory=list)
    """The named parts that failed. Empty for a body that ended before it could say which."""

    left: "dict[str, list[str]]" = field(default_factory=dict)
    """Each part left unasked, with the parts it is read from, of which one failed."""

    frame: str = UNASKED
    """:data:`CLEAN`, :data:`LEAKED`, :data:`EXPECTED`, :data:`MISSING` or :data:`UNASKED`."""

    trouble: str = ""
    """``setup`` or ``cleanup`` where that raised of its own, whatever the frame check says."""

    why: str = ""
    """What pytest said of each phase that did not pass, cut."""


_COUNT = itertools.count()


def records_dir() -> "Path | None":
    """Where this run leaves its records; ``None`` for a run that leaves none."""
    raw = ambient("OTTO_CONFORMANCE_OBSERVATIONS", "").strip()
    return Path(raw) if raw else None


def run_id() -> str:
    """The id of this run, which every record of it carries."""
    return ambient("OTTO_CONFORMANCE_RUN", "").strip()


def write_record(directory: Path, record: Record) -> Path:
    """Write *record* to a file of its own: a second record of one item is kept beside the first."""
    identity = f"{record.behaviour} {record.item} {record.route}"
    digest = hashlib.sha256(identity.encode()).hexdigest()[:16]
    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{digest}-{worker}-{next(_COUNT)}.json"
    atomic_write_bytes(path, (json.dumps(asdict(record)) + "\n").encode(), follow_umask=True)
    return path


def read_records(directory: Path) -> "list[Record]":
    """Every record in *directory* and below it."""
    return [Record(**json.loads(path.read_text())) for path in sorted(directory.rglob("*.json"))]


def surface_for(contract: str) -> "Surface | None":
    """The row whose contract is the node id *contract*, or ``None`` for a test that is no row's."""
    return next((surface for surface in SURFACES if surface.contract == contract), None)


def contract_of(nodeid: str) -> str:
    """*nodeid* without its parametrization. At the FIRST ``[``: a cell's label has its own."""
    return nodeid.split("[", 1)[0]


def today() -> str:
    """The date, UTC, as every other stamp otto writes."""
    return datetime.now(tz=timezone.utc).date().isoformat()
