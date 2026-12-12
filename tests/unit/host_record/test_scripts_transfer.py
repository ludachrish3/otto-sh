"""The elevated transfer's scripts: each applied to the file model as the user it runs as."""

import shlex

import pytest

from ._files import ROOT
from ._ledger import Ledger
from ._record import Recorder
from ._shell import Shell, load_scripts
from .scenarios_ssh import build_world
from .scripts_elevation import run_inner
from .scripts_transfer import (
    COPY_REGULAR,
    FRESH_COPY,
    MAKE_ROOT_DIR,
    REMOVE_ROOT_DIR,
    TAKE_OWN_FILE,
    WRITE_ONTO,
    ensure_registered,
)

STAGE = "/tmp/otto-xfer-root-0123456789abcdef0123456789abcdef"


def _shell(user: str) -> tuple[Shell, Recorder, Ledger]:
    load_scripts()
    ensure_registered()
    world = build_world("base")
    ledger = Ledger()
    recorder = Recorder(ledger)
    return Shell(world, recorder, ledger, user=user, channel="c1.ch1"), recorder, ledger


def _sh(script: str, *args: str) -> str:
    return f"sh -c {shlex.quote(script)} sh {' '.join(args)}"


def _staged(shell: Shell) -> None:
    files = shell.world.files
    files.add(STAGE, "d", 0, 0, 0o711)
    files.add(f"{STAGE}/in", "d", 1000, 0, 0o700)
    files.add(f"{STAGE}/hold", "d", 0, 0, 0o700)
    files.add(f"{STAGE}/new", "d", 0, 0, 0o700)


def test_root_makes_its_directory_with_an_inbox_the_login_owns():
    shell, _recorder, ledger = _shell("root")
    out, status = run_inner(shell, _sh(MAKE_ROOT_DIR, STAGE, "1000"))
    files = shell.world.files
    assert (out, status) == ("", 0)
    assert (files.stat(ROOT, STAGE).mode, files.stat(ROOT, STAGE).uid) == (0o711, 0)
    inbox = files.stat(ROOT, f"{STAGE}/in")
    assert (inbox.uid, inbox.mode) == (1000, 0o700)
    assert files.stat(ROOT, f"{STAGE}/hold").uid == 0
    assert not ledger.faults


def test_root_makes_no_directory_where_one_is_already_there():
    shell, _recorder, _ledger = _shell("root")
    _staged(shell)
    _out, status = run_inner(shell, _sh(MAKE_ROOT_DIR, STAGE, "1000"))
    assert status != 0
    assert shell.world.files.stat(ROOT, f"{STAGE}/in").uid == 1000


def test_root_takes_only_a_regular_file_from_the_inbox():
    shell, _recorder, _ledger = _shell("root")
    _staged(shell)
    shell.world.files.add(f"{STAGE}/in/f", "f", 1000, 1000, 0o644, b"x")
    out, status = run_inner(shell, _sh(TAKE_OWN_FILE, f"{STAGE}/in/f", f"{STAGE}/hold/f"))
    assert (out, status) == ("", 0)
    assert shell.world.files.stat(ROOT, f"{STAGE}/hold/f").data == b"x"


def test_the_user_writes_onto_the_destination_as_themselves():
    shell, _recorder, _ledger = _shell("bob")
    _staged(shell)
    files = shell.world.files
    files.chmod(ROOT, f"{STAGE}/hold", 0o711)
    files.add(f"{STAGE}/hold/f", "f", 1001, 1001, 0o600, b"bytes")
    out, status = run_inner(shell, _sh(WRITE_ONTO, f"{STAGE}/hold/f", "/home/bob/f"))
    assert (out, status) == ("", 0)
    node = files.stat(ROOT, "/home/bob/f")
    assert (node.data, node.uid, node.mode) == (b"bytes", 1001, 0o644)


def test_a_user_may_not_write_where_their_permissions_do_not_reach():
    shell, _recorder, _ledger = _shell("bob")
    _staged(shell)
    files = shell.world.files
    files.chmod(ROOT, f"{STAGE}/hold", 0o711)
    files.add(f"{STAGE}/hold/f", "f", 1001, 1001, 0o600, b"bytes")
    out, status = run_inner(shell, _sh(WRITE_ONTO, f"{STAGE}/hold/f", "/root/f"))
    assert status != 0
    assert out == "sh: 1: cannot create /root/f: Permission denied\n"
    assert "/root/f" not in files.nodes


def test_a_copy_of_a_file_the_user_may_not_read_is_refused():
    shell, _recorder, _ledger = _shell("bob")
    _staged(shell)
    shell.world.files.add("/tmp/secret", "f", 0, 0, 0o600, b"s")
    shell.world.files.chown(ROOT, f"{STAGE}/in", 1001, 1001)
    out, status = run_inner(shell, _sh(COPY_REGULAR, "/tmp/secret", f"{STAGE}/in/secret"))
    assert status != 0
    assert out == "cp: cannot open '/tmp/secret' for reading: Permission denied\n"
    assert f"{STAGE}/in/secret" not in shell.world.files.nodes


def test_roots_cleanup_does_not_descend_into_another_users_directory():
    shell, _recorder, ledger = _shell("root")
    _staged(shell)
    files = shell.world.files
    files.add(f"{STAGE}/in/theirs", "d", 1000, 1000, 0o755)
    files.add(f"{STAGE}/in/theirs/keep", "f", 1000, 1000, 0o644, b"k")
    files.add(f"{STAGE}/hold/f", "f", 0, 0, 0o600, b"f")
    out, status = run_inner(shell, _sh(REMOVE_ROOT_DIR, STAGE))
    assert status == 1
    assert out == (
        f"rmdir: failed to remove '{STAGE}': Directory not empty\nleft behind: {STAGE}/in/theirs\n"
    )
    assert files.stat(ROOT, f"{STAGE}/in/theirs/keep").data == b"k"
    assert f"{STAGE}/hold/f" not in files.nodes
    assert f"{STAGE}/hold" not in files.nodes
    assert files.stat(ROOT, f"{STAGE}/in").uid == 0
    assert not ledger.faults


def test_roots_cleanup_touches_nothing_that_is_not_a_directory_root_owns():
    shell, _recorder, _ledger = _shell("root")
    files = shell.world.files
    files.add(STAGE, "d", 1000, 1000, 0o755)
    files.add(f"{STAGE}/in", "d", 1000, 1000, 0o700)
    files.add(f"{STAGE}/in/f", "f", 1000, 1000, 0o644, b"f")
    out, status = run_inner(shell, _sh(REMOVE_ROOT_DIR, STAGE))
    assert (out, status) == ("", 0)
    assert files.stat(ROOT, f"{STAGE}/in/f").data == b"f"


def test_roots_cleanup_removes_an_emptied_directory():
    shell, _recorder, _ledger = _shell("root")
    _staged(shell)
    out, status = run_inner(shell, _sh(REMOVE_ROOT_DIR, STAGE))
    assert (out, status) == ("", 0)
    assert STAGE not in shell.world.files.nodes


@pytest.mark.parametrize("script", [MAKE_ROOT_DIR, REMOVE_ROOT_DIR, TAKE_OWN_FILE])
def test_an_altered_script_is_a_fault(script):
    from ._ledger import HarnessFault

    shell, _recorder, _ledger = _shell("root")
    _staged(shell)
    with pytest.raises(HarnessFault):
        run_inner(shell, _sh(script.replace("--", "- -", 1), STAGE, "1000"))


def _product_texts() -> dict[str, str]:
    """Each copied text as the product builds it, with the copy's holes put back."""
    from pathlib import Path

    from otto.host import docker_host, elevated_transfer, recursive_transfer
    from otto.host.transfer import chmod_command

    walk = recursive_transfer.walk_script("ROOT")
    for hole in "abcdefgh":
        walk = walk.replace("ROOT", f"{{r{hole}}}", 1)
    ownership = docker_host._ownership_command([Path("/PATHS")], None)
    chmod = chmod_command(mode=0o644, paths=[Path("/PATHS")])
    return {
        "MAKE_ROOT_DIR": elevated_transfer._MAKE_ROOT_DIR,
        "EMPTY_DIR": elevated_transfer._EMPTY_DIR,
        "REMOVE_ROOT_DIR": elevated_transfer._REMOVE_ROOT_DIR,
        "TAKE_OWN_FILE": elevated_transfer._TAKE_OWN_FILE,
        "FRESH_COPY": elevated_transfer._FRESH_COPY,
        "WRITE_ONTO": elevated_transfer._WRITE_ONTO,
        "COPY_REGULAR": elevated_transfer._COPY_REGULAR,
        "WALK": walk,
        "OWNERSHIP": ownership.replace("/PATHS", "{paths}"),
        "CHMOD": chmod.replace("644", "{mode}").replace("/PATHS", "{paths}"),
    }


COPIED = (
    "MAKE_ROOT_DIR",
    "EMPTY_DIR",
    "REMOVE_ROOT_DIR",
    "TAKE_OWN_FILE",
    "FRESH_COPY",
    "WRITE_ONTO",
    "COPY_REGULAR",
    "WALK",
    "OWNERSHIP",
    "CHMOD",
)


@pytest.mark.parametrize("name", COPIED)
def test_each_copied_script_is_the_products_text(name):
    from . import scripts_transfer

    assert getattr(scripts_transfer, name) == _product_texts()[name]


def _sample(pattern: str) -> str:
    from . import scripts_transfer as t
    from ._shell import ACCOUNT_NAME

    return {
        t.PATH: "/tmp/x",
        t.SAFE_WORD: "/tmp/x",
        t.IN_SH_C: "/tmp/x",
        t.PATHS: "/tmp/x '/tmp/a b'",
        t.MODE: "644",
        t.OWNER: "1000:1000",
        r"[0-9]+": "1000",
        ACCOUNT_NAME: "bob",
    }[pattern]


def _filled(script, hole: str | None, bad: str | None) -> str:
    text = script.text
    for name, pattern in (script.holes or {}).items():
        text = text.replace(f"{{{name}}}", bad if name == hole else _sample(pattern))
    return text


def _holes():
    from .scripts_transfer import SCRIPTS_TRANSFER

    for index, script in enumerate(SCRIPTS_TRANSFER):
        for hole in script.holes or {}:
            for bad in ("-m 700 /tmp/x", "/tmp/x; true", "/tmp/x && true"):
                yield pytest.param(index, hole, bad, id=f"{index}-{hole}-{bad}")


def test_every_hole_is_declared_and_a_sample_is_recognised():
    from ._shell import _HOLE
    from .scripts_transfer import SCRIPTS_TRANSFER

    for script in SCRIPTS_TRANSFER:
        assert set(_HOLE.findall(script.text)) == set(script.holes or {}), script.text
        assert script.pattern.fullmatch(_filled(script, None, None)), script.text


@pytest.mark.parametrize(("index", "hole", "bad"), list(_holes()))
def test_a_flag_or_a_command_list_in_a_hole_is_not_recognised(index, hole, bad):
    from .scripts_transfer import SCRIPTS_TRANSFER

    script = SCRIPTS_TRANSFER[index]
    assert script.pattern.fullmatch(_filled(script, hole, bad)) is None


def test_mkdir_with_a_mode_flag_is_a_fault():
    from ._ledger import HarnessFault

    shell, _recorder, _ledger = _shell("alice")
    with pytest.raises(HarnessFault):
        run_inner(shell, "mkdir -p -m 700 /tmp/x")


def test_a_rename_of_another_users_file_in_a_sticky_directory_is_refused():
    shell, _recorder, _ledger = _shell("alice")
    shell.world.files.add("/tmp/theirs", "f", 1005, 1005, 0o666, b"t")
    out, status = run_inner(shell, "mv -f -T -- /tmp/theirs /tmp/mine")
    assert (out, status) == (
        "mv: cannot move '/tmp/theirs' to '/tmp/mine': Operation not permitted\n",
        1,
    )


def test_rm_f_of_another_users_file_in_a_sticky_directory_is_eperm():
    """``rm_file``: the copy lands, then ``rm -f`` of the source meets the sticky rule."""
    shell, _recorder, _ledger = _shell("alice")
    shell.world.files.add("/tmp/theirs", "f", 1005, 1005, 0o666, b"t")
    out, status = run_inner(shell, _sh(FRESH_COPY, "/tmp/theirs", "/tmp/mine"))
    assert (out, status) == ("rm: cannot remove '/tmp/theirs': Operation not permitted\n", 1)
    assert shell.world.files.stat(ROOT, "/tmp/theirs").data == b"t"


def test_rm_rf_of_another_users_file_in_a_sticky_directory_is_eperm():
    """``_rm_rf``: emptying a sticky directory leaves another user's file, worded EPERM."""
    from .scripts_transfer import EMPTY_DIR

    shell, _recorder, _ledger = _shell("alice")
    files = shell.world.files
    files.add("/tmp/s", "d", 0, 0, 0o1777)
    files.add("/tmp/s/x", "f", 1005, 1005, 0o666, b"t")
    out, status = run_inner(shell, _sh(EMPTY_DIR, "/tmp/s"))
    assert (out, status) == ("rm: cannot remove './x': Operation not permitted\n", 0)
    assert files.stat(ROOT, "/tmp/s/x").data == b"t"


def test_the_shells_redirection_onto_a_directory_is_is_a_directory():
    shell, _recorder, _ledger = _shell("bob")
    _staged(shell)
    files = shell.world.files
    files.chmod(ROOT, f"{STAGE}/hold", 0o711)
    files.add(f"{STAGE}/hold/f", "f", 1001, 1001, 0o600, b"bytes")
    files.add("/home/bob/d", "d", 1001, 1001, 0o755)
    out, status = run_inner(shell, _sh(WRITE_ONTO, f"{STAGE}/hold/f", "/home/bob/d"))
    assert (out, status) == ("sh: 1: cannot create /home/bob/d: Is a directory\n", 2)


def test_cp_onto_a_directory_copies_into_it():
    shell, _recorder, _ledger = _shell("root")
    _staged(shell)
    files = shell.world.files
    files.add(f"{STAGE}/hold/f", "f", 0, 0, 0o600, b"bytes")
    files.add(f"{STAGE}/new/f", "d", 0, 0, 0o700)
    out, status = run_inner(shell, _sh(FRESH_COPY, f"{STAGE}/hold/f", f"{STAGE}/new/f"))
    assert (out, status) == ("", 0)
    assert files.stat(ROOT, f"{STAGE}/new/f/f").data == b"bytes"


def test_the_ownership_read_says_missing_under_a_file():
    from .scripts_transfer import OWNERSHIP

    shell, _recorder, _ledger = _shell("alice")
    shell.world.files.add("/tmp/plain", "f", 1000, 1000, 0o644, b"p")
    out, status = run_inner(shell, OWNERSHIP.replace("{paths}", "/tmp/plain/x"))
    assert (out, status) == ("1000\nmissing\n", 0)


# --- every recogniser pinned to the line the product types ---


class _Host:
    """A stand-in for the host: the product's transfer functions call only these of it."""

    name = "box"

    def _elevation_password(self, how: str) -> str:
        return "held"

    async def put(self, files, dest_dir, **options):
        from otto.result import Result
        from otto.utils import Status

        value = {f: Result(status=Status.Success) for f in files}
        return Result(status=Status.Success, value=value)

    async def get(self, files, dest_dir, **options):
        from otto.result import Result
        from otto.utils import Status

        return Result(status=Status.Success, value={})


def _answer(command: str):
    """What the stand-in answers each command: enough for the product to go on."""
    from otto.result import CommandResult
    from otto.utils import Status

    if command.startswith("id -u ") and "&&" in command:
        output = "0\n0\n/root\n"
    elif command.startswith("id -u;"):
        output = "1000\ndirectory 0 1777\n"
    elif "w() {" in command:
        output = "t -\nn 0\n"
    else:
        output = ""
    return CommandResult(status=Status.Success, output=output, command=command, retcode=0)


async def _typed_by_the_product(monkeypatch) -> list[tuple[str, str]]:
    """Drive the product's own builders against the stand-in; each line it typed, by the call."""
    import contextlib
    from pathlib import Path

    from otto.host import docker_host, elevated_transfer, file_ops

    typed: list[tuple[str, str]] = []
    call = [""]

    async def exec_own(host, command, **options):
        typed.append((call[0], str(command)))
        return _answer(str(command))

    async def run_own(host, command, **options):
        typed.append((call[0], str(command)))
        return [_answer(str(command))]

    async def root(host):
        return elevated_transfer.ROOT_ALREADY

    async def tmp_uid(host):
        return 1000

    for module in (elevated_transfer, file_ops, docker_host):
        monkeypatch.setattr(module, "exec_own", exec_own)
    monkeypatch.setattr(elevated_transfer, "run_own", run_own)
    monkeypatch.setattr(elevated_transfer, "transfer_elevation", root)
    monkeypatch.setattr(elevated_transfer, "_trusted_tmp_uid", tmp_uid)
    monkeypatch.setattr(
        elevated_transfer, "elevating_with", lambda host, how: contextlib.nullcontext()
    )
    host = _Host()
    who = elevated_transfer.Account(uid=1001, gid=1001, home=Path("/home/bob"))
    call[0] = "account"
    await elevated_transfer.account(host, "bob")
    call[0] = "sudo_usable"
    await elevated_transfer.sudo_usable(host)
    call[0] = "probe_ownership"
    await docker_host.probe_ownership(host, [Path("/tmp")])
    for user in ("root", "bob"):
        call[0] = f"put as {user}"
        await elevated_transfer.put(
            host,
            [Path("/l/f")],
            Path("/d"),
            user=user,
            mode=0o7,
            show_progress=False,
            concurrency=False,
        )
    call[0] = "get as bob"
    await elevated_transfer.get(
        host,
        [Path("/s/f")],
        Path("/l"),
        user="bob",
        who=who,
        show_progress=False,
        concurrency=False,
    )
    call[0] = "mkdir_all as root"
    await elevated_transfer.mkdir_all(host, [Path("/d/a b"), Path("/d/c")], user="root")
    call[0] = "walker as root"
    for path in ("/s/tree", "/s/a b"):
        await elevated_transfer.walker(host, "root")(Path(path))

    class _Ops:
        _q = staticmethod(file_ops.PosixFileOps._q)

    call[0] = "PosixFileOps._mkdir_all"
    await file_ops.PosixFileOps._mkdir_all(_Ops(), [Path("/d/a b"), Path("/d/c")])
    call[0] = "PosixFileOps._walk_remote"
    await file_ops.PosixFileOps._walk_remote(_Ops(), "/s/a b")
    return [(c, shlex.split(t)[-1] if t.startswith("su -s /bin/sh ") else t) for c, t in typed]


def _intended() -> dict[str, tuple[str, ...]]:
    """Each driven call, the recognisers its lines are for (named by their function), in order.

    The two ``mkdir -p`` spellings share one function; the plain one is named ``mkdir_p_plain``.
    """
    staged = ("make_root_dir", "take_own_file")
    teardown = ("empty_dir", "remove_root_dir")
    return {
        "account": ("account",),
        "sudo_usable": ("true",),
        "probe_ownership": ("ownership",),
        "put as root": ("account", *staged, "fresh_copy", "chown", "chmod", "move", *teardown),
        "put as bob": (
            "account",
            *staged,
            "chmod",
            "chown",
            "chmod",
            "write_onto",
            "chmod",
            *teardown,
        ),
        "get as bob": (
            "make_root_dir",
            "copy_regular",
            "take_own_file",
            "chmod",
            "chown",
            "chmod",
            *teardown,
        ),
        "mkdir_all as root": ("mkdir_p",),
        "walker as root": ("walk_in_sh_c", "walk_in_sh_c"),
        "PosixFileOps._mkdir_all": ("mkdir_p_plain",),
        "PosixFileOps._walk_remote": ("walk",),
    }


def _named(script) -> str:
    from .scripts_transfer import MKDIR_ALL_PLAIN

    name = script.apply.__name__.lstrip("_")
    return f"{name}_plain" if script.text == MKDIR_ALL_PLAIN else name


@pytest.mark.asyncio
async def test_every_line_the_product_types_is_recognised_and_every_recogniser_is_pinned(
    monkeypatch,
):
    """Each line the product's builders type (sample arguments) is recognised by the whole
    text of exactly one recogniser here; a recogniser no line reaches has no pin and fails."""
    from .scripts_transfer import SCRIPTS_TRANSFER

    pinned, seen = set(), {}
    for call, line in await _typed_by_the_product(monkeypatch):
        matched = [i for i, s in enumerate(SCRIPTS_TRANSFER) if s.pattern.fullmatch(line)]
        assert len(matched) == 1, f"{line!r} matched {matched}"
        script = SCRIPTS_TRANSFER[matched[0]]
        seen.setdefault(call, []).append(_named(script))
        pinned.add(matched[0])
    assert {call: tuple(names) for call, names in seen.items()} == _intended()
    unpinned = [s.text[:60] for i, s in enumerate(SCRIPTS_TRANSFER) if i not in pinned]
    assert unpinned == []
