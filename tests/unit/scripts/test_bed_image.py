"""The lab bed's host image (``scripts/bed/image/``): what it must hold and what it does at boot.

Nothing here builds an image. Each test fails when a line the image needs is deleted: the login
and its sudo, the boot unit, the files the scripts read, the order of the clean-up steps.
"""

import os
import re
import shutil
import subprocess

import pytest

from scripts.bed import hosts
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._bed_provision_harness import PROVISION, Bed

_IMAGE = CHECKOUT_ROOT / "scripts" / "bed" / "image"
_DOCKERFILE = _IMAGE / "Dockerfile"
_BOOT = _IMAGE / "boot.sh"
_ROLES = sorted(path.stem for path in PROVISION.glob("[!_]*.sh"))
_TABLE = hosts.read_hosts()
_APP = "/opt/otto-bed/"


def _steps() -> "list[str]":
    """The Dockerfile's instructions, each with its continuation lines joined, comments gone."""
    text = "\n".join(
        line for line in _DOCKERFILE.read_text().splitlines() if not line.lstrip().startswith("#")
    )
    return [" ".join(part.split()) for part in re.split(r"\n(?=[A-Z]+ )", text) if part.strip()]


def _run_steps() -> "list[str]":
    return [step for step in _steps() if step.startswith("RUN ")]


def _step_with(*words: str) -> int:
    """The index in :func:`_run_steps` of the one RUN holding every word."""
    found = [i for i, step in enumerate(_run_steps()) if all(word in step for word in words)]
    assert len(found) == 1, (words, found)
    return found[0]


def test_the_base_is_one_ubuntu_named_by_its_multi_platform_index_digest():
    froms = [step for step in _steps() if step.startswith("FROM ")]
    assert len(froms) == 1
    assert re.fullmatch(r"FROM ubuntu:24\.04@sha256:[0-9a-f]{64}", froms[0]), froms


def test_the_image_has_the_vagrant_login_with_passwordless_sudo_and_the_enabled_units():
    login = _run_steps()[_step_with("useradd")]
    assert "useradd -m -s /bin/bash vagrant" in login
    assert "echo 'vagrant ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/vagrant" in login
    assert "chmod 0440 /etc/sudoers.d/vagrant" in login
    assert "userdel -r ubuntu" in login
    assert "systemctl enable ssh otto-bed.service" in login


def test_the_machine_id_is_emptied_so_each_container_makes_its_own():
    assert ": > /etc/machine-id" in _run_steps()[_step_with("useradd")]


def test_every_role_installs_its_packages_and_no_layer_keeps_an_ssh_host_key():
    packages = _run_steps()[_step_with("packages")]
    assert "set -e;" in packages
    assert "[!_]*.sh" in packages
    assert "rm -f /etc/ssh/ssh_host_*" in packages
    assert packages.index('"$script" packages') < packages.index("rm -f /etc/ssh/ssh_host_")


def test_policy_rc_d_goes_after_every_package_is_installed_and_never_before():
    removal = _step_with("rm -f /usr/sbin/policy-rc.d")
    assert removal > _step_with("packages")
    assert removal > _step_with("apt-get install")


def test_the_image_leaves_ip_forwarding_to_docker():
    assert "ip_forward" not in "\n".join(_steps())


def _copies() -> "dict[str, str]":
    """Destination of every file the COPY lines take, by source path under the checkout."""
    taken = {}
    for step in _steps():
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
    for step in _steps():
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


def _boot(bed: Bed, hostname: str) -> "subprocess.CompletedProcess[str]":
    stub = bed.stubs / "hostname"
    stub.write_text(f"#!/bin/sh\necho {hostname}\n")
    stub.chmod(0o755)
    env = {
        "PATH": f"{bed.stubs}:/usr/bin:/bin",
        "BED_SYSROOT": str(bed.root),
        "STUB_STATE": str(bed.state),
        "LC_ALL": "C",
        "HOME": str(bed.root),
    }
    return subprocess.run(
        ["bash", str(_BOOT)], capture_output=True, text=True, check=False, env=env, cwd=bed.root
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


def test_a_hostname_that_is_no_host_of_the_table_fails_before_any_role(tmp_path):
    bed = Bed(tmp_path, container=True)
    done = _boot(bed, "test9")
    assert done.returncode != 0
    assert "otto-bed:" not in done.stdout
