"""The plugins of ``otto test``'s inner pytest session do not depend on the environment.

Two ways the environment used to decide them:

- pytest-cov is a development dependency. The inner session blocked it with
  pytest-cov's own ``--no-cov``, which pytest cannot parse without the
  plugin, so every session died with a usage error wherever it was not
  installed (#593). It is blocked with pytest's ``-p no:pytest_cov`` now.
- pytest-asyncio, pytest-timeout and pytest-randomly are runtime
  dependencies, but they reached the session only through pytest's plugin
  autoload. With ``PYTEST_DISABLE_PLUGIN_AUTOLOAD`` set, ``--randomly-seed``
  was a usage error, and a ``--no-random`` run silently dropped
  ``asyncio_mode`` and ``timeout_method``. otto names the three with ``-p``
  now, and switches the autoload off itself (#2007): the variable no longer
  changes what the session loads.

The dev venv carries pytest-cov, so these tests block it through
``PYTEST_ADDOPTS``, which is how pytest sees an environment without it. The
release check against a wheel installed with runtime dependencies only is
``nox -s wheel_smoke``.
"""

import os
import subprocess
from pathlib import Path

import pytest

from tests.e2e._otto_subprocess import otto_subprocess_env, run_otto
from tests.e2e._selection_fixtures import make_selection_project

pytestmark = pytest.mark.hostless

_SUITE = """\
import asyncio

import pytest


def test_inner_session_plugins(request):
    plugins = request.config.pluginmanager
    assert not plugins.has_plugin("pytest_cov")
    assert plugins.has_plugin("asyncio")
    assert plugins.has_plugin("timeout")


async def test_async():
    await asyncio.sleep(0)


@pytest.mark.timeout(1)
def test_times_out():
    import time

    time.sleep(30)
"""

_WITHOUT_PYTEST_COV = {"PYTEST_ADDOPTS": "-p no:tach -p no:pytest_cov"}

_ENVS = pytest.mark.parametrize(
    "extra_env",
    [_WITHOUT_PYTEST_COV, None],
    ids=["pytest-cov-absent", "pytest-cov-installed"],
)


def _run(
    tmp_path: Path, argv: list[str], extra_env: dict[str, str] | None
) -> subprocess.CompletedProcess[str]:
    project = make_selection_project(tmp_path, suite_src=_SUITE)
    return run_otto(argv, xdir=tmp_path, roots=project, lab="unix", extra_env=extra_env)


@_ENVS
def test_list_tests(tmp_path: Path, extra_env: dict[str, str] | None) -> None:
    """--list-tests collects, whatever pytest's environment."""
    r = _run(tmp_path, ["test", "--list-tests"], extra_env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "test_inner_session_plugins" in r.stdout


@_ENVS
@pytest.mark.parametrize("order", [["--seed", "7"], ["--no-random"]], ids=["seeded", "no-random"])
def test_run(tmp_path: Path, extra_env: dict[str, str] | None, order: list[str]) -> None:
    """A run has otto's runtime plugins and not pytest-cov, whatever pytest's environment."""
    r = _run(
        tmp_path,
        ["test", "test_inner_session_plugins", "test_async", "--no-cov", *order],
        extra_env,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "2 passed" in r.stdout


@_ENVS
def test_timeout_marker_fires(tmp_path: Path, extra_env: dict[str, str] | None) -> None:
    """@pytest.mark.timeout interrupts a test, whatever pytest's environment."""
    r = _run(tmp_path, ["test", "test_times_out", "--no-cov", "--no-random"], extra_env)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "Timeout" in r.stdout
    assert "1 failed" in r.stdout


# ── the plugins otto keeps out, by every route it closes ─────────────────────
#
# Stand-ins for tach and pytest-cov, first on the child's PYTHONPATH: each
# package marks a file when it is imported, and none has tach's native
# extension, which must never load in a test process (#193).

_MARK = "import os, pathlib\n\npathlib.Path(os.environ['OTTO_KEPT_OUT_MARKS'], {!r}).touch()\n"

_KEPT_OUT_PACKAGES = {
    "tach/__init__.py": _MARK.format("tach"),
    "tach/pytest_plugin.py": "",
    "pytest_cov/__init__.py": _MARK.format("pytest_cov"),
    "pytest_cov/plugin.py": "",
    "otto_kept_out_dependent.py": "pytest_plugins = ['pytest_cov.plugin']\n",
}

_PASSES = "def test_passes():\n    pass\n"


@pytest.mark.parametrize(
    ("env", "conftest", "setting"),
    [
        ({"PYTEST_PLUGINS": "tach.pytest_plugin"}, None, None),
        ({"PYTEST_PLUGINS": "tach"}, None, None),
        ({"PYTEST_PLUGINS": "pytest_cov.plugin"}, None, None),
        ({"PYTEST_PLUGINS": "pytest_cov"}, None, None),
        ({}, "pytest_plugins = ['tach.pytest_plugin']\n", None),
        ({}, "pytest_plugins = ['pytest_cov.plugin']\n", None),
        ({}, None, "otto_kept_out_dependent"),
    ],
    ids=[
        "env-tach-module",
        "env-tach",
        "env-pytest-cov-module",
        "env-pytest-cov",
        "conftest-tach-module",
        "conftest-pytest-cov-module",
        "a-named-plugin-declaring-pytest-cov",
    ],
)
def test_a_kept_out_plugin_is_not_imported_by_any_closed_route(
    tmp_path: Path, env: dict[str, str], conftest: str | None, setting: str | None
) -> None:
    """tach and pytest-cov stay out of the session, named by entry point or by module."""
    site = tmp_path / "site"
    for rel, text in _KEPT_OUT_PACKAGES.items():
        (site / rel).parent.mkdir(parents=True, exist_ok=True)
        (site / rel).write_text(text)
    marks = tmp_path / "marks"
    marks.mkdir()
    project = make_selection_project(tmp_path, suite_src=_PASSES)
    if conftest is not None:
        (project / "tests" / "conftest.py").write_text(conftest)
    if setting is not None:
        settings = project / ".otto" / "settings.toml"
        settings.write_text(f'pytest_plugins = ["{setting}"]\n' + settings.read_text())
    base = otto_subprocess_env(roots=project)["PYTHONPATH"]
    r = run_otto(
        ["test", "test_passes", "--no-cov"],
        xdir=tmp_path,
        roots=project,
        lab="unix",
        extra_env={
            **env,
            "PYTEST_ADDOPTS": "",
            "PYTHONPATH": os.pathsep.join([str(site), base]),
            "OTTO_KEPT_OUT_MARKS": str(marks),
        },
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert sorted(p.name for p in marks.iterdir()) == []
