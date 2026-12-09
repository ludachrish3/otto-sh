"""The ftp double: aioftp's client and otto's ftp code against the modelled server."""

import pytest

from . import _install
from ._files import ROOT
from ._generate import name_world_secrets
from ._ledger import HarnessFault, Ledger
from ._record import Recorder, register_core_steps
from ._world import FtpServer

DATA = b"the bytes of one file\n"


@pytest.fixture(autouse=True)
def _ftp_installed(monkeypatch):
    """The ftp double among the installed doubles, whether or not it is registered yet."""
    if "double_ftp" not in _install.DOUBLE_MODULES:
        monkeypatch.setattr(_install, "DOUBLE_MODULES", (*_install.DOUBLE_MODULES, "double_ftp"))


def _telnet_world():
    from .scenarios_line import build_telnet_world

    return build_telnet_world("base")


def _ssh_world(ftp_login: str):
    """An ssh host that also runs an ftp server; *ftp_login* has an ftp password of its own."""
    from ._world import Account
    from .scenarios_ssh import build_world

    world = build_world("base")
    if ftp_login not in world.accounts:
        uid = 1100
        world.accounts[ftp_login] = Account(ftp_login, uid, uid, f"/home/{ftp_login}", "/bin/sh")
        world.files.add(f"/home/{ftp_login}", "d", uid, uid, 0o755)
    world.ftp = FtpServer()
    world.passwords[(ftp_login, "ftp")] = f"{ftp_login}-ftp-pw-5k1q"
    return world


def _recorder(world):
    register_core_steps()
    ledger = Ledger()
    recorder = Recorder(ledger)
    name_world_secrets(recorder, world)
    return recorder, ledger


def _steps(recorder, name="ftp"):
    return [(s.get("command"), s.get("reply")) for s in recorder.outside if s["step"] == name]


async def _client(user, password, address=None):
    """A client logged in to the world's server, dialled at *address* (the host's by default)."""
    import aioftp

    from .double_ftp import FTP_PORT, current

    client = aioftp.Client()
    await client.connect(address or current().world.address, FTP_PORT)
    await client.login(user, password)
    return client


async def _stor(client, path, data):
    from otto.host.transfer.ftp import _open_transfer_stream

    async with await _open_transfer_stream(client, f"STOR {path}") as stream:
        await stream.write(data)


async def _retr(client, path):
    from otto.host.transfer.ftp import _open_transfer_stream

    out = b""
    async with await _open_transfer_stream(client, f"RETR {path}") as stream:
        async for block in stream.iter_by_block():
            out += block
    return out


@pytest.mark.asyncio
@pytest.mark.parametrize("account", ["alice", "bob"])
async def test_an_ftp_put_lands_the_bytes_as_the_ftp_account(account):
    from .scenarios_line import _PASSWORDS

    world = _telnet_world()
    recorder, ledger = _recorder(world)
    with _install.installed(world, recorder, ledger):
        client = await _client(account, _PASSWORDS[account])
        await _stor(client, "/tmp/file.bin", DATA)
        await client.quit()
    node = world.files.stat(ROOT, "/tmp/file.bin")
    who = world.accounts[account]
    assert (node.data, node.uid, node.gid, node.mode) == (DATA, who.uid, who.gid, 0o600)
    assert _steps(recorder)[-4:] == [
        ("EPSV", "229"),
        ("STOR /tmp/file.bin", "150"),
        ("STOR /tmp/file.bin", "226"),
        ("QUIT", "221"),
    ]
    assert not ledger.faults
    assert all(_PASSWORDS[account] not in repr(s) for s in recorder.outside)


@pytest.mark.asyncio
async def test_a_relative_ftp_path_is_taken_from_the_login_directory():
    from .scenarios_line import _PASSWORDS

    world = _telnet_world()
    recorder, ledger = _recorder(world)
    with _install.installed(world, recorder, ledger):
        client = await _client("alice", _PASSWORDS["alice"])
        await _stor(client, "file.bin", DATA)
        client.close()
    assert world.files.stat(ROOT, "/home/alice/file.bin").data == DATA
    assert not ledger.faults


@pytest.mark.asyncio
async def test_a_get_of_a_file_the_account_may_not_read_is_denied():
    import aioftp

    from .scenarios_line import _PASSWORDS

    world = _telnet_world()
    world.files.add("/tmp/secret", "f", 0, 0, 0o600, b"root's own")
    recorder, ledger = _recorder(world)
    with _install.installed(world, recorder, ledger):
        client = await _client("alice", _PASSWORDS["alice"])
        with pytest.raises(aioftp.StatusCodeError) as caught:
            await _retr(client, "/tmp/secret")
        # The refused command's reply was read; the connection still answers.
        world.files.add("/tmp/open", "f", 0, 0, 0o644, DATA)
        assert await _retr(client, "/tmp/open") == DATA
        await client.quit()
    assert caught.value.received_codes[-1] == "550"
    assert ("RETR /tmp/secret", "550") in _steps(recorder)
    assert not ledger.faults


@pytest.mark.asyncio
async def test_a_put_onto_another_users_file_in_sticky_tmp_is_refused():
    import aioftp

    from .scenarios_line import _PASSWORDS

    world = _telnet_world()
    world.files.add("/tmp/file.bin", "f", 1001, 1001, 0o666, b"theirs")
    recorder, ledger = _recorder(world)
    with _install.installed(world, recorder, ledger):
        client = await _client("alice", _PASSWORDS["alice"])
        with pytest.raises(aioftp.StatusCodeError) as caught:
            await _stor(client, "/tmp/file.bin", DATA)
    assert caught.value.received_codes[-1] == "553"
    assert world.files.stat(ROOT, "/tmp/file.bin").data == b"theirs"
    assert not ledger.faults


@pytest.mark.asyncio
async def test_a_wrong_password_is_refused_with_530_and_named_nowhere():
    import aioftp

    world = _telnet_world()
    recorder, ledger = _recorder(world)
    recorder.name_secret("not-alices-pw-2z8m", "wrong")
    with (
        _install.installed(world, recorder, ledger),
        pytest.raises(aioftp.StatusCodeError) as caught,
    ):
        await _client("alice", "not-alices-pw-2z8m")
    assert caught.value.received_codes[-1] == "530"
    passes = [s for s in recorder.outside if s.get("command") == "PASS"]
    assert passes == [
        {
            "step": "ftp",
            "channel": "f1",
            "command": "PASS",
            "reply": "530",
            "account": "alice",
            "credential": "wrong",
        }
    ]
    assert not ledger.faults


@pytest.mark.asyncio
async def test_an_unmodelled_command_is_a_fault():
    from .scenarios_line import _PASSWORDS

    world = _telnet_world()
    recorder, ledger = _recorder(world)
    with _install.installed(world, recorder, ledger):
        client = await _client("alice", _PASSWORDS["alice"])
        with pytest.raises(HarnessFault):
            await client.command("MLSD /tmp", "1xx")
    assert ledger.faults


@pytest.mark.asyncio
async def test_a_host_with_no_ftp_server_refuses_the_connection():
    world = _telnet_world()
    world.ftp = None
    recorder, ledger = _recorder(world)
    with _install.installed(world, recorder, ledger), pytest.raises(ConnectionRefusedError):
        await _client("alice", "x")
    assert not ledger.faults


def test_every_patch_of_the_ftp_double_is_restored():
    import asyncio

    import aioftp

    original = aioftp.Client.__dict__.get("_open_connection")
    world = _telnet_world()

    async def go():
        recorder, ledger = _recorder(world)
        with _install.installed(world, recorder, ledger):
            assert aioftp.Client.__dict__.get("_open_connection") is not original

    asyncio.run(go())
    assert aioftp.Client.__dict__.get("_open_connection") is original


# --- through a hop: control and data ride the ssh connection double ---


class _Hop:
    """A stand-in for otto's ``_SshHopTransport``: ``get_tunnel`` is a connection of the ssh
    double; ``forward_port`` (a local listener in the product, ``conn.forward_local_port``,
    which the ssh double does not model) is the ftp double's :meth:`forward`."""

    def __init__(self, account, password):
        self.account, self.password = account, password
        self.conn = None

    async def get_tunnel(self):
        from .double_ssh import current

        if self.conn is None:
            # The ssh double models one host: the stand-in's tunnel is a connection to it.
            double = current()
            self.conn = await double.connect(
                double.world.address, username=self.account, password=self.password
            )
        return self.conn

    async def forward_port(self, dest_host, *, dest_port):
        from .double_ftp import current

        return current().forward(dest_host, dest_port)

    def unforward_port(self, dest_host, *, dest_port):
        pass

    async def close(self):
        if self.conn is not None:
            self.conn.close()

    def abort(self):
        pass


async def _hop_put_and_get(world, ftp_login, recorder, ledger):
    """otto's ``ConnectionManager.ftp()`` through a hop, then otto's ftp put and get."""
    from pathlib import Path, PurePosixPath

    from otto.host.connections import ConnectionManager
    from otto.host.login_proxy import Cred
    from otto.host.transfer.ftp import _FtpFileTransfer

    from .double_local import local_dir
    from .scenarios_ssh import LOGIN, PASSWORDS

    creds = [
        Cred(login=ftp_login, password=world.passwords[(ftp_login, "ftp")], protocols=["ftp"]),
        Cred(login=LOGIN, password=PASSWORDS[LOGIN]),
    ]
    manager = ConnectionManager(
        ip=world.address,
        creds=creds,
        term="ssh",
        name="box",
        hop=_Hop(LOGIN, PASSWORDS[LOGIN]),
        host_id="box",
    )

    async def no_exec(*args, **kwargs):
        raise AssertionError("an ftp transfer ran a command")

    backend = _FtpFileTransfer(connections=manager, name="box", exec_cmd=no_exec)
    source = Path(local_dir()) / "file.bin"
    source.write_bytes(DATA)
    put = await backend.run_put([source], PurePosixPath("/tmp"), progress_factory=None)
    into = Path(local_dir()) / "in"
    into.mkdir()
    got = await backend.run_get([PurePosixPath("/tmp/file.bin")], into, progress_factory=None)
    await manager.close()
    return put, got, (into / "file.bin").read_bytes()


@pytest.mark.asyncio
@pytest.mark.parametrize("ftp_login", ["alice", "ftpuser"])
async def test_a_tunnelled_ftp_transfer_goes_through_the_ssh_double(
    ftp_login, tmp_path, monkeypatch
):
    from . import double_local

    monkeypatch.setattr(double_local, "_IN_CALL", True)
    monkeypatch.setattr(double_local, "_DIRS", [tmp_path])
    world = _ssh_world(ftp_login)
    recorder, ledger = _recorder(world)
    with _install.installed(world, recorder, ledger):
        put, got, fetched = await _hop_put_and_get(world, ftp_login, recorder, ledger)
    assert not ledger.faults, ledger.faults
    assert all(r.status.name == "Success" for r in (*put.values(), *got.values()))
    node = world.files.stat(ROOT, "/tmp/file.bin")
    assert (node.data, node.uid) == (DATA, world.accounts[ftp_login].uid)
    assert fetched == DATA
    forwards = [s for s in recorder.outside if s["step"] == "ssh-forward"]
    assert [s["to"] for s in forwards] == [f"{world.address}:40000", f"{world.address}:40001"]
    logins = [s for s in recorder.outside if s.get("command") == "PASS"]
    assert [(s["account"], s["reply"]) for s in logins] == [(ftp_login, "230")]


# --- the server's facts: World.ftp and World.address ---


async def _put_as_alice(world, path):
    from .scenarios_line import _PASSWORDS

    recorder, ledger = _recorder(world)
    with _install.installed(world, recorder, ledger):
        client = await _client("alice", _PASSWORDS["alice"])
        await _stor(client, path, DATA)
        client.close()
    assert not ledger.faults
    return world


@pytest.mark.asyncio
async def test_the_servers_umask_sets_a_new_files_mode():
    world = _telnet_world()
    world.ftp = FtpServer(umask=0o022)
    await _put_as_alice(world, "/tmp/file.bin")
    assert world.files.stat(ROOT, "/tmp/file.bin").mode == 0o644


@pytest.mark.asyncio
async def test_a_login_in_the_servers_root_takes_a_relative_path_from_there():
    world = _telnet_world()
    world.ftp = FtpServer(login_dir="root")
    world.files.add("/file.bin", "f", 1000, 1000, 0o600)  # writable by alice at "/"
    await _put_as_alice(world, "file.bin")
    assert world.files.stat(ROOT, "/file.bin").data == DATA
    assert "/home/alice/file.bin" not in world.files.nodes


@pytest.mark.asyncio
async def test_a_chroot_confines_every_path_to_the_servers_root():
    world = _telnet_world()
    world.ftp = FtpServer(root="/home/alice", chroot=True)
    world.files.add("/home/file.bin", "f", 1000, 1000, 0o600, b"outside")
    await _put_as_alice(world, "../file.bin")  # from the login's "/": never above it
    assert world.files.stat(ROOT, "/home/alice/file.bin").data == DATA
    assert world.files.stat(ROOT, "/home/file.bin").data == b"outside"


@pytest.mark.asyncio
async def test_a_chrooted_absolute_path_lands_under_the_root():
    world = _telnet_world()
    world.ftp = FtpServer(root="/home/alice", chroot=True)
    await _put_as_alice(world, "/file.bin")
    assert world.files.stat(ROOT, "/home/alice/file.bin").data == DATA
    assert "/file.bin" not in world.files.nodes


OTHER_ADDRESS = "an address that is not the host's"
"""What a dial names when it is not the world's address (no real host has this name)."""


@pytest.mark.asyncio
@pytest.mark.parametrize("dialled", ["other", "address-less world"])
async def test_a_dial_to_another_address_than_the_hosts_is_a_fault(dialled):
    world = _telnet_world()
    target = OTHER_ADDRESS if dialled == "other" else world.address
    if dialled != "other":
        world.address = None  # None matches nothing, the host's own former address included
    recorder, ledger = _recorder(world)
    with _install.installed(world, recorder, ledger), pytest.raises(HarnessFault):
        await _client("alice", "x", target)
    assert ledger.faults


@pytest.mark.asyncio
@pytest.mark.parametrize("dialled", ["other", "address-less world"])
async def test_a_forward_to_another_address_than_the_hosts_is_a_fault(dialled):
    from .double_ftp import FTP_PORT, current

    world = _telnet_world()
    target = OTHER_ADDRESS if dialled == "other" else world.address
    if dialled != "other":
        world.address = None
    recorder, ledger = _recorder(world)
    with _install.installed(world, recorder, ledger), pytest.raises(HarnessFault):
        current().forward(target, FTP_PORT)
    assert ledger.faults
