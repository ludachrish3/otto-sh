"""scripts/bed/guests/zephyr_build.sh: the packages, the build, and what makes a build complete.

The script runs for real in a scratch home (see ``_zephyr_build_harness``): the Zephyr tree is a
real git repository, the SDK a real tarball, west and the network are stubs. The oracle for what the
build runs is the Vagrantfile's old provisioners, written out below from the table, not read back
from the script.
"""

import fnmatch
import hashlib
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest
import yaml

from tests._fixtures.gitrepo import git_env
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._zephyr_build_harness import FIRMWARE, ZephyrBed

pytestmark = pytest.mark.interpreter_agnostic

HOST = "linux-x86_64"
"""The architecture of the harness's ``uname`` stub, not of the machine the tests run on."""
SDK_URL = "https://github.com/zephyrproject-rtos/sdk-ng/releases/download"
X86 = ["v3_7_fat_ram", "v3_7_lfs", "v2_7_fat_ram", "v4_4_lfs"]
"""The x86 units in the table's order, which is the order of the checksum file."""
X86_BUILT = ["v2_7_fat_ram", "v3_7_fat_ram", "v3_7_lfs", "v4_4_lfs"]
"""The same, in the order a build takes them: version by version."""
ARM = ["cov", "cov44", "no_fs_arm"]
SCRIPT_REL = "scripts/bed/guests/zephyr_build.sh"
HOSTTOOLS = f"hosttools-0.16.8_{HOST}.tar.xz"
"""What the firmware directory calls the qemu SDK's host tools (the URL's own name is
``hosttools_<host>.tar.xz``)."""


def _append(path: Path) -> None:
    with path.open("a") as handle:
        handle.write("# one more line\n")


@pytest.fixture
def bed(tmp_path: Path) -> ZephyrBed:
    return ZephyrBed(tmp_path)


def _guest(bed: ZephyrBed, unit: str) -> dict:
    return next(g for g in bed.table["guests"] if g["unit"] == unit)


def _expected_build(bed: ZephyrBed, unit: str) -> str:
    """The ``west build`` line the Vagrantfile's old loop ran for *unit*, spelled out here."""
    guest = _guest(bed, unit)
    firmware = bed.checkout / FIRMWARE
    old = guest["version"] == "v2_7"
    conf = ";".join(str(firmware / o) for o in guest["overlays"] if o.endswith(".conf"))
    dts = [str(firmware / o) for o in guest["overlays"] if o.endswith(".overlay")]
    module = firmware / ("snmp_agent" if guest["group"] == "x86" else "ext_svc")
    line = (
        f"west build -p always -b {guest['board']} zephyr/{guest['sample']} "
        f"-d {bed.home}/{guest['build_dir']} -- "
        f"-D{'OVERLAY_CONFIG' if old else 'EXTRA_CONF_FILE'}={conf} "
        f"-D{'ZEPHYR_EXTRA_MODULES' if old else 'EXTRA_ZEPHYR_MODULES'}={module}"
    )
    if dts:
        line += f" -D{'DTC_OVERLAY_FILE' if old else 'EXTRA_DTC_OVERLAY_FILE'}={dts[0]}"
    return line


def _elf(bed: ZephyrBed, unit: str) -> str:
    return (bed.out / f"{unit}.elf").read_text()


def _built(bed: ZephyrBed, *groups: str):
    run = bed.run_script("build", *groups)
    assert run.returncode == 0, run.stderr
    return run


def _builds(run) -> "list[str]":
    return [call for call in run.calls if call.startswith("west build")]


# --- packages -------------------------------------------------------------------------------


_PACKAGES = [
    *("qemu-system-x86", "qemu-system-arm", "socat", "libpcap-dev", "git", "cmake", "ninja-build"),
    *("gperf", "ccache", "dfu-util", "device-tree-compiler", "wget", "xz-utils", "file"),
    *("libsdl2-dev", "libmagic1", "python3-dev", "python3-pip", "python3-venv"),
    *("python3-setuptools", "python3-tk", "python3-wheel"),
]
"""The Vagrantfile's zephyr-deps list as it stood, and so what the guest and the runner install."""


def test_packages_installs_the_old_zephyr_deps_list_from_fresh_lists(bed):
    run = bed.run_script("packages")
    assert run.returncode == 0, run.stderr
    assert (bed.state / "installed").read_text().split() == _PACKAGES
    calls = [c for c in run.calls if c.startswith("apt-get")]
    assert calls[0].startswith("apt-get -o DPkg::Lock::Timeout=600 update")
    assert calls[1].endswith(" ".join(_PACKAGES))
    assert not [c for c in run.calls if c.startswith(("wget", "git", "west"))]


def test_packages_with_everything_installed_runs_no_apt(bed):
    (bed.state / "installed").write_text("\n".join(_PACKAGES) + "\n")
    run = bed.run_script("packages")
    assert run.returncode == 0, run.stderr
    assert [c for c in run.calls if c.startswith("apt-get")] == []


def test_packages_as_a_user_who_is_not_root_is_refused_before_anything_runs(bed):
    run = bed.run_script("packages", uid=1000)
    assert run.returncode == 1
    assert "root" in run.stderr
    assert run.calls == []


# --- the build ----------------------------------------------------------------------------------


def test_a_clean_x86_build_makes_each_version_a_workspace_and_a_guest_per_row(bed):
    run = _built(bed, "x86")
    calls = run.calls
    for version, tag in (("v2_7", "v2.7.6"), ("v3_7", "v3.7.2"), ("v4_4", "v4.4.1")):
        assert f"python3 -m venv {bed.home}/zephyr-venv-{version}" in calls
        assert (
            f"git clone --depth 1 --branch {tag} https://github.com/zephyrproject-rtos/zephyr.git "
            f"{bed.home}/zephyrproject-{version}/zephyr"
        ) in calls
        assert f"west init -l {bed.home}/zephyrproject-{version}/zephyr" in calls
    assert calls.count("west update --narrow -o=--depth=1") == 3, (
        "the full update, once per version"
    )
    assert calls.count("west zephyr-export") == 3
    assert not [c for c in calls if c.startswith("west config")], "no module list is narrowed"
    assert calls.count("pip install --quiet -r zephyr/scripts/requirements.txt") == 3
    assert calls.count("pip install --quiet setuptools west") == 3
    assert [c for c in calls if c.startswith("west build")] == [
        _expected_build(bed, u) for u in X86_BUILT
    ]


def test_the_x86_build_leaves_each_elf_the_group_checksums_and_the_group_manifest(bed):
    _built(bed, "x86")
    assert sorted(p.name for p in bed.out.iterdir()) == sorted(
        [*(f"{u}.elf" for u in X86), HOSTTOOLS, "x86.manifest", "x86.sha256"]
    )
    sums = (bed.out / "x86.sha256").read_text().splitlines()
    assert sums == [
        f"{hashlib.sha256((bed.out / f'{u}.elf').read_bytes()).hexdigest()}  {u}.elf" for u in X86
    ]
    inputs = bed.run_script("inputs", "x86")
    assert inputs.returncode == 0
    assert (bed.out / "x86.manifest").read_text() == inputs.stdout


def test_a_clean_arm_build_makes_only_the_workspaces_it_needs_and_builds_its_three(bed):
    run = _built(bed, "arm")
    assert not (bed.home / "zephyrproject-v2_7").exists()
    assert [c for c in run.calls if c.startswith("west build")] == [
        _expected_build(bed, u) for u in ("cov", "no_fs_arm", "cov44")
    ]
    assert sorted(p.name for p in bed.out.iterdir()) == sorted(
        [*(f"{u}.elf" for u in ARM), "arm.manifest", "arm.sha256"]
    )
    assert not (bed.out / "x86.manifest").exists()


def test_no_group_builds_both_and_each_version_is_set_up_once(bed):
    run = _built(bed)
    assert sorted(p.name for p in bed.out.iterdir()) == sorted(
        [
            *(f"{u}.elf" for u in X86 + ARM),
            HOSTTOOLS,
            "arm.manifest",
            "arm.sha256",
            "x86.manifest",
            "x86.sha256",
        ]
    )
    assert run.calls.count("west init -l " + f"{bed.home}/zephyrproject-v3_7/zephyr") == 1
    assert run.calls.count("west update --narrow -o=--depth=1") == 3
    assert len(_builds(run)) == 7
    both = bed.run_script("build", "x86", "arm")
    assert both.returncode == 0


def test_each_elf_is_the_one_its_own_build_directory_made(bed):
    _built(bed)
    for guest in bed.table["guests"]:
        built = bed.home / guest["build_dir"] / "zephyr" / "zephyr.elf"
        assert built.read_bytes() == (bed.out / f"{guest['unit']}.elf").read_bytes()
        assert f"-d {bed.home}/{guest['build_dir']} " in _elf(bed, guest["unit"])


def test_the_default_output_directory_is_the_tables_firmware_dir_below_the_home(bed):
    _built(bed, "arm")
    assert bed.out == bed.home / bed.table["firmware_dir"]
    assert (bed.out / "cov.elf").is_file()


def test_an_output_directory_is_taken_from_out(bed, tmp_path):
    where = tmp_path / "artifact"
    run = bed.run_script("build", "arm", "--out", str(where))
    assert run.returncode == 0, run.stderr
    assert (where / "arm.manifest").is_file()
    assert not bed.out.exists()


def test_a_toolchain_is_what_the_group_needs_and_an_sdk_is_downloaded_once_and_checked(bed):
    run = _built(bed, "x86")
    urls = [c for c in run.calls if c.startswith("wget") and "minimal" in c]
    assert urls == [
        f"wget --tries=1 --no-verbose --server-response "
        f"-O {bed.home}/zephyr-sdk-{sdk}_{HOST}_minimal.tar.xz.part "
        f"{SDK_URL}/v{sdk}/zephyr-sdk-{sdk}_{HOST}_minimal.tar.xz"
        for sdk in ("0.16.8", "1.0.1")
    ]
    assert [c for c in run.calls if c.startswith("setup.sh")] == [
        "setup.sh -t x86_64-zephyr-elf -h -c"
    ] * 2
    assert not list(bed.home.glob("*.part"))
    assert not list(bed.home.glob("*.tar.xz"))


def test_an_arm_build_layers_its_toolchain_onto_an_sdk_that_has_the_x86_one(bed):
    _built(bed, "x86")
    run = _built(bed, "arm")
    assert [c for c in run.calls if c.startswith("wget")] == []
    assert [c for c in run.calls if c.startswith("setup.sh")] == [
        "setup.sh -t arm-zephyr-eabi -c"
    ] * 2


def test_a_toolchain_already_in_an_sdk_is_not_installed_again_in_either_layout(bed):
    _built(bed)
    run = _built(bed)
    assert [c for c in run.calls if c.startswith(("wget", "setup.sh"))] == []
    assert (bed.home / "zephyr-sdk-1.0.1/gnu/arm-zephyr-eabi").is_dir()
    assert (bed.home / "zephyr-sdk-0.16.8/arm-zephyr-eabi").is_dir()


def test_a_download_that_is_not_the_pinned_one_is_refused_and_extracts_nothing(bed):
    bed.edit_table(lambda t: t["sdks"]["0.16.8"][HOST].update(minimal="0" * 64))
    run = bed.run_script("build", "x86")
    assert run.returncode == 1
    assert "0.16.8" in run.stderr
    assert "checksum" in run.stderr
    assert not (bed.home / "zephyr-sdk-0.16.8").exists()
    assert not list(bed.home.glob("*.part"))
    assert not list(bed.home.glob("*.tar.xz"))
    assert not (bed.out / "x86.manifest").exists()


def test_an_sdk_download_that_fails_leaves_no_sdk_directory_and_says_what_the_server_answered(bed):
    (bed.state / "sdk" / f"zephyr-sdk-0.16.8_{HOST}_minimal.tar.xz").unlink()
    run = bed.run_script("build", "x86")
    assert run.returncode != 0
    assert "HTTP/1.1 404" in run.stderr
    assert f"{SDK_URL}/v0.16.8/zephyr-sdk-0.16.8_{HOST}_minimal.tar.xz" in run.stderr
    assert "ERROR 404" not in run.stderr, "the server's answer, not wget's own lines"
    assert not (bed.home / "zephyr-sdk-0.16.8").exists()
    assert not list(bed.home.glob("*.part"))


def test_a_run_cut_off_after_the_sdk_was_unpacked_leaves_no_sdk_for_the_next_run_to_trust(bed):
    run = bed.run_script("build", "x86", kill_after_tar=True)
    assert run.returncode != 0
    assert not (bed.home / "zephyr-sdk-0.16.8").exists()
    assert list(bed.home.glob(".otto-zephyr-sdk.*")), (
        "the oracle: the unpacked tree was left behind"
    )
    again = bed.run_script("build", "x86")
    assert again.returncode == 0, again.stderr
    assert "setup.sh -t x86_64-zephyr-elf -h -c" in again.calls
    assert not list(bed.home.glob(".otto-zephyr-sdk.*"))


def test_each_build_is_pointed_at_its_versions_sdk(bed):
    _built(bed, "x86")
    assert f"sdk: {bed.home}/zephyr-sdk-0.16.8" in _elf(bed, "v2_7_fat_ram")
    assert f"sdk: {bed.home}/zephyr-sdk-0.16.8" in _elf(bed, "v3_7_lfs")
    assert f"sdk: {bed.home}/zephyr-sdk-1.0.1" in _elf(bed, "v4_4_lfs")


def test_each_build_runs_in_its_own_workspace(bed):
    _built(bed, "x86")
    assert "cwd: zephyrproject-v2_7" in _elf(bed, "v2_7_fat_ram")
    assert "cwd: zephyrproject-v4_4" in _elf(bed, "v4_4_lfs")


# --- sources are reset to the pinned tag and exactly the patches on disk are applied -----------


def test_the_patches_of_a_version_are_applied_and_no_other_versions(bed):
    _built(bed, "x86")
    assert "patched by v2_7-first.patch" in _elf(bed, "v2_7_fat_ram")
    assert "patched by v3_7-first.patch" in _elf(bed, "v3_7_lfs")
    assert "patched by v3_7-second.patch" in _elf(bed, "v3_7_lfs")
    assert "patched by" not in _elf(bed, "v4_4_lfs")
    assert "patched by v3_7" not in _elf(bed, "v2_7_fat_ram")


def test_a_second_build_of_unchanged_inputs_makes_the_same_bytes(bed):
    _built(bed, "x86")
    first = {u: _elf(bed, u) for u in X86}
    _built(bed, "x86")
    assert {u: _elf(bed, u) for u in X86} == first


def test_a_patch_deleted_since_the_last_build_is_not_in_the_next_one(bed):
    """The reverse-check skip the old loop used would have kept a deleted patch in the tree."""
    _built(bed, "x86")
    assert "patched by v3_7-second.patch" in _elf(bed, "v3_7_lfs")
    (bed.checkout / FIRMWARE / "patches" / "v3_7-second.patch").unlink()
    _built(bed, "x86")
    assert "patched by v3_7-second.patch" not in _elf(bed, "v3_7_lfs")
    assert "patched by v3_7-first.patch" in _elf(bed, "v3_7_lfs")


def test_a_patch_edited_since_the_last_build_is_the_one_applied(bed):
    _built(bed, "x86")
    patch = bed.checkout / FIRMWARE / "patches" / "v3_7-first.patch"
    patch.write_text(patch.read_text().replace("patched by", "repatched by"))
    _built(bed, "x86")
    assert "repatched by v3_7-first.patch" in _elf(bed, "v3_7_lfs")
    assert "\npatched by v3_7-first.patch" not in _elf(bed, "v3_7_lfs")


def test_a_workspace_at_another_ref_is_cloned_again_at_the_pinned_tag(bed):
    _built(bed, "x86")
    bed.edit_table(lambda t: t["versions"]["v4_4"].update(tag="v3.7.2"))
    run = _built(bed, "x86")
    assert (
        f"git clone --depth 1 --branch v3.7.2 https://github.com/zephyrproject-rtos/zephyr.git "
        f"{bed.home}/zephyrproject-v4_4/zephyr"
    ) in run.calls
    assert not [c for c in run.calls if c.startswith("git clone") and "v3.7.2" not in c]


def test_a_workspace_whose_clone_died_before_west_init_is_made_again(bed):
    """The run that died had marked the workspace before it cloned, so the next one owns it."""
    (bed.home / "zephyrproject-v3_7/zephyr").mkdir(parents=True)
    (bed.home / "zephyrproject-v3_7/.otto-zephyr-build").write_text("")
    (bed.home / "zephyrproject-v3_7/zephyr/half").write_text("a clone cut off")
    run = _built(bed, "x86")
    assert not (bed.home / "zephyrproject-v3_7/zephyr/half").exists()
    assert "west init -l " + f"{bed.home}/zephyrproject-v3_7/zephyr" in run.calls


def test_an_existing_workspace_and_venv_are_reused_not_remade(bed):
    _built(bed, "x86")
    run = _built(bed, "x86")
    assert not [c for c in run.calls if c.startswith(("git clone", "west init", "python3 -m venv"))]
    assert run.calls.count("west update --narrow -o=--depth=1") == 3


def test_the_old_one_time_migration_is_not_this_scripts(bed):
    (bed.home / "zephyrproject").mkdir()
    _built(bed, "x86")
    assert (bed.home / "zephyrproject").is_dir(), (
        "the VM's own provisioner migrates; a build moves nothing"
    )


def test_the_cmake_variable_names_are_the_ones_each_workspace_honours(bed):
    _built(bed, "x86")
    assert "-DOVERLAY_CONFIG=" in _elf(bed, "v2_7_fat_ram")
    assert "-DZEPHYR_EXTRA_MODULES=" in _elf(bed, "v2_7_fat_ram")
    assert "-DDTC_OVERLAY_FILE=" in _elf(bed, "v2_7_fat_ram")
    assert "-DEXTRA_CONF_FILE=" in _elf(bed, "v3_7_lfs")
    assert "-DEXTRA_DTC_OVERLAY_FILE=" in _elf(bed, "v3_7_lfs")


def test_a_west_update_that_fails_twice_is_tried_again_and_a_third_failure_ends_the_run(bed):
    ok = bed.run_script("build", "arm", update_fails=2)
    assert ok.returncode == 0, ok.stderr
    assert ok.calls.count("sleep 5") == 2
    bed2 = ZephyrBed(bed.root.parent / "second")
    bad = bed2.run_script("build", "arm", update_fails=3)
    assert bad.returncode == 1
    assert "west update still failing after 3 attempts" in bad.stderr
    assert not (bed2.out / "arm.manifest").exists()


# --- a build cut off part way never looks complete ----------------------------------------------


def test_a_first_build_cut_off_after_two_guests_leaves_no_manifest_and_no_checksums(bed):
    run = bed.run_script("build", "x86", kill_when="-d " + f"{bed.home}/build/v3_7_lfs")
    assert run.returncode != 0
    assert not list(bed.out.glob("*.elf")), "nothing is published before every unit is built"
    assert not (bed.out / "x86.manifest").exists()
    assert not (bed.out / "x86.sha256").exists()
    assert bed.run_script("verify", "x86").returncode == 1


def test_a_rebuild_cut_off_leaves_the_old_elves_in_place_and_verify_refusing(bed):
    _built(bed, "x86")
    assert bed.run_script("verify", "x86").returncode == 0
    before = {u: (bed.out / f"{u}.elf").read_bytes() for u in X86}
    patch = bed.checkout / FIRMWARE / "patches" / "v2_7-first.patch"
    patch.write_text(patch.read_text().replace("patched by", "again patched by"))
    run = bed.run_script("build", "x86", kill_when=f"-d {bed.home}/build/v3_7_fat_ram")
    assert run.returncode != 0
    assert {u: (bed.out / f"{u}.elf").read_bytes() for u in X86} == before
    assert not (bed.out / "x86.manifest").exists()
    verdict = bed.run_script("verify", "x86")
    assert verdict.returncode == 1
    assert "x86.manifest" in verdict.stderr


def test_a_guest_whose_build_fails_ends_the_run_with_no_manifest(bed):
    run = bed.run_script("build", "x86", fail_build="build/v3_7_lfs")
    assert run.returncode != 0
    assert not (bed.out / "x86.manifest").exists()
    assert not (bed.out / "x86.sha256").exists()
    assert not (bed.out / "v3_7_lfs.elf").exists()


def test_a_failed_arm_rebuild_leaves_the_x86_part_complete(bed):
    _built(bed)
    run = bed.run_script("build", "arm", fail_build="build/no_fs_arm")
    assert run.returncode != 0
    assert bed.run_script("verify", "x86").returncode == 0
    assert bed.run_script("verify", "arm").returncode == 1


def test_a_build_that_made_no_elf_is_not_a_complete_build_and_says_which(bed):
    (bed.stubs / "west").write_text("#!/bin/sh\nexit 0\n")
    run = bed.run_script("build", "arm")
    assert run.returncode != 0
    assert "made no" in run.stderr
    assert "cov" in run.stderr
    assert not (bed.out / "arm.manifest").exists()


def test_each_groups_checksums_are_written_before_its_manifest_and_the_manifest_is_the_last_write(
    bed,
):
    run = _built(bed, "x86")
    moves = [call for call in run.calls if call.startswith("mv ")]
    assert moves[-1].endswith("/x86.manifest")
    assert moves[-2].endswith("/x86.sha256")
    assert not [call for call in moves[:-2] if "x86.manifest" in call or "x86.sha256" in call]


def test_a_build_started_inside_another_workspace_with_its_zephyr_base_set_still_builds(
    bed, tmp_path
):
    """west refuses to init inside a workspace and honours ZEPHYR_BASE: each version starts from
    the home, whatever the caller's directory and environment."""
    inside = tmp_path / "elsewhere" / "src"
    inside.mkdir(parents=True)
    (tmp_path / "elsewhere" / ".west").mkdir()
    run = bed.run_script("build", "arm", cwd=inside, ZEPHYR_BASE="/somewhere/else")
    assert run.returncode == 0, run.stderr


def test_the_manifest_is_the_one_read_before_the_build_began(bed):
    """An input edited while the build runs must not be recorded as the one the elf came from."""
    late = bed.checkout / FIRMWARE / "configs/cov_an385/overlay.conf"
    run = bed.run_script("build", "arm", STUB_EDIT_FILE=str(late))
    assert run.returncode == 0, run.stderr
    verdict = bed.run_script("verify", "arm")
    assert verdict.returncode == 1
    assert "other inputs" in verdict.stderr


# --- the host tools of the qemu SDK: downloaded once, into the firmware directory ---------------


def _downloads_of_hosttools(run) -> "list[str]":
    return [c for c in run.calls if c.startswith("wget") and "hosttools" in c]


def test_an_x86_build_leaves_the_hosttools_of_the_qemu_sdk_in_the_firmware_directory(bed):
    run = _built(bed, "x86")
    [download] = _downloads_of_hosttools(run)
    assert download.endswith(f"{SDK_URL}/v0.16.8/hosttools_{HOST}.tar.xz")
    assert (bed.out / HOSTTOOLS).read_bytes() == (
        bed.state / "sdk" / f"hosttools_{HOST}.tar.xz"
    ).read_bytes()
    assert not list(bed.out.glob("*.part"))
    assert not list(bed.home.glob("*.part"))
    assert not [c for c in run.calls if c.startswith("setup.sh") and "hosttools" in c]


def test_an_arm_build_downloads_no_hosttools_and_leaves_none(bed):
    run = _built(bed, "arm")
    assert _downloads_of_hosttools(run) == []
    assert not list(bed.out.glob("hosttools*"))
    assert bed.run_script("verify", "arm").returncode == 0


def test_a_second_build_keeps_the_hosttools_it_holds_and_downloads_nothing(bed):
    _built(bed, "x86")
    before = (bed.out / HOSTTOOLS).stat().st_mtime_ns
    run = _built(bed, "x86")
    assert _downloads_of_hosttools(run) == []
    assert (bed.out / HOSTTOOLS).stat().st_mtime_ns == before


def test_a_build_downloads_again_the_hosttools_that_are_not_the_pinned_ones(bed):
    _built(bed, "x86")
    (bed.out / HOSTTOOLS).write_bytes(b"cut off")
    run = _built(bed, "x86")
    assert len(_downloads_of_hosttools(run)) == 1
    assert bed.run_script("verify", "x86").returncode == 0


def test_a_refused_hosttools_download_ends_the_build_before_any_other_work_and_says_why(bed):
    (bed.state / "refuse").write_text("403\n")
    run = bed.run_script("build", "x86")
    assert run.returncode == 1
    assert "HTTP/1.1 403" in run.stderr
    assert f"{SDK_URL}/v0.16.8/hosttools_{HOST}.tar.xz" in run.stderr
    assert "ERROR" not in run.stderr, "wget's own lines are not echoed"
    assert len(_downloads_of_hosttools(run)) == 1, "a refusal is not retried"
    assert not [c for c in run.calls if c.startswith(("west", "setup.sh"))]
    assert not list(bed.out.glob("hosttools*"))
    assert bed.run_script("verify", "x86").returncode == 1


def _reader_answers_the_hosttools_pin_from_the_environment(bed: ZephyrBed) -> None:
    """Make the checkout's reader answer ``sdk-sum ... hosttools`` with ``$STUB_PIN``, whatever the
    table holds: the reader refuses a malformed pin in the table itself, before any shell sees it,
    so the shell's own check of the answer is reached only this way."""
    reader = bed.checkout / "scripts/bed/zephyr_guests.py"
    text = reader.read_text(encoding="utf-8")
    line = '        return [table["sdks"][sdk][arch][kind]]'
    assert line in text, "premise: the lookup is this line"
    reader.write_text(
        text.replace(
            line,
            '        return [__import__("os").environ["STUB_PIN"]] if kind == "hosttools" else '
            '[table["sdks"][sdk][arch][kind]]',
        ),
        encoding="utf-8",
    )


@pytest.mark.parametrize(
    "pin", ["", "not-a-checksum", "A" * 64, "1" * 63], ids=["empty", "word", "upper", "short"]
)
def test_a_pin_that_is_not_a_sha256_is_refused_by_the_build_the_verify_and_the_qemu_verb(bed, pin):
    _reader_answers_the_hosttools_pin_from_the_environment(bed)
    good = bed.table["sdks"]["0.16.8"][HOST]["hosttools"]
    built = bed.run_script("build", "x86", STUB_PIN=good)
    assert built.returncode == 0, built.stderr
    assert bed.run_script("verify", "x86", STUB_PIN=good).returncode == 0
    # The verify first: a build that is refused has withdrawn the manifest.
    for args in (("verify", "x86"), ("build", "x86")):
        run = bed.run_script(*args, STUB_PIN=pin)
        assert run.returncode == 1, args
        assert "not a sha256" in run.stderr, args
    redone = bed.run_script("build", "x86", STUB_PIN=pin)
    assert redone.returncode == 1
    assert "not a sha256" in redone.stderr
    assert not list(bed.out.glob("hosttools*")), "what was downloaded is removed"
    sdk = _qemu_at_home(bed)
    shutil.rmtree(sdk, ignore_errors=True)
    only = bed.run_script("qemu", str(_firmware_with_hosttools(bed)), STUB_PIN=pin)
    assert only.returncode == 1
    assert "not a sha256" in only.stderr
    assert not sdk.exists()
    assert not [c for c in only.calls if c.startswith("wget")]


def test_a_host_of_another_architecture_is_refused_by_the_verify_and_the_qemu_verb(bed):
    _qemu_at_home(bed)
    qemu = bed.run_script("qemu", str(_firmware_with_hosttools(bed)), STUB_MACHINE="riscv64")
    assert qemu.returncode == 1
    assert "riscv64" in qemu.stderr
    _built(bed, "x86")
    verify = bed.run_script("verify", "x86", STUB_MACHINE="riscv64")
    assert verify.returncode == 1
    assert "riscv64" in verify.stderr


def test_a_host_of_another_architecture_gets_no_download_of_a_name_with_no_host_in_it(bed):
    run = bed.run_script("build", "x86", STUB_MACHINE="riscv64")
    assert run.returncode == 1
    assert "riscv64" in run.stderr
    assert [c for c in run.calls if c.startswith("wget")] == [], "nothing is asked of the network"
    assert not list(bed.out.glob("hosttools*"))


def test_a_redirect_and_then_a_refused_connection_is_reported_as_the_refusal_not_the_redirect(bed):
    (bed.state / "refuse").write_text("redirect-then-no-connection\n")
    run = bed.run_script("build", "x86")
    assert run.returncode == 1
    assert "Connection refused" in run.stderr
    assert "302" not in run.stderr
    assert f"{SDK_URL}/v0.16.8/hosttools_{HOST}.tar.xz" in run.stderr


def test_wget_is_told_to_try_once(bed):
    run = bed.run_script("build", "x86")
    assert run.returncode == 0, run.stderr
    downloads = [c for c in run.calls if c.startswith("wget")]
    assert downloads
    assert all(c.startswith("wget --tries=1 ") for c in downloads)


def test_hosttools_leaves_the_pinned_file_only(bed, tmp_path):
    target = tmp_path / "firmware"
    run = bed.run_script("hosttools", "x86", str(target))
    assert run.returncode == 0, run.stderr
    assert [path.name for path in target.iterdir()] == [HOSTTOOLS]
    assert len(_downloads_of_hosttools(run)) == 1
    assert not [c for c in run.calls if c.startswith(("west", "setup.sh", "git"))]
    assert not list(bed.out.glob("*")), "the default firmware directory is not touched"
    # a second run finds the file whole and downloads nothing
    again = bed.run_script("hosttools", "x86", str(target))
    assert again.returncode == 0, again.stderr
    assert _downloads_of_hosttools(again) == []
    assert [path.name for path in target.iterdir()] == [HOSTTOOLS]


def test_hosttools_of_a_group_with_no_qemu_sdk_leaves_an_empty_directory(bed, tmp_path):
    target = tmp_path / "firmware"
    run = bed.run_script("hosttools", "arm", str(target))
    assert run.returncode == 0, run.stderr
    assert list(target.iterdir()) == []
    assert _downloads_of_hosttools(run) == []


def test_hosttools_refuses_a_wrong_sum_and_leaves_nothing(bed, tmp_path):
    bed.edit_table(lambda t: t["sdks"]["0.16.8"][HOST].update(hosttools="0" * 64))
    target = tmp_path / "firmware"
    run = bed.run_script("hosttools", "x86", str(target))
    assert run.returncode == 1
    assert "wrong checksum" in run.stderr
    assert list(target.iterdir()) == [], "the scratch directory goes in every case"


def test_hosttools_works_without_a_home(bed, tmp_path):
    target = tmp_path / "firmware"
    run = bed.run_script("hosttools", "x86", str(target), unset=("HOME",))
    assert run.returncode == 0, run.stderr
    assert [path.name for path in target.iterdir()] == [HOSTTOOLS]


@pytest.mark.parametrize("group", ["-x86", "--out", "--adopt"])
def test_hosttools_refuses_a_group_that_looks_like_an_option(bed, tmp_path, group):
    run = bed.run_script("hosttools", group, str(tmp_path / "firmware"))
    assert run.returncode == 2
    assert "usage" in run.stderr
    assert not (tmp_path / "firmware").exists()
    assert not _downloads_of_hosttools(run)


def test_hosttools_takes_a_group_and_a_directory_and_nothing_else(bed, tmp_path):
    for args in (["x86"], ["x86", str(tmp_path / "a"), "b"], ["nothing", str(tmp_path / "a")]):
        run = bed.run_script("hosttools", *args)
        assert run.returncode != 0, args
        assert not _downloads_of_hosttools(run), args
    assert not (tmp_path / "a").exists()


def test_a_hosttools_download_that_is_not_the_pinned_one_is_refused_and_kept_nowhere(bed):
    bed.edit_table(lambda t: t["sdks"]["0.16.8"][HOST].update(hosttools="0" * 64))
    run = bed.run_script("build", "x86")
    assert run.returncode == 1
    assert "wrong checksum" in run.stderr
    assert not list(bed.out.glob("hosttools*"))
    assert not list(bed.out.rglob("*.part"))


def test_the_firmware_artifact_holds_every_file_a_build_leaves_and_verify_asks_for(bed):
    """The firmware job hands the lanes the files its upload step lists, and each lane runs
    ``verify`` on them: a kind of file the build leaves and the list lacks fails every lane."""
    workflow = yaml.safe_load((CHECKOUT_ROOT / ".github/workflows/bed.yml").read_text())
    [upload] = [
        s for s in workflow["jobs"]["firmware"]["steps"] if "Hand the firmware" in s.get("name", "")
    ]
    globs = upload["with"]["path"].split()
    _built(bed)
    left = sorted(p.name for p in bed.out.iterdir())
    for name in left:
        assert any(fnmatch.fnmatch(f"firmware/{name}", g) for g in globs), name
    handed = bed.root / "handed"
    handed.mkdir()
    for name in left:
        shutil.copy(bed.out / name, handed / name)
    assert bed.run_script("verify", "--out", str(handed)).returncode == 0


# --- verify: what a complete group is ---------------------------------------------------------


def test_a_complete_group_verifies_and_the_other_group_is_not_asked_about(bed):
    _built(bed, "x86")
    assert bed.run_script("verify", "x86").returncode == 0
    assert bed.run_script("verify", "arm").returncode == 1
    both = bed.run_script("verify")
    assert both.returncode == 1


def test_verify_refuses_a_missing_elf_naming_it(bed):
    _built(bed, "x86")
    (bed.out / "v3_7_lfs.elf").unlink()
    run = bed.run_script("verify", "x86")
    assert run.returncode == 1
    assert "v3_7_lfs.elf" in run.stderr


def test_verify_refuses_a_wrong_checksum_naming_the_elf(bed):
    _built(bed, "x86")
    (bed.out / "v4_4_lfs.elf").write_text("another firmware")
    run = bed.run_script("verify", "x86")
    assert run.returncode == 1
    assert "v4_4_lfs.elf" in run.stderr


def test_verify_refuses_an_elf_the_checksums_do_not_list(bed):
    _built(bed, "x86")
    sums = (bed.out / "x86.sha256").read_text().splitlines()
    (bed.out / "x86.sha256").write_text("\n".join(sums[:-1]) + "\n")
    run = bed.run_script("verify", "x86")
    assert run.returncode == 1
    assert "v4_4_lfs.elf" in run.stderr


def test_verify_refuses_checksums_that_list_more_than_the_groups_guests(bed):
    _built(bed, "x86")
    with (bed.out / "x86.sha256").open("a") as handle:
        handle.write(f"{'0' * 64}  another.elf\n")
    run = bed.run_script("verify", "x86")
    assert run.returncode == 1
    assert "lists more than" in run.stderr


def test_verify_refuses_a_missing_manifest_or_checksum_file(bed):
    _built(bed, "x86")
    (bed.out / "x86.sha256").unlink()
    assert "x86.sha256" in bed.run_script("verify", "x86").stderr
    (bed.out / "x86.manifest").unlink()
    run = bed.run_script("verify", "x86")
    assert run.returncode == 1
    assert "x86.manifest" in run.stderr


def test_verify_refuses_a_missing_hosttools_tarball_naming_it(bed):
    _built(bed, "x86")
    (bed.out / HOSTTOOLS).unlink()
    run = bed.run_script("verify", "x86")
    assert run.returncode == 1
    assert HOSTTOOLS in run.stderr


def test_verify_refuses_a_hosttools_tarball_that_is_not_the_pinned_one_naming_it(bed):
    _built(bed, "x86")
    (bed.out / HOSTTOOLS).write_bytes(b"another tarball")
    run = bed.run_script("verify", "x86")
    assert run.returncode == 1
    assert HOSTTOOLS in run.stderr
    assert "wrong checksum" in run.stderr


def test_a_changed_hosttools_pin_or_qemu_sdk_is_other_inputs_so_a_new_cache_key(bed):
    """The firmware job's cache key is the hash of ``inputs``: what decides the tarball is in it."""
    # A second SDK that can be the qemu SDK needs its pins first: they are the baseline's.
    for arch in ("linux-x86_64", "linux-aarch64"):
        bed.edit_table(lambda t, arch=arch: t["sdks"]["1.0.1"][arch].update(hosttools="2" * 64))
    _built(bed, "x86")
    assert bed.run_script("verify", "x86").returncode == 0, "the baseline is a complete build"
    before = bed.run_script("inputs", "x86")
    assert before.returncode == 0, before.stderr
    held = bed.table["sdks"]["0.16.8"][HOST]["hosttools"]

    bed.edit_table(lambda t: t["sdks"]["0.16.8"][HOST].update(hosttools="1" * 64))
    pin = bed.run_script("inputs", "x86")
    assert pin.returncode == 0, pin.stderr
    assert pin.stdout != before.stdout, "the pin alone changed"
    run = bed.run_script("verify", "x86")
    assert run.returncode == 1
    assert "other inputs" in run.stderr

    bed.edit_table(lambda t: t["sdks"]["0.16.8"][HOST].update(hosttools=held))
    again = bed.run_script("inputs", "x86")
    assert again.returncode == 0, again.stderr
    assert again.stdout == before.stdout, "put back, it is the baseline again"

    bed.edit_table(lambda t: t["groups"]["x86"].update(qemu_sdk="1.0.1"))
    sdk = bed.run_script("inputs", "x86")
    assert sdk.returncode == 0, sdk.stderr
    assert sdk.stdout != before.stdout, "the qemu SDK alone changed"


@pytest.mark.parametrize(
    "edit",
    [
        lambda bed: _append(bed.checkout / FIRMWARE / "common/otto-overlay.conf"),
        lambda bed: (bed.checkout / FIRMWARE / "patches/v4_4-x.patch").write_text("diff\n"),
        lambda bed: bed.edit_table(lambda t: t["versions"]["v3_7"].update(tag="v3.7.3")),
        lambda bed: _append(bed.checkout / SCRIPT_REL),
    ],
    ids=["overlay", "patch", "tag", "recipe"],
)
def test_verify_refuses_a_manifest_that_is_not_this_checkouts(bed, edit):
    _built(bed, "x86")
    edit(bed)
    run = bed.run_script("verify", "x86")
    assert run.returncode == 1
    assert "other inputs" in run.stderr


def test_verify_in_another_directory_checks_that_directory(bed, tmp_path):
    _built(bed, "x86")
    moved = tmp_path / "artifact"
    shutil.copytree(bed.out, moved)
    assert bed.run_script("verify", "x86", "--out", str(moved)).returncode == 0
    (moved / "v3_7_lfs.elf").write_text("x")
    assert bed.run_script("verify", "x86", "--out", str(moved)).returncode == 1
    assert bed.run_script("verify", "x86").returncode == 0, "the default directory is untouched"


# --- usage and missing inputs -----------------------------------------------------------------


def test_an_unknown_verb_or_group_is_refused_with_the_usage_and_does_nothing(bed):
    for args in (["nope"], ["build", "mips"], ["verify", "mips"], ["build", "--bogus"], []):
        run = bed.run_script(*args)
        assert run.returncode == 2, args
        assert "usage" in run.stderr, args
        assert run.calls == [], args
    assert not bed.out.exists()


def test_a_missing_input_fails_before_any_download_or_west_call_naming_the_file(bed):
    (bed.checkout / FIRMWARE / "configs/cov_an385/overlay.conf").unlink()
    run = bed.run_script("build", "arm")
    assert run.returncode == 1
    assert "configs/cov_an385/overlay.conf" in run.stderr
    assert "Files required at provision time" in run.stderr
    assert run.calls == []
    assert not bed.out.exists()


def test_the_script_runs_from_any_working_directory_and_reads_its_own_checkout(bed):
    run = bed.run_script("build", "arm")
    assert run.returncode == 0
    assert str(bed.checkout / FIRMWARE) in _elf(bed, "cov")


def test_the_script_reads_nothing_under_vagrant(bed):
    assert not re.search(r"(?<!home)/vagrant", (bed.checkout / SCRIPT_REL).read_text())


def test_a_second_full_build_changes_no_output_byte_and_leaves_no_work_directory(bed):
    _built(bed)
    before = {p.name: p.read_bytes() for p in bed.out.iterdir()}
    _built(bed)
    assert {p.name: p.read_bytes() for p in bed.out.iterdir()} == before


# --- a relative --out is the caller's directory, and no elf from before a run can be summed -----


def test_a_relative_out_is_the_callers_directory_not_each_workspace(bed):
    run = bed.run_script("build", "arm", "--out", "fw")
    assert run.returncode == 0, run.stderr
    assert sorted(p.name for p in (bed.home / "fw").iterdir()) == sorted(
        [*(f"{u}.elf" for u in ARM), "arm.manifest", "arm.sha256"]
    )
    assert not list(bed.home.glob("zephyrproject-*/fw")), "no elf went to a workspace"
    assert bed.run_script("verify", "arm", "--out", "fw").returncode == 0


def test_out_dot_in_an_empty_directory_builds_there(bed, tmp_path):
    here = tmp_path / "artifact"
    here.mkdir()
    run = bed.run_script("build", "arm", "--out", ".", cwd=here)
    assert run.returncode == 0, run.stderr
    assert (here / "cov.elf").is_file()
    assert bed.run_script("verify", "arm", "--out", ".", cwd=here).returncode == 0


def test_out_dot_over_an_earlier_build_with_a_patch_edited_holds_the_new_firmware(bed, tmp_path):
    """The elf of the earlier build must not be summed under the new build's manifest."""
    here = tmp_path / "artifact"
    here.mkdir()
    assert bed.run_script("build", "arm", "--out", ".", cwd=here).returncode == 0
    patch = bed.checkout / FIRMWARE / "patches" / "v3_7-first.patch"
    patch.write_text(patch.read_text().replace("patched by", "again patched by"))
    run = bed.run_script("build", "arm", "--out", ".", cwd=here)
    assert run.returncode == 0, run.stderr
    assert "again patched by v3_7-first.patch" in (here / "cov.elf").read_text()
    assert bed.run_script("verify", "arm", "--out", ".", cwd=here).returncode == 0


def test_a_build_that_fails_keeps_the_old_elves_and_verify_refuses(bed):
    """A bootable elf is never removed before its replacement is complete."""
    _built(bed)
    before = {u: (bed.out / f"{u}.elf").read_bytes() for u in X86}
    run = bed.run_script("build", "x86", fail_build="build/v4_4_lfs")
    assert run.returncode != 0
    assert {u: (bed.out / f"{u}.elf").read_bytes() for u in X86} == before
    assert bed.run_script("verify", "x86").returncode == 1
    assert bed.run_script("verify", "arm").returncode == 0, "the other group is not touched"


def test_the_elves_are_published_only_once_every_unit_of_the_run_is_built(bed):
    run = bed.run_script("build", "x86", "arm", fail_build="build/no_fs_arm")
    assert run.returncode != 0
    assert not list(bed.out.glob("*.elf"))


# --- the reader's group list is asked for, and its failure ends the run -------------------------


def _reader_says(bed: ZephyrBed, new: str) -> None:
    reader = bed.checkout / "scripts/bed/zephyr_guests.py"
    text = reader.read_text()
    changed = text.replace('    return list(table["groups"])', new)
    assert changed != text
    reader.write_text(changed)


@pytest.mark.parametrize("verb", ["verify", "build"])
def test_a_group_list_the_reader_cannot_give_ends_the_run_with_its_message(bed, verb):
    _reader_says(bed, '    raise RefusalError("the group list is down")')
    run = bed.run_script(verb)
    assert run.returncode == 1
    assert "the group list is down" in run.stderr
    assert run.calls == []


@pytest.mark.parametrize("verb", ["verify", "build"])
def test_an_empty_group_list_is_refused_never_taken_for_nothing_to_check(bed, verb):
    _reader_says(bed, "    return []")
    run = bed.run_script(verb)
    assert run.returncode == 1
    assert "no group" in run.stderr
    assert run.calls == []


# --- what the build honours from the caller's environment --------------------------------------

_HONOURED = (
    "BOARD",
    "BOARD_ROOT",
    "CONF_FILE",
    "DTC_OVERLAY_FILE",
    "EXTRA_CONF_FILE",
    "EXTRA_DTC_OVERLAY_FILE",
    "EXTRA_ZEPHYR_MODULES",
    "OVERLAY_CONFIG",
    "SHIELD",
    "SNIPPET",
    "ZEPHYR_EXTRA_MODULES",
    "ZEPHYR_TOOLCHAIN_VARIANT",
)
"""Names that Zephyr's CMake or west read from the environment and that change what is built."""


def _build_env(bed: ZephyrBed, unit: str) -> "dict[str, str]":
    line = next(row for row in _elf(bed, unit).splitlines() if row.startswith("env: "))
    return dict(item.split("=", 1) for item in line.removeprefix("env: ").split())


def test_the_environment_that_changes_a_build_is_cleared_and_no_zephyrrc_is_read(bed):
    (bed.home / ".zephyrrc").write_text(
        f'echo ran > "{bed.home}/rc-ran"\nexport EXTRA_ZEPHYR_MODULES=/from/the/rc\n'
    )
    run = bed.run_script("build", "arm", **{name: f"/from/the/caller/{name}" for name in _HONOURED})
    assert run.returncode == 0, run.stderr
    assert not (bed.home / "rc-ran").exists()
    for unit in ARM:
        version = _guest(bed, unit)["version"]
        sdk = bed.table["versions"][version]["sdk"]
        assert _build_env(bed, unit) == {
            "ZEPHYR_BASE": f"{bed.home}/zephyrproject-{version}/zephyr",
            "ZEPHYR_SDK_INSTALL_DIR": f"{bed.home}/zephyr-sdk-{sdk}",
        }, unit


# --- a directory this script did not make is never reset, cleaned, deleted or added to ----------


def _snapshot(*roots: Path) -> dict:
    """Every path under *roots* with what is in it: bytes, link target or directory."""
    found: dict = {}
    for root in roots:
        for path in [root, *sorted(root.rglob("*"))] if root.exists() else []:
            if path.name == ".zephyr-build.lock":
                continue  # what every run, a refused one too, opens to take its lock
            if path.is_symlink():
                found[str(path)] = ("link", str(path.readlink()))
            elif path.is_dir():
                found[str(path)] = "dir"
            else:
                found[str(path)] = path.read_bytes()
    return found


def _in(path: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        env=git_env(path),
    )


def _unmark(bed: ZephyrBed, *patterns: str) -> None:
    for pattern in patterns:
        for mark in bed.home.glob(pattern):
            mark.unlink()


WORKSPACE_MARKS = ("zephyrproject-*/.otto-zephyr-build",)
SDK_MARKS = ("zephyr-sdk-*/cmake/.otto-zephyr-build",)
BUILD_MARKS = ("build/*.otto-zephyr",)


def _wrong_tag(bed: ZephyrBed) -> None:
    _in(bed.home / "zephyrproject-v3_7/zephyr", "commit", "--allow-empty", "-qm", "local")


def _no_tag(bed: ZephyrBed) -> None:
    _in(bed.home / "zephyrproject-v3_7/zephyr", "tag", "-d", "v3.7.2")


def _local_work_at_the_tag(bed: ZephyrBed) -> None:
    tree = bed.home / "zephyrproject-v3_7/zephyr"
    _append(tree / "scripts/requirements.txt")
    (tree / "reports").mkdir()
    (tree / "reports/run.txt").write_text("a person's results\n")
    (tree / "ignored-notes").write_text("ignored by the tree's own rules\n")


_STATES = [_wrong_tag, _no_tag, _local_work_at_the_tag]


def _someone_elses_workspaces(bed: ZephyrBed, state) -> None:
    """Workspaces that were made by hand (no mark of this script), one of them in *state*."""
    _built(bed, "x86")
    _unmark(bed, *WORKSPACE_MARKS)
    state(bed)


@pytest.mark.parametrize("state", _STATES, ids=lambda f: f.__name__.strip("_"))
def test_workspaces_without_this_scripts_mark_are_refused_by_name_and_left_as_they_were(bed, state):
    _someone_elses_workspaces(bed, state)
    before = _snapshot(bed.home)
    run = bed.run_script("build", "x86")
    assert run.returncode == 1
    for version in ("v2_7", "v3_7", "v4_4"):
        assert f"{bed.home}/zephyrproject-{version}" in run.stderr
    assert "--adopt" in run.stderr
    assert run.calls == [], "refused before anything ran"
    assert _snapshot(bed.home) == before


@pytest.mark.parametrize("state", _STATES, ids=lambda f: f.__name__.strip("_"))
def test_adopt_takes_such_a_workspace_over_and_the_build_then_resets_it(bed, state):
    _someone_elses_workspaces(bed, state)
    run = bed.run_script("build", "x86", "--adopt")
    assert run.returncode == 0, run.stderr
    tree = bed.home / "zephyrproject-v3_7"
    assert (tree / ".otto-zephyr-build").is_file()
    assert not (tree / "zephyr/reports").exists()
    assert not (tree / "zephyr/ignored-notes").exists()
    assert "one more line" not in (tree / "zephyr/scripts/requirements.txt").read_text()
    assert bed.run_script("build", "x86").returncode == 0, "adopted: later runs need no option"


def test_a_refused_build_starts_nothing_else_and_makes_no_output_directory(bed, tmp_path):
    _someone_elses_workspaces(bed, _no_tag)
    out = tmp_path / "artifact"
    run = bed.run_script("build", "x86", "--out", str(out))
    assert run.returncode == 1
    assert not out.exists()


def test_a_workspace_the_script_made_stays_its_own_after_the_run_is_cut_off(bed):
    run = bed.run_script("build", "arm", kill_when=f"-d {bed.home}/build/cov_base")
    assert run.returncode != 0
    assert (bed.home / "zephyrproject-v3_7/.otto-zephyr-build").is_file()
    assert bed.run_script("build", "arm").returncode == 0, "the cut-off run's workspace is its own"


def test_a_clean_build_marks_every_workspace_sdk_and_build_directory_it_made(bed):
    _built(bed)
    assert sorted(p.parent.name for p in bed.home.glob("zephyrproject-*/.otto-zephyr-build")) == [
        "zephyrproject-v2_7",
        "zephyrproject-v3_7",
        "zephyrproject-v4_4",
    ]
    sdk_marks = bed.home.glob("zephyr-sdk-*/cmake/.otto-zephyr-build")
    owners = sorted(p.parent.parent.name for p in sdk_marks)
    assert owners == ["zephyr-sdk-0.16.8", "zephyr-sdk-1.0.1"]
    assert len(list(bed.home.glob("build/*.otto-zephyr"))) == 7
    unfinished = list(bed.home.glob("zephyr-sdk-*/cmake/.otto-zephyr-setup"))
    assert not unfinished, "no set-up left in progress"


def test_an_sdk_that_lacks_the_toolchain_and_has_no_mark_is_refused_and_left_as_it_was(bed):
    _built(bed, "x86")
    _unmark(bed, *SDK_MARKS)
    shutil.rmtree(bed.home / "zephyr-sdk-0.16.8/x86_64-zephyr-elf")
    before = _snapshot(bed.home)
    run = bed.run_script("build", "x86")
    assert run.returncode == 1
    assert f"{bed.home}/zephyr-sdk-0.16.8" in run.stderr
    assert "--adopt" in run.stderr
    assert run.calls == []
    assert _snapshot(bed.home) == before


def test_adopt_adds_the_toolchain_to_such_an_sdk_without_the_host_tools_of_a_new_one(bed):
    _built(bed, "x86")
    _unmark(bed, *SDK_MARKS)
    shutil.rmtree(bed.home / "zephyr-sdk-0.16.8/x86_64-zephyr-elf")
    run = bed.run_script("build", "x86", "--adopt")
    assert run.returncode == 0, run.stderr
    setups = [c for c in run.calls if c.startswith("setup.sh")]
    assert setups == ["setup.sh -t x86_64-zephyr-elf -c"]
    assert (bed.home / "zephyr-sdk-0.16.8/cmake/.otto-zephyr-build").is_file()


def test_an_sdk_that_has_the_toolchain_is_used_untouched_whoever_made_it(bed):
    _built(bed, "x86")
    _unmark(bed, *SDK_MARKS)
    before = _snapshot(*bed.home.glob("zephyr-sdk-*"))
    run = bed.run_script("build", "x86")
    assert run.returncode == 0, run.stderr
    assert [c for c in run.calls if c.startswith(("wget", "setup.sh"))] == []
    assert _snapshot(*bed.home.glob("zephyr-sdk-*")) == before


def test_a_build_directory_without_this_scripts_mark_is_refused_and_adopt_takes_it(bed):
    held = bed.home / "build/v3_7_lfs"
    held.mkdir(parents=True)
    (held / "CMakeCache.txt").write_text("somebody's build\n")
    before = _snapshot(bed.home)
    run = bed.run_script("build", "x86")
    assert run.returncode == 1
    assert str(held) in run.stderr
    assert run.calls == []
    assert _snapshot(bed.home) == before
    adopted = bed.run_script("build", "x86", "--adopt")
    assert adopted.returncode == 0, adopted.stderr
    assert (bed.home / "build/v3_7_lfs.otto-zephyr").is_file()


def test_adopt_belongs_to_build_alone(bed):
    run = bed.run_script("verify", "x86", "--adopt")
    assert run.returncode == 2
    assert "usage" in run.stderr


def test_a_reset_removes_files_the_trees_own_rules_ignore_in_a_workspace_the_script_owns(bed):
    """A file that a deleted patch made under an ignored name must go with the patch."""
    _built(bed, "x86")
    left = bed.home / "zephyrproject-v3_7/zephyr/ignored-by-a-patch"
    left.write_text("from a patch that is gone\n")
    _built(bed, "x86")
    assert not left.exists()


# --- an SDK whose set-up did not finish is never taken for installed ---------------------------


@pytest.mark.parametrize("how", ["STUB_SETUP_FAIL", "STUB_SETUP_KILL"])
def test_an_sdk_whose_first_setup_stopped_after_the_toolchain_is_made_again_with_its_host_tools(
    bed, how
):
    sdk = bed.home / "zephyr-sdk-0.16.8"
    run = bed.run_script("build", "x86", **{how: "1"})
    assert run.returncode != 0
    assert (sdk / "x86_64-zephyr-elf").is_dir(), "the oracle: it stopped after the toolchain"
    assert (sdk / "cmake/.otto-zephyr-setup").is_file()
    again = bed.run_script("build", "x86")
    assert again.returncode == 0, again.stderr
    assert "setup.sh -t x86_64-zephyr-elf -h -c" in again.calls
    assert (sdk / "hosttools").is_file()
    assert not (sdk / "cmake/.otto-zephyr-setup").exists()
    assert bed.run_script("verify", "x86").returncode == 0


def test_the_mark_of_an_sdk_in_set_up_is_in_the_tree_before_it_is_moved_into_place(bed):
    run = _built(bed, "x86")
    found = [c for c in run.calls if c.startswith("mv-found-setup-marker")]
    assert len(found) == 2, "once per SDK, at its move"


@pytest.mark.parametrize("how", ["STUB_SETUP_FAIL", "STUB_SETUP_KILL"])
def test_a_toolchain_whose_add_stopped_is_removed_and_added_again_and_the_rest_is_kept(bed, how):
    _built(bed, "x86")
    sdk = bed.home / "zephyr-sdk-0.16.8"
    run = bed.run_script("build", "arm", **{how: "1"})
    assert run.returncode != 0
    (sdk / "arm-zephyr-eabi/partial").write_text("a compiler cut off in its tar\n")
    again = bed.run_script("build", "arm")
    assert again.returncode == 0, again.stderr
    assert not (sdk / "arm-zephyr-eabi/partial").exists()
    assert [c for c in again.calls if c.startswith("setup.sh")][:1] == [
        "setup.sh -t arm-zephyr-eabi -c"
    ]
    assert not [c for c in again.calls if c.startswith(("wget", "setup.sh")) and " -h" in c]
    assert (sdk / "hosttools").is_file(), "the good SDK's host tools were not touched"
    assert (sdk / "x86_64-zephyr-elf").is_dir()
    assert not list(bed.home.glob("zephyr-sdk-*/cmake/.otto-zephyr-setup"))


def test_an_sdk_with_no_mark_of_a_set_up_is_never_taken_for_half_made(bed):
    """Every SDK that exists today has none: it is used, not reinstalled."""
    _built(bed, "x86")
    before = _snapshot(*bed.home.glob("zephyr-sdk-*"))
    run = _built(bed, "x86")
    assert [c for c in run.calls if c.startswith(("wget", "setup.sh"))] == []
    assert _snapshot(*bed.home.glob("zephyr-sdk-*")) == before


# --- the qemu verb: only the qemu of the x86 guests' SDK, from the firmware directory -----------

QEMU = "sysroots/x86_64-pokysdk-linux/usr/bin/qemu-system-i386"


def _qemu_at_home(bed: ZephyrBed) -> Path:
    """Make the install root the scratch home, and return the qemu SDK's directory."""
    bed.edit_table(lambda table: table.__setitem__("install_root", str(bed.home)))
    return bed.home / f"zephyr-sdk-{bed.table['groups']['x86']['qemu_sdk']}"


def _firmware_with_hosttools(bed: ZephyrBed) -> Path:
    """A directory that holds the host tools as the firmware job leaves them."""
    where = bed.root / "firmware-job"
    where.mkdir()
    shutil.copy(bed.state / "sdk" / f"hosttools_{HOST}.tar.xz", where / HOSTTOOLS)
    return where


def test_the_qemu_verb_installs_from_the_given_directory_and_downloads_nothing(bed):
    sdk = _qemu_at_home(bed)
    run = bed.run_script("qemu", str(_firmware_with_hosttools(bed)))
    assert run.returncode == 0, run.stderr
    assert (sdk / QEMU).is_file()
    assert (sdk / QEMU).stat().st_mode & 0o111
    assert not [c for c in run.calls if c.startswith("wget")]
    assert f"hosttools-installer -y -d {sdk}" in run.calls
    assert not [c for c in run.calls if c.startswith("setup.sh")]
    assert not list(bed.home.glob("*.part"))


def test_the_qemu_verb_installs_from_what_a_build_left(bed):
    sdk = _qemu_at_home(bed)
    _built(bed, "x86")
    shutil.rmtree(sdk)
    run = bed.run_script("qemu", str(bed.out))
    assert run.returncode == 0, run.stderr
    assert (sdk / QEMU).is_file()
    assert not [c for c in run.calls if c.startswith("wget")]


def test_the_qemu_verb_fails_when_the_installer_of_the_tarball_fails(bed):
    sdk = _qemu_at_home(bed)
    where = str(_firmware_with_hosttools(bed))
    run = bed.run_script("qemu", where, STUB_INSTALLER_FAIL="1")
    assert run.returncode != 0
    again = bed.run_script("qemu", where)
    assert again.returncode != 0, "what the failed installer left is refused, not taken for done"
    assert str(sdk) in again.stderr


def test_the_qemu_verb_refuses_a_tarball_that_is_not_the_pinned_one_before_unpacking(bed):
    sdk = _qemu_at_home(bed)
    where = _firmware_with_hosttools(bed)
    (where / HOSTTOOLS).write_bytes(b"another tarball")
    run = bed.run_script("qemu", str(where))
    assert run.returncode != 0
    assert "wrong checksum" in run.stderr
    assert not sdk.exists()
    assert (where / HOSTTOOLS).read_bytes() == b"another tarball", "a given file is never removed"


def test_the_qemu_verb_refuses_a_directory_without_the_tarball_naming_the_file(bed):
    sdk = _qemu_at_home(bed)
    empty = bed.root / "empty"
    empty.mkdir()
    run = bed.run_script("qemu", str(empty))
    assert run.returncode != 0
    assert HOSTTOOLS in run.stderr
    assert not sdk.exists()
    assert not [c for c in run.calls if c.startswith("wget")]


def test_the_qemu_verb_refuses_every_existing_directory_naming_it_and_leaves_it(bed):
    sdk = _qemu_at_home(bed)
    _built(bed, "x86")
    assert (sdk / QEMU).is_file(), "the oracle: a whole SDK has its qemu"
    before = _snapshot(sdk)
    run = bed.run_script("qemu", str(bed.out))
    assert run.returncode != 0
    assert str(sdk) in run.stderr
    assert not [c for c in run.calls if c.startswith("wget")]
    assert _snapshot(sdk) == before


def test_build_refuses_a_directory_that_holds_only_the_qemu_before_it_touches_anything(bed):
    sdk = _qemu_at_home(bed)
    assert bed.run_script("qemu", str(_firmware_with_hosttools(bed))).returncode == 0
    before = _snapshot(bed.home)
    run = bed.run_script("build", "x86")
    assert run.returncode != 0
    assert str(sdk) in run.stderr
    assert "not made by this script" in run.stderr
    assert not [c for c in run.calls if c.startswith(("setup.sh", "git", "west", "wget"))]
    assert _snapshot(bed.home) == before, "no workspace, venv, manifest or output was made"


@pytest.mark.parametrize("args", [(), ("a", "b")], ids=["no directory", "two"])
def test_the_qemu_verb_takes_one_directory(bed, args):
    run = bed.run_script("qemu", *args)
    assert run.returncode == 2
    assert "usage" in run.stderr
    assert run.calls == []


# --- a venv is under the same rule: marks inside it, refused when not the script's -------------

_VENV_MARK = ".otto-zephyr-build"
_VENV_INCOMPLETE = ".otto-zephyr-incomplete"


def _a_persons_venv(bed: ZephyrBed) -> Path:
    venv = bed.home / "zephyr-venv-v3_7"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin/activate").write_text("deactivate() { :; }\n")
    (venv / "bin/mine").write_text("a person's tool\n")
    return venv


def test_a_venv_whose_creation_was_cut_off_is_made_again(bed):
    venv = bed.home / "zephyr-venv-v3_7"
    (venv / "bin").mkdir(parents=True)
    (venv / "half").write_text("cut off\n")
    (venv / _VENV_MARK).write_text("")
    (venv / _VENV_INCOMPLETE).write_text("")
    run = _built(bed, "arm")
    assert not (venv / "half").exists()
    assert (venv / "bin/activate").is_file()
    assert f"python3 -m venv {venv}" in run.calls
    assert not list(bed.home.glob("zephyr-venv-*/" + _VENV_INCOMPLETE))


def test_a_clean_build_marks_each_venv_and_leaves_none_unfinished(bed):
    _built(bed)
    assert len(list(bed.home.glob(f"zephyr-venv-*/{_VENV_MARK}"))) == 3
    assert not list(bed.home.glob(f"zephyr-venv-*/{_VENV_INCOMPLETE}"))
    assert not list(bed.home.glob("*.incomplete")), "no mark beside a venv"


def test_a_venv_a_person_made_after_a_cut_off_run_is_refused_and_left_as_it_was(bed):
    """An old mark beside the directory (the first design's) must not condemn what is there now."""
    venv = _a_persons_venv(bed)
    (bed.home / "zephyr-venv-v3_7.incomplete").write_text("from a run that was cut off\n")
    before = _snapshot(bed.home)
    run = bed.run_script("build", "arm")
    assert run.returncode == 1
    assert str(venv) in run.stderr
    assert "--adopt" in run.stderr
    assert run.calls == []
    assert _snapshot(bed.home) == before


def test_adopt_takes_a_persons_venv_over_and_keeps_what_is_in_it(bed):
    venv = _a_persons_venv(bed)
    run = bed.run_script("build", "arm", "--adopt")
    assert run.returncode == 0, run.stderr
    assert (venv / "bin/mine").read_text() == "a person's tool\n"
    assert (venv / _VENV_MARK).is_file()
    assert not (venv / _VENV_INCOMPLETE).exists()
    assert f"python3 -m venv {venv}" not in run.calls, "a good venv is kept"


# --- empty directories are nobody's, and a removal is a rename first ---------------------------


@pytest.mark.parametrize("name", ["zephyrproject-v3_7", "zephyr-venv-v3_7", "zephyr-sdk-0.16.8"])
def test_an_empty_directory_of_a_name_the_script_uses_is_taken_without_a_refusal(bed, name):
    (bed.home / name).mkdir()
    run = bed.run_script("build", "arm")
    assert run.returncode == 0, run.stderr


def test_an_empty_build_directory_is_taken_without_a_refusal(bed):
    (bed.home / "build/cov_base").mkdir(parents=True)
    assert bed.run_script("build", "arm").returncode == 0


def test_a_workspace_is_renamed_to_a_name_of_the_scripts_own_before_it_is_deleted(bed):
    _built(bed, "x86")
    bed.edit_table(lambda t: t["versions"]["v4_4"].update(tag="v3.7.2"))
    run = _built(bed, "x86")
    moves = [c for c in run.calls if c.startswith("mv ") and "zephyrproject-v4_4 " in c]
    assert len(moves) == 1, moves
    assert re.search(r"/\.otto-zephyr-trash\.\w+/gone$", moves[0])
    assert not list(bed.home.glob(".otto-zephyr-trash.*")), "and removed after"


def test_what_a_run_cut_off_during_a_removal_left_is_removed_by_the_next_run(bed):
    left = bed.home / ".otto-zephyr-trash.abc123" / "gone" / "zephyr"
    left.mkdir(parents=True)
    (left / "half").write_text("a workspace being deleted\n")
    _built(bed, "arm")
    assert not list(bed.home.glob(".otto-zephyr-trash.*"))


def test_an_sdk_set_up_that_did_not_finish_is_renamed_away_whole(bed):
    bed.run_script("build", "x86", STUB_SETUP_FAIL="1")
    run = _built(bed, "x86")
    assert [c for c in run.calls if c.startswith("mv ") and c.endswith("/gone")], run.calls
    assert not list(bed.home.glob(".otto-zephyr-trash.*"))


def test_an_empty_or_unreadable_setup_mark_starts_that_sdk_again(bed):
    """A full disk can cut the write of the mark after the SDK was moved into place."""
    sdk = bed.home / "zephyr-sdk-0.16.8"
    _built(bed, "x86")
    (sdk / "x86_64-zephyr-elf" / "partial").write_text("a compiler cut off\n")
    (sdk / "cmake/.otto-zephyr-setup").write_text("")
    run = bed.run_script("build", "x86")
    assert run.returncode == 0, run.stderr
    assert "setup.sh -t x86_64-zephyr-elf -h -c" in run.calls
    assert not (sdk / "x86_64-zephyr-elf" / "partial").exists()
    assert not (sdk / "cmake/.otto-zephyr-setup").exists()
    assert (sdk / "hosttools").is_file()


def test_a_build_directorys_mark_is_dropped_when_its_directory_is_gone(bed):
    _built(bed, "x86")
    shutil.rmtree(bed.home / "build/v3_7_lfs")
    mark = bed.home / "build/v3_7_lfs.otto-zephyr"
    assert mark.exists(), "the oracle: the mark outlives the directory"
    run = bed.run_script("build", "x86", fail_build="build/v2_7_fat_ram")
    assert run.returncode != 0
    assert not mark.exists()


# --- west and the build run in a clean environment ---------------------------------------------

_STRAY = (
    "ZEPHYR_MODULES",
    "FILE_SUFFIX",
    "APPLICATION_CONFIG_DIR",
    "DTS_EXTRA_CPPFLAGS",
    "DTS_ROOT",
    "SOC_ROOT",
    "ARCH_ROOT",
    "MODULE_EXT_ROOT",
    "SCA_ROOT",
    "SNIPPET_ROOT",
    "TOOLCHAIN_ROOT",
    "CFLAGS",
    "PYTHONPATH",
    "SOMETHING_ELSE",
    *_HONOURED,
)
_NEEDED = {
    "http_proxy": "http://proxy.example:3128",
    "HTTPS_PROXY": "http://proxy.example:3128",
    "SSL_CERT_FILE": "/etc/ssl/ca.pem",
    "LANG": "C.UTF-8",
}


def test_no_stray_variable_reaches_west_and_the_ones_a_machine_needs_do(bed):
    stray = dict.fromkeys(_STRAY, "/stray")
    run = bed.run_script("build", "arm", **stray, **_NEEDED)
    assert run.returncode == 0, run.stderr
    for unit in ARM:
        line = next(r for r in _elf(bed, unit).splitlines() if r.startswith("names: "))
        names = set(line.removeprefix("names: ").split())
        assert not names & set(_STRAY), (unit, sorted(names & set(_STRAY)))
        assert {"PATH", "HOME", "LC_ALL", "ZEPHYR_BASE", "ZEPHYR_SDK_INSTALL_DIR"} <= names, unit
        assert set(_NEEDED) <= names, unit


# --- a link is looked through: a link to a person's directory is theirs -------------------------

_LINKED = {
    "workspace": ("zephyrproject-v3_7", "x86"),
    "venv": ("zephyr-venv-v3_7", "x86"),
    "sdk": ("zephyr-sdk-0.16.8", "x86"),
    "build directory": ("build/v3_7_lfs", "x86"),
}


def _link_to_a_full_directory(bed: ZephyrBed, name: str) -> Path:
    target = bed.root / "elsewhere" / name.replace("/", "_")
    (target / "inner").mkdir(parents=True)
    (target / "keep.txt").write_text("a person's data\n")
    (target / "inner/deep.txt").write_text("more of it\n")
    link = bed.home / name
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)
    return target


@pytest.mark.parametrize("kind", list(_LINKED))
def test_a_link_to_a_full_unmarked_directory_is_refused_and_both_are_left_as_they_were(bed, kind):
    name, group = _LINKED[kind]
    target = _link_to_a_full_directory(bed, name)
    before = _snapshot(bed.home, target)
    run = bed.run_script("build", group)
    assert run.returncode == 1
    assert f"{bed.home}/{name}" in run.stderr
    assert "--adopt" in run.stderr
    assert run.calls == []
    assert _snapshot(bed.home, target) == before


@pytest.mark.parametrize("kind", list(_LINKED))
def test_a_link_to_nowhere_is_refused_and_never_written_through(bed, kind):
    name, group = _LINKED[kind]
    target = bed.root / "nowhere" / "gone"
    link = bed.home / name
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)
    before = _snapshot(bed.home)
    run = bed.run_script("build", group)
    assert run.returncode == 1
    assert f"{bed.home}/{name}" in run.stderr
    assert run.calls == []
    assert _snapshot(bed.home) == before
    assert not target.exists()
    assert not target.parent.exists()


def test_adopting_a_link_to_nowhere_fails_loudly_and_makes_nothing_at_its_target(bed):
    target = bed.root / "nowhere" / "gone"
    (bed.home / "zephyrproject-v3_7").symlink_to(target)
    run = bed.run_script("build", "arm", "--adopt")
    assert run.returncode != 0
    assert not target.exists()


def test_a_linked_complete_unmarked_sdk_is_used_untouched(bed):
    _built(bed, "x86")
    _unmark(bed, *SDK_MARKS)
    real = bed.root / "elsewhere" / "sdk"
    real.mkdir(parents=True)
    moved = real / "zephyr-sdk-0.16.8"
    (bed.home / "zephyr-sdk-0.16.8").rename(moved)
    (bed.home / "zephyr-sdk-0.16.8").symlink_to(moved)
    before = _snapshot(moved)
    run = bed.run_script("build", "x86")
    assert run.returncode == 0, run.stderr
    assert [c for c in run.calls if c.startswith(("wget", "setup.sh"))] == []
    assert _snapshot(moved) == before


def test_a_link_to_a_directory_with_the_mark_is_the_scripts_own(bed):
    _built(bed, "arm")
    real = bed.root / "elsewhere"
    real.mkdir()
    (bed.home / "zephyrproject-v3_7").rename(real / "ws")
    (bed.home / "zephyrproject-v3_7").symlink_to(real / "ws")
    assert bed.run_script("build", "arm").returncode == 0


# --- a mark whose content decides a removal is never written in place ---------------------------


def test_the_setup_mark_is_written_under_a_temporary_name_and_moved_into_place(bed):
    first = _built(bed, "x86")
    marks = [c for c in first.calls if c.startswith("mv ") and c.endswith("/.otto-zephyr-setup")]
    assert len(marks) == 2, marks
    assert all(c.split()[1].endswith("/.otto-zephyr-setup.tmp") for c in marks), marks
    added = _built(bed, "arm")
    marks = [c for c in added.calls if c.startswith("mv ") and c.endswith("/.otto-zephyr-setup")]
    assert len(marks) == 2, marks
    assert not list(bed.home.glob("zephyr-sdk-*/cmake/.otto-zephyr-setup*"))


# --- west's own configuration stays out of the build --------------------------------------------


def test_west_gets_no_global_or_system_configuration_whatever_the_caller_sets(bed):
    run = bed.run_script(
        "build",
        "arm",
        WEST_CONFIG_GLOBAL="/stray/global",
        WEST_CONFIG_SYSTEM="/stray/system",
        WEST_CONFIG_LOCAL="/stray/local",
    )
    assert run.returncode == 0, run.stderr
    for unit in ARM:
        text = _elf(bed, unit)
        assert "west-config: global=/dev/null system=/dev/null" in text, unit
        assert "west-config-local: unset" in text, unit


# --- nothing of the script's sits where the SDK's own CMake globs for a toolchain ---------------

_TOOLCHAINS = {"x86_64-zephyr-elf", "arm-zephyr-eabi"}


def _where_the_sdk_globs(bed: ZephyrBed) -> "dict[str, set[str]]":
    """The entries, dot files included, at the top level of each SDK and in its gnu/."""
    found: "dict[str, set[str]]" = {}
    for sdk in sorted(bed.home.glob("zephyr-sdk-*")):
        for where in (sdk, sdk / "gnu"):
            if where.is_dir():
                found[str(where)] = {p.name for p in where.iterdir()}
    return found


def _nothing_of_ours(bed: ZephyrBed) -> None:
    for where, names in _where_the_sdk_globs(bed).items():
        ours = {n for n in names if n.startswith(".otto") or "otto" in n}
        assert not ours, (where, ours)
        assert {n for n in names if "-zephyr-" in n or n.endswith("-zephyr-elf")} <= _TOOLCHAINS


def test_after_an_install_no_entry_of_the_scripts_is_at_the_top_of_an_sdk_or_in_its_gnu(bed):
    _built(bed)
    assert _where_the_sdk_globs(bed), "the oracle: there are SDKs to look at"
    _nothing_of_ours(bed)
    assert (bed.home / "zephyr-sdk-0.16.8/cmake/.otto-zephyr-build").is_file()


@pytest.mark.parametrize("how", ["STUB_SETUP_FAIL", "STUB_SETUP_KILL"])
def test_while_a_setup_is_unfinished_no_entry_of_the_scripts_is_where_the_sdk_globs(bed, how):
    assert bed.run_script("build", "x86", **{how: "1"}).returncode != 0
    assert (bed.home / "zephyr-sdk-0.16.8/cmake/.otto-zephyr-setup").is_file()
    _nothing_of_ours(bed)
    _built(bed, "x86")
    assert bed.run_script("build", "arm", **{how: "1"}).returncode != 0
    _nothing_of_ours(bed)


def test_the_west_stub_fails_the_build_on_an_entry_the_sdks_cmake_would_take_for_a_toolchain(bed):
    """The oracle for the tests above: the stub acts like the SDK's glob."""
    _built(bed, "arm")
    (bed.home / "zephyr-sdk-0.16.8/.stray-zephyr-thing").write_text("")
    run = bed.run_script("build", "arm")
    assert run.returncode != 0
    assert "unable to find the toolchain" in run.stderr


# --- a run cut off while git was working leaves locks that its own next run removes -------------

_CHANGING = ".otto-zephyr-changing"


def _lock_in_a_module(bed: ZephyrBed) -> Path:
    module = bed.home / "zephyrproject-v3_7/modules/hal/one"
    (module / ".git").mkdir(parents=True)
    (module / "package.lock").write_text("a tracked file of the module\n")
    lock = module / ".git/shallow.lock"
    lock.write_text("")
    return lock


def test_a_clean_build_leaves_no_changing_mark_and_a_cut_off_one_leaves_it(bed):
    _built(bed, "arm")
    assert not list(bed.home.glob(f"zephyrproject-*/{_CHANGING}"))
    run = bed.run_script("build", "arm", kill_when=f"-d {bed.home}/build/cov_base")
    assert run.returncode != 0
    assert (bed.home / f"zephyrproject-v3_7/{_CHANGING}").is_file()
    assert _built(bed, "arm").returncode == 0
    assert not list(bed.home.glob(f"zephyrproject-*/{_CHANGING}"))


def test_locks_a_kill_left_in_the_tree_and_in_a_module_are_removed_by_the_next_run(bed):
    _built(bed, "arm")
    run = bed.run_script("build", "arm", kill_when=f"-d {bed.home}/build/cov_base")
    assert run.returncode != 0
    tree = bed.home / "zephyrproject-v3_7/zephyr"
    (tree / ".git/index.lock").write_text("")
    module_lock = _lock_in_a_module(bed)
    outside = [tree.parent / "foo.lock", module_lock.parents[1] / "package.lock"]
    outside[0].write_text("not git's\n")
    refused = subprocess.run(
        ["git", "-C", str(tree), "reset", "--hard", "--quiet", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
        env=git_env(tree),
    )
    assert "index.lock" in refused.stderr, "the oracle: the lock stops git"
    again = bed.run_script("build", "arm")
    assert again.returncode == 0, again.stderr
    assert not (tree / ".git/index.lock").exists()
    assert not module_lock.exists()
    assert all(path.is_file() for path in outside), "files outside .git are not touched"
    assert bed.run_script("verify", "arm").returncode == 0


def test_a_lock_without_the_changing_mark_is_somebodys_live_git_and_stays(bed):
    _built(bed, "arm")
    tree = bed.home / "zephyrproject-v3_7/zephyr"
    (tree / ".git/index.lock").write_text("")
    module_lock = _lock_in_a_module(bed)
    run = bed.run_script("build", "arm")
    assert run.returncode != 0
    assert "index.lock" in run.stderr
    assert (tree / ".git/index.lock").exists()
    assert module_lock.exists()


def test_a_clone_cut_off_with_a_lock_in_it_is_made_again(bed):
    run = bed.run_script("build", "arm", STUB_KILL_AFTER_CLONE="1")
    assert run.returncode != 0
    tree = bed.home / "zephyrproject-v3_7/zephyr"
    assert (tree / ".git").is_dir(), "the oracle: the clone was made"
    (tree / ".git/index.lock").write_text("")
    again = bed.run_script("build", "arm")
    assert again.returncode == 0, again.stderr
    assert not (tree / ".git/index.lock").exists()
    assert bed.run_script("verify", "arm").returncode == 0


# --- one build at a time in a home ------------------------------------------------------------

_LOCK = ".zephyr-build.lock"


def _wait_until(condition, seconds: float = 20.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


def test_a_second_build_while_one_runs_is_refused_and_changes_nothing(bed):
    bed.hold(True)
    first = bed.start_script("build", "arm")
    try:
        _wait_until((bed.state / "holding").exists)
        before = _snapshot(bed.home)
        calls = len(bed._calls())
        second = bed.run_script("build", "arm")
        assert second.returncode == 1
        assert _LOCK in second.stderr
        assert "another build" in second.stderr
        assert second.calls == []
        assert len(bed._calls()) == calls
        assert _snapshot(bed.home) == before
    finally:
        bed.hold(False)
        _out, err = first.communicate(timeout=120)
    assert first.returncode == 0, err
    assert bed.run_script("build", "arm").returncode == 0, "a finished run blocks nothing"


def test_a_refused_run_leaves_nothing_that_blocks_the_next(bed):
    bed.hold(True)
    first = bed.start_script("build", "arm")
    try:
        _wait_until((bed.state / "holding").exists)
        assert bed.run_script("build", "arm").returncode == 1
    finally:
        bed.hold(False)
        first.communicate(timeout=120)
    assert bed.run_script("build", "arm").returncode == 0


def test_after_a_kill_of_the_whole_group_the_next_run_goes_on(bed):
    run = bed.run_script("build", "arm", kill_when=f"-d {bed.home}/build/cov_base")
    assert run.returncode != 0
    assert (bed.home / _LOCK).exists(), "the file stays; the lock does not"
    again = bed.run_script("build", "arm")
    assert again.returncode == 0, again.stderr


def test_a_process_that_outlived_a_killed_run_makes_the_next_one_stop_and_say_so(bed):
    """A git or west that survives its script keeps the descriptor, and so the lock."""
    (bed.home / _LOCK).touch()
    with subprocess.Popen(
        ["bash", "-c", f'exec 9>"{bed.home / _LOCK}"; flock -n 9 && echo held && exec sleep 60'],
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as survivor:
        try:
            assert survivor.stdout.readline().strip() == "held"
            before = _snapshot(bed.home)
            run = bed.run_script("build", "arm")
            assert run.returncode == 1
            assert "still alive" in run.stderr
            assert run.calls == []
            assert _snapshot(bed.home) == before
        finally:
            survivor.kill()
    assert bed.run_script("build", "arm").returncode == 0


def test_the_compile_step_does_not_inherit_the_lock(bed):
    """A daemon that ccache or the build started must not hold the lock for ever."""
    (bed.stubs / "west").write_text(
        "#!/bin/bash\n"
        '[ "$1" != build ] || { [ -e /proc/$$/fd/9 ] && echo "fd9-open" >> "$HOME/fd9"; }\n'
        + (bed.stubs / "west").read_text().split("\n", 1)[1]
    )
    run = bed.run_script("build", "arm")
    assert run.returncode == 0, run.stderr
    assert not (bed.home / "fd9").exists()


# --- west init: only .west/config says that it finished -----------------------------------------


def test_a_workspace_with_an_empty_west_directory_is_made_good(bed):
    """west makes `.west` first and its config after: a cut between them leaves a directory that
    `west init` then refuses."""
    tree = bed.home / "zephyrproject-v3_7"
    (tree / ".west").mkdir(parents=True)
    (tree / ".otto-zephyr-build").write_text("")
    run = _built(bed, "arm")
    assert (tree / ".west/config").is_file()
    assert f"west init -l {tree}/zephyr" in run.calls
    assert bed.run_script("verify", "arm").returncode == 0


def test_a_workspace_with_an_empty_west_directory_and_a_clone_at_the_tag_is_made_good(bed):
    _built(bed, "arm")
    config = bed.home / "zephyrproject-v3_7/.west/config"
    config.unlink()
    run = _built(bed, "arm")
    assert config.is_file()
    assert f"west init -l {bed.home}/zephyrproject-v3_7/zephyr" in run.calls


# --- scratch names of the script's own ----------------------------------------------------------


def test_what_a_stranger_left_under_the_old_scratch_names_is_not_removed(bed):
    (bed.out / ".building").mkdir(parents=True)
    (bed.out / ".building/theirs").write_text("a stranger's work\n")
    for name in (".zephyr-trash.mine", ".zephyr-sdk.backup"):
        (bed.home / name).mkdir()
        (bed.home / name / "theirs").write_text("keep\n")
    before = _snapshot(bed.out / ".building", bed.home / ".zephyr-trash.mine")
    before |= _snapshot(bed.home / ".zephyr-sdk.backup")
    _built(bed)
    after = _snapshot(bed.out / ".building", bed.home / ".zephyr-trash.mine")
    after |= _snapshot(bed.home / ".zephyr-sdk.backup")
    assert after == before


def test_the_scratch_directory_has_a_name_of_the_scripts_own_and_is_gone_after_a_build(bed):
    run = bed.run_script("build", "arm", kill_when=f"-d {bed.home}/build/cov_base")
    assert run.returncode != 0
    assert (bed.out / ".otto-zephyr-building").is_dir()
    _built(bed, "arm")
    assert not (bed.out / ".otto-zephyr-building").exists()


# --- --out: only characters that need no quoting ------------------------------------------------


@pytest.mark.parametrize(
    "out", ["a b", "a;b", "a'b", "a$b", "a\nb", "caf\u00e9", "a`b`", "a*b", "a(b)", ""]
)
@pytest.mark.parametrize("verb", ["build", "verify"])
def test_an_out_with_a_character_outside_the_safe_set_is_refused_before_any_change(
    bed, tmp_path, out, verb
):
    before = _snapshot(bed.home)
    run = bed.run_script(verb, "arm", "--out", out)
    assert run.returncode == 1
    assert "--out" in run.stderr
    assert run.calls == []
    assert _snapshot(bed.home) == before
    assert not (bed.home / _LOCK).exists()


def test_the_rule_applies_to_the_resolved_out_and_so_to_the_working_directory(bed, tmp_path):
    spaced = tmp_path / "has space"
    spaced.mkdir()
    run = bed.run_script("build", "arm", "--out", "fw", cwd=spaced)
    assert run.returncode == 1
    assert "has space" in run.stderr
    assert run.calls == []
    assert not (spaced / "fw").exists()
    assert bed.run_script("verify", "arm", "--out", "fw", cwd=spaced).returncode == 1


def test_an_out_of_the_safe_characters_is_accepted(bed):
    run = bed.run_script("build", "arm", "--out", "./fw/a_b-c+d.e")
    assert run.returncode == 0, run.stderr
    assert (bed.home / "fw/a_b-c+d.e/cov.elf").is_file()


# --- --adopt is for a bed host's own provisioner only -------------------------------------------


@pytest.mark.parametrize("name", ["otto", "otto.dev", "", "nobody", "zephyr2"])
@pytest.mark.parametrize("group", ["x86", "arm"])
def test_adopt_on_a_machine_that_is_not_a_bed_host_touches_nothing(bed, name, group):
    """The dev VM is named `otto`: the provisioner's own arguments must not reach its home."""
    (bed.home / "zephyrproject-v3_7").mkdir()
    (bed.home / "zephyrproject-v3_7/theirs").write_text("a developer's workspace\n")
    before = _snapshot(bed.home)
    run = bed.run_script("build", group, "--adopt", STUB_NODENAME=name)
    assert run.returncode == 1
    assert "not a host of the bed" in run.stderr
    assert run.calls == []
    assert _snapshot(bed.home) == before
    assert not (bed.home / _LOCK).exists(), "refused before the lock is taken"


@pytest.mark.parametrize("name", ["zephyr", "zephyr.lab.example", "test1"])
def test_adopt_on_a_bed_host_goes_on(bed, name):
    run = bed.run_script("build", "arm", "--adopt", STUB_NODENAME=name)
    assert run.returncode == 0, run.stderr


def test_without_adopt_the_machines_name_does_not_matter(bed):
    """A runner's firmware job is not a bed host: the ownership marks are what protect a home."""
    run = bed.run_script("build", "arm", STUB_NODENAME="otto")
    assert run.returncode == 0, run.stderr


# --- the architecture is the harness's, not the machine's ---------------------------------------


def test_an_aarch64_host_downloads_the_aarch64_tarballs(bed):
    run = bed.run_script("build", "arm", STUB_MACHINE="aarch64")
    assert run.returncode == 0, run.stderr
    urls = [c for c in run.calls if c.startswith("wget")]
    assert urls
    assert all("linux-aarch64" in u and "linux-x86_64" not in u for u in urls)


def test_a_host_of_another_architecture_is_refused_before_anything_is_downloaded(bed):
    run = bed.run_script("build", "arm", STUB_MACHINE="riscv64")
    assert run.returncode == 1
    assert "riscv64" in run.stderr
    assert not [c for c in run.calls if c.startswith("wget")]


# --- cuts while the elf files are published, and between the files that certify them -------------


def _stale_x86(bed: ZephyrBed) -> "dict[str, bytes]":
    """A complete x86 build, then another build id, so that no unit's next elf equals its last."""
    bed.set_build_id("first")
    _built(bed, "x86")
    old = {u: (bed.out / f"{u}.elf").read_bytes() for u in X86}
    bed.set_build_id("second")
    return old


def test_a_cut_during_the_publication_leaves_each_elf_whole_and_verify_refusing(bed):
    old = _stale_x86(bed)
    run = bed.run_script(
        "build", "x86", STUB_KILL_BEFORE_MV="/.otto-zephyr-building/v2_7_fat_ram.elf"
    )
    assert run.returncode == -signal.SIGKILL
    got = {u: (bed.out / f"{u}.elf").read_bytes() for u in X86}
    built = {u: (bed.home / f"build/{u}/zephyr/zephyr.elf").read_bytes() for u in X86}
    assert all(built[u] != old[u] for u in X86), "the oracle: every unit's bytes changed"
    assert got["v3_7_fat_ram"] == built["v3_7_fat_ram"]
    assert got["v3_7_lfs"] == built["v3_7_lfs"]
    assert got["v2_7_fat_ram"] == old["v2_7_fat_ram"], "the cut: not yet replaced"
    assert got["v4_4_lfs"] == old["v4_4_lfs"]
    scratch = bed.out / ".otto-zephyr-building"
    assert sorted(p.name for p in scratch.glob("*.elf")) == ["v2_7_fat_ram.elf", "v4_4_lfs.elf"]
    assert (scratch / "v2_7_fat_ram.elf").read_bytes() == built["v2_7_fat_ram"]
    assert not (bed.out / "x86.manifest").exists()
    assert not (bed.out / "x86.sha256").exists()
    assert bed.run_script("verify", "x86").returncode == 1


def test_a_cut_between_the_checksums_and_the_manifest_is_refused(bed):
    _stale_x86(bed)
    run = bed.run_script("build", "x86", STUB_KILL_BEFORE_MV="/.otto-zephyr-building/x86.manifest")
    assert run.returncode != 0
    assert (bed.out / "x86.sha256").is_file(), "the oracle: the checksums were published"
    assert not (bed.out / "x86.manifest").exists()
    verdict = bed.run_script("verify", "x86")
    assert verdict.returncode == 1
    assert "x86.manifest" in verdict.stderr


def test_a_cut_between_two_groups_leaves_the_first_complete_and_the_second_refused(bed):
    run = bed.run_script(
        "build", "x86", "arm", STUB_KILL_BEFORE_MV="/.otto-zephyr-building/cov.elf"
    )
    assert run.returncode != 0
    assert bed.run_script("verify", "x86").returncode == 0
    assert bed.run_script("verify", "arm").returncode == 1
    assert not (bed.out / "arm.manifest").exists()
    again = bed.run_script("build", "x86", "arm")
    assert again.returncode == 0, again.stderr
    assert bed.run_script("verify").returncode == 0


# --- workspaces: the products' part of the build ---------------------------------------------


@pytest.fixture
def root_bed(bed: ZephyrBed, tmp_path: Path) -> ZephyrBed:
    """A bed whose table's install root is a directory of its own, apart from the home: the
    case of a user whose home is not where the tests and the lab file look."""
    root = tmp_path / "install-root"
    root.mkdir()
    bed.edit_table(lambda table: table.update(install_root=str(root)))
    return bed


def _root(bed: ZephyrBed) -> Path:
    return Path(bed.table["install_root"])


def test_workspaces_make_the_arm_versions_under_the_install_root_and_build_nothing(root_bed):
    bed = root_bed
    run = bed.run_script("workspaces", "arm")
    assert run.returncode == 0, run.stderr
    root = _root(bed)
    for version, sdk in (("v3_7", "0.16.8"), ("v4_4", "1.0.1")):
        assert (root / f"zephyrproject-{version}" / ".west" / "config").is_file()
        assert (root / f"zephyr-venv-{version}" / "bin" / "activate").is_file()
        assert (root / f"zephyr-sdk-{sdk}").is_dir()
    assert not (root / "zephyrproject-v2_7").exists(), "x86's version is not the group's"
    assert _builds(run) == []
    assert not bed.out.exists(), "no firmware directory in the home: nothing was built"
    assert not (root / bed.table["firmware_dir"]).exists(), "nor in the install root"
    assert sorted(p.name for p in bed.home.iterdir() if p.name.startswith("zephyr")) == []


def test_workspaces_apply_the_versions_patches_like_a_build_does(root_bed):
    run = root_bed.run_script("workspaces", "arm")
    assert run.returncode == 0, run.stderr
    tree = _root(root_bed) / "zephyrproject-v3_7" / "zephyr"
    assert (tree / "p37a.txt").read_text().strip() == "patched by v3_7-first.patch"
    assert (tree / "p27a.txt").read_text().strip() == "original"


def test_workspaces_a_second_time_reuse_what_the_first_made_and_prepare_it_again(root_bed):
    first = root_bed.run_script("workspaces", "arm")
    assert first.returncode == 0, first.stderr
    assert len([c for c in first.calls if c.startswith("west update")]) == 2
    tree = _root(root_bed) / "zephyrproject-v3_7" / "zephyr"
    (tree / "p37a.txt").write_text("edited by hand\n")
    again = root_bed.run_script("workspaces", "arm")
    assert again.returncode == 0, again.stderr
    assert [c for c in again.calls if c.startswith("west init")] == []
    assert [c for c in again.calls if c.startswith("wget")] == []
    assert [c for c in again.calls if c.startswith("python3 -m venv")] == []
    assert len([c for c in again.calls if c.startswith("west update")]) == 2, "both are updated"
    assert (tree / "p37a.txt").read_text().strip() == "patched by v3_7-first.patch"


def test_workspaces_refuse_a_workspace_that_is_not_the_scripts_before_changing_anything(root_bed):
    foreign = _root(root_bed) / "zephyrproject-v3_7"
    foreign.mkdir()
    (foreign / "mine.txt").write_text("a person's file\n")
    run = root_bed.run_script("workspaces", "arm")
    assert run.returncode != 0
    assert str(foreign) in run.stderr
    assert [c for c in run.calls if c.startswith(("west", "wget", "git clone"))] == []
    assert (foreign / "mine.txt").read_text() == "a person's file\n"


def test_workspaces_refuse_an_install_root_that_is_not_a_writable_directory_naming_it(root_bed):
    root = _root(root_bed)
    root.rmdir()
    run = root_bed.run_script("workspaces", "arm")
    assert run.returncode != 0
    assert str(root) in run.stderr
    assert run.calls == []


@pytest.mark.parametrize(
    "args",
    [(), ("--adopt",), ("arm", "--adopt"), ("arm", "--out", "x"), ("--out", "x", "arm"), ("mips",)],
)
def test_workspaces_take_one_or_more_groups_and_no_option(root_bed, args):
    """`--adopt` is for a bed host's own provisioner and `--out` is the build's: not here. A
    group is named, never taken to be all of them."""
    run = root_bed.run_script("workspaces", *args)
    assert run.returncode != 0, args
    assert run.stderr, args
    assert [c for c in run.calls if c.startswith(("west", "wget", "git"))] == [], args
    assert not [p for p in _root(root_bed).iterdir() if p.name.startswith("zephyr")], args
