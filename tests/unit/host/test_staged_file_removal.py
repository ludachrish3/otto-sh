"""Cleanup removes the files otto staged: the shared spellings, the eligibility rule, the step.

The step is :meth:`~otto.host.host.BaseHost.remove_staged_files` and its question
:meth:`~otto.host.host.BaseHost.staged_files_absent`. What these pin: ONE function names
where an entry's staged file is, ONE builder spells "remove this directory if it is empty",
one rule says which entries are covered, and the two verbs send one command each, framed
and parsed fail-closed. The orders of the cleanup verbs and the dispatch are pinned beside
the verbs (``test_host_lifecycle_filters.py``, ``tests/unit/project/test_actions.py``).
"""

from pathlib import Path, PurePosixPath

import pytest

from otto.utils import Status

# ── the shared spellings ─────────────────────────────────────────────────────


def test_staged_file_is_the_directory_joined_with_the_artifact_basename():
    from otto.host.product import staged_file

    assert staged_file(Path("/opt/otto"), Path("build/out/app.bin")) == Path("/opt/otto/app.bin")
    assert staged_file("/opt/otto", "app.bin") == Path("/opt/otto/app.bin")


def test_the_staged_path_of_an_entry_resolves_its_directory_through_the_host():
    import asyncio

    from otto.host.product import ShellProduct, staged_path

    class _Home:
        id = "h1"
        default_dest_dir = Path()
        products = ()

        async def login_home(self):
            return Path("/home/u")

    product = ShellProduct(artifact=Path("x/app.bin"), name="app")
    declared = ShellProduct(artifact=Path("x/app.bin"), name="d", stage_dir=Path("/opt/otto"))
    assert asyncio.run(staged_path(product, _Home())) == Path("/home/u/app.bin")
    assert asyncio.run(staged_path(declared, _Home())) == Path("/opt/otto/app.bin")


def test_rm_f_command_quotes_the_path():
    from otto.host.shell_quote import rm_f_command

    assert rm_f_command("/opt/o t/app.bin") == "rm -f '/opt/o t/app.bin'"
    assert rm_f_command(PurePosixPath("/opt/otto/app.bin")) == "rm -f /opt/otto/app.bin"


def test_rmdir_if_empty_is_quiet_and_never_fails():
    from otto.host.shell_quote import rmdir_if_empty

    assert rmdir_if_empty("/a/b", "/a") == "{ rmdir /a/b /a 2>/dev/null || true; }"
    assert rmdir_if_empty("/a b") == "{ rmdir '/a b' 2>/dev/null || true; }"


def test_the_docker_build_input_cleanup_uses_the_shared_rmdir_builder():
    from otto.docker.staging import build_input_cleanup_command
    from otto.host.shell_quote import rmdir_if_empty

    command = build_input_cleanup_command(Path("/tmp/r"), "p", Path("/tmp/r/p/build/x"))
    assert command.endswith(f"&& {rmdir_if_empty('/tmp/r/p/build', '/tmp/r/p')}")


# ── which entries are covered ────────────────────────────────────────────────


def _custom_stage_product(*, from_class_entry=True):
    """A ``ShellProduct`` subclass whose ``stage`` is code of its own.

    Stamped with a ``class =`` entry as the registry stamps one, unless
    *from_class_entry* is false (a provider built it).
    """
    from otto.declared import DeclaredEntry
    from otto.host.product import ShellProduct

    class _Custom(ShellProduct):
        async def stage(self, host):
            return await super().stage(host)

    product = _Custom(artifact=Path("x/custom.bin"), name="custom", stage_dir=Path("/opt/c"))
    if from_class_entry:
        product.source_entry = DeclaredEntry(
            name="custom",
            kind=None,
            seam="products",
            owner=None,
            base_dir=Path("/sut"),
            cls="tests.unit.host.test_staged_file_removal:_Custom",
        )
    return product


def _entries(tmp_path):
    """One of each kind the rule names, plus the ones it leaves out."""
    from otto.host.docker_image_kind import DockerImageProduct
    from otto.host.kmod_kind import KmodProduct
    from otto.host.kmod_tool_kind import KmodcovTool, KmodTool
    from otto.host.product import ShellProduct

    return {
        "shell": ShellProduct(artifact=Path("x/app.bin"), name="shell"),
        "tarball": DockerImageProduct(
            artifact=Path("x/img.tar"), name="tarball", image="x/img.tar", is_tarball=True
        ),
        "reference": DockerImageProduct(artifact=Path("nginx"), name="reference", image="nginx"),
        "kmod": KmodProduct(artifact=tmp_path / "m.ko", name="kmod"),
        "kmod-tool": KmodTool(name="kmod-tool", artifact=tmp_path / "t.ko"),
        "kmodcov-tool": KmodcovTool(name="kmodcov-tool", artifact=tmp_path / "c.ko"),
    }


def test_every_kind_that_stages_a_file_is_covered_and_a_reference_image_is_not(
    recording_host, tmp_path
):
    from otto.host.staged_files import staged_entries

    recording_host.default_dest_dir = Path("/srv/stage")
    entries = _entries(tmp_path)
    covered = staged_entries(recording_host, list(entries.values()))
    assert [e.name for e in covered] == ["shell", "tarball", "kmod", "kmod-tool", "kmodcov-tool"]


def test_a_class_entry_that_replaced_stage_is_not_covered(recording_host):
    from otto.host.staged_files import staged_entries

    assert staged_entries(recording_host, [_custom_stage_product()]) == []


@pytest.mark.parametrize("with_plan", [False, True], ids=["stage-only", "stage-and-plan"])
@pytest.mark.parametrize("stem", ["shell", "tarball", "kmod", "kmod-tool", "kmodcov-tool"])
def test_a_class_entry_of_each_staging_kind_that_replaced_stage_is_not_covered(
    recording_host, tmp_path, stem, with_plan
):
    """Asked of the kind class, never of ``plan``: replacing both changes nothing."""
    import dataclasses

    from otto.declared import DeclaredEntry
    from otto.host.staged_files import staged_entries

    recording_host.default_dest_dir = Path("/srv/stage")
    kind_item = _entries(tmp_path)[stem]
    kind_cls = type(kind_item)

    async def stage(self, host):
        return None

    body = {"stage": stage}
    if with_plan:
        body["plan"] = kind_cls.plan
    sub = type(f"Custom{kind_cls.__name__}", (kind_cls,), body)
    item = sub(
        **{f.name: getattr(kind_item, f.name) for f in dataclasses.fields(kind_item) if f.init}
    )
    seam = "dev_tools" if "tool" in stem else "products"
    item.source_entry = DeclaredEntry(
        name=item.name, kind=None, seam=seam, owner=None, base_dir=Path("/sut"), cls="m:Sub"
    )
    assert staged_entries(recording_host, [kind_item]) == [kind_item]
    assert staged_entries(recording_host, [item]) == []


def test_a_provider_class_that_replaced_stage_stays_covered(recording_host):
    from otto.host.staged_files import staged_entries

    product = _custom_stage_product(from_class_entry=False)
    assert staged_entries(recording_host, [product]) == [product]


def test_a_provider_product_without_an_artifact_is_not_covered(recording_host):
    from otto.host.staged_files import staged_entries

    class _NoFile:
        name = "bare"
        stages_artifact = True

    assert staged_entries(recording_host, [_NoFile()]) == []


def test_an_embedded_host_is_sent_nothing():
    from otto.host.command_frame import ZephyrFrame
    from otto.host.element import Element
    from otto.host.embedded_host import EmbeddedHost
    from otto.host.product import ShellProduct
    from otto.host.staged_files import staged_entries
    from otto.logger.mode import LogMode

    board = EmbeddedHost(
        ip="192.0.2.1",
        element=Element(name="zephyr37_fat"),
        log=LogMode.QUIET,
        command_frame=ZephyrFrame(),
    )
    shell = ShellProduct(artifact=Path("x/app.bin"), name="shell", stage_dir=Path("/opt/otto"))
    assert staged_entries(board, [shell]) == []


def test_an_entry_with_no_staging_destination_at_all_is_not_covered(recording_host):
    """No declared directory, no default_dest_dir, a host with no login-home concept."""
    from otto.host.product import ShellProduct
    from otto.host.staged_files import staged_entries

    bare = ShellProduct(artifact=Path("x/app.bin"), name="shell")
    assert staged_entries(recording_host, [bare]) == []

    async def _home():
        return Path("/home/u")

    recording_host.login_home = _home  # a host WITH a login home: the destination exists
    assert staged_entries(recording_host, [bare]) == [bare]


@pytest.mark.asyncio
async def test_a_local_entry_staged_onto_its_own_artifact_is_left_alone(recording_host, tmp_path):
    """``shutil.copy2`` refuses to copy a file onto itself; the file is the user's build output."""
    from otto.host.local_host import LocalHost
    from otto.host.product import ShellProduct
    from otto.host.staged_files import staged_entries, staged_files_left

    own = ShellProduct(artifact=tmp_path / "app.bin", name="own", stage_dir=tmp_path)
    elsewhere = ShellProduct(
        artifact=tmp_path / "app.bin", name="elsewhere", stage_dir=tmp_path / "stage"
    )
    local = LocalHost()
    assert staged_entries(local, [own, elsewhere]) == [elsewhere]
    assert await staged_files_left(local, [own]) == []  # nothing probed: it was never staged
    # the same declaration on a remote host stages a copy there, so it is covered
    assert staged_entries(recording_host, [own, elsewhere]) == [own, elsewhere]


# ── the removal and the question ─────────────────────────────────────────────


def _two(recording_host, tmp_path):
    """A product that declares its stage directory, a tool that falls to default_dest_dir."""
    from otto.host.kmod_tool_kind import KmodTool
    from otto.host.product import ShellProduct

    recording_host.default_dest_dir = Path("/srv/stage")
    app = ShellProduct(artifact=Path("x/app.bin"), name="app", stage_dir=Path("/opt/otto/app"))
    tool = KmodTool(name="probe", artifact=tmp_path / "probe.ko")
    recording_host.products = [app]
    recording_host.dev_tools = [tool]
    return app, tool


_REMOVAL = (
    "printf '\\n%s\\n' otto-staged-removal\n"
    'rm -f /opt/otto/app/app.bin 2>&1; echo "otto-staged-rm 0 $?"\n'
    'rm -f /srv/stage/probe.ko 2>&1; echo "otto-staged-rm 1 $?"\n'
    '{ for d in /opt/otto/app; do test -k "$d" || rmdir "$d" 2>/dev/null; done; true; }\n'
    "if test -e /opt/otto/app || test -L /opt/otto/app; then echo 'otto-staged-dir 0 kept'; fi"
)


def _removed_ok(*, kept=False):
    lines = ["otto-staged-removal", "otto-staged-rm 0 0", "otto-staged-rm 1 0"]
    return "\n".join(lines + (["otto-staged-dir 0 kept"] if kept else []))


@pytest.mark.asyncio
async def test_the_removal_is_one_command_over_every_covered_entry(recording_host, tmp_path):
    _two(recording_host, tmp_path)
    recording_host.script_exec(_removed_ok())
    result = await recording_host.remove_staged_files()
    assert result.is_ok
    assert recording_host.exec_calls == [_REMOVAL]


@pytest.mark.asyncio
async def test_the_removal_is_scoped_by_owner(recording_host, tmp_path):
    app, tool = _two(recording_host, tmp_path)
    app.owner, tool.owner = "A", "B"
    recording_host.script_exec("otto-staged-removal\notto-staged-rm 0 0\notto-staged-dir 0 kept")
    assert (await recording_host.remove_staged_files(owner="A")).is_ok
    [sent] = recording_host.exec_calls
    assert "app.bin" in sent
    assert "probe.ko" not in sent


@pytest.mark.asyncio
async def test_nothing_is_sent_when_no_entry_is_covered(recording_host):
    assert (await recording_host.remove_staged_files()).is_ok
    assert recording_host.exec_calls == []


@pytest.mark.asyncio
async def test_a_default_stage_directory_is_never_tried(recording_host, tmp_path):
    from otto.host.kmod_tool_kind import KmodTool

    recording_host.default_dest_dir = Path("/srv/stage")
    recording_host.dev_tools = [KmodTool(name="probe", artifact=tmp_path / "probe.ko")]
    recording_host.script_exec("otto-staged-removal\notto-staged-rm 0 0")
    assert (await recording_host.remove_staged_files()).is_ok
    [sent] = recording_host.exec_calls
    assert "rmdir" not in sent


@pytest.mark.asyncio
async def test_a_shared_and_a_nested_stage_directory_are_tried_once_deepest_first(
    recording_host,
):
    from otto.host.product import ShellProduct

    recording_host.products = [
        ShellProduct(artifact=Path("a.bin"), name="a", stage_dir=Path("/opt/otto")),
        ShellProduct(artifact=Path("b.bin"), name="b", stage_dir=Path("/opt/otto/deep/er")),
        ShellProduct(artifact=Path("c.bin"), name="c", stage_dir=Path("/opt/otto")),
    ]
    recording_host.script_exec(
        "otto-staged-removal\n" + "\n".join(f"otto-staged-rm {i} 0" for i in range(3))
    )
    assert (await recording_host.remove_staged_files()).is_ok
    [sent] = recording_host.exec_calls
    assert (
        '{ for d in /opt/otto/deep/er /opt/otto; do test -k "$d" || rmdir "$d" 2>/dev/null; '
        "done; true; }"
    ) in sent


@pytest.mark.asyncio
async def test_a_single_component_directory_is_never_tried(recording_host):
    from otto.host.product import ShellProduct
    from otto.host.staged_files import declared_stage_dirs

    entries = [
        ShellProduct(artifact=Path("a.bin"), name="a", stage_dir=Path("/tmp")),
        ShellProduct(artifact=Path("b.bin"), name="b", stage_dir=Path("/opt")),
        ShellProduct(artifact=Path("c.bin"), name="c", stage_dir=Path("/opt/otto/app")),
    ]
    assert declared_stage_dirs(entries, host=recording_host) == ["/opt/otto/app"]
    recording_host.products = entries[:2]
    recording_host.script_exec("otto-staged-removal\notto-staged-rm 0 0\notto-staged-rm 1 0")
    assert (await recording_host.remove_staged_files()).is_ok
    [sent] = recording_host.exec_calls
    assert "rmdir" not in sent
    assert "/tmp/a.bin" in sent  # the files are still removed


@pytest.mark.asyncio
async def test_a_kept_directory_is_logged_and_is_not_a_failure(recording_host, tmp_path, caplog):
    import logging

    _two(recording_host, tmp_path)
    recording_host.script_exec(_removed_ok(kept=True))
    with caplog.at_level(logging.INFO, logger="otto.host.staged_files"):
        result = await recording_host.remove_staged_files()
    assert result.is_ok
    assert [r.getMessage() for r in caplog.records] == [
        "stage directory /opt/otto/app kept: not empty, sticky, or the session cannot remove it"
    ]


@pytest.mark.asyncio
async def test_a_file_that_cannot_be_removed_is_an_error_naming_it(recording_host, tmp_path):
    _two(recording_host, tmp_path)
    recording_host.script_exec(
        "otto-staged-removal\n"
        "rm: cannot remove '/opt/otto/app/app.bin': Permission denied\n"
        "otto-staged-rm 0 1\n"
        "otto-staged-rm 1 0\n"
    )
    result = await recording_host.remove_staged_files()
    assert result.status is Status.Error
    assert result.msg == (
        "h1: cleanup left staged files: /opt/otto/app/app.bin: "
        "rm: cannot remove '/opt/otto/app/app.bin': Permission denied"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        "",
        "otto-staged-removal\notto-staged-rm 0 0",
        "otto-staged-removal\notto-staged-rm 1 0\notto-staged-rm 0 0",
        "otto-staged-removal\notto-staged-rm 0 0\notto-staged-rm 1 0\nsurprise",
        "otto-staged-removal\notto-staged-rm 0 0\notto-staged-rm 1 0\notto-staged-dir 3 kept",
    ],
)
async def test_an_answer_that_is_not_exactly_framed_is_an_error(recording_host, tmp_path, answer):
    _two(recording_host, tmp_path)
    recording_host.script_exec(answer)
    result = await recording_host.remove_staged_files()
    assert result.status is Status.Error
    assert "staged-file removal output was incomplete" in result.msg


@pytest.mark.asyncio
async def test_a_dry_run_declines_and_sends_nothing(recording_host, tmp_path):
    from tests.conftest import active_context

    _two(recording_host, tmp_path)
    with active_context(dry_run=True):
        result = await recording_host.remove_staged_files()
    assert result.status is Status.NotRun
    assert recording_host.exec_calls == []


@pytest.mark.asyncio
async def test_a_failed_home_discovery_is_an_error_never_nothing_staged(recording_host):
    from otto.host.errors import HostCommandError
    from otto.host.product import ShellProduct

    async def _home():
        raise HostCommandError("h1: could not read the login user's home directory")

    recording_host.login_home = _home
    recording_host.products = [ShellProduct(artifact=Path("a.bin"), name="a")]
    result = await recording_host.remove_staged_files()
    assert result.status is Status.Error
    assert "could not read the login user's home directory" in result.msg
    assert recording_host.exec_calls == []


@pytest.mark.asyncio
async def test_cleanup_twice_is_the_same_command_and_still_success(recording_host, tmp_path):
    _two(recording_host, tmp_path)
    recording_host.script_exec(_removed_ok())
    recording_host.script_exec(_removed_ok())
    assert (await recording_host.remove_staged_files()).is_ok
    assert (await recording_host.remove_staged_files()).is_ok
    assert recording_host.exec_calls[0] == recording_host.exec_calls[1]


@pytest.mark.asyncio
async def test_a_container_host_runs_the_removal_and_the_probe_as_root(tmp_path):
    from unittest.mock import MagicMock

    from otto.host.docker_host import DockerContainerHost
    from otto.host.product import ShellProduct
    from otto.result import CommandResult

    sent = []

    class _Box(DockerContainerHost):
        async def exec(self, cmd, **kwargs):
            sent.append((cmd, kwargs.get("user")))
            word = "removal" if "otto-staged-removal" in cmd else "probe"
            body = (
                "otto-staged-removal\notto-staged-rm 0 0"
                if word == "removal"
                else "otto-staged-probe\notto-staged 0 absent"
            )
            return CommandResult(status=Status.Success, output=body, command=cmd, retcode=0)

    parent = MagicMock()
    parent.id = "parent"
    box = _Box(
        parent=parent,
        container_id="abc123def456",
        project="p",
        service="api",
        compose_project="otto-p",
    )
    box.products = [ShellProduct(artifact=Path("a.bin"), name="a", stage_dir=Path("/opt/a"))]
    assert (await box.remove_staged_files()).is_ok
    assert await box.staged_files_absent() is True
    assert [user for _cmd, user in sent] == ["root", "root"]


# ── the question ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("words", "absent"),
    [(("absent", "absent"), True), (("absent", "present"), False), (("present", "present"), False)],
)
async def test_the_question_is_true_only_when_every_file_is_confirmed_absent(
    recording_host, tmp_path, words, absent
):
    _two(recording_host, tmp_path)
    answer = "otto-staged-probe\n" + "\n".join(f"otto-staged {i} {w}" for i, w in enumerate(words))
    recording_host.script_exec(answer)
    assert await recording_host.staged_files_absent() is absent


@pytest.mark.asyncio
async def test_the_question_is_one_command_asking_the_removals_paths(recording_host, tmp_path):
    _two(recording_host, tmp_path)
    recording_host.script_exec("otto-staged-probe\notto-staged 0 absent\notto-staged 1 absent")
    await recording_host.staged_files_absent()
    [sent] = recording_host.exec_calls
    assert sent.splitlines()[0] == "printf '\\n%s\\n' otto-staged-probe"
    assert sent.count("if { __otto_d=") == 2
    # A dangling symlink is present: the probe asks -L as well as -e, and climbs past neither.
    assert "test -e /opt/otto/app/app.bin || test -L /opt/otto/app/app.bin" in sent
    assert "test -e /srv/stage/probe.ko || test -L /srv/stage/probe.ko" in sent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        "otto-staged-probe\notto-staged 0 unknown\notto-staged 1 absent",
        "otto-staged-probe\notto-staged 0 absent",
        "otto-staged 0 absent\notto-staged 1 absent",
        "otto-staged-probe\notto-staged 0 absent\notto-staged 1 maybe",
        "",
    ],
)
async def test_a_path_it_cannot_look_at_or_a_probe_that_did_not_answer_raises(
    recording_host, tmp_path, answer
):
    from otto.host.errors import HostCommandError

    _two(recording_host, tmp_path)
    recording_host.script_exec(answer)
    with pytest.raises(HostCommandError, match="cannot tell"):
        await recording_host.staged_files_absent()


@pytest.mark.asyncio
async def test_a_failed_home_discovery_makes_the_question_raise(recording_host):
    from otto.host.errors import HostCommandError
    from otto.host.product import ShellProduct

    async def _home():
        raise HostCommandError("h1: could not read the login user's home directory")

    recording_host.login_home = _home
    recording_host.products = [ShellProduct(artifact=Path("a.bin"), name="a")]
    with pytest.raises(HostCommandError, match="home directory"):
        await recording_host.staged_files_absent()


@pytest.mark.asyncio
async def test_the_question_refuses_under_a_dry_run(recording_host, tmp_path):
    from otto.result import CommandNotRunError
    from tests.conftest import active_context

    _two(recording_host, tmp_path)
    with active_context(dry_run=True), pytest.raises(CommandNotRunError):
        await recording_host.staged_files_absent()
    assert recording_host.exec_calls == []


@pytest.mark.asyncio
async def test_the_question_with_nothing_covered_sends_nothing_and_is_true(recording_host):
    assert await recording_host.staged_files_absent() is True
    assert recording_host.exec_calls == []


@pytest.mark.asyncio
async def test_the_probe_is_true_to_a_real_shell(tmp_path):
    """Run both scripts through ``sh``: removed, a dangling symlink, a hidden parent."""
    import subprocess

    from otto.host.staged_files import _parse_probe, _parse_removal, probe_script, removal_script

    kept = tmp_path / "kept"
    kept.mkdir()
    (kept / "other").write_text("x")
    emptied = tmp_path / "emptied"
    emptied.mkdir()
    gone = emptied / "app.bin"
    gone.write_text("x")
    dangling = kept / "link.bin"
    dangling.symlink_to(tmp_path / "nowhere")
    paths = [gone, dangling, kept / "absent.bin"]
    sticky = tmp_path / "sticky"
    sticky.mkdir()
    sticky.chmod(0o1777)
    dirs = [str(kept), str(sticky), str(emptied)]

    def sh(script):
        return subprocess.run(
            ["sh", "-c", script], capture_output=True, text=True, check=True
        ).stdout

    before = _parse_probe(sh(probe_script(paths)), 3)
    assert before == ["present", "present", "absent"]
    errors, left = _parse_removal(sh(removal_script(paths, dirs)), 3, 3)
    assert errors == [None, None, None]
    assert left == [0, 1]  # kept holds `other`, sticky is never removed; emptied is gone
    assert _parse_probe(sh(probe_script(paths)), 3) == ["absent", "absent", "absent"]
    assert not emptied.exists()
    assert (kept / "other").exists()
    assert sticky.is_dir()


# ── two entries staging one file into the discovered home (#1251) ────────────


def _colliding_home_host(recording_host):
    """A host that discovers ``/home/u``, with one entry falling back to it and one declaring it."""
    from otto.host.product import ShellProduct

    recording_host.cached_login_home = None

    async def _home():
        if recording_host.cached_login_home is None:
            recording_host.cached_login_home = Path("/home/u")
        return recording_host.cached_login_home

    recording_host.login_home = _home
    fallback = ShellProduct(artifact=Path("a/app.bin"), name="alpha")
    declared = ShellProduct(artifact=Path("b/app.bin"), name="beta", stage_dir=Path("/home/u"))
    recording_host.products = [fallback, declared]
    return fallback, declared


@pytest.mark.asyncio
@pytest.mark.parametrize("entry_point", ["staged_path", "remove_staged", "staged_files_left"])
async def test_every_staging_and_cleanup_entry_point_refuses_the_colliding_pair_each_time(
    recording_host, entry_point
):
    """One input through every entry point, twice: the home is cached after the first attempt."""
    from otto.host.errors import HostCommandError
    from otto.host.product import staged_path
    from otto.host.staged_files import remove_staged, staged_files_left

    fallback, declared = _colliding_home_host(recording_host)
    for _ in range(2):
        if entry_point == "staged_path":
            with pytest.raises(ValueError, match=r"(?s)alpha.*beta.*overwrite"):
                await staged_path(fallback, recording_host)
        elif entry_point == "remove_staged":
            result = await remove_staged(recording_host, [fallback, declared])
            assert result.status is Status.Error
            assert "cannot tell where the staged files are" in result.msg
            assert "alpha" in result.msg
            assert "beta" in result.msg
        else:
            # the same wording remove_staged uses, as the OttoError the CLI prints in one line
            with pytest.raises(
                HostCommandError, match=r"(?s)cannot tell where the staged files are.*alpha.*beta"
            ):
                await staged_files_left(recording_host, [fallback, declared])
    # the removal never ran: nothing was sent to the host
    assert recording_host.exec_calls == []


# ── a file moved to install_dir (#1647) ──────────────────────────────────────


def _moved(host, *, install_dir="/opt/bin", stage_dir="/srv/stage"):
    from otto.host.product import ShellProduct

    app = ShellProduct(
        artifact=Path("x/app.bin"),
        name="app",
        stage_dir=Path(stage_dir),
        install_dir=Path(install_dir) if install_dir else None,
    )
    host.products = [app]
    return app


def _posix_privileged(session_root: bool):
    from otto.host.privilege import PosixPrivilege
    from tests._fixtures.recording_hosts import PosixRecordingHost

    class _Box(PosixPrivilege, PosixRecordingHost):
        def _ambient_user(self):
            return None

        def root_work_needs_sudo(self):
            return not session_root

    return _Box()


@pytest.fixture
def removal_calls(monkeypatch):
    """Record cleanup's ``exec_own`` scripts and ``run_own`` commands, answering success.

    ``.execs`` and ``.runs`` hold ``(command, options)``; a ``run_own`` command
    whose text contains an entry of ``.failing`` fails with status 1.
    """
    from types import SimpleNamespace

    from otto.result import CommandResult, Results

    calls = SimpleNamespace(execs=[], runs=[], failing=[])

    async def fake_exec(host, cmd, **options):
        calls.execs.append((cmd, options))
        count = cmd.count('echo "otto-staged-rm ')
        body = "\n".join(["otto-staged-removal"] + [f"otto-staged-rm {i} 0" for i in range(count)])
        return CommandResult(status=Status.Success, output=body, command=cmd, retcode=0)

    async def fake_run(host, cmd, **options):
        calls.runs.append((cmd, options))
        bad = any(mark in cmd for mark in calls.failing)
        item = CommandResult(
            command=cmd,
            output="rm: cannot remove: denied" if bad else "",
            status=Status.Failed if bad else Status.Success,
            retcode=1 if bad else 0,
        )
        return Results.collect(items=[item])

    monkeypatch.setattr("otto.host.host.exec_own", fake_exec)
    monkeypatch.setattr("otto.host.host.run_own", fake_run)
    return calls


@pytest.fixture
def own_calls(removal_calls):
    """The ``exec_own`` calls cleanup made, as ``(script, options)``."""
    return removal_calls.execs


@pytest.mark.asyncio
async def test_cleanup_removes_the_file_from_install_dir_with_sudo(removal_calls):
    host = _posix_privileged(False)
    _moved(host)
    assert (await host.remove_staged_files()).is_ok
    # The moved file goes through the host's own elevation, as one simple command.
    [(command, options)] = removal_calls.runs
    assert command == "rm -f /opt/bin/app.bin"
    assert options["sudo"] is True
    [(plain_script, plain_options)] = removal_calls.execs
    assert "sudo" not in plain_options
    assert "sudo" not in plain_script
    assert "/opt/bin/app.bin" not in plain_script
    assert "for d in /srv/stage;" in plain_script


@pytest.mark.asyncio
async def test_every_elevated_command_is_whole_under_the_validate_form(removal_calls):
    """Under a sudoers that refuses ``$SHELL`` only a script's first line is sudo'd.

    So each moved file is its own simple command: the validate form's
    ``sudo -n <cmd>`` then carries the whole of it.
    """
    from otto.host.command_frame import ExecInput
    from otto.host.product import ShellProduct
    from tests.unit.host.test_privilege import _ADMIN, _host_with_userland, _v_parts

    host = _posix_privileged(False)
    first = _moved(host)
    second = ShellProduct(
        artifact=Path("x/b.bin"),
        name="b",
        stage_dir=Path("/srv/stage"),
        install_dir=Path("/opt/bin"),
    )
    host.products = [first, second]
    assert (await host.remove_staged_files()).is_ok
    assert [cmd for cmd, _ in removal_calls.runs] == [
        "rm -f /opt/bin/app.bin",
        "rm -f /opt/bin/b.bin",
    ]
    validating = await _host_with_userland("sudo", _ADMIN, "validate")
    for cmd, options in removal_calls.runs:
        assert options["sudo"] is True
        assert "\n" not in cmd
        elevated = validating._elevate(cmd, exec_input=ExecInput(stdin_eof=True))
        assert _v_parts(elevated.command)[1] == cmd


@pytest.mark.asyncio
async def test_a_failed_elevated_removal_never_stops_the_rest(removal_calls):
    from otto.host.product import ShellProduct

    host = _posix_privileged(False)
    first = _moved(host)
    second = ShellProduct(
        artifact=Path("x/b.bin"),
        name="b",
        stage_dir=Path("/srv/stage"),
        install_dir=Path("/opt/bin"),
    )
    plain = ShellProduct(artifact=Path("x/c.bin"), name="c", stage_dir=Path("/srv/other"))
    host.products = [first, second, plain]
    removal_calls.failing.append("app.bin")
    result = await host.remove_staged_files()
    assert result.status is Status.Error
    assert "/opt/bin/app.bin" in result.msg
    assert "/opt/bin/b.bin" not in result.msg
    # the second moved file, the unelevated one and the stage directories still ran
    assert [cmd for cmd, _ in removal_calls.runs] == [
        "rm -f /opt/bin/app.bin",
        "rm -f /opt/bin/b.bin",
    ]
    [(script, _options)] = removal_calls.execs
    assert "rm -f /srv/other/c.bin" in script
    assert "rmdir" in script


@pytest.mark.asyncio
async def test_nothing_elevated_means_no_elevated_call(removal_calls):
    host = _posix_privileged(True)
    _moved(host)
    assert (await host.remove_staged_files()).is_ok
    assert removal_calls.runs == []


@pytest.mark.asyncio
async def test_install_dir_removal_has_no_sudo_on_a_root_session(own_calls):
    host = _posix_privileged(True)
    _moved(host)
    assert (await host.remove_staged_files()).is_ok
    [(script, options)] = own_calls
    assert "sudo" not in options
    assert "sudo" not in script
    assert 'rm -f /opt/bin/app.bin 2>&1; echo "otto-staged-rm 0 $?"' in script


@pytest.mark.asyncio
async def test_a_host_without_a_privilege_model_asks_for_no_sudo(recording_host, own_calls):
    _moved(recording_host)
    assert (await recording_host.remove_staged_files()).is_ok
    [(script, options)] = own_calls
    assert "sudo" not in options
    assert "rm -f /opt/bin/app.bin" in script


@pytest.mark.asyncio
async def test_an_install_dir_that_is_the_stage_dir_is_not_elevated(own_calls):
    """Nothing was moved, so the file is login-owned: removed as the login."""
    host = _posix_privileged(False)
    _moved(host, install_dir="/srv/stage")
    assert (await host.remove_staged_files()).is_ok
    [(script, options)] = own_calls
    assert "sudo" not in options
    assert "rm -f /srv/stage/app.bin" in script


def _container():
    from unittest.mock import MagicMock

    from otto.host.docker_host import DockerContainerHost

    parent = MagicMock()
    parent.id = "parent"
    return DockerContainerHost(
        parent=parent,
        container_id="abc123def456",
        project="p",
        service="api",
        compose_project="otto-p",
    )


def test_root_work_on_a_container_runs_as_root_without_sudo():
    from otto.host.identity import ROOT_LOGIN
    from otto.host.product import RootWork, elevates, live_root_work, root_work

    box = _container()
    as_root = RootWork(sudo=False, user=ROOT_LOGIN)
    assert root_work(box, session_is_root=False) == as_root
    assert live_root_work(box) == as_root  # its session has no creds: "" is not root
    assert elevates(box) is False


def test_root_work_is_the_one_decision(recording_host):
    from otto.host.product import RootWork, root_work

    assert root_work(recording_host, session_is_root=False) == RootWork(sudo=True)
    assert root_work(recording_host, session_is_root=True) == RootWork(sudo=False)


@pytest.mark.asyncio
async def test_container_cleanup_removes_a_moved_file_as_root_without_sudo(removal_calls):
    """The move ran as root, so the removal runs as root too: never through ``sudo``."""
    from otto.host.identity import ROOT_LOGIN

    box = _container()
    _moved(box)
    assert (await box.remove_staged_files()).is_ok
    assert removal_calls.runs == []
    [(script, options)] = removal_calls.execs
    assert options["user"] == ROOT_LOGIN
    assert "sudo" not in options
    assert "sudo" not in script
    assert "rm -f /opt/bin/app.bin" in script


def test_the_container_cleanup_preview_shows_no_sudo():
    from otto.project.plan import _staged_files_gap

    box = _container()
    app = _moved(box)
    app.owner = "r1"
    line = _staged_files_gap(box, "r1")
    assert line is not None
    assert "rm -f /opt/bin/app.bin" in line
    assert "sudo" not in line


@pytest.mark.asyncio
async def test_a_stage_only_entry_is_removed_unelevated_as_today(own_calls):
    host = _posix_privileged(False)
    _moved(host, install_dir="")
    assert (await host.remove_staged_files()).is_ok
    [(script, options)] = own_calls
    assert "sudo" not in options
    assert 'rm -f /srv/stage/app.bin 2>&1; echo "otto-staged-rm 0 $?"' in script


@pytest.mark.asyncio
async def test_cleanup_never_removes_the_install_dir_directory(own_calls):
    host = _posix_privileged(False)
    _moved(host, install_dir="/opt/otto/bin")
    assert (await host.remove_staged_files()).is_ok
    scripts = "\n".join(script for script, _options in own_calls)
    assert "for d in /srv/stage;" in scripts  # the stage dir is tried, the install_dir never
    assert "/opt/otto/bin" not in scripts.replace("/opt/otto/bin/app.bin", "")


def test_a_stage_dir_that_is_also_an_install_dir_is_never_removed(recording_host):
    from otto.host.product import ShellProduct
    from otto.host.staged_files import declared_stage_dirs

    same = ShellProduct(
        artifact=Path("x/a.bin"),
        name="a",
        stage_dir=Path("/opt/otto/a"),
        install_dir=Path("/opt/otto/a"),
    )
    other = ShellProduct(artifact=Path("x/b.bin"), name="b", stage_dir=Path("/opt/otto/b"))
    mover = ShellProduct(
        artifact=Path("x/c.bin"),
        name="c",
        stage_dir=Path("/opt/otto/c"),
        install_dir=Path("/opt/otto/b"),
    )
    assert declared_stage_dirs([same], host=recording_host) == []
    assert declared_stage_dirs([other], host=recording_host) == ["/opt/otto/b"]
    assert declared_stage_dirs([other, mover], host=recording_host) == ["/opt/otto/c"]


def test_an_out_of_scope_entrys_install_dir_is_never_removed(recording_host):
    """An entry cleanup does not cover (another owner's, a dev tool) still owns its install_dir."""
    from otto.host.kmod_tool_kind import KmodTool
    from otto.host.product import ShellProduct
    from otto.host.staged_files import declared_stage_dirs

    covered = ShellProduct(artifact=Path("x/a.bin"), name="a", stage_dir=Path("/opt/otto/shared"))
    product = ShellProduct(
        artifact=Path("x/b.bin"),
        name="b",
        stage_dir=Path("/opt/otto/b"),
        install_dir=Path("/opt/otto/shared"),
    )
    recording_host.products = [covered, product]
    assert declared_stage_dirs([covered], host=recording_host) == []

    tool = KmodTool(name="probe", artifact=Path("p.ko"), install_dir=Path("/opt/otto/shared"))
    recording_host.products = [covered]
    recording_host.dev_tools = [tool]
    assert declared_stage_dirs([covered], host=recording_host) == []
