"""The workflow that runs the lab bed on a runner (``.github/workflows/bed.yml``).

Run on its own it reports and blocks nothing; ``ci.yml`` calls it for the lanes that are hosted
and judges them in its job ``bed``. These guards hold what that depends on: it is the one workflow
that runs a bed lane, each in a job of its own with its own bed, and the lanes and their labs
are the table ``RUNNER_LANES`` of ``scripts/bed/hosted.py``, which the workflow reads and never
restates; the guests lane runs from a firmware job's artifact and a guest-files job's (the files
the guests would download while they start) and is red, never skipped, when either job is; every
lane takes its base images from a job that keeps them in the Actions cache and is red, never
skipped, when it is; a push to ``main`` runs only the jobs that fill the caches; no
required context names a guests lane or the firmware job; it waits for the local-gate status
through the same step as ``ci.yml``; it holds no more than read permissions and publishes nothing.
"""

import json
import os
import re
import shlex
import subprocess
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from xdist.plugin import pytest_xdist_auto_num_workers

from scripts.bed import ready_images
from scripts.bed.hosted import NIGHTS, RUNNER_LANES, job_name, lanes_for
from scripts.bed.runner_bed import asked_copies, asked_kernel
from scripts.release_bed import RESULTS_FILE, results_artifact
from tests._ambient_env import AMBIENT_OPT_INS
from tests._fixtures import kmodcov_guests
from tests._fixtures import kmodcov_nightly_plan as plan
from tests._fixtures.gha_matrix import minutes_for
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

_WORKFLOWS = CHECKOUT_ROOT / ".github" / "workflows"
LANE_RUNS = (
    "uv run python -m scripts.bed.runner_bed run --log reports/bed/lane.txt -- $LANE_COMMAND"
)
LANE_IF = (
    "${{ !cancelled() && needs.admission.result == 'success'"
    " && needs.admission.outputs.unix != '[]' }}"
)
GUESTS_IF = (
    "${{ !cancelled() && needs.admission.result == 'success'"
    " && needs.admission.outputs.guests != '[]' }}"
)
_BED_LANE_WORDS = re.compile(
    r"coverage-bed|conformance-bed|stability-tunnel|stability-unix|stability-embedded"
)


def _load(name: str) -> "dict[str, Any]":
    return yaml.safe_load((_WORKFLOWS / name).read_text(encoding="utf-8"))


BED = _load("bed.yml")
LANE_JOB = BED["jobs"]["lane"]
STEPS = LANE_JOB["steps"]
FIRMWARE_JOB = BED["jobs"]["firmware"]
IMAGES_JOB = BED["jobs"]["base-images"]
FILES_JOB = BED["jobs"]["guest-files"]
GUESTS_JOB = BED["jobs"]["guests-lane"]
GUESTS_STEPS = GUESTS_JOB["steps"]
RESULTS_JOB = BED["jobs"]["conformance-results"]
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


def test_it_runs_on_pull_requests_and_pushes_to_main_by_hand_and_when_called():
    triggers = BED[True]
    assert set(triggers) == {"pull_request", "push", "workflow_dispatch", "workflow_call"}
    assert triggers["pull_request"] == {"branches": ["main"]}
    assert triggers["push"] == {"branches": ["main"]}
    manual = triggers["workflow_dispatch"]["inputs"]
    # The same list a call gives, optional: the one `inputs.lanes` admission reads in both.
    assert (manual["lanes"]["type"], manual["lanes"]["required"]) == ("string", False)
    assert "default" not in manual["lanes"], "an empty value runs every lane but the nightly ones"


def test_a_called_run_and_a_run_of_its_own_never_share_a_concurrency_group():
    """``github.workflow`` is the CALLER's name in a called run, so the group says which it is;
    only a pull request's run is cancelled by a newer one, and a push's group is its run's own."""
    group = BED["concurrency"]["group"]
    assert "github.workflow" not in group
    assert "inputs.lanes != '' && 'called' || 'own'" in group
    assert "github.event_name == 'pull_request' && github.ref || github.run_id" in group
    assert BED["concurrency"]["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"
    called, own = (
        group.replace("${{ inputs.lanes != '' && 'called' || 'own' }}", kind)
        for kind in ("called", "own")
    )
    assert called != own


def test_the_copies_are_a_validated_list_of_one_to_ten():
    step = next(s for s in BED["jobs"]["admission"]["steps"] if s.get("id") == "copies")
    assert "^([1-9]|10)$" in step["run"]
    assert BED["jobs"]["admission"]["env"]["RUNS"] == "${{ inputs.runs || '1' }}"
    assert (
        LANE_JOB["strategy"]["matrix"]["copy"] == "${{ fromJSON(needs.admission.outputs.copies) }}"
    )


READ_PACKAGES = {"contents": "read", "packages": "read"}


def test_it_holds_read_permissions_and_only_the_first_job_reads_statuses():
    assert BED["permissions"] == {"contents": "read"}
    assert BED["jobs"]["admission"]["permissions"] == {"statuses": "read", "contents": "read"}
    granted = {
        name: job["permissions"] for name, job in BED["jobs"].items() if "permissions" in job
    }
    assert granted == {
        "admission": BED["jobs"]["admission"]["permissions"],
        "lane": READ_PACKAGES,
        "guests-lane": READ_PACKAGES,
    }, "only the jobs that run a lane read the package, and no other job asks for more"
    text = (_WORKFLOWS / "bed.yml").read_text()
    for forbidden in ("packages: write", "secrets.", "docker login", "docker push"):
        assert forbidden not in "\n".join(
            line for line in text.splitlines() if not line.lstrip().startswith("#")
        ), forbidden


def test_it_uses_only_the_actions_the_other_workflows_pin_the_same_way():
    uses = {s["uses"] for job in BED["jobs"].values() for s in job["steps"] if "uses" in s}
    local = {u for u in uses if u.startswith("./")}
    assert local == {
        "./.github/actions/bed-setup",
        "./.github/actions/bed-tree-clean",
    }
    assert {u.split("@")[0] for u in uses - local} == {
        "actions/checkout",
        "astral-sh/setup-uv",
        "actions/upload-artifact",
        "actions/download-artifact",
        "actions/cache/restore",
        "actions/cache/save",
    }
    # The versions are ci.yml's, so one bump of all workflows needs no edit here.
    pinned = {
        s["uses"]
        for job in _load("ci.yml")["jobs"].values()
        for s in job.get("steps", [])
        if "uses" in s
    }
    assert uses - local <= pinned, uses - local - pinned
    # What the composite actions use is pinned as the other workflows' steps are.
    inner = {
        s["uses"]
        for action in ("bed-setup", "bed-tree-clean")
        for s in _composite(action)["runs"]["steps"]
        if "uses" in s
    }
    assert inner == {"./.github/actions/hostless-setup"}


def test_the_lanes_come_from_the_admission_job_each_a_job_with_its_own_bed():
    for job, output in ((LANE_JOB, "unix"), (GUESTS_JOB, "guests"), (RESULTS_JOB, "results")):
        strategy = job["strategy"]
        assert strategy["fail-fast"] is False
        listed = f"needs.admission.outputs.{output}"
        assert strategy["matrix"]["record"] == "${{ fromJSON(" + listed + ") }}"
        assert job["env"]["LANE_COMMAND"] == "${{ matrix.record.command }}"
        assert job["name"] == "${{ matrix.record.lane }} (copy ${{ matrix.copy }})"
        if job is not RESULTS_JOB:
            assert job["env"]["BED_LABS"] == "${{ matrix.record.labs }}"
    assert LANE_JOB["needs"] == ["admission", "base-images"]


_COPY_ATTEMPT_STATUS = (
    "${{ matrix.copy }}",
    "${{ github.run_attempt }}",
    "${{ job.status }}",
)


def test_each_half_must_keep_its_records_under_a_name_the_judge_can_read():
    """A lane that leaves none is red, and the name says how the job stood after its tree check."""
    from scripts.conformance_results import _KEPT, records_artifact

    for steps in (STEPS, GUESTS_STEPS):
        names = [step.get("name") for step in steps]
        keep = steps[names.index("Keep the records for the judge")]
        clean = names.index("A lane that leaves the tree changed is red")
        assert names.index(keep["name"]) == clean + 1
        assert keep["if"] == steps[clean]["if"].replace(
            "always()", "always() && matrix.record.records == 'true'"
        )
        assert "continue-on-error" not in keep
        assert keep["with"]["if-no-files-found"] == "error"
        assert keep["with"]["path"] == "reports/conformance-records"
        name = keep["with"]["name"]
        assert name == records_artifact("${{ matrix.record.lane }}", *_COPY_ATTEMPT_STATUS)
        for lane, record in RUNNER_LANES.items():
            if record.records:
                shown = name.replace("${{ matrix.record.lane }}", job_name(lane))
                for field, value in (("matrix.copy", 1), ("github.run_attempt", 2)):
                    shown = shown.replace("${{ " + field + " }}", str(value))
                assert _KEPT.fullmatch(shown.replace("${{ job.status }}", "success")), shown


def test_the_judge_runs_after_both_halves_on_what_every_attempt_kept():
    from scripts.conformance_results import records_artifact

    assert RESULTS_JOB["needs"] == ["admission", "lane", "guests-lane"]
    assert RESULTS_JOB["if"] == GUESTS_IF.replace("outputs.guests", "outputs.results")
    (fetch,) = [s for s in RESULTS_JOB["steps"] if "download-artifact" in s.get("uses", "")]
    assert fetch["with"] == {
        "pattern": records_artifact("*", "${{ matrix.copy }}", "*", "*"),
        "path": "reports/conformance-records",
    }, "each in its own directory: no merge-multiple"
    names = [s.get("name") for s in RESULTS_JOB["steps"]]
    run = names.index("Run the lane")
    assert RESULTS_JOB["steps"][run]["run"] == "$LANE_COMMAND"
    there = RESULTS_JOB["steps"][run - 1]
    assert there["run"].startswith("uv run python -m scripts.conformance_results halves "), (
        "a half that never ran is told before the step that counts as the lane's result"
    )
    assert "if" not in there
    assert RESULTS_JOB["env"]["CONFORMANCE_COPY"] == "${{ matrix.copy }}"
    (keep,) = [s for s in RESULTS_JOB["steps"] if "upload-artifact" in s.get("uses", "")]
    assert keep["if"] == f"always() && steps.{there['id']}.outcome == 'success'"
    assert keep["with"]["name"] == results_artifact(*_COPY_ATTEMPT_STATUS)
    assert keep["with"]["path"] == f"reports/{RESULTS_FILE}"
    assert (
        f"\nCONFORMANCE_RESULTS := reports/{RESULTS_FILE}\n"
        in (CHECKOUT_ROOT / "Makefile").read_text()
    )
    setup = RESULTS_JOB["steps"][: names.index("Fetch the records of both halves")]
    assert [s.get("uses", "").partition("@")[0] or s["run"] for s in setup] == [
        "actions/checkout",
        "astral-sh/setup-uv",
        "uv python install 3.10",
    ], "it runs no test, so it needs no more"


def test_the_admission_job_says_which_lanes_run_by_the_one_table():
    admission = BED["jobs"]["admission"]
    assert admission["outputs"]["unix"] == "${{ steps.lanes.outputs.unix }}"
    assert admission["outputs"]["guests"] == "${{ steps.lanes.outputs.guests }}"
    assert admission["outputs"]["results"] == "${{ steps.lanes.outputs.results }}"
    assert admission["env"]["CALLED_LANES"] == "${{ inputs.lanes }}"
    [lanes] = [s for s in admission["steps"] if s.get("id") == "lanes"]
    assert lanes["run"] == (
        "uv run --no-project --with tomli python scripts/bed/hosted.py lanes"
        ' --event "$GITHUB_EVENT_NAME" --called "$CALLED_LANES" --copies "$RUNS"'
        ' >> "$GITHUB_OUTPUT"'
    )
    [copies] = [s for s in admission["steps"] if s.get("id") == "copies"]
    assert 'seq -s, 1 "$RUNS"' in copies["run"], "the same number makes the list of copies"
    assert "if" not in lanes, "every event has a lanes step"
    assert admission["steps"][-1] is lanes


def _admission_steps(job: dict) -> "list[dict]":
    """The steps of ci.yml's *job* that admit a head: those that read the one decision. The rest
    look for the run that tested a push to main (``tests/unit/scripts/test_tested_tree.py``)."""
    return [step for step in job["steps"] if "AWAIT_LOCAL_GATE" in step["if"]]


def test_the_lanes_step_reads_the_tree_the_lane_jobs_check_out_and_every_event_has_uv_and_python():
    """The checkout after the shared steps has no condition and no ref (the default, the tree
    the lane jobs get), so a branch older than the table still has it; uv and Python are set up
    only where the shared steps did not."""
    steps = BED["jobs"]["admission"]["steps"]
    shared = _admission_steps(_load("ci.yml")["jobs"]["gate-admission"])
    extra = steps[1 + len(shared) : -1]
    assert [s.get("uses", s.get("name")).split("@")[0] for s in extra] == [
        "actions/checkout",
        "astral-sh/setup-uv",
        "Set up Python 3.10",
    ]
    assert "if" not in extra[0]
    assert "with" not in extra[0]
    for step in extra[1:]:
        assert step["if"] == "env.AWAIT_LOCAL_GATE != 'true'"
    assert extra[1]["with"] == {
        "version-file": "uv.lock",
        "save-cache": "${{ github.ref == 'refs/heads/main' }}",
        "enable-cache": False,
    }
    assert extra[2]["run"] == "uv python install 3.10"


_GUESTS_OR_THE_CACHE_FILL = (
    "${{ needs.admission.outputs.guests != '[]'"
    " || (inputs.lanes == '' && github.event_name == 'push') }}"
)


def test_the_firmware_runs_only_for_a_guests_lane_or_the_push_that_fills_the_cache():
    assert FIRMWARE_JOB["if"] == _GUESTS_OR_THE_CACHE_FILL
    assert FIRMWARE_JOB["needs"] == ["admission"]


def test_the_lane_step_is_one_command_that_returns_the_lanes_own_status():
    """The status of a red lane is the step's: no pipe (a pipe is the status of its last command
    without pipefail, which a `run:` step does not set), no `if:`, and no continue-on-error on the
    step or the job. The copy to the log is `runner_bed run --log`'s, tested on real commands."""
    lane = _step("Run the lane")
    assert lane["run"].strip() == LANE_RUNS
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


def test_the_guests_job_gives_pytest_the_workers_of_its_record():
    """A name xdist does not read would leave the lane at one worker per processor, unseen."""
    (name,) = [n for n, v in GUESTS_JOB["env"].items() if v == "${{ matrix.record.workers }}"]
    with pytest.MonkeyPatch.context() as env:
        env.setenv(name, "8")
        assert pytest_xdist_auto_num_workers(SimpleNamespace()) == 8


def test_the_guests_job_asks_the_bed_for_the_copies_of_its_record(monkeypatch):
    """A name `up` does not read would leave the lane with one guest of each, unseen."""
    (name,) = [n for n, v in GUESTS_JOB["env"].items() if v == "${{ matrix.record.copies }}"]
    monkeypatch.setenv(name, "bb1350=4")
    assert len(asked_copies()["bb1350"]) == 4


def test_the_guests_job_asks_the_bed_for_the_kernel_of_its_record(monkeypatch):
    """The name is the job's and not one step's: `up` reads it, and `run` to refuse another bed."""
    where = "${{ matrix.record.kmodcov_kernel }}"
    (name,) = [n for n, v in GUESTS_JOB["env"].items() if v == where]
    monkeypatch.setenv(name, "kg313-64")
    assert asked_kernel() == "kg313-64"
    assert not [s["name"] for s in GUESTS_STEPS if name in s.get("env", {})]


def test_the_view_and_the_python_are_the_local_beds():
    env = LANE_JOB["env"]
    assert env["BED_LABS"] == "${{ matrix.record.labs }}"
    floor = (CHECKOUT_ROOT / ".python-versions").read_text().split()[0]
    assert env["UV_PYTHON"] == floor
    assert any(s.get("with", {}).get("python") == floor for s in STEPS if "uses" in s)
    assert GUESTS_JOB["env"]["UV_PYTHON"] == floor
    assert any(s.get("with", {}).get("python") == floor for s in GUESTS_STEPS if "uses" in s)


BED_KEYS = [key for key, lane in RUNNER_LANES.items() if not lane.judges]


def _labs_a_lane_needs(key: str, view: str = "") -> "list[str]":
    """The labs lane *key*'s lease line asks for, as ``make -n`` reads the Makefile's list.

    *view* is the run's ``BED_LABS``: a lane whose lab depends on it (the modules lane) is asked
    with the view it has on a runner.
    """
    done = subprocess.run(
        ["make", "-n", *shlex.split(key)[1:]],
        cwd=CHECKOUT_ROOT,
        env={
            **{k: v for k, v in os.environ.items() if k not in ("BED_LABS", "MAKEFLAGS")},
            "BED_LABS": view,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    [acquire] = [
        ln for ln in done.stdout.splitlines() if "bed_lease.py" in ln and " acquire " in ln
    ]
    return re.findall(r"--needs-lab (\S+)", acquire)


@pytest.mark.parametrize("key", BED_KEYS)
def test_the_view_is_exactly_the_labs_each_lane_it_runs_needs(key):
    """The table's labs equal the Makefile's list, which is the list's only copy."""
    needs = _labs_a_lane_needs(key, RUNNER_LANES[key].labs)
    assert needs, f"{key} names no lab"
    assert set(RUNNER_LANES[key].labs.split(",")) == set(needs)


def test_the_modules_lane_needs_the_lab_of_the_module_guests_on_every_bed():
    """The same line, whatever the view: the lab of the module guests, never the lab of test1."""
    assert _labs_a_lane_needs("make coverage-bed-modules") == ["modules"]
    assert _labs_a_lane_needs("make coverage-bed-modules", "unix") == ["modules"]
    assert _labs_a_lane_needs("make coverage-bed-modules", "modules") == ["modules"]


@pytest.mark.parametrize("key", BED_KEYS)
def test_a_lane_has_guests_exactly_when_its_view_holds_more_than_the_unix_hosts(key):
    lane = RUNNER_LANES[key]
    assert lane.guests is (lane.labs != "unix")


def test_the_bed_comes_up_before_the_lane_and_what_explains_it_is_kept_after_whatever_it_did():
    names = [s.get("name", s.get("uses")) for s in STEPS]
    lane = names.index("Run the lane")
    assert names.index("Bring the bed up") < lane
    assert not [n for n in names if "bed down" in n or "Check every need" in n], names
    for name in (
        "A lane that leaves the tree changed is red",
        "Diagnostics, peak memory and disk",
        "Keep the results",
    ):
        step = _step(name)
        assert step["if"] == "always() && needs.base-images.result == 'success'", name
        assert names.index(name) > lane
    for name in ("Diagnostics, peak memory and disk", "Keep the results"):
        assert _step(name)["continue-on-error"] is True, name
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
    assert kept["name"] == (
        "bed-${{ matrix.record.lane }}-copy${{ matrix.copy }}-${{ github.run_attempt }}"
    )


def test_the_first_job_is_the_gate_admission_step_for_step_with_steps_before_and_after():
    """One source for the admission: every step of ci.yml's job that admits a head, in order and
    with nothing between them, equal to this one's (the checkout's ref and depth, the uv setup, the
    wait), its time limit, condition and token, and no permission that job does not have.
    The step before turns ``runs`` into the copies;
    the steps after are the lanes' (tested above)."""
    ci = _load("ci.yml")["jobs"]["gate-admission"]
    here = BED["jobs"]["admission"]
    assert here["steps"][0]["id"] == "copies"
    shared = _admission_steps(ci)
    assert shared
    assert here["steps"][1 : 1 + len(shared)] == shared
    assert here["timeout-minutes"] == ci["timeout-minutes"]
    assert here["permissions"].items() <= ci["permissions"].items()
    assert here["runs-on"] == ci["runs-on"]
    extra = {"RUNS", "CALLED_LANES"}
    assert {k: v for k, v in here["env"].items() if k not in extra} == ci["env"]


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


def test_the_workflow_names_no_lane_for_the_table_of_hosted_py_is_the_only_one():
    """The lanes a run has, with their commands, labs and guests, are ``RUNNER_LANES``; a name
    here would be a second copy that a new lane must be added to twice."""
    text = (_WORKFLOWS / "bed.yml").read_text()
    assert not _BED_LANE_WORDS.findall(text)
    assert "make " not in "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )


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


def test_the_artifact_step_runs_on_a_hit_and_a_miss_and_fails_without_files():
    upload = _firmware_step("Hand the firmware")
    assert "if" not in upload
    assert upload["with"]["if-no-files-found"] == "error"


def test_the_guests_lane_runs_when_admission_passed_and_is_red_not_skipped_without_firmware():
    cond = GUESTS_JOB["if"]
    assert cond == GUESTS_IF
    assert GUESTS_JOB["needs"] == ["admission", "firmware", "guest-files", "base-images"]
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
            " && needs.guest-files.result == 'success'"
            " && needs.base-images.result == 'success'"
        ), name
    second = GUESTS_STEPS[1]
    assert second["if"] == "needs.base-images.result != 'success'"
    assert "exit 1" in _commands(second["run"])
    assert "uses" not in second


def test_the_lane_jobs_run_when_admission_passed_and_the_cache_jobs_say_when_they_have_a_use():
    assert LANE_JOB["if"] == LANE_IF
    assert "if" in FIRMWARE_JOB
    assert "if" in IMAGES_JOB
    assert "if" not in BED["jobs"]["admission"]


def test_the_guests_lane_takes_the_firmware_and_brings_the_bed_up_with_it_before_the_lane():
    names = [s.get("name", s.get("uses")) for s in GUESTS_STEPS]
    fetch = _guests_step("Fetch the firmware")
    up, lane = _guests_step("Bring the bed up"), _guests_step("Run the lane")
    assert fetch["with"] == {"name": "firmware", "path": "${{ runner.temp }}/firmware"}
    assert fetch["if"] == "matrix.record.firmware == 'true'"
    env = GUESTS_JOB["env"]
    assert env["NEEDS_FIRMWARE"] == "${{ matrix.record.firmware }}"
    assert env["NEEDS_GUEST_FILES"] == "${{ matrix.record.guest_files }}"
    assert _commands(up["run"]) == [
        "set -euo pipefail",
        'options=(--images "$RUNNER_TEMP/images" --ready)',
        'if [ "$NEEDS_FIRMWARE" = true ]; then options+=(--firmware "$RUNNER_TEMP/firmware"); fi',
        'if [ "$NEEDS_GUEST_FILES" = true ] || [ -n "$BED_KMODCOV_KERNEL" ]; then',
        'options+=(--guest-files "$RUNNER_TEMP/guest-files")',
        "fi",
        'uv run --no-sync python -m scripts.bed.runner_bed up "${options[@]}"',
    ]
    assert names.index(fetch["name"]) < names.index(up["name"]) < names.index(lane["name"])
    assert names.index("The firmware job must have succeeded") == 0
    assert lane["run"].strip() == LANE_RUNS
    assert "if" not in lane
    assert "continue-on-error" not in lane
    assert up["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert _guests_step("Keep the results")["continue-on-error"] is True


def test_the_guests_lane_shares_the_unix_jobs_setup_and_tree_check_and_the_copies():
    for steps in (STEPS, GUESTS_STEPS):
        uses = [s["uses"] for s in steps if "uses" in s]
        assert "./.github/actions/bed-setup" in uses
        assert "./.github/actions/bed-tree-clean" in uses
    assert GUESTS_JOB["strategy"]["fail-fast"] is False
    assert GUESTS_JOB["strategy"]["matrix"]["copy"] == LANE_JOB["strategy"]["matrix"]["copy"]
    assert GUESTS_JOB["env"]["LANE_COMMAND"] == LANE_JOB["env"]["LANE_COMMAND"]


def test_only_the_verdict_and_the_failure_report_wait_for_the_called_bed_workflow():
    """The guests lane lives in the called workflow, so no job of ci.yml can name it: the called
    run as a whole is `bed-lanes`, and nothing else of the pull request workflow waits for it."""
    ci = _load("ci.yml")
    for job_id, job in ci["jobs"].items():
        needs = job.get("needs", [])
        needs = [needs] if isinstance(needs, str) else needs
        assert "bed-lanes" not in needs or job_id in {"bed", "report-failure"}, job_id


def test_the_restore_step_is_named_and_comes_between_the_key_and_the_build():
    names = [s.get("name") for s in FIRMWARE_JOB["steps"]]
    key, restore, build = (
        names.index("The cache key"),
        names.index(_firmware_step("Restore")["name"]),
        names.index("Build the firmware"),
    )
    assert key < restore < build
    assert _firmware_step("Restore")["id"] == "restore"
    assert _firmware_step("Restore")["uses"].startswith("actions/cache/restore@")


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


def test_the_tree_check_composite_fails_on_a_changed_tree():
    [tree] = _composite("bed-tree-clean")["runs"]["steps"]
    assert "exit 1" in tree["run"]


def test_the_headers_are_unpacked_for_the_release_the_record_carries_and_only_for_that_lane():
    """From the guest files, which keep them with the image (#2435), never from the archive."""
    from scripts.bed.hosted import _record
    from scripts.render_chaos_guest_seed import headers_pins, module_kernel_release

    step = _guests_step("The headers, the compiler and kmod")
    assert step["if"] == "matrix.record.kernel_release != ''"
    assert step["run"].splitlines() == [
        "set -euo pipefail",
        "scripts/ci_apt_install.sh gcc-13 kmod libelf1t64",
        'uv run python -m scripts.bed.kernel_headers --from "$RUNNER_TEMP/guest-files"',
    ], "the compiler and kmod are installed, the headers (each held to its pin) are unpacked"
    release = module_kernel_release()
    kept = [pin.filename for pin in headers_pins("amd64")]
    assert [name.split("_")[0] for name in kept] == [
        f"linux-headers-{release.removesuffix('-generic')}",
        f"linux-headers-{release}",
    ]
    names = [s.get("name") for s in GUESTS_STEPS]
    assert names.index("Fetch the guest files") < names.index(step["name"])
    assert names.index(step["name"]) < names.index("Bring the bed up")
    assert _record("make coverage-bed-modules")["kernel_release"] == module_kernel_release()
    others = [key for key, lane in RUNNER_LANES.items() if not lane.headers]
    assert others
    assert all("kernel_release" not in _record(key) for key in others)
    assert module_kernel_release() not in (_WORKFLOWS / "bed.yml").read_text(), (
        "the release is the guest table's, never a literal in the workflow"
    )


# --- the base-images job and the lanes that take its images ---------------------------------


def _images_step(name_part: str) -> "dict[str, Any]":
    [found] = [s for s in IMAGES_JOB["steps"] if name_part in s.get("name", "")]
    return found


def test_the_base_images_job_waits_for_admission_and_keys_its_cache_on_the_names_alone():
    assert IMAGES_JOB["needs"] == ["admission"]
    assert IMAGES_JOB["if"] == (
        "${{ needs.admission.outputs.unix != '[]' || needs.admission.outputs.guests != '[]'"
        " || (inputs.lanes == '' && github.event_name == 'push') }}"
    )
    assert "permissions" not in IMAGES_JOB
    key = _images_step("The cache key")
    assert "uv run python -m scripts.bed.base_images names | sha256sum" in key["run"]
    assert "bed-images-${RUNNER_OS}-${RUNNER_ARCH}-${hash}" in key["run"]
    restore, save = _images_step("Restore"), _images_step("Keep the base images")
    for step in (restore, save):
        assert step["with"]["key"] == "${{ steps.key.outputs.key }}"
        assert "restore-keys" not in step["with"]
        assert step["with"]["path"] == "images"
    assert restore["uses"].startswith("actions/cache/restore@")
    assert save["uses"].startswith("actions/cache/save@")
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


def test_every_lane_job_is_red_not_skipped_when_the_base_images_job_is():
    for job, condition in ((LANE_JOB, LANE_IF), (GUESTS_JOB, GUESTS_IF)):
        assert "base-images" in job["needs"]
        assert job["if"] == condition
        [guard] = [s for s in job["steps"] if "The base-images job must have" in s.get("name", "")]
        assert guard["if"] == "needs.base-images.result != 'success'"
        assert "exit 1" in _commands(guard["run"])
        assert "uses" not in guard
        for step in job["steps"]:
            if "always()" in step.get("if", ""):
                assert "needs.base-images.result == 'success'" in step["if"], step["name"]


def test_the_restore_step_has_its_id():
    assert _images_step("Restore")["id"] == "restore"


def test_the_unix_lane_brings_the_bed_up_with_the_images_and_nothing_else():
    up = _step("Bring the bed up")
    assert up["run"] == (
        "uv run --no-sync python -m scripts.bed.runner_bed up"
        ' --images "$RUNNER_TEMP/images" --ready'
    )
    assert up["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert "GH_TOKEN" not in str(LANE_JOB["env"]), "the token is the step's, never the lane's"


# --- the guest-files job and the guests lane that takes its files ---------------------------


def _files_step(name_part: str) -> "dict[str, Any]":
    [found] = [s for s in FILES_JOB["steps"] if name_part in s.get("name", "")]
    return found


def test_the_guest_files_job_waits_for_admission_and_is_skipped_as_the_firmware_is():
    assert FILES_JOB["needs"] == ["admission"]
    assert "permissions" not in FILES_JOB
    assert FILES_JOB["if"] == FIRMWARE_JOB["if"] == _GUESTS_OR_THE_CACHE_FILL
    assert "guest-files" not in yaml.safe_dump(LANE_JOB), "the Unix lanes never wait for it"


def test_the_guest_files_key_is_the_names_hash_with_no_fallback_and_one_home():
    key = _files_step("The cache key")
    assert key["id"] == "key"
    assert "uv run python -m scripts.bed.guest_files names | sha256sum" in key["run"]
    assert "bed-guest-files-${RUNNER_OS}-${RUNNER_ARCH}-${hash}" in key["run"]
    restore, save = _files_step("Restore"), _files_step("Keep the guest files")
    for step in (restore, save):
        assert step["with"]["key"] == "${{ steps.key.outputs.key }}"
        assert "restore-keys" not in step["with"]
        assert step["with"]["path"] == "guest-files"
    assert restore["uses"].startswith("actions/cache/restore@")
    assert save["uses"].startswith("actions/cache/save@")
    assert restore["id"] == "restore"
    assert (_WORKFLOWS / "bed.yml").read_text().count("bed-guest-files-") == 1


def test_the_guest_files_are_verified_after_a_hit_and_a_fill_and_before_the_upload_and_the_save():
    names = [s["name"] for s in FILES_JOB["steps"] if "name" in s]
    restore, fill = _files_step("Restore"), _files_step("Download the guest files")
    verify, upload = _files_step("Verify"), _files_step("Hand the guest files")
    save = _files_step("Keep the guest files")
    assert fill["if"] == save["if"] == "steps.restore.outputs.cache-hit != 'true'"
    assert "if" not in verify, "a hit and a fill alike are verified"
    assert "continue-on-error" not in verify
    assert verify["run"] == (
        'uv run python -m scripts.bed.guest_files verify --dir "$PWD/guest-files"'
    )
    assert fill["run"] == 'uv run python -m scripts.bed.guest_files fill --out "$PWD/guest-files"'
    order = [names.index(step["name"]) for step in (restore, fill, verify, upload, save)]
    assert order == sorted(order)
    assert "always()" not in yaml.safe_dump(FILES_JOB)
    assert upload["if"] == "needs.admission.outputs.guests != '[]'", "only for a lane that takes it"


def test_the_guests_lane_is_red_not_skipped_without_the_guest_files():
    [guard] = [s for s in GUESTS_STEPS if "The guest-files job must have" in s.get("name", "")]
    assert guard["if"] == "needs.guest-files.result != 'success'"
    assert "exit 1" in _commands(guard["run"])
    assert "uses" not in guard
    for step in GUESTS_STEPS:
        if "always()" in step.get("if", ""):
            assert "needs.guest-files.result == 'success'" in step["if"], step["name"]


def test_the_guest_files_a_guests_lane_needs_follow_from_the_runner_lanes_table():
    """Which lanes need the files is the table's ``guest_files`` flag, read by admission; no lane is
    named in the job, and `up` itself refuses a view that has them without the option."""
    text = (_WORKFLOWS / "bed.yml").read_text()
    for key in RUNNER_LANES:
        assert key not in text, key


# --- the lane of one old kernel: files of its own ---------------------------------------------

KERNEL_IF = "matrix.record.kmodcov_kernel != ''"
KERNEL_FILES = "${{ runner.temp }}/guest-files"


def _kernel_steps() -> "list[dict[str, Any]]":
    return [s for s in GUESTS_STEPS if KERNEL_IF in s.get("if", "")]


def _kernel_files_steps() -> "list[dict[str, Any]]":
    """The steps that get an old kernel's files and stage them: all but the two on artifacts."""
    processor, *files, evidence = _kernel_steps()
    assert (processor["id"], evidence["uses"].split("@")[0]) == (
        "processor",
        "actions/upload-artifact",
    )
    return files


def test_a_lane_with_no_kernel_runs_none_of_a_kernels_steps_and_fetches_what_it_did():
    """The record of another lane has no such field, and GitHub reads that as an empty one."""
    fetch = _guests_step("Fetch the guest files")
    assert fetch["if"] == (
        "matrix.record.guest_files == 'true' && matrix.record.kmodcov_kernel == ''"
    )
    assert fetch["with"] == {"name": "guest-files", "path": KERNEL_FILES}
    for step in _kernel_steps():
        assert step["if"].startswith(KERNEL_IF), step["name"]
        assert "||" not in step["if"], step["name"]


def test_a_kernels_files_are_cached_by_kernel_and_pins_with_no_fallback():
    """A key that misses a part would give back another kernel's files, or old ones."""
    key, restore, *_, save, _stage = _kernel_files_steps()
    assert 'guest_files names --kernel "$KMODCOV_KERNEL" | sha256sum' in key["run"]
    for part in ("${RUNNER_ARCH}", "${KMODCOV_KERNEL}", "${hash}"):
        assert part in key["run"]
    of_the_key = {"path": KERNEL_FILES, "key": f"${{{{ steps.{key['id']}.outputs.key }}}}"}
    assert restore["with"] == save["with"] == of_the_key


def test_a_kernels_files_are_mended_and_verified_after_a_hit_too_and_before_any_use():
    key, restore, fill, verify, save, stage = _kernel_files_steps()
    assert fill["if"] == verify["if"] == stage["if"] == KERNEL_IF, "whether it was a hit or not"
    assert f"steps.{restore['id']}.outputs.cache-hit != 'true'" in save["if"]
    assert " fill " in fill["run"]
    assert " verify " in verify["run"]
    assert fill["env"]["ENTRY"] == (
        f"${{{{ steps.{restore['id']}.outputs.cache-hit == 'true'"
        f" && steps.{key['id']}.outputs.key || '' }}}}"
    ), "after a miss there is no entry to delete, and every file is missing"
    assert '--entry "$ENTRY"' in fill["run"], "without it a damaged entry is mended unseen"
    assert not any("continue-on-error" in step for step in _kernel_steps())
    names = [step.get("name") for step in GUESTS_STEPS]
    assert names.index(stage["name"]) < names.index("Bring the bed up")


def test_the_lane_finds_a_kernels_trees_and_files_and_downloads_nothing():
    """A name that is not read, or that the suite's own conftest drops, would leave the tests with
    their defaults: another directory, and a download in the middle of a run."""
    told = re.findall(r'echo "(\w+)=(\S+)" >> "\$GITHUB_ENV"', _kernel_files_steps()[-1]["run"])
    assert dict(told) == {
        "KMODCOV_KERNELS_DIR": "$kernels",
        "OTTO_KMODCOV_KERNELS_DIR": "$kernels",
        kmodcov_guests.CACHE_VARIABLE: "$RUNNER_TEMP/guest-files",
        "OTTO_KMODCOV_NO_PULL": "1",
        "KMODCOV_STAGE_TREES": "0",
    }
    makes_own = {"KMODCOV_KERNELS_DIR", "KMODCOV_STAGE_TREES"}
    assert {name for name, _ in told} - makes_own <= set(AMBIENT_OPT_INS)
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    for name in makes_own:
        assert f"\n{name} ?=" in makefile, name


_ALL_GUESTS_RECORDS = lanes_for("workflow_dispatch", json.dumps(list(RUNNER_LANES)))["guests"]
"""The record of every lane this job can run."""
_KERNEL_RECORDS = [r for r in _ALL_GUESTS_RECORDS if "kmodcov_kernel" in r]


def _filled(text: str, record: "dict[str, str]", **contexts: str) -> str:
    """*text* with each ``${{ name }}`` of it filled in: the record's fields, and *contexts*."""
    known = {f"matrix.record.{k}": v for k, v in record.items()}
    known |= {name.replace("__", "."): value for name, value in contexts.items()}
    return re.sub(r"\$\{\{ ([\w.]+) \}\}", lambda m: known[m[1]], text)


def _steps_of(record: "dict[str, str]") -> "list[dict[str, Any]]":
    """The steps a job of *record* may run: those whose conditions on the record hold."""

    def holds(condition: str) -> bool:
        asked = re.findall(r"matrix\.record\.(\w+) (==|!=) '(\w*)'", condition)
        return all((record.get(f, "") == value) is (op == "==") for f, op, value in asked)

    return [step for step in GUESTS_STEPS if holds(step.get("if", ""))]


def _limits_of(record: "dict[str, str]") -> "dict[str, int]":
    return {
        step["name"]: minutes_for(step["timeout-minutes"], record)
        for step in _steps_of(record)
        if "timeout-minutes" in step
    }


def test_every_limit_of_an_old_kernels_job_is_the_plans_and_they_fit_into_the_jobs():
    """A limit that only the workflow knows is not in the job's, which then ends the job before
    its own steps do: nothing of what explains it is kept."""
    assert len(_KERNEL_RECORDS) == 66
    for record in _KERNEL_RECORDS:
        limits = _limits_of(record)
        assert limits == {
            "Restore the old kernel's files of these names": plan.CACHE_RESTORE_MIN,
            "Keep the old kernel's files for the next run of these names": plan.CACHE_SAVE_MIN,
            "Download the old kernel's files, or those the cache gave back damaged": plan.FILES_MIN,
            "The build trees and the compilers of the old kernel's modules": plan.STAGING_MIN,
            "Bring the bed up": plan.BRING_UP_MIN,
            "Run the lane": int(record["lane_minutes"]),
            "Diagnostics, peak memory and disk": plan.DIAGNOSTICS_MIN,
            "Keep the results": plan.RESULTS_MIN,
            "Keep the evidence of an old kernel's job that failed": plan.EVIDENCE_MIN,
        }, record["lane"]
        whole = minutes_for(GUESTS_JOB["timeout-minutes"], record)
        assert sum(limits.values()) + plan.OTHER_SET_UP_MIN <= whole, record["lane"]


def test_no_two_artifacts_of_a_run_or_of_its_attempts_have_one_name():
    """The second upload of a name fails, and with it goes what one of the two jobs left."""
    for event in NIGHTS:
        names = [
            _filled(
                step["with"]["name"],
                record,
                matrix__copy=copy,
                github__run_attempt=attempt,
                job__status="failure",
                steps__processor__outputs__suffix="-One-Model" * ("kmodcov_kernel" in record),
            )
            for record in lanes_for("schedule", event, 3)["guests"]
            for step in _steps_of(record)
            if step.get("uses", "").startswith("actions/upload-artifact@")
            for copy in ("1", "2", "3")
            for attempt in ("1", "2")
        ]
        assert len(names) > 2 * 33 * 6
        assert len(set(names)) == len(names), event
        assert not [name for name in names if not re.fullmatch(r"[\w.-]+", name)]


def test_an_old_kernels_artifacts_name_its_processor_and_a_failed_job_keeps_the_evidence():
    """Times of two processor models do not compare, and one night's jobs get several models."""
    processor = _kernel_steps()[0]
    assert "runner_bed processor)" in processor["run"]
    assert 'echo "suffix=-$model" >> "$GITHUB_OUTPUT"' in processor["run"]
    kept, evidence = GUESTS_STEPS[-2:]
    assert "!success()" in evidence["if"], "a cancelled job's too"
    for step in (kept, evidence):
        assert "${{ steps.processor.outputs.suffix }}" in step["with"]["name"]
    assert kept["if"].startswith("always()")
    records = ["reports/kmodcov-nightly/records", "reports/kmodcov-observations"]
    assert kept["with"]["path"].split() == ["reports/junit", "reports/bed", *records]
    assert evidence["with"]["path"].split() == ["reports/kmodcov-nightly", "reports/kmodcov-guests"]


# --- the jobs of ci.yml that choose, call and judge the hosted lanes ------------------------

CI = _load("ci.yml")
CI_JOBS = CI["jobs"]
RUN_LISTED = "needs.bed-scope.outputs.run != '' && needs.bed-scope.outputs.run != '[]'"


def _runs(job_id: str) -> "dict[str, str]":
    """The scripts of a job's steps by step id (a step with no id by its name)."""
    steps = CI_JOBS[job_id]["steps"]
    return {s.get("id", s.get("name", "")): s["run"] for s in steps if "run" in s}


def test_the_scope_job_uses_the_range_budget_scope_made_and_makes_none_of_its_own():
    scope = CI_JOBS["bed-scope"]
    assert scope["needs"] == ["gate-admission", "budget-scope"]
    for step in scope["steps"]:
        if step.get("id") in ("base-answer", "head-answer"):
            assert step["env"]["BASE"] == "${{ needs.budget-scope.outputs.base }}"
            assert step["env"]["HEAD"] == "${{ needs.budget-scope.outputs.head }}"
    for script in _runs("bed-scope").values():
        for restated in ("merge-base", "BEFORE", "origin/main", "0000000"):
            assert restated not in script, restated


def test_the_scope_job_asks_the_base_first_alone_then_the_head_then_says_what_has_to_run():
    scope = CI_JOBS["bed-scope"]
    assert set(scope["outputs"]) == {"base_needed", "head_needed", "run"}
    ids = [s["id"] for s in scope["steps"] if "id" in s]
    assert ids == ["workspace", "evidence", "base-answer", "head-answer", "to-run"]
    _, _, base, head, run = (_runs("bed-scope")[i] for i in ids)
    assert "bed-head" not in base, "the head's copy is not run for the base's answer"
    assert "$BARE_PYTHON scripts/bed/hosted.py needed" in base
    assert 'COPY="$RUNNER_TEMP/bed-head/scripts/bed/hosted.py"' in head
    assert '$BARE_PYTHON "$COPY" needed' in head
    assert (
        '$BARE_PYTHON scripts/bed/hosted.py scope --needed "$BASE_NEEDED" --needed "$HEAD_NEEDED"'
    ) in run
    assert 'git worktree add --detach "$RUNNER_TEMP/bed-head" "$HEAD"' in head


def test_the_called_workflow_runs_for_what_has_no_green_evidence_and_only_for_a_listed_run():
    lanes = CI_JOBS["bed-lanes"]
    assert lanes["needs"] == ["gate-admission", "bed-scope"]
    assert lanes["if"] == RUN_LISTED
    assert lanes["uses"] == "./.github/workflows/bed.yml"
    assert lanes["with"] == {"lanes": "${{ needs.bed-scope.outputs.run }}"}
    assert lanes["permissions"] == {"contents": "read", "packages": "read", "statuses": "read"}
    assert "steps" not in lanes


def test_the_verdict_job_always_runs_and_is_red_unless_what_it_needs_succeeded():
    job = CI_JOBS["bed"]
    assert job["needs"] == ["gate-admission", "budget-scope", "bed-scope", "bed-lanes"]
    assert job["if"].startswith("always() && ")
    assert job["permissions"] == {"contents": "read", "actions": "read", "statuses": "read"}
    first = job["steps"][0]
    assert first["env"] == {
        "ADMISSION": "${{ needs.gate-admission.result }}",
        "BUDGET": "${{ needs.budget-scope.result }}",
        "SCOPE_RESULT": "${{ needs.bed-scope.result }}",
    }
    for result in ("ADMISSION", "BUDGET", "SCOPE_RESULT"):
        assert f'[ "${result}" = success ]' in first["run"]
    assert "exit 1" in first["run"]
    assert "if" not in first


def test_the_verdict_step_joins_both_lists_with_the_trusted_copy():
    step = next(s for s in CI_JOBS["bed"]["steps"] if "verdict" in s.get("run", ""))
    assert step["env"] == {
        "SCOPE_RESULT": "${{ needs.bed-scope.result }}",
        "BASE_NEEDED": "${{ needs.bed-scope.outputs.base_needed }}",
        "HEAD_NEEDED": "${{ needs.bed-scope.outputs.head_needed }}",
        "EVIDENCE_SHA": "${{ steps.evidence.outputs.sha }}",
        "EVIDENCE_TREE": "${{ steps.evidence.outputs.tree }}",
        "GH_TOKEN": "${{ github.token }}",
    }
    script = step["run"]
    assert "$BARE_PYTHON scripts/bed/hosted.py verdict" in script
    assert '--needed "$BASE_NEEDED" --needed "$HEAD_NEEDED"' in script
    assert "--evidence" not in script
    assert "${{" not in script


def test_each_job_asks_git_itself_whose_local_runs_count_before_the_heads_code_runs():
    """On pull requests only, never through an output of the other job, which GitHub may drop."""
    ids = [s.get("id") for s in CI_JOBS["bed-scope"]["steps"]]
    assert ids.index("evidence") < ids.index("head-answer")
    asked = _runs("bed-scope")["evidence"]
    assert 'TREE="$(git rev-parse "$HEAD^{tree}")"' in asked, "a failure of git stops the step"
    condition = asked.index('if [ "$EVENT_NAME" = pull_request ]')
    assert condition < asked.index("GITHUB_OUTPUT") < asked.rindex("fi")
    for job_id, verb in (("bed-scope", "scope"), ("bed", "verdict")):
        [step] = [s for s in CI_JOBS[job_id]["steps"] if f"hosted.py {verb}" in s.get("run", "")]
        assert step["env"]["EVIDENCE_SHA"] == "${{ steps.evidence.outputs.sha }}", job_id
        assert step["env"]["EVIDENCE_TREE"] == "${{ steps.evidence.outputs.tree }}", job_id
        assert '--sha "$EVIDENCE_SHA" --tree "$EVIDENCE_TREE"' in step["run"], job_id
        assert '--repo-slug "$GITHUB_REPOSITORY"' in step["run"], job_id
    assert "evidence" not in _runs("bed-scope")["head-answer"].lower()


def test_the_scope_step_reads_the_statuses_with_a_token_of_its_own_and_the_job_may_only_read():
    job = CI_JOBS["bed-scope"]
    assert job["permissions"] == {"contents": "read", "statuses": "read"}
    to_run = next(s for s in job["steps"] if s.get("id") == "to-run")
    assert to_run["env"]["GH_TOKEN"] == "${{ github.token }}"


def test_the_scope_and_verdict_scripts_take_every_expression_through_env():
    """An expression holding JSON inlined into a script is code the list can write."""
    for job_id in ("bed-scope", "bed"):
        for step in CI_JOBS[job_id]["steps"]:
            if "run" in step:
                assert "${{" not in step["run"], (job_id, step.get("name"))


def test_the_verdict_is_a_required_context():
    required = json.loads((CHECKOUT_ROOT / ".github/required_contexts.json").read_text())
    assert "bed" in required, "the verdict is the one required bed context"


@pytest.mark.parametrize("job", [LANE_JOB, GUESTS_JOB])
def test_the_job_name_the_workflow_gives_a_lane_is_the_one_the_verdict_looks_for(job):
    """The name format lives in bed.yml and in the pattern of hosted.py: render one, judge it."""
    from scripts.bed import hosted

    group = "unix" if job is LANE_JOB else "guests"
    lanes = hosted.lanes_for("workflow_dispatch")[group]
    assert lanes
    for record in lanes:
        name = job["name"].replace("${{ matrix.record.lane }}", record["lane"])
        name = name.replace("${{ matrix.copy }}", "1")
        called = f"bed-lanes / {name}"
        jobs = [{"name": called, "status": "completed", "conclusion": "success"}]
        pair = json.dumps([[record["command"], record["lane"]]])
        assert hosted.verdict("success", pair, jobs, {}).ok, called


def test_the_range_comes_from_a_git_only_step_that_runs_before_any_project_code():
    """bed-scope and bed trust budget-scope's `base` and `head`, so no script of the checkout
    may be able to write them: they come from a step that uses git alone, and the step that
    does run project code takes them through `env` and writes neither."""
    job = CI_JOBS["budget-scope"]
    assert job["outputs"]["base"] == "${{ steps.range.outputs.base }}"
    assert job["outputs"]["trusted"] == "${{ steps.range.outputs.trusted }}"
    assert job["outputs"]["head"] == "${{ steps.range.outputs.head }}"
    steps = job["steps"]
    ids = [s.get("id") for s in steps]
    assert ids.index("range") < ids.index("scope")
    for step in steps[: ids.index("range") + 1]:
        script = step.get("run", "")
        for project in ("uv ", "python", "scripts/", "make "):
            assert project not in script, (step.get("name"), project)
    assert steps[0].get("uses", "").startswith("actions/checkout")
    scope = steps[ids.index("scope")]
    assert scope["env"] == {
        "EVENT_NAME": "${{ github.event_name }}",
        "BASE": "${{ steps.range.outputs.base }}",
        "HEAD": "${{ steps.range.outputs.head }}",
    }
    assert "base=" not in scope["run"]
    assert "head=" not in scope["run"]
    assert "${{" not in scope["run"]


def test_the_scope_and_verdict_jobs_run_the_bases_copy_under_no_uv_configuration_of_the_head():
    """The workspace's own uv.toml or [tool.uv] could name an index or a Python mirror that serves
    code, and its .python-version could pick the interpreter: neither may, whichever tree it is."""
    for job_id in ("bed-scope", "bed"):
        env = CI_JOBS[job_id]["env"]
        assert env["UV_NO_CONFIG"] == "1", job_id
        assert env["UV_PYTHON"] == "3.10", job_id


def _first_index(steps, wanted):
    return next(i for i, step in enumerate(steps) if wanted(step))


def test_the_base_is_checked_out_before_uv_is_set_up_in_both_jobs():
    """uv runs a .venv/bin/python it finds in the working directory or above it: the workspace
    of a job that judges is the base, from before uv is set up, and never the head's tree."""
    for job_id in ("bed-scope", "bed"):
        steps = CI_JOBS[job_id]["steps"]
        checkout = _first_index(steps, lambda s: s.get("uses", "").startswith("actions/checkout"))
        setup = _first_index(steps, lambda s: s.get("uses", "").startswith("astral-sh/setup-uv"))
        assert checkout < setup, job_id
        ref = steps[checkout]["with"]["ref"]
        assert "needs.budget-scope.outputs.trusted" in ref, job_id
        assert "github.sha" not in ref, job_id
        assert "pull_request.head" not in ref, job_id
    scope_steps = CI_JOBS["bed-scope"]["steps"]
    assert scope_steps[0]["with"]["ref"] == "${{ needs.budget-scope.outputs.trusted }}"
    ids = [s.get("id") for s in scope_steps]
    assert ids.index("workspace") < _first_index(
        scope_steps, lambda s: s.get("uses", "").startswith("astral-sh/setup-uv")
    )


def test_both_jobs_make_and_check_their_workspace_with_the_same_steps():
    """The trusted commit is the workspace of both and is checked alike: one step each, shared."""
    steps = {job_id: CI_JOBS[job_id]["steps"] for job_id in ("bed-scope", "bed")}
    shared = [step for step in steps["bed"] if step in steps["bed-scope"]]
    kinds = [s.get("id") or s.get("uses", "").split("@")[0] or s["run"] for s in shared]
    assert kinds == [
        *("actions/checkout", "workspace", "evidence", "astral-sh/setup-uv"),
        "uv python install 3.10",
    ]
    assert len(steps["bed"]) == len(shared) + 2, "the results first, and the verdict last"
    assert not any("if" in step for step in steps["bed"])
    assert CI_JOBS["bed"]["env"] == CI_JOBS["bed-scope"]["env"]


# --- the lane that builds the coverage products ----------------------------------------------

PRODUCTS_IF = "matrix.record.products != ''"


def _product_steps() -> "list[dict[str, Any]]":
    return [s for s in GUESTS_STEPS if s.get("if", "") == PRODUCTS_IF]


def test_the_workspaces_are_fetched_or_made_by_the_script_for_the_group_of_the_lanes_record():
    [step] = _product_steps()
    assert step["env"] == {
        "PRODUCT_GROUP": "${{ matrix.record.products }}",
        "GH_TOKEN": "${{ github.token }}",
    }
    command = 'python -m scripts.bed.ready_images workspaces "$PRODUCT_GROUP"'
    assert step["run"] == f"uv run --no-sync {command}", "the token is there: nothing is installed"
    assert "/home/" not in step["run"], "the table's install root, never a path here"
    assert "make" not in step["name"].lower().split()
    holding = [s["name"] for s in GUESTS_STEPS if "GH_TOKEN" in s.get("env", {})]
    assert holding == [step["name"], "Bring the bed up"], "the token is these steps' alone"
    assert "GH_TOKEN" not in str(GUESTS_JOB["env"]), "and never the lane's"
    for name in ("The home of the Zephyr workspaces", "The packages the Zephyr builds need"):
        assert name not in [s.get("name") for s in GUESTS_STEPS], "the script does both"


def test_the_guests_jobs_limit_covers_every_other_lane_and_leaves_ten_minutes():
    """Every step's limit of a lane, added up, and the 8 minutes of fetching."""
    products = _product_steps()[0]["timeout-minutes"]
    assert products * 60 >= 30 * 60 + ready_images.WORKSPACES_LIMIT_S
    for record in _ALL_GUESTS_RECORDS:
        if record in _KERNEL_RECORDS:
            continue
        limits = _limits_of(record)
        assert limits.pop("Keep the results") == 360, "GitHub's own: it has no limit here"
        assert limits["Bring the bed up"] * 60 == 30 * 60 + ready_images.IMAGES_LIMIT_S
        assert limits["Run the lane"] == _step("Run the lane")["timeout-minutes"]
        whole = minutes_for(GUESTS_JOB["timeout-minutes"], record)
        assert whole == (190 if record["products"] else 153), record["lane"]
        assert sum(limits.values()) + 10 <= whole, record["lane"]
