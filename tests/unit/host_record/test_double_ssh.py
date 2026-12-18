"""The ssh double's transfers: the sftp client and ``asyncssh.scp``, as the connection's account."""

import pytest

from ._files import ROOT
from ._generate import name_world_secrets
from ._ledger import Ledger
from ._record import Recorder, register_core_steps
from .double_ssh import SshDouble, register_transfer_steps
from .scenarios_ssh import LOGIN, OWN, PASSWORDS, build_world

DATA = b"the bytes of one file\n"


def _double() -> SshDouble:
    register_core_steps()
    register_transfer_steps()
    world = build_world("base")
    ledger = Ledger()
    recorder = Recorder(ledger)
    name_world_secrets(recorder, world)
    return SshDouble(world, recorder, ledger)


async def _connect(double: SshDouble, account: str):
    return await double.connect(double.world.address, username=account, password=PASSWORDS[account])


def _local(tmp_path, name: str = "file.bin", mode: int = 0o644):
    source = tmp_path / "out" / name
    source.parent.mkdir()
    source.write_bytes(DATA)
    source.chmod(mode)
    return source


@pytest.mark.asyncio
@pytest.mark.parametrize("account", [LOGIN, OWN])
async def test_an_sftp_put_moves_the_bytes_and_sets_the_owner(tmp_path, account):
    double = _double()
    conn = await _connect(double, account)
    sftp = await conn.start_sftp_client()
    source = _local(tmp_path)
    await sftp.put(str(source), "/tmp/file.bin", block_size=16384, progress_handler=None)
    node = double.world.files.stat(ROOT, "/tmp/file.bin")
    who = double.world.accounts[account]
    assert (node.data, node.uid, node.gid, node.mode) == (DATA, who.uid, who.gid, 0o644)
    assert not double.ledger.faults


@pytest.mark.asyncio
async def test_an_sftp_put_into_a_directory_the_account_may_not_write_is_denied(tmp_path):
    from otto.host._asyncssh import asyncssh

    double = _double()
    sftp = await (await _connect(double, LOGIN)).start_sftp_client()
    with pytest.raises(asyncssh.SFTPPermissionDenied) as caught:
        await sftp.put(str(_local(tmp_path)), "/home/bob/file.bin", block_size=16384)
    assert caught.value.reason == "Permission denied"
    assert "/home/bob/file.bin" not in double.world.files.nodes


@pytest.mark.asyncio
async def test_an_scp_get_of_a_file_the_account_may_not_read_is_denied_and_writes_nothing_locally(
    tmp_path,
):
    from otto.host._asyncssh import asyncssh

    double = _double()
    double.world.files.add("/tmp/secret", "f", 0, 0, 0o600, b"root's own")
    conn = await _connect(double, LOGIN)
    into = tmp_path / "in"
    into.mkdir()
    with pytest.raises(asyncssh.SFTPFailure) as caught:
        await double.scp(
            (conn, "/tmp/secret"),
            into,
            preserve=False,
            recurse=True,
            block_size=16384,
            progress_handler=None,
        )
    assert caught.value.reason == "scp: /tmp/secret: Permission denied"
    assert caught.value.code == asyncssh.sftp.FX_FAILURE
    assert list(into.iterdir()) == []
    assert not double.ledger.faults


@pytest.mark.asyncio
async def test_an_scp_put_lands_as_the_account_with_the_source_mode_less_the_umask(tmp_path):
    double = _double()
    conn = await _connect(double, OWN)
    source = _local(tmp_path, mode=0o777)
    await double.scp(
        str(source),
        (conn, "/tmp"),
        preserve=False,
        recurse=True,
        block_size=16384,
        progress_handler=None,
    )
    node = double.world.files.stat(ROOT, "/tmp/file.bin")
    assert (node.data, node.uid, node.mode) == (DATA, 1001, 0o755)


@pytest.mark.asyncio
async def test_an_scp_put_onto_a_file_keeps_its_owner_and_mode(tmp_path):
    """In a world-writable directory that is not sticky, the mode bits alone decide."""
    double = _double()
    files = double.world.files
    files.add("/srv", "d", 0, 0, 0o755)
    files.add("/srv/drop", "d", 0, 0, 0o777)
    files.add("/srv/drop/file.bin", "f", 1000, 1000, 0o666, b"old")
    conn = await _connect(double, OWN)
    await double.scp(
        str(_local(tmp_path)),
        (conn, "/srv/drop"),
        preserve=False,
        recurse=True,
        block_size=16384,
        progress_handler=None,
    )
    node = files.stat(ROOT, "/srv/drop/file.bin")
    assert (node.data, node.uid, node.mode) == (DATA, 1000, 0o666)


@pytest.mark.asyncio
async def test_an_scp_put_onto_another_users_file_in_sticky_tmp_is_refused(tmp_path):
    """``fs.protected_regular``: an ``O_CREAT`` open of a file the opener does not own, in a
    world-writable sticky directory it does not own either, is EACCES whatever the mode.
    OpenSSH's sink opens ``O_WRONLY|O_CREAT`` (observed with strace of ``scp -t``)."""
    from otto.host._asyncssh import asyncssh

    double = _double()
    double.world.files.add("/tmp/file.bin", "f", 1000, 1000, 0o666, b"old")
    conn = await _connect(double, OWN)
    with pytest.raises(asyncssh.SFTPFailure) as caught:
        await double.scp(
            str(_local(tmp_path)),
            (conn, "/tmp"),
            preserve=False,
            recurse=True,
            block_size=16384,
            progress_handler=None,
        )
    assert caught.value.reason == "scp: /tmp/file.bin: Permission denied"
    assert double.world.files.stat(ROOT, "/tmp/file.bin").data == b"old"


@pytest.mark.asyncio
async def test_an_sftp_put_onto_another_users_file_in_sticky_tmp_is_refused(tmp_path):
    """The same ``fs.protected_regular`` refusal for sftp's ``wb`` open (FXF_CREAT, which
    sftp-server opens as O_CREAT: answer not verified)."""
    from otto.host._asyncssh import asyncssh

    double = _double()
    double.world.files.add("/tmp/file.bin", "f", 1000, 1000, 0o666, b"old")
    sftp = await (await _connect(double, OWN)).start_sftp_client()
    with pytest.raises(asyncssh.SFTPPermissionDenied) as caught:
        await sftp.put(str(_local(tmp_path)), "/tmp", block_size=16384)
    assert caught.value.reason == "Permission denied"
    assert double.world.files.stat(ROOT, "/tmp/file.bin").data == b"old"


@pytest.mark.asyncio
async def test_an_sftp_put_onto_a_directory_is_the_servers_failure(tmp_path):
    from otto.host._asyncssh import asyncssh

    double = _double()
    double.world.files.add("/tmp/drop", "d", 1001, 1001, 0o755)
    double.world.files.add("/tmp/drop/file.bin", "d", 1001, 1001, 0o755)
    sftp = await (await _connect(double, OWN)).start_sftp_client()
    with pytest.raises(asyncssh.SFTPFailure) as caught:
        await sftp.put(str(_local(tmp_path)), "/tmp/drop", block_size=16384)
    assert caught.value.reason == "Failure"


@pytest.mark.asyncio
async def test_an_scp_put_onto_a_directory_is_is_a_directory(tmp_path):
    from otto.host._asyncssh import asyncssh

    double = _double()
    double.world.files.add("/tmp/drop", "d", 1001, 1001, 0o755)
    double.world.files.add("/tmp/drop/file.bin", "d", 1001, 1001, 0o755)
    conn = await _connect(double, OWN)
    with pytest.raises(asyncssh.SFTPFailure) as caught:
        await double.scp(
            str(_local(tmp_path)),
            (conn, "/tmp/drop"),
            preserve=False,
            recurse=True,
            block_size=16384,
            progress_handler=None,
        )
    assert caught.value.reason == "scp: /tmp/drop/file.bin: Is a directory"


@pytest.mark.asyncio
async def test_an_unmodelled_transfer_keyword_is_a_fault(tmp_path):
    from ._ledger import HarnessFault

    double = _double()
    sftp = await (await _connect(double, LOGIN)).start_sftp_client()
    with pytest.raises(HarnessFault):
        await sftp.put(str(_local(tmp_path)), "/tmp/x", preserve=True)
    assert double.ledger.faults


# --- the recipes: on every scenario they are made for, put or get and nothing else ---


class _RecordingHost:
    """Answers only what a transfer recipe may use: ``put``, ``get``, ``as_user`` (a block's
    setup) and the ``default_dest_dir`` option. Anything else read of it fails the test."""

    def __init__(self) -> None:
        self.__dict__["verbs"] = []
        self.__dict__["default_dest_dir"] = None

    async def put(self, *args, **options):
        return self._verb("put", args, options)

    async def get(self, *args, **options):
        return self._verb("get", args, options)

    def _verb(self, name, args, options):
        from otto.result import Result
        from otto.utils import Status

        self.verbs.append((name, sorted(options)))
        return Result(status=Status.Success, value={})

    def as_user(self, *, user, password=None):
        import contextlib

        @contextlib.asynccontextmanager
        async def block():
            yield self

        return block()

    def __getattr__(self, name):
        raise AssertionError(f"a transfer recipe read host.{name}")


def _transfer_calls():
    from .calls_transfer import calls
    from .scenarios import scenarios

    for scenario in scenarios().values():
        for call in calls(scenario):
            if call.run is not None:
                yield pytest.param(scenario, call, id=f"{scenario.id}:{call.id}")


@pytest.mark.asyncio
@pytest.mark.parametrize(("scenario", "call"), list(_transfer_calls()))
async def test_a_transfer_recipe_calls_its_verb_once_and_nothing_else(
    scenario, call, tmp_path, monkeypatch
):
    from . import double_local, double_ssh
    from ._outcome import Transfer

    world = scenario.build_world(scenario.kind(call.kind).variant if call.kind else "base")

    class _Double:
        pass

    double = _Double()
    double.world = world
    monkeypatch.setattr(double_ssh, "_CURRENT", double)
    monkeypatch.setattr(double_local, "_IN_CALL", True)
    monkeypatch.setattr(double_local, "_DIRS", [tmp_path])
    host = _RecordingHost()
    kind = scenario.kind(call.kind) if call.kind else None
    returned = await call.run(host, scenario, kind)
    assert isinstance(returned, Transfer)
    assert [verb for verb, _options in host.verbs] == [call.verb]
    assert call.per_backend


def _offered(scenario_id: str) -> dict[str, set[tuple[str, str, str]]]:
    """By backend, each login a transfer row's live steps hold: (step, account, credential).

    An ssh connect (made or refused) and an ftp ``PASS`` (accepted or refused) are logins.
    """
    from ._store import committed_records

    record = committed_records()[scenario_id]
    offered: dict[str, set[tuple[str, str, str]]] = {}
    for call in record["calls"]:
        if call["verb"] not in ("put", "get"):
            continue
        logins = offered.setdefault(call["backend"], set())
        for key in (v for v in call["live"].values() if isinstance(v, str)):
            for ref in record["sequences"].get(key, []):
                step = record["steps"].get(ref, {})
                name = step.get("step")
                if name == "ftp" and step.get("command") == "PASS":
                    name = "ftp PASS"
                elif name not in ("ssh-connect", "ssh-refused"):
                    continue
                logins.add((name, step["account"], step["credential"]))
    return offered


def test_a_first_credential_scoped_to_ftp_is_offered_over_ftp_and_nowhere_else():
    """The scenario's first credential is ``ftpuser``'s, scoped to ftp. Read from the put and
    get rows' own login steps: every ftp ``PASS`` carries ``ftpuser`` (the session's login is
    never offered over ftp), and over scp, sftp, shell and nc the logins are exactly the base
    scenario's (``ftpuser`` is never offered over ssh)."""
    base = _offered("unix-ssh")
    first = _offered("unix-ssh-transfer-credential-first")
    passes = {login for login in first["ftp"] if login[0] == "ftp PASS"}
    assert passes == {("ftp PASS", "ftpuser", "ftpuser")}
    assert not [login for login in first["ftp"] if login[0] != "ftp PASS" and "ftpuser" in login]
    for backend in ("scp", "sftp", "shell", "nc"):
        assert first[backend] == base[backend], backend
        assert not [login for login in first[backend] if "ftpuser" in login], backend


def test_the_transfer_recipes_import_nothing_of_otto():
    """``calls_transfer`` reaches otto only through the host it is handed: no import of
    ``otto`` anywhere in the module, function-local ones included. Its limit: it reads this
    module's own import statements only, so an otto name re-exported by a harness module it
    imports is not followed."""
    import ast
    import inspect

    from . import calls_transfer

    tree = ast.parse(inspect.getsource(calls_transfer))
    named = [
        name
        for node in ast.walk(tree)
        for name in (
            [node.module or ""]
            if isinstance(node, ast.ImportFrom)
            else [alias.name for alias in node.names]
            if isinstance(node, ast.Import)
            else []
        )
    ]
    assert named, "the walk found no import at all"
    assert [n for n in named if n.split(".")[0] == "otto"] == []


def test_transfer_roles_are_resolved_once_per_batch_from_its_own_kinds(monkeypatch):
    from dataclasses import replace

    from . import calls_command
    from .calls_transfer import calls
    from .scenarios import scenarios

    scenario = scenarios()["unix-ssh"]
    seen = []
    original = calls_command.kind_facts

    def observe(host, kind):
        seen.append(kind)
        return original(host, kind)

    monkeypatch.setattr(calls_command, "kind_facts", observe)
    made = {c.id for c in calls(scenario) if c.run is not None}
    assert seen == calls_command.user_kinds(scenario)
    assert "put-user-no-credential-mode" in made
    changed = replace(scenario, kinds=())
    assert "put-user-no-credential-mode" not in {c.id for c in calls(changed) if c.run is not None}


def test_a_device_gets_the_transfers_its_facts_allow():
    """A device has the calls a unix host has that name no kind of user, but for the rows
    whose setup needs a fact it lacks (another owner's file: no owners), plus a put outside
    its mount (a fact unix lacks); its one kind is named on a put and a get."""
    from .calls_transfer import calls
    from .scenarios import scenarios

    every = scenarios()
    unix = {
        c.id
        for c in calls(every["unix-telnet"])
        if c.kind is None and c.block is None and c.not_made is None
    }
    device = {c.id for c in calls(every["embedded-telnet"]) if c.not_made is None}
    kinds = {
        f"{verb}-{form}-named-user{password}"
        for verb in ("put", "get")
        for form, password in (("user", ""), ("in-as-user", ""), ("in-as-user", "-password"))
    }
    assert device == {i for i in unix if "onto-other" not in i} | {"put-outside-mount"} | kinds
