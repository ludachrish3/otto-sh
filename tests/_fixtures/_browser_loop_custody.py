"""Custody of Playwright's sync dispatcher loop between tests (issue #1607).

Playwright's sync API runs its event loop inside a greenlet and parks it there,
and after every sync call it marks that loop as running on the calling thread
(``playwright/_impl/_greenlets.py``: ``wait_for_future`` ends with
``asyncio._set_running_loop(loop)``). asyncio's running-loop slot is
thread-local, not greenlet-local, so for the whole life of pytest-playwright's
session-scoped ``playwright`` fixture the main thread reads as running a loop.
Every later test on that process which drives a loop of its own (pytest-asyncio's
``Runner.run``, ``asyncio.run``, ``run_until_complete``) then dies with
"Runner.run() cannot be called from a running event loop" / "Cannot run the event
loop while another loop is running", on code that has nothing to do with a browser.

So the harness holds that loop between tests instead of leaving it in the slot:

* :func:`park` takes it out at the test boundary (``tests/conftest.py``'s
  teardown hook), after the browser test and its fixtures are done with it.
* :func:`unpark` puts it back right before Playwright runs again: before a test
  whose fixture closure includes a pytest-playwright fixture, before any
  pytest-playwright fixture sets up (covers ``request.getfixturevalue("page")``),
  and before any of them tears down (covers the session fixtures' ``close`` /
  ``stop`` at the end of a session whose last test is not a browser test).

Playwright needs the slot set while its dispatcher runs: its coroutines call
``asyncio.get_running_loop()``, which would raise with the slot empty.
"""

from __future__ import annotations

import asyncio
from typing import Any

_PLAYWRIGHT_FIXTURE_MODULE = "pytest_playwright"

_parked: asyncio.AbstractEventLoop | None = None


def _is_playwright_plugin_fixture(fixturedef: Any) -> bool:
    func = getattr(fixturedef, "func", None)
    module = getattr(func, "__module__", "") or ""
    return module == _PLAYWRIGHT_FIXTURE_MODULE or module.startswith(
        _PLAYWRIGHT_FIXTURE_MODULE + "."
    )


def drives_playwright(fixturedef: Any, request: Any) -> bool:
    """Is *fixturedef* a pytest-playwright fixture whose closure reaches ``playwright``?

    That is ``page``, ``context``, ``browser`` and the rest of the chain, whose
    setup or teardown runs the dispatcher. Not the plugin's fixtures that set up
    for every test whether it uses a browser or not (``delete_output_dir``,
    ``_pw_trace_api_requests``): handing the loop back there would put it in a
    plain test's way.
    """
    if not _is_playwright_plugin_fixture(fixturedef):
        return False
    manager = request._fixturemanager
    node = getattr(request, "_pyfuncitem", None) or request.node
    seen: set[str] = set()
    stack = [fixturedef]
    while stack:
        current = stack.pop()
        if current.argname == "playwright" and _is_playwright_plugin_fixture(current):
            return True
        for name in current.argnames:
            if name in seen:
                continue
            seen.add(name)
            defs = manager.getfixturedefs(name, node)
            if defs:
                stack.append(defs[-1])
    return False


def uses_playwright(item: Any) -> bool:
    """Does *item*'s static fixture closure include pytest-playwright's ``playwright``?

    The same test pytest-playwright itself applies (``_pw_trace_api_requests``).
    """
    return "playwright" in getattr(item, "fixturenames", ())


def park(loop: asyncio.AbstractEventLoop) -> None:
    """Take Playwright's dispatcher *loop* off this thread's running-loop slot."""
    global _parked  # noqa: PLW0603 — module-level custody slot
    asyncio._set_running_loop(None)
    _parked = loop


def unpark() -> None:
    """Put a parked dispatcher loop back in the running-loop slot, if one is parked.

    A loop that has closed meanwhile (Playwright stopped) is dropped instead.
    """
    global _parked
    loop, _parked = _parked, None
    if loop is None or loop.is_closed():
        return
    asyncio._set_running_loop(loop)


def parked() -> asyncio.AbstractEventLoop | None:
    """The loop currently in custody (for tests and diagnostics)."""
    return _parked
