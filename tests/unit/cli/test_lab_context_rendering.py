"""The lab-context refusals render exactly as they did before the library owned them."""

import pytest
import typer

from otto.cli.invoke import report_lab_context_error
from otto.session import LabBuildError


def test_no_labs_is_the_plain_missing_option_line(capsys):
    with pytest.raises(typer.Exit) as exc:
        report_lab_context_error(LabBuildError("x", field="labs", kind="no_labs"))
    assert exc.value.exit_code == 2
    assert capsys.readouterr().err == (
        "Error: no lab selected: give one with -l/--lab, OTTO_LAB, "
        "or as the command's LAB argument. See otto lab list.\n"
    )


@pytest.mark.parametrize(
    ("kind", "label"),
    [("sources", "Host source unavailable:"), ("inventory", "Inventory unavailable:")],
)
def test_a_build_failure_is_the_bold_red_frame_with_the_detail_escaped(capsys, kind, label):
    with pytest.raises(typer.Exit) as exc:
        report_lab_context_error(
            LabBuildError("x", field=None, kind=kind, detail="bad [inventory] x")
        )
    assert exc.value.exit_code == 1
    assert f"{label} bad [inventory] x" in capsys.readouterr().out


def test_an_unknown_lab_reaches_the_boundary_frame_unchanged():
    err = LabBuildError("Lab 'nope' not found", field="labs", kind="unknown_lab", detail="d")
    with pytest.raises(LabBuildError) as exc:
        report_lab_context_error(err)
    assert exc.value is err


def test_a_reservation_backend_failure_keeps_its_hint(capsys):
    from otto.reservations import ReservationBackendError

    with pytest.raises(typer.Exit) as exc:
        report_lab_context_error(ReservationBackendError("down"))
    out = capsys.readouterr().out
    assert exc.value.exit_code == 1
    assert "Reservation backend unavailable: down" in out
    assert "--skip-reservation-check" in out
    assert "-R" in out


def test_both_entry_points_frame_one_backend_failure_with_one_sentence(capsys):
    """#850: `otto reservation` and every lab command print the same sentence for
    the same failure; only the lab commands add the -R hint."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from otto.cli import reservation
    from otto.reservations import ReservationBackendError

    err = ReservationBackendError("backend down")

    with pytest.raises(typer.Exit) as lab_exit:
        report_lab_context_error(err)
    lab_command = capsys.readouterr().out
    assert lab_exit.value.exit_code == 1

    opts = SimpleNamespace(holder=None, skip_reservation_check=False)
    with (
        patch("otto.cli.invoke.maybe_root_options", return_value=opts),
        patch("otto.declared.get_projects", return_value=[]),
        patch.object(reservation, "build_reservation_gate", side_effect=err),
        pytest.raises(typer.Exit) as exc,
    ):
        reservation._reservation_gate(SimpleNamespace(meta={}))  # ty: ignore[invalid-argument-type]
    reservation_command = capsys.readouterr().out

    assert exc.value.exit_code == 1
    sentence = "Reservation backend unavailable: backend down\n"
    assert reservation_command == sentence
    assert lab_command.startswith(sentence)
    assert "-R" in lab_command
    assert "-R" not in reservation_command


def test_the_context_manager_renders_a_refusal_raised_inside(capsys):
    from otto.cli.invoke import lab_context_refusals

    with pytest.raises(typer.Exit) as exc, lab_context_refusals():
        raise LabBuildError("x", field="labs", kind="no_labs")
    assert exc.value.exit_code == 2
    assert "no lab selected" in capsys.readouterr().err


def test_the_context_manager_lets_anything_else_through():
    from otto.cli.invoke import lab_context_refusals

    with pytest.raises(KeyError), lab_context_refusals():
        raise KeyError("not a lab-context refusal")
