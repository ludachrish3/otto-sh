"""Unit guards for what an x86_64 lab needs from the Vagrantfile and the project_ctr fixture.

Two ways a freshly provisioned lab silently disagreed with the tests:

- The Zephyr workspaces were cloned from the moving LTS branches (``v3.7-branch``,
  ``v4.4-branch``), while the conformance vocabulary pins the release each guest
  prints for ``kernel version``. Once a branch tip moved past its release (3.7.2 to
  3.7.3-rc1), every guest built from it failed the exact-output contract. Each row
  of both version tables names the release tag the vocabulary expects instead.
- ``tests/project_ctr/build.sh`` built its runtime image ``FROM arm64v8/ubuntu``,
  which an x86_64 machine could neither resolve nor run. Both its stages are now one
  native Ubuntu and nothing names a platform.

The provisioners are shell inside Ruby heredocs, run only by hand, so these hostless
guards are what keeps the next lab from drifting the same way.
"""

import re

import pytest

from tests._fixtures.paths import CHECKOUT_ROOT
from tests.conformance import _vocabulary

_TABLE_ROW = re.compile(r"^(v\d+_\d+)\|([^|\n]+)", re.MULTILINE)


def _vagrantfile() -> str:
    return (CHECKOUT_ROOT / "Vagrantfile").read_text()


def _version_tables() -> "dict[str, dict[str, str]]":
    """Each Zephyr version table's ``version_id -> git ref``, by its heredoc delimiter."""
    text = _vagrantfile()
    tables = {}
    for delimiter in ("VERS", "EOF"):
        for body in re.findall(rf"<<'?{delimiter}'?\n((?:v\d+_\d+\|[^\n]*\n)+){delimiter}\n", text):
            tables[f"{delimiter}:{len(tables)}"] = dict(_TABLE_ROW.findall(body))
    return tables


def _expected_tag(version_id: str) -> str:
    """The release tag the vocabulary's ``kernel version`` row names for *version_id* (``v3_7``)."""
    major, minor = version_id[1:].split("_")
    return f"v{_vocabulary._ZEPHYR_KERNEL_VERSIONS[f'zephyr-{major}.{minor}']}"


def test_both_zephyr_version_tables_are_found():
    tables = _version_tables()
    assert len(tables) == 2, f"expected the dev build-env and zephyr VM tables, got {tables}"
    for rows in tables.values():
        assert set(rows) == {"v2_7", "v3_7", "v4_4"}


@pytest.mark.parametrize("table", ["dev build envs", "zephyr VM guests"])
def test_each_zephyr_workspace_is_pinned_to_the_release_the_tests_expect(table):
    rows = list(_version_tables().values())[["dev build envs", "zephyr VM guests"].index(table)]
    for version_id, ref in rows.items():
        assert ref == _expected_tag(version_id), (
            f"{table}: {version_id} clones {ref!r}, but the conformance vocabulary expects "
            f"`kernel version` to print {_expected_tag(version_id)[1:]}"
        )


def test_a_workspace_at_another_ref_is_recloned_not_kept():
    """The `.west` guard alone keeps whatever an earlier provision cloned, pin or no pin."""
    text = _vagrantfile()
    assert text.count('describe --tags --exact-match 2>/dev/null)" != "${ZREF}"') == 2


def test_project_ctr_builds_both_its_stages_from_one_native_ubuntu_with_no_platform():
    build = (CHECKOUT_ROOT / "tests" / "project_ctr" / "build.sh").read_text()
    dockerfile = (CHECKOUT_ROOT / "tests" / "project_ctr" / "docker" / "Dockerfile").read_text()
    assert "--platform" not in build + dockerfile
    assert "arm64" not in build + dockerfile
    assert re.search(r"^ARG BASE=ubuntu:22\.04@sha256:[0-9a-f]{64}$", dockerfile, re.MULTILINE)
    assert re.findall(r"^FROM (\S+) AS (\w+)$", dockerfile, re.MULTILINE) == [
        ("${BASE}", "compiler"),
        ("${BASE}", "runtime"),
    ]
    assert "kmodcov" not in build
    assert "provision_kmodcov_kernels" not in build
    for stage in ("compiler", "runtime"):
        assert f"--target {stage}" in build
