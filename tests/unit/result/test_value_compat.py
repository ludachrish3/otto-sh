# ruff: noqa: PT018, S301
"""A command result's ``value`` reads and builds as it always did."""

import copy
import dataclasses
import pickle

from otto.result import CommandResult, Results, ShellResult
from otto.utils import Status

OK = Status.Success


def test_value_reads_what_it_read():
    assert CommandResult(status=OK, output="hi", parsed=3).value == "hi"
    assert ShellResult(status=OK, command="c", output="raw").value == "raw"
    assert ShellResult(status=OK, command="c", output="raw", parsed={"n": 1}).value == {"n": 1}
    assert (
        ShellResult(status=Status.Failed, msg="no match", command="c", output="raw").value is None
    )
    entries = [CommandResult(status=OK, output="a")]
    assert Results.collect(items=entries).value == entries


def test_a_result_built_with_value_reads_back_exactly_that_value():
    assert CommandResult(status=OK, value="hi") == CommandResult(status=OK, output="hi")
    assert CommandResult(status=OK, value=None).value is None  # an explicit None, as today
    assert CommandResult(status=OK, value=["a"]).value == ["a"]
    assert CommandResult(status=OK, value=["a"]).parsed == ["a"]
    assert ShellResult(status=OK, value=None, command="c", output="raw").value is None
    built = ShellResult(status=OK, value={"n": 1}, command="c", output="raw")
    assert (built.output, built.parsed, built.value) == ("raw", {"n": 1}, {"n": 1})
    assert ShellResult(status=OK, value="raw", command="c", output="raw").parsed is None
    assert ShellResult(status=OK, value="raw", command="c").output == "raw"
    entries = [CommandResult(status=OK, output="a")]
    hand_built = Results(status=OK, value=entries)
    assert (list(hand_built), hand_built.value) == (entries, entries)
    assert hand_built == Results.collect(items=entries)


def test_a_parser_that_returned_none_reads_none():
    parsed_to_none = ShellResult(status=OK, command="c", output="raw").__otto_parsed__(None)
    assert (parsed_to_none.parsed, parsed_to_none.value, parsed_to_none.output) == (
        None,
        None,
        "raw",
    )
    assert CommandResult(status=OK, output="raw").__otto_parsed__(None).value == "raw"


def test_replace_with_value_replaces_the_text():
    cr = dataclasses.replace(CommandResult(status=OK, output="old"), value="new")
    assert (cr.output, cr.value) == ("new", "new")


def test_the_remembered_value_survives_a_copy_and_a_pickle_and_not_a_replace():
    none = CommandResult(status=OK, value=None)
    assert copy.copy(none).value is None and pickle.loads(pickle.dumps(none)).value is None
    assert dataclasses.replace(none, command="c").value == ""


def test_an_app_result_whose_parser_returned_none_reads_none_through_parsed_result():
    from otto.host.parsing import parsed_result

    done = parsed_result(ShellResult(status=OK, command="c", output="raw"), lambda _text: None)
    assert done.value is None
