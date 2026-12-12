"""Snapshot and restore otto's logging-management state around a block.

The one logger-state isolation of the test suite. ``tests/conftest.py``'s
autouse ``_restore_otto_logger_state`` wraps every test in it, and
``tests.conformance._sinks`` wraps the sinks it installs around a block in it,
so both hand back the same state by the same steps.
"""

import atexit
import contextlib
import dataclasses
import logging
from collections.abc import Iterator


@contextlib.contextmanager
def preserved_logger_state() -> Iterator[None]:
    """Snapshot-restore otto's logging-management state around the block.

    It restores the state from before the block rather than resetting to
    defaults: a reset destroys state that existed before, so a module-scoped
    fixture's logging setup died with its first test's teardown while later
    tests in the module silently ran against defaults. Restoring the snapshot
    keeps the isolation (retention or output-dir config from one block cannot
    leak into the next) because, by induction, every block starts from and
    hands back the worker's state from before it.

    What restore means here: a listener the block created is stopped and its
    handlers closed (its thread must not outlive the block), the CLI's stream
    proxies are taken out of ``sys.stdout``/``sys.stderr``, and the
    ``_stop_listener`` atexit hook registered with it is unregistered; other
    atexit hooks the block registered are unregistered;
    ``management._state`` is rebound to the snapshot copy; handlers, level and
    propagate on the ``'otto'`` logger, and handlers and level on the root
    logger (where otto's installers hang the console handler and the
    QueueHandler), are put back as found, membership and order.

    Third-party logger levels are restored too, and that half is load-bearing:
    ``install_console`` pins ``asyncssh``/``asyncio``/``aiosqlite`` (plus what
    a project's ``[logging.levels]`` names) on every install, and several test
    venues install without ``management.reset()`` afterwards. Each logger otto
    floored inside the block goes back to the level it had before it
    (``NOTSET`` when it had none), so an outer fixture's own floor survives
    its inner tests, and a level set by hand before the block is kept.

    Stated limits, none with a live venue today: a listener live at snapshot
    time that the block itself stops cannot be resurrected (pytest never wires
    otto logging before tests); a handler that was in the snapshot and got
    fanned into a block-created listener is closed with that listener yet
    re-attached here; a level the block sets by hand on a logger otto does not
    floor is not put back. The restore is wrapped so a raising stop or close
    cannot skip the state rebind: a skipped restore would be permanent for the
    worker, because the next test would snapshot the polluted state as its
    baseline.
    """
    from otto.logger import management

    otto_logger = logging.getLogger("otto")
    root_logger = logging.getLogger()
    # `dataclasses.replace` re-passes field values BY REFERENCE, so every
    # mutable collection on _LogConfig must be copied explicitly or the
    # "snapshot" silently adopts whatever the test appends to it. The handler /
    # listener fields are deliberately left shared: those are live objects the
    # restore hands back, not values it is snapshotting.
    saved = dataclasses.replace(
        management._state,
        floored_loggers=list(management._state.floored_loggers),
        level_overrides=dict(management._state.level_overrides),
        stream_proxies=dict(management._state.stream_proxies),
        dead_routes=dict(management._state.dead_routes),
    )
    # Pre-test levels of every logger that carries one, so teardown can hand a
    # logger otto floors back to its own level rather than blanket-reset it.
    # Not only the loggers already floored: a level set directly before the
    # block on a logger otto first floors inside it (``asyncssh`` quieted by
    # hand, then an install) would otherwise come back as NOTSET.
    saved_floored_levels = {
        name: logger.level
        for name, logger in list(logging.root.manager.loggerDict.items())
        if isinstance(logger, logging.Logger) and logger.level != logging.NOTSET
    }
    saved_handlers = list(otto_logger.handlers)
    saved_level = otto_logger.level
    saved_propagate = otto_logger.propagate
    saved_root_handlers = list(root_logger.handlers)
    saved_root_level = root_logger.level
    try:
        yield
    finally:
        state = management._state
        try:
            # Stop and close a listener the test created; a pre-existing one
            # (none in any current venue — see docstring) is left running for
            # restore. install_sinks registers the _stop_listener atexit hook
            # unconditionally with each wired listener — drop it with the
            # listener it belongs to (idempotent at exit anyway, but the registry
            # should describe reality).
            if state.listener is not None and state.listener is not saved.listener:
                if getattr(state.listener, "_thread", None) is not None:
                    state.listener.stop()
                for handler in state.listener.handlers:
                    handler.close()
                if saved.listener is None:
                    atexit.unregister(management._stop_listener)
            # Unregister the flag-guarded atexit hook the test registered
            # (restore, don't reset: hooks registered before the test stay).
            if state.atexit_registered and not saved.atexit_registered:
                atexit.unregister(management._stop_listener)
                atexit.unregister(management._print_output_dir)
        finally:
            # The rebind and logger restore must happen even if a stop/close
            # above raised — see docstring: a skipped snapshot restore is
            # permanent pollution, not a one-test glitch.
            #
            # sys.stdout/sys.stderr are process state, not _state: a test that ran
            # the CLI path (create_output_dir) left its stream proxies there, and
            # rebinding _state would not take them out. The same helper reset()
            # uses, after the listener above has stopped; it touches a stream only
            # while a proxy is still installed in it.
            management._restore_streams()
            #
            # Hand back every logger otto's noise floor pinned during the test,
            # BEFORE the rebind (the post-test state is the only record of what was
            # pinned). A name that carried a level at snapshot time gets that level
            # back; one with none goes to NOTSET.
            for name in state.floored_loggers:
                logging.getLogger(name).setLevel(saved_floored_levels.get(name, logging.NOTSET))
            management._state = saved
            for handler in list(otto_logger.handlers):
                if handler not in saved_handlers:
                    otto_logger.removeHandler(handler)
            for handler in saved_handlers:
                if handler not in otto_logger.handlers:
                    otto_logger.addHandler(handler)
            if otto_logger.handlers != saved_handlers:
                # Same membership, wrong order (a test removed + re-added a
                # snapshot handler): restore order too — handler order decides
                # emit order.
                otto_logger.handlers[:] = list(saved_handlers)
            otto_logger.setLevel(saved_level)
            otto_logger.propagate = saved_propagate
            # Same restore for ROOT, where otto's installers hang the console
            # handler and the QueueHandler since the 2026-08-30 root-capture
            # cutover. The HANDLER half is the load-bearing one: nothing else puts
            # them back, so a test that ran init_cli_logging would otherwise leave
            # otto's Rich console handler live for every later test on this worker.
            # The LEVEL half is belt-and-braces, not the harness's own guarantee:
            # pyproject sets the `log_level` ini, so _pytest.logging's
            # `catching_logs` snapshots and restores root's level around EVERY test
            # phase, and its restore runs after fixture finalisers — root-level
            # pollution cannot cross a test boundary here today (verified with a
            # scratch session carrying no restore fixture at all). Kept because it
            # costs nothing and becomes load-bearing the day that ini key moves.
            for handler in list(root_logger.handlers):
                if handler not in saved_root_handlers:
                    root_logger.removeHandler(handler)
            for handler in saved_root_handlers:
                if handler not in root_logger.handlers:
                    root_logger.addHandler(handler)
            if root_logger.handlers != saved_root_handlers:
                root_logger.handlers[:] = list(saved_root_handlers)
            root_logger.setLevel(saved_root_level)
