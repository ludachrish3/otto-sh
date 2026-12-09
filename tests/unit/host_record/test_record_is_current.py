"""The committed record is what the code does, names no password, and has one file per scenario.

Regenerate it with ``uv run python -m tests.unit.host_record``.
"""

import pytest

from ._generate import (
    RECORD_DIR,
    STEPS_FILE,
    Generated,
    is_stale,
    read_steps,
)
from ._marks import GENERATION
from ._record import canonical
from .calls import calls_for
from .scenarios import scenarios

REGENERATE = "stale: regenerate with `uv run python -m tests.unit.host_record`"


@GENERATION
@pytest.mark.asyncio
@pytest.mark.parametrize("scenario_id", sorted(scenarios()))
async def test_the_committed_record_is_what_the_code_does(scenario_id):
    record = await Generated(None, cached=True)(scenario_id)
    assert not is_stale(RECORD_DIR, scenario_id, record, read_steps(RECORD_DIR)), REGENERATE


def _passwords() -> set[str]:
    found: set[str] = set()
    for scenario in scenarios().values():
        variants = {"base"} | {kind.variant for kind in scenario.kinds}
        for variant in variants:
            found.update(scenario.build_world(variant).passwords.values())
        found.update(password for password, _name in scenario.secrets)
        for call in calls_for(scenario):
            found.update(password for password, _name in call.secrets)
    return found


def test_no_record_names_a_password():
    passwords = _passwords()
    assert passwords
    named = {
        path.name: sorted(p for p in passwords if p in path.read_text(encoding="utf-8"))
        for path in RECORD_DIR.glob("*.json")
    }
    assert {name: found for name, found in named.items() if found} == {}


def test_every_scenario_has_a_record_file_and_no_file_is_an_orphan():
    on_disk = {path.name for path in RECORD_DIR.iterdir()}
    wanted = {f"{scenario_id}.json" for scenario_id in scenarios()} | {STEPS_FILE}
    assert on_disk == wanted


def test_the_steps_table_is_written_exactly_as_the_generator_writes_it():
    """Byte for byte: a hand-edited table with equal content is still a different file."""
    table = read_steps(RECORD_DIR)
    text = (RECORD_DIR / STEPS_FILE).read_text(encoding="utf-8")
    assert text == (canonical(table) if table else "{}\n"), REGENERATE
