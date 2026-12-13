"""One detection reads each artifact file once, however many hosts carry it (#2008).

Two halves. The cost: ``detect`` over N hosts that share a product reads the
product's bytes once, not N times. The answer: a scan inside
:func:`otto.host.product.sharing_scans` returns what the scan always returned,
on every input, and a file that changes between two hosts is read again.
"""

import asyncio
import contextvars
import hashlib
import os
from pathlib import Path

import pytest

from otto.coverage.instrumentation import detect
from otto.host import product as product_mod
from otto.host.product import (
    ARCHIVE_SUFFIXES,
    INSTRUMENTATION_MARKERS,
    ShellProduct,
    scan_for_instrumentation,
)
from otto.result import Result
from otto.utils import Status

_CHUNK = 1 << 20


class _Shell(ShellProduct):
    """ShellProduct with the abstract halves stubbed so it can instantiate."""

    async def install(self, host):
        return Result(status=Status.Success)

    async def uninstall(self, host):
        return Result(status=Status.Success)

    async def is_installed(self, host):
        return True


class _Host:
    """What ``detect`` reads of a host: its id and its own product instances."""

    def __init__(self, host_id: str, *artifacts: Path) -> None:
        self.id = host_id
        self.products = [_Shell(artifact=a, name=a.name) for a in artifacts]


@pytest.fixture
def reads(monkeypatch):
    """Every path ``_scan_file`` opens, in order."""
    opened: list[Path] = []
    real = product_mod._scan_file

    def counting(path: Path) -> "bool | None":
        opened.append(path)
        return real(path)

    monkeypatch.setattr(product_mod, "_scan_file", counting)
    return opened


# ---------------------------------------------------------------------------
# The cost
# ---------------------------------------------------------------------------


def test_a_binary_on_three_hosts_is_read_once_per_detection(tmp_path, reads):
    binary = tmp_path / "app.bin"
    binary.write_bytes(b"\x7fELF" + b"plain" * 1000)
    report = detect([_Host(h, binary) for h in ("h1", "h2", "h3")])
    assert [(r.host_id, r.verdict) for r in report.rows] == [
        ("h1", False),
        ("h2", False),
        ("h3", False),
    ]
    assert reads == [binary]


def test_a_directory_on_three_hosts_has_each_member_read_once(tmp_path, reads):
    bundle = tmp_path / "objs"
    (bundle / "sub").mkdir(parents=True)
    members = [bundle / "a.o", bundle / "b.o", bundle / "sub" / "c.o"]
    for member in members:
        member.write_bytes(b"clean object")
    report = detect([_Host(h, bundle) for h in ("h1", "h2", "h3")])
    assert [r.verdict for r in report.rows] == [None, None, None]
    assert reads == members


def test_two_products_of_one_host_with_one_artifact_share_the_read(tmp_path, reads):
    binary = tmp_path / "app.bin"
    binary.write_bytes(b"x__gcov_init")
    report = detect([_Host("h1", binary, binary)])
    assert [r.verdict for r in report.rows] == [True, True]
    assert reads == [binary]


def test_nothing_is_remembered_between_two_detections(tmp_path, reads):
    binary = tmp_path / "app.bin"
    binary.write_bytes(b"plain")
    detect([_Host("h1", binary)])
    detect([_Host("h1", binary)])
    assert reads == [binary, binary]
    assert product_mod._shared_scans.get() is None


def test_a_scan_outside_a_detection_always_reads(tmp_path, reads):
    binary = tmp_path / "app.bin"
    binary.write_bytes(b"plain")
    assert scan_for_instrumentation(binary) is False
    assert scan_for_instrumentation(binary) is False
    assert reads == [binary, binary]


def test_a_nested_sharing_joins_the_outer_one(tmp_path, reads):
    binary = tmp_path / "app.bin"
    binary.write_bytes(b"plain")
    with product_mod.sharing_scans():
        scan_for_instrumentation(binary)
        with product_mod.sharing_scans():
            scan_for_instrumentation(binary)
        scan_for_instrumentation(binary)  # the inner exit did not end the sharing
    assert reads == [binary]


# ---------------------------------------------------------------------------
# The block's end: a task born inside it does not keep it
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_task_born_inside_a_sharing_reads_again_once_the_block_ends(tmp_path, reads):
    # A task copies the context it is created in, so it holds the block's
    # answers after the block has ended; they must serve no scan there.
    binary = tmp_path / "app.bin"
    binary.write_bytes(b"plain")
    ended = asyncio.Event()

    async def late_scans() -> "list[bool | None]":
        await ended.wait()
        return [scan_for_instrumentation(binary), scan_for_instrumentation(binary)]

    with product_mod.sharing_scans():
        assert scan_for_instrumentation(binary) is False
        task = asyncio.create_task(late_scans())
    ended.set()
    assert await task == [False, False]
    assert reads == [binary, binary, binary]


@pytest.mark.asyncio
async def test_a_sharing_opened_in_a_task_that_outlived_its_block_is_a_fresh_one(tmp_path, reads):
    # A nested block normally joins the outer one; under an ended block it
    # opens its own, which shares inside and ends with it.
    binary = tmp_path / "app.bin"
    binary.write_bytes(b"plain")
    ended = asyncio.Event()

    async def late_block() -> None:
        await ended.wait()
        with product_mod.sharing_scans():
            scan_for_instrumentation(binary)
            scan_for_instrumentation(binary)
        scan_for_instrumentation(binary)

    with product_mod.sharing_scans():
        scan_for_instrumentation(binary)
        task = asyncio.create_task(late_block())
    ended.set()
    await task
    assert reads == [binary, binary, binary]


def test_a_sharing_left_from_another_context_ends_without_raising(tmp_path, reads):
    # A block held across a yield (an async generator, a fixture) may be left
    # in a context other than the one it was entered in.
    binary = tmp_path / "app.bin"
    binary.write_bytes(b"plain")
    block = product_mod.sharing_scans()
    entered = contextvars.copy_context()
    entered.run(block.__enter__)
    entered.run(scan_for_instrumentation, binary)
    contextvars.copy_context().run(block.__exit__, None, None, None)
    entered.run(scan_for_instrumentation, binary)  # the ended block serves nothing
    assert reads == [binary, binary]


# ---------------------------------------------------------------------------
# The answer
# ---------------------------------------------------------------------------


def _reference_scan_file(path: Path) -> "bool | None":
    """The scan as it was before any sharing: every byte, three markers, 1 MiB chunks."""
    overlap = max(len(m) for m in INSTRUMENTATION_MARKERS) - 1
    tail = b""
    try:
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(_CHUNK)
                if not chunk:
                    return False
                window = tail + chunk
                if any(marker in window for marker in INSTRUMENTATION_MARKERS):
                    return True
                tail = window[-overlap:]
    except OSError:
        return None


def _reference_scan(path: Path) -> "bool | None":
    if path.is_file():
        if path.name.lower().endswith(ARCHIVE_SUFFIXES):
            return None
        return _reference_scan_file(path)
    if path.is_dir():
        for candidate in sorted(path.rglob("*")):
            if candidate.is_file() and _reference_scan_file(candidate) is True:
                return True
        return None
    return None


def _garbage(seed: int, size: int) -> bytes:
    return hashlib.shake_256(bytes([seed])).digest(size)


def _file(content: bytes, name: str = "bin"):
    def build(root: Path) -> Path:
        path = root / name
        path.write_bytes(content)
        return path

    return build


def _tree(files: "dict[str, bytes]", *, links: "dict[str, str] | None" = None):
    def build(root: Path) -> Path:
        bundle = root / "bundle"
        bundle.mkdir()
        for rel, content in files.items():
            member = bundle / rel
            member.parent.mkdir(parents=True, exist_ok=True)
            member.write_bytes(content)
        for rel, target in (links or {}).items():
            (bundle / rel).symlink_to(target)
        return bundle

    return build


_MARKER = INSTRUMENTATION_MARKERS[0]
_LONGEST = max(INSTRUMENTATION_MARKERS, key=len)

_INPUTS = {
    "missing path": (lambda root: root / "absent", None),
    "empty file": (_file(b""), False),
    "one byte": (_file(b"\0"), False),
    "marker is the whole file": (_file(_MARKER), True),
    "marker at the very start": (_file(_MARKER + b"\0" * 4096), True),
    "marker at the very end": (_file(b"\0" * 4096 + _MARKER), True),
    "marker at the end of a full chunk": (_file(b"\0" * (_CHUNK - len(_MARKER)) + _MARKER), True),
    "marker starting the second chunk": (_file(b"\0" * _CHUNK + _MARKER), True),
    "marker ending past two chunks": (_file(b"\0" * (2 * _CHUNK + 7) + _LONGEST), True),
    "longest marker split one byte in": (_file(b"\0" * (_CHUNK - 1) + _LONGEST + b"\0"), True),
    "longest marker split one byte from its end": (
        _file(b"\0" * (_CHUNK - len(_LONGEST) + 1) + _LONGEST),
        True,
    ),
    "marker cut short by the end of the file": (_file(b"\0" * 4096 + _MARKER[:-1]), False),
    "marker cut short at a chunk boundary": (
        _file(b"\0" * (_CHUNK - 2) + _MARKER[:-1] + b"\0" + _MARKER[-1:]),
        False,
    ),
    "binary garbage": (_file(_garbage(1, 3 * _CHUNK + 17)), False),
    "binary garbage with a marker inside": (
        _file(_garbage(2, _CHUNK + 5) + b"__gcov_" + _garbage(3, 999)),
        True,
    ),
    "archive name with a marker": (_file(b"\0.gcda\0", name="app.tar.gz"), None),
    "empty directory": (_tree({}), None),
    "clean directory": (_tree({"a": b"clean", "sub/b": b"", "sub/deep/c": b"\0" * 10}), None),
    "directory with one hit, last in order": (
        _tree({"a": b"clean", "m": b"", "z/z": b"x__llvm_gcov_init"}),
        True,
    ),
    "directory whose only hit is in an archive-named member": (
        _tree({"a": b"clean", "lib.tar": b"\0.gcda\0"}),
        True,
    ),
    "directory reaching a hit through a symlink": (
        _tree({"real/obj": b"x.gcda"}, links={"alias": "real/obj"}),
        True,
    ),
    "directory with a dangling symlink": (_tree({"a": b"clean"}, links={"gone": "nowhere"}), None),
}


@pytest.mark.parametrize("name", list(_INPUTS))
def test_a_shared_scan_answers_what_the_scan_always_answered(tmp_path, name):
    build, expected = _INPUTS[name]
    path = build(tmp_path)
    reference = _reference_scan(path)
    assert reference is expected  # the input is the case its name says
    assert scan_for_instrumentation(path) is reference
    with product_mod.sharing_scans():
        assert scan_for_instrumentation(path) is reference  # the read
        assert scan_for_instrumentation(path) is reference  # the shared answer


@pytest.mark.parametrize("name", list(_INPUTS))
def test_detection_rows_match_the_reference_on_every_host(tmp_path, name):
    build, _expected = _INPUTS[name]
    path = build(tmp_path)
    report = detect([_Host(h, path) for h in ("h1", "h2", "h3")])
    assert [r.verdict for r in report.rows] == [_reference_scan(path)] * 3


def test_a_file_that_grows_a_marker_between_two_hosts_is_read_again(tmp_path):
    binary = tmp_path / "app.bin"
    binary.write_bytes(b"plain")
    with product_mod.sharing_scans():
        assert scan_for_instrumentation(binary) is False
        binary.write_bytes(b"plain" + _MARKER)
        assert scan_for_instrumentation(binary) is True


def test_a_file_truncated_before_its_marker_between_two_hosts_is_read_again(tmp_path):
    binary = tmp_path / "app.bin"
    binary.write_bytes(b"\0" * 100 + _MARKER)
    with product_mod.sharing_scans():
        assert scan_for_instrumentation(binary) is True
        with binary.open("r+b") as fh:
            fh.truncate(100)
        assert scan_for_instrumentation(binary) is False


def test_a_same_size_rewrite_with_another_mtime_is_read_again(tmp_path):
    binary = tmp_path / "app.bin"
    binary.write_bytes(b"\0" * len(_MARKER))
    with product_mod.sharing_scans():
        assert scan_for_instrumentation(binary) is False
        before = binary.stat()
        binary.write_bytes(_MARKER)
        os.utime(binary, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
        assert scan_for_instrumentation(binary) is True


def test_a_replaced_file_is_read_again(tmp_path):
    binary = tmp_path / "app.bin"
    binary.write_bytes(b"\0" * len(_MARKER))
    with product_mod.sharing_scans():
        assert scan_for_instrumentation(binary) is False
        before = binary.stat()
        fresh = tmp_path / "app.bin.new"  # a second inode while the first still exists
        fresh.write_bytes(_MARKER)
        os.utime(fresh, ns=(before.st_atime_ns, before.st_mtime_ns))
        fresh.replace(binary)
        assert scan_for_instrumentation(binary) is True


def test_a_change_the_stat_does_not_show_is_answered_from_the_first_read(tmp_path, monkeypatch):
    # The stated limit of the key. A change stat does not report -- bytes
    # written through a shared mmap after the page's first write fault, or a
    # same-size rewrite (or a recreate reusing the inode) within one tick of
    # the timestamp clock -- leaves device, inode, size, mtime and ctime
    # equal. Simulated exactly by holding the stat still: a real rewrite would
    # show or hide its ctime by the kernel's timestamp granularity, a test
    # that passed or failed by the machine. Inside a block the file answers
    # as at its first read; the next walk reads it afresh.
    binary = tmp_path / "app.bin"
    binary.write_bytes(b"\0" * len(_MARKER))
    frozen = binary.stat()
    real = product_mod._regular_file_state
    monkeypatch.setattr(
        product_mod,
        "_regular_file_state",
        lambda path: frozen if path == binary else real(path),
    )
    with product_mod.sharing_scans():
        assert scan_for_instrumentation(binary) is False
        binary.write_bytes(_MARKER)
        assert scan_for_instrumentation(binary) is False  # the first read's answer
    assert scan_for_instrumentation(binary) is True  # the next walk reads it


def test_an_unreadable_answer_is_never_shared(tmp_path, monkeypatch):
    binary = tmp_path / "app.bin"
    binary.write_bytes(b"plain")
    answers: "list[bool | None]" = [None, False]
    monkeypatch.setattr(product_mod, "_scan_file", lambda _path: answers.pop(0))
    with product_mod.sharing_scans():
        assert scan_for_instrumentation(binary) is None  # a read that failed
        assert scan_for_instrumentation(binary) is False  # is tried again, as before
    assert answers == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses file permissions")
def test_an_unreadable_file_stays_unknown_inside_a_sharing(tmp_path):
    locked = tmp_path / "locked"
    locked.write_bytes(b"x__gcov_init")
    locked.chmod(0o000)
    try:
        with product_mod.sharing_scans():
            assert scan_for_instrumentation(locked) is None
            assert scan_for_instrumentation(locked) is None
    finally:
        locked.chmod(0o644)  # tmp_path cleanup needs read/write back
