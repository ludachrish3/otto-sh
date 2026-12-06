"""A person-typed host selection that matches nothing is refused by its caller.

The fleet walk itself yields nothing on an empty selection (``allow_empty``
defaults to True); each surface whose selection a person typed -- the
``[coverage].hosts`` regex, ``otto monitor --hosts`` / ``--monitor-hosts`` --
passes ``allow_empty=False`` and keeps its own refusal. These tests drive the
REAL walk over a real lab to an empty selection (no faked raise), so they fail
if a site stops asking for the refusal.
"""

import logging
from unittest.mock import MagicMock

import pytest

from otto.config.project import Project
from otto.config.scope import EmptySelectionError
from otto.context import OttoContext, reset_context, set_context
from otto.coverage.errors import NoCoverageHostsError
from otto.labs.loader import Lab
from tests._fixtures.bootstrap_seam import patch_bootstrap
from tests._fixtures.project_scaffold import make_project
from tests.conftest import make_host

PATTERN = "nothing-.*"
MESSAGE = f"pattern '{PATTERN}' fullmatches none of the 2 host(s)"


@pytest.fixture
def real_lab():
    """A real context over two hosts; no pattern here matches either."""
    lab = Lab(name="t")
    lab.hosts = {name: make_host(name) for name in ("test1", "test2")}
    token = set_context(OttoContext(lab=lab))
    yield lab
    reset_context(token)


def _project(tmp_path, hosts=PATTERN):
    project = MagicMock()
    project.root = tmp_path
    project.name = "proj"
    project.settings = {"coverage": {"hosts": hosts, "tiers": {}}}
    return project


@pytest.mark.asyncio
async def test_clean_refuses_a_selector_matching_nothing(real_lab, tmp_path):
    from otto.coverage.collect import clean_coverage

    with pytest.raises(NoCoverageHostsError, match="nothing to clean") as excinfo:
        await clean_coverage(projects=[_project(tmp_path)])
    assert MESSAGE in str(excinfo.value)
    assert isinstance(excinfo.value.__cause__, EmptySelectionError)


@pytest.mark.asyncio
async def test_collect_refuses_a_selector_matching_nothing(real_lab, tmp_path):
    from otto.coverage.collect import collect_coverage

    with pytest.raises(EmptySelectionError) as excinfo:
        await collect_coverage(tmp_path / "cov", projects=[_project(tmp_path)])
    assert MESSAGE in str(excinfo.value)


@pytest.mark.asyncio
async def test_get_refuses_a_selector_matching_nothing(real_lab, tmp_path):
    from otto.coverage.get import get_coverage

    with pytest.raises(NoCoverageHostsError) as excinfo:
        await get_coverage(projects=[_project(tmp_path)])
    assert MESSAGE in str(excinfo.value)
    assert isinstance(excinfo.value.__cause__, EmptySelectionError)


def test_detect_for_lab_refuses_a_selector_matching_nothing(real_lab, tmp_path):
    from otto.coverage.instrumentation import detect_for_lab

    with pytest.raises(EmptySelectionError) as excinfo:
        detect_for_lab([_project(tmp_path)])
    assert MESSAGE in str(excinfo.value)


def test_ctx_cov_warns_and_is_false_for_a_selector_matching_nothing(
    real_lab, tmp_path, monkeypatch, caplog
):
    # A real project declaring a fleet of interest, so the walk reaches the
    # selector instead of the scope gate.
    root = make_project(
        tmp_path / "proj",
        name="proj",
        extra=(
            '[project]\nlab_patterns = [".*"]\nhost_patterns = [".*"]\n\n'
            f'[coverage]\nhosts = "{PATTERN}"\n'
        ),
    )
    patch_bootstrap(monkeypatch, [Project(root=root)])
    with caplog.at_level(logging.WARNING, logger="otto.context"):
        assert OttoContext(lab=real_lab).cov is False
    warned = [r.getMessage() for r in caplog.records if "detection failed" in r.getMessage()]
    assert len(warned) == 1
    assert "fullmatches none of the 2 host(s)" in warned[0]


def test_select_monitor_hosts_refuses_a_pattern_matching_nothing(real_lab, monkeypatch):
    from otto.monitor.live import select_monitor_hosts

    patch_bootstrap(monkeypatch, [])
    with pytest.raises(EmptySelectionError) as excinfo:
        select_monitor_hosts(pattern=PATTERN)
    assert MESSAGE in str(excinfo.value)


@pytest.mark.asyncio
async def test_monitor_hosts_matching_nothing_stops_a_pytest_run(real_lab, monkeypatch):
    from _pytest.outcomes import Exit

    from otto.suite.plugin import OttoPlugin

    patch_bootstrap(monkeypatch, [])
    plugin = OttoPlugin(monitor=True, monitor_hosts=PATTERN)
    gen = plugin._otto_session_monitor.__wrapped__(plugin)
    with pytest.raises(Exit) as excinfo:
        await gen.__anext__()
    assert excinfo.value.returncode == pytest.ExitCode.USAGE_ERROR
    assert excinfo.value.msg.startswith("--monitor-hosts: ")
    assert "fullmatches none of the 2 host(s)" in excinfo.value.msg
