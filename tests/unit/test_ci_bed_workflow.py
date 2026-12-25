"""The workflow that runs the Unix part of the lab bed on a runner (``.github/workflows/bed.yml``).

It reports and blocks nothing. These guards hold what that depends on: it is the one workflow
that runs a bed lane and only the three Unix ones, each in a job of its own with its own bed;
it waits for the local-gate status through the same step as ``ci.yml``; it holds no more than
read permissions and publishes nothing.
"""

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
_BED_LANE_WORDS = re.compile(r"coverage-bed|conformance-bed|stability-tunnel")


def _load(name: str) -> "dict[str, Any]":
    return yaml.safe_load((_WORKFLOWS / name).read_text(encoding="utf-8"))


BED = _load("bed.yml")
LANE_JOB = BED["jobs"]["lane"]
STEPS = LANE_JOB["steps"]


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
    text = (_WORKFLOWS / "bed.yml").read_text()
    for forbidden in ("packages", "write", "secrets.", "docker login", "docker push"):
        assert forbidden not in "\n".join(
            line for line in text.splitlines() if not line.lstrip().startswith("#")
        ), forbidden


def test_it_uses_only_the_actions_the_other_workflows_pin_the_same_way():
    uses = {s["uses"] for job in BED["jobs"].values() for s in job["steps"] if "uses" in s}
    assert uses == {
        "actions/checkout@v7.0.1",
        "astral-sh/setup-uv@v10.4.2",
        "actions/upload-artifact@v7",
        "./.github/actions/hostless-setup",
    }


def test_the_lanes_are_exactly_the_three_unix_ones_each_a_job_with_its_own_bed():
    strategy = LANE_JOB["strategy"]
    assert strategy["fail-fast"] is False
    assert strategy["matrix"]["lane"] == LANES
    assert LANE_JOB["needs"] == ["admission"]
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
    assert "if" not in LANE_JOB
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
        assert step["if"] == "always()", name
        assert names.index(name) > lane
    for name in ("Diagnostics, peak memory and disk", "Keep the results"):
        assert _step(name)["continue-on-error"] is True, name
    assert "reports/conformance-part-observations" in _step("Keep the results")["with"]["path"]
    assert "continue-on-error" not in _step("A lane that leaves the tree changed is red")


def test_a_changed_tree_is_red_by_gitignore_alone():
    dirty = _step("A lane that leaves the tree changed is red")["run"]
    assert "git status --porcelain" in dirty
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


def test_the_lane_job_names_no_lane_but_those_three():
    words = set(_BED_LANE_WORDS.findall((_WORKFLOWS / "bed.yml").read_text()))
    assert words <= {"coverage-bed", "conformance-bed", "stability-tunnel"}
    code = "\n".join(
        line
        for line in (_WORKFLOWS / "bed.yml").read_text().splitlines()
        if not line.lstrip().startswith("#")
    )
    named = set(re.findall(r"(?:coverage|conformance)-bed[-\w]*|stability-[\w]+", code))
    assert named == set(LANES)
