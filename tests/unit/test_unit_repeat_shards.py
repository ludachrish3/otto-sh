"""Nightly's test-isolation guard runs in shards of whole files: none dropped, none run twice.

``unit-repeat`` runs the ``tests_unit_repeat`` session as parallel jobs, each
over every ``n``-th file of ``tests/unit`` (``--unit-repeat-shard=i/n``, an
option ``tests/unit/conftest.py`` adds), so each job fits its bound.
"""

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.shard import shard_by_file, workflow_specs
from tests.unit.conftest import UNIT_REPEAT_SHARD_OPTION

pytestmark = pytest.mark.interpreter_agnostic

_NIGHTLY = CHECKOUT_ROOT / ".github/workflows/nightly.yml"


def _nightly_specs() -> list[str]:
    """The shard each of nightly's ``unit-repeat`` jobs passes, in matrix order."""
    job = yaml.safe_load(_NIGHTLY.read_text())["jobs"]["unit-repeat"]
    return workflow_specs(job, f"{UNIT_REPEAT_SHARD_OPTION}=")


@dataclass(frozen=True)
class _Item:
    path: Path
    name: str


def _items() -> list[_Item]:
    """Seven files of unequal length, in collected order."""
    return [
        _Item(Path(f"tests/unit/test_{file}.py"), f"case{n}")
        for file in "gabfced"
        for n in range(1 + ord(file) % 3)
    ]


def test_the_nightly_shards_partition_the_files_whole():
    items = _items()
    shards = [shard_by_file(items, spec, UNIT_REPEAT_SHARD_OPTION) for spec in _nightly_specs()]
    for kept, dropped in shards:
        assert sorted(kept + dropped, key=items.index) == items
        assert kept == [item for item in items if item in kept]  # collected order kept
        assert not {item.path for item in kept} & {item.path for item in dropped}
    every = [item for kept, _ in shards for item in kept]
    assert sorted(every, key=items.index) == items  # union, no repeats
    files = [len({item.path for item in kept}) for kept, _ in shards]
    assert max(files) - min(files) <= 1


def test_a_shard_holds_the_same_files_whatever_order_they_were_collected_in():
    """Each job collects in its own random order (pytest-randomly): the split cannot follow it."""
    items = _items()
    shuffled = items[3:][::-1] + items[:3]  # a first-seen file order unlike the collected one
    for spec in _nightly_specs():
        kept, _ = shard_by_file(items, spec, UNIT_REPEAT_SHARD_OPTION)
        again, _ = shard_by_file(shuffled, spec, UNIT_REPEAT_SHARD_OPTION)
        assert {item.path for item in again} == {item.path for item in kept}


def test_no_shard_keeps_every_item():
    assert shard_by_file(_items(), None, UNIT_REPEAT_SHARD_OPTION) == (_items(), [])


@pytest.mark.parametrize("spec", ["0/4", "5/4", "1/0", "2", "a/4"])
def test_a_malformed_shard_or_one_outside_its_count_is_refused(spec):
    with pytest.raises(ValueError, match=UNIT_REPEAT_SHARD_OPTION):
        shard_by_file(_items(), spec, UNIT_REPEAT_SHARD_OPTION)


def _collect(*args: str) -> subprocess.CompletedProcess[str]:
    """A ``--collect-only`` child, repeated as the session repeats."""
    argv = [sys.executable, "-m", "pytest", "--collect-only", "-q", "-o", "addopts=-p no:tach"]
    env = {name: value for name, value in os.environ.items() if not name.startswith("PYTEST_")}
    return subprocess.run(
        [*argv, "-p", "no:randomly", "--count=2", "--repeat-scope=session", *args],
        cwd=CHECKOUT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _collected(*args: str) -> "tuple[list[str], int]":
    """The ``tests/unit/docs`` node ids a child keeps, and the number it reports deselected."""
    completed = _collect(*args, "tests/unit/docs")
    assert completed.returncode == 0, completed.stdout[-2000:] + completed.stderr[-2000:]
    ids = [line for line in completed.stdout.splitlines() if "::" in line]
    deselected = re.search(r"\((\d+) deselected\)", completed.stdout)
    return ids, int(deselected.group(1)) if deselected else 0


def test_the_unit_conftest_keeps_only_its_shards_files():
    every, none = _collected()
    assert none == 0
    shards = [_collected(f"{UNIT_REPEAT_SHARD_OPTION}={i}/2") for i in (1, 2)]
    ids = [shard_ids for shard_ids, _ in shards]
    assert sorted(ids[0] + ids[1]) == sorted(every)
    assert ids[0]
    assert ids[1]
    for (_, deselected), other in zip(shards, reversed(ids), strict=True):
        assert deselected == len(other)  # reported, not dropped silently
    files = [{nodeid.partition("::")[0] for nodeid in shard_ids} for shard_ids in ids]
    assert not files[0] & files[1]


def test_a_malformed_shard_is_a_usage_error():
    completed = _collect(f"{UNIT_REPEAT_SHARD_OPTION}=5/4", "tests/unit/docs")
    assert completed.returncode == pytest.ExitCode.USAGE_ERROR, completed.stdout[-2000:]
    assert UNIT_REPEAT_SHARD_OPTION in completed.stderr


def test_the_workflow_runs_every_shard():
    specs = _nightly_specs()
    assert len(specs) > 1
    assert specs == [f"{i}/{len(specs)}" for i in range(1, len(specs) + 1)]
