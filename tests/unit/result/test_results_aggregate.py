"""How ``Results.collect`` builds the aggregate: its status and its message."""

from otto.result import CommandResult, Results
from otto.utils import Status


def _ok(command: str) -> CommandResult:
    return CommandResult(status=Status.Success, command=command, retcode=0)


def test_an_all_ok_aggregate_keeps_an_empty_message():
    assert Results.collect(items=[_ok("a"), _ok("b")]).msg == ""


def test_a_failing_aggregate_with_no_message_names_each_failure_from_its_entry():
    res = Results.collect(
        items=[
            _ok("a"),
            CommandResult(status=Status.Failed, command="b", retcode=1, msg="b broke"),
            _ok("c"),
            CommandResult(status=Status.Error, command="d", retcode=2, msg="d broke"),
            _ok("e"),
        ]
    )
    assert res.msg == "2 of 5 commands failed: b broke; d broke"


def test_a_lone_failure_with_no_message_is_named_by_its_command_and_exit():
    res = Results.collect(
        items=[CommandResult(status=Status.Failed, command="false", retcode=1, output="")]
    )
    assert res.msg == "`false` exit 1"


def test_a_failure_with_no_message_names_its_output_first_line():
    failed = CommandResult(
        status=Status.Failed, command="cp a b", retcode=1, output="cp: cannot stat 'a'\nmore"
    )
    res = Results.collect(items=[_ok("ls"), failed])
    assert res.msg == "1 of 2 commands failed: `cp a b` exit 1: cp: cannot stat 'a'"


def test_a_timed_out_or_never_run_failure_says_so():
    timed_out = CommandResult(status=Status.Error, command="sleep 9", retcode=-1, timed_out=True)
    never_ran = CommandResult(status=Status.Error, command="x", retcode=-1)
    res = Results.collect(items=[timed_out, never_ran])
    assert res.msg == "2 of 2 commands failed: `sleep 9` timed out; `x` did not run"


def test_an_explicit_message_wins_over_the_derived_one():
    failed = CommandResult(status=Status.Failed, command="b", retcode=1, msg="b broke")
    assert Results.collect(items=[failed], msg="mine").msg == "mine"


def test_a_dry_run_decline_is_not_named_as_a_failure():
    """A declined command did not fail; the decline printer shows ``msg`` as-is."""
    from otto.result import NotRunResult

    declined = NotRunResult(status=Status.NotRun, command="reboot", host_name="h")
    res = Results.collect(items=[declined, declined])
    assert res.status is Status.NotRun
    assert res.msg == ""
