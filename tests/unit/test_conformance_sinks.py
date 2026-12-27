"""``tests.conformance._sinks``: otto's real sinks around a block, and where a frame landed."""

import copy
import dataclasses
import logging

import pytest

from otto.console import CONSOLE
from otto.host.host import output_log_prefix
from otto.host.local_host import LocalHost
from otto.logger import management
from otto.logger.mode import LogMode
from otto.logger.relay import log_relayed
from tests.conformance import _sinks
from tests.conformance._log import output_record, output_session, watching_records
from tests.conformance._sinks import Watch, watched_sinks

ID = "a1b2c3d4e5f6"
MARKER = f"__OTTO_{ID}_BEGIN__"
log = logging.getLogger("otto.test_conformance_sinks")


def _places(watch: Watch) -> "list[str]":
    return [line.split(":", 1)[0] for line in watch.leaks({ID})]


def test_frame_text_at_info_reaches_all_three_sinks_and_a_record(tmp_path):
    with watched_sinks(tmp_path) as watch:
        log.info("before %s after", MARKER)
    assert _places(watch) == [
        "console",
        "console.log",
        "verbose.log",
        "record otto.test_conformance_sinks INFO",
    ]


def test_an_id_not_asked_about_is_no_leak(tmp_path):
    with watched_sinks(tmp_path) as watch:
        log.info("before %s after", MARKER)
    assert watch.leaks({"0123456789ab"}) == []


def test_a_debug_record_that_is_not_output_is_clean(tmp_path):
    with watched_sinks(tmp_path) as watch:
        log.debug("session traffic %s", MARKER)
    assert watch.leaks({ID}) == []


def test_a_debug_output_record_leaks(tmp_path):
    host = LocalHost()
    with watched_sinks(tmp_path) as watch:
        log_relayed(
            logging.getLogger("otto.host.host"),
            logging.DEBUG,
            output_log_prefix(host.name),
            f"x {MARKER}",
            extra={"host": host, "log_mode": LogMode.NORMAL},
            per_line=True,
        )
    assert _places(watch) == ["output record otto.host.host DEBUG"]


def test_a_quiet_hosts_output_leaks_in_verbose_log_and_not_on_the_console(tmp_path):
    """Review focus: frame text that reaches ``verbose.log`` only is still found."""
    host = LocalHost()
    with watched_sinks(tmp_path) as watch:
        host._log_output(f"x {MARKER}", LogMode.QUIET)
    assert _places(watch) == ["verbose.log", "output record otto.host.host INFO"]


def test_a_named_sessions_output_record_is_output(tmp_path):
    host = LocalHost()
    with watched_sinks(tmp_path) as watch:
        host._log_output(f"x {MARKER}", LogMode.NORMAL, session="aux")
    assert "output record otto.host.host INFO" in _places(watch)


def test_a_record_emitted_at_the_end_of_the_block_is_found(tmp_path):
    """The drain on exit writes what is still queued when the body returns."""
    with watched_sinks(tmp_path) as watch:
        for _ in range(200):
            log.info("filler")
        log.info("last %s", MARKER)
    assert "verbose.log" in _places(watch)
    assert "console.log" in _places(watch)


def test_a_wrapped_console_line_still_shows_its_marker(tmp_path, monkeypatch):
    """A narrow console folds the marker across lines; the judge joins it back."""
    monkeypatch.setattr(CONSOLE, "_width", 30)
    with watched_sinks(tmp_path) as watch:
        log.info("%s%s%s", "x" * 15, MARKER, "y" * 15)
    assert MARKER not in watch._console
    assert "console" in _places(watch)


def test_reading_leaks_inside_the_block_raises(tmp_path):
    with watched_sinks(tmp_path) as watch, pytest.raises(RuntimeError, match="after"):
        watch.leaks({ID})


def test_live_outer_sinks_are_refused(tmp_path):
    management.install(output_dir=tmp_path / "outer")
    with (
        pytest.raises(RuntimeError, match="outer"),
        watched_sinks(tmp_path / "inner"),
    ):
        pass  # pragma: no cover - never reached


class _Foreign(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        pass


def _state() -> dict:
    root = logging.getLogger()
    otto = logging.getLogger("otto")
    return {
        "root_handlers": list(root.handlers),
        "root_level": root.level,
        "otto_handlers": list(otto.handlers),
        "otto_level": otto.level,
        "otto_propagate": otto.propagate,
        "third": {n: logging.getLogger(n).level for n in ("asyncssh", "asyncio", "aiosqlite")},
        "management": {
            field.name: copy.copy(getattr(management._state, field.name))
            for field in dataclasses.fields(management._state)
        },
        "console_file": CONSOLE._file,
    }


def test_logger_state_is_handed_back(tmp_path):
    foreign = _Foreign()
    asyncssh = logging.getLogger("asyncssh")
    saved_asyncssh = asyncssh.level
    logging.getLogger().addHandler(foreign)
    logging.getLogger("otto").setLevel(logging.WARNING)
    asyncssh.setLevel(logging.ERROR)
    try:
        before = _state()
        with watched_sinks(tmp_path) as watch:
            log.warning("inside %s", MARKER)
        assert _state() == before
        assert watch.leaks({ID})
    finally:
        logging.getLogger().removeHandler(foreign)
        asyncssh.setLevel(saved_asyncssh)


def test_two_blocks_in_sequence(tmp_path):
    with watched_sinks(tmp_path / "one") as first:
        log.info("one %s", MARKER)
    with watched_sinks(tmp_path / "two") as second:
        log.info("two")
    assert first.leaks({ID})
    assert second.leaks({ID}) == []


def test_a_drain_that_gives_up_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(management, "drain_log_queue", lambda *a, **k: False)
    with pytest.raises(RuntimeError, match="did not drain"), watched_sinks(tmp_path):
        log.info("x")
    assert not management._sinks_are_live()


def test_output_session_tells_output_from_commands():
    host = LocalHost()
    records: "list[logging.LogRecord]" = []
    with watching_records(records.append, level=logging.DEBUG):
        host._log_output("own", LogMode.NORMAL)
        host._log_output("named", LogMode.NORMAL, session="aux")
        host._log_command("cmd")
    assert [output_session(r) for r in records] == ["", "aux", None]
    assert [output_record(r, host) is not None for r in records] == [True, False, False]


def test_a_body_that_raised_leaves_nothing_to_read(tmp_path):
    with pytest.raises(ValueError, match="body"), watched_sinks(tmp_path) as watch:
        raise ValueError("body")
    with pytest.raises(RuntimeError, match="did not finish"):
        watch.leaks({ID})
    assert not management._sinks_are_live()


def test_a_directory_that_already_holds_the_files_is_refused(tmp_path):
    with watched_sinks(tmp_path):
        pass
    with pytest.raises(FileExistsError), watched_sinks(tmp_path):
        pass  # pragma: no cover - never reached
    assert not management._sinks_are_live()


def test_the_drain_gets_the_captures_own_allowance(tmp_path, monkeypatch):
    seen: "list[float]" = []
    real = management.drain_log_queue

    def drain(timeout: float = 0.0) -> bool:
        seen.append(timeout)
        return real(timeout)

    monkeypatch.setattr(management, "drain_log_queue", drain)
    with watched_sinks(tmp_path):
        pass
    assert seen == [_sinks._DRAIN_SECONDS]
    assert _sinks._DRAIN_SECONDS > management.DRAIN_TIMEOUT_SECONDS


def test_every_marker_in_a_place_is_reported(tmp_path):
    other = "0123456789ab"
    with watched_sinks(tmp_path) as watch:
        log.info("first __OTTO_%s_BEGIN__ then %s", other, MARKER)
    found = [(f.place, f.marker) for f in watch.findings({ID, other})]
    assert found[:2] == [("console", f"__OTTO_{other}_"), ("console", f"__OTTO_{ID}_")]


def test_the_relay_pid_token_is_found_in_every_sink(tmp_path):
    from otto.host._pty_relay import PID_MARK

    with watched_sinks(tmp_path) as watch:
        log.info("%s4242", PID_MARK)
    assert [line.split(":", 1)[0] for line in watch.leaks(())] == [
        "console",
        "console.log",
        "verbose.log",
        "record otto.test_conformance_sinks INFO",
    ]
