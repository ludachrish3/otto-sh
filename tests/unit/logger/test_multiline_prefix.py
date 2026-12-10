"""Every line of a multi-line log record carries the record's full prefix (#1947).

The file sinks (``console.log``, ``verbose.log``) format through
:class:`~otto.logger.formatters.MultilineFormatter`; the console is otto's
``_ConsoleHandler``. On each, a reader who greps one line of a multi-line
record finds its time and level beside it.
"""

import io
import logging
import re
import sys

import pytest
from rich.console import Console

from otto.logger.formatters import RichFormatter, capture_exception, format_log_time
from otto.logger.management import _ConsoleHandler

_FILE_PREFIX = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} \[INFO \] ")
_CONSOLE_PREFIX = re.compile(r"^\[ \d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} \] (INFO|ERROR) +")


def _record(msg: str, args: object = None, level: int = logging.INFO) -> logging.LogRecord:
    return logging.LogRecord("otto", level, __file__, 0, msg, args, None)  # ty: ignore[invalid-argument-type]


def _file_lines(record: logging.LogRecord) -> list[str]:
    return RichFormatter().format(record).split("\n")


@pytest.mark.parametrize(
    ("msg", "args", "body"),
    [
        ("one\ntwo\nthree", None, ["one", "two", "three"]),
        ("out:\n%s", ("a\nb",), ["out:", "a", "b"]),
        ("out: %s", ("a\nb",), ["out: a", "b"]),
        ("x %(k)s", ({"k": "1\n2"},), ["x 1", "2"]),
    ],
    ids=["literal", "template-and-arg", "arg-only", "mapping-arg"],
)
def test_a_file_sink_prefixes_every_line_of_the_message_its_args_made(msg, args, body):
    lines = _file_lines(_record(msg, args))
    assert [_FILE_PREFIX.sub("", line) for line in lines] == body
    assert all(_FILE_PREFIX.match(line) for line in lines), lines


def test_formatting_leaves_the_record_as_it_was_for_the_next_sink():
    record = _record("out:\n%s", ("a\nb",))
    RichFormatter().format(record)
    assert (record.msg, record.args) == ("out:\n%s", ("a\nb",))


def _console_handler() -> tuple[_ConsoleHandler, io.StringIO]:
    out = io.StringIO()
    console = Console(file=out, width=200, force_terminal=False, color_system=None)
    handler = _ConsoleHandler(
        console=console,
        show_time=True,
        show_path=False,
        markup=False,
        log_time_format=format_log_time,
        omit_repeated_times=False,
    )
    return handler, out


@pytest.mark.parametrize(
    ("msg", "args", "body"),
    [
        ("one\ntwo\nthree", None, ["one", "two", "three"]),
        ("out:\n%s", ("a\nb",), ["out:", "a", "b"]),
        ("blank\n\nafter", None, ["blank", "", "after"]),
    ],
    ids=["literal", "template-and-arg", "blank-line-kept"],
)
def test_the_console_prints_the_time_and_level_on_every_line(msg, args, body):
    handler, out = _console_handler()
    handler.emit(_record(msg, args))
    lines = out.getvalue().rstrip("\n").split("\n")
    assert [_CONSOLE_PREFIX.sub("", line).rstrip() for line in lines] == body
    assert all(_CONSOLE_PREFIX.match(line) for line in lines), lines


def test_the_console_prints_a_one_line_record_unchanged():
    handler, out = _console_handler()
    handler.emit(_record("just one"))
    (line,) = out.getvalue().rstrip("\n").split("\n")
    assert _CONSOLE_PREFIX.match(line)
    assert line.rstrip().endswith("just one")


def test_the_console_puts_a_captured_traceback_under_the_last_prefixed_line():
    try:
        raise ValueError("boom")  # noqa: TRY301 — the exception the record carries
    except ValueError:
        record = logging.LogRecord(
            "otto", logging.ERROR, __file__, 0, "failed:\nsecond", None, sys.exc_info()
        )
    capture_exception(record)
    handler, out = _console_handler()
    handler.emit(record)
    lines = out.getvalue().rstrip("\n").split("\n")
    assert _CONSOLE_PREFIX.match(lines[0])
    assert lines[0].rstrip().endswith("failed:")
    assert _CONSOLE_PREFIX.match(lines[1])
    assert lines[1].rstrip().endswith("second")
    assert any("ValueError" in line for line in lines[2:]), lines
