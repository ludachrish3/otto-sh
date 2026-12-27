"""The release contract, driven identically through every built-in backend.

:class:`~otto.reservations.protocol.SupportsRelease` is optional; every
first-party backend that implements it is listed in ``_BACKENDS`` and run
through the SAME assertions — the per-backend difference is only how the
fixture seeds what each user holds. A backend added later joins by adding a
builder, never by growing its own copy of the contract.

The refusal half drives :func:`~otto.reservations.capability.require_capability`,
the one place a missing capability (release today, booking in #1553) becomes a
plain "this backend cannot" error.
"""

import json
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from otto.reservations import (
    NullReservationBackend,
    Reservation,
    ReservationBackendBase,
    ReservationBackendError,
    ReservationGate,
    ResolvedIdentity,
    SupportsRelease,
)
from otto.reservations.capability import UnsupportedCapabilityError, require_capability
from otto.reservations.json_backend import _JsonReservationBackend

_FUTURE = (datetime.now(timezone.utc) + timedelta(days=365)).strftime("%Y-%m-%dT%H:%M:%SZ")
_PAST = "2000-01-01T00:00:00Z"


def _json_file(tmp_path: Path) -> Path:
    path = tmp_path / "reservations.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "reservations": [
                    {"user": "alice", "resources": ["r1", "r2"], "expires": _FUTURE},
                    {"user": "alice", "resources": ["r3"]},
                    {"user": "alice", "resources": ["old"], "expires": _PAST},
                    {"user": "bob", "resources": ["r9", "r1"]},
                ],
            }
        )
    )
    return path


def _json_backend(tmp_path: Path) -> ReservationBackendBase:
    return _JsonReservationBackend(path=_json_file(tmp_path), username="alice")


def _null_backend(tmp_path: Path) -> ReservationBackendBase:
    return NullReservationBackend(username="alice")


_BACKENDS: dict[str, Callable[[Path], ReservationBackendBase]] = {
    "json": _json_backend,
    "none": _null_backend,
}


def _key(rows: list[Reservation]) -> list[tuple[str, str]]:
    return sorted((r.user, r.resource) for r in rows)


@pytest.fixture(params=sorted(_BACKENDS))
def backend(request, tmp_path) -> ReservationBackendBase:
    return _BACKENDS[request.param](tmp_path)


# ── the contract, one body for every backend ──────────────────────────────────


def test_every_builtin_backend_offers_release(backend):
    assert isinstance(backend, SupportsRelease)


def test_release_all_frees_everything_the_user_holds_and_nothing_else(backend):
    assert isinstance(backend, SupportsRelease)
    held = backend.fetch_reservations("alice")
    others = backend.fetch_reservations("bob")

    released = backend.release("alice")

    assert _key(released) == _key(held)
    assert backend.fetch_reservations("alice") == []
    assert _key(backend.fetch_reservations("bob")) == _key(others)


def test_release_named_resources_frees_only_those(backend):
    assert isinstance(backend, SupportsRelease)
    held = backend.fetch_reservations("alice")
    target = {r.resource for r in held[:1]}

    released = backend.release("alice", resources=target)

    assert {r.resource for r in released} == target
    assert _key(backend.fetch_reservations("alice")) == _key(
        [r for r in held if r.resource not in target]
    )


def test_releasing_what_the_user_does_not_hold_releases_nothing(backend):
    assert isinstance(backend, SupportsRelease)
    held = backend.fetch_reservations("alice")
    others = backend.fetch_reservations("bob")

    # r9 is bob's: the identity never reaches another user's booking.
    assert backend.release("alice", resources={"r9", "never-declared"}) == []

    assert _key(backend.fetch_reservations("alice")) == _key(held)
    assert _key(backend.fetch_reservations("bob")) == _key(others)


def test_release_is_idempotent(backend):
    assert isinstance(backend, SupportsRelease)
    backend.release("alice")
    assert backend.release("alice") == []


# ── json specifics: the file it rewrites ──────────────────────────────────────


def test_json_release_keeps_a_shared_entrys_other_resources_and_expired_rows(tmp_path):
    backend = _json_backend(tmp_path)
    backend.release("alice", resources={"r1"})

    data = json.loads((tmp_path / "reservations.json").read_text())
    assert data["version"] == 1
    assert data["reservations"] == [
        {"user": "alice", "resources": ["r2"], "expires": _FUTURE},
        {"user": "alice", "resources": ["r3"]},
        # Expired rows are not reservations; release leaves them as written.
        {"user": "alice", "resources": ["old"], "expires": _PAST},
        {"user": "bob", "resources": ["r9", "r1"]},
    ]


def test_json_release_drops_an_entry_left_with_no_resources(tmp_path):
    backend = _json_backend(tmp_path)
    backend.release("alice", resources={"r3"})

    data = json.loads((tmp_path / "reservations.json").read_text())
    assert {"user": "alice", "resources": ["r3"]} not in data["reservations"]
    assert len(data["reservations"]) == 3


def test_json_release_on_an_unreadable_file_is_a_backend_error(tmp_path):
    backend = _JsonReservationBackend(path=tmp_path / "missing.json", username="alice")
    with pytest.raises(ReservationBackendError, match="Failed to read"):
        backend.release("alice")


def test_json_release_writing_nothing_leaves_the_file_untouched(tmp_path):
    backend = _json_backend(tmp_path)
    path = tmp_path / "reservations.json"
    before = path.read_text()
    backend.release("alice", resources={"r9"})
    assert path.read_text() == before


def test_json_release_on_a_file_with_no_reservations_key_releases_nothing(tmp_path):
    """``reservations`` defaults to empty; release reads the same model the queries do."""
    path = tmp_path / "reservations.json"
    path.write_text('{"version": 1}')
    backend = _JsonReservationBackend(path=path, username="alice")
    assert backend.release("alice") == []
    assert path.read_text() == '{"version": 1}'


def test_json_release_through_a_symlink_edits_the_shared_target(tmp_path):
    """The link is read through, so it must be written through: the target loses the booking."""
    shared = tmp_path / "shared"
    shared.mkdir()
    target = _json_file(shared)
    link = tmp_path / "reservations-link.json"
    link.symlink_to(target)
    backend = _JsonReservationBackend(path=link, username="alice")

    released = backend.release("alice", resources={"r3"})

    assert {r.resource for r in released} == {"r3"}
    assert link.is_symlink()
    data = json.loads(target.read_text())
    assert {"user": "alice", "resources": ["r3"]} not in data["reservations"]
    assert [r.resource for r in backend.fetch_reservations("alice")] == ["r1", "r2"]


def test_json_concurrent_releases_both_persist(tmp_path):
    """Two releases racing on one file: each one's removal survives the other's write.

    The first release pauses between reading the file and writing it back; the
    second starts inside that pause. Unlocked, the second reads the stale file
    and its write restores the first's booking (or the other way round).
    """
    path = _json_file(tmp_path)
    first = _JsonReservationBackend(path=path, username="alice")
    second = _JsonReservationBackend(path=path, username="alice")
    first_has_read = threading.Event()
    real_read = first._load

    def slow_read():
        result = real_read()
        first_has_read.set()
        time.sleep(0.3)
        return result

    first._load = slow_read  # type: ignore[method-assign]
    worker = threading.Thread(target=first.release, args=("alice",), kwargs={"resources": {"r1"}})
    worker.start()
    assert first_has_read.wait(timeout=10)
    second.release("alice", resources={"r3"})
    worker.join(timeout=10)

    assert [r.resource for r in first.fetch_reservations("alice")] == ["r2"]


# ── a backend without the capability says so ──────────────────────────────────


class _ReadOnly(ReservationBackendBase):
    def fetch_reservations(self, username, *, start=None, end=None):
        return [Reservation(user=username, resource="r1")]

    def backend_name(self) -> str:
        return "read-only"


def test_require_capability_names_the_backend_and_the_action():
    with pytest.raises(UnsupportedCapabilityError) as exc:
        require_capability(
            _ReadOnly(username="alice"), capability=SupportsRelease, action="release"
        )
    message = str(exc.value)
    assert "read-only" in message
    assert "release" in message


def test_require_capability_returns_the_backend_when_it_has_it(tmp_path):
    backend = _json_backend(tmp_path)
    assert require_capability(backend, capability=SupportsRelease, action="release") is backend


# ── the gate: the framework-free entry point the CLI calls ────────────────────


def test_gate_release_acts_as_the_resolved_identity(tmp_path):
    backend = _json_backend(tmp_path)
    gate = ReservationGate(
        backend=backend, identity=ResolvedIdentity(username="alice", source="$USER")
    )
    released = gate.release_reservations(resources=None)
    assert {r.user for r in released} == {"alice"}
    assert {r.resource for r in released} == {"r1", "r2", "r3"}


def test_gate_release_builds_the_backend_under_skip(tmp_path):
    """``-R`` skips building the backend for the gate; an explicit release still needs it."""
    built: list[ReservationBackendBase] = []

    def factory() -> ReservationBackendBase:
        built.append(_json_backend(tmp_path))
        return built[-1]

    gate = ReservationGate(
        backend=None,
        identity=ResolvedIdentity(username="alice", source="$USER"),
        skip_check=True,
        backend_factory=factory,
    )
    assert {r.resource for r in gate.release_reservations(resources={"r3"})} == {"r3"}
    assert len(built) == 1


def test_gate_release_refuses_a_read_only_backend():
    gate = ReservationGate(
        backend=_ReadOnly(username="alice"),
        identity=ResolvedIdentity(username="alice", source="$USER"),
    )
    with pytest.raises(UnsupportedCapabilityError, match="read-only"):
        gate.release_reservations(resources=None)
