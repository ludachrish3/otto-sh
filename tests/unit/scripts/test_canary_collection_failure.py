"""The canary's rung 4 may fail on 3.15 only for the missing Jsonnet binding.

``scripts/canary_collection_failure.py`` reads rung 4's log (the hostless
suite's collection) when nightly expects the climb to stop at rung 3: that stop
is the "no Jsonnet binding" error and nothing else. Any other collection failure
is red, so it cannot hide behind the expected one.
"""

from pathlib import Path

import pytest

from otto.templating.binding import NO_BINDING_PREFIX
from scripts import canary_collection_failure as ccf

_EXPECTED = f"""\
ImportError while loading conftest '/w/tests/conftest.py'.
tests/conftest.py:2085: in <module>
    **{{b: _zephyr_kit(b) for b in EMBEDDED_BACKENDS}},
          ^^^^^^^^^^^^^^
src/otto/labs/documents.py:396: in rendered_data
    raise LabRepositoryError(
E   otto.labs.errors.LabRepositoryError: Lab file '/w/tests/_fixtures/lab_data/tech1/lab.jsonnet' \
could not be rendered: {NO_BINDING_PREFIX} Linux aarch64 (Python 3.15): otto renders templates \
with `gojsonnet`, which is not installed here.
"""
"""What pytest prints on Python 3.15 without a binding, its middle frames cut."""


def _verdict(tmp_path: Path, text: str) -> "str | None":
    log = tmp_path / "rung4.log"
    log.write_text(text)
    return ccf.unexpected(log)


def test_the_products_no_binding_error_is_the_expected_stop(tmp_path):
    assert _verdict(tmp_path, _EXPECTED) is None


def test_the_phrase_is_the_products_own_text():
    from otto.templating.binding import _unavailable_message

    assert _unavailable_message().startswith(NO_BINDING_PREFIX)


@pytest.mark.parametrize(
    ("log", "fragment"),
    [
        pytest.param("", "names no failure", id="empty"),
        pytest.param("E   ModuleNotFoundError: No module named 'foo'\n", "'foo'", id="other"),
        pytest.param(
            f"{_EXPECTED}ERROR tests/unit/x.py - ImportError: cannot import name 'y'\n",
            "name 'y'",
            id="expected-plus-another-collection-error",
        ),
        pytest.param(
            f"{_EXPECTED}E   SyntaxError: invalid syntax\n",
            "SyntaxError",
            id="expected-plus-syntax",
        ),
        pytest.param(f"{_EXPECTED}E   AssertionError\n", "AssertionError", id="no-message"),
        pytest.param("ERROR: file or directory not found: x\n", "not found", id="usage"),
    ],
)
def test_any_other_collection_failure_is_unexpected(tmp_path, log, fragment):
    verdict = _verdict(tmp_path, log)
    assert verdict is not None
    assert fragment in verdict


def test_main_exits_0_for_the_expected_stop_and_1_otherwise(tmp_path, capsys):
    good = tmp_path / "good.log"
    good.write_text(_EXPECTED)
    bad = tmp_path / "bad.log"
    bad.write_text("E   KeyError: 'x'\n")
    assert ccf.main([str(good)]) == 0
    assert ccf.main([str(bad)]) == 1
    assert "KeyError" in capsys.readouterr().out
    assert ccf.main([]) == 2


def test_nightly_checks_rung_4s_log_while_it_expects_the_stop_at_rung_3():
    from tests._fixtures.paths import CHECKOUT_ROOT

    text = (CHECKOUT_ROOT / ".github" / "workflows" / "nightly.yml").read_text()
    assert "python -m scripts.canary_collection_failure rung4.log" in text
    assert '[ "$CANARY_EXPECTED_RUNG" -eq 3 ]' in text
