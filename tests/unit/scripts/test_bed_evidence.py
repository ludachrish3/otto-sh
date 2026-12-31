"""Pins for ``local_gate_status.bed_evidence``: what a local run of a lane says on a commit."""

import json

import pytest

import scripts.local_gate_status as lgs
from scripts.gate_stamp_common import GateError

pytestmark = pytest.mark.interpreter_agnostic

SHA = "a" * 40
TREE = "b" * 40
OTHER_TREE = "c" * 40
PART = "make coverage-bed-unix"
SIBLING = "make coverage-bed-modules"
WHOLE = "make coverage-bed"


def _at(second: int) -> str:
    return f"2026-12-27T10:00:{second:02d}Z"


def _row(key, state="success", *, ran, posted=None, tree=TREE, digest_of=None, tail=None, id_=1):
    """A status of *key*: the run ended at second *ran*, the post was made at second *posted*."""
    at = f" at={_at(ran)}" if tail is None else tail
    return {
        "context": lgs.lane_context(key),
        "state": state,
        "created_at": _at(ran if posted is None else posted),
        "id": id_,
        "description": f"v1 tree={tree} lane={lgs.lane_digest([digest_of or key])}{at}",
    }


def _api(rows, calls=None):
    def api(endpoint, jq=None, *, paginate=False):
        if calls is not None:
            calls.append((endpoint, jq, paginate))
        return "\n".join(json.dumps(r) for r in rows)

    return api


def _read(rows, keys=(PART,), tree=TREE):
    return lgs.bed_evidence("o/r", SHA, tree, list(keys), api=_api(rows))


def test_the_statuses_are_read_from_the_commit_across_every_page():
    calls = []
    lgs.bed_evidence("o/r", SHA, TREE, [PART], api=_api([], calls))
    [(endpoint, _, paginate)] = calls
    assert endpoint.startswith(f"repos/o/r/commits/{SHA}/statuses")
    assert paginate


def test_a_lane_with_no_status_has_no_evidence():
    assert _read([]) == {}


def test_a_green_status_of_the_lane_on_the_tree_is_success():
    assert _read([_row(PART, ran=1)]) == {PART: "success"}


def test_the_later_run_wins_whichever_state_it_has():
    assert _read([_row(PART, "success", ran=1), _row(PART, "failure", ran=2)]) == {PART: "failure"}
    assert _read([_row(PART, "failure", ran=1), _row(PART, "success", ran=2)]) == {PART: "success"}


def test_the_time_of_the_run_decides_never_the_time_of_the_post():
    """A green of an older run posted later must not hide a red that came after the run."""
    rows = [_row(PART, "failure", ran=9, posted=10), _row(PART, "success", ran=1, posted=30)]
    assert _read(rows) == {PART: "failure"}
    rows = [_row(PART, "success", ran=9, posted=10), _row(PART, "failure", ran=1, posted=30)]
    assert _read(rows) == {PART: "success"}


def test_at_the_same_second_a_failure_wins_whichever_was_posted_last():
    assert _read([_row(PART, "failure", ran=5), _row(PART, "success", ran=5, id_=2)]) == {
        PART: "failure"
    }
    assert _read([_row(PART, "success", ran=5), _row(PART, "failure", ran=5, id_=2)]) == {
        PART: "failure"
    }


def test_only_the_lanes_own_statuses_count_never_a_whole_lanes():
    """Evidence is per lane key, exactly: a whole lane's result stands in for no part."""
    for state in ("success", "failure"):
        assert _read([_row(WHOLE, state, ran=1)]) == {}
        assert _read([_row(PART, state, ran=1)], [WHOLE]) == {}
    rows = [_row(WHOLE, "success", ran=9), _row(PART, "failure", ran=1)]
    assert _read(rows) == {PART: "failure"}


def test_a_success_with_no_readable_time_is_no_evidence_but_a_failure_stays_one():
    for tail in ("", " at=", " at=yesterday", " at=2026-12-27 10:00:01"):
        assert _read([_row(PART, "success", ran=1, tail=tail)]) == {}, tail
        assert _read([_row(PART, "failure", ran=1, tail=tail)]) == {PART: "failure"}, tail


def test_a_failure_with_no_readable_time_outranks_a_dated_success():
    rows = [_row(PART, "success", ran=50), _row(PART, "failure", ran=1, tail="")]
    assert _read(rows) == {PART: "failure"}


def test_another_tree_another_digest_and_an_unparsable_description_count_as_none():
    assert _read([_row(PART, tree=OTHER_TREE, ran=1)]) == {}
    assert _read([_row(PART, ran=1, digest_of=SIBLING)]) == {}
    broken = _row(PART, ran=1)
    broken["description"] = "v1 tree=nope lane=x"
    assert _read([broken]) == {}
    broken["description"] = ""
    assert _read([broken]) == {}
    assert _read([_row(PART, "pending", ran=1)]) == {}


def test_a_status_of_another_context_is_not_evidence():
    row = _row(PART, ran=1)
    row["context"] = "local-gate"
    assert _read([row]) == {}


def test_an_unreadable_answer_raises_and_is_never_no_evidence():
    def refused(endpoint, jq=None, *, paginate=False):
        raise OSError("HTTP 502")

    with pytest.raises(GateError, match="could not be read"):
        lgs.bed_evidence("o/r", SHA, TREE, [PART], api=refused)

    def not_json(endpoint, jq=None, *, paginate=False):
        return "<html>"

    with pytest.raises(GateError):
        lgs.bed_evidence("o/r", SHA, TREE, [PART], api=not_json)

    def not_objects(endpoint, jq=None, *, paginate=False):
        return "[1]\n"

    with pytest.raises(GateError):
        lgs.bed_evidence("o/r", SHA, TREE, [PART], api=not_objects)


def test_the_lane_time_is_utc_whole_seconds():
    assert lgs.lane_time("2026-12-27T10:00:09+00:00") == "2026-12-27T10:00:09Z"
    assert lgs.lane_time("2026-12-27T12:00:09+02:00") == "2026-12-27T10:00:09Z"
    assert lgs.lane_description(TREE, PART, _at(9)) == (
        f"v1 tree={TREE} lane={lgs.lane_digest([PART])} at={_at(9)}"
    )


def test_the_paged_reader_is_the_one_the_jobs_use():
    rows = lgs.gh_rows(_api([{"a": 1}, {"a": 2}]), "e", ".[]")
    assert rows == [{"a": 1}, {"a": 2}]
    assert lgs.run_jobs(_api([{"id": 1}]), "o/r", "7") == [{"id": 1}]


def test_the_jobs_of_a_run_ask_for_the_latest_attempt_unless_every_attempt_is_asked() -> None:
    asked: "list[str]" = []

    def api(endpoint, jq=None, *, paginate=False):
        asked.append(endpoint)
        return ""

    lgs.run_jobs(api, "o/r", "7")
    lgs.run_jobs(api, "o/r", "7", attempts="all")
    assert asked == [
        "repos/o/r/actions/runs/7/jobs?filter=latest&per_page=100",
        "repos/o/r/actions/runs/7/jobs?filter=all&per_page=100",
    ]


def test_a_success_claiming_a_time_later_than_its_earliest_post_is_no_evidence():
    """A run cannot end after GitHub heard of it: the clock that wrote it is wrong."""
    ahead = _row(PART, "success", ran=59, posted=10)  # claims 10:00:59, posted at 10:00:10
    assert _read([ahead]) == {}
    failure = _row(PART, "failure", ran=30, posted=30)
    assert _read([ahead, failure]) == {PART: "failure"}
    honest = _row(PART, "success", ran=5, posted=10)
    assert _read([honest]) == {PART: "success"}


def test_posting_the_same_attestation_again_does_not_move_it():
    """One attestation is one (state, at); its time is its EARLIEST post. The first post comes
    before the claimed run time and the second after it: taken one by one the second would be
    valid, so only the earliest post rejects both."""
    first = _row(PART, "success", ran=50, posted=10)
    red = _row(PART, "failure", ran=30, posted=30)
    again = _row(PART, "success", ran=50, posted=55, id_=3)
    assert _read([first, red, again]) == {PART: "failure"}
    assert _read([again, red, first]) == {PART: "failure"}
    assert _read([red, again]) == {PART: "success"}, "alone, the late post would be taken"
    delayed = _row(PART, "success", ran=5, posted=50)  # a real run, posted late
    assert _read([delayed, red]) == {PART: "failure"}, "the later red still wins"
