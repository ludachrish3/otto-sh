"""Issue #1738: a run prints an exception's notes on Python 3.10 too (Hypothesis's example)."""

import subprocess
import sys
import textwrap

import pytest

_PROBE = textwrap.dedent(
    """
    import sys
    import traceback

    if sys.argv[1] != "fresh":
        # What Typer does before any test runs: replace the default excepthook,
        # so exceptiongroup's import-time patch is skipped.
        sys.excepthook = lambda *exc: None
        if sys.version_info < (3, 11):
            import exceptiongroup  # noqa: F401 -- imported under the foreign hook, as pytest does
    hook = sys.excepthook

    if sys.argv[1] in {"fix", "fresh"}:
        from otto.suite.run import _show_exception_notes

        _show_exception_notes()
        _show_exception_notes()  # idempotent
    if sys.argv[1] == "fresh":
        # The backport's own hook, or the default on 3.11+: what importing
        # pytest (which imports the backport) leaves anyway.
        name = getattr(sys.excepthook, "__name__", "")
        assert sys.excepthook is hook or name == "exceptiongroup_excepthook"
    else:
        assert sys.excepthook is hook, "a foreign hook must be left as it was"
    err = AssertionError("boom")
    err.__notes__ = ["Failing test case: test_x(n=0)"]
    print("".join(traceback.format_exception_only(type(err), err)))
    """
)


def _probe(mode: str) -> str:
    done = subprocess.run(
        [sys.executable, "-c", _PROBE, mode], capture_output=True, text=True, check=True
    )
    return done.stdout


def test_a_note_is_printed_under_a_foreign_excepthook():
    assert "Failing test case: test_x(n=0)" in _probe("fix")


def test_a_fresh_process_prints_the_note_too():
    """A library caller's first run_tests imports the backport itself, as pytest would."""
    assert "Failing test case: test_x(n=0)" in _probe("fresh")


@pytest.mark.skipif(sys.version_info >= (3, 11), reason="3.11+ prints notes natively")
def test_without_the_fix_a_foreign_excepthook_hides_the_note():
    """The control: the probe does reproduce the bug on 3.10."""
    assert "Failing test case" not in _probe("control")


def test_run_tests_applies_the_fix_before_it_runs_anything(monkeypatch):
    from otto.suite import run as run_module

    class AppliedError(Exception):
        pass

    def spy() -> None:
        raise AppliedError

    monkeypatch.setattr(run_module, "_show_exception_notes", spy)
    with pytest.raises(AppliedError):
        run_module.run_tests(names=["test_anything"], output_dir=None)
