"""The release stage's directional gate: which matrix changes may auto-commit.

Every case INJECTS its own pair of matrices rather than reading the committed
artifact. A gate tested against the checkout's current (healthy) state would score
green no matter what it did.
"""

import json

import pytest

from scripts import check_matrix_downgrades
from scripts.check_matrix_downgrades import (
    ALLOWED,
    BLOCKING,
    REMOVED,
    classify,
    main,
    new_broken,
    split_rows,
    transitions,
)
from tests._fixtures.gitrepo import TmpGitRepo


def _matrix(cells):
    """A matrix carrying just enough shape for the classifier."""
    return {"cells": {s: {p: {"status": st} for p, st in row.items()} for s, row in cells.items()}}


def _write(tmp_path, name, cells):
    path = tmp_path / name
    path.write_text(json.dumps(_matrix(cells)), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("old", "new", "kind"),
    [
        # A new or changed claim that otto is broken.
        ("measured-ok", "measured-broken", BLOCKING),
        ("untested", "measured-broken", BLOCKING),
        ("not-observable", "measured-broken", BLOCKING),
        (None, "measured-broken", BLOCKING),
        # A measured-ok verdict lost, for any reason.
        ("measured-ok", "not-observable", BLOCKING),
        ("measured-ok", "untested", BLOCKING),
        # Improvements and new non-broken cells.
        ("measured-broken", "measured-ok", ALLOWED),
        ("untested", "measured-ok", ALLOWED),
        ("not-observable", "measured-ok", ALLOWED),
        (None, "measured-ok", ALLOWED),
        # No claim about the product either way.
        ("untested", "not-observable", ALLOWED),
        ("measured-broken", "measured-broken", ALLOWED),
        ("measured-ok", "measured-ok", ALLOWED),
        # A tree change, never a measurement.
        ("measured-ok", None, REMOVED),
    ],
)
def test_each_transition_is_classified(old, new, kind):
    assert classify(old, new) == kind


def test_a_downgrade_blocks_and_names_the_cell(tmp_path, capsys):
    base = _write(tmp_path, "base.json", {"timeout": {"gnu": "measured-ok"}})
    cand = _write(tmp_path, "cand.json", {"timeout": {"gnu": "measured-broken"}})
    assert main(["--baseline", str(base), "--candidate", str(cand)]) == 1
    captured = capsys.readouterr()
    assert "timeout" in captured.out
    assert "gnu" in captured.out
    assert "measured-ok -> measured-broken" in captured.out


def test_the_refusal_names_the_candidate_it_would_have_you_commit(tmp_path, capsys):
    """Two matrices share this gate; a refusal must point at the one just measured.

    The message used to hardcode ``schemas/support_matrix.json``, which would
    misdirect an operator refused by a kmodcov re-measure -- ``make
    release-kmodcov-matrix`` invokes this same script with ``--candidate
    schemas/kmodcov_matrix.json``.
    """
    base = _write(tmp_path, "base.json", {"timeout": {"gnu": "measured-ok"}})
    cand = _write(tmp_path, "kmodcov_matrix.json", {"timeout": {"gnu": "measured-broken"}})
    assert main(["--baseline", str(base), "--candidate", str(cand)]) == 1
    err = capsys.readouterr().err
    assert str(cand) in err
    assert "support_matrix.json" not in err


def test_an_improvement_is_allowed(tmp_path):
    base = _write(tmp_path, "base.json", {"timeout": {"gnu": "measured-broken"}})
    cand = _write(tmp_path, "cand.json", {"timeout": {"gnu": "measured-ok"}})
    assert main(["--baseline", str(base), "--candidate", str(cand)]) == 0


def test_one_downgrade_among_many_improvements_still_blocks(tmp_path):
    """The gate is not a majority vote."""
    base = _write(
        tmp_path,
        "base.json",
        {
            "timeout": {"gnu": "measured-broken", "zephyr-3.7": "measured-broken"},
            "exec": {"gnu": "measured-ok"},
        },
    )
    cand = _write(
        tmp_path,
        "cand.json",
        {
            "timeout": {"gnu": "measured-ok", "zephyr-3.7": "measured-ok"},
            "exec": {"gnu": "measured-broken"},
        },
    )
    assert main(["--baseline", str(base), "--candidate", str(cand)]) == 1


def test_an_identical_matrix_reports_no_transitions(tmp_path, capsys):
    cells = {"timeout": {"gnu": "measured-ok"}}
    base = _write(tmp_path, "base.json", cells)
    cand = _write(tmp_path, "cand.json", cells)
    assert main(["--baseline", str(base), "--candidate", str(cand)]) == 0
    assert "no cell changed status" in capsys.readouterr().out


def test_a_removed_cell_is_reported_but_does_not_block(tmp_path, capsys):
    base = _write(tmp_path, "base.json", {"timeout": {"gnu": "measured-ok", "old": "measured-ok"}})
    cand = _write(tmp_path, "cand.json", {"timeout": {"gnu": "measured-ok"}})
    assert main(["--baseline", str(base), "--candidate", str(cand)]) == 0
    assert "removed" in capsys.readouterr().out.lower()


def test_a_new_broken_cell_blocks_even_though_it_is_new(tmp_path):
    """A newly added host measured broken is still a claim that otto is broken."""
    base = _write(tmp_path, "base.json", {"timeout": {"gnu": "measured-ok"}})
    cand = _write(
        tmp_path, "cand.json", {"timeout": {"gnu": "measured-ok", "newhost": "measured-broken"}}
    )
    assert main(["--baseline", str(base), "--candidate", str(cand)]) == 1


def test_unreadable_input_exits_two_not_one(tmp_path):
    """A parse failure must never look like a clean gate, nor like a downgrade."""
    base = tmp_path / "base.json"
    base.write_text("{not json", encoding="utf-8")
    cand = _write(tmp_path, "cand.json", {"timeout": {"gnu": "measured-ok"}})
    assert main(["--baseline", str(base), "--candidate", str(cand)]) == 2


def test_a_missing_file_exits_two(tmp_path):
    base = _write(tmp_path, "base.json", {"timeout": {"gnu": "measured-ok"}})
    assert main(["--baseline", str(base), "--candidate", str(tmp_path / "absent.json")]) == 2


def test_transitions_lists_only_what_changed():
    base = _matrix({"a": {"p": "measured-ok", "q": "measured-ok"}})
    cand = _matrix({"a": {"p": "measured-ok", "q": "measured-broken"}})
    changed = transitions(base, cand)
    assert [(t.surface, t.profile, t.kind) for t in changed] == [("a", "q", BLOCKING)]


def test_the_gate_reads_the_committed_matrix_by_default(tmp_path):
    """--candidate defaults to the real artifact, so the Makefile need not name it.

    Compared against ITSELF, so this asserts the default resolves and parses --
    not that the checkout happens to be healthy. With no split: a row a split made
    stays owed what its old row held until a bed run measures it.
    """
    from scripts.check_matrix_downgrades import MATRIX_PATH

    assert MATRIX_PATH.exists(), "the committed matrix moved; the default is now wrong"
    unsplit = tmp_path / "changes.json"
    unsplit.write_text('{"splits": []}', encoding="utf-8")
    assert main(["--baseline", str(MATRIX_PATH), "--changes", str(unsplit)]) == 0


# --- a split row, and the baseline of a landing ---------------------------------------------

OK = "measured-ok"

_SPLITS = {"splits": [{"row": "typed", "into": ["typed", "typed-bel"]}]}


@pytest.mark.parametrize("own", [None, "untested"])
@pytest.mark.parametrize(
    ("was", "new", "kind"),
    [
        # A gap the old row had is not a new one, whichever new row carries it.
        ("measured-broken", "measured-broken", None),
        ("measured-ok", "measured-broken", BLOCKING),
        ("untested", "measured-broken", BLOCKING),
        ("not-observable", "measured-broken", BLOCKING),
        # What the old row was measured to do is measured in each new row, or blocks.
        ("measured-ok", "measured-ok", None),
        ("measured-ok", "untested", BLOCKING),
        ("measured-ok", "not-observable", BLOCKING),
        ("measured-broken", "measured-ok", ALLOWED),
    ],
)
def test_a_split_row_is_compared_with_the_row_it_came_from(own, was, new, kind):
    base = {"typed": {"gnu": was}} | ({"typed-bel": {"gnu": own}} if own else {})
    cand = {"typed": {"gnu": was}, "typed-bel": {"gnu": new}}
    found = transitions(_matrix(base), _matrix(cand), split_rows(_SPLITS))
    assert [(t.surface, t.kind) for t in found] == ([("typed-bel", kind)] if kind else [])
    broken = new_broken(_matrix(base), _matrix(cand), split_rows(_SPLITS))
    assert [t.surface for t in broken] == (
        ["typed-bel"] if (kind, new) == (BLOCKING, "measured-broken") else []
    )


_BEL_ABSENT = {"row": "typed-bel", "profile": "gnu", "reason": "it has no terminal"}


def _typed(**absent) -> dict:
    """The split of `typed`, with the one absent cell where *absent* is given."""
    entries = [_BEL_ABSENT | absent] if absent else []
    return {"row": "typed", "into": ["typed", "typed-bel"], "absent": entries}


@pytest.mark.parametrize(
    ("split", "typed", "lost"),
    [
        # The BEL was refused as promised at the base, and is not asked any more. The green
        # row beside it says nothing of that.
        (_typed(), OK, True),
        (_typed(profile="other"), OK, True),
        (_typed(row="typed-bel"), OK, False),
        # Named, and no row keeps the pass.
        (_typed(row="typed-bel"), "not-observable", True),
        (_typed(row="typed-bel"), "measured-broken", True),
        (_typed(row="typed-bel"), "untested", True),
    ],
)
def test_a_pass_a_new_row_cannot_observe_is_lost_unless_the_split_names_the_cell(
    split, typed, lost
):
    base = _matrix({"typed": {"gnu": OK}})
    cand = _matrix({"typed": {"gnu": typed}, "typed-bel": {"gnu": "not-observable"}})
    found = transitions(base, cand, split_rows({"splits": [split]}))
    assert (("typed-bel", OK, BLOCKING) in [(t.surface, t.old, t.kind) for t in found]) is lost


@pytest.mark.parametrize(
    ("change", "why"), [({"reason": ""}, "gives no reason"), ({"row": "other"}, "is of no row")]
)
def test_an_absent_cell_gives_a_reason_and_is_of_a_row_the_split_makes(change, why):
    with pytest.raises(ValueError, match=why):
        split_rows({"splits": [_typed(**change)]})


def test_a_new_row_no_split_names_still_blocks():
    base, cand = (
        _matrix({"typed": {"gnu": "measured-broken"}}),
        _matrix({"typed": {"gnu": "measured-broken"}, "other": {"gnu": "measured-broken"}}),
    )
    (found,) = transitions(base, cand, split_rows(_SPLITS))
    assert (found.surface, found.kind) == ("other", BLOCKING)


def test_a_verdict_of_the_new_rows_own_is_the_one_compared():
    """The landing after the split: the row has a past of its own, and the old one is history."""
    base = _matrix({"typed": {"gnu": "measured-broken"}, "typed-bel": {"gnu": "measured-ok"}})
    cand = _matrix({"typed": {"gnu": "measured-broken"}, "typed-bel": {"gnu": "measured-broken"}})
    (found,) = transitions(base, cand, split_rows(_SPLITS))
    assert (found.old, found.kind) == ("measured-ok", BLOCKING)


def test_two_splits_that_make_one_row_are_refused():
    with pytest.raises(ValueError, match="two splits make 'c'"):
        split_rows({"splits": [{"row": "a", "into": ["c"]}, {"row": "b", "into": ["c"]}]})


@pytest.fixture
def landing(tmp_path, monkeypatch):
    """A checkout whose branch rewrote the matrix it is compared with, over a base's pass."""
    checkout = TmpGitRepo(tmp_path)
    checkout.write("schemas/m.json", json.dumps(_matrix({"typed": {"gnu": "measured-ok"}})))
    checkout.commit("base")
    checkout.git("switch", "-qc", "landing")
    checkout.write("schemas/m.json", json.dumps(_matrix({"typed": {"gnu": "untested"}})))
    checkout.commit("reset")
    monkeypatch.setattr(check_matrix_downgrades, "REPO_ROOT", tmp_path)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_a_landing_that_resets_its_own_baseline_is_compared_with_its_base(landing, capsys):
    _write(landing, "cand.json", {"typed": {"gnu": "measured-broken"}})
    argv = ["--baseline", "schemas/m.json", "--candidate", "cand.json", "--against", "main"]
    assert main(argv) == 1
    captured = capsys.readouterr()
    assert "measured-ok -> measured-broken" in captured.out
    assert "commit cand.json" in captured.err
    assert "under `transitions`" in captured.err


def test_a_pass_the_landing_itself_measured_is_protected_too(landing, capsys):
    """No base has it: the matrix the run started from does."""
    _write(landing, "schemas/m.json", {"typed": {"gnu": "measured-ok"}, "new": {"gnu": OK}})
    _write(landing, "cand.json", {"typed": {"gnu": OK}, "new": {"gnu": "measured-broken"}})
    argv = ["--baseline", "schemas/m.json", "--candidate", "cand.json", "--against", "main"]
    assert main(argv) == 1
    assert "new x gnu: measured-ok -> measured-broken" in capsys.readouterr().out


_ACCEPTED = {
    "row": "typed",
    "profile": "gnu",
    "was": "measured-ok",
    "now": "measured-broken",
    "reason": "the host is known to do this (#1)",
}


@pytest.mark.parametrize(
    ("entry", "committed", "code"),
    [
        (_ACCEPTED, True, 0),
        # The matrix the run started from still says otherwise: commit it too.
        (_ACCEPTED, False, 1),
        (_ACCEPTED | {"now": "untested"}, True, 1),
        (_ACCEPTED | {"profile": "alpine"}, True, 1),
        (_ACCEPTED | {"reason": ""}, True, 2),
        (None, True, 1),
    ],
)
def test_an_accepted_change_turns_its_own_landing_green(landing, entry, committed, code, capsys):
    """Before it is on the base: the branch commits the matrix and says why in the changes."""
    broken = {"typed": {"gnu": "measured-broken"}}
    _write(landing, "cand.json", broken)
    if committed:
        _write(landing, "schemas/m.json", broken)
    changes = {"transitions": [entry] if entry else []}
    (landing / "schemas" / "support_matrix_changes.json").write_text(json.dumps(changes))
    argv = ["--baseline", "schemas/m.json", "--candidate", "cand.json", "--against", "main"]
    assert main(argv) == code
    assert ("accepted by this landing" in capsys.readouterr().out) is (code == 0)


@pytest.mark.parametrize(
    ("row", "was", "code"),
    [
        ({"row": "new"}, {"was": None}, 0),
        # The base has this cell, so its first measurement is not what is accepted.
        ({}, {"was": None}, 1),
        ({"row": "new"}, {"was": "untested"}, 1),
        ({"row": "new"}, {"was": ""}, 2),
        ({"row": "new"}, {}, 2),
    ],
)
def test_a_new_row_first_measured_broken_is_accepted_by_a_null_was(landing, row, was, code):
    """No split made it and the base has no cell of it: `was` is written, and null."""
    cells = {"typed": {"gnu": OK}, "new": {"gnu": OK}}
    entry = {key: value for key, value in _ACCEPTED.items() if key != "was"} | row | was
    cells[entry["row"]] = {"gnu": "measured-broken"}
    _write(landing, "schemas/m.json", cells)
    _write(landing, "cand.json", cells)
    changes = landing / "schemas" / "support_matrix_changes.json"
    changes.write_text(json.dumps({"transitions": [entry]}))
    argv = ["--baseline", "schemas/m.json", "--candidate", "cand.json", "--against", "main"]
    assert main(argv) == code


@pytest.mark.parametrize(
    ("split", "bel", "why"),
    [
        (_typed(row="typed-bel"), "not-observable", None),
        # The bed has not measured it yet: the comparison refuses the lost pass by itself.
        (_typed(row="typed-bel"), "untested", None),
        (_typed(row="typed-bel"), OK, "is no absent cell: measured-ok -> measured-ok"),
        (_typed(profile="other"), "not-observable", "is no absent cell: (absent) -> (absent)"),
        ({"row": "typed", "into": ["typed", "typed-bell"]}, OK, "the candidate has no row typed-b"),
    ],
)
def test_a_new_split_has_to_fit_the_two_matrices(landing, capsys, split, bel, why):
    """A misspelled new row would leave the real one with no past, open to a null `was`."""
    changes = landing / "schemas" / "support_matrix_changes.json"
    changes.write_text(json.dumps({"splits": [split]}))
    _write(landing, "cand.json", {"typed": {"gnu": OK}, "typed-bel": {"gnu": bel}})
    argv = ["--baseline", "schemas/m.json", "--candidate", "cand.json", "--against", "main"]
    assert main(argv) == (2 if why else int(bel == "untested"))
    assert (why or "") in capsys.readouterr().err


def test_a_split_of_a_row_the_base_lacks_is_refused_in_the_landing_that_adds_it(landing, capsys):
    """A mistyped row would leave its new rows compared with nothing. One that landed stays in
    the file when its old row is long gone."""
    changes = landing / "schemas" / "support_matrix_changes.json"
    split = json.dumps({"splits": [{"row": "typo", "into": ["typed"]}]})
    changes.write_text(split)
    _write(landing, "cand.json", {"typed": {"gnu": OK}})
    argv = ["--baseline", "schemas/m.json", "--candidate", "cand.json", "--against", "main"]
    assert main(argv) == 2
    assert "the split of 'typo'" in capsys.readouterr().err
    checkout = TmpGitRepo(landing)
    checkout.commit("the landing")
    checkout.git("switch", "-q", "main")
    changes.write_text(split)
    checkout.commit("landed")
    checkout.git("switch", "-qC", "later")
    _write(landing, "cand.json", {"typed": {"gnu": OK}})
    assert main(argv) == 0


@pytest.mark.parametrize("edit", [{}, {"reason": "said otherwise"}, {"issue": "#1"}])
def test_an_entry_the_base_already_has_accepts_nothing(landing, edit):
    """It was another landing's: the same change later is a new one, however it is worded."""
    changes = landing / "schemas" / "support_matrix_changes.json"
    checkout = TmpGitRepo(landing)
    checkout.git("switch", "-q", "main")
    changes.write_text(json.dumps({"transitions": [_ACCEPTED]}))
    checkout.commit("accepted there")
    checkout.git("switch", "-qC", "later")
    changes.write_text(json.dumps({"transitions": [_ACCEPTED | edit]}))
    broken = {"typed": {"gnu": "measured-broken"}}
    _write(landing, "schemas/m.json", broken)
    _write(landing, "cand.json", broken)
    argv = ["--baseline", "schemas/m.json", "--candidate", "cand.json", "--against", "main"]
    assert main(argv) == 1


@pytest.mark.parametrize(
    ("ref", "baseline"), [("no-such-ref", "schemas/m.json"), ("main", "schemas/absent.json")]
)
def test_a_base_that_cannot_be_read_is_never_a_clean_gate(landing, ref, baseline):
    _write(landing, "cand.json", {"typed": {"gnu": "measured-ok"}})
    argv = ["--baseline", baseline, "--candidate", "cand.json", "--against", ref]
    assert main(argv) == 2


def test_the_declared_splits_are_read_from_their_file(landing):
    _write(landing, "cand.json", {"typed": {"gnu": "measured-ok"}, "new": {"gnu": "untested"}})
    argv = ["--baseline", "schemas/m.json", "--candidate", "cand.json", "--against", "main"]
    assert main(argv) == 0
    (landing / "schemas" / "support_matrix_changes.json").write_text(
        json.dumps({"splits": [{"row": "typed", "into": ["typed", "new"]}]})
    )
    assert main(argv) == 1
