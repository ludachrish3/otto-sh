"""The workflow that runs the lab bed on a runner (``.github/workflows/bed.yml``).

It reports and blocks nothing. These guards hold what that depends on: it is the one workflow
that runs a bed lane, the three Unix ones and the guests' conformance lane, each in a job of its
own with its own bed; the guests lane runs from a firmware job's artifact and is red, never
skipped, when that job is; every lane takes its base images from a job that keeps them in the
Actions cache and is red, never skipped, when it is; no required context names a guests lane or
the firmware job; it waits for the local-gate status through the same step as ``ci.yml``; it holds
no more than read permissions and publishes nothing.
"""

import json
import os
import re
import subprocess
from typing import Any

import pytest
import yaml

from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

_WORKFLOWS = CHECKOUT_ROOT / ".github" / "workflows"
LANES = ["coverage-bed-unix", "conformance-bed-unix", "stability-tunnel"]
GUESTS_LANES = ["conformance-bed-guests"]
_BED_LANE_WORDS = re.compile(r"coverage-bed|conformance-bed|stability-tunnel")


def _load(name: str) -> "dict[str, Any]":
    return yaml.safe_load((_WORKFLOWS / name).read_text(encoding="utf-8"))


BED = _load("bed.yml")
LANE_JOB = BED["jobs"]["lane"]
STEPS = LANE_JOB["steps"]
FIRMWARE_JOB = BED["jobs"]["firmware"]
IMAGES_JOB = BED["jobs"]["base-images"]
GUESTS_JOB = BED["jobs"]["guests-lane"]
GUESTS_STEPS = GUESTS_JOB["steps"]
_ACTIONS = CHECKOUT_ROOT / ".github" / "actions"


def _composite(name: str) -> "dict[str, Any]":
    return yaml.safe_load((_ACTIONS / name / "action.yml").read_text(encoding="utf-8"))


def _guests_step(name_part: str) -> "dict[str, Any]":
    [found] = [s for s in GUESTS_STEPS if name_part in s.get("name", "")]
    return found


def _commands(run: str) -> "list[str]":
    """The lines of a `run:` script that are commands, not comments."""
    return [line.strip() for line in run.splitlines() if not line.strip().startswith("#")]


def _step(name_part: str) -> "dict[str, Any]":
    [found] = [s for s in STEPS if name_part in s.get("name", "")]
    return found


def test_it_runs_on_pull_requests_to_main_and_by_hand_and_never_on_a_push():
    triggers = BED[True]
    assert set(triggers) == {"pull_request", "workflow_dispatch"}
    assert triggers["pull_request"] == {"branches": ["main"]}
    assert "runs" in triggers["workflow_dispatch"]["inputs"]


def test_the_copies_are_a_validated_list_of_one_to_ten():
    step = next(s for s in BED["jobs"]["admission"]["steps"] if s.get("id") == "copies")
    assert "^([1-9]|10)$" in step["run"]
    assert BED["jobs"]["admission"]["env"]["RUNS"] == "${{ inputs.runs || '1' }}"
    assert (
        LANE_JOB["strategy"]["matrix"]["copy"] == "${{ fromJSON(needs.admission.outputs.copies) }}"
    )


def test_it_holds_read_permissions_and_only_the_first_job_reads_statuses():
    assert BED["permissions"] == {"contents": "read"}
    assert BED["jobs"]["admission"]["permissions"] == {"statuses": "read", "contents": "read"}
    assert "permissions" not in LANE_JOB
    granted = [job["permissions"] for job in BED["jobs"].values() if "permissions" in job]
    assert granted == [BED["jobs"]["admission"]["permissions"]], "no other job asks for more"
    text = (_WORKFLOWS / "bed.yml").read_text()
    for forbidden in ("packages:", "secrets.", "docker login", "docker push"):
        assert forbidden not in "\n".join(
            line for line in text.splitlines() if not line.lstrip().startswith("#")
        ), forbidden


def test_it_uses_only_the_actions_the_other_workflows_pin_the_same_way():
    uses = {s["uses"] for job in BED["jobs"].values() for s in job["steps"] if "uses" in s}
    assert uses == {
        "actions/checkout@v7.0.1",
        "astral-sh/setup-uv@v10.4.2",
        "actions/upload-artifact@v7",
        "actions/download-artifact@v8",
        "actions/cache/restore@v6",
        "actions/cache/save@v6",
        "./.github/actions/bed-setup",
        "./.github/actions/bed-tree-clean",
    }
    # What the composite actions use is pinned as the other workflows' steps are.
    inner = {
        s["uses"]
        for action in ("bed-setup", "bed-tree-clean")
        for s in _composite(action)["runs"]["steps"]
        if "uses" in s
    }
    assert inner == {"./.github/actions/hostless-setup"}


def test_the_lanes_are_exactly_the_three_unix_ones_each_a_job_with_its_own_bed():
    strategy = LANE_JOB["strategy"]
    assert strategy["fail-fast"] is False
    assert strategy["matrix"]["lane"] == LANES
    assert LANE_JOB["needs"] == ["admission", "base-images"]
    assert LANE_JOB["env"]["LANE"] == "${{ matrix.lane }}"
    assert LANE_JOB["name"] == "${{ matrix.lane }} (copy ${{ matrix.copy }})"


def test_the_lane_step_is_one_command_that_returns_the_lanes_own_status():
    """The status of a red lane is the step's: no pipe (a pipe is the status of its last command
    without pipefail, which a `run:` step does not set), no `if:`, and no continue-on-error on the
    step or the job. The copy to the log is `runner_bed run --log`'s, tested on real commands."""
    lane = _step("Run the lane")
    assert lane["run"].strip() == (
        "uv run python -m scripts.bed.runner_bed run --log reports/bed/lane.txt"
        ' -- make "$LANE" $LANE_ARGS'
    )
    for hidden in ("|", ";", "&&", "||", "tee", "pipefail", "rc=", "exit "):
        assert hidden not in lane["run"], hidden
    assert "if" not in lane
    assert "continue-on-error" not in lane
    assert "continue-on-error" not in LANE_JOB
    assert "continue-on-error" not in BED["jobs"]["admission"]
    assert "shell" not in lane


def test_the_lane_has_a_time_limit_below_the_jobs_and_the_diagnostics_have_their_own():
    lane, diagnostics = _step("Run the lane"), _step("Diagnostics")
    assert lane["timeout-minutes"] + diagnostics["timeout-minutes"] < LANE_JOB["timeout-minutes"]
    assert diagnostics["timeout-minutes"] <= 5


def test_the_output_is_coloured_as_ci_yml_sets_it():
    ci = _load("ci.yml")["env"]
    assert {name: BED["env"][name] for name in ("NO_COLOR", "TERM")} == {
        name: ci[name] for name in ("NO_COLOR", "TERM")
    }


def test_the_view_the_python_and_the_workers_are_the_local_beds():
    env = LANE_JOB["env"]
    assert env["BED_LABS"] == "unix"
    assert env["COVERAGE_WORKERS"] == "4"
    floor = (CHECKOUT_ROOT / ".python-versions").read_text().split()[0]
    assert env["UV_PYTHON"] == floor
    assert any(s.get("with", {}).get("python") == floor for s in STEPS if "uses" in s)
    assert GUESTS_JOB["env"]["UV_PYTHON"] == floor
    assert GUESTS_JOB["env"]["COVERAGE_WORKERS"] == "4"
    assert any(s.get("with", {}).get("python") == floor for s in GUESTS_STEPS if "uses" in s)


def _labs_a_lane_needs(lane: str) -> "list[str]":
    """The labs *lane*'s lease line asks for, as a real ``make -n`` reads the Makefile's list."""
    done = subprocess.run(
        ["make", "-n", lane],
        cwd=CHECKOUT_ROOT,
        env={k: v for k, v in os.environ.items() if k not in ("BED_LABS", "MAKEFLAGS")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    [acquire] = [
        ln for ln in done.stdout.splitlines() if "bed_lease.py" in ln and " acquire " in ln
    ]
    return re.findall(r"--needs-lab (\S+)", acquire)


@pytest.mark.parametrize("lane", LANES)
def test_the_view_is_exactly_the_labs_each_lane_it_runs_needs(lane):
    """The workflow's view equals the Makefile's list, which is the list's only copy."""
    needs = _labs_a_lane_needs(lane)
    assert needs, f"{lane} names no lab"
    assert set(LANE_JOB["env"]["BED_LABS"].split(",")) == set(needs)


def test_the_bed_comes_up_before_the_lane_and_what_explains_it_is_kept_after_whatever_it_did():
    names = [s.get("name", s.get("uses")) for s in STEPS]
    up, lane = names.index("Bring the bed up"), names.index("Run the lane")
    assert up < lane
    assert "Bring the bed up" in names
    assert not [n for n in names if "bed down" in n or "Check every need" in n], names
    for name in (
        "A lane that leaves the tree changed is red",
        "Diagnostics, peak memory and disk",
        "Keep the results",
    ):
        step = _step(name)
        assert step["if"] == "always() && needs.base-images.result == 'success'", name
        assert names.index(name) > lane
    setup = names.index("Set up the toolchain and the bed's own commands")
    assert STEPS[setup]["uses"] == "./.github/actions/bed-setup"
    assert setup < up
    for name in ("Diagnostics, peak memory and disk", "Keep the results"):
        assert _step(name)["continue-on-error"] is True, name
    assert "reports/conformance-part-observations" in _step("Keep the results")["with"]["path"]
    assert "continue-on-error" not in _step("A lane that leaves the tree changed is red")
    assert "continue-on-error" not in _composite("bed-tree-clean")["runs"]["steps"][0]


def test_a_changed_tree_is_red_by_gitignore_alone():
    step = _step("A lane that leaves the tree changed is red")
    assert step["uses"] == "./.github/actions/bed-tree-clean"
    [inner] = _composite("bed-tree-clean")["runs"]["steps"]
    assert "git status --porcelain" in inner["run"]
    text = (_WORKFLOWS / "bed.yml").read_text()
    assert "info/exclude" not in text
    assert ".gitignore" not in "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )
    ignored = (CHECKOUT_ROOT / ".gitignore").read_text().splitlines()
    assert "reports/" in ignored, "the lanes' own output directory is ignored by .gitignore"
    kept = _step("Keep the results")["with"]
    assert kept["name"] == "bed-${{ matrix.lane }}-copy${{ matrix.copy }}-${{ github.run_attempt }}"


def test_the_first_job_is_the_gate_admission_step_for_step_with_one_step_more():
    """One source for the admission: every step of ci.yml's job, in order, equal to this one's
    (the checkout's ref and depth, the uv setup, the wait), its time limit, permissions, condition
    and token; the one step added turns ``runs`` into the copies."""
    ci = _load("ci.yml")["jobs"]["gate-admission"]
    here = BED["jobs"]["admission"]
    assert here["steps"][0]["id"] == "copies"
    assert here["steps"][1:] == ci["steps"]
    assert here["timeout-minutes"] == ci["timeout-minutes"]
    assert here["permissions"] == ci["permissions"]
    assert here["runs-on"] == ci["runs-on"]
    assert {k: v for k, v in here["env"].items() if k != "RUNS"} == ci["env"]


def test_no_other_workflow_runs_or_names_a_bed_lane():
    for path in sorted(_WORKFLOWS.glob("*.yml")):
        if path.name == "bed.yml":
            continue
        code = [
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("#")
        ]
        assert not [line for line in code if _BED_LANE_WORDS.search(line)], path.name


def test_the_workflow_names_no_lane_but_the_three_unix_ones_and_the_guests_conformance():
    words = set(_BED_LANE_WORDS.findall((_WORKFLOWS / "bed.yml").read_text()))
    assert words <= {"coverage-bed", "conformance-bed", "stability-tunnel"}
    code = "\n".join(
        line
        for line in (_WORKFLOWS / "bed.yml").read_text().splitlines()
        if not line.lstrip().startswith("#")
    )
    named = set(re.findall(r"(?:coverage|conformance)-bed[-\w]*|stability-[\w]+", code))
    assert named == set(LANES) | set(GUESTS_LANES)


# --- the firmware job and the guests lane ---------------------------------------------------


def _firmware_step(name_part: str) -> "dict[str, Any]":
    [found] = [s for s in FIRMWARE_JOB["steps"] if name_part in s.get("name", "")]
    return found


def test_the_firmware_job_waits_for_admission_and_the_unix_job_never_names_it():
    assert FIRMWARE_JOB["needs"] == ["admission"]
    assert "permissions" not in FIRMWARE_JOB
    assert LANE_JOB["needs"] == ["admission", "base-images"]
    assert "firmware" not in yaml.safe_dump(LANE_JOB)


def test_the_cache_key_is_the_inputs_hash_and_has_no_fallback_and_one_home():
    key = _firmware_step("The cache key")
    assert key["id"] == "key"
    assert "bash scripts/bed/guests/zephyr_build.sh inputs | sha256sum" in key["run"]
    assert "bed-firmware-${RUNNER_OS}-${RUNNER_ARCH}-${hash}" in key["run"]
    restore = _firmware_step("Restore")
    save = _firmware_step("Keep the firmware")
    for step in (restore, save):
        assert step["with"]["key"] == "${{ steps.key.outputs.key }}"
        assert "restore-keys" not in step["with"]
        assert step["with"]["path"] == "firmware"
    text = (_WORKFLOWS / "bed.yml").read_text()
    assert text.count("bed-firmware-") == 1, "the key is spelled in one step only"


def test_the_firmware_is_verified_after_a_hit_and_a_build_and_before_the_upload_and_the_save():
    names = [s["name"] for s in FIRMWARE_JOB["steps"] if "name" in s]
    build, verify = _firmware_step("Build the firmware"), _firmware_step("Verify")
    upload, save = _firmware_step("Hand the firmware"), _firmware_step("Keep the firmware")
    assert build["if"] == "steps.restore.outputs.cache-hit != 'true'"
    assert "if" not in verify, "a hit and a miss alike are verified"
    assert "continue-on-error" not in verify
    assert verify["run"] == 'bash scripts/bed/guests/zephyr_build.sh verify --out "$PWD/firmware"'
    assert names.index(build["name"]) < names.index(verify["name"])
    assert names.index(verify["name"]) < names.index(upload["name"])
    assert names.index(verify["name"]) < names.index(save["name"])
    # Saved only by a job that got here: the default `success()` holds the save after a verify
    # that failed, and a hit has nothing to save.
    assert save["if"] == "steps.restore.outputs.cache-hit != 'true'"
    assert "always()" not in yaml.safe_dump(FIRMWARE_JOB)
    assert "--adopt" not in build["run"]
    assert build["run"].splitlines() == [
        "set -euo pipefail",
        "sudo bash scripts/bed/guests/zephyr_build.sh packages",
        'bash scripts/bed/guests/zephyr_build.sh build --out "$PWD/firmware"',
    ]


def test_the_artifact_step_runs_on_a_hit_and_a_miss_and_holds_what_the_lane_needs():
    upload = _firmware_step("Hand the firmware")
    assert "if" not in upload
    assert upload["uses"] == "actions/upload-artifact@v7"
    assert upload["with"]["if-no-files-found"] == "error"
    paths = upload["with"]["path"].split()
    assert paths == ["firmware/*.manifest", "firmware/*.sha256", "firmware/*.elf"]
    assert upload["with"]["name"] == "firmware"


def test_the_guests_lane_runs_when_admission_passed_and_is_red_not_skipped_without_firmware():
    cond = GUESTS_JOB["if"]
    assert cond == "${{ !cancelled() && needs.admission.result == 'success' }}"
    assert GUESTS_JOB["needs"] == ["admission", "firmware", "base-images"]
    # `!cancelled()` and not `always()`: a cancelled run is not turned into a start; admission
    # that failed, was cancelled or skipped is not `success`, so no lane starts; firmware that
    # failed, was cancelled or skipped still starts the job, which its first step fails.
    first = GUESTS_STEPS[0]
    assert first["if"] == "needs.firmware.result != 'success'"
    assert "exit 1" in _commands(first["run"])
    assert "uses" not in first
    for name in (
        "A lane that leaves the tree changed is red",
        "Diagnostics, peak memory and disk",
        "Keep the results",
    ):
        assert _guests_step(name)["if"] == (
            "always() && needs.firmware.result == 'success'"
            " && needs.base-images.result == 'success'"
        ), name
    second = GUESTS_STEPS[1]
    assert second["if"] == "needs.base-images.result != 'success'"
    assert "exit 1" in _commands(second["run"])
    assert "uses" not in second


def test_the_lane_jobs_run_when_admission_passed_and_the_other_jobs_have_no_condition():
    assert LANE_JOB["if"] == GUESTS_JOB["if"]
    assert "if" not in FIRMWARE_JOB
    assert "if" not in IMAGES_JOB
    assert "if" not in BED["jobs"]["admission"]


def test_the_guests_lane_takes_the_firmware_and_brings_the_bed_up_with_it_before_the_lane():
    names = [s.get("name", s.get("uses")) for s in GUESTS_STEPS]
    fetch = _guests_step("Fetch the firmware")
    up, lane = _guests_step("Bring the bed up"), _guests_step("Run the lane")
    assert fetch["uses"] == "actions/download-artifact@v8"
    assert fetch["with"] == {"name": "firmware", "path": "${{ runner.temp }}/firmware"}
    assert (
        up["run"] == "uv run python -m scripts.bed.runner_bed up"
        ' --firmware "$RUNNER_TEMP/firmware" --images "$RUNNER_TEMP/images"'
    )
    assert names.index(fetch["name"]) < names.index(up["name"]) < names.index(lane["name"])
    assert names.index("The firmware job must have succeeded") == 0
    assert lane["run"].strip() == (
        "uv run python -m scripts.bed.runner_bed run --log reports/bed/lane.txt"
        ' -- make "$LANE" $LANE_ARGS'
    )
    assert "if" not in lane
    assert "continue-on-error" not in lane
    assert (
        _guests_step("Bring the bed up")["timeout-minutes"]
        + lane["timeout-minutes"]
        + _guests_step("Diagnostics")["timeout-minutes"]
        < GUESTS_JOB["timeout-minutes"]
    )
    kept = _guests_step("Keep the results")
    assert "reports/conformance-part-observations" in kept["with"]["path"]
    assert kept["continue-on-error"] is True
    assert (
        kept["with"]["name"]
        == "bed-${{ matrix.record.lane }}-copy${{ matrix.copy }}-${{ github.run_attempt }}"
    )


def test_the_guests_lane_shares_the_unix_jobs_setup_and_tree_check_and_the_copies():
    for steps in (STEPS, GUESTS_STEPS):
        uses = [s["uses"] for s in steps if "uses" in s]
        assert "./.github/actions/bed-setup" in uses
        assert "./.github/actions/bed-tree-clean" in uses
    assert GUESTS_JOB["strategy"]["fail-fast"] is False
    assert GUESTS_JOB["strategy"]["matrix"]["copy"] == LANE_JOB["strategy"]["matrix"]["copy"]
    assert GUESTS_JOB["env"]["LANE"] == "${{ matrix.record.lane }}"


def test_each_guests_record_holds_the_labs_its_lane_needs():
    records = GUESTS_JOB["strategy"]["matrix"]["record"]
    assert [r["lane"] for r in records] == GUESTS_LANES
    assert GUESTS_JOB["env"]["BED_LABS"] == "${{ matrix.record.labs }}"
    assert GUESTS_JOB["env"]["LANE_ARGS"] == "${{ matrix.record.args }}"
    for record in records:
        assert set(record) == {"lane", "labs", "args"}
        assert set(record["labs"].split(",")) == set(_labs_a_lane_needs(record["lane"]))


def test_no_job_of_the_pull_request_workflow_waits_for_the_guests():
    ci = _load("ci.yml")
    for job in ci["jobs"].values():
        needs = job.get("needs", [])
        assert not {"firmware", "guests-lane"} & set([needs] if isinstance(needs, str) else needs)


def test_the_restore_step_is_named_and_comes_between_the_key_and_the_build():
    names = [s.get("name") for s in FIRMWARE_JOB["steps"]]
    key, restore, build = (
        names.index("The cache key"),
        names.index(_firmware_step("Restore")["name"]),
        names.index("Build the firmware"),
    )
    assert key < restore < build
    assert _firmware_step("Restore")["id"] == "restore"
    assert _firmware_step("Restore")["uses"] == "actions/cache/restore@v6"


def test_the_artifact_may_be_replaced_by_a_rerun_of_the_firmware_job():
    assert _firmware_step("Hand the firmware")["with"]["overwrite"] is True


def test_continue_on_error_is_on_the_diagnostics_and_the_results_upload_alone():
    allowed = {"Diagnostics, peak memory and disk", "Keep the results"}
    for name, job in BED["jobs"].items():
        assert "continue-on-error" not in job, name
        for step in job["steps"]:
            if "continue-on-error" in step:
                assert step.get("name") in allowed, (name, step.get("name"))
                assert step["continue-on-error"] is True
    for action in ("bed-setup", "bed-tree-clean"):
        for step in _composite(action)["runs"]["steps"]:
            assert "continue-on-error" not in step, action


def test_the_composites_really_run_the_bed_setup_and_fail_on_a_changed_tree():
    steps = _composite("bed-setup")["runs"]["steps"]
    assert [s["run"] for s in steps if "run" in s] == [
        "uv run python -m scripts.bed.runner_bed setup"
    ]
    assert steps[0]["uses"] == "./.github/actions/hostless-setup"
    [tree] = _composite("bed-tree-clean")["runs"]["steps"]
    assert "exit 1" in tree["run"]
    assert tree["shell"] == "bash"


def test_the_bed_setup_comes_before_the_bed_goes_up_in_the_guests_lane_too():
    names = [s.get("name") for s in GUESTS_STEPS]
    setup = names.index("Set up the toolchain and the bed's own commands")
    assert GUESTS_STEPS[setup]["uses"] == "./.github/actions/bed-setup"
    assert setup < names.index("Bring the bed up")


def test_no_required_context_names_a_guests_lane_or_the_firmware_job():
    contexts = json.loads((CHECKOUT_ROOT / ".github" / "required_contexts.json").read_text())
    for context in contexts:
        assert "firmware" not in context, context
        assert "guests" not in context, context
        assert not _BED_LANE_WORDS.search(context), context


# --- the base-images job and the lanes that take its images ---------------------------------


def _images_step(name_part: str) -> "dict[str, Any]":
    [found] = [s for s in IMAGES_JOB["steps"] if name_part in s.get("name", "")]
    return found


def test_the_base_images_job_waits_for_admission_and_keys_its_cache_on_the_names_alone():
    assert IMAGES_JOB["needs"] == ["admission"]
    assert "permissions" not in IMAGES_JOB
    key = _images_step("The cache key")
    assert "uv run python -m scripts.bed.base_images names | sha256sum" in key["run"]
    assert "bed-images-${RUNNER_OS}-${RUNNER_ARCH}-${hash}" in key["run"]
    restore, save = _images_step("Restore"), _images_step("Keep the base images")
    for step in (restore, save):
        assert step["with"]["key"] == "${{ steps.key.outputs.key }}"
        assert "restore-keys" not in step["with"]
        assert step["with"]["path"] == "images"
    assert restore["uses"] == "actions/cache/restore@v6"
    assert save["uses"] == "actions/cache/save@v6"
    assert (_WORKFLOWS / "bed.yml").read_text().count("bed-images-") == 1


def test_the_base_images_are_verified_after_a_hit_and_a_fill_and_before_the_upload_and_the_save():
    names = [s["name"] for s in IMAGES_JOB["steps"] if "name" in s]
    restore, fill = _images_step("Restore"), _images_step("Fill the store")
    verify, upload = _images_step("Verify"), _images_step("Hand the base images")
    save = _images_step("Keep the base images")
    assert fill["if"] == save["if"] == "steps.restore.outputs.cache-hit != 'true'"
    assert "if" not in verify, "a hit and a fill alike are verified"
    assert "continue-on-error" not in verify
    assert verify["run"] == 'uv run python -m scripts.bed.base_images verify --dir "$PWD/images"'
    assert fill["run"] == 'uv run python -m scripts.bed.base_images fill --out "$PWD/images"'
    order = [names.index(step["name"]) for step in (restore, fill, verify, upload, save)]
    assert order == sorted(order)
    assert upload["with"]["name"] == "images"
    assert upload["with"]["path"] == "images"
    assert upload["with"]["include-hidden-files"] is True
    assert upload["with"]["overwrite"] is True


def test_every_lane_job_is_red_not_skipped_when_the_base_images_job_is():
    for job in (LANE_JOB, GUESTS_JOB):
        assert "base-images" in job["needs"]
        assert job["if"] == "${{ !cancelled() && needs.admission.result == 'success' }}"
        [guard] = [s for s in job["steps"] if "The base-images job must have" in s.get("name", "")]
        assert guard["if"] == "needs.base-images.result != 'success'"
        assert "exit 1" in _commands(guard["run"])
        assert "uses" not in guard
        for step in job["steps"]:
            if "always()" in step.get("if", ""):
                assert "needs.base-images.result == 'success'" in step["if"], step["name"]


def test_every_lane_takes_the_base_images_and_serves_them_before_the_bed_goes_up():
    for steps in (STEPS, GUESTS_STEPS):
        names = [s.get("name", s.get("uses")) for s in steps]
        fetch, up = (
            steps[names.index("Fetch the base images")],
            steps[names.index("Bring the bed up")],
        )
        assert fetch["uses"] == "actions/download-artifact@v8"
        assert fetch["with"] == {"name": "images", "path": "${{ runner.temp }}/images"}
        assert '--images "$RUNNER_TEMP/images"' in up["run"]
        assert names.index(fetch["name"]) < names.index(up["name"])


def test_the_restore_step_has_its_id_and_the_upload_has_no_condition():
    assert _images_step("Restore")["id"] == "restore"
    assert "if" not in _images_step("Hand the base images")


def test_the_unix_lane_brings_the_bed_up_with_the_images_and_nothing_else():
    assert _step("Bring the bed up")["run"] == (
        'uv run python -m scripts.bed.runner_bed up --images "$RUNNER_TEMP/images"'
    )


def test_the_image_key_step_has_its_id_and_no_image_download_or_bring_up_has_a_condition():
    assert _images_step("The cache key")["id"] == "key"
    for steps in (STEPS, GUESTS_STEPS):
        for name in ("Fetch the base images", "Bring the bed up"):
            [step] = [s for s in steps if s.get("name") == name]
            assert "if" not in step, name
