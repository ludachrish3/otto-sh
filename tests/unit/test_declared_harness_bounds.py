"""Every test lane declares its own runaway guard; none inherits a default.

ONE rule, stated in full: the vitest configs, the browser lane's ``expect()``
ceiling, pytest's per-test ``timeout``, and the Makefile's session-wide
``LANE_TIMEOUT`` wrap must each be written down in this repository, at or above a
floor. Nothing here inspects test bodies or reasons about assertions — "What
this does NOT cover" below is exhaustive.

A *runaway guard* is a per-test timeout, a hook timeout, an ``expect()``
ceiling: a bound that discriminates nothing. No test passes or fails
*because* of where it sits, so a tight value buys nothing and only converts
machine load into red builds. The 2026-08-08 sweep of this class (commits
``f2c05328``, ``4d2582fc``) found the pattern that motivates the gate:
wherever such a bound had been *written down* it got argued about and made
generous (pyproject's ``timeout = 180``, carrying a comment about
``timeout_func_only``), and wherever it was a *library default* it stayed
tight and invisible — vitest's 5000ms across 1013 tests, Playwright's
``expect()`` 5000ms across 202 assertions. A default never appears in a diff,
so it is never reviewed. Requiring the number to EXIST is therefore the whole
mechanism; the floors only stop a declaration from restating the default it
replaced.

The vitest configs are DISCOVERED (any ``web/vite*.config.ts`` carrying a
``test:`` block) rather than listed, which is the direct lesson of the
``expect()`` finding: the repository's real decision lived in one of two suites'
conftests and had no way to reach the other.

**What this does NOT cover, deliberately.** The other half of this class is a
*discriminator* — a bound written INTO an assertion to prove a property, as
in ``assert elapsed < 5.0``. Those cannot be found by requiring a
declaration, and no gate in this repository looks for them. An earlier draft
carried a scanner that inferred them from the AST by modelling the clock
domain; it worked, and it is what grew the ``serial_timing`` roster from 4
tests to 25 — but as a standing rule it was a heuristic needing a written
list of the shapes it could not see, and a gate whose coverage cannot be
stated in one sentence is worse than no gate, because readers assume it is
complete. The roster it produced is kept; the inference is not. Finding a NEW
discriminator is a human job, backed at runtime by the root conftest, which
fails any ``serial_timing`` test that reaches an xdist worker.
"""

import ast
import os
import re
import subprocess
from pathlib import Path

import pytest

from tests._fixtures.make_caps import makefile_session_cap
from tests._fixtures.paths import CHECKOUT_ROOT, TESTS_ROOT
from tests._fixtures.source_scan import calls_any

# Its subject is how the test lanes select, bound and collect their tests.
pytestmark = pytest.mark.interpreter_agnostic

# ── Part A: every lane declares its own runaway guard ───────────────────────
#
# Floors, not values. The gate's job is to stop a bound reverting to an
# unreviewed default, not to dictate the number: a lane may raise its bound
# freely, and lowering one past the floor is a decision that has to argue with
# this file. The floors come from measurement, not taste. The reviewbar test
# that failed the TS lane costs 166ms standalone and 274ms under coverage, and
# was killed at 5076ms — ~18x inflation from machine contention alone. The
# whole TS suite's genuinely slowest test is 1155ms, so 18x worst-case lands
# near 21s: 30s clears the worst case actually observed on this hardware with
# room to spare, and still leaves a hang caught inside a minute.
#
# The browser floor is NOT that derivation borrowed — an earlier draft said it
# was, and the numbers do not transfer: the ~10x slowdown recorded in
# tests/e2e/conftest.py (one dashboard run at ~340s against a ~33s norm) was
# measured over a WHOLE RUN, while this bound ceilings a single assertion's
# poll. 30s here is the value the repository already chose for Playwright's action
# timeout, held as a floor so `expect()` cannot silently fall back below the
# default that same conftest had already rejected as too tight. Python's 180s
# is the one bound that was always a decision; its floor sits well below it so
# this pin cannot be read as ratifying a number pyproject calls provisional.
#
# None of the four reaches a per-test `@pytest.mark.timeout(N)`, of which the
# suite holds ~54, nine below this module's own Python floor. Extending Part A
# to those is real work with real dispositions, and is deliberately not done
# here (review R2).
_TS_TIMEOUT_FLOOR_MS = 30_000
_BROWSER_TIMEOUT_FLOOR_MS = 30_000
_PYTEST_TIMEOUT_FLOOR_S = 60
# The fourth: the Makefile's session-wide wrap. Derived below, next to its test.
_MAKE_SESSION_CAP_FLOOR_S = 1800
# The conformance bed lane has its own wrap. Derived below, next to its test.
_CONFORMANCE_BED_CAP_FLOOR_S = 4235
# coverage-python's legs have their own wrap. Derived below, next to its test.
_COVERAGE_CAP_FLOOR_S = 3000
# A CI job that invokes a wrapped lane must outlast the wrap AND the setup
# steps ahead of it, or GitHub cancels the job before `timeout` reports.
_CI_SETUP_MARGIN_S = 300

_TS_BOUNDS = ("testTimeout", "hookTimeout")


def _live_ts(text: str) -> str:
    """*text* with comments blanked, so a commented-out bound cannot green.

    The same trap the addopts and serial-lane scanners were reviewed for: an
    annotated removal (delete the line, leave a comment naming it) is the most
    plausible human edit, and it must stay red.

    String-aware by necessity, not by ambition. The first cut was two regexes,
    and the block-comment one silently ate 70 lines of the real config: this
    file's glob literals contain both delimiters — ``"src/**/*.test.ts"`` holds
    a ``/*`` in ``**/*`` and a ``*/`` in ``**/`` — so a non-greedy ``/\\*.*?\\*/``
    paired a ``/*`` inside a ``//`` comment on line 21 with a ``*/`` inside
    another on line 91, taking the ``test:`` block with it. It failed loudly
    only because the caller asserts it found a config at all; that assertion is
    load-bearing, not decoration. Newlines are preserved so line-anchored
    matching still works — including across an escaped newline inside a
    string, which an earlier version silently ate while the docstring claimed
    otherwise. Regex literals are NOT modelled: ``/https?:\\/\\//`` contains
    the pair ``//`` and blanks the rest of its line. That direction is a false
    RED, so it fails loudly rather than greening a missing bound.
    """
    out: list[str] = []
    state: str | None = None  # None | "//" | "/*" | a quote character
    index = 0
    while index < len(text):
        char, pair = text[index], text[index : index + 2]
        if state is None:
            if pair in {"//", "/*"}:
                state, index = pair, index + 2
                out.append("  ")
                continue
            if char in "\"'`":
                state = char
            out.append(char)
        elif state == "//":
            if char == "\n":
                state = None
                out.append(char)
            else:
                out.append(" ")
        elif state == "/*":
            if pair == "*/":
                state, index = None, index + 2
                out.append("  ")
                continue
            out.append("\n" if char == "\n" else " ")
        else:  # inside a string literal
            if char == "\\":
                # Blank the escape pair, but never a newline: line numbers and
                # line-anchored matching downstream depend on it surviving.
                out.append(" ")
                out.append("\n" if text[index + 1 : index + 2] == "\n" else " ")
                index += 2
                continue
            if char == state:
                state = None
            out.append(char)
        index += 1
    return "".join(out)


def ts_test_configs() -> list[Path]:
    """Every ``web/vite*.config.ts`` that configures a vitest run.

    Discovered, not listed. ``vite.covapp.config.ts`` is build-only today and
    is skipped because it declares no ``test:`` block; if it ever grows one it
    inherits the requirement automatically. That generalization is the direct
    lesson of the ``expect()`` finding, where the repository's decision was real but
    lived in one of the two suites' conftests and could not reach the other.
    """
    return [
        path
        for path in sorted((CHECKOUT_ROOT / "web").glob("vite*.config.ts"))
        if ts_test_block(path.read_text()) is not None
    ]


def ts_test_block(text: str) -> str | None:
    """The body of the ``test: { ... }`` block, comments blanked, or None.

    Brace-matched rather than regexed to the end of file, because *where* a
    bound sits decides whether vitest reads it at all. A first cut searched
    the whole file, which meant hoisting the bounds out of ``test:`` to the
    config root — where vitest ignores them entirely — left the gate green.
    """
    live = _live_ts(text)
    # Not line-anchored: an inline `{ test: { ... } }` is legal TS, and failing
    # to FIND a block is the dangerous direction — ts_test_configs would drop
    # that config from the gate silently rather than report it.
    opener = re.search(r"\btest\s*:\s*\{", live)
    if opener is None:
        return None
    depth, start = 0, opener.end() - 1
    for index in range(start, len(live)):
        if live[index] == "{":
            depth += 1
        elif live[index] == "}":
            depth -= 1
            if depth == 0:
                return live[start + 1 : index]
    return live[start + 1 :]  # unbalanced: hand back what there is, never None


def ts_bound_gaps(text: str) -> list[str]:
    """Declared-bound problems in one vitest config: missing, or under floor.

    Reads the LAST assignment of each bound inside the ``test:`` block, not
    the first: a later one wins at runtime, so a conditional re-tightening
    appended after an innocent declaration (``...(process.env.CI ? {
    testTimeout: 5_000 } : {})``) is the effective value. Taking the first
    match let exactly that shape through, and it is fully type-legal.
    """
    block = ts_test_block(text)
    if block is None:
        return ["no `test:` block — vitest's own defaults apply unseen"]
    gaps: list[str] = []
    for name in _TS_BOUNDS:
        matches = re.findall(rf"\b{name}\s*:\s*([0-9_]+)", block)
        if not matches:
            gaps.append(f"{name} is not declared (vitest's 5000ms default applies unseen)")
            continue
        if (value := int(matches[-1].replace("_", ""))) < _TS_TIMEOUT_FLOOR_MS:
            gaps.append(f"{name} = {value}ms is below the {_TS_TIMEOUT_FLOOR_MS}ms floor")
    return gaps


def test_every_vitest_config_declares_its_own_runaway_guards() -> None:
    configs = ts_test_configs()
    assert configs, (
        "no web/vite*.config.ts declares a `test:` block — the TS lane's "
        "testTimeout/hookTimeout would be vitest's unreviewed 5000ms default; "
        "if the config moved, point this scanner at its new home"
    )
    offenders = [
        f"web/{path.name}: {gap}" for path in configs for gap in ts_bound_gaps(path.read_text())
    ]
    assert not offenders, (
        "vitest lane bound(s) undeclared or too tight — a harness bound whose "
        "only job is to stop a hang must be stated and generous (it "
        "discriminates nothing, so tightness buys nothing and converts machine "
        "load into red builds):\n  " + "\n  ".join(offenders)
    )


_EXPECT_RECEIVERS = frozenset({"expect", "_expect"})


def browser_expect_ceiling(text: str) -> int | None:
    """The ``timeout=`` passed to ``expect.set_options``, or None if uncalled.

    A literal or a module constant both resolve; anything else reads as
    undeclared, because a bound this pin cannot evaluate is a bound the next
    reader cannot either. The receiver has to BE ``expect`` — matching any
    object's ``.set_options`` meant an unrelated helper could satisfy the pin
    while the one call that reaches Playwright's assertion timeout was gone.
    """
    tree = ast.parse(text)
    constants = {
        target.id: node.value.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
        for target in node.targets
        if isinstance(target, ast.Name) and isinstance(node.value.value, int)
    }
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr != "set_options":
            continue
        receiver = node.func.value
        if not isinstance(receiver, ast.Name) or receiver.id not in _EXPECT_RECEIVERS:
            continue
        for kw in node.keywords:
            if kw.arg != "timeout":
                continue
            if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, int):
                return kw.value.value
            if isinstance(kw.value, ast.Name):
                return constants.get(kw.value.id)
    return None


def test_browser_lane_declares_its_expect_ceiling() -> None:
    """``expect()``'s 5000ms is reachable from exactly one place.

    ``playwright/_impl/_assertions.py`` resolves it as
    ``self._timeout or 5_000``, and ``self._timeout`` is populated only by
    ``expect.set_options`` — never by ``page.set_default_timeout``. That is how
    this repository ran 202 assertions at 5000ms while its own conftest recorded, in
    a comment, that Playwright's 30s default was already too tight for a loaded
    gate host. The call has to exist at the shared parent of both browser
    suites, which is why the pin names ``tests/e2e/conftest.py`` and not a
    per-suite conftest: the previous mitigation lived in one suite's conftest
    and left the other 135 assertions uncovered.
    """
    conftest = (TESTS_ROOT / "e2e" / "conftest.py").read_text()
    # Written is not run. The fixture that installs the ceiling is autouse; drop
    # that one keyword and every assertion silently reverts to 5000ms while this
    # pin still sees the call sitting there.
    assert re.search(
        r"@pytest\.fixture\(autouse=True\)\s*\n\s*def _generous_browser_ceilings", conftest
    ), (
        "tests/e2e/conftest.py's _generous_browser_ceilings is no longer an "
        "autouse fixture — the expect()/action ceilings below would be declared "
        "but never installed"
    )
    ceiling = browser_expect_ceiling(conftest)
    assert ceiling is not None, (
        "tests/e2e/conftest.py no longer calls expect.set_options(timeout=...) — "
        "every Playwright assertion silently reverts to the library's 5000ms, "
        "which page.set_default_timeout cannot influence"
    )
    assert ceiling >= _BROWSER_TIMEOUT_FLOOR_MS, (
        f"the browser expect() ceiling is {ceiling}ms, below the "
        f"{_BROWSER_TIMEOUT_FLOOR_MS}ms floor — a loaded gate host was measured "
        "at ~10x its norm, and this bound discriminates nothing"
    )


def pytest_ini_section(text: str) -> str:
    """The ``[tool.pytest.ini_options]`` table only.

    A bare ``^timeout =`` search over the whole file reads whichever table
    happens to come first — so a decoy ``timeout`` under any earlier section
    masked a real 5 s under pytest's own. Which table a key sits in IS its
    meaning in TOML.
    """
    body = text.split("[tool.pytest.ini_options]", 1)
    if len(body) == 1:
        return ""
    rest = body[1]
    following = re.search(r"^\[", rest, re.MULTILINE)
    return rest[: following.start()] if following else rest


def test_python_lane_declares_its_per_test_timeout() -> None:
    text = pytest_ini_section((CHECKOUT_ROOT / "pyproject.toml").read_text())
    match = re.search(r"^timeout\s*=\s*(\d+)", text, re.MULTILINE)
    assert match is not None, (
        "pyproject.toml no longer sets pytest-timeout's `timeout` — a hung test "
        "would run until the CI job limit killed the whole lane, losing the "
        "per-test attribution that makes a hang diagnosable"
    )
    assert int(match.group(1)) >= _PYTEST_TIMEOUT_FLOOR_S, (
        f"pytest's per-test timeout is {match.group(1)}s, below the "
        f"{_PYTEST_TIMEOUT_FLOOR_S}s floor — this lane runs real subprocesses "
        "and real VMs, and the bound exists to catch hangs, not slow tests"
    )


# The Makefile wraps every coverage leg in `timeout $(LANE_TIMEOUT)`: a
# session-wide runaway guard on top of the per-test one. Same rule, one level
# up — nothing passes or fails because of where it sits, so it belongs far
# above the leg's runtime. It sat at 360s over a coverage-python leg measured at
# 273-296s on a quiet box (2026-08-25/26, after a 30s network-dial test was
# removed), and a second session's suite on the same VM halved the leg's speed
# and killed it at 65% — exit 124, zero FAILED lines, a red build with no
# defect behind it. The leg has since grown to 800-900s on the dev VM, and two
# more runs (2026-10-02, 2026-10-12, #566) were killed at 900s under load. The
# floor (`_MAKE_SESSION_CAP_FLOOR_S`, above) is 2x the leg's 900s upper edge: a
# cap under it is inside the leg's own spread and converts machine load into
# red builds.


def test_make_declares_a_session_cap_far_above_the_leg() -> None:
    cap = makefile_session_cap((CHECKOUT_ROOT / "Makefile").read_text())
    assert cap >= _MAKE_SESSION_CAP_FLOOR_S, (
        f"LANE_TIMEOUT is {cap}s, below the {_MAKE_SESSION_CAP_FLOOR_S}s floor. "
        f"The coverage-python leg runs 800-900s on the dev VM; a cap inside that band is "
        f"a runaway guard turned discriminator, and it reddens builds on machine load alone"
    )


# `make conformance-bed` is not a coverage leg and has its own wrap,
# `CONFORMANCE_BED_TIMEOUT`: its slowest cells are on real lab guests, one of
# them emulated, so its runtime is set by the bed and not by this machine's
# suite. The rule is the same one level across: a runaway guard, never a
# discriminator. Its pytest run, which is what the cap wraps, took 4085 s at
# its last measure, and the same lane has measured a spread of 295 s
# between a quiet machine and one shared with other sessions' work. The floor
# is that slowest run plus 150 s: a cap under it is inside the lane's own
# spread, and a slow guest would end a healthy run as exit 124 with no failing
# test behind it. A lane that grows past the floor's premise re-measures and
# raises both numbers together.


def test_make_declares_a_conformance_bed_cap_above_the_measured_lane() -> None:
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    cap = makefile_session_cap(makefile, "CONFORMANCE_BED_TIMEOUT")
    assert cap >= _CONFORMANCE_BED_CAP_FLOOR_S, (
        f"CONFORMANCE_BED_TIMEOUT is {cap}s, below the {_CONFORMANCE_BED_CAP_FLOOR_S}s floor. "
        f"The whole lane takes about 4085s on the bed; a cap within 150s of that is "
        f"inside the lane's spread and reddens a healthy run on a slow guest"
    )
    assert "$(CONFORMANCE_BED_TIMEOUT)" in makefile, (
        "premise: no recipe line uses $(CONFORMANCE_BED_TIMEOUT), so the cap bounds nothing"
    )


# coverage-python's two legs are not wrapped by LANE_TIMEOUT but by
# `COVERAGE_TIMEOUT`, whose default is `COVERAGE_TIMEOUT_DEFAULT` unless
# LANE_TIMEOUT is set (then it takes LANE_TIMEOUT's value). The main leg (all
# tiers, COVERAGE_WORKERS=3, the release run on the dev VM) took 2348 s on
# 2026-12-08; the run before it was killed by
# the 2400 s LANE_TIMEOUT while writing its data, after all 38192 tests had
# passed. The floor is that leg plus about a quarter: a cap under it is inside
# the leg's spread under a second session's load, the same failure #566 recorded
# one level down.


def test_make_declares_a_coverage_cap_above_the_measured_leg() -> None:
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    cap = makefile_session_cap(makefile, "COVERAGE_TIMEOUT_DEFAULT")
    assert cap >= _COVERAGE_CAP_FLOOR_S, (
        f"COVERAGE_TIMEOUT_DEFAULT is {cap}s, below the {_COVERAGE_CAP_FLOOR_S}s floor. "
        f"coverage-python's main leg has been measured at 2348s on the dev VM; a cap "
        f"near that reddens a healthy release run on machine load alone"
    )
    legs = [
        line
        for line in makefile.splitlines()
        if line.startswith("\t")
        and (
            '"$(M_COVERAGE) and not serial_timing"' in line
            or '"serial_timing and $(M_COVERAGE)"' in line
        )
    ]
    assert len(legs) == 2, f"premise: expected coverage-python's two legs, found {legs}"
    assert all("$(COVERAGE_TIMEOUT_CMD)" in leg for leg in legs), (
        "a coverage-python leg is not wrapped by $(COVERAGE_TIMEOUT_CMD), so the cap bounds "
        f"nothing there: {legs}"
    )


# What a parent make or the environment hands a child: the two caps as
# exports, any command-line assignment (`make coverage LANE_TIMEOUT=7200s`)
# inside MAKEFLAGS (or GNUMAKEFLAGS, read the same way), where it beats the
# child's environment, and extra makefiles to read first.
_INHERITED_MAKE_STATE = (
    "LANE_TIMEOUT",
    "COVERAGE_TIMEOUT",
    "MAKEFLAGS",
    "GNUMAKEFLAGS",
    "MFLAGS",
    "MAKELEVEL",
    "MAKEOVERRIDES",
    "MAKEFILES",
)


def _expanded_wrappers(inherited: "dict[str, str] | None" = None, **env: str) -> "tuple[str, str]":
    """``$(TIMEOUT_CMD)`` and ``$(COVERAGE_TIMEOUT_CMD)`` as make expands them under *env*.

    *inherited* (default: this process's environment) loses every cap and
    every piece of parent-make state first, so a developer's export, or a
    suite run under ``make coverage LANE_TIMEOUT=…``, cannot decide the case.
    """
    parent = os.environ if inherited is None else inherited
    base = {k: v for k, v in parent.items() if k not in _INHERITED_MAKE_STATE}
    printer = "print-wrappers: ; @echo '$(TIMEOUT_CMD)|$(COVERAGE_TIMEOUT_CMD)'"
    out = subprocess.run(
        ["make", "--no-print-directory", "--eval", printer, "print-wrappers"],
        cwd=CHECKOUT_ROOT,
        env={**base, **env},
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    lane, coverage = out.split("|")
    return lane, coverage


def test_the_coverage_wrapper_applies_its_own_cap() -> None:
    """The declarations above are only half: the wrapper must expand to COVERAGE_TIMEOUT.

    ``COVERAGE_TIMEOUT_CMD := $(TIMEOUT_CMD)`` would pass the declaration and
    recipe checks while bringing back the 2400 s cap that killed a release run.
    Distinct environment overrides prove each wrapper reads its own cap.
    """
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    lane_cap = makefile_session_cap(makefile)
    coverage_cap = makefile_session_cap(makefile, "COVERAGE_TIMEOUT_DEFAULT")
    flags = "timeout --foreground --kill-after=10s"
    assert _expanded_wrappers() == (f"{flags} {lane_cap}s", f"{flags} {coverage_cap}s")
    assert _expanded_wrappers(LANE_TIMEOUT="1111s", COVERAGE_TIMEOUT="2222s") == (
        f"{flags} 1111s",
        f"{flags} 2222s",
    )
    # A raised LANE_TIMEOUT alone (a slower machine's profile, written before
    # COVERAGE_TIMEOUT existed) raises the coverage cap with it.
    assert _expanded_wrappers(LANE_TIMEOUT="9000s") == (f"{flags} 9000s", f"{flags} 9000s")
    # A suite run under `make … LANE_TIMEOUT=9999s` inherits that override in
    # MAKEFLAGS, where it would beat both the defaults and the cases above.
    under_make = {
        **os.environ,
        "MAKEFLAGS": " -- LANE_TIMEOUT=9999s COVERAGE_TIMEOUT=8888s",
        "MAKELEVEL": "1",
    }
    assert _expanded_wrappers(under_make) == (f"{flags} {lane_cap}s", f"{flags} {coverage_cap}s")


def makefile_wrapped_targets(text: str, cmd: str = "$(TIMEOUT_CMD)") -> "set[str]":
    """Every Makefile target that reaches a *cmd* recipe line (``$(TIMEOUT_CMD)`` unless named).

    Directly, through a prerequisite, or through a ``$(MAKE) other`` recursion
    — closed over all three, because `make coverage` reaches its wrapped legs
    only through prerequisites and the CI jobs name the outer target.
    """
    recipes: "dict[str, list[str]]" = {}
    prereqs: "dict[str, list[str]]" = {}
    current: "str | None" = None
    for line in text.splitlines():
        header = re.match(r"^([A-Za-z0-9_.-]+)\s*:(?!=)\s*([^#]*)", line)
        if header and not line.startswith(("\t", " ")):
            current = header.group(1)
            prereqs[current] = [p for p in header.group(2).split() if not p.startswith("$")]
            recipes.setdefault(current, [])
        elif line.startswith("\t") and current is not None:
            recipes[current].append(line)
    wrapped = {t for t, lines in recipes.items() if any(cmd in x for x in lines)}
    while True:
        grown = set(wrapped)
        for target, lines in recipes.items():
            reached = set(prereqs.get(target, ()))
            reached |= {m for x in lines for m in re.findall(r"\$\(MAKE\)\s+([A-Za-z0-9_.-]+)", x)}
            if reached & wrapped:
                grown.add(target)
        if grown == wrapped:
            return wrapped
        wrapped = grown


def workflow_jobs_invoking(targets: "set[str]") -> "list[tuple[str, str, int, str]]":
    """(workflow, job, timeout-minutes, target) for every job whose `run:` reaches a target.

    A job with no ``timeout-minutes`` gets GitHub's 360-minute default, which
    is far above any wrap and so never an offender.
    """
    import yaml

    hits: "list[tuple[str, str, int, str]]" = []
    for path in sorted((CHECKOUT_ROOT / ".github" / "workflows").glob("*.yml")):
        jobs = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("jobs", {})
        for name, job in jobs.items():
            runs = "\n".join(str(step.get("run", "")) for step in job.get("steps", []) or [])
            for target in re.findall(r"(?<![\w/.-])make\s+([A-Za-z0-9_.-]+)", runs):
                if target in targets:
                    hits.append((path.name, name, int(job.get("timeout-minutes", 360)), target))
    return hits


def jobs_cancelled_before_the_wrap(
    hits: "list[tuple[str, str, int, str]]", cap: int
) -> "list[str]":
    """One line per job in *hits* whose limit does not outlast *cap* plus its setup."""
    return [
        f"{workflow} `{job}`: timeout-minutes {minutes} ({minutes * 60}s) reaches `make {target}` "
        f"wrapped at {cap}s; needs at least {(cap + _CI_SETUP_MARGIN_S + 59) // 60} minutes"
        for workflow, job, minutes, target in hits
        if minutes * 60 < cap + _CI_SETUP_MARGIN_S
    ]


def test_ci_jobs_that_invoke_a_wrapped_lane_outlast_the_cap() -> None:
    """A job limit at or under the wrap cancels the job before `timeout` can report.

    Found at review: raising the wrap to 900s made it EQUAL the `busybox`
    job's 15-minute limit, and that job spends minutes on setup before `make`
    starts — GitHub's cancel would always fire first, and the exit 124 plus
    the fixture's priming diagnostic that the wrap exists to deliver on a
    busybox.net stall would never be seen. The relation is what matters, not
    either number, so it is pinned as a relation.
    """
    cap = makefile_session_cap((CHECKOUT_ROOT / "Makefile").read_text())
    wrapped = makefile_wrapped_targets((CHECKOUT_ROOT / "Makefile").read_text())
    assert wrapped, "premise: no Makefile target reaches $(TIMEOUT_CMD) — the parser is broken"
    hits = workflow_jobs_invoking(wrapped)
    assert hits, "premise: no CI job invokes a wrapped lane — the workflow parser is broken"
    offenders = jobs_cancelled_before_the_wrap(hits, cap)
    assert not offenders, "\n  ".join(["", *offenders])


def test_the_bed_workflows_lane_steps_outlast_the_conformance_bed_cap() -> None:
    """The same relation for CONFORMANCE_BED_TIMEOUT, which wraps each half of the lane in bed.yml.

    The step's command comes from the lane's record, so no `make` target is in the workflow to
    find. A step that ends first is cancelled by GitHub. The judge of the two halves runs no
    wrapped command.
    """
    import yaml

    cap = makefile_session_cap((CHECKOUT_ROOT / "Makefile").read_text(), "CONFORMANCE_BED_TIMEOUT")
    workflow = yaml.safe_load((CHECKOUT_ROOT / ".github/workflows/bed.yml").read_text())
    steps = [
        ("bed.yml", name, step["timeout-minutes"], "conformance-bed")
        for name, job in workflow["jobs"].items()
        for step in job.get("steps", [])
        if step.get("name") == "Run the lane" and name != "conformance-results"
    ]
    assert len(steps) == 2, "premise: the Unix job and the guests job each run a lane"
    offenders = jobs_cancelled_before_the_wrap(steps, cap)
    assert not offenders, "\n  ".join(["", *offenders])


def test_ci_jobs_that_invoke_a_coverage_wrapped_lane_outlast_its_cap() -> None:
    """The same relation for COVERAGE_TIMEOUT, which wraps coverage-python's legs.

    No CI job runs coverage-python today (CI's coverage target is
    coverage-hostless), so this finds no job; a job that starts running it must
    outlast the longer cap, not LANE_TIMEOUT's.
    """
    makefile = (CHECKOUT_ROOT / "Makefile").read_text()
    cap = makefile_session_cap(makefile, "COVERAGE_TIMEOUT_DEFAULT")
    wrapped = makefile_wrapped_targets(makefile, "$(COVERAGE_TIMEOUT_CMD)")
    assert "coverage-python" in wrapped, (
        "premise: coverage-python does not reach $(COVERAGE_TIMEOUT_CMD) — the parser is broken"
    )
    offenders = jobs_cancelled_before_the_wrap(workflow_jobs_invoking(wrapped), cap)
    assert not offenders, "\n  ".join(["", *offenders])


def test_declared_bound_scanners_observe_red() -> None:
    """Positive controls: each Part A scanner seen failing on its own shape."""
    # The CI relation's comparator, on both sides of a 3600 s wrap plus setup.
    assert len(jobs_cancelled_before_the_wrap([("ci.yml", "j", 45, "coverage")], 3600)) == 1
    assert jobs_cancelled_before_the_wrap([("ci.yml", "j", 65, "coverage")], 3600) == []
    # The wrapped-target scan follows the wrap it is asked about, and only that one.
    toy = (
        "outer: inner\n"
        "inner:\n\t@$(COVERAGE_TIMEOUT_CMD) uv run pytest\n"
        "plain:\n\t@$(TIMEOUT_CMD) uv run pytest\n"
    )
    assert makefile_wrapped_targets(toy, "$(COVERAGE_TIMEOUT_CMD)") == {"outer", "inner"}
    assert makefile_wrapped_targets(toy) == {"plain"}
    good = "export default { test: {\n  testTimeout: 60_000,\n  hookTimeout: 60_000,\n} }\n"
    assert ts_bound_gaps(good) == []
    assert ts_bound_gaps(good.replace("  testTimeout: 60_000,\n", "")) == [
        "testTimeout is not declared (vitest's 5000ms default applies unseen)"
    ]
    assert ts_bound_gaps(good.replace("60_000", "5000")) == [
        "testTimeout = 5000ms is below the 30000ms floor",
        "hookTimeout = 5000ms is below the 30000ms floor",
    ]
    # An annotated removal — the plausible human edit — must not green on the
    # comment text, in either TS comment spelling.
    declaration = "  testTimeout: 60_000,"
    assert ts_bound_gaps(good.replace(declaration, f"  //{declaration}")) != []
    assert ts_bound_gaps(good.replace(declaration, f"  /*{declaration} */")) != []
    # ... and a config with no test: block is not a vitest config to gate.
    assert ts_test_block("export default { build: {} }") is None

    # Review N2: hoisted OUT of `test:`, where vitest never reads them.
    hoisted = "export default { testTimeout: 60_000, hookTimeout: 60_000, test: {} }"
    assert len(ts_bound_gaps(hoisted)) == 2
    # Review N3: a later conditional re-tightening is the EFFECTIVE value.
    reconditioned = good.replace("} }", "  ...(process.env.CI ? { testTimeout: 5_000 } : {}),\n} }")
    assert ts_bound_gaps(reconditioned) == ["testTimeout = 5000ms is below the 30000ms floor"]

    # Review N4: which TOML table a key sits in IS its meaning.
    decoy = "[tool.other]\ntimeout = 600\n\n[tool.pytest.ini_options]\ntimeout = 5\n"
    assert (
        re.search(r"^timeout\s*=\s*(\d+)", pytest_ini_section(decoy), re.MULTILINE).group(1) == "5"
    )
    assert pytest_ini_section("[tool.other]\ntimeout = 600\n") == ""

    # The Makefile session-cap reader: absent and duplicated are both loud.
    assert makefile_session_cap("LANE_TIMEOUT := 900s\n") == 900
    # `?=`, so a slower machine raises it from the environment; the default still reads.
    assert makefile_session_cap("LANE_TIMEOUT ?= 900s\n") == 900
    with pytest.raises(AssertionError, match="no longer declares"):
        makefile_session_cap("TIMEOUT := 900s\n")
    with pytest.raises(AssertionError, match="2 times"):
        makefile_session_cap("LANE_TIMEOUT := 900s\nLANE_TIMEOUT := 120s\n")
    # A named cap is read by the same rules, and never satisfied by another cap's line.
    both = "LANE_TIMEOUT := 900s\nCONFORMANCE_BED_TIMEOUT := 1650s\n"
    assert makefile_session_cap(both, "CONFORMANCE_BED_TIMEOUT") == 1650
    assert makefile_session_cap(both) == 900
    with pytest.raises(AssertionError, match="no longer declares CONFORMANCE_BED_TIMEOUT"):
        makefile_session_cap("LANE_TIMEOUT := 900s\n", "CONFORMANCE_BED_TIMEOUT")
    # The wrapped-target closure follows prerequisites and $(MAKE) recursion.
    toy = (
        "outer: inner\n\t@echo\n"
        "inner:\n\t@$(TIMEOUT_CMD) uv run pytest\n"
        "driver:\n\t@$(MAKE) outer\n"
        "plain:\n\t@uv run pytest\n"
    )
    assert makefile_wrapped_targets(toy) == {"inner", "outer", "driver"}

    assert browser_expect_ceiling("expect.set_options(timeout=60_000)\n") == 60_000
    # Review: any object's .set_options must not satisfy the browser pin — only
    # `expect`'s reaches Playwright's assertion timeout.
    assert browser_expect_ceiling("harness.set_options(timeout=60_000)\n") is None
    assert browser_expect_ceiling("_MS = 60_000\nexpect.set_options(timeout=_MS)\n") == 60_000
    assert browser_expect_ceiling("page.set_default_timeout(60_000)\n") is None, (
        "set_default_timeout must never satisfy this pin — it is exactly the "
        "call that does NOT reach expect()"
    )


# ── Part B: a campaign's guard is sized to the campaign ─────────────────────
#
# Part A pins the bounds a LANE declares. This part pins one thing Part A
# cannot see: whether a per-item guard is sized to the work the item actually
# does. `@pytest.mark.timeout(N)` bounds one pytest item, but a Hypothesis
# `@given` item is a whole campaign — `max_examples` bodies, plus generation
# and shrinking. A guard written for one unit of work and then attached to
# thirty has an effective per-example margin thirty times smaller than its
# number suggests, and that is a bug in the guard, not in the number: it makes
# a runner stall (the recorded fingerprint is every xdist worker parked in
# `io.read` for ~12.6 s while a shared host freezes) land as red.
#
# It is the fourth recurrence in one file — issues #229, #305, #359, #408, all
# in tests/unit/host/test_session_concurrency.py — and the previous three were
# fixed one bound at a time, which is why the fourth found a bound nobody had
# reread. So the rule is written down instead: every `@given` test declares a
# `timeout` mark worth at least `max_examples * _HYPOTHESIS_PER_EXAMPLE_FLOOR_S`,
# and never below Part A's per-test floor.
#
# The per-example floor is orders of magnitude above the measured cost, and
# deliberately so: it is sized for a STALLED runner, not a slow one. A whole
# campaign costs ~0.07 s (30 examples, ~1-2 ms each; measured -n0) against
# in-memory fakes, and Part A's TS derivation measured only ~18x inflation from
# machine contention on this hardware — contention was never the mechanism. 5 s
# per example means a freeze as long as the worst on record (~12.6 s) can land
# anywhere in a campaign without reddening it, while a genuine hang in a
# 30-example campaign is still caught inside three minutes.
#
# The bound this gate enforces is a frequency reduction, not an impossibility
# proof: a stall longer than the whole budget still reddens the run. What it
# removes is the class of red where the budget was never sized for the work in
# the first place.
_HYPOTHESIS_PER_EXAMPLE_FLOOR_S = 5
# Hypothesis's own default when a test declares no `max_examples`. A campaign
# that never says how big it is is the largest campaign, and is gated as one.
_HYPOTHESIS_DEFAULT_MAX_EXAMPLES = 100


def _module_int_env(tree: ast.Module) -> "dict[str, int]":
    """Module-level names bound to an int, including products of other names.

    The arithmetic that sizes a campaign guard is the point of this gate, so it
    has to survive being written as arithmetic: `_TIMEOUT_S = _EXAMPLES * _BUDGET_S`
    is exactly the spelling that makes the derivation visible in the test file,
    and a scanner that only read `ast.Constant` would report it as undeclared.
    """
    env: dict[str, int] = {}

    def value_of(node: ast.expr) -> int | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, int):
            return node.value
        if isinstance(node, ast.Name):
            return env.get(node.id)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
            left, right = value_of(node.left), value_of(node.right)
            return None if left is None or right is None else left * right
        return None

    for node in tree.body:
        if not isinstance(node, ast.Assign | ast.AnnAssign) or node.value is None:
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        resolved = value_of(node.value)
        if resolved is None:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                env[target.id] = resolved
    return env


def _decorator_call(node: ast.expr) -> "ast.Call | None":
    return node if isinstance(node, ast.Call) else None


def _is_given(node: ast.expr) -> bool:
    """True for a ``@given(...)`` decorator, by the name as written.

    An aliased import (``from hypothesis import given as g``) is out of scope:
    the repository does not spell it that way, and following aliases means resolving
    imports, which this file deliberately does not do.
    """
    call = _decorator_call(node)
    if call is None:
        return False
    func = call.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    return name == "given"


def _settings_max_examples(node: ast.expr, env: "dict[str, int]") -> int | None:
    call = _decorator_call(node)
    if call is None:
        return None
    func = call.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    if name != "settings":
        return None
    for kw in call.keywords:
        if kw.arg != "max_examples":
            continue
        if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, int):
            return kw.value.value
        if isinstance(kw.value, ast.Name):
            return env.get(kw.value.id)
    return None


def _timeout_mark(node: ast.expr, env: "dict[str, int]") -> int | None:
    """The value of a positional ``@pytest.mark.timeout(N)`` decorator, if this is one.

    Only that form counts. A keyword spelling, a class-level ``pytestmark`` or a
    module-level one reports as *missing* — a false RED, which is the direction
    this gate is allowed to be wrong in. It is never a hole: nothing greens a
    campaign whose bound this reader could not see.
    """
    call = _decorator_call(node)
    if call is None or not call.args:
        return None
    func = call.func
    if not isinstance(func, ast.Attribute) or func.attr != "timeout":
        return None
    owner = func.value
    if not isinstance(owner, ast.Attribute) or owner.attr != "mark":
        return None
    arg = call.args[0]
    if isinstance(arg, ast.Constant) and isinstance(arg.value, int):
        return arg.value
    if isinstance(arg, ast.Name):
        return env.get(arg.id)
    return None


def _campaign_tree(text: str) -> "ast.Module | None":
    """*text* parsed, or ``None`` when it calls no ``given``: then it holds no campaign.

    Most files that mention the word never call it, and parsing and walking
    them was most of the scan's time.
    """
    return ast.parse(text) if calls_any(text, ["given"]) else None


def hypothesis_campaign_names(text: str) -> "list[str]":
    """Every ``@given``-decorated test function in *text*, by name."""
    tree = _campaign_tree(text)
    if tree is None:
        return []
    return [
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and any(_is_given(dec) for dec in node.decorator_list)
    ]


def hypothesis_campaign_gaps(text: str) -> "list[str]":
    """One complaint per ``@given`` test whose timeout does not cover its campaign."""
    tree = _campaign_tree(text)
    if tree is None:
        return []
    env = _module_int_env(tree)
    gaps: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if not any(_is_given(dec) for dec in node.decorator_list):
            continue
        examples = next(
            (
                found
                for dec in node.decorator_list
                if (found := _settings_max_examples(dec, env)) is not None
            ),
            _HYPOTHESIS_DEFAULT_MAX_EXAMPLES,
        )
        required = max(examples * _HYPOTHESIS_PER_EXAMPLE_FLOOR_S, _PYTEST_TIMEOUT_FLOOR_S)
        declared = next(
            (
                found
                for dec in node.decorator_list
                if (found := _timeout_mark(dec, env)) is not None
            ),
            None,
        )
        if declared is None:
            gaps.append(
                f"{node.name}: no @pytest.mark.timeout — a {examples}-example campaign "
                f"inherits pyproject's per-test default, which is sized for one example; "
                f"declare at least {required}s"
            )
        elif declared < required:
            gaps.append(
                f"{node.name}: @pytest.mark.timeout({declared}) covers one unit of work "
                f"but the item runs {examples} examples; needs at least {required}s "
                f"({examples} x {_HYPOTHESIS_PER_EXAMPLE_FLOOR_S}s)"
            )
    return gaps


def test_every_hypothesis_campaign_declares_a_campaign_sized_timeout() -> None:
    campaigns = 0
    offenders: list[str] = []
    for path in sorted(TESTS_ROOT.rglob("test_*.py")):
        text = path.read_text()
        campaigns += len(hypothesis_campaign_names(text))
        offenders.extend(
            f"{path.relative_to(CHECKOUT_ROOT)}::{gap}" for gap in hypothesis_campaign_gaps(text)
        )
    # The premise counts what the SCANNER found, not what the files mention: 77
    # modules contain the word "given" and one holds an actual `@given` test, so
    # a file-level count would green a scanner that had stopped recognising the
    # decorator entirely.
    assert campaigns >= 1, (
        "premise: the scanner found no `@given` test anywhere under tests/ — "
        "either the last property test was deleted (then delete this gate) or "
        "the decorator is no longer recognised (then fix `_is_given`)"
    )
    assert not offenders, "\n  ".join(["", *offenders])


def test_hypothesis_campaign_scanner_observes_red() -> None:
    """Positive controls: the Part B scanner seen failing on its own shape."""
    good = (
        "import pytest\n"
        "from hypothesis import given, settings\n"
        "@settings(max_examples=30)\n"
        "@given(x=st.integers())\n"
        "@pytest.mark.timeout(150)\n"
        "def test_p(x): pass\n"
    )
    assert hypothesis_campaign_gaps(good) == []
    # The #408 shape: a per-unit guard at Part A's floor over a 30x campaign.
    assert len(hypothesis_campaign_gaps(good.replace("timeout(150)", "timeout(60)"))) == 1
    # No mark at all inherits pyproject's default, which is sized for one item.
    assert len(hypothesis_campaign_gaps(good.replace("@pytest.mark.timeout(150)\n", ""))) == 1
    # Implicit settings are the DEFAULT campaign (100), not an exemption.
    implicit = good.replace("@settings(max_examples=30)\n", "")
    assert len(hypothesis_campaign_gaps(implicit)) == 1
    assert hypothesis_campaign_gaps(implicit.replace("timeout(150)", "timeout(500)")) == []
    # The derivation written as arithmetic is the spelling this gate wants, so
    # it must read: named constants, a product of them, and an aliased mark.
    named = (
        "import pytest\n"
        "_EXAMPLES = 30\n"
        "_BUDGET_S = 5\n"
        "_TIMEOUT_S = _EXAMPLES * _BUDGET_S\n"
        "@settings(max_examples=_EXAMPLES)\n"
        "@given(x=st.integers())\n"
        "@pytest.mark.timeout(_TIMEOUT_S)\n"
        "def test_p(x): pass\n"
    )
    assert hypothesis_campaign_gaps(named) == []
    assert len(hypothesis_campaign_gaps(named.replace("_BUDGET_S = 5", "_BUDGET_S = 1"))) == 1
    # Every spelling of the call the decorator check accepts is parsed, not
    # skipped as text that holds no campaign.
    for spelling in (
        "@given(x=st.integers())",
        "@hypothesis.given(x=st.integers())",
        "@given (x=st.integers())",
        "@(given)(x=st.integers())",
        "@given \\\n(x=st.integers())",
        "@(given  # the strategies\n)(x=st.integers())",
    ):
        spelled = implicit.replace("@given(x=st.integers())", spelling)
        assert hypothesis_campaign_names(spelled) == ["test_p"], spelling
        assert len(hypothesis_campaign_gaps(spelled)) == 1, spelling
    # A non-@given test is not a campaign and is Part A's business, not this one.
    assert (
        hypothesis_campaign_gaps("import pytest\n@pytest.mark.timeout(1)\ndef test_q(): pass\n")
        == []
    )
