"""gcov's output form and options per real ``--help`` text, the source path rule, and the runner."""

import asyncio
from pathlib import Path

import pytest

from otto.coverage.capture.gcov_intermediate import parse_intermediate, parse_intermediate_reports
from otto.coverage.capture.gcov_json import parse_json
from otto.coverage.capture.gcov_run import (
    GcovForm,
    ProcessOutput,
    absolute_source,
    choose_form,
    form_argv,
    run_argv,
    source_base,
)
from otto.host import process_stop
from otto.host.toolchain_discovery import gcov_help_capabilities
from otto.utils import wait_for_async
from tests._fixtures.gcov_records import FIXTURE_IDS, GCOV_FIXTURES, manifest


def _help_caps(fixture_id: str) -> frozenset[str]:
    return gcov_help_capabilities((GCOV_FIXTURES / fixture_id / "help.txt").read_text())


@pytest.mark.parametrize("fixture_id", FIXTURE_IDS)
def test_form_per_fixture(fixture_id):
    caps = _help_caps(fixture_id)
    assert choose_form(caps).value == manifest(fixture_id)["form"]
    assert form_argv(choose_form(caps), caps) == manifest(fixture_id)["options"]


def test_a_help_offering_only_b_and_i():
    caps = gcov_help_capabilities("  -b   branch probabilities\n  -i   intermediate\n")
    assert caps == frozenset({"branch-probabilities", "intermediate-format"})
    assert choose_form(caps) is GcovForm.INTERMEDIATE
    assert form_argv(GcovForm.INTERMEDIATE, caps) == ["-b", "-i"]


def test_hash_filenames_wins_over_preserve_paths():
    caps = frozenset({"branch-counts", "hash-filenames", "preserve-paths", "all-blocks"})
    assert choose_form(caps) is GcovForm.TEXT
    assert form_argv(GcovForm.TEXT, caps) == ["-c", "-x", "-a"]


@pytest.mark.parametrize(
    ("name", "base", "want"),
    [
        ("../src/a.c", "/w/build", "/w/src/a.c"),
        ("./inc/h.h", "/w/build", "/w/build/inc/h.h"),
        ("/w/build/../src/a.c", "/x", "/w/src/a.c"),
        ("/usr/include/x.h", "/w", "/usr/include/x.h"),
        ("../../../a.c", "/w", "/a.c"),
        ("a//b.c", "/w/", "/w/a/b.c"),
        ("//w/a.c", "/x", "/w/a.c"),
    ],
)
def test_absolute_source(name, base, want):
    assert absolute_source(name, base) == want


@pytest.mark.asyncio
async def test_run_argv_separates_streams_and_status(tmp_path):
    loop = asyncio.get_running_loop()
    got = await run_argv(
        ["sh", "-c", "echo out; echo err >&2; exit 3"], cwd=tmp_path, deadline=loop.time() + 30
    )
    assert got == ProcessOutput("out\n", "err\n", 3)


@pytest.mark.asyncio
async def test_run_argv_sets_lc_all_and_cwd(tmp_path):
    loop = asyncio.get_running_loop()
    got = await run_argv(["sh", "-c", "echo $LC_ALL; pwd"], cwd=tmp_path, deadline=loop.time() + 30)
    assert got.stdout == f"C\n{tmp_path}\n"


@pytest.mark.asyncio
async def test_run_argv_returns_partial_output_at_the_deadline(tmp_path):
    loop = asyncio.get_running_loop()
    started = loop.time()
    got = await run_argv(
        ["sh", "-c", "echo partial; sleep 30"], cwd=tmp_path, deadline=loop.time() + 0.5
    )
    assert got.timed_out is True
    assert got.stdout == "partial\n"
    assert loop.time() - started < 5


def _touch(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")


def test_source_base_is_the_ancestor_where_every_relative_name_exists(tmp_path):
    """clang records no compile directory: ``../src/main.c`` from ``build/obj`` is found
    from ``build``."""
    _touch(tmp_path / "src" / "main.c")
    _touch(tmp_path / "src" / "shared.h")
    start = str(tmp_path / "build" / "obj")

    names = ["../src/main.c", "../src/shared.h", "/usr/include/stdio.h"]

    assert source_base(start, names) == str(tmp_path / "build")


def test_source_base_takes_the_nearest_with_the_fewest_missing(tmp_path):
    _touch(tmp_path / "a" / "b" / "x.c")
    _touch(tmp_path / "a" / "y.c")
    start = str(tmp_path / "a" / "b")

    # from a/b only x.c exists; from a only y.c; nowhere both: the nearer one wins the tie
    assert source_base(start, ["x.c", "y.c"]) == start


def test_source_base_is_the_start_when_the_sources_are_gone_or_absolute(tmp_path):
    start = str(tmp_path / "obj")
    assert source_base(start, ["../src/gone.c"]) == start
    assert source_base(start, ["/abs/a.c"]) == start
    assert source_base(start, []) == start


@pytest.mark.asyncio
async def test_cancelling_run_argv_stops_the_process(tmp_path):
    """A cancelled capture leaves no gcov running in a directory it is about to delete."""
    loop = asyncio.get_running_loop()
    pid_file = tmp_path / "pid"
    task = asyncio.ensure_future(
        run_argv(
            ["sh", "-c", f"echo $$ > {pid_file}; exec sleep 30"],
            cwd=tmp_path,
            deadline=loop.time() + 60,
        )
    )
    await wait_for_async(
        lambda: pid_file.exists() and pid_file.read_text().strip() != "",
        10,
        interval=0.01,
        on_timeout="the process never started",
    )
    pid = int(pid_file.read_text())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await wait_for_async(
        lambda: not _alive(pid), 5, interval=0.05, on_timeout=f"process {pid} still runs"
    )


def _alive(pid: int) -> bool:
    """Whether *pid* is a process that has not exited (a zombie counts as exited)."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


def test_a_libs_directory_searches_from_its_parent(tmp_path):
    """libtool keeps objects in ``.libs``: the search starts beside it, sources present or not."""
    start = str(tmp_path / "stage" / ".libs")
    base = source_base(start, ["src/a.c"])
    assert base == str(tmp_path / "stage")
    assert absolute_source("src/a.c", base) == str(tmp_path / "stage" / "src" / "a.c")


@pytest.mark.parametrize(
    ("name", "base", "want"),
    [
        ("../src/a.c", "mapped/build", "mapped/src/a.c"),
        ("x/../a.c", "mapped", "mapped/a.c"),
        ("./a.c", "m/./b", "m/b/a.c"),
        ("../a.c", "ab", "./a.c"),
    ],
)
def test_a_relative_base_gives_a_relative_source(name, base, want):
    """A JSON compile directory under ``-fprofile-prefix-map`` can be relative; lcov keeps it so."""
    assert absolute_source(name, base) == want


def _line(number: int, count: int) -> dict:
    return {"line_number": number, "count": count, "branches": [], "unexecuted_block": False}


def _lines(records) -> dict:
    return {path: record.lines for path, record in records.items()}


def test_json_with_a_relative_compile_directory():
    document = {
        "current_working_directory": "mapped/build",
        "files": [{"file": "../src/a.c", "functions": [], "lines": [_line(1, 1)]}],
    }
    assert _lines(parse_json(document, "/data")) == {"mapped/src/a.c": {1: 1}}


@pytest.mark.parametrize("second", ["./a.c", "a.c"])
def test_one_file_twice_in_one_json_document_keeps_the_later(second):
    document = {
        "current_working_directory": "/w",
        "files": [
            {"file": "a.c", "functions": [], "lines": [_line(1, 1)]},
            {"file": second, "functions": [], "lines": [_line(1, 3)]},
        ],
    }
    assert _lines(parse_json(document, "/data")) == {"/w/a.c": {1: 3}}


def test_two_spellings_of_one_file_in_one_intermediate_output_keep_one():
    text = "file:a.c\nlcount:1,1\nfile:./a.c\nlcount:1,3\n"
    assert _lines(parse_intermediate(text, "/w")) == {"/w/a.c": {1: 3}}


def test_one_name_twice_in_one_intermediate_output_adds():
    reports = ["file:a.c\nlcount:1,1\n", "file:a.c\nlcount:1,3\n"]
    assert _lines(parse_intermediate_reports(reports, "/w")) == {"/w/a.c": {1: 4}}


def _group_alive(pgid: int) -> bool:
    """Whether any process of group *pgid* has not exited (zombies count as exited)."""
    for stat_file in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat_file.read_text().rsplit(")", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError):
            continue
        if fields[0] != "Z" and int(fields[2]) == pgid:
            return True
    return False


def _short_term_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give a stopped group 0.5 s after ``TERM`` before ``KILL``, not the 5 s default.

    The child ignores ``TERM``, so it is the ``KILL`` that ends it, whatever
    the grace; the default grace is only the time the test waits for it.
    """
    monkeypatch.setattr(process_stop, "_EXEC_REAP_TIMEOUT", 0.5)


def _leader_with_a_term_ignoring_child(pid_file: Path, *, then: str) -> list[str]:
    """A ``sh`` leader starting a child that ignores ``TERM`` and holds the pipes, then *then*."""
    return [
        "sh",
        "-c",
        f"sh -c 'trap \"\" TERM; sleep 30' & echo $$ > {pid_file}; {then}",
    ]


async def _wait_for_pid(pid_file: Path) -> int:
    await wait_for_async(
        lambda: pid_file.exists() and pid_file.read_text().strip() != "",
        10,
        interval=0.01,
        on_timeout="the process never started",
    )
    return int(pid_file.read_text())


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["sleep 30", "exit 0"])
async def test_the_deadline_stops_a_term_ignoring_descendant(tmp_path, then, monkeypatch):
    """A child that ignores TERM and holds the pipes neither outlives nor holds the call."""
    _short_term_grace(monkeypatch)
    loop = asyncio.get_running_loop()
    pid_file = tmp_path / "pid"
    started = loop.time()
    got = await run_argv(
        _leader_with_a_term_ignoring_child(pid_file, then=then),
        cwd=tmp_path,
        deadline=loop.time() + 1,
    )
    assert loop.time() - started < 10
    assert got.timed_out is True
    pgid = int(pid_file.read_text())
    await wait_for_async(
        lambda: not _group_alive(pgid), 5, interval=0.05, on_timeout=f"group {pgid} still runs"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["sleep 30", "exit 0"])
async def test_cancelling_stops_a_term_ignoring_descendant(tmp_path, then, monkeypatch):
    _short_term_grace(monkeypatch)
    loop = asyncio.get_running_loop()
    pid_file = tmp_path / "pid"
    task = asyncio.ensure_future(
        run_argv(
            _leader_with_a_term_ignoring_child(pid_file, then=then),
            cwd=tmp_path,
            deadline=loop.time() + 60,
        )
    )
    pgid = await _wait_for_pid(pid_file)
    await asyncio.sleep(0.2)  # let an exiting leader be reaped first
    started = loop.time()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert loop.time() - started < 10
    await wait_for_async(
        lambda: not _group_alive(pgid), 5, interval=0.05, on_timeout=f"group {pgid} still runs"
    )


@pytest.mark.asyncio
async def test_a_failing_reader_stops_the_process_and_is_raised(tmp_path, monkeypatch):
    from otto.coverage.capture import gcov_run

    real_read_all = gcov_run._read_all
    calls = []
    pid_file = tmp_path / "pid"

    async def failing_second(stream, into):
        calls.append(stream)
        if len(calls) == 2:
            # Fail only once the process has named itself: a reader that
            # fails sooner has it stopped before it writes the file.
            await _wait_for_pid(pid_file)
            raise OSError("read failed")
        await real_read_all(stream, into)

    monkeypatch.setattr(gcov_run, "_read_all", failing_second)
    loop = asyncio.get_running_loop()
    started = loop.time()
    with pytest.raises(OSError, match="read failed"):
        await run_argv(
            ["sh", "-c", f"echo $$ > {pid_file}; exec sleep 30"],
            cwd=tmp_path,
            deadline=loop.time() + 60,
        )
    assert loop.time() - started < 10
    pgid = await _wait_for_pid(pid_file)
    await wait_for_async(
        lambda: not _group_alive(pgid), 5, interval=0.05, on_timeout=f"group {pgid} still runs"
    )
