"""The findability study's reader tool: its paths, its scoring, its runs and its task set."""

from __future__ import annotations

import json
import os
import pathlib

import pytest

from scripts import docs_tree, findability
from scripts.check_docs_search import PREFIX
from tests._fixtures.paths import CHECKOUT_ROOT

ORIGIN = "http://127.0.0.1:8000"
DOCS = CHECKOUT_ROOT / "docs"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (f"{ORIGIN}{PREFIX}setup/host-scopes.html", "setup/host-scopes.html"),
        (f"{ORIGIN}{PREFIX}setup/host-scopes.html#the-rule", "setup/host-scopes.html#the-rule"),
        (f"{PREFIX}cli/cov/get.html", "cli/cov/get.html"),
        (f"{ORIGIN}{PREFIX}", "index.html"),
        (f"{ORIGIN}{PREFIX}cli/", "cli/index.html"),
        ("https://pagefind.app/", None),
        (f"{ORIGIN}/elsewhere/page.html", None),
        (None, None),
    ],
)
def test_site_path_keeps_only_pages_of_the_site(url: str | None, expected: str | None) -> None:
    assert findability.site_path(url, ORIGIN) == expected


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        ("setup/host-scopes.html#the-rule", "setup/host-scopes"),
        ("/cli/cov/get.html", "cli/cov/get"),
        ("", "index"),
        ("cli/projects", "cli/projects"),
    ],
)
def test_page_key_drops_the_anchor_and_extension(page: str, expected: str) -> None:
    assert findability.page_key(page) == expected


@pytest.fixture
def site(tmp_path: pathlib.Path) -> pathlib.Path:
    root = tmp_path / "html"
    (root / "setup").mkdir(parents=True)
    (root / "_downloads").mkdir()
    (root / "index.html").write_text("home")
    (root / "setup" / "index.html").write_text("setup")
    (root / "setup" / "host-scopes.html").write_text("scopes")
    (root / "_downloads" / "example.zip").write_text("zip")
    (tmp_path / "outside.html").write_text("not the site")
    return root


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("setup/host-scopes.html", "setup/host-scopes.html"),
        ("setup/host-scopes.html#the-rule", "setup/host-scopes.html"),
        ("/setup/host-scopes.html", "setup/host-scopes.html"),
        ("", "index.html"),
        ("setup/", "setup/index.html"),
        ("setup/missing.html", None),
        ("../outside.html", None),
        ("setup/../../outside.html", None),
        ("_downloads/example.zip", None),
        ("setup/host-scopes", None),
        ("https://example.org/setup/host-scopes.html", None),
    ],
)
def test_only_a_built_page_inside_the_site_is_a_page(
    site: pathlib.Path, target: str, expected: str | None
) -> None:
    assert findability._normalise(site, target) == expected


def test_an_absolute_path_outside_the_site_is_not_a_page(site: pathlib.Path) -> None:
    outside = site.parent / "outside.html"
    assert findability._normalise(site, str(outside)) is None


TASK = {"id": "log-in-once", "ask": "?", "answers": ["setup/host-scopes"], "source": "#1"}


def _step(command: str, argument: str, **more: object) -> dict:
    return {"command": command, "argument": argument, **more}


def test_an_answer_among_the_tasks_pages_is_found() -> None:
    trail = [
        _step("search", "log in once", area=None, results=["cli/index.html"]),
        _step("open", "setup/index.html", offset=0, links=["setup/host-scopes.html#x"]),
        _step("open", "setup/host-scopes.html#one-connection", offset=0),
        _step("answer", "setup/host-scopes.html"),
    ]
    got = findability.score_task(TASK, trail)
    assert got["verdict"] == "found"
    assert got["steps"] == 3
    assert got["first_surfaced"] == 2
    assert got["opened"] == ["setup/index", "setup/host-scopes"]
    assert got["searches"] == ["log in once"]
    assert got["over_limit"] is False


def test_the_sidebar_does_not_count_as_surfacing_an_answer() -> None:
    trail = [_step("open", "index.html", offset=0, nav=["setup/host-scopes.html"])]
    assert findability.score_task(TASK, trail)["first_surfaced"] is None


def test_reading_on_in_an_open_page_is_not_a_step() -> None:
    trail = [
        _step("open", "setup/index.html", offset=0),
        _step("open", "setup/index.html", offset=6000),
        _step("open", "setup/index.html", offset=12000),
        _step("answer", "setup/host-scopes.html"),
    ]
    got = findability.score_task(TASK, trail)
    assert got["steps"] == 1
    assert got["opened"] == ["setup/index"]


def test_an_answer_elsewhere_is_wrong_and_no_answer_is_gave_up() -> None:
    wrong = findability.score_task(TASK, [_step("answer", "cli/test/index.html")])
    assert wrong["verdict"] == "wrong"
    assert findability.score_task(TASK, [_step("search", "login")])["verdict"] == "gave up"


def test_the_first_answer_counts_and_a_refused_one_does_not() -> None:
    trail = [
        _step("answer", "nope.html", refused=True),
        _step("answer", "setup/host-scopes.html"),
        _step("answer", "cli/index.html"),
        _step("open", "cli/index.html", offset=0),
    ]
    got = findability.score_task(TASK, trail)
    assert (got["verdict"], got["steps"]) == ("found", 1)


def test_a_reader_past_the_command_limit_is_marked() -> None:
    trail = [_step("search", f"q{n}", area=None) for n in range(findability.COMMAND_LIMIT)]
    trail.append(_step("answer", "setup/host-scopes.html"))
    assert findability.score_task(TASK, trail)["over_limit"] is True


def test_a_task_with_no_trail_file_is_no_trail() -> None:
    assert findability.score_task(TASK, None)["verdict"] == "no trail"


def _write_trail(run: pathlib.Path, task_id: str, entries: list[dict]) -> None:
    (run / f"{task_id}.jsonl").write_text("".join(json.dumps(e) + "\n" for e in entries))


def test_a_run_table_scores_every_task(tmp_path: pathlib.Path) -> None:
    other = {"id": "copy-log", "ask": "?", "answers": ["cli/host/get"], "source": "#2"}
    _write_trail(
        tmp_path,
        "log-in-once",
        [
            _step("open", "setup/host-scopes.html", offset=0),
            _step("answer", "setup/host-scopes.html"),
        ],
    )
    _write_trail(tmp_path, "stray", [_step("search", "x", area=None)])
    out = findability.score_run([TASK, other], tmp_path)
    assert out.splitlines()[0] == "Warning: stray.jsonl is not a task's trail."
    assert (
        "1 of 2 found, 0 wrong, 0 gave up, 1 with no trail; 1 steps in all (0.5 per task)." in out
    )
    assert "| log-in-once | found | 1 | — | setup/host-scopes | setup/host-scopes | — |" in out
    assert "| copy-log | no trail | 0 | — | — | — | — |" in out


def test_a_missing_or_empty_run_is_an_error(tmp_path: pathlib.Path) -> None:
    with pytest.raises(findability.StudyError, match="no run directory"):
        findability.score_run([TASK], tmp_path / "missing")
    with pytest.raises(findability.StudyError, match="no trails"):
        findability.score_run([TASK], tmp_path)
    assert findability.main(["score", str(tmp_path / "missing")]) == 1


def test_prepare_writes_a_wrapper_per_task_and_a_listing(tmp_path: pathlib.Path) -> None:
    run = tmp_path / "run"
    wrappers = findability.prepare(run, [TASK], repo=pathlib.Path("/repo"))
    wrapper = (run / "log-in-once.sh").resolve()
    assert wrappers == [wrapper]
    assert os.access(wrapper, os.X_OK)
    body = wrapper.read_text()
    assert "cd /repo && " in body
    assert f"{findability.TRAIL_ENV}={(run / 'log-in-once.jsonl').resolve()} " in body
    assert body.rstrip().endswith('scripts/findability.py "$@"')
    assert "| log-in-once | ? |" in (run / "tasks.md").read_text()


def test_prepare_refuses_a_directory_that_holds_files(tmp_path: pathlib.Path) -> None:
    (tmp_path / "old.jsonl").write_text("{}\n")
    with pytest.raises(findability.StudyError, match="already holds files"):
        findability.prepare(tmp_path, [TASK])


def test_a_trail_line_is_written_only_when_the_trail_is_named(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(findability.TRAIL_ENV, raising=False)
    findability.record({"command": "search", "argument": "x"})
    trail = tmp_path / "t.jsonl"
    monkeypatch.setenv(findability.TRAIL_ENV, str(trail))
    findability.record({"command": "open", "argument": "cli/index.html", "offset": 0})
    assert [json.loads(line) for line in trail.read_text().splitlines()] == [
        {"command": "open", "argument": "cli/index.html", "offset": 0}
    ]


def test_an_answer_is_recorded_only_for_a_page(
    site: pathlib.Path, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trail = tmp_path / "t.jsonl"
    monkeypatch.setenv(findability.TRAIL_ENV, str(trail))
    assert findability.do_answer(site, "nope.html").startswith("No page")
    recorded = findability.do_answer(site, "/setup/host-scopes.html#x")
    assert recorded == "Answer recorded: setup/host-scopes.html"
    assert [json.loads(line) for line in trail.read_text().splitlines()] == [
        {"command": "answer", "argument": "nope.html", "refused": True},
        {"command": "answer", "argument": "setup/host-scopes.html"},
    ]


def _sub(url: str, locations: int) -> dict:
    return {"url": url, "title": url, "excerpt": "", "locations": locations}


def test_sub_results_drop_the_page_itself_and_keep_the_best_three_in_page_order() -> None:
    page = "/p.html"
    subs = [_sub(page, 9), _sub("#a", 1), _sub("#b", 5), _sub("#c", 2), _sub("#d", 7)]
    assert [s["url"] for s in findability.select_sub_results(page, subs)] == ["#b", "#c", "#d"]


def test_sub_results_keep_a_first_section_that_is_not_the_page() -> None:
    subs = [_sub("/p.html#top", 1), _sub("#a", 1)]
    kept = findability.select_sub_results("/p.html", subs)
    assert [s["url"] for s in kept] == ["/p.html#top", "#a"]


FOUND = {
    "unknownArea": False,
    "count": 12,
    "areas": ["Set up a project", "Reference"],
    "top": [
        {
            "url": f"{PREFIX}cli/cov/thresholds.html",
            "metaUrl": f"{PREFIX}cli/cov/thresholds.html",
            "title": "Report thresholds",
            "excerpt": "the <mark>cutoffs</mark> that color",
            "subs": [
                {
                    "url": f"{PREFIX}cli/cov/thresholds.html#x",
                    "title": "Defaults",
                    "excerpt": "default <mark>cutoffs</mark>",
                    "locations": 2,
                }
            ],
        }
    ],
}


def test_a_search_shows_pages_sections_and_the_areas() -> None:
    out, entry = findability.search_outcome("cutoffs", None, FOUND, ORIGIN)
    assert out.splitlines()[:5] == [
        'search "cutoffs": 12 pages match; showing 1.',
        "1. Report thresholds — cli/cov/thresholds.html",
        "   the **cutoffs** that color",
        "   - Defaults — cli/cov/thresholds.html#x",
        "     default **cutoffs**",
    ]
    assert out.endswith("Areas you can search within (--area): Set up a project, Reference")
    assert entry == {
        "command": "search",
        "argument": "cutoffs",
        "area": None,
        "results": ["cli/cov/thresholds.html", "cli/cov/thresholds.html#x"],
    }


def test_an_unknown_area_is_refused_with_the_areas_there_are() -> None:
    found = {"unknownArea": True, "count": 0, "areas": ["Reference"], "top": []}
    out, entry = findability.search_outcome("x", "coverage", found, ORIGIN)
    assert out == "No area 'coverage'. Areas you can search within: Reference"
    assert entry == {"command": "search", "argument": "x", "area": "coverage", "refused": True}


def test_an_open_page_shows_its_sidebar_and_pages_its_text() -> None:
    got = {
        "title": "Selecting hosts",
        "nav": [
            {"depth": 0, "title": "Start here", "url": None, "here": False, "collapsed": True},
            {
                "depth": 1,
                "title": "Overview",
                "url": f"{ORIGIN}{PREFIX}overview.html",
                "here": False,
                "collapsed": False,
            },
            {
                "depth": 0,
                "title": "Selecting hosts",
                "url": f"{ORIGIN}{PREFIX}setup/selecting-hosts.html",
                "here": True,
                "collapsed": False,
            },
        ],
        "toc": [],
        "text": "x" * (findability.TEXT_LIMIT + 10),
        "links": [
            {"title": "pytest", "url": "https://docs.pytest.org/"},
            {"title": "Host scopes", "url": f"{ORIGIN}{PREFIX}setup/host-scopes.html"},
            {"title": "example.zip", "url": f"{ORIGIN}{PREFIX}_downloads/example.zip"},
        ],
    }
    out, links, nav = findability.format_page("setup/selecting-hosts.html", got, ORIGIN)
    assert "- Start here [collapsed]" in out
    assert "  - Overview — overview.html" in out
    assert "- Selecting hosts — setup/selecting-hosts.html  <- you are here" in out
    assert f"[… more: open setup/selecting-hosts.html --offset {findability.TEXT_LIMIT}]" in out
    assert out.split("Links on the page:")[1].strip() == "- Host scopes — setup/host-scopes.html"
    assert links == ["setup/host-scopes.html"]
    assert nav == ["overview.html", "setup/selecting-hosts.html"]


def test_every_task_sits_in_the_file_of_its_first_answers_area() -> None:
    """One file per area, so pull requests adding tasks elsewhere never conflict (#1599)."""
    import tomli

    misplaced = [
        (path.name, task["id"], findability.task_area(task))
        for path in sorted(findability.TASKS_DIR.glob("*.toml"))
        for task in tomli.loads(path.read_text(encoding="utf-8")).get("task", [])
        if f"{findability.task_area(task)}.toml" != path.name
    ]
    assert misplaced == [], "move each task to the file of its area (scripts/findability_tasks/)"


def test_a_task_id_repeated_across_files_is_refused(tmp_path: pathlib.Path) -> None:
    entry = '[[task]]\nid = "dup"\nask = "?"\nanswers = ["{page}"]\nsource = "#1"\n'
    (tmp_path / "cli.toml").write_text(entry.format(page="cli/index"))
    (tmp_path / "setup.toml").write_text(entry.format(page="setup/index"))
    with pytest.raises(findability.StudyError, match=r"dup is in cli\.toml and setup\.toml"):
        findability.load_tasks(tmp_path)


def test_a_task_id_repeated_in_one_file_is_refused(tmp_path: pathlib.Path) -> None:
    entry = '[[task]]\nid = "dup"\nask = "?"\nanswers = ["cli/index"]\nsource = "#1"\n'
    (tmp_path / "cli.toml").write_text(entry + "\n" + entry)
    with pytest.raises(findability.StudyError, match=r"dup is twice in cli\.toml"):
        findability.load_tasks(tmp_path)


def test_a_directory_with_no_task_file_is_refused(tmp_path: pathlib.Path) -> None:
    with pytest.raises(findability.StudyError, match="no task file"):
        findability.load_tasks(tmp_path)


def test_the_area_files_are_read_as_one_set(tmp_path: pathlib.Path) -> None:
    entry = '[[task]]\nid = "{id}"\nask = "?"\nanswers = ["{page}"]\nsource = "#1"\n'
    (tmp_path / "start.toml").write_text(entry.format(id="b", page="installation"))
    (tmp_path / "cli.toml").write_text(entry.format(id="a", page="cli/index"))
    (tmp_path / "README.md").write_text("not a task file")
    assert [t["id"] for t in findability.load_tasks(tmp_path)] == ["a", "b"]


def test_every_task_names_pages_that_exist_and_has_a_unique_id() -> None:
    tasks = findability.load_tasks()
    ids = [t["id"] for t in tasks]
    assert len(ids) == len(set(ids)), "a task id is repeated"
    # A page that a renderer writes at build time is not in a clean checkout.
    rendered = {entry.output for entry in docs_tree.RENDERED}
    missing = [
        (t["id"], page)
        for t in tasks
        for page in t["answers"]
        if f"{page}.md" not in rendered
        and not any((DOCS / f"{page}{ext}").is_file() for ext in (".md", ".rst"))
    ]
    assert missing == [], f"task answers name pages the docs no longer have: {missing}"
    for task in tasks:
        assert task["ask"].strip(), task["id"]
        assert task["source"].strip(), task["id"]
        assert task["answers"], task["id"]


OTHER = {
    "id": "jump-host",
    "ask": "?",
    "answers": ["configuration/lab/hops-and-embedded"],
    "source": "#2",
}


@pytest.mark.parametrize(
    ("path", "page"),
    [
        ("docs/setup/host-scopes.md", "setup/host-scopes"),
        ("docs/cli/reservation/index.md", "cli/reservation/index"),
        ("docs/tasks.md", "tasks"),
        ("docs/index.rst", "index"),
        ("docs/glossary.md", "glossary"),
        ("docs/architecture/testing.md", None),
        ("docs/contributing.md", None),
        ("docs/setup/_static/shot.png", None),
        ("src/otto/cli.py", None),
    ],
)
def test_only_user_pages_are_studied(path: str, page: str | None) -> None:
    assert findability.doc_page(path) == page


def test_a_branch_runs_the_tasks_whose_answer_pages_it_changed() -> None:
    tasks, uncovered = findability.pick_tasks(
        [TASK, OTHER], added=[], changed=["setup/host-scopes", "cli/dry-run"]
    )
    assert tasks == [TASK]
    assert uncovered == ["cli/dry-run"]


def test_a_new_page_no_task_answers_is_refused() -> None:
    with pytest.raises(findability.StudyError, match="cli/new-page"):
        findability.pick_tasks([TASK], added=["cli/new-page"], changed=[])


def test_the_cli_topics_page_needs_no_task_and_takes_the_cli_tasks() -> None:
    cov = {**OTHER, "id": "daemon", "answers": ["cli/cov/long-running"]}
    tasks, _ = findability.pick_tasks([TASK, cov], added=["cli/topics"], changed=[])
    assert tasks == [cov]


def test_a_new_page_with_its_task_runs_it() -> None:
    new = {**OTHER, "answers": ["cli/new-page"]}
    tasks, _ = findability.pick_tasks([TASK, new], added=["cli/new-page"], changed=[])
    assert tasks == [new]


def test_tasks_picked_by_id_and_an_unknown_id_refused() -> None:
    assert findability.pick_tasks([TASK, OTHER], ids=["jump-host"]) == ([OTHER], [])
    with pytest.raises(findability.StudyError, match="no-such-task"):
        findability.pick_tasks([TASK], ids=["no-such-task"])


def test_no_selection_runs_every_task() -> None:
    assert findability.pick_tasks([TASK, OTHER]) == ([TASK, OTHER], [])


def test_score_counts_only_the_tasks_the_run_prepared(tmp_path: pathlib.Path) -> None:
    findability.prepare(tmp_path, [TASK], repo=pathlib.Path("/repo"))
    _write_trail(tmp_path, "log-in-once", [_step("answer", "setup/host-scopes.html")])
    table = findability.score_run([TASK, OTHER], tmp_path)
    assert table.startswith("1 of 1 found")
    assert "jump-host" not in table


def test_name_status_lines_are_read_into_added_changed_and_site_wide() -> None:
    lines = [
        "A\tdocs/cli/new.md",
        "M\tdocs/setup/host-scopes.md",
        "D\tdocs/cli/gone.md",
        "R100\tdocs/cli/old.md\tdocs/cli/renamed.md",
        "T\tdocs/use/joining.md",
        "M\tdocs/architecture/testing.md",
        "",
    ]
    assert findability.parse_name_status(lines) == (
        ["cli/new"],
        ["setup/host-scopes", "cli/renamed", "use/joining"],
        False,
    )


@pytest.mark.parametrize(
    "line",
    [
        "M\tdocs/conf.py",
        "A\tdocs/_templates/partials/search.html",
        "M\tdocs/_static/termynal-init.js",
        "M\tdocs/_ext/otto_api.py",
        "M\tscripts/docs_search.py",
    ],
)
def test_a_site_wide_input_makes_the_branch_a_restructure(line: str) -> None:
    assert findability.parse_name_status([line])[2] is True


def test_a_restructure_runs_every_task() -> None:
    assert findability.pick_tasks([TASK, OTHER], added=[], changed=[], whole=True) == (
        [TASK, OTHER],
        [],
    )


def test_a_section_index_takes_its_sections_tasks() -> None:
    tasks, uncovered = findability.pick_tasks([TASK, OTHER], added=[], changed=["setup/index"])
    assert tasks == [TASK]
    assert uncovered == []


@pytest.mark.parametrize("page", ["index", "tasks", "overview"])
def test_a_page_every_reader_passes_takes_the_whole_set(page: str) -> None:
    assert findability.pick_tasks([TASK, OTHER], added=[], changed=[page])[0] == [TASK, OTHER]


def test_a_new_index_page_needs_no_task_of_its_own() -> None:
    tasks, _ = findability.pick_tasks([TASK, OTHER], added=["configuration/lab/index"], changed=[])
    assert tasks == [OTHER]
