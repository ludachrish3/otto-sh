"""Every gather and started task in otto is a fan-out through ``otto.fan_out`` or is named here.

``otto --no-concurrency`` reaches a fan-out only when that fan-out awaits
through :func:`otto.fan_out.fan_out`. A new ``asyncio.gather``,
``gather_cancelling``, ``TaskGroup``, ``create_task`` or ``ensure_future`` in
``src/otto`` is therefore either moved onto the helper or added to
:data:`STRUCTURAL` with the reason it must stay on asyncio: it runs
*alongside* its caller (a reader, a loop, a timer), or it is one side of a
race, or it joins tasks that are already running, or it is cleanup bounded by
one teardown deadline. Awaited one at a time, each of those would deadlock or
change meaning. ``otto.fan_out``'s module docstring lists the kinds.
"""

import ast
from collections import Counter
from pathlib import Path

from tests._fixtures.paths import CHECKOUT_ROOT

SRC = CHECKOUT_ROOT / "src" / "otto"

GATHERS = {"gather", "gather_cancelling", "TaskGroup", "create_task", "ensure_future"}

STRUCTURAL: dict[tuple[str, str], str] = {
    ("fan_out.py", "_together"): "the helper's own concurrent arm, and its drain",
    ("fan_out.py", "fan_out"): "the helper's concurrent arm for recancel=True",
    ("cancel_safe.py", "gather_cancelling"): "the cancel-safe gather the helper runs on",
    ("cancel_safe.py", "_started"): "start the validated branches for ordered readers and gather",
    ("lifecycle.py", "compensate"): "joins the one compensation task it already started",
    ("coverage/capture/gcov_run.py", "run_argv"): (
        "joins a child's stdout and stderr readers and its exit waiter after cancelling "
        "them; the readers must run alongside the process"
    ),
    ("host/session.py", "SessionManager.close_all"): (
        "cleanup: a host's named sessions close together under the one teardown deadline"
    ),
    ("host/transfer/nc.py", "_join_cancelled"): "joins one task it has just cancelled",
    ("monitor/collector.py", "MetricCollector.close"): (
        "cleanup: the monitored hosts close together under the one teardown deadline"
    ),
    ("monitor/collector.py", "MetricCollector.run._bucket_loop"): (
        "the tick's sleep runs alongside its collection: the period is the longer of "
        "the two, not their sum"
    ),
    ("monitor/collector.py", "MetricCollector.run"): (
        "the monitor's loops (one per interval bucket, plus tunnel discovery) run for "
        "the whole session; in order, the first would never return"
    ),
    ("monitor/collector.py", "MetricCollector._tunnel_loop"): (
        "the discovery tick's sleep runs alongside its pass, as a bucket's does"
    ),
    ("monitor/runner.py", "_cancel_and_join"): "joins tasks it has just cancelled",
    ("suite/monitor_fixture.py", "MonitorHandle.stop"): "joins the collection task it cancelled",
    ("suite/plugin.py", "OttoPlugin._otto_class_monitor_task"): (
        "starts the class's collection beside its tests, then joins the task it cancelled"
    ),
    ("cancel_safe.py", "await_within"): (
        "one side of a race: the one await against its timeout, so it must be a task"
    ),
    ("host/host.py", "BaseHost._exec_spawned"): (
        "start-then-return: the command runs beside the wait for its first typed key, "
        "and the caller gets the running task back"
    ),
    ("host/interact.py", "_run_bridge"): (
        "the stdin and remote pumps of an interactive session run alongside each other "
        "until either ends"
    ),
    ("host/output_codec.py", "PatternReader._pull_buffered"): (
        "one read started and cancelled within a loop turn, to pull what is already buffered"
    ),
    ("host/transfer/nc.py", "NcFileTransfer._get_files_nc._get_one"): (
        "the remote sender runs alongside the local receiver of the same file"
    ),
    ("host/transfer/nc.py", "NcFileTransfer._spawn_listener"): (
        "start-then-return: the listener must be running before its sender dials"
    ),
    ("invocation.py", "_sweep"): (
        "cleanup: each host closes as its dependents finish, all under the one teardown "
        "deadline; a wake-up task races the closes"
    ),
    ("lifecycle.py", "_CommandRun._main"): (
        "the command's body is a task so a signal can cancel it and a deadline can race it"
    ),
    ("lifecycle.py", "_CommandRun._race_force"): (
        "a race: one await against the forced-stop signal"
    ),
    ("monitor/collector.py", "MetricCollector.spawn_collection"): (
        "start-then-return: collection runs for the session, beside its caller"
    ),
    ("monitor/event_ops.py", "run_locked_in_phases"): (
        "one shielded task, so a cancel cannot cut a write between its two phases"
    ),
    ("monitor/runner.py", "run_bounded"): (
        "the dashboard server runs alongside collection, raced against the stop signal"
    ),
    ("monitor/server.py", "MonitorServer.serve"): (
        "the web server runs in the background for as long as the dashboard is up"
    ),
    ("monitor/session.py", "MonitorSession.spawn"): (
        "start-then-return: collection runs for the session, beside its caller"
    ),
}


COUNTS: dict[tuple[str, str], int] = {
    ("coverage/capture/gcov_run.py", "run_argv"): 4,
    ("fan_out.py", "_together"): 3,
    ("host/host.py", "BaseHost._exec_spawned"): 2,
    ("host/interact.py", "_run_bridge"): 2,
    ("invocation.py", "_sweep"): 2,
    ("lifecycle.py", "compensate"): 2,
    ("lifecycle.py", "_CommandRun._race_force"): 2,
    ("suite/plugin.py", "OttoPlugin._otto_class_monitor_task"): 2,
}
"""How many gathers and started tasks a :data:`STRUCTURAL` function holds, when not one.

A reason covers the sites it was written for. A site added later to a named
function changes its count and fails the test, so it is looked at too.
"""


def _qualname(stack: list[ast.AST]) -> str:
    return ".".join(
        node.name
        for node in stack
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    )


def _gather_sites() -> Counter[tuple[str, str]]:
    """Count the gathers and started tasks in each function of ``src/otto``."""
    sites: Counter[tuple[str, str]] = Counter()
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        stack: list[ast.AST] = []

        def visit(node: ast.AST, path: Path = path, stack: list[ast.AST] = stack) -> None:
            stack.append(node)
            if isinstance(node, ast.Call):
                func = node.func
                name = (
                    func.attr
                    if isinstance(func, ast.Attribute)
                    else func.id
                    if isinstance(func, ast.Name)
                    else ""
                )
                if name in GATHERS:
                    sites[(path.relative_to(SRC).as_posix(), _qualname(stack))] += 1
            for child in ast.iter_child_nodes(node):
                visit(child)
            stack.pop()

        visit(tree)
    return sites


def test_every_gather_outside_the_helper_is_a_named_structural_site() -> None:
    found = _gather_sites()
    unnamed = sorted(found.keys() - STRUCTURAL.keys())
    assert not unnamed, (
        "a fan-out must await through otto.fan_out.fan_out (otto.gather), so "
        "--no-concurrency reaches it; move these onto it, or name them in STRUCTURAL "
        f"with the reason they must stay on asyncio: {unnamed}"
    )


def test_no_structural_entry_has_gone_stale() -> None:
    stale = sorted(STRUCTURAL.keys() - _gather_sites().keys())
    assert not stale, f"STRUCTURAL names sites that no longer gather or start a task: {stale}"


def test_no_named_function_has_gained_a_gather_or_a_task() -> None:
    """A reason covers the sites it was written for, not one added to the function later."""
    found = _gather_sites()
    changed = {
        site: (found[site], COUNTS.get(site, 1))
        for site in STRUCTURAL
        if found[site] != COUNTS.get(site, 1)
    }
    assert not changed, (
        "these functions hold a different number of gathers and started tasks than "
        "their STRUCTURAL reason was written for, as {site: (found, named)}; move a "
        f"new fan-out onto otto.fan_out, or widen the reason and its COUNTS: {changed}"
    )
