"""One parse-and-fail for command results: :func:`otto.host.parsing.parsed_result`."""

import re

import pytest

from otto.host.parsing import Parsed, parsed_result
from otto.host.session import NEVER_RAN
from otto.result import CommandResult, NotRunResult, ShellResult
from otto.utils import Status


class Row(Parsed):
    pattern = re.compile(r"(?P<id>\d+) (?P<name>\w+)")
    id: int
    name: str


def _ran(output, *, retcode=0, msg="", ended=True):  # as a shell session builds it
    return CommandResult(
        status=Status.Success if retcode == 0 else Status.Failed,
        output=output,
        msg=msg,
        command="c",
        retcode=retcode,
        _ended=ended,
    )


def test_the_old_import_paths_name_the_same_objects():
    import otto
    from otto.host import app_shell, parsing

    for name in ("Parsed", "ParseMismatch", "apply_parse", "parse_one", "parse_all"):
        assert getattr(app_shell, name) is getattr(parsing, name)
    assert otto.Parsed is parsing.Parsed


def test_a_match_fills_parsed_and_leaves_the_rest():
    done = parsed_result(_ran("1 ann"), Row)
    assert (done.parsed, done.status, done.output, done.msg) == (
        Row(id=1, name="ann"),
        Status.Success,
        "1 ann",
        "",
    )


def test_a_mismatch_is_a_failed_result_that_keeps_its_text():
    done = parsed_result(_ran("nope"), Row)
    assert (done.parsed, done.status, done.output, done.retcode) == (None, Status.Failed, "nope", 0)
    assert done.msg == f"Row: no match for pattern {Row.pattern.pattern!r}"
    assert done.exit_code == Status.Failed.value


def test_a_list_that_matches_nothing_is_an_empty_list_and_a_success():
    done = parsed_result(_ran("nope"), list[Row])
    assert (done.parsed, done.status) == ([], Status.Success)


def test_a_failed_command_is_parsed_whatever_its_return_code_and_stays_failed():
    for retcode in (1, 137, -1, -22):
        done = parsed_result(_ran("1 ann", retcode=retcode), Row)
        assert (done.parsed, done.status, done.msg) == (Row(id=1, name="ann"), Status.Failed, "")
    kept = parsed_result(_ran("nope", retcode=1, msg="its own reason"), Row)
    assert (kept.parsed, kept.msg) == (None, "its own reason")


def test_a_callable_that_raises_is_a_mismatch_naming_the_exception():
    done = parsed_result(_ran("x"), lambda text: {}["x"])
    assert (done.status, done.msg) == (Status.Failed, "KeyError: 'x'")


@pytest.mark.parametrize(
    "unfinished",
    [
        CommandResult(
            status=Status.Error,
            output="Command timed out after 5s\n1 ann",
            msg="Command timed out after 5s",
            command="c",
            retcode=-1,
            timed_out=True,
        ),
        CommandResult(
            status=Status.Error, output="Session died unexpectedly (EOF)", command="c", retcode=-1
        ),
        _ran(NEVER_RAN, retcode=-1, ended=False),  # the session's never-ran result
        CommandResult(
            status=Status.Error,
            output="Skipped: cumulative timeout budget exhausted",
            command="c",
            retcode=-1,
            timed_out=True,
        ),
        NotRunResult(status=Status.NotRun, command="c", retcode=-1, host_name="h"),
        CommandResult(
            status=Status.Failed, output="1 ann", command="c", retcode=-1
        ),  # hand-built, no fact
    ],
)
def test_a_command_that_did_not_run_to_its_end_is_returned_as_it_is(unfinished):
    assert parsed_result(unfinished, list[Row]) is unfinished


def test_a_result_that_carries_no_end_fact_is_parsed_by_todays_rule():
    hand_built = CommandResult(status=Status.Failed, output="1 ann", command="c", retcode=1)
    # a custom session class's result
    assert parsed_result(hand_built, Row).parsed == Row(id=1, name="ann")


def test_no_spec_returns_the_result_and_a_bad_spec_is_the_authors_error():
    result = _ran("1 ann")
    assert parsed_result(result, None) is result
    with pytest.raises(TypeError, match="unsupported parse spec: 5"):
        parsed_result(result, 5)


def test_both_faces_get_the_same_answer_for_the_same_text():
    for text in ("1 ann", "nope"):
        cmd = parsed_result(ShellResult(status=Status.Success, command="c", output=text), Row)
        run = parsed_result(_ran(text), Row)
        assert (cmd.parsed, cmd.status, cmd.msg, cmd.output) == (
            run.parsed,
            run.status,
            run.msg,
            run.output,
        )


def test_an_app_result_whose_parser_returned_none_is_a_success_with_no_object():
    done = parsed_result(
        ShellResult(status=Status.Success, command="c", output="raw"), lambda _text: None
    )
    assert (done.status, done.parsed, done.output) == (Status.Success, None, "raw")
