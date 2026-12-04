# ruff: noqa: S301, B018, B015, PLR0124
"""A command result's ``value`` reads and builds as it always did, and warns that it goes."""

import copy
import dataclasses
import inspect
import pickle
import warnings
from pathlib import Path

import pytest

from otto.result import CommandNotRunError, CommandResult, NotRunResult, Results, ShellResult
from otto.utils import Status

OK = Status.Success

_SOON = r"is deprecated and will be removed in otto 0\.23\.0; "
READ_OUTPUT = r"^(CommandResult|ShellResult)\.value " + _SOON + r"read \.output instead$"
READ_PARSED = r"^(CommandResult|ShellResult)\.value " + _SOON + r"read \.parsed instead$"
READ_RESULTS = (
    r"^Results\.value " + _SOON + r"use the Results itself \(a sequence of its commands' "
    r"results\), or its \.output and \.parsed lists$"
)
BUILT = (
    r"^(CommandResult|ShellResult)\(value=\.\.\.\) "
    + _SOON
    + r"pass output= for the text or parsed= for an object$"
)
BUILT_RESULTS = (
    r"^Results\(value=\.\.\.\) " + _SOON + r"build it with Results\.collect\(items=\.\.\.\)$"
)


def _built(cls, **kwargs):
    """Build a *cls* with ``value=`` in *kwargs*, expecting the warning."""
    with pytest.warns(FutureWarning, match=BUILT_RESULTS if cls is Results else BUILT):
        return cls(**kwargs)


def _read(result, match):
    """Read *result*'s ``value``, expecting the warning *match* describes."""
    with pytest.warns(FutureWarning, match=match):
        return result.value


def test_value_reads_what_it_read():
    assert _read(CommandResult(status=OK, output="hi", parsed=3), READ_OUTPUT) == "hi"
    assert _read(ShellResult(status=OK, command="c", output="raw"), READ_OUTPUT) == "raw"
    shell = ShellResult(status=OK, command="c", output="raw", parsed={"n": 1})
    assert _read(shell, READ_PARSED) == {"n": 1}
    failed = ShellResult(status=Status.Failed, msg="no match", command="c", output="raw")
    assert _read(failed, READ_PARSED) is None
    entries = [CommandResult(status=OK, output="a")]
    assert _read(Results.collect(items=entries), READ_RESULTS) == entries


def test_a_result_built_with_value_reads_back_exactly_that_value():
    assert _built(CommandResult, status=OK, value="hi") == CommandResult(status=OK, output="hi")
    none = _built(CommandResult, status=OK, value=None)  # an explicit None, as today
    assert _read(none, READ_PARSED) is None
    assert _read(_built(CommandResult, status=OK, value=["a"]), READ_PARSED) == ["a"]
    assert _built(CommandResult, status=OK, value=["a"]).parsed == ["a"]
    shell_none = _built(ShellResult, status=OK, value=None, command="c", output="raw")
    assert _read(shell_none, READ_PARSED) is None
    built = _built(ShellResult, status=OK, value={"n": 1}, command="c", output="raw")
    assert (built.output, built.parsed, _read(built, READ_PARSED)) == ("raw", {"n": 1}, {"n": 1})
    assert _built(ShellResult, status=OK, value="raw", command="c", output="raw").parsed is None
    assert _built(ShellResult, status=OK, value="raw", command="c").output == "raw"
    entries = [CommandResult(status=OK, output="a")]
    hand_built = _built(Results, status=OK, value=entries)
    assert (list(hand_built), _read(hand_built, READ_RESULTS)) == (entries, entries)
    assert hand_built == Results.collect(items=entries)


def test_a_parser_that_returned_none_reads_none():
    parsed_to_none = ShellResult(status=OK, command="c", output="raw").__otto_parsed__(None)
    assert (parsed_to_none.parsed, _read(parsed_to_none, READ_PARSED), parsed_to_none.output) == (
        None,
        None,
        "raw",
    )
    parsed = CommandResult(status=OK, output="raw").__otto_parsed__(None)
    assert _read(parsed, READ_OUTPUT) == "raw"


def test_replace_with_value_replaces_the_text():
    with pytest.warns(FutureWarning, match=BUILT):
        cr = dataclasses.replace(CommandResult(status=OK, output="old"), value="new")
    assert (cr.output, _read(cr, READ_OUTPUT)) == ("new", "new")


def test_the_remembered_value_survives_a_copy_and_a_pickle_and_not_a_replace():
    none = _built(CommandResult, status=OK, value=None)
    assert _read(copy.copy(none), READ_PARSED) is None
    assert _read(pickle.loads(pickle.dumps(none)), READ_PARSED) is None
    assert _read(dataclasses.replace(none, command="c"), READ_OUTPUT) == ""


def _recorded(action):
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("default")  # Python's own filters, not pytest's
        action()
    return seen


def _line(marker):  # the line of this file that ends with *marker*
    return next(
        n
        for n, text in enumerate(Path(__file__).read_text().splitlines(), 1)
        if text.rstrip().endswith(marker)
    )


def test_a_read_in_a_loop_warns_once_per_line_at_the_readers_line():
    results = Results.collect(items=[CommandResult(status=OK, output=str(n)) for n in range(3)])

    def read():
        for r in results:
            r.value  # site one
        results[0].value  # site two
        results.value  # site three

    seen = _recorded(read)
    assert [(w.filename, w.lineno, w.category) for w in seen] == [
        (__file__, _line("# site one"), FutureWarning),
        (__file__, _line("# site two"), FutureWarning),
        (__file__, _line("# site three"), FutureWarning),
    ]


def test_building_with_value_points_at_the_builders_line():
    seen = _recorded(
        lambda: (
            CommandResult(status=OK, value=None),  # built here
        )
    )
    assert [(w.filename, w.lineno, str(w.message)) for w in seen] == [
        (
            __file__,
            _line("# built here"),
            (
                "CommandResult(value=...) is deprecated and will be removed in otto 0.23.0; "
                "pass output= for the text or parsed= for an object"
            ),
        )
    ]


def test_each_read_raises_when_warnings_are_errors():
    cr = CommandResult(status=OK, output="x")
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # what -W error and otto's own suite do
        for _ in range(2):
            with pytest.raises(FutureWarning, match=r"read \.output instead"):
                cr.value


def test_handling_a_result_never_warns():
    cr = CommandResult(status=Status.Failed, output="boom", command="false", retcode=1, parsed=[1])
    res = Results.collect(items=[cr])

    def handle():
        repr(cr)
        str(cr)
        cr == cr
        cr.__otto_summary__()
        dataclasses.asdict(cr)
        dataclasses.replace(cr, command="x")
        cr.__otto_parsed__(2)
        repr(res)
        res == res
        list(res)
        res.output
        res.parsed
        dataclasses.replace(res, msg="m")
        dataclasses.asdict(res)
        copy.copy(cr)
        pickle.loads(pickle.dumps(cr))
        hash(dataclasses.replace(cr, parsed=None))
        inspect.getmembers(CommandResult)
        inspect.signature(CommandResult)

    assert _recorded(handle) == []


def test_walking_an_instances_members_is_a_read():
    seen = _recorded(lambda: inspect.getmembers(CommandResult(status=OK, output="x")))
    assert [w.category for w in seen] == [FutureWarning]


def test_a_declined_result_still_refuses_value_without_a_warning():
    nr = NotRunResult(status=Status.NotRun, command="c", retcode=-1, host_name="h", value="x")

    def read():
        with pytest.raises(CommandNotRunError):
            _ = nr.value

    assert _recorded(read) == []


def test_the_property_is_marked_for_type_checkers():
    for cls in (CommandResult, ShellResult, Results):
        assert "0.23.0" in cls.value.fget.__deprecated__


def test_an_app_result_whose_parser_returned_none_reads_none_through_parsed_result():
    from otto.host.parsing import parsed_result

    done = parsed_result(ShellResult(status=OK, command="c", output="raw"), lambda _text: None)
    assert _read(done, READ_PARSED) is None
