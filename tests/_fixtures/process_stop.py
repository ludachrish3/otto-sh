"""Test controls for stopping local processes."""

import pytest

from otto.host import process_stop


def short_term_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    """Allow half a second between TERM and KILL in tests that exercise escalation.

    A process that ignores TERM still requires KILL. Only the time the test
    spends waiting for that escalation changes.
    """
    monkeypatch.setattr(process_stop, "_EXEC_REAP_TIMEOUT", 0.5)
