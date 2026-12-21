"""The kmodcov compatibility matrix: the artifact agrees with the tree and with its schema."""

import dataclasses
import datetime as dt
import json
import re

import pytest
from jsonschema import Draft202012Validator

from scripts.render_kmodcov_matrix import main as render_main
from scripts.render_kmodcov_matrix import render
from tests._fixtures import kmodcov_guests, kmodcov_matrix, kmodcov_routes
from tests._fixtures.kmodcov_loader import LOADER_ON_VERSIONED
from tests._fixtures.kmodcov_matrix import (
    BED,
    BUILD,
    COMPILED,
    CONTROL_SURFACE,
    CROSS_PROFILE,
    FORMAT,
    GUEST,
    KMODCOV_TESTS,
    METHODS,
    RENAMED_ROWS,
    SCHEMA_PATH,
    SURFACES,
    Surface,
    axes_mismatch,
    bed_profile_ids,
    build_matrix,
    build_profile_ids,
    discover_contracts,
    guest_profiles,
    load_matrix,
    methods_profiles,
    profiles,
    round_trip_profiles,
    validation_errors,
    venue_of_contract,
)
from tests._fixtures.kmodcov_published_all import (  # noqa: F401 -- fixtures
    published_all,
    published_five,
)
from tests._fixtures.kmodcov_routes import (
    conformance_guests,
    method_guests,
    round_trip_guests,
)
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic


@pytest.fixture(scope="module")
def committed() -> dict:
    return load_matrix()


@pytest.fixture(scope="module")
def validator() -> Draft202012Validator:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def test_the_committed_matrix_validates_against_its_schema(committed):
    assert validation_errors(committed) == []
    assert committed["format"] == FORMAT


def test_the_row_axis_equals_the_discovered_contracts_both_ways(committed):
    discovered = discover_contracts()
    assert [s["contract"] for s in committed["surfaces"]] == [s.contract for s in SURFACES]
    assert set(discovered) == {s.contract for s in SURFACES}
    assert len(discovered) == len(SURFACES)


def test_exactly_one_bed_surface_is_the_control(committed):
    controls = [s for s in committed["surfaces"] if s["control"]]
    assert [s["id"] for s in controls] == [CONTROL_SURFACE.id]
    assert controls[0]["venue"] == BED


def test_the_column_axis_is_the_makefile_defaults_then_guests_round_trips_and_twins(committed):
    makefile = (CHECKOUT_ROOT / "Makefile").read_text(encoding="utf-8")
    bed = re.search(r"^KMODCOV_TOOLCHAINS \?= (.+)$", makefile, re.MULTILINE)
    build = re.search(r"^KMODCOV_KERNELS \?= (.+)$", makefile, re.MULTILINE)
    assert bed, "the Makefile no longer declares KMODCOV_TOOLCHAINS ?= …"
    assert build, "the Makefile no longer declares KMODCOV_KERNELS ?= …"
    guests = [p.id for p in guest_profiles()]
    assert guests[:2] == ["kg2616-64-plain-gcc", "kg2616-64-plain-clang"]
    trips = [p.id for p in round_trip_profiles()]
    assert trips == [f"{g}-roundtrip" for g in round_trip_guests()] != []
    twins = [p.id for p in methods_profiles()]
    assert twins == method_guests() != []
    expected = [*bed.group(1).split(","), *build.group(1).split(","), *guests, *trips, *twins]
    assert [p["id"] for p in committed["profiles"]] == expected
    assert bed_profile_ids() == bed.group(1).split(",")
    assert build_profile_ids() == build.group(1).split(",")
    assert build_profile_ids()[0] == CROSS_PROFILE
    assert [p.id for p in profiles()] == expected
    venues = {p["id"]: p["venue"] for p in committed["profiles"]}
    assert all(venues[p] == BUILD for p in build_profile_ids())
    assert all(venues[p] == BED for p in bed_profile_ids())
    assert all(venues[p] == GUEST for p in guests)
    assert all(venues[p] == kmodcov_matrix.ROUNDTRIP for p in trips)
    assert all(venues[p] == METHODS for p in twins)


def test_the_cross_rows_are_gone_and_every_build_row_has_its_new_id(committed):
    ids = {s.id for s in SURFACES}
    assert not [i for i in ids if i.startswith("cross-")]
    assert not [i for i in committed["cells"] if i.startswith("cross-")]
    build_rows = [s.id for s in SURFACES if s.venue == BUILD]
    assert build_rows == [
        "build-release",
        "build-target-isa",
        "build-compiler",
        "build-instrumented-bracketed",
        "build-fixture-untouched",
        "build-linked-against-library",
        "build-gcc-layout-assertions",
        "build-library-warning-free",
        "build-clang-backend-compiles",
        "build-ctors-convention-bracketed",
        "build-no-debugfs-symbol",
    ]
    assert set(RENAMED_ROWS.values()) <= ids


def test_a_renamed_row_carries_its_cell_and_its_nodeid_is_rewritten(committed):
    """The pre-rename artifact shape: a `cross-*` row with a measured x86_64-cross cell."""
    old = json.loads(json.dumps(committed))
    old_contract = "tests/e2e/cov/test_kmodcov_cross_build.py::test_both_modules_are_x86_64_objects"
    measured = {
        "status": "measured-ok",
        "nodeid": old_contract,
        "venue": "build",
        "as_of": "2026-09-19",
        "outcome": "passed",
        "compiler_version": "13.3.0",
        "kernel_release": "6.8.0",
        "control": None,
    }
    old["cells"].pop("build-target-isa")
    old["cells"]["cross-x86_64-objects"] = {CROSS_PROFILE: measured}
    rebuilt = build_matrix(old)
    carried = rebuilt["cells"]["build-target-isa"][CROSS_PROFILE]
    new_contract = next(s.contract for s in SURFACES if s.id == "build-target-isa")
    assert carried == {**measured, "nodeid": new_contract}
    assert "cross-x86_64-objects" not in rebuilt["cells"]
    assert rebuilt["cells"]["build-target-isa"]["3.13"] == {"status": "untested"}


def test_the_grid_pairs_every_row_with_every_column_of_its_venue_and_nothing_else(committed):
    venue_of_surface = {s["id"]: s["venue"] for s in committed["surfaces"]}
    venue_of_profile = {p["id"]: p["venue"] for p in committed["profiles"]}
    retired = {p["id"] for p in committed["profiles"] if p.get("lane") == "retired"}
    live_only = {s.id for s in SURFACES if s.live_only}
    expected = {
        (s, p)
        for s, sv in venue_of_surface.items()
        for p, pv in venue_of_profile.items()
        if sv == pv and not (s in live_only and p in retired)
    }
    actual = {(s, p) for s, row in committed["cells"].items() for p in row}
    assert actual == expected


def test_the_committed_artifact_is_what_the_tree_would_generate(committed):
    assert build_matrix(committed) == committed
    assert axes_mismatch(committed) == []


def test_a_renamed_contract_is_a_row_mismatch(committed):
    stale = json.loads(json.dumps(committed))
    renamed = stale["surfaces"][0]["contract"] + "_renamed"
    stale["surfaces"][0]["contract"] = renamed
    problems = axes_mismatch(stale)
    assert problems
    assert any(renamed in p for p in problems), problems


def test_the_retired_library_row_id_is_gone_from_the_table_and_the_artifact(committed):
    """The row is keyed `library-loaded-on-demand` (#414), in BOTH places or neither.

    The id and the cells key are written separately; a half-rename leaves the
    seven measured cells filed under a row nothing names any more, and the
    collator would quietly re-measure into a second row.
    """
    retired = "library-uninstrumented"
    current = "library-loaded-on-demand"
    assert retired not in {s.id for s in SURFACES}
    assert retired not in {s["id"] for s in committed["surfaces"]}
    assert retired not in committed["cells"]
    assert current in {s.id for s in SURFACES}
    assert current in {s["id"] for s in committed["surfaces"]}
    assert current in committed["cells"]


def test_rebuilding_the_axes_keeps_every_verdict_and_mints_none(committed):
    """``build_matrix`` copies an existing verdict across and never writes one itself."""
    injected = json.loads(json.dumps(committed))
    cell = dict(_OK)
    injected["cells"]["parse-hits"][bed_profile_ids()[0]] = cell
    rebuilt = build_matrix(injected)
    assert rebuilt["cells"]["parse-hits"][bed_profile_ids()[0]] == cell

    fresh = build_matrix(None)
    statuses = {cell["status"] for row in fresh["cells"].values() for cell in row.values()}
    assert statuses == {"untested"}


def test_the_hand_written_row_venue_agrees_with_the_fixture_it_takes():
    assert all(venue_of_contract(s.contract) == s.venue for s in SURFACES)
    offenders = [
        (s.id, s.venue, venue_of_contract(s.contract))
        for s in SURFACES
        if venue_of_contract(s.contract) != s.venue
    ]
    assert offenders == []


def test_no_kmodcov_contract_declares_its_fixture_via_usefixtures():
    """Discovery reads signatures; ``@pytest.mark.usefixtures`` would silently drop a row."""
    offenders = [
        path for path in KMODCOV_TESTS if "usefixtures" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


def test_every_measured_cell_carries_its_provenance(committed):
    for surface, row in committed["cells"].items():
        for profile, cell in row.items():
            if cell["status"] == "untested":
                assert cell == {"status": "untested"}, (surface, profile)
                continue
            for key in (
                "nodeid",
                "venue",
                "as_of",
                "outcome",
                "compiler_version",
                "kernel_release",
            ):
                assert key in cell, (surface, profile, key)
            assert "control" in cell, (surface, profile)
            if cell["venue"] == BED and cell["status"] == "measured-ok":
                assert cell["control"] == CONTROL_SURFACE.contract, (surface, profile)
            if cell["venue"] == BUILD:
                assert cell["control"] is None, (surface, profile)


def _cell(validator, committed, cell: dict) -> "list[str]":
    """Validation messages raised at or below one injected bed cell."""
    doc = json.loads(json.dumps(committed))
    surface, profile = "parse-hits", bed_profile_ids()[0]
    doc["cells"][surface][profile] = cell
    under = ("cells", surface, profile)
    return [
        e.message
        for e in validator.iter_errors(doc)
        if tuple(e.absolute_path)[: len(under)] == under
    ]


_OK = {
    "status": "measured-ok",
    "nodeid": "tests/e2e/cov/test_kmodcov_toolchains_e2e.py::TestCoverage::test_parse_hits",
    "venue": "bed",
    "as_of": "2026-09-19",
    "outcome": "passed",
    "compiler_version": "12.3.0",
    "kernel_release": "6.8.0-86-generic",
    "control": (
        "tests/e2e/cov/test_kmodcov_toolchains_e2e.py::TestBuild"
        "::test_a_demo_from_another_compiler_is_refused_at_load"
    ),
}


def test_a_fully_evidenced_measured_ok_cell_is_accepted(validator, committed):
    assert _cell(validator, committed, _OK) == []


def test_a_fully_evidenced_measured_broken_cell_is_accepted(validator, committed):
    broken = {
        **_OK,
        "status": "measured-broken",
        "outcome": "failed",
        "failure_summary": "call: boom",
    }
    assert _cell(validator, committed, broken) == []


@pytest.mark.parametrize(
    "missing", ["nodeid", "as_of", "outcome", "compiler_version", "kernel_release", "control"]
)
def test_measured_ok_missing_a_provenance_field_is_rejected(validator, committed, missing):
    cell = {k: v for k, v in _OK.items() if k != missing}
    messages = _cell(validator, committed, cell)
    assert any(missing in m for m in messages), messages


def test_measured_ok_whose_outcome_is_not_passed_is_rejected(validator, committed):
    messages = _cell(validator, committed, {**_OK, "outcome": "failed"})
    assert any("'passed' was expected" in m for m in messages), messages


def test_measured_ok_carrying_a_failure_summary_is_rejected(validator, committed):
    messages = _cell(validator, committed, {**_OK, "failure_summary": "call: boom"})
    assert any("failure_summary" in m for m in messages), messages


def test_measured_broken_without_a_failure_summary_is_rejected(validator, committed):
    broken = {**_OK, "status": "measured-broken", "outcome": "failed"}
    messages = _cell(validator, committed, broken)
    assert any("failure_summary" in m for m in messages), messages


def test_measured_broken_may_carry_a_passed_outcome_when_the_control_failed(validator, committed):
    # The collator writes a contract that passed under a failed control as
    # measured-broken with outcome "passed"; the schema must admit that.
    broken = {**_OK, "status": "measured-broken", "failure_summary": "control failed"}
    assert _cell(validator, committed, broken) == []


def test_untested_carrying_stale_evidence_is_rejected(validator, committed):
    messages = _cell(validator, committed, {"status": "untested", "as_of": "2026-09-19"})
    assert any("as_of" in m for m in messages), messages


def test_an_unknown_status_is_rejected(validator, committed):
    messages = _cell(validator, committed, {**_OK, "status": "not-observable"})
    assert any("not-observable" in m for m in messages), messages


def test_a_non_iso_date_is_rejected(validator, committed):
    messages = _cell(validator, committed, {**_OK, "as_of": "19/09/2026"})
    assert any("19/09/2026" in m for m in messages), messages


def test_a_null_control_on_a_bed_cell_is_a_schema_matter_for_the_collator_not_the_schema(
    validator, committed
):
    # The schema admits null (the build columns need it); the cross-reference
    # "a bed measured-ok names the control" is the guard above, not the schema.
    assert _cell(validator, committed, {**_OK, "control": None}) == []


def test_render_check_agrees_with_the_committed_artifact(capsys):
    assert render_main(["--check"]) == 0
    assert "axes" not in capsys.readouterr().err


def test_render_check_refuses_a_stale_axis(tmp_path, capsys):
    stale = load_matrix()
    stale["profiles"].append({"id": "gcc-99", "title": "gcc-99", "venue": BED})
    path = tmp_path / "m.json"
    path.write_text(json.dumps(stale))
    assert render_main(["--check", "--matrix", str(path)]) == 1
    assert "gcc-99" in capsys.readouterr().err


def test_the_page_names_every_row_and_column_and_the_three_states(committed):
    page = render(committed, rendered_on=dt.date(2026, 9, 19))
    for s in committed["surfaces"]:
        assert s["title"] in page, s["id"]
    for p in committed["profiles"]:
        assert f"`{p['id']}`" in page, p["id"]
    for word in ("measured-ok", "measured-broken", "untested"):
        assert word in page
    assert "kmodcov-matrix" in page.splitlines()[0]  # the MyST label
    assert "vendored table" in page


def test_a_measured_cell_renders_its_symbol_and_provenance(committed):
    doc = json.loads(json.dumps(committed))
    # Sentinel provenance no real measurement can carry: `as_of` is picked as the
    # MAX across a column's cells (scripts/render_kmodcov_matrix.py's `_provenance`),
    # so a real date already on the committed column's other cells would win
    # instead of the injected one; a date past any real run guarantees this cell's
    # date is the one that surfaces. The compiler version and kernel release are
    # unioned, not maxed, but a sentinel keeps them just as unmistakably injected.
    sentinel = {
        **_OK,
        "as_of": "2031-01-02",
        "compiler_version": "99.9.9-sentinel",
        "kernel_release": "9.99.9-sentinel",
    }
    doc["cells"]["parse-hits"]["gcc-12"] = dict(sentinel)
    doc["cells"]["refuses-other-compiler"]["gcc-12"] = {
        **sentinel,
        "nodeid": CONTROL_SURFACE.contract,
    }
    # A render date distinct from the sentinel `as_of`, so the two are told apart:
    # the provenance table reads the sentinel back, the trailing "Rendered ..."
    # line reads `rendered_on`.
    page = render(doc, rendered_on=dt.date(2026, 9, 20))
    assert "✅" in page
    assert "99.9.9-sentinel" in page
    assert "9.99.9-sentinel" in page
    assert "2031-01-02" in page
    assert "2026-09-20" in page


def test_a_broken_cell_renders_its_symbol_and_summary(committed):
    doc = json.loads(json.dumps(committed))
    doc["cells"]["parse-hits"]["gcc-12"] = {
        **_OK,
        "status": "measured-broken",
        "outcome": "failed",
        "failure_summary": "call: E   assert 0 == 3",
    }
    page = render(doc, rendered_on=dt.date(2026, 9, 19))
    assert "❌" in page
    assert "assert 0 == 3" in page


def test_main_writes_the_page_it_was_pointed_at(tmp_path):
    # BEHAVIOURAL, and the reason this file's renderer is exempt from the verdict-literal
    # scan in tests/unit/test_support_matrix.py: run the real `main` and require the
    # artifact it read to come back byte-identical. Only a run writes a verdict.
    matrix = tmp_path / "m.json"
    matrix.write_text(json.dumps(load_matrix(), indent=2) + "\n", encoding="utf-8")
    before = matrix.read_bytes()
    out = tmp_path / "kmodcov-matrix.md"
    assert render_main(["--matrix", str(matrix), "--output", str(out)]) == 0
    assert matrix.read_bytes() == before, "the RENDERER wrote to the artifact"
    assert out.read_text(encoding="utf-8").startswith("(kmodcov-matrix)=")


def test_the_release_stage_runs_the_kmodcov_lane_and_the_by_hand_fold_stays():
    """The release stage's own shape.

    The verify macro call and the candidate copy are pinned in test_make_release_lanes.
    """
    makefile = (CHECKOUT_ROOT / "Makefile").read_text(encoding="utf-8")
    # No re.DOTALL: `.*?` must not cross a newline, or a moved/emptied tab
    # block would let the match run on past it and capture a DIFFERENT
    # target's recipe body instead of failing loudly.
    stage = re.search(r"^release-kmodcov-matrix:.*?\n((?:\t.*\n)+)", makefile, re.MULTILINE)
    assert stage
    body = stage.group(1)
    lane = "$(MAKE) --no-print-directory kmodcov $(call bed_fail)\n"
    assert lane in body
    assert body.index(lane) < body.index("cp $(KMODCOV_MATRIX_CANDIDATE)")
    assert "chore(matrix): re-measure the kmodcov matrix" in body
    assert "core.hooksPath=/dev/null" in body
    fold = re.search(r"^kmodcov-matrix:.*?\n((?:\t.*\n)+)", makefile, re.MULTILINE)
    assert fold and "scripts.collate_kmodcov_matrix --write" in fold.group(1)  # noqa: PT018


def test_sphinx_srcs_names_the_kmodcov_matrix_and_its_renderer():
    """`make docs` must re-trigger on a re-collated kmodcov matrix, like any page edit.

    Mirrors the support matrix's own entries in `SPHINX_SRCS` — see the comment
    above them in the Makefile. Without both entries, `docs/_build/html/index.html`
    stays newer than a freshly re-measured artifact and `make docs` no-ops.
    """
    makefile = (CHECKOUT_ROOT / "Makefile").read_text(encoding="utf-8")
    srcs = re.search(r"^SPHINX_SRCS :=.*?\n((?:.*\\\n)*.*)", makefile, re.MULTILINE)
    assert srcs, "no SPHINX_SRCS assignment found in the Makefile (guard misparse?)"
    body = srcs.group(0)
    assert "schemas/kmodcov_matrix.json" in body, (
        "SPHINX_SRCS does not list schemas/kmodcov_matrix.json"
    )
    assert "scripts/render_kmodcov_matrix.py" in body, (
        "SPHINX_SRCS does not list scripts/render_kmodcov_matrix.py"
    )


def test_the_release_refreshes_the_kmodcov_matrix_before_it_builds_the_docs():
    """The kmodcov twin of test_support_matrix.py's same-named guard.

    `SPHINX_SRCS` lists `schemas/kmodcov_matrix.json`, so `make docs` renders the
    kmodcov-matrix page FROM that file. A release that re-measured AFTER building
    its docs would publish a page disagreeing with the artifact it commits in
    the same release.
    """
    body = (
        (CHECKOUT_ROOT / "Makefile")
        .read_text(encoding="utf-8")
        .split("\nrelease:", 1)[1]
        .split("\n\n", 1)[0]
    )
    stages = re.findall(r"\$\(MAKE\) ([a-z-]+)", body)
    assert "release-kmodcov-matrix" in stages, (
        f"the release no longer refreshes the kmodcov matrix; stages: {stages}"
    )
    last_docs = len(stages) - 1 - stages[::-1].index("docs")
    assert stages.index("release-kmodcov-matrix") < last_docs, (
        f"the release must refresh the kmodcov matrix BEFORE building the docs that render it; "
        f"stages: {stages}"
    )


_CAVEAT = "stand on a control that did not pass"


def test_a_column_whose_control_did_not_pass_is_caveated_by_name(committed):
    """A hand run can leave measured-ok cells beside a control the same run broke.

    A run's verdicts bind only the cells it drew; the rest are copied forward.
    The page has to say so, or the column reads as evidence it no longer is.
    """
    doc = json.loads(json.dumps(committed))
    doc["cells"]["refuses-other-compiler"]["gcc-12"] = {
        **_OK,
        "nodeid": CONTROL_SURFACE.contract,
        "status": "measured-broken",
        "outcome": "failed",
        "failure_summary": "call: the demo loaded",
    }
    caveats = [
        line
        for line in render(doc, rendered_on=dt.date(2026, 9, 19)).splitlines()
        if _CAVEAT in line
    ]
    assert len(caveats) == 1, caveats
    assert "`gcc-12`" in caveats[0], caveats[0]
    assert "make kmodcov" in caveats[0], caveats[0]
    assert not any(f"`{other}`" in caveats[0] for other in ("gcc-9", "gcc-13", "clang")), caveats[0]


def test_a_column_whose_control_passed_is_not_caveated(committed):
    page = render(committed, rendered_on=dt.date(2026, 9, 19))
    assert _CAVEAT not in page


#: The provisioned kernels whose build columns are built for arm64 on the dev VM.
ARM64_COLUMNS = ("3.13", "4.4", "5.4", "5.15", "6.17")


def test_renderer_separates_loaded_and_compiled_cells(committed):
    page = render(committed, rendered_on=dt.date(2026, 12, 12))
    loaded = page.index("## Loaded on a booted kernel")
    compiled = page.index("## Compiled only")
    assert loaded < compiled
    loaded_part, compiled_part = page[loaded:compiled], page[compiled:]
    for p in committed["profiles"]:
        inside, outside = (
            (compiled_part, loaded_part) if p["proof"] == COMPILED else (loaded_part, compiled_part)
        )
        assert f"| `{p['id']}`" in inside or f"`{p['id']}` |" in inside, p["id"]
        assert f"`{p['id']}` |" not in outside.split("## Provenance")[0], p["id"]


def test_arm64_columns_are_compile_only(committed):
    by_id = {p["id"]: p for p in committed["profiles"]}
    for column in ARM64_COLUMNS:
        assert by_id[column]["venue"] == BUILD
        assert by_id[column]["proof"] == COMPILED
    page = render(committed, rendered_on=dt.date(2026, 12, 12))
    compiled_part = page[page.index("## Compiled only") :].split("## Provenance")[0]
    for column in ARM64_COLUMNS:
        assert f"`{column}`" in compiled_part


_GUEST_CONTRACT = "tests/e2e/cov/test_kmodcov_guests_e2e.py::test_the_library_loads"


def test_the_guest_section_says_which_guest_columns_were_measured(monkeypatch):
    row = Surface("guest-library-loads", "guest: the library loads", GUEST, _GUEST_CONTRACT)
    monkeypatch.setattr(kmodcov_matrix, "SURFACES", (*SURFACES, row))
    doc = build_matrix(None)
    doc["cells"]["guest-library-loads"]["kg2625-64-plain-gcc"] = {
        **_OK,
        "nodeid": _GUEST_CONTRACT,
        "venue": GUEST,
        "compiler_version": "4.7.3",
        "kernel_release": "2.6.25.20",
        "control": None,
    }
    assert validation_errors(doc) == []
    page = render(doc, rendered_on=dt.date(2026, 12, 12))
    lines = page.splitlines()
    loaded = page[page.index("## Loaded on a booted kernel") : page.index("## Compiled only")]

    grid = next(line for line in lines if line.startswith("| guest: the library loads |"))
    assert grid.count("✅") == 1
    assert grid.count("○") == len(kmodcov_matrix.guest_profiles()) - 1

    def guest_row(column):
        return next(line for line in loaded.splitlines() if line.startswith(f"| `{column}` | kg"))

    assert "measured, as of 2026-09-19" in guest_row("kg2625-64-plain-gcc")
    assert "not measured yet" in guest_row("kg2625-64-plain-clang")
    assert "not measured yet" in guest_row("kg2616-64-gcc")
    assert "FINDINGS-5 missing" in guest_row("kg2616-64-gcc")
    assert "not needed" in guest_row("kg2625-64-gcc")
    assert "not needed" in guest_row("kg2625-64-plain-gcc")

    noted = json.loads(json.dumps(doc))
    next(p for p in noted["profiles"] if p["id"] == "kg2616-64-gcc")["attribution"] = "FINDINGS-5"
    assert validation_errors(noted) == []
    noted_page = render(noted, rendered_on=dt.date(2026, 12, 12))
    noted_row = next(
        line for line in noted_page.splitlines() if line.startswith("| `kg2616-64-gcc` | kg")
    )
    assert "FINDINGS-5 present" in noted_row
    assert "missing" not in noted_row

    def provenance_row(column):
        return next(line for line in lines if line.startswith(f"| `{column}` | guest |"))

    measured = provenance_row("kg2625-64-plain-gcc")
    assert "| loaded |" in measured
    assert "4.7.3" in measured
    assert "2.6.25.20" in measured
    assert "loaded on the guest's booted kernel" in measured
    never = provenance_row("kg2625-64-plain-clang")
    assert "not measured yet" in never
    assert "| loaded |" not in never


def test_every_published_guest_is_a_conformance_a_method_or_a_round_trip_guest():
    lists = [conformance_guests(), method_guests(), round_trip_guests()]
    assert sorted(g for guests in lists for g in guests) == sorted(kmodcov_guests.GUESTS)
    live = [p for p in guest_profiles() if p.lane is None]
    retired = [p for p in guest_profiles() if p.lane == kmodcov_matrix.RETIRED]
    assert sorted({p.guest for p in live}) == sorted(conformance_guests())
    assert [p.id for p in retired] == [f"{g}-{c}" for g in DEBUG for c in ("gcc", "clang")]
    assert sorted(p.guest for p in round_trip_profiles()) == sorted(round_trip_guests())
    words = {p.guest: p.word for p in guest_profiles()}
    assert words["kg2616-32"] == words["kg2616-32-plain"] == 32


TWINS = [
    "kg313-64-gcov",
    "kg44-64-gcov",
    "kg54-64-gcov",
    "kg515-64-gcov",
    "kg515-32-gcov",
    "kg617-64-gcov",
]
PAGE_GOLDEN = CHECKOUT_ROOT / "tests" / "_fixtures" / "goldens" / "kmodcov-matrix-page.golden"


@pytest.mark.usefixtures("published_all")
def test_guest_columns_leave_out_the_kernel_gcov_twins():
    guests = [p.guest for p in guest_profiles()]
    assert not [g for g in guests if g.endswith("-gcov")]
    assert sorted(set(guests)) == sorted([*conformance_guests(), *round_trip_guests()])
    assert "kg54-64-plain" in guests


@pytest.mark.usefixtures("published_all")
def test_the_methods_columns_are_the_six_twins_in_recipe_order():
    columns = methods_profiles()
    assert [p.id for p in columns] == TWINS == method_guests()
    kg54 = next(p for p in columns if p.id == "kg54-64-gcov")
    assert (kg54.title, kg54.venue, kg54.guest, kg54.base, kg54.word) == (
        "kg54-64-gcov module vs kernel method (gcc 9.4.0)",
        METHODS,
        "kg54-64-gcov",
        "kg54-64",
        64,
    )
    assert (kg54.compiler, kg54.route) == ("gcc 9.4.0", "kbuild")
    assert "GCOV_KERNEL" in kg54.checks
    assert next(p for p in columns if p.id == "kg515-32-gcov").word == 32
    assert [p.id for p in profiles()][-len(TWINS) :] == TWINS


@pytest.mark.usefixtures("published_all")
def test_a_modern_guest_column_names_its_era_gcc():
    titles = {p.id: p.title for p in guest_profiles()}
    assert titles["kg54-64-plain-gcc"] == "kg54-64-plain gcc 9.4.0 (kbuild)"
    assert titles["kg54-64-gcc"] == "kg54-64 gcc 9.4.0 (kbuild)"
    assert titles["kg54-64-clang"] == "kg54-64 clang 21.1.8 (nokbuild)"
    assert titles["kg617-64-gcc"] == "kg617-64 gcc 15.2.0 (kbuild)"


def test_the_guest_column_titles_are_the_committed_ones(committed):
    want = [(p["id"], p["title"]) for p in committed["profiles"] if p["venue"] == GUEST]
    assert [(p.id, p.title) for p in guest_profiles()] == want


@pytest.mark.usefixtures("published_five")
def test_the_2_6_column_titles_do_not_move(committed):
    want = [(p["id"], p["title"]) for p in committed["profiles"] if p["venue"] == GUEST]
    got = [(p.id, p.title) for p in guest_profiles()]
    # Nothing live is published, and the retired columns do not depend on that.
    assert len(got) == 22
    assert got == [(i, t) for i, t in want if "-plain-" not in i]
    assert methods_profiles() == []


@pytest.mark.usefixtures("published_all")
def test_the_2_6_column_titles_do_not_move_with_every_guest_published(committed):
    want = [(p["id"], p["title"]) for p in committed["profiles"] if p["venue"] == GUEST]
    assert [(p.id, p.title) for p in guest_profiles()][: len(want)] == want


def _methods_column(**over) -> dict:
    column = {
        "id": "kg54-64-gcov",
        "title": "kg54-64-gcov module vs kernel method (gcc 9.4.0)",
        "venue": "methods",
        "proof": "loaded",
        "guest": "kg54-64-gcov",
        "base": "kg54-64",
        "word": 64,
        "compiler": "gcc 9.4.0",
        "route": "kbuild",
        "checks": ["DEBUG_KERNEL", "GCOV_KERNEL"],
        "access": ["telnet", "ssh"],
    }
    column.update(over)
    return column


def _unsupported(doc: dict, profile_id: str) -> dict:
    for row in doc["cells"].values():
        if profile_id in row:
            row[profile_id] = {"status": "untested"}
    column = next(p for p in doc["profiles"] if p["id"] == profile_id)
    column["unsupported"] = {
        "reason": "clang 21 cannot build against this tree",
        "evidence": "docs/superpowers/specs/example/FINDINGS-9.md",
    }
    return doc


def test_the_schema_accepts_a_methods_column_and_an_unsupported_one(committed, validator):
    doc = _unsupported(json.loads(json.dumps(committed)), "kg2632-64-clang")
    doc["profiles"].append(_methods_column(attribution="FINDINGS-9-kg54-64-gcov"))
    assert list(validator.iter_errors(doc)) == []


@pytest.mark.parametrize(
    "over",
    [{"id": "kg54-64-gcc"}, {"compiler": "gcc"}, {"attribution": "FOO"}, {"guest": "kg54-64"}],
    ids=["guest-column-id", "bare-compiler", "attribution", "base-as-guest"],
)
def test_the_schema_rejects_a_malformed_methods_column(committed, over):
    doc = json.loads(json.dumps(committed))
    doc["profiles"].append(_methods_column(**over))
    assert validation_errors(doc)


def test_a_guest_column_carries_no_base(committed):
    doc = json.loads(json.dumps(committed))
    next(p for p in doc["profiles"] if p["id"] == "kg2632-64-gcc")["base"] = "kg2632-64"
    assert validation_errors(doc)


def test_an_unsupported_column_holds_only_untested_cells(committed):
    doc = _unsupported(json.loads(json.dumps(committed)), "kg2632-64-clang")
    doc["cells"]["guest-reset-zeroes"]["kg2632-64-clang"] = dict(
        committed["cells"]["guest-reset-zeroes"]["kg2632-64-clang"]
    )
    assert doc["cells"]["guest-reset-zeroes"]["kg2632-64-clang"]["status"] == "measured-ok"
    errors = validation_errors(doc)
    assert any("kg2632-64-clang" in e and "untested" in e for e in errors), errors


def test_the_page_from_the_published_five_equals_the_golden(committed):
    page = render(committed, rendered_on=dt.date(2026, 12, 18))
    assert page == PAGE_GOLDEN.read_text(encoding="utf-8")


def test_the_guest_intro_names_each_kbuild_compiler_from_the_profiles(committed):
    doc = json.loads(json.dumps(committed))
    page = render(doc, rendered_on=dt.date(2026, 12, 18))
    intro = page.split("### Guest columns", 1)[1].split("| contract |", 1)[0]
    gccs = {
        p["compiler"] for p in doc["profiles"] if p["venue"] == "guest" and p["route"] == "kbuild"
    }
    assert len(gccs) > 1, gccs
    assert "gcc 4.7 through kbuild" not in intro
    for gcc in gccs:
        assert gcc.removeprefix("gcc ") in intro, (gcc, intro)
    doc["profiles"] = [
        {**p, "compiler": "gcc 99.1.0"} if p["venue"] == "guest" and p["route"] == "kbuild" else p
        for p in doc["profiles"]
    ]
    intro = render(doc, rendered_on=dt.date(2026, 12, 18)).split("### Guest columns", 1)[1]
    assert "99.1.0" in intro.split("| contract |", 1)[0]


def test_an_unsupported_column_renders_its_reason(committed):
    doc = _unsupported(json.loads(json.dumps(committed)), "kg2632-64-clang")
    page = render(doc, rendered_on=dt.date(2026, 12, 18))
    line = next(x for x in page.splitlines() if x.startswith("- `kg2632-64-clang`"))
    assert "clang 21 cannot build against this tree" in line
    assert "FINDINGS-9.md" in line


def _one_unsupported_tree(tmp_path, monkeypatch, tree="5.4-x86_64"):
    data = kmodcov_routes.route_support()
    data[tree]["clang21"] = {
        "status": "unsupported",
        "reason": "the descriptor does not compile",
        "evidence": "a build log",
    }
    path = tmp_path / "support.json"
    path.write_text(json.dumps(data))
    monkeypatch.setattr(kmodcov_routes, "ROUTE_SUPPORT", path)


@pytest.mark.usefixtures("published_all")
def test_an_unsupported_route_gives_its_clang_column_the_table_s_reason(
    tmp_path, monkeypatch, committed
):
    _one_unsupported_tree(tmp_path, monkeypatch, "5.4-x86_64-plain")
    # Even a measured verdict carried over is dropped: the route was not run.
    existing = json.loads(json.dumps(committed))
    doc = kmodcov_matrix.build_matrix(existing)
    by_id = {p["id"]: p for p in doc["profiles"]}
    assert by_id["kg54-64-plain-clang"]["unsupported"] == {
        "reason": "the descriptor does not compile",
        "evidence": "a build log",
    }
    assert "unsupported" not in by_id["kg54-64-plain-gcc"]
    # A retired column keeps its cells and what its entry said, whatever the table says now.
    assert "unsupported" not in by_id["kg54-64-clang"]
    assert doc["cells"]["guest-reset-zeroes"]["kg54-64-clang"]["status"] == "measured-ok"
    assert "unsupported" not in by_id["kg515-64-plain-clang"]
    assert all(
        row["kg54-64-plain-clang"] == {"status": "untested"}
        for row in doc["cells"].values()
        if "kg54-64-plain-clang" in row
    )
    assert validation_errors(doc) == []
    page = render(doc, rendered_on=dt.date(2026, 12, 18))
    line = next(x for x in page.splitlines() if x.startswith("- `kg54-64-plain-clang`"))
    assert "the descriptor does not compile" in line
    assert "a build log" in line


def test_with_every_route_supported_the_artifact_and_page_are_unchanged(committed):
    assert all(
        e["status"] == "supported"
        for routes in kmodcov_routes.route_support().values()
        for e in routes.values()
    )
    rebuilt = kmodcov_matrix.build_matrix(json.loads(json.dumps(committed)))
    assert json.dumps(rebuilt, indent=2) + "\n" == kmodcov_matrix.MATRIX_PATH.read_text(
        encoding="utf-8"
    )
    page = render(rebuilt, rendered_on=dt.date(2026, 12, 18))
    assert page == PAGE_GOLDEN.read_text(encoding="utf-8")


def _attribution_cell(page: str, column: str) -> str:
    return next(line for line in page.splitlines() if line.startswith(f"| `{column}` | kg"))


def test_every_guest_round_trip_and_methods_column_states_its_attribution(committed):
    venues = ("guest", "roundtrip", "methods")
    columns = {p["id"] for p in committed["profiles"] if p["venue"] in venues}
    assert set(kmodcov_matrix.ATTRIBUTION) == columns
    assert set(kmodcov_matrix.ATTRIBUTION.values()) <= {"required", "not needed"}
    assert all(kmodcov_matrix.ATTRIBUTION[c] == "required" for c in kmodcov_matrix.CLEARANCE)


def test_a_column_whose_attribution_runs_are_required_and_not_run_says_so(committed):
    page = render(committed, rendered_on=dt.date(2026, 12, 19))
    for column in ("kg313-64-gcc", "kg617-64-clang", "kg54-64-gcov"):
        row = _attribution_cell(page, column)
        assert "| not run |" in row, row
        assert "not needed" not in row
    assert "| not needed |" in _attribution_cell(page, "kg2625-64-gcc")
    assert "FINDINGS-5 present" in _attribution_cell(page, "kg2616-64-gcc")


# Plain columns are live; the debug columns' conformance results are retired, not dropped.

DEBUG = [
    "kg2616-64",
    "kg2616-32",
    "kg2625-64",
    "kg2625-32",
    "kg2632-64",
    "kg313-64",
    "kg44-64",
    "kg54-64",
    "kg515-64",
    "kg515-32",
    "kg617-64",
]


@pytest.mark.usefixtures("published_all")
def test_plain_profiles_carry_no_clearance():
    plain = [p for p in guest_profiles() if p.lane is None]
    assert [p.guest for p in plain][::2] == [f"{g}-plain" for g in DEBUG]
    assert [p.id for p in plain][:2] == ["kg2616-64-plain-gcc", "kg2616-64-plain-clang"]
    for p in plain:
        assert p.id not in kmodcov_matrix.CLEARANCE
        assert kmodcov_matrix.ATTRIBUTION[p.id] == "not needed"
    kg = next(p for p in plain if p.id == "kg2616-64-plain-gcc")
    assert kg.checks == tuple(
        kmodcov_guests.kernel_entry(kmodcov_guests.load_guest_recipe(), "kg2616-64-plain")["checks"]
    )
    assert set(kmodcov_matrix.CLEARANCE) == {
        f"kg2616-{w}-{c}" for w in ("64", "32") for c in ("gcc", "clang")
    }


def test_retired_profiles_survive_regeneration_with_their_dates(committed):
    retired = [p for p in committed["profiles"] if p.get("lane") == "retired"]
    assert [p["id"] for p in retired] == [f"{g}-{c}" for g in DEBUG for c in ("gcc", "clang")]
    assert all(p["venue"] == GUEST for p in retired)
    dates = {
        (s, p["id"]): committed["cells"][s][p["id"]].get("as_of")
        for s in committed["cells"]
        for p in retired
        if p["id"] in committed["cells"][s]
    }
    assert dates
    assert all(d is not None for d in dates.values())
    rebuilt = build_matrix(json.loads(json.dumps(committed)))
    assert rebuilt == committed
    for (s, pid), date in dates.items():
        assert rebuilt["cells"][s][pid]["as_of"] == date
    page = render(committed, rendered_on=dt.date(2026, 12, 21))
    row = next(x for x in page.splitlines() if x.startswith("| `kg2625-64-gcc` | kg2625-64 |"))
    assert "measured 2026-12-14, no longer run" in row
    assert "as of" not in row


@pytest.mark.parametrize("column", ["kg2625-64-plain-gcc", "kg54-64-gcov", "kg54-64-roundtrip"])
def test_only_a_debug_guest_column_may_be_retired(committed, column):
    doc = json.loads(json.dumps(committed))
    next(p for p in doc["profiles"] if p["id"] == column)["lane"] = "retired"
    assert validation_errors(doc)


_VERSIONS_MODULE = "tests/e2e/cov/test_kmodcov_versions_e2e.py"
VERSION_ROWS = {
    "guest-version-no-table": "test_a_module_with_no_version_table_is_refused_or_taints",
    "guest-version-one-missing": "test_a_module_missing_one_version_is_refused_or_warned",
    "guest-version-wrong-crc": "test_a_module_with_a_wrong_version_is_refused",
    "guest-version-library-without-crcs": (
        "test_a_library_without_export_versions_is_refused_or_taints"
    ),
}


def test_the_version_controls_are_live_guest_rows():
    rows = {s.id: s for s in SURFACES if s.contract.startswith(_VERSIONS_MODULE)}
    assert {i: s.contract.split("::")[1] for i, s in rows.items()} == VERSION_ROWS
    assert all(s.venue == GUEST and s.live_only and not s.control for s in rows.values())
    # Every other row is crossed with each column of its venue, retired ones too.
    assert {s.id for s in SURFACES if s.live_only} == set(VERSION_ROWS)


def test_the_version_rows_sit_on_the_plain_columns_only(committed):
    plain = [p["id"] for p in committed["profiles"] if p["venue"] == GUEST and "lane" not in p]
    assert len(plain) == 22
    for row in VERSION_ROWS:
        assert list(committed["cells"][row]) == plain, row
    # A row the tree adds starts untested on every plain column; a fold may measure them.
    fresh = build_matrix(None)
    for row in VERSION_ROWS:
        assert all(c == {"status": "untested"} for c in fresh["cells"][row].values())


def test_the_debug_round_trip_row_sits_on_the_round_trip_columns(committed):
    (row,) = [s for s in SURFACES if s.venue == kmodcov_matrix.ROUNDTRIP]
    assert row.id == "guest-debug-round-trip"
    assert row.contract == (
        "tests/e2e/cov/test_kmodcov_debug_round_trip_e2e.py"
        "::test_library_round_trips_under_the_checks"
    )
    trips = [p["id"] for p in committed["profiles"] if p["venue"] == kmodcov_matrix.ROUNDTRIP]
    assert trips == [f"{g}-roundtrip" for g in DEBUG]
    assert list(committed["cells"][row.id]) == trips


def test_a_row_not_run_on_a_retired_column_shows_no_state_there():
    # A freshly built matrix: what a fold measures does not move this test.
    page = render(build_matrix(None), rendered_on=dt.date(2026, 12, 21))
    header = next(x for x in page.splitlines() if "`kg2616-64-plain-gcc`" in x and "contract" in x)
    columns = [c.strip(" `") for c in header.strip("|").split("|")][1:]
    title = next(s.title for s in SURFACES if s.id == "guest-version-wrong-crc")
    row = next(x for x in page.splitlines() if x.startswith(f"| {title} |"))
    cells = [c.strip() for c in row.strip("|").split("|")][1:]
    by_column = dict(zip(columns, cells, strict=True))
    assert by_column["kg2616-64-plain-gcc"] == "○"
    assert by_column["kg2616-64-gcc"] == "n/a"
    assert "- n/a — the contract is not run on this column" in page


def test_a_live_row_missing_from_a_live_column_is_an_error_not_a_hole(committed):
    doc = json.loads(json.dumps(committed))
    del doc["cells"]["guest-version-wrong-crc"]["kg2616-64-plain-gcc"]
    with pytest.raises(KeyError, match="kg2616-64-plain-gcc"):
        render(doc, rendered_on=dt.date(2026, 12, 21))


def test_a_crossed_row_missing_from_a_retired_column_is_an_error(committed):
    doc = json.loads(json.dumps(committed))
    del doc["cells"]["guest-reset-zeroes"]["kg2616-64-gcc"]
    with pytest.raises(KeyError, match="kg2616-64-gcc"):
        render(doc, rendered_on=dt.date(2026, 12, 21))


# Retired membership and metadata are data: no live list adds, drops or relabels one.


def _unpublish(monkeypatch, gid: str) -> None:
    published = tuple(g for g in kmodcov_guests.published_guests() if g != gid)
    monkeypatch.setattr(kmodcov_guests, "published_guests", lambda: published)


def _without_column(matrix: dict, column: str) -> dict:
    doc = json.loads(json.dumps(matrix))
    doc["profiles"] = [p for p in doc["profiles"] if p["id"] != column]
    for row in doc["cells"].values():
        row.pop(column, None)
    return doc


def test_unpublishing_a_debug_guest_keeps_its_retired_columns(committed, monkeypatch):
    _unpublish(monkeypatch, "kg54-64")
    assert "kg54-64" not in round_trip_guests()
    doc = _without_column(committed, "kg54-64-roundtrip")
    assert build_matrix(doc) == doc
    assert doc["cells"]["guest-reset-zeroes"]["kg54-64-gcc"]["status"] == "measured-ok"


def test_a_new_debug_guest_brings_no_retired_column(monkeypatch):
    before = [p.id for p in guest_profiles()]
    more = [*round_trip_guests(), "kg54-64-plain"]
    monkeypatch.setattr(kmodcov_matrix, "round_trip_guests", lambda: more)
    assert "kg54-64-plain-roundtrip" in [p.id for p in round_trip_profiles()]
    assert [p.id for p in guest_profiles()] == before


def test_a_recipe_change_does_not_relabel_a_retired_column(committed, monkeypatch):
    recipe = json.loads(json.dumps(kmodcov_guests.load_guest_recipe()))
    recipe["kernels"]["kg54-64"]["checks"] = ["NEW_CHECK"]
    monkeypatch.setattr(kmodcov_guests, "load_guest_recipe", lambda: recipe)
    by_id = {p["id"]: p for p in build_matrix(committed)["profiles"]}
    assert by_id["kg54-64-roundtrip"]["checks"] == ["NEW_CHECK"]
    was = next(p for p in committed["profiles"] if p["id"] == "kg54-64-gcc")
    assert by_id["kg54-64-gcc"] == was


@pytest.mark.parametrize("gone", ["kg54-64-plain", "kg54-64-gcov"])
def test_a_column_neither_live_nor_retired_is_refused_not_dropped(committed, monkeypatch, gone):
    _unpublish(monkeypatch, gone)
    with pytest.raises(ValueError, match=f"{gone}.*neither live nor retired"):
        build_matrix(committed)
    assert any("neither live nor retired" in e and gone in e for e in validation_errors(committed))


def test_a_retired_column_that_is_also_live_is_refused(committed, monkeypatch):
    live = [*conformance_guests(), "kg54-64"]
    monkeypatch.setattr(kmodcov_matrix, "conformance_guests", lambda: live)
    for call in (guest_profiles, lambda: build_matrix(committed)):
        with pytest.raises(ValueError, match="both live and retired: kg54-64-gcc, kg54-64-clang"):
            call()
    assert any("both live and retired" in e for e in validation_errors(committed))


def test_the_schema_requires_the_lane_of_a_debug_conformance_column(committed, validator):
    doc = json.loads(json.dumps(committed))
    next(p for p in doc["profiles"] if p["id"] == "kg2625-64-gcc").pop("lane")
    assert [e.message for e in validator.iter_errors(doc)] == ["'lane' is a required property"]


def test_a_retired_column_missing_from_the_matrix_is_an_error(committed):
    errors = validation_errors(_without_column(committed, "kg2625-64-gcc"))
    assert any("kg2625-64-gcc" in e and "missing" in e for e in errors), errors


@pytest.mark.parametrize("measured", [True, False])
def test_a_live_only_cell_under_a_retired_column_is_an_error(committed, measured):
    row = next(s for s in SURFACES if s.live_only)
    doc = json.loads(json.dumps(committed))
    cell = {**doc["cells"]["guest-reset-zeroes"]["kg2625-64-gcc"], "nodeid": row.contract}
    doc["cells"][row.id]["kg2625-64-gcc"] = cell if measured else {"status": "untested"}
    errors = validation_errors(doc)
    assert len(errors) == 1
    assert f"cells/{row.id}/kg2625-64-gcc" in errors[0]


@pytest.mark.parametrize(
    ("live_only", "column"), [(True, "kg2625-64-plain-gcc"), (False, "kg2625-64-gcc")]
)
def test_only_a_live_only_row_may_be_absent_and_only_under_a_retired_column(
    committed, live_only, column
):
    row = next(s for s in SURFACES if s.venue == GUEST and s.live_only is live_only)
    doc = json.loads(json.dumps(committed))
    del doc["cells"][row.id][column]
    errors = validation_errors(doc)
    assert len(errors) == 1
    assert f"cells/{row.id}/{column}: missing" in errors[0]


def test_the_page_names_every_outcome_a_version_control_can_have():
    # Refused; loaded and force-tainted; loaded with a warning alone (a missing entry, 5.4 on).
    outcomes = {
        "refused" if not o.loads[-1].loads else "tainted" if o.forced else "warned"
        for controls in LOADER_ON_VERSIONED.values()
        for o in controls.values()
    }
    assert outcomes == {"refused", "tainted", "warned"}
    page = " ".join(render(load_matrix()).split())
    said = "refuse it, load it with a warning, or load it and force-taint the kernel"
    assert page.count(said) == 2
    assert "A measured cell ran the module" not in page


# Nothing the page publishes is taken on trust: each field equals its source, or is an error.


def _column(doc: dict, column: str) -> dict:
    return next(p for p in doc["profiles"] if p["id"] == column)


@pytest.mark.parametrize(
    ("column", "field", "value"),
    [
        ("kg54-64-gcc", "checks", ["FAKE"]),
        ("kg54-64-plain-gcc", "checks", ["FAKE"]),
        ("kg54-64-roundtrip", "checks", ["FAKE"]),
        ("kg54-64-gcov", "checks", ["GCOV_KERNEL"]),
        ("kg54-64-gcc", "compiler", "gcc 9.9.9"),
        ("kg54-64-gcc", "word", 32),
        ("kg54-64-gcc", "access", ["console"]),
        ("kg54-64-gcc", "guest", "kg44-64"),
        ("kg54-64-plain-gcc", "route", "nokbuild"),
        ("kg54-64-gcov", "base", "kg44-64"),
        ("gcc-12", "title", "gcc 99"),
    ],
)
def test_a_profile_field_that_is_not_its_sources_is_an_error(committed, column, field, value):
    doc = json.loads(json.dumps(committed))
    _column(doc, column)[field] = value
    errors = validation_errors(doc)
    assert len(errors) == 1, errors
    assert f"profiles/{column}/{field}: {value!r}" in errors[0]


def test_a_retired_column_cannot_turn_unsupported(committed):
    doc = json.loads(json.dumps(committed))
    _unsupported(doc, "kg54-64-gcc")
    assert any("profiles/kg54-64-gcc/unsupported" in e for e in validation_errors(doc))


@pytest.mark.parametrize(
    ("column", "note"), [("kg2616-64-gcc", None), ("kg54-64-plain-gcc", "FINDINGS-5")]
)
def test_an_attribution_is_the_clearance_note_its_measured_cells_need(committed, column, note):
    doc = json.loads(json.dumps(committed))
    if note is None:
        del _column(doc, column)["attribution"]
    else:
        _column(doc, column)["attribution"] = note
    errors = validation_errors(doc)
    assert len(errors) == 1, errors
    assert f"profiles/{column}/attribution" in errors[0]


@pytest.mark.parametrize("cell", [{"status": "untested"}, None], ids=["untested", "measured"])
def test_a_cell_of_an_undeclared_column_is_an_error(committed, cell):
    doc = json.loads(json.dumps(committed))
    row = doc["cells"]["guest-reset-zeroes"]
    row["kg99-64-gcc"] = cell or dict(row["kg54-64-gcc"])
    errors = validation_errors(doc)
    assert len(errors) == 1, errors
    assert "cells/guest-reset-zeroes/kg99-64-gcc: undeclared column" in errors[0]


def test_a_row_of_cells_for_an_undeclared_surface_is_an_error(committed):
    doc = json.loads(json.dumps(committed))
    doc["cells"]["guest-invented"] = {}
    assert validation_errors(doc) == ["cells/guest-invented: undeclared surface"]


def test_an_invented_surface_is_an_error_even_when_declared(committed):
    doc = json.loads(json.dumps(committed))
    doc["surfaces"].append({**doc["surfaces"][0], "id": "invented"})
    doc["cells"]["invented"] = {}
    assert any("surfaces/invented" in e for e in validation_errors(doc))


@pytest.mark.parametrize(
    ("field", "value"), [("title", "x"), ("control", True), ("venue", "bed"), ("contract", "t")]
)
def test_a_surface_field_that_is_not_the_tables_is_an_error(committed, field, value):
    doc = json.loads(json.dumps(committed))
    row = next(s for s in doc["surfaces"] if s["id"] == "guest-reset-zeroes")
    row[field] = "tests/x.py::test_x" if field == "contract" else value
    assert any(f"surfaces/guest-reset-zeroes/{field}" in e for e in validation_errors(doc))


@pytest.mark.parametrize("axis", ["profiles", "surfaces"])
def test_a_declared_twice_or_missing_entry_is_an_error(committed, axis):
    doc = json.loads(json.dumps(committed))
    entry = doc[axis][-1]
    doc[axis].append(entry)
    assert validation_errors(doc) == [f"{axis}/{entry['id']}: declared twice"]
    doc[axis] = doc[axis][:-2]
    assert any(f"{axis}/{entry['id']}: missing" in e for e in validation_errors(doc))


@pytest.mark.parametrize(
    ("row", "column", "field", "value"),
    [
        ("guest-reset-zeroes", "kg54-64-gcc", "as_of", "2026-12-20"),
        ("guest-reset-zeroes", "kg54-64-gcc", "kernel_release", "9.9.9"),
        ("guest-reset-zeroes", "kg54-64-gcc", "compiler_version", "9.9.9"),
        ("guest-reset-zeroes", "kg54-64-gcc", "nodeid", "tests/x.py::test_x"),
        ("methods-agree", "kg54-64-gcov", "as_of", "2026-13-40"),
        ("methods-agree", "kg54-64-gcov", "control", CONTROL_SURFACE.contract),
        ("parse-hits", "gcc-12", "control", None),
        ("parse-hits", "gcc-12", "venue", "build"),
    ],
)
def test_a_cell_field_its_row_or_column_contradicts_is_an_error(
    committed, row, column, field, value
):
    doc = json.loads(json.dumps(committed))
    doc["cells"][row][column][field] = value
    errors = validation_errors(doc)
    assert len(errors) == 1, errors
    assert f"cells/{row}/{column}/{field}: {value!r}" in errors[0]


def test_a_retired_cell_cannot_turn_broken(committed):
    doc = json.loads(json.dumps(committed))
    doc["cells"]["guest-reset-zeroes"]["kg54-64-gcc"].update(
        status="measured-broken", outcome="failed", failure_summary="x"
    )
    errors = validation_errors(doc)
    assert len(errors) == 1, errors
    assert "cells/guest-reset-zeroes/kg54-64-gcc/status" in errors[0]


# A test renamed in place: a live cell follows its row, a retired one stays what was run.


def _rename_contract(monkeypatch, row_id: str, new_id: "str | None" = None) -> str:
    """Rename *row_id*'s test in the table (and the row to *new_id*); return the new nodeid."""
    row = next(s for s in SURFACES if s.id == row_id)
    renamed = dataclasses.replace(row, id=new_id or row_id, contract=f"{row.contract}_renamed")
    table = tuple(renamed if s is row else s for s in SURFACES)
    monkeypatch.setattr(kmodcov_matrix, "SURFACES", table)
    if row.control:
        monkeypatch.setattr(kmodcov_matrix, "CONTROL_SURFACE", renamed)
    return renamed.contract


def _all_measured(matrix: dict) -> dict:
    """*matrix* with every untested cell measured, as a run of the whole lane leaves it."""
    doc = json.loads(json.dumps(matrix))
    for s in doc["surfaces"]:
        control = CONTROL_SURFACE.contract if s["venue"] == BED else None
        ok = {**_OK, "nodeid": s["contract"], "venue": s["venue"], "control": control}
        if s["venue"] == METHODS:
            ok.update(base_release="5.4.302", base_compiler_version="9.4.0")
        row = doc["cells"][s["id"]]
        row.update({c: dict(ok) for c, cell in row.items() if cell["status"] == "untested"})
    return doc


def _live_measured(matrix: dict) -> "list[tuple[str, str]]":
    live = {p["id"] for p in matrix["profiles"] if "lane" not in p}
    return [
        (row_id, column)
        for row_id, row in matrix["cells"].items()
        for column, cell in row.items()
        if column in live and cell["status"] != "untested"
    ]


@pytest.mark.parametrize("fill", [False, True], ids=["as-committed", "all-measured"])
@pytest.mark.parametrize(
    "row_id",
    ["guest-library-version", "guest-version-no-table", "methods-agree", "build-names-compiler"],
)
def test_a_test_renamed_in_place_validates_once_regenerated(committed, monkeypatch, row_id, fill):
    before = _all_measured(committed) if fill else committed
    assert validation_errors(before) == []
    stale = [where for where in _live_measured(before) if where[0] == row_id]
    new = _rename_contract(monkeypatch, row_id)
    errors = [e for e in validation_errors(before) if e.startswith("cells/")]
    assert len(errors) == len(stale)
    for (row, column), error in zip(stale, errors, strict=True):
        assert error.startswith(f"cells/{row}/{column}/nodeid: ")
        assert "rewrite_matrix_axes" in error
    rebuilt = build_matrix(json.loads(json.dumps(before)))
    assert validation_errors(rebuilt) == []
    want = json.loads(json.dumps(before["cells"]))
    for row, column in stale:
        want[row][column]["nodeid"] = new
    assert rebuilt["cells"] == want


@pytest.mark.parametrize("fill", [False, True], ids=["as-committed", "all-measured"])
def test_a_renamed_control_validates_once_regenerated(committed, monkeypatch, fill):
    before = _all_measured(committed) if fill else committed
    bed = {s.id for s in SURFACES if s.venue == BED}
    stale = [where for where in _live_measured(before) if where[0] in bed]
    assert stale
    new = _rename_contract(monkeypatch, CONTROL_SURFACE.id)
    errors = validation_errors(before)
    assert all("rewrite_matrix_axes" in e for e in errors), errors
    assert len([e for e in errors if "/control: " in e]) == len(stale)
    rebuilt = build_matrix(json.loads(json.dumps(before)))
    assert validation_errors(rebuilt) == []
    want = json.loads(json.dumps(before["cells"]))
    for row, column in stale:
        want[row][column]["control"] = new
        if row == CONTROL_SURFACE.id:
            want[row][column]["nodeid"] = new
    assert rebuilt["cells"] == want


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("nodeid", "tests/x.py::test_x"),
        ("venue", "roundtrip"),
        ("control", CONTROL_SURFACE.contract),
    ],
)
def test_regeneration_corrects_every_derived_field_of_a_live_cell(committed, field, value):
    row, column = "guest-library-version", "kg54-64-plain-gcc"
    full = _all_measured(committed)
    doc = json.loads(json.dumps(full))
    doc["cells"][row][column][field] = value
    errors = validation_errors(doc)
    assert len(errors) == 1, errors
    assert f"cells/{row}/{column}/{field}: " in errors[0]
    assert build_matrix(doc) == full


def test_a_row_renamed_with_its_test_keeps_the_retired_cells_as_recorded(committed, monkeypatch):
    _rename_contract(monkeypatch, "guest-library-version", "guest-library-renamed")
    names = {"guest-library-version": "guest-library-renamed"}
    monkeypatch.setattr(kmodcov_matrix, "RENAMED_ROWS", names)
    rebuilt = build_matrix(json.loads(json.dumps(committed)))
    assert validation_errors(rebuilt) == []
    was = committed["cells"]["guest-library-version"]["kg54-64-gcc"]
    assert rebuilt["cells"]["guest-library-renamed"]["kg54-64-gcc"] == was


def _retired_data(monkeypatch, tmp_path, change) -> None:
    data = json.loads(kmodcov_matrix.RETIRED_PATH.read_text(encoding="utf-8"))
    change(next(e for e in data if e["id"] == "kg54-64-gcc"))
    path = tmp_path / "retired.json"
    path.write_text(json.dumps(data))
    monkeypatch.setattr(kmodcov_matrix, "RETIRED_PATH", path)


def test_a_retired_column_may_record_more_than_one_run(committed, monkeypatch, tmp_path):
    row = "guest-reset-zeroes"

    def second_run(entry):
        first = entry["measured"][0]
        later = {**first, "as_of": "2026-12-20", "nodeids": {row: first["nodeids"].pop(row)}}
        entry["measured"].append(later)

    _retired_data(monkeypatch, tmp_path, second_run)
    doc = json.loads(json.dumps(committed))
    doc["cells"][row]["kg54-64-gcc"]["as_of"] = "2026-12-20"
    assert validation_errors(doc) == []


@pytest.mark.parametrize("gap", ["measured", "nodeids"])
def test_a_retired_cell_no_run_records_is_an_error(committed, monkeypatch, tmp_path, gap):
    def remove(entry):
        (entry if gap == "measured" else entry["measured"][0]).pop(gap)

    _retired_data(monkeypatch, tmp_path, remove)
    errors = validation_errors(committed)
    assert len(errors) == 13
    assert all("kg54-64-gcc: measured, but" in e for e in errors), errors
