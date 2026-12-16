"""``synchronous.log``: a run's ``verbose.log`` regrouped by lane.

The file has two writers, the run closing its log files and ``otto log sort``
after the fact, and one function behind both. The tests here drive both
through real sinks and a real fan-out, and compare the two files byte for
byte.
"""

import asyncio
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from otto import layout
from otto.fan_out import fan_out
from otto.layout import SYNCHRONOUS_LOG, VERBOSE_LOG
from otto.logger import management
from otto.logger.formatters import split_lane
from otto.logger.synchronous import (
    lane_heading,
    synchronous_text,
    write_synchronous_log,
)

runner = CliRunner()
log = logging.getLogger("otto.test.synchronous")


@pytest.fixture(autouse=True)
def _clean_management() -> Iterator[None]:
    management.reset()
    yield
    management.reset()


async def _chatter(host: str) -> None:
    """Log three lines, giving way after each so a sibling's line lands between them."""
    for step in range(3):
        log.info("%s step %d", host, step)
        await asyncio.sleep(0)


def _run_two_hosts(xdir: Path) -> Path:
    """Run a two-host fan-out under real sinks; return the run directory, sinks still open."""
    management.init_cli_logging(xdir=xdir, log_level="INFO", keep_days=7)
    out = management.create_output_dir("run", "deploy")
    layout.command_file(out).write_text("otto --lab unix run deploy\n", encoding="utf-8")
    log.info("before the hosts")

    async def body() -> None:
        await fan_out([_chatter("test1"), _chatter("test2")], lanes=["test1", "test2"])

    asyncio.run(body())
    log.info("after the hosts")
    return out


def _sections(text: str) -> dict[str, list[str]]:
    """Return each lane section's lines, keyed by lane, in file order."""
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in text.splitlines():
        if line.startswith("==== LANE: "):
            current = sections.setdefault(
                line.removeprefix("==== LANE: ").removesuffix(" ===="), []
            )
        elif current is not None and line:
            current.append(line)
    return sections


def test_interleaved_hosts_get_contiguous_sections_and_sort_rebuilds_the_same_file(
    tmp_path: Path,
) -> None:
    out = _run_two_hosts(tmp_path)
    management.reset()  # the run closes its log files

    # The precondition the file exists for: verbose.log has the two hosts' lines mixed.
    lanes = [
        tagged.lane
        for line in (out / VERBOSE_LOG).read_text().splitlines()
        if (tagged := split_lane(line)) is not None
    ]
    assert lanes == ["main", "test1", "test2", "test1", "test2", "test1", "test2", "main"]

    written = (out / SYNCHRONOUS_LOG).read_text()
    sections = _sections(written)
    assert list(sections) == ["main", "test1", "test2"]
    assert [line.split("] ", 1)[1] for line in sections["test1"]] == [
        "test1 step 0",
        "test1 step 1",
        "test1 step 2",
    ]
    assert [line.split("] ", 1)[1] for line in sections["test2"]] == [
        "test2 step 0",
        "test2 step 1",
        "test2 step 2",
    ]
    assert [line.split("] ", 1)[1] for line in sections["main"]] == [
        "before the hosts",
        "after the hosts",
    ]

    from otto.cli.log import log_app

    (out / SYNCHRONOUS_LOG).unlink()
    result = runner.invoke(log_app, ["sort", str(out)])
    assert result.exit_code == 0, result.output
    assert result.output == f"{out.resolve() / SYNCHRONOUS_LOG}\n"
    assert (out / SYNCHRONOUS_LOG).read_text() == written


def test_the_title_names_the_command_the_run_and_its_start(tmp_path: Path) -> None:
    out = _run_two_hosts(tmp_path)
    management.reset()

    head = (out / SYNCHRONOUS_LOG).read_text().splitlines()[:5]
    first = (out / VERBOSE_LOG).read_text().splitlines()[0]
    assert head == [
        "TITLE: otto --lab unix run deploy",
        f"Run: run/{out.name}",
        f"Started: {' '.join(first.split(' ')[:2])}",
        "Lanes: main, test1, test2",
        "",
    ]


def test_verbose_log_keeps_time_order_and_every_line_carries_its_lane(tmp_path: Path) -> None:
    out = _run_two_hosts(tmp_path)
    management.reset()

    lines = (out / VERBOSE_LOG).read_text().splitlines()
    assert all(split_lane(line) is not None for line in lines)
    assert "[INFO ] [test1] test1 step 0" in lines[1]
    # console.log is as it was: no lane on its lines.
    assert "[test1]" not in (out / "console.log").read_text()


def test_the_exit_path_writes_the_file_without_a_reset(tmp_path: Path) -> None:
    out = _run_two_hosts(tmp_path)

    management.shutdown_listener()  # what atexit runs

    assert list(_sections((out / SYNCHRONOUS_LOG).read_text())) == ["main", "test1", "test2"]


def test_the_bounded_force_exit_leaves_the_file_to_otto_log_sort(tmp_path: Path) -> None:
    out = _run_two_hosts(tmp_path)

    management.shutdown_listener(join_timeout=5)

    assert not (out / SYNCHRONOUS_LOG).exists()
    assert write_synchronous_log(out) == out / SYNCHRONOUS_LOG


def test_a_run_told_not_to_write_it_leaves_verbose_log_only(tmp_path: Path) -> None:
    """``[logging] synchronous_log = false``: no file at the close, and sort still builds it."""
    management.install(synchronous_log=False)
    out = _run_two_hosts(tmp_path)

    management.shutdown_listener()  # what atexit runs; it also drains the queue to the file

    # Read after the drain: the listener writes on its own thread, so the
    # file can still be short of the last records before it stops.
    verbose = (out / VERBOSE_LOG).read_text()
    assert not (out / SYNCHRONOUS_LOG).exists()
    assert "[test1] test1 step 0" in verbose
    assert write_synchronous_log(out) == out / SYNCHRONOUS_LOG
    assert list(_sections((out / SYNCHRONOUS_LOG).read_text())) == ["main", "test1", "test2"]


def test_the_choice_lasts_until_a_reset_and_a_later_install_can_change_it(
    tmp_path: Path,
) -> None:
    management.install(synchronous_log=False)
    management.install()  # states nothing: the earlier choice stands
    first = _run_two_hosts(tmp_path / "a")
    management.reset()
    assert not (first / SYNCHRONOUS_LOG).exists()

    second = _run_two_hosts(tmp_path / "b")  # after the reset: the default, on
    management.reset()
    assert (second / SYNCHRONOUS_LOG).exists()


def test_a_second_run_directory_closes_the_first_ones_file(tmp_path: Path) -> None:
    first = _run_two_hosts(tmp_path)
    second = tmp_path / "second"
    layout.make_run_dir(second)

    management.install_sinks(second, proxy_streams=False)

    assert (first / SYNCHRONOUS_LOG).exists()
    assert not (second / SYNCHRONOUS_LOG).exists()


def test_a_command_failure_is_written_in_the_lane_it_ended_in(tmp_path: Path) -> None:
    management.init_cli_logging(xdir=tmp_path, log_level="INFO", keep_days=7)
    out = management.create_output_dir("run")

    management.record_command_failure(RuntimeError("it broke"), "the command failed")
    management.reset()

    assert "[ERROR] [main] the command failed" in (out / VERBOSE_LOG).read_text()


def test_nested_lanes_follow_the_lane_they_started_in(tmp_path: Path) -> None:
    text = synchronous_text(
        tmp_path,
        "d t [INFO ] [test2] two\n"
        "d t [INFO ] [test1/app] nested\n"
        "d t [INFO ] [test1] one\n"
        "d t [INFO ] [main] top\n",
    )

    assert list(_sections(text)) == ["main", "test2", "test1", "test1/app"]


def test_a_log_without_lanes_is_one_main_section_with_every_line(tmp_path: Path) -> None:
    old = (
        "2026-01-01 00:00:00,000 [INFO ] one\n"
        "  a continuation\n"
        "2026-01-01 00:00:01,000 [INFO ] two\n"
    )

    text = synchronous_text(tmp_path, old)

    assert text.split(lane_heading("main") + "\n", 1)[1] == old
    assert "TITLE: unknown" in text


def test_a_line_without_a_lane_stays_with_the_line_before_it(tmp_path: Path) -> None:
    text = synchronous_text(
        tmp_path,
        "d t [INFO ] [test1] first\ncut short\nd t [INFO ] [test2] other\n",
    )

    assert _sections(text) == {
        "test1": ["d t [INFO ] first", "cut short"],
        "test2": ["d t [INFO ] other"],
    }


def test_an_empty_log_still_gets_a_title(tmp_path: Path) -> None:
    assert synchronous_text(tmp_path, "").splitlines()[2:] == ["Started: unknown", "Lanes: none"]


def test_sort_refuses_a_directory_with_no_verbose_log(tmp_path: Path) -> None:
    from otto.cli.log import log_app

    result = runner.invoke(log_app, ["sort", str(tmp_path)])

    assert result.exit_code == 1
    assert f"no {VERBOSE_LOG} here" in result.output
    assert not (tmp_path / SYNCHRONOUS_LOG).exists()


def test_sort_refuses_a_path_that_is_not_a_directory(tmp_path: Path) -> None:
    from otto.cli.log import log_app

    result = runner.invoke(log_app, ["sort", str(tmp_path / "missing")])

    assert result.exit_code == 1
    assert "not a directory" in result.output


# ---- found by review ---------------------------------------------------------------


def test_log_files_reopened_in_the_same_directory_are_regrouped_again(tmp_path: Path) -> None:
    """A second install on one directory reuses the open files; its lines must be sorted too."""
    management.install(log_level="INFO", output_dir=tmp_path)
    log.info("first")
    management.shutdown_listener()
    management.install(log_level="INFO", output_dir=tmp_path)
    log.info("second")
    management.shutdown_listener()

    assert "second" in (tmp_path / VERBOSE_LOG).read_text()
    written = (tmp_path / SYNCHRONOUS_LOG).read_text()
    assert "first" in written
    assert "second" in written
    assert written == synchronous_text(tmp_path, (tmp_path / VERBOSE_LOG).read_text())


def test_a_host_named_main_gets_a_lane_of_its_own() -> None:
    from otto.fan_out import child_lane
    from otto.logger.formatters import MAIN_LANE

    lane = child_lane(MAIN_LANE, "main")
    assert lane != MAIN_LANE
    assert child_lane(lane, "app") == f"{lane}/app"
    assert split_lane(f"d t [INFO ] [{lane}] hello") is not None


def test_a_host_named_main_is_sorted_apart_from_the_main_lane(tmp_path: Path) -> None:
    management.init_cli_logging(xdir=tmp_path, log_level="INFO", keep_days=7)
    out = management.create_output_dir("run")
    log.info("outside")

    async def say(text: str) -> None:
        log.info(text)

    async def body() -> None:
        await fan_out([say("from the host main"), say("from a")], lanes=["main", "a"])

    asyncio.run(body())
    management.reset()

    sections = _sections((out / SYNCHRONOUS_LOG).read_text())
    assert len(sections) == 3
    assert [line.split("] ", 1)[1] for line in sections["main"]] == ["outside"]


def test_a_separator_in_a_name_does_not_make_a_nested_lane() -> None:
    from otto.fan_out import child_lane, lane_segment

    assert "/" not in lane_segment("a/b")
    assert child_lane("main", "a/b") == lane_segment("a/b")


def test_a_log_from_before_lanes_keeps_a_bracketed_message_whole(tmp_path: Path) -> None:
    """Build output such as ``[1/2] Compiling`` is a message, not a lane."""
    old = (
        "2026-01-01 00:00:00,000 [INFO ] building\n"
        "2026-01-01 00:00:01,000 [INFO ] [1/2] Compiling a.c\n"
        "2026-01-01 00:00:02,000 [INFO ] [2/2] Linking app\n"
        "2026-01-01 00:00:03,000 [INFO ] done\n"
    )

    text = synchronous_text(tmp_path, old)

    assert "Lanes: main" in text
    assert text.split(lane_heading("main") + "\n", 1)[1] == old
