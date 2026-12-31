"""What "ready" and "failed" mean for an Ubuntu guest (``scripts/bed/ubuntu_ready.py``).

Nothing runs a command: the way to a hop is a function that answers from a table and keeps the
list of the commands it was given.
"""

import pytest

from scripts.bed import ubuntu_ready
from scripts.bed.common import BedError
from scripts.bed.ubuntu_ready import Answer
from scripts.render_chaos_guest_seed import GUESTS, console_log

GUEST = GUESTS["ubumod1"]
SHOWN = (
    "LoadState=loaded\nUnitFileState=disabled\nActiveState=active\nNRestarts=0\nInvocationID=abc\n"
)


class Hop:
    """A hop that answers ``systemctl show`` and ``grep`` from fields, and keeps what it saw."""

    def __init__(self, shown: str = SHOWN, show_status: int = 0) -> None:
        self.shown = shown
        self.show_status = show_status
        self.grep_done = [0]
        self.grep_panic = ""
        self.grep_panic_status = 1
        self.seen: "list[list[str]]" = []

    def __call__(self, argv):
        self.seen.append(list(argv))
        if argv[:2] == ["systemctl", "show"]:
            return Answer(self.show_status, self.shown)
        if argv[:2] == ["grep", "-q"]:
            return Answer(
                self.grep_done.pop(0) if len(self.grep_done) > 1 else self.grep_done[0], ""
            )
        if argv[:3] == ["grep", "-m", "1"]:
            return Answer(self.grep_panic_status, self.grep_panic)
        raise AssertionError(argv)


def test_the_unit_is_read_in_one_command_with_the_five_properties():
    hop = Hop()
    state, error = ubuntu_ready.unit_state(hop, GUEST.unit)
    assert error == ""
    assert state == {
        "LoadState": "loaded",
        "UnitFileState": "disabled",
        "ActiveState": "active",
        "NRestarts": "0",
        "InvocationID": "abc",
    }
    assert len(hop.seen) == 1
    command = hop.seen[0]
    assert command[:2] == ["systemctl", "show"]
    assert command[-1] == GUEST.unit
    named = [command[i + 1] for i, word in enumerate(command) if word == "-p"]
    assert named == ["LoadState", "UnitFileState", "ActiveState", "NRestarts", "InvocationID"]


@pytest.mark.parametrize("hop", [Hop(show_status=255), Hop(shown="")])
def test_a_unit_that_cannot_be_read_is_an_error_and_no_state(hop):
    state, error = ubuntu_ready.unit_state(hop, GUEST.unit, "test1")
    assert state == {}
    assert f"the state of {GUEST.unit} could not be read in test1 (status" in error


def test_a_guest_is_ready_when_its_unit_is_active_and_this_starts_console_says_cloud_init_ended():
    hop = Hop()
    errors: "list[str]" = []
    assert ubuntu_ready.ready(hop, GUEST, errors) is True
    assert errors == []
    looked = [c for c in hop.seen if c[0] == "grep"]
    assert looked == [["grep", "-q", ubuntu_ready.CLOUD_INIT_DONE, console_log(GUEST)]]


def test_a_unit_that_is_not_active_is_not_ready_and_its_console_is_not_read():
    hop = Hop(shown=SHOWN.replace("ActiveState=active", "ActiveState=activating"))
    assert ubuntu_ready.ready(hop, GUEST, []) is False
    assert not [c for c in hop.seen if c[0] == "grep"]


def test_a_console_without_the_line_is_no_error_and_one_that_cannot_be_read_is():
    hop = Hop()
    hop.grep_done = [1]
    errors: "list[str]" = []
    assert ubuntu_ready.ready(hop, GUEST, errors, where="test1") is False
    assert errors == []
    hop.grep_done = [2]
    assert ubuntu_ready.ready(hop, GUEST, errors, where="test1") is False
    assert errors == [f"{console_log(GUEST)} could not be read in test1 (status 2)"]


@pytest.mark.parametrize("state", ["failed", "inactive"])
def test_a_unit_that_ended_has_failed(state):
    hop = Hop(shown=SHOWN.replace("ActiveState=active", f"ActiveState={state}"))
    assert ubuntu_ready.failure(hop, GUEST, []) == f"{GUEST.unit} is {state}"


def test_a_restarted_unit_has_failed():
    hop = Hop(shown=SHOWN.replace("NRestarts=0", "NRestarts=2"))
    assert (
        ubuntu_ready.failure(hop, GUEST, []) == f"{GUEST.unit} was restarted by systemd 2 time(s)"
    )


def test_a_kernel_panic_has_failed_and_a_quiet_console_has_not():
    hop = Hop()
    assert ubuntu_ready.failure(hop, GUEST, []) == ""
    hop.grep_panic = "Kernel panic - not syncing"
    hop.grep_panic_status = 0
    assert ubuntu_ready.failure(hop, GUEST, []) == "its console says: Kernel panic - not syncing"


def test_a_state_that_cannot_be_read_says_nothing_and_names_why():
    errors: "list[str]" = []
    assert ubuntu_ready.failure(Hop(show_status=1), GUEST, errors) == ""
    assert len(errors) == 1


def test_the_console_command_reads_every_console_file_of_the_guest():
    assert ubuntu_ready.console_command(GUEST, 25) == [
        "sh",
        "-c",
        ubuntu_ready.CONSOLE_TAILS,
        "sh",
        "25",
        console_log(GUEST),
    ]


def test_the_wait_sweeps_every_item_after_the_round_that_found_the_last_ready():
    seen: "list[str]" = []

    def ready(item, errors):
        seen.append(f"ready {item}")
        return True

    def failure(item, errors):
        seen.append(f"failure {item}")
        return ""

    ubuntu_ready.wait_ready(
        ["a", "b"],
        ready=ready,
        failure=failure,
        label=str,
        tails=lambda items: "",
        timeout_s=5,
        poll_s=0.01,
    )
    assert seen == ["ready a", "ready b", "failure a", "failure b"]


def test_a_failure_ends_the_wait_at_once_naming_the_item_and_its_tails():
    with pytest.raises(BedError, match=r"^b failed: it ended\ntails of b$"):
        ubuntu_ready.wait_ready(
            ["a", "b"],
            ready=lambda item, errors: False,
            failure=lambda item, errors: "it ended" if item == "b" else "",
            label=str,
            tails=lambda items: f"tails of {','.join(items)}",
            timeout_s=60,
            poll_s=0.01,
        )


def test_the_time_out_names_what_was_not_ready_and_what_could_not_be_read():
    def ready(item, errors):
        errors.append("no answer")
        return False

    with pytest.raises(BedError) as raised:
        ubuntu_ready.wait_ready(
            ["a"],
            ready=ready,
            failure=lambda item, errors: "",
            label=lambda item: f"{item} (in hop)",
            tails=lambda items: "tails",
            timeout_s=0.05,
            poll_s=0.01,
        )
    assert str(raised.value) == (
        "0.05 s passed and these guests were not ready: a (in hop)\n"
        "probe error: a (in hop): no answer\ntails"
    )


@pytest.mark.parametrize("status", [-9, 2, 255])
def test_a_console_that_was_not_looked_at_is_an_error_and_neither_ready_nor_a_panic(status):
    """-9: a signal ended the ssh before it answered; 2: grep could not read; 255: ssh failed."""
    hop = Hop()
    hop.grep_done = [status]
    hop.grep_panic_status = status
    errors: "list[str]" = []
    assert ubuntu_ready.ready(hop, GUEST, errors) is False
    assert ubuntu_ready.panic_line(hop, GUEST, errors) == ""
    assert len(errors) == 2
    assert all(f"could not be read in {GUEST.hop} (status {status})" in line for line in errors)
