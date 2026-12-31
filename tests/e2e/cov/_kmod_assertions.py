"""The assertions project5's kmod coverage e2e and the otto_kmodcov toolchain matrix share.

Everything here is a fact about the demo module's coverage that does not
depend on which compiler built it: which hosts and files the fetch tree
holds, how many ``.gcda`` files a host yields, what the run log says about
the library, the hit counts of lines that are real statements, whether a
guard carries both a taken and an untaken arc, the exit routine's hits, and
the no-double-count property of the mid-suite dump. The two pins that encode
gcc's branch folding (the four-arc ``-ERANGE`` compare and its per-arc
count) stay in the routine e2e's own module.
"""

import contextlib
import re
import subprocess
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

from otto import layout
from otto.coverage.capture.model import Capture, CaptureFileCov
from otto.coverage.store.model import CoverageStore, FileRecord
from tests._fixtures.module_hosts import (
    DEMO_MODULES,
    ModuleHosts,
    Sweep,
    check_kernel_releases,
    module_hosts,
)
from tests.e2e._otto_subprocess import PROJECT5, run_otto
from tests.e2e.cov._project5_build import DEMO_SRC, _hits, _line_of, _record

DEMO = "otto_kmod_demo"
DEMO2 = "otto_kmod_demo2"
"""The second consumer: installed beside the demo on the same hosts and never driven by the
suites, so its leaf and its one file carry only its load and unload."""
_DEFINITION = module_hosts()
HOSTS = set(_DEFINITION.ids)
"""The module hosts of this run, from the one definition (``tests/_fixtures/module_hosts.py``)."""
FIRST, SECOND = _DEFINITION.ids
"""The host that takes the drop-oldest mix and the one that takes the stop-marker mix."""

DEMO2_TICK_LINE: int = 33
"""``demo2_main.c``'s counted body line of ``demo2_tick()`` (``ticks++;``).

It runs n times per ``tick <n>`` written to the module's ``cmd`` parameter."""

DEMO_POLICY_SWITCH_LINE: int = 34
"""``demo_policy.c``'s ``switch (q->policy) {``.

The line :func:`assert_policy_switch_records_branches` checks."""


def has_a_taken_and_an_untaken_branch(rec: FileRecord, lineno: int) -> bool:
    """Whether *lineno* (an ``if``/``switch``) carries both a taken and an untaken arc.

    A single-statement branch body the compiler folds into its condition's
    own line (observed live: a bare ``return``/``break`` right after an
    ``if``) leaves that body line with NO ``DA:`` record at all — not a zero
    count, an absence — so a never-taken path is checked on the *condition*
    line's branch data instead of the body line's (possibly-missing) hits.

    Requiring a taken arc too (not just "some arc reads 0") rules out the
    degenerate case where the *whole line* never ran: every arc would read 0
    then, which a bare ``any(hits == 0)`` check cannot tell apart from "one
    arc taken, the other not."
    """
    hits = sorted(b.hits.for_tier("system") for b in rec.lines[lineno].branches)
    return hits[0] == 0 and hits[-1] > 0


def capture_file(capture: Capture, name: str) -> CaptureFileCov | None:
    """The per-host ``capture.json`` entry whose path ends with *name*, or ``None``."""
    for rel, cov in capture.files.items():
        if rel.endswith(name):
            return cov
    return None


def assert_only_the_demo_is_fetched_from_the_two_hosts(cov_dir: Path) -> None:
    # The suite's own fixture installs only on the module guests — otto test never
    # touches a product verb, so no other host's leaf (in particular, no
    # container leaf on test3) can appear.
    # Dot entries are otto's own (the metadata sidecar); the capture's
    # ``.otto-stage`` scratch tree must be gone once collection is done.
    assert {d.name for d in cov_dir.iterdir() if d.is_dir() and not d.name.startswith(".")} == HOSTS
    assert not (cov_dir / ".otto-stage").exists()
    # The demo and the second consumer: host.install() installs both, the
    # demo first, and each keeps its own leaf under the one library.
    for host in HOSTS:
        assert sorted(p.name for p in (cov_dir / host).iterdir()) == [DEMO, DEMO2]
        for product in (DEMO, DEMO2):
            assert Capture.load(cov_dir / host / product / "capture.json").product == product


def assert_three_gcda_per_host(cov_dir: Path) -> None:
    # Each .gcda lands at its path under the module's cov_dir (the fetch keeps
    # the tree the runtime wrote), so it sits below the product leaf, not at
    # its top.
    for host in HOSTS:
        gcda = sorted((cov_dir / host / DEMO).rglob("*.gcda"))
        names = sorted(p.name for p in gcda)
        assert names == ["demo_main.gcda", "demo_parse.gcda", "demo_policy.gcda"], gcda
        assert all(p.stat().st_size > 0 for p in gcda)


def assert_run_log_reports_the_library_loaded_on_demand(log_dir: Path) -> None:
    # otto_kmodcov is a DEV TOOL here, not a product: nothing measures it, so it
    # can never be a `report.missing()` row and no partial-instrumentation
    # warning can name it. What the run log proves instead is the positive
    # fact — the demo pulled its own library up at install, on both hosts.
    # KmodProduct._ensure_library says so at INFO once per real load (never
    # when the library was already resident), and the run's verbose.log holds
    # it: a root-logger handler floored at INFO, so the line lands there
    # regardless of --log-level. The demo project names its kmodcov entry
    # `otto_kmodcov`, which is the name in the parentheses.
    verbose = (log_dir / "verbose.log").read_text()
    collapsed = " ".join(verbose.split())
    assert f"{FIRST}: {DEMO}: loading otto_kmodcov (otto_kmodcov)" in collapsed, verbose[-3000:]
    assert f"{SECOND}: {DEMO}: loading otto_kmodcov (otto_kmodcov)" in collapsed, verbose[-3000:]


def assert_store_has_the_three_demo_files(store: CoverageStore) -> None:
    # The second consumer, installed beside the demo, adds its one file.
    names = {Path(str(f.path)).name for f in store.files()}
    assert names == {"demo_main.c", "demo_parse.c", "demo_policy.c", "demo2_main.c"}


def assert_policy_paths_have_the_expected_hits(store: CoverageStore) -> None:
    rec = _record(store, "demo_policy.c")
    src = DEMO_SRC / "demo_policy.c"
    # FIFO/LIFO-full drop: once per host in COMMON (enqueue 5 into a full fifo queue).
    assert _hits(rec, _line_of(src, "return -ENOSPC;")) == 2
    # drop-oldest eviction: test1 only, the 5th enqueue into a 4-slot queue.
    # `_line_of` returns the FIRST match; the identical statement recurs in
    # the drain path, but the enqueue-path one is the intended line here.
    assert _hits(rec, _line_of(src, "q->head = (q->head + 1) % q->cap;")) == 1
    # The stop marker: test2 only (enqueue -1, drain). The bare `break;` body
    # may be folded into its `if (v < 0)` condition's own line, so the "taken
    # exactly once" fact is read off that condition line's branch data: a
    # two-way `if` whose least-taken arc was taken once.
    stop_marker_if = _line_of(src, "if (v < 0)")
    assert stop_marker_if in rec.lines, f"{rec.path}:{stop_marker_if} carries no coverage data"
    stop_marker_hits = sorted(b.hits.for_tier("system") for b in rec.lines[stop_marker_if].branches)
    assert stop_marker_hits[0] == 1, f"demo_policy.c:{stop_marker_if}: {stop_marker_hits}"
    # Never exercised on purpose: the -EBUSY guard and the switch's
    # unreachable `default:` arm, read off their guarding condition lines.
    assert has_a_taken_and_an_untaken_branch(rec, _line_of(src, "if (cap < q->len)"))
    assert has_a_taken_and_an_untaken_branch(rec, _line_of(src, "switch (q->policy) {"))


def assert_parse_hits_that_do_not_depend_on_folding(store: CoverageStore) -> None:
    rec = _record(store, "demo_parse.c")
    src = DEMO_SRC / "demo_parse.c"
    # drain <arg>, never sent: a folded single-statement body (`return
    # -EINVAL;`); "never taken" is read off its `if (arg)` guard.
    assert has_a_taken_and_an_untaken_branch(rec, _line_of(src, "if (arg)"))
    assert _hits(rec, _line_of(src, "*out = DEMO_DROP_OLDEST;")) == 1  # test1 only
    assert _hits(rec, _line_of(src, "*out = DEMO_LIFO;")) == 2  # both hosts


def assert_exit_routine_lines_are_hit_once_per_host(store: CoverageStore) -> None:
    rec = _record(store, "demo_main.c")
    src = DEMO_SRC / "demo_main.c"
    assert _hits(rec, _line_of(src, 'pr_info("unloaded after')) == 2
    assert _hits(rec, _line_of(src, "demo_queue_free(&queue);")) == 2
    assert _hits(rec, _line_of(src, 'pr_info("loaded, queue capacity')) == 2
    # Both hosts' mixes end with an extra enqueue (see TEST1_ONLY/TEST2_ONLY in
    # tests/project5/tests/test_kmod_demo.py), so the queue is non-empty at
    # unload time on both hosts and the exit-time drain branch fires twice.
    assert _hits(rec, _line_of(src, 'pr_info("draining')) == 2


def assert_policy_switch_records_branches(store: CoverageStore) -> None:
    rec = _record(store, "demo_policy.c")
    lr = rec.lines[_line_of(DEMO_SRC / "demo_policy.c", "switch (q->policy) {")]
    assert len(lr.branches) >= 3
    taken = [b for b in lr.branches if b.hits.for_tier("system") > 0]
    untaken = [b for b in lr.branches if b.hits.for_tier("system") == 0]
    assert taken  # fifo/lifo and drop-oldest taken
    assert untaken  # the default arm not


def assert_mid_suite_dump_does_not_double_count(cov_dir: Path) -> None:
    """Merge semantics, per host: two dumps of one run must not double count.

    test1's mix triggers a runtime dump right after its drop-oldest eviction,
    then teardown's uninstall triggers a second dump at unload. otto_kmodcov's
    own contract ("a dump never double counts, and two dumps of the same run
    add correctly") means the drop-oldest line reads exactly 1 hit, not 2.
    Checked on test1's PER-HOST ``capture.json`` — the raw retrieval before
    any cross-host merge — so a merge-stage bug cannot paper over a
    double-counting dump. test2 never runs `policy drop-oldest`, so the same
    line is absent (or 0) in its capture.
    """
    lineno = _line_of(DEMO_SRC / "demo_parse.c", "*out = DEMO_DROP_OLDEST;")
    test1_capture = Capture.load(cov_dir / FIRST / DEMO / "capture.json")
    test1_cov = capture_file(test1_capture, "demo_parse.c")
    assert test1_cov is not None, list(test1_capture.files)
    assert test1_cov.lines.get(lineno) == 1, test1_cov.lines
    test2_capture = Capture.load(cov_dir / SECOND / DEMO / "capture.json")
    test2_cov = capture_file(test2_capture, "demo_parse.c")
    if test2_cov is not None:
        assert test2_cov.lines.get(lineno, 0) == 0, test2_cov.lines


# ---- the module hosts, driven through the ``otto host`` verbs ---------------------------------
#
# The suites that run ``otto test`` check and clean up inside the child, where the hosts are
# objects (tests/project5/tests/test_kmod_demo.py). A suite that drives a host through the CLI
# does the same through these, which call the same ``module_hosts`` functions.

RunOnHost = Callable[[str, "list[str]"], "subprocess.CompletedProcess[str]"]
"""Run ``otto host <id> <argv>`` in the caller's project, lab and output directory."""

_OUTPUT_LINE = re.compile(r"@(?P<label>\S.*?)\s+>\s\|\s?(?P<text>.*)$")
"""One output line of a host. The label is the host's name, which may hold a space
(``ubumod1 qemu``: element and board)."""
ANSWER_END = "otto-answer-end"
"""What a command asked of a host ends by printing, followed by the host's id (:func:`asking`)."""


def host_output_lines(stdout: str) -> list[str]:
    """The lines a command printed, from otto's console log of a ``host exec``.

    The log prefixes each output line with ``INFO     @<host> > | `` (continuations with spaces
    instead of ``INFO``) and pads it; the echo of the command itself is ``@<host>   |`` with no
    ``>``, so it never reads as output. For a question that must be answered by one named host
    use :func:`answer_lines`.
    """
    return [m["text"].strip() for line in stdout.splitlines() if (m := _OUTPUT_LINE.search(line))]


def asking(command: str, host_id: str) -> str:
    """*command* with the end of its answer marked: it prints the marker only when it succeeded.

    The marker names *host_id*, the host the question is sent to, so an answer is recognisable
    as complete and as that host's own.
    """
    return f"{command} && echo {ANSWER_END}-{host_id}"


def answer_lines(stdout: str, host_id: str) -> list[str]:
    """The lines *host_id* answered a question made with :func:`asking`.

    The answer is the lines logged under the same host label as the marker, before it. Output
    with no marker (the command failed or was cut off, or another host's lines only) is not an
    answer, and reading it as "nothing" would read an unanswered question as "nothing is
    loaded".

    Raises:
        RuntimeError: The output holds no marker for *host_id*, or more than one.
    """
    pairs = [
        (m["label"], m["text"].strip())
        for line in stdout.splitlines()
        if (m := _OUTPUT_LINE.search(line))
    ]
    marker = f"{ANSWER_END}-{host_id}"
    ends = [i for i, (_, text) in enumerate(pairs) if text == marker]
    if len(ends) != 1:
        raise RuntimeError(
            f"no complete answer from {host_id}: its end marker {marker!r} appears {len(ends)} "
            f"times in the output:\n{stdout}"
        )
    label = pairs[ends[0]][0]
    return [text for who, text in pairs[: ends[0]] if who == label]


def _on(run: RunOnHost, host_id: str, command: str) -> list[str]:
    """Ask *host_id* *command* through ``host exec``; the lines it answered."""
    result = run(host_id, ["exec", asking(command, host_id)])
    if result.returncode != 0:
        raise RuntimeError(f"`{command}` on {host_id} exited {result.returncode}: {result.stderr}")
    return answer_lines(result.stdout, host_id)


def require_module_hosts_on_the_built_kernel(
    run: RunOnHost, hosts: ModuleHosts = _DEFINITION
) -> None:
    """Refuse, before anything is loaded, a module host whose own ``uname -r`` is not *hosts*'.

    The CLI form of :func:`~tests._fixtures.module_hosts.require_kernel_release`; both end in
    :func:`~tests._fixtures.module_hosts.check_kernel_releases`.
    """
    found = {}
    for host_id in hosts.ids:
        lines = _on(run, host_id, "uname -r")
        if len(lines) != 1:
            raise RuntimeError(f"`uname -r` on {host_id} printed {lines!r}, not one release")
        found[host_id] = lines[0]
    check_kernel_releases(hosts, found)


def _settle_into(
    sweep: Sweep,
    run: RunOnHost,
    host_id: str,
    steps: "Sequence[list[str]]",
    modules: "Sequence[str]",
) -> None:
    def verb(argv: list[str]) -> None:
        result = run(host_id, argv)
        if result.returncode != 0:
            raise RuntimeError(f"exited {result.returncode}: {result.stdout}\n{result.stderr}")

    for argv in steps:
        sweep.attempt(f"{host_id}: {' '.join(argv)}", lambda argv=argv: verb(argv))
    sweep.attempt(f"{host_id}: cleanup", lambda: verb(["cleanup"]))
    sweep.attempt(f"{host_id}: is-clean", lambda: verb(["is-clean"]))
    sweep.expect_unloaded(
        host_id, modules, lambda: "\n".join(_on(run, host_id, "cat /proc/modules"))
    )


def settle_through_otto(
    run: RunOnHost,
    host_id: str,
    steps: "Sequence[list[str]]",
    modules: "Sequence[str]",
) -> None:
    """Leave nothing of a case on *host_id*: try every verb of *steps*, then ask the host.

    Each of *steps* is the argv after the host id. ``cleanup`` follows and ``is-clean`` must then
    hold, so no staged file and no counter stays. Last, the host is asked what is loaded, and any
    of *modules* (what the case loads, no more: a module someone else holds is not its failure)
    still there fails the clean-up.

    Raises:
        CleanupError: A step failed, a module is still loaded, or the host could not be asked.
    """
    sweep = Sweep()
    _settle_into(sweep, run, host_id, steps, modules)
    sweep.finish()


def leave_guests_clean(run: RunOnHost, hosts: ModuleHosts = _DEFINITION) -> None:
    """After an ``otto test`` run has collected its counters: leave nothing on the guests.

    The child unloads what it loaded but cannot clean up: ``otto test`` collects the counters
    after its sessions end (``src/otto/suite/run.py``, ``sessions.run()`` and then
    ``_post_run_coverage_beside``), and ``cleanup`` removes them. So the suite that started the
    run calls this when its assertions are done, on every path.
    """
    sweep = Sweep()
    for host_id in hosts.ids:
        _settle_into(sweep, run, host_id, [], DEMO_MODULES)
    sweep.finish()


# ---- the one runner of the demo suites ----------------------------------------------------------


def run_otto_in_module_lab(argv: "list[str]", *, xdir: Path, timeout: int):
    """Run ``otto`` with *argv* in project5, in the module hosts' lab (a report: with ``unix`` too).

    Raises:
        AssertionError: It exited non-zero; the message holds its output.
    """
    hosts = module_hosts()
    lab = hosts.report_lab if argv[:2] == ["cov", "report"] else hosts.lab
    result = run_otto(argv, xdir=xdir, roots=PROJECT5, lab=lab, timeout=timeout)
    if result.returncode != 0:
        raise AssertionError(
            f"otto --lab {lab} {' '.join(argv)} exited {result.returncode}\n"
            f"{result.stdout}\n{result.stderr}"
        )
    return result


def run_on_module_host(host_id: str, argv: "list[str]", *, xdir: Path, timeout: int = 120):
    """``otto host <host_id> <argv>`` in project5, in the module hosts' lab."""
    return run_otto(
        ["host", host_id, *argv],
        xdir=xdir,
        roots=PROJECT5,
        lab=module_hosts().lab,
        timeout=timeout,
    )


@contextlib.contextmanager
def guests_cleaned_after(xdir: Path) -> Iterator[None]:
    """The run's counters are collected and read inside; the guests are cleaned on every path."""
    try:
        yield
    finally:
        leave_guests_clean(
            lambda host_id, argv: run_on_module_host(host_id, argv, xdir=xdir, timeout=300),
            module_hosts(),
        )


def run_demo_suite(suite: str, *, xdir: Path, report_dir: Path) -> Path:
    """Run project5's *suite* with coverage, then report it; return the run's log directory.

    The caller reads the run's counters inside :func:`guests_cleaned_after`.
    """
    run_otto_in_module_lab(["test", "--cov", "--cov-clean", suite], xdir=xdir, timeout=900)
    (log_dir,) = sorted(layout.command_output_dir(xdir, "test").glob("*"))
    run_otto_in_module_lab(
        ["cov", "report", str(log_dir), "--dir", str(report_dir)], xdir=xdir, timeout=120
    )
    return log_dir
