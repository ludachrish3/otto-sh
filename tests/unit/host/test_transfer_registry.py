"""Unified transfer backend registry + create seam + applicability (WS#4)."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from otto.host import transfer as xfer_mod
from otto.host.options import NcOptions, ScpOptions, UserlandOptions
from otto.host.transfer import (
    TRANSFER_BACKENDS,
    BaseFileTransfer,
    NcFileTransfer,
    ProgressGranularity,
    ScpFileTransfer,
    SftpFileTransfer,
    TransferConstructionError,
    TransferContext,
    build_transfer_backend,
    register_transfer_backend,
)
from otto.host.transfer.ftp import _FtpFileTransfer
from otto.host.userland import Userland
from otto.registry import Ref, class_backend


def _ctx(**overrides: object) -> TransferContext:
    """A :class:`TransferContext` carrying what any built-in backend needs.

    The union of the unix fields the built-ins read, so one helper builds a ctx
    that ``NcFileTransfer.create``, ``ScpFileTransfer.create`` and
    ``SftpFileTransfer.create`` all accept. *overrides* replace individual
    fields (e.g. a non-default :class:`~otto.host.options.ScpOptions`).
    """
    fields: dict[str, object] = {
        "transfer": "nc",
        "host_name": "h1",
        "connections": MagicMock(),
        "nc_options": NcOptions(),
        "scp_options": ScpOptions(),
        "get_local_ip": lambda: "1.2.3.4",
        "exec_cmd": AsyncMock(),
        "max_filename_len": 255,
        "userland": Userland(UserlandOptions(), AsyncMock()),
    }
    fields.update(overrides)
    return TransferContext(**fields)  # type: ignore[arg-type]


def _cls(name: str) -> type[BaseFileTransfer]:
    """The class registered under *name*, resolved."""
    return TRANSFER_BACKENDS.get(name).cls


@pytest.fixture(autouse=True)
def _isolate_transfer_registry():
    """Unregister any test-added transfer backend after each test."""
    before = set(xfer_mod.TRANSFER_BACKENDS.names())
    try:
        yield
    finally:
        for name in set(xfer_mod.TRANSFER_BACKENDS.names()) - before:
            xfer_mod.TRANSFER_BACKENDS.unregister(name=name)


class TestBuiltins:
    def test_nc_registered_to_ncfiletransfer(self):
        cls = _cls("nc")
        assert cls is NcFileTransfer
        assert cls.host_families == frozenset({"unix"})

    def test_ftp_registered_to_ftpfiletransfer(self):
        cls = _cls("ftp")
        assert cls is _FtpFileTransfer
        assert cls.host_families == frozenset({"unix"})

    def test_scp_registered_to_scpfiletransfer(self):
        cls = _cls("scp")
        assert cls is ScpFileTransfer
        assert cls.host_families == frozenset({"unix"})

    def test_sftp_registered_to_sftpfiletransfer(self):
        cls = _cls("sftp")
        assert cls is SftpFileTransfer
        assert cls.host_families == frozenset({"unix"})


class TestRegistry:
    def test_unknown_raises_with_known_list(self):
        with pytest.raises(ValueError, match="Unknown transfer backend"):
            build_transfer_backend(name="nope", ctx=_ctx())

    def test_register_rejects_empty_host_families(self):
        class NoFamilies(BaseFileTransfer):
            host_families = frozenset()

            async def run_put(self, *a, **kw):  # pragma: no cover - not invoked
                ...

            async def run_get(self, *a, **kw):  # pragma: no cover - not invoked
                ...

        with pytest.raises(ValueError, match="host_families is empty"):
            register_transfer_backend("bad", NoFamilies)

    def test_register_and_build_custom(self):
        class XmodemTransfer(NcFileTransfer):
            host_families = frozenset({"unix"})

        register_transfer_backend("xmodem", XmodemTransfer)
        assert _cls("xmodem") is XmodemTransfer

    def test_register_rejects_a_backend_without_a_progress_granularity(self):
        class NoPromise(BaseFileTransfer):
            host_families = frozenset({"unix"})

            async def run_put(self, *a, **kw):  # pragma: no cover - not invoked
                ...

            async def run_get(self, *a, **kw):  # pragma: no cover - not invoked
                ...

        with pytest.raises(ValueError, match="progress_granularity is missing"):
            register_transfer_backend("nopromise", NoPromise)

    def test_register_rejects_a_progress_granularity_that_is_not_one(self):
        """A bare int is not a promise -- the refusal checks the TYPE, not the name."""

        class BareInt(BaseFileTransfer):
            host_families = frozenset({"unix"})
            progress_granularity = 8192  # not a ProgressGranularity

            async def run_put(self, *a, **kw):  # pragma: no cover - not invoked
                ...

            async def run_get(self, *a, **kw):  # pragma: no cover - not invoked
                ...

        with pytest.raises(ValueError, match="progress_granularity is missing"):
            register_transfer_backend("bareint", BareInt)

    def test_a_none_arm_without_a_note_cannot_be_declared(self):
        with pytest.raises(ValueError, match="must explain itself in `note`"):
            ProgressGranularity(put=32, get=None)

    def test_a_non_positive_stride_cannot_be_declared(self):
        with pytest.raises(ValueError, match="positive byte count or None"):
            ProgressGranularity(put=0, get=8192)

    def test_every_registered_backend_declares_its_promise(self):
        for name in TRANSFER_BACKENDS.names():
            cls = _cls(name)
            declared = cls.progress_granularity
            assert isinstance(declared, ProgressGranularity), name
            for arm in ("put", "get"):
                if getattr(declared, arm) is None:
                    assert declared.note.strip(), f"{name}.{arm} is None with no note"

    def test_built_in_transfers_declare_whether_they_authenticate(self):
        assert _cls("ftp").authenticates is True
        for name in ("scp", "sftp", "nc", "shell", "console", "tftp"):
            assert _cls(name).authenticates is False, name

    def test_register_rejects_a_non_bool_authenticates(self):
        """A truthy string is not a declaration -- the refusal checks the TYPE."""

        class Stringy(NcFileTransfer):
            host_families = frozenset({"unix"})
            authenticates = "yes"  # not a bool

        with pytest.raises(ValueError, match="authenticates must be a bool"):
            register_transfer_backend("stringy", Stringy)


class TestCreate:
    def test_create_constructs_ncfiletransfer(self):
        """``create`` builds the backend and carries the ctx's userland into it.

        The userland is the seam the listener's hard cap hangs off, and it is
        the only construction input that is silently survivable: drop it and
        the backend still builds, still transfers, and simply stops capping
        its listeners. So the identity is asserted here rather than left to
        the behaviour tests, which all construct the backend directly and
        never exercise this function.
        """
        ctx = _ctx()
        ft = NcFileTransfer.create(ctx)
        assert isinstance(ft, NcFileTransfer)
        assert ft.transfer == "nc"
        assert ft._userland is ctx.userland


def test_public_reexports_available():
    import otto.host as host_pkg

    assert hasattr(host_pkg, "register_term_backend")
    assert hasattr(host_pkg, "register_transfer_backend")
    assert hasattr(host_pkg, "build_transfer_backend")


def test_each_selector_resolves_to_its_own_backend_class():
    from otto.host.transfer import (
        ConsoleFileTransfer,
        NcFileTransfer,
        ScpFileTransfer,
        SftpFileTransfer,
    )
    from otto.host.transfer.ftp import _FtpFileTransfer
    from otto.host.transfer.tftp import _TftpFileTransfer

    assert _cls("scp") is ScpFileTransfer
    assert _cls("sftp") is SftpFileTransfer
    assert _cls("ftp") is _FtpFileTransfer
    assert _cls("nc") is NcFileTransfer
    assert _cls("console") is ConsoleFileTransfer
    assert _cls("tftp") is _TftpFileTransfer


def test_public_import_surface_preserved():
    # Names previously importable from otto.host.transfer still import (sans FileTransfer).
    import otto.host as host_pkg
    from otto.host.transfer import (  # noqa: F401
        TRANSFER_BACKENDS,
        BaseFileTransfer,
        EmbeddedFileTransfer,
        NcListenerCheck,
        NcPortStrategy,
        ProgressGranularity,
        TransferContext,
        TransferProgressFactory,
        TransferProgressHandler,
        build_transfer_backend,
        make_rich_progress_handler,
        make_transfer_progress,
        register_transfer_backend,
        validate_filename_lengths,
    )

    for name in (
        "register_transfer_backend",
        "build_transfer_backend",
        "make_rich_progress_handler",
        "make_transfer_progress",
        "TransferProgressHandler",
        "NcListenerCheck",
        "NcPortStrategy",
        "EmbeddedFileTransfer",
    ):
        assert hasattr(host_pkg, name), name


class TestEmbeddedTransferRegistration:
    def test_console_registered_embedded_only(self):
        from otto.host.transfer import ConsoleFileTransfer, EmbeddedFileTransfer

        cls = _cls("console")
        assert cls is ConsoleFileTransfer
        assert issubclass(cls, EmbeddedFileTransfer)
        assert cls.host_families == frozenset({"embedded"})

    def test_tftp_registered_embedded_only(self):
        from otto.host.transfer import EmbeddedFileTransfer
        from otto.host.transfer.tftp import _TftpFileTransfer

        cls = _cls("tftp")
        assert cls is _TftpFileTransfer
        assert issubclass(cls, EmbeddedFileTransfer)
        assert cls.host_families == frozenset({"embedded"})

    def test_embedded_create_constructs(self):
        from unittest.mock import AsyncMock

        from otto.host.transfer import ConsoleFileTransfer, EmbeddedFileTransfer

        ctx = TransferContext(
            transfer="console",
            host_name="dut",
            exec_cmd=AsyncMock(),
            filesystem=None,
            max_filename_len=255,
        )
        ft = ConsoleFileTransfer.create(ctx)
        assert isinstance(ft, EmbeddedFileTransfer)
        assert isinstance(ft, ConsoleFileTransfer)


async def _sftp_block_sizes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, max_read_len: int, max_write_len: int
) -> "tuple[int, int]":
    """The ``block_size`` a put and a get hand asyncssh, on a server with these limits.

    *max_read_len* / *max_write_len* are what the server's SFTP session reports
    through asyncssh's public ``SFTPClient.limits``: the server's own
    ``limits@openssh.com`` answer, or asyncssh's 16 KiB safe default for a server
    that sends none.
    """
    from asyncssh import SFTPLimits

    from otto.host.transfer import sftp as sftp_mod

    conn = MagicMock()
    conn.get = AsyncMock(return_value=None)
    conn.put = AsyncMock(return_value=None)
    conn.limits = SFTPLimits(0, max_read_len, max_write_len, 0)

    async def fake_open(*a, **kw):
        return conn

    monkeypatch.setattr(sftp_mod, "open_sftp_or_attribute", fake_open)
    backend = SftpFileTransfer.create(_ctx())
    src = tmp_path / "f.bin"
    src.write_bytes(b"z" * 10)
    await backend.run_put([src], Path("/remote"), progress_factory=None)
    await backend.run_get([Path("/remote/f.bin")], tmp_path, progress_factory=None)
    return conn.put.await_args.kwargs["block_size"], conn.get.await_args.kwargs["block_size"]


@pytest.mark.asyncio
async def test_sftp_hands_its_declared_stride_to_asyncssh(tmp_path: Path, monkeypatch):
    """A server that takes the declared stride gets exactly it, in both directions.

    255 KiB is what OpenSSH's sftp-server (8.6 and later) answers to
    ``limits@openssh.com`` for both reads and writes.
    """
    put, get = await _sftp_block_sizes(
        tmp_path, monkeypatch, max_read_len=261120, max_write_len=261120
    )
    g = SftpFileTransfer.progress_granularity
    assert put == g.put == 65536
    assert get == g.get == 65536


@pytest.mark.asyncio
async def test_sftp_keeps_asyncssh_safe_size_for_a_server_that_states_no_limits(
    tmp_path: Path, monkeypatch
):
    """No ``limits@openssh.com``: asyncssh assumes 16 KiB, and so does the transfer.

    16 KiB is asyncssh's ``SAFE_SFTP_READ_LEN`` / ``SAFE_SFTP_WRITE_LEN``, the
    size it trusts any server with; nothing larger is sent to a server that has
    not said it takes it. Still within the declared stride, so the promise holds.
    """
    put, get = await _sftp_block_sizes(
        tmp_path, monkeypatch, max_read_len=16384, max_write_len=16384
    )
    g = SftpFileTransfer.progress_granularity
    assert put == get == 16384
    assert g.put is not None
    assert g.get is not None
    assert put <= g.put
    assert get <= g.get


@pytest.mark.asyncio
async def test_sftp_each_direction_honours_the_servers_own_limit(tmp_path: Path, monkeypatch):
    """A read limit bounds the get and a write limit bounds the put, each on its own."""
    put, get = await _sftp_block_sizes(
        tmp_path, monkeypatch, max_read_len=32768, max_write_len=20000
    )
    assert (put, get) == (20000, 32768)


@pytest.mark.asyncio
async def test_sftp_progress_over_a_real_sftp_server_keeps_the_declared_promise(
    tmp_path: Path, monkeypatch
):
    """A real put and get over a loopback asyncssh SFTP server, progress pinned to the declaration.

    The payload is ``3*G + 17`` bytes, the conformance surface's size: four
    events at the declared stride, the last one partial. The bytes must land
    identical both ways.
    """
    import asyncssh

    from otto.host.transfer import sftp as sftp_mod
    from tests._fixtures.progress import assert_progress_invariants, capture_progress

    class _Server(asyncssh.SSHServer):
        def begin_auth(self, username: str) -> bool:
            return False

    server = await asyncssh.create_server(
        _Server,
        "127.0.0.1",
        0,
        server_host_keys=[asyncssh.generate_private_key("ssh-ed25519")],
        sftp_factory=True,
    )
    port = server.sockets[0].getsockname()[1]
    g = SftpFileTransfer.progress_granularity
    assert g.put is not None
    assert g.get is not None
    total = 3 * g.put + 17
    src = tmp_path / "up.bin"
    src.write_bytes(bytes(range(256)) * (total // 256) + b"x" * (total % 256))
    remote = tmp_path / "remote"
    back = tmp_path / "back"
    remote.mkdir()
    back.mkdir()
    try:
        async with (
            asyncssh.connect(
                "127.0.0.1", port=port, username="u", known_hosts=None, client_keys=None
            ) as ssh,
            ssh.start_sftp_client() as sftp,
        ):

            async def real_open(*a, **kw):
                return sftp

            monkeypatch.setattr(sftp_mod, "open_sftp_or_attribute", real_open)
            backend = SftpFileTransfer.create(_ctx())
            events, spy = capture_progress()
            put = await backend.run_put([src], remote, progress_factory=spy(None, "h1"))
            assert put[src].is_ok, put[src].msg
            assert_progress_invariants(events, src=str(src), total=total, granularity=g.put)
            assert len(events) == 4, [e.done for e in events]

            events.clear()
            landed = remote / src.name
            got = await backend.run_get([landed], back, progress_factory=spy(None, "h1"))
            assert got[landed].is_ok, got[landed].msg
            assert_progress_invariants(events, src=str(landed), total=total, granularity=g.get)
            assert len(events) == 4, [e.done for e in events]
    finally:
        server.close()
        await server.wait_closed()
    assert landed.read_bytes() == src.read_bytes()
    assert (back / src.name).read_bytes() == src.read_bytes()


def test_scp_effective_granularity_is_its_configured_block_size():
    from otto.host.options import ScpOptions
    from otto.host.transfer.scp import ScpFileTransfer

    backend = ScpFileTransfer.create(_ctx(scp_options=ScpOptions(block_size=65536)))
    assert backend.effective_progress_granularity().put == 65536
    assert backend.effective_progress_granularity().get == 65536
    assert ScpFileTransfer.progress_granularity.put == ScpOptions().block_size == 16384


def test_the_scp_promise_is_the_block_size_asyncssh_receives():
    """The field is the stride's one source, so the promise and the kwargs agree.

    An `extra` key named `block_size` is refused when the options are built
    (tests/unit/host/test_options_extra_shadowing.py), so there is no second
    place the stride could come from: what `effective_progress_granularity`
    answers is what `_kwargs()` hands asyncssh. The conformance surface sizes
    its payload from the promise, so this agreement is what keeps a raised
    stride from surfacing as a backend failure.
    """
    from otto.host.options import ScpOptions
    from otto.host.transfer.scp import ScpFileTransfer

    opts = ScpOptions(block_size=65536)
    # The premise: this is what actually reaches asyncssh.scp.
    assert opts._kwargs()["block_size"] == 65536
    backend = ScpFileTransfer.create(_ctx(scp_options=opts))
    assert backend.effective_progress_granularity().put == 65536
    assert backend.effective_progress_granularity().get == 65536


def test_a_non_positive_scp_block_size_answers_the_default_instead_of_raising():
    """Reporting the promise must not be the thing that raises on a bad config.

    `ScpOptions.block_size` carries no positivity constraint at either boundary,
    so `block_size = 0` is reachable from lab data. `ProgressGranularity`
    refuses a non-positive stride by construction, which would turn a method
    whose only job is to ANSWER A QUESTION into the place the config error
    surfaces. (asyncssh wedges on 0 independently -- `min(size - offset,
    self._block_size)` never advances -- so the transfer still fails; it just
    does not fail from here.)
    """
    from otto.host.options import ScpOptions
    from otto.host.transfer.scp import ScpFileTransfer

    for hostile in (ScpOptions(block_size=0), ScpOptions(block_size=-1)):
        backend = ScpFileTransfer.create(_ctx(scp_options=hostile))
        answered = backend.effective_progress_granularity()
        assert answered == ScpFileTransfer.progress_granularity
        assert answered.put == 16384


def test_the_ftp_stride_is_aioftps_own_block_size():
    """``_FTP_BLOCK_SIZE`` mirrors a constant ftp.py cannot read at class-body time.

    ``aioftp`` is imported lazily inside the transfer methods and is absent from
    the ``host`` import-budget snapshot, so reading ``DEFAULT_BLOCK_SIZE`` where
    the declaration is written would pull the package into every ``otto host``
    invocation. ftp.py therefore holds its own copy, and this pin is what keeps
    the copy honest across an aioftp release.
    """
    import aioftp

    from otto.host.transfer.ftp import _FTP_BLOCK_SIZE, _FtpFileTransfer

    assert _FTP_BLOCK_SIZE == aioftp.DEFAULT_BLOCK_SIZE
    assert _FtpFileTransfer.progress_granularity.put == aioftp.DEFAULT_BLOCK_SIZE
    assert _FtpFileTransfer.progress_granularity.get == aioftp.DEFAULT_BLOCK_SIZE


# ── built through the registry: a context in, a built backend out ────────────


def test_build_transfer_backend_returns_a_built_backend():
    built = build_transfer_backend(name="nc", ctx=_ctx())
    assert isinstance(built, NcFileTransfer)


def test_transfer_metadata_is_read_without_importing():
    """Reading a built-in's metadata imports no backend module."""
    script = (
        "import sys\n"
        "from otto.host.transfer.registry import TRANSFER_BACKENDS\n"
        "metadata = TRANSFER_BACKENDS.peek(name='tftp').metadata\n"
        "assert metadata.host_families == frozenset({'embedded'}), metadata\n"
        "print('otto.host.transfer.tftp' in sys.modules)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False"


@pytest.mark.parametrize("built_first", [False, True])
def test_a_built_in_whose_class_disagrees_with_its_stated_metadata_is_refused_at_first_build(
    monkeypatch, built_first
):
    from otto.host.transfer.nc import NcFileTransfer as Nc

    if built_first:
        build_transfer_backend(name="nc", ctx=_ctx())
    # A fresh registration BY REFERENCE, as otto registers the built-in: after
    # a build, peek() returns the resolved record, whose class needs no check.
    stated = TRANSFER_BACKENDS.peek(name="nc").metadata
    TRANSFER_BACKENDS.register(
        name="nc",
        entry=class_backend(
            cls=Ref(target="otto.host.transfer.nc:NcFileTransfer"), metadata=stated
        ),
        overwrite=True,
    )
    monkeypatch.setattr(Nc, "authenticates", True)
    with pytest.raises(TransferConstructionError, match="authenticates"):
        build_transfer_backend(name="nc", ctx=_ctx())
