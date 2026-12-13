"""One answer to "what is an escape sequence", and every reader of host text gives it.

``strip_escape_sequences`` is the answer. A log line, a console's prompt check,
an echo test and a coverage dump each used to carry a pattern of their own, and
they disagreed: two of them lost the text after ``ESC [ ? 2004 h``.
"""

from __future__ import annotations

import logging
import re

import pytest

from otto.coverage.fetcher.embedded import decode_cov_dump
from otto.host.command_frame import SessionMarkers
from otto.host.console import ConsoleState, classify_tail, strip_ansi
from otto.host.interact import _LineBuffer
from otto.host.session import _echo_length, ready_pattern
from otto.host.terminal_mapping import measure
from otto.logger import formatters
from otto.utils import strip_escape_sequences

ESC = "\x1b"

_STRIPPED = [
    pytest.param(f"{ESC}[31mred{ESC}[0m", "red", id="colour"),
    pytest.param(f"{ESC}[mplain", "plain", id="bare-reset"),
    pytest.param(f"{ESC}[?2004hprompt$ ", "prompt$ ", id="private-mode-set"),
    pytest.param(f"{ESC}[?2004l\rtok", "\rtok", id="private-mode-reset"),
    pytest.param(f"{ESC}[>4;2mtext", "text", id="private-marker-greater-than"),
    pytest.param(f"{ESC}[<0;10;5Mtext", "text", id="private-marker-less-than"),
    pytest.param(f"{ESC}[=1ctext", "text", id="private-marker-equals"),
    pytest.param(f"{ESC}[4 qtext", "text", id="intermediate-byte"),
    pytest.param(f"{ESC}[2~text", "text", id="final-byte-tilde"),
    pytest.param(f"{ESC}[6ntext", "text", id="cursor-position-query"),
    pytest.param(f"a{ESC}]0;title\x07b", "ab", id="title-to-bel"),
    pytest.param(f"a{ESC}]0;title{ESC}\\b", "ab", id="title-to-st"),
    pytest.param(f"a{ESC}(Bb", "ab", id="charset-select"),
    pytest.param(f"a{ESC}(]b", "ab", id="charset-select-with-a-bracket-final"),
    pytest.param(f"a{ESC}=b{ESC}>c", "abc", id="keypad-mode"),
    pytest.param(f"a{ESC}7b{ESC}8c", "abc", id="save-and-restore-cursor"),
    pytest.param(f"a{ESC}MBC", "aBC", id="reverse-index"),
    pytest.param(f"a{ESC}cb", "ab", id="full-reset"),
    pytest.param("plain text\n", "plain text\n", id="no-sequence"),
    pytest.param("[0m is text] and so is ?2004h", "[0m is text] and so is ?2004h", id="no-esc"),
]


@pytest.mark.parametrize(("raw", "kept"), _STRIPPED)
def test_a_sequence_goes_and_the_text_around_it_stays(raw: str, kept: str) -> None:
    assert strip_escape_sequences(raw) == kept


@pytest.mark.parametrize(("raw", "kept"), _STRIPPED)
def test_bytes_are_stripped_exactly_as_text_is(raw: str, kept: str) -> None:
    assert strip_escape_sequences(raw.encode()) == kept.encode()


@pytest.mark.parametrize(
    "cut_short",
    [f"{ESC}[", f"{ESC}[?2004", f"{ESC}]0;title", ESC],
    ids=["control-introducer", "parameters-only", "unended-title", "lone-escape"],
)
def test_a_sequence_cut_short_is_left_as_it_is(cut_short: str) -> None:
    # The read ended inside the sequence. The fragment stays, and so does
    # every character on either side of it.
    # A line end follows: a letter straight after would complete the sequence.
    line = f"before {cut_short}\r\nafter"
    assert strip_escape_sequences(line) == line
    assert strip_escape_sequences(cut_short.encode()) == cut_short.encode()


@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        pytest.param(f"a{ESC}Pq#0;2;0;0;0{ESC}\\b", "aq#0;2;0;0;0b", id="device-control-string"),
        pytest.param(f"a{ESC}_payload{ESC}\\b", "apayloadb", id="application-command"),
        pytest.param(f"{ESC}Pq\x18VISIBLE{ESC}\\", "q\x18VISIBLE", id="cancelled-string"),
        pytest.param(f"{ESC}Pnever ended, then words", "never ended, then words", id="unended"),
    ],
)
def test_a_string_that_runs_to_its_terminator_keeps_what_it_carries(raw: str, kept: str) -> None:
    # Only the two-byte opener and the terminator go. A string that is
    # cancelled, or never ended, would otherwise take visible text with it.
    assert strip_escape_sequences(raw) == kept


@pytest.mark.parametrize("cancel", ["\x18", "\x1a"], ids=["can", "sub"])
def test_a_cancelled_title_takes_no_text_with_it(cancel: str) -> None:
    line = f"{ESC}]0;tit{cancel}VISIBLE\x07"
    assert "VISIBLE" in strip_escape_sequences(line)


def test_a_lowercase_word_after_a_two_byte_escape_is_kept() -> None:
    # The old two-byte rule ran on to the next byte between "@" and "_".
    assert strip_escape_sequences(f"a{ESC}Mlower case") == "alower case"


def test_non_ascii_text_is_kept() -> None:
    assert strip_escape_sequences(f"{ESC}[1mnaïve — ok{ESC}[m") == "naïve — ok"
    assert strip_escape_sequences(f"{ESC}[1mnaïve{ESC}[m".encode()) == "naïve".encode()


# What bash with bracketed paste on writes around a prompt and a command's answer.
_PROMPT = f"{ESC}[?2004hvagrant@test2:~$ "
_ANSWER = f"{ESC}[?2004l\rtok"


def _logged_by_a_login(text: str) -> str:
    out: list[str] = []
    buffer = _LineBuffer(out.append)
    buffer.feed(text.encode() + b"\n")
    return "".join(out)


def _logged_by_the_file_formatter(text: str) -> str:
    formatter = formatters.RichFormatter()
    formatter.rich = False
    record = logging.LogRecord("acme", logging.INFO, __file__, 1, text, None, None)
    return formatter.format(record)


@pytest.mark.parametrize(
    "reader",
    [strip_escape_sequences, strip_ansi, _logged_by_a_login, _logged_by_the_file_formatter],
    ids=["the-function", "console-prompt-check", "login-session-log", "log-file-formatter"],
)
def test_every_reader_keeps_the_text_after_a_private_mode_sequence(reader) -> None:
    assert "vagrant@test2:~$ " in reader(_PROMPT)
    assert "tok" in reader(_ANSWER)
    assert ESC not in reader(_PROMPT)
    assert "2004" not in reader(_PROMPT)


def test_an_echo_behind_a_private_mode_sequence_is_still_the_echo() -> None:
    line = f"{ESC}[?2004lecho hello\r\n"
    assert _echo_length(line, "echo hello") == len(line)


def test_output_inside_a_cancelled_string_is_not_taken_for_the_echo() -> None:
    line = f"{ESC}Pq\x18VISIBLE{ESC}\\echo hello\r\n"
    assert _echo_length(line, "echo hello") == 0


def test_a_console_at_a_shell_behind_a_private_mode_sequence_is_not_at_login() -> None:
    login, password = re.compile(r"login:\s*$"), re.compile(r"[Pp]assword:\s*$")
    assert classify_tail(f"{ESC}[?2004hlogin: ", login, password) is ConsoleState.AT_LOGIN
    shell = f"login:{ESC}[?2004hvagrant@test2:~$ "
    assert classify_tail(shell, login, password) is not ConsoleState.AT_LOGIN


def test_a_coverage_dump_line_behind_a_private_mode_sequence_is_still_read() -> None:
    dump = "\n".join(
        [
            f"{ESC}[?2004lEmitting 4 bytes for /build/a.gcda",
            f"{ESC}[1;32m00000000: 01 02 03 04{ESC}[m",
            f"{ESC}[?2004h/build/a.gcda",
        ]
    )
    assert decode_cov_dump(dump) == {"build/a.gcda": bytes([1, 2, 3, 4])}


def test_a_title_that_never_ends_stays_on_its_own_line() -> None:
    record = f"a{ESC}]0;never ended\nline two\nline three\x07tail"
    assert strip_escape_sequences(record) == record


def test_stripping_changes_nothing_but_the_sequences_in_many_lines() -> None:
    record = f"{ESC}[1mone{ESC}[m\n{ESC}[?2004htwo\n{ESC}]0;t\x07three"
    assert strip_escape_sequences(record) == "one\ntwo\nthree"


@pytest.mark.parametrize(
    "lead",
    [f"{ESC}[1;32m", f"{ESC}[?2004h", f"{ESC}]0;title\x07{ESC}[?2004h{ESC}(B", f"{ESC}[K"],
    ids=["colour", "private-mode", "title-mode-charset", "erase-line"],
)
def test_ready_is_found_behind_any_sequence(lead: str) -> None:
    markers = SessionMarkers.for_session(session_id="c0ffee15dead")
    assert ready_pattern(markers, line_ending=False).search(f"junk\n{lead}{markers.ready}")
    assert ready_pattern(markers, line_ending=True).search(f"{lead}{markers.ready}\r\n")


@pytest.mark.parametrize(
    "trailing",
    ["", f"{ESC}[0m", f"{ESC}[K", f"{ESC}[?2004l", f"{ESC}[m{ESC}[K"],
    ids=["nothing", "colour", "erase-line", "private-mode", "two"],
)
def test_the_calibration_line_is_read_behind_any_trailing_sequence(trailing: str) -> None:
    ready = "READY-MARK"
    plain = measure(f"X\r\nY\nZ\rW\tT\r\n{ready}", ready)
    assert plain.calibrated
    assert measure(f"X\r\nY\nZ\rW\tT\r\n{trailing}{ready}", ready) == plain
