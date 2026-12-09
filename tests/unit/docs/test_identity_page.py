"""The pages of what otto does for a named user say what the identity record says.

The pages are written whole by ``scripts/render_identity_page.py`` from the committed record
in ``tests/unit/host_record/record/`` and committed, so a reader of the checkout sees them
without building the docs: ``docs/cli/host/users.md`` and one page per kind of host under
``docs/cli/host/users/``. These tests pin every committed page to the record, and every
table of words the renderer holds to the record (or the design) in both directions.
"""

import copy
import re
from pathlib import Path
from typing import Any

import pytest

from scripts.render_identity_page import (
    AS_TODAY,
    AS_USER_PREFIX,
    BREAKS_PATH,
    CLASS_MEANINGS,
    CLASS_WORDS,
    COLUMNS,
    DONE_VERBS,
    ELEVATION_WORDS,
    ENDED_BEFORE_WORK,
    ENDS_SHORT,
    FAILED_AT,
    FAMILY_WORDS,
    HOST_DIR,
    KINDS_NOT_DECLARED,
    LEFT_OUT,
    NAMED_WORDS,
    NOT_RUN_MEANINGS,
    NOT_RUN_WORDS,
    NOT_SHOWN,
    NOT_SIMULATED,
    OPTION_WORDS,
    OUTCOME_MEANINGS,
    OUTCOME_WORDS,
    PAGE_PATH,
    PAGE_TERMS,
    PROMISE,
    PROMISE_SOURCES,
    PROMPT_MEANS,
    ROOT_WORDS,
    ROUTE,
    SCENARIO_NOTES,
    SECTION_WORDS,
    SHOWN,
    SOURCE_MEANINGS,
    SOURCE_WORDS,
    STEP_MEANINGS,
    STEP_WORDS,
    SUMMARY_VERBS,
    UNDECIDED_WORDS,
    VERB_WORDS,
    WORK_STEPS,
    _verb_not_run,
    committed_records,
    cred_entry,
    did_work,
    host_slug,
    main,
    means_of,
    options_of,
    place,
    render_identity_pages,
    scenario_words,
    stale,
    symbolised,
)
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.host_record import _classify, _guarantee
from tests.unit.host_record._generate import PASSWORD_SOURCES, not_run_of

pytestmark = pytest.mark.interpreter_agnostic

SPEC = CHECKOUT_ROOT / "docs" / "superpowers" / "specs" / "2026-12-08-host-access-layers-design.md"
TOPICS = CHECKOUT_ROOT / "docs" / "cli" / "topics.md"


@pytest.fixture(scope="module")
def records() -> dict[str, dict[str, Any]]:
    return committed_records()


@pytest.fixture(scope="module")
def pages(records: dict[str, dict[str, Any]]) -> dict[Path, str]:
    return render_identity_pages(records)


@pytest.fixture(scope="module")
def page(pages: dict[Path, str]) -> str:
    return pages[PAGE_PATH]


@pytest.fixture(scope="module")
def breaks(pages: dict[Path, str]) -> str:
    return pages[BREAKS_PATH]


def _host_page(records: dict[str, dict[str, Any]], sid: str) -> Path:
    scenario = records[sid]["scenario"]
    return HOST_DIR / f"{host_slug((scenario['family'], scenario.get('term')))}.md"


def test_the_committed_page_is_what_the_record_generates(pages: dict[Path, str]) -> None:
    """Every page matches the record, none is missing, and no page is left over."""
    assert stale(pages, HOST_DIR) == [], (
        "re-run `uv run python -m scripts.render_identity_page` and commit the pages"
    )


def test_a_missing_and_an_orphaned_host_page_both_fail(
    pages: dict[Path, str], tmp_path: Path
) -> None:
    host_dir = tmp_path / "users"
    host_dir.mkdir()
    moved = {host_dir / p.name: text for p, text in pages.items()}
    for path, text in moved.items():
        path.write_text(text, encoding="utf-8")
    assert stale(moved, host_dir) == []
    first = next(iter(moved))
    first.unlink()
    (host_dir / "left-over.md").write_text("x\n", encoding="utf-8")
    assert stale(moved, host_dir) == [f"{first}: missing", f"{host_dir / 'left-over.md'}: orphan"]


def test_cli_topics_lists_exactly_the_generated_host_pages(pages: dict[Path, str]) -> None:
    """``docs/cli/topics.md`` names each kind of host's page once, and no other under users/."""
    listed = re.findall(r"^host/users/(\S+)$", TOPICS.read_text(encoding="utf-8"), re.MULTILINE)
    generated = [p.stem for p in pages if p != PAGE_PATH]
    assert generated[-1] == BREAKS_PATH.stem
    assert listed == generated


def test_every_kind_of_host_has_a_summary_linking_its_page(
    records: dict[str, dict[str, Any]], pages: dict[Path, str], page: str
) -> None:
    summary = page.split("## Summary\n", 1)[1].split("\n## ", 1)[0]
    for sid in records:
        assert f"<users/{_host_page(records, sid).stem}>`" in summary


def _with_outcome(
    records: dict[str, dict[str, Any]], sid: str, key: str, outcome: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """*records* with the live outcome of *sid*'s row *key* replaced by *outcome*."""
    altered = copy.deepcopy(records)
    record = altered[sid]
    record["outcomes"]["o-altered"] = outcome
    (row,) = [r for r in record["calls"] if r["id"] == key and r.get("backend") is None]
    row["live"] = {**row["live"], "outcome": "o-altered"}
    return altered


def _section_rows(text: str, heading: str, table: str = "Commands") -> list[list[str]]:
    section = text.split(f"\n## {heading}\n", 1)[1].split("\n## ", 1)[0]
    body = section.split(f"### {table}\n", 1)[1].split("\n### ", 1)[0].split("\n#### ", 1)[0]
    lines = [ln for ln in body.splitlines() if ln.startswith("| ")][2:]
    return [ln.strip("| ").split(" | ") for ln in lines]


def _marks(where: str) -> list[str]:
    return re.findall(r"S\d+", where)


def test_every_cell_is_derived_from_a_call_record(
    records: dict[str, dict[str, Any]], pages: dict[Path, str]
) -> None:
    """One outcome changed splits its scenario out of a grouped row and changes the cell."""
    sid = "unix-ssh"
    path = _host_page(records, sid)
    rows = _section_rows(pages[path], "No user named")
    (grouped,) = [r for r in rows if r[0] == "`exec` (CLI)" and r[1].startswith("all but")]
    assert grouped[1].startswith("all but"), "the plain scenario shares its run row"
    assert grouped[2].startswith(OUTCOME_WORDS["completed"] + ": ")
    altered = render_identity_pages(_with_outcome(records, sid, "exec", {"outcome": "failed"}))
    rows = _section_rows(altered[path], "No user named")
    (alone,) = [r for r in rows if r[0] == "`exec` (CLI)" and r[1] == "S1"]
    assert alone[2] == "failed" + grouped[2].removeprefix(OUTCOME_WORDS["completed"])
    (rest,) = [r for r in rows if r[0] == "`exec` (CLI)" and r[1].startswith("all but")]
    assert "S1" in _marks(rest[1]), "the altered scenario left the grouped row"


def test_a_break_the_reading_finds_is_marked_in_its_cell(
    records: dict[str, dict[str, Any]], pages: dict[Path, str], page: str
) -> None:
    sid = "unix-ssh"
    record = records[sid]
    found = [
        b
        for b in _guarantee.breaks_of(record, record["steps"])
        if b.row == "run-user-own-credential" and b.run == "live"
    ]
    assert found, "the plain host's own-credential run breaks the promise today"
    marks = [f"{{ref}}`B{list(_guarantee.BREAKS).index(b.kind) + 1} <" for b in found]
    rows = _section_rows(pages[_host_page(records, sid)], "`bob`, a credential of their own")
    (run,) = [r for r in rows if r[0] == "`run` (Python)" and r[1].startswith("all but")]
    assert "S1" not in _marks(run[1])
    summary = page.split("### A unix host over ssh\n", 1)[1].split("\n### ", 1)[0]
    bob = next(
        ln for ln in summary.splitlines() if ln.startswith("| `bob`, a credential of their own |")
    )
    for mark in marks:
        assert mark in run[2]
        header = next(ln for ln in summary.splitlines() if ln.startswith("| User |"))
        column = header.strip("| ").split(" | ").index("`run` (Python)")
        assert mark in bob.strip("| ").split(" | ")[column]


def test_every_varied_option_is_shown_or_listed_as_not_shown(
    records: dict[str, dict[str, Any]],
) -> None:
    held = {t for r in records.values() for row in r["calls"] for t in options_of(row)}
    shown = {t for options in SHOWN for t in options} | {AS_USER_PREFIX, _guarantee.ON_A_HANDLE}
    assert shown & NOT_SHOWN == set()
    assert held == shown | NOT_SHOWN, "a varied option is neither placed nor listed as not shown"


def test_every_table_of_words_matches_the_record_both_ways(
    records: dict[str, dict[str, Any]],
) -> None:
    steps = {s["step"] for r in records.values() for s in r["steps"].values() if "step" in s}
    outcomes = {o["outcome"] for r in records.values() for o in r["outcomes"].values()}
    reasons = {reason for r in records.values() for reason in not_run_of(r)}
    elevations = {e for r in records.values() for e in r["scenario"].get("elevation", [])}
    hosts = {(r["scenario"]["family"], r["scenario"].get("term")) for r in records.values()}
    named = {
        row["for"]["named"]
        for r in records.values()
        for row in r["calls"]
        if r["scenario"]["family"] == "container"
    }
    assert set(STEP_WORDS) == steps
    assert set(OUTCOME_WORDS) == outcomes
    assert set(OUTCOME_WORDS) >= ENDED_BEFORE_WORK
    assert set(NOT_RUN_WORDS) == reasons
    assert set(ELEVATION_WORDS) == elevations
    assert set(FAMILY_WORDS) == hosts
    assert set(NAMED_WORDS) <= named
    assert {"call", "none", "declared"} <= set(NAMED_WORDS)
    assert set(STEP_MEANINGS) == {k for k, v in STEP_WORDS.items() if v is not None}
    assert set(OUTCOME_MEANINGS) == set(OUTCOME_WORDS)
    assert set(NOT_RUN_MEANINGS) == set(NOT_RUN_WORDS)
    assert set(SOURCE_MEANINGS) == set(SOURCE_WORDS)
    assert set(CLASS_MEANINGS) == set(CLASS_WORDS.values())
    assert set(CLASS_WORDS) == set(_classify.CLASSES)
    assert set(SCENARIO_NOTES) <= set(records)
    assert {k for k, v in STEP_WORDS.items() if v is not None} >= WORK_STEPS - {"ftp-data"}


def _normal(text: str) -> str:
    return " ".join(text.split()).strip(" .").lower()


def _spec_after(heading: str) -> str:
    """The design's text after *heading*, failing with words when the design or it moved."""
    assert SPEC.is_file(), f"the design this page is held to is gone: {SPEC}"
    spec = SPEC.read_text(encoding="utf-8")
    assert heading in spec, f"the design no longer says {heading!r}: re-read it and fix the pin"
    return spec.split(heading, 1)[1]


def test_what_is_left_out_is_the_designs_list() -> None:
    """Each item is one the design says the page must name, and the design's list is all here."""
    left = _spec_after("Left out, and said so on the page:").split("\n\n", 1)[0]
    own = _spec_after("Two things of otto's own do not run, and the page says so:")
    own = own.split("\n\n", 1)[0]
    listed = {_normal(item) for item in left.split(";")}
    ours = {_normal(item) for item in LEFT_OUT}
    assert listed <= ours
    for item in ours - listed:
        assert item in _normal(re.sub(r" \(`[^)]*`\)", "", own)), item


def test_every_completed_call_shows_its_work(records: dict[str, dict[str, Any]]) -> None:
    """A completed call holds a step of the work itself; the cell says so when it does not."""
    lacking = []
    for sid, record in records.items():
        for row in record["calls"]:
            live = row.get("live")
            if live is None or row["verb"] == "login":
                continue
            outcome = record["outcomes"][live["outcome"]]["outcome"]
            ids = record["sequences"].get(live.get("outside"), [])
            if outcome not in ENDED_BEFORE_WORK and not did_work([record["steps"][s] for s in ids]):
                lacking.append(f"{sid} {row['id']}@{row.get('backend')}")
    assert lacking == [], "calls with no work step; is a step that carries it missing?"


def test_a_cell_says_each_means_once_in_order_and_whose_password() -> None:
    passwords = {
        "bob@ssh": {
            "owner": "bob",
            "source": "credential",
            "scope": ["ssh"],
            "accepts": {"su": True},
        },
        "root-refused": {"owner": "root", "source": "credential", "accepts": {"su": False}},
        "supplied": {"owner": None, "source": "call"},
    }
    steps = [
        {"step": "ssh-connect", "account": "alice"},
        {"step": "ran", "as": "alice"},
        {"step": "prompt-answered", "credential": "bob@ssh", "channel": "c"},
        {"step": "switched", "to": "bob", "channel": "c"},
        {"step": "ran", "as": "bob"},
        {"step": "ran", "as": "bob"},
        {"step": "prompt-answered", "credential": "root-refused", "channel": "c"},
        {"step": "switch-refused", "to": "root", "why": "password", "channel": "c"},
        {"step": "prompt-answered", "credential": "supplied", "channel": "d"},
        {"step": "channel-close"},
    ]
    assert means_of(steps, passwords) == [
        "`ssh` login as `alice`",
        "ran as `alice`",
        "gave `bob`'s declared password for `ssh`",
        "`su` to `bob`",
        "ran as `bob`",
        "gave `root`'s declared password, which the host refuses",
        "`su` to `root` refused (password)",
        "gave the password handed to the call",
    ]
    assert did_work(steps)
    assert not did_work(steps[:1])


def test_every_password_source_has_words_both_ways(records: dict[str, dict[str, Any]]) -> None:
    held = {
        fact["source"]
        for r in records.values()
        for fact in r["scenario"].get("passwords", {}).values()
    }
    assert set(SOURCE_WORDS) == set(PASSWORD_SOURCES)
    assert held <= set(PASSWORD_SOURCES)


def test_no_internal_id_reaches_a_reader(
    records: dict[str, dict[str, Any]], pages: dict[Path, str]
) -> None:
    """Kind, row and credential ids stay off every page; a scenario id appears once, in its key."""
    kinds = {k["kind"] for r in records.values() for k in r["scenario"]["kinds"]}
    rows = {row["id"] for r in records.values() for row in r["calls"]}
    creds = {
        s["credential"]
        for r in records.values()
        for s in r["steps"].values()
        if s.get("step") == "prompt-answered"
    }
    words = set(re.findall(r"[\w@-]+", " ".join(t.split("-->", 1)[-1] for t in pages.values())))
    leaked = {
        i
        for i in kinds
        | rows
        | (
            creds
            - {
                k["account"]
                for r in records.values()
                for k in r["scenario"]["kinds"]
                if k.get("account")
            }
        )
        if "-" in i or "@" in i
    } & words
    assert leaked == set()
    for sid in records:
        assert sum(text.count(f"`{sid}`") for text in pages.values()) == 1, sid


def test_every_kind_of_break_is_listed_once_with_its_issue(breaks: str) -> None:
    section = breaks.split("## Breaks of the promise\n", 1)[1].split("\n## ", 1)[0]
    for index, entry in enumerate(_guarantee.BREAKS.values(), start=1):
        (line,) = [ln for ln in section.splitlines() if ln.startswith(f"**B{index}.** ")]
        assert f"(users-break-{index})=" in section
        assert (f"[#{entry.issue}]" if entry.issue else "Issue: [#") in line


def test_every_ending_has_short_words_both_ways(pages: dict[Path, str]) -> None:
    """One short form per ending of the reading's, and each a cell shows is one of them."""
    assert set(ENDS_SHORT) == set(_guarantee.ENDS)
    assert AS_TODAY in _guarantee.ENDS
    text = "".join(pages.values())
    shown = set(re.findall(r"`B\d+ <users-break-\d+>` \(([^)]*)\)", text))
    assert shown <= set(ENDS_SHORT.values())


def test_a_summary_cell_that_ends_as_today_reads_as_working(page: str) -> None:
    """Only a break that changes the result reads *today; breaks*; one that changes the way
    reads as the working call it is, with the route note."""
    summary = page.split("## Summary\n", 1)[1].split("\n## ", 1)[0]
    assert f"({ROUTE}: {{ref}}`B" in summary
    assert f"({ENDS_SHORT[AS_TODAY]})" not in summary


def test_a_refusal_shows_its_message_and_none_of_the_tables_notes(
    records: dict[str, dict[str, Any]], breaks: str
) -> None:
    """Each message once, with the names the record states symbolised; no table note."""
    from scripts.render_identity_page import _names_of, _stand_in_names

    names = _stand_in_names(records)
    section = breaks.split("## Refusals\n", 1)[1].split("\n## ", 1)[0]
    shown = re.findall(r"```text\n(.*?)\n```", section, re.DOTALL)
    assert len(shown) == len(set(shown)), "a message is listed twice"
    for entry in _classify.TABLE:
        assert any(symbolised(entry.message, _names_of(r)) in shown for r in records.values())
        for said in (entry.cite, entry.change, entry.note):
            assert not said or said not in section
    for message in shown:
        for name in names:
            assert f"'{name}'" not in message, name


def test_every_earlier_history_refusal_is_listed_in_words(breaks: str) -> None:
    for what, test in _classify.EARLIER_HISTORY:
        assert f"- {what}" in breaks
        assert test not in breaks


def test_the_page_states_the_promise_and_that_nothing_is_measured(page: str) -> None:
    lead = page.split("## Summary", 1)[0]
    assert "in-memory stand-ins" in lead
    assert "measured" in lead
    assert "## The promise" in lead


def test_the_check_flag_reports_a_stale_page(tmp_path: Path, capsys) -> None:
    page = tmp_path / "users.md"
    assert main(["--page", str(page), "--check"]) == 1
    assert not page.exists()
    assert main(["--page", str(page)]) == 0
    assert main(["--page", str(page), "--check"]) == 0
    page.write_text("stale\n", encoding="utf-8")
    assert main(["--page", str(page), "--check"]) == 1
    assert page.read_text(encoding="utf-8") == "stale\n"
    assert main(["--page", str(page)]) == 0
    (tmp_path / "users" / "left-over.md").write_text("x\n", encoding="utf-8")
    assert main(["--page", str(page), "--check"]) == 1
    assert main(["--page", str(page)]) == 0
    assert not (tmp_path / "users" / "left-over.md").exists()
    assert "render_identity_page" in capsys.readouterr().err


def test_the_promise_says_no_more_than_the_design() -> None:
    """Each design sentence the promise puts in a user's words is still the design's."""
    spec = " ".join(
        ("## What `user=` guarantees" + _spec_after("## What `user=` guarantees")).split()
    )
    for source in PROMISE_SOURCES:
        assert " ".join(source.split()) in spec, f"the design no longer says: {source!r}"
    text = " ".join(" ".join(PROMISE).split())
    assert "and that way can be combined with what the call needs" in text
    assert "refused before the payload is carried" in text


def test_every_option_and_verb_has_words_both_ways(records: dict[str, dict[str, Any]]) -> None:
    held = {t for r in records.values() for row in r["calls"] for t in options_of(row)}
    verbs = {row["verb"] for r in records.values() for row in r["calls"]}
    assert set(OPTION_WORDS) == held
    assert set(VERB_WORDS) == verbs
    columns = {c.split(":", 1)[0] for c, _ in COLUMNS} | {"put", "get"}
    assert columns == verbs
    assert {k.split(":", 1)[0] for k, _ in SUMMARY_VERBS} == verbs


def test_every_scenario_of_a_host_reads_differently(records: dict[str, dict[str, Any]]) -> None:
    """A note is given where the stated facts alone would leave two scenarios alike."""
    seen: dict[tuple[str, str | None], dict[str, str]] = {}
    for sid, record in records.items():
        host = (record["scenario"]["family"], record["scenario"].get("term"))
        said = scenario_words(record)
        assert said not in seen.setdefault(host, {}).values(), sid
        seen[host][sid] = said


def test_no_credential_name_reaches_a_reader(
    records: dict[str, dict[str, Any]], pages: dict[Path, str]
) -> None:
    accounts = {
        k["account"] for r in records.values() for k in r["scenario"]["kinds"] if k.get("account")
    }
    names = {
        s["credential"]
        for r in records.values()
        for s in r["steps"].values()
        if s.get("step") == "prompt-answered"
    } - accounts
    text = " ".join(t.split("-->", 1)[-1] for t in pages.values())
    for name in names:
        assert not re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text), name


def test_a_broken_cell_reads_as_today_never_as_an_endorsement(pages: dict[Path, str]) -> None:
    for text in pages.values():
        for line in text.splitlines():
            for cell in line.split(" | "):
                assert cell.count(" today") >= cell.count("; breaks {ref}"), cell
                for mark in re.findall(r"; breaks (.*)$", cell):
                    for ending in re.findall(r"`B\d+ <[^>]+>` \(([^)]*)\)", mark):
                        assert ending in ENDS_SHORT.values(), cell


def test_every_small_table_matches_the_record_both_ways(
    records: dict[str, dict[str, Any]],
) -> None:
    """The step that says a prompt's means, the steps a failure stops at, the sections that
    are not a user, the verbs with a checked account, and the pages' own terms."""
    after: set[str] = set()
    stops: set[str] = set()
    sections: set[str] = set()
    for record in records.values():
        for ids in record["sequences"].values():
            steps = [record["steps"][i] for i in ids]
            for at, step in enumerate(steps):
                if step.get("step") != "prompt-answered":
                    continue
                for later in steps[at + 1 :]:
                    if later.get("channel") == step.get("channel") and later["step"] in (
                        "switched",
                        "switch-refused",
                        "elevated",
                        "sudo-refused",
                    ):
                        after.add(later["step"])
                        break
        for row in record["calls"]:
            live = row.get("live")
            if live and record["outcomes"][live["outcome"]]["outcome"].startswith("failed"):
                ids = record["sequences"].get(live.get("outside"), [])
                stops |= {record["steps"][i]["step"] for i in ids} & set(FAILED_AT)
        kinds = {k["kind"] for k in record["scenario"]["kinds"]}
        for row in record["calls"]:
            where = place(row, record["scenario"]["kinds"])
            if where is not None and where[0] not in kinds:
                sections.add(where[0])
    assert set(PROMPT_MEANS) == after
    assert set(FAILED_AT) == stops
    assert set(FAILED_AT) <= set(STEP_WORDS)
    assert set(SECTION_WORDS) == sections
    verbs = {row["verb"] for r in records.values() for row in r["calls"]}
    assert set(DONE_VERBS) == verbs - {"get"}
    sentences = " ".join(entry.sentence for entry in _guarantee.BREAKS.values())
    for word, ours in PAGE_TERMS.items():
        assert word in sentences, word
        assert word not in ours


def test_every_scenario_note_is_needed(records: dict[str, dict[str, Any]]) -> None:
    """Notes name real setups, and of setups that read alike on their facts, all but one
    carry a note: the plain one may go without."""
    assert set(SCENARIO_NOTES) <= set(records)
    alike: dict[tuple[Any, ...], list[str]] = {}
    for sid, record in records.items():
        host = (record["scenario"]["family"], record["scenario"].get("term"))
        alike.setdefault((host, scenario_words(record, note=False)), []).append(sid)
    for sids in alike.values():
        assert len([s for s in sids if s not in SCENARIO_NOTES]) <= 1, sids


def test_every_verb_never_tried_on_a_host_is_left_out_in_words(page: str) -> None:
    """A summary column not simulated for every user is named, with its host, in what is
    left out."""
    left = " ".join(LEFT_OUT)
    summary = page.split("## Summary\n", 1)[1].split("\n## ", 1)[0]
    found = 0
    for block in summary.split("\n### ")[1:]:
        title = block.partition("\n")[0]
        table = [ln.strip("| ").split(" | ") for ln in block.splitlines() if ln.startswith("| ")]
        columns, rows = table[0], table[2:]
        for i, column in enumerate(columns[1:], start=1):
            if all(r[i] == NOT_RUN_WORDS[NOT_SIMULATED] for r in rows):
                found += 1
                assert column.split()[0] in left, (title, column)
                assert title.lower() in left, (title, column)
    assert found, "no verb is left unsimulated: this test no longer bites"


def test_a_kind_of_user_not_declared_is_never_read_as_a_verb() -> None:
    """``not_run`` lists missing kinds of user by id; a kind called ``login`` is not the verb."""
    record = {"scenario": {"not_run": {KINDS_NOT_DECLARED: ["login"], NOT_SIMULATED: ["put"]}}}
    assert _verb_not_run(record, "login") is None
    assert _verb_not_run(record, "put") == NOT_RUN_WORDS[NOT_SIMULATED]


def test_every_lab_file_snippet_is_a_cred_otto_loads(records: dict[str, dict[str, Any]]) -> None:
    """Each `creds` entry the page shows for a kind of user validates as otto's own cred spec."""
    from otto.host.specs import CredSpec

    shown = 0
    for record in records.values():
        term = record["scenario"].get("term") or record["scenario"]["family"]
        for kind in record["scenario"]["kinds"]:
            entry = cred_entry(kind, term)
            if entry:
                CredSpec.model_validate(entry)
                shown += 1
    assert shown


def test_the_legend_holds_exactly_the_phrases_the_pages_use(
    pages: dict[Path, str], page: str
) -> None:
    """Each legend line's words are in some table, and each verdict a table uses is defined."""
    legend = page.split("## How to read a cell\n", 1)[1]
    phrases = re.findall(r"^- \*(.+?)\*: ", legend, re.MULTILINE)
    tables = re.sub(
        r"\{ref\}`([^<`]+?) <[^>]+>`",
        r"\1",
        "\n".join(ln for t in pages.values() for ln in t.splitlines() if ln.startswith("| ")),
    )
    for phrase in phrases:
        parts = re.split(r"`[^`]*`|…|\bBn\b|\*, \*|\(|\)", phrase)
        longest = max((p.strip(" ,;:") for p in parts), key=len)
        assert longest in tables, phrase
    for word in ("not tried", "not simulated yet", "backend not simulated", "today", "fails ("):
        if word in tables:
            assert word.rstrip(" (") in legend, word


def test_a_setup_says_its_login_cannot_become_root_where_the_record_does(
    records: dict[str, dict[str, Any]],
) -> None:
    for record in records.values():
        reach = record["scenario"].get("reaches_root")
        says = ROOT_WORDS[False] in scenario_words(record)
        assert says == (reach is not None and reach["can"] is False), record["scenario"]["id"]


def test_every_undecided_reason_has_words() -> None:
    """An undecided refusal awaiting a ruling says nothing more: its class link says it."""
    assert UNDECIDED_WORDS == {_guarantee.AWAITING_A_RULING: ""}
