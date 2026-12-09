"""Every step that carries a payload says what it carried, and no other step does."""

from typing import Any

from ._breaks import CARRIAGE_STEPS as CARRYING
from ._record import GET, PUT
from ._store import RECORD_DIR, read_steps


def _steps(obj: Any) -> list[dict[str, Any]]:
    if isinstance(obj, dict):
        found = [obj] if "step" in obj else []
        return found + [s for v in obj.values() for s in _steps(v)]
    if isinstance(obj, list):
        return [s for v in obj for s in _steps(v)]
    return []


def test_every_carriage_step_states_its_path_and_direction_and_no_other_step_does():
    steps = _steps(read_steps(RECORD_DIR))
    carried = [s for s in steps if s["step"] in CARRYING]
    assert {s["step"] for s in carried} == CARRYING
    for step in carried:
        assert set(step["carries"]) == {"path", "direction"}, step
        assert step["carries"]["direction"] in (PUT, GET), step
        assert step["carries"]["path"], step
        assert step.get("as"), step  # the account the carrying end runs as
    assert [s for s in steps if s["step"] not in CARRYING and "carries" in s] == []
