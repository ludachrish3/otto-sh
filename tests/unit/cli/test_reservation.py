"""Unit tests for ``otto reservation whoami`` and ``otto reservation check``.

Both commands accept a ``typer.Context`` (which is a thin wrapper around a
click.Context) and read ``ctx.meta["otto_reservation"]``. We construct a
click.Context directly so we can populate ``.meta`` without running the
top-level main callback.
"""

import click
import pytest
import typer

from otto.cli.reservation import check, release, whoami
from otto.host.element import Element
from otto.labs.loader import Lab
from otto.reservations import (
    NullReservationBackend,
    Reservation,
    ReservationBackendBase,
    ReservationBackendError,
    ReservationGate,
    ResolvedIdentity,
)
from tests._fixtures.fleet import _project, install_scoped_context

# The raises-checks below catch what the production code raises: typer.Exit.
# Under typer >= 0.26 that is typer's own vendored exception
# (typer._click.exceptions.Exit), which is NOT the real click.exceptions.Exit —
# spell the typer name, never click's class (and never a local alias: the
# typer-exit-raises-must-assert-code gate can only see the literal spelling).


def _make_ctx(meta: dict) -> typer.Context:
    """Build a typer.Context (backed by click.Context) with the given meta."""
    cmd = click.Command("reservation")
    ctx = click.Context(cmd)
    ctx.meta.update(meta)
    # typer.Context is a subclass of click.Context, so cast is valid here
    return ctx  # type: ignore[return-value]


def _root_options(labs: list[str] | None):
    """A RootOptions with only the fields the reservation commands read set meaningfully."""
    from tests._fixtures.rootoptions import make_root_options

    return make_root_options(labs=labs)


class _FakeBackend:
    def backend_name(self) -> str:
        return "fake"

    @property
    def reservations(self) -> list[Reservation]:
        return [Reservation(user="alice", resource="r1")]


# ── whoami ─────────────────────────────────────────────────────────────────────


def test_whoami_exits_1_when_no_identity(capsys):
    res = ReservationGate(backend=None, identity=None, skip_check=False)
    ctx = _make_ctx({"otto_reservation": res})
    with pytest.raises(typer.Exit) as exc:
        whoami(ctx)
    assert exc.value.exit_code == 1


def test_whoami_exits_1_when_no_reservation_key(capsys):
    """Without the top-level callback, ctx.meta has no key — whoami exits 1 via identity=None path."""  # noqa: E501 — descriptive docstring
    ctx = _make_ctx({})
    # res = ctx.meta.get("otto_reservation") returns None → identity is None → Exit(1)
    with pytest.raises(typer.Exit) as exc:
        whoami(ctx)
    assert exc.value.exit_code == 1


def test_whoami_prints_identity_when_configured(capsys):
    identity = ResolvedIdentity(username="alice", source="$USER")
    backend = _FakeBackend()
    res = ReservationGate(backend=backend, identity=identity, skip_check=False)
    # No lab anywhere: no root options, no loaded lab — whoami must not care.
    ctx = _make_ctx({"otto_reservation": res})

    whoami(ctx)  # must not raise

    captured = capsys.readouterr()
    assert "alice" in captured.out
    assert "fake" in captured.out
    assert "<none>" in captured.out  # the lab line reports no lab was named


def test_whoami_reports_requested_lab_names_without_loading(capsys):
    """whoami echoes the --lab names from root options; it never loads the lab."""
    from otto.cli.invoke import RootOptions

    identity = ResolvedIdentity(username="alice", source="$USER")
    res = ReservationGate(backend=_FakeBackend(), identity=identity, skip_check=False)
    opts = _root_options(labs=["tech1", "overlay"])
    ctx = _make_ctx({"otto_reservation": res, "_otto_root_options": opts})
    assert isinstance(opts, RootOptions)

    whoami(ctx)

    assert "tech1+overlay" in capsys.readouterr().out


def test_whoami_is_lab_free(capsys):
    """With no preamble-populated state, whoami resolves identity + backend from
    project settings + root options alone — the lab-free path."""
    from unittest.mock import patch

    identity = ResolvedIdentity(username="alice", source="$USER")
    state = ReservationGate(backend=_FakeBackend(), identity=identity, skip_check=False)
    ctx = _make_ctx({"_otto_root_options": _root_options(labs=None)})

    with (
        patch("otto.cli.reservation.build_reservation_gate", return_value=state) as build,
        patch("otto.declared.get_projects", return_value=[]),
    ):
        whoami(ctx)

    build.assert_called_once()
    out = capsys.readouterr().out
    assert "alice" in out
    assert "<none>" in out
    # The resolved state is memoized for any later subcommand in the invocation.
    assert ctx.meta["otto_reservation"] is state


# ── check ──────────────────────────────────────────────────────────────────────


_CELL = "\N{BOX DRAWINGS LIGHT VERTICAL}"
"""``box.ROUNDED``'s cell border — the one character only a table row carries.

Used as an extra fragment wherever a plain-prose line elsewhere in the output
could satisfy the same anchor (the missing-reservation error names the resource
and its level too), so the assertion pins the TABLE rather than the capture."""


def _table_row(out: str, *fragments: str) -> bool:
    """Report whether ONE rendered line holds every fragment.

    A bare ``"host"``, ``"lab"`` or ``"no"`` turns up all over a Rich table's
    chrome, its title and the surrounding prose; the level and the held flag
    only mean anything ON the row that names the resource. Scanning lines is
    what keeps these assertions pinned to the row rather than to the capture.
    """
    return any(all(fragment in line for fragment in fragments) for line in out.splitlines())


def _flat(out: str) -> str:
    """Collapse every run of whitespace, so a wrapped line still reads as one string.

    Rich word-wraps a table's TITLE at the table's own width — which is set by
    the widest cell, not by ``COLUMNS`` — so a title assertion that spanned a
    fold would fail for a reason that has nothing to do with the requirement.
    """
    return " ".join(out.split())


def _slot_host(fixture_id: str, host_id: str, resource: str):
    """A host carrying resources at BOTH the element and the host level.

    ``make_host`` looks its argument up as a tech1 fixture element name (see
    ``tests/_fixtures/labdata.py:host_data``), so a real fixture id builds a
    valid host and the reservation-relevant fields are overridden afterwards —
    plain dataclass fields, the same shape
    ``tests/unit/reservations/test_check.py:_three_level_lab`` uses. The
    rendered owner is the element's slug, ``chassis``, which is the origin the
    table has to show.
    """
    from tests.conftest import make_host

    host = make_host(fixture_id)
    host.id = host_id
    host.element = Element(name="chassis", resources=frozenset({"chassis-1"}))
    host.resources = frozenset({resource})
    return host


def _rig_lab(*hosts) -> Lab:
    """A lab named ``rig`` holding *hosts* — ``add_host`` stamps their ``source_lab``."""
    lab = Lab(name="rig", resources=set())
    for host in hosts:
        lab.add_host(host)
    return lab


class _HoldsSlot1(_FakeBackend):
    """Holds the chassis and ``slot-1`` — deliberately NOT ``slot-2``.

    That gap is what makes the narrowing testable at both call sites: a
    ``check`` that computed either the table or the verdict over the whole lab
    would find ``slot-2`` unheld and exit 1.
    """

    @property
    def reservations(self) -> list[Reservation]:
        return [
            Reservation(user="alice", resource="chassis-1"),
            Reservation(user="alice", resource="slot-1"),
        ]


def test_check_exits_1_when_not_configured(capsys):
    ctx = _make_ctx(
        {"otto_reservation": ReservationGate(backend=None, identity=None, skip_check=False)}
    )
    with pytest.raises(typer.Exit) as exc:
        check(ctx)
    assert exc.value.exit_code == 1


def test_check_passes_when_fully_reserved(capsys):
    identity = ResolvedIdentity(username="alice", source="$USER")
    backend = _FakeBackend()
    res = ReservationGate(backend=backend, identity=identity, skip_check=False)
    ctx = _make_ctx({"otto_reservation": res})

    lab = Lab(name="test_lab", resources={"r1"})
    install_scoped_context(lab, [])
    check(ctx)  # must not raise

    assert "OK" in capsys.readouterr().out


def test_check_exits_1_on_missing_reservation(capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "300")

    class _EmptyBackend(_FakeBackend):
        @property
        def reservations(self) -> list[Reservation]:
            return []

    identity = ResolvedIdentity(username="alice", source="$USER")
    res = ReservationGate(backend=_EmptyBackend(), identity=identity, skip_check=False)
    ctx = _make_ctx({"otto_reservation": res})

    lab = Lab(name="test_lab", resources={"r1"})
    install_scoped_context(lab, [])
    with pytest.raises(typer.Exit) as exc:
        check(ctx)
    assert exc.value.exit_code == 1
    # The table still renders, and the unheld row is flagged — the requirement
    # is shown BEFORE the verdict, so a failing check explains itself. The cell
    # border is part of the anchor on purpose: MissingReservationError's own
    # "(held by: unknown — this backend cannot report other users)" line (no
    # ``holders``, only the retired ``who_reserved``) names the same resource,
    # the same level and contains "no", so a borderless anchor would be
    # satisfied by the error.
    assert _table_row(capsys.readouterr().out, _CELL, "r1", "lab", "no")


def test_check_prints_the_requirement_table_before_the_verdict(capsys, monkeypatch):
    """Every requirement is shown with its ORIGIN — the slot, not just the string."""
    monkeypatch.setenv("COLUMNS", "300")

    identity = ResolvedIdentity(username="alice", source="$USER")
    res = ReservationGate(backend=_HoldsSlot1(), identity=identity, skip_check=False)
    ctx = _make_ctx({"otto_reservation": res})

    lab = _rig_lab(_slot_host("test1", "chassis1", "slot-1"))
    install_scoped_context(lab, [])

    check(ctx)

    out = capsys.readouterr().out
    assert "resource" in out
    assert "level" in out
    assert "owner" in out
    assert "held" in out
    assert _table_row(out, "chassis-1", "element", "│ chassis  │", "yes")
    assert _table_row(out, "slot-1", "host", "chassis1", "yes")
    # The title's IDENTITY half, not just its count: a table that named the
    # wrong lab or the wrong user would still be a correct-looking table.
    assert "reservations required by lab rig for alice" in _flat(out)
    assert out.index("chassis-1") < out.index("OK — all required resources are reserved")


def test_check_table_covers_only_the_hosts_in_play(capsys, monkeypatch, tmp_path):
    """A declaring project narrows the fleet, and the requirement narrows with it."""
    monkeypatch.setenv("COLUMNS", "300")

    identity = ResolvedIdentity(username="alice", source="$USER")
    res = ReservationGate(backend=_HoldsSlot1(), identity=identity, skip_check=False)
    ctx = _make_ctx({"otto_reservation": res})

    lab = _rig_lab(
        _slot_host("test1", "chassis1", "slot-1"),
        _slot_host("test2", "chassis2", "slot-2"),
    )
    install_scoped_context(lab, [_project(tmp_path, "r1", labs=["rig"], hosts=["chassis1"])])

    check(ctx)  # must not raise: slot-2 is unheld, but chassis2 is out of play

    out = capsys.readouterr().out
    assert _table_row(out, "slot-1", "host", "chassis1")
    # chassis2 is outside this run's fleet of interest, so its host-level
    # resource is neither a row in the table nor a requirement of the verdict.
    assert "slot-2" not in out
    assert "(1 host(s) in play)" in _flat(out)
    assert "OK — all required resources are reserved" in out


def test_check_drops_the_hosts_of_an_excluded_project(capsys, monkeypatch, tmp_path):
    """``-E r2`` takes ``chassis2`` out of play, so its unheld ``slot-2`` is not required."""
    monkeypatch.setenv("COLUMNS", "300")

    identity = ResolvedIdentity(username="alice", source="$USER")
    res = ReservationGate(backend=_HoldsSlot1(), identity=identity, skip_check=False)
    ctx = _make_ctx({"otto_reservation": res})

    lab = _rig_lab(
        _slot_host("test1", "chassis1", "slot-1"),
        _slot_host("test2", "chassis2", "slot-2"),
    )
    install_scoped_context(
        lab,
        [
            _project(tmp_path, "r1", labs=["rig"], hosts=["chassis1"]),
            _project(tmp_path, "r2", labs=["rig"], hosts=["chassis2"]),
        ],
        exclude_projects=["r2"],
    )

    check(ctx)  # must not raise: slot-2 is unheld, but only the excluded r2 wants chassis2

    out = capsys.readouterr().out
    assert _table_row(out, "slot-1", "host", "chassis1")
    assert "slot-2" not in out
    assert "(1 host(s) in play)" in _flat(out)
    assert "OK — all required resources are reserved" in out


def test_check_under_an_empty_declared_fleet_reports_zero_hosts_in_play(
    capsys, monkeypatch, tmp_path
):
    """A declaration that admits nothing is 0 hosts in play, not a refusal from this command.

    ``check`` reports; it walks nothing, so the fleet-shaped abort belongs to
    the walk a run would do next and not here. With no host selected the
    requirement is the lab's own set — the element and host rows have no host
    to come from — and the title says so.

    Mutation: pass ``require_nonempty=True`` at ``reservation.py``'s
    ``admissible_ids`` call and this goes red with ``ProjectScopeError``.
    """
    monkeypatch.setenv("COLUMNS", "300")

    identity = ResolvedIdentity(username="alice", source="$USER")
    res = ReservationGate(backend=_FakeBackend(), identity=identity, skip_check=False)
    ctx = _make_ctx({"otto_reservation": res})

    lab = _rig_lab(_slot_host("test1", "chassis1", "slot-1"))
    lab.resources = {"r1"}
    install_scoped_context(lab, [_project(tmp_path, "r1", labs=["rig"], hosts=["nothing-matches"])])

    check(ctx)

    out = capsys.readouterr().out
    assert _table_row(out, _CELL, "r1", "lab", "rig", "yes")
    assert "(0 host(s) in play)" in _flat(out)
    # No host is in play, so neither the element's set nor the host's is required.
    assert "chassis-1" not in out
    assert "slot-1" not in out
    assert "OK — all required resources are reserved" in out


def test_check_says_so_when_nothing_is_required(capsys, monkeypatch):
    """An empty requirement gets a sentence, and NO table at all.

    An empty bordered header box above the sentence is chrome that says
    nothing — the sentence is the whole message.
    """
    monkeypatch.setenv("COLUMNS", "300")

    identity = ResolvedIdentity(username="alice", source="$USER")
    res = ReservationGate(backend=_FakeBackend(), identity=identity, skip_check=False)
    ctx = _make_ctx({"otto_reservation": res})

    install_scoped_context(_rig_lab(), [])

    check(ctx)

    out = capsys.readouterr().out
    assert "(this lab requires no reservation for the hosts in play)" in _flat(out)
    assert "OK — all required resources are reserved" in out
    assert _CELL not in out  # no table was drawn


def test_check_does_not_query_the_backend_when_nothing_is_required(capsys, monkeypatch):
    """A backend outage must not fail a run that needs no reservation.

    ``build_report`` (reached through ``gate.report()``) computes the
    requirement and returns on an empty one BEFORE it ever queries, and the
    table is rendered from that report, so the command cannot start failing
    where it used to succeed.
    """
    monkeypatch.setenv("COLUMNS", "300")

    class _UnreachableBackend(_FakeBackend):
        @property
        def reservations(self) -> list[Reservation]:
            raise ReservationBackendError("unreachable")

    identity = ResolvedIdentity(username="alice", source="$USER")
    res = ReservationGate(backend=_UnreachableBackend(), identity=identity, skip_check=False)
    ctx = _make_ctx({"otto_reservation": res})

    install_scoped_context(_rig_lab(), [])

    check(ctx)  # must not raise: nothing is required, so nothing is asked

    out = capsys.readouterr().out
    assert "(this lab requires no reservation for the hosts in play)" in _flat(out)
    assert "OK — all required resources are reserved" in out


def test_check_table_renders_n_a_under_the_null_backend(capsys, monkeypatch):
    """The ``"none"`` backend reserves nothing, so ``held`` has no answer to give.

    ``build_report`` short-circuits on it, leaving every row's ``held`` as
    ``None``, and the verdict prints OK. A table that queried it anyway would
    get ``set()`` back and render every requirement as unheld directly above
    that OK line — the display contradicting the verdict.
    """
    monkeypatch.setenv("COLUMNS", "300")

    identity = ResolvedIdentity(username="alice", source="$USER")
    # username="alice": with it unset, ReservationBackendBase.reservations
    # raises on the missing username before fetch_reservations is ever
    # reached, and that accidental failure would mask the guard under test.
    res = ReservationGate(
        backend=NullReservationBackend(username="alice"), identity=identity, skip_check=False
    )
    ctx = _make_ctx({"otto_reservation": res})

    lab = _rig_lab(_slot_host("test1", "chassis1", "slot-1"))
    install_scoped_context(lab, [])

    check(ctx)  # must not raise

    out = capsys.readouterr().out
    assert _table_row(out, _CELL, "slot-1", "host", "n/a")
    assert _table_row(out, _CELL, "chassis-1", "element", "n/a")
    # Not one cell claims the requirement is unheld. Anchored on the rendered
    # CELL — rich pads a cell to its column width, so an unheld row carries
    # " no " with the padding — never on a bare "no": that is two letters
    # inside any identifier or owner a real lab might carry (`slot-north`),
    # and this assertion would then be red for a reason it is not about.
    assert not _table_row(out, _CELL, " no ")
    assert "OK — all required resources are reserved" in out


def test_check_renders_a_resource_that_looks_like_markup_verbatim(capsys, monkeypatch):
    """Resource identifiers are OPAQUE — rich must not read one as a style tag.

    ``rack[a]`` is a legal identifier and rich's markup parser accepts any tag
    opening with a letter, so an unescaped cell renders as ``rack`` — the table
    would name a resource that is not the one being checked, which is the
    silent-wrong-answer this table exists to prevent.
    """
    monkeypatch.setenv("COLUMNS", "300")

    class _HoldsBracketed(_FakeBackend):
        @property
        def reservations(self) -> list[Reservation]:
            return [Reservation(user="alice", resource="rack[a]")]

    identity = ResolvedIdentity(username="alice", source="$USER")
    res = ReservationGate(backend=_HoldsBracketed(), identity=identity, skip_check=False)
    ctx = _make_ctx({"otto_reservation": res})

    install_scoped_context(Lab(name="rig", resources={"rack[a]"}), [])

    check(ctx)

    out = capsys.readouterr().out
    assert _table_row(out, _CELL, "rack[a]", "lab", "rig", "yes")


def test_check_table_does_not_credit_a_foreign_users_row(capsys, monkeypatch):
    """A row for someone else must not render ``yes`` for the invoking user.

    ``build_report`` filters ``active_reservations`` down to
    ``r.user == username`` once, for the rows and the verdict alike, so the
    table cannot render ``yes`` directly above a refusal naming the same
    resource as missing.

    Mutation: drop the ``if r.user == username`` filter from the ``own`` list
    in ``otto.reservations.report.build_report`` and this goes red.
    """
    monkeypatch.setenv("COLUMNS", "300")

    class _HoldsForBob(_FakeBackend):
        @property
        def reservations(self) -> list[Reservation]:
            return [Reservation(user="bob", resource="r1")]

    identity = ResolvedIdentity(username="alice", source="$USER")
    res = ReservationGate(backend=_HoldsForBob(), identity=identity, skip_check=False)
    ctx = _make_ctx({"otto_reservation": res})

    lab = Lab(name="test_lab", resources={"r1"})
    install_scoped_context(lab, [])
    with pytest.raises(typer.Exit) as exc:
        check(ctx)
    assert exc.value.exit_code == 1

    out = capsys.readouterr().out
    assert _table_row(out, _CELL, "r1", "lab", "no")


def test_whoami_builds_backend_on_demand(capsys):
    identity = ResolvedIdentity(username="alice", source="--holder")
    # -R shape: backend not built, but a factory is available.
    res = ReservationGate(
        backend=None,
        identity=identity,
        skip_check=True,
        backend_factory=_FakeBackend,
    )
    ctx = _make_ctx({"otto_reservation": res})

    whoami(ctx)

    out = capsys.readouterr().out
    assert "alice" in out
    assert "fake" in out  # backend_name() from the factory-built backend


def test_check_loads_lab_lazily_when_preamble_skipped(capsys):
    """The lab_free group means check must pull the lab in itself."""
    from unittest.mock import patch

    identity = ResolvedIdentity(username="alice", source="$USER")
    state = ReservationGate(backend=_FakeBackend(), identity=identity, skip_check=False)
    ctx = _make_ctx({})

    def _fake_ensure(c):
        c.meta["otto_reservation"] = state

    lab = Lab(name="test_lab", resources={"r1"})
    install_scoped_context(lab, [])
    with patch("otto.cli.invoke.ensure_lab_context", side_effect=_fake_ensure) as ensure:
        check(ctx)

    ensure.assert_called_once()
    assert "OK" in capsys.readouterr().out


def test_check_without_lab_exits_with_usage_error(capsys):
    """No --lab → check reports the missing option through the shared loud path."""
    from unittest.mock import patch

    from otto.session import LabBuildError

    ctx = _make_ctx({})
    err = LabBuildError("x", field="labs", kind="no_labs")

    with (
        patch("otto.cli.invoke.ensure_lab_context", side_effect=err),
        pytest.raises(typer.Exit) as exc,
    ):
        check(ctx)
    assert exc.value.exit_code == 2
    assert capsys.readouterr().err == (
        "Error: no lab selected: give one with -l/--lab, OTTO_LAB, "
        "or as the command's LAB argument. See otto lab list.\n"
    )


def test_check_builds_backend_on_demand(capsys):
    identity = ResolvedIdentity(username="alice", source="--holder")
    res = ReservationGate(
        backend=None,
        identity=identity,
        skip_check=True,
        backend_factory=_FakeBackend,
    )
    ctx = _make_ctx({"otto_reservation": res})

    lab = Lab(name="test_lab", resources={"r1"})
    install_scoped_context(lab, [])
    check(ctx)  # _FakeBackend reserves {"r1"} for everyone → passes

    assert "OK" in capsys.readouterr().out


# ── The expiry warning, and why -R does not silence it here ──────────────────
#  The gate and the out-of-fleet named-host check both return early under
#  ``-R``, so neither warns. This command does not: its group is registered
#  ``lab_free=True, gate=False`` and it builds its backend through
#  ``backend_factory`` even under ``-R``. That asymmetry is the design. ``-R``
#  means "do not block me", and the one command whose entire job is reporting
#  reservation status should still say the booking is lapsing.


class _ExpiringBackend(ReservationBackendBase):
    """Holds ``r1``, ending ``minutes`` from now.

    Built fresh per test rather than shared: ``reservations`` is a
    ``cached_property``, so one instance reused across two expectations would
    keep answering with the rows of the first.
    """

    def __init__(self, minutes: float) -> None:
        super().__init__(username="alice")
        from datetime import datetime, timedelta, timezone

        self._end = datetime.now(timezone.utc) + timedelta(minutes=minutes)

    def backend_name(self) -> str:
        return "fake"

    def fetch_reservations(self, username, *, start=None, end=None):
        return [Reservation(user=username, resource="r1", end=self._end)]

    def holders(self, resource: str) -> "list[Reservation]":
        return [Reservation(user="alice", resource=resource)]


def test_check_warns_when_a_required_reservation_is_expiring(capsys, caplog):
    import logging

    identity = ResolvedIdentity(username="alice", source="$USER")
    res = ReservationGate(backend=_ExpiringBackend(1), identity=identity, skip_check=False)
    ctx = _make_ctx({"otto_reservation": res})

    install_scoped_context(Lab(name="test_lab", resources={"r1"}), [])
    with caplog.at_level(logging.WARNING, logger="otto"):
        check(ctx)

    assert "OK" in capsys.readouterr().out
    assert "r1" in caplog.text
    assert "expires" in caplog.text.lower()


def test_check_is_silent_for_a_reservation_outside_the_window(capsys, caplog):
    """The negative half of the pair, so the warning is not simply unconditional."""
    import logging

    identity = ResolvedIdentity(username="alice", source="$USER")
    res = ReservationGate(backend=_ExpiringBackend(600), identity=identity, skip_check=False)
    ctx = _make_ctx({"otto_reservation": res})

    install_scoped_context(Lab(name="test_lab", resources={"r1"}), [])
    with caplog.at_level(logging.WARNING, logger="otto"):
        check(ctx)

    assert "expires" not in caplog.text.lower()


def test_check_still_warns_under_skip_reservation_check(capsys, caplog):
    """``-R`` does NOT silence this command. Consequence to preserve, not to fix.

    Mutation: gate the call on ``not res.skip_check`` and this goes red — and
    the user who typed ``-R`` precisely because they know the booking is tight
    is the one told nothing.
    """
    import logging

    identity = ResolvedIdentity(username="alice", source="--holder")
    res = ReservationGate(
        backend=None,
        identity=identity,
        skip_check=True,
        backend_factory=lambda: _ExpiringBackend(1),
    )
    ctx = _make_ctx({"otto_reservation": res})

    install_scoped_context(Lab(name="test_lab", resources={"r1"}), [])
    with caplog.at_level(logging.WARNING, logger="otto"):
        check(ctx)

    assert "OK" in capsys.readouterr().out
    assert "r1" in caplog.text
    assert "expires" in caplog.text.lower()


def test_check_does_not_warn_when_the_lab_requires_nothing(capsys, caplog):
    """The empty-requirement short-circuit sits above the warning.

    The backend raises on any fetch: reaching it at all would fail a run that
    needs no reservation whenever the scheduler is down, which is the whole
    property this ordering protects.
    """
    import logging

    class _UnreachableBackend(ReservationBackendBase):
        def backend_name(self):
            return "fake"

        def fetch_reservations(self, username, *, start=None, end=None):
            raise ReservationBackendError("scheduler is down")

    identity = ResolvedIdentity(username="alice", source="$USER")
    res = ReservationGate(
        backend=_UnreachableBackend(username="alice"), identity=identity, skip_check=False
    )
    ctx = _make_ctx({"otto_reservation": res})

    install_scoped_context(Lab(name="empty_lab"), [])
    with caplog.at_level(logging.WARNING, logger="otto"):
        check(ctx)

    assert "requires no reservation" in capsys.readouterr().out
    assert "expires" not in caplog.text.lower()


def test_check_does_not_warn_under_the_null_backend(capsys, caplog):
    """``n/a`` in the held column and nothing in the log: there is nothing to lapse.

    Mutation: drop the ``if not null:`` guard from the warning in
    ``otto.cli.reservation.check`` and the fetch below raises. A plain
    ``NullReservationBackend`` could not show that — it answers ``[]``, so an
    unguarded call would stay silently green.
    """
    import logging

    class _ExplodingNullBackend(NullReservationBackend):
        """Null-shaped to ``is_null_backend``'s ``isinstance``, fatal to query."""

        def fetch_reservations(self, username, *, start=None, end=None):
            raise AssertionError(
                "the null backend was queried; the is_null_backend guard is missing"
            )

    identity = ResolvedIdentity(username="alice", source="$USER")
    # username="alice": unset, the base class's missing-username guard would
    # fire first and the exploding fetch below would never run.
    res = ReservationGate(
        backend=_ExplodingNullBackend(username="alice"), identity=identity, skip_check=False
    )
    ctx = _make_ctx({"otto_reservation": res})

    install_scoped_context(Lab(name="test_lab", resources={"r1"}), [])
    with caplog.at_level(logging.WARNING, logger="otto"):
        check(ctx)

    assert "expires" not in caplog.text.lower()


# ── release ────────────────────────────────────────────────────────────────────


def _json_gate(tmp_path, entries: list[dict]) -> ReservationGate:
    """A gate as alice over a json reservation file holding *entries*."""
    import json

    from otto.reservations.json_backend import _JsonReservationBackend

    path = tmp_path / "reservations.json"
    path.write_text(json.dumps({"version": 1, "reservations": entries}))
    return ReservationGate(
        backend=_JsonReservationBackend(path=path, username="alice"),
        identity=ResolvedIdentity(username="alice", source="$USER"),
    )


_HOLDINGS = [
    {"user": "alice", "resources": ["r1", "r5"]},
    {"user": "bob", "resources": ["r2"]},
]


def _held(gate: ReservationGate, user: str) -> set[str]:
    assert gate.backend is not None
    return {r.resource for r in gate.backend.fetch_reservations(user)}


def test_release_all_frees_every_booking_and_reports_each(capsys, tmp_path):
    gate = _json_gate(tmp_path, _HOLDINGS)
    release(_make_ctx({"otto_reservation": gate}), release_all=True, resource=None)

    out = capsys.readouterr().out
    assert "released r1 (held by alice)" in out
    assert "released r5 (held by alice)" in out
    assert "Released 2 reservation(s) for alice." in out
    assert _held(gate, "alice") == set()
    assert _held(gate, "bob") == {"r2"}


def test_release_resource_frees_only_that_one_and_names_what_was_not_held(capsys, tmp_path):
    gate = _json_gate(tmp_path, _HOLDINGS)
    release(_make_ctx({"otto_reservation": gate}), release_all=False, resource=["r5", "r2"])

    out = capsys.readouterr().out
    assert "released r5 (held by alice)" in out
    # r2 is bob's: alice cannot release it, and is told she did not hold it.
    assert "not held by alice: r2" in out
    assert _held(gate, "alice") == {"r1"}
    assert _held(gate, "bob") == {"r2"}


def test_release_lab_form_frees_what_the_selected_lab_requires(capsys, tmp_path):
    gate = _json_gate(tmp_path, _HOLDINGS)
    install_scoped_context(Lab(name="test_lab", resources={"r1", "r2"}), [])
    ctx = _make_ctx({"otto_reservation": gate, "_otto_root_options": _root_options(["test_lab"])})

    release(ctx, release_all=False, resource=None)

    out = capsys.readouterr().out
    assert "released r1 (held by alice)" in out
    assert "not held by alice: r2" in out
    assert _held(gate, "alice") == {"r5"}


def test_release_with_nothing_named_and_no_lab_refuses(capsys, tmp_path):
    gate = _json_gate(tmp_path, _HOLDINGS)
    with pytest.raises(typer.Exit) as exc:
        release(_make_ctx({"otto_reservation": gate}), release_all=False, resource=None)
    assert exc.value.exit_code == 1
    assert "--all" in capsys.readouterr().out
    assert _held(gate, "alice") == {"r1", "r5"}


def test_release_all_and_resource_together_refuses(capsys, tmp_path):
    gate = _json_gate(tmp_path, _HOLDINGS)
    with pytest.raises(typer.Exit) as exc:
        release(_make_ctx({"otto_reservation": gate}), release_all=True, resource=["r1"])
    assert exc.value.exit_code == 1
    assert _held(gate, "alice") == {"r1", "r5"}


def test_release_on_a_read_only_backend_says_so_plainly(capsys):
    gate = ReservationGate(
        backend=_FakeBackend(), identity=ResolvedIdentity(username="alice", source="$USER")
    )
    with pytest.raises(typer.Exit) as exc:
        release(_make_ctx({"otto_reservation": gate}), release_all=True, resource=None)
    assert exc.value.exit_code == 1
    err = " ".join(capsys.readouterr().out.split())
    assert "'fake' reservation backend cannot release" in err
    assert "SupportsRelease" in err


def test_release_on_the_none_backend_releases_nothing(capsys):
    gate = ReservationGate(
        backend=NullReservationBackend(username="alice"),
        identity=ResolvedIdentity(username="alice", source="$USER"),
    )
    release(_make_ctx({"otto_reservation": gate}), release_all=True, resource=None)
    assert "Nothing released" in capsys.readouterr().out


def test_release_on_an_unreadable_file_is_a_backend_failure(capsys, tmp_path):
    from otto.reservations.json_backend import _JsonReservationBackend

    gate = ReservationGate(
        backend=_JsonReservationBackend(path=tmp_path / "missing.json", username="alice"),
        identity=ResolvedIdentity(username="alice", source="$USER"),
    )
    with pytest.raises(typer.Exit) as exc:
        release(_make_ctx({"otto_reservation": gate}), release_all=True, resource=None)
    assert exc.value.exit_code == 1
    assert "Failed to read reservation file" in " ".join(capsys.readouterr().out.split())
