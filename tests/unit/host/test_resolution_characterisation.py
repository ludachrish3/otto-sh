"""What a host's declared values come to is what it was when it was recorded.

The cases, what is observed of each and how to record anew:
:mod:`tests.unit.host._resolution_corpus`.
"""

import json

import pytest

from otto.run_context import HOST_OVERRIDE_KEYS
from tests.unit.host._resolution_corpus import (
    GOLDEN,
    KINDS,
    OPTION_TABLES,
    cases,
    observe,
    register_extensions,
)

_OUTCOMES = json.loads(GOLDEN.read_text())["outcomes"]
_CASES = {case.id: case for case in cases()}


@pytest.mark.parametrize("name", sorted(_CASES))
def test_resolution_matches_the_golden(name):
    register_extensions()  # undone by the root conftest's _isolate_registries
    assert observe(_CASES[name]) == _OUTCOMES[name]


def test_the_golden_has_exactly_the_corpus():
    assert _CASES.keys() == _OUTCOMES.keys()


def test_the_corpus_reaches_every_stage():
    built = [seen for seen in _OUTCOMES.values() if "host" in seen]
    winners = [winner for seen in built for winner in seen["winners"]]
    for table in OPTION_TABLES:
        layers = {w.split(": ")[1].split(" (")[0] for w in winners if w.startswith(f"{table}.")}
        assert {"os profile", "lab data"} <= layers, table
    assert any(seen["preferred"] for seen in built)
    assert any("error" in seen for seen in _OUTCOMES.values())
    assert {name.split(":")[0] for name in _CASES} >= {*KINDS, "lab"}
    overridden = {key for case in _CASES.values() for key in case.overrides or {}}
    assert overridden == HOST_OVERRIDE_KEYS
    assert "error" in _OUTCOMES["console:nc-pinned"]
    assert _OUTCOMES["console:falls-back-from-nc"]["host"]["transfer"] == "shell (default)"
    assert _OUTCOMES["console:inherited-transfer"]["host"]["transfer"] == "sftp"
