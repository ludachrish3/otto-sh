"""KMODCOV_DECLARE() declares cov_dir as a fixed buffer the kernel copies into.

A ``charp`` parameter makes the kernel kstrdup() the value at load; 2.6.32's
destroy_params() never frees it, so every load of an instrumented module leaked
the path (seen with kmemleak on a 2.6.32.71 guest). ``module_param_string``
copies into the module's own array and allocates nothing, on every kernel from
2.6.16 up; a value too long for the array fails the load with the kernel's own
parameter error.
"""

import re

import pytest

from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

HEADER = CHECKOUT_ROOT / "src" / "otto" / "kmodcov" / "kmodcov.h"


def _declare_body() -> str:
    text = HEADER.read_text()
    match = re.search(r"#define KMODCOV_DECLARE\(\)((?:[^\n]*\\\n)*[^\n]*)", text)
    assert match, "kmodcov.h has no KMODCOV_DECLARE() macro"
    return match.group(1)


def test_the_cov_dir_parameter_takes_no_kernel_allocation() -> None:
    body = _declare_body()
    assert "charp" not in body
    assert re.search(r"static char cov_dir\[KMODCOV_COV_DIR_MAX\]", body)
    assert re.search(
        r"module_param_string\(cov_dir,\s*cov_dir,\s*sizeof\(cov_dir\),\s*0444\)", body
    )
    assert re.search(r"#define KMODCOV_COV_DIR_MAX \(PATH_MAX - 1\)", HEADER.read_text())
