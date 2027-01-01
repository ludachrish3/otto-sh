"""The expected results as a run applies them: real pytest sessions of a real contract module.

Each inner session collects ``tests/conformance/test_path_contract.py`` with the tree's own
conftest. A plugin gives it an expected result of its own and replaces two bodies, so what is
tested is the way from a test to its entry and the mark that comes of it: the contract is an
expected failure while exactly the parts of its entry fail, red when it passes or fails in
another way, and the control beside it is never marked.
"""

import subprocess
import sys

import pytest

from tests._fixtures.conformance_child import conformance_child_env
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.root_conftest_pytester import INNER_ARGS, outer_session_free_env

_ROW = "transfer-path-checksum"
_MODULE = "tests/conformance/test_path_contract.py"
_CONTRACT = "test_each_half_of_a_transfer_is_the_source"
_CONTROL = "test_control_a_byte_changed_on_one_side_is_refused"
_ENTRY = f"""\
[[{_ROW}.known_failure]]
issue = 7
says = "a get gives back nothing"
where = {{ host_class = ["local"] }}
fails = ["get"]
"""

_PLUGIN = f"""\
import functools


def pytest_configure(config):
    from tests.conformance import _expected, test_path_contract
    from tests.conformance._parts import parts_failed

    made = _expected.by_behaviour(_expected.load('''{_ENTRY}'''))
    _expected.entries = lambda: made

    def ends(name, parts):
        @functools.wraps(getattr(test_path_contract, name))
        async def body(**fixtures):
            if parts:
                raise parts_failed(*parts)("as the test says")

        setattr(test_path_contract, name, body)

    ends("{_CONTRACT}", CONTRACT_PARTS)
    ends("{_CONTROL}", ("get",))
"""


@pytest.mark.parametrize(
    ("parts", "ends"),
    [(("get",), "XFAIL"), ((), "FAILED"), (("put", "get"), "FAILED"), (("put",), "FAILED")],
)
def test_a_contract_is_an_expected_failure_by_exactly_its_parts(parts, ends, tmp_path):
    (tmp_path / "said_to_fail.py").write_text(_PLUGIN.replace("CONTRACT_PARTS", repr(parts)))
    env = outer_session_free_env(conformance_child_env())
    env["PYTHONPATH"] = f"{tmp_path}:{CHECKOUT_ROOT}"
    ran = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "said_to_fail", *INNER_ARGS, "-p", "no:randomly"]
        + ["--no-cov", "-n", "0", "-rA", f"--basetemp={tmp_path / 'inner'}"]
        + [f"{_MODULE}::{one}[local[local:local:local]]" for one in (_CONTRACT, _CONTROL)],
        cwd=CHECKOUT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    out = ran.stdout
    assert f"{ends} {_MODULE}::{_CONTRACT}" in out, out + ran.stderr
    assert f"FAILED {_MODULE}::{_CONTROL}" in out, out
    assert ("XPASS(strict)" in out) is (not parts), out
    assert ("a get gives back nothing (#7) (tests/conformance/expected.toml)" in out) is (
        parts in ((), ("get",))
    ), out
