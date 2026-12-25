"""What a test reads of a live otto's log: the runs' own files, and nothing else under the xdir."""

from datetime import datetime, timezone
from pathlib import Path

from otto import layout
from tests.e2e._otto_subprocess import verbose_log_text


def _run(xdir: Path, command: str, second: int, text: str) -> None:
    name = layout.run_dir_name(datetime(2026, 1, 2, 3, 4, second, tzinfo=timezone.utc))
    run = layout.command_output_dir(xdir, command) / name
    run.parent.mkdir(parents=True, exist_ok=True)
    layout.make_run_dir(run)
    (run / "verbose.log").write_text(text)


def test_every_run_s_log_is_read_oldest_first(tmp_path):
    _run(tmp_path, "monitor", 2, "second\n")
    _run(tmp_path, "monitor", 1, "first\n")

    assert verbose_log_text(tmp_path) == "first\n\nsecond\n"


def test_a_run_that_has_not_logged_yet_reads_as_nothing(tmp_path):
    name = layout.run_dir_name(datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc))
    run = layout.command_output_dir(tmp_path, "monitor") / name
    run.parent.mkdir(parents=True)
    layout.make_run_dir(run)

    assert verbose_log_text(tmp_path) == ""


def test_an_xdir_with_no_run_reads_as_nothing(tmp_path):
    assert verbose_log_text(tmp_path) == ""
    assert verbose_log_text(tmp_path / "absent") == ""


def test_nothing_outside_a_run_is_read(tmp_path):
    """otto's home sits in the xdir and a live otto renames directories in it,
    so a walk of the whole xdir can meet one that is gone by the time it is
    entered. Only a run's own file is opened."""
    _run(tmp_path, "monitor", 1, "the run\n")
    publishing = tmp_path / "otto-home" / "sut" / "completion" / "registered.publishing"
    publishing.mkdir(parents=True)
    (publishing / "verbose.log").write_text("not a run's log\n")

    assert verbose_log_text(tmp_path) == "the run\n"
