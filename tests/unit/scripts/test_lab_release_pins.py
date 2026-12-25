"""Unit guards for what an x86_64 lab needs from the Zephyr guests' table and project_ctr.

Two ways a freshly provisioned lab silently disagreed with the tests:

- The Zephyr workspaces were cloned from the moving LTS branches (``v3.7-branch``,
  ``v4.4-branch``), while the conformance vocabulary pins the release each guest
  prints for ``kernel version``. Once a branch tip moved past its release (3.7.2 to
  3.7.3-rc1), every guest built from it failed the exact-output contract. Each version
  of ``scripts/bed/zephyr_guests.json``, the one copy of the version map, names the
  release tag the vocabulary expects instead.
- ``tests/project_ctr/build.sh`` built its runtime image ``FROM arm64v8/ubuntu``,
  which an x86_64 machine could neither resolve nor run. Both its stages are now one
  native Ubuntu and nothing names a platform.

The provisioners are shell run only by hand, so these hostless guards are what keeps the next
lab from drifting the same way.
"""

import json
import re

import pytest

from tests._fixtures.paths import CHECKOUT_ROOT
from tests.conformance import _vocabulary

_VERSION_ROW = re.compile(r"v\d+_\d+\|v\d+\.\d+\.\d+")
_SCRIPT = "scripts/bed/guests/zephyr_build.sh"
_DESCRIBE = 'describe --tags --exact-match 2>/dev/null)" != '


def _vagrantfile() -> str:
    return (CHECKOUT_ROOT / "Vagrantfile").read_text()


def _versions() -> "dict[str, dict[str, str]]":
    return json.loads((CHECKOUT_ROOT / "scripts" / "bed" / "zephyr_guests.json").read_text())[
        "versions"
    ]


def _expected_tag(version_id: str) -> str:
    """The release tag the vocabulary's ``kernel version`` row names for *version_id* (``v3_7``)."""
    major, minor = version_id[1:].split("_")
    return f"v{_vocabulary._ZEPHYR_KERNEL_VERSIONS[f'zephyr-{major}.{minor}']}"


def test_the_one_version_map_has_the_three_releases_and_the_vagrantfile_states_none():
    assert set(_versions()) == {"v2_7", "v3_7", "v4_4"}
    assert not _VERSION_ROW.search(_vagrantfile()), "a tag is spelled in the Vagrantfile again"
    for row in _versions().values():
        assert row["tag"] not in _vagrantfile()


@pytest.mark.parametrize("version_id", ["v2_7", "v3_7", "v4_4"])
def test_each_zephyr_workspace_is_pinned_to_the_release_the_tests_expect(version_id):
    tag = _versions()[version_id]["tag"]
    assert tag == _expected_tag(version_id), (
        f"{version_id} clones {tag!r}, but the conformance vocabulary expects "
        f"`kernel version` to print {_expected_tag(version_id)[1:]}"
    )


def test_a_workspace_at_another_ref_is_recloned_not_kept():
    """The `.west` guard alone keeps whatever an earlier provision cloned, pin or no pin: the dev
    VM's matrix and the guest build script each check the ref of a workspace they find."""
    assert _vagrantfile().count(_DESCRIBE + '"${ZREF}"') == 1
    assert (CHECKOUT_ROOT / _SCRIPT).read_text().count(_DESCRIBE + '"$tag"') == 1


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
