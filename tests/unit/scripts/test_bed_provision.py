"""The bed hosts' provisioning: scripts/bed/provision/, hosts.json, and what reads them.

What a Unix bed host is lives once, in shell that a VM and a container image both run, and
what differs per host lives once, in ``scripts/bed/hosts.json``. These guards hold that
file equal to the lab file and to the sudo facts the tests assert, hold each script to the
``install`` and ``start`` contract and to the rerun rules (a rerun that changes nothing writes
no file and restarts no unit), and hold the Vagrantfile to carrying no second copy.
"""

import ast
import functools
import ipaddress
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from scripts.bed import hosts
from scripts.bed.base_images import dockerfile_bases
from scripts.bed_lease import load_labs
from tests._fixtures import bed_images
from tests._fixtures._host_pool import DOCKER_HOST
from tests._fixtures.docker_reap import docker_parents
from tests._fixtures.labdata import lab_data_path
from tests._fixtures.paths import CHECKOUT_ROOT, TECH1_GOLDEN
from tests.conformance._bed import BED_SUDO, HOPS_ONLY
from tests.e2e.test_tunnel_e2e import _INGRESS
from tests.unit.scripts._bed_guest_harness import exec_command
from tests.unit.scripts._bed_provision_harness import PROVISION, Bed, Run
from tests.unit.scripts._zephyr_build_harness import ZephyrBed
from tests.unit.scripts._zephyr_guest_harness import GUESTS, ZephyrGuestBed

pytestmark = pytest.mark.interpreter_agnostic

_BED = CHECKOUT_ROOT / "scripts" / "bed"
_PROVISION = PROVISION
_SCRIPTS = sorted(_PROVISION.glob("*.sh"))
_ROLES = [path for path in _SCRIPTS if not path.name.startswith("_")]
_GUEST_FILES = sorted((CHECKOUT_ROOT / "scripts" / "bed" / "guests").glob("*.sh"))
_GUEST_LIBS = [path for path in _GUEST_FILES if path.name.startswith("_")]
_GUEST_SCRIPTS = [path for path in _GUEST_FILES if not path.name.startswith("_")]
_NOT_A_ROLE = {"zephyr_build.sh"}
"""Guest scripts that no host runs as a role: they have their own verbs (tests/unit/scripts/
test_zephyr_build.py holds them to those)."""
_GUEST_ROLES = [path for path in _GUEST_SCRIPTS if path.name not in _NOT_A_ROLE]
_FTP_JAIL_FIXTURE = CHECKOUT_ROOT / "tests" / "_fixtures" / "guest" / "ftp_jail.sh"
_SHELL_FILES = [*_SCRIPTS, *_GUEST_LIBS, *_GUEST_SCRIPTS, _FTP_JAIL_FIXTURE]


def _vagrantfile() -> str:
    return (CHECKOUT_ROOT / "Vagrantfile").read_text()


def _code(path: Path) -> str:
    """The script's text without its comment lines."""
    return "\n".join(
        line for line in path.read_text().splitlines() if not line.lstrip().startswith("#")
    )


def _elements() -> "dict[str, dict]":
    golden = json.loads(TECH1_GOLDEN.read_text())
    return {element["name"]: element for element in golden["elements"]}


# --- the shell files ---------------------------------------------------------


@pytest.mark.parametrize("path", _SHELL_FILES, ids=lambda p: p.name)
def test_each_shell_file_parses(path):
    subprocess.run(["bash", "-n", str(path)], check=True, capture_output=True, text=True)


def _need_tool(name: str) -> None:
    """Skip where *name* is not installed, but never on GitHub Actions: a lane that lost the
    tool must go red, not quietly stop checking."""
    if shutil.which(name) is None:
        if os.environ.get("GITHUB_ACTIONS"):
            pytest.fail(f"{name} is missing on a CI runner")
        pytest.skip(f"{name} not installed")


def test_the_shell_linter_is_clean_on_every_shell_file():
    _need_tool("shellcheck")
    result = subprocess.run(
        ["shellcheck", "-x", "-P", "SCRIPTDIR", *map(str, _SHELL_FILES)],
        capture_output=True,
        text=True,
        check=False,
        cwd=CHECKOUT_ROOT,
    )
    assert result.returncode == 0, result.stdout


def test_the_roles_are_the_ones_hosts_json_names_and_nothing_else():
    named = {role for host in hosts.read_hosts()["host"].values() for role in host["roles"]}
    present = {path.stem for path in _ROLES}
    assert named | {"base"} == present, (
        f"a role no host runs: {sorted(present - named - {'base'})}; "
        f"a role with no script: {sorted(named - present)}"
    )


@pytest.mark.parametrize("path", [*_ROLES, *_GUEST_ROLES], ids=lambda p: p.name)
def test_each_role_takes_install_or_start_and_nothing_runs_before_it_is_asked(path):
    text = path.read_text()
    assert text.startswith("#!/bin/bash\n")
    assert "\nset -euo pipefail\n" in text
    assert "role_install()" in text
    assert "role_start()" in text
    assert text.rstrip().endswith('bed_dispatch "$@"')
    # `install` needs no running systemd: it enables a unit and never starts or reloads one.
    install = text[text.index("role_install()") : text.index("role_start()")]
    for word in ("systemctl start", "systemctl restart", "systemctl daemon-reload", "bed_up"):
        assert word not in install, (path.name, word)
    assert "ip_forward" not in text, "forwarding is Docker's to turn on, never a script's"


def test_only_the_firmware_build_is_a_guest_script_that_is_not_a_role():
    assert {path.name for path in _GUEST_ROLES} == {
        "busybox.sh",
        "chaos.sh",
        "kmodcov.sh",
        "ubuntu_modules.sh",
        "zephyr.sh",
    }, "the roles, named"
    assert {path.name for path in _GUEST_SCRIPTS} == {
        "busybox.sh",
        "chaos.sh",
        "kmodcov.sh",
        "ubuntu_modules.sh",
        "zephyr.sh",
        "zephyr_build.sh",
    }
    assert {path.name for path in _GUEST_LIBS} == {
        "_kvm.sh",
        "_lib.sh",
        "_seed.sh",
        "_ubuntu.sh",
    }, "libraries, not scripts"
    assert {"zephyr_build.sh"} == _NOT_A_ROLE
    text = (_BED / "guests" / "zephyr_build.sh").read_text()
    assert "role_install" not in text
    assert "bed_dispatch" not in text


def test_the_library_states_the_usage_and_the_root_check_once():
    lib = (_PROVISION / "_lib.sh").read_text()
    assert lib.count("usage:") == 1
    assert lib.count('[ "$(id -u)" -eq 0 ]') == 1
    for path in _ROLES:
        assert "usage:" not in path.read_text(), path.name
    # zephyr_build.sh is no role: its `packages` verb has a root check of its own
    for path in [*_GUEST_LIBS, *_GUEST_ROLES]:
        assert '[ "$(id -u)" -eq 0 ]' not in path.read_text(), path.name


def test_the_ftp_jail_fixture_does_both_parts_by_default_and_each_alone():
    text = _FTP_JAIL_FIXTURE.read_text()
    assert 'case "${1:-all}" in' in text
    for arm in ("install)", "start)", "all)"):
        assert f"\n{arm}" in text


# --- hosts.json against the lab and the sudo facts --------------------------


def test_hosts_json_gives_the_addresses_of_the_lab_file():
    table = hosts.read_hosts()
    elements = _elements()
    assert set(table["host"]) == {"test1", "test2", "test3", "test4"}
    for key, host in table["host"].items():
        entry = elements[key]["hosts"][0]
        assert host["mgmt_ip"] == entry["ip"], key
        assert host["data_ip"] == entry["interfaces"][table["bed"]["data_if"]]["ip"], key
        assert entry["interfaces"][table["bed"]["data_if"]]["subnet"] == table["bed"]["data_subnet"]


def test_hosts_json_gives_the_console_server_and_port_of_the_lab_file():
    console = hosts.read_hosts()["console"]
    options = _elements()[console["host"]]["hosts"][0]["console_options"]
    assert options == {"server": console["server"], "port": console["port"]}
    for key in hosts.read_hosts()["host"]:
        if key != console["host"]:
            assert _elements()[key]["hosts"][0].get("console_options") is None, key


def test_the_data_plane_holds_every_hosts_data_address():
    table = hosts.read_hosts()
    data = ipaddress.ip_network(table["bed"]["data_subnet"])
    assert table["bed"]["data_if"] == "eth2"
    for key, host in table["host"].items():
        assert ipaddress.ip_address(host["data_ip"]) in data, key


def test_the_docker_role_is_the_hosts_the_lab_marks_docker_capable():
    elements = _elements()
    with_role = {k for k, host in hosts.read_hosts()["host"].items() if "docker" in host["roles"]}
    capable = {
        key for key in hosts.read_hosts()["host"] if elements[key]["hosts"][0].get("docker_capable")
    }
    assert with_role == capable


def test_the_ftp_jail_role_is_the_host_the_conformance_cell_names():
    from tests.conformance._ftp_jail_cell import FTP_JAIL_CELL

    with_role = [k for k, host in hosts.read_hosts()["host"].items() if "ftp_jail" in host["roles"]]
    assert with_role == [FTP_JAIL_CELL.parent]


def test_the_sudo_policy_of_hosts_json_is_the_bed_sudo_table():
    table = hosts.read_hosts()["host"]
    assert {element for element, _ in BED_SUDO} == table.keys() - HOPS_ONLY
    assert not any(table[key]["sudo"] for key in HOPS_ONLY), "a hop needs no sudo"
    for key in table.keys() - HOPS_ONLY:
        host = table[key]
        fact = BED_SUDO[(key, "test")]
        lines = host["sudo"]
        assert fact.asks_password
        assert fact.may_sudo == any(line == "test ALL=(ALL:ALL) ALL" for line in lines), key
        assert fact.keeps_timestamp == (not any("timestamp_timeout=0" in line for line in lines))
        assert set(lines) <= {"Defaults:test timestamp_timeout=0", "test ALL=(ALL:ALL) ALL"}


def test_the_hosts_are_named_as_the_lab_names_them():
    table = hosts.read_hosts()["host"]
    assert {key: host["name"] for key, host in table.items()} == {
        "test1": "test1",
        "test2": "test2",
        "test3": "test3",
        "test4": "zephyr",
    }
    assert {key for key, host in table.items() if host["group"] == "unix"} == {
        "test1",
        "test2",
        "test3",
    }


# --- the reader --------------------------------------------------------------


def test_a_value_is_read_by_its_dotted_path_and_a_list_one_element_a_line():
    table = hosts.read_hosts()
    assert hosts.render(hosts.lookup(table, "host.test1.mgmt_ip")) == "10.10.200.11"
    assert hosts.render(hosts.lookup(table, "host.test3.sudo")).splitlines() == [
        "Defaults:test timestamp_timeout=0",
        "test ALL=(ALL:ALL) ALL",
    ]
    assert hosts.render(hosts.lookup(table, "host.test2.sudo")) == ""
    assert hosts.render(hosts.lookup(table, "console.port")) == "4001"


def test_a_missing_path_or_a_table_is_refused_never_answered_empty(capsys):
    table = hosts.read_hosts()
    with pytest.raises(KeyError):
        hosts.lookup(table, "host.test9.mgmt_ip")
    with pytest.raises(TypeError):
        hosts.render(hosts.lookup(table, "host.test1"))
    assert hosts.main(["get", "host.test9.name"]) == 1
    assert "no value at 'host.test9.name'" in capsys.readouterr().err
    assert hosts.main([]) == 2


def test_hosts_json_has_every_field_the_vagrantfile_demands_of_a_host():
    text = _vagrantfile()
    (demanded,) = re.findall(r"def bed_host_fields\n\s+%w\[([^\]]*)\]", text)
    for key, host in hosts.read_hosts()["host"].items():
        assert set(demanded.split()) <= set(host), key
        assert key.isidentifier(), "the Vagrantfile accepts only a plain word as a host id"


def test_the_committed_table_has_everything_the_vagrantfile_and_the_scripts_read(tmp_path):
    """hosts.json is a committed file, so its correctness is proved here once, not by checks at
    every load: each field and its type, `images` wherever the role docker is, names unique and
    none the name of another VM the Vagrantfile defines, known roles only, plain-word ids."""
    _need_tool("ruby")
    table = hosts.read_hosts()
    rows = table["host"]
    role_table = _vagrantfile().split("def bed_role_names")[1].split("\nend")[0]
    known_roles = set(re.findall(r'"(\w+)" =>', role_table))
    assert known_roles, "the Vagrantfile's role table was found"
    out, _warning = _evaluate(tmp_path, hosts_text='{"host": {}}')
    other_vms = set(out["defined"])
    assert "dev" in other_vms
    names = [row["name"] for row in rows.values()]
    assert len(set(names)) == len(names)
    assert not set(names) & other_vms
    for key, row in rows.items():
        assert re.fullmatch(r"\w+", key), key
        for field in ("name", "group", "mgmt_ip", "data_ip"):
            assert isinstance(row[field], str), (key, field)
            if field.endswith("_ip"):
                ipaddress.ip_address(row[field])
        assert isinstance(row["sudo"], list), key
        assert all(isinstance(line, str) for line in row["sudo"]), key
        assert isinstance(row["roles"], list), key
        assert set(row["roles"]) <= known_roles, (key, row["roles"])
        assert ("docker" in row["roles"]) == ("images" in row), (key, "images wherever docker is")
        if "images" in row:
            assert isinstance(row["images"], list), key
            assert all(isinstance(image, str) for image in row["images"]), key
    for field in (
        "nat_if", "nat_subnet", "mgmt_if", "mgmt_subnet", "data_if", "data_subnet",
        "runner_mgmt_ip", "runner_data_ip", "guest_files_dir",
    ):  # fmt: skip
        assert isinstance(table["bed"][field], str), field
    assert table["bed"]["guest_files_dir"].startswith("/"), "a path inside a container"


# --- the Vagrantfile carries no copy -----------------------------------------


def test_the_vagrantfile_runs_the_roles_and_states_none_of_them():
    text = _vagrantfile()
    for moved in (
        "inetutils-inetd",
        "vsftpd",
        "otto-test-password",
        "visudo",
        "docker.io",
        "mysql-server",
        "DenyUsers",
        "ser2net",
        "60-otto-dataplane",
        "chpasswd",
    ):
        assert moved not in text, moved
    assert "scripts/bed/hosts.json" in text
    assert "IO.popen" not in text, "the Vagrantfile starts no process to read the table"
    assert "shellescape" in text, "the host id reaches the guest's shell quoted"
    assert 'dir: "provision"' in text
    assert "/vagrant/scripts/bed/#{dir}/#{script}.sh" in text
    for role in {role for host in hosts.read_hosts()["host"].values() for role in host["roles"]}:
        assert f'"{role}" =>' in text, f"the Vagrantfile names no provisioner for {role}"


def test_no_address_or_host_name_of_a_unix_host_is_spelled_in_the_vagrantfile_a_second_time():
    text = _vagrantfile()
    # test4 is not a Unix host: the Zephyr relays read its address from hosts.json themselves.
    for host in hosts.read_hosts()["host"].values():
        if host["group"] == "unix":
            assert host["mgmt_ip"] not in text
            assert host["data_ip"] not in text
    assert '"test1" =>' not in text


def test_the_zephyr_vm_runs_base_alone_and_keeps_its_own_memory():
    text = _vagrantfile()
    assert 'provision_test_vm(zephyr, "test4")' in text
    assert hosts.read_hosts()["host"]["test4"]["roles"] == []
    assert "vb.memory = 4096" in text
    # The VM-only facts are the Vagrantfile's alone: the table holds none.
    for host in hosts.read_hosts()["host"].values():
        assert not {"vm_memory_mb", "vm_extras"} & set(host)


def test_the_vagrantfile_syntax_is_valid():
    _need_tool("ruby")
    result = subprocess.run(
        ["ruby", "-c", "Vagrantfile"],
        capture_output=True,
        text=True,
        check=False,
        cwd=CHECKOUT_ROOT,
    )
    assert result.returncode == 0, result.stderr


def test_the_vagrantfile_reads_hosts_json_the_way_this_test_does():
    """Ruby's reading of the real file: the host ids and the roles, by the Vagrantfile's own
    functions."""
    _need_tool("ruby")
    text = _vagrantfile()
    head = text[text.index('require "json"') : text.index('Vagrant.configure("2")')]
    result = subprocess.run(
        ["ruby", "-e", f"{head}\nputs JSON.generate(bed_hosts)"],
        capture_output=True,
        text=True,
        check=False,
        cwd=CHECKOUT_ROOT,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == hosts.read_hosts()["host"]


# --- a bad copy never reaches dev -------------------------------------------

_STAND_IN = """
require "json"
class Rec
  attr_reader :calls
  def initialize(calls = []) = @calls = calls
  def method_missing(name, *args, **kw, &blk)
    @calls << [name, args, kw]
    blk ? (blk.arity == 0 ? instance_eval(&blk) : blk.call(self)) : self
  end
  def respond_to_missing?(*) = true
  def define(name, *_rest, **_kw, &blk) = ($defs ||= {})[name] = blk
end
module Vagrant
  def self.configure(_version) = yield(Rec.new)
end
load ARGV.fetch(0)
$defs ||= {}
out = { "defined" => $defs.keys, "ran" => {}, "inline" => {}, "box" => {} }
ARGV.drop(1).each do |name|
  rec = Rec.new
  if $defs.key?(name)
    $defs.fetch(name).call(rec)
    out["ran"][name] = "ok"
  else
    out["ran"][name] = "absent"
  end
  out["inline"][name] = rec.calls.select { |c| c[0] == :provision && c[2][:inline].is_a?(String) }
                            .map { |c| [c[2][:name], c[2][:inline]] }
  out["privileged"] ||= {}
  out["privileged"][name] = rec.calls.select { |c| c[0] == :provision && c[2][:inline] }
                               .map { |c| [c[2][:name], c[2].fetch(:privileged, true)] }.to_h
  out["box"][name] = rec.calls.select { |c| c[0] == :box_version= }.map { |c| c[1][0] }
end
puts JSON.generate(out)
"""


def _evaluate(
    parent: Path,
    *names: str,
    with_bed: bool = True,
    hosts_text: "str | None" = None,
    zephyr_text: "str | None" = None,
) -> "tuple[dict, str]":
    """The Vagrantfile in a copy of the host directory, run against a recording stand-in for
    Vagrant: which machines it defines, whether each asked-for one's block runs, and the shell of
    its provisioners. *hosts_text* replaces hosts.json and *zephyr_text* zephyr_guests.json; the
    load must never fail."""
    root = Path(tempfile.mkdtemp(dir=parent, prefix="hostdir"))
    shutil.copy(CHECKOUT_ROOT / "Vagrantfile", root / "Vagrantfile")
    shutil.copy(CHECKOUT_ROOT / ".nvmrc", root / ".nvmrc")
    if with_bed:
        shutil.copytree(
            _BED, root / "scripts" / "bed", ignore=shutil.ignore_patterns("__pycache__")
        )
        (root / "tests" / "_fixtures" / "guest").mkdir(parents=True)
        shutil.copy(_FTP_JAIL_FIXTURE, root / "tests" / "_fixtures" / "guest" / "ftp_jail.sh")
        if hosts_text is not None:
            (root / "scripts" / "bed" / "hosts.json").write_text(hosts_text)
        if zephyr_text is not None:
            (root / "scripts" / "bed" / "zephyr_guests.json").write_text(zephyr_text)
    driver = parent / "stand_in.rb"
    driver.write_text(_STAND_IN)
    result = subprocess.run(
        ["ruby", str(driver), "Vagrantfile", *names],
        capture_output=True,
        text=True,
        check=False,
        cwd=root,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout), result.stderr


def test_a_host_directory_without_scripts_bed_leaves_dev_working(tmp_path):
    _need_tool("ruby")
    out, warning = _evaluate(tmp_path, "dev", with_bed=False)
    assert out["defined"] == ["dev"]
    assert out["ran"] == {"dev": "ok"}
    assert "hosts.json" in warning
    assert "Files required at provision time" in warning


def test_a_bad_row_warns_naming_the_host_and_leaves_that_host_alone_out(tmp_path):
    """One host's row without a field it needs: the other hosts and dev still load and
    run, and asking for the host itself finds it absent, right after the warning."""
    _need_tool("ruby")
    table = hosts.read_hosts()
    del table["host"]["test3"]["sudo"]
    out, warning = _evaluate(tmp_path, "dev", "test1", "test3", hosts_text=json.dumps(table))
    assert out["ran"] == {"dev": "ok", "test1": "ok", "test3": "absent"}
    assert "test3" not in out["defined"]
    assert {"test1", "test2", "zephyr"} <= set(out["defined"])
    assert "host test3 cannot be used" in warning
    assert "sudo" in warning


def test_a_file_that_is_not_json_warns_and_defines_no_bed_host(tmp_path):
    _need_tool("ruby")
    out, warning = _evaluate(tmp_path, "dev", "test1", hosts_text="{not json")
    assert out["defined"] == ["dev"]
    assert out["ran"] == {"dev": "ok", "test1": "absent"}
    assert "scripts/bed/hosts.json cannot be used" in warning
    assert "Files required at provision time" in warning


def test_the_good_table_warns_of_nothing_and_defines_every_bed_host(tmp_path):
    _need_tool("ruby")
    out, warning = _evaluate(tmp_path, "dev", "test1", "test2", "test3", "zephyr")
    assert {"dev", "test1", "test2", "test3", "zephyr"} <= set(out["defined"])
    assert warning == ""


_INLINE_SCRIPT = re.compile(r"bash /vagrant/(scripts/bed/provision/\w+\.sh) install")


@pytest.mark.parametrize("machine", ["dev", "test3"])
def test_a_missing_script_or_library_fails_that_provisioner_naming_the_file_and_the_copy(
    machine, tmp_path
):
    """The shell of every provisioner that runs a bed script, for dev as for a bed
    host: with a file it reads missing from /vagrant, it stops before running anything, says
    which file, and names the copy command; with all there, its check passes."""
    _need_tool("ruby")
    out, _warning = _evaluate(tmp_path, machine)
    provisioners = [(n, s) for n, s in out["inline"][machine] if _INLINE_SCRIPT.search(s)]
    assert provisioners, machine
    for name, inline in provisioners:
        (script,) = set(_INLINE_SCRIPT.findall(inline))
        for gone in (script, "scripts/bed/provision/_lib.sh"):
            mount = tmp_path / f"mount-{machine}-{name.replace(' ', '_')}-{Path(gone).name}"
            shutil.copytree(
                _BED, mount / "scripts" / "bed", ignore=shutil.ignore_patterns("__pycache__")
            )
            (mount / "tests" / "_fixtures" / "guest").mkdir(parents=True)
            shutil.copy(_FTP_JAIL_FIXTURE, mount / "tests" / "_fixtures" / "guest" / "ftp_jail.sh")
            (mount / gone).unlink()
            failed = subprocess.run(
                ["bash", "-c", inline.replace("/vagrant", str(mount))],
                capture_output=True,
                text=True,
                check=False,
            )
            assert failed.returncode == 1, (name, gone, failed.stdout, failed.stderr)
            assert gone in failed.stderr, (name, gone)
            assert "docs/contributing.md" in failed.stderr, name
            assert "Files required at provision time" in failed.stderr, name
        whole = tmp_path / f"whole-{machine}-{name.replace(' ', '_')}"
        shutil.copytree(
            _BED, whole / "scripts" / "bed", ignore=shutil.ignore_patterns("__pycache__")
        )
        (whole / "tests" / "_fixtures" / "guest").mkdir(parents=True)
        shutil.copy(_FTP_JAIL_FIXTURE, whole / "tests" / "_fixtures" / "guest" / "ftp_jail.sh")
        check = inline.split("bash /vagrant/")[0].replace("/vagrant", str(whole))
        assert subprocess.run(["bash", "-c", check], check=False).returncode == 0, name


def test_the_module_guest_is_provisioned_on_test1_and_test2_only_and_on_demand(tmp_path):
    """Both VMs install the guest, emulated and not enabled; ``test3`` does not; every file the
    provisioner reads exists, and a bad copy fails it alone."""
    _need_tool("ruby")
    out, _warning = _evaluate(tmp_path, "test1", "test2", "test3")
    for machine, key in (("test1", "test1"), ("test2", "test2")):
        (inline,) = [s for n, s in out["inline"][machine] if n == "module-guest"]
        environment = f"BED_KEY={key} BED_ACCEL=tcg BED_ON_DEMAND=1 "
        assert (
            f"{environment}bash /vagrant/scripts/bed/guests/ubuntu_modules.sh install ''" in inline
        )
        assert f"{environment}bash /vagrant/scripts/bed/guests/ubuntu_modules.sh start ''" in inline
        assert inline.index("ubuntu_modules.sh install") < inline.index("ubuntu_modules.sh start")
        checked = re.search(r"for f in (.*?); do", inline).group(1).split()
        assert {
            "scripts/bed/guests/_seed.sh",
            "scripts/bed/guests/_ubuntu.sh",
            "scripts/bed/guests/qemu_guest.py",
            "scripts/render_chaos_guest_seed.py",
        } <= set(checked)
        for item in checked:
            assert (CHECKOUT_ROOT / item).is_file(), item
        mount = tmp_path / f"mount-{machine}"
        for item in checked:
            (mount / item).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(CHECKOUT_ROOT / item, mount / item)
        shell = inline.replace("/vagrant", str(mount))
        assert (
            subprocess.run(["bash", "-c", shell.split("BED_KEY=")[0]], check=False).returncode == 0
        )
        (mount / "scripts/bed/guests/qemu_guest.py").unlink()
        failed = subprocess.run(["bash", "-c", shell], capture_output=True, text=True, check=False)
        assert failed.returncode == 1
        assert "scripts/bed/guests/qemu_guest.py" in failed.stderr
    assert "module-guest" not in [n for n, _ in out["inline"]["test3"]]


def test_the_busybox_provisioner_runs_the_guest_script_and_a_bad_copy_fails_it_alone(tmp_path):
    """``busybox-qemu`` stays a provisioner of test1 and runs ``guests/busybox.sh``, install then
    start; with any file the script or its builder reads missing from /vagrant, it stops before
    running anything and names that file."""
    _need_tool("ruby")
    out, _warning = _evaluate(tmp_path, "test1")
    (inline,) = [s for n, s in out["inline"]["test1"] if n == "busybox-qemu"]
    assert "bash /vagrant/scripts/bed/guests/busybox.sh install ''" in inline
    assert inline.index("busybox.sh install") < inline.index("busybox.sh start")
    checked = re.search(r"for f in (.*?); do", inline).group(1).split()
    imported = _imported_files(["scripts/build_busybox_guest_images.py"])
    modules = {item for item in imported if not item.endswith("__init__.py")}
    assert set(checked) >= modules | {
        "scripts/bed/guests/busybox.sh",
        "scripts/bed/guests/_lib.sh",
        "scripts/bed/guests/_seed.sh",
        "scripts/bed/provision/_lib.sh",
        "tests/_fixtures/busybox_pins.json",
    }, "the provisioner's file check misses what the script or its builder reads"
    for gone in [None, *checked]:
        mount = tmp_path / f"mount-{(gone or 'whole').replace('/', '_')}"
        for item in sorted(set(checked) | imported):
            (mount / item).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(CHECKOUT_ROOT / item, mount / item)
        shell = inline.replace("/vagrant", str(mount))
        if gone is None:
            check = shell.split(f"bash {mount}/")[0]
            assert subprocess.run(["bash", "-c", check], check=False).returncode == 0
            continue
        (mount / gone).unlink()
        failed = subprocess.run(["bash", "-c", shell], capture_output=True, text=True, check=False)
        assert failed.returncode == 1, (gone, failed.stdout, failed.stderr)
        assert gone in failed.stderr, gone
        assert "Files required at provision time" in failed.stderr, gone


# --- the Zephyr guests' provisioners ------------------------------------------------------

_ZEPHYR_BUILD = {
    "zephyr-deps": ("packages", True),
    "zephyr-workspace": ("build x86 --adopt", False),
    "zephyr-qemu-cov-build": ("build arm --adopt", False),
}
"""The provisioners that run ``zephyr_build.sh``, the verb each runs, and whether root runs it."""
_ZEPHYR_GUESTS = {
    "zephyr-qemu": "guests x86",
    "zephyr-qemu-cov-unit": "guests arm",
    "zephyr-snmp-relay": "relays",
    "zephyr-tftp": "tftp",
}
"""The provisioners that run ``zephyr.sh``: the part and groups each runs, install then start."""
_ZEPHYR_BUILD_FILES = {
    "scripts/bed/provision/_lib.sh",
    "scripts/bed/guests/_lib.sh",
    "scripts/bed/guests/zephyr_build.sh",
    "scripts/bed/zephyr_guests.py",
    "scripts/bed/zephyr_guests.json",
    "scripts/bed/hosts.py",
    "scripts/bed/hosts.json",
}
_ZEPHYR_GUEST_FILES = _ZEPHYR_BUILD_FILES | {"scripts/bed/guests/zephyr.sh"}
_ZEPHYR_ORDER = [
    "zephyr-deps",
    "zephyr-workspace",
    "zephyr-qemu",
    "zephyr-qemu-cov-build",
    "zephyr-qemu-cov-unit",
    "zephyr-snmp-relay",
    "zephyr-tftp",
]


def test_the_zephyr_vm_runs_its_provisioners_in_the_old_order_and_the_build_ones_call_the_script(
    tmp_path,
):
    _need_tool("ruby")
    out, warning = _evaluate(tmp_path, "zephyr")
    assert warning == ""
    names = [name for name, _inline in out["inline"]["zephyr"]]
    assert [n for n in names if n in _ZEPHYR_ORDER] == _ZEPHYR_ORDER
    inline = dict(out["inline"]["zephyr"])
    for name, (verb, root) in _ZEPHYR_BUILD.items():
        assert f"bash /vagrant/scripts/bed/guests/zephyr_build.sh {verb}\n" in inline[name], name
        assert out["privileged"]["zephyr"][name] is root, name
    for name, call in _ZEPHYR_GUESTS.items():
        part, _space, groups = call.partition(" ")
        assert out["privileged"]["zephyr"][name] is True, name
        script = "bash /vagrant/scripts/bed/guests/zephyr.sh"
        install, start = f"{script} install-{part} {groups}\n", f"{script} start-{part} {groups}\n"
        assert install in inline[name], name
        assert start in inline[name], name
        assert inline[name].index(install) < inline[name].index(start), name
        assert "zephyr_build.sh " not in inline[name].replace("guests/zephyr_build.sh ", ""), name
        assert "bash /vagrant/scripts/bed/guests/zephyr_build.sh" not in inline[name], name


def test_the_chaos_provisioner_is_last_runs_the_guest_script_and_a_bad_copy_fails_it_alone(
    tmp_path,
):
    """``chaos-guest`` keeps its name, runs as root after every Zephyr provisioner, runs
    ``guests/chaos.sh`` install then start, and with a file the script or the renderer reads
    missing from /vagrant it stops before running anything and names that file."""
    _need_tool("ruby")
    out, _warning = _evaluate(tmp_path, "zephyr")
    names = [name for name, _inline in out["inline"]["zephyr"]]
    assert names[-1] == "chaos-guest"
    assert names.index("chaos-guest") > max(names.index(name) for name in _ZEPHYR_ORDER)
    assert out["privileged"]["zephyr"]["chaos-guest"] is True
    inline = dict(out["inline"]["zephyr"])["chaos-guest"]
    assert "bash /vagrant/scripts/bed/guests/chaos.sh install ''" in inline
    assert inline.index("chaos.sh install") < inline.index("chaos.sh start")
    checked = re.search(r"for f in (.*?); do", inline).group(1).split()
    imported = _imported_files(["scripts/render_chaos_guest_seed.py"])
    assert set(checked) >= {
        "scripts/bed/guests/chaos.sh",
        "scripts/bed/guests/_lib.sh",
        "scripts/bed/guests/_seed.sh",
        "scripts/bed/provision/_lib.sh",
        "scripts/render_chaos_guest_seed.py",
        *imported,
    }, "the provisioner's file check misses what the script or its renderer reads"
    for gone in [None, *checked]:
        mount = tmp_path / f"chaos-{(gone or 'whole').replace('/', '_')}"
        for item in sorted(set(checked)):
            (mount / item).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(CHECKOUT_ROOT / item, mount / item)
        shell = inline.replace("/vagrant", str(mount))
        if gone is None:
            check = shell.split(f"bash {mount}/")[0]
            assert subprocess.run(["bash", "-c", check], check=False).returncode == 0
            continue
        (mount / gone).unlink()
        failed = subprocess.run(["bash", "-c", shell], capture_output=True, text=True, check=False)
        assert failed.returncode == 1, (gone, failed.stdout, failed.stderr)
        assert gone in failed.stderr, gone
        assert "Files required at provision time" in failed.stderr, gone


def test_only_the_zephyr_vms_build_provisioners_adopt_the_directories_a_vm_already_has(tmp_path):
    """``--adopt`` lets the build take over a workspace, SDK or build directory it did not make:
    the zephyr VM's two build provisioners pass it (their directories were made by the
    provisioners they replace); no other provisioner, and no document's example, may."""
    _need_tool("ruby")
    adopting = {"zephyr-workspace", "zephyr-qemu-cov-build"}
    for key in ("dev", "test1", "zephyr"):
        (tmp_path / key).mkdir()
        out, _warning = _evaluate(tmp_path / key, key)
        for name, text in out["inline"][key]:
            assert ("--adopt" in text) == (key == "zephyr" and name in adopting), (key, name)
    callers = [
        line.strip()
        for line in _vagrantfile().splitlines()
        if "--adopt" in line and not line.lstrip().startswith("#")
    ]
    assert len(callers) == 2
    assert all(line.startswith("provision_zephyr_build(zephyr,") for line in callers), callers


def test_the_zephyr_vm_holds_no_second_copy_of_what_the_zephyr_build_does():
    """The dev VM's own workspace matrix stays as it was; the zephyr VM's block is the script's."""
    full = _vagrantfile()
    block = full[
        full.index('config.vm.define bed_host("test4")') : full.index(
            "end # if the bed names test4"
        )
    ]
    text = "\n".join(line for line in block.splitlines() if not line.lstrip().startswith("#"))
    for moved in (
        "west build",
        "west init",
        "west update",
        "zephyr-export",
        "git apply",
        "SDK_HOST_ARCH",
    ):
        assert moved not in text, moved
    assert "ARM_INSTANCES" not in text, "no inline table of the ARM guests"
    assert "ZEPHYR_VERSIONS" not in text.replace("# ", "")
    for moved in (
        "qemu-system-i386",
        "qemu-system-arm",
        "tuntap",
        "ExecStartPre",
        "run-zephyr-qemu",
        "socat",
        "tftpd-hpa",
        "systemctl",
        "zeth",
    ):
        assert moved not in text.replace("# ", ""), f"{moved} belongs to the guest script"


@pytest.mark.parametrize("name", [*_ZEPHYR_BUILD, *_ZEPHYR_GUESTS])
def test_a_bad_copy_fails_a_zephyr_provisioner_alone_naming_the_file(name, tmp_path):
    _need_tool("ruby")
    out, _warning = _evaluate(tmp_path, "zephyr")
    inline = dict(out["inline"]["zephyr"])[name]
    checked = re.search(r"for f in (.*?); do", inline).group(1).split()
    assert set(checked) >= (_ZEPHYR_GUEST_FILES if name in _ZEPHYR_GUESTS else _ZEPHYR_BUILD_FILES)
    end = inline.index("exit 1; }") + len("exit 1; }")
    for gone in [None, *checked]:
        mount = tmp_path / f"mount-{name}-{(gone or 'whole').replace('/', '_')}"
        for item in checked:
            (mount / item).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(CHECKOUT_ROOT / item, mount / item)
        shell = inline.replace("/vagrant", str(mount))
        if gone is None:
            assert (
                subprocess.run(
                    ["bash", "-c", shell[: shell.index("exit 1; }") + 9]], check=False
                ).returncode
                == 0
            )
            continue
        (mount / gone).unlink()
        failed = subprocess.run(["bash", "-c", shell], capture_output=True, text=True, check=False)
        assert failed.returncode == 1, (gone, failed.stdout, failed.stderr)
        assert gone in failed.stderr, gone
        assert "Files required at provision time" in failed.stderr, gone
    assert end > 0


def test_every_provisioner_of_a_guest_script_checks_for_the_library_and_the_host_list(tmp_path):
    """Every guest script first asks hosts.json, through guests/_lib.sh, whether the machine is
    a bed host (the Zephyr build does too, with --adopt): a copy that lacks either must fail that
    provisioner alone, naming the file."""
    _need_tool("ruby")
    out, _warning = _evaluate(tmp_path, "test1", "test2", "test3", "zephyr")
    found = 0
    for machine, provisioners in out["inline"].items():
        for name, inline in provisioners:
            if "/vagrant/scripts/bed/guests/" not in inline:
                continue
            found += 1
            checked = re.search(r"for f in (.*?); do", inline).group(1).split()
            assert {"scripts/bed/guests/_lib.sh", "scripts/bed/hosts.json"} <= set(checked), (
                machine,
                name,
            )
    assert found >= 7, "the provisioners that run a guest script were not found"


@pytest.mark.parametrize("machine", ["x86_64", "aarch64"])
def test_from_an_empty_home_the_provisioners_in_the_vagrantfiles_order_each_find_what_they_need(
    tmp_path, machine
):
    """Run as Vagrant would, with the network and west stood in for: each build provisioner finds
    what it needs, and the guest provisioners which follow find the elf files, the manifests and
    the SDK's qemu that the builds left, at the paths the build and the guest script both name."""
    _need_tool("ruby")
    out, _warning = _evaluate(tmp_path, "zephyr")
    inline = dict(out["inline"]["zephyr"])
    build = ZephyrBed(tmp_path / "bed")
    guests = ZephyrGuestBed(tmp_path / "guests", shared=build, machine=machine)
    guests.seed()
    for name in _ZEPHYR_ORDER:
        # both harnesses' stub `uname -m` answer the one architecture: the SDK's qemu is where the
        # build's install left it only if the build and the guest script ask the same question
        run = (
            build.run_inline(f"export STUB_MACHINE={machine}\n{inline[name]}")
            if name in _ZEPHYR_BUILD
            else guests.run_inline(inline[name])
        )
        assert run.returncode == 0, (name, run.stderr)
    for group in ("x86", "arm"):
        assert (build.out / f"{group}.manifest").is_file()
    for guest in GUESTS:
        assert (build.out / f"{guest['unit']}.elf").is_file()
        command = exec_command(guests.wrapper(guest["unit"]).read_text())
        kernel = command[command.index("-kernel") + 1]
        assert (guests.root / kernel.lstrip("/")).is_file(), guest["unit"]
        if guest["group"] == "x86":
            assert (guests.root / command[1].lstrip("/")).is_file(), guest["unit"]
        else:
            assert command[1] == str(guests.arm_qemu), guest["unit"]
        assert guests.record(guest["unit"]).is_file(), guest["unit"]
    assert guests.sdk_qemu.is_file(), "the pinned qemu is the one the build's SDK install left"


@pytest.mark.parametrize("name", ["zephyr-workspace", "zephyr-qemu-cov-build"])
def test_each_zephyr_build_provisioner_run_alone_from_an_empty_home_finds_what_it_needs(
    name, tmp_path
):
    _need_tool("ruby")
    out, _warning = _evaluate(tmp_path, "zephyr")
    inline = dict(out["inline"]["zephyr"])
    bed = ZephyrBed(tmp_path / "bed")
    run = bed.run_inline(inline[name])
    assert run.returncode == 0, run.stderr
    group = "x86" if name == "zephyr-workspace" else "arm"
    assert (bed.out / f"{group}.manifest").is_file()


def test_the_workspace_provisioner_runs_the_build_and_nothing_else(tmp_path):
    """Nothing reads a net-tools clone or the single-version layout, so no step makes them."""
    _need_tool("ruby")
    out, _warning = _evaluate(tmp_path, "zephyr")
    inline = dict(out["inline"]["zephyr"])["zephyr-workspace"]
    assert "net-tools" not in inline
    assert "migrat" not in inline
    runs = [line.split() for line in inline.splitlines() if line.split()[:1] == ["bash"]]
    assert [run[1:3] for run in runs] == [["/vagrant/scripts/bed/guests/zephyr_build.sh", "build"]]
    bed = ZephyrBed(tmp_path / "bed")
    run = bed.run_inline(inline)
    assert run.returncode == 0, run.stderr
    assert not (bed.home / "net-tools").exists()
    assert [c for c in run.calls if c.startswith("git clone") and "net-tools" in c] == []


@pytest.mark.parametrize("name", ["zephyr-workspace", "zephyr-qemu-cov-build"])
def test_each_zephyr_build_provisioner_takes_over_the_directories_the_old_provisioners_made(
    name, tmp_path
):
    """What a VM already holds carries no mark of the script: the provisioner adopts it, and the
    same directories are refused to a build that was not asked to."""
    _need_tool("ruby")
    out, _warning = _evaluate(tmp_path, "zephyr")
    inline = dict(out["inline"]["zephyr"])[name]
    bed = ZephyrBed(tmp_path / "bed")
    group = "x86" if name == "zephyr-workspace" else "arm"
    assert bed.run_script("build", group).returncode == 0
    for mark in [*bed.home.glob("*/.otto-zephyr-build"), *bed.home.glob("build/*.otto-zephyr")]:
        mark.unlink()
    refused = bed.run_script("build", group)
    assert refused.returncode == 1
    run = bed.run_inline(inline)
    assert run.returncode == 0, run.stderr
    assert (bed.out / f"{group}.manifest").is_file()


def _dev_inline(tmp_path: Path, **kwargs) -> "dict[str, str]":
    out, warning = _evaluate(tmp_path, "dev", **kwargs)
    return dict(out["inline"]["dev"]), warning


def test_the_dev_vms_sdks_and_workspaces_are_the_tables_versions(tmp_path):
    _need_tool("ruby")
    inline, warning = _dev_inline(tmp_path)
    assert warning == ""
    table = json.loads((_BED / "zephyr_guests.json").read_text())["versions"]
    assert "for ZSDK in 0.16.8 1.0.1; do" in inline["dev-zephyr-sdk"]
    assert "arm-zephyr-eabi" in inline["dev-zephyr-sdk"]
    rows = re.search(r"<<'VERS'\n(.*?)\nVERS\n", inline["dev-zephyr-workspace"], re.DOTALL).group(1)
    assert rows.splitlines() == [f"{key}|{row['tag']}" for key, row in table.items()]


def test_a_release_changed_in_the_table_is_the_one_the_dev_vm_provisions(tmp_path):
    _need_tool("ruby")
    table = json.loads((_BED / "zephyr_guests.json").read_text())
    table["versions"]["v4_4"].update(tag="v4.4.2", sdk="1.0.2")
    inline, _warning = _dev_inline(tmp_path, zephyr_text=json.dumps(table))
    assert "for ZSDK in 0.16.8 1.0.2; do" in inline["dev-zephyr-sdk"]
    assert "v4_4|v4.4.2\nVERS" in inline["dev-zephyr-workspace"]


@pytest.mark.parametrize(
    "text",
    [None, "{not json", '{"versions": {}}', '{"versions": {"v1_0": {"tag": "v1;rm", "sdk": "1"}}}'],
    ids=["absent", "not json", "no version", "a word that is not one"],
)
def test_a_table_the_dev_vm_cannot_use_warns_and_fails_its_zephyr_provisioners_naming_the_file(
    tmp_path, text
):
    _need_tool("ruby")
    inline, warning = _dev_inline(tmp_path, with_bed=text is not None, zephyr_text=text)
    assert "zephyr_guests.json" in warning
    assert "Files required at provision time" in warning
    for name in ("dev-zephyr-sdk", "dev-zephyr-workspace"):
        failed = subprocess.run(
            ["bash", "-c", inline[name]], capture_output=True, text=True, check=False
        )
        assert failed.returncode == 1, name
        assert "zephyr_guests.json" in failed.stderr, name
        assert "Files required at provision time" in failed.stderr, name


# --- no half-read pipes ------------------------------------------------------

_EARLY_READER = re.compile(r"\|\s*(grep\s+-\w*q|grep\s+--quiet|grep\s+-m|head\b)")


def test_no_script_pipes_a_command_into_a_reader_that_exits_early():
    """Under pipefail a writer that is cut off by `grep -q` or `head` fails the pipeline at
    random (SIGPIPE): the output is held in a variable and tested there."""
    for path in _SHELL_FILES:
        assert not _EARLY_READER.search(_code(path)), path.name
    assert _EARLY_READER.search('ip -o addr show dev eth2 | grep -q "x"')
    assert _EARLY_READER.search("ip -o addr show | head -1")
    assert not _EARLY_READER.search("addrs=$(ip -o addr show dev eth2); [[ $addrs == *x* ]]")


# --- the copy a hand-copied host directory has to hold -----------------------

_COPY = re.compile(r"^rsync -a --relative (?P<paths>[^\n]*?) \S+:\S+/$", re.MULTILINE)


def _copy_list() -> "list[str]":
    docs = (CHECKOUT_ROOT / "docs" / "contributing.md").read_text()
    match = _COPY.search(docs)
    assert match, "docs/contributing.md has no `rsync -a --relative <paths> host:dir/` copy command"
    return match.group("paths").split()


def _covered(path: str, copied: "list[str]") -> bool:
    return any(path == item or path.startswith(item.rstrip("/") + "/") for item in copied)


def test_the_copy_command_covers_everything_a_vms_provisioning_reads():
    """Every file the Vagrantfile reads on the host, or names under /vagrant, or a script reads
    from the checkout, is under a path of the documented copy command."""
    copied = _copy_list()
    vagrantfile = _vagrantfile()
    reads = {"Vagrantfile"}
    reads |= set(re.findall(r"(?<!home)/vagrant/([\w./-]+?)(?=[\s\"';)\\$]|\Z)", vagrantfile))
    reads |= set(re.findall(r'File\.expand_path\("([^"#]+)", __dir__\)', vagrantfile))
    reads |= set(re.findall(r'"(scripts/bed/[^"#]+|tests/_fixtures/[^"#]+)"', vagrantfile))
    for path in [*_SCRIPTS, *_GUEST_LIBS, *_GUEST_SCRIPTS]:
        reads |= {
            match.rstrip("/").rstrip(".")
            for match in re.findall(r"\$BED_ROOT/([\w./-]+)", path.read_text())
        }
    reads = {item for item in reads if "/" in item or item in {"Vagrantfile", ".nvmrc"}}
    assert {"scripts/bed/hosts.json", "tests/_fixtures/guest/ftp_jail.sh", ".nvmrc"} <= reads
    for item in sorted(reads):
        assert _covered(item.split("${")[0].rstrip("/"), copied), (
            f"{item} is not in the copy command"
        )
    for item in copied:
        assert (CHECKOUT_ROOT / item).exists(), f"the copy command names {item}, which is not here"


def test_the_deleting_copy_command_deletes_only_inside_the_bed_and_the_firmware():
    """The second documented copy also deletes, so its paths are pinned: a wider one would remove
    files the host's copy keeps on its own."""
    docs = (CHECKOUT_ROOT / "docs" / "contributing.md").read_text()
    commands = re.findall(r"^rsync [^\n]*--delete[^\n]*$", docs, re.MULTILINE)
    assert len(commands) == 1
    match = re.fullmatch(r"rsync -a --delete --relative ([^\n]*?) \S+:\S+/", commands[0])
    assert match
    paths = match.group(1).split()
    assert paths == ["scripts/bed", "tests/firmware/zephyr"]
    for path in paths:
        assert (CHECKOUT_ROOT / path).is_dir()
        assert _covered(path, _copy_list())


def _imported_files(start: "list[str]") -> "set[str]":
    """The `scripts` and `tests` files that *start* import, at any depth, with the `__init__`
    files of their packages (Python runs those on the way)."""
    todo, seen = list(start), set()
    while todo:
        rel = todo.pop()
        if rel in seen or not (CHECKOUT_ROOT / rel).is_file():
            continue
        seen.add(rel)
        tree = ast.parse((CHECKOUT_ROOT / rel).read_text())
        names = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names += [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names.append(node.module)
                names += [f"{node.module}.{alias.name}" for alias in node.names]
        for name in names:
            parts = name.split(".")
            if parts[0] not in {"scripts", "tests"}:
                continue
            for depth in range(1, len(parts) + 1):
                package = "/".join(parts[:depth])
                todo += [f"{package}.py", f"{package}/__init__.py"]
    return seen


def test_the_copy_command_covers_what_the_python_the_provisioners_run_imports():
    """The provisioners run Python from /vagrant (the BusyBox image builder that the guest script
    runs, the chaos seed renderer, the kernel-module guest fetcher, hosts.py); what those import
    is read too, and an import of a file the command misses fails late in a `vagrant up`."""
    copied = _copy_list()
    started = sorted(
        set(re.findall(r"(?<!home)/vagrant/([\w./-]+\.py)", _vagrantfile()))
        | {"scripts/bed/hosts.py"}
        | {
            match
            for path in [*_GUEST_LIBS, *_GUEST_SCRIPTS]
            for match in re.findall(r"\$BED_ROOT/([\w./-]+\.py)", path.read_text())
        }
    )
    found = _imported_files(started)
    assert "tests/_ambient_env.py" in found, (
        "the import follower no longer reaches the busybox chain"
    )
    # tests/__init__.py is left out on purpose, so that nothing it comes to import has to exist
    # on a guest: there `tests` is a namespace package and the imports below it still resolve.
    for item in sorted(found - {"tests/__init__.py"}):
        assert _covered(item, copied), f"{item} is imported by a provisioned script and not copied"
    assert "tests/__init__.py" not in " ".join(copied)


# --- the real scripts, in a scratch root -------------------------------------


_RECORDED = re.compile(r"bash /vagrant/scripts/bed/provision/(\w+)\.sh (install|start) (\S+)")


@functools.cache
def _recorded_sequences() -> "dict[str, list[tuple[str, str]]]":
    """Per host id, the ``(script, verb)`` pairs the Vagrantfile's own provisioners run for it, in
    order: Ruby evaluates the real Vagrantfile against a recording stand-in for Vagrant, and the
    shell of each recorded provisioner is read, so no table is consulted for the sequence."""
    _need_tool("ruby")
    table = hosts.read_hosts()["host"]
    names = [row["name"] for row in table.values()]
    with tempfile.TemporaryDirectory() as scratch:
        out, _warning = _evaluate(Path(scratch), *names)
    found = {}
    for key, row in table.items():
        pairs = []
        for _name, inline in out["inline"][row["name"]]:
            for script, verb, given in _RECORDED.findall(inline):
                assert given == key, (key, given)
                pairs.append((script, verb))
        found[key] = pairs
    return found


def _sequence(key: str) -> "list[str]":
    """The scripts the Vagrantfile runs on *key*, in order (each install then start)."""
    scripts = [script for script, _verb in _recorded_sequences()[key]]
    return list(dict.fromkeys(scripts))


def test_the_vagrantfile_runs_base_then_the_roles_of_the_table_install_then_start_each():
    """What the Vagrantfile records is what the table says: a host's provisioners are base, then
    each role in the table's order, each one install and start. Remove ``provision_bed_roles``
    from the Vagrantfile and this fails, and so does every end-state test below."""
    for key, row in hosts.read_hosts()["host"].items():
        pairs = _recorded_sequences()[key]
        scripts = ["base", *row["roles"]]
        assert pairs == [(s, v) for s in scripts for v in ("install", "start")], key


def test_every_unix_host_is_rebuilt_from_one_named_box_release(tmp_path: Path) -> None:
    """Without a release the newest box is taken, and a rebuilt host can boot another kernel than
    the one the module tests build for."""
    _need_tool("ruby")
    unix = [row["name"] for row in hosts.read_hosts()["host"].values() if row["group"] == "unix"]
    out, _warning = _evaluate(tmp_path, *unix)
    given = {name: out["box"][name] for name in unix}
    assert len(unix) == 3
    assert all(len(releases) == 1 for releases in given.values()), given
    assert len({releases[0] for releases in given.values()}) == 1, given


def test_base_and_the_global_provisioner_agree_on_what_both_set() -> None:
    """base.sh states for a container what the Vagrantfile's global provisioner gives every VM. On
    a test VM base.sh runs second, so a change made only in the Vagrantfile is undone there."""
    base = (PROVISION / "base.sh").read_text()
    vagrantfile = (CHECKOUT_ROOT / "Vagrantfile").read_text()
    match = re.search(r'name: "global".*?<<-SHELL\n(.*?)\n\s*SHELL\n', vagrantfile, re.DOTALL)
    assert match, "the Vagrantfile has no global provisioner (guard misparse?)"
    everywhere = match.group(1)
    zone = re.search(r"set-timezone (\S+)", everywhere)
    assert zone, everywhere
    assert set(re.findall(r"zoneinfo/([A-Z]\w+/\w+)", base)) == {zone.group(1)}
    assert "set -o vi" in everywhere
    assert "'set -o vi'" in base


def _provision(bed: Bed, key: str) -> "list[tuple[str, str, Run]]":
    """Run each script of *key*'s sequence, install then start, as the Vagrantfile gives them."""
    runs = []
    for script, verb in _recorded_sequences()[key]:
        run = bed.run(script, verb, key)
        runs.append((script, verb, run))
        assert run.returncode == 0, f"{script} {verb} on {key}: {run.stderr}"
        if verb == "start":
            assert bed.marks() == [], f"{script} left {bed.marks()} marked and never brought up"
    return runs


_HOSTS = sorted(hosts.read_hosts()["host"])


@pytest.mark.parametrize("key", _HOSTS)
def test_a_bare_host_is_provisioned_in_one_run_in_the_vagrantfiles_order(key, tmp_path):
    table = hosts.read_hosts()["host"][key]
    bed = Bed(tmp_path, data_ip=table["data_ip"])
    runs = _provision(bed, key)
    forbidden = ("systemctl start", "systemctl restart", "systemctl daemon-reload")
    for script, verb, run in runs:
        if verb == "install":
            assert not [call for call in run.calls if call.startswith(forbidden)], (
                script,
                run.calls,
            )


@pytest.mark.parametrize("key", _HOSTS)
def test_every_changed_file_marks_a_unit_that_the_same_script_restarts(key, tmp_path):
    bed = Bed(tmp_path, data_ip=hosts.read_hosts()["host"][key]["data_ip"])
    for script in _sequence(key):
        install = bed.run(script, "install", key)
        marked = bed.marks()
        start = bed.run(script, "start", key)
        assert install.returncode == 0 == start.returncode, (script, install.stderr, start.stderr)
        for name in marked:
            expected = (
                "systemctl daemon-reload"
                if name == "daemon-reload"
                else f"systemctl restart {name}"
            )
            assert expected in start.calls, f"{script}: {name} was marked and never {expected!r}"


@pytest.mark.parametrize("key", _HOSTS)
def test_a_second_run_writes_no_file_and_restarts_nothing(key, tmp_path):
    bed = Bed(tmp_path, data_ip=hosts.read_hosts()["host"][key]["data_ip"])
    _provision(bed, key)
    before = bed.snapshot()
    again = _provision(bed, key)
    assert bed.snapshot() == before
    calls = [call for _script, _verb, run in again for call in run.calls]
    for word in (
        "restart",
        "daemon-reload",
        "systemctl enable ",
        "apt-get",
        "chpasswd",
        "passwd -l",
        "useradd",
        "usermod",
    ):
        assert not [call for call in calls if word in call], (key, word, calls)


@pytest.mark.parametrize("key", _HOSTS)
def test_an_install_reads_fresh_package_lists_first(key, tmp_path):
    """The lists of a VM last provisioned months ago name package files the mirror dropped."""
    bed = Bed(tmp_path, data_ip=hosts.read_hosts()["host"][key]["data_ip"])
    apt = [
        call.split()[-1] if call.endswith(" update") else "install"
        for _script, _verb, run in _provision(bed, key)
        for call in run.calls
        if call.startswith("apt-get ")
    ]
    assert apt, key
    assert apt == ["update", "install"] * (len(apt) // 2), (key, apt)


_INETD, _VSFTPD, _SSH = "inetutils-inetd.service", "vsftpd", "ssh"
_BASE_PACKAGES = {
    "python3", "net-tools", "telnetd", "vsftpd", "socat", "openssh-server", "sudo", "rsyslog",
    "tzdata", "locales", "make", "tree", "netcat-openbsd",
}  # fmt: skip
_DOCKER_PACKAGES = {"docker.io", "docker-compose-v2", "docker-buildx"}

_LOGINS = ["vagrant vagrant", "test Password1"]
_REFUSED_KEY_LOGIN = "nocred"
_MYSQL_LOGINS = [*_LOGINS, "mysql Password1"]

_EXPECTED = {
    "test1": {
        "packages": _BASE_PACKAGES | _DOCKER_PACKAGES | {"mysql-server", "ser2net"},
        "groups": ["usermod -aG docker vagrant"],
        "passwords": _MYSQL_LOGINS,
        "enabled": {_INETD, _VSFTPD, "docker", "mysql", "console-link.service", "ser2net"},
        "restarted": [_INETD, _VSFTPD, _SSH, "console-link.service", "ser2net.service"],
        "started": [_SSH, "docker", "mysql"],
        "reloads": 1,
        "started_again": [
            *(_INETD, _VSFTPD, _SSH, "docker", _SSH, "mysql"),
            *("console-link.service", "ser2net.service"),
        ],
    },
    "test2": {
        "packages": _BASE_PACKAGES | _DOCKER_PACKAGES | {"mysql-server"},
        "groups": ["usermod -aG docker vagrant"],
        "passwords": _MYSQL_LOGINS,
        "enabled": {
            *(_INETD, _VSFTPD, "docker", "mysql"),
            *("console-link.service", "serial-getty@ttyV0.service"),
        },
        "restarted": [
            *(_INETD, _VSFTPD, _SSH),
            *("console-link.service", "serial-getty@ttyV0.service"),
        ],
        "started": [_SSH, "docker", "mysql"],
        "reloads": 1,
        "started_again": [
            *(_INETD, _VSFTPD, _SSH, "docker", _SSH, "mysql"),
            *("console-link.service", "serial-getty@ttyV0.service"),
        ],
    },
    "test3": {
        "packages": _BASE_PACKAGES | _DOCKER_PACKAGES | {"mysql-server"},
        "groups": ["usermod -aG docker vagrant"],
        "passwords": _MYSQL_LOGINS,
        "enabled": {_INETD, _VSFTPD, "docker", "mysql", "vsftpd-jail"},
        "restarted": [_INETD, _VSFTPD, _SSH, "vsftpd-jail.service"],
        "started": [_SSH, "docker", "mysql"],
        "reloads": 1,
        "started_again": [
            *(_INETD, _VSFTPD, _SSH, "docker", _SSH, "mysql"),
            "vsftpd-jail.service",
        ],
    },
    "test4": {
        "packages": _BASE_PACKAGES,
        "groups": [],
        "passwords": _LOGINS,
        "enabled": {_INETD, _VSFTPD},
        "restarted": [_INETD, _VSFTPD],
        "started": [_SSH],
        "reloads": 0,
        "started_again": [_INETD, _VSFTPD, _SSH],
    },
}


def _summary(runs: "list[tuple[str, str, Run]]") -> dict:
    """What a sequence of runs did, by the stubs' own record of it."""
    calls = [call for _script, _verb, run in runs for call in run.calls]

    def after(prefix: str) -> "list[str]":
        return [call.removeprefix(prefix) for call in calls if call.startswith(prefix)]

    packages = set()
    for call in calls:
        if call.startswith("apt-get ") and " install " in call:
            packages |= set(call.split(" install ", 1)[1].split())
    return {
        "packages": packages,
        "users": after("useradd "),
        "groups": [call for call in calls if call.startswith("usermod ")],
        "passwords": after("chpasswd "),
        "enabled": set(after("systemctl enable ")),
        "restarted": after("systemctl restart "),
        "started": after("systemctl start "),
        "reloads": calls.count("systemctl daemon-reload"),
    }


@pytest.mark.parametrize("key", _HOSTS)
def test_a_host_ends_up_with_the_packages_logins_and_units_the_table_says(key, tmp_path):
    """One expected result per host, written out: a package, a login, a group, a password, an
    enabled unit, a restart or a start missing from a script fails here, by name."""
    expected = _EXPECTED[key]
    bed = Bed(tmp_path, data_ip=hosts.read_hosts()["host"][key]["data_ip"])
    first = _summary(_provision(bed, key))
    assert first["packages"] == expected["packages"]
    assert first["users"] == ["-m -s /bin/bash test", f"-m -s /bin/bash {_REFUSED_KEY_LOGIN}"]
    assert first["groups"] == expected["groups"]
    assert first["passwords"] == expected["passwords"]
    assert first["enabled"] == expected["enabled"]
    assert first["restarted"] == expected["restarted"]
    assert first["started"] == expected["started"]
    assert first["reloads"] == expected["reloads"]
    second = _summary(_provision(bed, key))
    assert second["restarted"] == []
    assert second["started"] == expected["started_again"]
    assert second["reloads"] == 0
    assert second["packages"] == set()
    assert second["passwords"] == []
    assert second["users"] == []
    assert second["groups"] == []


@pytest.mark.parametrize("key", _HOSTS)
def test_the_refused_key_login_stays_locked_and_no_policy_names_it(key, tmp_path):
    """Nothing but root reaches it: no password is ever set, first run or rerun, it is in no
    supplementary group, and neither sudo nor sshd has a line about it."""
    bed = Bed(tmp_path, data_ip=hosts.read_hosts()["host"][key]["data_ip"])
    runs = [*_provision(bed, key), *_provision(bed, key)]
    naming = [call for _s, _v, run in runs for call in run.calls if _REFUSED_KEY_LOGIN in call]
    assert naming == [f"useradd -m -s /bin/bash {_REFUSED_KEY_LOGIN}"]
    assert (bed.state / "shadow" / _REFUSED_KEY_LOGIN).read_text() == "!"
    policies = [path.read_text() for path in (bed.root / "etc/sudoers.d").iterdir()]
    for text in (*policies, bed.read("/etc/ssh/sshd_config")):
        assert _REFUSED_KEY_LOGIN not in text


@pytest.mark.parametrize("hash_", ["$6$salt$hash", ""], ids=["a password", "an empty password"])
def test_a_rerun_locks_the_refused_key_login_again_and_touches_nothing_of_its_home(hash_, tmp_path):
    """A host where someone gave it a password ends with none, as a new one is, and the run
    after that changes nothing. Root does nothing in its home, a key someone put there or a
    link to another account's included."""
    bed = Bed(tmp_path)
    assert bed.run("base", "install", "test1").returncode == 0
    shadow, home = bed.state / "shadow" / _REFUSED_KEY_LOGIN, bed.root / "home/nocred"
    shadow.write_text(hash_)
    theirs = bed.root / "home/vagrant/.ssh"
    theirs.mkdir()
    (theirs / "authorized_keys").write_text("ssh-ed25519 AAAA someone\n")
    home.mkdir(parents=True)
    (home / ".ssh").symlink_to(theirs)
    before = bed.snapshot()
    run = bed.run("base", "install", "test1")
    assert run.returncode == 0, run.stderr
    assert [call for call in run.calls if _REFUSED_KEY_LOGIN in call] == [
        f"passwd -l {_REFUSED_KEY_LOGIN}"
    ]
    assert shadow.read_text() == f"!{hash_}"
    assert bed.snapshot() == before
    again = bed.run("base", "install", "test1")
    assert not [call for call in again.calls if _REFUSED_KEY_LOGIN in call]
    assert bed.snapshot() == before


def test_the_lab_declares_the_refused_key_login_on_every_host_base_runs_on():
    """Declared, so it may be named, and with its name alone: a password, a proxy or a scope
    would make it another kind of user. No other host of the lab declares it, the chaos guest
    included, whose accounts are its own."""
    declaring = {
        name: cred
        for name, element in _elements().items()
        for host in element["hosts"]
        for cred in host.get("creds", [])
        if cred["login"] == _REFUSED_KEY_LOGIN
    }
    assert declaring == {key: {"login": _REFUSED_KEY_LOGIN} for key in hosts.read_hosts()["host"]}


def _lacking(path: str, old: str, new: str):
    def edit(bed: Bed) -> None:
        file = bed.root / path.lstrip("/")
        file.write_text(file.read_text().replace(old, new))

    return edit


_CHANGED_FILES = [
    (
        "test3",
        "base",
        _lacking("/etc/vsftpd.conf", "\nwrite_enable=YES", "\n#write_enable=YES"),
        "vsftpd",
    ),
    (
        "test3",
        "base",
        _lacking("/etc/inetd.conf", "telnet stream", "#<off># telnet stream"),
        "inetutils-inetd.service",
    ),
    ("test3", "mysql", _lacking("/etc/ssh/sshd_config", "DenyUsers mysql", ""), "ssh"),
    (
        "test3",
        "ftp_jail",
        _lacking("/etc/vsftpd-jail.conf", "listen=YES", "listen=NO"),
        "vsftpd-jail.service",
    ),
    (
        "test3",
        "ftp_jail",
        _lacking("/etc/systemd/system/vsftpd-jail.service", "Restart=on-failure", ""),
        "vsftpd-jail.service",
    ),
    (
        "test1",
        "console_server",
        _lacking("/etc/ser2net.yaml", "max-connections: 1", "max-connections: 2"),
        "ser2net.service",
    ),
    (
        "test1",
        "console_server",
        _lacking("/etc/systemd/system/console-link.service", "RestartSec=2", ""),
        "console-link.service",
    ),
    (
        "test2",
        "console_host",
        _lacking("/etc/systemd/system/serial-getty@ttyV0.service", "Restart=always", ""),
        "serial-getty@ttyV0.service",
    ),
]


@pytest.mark.parametrize(("key", "script", "damage", "unit"), _CHANGED_FILES)
def test_a_file_that_differs_is_rewritten_and_only_its_own_unit_is_restarted(
    key, script, damage, unit, tmp_path
):
    """Each file a script keeps, damaged on its own, is put right and restarts the unit that
    reads it: the mark of that file, not another file's, is what does it."""
    bed = Bed(tmp_path, data_ip=hosts.read_hosts()["host"][key]["data_ip"])
    _provision(bed, key)
    damage(bed)
    assert bed.run(script, "install", key).returncode == 0
    start = bed.run(script, "start", key)
    assert start.returncode == 0, start.stderr
    restarted = [c.removeprefix("systemctl restart ") for c in start.calls if "restart" in c]
    assert restarted == [unit]


def test_the_files_a_run_writes_hold_the_hosts_json_policy(tmp_path):
    bed = Bed(tmp_path, data_ip="192.168.1.13")
    _provision(bed, "test3")
    sudoers = bed.read("/etc/sudoers.d/otto-test-password").splitlines()
    assert sudoers == hosts.read_hosts()["host"]["test3"]["sudo"]
    assert (bed.root / "etc/sudoers.d/otto-test-password").stat().st_mode & 0o777 == 0o440
    assert "write_enable=YES" in bed.read("/etc/vsftpd.conf")
    assert bed.read("/etc/vsftpd.conf").count("seccomp_sandbox=NO") == 1
    assert "DenyUsers mysql" in bed.read("/etc/ssh/sshd_config")
    assert "telnet" in bed.read("/etc/inetd.conf")
    assert "#<off>#" not in bed.read("/etc/inetd.conf")
    assert "local_root=/srv/otto-ftp-jail/$USER" in bed.read("/etc/vsftpd-jail.conf")


def test_a_host_with_no_sudo_policy_gets_no_sudoers_file(tmp_path):
    bed = Bed(tmp_path, data_ip="192.168.1.12")
    (bed.root / "etc/sudoers.d/otto-test-password").write_text("stale\n")
    _provision(bed, "test2")
    assert not bed.exists("/etc/sudoers.d/otto-test-password")


def test_the_mysql_statements_run_every_time_so_a_dropped_database_is_made_again(tmp_path):
    bed = Bed(tmp_path, data_ip="192.168.1.13")
    _provision(bed, "test3")
    _provision(bed, "test3")
    sql = (bed.state / "mysql.sql").read_text()
    assert sql.count("CREATE DATABASE IF NOT EXISTS otto_test;") == 2


def test_a_missing_data_plane_address_is_reported_without_a_pipe_failure(tmp_path):
    bed = Bed(tmp_path, data_ip="192.168.1.11")
    assert bed.run("base", "install", "test1").returncode == 0
    bed.set_addresses("192.168.1.99")
    run = bed.run("base", "start", "test1")
    assert run.returncode == 1
    assert "eth2 is missing 192.168.1.11/24" in run.stderr


def test_a_base_box_without_the_vagrant_login_fails_naming_it(tmp_path):
    bed = Bed(tmp_path)
    (bed.state / "shadow" / "vagrant").unlink()
    run = bed.run("base", "install", "test1")
    assert run.returncode == 1
    assert "the login vagrant does not exist" in run.stderr


def test_an_unknown_host_or_a_wrong_verb_is_refused(tmp_path):
    bed = Bed(tmp_path)
    assert "test9 is not in hosts.json" in bed.run("base", "install", "test9").stderr
    assert bed.run("docker", "restart").returncode == 2


def test_the_library_writes_a_file_beside_its_place_and_moves_it_over(tmp_path):
    """bed_put: written only when text or mode differs, replaced by a move, marks only then."""
    bed = Bed(tmp_path)
    (bed.root / "etc/x").mkdir()
    env = {"PATH": "/usr/bin:/bin", "BED_SYSROOT": str(bed.root)}
    script = (
        f'. "{PROVISION / "_lib.sh"}"\n'
        'printf "a\\n" | bed_put /etc/x/unit 0644 one daemon-reload\n'
        'printf "a\\n" | bed_put /etc/x/unit 0644 two\n'
        'printf "a\\n" | bed_put /etc/x/unit 0440 three\n'
        'ls "$BED_STATE"\n'
    )
    out = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, check=True, env=env
    ).stdout.split()
    assert out == ["daemon-reload", "one", "three"]
    assert sorted(path.name for path in (bed.root / "etc/x").iterdir()) == ["unit"]
    assert (bed.root / "etc/x/unit").stat().st_mode & 0o777 == 0o440


# --- the images each docker host's daemon holds ---------------------------------------


_IMAGE_HOSTS = [key for key, row in hosts.read_hosts()["host"].items() if row.get("images")]


def _pulls(run: Run) -> "list[str]":
    return [
        call.removeprefix("docker pull ") for call in run.calls if call.startswith("docker pull ")
    ]


def _needed_images() -> "dict[tuple[str, str], list[str]]":
    """Every (host, image) pair a test needs on a daemon, with the consumers that need it.

    The cells and the Dockerfile bases are read from where they are declared; the e2e modules'
    hosts are the ones their docstrings and leases name.
    """
    from tests.conformance._container_cells import CONTAINER_CELLS

    needed: "dict[tuple[str, str], list[str]]" = {}

    def need(host: str, image: str, who: str) -> None:
        needed.setdefault((host, image), []).append(who)

    for cell in CONTAINER_CELLS:
        need(cell.parent, cell.image, f"the conformance cell {cell.element}")
    # The parents of the docker e2e's and the sample builds' containers: the one rule
    # `docker_parents` spells, over the unix lab, as tests/e2e/docker/conftest.py takes them.
    pool = docker_parents(load_labs(lab_data_path("tech1"), ["unix"]).hosts.values())
    assert pool, "the unix lab has docker parents"
    tests = CHECKOUT_ROOT / "tests"
    for dockerfile in sorted(tests.glob("project[0-9]/docker/Dockerfile")):
        for base in dockerfile_bases(dockerfile.read_text()):
            for host in pool:
                need(host, base, f"the sample build of {dockerfile.parent.parent.name}")
    for dockerfile in sorted(tests.glob("project[0-9]/docker/oldos/Dockerfile")):
        for base in dockerfile_bases(dockerfile.read_text()):
            need(_INGRESS, base, "the tunnel e2e's oldos endpoint (its ingress host)")
    for who, image in (
        ("the docker terminal e2e", bed_images.UBUNTU),
        ("the nested app-shell e2e", bed_images.UBUNTU),
        ("the docker identity e2e", bed_images.ALPINE),
        ("the image coverage e2e", bed_images.ALPINE),
        ("the docker build integration test", bed_images.ALPINE),
        ("the root-owned files integration test", bed_images.ALPINE),
        ("the compose product integration tests", bed_images.ALPINE),
    ):
        need(DOCKER_HOST, image, who)
    return needed


def test_each_docker_hosts_images_are_exactly_the_ones_its_tests_use():
    """A needed image missing from a host's row fails, and so does an image no test uses there."""
    table = hosts.read_hosts()["host"]
    needed = _needed_images()
    held = {(key, image) for key, row in table.items() for image in row.get("images", [])}
    assert sorted(set(needed) - held) == [], "a test needs an image its host does not pull"
    unused = sorted(held - set(needed))
    assert unused == [], f"nobody uses these images on these hosts: {unused}"
    assert "docker" not in table["test4"]["roles"]
    assert "images" not in table["test4"]


def test_the_consumers_are_found_where_they_are_declared():
    """The table above is not empty or shrunken: each kind of consumer contributed."""
    needed = _needed_images()
    assert (_INGRESS, bed_images.CENTOS) in needed
    assert (DOCKER_HOST, bed_images.CENTOS) not in needed
    assert (DOCKER_HOST, bed_images.UBUNTU) in needed
    assert (_INGRESS, bed_images.ALPINE) in needed
    assert ("test2", bed_images.ALPINE) not in needed


@pytest.mark.parametrize("key", sorted(_IMAGE_HOSTS))
def test_a_docker_host_pulls_the_images_it_lacks_once(key, tmp_path):
    bed = Bed(tmp_path, data_ip=hosts.read_hosts()["host"][key]["data_ip"])
    assert bed.run("docker", "install", key).returncode == 0
    first = bed.run("docker", "start", key)
    assert first.returncode == 0, first.stderr
    assert _pulls(first) == hosts.read_hosts()["host"][key]["images"]
    again = bed.run("docker", "start", key)
    assert _pulls(again) == []


def test_an_image_a_daemon_already_holds_is_not_pulled_again(tmp_path):
    bed = Bed(tmp_path)
    (bed.state / "images").mkdir()
    (bed.state / "images" / bed_images.ALPINE).write_text("")
    assert bed.run("docker", "install", "test1").returncode == 0
    assert _pulls(bed.run("docker", "start", "test1")) == [bed_images.CENTOS]


def test_the_dev_vm_names_no_host_and_pulls_nothing(tmp_path):
    bed = Bed(tmp_path)
    assert bed.run("docker", "install").returncode == 0
    start = bed.run("docker", "start")
    assert start.returncode == 0, start.stderr
    assert _pulls(start) == []


def test_a_pull_that_fails_stops_the_run_and_names_the_image(tmp_path):
    bed = Bed(tmp_path)
    (bed.state / "pull-fails").write_text(bed_images.CENTOS + "\n")
    assert bed.run("docker", "install", "test1").returncode == 0
    start = bed.run("docker", "start", "test1")
    assert start.returncode != 0
    assert f"could not pull the image {bed_images.CENTOS}" in start.stderr


def test_a_docker_host_with_no_images_pulls_nothing_and_starts(tmp_path):
    bed = Bed(tmp_path, data_ip=hosts.read_hosts()["host"]["test2"]["data_ip"])
    assert bed.run("docker", "install", "test2").returncode == 0
    start = bed.run("docker", "start", "test2")
    assert start.returncode == 0, start.stderr
    assert _pulls(start) == []
