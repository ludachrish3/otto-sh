"""The login contracts on an embedded board, run whole against a board on loopback.

The contracts run on the bed alone (``tests/conformance/_venue.py``). Here the
items and controls an embedded board is in are run on a real ``otto host <id>
login``, in a child on a pseudo-terminal, whose host is a
:class:`~tests._fixtures.zephyr_board.ZephyrBoard` in a process of its own:
the contracts read the child without giving up the event loop, so the board
cannot be served from this one.
"""

import subprocess
import sys

import pytest

from tests._fixtures.labdata import write_lab_json
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.profiles import Cell
from tests._fixtures.project_scaffold import make_project
from tests.conformance import test_frame_login_contract as frame_contract
from tests.conformance import test_identity_login_library_contract as library_contract
from tests.conformance._framing import set_item_mark, take_child_findings, take_injections
from tests.conformance._login_capture import LOGIN_PLACES, LoginCapture
from tests.conformance._mints import mint_mark
from tests.conformance._parts import PartsFailed
from tests.conformance._resolved import ResolvedCell
from tests.conformance._vocabulary import ZEPHYR_SHELLS

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(120)]


def _unopened():
    raise AssertionError("the contract opens no host in this process")


_BOARD = ResolvedCell(
    cell=Cell("board", "telnet", "console"),
    kind="bed-zephyr",
    open_host=_unopened,
    remote_scratch=None,
    vocabulary=next(iter(ZEPHYR_SHELLS.values())),
    entry="login",
    family="embedded",
)


@pytest.fixture
def item_running():
    """This process as the frame capture holds it while a conformance item runs."""
    set_item_mark(mint_mark())
    try:
        yield
    finally:
        take_child_findings()
        take_injections()
        set_item_mark(None)


@pytest.fixture
def board_words():
    """What the board's process is told about the board; nothing is a stock one."""
    return []


@pytest.fixture
def board_project(tmp_path, board_words):
    """A project whose lab ``boards`` holds the board, which is served while the test runs."""
    with subprocess.Popen(
        [sys.executable, "-m", "tests._fixtures.zephyr_board", *board_words],
        cwd=CHECKOUT_ROOT,
        stdout=subprocess.PIPE,
        text=True,
    ) as served:
        try:
            assert served.stdout is not None
            port = int(served.stdout.readline())
            root = make_project(
                tmp_path / "project",
                name="boards",
                extra='[project]\nlab_patterns = ["boards"]\n'
                '[[lab.sources]]\nbackend = "json"\npaths = ["lab_data"]\n',
            )
            write_lab_json(
                root / "lab_data" / "lab.json",
                [
                    {
                        "element": "board",
                        "labs": ["boards"],
                        "ip": "127.0.0.1",
                        "os_type": "zephyr",
                        "os_version": "3.7",
                        "telnet_options": {"port": port},
                    }
                ],
            )
            yield root
        finally:
            served.kill()


@pytest.fixture
def on_the_board(monkeypatch, board_project, item_running):
    """Both contracts' logins made on the board, by the command line."""

    def capture(_resolved, directory, *, plant=False, as_user=None, user=None):
        assert (as_user, user) == (None, None)
        return LoginCapture(
            ["-l", "boards", "host", "--term", "telnet", "board", "login"],
            directory=directory,
            roots=board_project,
            plant=plant,
        )

    async def login_capture(resolved, directory, *, plant):
        return capture(resolved, directory, plant=plant)

    monkeypatch.setattr(frame_contract, "login_capture", login_capture)
    monkeypatch.setattr(library_contract, "library_capture", capture)


async def test_a_login_on_a_board_shows_none_of_otto_s_frame(on_the_board, tmp_path):
    notes: "list[str]" = []
    assert frame_contract.applicable_cell(_BOARD)
    await frame_contract.test_a_login_shows_no_frame(_BOARD, tmp_path, notes.append)
    assert notes == [frame_contract.DIRECT]
    assert take_child_findings() == []


async def test_a_marker_typed_split_comes_back_whole_from_a_board(on_the_board, tmp_path):
    """The board prints the marker in both places a login writes to, and the echo of what was
    typed holds it in neither."""
    control = frame_contract.test_a_planted_marker_is_found_on_the_terminal_and_in_the_session_log
    await control(_BOARD, tmp_path)
    ((prefix, places),) = take_injections().items()
    assert places == LOGIN_PLACES
    found = take_child_findings()
    assert sorted((f.place, f.marker) for f in found) == [(p, prefix) for p in sorted(LOGIN_PLACES)]


async def test_the_library_contract_s_item_and_control_log_in_to_a_board(on_the_board, tmp_path):
    item = library_contract.test_a_library_login_lands_as_the_user_it_is_for
    control = (
        library_contract.test_control_another_account_a_skipped_hop_or_an_open_shell_is_refused
    )
    await item(_BOARD, tmp_path / "item")
    await control(_BOARD, tmp_path / "control")
    assert take_child_findings() == []


@pytest.mark.parametrize("board_words", [["deaf"]], ids=["no-echo"])
async def test_a_board_that_never_shows_what_is_typed_fails_both_contracts(on_the_board, tmp_path):
    """Its answers are whole, and print the typed word back: they are not taken for the echo."""
    with pytest.raises(AssertionError, match="did not show what was typed"):
        await frame_contract.test_a_login_shows_no_frame(_BOARD, tmp_path / "frame", [].append)
    with pytest.raises(PartsFailed) as failed:
        await library_contract.test_a_library_login_lands_as_the_user_it_is_for(
            _BOARD, tmp_path / "item"
        )
    assert failed.value.parts == {"login/opens"}
