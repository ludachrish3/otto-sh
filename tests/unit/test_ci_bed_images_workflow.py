"""The workflow that publishes the bed's ready-made parts (``.github/workflows/bed-images.yml``).

Only a run of this project on ``refs/heads/main`` may push to the package and sign, whatever
started it; the permissions that can write are on the one job that publishes and nowhere else; the
jobs are the parts ``scripts/bed/ready_images.py`` names; the digest that is signed is the one the
command wrote; and nothing is taken from a cache or an artifact, so that a part is made from the
checkout of ``main`` alone.
"""

import re
from typing import Any

import pytest
import yaml

from scripts.bed import ready_images
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

PATH = CHECKOUT_ROOT / ".github" / "workflows" / "bed-images.yml"
WORKFLOW: "dict[str, Any]" = yaml.safe_load(PATH.read_text(encoding="utf-8"))
JOB = WORKFLOW["jobs"]["publish"]
STEPS = JOB["steps"]
ONLY_MAIN = "github.repository == 'ludachrish3/otto-sh' && github.ref == 'refs/heads/main'"


def _step(name_part: str) -> "dict[str, Any]":
    [found] = [step for step in STEPS if name_part in step.get("name", "")]
    return found


def test_it_runs_on_a_push_to_main_every_night_and_by_hand_with_no_input():
    triggers = WORKFLOW[True]
    assert set(triggers) == {"push", "schedule", "workflow_dispatch"}
    assert triggers["push"] == {"branches": ["main"]}
    assert triggers["schedule"] == [{"cron": "30 4 * * *"}]
    assert not triggers["workflow_dispatch"], "a manual run takes no input"


def test_the_night_run_is_clear_of_the_cache_prune_and_the_nightly_run():
    others = []
    for name in ("actions-cache-prune.yml", "nightly.yml"):
        other = yaml.safe_load((PATH.parent / name).read_text(encoding="utf-8"))
        others += [item["cron"] for item in other[True]["schedule"]]
    assert "30 4 * * *" not in others
    assert {cron.split()[:2][1] for cron in others} <= {"5", "6"}


def test_nothing_may_write_except_the_one_job_that_publishes():
    assert WORKFLOW["permissions"] == {}
    assert list(WORKFLOW["jobs"]) == ["publish"]
    assert JOB["permissions"] == {
        "contents": "read",
        "packages": "write",
        "id-token": "write",
        "attestations": "write",
    }


def test_the_job_runs_only_for_this_project_on_main_and_so_does_the_signature():
    assert JOB["if"] == "${{ " + ONLY_MAIN + " }}"
    assert ONLY_MAIN in _step("Sign")["if"]


def test_a_job_for_each_part_that_the_package_has_and_no_other_run_stops_the_rest():
    assert JOB["strategy"]["fail-fast"] is False
    assert JOB["strategy"]["matrix"] == {"part": ready_images.parts()}
    assert JOB["runs-on"] == "ubuntu-24.04"
    assert JOB["timeout-minutes"] == 60


def test_the_signature_is_of_the_digest_the_command_wrote_and_only_when_it_wrote_one():
    publish, sign = _step("Make the part"), _step("Sign")
    assert publish["id"] == "publish"
    assert re.fullmatch(r"actions/attest@v\d+(\.\d+)*", sign["uses"]), "a release, never a branch"
    assert sign["with"] == {
        "subject-name": f"ghcr.io/{ready_images.PACKAGE}",
        "subject-digest": "${{ steps.publish.outputs.digest }}",
    }
    assert "push-to-registry" not in sign["with"]
    assert "steps.publish.outputs.digest != ''" in sign["if"]
    assert STEPS.index(sign) == STEPS.index(publish) + 1, "the next step"


def test_the_dependencies_are_installed_before_the_token_and_the_command_installs_nothing():
    install, publish = _step("Install the dependencies"), _step("Make the part")
    words = install["run"].split()
    assert words[0] == "env"
    assert words[-2:] == ["uv", "sync"]
    assert words[1:-2:2] == ["-u"] * len(words[2:-2:2])
    held = set(ready_images.CREDENTIALS) - {"GH_TOKEN"}
    assert set(words[2:-2:2]) == held, "a package's build script gets nothing of the job's"
    assert "env" not in install
    assert STEPS.index(install) < STEPS.index(publish)
    assert publish["run"] == 'uv run --no-sync python -m scripts.bed.ready_images publish "$PART"'
    assert publish["env"]["PART"] == "${{ matrix.part }}"
    assert publish["env"]["GH_TOKEN"] == "${{ github.token }}"


def test_the_token_is_in_the_environment_of_that_step_alone():
    holders = [step["name"] for step in STEPS if "GH_TOKEN" in step.get("env", {})]
    assert holders == [_step("Make the part")["name"]]
    assert "env" not in JOB or "GH_TOKEN" not in JOB["env"]
    assert "GH_TOKEN" not in WORKFLOW.get("env", {})


def test_runs_never_overlap_and_a_waiting_run_is_not_cancelled():
    assert WORKFLOW["concurrency"] == {"group": "bed-images", "cancel-in-progress": False}


def test_the_checkout_keeps_no_credentials():
    [checkout] = [step for step in STEPS if step.get("uses", "").startswith("actions/checkout@")]
    assert checkout["with"] == {"persist-credentials": False}, "no ref, no repository, no token"


def test_no_step_reads_or_writes_a_cache_or_an_artifact():
    text = PATH.read_text(encoding="utf-8")
    for word in ("actions/cache", "download-artifact", "upload-artifact"):
        assert word not in text, word
    [setup] = [step for step in STEPS if "setup-uv" in step.get("uses", "")]
    assert setup["with"]["enable-cache"] is False
    assert setup["with"]["save-cache"] == "${{ github.ref == 'refs/heads/main' }}"


def test_the_python_is_the_one_the_lanes_and_the_keys_are_made_with():
    assert JOB["env"]["UV_PYTHON"] == "3.10"
    assert "uv python install 3.10" in _step("Python 3.10")["run"]
