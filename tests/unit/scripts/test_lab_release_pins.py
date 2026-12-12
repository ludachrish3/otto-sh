"""Unit guards for what an x86_64 lab needs from the Vagrantfile and the project_ctr fixture.

Two ways a freshly provisioned lab silently disagreed with the tests:

- The Zephyr workspaces were cloned from the moving LTS branches (``v3.7-branch``,
  ``v4.4-branch``), while the conformance vocabulary pins the release each guest
  prints for ``kernel version``. Once a branch tip moved past its release (3.7.2 to
  3.7.3-rc1), every guest built from it failed the exact-output contract. Each row
  of both version tables names the release tag the vocabulary expects instead.
- ``tests/project_ctr/build.sh`` builds its runtime image ``FROM arm64v8/ubuntu``
  with no ``--platform``, which BuildKit resolves for the host's platform and cannot
  find on an x86_64 dev VM; and the docker parents (test1-test3) had no binfmt
  handler to run that arm64 image. The build names its platform, and every docker
  parent gets ``qemu-user-static`` (a no-op for arm64 images on an arm64 host).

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


def _function_body(text: str, name: str) -> str:
    start = text.index(f"\ndef {name}\n")
    return text[start : text.index("\nend\n", start)]


def test_a_workspace_at_another_ref_is_recloned_not_kept():
    """The `.west` guard alone keeps whatever an earlier provision cloned, pin or no pin.

    One function does the replacement for both tables, so the two can't drift apart.
    """
    text = _vagrantfile()
    body = _function_body(text, "zephyr_workspace_at_ref")
    assert 'describe --tags --exact-match 2>/dev/null || true)"' in body
    assert '"${ZHAVE}" != "${ZREF}"' in body
    assert text.count("describe --tags --exact-match") == 1
    assert text.count('git clone --depth 1 --branch "${ZREF}"') == 1
    # The dev build-env table (a plain function) and the zephyr VM provisioner both use it.
    assert "#{zephyr_workspace_at_ref}" in _function_body(text, "zephyr_workspace_matrix")
    assert text.count("#{zephyr_workspace_at_ref}") == 2


def test_the_workspace_replacement_says_what_it_removes_before_removing_it():
    """It deletes local work too, so the provision log has to show what went."""
    body = _function_body(_vagrantfile(), "zephyr_workspace_at_ref")
    removal = body.index('rm -rf "${ZWORKSPACE}"\n')
    for shown in ("removing the whole workspace", "status --short", 'ls -A "${ZWORKSPACE}"'):
        assert -1 < body.index(shown) < removal, shown


def test_every_docker_parent_can_run_an_arm64_image():
    text = _vagrantfile()
    start = text.index("def provision_docker")
    body = text[start : text.index("\n    end\n", start)]
    assert "qemu-user-static" in body


def test_project_ctr_builds_its_runtime_image_for_the_platform_its_base_names():
    build = (CHECKOUT_ROOT / "tests" / "project_ctr" / "build.sh").read_text()
    dockerfile = (CHECKOUT_ROOT / "tests" / "project_ctr" / "docker" / "Dockerfile").read_text()
    assert re.search(r"^FROM arm64v8/", dockerfile, re.MULTILINE)
    (build_line,) = [line for line in build.splitlines() if "docker build" in line]
    assert "--platform linux/arm64" in build_line
