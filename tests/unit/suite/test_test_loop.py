"""``ensure`` and the per-test monitor events run on the loop the test body runs on (spec §6.4).

A converge opens host connections, and a connection belongs to the loop that
opened it. So whatever loop scope a test is pinned to, the converge runs on
that same loop, never on a fixture loop of otto's choosing.
"""

import pytest

from tests.unit.suite._inner import run_inner

pytest_plugins = ["pytester"]

_BODY = """
import asyncio, pytest
from otto import project
from otto.result import Result, Status

SEEN = {{}}

async def fake_ensure_installed(*, opts):
    SEEN["ensure"] = id(asyncio.get_running_loop())
    return Result(status=Status.Success, msg="installed")

project.ensure_installed = fake_ensure_installed
{mark}
@pytest.mark.ensure("installed")
async def test_x():
    assert SEEN["ensure"] == id(asyncio.get_running_loop())
"""


pytestmark = pytest.mark.usefixtures("_restore_ensure_installed")


@pytest.mark.parametrize("scope", ["function", "class", "module", "session"])
def test_ensure_converges_on_the_tests_own_loop(pytester, otto_plugins, scope):
    mark = f"pytestmark = pytest.mark.asyncio(loop_scope={scope!r})"
    run_inner(pytester, otto_plugins, test_e=_BODY.format(mark=mark)).assert_outcomes(passed=1)


def test_ensure_in_a_class_pinned_to_its_own_loop_converges_there(pytester, otto_plugins):
    """The unpinned default (the session loop) is covered in test_session_loop_default.py."""
    body = _BODY.format(mark="").replace(
        '@pytest.mark.ensure("installed")\nasync def test_x():\n',
        "@pytest.mark.asyncio(loop_scope='class')\nclass TestPlain:\n"
        '    @pytest.mark.ensure("installed")\n    async def test_x(self):\n    ',
    )
    run_inner(pytester, otto_plugins, test_c=body).assert_outcomes(passed=1)


@pytest.mark.filterwarnings("ignore::pytest.PytestDeprecationWarning")
def test_the_deprecated_scope_keyword_still_picks_the_loop(pytester, otto_plugins):
    """pytest-asyncio still honours ``asyncio(scope=...)``, so otto reads it too."""
    mark = "pytestmark = pytest.mark.asyncio(scope='module')"
    run_inner(pytester, otto_plugins, test_e=_BODY.format(mark=mark)).assert_outcomes(passed=1)


def test_a_sync_test_converges_on_the_default_fixture_loop(pytester, otto_plugins):
    """A sync test has no loop; its converge runs on the session loop, like an unpinned fixture."""
    body = _BODY.replace(
        'async def test_x():\n    assert SEEN["ensure"] == id(asyncio.get_running_loop())',
        "def test_x(_session_scoped_runner):\n"
        '    assert SEEN["ensure"] == id(_session_scoped_runner.get_loop())',
    ).format(mark="")
    run_inner(pytester, otto_plugins, test_s=body).assert_outcomes(passed=1)


def test_plain_functions_get_a_banner_and_monitor_events(pytester, otto_plugins_with_monitor):
    plugins, events = otto_plugins_with_monitor
    result = run_inner(pytester, plugins, test_p="async def test_plain():\n    pass\n")
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["*=== test_plain ===*"])
    labels = [e.label for e in events()]
    assert labels == ["test_p.test_plain: start", "test_p.test_plain: pass"]


def test_class_tests_keep_the_class_name_and_record_a_failure(pytester, otto_plugins_with_monitor):
    plugins, events = otto_plugins_with_monitor
    result = run_inner(
        pytester,
        plugins,
        test_k=(
            "class TestRouter:\n"
            "    async def test_up(self):\n"
            "        pass\n"
            "    def test_down(self):\n"
            "        assert False\n"
        ),
    )
    result.assert_outcomes(passed=1, failed=1)
    from otto.models.monitor import AUTO_EVENT_COLORS

    assert [(e.label, e.color) for e in events()] == [
        ("TestRouter.test_up: start", AUTO_EVENT_COLORS["start"]),
        ("TestRouter.test_up: pass", AUTO_EVENT_COLORS["pass"]),
        ("TestRouter.test_down: start", AUTO_EVENT_COLORS["start"]),
        ("TestRouter.test_down: fail", AUTO_EVENT_COLORS["fail"]),
    ]
    # The lifecycle colours are the registry's presets, resolved by id.
    from otto.models.monitor import LIFECYCLE_COLOR_IDS, preset_hex
    from otto.monitor import events as monitor_events

    assert {k: preset_hex(v) for k, v in LIFECYCLE_COLOR_IDS.items()} == AUTO_EVENT_COLORS
    # The monitor package re-exports the registry's map, never a second copy.
    assert monitor_events.AUTO_EVENT_COLORS is AUTO_EVENT_COLORS
    # ...and the dashes are the registry's, by the same phase/outcome keys.
    from otto.models.monitor import LIFECYCLE_DASHES

    assert [(e.label, e.dash) for e in events()] == [
        ("TestRouter.test_up: start", LIFECYCLE_DASHES["start"]),
        ("TestRouter.test_up: pass", LIFECYCLE_DASHES["pass"]),
        ("TestRouter.test_down: start", LIFECYCLE_DASHES["start"]),
        ("TestRouter.test_down: fail", LIFECYCLE_DASHES["fail"]),
    ]


class _LoopRecordingCollector:
    """A monitor collector double that records the loop each event was added on."""

    def __init__(self) -> None:
        self.events: list[tuple[str, int]] = []
        self.body_loop: int | None = None

    async def add_event(self, label: str, **_: object) -> None:
        import asyncio

        self.events.append((label, id(asyncio.get_running_loop())))


_EVENTS_BODY = """
import asyncio, pytest
from otto.suite.plugin import otto_plugin_key

{mark}

async def test_x(request):
    request.config.stash[otto_plugin_key].session_monitor_collector.body_loop = id(
        asyncio.get_running_loop()
    )
"""


@pytest.mark.parametrize("scope", [None, "function", "class", "module", "session"])
def test_monitor_events_are_added_on_the_tests_own_loop(pytester, otto_plugins, scope):
    """``None`` is an unpinned test, on otto test's default session loop."""
    collector = _LoopRecordingCollector()
    otto_plugins[0].session_monitor_collector = collector
    mark = "" if scope is None else f"pytestmark = pytest.mark.asyncio(loop_scope={scope!r})"
    run_inner(pytester, otto_plugins, test_m=_EVENTS_BODY.format(mark=mark)).assert_outcomes(
        passed=1
    )
    assert collector.body_loop is not None
    assert collector.events == [
        ("test_m.test_x: start", collector.body_loop),
        ("test_m.test_x: pass", collector.body_loop),
    ]


class _DyingCollector:
    """A monitor collector double whose ``run`` dies on its first tick."""

    async def run(self, *, interval: object) -> None:
        raise RuntimeError("collector died")

    async def add_event(self, label: str, **_: object) -> None:
        pass


_DYING_BODY = """
import asyncio
import logging

import pytest

SAID = []


class _Keep(logging.Handler):
    def emit(self, record):
        SAID.append(record.getMessage())


@pytest.fixture(scope="module", autouse=True)
def _otto_records():
    # caplog holds none of otto's records under otto test; read them off the
    # otto logger directly, from before class setup (where the task may die).
    keep = _Keep()
    logging.getLogger("otto").addHandler(keep)
    yield
    logging.getLogger("otto").removeHandler(keep)


class TestMonitored:
    async def test_x(self):
        await asyncio.sleep(0.05)
        assert any("collection stopped" in m and "collector died" in m for m in SAID)
"""


def test_a_class_s_monitor_task_that_dies_is_logged_while_the_class_runs(pytester, otto_plugins):
    """``otto test --monitor`` collects per class in a task gathered only at class teardown.

    A collector that dies mid-class used to stay silent until then: the
    dashboard and the archive simply stopped. The error is logged the moment
    the task dies, while the class's own tests still run.
    """
    otto_plugins[0].session_monitor_collector = _DyingCollector()
    otto_plugins[0].class_monitor_interval = lambda: 0.01
    run_inner(pytester, otto_plugins, test_m=_DYING_BODY).assert_outcomes(passed=1)
