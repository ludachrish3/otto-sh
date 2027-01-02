"""A copy of the kmodcov provisioning script with one guest build column unmirrored again.

Every amd64 guest build column is pinned, so a test of the refusal of an unmirrored column
runs on a copy: the live script text with that column's ``BASE_IDS`` row put back to
``TO-FETCH``, beside a copy of the toolchain files. The copy is made from the live text at
test time, so it cannot drift from the product, and a changed row shape fails loudly.
"""

import re
import shutil
from pathlib import Path

from tests._fixtures.paths import CHECKOUT_ROOT

SCRIPT = CHECKOUT_ROOT / "scripts" / "provision_kmodcov_kernels.sh"
TOOLCHAINS = SCRIPT.parent / "kmodcov_guests" / "toolchains"


def unmirrored_script(dest: Path, column: str) -> Path:
    """Write the copy under *dest* and return its path."""
    text = SCRIPT.read_text()
    digest = r"sha256:[0-9a-f]{64}"
    row = re.search(rf'"{re.escape(column)}\|{digest}\|{digest}\|[^"|]+"', text)
    if row is None:
        raise AssertionError(f"no pinned BASE_IDS row for {column} in {SCRIPT}")
    shutil.copytree(TOOLCHAINS, dest / "kmodcov_guests" / "toolchains")
    copy = dest / SCRIPT.name
    copy.write_text(text.replace(row.group(0), f'"{column}|TO-FETCH|TO-FETCH"'))
    return copy
