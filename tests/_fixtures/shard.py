"""One shard of a nightly lane: ``i/n``, a round robin, and every case in exactly one shard.

Nightly splits its long lanes into ``n`` parallel jobs, so each fits its job's
bound. The probe-line cut sweep shards its cases (``CUT_SWEEP_SHARD``,
``tests/cut_sweep``) and the test-isolation guard shards its files
(``--unit-repeat-shard``, ``tests/unit/conftest.py``). Both read the same
``i/n`` spec and take the same round robin, here, and
:func:`workflow_specs` reads the specs a nightly job's matrix passes.
"""

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol, TypeVar

from tests._fixtures.gha_matrix import matrix_rows, render

T = TypeVar("T")


class _InAFile(Protocol):
    """An item that lives in one file: a ``pytest.Item`` (its ``path``)."""

    @property
    def path(self) -> Path: ...


ItemT = TypeVar("ItemT", bound=_InAFile)


def shard(cases: Sequence[T], spec: "str | None", env: str) -> list[T]:
    """The cases of shard *spec* (``i/n``): every ``n``-th, from the ``i``-th; all when unset.

    A round robin over *cases* in their given order, so the shards are
    balanced across whatever the order groups and every case is in exactly one
    shard. *env* names the variable *spec* came from, for the refusal.
    """
    if not spec:
        return list(cases)
    index, _, count = spec.partition("/")
    refused = ValueError(f"{env}={spec!r}: want i/n with 1 <= i <= n")
    try:
        i, n = int(index), int(count)
    except ValueError:
        raise refused from None
    if not 1 <= i <= n:
        raise refused
    return list(cases[i - 1 :: n])


def shard_by_file(
    items: Sequence[ItemT], spec: "str | None", env: str
) -> "tuple[list[ItemT], list[ItemT]]":
    """*items* split into (kept, dropped) by shard *spec*, whole files at a time.

    The files are the items' distinct ``path`` attributes, sorted, and
    :func:`shard` takes its round robin over them. So every item of a file
    lands in the same shard, in its collected order, and every file is in
    exactly one shard. Unset, every item is kept.
    """
    if not spec:
        return list(items), []
    files = set(shard(sorted({item.path for item in items}), spec, env))
    kept = [item for item in items if item.path in files]
    dropped = [item for item in items if item.path not in files]
    return kept, dropped


def workflow_specs(job: "dict[str, Any]", setting: str) -> list[str]:
    """The shard spec each matrix row of workflow *job* passes, in row order.

    *setting* is how the job spells it, ``CUT_SWEEP_SHARD=`` or
    ``--unit-repeat-shard=``. Each row's steps, rendered for the row, must
    pass it exactly once.
    """
    pattern = re.compile(re.escape(setting) + r"(\S+)")
    specs = []
    for row in matrix_rows(job):
        runs = [render(step["run"], row) for step in job["steps"] if "run" in step]
        found = [spec for run in runs for spec in pattern.findall(run)]
        assert len(found) == 1, (row, found)
        specs.append(found[0])
    return specs
