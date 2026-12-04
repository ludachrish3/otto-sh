"""A findability study's reader: search the built docs site and open its pages, nothing else.

A findability study (docs/contributing.md, "Measuring findability") gives a
small-model reader a real task and this tool, and asks it to find the page that
answers. The tool shows only what a person on the published site sees:

- ``search QUERY [--area AREA]``: the site's own Pagefind search, as the header's
  search box runs it, with up to three sections per page, picked as the box
  picks them.
- ``open PAGE [--offset N]``: one page's title, its sidebar, its own table of
  contents, its text and its links. The sidebar is what that page ships: the
  theme puts the page's own branch in full and the other sections to one or two
  levels. A section that starts collapsed is marked; a click expands it in
  place, so its entries are shown too. ``--offset`` reads on in a long page.
- ``answer PAGE``: the page the reader settles on. It ends the task.

PAGE is a site path such as ``setup/host-scopes.html``, with or without an
``#anchor``; the home page is ``index.html``. A path that is not a page of the
built site is refused. Every reader command runs against ``docs/_build/html``
by default, served over HTTP under the stable docs' path, because the search
cannot run from disk.

When ``FINDABILITY_TRAIL`` names a file, every reader command appends one JSON
line to it: the command, its argument, and what it put in front of the reader,
split into search ``results``, page ``links`` and the sidebar's ``nav``. The
trail, not the reader's own account, is what a study counts.

Three commands are for the person running a study:

- ``prepare RUN [--changed BASE | --task ID ...]``: make the run directory,
  with one wrapper per task of :data:`TASKS_DIR` (``RUN/<task id>.sh``, which
  runs this tool with that task's trail) and ``RUN/tasks.md`` listing each
  task's question and wrapper. ``--changed BASE`` takes only the tasks whose
  answer pages the branch added or changed since BASE (a section's index or
  ``cli/topics`` takes its directory's tasks; the home page, ``tasks`` and
  ``overview``, or a change to the site's navigation, theme or search, take
  the whole set), and refuses a new page, other than an index or
  ``cli/topics``, that no task answers; ``--task`` names tasks by id.
- ``score RUN``: read the trails of the tasks the run prepared and print its
  table: per task, whether
  the answer was one of the task's pages, the steps it took, the first step
  that put an answer page in front of the reader, the pages it opened and its
  searches.
- ``check``: a smoke check of the tool against the built site, the procedure's
  first step: the home page has a sidebar and a search finds pages.

Usage: ``uv run python scripts/findability.py search "coverage threshold"``.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from scripts.check_docs_search import PREFIX, served_site  # noqa: E402 -- path set up above
from scripts.docs_search import INDEX_DIR  # noqa: E402
from scripts.docs_tree import SOURCE_SUFFIXES  # noqa: E402

DEFAULT_SITE = REPO_ROOT / "docs" / "_build" / "html"
TASKS_DIR = REPO_ROOT / "scripts" / "findability_tasks"
"""One ``<area>.toml`` per docs area; its ``README.md`` says which task goes where."""
# The pages a reader comes to the site for; maintainer pages (architecture/,
# api/, contributing, release notes) are not studied.
USER_SECTIONS = ("setup/", "configuration/", "cli/", "extend/", "use/")
USER_TOP_PAGES = ("index", "tasks", "installation", "overview", "glossary")
# Pages every reader passes through: a change to one may move any task.
WHOLE_SET_PAGES = ("index", "tasks", "overview")
# Inputs that shape every page's navigation, theme or search: a change to one
# is a restructure.
SITE_WIDE_INPUTS = (
    "docs/conf.py",
    "docs/_templates/",
    "docs/_static/",
    "docs/_ext/",
    "scripts/docs_search.py",
    "scripts/check_docs_search.py",
)
TRAIL_ENV = "FINDABILITY_TRAIL"
SEARCH_RESULTS = 8
"""How many pages a search shows: about what fits a reader's first screen."""
SUB_RESULTS = 3
"""Sections shown under each page, as the search box's ``max-sub-results``."""
TEXT_LIMIT = 6000
"""Characters of a page's text ``open`` shows at once; ``--offset`` reads on."""
COMMAND_LIMIT = 12
"""Commands a reader may run on one task, ``answer`` included (the study's prompt)."""

_NO_TERMINAL_ANIMATION = """
window.IntersectionObserver = class {
  observe() {} unobserve() {} disconnect() {} takeRecords() { return []; }
};
"""
"""Keep the docs' terminal blocks from starting to type.

``docs/_static/termynal-init.js`` starts a ``[data-termynal]`` block when it
scrolls into view, clears it and types its lines back in over time. Unstarted,
a block holds every line, which is what a person sees once it has typed out.
"""

_SEARCH_JS = """
async ([bundle, base, query, area, limit]) => {
  const pf = await import(bundle + "pagefind.js");
  await pf.options({ baseUrl: base });
  const areas = Object.keys((await pf.filters()).area || {});
  if (area && !areas.includes(area)) return { unknownArea: true, areas, count: 0, top: [] };
  const found = await pf.search(query, area ? { filters: { area } } : {});
  const top = await Promise.all(found.results.slice(0, limit).map((r) => r.data()));
  return {
    unknownArea: false,
    count: found.results.length,
    areas,
    top: top.map((d) => ({
      url: d.url, metaUrl: (d.meta && d.meta.url) || d.url, title: d.meta.title,
      excerpt: d.excerpt,
      subs: (d.sub_results || []).map((s) => ({
        url: s.url, title: s.title, excerpt: s.excerpt, locations: (s.locations || []).length,
      })),
    })),
  };
}
"""

_OPEN_JS = """
() => {
  const text = (el) => (el ? el.textContent.replace(/\\s+/g, " ").trim() : "");
  const walk = (ul, depth, out) => {
    if (!ul) return;
    for (const li of ul.children) {
      if (li.tagName !== "LI") continue;
      const a = li.querySelector(
        ":scope > a.md-nav__link, :scope > div.md-nav__container > a.md-nav__link");
      const label = li.querySelector(":scope > label.md-nav__link");
      const sub = li.querySelector(":scope > nav.md-nav:not(.md-nav--secondary)");
      out.push({
        depth, title: text(a || label), url: a ? a.href : null,
        here: !!a && a.classList.contains("md-nav__link--active"),
        collapsed: !!sub && sub.getAttribute("aria-expanded") !== "true",
      });
      if (sub) walk(sub.querySelector(":scope > ul"), depth + 1, out);
    }
  };
  const nav = [];
  walk(document.querySelector("nav.md-nav--primary > ul"), 0, nav);
  const tocLinks = ".md-sidebar--secondary nav.md-nav--secondary a.md-nav__link";
  const toc = [...document.querySelectorAll(tocLinks)]
    .map((a) => ({ title: text(a), url: a.href }));
  const body = document.querySelector("[data-pagefind-body]");
  const seen = new Set();
  const links = [];
  for (const a of body ? body.querySelectorAll("a[href]") : []) {
    if (a.classList.contains("headerlink")) continue;
    const t = text(a);
    if (!t || seen.has(a.href)) continue;
    seen.add(a.href);
    links.push({ title: t, url: a.href });
  }
  const title = document.title.replace(/ - otto [^ ]* documentation$/, "");
  return { title, nav, toc, text: body ? body.innerText.replace(/¶/g, "") : "", links };
}
"""


class StudyError(Exception):
    """A study command cannot run as asked: a missing run, an occupied directory."""


def site_path(url: str | None, origin: str) -> str | None:
    """Return *url* as a site path (``setup/x.html#a``), or ``None`` when it leaves the site.

    The site is served at ``origin + PREFIX``; Pagefind returns root-relative
    URLs under :data:`PREFIX`, the browser returns absolute ones.
    """
    if url is None:
        return None
    parsed = urlparse(url)
    if parsed.scheme and f"{parsed.scheme}://{parsed.netloc}" != origin:
        return None
    if not parsed.path.startswith(PREFIX):
        return None
    path = parsed.path[len(PREFIX) :] or "index.html"
    if path.endswith("/"):
        path += "index.html"
    return path + (f"#{parsed.fragment}" if parsed.fragment else "")


def page_key(page: str) -> str:
    """Return the page a site path names, without its anchor or ``.html``: ``setup/host-scopes``."""
    path = page.split("#", 1)[0].strip("/") or "index.html"
    return path.removesuffix(".html")


def _normalise(site: Path, target: str) -> str | None:
    """Return the built page *target* names, as a site path without its anchor, or ``None``.

    A leading ``/`` and an ``#anchor`` are dropped, and ``""`` or a directory
    means its ``index.html``. The result must be an ``.html`` file inside
    *site*: a URL, an absolute path, a ``..`` out of the site, a download or
    an image is not a page, so it is ``None``.
    """
    raw = target.strip()
    if urlparse(raw).scheme:
        return None
    path = raw.split("#", 1)[0].lstrip("/")
    if not path or path.endswith("/"):
        path += "index.html"
    if not path.endswith(".html"):
        return None
    root = site.resolve()
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root) or not resolved.is_file():
        return None
    return resolved.relative_to(root).as_posix()


def _is_page_link(page: str) -> bool:
    return page.split("#", 1)[0].endswith(".html")


def _strip_marks(excerpt: str) -> str:
    return excerpt.replace("<mark>", "**").replace("</mark>", "**")


def select_sub_results(page_url: str, subs: list[dict], limit: int = SUB_RESULTS) -> list[dict]:
    """Return the sections the search box shows under one page, as Pagefind's UI picks them.

    The first section is dropped when it is the page itself. Of the rest, past
    *limit* the ones with the most matches (``locations``) are kept, in the
    page's own order.
    """
    rest = subs[1:] if subs and subs[0]["url"] == page_url else subs
    if len(rest) <= limit:
        return rest
    keep = {s["url"] for s in sorted(rest, key=lambda s: s["locations"], reverse=True)[:limit]}
    return [s for s in rest if s["url"] in keep]


def format_search(query: str, area: str | None, found: dict, origin: str) -> tuple[str, list[str]]:
    """Return the text a search shows, and the pages and sections it listed."""
    head = f'search "{query}"' + (f" in area {area!r}" if area else "")
    lines = [f"{head}: {found['count']} pages match; showing {len(found['top'])}."]
    results: list[str] = []
    for n, hit in enumerate(found["top"], 1):
        page = site_path(hit["url"], origin) or hit["url"]
        results.append(page)
        lines += [f"{n}. {hit['title']} — {page}", f"   {_strip_marks(hit['excerpt'])}"]
        for sub in select_sub_results(hit.get("metaUrl", hit["url"]), hit["subs"]):
            where = site_path(sub["url"], origin) or sub["url"]
            results.append(where)
            lines.append(f"   - {sub['title']} — {where}")
            if sub.get("excerpt"):
                lines.append(f"     {_strip_marks(sub['excerpt'])}")
    lines.append("Areas you can search within (--area): " + ", ".join(found["areas"]))
    return "\n".join(lines), results


def search_outcome(query: str, area: str | None, found: dict, origin: str) -> tuple[str, dict]:
    """Return what a search shows the reader, and its trail entry.

    An area the site does not have is refused with the list of the areas it
    has, as the search box offers only those.
    """
    entry = {"command": "search", "argument": query, "area": area}
    if found["unknownArea"]:
        areas = ", ".join(found["areas"])
        return f"No area {area!r}. Areas you can search within: {areas}", {**entry, "refused": True}
    out, results = format_search(query, area, found, origin)
    return out, {**entry, "results": results}


def format_page(
    page: str, got: dict, origin: str, *, offset: int = 0
) -> tuple[str, list[str], list[str]]:
    """Return the text ``open`` shows, the page links in its body, and its sidebar's pages."""
    nav: list[str] = []
    lines = [f"# {got['title']}", f"page: {page}", "", "Navigation (sidebar):"]
    for item in got["nav"]:
        target = site_path(item["url"], origin)
        mark = (
            "  <- you are here" if item["here"] else (" [collapsed]" if item["collapsed"] else "")
        )
        where = f" — {target}" if target else ""
        lines.append(f"{'  ' * item['depth']}- {item['title']}{where}{mark}")
        if target:
            nav.append(target)
    if got["toc"]:
        lines += ["", "On this page:"]
        lines += [f"- {t['title']} — {site_path(t['url'], origin) or t['url']}" for t in got["toc"]]
    text = got["text"]
    chunk = text[offset : offset + TEXT_LIMIT]
    lines += [
        "",
        f"Page text (characters {offset} to {offset + len(chunk)} of {len(text)}):",
        chunk,
    ]
    if offset + len(chunk) < len(text):
        lines.append(f"[… more: open {page} --offset {offset + len(chunk)}]")
    links = [(lk["title"], site_path(lk["url"], origin)) for lk in got["links"]]
    links = [(t, p) for t, p in links if p and _is_page_link(p)]
    if links:
        lines += ["", "Links on the page:"]
        lines += [f"- {t} — {p}" for t, p in links]
    return "\n".join(lines), [p for _, p in links], nav


def task_area(task: dict) -> str:
    """Return the area file a task belongs in: its first answer page's section.

    A top-level page (``installation``, ``tasks``, ...) is in ``start``.
    """
    first = task["answers"][0]
    return first.split("/")[0] if "/" in first else "start"


def load_tasks(directory: Path = TASKS_DIR) -> list[dict]:
    """Return the task set: each task's ``id``, ``ask``, ``answers`` and ``source``.

    Every ``*.toml`` in *directory* is read, in name order. Raises
    :class:`StudyError` when there is no task file, and when two tasks share
    an id, in one file or two.
    """
    import tomli

    paths = sorted(directory.glob("*.toml"))
    if not paths:
        raise StudyError(f"no task file (*.toml) in {directory}")
    tasks: list[dict] = []
    seen: dict[str, str] = {}
    for path in paths:
        for task in tomli.loads(path.read_text(encoding="utf-8")).get("task", []):
            where = seen.get(task["id"])
            if where == path.name:
                raise StudyError(f"task {task['id']} is twice in {path.name}")
            if where:
                raise StudyError(f"task {task['id']} is in {where} and {path.name}")
            seen[task["id"]] = path.name
            tasks.append(task)
    return tasks


def score_task(task: dict, trail: list[dict] | None) -> dict:
    """Score one task's *trail*; ``None`` means the task has no trail file at all.

    The verdict is ``found`` when the reader's answer is one of the task's
    pages, ``wrong`` when it answered another page, ``gave up`` when it never
    answered, and ``no trail`` when nothing was recorded for the task. Steps
    count each command before the answer, except reading on in a page already
    open (``open`` with an offset). *first surfaced* is the first step whose
    search results or page links held an answer page; the sidebar does not
    count, since every page shows it. *over limit* is set when the reader ran
    more than :data:`COMMAND_LIMIT` commands.
    """
    if trail is None:
        return {
            "id": task["id"], "verdict": "no trail", "answer": "", "steps": 0,
            "first_surfaced": None, "opened": [], "searches": [], "over_limit": False,
        }  # fmt: skip
    answers = set(task["answers"])
    steps = 0
    commands = 0
    first: int | None = None
    opened: list[str] = []
    searches: list[str] = []
    answer = None
    for entry in trail:
        commands += 1
        if entry["command"] == "answer" and not entry.get("refused"):
            answer = entry["argument"]
            break
        key = page_key(entry["argument"]) if entry["command"] == "open" else None
        if key is not None and entry.get("offset", 0) > 0 and key in opened:
            continue
        steps += 1
        if key is not None and not entry.get("refused") and key not in opened:
            opened.append(key)
        if entry["command"] == "search":
            area = entry.get("area")
            searches.append(entry["argument"] + (f" --area {area}" if area else ""))
        seen = entry.get("results", []) + entry.get("links", [])
        if first is None and any(page_key(p) in answers for p in seen):
            first = steps
    if answer is None:
        verdict = "gave up"
    elif page_key(answer) in answers:
        verdict = "found"
    else:
        verdict = "wrong"
    return {
        "id": task["id"],
        "verdict": verdict,
        "answer": page_key(answer) if answer else "",
        "steps": steps,
        "first_surfaced": first,
        "opened": opened,
        "searches": searches,
        "over_limit": commands > COMMAND_LIMIT,
    }


def doc_page(path: str) -> str | None:
    """Return the site path (no ``.html``) of the user page at repo path *path*, else ``None``."""
    if not path.startswith("docs/") or not path.endswith(SOURCE_SUFFIXES):
        return None
    page = path.removeprefix("docs/").rsplit(".", 1)[0]
    if page.startswith(USER_SECTIONS) or page in USER_TOP_PAGES:
        return page
    return None


HUB_PAGES = ("index", "cli/topics")
"""Page names that list a section's pages rather than answer a question: a
section's ``index``, and ``cli/topics``, which lists the topic pages beside the
command reference. A hub covers every task answered under its directory."""


def _is_hub(page: str) -> bool:
    return page in HUB_PAGES or page.endswith("/index")


def parse_name_status(lines: list[str]) -> tuple[list[str], list[str], bool]:
    """Read ``git diff --name-status -M`` *lines*: added pages, changed pages, site-wide flag.

    Only a new file (``A``) is an added page. A rename or copy counts as a change
    under its new path: a task still naming the old path fails the task set's
    own test, which forces its update. A deleted page is skipped for the same
    reason. The flag says whether a line touched one of
    :data:`SITE_WIDE_INPUTS`.
    """
    added, changed, site_wide = [], [], False
    for line in lines:
        if not line.strip():
            continue
        status, *paths = line.split("\t")
        path = paths[-1]
        if any(p.startswith(SITE_WIDE_INPUTS) for p in paths):
            site_wide = True
        page = doc_page(path)
        if page is None or status.startswith("D"):
            continue
        (added if status.startswith("A") else changed).append(page)
    return added, changed, site_wide


def _git(repo: Path, *argv: str) -> str:
    out = subprocess.run(  # noqa: S603 -- fixed git argv
        ["git", "-c", "core.quotepath=off", *argv],  # noqa: S607
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode:
        raise StudyError(f"git {argv[0]} failed: {out.stderr.strip()}")
    return out.stdout


def changed_pages(base: str, repo: Path = REPO_ROOT) -> tuple[list[str], list[str], bool]:
    """Return the pages the branch added and changed since *base*, and if it is a restructure.

    The diff is the committed branch against its merge base with *base*; see
    :func:`parse_name_status`.
    """
    scripts = [p for p in SITE_WIDE_INPUTS if p.startswith("scripts/")]
    out = _git(repo, "diff", "--name-status", "-M", f"{base}...HEAD", "--", "docs", *scripts)
    return parse_name_status(out.splitlines())


def docs_dirty(repo: Path = REPO_ROOT) -> bool:
    """Say whether ``docs/`` has uncommitted changes, which no branch diff shows."""
    return bool(_git(repo, "status", "--porcelain", "--", "docs").strip())


def _covers(page: str, task: dict) -> bool:
    if page in WHOLE_SET_PAGES:
        return True
    if _is_hub(page):
        prefix = page.rsplit("/", 1)[0] + "/" if "/" in page else ""
        return any(a.startswith(prefix) for a in task["answers"])
    return page in task["answers"]


def pick_tasks(
    tasks: list[dict],
    *,
    ids: list[str] | None = None,
    added: list[str] | None = None,
    changed: list[str] | None = None,
    whole: bool = False,
) -> tuple[list[dict], list[str]]:
    """Return the tasks to run, and the touched pages no task covers.

    With *ids*, the named tasks. With *whole* (a restructure), or neither *ids*
    nor *added*/*changed*, every task. Otherwise every task a touched page
    covers: a page covers the tasks it answers; a section's ``index`` or
    ``cli/topics`` covers every task answered under its directory; the home
    page, ``tasks`` and ``overview`` cover the whole set. Raises
    :class:`StudyError` for an unknown id, and for an added page, other than an
    index or ``cli/topics``, that no task answers: a new page comes with the
    question it exists to answer.
    """
    if ids:
        known = {t["id"]: t for t in tasks}
        unknown = [i for i in ids if i not in known]
        if unknown:
            raise StudyError(f"no task {', '.join(unknown)} in {TASKS_DIR.name}/")
        return [known[i] for i in ids], []
    if whole or (added is None and changed is None):
        return tasks, []
    answered = {page for t in tasks for page in t["answers"]}
    orphans = [p for p in added or [] if p not in answered and not _is_hub(p)]
    if orphans:
        raise StudyError(
            "no task answers the new page(s) "
            + ", ".join(orphans)
            + f": add each one's question to its area's file in {TASKS_DIR.name}/"
        )
    touched = [*(added or []), *(changed or [])]
    picked = [t for t in tasks if any(_covers(p, t) for p in touched)]
    uncovered = sorted({p for p in touched if not any(_covers(p, t) for t in tasks)})
    return picked, uncovered


def score_run(tasks: list[dict], trails: Path) -> str:
    """Return a Markdown table of every task's score in the run whose trails are in *trails*.

    Raises :class:`StudyError` when *trails* is not a directory or holds no
    trail at all: a run that recorded nothing is a broken run, not a run where
    every reader gave up.
    """
    if not trails.is_dir():
        raise StudyError(f"no run directory {trails}")
    files = sorted(trails.glob("*.jsonl"))
    if not files:
        raise StudyError(f"no trails (*.jsonl) in {trails}: was {TRAIL_ENV} set for the readers?")
    prepared = {w.stem for w in trails.glob("*.sh")}
    if prepared:
        tasks = [t for t in tasks if t["id"] in prepared]
    ids = {t["id"] for t in tasks}
    warnings = [f"Warning: {f.name} is not a task's trail." for f in files if f.stem not in ids]
    rows = [
        "| Task | Verdict | Steps | First surfaced | Answer | Pages opened | Searches |",
        "|---|---|---|---|---|---|---|",
    ]
    tally = {"found": 0, "wrong": 0, "gave up": 0, "no trail": 0}
    total_steps = 0
    for task in tasks:
        path = trails / f"{task['id']}.jsonl"
        trail = None
        if path.is_file():
            lines = path.read_text(encoding="utf-8").splitlines()
            trail = [json.loads(line) for line in lines if line.strip()]
        got = score_task(task, trail)
        tally[got["verdict"]] += 1
        total_steps += got["steps"]
        verdict = got["verdict"] + (" (over limit)" if got["over_limit"] else "")
        surfaced = got["first_surfaced"] if got["first_surfaced"] is not None else "—"
        rows.append(
            f"| {got['id']} | {verdict} | {got['steps']} | {surfaced} | {got['answer'] or '—'} | "
            f"{', '.join(got['opened']) or '—'} | {'; '.join(got['searches']) or '—'} |"
        )
    summary = (
        f"{tally['found']} of {len(tasks)} found, {tally['wrong']} wrong, "
        f"{tally['gave up']} gave up, {tally['no trail']} with no trail; "
        f"{total_steps} steps in all ({total_steps / max(len(tasks), 1):.1f} per task)."
    )
    return "\n".join([*warnings, summary, "", *rows])


def prepare(run: Path, tasks: list[dict], repo: Path = REPO_ROOT) -> list[Path]:
    """Make the run directory *run*: one wrapper per task, and ``tasks.md`` listing them.

    A task's wrapper, ``<run>/<task id>.sh``, runs this tool from *repo* with
    that task's trail, ``<run>/<task id>.jsonl``, so a reader needs no
    environment of its own. Raises :class:`StudyError` when *run* already holds
    files: a reused directory would append to the old trails.
    """
    if run.exists() and any(run.iterdir()):
        raise StudyError(f"{run} already holds files; give each run a new directory")
    run.mkdir(parents=True, exist_ok=True)
    run = run.resolve()
    wrappers = []
    listing = ["# Findability run", "", "| Task | Question | Wrapper |", "|---|---|---|"]
    for task in tasks:
        wrapper = run / f"{task['id']}.sh"
        trail = run / f"{task['id']}.jsonl"
        wrapper.write_text(
            "#!/bin/sh\n"
            f"cd {shlex.quote(str(repo))} && {TRAIL_ENV}={shlex.quote(str(trail))} "
            'exec uv run --quiet python scripts/findability.py "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        wrappers.append(wrapper)
        listing.append(f"| {task['id']} | {task['ask']} | `{wrapper}` |")
    (run / "tasks.md").write_text("\n".join(listing) + "\n", encoding="utf-8")
    return wrappers


def record(entry: dict) -> None:
    """Append one command to the trail :data:`TRAIL_ENV` names, if it names one."""
    trail = os.environ.get(TRAIL_ENV)
    if not trail:
        return
    with Path(trail).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def _new_page(browser):  # noqa: ANN001, ANN202 -- playwright Browser and Page, imported lazily
    page = browser.new_page(reduced_motion="reduce")
    page.add_init_script(_NO_TERMINAL_ANIMATION)
    return page


def _search(browser, base: str, query: str, area: str | None) -> dict:  # noqa: ANN001
    page = _new_page(browser)
    page.goto(base + "index.html")
    return page.evaluate(
        _SEARCH_JS, [PREFIX + f"{INDEX_DIR}/", PREFIX, query, area, SEARCH_RESULTS]
    )


def _open(browser, base: str, target: str) -> dict | None:  # noqa: ANN001
    page = _new_page(browser)
    response = page.goto(base + target)
    if response is None or not response.ok:
        return None
    return page.evaluate(_OPEN_JS)


def do_search(site: Path, query: str, area: str | None) -> str:
    """Run the site's search for *query* and return what it shows."""
    with served_site(site, "findability") as (browser, origin, base):
        found = _search(browser, base, query, area)
    out, entry = search_outcome(query, area, found, origin)
    record(entry)
    return out


def do_open(site: Path, target: str, *, offset: int = 0) -> str:
    """Open *target* (a site path) and return what the reader sees of it."""
    entry = {"command": "open", "argument": target, "offset": offset}
    path = _normalise(site, target)
    if path is None:
        record({**entry, "refused": True})
        return f"No page {target!r}: use a page path from a search result, the sidebar or a link."
    anchor = target.split("#", 1)[1] if "#" in target else ""
    shown = path + (f"#{anchor}" if anchor else "")
    with served_site(site, "findability") as (browser, origin, base):
        got = _open(browser, base, shown)
    if got is None:
        record({**entry, "refused": True})
        return f"The site did not serve {target!r}."
    out, links, nav = format_page(shown, got, origin, offset=offset)
    record({**entry, "links": links, "nav": nav})
    return out


def do_answer(site: Path, target: str) -> str:
    """Record *target* as the reader's answer, if it is a page of the site."""
    path = _normalise(site, target)
    if path is None:
        record({"command": "answer", "argument": target, "refused": True})
        return f"No page {target!r}: answer with a page path such as setup/host-scopes.html."
    record({"command": "answer", "argument": path})
    return f"Answer recorded: {path}"


def check(site: Path) -> list[str]:
    """Smoke-check the reader against the built *site*: a sidebar, and a search with results."""
    failures: list[str] = []
    with served_site(site, "findability") as (browser, _origin, base):
        got = _open(browser, base, "index.html")
        if got is None or not got["nav"]:
            failures.append("FAIL open index.html: no sidebar entries")
        found = _search(browser, base, "install", None)
        if not found["top"]:
            failures.append("FAIL search install: no results")
    return failures


def main(argv: list[str] | None = None) -> int:
    """Run one reader or study command; return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--site", type=Path, default=DEFAULT_SITE, help="the built site (default: docs/_build/html)"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    search = commands.add_parser("search", help="search the site")
    search.add_argument("query")
    search.add_argument("--area", help="search only one area of the site; a search lists the areas")
    opened = commands.add_parser("open", help="open a page")
    opened.add_argument("page")
    opened.add_argument(
        "--offset", type=int, default=0, help="read the page's text from this character on"
    )
    answer = commands.add_parser("answer", help="settle on the page that answers the task")
    answer.add_argument("page")
    prep = commands.add_parser("prepare", help="make a run directory with one wrapper per task")
    prep.add_argument("run", type=Path, help="a new or empty directory for the run")
    picked = prep.add_mutually_exclusive_group()
    picked.add_argument(
        "--changed",
        metavar="BASE",
        help="only the tasks whose answer pages the branch added or changed since BASE",
    )
    picked.add_argument("--task", action="append", metavar="ID", help="only this task (repeatable)")
    score = commands.add_parser("score", help="tally a run's trails into a table")
    score.add_argument("run", type=Path, help="the run's directory of <task id>.jsonl trails")
    commands.add_parser("check", help="smoke-check the tool against the built site")
    args = parser.parse_args(argv)

    try:
        if args.command == "score":
            print(score_run(load_tasks(), args.run))
            return 0
        if args.command == "prepare":
            added = changed = None
            whole = False
            if args.changed:
                added, changed, whole = changed_pages(args.changed)
                if docs_dirty():
                    print("Warning: uncommitted docs changes are not in the diff; commit first.")
                if whole:
                    print(
                        "This branch changes the site's navigation, theme or search: "
                        "a restructure, so the whole set runs."
                    )
            tasks, uncovered = pick_tasks(
                load_tasks(), ids=args.task, added=added, changed=changed, whole=whole
            )
            for page in uncovered:
                print(f"Note: no task answers {page}, which this branch changed.")
            if not tasks:
                print("No task answers a page this branch added or changed: nothing to run.")
                return 0
            prepare(args.run, tasks)
            print(f"Prepared {args.run}: wrappers and tasks.md for {len(tasks)} tasks.")
            return 0
    except StudyError as exc:
        print(exc, file=sys.stderr)
        return 1

    if not (args.site / INDEX_DIR / "pagefind.js").is_file():
        print(f"No built site with a search index at {args.site}; run `make docs` first.")
        return 1
    if args.command == "check":
        failures = check(args.site)
        for line in failures:
            print(line)
        if failures:
            return 1
        print("findability: OK (the home page has a sidebar; a search finds pages)")
    elif args.command == "search":
        print(do_search(args.site, args.query, args.area))
    elif args.command == "open":
        print(do_open(args.site, args.page, offset=args.offset))
    else:
        print(do_answer(args.site, args.page))
    return 0


if __name__ == "__main__":
    sys.exit(main())
