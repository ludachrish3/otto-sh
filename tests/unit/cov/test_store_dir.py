"""Manual capture store: naming, round-trip, listing."""

import re
from pathlib import Path

import pytest

from otto.coverage.capture.model import Capture, CaptureFileCov
from otto.coverage.capture.store_dir import (
    load_manual_captures,
    manual_store_dir,
    write_manual_capture,
)


def _capture(ticket: str = "PROJ-123") -> Capture:
    return Capture(
        tier="manual",
        base_commit="0" * 40,
        captured_at="2026-07-02T18:40:00Z",
        tester={"name": "chris", "email": "c@x"},
        ticket=ticket,
        labs=["lab1"],
        board="Board One",
        product="app",
        files={"f.c": CaptureFileCov(lines={1: 1})},
    )


def test_write_and_load(tmp_path: Path) -> None:
    p = write_manual_capture(_capture(), tmp_path)
    assert p.parent == manual_store_dir(tmp_path)
    assert re.fullmatch(r"20260702T184000Z-proj-123-board-one-app-[0-9a-f]{8}\.json", p.name)
    caps = load_manual_captures(tmp_path)
    assert len(caps) == 1
    assert caps[0].ticket == "PROJ-123"


def test_missing_dir_is_empty(tmp_path: Path) -> None:
    assert load_manual_captures(tmp_path) == []


def test_malformed_names_file(tmp_path: Path) -> None:
    d = manual_store_dir(tmp_path)
    d.mkdir(parents=True)
    (d / "bad.json").write_text("{nope")
    with pytest.raises(ValueError, match=re.escape("bad.json")):
        load_manual_captures(tmp_path)


def test_two_captures_in_one_second_keep_both_files(tmp_path: Path) -> None:
    """Same ticket, board, product and second, different hits: two files, not
    one overwritten (#1687); writing one capture again lands on its own file."""
    first = _capture()
    second = first.model_copy(update={"files": {"f.c": CaptureFileCov(lines={2: 1})}})
    a = write_manual_capture(first, tmp_path)
    b = write_manual_capture(second, tmp_path)
    assert a != b
    assert write_manual_capture(first, tmp_path) == a
    lines = [c.files["f.c"].lines for c in load_manual_captures(tmp_path)]
    assert sorted(lines, key=sorted) == [{1: 1}, {2: 1}]
