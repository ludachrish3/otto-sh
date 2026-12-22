"""The fixture report is consumed by the browser suite AND the docs-media
screenshot — it must render hermetically and deterministically.

Since Task 8's reporter swap the fixture renders the SPA (SpaRenderer), so
these pins read the emitted ``cov_data/`` JSON chunks directly rather than
Jinja-era HTML strings — the browser suite (``tests/e2e/cov/report_browser``)
is what pins the resulting DOM.
"""

import json

from otto.coverage.store.model import CoverageStore
from tests._fixtures._report_fixture import build_fixture_report


def _index_payload(report_dir):
    text = (report_dir / "cov_data" / "index.js").read_text()
    return json.loads(text[len("window.__OTTO_COV__ = ") : -2])


def _file_chunk(report_dir, chunk_name):
    text = (report_dir / "cov_data" / "files" / f"{chunk_name}.js").read_text()
    return json.loads(text[len("window.__OTTO_COV_FILE__(") : -3])


def _find_file(node, name):
    for f in node["files"]:
        if f["name"] == name:
            return f
    for d in node["dirs"]:
        found = _find_file(d, name)
        if found is not None:
            return found
    return None


def test_fixture_report_renders(tmp_path, hermetic_covapp_bundle):
    report_dir = build_fixture_report(tmp_path)
    assert (report_dir / "index.html").exists()
    assert (report_dir / "dist" / "covapp.js").exists()

    payload = _index_payload(report_dir)
    assert payload["report_title"] == "otto example product"
    assert payload["tier_order"] == ["system", "unit", "manual", "bench"]

    # product/main.c, product/utils.c, lib/ring.c — one chunk per file.
    file_pages = list((report_dir / "cov_data" / "files").glob("*.js"))
    assert len(file_pages) == 3


def test_fixture_report_has_branch_pills(tmp_path):
    report_dir = build_fixture_report(tmp_path)
    payload = _index_payload(report_dir)
    main_node = _find_file(payload["tree"], "main.c")
    chunk = _file_chunk(report_dir, main_node["chunk"])

    # main.c line 4 (`if (a > 0 && b > 0)`) carries all three branch pill
    # states: taken, not-taken, unreachable.
    branches = chunk["lines"]["4"]["branches"]
    assert len(branches) == 3
    taken, not_taken, unreachable = branches
    assert taken["hits"] == {"system": 4, "unit": 8}
    assert taken["reachable"] == {"system": True, "unit": True}
    assert not_taken["hits"] == {}
    assert not_taken["reachable"] == {"system": True, "unit": True}
    assert unreachable["hits"] == {}
    assert unreachable["reachable"] == {"system": False, "unit": False}
    # Only the taken branch is credited, to the run of each tier that took it.
    ids = {r["label"]: str(r["id"]) for r in payload["runs"]}
    assert taken["run"] == {ids["router-a/firmware"]: 4, ids["ci-01/firmware"]: 8}
    assert "run" not in not_taken
    assert "run" not in unreachable
    assert main_node["stats"]["branches"] == {
        "total": 3,
        "hit": 1,
        "per_tier": {"system": 1, "unit": 1, "manual": 0, "bench": 0},
        "tier_sets": {"0+1": 1},
        "ctx_tier_sets": {"router-a/firmware": {"0": 1}, "ci-01/firmware": {"1": 1}},
        "product_tier_sets": {"firmware": {"0+1": 1}},
        "ctx_product_tier_sets": {},
    }


def test_ring_c_branches_agree_with_its_lines(tmp_path):
    """lib/ring.c's story: the system run takes push/pop's happy paths
    five times each, the unit view takes only their early returns, once
    each. Each check's branch 0 (fall-through) must then be system-only
    and branch 1 (early return) unit-only, and every line's tier set must
    follow — no tier credits a branch without the line it leads to."""
    report_dir = build_fixture_report(tmp_path)
    store = CoverageStore.load(path=report_dir / "store.json")
    (ring,) = [fr for fr in store.files() if fr.path.name == "ring.c"]
    hit_by = {
        tier: sorted(n for n, rec in ring.lines.items() if rec.hits.is_hit(tier))
        for tier in ("system", "unit")
    }
    assert hit_by == {
        "system": [8, 9, 12, 13, 16, 17, 20, 21],
        "unit": [8, 9, 10, 16, 17, 18],
    }
    for check in (9, 17):
        fall_through, early_return = ring.lines[check].branches
        assert fall_through.hits.to_dict() == {"system": 5}
        assert early_return.hits.to_dict() == {"unit": 1}

    ring_node = _find_file(_index_payload(report_dir)["tree"], "ring.c")
    assert ring_node["stats"]["branches"] == {
        "total": 4,
        "hit": 4,
        "per_tier": {"system": 2, "unit": 2, "manual": 0, "bench": 0},
        "tier_sets": {"0": 2, "1": 2},
        "ctx_tier_sets": {"router-b/agent": {"0": 2}, "ci-01/agent": {"1": 2}},
        "product_tier_sets": {"agent": {"0": 2, "1": 2}},
        "ctx_product_tier_sets": {},
    }
    ids = {r.label: r.id for r in store.runs}
    for check in (9, 17):
        fall_through, early_return = ring.lines[check].branches
        assert fall_through.run_hits == {ids["router-b/agent"]: 5}
        assert early_return.run_hits == {ids["ci-01/agent"]: 1}


def test_display_paths_are_short_and_deterministic(tmp_path):
    """The builder renders with prefix=base_dir — the screenshot and the
    browser pins both rely on the exact strings product/main.c|utils.c."""
    report_dir = build_fixture_report(tmp_path)
    payload = _index_payload(report_dir)
    main_node = _find_file(payload["tree"], "main.c")
    utils_node = _find_file(payload["tree"], "utils.c")
    assert main_node["path"] == "product/main.c"
    assert utils_node["path"] == "product/utils.c"

    index_text = (report_dir / "cov_data" / "index.js").read_text()
    assert str(tmp_path) not in index_text

    main_chunk = _file_chunk(report_dir, main_node["chunk"])
    assert main_chunk["path"] == "product/main.c"
    assert str(tmp_path) not in json.dumps(main_chunk)


class TestRunTable:
    """spec §10: three system runs, one ``<host>/<product>`` context each,
    two unit runs, and two manual runs (one fully revoked, one aging +
    dirty-remapped)."""

    def _runs(self, tmp_path):
        report_dir = build_fixture_report(tmp_path)
        payload = _index_payload(report_dir)
        return payload["runs"]

    def test_nightly_full_is_three_product_contexts(self, tmp_path):
        """Three runs: firmware on router-a and router-b, plus agent on
        router-b — two hosts, one carrying two products, so three contexts."""
        runs = self._runs(tmp_path)
        nightly = [r for r in runs if r["tier"] == "system"]
        assert [(r["label"], r["host"], r["product"], r["source"]) for r in nightly] == [
            ("router-a/firmware", "router-a", "firmware", "run"),
            ("router-b/firmware", "router-b", "firmware", "run"),
            ("router-b/agent", "router-b", "agent", "run"),
        ]

    def test_products_span_every_run(self, tmp_path):
        report_dir = build_fixture_report(tmp_path)
        payload = _index_payload(report_dir)
        assert payload["products"] == ["agent", "bootloader", "firmware"]
        assert all(r["product"] for r in payload["runs"])

    def test_unit_harvest_run(self, tmp_path):
        runs = self._runs(tmp_path)
        (unit_run,) = [r for r in runs if r["label"] == "ci-01/firmware"]
        assert unit_run["tier"] == "unit"
        assert unit_run["host"] == "ci-01"
        (agent_unit,) = [r for r in runs if r["label"] == "ci-01/agent"]
        assert agent_unit["tier"] == "unit"
        assert (agent_unit["host"], agent_unit["product"]) == ("ci-01", "agent")

    def test_smoke_old_run_is_fully_revoked(self, tmp_path):
        report_dir = build_fixture_report(tmp_path)
        payload = _index_payload(report_dir)
        (smoke_run,) = [r for r in payload["runs"] if r["label"] == "bench-3/bootloader"]
        contrib = payload["run_contrib"][str(smoke_run["id"])]
        assert contrib == {"lines": 0, "revoked": 1, "files": []}

    def test_field_bring_up_run_is_aging_and_dirty_remapped(self, tmp_path):
        runs = self._runs(tmp_path)
        (field_run,) = [r for r in runs if r["label"] == "bench-7/bootloader"]
        assert field_run["tier"] == "manual"
        assert field_run["aging"] is True
        assert field_run["dirty_remap"] is True
        assert field_run["ticket"] == "FW-1188"
        assert field_run["tester"] == {"name": "M. Reyes"}
        # every run needs plausible board/host/labs/captured_at/base_commit
        for run in runs:
            assert run["board"]
            assert run["host"]
            assert run["labs"]
            assert run["captured_at"]
            assert run["base_commit"]


class TestRowStates:
    """Every row-precedence state (Global Constraints) is reachable from
    this one fixture, on main.c's file chunk."""

    def _main_chunk(self, tmp_path):
        report_dir = build_fixture_report(tmp_path)
        payload = _index_payload(report_dir)
        main_node = _find_file(payload["tree"], "main.c")
        return payload, _file_chunk(report_dir, main_node["chunk"])

    def test_covered_line_has_a_tier_hit(self, tmp_path):
        _, chunk = self._main_chunk(tmp_path)
        assert chunk["lines"]["4"]["hits"]["system"] == 4

    def test_stale_line_is_fully_revoked_no_hits(self, tmp_path):
        payload, chunk = self._main_chunk(tmp_path)
        line = chunk["lines"]["6"]
        assert line["state"] == "stale"
        assert line["hits"] == {}
        (smoke_run,) = [r for r in payload["runs"] if r["label"] == "bench-3/bootloader"]
        assert line["stale_run"] == [smoke_run["id"]]

    def test_aging_line_has_run_credit_but_no_tier_hit(self, tmp_path):
        """Row precedence puts a tier hit ahead of aging/stale — the aging
        line must have NO per-tier hits (else it would render as its
        tier's color, not aging), only a `run` credit."""
        payload, chunk = self._main_chunk(tmp_path)
        line = chunk["lines"]["9"]
        assert line["state"] == "aging"
        assert line["hits"] == {}
        (field_run,) = [r for r in payload["runs"] if r["label"] == "bench-7/bootloader"]
        assert line["run"] == {str(field_run["id"]): 3}

    def test_utils_c_has_one_excluded_line(self, tmp_path):
        report_dir = build_fixture_report(tmp_path)
        payload = _index_payload(report_dir)
        utils_node = _find_file(payload["tree"], "utils.c")
        chunk = _file_chunk(report_dir, utils_node["chunk"])
        assert chunk["excluded"] == [6]
        assert utils_node["stats"]["flags"]["excluded"] == 1


def test_line_pct_counts_pin_utils_c_below_main_c(tmp_path):
    """main.c now carries a stale + an aging line, plus (Task 12) a bench
    really-hit line (1) and a bench asserted-only line (2) — 11 lines
    total, 9 hit (line 2 counts as hit by default: an asserted line still
    has a real `hits` entry, it's just override-sourced) — still higher
    than utils.c's 50%, preserving the numeric-sort ordering the browser
    suite pins (utils.c sorts first ascending). `per_tier["bench"]` is 2
    (lines 1 and 2 both carry a bench hit); `asserted_per_tier["bench"]`
    is 1 and `asserted_only` is 1 — line 2 is the only line whose sole
    real evidence, in every tier that hit it, is override-sourced."""
    report_dir = build_fixture_report(tmp_path)
    payload = _index_payload(report_dir)
    main_node = _find_file(payload["tree"], "main.c")
    utils_node = _find_file(payload["tree"], "utils.c")
    assert main_node["stats"]["lines"] == {
        "total": 11,
        "hit": 9,
        "per_tier": {"system": 6, "unit": 4, "manual": 0, "bench": 2},
        "asserted_per_tier": {"system": 0, "unit": 0, "manual": 0, "bench": 1},
        "asserted_only": 1,
        "tier_sets": {"0": 3, "0+1": 3, "1": 1, "3": 1, "3*": 1},
        "ctx_tier_sets": {
            "router-a/firmware": {"0": 3},
            "ci-01/firmware": {"1": 4},
            "router-b/firmware": {"0": 3},
            "bench-7/bootloader": {"2": 1},
        },
        "product_tier_sets": {"firmware": {"0+1": 3, "1": 1, "0": 3}, "bootloader": {"2": 1}},
        "ctx_product_tier_sets": {},
    }
    assert utils_node["stats"]["lines"] == {
        "total": 2,
        "hit": 1,
        "per_tier": {"system": 0, "unit": 1, "manual": 0, "bench": 0},
        "asserted_per_tier": {"system": 0, "unit": 0, "manual": 0, "bench": 0},
        "asserted_only": 0,
        "tier_sets": {"1": 1},
        "ctx_tier_sets": {"ci-01/firmware": {"1": 1}},
        "product_tier_sets": {"firmware": {"1": 1}},
        "ctx_product_tier_sets": {},
    }


def test_fixture_functions_cover_both_pill_states(tmp_path):
    report_dir = build_fixture_report(tmp_path)
    store = CoverageStore.load(path=report_dir / "store.json")
    by_name = {fn.name: fn for fr in store.files() for fn in fr.functions.values()}
    assert by_name["checked_add"].start_line == 3
    assert by_name["checked_add"].end_line == 8
    assert by_name["checked_add"].hits.is_hit()
    assert by_name["main"].start_line == 10
    assert by_name["double_it"].hits.is_hit()
    assert not by_name["never_called"].hits.is_hit()
    assert not by_name["untested"].hits.is_hit()
