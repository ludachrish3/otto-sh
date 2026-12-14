"""The kmodcov inputs check: served files against the committed pins, by sha256."""

import hashlib
import json
from pathlib import Path

from scripts.verify_kmodcov_inputs import main


def _setup(tmp_path: Path, served: "dict[str, bytes]", pinned: "dict[str, bytes]") -> "list[str]":
    pins = tmp_path / "pins.json"
    pins.write_text(
        json.dumps({"inputs": {n: hashlib.sha256(b).hexdigest() for n, b in pinned.items()}})
    )
    (tmp_path / "served").mkdir()
    for name, body in served.items():
        (tmp_path / "served" / name).write_bytes(body)
    return [str(pins), str(tmp_path / "served"), str(tmp_path / "dest")]


def test_matching_files_are_copied_under_their_pinned_names(tmp_path):
    argv = _setup(tmp_path, {"g..-6.apk": b"a", "b": b"b"}, {"g++-6.apk": b"a", "b": b"b"})
    assert main(argv) == 0
    assert (tmp_path / "dest" / "g++-6.apk").read_bytes() == b"a"
    assert (tmp_path / "dest" / "b").read_bytes() == b"b"


def test_missing_extra_and_changed_files_are_refused(tmp_path, capsys):
    argv = _setup(tmp_path, {"a": b"changed", "x": b"x"}, {"a": b"a", "b": b"b"})
    assert main(argv) == 1
    err = capsys.readouterr().err
    assert "missing: a" in err
    assert "missing: b" in err
    assert "extra: a" in err
    assert "extra: x" in err
    assert not (tmp_path / "dest").exists()


def test_the_same_bytes_served_twice_are_refused(tmp_path, capsys):
    argv = _setup(tmp_path, {"a": b"a", "copy": b"a"}, {"a": b"a"})
    assert main(argv) == 1
    assert "same bytes served more than once: a, copy" in capsys.readouterr().err
    assert not (tmp_path / "dest").exists()
