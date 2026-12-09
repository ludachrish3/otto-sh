"""Every test of the package runs on the virtual clock unless it says otherwise."""

from collections.abc import Iterator

import pytest

from . import _generate
from ._install import REAL_TIME_ENV
from ._marks import GENERATION, GENERATION_SECONDS, LANE


@pytest.fixture(autouse=True)
def _virtual_time() -> Iterator[None]:
    """An exported ``OTTO_HOST_RECORD_REAL_TIME`` would make every wait real; a test that
    needs the real clock sets it itself.

    A context of its own, not the shared ``monkeypatch``: an autouse fixture that asked
    for the shared one would make it every test's first fixture, and so its last to unwind.
    """
    with pytest.MonkeyPatch.context() as patch:
        patch.delenv(REAL_TIME_ENV, raising=False)
        yield


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """From membership of the generation group (``_marks``): the lane marker, and the time
    a whole generation may take. First, so ``-m`` selects on the marker it adds.

    The first of them to run on a worker makes every scenario it reads, and no test
    knows whether it is the first; a test that states a timeout of its own keeps it.
    """
    group = GENERATION.mark.args[0]
    for item in items:
        if not any(group in mark.args for mark in item.iter_markers("xdist_group")):
            continue
        item.add_marker(getattr(pytest.mark, LANE))
        if item.get_closest_marker("timeout") is None:
            item.add_marker(pytest.mark.timeout(GENERATION_SECONDS))


@pytest.fixture(autouse=True)
def _generation_only_in_its_lane(request: pytest.FixtureRequest) -> Iterator[None]:
    """A test outside the generation group may not make a scenario: ``collect`` refuses."""
    if request.node.get_closest_marker(LANE) is not None:
        yield
        return
    _generate.REFUSE_COLLECT = request.node.nodeid
    try:
        yield
    finally:
        _generate.REFUSE_COLLECT = None
