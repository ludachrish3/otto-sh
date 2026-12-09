"""How a call ended, live and dry, read from the model and from what was asked."""

import pytest

from otto.host.errors import UnsupportedOptionError

from . import _outcome, calls_command
from ._generate import collect, run_call
from ._ledger import Ledger
from ._marks import GENERATION
from ._record import Recorder, outcome_of
from .calls import Call, calls_for
from .scenarios import scenarios


def _scenario():
    return scenarios()["unix-ssh"]


def _by_id(call_id: str) -> Call:
    return next(call for call in calls_for(_scenario()) if call.id == call_id)


@pytest.mark.asyncio
async def test_a_command_is_checked_as_the_user_it_ran_as_not_the_user_after_the_undo():
    part, _clock = await run_call(_scenario(), _by_id("run-user-own-credential"), dry_run=False)
    outcome = part["outcome"]
    assert outcome["outcome"] == _outcome.COMPLETED
    assert outcome["commands"] == [
        {
            "command": calls_command.COMMAND,
            "cwd": "/home/bob",
            "output": "agrees",
            "ran_as": "bob",
            "status": "agrees",
            "umask": "0022",
        }
    ]
    undone = [s for s in part["outside"] if s["step"] == "returned"]
    assert undone[-1]["to"] == "alice"


@pytest.mark.asyncio
async def test_a_refusal_with_nothing_asked_of_the_outside_world_is_refused_not_failed():
    async def refused(host, scenario, kind):
        raise UnsupportedOptionError(option="user", host="box", where="here", reason="a test's")

    call = Call("refused", "run", None, "baseline", "", refused)
    part, _clock = await run_call(_scenario(), call, dry_run=False)
    assert part["outside"] == []
    assert part["outcome"]["outcome"] == _outcome.REFUSED
    assert part["outcome"]["error"]["type"] == "UnsupportedOptionError"


@GENERATION
@pytest.mark.asyncio
async def test_a_keyword_the_verb_does_not_have_is_recorded_and_no_call_is_made(monkeypatch):
    original = calls_command.calls

    def calls(scenario):
        return [*original(scenario), Call("run-no-such", "run", None, "no-such", "", None)]

    monkeypatch.setattr(calls_command, "calls", calls)
    generation = await collect("unix-ssh")
    row = next(c for c in generation.record["calls"] if c["id"] == "run-no-such")
    assert outcome_of(generation.record, "run-no-such") == {"outcome": _outcome.NO_SUCH_OPTION}
    assert row["dry"] is None
    assert generation.faults == []


@pytest.mark.asyncio
async def test_the_three_dry_outcomes():
    declined, _clock = await run_call(_scenario(), _by_id("run"), dry_run=True)
    assert declined["outside"] == []
    assert declined["outcome"] == {"outcome": _outcome.DECLINED}

    later = Call("run-after-run", "run", None, "history", "", _by_id("run").run, history=("run",))
    setup, _clock = await run_call(_scenario(), later, dry_run=True, by_id={"run": _by_id("run")})
    assert setup["outside"] == []
    assert setup["outcome"] == {"outcome": _outcome.SETUP_DECLINED}

    ledger = Ledger()
    refused = _outcome.dry(
        raised=UnsupportedOptionError(option="user", host="box", where="here", reason="a test's"),
        asked=False,
        setup_declined=False,
        recorder=Recorder(ledger),
        ledger=ledger,
    )
    assert refused["outcome"] == _outcome.REFUSED


def test_a_dry_runs_own_stop_is_declined_and_says_where_it_stopped():
    from otto.result import CommandNotRunError

    ledger = Ledger()
    stop = CommandNotRunError("switch_user('alice')", host="box")
    got = _outcome.dry(
        raised=stop, asked=False, setup_declined=False, recorder=Recorder(ledger), ledger=ledger
    )
    assert got == {
        "outcome": _outcome.DECLINED,
        "stopped": {"type": "CommandNotRunError", "message": str(stop)},
    }
    other = _outcome.dry(
        raised=RuntimeError("no"),
        asked=False,
        setup_declined=False,
        recorder=Recorder(ledger),
        ledger=ledger,
    )
    assert other["outcome"] == _outcome.REFUSED
    asked = _outcome.dry(
        raised=stop, asked=True, setup_declined=False, recorder=Recorder(ledger), ledger=ledger
    )
    assert asked == {"outcome": _outcome.ASKED}
