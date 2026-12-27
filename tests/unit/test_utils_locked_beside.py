"""``locked_beside``: otto's one lock around a read-modify-write of a shared file.

The known-hosts store and the json reservation backend's release both take it;
these pin where the lock lives and that it excludes a second holder.
"""

import fcntl
import os

from otto.utils import locked_beside


def _held(lock_path) -> bool:
    """Whether another open file description is refused the lock right now."""
    fd = os.open(lock_path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def test_the_lock_is_held_inside_and_free_after(tmp_path):
    path = tmp_path / "data.json"
    with locked_beside(path):
        assert _held(tmp_path / "data.json.lock")
    assert not _held(tmp_path / "data.json.lock")


def test_a_symlink_locks_beside_its_target(tmp_path):
    """Every link to one file shares one lock: a writer through either path excludes the other."""
    real = tmp_path / "real" / "data.json"
    real.parent.mkdir()
    real.write_text("{}")
    link = tmp_path / "link.json"
    link.symlink_to(real)
    with locked_beside(link):
        assert _held(real.parent / "data.json.lock")
    assert not (tmp_path / "link.json.lock").exists()
