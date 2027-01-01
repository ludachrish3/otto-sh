"""Pins for ``LOCAL_LANES``: a green local run of a hosted lane, on the exact tree, is evidence.

The lanes run through the real ``gate_tip.run`` in a scratch repository, with a fake runner and a
fake ``gh`` that keeps the statuses it is given and lists them back the way GitHub does, so the
gate and ``local_gate_status.bed_evidence`` are driven together. The Makefile's spelling is read
through ``make -n``.
"""

import dataclasses
import json
import os
import re
import shlex
import shutil
import subprocess

import pytest

import scripts.gate_tip as gt
import scripts.local_gate_status as lgs
from scripts import gate_scope as gs
from scripts.gate_stamp_common import tree_hash
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts.test_gate_tip import (  # noqa: F401  (the autouse lease double)
    FakeRunner,
    _default_lease,
    _options,
    _oracle,
    _repo,
    _stamp,
)

pytestmark = pytest.mark.interpreter_agnostic

UNIX = "make coverage-bed-unix"
WHOLE = "make coverage-bed"
SIBLING = "make coverage-bed-modules"
TUNNEL = gs.STABILITY_TUNNEL
GOAL = "coverage-bed-unix"
EARLY = "2026-12-27T08:00:00+00:00"
EARLY_Z = "2026-12-27T08:00:00Z"
LATE = "2026-12-27T09:00:00+00:00"


class StatusGh:
    """A ``gh`` that keeps the statuses posted to it and lists them back, newest post first."""

    def __init__(self) -> None:
        self.calls: "list[list[str]]" = []
        self.rows: "list[dict]" = []

    def __call__(self, args):
        self.calls.append(list(args))
        if "POST" in args:
            fields = dict(a.split("=", 1) for a in args if re.match(r"^(state|context|desc)", a))
            self.rows.append({**fields, "id": len(self.rows) + 1})
        return lgs.GhResult(0, "{}", "")

    def api(self, endpoint, jq=None, *, paginate=False):
        return "\n".join(json.dumps(r) for r in reversed(self.rows))

    def posted(self, key: str) -> "list[dict]":
        return [r for r in self.rows if r["context"] == lgs.lane_context(key)]

    def evidence(self, tree: str, *keys: str) -> "dict[str, str]":
        return lgs.bed_evidence("o/r", "f" * 40, tree, list(keys), api=self.api)


@pytest.fixture
def hosted(monkeypatch):
    """The table hosts the unix coverage lane, and the plan of the tip names it."""
    monkeypatch.setattr(gs, "HOSTED_LANES", {UNIX: GOAL})


@pytest.fixture
def two_hosted(monkeypatch):
    """Two parts of ``make coverage-bed`` are hosted; its guests part is the plan's own business."""
    monkeypatch.setattr(gs, "HOSTED_LANES", {UNIX: GOAL, SIBLING: "coverage-bed-modules"})


@pytest.fixture
def clock(monkeypatch):
    """Let a test say when the next stamp or red marker is written."""
    now = {"at": EARLY}
    monkeypatch.setattr(gt, "utc_now", lambda: now["at"])
    return now


def _plan(monkeypatch, repo, named):
    _oracle(monkeypatch, repo, [])
    plan = dataclasses.replace(gt._plan(None), hosted=list(named))
    monkeypatch.setattr(gt, "_plan", lambda _opts: plan)
    return plan


def _go(monkeypatch, repo, local, *, statuses=None, named=(UNIX,), gh=None):
    _plan(monkeypatch, repo, named)
    runner, gh = FakeRunner(statuses=statuses), gh or StatusGh()
    opts = _options(repo, runner, gh=gh, local_lanes=list(local))
    return gt.run(opts), opts.out.getvalue(), runner, gh


def _post(monkeypatch, repo, plan_named, gh):
    """Post the results the store holds for the plan's hosted lanes: the one path of both gates."""
    plan = _plan(monkeypatch, repo, plan_named)
    monkeypatch.setattr(gt, "remote_slug", lambda *_: "o/r")
    return gt._publish_hosted(_options(repo, FakeRunner(), gh=gh), plan)


class RefusingGh(StatusGh):
    """A ``gh`` that refuses to post a failure (HTTP 502) and takes everything else."""

    def __call__(self, args):
        if "POST" in args and "state=failure" in args:
            self.calls.append(list(args))
            return lgs.GhResult(1, "", "HTTP 502")
        return super().__call__(args)


def test_a_hosted_key_runs_stamps_and_posts_its_own_status(tmp_path, monkeypatch, hosted, clock):
    repo = _repo(tmp_path)
    status, said, runner, gh = _go(monkeypatch, repo, [UNIX])
    assert status == 0, said
    assert runner.keys == [UNIX]
    tree = tree_hash(repo)
    found = gt.lane_result(gt.stamps_root(repo, gt.STORE), tree, UNIX)
    assert found == gt.LaneResult("success", "2026-12-27T08:00:00Z")
    [row] = gh.posted(UNIX)
    assert row["state"] == "success"
    assert row["description"] == f"v1 tree={tree} lane={lgs.lane_digest([UNIX])} at={found.at}"
    assert row["context"].startswith("bed-local/")
    assert gh.evidence(tree, UNIX) == {UNIX: "success"}


def test_nothing_runs_without_the_option_and_nothing_is_posted_without_a_result(
    tmp_path, monkeypatch, hosted
):
    repo = _repo(tmp_path)
    status, _, runner, gh = _go(monkeypatch, repo, [])
    assert status == 0
    assert runner.keys == []
    assert gh.posted(UNIX) == []


def test_without_local_lanes_the_stores_current_result_is_still_posted(
    tmp_path, monkeypatch, hosted, clock
):
    """A red whose post failed once, and an older green that GitHub still shows."""
    repo = _repo(tmp_path)
    tree, root = tree_hash(repo), gt.stamps_root(repo, gt.STORE)
    gh = StatusGh()
    lgs.post_lane_status(
        "o/r", "f" * 40, tree, UNIX, state="success", at="2026-12-27T08:00:00Z", gh=gh
    )
    clock["at"] = LATE
    gt.write_red(root, tree=tree, key=UNIX, checkout=str(repo))
    status, _said, runner, _ = _go(monkeypatch, repo, [], gh=gh)
    assert status == 1, "a red hosted lane is exit 1 whatever GitHub did with it"
    assert runner.keys == []
    assert gh.evidence(tree, UNIX) == {UNIX: "failure"}


@pytest.mark.parametrize("value", ["make nothing", "make coverage-bed-modules", gs.STABILITY_UNIX])
def test_a_value_that_is_no_hosted_lane_is_refused_before_any_lane_runs(
    tmp_path, monkeypatch, hosted, value
):
    repo = _repo(tmp_path)
    status, said, runner, gh = _go(monkeypatch, repo, [f"{UNIX};{value}"])
    assert status == 2
    assert "not a hosted lane" in said
    assert runner.keys == []
    assert gh.calls == []


def test_a_suspended_lane_is_no_hosted_lane(tmp_path, monkeypatch, hosted):
    monkeypatch.setattr(gs, "SUSPENDED_LANES", {UNIX: "why"})
    repo = _repo(tmp_path)
    status, said, runner, _ = _go(monkeypatch, repo, [UNIX])
    assert status == 2
    assert "not a hosted lane" in said
    assert runner.keys == []


def test_blanks_around_a_key_and_a_trailing_separator_are_ignored(hosted):
    assert gt.local_lane_keys([f" {UNIX} ; ;"]) == [UNIX]
    assert gt.local_lane_keys([f"{UNIX}", f"{UNIX};{UNIX}"]) == [UNIX]


def test_a_whole_lane_is_shorthand_for_its_hosted_parts_each_run_and_posted_on_its_own(
    tmp_path, monkeypatch, two_hosted, clock
):
    assert gt.local_lane_keys([WHOLE]) == [UNIX, SIBLING], "its guests part is the plan's business"
    repo = _repo(tmp_path)
    status, said, runner, gh = _go(monkeypatch, repo, [WHOLE], named=(UNIX, SIBLING))
    assert status == 0, said
    assert runner.keys == [UNIX, SIBLING], "the parts run, never the whole line"
    tree = tree_hash(repo)
    assert gh.evidence(tree, UNIX, SIBLING) == {UNIX: "success", SIBLING: "success"}
    assert gh.posted(WHOLE) == []


def test_a_whole_conformance_lane_is_shorthand_for_its_hosted_parts_too(
    tmp_path, monkeypatch, clock
):
    """Each part keeps its own, stricter checks: there is no whole-lane run to stand in."""
    conf_part = "make conformance-bed-unix"
    monkeypatch.setattr(gs, "HOSTED_LANES", {conf_part: "conformance-bed-unix"})
    assert gt.local_lane_keys(["make conformance-bed"]) == [conf_part]
    repo = _repo(tmp_path)
    status, said, runner, _ = _go(monkeypatch, repo, ["make conformance-bed"], named=(conf_part,))
    assert status == 0, said
    assert runner.keys == [conf_part]


def test_a_whole_conformance_lane_with_every_part_hosted_is_both_halves(monkeypatch):
    """Not their judge: it reads what the other jobs of a GitHub run kept."""
    unix, guests, judge = gs.LANE_PARTS["make conformance-bed"]
    monkeypatch.setattr(gs, "HOSTED_LANES", dict.fromkeys((unix, guests, judge), "a-job"))
    assert gt.local_lane_keys(["make conformance-bed"]) == [unix, guests]


def test_a_whole_lane_with_no_hosted_part_is_refused(monkeypatch, hosted):
    with pytest.raises(gt.GateError, match="not a hosted lane: make conformance-bed"):
        gt.local_lane_keys(["make conformance-bed"])


def test_the_tunnel_key_keeps_its_count_and_cycles_and_two_keys_run_in_the_plans_order(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(gs, "HOSTED_LANES", {UNIX: GOAL, TUNNEL: "stability-tunnel"})
    assert TUNNEL.endswith("COUNT=1 CYCLES=2")
    repo = _repo(tmp_path)
    status, said, runner, _ = _go(monkeypatch, repo, [f"{TUNNEL};{UNIX}"], named=(UNIX, TUNNEL))
    assert status == 0, said
    assert runner.keys == [UNIX, TUNNEL], "plan order, whatever the order given"


def test_a_promoted_stamp_is_not_evidence_and_the_lane_runs(tmp_path, monkeypatch, hosted):
    repo = _repo(tmp_path)
    _stamp(repo, UNIX, promoted_from="d" * 40)
    root = gt.stamps_root(repo, gt.STORE)
    assert gt.lane_result(root, tree_hash(repo), UNIX) is None
    status, said, runner, _ = _go(monkeypatch, repo, [UNIX])
    assert status == 0, said
    assert runner.keys == [UNIX]


def test_a_real_stamp_on_the_exact_tree_is_not_run_again_but_is_posted_and_counted(
    tmp_path, monkeypatch, hosted
):
    repo = _repo(tmp_path)
    _stamp(repo, UNIX)
    status, said, runner, gh = _go(monkeypatch, repo, [UNIX])
    assert status == 0, said
    assert runner.keys == []
    assert len(gh.posted(UNIX)) == 1
    assert "1 already stamped" in said


def test_a_red_local_lane_is_exit_one_and_posts_failure_but_local_gate_still_goes_out(
    tmp_path, monkeypatch, hosted
):
    repo = _repo(tmp_path)
    status, said, _runner, gh = _go(monkeypatch, repo, [UNIX], statuses={UNIX: 1})
    assert status == 1, said
    [row] = gh.posted(UNIX)
    assert row["state"] == "failure"
    gate = [r for r in gh.rows if r["context"] == "local-gate"]
    assert [r["state"] for r in gate] == ["success"], "the plan's own lanes alone decide"
    assert "local-gate does not depend on it" in said
    assert gh.evidence(tree_hash(repo), UNIX) == {UNIX: "failure"}


def test_the_local_lanes_are_not_run_and_say_so_when_a_lane_of_the_plan_is_red(
    tmp_path, monkeypatch, hosted
):
    repo = _repo(tmp_path)
    _oracle(monkeypatch, repo, [gs.STABILITY_UNIX])
    plan = dataclasses.replace(gt._plan(None), hosted=[UNIX])
    monkeypatch.setattr(gt, "_plan", lambda _opts: plan)
    runner = FakeRunner(statuses={gs.STABILITY_UNIX: 1})
    opts = _options(repo, runner, gh=StatusGh(), local_lanes=[UNIX])
    assert gt.run(opts) == 1
    assert UNIX not in runner.keys
    assert "the local lanes were not run" in opts.out.getvalue()


def test_a_success_then_a_later_failure_on_the_same_tree_reads_failure(
    tmp_path, monkeypatch, hosted, clock
):
    repo = _repo(tmp_path)
    root, tree = gt.stamps_root(repo, gt.STORE), tree_hash(repo)
    _stamp(repo, UNIX)
    assert gt.lane_result(root, tree, UNIX).state == "success"
    clock["at"] = LATE
    gt.write_red(root, tree=tree, key=UNIX, checkout=str(repo))
    assert gt.lane_result(root, tree, UNIX) == gt.LaneResult("failure", "2026-12-27T09:00:00Z")


def test_a_lane_the_plan_does_not_name_is_said_and_not_run(tmp_path, monkeypatch, hosted):
    repo = _repo(tmp_path)
    status, said, runner, _ = _go(monkeypatch, repo, [UNIX], named=())
    assert status == 0, said
    assert runner.keys == []
    assert "not named by this plan" in said


def test_a_written_at_that_is_no_time_is_no_result_and_no_traceback(
    tmp_path, monkeypatch, hosted, clock
):
    repo = _repo(tmp_path)
    clock["at"] = "not a time"
    _stamp(repo, UNIX)
    root = gt.stamps_root(repo, gt.STORE)
    assert gt.lane_result(root, tree_hash(repo), UNIX) is None
    status, said, runner, _ = _go(monkeypatch, repo, [UNIX])
    assert status == 0, said
    assert runner.keys == [UNIX], "no result: the lane runs"


# ---- the one publishing path, and a red that could not be posted


def test_gate_status_posts_the_stores_result_from_an_empty_list_of_statuses(
    tmp_path, monkeypatch, hosted, clock
):
    repo = _repo(tmp_path)
    tree, root = tree_hash(repo), gt.stamps_root(repo, gt.STORE)
    _stamp(repo, UNIX)
    clock["at"] = LATE
    gt.write_red(root, tree=tree, key=UNIX, checkout=str(repo))
    _plan(monkeypatch, repo, (UNIX,))
    monkeypatch.setattr(gt, "admit_pr_run", lambda slug, sha, gh: 0)
    gh = StatusGh()
    assert gt.status_command(_options(repo, FakeRunner(), gh=gh)) == 1, "the red lane"
    assert [r["context"] for r in gh.rows] == [lgs.lane_context(UNIX), "local-gate"]
    assert gh.evidence(tree, UNIX) == {UNIX: "failure"}


def _red_on_a_tree_with_an_older_green(repo, clock, gh):
    tree, root = tree_hash(repo), gt.stamps_root(repo, gt.STORE)
    lgs.post_lane_status("o/r", "f" * 40, tree, UNIX, state="success", at=EARLY_Z, gh=gh)
    clock["at"] = LATE
    gt.write_red(root, tree=tree, key=UNIX, checkout=str(repo))
    return tree


def test_a_red_hosted_lane_is_said_per_lane_and_exits_non_zero_whether_or_not_github_got_it(
    tmp_path, monkeypatch, hosted, clock
):
    """One rule for both commands: red here, whether GitHub has it, and the `bed` that is green."""
    repo = _repo(tmp_path)
    accepted, refused = StatusGh(), RefusingGh()
    tree = _red_on_a_tree_with_an_older_green(repo, clock, accepted)
    status, said, _, _ = _go(monkeypatch, repo, [], gh=accepted)
    assert status == 1, said
    assert f"{UNIX} is RED here; GitHub has it" in said
    assert "already green stays green until its job is re-run" in said
    assert "gh run rerun --job" in said
    assert accepted.evidence(tree, UNIX) == {UNIX: "failure"}
    status, said, _, _ = _go(monkeypatch, repo, [], gh=refused)
    assert status == 1, said
    assert f"{UNIX} is RED here; GitHub does not" in said
    for gh in (accepted, refused):
        _plan(monkeypatch, repo, (UNIX,))
        monkeypatch.setattr(gt, "admit_pr_run", lambda slug, sha, gh: 0)
        assert gt.status_command(_options(repo, FakeRunner(), gh=gh)) == 1


def test_gate_status_resolves_local_lanes_as_gate_tip_does(tmp_path, monkeypatch, hosted, clock):
    """A lane the local plan omits but the caller names is published, and a bad value refused."""
    repo = _repo(tmp_path)
    gh = StatusGh()
    tree = _red_on_a_tree_with_an_older_green(repo, clock, gh)
    _plan(monkeypatch, repo, ())
    monkeypatch.setattr(gt, "admit_pr_run", lambda slug, sha, gh: 0)
    fresh = StatusGh()
    assert gt.status_command(_options(repo, FakeRunner(), gh=fresh, local_lanes=[UNIX])) == 1
    assert [r["context"] for r in fresh.rows] == [lgs.lane_context(UNIX), "local-gate"]
    assert fresh.evidence(tree, UNIX) == {UNIX: "failure"}
    bad = _options(repo, FakeRunner(), gh=StatusGh(), local_lanes=["make nothing"])
    assert gt.status_command(bad) == 2


def test_a_remote_that_cannot_be_resolved_is_a_refused_post_with_the_same_message_and_exit(
    tmp_path, monkeypatch, hosted, clock
):
    def no_slug(repo, remote):
        raise gt.GateError("cannot read the remote url")

    monkeypatch.setattr(gt, "remote_slug", no_slug)
    repo = _repo(tmp_path)
    _red_on_a_tree_with_an_older_green(repo, clock, StatusGh())
    status, said, _, gh = _go(monkeypatch, repo, [])
    assert status == 1, said
    assert f"{UNIX} is RED here; GitHub does not (cannot read the remote url)" in said
    assert gh.rows == [] or all(r["context"] != lgs.lane_context(UNIX) for r in gh.rows)


def test_a_refused_green_is_only_said(tmp_path, monkeypatch, hosted):
    class NoGreen(StatusGh):
        def __call__(self, args):
            if "POST" in args and "state=success" in args and any("bed-local" in a for a in args):
                return lgs.GhResult(1, "", "HTTP 502")
            return super().__call__(args)

    repo = _repo(tmp_path)
    _stamp(repo, UNIX)
    status, said, _, _ = _go(monkeypatch, repo, [], gh=NoGreen())
    assert status == 0, said
    assert "bed-local not posted" in said


def test_the_store_is_read_and_posted_under_one_lock(tmp_path, monkeypatch, hosted, clock):
    repo = _repo(tmp_path)
    _stamp(repo, UNIX)
    held = []
    real = gt.store_lock

    class Spy:
        def __init__(self, *a, **k):
            self.inner = real(*a, **k)

        def __enter__(self):
            held.append("in")
            return self.inner.__enter__()

        def __exit__(self, *exc):
            held.append("out")
            return self.inner.__exit__(*exc)

    monkeypatch.setattr(gt, "store_lock", Spy)

    class Watching(StatusGh):
        def __call__(self, args):
            if "POST" in args:
                held.append("post")
            return super().__call__(args)

    _post(monkeypatch, repo, (UNIX,), Watching())
    assert held == ["in", "post", "out"]


def test_a_lane_never_sees_the_request_for_more_lanes():
    assert gt.lane_env({"LOCAL_LANES": UNIX, "KEEP": "1"}) == {"KEEP": "1"}


# ---- the Makefile's spelling

MAKE = shutil.which("make")


def _dry(
    *variables: str, env: "dict[str, str] | None" = None, target: str = "gate-tip"
) -> "list[str]":
    done = subprocess.run(
        [MAKE or "make", "-n", target, *variables],
        cwd=CHECKOUT_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert done.returncode == 0, done.stderr
    [line] = [ln for ln in done.stdout.splitlines() if "scripts/gate_tip.py" in ln]
    return shlex.split(line)


def _values(words: "list[str]", flag: str) -> "list[str]":
    return [words[i + 1] for i, w in enumerate(words) if w == flag]


needs_make = pytest.mark.skipif(MAKE is None, reason="make is not installed")


@needs_make
def test_the_makefile_passes_the_value_as_one_word_and_exempts_the_variable(monkeypatch):
    monkeypatch.setattr(gs, "HOSTED_LANES", {UNIX: GOAL, TUNNEL: "stability-tunnel"})
    value = f"{TUNNEL};{UNIX}"
    words = _dry(f"LOCAL_LANES={value}")
    assert _values(words, "--local-lane") == [value]
    assert "LOCAL_LANES" not in _values(words, "--overridden")
    assert gt.local_lane_keys([value]) == [TUNNEL, UNIX]


@needs_make
def test_a_value_with_a_quote_stays_one_word_the_shell_never_runs():
    value = "x'; touch /tmp/never-made; '"
    words = _dry(f"LOCAL_LANES={value}")
    assert _values(words, "--local-lane") == [value]


@needs_make
def test_any_other_command_line_variable_is_still_an_override():
    words = _dry(f"LOCAL_LANES={UNIX}", "FOO=1")
    assert "FOO" in _values(words, "--overridden")
    assert "--local-lane" not in _dry()


@needs_make
def test_an_exported_local_lanes_is_ignored_as_base_is():
    env = {**os.environ, "LOCAL_LANES": UNIX}
    assert "--local-lane" not in _dry(env=env)


@needs_make
def test_gate_status_forwards_local_lanes_as_one_word_too():
    value = f"{UNIX};x'; touch /tmp/never-made; '"
    words = _dry(f"LOCAL_LANES={value}", target="gate-status")
    assert _values(words, "--local-lane") == [value]
    assert "--local-lane" not in _dry(target="gate-status")
    assert "--local-lane" not in _dry(target="gate-status", env={**os.environ, "LOCAL_LANES": UNIX})


@pytest.mark.parametrize(
    ("created", "warned"),
    [
        ("2026-12-27T07:59:59Z", True),
        ("2026-12-27T08:00:00Z", False),
        ("2026-12-27T09:00:00Z", False),
    ],
)
def test_a_success_the_clock_of_this_machine_ran_ahead_of_is_said_not_to_count(created, warned):
    def gh(args):
        return lgs.GhResult(0, json.dumps({"created_at": created}), "")

    done = lgs.post_lane_status("o/r", "f" * 40, "t" * 40, UNIX, state="success", at=EARLY_Z, gh=gh)
    assert done.ok
    assert bool(done.warning) is warned
    assert not warned or "clock is ahead" in done.warning


def test_a_failure_or_an_unreadable_response_gives_no_clock_warning():
    def odd(args):
        return lgs.GhResult(0, "not json", "")

    def early(args):
        return lgs.GhResult(0, json.dumps({"created_at": "2020-01-01T00:00:00Z"}), "")

    args = ("o/r", "f" * 40, "t" * 40, UNIX)
    assert not lgs.post_lane_status(*args, state="success", at=EARLY_Z, gh=odd).warning
    assert not lgs.post_lane_status(*args, state="failure", at=EARLY_Z, gh=early).warning
