"""The BusyBox KVM decision and the narrowed lock it selects (#1729), with no bed.

``tests/conformance/_busybox_accel.py`` decides from a probe's TEXT, so every
answer the probe can give is fed in here as text. The narrowed hold is real
``flock``s in a temp directory: a second descriptor on a held file is refused
even inside the holding process, which is what lets one process observe the
exclusion (``tests/conformance/_console_safety.py``'s guard reads the same way).
"""

import fcntl
import os
import threading
import types
from pathlib import Path

import pytest

from tests._ambient_env import AMBIENT_OPT_INS
from tests.conformance import _busybox_accel as accel_mod
from tests.conformance._busybox_accel import (
    LOCK_KNOB,
    BusyBoxAccel,
    decide,
    decide_for_session,
    expected_units,
    family,
    lock_mode,
    probe_command,
)
from tests.conformance._console_safety import (
    BUSYBOX_FAMILY_LOCK,
    BUSYBOX_SLOT_NAME,
    TEST4_GUESTS_LOCK,
    busybox_cpu_slot,
    busybox_guest_lock,
    serialized_shared_cpu,
)

UNITS = expected_units()
NARROW = BusyBoxAccel(narrow=True, slots=2, reason="test")


def _answer(states: "dict[str, str] | None" = None, nproc: "int | None" = 2) -> str:
    """Probe output: every expected unit on KVM unless *states* says otherwise."""
    states = states or {}
    lines = [] if nproc is None else [f"nproc {nproc}"]
    lines += [f"unit {u} {states.get(u, 'kvm')}" for u in UNITS if states.get(u) != "absent"]
    return "\n".join(lines) + "\n"


def _refused(path: Path, op: int) -> bool:
    """Whether a NON-BLOCKING ``flock(op)`` on a fresh descriptor of *path* is refused."""
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, op | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


# --- the decision -----------------------------------------------------------


def test_the_knob_is_a_declared_ambient_opt_in():
    """Undeclared, tests/conftest.py strips it and `family` silently does nothing (#192)."""
    assert LOCK_KNOB in AMBIENT_OPT_INS


def test_the_expected_units_are_the_five_guests_of_the_guest_table():
    from scripts.build_busybox_guest_images import GUEST_TABLE

    assert [f"busybox-qemu-{g.version}.service" for g in GUEST_TABLE] == UNITS
    assert len(UNITS) == 5


def test_every_guest_on_kvm_narrows_to_one_slot_per_vcpu():
    accel = decide(_answer(nproc=2), UNITS)
    assert accel.narrow
    assert accel.slots == 2
    assert "all 5 guests on KVM" in accel.reason


def test_the_slots_never_exceed_the_guest_count():
    assert decide(_answer(nproc=16), UNITS).slots == len(UNITS)


@pytest.mark.parametrize("state", ["tcg", "down", "absent"])
def test_one_guest_off_kvm_keeps_the_family_lock(state):
    """One TCG guest is enough to starve the rest: the 2026-09-02 flake."""
    accel = decide(_answer({UNITS[2]: state}), UNITS)
    assert not accel.narrow
    assert UNITS[2] in accel.reason


@pytest.mark.parametrize(
    "output",
    [
        "",
        _answer(nproc=None),
        _answer(nproc=0),
        _answer() + "Permission denied\n",
        _answer().replace(" kvm", " KVM", 1),
    ],
    ids=["empty", "no-nproc", "zero-nproc", "stray-line", "unknown-state"],
)
def test_an_answer_it_cannot_read_keeps_the_family_lock(output):
    assert not decide(output, UNITS).narrow


def test_a_unit_answered_twice_is_unreadable():
    """A repeat cannot turn a TCG guest into a KVM one: the answer is refused whole."""
    for first in ("tcg", "kvm"):
        accel = decide(_answer({UNITS[0]: first}) + f"unit {UNITS[0]} kvm\n", UNITS)
        assert not accel.narrow
        assert "unreadable probe line" in accel.reason


def test_no_expected_guest_keeps_the_family_lock():
    assert not decide("nproc 2\n", []).narrow


def test_the_probe_command_asks_every_unit_for_its_kvm_vcpus():
    command = probe_command(UNITS)
    for unit in UNITS:
        assert unit in command
    assert "MainPID" in command
    assert "anon_inode:kvm-vcpu" in command
    assert 'echo "nproc $(nproc)"' in command


@pytest.mark.parametrize(
    ("raw", "mode"), [(None, "auto"), ("", "auto"), ("auto", "auto"), ("FAMILY", "family")]
)
def test_the_lock_mode_reads_the_knob(monkeypatch, raw, mode):
    if raw is None:
        monkeypatch.delenv(LOCK_KNOB, raising=False)
    else:
        monkeypatch.setenv(LOCK_KNOB, raw)
    assert lock_mode() == mode


def test_a_misspelt_lock_mode_is_refused(monkeypatch):
    monkeypatch.setenv(LOCK_KNOB, "per-guest")
    with pytest.raises(ValueError, match=LOCK_KNOB):
        lock_mode()


def test_family_mode_and_the_hermetic_venue_never_probe(monkeypatch):
    def _no_probe():
        raise AssertionError("probed test1")

    monkeypatch.setattr(accel_mod, "probe", _no_probe)
    monkeypatch.setenv("OTTO_CONFORMANCE_BED", "1")
    monkeypatch.setenv(LOCK_KNOB, "family")
    assert decide_for_session() == family(f"{LOCK_KNOB}=family")
    monkeypatch.setenv(LOCK_KNOB, "auto")
    monkeypatch.delenv("OTTO_CONFORMANCE_BED")
    assert not decide_for_session().narrow


def test_the_bed_venue_probes(monkeypatch):
    monkeypatch.setattr(accel_mod, "probe", lambda: NARROW)
    monkeypatch.setenv("OTTO_CONFORMANCE_BED", "1")
    monkeypatch.delenv(LOCK_KNOB, raising=False)
    assert decide_for_session() is NARROW


def test_a_failing_probe_keeps_the_family_lock(monkeypatch):
    async def _down(command):
        raise OSError("test1 unreachable")

    monkeypatch.setattr(accel_mod, "_probe_output", _down)
    accel = accel_mod.probe()
    assert not accel.narrow
    assert "test1 unreachable" in accel.reason


def test_a_probe_answer_is_decided(monkeypatch):
    async def _answered(command):
        return _answer()

    monkeypatch.setattr(accel_mod, "_probe_output", _answered)
    assert accel_mod.probe().narrow


def test_the_decision_survives_the_trip_to_a_worker():
    for accel in (NARROW, family("why not")):
        assert BusyBoxAccel.from_wire(accel.to_wire()) == accel


# --- the session's one decision (tests/conformance/conftest.py) --------------


def _config(workerinput=None):
    config = types.SimpleNamespace(stash={})
    if workerinput is not None:
        config.workerinput = workerinput
    return config


def test_a_worker_takes_the_controllers_decision_and_does_not_probe(monkeypatch):
    from tests.conformance import conftest

    monkeypatch.setattr(conftest, "decide_for_session", lambda: pytest.fail("the worker probed"))
    config = _config({accel_mod.WORKERINPUT_KEY: NARROW.to_wire()})
    assert conftest._session_accel(config) == NARROW


def test_a_process_without_a_handoff_decides_once(monkeypatch):
    from tests.conformance import conftest

    calls = []
    monkeypatch.setattr(conftest, "decide_for_session", lambda: calls.append(1) or NARROW)
    config = _config()
    assert conftest._session_accel(config) is NARROW
    assert conftest._session_accel(config) is NARROW
    assert calls == [1]


def test_the_controller_hands_its_decision_to_each_worker(monkeypatch):
    from tests.conformance import conftest

    monkeypatch.setattr(conftest, "decide_for_session", lambda: NARROW)
    config = _config()
    config.option = types.SimpleNamespace(collectonly=False)
    node = types.SimpleNamespace(config=config, workerinput={})
    conftest.pytest_configure_node(node)
    assert node.workerinput[accel_mod.WORKERINPUT_KEY] == NARROW.to_wire()


def test_a_collect_only_run_does_not_probe(monkeypatch):
    from tests.conformance import conftest

    monkeypatch.setattr(
        conftest, "decide_for_session", lambda: pytest.fail("probed for --collect-only")
    )
    config = _config()
    config.option = types.SimpleNamespace(collectonly=True)
    node = types.SimpleNamespace(config=config, workerinput={})
    conftest.pytest_configure_node(node)
    assert node.workerinput == {}
    monkeypatch.setenv("OTTO_CONFORMANCE_BED", "1")
    assert conftest.pytest_report_header(config) is None


# --- the narrowed hold (tests/conformance/_console_safety.py) ----------------


def _resource(tmp_path: Path, lock) -> Path:
    return tmp_path / lock.resource_name


def test_each_guest_has_its_own_lock_and_a_name_that_is_a_file_name():
    a, b = busybox_guest_lock("bb1281"), busybox_guest_lock("bb1350")
    assert a.resource_name != b.resource_name
    assert BUSYBOX_FAMILY_LOCK.resource_name not in {a.resource_name, b.resource_name}
    with pytest.raises(ValueError, match="lock file"):
        busybox_guest_lock("../bb1281")


def test_without_kvm_the_family_lock_is_held_exclusively(tmp_path):
    with serialized_shared_cpu(
        BUSYBOX_FAMILY_LOCK, tmp_path, element="bb1281", accel=family("tcg")
    ):
        assert _refused(_resource(tmp_path, BUSYBOX_FAMILY_LOCK), fcntl.LOCK_SH)
        assert not (tmp_path / busybox_guest_lock("bb1281").resource_name).exists()


def test_a_narrowed_hold_shares_the_family_and_owns_its_guest(tmp_path):
    guest = busybox_guest_lock("bb1281")
    with serialized_shared_cpu(BUSYBOX_FAMILY_LOCK, tmp_path, element="bb1281", accel=NARROW):
        family_file = _resource(tmp_path, BUSYBOX_FAMILY_LOCK)
        # Another narrowed item can share the family; a family-lock session cannot enter.
        assert not _refused(family_file, fcntl.LOCK_SH)
        assert _refused(family_file, fcntl.LOCK_EX)
        assert _refused(_resource(tmp_path, guest), fcntl.LOCK_SH)
        assert not _refused(_resource(tmp_path, busybox_guest_lock("bb1350")), fcntl.LOCK_EX)
    assert not _refused(_resource(tmp_path, guest), fcntl.LOCK_EX)
    assert not _refused(_resource(tmp_path, BUSYBOX_FAMILY_LOCK), fcntl.LOCK_EX)


def test_two_guests_run_at_once_while_slots_remain(tmp_path):
    with (
        serialized_shared_cpu(BUSYBOX_FAMILY_LOCK, tmp_path, element="bb1281", accel=NARROW),
        serialized_shared_cpu(BUSYBOX_FAMILY_LOCK, tmp_path, element="bb1350", accel=NARROW),
    ):
        for i in range(NARROW.slots):
            assert _refused(tmp_path / BUSYBOX_SLOT_NAME.format(i), fcntl.LOCK_EX)


def _blocks_until_released(tmp_path: Path, holder_element: str, waiter_element: str, accel) -> None:
    """A waiter on *waiter_element* stays out while *holder_element* is held, and enters after."""
    entered = threading.Event()

    def _wait():
        with serialized_shared_cpu(
            BUSYBOX_FAMILY_LOCK, tmp_path, element=waiter_element, accel=accel
        ):
            entered.set()

    with serialized_shared_cpu(BUSYBOX_FAMILY_LOCK, tmp_path, element=holder_element, accel=accel):
        waiter = threading.Thread(target=_wait, daemon=True)
        waiter.start()
        assert not entered.wait(0.5), "the waiter entered while the holder held"
    assert entered.wait(10), "the waiter never entered after the holder released"
    waiter.join(10)


def test_one_guest_takes_one_item_at_a_time(tmp_path):
    _blocks_until_released(tmp_path, "bb1281", "bb1281", NARROW)


def test_no_more_busy_guests_than_slots(tmp_path):
    """With one vCPU's slot, two different guests still take turns."""
    _blocks_until_released(
        tmp_path, "bb1281", "bb1350", BusyBoxAccel(narrow=True, slots=1, reason="1 vCPU")
    )


def test_a_family_session_waits_out_a_narrowed_one(tmp_path):
    """Two sessions that decided differently never overlap: the safety of mixed decisions."""
    entered = threading.Event()

    def _family():
        with serialized_shared_cpu(
            BUSYBOX_FAMILY_LOCK, tmp_path, element="bb1350", accel=family("tcg")
        ):
            entered.set()

    with serialized_shared_cpu(BUSYBOX_FAMILY_LOCK, tmp_path, element="bb1281", accel=NARROW):
        waiter = threading.Thread(target=_family, daemon=True)
        waiter.start()
        assert not entered.wait(0.5)
    assert entered.wait(10)
    waiter.join(10)


def test_the_test4_lock_never_narrows(tmp_path):
    with serialized_shared_cpu(TEST4_GUESTS_LOCK, tmp_path, element="ubu2404", accel=NARROW):
        assert _refused(_resource(tmp_path, TEST4_GUESTS_LOCK), fcntl.LOCK_SH)


def test_a_narrowed_hold_needs_its_guest(tmp_path):
    with (
        pytest.raises(ValueError, match="element"),
        serialized_shared_cpu(BUSYBOX_FAMILY_LOCK, tmp_path, accel=NARROW),
    ):
        pass


def test_a_slot_count_below_one_is_refused(tmp_path):
    with pytest.raises(ValueError, match="at least 1"), busybox_cpu_slot(0, tmp_path):
        pass
