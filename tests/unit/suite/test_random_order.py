"""``--random / --no-random`` and ``--seed``: what the runner hands pytest, and the reproduce line.

pytest-randomly is a runtime dependency, loaded by name: a ``run_tests``
with random order ON passes ``-p randomly`` and the seed, and OFF blocks it
with ``-p no:randomly``. The
runner passes ``--no-header``, which hides the plugin's own seed line, so
otto's plugin logs the effective seed itself, phrased as the ``otto test``
flag that reproduces the order.
"""

import logging
import sys
import textwrap

import pytest

from otto.suite.run import RunOptions, run_tests
from tests._fixtures.run_projects import DOUBLE_TEST_NAME


@pytest.fixture(autouse=True)
def _one_project(one_project_double):
    """Every run here selects the double's one test; the session itself is stubbed."""


@pytest.fixture
def captured_argv(monkeypatch):
    """Replace ``pytest.main`` with a recorder; the session never runs."""
    calls: list[list[str]] = []

    def fake_main(args, **_kw):
        calls.append(list(args))
        return 0

    monkeypatch.setattr("pytest.main", fake_main)
    return calls


def test_a_failed_tests_report_re_prints_no_captured_output(tmp_path, captured_argv):
    """otto's console printed every line live; the report adds no plain copy (#1622)."""
    run_tests(names=[DOUBLE_TEST_NAME], output_dir=tmp_path)
    (argv,) = captured_argv
    assert "--show-capture=no" in argv


class TestRunnerArgv:
    def test_default_is_random_on_a_seed_the_run_draws(self, tmp_path, captured_argv, caplog):
        """The run draws one seed and passes it to every session, so ``--seed N`` reproduces it."""
        with caplog.at_level(logging.INFO, logger="otto.suite.run"):
            run_tests(names=[DOUBLE_TEST_NAME], output_dir=tmp_path)
        (argv,) = captured_argv
        assert "no:randomly" not in argv
        [seed_arg] = [a for a in argv if a.startswith("--randomly-seed=")]
        seed = seed_arg.removeprefix("--randomly-seed=")
        [line] = [r.getMessage() for r in caplog.records if "seed" in r.getMessage()]
        assert f"reproduce with --seed {seed}" in line

    def test_no_random_unregisters_the_plugin(self, tmp_path, captured_argv):
        run_tests(
            names=[DOUBLE_TEST_NAME],
            output_dir=tmp_path,
            run_options=RunOptions(random_order=False),
        )
        (argv,) = captured_argv
        assert argv[argv.index("no:randomly") - 1] == "-p"
        assert not any(a.startswith("--randomly-seed") for a in argv)

    def test_seed_is_forwarded(self, tmp_path, captured_argv):
        run_tests(names=[DOUBLE_TEST_NAME], output_dir=tmp_path, run_options=RunOptions(seed=1234))
        (argv,) = captured_argv
        assert "--randomly-seed=1234" in argv
        assert "no:randomly" not in argv

    def test_run_options_defaults_mirror_the_cli(self):
        opts = RunOptions()
        assert opts.random_order is True
        assert opts.seed is None


def _write_suite(tmp_path, name):
    # Unique basename per test: both inner sessions run IN-PROCESS, and a
    # module already imported under one basename cannot be collected again
    # from a different directory ("import file mismatch"). Unique-per-test is
    # not enough on its own -- the same test running twice in one process gets
    # a fresh tmp_path under the same basename -- so _inner_session evicts the
    # module afterwards.
    suite = tmp_path / f"test_{name}.py"
    suite.write_text(
        textwrap.dedent(
            """
            def test_a():
                pass

            def test_b():
                pass
            """
        )
    )
    return suite


def _inner_session(suite_path, plugin, *, seed=None):
    """Run *suite_path* with *plugin* and otto's own plugins, in random order with *seed* given."""
    from otto.suite.run import ASYNCIO_LOOP_ARGS, _session_plugin_args

    try:
        return pytest.main(
            [
                "-s",
                "-p",
                "no:cacheprovider",
                *_session_plugin_args([], random_order=seed is not None),
                "--override-ini",
                "addopts=",
                "-o",
                "asyncio_mode=auto",
                *ASYNCIO_LOOP_ARGS,
                *([] if seed is None else [f"--randomly-seed={seed}"]),
                str(suite_path),
            ],
            plugins=[plugin],
        )
    finally:
        # This in-process pytest.main() imports the generated suite as a
        # top-level module keyed by stem. Evict it so a second run of this
        # test in the same process (the unit-repeat isolation lane runs
        # `pytest --count=2 --repeat-scope=session`) imports a fresh module
        # from its own tmp_path instead of hitting "import file mismatch".
        sys.modules.pop(suite_path.stem, None)


@pytest.mark.usefixtures("inner_pytest_env")
class TestSeedIsAnnounced:
    def test_random_run_logs_the_reproduce_flag(self, tmp_path, caplog):
        from otto.suite.plugin import OttoPlugin

        suite = _write_suite(tmp_path, "randorder_announced")
        with caplog.at_level(logging.INFO, logger="otto.suite.plugin"):
            rc = _inner_session(suite, OttoPlugin(), seed=4242)
        assert rc == 0
        lines = [r.getMessage() for r in caplog.records if "seed" in r.getMessage()]
        assert lines, "no seed line logged"
        assert "--seed 4242" in lines[0]

    def test_no_random_run_logs_nothing_about_a_seed(self, tmp_path, caplog):
        from otto.suite.plugin import OttoPlugin

        suite = _write_suite(tmp_path, "randorder_silent")
        with caplog.at_level(logging.INFO, logger="otto.suite.plugin"):
            rc = _inner_session(suite, OttoPlugin())
        assert rc == 0
        assert not [r for r in caplog.records if "seed" in r.getMessage()]
