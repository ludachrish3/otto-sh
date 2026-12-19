"""``otto.atomic_file.write_then_rename`` mirrors ``otto.utils.atomic_write_bytes``: the pin.

The completion leaves may not import ``otto.utils``, so they keep a mirror of
its write-then-rename. Each case drives both writers through the same inputs
and asserts the same outcome: the bytes on disk, the file's mode, a reader that
only ever sees the old content or the new (the temporary sits beside the file
and is renamed over it), and no temporary left behind when the write fails.
"""

import os
import stat
from pathlib import Path

import pytest

from otto.atomic_file import write_then_rename
from otto.utils import atomic_write_bytes

WRITERS = {
    "mirror": lambda path, data, pending=None: write_then_rename(str(path), data, pending=pending),
    "utils": lambda path, data, pending=None: atomic_write_bytes(Path(path), data, pending=pending),
}


def _write_each(tmp_path, data, *, existing=None, pending=False):
    """Write *data* with both writers into twin directories: per writer, what each left."""
    outcome = {}
    for name, write in WRITERS.items():
        directory = tmp_path / name
        directory.mkdir()
        target = directory / "record.json"
        if existing is not None:
            target.write_bytes(existing)
        names: set[str] = set()
        write(target, data, names if pending else None)
        outcome[name] = (
            target.read_bytes(),
            stat.S_IMODE(target.stat().st_mode),
            sorted(p.name for p in directory.iterdir()),
            names,
        )
    return outcome


@pytest.mark.parametrize(
    ("data", "existing"),
    [
        pytest.param(b'{"a": 1}', None, id="new-file"),
        pytest.param(b'{"a": 2}', b'{"a": 1, "old": true}', id="replace-longer"),
        pytest.param(b"", b"old", id="empty"),
        pytest.param(os.urandom(256 * 1024), b"old", id="large"),
    ],
)
def test_both_writers_leave_the_same_bytes_and_mode(tmp_path, data, existing):
    outcome = _write_each(tmp_path, data, existing=existing, pending=True)

    assert outcome["mirror"] == outcome["utils"]
    written, mode, entries, pending = outcome["mirror"]
    assert written == data
    assert mode == 0o600
    assert entries == ["record.json"]  # no temporary left
    assert pending == set()  # the temporary's name was forgotten once it was moved


@pytest.mark.parametrize("writer", sorted(WRITERS))
def test_a_reader_only_ever_sees_the_old_or_the_new_content(tmp_path, monkeypatch, writer):
    """Writes land one byte at a time; between them the target holds the old content.

    The bytes go to a temporary beside the target, in its own directory, which
    is then renamed over it: the temporary is the directory's only other entry
    while the write runs, and it is gone after.
    """
    target = tmp_path / "record.json"
    target.write_bytes(b"old")
    seen: list[bytes] = []
    beside: list[list[str]] = []
    real_write = os.write

    def one_byte(fd, view):
        seen.append(target.read_bytes())
        beside.append(sorted(p.name for p in tmp_path.iterdir() if p.name != "record.json"))
        return real_write(fd, bytes(view[:1]))

    monkeypatch.setattr(os, "write", one_byte)

    WRITERS[writer](target, b"new content")

    assert target.read_bytes() == b"new content"
    assert len(seen) == len(b"new content")
    assert set(seen) == {b"old"}
    [temporaries] = {tuple(names) for names in beside}  # one temporary throughout
    [temporary] = temporaries
    assert temporary.startswith(".record.json.")
    assert temporary.endswith(".tmp")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["record.json"]


@pytest.mark.parametrize("writer", sorted(WRITERS))
def test_a_failed_write_removes_the_temporary_and_keeps_the_old_file(tmp_path, monkeypatch, writer):
    target = tmp_path / "record.json"
    target.write_bytes(b"old")

    def fail(_fd):
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", fail)
    pending: set[str] = set()
    with pytest.raises(OSError, match="disk full"):
        WRITERS[writer](target, b"new", pending)

    assert target.read_bytes() == b"old"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["record.json"]
    assert pending == set()
