"""Source files may hold bytes that are not UTF-8, now or in any past revision (#1861).

otto guesses no encoding: every such byte passes through git output and
source reads unchanged, and the report shows it as a visible ``\\xNN`` escape.
The bytes here come from more than one encoding: Windows-1252 quotes
(0x93/0x94), a Latin-1 e-acute (0xE9), a lone continuation byte (0x80) and
0xFF, which no UTF-8 sequence holds.
"""

import json
import subprocess
from pathlib import Path

import pytest

from otto.coverage.capture import gitio
from otto.coverage.capture.model import Capture, CaptureFileCov
from otto.coverage.capture.remap import parse_u0_hunks
from otto.coverage.capture.treediff import parse_multifile_u0
from otto.coverage.exclusions.apply import apply_exclusions
from otto.coverage.passthrough import for_display, read_source_text
from otto.coverage.renderer.spa_data import emit_chunks, mangle_path
from otto.coverage.store.model import CoverageStore
from tests._fixtures.gitrepo import git_env

NOT_UTF8 = b"puts(\x93hi\x94); /* caf\xe9 \x80 \xff */\n"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        check=True,
        capture_output=True,
        env=git_env(root.parent),
    ).stdout.decode("utf-8", "surrogateescape")


@pytest.fixture
def sut(tmp_path: Path) -> Path:
    """One file whose first revision holds non-UTF-8 bytes and whose second is clean."""
    root = tmp_path / "sut"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "a.c").write_bytes(b"int x;\n" + NOT_UTF8 + b"int y;\n")
    _git(root, "add", "a.c")
    _git(root, "commit", "-qm", "with smart quotes")
    (root / "a.c").write_bytes(b'int x;\nputs("hi");\nint y;\n')
    _git(root, "commit", "-qam", "clean")
    return root


def _first_commit(root: Path) -> str:
    return _git(root, "rev-list", "--max-parents=0", "HEAD").strip()


def test_a_tree_diff_across_a_non_utf8_revision_parses(sut: Path) -> None:
    files = parse_multifile_u0(gitio.diff_tree_u0(sut, _first_commit(sut)))
    assert list(files) == ["a.c"]


def test_a_history_walk_across_a_non_utf8_revision_reads_every_commit(sut: Path) -> None:
    commits = gitio.log_walk_u0(sut, ["a.c"])
    assert [c.subject for c in commits] == ["clean", "with smart quotes"]


def test_a_current_file_with_non_utf8_bytes_diffs_against_head(sut: Path) -> None:
    (sut / "a.c").write_bytes(b"int x;\n" + NOT_UTF8 + b"int y;\n")
    hunks = parse_u0_hunks(gitio.diff_worktree_file_u0(sut, Path("a.c")))
    assert len(hunks) == 1
    assert gitio.diff_worktree_u0(sut, ["a.c"])


def test_two_files_with_non_utf8_bytes_diff_without_git(tmp_path: Path) -> None:
    a, b = tmp_path / "a.c", tmp_path / "b.c"
    a.write_bytes(NOT_UTF8)
    b.write_bytes(NOT_UTF8 + b"int z;\n")
    assert len(parse_u0_hunks(gitio.diff_no_index_u0(a, b))) == 1


def test_a_path_with_non_utf8_bytes_hashes(sut: Path) -> None:
    name = b"caf\xe9.c".decode("utf-8", "surrogateescape")
    (sut / name).write_bytes(b"int z;\n")
    assert gitio.hash_objects(sut, [sut / name]) == [gitio.hash_object(sut, sut / name)]


def test_source_text_passes_every_byte_through(tmp_path: Path) -> None:
    path = tmp_path / "a.c"
    raw = b"int x;\n" + NOT_UTF8 + "int \N{SNOWMAN};\n".encode()
    path.write_bytes(raw)
    text = read_source_text(path)
    assert text.encode("utf-8", "surrogateescape") == raw
    assert text.splitlines()[2] == "int \N{SNOWMAN};"  # valid UTF-8 reads as written


def test_source_text_ignores_the_locale(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # read_text() would decode with the locale's encoding: ASCII under C/POSIX
    monkeypatch.setattr("locale.getpreferredencoding", lambda *_a, **_k: "ascii")
    path = tmp_path / "a.c"
    path.write_bytes("\N{SNOWMAN}\n".encode())
    assert read_source_text(path) == "\N{SNOWMAN}\n"


def test_display_escapes_each_byte_that_is_not_utf8() -> None:
    text = NOT_UTF8.decode("utf-8", "surrogateescape") + "\N{SNOWMAN}"
    assert for_display(text) == "puts(\\x93hi\\x94); /* caf\\xe9 \\x80 \\xff */\n\N{SNOWMAN}"


def test_exclusion_markers_apply_in_a_file_with_non_utf8_bytes(tmp_path: Path) -> None:
    path = tmp_path / "a.c"
    path.write_bytes(b"int x;\n" + NOT_UTF8[:-1] + b" // LCOV_EXCL_LINE\nint y;\n")
    store = CoverageStore(tier_order=["unit"])
    record = store.get_or_create_file(path=path)
    for lineno in (1, 2, 3):
        record.get_or_create_line(lineno).hits.add("unit", 0)
    apply_exclusions(store, [], tmp_path)
    assert sorted(record.lines) == [1, 3]
    assert record.excluded_lines == {2}


def test_the_report_shows_non_utf8_bytes_as_escapes(tmp_path: Path) -> None:
    path = tmp_path / "a.c"
    path.write_bytes(b"int x;\n" + NOT_UTF8)
    store = CoverageStore(tier_order=["unit"])
    store.get_or_create_file(path=path).get_or_create_line(1)
    out = tmp_path / "report"
    emit_chunks(store, out, report_title="P", prefix=None, stamp="S")
    text = (out / "cov_data" / "files" / f"{mangle_path(path)}.js").read_text(encoding="utf-8")
    chunk = json.loads(text[len("window.__OTTO_COV_FILE__(") : -len(");\n")])
    assert chunk["source"] == "int x;\nputs(\\x93hi\\x94); /* caf\\xe9 \\x80 \\xff */\n"


def test_a_capture_keyed_by_a_non_utf8_path_saves_and_loads(tmp_path: Path) -> None:
    # gcov names a Latin-1 file name as written; the capture keeps its bytes
    name = b"src/caf\xe9.c".decode("utf-8", "surrogateescape")
    capture = Capture(
        tier="unit",
        product="core",
        base_commit="0" * 40,
        files={name: CaptureFileCov(lines={3: 1}, branches={3: [(0, 0, 1)]})},
    )
    path = tmp_path / "capture.json"
    capture.save(path)
    assert Capture.load(path) == capture


def test_a_tree_diff_names_non_ascii_paths_by_their_bytes(sut: Path) -> None:
    # git quotes such a path in octal ("a/caf\\303\\251.c"); each name is
    # read back as the exact bytes it holds, UTF-8 or not
    utf8 = "caf\N{LATIN SMALL LETTER E WITH ACUTE}.c"
    latin1 = b"r\xe9sum\xe9.c".decode("utf-8", "surrogateescape")
    names = (utf8, latin1, 'tab\tand"quote.c')
    for name in names:
        (sut / name).write_bytes(b"int z;\n")
    _git(sut, "add", "-A")
    _git(sut, "commit", "-qm", "names")
    base = _git(sut, "rev-parse", "HEAD").strip()
    for name in names:
        (sut / name).write_bytes(b"int z;\nint w;\n")
    _git(sut, "commit", "-qam", "edit")
    files = parse_multifile_u0(gitio.diff_tree_u0(sut, base))
    assert set(files) == {utf8, latin1, 'tab\tand"quote.c'}


def test_a_commit_subject_with_non_utf8_bytes_walks(sut: Path) -> None:
    message = sut.parent / "msg"
    message.write_bytes(b"fix \x93quotes\x94\n\nbody caf\xe9\n")
    (sut / "a.c").write_bytes(b"int x;\n")
    _git(sut, "-c", "i18n.commitEncoding=binary", "commit", "-qa", "-F", str(message))
    newest = gitio.log_walk_u0(sut, ["a.c"])[0]
    assert newest.subject.encode("utf-8", "surrogateescape") == b"fix \x93quotes\x94"
