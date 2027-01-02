"""The lab bed's host image (``scripts/bed/image/``): what it must hold and what it does at boot.

Nothing here builds an image. Each test fails when a line the image needs is deleted: the login
and its sudo, the boot unit, the files the scripts read, the order of the clean-up steps.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.bed import hosts, runner_bed
from scripts.bed.guest_scripts import GUEST_SCRIPTS, bed_view
from tests._fixtures.labdata import lab_data_path
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._bed_provision_harness import PROVISION, Bed

# It runs this project's own scripts, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

_IMAGE = CHECKOUT_ROOT / "scripts" / "bed" / "image"
_DOCKERFILE = _IMAGE / "Dockerfile"
_BOOT = _IMAGE / "boot.sh"
_ROLES = sorted(path.stem for path in PROVISION.glob("[!_]*.sh"))
_TABLE = hosts.read_hosts()
_APP = "/opt/otto-bed/"


def _all_steps() -> "list[str]":
    """The Dockerfile's instructions, each with its continuation lines joined, comments gone."""
    text = "\n".join(
        line for line in _DOCKERFILE.read_text().splitlines() if not line.lstrip().startswith("#")
    )
    text = text.replace("\\\n", " ")
    return [" ".join(part.split()) for part in re.split(r"\n(?=[A-Z]+ )", text) if part.strip()]


def _stage(name: str) -> "list[str]":
    """The instructions of the stage *name*, its own FROM line first."""
    found: "list[str]" = []
    inside = False
    for step in _all_steps():
        if step.startswith("FROM "):
            inside = step.endswith(f" AS {name}")
        if inside:
            found.append(step)
    return found


def _chain(name: str) -> "list[str]":
    """The stages that make the target *name*, the first FROM's stage first."""
    parents = {
        step.split()[-1]: step.split()[1]
        for step in _all_steps()
        if step.startswith("FROM ") and " AS " in step
    }
    chain = [name]
    while chain[-1] in parents and parents[chain[-1]] in parents:
        chain.append(parents[chain[-1]])
    return chain[::-1]


def _steps(target: str = "host") -> "list[str]":
    """The instructions that make the target *target*: its stages' own, parents first."""
    return [step for stage in _chain(target) for step in _stage(stage)]


def _run_steps() -> "list[str]":
    return [step for step in _steps() if step.startswith("RUN ")]


def _step_with(*words: str) -> int:
    """The index in :func:`_run_steps` of the one RUN holding every word."""
    found = [i for i, step in enumerate(_run_steps()) if all(word in step for word in words)]
    assert len(found) == 1, (words, found)
    return found[0]


def test_the_base_is_one_ubuntu_named_by_its_multi_platform_index_digest():
    froms = [step for step in _all_steps() if step.startswith("FROM ")]
    assert re.fullmatch(r"FROM ubuntu:24\.04@sha256:[0-9a-f]{64} AS base", froms[0]), froms
    assert len([f for f in froms if "ubuntu" in f]) == 1


def test_the_image_has_a_base_and_one_stage_for_each_target_the_runner_builds():
    names = [step.split()[-1] for step in _all_steps() if step.startswith("FROM ")]
    assert names == ["base", *(target.name for target in runner_bed.TARGETS)]
    assert _chain("host") == ["base", "host"]
    assert _chain("busybox") == ["base", "host", "busybox"]
    assert _chain("modules") == ["base", "host", "busybox", "modules"], "BusyBox is beside it"
    assert _chain("kmodcov") == ["base", "host", "kmodcov"], "no other guest is beside it"
    assert _chain("chaos") == ["base", "chaos"], "test4's target has no role's stage"
    assert _chain("zephyr") == ["base", "chaos", "zephyr"], "the one with the qemu adds to it"


def test_the_image_has_the_vagrant_login_with_passwordless_sudo_and_the_enabled_units():
    login = _run_steps()[_step_with("useradd")]
    assert "useradd -m -s /bin/bash vagrant" in login
    assert "echo 'vagrant ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/vagrant" in login
    assert "chmod 0440 /etc/sudoers.d/vagrant" in login
    assert "userdel -r ubuntu" in login
    assert "systemctl enable ssh otto-bed.service" in login


@pytest.mark.parametrize("target", [t.name for t in runner_bed.TARGETS])
def test_the_machine_id_is_emptied_by_the_last_command_of_every_targets_last_run(target):
    """So that systemd makes one per container at its first boot, whatever a package left."""
    last = [step for step in _steps(target) if step.startswith("RUN ")][-1]
    assert last.endswith(": > /etc/machine-id")
    assert last.count("machine-id") == 1


def test_every_role_installs_its_packages_and_no_layer_keeps_an_ssh_host_key():
    packages = _run_steps()[_step_with("[!_]*.sh")]
    assert "set -e;" in packages
    assert packages.index('"$script" packages') < packages.index("rm -f /etc/ssh/ssh_host_")
    for target in runner_bed.TARGETS:
        for step in _steps(target.name):
            if step.startswith("RUN ") and "bed/provision/" in step and "packages" in step:
                assert "rm -f /etc/ssh/ssh_host_*" in step, (target.name, step)


@pytest.mark.parametrize("target", ["host", "chaos", "zephyr"])
def test_policy_rc_d_stays_while_a_target_installs_its_packages_and_goes_at_its_end(target):
    runs = [step for step in _steps(target) if step.startswith("RUN ")]
    removals = [i for i, step in enumerate(runs) if "rm -f" in step and "policy-rc.d" in step]
    installs = [i for i, step in enumerate(runs) if "packages" in step or "apt-get install" in step]
    assert len(removals) == 1
    assert max(installs) <= removals[0], "no package installs after it is gone"
    step = runs[removals[0]]
    if " packages" in step:
        assert step.rindex(" packages") < step.index("policy-rc.d")


def test_the_image_leaves_ip_forwarding_to_docker():
    assert "ip_forward" not in "\n".join(_steps())


def _copies(*targets: str) -> "dict[str, str]":
    """Destination of every file the COPY lines that make *targets* (``host``) take, by source."""
    taken = {}
    for step in [step for target in targets or ("host",) for step in _steps(target)]:
        if not step.startswith("COPY "):
            continue
        *sources, destination = step.split()[1:]
        for source in sources:
            path = CHECKOUT_ROOT / source
            members = (
                [p for p in path.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
                if path.is_dir()
                else [path]
            )
            for member in members:
                rel = member.relative_to(CHECKOUT_ROOT).as_posix()
                if path.is_dir():
                    target = destination.rstrip("/") + "/" + member.relative_to(path).as_posix()
                elif destination.endswith("/"):
                    target = destination + member.name
                else:
                    target = destination
                taken[rel] = target
    return taken


def test_every_file_a_copy_names_exists():
    for step in _all_steps():
        if step.startswith("COPY "):
            for source in step.split()[1:-1]:
                assert (CHECKOUT_ROOT / source).exists(), source


def test_every_file_the_scripts_read_from_the_checkout_is_copied_to_the_same_place():
    copied = {target for target in _copies().values() if target.startswith(_APP)}
    wanted = set()
    for script in sorted(PROVISION.glob("*.sh")):
        wanted |= set(re.findall(r"\$BED_ROOT/([\w./-]+)", script.read_text()))
    assert wanted, "premise: the scripts name files of the checkout"
    for rel in sorted(wanted):
        assert _APP + rel in copied, rel
    # And `_lib.sh`, which the jail fixture sources by its relative path from where it sits.
    assert _APP + "scripts/bed/provision/_lib.sh" in copied
    assert _APP + "tests/_fixtures/guest/ftp_jail.sh" in copied


def test_the_boot_unit_runs_the_boot_script_where_the_image_puts_it_and_is_enabled():
    unit = (_IMAGE / "otto-bed.service").read_text()
    destinations = _copies()
    assert destinations["scripts/bed/image/boot.sh"] == _APP + "scripts/bed/image/boot.sh"
    assert f"ExecStart=/bin/bash {_APP}scripts/bed/image/boot.sh" in unit
    assert (
        destinations["scripts/bed/image/otto-bed.service"] == "/etc/systemd/system/otto-bed.service"
    )
    assert "Type=oneshot" in unit
    assert "RemainAfterExit=yes" in unit
    assert "WantedBy=multi-user.target" in unit


def test_ssh_makes_its_host_keys_before_its_own_check():
    drop_in = (_IMAGE / "ssh-host-keys.conf").read_text()
    assert (
        _copies()["scripts/bed/image/ssh-host-keys.conf"]
        == "/etc/systemd/system/ssh.service.d/host-keys.conf"
    )
    pre = [line for line in drop_in.splitlines() if line.startswith("ExecStartPre=")]
    assert pre == [
        "ExecStartPre=",
        "ExecStartPre=/usr/bin/ssh-keygen -A",
        "ExecStartPre=/usr/sbin/sshd -t",
    ]


def test_systemd_starts_without_the_right_to_load_a_module():
    """One start for every target, test4 and test1 to test3 alike, as the base stage has it. The
    capability is taken from systemd before it starts, not by its own ``CapabilityBoundingSet=``:
    systemd writes that one to the kernel's module loader too, for the whole machine."""
    text = (_IMAGE / "Dockerfile").read_text()
    starts = re.findall(r"^(?:CMD|ENTRYPOINT) .*$", text, flags=re.MULTILINE)
    assert starts == [
        'CMD ["setpriv", "--bounding-set=-sys_module", "--inh-caps=-sys_module", "/sbin/init"]'
    ]
    assert text.index(starts[0]) < text.index("FROM base AS host"), "it is in the base stage"
    assert not [
        p.name
        for p in _IMAGE.iterdir()
        if "CapabilityBoundingSet=" in p.read_text() and p.name != "Dockerfile"
    ]


def test_no_script_a_local_bed_runs_sets_it():
    """The local bed's hosts still load modules until their guests exist: the setting is the
    runner image's alone. The provisioning scripts, the guest scripts and the Vagrantfile are what a
    local VM is made from (the image runs the first two as well), so none of them may spell it."""
    readers = [
        *PROVISION.glob("*.sh"),
        *(CHECKOUT_ROOT / "scripts" / "bed" / "guests").glob("*.sh"),
        CHECKOUT_ROOT / "Vagrantfile",
        _BOOT,
    ]
    assert len(readers) > 5, "premise: the files exist"
    for path in readers:
        text = path.read_text()
        assert "sys_module" not in text.lower(), path


# --- what each target holds ---------------------------------------------------------------

LAB = lab_data_path("tech1")
_VIEWS = {
    "unix": ["unix"],
    "busybox": ["busybox"],
    "chaos": ["chaos"],
    "embedded": ["embedded"],
    "full": ["unix", "busybox", "embedded", "chaos"],
    "modules": ["modules"],
    "busybox and modules": ["busybox", "modules"],
    "kmodcov": ["kmodcov"],
}
_GUESTS_DIR = CHECKOUT_ROOT / "scripts" / "bed" / "guests"


def _hosts_by_target() -> "dict[str, list[tuple[str, list[str]]]]":
    """Each target with the hosts of the bed's views that run from it, and their guest scripts."""
    found: "dict[str, list[tuple[str, list[str]]]]" = {t.name: [] for t in runner_bed.TARGETS}
    for labs in _VIEWS.values():
        view = bed_view(LAB, labs)
        scripts = view.scripts()
        for key, row in _TABLE["host"].items():
            if key in view.hosts:
                mine = scripts.get(key, [])
                found[runner_bed.target_of(key, row, mine).name].append((key, mine))
    return found


def _packaged(target: str) -> "tuple[set[str], set[str]]":
    """The provision scripts and the guest scripts whose `packages` the target's stages run, read
    from the Dockerfile (a glob is expanded against the checkout)."""
    provision: "set[str]" = set()
    guests: "set[str]" = set()
    for step in _steps(target):
        plain = re.findall(r"bash (/opt/\S+\.sh) packages", step)
        looped = re.findall(r'for script in (/opt/\S+); do bash "\$script" packages', step)
        for path in [*plain, *looped]:
            where = CHECKOUT_ROOT / Path(path).parent.relative_to(_APP)
            names = {p.stem for p in where.glob(Path(path).name)}
            (guests if "/guests/" in path else provision).update(names)
    return provision, guests


_PACKAGED_UNUSED = {"chaos": {"zephyr"}}


@pytest.mark.parametrize("target", [t.name for t in runner_bed.TARGETS])
def test_a_targets_packages_are_those_of_its_hosts_roles_and_guest_scripts(target):
    served = _hosts_by_target()[target]
    assert served, "premise: some view of the bed runs a host from this target"
    provision, guests = _packaged(target)
    roles = {"base"} | {role for key, _ in served for role in _TABLE["host"][key]["roles"]}
    scripts = {name for _, mine in served for name in mine}
    own = {s for t in runner_bed.TARGETS if t.name == target for s in t.scripts}
    # The chaos image is the zephyr image without its qemu: it has the Zephyr script's files and
    # packages too, and no host of it runs that script.
    assert guests == scripts | _PACKAGED_UNUSED.get(target, set()), (
        "the guest scripts' packages are exactly those its hosts run"
    )
    assert scripts <= own
    if runner_bed.TARGETS[[t.name for t in runner_bed.TARGETS].index(target)].roles:
        assert roles <= provision, "every role of its hosts has its packages"
    else:
        assert provision == {"base"}, "a host with no role has base.sh's packages and no more"


@pytest.mark.parametrize("target", ["chaos", "zephyr"])
def test_the_target_of_test4_holds_no_roles_package_at_all(target):
    text = " ".join(step for step in _steps(target) if step.startswith("RUN "))
    for role in (r for r in _ROLES if r != "base"):
        assert f"/provision/{role}.sh" not in text
    assert "[!_]*.sh" not in text


def _refs(*scripts: Path) -> "set[str]":
    return {
        rel
        for script in scripts
        for rel in re.findall(r"\$BED_ROOT/([\w./-]+)", script.read_text())
    }


def _vagrant_reads(*methods: str) -> "set[str]":
    """The files under the checkout the Vagrantfile's *methods* say a provisioner reads."""
    text = (CHECKOUT_ROOT / "Vagrantfile").read_text()
    found: "set[str]" = set()
    for method in methods:
        body = re.search(rf"def {method}\b(.*?)\n    end", text, flags=re.DOTALL).group(1)
        found |= set(re.findall(r'"([\w./-]+\.\w+)"', body))
    return found


_READS = {
    "busybox": ("provision_busybox_bed",),
    "kmodcov": ("provision_kmodcov_guests",),
    "zephyr": ("provision_chaos_guest", "zephyr_bed_files"),
}


@pytest.mark.parametrize("target", ["busybox", "kmodcov", "zephyr"])
def test_every_file_a_targets_guest_scripts_read_is_copied_to_the_same_place(target):
    held = next(t.scripts for t in runner_bed.TARGETS if t.name == target)
    scripts = [_GUESTS_DIR / f"{name}.sh" for name in sorted(held)]
    copied = {dest for dest in _copies(target).values() if dest.startswith(_APP)}
    wanted = _refs(_GUESTS_DIR / "_lib.sh", *scripts) | _vagrant_reads(*_READS[target])
    wanted |= {f"scripts/bed/guests/{script.name}" for script in scripts}
    if target == "busybox":
        assert "tests/_fixtures/busybox_pins.json" in wanted, "premise: the pins are listed"
    elif target == "kmodcov":
        assert "tests/_fixtures/kmodcov_guest_pins.json" in wanted, "premise: the pins are listed"
        assert "scripts/kmodcov_guests/recipe.json" in wanted, "premise: so is the recipe"
    else:
        assert "scripts/render_chaos_guest_seed.py" in wanted
        wanted |= {
            p.relative_to(CHECKOUT_ROOT).as_posix()
            for p in (CHECKOUT_ROOT / "tests/firmware/zephyr").rglob("*")
            if p.is_file()
        }
    for rel in sorted(wanted):
        assert _APP + rel in copied, rel
    others = {s for t in runner_bed.TARGETS for s in t.scripts} - held
    for name in others:
        assert _APP + f"scripts/bed/guests/{name}.sh" not in copied, name


def test_the_modules_target_holds_everything_the_module_guests_script_reads():
    """The script, the library it shares with the reboot guest's script, the renderer that says
    what the guest is and the launcher its unit runs, each where the script looks for it."""
    scripts = [_GUESTS_DIR / f"{name}.sh" for name in ("busybox", "ubuntu_modules")]
    copied = {dest for dest in _copies("modules").values() if dest.startswith(_APP)}
    wanted = _refs(_GUESTS_DIR / "_lib.sh", _GUESTS_DIR / "_ubuntu.sh", *scripts)
    libraries = ("_kvm.sh", "_lib.sh", "_seed.sh", "_ubuntu.sh")
    wanted |= {f"scripts/bed/guests/{name}" for name in libraries}
    wanted |= {f"scripts/bed/guests/{script.name}" for script in scripts}
    assert "scripts/bed/guests/qemu_guest.py" in wanted, "premise: the script names the launcher"
    assert "scripts/render_chaos_guest_seed.py" in wanted, "premise: the library names the renderer"
    for rel in sorted(wanted):
        assert _APP + rel in copied, rel
    assert _APP + "scripts/bed/guests/chaos.sh" not in copied
    assert _APP + "scripts/bed/guests/zephyr.sh" not in copied


def test_the_zephyr_target_holds_the_library_the_reboot_guests_script_sources():
    copied = {dest for dest in _copies("zephyr").values() if dest.startswith(_APP)}
    assert _APP + "scripts/bed/guests/_ubuntu.sh" in copied
    assert _APP + "scripts/bed/guests/_kvm.sh" in copied, "which _ubuntu.sh sources"
    assert _APP + "scripts/bed/guests/ubuntu_modules.sh" not in copied
    assert _APP + "scripts/bed/guests/qemu_guest.py" not in copied


def test_the_launcher_is_one_python_file_that_runs_under_the_images_bare_python3():
    """The unit runs it with /usr/bin/python3: it imports the standard library and nothing of
    otto, since the image has none."""
    import ast

    tree = ast.parse((_GUESTS_DIR / "qemu_guest.py").read_text())
    modules = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        node.module.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert not {"otto", "scripts", "tests", "yaml", "pydantic"} & modules


def test_no_dockerfile_line_restates_the_sdk_version_its_url_or_a_checksum():
    table = json.loads((CHECKOUT_ROOT / "scripts/bed/zephyr_guests.json").read_text())
    sdk = table["groups"]["x86"]["qemu_sdk"]
    text = _DOCKERFILE.read_text()
    assert sdk not in text
    assert "github.com" not in text
    assert not re.search(r"[0-9a-f]{64}", text.replace(_BASE_DIGEST, ""))


_BASE_DIGEST = re.search(r"sha256:([0-9a-f]{64})", _DOCKERFILE.read_text()).group(1)


def test_the_zephyr_target_installs_the_sdk_qemu_from_the_firmware_context_and_downloads_nothing():
    """The host tools come from the firmware job's directory, a build context that is mounted for
    the one command that reads it: no layer keeps the tarball, and no `wget` is in the image."""
    [step] = [step for step in _stage("zephyr") if step.startswith("RUN ")]
    assert "--mount=type=bind,from=firmware,target=/mnt/firmware" in step
    assert "guests/zephyr_build.sh qemu /mnt/firmware" in step
    assert not [s for s in _stage("zephyr") if s.startswith("COPY ") and "firmware" in s]
    assert "wget" not in _DOCKERFILE.read_text()
    assert not (_IMAGE / "sdk_qemu.sh").exists(), "the install has one home: zephyr_build.sh"


def test_the_chaos_target_has_no_sdk_qemu_and_needs_no_firmware_context():
    text = " ".join(_stage("chaos"))
    assert "zephyr_build.sh qemu" not in text
    assert "from=firmware" not in text
    packages = [s for s in _stage("chaos") if s.startswith("RUN ") and "packages" in s]
    installed = re.search(r"apt-get install ([^;]*);", packages[0])
    assert installed is not None
    assert {"file", "xz-utils"} <= set(installed.group(1).split())


# --- the packages part of each role -------------------------------------------------


@pytest.mark.parametrize("role", _ROLES)
def test_a_role_installs_its_packages_with_no_host_and_no_systemd(role, tmp_path):
    run = Bed(tmp_path, container=True).run(role, "packages")
    assert run.returncode == 0, run.stderr
    assert not [call for call in run.calls if not call.startswith(("apt-get", "dpkg-query"))], (
        role,
        run.calls,
    )


def test_the_packages_of_the_roles_are_the_ones_the_hosts_need(tmp_path):
    def installed(role: str) -> str:
        return " ".join(Bed(tmp_path / role, container=True).run(role, "packages").calls)

    assert "netcat-openbsd" in installed("base")
    assert "docker.io" in installed("docker")
    assert "mysql-server" in installed("mysql")
    assert "ser2net" in installed("console_server")
    assert "socat" in installed("console_host")
    assert installed("ftp_jail") == ""


# --- what the box has, now base.sh's ---------------------------------------------------


def _install_base(tmp_path, *, container: bool):
    bed = Bed(tmp_path, container=container)
    run = bed.run("base", "install", "test1")
    assert run.returncode == 0, run.stderr
    return bed, run


def test_a_container_gets_what_the_box_gives_a_vm(tmp_path):
    bed, run = _install_base(tmp_path, container=True)
    zone = (bed.root / "etc/localtime").readlink()
    assert str(zone) == "/usr/share/zoneinfo/America/Chicago"
    assert "locale-gen en_US.UTF-8" in run.calls
    assert bed.read("/etc/default/locale") == "LANG=en_US.UTF-8\n"
    assert (bed.root / "usr/bin/python").is_symlink()
    assert "set -o vi" in bed.read("/home/vagrant/.bashrc").splitlines()
    assert "usermod -aG adm,sudo vagrant" in run.calls
    # And the packages the box had without being asked.
    install = next(call for call in run.calls if call.startswith("apt-get") and "netcat" in call)
    for package in ("tzdata", "locales", "make", "tree", "netcat-openbsd"):
        assert package in install


def test_a_vm_that_has_all_of_it_is_left_as_it_is(tmp_path):
    bed = Bed(tmp_path)

    def zone() -> "tuple[int, int, int]":
        # Not the whole stat: reading the link moves its access time.
        link = (bed.root / "etc/localtime").lstat()
        return link.st_ino, link.st_mtime_ns, link.st_ctime_ns

    zone_before = zone()
    run = bed.run("base", "install", "test1")
    assert run.returncode == 0, run.stderr
    before = bed.snapshot()
    again = bed.run("base", "install", "test1")
    assert bed.snapshot() == before
    for word in ("locale-gen", "update-locale", "usermod -aG adm"):
        assert not [call for call in run.calls + again.calls if word in call], word
    assert bed.read("/home/vagrant/.bashrc").count("set -o vi") == 1
    assert zone() == zone_before, "the VM's own zone link was rewritten"
    assert bed.read("/etc/timezone") == "Etc/UTC\n"


def test_a_second_run_on_a_container_changes_nothing(tmp_path):
    bed, _ = _install_base(tmp_path, container=True)
    before = bed.snapshot()
    again = bed.run("base", "install", "test1")
    assert bed.snapshot() == before
    assert not [call for call in again.calls if call.startswith(("locale-gen", "usermod"))]


# --- the boot script ---------------------------------------------------------------------


def test_the_boot_script_parses_and_the_shell_linter_is_clean_on_it():
    subprocess.run(["bash", "-n", str(_BOOT)], check=True, capture_output=True, text=True)
    if shutil.which("shellcheck") is None:
        if os.environ.get("GITHUB_ACTIONS"):
            pytest.fail("shellcheck is missing on a CI runner")
        pytest.skip("shellcheck not installed")
    result = subprocess.run(["shellcheck", str(_BOOT)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout


def _boot(
    bed: Bed,
    key: str,
    guests: str = "",
    *,
    app: "Path | None" = None,
    accel: "str | None" = None,
    copies: "str | None" = None,
    kernel: "str | None" = None,
    more: str = "",
):
    """Run the boot script of the tree *app* (the checkout's own by default) with a run file, with
    no HOME, as systemd runs a system service. *accel* is the run file's accelerator line,
    *copies* the line of copies after it, *kernel* the line of the old-kernel guests', and *more*
    any text after those."""
    run_file = bed.root / "etc" / "otto-bed" / "run"
    run_file.parent.mkdir(parents=True, exist_ok=True)
    run_file.write_text(
        f"{key} {guests}".rstrip()
        + "\n"
        + ("" if accel is None else f"accel={accel}\n")
        + ("" if copies is None else f"copies={copies}\n")
        + ("" if kernel is None else f"kmodcov_kernel={kernel}\n")
        + more
    )
    env = {
        "PATH": f"{bed.stubs}:/usr/bin:/bin",
        "BED_SYSROOT": str(bed.root),
        "STUB_STATE": str(bed.state),
        "LC_ALL": "C",
    }
    boot = _BOOT if app is None else app / "scripts/bed/image/boot.sh"
    return subprocess.run(
        ["bash", str(boot)], capture_output=True, text=True, check=False, env=env, cwd=bed.root
    )


@pytest.mark.parametrize("name", ["test1", "test2", "test3"])
def test_the_boot_script_runs_base_then_the_hosts_roles_each_install_then_start(name, tmp_path):
    table = _TABLE["host"][name]
    done = _boot(Bed(tmp_path, data_ip=table["data_ip"], container=True), name)
    assert done.returncode == 0, done.stderr
    expected = [
        f"otto-bed: {role} {verb}"
        for role in ["base", *table["roles"]]
        for verb in ("install", "start")
    ]
    # The roles print their own lines too (the address check); the boot script's are the steps.
    steps = [line for line in done.stdout.splitlines() if line.startswith("otto-bed: ")]
    assert steps == [*expected, f"otto-bed: {name} done"]


def _tree_with_stub_guests(tmp_path: Path) -> Path:
    """A copy of the image's scripts whose guest scripts only say what they were asked."""
    app = tmp_path / "app"
    bed = app / "scripts" / "bed"
    shutil.copytree(CHECKOUT_ROOT / "scripts/bed/provision", bed / "provision")
    (bed / "image").mkdir(parents=True)
    shutil.copy(_BOOT, bed / "image" / "boot.sh")
    shutil.copy(CHECKOUT_ROOT / "scripts/bed/hosts.py", bed)
    shutil.copy(CHECKOUT_ROOT / "scripts/bed/hosts.json", bed)
    (bed / "guests").mkdir()
    for script in GUEST_SCRIPTS:
        (bed / "guests" / f"{script.name}.sh").write_text(
            f'#!/bin/bash\necho "guest {script.name} $1 '
            'kvm=${BED_KVM:-} key=${BED_KEY:-} home=$HOME host=$(hostname)"\n'
        )
    return app


def test_the_boot_script_runs_test4_by_the_run_file_though_its_hostname_is_zephyr(tmp_path):
    table = _TABLE["host"]["test4"]
    assert table["name"] == "zephyr", "premise: the hostname is not the host's id"
    bed = Bed(tmp_path, data_ip=table["data_ip"], container=True)
    (bed.stubs / "hostname").write_text("#!/bin/sh\necho zephyr\n")
    (bed.stubs / "hostname").chmod(0o755)
    app = _tree_with_stub_guests(tmp_path)
    done = _boot(bed, "test4", "zephyr chaos", app=app)
    assert done.returncode == 0, done.stderr
    steps = [line for line in done.stdout.splitlines() if line.startswith("otto-bed: ")]
    assert steps == [
        "otto-bed: base install",
        "otto-bed: base start",
        "otto-bed: zephyr install",
        "otto-bed: zephyr start",
        "otto-bed: chaos install",
        "otto-bed: chaos start",
        "otto-bed: test4 done",
    ]
    # Each guest script is run by its verb alone, the container asks for KVM, and the script
    # sees the container's own hostname.
    assert [line for line in done.stdout.splitlines() if line.startswith("guest ")] == [
        "guest zephyr install kvm=1 key=test4 home=/root host=zephyr",
        "guest zephyr start kvm=1 key=test4 home=/root host=zephyr",
        "guest chaos install kvm=1 key=test4 home=/root host=zephyr",
        "guest chaos start kvm=1 key=test4 home=/root host=zephyr",
    ]


def test_a_host_with_no_guest_script_runs_none(tmp_path):
    app = _tree_with_stub_guests(tmp_path)
    table = _TABLE["host"]["test1"]
    done = _boot(Bed(tmp_path, data_ip=table["data_ip"], container=True), "test1", app=app)
    assert done.returncode == 0, done.stderr
    assert "guest " not in done.stdout


def test_a_run_file_that_names_no_host_of_the_table_fails_before_any_role(tmp_path):
    bed = Bed(tmp_path, container=True)
    done = _boot(bed, "test9")
    assert done.returncode != 0
    assert "otto-bed:" not in done.stdout


def test_a_missing_run_file_fails_before_any_role(tmp_path):
    bed = Bed(tmp_path, container=True)
    env = {"PATH": f"{bed.stubs}:/usr/bin:/bin", "BED_SYSROOT": str(bed.root), "LC_ALL": "C"}
    done = subprocess.run(
        ["bash", str(_BOOT)], capture_output=True, text=True, check=False, env=env, cwd=bed.root
    )
    assert done.returncode != 0
    assert "run file" in done.stderr
    assert "otto-bed:" not in done.stdout


@pytest.mark.parametrize("accel", [None, "kvm", "tcg"])
def test_the_run_file_carries_the_accelerator_and_boot_exports_it(tmp_path, accel):
    """A run file without the line exports nothing: a guest script then takes its own."""
    app = _tree_with_stub_guests(tmp_path)
    (app / "scripts/bed/guests/ubuntu_modules.sh").write_text(
        '#!/bin/bash\necho "guest accel=${BED_ACCEL-unset} key=$BED_KEY $1"\n'
    )
    table = _TABLE["host"]["test1"]
    bed = Bed(tmp_path / "bed", data_ip=table["data_ip"], container=True)
    done = _boot(bed, "test1", "ubuntu_modules", app=app, accel=accel)
    assert done.returncode == 0, done.stderr
    assert [line for line in done.stdout.splitlines() if line.startswith("guest ")] == [
        f"guest accel={accel or 'unset'} key=test1 install",
        f"guest accel={accel or 'unset'} key=test1 start",
    ]


@pytest.mark.parametrize("accel", [None, "kvm"])
@pytest.mark.parametrize("copies", [None, "bb1350=4"])
def test_the_run_files_line_of_copies_is_exported_to_the_guest_scripts(tmp_path, accel, copies):
    app = _tree_with_stub_guests(tmp_path)
    (app / "scripts/bed/guests/busybox.sh").write_text(
        '#!/bin/bash\necho "guest copies=${BED_COPIES-unset} accel=${BED_ACCEL-unset} $1"\n'
    )
    table = _TABLE["host"]["test1"]
    bed = Bed(tmp_path / "bed", data_ip=table["data_ip"], container=True)
    done = _boot(bed, "test1", "busybox", app=app, accel=accel, copies=copies)
    assert done.returncode == 0, done.stderr
    said = f"guest copies={copies or 'unset'} accel={accel or 'unset'}"
    assert [line for line in done.stdout.splitlines() if line.startswith("guest ")] == [
        f"{said} install",
        f"{said} start",
    ]


@pytest.mark.parametrize("copies", [None, "bb1350=4"])
@pytest.mark.parametrize("kernel", [None, "kg313-64"])
def test_the_run_files_kernel_is_exported_to_the_guest_scripts(tmp_path, copies, kernel):
    app = _tree_with_stub_guests(tmp_path)
    (app / "scripts/bed/guests/kmodcov.sh").write_text(
        '#!/bin/bash\necho "guest kernel=${BED_KMODCOV_KERNEL-unset} accel=$BED_ACCEL $1"\n'
    )
    table = _TABLE["host"]["test1"]
    bed = Bed(tmp_path / "bed", data_ip=table["data_ip"], container=True)
    done = _boot(bed, "test1", "kmodcov", app=app, accel="kvm", copies=copies, kernel=kernel)
    assert done.returncode == 0, done.stderr
    assert [line for line in done.stdout.splitlines() if line.startswith("guest ")] == [
        f"guest kernel={kernel or 'unset'} accel=kvm install",
        f"guest kernel={kernel or 'unset'} accel=kvm start",
    ]


@pytest.mark.parametrize(
    ("line", "seen"), [("", "unset"), ("kmodcov_no_pull=1\n", "1")], ids=["absent", "given"]
)
def test_the_run_files_refusal_of_downloads_is_exported_to_the_guest_scripts(tmp_path, line, seen):
    app = _tree_with_stub_guests(tmp_path)
    (app / "scripts/bed/guests/kmodcov.sh").write_text(
        "#!/bin/bash\n"
        'echo "guest no_pull=${OTTO_KMODCOV_NO_PULL-unset} kernel=$BED_KMODCOV_KERNEL $1"\n'
    )
    table = _TABLE["host"]["test1"]
    bed = Bed(tmp_path / "bed", data_ip=table["data_ip"], container=True)
    done = _boot(bed, "test1", "kmodcov", app=app, accel="kvm", kernel="kg313-64", more=line)
    assert done.returncode == 0, done.stderr
    assert [line for line in done.stdout.splitlines() if line.startswith("guest ")] == [
        f"guest no_pull={seen} kernel=kg313-64 install",
        f"guest no_pull={seen} kernel=kg313-64 start",
    ]


def test_the_boot_script_gives_the_guest_scripts_the_hosts_key_not_its_hostname(tmp_path):
    """ubuntu_modules.sh finds its guest by BED_KEY, which is the run file's first word."""
    app = _tree_with_stub_guests(tmp_path)
    for key in ("test1", "test2"):
        table = _TABLE["host"][key]
        bed = Bed(tmp_path / key, data_ip=table["data_ip"], container=True)
        (bed.stubs / "hostname").write_text("#!/bin/sh\necho somewhere-else\n")
        (bed.stubs / "hostname").chmod(0o755)
        done = _boot(bed, key, "ubuntu_modules", app=app)
        assert done.returncode == 0, done.stderr
        lines = [line for line in done.stdout.splitlines() if line.startswith("guest ")]
        assert lines == [
            f"guest ubuntu_modules install kvm=1 key={key} home=/root host=somewhere-else",
            f"guest ubuntu_modules start kvm=1 key={key} home=/root host=somewhere-else",
        ]
