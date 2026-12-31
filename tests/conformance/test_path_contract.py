"""What a remote path means to ``put()`` and ``get()``, the same on every transfer backend.

Each half of a transfer is judged alone (:mod:`tests.conformance._halves`):
a put is read back by a checksum the host computes, and a get fetches a file
the host's own shell placed. An item checks several parts and fails as the
exact set of parts that failed (:mod:`tests.conformance._parts`), so a known
break of one half is declared without hiding a new break of the other.

Only the transfer, the assertion on its result and the reads that judge it
run inside a part. Placing a source, making a directory and every other setup
step run before, so a setup failure fails the item outright.

Every name carries the worker and a token unique to the test
(:func:`~tests.conformance._path_domain.path_name`), so no earlier file can
satisfy or break a test; a killed run can leave names with its own token. A
test removes what it created, then checks in its own part, ``left-clean``,
that none of it is left, whatever else failed.

The module also draws the bed's chrooted ftp cell
(``tests/conformance/_ftp_jail_cell.py``), whose server does not share the
host's paths. The checksum and spaced-name contracts fail there as declared
below. The duplicate contract passes there because the server refuses both
sources, so on that cell it says nothing about same-named sources. The
controls make their own transfers by the server's path (``transfer_dir``)
and read at the host path, which is what they read on every other cell.
"""

from collections.abc import Awaitable, Callable
from pathlib import Path, PurePath

import pytest

from otto.host.host import BaseHost
from otto.result import Result, Status
from tests.conformance._controls import (
    assert_bed_left_clean,
    remove_all,
    remove_dirs,
    remove_landed,
)
from tests.conformance._ftp_jail_cell import BED_FTP_JAIL, transfer_dir
from tests.conformance._halves import (
    assert_all_absent,
    assert_dirs_gone,
    assert_got,
    assert_holds_only,
    assert_landed_only_here,
    assert_ok,
    assert_put_landed,
    dir_at,
    files_left,
    fresh_dir,
    host_checksum,
    local_source,
    make_dir,
    md5_of,
    overwrite_first_byte,
    place_on_host,
    placed_bytes,
    refuses,
)
from tests.conformance._known_failure import KnownFailure
from tests.conformance._parts import Parts
from tests.conformance._path_domain import (
    Known,
    in_path_domain,
    known_item_failure,
    path_applies,
    path_draw,
    path_name,
    run_token,
    use_name,
)
from tests.conformance._resolved import ResolvedCell
from tests.conformance._roundtrip import PAYLOAD
from tests.conformance._spaces import extras_of
from tests.conformance._transferred import first_byte_changed, local_bytes

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]

FTP_JAIL_CELLS = True
"""Draws the chrooted ftp cell too (``tests/conformance/conftest.py``)."""

_EXTRAS = extras_of(globals())
"""The extra cells this module draws, read once from its own flags."""

_CHANGED_PAYLOAD = first_byte_changed(PAYLOAD)


def applies(resolved: ResolvedCell) -> bool:
    """A host with somewhere to put a file (:func:`path_applies`)."""
    return path_applies(resolved)


drawn = path_draw
"""The cells the draw keeps of a space, of those :func:`applies` takes."""


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A host with somewhere to put a file, sampled per kind (:func:`in_path_domain`)."""
    return applies(resolved) and in_path_domain(resolved, _EXTRAS)


_DUPLICATE_TEST = "test_two_sources_with_one_name_do_not_replace_each_other"

_DUPLICATE_PARTS = (
    "put-concurrent",
    "put-serial-later-refused",
    "put-serial-earlier-kept",
    "get-concurrent",
    "get-serial-later-refused",
    "get-serial-earlier-kept",
)
"""The parts two same-named sources fail when both report success and one replaces the other."""

_DUPLICATES_BREAK = "both of two same-named sources report success and one replaces the other"

_JAIL_BREAK = (
    "an ftp server whose root is not the host's: otto sends the host path, and holds no "
    "mapping to the server's"
)

_JAIL_PARTS: "dict[str, tuple[str, ...]]" = {
    "test_each_half_of_a_transfer_is_the_source": ("put", "get"),
    "test_a_name_with_a_space_is_one_file": ("put", "get"),
    # Both sources are refused, so it passes and says nothing about same-named sources;
    # this row replaces the transfer's own row for the cell.
    _DUPLICATE_TEST: (),
}
"""The parts each contract fails on the chrooted ftp cell, whose server refuses every host path.

None for the duplicate contract: its judges take a clean refusal of both
sources, and its transfer's own known break is never reached there.
"""

_KNOWN: "dict[tuple[str, str], Known | None]" = {
    **{
        (test_name, BED_FTP_JAIL): (
            Known(issue="#2062", what=_JAIL_BREAK, parts=parts) if parts else None
        )
        for test_name, parts in _JAIL_PARTS.items()
    },
    **{
        (_DUPLICATE_TEST, transfer): Known(
            issue="#1670", what=_DUPLICATES_BREAK, parts=_DUPLICATE_PARTS
        )
        for transfer in ("scp", "sftp", "ftp", "nc", "shell", "local", "console")
    },
    ("test_a_name_with_a_space_is_one_file", "scp"): Known(
        issue="#1671",
        what="scp's get splits a remote name with a space into two names",
        parts=("get",),
    ),
    ("test_a_name_with_a_space_is_one_file", "console"): Known(
        issue="#1907",
        what=(
            "a console transfer of a name with a space reports success and moves "
            "the first half of the name"
        ),
        parts=("put", "get"),
    ),
}


_ONE_FILE_PARTS = ("put", "get", "left-clean")

_ARM_PARTS = {
    "concurrent": ("-entries", ""),
    "serial": ("-entries", "-later-refused", "-earlier-kept", "-bytes"),
}
"""What ends the name of each part one arm of the duplicate contract is judged in."""

_PARTS: "dict[str, tuple[str, ...]]" = {
    "test_each_half_of_a_transfer_is_the_source": _ONE_FILE_PARTS,
    "test_a_name_with_a_space_is_one_file": _ONE_FILE_PARTS,
    _DUPLICATE_TEST: (
        *(
            f"{verb}-{how}{judged}"
            for verb in ("put", "get")
            for how, parts in _ARM_PARTS.items()
            for judged in parts
        ),
        "left-clean",
    ),
}
"""Every part each contract asks, on every cell."""


def asked_parts(resolved: ResolvedCell, test_name: str) -> "list[str]":
    """Every part *test_name* asks on *resolved* (:data:`_PARTS`)."""
    return list(_PARTS[test_name])


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """The known break of *test_name* on *resolved*'s kind or transfer backend, if there is one."""
    return known_item_failure(_KNOWN, resolved, test_name)


SUFFIXES = {
    "put": "h.bin",
    "get": "hg.bin",
    "control-put": "ch.bin",
    "control-get": "cg.bin",
    "first-dir": "d1",
    "second-dir": "d2",
    "put-concurrent": "pc.bin",
    "put-serial": "ps.bin",
    "get-concurrent": "gc.bin",
    "get-serial": "gs.bin",
    "control-duplicate": "k.bin",
}
"""The suffix of every plain name this module lands, by use."""

SPACED_SUFFIXES = {"put": ("s", "a.bin"), "get": ("g", "b.bin"), "control": ("c", "d.bin")}
"""The two suffixes of every name with a space this module lands, by use."""


def spaced_names(worker_id: str, token: str, use: str) -> "tuple[str, str, str]":
    """A name with one space, and the two names its halves would be: ``(name, half, half)``.

    The second half carries the token alone, so the whole name fits a Zephyr
    basename for any worker.
    """
    first, second = SPACED_SUFFIXES[use]
    half = path_name(worker_id, token, first)
    other = f"{token}{second}"
    return f"{half} {other}", half, other


def all_names(worker_id: str, token: str) -> "list[str]":
    """Every name this module lands for *worker_id* and *token*."""
    names = [use_name(SUFFIXES, worker_id, token, use) for use in SUFFIXES]
    for use in SPACED_SUFFIXES:
        names += list(spaced_names(worker_id, token, use))
    return names


# --------------------------------------------------------------------------
# transfer-path-checksum
# --------------------------------------------------------------------------


@pytest.mark.observable(
    "the checksum the host computes of a file put() over `{cell.transfer}`, and the bytes "
    "get() brings of a file the host's own shell placed; on an embedded host the read is "
    "the shell command otto's console get also uses"
)
async def test_each_half_of_a_transfer_is_the_source(
    resolved_cell: ResolvedCell, remote_scratch: Path, tmp_path: Path, worker_id: str
) -> None:
    """A put lands the source's bytes, and a get brings the host's bytes, each judged alone."""
    label = str(resolved_cell.cell)
    token = run_token()
    put_name = use_name(SUFFIXES, worker_id, token, "put")
    get_name = use_name(SUFFIXES, worker_id, token, "get")
    source = local_source(tmp_path / "source", put_name, PAYLOAD)
    local = fresh_dir(tmp_path, "got")
    placed = placed_bytes(token)
    landed = remote_scratch / put_name
    held = remote_scratch / get_name
    parts = Parts(label, asked_parts(resolved_cell, "test_each_half_of_a_transfer_is_the_source"))

    async with resolved_cell.open_host() as host:
        try:
            await place_on_host(host, resolved_cell, held, placed, label=label)
            with parts.bounded("put"):
                put = await host.put(source, remote_scratch)
                assert_ok(put, "put", label)
                await assert_put_landed(
                    host, resolved_cell, source=source, landed=landed, label=label
                )
            with parts.bounded("get"):
                got = await host.get(held, local)
                assert_ok(got, "get", label)
                assert_holds_only(local, [get_name], label)
                assert_got(local=local / get_name, placed=placed, label=label)
        finally:
            await remove_all(host, resolved_cell, [landed, held])
        with parts.bounded("left-clean"):
            await assert_all_absent(host, resolved_cell, [landed, held], label=label)
    parts.finish()


@pytest.mark.positive_control("transfer-path-checksum")
async def test_control_a_byte_changed_on_one_side_is_refused(
    resolved_cell: ResolvedCell, remote_scratch: Path, tmp_path: Path, worker_id: str
) -> None:
    """One changed byte on either side must be seen, and a get must track the host.

    The put's read must pass for the landed file and refuse it once its first
    byte is changed on the host; the get's read must refuse bytes one byte off
    the placed source; a source changed on the host after a get must come back
    changed from a fresh get.
    """
    label = str(resolved_cell.cell)
    token = run_token()
    put_name = use_name(SUFFIXES, worker_id, token, "control-put")
    get_name = use_name(SUFFIXES, worker_id, token, "control-get")
    source = local_source(tmp_path / "source", put_name, PAYLOAD)
    first = fresh_dir(tmp_path, "first")
    second = fresh_dir(tmp_path, "second")
    placed = placed_bytes(token)
    off_by_one = first_byte_changed(placed)
    changed = placed_bytes(token, b"x")
    landed = remote_scratch / put_name
    held = remote_scratch / get_name
    via = transfer_dir(resolved_cell, remote_scratch)

    async def landed_read() -> None:
        await assert_put_landed(host, resolved_cell, source=source, landed=landed, label=label)

    async def off_by_one_read() -> None:
        assert_got(local=first / get_name, placed=off_by_one, label=label)

    async with resolved_cell.open_host() as host:
        try:
            assert_ok(await host.put(source, via), "put", label)
            await landed_read()
            await overwrite_first_byte(
                host, resolved_cell, landed, _CHANGED_PAYLOAD[0], label=label
            )
            changed_landing_refused = await refuses(landed_read)

            await place_on_host(host, resolved_cell, held, placed, label=label)
            assert_ok(await host.get(via / get_name, first), "get", label)
            assert_got(local=first / get_name, placed=placed, label=label)
            off_by_one_refused = await refuses(off_by_one_read)

            await place_on_host(host, resolved_cell, held, changed, label=label)
            assert_ok(await host.get(via / get_name, second), "a fresh get", label)
        finally:
            await remove_all(host, resolved_cell, [landed, held])
        left = await files_left(host, resolved_cell, [landed, held])

    assert changed_landing_refused, (
        f"{label}: the host's checksum read accepted {landed} after its first byte changed, "
        f"so the put's read does not see the bytes on the host"
    )
    assert off_by_one_refused, (
        f"{label}: the get's read accepted bytes one byte off the placed source"
    )
    assert_got(local=second / get_name, placed=changed, label=f"{label}: after the host changed")
    assert not left, f"{label}: the control left {[str(path) for path in left]} on the host"


# --------------------------------------------------------------------------
# transfer-path-space
# --------------------------------------------------------------------------


@pytest.mark.observable(
    "whether put() and get() over `{cell.transfer}` of a name with a space move one file "
    "of exactly that name, and nothing at either half of it"
)
async def test_a_name_with_a_space_is_one_file(
    resolved_cell: ResolvedCell, remote_scratch: Path, tmp_path: Path, worker_id: str
) -> None:
    """A name with a space is one name, on the host and on this machine."""
    label = str(resolved_cell.cell)
    token = run_token()
    put_name, *put_halves = spaced_names(worker_id, token, "put")
    get_name, *get_halves = spaced_names(worker_id, token, "get")
    source = local_source(tmp_path / "source", put_name, PAYLOAD)
    local = fresh_dir(tmp_path, "got")
    placed = placed_bytes(token)
    put_paths = [remote_scratch / name for name in (put_name, *put_halves)]
    get_paths = [remote_scratch / name for name in (get_name, *get_halves)]
    everywhere = [*put_paths, *get_paths]
    parts = Parts(label, asked_parts(resolved_cell, "test_a_name_with_a_space_is_one_file"))

    async with resolved_cell.open_host() as host:
        try:
            await place_on_host(host, resolved_cell, get_paths[0], placed, label=label)
            with parts.bounded("put"):
                put = await host.put(source, remote_scratch)
                assert_ok(put, "put", label)
                await assert_landed_only_here(
                    host,
                    resolved_cell,
                    here=put_paths[0],
                    absent=put_paths[1:],
                    source_md5=md5_of(PAYLOAD),
                    label=label,
                )
            with parts.bounded("get"):
                got = await host.get(get_paths[0], local)
                assert_ok(got, "get", label)
                assert_holds_only(local, [get_name], label)
                assert_got(local=local / get_name, placed=placed, label=label)
        finally:
            await remove_all(host, resolved_cell, everywhere)
        with parts.bounded("left-clean"):
            await assert_all_absent(host, resolved_cell, everywhere, label=label)
    parts.finish()


@pytest.mark.positive_control("transfer-path-space")
async def test_control_a_file_of_half_the_name_is_refused(
    resolved_cell: ResolvedCell, remote_scratch: Path, tmp_path: Path, worker_id: str
) -> None:
    """The space judge takes the whole name alone and refuses it beside either half.

    The whole name alone must pass, which shows the judge reads the whole name.
    The whole name beside the first half, and beside the second, must each be
    refused, which shows the judge reads each half; a half alone shows nothing
    more, since the judge refuses the absent whole name first.
    """
    cell = resolved_cell.cell
    label = str(cell)
    words = resolved_cell.vocabulary
    token = run_token()
    name, first, second = spaced_names(worker_id, token, "control")
    whole, *halves = (remote_scratch / one for one in (name, first, second))
    placed = placed_bytes(token)

    async def judge() -> None:
        await assert_landed_only_here(
            host,
            resolved_cell,
            here=whole,
            absent=halves,
            source_md5=md5_of(placed),
            label=label,
        )

    async with resolved_cell.open_host() as host:
        refused: "dict[str, bool]" = {}
        try:
            await place_on_host(host, resolved_cell, whole, placed, label=label)
            await judge()
            for half in halves:
                await place_on_host(host, resolved_cell, half, placed, label=label)
                refused[f"{half.name!r} beside {name!r}"] = await refuses(judge)
                cleared = await remove_landed(host, words, half)
                assert_bed_left_clean(cleared, half, cell, words)
        finally:
            await remove_all(host, resolved_cell, [whole, *halves])
        left = await files_left(host, resolved_cell, [whole, *halves])

    accepted = [case for case, was_refused in refused.items() if not was_refused]
    assert not accepted, f"{label}: the judge accepted a put of {name!r} with {accepted}"
    assert not left, f"{label}: the control left {[str(path) for path in left]} on the host"


# --------------------------------------------------------------------------
# transfer-path-duplicate
# --------------------------------------------------------------------------


def _entry_for(result: Result, source: PurePath) -> "Result | None":
    entries = result.value if isinstance(result.value, dict) else {}
    return next((entry for key, entry in entries.items() if Path(key) == Path(source)), None)


def assert_entries(result: Result, *, sources: "list[PurePath]", label: str) -> None:
    """*result* holds an entry for each of *sources*."""
    missing = [str(source) for source in sources if _entry_for(result, source) is None]
    assert not missing, f"{label}: the result names no entry for {missing}"


def assert_later_refused(result: Result, *, first: PurePath, second: PurePath, label: str) -> None:
    """The later of two same-named sources does not report success; a missing entry passes."""
    later = _entry_for(result, second)
    assert later is None or not later.is_ok, (
        f"{label}: the later source {second}, with the same name as {first}, reported success"
    )


Read = Callable[[], Awaitable["str | None"]]
"""The checksum of the one destination, or None when nothing is there."""


def _earlier_refused(result: Result, first: PurePath) -> bool:
    """Whether the earlier source's entry reports a refusal."""
    earlier = _entry_for(result, first)
    return earlier is not None and not earlier.is_ok


async def assert_earlier_kept(
    result: Result,
    *,
    read: Read,
    first: PurePath,
    second: PurePath,
    second_md5: str,
    label: str,
) -> None:
    """The later source's bytes did not replace the earlier's; a refused earlier passes.

    With the earlier refused there is nothing to keep, and any file at the
    destination is :func:`assert_serial_bytes`'s to judge.
    """
    if _earlier_refused(result, first):
        return
    held = await read()
    assert held != second_md5, (
        f"{label}: the destination holds the bytes of {second}, {second_md5}, "
        f"so it replaced {first}"
    )


async def assert_serial_bytes(
    result: Result,
    *,
    first: PurePath,
    read: Read,
    first_md5: str,
    second_md5: str,
    label: str,
) -> None:
    """The destination holds what the earlier source's entry says, unless it holds the later's.

    An earlier entry that reports success needs its bytes there; one that was
    refused needs nothing there, the later's bytes included; a missing one
    takes either. The later's bytes over an earlier that was not refused are
    :func:`assert_earlier_kept`'s to judge.
    """
    held = await read()
    if held == second_md5 and not _earlier_refused(result, first):
        return
    earlier = _entry_for(result, first)
    wanted = {first_md5, None} if earlier is None else {first_md5} if earlier.is_ok else {None}
    assert held in wanted, (
        f"{label}: the destination holds {held or 'nothing'}; the earlier source {first} "
        f"reported {earlier.status if earlier else 'nothing'}, so it should hold "
        f"{' or '.join(sorted(one or 'nothing' for one in wanted))}"
    )


async def assert_concurrent_answer(
    result: Result,
    *,
    first: PurePath,
    second: PurePath,
    read: Read,
    first_md5: str,
    label: str,
) -> None:
    """The later source is refused, and then the destination holds what the earlier reported.

    While both report success the bytes left are a race, so they are judged
    only once the later is refused: the earlier's bytes, or nothing when the
    earlier was refused too.
    """
    assert_later_refused(result, first=first, second=second, label=label)
    later, earlier = _entry_for(result, second), _entry_for(result, first)
    if later is None or earlier is None:
        return
    held = await read()
    wanted = first_md5 if earlier.is_ok else None
    assert held == wanted, (
        f"{label}: the later source was refused and the destination holds "
        f"{held or 'absent'}, not {wanted or 'nothing'}"
    )


def _local_read(path: Path) -> Read:
    async def read() -> "str | None":
        held = local_bytes(path)
        return None if held is None else md5_of(held)

    return read


def _host_read(host: BaseHost, resolved: ResolvedCell, path: PurePath) -> Read:
    async def read() -> "str | None":
        return await host_checksum(host, resolved, path)

    return read


async def _judge_arm(
    parts: Parts,
    arm: str,
    result: Result,
    *,
    sources: "tuple[PurePath, PurePath]",
    read: Read,
    md5s: "tuple[str, str]",
    label: str,
) -> None:
    """Judges one arm's answer as ``<arm>`` or the serial three, and as ``<arm>-entries``.

    *md5s* are the first and the second source's checksums.
    """
    first, second = sources
    first_md5, second_md5 = md5s
    with parts.bounded(f"{arm}-entries"):
        assert_entries(result, sources=list(sources), label=label)
    if arm.endswith("-concurrent"):
        with parts.bounded(arm):
            await assert_concurrent_answer(
                result, first=first, second=second, read=read, first_md5=first_md5, label=label
            )
        return
    with parts.bounded(f"{arm}-later-refused"):
        assert_later_refused(result, first=first, second=second, label=label)
    with parts.bounded(f"{arm}-earlier-kept"):
        await assert_earlier_kept(
            result, read=read, first=first, second=second, second_md5=second_md5, label=label
        )
    with parts.bounded(f"{arm}-bytes"):
        await assert_serial_bytes(
            result,
            first=first,
            read=read,
            first_md5=first_md5,
            second_md5=second_md5,
            label=label,
        )


@pytest.mark.observable(
    "what put() and get() over `{cell.transfer}` of two sources with one name report for "
    "each, and which bytes the one destination then holds, concurrent and not"
)
async def test_two_sources_with_one_name_do_not_replace_each_other(
    resolved_cell: ResolvedCell, remote_scratch: Path, tmp_path: Path, worker_id: str
) -> None:
    """Two sources with one name: the later is refused and never replaces the earlier."""
    label = str(resolved_cell.cell)
    token = run_token()
    put_arms, get_arms = ("put-concurrent", "put-serial"), ("get-concurrent", "get-serial")
    names = {arm: use_name(SUFFIXES, worker_id, token, arm) for arm in (*put_arms, *get_arms)}
    dirs = [
        remote_scratch / use_name(SUFFIXES, worker_id, token, use)
        for use in ("first-dir", "second-dir")
    ]
    first_placed = placed_bytes(token, b"1")
    second_placed = placed_bytes(token, b"2")
    landed = [remote_scratch / names[arm] for arm in put_arms]
    placed = [directory / names[arm] for arm in get_arms for directory in dirs]
    put_sources = {
        arm: (
            local_source(tmp_path / arm / "one", names[arm], PAYLOAD),
            local_source(tmp_path / arm / "two", names[arm], _CHANGED_PAYLOAD),
        )
        for arm in put_arms
    }
    locals_ = {arm: fresh_dir(tmp_path, arm) for arm in get_arms}
    parts = Parts(
        label,
        asked_parts(resolved_cell, _DUPLICATE_TEST),
    )

    async with resolved_cell.open_host() as host:
        try:
            for directory in dirs:
                await make_dir(host, resolved_cell, directory, label=label)
                assert await dir_at(host, resolved_cell, directory, label=label), (
                    f"{label}: {directory} was made and does not read as a directory, so "
                    f"its removal could not be read either"
                )
            for arm in get_arms:
                await place_on_host(
                    host, resolved_cell, dirs[0] / names[arm], first_placed, label=label
                )
                await place_on_host(
                    host, resolved_cell, dirs[1] / names[arm], second_placed, label=label
                )
            for arm in put_arms:
                put = await host.put(
                    list(put_sources[arm]), remote_scratch, concurrent=arm.endswith("concurrent")
                )
                await _judge_arm(
                    parts,
                    arm,
                    put,
                    sources=put_sources[arm],
                    read=_host_read(host, resolved_cell, remote_scratch / names[arm]),
                    md5s=(md5_of(PAYLOAD), md5_of(_CHANGED_PAYLOAD)),
                    label=f"{label}: {arm}",
                )
            for arm in get_arms:
                sources = (dirs[0] / names[arm], dirs[1] / names[arm])
                got = await host.get(
                    list(sources), locals_[arm], concurrent=arm.endswith("concurrent")
                )
                with parts.bounded(f"{arm}-entries"):
                    assert_holds_only(locals_[arm], [names[arm]], f"{label}: {arm}")
                await _judge_arm(
                    parts,
                    arm,
                    got,
                    sources=sources,
                    read=_local_read(locals_[arm] / names[arm]),
                    md5s=(md5_of(first_placed), md5_of(second_placed)),
                    label=f"{label}: {arm}",
                )
        finally:
            await remove_all(host, resolved_cell, [*landed, *placed])
            await remove_dirs(host, resolved_cell, dirs)
        with parts.bounded("left-clean"):
            await assert_all_absent(host, resolved_cell, [*landed, *placed], label=label)
            await assert_dirs_gone(host, resolved_cell, dirs, label=label)
    parts.finish()


@pytest.mark.positive_control("transfer-path-duplicate")
async def test_control_the_first_file_replaced_is_refused(
    resolved_cell: ResolvedCell, remote_scratch: Path, tmp_path: Path, worker_id: str
) -> None:
    """Each duplicate judge, alone, takes a correct answer and refuses the defect it is for.

    With the first file's bytes at the destination every judge must take an
    answer in which the first source is kept and the later refused. Then each
    must refuse its own defect: the concurrent answer and the earlier-kept
    judge the later's bytes at the destination (after a correct answer, and
    after both reported success); the later-refused judge both reporting
    success; the bytes judge bytes of neither source, any file after both
    were refused, and the later's bytes after the earlier was refused; the
    entries judge an answer with no entries.
    """
    label = str(resolved_cell.cell)
    token = run_token()
    name = use_name(SUFFIXES, worker_id, token, "control-duplicate")
    held_bytes = {
        "first": placed_bytes(token, b"1"),
        "second": placed_bytes(token, b"2"),
        "neither": placed_bytes(token, b"3"),
    }
    first_md5, second_md5 = md5_of(held_bytes["first"]), md5_of(held_bytes["second"])
    first = local_source(tmp_path / "one", name, held_bytes["first"])
    second = local_source(tmp_path / "two", name, held_bytes["second"])
    landed = remote_scratch / name

    def answer(first_ok: bool, second_ok: bool) -> Result:
        def entry(ok: bool) -> Result:
            return Result(status=Status.Success if ok else Status.Error, value=landed)

        status = Status.Success if first_ok and second_ok else Status.Error
        return Result(status=status, value={first: entry(first_ok), second: entry(second_ok)})

    correct = answer(True, False)
    stimuli = {
        "the later's bytes after a correct answer": ("concurrent answer", correct, "second"),
        "both reported success": ("later refused", answer(True, True), "first"),
        "the later's bytes after both reported success": (
            "earlier kept",
            answer(True, True),
            "second",
        ),
        "bytes of neither source": ("bytes", correct, "neither"),
        "a file after both were refused": ("bytes", answer(False, False), "first"),
        "the later's bytes after the earlier was refused": ("bytes", answer(False, True), "second"),
        "no entries": ("entries", Result(status=Status.Success), "first"),
    }

    async with resolved_cell.open_host() as host:
        read = _host_read(host, resolved_cell, landed)
        judges: "dict[str, Callable[[Result], Awaitable[None]]]" = {
            "concurrent answer": lambda result: assert_concurrent_answer(
                result, first=first, second=second, read=read, first_md5=first_md5, label=label
            ),
            "later refused": lambda result: _now(
                assert_later_refused, result, first=first, second=second, label=label
            ),
            "earlier kept": lambda result: assert_earlier_kept(
                result, read=read, first=first, second=second, second_md5=second_md5, label=label
            ),
            "bytes": lambda result: assert_serial_bytes(
                result,
                first=first,
                read=read,
                first_md5=first_md5,
                second_md5=second_md5,
                label=label,
            ),
            "entries": lambda result: _now(
                assert_entries, result, sources=[first, second], label=label
            ),
        }
        refused: "dict[str, bool]" = {}
        try:
            assert_ok(
                await host.put(first, transfer_dir(resolved_cell, remote_scratch)), "put", label
            )
            for judged, judge in judges.items():
                await place_on_host(host, resolved_cell, landed, held_bytes["first"], label=label)
                await judge(correct)
                for case, (refuser, result, held) in stimuli.items():
                    if refuser != judged:
                        continue
                    await place_on_host(host, resolved_cell, landed, held_bytes[held], label=label)
                    refused[f"{judged}: {case}"] = await refuses(
                        lambda judge=judge, result=result: judge(result)
                    )
        finally:
            await remove_all(host, resolved_cell, [landed])
        left = await files_left(host, resolved_cell, [landed])

    accepted = [case for case, was_refused in refused.items() if not was_refused]
    assert not accepted, f"{label}: the duplicate judges accepted {accepted}"
    assert not left, f"{label}: the control left {[str(path) for path in left]} on the host"


async def _now(judge: "Callable[..., None]", *args: object, **kwargs: object) -> None:
    """Runs a judge that needs no host read as one that is awaited."""
    judge(*args, **kwargs)
