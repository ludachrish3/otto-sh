"""The file model checks every operation as a POSIX kernel would."""

import pytest

from ._files import ROOT, DeniedError, Files, UnmodelledError, Who

ALICE = Who(1000, 1000)
BOB = Who(1001, 1001)


def _files() -> Files:
    files = Files()
    files.add("/srv", "d", 0, 0, 0o755)
    files.add("/srv/in", "d", BOB.uid, BOB.gid, 0o700)
    files.add("/srv/pub", "d", 0, 0, 0o1777)
    files.add("/srv/pub/note", "f", BOB.uid, BOB.gid, 0o640, b"bob's\n")
    return files


def test_a_write_into_a_directory_the_user_may_not_write_is_denied():
    files = _files()
    before = files.stat(ROOT, "/srv/in")
    with pytest.raises(DeniedError):
        files.write(ALICE, "/srv/in/x", b"data", creat=True)
    assert "/srv/in/x" not in files.nodes
    assert files.stat(ROOT, "/srv/in") == before
    assert (before.uid, before.mode) == (BOB.uid, 0o700)


def test_a_write_onto_a_file_keeps_its_owner_and_mode():
    files = _files()
    files.chmod(BOB, "/srv/pub/note", 0o666)
    files.write(ALICE, "/srv/pub/note", b"alice's\n", creat=False)  # protected_regular: O_CREAT
    node = files.stat(ROOT, "/srv/pub/note")
    assert (node.data, node.uid, node.gid, node.mode) == (b"alice's\n", BOB.uid, BOB.gid, 0o666)


def test_a_rename_replaces_the_destination_and_takes_the_source_owner():
    files = _files()
    files.write(ALICE, "/srv/pub/mine", b"alice's\n", creat=True)
    files.add("/srv/dest", "d", ALICE.uid, ALICE.gid, 0o755)
    files.add("/srv/dest/note", "f", BOB.uid, BOB.gid, 0o600, b"old\n")
    files.rename(ALICE, "/srv/pub/mine", "/srv/dest/note")
    node = files.stat(ROOT, "/srv/dest/note")
    assert (node.data, node.uid) == (b"alice's\n", ALICE.uid)
    assert "/srv/pub/mine" not in files.nodes


def test_root_is_denied_nothing():
    files = _files()
    files.write(ROOT, "/srv/in/x", b"root's", creat=True)
    assert files.read(ROOT, "/srv/in/x") == b"root's"
    files.chown(ROOT, "/srv/in/x", BOB.uid, BOB.gid)
    files.chmod(ROOT, "/srv/in/x", 0o600)
    files.rename(ROOT, "/srv/in/x", "/srv/pub/x")
    files.unlink(ROOT, "/srv/pub/note")
    assert files.stat(ROOT, "/srv/pub/x").uid == BOB.uid
    with pytest.raises(DeniedError):
        files.read(ALICE, "/srv/pub/x")


@pytest.mark.parametrize("path", ["/srv/link", "/srv/dirlink/x"])
def test_following_a_symbolic_link_is_unmodelled_never_a_refusal(path):
    """A link to a file anyone may write is followed by a real host; the model does not
    follow links, so every operation through one is a fault, not a denial."""
    files = _files()
    files.add("/srv/link", "l", BOB.uid, BOB.gid, 0o777)
    files.add("/srv/dirlink", "l", BOB.uid, BOB.gid, 0o777)
    with pytest.raises(UnmodelledError):
        files.write(BOB, path, b"x", creat=True)
    with pytest.raises(UnmodelledError):
        files.read(BOB, path)
