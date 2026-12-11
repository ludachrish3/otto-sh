"""Every ``asyncio.gather`` in otto is a fan-out through ``otto.fan_out`` or a named exception.

``otto --no-concurrency`` reaches a fan-out only when that fan-out awaits
through :func:`otto.fan_out.fan_out`. A new ``asyncio.gather``,
``gather_cancelling`` or ``TaskGroup`` in ``src/otto`` is therefore either
moved onto the helper or added to :data:`STRUCTURAL` with the reason it must
stay concurrency: it runs *alongside* its caller (a reader, a loop, a timer),
or it joins tasks that are already running, or it is cleanup bounded by one
teardown deadline.
"""

import ast
from pathlib import Path

from tests._fixtures.paths import CHECKOUT_ROOT

SRC = CHECKOUT_ROOT / "src" / "otto"

GATHERS = {"gather", "gather_cancelling", "TaskGroup"}

STRUCTURAL: dict[tuple[str, str], str] = {
    ("fan_out.py", "_together"): "the helper's own concurrent arm, and its drain",
    ("fan_out.py", "fan_out"): "the helper's concurrent arm for recancel=True",
    ("cancel_safe.py", "gather_cancelling"): "the cancel-safe gather the helper runs on",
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
        "joins the collection task it cancelled"
    ),
}


def _qualname(stack: list[ast.AST]) -> str:
    return ".".join(
        node.name
        for node in stack
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    )


def _gather_sites() -> set[tuple[str, str]]:
    sites: set[tuple[str, str]] = set()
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
                    sites.add((path.relative_to(SRC).as_posix(), _qualname(stack)))
            for child in ast.iter_child_nodes(node):
                visit(child)
            stack.pop()

        visit(tree)
    return sites


def test_every_gather_outside_the_helper_is_a_named_structural_site() -> None:
    found = _gather_sites()
    unnamed = sorted(found - STRUCTURAL.keys())
    assert not unnamed, (
        "a fan-out must await through otto.fan_out.fan_out, so --no-concurrency reaches "
        f"it; move these onto it, or name them in STRUCTURAL with a reason: {unnamed}"
    )


def test_no_structural_entry_has_gone_stale() -> None:
    stale = sorted(STRUCTURAL.keys() - _gather_sites())
    assert not stale, f"STRUCTURAL names sites that no longer gather: {stale}"
