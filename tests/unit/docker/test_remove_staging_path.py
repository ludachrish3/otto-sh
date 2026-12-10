"""Removing a stack's staging when the login cannot delete what a container left there.

`remove_staging_path` runs today's removal first and returns it when it works.
Only when the plain removal is refused too does it go through docker: the
directories from the private root down must be the session's own, the stack
must not be running, what is left is listed, a trusted image is resolved, a
helper container proves it can remove a file otto made there, then removes
what is left, and the first command runs again. Only a command that ran to
an exit status is evidence.

The parent answers the real ownership probe (`ParentPaths`) and every other
command from a table, in the order the table lists answers for it.
"""

import asyncio
import logging
import shlex
from pathlib import Path

import pytest

from otto.docker import staging
from otto.docker.compose import label_down_command
from otto.docker.staging import (
    STAGING_KEPT,
    STAGING_UNREADABLE,
    TrustedRefs,
    direct_names_command,
    remove_staging_path,
    stack_cleanup_command,
    unstage_command,
)
from otto.host import docker_cli, privilege
from otto.host.docker_cli import (
    IMAGE_ID_FORMAT,
    ContainerInspection,
    ContainerState,
    rm_container_command,
)
from otto.host.docker_host import stack_containers_command, staging_root
from otto.host.errors import HostUnreachableError, StagingRefusedError
from otto.result import CommandResult
from otto.utils import Status
from tests._fixtures.private_root import SESSION_UID, ParentPaths

from .test_compose import _capable_host, _fail, _ok, _wire_parent_mock
from .test_project_staging_cleanup import _sent

pytestmark = pytest.mark.real_private_roots

_ROOT = staging_root("vagrant")
_KEY = "otto-project1-u"
_TREE = _ROOT / _KEY
_COMPOSE = _TREE / "compose"
_NONCE = "n0nce"
_HELPER = f"otto-unstage-{_KEY}-{_NONCE}"
_ID = "sha256:aaaa"
_ID2 = "sha256:bbbb"
_REF = "alpine:3.20"
_REF2 = "busybox:1.36"
_REFUSED = "rm: can't remove '/x/data/db': Permission denied"
_UP = stack_containers_command(_KEY)
_CONTAINERS = stack_containers_command(_KEY, all=True)


def _rm(path: Path = _COMPOSE) -> str:
    return f"rm -rf {shlex.quote(str(path))}"


def _mkdir(path: Path = _COMPOSE) -> str:
    return f"mkdir -p {shlex.quote(str(path))}"


def _step1(path: Path = _COMPOSE) -> str:
    return f"{_rm(path)} && {_mkdir(path)}"


def _proof(path: Path = _COMPOSE) -> Path:
    return path / f".otto-unstage-{_NONCE}"


def _make(path: Path = _COMPOSE) -> str:
    return f": > {shlex.quote(str(_proof(path)))}"


def _look(path: Path = _COMPOSE) -> str:
    q = shlex.quote(str(_proof(path)))
    return f"test -e {q} || test -L {q}"


def _unproof(path: Path = _COMPOSE) -> str:
    return f"rm -f {shlex.quote(str(_proof(path)))}"


def _helper(names, image: str = _ID, path: Path = _COMPOSE) -> str:
    return unstage_command(path, image, names, container=_HELPER)


def _proving(image: str = _ID, path: Path = _COMPOSE) -> str:
    return _helper([_proof(path).name], image, path)


def _inspect(reference: str) -> str:
    fmt = shlex.quote(IMAGE_ID_FORMAT)
    return f"docker image inspect --format {fmt} {shlex.quote(reference)}"


_HELPER_RM = rm_container_command(_HELPER, force=True)


def _exit(code: int, out: str = "") -> CommandResult:
    return CommandResult(status=Status.Failed, output=out, command="", retcode=code)


def _timed_out() -> CommandResult:
    return CommandResult(status=Status.Failed, output="", command="", retcode=-1, timed_out=True)


def _never() -> CommandResult:
    return CommandResult(status=Status.Failed, output="", command="", retcode=-1)


def _tables(key: str = _KEY) -> "dict[Path, str]":
    """What the ownership probe reads: the key's tree is 0775, as `mkdir -p` makes it."""
    tree = _ROOT / key
    return {tree: f"directory {SESSION_UID} 775", tree / "compose": f"directory {SESSION_UID} 755"}


def _answer(parent, answers=None, paths=None):
    """Answer the ownership probe from *paths*, each other command from *answers*; else ok.

    A list in *answers* is answered in order, its last entry for every later
    call; an exception is raised instead of returned. A helper container or
    the running-stack probe must be answered: unanswered, it fails the test.
    """
    shell = ParentPaths(_tables() if paths is None else paths)
    queues = {cmd: list(v) if isinstance(v, list) else [v] for cmd, v in (answers or {}).items()}

    async def exec_side_effect(cmd, *_, **__):
        probed = shell.answer(cmd)
        if probed is not None:
            return probed
        queue = queues.get(cmd)
        if not queue:
            if "docker run" in cmd or cmd.startswith("docker ps -q "):
                raise AssertionError(f"unanswered: {cmd}")
            return _ok()
        outcome = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    parent.exec.side_effect = exec_side_effect


def _own(parent) -> "list[str]":
    """Every command sent but the ownership probe."""
    return [c for c in _sent(parent) if "id -u; for p in" not in c]


def _no_docker_run(parent) -> bool:
    return not any("docker run" in c for c in _own(parent))


def _refused(path: Path = _COMPOSE, **more):
    """Step 1 refused and the plain removal refused; the final one succeeds."""
    return {
        _step1(path): [_fail(_REFUSED), _ok()],
        _rm(path): _fail(_REFUSED),
        direct_names_command(path): _ok("data\n.env"),
        _inspect(_REF): _ok(_ID),
        _look(path): _fail(),
        stack_containers_command(path.relative_to(_ROOT).parts[0]): _ok(),
        _proving(path=path): _ok(),
        _helper(["data", ".env"], path=path): _ok(),
        **more,
    }


def _trusted(*refs: str, skipped: bool = False):
    return lambda: TrustedRefs(refs or (_REF,), skipped)


@pytest.fixture
def parent():
    host = _wire_parent_mock(_capable_host())
    _answer(host)
    return host


@pytest.fixture(autouse=True)
def _fixed_nonce(monkeypatch):
    monkeypatch.setattr(staging, "_nonce", lambda: _NONCE)


@pytest.fixture(autouse=True)
def _cannot_elevate(monkeypatch):
    """The parent cannot elevate unless a test says so: the docker route alone is tested."""

    async def usable(host):
        return "no sudo here"

    monkeypatch.setattr(privilege, "elevation_usable", usable)


async def _remove(parent, path: Path = _COMPOSE, **kw):
    kw.setdefault("then", _mkdir(path) if path == _COMPOSE else "")
    kw.setdefault("trusted_refs", _trusted())
    return await remove_staging_path(parent, path, key=_KEY, **kw)


def _never_called() -> TrustedRefs:
    raise AssertionError("trusted_refs must not be called")


# ── step 1 and step 2: no docker ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_removal_that_works_is_one_command_and_reads_no_image(parent):
    removal = await _remove(parent, trusted_refs=_never_called)

    assert _own(parent) == [_step1()]
    assert removal.result.is_ok
    assert removal.outcome is None
    assert removal.note == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [STAGING_KEPT, STAGING_UNREADABLE])
async def test_the_guard_s_outcome_at_step_1_is_the_answer(parent, outcome):
    guard = stack_cleanup_command(_ROOT, _KEY)
    _answer(parent, {guard: _ok(outcome)})

    removal = await _remove(parent, _TREE, guarded=True, trusted_refs=_never_called)

    assert _own(parent) == [guard]
    assert removal.outcome == outcome
    assert removal.note == ""


@pytest.mark.asyncio
async def test_a_failed_mkdir_is_told_from_a_refused_removal(parent):
    """Step 1 failed, the removal alone works: `then` runs, and no docker."""
    made = _ok()
    _answer(parent, {_step1(): _fail("mkdir: No space left on device"), _mkdir(): made})

    removal = await _remove(parent, trusted_refs=_never_called)

    assert _own(parent) == [_step1(), _rm(), _mkdir()]
    assert removal.result is made
    assert removal.note == ""
    assert not any(c.startswith("docker") for c in _own(parent))


@pytest.mark.asyncio
async def test_a_then_that_fails_after_the_removal_alone_worked_is_the_result(parent):
    failed = _fail("mkdir: No space left on device")
    _answer(parent, {_step1(): _fail("mkdir: No space left on device"), _mkdir(): failed})

    removal = await _remove(parent, trusted_refs=_never_called)

    assert _own(parent) == [_step1(), _rm(), _mkdir()]
    assert removal.result is failed
    assert removal.note == ""
    assert _no_docker_run(parent)


@pytest.mark.asyncio
@pytest.mark.parametrize("uncertain", [_timed_out, _never], ids=["timed-out", "never-ran"])
async def test_a_step_1_that_did_not_finish_is_returned_as_it_is(parent, uncertain):
    answer = uncertain()
    _answer(parent, {_step1(): answer})

    removal = await _remove(parent, trusted_refs=_never_called)

    assert _own(parent) == [_step1()]
    assert removal.result is answer
    assert removal.note == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("uncertain", [_timed_out, _never], ids=["timed-out", "never-ran"])
async def test_a_step_2_that_did_not_finish_is_returned_and_nothing_follows(parent, uncertain):
    answer = uncertain()
    _answer(parent, {_step1(): _fail(_REFUSED), _rm(): answer})

    removal = await _remove(parent, trusted_refs=_never_called)

    assert _own(parent) == [_step1(), _rm()]
    assert removal.result is answer


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [STAGING_KEPT, STAGING_UNREADABLE])
async def test_the_guard_s_outcome_at_step_2_is_the_answer(parent, outcome):
    guard = stack_cleanup_command(_ROOT, _KEY)
    then = _mkdir(_TREE)
    _answer(parent, {f"{guard} && {then}": _fail(_REFUSED), guard: _ok(outcome)})

    removal = await _remove(parent, _TREE, guarded=True, then=then, trusted_refs=_never_called)

    assert _own(parent) == [f"{guard} && {then}", guard]
    assert removal.outcome == outcome
    assert removal.note == ""


@pytest.mark.asyncio
async def test_with_no_then_step_1_stands_in_for_step_2(parent):
    _answer(parent, {_rm(_TREE): _fail(_REFUSED), direct_names_command(_TREE): _ok(""), _UP: _ok()})

    await _remove(parent, _TREE)

    assert _own(parent)[:2] == [_rm(_TREE), _UP]


# ── the checks before any container ──────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("paths", "said"),
    [
        (
            {**_tables(), _COMPOSE: f"symbolic link {SESSION_UID} 777"},
            "it is a symbolic link, not a directory",
        ),
        ({**_tables(), _TREE: "directory 0 755"}, "it is owned by UID 0"),
    ],
    ids=["symlinked-component", "foreign-uid"],
)
async def test_a_path_otto_cannot_vouch_for_never_reaches_docker(parent, paths, said):
    refused = _fail(_REFUSED)
    _answer(parent, {**_refused(), _rm(): refused}, paths=paths)

    removal = await _remove(parent)

    assert _no_docker_run(parent)
    assert _UP not in _own(parent)
    assert removal.result is refused
    assert said in removal.note
    assert _REFUSED in removal.note
    assert "sudo" not in removal.note


@pytest.mark.asyncio
async def test_a_group_writable_tree_passes_the_shape_check(parent):
    """`mkdir -p` makes 0775 under a umask of 002; the mode is not judged, only kind and owner."""
    _answer(parent, _refused())

    await _remove(parent)

    assert _UP in _own(parent)


@pytest.mark.asyncio
async def test_a_probe_answer_otto_cannot_read_is_a_failed_shape_check(parent, monkeypatch):
    async def unreadable(parent_, paths, *, create=None):
        raise StagingRefusedError("could not read the type, owner and mode")

    _answer(parent, _refused())
    monkeypatch.setattr(staging, "probe_ownership", unreadable)

    removal = await _remove(parent)

    assert "the shape check failed: could not read the type, owner and mode" in removal.note
    assert _no_docker_run(parent)


@pytest.mark.asyncio
async def test_a_probe_that_never_completed_propagates(parent, monkeypatch):
    async def unreachable(parent_, paths, *, create=None):
        raise HostUnreachableError("never completed")

    _answer(parent, _refused())
    monkeypatch.setattr(staging, "probe_ownership", unreachable)

    with pytest.raises(HostUnreachableError):
        await _remove(parent)
    assert _no_docker_run(parent)


@pytest.mark.asyncio
@pytest.mark.parametrize("up", [_ok("abc123"), _fail("Cannot connect to the Docker daemon")])
async def test_a_running_or_unknown_stack_gets_the_take_down_command_only(parent, up):
    _answer(parent, _refused(**{_UP: up}))

    removal = await _remove(parent)

    assert label_down_command(_KEY) in removal.note
    assert "it removes every container under the project's label" in removal.note
    assert "sudo" not in removal.note
    assert "rm -rf" not in removal.note
    assert _no_docker_run(parent)
    assert direct_names_command(_COMPOSE) not in _own(parent)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("listed", "said"),
    [(_exit(4), "otto could not list what is left in"), (_exit(3), "holds a newline")],
    ids=["unreadable", "newline"],
)
async def test_a_listing_otto_cannot_pass_on_stops_before_any_image(parent, listed, said):
    _answer(parent, _refused(**{direct_names_command(_COMPOSE): listed}))

    removal = await _remove(parent, trusted_refs=_never_called)

    assert said in removal.note
    assert "sudo" not in removal.note
    assert _no_docker_run(parent)


@pytest.mark.asyncio
async def test_a_path_docker_s_mount_cannot_carry_stops_before_any_image(parent):
    key = "a,b"
    compose = _ROOT / key / "compose"
    _answer(parent, _refused(compose), paths=_tables(key))

    removal = await remove_staging_path(
        parent, compose, key=key, then=_mkdir(compose), trusted_refs=_never_called
    )

    assert "docker's --mount cannot carry" in removal.note
    assert _no_docker_run(parent)


@pytest.mark.asyncio
async def test_a_path_gone_at_the_check_is_simply_re_created(parent, caplog):
    """Refused, then gone by the shape check: the final command runs, with no docker."""
    _answer(parent, _refused(), paths={_TREE: f"directory {SESSION_UID} 775"})

    with caplog.at_level(logging.WARNING, logger="otto.docker.staging"):
        removal = await _remove(parent, trusted_refs=_never_called)

    assert _own(parent)[-1] == _step1()
    assert removal.result.is_ok
    assert removal.note == ""
    assert _UP not in _own(parent)
    assert _no_docker_run(parent)
    assert "through docker" not in caplog.text


@pytest.mark.asyncio
async def test_a_finish_still_refused_after_the_helper_removed_everything_says_so(parent):
    _answer(parent, _refused(**{_step1(): [_fail(_REFUSED), _fail("rm: busy")]}))

    removal = await _remove(parent)

    assert removal.note == (
        f"this login could not delete {_COMPOSE} ({_REFUSED}); otto removed what was left "
        f"in it through docker with {_REF}, and this login's removal then still failed: "
        "rm: busy; otto did not delete it as root: this login cannot elevate on test3 "
        f"(no sudo here). Someone with root on test3 can delete {_COMPOSE} there, after "
        f"checking that nothing is mounted beneath it, for example with `sudo rm -rf {_COMPOSE}`; "
        "then repeat the operation."
    )


@pytest.mark.asyncio
async def test_an_empty_directory_goes_straight_to_the_final_removal(parent, caplog):
    _answer(parent, _refused(**{direct_names_command(_COMPOSE): _ok("")}))

    with caplog.at_level(logging.WARNING, logger="otto.docker.staging"):
        removal = await _remove(parent, trusted_refs=_never_called)

    assert _own(parent)[-1] == _step1()
    assert removal.result.is_ok
    assert removal.note == ""
    assert _make() not in _own(parent)
    assert _no_docker_run(parent)
    assert "through docker" not in caplog.text


# ── trusted images ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_with_no_trusted_image_otto_says_so_and_names_the_root_removal(parent):
    _answer(parent, _refused(**{_inspect(_REF): _fail("Error: No such image: alpine:3.20")}))

    removal = await _remove(parent)

    assert "no trusted image" in removal.note
    assert f"sudo rm -rf {_COMPOSE}" in removal.note
    assert "nothing is mounted beneath it" in removal.note
    assert "`$`" not in removal.note
    assert _no_docker_run(parent)


@pytest.mark.asyncio
async def test_a_skipped_compose_image_name_is_said(parent):
    _answer(parent, _refused())

    removal = await _remove(parent, trusted_refs=lambda: TrustedRefs((), skipped=True))

    assert "no trusted image" in removal.note
    assert "a compose image name holding `$` was not used" in removal.note


@pytest.mark.asyncio
@pytest.mark.parametrize("uncertain", [_timed_out, _never], ids=["timed-out", "never-ran"])
async def test_an_image_inspection_that_did_not_finish_stops_the_fallback(parent, uncertain):
    answer = uncertain()
    _answer(parent, _refused(**{_inspect(_REF): answer}))

    removal = await _remove(parent)

    assert removal.result is answer
    assert _no_docker_run(parent)
    assert _own(parent).count(_step1()) == 1


@pytest.mark.asyncio
async def test_the_stack_s_own_image_comes_first_and_an_id_counts_once(parent, monkeypatch):
    calls: list[str] = []

    async def inspect(host, name, *, timeout=60):
        calls.append(name)
        state = ContainerState("exited", False, _ID2, "app:1", "", [])
        return ContainerInspection(_ok("{}"), state)

    monkeypatch.setattr(docker_cli, "inspect_container", inspect)

    def refs() -> TrustedRefs:
        calls.append("trusted_refs")
        return TrustedRefs((_REF,))

    _answer(
        parent,
        _refused(
            **{
                _CONTAINERS: _ok("c1"),
                _inspect(_REF): _ok(_ID2),
                _proving(_ID2): _exit(125, "docker: Error response from daemon: bad"),
            }
        ),
    )

    removal = await _remove(parent, trusted_refs=refs)

    assert calls == ["c1", "trusted_refs"]
    assert [c for c in _own(parent) if "docker run" in c] == [_proving(_ID2)]
    assert "app:1: exit 125" in removal.note
    assert removal.note.count("exit 125") == 1


# ── the proof, the removal and the finish ────────────────────────────────


@pytest.mark.asyncio
async def test_a_proven_image_removes_what_is_left_and_the_finish_is_the_result(parent, caplog):
    _answer(parent, _refused())

    with caplog.at_level(logging.WARNING, logger="otto.docker.staging"):
        removal = await _remove(parent)

    assert _own(parent) == [
        _step1(),
        _rm(),
        _UP,
        direct_names_command(_COMPOSE),
        _CONTAINERS,
        _inspect(_REF),
        _make(),
        _proving(),
        _look(),
        _unproof(),
        _helper(["data", ".env"]),
        _step1(),
    ]
    assert removal.result.is_ok
    assert removal.note == ""
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert (
        f"{_COMPOSE} held files this login could not delete ({_REFUSED}); "
        f"otto deleted them through docker with {_REF}"
    ) in warnings[0].getMessage()


@pytest.mark.asyncio
async def test_a_proof_file_still_there_means_the_daemon_does_not_see_the_directory(parent):
    _answer(parent, _refused(**{_look(): _ok()}))

    removal = await _remove(parent)

    assert "does not see this directory" in removal.note
    assert f"sudo rm -rf {_COMPOSE}" in removal.note
    assert _helper(["data", ".env"]) not in _own(parent)
    assert _unproof() in _own(parent)
    assert _own(parent).count(_step1()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [125, 126, 127])
async def test_an_image_that_cannot_run_rm_gives_way_to_the_next(parent, code):
    _answer(
        parent,
        _refused(
            **{
                _inspect(_REF2): _ok(_ID2),
                _proving(_ID): _exit(code, "exec: rm: not found"),
                _proving(_ID2): _ok(),
                _helper(["data", ".env"], _ID2): _ok(),
            }
        ),
    )

    removal = await _remove(parent, trusted_refs=_trusted(_REF, _REF2))

    assert _proving(_ID) in _own(parent)
    assert _proving(_ID2) in _own(parent)
    assert _helper(["data", ".env"], _ID2) in _own(parent)
    assert _own(parent)[-1] == _step1()
    assert _unproof() in _own(parent)
    assert removal.note == ""


@pytest.mark.asyncio
async def test_when_no_image_can_start_each_is_quoted(parent):
    _answer(
        parent,
        _refused(
            **{
                _inspect(_REF2): _ok(_ID2),
                _proving(_ID): _exit(125, "docker: unknown flag bind-recursive"),
                _proving(_ID2): _exit(125, "docker: no such image"),
            }
        ),
    )

    removal = await _remove(parent, trusted_refs=_trusted(_REF, _REF2))

    assert f"{_REF}: exit 125 (docker: unknown flag bind-recursive)" in removal.note
    assert f"{_REF2}: exit 125 (docker: no such image)" in removal.note
    assert _unproof() in _own(parent)
    assert _own(parent).count(_step1()) == 1


@pytest.mark.asyncio
async def test_a_helper_that_fails_otherwise_stops_the_fallback(parent):
    _answer(parent, _refused(**{_proving(): _exit(1, "rm: cannot remove: Read-only file system")}))

    removal = await _remove(parent)

    assert "exited 1 (rm: cannot remove: Read-only file system)" in removal.note
    assert _unproof() in _own(parent)
    assert _helper(["data", ".env"]) not in _own(parent)
    assert _own(parent).count(_step1()) == 1


@pytest.mark.asyncio
async def test_a_proof_file_otto_cannot_create_stops_before_any_container(parent):
    _answer(parent, _refused(**{_make(): _fail(": Permission denied")}))

    removal = await _remove(parent)

    assert "could not create its test file" in removal.note
    assert _no_docker_run(parent)
    assert _unproof() not in _own(parent)


@pytest.mark.asyncio
@pytest.mark.parametrize("finish_ok", [True, False], ids=["finish-ok", "finish-fails"])
async def test_a_failed_removal_run_still_reaches_the_finish(parent, caplog, finish_ok):
    finish = _ok() if finish_ok else _fail(_REFUSED)
    _answer(
        parent,
        _refused(
            **{
                _step1(): [_fail(_REFUSED), finish],
                _helper(["data", ".env"]): _exit(1, "rm: cannot remove 'data': busy"),
            }
        ),
    )

    with caplog.at_level(logging.WARNING, logger="otto.docker.staging"):
        removal = await _remove(parent)

    assert _own(parent)[-1] == _step1()
    assert removal.result is finish
    deleted = [r for r in caplog.records if "otto deleted them through docker" in r.getMessage()]
    if finish_ok:
        assert len(deleted) == 1
        assert removal.note == ""
    else:
        assert deleted == []
        assert (
            f"a container of {_REF} ran `rm` on what was left in it and exited 1 "
            "(rm: cannot remove 'data': busy), and this login's removal then still failed"
        ) in removal.note
        assert "otto removed" not in removal.note
        assert f"sudo rm -rf {_COMPOSE}" in removal.note


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [STAGING_KEPT, STAGING_UNREADABLE])
async def test_the_guard_s_outcome_at_the_finish_is_the_answer(parent, caplog, outcome):
    guard = stack_cleanup_command(_ROOT, _KEY)
    _answer(
        parent,
        _refused(
            _TREE,
            **{guard: [_fail(_REFUSED), _ok(outcome)]},
        ),
    )

    with caplog.at_level(logging.WARNING, logger="otto.docker.staging"):
        removal = await _remove(parent, _TREE, guarded=True)

    assert _helper(["data", ".env"], path=_TREE) in _own(parent)
    assert _own(parent)[-1] == guard
    assert removal.outcome == outcome
    assert removal.note == ""
    assert "otto deleted them through docker" not in caplog.text


# ── a helper that does not finish ────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("uncertain", [_timed_out, _never], ids=["timed-out", "never-ran"])
async def test_a_proof_run_that_did_not_finish_is_removed_by_name(parent, uncertain):
    answer = uncertain()
    _answer(parent, _refused(**{_proving(): answer}))

    removal = await _remove(parent)

    assert _HELPER_RM in _own(parent)
    assert _unproof() in _own(parent)
    assert _own(parent).count(_step1()) == 1
    assert removal.result is answer
    assert _HELPER in removal.note


@pytest.mark.asyncio
async def test_a_helper_removal_otto_cannot_confirm_leaves_its_state_unknown(parent):
    _answer(parent, _refused(**{_proving(): _timed_out(), _HELPER_RM: _timed_out()}))

    removal = await _remove(parent)

    assert "its state is unknown" in removal.note


@pytest.mark.asyncio
@pytest.mark.parametrize("uncertain", [_timed_out, _never], ids=["timed-out", "never-ran"])
async def test_a_removal_run_that_did_not_finish_stops_before_the_finish(parent, uncertain):
    answer = uncertain()
    _answer(parent, _refused(**{_helper(["data", ".env"]): answer}))

    removal = await _remove(parent)

    assert _HELPER_RM in _own(parent)
    assert _unproof() in _own(parent)
    assert _own(parent).count(_step1()) == 1
    assert removal.result is answer


@pytest.mark.asyncio
async def test_a_cancellation_during_the_helper_is_re_raised_after_its_removal(parent):
    _answer(parent, _refused(**{_proving(): asyncio.CancelledError()}))

    with pytest.raises(asyncio.CancelledError):
        await _remove(parent)

    assert _HELPER_RM in _own(parent)
    assert _unproof() in _own(parent)
    assert _own(parent).count(_step1()) == 1


# ── what is refused before any command ───────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["..", ".", "a/b", ""])
async def test_a_key_that_is_not_one_component_is_refused(parent, key):
    with pytest.raises(StagingRefusedError):
        await remove_staging_path(parent, _ROOT / "x", key=key)
    assert parent.exec.call_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path", [_ROOT, _TREE / "build", _COMPOSE / "0", Path("/tmp/elsewhere") / _KEY]
)
async def test_a_path_that_is_neither_shape_is_refused(parent, path):
    with pytest.raises(StagingRefusedError):
        await remove_staging_path(parent, path, key=_KEY)
    assert parent.exec.call_count == 0


# ── names, the proof file under cancellation, a failed container listing ──


@pytest.mark.asyncio
async def test_a_name_holding_a_carriage_return_stays_one_operand(parent):
    name = "x\r.."
    _answer(
        parent,
        _refused(**{direct_names_command(_COMPOSE): _ok(name), _helper([name]): _ok()}),
    )

    removal = await _remove(parent)

    assert _helper([name]) in _own(parent)
    assert removal.note == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [".", "..", "a/b"])
async def test_a_listed_name_that_is_not_one_entry_is_refused(parent, name):
    _answer(parent, _refused(**{direct_names_command(_COMPOSE): _ok(f"data\n{name}")}))

    removal = await _remove(parent, trusted_refs=_never_called)

    assert "is not a single file name" in removal.note
    assert _no_docker_run(parent)


@pytest.mark.asyncio
async def test_a_cancellation_while_looking_for_the_proof_file_still_removes_it(parent):
    _answer(parent, _refused(**{_look(): asyncio.CancelledError()}))

    with pytest.raises(asyncio.CancelledError):
        await _remove(parent)

    assert _unproof() in _own(parent)
    assert _own(parent).count(_step1()) == 1


@pytest.mark.asyncio
async def test_a_failed_container_listing_still_uses_the_caller_s_images(parent):
    _answer(parent, _refused(**{_CONTAINERS: _fail("Cannot connect to the Docker daemon")}))

    removal = await _remove(parent)

    assert _inspect(_REF) in _own(parent)
    assert _helper(["data", ".env"]) in _own(parent)
    assert removal.result.is_ok
    assert removal.note == ""


# ── the three sites that remove a stack's staging ────────────────────────


async def _cleanup_site(parent, trusted_refs):
    from otto.docker.staging import remove_project_tree

    removal = await remove_project_tree(parent, _KEY, stack=True, trusted_refs=trusted_refs)
    return removal.result


async def _compose_site(parent, trusted_refs):
    from otto.docker.staging import stage_compose_files

    return await stage_compose_files(parent, _KEY, [], trusted_refs=trusted_refs)


async def _use_case_site(parent, trusted_refs):
    from otto.docker.staging import stage_use_case

    return await stage_use_case(parent, _KEY, [], "", trusted_refs=trusted_refs)


_SITES = [
    pytest.param(_cleanup_site, _TREE, stack_cleanup_command(_ROOT, _KEY), id="cleanup"),
    pytest.param(_compose_site, _COMPOSE, _step1(), id="compose-files"),
    pytest.param(_use_case_site, _COMPOSE, _step1(), id="use-case"),
]


def _removal_phase(parent, step1: str) -> "list[str]":
    """The commands up to and including the last run of *step1*: the removal, not the staging."""
    own = _own(parent)
    last = len(own) - 1 - own[::-1].index(step1)
    return own[: last + 1]


@pytest.mark.asyncio
@pytest.mark.parametrize(("site", "path", "step1"), _SITES)
async def test_each_site_sends_today_s_removal_alone_when_it_works(parent, site, path, step1):
    await site(parent, _never_called)

    assert _removal_phase(parent, step1) == [step1]
    assert _no_docker_run(parent)


@pytest.mark.asyncio
@pytest.mark.parametrize(("site", "path", "step1"), _SITES)
async def test_each_site_removes_what_the_login_cannot_through_the_same_helper(
    parent, site, path, step1
):
    """Given the same refused tree, every site runs the same helper containers on its path."""
    answers = _refused(path)
    if step1 != _step1(path):
        answers.pop(_step1(path))
        answers[step1] = [_fail(_REFUSED), _ok()]

    _answer(parent, answers)

    await site(parent, _trusted())

    def normalised(commands):
        return [c.replace(str(path), "<path>") for c in commands]

    helpers = normalised(c for c in _own(parent) if "docker run" in c)
    assert helpers == normalised([_proving(path=path), _helper(["data", ".env"], path=path)])
    assert "<path>" in helpers[0]
    assert _own(parent).count(step1) == 2


@pytest.mark.asyncio
async def test_cleanup_reports_a_refusal_by_its_first_line_and_the_note(
    parent, monkeypatch, tmp_path
):
    """`rm` prints a line per file it could not remove; cleanup's message carries the first."""
    from otto.docker.compose import remove_project_staging
    from otto.docker.staging import present_roots_command

    from .test_compose import _make_project

    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    parent.source_lab = "unix"
    use_case = "unix-project1-u"
    listing = present_roots_command(_ROOT, [_KEY, use_case])
    guarded = stack_cleanup_command(_ROOT, _KEY)
    _answer(
        parent,
        {
            listing: _ok(f"{_TREE}\n"),
            guarded: _fail(f"{_REFUSED}\nrm: can't remove '/x/data/other': Permission denied"),
            _UP: _ok("3f2a9c"),
        },
    )

    result = await remove_project_staging(parent, _make_project(tmp_path))

    assert result.status is Status.Failed
    assert f"{_KEY}: this login could not delete {_TREE} ({_REFUSED}); " in result.msg
    assert label_down_command(_KEY) in result.msg
    assert "/x/data/other" not in result.msg
    assert _no_docker_run(parent)


@pytest.mark.asyncio
@pytest.mark.parametrize("site", [_compose_site, _use_case_site], ids=["compose-files", "use-case"])
async def test_staging_s_failure_is_its_own_framing_then_the_note(parent, site):
    from otto.host.errors import HostCommandError

    _answer(parent, _refused(**{_UP: _ok("3f2a9c")}))

    with pytest.raises(HostCommandError) as raised:
        await site(parent, _never_called)

    assert str(raised.value).startswith(
        f"failed to prepare the compose staging dir {_COMPOSE} on the parent; "
        f"this login could not delete {_COMPOSE} ({_REFUSED}); "
    )
    assert str(raised.value).count(_REFUSED) == 1
    assert label_down_command(_KEY) in str(raised.value)


@pytest.mark.asyncio
async def test_a_skipped_compose_image_name_reaches_staging_s_message(parent, tmp_path):
    """An `image:` holding `$` and no declared image: the raised message says why none ran."""
    from otto.config.scope import DockerCompose
    from otto.docker.compose import _compose_texts
    from otto.docker.staging import stage_compose_files, trusted_refs_for
    from otto.host.errors import HostCommandError

    compose = tmp_path / "compose.yml"
    compose.write_text("services:\n  web:\n    image: ${WEB}\n")
    composes = [DockerCompose(path=compose, name="core", services=("web",))]
    _answer(parent, _refused())

    with pytest.raises(HostCommandError) as raised:
        await stage_compose_files(
            parent,
            _KEY,
            composes,
            trusted_refs=lambda: trusted_refs_for([], _compose_texts(composes)),
        )

    assert "no trusted image was found" in str(raised.value)
    assert "a compose image name holding `$` was not used, since otto does not interpolate" in str(
        raised.value
    )
    assert _no_docker_run(parent)


# ── removal as root, once the docker route stopped (#1895) ───────────────

_NO_IMAGE = _inspect(_REF)
_MOUNTS = staging.mounts_beneath_command(_COMPOSE)
_ROOT_RM = _rm(_COMPOSE)


@pytest.fixture
def elevates(monkeypatch, parent):
    """The parent can elevate; its root work is recorded and answered from a queue.

    The removal goes through the shared dispatch (``root_work_results``),
    which reaches the host's own ``run(..., sudo=True)``.
    """
    from unittest.mock import AsyncMock

    from otto.result import Results

    asked = []

    async def usable(host):
        asked.append(host)
        return True

    monkeypatch.setattr(privilege, "elevation_usable", usable)
    object.__setattr__(parent, "root_work_needs_sudo", lambda: True)
    answers = [_ok()]

    async def run(cmd, **kwargs):
        one = answers.pop(0) if len(answers) > 1 else answers[0]
        return Results.collect(items=[one])

    mock = AsyncMock(side_effect=run)
    object.__setattr__(parent, "run", mock)
    return type("Elevates", (), {"asked": asked, "run": mock, "answers": answers})


def _root_runs(elevates) -> "list[tuple[str, bool]]":
    return [(c.args[0], c.kwargs.get("sudo")) for c in elevates.run.call_args_list]


@pytest.mark.asyncio
async def test_with_no_trusted_image_a_parent_that_elevates_removes_it_as_root(
    parent, elevates, caplog
):
    _answer(parent, _refused(**{_NO_IMAGE: _fail("Error: No such image: alpine:3.20")}))

    with caplog.at_level(logging.WARNING, logger="otto.docker.staging"):
        removal = await _remove(parent)

    assert removal.result.is_ok
    assert removal.note == ""
    assert _root_runs(elevates) == [(_ROOT_RM, True)]
    own = _own(parent)
    assert own.index(_MOUNTS) < len(own) - 1
    assert own[-1] == _step1()
    assert _no_docker_run(parent)
    assert "no trusted image was found" in caplog.text
    assert "otto deleted it as root" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stopped",
    [
        pytest.param({_NO_IMAGE: _fail("Error: No such image")}, id="no-image"),
        pytest.param({_proving(): _exit(125, "unknown option bind-recursive")}, id="docker-old"),
        pytest.param({_look(): _ok()}, id="daemon-does-not-see-it"),
        pytest.param({_step1(): [_fail(_REFUSED), _fail("rm: busy"), _ok()]}, id="finish-failed"),
    ],
)
async def test_every_stop_that_names_a_root_removal_now_runs_it(parent, elevates, stopped):
    _answer(parent, _refused(**stopped))

    removal = await _remove(parent)

    assert removal.result.is_ok, removal.note
    assert removal.note == ""
    assert _root_runs(elevates) == [(_ROOT_RM, True)]


@pytest.mark.asyncio
async def test_a_parent_that_cannot_elevate_keeps_today_s_failure_and_says_why(parent, monkeypatch):
    async def usable(host):
        return "`sudo -n true` it exited 1 (no password held)"

    monkeypatch.setattr(privilege, "elevation_usable", usable)
    _answer(parent, _refused(**{_NO_IMAGE: _fail("Error: No such image")}))

    removal = await _remove(parent)

    assert not removal.result.is_ok
    assert (
        "otto did not delete it as root: this login cannot elevate on test3 "
        "(`sudo -n true` it exited 1 (no password held))" in removal.note
    )
    assert f"sudo rm -rf {_COMPOSE}" in removal.note
    assert _MOUNTS not in _own(parent)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stopped",
    [
        pytest.param({_UP: _ok("abc123")}, id="running"),
        pytest.param({direct_names_command(_COMPOSE): _exit(3)}, id="newline-name"),
    ],
)
async def test_a_stop_before_the_checks_passed_never_elevates(parent, elevates, stopped):
    _answer(parent, _refused(**stopped))

    removal = await _remove(parent)

    assert not removal.result.is_ok
    assert elevates.asked == []
    assert elevates.run.call_count == 0
    assert "as root" not in removal.note


@pytest.mark.asyncio
async def test_a_shape_check_that_fails_never_elevates(parent, elevates):
    tables = _tables()
    tables[_COMPOSE] = "directory 0 755"
    _answer(parent, _refused(), paths=tables)

    removal = await _remove(parent)

    assert "the shape check failed" in removal.note
    assert elevates.asked == []
    assert elevates.run.call_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mounts", "said"),
    [
        (_exit(3, f"{_COMPOSE}/data"), f"something is mounted at or beneath it ({_COMPOSE}/data)"),
        (_exit(127, "awk: not found"), "it could not read the mount table (awk: not found)"),
        (_timed_out(), "checking the mounts beneath it timed out"),
    ],
    ids=["mounted", "unreadable", "timed-out"],
)
async def test_a_mount_beneath_it_or_one_otto_cannot_rule_out_stops_root(
    parent, elevates, mounts, said
):
    _answer(parent, _refused(**{_NO_IMAGE: _fail("Error: No such image"), _MOUNTS: mounts}))

    removal = await _remove(parent)

    assert not removal.result.is_ok
    assert f"otto did not delete it as root: {said}" in removal.note
    assert elevates.run.call_count == 0


@pytest.mark.asyncio
async def test_a_root_removal_that_fails_is_the_result_and_said(parent, elevates):
    elevates.answers[:] = [_fail("rm: cannot remove 'x': Device or resource busy")]
    _answer(parent, _refused(**{_NO_IMAGE: _fail("Error: No such image")}))

    removal = await _remove(parent)

    assert not removal.result.is_ok
    assert (
        "otto's removal of it as root failed: rm: cannot remove 'x': Device or resource busy"
        in removal.note
    )
    assert f"sudo rm -rf {_COMPOSE}" in removal.note


@pytest.mark.asyncio
async def test_the_cleanup_guard_s_outcome_after_the_root_removal_is_the_answer(parent, elevates):
    guard = stack_cleanup_command(_ROOT, _KEY)
    tree_rm = _rm(_TREE)
    _answer(
        parent,
        {
            guard: [_fail(_REFUSED), _ok(STAGING_KEPT)],
            direct_names_command(_TREE): _ok("compose"),
            _NO_IMAGE: _fail("Error: No such image"),
            _UP: _ok(),
            _CONTAINERS: _ok(),
        },
    )

    removal = await _remove(parent, _TREE, guarded=True)

    assert removal.outcome == STAGING_KEPT
    assert _root_runs(elevates) == [(tree_rm, True)]


def test_the_mount_check_reads_the_path_from_the_environment():
    """A path is never spliced into the awk program, where awk would expand it."""
    command = staging.mounts_beneath_command(Path("/tmp/otto-docker-u/k/compose"))
    assert command.startswith("P=/tmp/otto-docker-u/k/compose awk ")
    assert command.endswith(" /proc/self/mountinfo")
    assert "otto-docker-u" not in command.split(" awk ", 1)[1]
