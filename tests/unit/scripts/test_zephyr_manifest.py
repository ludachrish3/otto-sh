"""``zephyr_build.sh inputs``: the manifest whose sha256 is the key a built firmware is kept under.

If the manifest misses one input, a runner tests firmware built before the change. Each test here
edits a copy of one input and holds the manifest to differ; the whole-tree guard fails on a file
under ``tests/firmware/zephyr`` that the manifest neither lists nor is known to leave out.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.bed import zephyr_guests
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

SCRIPT = "scripts/bed/guests/zephyr_build.sh"
COPIED = (
    "scripts/bed/zephyr_guests.py",
    "scripts/bed/zephyr_guests.json",
    "scripts/bed/hosts.py",
    SCRIPT,
    "scripts/bed/provision/_lib.sh",
    "scripts/bed/guests/_lib.sh",
    "tests/firmware/zephyr",
)
FIRMWARE = "tests/firmware/zephyr"
RECIPE = (
    SCRIPT,
    "scripts/bed/provision/_lib.sh",
    "scripts/bed/guests/_lib.sh",
    "scripts/bed/zephyr_guests.py",
    "scripts/bed/hosts.py",
)
"""The recipe, written out here: the script, the libraries it sources, the reader and hosts.py."""


def make_checkout(parent: Path, name: str = "checkout", *, reverse: bool = False) -> Path:
    """The files the build reads, copied from this checkout; *reverse* writes them last first."""
    root = parent / name
    files = []
    for item in COPIED:
        source = CHECKOUT_ROOT / item
        files += (
            sorted(p for p in source.rglob("*") if p.is_file()) if source.is_dir() else [source]
        )
    for source in reversed(files) if reverse else files:
        target = root / source.relative_to(CHECKOUT_ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    return root


def edit_table(root: Path, change) -> None:
    path = root / "scripts/bed/zephyr_guests.json"
    table = json.loads(path.read_text())
    change(table)
    path.write_text(json.dumps(table, indent=2) + "\n")


def inputs(root: Path, *groups: str, env: "dict[str, str] | None" = None, cwd=None):
    return subprocess.run(
        ["bash", str(root / SCRIPT), "inputs", *groups],
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": os.environ["PATH"], "LC_ALL": "C", **(env or {})},
        cwd=cwd or root,
    )


def manifest(root: Path, *groups: str) -> str:
    result = inputs(root, *groups)
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    return make_checkout(tmp_path)


def _paths(text: str, kind: str) -> "set[str]":
    return {line.split()[1] for line in text.splitlines() if line.startswith(f"{kind} ")}


# --- the manifest is canonical -------------------------------------------------------------


def test_the_manifest_of_this_checkout_lists_the_recipe_the_rows_and_every_input_by_name():
    text = manifest(CHECKOUT_ROOT)
    lines = text.splitlines()
    assert lines[0] == "zephyr-firmware-inputs 1"
    assert _paths(text, "recipe") == set(RECIPE)
    assert [line.split()[1] for line in lines if line.startswith("version ")] == [
        "v2_7",
        "v3_7",
        "v4_4",
    ]
    assert len([line for line in lines if line.startswith("guest ")]) == 7
    assert len([line for line in lines if line.startswith("sdk ")]) == 2
    assert f"{FIRMWARE}/common/otto-overlay.conf" in _paths(text, "overlay")
    assert f"{FIRMWARE}/snmp_agent/src/snmp_agent.c" in _paths(text, "module")
    assert f"{FIRMWARE}/ext_svc/src/ext_svc.c" in _paths(text, "module")
    assert f"{FIRMWARE}/patches/v3_7-socket-service-stale-revents.patch" in _paths(text, "patch")


def test_the_manifest_does_not_depend_on_where_the_checkout_is_or_how_it_was_written(tmp_path):
    first = make_checkout(tmp_path, "one")
    second = make_checkout(tmp_path / "elsewhere" / "deeper", "two", reverse=True)
    for path in second.rglob("*"):
        if path.is_file():
            os.utime(path, (1_000_000_000, 1_000_000_000))
    text = manifest(first)
    assert manifest(second) == text
    assert manifest(first) == text
    assert str(tmp_path) not in text
    assert "/home/" not in text


def test_the_manifest_does_not_depend_on_the_locale_the_hash_seed_or_the_working_directory(
    checkout, tmp_path
):
    text = manifest(checkout)
    for env in (
        {"LC_ALL": "tr_TR.UTF-8", "LANG": "tr_TR.UTF-8"},
        {"PYTHONHASHSEED": "7", "LC_ALL": "C.UTF-8"},
        {"TZ": "Asia/Tokyo"},
    ):
        result = inputs(checkout, env=env, cwd=tmp_path)
        assert (result.returncode, result.stdout) == (0, text), env


def test_the_manifest_is_only_the_named_kinds_of_line_each_ending_in_one_newline(checkout):
    text = manifest(checkout)
    assert text.endswith("\n")
    assert not text.endswith("\n\n")
    assert "\r" not in text
    kinds = {"recipe", "group", "version", "sdk", "guest", "overlay", "module", "patch"}
    assert {line.split()[0] for line in text.splitlines()[1:]} == kinds


def test_every_script_and_module_the_recipe_runs_is_in_the_recipe():
    """The files the script sources or runs and the reader loads, found in their own text. A file
    is found by the path its text gives (``../provision/_lib.sh``; a bare ``_lib.sh`` is every
    library of that name), so that one this script begins to source is seen."""
    named = set()
    for rel in (SCRIPT, "scripts/bed/zephyr_guests.py"):
        lines = (CHECKOUT_ROOT / rel).read_text().splitlines()
        code = "\n".join(line for line in lines if not line.lstrip().startswith("#"))
        named |= set(re.findall(r"((?:[\w.-]+/)*\w+\.(?:sh|py))\b", code))
    on_disk = {
        path.relative_to(CHECKOUT_ROOT).as_posix()
        for path in (CHECKOUT_ROOT / "scripts" / "bed").rglob("*")
        if path.suffix in {".sh", ".py"}
    }
    reached = set()
    for token in named:
        wanted = token.removeprefix("../")
        reached |= {path for path in on_disk if path.endswith(wanted) or wanted.endswith(path)}
    assert reached == set(RECIPE)


# --- every input changes it --------------------------------------------------------------


def _changes(root: Path, edit) -> None:
    before = manifest(root)
    edit(root)
    after = manifest(root)
    assert after != before
    assert hashlib.sha256(after.encode()).hexdigest() != hashlib.sha256(before.encode()).hexdigest()


def _append(rel: str):
    def edit(root: Path) -> None:
        with (root / rel).open("a") as handle:
            handle.write("\n# one more line\n")

    return edit


@pytest.mark.parametrize("rel", RECIPE)
def test_an_edit_of_any_recipe_file_changes_it(checkout, rel):
    _changes(checkout, _append(rel))


@pytest.mark.parametrize("version", ["v2_7", "v3_7", "v4_4"])
def test_one_release_tag_alone_changes_it(checkout, version):
    def edit(root: Path) -> None:
        edit_table(
            root, lambda t: t["versions"][version].update(tag=t["versions"][version]["tag"] + "1")
        )

    _changes(checkout, edit)


def test_a_versions_sdk_changing_changes_it(checkout):
    def edit(root: Path) -> None:
        edit_table(root, lambda t: t["versions"]["v4_4"].update(sdk="0.16.8"))

    _changes(checkout, edit)


@pytest.mark.parametrize("sdk", ["0.16.8", "1.0.1"])
@pytest.mark.parametrize("arch", ["linux-x86_64", "linux-aarch64"])
def test_an_sdk_checksum_changing_changes_it(checkout, sdk, arch):
    def edit(root: Path) -> None:
        edit_table(root, lambda t: t["sdks"][sdk][arch].update(minimal="0" * 64))

    _changes(checkout, edit)


@pytest.mark.parametrize("field", ["toolchain", "modules", "qemu_sdk"])
def test_a_group_row_changing_changes_it(checkout, field):
    def edit(root: Path) -> None:
        def change(table):
            row = table["groups"]["x86"]
            if field == "qemu_sdk":
                for sums in table["sdks"]["1.0.1"].values():
                    sums["hosttools"] = "1" * 64
                row[field] = "1.0.1"
            elif field == "modules":
                row[field] = [*row[field], "tests/firmware/zephyr/ext_svc"]
            else:
                row[field] += "x"

        edit_table(root, change)

    _changes(checkout, edit)


def _other(field: str, value, table: dict, guest: dict):
    if field == "overlays":
        return value[::-1] if len(value) > 1 else [*value, "common/otto-overlay.conf"]
    if field == "group":
        return "arm" if value == "x86" else "x86"
    if field == "version":
        return "v4_4" if value != "v4_4" else "v3_7"
    if field == "qemu_machine":
        return [*value, "-x"]
    if isinstance(value, int):
        return value + 1000
    if value is None:
        return 1 if field.endswith("port") else "x"
    return value + "x"


_GUESTS = zephyr_guests.read_table()["guests"]
_CASES = [(g["unit"], field) for g in _GUESTS for field in g]


@pytest.mark.parametrize(("unit", "field"), _CASES, ids=[f"{u}-{f}" for u, f in _CASES])
def test_any_one_field_of_any_guest_changes_it(checkout, unit, field):
    def edit(root: Path) -> None:
        def change(table):
            guest = next(g for g in table["guests"] if g["unit"] == unit)
            if field == "unit" and table["tftp"]["unit"] == unit:
                table["tftp"]["unit"] = unit + "x"
            guest[field] = _other(field, guest[field], table, guest)

        edit_table(root, change)

    _changes(checkout, edit)


def test_two_guests_swapping_versions_changes_it(checkout):
    def edit(root: Path) -> None:
        def change(table):
            first, second = (
                next(g for g in table["guests"] if g["unit"] == unit)
                for unit in ("v3_7_lfs", "v4_4_lfs")
            )
            first["version"], second["version"] = second["version"], first["version"]

        edit_table(root, change)

    _changes(checkout, edit)


def test_two_guests_swapping_overlays_changes_it(checkout):
    def edit(root: Path) -> None:
        def change(table):
            first, second = (
                next(g for g in table["guests"] if g["unit"] == unit)
                for unit in ("v3_7_fat_ram", "v3_7_lfs")
            )
            first["overlays"], second["overlays"] = second["overlays"], first["overlays"]

        edit_table(root, change)

    _changes(checkout, edit)


def _overlays_in_use() -> "list[str]":
    return sorted({o for g in _GUESTS for o in g["overlays"]})


@pytest.mark.parametrize("overlay", _overlays_in_use())
def test_an_edit_of_any_overlay_changes_it(checkout, overlay):
    _changes(checkout, _append(f"{FIRMWARE}/{overlay}"))


def _module_files() -> "list[str]":
    found = []
    for module in ("snmp_agent", "ext_svc"):
        found += [
            p.relative_to(CHECKOUT_ROOT / FIRMWARE).as_posix()
            for p in sorted((CHECKOUT_ROOT / FIRMWARE / module).rglob("*"))
            if p.is_file()
        ]
    return found


@pytest.mark.parametrize("module_file", _module_files())
def test_an_edit_or_deletion_of_any_file_of_either_module_changes_it(checkout, module_file):
    _changes(checkout, _append(f"{FIRMWARE}/{module_file}"))
    _changes(checkout, lambda root: (root / FIRMWARE / module_file).unlink())


@pytest.mark.parametrize("module", ["snmp_agent", "ext_svc"])
def test_a_new_file_in_a_module_changes_it(checkout, module):
    _changes(checkout, lambda root: (root / FIRMWARE / module / "extra.c").write_text("int x;\n"))


@pytest.mark.parametrize("module", ["snmp_agent", "ext_svc"])
@pytest.mark.parametrize(
    "leftover",
    [".DS_Store", ".snmp.c.swp", "src/.hidden.c", "src/agent.c~", ".idea/workspace.xml"],
)
def test_a_file_an_editor_or_a_file_manager_leaves_in_a_module_changes_nothing(
    checkout, module, leftover
):
    """CMake lists each source by name, so none of these can reach the build; counting them would
    make two checkouts of one commit differ."""
    before = manifest(checkout)
    target = checkout / FIRMWARE / module / leftover
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("left behind\n")
    assert manifest(checkout) == before


def _patches() -> "list[str]":
    return sorted(p.name for p in (CHECKOUT_ROOT / FIRMWARE / "patches").glob("v*-*.patch"))


@pytest.mark.parametrize("patch", _patches())
def test_a_patch_edited_renamed_or_deleted_changes_it(checkout, patch):
    directory = checkout / FIRMWARE / "patches"
    _changes(checkout, _append(f"{FIRMWARE}/patches/{patch}"))
    _changes(
        checkout, lambda root: (directory / patch).rename(directory / patch.replace("-", "-x"))
    )
    _changes(checkout, lambda root: (directory / patch.replace("-", "-x")).unlink())


def test_a_patch_added_changes_it(checkout):
    directory = checkout / FIRMWARE / "patches"
    _changes(checkout, lambda root: (directory / "v4_4-new.patch").write_text("diff\n"))


def test_a_patch_whose_name_is_another_versions_does_not_count_as_this_ones(checkout):
    """The build applies ``<version>-*.patch``; a README or a stray file is not a patch."""
    directory = checkout / FIRMWARE / "patches"
    before = manifest(checkout)
    (directory / "notes.txt").write_text("not a patch\n")
    (directory / "v9_9-future.patch").write_text("diff\n")
    assert manifest(checkout) == before


# --- the parts of the groups ----------------------------------------------------------------


def _part_changes(root: Path, edit, *, x86: bool, arm: bool) -> None:
    before = {name: manifest(root, name) for name in ("x86", "arm")}
    before_all = manifest(root)
    edit(root)
    assert (manifest(root, "x86") != before["x86"]) is x86
    assert (manifest(root, "arm") != before["arm"]) is arm
    assert manifest(root) != before_all


def test_a_group_part_lists_only_the_rows_and_files_its_guests_use(checkout):
    x86, arm = manifest(checkout, "x86"), manifest(checkout, "arm")
    assert [line.split()[1] for line in x86.splitlines() if line.startswith("guest ")] == [
        "v2_7_fat_ram",
        "v3_7_fat_ram",
        "v3_7_lfs",
        "v4_4_lfs",
    ]
    assert [line.split()[1] for line in arm.splitlines() if line.startswith("guest ")] == [
        "cov",
        "cov44",
        "no_fs_arm",
    ]
    assert _paths(arm, "version") == {"v3_7", "v4_4"}
    assert not any("snmp_agent" in p for p in _paths(arm, "module"))
    assert not any("ext_svc" in p for p in _paths(x86, "module"))
    assert manifest(checkout, "x86", "arm") == manifest(checkout)


@pytest.mark.parametrize(
    "edit",
    [
        _append(f"{FIRMWARE}/snmp_agent/src/snmp_agent.c"),
        _append(f"{FIRMWARE}/configs/v3_7_lfs/overlay.conf"),
        _append(f"{FIRMWARE}/patches/v2_7-shell-retcode.patch"),
        lambda r: edit_table(r, lambda t: t["versions"]["v2_7"].update(tag="v2.7.7")),
    ],
    ids=["x86 module", "x86 overlay", "2.7 patch", "2.7 tag"],
)
def test_an_x86_only_input_changes_the_x86_part_and_not_the_arm_part(checkout, edit):
    _part_changes(checkout, edit, x86=True, arm=False)


@pytest.mark.parametrize(
    "edit",
    [
        _append(f"{FIRMWARE}/ext_svc/src/ext_svc.c"),
        _append(f"{FIRMWARE}/configs/cov_an385/overlay.conf"),
        lambda r: edit_table(
            r,
            lambda t: next(g for g in t["guests"] if g["unit"] == "cov").update(console_port=2999),
        ),
    ],
    ids=["arm module", "arm overlay", "arm row"],
)
def test_an_arm_only_input_changes_the_arm_part_and_not_the_x86_part(checkout, edit):
    _part_changes(checkout, edit, x86=False, arm=True)


@pytest.mark.parametrize(
    "edit",
    [
        _append(f"{FIRMWARE}/patches/v3_7-socket-service-stale-revents.patch"),
        _append(SCRIPT),
        lambda r: edit_table(r, lambda t: t["versions"]["v3_7"].update(tag="v3.7.3")),
    ],
    ids=["3.7 patch", "recipe", "3.7 tag"],
)
def test_a_shared_input_changes_both_parts(checkout, edit):
    _part_changes(checkout, edit, x86=True, arm=True)


# --- what is not listed is known not to be an input --------------------------------------------

_NOT_AN_INPUT = {
    "README.md",
    "patches/README.md",
    "configs/v3_7_no_fs/overlay.conf",
}
"""Files of ``tests/firmware/zephyr`` that no guest builds from: documents, a vestigial config."""


def test_every_file_of_the_firmware_tree_is_an_input_or_known_not_to_be():
    """A new file here that no guest lists fails this test, so the choice is made, not forgotten."""
    text = manifest(CHECKOUT_ROOT)
    listed = {
        path.removeprefix(f"{FIRMWARE}/")
        for kind in ("overlay", "module", "patch")
        for path in _paths(text, kind)
    }
    present = {
        p.relative_to(CHECKOUT_ROOT / FIRMWARE).as_posix()
        for p in (CHECKOUT_ROOT / FIRMWARE).rglob("*")
        if p.is_file()
    }
    present -= {p for p in present if "__pycache__" in p}
    assert present - listed == _NOT_AN_INPUT


# --- a missing input is an error naming it -------------------------------------------------------


@pytest.mark.parametrize(
    "gone",
    [
        SCRIPT,
        "scripts/bed/provision/_lib.sh",
        "scripts/bed/guests/_lib.sh",
        "scripts/bed/hosts.py",
        f"{FIRMWARE}/common/otto-overlay.conf",
        f"{FIRMWARE}/common/otto-overlay-v3_7.conf",
        f"{FIRMWARE}/configs/v4_4_lfs/app.overlay",
        f"{FIRMWARE}/configs/cov_an385/overlay.conf",
    ],
)
def test_a_missing_file_is_an_error_that_names_it_and_prints_no_manifest(checkout, gone):
    (checkout / gone).unlink()
    result = inputs(checkout)
    assert result.returncode != 0
    assert result.stdout == ""
    assert (Path(gone).name if gone.endswith("_lib.sh") else gone) in result.stderr


@pytest.mark.parametrize(
    "gone", [f"{FIRMWARE}/snmp_agent", f"{FIRMWARE}/ext_svc", f"{FIRMWARE}/patches"]
)
def test_a_missing_module_or_patch_directory_is_an_error_that_names_it(checkout, gone):
    shutil.rmtree(checkout / gone)
    result = inputs(checkout)
    assert result.returncode != 0
    assert result.stdout == ""
    assert gone in result.stderr


def test_an_empty_module_directory_is_an_error_not_an_empty_hash(checkout):
    shutil.rmtree(checkout / FIRMWARE / "ext_svc")
    (checkout / FIRMWARE / "ext_svc").mkdir()
    result = inputs(checkout)
    assert result.returncode != 0
    assert "ext_svc" in result.stderr
    assert result.stdout == ""


def test_a_missing_input_of_one_group_does_not_stop_the_others_part(checkout):
    shutil.rmtree(checkout / FIRMWARE / "ext_svc")
    assert inputs(checkout, "x86").returncode == 0
    assert inputs(checkout, "arm").returncode != 0


def test_an_unknown_group_is_a_usage_error(checkout):
    result = inputs(checkout, "mips")
    assert result.returncode == 2
    assert "mips" in result.stderr
    assert result.stdout == ""


def test_a_table_that_cannot_be_read_stops_it(checkout):
    (checkout / "scripts/bed/zephyr_guests.json").write_text("{")
    result = inputs(checkout)
    assert result.returncode != 0
    assert "zephyr_guests.json" in result.stderr


def test_the_workspace_lines_are_the_manifests_own_lines_of_those_kinds(checkout):
    table = zephyr_guests.read_table(checkout / "scripts/bed/zephyr_guests.json")
    lines = zephyr_guests.workspace_lines(table, ["arm"], checkout)
    whole = zephyr_guests.manifest(table, ["arm"], checkout).splitlines()
    kept = [line for line in lines if not line.startswith("toolchain ")]
    assert kept
    assert all(line in whole for line in kept)
    assert {line.split()[0] for line in lines} == {"recipe", "toolchain", "version", "sdk", "patch"}
    assert [
        line for line in whole if line.split()[0] in ("recipe", "version", "sdk", "patch")
    ] == kept
