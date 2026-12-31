"""What a relative path, a ``~`` and a ``;`` mean to ``put()`` and ``get()`` on a unix host.

A relative remote path and ``~`` name the login's home, ``~name`` is refused,
and a ``;`` in a name is part of the name. Each half of a transfer is judged
alone (:mod:`tests.conformance._halves`), and an item fails as the exact set
of parts that failed (:mod:`tests.conformance._parts`).

Only the transfer, the assertion on its result and the reads that judge it
run inside a part; every setup step runs before. A hermetic cell's home is
the real home of whoever runs the suite, so every name carries the worker
and a token unique to the test; a killed run can leave names with its own
token. A test removes what it or its transfers created, never what was there
before it ran, then checks in its own part, ``left-clean``, that none of it
is left, whatever else failed.
"""

from collections.abc import Sequence
from contextlib import asynccontextmanager
from functools import partial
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
from tests.conformance._halves import (
    absent_on_host,
    assert_all_absent,
    assert_got,
    assert_holds_only,
    assert_landed_only_here,
    assert_nothing_at,
    assert_ok,
    assert_put_landed,
    dir_at,
    files_left,
    fresh_dir,
    local_source,
    login_home,
    make_dir,
    md5_of,
    place_empty_file,
    place_on_host,
    placed_bytes,
    refuses,
)
from tests.conformance._known_failure import TILDE_ISSUE, KnownFailure
from tests.conformance._parts import Parts, assert_refused_because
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

pytestmark = [pytest.mark.asyncio, pytest.mark.conformance]


def applies(resolved: ResolvedCell) -> bool:
    """A unix host with somewhere to put a file (:func:`path_applies`)."""
    return path_applies(resolved) and resolved.family == "unix"


drawn = path_draw
"""The cells the draw keeps of a space, of those :func:`applies` takes."""


def applicable_cell(resolved: ResolvedCell) -> bool:
    """A unix host in the path domain (:func:`in_path_domain`)."""
    return in_path_domain(resolved) and applies(resolved)


_TILDE_TEST = "test_a_tilde_is_the_home"
_NAMED_HOME_TEST = "test_a_named_home_is_refused"
_TILDE_BREAK = "a remote path that starts with `~` is not taken as the login's home"
_NAMED_HOME_BREAK = "a remote path `~name` is taken as a directory of that name"

_KNOWN: "dict[tuple[str, str], Known]" = {
    (_TILDE_TEST, "scp"): Known(
        issue=f"#{TILDE_ISSUE}",
        what=_TILDE_BREAK,
        parts=("put", "put-default-dir"),
    ),
    **{
        (_TILDE_TEST, transfer): Known(
            issue=f"#{TILDE_ISSUE}",
            what=_TILDE_BREAK,
            parts=("put", "get", "put-default-dir", "get-default-dir"),
        )
        for transfer in ("sftp", "nc", "shell")
    },
    (_TILDE_TEST, "ftp"): Known(
        issue=f"#{TILDE_ISSUE}",
        what="with `default_dest_dir` set, ftp joins a `~` destination onto it",
        parts=("put-default-dir",),
    ),
    **{
        (_NAMED_HOME_TEST, transfer): Known(
            issue=f"#{TILDE_ISSUE}",
            what=_NAMED_HOME_BREAK,
            parts=("name-put", "name-get"),
        )
        for transfer in ("scp", "sftp", "nc", "shell", "ftp")
    },
    ("test_a_semicolon_is_part_of_the_name", "scp"): Known(
        issue="#1671",
        what="scp's get passes a remote name to the remote shell, which runs what follows a `;`",
        parts=("get", "get-canary"),
    ),
}


_HOME_PARTS = ("put", "get", "put-default-dir", "get-default-dir", "left-clean")

_PARTS: "dict[str, tuple[str, ...]]" = {
    "test_a_relative_path_is_taken_from_the_home": _HOME_PARTS,
    _TILDE_TEST: _HOME_PARTS,
    _NAMED_HOME_TEST: ("name-put", "name-get", "left-clean"),
    "test_a_semicolon_is_part_of_the_name": (
        "put",
        "put-canary",
        "get",
        "get-canary",
        "left-clean",
    ),
}
"""Every part each contract asks, on every cell."""


def asked_parts(resolved: ResolvedCell, test_name: str) -> "list[str]":
    """Every part *test_name* asks on *resolved* (:data:`_PARTS`)."""
    return list(_PARTS[test_name])


def expected_item_failure(resolved: ResolvedCell, test_name: str) -> "KnownFailure | None":
    """The known break of *test_name* on *resolved*'s transfer backend, if there is one."""
    return known_item_failure(_KNOWN, resolved, test_name)


SUFFIXES = {
    "relative-put": "r1",
    "relative-get": "r2",
    "relative-put-default-dir": "r3",
    "relative-get-default-dir": "r4",
    "relative-put-sub": "r5",
    "relative-sub-dir": "rs",
    "relative-control": "rc",
    "tilde-put": "t1",
    "tilde-get": "t2",
    "tilde-name-put": "t3",
    "tilde-name-get": "t4",
    "tilde-put-default-dir": "t5",
    "tilde-get-default-dir": "t6",
    "tilde-put-sub": "t7",
    "tilde-sub-dir": "ts",
    "tilde-control": "tc",
    "tilde-name-control": "td",
}
"""The suffix of every plain name this module lands, by use."""

SEMICOLON_TAGS = {"put": "p", "get": "g", "control": "k"}
"""The tag of every name with a ``;`` this module lands, by use."""


def semicolon_names(worker_id: str, token: str, use: str) -> "tuple[str, str, str]":
    """A name with a ``;``, the half before it, and the canary after it: ``(name, half, canary)``.

    A shell that splits the name at the ``;`` runs ``>canary``, which leaves
    an empty file named *canary* in its working directory.
    """
    tag = SEMICOLON_TAGS[use]
    half = path_name(worker_id, token, tag)
    canary = path_name(worker_id, token, f"{tag}c")
    return f"{half};>{canary}", half, canary


def named_home(worker_id: str, token: str) -> str:
    """The ``~name`` stimulus: a name no login has and no other item shares."""
    return f"~{worker_id}_{token}"


def all_names(worker_id: str, token: str) -> "list[str]":
    """Every name this module lands for *worker_id* and *token*."""
    names = [use_name(SUFFIXES, worker_id, token, use) for use in SUFFIXES]
    for use in SEMICOLON_TAGS:
        names += list(semicolon_names(worker_id, token, use))
    return [*names, named_home(worker_id, token)]


@asynccontextmanager
async def _default_dest_dir(host: BaseHost, directory: Path):
    """*host*'s ``default_dest_dir`` set to *directory* for the block, then restored."""
    before = host.default_dest_dir  # type: ignore[attr-defined]
    host.default_dest_dir = directory  # type: ignore[attr-defined]
    try:
        yield
    finally:
        host.default_dest_dir = before  # type: ignore[attr-defined]


class _Footprint:
    """Every place a home item's sources could land, and the paths it owns.

    A source can land in the home or the scratch directory, under a literal
    ``~`` in either, under ``~/<sub>`` or ``<sub>`` in either, or under one of
    the named-home literals. Every path whose name carries the item's token is
    its own and is removed, files before directories. The bare ``~`` in each
    place is removed only when nothing of that name was there before the item
    ran, and left-clean does not read it: two items on one host share that
    name, so neither can own it.
    """

    def __init__(
        self,
        home: PurePath,
        scratch: PurePath,
        sub: str,
        named: "Sequence[PurePath]",
    ) -> None:
        self.home, self.scratch, self.sub, self.named = home, scratch, sub, list(named)
        self.places = (home, scratch)
        self.tildes = [place / "~" for place in self.places]
        self._dirs_before: "dict[PurePath, bool]" = {}
        self._files_before: "dict[PurePath, bool]" = {}

    def where(self, names: "Sequence[str]") -> "list[PurePath]":
        """Every path at which a source of one of *names* could land."""
        dirs = [*self.places, *self.tildes, *self.subs, *self.named]
        return [directory / name for name in names for directory in dirs]

    @property
    def subs(self) -> "list[PurePath]":
        """Every ``<sub>``, under a literal ``~`` first: a directory or a regular file."""
        return [*(tilde / self.sub for tilde in self.tildes), *(p / self.sub for p in self.places)]

    @property
    def owned_dirs(self) -> "list[PurePath]":
        """The token-named directories this item removes, children first."""
        return [*self.subs, *self.named]

    async def record(self, host: BaseHost, resolved: ResolvedCell, *, label: str) -> None:
        """Reads, before anything runs, whether a directory or a file named ``~`` is there."""
        for tilde in self.tildes:
            self._dirs_before[tilde] = await dir_at(host, resolved, tilde, label=label)
            self._files_before[tilde] = not await absent_on_host(host, resolved, tilde)

    async def clean(
        self, host: BaseHost, resolved: ResolvedCell, files: "Sequence[PurePath]"
    ) -> None:
        """Removes *files* and every token-named path, then tries each bare ``~`` it made.

        Each path is removed as a file and then as a directory, children first, so
        one left as the other kind goes too.
        """
        owned = [*files, *self.owned_dirs]
        await remove_all(host, resolved, owned)
        await remove_dirs(host, resolved, owned)
        for tilde in self.tildes:
            if not self._dirs_before[tilde]:
                await remove_dirs(host, resolved, [tilde])
            if not self._files_before[tilde]:
                await remove_all(host, resolved, [tilde])

    async def assert_clean(
        self,
        host: BaseHost,
        resolved: ResolvedCell,
        files: "Sequence[PurePath]",
        *,
        label: str,
    ) -> None:
        """Nothing of any kind is at *files* or at a token-named path."""
        await assert_nothing_at(host, resolved, [*files, *self.owned_dirs], label=label)


# --------------------------------------------------------------------------
# transfer-path-relative
# --------------------------------------------------------------------------


@pytest.mark.observable(
    "where put() and get() over `{cell.transfer}` take a relative remote path from, "
    "with and without the host's default_dest_dir"
)
async def test_a_relative_path_is_taken_from_the_home(
    resolved_cell: ResolvedCell, remote_scratch: Path, tmp_path: Path, worker_id: str
) -> None:
    """A relative put lands in the home, or under default_dest_dir; a get reads the home."""
    label = str(resolved_cell.cell)
    token = run_token()
    uses = ("put", "get", "put-default-dir", "get-default-dir", "put-sub")
    names = {use: use_name(SUFFIXES, worker_id, token, f"relative-{use}") for use in uses}
    sub = use_name(SUFFIXES, worker_id, token, "relative-sub-dir")
    placed = placed_bytes(token)
    sources = {use: local_source(tmp_path / "source", names[use], PAYLOAD) for use in uses}
    got, got_default = fresh_dir(tmp_path, "got"), fresh_dir(tmp_path, "got-default")
    parts = Parts(label, asked_parts(resolved_cell, "test_a_relative_path_is_taken_from_the_home"))

    async with resolved_cell.open_host() as host:
        home = await login_home(host, resolved_cell, label=label)
        footprint = _Footprint(home, remote_scratch, sub, named=())
        everywhere = footprint.where(list(names.values()))
        await footprint.record(host, resolved_cell, label=label)
        try:
            await make_dir(host, resolved_cell, home / sub, label=label)
            for use in ("get", "get-default-dir"):
                await place_on_host(host, resolved_cell, home / names[use], placed, label=label)
            with parts.bounded("put"):
                assert_ok(await host.put(sources["put"], Path()), "put", label)
                await assert_landed_only_here(
                    host,
                    resolved_cell,
                    here=home / names["put"],
                    absent=[remote_scratch / names["put"]],
                    source_md5=md5_of(PAYLOAD),
                    label=label,
                )
            with parts.bounded("put"):
                assert_ok(await host.put(sources["put-sub"], Path(sub)), f"put to {sub}", label)
                await assert_put_landed(
                    host,
                    resolved_cell,
                    source=sources["put-sub"],
                    landed=home / sub / names["put-sub"],
                    label=label,
                )
            with parts.bounded("get"):
                assert_ok(await host.get(Path(names["get"]), got), "get", label)
                assert_holds_only(got, [names["get"]], label)
                assert_got(local=got / names["get"], placed=placed, label=label)
            async with _default_dest_dir(host, remote_scratch):
                with parts.bounded("put-default-dir"):
                    put = await host.put(sources["put-default-dir"], Path())
                    assert_ok(put, "put", label)
                    await assert_landed_only_here(
                        host,
                        resolved_cell,
                        here=remote_scratch / names["put-default-dir"],
                        absent=[home / names["put-default-dir"]],
                        source_md5=md5_of(PAYLOAD),
                        label=f"{label}: default_dest_dir {remote_scratch}",
                    )
                with parts.bounded("get-default-dir"):
                    got_one = await host.get(Path(names["get-default-dir"]), got_default)
                    assert_ok(got_one, "get", label)
                    assert_holds_only(got_default, [names["get-default-dir"]], label)
                    assert_got(
                        local=got_default / names["get-default-dir"], placed=placed, label=label
                    )
        finally:
            await footprint.clean(host, resolved_cell, everywhere)
        with parts.bounded("left-clean"):
            await footprint.assert_clean(host, resolved_cell, everywhere, label=label)
    parts.finish()


async def assert_the_home_judges_refuse(
    resolved_cell: ResolvedCell, remote_scratch: Path, tmp_path: Path, name: str, token: str
) -> None:
    """The judges of a path in the home, put and get, pass what is right and refuse the rest.

    With the bytes only in the scratch directory the put's judge must refuse; with
    them in the home too it must refuse; with only the home's copy it must pass, and
    must refuse it as another source's bytes. The get's must refuse a file that was not
    fetched, one that holds other bytes, and one that came with another file. A transfer that
    reported a failure must be refused whatever is there.
    """
    cell = resolved_cell.cell
    label = str(cell)
    words = resolved_cell.vocabulary
    got = fresh_dir(tmp_path, "got-control") / name
    placed = placed_bytes(token)

    async with resolved_cell.open_host() as host:
        home = await login_home(host, resolved_cell, label=label)
        here, there = home / name, remote_scratch / name

        async def judge(source: bytes = placed) -> None:
            await assert_landed_only_here(
                host,
                resolved_cell,
                here=here,
                absent=[there],
                source_md5=md5_of(source),
                label=label,
            )

        other = placed_bytes(token, b"d")
        try:
            await place_on_host(host, resolved_cell, there, placed, label=label)
            await assert_refused_because(judge, f"{here} holds absent", label)
            await place_on_host(host, resolved_cell, here, placed, label=label)
            await assert_refused_because(judge, f"a file sits at {there}", label)
            cleared = await remove_landed(host, words, Path(there))
            assert_bed_left_clean(cleared, Path(there), cell, words)
            await judge()
            held = f"{here} holds {md5_of(placed)}"
            await assert_refused_because(partial(judge, other), held, label)
        finally:
            await remove_all(host, resolved_cell, [here, there])
        left = await files_left(host, resolved_cell, [here, there])

    assert not left, f"{label}: the control left {[str(path) for path in left]} on the host"
    fetched = partial(assert_got, local=got, placed=placed, label=label)
    await assert_refused_because(fetched, "nothing was fetched", label)
    got.write_bytes(other)
    await assert_refused_because(fetched, "the host's file is", label)
    got.write_bytes(placed)
    fetched()
    alone = partial(assert_holds_only, got.parent, [name], label)
    alone()
    stray = got.with_name(f"{name}-stray")
    stray.write_bytes(placed)
    await assert_refused_because(alone, stray.name, label)
    failed = Result(status=Status.Error, msg="lost")
    await assert_refused_because(partial(assert_ok, failed, "put", label), "put reported", label)


@pytest.mark.positive_control("transfer-path-relative")
async def test_control_a_file_in_another_directory_is_refused(
    resolved_cell: ResolvedCell, remote_scratch: Path, tmp_path: Path, worker_id: str
) -> None:
    """The relative judges refuse a file in another place, and other bytes
    (:func:`assert_the_home_judges_refuse`)."""
    token = run_token()
    name = use_name(SUFFIXES, worker_id, token, "relative-control")
    await assert_the_home_judges_refuse(resolved_cell, remote_scratch, tmp_path, name, token)


# --------------------------------------------------------------------------
# transfer-path-tilde
# --------------------------------------------------------------------------


@pytest.mark.observable(
    "where put() and get() over `{cell.transfer}` take a remote path that starts with `~`, "
    "with and without the host's default_dest_dir"
)
async def test_a_tilde_is_the_home(
    resolved_cell: ResolvedCell, remote_scratch: Path, tmp_path: Path, worker_id: str
) -> None:
    """``~`` is the login's home, even when default_dest_dir is set."""
    label = str(resolved_cell.cell)
    token = run_token()
    uses = ("put", "get", "put-default-dir", "get-default-dir", "put-sub")
    names = {use: use_name(SUFFIXES, worker_id, token, f"tilde-{use}") for use in uses}
    sub = use_name(SUFFIXES, worker_id, token, "tilde-sub-dir")
    placed = placed_bytes(token)
    sources = {use: local_source(tmp_path / "source", names[use], PAYLOAD) for use in uses}
    got, got_default = fresh_dir(tmp_path, "got"), fresh_dir(tmp_path, "got-default")
    parts = Parts(label, asked_parts(resolved_cell, _TILDE_TEST))

    async with resolved_cell.open_host() as host:
        home = await login_home(host, resolved_cell, label=label)
        footprint = _Footprint(home, remote_scratch, sub, named=())
        everywhere = footprint.where(list(names.values()))
        await footprint.record(host, resolved_cell, label=label)
        try:
            await make_dir(host, resolved_cell, home / sub, label=label)
            for use in ("get", "get-default-dir"):
                await place_on_host(host, resolved_cell, home / names[use], placed, label=label)
            for place in (remote_scratch, remote_scratch / "~"):
                unplaced = place / names["get-default-dir"]
                assert await absent_on_host(host, resolved_cell, unplaced), (
                    f"{label}: a file is at {unplaced} before the get that must not read it"
                )
            with parts.bounded("put"):
                assert_ok(await host.put(sources["put"], Path("~")), "put", label)
                await assert_landed_only_here(
                    host,
                    resolved_cell,
                    here=home / names["put"],
                    absent=[remote_scratch / names["put"]],
                    source_md5=md5_of(PAYLOAD),
                    label=label,
                )
            with parts.bounded("put"):
                put_sub = await host.put(sources["put-sub"], Path("~") / sub)
                assert_ok(put_sub, f"put to ~/{sub}", label)
                await assert_put_landed(
                    host,
                    resolved_cell,
                    source=sources["put-sub"],
                    landed=home / sub / names["put-sub"],
                    label=label,
                )
            with parts.bounded("get"):
                assert_ok(await host.get(Path("~") / names["get"], got), "get", label)
                assert_holds_only(got, [names["get"]], label)
                assert_got(local=got / names["get"], placed=placed, label=label)
            async with _default_dest_dir(host, remote_scratch):
                with parts.bounded("put-default-dir"):
                    put = await host.put(sources["put-default-dir"], Path("~"))
                    assert_ok(put, "put", label)
                    await assert_landed_only_here(
                        host,
                        resolved_cell,
                        here=home / names["put-default-dir"],
                        absent=[remote_scratch / names["put-default-dir"]],
                        source_md5=md5_of(PAYLOAD),
                        label=f"{label}: default_dest_dir {remote_scratch}",
                    )
                with parts.bounded("get-default-dir"):
                    got_one = await host.get(Path("~") / names["get-default-dir"], got_default)
                    assert_ok(got_one, "get", label)
                    assert_holds_only(got_default, [names["get-default-dir"]], label)
                    assert_got(
                        local=got_default / names["get-default-dir"], placed=placed, label=label
                    )
        finally:
            await footprint.clean(host, resolved_cell, everywhere)
        with parts.bounded("left-clean"):
            await footprint.assert_clean(host, resolved_cell, everywhere, label=label)
    parts.finish()


@pytest.mark.positive_control("transfer-path-tilde")
async def test_control_a_tilde_file_in_another_directory_is_refused(
    resolved_cell: ResolvedCell, remote_scratch: Path, tmp_path: Path, worker_id: str
) -> None:
    """The judges of ``~``, which are the relative path's, refuse a file in another place, and
    other bytes (:func:`assert_the_home_judges_refuse`)."""
    token = run_token()
    name = use_name(SUFFIXES, worker_id, token, "tilde-control")
    await assert_the_home_judges_refuse(resolved_cell, remote_scratch, tmp_path, name, token)


# --------------------------------------------------------------------------
# transfer-path-named-home
# --------------------------------------------------------------------------


def named_places(footprint: _Footprint, name: str) -> "list[PurePath]":
    """Every path a put of *name* to a ``~name`` could leave it at: in the home, in the scratch
    directory, and in the directory of that literal name in each."""
    return [place / name for place in (*footprint.places, *footprint.named)]


async def assert_refused_and_nothing_landed(
    result: Result,
    *,
    absent_paths: "Sequence[PurePath]",
    host: BaseHost,
    resolved: ResolvedCell,
    label: str,
) -> None:
    """*result* is a refusal and no file is at any of *absent_paths*."""
    assert not result.is_ok, f"{label}: the transfer reported success"
    for path in absent_paths:
        assert await absent_on_host(host, resolved, path), (
            f"{label}: the transfer reported failure and left a file at {path}"
        )


def assert_get_refused(result: Result, got: Path, label: str) -> None:
    """*result* is a refusal and nothing was fetched into *got*."""
    assert_holds_only(got, [], label)
    assert not result.is_ok, f"{label}: the get reported success"


@pytest.mark.observable(
    "what put() and get() over `{cell.transfer}` do with a remote path that starts with `~name`"
)
async def test_a_named_home_is_refused(
    resolved_cell: ResolvedCell, remote_scratch: Path, tmp_path: Path, worker_id: str
) -> None:
    """``~name`` is refused, even when a directory of that literal name is in the home and in
    the scratch directory."""
    label = str(resolved_cell.cell)
    token = run_token()
    names = {
        use: use_name(SUFFIXES, worker_id, token, f"tilde-{use}")
        for use in ("name-put", "name-get")
    }
    other = named_home(worker_id, token)
    source = local_source(tmp_path / "source", names["name-put"], PAYLOAD)
    got = fresh_dir(tmp_path, "got-named")
    parts = Parts(label, asked_parts(resolved_cell, _NAMED_HOME_TEST))

    async with resolved_cell.open_host() as host:
        home = await login_home(host, resolved_cell, label=label)
        named = [place / other for place in (home, remote_scratch)]
        sub = use_name(SUFFIXES, worker_id, token, "tilde-sub-dir")
        footprint = _Footprint(home, remote_scratch, sub, named=named)
        everywhere = footprint.where(list(names.values()))
        await footprint.record(host, resolved_cell, label=label)
        try:
            for directory in named:
                await make_dir(host, resolved_cell, directory, label=label)
            for where, tag in ((home, b"g"), (named[0], b"d")):
                await place_on_host(
                    host,
                    resolved_cell,
                    where / names["name-get"],
                    placed_bytes(token, tag),
                    label=label,
                )
            with parts.bounded("name-put"):
                put = await host.put(source, Path(other))
                await assert_refused_and_nothing_landed(
                    put,
                    absent_paths=named_places(footprint, names["name-put"]),
                    host=host,
                    resolved=resolved_cell,
                    label=f"{label}: put to {other}",
                )
            with parts.bounded("name-get"):
                named_get = await host.get(Path(other) / names["name-get"], got)
                assert_get_refused(named_get, got, f"{label}: get of {other}/{names['name-get']}")
        finally:
            await footprint.clean(host, resolved_cell, everywhere)
        with parts.bounded("left-clean"):
            await footprint.assert_clean(host, resolved_cell, everywhere, label=label)
    parts.finish()


@pytest.mark.positive_control("transfer-path-named-home")
async def test_control_a_named_home_that_lands_is_refused(
    resolved_cell: ResolvedCell, remote_scratch: Path, tmp_path: Path, worker_id: str
) -> None:
    """The refusal's judges, put and get, refuse a failure that left a file, and a success.

    A failure while the file is at any one of the places the contract looks at, and at no
    other, must be refused, for each in turn; a success with nothing there must be refused; a
    failure with nothing there must pass.
    """
    cell = resolved_cell.cell
    label = str(cell)
    words = resolved_cell.vocabulary
    other = named_home(worker_id, token := run_token())
    name = use_name(SUFFIXES, worker_id, token, "tilde-name-control")
    got = fresh_dir(tmp_path, "got-control")
    placed = placed_bytes(token)
    failure = Result(status=Status.Error, msg="refused")
    success = Result(status=Status.Success)

    async with resolved_cell.open_host() as host:
        home = await login_home(host, resolved_cell, label=label)
        named = [place / other for place in (home, remote_scratch)]
        sub = use_name(SUFFIXES, worker_id, token, "tilde-sub-dir")
        footprint = _Footprint(home, remote_scratch, sub, named=named)
        places = named_places(footprint, name)
        await footprint.record(host, resolved_cell, label=label)

        async def judge(result: Result) -> None:
            await assert_refused_and_nothing_landed(
                result, absent_paths=places, host=host, resolved=resolved_cell, label=label
            )

        try:
            for directory in named:
                await make_dir(host, resolved_cell, directory, label=label)
            for landed in places:
                await place_on_host(host, resolved_cell, landed, placed, label=label)
                await assert_refused_because(
                    partial(judge, failure), f"left a file at {landed}", label
                )
                cleared = await remove_landed(host, words, Path(landed))
                assert_bed_left_clean(cleared, Path(landed), cell, words)
            await assert_refused_because(partial(judge, success), "reported success", label)
            await judge(failure)
        finally:
            await footprint.clean(host, resolved_cell, places)
        await footprint.assert_clean(host, resolved_cell, places, label=label)

    fetched = got / name
    fetched.write_bytes(placed)
    await assert_refused_because(partial(assert_get_refused, failure, got, label), name, label)
    fetched.unlink()
    await assert_refused_because(
        partial(assert_get_refused, success, got, label), "reported success", label
    )
    assert_get_refused(failure, got, label)


# --------------------------------------------------------------------------
# transfer-path-semicolon
# --------------------------------------------------------------------------


async def assert_no_canary(
    host: BaseHost, resolved: ResolvedCell, *, places: "Sequence[PurePath]", label: str
) -> None:
    """No file is at any of *places*: nothing after a ``;`` ran."""
    for place in places:
        assert await absent_on_host(host, resolved, place), (
            f"{label}: {place} exists, so the text after a `;` in a name ran as a command"
        )


@pytest.mark.observable(
    "whether put() and get() over `{cell.transfer}` of a name with a `;` move one file of "
    "exactly that name, and whether the text after the `;` runs"
)
async def test_a_semicolon_is_part_of_the_name(
    resolved_cell: ResolvedCell, remote_scratch: Path, tmp_path: Path, worker_id: str
) -> None:
    """A ``;`` in a name is part of the name, and nothing after it runs."""
    label = str(resolved_cell.cell)
    token = run_token()
    put_name, put_half, put_canary = semicolon_names(worker_id, token, "put")
    get_name, get_half, get_canary = semicolon_names(worker_id, token, "get")
    placed = placed_bytes(token)
    source = local_source(tmp_path / "source", put_name, PAYLOAD)
    got = fresh_dir(tmp_path, "got")
    parts = Parts(label, asked_parts(resolved_cell, "test_a_semicolon_is_part_of_the_name"))

    async with resolved_cell.open_host() as host:
        home = await login_home(host, resolved_cell, label=label)
        put_canaries = [place / put_canary for place in (home, remote_scratch)]
        get_canaries = [place / get_canary for place in (home, remote_scratch)]
        everywhere = [
            *(remote_scratch / name for name in (put_name, put_half, get_name, get_half)),
            *put_canaries,
            *get_canaries,
        ]
        try:
            await place_on_host(host, resolved_cell, remote_scratch / get_name, placed, label=label)
            with parts.bounded("put"):
                assert_ok(await host.put(source, remote_scratch), "put", label)
                await assert_landed_only_here(
                    host,
                    resolved_cell,
                    here=remote_scratch / put_name,
                    absent=[remote_scratch / put_half],
                    source_md5=md5_of(PAYLOAD),
                    label=label,
                )
            with parts.bounded("put-canary"):
                await assert_no_canary(host, resolved_cell, places=put_canaries, label=label)
            with parts.bounded("get"):
                assert_ok(await host.get(remote_scratch / get_name, got), "get", label)
                assert_holds_only(got, [get_name], label)
                assert_got(local=got / get_name, placed=placed, label=label)
            with parts.bounded("get-canary"):
                await assert_no_canary(host, resolved_cell, places=get_canaries, label=label)
        finally:
            await remove_all(host, resolved_cell, everywhere)
        with parts.bounded("left-clean"):
            await assert_all_absent(host, resolved_cell, everywhere, label=label)
    parts.finish()


@pytest.mark.positive_control("transfer-path-semicolon")
async def test_control_a_canary_created_is_refused(
    resolved_cell: ResolvedCell, remote_scratch: Path, tmp_path: Path, worker_id: str
) -> None:
    """The canary judge passes with no canary and refuses an empty one in the home or in scratch.

    The canary a split name makes is an empty file, so the control plants one.
    """
    cell = resolved_cell.cell
    label = str(cell)
    words = resolved_cell.vocabulary
    token = run_token()
    _, _, canary = semicolon_names(worker_id, token, "control")

    async with resolved_cell.open_host() as host:
        home = await login_home(host, resolved_cell, label=label)
        places = [home / canary, remote_scratch / canary]

        async def judge() -> None:
            await assert_no_canary(host, resolved_cell, places=places, label=label)

        refused: "dict[PurePath, bool]" = {}
        try:
            await judge()
            for place in places:
                await place_empty_file(host, resolved_cell, place, label=label)
                refused[place] = await refuses(judge)
                cleared = await remove_landed(host, words, Path(place))
                assert_bed_left_clean(cleared, Path(place), cell, words)
            await judge()
        finally:
            await remove_all(host, resolved_cell, places)
        left = await files_left(host, resolved_cell, places)

    missed = [str(place) for place, was_refused in refused.items() if not was_refused]
    assert not missed, f"{label}: with a canary at {missed}, the judge saw nothing run"
    assert not left, f"{label}: the control left {[str(path) for path in left]} on the host"
