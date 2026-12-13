"""A repeated test must observe a new execution, even on the same worker."""

from importlib import import_module

import pytest

from tests.unit.suite._inner import INNER_ARGS

pytest_plugins = ["pytester"]


@pytest.mark.parametrize("count", [1, 3])
def test_measurements_are_shared_only_in_an_ordinary_run(pytester, monkeypatch, count):
    matrix = import_module("tests.unit.test_support_matrix")
    names = import_module("tests.unit.cli.test_names_consumer")
    budget = import_module("tests.unit.import_budget.test_import_budget")

    calls = {"budget": 0, "completion": 0, "conformance": 0}
    real = budget.harness.measure_surface

    def measure(surface):
        calls["budget"] += 1
        return real(surface)

    def tab(env, line):
        calls["completion"] += 1
        return ["right" if calls["completion"] == 1 else "wrong"]

    def conformance(*args, **kwargs):
        calls["conformance"] += 1
        return ["cell"], [{"id": calls["conformance"]}]

    monkeypatch.setattr(budget.harness, "measure_surface", measure)
    monkeypatch.setattr(names, "typer_tab", tab)
    monkeypatch.setattr(matrix, "_run_conformance", conformance)
    pytester.makepyfile(
        """
        import pytest
        from tests.unit.import_budget.test_import_budget import harness, table_measurement
        from tests.unit.cli.test_names_consumer import warm_tab
        from tests.unit.test_support_matrix import _four_endings_session, four_endings

        @pytest.fixture(scope="module")
        def shim_world(tmp_path_factory):
            return {}, tmp_path_factory.getbasetemp() / "absent"

        def test_first(table_measurement, warm_tab, four_endings):
            assert table_measurement(harness.surface_by_key("import_otto"))["count"] > 0
            assert warm_tab("same") == ["right"]
            assert four_endings[1][0]["id"] == 1

        def test_second(table_measurement, warm_tab, four_endings):
            test_first(table_measurement, warm_tab, four_endings)
        """
    )
    args = [] if count == 1 else [f"--count={count}", "-k", "first"]
    result = pytester.runpytest_inprocess(*INNER_ARGS, *args)
    assert calls == dict.fromkeys(calls, count)
    result.assert_outcomes(passed=2 if count == 1 else 1, failed=count - 1)
